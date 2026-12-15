"""Listener M: the Claude connector's MCP endpoint, on its own socket (8762) in the same process
as W and T (contract C1).

It serves `POST /mcp` and `GET /healthz`, nothing else: no web app, no `/api/`, no `/client/`.
`GET` and `DELETE` on `/mcp` exist only to answer 405 once the token is checked. Every route but
`/healthz` requires the connector's bearer token (`require_connector`); who is calling comes from
that token alone, never from a header that names a device. The header and its shape are checked
by `_connector_token` before a database connection is opened, and a failed check answers the
same 401 whatever the reason.

The ASGI stack, outer to inner: `McpHeaders` (around the finished stack, so a 500 carries the
headers too) → `McpGuard` (Origin) → FastAPI. M is the one listener the internet reaches without
Cloudflare Access in front, so no layer reads a body before the token is checked: there is no
`JsonBodyLimit` here. `_json_body`, which runs after `require_connector`, bounds the body itself
(`MAX_MCP_BODY_BYTES`). The POST handler hands the body to `mcp_protocol.handle` with the tools
`app.state.tools_factory` builds for the request.
"""

import logging
import os
import re
import sqlite3
import traceback
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from drop.common.timeutil import from_iso, now_utc, to_iso
from drop.server import connector, db, mcp_protocol, mcp_registry, mcp_tools
from drop.server.access import Identity
from drop.server.blobs import BlobStore
from drop.server.config import Settings
from drop.server.enrollment import token_hash
from drop.server.errors import ApiError, api_error_response, validation_error_response
from drop.server.events import Broker, EventLog
from drop.server.guards import (
    BODY_TOO_LARGE,
    _header_values,
    content_type_refusal,
    unrouted_response,
)
from drop.server.presence import Presence

log = logging.getLogger(__name__)

# The MCP transport's DNS-rebinding rule: an Origin that is present and not one of these is
# refused. Server-to-server calls (Claude's) send none.
ALLOWED_ORIGINS = frozenset({"https://claude.ai", "https://claude.com"})

# The largest legitimate message is a drop_post of 20,000 characters with a title, each
# character at most 12 bytes once JSON-escaped, about 250 KB; twice that leaves room for the rest.
MAX_MCP_BODY_BYTES = 524_288

_LAST_SEEN_EVERY = timedelta(seconds=60)
_DIGITS = re.compile(r"[0-9]+")
_INTERNAL = {"error": {"code": "internal", "message": "Something went wrong on the server."}}
_PACKAGE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # drop/

Conn = Annotated[sqlite3.Connection, Depends(db.get_conn)]


class _BadToken(Exception):
    """No valid connector token; answered by `_bad_token_response`, the same for every reason."""


def _bad_token_response(_request: Request, _exc: Exception) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "bad_token", "message": "The connector's token is not valid."}},
        status_code=401,
        headers={"WWW-Authenticate": 'Bearer realm="drop"'},
    )


def _connector_token(request: Request) -> str:
    """The token of the request's one `Authorization: Bearer` header, if it has the connector
    token's shape (C1 steps 1-4). No database access: a request without a well-formed token never
    reaches SQLite. The query string is never read."""
    values = request.headers.getlist("authorization")
    scheme, _, value = values[0].partition(" ") if len(values) == 1 else ("", "", "")
    if scheme.lower() != "bearer" or not connector.CONNECTOR_TOKEN.fullmatch(value):
        log.info("connector token refused: malformed")
        raise _BadToken
    return value


def require_connector(
    request: Request,
    token: Annotated[str, Depends(_connector_token)],
    conn: Annotated[sqlite3.Connection, Depends(db.get_conn)],
) -> Identity:
    """The live connector, if `token` is its token (hashes compared in constant time). FastAPI
    resolves `_connector_token` before `get_conn` opens a connection. Notes when the token was
    last used, at most once a minute, and only while the presented token is still the live one:
    a request let in just before "Replace" must not make the new token look used."""
    row = connector.connector_for_token(conn, token)
    if row is None:
        log.info("connector token refused: unknown")
        raise _BadToken
    presented = token_hash(token)
    now = now_utc()
    seen = row["last_seen_at"]
    if seen is None or now - from_iso(seen) > _LAST_SEEN_EVERY:
        with db.tx(conn):
            conn.execute(
                "UPDATE devices SET last_seen_at = ? WHERE id = ? AND kind = 'connector'"
                " AND revoked_at IS NULL AND token_hash = ?",
                (to_iso(now), row["id"], presented),
            )
    return Identity(email="", device_id=row["id"], token_hash=presented)


class McpGuard:
    """Pure ASGI: refuses, before routing, a request whose `Origin` is present and not in
    `ALLOWED_ORIGINS` (two `Origin` headers count as not allowed)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            origins = _header_values(scope, b"origin")
            if origins and (len(origins) != 1 or origins[0] not in ALLOWED_ORIGINS):
                log.info("mcp request refused: bad_origin")
                response = JSONResponse(
                    {"error": {"code": "bad_origin",
                               "message": "Requests from this site are not accepted."}},
                    status_code=403,
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


class McpHeaders:
    """Pure ASGI: every answer of listener M is private, never stored, never sniffed and sends no
    referrer. Outermost, it is also where the exception Starlette raises again after a 500 stops,
    so the server never logs its text."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "private, no-store"
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:  # noqa: BLE001 - already answered and logged by `_internal`
            # Starlette answers an unhandled exception with `_internal`'s 500 and then raises it
            # again "so the server can log it". uvicorn would log the traceback, message
            # included, and the message can quote what was sent or stored. It ends here.
            return


class _McpApp(FastAPI):
    def build_middleware_stack(self) -> ASGIApp:
        # Starlette puts ServerErrorMiddleware outside every add_middleware layer, so a 500 would
        # skip the headers. Wrapping the finished stack covers every response.
        return McpHeaders(super().build_middleware_stack())


def _internal(request: Request, exc: Exception) -> Response:
    """Any unhandled exception on M: C1's 500 body on every path. The log names the route's
    pattern, never the path, which could carry whatever was sent; and the exception's type and
    where it was raised, never its message or traceback, which can quote what was sent or
    stored (an exception message often holds the value that failed to parse)."""
    route = getattr(request.scope.get("route"), "path", "(no route)")
    frames = traceback.extract_tb(exc.__traceback__)
    frames = [f for f in frames if f.filename.startswith(_PACKAGE)] or frames  # ours, if any
    where = f"{os.path.basename(frames[-1].filename)}:{frames[-1].lineno}" if frames else "?"
    log.error("unhandled error on %s %s error=%s at=%s", request.method, route,
              type(exc).__name__, where)
    return JSONResponse(_INTERNAL, status_code=500)


# Every route here needs the connector token. /healthz, on the app itself, is the only exemption.
router = APIRouter(dependencies=[Depends(require_connector)])


async def _json_body(request: Request) -> bytes:
    """The JSON body, at most `MAX_MCP_BODY_BYTES`. It runs after the router's
    `require_connector`, so no byte of a body is read before the token is checked. A
    `Content-Length` over the bound is refused at once; a body without one is counted as it
    arrives and refused as soon as it passes the bound, holding no more than that."""
    refusal = content_type_refusal(request.scope)
    if refusal is not None:
        raise ApiError(*refusal)
    if any(_DIGITS.fullmatch(v.strip()) and int(v) > MAX_MCP_BODY_BYTES
           for v in request.headers.getlist("content-length")):
        raise ApiError(*BODY_TOO_LARGE)
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_MCP_BODY_BYTES:
            raise ApiError(*BODY_TOO_LARGE)
    return bytes(body)


@router.post("/mcp")
def post_mcp(
    request: Request,
    identity: Annotated[Identity, Depends(require_connector)],
    raw: Annotated[bytes, Depends(_json_body)],
    conn: Conn,
) -> Response:
    # A plain def: it runs in the thread pool, as the tools read and write the database.
    state = request.app.state
    assert identity.device_id is not None and identity.token_hash is not None
    ctx = mcp_tools.ToolContext(
        conn=conn,
        events=EventLog(conn, state.broker),
        blobs=state.blobs,
        settings=state.settings,
        presence=state.presence,
        connector_id=identity.device_id,
        token_hash=identity.token_hash,
        now=now_utc(),
    )
    headers: dict[str, list[str]] = {}
    for name, value in request.headers.raw:
        key = name.decode("latin-1").lower()
        if key != "authorization":  # the dispatcher and the tools never see the token
            headers.setdefault(key, []).append(value.decode("latin-1"))
    reply = mcp_protocol.handle(raw, headers, state.tools_factory(ctx))
    if reply.body is None:
        return Response(status_code=202)
    return JSONResponse(reply.body, status_code=reply.status)


@router.api_route("/mcp", methods=["GET", "DELETE"])
def mcp_other_methods() -> Response:
    # Stateless: no event stream to open (GET) and no session to end (DELETE).
    raise HTTPException(status_code=405, headers={"Allow": "POST"})


def build_mcp_app(
    settings: Settings, *, broker: Broker, blobs: BlobStore, presence: Presence
) -> FastAPI:
    """Listener M over W's `broker`, `blobs` and `presence`: one feed, one device list. It has no
    lifespan: `main` migrates the database before any listener starts."""
    app = _McpApp(title="Drop MCP", docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=False)
    app.state.settings = settings
    app.state.blobs = blobs
    app.state.broker = broker
    app.state.presence = presence
    app.state.tools_factory = lambda ctx: mcp_tools.registry(ctx, mcp_registry.TOOLS)
    app.add_exception_handler(_BadToken, _bad_token_response)
    app.add_exception_handler(Exception, _internal)
    app.add_exception_handler(ApiError, api_error_response)
    app.add_exception_handler(RequestValidationError, validation_error_response)
    app.add_exception_handler(HTTPException, unrouted_response)
    # No JsonBodyLimit: it would read a body before the token is checked (see `_json_body`).
    app.add_middleware(McpGuard)
    app.include_router(router)

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

    return app
