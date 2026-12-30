from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from contracts.release import MAX_METADATA_BYTES

from . import auth, devices, downloads, plugins, presence, releases, tasks, workflows
from .db import Settings, build_engine, utc_now


def create_app(settings: Settings | None = None, *, clock=utc_now) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app):
        yield
        app.state.engine.dispose()

    application = FastAPI(title="Auto Magic", lifespan=lifespan)
    application.state.settings = settings
    application.state.engine = build_engine(settings)
    application.state.clock = clock
    application.state.presence = presence.PresenceFeed()

    @application.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Never echo credentials or rejected event payloads in validation errors.
        return JSONResponse({"detail": "请求参数不符合接口约定"}, status_code=422)

    def preflight_upload(request):
        # FastAPI parses multipart files before running endpoint dependencies.
        # Authorize before spooling the request, then recheck at the write itself.
        with Session(application.state.engine) as db:
            auth.require_admin(auth.require_login(request, db, clock()))

    @application.middleware("http")
    async def guard(request: Request, call_next):
        upload_path = request.url.path.rstrip("/")
        desktop_upload = upload_path == "/api/v1/admin/releases"
        plugin_upload = upload_path == "/api/v1" + plugins.ADMIN_PATH
        if request.method == "POST" and (desktop_upload or plugin_upload):
            # Reject oversized requests before FastAPI parses multipart uploads.
            limit = settings.max_package_bytes
            if plugin_upload:
                limit = min(limit, plugins.MAX_PACKAGE_BYTES)
            length = request.headers.get("content-length", "")
            if not length.isascii() or not length.isdigit():
                return JSONResponse({"detail": "上传需提供 Content-Length"}, status_code=411)
            if len(length) > 18 or int(length) > limit + MAX_METADATA_BYTES + 65536:
                return JSONResponse({"detail": "上传文件过大"}, status_code=413)
            try:
                await run_in_threadpool(preflight_upload, request)
            except HTTPException as exc:
                return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    for router in (
        auth.router,
        devices.router,
        tasks.router,
        workflows.router,
        plugins.router,
        releases.router,
        downloads.router,
        presence.router,
    ):
        application.include_router(router, prefix="/api/v1")
    dist = Path(__file__).resolve().parents[1] / "web" / "dist"
    if (dist / "index.html").is_file():
        application.mount("/", StaticFiles(directory=dist, html=True), name="console")
    return application


app = create_app()
