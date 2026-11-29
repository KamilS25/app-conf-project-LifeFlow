from threading import Lock
from time import monotonic

import psycopg
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from settings import Settings

MAX_REQUEST_BYTES = 64 * 1024


class LimitedBody:
    def __init__(self, app: ASGIApp, limit: int = MAX_REQUEST_BYTES) -> None:
        self.app, self.limit = app, limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in {"GET", "HEAD", "OPTIONS"}:
            await self.app(scope, receive, send)
            return

        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > self.limit:
                response = JSONResponse(
                    {"detail": "Размер запроса превышает допустимый"}, status_code=413
                )
                await response(scope, receive, send)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break

        pending = True

        async def replay() -> Message:
            nonlocal pending
            if pending:
                pending = False
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


class DatabaseHealth:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.healthy = False
        self.refresh_at = 0.0
        self.lock = Lock()

    def ready(self) -> bool:
        if monotonic() < self.refresh_at or not self.lock.acquire(blocking=False):
            return self.healthy
        try:
            if monotonic() >= self.refresh_at:
                try:
                    with psycopg.connect(
                        self.settings.database_conninfo(),
                        connect_timeout=self.settings.db_connect_timeout,
                    ) as connection:
                        connection.execute("SELECT 1")
                    self.healthy = True
                except psycopg.Error:
                    self.healthy = False
                self.refresh_at = monotonic() + 2
            return self.healthy
        finally:
            self.lock.release()
