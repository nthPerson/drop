import os
import socket

import uvicorn
from fastapi import FastAPI

from drop.server.app_web import build_web_app
from drop.server.config import Settings
from drop.server.events import Broker
from drop.server.logs import configure_logging

PORT = 8760
# Below Compose's stop_grace_period (20 s), so the lifespan cleanup runs before any SIGKILL.
GRACEFUL_SHUTDOWN_S = 10


def create_app() -> FastAPI:
    """The app configured from the environment; also `uvicorn --factory` target (the e2e test)."""
    configure_logging(os.environ)
    return build_web_app(Settings.from_env(os.environ))


def bind_host(env: str) -> str:
    """All interfaces only in the container (prod), where Compose keeps the port private."""
    return "0.0.0.0" if env == "prod" else "127.0.0.1"


class _Server(uvicorn.Server):
    """Ends the open event streams as soon as shutdown starts; otherwise each would hold the
    shutdown until the graceful timeout cancels it."""

    def __init__(self, config: uvicorn.Config, broker: Broker) -> None:
        super().__init__(config)
        self._broker = broker

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._broker.close()
        await super().shutdown(sockets)


def main() -> None:
    settings = Settings.from_env(os.environ)
    configure_logging(os.environ, uvicorn=True)
    app = build_web_app(settings)
    config = uvicorn.Config(
        app,
        host=bind_host(settings.env),
        port=PORT,
        workers=1,
        log_config=None,  # configured above
        access_log=settings.env != "prod",
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
    )
    _Server(config, app.state.broker).run()


if __name__ == "__main__":
    main()
