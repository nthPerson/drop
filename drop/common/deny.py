"""Where Drop never writes: one deny list for `drop get` and the delivery agent. Pure, no I/O.

Protected paths (`builtin_paths`, plus whatever a caller adds) are never written into, whatever
the target, and nothing whose name starts with a dot goes straight into the home folder. Names a
tool loads or runs on its own when it opens a folder (`TOOL_NAMES`) are refused in two places
only: as an item's own top-level name landing directly in the destination, and anywhere in the
destination folder itself (except the `.claude/worktrees/<name>` run of a Claude Code worktree,
which the caller vouches for). The same names deeper inside a folder item are written: that is a
project being moved, inert until someone opens it. Top-level names that would give the
destination a git repository (`HEAD` with `objects` and `refs`, or `HEAD` with `commondir`) are
refused as well.

Every refusal is `WriteRefused("denied", <reason>)`, the reason one of `REASONS`.
"""
import os
from collections.abc import Collection, Mapping, Sequence
from pathlib import PurePath, PureWindowsPath

# safewrite imports this module too: refer to `safewrite.WriteRefused` only when raising.
from drop.common import safewrite
from drop.common.names import name_keys

# Claude Code's instructions, settings, hooks and MCP servers; VS Code's tasks and settings;
# direnv; git's hooks, core.fsmonitor and core.hooksPath. Compared as `name_keys` compares.
TOOL_NAMES = frozenset({".claude", "claude.md", "claude.local.md", ".mcp.json", ".vscode", ".envrc",
                        ".git"})
_TOOL_KEYS = [name_keys(name) for name in TOOL_NAMES]
# Name sets git takes for a repository when it finds one in a folder: a bare repository, and
# one whose `commondir` file points at another folder holding `objects` and `refs`.
_GIT_LAYOUTS = [[name_keys(name) for name in layout]
                for layout in (("HEAD", "objects", "refs"), ("HEAD", "commondir"))]
_CLAUDE_KEYS, _WORKTREES_KEYS = name_keys(".claude"), name_keys("worktrees")

# The `detail` of a `denied` refusal.
REASONS = frozenset({"protected", "tool_folder", "tool_name", "home_dotfile", "git_layout"})

_SHELL_START_UP = (".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".bash_aliases",
                   ".profile")
_ZSH_START_UP = (".zshrc", ".zshenv", ".zprofile", ".zlogin", ".zlogout")
_EVERY_PLATFORM = (".ssh", ".claude", ".gnupg", ".gitconfig", *_SHELL_START_UP, *_ZSH_START_UP)
# Below `~/.config` (or XDG_CONFIG_HOME) and `~/.local/share` (or XDG_DATA_HOME).
_CONFIG = ("drop", "git", "fish", "autostart", "systemd", "environment.d", "powershell")
_DATA = ("systemd", "applications")
_POSIX_HOME = (".pam_environment", ".xprofile", ".xsessionrc", ".local/bin", "bin")
_WINDOWS_PROFILES = ("Documents/WindowsPowerShell", "Documents/PowerShell")
# (environment variable, folders below it) off Windows. These are all the variables the list
# reads there: the agent's systemd unit carries each of them (`drop.agent.service`), so the
# agent protects what `drop agent roots` in a terminal protects.
POSIX_VARIABLES = (("XDG_CONFIG_HOME", _CONFIG), ("XDG_DATA_HOME", _DATA),
                   ("ZDOTDIR", _ZSH_START_UP))
# (environment variable, folders below it)
_WINDOWS_VARIABLES = (
    ("APPDATA", ("Microsoft/Windows/Start Menu", "Microsoft/Windows/SendTo")),
    ("PROGRAMDATA", ("Microsoft/Windows/Start Menu",)),
    ("ONEDRIVE", _WINDOWS_PROFILES),
)


def builtin_paths(*, platform: str, home: PurePath, environ: Mapping[str, str],
                  config_dir: PurePath) -> tuple[PurePath, ...]:
    """The absolute folders and files Drop never writes into on `platform`.

    A relative `home`, `config_dir` or variable is taken from the current directory, as the
    program that reads it would; an absent or empty variable adds nothing.
    """
    home_abs = _absolute(home)
    entries: list[PurePath | None] = [_absolute(config_dir)]
    if home_abs is not None:
        entries += [_below(home_abs, rel) for rel in _EVERY_PLATFORM]
        entries += [_below(home_abs, ".config/" + rel) for rel in _CONFIG]
    if platform == "win32":
        if home_abs is not None:
            entries += [_below(home_abs, rel) for rel in _WINDOWS_PROFILES]
        upper = {key.upper(): value for key, value in environ.items()}  # Windows ignores case
        for variable, rels in _WINDOWS_VARIABLES:
            base = _variable(upper, variable, PureWindowsPath)
            if base is not None:
                entries += [_below(base, rel) for rel in rels]
        return _unique(entries)
    flavour = type(home)
    if home_abs is not None:
        entries += [_below(home_abs, ".local/share/" + rel) for rel in _DATA]
        entries += [_below(home_abs, rel) for rel in _POSIX_HOME]
    for variable, rels in POSIX_VARIABLES:
        base = _variable(environ, variable, flavour)
        if base is not None:
            entries += [_below(base, rel) for rel in rels]
    return _unique(entries)


def _absolute(path: PurePath) -> PurePath | None:
    """`path` made absolute against the current directory; None for a relative path of another
    OS's flavour (which this process cannot place)."""
    if path.is_absolute():
        return path
    if isinstance(path, type(PurePath())):
        return type(path)(os.path.abspath(path))
    return None


def _variable(environ: Mapping[str, str], name: str, flavour: type[PurePath]) -> PurePath | None:
    value = environ.get(name)
    return _absolute(flavour(value)) if value else None


def _below(base: PurePath, rel: str) -> PurePath:
    return base.joinpath(*rel.split("/"))


def _unique(entries: list[PurePath | None]) -> tuple[PurePath, ...]:
    return tuple(dict.fromkeys(p for p in entries if p is not None and p.is_absolute()))


def _same(name: str, keys: tuple[str, str]) -> bool:
    mine = name_keys(name)
    return mine[0] == keys[0] or mine[1] == keys[1]


def is_tool_name(segment: str) -> bool:
    """Whether `segment` names something in `TOOL_NAMES`, as any OS Drop runs on compares names."""
    return any(_same(segment, keys) for keys in _TOOL_KEYS)


def worktree_root(base: PurePath) -> PurePath | None:
    """`base` up to the last `.claude/worktrees/<name>` run among its components, or None.

    Pure: the caller grants the exemption only when that folder holds a `.git` entry.
    """
    parts = base.parts
    starts = [i for i in range(len(parts) - 2) if _is_worktree_run(parts, i)]
    return type(base)(*parts[: starts[-1] + 3]) if starts else None


def _is_worktree_run(parts: Sequence[str], i: int) -> bool:
    return _same(parts[i], _CLAUDE_KEYS) and _same(parts[i + 1], _WORKTREES_KEYS)


def check(target: PurePath, rels: list[str], denied_paths: Sequence[PurePath], *,
          allow_tool_files: bool = False, real_target: PurePath | None = None,
          worktree: PurePath | None = None, homes: Sequence[PurePath] = (),
          existing: Collection[str] = ()) -> None:
    """Refuse with `WriteRefused("denied", <reason>)` a write of `rels` (planned relative paths)
    into `target`; `real_target` is the same folder with links and short names resolved.

    - `protected`: either target, or either target joined with a rel, at or inside a denied path;
    - `tool_folder`: a component of either target in `TOOL_NAMES`, except the
      `.claude/worktrees/<name>` runs within `worktree` (a prefix of the target);
    - `home_dotfile`: either target is one of `homes` and a rel's first segment starts with `.`;
    - `tool_name`, unless `allow_tool_files`: a rel's first segment in `TOOL_NAMES`;
    - `git_layout`, unless `allow_tool_files`: the first segments, with the names `existing` in
      the target, would hold `HEAD` with `objects` and `refs`, or `HEAD` with `commondir`, and
      the item brings one of the names of a layout it completes.

    Names and paths compare by both `name_keys`; `allow_tool_files` lifts only the last two.
    """
    targets = [target] if real_target is None else [target, real_target]
    denied = [_path_keys(str(p)) for p in denied_paths]
    if any(_inside(_path_keys(str(t)), denied) for t in targets):
        _refuse("protected")
    if any(_in_tool_folder(t, worktree) for t in targets):
        _refuse("tool_folder")
    home_keys = [_path_keys(str(h)) for h in homes]
    into_home = any(_path_keys(str(t)) in home_keys for t in targets)
    tops: dict[str, None] = {}
    for rel in rels:
        segments = rel.split("/")
        tops[segments[0]] = None
        if any(_inside(_path_keys(os.path.join(t, *segments)), denied) for t in targets):
            _refuse("protected")
        if into_home and segments[0].startswith("."):
            _refuse("home_dotfile")
        if not allow_tool_files and is_tool_name(segments[0]):
            _refuse("tool_name")
    if not allow_tool_files and completes_git_layout(list(tops), existing):
        _refuse("git_layout")


def _refuse(reason: str) -> None:
    raise safewrite.WriteRefused("denied", reason)


def _in_tool_folder(target: PurePath, worktree: PurePath | None) -> bool:
    parts = target.parts
    exempt: set[int] = set()
    if worktree is not None:
        size = len(worktree.parts)
        if size <= len(parts) and all(_same(a, name_keys(b))
                                      for a, b in zip(parts, worktree.parts, strict=False)):
            for i in range(size - 2):
                if _is_worktree_run(parts, i):
                    exempt.update((i, i + 1, i + 2))
    return any(is_tool_name(part) for i, part in enumerate(parts) if i not in exempt)


def completes_git_layout(names: Collection[str], existing: Collection[str] = ()) -> bool:
    """Whether one folder holding `names` (what is written into it) next to `existing` (what is
    there already) would hold `HEAD` with `objects` and `refs`, or `HEAD` with `commondir`, with
    at least one of those names among `names`. Names compare as `is_tool_name` compares them."""
    def has(names: Collection[str], keys: tuple[str, str]) -> bool:
        return any(_same(name, keys) for name in names)

    return any(any(has(names, keys) for keys in layout)
               and all(has(names, keys) or has(existing, keys) for keys in layout)
               for layout in _GIT_LAYOUTS)


def _path_keys(path: str) -> tuple[str, str]:
    # Both keys on every OS: refusing more than the filesystem would is safe.
    return name_keys(os.path.normcase(os.path.abspath(path)))


def _inside(keys: tuple[str, str], denied: list[tuple[str, str]]) -> bool:
    return any(_under(key, d_key) for d in denied for key, d_key in zip(keys, d, strict=True))


def _under(key: str, denied: str) -> bool:
    return key == denied or key.startswith(denied.rstrip(os.sep) + os.sep)
