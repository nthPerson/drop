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


# --- Task 7: the real `perform` -----------------------------------------------------------------


@pytest.fixture
def real_agent(agent):
    """Task 6b's `agent`, its `AgentApi`, journal and policy, built with the real `perform`
    (`drop.agent.deliver.perform`). `real_agent.perform_options` holds keyword arguments added
    to each call (`progress_every_s`, `platform`)."""
    from drop.agent import deliver
    from drop.agent.runner import Agent

    def perform(c):
        return deliver.perform(c, agent.policy, agent.api, host_url=AGENT_URL,
                               **real.perform_options)

    real = Agent(agent.api, agent.journal, perform, policy=agent.policy, runs_as="foreground",
                 status_path=agent.status_path, sleep=agent.sleep)
    real.perform_options = {}
    return real


@pytest.fixture
def post_files(dclient, upload_bytes, conn):
    """`post_files(files, executable=(), deliver=None)`: uploads each file and posts one item of
    them (`dir` when every path has a folder, else `file` or `files`), delivered to lark-dev with
    the destination fields in `deliver` when given; returns the item JSON."""
    def post(files: dict[str, bytes], *, executable=(), deliver: dict | None = None) -> dict:
        entries = [{"path": path, "sha256": upload_bytes(dclient, data), "size": len(data),
                    "mode_exec": path in executable} for path, data in files.items()]
        if all("/" in path for path in files):
            kind = "dir"
        else:
            kind = "file" if len(files) == 1 else "files"
        body = {"kind": kind, "entries": entries}
        if deliver is not None:
            body["deliver"] = {"to": _lark_dev_id(conn), "mode": "folder", "root": "inbox",
                               "sub": "", **deliver}
        r = dclient.post("/api/v1/items", json=body)
        assert r.status_code == 201, r.text
        return r.json()

    return post


@pytest.fixture
def send_dir(post_files):
    """`send_dir(files, **dest)`: the files as one item, delivered to lark-dev (its inbox unless
    `dest` says otherwise); returns the delivery."""
    def send(files: dict[str, bytes], **dest):
        return post_files(files, deliver=dest)["deliveries"][0]

    return send


@pytest.fixture
def send_big(send_dir):
    """`send_big(size, **dest)`: one file of `size` bytes, as `send_dir` sends it."""
    def send(size: int, **dest):
        return send_dir({"big.bin": bytes(i % 251 for i in range(size))}, **dest)

    return send


class FakeApi:
    """An in-memory stand-in for `AgentApi` that serves claimed deliveries the real server would
    never accept. `send(...)` queues one; `receipts` records every `complete` and `fail` sent,
    as `("complete", result)` or `("fail", code, message)`. Once `lost` is set, `progress`,
    `complete` and `fail` answer False, as the server's 409 `not_claimed` does for a claim it has
    taken back (and record nothing on its side)."""

    OMIT = object()  # `send(via=FakeApi.OMIT)`: a delivery without `requested_via`

    def __init__(self):
        self.on_renew = None
        self.queued: list = []
        self.served: dict[str, dict[int, bytes]] = {}
        self.receipts: list[tuple] = []
        self.progress_calls: list[int] = []
        self.lost = False
        self.chunk = 1 << 20  # bytes per `sink` call

    def send(self, files: dict[str, bytes], *, root="inbox", sub="", via="cli", mode="folder",
             kind=None, executable=(), mtime=None, entries=None, served=None, item_id=None):
        """Queues a delivery of `files` and returns it. `entries` replaces the entries made from
        `files`; `served` replaces the bytes served for each index; `item_id` the item's id."""
        import hashlib

        from drop.agent.model import Claimed
        from drop.common.ids import new_id

        item_id = new_id() if item_id is None else item_id
        if entries is None:
            entries = [{"idx": idx, "path": path, "type": "file", "size": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(), "mtime": mtime,
                        "mode_exec": path in executable}
                       for idx, (path, data) in enumerate(files.items())]
        if kind is None:
            kind = "dir" if files and all("/" in p for p in files) else "files"
        item = {"id": item_id, "kind": kind, "title": "", "text": None, "entries": entries}
        delivery = {"id": new_id(), "item_id": item_id, "mode": mode, "root": root, "sub": sub,
                    "status": "claimed", "attempt": 1, "requested_via": via}
        if via is self.OMIT:
            del delivery["requested_via"]
        self.served[item_id] = dict(enumerate(files.values())) if served is None else served
        self.queued.append(Claimed(delivery, item, new_id()))
        return delivery

    def pending(self):
        return [c.delivery for c in self.queued]

    def claim(self, delivery_id):
        for c in self.queued:
            if c.delivery["id"] == delivery_id:
                self.queued.remove(c)
                return c
        return None

    def progress(self, c, bytes_done):
        self.progress_calls.append(bytes_done)
        if self.on_renew is not None:
            self.on_renew()
        return not self.lost

    def complete(self, c, result):
        self.receipts.append(("complete", result))
        return not self.lost

    def fail(self, c, code, message):
        self.receipts.append(("fail", code, message))
        return not self.lost

    def fetch_file(self, item_id, idx, sink):
        data = self.served[item_id][idx]
        for at in range(0, len(data), self.chunk):
            sink(data[at:at + self.chunk])


@pytest.fixture
def fake_api():
    return FakeApi()


@pytest.fixture
def fake_agent(fake_api, tmp_path):
    """`fake_agent(policy, **perform_options)`: an `Agent` over `fake_api` with the real
    `perform`, its journal and status file under `tmp_path`."""
    from drop.agent import deliver
    from drop.agent.files import agent_files
    from drop.agent.journal import Journal
    from drop.agent.runner import Agent

    def make(policy, **perform_options):
        files = agent_files(tmp_path / "fake-agent")

        def perform(c):
            return deliver.perform(c, policy, fake_api, host_url=AGENT_URL, **perform_options)

        def sleep(seconds):
            raise AssertionError("the agent backed off")

        return Agent(fake_api, Journal(files.journal), perform, policy=policy,
                     runs_as="foreground", status_path=files.status, sleep=sleep)

    return make


@pytest.fixture
def lark_dev_id(enrolled_cli, conn):
    """The device id of lark-dev, the machine the agent fixtures run as."""
    return _lark_dev_id(conn)


@pytest.fixture
def home_policy(agent_home):
    """The fake home as root `home` (its deny list Linux's on every OS, so rows about
    `~/.config/autostart` hold on Windows too), with `inbox` at `~/Drop` inside it."""
    from dataclasses import replace

    from agent_policy_helpers import policy_with_root

    from drop.agent.policy import Root

    inbox = agent_home / "Drop"
    inbox.mkdir()
    policy = policy_with_root("home", agent_home, platform="linux")
    return replace(policy, roots={"inbox": Root("inbox", "~/Drop", inbox), **policy.roots})


# --- Task 8: an agent delivering in the background, and a machine held online ------------------


def _drain_in_thread(agent):
    """Runs `agent.drain()` every 0.2 s on a thread until the test ends, then stops and joins it
    (also when the test failed); a drain that raised fails the test at teardown."""
    import threading

    stop, raised = threading.Event(), []

    def loop():
        while not stop.is_set():
            try:
                agent.drain()
            except Exception as e:  # noqa: BLE001 - reported at teardown
                raised.append(e)
            stop.wait(0.2)

    thread = threading.Thread(target=loop, name="agent-drain", daemon=True)
    thread.start()
    try:
        yield agent
    finally:
        stop.set()
        thread.join(timeout=30)
    assert not thread.is_alive(), "the agent's drain thread did not stop"
    assert not raised, raised


@pytest.fixture
def agent_thread(real_agent, request):
    """Task 7's `real_agent`, draining every 0.2 s in a thread until the test ends. It shares the
    `agent` fixture's journal with `agent_thread_refusing`: never use both in one test (a test
    that asks for both fails at set-up)."""
    from agent_policy_helpers import claim_agent_thread

    claim_agent_thread(request.node)
    yield from _drain_in_thread(real_agent)


@pytest.fixture
def agent_thread_refusing(agent, request):
    """As `agent_thread`, with a policy whose inbox is a denied folder: every delivery to the
    inbox fails `denied`. It shares the `agent` fixture's journal with `agent_thread`: never use
    both in one test (a test that asks for both fails at set-up)."""
    from dataclasses import replace

    from agent_policy_helpers import claim_agent_thread

    from drop.agent import deliver
    from drop.agent.runner import Agent

    claim_agent_thread(request.node)

    policy = replace(agent.policy, deny=(*agent.policy.deny, agent.policy.roots["inbox"].path))

    def perform(c):
        return deliver.perform(c, policy, agent.api, host_url=AGENT_URL)

    refusing = Agent(agent.api, agent.journal, perform, policy=policy, runs_as="foreground",
                     status_path=agent.status_path, sleep=agent.sleep)
    yield from _drain_in_thread(refusing)


@pytest.fixture
def hold_presence(app, lark_dev_id):
    """lark-dev online (an agent stream held open, as far as presence knows) for the test."""
    ticket = app.state.presence.join(lark_dev_id)
    yield ticket
    app.state.presence.leave(ticket)
