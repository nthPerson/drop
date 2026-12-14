"""The whole-branch review's critical finding, end to end: an item posted after a snapshot must
survive a restore of that snapshot, the sweeps that follow it, and the undo of the restore."""

import os
import shutil
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from drop.common.timeutil import now_utc
from drop.server import db
from drop.server.blobs import BlobStore
from drop.server.events import EventLog
from drop.server.sweeper import snapshot, sweep

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "restore.sh"
DB_FILES = ("drop.db", "drop.db-wal", "drop.db-shm")


def post_file(dclient, upload_bytes, name, data):
    h = upload_bytes(dclient, data)
    r = dclient.post("/api/v1/items", json={"kind": "file", "entries": [
        {"path": name, "sha256": h, "size": len(data), "mime": "application/octet-stream"}]})
    assert r.status_code == 201, r.text
    return r.json()["id"], h


def download(dclient, item_id):
    return dclient.get(f"/api/v1/items/{item_id}/files/0")


def age_blob_files(blobs: BlobStore, *hashes, by=timedelta(hours=2)):
    ts = (now_utc() - by).timestamp()
    for h in hashes:
        os.utime(blobs.path(h), (ts, ts))


def run_sweep(data_dir: Path) -> dict:
    conn = db.connect(data_dir / "drop.db")
    try:
        return sweep(conn, BlobStore(data_dir / "blobs"), EventLog(conn), now_utc())
    finally:
        conn.close()


def take_snapshot(data_dir: Path) -> str:
    conn = db.connect(data_dir / "drop.db")
    try:
        return snapshot(conn, data_dir, now_utc()).name
    finally:
        conn.close()


def move_db_files(src: Path, dest: Path) -> None:
    dest.mkdir(exist_ok=True)
    for name in DB_FILES:
        if (src / name).exists():
            os.replace(src / name, dest / name)


@pytest.fixture
def posted(settings, dclient, upload_bytes, blobs):
    """Item `first` before the snapshot, item `second` after it; both files over an hour old."""
    first, h1 = post_file(dclient, upload_bytes, "first.bin", b"posted before the snapshot")
    day = take_snapshot(settings.data_dir)
    second, h2 = post_file(dclient, upload_bytes, "second.bin", b"posted after the snapshot")
    age_blob_files(blobs, h1, h2)
    return day, (first, h1), (second, h2)


def test_second_item_can_be_put_back_from_quarantine_after_restore_sweep_and_undo(
    settings, dclient, blobs, posted
):
    day, (first, _), (second, h2) = posted
    data = settings.data_dir
    replaced, undone = data / "replaced-T", data / "undone-T"

    # The restore, as restore.sh does it: the live files aside, the snapshot's copy in place.
    move_db_files(data, replaced)
    shutil.copyfile(data / "snapshots" / day / "drop.db", data / "drop.db")
    run_sweep(data)  # the restored app's first sweep: the second file has no row there

    quarantined = data / "quarantine" / now_utc().strftime("%Y-%m-%d") / h2
    assert not blobs.exists(h2)
    assert quarantined.is_file(), "the sweep deleted the only copy of the second item's file"
    assert quarantined.read_bytes() == b"posted after the snapshot"

    # The undo: the restored database aside, the original back.
    move_db_files(data, undone)
    move_db_files(replaced, data)
    # Putting the file back by hand, as the guide says: move it to its shard path.
    blobs.path(h2).parent.mkdir(parents=True, exist_ok=True)
    os.replace(quarantined, blobs.path(h2))
    run_sweep(data)

    assert download(dclient, first).content == b"posted before the snapshot"
    assert download(dclient, second).content == b"posted after the snapshot"


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"),
                    reason="restore.sh needs bash on a POSIX host")
def test_restore_script_keeps_the_second_item_downloadable_after_sweep_and_undo(
    settings, dclient, blobs, posted, tmp_path_factory
):
    day, (first, h1), (second, h2) = posted
    data = settings.data_dir
    stubs = tmp_path_factory.mktemp("stubs")
    for name in ("docker", "deploy.sh"):
        (stubs / name).write_text("#!/bin/bash\nexit 0\n")
        (stubs / name).chmod(0o755)
    env = {
        **os.environ,
        "DROP_DATA_DIR": str(data), "DROP_SUDO": "", "DROP_DOCKER": str(stubs / "docker"),
        "DROP_DEPLOY": str(stubs / "deploy.sh"), "DROP_OWNER": f"{os.getuid()}:{os.getgid()}",
        "DROP_STAMP": "20261214T120000Z",
    }

    def restore_sh(*args):
        r = subprocess.run(["bash", str(SCRIPT), *args, "tag1"], env=env, capture_output=True,
                           text=True, timeout=60, check=False)
        assert r.returncode == 0, r.stdout + r.stderr
        return r

    restore_sh(day)
    assert download(dclient, second).status_code == 404  # restored: the second item is gone
    run_sweep(data)  # the restored app's first sweep: the second file has no row there
    assert not blobs.exists(h2)

    env["DROP_STAMP"] = "20261214T130000Z"
    restore_sh("--undo", str(data / "replaced-20261214T120000Z"))
    run_sweep(data)  # the undone app's first sweep finds every file it refers to

    assert download(dclient, first).content == b"posted before the snapshot"
    r = download(dclient, second)
    assert r.status_code == 200, f"after the undo the second item's file is gone: {r.text}"
    assert r.content == b"posted after the snapshot"
    assert blobs.exists(h1) and blobs.exists(h2)
