"""`drop get`, `pin`, `unpin` and `rm`.

`drop get` writes through the one safe writer (`drop.common.safewrite`): staged, checked against
each sha256, never over anything, never with an executable bit. Everything the server's answer
alone decides is checked before the first byte is fetched.
"""

import argparse
import hashlib
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from drop.cli.api import ApiClient, bad_response
from drop.cli.errors import EXIT_REFUSED, EXIT_USAGE, CliError
from drop.cli.output import Context, Result
from drop.cli.refs import resolve_ref
from drop.common.ids import is_id
from drop.common.names import safe_segment
from drop.common.paths import has_unsafe_chars
from drop.common.safewrite import (
    MAX_CLASH_NUMBER,
    Fetch,
    ManifestFile,
    WriteRefused,
    write_item,
)
from drop.common.timeutil import from_iso, to_iso

_SHA256 = re.compile(r"[0-9a-fA-F]{64}")
# The earliest modification time Windows can set (its clock starts in 1601), with a day to spare;
# the same bound on every OS, so an item is written alike everywhere.
EARLIEST_MTIME = datetime(1601, 1, 2, tzinfo=UTC)
# A name made from a title is cut to this many UTF-16 code units (what Windows counts), the same
# on every OS. With `.txt` and the writer's staging folder it fits below an --out of about 130
# characters within Windows' 259; and at most 3 UTF-8 bytes per unit keep it far below the
# 255-byte segment limit elsewhere.
TITLE_NAME_UNITS = 80

# WriteRefused code -> (message, hint). The message is followed by the refusal's detail.
_REFUSED = {
    "bad_path": ("A path in this item is not one Drop writes", None),
    "path_too_long": ("A path in this item would be too long for Windows in this folder",
                      "Use a folder with a shorter path for --out."),
    "size_mismatch": ("A file's size did not match the item",
                      "Try again; if it fails again, the server's copy is damaged."),
    "hash_mismatch": ("A file's contents did not match its checksum",
                      "Try again; if it fails again, the server's copy is damaged."),
    "symlink_in_path": ("The folder is reached through a link", None),
    "not_a_directory": ("The folder to write to is not a directory",
                        "Name an existing folder with --out."),
}


def register(subparsers: Any) -> None:
    p = subparsers.add_parser("get", help="write an item's files, or its text, to a folder")
    p.add_argument("ref", metavar="ID|latest[:kind]")
    p.add_argument("--out", default=".", metavar="DIR",
                   help="an existing folder (default: the current directory)")
    p.set_defaults(func=get)

    p = subparsers.add_parser("pin", help="keep an item until it is unpinned")
    p.add_argument("ref", metavar="ID|latest[:kind]")
    p.set_defaults(func=pin)

    p = subparsers.add_parser("unpin", help="let a pinned item expire again")
    p.add_argument("ref", metavar="ID|latest[:kind]")
    p.set_defaults(func=unpin)

    p = subparsers.add_parser("rm", help="delete an item from the feed (by id only)")
    p.add_argument("ref", metavar="ID")
    p.set_defaults(func=rm)


# --- get ------------------------------------------------------------------------------------


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _mtime(entry: dict[str, Any]) -> str | None:
    """The entry's mtime, or `bad_mtime` when the writer could not set it."""
    mtime = entry.get("mtime")
    if mtime is None:
        return None
    try:
        usable = to_iso(from_iso(mtime)) == mtime and from_iso(mtime) >= EARLIEST_MTIME
    except (TypeError, ValueError):
        usable = False
    if not usable:
        raise CliError("bad_mtime",
                       f"The server gave {entry['path']} a modification time Drop cannot set "
                       f"({mtime!r}); nothing was written.", exit_code=EXIT_REFUSED)
    return mtime


def _manifest(item: dict[str, Any]) -> tuple[list[ManifestFile], list[str]]:
    """The item's files and empty folders; `bad_response` for an entry the writer cannot use."""
    entries = item.get("entries")
    if not isinstance(entries, list):
        raise bad_response()
    files: list[ManifestFile] = []
    dirs: list[str] = []
    for e in entries:
        if not isinstance(e, dict) or not isinstance(e.get("path"), str):
            raise bad_response()
        if e.get("type") == "dir":
            dirs.append(e["path"])
        elif (e.get("type") == "file" and isinstance(e.get("sha256"), str)
              and _SHA256.fullmatch(e["sha256"]) and _is_count(e.get("size"))
              and _is_count(e.get("idx"))):
            files.append(ManifestFile(e["path"], e["sha256"], e["size"], _mtime(e), key=e["idx"]))
        else:
            raise bad_response()
    return files, dirs


def _cut(name: str) -> str:
    """`name` cut to TITLE_NAME_UNITS UTF-16 code units, between characters (never inside a
    surrogate pair, so never inside a UTF-8 sequence either)."""
    units = 0
    for i, ch in enumerate(name):
        units += 2 if ord(ch) > 0xFFFF else 1
        if units > TITLE_NAME_UNITS:
            return name[:i]
    return name


def _text_file(item: dict[str, Any]) -> tuple[ManifestFile, bytes]:
    """A text or link item as `<title>.txt` (or `<id>.txt`), holding the text and a newline."""
    text, title = item.get("text"), item.get("title")
    if not isinstance(text, str):
        raise bad_response()
    if isinstance(title, str) and title:
        # Cutting may leave a trailing dot or space, which safe_segment removes again.
        stem = safe_segment(_cut(safe_segment(title.replace("/", "_").replace("\\", "_"))))
    else:
        stem = item["id"]
    data = (text + "\n").encode("utf-8")
    return ManifestFile(f"{stem}.txt", hashlib.sha256(data).hexdigest(), len(data)), data


def _serve(data: bytes) -> Fetch:
    """A fetch that hands over `data`: a text item's bytes are already here."""
    return lambda f, sink: sink(data)


def _fetcher(api: ApiClient, item_id: str) -> Fetch:
    def fetch(f: ManifestFile, sink: Callable[[bytes], None]) -> None:
        with api.stream(f"/api/v1/items/{item_id}/files/{f.key}") as response:
            for chunk in response.iter_bytes():
                sink(chunk)

    return fetch


def _refusal(refused: WriteRefused, out: Path) -> CliError:
    if refused.code == "too_many_clashes":
        return CliError("too_many_clashes",
                        f"{refused.detail} was not written: it and its numbered names up to "
                        f"({MAX_CLASH_NUMBER}) already exist in {out}.", exit_code=EXIT_REFUSED,
                        hint="Move the earlier copies away, or use another folder for --out.")
    text, hint = _REFUSED.get(refused.code, ("Drop refused to write this item", None))
    detail = f" ({refused.detail})" if refused.detail else ""
    return CliError(refused.code, f"{text}{detail}; nothing was written.",
                    exit_code=EXIT_USAGE if refused.code == "not_a_directory" else EXIT_REFUSED,
                    hint=hint)


def get(args: argparse.Namespace, ctx: Context) -> Result:
    out = Path(args.out)
    if not out.is_dir():
        raise CliError("not_a_directory", f"{args.out} is not a directory.", exit_code=EXIT_USAGE,
                       hint="Name an existing folder with --out.")
    api = ctx.api()
    # The writer records the server as each file's origin (Windows' Mark of the Web).
    if has_unsafe_chars(api.base_url):
        raise CliError("bad_server_url",
                       "The server address in this machine's configuration holds a control or "
                       "bidi character.", exit_code=EXIT_REFUSED,
                       hint="Enrol again: drop enroll CODE --server https://HOST:PORT")
    item = resolve_ref(api, args.ref)
    if not (isinstance(item.get("id"), str) and is_id(item["id"])):  # it goes into URLs and names
        raise bad_response()
    if item.get("kind") in ("text", "link"):
        file, data = _text_file(item)
        files, dirs = [file], []
        fetch = _serve(data)
    elif item.get("kind") in ("file", "files", "dir"):
        files, dirs = _manifest(item)
        fetch = _fetcher(api, item["id"])
    else:
        raise bad_response()
    try:
        result = write_item(out, files, dirs, fetch, host_url=api.base_url)
    except WriteRefused as refused:
        raise _refusal(refused, out) from None
    except OSError as error:  # disk full, permission denied: not a refusal by the rules
        raise CliError("write_failed",
                       f"Drop could not write to {out}: {error.strerror or type(error).__name__}.",
                       exit_code=EXIT_REFUSED,
                       hint="Check that this user can write there and that the disk has room."
                       ) from None
    written = [str(p) for p in result.placed]
    renames = [{"from": r.original, "to": r.written} for r in result.renames]
    lines = [f"Wrote {p}." for p in written]
    lines += [f"Renamed {r['from']} to {r['to']}." for r in renames]
    return Result({"item": item["id"], "kind": item["kind"], "written": written,
                   "renames": renames}, lines)


# --- pin, unpin, rm -------------------------------------------------------------------------


def _pin_state(body: dict[str, Any]) -> dict[str, Any]:
    return {k: body[k] for k in ("id", "pinned", "expires_at")}


def pin(args: argparse.Namespace, ctx: Context) -> Result:
    api = ctx.api()
    item = _pin_state(api.put_json(f"/api/v1/items/{resolve_ref(api, args.ref)['id']}/pin", {}))
    return Result({"item": item}, [f"Pinned {item['id']}: it does not expire."])


def unpin(args: argparse.Namespace, ctx: Context) -> Result:
    api = ctx.api()
    item = _pin_state(api.delete_json(f"/api/v1/items/{resolve_ref(api, args.ref)['id']}/pin"))
    return Result({"item": item}, [f"Unpinned {item['id']}: it expires {item['expires_at']}."])


def rm(args: argparse.Namespace, ctx: Context) -> Result:
    # An id only: `latest` could name another item by the time a model runs this.
    if not is_id(args.ref.upper()):
        raise CliError("bad_ref", f"{args.ref!r} is not an item id; drop rm takes an id only.",
                       exit_code=EXIT_USAGE,
                       hint="Find the id with drop ls or drop show latest, then run: drop rm ID")
    item_id = args.ref.upper()
    ctx.api().delete(f"/api/v1/items/{item_id}")
    return Result({"deleted": item_id}, [f"Deleted {item_id}."])
