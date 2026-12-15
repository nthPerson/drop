"""The real agent against a real server, on Linux and Windows: both run as processes and talk over
real sockets. The web listener (W) posts items and deliveries as a browser would; the agent
writes them into its folders and reports the receipt.

The server and the configuration are the module's (M1's harness, `tests/test_e2e_cli.py`); each
test starts the agents it needs and stops them when it ends. Every wait is bounded, and each
process's output goes to a file under the module's temp folder (named in a failure).
"""

import hashlib
import itertools
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from drop.agent.files import agent_files
from drop.agent.policy import save_config
from drop.agent.status import read_status
from drop.server.presence import PRESENCE_GRACE_S
from tests.test_e2e_cli import Server, _cli

MACHINE = "e2e-box"
WEB_ORIGIN = "http://localhost:8760"  # DROP_PUBLIC_ORIGIN, which M1's harness leaves as it is
POLL_S = 0.2
READY_TIMEOUT_S = 20
STOP_TIMEOUT_S = 15
FINAL = {"delivered", "failed", "cancelled", "expired"}
_agent_runs = itertools.count(1)  # numbers each agent's output file


# --- the web side ------------------------------------------------------------------------------


class Web:
    """A browser on W: a registered device, posting with W's `Origin` and `X-Drop-Device`."""

    def __init__(self, server: Server) -> None:
        self.server = server
        self.http = httpx.Client(trust_env=False, timeout=10,
                                 base_url=f"http://127.0.0.1:{server.web}",
                                 headers={"Origin": WEB_ORIGIN})
        r = self.http.post("/api/v1/devices",
                           json={"name": "e2e browser", "kind": "browser", "platform": "test"})
        assert r.status_code == 201, r.text
        self.http.headers["X-Drop-Device"] = r.json()["id"]

    def close(self) -> None:
        self.http.close()

    def _upload(self, data: bytes) -> str:
        r = self.http.post("/api/v1/uploads", json={"size": len(data)})
        assert r.status_code == 201, r.text
        upload = r.json()["id"]
        r = self.http.put(f"/api/v1/uploads/{upload}?offset=0", content=data,
                          headers={"Content-Type": "application/octet-stream"})
        assert r.status_code == 200, r.text
        r = self.http.post(f"/api/v1/uploads/{upload}/finish",
                           json={"sha256": hashlib.sha256(data).hexdigest()})
        assert r.status_code == 200, r.text
        return r.json()["sha256"]

    def _post_item(self, kind: str, files: dict[str, bytes], deliver: dict | None) -> dict:
        entries = [{"path": path, "sha256": self._upload(data), "size": len(data)}
                   for path, data in files.items()]
        body: dict = {"kind": kind, "entries": entries}
        if deliver is not None:
            body["deliver"] = deliver
        r = self.http.post("/api/v1/items", json=body)
        assert r.status_code == 201, r.text
        return r.json()

    def post_file(self, name: str, data: bytes, *, deliver: dict | None = None) -> dict:
        """A one-file item (delivered to `deliver` when given); the item JSON."""
        return self._post_item("file", {name: data}, deliver)

    def post_dir(self, files: dict[str, bytes], *, deliver: dict | None = None) -> dict:
        """A folder item of `files` (each path has its top folder); the item JSON."""
        return self._post_item("dir", files, deliver)

    def deliver(self, item_id: str, destination: dict) -> dict:
        r = self.http.post(f"/api/v1/items/{item_id}/deliveries", json=destination)
        assert r.status_code == 201, r.text
        return r.json()["delivery"]

    def delivery(self, delivery_id: str) -> dict:
        r = self.http.get(f"/api/v1/deliveries/{delivery_id}")
        assert r.status_code == 200, r.text
        return r.json()

    def wait_delivery(self, delivery_id: str, *, status: str, timeout: float) -> dict:
        """The delivery once it has `status`; fails the test when it ends in another final
        status, or has not got there within `timeout` seconds."""
        deadline = time.monotonic() + timeout
        while True:
            d = self.delivery(delivery_id)
            if d["status"] == status:
                return d
            if d["status"] in FINAL:
                pytest.fail(f"delivery ended {d['status']}, not {status}: {d}")
            if time.monotonic() > deadline:
                pytest.fail(f"delivery still {d['status']} after {timeout} s: {d}")
            time.sleep(POLL_S)

    def machine(self, name: str) -> dict:
        r = self.http.get("/api/v1/devices")
        assert r.status_code == 200, r.text
        return next(d for d in r.json()["devices"] if d["name"] == name)

    def machine_id(self, name: str) -> str:
        return self.machine(name)["id"]

    def wait_online(self, name: str, online: bool, *, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while self.machine(name)["online"] is not online:
            if time.monotonic() > deadline:
                pytest.fail(f"{name} is not {'online' if online else 'offline'} after {timeout} s")
            time.sleep(POLL_S)


# --- module fixtures ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def e2e_tmp(tmp_path_factory):
    return tmp_path_factory.mktemp("e2e")


@pytest.fixture(scope="module")
def server(e2e_tmp):
    s = Server(e2e_tmp)
    try:
        s.wait_until_ready()
        yield s
    finally:
        s.stop()


@pytest.fixture(scope="module")
def cli(e2e_tmp, server):
    return _cli(e2e_tmp, server)


@pytest.fixture(scope="module")
def web(server):
    w = Web(server)
    try:
        yield w
    finally:
        w.close()


@pytest.fixture(scope="module")
def enrolled_box(e2e_tmp, server, cli):
    """`e2e-box` enrolled (its configuration in `<e2e_tmp>/cfg`, the token in a file), its
    `agent.toml` naming `inbox` and `home` (the agent's fake home), and a project to send."""
    code, out = cli("enroll", "--server", f"http://127.0.0.1:{server.tail}", "--name", MACHINE,
                    server.enroll_code(), "--json")
    assert code == 0 and out["device"]["name"] == MACHINE, out
    for folder in ("inbox", "home", "cwd"):
        (e2e_tmp / folder).mkdir()
    save_config(e2e_tmp / "cfg", {"inbox": str(e2e_tmp / "inbox"), "home": str(e2e_tmp / "home")},
                [], [])
    proj = e2e_tmp / "src" / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "README.md").write_bytes(b"# proj\n")
    (proj / "src" / "main.py").write_bytes(b"print('hello')\n")
    return MACHINE


def _status_path(e2e_tmp: Path) -> Path:
    return agent_files(e2e_tmp / "cfg").status


def _stop(proc: subprocess.Popen) -> None:
    """Ends the process if it still runs: SIGTERM on POSIX (TerminateProcess on Windows), then a
    kill if it has not gone within `STOP_TIMEOUT_S`."""
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=STOP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@pytest.fixture
def start_agent(e2e_tmp, enrolled_box, web):
    """`with start_agent() as proc:` runs `drop agent run` as a process for the block. It enters
    once the agent's status file says this run is connected and `GET /devices` on W shows the
    machine online with both its folders reported; it stops the agent when the block ends, and
    any agent still running when the test ends."""
    env = {**os.environ, "DROP_CONFIG_DIR": str(e2e_tmp / "cfg"), "DROP_TOKEN_STORE": "file",
           "HOME": str(e2e_tmp / "home"), "USERPROFILE": str(e2e_tmp / "home")}
    status_path = _status_path(e2e_tmp)
    started: list[subprocess.Popen] = []

    @contextmanager
    def start() -> Iterator[subprocess.Popen]:
        before = (read_status(status_path) or {}).get("pid")
        log = e2e_tmp / f"agent-{next(_agent_runs)}.log"
        with open(log, "wb") as out:
            proc = subprocess.Popen([sys.executable, "-P", "-m", "drop.cli", "agent", "run"],
                                    env=env, cwd=e2e_tmp / "cwd", stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=subprocess.STDOUT)
        started.append(proc)
        try:
            _wait_connected(proc, log, status_path, before, web)
            yield proc
        finally:
            _stop(proc)

    try:
        yield start
    finally:
        for proc in started:
            _stop(proc)


def _wait_connected(proc: subprocess.Popen, log: Path, status_path: Path, before: int | None,
                    web: Web) -> None:
    deadline = time.monotonic() + READY_TIMEOUT_S
    while True:
        if proc.poll() is not None:
            pytest.fail(f"the agent exited ({proc.returncode}); its output is in {log}")
        status = read_status(status_path) or {}
        this_run = status.get("pid") not in (None, before)  # each run writes its own pid first
        m = web.machine(MACHINE)
        roots = {r["alias"] for r in (m["agent"] or {}).get("roots", [])}
        if this_run and status.get("connected") is True and m["online"] is True \
                and {"inbox", "home"} <= roots:
            return
        if time.monotonic() > deadline:
            pytest.fail(f"the agent did not connect within {READY_TIMEOUT_S} s (status {status}, "
                        f"machine {m}); its output is in {log}")
        time.sleep(POLL_S)


@pytest.fixture
def agent_proc(start_agent):
    with start_agent() as proc:
        yield proc


def _inbox(web: Web) -> dict:
    return {"to": web.machine_id(MACHINE), "mode": "folder", "root": "inbox"}


# --- the tests ---------------------------------------------------------------------------------


def test_offline_machine_queues_then_delivers(e2e_tmp, start_agent, web):
    # A machine whose agent stopped stays online for PRESENCE_GRACE_S.
    web.wait_online(MACHINE, False, timeout=PRESENCE_GRACE_S + 15)
    item = web.post_file("later.txt", b"later", deliver=_inbox(web))
    time.sleep(2)
    assert web.delivery(item["deliveries"][0]["id"])["status"] == "pending"
    assert web.machine(MACHINE)["online"] is False
    with start_agent():
        web.wait_delivery(item["deliveries"][0]["id"], status="delivered", timeout=20)
    assert (e2e_tmp / "inbox" / "later.txt").read_bytes() == b"later"


def test_web_send_lands_and_receipt_turns_delivered(e2e_tmp, agent_proc, web):
    item = web.post_file("hello.txt", b"hello", deliver=_inbox(web))
    d = web.wait_delivery(item["deliveries"][0]["id"], status="delivered", timeout=20)
    assert Path(d["result"]["path"]) == (e2e_tmp / "inbox" / "hello.txt").resolve()
    assert (e2e_tmp / "inbox" / "hello.txt").read_bytes() == b"hello"
    assert web.machine(MACHINE)["online"] is True


def test_refused_path_fails_with_reason_and_writes_nothing(e2e_tmp, agent_proc, web):
    # A dir item whose top folder is ".ssh", delivered into the "home" root (the agent's home).
    item = web.post_dir({".ssh/authorized_keys": b"ssh-ed25519 AAAA"})
    d = web.deliver(item["id"], {"to": web.machine_id(MACHINE), "mode": "folder", "root": "home"})
    got = web.wait_delivery(d["id"], status="failed", timeout=20)
    assert got["error"]["code"] == "denied"
    assert not (e2e_tmp / "home" / ".ssh").exists()
    assert not list((e2e_tmp / "home").glob(".drop-staging-*"))


def test_cli_send_to_waits_for_the_receipt(e2e_tmp, agent_proc, cli):
    code, out = cli("send", str(e2e_tmp / "src" / "proj"), "--to", f"{MACHINE}:inbox", "--json")
    assert code == 0 and out["deliveries"][0]["status"] == "delivered", out
    assert (e2e_tmp / "inbox" / "proj" / "src" / "main.py").read_bytes() == b"print('hello')\n"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_sigterm_stops_the_agent_cleanly(e2e_tmp, agent_proc, start_agent):
    import signal

    agent_proc.send_signal(signal.SIGTERM)
    assert agent_proc.wait(timeout=10) == 0
    assert read_status(_status_path(e2e_tmp))["stopped_at"]
    with start_agent():
        assert read_status(_status_path(e2e_tmp))["previous_unclean_stop"] is False
