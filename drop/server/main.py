import os

import uvicorn
from fastapi import FastAPI

from drop.server.app_web import build_web_app
from drop.server.config import Settings


def create_app() -> FastAPI:
    """The app configured from the environment; also `uvicorn --factory` target (the e2e test)."""
    return build_web_app(Settings.from_env(os.environ))


def main() -> None:
    uvicorn.run(create_app(), host="0.0.0.0", port=8760, workers=1)


if __name__ == "__main__":
    main()
