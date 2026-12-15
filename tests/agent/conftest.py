import io
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from drop.agent.policy import save_config


@dataclass
class CliRun:  # the shape of `tests/conftest.py`'s, which cannot be imported from here
    code: int
    out: dict | str  # parsed JSON when `--json` was among the arguments
    err: str


@pytest.fixture
def agent_home(tmp_path):
    """A fake home folder."""
    home = tmp_path / "home"
    home.mkdir()
    return home


@pytest.fixture
def agent_environ(tmp_path, agent_home):
    return {"DROP_CONFIG_DIR": str(tmp_path / "cfg"), "DROP_TOKEN_STORE": "file",
            "HOME": str(agent_home), "USERPROFILE": str(agent_home),
            "APPDATA": str(agent_home / "AppData" / "Roaming")}


@pytest.fixture
def agent_cli(tailnet_app, agent_environ) -> Callable[..., CliRun]:
    """Runs `drop` in-process against listener T, with `agent_environ` (M1's `make_cli` passes
    no HOME, USERPROFILE or APPDATA)."""
    from drop.cli.main import main

    with TestClient(tailnet_app, base_url="http://127.0.0.1:8761") as http:
        def run(*argv: str, stdin: str | None = None) -> CliRun:
            out, err = io.StringIO(), io.StringIO()
            code = main(list(argv), http=http, environ=agent_environ,
                        stdin=io.StringIO(stdin or ""), stdout=out, stderr=err)
            text = out.getvalue()
            return CliRun(code, json.loads(text) if "--json" in argv else text, err.getvalue())

        yield run


@pytest.fixture
def policy_files(agent_environ, agent_home):
    """`agent.toml` with `inbox` and `downloads` under the fake home, both folders created."""
    config = Path(agent_environ["DROP_CONFIG_DIR"])
    inbox, downloads = agent_home / "Drop", agent_home / "Downloads"
    inbox.mkdir()
    downloads.mkdir()
    save_config(config, {"inbox": "~/Drop", "downloads": "~/Downloads"}, [], [])
    return SimpleNamespace(inbox=inbox, downloads=downloads, config=config)


@pytest.fixture
def fresh_status(agent_environ):
    """`write(**fields)`: writes `<DROP_CONFIG_DIR>/agent/status.json` as a running, connected
    systemd agent would (this process's pid, heartbeat now), with `fields` over those."""
    import os

    from drop.agent.files import agent_files
    from drop.agent.status import write_status
    from drop.common.timeutil import now_utc

    def write(**fields):
        path = agent_files(Path(agent_environ["DROP_CONFIG_DIR"])).status
        write_status(path, **{"pid": os.getpid(), "runs_as": "systemd", "connected": True,
                              "heartbeat_at": now_utc(), **fields})
        return path

    return write


AGENT_URL = "http://127.0.0.1:8761"


def _lark_dev_id(conn) -> str:
    return conn.execute(
        "SELECT id FROM devices WHERE name = 'lark-dev' AND revoked_at IS NULL").fetchone()["id"]


def _build_agent(api, config_dir: Path, policy, inbox: Path):
    """An `Agent` with a recording `perform` stub and a `sleep` that records instead of waiting
    (and fails a test whose agent would back off for ever)."""
    from drop.agent.files import agent_files
    from drop.agent.journal import Journal
    from drop.agent.model import DeliveryResult
    from drop.agent.runner import Agent

    files = agent_files(config_dir)

    def perform(c):
        agent.performed.append(c)
        if agent.perform_raises is not None:
            raise agent.perform_raises
        entries = c.item.get("entries") or [{"path": "item.txt"}]
        name = entries[0]["path"].split("/")[0]
        return DeliveryResult(str(inbox / name), [name], [])

    def sleep(seconds):
        agent.sleeps.append(seconds)
        if len(agent.sleeps) > 50:
            raise AssertionError("the agent kept backing off")

    agent = Agent(api, Journal(files.journal), perform, policy=policy, runs_as="foreground",
                  status_path=files.status, sleep=sleep)
    agent.performed, agent.perform_raises, agent.sleeps = [], None, []
    return agent


@pytest.fixture
def agent(enrolled_cli, tailnet_app, policy_files, tmp_path, agent_environ, monkeypatch):
    """An `Agent` for `lark-dev` on listener T, in-process, with a recording `perform` stub
    (`agent.performed`, `agent.perform_raises`) and a recording `sleep` (`agent.sleeps`)."""
    from drop.agent.api import AgentApi
    from drop.agent.policy import load_policy
    from drop.cli.api import ApiClient
    from drop.cli.config import FileTokenStore
    from drop.server import events

    monkeypatch.setattr(events, "MAX_STREAM_S", 2.0)  # a stream a failing test leaves open ends
    config_dir = Path(agent_environ["DROP_CONFIG_DIR"])
    token = FileTokenStore(config_dir, AGENT_URL).get()
    policy = load_policy(policy_files.config, environ=agent_environ)
    with TestClient(tailnet_app, base_url=AGENT_URL) as http:
        api = AgentApi(ApiClient(AGENT_URL, token, http=http))
        yield _build_agent(api, config_dir, policy, policy_files.inbox)


@pytest.fixture
def deliver_to_machine(dclient, upload_bytes, conn):
    """`deliver(name, data, **dest)`: a file item delivered to lark-dev (its inbox unless `dest`
    says otherwise), posted on W; returns the delivery."""
    def deliver(name: str, data: bytes, **dest):
        sha = upload_bytes(dclient, data)
        target = {"to": _lark_dev_id(conn), "mode": "folder", "root": "inbox", "sub": "", **dest}
        r = dclient.post("/api/v1/items", json={
            "kind": "file", "entries": [{"path": name, "sha256": sha, "size": len(data)}],
            "deliver": target})
        assert r.status_code == 201, r.text
        return r.json()["deliveries"][0]

    return deliver


@pytest.fixture
def stop_after_first_drain(agent):
    """An event set once the agent's first `drain` has returned (or raised)."""
    import threading

    stop = threading.Event()
    drain = agent.drain

    def first_drain():
        try:
            return drain()
        finally:
            stop.set()

    agent.drain = first_drain
    return stop


@pytest.fixture
def agent_with_dead_transport(policy_files, agent_environ):
    """An `Agent` whose every request fails to connect (M1's `unreachable`, exit 4)."""
    import httpx

    from drop.agent.api import AgentApi
    from drop.agent.policy import load_policy
    from drop.cli.api import ApiClient

    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    policy = load_policy(policy_files.config, environ=agent_environ)
    with httpx.Client(transport=httpx.MockTransport(refuse)) as http:
        api = AgentApi(ApiClient(AGENT_URL, "token", http=http))
        yield _build_agent(api, Path(agent_environ["DROP_CONFIG_DIR"]), policy,
                           policy_files.inbox)
