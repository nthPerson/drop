"""Pure ASGI request guards: refuse cross-site mutations and set response security headers.

Both are plain ASGI (not BaseHTTPMiddleware) so that streamed responses pass straight through.
"""

import logging
import re

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger(__name__)

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
_UPLOAD_PATH = re.compile(r"/api/v1/uploads/[^/]+")

CSP = (
    "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; "
    "img-src 'self' blob: data:; media-src 'self' blob:; object-src 'none'; "
    "frame-ancestors 'none'; base-uri 'none'"
)


def _route_path(scope: Scope) -> str:
    # The path the router matches against: scope["path"] without any root_path prefix.
    path: str = scope["path"]
    root = scope.get("root_path", "")
    if root and path.startswith(root + "/"):
        return path[len(root) :]
    return path


def _is_api(scope: Scope) -> bool:
    return _route_path(scope).startswith("/api/")


def _header_values(scope: Scope, name: bytes) -> list[str]:
    return [v.decode("latin-1") for k, v in scope["headers"] if k.lower() == name]


def _media_type(value: str) -> str:
    return value.split(";", 1)[0].strip().lower()


class MutationGuard:
    def __init__(self, app: ASGIApp, public_origin: str) -> None:
        self.app = app
        self.public_origin = public_origin

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] not in _SAFE_METHODS and _is_api(scope):
            refusal = self._refusal(scope)
            if refusal is not None:
                status, code, message = refusal
                response = JSONResponse(
                    {"error": {"code": code, "message": message}}, status_code=status
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

    def _refusal(self, scope: Scope) -> tuple[int, str, str] | None:
        if _header_values(scope, b"origin") != [self.public_origin]:
            return 403, "bad_origin", "The request did not come from this site."
        if any(v != "same-origin" for v in _header_values(scope, b"sec-fetch-site")):
            return 403, "cross_site", "Cross-site requests are not accepted."
        method = scope["method"]
        if method in _BODY_METHODS:
            allowed = {"application/json"}
            if method == "PUT" and _UPLOAD_PATH.fullmatch(_route_path(scope)):
                allowed.add("application/octet-stream")
            types = [_media_type(v) for v in _header_values(scope, b"content-type")]
            if len(types) != 1 or types[0] not in allowed:
                return 415, "bad_content_type", "This content type is not accepted here."
        return None


class ResponseHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        is_api = _is_api(scope)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                headers = MutableHeaders(scope=message)
                if is_api:
                    # An event stream is never stored either; SSE wants `no-cache` (Task 6).
                    stream = _media_type(headers.get("content-type", "")) == "text/event-stream"
                    headers["Cache-Control"] = "no-cache" if stream else "private, no-store"
                else:
                    headers["Content-Security-Policy"] = CSP
                    headers["X-Content-Type-Options"] = "nosniff"
                    headers["Referrer-Policy"] = "no-referrer"
            await send(message)

        await self.app(scope, receive, send_with_headers)


def internal_error_response(request: Request, exc: Exception) -> Response:
    """Handler for unhandled exceptions (Starlette's ServerErrorMiddleware calls it).

    API clients get the project's JSON error body; the exception text never leaves the server.
    """
    log.error("unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
    if _is_api(request.scope):
        return JSONResponse(
            {"error": {"code": "internal", "message": "Something went wrong on the server."}},
            status_code=500,
        )
    return PlainTextResponse("Internal Server Error", status_code=500)
