"""Where Drop never writes: one deny list for `drop get` and the delivery agent. Pure, no I/O.

Protected paths (`builtin_paths`, plus whatever a caller adds) are never written into, whatever
the target; off Windows, neither are Windows' start-up and profile-script folders wherever they
appear (a Windows drive mounted in WSL). Nothing goes into a folder of home whose name starts with
a dot, unless the owner chose a root inside it. Names a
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
import re
import sys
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
# What the Windows branch of `builtin_paths` protects below a profile, ProgramData or OneDrive,
# as runs of folder names. Off Windows a path holding one of them, anywhere, is `protected`: a
# Windows drive mounted in WSL reaches the very folders Windows runs and loads from.
WINDOWS_RUNS = tuple(dict.fromkeys(
    [*_WINDOWS_PROFILES, *(rel for _, rels in _WINDOWS_VARIABLES for rel in rels)]))
_WINDOWS_RUN_KEYS = [[name_keys(name) for name in run.split("/")] for run in WINDOWS_RUNS]
# The shape of a Windows 8.3 short name (`MICROS~1`, `STARTM~1`, the hashed `STA1B2~1`). A Windows
# drive mounted in WSL resolves them and `os.path.realpath` leaves them as they are, so off
# Windows a name the sender chose with this shape is `protected`. Compared ignoring case.
SHORT_NAME = re.compile(r"[^~]{1,6}~[0-9]+(\.[^.]{0,3})?", re.IGNORECASE)
# WSL mounts each Windows drive at `<WSL_MOUNT_ROOT>/<letter>`; a folder `<letter>/Users/<name>`
# there is a Windows profile, which off Windows is a home folder too (tests point this elsewhere).
WSL_MOUNT_ROOT: PurePath = PurePath("/mnt")
_USERS_KEYS = name_keys("users")


def builtin_paths(*, platform: str, home: PurePath, environ: Mapping[str, str],
                  config_dir: PurePath) -> tuple[PurePath, ...]:
    """The absolute folders and files Drop never writes into on `platform`.

    A relative `home`, `config_dir` or variable is taken from the current directory, as the
    program that reads it would; an absent or empty variable adds nothing.
    """
    home_abs = _absolute(home)
    entries: list[PurePath | None] = [_absolute(config_dir)]
    if home_abs is not None:
        entries += [_below(home_abs, rel) for rel in _home_entries(platform)]
    if platform == "win32":
        upper = {key.upper(): value for key, value in environ.items()}  # Windows ignores case
        for variable, rels in _WINDOWS_VARIABLES:
            base = _variable(upper, variable, PureWindowsPath)
            if base is not None:
                entries += [_below(base, rel) for rel in rels]
        return _unique(entries)
    flavour = type(home)
    for variable, rels in POSIX_VARIABLES:
        base = _variable(environ, variable, flavour)
        if base is not None:
            entries += [_below(base, rel) for rel in rels]
    return _unique(entries)


def _home_entries(platform: str) -> tuple[str, ...]:
    """The entries of `builtin_paths` that lie below the home folder, relative to it."""
    entries = [*_EVERY_PLATFORM, *(".config/" + rel for rel in _CONFIG)]
    if platform == "win32":
        entries += _WINDOWS_PROFILES
    else:
        entries += [*(".local/share/" + rel for rel in _DATA), *_POSIX_HOME]
    return tuple(entries)


# Below a Windows profile reached off Windows: what either platform protects below a home.
PROFILE_ENTRIES = tuple(dict.fromkeys([*_home_entries("linux"), *_home_entries("win32")]))
_PROFILE_ENTRY_KEYS = [[name_keys(name) for name in rel.split("/")] for rel in PROFILE_ENTRIES]
_LONGEST_ENTRY = max(len(entry) for entry in _PROFILE_ENTRY_KEYS)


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
          existing: Collection[str] = (), root: PurePath | None = None,
          platform: str = sys.platform) -> None:
    """Refuse with `WriteRefused("denied", <reason>)` a write of `rels` (planned relative paths)
    into `target`; `real_target` is the same folder with links and short names resolved. `root`
    is the folder the owner chose (the agent's root, `drop get --out`), of which `target` is
    `root` or a folder below it; without it, `target` is taken as the root.

    - `protected`: either target, or either target joined with a rel, at or inside a denied path;
      off Windows (`platform`), also any such path holding one of `WINDOWS_RUNS`, any name the
      sender chose (below the root: the sub-path's and the item's) shaped like an 8.3 short
      name (`SHORT_NAME`), and any such path at or inside one of `PROFILE_ENTRIES` below a
      Windows profile on a WSL mount (`<WSL_MOUNT_ROOT>/<letter>/Users/<name>`);
    - `tool_folder`: a component of either target in `TOOL_NAMES`, except the
      `.claude/worktrees/<name>` runs within `worktree` (a prefix of the target);
    - `home_dotfile`: either target joined with a rel lies below one of `homes` (or, off Windows,
      below a Windows profile on a WSL mount), the first name below that home starts with `.`,
      and that name is not the root's own (the root is home itself, or above it);
    - `tool_name`, unless `allow_tool_files`: a rel's first segment in `TOOL_NAMES`;
    - `git_layout`, unless `allow_tool_files`: the first segments, with the names `existing` in
      the target, would hold `HEAD` with `objects` and `refs`, or `HEAD` with `commondir`, and
      the item brings one of the names of a layout it completes.

    Names and paths compare by both `name_keys`; `allow_tool_files` lifts only the last two.
    """
    targets = [target] if real_target is None else [target, real_target]
    forms = [_Form(t, target if root is None else root) for t in targets]
    off_windows = platform != "win32"
    mount = _keys_of(_parts(WSL_MOUNT_ROOT)) if off_windows else None
    denied = [_path_keys(str(p)) for p in denied_paths]
    if any(_inside(_path_keys(str(t)), denied) for t in targets):
        _refuse("protected")
    if off_windows and (any(_holds_windows_run(f.keys, 0) for f in forms)
                        or _short_name(forms[0].parts[forms[0].root_len:])
                        or any(f.in_profile_entry([], mount) for f in forms)):
        _refuse("protected")
    if any(_in_tool_folder(t, worktree) for t in targets):
        _refuse("tool_folder")
    home_keys = [_keys_of(_parts(h)) for h in homes]
    tops: dict[str, None] = {}
    for rel in rels:
        segments = rel.split("/")
        tops[segments[0]] = None
        if any(_inside(_path_keys(os.path.join(t, *segments)), denied) for t in targets):
            _refuse("protected")
        if off_windows and (any(f.holds_windows_run(segments) for f in forms)
                            or _short_name(segments)
                            or any(f.in_profile_entry(segments, mount) for f in forms)):
            _refuse("protected")
        if any(f.dot_name_below_home(segments, home_keys + f.profiles(segments, mount))
               for f in forms):
            _refuse("home_dotfile")
        if not allow_tool_files and is_tool_name(segments[0]):
            _refuse("tool_name")
    if not allow_tool_files and completes_git_layout(list(tops), existing):
        _refuse("git_layout")


class _Form:
    """One spelling of the target (as given, or as it really is), split into names."""

    def __init__(self, target: PurePath, root: PurePath):
        self.parts = _parts(target)
        self.keys = _keys_of(self.parts)
        root_keys = _keys_of(_parts(root))
        # How many leading names are the root's own: none if the target is not below the root.
        self.root_len = len(root_keys) if _starts_with(self.keys, root_keys) else 0

    def holds_windows_run(self, segments: list[str]) -> bool:
        """Whether the target joined with `segments` holds a run that ends in `segments`."""
        return _holds_windows_run(self.keys + _keys_of(segments), len(self.keys))

    def _keys_to(self, segments: list[str], count: int) -> list[tuple[str, str]]:
        """The keys of the first `count` names of the target joined with `segments` (fewer when
        the path is shorter)."""
        return (self.keys + _keys_of(segments[: max(0, count - len(self.keys))]))[:count]

    def profiles(self, segments: list[str], mount: list[tuple[str, str]] | None
                 ) -> list[list[tuple[str, str]]]:
        """The Windows profile on a WSL mount that the target joined with `segments` lies at or
        below, as a one-item list of its keys; else an empty list (always on Windows)."""
        if mount is None:
            return []
        size = len(mount) + 3  # <mount>/<letter>/Users/<name>
        names = (self.parts + segments)[:size]
        keys = self._keys_to(segments, size)
        if len(names) < size or not _starts_with(keys, mount):
            return []
        letter, users = names[len(mount)], keys[len(mount) + 1]
        if not (len(letter) == 1 and letter.isascii() and letter.isalpha()
                and _matches(users, _USERS_KEYS)):
            return []
        return [keys]

    def in_profile_entry(self, segments: list[str], mount: list[tuple[str, str]] | None) -> bool:
        """Whether the target joined with `segments` is at or inside one of `PROFILE_ENTRIES`
        below a Windows profile on a WSL mount."""
        for profile in self.profiles(segments, mount):
            below = self._keys_to(segments, len(profile) + _LONGEST_ENTRY)[len(profile):]
            if any(_starts_with(below, entry) for entry in _PROFILE_ENTRY_KEYS):
                return True
        return False

    def dot_name_below_home(self, segments: list[str], homes: list[list[tuple[str, str]]]
                            ) -> bool:
        for home in homes:
            first = len(home)  # the index of the first name below home
            if first < self.root_len:
                continue  # that name is the root's own: the owner chose it
            names = self.parts + segments[: max(0, first + 1 - len(self.parts))]
            if len(names) <= first:
                continue  # home itself, or above it
            if _starts_with(self.keys + _keys_of(names[len(self.keys):]), home) \
                    and names[first].startswith("."):
                return True
        return False


def _parts(path: PurePath) -> list[str]:
    return list(PurePath(os.path.normcase(os.path.abspath(str(path)))).parts)


def _keys_of(names: Sequence[str]) -> list[tuple[str, str]]:
    return [name_keys(name) for name in names]


def _matches(a: tuple[str, str], b: tuple[str, str]) -> bool:
    return a[0] == b[0] or a[1] == b[1]


def _starts_with(keys: list[tuple[str, str]], prefix: list[tuple[str, str]]) -> bool:
    return len(prefix) <= len(keys) and all(_matches(a, b) for a, b in zip(keys, prefix,
                                                                         strict=False))


def _short_name(names: Sequence[str]) -> bool:
    return any(SHORT_NAME.fullmatch(name) for name in names)


def _holds_windows_run(keys: list[tuple[str, str]], end_from: int) -> bool:
    """Whether `keys` holds one of `WINDOWS_RUNS` as consecutive names, ending at or after
    index `end_from` (so a target already checked is not scanned again for each rel)."""
    for run in _WINDOWS_RUN_KEYS:
        for start in range(max(0, end_from - len(run) + 1), len(keys) - len(run) + 1):
            if all(_matches(keys[start + i], run[i]) for i in range(len(run))):
                return True
    return False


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
