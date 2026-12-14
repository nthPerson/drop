import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "restore.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("bash"),
    reason="restore.sh needs bash on a POSIX host",
)

DATE = "2026-12-14"


def make_db(path: Path, marker: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE marker (v TEXT)")
    conn.execute("INSERT INTO marker VALUES (?)", (marker,))
    conn.commit()
    conn.close()


def marker(path: Path) -> str:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT v FROM marker").fetchone()[0]
    finally:
        conn.close()


def tree(root: Path) -> dict[str, tuple[int, str]]:
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            out[str(p.relative_to(root))] = (p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest())
        else:
            out[str(p.relative_to(root))] = (-1, "link" if p.is_symlink() else "dir")
    return out


def count_dbs(root: Path) -> int:
    return sum(1 for p in root.rglob("drop.db") if p.is_file())


class Rig:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.data = tmp / "data"
        self.bin = tmp / "bin"
        self.log = tmp / "log"
        self.bin.mkdir()
        self.data.mkdir()
        self.log.write_text("")
        make_db(self.data / "drop.db", "live")
        (self.data / "drop.db-wal").write_bytes(b"live-wal")
        (self.data / "drop.db-shm").write_bytes(b"live-shm")
        blobs = self.data / "blobs" / "ab" / "cd"
        blobs.mkdir(parents=True)
        (blobs / "same").write_bytes(b"live-version")
        snap = self.data / "snapshots" / DATE
        (snap / "blobs" / "ab" / "cd").mkdir(parents=True)
        make_db(snap / "drop.db", "snap")
        (snap / "blobs" / "ab" / "cd" / "pinned").write_bytes(b"pinned")
        (snap / "blobs" / "ab" / "cd" / "same").write_bytes(b"snapshot-version")
        self.snap = snap
        self._stub("docker", """#!/bin/bash
echo "docker $*" >> "$STUB_LOG"
if [ "$1 $2 $3 $4" = "compose ps -a -q" ] || [ "$1 $2 $3 $4 $5" = "compose -f compose.yml ps -a" ]; then
  [ -z "${STUB_CID:-}" ] || echo "$STUB_CID"
elif [ "$1" = inspect ]; then
  echo "${STUB_IMAGE:-}"
fi
exit 0
""")
        self._stub("deploy.sh", """#!/bin/bash
echo "deploy $*" >> "$STUB_LOG"
exit "${STUB_DEPLOY_RC:-0}"
""")

    def _stub(self, name, body):
        p = self.bin / name
        p.write_text(body)
        p.chmod(0o755)

    def run(self, *args, cid="abc", image="ghcr.io/x/drop:abc123", deploy_rc=0, extra=None):
        env = dict(os.environ)
        env.update(
            PATH=f"{self.bin}:{env['PATH']}",
            DROP_DATA_DIR=str(self.data),
            DROP_SUDO="",
            DROP_DOCKER=str(self.bin / "docker"),
            DROP_DEPLOY=str(self.bin / "deploy.sh"),
            DROP_OWNER=f"{os.getuid()}:{os.getgid()}",
            STUB_LOG=str(self.log),
            STUB_CID=cid,
            STUB_IMAGE=image,
            STUB_DEPLOY_RC=str(deploy_rc),
        )
        env.update(extra or {})
        return subprocess.run(
            ["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env,
            timeout=30, check=False,
        )

    @property
    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()

    def stopped(self) -> bool:
        return any("stop" in c for c in self.calls)

    def deployed(self) -> list[str]:
        return [c for c in self.calls if c.startswith("deploy")]

    def dirs(self, prefix):
        return sorted(p for p in self.data.iterdir() if p.name.startswith(prefix))


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    r.baseline = count_dbs(r.data)
    yield r
    assert count_dbs(r.data) >= r.baseline, "a drop.db file was deleted"


def assert_refused(rig, result):
    assert result.returncode != 0, result.stdout + result.stderr


def test_restore_success(rig):
    r = rig.run(DATE)
    assert r.returncode == 0, r.stdout + r.stderr
    assert marker(rig.data / "drop.db") == "snap"
    (replaced,) = rig.dirs("replaced-")
    # read the side files first: opening a database may make SQLite discard a bogus -wal
    assert (replaced / "drop.db-wal").read_bytes() == b"live-wal"
    assert (replaced / "drop.db-shm").read_bytes() == b"live-shm"
    assert marker(replaced / "drop.db") == "live"
    assert not (rig.data / "drop.db-wal").exists()
    assert not (rig.data / "drop.db-shm").exists()
    assert not (rig.data / "drop.db.restoring").exists()
    assert (rig.data / "blobs/ab/cd/pinned").read_bytes() == b"pinned"
    assert (rig.data / "blobs/ab/cd/same").read_bytes() == b"live-version"
    assert rig.deployed() == ["deploy abc123"]
    assert rig.stopped()
    assert "--undo" in r.stdout


@pytest.mark.parametrize(
    "setup, args",
    [
        ("none", ["2026-12-1"]),
        ("none", ["../etc"]),
        ("none", ["2026-12-14/../2026-12-14"]),
        ("none", ["2026-01-01"]),  # no such snapshot
        ("symlink", [DATE]),
        ("nodb", [DATE]),
        ("none", []),
        ("none", ["--undo"]),
        ("none", ["--bogus"]),
    ],
)
def test_refusals_change_nothing(rig, setup, args):
    if setup == "symlink":
        real = rig.data / "snapshots" / "real"
        rig.snap.rename(real)
        rig.snap.symlink_to(real)
    elif setup == "nodb":
        (rig.snap / "drop.db").unlink()  # the test itself removes one
        rig.baseline -= 1
    before = tree(rig.data)
    r = rig.run(*args)
    assert r.returncode == 2 or r.returncode != 0
    assert tree(rig.data) == before
    assert not rig.stopped()
    assert rig.deployed() == []


def test_no_tag_resolvable_changes_nothing(rig):
    before = tree(rig.data)
    r = rig.run(DATE, cid="")
    assert r.returncode != 0
    assert "tag" in r.stderr + r.stdout
    assert tree(rig.data) == before
    assert not rig.stopped()
    assert rig.deployed() == []


def test_existing_destination_directory_is_refused(rig):
    (rig.data / "replaced-20261214T000000Z").mkdir()
    before = tree(rig.data)
    r = rig.run(DATE, extra={"DROP_STAMP": "20261214T000000Z"})
    assert r.returncode != 0
    assert tree(rig.data) == before
    assert not rig.stopped()


def make_replaced(rig, name="replaced-20261201T000000Z", with_db=True):
    d = rig.data / name
    d.mkdir()
    if with_db:
        make_db(d / "drop.db", "old")
    return d


def test_undo_refusals_change_nothing(rig, tmp_path):
    outside = tmp_path / "elsewhere" / "replaced-20261201T000000Z"
    outside.mkdir(parents=True)
    make_db(outside / "drop.db", "old")
    no_db = make_replaced(rig, "replaced-20261202T000000Z", with_db=False)
    misnamed = make_replaced(rig, "oldstate")
    before = tree(rig.data)
    for target in (rig.data / "replaced-nonexistent", outside, no_db, misnamed, tmp_path):
        r = rig.run("--undo", str(target))
        assert r.returncode != 0, target
        assert tree(rig.data) == before
    assert not rig.stopped()
    assert rig.deployed() == []


def test_undo_when_no_restore_ever_ran_leaves_live_database_alone(rig):
    before = tree(rig.data)
    for args in (["--undo", str(rig.data / "replaced-20261201T000000Z")],
                 ["--undo", str(rig.data)], ["--undo", ""]):
        r = rig.run(*args)
        assert r.returncode != 0
    assert tree(rig.data) == before
    assert marker(rig.data / "drop.db") == "live"
    assert not rig.stopped()


def test_copy_failure_leaves_live_state_untouched(rig):
    before = tree(rig.data)
    (rig.snap / "drop.db").chmod(0)
    try:
        r = rig.run(DATE)
    finally:
        (rig.snap / "drop.db").chmod(0o644)
    assert r.returncode != 0
    assert "nothing was changed" in r.stdout + r.stderr
    assert tree(rig.data) == before
    assert rig.deployed() == []
    assert marker(rig.data / "drop.db") == "live"


def test_corrupt_copy_is_caught_before_anything_is_moved(rig):
    rig._stub("sqlite3", "#!/bin/bash\necho 'database disk image is malformed' >&2\nexit 1\n")
    before = tree(rig.data)
    r = rig.run(DATE)
    assert r.returncode != 0
    assert "nothing was changed" in r.stdout + r.stderr
    after = tree(rig.data)
    after.pop("drop.db.restoring", None)  # its own temporary copy may remain only if removal failed
    assert after == before
    assert not (rig.data / "drop.db.restoring").exists()


def test_deploy_failure_names_undo_and_undo_restores_the_original(rig):
    r = rig.run(DATE, deploy_rc=1)
    assert r.returncode != 0
    (replaced,) = rig.dirs("replaced-")
    assert f"--undo {replaced}" in r.stdout + r.stderr
    assert marker(rig.data / "drop.db") == "snap"
    # the restored database left a WAL behind that the original state never had
    (rig.data / "drop.db-wal").write_bytes(b"new-wal")
    (rig.data / "drop.db-shm").write_bytes(b"new-shm")
    rig.log.write_text("")

    u = rig.run("--undo", str(replaced))
    assert u.returncode == 0, u.stdout + u.stderr
    assert (rig.data / "drop.db-wal").read_bytes() == b"live-wal"
    assert (rig.data / "drop.db-shm").read_bytes() == b"live-shm"
    assert marker(rig.data / "drop.db") == "live"
    (undone,) = rig.dirs("undone-")
    assert (undone / "drop.db-wal").read_bytes() == b"new-wal"
    assert (undone / "drop.db-shm").read_bytes() == b"new-shm"
    assert marker(undone / "drop.db") == "snap"
    assert rig.deployed() == ["deploy abc123"]
    assert rig.stopped()


def test_undo_does_not_leave_a_stale_wal_when_the_original_had_none(rig):
    (rig.data / "drop.db-wal").unlink()
    (rig.data / "drop.db-shm").unlink()
    assert rig.run(DATE).returncode == 0
    (replaced,) = rig.dirs("replaced-")
    (rig.data / "drop.db-wal").write_bytes(b"new-wal")
    assert rig.run("--undo", str(replaced)).returncode == 0
    assert marker(rig.data / "drop.db") == "live"
    assert not (rig.data / "drop.db-wal").exists()
    assert not (rig.data / "drop.db-shm").exists()


def test_snapshot_without_blobs(rig):
    shutil.rmtree(rig.snap / "blobs")
    r = rig.run(DATE)
    assert r.returncode == 0, r.stdout + r.stderr
    assert marker(rig.data / "drop.db") == "snap"
    assert (rig.data / "blobs/ab/cd/same").read_bytes() == b"live-version"


def test_live_data_directory_without_blobs(rig):
    shutil.rmtree(rig.data / "blobs")
    r = rig.run(DATE)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (rig.data / "blobs/ab/cd/pinned").read_bytes() == b"pinned"
    assert (rig.data / "blobs/ab/cd/same").read_bytes() == b"snapshot-version"


def test_tag_comes_from_a_stopped_container_and_an_argument_overrides_it(rig):
    assert rig.run(DATE, image="ghcr.io/x/drop:fromcontainer").returncode == 0
    assert rig.deployed() == ["deploy fromcontainer"]
    assert any(c.startswith("docker compose") and " ps -a" in c for c in rig.calls)


def test_explicit_tag_overrides_the_container(rig):
    assert rig.run(DATE, "mytag").returncode == 0
    assert rig.deployed() == ["deploy mytag"]


def test_list_shows_only_complete_snapshots(rig):
    other = rig.data / "snapshots" / "2026-12-13"
    other.mkdir()  # no drop.db: incomplete
    before = tree(rig.data)
    r = rig.run("--list")
    assert r.returncode == 0
    assert r.stdout.split() == [DATE]
    assert tree(rig.data) == before


def test_script_never_deletes_database_files():
    text = SCRIPT.read_text()
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        assert not ("rm " in stripped and "drop.db" in stripped and "restoring" not in stripped), line
