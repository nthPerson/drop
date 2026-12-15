"""`drop get`, `pin`, `unpin` and `rm`.

`drop get` writes through the one safe writer (`drop.common.safewrite`): staged, checked against
each sha256, never over anything, never with an executable bit. Everything the server's answer
alone decides is checked before the first byte is fetched. A well-formed mtime the writer
cannot set (before its EARLIEST_MTIME) is not refused: the file is written without it.
"""

import argparse
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path, PurePath
from typing import Any

from drop.cli.api import ApiClient, bad_response
from drop.cli.errors import EXIT_REFUSED, EXIT_USAGE, CliError
from drop.cli.output import Context, Result
from drop.cli.refs import resolve_ref
from drop.common import deny
from drop.common.ids import is_id
from drop.common.names import Rename
from drop.common.paths import has_unsafe_chars
from drop.common.safewrite import (
    MAX_CLASH_NUMBER,
    Fetch,
    ManifestFile,
    WriteRefused,
    text_item_file,
    write_item,
)
from drop.common.timeutil import from_iso, to_iso

_SHA256 = re.compile(r"[0-9a-fA-F]{64}")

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
    "bad_manifest": ("The server described a file in this item in a way Drop cannot use", None),
    "place_failed": ("A file could not be moved into place in this folder",
                     "Check that this user can write there, then try again."),
    "no_mark_of_the_web": ("This folder cannot hold Windows' mark of a downloaded file",
                           ("Get the item into a folder on an NTFS drive (your Downloads folder, "
                            "say), then copy it where you want it.")),
}

_OTHER_FOLDER = "Choose another folder for --out."
# `denied` refusal reason (the refusal's detail) -> (message, hint)
_DENIED = {
    "tool_name": (("This item's own name is one tools load or run on their own when they open a "
                   "folder (CLAUDE.md, .claude, .mcp.json, .vscode, .envrc, .git), so Drop does "
                   "not put it straight into this folder"),
                  ("If it is your own project's file, write it anyway: "
                   "drop get <id> --out DIR --allow-tool-files.")),
    "tool_folder": (("This folder is, or is inside, one that tools load on their own (.claude, "
                     ".vscode, .git and the like), and Drop never writes there"), _OTHER_FOLDER),
    "protected": (("This would write into a protected place (~/.ssh, startup folders, shell "
                   "start-up files, Drop's own settings and the like), and Drop never does"),
                  _OTHER_FOLDER),
    "home_dotfile": (("A name starting with a dot would land straight in your home folder, where "
                      "shells and tools read such files on their own"),
                     "Choose another folder for --out, such as your Downloads folder."),
    "git_layout": (("This item would give this folder HEAD with objects and refs, or HEAD with "
                    "commondir, which git takes for a repository and would use on its own"),
                   ("Choose another folder for --out; if it is your own repository, write it "
                    "anyway: drop get <id> --out DIR --allow-tool-files.")),
}


def register(subparsers: Any) -> None:
    p = subparsers.add_parser("get", help="write an item's files, or its text, to a folder")
    p.add_argument("ref", metavar="ID|latest[:kind]")
    p.add_argument("--out", default=".", metavar="DIR",
                   help="an existing folder (default: the current directory)")
    p.add_argument("--allow-tool-files", action="store_true",
                   help=("write an item named like a file tools load on their own (CLAUDE.md, "
                         ".claude, .mcp.json, .vscode, .envrc, .git) straight into --out, or one "
                         "that makes --out a git repository (HEAD with objects and refs, or "
                         "HEAD with commondir), for moving "
                         "your own project; it never allows writing into such a folder or a "
                         "protected one (~/.ssh, startup folders, shell start-up files), nor a "
                         "dot name straight into your home folder"))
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
    """The entry's mtime; `bad_response` when it is not in the server's own format."""
    mtime = entry.get("mtime")
    if mtime is None:
        return None
    try:
        well_formed = to_iso(from_iso(mtime)) == mtime
    except (TypeError, ValueError):
        well_formed = False
    if not well_formed:
        raise bad_response()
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
    if refused.code == "denied":
        text, hint = _DENIED.get(refused.detail, ("Drop does not write this here", _OTHER_FOLDER))
    else:
        text, hint = _REFUSED.get(refused.code, ("Drop refused to write this item", None))
    detail = f" ({refused.detail})" if refused.detail else ""
    if refused.placed or refused.partial:
        outcome = "only part of the item was written"
    else:
        outcome = "nothing was written"
    if refused.partial:
        outcome += f", and {_partial_path(refused, out)} was left there partly written"
    return CliError(refused.code, f"{text}{detail}; {outcome}.",
                    exit_code=EXIT_USAGE if refused.code == "not_a_directory" else EXIT_REFUSED,
                    hint=hint)


def _partial_path(refused: WriteRefused, out: Path) -> str | None:
    """The folder a cut-short move left in `out` (the writer's target for `drop get`), or None."""
    return str(out.resolve() / refused.partial) if refused.partial else None


def _home(ctx: Context) -> Path:
    """The home folder, absolute: a relative HOME must not lose its protection."""
    home_var = ctx.environ.get("USERPROFILE" if sys.platform == "win32" else "HOME")
    return Path(os.path.abspath(home_var if home_var else Path.home()))


def _denied_paths(ctx: Context) -> tuple[PurePath, ...]:
    return deny.builtin_paths(platform=sys.platform, home=_home(ctx), environ=ctx.environ,
                              config_dir=Path(os.path.abspath(ctx.config_dir())))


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
        try:
            file, data = text_item_file(item)
        except ValueError:
            raise bad_response() from None
        files, dirs = [file], []
        fetch = _serve(data)
    elif item.get("kind") in ("file", "files", "dir"):
        files, dirs = _manifest(item)
        fetch = _fetcher(api, item["id"])
    else:
        raise bad_response()
    try:
        result = write_item(out, files, dirs, fetch, host_url=api.base_url,
                            denied_paths=_denied_paths(ctx), home=_home(ctx),
                            allow_tool_files=args.allow_tool_files)
    except WriteRefused as refused:
        error = _refusal(refused, out)
        if not (refused.placed or refused.partial):
            raise error from None
        # Something is on disk: say what, in the shape doctor uses for a failure. A partly moved
        # folder is named in the message and in `partial`, never listed as written.
        written, renames, lines = _outcome(refused.placed, refused.renames)
        lines.append(f"drop: {error.message}")
        if error.hint:
            lines.append(f"hint: {error.hint}")
        return Result({"ok": False, "item": item["id"], "kind": item["kind"], "written": written,
                       "renames": renames, "partial": _partial_path(refused, out),
                       "error": error.as_json()}, lines, exit_code=EXIT_REFUSED)
    except OSError as error:  # disk full, permission denied: not a refusal by the rules
        raise CliError("write_failed",
                       f"Drop could not write to {out}: {error.strerror or type(error).__name__}.",
                       exit_code=EXIT_REFUSED,
                       hint="Check that this user can write there and that the disk has room."
                       ) from None
    written, renames, lines = _outcome(result.placed, result.renames)
    return Result({"item": item["id"], "kind": item["kind"], "written": written,
                   "renames": renames}, lines)


def _outcome(placed: list[Path], renamed: list[Rename]
             ) -> tuple[list[str], list[dict[str, str]], list[str]]:
    """What was written and renamed, for `--json`, and the lines saying so."""
    written = [str(p) for p in placed]
    renames = [{"from": r.original, "to": r.written} for r in renamed]
    lines = [f"Wrote {p}." for p in written]
    lines += [f"Renamed {r['from']} to {r['to']}." for r in renames]
    return written, renames, lines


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
