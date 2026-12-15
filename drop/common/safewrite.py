"""The one way Drop writes an item to disk: staged, verified, and never over anything.

`drop get` and the delivery agent both call `write_item`. Everything the manifest and the folder
decide is refused before anything is created. Files are then fetched into a staging folder at the
root, checked against their size and sha256, synced, and only then moved into place, each
top-level name with a no-replace rename; a clash gets a numbered name instead.
"""
import hashlib
import logging
import os
import shutil
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePath
from typing import Any

from drop.common import deny
from drop.common.fsops import (
    PartialMove,
    fsync_dir,
    is_link_like,
    mark_of_the_web,
    no_replace_rename,
    with_real_paths,
)
from drop.common.ids import is_id, new_id, ulid_ms
from drop.common.names import (
    WINDOWS_MAX_DIR,
    WINDOWS_MAX_PATH,
    ZONE_STREAM,
    Rename,
    numbered,
    plan_paths,
    safe_segment,
    utf16_units,
)
from drop.common.paths import PathError, has_unsafe_chars, normalize_rel_path
from drop.common.timeutil import from_iso, to_iso

log = logging.getLogger(__name__)

MAX_CLASH_NUMBER = 999
STAGING_PREFIX = ".drop-staging-"
HEAD_BYTES = 8
# The earliest modification time Windows can set (its clock starts in 1601), with a day to spare;
# the same bound on every OS, so an item is written alike everywhere. An earlier one is not set.
EARLIEST_MTIME = datetime(1601, 1, 2, tzinfo=UTC)
# A name made from a title is cut to this many UTF-16 code units (what Windows counts), the same
# on every OS. With `.txt`, the staging folder at the root and the 16-unit Mark of the Web stream
# it fits below a root of about 115 characters within Windows' 259; and at most 3 UTF-8 bytes per
# unit keep it far below the 255-byte segment limit elsewhere.
TITLE_NAME_UNITS = 80

WRITE_REFUSED_CODES = frozenset({
    "bad_path", "path_too_long", "size_mismatch", "hash_mismatch", "symlink_in_path",
    "not_a_directory", "too_many_clashes", "bad_manifest", "bad_server_url",
    "no_mark_of_the_web", "place_failed", "denied", "blocked_type",
})


@dataclass(frozen=True)
class ManifestFile:
    path: str
    sha256: str
    size: int
    mtime: str | None = None
    key: object = None  # the caller's handle for `fetch` (an entry id, a blob hash, ...)
    mode_exec: bool = False


class WriteRefused(Exception):
    """The item was not written. `code` says why; for `bad_path`, `detail` is the PathError code.

    `placed` and `renames` say what this call had already put in place when it was refused; only
    a refusal while placing the top-level names (`too_many_clashes`, `place_failed` on a later
    name) can carry entries. `partial` names, relative to the target folder, a top-level folder
    whose move was cut short (`place_failed` after the name was claimed): it is left there,
    holding part of the item, and is not in `placed`.
    """

    def __init__(self, code: str, detail: str = "", *, placed: list[Path] | None = None,
                 renames: list[Rename] | None = None, partial: str | None = None):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail
        self.placed = list(placed or [])
        self.renames = list(renames or [])
        self.partial = partial


@dataclass(frozen=True)
class WriteResult:
    placed: list[Path]
    renames: list[Rename]


Fetch = Callable[[ManifestFile, Callable[[bytes], None]], None]
# (lexical target directory, planned relative paths) -> None, or raise WriteRefused
Vet = Callable[[Path, list[str]], None]
# (planned relative path, first HEAD_BYTES bytes) -> None, or raise WriteRefused
VetHead = Callable[[str, bytes], None]


def write_item(root: Path, files: list[ManifestFile], empty_dirs: list[str], fetch: Fetch, *,
               sub: str = "", host_url: str | None = None, restore_exec: bool = False,
               vet: Vet | None = None, vet_head: VetHead | None = None,
               denied_paths: Sequence[PurePath] = (), allow_tool_files: bool = False,
               home: PurePath | None = None,
               before_place: Callable[[], None] | None = None) -> WriteResult:
    """Write one item below `root`/`sub`, or raise `WriteRefused`.

    `fetch(file, sink)` passes the file's bytes to `sink`, in order, in as many calls as it likes.
    Every refusal the manifest and the existing folders decide, `vet`'s included, comes before
    anything is created. A failure while fetching or checking places nothing and removes the
    staging folder and the `sub` folders this call made. Only a failure while moving the
    top-level names into place leaves the earlier names placed, and says so in the refusal's
    `placed`. The deny list (`deny.check`) always applies, with `denied_paths` added to it,
    `allow_tool_files` passed on and `home` the folder in which nothing is written into a dot
    folder that `sub` or the item names (one `root` itself lies in is the owner's choice); each
    of them is matched where it really is as well as as given. The executable bit is set only
    with `restore_exec` on a `mode_exec` file (POSIX). `before_place()` runs once everything is
    staged and verified, right before the first name is moved into place: whatever it raises
    propagates, with nothing placed and the staging removed.
    `placed` in the result holds absolute resolved paths.
    """
    if host_url is not None and has_unsafe_chars(host_url):
        raise WriteRefused("bad_server_url")
    segments = sub_segments(sub)
    try:
        planned, plan_renames = plan_paths([f.path for f in files] + list(empty_dirs),
                                           dir_count=len(empty_dirs))
    except PathError as exc:
        raise WriteRefused("bad_path", exc.code) from None
    planned_files = planned[: len(files)]
    mtimes = [_mtime_to_set(f) for f in files]

    try:
        base = root.resolve(strict=True)
    except OSError:
        raise WriteRefused("not_a_directory", "root") from None
    if not base.is_dir():
        raise WriteRefused("not_a_directory", "root")
    _check_existing_sub(base, segments)
    staging_name = STAGING_PREFIX + new_id()
    if sys.platform == "win32":
        problem = windows_length_problem(str(base), segments, planned, len(empty_dirs),
                                         staging_name)
        if problem is not None:
            raise WriteRefused("path_too_long", problem)
    target = base.joinpath(*segments)
    _check_deny(base, segments, planned, denied_paths, allow_tool_files=allow_tool_files,
                home=home)
    if vet is not None:
        vet(target, list(planned))  # a copy: nothing a vet does to it changes what is placed

    created: list[Path] = []
    staging: Path | None = None
    done = False
    try:
        _make_sub(base, segments, created)
        os.mkdir(base / staging_name)
        staging = base / staging_name
        for f, rel, mtime in zip(files, planned_files, mtimes, strict=True):
            _stage_file(staging, rel, f, fetch, host_url=host_url, mtime=mtime,
                        restore_exec=restore_exec, vet_head=vet_head)
        for rel in planned[len(files):]:
            os.makedirs(staging.joinpath(*rel.split("/")), exist_ok=True)
        # The download may have taken long: check the folder chain again just before placing.
        _check_sub_chain(base, segments)
        if before_place is not None:
            before_place()
        result = _place_all(staging, target, planned, plan_renames)
        fsync_dir(target)
        done = True
    finally:
        if staging is not None:
            _remove_staging(staging)
        if not done:
            for folder in reversed(created):
                try:
                    os.rmdir(folder)
                except OSError:
                    pass  # no longer empty: something was placed in it, or someone wrote there
    return result


def _check_deny(base: Path, segments: list[str], planned: list[str],
                denied_paths: Sequence[PurePath], *, allow_tool_files: bool,
                home: PurePath | None) -> None:
    """`deny.check`, given what only the disk can tell: where the target really is, whether its
    worktree is one, and the names already in it."""
    target = base.joinpath(*segments)
    worktree = deny.worktree_root(base)  # never from `sub`: only an existing base folder
    if worktree is not None and not os.path.lexists(Path(worktree) / ".git"):
        worktree = None
    try:
        existing = os.listdir(target)
    except OSError:  # not there yet, or not a folder: nothing in it to count
        existing = []
    deny.check(target, planned, with_real_paths(denied_paths), allow_tool_files=allow_tool_files,
               real_target=_real_target(base, segments), worktree=worktree,
               homes=with_real_paths([home]) if home is not None else (), existing=existing,
               root=base)
    if not allow_tool_files:  # the flag lifts the git-layout rule, as it does in `check`
        deny.check_chain(segments, _chain_listings(base, segments))


def _chain_listings(base: Path, segments: list[str]) -> list[list[str]]:
    """The names in `base` and in each folder of `sub` below it, the target last; empty for a
    folder that is not there (yet)."""
    listings, cur = [], base
    for depth in range(len(segments) + 1):
        if depth:
            cur = cur / segments[depth - 1]
        try:
            listings.append(os.listdir(cur))
        except OSError:  # not there yet, or not a folder: nothing in it to count
            listings.append([])
    return listings


def _real_target(base: Path, segments: list[str]) -> Path:
    """`base`/`segments` with the part that exists resolved (an 8.3 short name such as
    `STARTU~1` becomes the folder it names) and the rest appended as given."""
    cur, depth = base, 0
    for segment in segments:
        if not os.path.lexists(cur / segment):
            break
        cur, depth = cur / segment, depth + 1
    return Path(os.path.realpath(cur)).joinpath(*segments[depth:])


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


def _mtime_to_set(f: ManifestFile) -> float | None:
    """The timestamp to give the file, None to leave it; `bad_manifest` for a malformed one."""
    if f.mtime is None:
        return None
    try:
        when = from_iso(f.mtime)
        well_formed = to_iso(when) == f.mtime
    except (TypeError, ValueError):
        well_formed = False
    if not well_formed:
        raise WriteRefused("bad_manifest", f.path)
    return when.timestamp() if when >= EARLIEST_MTIME else None


def _check_folder(path: Path, segment: str, base: Path) -> None:
    """`path` must be a real directory (no link of any kind) whose real path is under `base`."""
    if is_link_like(path):
        raise WriteRefused("symlink_in_path", segment)
    if not path.is_dir():
        raise WriteRefused("not_a_directory", segment)
    try:
        inside = path.resolve(strict=True).is_relative_to(base)
    except OSError:
        inside = False
    if not inside:
        raise WriteRefused("bad_path", "outside_root")


def _check_existing_sub(base: Path, segments: list[str]) -> None:
    """Check the part of `sub` that exists already, creating nothing."""
    cur = base
    for segment in segments:
        cur = cur / segment
        if not os.path.lexists(cur):
            return
        _check_folder(cur, segment, base)


def _check_sub_chain(base: Path, segments: list[str]) -> None:
    """Check every `sub` folder again, all of which exist by now."""
    cur = base
    for segment in segments:
        cur = cur / segment
        _check_folder(cur, segment, base)


def _make_sub(base: Path, segments: list[str], created: list[Path]) -> None:
    """Create the missing `sub` folders one by one, each checked again once it is there; append
    each folder this call made to `created`."""
    cur = base
    for segment in segments:
        cur = cur / segment
        try:
            os.mkdir(cur)
            created.append(cur)
        except FileExistsError:
            pass
        _check_folder(cur, segment, base)


def windows_length_problem(base: str, segments: list[str], planned: list[str], dir_count: int,
                           staging_name: str) -> str | None:
    """The first planned path that does not fit Windows' limits below `base`, or None.

    Counted in UTF-16 units. A file's full path with the Mark of the Web stream must be at most
    WINDOWS_MAX_PATH, a directory's (every parent, every empty directory) at most
    WINDOWS_MAX_DIR. Both the staged path and the final one must fit, the final one with its
    top-level name lengthened by the longest clash suffix.
    """
    base = base.rstrip("\\")
    clash = utf16_units(f" ({MAX_CLASH_NUMBER})")
    staged_dir = utf16_units(base) + 1 + utf16_units(staging_name)
    target_dir = utf16_units("\\".join([base, *segments]))
    first_dir = len(planned) - dir_count
    for index, rel in enumerate(planned):
        units = [utf16_units(part) for part in rel.split("/")]
        for prefix, extra in ((staged_dir, 0), (target_dir, clash)):
            full = prefix + extra + sum(units) + len(units)  # a separator before each part
            parent = prefix if len(units) == 1 else full - 1 - units[-1]
            if parent > WINDOWS_MAX_DIR:
                return rel
            if index >= first_dir:
                if full > WINDOWS_MAX_DIR:
                    return rel
            elif full + utf16_units(ZONE_STREAM) > WINDOWS_MAX_PATH:
                return rel
    return None


def _stage_file(staging: Path, rel: str, f: ManifestFile, fetch: Fetch, *, host_url: str | None,
                mtime: float | None, restore_exec: bool, vet_head: VetHead | None) -> None:
    staged = staging.joinpath(*rel.split("/"))
    staged.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    head = bytearray()
    count = 0
    exe = restore_exec and f.mode_exec and sys.platform != "win32"
    # Created fresh, never over anything; the kernel applies the umask to this mode atomically
    # (never read with os.umask, which would change it for every thread of the process).
    mode = 0o777 if exe else 0o666
    with open(staged, "xb", opener=lambda path, flags: os.open(path, flags, mode)) as fh:
        def sink(chunk: bytes) -> None:
            nonlocal count
            count += len(chunk)
            if count > f.size:
                raise WriteRefused("size_mismatch", f.path)
            if len(head) < HEAD_BYTES:
                head.extend(chunk[: HEAD_BYTES - len(head)])
            digest.update(chunk)
            fh.write(chunk)

        fetch(f, sink)
        fh.flush()
        os.fsync(fh.fileno())
    if count != f.size:
        raise WriteRefused("size_mismatch", f.path)
    if digest.hexdigest() != f.sha256.lower():
        raise WriteRefused("hash_mismatch", f.path)
    if vet_head is not None:
        vet_head(rel, bytes(head))
    # The mark first: writing the stream must not disturb the modification time set after it.
    try:
        mark_of_the_web(staged, host_url)
    except OSError:  # FAT32, exFAT, some SMB shares: the mark fails closed
        raise WriteRefused("no_mark_of_the_web", rel) from None
    if exe:
        # Keep x only where that class may also read: u+x, and g+x / o+x only with g+r / o+r.
        st_mode = os.stat(staged).st_mode
        kept = st_mode & ~(0o111 & ~((st_mode & 0o444) >> 2))
        if kept != st_mode:
            os.chmod(staged, kept)
    if mtime is not None:
        try:
            os.utime(staged, (time.time(), mtime))
        except (OSError, OverflowError):
            pass  # a time this system cannot set: the file is written without it


def _place_all(staging: Path, target: Path, planned: list[str],
               plan_renames: list[Rename]) -> WriteResult:
    """Move each top-level name from `staging` into `target`, in manifest order."""
    # Top-level names plan_paths already renamed: a clash on one is folded into their entries.
    renamed_tops = {r.written.split("/", 1)[0] for r in plan_renames
                    if r.original.split("/", 1)[0] != r.written.split("/", 1)[0]}
    placed: list[Path] = []
    clash_renames: list[Rename] = []
    final_top: dict[str, str] = {}

    def renames() -> list[Rename]:
        mine = [Rename(r.original, _with_top(r.written, final_top)) for r in plan_renames
                if r.written.split("/", 1)[0] in final_top]
        return mine + clash_renames

    for top in dict.fromkeys(p.split("/", 1)[0] for p in planned):
        try:
            name = _place(staging / top, target, top)
        except WriteRefused as refused:
            raise WriteRefused(refused.code, refused.detail, placed=placed, renames=renames(),
                               partial=refused.partial) from None
        except OSError:  # EXDEV, EACCES, a partial move: not a clash, so no other number
            raise WriteRefused("place_failed", top, placed=placed, renames=renames()) from None
        placed.append(target / name)
        final_top[top] = name
        if name != top and top not in renamed_tops:
            clash_renames.append(Rename(top, name))
    return WriteResult(placed, renames())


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
        except PartialMove:  # the name was claimed, then the move broke off: it is left there
            raise WriteRefused("place_failed", name, partial=candidate) from None
    raise WriteRefused("too_many_clashes", name)


def _with_top(path: str, final_top: dict[str, str]) -> str:
    top, sep, rest = path.partition("/")
    return final_top.get(top, top) + sep + rest


def _remove_staging(staging: Path) -> None:
    try:
        shutil.rmtree(staging)
    except OSError:
        left = sum(len(d) + len(f) for _, d, f in os.walk(staging))
        log.warning("staging left behind: %d entries", left)  # sweep_staging takes it later


def sweep_staging(root: Path, *, older_than_s: float = 3600,
                  now: Callable[[], float] = time.time) -> int:
    """Remove `root/.drop-staging-<ULID>` folders whose ULID is older than `older_than_s`
    (left by a writer that was killed); return how many were removed. Anything link-like, and
    any name that is not exactly that pattern, is left alone."""
    cutoff_ms = (now() - older_than_s) * 1000
    removed = failed = 0
    for entry in os.scandir(root):
        ulid = entry.name[len(STAGING_PREFIX):]
        if not (entry.name.startswith(STAGING_PREFIX) and is_id(ulid)):
            continue
        path = Path(entry.path)
        if is_link_like(path) or not entry.is_dir(follow_symlinks=False):
            continue
        if ulid_ms(ulid) >= cutoff_ms:
            continue
        try:
            shutil.rmtree(path)
            removed += 1
        except OSError:
            failed += 1
    if failed:
        log.warning("stale staging not removed: %d folders", failed)
    return removed


def _cut(name: str) -> str:
    """`name` cut to TITLE_NAME_UNITS UTF-16 code units, between characters (never inside a
    surrogate pair, so never inside a UTF-8 sequence either)."""
    units = 0
    for i, ch in enumerate(name):
        units += 2 if ord(ch) > 0xFFFF else 1
        if units > TITLE_NAME_UNITS:
            return name[:i]
    return name


def text_item_file(item: dict[str, Any]) -> tuple[ManifestFile, bytes]:
    """A text or link item as `<title>.txt` (or `<id>.txt`), holding the text and a newline.

    A title holding a control or bidi character falls back to the id; a title already ending in
    `.txt` gets no second one. `ValueError` when the text is not a string.
    """
    text, title = item.get("text"), item.get("title")
    if not isinstance(text, str):
        # ValueError, as callers expect of a malformed item (drop get maps it to bad_response).
        raise ValueError("the item's text is not a string")  # noqa: TRY004
    if isinstance(title, str) and title and not has_unsafe_chars(title):
        # Cutting may leave a trailing dot or space, which safe_segment removes again.
        stem = safe_segment(_cut(safe_segment(title.replace("/", "_").replace("\\", "_"))))
        name = stem if stem.lower().endswith(".txt") else f"{stem}.txt"
    else:
        name = f"{item['id']}.txt"
    data = (text + "\n").encode("utf-8")
    return ManifestFile(name, hashlib.sha256(data).hexdigest(), len(data)), data
