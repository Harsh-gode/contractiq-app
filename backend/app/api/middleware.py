import logging

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger(__name__)
SECURITY = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
]
PRIVATE = [(b"cache-control", b"no-store")]  # contract text must not stay in a browser cache


class SafetyMiddleware:
    """Refuses oversized bodies while they arrive, and turns crashes into JSON errors.

    It must sit inside the CORS middleware. Otherwise a browser hides the error and the
    interface can only say that the server is unreachable.
    """

    def __init__(self, app: ASGIApp, max_body: int, message: str) -> None:
        self._app = app
        self._max_body = max_body
        self._message = message

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        length = dict(scope["headers"]).get(b"content-length", b"")
        if length.isdigit() and int(length) > self._max_body:
            await JSONResponse({"detail": self._message}, 413)(scope, receive, send)
            return

        received, started = 0, False
        headers = SECURITY + (PRIVATE if scope["path"].startswith("/api/") else [])

        async def limited() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > self._max_body:  # the length header can be missing or wrong
                raise HTTPException(413, self._message)
            return message

        async def tracked(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                message["headers"] = [*message["headers"], *headers]
            await send(message)

        try:
            await self._app(scope, limited, tracked)
        except Exception:
            log.exception("Unhandled error on %s", scope["path"])
            if started:
                raise
            body = {"detail": "Something went wrong on the server. Try again."}
            await JSONResponse(body, 500)(scope, receive, send)
