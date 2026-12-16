import asyncio
import contextlib
import logging
import sqlite3
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.responses import JSONResponse
from starlette.types import ASGIApp

from drop.common.paths import MAX_DEPTH, MAX_MANIFEST_ENTRIES, MAX_SEGMENT_BYTES
from drop.server import (
    connector,
    db,
    devices,
    downloads,
    enrollment,
    items,
    push,
    routes_deliveries,
    routes_items,
    search,
    shortcut,
    sweeper,
    uploads,
)
from drop.server.access import (
    AccessVerifier,
    Identity,
    SignedOut,
    require_owner,
    signed_out_response,
)
from drop.server.blobs import BlobStore
from drop.server.config import Settings
from drop.server.errors import ApiError, api_error_response, validation_error_response
from drop.server.events import Broker
from drop.server.guards import (
    JsonBodyLimit,
    MutationGuard,
    ResponseHeaders,
    internal_error_response,
)
from drop.server.presence import Presence, record_presence
from drop.server.static import mount_web

log = logging.getLogger(__name__)

# Every route under /api/v1 belongs on this router: its dependency makes `require_owner` run
# before any handler. Add routes here, never on the app directly. /healthz is the only exemption.
api = APIRouter(prefix="/api/v1", dependencies=[Depends(require_owner)])
api.include_router(devices.router)
api.include_router(uploads.router)
api.include_router(routes_items.router)
api.include_router(routes_deliveries.router)
api.include_router(downloads.router)
api.include_router(enrollment.web_router)
api.include_router(connector.router)
api.include_router(push.router)
api.include_router(shortcut.router)


@api.get("/me")
def me(
    request: Request,
    identity: Annotated[Identity, Depends(require_owner)],
    conn: Annotated[sqlite3.Connection, Depends(db.get_conn)],
) -> dict[str, Any]:
    device = None
    if identity.device_id is not None:
        row = conn.execute(
            "SELECT id, name, kind FROM devices WHERE id = ?", (identity.device_id,)
        ).fetchone()
        device = dict(row) if row else None
    return {
        "email": identity.email,
        "device": device,
        "server": server_info(request.app.state.settings, conn),
        "counts": {"pinned": items.pinned_count(conn),
                   "unread": items.unread_count(conn, identity.device_id)},
    }


def server_info(settings: Settings, conn: sqlite3.Connection) -> dict[str, Any]:
    """The limits and usage a client needs before sending: the `server` object of `/me`."""
    return {
        "chunk_bytes": settings.chunk_bytes,
        "max_item_bytes": settings.max_item_bytes,
        "quota_bytes": settings.quota_bytes,
        "used_bytes": uploads.used_bytes(conn),
        "expiry_days": settings.expiry_days,
        # so a client can refuse a folder before uploading it (drop.common.paths)
        "max_manifest_entries": MAX_MANIFEST_ENTRIES,
        "max_path_depth": MAX_DEPTH,
        "max_segment_bytes": MAX_SEGMENT_BYTES,
        # where the feed is, for the Windows tray and toasts: the configured origin as it is
        "web_url": settings.public_origin,
        # "fts" (the trigram index) or "like" (this SQLite has none): how `q` is answered
        "search": search.mode(),
    }


class _DropApp(FastAPI):
    def build_middleware_stack(self) -> ASGIApp:
        # Starlette puts ServerErrorMiddleware outside every add_middleware layer, so a 500
        # would skip ResponseHeaders. Wrapping the finished stack covers every response.
        return ResponseHeaders(super().build_middleware_stack())


def _add_presence(app: FastAPI, settings: Settings) -> None:
    """The process's presence registry (T is given the same one), and the single thread that
    records its transitions in order."""
    presence = Presence()
    writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="presence")
    broker = app.state.broker

    def on_change(device_id: str, online: bool) -> None:
        try:
            writer.submit(record_presence, settings, broker, device_id, online)
        except RuntimeError:  # shutting down: the writer takes no more
            log.info("presence change not recorded: shutting down, device=%s", device_id)

    presence.on_change = on_change
    app.state.presence = presence
    app.state.presence_writer = writer


def build_web_app(
    settings: Settings, *, fetch_jwks: Callable[[], dict] | None = None
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        conn = db.connect(settings.data_dir / "drop.db")
        try:
            db.migrate(conn)
        finally:
            conn.close()
        tasks: list[asyncio.Task[None]] = []
        if settings.env != "test":
            # The notifier first: its cursor is the newest event before the first sweep.
            tasks.append(asyncio.create_task(push.run_notifier(app.state)))
            tasks.append(asyncio.create_task(
                sweeper.run_forever(app.state, interval_s=sweeper.SWEEP_INTERVAL_S)
            ))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            app.state.presence_writer.shutdown(wait=True)

    app = _DropApp(
        title="Drop", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.state.settings = settings
    app.state.blobs = BlobStore(settings.data_dir / "blobs")
    app.state.broker = Broker()
    _add_presence(app, settings)
    if settings.auth_mode == "access":
        app.state.access_verifier = AccessVerifier(
            settings.access_team_domain,
            settings.access_aud,
            settings.owner_emails,
            fetch_jwks=fetch_jwks,
        )
    app.add_exception_handler(SignedOut, signed_out_response)
    app.add_exception_handler(Exception, internal_error_response)
    app.add_exception_handler(ApiError, api_error_response)
    app.add_exception_handler(RequestValidationError, validation_error_response)
    app.add_middleware(JsonBodyLimit)  # inside MutationGuard: a refused request is never read
    app.add_middleware(MutationGuard, public_origin=settings.public_origin)

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/readyz")
    def readyz(request: Request) -> JSONResponse:
        # Not under /api and not owner-checked, like /healthz: it only says whether the server
        # can take writes and has room, and names no item.
        body: dict[str, Any] = {
            "ok": False,
            "used_bytes": None,
            "quota_bytes": settings.quota_bytes,
            "last_sweep_at": getattr(request.app.state, "last_sweep_at", None),
        }
        try:
            conn = db.connect(settings.data_dir / "drop.db")
            try:
                # A real write, rolled back: a read-only or locked database fails here.
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        "INSERT INTO schema_version (version, applied_at) VALUES (-1, '')"
                    )
                finally:
                    conn.execute("ROLLBACK")
                body["used_bytes"] = uploads.used_bytes(conn)
            finally:
                conn.close()
        except (sqlite3.Error, OSError):
            return JSONResponse(body, status_code=503)
        body["ok"] = body["used_bytes"] < settings.quota_bytes
        return JSONResponse(body, status_code=200 if body["ok"] else 503)

    app.include_router(api)
    # The one route under /api/v1 outside `api`: the iPhone Shortcut's, behind `require_shortcut`.
    app.include_router(shortcut.ingest_router)
    mount_web(app, settings.web_dist)
    return app
