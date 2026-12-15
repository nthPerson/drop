"""Pure ASGI request guards: refuse cross-site mutations and oversized JSON bodies, and set
response security headers.

Both are plain ASGI (not BaseHTTPMiddleware) so that streamed responses pass straight through.
"""

import logging
import re
from collections.abc import Callable

from fastapi.exception_handlers import http_exception_handler
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from drop.common.paths import MAX_DEPTH, MAX_MANIFEST_ENTRIES, MAX_SEGMENT_BYTES
from drop.server.items import MAX_TEXT_CHARS

log = logging.getLogger(__name__)

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
_UPLOAD_PATH = re.compile(r"/api/v1/uploads/[^/]+")
# The iPhone Shortcut's one route (shortcut.py), matched exactly.
INGEST_PATH = "/api/v1/ingest"

CSP = (
    "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; "
    "img-src 'self' blob: data:; media-src 'self' blob:; object-src 'none'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)

# The largest JSON body a valid request can have, so anything larger is refused unread.
# A folder item has at most MAX_MANIFEST_ENTRIES (10,000) entries and empty folders. Each has a
# path of at most MAX_DEPTH (32) segments of MAX_SEGMENT_BYTES (255) bytes and 31 slashes
# (8,191 bytes), two hashes (2 x 64), a media type (at most 255), a timestamp (20) and at most
# 300 bytes of keys, numbers, quotes and commas: 10,000 x 8,794 = 87,940,000 bytes. A text item
# has at most MAX_TEXT_CHARS (1,048,576) characters, each at most 12 bytes once JSON-escaped (a
# surrogate pair, \uXXXX\uXXXX): 12,582,912 bytes. The larger, plus 64 KiB for the rest.
_ENTRY_JSON_BYTES = MAX_DEPTH * MAX_SEGMENT_BYTES + (MAX_DEPTH - 1) + 2 * 64 + 255 + 20 + 300
MAX_JSON_BODY_BYTES = max(MAX_MANIFEST_ENTRIES * _ENTRY_JSON_BYTES, MAX_TEXT_CHARS * 12) + 65536


# The refusal of a body over its bound: `JsonBodyLimit` on W and T, `app_mcp` after the token.
BODY_TOO_LARGE = (413, "body_too_large", "This request is too large.")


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


def is_ingest(scope: Scope) -> bool:
    """`POST /api/v1/ingest`, exactly: the one route whose body may be any file, sent by a client
    that is not a browser."""
    return scope["method"] == "POST" and _route_path(scope) == INGEST_PATH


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
        if is_ingest(scope):
            return self._ingest_refusal(scope)
        if _header_values(scope, b"origin") != [self.public_origin]:
            return 403, "bad_origin", "The request did not come from this site."
        if any(v != "same-origin" for v in _header_values(scope, b"sec-fetch-site")):
            return 403, "cross_site", "Cross-site requests are not accepted."
        return content_type_refusal(scope)

    def _ingest_refusal(self, scope: Scope) -> tuple[int, str, str] | None:
        """The Shortcuts app is no browser: it sends no `Origin`, and its body is any file. What a
        browser adds to a cross-site request is still refused here; a browser that sends neither
        header is refused by `require_shortcut`, which takes no login JWT and needs the token."""
        if any(v not in ("none", "same-origin")
               for v in _header_values(scope, b"sec-fetch-site")):
            return 403, "cross_site", "Cross-site requests are not accepted."
        origins = _header_values(scope, b"origin")
        if origins and origins != [self.public_origin]:
            return 403, "bad_origin", "The request did not come from this site."
        if len(_header_values(scope, b"content-type")) > 1:
            return 415, "bad_content_type", "This content type is not accepted here."
        return None


def content_type_refusal(scope: Scope) -> tuple[int, str, str] | None:
    """`(status, code, message)` when a request with a body is not JSON (or, for a chunk
    upload, raw bytes); None when its content type is acceptable or it has no body."""
    method = scope["method"]
    if method in _BODY_METHODS:
        allowed = {"application/json"}
        if method == "PUT" and _UPLOAD_PATH.fullmatch(_route_path(scope)):
            allowed.add("application/octet-stream")
        types = [_media_type(v) for v in _header_values(scope, b"content-type")]
        if len(types) != 1 or types[0] not in allowed:
            return 415, "bad_content_type", "This content type is not accepted here."
    return None


class JsonBodyLimit:
    """Answers 413 `body_too_large` to a JSON request whose body is larger than `limit`, before
    the app parses it: at once when Content-Length says so, otherwise as soon as the bytes read
    pass the bound. It holds at most that many bytes. It looks only at requests for which
    `applies(scope)` is true (by default those on /api/). Chunk uploads
    (application/octet-stream) are not JSON and stream through untouched.

    `limit=None` means `MAX_JSON_BODY_BYTES`, read at each request (W and T use it)."""

    def __init__(self, app: ASGIApp, *, limit: int | None = None,
                 applies: Callable[[Scope], bool] = _is_api) -> None:
        self.app = app
        self.limit = limit
        self.applies = applies

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not (
            scope["type"] == "http"
            and scope["method"] in _BODY_METHODS
            and self.applies(scope)
            and [_media_type(v) for v in _header_values(scope, b"content-type")]
            == ["application/json"]
        ):
            await self.app(scope, receive, send)
            return
        limit = MAX_JSON_BODY_BYTES if self.limit is None else self.limit
        if any(v.strip().isdigit() and int(v) > limit
               for v in _header_values(scope, b"content-length")):
            await self._refuse(scope, receive, send)
            return
        if is_ingest(scope):
            # No byte of the Shortcut's body is read before its JWT and token are checked: the
            # route bounds its JSON as it reads, after `require_shortcut` (shortcut.py).
            await self.app(scope, receive, send)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return  # the client went away
            body += message.get("body", b"")
            if len(body) > limit:
                await self._refuse(scope, receive, send)
                return
            if not message.get("more_body", False):
                break
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if replayed:
                return await receive()
            replayed = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send) -> None:
        status, code, message = BODY_TOO_LARGE
        response = JSONResponse({"error": {"code": code, "message": message}}, status_code=status)
        await response(scope, receive, send)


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
                    if "x-content-type-options" not in headers:  # file responses set their own
                        headers["X-Content-Type-Options"] = "nosniff"
                else:
                    headers["Content-Security-Policy"] = CSP
                    headers["X-Content-Type-Options"] = "nosniff"
                    headers["Referrer-Policy"] = "no-referrer"
            await send(message)

        await self.app(scope, receive, send_with_headers)


_NO_STORE = {"Cache-Control": "no-store"}
_UNROUTED = {
    404: ("not_found", "There is nothing here."),
    405: ("method_not_allowed", "This address does not take this method."),
}


async def unrouted_response(request: Request, exc: Exception) -> Response:
    """No route for this path (404) or this method (405): the error envelope, never stored.
    Any other HTTPException keeps FastAPI's own answer. Used by listeners T and M."""
    assert isinstance(exc, HTTPException)
    if exc.status_code not in _UNROUTED:
        return await http_exception_handler(request, exc)
    code, message = _UNROUTED[exc.status_code]
    return JSONResponse({"error": {"code": code, "message": message}},
                        status_code=exc.status_code, headers={**(exc.headers or {}), **_NO_STORE})


def internal_error_response(request: Request, exc: Exception) -> Response:
    """Handler for unhandled exceptions (Starlette's ServerErrorMiddleware calls it).

    API clients get the project's JSON error body; the exception text never leaves the server.
    The log names the route's pattern, not the path, which could carry whatever was typed.
    """
    route = getattr(request.scope.get("route"), "path", "(no route)")
    log.error("unhandled error on %s %s", request.method, route, exc_info=exc)
    if _is_api(request.scope):
        return JSONResponse(
            {"error": {"code": "internal", "message": "Something went wrong on the server."}},
            status_code=500,
        )
    return PlainTextResponse("Internal Server Error", status_code=500)
