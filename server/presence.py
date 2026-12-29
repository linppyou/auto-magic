"""Notify open device lists about committed session changes without broadcasting identity data."""

import asyncio
from threading import Lock

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from .auth import require_login

router = APIRouter()


class PresenceFeed:
    """The single API process fans out invalidations. Polling still covers disconnects."""

    def __init__(self):
        self._listeners = {}
        self._lock = Lock()

    def changed(self, *members: str):
        with self._lock:
            for event, (loop, username, admin) in self._listeners.items():
                if admin or username in members:
                    if not loop.is_closed():
                        loop.call_soon_threadsafe(event.set)

    async def stream(self, username: str, admin: bool):
        event = asyncio.Event()
        with self._lock:
            self._listeners[event] = (asyncio.get_running_loop(), username, admin)
        try:
            # Re-fetch on connection too: a commit may have occurred during reconnect.
            yield "retry: 2000\ndata: refresh\n\n"
            while True:
                try:
                    await asyncio.wait_for(event.wait(), timeout=20)
                except TimeoutError:
                    yield ": keepalive\n\n"
                else:
                    event.clear()
                    yield "data: refresh\n\n"
        finally:
            with self._lock:
                self._listeners.pop(event, None)


@router.get("/dashboard/presence")
async def presence(request: Request):
    # Do not hold a database connection for the lifetime of an EventSource.
    def viewer():
        with Session(request.app.state.engine) as db:
            user = require_login(request, db, request.app.state.clock())
            return user.username, user.role == "admin"

    username, admin = await run_in_threadpool(viewer)
    return StreamingResponse(
        request.app.state.presence.stream(username, admin),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no"},
    )
