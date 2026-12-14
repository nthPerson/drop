from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from drop.server import db
from drop.server.config import Settings


def build_web_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        conn = db.connect(settings.data_dir / "drop.db")
        try:
            db.migrate(conn)
        finally:
            conn.close()
        yield

    app = FastAPI(
        title="Drop", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.state.settings = settings

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

    return app
