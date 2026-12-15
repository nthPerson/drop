"""The one way Drop writes an item to disk: staged, verified, and never over anything.

`drop get` and the delivery agent both call `write_item`. Files are fetched into a staging
folder inside the target directory, checked against their size and sha256, and only then moved
into place, each top-level name with a no-replace rename; a clash gets a numbered name instead.
"""
import hashlib
import os
import shutil
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from drop.common.fsops import is_link_like, mark_of_the_web, no_replace_rename
from drop.common.ids import new_id
from drop.common.names import WINDOWS_MAX_PATH, Rename, numbered, plan_paths, safe_segment
from drop.common.paths import PathError, normalize_rel_path
from drop.common.timeutil import from_iso

MAX_CLASH_NUMBER = 999


@dataclass(frozen=True)
class ManifestFile:
    path: str
    sha256: str
    size: int
    mtime: str | None = None
    key: object = None  # the caller's handle for `fetch` (an entry id, a blob hash, ...)


class WriteRefused(Exception):
    """The item was not written. `code` says why; for `bad_path`, `detail` is the PathError code."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class WriteResult:
    placed: list[Path]
    renames: list[Rename]


Fetch = Callable[[ManifestFile, Callable[[bytes], None]], None]


def write_item(root: Path, files: list[ManifestFile], empty_dirs: list[str], fetch: Fetch, *,
               sub: str = "", host_url: str | None = None) -> WriteResult:
    """Write one item below `root`/`sub`, or raise `WriteRefused`.

    `fetch(file, sink)` passes the file's bytes to `sink`, in order, in as many calls as it likes.
    Refusals the manifest alone decides come before anything touches the disk; a failure while
    fetching or checking places nothing. Only a failure while moving the top-level names into
    place (`too_many_clashes` on a later name, say) leaves the earlier names placed. The
    executable bit is never set.
    """
    segments = sub_segments(sub)
    try:
        planned, plan_renames = plan_paths([f.path for f in files] + list(empty_dirs))
    except PathError as exc:
        raise WriteRefused("bad_path", exc.code) from None
    planned_files, planned_dirs = planned[: len(files)], planned[len(files) :]

    try:
        base = root.resolve(strict=True)
    except OSError:
        raise WriteRefused("not_a_directory", "root") from None
    if not base.is_dir():
        raise WriteRefused("not_a_directory", "root")
    staging_name = f".drop-staging-{new_id()}"
    if sys.platform == "win32":
        # The staged path is the longer one; it has to fit as well as the final one.
        staging = base.joinpath(*segments, staging_name)
        for p in planned:
            if len(str(staging.joinpath(*p.split("/")))) > WINDOWS_MAX_PATH:
                raise WriteRefused("path_too_long", p)

    target = _walk_sub(base, segments)
    # The spec's containment rule, checked on the real path whatever the checks above missed.
    try:
        inside = target.resolve(strict=True).is_relative_to(base)
    except OSError:
        inside = False
    if not inside:
        raise WriteRefused("bad_path", "outside_root")
    staging = target / staging_name
    os.mkdir(staging)  # outside the try: the finally removes only a folder this call made
    try:
        for f, rel in zip(files, planned_files, strict=True):
            _stage_file(staging.joinpath(*rel.split("/")), f, fetch, host_url)
        for rel in planned_dirs:
            os.makedirs(staging.joinpath(*rel.split("/")), exist_ok=True)
        tops = list(dict.fromkeys(p.split("/", 1)[0] for p in planned))
        placed: list[Path] = []
        clash_renames: list[Rename] = []
        final_top: dict[str, str] = {}
        for top in tops:
            name = _place(staging / top, target, top)
            placed.append(target / name)
            final_top[top] = name
            if name != top:
                clash_renames.append(Rename(top, name))
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    renames = [Rename(r.original, _with_top(r.written, final_top)) for r in plan_renames]
    return WriteResult(placed, renames + clash_renames)


def sub_segments(sub: str) -> list[str]:
    """The segments of `sub`, refused unless each is a name every OS holds unchanged.

    `sub` names a folder the owner chose, so a name `safe_segment` would change is refused, not
    renamed. This also keeps a segment such as `D:evil` from being joined as a Windows drive.
    """
    if not sub:
        return []
    try:
        segments = normalize_rel_path(sub).split("/")
    except PathError as exc:
        raise WriteRefused("bad_path", exc.code) from None
    if any(safe_segment(s) != s for s in segments):
        raise WriteRefused("bad_path", "unsafe_name")
    return segments


def _walk_sub(base: Path, segments: list[str]) -> Path:
    """Create the `segments` below `base`, refusing to pass through a link or a file."""
    cur = base
    for segment in segments:
        cur = cur / segment
        try:
            os.mkdir(cur)
        except FileExistsError:
            pass
        if is_link_like(cur):
            raise WriteRefused("symlink_in_path", segment)
        if not cur.is_dir():
            raise WriteRefused("not_a_directory", segment)
    return cur


def _stage_file(staged: Path, f: ManifestFile, fetch: Fetch, host_url: str | None) -> None:
    staged.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    count = 0
    # Created fresh with the default mode, so no executable bit; none is ever added.
    with open(staged, "xb") as fh:
        def sink(chunk: bytes) -> None:
            nonlocal count
            count += len(chunk)
            if count > f.size:
                raise WriteRefused("size_mismatch", f.path)
            digest.update(chunk)
            fh.write(chunk)

        fetch(f, sink)
    if count != f.size:
        raise WriteRefused("size_mismatch", f.path)
    if digest.hexdigest() != f.sha256.lower():
        raise WriteRefused("hash_mismatch", f.path)
    # The mark first: writing the stream must not disturb the modification time set after it.
    mark_of_the_web(staged, host_url)
    if f.mtime is not None:
        os.utime(staged, (time.time(), from_iso(f.mtime).timestamp()))


def _place(src: Path, target: Path, name: str) -> str:
    """Move `src` into `target` as `name`, or as the first free numbered name; return it."""
    is_dir = src.is_dir()
    for n in range(MAX_CLASH_NUMBER + 1):
        candidate = numbered(name, n, is_dir=is_dir) if n else name
        try:
            no_replace_rename(src, target / candidate)
            return candidate
        except FileExistsError:
            continue
    raise WriteRefused("too_many_clashes", name)


def _with_top(path: str, final_top: dict[str, str]) -> str:
    top, sep, rest = path.partition("/")
    return final_top.get(top, top) + sep + rest
