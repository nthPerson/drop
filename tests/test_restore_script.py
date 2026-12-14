import hashlib
import os
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "restore.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("bash"),
    reason="restore.sh needs bash on a POSIX host",
)

DATE = "2026-12-14"
DB_FILES = ("drop.db", "drop.db-wal", "drop.db-shm")
LIVE_SIDE = (b"live-wal", b"live-shm")
NEW_SIDE = (b"new-wal", b"new-shm")
SIGNALS = [signal.SIGINT, signal.SIGTERM, signal.SIGHUP] if sys.platform != "win32" else []


def make_db(path: Path, marker: str) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE marker (v TEXT)")
    conn.execute("INSERT INTO marker VALUES (?)", (marker,))
    conn.commit()
    conn.close()


def make_snapshot_db(path: Path, marker: str, scratch: Path, schema: bool = True) -> None:
    """The way the server writes a snapshot: Connection.backup from a WAL-mode database that
    has the server's migrations bookkeeping table (unless `schema` is false)."""
    src = sqlite3.connect(scratch / f"src-{marker}.db")
    src.execute("PRAGMA journal_mode=WAL")
    src.execute("CREATE TABLE marker (v TEXT)")
    src.execute("INSERT INTO marker VALUES (?)", (marker,))
    if schema:
        src.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT)")
        src.execute("INSERT INTO schema_version VALUES (1, '2026-12-01T00:00:00Z')")
    src.commit()
    dst = sqlite3.connect(path)
    src.backup(dst)
    dst.close()
    src.close()


def marker(path: Path) -> str:
    """Read the marker from a private copy of the database file alone, so that opening it can
    neither read nor disturb a -wal or -shm lying beside it."""
    rig_dir = next(d for d in path.parents if d.name == "data").parent
    probe = Path(tempfile.mkdtemp(dir=rig_dir))
    try:
        shutil.copyfile(path, probe / "x.db")
        conn = sqlite3.connect(probe / "x.db")
        try:
            return conn.execute("SELECT v FROM marker").fetchone()[0]
        finally:
            conn.close()
    finally:
        shutil.rmtree(probe)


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


def side(path: Path):
    return path.read_bytes() if path.exists() else None


# Starts bash with INT, TERM and HUP at their defaults, as from a terminal, even if the test
# runner itself was started with them ignored (an ignored signal stays ignored across exec).
DEFAULT_SIGNALS_EXEC = (
    "import os, signal, sys\n"
    "for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):\n"
    "    signal.signal(s, signal.SIG_DFL)\n"
    "os.execvp('bash', ['bash', *sys.argv[1:]])\n"
)


SUDO_STUB = """#!/bin/bash
# Stands in for sudo. Counts calls; can fail the Nth one (before or after running it), fail one
# that matches, pause inside one, and keep a directory read-only except during its own calls.
count_file="$STUB_DIR/sudo-count"
n=$(( $(cat "$count_file" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$count_file"
echo "sudo[$n] $*" >> "$STUB_LOG"
[ -z "${STUB_RO_DIR:-}" ] || chmod u+w "$STUB_RO_DIR"
fail=0
[ "$n" != "${STUB_FAIL_AT:-}" ] || fail=1
if [ -n "${STUB_FAIL_MATCH:-}" ] && [[ "$*" == *"$STUB_FAIL_MATCH"* ]]; then fail=1; fi
if [ -n "${STUB_PAUSE_MATCH:-}" ] && [[ "$*" == *"$STUB_PAUSE_MATCH"* ]]; then
  touch "$STUB_DIR/paused"  # then wait until the test has sent its signal
  for _ in $(seq 1 500); do [ ! -e "$STUB_DIR/release" ] || break; sleep 0.02; done
fi
rc=0
if [ "$fail" = 1 ] && [ "${STUB_FAIL_MODE:-before}" = before ]; then
  rc=1
else
  "$@" || rc=$?
  [ "$fail" = 0 ] || rc=1
fi
[ -z "${STUB_RO_DIR:-}" ] || chmod u-w "$STUB_RO_DIR"
exit "$rc"
"""

# Blocks until signalled. Signal dispositions are set to default before the marker appears, so a
# signal the test sends once it sees the marker cannot be swallowed.
BLOCK_STUB = """#!{python} -I
import os
import signal
import time

for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
    signal.signal(s, signal.SIG_DFL)
open(os.path.join(os.environ["STUB_DIR"], "blocked"), "w").close()
time.sleep(30)
"""

SQLITE_SHIM = """#!{python} -I
# Stands in for the sqlite3 command-line shell: sqlite3 [-options] DB SQL. URIs are honoured,
# as the real shell does.
import sqlite3
import sys

args, rest = [], iter(sys.argv[1:])
for a in rest:
    if a in ("-init", "-cmd", "-separator", "-nullvalue"):
        next(rest)
    elif not a.startswith("-"):
        args.append(a)
db, sql = args[0], args[1]
try:
    conn = sqlite3.connect(db, uri=True)
    rows = conn.execute(sql).fetchall()
except sqlite3.Error as e:
    print(f"Error: {{e}}", file=sys.stderr)
    sys.exit(1)
for row in rows:
    print("|".join(str(c) for c in row))
"""


class Rig:
    def __init__(self, tmp: Path):
        tmp.mkdir(parents=True, exist_ok=True)
        self.tmp = tmp
        self.data = tmp / "data"
        self.bin = tmp / "bin"
        self.log = tmp / "log"
        self.scratch = tmp / "scratch"
        self.bin.mkdir()
        self.data.mkdir()
        self.scratch.mkdir()
        self.log.write_text("")
        make_db(self.data / "drop.db", "live")
        (self.data / "drop.db-wal").write_bytes(LIVE_SIDE[0])
        (self.data / "drop.db-shm").write_bytes(LIVE_SIDE[1])
        blobs = self.data / "blobs" / "ab" / "cd"
        blobs.mkdir(parents=True)
        (blobs / "same").write_bytes(b"live-version")
        (blobs / "newer").write_bytes(b"posted after the snapshot")  # no row in the snapshot
        (self.data / "blobs" / "tmp").mkdir()
        (self.data / "blobs" / "tmp" / "01UPLOAD").write_bytes(b"half an upload")
        snap = self.data / "snapshots" / DATE
        (snap / "blobs" / "ab" / "cd").mkdir(parents=True)
        make_snapshot_db(snap / "drop.db", "snap", self.scratch)
        (snap / "blobs" / "ab" / "cd" / "pinned").write_bytes(b"pinned")
        (snap / "blobs" / "ab" / "cd" / "same").write_bytes(b"snapshot-version")
        self.snap = snap
        self._stub("docker", """#!/bin/bash
echo "docker $*" >> "$STUB_LOG"
if [ "${STUB_BLOCK:-}" = stop ] && [[ " $* " == *" stop "* ]]; then
  exec "$STUB_DIR/bin/block"
fi
if [ "$1 $2 $3 $4" = "compose ps -a -q" ] || [ "$1 $2 $3 $4 $5" = "compose -f compose.yml ps -a" ]; then
  [ -z "${STUB_CID:-}" ] || echo "$STUB_CID"
elif [ "$1" = inspect ]; then
  echo "${STUB_IMAGE:-}"
fi
exit 0
""")
        self._stub("deploy.sh", """#!/bin/bash
echo "deploy $*" >> "$STUB_LOG"
if [ "${STUB_BLOCK:-}" = deploy ]; then
  exec "$STUB_DIR/bin/block"
fi
exit "${STUB_DEPLOY_RC:-0}"
""")
        self._stub("fakesudo", SUDO_STUB)
        self._stub("block", BLOCK_STUB.format(python=sys.executable))

    def _stub(self, name, body):
        p = self.bin / name
        p.write_text(body)
        p.chmod(0o755)

    def shim_sqlite3(self, body=None):
        self._stub("sqlite3", body or SQLITE_SHIM.format(python=sys.executable))

    def env(self, cid="abc", image="ghcr.io/x/drop:abc123", deploy_rc=0, sudo=False, extra=None):
        env = dict(os.environ)
        env.update(
            PATH=f"{self.bin}:{env['PATH']}",
            DROP_DATA_DIR=str(self.data),
            DROP_SUDO=str(self.bin / "fakesudo") if sudo else "",
            DROP_DOCKER=str(self.bin / "docker"),
            DROP_DEPLOY=str(self.bin / "deploy.sh"),
            DROP_OWNER=f"{os.getuid()}:{os.getgid()}",
            STUB_LOG=str(self.log),
            STUB_DIR=str(self.tmp),
            STUB_CID=cid,
            STUB_IMAGE=image,
            STUB_DEPLOY_RC=str(deploy_rc),
        )
        env.update(extra or {})
        return env

    def run(self, *args, **kw):
        return subprocess.run(
            ["bash", str(SCRIPT), *args], capture_output=True, text=True, env=self.env(**kw),
            timeout=60, check=False,
        )

    def start(self, *args, **kw):
        return subprocess.Popen(
            [sys.executable, "-I", "-c", DEFAULT_SIGNALS_EXEC, str(SCRIPT), *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env(**kw),
            start_new_session=True,
        )

    def wait_for(self, name, proc, timeout=20.0):
        deadline = time.monotonic() + timeout
        while not (self.tmp / name).exists():
            assert proc.poll() is None, proc.communicate()
            assert time.monotonic() < deadline, f"{name} never appeared"
            time.sleep(0.02)

    def reset_log(self):
        self.log.write_text("")
        (self.tmp / "sudo-count").unlink(missing_ok=True)

    @property
    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()

    def priv_calls(self) -> int:
        f = self.tmp / "sudo-count"
        return int(f.read_text()) if f.exists() else 0

    def stopped(self) -> bool:
        return any(c.startswith("docker") and " stop" in c for c in self.calls)

    def deployed(self) -> list[str]:
        return [c for c in self.calls if c.startswith("deploy")]

    def dirs(self, prefix):
        return sorted(p for p in self.data.iterdir() if p.name.startswith(prefix))

    def actual_files(self) -> set[str]:
        out = set()
        for d in [self.data, *self.dirs("replaced-"), *self.dirs("undone-")]:
            for f in DB_FILES:
                if (d / f).exists() or (d / f).is_symlink():
                    out.add(str(d / f))
        return out


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    r.baseline = count_dbs(r.data)
    yield r
    assert count_dbs(r.data) >= r.baseline, "a drop.db file was deleted"


# ---- reading the report and following it --------------------------------------------------


def reported_files(err: str) -> set[str]:
    lines = err.splitlines()
    i = lines.index("Database files on disk now:")
    out = set()
    for line in lines[i + 1:]:
        if not line.strip():
            break
        if line.strip() != "(none)":
            out.add(line.strip())
    return out


def next_command(err: str) -> str:
    lines = err.splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("Next step.")]
    assert len(starts) == 1, err
    i = starts[0]
    assert lines[i + 1] == ""
    cmd = []
    for line in lines[i + 2:]:
        if not line.strip():
            break
        cmd.append(line)
    assert cmd, err
    return "\n".join(cmd)


def follow(rig: Rig, err: str, sudo=True) -> str:
    """Run the printed next step literally, through the same stubs, with no failure injected."""
    cmd = next_command(err)
    env = rig.env(sudo=sudo, extra={"DROP_STAMP": "20990101T000000Z"})
    r = subprocess.run(["bash", "-c", cmd], cwd=SCRIPT.parent, env=env, capture_output=True,
                       text=True, timeout=60, check=False)
    assert r.returncode == 0, cmd + "\n" + r.stdout + r.stderr
    return cmd


def assert_recovered(rig: Rig, snap_side=(None, None), live_side=LIVE_SIDE) -> str:
    """A database is in place, it is the original or the snapshot's, and any -wal or -shm beside
    it is its own."""
    db = rig.data / "drop.db"
    assert db.is_file() and not db.is_symlink()
    wal, shm = side(rig.data / "drop.db-wal"), side(rig.data / "drop.db-shm")
    m = marker(db)
    assert m in ("live", "snap")
    assert (wal, shm) == (live_side if m == "live" else snap_side), m
    return m


def check_abnormal_end(rig: Rig, r_err: str, baseline: int, snap_side=(None, None),
                       live_side=LIVE_SIDE) -> str:
    assert count_dbs(rig.data) >= baseline
    assert reported_files(r_err) == rig.actual_files(), r_err
    assert "Nothing was deleted." in r_err
    cmd = follow(rig, r_err)
    assert count_dbs(rig.data) >= baseline
    assert_recovered(rig, snap_side, live_side)
    return cmd


def completed_restore(rig: Rig) -> Path:
    r = rig.run(DATE, sudo=True)
    assert r.returncode == 0, r.stdout + r.stderr
    (replaced,) = rig.dirs("replaced-")
    # the restored app ran and left its own WAL beside the restored database...
    (rig.data / "drop.db-wal").write_bytes(NEW_SIDE[0])
    (rig.data / "drop.db-shm").write_bytes(NEW_SIDE[1])
    # ...and its sweep moved the blob file the restored database has no row for to quarantine
    quarantine = rig.data / "quarantine" / DATE
    quarantine.mkdir(parents=True)
    (rig.data / "blobs/ab/cd/newer").rename(quarantine / "newer")
    rig.reset_log()
    return replaced


def failed_call(rig: Rig, n: int) -> str:
    """The command line of the n-th privileged call, as the sudo stand-in logged it."""
    (line,) = [c for c in rig.calls if c.startswith(f"sudo[{n}] ")]
    return line.split(" ", 1)[1]


def absorbed(rig: Rig, n: int) -> bool:
    """The n-th privileged call failed, yet the run succeeded: only a hard link may do that,
    because a link that does not work falls back to copying."""
    cmd = failed_call(rig, n)
    assert cmd.startswith(("cp -al ", "ln ")), cmd
    return True


# ---- the existing behaviour ----------------------------------------------------------------


def test_restore_success(rig):
    r = rig.run(DATE)
    assert r.returncode == 0, r.stdout + r.stderr
    assert marker(rig.data / "drop.db") == "snap"
    (replaced,) = rig.dirs("replaced-")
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
    assert r.stderr == ""


# ---- the live blob files are kept with the replaced database (final review, F1) -------------


def test_restore_links_the_live_blob_files_into_the_replaced_directory(rig):
    live = {p: (rig.data / "blobs" / p).stat().st_ino for p in ("ab/cd/same", "ab/cd/newer")}
    r = rig.run(DATE)
    assert r.returncode == 0, r.stdout + r.stderr
    (replaced,) = rig.dirs("replaced-")
    for rel, ino in live.items():
        assert (replaced / "blobs" / rel).stat().st_ino == ino  # a link: no extra space
    assert not (replaced / "blobs" / "tmp").exists()
    assert not (replaced / "blobs/ab/cd/pinned").exists()  # copied from the snapshot afterwards
    assert "links to" in r.stdout and "deleting" in r.stdout


def test_restore_copies_the_blob_files_when_links_do_not_work(rig):
    r = rig.run(DATE, sudo=True, extra={"STUB_FAIL_MATCH": "cp -al "})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "notice:" in r.stdout and "copying" in r.stdout
    (replaced,) = rig.dirs("replaced-")
    copy = replaced / "blobs/ab/cd/newer"
    assert copy.read_bytes() == b"posted after the snapshot"
    assert copy.stat().st_ino != (rig.data / "blobs/ab/cd/newer").stat().st_ino
    assert marker(rig.data / "drop.db") == "snap"


def test_restore_whose_links_fail_part_way_refuses_before_any_database_file_moves(rig):
    """The link call runs but reports failure: the links exist, so copying is not tried."""
    r = rig.run(DATE, sudo=True, extra={"STUB_FAIL_MATCH": "cp -al ", "STUB_FAIL_MODE": "after"})
    assert r.returncode == 1
    assert "failed part-way" in r.stderr
    (replaced,) = rig.dirs("replaced-")
    assert not any((replaced / f).exists() for f in DB_FILES)
    assert "nothing was changed" in r.stderr
    assert "only links to" in r.stderr
    assert shlex.split(next_command(r.stderr)) == [str(rig.bin / "deploy.sh"), "abc123"]
    check_abnormal_end(rig, r.stderr, rig.baseline)
    assert marker(rig.data / "drop.db") == "live"


def test_undo_links_back_missing_blob_files_and_never_replaces_one(tmp_path):
    rig = Rig(tmp_path)
    replaced = completed_restore(rig)
    assert not (rig.data / "blobs/ab/cd/newer").exists()
    (replaced / "blobs/ab/cd/pinned").write_bytes(b"another version")
    (replaced / "blobs/ef/01").mkdir(parents=True)
    (replaced / "blobs/ef/01/deep").write_bytes(b"in a new shard")
    r = rig.run("--undo", str(replaced))
    assert r.returncode == 0, r.stdout + r.stderr
    newer = rig.data / "blobs/ab/cd/newer"
    assert newer.read_bytes() == b"posted after the snapshot"
    assert newer.stat().st_ino == (replaced / "blobs/ab/cd/newer").stat().st_ino
    assert (rig.data / "blobs/ef/01/deep").read_bytes() == b"in a new shard"
    assert (rig.data / "blobs/ab/cd/pinned").read_bytes() == b"pinned"  # not replaced
    assert (rig.data / "blobs/ab/cd/same").read_bytes() == b"live-version"
    assert marker(rig.data / "drop.db") == "live"
    assert rig.deployed() == ["deploy abc123"]


def test_undo_of_a_replaced_directory_without_blobs_still_works(tmp_path):
    """A replaced- directory from before blob links existed (or with no live blobs)."""
    rig = Rig(tmp_path)
    replaced = completed_restore(rig)
    shutil.rmtree(replaced / "blobs")
    r = rig.run("--undo", str(replaced))
    assert r.returncode == 0, r.stdout + r.stderr
    assert marker(rig.data / "drop.db") == "live"


def test_undo_refuses_a_symlinked_blobs_directory_in_the_replaced_directory(tmp_path):
    rig = Rig(tmp_path)
    replaced = completed_restore(rig)
    shutil.rmtree(replaced / "blobs")
    (tmp_path / "outside").mkdir()
    (replaced / "blobs").symlink_to(tmp_path / "outside")
    before = tree(rig.data)
    r = rig.run("--undo", str(replaced))
    assert r.returncode == 1
    assert tree(rig.data) == before
    assert not rig.stopped()


@pytest.mark.parametrize("sig", SIGNALS, ids=lambda s: s.name)
@pytest.mark.parametrize("mode", ["restore", "undo"])
def test_signal_while_linking_blob_files(tmp_path, sig, mode):
    """Linking is outside the critical section: a signal ends the run there, before any database
    file has moved, and the report says so."""
    rig = Rig(tmp_path)
    if mode == "restore":
        args, pause, snap_side = [DATE], "cp -al ", (None, None)
    else:
        args, pause, snap_side = ["--undo", str(completed_restore(rig))], "ln ", NEW_SIDE
    baseline = count_dbs(rig.data)
    p = rig.start(*args, sudo=True, extra={"STUB_PAUSE_MATCH": pause})
    rig.wait_for("paused", p)
    os.killpg(p.pid, sig)
    time.sleep(0.2)
    (rig.tmp / "release").touch()
    out, err = p.communicate(timeout=30)
    assert p.returncode == 128 + sig, out + err
    assert "INTERRUPTED" in err
    assert "nothing was changed" in err
    assert rig.deployed() == []
    check_abnormal_end(rig, err, baseline, snap_side=snap_side)
    assert marker(rig.data / "drop.db") == ("live" if mode == "restore" else "snap")


@pytest.mark.parametrize(
    "setup, args, rc",
    [
        ("none", ["2026-12-1"], 2),
        ("none", ["../etc"], 2),
        ("none", ["2026-12-14/../2026-12-14"], 2),
        ("none", ["2026-01-01"], 1),  # no such snapshot
        ("symlink", [DATE], 1),
        ("nodb", [DATE], 1),
        ("none", [], 2),
        ("none", ["--undo"], 2),
        ("none", ["--bogus"], 2),
        ("none", ["--list", "x"], 2),
        ("none", [DATE, "tag", "extra"], 2),
        ("none", ["--undo", "a", "b", "c"], 2),
        ("leftover", [DATE], 1),
        ("leftover-link", [DATE], 1),
        ("blob-link", [DATE], 1),
        ("snapshots-link", [DATE], 1),
        ("orphan-wal", [DATE], 1),
    ],
)
def test_refusals_change_nothing(rig, setup, args, rc):
    if setup == "symlink":
        real = rig.data / "snapshots" / "real"
        rig.snap.rename(real)
        rig.snap.symlink_to(real)
    elif setup == "nodb":
        (rig.snap / "drop.db").unlink()  # the test itself removes one
        rig.baseline -= 1
    elif setup == "leftover":
        (rig.data / "drop.db.restoring").write_bytes(b"old copy")
    elif setup == "leftover-link":
        (rig.data / "drop.db.restoring").symlink_to(rig.tmp / "victim")
    elif setup == "blob-link":
        (rig.tmp / "outside").mkdir()
        (rig.data / "blobs" / "ef").symlink_to(rig.tmp / "outside")
    elif setup == "snapshots-link":
        (rig.data / "snapshots").rename(rig.tmp / "snaps")
        (rig.data / "snapshots").symlink_to(rig.tmp / "snaps")
        rig.baseline -= 1
    elif setup == "orphan-wal":  # a drop.db-wal without its drop.db: a part-way earlier run
        (rig.data / "drop.db").rename(rig.tmp / "kept.db")
        rig.baseline -= 1
    before = tree(rig.data)
    r = rig.run(*args)
    assert r.returncode == rc, r.stdout + r.stderr
    assert tree(rig.data) == before
    assert not rig.stopped()
    assert rig.deployed() == []
    assert not (rig.tmp / "victim").exists()


def test_no_tag_resolvable_changes_nothing(rig):
    before = tree(rig.data)
    r = rig.run(DATE, cid="")
    assert r.returncode == 1
    assert "tag" in r.stderr + r.stdout
    assert tree(rig.data) == before
    assert not rig.stopped()
    assert rig.deployed() == []


def test_existing_destination_directory_is_refused(rig):
    (rig.data / "replaced-20261214T000000Z").mkdir()
    before = tree(rig.data)
    r = rig.run(DATE, extra={"DROP_STAMP": "20261214T000000Z"})
    assert r.returncode == 1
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
    for target in (rig.data / "replaced-nonexistent", outside, no_db, misnamed, tmp_path,
                   rig.data / "replaced-"):
        r = rig.run("--undo", str(target))
        assert r.returncode == 1, target
        assert tree(rig.data) == before
    assert not rig.stopped()
    assert rig.deployed() == []


def test_undo_when_no_restore_ever_ran_leaves_live_database_alone(rig):
    before = tree(rig.data)
    for args, rc in ((["--undo", str(rig.data / "replaced-20261201T000000Z")], 1),
                     (["--undo", str(rig.data)], 1), (["--undo", ""], 2)):
        r = rig.run(*args)
        assert r.returncode == rc, args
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
    assert r.returncode == 1
    assert "nothing was changed" in r.stdout + r.stderr
    assert tree(rig.data) == before
    assert rig.deployed() == []
    assert marker(rig.data / "drop.db") == "live"


def test_corrupt_copy_is_caught_before_anything_is_moved(rig):
    # Changed in fix round 4: a sqlite3 that fails on everything now counts as "could not run"
    # (a notice), so the corrupt case uses a working sqlite3 on a corrupt snapshot.
    rig.shim_sqlite3()
    data = (rig.snap / "drop.db").read_bytes()
    (rig.snap / "drop.db").write_bytes(data[: len(data) // 2])
    before = tree(rig.data)
    r = rig.run(DATE)
    assert r.returncode == 1
    assert "failed its integrity check" in r.stderr
    assert "nothing was changed" in r.stdout + r.stderr
    assert tree(rig.data) == before
    assert not (rig.data / "drop.db.restoring").exists()
    assert rig.dirs("replaced-") == []


def test_deploy_failure_names_undo_and_undo_restores_the_original(rig):
    r = rig.run(DATE, deploy_rc=1)
    assert r.returncode == 1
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


# ---- failure of each privileged call (finding 1) -------------------------------------------


@pytest.mark.parametrize("start", ["db-wal-shm", "db-only", "empty"])
@pytest.mark.parametrize("mode", ["before", "after"])
def test_restore_with_each_privileged_call_failing(tmp_path, mode, start):
    """mode 'before': the Nth privileged command does not run. 'after': it runs, then reports
    failure. Either way the report must describe the disk and its next step must recover.
    start: what the data directory holds once the app has stopped (after a clean stop SQLite
    has usually removed -wal and -shm; 'empty' is a data directory whose database was lost)."""
    n = 0
    links_failed = 0
    live_side = (None, None) if start != "db-wal-shm" else LIVE_SIDE
    while True:
        n += 1
        rig = Rig(tmp_path / f"n{n}")
        if start != "db-wal-shm":
            (rig.data / "drop.db-wal").unlink()
            (rig.data / "drop.db-shm").unlink()
        if start == "empty":
            (rig.data / "drop.db").unlink()
        baseline = count_dbs(rig.data)
        before = tree(rig.data)
        r = rig.run(DATE, sudo=True, extra={"STUB_FAIL_AT": str(n), "STUB_FAIL_MODE": mode})
        if rig.priv_calls() < n:  # the run had fewer privileged calls: it succeeded
            assert r.returncode == 0, r.stdout + r.stderr
            break
        if failed_call(rig, n).startswith("cp -al "):
            links_failed += 1
        if r.returncode == 0 and absorbed(rig, n):  # a link failed and was copied instead
            assert marker(rig.data / "drop.db") == "snap"
            if start != "empty":
                (replaced,) = rig.dirs("replaced-")
                assert (replaced / "blobs/ab/cd/newer").read_bytes() == b"posted after the snapshot"
            continue
        assert r.returncode != 0, (n, r.stdout + r.stderr)
        if not rig.stopped():  # refused while checking sudo, before the app was stopped
            assert tree(rig.data) == before
            continue
        check_abnormal_end(rig, r.stderr, baseline, live_side=live_side)
        if start == "empty":
            assert marker(rig.data / "drop.db") == "snap"
    assert n > 10  # cp, mkdir, the blob links, the moves, rename, blobs, chowns
    assert links_failed == 1  # the link step was among the calls that failed



@pytest.mark.parametrize("mode", ["before", "after"])
def test_undo_with_each_privileged_call_failing(tmp_path, mode):
    n = 0
    put_back_failed = 0
    while True:
        n += 1
        rig = Rig(tmp_path / f"n{n}")
        replaced = completed_restore(rig)
        baseline = count_dbs(rig.data)
        r = rig.run("--undo", str(replaced), sudo=True,
                    extra={"STUB_FAIL_AT": str(n), "STUB_FAIL_MODE": mode})
        if rig.priv_calls() < n:
            assert r.returncode == 0, r.stdout + r.stderr
            break
        if failed_call(rig, n).startswith("ln "):
            put_back_failed += 1
        if r.returncode == 0 and absorbed(rig, n):  # a link failed and was copied instead
            assert marker(rig.data / "drop.db") == "live"
            assert (rig.data / "blobs/ab/cd/newer").read_bytes() == b"posted after the snapshot"
            continue
        assert r.returncode != 0, (n, r.stdout + r.stderr)
        if not rig.stopped():
            continue
        check_abnormal_end(rig, r.stderr, baseline, snap_side=NEW_SIDE)
    assert n > 10  # the blob put-back, mkdir, three moves out, three moves in, two chowns
    assert put_back_failed == 1


def test_partial_move_report_puts_files_back_before_anything_else(rig):
    """The reviewer's reproduction: the mv of drop.db-wal fails after drop.db has moved."""
    r = rig.run(DATE, sudo=True, extra={"STUB_FAIL_MATCH": "drop.db-wal"})
    assert r.returncode == 1
    (replaced,) = rig.dirs("replaced-")
    assert (replaced / "drop.db").exists() and not (rig.data / "drop.db").exists()
    assert "nothing was changed" not in r.stderr
    cmd = next_command(r.stderr)
    first, *rest = cmd.split("&&")
    assert " mv -n -- " in first and str(replaced / "drop.db") in first
    assert "--undo" not in cmd
    assert "deploy" in rest[-1]
    check_abnormal_end(rig, r.stderr, rig.baseline)
    assert marker(rig.data / "drop.db") == "live"


def test_undo_after_a_restore_that_never_put_the_copy_in_place(rig):
    """The live files were all moved aside, then the rename of the copy failed. The printed
    --undo displaces nothing (no new drop.db was ever in place) and puts the original back."""
    r = rig.run(DATE, sudo=True, extra={"STUB_FAIL_MATCH": "drop.db.restoring " + str(rig.data)})
    assert r.returncode == 1
    assert not (rig.data / "drop.db").exists()
    cmd = next_command(r.stderr)
    assert "--undo" in cmd
    check_abnormal_end(rig, r.stderr, rig.baseline)
    assert marker(rig.data / "drop.db") == "live"
    assert rig.dirs("undone-") == []  # nothing was displaced


def test_undo_refuses_when_wal_is_left_without_its_database(rig):
    replaced = make_replaced(rig)
    (rig.data / "drop.db").rename(replaced / "drop.db.x")  # keep it; just not in the data dir
    rig.baseline -= 1
    for also_in_replaced in (False, True):
        if also_in_replaced:
            (replaced / "drop.db-wal").write_bytes(b"other-wal")
        before = tree(rig.data)
        r = rig.run("--undo", str(replaced))
        assert r.returncode == 1
        assert "cannot tell which database" in r.stderr
        assert tree(rig.data) == before
        assert not rig.stopped()


# ---- signals (finding 2) -------------------------------------------------------------------


@pytest.mark.parametrize("sig", SIGNALS, ids=lambda s: s.name)
@pytest.mark.parametrize("point", ["stop", "deploy"])
@pytest.mark.parametrize("mode", ["restore", "undo"])
def test_signal_while_stopping_or_deploying(tmp_path, sig, point, mode):
    rig = Rig(tmp_path)
    args = [DATE]
    if mode == "undo":
        args = ["--undo", str(completed_restore(rig))]
    baseline = count_dbs(rig.data)
    p = rig.start(*args, sudo=True, extra={"STUB_BLOCK": point})
    rig.wait_for("blocked", p)
    os.killpg(p.pid, sig)
    out, err = p.communicate(timeout=30)
    assert p.returncode == 128 + sig, out + err
    assert "INTERRUPTED" in err
    if point == "deploy" and mode == "undo":
        assert "The undo is complete" in err
    check_abnormal_end(rig, err, baseline, snap_side=NEW_SIDE if mode == "undo" else (None, None))


@pytest.mark.parametrize("sig", SIGNALS, ids=lambda s: s.name)
def test_signal_before_the_app_is_stopped_changes_nothing(tmp_path, sig):
    rig = Rig(tmp_path)
    rig._stub("docker", '#!/bin/bash\nexec "$STUB_DIR/bin/block"\n')
    before = tree(rig.data)
    p = rig.start(DATE, sudo=True)
    rig.wait_for("blocked", p)
    os.killpg(p.pid, sig)
    _, err = p.communicate(timeout=30)
    assert p.returncode == 128 + sig
    assert "before anything was changed" in err
    assert tree(rig.data) == before


@pytest.mark.parametrize("sig", SIGNALS, ids=lambda s: s.name)
def test_signal_in_the_restore_critical_section_is_held_until_it_ends(tmp_path, sig):
    rig = Rig(tmp_path)
    baseline = count_dbs(rig.data)
    p = rig.start(DATE, sudo=True, extra={"STUB_PAUSE_MATCH": "mv -n -- " + str(rig.data / "drop.db-wal")})
    rig.wait_for("paused", p)
    os.killpg(p.pid, sig)
    time.sleep(0.2)
    (rig.tmp / "release").touch()
    out, err = p.communicate(timeout=30)
    assert p.returncode == 128 + sig, out + err
    (replaced,) = rig.dirs("replaced-")
    # not lost and not acted on mid-way: every move and the rename completed...
    assert {f.name for f in replaced.iterdir()} == {*DB_FILES, "blobs"}
    assert marker(rig.data / "drop.db") == "snap"
    assert not (rig.data / "drop.db.restoring").exists()
    # ...and nothing after the critical section ran
    assert not (rig.data / "blobs/ab/cd/pinned").exists()
    assert rig.deployed() == []
    assert "INTERRUPTED" in err
    check_abnormal_end(rig, err, baseline)


def test_signal_in_the_undo_critical_section_is_held_until_it_ends(tmp_path):
    rig = Rig(tmp_path)
    replaced = completed_restore(rig)
    baseline = count_dbs(rig.data)
    p = rig.start("--undo", str(replaced), sudo=True,
                  extra={"STUB_PAUSE_MATCH": "mv -n -- " + str(replaced / "drop.db-wal")})
    rig.wait_for("paused", p)
    os.killpg(p.pid, signal.SIGTERM)
    time.sleep(0.2)
    (rig.tmp / "release").touch()
    out, err = p.communicate(timeout=30)
    assert p.returncode == 143, out + err
    assert marker(rig.data / "drop.db") == "live"
    assert (side(rig.data / "drop.db-wal"), side(rig.data / "drop.db-shm")) == LIVE_SIDE
    assert [p.name for p in replaced.iterdir()] == ["blobs"]  # every database file moved back
    assert rig.deployed() == []
    check_abnormal_end(rig, err, baseline, snap_side=NEW_SIDE)


# ---- the integrity check (finding 3) -------------------------------------------------------


def run_with_readonly_data_dir(rig, **kw):
    """Only the sudo stand-in may write the data directory, as on the host."""
    rig.data.chmod(0o555)
    try:
        return rig.run(DATE, sudo=True, extra={"STUB_RO_DIR": str(rig.data), **kw.pop("extra", {})}, **kw)
    finally:
        rig.data.chmod(0o755)


def _check_passes(rig):
    header = (rig.snap / "drop.db").read_bytes()[18:20]
    assert header == b"\x02\x02"  # WAL-flagged, as the server's snapshots are
    r = run_with_readonly_data_dir(rig)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "integrity check of the copy: ok" in r.stdout
    assert marker(rig.data / "drop.db") == "snap"


def test_check_passes_on_a_wal_snapshot_copy_in_a_read_only_directory(rig):
    rig.shim_sqlite3()
    _check_passes(rig)


@pytest.mark.parametrize("damage", ["truncated", "text"])
def test_check_refuses_a_bad_copy_before_anything_is_moved(rig, damage):
    rig.shim_sqlite3()
    db = rig.snap / "drop.db"
    if damage == "truncated":
        db.write_bytes(db.read_bytes()[: db.stat().st_size // 2])
    else:
        db.write_text("this is not a database\n" * 200)
    before = tree(rig.data)
    r = run_with_readonly_data_dir(rig)
    assert r.returncode == 1
    assert "failed its integrity check" in r.stderr
    assert tree(rig.data) == before
    assert rig.dirs("replaced-") == []
    assert rig.deployed() == []
    check_abnormal_end(rig, r.stderr, rig.baseline)
    assert marker(rig.data / "drop.db") == "live"


@pytest.mark.parametrize("body", [
    "#!/bin/bash\necho 'sqlite3: cannot start' >&2\nexit 127\n",
    "#!/bin/bash\necho 'Error: unknown option: -readonly' >&2\nexit 1\n",
])
def test_check_that_cannot_run_is_a_notice_and_the_restore_continues(rig, body):
    rig.shim_sqlite3(body)
    r = run_with_readonly_data_dir(rig)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "notice:" in r.stdout and "not checked" in r.stdout
    assert marker(rig.data / "drop.db") == "snap"


def test_check_refuses_an_empty_copy_even_without_sqlite3(rig):
    (rig.snap / "drop.db").write_bytes(b"")
    before = tree(rig.data)
    r = run_with_readonly_data_dir(rig)
    assert r.returncode == 1
    assert "is empty" in r.stderr
    assert tree(rig.data) == before
    assert rig.deployed() == []
    check_abnormal_end(rig, r.stderr, rig.baseline)
    assert marker(rig.data / "drop.db") == "live"


def test_check_refuses_a_database_without_the_drop_schema(rig):
    rig.shim_sqlite3()
    (rig.snap / "drop.db").unlink()
    scratch = rig.scratch / "no-schema"
    scratch.mkdir()
    make_snapshot_db(rig.snap / "drop.db", "snap", scratch, schema=False)
    before = tree(rig.data)
    r = run_with_readonly_data_dir(rig)
    assert r.returncode == 1
    assert "has no Drop schema" in r.stderr
    assert tree(rig.data) == before
    check_abnormal_end(rig, r.stderr, rig.baseline)
    assert marker(rig.data / "drop.db") == "live"


@pytest.mark.skipif(not shutil.which("sqlite3"), reason="no sqlite3 binary on this machine")
def test_check_with_the_real_sqlite3(rig):
    _check_passes(rig)


@pytest.mark.skipif(not shutil.which("sqlite3"), reason="no sqlite3 binary on this machine")
def test_real_sqlite3_refuses_a_truncated_copy(rig):
    db = rig.snap / "drop.db"
    db.write_bytes(db.read_bytes()[: db.stat().st_size // 2])
    r = run_with_readonly_data_dir(rig)
    assert r.returncode == 1
    assert "failed its integrity check" in r.stderr


# ---- path spellings and symlinks (finding 4) -----------------------------------------------


def _spellings(data: Path, name: str) -> list[str]:
    return [f"{data}/{name}/", f"{data}/{name}//", f"{data}//{name}", f"{data}/./{name}",
            f"{data}/./{name}//"]


@pytest.mark.parametrize("i", range(5))
def test_undo_accepts_a_real_replaced_directory_in_any_spelling(tmp_path, i):
    rig = Rig(tmp_path)
    replaced = completed_restore(rig)
    r = rig.run("--undo", _spellings(rig.data, replaced.name)[i])
    assert r.returncode == 0, r.stdout + r.stderr
    assert marker(rig.data / "drop.db") == "live"


def test_undo_refuses_a_symlinked_replaced_directory_in_every_spelling(rig):
    real = rig.data / "elsewhere"
    real.mkdir()
    make_db(real / "drop.db", "old")
    link = rig.data / "replaced-20261201T000000Z"
    link.symlink_to(real)
    before = tree(rig.data)
    for spelling in [str(link), *_spellings(rig.data, link.name)]:
        r = rig.run("--undo", spelling)
        assert r.returncode == 1, spelling
        assert tree(rig.data) == before
    assert not rig.stopped()
    assert marker(rig.data / "drop.db") == "live"


def test_undo_refuses_a_path_through_a_symlinked_data_directory(tmp_path):
    rig = Rig(tmp_path)
    replaced = completed_restore(rig)
    alias = tmp_path / "alias"
    alias.symlink_to(rig.data)
    before = tree(rig.data)
    for spelling in (f"{alias}/{replaced.name}", f"{alias}//{replaced.name}/",
                     f"{rig.data}/../data/{replaced.name}"):
        r = rig.run("--undo", spelling)
        assert r.returncode == 1, spelling
        assert tree(rig.data) == before
    # the data directory itself given through a symlink
    r = rig.run("--undo", f"{alias}/{replaced.name}", extra={"DROP_DATA_DIR": str(alias)})
    assert r.returncode == 1
    r = rig.run(DATE, extra={"DROP_DATA_DIR": str(alias)})
    assert r.returncode == 1
    assert tree(rig.data) == before
    assert not rig.stopped()


def test_undo_accepts_a_relative_path_from_the_callers_directory(tmp_path):
    rig = Rig(tmp_path)
    replaced = completed_restore(rig)
    r = subprocess.run(["bash", str(SCRIPT), "--undo", f"data/{replaced.name}"], cwd=tmp_path,
                       env=rig.env(), capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert marker(rig.data / "drop.db") == "live"


# ---- undo completed, deploy failed (finding 5) ---------------------------------------------


def test_undo_completed_but_deploy_failed_needs_only_deploy(tmp_path):
    rig = Rig(tmp_path)
    replaced = completed_restore(rig)
    r = rig.run("--undo", str(replaced), sudo=True, deploy_rc=1)
    assert r.returncode == 1
    assert "The undo is complete" in r.stderr
    assert "by hand" not in r.stderr
    cmd = next_command(r.stderr)
    assert shlex.split(cmd) == [str(rig.bin / "deploy.sh"), "abc123"]
    rig.reset_log()
    follow(rig, r.stderr)
    assert rig.deployed() == ["deploy abc123"]
    assert marker(rig.data / "drop.db") == "live"
    assert (side(rig.data / "drop.db-wal"), side(rig.data / "drop.db-shm")) == LIVE_SIDE


def test_restore_completed_but_deploy_failed_needs_only_deploy(rig):
    r = rig.run(DATE, sudo=True, deploy_rc=1)
    assert r.returncode == 1
    assert "The restore is complete on disk" in r.stderr
    assert shlex.split(next_command(r.stderr)) == [str(rig.bin / "deploy.sh"), "abc123"]
    check_abnormal_end(rig, r.stderr, rig.baseline)
    assert marker(rig.data / "drop.db") == "snap"
