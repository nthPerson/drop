"""Listener T: the API the command-line client (and, from M2, the per-machine agents) use over
the tailnet, on its own socket (8761) in the same process as W.

Who the caller is comes from which socket accepted the request and the device token presented
there, never from a header a client could set: W's Access JWT and `X-Drop-Device` mean nothing
here, and a device token means nothing on W. T serves only the routes below and answers 404 for
everything else (no web app, no health checks).

The M0 routers (uploads, items, downloads) each declare `Depends(require_owner)`. On T that
dependency *is* the device check (`device_auth.require_device`, re-exported here), so
`build_tailnet_app` overrides `require_owner` with `require_device` rather than duplicating the
routes: they run unchanged and see an `Identity` whose `device_id` is the machine's. The agent's
routes (`routes_agent`) exist on T alone.
"""

import logging
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from drop.common.timeutil import now_utc
from drop.common.version import VERSION, parse_version
from drop.server import db, downloads, routes_agent, routes_deliveries, routes_items, uploads
from drop.server.access import Identity, SignedOut, require_owner, signed_out_response
from drop.server.app_web import _DropApp, server_info
from drop.server.blobs import BlobStore
from drop.server.client_dist import find_wheel
from drop.server.config import Settings
from drop.server.device_auth import require_device
from drop.server.devices import list_all
from drop.server.enrollment import FailureLimiter, redeem_code
from drop.server.errors import ApiError, api_error_response, validation_error_response
from drop.server.events import Broker, EventLog
from drop.server.guards import (
    _SAFE_METHODS,
    JsonBodyLimit,
    _header_values,
    _is_api,
    content_type_refusal,
    internal_error_response,
)
from drop.server.presence import Presence

log = logging.getLogger(__name__)

MIN_CLIENT_VERSION = "0.2.0"
_MIN_CLIENT = parse_version(MIN_CLIENT_VERSION)
_WHEEL_PREFIX, _WHEEL_SUFFIX = "nth_drop-", "-py3-none-any.whl"
_NO_STORE = {"Cache-Control": "no-store"}

Conn = Annotated[sqlite3.Connection, Depends(db.get_conn)]


def _versions() -> dict[str, str]:
    return {"version": VERSION, "min_client_version": MIN_CLIENT_VERSION}


class TailnetGuard:
    """Pure ASGI: refuses, before any route runs, a request from another tailnet user, from a
    browser, from a client older than `MIN_CLIENT_VERSION`, or a mutation that is not JSON."""

    def __init__(self, app: ASGIApp, tailnet_users: frozenset[str]) -> None:
        self.app = app
        self.tailnet_users = tailnet_users

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            refusal = self._refusal(scope)
            if refusal is not None:
                log.info("tailnet request refused: %s", refusal.code)
                response = JSONResponse(
                    {"error": {"code": refusal.code, "message": refusal.message,
                               **refusal.extra}},
                    status_code=refusal.status,
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

    def _refusal(self, scope: Scope) -> ApiError | None:
        # Tailscale serve sets the login of the tailnet user behind the request; a tagged node
        # has none, so a missing header is allowed.
        logins = _header_values(scope, b"tailscale-user-login")
        if len(logins) > 1 or (logins and logins[0].strip().lower() not in self.tailnet_users):
            return ApiError(403, "wrong_user", "This tailnet user may not use this server.")
        if _header_values(scope, b"origin") or _header_values(scope, b"sec-fetch-site"):
            return ApiError(403, "browser_refused",
                            "Browsers cannot use this address. Open the web app instead.")
        versions = _header_values(scope, b"drop-client-version")
        if versions:
            version = parse_version(versions[0]) if len(versions) == 1 else None
            if version is None or version < _MIN_CLIENT:
                return ApiError(426, "client_too_old",
                                "This client is older than the server accepts. Reinstall it.",
                                min_version=MIN_CLIENT_VERSION)
        if scope["method"] not in _SAFE_METHODS and _is_api(scope):
            refusal = content_type_refusal(scope)
            if refusal is not None:
                return ApiError(*refusal)
        return None


# Every route here needs a device token. Add token-free routes to `token_free` instead.
api = APIRouter(prefix="/api/v1", dependencies=[Depends(require_device)])
api.include_router(uploads.router)
api.include_router(routes_items.router)
api.include_router(routes_deliveries.router)
api.include_router(downloads.router)


@api.get("/me")
def me(
    request: Request,
    identity: Annotated[Identity, Depends(require_device)],
    conn: Conn,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT id, name, kind FROM devices WHERE id = ?", (identity.device_id,)
    ).fetchone()
    return {
        "device": dict(row),
        "server": {**server_info(request.app.state.settings, conn), **_versions()},
    }


@api.get("/devices")
def devices(request: Request, conn: Conn) -> dict[str, list[dict[str, Any]]]:
    return {"devices": list_all(conn, request.app.state.presence)}


# The only routes without a device token: installing the client, and enrolling a machine with
# a one-time code (rate limited by failures).
token_free = APIRouter()


@token_free.post("/api/v1/enroll", status_code=201)
def enroll(
    request: Request, body: Annotated[dict[str, Any], Body()], conn: Conn
) -> dict[str, Any]:
    limiter: FailureLimiter = request.app.state.enroll_limiter
    if limiter.blocked():
        raise ApiError(429, "too_many_attempts",
                       "Too many wrong codes. Wait ten minutes and try again.")
    platform = body.get("platform")
    if not isinstance(platform, str):
        raise ApiError(422, "bad_platform", "A platform is text, such as 'linux'.")
    # Checked before the code is looked up, so a bad body never spends a code.
    replace = body.get("replace", False)
    if not isinstance(replace, bool):
        raise ApiError(422, "bad_replace", "replace is true or false.")
    state = request.app.state
    try:
        # redeem_code refuses a code or name that is not a string itself.
        enrolled = redeem_code(conn, body.get("code"), body.get("name"), platform, now_utc(),
                               replace=replace, events=EventLog(conn, state.broker))
    except ApiError as exc:
        if exc.code == "bad_code":
            limiter.record_failure()
        raise
    if enrolled.replaced:
        # After the commit: the old token's streams end; one opened with the new token later
        # takes a ticket after this and stays.
        state.presence.kick(enrolled.device["id"])
    return {
        "device": enrolled.device,
        "token": enrolled.token,
        "replaced": enrolled.replaced,
        "server": _versions(),
    }


def _no_client(code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message}}, status_code=404, headers=_NO_STORE
    )


@token_free.get("/client/")
def client_index(request: Request) -> JSONResponse:
    wheel = find_wheel(request.app.state.settings.client_dir)
    if wheel is None:
        return _no_client("no_client", "This server offers no client to install.")
    version = wheel.name.removeprefix(_WHEEL_PREFIX).removesuffix(_WHEEL_SUFFIX)
    return JSONResponse({"version": version, "wheel": wheel.name}, headers=_NO_STORE)


@token_free.get("/client/{filename}")
def client_wheel(request: Request, filename: str) -> Response:
    # Only the one wheel, by its exact name: `filename` never becomes a path.
    wheel = find_wheel(request.app.state.settings.client_dir)
    if wheel is None or filename != wheel.name:
        return _no_client("not_found", "There is nothing here.")
    return FileResponse(
        wheel, media_type="application/octet-stream", filename=wheel.name, headers=_NO_STORE
    )


_UNROUTED = {
    404: ("not_found", "There is nothing here."),
    405: ("method_not_allowed", "This address does not take this method."),
}


async def _unrouted_response(request: Request, exc: Exception) -> Response:
    """No route for this path (404) or this method (405): the error envelope, never stored.
    Any other HTTPException keeps FastAPI's own answer."""
    assert isinstance(exc, HTTPException)
    if exc.status_code not in _UNROUTED:
        return await http_exception_handler(request, exc)
    code, message = _UNROUTED[exc.status_code]
    return JSONResponse({"error": {"code": code, "message": message}},
                        status_code=exc.status_code, headers={**(exc.headers or {}), **_NO_STORE})


def build_tailnet_app(
    settings: Settings, *, broker: Broker, blobs: BlobStore, presence: Presence | None = None
) -> FastAPI:
    """Listener T over W's `broker`, `blobs` and `presence`, so both listeners serve one feed
    and one device list (alone, as in tests, it has a presence of its own). It has no
    lifespan: `main` migrates the database before either listener starts, and the sweeper
    runs in W's."""
    app = _DropApp(title="Drop tailnet", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.blobs = blobs
    app.state.broker = broker
    app.state.presence = Presence() if presence is None else presence
    app.state.item_origin = "cli"
    app.state.enroll_limiter = FailureLimiter()
    app.dependency_overrides[require_owner] = require_device
    app.add_exception_handler(SignedOut, signed_out_response)
    app.add_exception_handler(Exception, internal_error_response)
    app.add_exception_handler(ApiError, api_error_response)
    app.add_exception_handler(RequestValidationError, validation_error_response)
    app.add_exception_handler(HTTPException, _unrouted_response)
    app.add_middleware(JsonBodyLimit)  # inside TailnetGuard: a refused request is never read
    app.add_middleware(TailnetGuard, tailnet_users=settings.tailnet_users)
    app.include_router(api)
    app.include_router(routes_agent.router)
    app.include_router(token_free)
    return app
