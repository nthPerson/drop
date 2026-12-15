"""Where Drop never writes: one deny list for `drop get` and the delivery agent. Pure, no I/O.

Two rules. Protected paths (`builtin_paths`, plus whatever a caller adds) are never written
into, whatever the target. And names a tool loads or runs on its own when it opens a folder
(`TOOL_NAMES`) are refused in two places only: as an item's own top-level name landing directly
in the destination, and anywhere in the destination folder itself. The same names deeper inside
a folder item are written: that is a project being moved, inert until someone opens it.
"""
import os
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePath, PureWindowsPath

# safewrite imports this module too: refer to `safewrite.WriteRefused` only when raising.
from drop.common import safewrite

# Claude Code's instructions, settings, hooks and MCP servers; VS Code's tasks and settings;
# direnv; git's hooks, core.fsmonitor and core.hooksPath. Compared casefolded.
TOOL_NAMES = frozenset({".claude", "claude.md", "claude.local.md", ".mcp.json", ".vscode", ".envrc",
                        ".git"})
# NTFS compares names through its upcase table, which makes `ı` and `i` one letter.
_TOOL_NAMES_UPPER = frozenset(name.upper() for name in TOOL_NAMES)

_EVERY_PLATFORM = (".ssh", ".claude", ".config/drop", ".gnupg", ".gitconfig", ".config/git")
_POSIX_HOME = (
    ".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".profile", ".zshrc", ".zshenv",
    ".zprofile", ".zlogin", ".config/fish", ".config/autostart", ".config/systemd",
    ".local/share/systemd", ".config/environment.d", ".pam_environment", ".xprofile",
    ".xsessionrc", ".local/share/applications", ".local/bin", "bin", ".config/powershell",
)
_WINDOWS_PROFILES = ("Documents/WindowsPowerShell", "Documents/PowerShell")
# (environment variable, folders below it)
_WINDOWS_VARIABLES = (
    ("APPDATA", ("Microsoft/Windows/Start Menu", "Microsoft/Windows/SendTo")),
    ("PROGRAMDATA", ("Microsoft/Windows/Start Menu",)),
    ("ONEDRIVE", _WINDOWS_PROFILES),
)


def builtin_paths(*, platform: str, home: PurePath, environ: Mapping[str, str],
                  config_dir: PurePath) -> tuple[PurePath, ...]:
    """The absolute folders and files Drop never writes into on `platform`.

    An environment variable that is absent or empty, or holds a relative path, adds nothing.
    """
    entries: list[PurePath] = [config_dir, *(_below(home, rel) for rel in _EVERY_PLATFORM)]
    if platform == "win32":
        entries += [_below(home, rel) for rel in _WINDOWS_PROFILES]
        upper = {key.upper(): value for key, value in environ.items()}  # Windows ignores case
        for variable, rels in _WINDOWS_VARIABLES:
            if upper.get(variable):
                base = PureWindowsPath(upper[variable])
                entries += [_below(base, rel) for rel in rels]
    else:
        entries += [_below(home, rel) for rel in _POSIX_HOME]
    return tuple(dict.fromkeys(p for p in entries if p.is_absolute()))


def _below(base: PurePath, rel: str) -> PurePath:
    return base.joinpath(*rel.split("/"))


def is_tool_name(segment: str) -> bool:
    """Whether `segment` names something in `TOOL_NAMES`, as any OS Drop runs on compares names."""
    nfc = unicodedata.normalize("NFC", segment)
    upper = "".join(u if len(u := c.upper()) == 1 else c for c in nfc)
    return nfc.casefold() in TOOL_NAMES or upper in _TOOL_NAMES_UPPER


def check(target: Path, rels: list[str], denied_paths: Sequence[PurePath], *,
          allow_tool_files: bool = False) -> None:
    """Refuse with `WriteRefused("denied", <rel>)` a write of `rels` into `target`.

    Refused: `target`, or `target / rel`, at or inside a denied path; a `target` with a component
    in `TOOL_NAMES`; and, unless `allow_tool_files`, a rel whose first segment is in it.
    `allow_tool_files` lifts only that last rule.
    """
    denied = [_key(str(p)) for p in denied_paths]
    first = rels[0] if rels else ""
    if any(is_tool_name(part) for part in target.parts) or _inside(_key(str(target)), denied):
        raise safewrite.WriteRefused("denied", first)
    for rel in rels:
        segments = rel.split("/")
        if not allow_tool_files and is_tool_name(segments[0]):
            raise safewrite.WriteRefused("denied", rel)
        if _inside(_key(os.path.join(target, *segments)), denied):
            raise safewrite.WriteRefused("denied", rel)


def _key(path: str) -> str:
    # Casefolded on every OS: refusing more than the filesystem would is safe.
    return os.path.normcase(os.path.abspath(path)).casefold()


def _inside(key: str, denied: list[str]) -> bool:
    return any(key == d or key.startswith(d.rstrip(os.sep) + os.sep) for d in denied)
