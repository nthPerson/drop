"""deploy/ci-deploy.sh: the one command the CI deploy key may run on the host."""

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "ci-deploy.sh"
FILES = ("compose.yml", "deploy.sh", "restore.sh", "ci-deploy.sh")
A, B = "a" * 40, "b" * 40

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("bash") or not shutil.which("flock"),
    reason="ci-deploy.sh needs bash and flock on a POSIX host",
)

DOCKER = r"""#!/usr/bin/env bash
case "$*" in
  "compose -f compose.yml ps -q app") [ -f "$STATE/running" ] && echo cid123 ;;
  "inspect --format {{.Config.Image}} cid123") echo "ghcr.io/x/drop:$(cat "$STATE/running")" ;;
  "compose -f compose.yml pull --quiet app")
    echo "pull $DROP_TAG" >> "$STATE/calls"
    ! grep -qx "$DROP_TAG" "$STATE/nopull" 2>/dev/null ;;
  "compose -f compose.yml logs --no-log-prefix --tail 30 app") echo "boom from the app" ;;
  *) echo "unexpected docker $*" >&2; exit 99 ;;
esac
"""

DEPLOY = r"""#!/usr/bin/env bash
echo "deploy $1" >> "$STATE/calls"
if grep -qx "$1" "$STATE/unhealthy" 2>/dev/null; then
  rm -f "$STATE/running"
  exit 1
fi
echo "$1" > "$STATE/running"
"""


class Host:
    def __init__(self, tmp_path: Path) -> None:
        self.stack = tmp_path / "stack"
        self.state = tmp_path / "state"
        self.bin = tmp_path / "bin"
        for d in (self.stack, self.state, self.bin):
            d.mkdir()
        shutil.copy(SCRIPT, self.stack / "ci-deploy.sh")
        (self.stack / "compose.yml").write_text("services: {}\n")
        (self.stack / "restore.sh").write_text("#!/usr/bin/env bash\n")
        (self.stack / "deploy.sh").write_text(DEPLOY)
        (self.stack / ".env").write_text("DROP_IMAGE=ghcr.io/x/drop\n")
        (self.bin / "docker").write_text(DOCKER)
        for f in (self.stack / "deploy.sh", self.stack / "ci-deploy.sh", self.bin / "docker"):
            f.chmod(0o755)

    def request(self, action: str, commit: str) -> str:
        sums = " ".join(
            f"{name}={hashlib.sha256((self.stack / name).read_bytes()).hexdigest()}"
            for name in FILES
        )
        return f"{action} {commit} {sums}"

    def run(self, request: str, *, forced: bool = True, args: tuple[str, ...] = ()):
        env = {k: v for k, v in os.environ.items() if k != "SSH_ORIGINAL_COMMAND"}
        env["PATH"] = f"{self.bin}{os.pathsep}{env['PATH']}"
        env["STATE"] = str(self.state)
        if forced:
            env["SSH_ORIGINAL_COMMAND"] = request
        else:
            args = tuple(request.split(" "))
        return subprocess.run(
            ["bash", str(self.stack / "ci-deploy.sh"), *args],
            check=False, capture_output=True, text=True, timeout=30, env=env, cwd="/",
        )

    def running(self) -> str | None:
        f = self.state / "running"
        return f.read_text().strip() if f.exists() else None

    def calls(self) -> list[str]:
        f = self.state / "calls"
        return f.read_text().split("\n")[:-1] if f.exists() else []

    def mark(self, name: str, *tags: str) -> None:
        (self.state / name).write_text("".join(f"{t}\n" for t in tags))

    def start(self, tag: str) -> None:
        (self.state / "running").write_text(tag + "\n")


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


def test_check_compares_the_files_and_changes_nothing(host):
    host.start(A)
    r = host.run(host.request("check", B))
    assert r.returncode == 0, r.stderr
    assert f"stack files match commit {B}" in r.stdout
    assert host.calls() == [] and host.running() == A


def test_deploy_pulls_first_then_deploys(host):
    host.start(A)
    r = host.run(host.request("deploy", B))
    assert r.returncode == 0, r.stderr
    assert host.calls() == [f"pull {B}", f"deploy {B}"]
    assert host.running() == B
    assert f"running before: {A}" in r.stdout and f"deployed {B}" in r.stdout


def test_first_deploy_with_nothing_running(host):
    r = host.run(host.request("deploy", A))
    assert r.returncode == 0, r.stderr
    assert "running before: nothing" in r.stdout and host.running() == A


def test_by_hand_the_request_is_the_arguments(host):
    r = host.run(host.request("deploy", A), forced=False)
    assert r.returncode == 0, r.stderr
    assert host.running() == A


def test_under_the_forced_command_arguments_are_ignored(host):
    # sshd passes no arguments; whatever the client asked for is only in SSH_ORIGINAL_COMMAND.
    r = host.run("id", args=tuple(host.request("deploy", A).split(" ")))
    assert r.returncode == 2
    assert host.calls() == [] and host.running() is None


def _bad_requests(host):
    good = host.request("deploy", A)
    words = good.split(" ")
    return [
        "",
        "deploy",
        f"deploy {A}",
        "bash -i",
        f"scp -t {host.stack}",
        good + " extra",
        good + "; touch /tmp/pwned",
        good + "\ntouch /tmp/pwned",
        " " + good,
        good.replace(A, "main"),
        good.replace(A, A.upper()),
        good.replace(A, A[:39]),
        good.replace(A, A + "a"),
        good.replace("deploy ", "rollback ", 1),
        good.replace("compose.yml=", "composeXyml="),
        good.replace("restore.sh=", "../restore.sh="),
        " ".join([words[0], words[1], words[3], words[2], words[4], words[5]]),  # reordered
        " ".join(words[:5]),  # one file missing
        " ".join([*words[:5], words[4]]),  # one file twice, one missing
        good[:-1],  # a checksum one character short
        good[:-1] + "G",
    ]


@pytest.mark.parametrize("index", range(21))
def test_anything_but_the_one_request_shape_is_refused(host, index):
    requests = _bad_requests(host)
    assert len(requests) == 21
    host.start(A)
    r = host.run(requests[index])
    assert r.returncode == 2, (requests[index], r.stdout, r.stderr)
    assert "request not understood" in r.stderr
    assert host.calls() == [] and host.running() == A


@pytest.mark.parametrize("name", FILES)
@pytest.mark.parametrize("action", ["check", "deploy"])
def test_a_stack_file_that_differs_stops_everything(host, name, action):
    host.start(A)
    request = host.request(action, B)
    with (host.stack / name).open("a") as f:
        f.write("\n# edited on the host\n")
    r = host.run(request)
    assert r.returncode == 3
    assert f"stack files differ from commit {B}: {name}." in r.stderr
    assert "Nothing was changed" in r.stderr
    assert host.calls() == [] and host.running() == A


def test_every_differing_file_is_named(host):
    request = host.request("deploy", B)
    (host.stack / "compose.yml").write_text("services: {app: {}}\n")
    (host.stack / "restore.sh").write_text("#!/bin/sh\n")
    r = host.run(request)
    assert r.returncode == 3
    assert "compose.yml restore.sh." in r.stderr


def test_a_missing_stack_file_or_env_is_a_broken_directory(host):
    request = host.request("deploy", B)
    (host.stack / "restore.sh").unlink()
    assert host.run(request).returncode == 2
    (host.stack / "restore.sh").write_text("#!/usr/bin/env bash\n")
    (host.stack / ".env").unlink()
    r = host.run(host.request("deploy", B))
    assert r.returncode == 2 and ".env is missing" in r.stderr
    assert host.calls() == []


def test_a_commit_without_an_image_changes_nothing(host):
    host.start(A)
    host.mark("nopull", B)
    r = host.run(host.request("deploy", B))
    assert r.returncode == 4
    assert "Nothing was changed" in r.stderr
    assert host.calls() == [f"pull {B}"] and host.running() == A


def test_an_unhealthy_version_is_replaced_by_the_previous_one(host):
    host.start(A)
    host.mark("unhealthy", B)
    r = host.run(host.request("deploy", B))
    assert r.returncode == 5
    assert host.calls() == [f"pull {B}", f"deploy {B}", f"deploy {A}"]
    assert host.running() == A
    assert f"{A} is running again" in r.stderr
    assert "ci-deploy: app log: boom from the app" in r.stdout


def test_unhealthy_with_nothing_to_go_back_to(host):
    host.mark("unhealthy", A)
    r = host.run(host.request("deploy", A))
    assert r.returncode == 6 and "The app is down" in r.stderr
    assert host.calls() == [f"pull {A}", f"deploy {A}"]


def test_unhealthy_redeploy_of_the_running_commit_does_not_loop(host):
    host.start(A)
    host.mark("unhealthy", A)
    r = host.run(host.request("deploy", A))
    assert r.returncode == 6
    assert host.calls() == [f"pull {A}", f"deploy {A}"]


def test_unhealthy_and_the_previous_version_does_not_come_back(host):
    host.start(A)
    host.mark("unhealthy", A, B)
    r = host.run(host.request("deploy", B))
    assert r.returncode == 6 and "did not come back either" in r.stderr
    assert host.calls() == [f"pull {B}", f"deploy {B}", f"deploy {A}"]


def test_only_one_deploy_at_a_time(host):
    import fcntl  # not on Windows, where this module is skipped

    host.start(A)
    fd = os.open(host.stack, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        r = host.run(host.request("deploy", B))
        assert r.returncode == 7 and "another deploy is running" in r.stderr
        assert host.calls() == [] and host.running() == A
    finally:
        os.close(fd)
    assert host.run(host.request("deploy", B)).returncode == 0
