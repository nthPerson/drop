from fastapi import FastAPI

from drop.server.config import Settings


def build_web_app(settings: Settings) -> FastAPI:
    app = FastAPI(title="Drop", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

    return app
