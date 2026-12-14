import asyncio

import pytest

from drop.server import main
from drop.server.events import Broker, EventLog, sse_frames


@pytest.fixture
def started(monkeypatch, tmp_path):
    """Runs main() with the server's run() replaced; returns what it was started with."""
    seen = {}

    def run(self, sockets=None):
        seen["config"], seen["server"] = self.config, self

    monkeypatch.setattr(main._Server, "run", run)
    monkeypatch.setattr(main, "configure_logging", lambda *a, **k: seen.setdefault("logs", (a, k)))

    def start(**env):
        monkeypatch.setenv("DROP_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("DROP_OWNER_EMAILS", "o@example.com")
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
    assert prod["config"].host == "0.0.0.0"
    assert prod["config"].access_log is False


@pytest.mark.parametrize("env", ["dev", "test"])
def test_binds_loopback_outside_prod(started, env):
    assert started(DROP_ENV=env)["config"].host == "127.0.0.1"


def test_shutdown_is_graceful_for_ten_seconds_and_logging_is_set_up(started):
    seen = started(DROP_ENV="dev")
    config = seen["config"]
    assert config.timeout_graceful_shutdown == 10 and config.port == 8760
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
