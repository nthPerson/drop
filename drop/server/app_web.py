import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.types import ASGIApp

from drop.server import db, devices, downloads, routes_items, uploads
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
from drop.server.guards import MutationGuard, ResponseHeaders, internal_error_response
from drop.server.static import mount_web

# Every route under /api/v1 belongs on this router: its dependency makes `require_owner` run
# before any handler. Add routes here, never on the app directly. /healthz is the only exemption.
api = APIRouter(prefix="/api/v1", dependencies=[Depends(require_owner)])
api.include_router(devices.router)
api.include_router(uploads.router)
api.include_router(routes_items.router)
api.include_router(downloads.router)


@api.get("/me")
def me(
    request: Request,
    identity: Annotated[Identity, Depends(require_owner)],
    conn: Annotated[sqlite3.Connection, Depends(db.get_conn)],
) -> dict[str, Any]:
    settings = request.app.state.settings
    device = None
    if identity.device_id is not None:
        row = conn.execute(
            "SELECT id, name, kind FROM devices WHERE id = ?", (identity.device_id,)
        ).fetchone()
        device = dict(row) if row else None
    return {
        "email": identity.email,
        "device": device,
        "server": {
            "chunk_bytes": settings.chunk_bytes,
            "max_item_bytes": settings.max_item_bytes,
            "quota_bytes": settings.quota_bytes,
            "used_bytes": uploads.used_bytes(conn),
            "expiry_days": settings.expiry_days,
        },
    }


class _DropApp(FastAPI):
    def build_middleware_stack(self) -> ASGIApp:
        # Starlette puts ServerErrorMiddleware outside every add_middleware layer, so a 500
        # would skip ResponseHeaders. Wrapping the finished stack covers every response.
        return ResponseHeaders(super().build_middleware_stack())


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
        yield

    app = _DropApp(
        title="Drop", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.state.settings = settings
    app.state.blobs = BlobStore(settings.data_dir / "blobs")
    app.state.broker = Broker()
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
    app.add_middleware(MutationGuard, public_origin=settings.public_origin)

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

    app.include_router(api)
    mount_web(app, settings.web_dist)
    return app
