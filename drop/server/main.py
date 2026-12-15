import asyncio
import contextlib
import os
import socket
from collections.abc import Iterator
from types import FrameType

import uvicorn
from fastapi import FastAPI

from drop.server import db
from drop.server.app_mcp import build_mcp_app
from drop.server.app_tailnet import build_tailnet_app
from drop.server.app_web import build_web_app
from drop.server.config import Settings
from drop.server.events import Broker
from drop.server.logs import configure_logging

# Below Compose's stop_grace_period (20 s), so the lifespan cleanup runs before any SIGKILL.
GRACEFUL_SHUTDOWN_S = 10


def create_app() -> FastAPI:
    """Listener W configured from the environment; also `uvicorn --factory` target (the e2e
    test)."""
    configure_logging(os.environ)
    return build_web_app(Settings.from_env(os.environ))


def bind_host(env: str) -> str:
    """All interfaces only in the container (prod), where Compose keeps the port private."""
    return "0.0.0.0" if env == "prod" else "127.0.0.1"


class _Server(uvicorn.Server):
    """One listener of a group that starts and stops together. Ends the open event streams as
    soon as shutdown starts; otherwise each would hold the shutdown until the graceful timeout
    cancels it."""

    def __init__(self, config: uvicorn.Config, broker: Broker, group: list["_Server"]) -> None:
        super().__init__(config)
        self._broker = broker
        self._group = group

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        # One signal handler is installed for the whole process: stop every listener.
        for server in self._group:
            uvicorn.Server.handle_exit(server, sig, frame)

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        # serve_all captures signals once for the group. uvicorn's own capture, per server,
        # would restore the default handler and re-raise the signal as soon as the first
        # listener had stopped, killing the process while the others were still shutting down.
        yield

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._broker.close()
        await super().shutdown(sockets)


async def serve_all(servers: list[_Server]) -> None:
    """Runs the listeners until a signal stops them all; then re-raises that signal, as
    uvicorn does, so the process ends with it."""
    with uvicorn.Server.capture_signals(servers[0]):
        await asyncio.gather(*(server.serve() for server in servers))


def main() -> None:
    settings = Settings.from_env(os.environ)
    configure_logging(os.environ, uvicorn=True)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(settings.data_dir / "drop.db")
    try:
        db.migrate(conn)  # once, before any listener takes a request
    finally:
        conn.close()
    web = build_web_app(settings)
    # T and M share W's broker, blob store and presence: one process, one feed, one device list.
    tailnet = build_tailnet_app(settings, broker=web.state.broker, blobs=web.state.blobs,
                                presence=web.state.presence)
    mcp = build_mcp_app(settings, broker=web.state.broker, blobs=web.state.blobs,
                        presence=web.state.presence)
    group: list[_Server] = []
    for app, port in ((web, settings.web_port), (tailnet, settings.tailnet_port),
                      (mcp, settings.mcp_port)):
        config = uvicorn.Config(
            app,
            host=bind_host(settings.env),
            port=port,
            workers=1,
            log_config=None,  # configured above
            access_log=settings.env != "prod",
            timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
        )
        group.append(_Server(config, web.state.broker, group))
    # uvicorn's own loop choice (uvloop where installed), as Server.run would make it
    asyncio.run(serve_all(group), loop_factory=group[0].config.get_loop_factory())


if __name__ == "__main__":
    main()
