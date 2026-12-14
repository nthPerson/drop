"""Content-addressed blob store: `root/ab/cd/<sha256>`, with upload temp files in `root/tmp/`."""

import os
import re
from pathlib import Path
from typing import BinaryIO

from drop.common.ids import is_id

_SHA256 = re.compile(r"[0-9a-f]{64}")


def is_sha256(value: object) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def normal_sha256(value: object) -> str | None:
    """The lower-case form of a hex digest in either case, or None. Clients may send either."""
    sha256 = value.lower() if isinstance(value, str) else None
    return sha256 if is_sha256(sha256) else None


def _fsync_dir(path: Path) -> None:
    if os.name == "nt":  # directories cannot be opened for fsync on Windows
        return
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _make_dirs(path: Path) -> None:
    """Create `path` and its missing parents, making each new directory entry durable."""
    missing = []
    while not path.is_dir():
        missing.append(path)
        path = path.parent
    for directory in reversed(missing):
        directory.mkdir(exist_ok=True)
        _fsync_dir(directory.parent)


class BlobStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.tmp_dir = root / "tmp"  # upload temp files, named by upload id

    def path(self, sha256: str) -> Path:
        # Only 64 lower-case hex characters: the result can never leave `root`.
        if not is_sha256(sha256):
            raise ValueError("not a sha256 hex digest")
        return self.root / sha256[:2] / sha256[2:4] / sha256

    def exists(self, sha256: str) -> bool:
        return self.path(sha256).is_file()

    def tmp_path(self, upload_id: str) -> Path:
        if not is_id(upload_id):
            raise ValueError("not an upload id")
        return self.tmp_dir / upload_id

    def commit(self, tmp: Path, sha256: str) -> None:
        dest = self.path(sha256)
        if dest.exists():
            tmp.unlink()
            return
        # Opened for writing only because Windows cannot flush a read-only handle.
        with tmp.open("r+b") as f:
            os.fsync(f.fileno())
        _make_dirs(dest.parent)
        os.replace(tmp, dest)
        _fsync_dir(dest.parent)

    def delete(self, sha256: str) -> None:
        self.path(sha256).unlink(missing_ok=True)

    def open(self, sha256: str) -> BinaryIO:
        return self.path(sha256).open("rb")
