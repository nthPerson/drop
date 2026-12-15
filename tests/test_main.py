import asyncio
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from drop.server import db, main
from drop.server.events import Broker, EventLog, sse_frames


@pytest.fixture
def started(monkeypatch, tmp_path):
    """Runs main() with serve_all() replaced; returns what it was started with."""
    seen = {}

    async def serve_all(servers):
        conn = db.connect(tmp_path / "drop.db")
        try:
            seen["schema"] = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        finally:
            conn.close()
        seen["servers"] = servers
        seen["config"], seen["server"] = servers[0].config, servers[0]
        seen["loop"] = type(asyncio.get_running_loop())

    monkeypatch.setattr(main, "serve_all", serve_all)
    monkeypatch.setattr(main, "configure_logging", lambda *a, **k: seen.setdefault("logs", (a, k)))

    def start(**env):
        monkeypatch.setenv("DROP_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("DROP_OWNER_EMAILS", "o@example.com")
        monkeypatch.setenv("DROP_TAILNET_USERS", "o@example.com")
        if env["DROP_ENV"] != "prod":
            monkeypatch.setenv("DROP_AUTH_MODE", "dev")
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        main.main()
        return seen

    return start


def test_binds_all_interfaces_only_in_prod(started):
    prod = started(DROP_ENV="prod", DROP_ACCESS_TEAM_DOMAIN="t.example", DROP_ACCESS_AUD="a",
                   DROP_OWNER_EMAILS="o@example.com")
    assert [s.config.host for s in prod["servers"]] == ["0.0.0.0"] * 3
    assert [s.config.access_log for s in prod["servers"]] == [False] * 3


@pytest.mark.parametrize("env", ["dev", "test"])
def test_binds_loopback_outside_prod(started, env):
    servers = started(DROP_ENV=env)["servers"]
    assert [s.config.host for s in servers] == ["127.0.0.1"] * 3
    assert [s.config.access_log for s in servers] == [True] * 3


def test_three_listeners_share_one_broker_after_migrating(started):
    from drop.server.app_mcp import _McpApp

    seen = started(DROP_ENV="dev")
    web, tailnet, mcp = seen["servers"]
    assert (web.config.port, tailnet.config.port, mcp.config.port) == (8760, 8761, 8762)
    assert web.config.workers == tailnet.config.workers == mcp.config.workers == 1
    assert getattr(web.config.app.state, "item_origin", "web") == "web"
    assert tailnet.config.app.state.item_origin == "cli"
    assert isinstance(mcp.config.app, _McpApp) and mcp.config.app.state.tools_factory
    broker = web.config.app.state.broker
    for other in (tailnet, mcp):
        assert other.config.app.state.broker is broker
        assert other.config.app.state.blobs is web.config.app.state.blobs
        assert other.config.app.state.presence is web.config.app.state.presence
        assert other.config.app.state.settings is web.config.app.state.settings
    newest = max(int(p.name.split("_", 1)[0])
                 for p in (Path(db.__file__).parent / "migrations").glob("*.sql"))
    assert seen["schema"] == newest  # applied before either listener starts


def test_ports_come_from_the_environment(started):
    seen = started(DROP_ENV="dev", DROP_WEB_PORT="9100", DROP_TAILNET_PORT="9101",
                   DROP_MCP_PORT="9102")
    assert [s.config.port for s in seen["servers"]] == [9100, 9101, 9102]


def test_listeners_run_on_uvicorns_event_loop(started):
    seen = started(DROP_ENV="dev")
    factory = seen["config"].get_loop_factory()  # uvloop where installed, as uvicorn.run does
    loop = factory() if factory else asyncio.new_event_loop()
    try:
        assert seen["loop"] is type(loop)
    finally:
        loop.close()


def test_one_signal_stops_all_listeners(started):
    servers = started(DROP_ENV="dev")["servers"]
    assert not any(s.should_exit for s in servers)
    servers[0].handle_exit(signal.SIGTERM, None)
    assert all(s.should_exit for s in servers)


def test_shutdown_is_graceful_for_ten_seconds_and_logging_is_set_up(started):
    seen = started(DROP_ENV="dev")
    for server in seen["servers"]:
        config = server.config
        assert config.timeout_graceful_shutdown == 10
        assert config.log_config is None  # logging is configured by drop.server.logs
    assert seen["logs"][1] == {"uvicorn": True}


def test_shutdown_ends_event_streams_before_waiting_for_connections(started, monkeypatch):
    server = started(DROP_ENV="dev")["server"]
    order = []

    async def base_shutdown(self, sockets=None):
        order.append(("connections", server.config.app.state.broker.closed))

    monkeypatch.setattr(main.uvicorn.Server, "shutdown", base_shutdown)
    asyncio.run(server.shutdown())
    assert order == [("connections", True)]


def test_a_closed_broker_ends_open_streams(conn):
    broker = Broker()

    async def run():
        frames = sse_frames(EventLog(conn, broker), 0, ping_s=60)
        task = asyncio.ensure_future(anext(frames, None))
        await asyncio.sleep(0.1)
        assert not task.done()  # waiting for news
        broker.close()
        assert await asyncio.wait_for(task, 1) is None  # ended, nothing more
        assert await broker.wait(60) is True  # and nothing waits on a closed broker

    asyncio.run(run())


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _accepts(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_sigterm_stops_all_listeners(tmp_path):
    ports: list[int] = []
    while len(ports) < 3:
        port = _free_port()
        if port not in ports:
            ports.append(port)
    env = {**os.environ, "DROP_ENV": "test", "DROP_AUTH_MODE": "dev",
           "DROP_OWNER_EMAILS": "owner@example.com", "DROP_TAILNET_USERS": "owner@example.com",
           "DROP_DATA_DIR": str(tmp_path), "DROP_WEB_PORT": str(ports[0]),
           "DROP_TAILNET_PORT": str(ports[1]), "DROP_MCP_PORT": str(ports[2])}
    env.pop("DROP_WEB_DIST", None)
    with open(tmp_path / "server.log", "wb") as log:
        proc = subprocess.Popen([sys.executable, "-m", "drop.server.main"], env=env,
                                stdout=log, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 30
        while not all(_accepts(port) for port in ports):
            assert proc.poll() is None, (tmp_path / "server.log").read_text()
            assert time.monotonic() < deadline, "the listeners did not start"
            time.sleep(0.1)
        proc.send_signal(signal.SIGTERM)
        # uvicorn re-raises the signal once it has shut down gracefully
        assert proc.wait(timeout=15) == -signal.SIGTERM, (tmp_path / "server.log").read_text()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert not any(_accepts(port) for port in ports)
