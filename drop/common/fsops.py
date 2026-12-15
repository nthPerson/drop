"""File-system operations the safe writer needs, for Linux and Windows."""
import errno
import os
import stat
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path, PurePath

from drop.common.names import ZONE_STREAM
from drop.common.paths import has_unsafe_chars

_AT_FDCWD = -100
_RENAME_NOREPLACE = 1


def write_atomically(path: Path, text: str, *, newline: str | None = None) -> None:
    """Writes `text` (UTF-8; `newline` as `open` takes it) to a new file beside `path`, syncs it,
    then renames it over `path`; on any failure the new file is removed and `path` is untouched.
    `mkstemp` creates the file with mode 0600 on POSIX, so a token is never readable by others,
    even briefly."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def fsync_dir(path: Path) -> None:
    """Make the names just created, renamed or replaced in the folder `path` durable. POSIX only:
    on Windows, and on a filesystem that refuses, it does nothing."""
    if sys.platform == "win32":
        return
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class PartialMove(OSError):
    """The destination name was claimed, then the move failed: `dst` may hold part of `src`."""


def no_replace_rename(src: Path, dst: Path) -> None:
    """Move `src` to `dst`; raise `FileExistsError` if anything is at `dst`, even a dangling link.

    `FileExistsError` means only that the destination name itself is taken. Linux uses
    renameat2 with RENAME_NOREPLACE. Where the filesystem does not support it (WSL's /mnt/c, for
    one), a file is hard-linked and then unlinked, which is still no-replace; a directory is
    claimed with mkdir and its children moved in one by one, which is no-replace but not atomic:
    any error after the destination was claimed (an interruption aside) is a `PartialMove`.
    """
    if sys.platform == "win32":
        # MoveFileEx without MOVEFILE_REPLACE_EXISTING refuses an existing destination; the
        # check first only gives every kind of destination the same FileExistsError.
        if os.path.lexists(dst):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(dst))
        os.rename(src, dst)
        return
    if not _renameat2_noreplace(src, dst):
        _move_without_rename(src, dst)


def _renameat2_noreplace(src: Path, dst: Path) -> bool:
    """renameat2(RENAME_NOREPLACE); False when the C library or the filesystem lacks it."""
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:
        return False
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
                          ctypes.c_uint]
    renameat2.restype = ctypes.c_int
    if renameat2(_AT_FDCWD, os.fsencode(src), _AT_FDCWD, os.fsencode(dst), _RENAME_NOREPLACE) == 0:
        return True
    err = ctypes.get_errno()
    if err in (errno.EINVAL, errno.ENOSYS):
        return False
    raise OSError(err, os.strerror(err), str(src), None, str(dst))


def _move_without_rename(src: Path, dst: Path) -> None:
    is_dir = stat.S_ISDIR(os.lstat(src).st_mode)
    # Claim the name; a FileExistsError here means `dst` itself is taken.
    if is_dir:
        os.mkdir(dst)
    else:
        os.link(src, dst, follow_symlinks=False)
    try:
        if is_dir:
            for child in os.listdir(src):
                _move_without_rename(Path(src, child), Path(dst, child))
            os.rmdir(src)
        else:
            os.unlink(src)
    except OSError as exc:
        # A clash below `dst` (or any other error there) is not a clash on `dst` itself.
        raise PartialMove(exc.errno, exc.strerror or type(exc).__name__, str(dst)) from exc


def is_link_like(path: Path) -> bool:
    """True for a symlink, a junction or (on Windows) any other reparse point."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode) or os.path.isjunction(path):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def mark_of_the_web(path: Path, host_url: str | None = None) -> None:
    """On Windows, mark `path` as downloaded from the internet; elsewhere do nothing."""
    if host_url is not None and has_unsafe_chars(host_url):
        raise ValueError("host_url holds a control character")
    if sys.platform != "win32":
        return
    zone = "[ZoneTransfer]\r\nZoneId=3\r\n"
    if host_url:
        zone += f"HostUrl={host_url}\r\n"
    with open(str(path) + ZONE_STREAM, "wb") as fh:
        fh.write(zone.encode("utf-8"))


def with_real_paths(paths: Iterable[PurePath]) -> list[PurePath]:
    """Each of `paths`, followed by where it really is when that differs (a link on the way, or
    on Windows an 8.3 short name): a resolved target must still match a protected path reached
    through a link. A path that cannot be resolved counts as given."""
    out: list[PurePath] = []
    for path in paths:
        out.append(path)
        try:
            real = Path(os.path.realpath(path))
        except (OSError, ValueError):
            continue
        if real != path:
            out.append(real)
    return out
