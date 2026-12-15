"""The real CLI against a real server process, over real HTTP, on Linux and Windows: enrol,
doctor, text, send a folder, ls, show, get, pin, rm."""

import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

# The browser tests use these, and port 9 hangs on some machines.
TAKEN_PORTS = {9, 8760, 8761, 8762, 8770, 8771, 8772, 8780, 8781, 8782}
START_TIMEOUT_S = 30
CLI_TIMEOUT_S = 120


def _free_port() -> int:
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        if port not in TAKEN_PORTS:
            return port


def _python(isolate: bool) -> list[str]:
    """The interpreter, with `-P` when `isolate` (the working folder is then not on `sys.path`, so
    nothing planted there can shadow the installed package)."""
    return [sys.executable, "-P"] if isolate else [sys.executable]


class Server:
    """`python -m drop.server.main` on three free ports (W, T and M). `cwd` and `isolate` (`-P`)
    apply to it and to `enroll_code`; by default it runs from this process's working folder,
    without `-P`."""

    def __init__(self, tmp_path: Path, *, cwd: Path | None = None, isolate: bool = False) -> None:
        self.cwd, self.isolate = cwd, isolate
        self.web = self.tail = self.mcp = _free_port()
        while self.tail == self.web:
            self.tail = _free_port()
        while self.mcp in (self.web, self.tail):
            self.mcp = _free_port()
        self.log = tmp_path / "server.log"
        self.env = {**os.environ, "DROP_ENV": "test", "DROP_AUTH_MODE": "dev",
                    "DROP_OWNER_EMAILS": "owner@example.com",
                    "DROP_TAILNET_USERS": "owner@example.com",
                    "DROP_DATA_DIR": str(tmp_path / "data"),
                    "DROP_WEB_PORT": str(self.web), "DROP_TAILNET_PORT": str(self.tail),
                    "DROP_MCP_PORT": str(self.mcp)}
        for name in ("DROP_WEB_DIST", "DROP_TAILNET_URL", "DROP_CLIENT_DIR"):
            self.env.pop(name, None)
        self.http = httpx.Client(trust_env=False, timeout=5)
        with open(self.log, "wb") as log:
            self.proc = subprocess.Popen([*_python(isolate), "-m", "drop.server.main"],
                                         env=self.env, cwd=cwd, stdout=log,
                                         stderr=subprocess.STDOUT)

    def output(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    def _answers(self, url: str, statuses: tuple[int, ...]) -> bool:
        try:
            return self.http.get(url).status_code in statuses
        except httpx.TransportError:
            return False

    def wait_until_ready(self) -> None:
        deadline = time.monotonic() + START_TIMEOUT_S
        # No Tailscale-User-Login header: listener T allows a request without one (a tagged node
        # has none), and the CLI cannot add headers.
        while not (self._answers(f"http://127.0.0.1:{self.web}/healthz", (200,))
                   and self._answers(f"http://127.0.0.1:{self.tail}/client/", (200, 404))
                   and self._answers(f"http://127.0.0.1:{self.mcp}/healthz", (200,))):
            if self.proc.poll() is not None:
                pytest.fail(f"the server exited ({self.proc.returncode}):\n{self.output()}")
            if time.monotonic() > deadline:
                pytest.fail(f"the server did not answer within {START_TIMEOUT_S} s:\n"
                            f"{self.output()}")
            time.sleep(0.1)

    def enroll_code(self) -> str:
        done = subprocess.run([*_python(self.isolate), "-m", "drop.server.admin", "enroll-code"],
                              env=self.env, cwd=self.cwd, capture_output=True, encoding="utf-8",
                              timeout=CLI_TIMEOUT_S, stdin=subprocess.DEVNULL, check=False)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def stop(self) -> None:
        self.http.close()
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


@pytest.fixture
def server(tmp_path):
    s = Server(tmp_path)
    try:
        s.wait_until_ready()
        yield s
    finally:
        s.stop()


def _cli(tmp_path: Path, server: Server, *, cwd: Path | None = None, isolate: bool = False):
    """`run(*args) -> (exit code, parsed JSON)`: `python -m drop.cli` with its configuration in
    `tmp_path / "cfg"`, from `cwd` and with `-P` when `isolate` (by default from this process's
    working folder, without `-P`)."""
    env = {**os.environ, "DROP_CONFIG_DIR": str(tmp_path / "cfg"), "DROP_TOKEN_STORE": "file"}

    def run(*args: str) -> tuple[int, dict]:
        done = subprocess.run([*_python(isolate), "-m", "drop.cli", *args], env=env, cwd=cwd,
                              capture_output=True, encoding="utf-8", timeout=CLI_TIMEOUT_S,
                              stdin=subprocess.DEVNULL, check=False)
        if server.proc.poll() is not None:
            pytest.fail(f"the server exited ({server.proc.returncode}) during drop {args[0]}:\n"
                        f"{server.output()}")
        assert done.stdout.count("\n") == 1, (args, done.stdout, done.stderr, server.output())
        return done.returncode, json.loads(done.stdout)

    return run


def _tree(root: Path) -> dict[str, bytes | None]:
    """Every file (its bytes) and folder (None) below `root`, by relative path."""
    return {p.relative_to(root).as_posix(): (p.read_bytes() if p.is_file() else None)
            for p in root.rglob("*")}


def test_send_and_get_through_a_real_server(tmp_path, server):
    drop = _cli(tmp_path, server)
    proj = tmp_path / "proj"
    (proj / "src" / "deep").mkdir(parents=True)
    (proj / "empty").mkdir()
    (proj / ".git").mkdir()
    (proj / ".git" / "HEAD").write_bytes(b"ref: refs/heads/main\n")
    (proj / "README.md").write_bytes(b"# proj\r\n")
    (proj / "src" / "r\u00e9sum\u00e9.txt").write_bytes("caf\u00e9\n".encode())
    (proj / "src" / "deep" / "data.bin").write_bytes(bytes(range(256)) * 300)

    code, out = drop("enroll", "--server", f"http://127.0.0.1:{server.tail}", "--name", "e2e-box",
                     server.enroll_code(), "--json")
    assert (code, out["ok"], out["device"]["name"]) == (0, True, "e2e-box"), out

    code, out = drop("doctor", "--json")
    assert code == 0 and out["ok"] and all(c["ok"] for c in out["checks"]), out

    code, out = drop("machines", "--json")
    assert code == 0 and [(d["name"], d["this_device"]) for d in out["devices"]] \
        == [("e2e-box", True)], out

    code, out = drop("text", "Parking code is 4471#", "--json")
    assert code == 0, out
    text_id = out["item"]["id"]

    code, out = drop("send", str(proj), "--json")
    assert code == 0 and len(out["items"]) == 1, out
    assert out["skipped"] == [{"path": "proj/.git", "reason": "excluded"}], out
    dir_id = out["items"][0]["id"]

    code, out = drop("ls", "--json")
    assert code == 0 and [i["id"] for i in out["items"]] == [dir_id, text_id], out
    assert out["items"][0]["sender"] == "e2e-box"

    code, out = drop("show", text_id, "--json")
    assert code == 0, out
    envelope = re.fullmatch(r'<drop-item-([0-9a-f]{16}) id="(\w+)" sender="e2e-box">\n'
                            r"Parking code is 4471#\n</drop-item-\1>", out["item"]["content"])
    assert envelope and envelope[2] == text_id, out

    code, out = drop("show", "latest:dir", "--json")
    assert code == 0 and out["item"]["id"] == dir_id, out
    assert {e["path"] for e in out["item"]["entries"]} >= {"proj/README.md", "proj/empty"}

    got = tmp_path / "got"
    got.mkdir()
    code, out = drop("get", "latest", "--out", str(got), "--json")
    assert code == 0 and out["renames"] == [], out
    assert out["written"] == [str((got / "proj").resolve())], out
    expected = {k: v for k, v in _tree(proj).items() if not k.startswith(".git")}
    assert _tree(got / "proj") == expected

    # The web listener sees what the CLI sent, as sent from the CLI by this machine.
    items = server.http.get(f"http://127.0.0.1:{server.web}/api/v1/items").json()["items"]
    sent = next(i for i in items if i["id"] == dir_id)
    assert (sent["origin"], sent["sender"]["name"]) == ("cli", "e2e-box")

    code, out = drop("pin", dir_id, "--json")
    assert code == 0 and out["item"]["pinned"] is True and out["item"]["expires_at"] is None, out

    code, out = drop("rm", text_id, "--json")
    assert (code, out["deleted"]) == (0, text_id), out
    code, out = drop("ls", "--pinned", "--json")
    assert code == 0 and [i["id"] for i in out["items"]] == [dir_id], out
    code, out = drop("show", text_id, "--json")
    assert (code, out["error"]["code"]) == (2, "not_found"), out
