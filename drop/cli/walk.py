"""What `drop send` will send: the paths on the command line, walked into planned items.

Loose files together make one item (`file` or `files`); each folder is an item of its own
(`dir`). Symlinks (and Windows junctions) and special files are never followed nor sent, so a
walk cannot leave the folder it was given. Paths are NFC and checked against the server's rules
here, before any byte is uploaded.
"""

import os
import stat
import sys
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from fnmatch import fnmatch
from pathlib import Path

from drop.cli.errors import EXIT_NOT_FOUND, EXIT_REFUSED, EXIT_USAGE, CliError
from drop.common.paths import PathError, normalize_rel_path, validate_manifest
from drop.common.timeutil import to_iso

DEFAULT_EXCLUDES = (".git", ".hg", "node_modules", ".venv", "__pycache__", ".DS_Store", "Thumbs.db")


@dataclass(frozen=True)
class LocalFile:
    path: Path
    rel: str  # the path in the item: NFC, `/`-separated
    size: int
    mtime: str | None  # None when the file's time cannot be converted
    mode_exec: bool


@dataclass(frozen=True)
class Skipped:
    rel: str
    reason: str  # excluded, symlink, special or unreadable


@dataclass(frozen=True)
class PlannedItem:
    kind: str  # file, files or dir
    title: str
    files: list[LocalFile]
    empty_dirs: list[str]


def _nfc(name: str) -> str:
    return unicodedata.normalize("NFC", name)


def _mtime(st: os.stat_result) -> str | None:
    try:
        return to_iso(datetime.fromtimestamp(st.st_mtime, UTC))
    except (OSError, ValueError, OverflowError):  # before 1970 on Windows, or absurd anywhere
        return None


def _local_file(path: Path, rel: str, st: os.stat_result) -> LocalFile:
    return LocalFile(
        path=path,
        rel=rel,
        size=st.st_size,
        mtime=_mtime(st),
        mode_exec=sys.platform != "win32" and bool(st.st_mode & 0o111),
    )


def _readable(path: Path) -> bool:
    try:
        with open(path, "rb"):
            return True
    except OSError:
        return False


class _Walk:
    def __init__(self, excludes: Sequence[str]) -> None:
        self.excludes = tuple(excludes)
        self.skipped: list[Skipped] = []

    def excluded(self, name: str) -> bool:
        return any(fnmatch(name, pattern) for pattern in self.excludes)

    def folder(self, path: Path, rel: str, files: list[LocalFile], empty: list[str]) -> None:
        """Adds what is below `path` to `files` and `empty`; `rel` itself is an empty folder
        when nothing below it is sent."""
        try:
            with os.scandir(path) as scan:
                entries = sorted(scan, key=lambda e: e.name)
        except OSError:
            self.skipped.append(Skipped(rel, "unreadable"))
            return
        before = len(files), len(empty)
        for entry in entries:
            child, child_rel = Path(entry.path), f"{rel}/{_nfc(entry.name)}"
            if self.excluded(entry.name):
                self.skipped.append(Skipped(child_rel, "excluded"))
            elif entry.is_symlink() or entry.is_junction():
                self.skipped.append(Skipped(child_rel, "symlink"))
            elif entry.is_dir(follow_symlinks=False):
                self.folder(child, child_rel, files, empty)
            elif entry.is_file(follow_symlinks=False):
                try:  # unlike is_dir and is_file, stat raises when the file has just gone
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    self.skipped.append(Skipped(child_rel, "unreadable"))
                    continue
                self.file(child, child_rel, st, files)
            else:
                self.skipped.append(Skipped(child_rel, "special"))
        if (len(files), len(empty)) == before:
            empty.append(rel)

    def file(self, path: Path, rel: str, st: os.stat_result, files: list[LocalFile]) -> None:
        if _readable(path):
            files.append(_local_file(path, rel, st))
        else:
            self.skipped.append(Skipped(rel, "unreadable"))


def _checked(item: PlannedItem) -> PlannedItem:
    """The item, if the server would take its paths; otherwise exit 5 `bad_path`."""
    paths = [f.rel for f in item.files] + item.empty_dirs
    for rel in paths:
        try:
            normalize_rel_path(rel)
        except PathError as e:
            raise _bad_path(f"{rel!r} cannot be sent ({e.code}).") from None
    try:
        validate_manifest(paths)
    except PathError as e:
        raise _bad_path(f"The paths of {item.title!r} cannot be sent ({e.code}).") from None
    return item


def _bad_path(message: str) -> CliError:
    return CliError("bad_path", message, exit_code=EXIT_REFUSED,
                    hint="Rename the file or folder, or leave it out with --exclude.")


def plan_send(
    paths: list[Path], *, excludes: Sequence[str]
) -> tuple[list[PlannedItem], list[Skipped]]:
    """The items to send for `paths`, loose files first, and what was left out. A path named on
    the line is matched against `excludes` by its own name, like anything found in a folder, so
    `drop send *` leaves out `.git`, `.hg` and `node_modules` too."""
    walk = _Walk(excludes)
    loose: list[LocalFile] = []
    folders: list[PlannedItem] = []
    for path in paths:
        own_name = Path(os.path.abspath(path)).name
        name = _nfc(own_name)
        try:
            st = path.lstat()
        except FileNotFoundError:
            raise CliError("not_found", f"{str(path)!r} does not exist.",
                           exit_code=EXIT_NOT_FOUND) from None
        except OSError:
            walk.skipped.append(Skipped(name, "unreadable"))
            continue
        if walk.excluded(own_name):
            walk.skipped.append(Skipped(name, "excluded"))
        elif stat.S_ISLNK(st.st_mode) or path.is_junction():
            walk.skipped.append(Skipped(name, "symlink"))
        elif stat.S_ISDIR(st.st_mode):
            files: list[LocalFile] = []
            empty: list[str] = []
            walk.folder(path, name, files, empty)
            if files or empty:  # nothing when the folder itself could not be read
                folders.append(PlannedItem("dir", name, files, empty))
        elif stat.S_ISREG(st.st_mode):
            walk.file(path, name, st, loose)
        else:
            walk.skipped.append(Skipped(name, "special"))
    seen: set[str] = set()
    for f in loose:
        if f.rel in seen:
            raise CliError("name_clash", f"Two files are both named {f.rel}; send them "
                                         "separately or inside a folder.", exit_code=EXIT_USAGE)
        seen.add(f.rel)
    items = folders
    if loose:
        title = loose[0].rel if len(loose) == 1 else f"{len(loose)} files"
        items = [PlannedItem("file" if len(loose) == 1 else "files", title, loose, []), *folders]
    return [_checked(i) for i in items], walk.skipped
