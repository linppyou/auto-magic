"""Run the isolated, loopback-only development console with python -m deploy.local_dev."""

import json
import os
import secrets
import socket
from collections.abc import Awaitable, Callable
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from contracts.ads_catalog import WORKFLOW_ID
from server.auth import NewUser, add_user, authenticate
from server.db import Settings, migrate, utc_now
from server.models import Member, WorkflowHead, WorkflowVersion
from server.workflows import Publication, publish

PROJECT = Path(__file__).resolve().parents[1]
# Keep the 0.3.3 console and its original task database isolated.
LOCAL = PROJECT / "build" / "local-api"
HOST, PORT = "127.0.0.1", 18792
ORIGIN = f"http://{HOST}:{PORT}"
ACCOUNTS = {"admin": "local_admin", "member": "local_member"}
WORKFLOW = PROJECT / "deploy" / "automa" / "extension" / "ads-onboarding.automa.json"


def _settings() -> Settings:
    # server.main constructs a default app at import time. Isolate that import too.
    for name in list(os.environ):
        if name.upper().startswith("AM_"):
            del os.environ[name]
    data = LOCAL / "server"
    database = LOCAL / "server.db"
    for path in (LOCAL, data, database, LOCAL / "credentials.json", data / "root.json"):
        if path.resolve() != path or (path.is_file() and path.stat().st_nlink != 1):
            raise RuntimeError("本地开发目录或文件指向其他位置，已停止。")
    LOCAL.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.environ.update(
        AM_DATA_DIR=str(data),
        AM_DATABASE_URL=f"sqlite:///{database.as_posix()}",
        AM_TRUSTED_ROOT=str(data / "root.json"),
    )
    return Settings.from_env()


def _credentials() -> dict[str, NewUser]:
    path = LOCAL / "credentials.json"
    if not path.exists():
        users = {
            role: {"username": name, "password": secrets.token_urlsafe(24)}
            for role, name in ACCOUNTS.items()
        }
        with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8"
        ) as file:
            json.dump(users, file, indent=2)
    try:
        saved = json.loads(path.read_text("utf-8"))
        result = {role: NewUser.model_validate(saved[role]) for role in ACCOUNTS}
        if any(user.username != ACCOUNTS[role] for role, user in result.items()):
            raise ValueError
        return result
    except (KeyError, ValueError, TypeError):
        raise RuntimeError("本地模拟账号文件不完整，已停止，未重置口令。") from None


def _initialize(engine: Engine) -> None:
    migrate(engine)
    now = utc_now()
    with Session(engine, expire_on_commit=False) as db:
        users = _credentials()
        for role, credentials in users.items():
            if db.get(Member, credentials.username) is None:
                add_user(db, credentials, role, "local_dev", now)
            else:
                try:
                    if authenticate(db, credentials).role != role:
                        raise ValueError
                except (ValueError, HTTPException):
                    raise RuntimeError("本地模拟账号与数据库不匹配，未覆盖已有账号。") from None
        db.commit()
        head = db.get(WorkflowHead, WORKFLOW_ID)
        if (
            head
            and head.revision == 0
            and not head.version
            and db.scalar(
                select(WorkflowVersion.version)
                .where(WorkflowVersion.workflow_id == WORKFLOW_ID)
                .limit(1)
            )
            is None
        ):
            graph = json.loads(WORKFLOW.read_text("utf-8"))["drawflow"]
            admin = db.get(Member, users["admin"].username)
            publish(Publication(version="1.0.0", graph=graph, expected_revision=0), admin, db, now)


async def _loopback_only(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if (
        not request.client
        or request.client.host != HOST
        or request.headers.getlist("host") != [f"{HOST}:{PORT}"]
        or request.headers.getlist("origin") not in ([], [ORIGIN])
    ):
        return Response(status_code=403)
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; connect-src 'self'; img-src 'self' data: blob:; "
        "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'"
    )
    return response


def create_local_app() -> FastAPI:
    settings = _settings()
    from server.main import create_app

    app = create_app(settings)
    app.middleware("http")(_loopback_only)
    _initialize(app.state.engine)
    return app


def main() -> None:
    if not (PROJECT / "web" / "dist" / "index.html").is_file():
        raise SystemExit("请先构建 web/dist，再启动本地中控。")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        try:
            listener.bind((HOST, PORT))
        except OSError:
            raise SystemExit(f"无法绑定本地地址 {ORIGIN}，请检查端口占用。") from None
        config = uvicorn.Config(
            create_local_app(),
            host=HOST,
            port=PORT,
            proxy_headers=False,
            workers=1,
            ws="none",
            access_log=False,
        )
        uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    main()
