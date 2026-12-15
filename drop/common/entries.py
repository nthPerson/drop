"""An item's entries as the server describes them (C3), read into what the safe writer takes.

Shared by `drop get` and the delivery agent, so the two accept exactly the same entries; each maps
`BadEntries` to its own error. Pure, no I/O.
"""
import re
from typing import Any

from drop.common.safewrite import ManifestFile

SHA256 = re.compile(r"[0-9a-fA-F]{64}")


class BadEntries(ValueError):
    """The item's entries are not a list of entries the writer can use."""


def is_count(value: object) -> bool:
    """A non-negative integer, `bool` excluded."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def item_entries(item: dict[str, Any]) -> tuple[list[ManifestFile], list[str]]:
    """The item's files and empty folders. Each entry has a string `path`; a `file` entry also a
    64-hex `sha256` and a non-negative integer `size` and `idx` (the file's `key`); a `dir` entry
    is an empty folder. `mtime` is passed on as it came (the caller checks it, or leaves it to the
    writer), and `mode_exec` counts only when it is `true`. `BadEntries` for anything else."""
    entries = item.get("entries")
    if not isinstance(entries, list):
        raise BadEntries
    files: list[ManifestFile] = []
    dirs: list[str] = []
    for e in entries:
        if not isinstance(e, dict) or not isinstance(e.get("path"), str):
            raise BadEntries
        if e.get("type") == "dir":
            dirs.append(e["path"])
        elif (e.get("type") == "file" and isinstance(e.get("sha256"), str)
              and SHA256.fullmatch(e["sha256"]) and is_count(e.get("size"))
              and is_count(e.get("idx"))):
            files.append(ManifestFile(e["path"], e["sha256"], e["size"], e.get("mtime"),
                                      key=e["idx"], mode_exec=e.get("mode_exec") is True))
        else:
            raise BadEntries
    return files, dirs
