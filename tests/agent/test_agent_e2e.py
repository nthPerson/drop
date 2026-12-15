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
from drop.common.timeutil import now_utc, to_iso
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


# --- every process this module starts --------------------------------------------------------


def _check_isolated(argv, cwd, scratch: Path) -> None:
    """Refuses (AssertionError) to start anything but `<this python> -P -m …` from `scratch`: with
    `-P` the working folder is not on `sys.path`, and `scratch` is neither the repository nor the
    agent's home, so nothing found there can shadow the installed package."""
    argv = [os.fspath(a) for a in argv]
    assert argv[:3] == [sys.executable, "-P", "-m"], f"not <python> -P -m: {argv}"
    assert cwd is not None and Path(cwd).resolve() == scratch.resolve(), \
        f"started from {cwd}, not the scratch folder {scratch}"


@pytest.fixture(scope="module", autouse=True)
def _isolated_processes(e2e_tmp):
    """While this module runs, every `subprocess.Popen` (and so `subprocess.run`) passes
    `_check_isolated` first: the server, the enrolment code, the CLI and the agents alike."""
    scratch = e2e_tmp / "cwd"

    class Guarded(subprocess.Popen):
        def __init__(self, args, *rest, **kwargs):
            _check_isolated(args, kwargs.get("cwd"), scratch)
            super().__init__(args, *rest, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(subprocess, "Popen", Guarded)
        yield


def _stop(proc: subprocess.Popen) -> None:
    """Ends the process if it still runs: SIGTERM on POSIX, then a kill if it has not gone within
    `STOP_TIMEOUT_S`. On Windows the process started is the venv's launcher and the interpreter
    is its child, so the whole tree under its pid is terminated, and waited for."""
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        _end_tree(proc.pid)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=STOP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _end_tree(pid: int) -> None:
    """Windows only: TerminateProcess on `pid` and every process descended from it, each waited
    for (at most `STOP_TIMEOUT_S`). A process counts as a child only if it was created after its
    parent, so a reused parent pid never pulls in a stranger."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class Entry(ctypes.Structure):  # PROCESSENTRY32W
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]

    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [wintypes.HANDLE,
                                                                ctypes.POINTER(Entry)]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    query, terminate, synchronize = 0x1000, 0x0001, 0x00100000

    def created(handle) -> int:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not k32.GetProcessTimes(handle, *map(ctypes.byref, times)):
            return -1
        return times[0].dwHighDateTime << 32 | times[0].dwLowDateTime

    children: dict[int, list[int]] = {}
    snapshot = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    entry = Entry(dwSize=ctypes.sizeof(Entry))
    more = k32.Process32FirstW(snapshot, ctypes.byref(entry))
    while more:
        children.setdefault(entry.th32ParentProcessID, []).append(entry.th32ProcessID)
        more = k32.Process32NextW(snapshot, ctypes.byref(entry))
    k32.CloseHandle(snapshot)

    handles = []  # the tree, parents first
    todo = [(pid, None)]
    while todo:
        p, parent_created = todo.pop()
        handle = k32.OpenProcess(query | terminate | synchronize, False, p)
        if not handle:
            continue  # gone already
        born = created(handle)
        if parent_created is not None and born < parent_created:
            k32.CloseHandle(handle)  # an older process whose parent's pid was reused
            continue
        handles.append(handle)
        todo += [(c, born) for c in children.get(p, []) if c != p]
    for handle in handles:
        k32.TerminateProcess(handle, 1)
    for handle in handles:
        k32.WaitForSingleObject(handle, STOP_TIMEOUT_S * 1000)
        k32.CloseHandle(handle)


# --- module fixtures ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def e2e_tmp(tmp_path_factory):
    """The module's temp folder, with `cwd`: the scratch folder every process starts in."""
    tmp = tmp_path_factory.mktemp("e2e")
    (tmp / "cwd").mkdir()
    return tmp


@pytest.fixture(scope="module")
def server(e2e_tmp, _isolated_processes):
    s = Server(e2e_tmp, cwd=e2e_tmp / "cwd", isolate=True)
    try:
        s.wait_until_ready()
        yield s
    finally:
        _stop(s.proc)  # its whole tree on Windows; then M1's stop closes the client
        s.stop()


@pytest.fixture(scope="module")
def cli(e2e_tmp, server):
    return _cli(e2e_tmp, server, cwd=e2e_tmp / "cwd", isolate=True)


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
    for folder in ("inbox", "home"):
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


_last_stop = [float("-inf")]  # when the last agent of this module stopped (monotonic)


@pytest.fixture
def start_agent(e2e_tmp, enrolled_box, web):
    """`with start_agent() as proc:` runs `drop agent run` as a process for the block, and stops
    it when the block ends (and any agent still running when the test ends). It enters once the
    agent is connected (`_wait_connected`)."""
    env = {**os.environ, "DROP_CONFIG_DIR": str(e2e_tmp / "cfg"), "DROP_TOKEN_STORE": "file",
           "HOME": str(e2e_tmp / "home"), "USERPROFILE": str(e2e_tmp / "home")}
    status_path = _status_path(e2e_tmp)
    started: list[subprocess.Popen] = []

    def stop(proc: subprocess.Popen) -> None:
        if proc.poll() is None:
            _stop(proc)
            _last_stop[0] = time.monotonic()

    @contextmanager
    def start() -> Iterator[subprocess.Popen]:
        before = read_status(status_path)
        since = to_iso(now_utc())  # `started_at` has whole seconds, as this has
        log = e2e_tmp / f"agent-{next(_agent_runs)}.log"
        with open(log, "wb") as out:
            proc = subprocess.Popen([sys.executable, "-P", "-m", "drop.cli", "agent", "run"],
                                    env=env, cwd=e2e_tmp / "cwd", stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=subprocess.STDOUT)
        started.append(proc)
        try:
            _wait_connected(proc, log, status_path, before, since, web)
            yield proc
        finally:
            stop(proc)

    try:
        yield start
    finally:
        for proc in started:
            stop(proc)


def _wait_connected(proc: subprocess.Popen, log: Path, status_path: Path, before: dict | None,
                    since: str, web: Web) -> None:
    """Returns once, polling every `POLL_S` for at most `READY_TIMEOUT_S`:
    - `GET /devices` on W shows the machine online with both its folders reported;
    - the status file has been written by this run: `started_at` no earlier than `since`, and
      the file no longer as it was before the start (a run that began in the same second as the
      last one is told apart by that);
    - the online state is this run's: the status file says it connected, or no agent of this
      module stopped within `PRESENCE_GRACE_S`, so no earlier stream holds the machine online.
      (The agent skips a status write it cannot make and never repeats `connected`, so the second
      way ends the wait at the latest `PRESENCE_GRACE_S` after the last stop.)
    The status file is read only once `/devices` agrees, to keep reads off the agent's writes."""
    deadline = time.monotonic() + READY_TIMEOUT_S
    identified = connected = False
    status: dict = {}
    while True:
        if proc.poll() is not None:
            pytest.fail(f"the agent exited ({proc.returncode}); its output is in {log}")
        m = web.machine(MACHINE)
        roots = {r["alias"] for r in (m["agent"] or {}).get("roots", [])}
        if m["online"] is True and {"inbox", "home"} <= roots:
            status = read_status(status_path) or status
            if not identified and status.get("started_at", "") >= since and status != before:
                identified = True
            if identified and status.get("connected") is True:
                connected = True
            grace_over = time.monotonic() - _last_stop[0] > PRESENCE_GRACE_S
            if identified and (connected or grace_over):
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


# --- every process this module starts is isolated ---------------------------------------------

REPOSITORY = Path(__file__).resolve().parents[2]


def test_a_process_without_p_or_outside_the_scratch_folder_is_refused(e2e_tmp):
    scratch = e2e_tmp / "cwd"
    _check_isolated([sys.executable, "-P", "-m", "drop.cli", "machines"], scratch, scratch)
    for argv, cwd in [([sys.executable, "-m", "drop.cli", "machines"], scratch),
                      ([sys.executable, "-P", "-m", "drop.cli", "machines"], None),
                      ([sys.executable, "-P", "-m", "drop.cli", "machines"], REPOSITORY),
                      ([sys.executable, "-P", "-m", "drop.cli", "machines"], e2e_tmp / "home"),
                      (["python", "-P", "-m", "drop.cli", "machines"], scratch)]:
        with pytest.raises(AssertionError):
            _check_isolated(argv, cwd, scratch)


def test_this_module_cannot_start_a_process_that_is_not_isolated():
    with pytest.raises(AssertionError):
        subprocess.run([sys.executable, "-c", "pass"], check=False)


# --- M3: the connector over a real listener M --------------------------------------------------
#
# Claude's side of the connector against the real server process: both protocol eras on M (the
# server's third socket), a delivery the connector asked for written by the real agent, a token
# turned off, and the server's own log, which must hold nothing that was sent or stored.

MCP_LEGACY = "2025-06-18"
MCP_MODERN = "2026-07-28"
SENTINEL = "zq-sentinel-7f3a"
_ENVELOPE = r'<drop-item-([0-9a-f]{16}) id="([^"]*)" sender="([^"]*)">\n(.*?)\n</drop-item-\1>'


def _mint_connector_token(web: Web) -> str:
    r = web.http.post("/api/v1/connector/token", json={})
    assert r.status_code == 201, r.text
    return r.json()["token"]


class _Mcp:
    """Claude on listener M: `post` sends one JSON-RPC message with the era's headers (none for
    the first `initialize`, which comes before a version is agreed)."""

    def __init__(self, server: Server, token: str | None) -> None:
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        self.http = httpx.Client(trust_env=False, timeout=10, headers=headers,
                                 base_url=f"http://127.0.0.1:{server.mcp}")
        self.ids = itertools.count(1)

    def close(self) -> None:
        self.http.close()

    def post(self, method: str, params: dict | None = None, *, era: str = "modern",
             notification: bool = False, headers: dict | None = None) -> httpx.Response:
        message: dict = {"jsonrpc": "2.0", "method": method}
        if not notification:
            message["id"] = next(self.ids)
        params = dict(params or {})
        sent: dict = {}
        if era == "modern":
            params.setdefault("_meta", {
                "io.modelcontextprotocol/protocolVersion": MCP_MODERN,
                "io.modelcontextprotocol/clientCapabilities": {},
                "io.modelcontextprotocol/clientInfo": {"name": "e2e", "version": "0"}})
            sent = {"MCP-Protocol-Version": MCP_MODERN, "Mcp-Method": method}
            if method == "tools/call":
                sent["Mcp-Name"] = params["name"]
        elif era == "legacy":
            sent = {"MCP-Protocol-Version": MCP_LEGACY}
        else:
            assert era == "handshake", era
        if params:
            message["params"] = params
        return self.http.post("/mcp", json=message, headers={**sent, **(headers or {})})

    def result(self, method: str, params: dict | None = None, *, era: str = "modern") -> dict:
        from mcp_types.jsonrpc import JSONRPCResponse

        r = self.post(method, params, era=era)
        assert r.status_code == 200, r.text
        assert r.headers["cache-control"] == "private, no-store"
        JSONRPCResponse.model_validate(r.json())
        return r.json()["result"]

    def call(self, name: str, *, era: str = "modern", **arguments) -> dict:
        from mcp_types import _v2025_11_25, _v2026_07_28

        result = self.result("tools/call", {"name": name, "arguments": arguments}, era=era)
        (_v2026_07_28 if era == "modern" else _v2025_11_25).CallToolResult.model_validate(result)
        return result

    def meta(self, name: str, **arguments) -> dict:
        import json

        result = self.call(name, **arguments)
        assert result["isError"] is False, result
        return json.loads(result["content"][0]["text"].split("\n\n", 1)[0])


@contextmanager
def _mcp(server: Server, token: str | None) -> Iterator[_Mcp]:
    m = _Mcp(server, token)
    try:
        yield m
    finally:
        m.close()


def test_e2e_mcp_both_eras(server, web, enrolled_box, e2e_tmp):
    import json
    import re

    from mcp_types import _v2025_11_25, _v2026_07_28

    from drop.cli.config import FileTokenStore

    token = _mint_connector_token(web)
    with _mcp(server, token) as m:
        # The initialize era, as a client of 2025-06-18 speaks it.
        init = m.result("initialize", {"protocolVersion": MCP_LEGACY, "capabilities": {},
                                       "clientInfo": {"name": "e2e", "version": "0"}},
                        era="handshake")
        _v2025_11_25.InitializeResult.model_validate(init)
        assert init["protocolVersion"] == MCP_LEGACY and init["serverInfo"]["name"] == "drop"
        r = m.post("notifications/initialized", era="legacy", notification=True)
        assert (r.status_code, r.content) == (202, b"")
        listed = m.result("tools/list", era="legacy")
        _v2025_11_25.ListToolsResult.model_validate(listed)
        assert len(listed["tools"]) == 7
        posted = m.call("drop_post", era="legacy", text="Posted over M, initialize era")
        assert posted["isError"] is False
        post_id = json.loads(posted["content"][0]["text"])["id"]  # metadata only, no envelope

        # The discover era (2026-07-28) sees the post, inside an envelope.
        discovered = m.result("server/discover")
        _v2026_07_28.DiscoverResult.model_validate(discovered)
        assert MCP_MODERN in discovered["supportedVersions"]
        listed = m.result("tools/list")
        _v2026_07_28.ListToolsResult.model_validate(listed)
        assert len(listed["tools"]) == 7
        text = m.call("drop_list")["content"][0]["text"]
        head = text.split("\n\n", 1)[0]
        assert post_id in head and "Posted over M" not in head
        found = {e[1]: e for e in re.findall(_ENVELOPE, text, re.DOTALL)}
        assert found[post_id][2] == "Claude (claude.ai)"
        assert found[post_id][3] == "preview: Posted over M, initialize era"

    # Health needs no token; nothing else is served; a token is required, and only the
    # connector's own.
    with _mcp(server, None) as anon:
        assert anon.http.get("/healthz").json() == {"ok": True}
        r = anon.http.get("/")
        assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found")
        r = anon.post("tools/list")
        assert (r.status_code, r.json()["error"]["code"]) == (401, "bad_token")
        assert r.headers["www-authenticate"] == 'Bearer realm="drop"'
    box_token = FileTokenStore(e2e_tmp / "cfg", f"http://127.0.0.1:{server.tail}").get()
    assert box_token
    with _mcp(server, box_token) as box:
        r = box.post("tools/list")
        assert (r.status_code, r.json()["error"]["code"]) == (401, "bad_token")


def _files_under(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*")}


def test_e2e_connector_delivery_through_a_real_agent(server, web, agent_proc, e2e_tmp):
    import re

    token = _mint_connector_token(web)
    home_before = _files_under(e2e_tmp / "home")
    item = web.post_file("from-claude.txt", b"x")
    with _mcp(server, token) as m:
        meta = m.meta("drop_deliver", id=item["id"], machine=MACHINE)
        assert meta["delivery"]["root"] == "inbox" and meta["already"] is False
        d = web.wait_delivery(meta["delivery"]["id"], status="delivered", timeout=20)
        assert d["requested_via"] == "connector" and d["root"] == "inbox" and d["sub"] == ""
        assert (e2e_tmp / "inbox" / "from-claude.txt").read_bytes() == b"x"

        # Asked again once delivered: a new delivery, and the machine picks a new name.
        again = m.meta("drop_deliver", id=item["id"], machine=MACHINE.upper())
        assert again["already"] is False and again["delivery"]["id"] != d["id"]
        web.wait_delivery(again["delivery"]["id"], status="delivered", timeout=20)
        assert (e2e_tmp / "inbox" / "from-claude (1).txt").read_bytes() == b"x"

        # Where it landed is the machine's word: inside the envelope only.
        text = m.call("drop_status", id=again["delivery"]["id"])["content"][0]["text"]
        head, _, rest = text.partition("\n\n")
        assert '"status":"delivered"' in head and "from-claude" not in head
        ((_, _, sender, body),) = re.findall(_ENVELOPE, rest, re.DOTALL)
        assert sender == MACHINE
        assert "placed: from-claude (1).txt" in body.split("\n")
        assert "renamed: from-claude.txt → from-claude (1).txt" in body.split("\n")
    assert _files_under(e2e_tmp / "home") == home_before


def test_e2e_revoke_takes_effect_at_once(server, web):
    token = _mint_connector_token(web)
    item = web.post_file("revoke-me.txt", b"r")
    with _mcp(server, token) as m:
        assert len(m.result("tools/list")["tools"]) == 7
        queued = m.meta("drop_deliver", id=item["id"], machine=MACHINE)["delivery"]["id"]
        r = web.http.delete("/api/v1/connector/token")
        assert r.status_code == 200 and r.json()["connector"]["enabled"] is False, r.text
        r = m.post("tools/list")
        assert (r.status_code, r.json()["error"]["code"]) == (401, "bad_token")
        d = web.delivery(queued)
        assert (d["status"], d["error"]["code"]) == ("cancelled", "connector_revoked"), d
        fresh = _mint_connector_token(web)
        assert m.post("tools/list").status_code == 401  # the old token stays dead
    with _mcp(server, fresh) as m:
        assert len(m.result("tools/list")["tools"]) == 7


def test_e2e_server_log_holds_no_content(server, web, agent_proc, e2e_tmp):
    """SENTINEL in every place content can enter (feed text, a title, file and folder names, what
    the machine reports back, every tool's arguments, the tool name, headers, `_meta`, the bearer
    token, and an exception's message raised outside the tools), and the real server's log, as it
    runs at its default level, holds none of it, nor the connector's token."""
    import sqlite3

    start = len(server.output())
    token = _mint_connector_token(web)
    text = web.http.post("/api/v1/items", json={"kind": "text", "text": f"{SENTINEL} text",
                                                "title": f"{SENTINEL} title"})
    assert text.status_code == 201, text.text
    text = text.json()
    file = web.post_file(f"{SENTINEL}-file.txt", SENTINEL.encode())
    folder = web.post_dir({f"{SENTINEL}-dir/{SENTINEL}-inner.txt": b"x"})
    git = web.post_dir({f"{SENTINEL}-git/.git/config": b"[core]"})
    owner = web.deliver(git["id"], _inbox(web))  # the agent refuses it and says why
    web.wait_delivery(owner["id"], status="failed", timeout=20)

    with _mcp(server, token) as m:
        for it in (file, folder, file):  # the second time, the machine renames it
            meta = m.meta("drop_deliver", id=it["id"], machine=MACHINE)
            web.wait_delivery(meta["delivery"]["id"], status="delivered", timeout=20)
        assert m.call("drop_deliver", id=git["id"], machine=MACHINE)["isError"] is True
        valid = {"drop_list": {}, "drop_read": {"id": text["id"]},
                 "drop_status": {"id": file["id"]}, "drop_machines": {},
                 "drop_post": {"text": "hello"},
                 "drop_deliver": {"id": folder["id"], "machine": MACHINE},
                 "drop_pin": {"id": text["id"], "pinned": True}}
        listed = m.result("tools/list")["tools"]
        assert {t["name"] for t in listed} == set(valid)
        for tool in listed:
            base = valid[tool["name"]]
            for era in ("legacy", "modern"):
                assert m.call(tool["name"], era=era, **base)["isError"] is False, tool["name"]
            strings = [name for name, p in tool["inputSchema"]["properties"].items()
                       if p["type"] == "string"]
            for name in strings:
                m.call(tool["name"], **{**base, name: SENTINEL})
            m.call(tool["name"], **{**base, SENTINEL: SENTINEL})
        for ref in (text["id"], file["id"], folder["id"]):
            m.call("drop_read", id=ref)
            m.call("drop_status", id=ref)
        m.call("drop_list", query=SENTINEL)
        m.call("drop_post", text=SENTINEL, title=SENTINEL)
        m.post("tools/call", {"name": SENTINEL, "arguments": {}})
        m.post("tools/call", {"name": "drop_list", "arguments": {}}, headers={"Mcp-Name": SENTINEL})
        m.post("tools/list", headers={"MCP-Protocol-Version": SENTINEL})
        m.post("tools/list", {"_meta": {
            "io.modelcontextprotocol/protocolVersion": MCP_MODERN,
            "io.modelcontextprotocol/clientCapabilities": {SENTINEL: {}},
            "io.modelcontextprotocol/clientInfo": {"name": SENTINEL, "version": SENTINEL}}})
        m.post(SENTINEL)

        # An exception whose message holds content, outside the tools: the connector's row
        # holds a time that does not parse, so the token check itself raises.
        db = sqlite3.connect(e2e_tmp / "data" / "drop.db", timeout=10)
        try:
            with db:
                db.execute("UPDATE devices SET last_seen_at = ? WHERE kind = 'connector'",
                           (SENTINEL,))
            r = m.post("tools/list")
            assert (r.status_code, r.json()["error"]["code"]) == (500, "internal"), r.text
            assert SENTINEL not in r.text
        finally:
            with db:
                db.execute("UPDATE devices SET last_seen_at = NULL WHERE kind = 'connector'")
            db.close()
        assert m.post("tools/list").status_code == 200

    for value in (SENTINEL, "dropc_" + SENTINEL + "_" * (43 - len(SENTINEL))):
        with _mcp(server, value) as wrong:
            assert wrong.post("tools/list").status_code == 401

    deadline = time.monotonic() + 5
    while "unhandled error on POST /mcp" not in server.output()[start:]:
        assert time.monotonic() < deadline, server.output()[start:]
        time.sleep(POLL_S)
    log = server.output()[start:]
    assert "mcp tool=drop_deliver outcome=ok" in log and "connector token refused: unknown" in log
    assert SENTINEL not in log
    assert token not in log
    for line in log.splitlines():  # M's own lines carry no traceback either
        if '"logger": "drop.server.app_mcp"' in line:
            assert '"exc"' not in line, line
