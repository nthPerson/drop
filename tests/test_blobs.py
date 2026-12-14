import hashlib
import os
import stat
import sys

import pytest

from drop.server.blobs import BlobStore


def _tmp(store, uid, data):
    tmp = store.tmp_path(uid)
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_bytes(data)
    return tmp


UID_A = "01JFAAAAAAAAAAAAAAAAAAAAAA"
UID_B = "01JFBBBBBBBBBBBBBBBBBBBBBB"


def test_paths(tmp_path):
    store = BlobStore(tmp_path)
    h = hashlib.sha256(b"x").hexdigest()
    assert store.path(h) == tmp_path / h[:2] / h[2:4] / h
    assert store.tmp_path(UID_A) == tmp_path / "tmp" / UID_A


def test_commit_moves_temp_file_into_place(tmp_path):
    store = BlobStore(tmp_path)
    h = hashlib.sha256(b"data").hexdigest()
    tmp = _tmp(store, UID_A, b"data")
    store.commit(tmp, h)
    assert not tmp.exists()
    assert (tmp_path / h[:2] / h[2:4] / h).read_bytes() == b"data"
    assert store.exists(h)
    with store.open(h) as f:
        assert f.read() == b"data"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows enforces this itself")
def test_commit_syncs_the_temp_file_through_a_writable_handle(tmp_path, monkeypatch):
    """Windows can only flush a handle that is open for writing: `os.fsync` on a read-only one
    fails with EBADF there. This gives Linux the same rule, so the mistake fails on every OS."""
    import fcntl

    real_fsync = os.fsync
    synced_files = []

    def windows_like_fsync(fd):
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY:
                raise OSError(9, "Bad file descriptor")
            synced_files.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", windows_like_fsync)
    store = BlobStore(tmp_path)
    h = hashlib.sha256(b"data").hexdigest()
    store.commit(_tmp(store, UID_A, b"data"), h)
    assert len(synced_files) == 1  # the temp file is still flushed before the rename
    assert store.path(h).read_bytes() == b"data"


def test_commit_of_existing_hash_keeps_original(tmp_path):
    store = BlobStore(tmp_path)
    h = hashlib.sha256(b"data").hexdigest()
    store.commit(_tmp(store, UID_A, b"data"), h)
    original = store.path(h).stat().st_ino
    tmp = _tmp(store, UID_B, b"data")
    store.commit(tmp, h)
    assert not tmp.exists()
    assert store.path(h).stat().st_ino == original


def test_delete(tmp_path):
    store = BlobStore(tmp_path)
    h = hashlib.sha256(b"data").hexdigest()
    store.commit(_tmp(store, UID_A, b"data"), h)
    store.delete(h)
    assert not store.path(h).exists() and not store.exists(h)
    store.delete(h)  # already gone: no error


@pytest.mark.parametrize("bad", ["", "../" + "a" * 61, "A" * 64, "a" * 63, "a" * 65, "g" * 64,
                                 "a" * 63 + "\n", None])
def test_path_rejects_anything_but_lowercase_sha256(tmp_path, bad):
    with pytest.raises(ValueError):
        BlobStore(tmp_path).path(bad)


@pytest.mark.parametrize("bad", ["..", "../x", "", "a" * 26, UID_A + "\n", "8" + UID_A[1:]])
def test_tmp_path_rejects_non_ulids(tmp_path, bad):
    with pytest.raises(ValueError):
        BlobStore(tmp_path).tmp_path(bad)


def test_commit_fsyncs_every_new_directory_entry(tmp_path, monkeypatch):
    from drop.server import blobs as blobs_module

    synced = []
    monkeypatch.setattr(blobs_module, "_fsync_dir", synced.append)
    store = BlobStore(tmp_path)
    h = hashlib.sha256(b"one").hexdigest()
    store.commit(_tmp(store, UID_A, b"one"), h)
    # ab/ is a new entry in root, cd/ a new entry in ab/, the blob a new entry in cd/.
    assert set(synced) == {tmp_path, tmp_path / h[:2], tmp_path / h[:2] / h[2:4]}

    synced.clear()
    sibling = next(s for s in (hashlib.sha256(str(i).encode()).hexdigest() for i in range(10_000))
                   if s[:2] == h[:2] and s[2:4] != h[2:4])
    store.commit(_tmp(store, UID_B, b"x"), sibling)  # content irrelevant to the store
    # ab/ already exists: only ab/ (gains cd2/) and cd2/ (gains the blob) are synced.
    assert set(synced) == {tmp_path / sibling[:2], tmp_path / sibling[:2] / sibling[2:4]}


def test_tmp_dir_is_where_temp_files_go(tmp_path):
    from drop.server.blobs import BlobStore

    store = BlobStore(tmp_path)
    assert store.tmp_dir == tmp_path / "tmp"
    assert store.tmp_path(UID_A).parent == store.tmp_dir


@pytest.mark.parametrize("value, expected", [
    ("AB" * 32, "ab" * 32), ("ab" * 32, "ab" * 32), ("g" * 64, None), ("a" * 63, None),
    (None, None), (7, None),
])
def test_normal_sha256(value, expected):
    from drop.server.blobs import normal_sha256

    assert normal_sha256(value) == expected
