"""Where Drop never writes: one deny list for `drop get` and the delivery agent. Pure, no I/O.

Protected paths (`builtin_paths`, plus whatever a caller adds) are never written into, whatever
the target; off Windows, neither are Windows' start-up and profile-script folders wherever they
appear (a Windows drive mounted in WSL). Nothing goes into a folder of home whose name starts with
a dot (or, in a Windows profile, `AppData`: Windows' own dot folder), unless the owner chose a
root inside it. Names a
tool loads or runs on its own when it opens a folder (`TOOL_NAMES`) are refused in two places
only: as an item's own top-level name landing directly in the destination, and anywhere in the
destination folder itself (except the `.claude/worktrees/<name>` run of a Claude Code worktree,
which the caller vouches for). The same names deeper inside a folder item are written: that is a
project being moved, inert until someone opens it (the agent refuses a `.git` or a `.hg` at any
depth on top of this list: `drop.agent.policy.git_vet`). Top-level names that would give the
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
from drop.common.paths import WINDOWS_APPDATA, WINDOWS_CONFIG_FOLDER

# Claude Code's instructions, settings, hooks and MCP servers; VS Code's tasks and settings;
# direnv; git's hooks, core.fsmonitor and core.hooksPath; Mercurial's hooks and extensions
# (`.hg/hgrc`, run on any `hg` command). Compared as `name_keys` compares.
TOOL_NAMES = frozenset({".claude", "claude.md", "claude.local.md", ".mcp.json", ".vscode", ".envrc",
                        ".git", ".hg"})
_TOOL_KEYS = [name_keys(name) for name in TOOL_NAMES]
# Name sets git takes for a repository when it finds one in a folder: a bare repository, and
# one whose `commondir` file points at another folder holding `objects` and `refs`.
_GIT_LAYOUTS = [[name_keys(name) for name in layout]
                for layout in (("HEAD", "objects", "refs"), ("HEAD", "commondir"))]
_CLAUDE_KEYS, _WORKTREES_KEYS = name_keys(".claude"), name_keys("worktrees")
_GIT_KEYS = name_keys(".git")
# Mercurial's repository folder. A TOOL_NAMES name like `.git`; the agent also refuses it at any
# depth of an item (`drop.agent.policy.git_vet`), as it does `.git`.
_HG_KEYS = name_keys(".hg")

# The `detail` of a `denied` refusal.
REASONS = frozenset({"protected", "tool_folder", "tool_name", "home_dotfile", "git_layout"})

_SHELL_START_UP = (".bashrc", ".bash_profile", ".bash_login", ".bash_logout", ".bash_aliases",
                   ".profile")
_ZSH_START_UP = (".zshrc", ".zshenv", ".zprofile", ".zlogin", ".zlogout")
# `.gitconfig` and Mercurial's `mercurial.ini` (Windows) run hooks; `~/.hgrc` is a dot name the
# home rule (`home_dotfile`) already refuses.
_EVERY_PLATFORM = (".ssh", ".claude", ".gnupg", ".gitconfig", "mercurial.ini", *_SHELL_START_UP,
                   *_ZSH_START_UP)
# Below `~/.config` (or XDG_CONFIG_HOME) and `~/.local/share` (or XDG_DATA_HOME).
_CONFIG = ("drop", "git", "hg", "fish", "autostart", "systemd", "environment.d", "powershell")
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
# Windows any name of the path with this shape is `protected`: the sender's (sub-path, item) and
# the root's own, since no rule can see past one. Compared ignoring case.
SHORT_NAME = re.compile(r"[^~]{1,6}~[0-9]+(\.[^.]{0,3})?", re.IGNORECASE)
# A Windows drive mounted off Windows (WSL's `/mnt/c`, or any other automount root) shows each
# profile as the names `<letter>/Users/<name>`; wherever they appear in a path, off Windows that
# folder is a home folder too. (A Linux folder of that shape gets the home rules as well.)
_USERS_KEYS = name_keys("users")
# What a dot folder is to a Linux home, `AppData` is to a Windows profile: the first name below
# one, natively on Windows and below a mounted profile elsewhere, counts as a dot name.
_APPDATA_KEYS = name_keys(WINDOWS_APPDATA[0])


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


# Below a Windows profile reached off Windows: what either platform protects below a home, and
# the Windows side's own Drop configuration (`%APPDATA%\\Drop` at its default place).
PROFILE_ENTRIES = tuple(dict.fromkeys([*_home_entries("linux"), *_home_entries("win32"),
                                       "/".join((*WINDOWS_APPDATA, WINDOWS_CONFIG_FOLDER))]))
_PROFILE_ENTRY_KEYS = [[name_keys(name) for name in rel.split("/")] for rel in PROFILE_ENTRIES]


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


def is_git_name(segment: str) -> bool:
    """Whether `segment` names `.git`, as `is_tool_name` compares names."""
    return _same(segment, _GIT_KEYS)


def is_hg_name(segment: str) -> bool:
    """Whether `segment` names `.hg`, as `is_tool_name` compares names."""
    return _same(segment, _HG_KEYS)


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
          root: PurePath, allow_tool_files: bool = False, real_target: PurePath | None = None,
          worktree: PurePath | None = None, homes: Sequence[PurePath] = (),
          existing: Collection[str] = (), platform: str = sys.platform) -> None:
    """Refuse with `WriteRefused("denied", <reason>)` a write of `rels` (planned relative paths)
    into `target`; `real_target` is the same folder with links and short names resolved. `root`
    is the folder the owner chose (the agent's root, `drop get --out`), of which `target` is
    `root` or a folder below it (required: a caller writing straight into a root passes it as
    both).

    - `protected`: either target, or either target joined with a rel, at or inside a denied path;
      off Windows (`platform`), also any such path holding one of `WINDOWS_RUNS`, any name in
      it shaped like an 8.3 short name (`SHORT_NAME`: the sub-path's and the item's, and the
      root's own too, since a run hidden behind a short name cannot be seen), and any such path
      at or inside one of `PROFILE_ENTRIES` below a mounted Windows profile (the names
      `<letter>/Users/<name>`, anywhere in the path);
    - `tool_folder`: a component of either target in `TOOL_NAMES`, except the
      `.claude/worktrees/<name>` runs within `worktree` (a prefix of the target);
    - `home_dotfile`: either target joined with a rel lies below one of `homes` (or, off Windows,
      below a mounted Windows profile), the first name below that home starts with `.` (or is
      `AppData`, below a home on Windows and below a mounted profile elsewhere), and that name
      is not the root's own (the root is home itself, or above it);
    - `tool_name`, unless `allow_tool_files`: a rel's first segment in `TOOL_NAMES`;
    - `git_layout`, unless `allow_tool_files`: the first segments, with the names `existing` in
      the target, would hold `HEAD` with `objects` and `refs`, or `HEAD` with `commondir`, and
      the item brings one of the names of a layout it completes.

    Names and paths compare by both `name_keys`; `allow_tool_files` lifts only the last two.
    """
    targets = [target] if real_target is None else [target, real_target]
    forms = [_Form(t, root) for t in targets]
    off_windows = platform != "win32"
    denied = [_path_keys(str(p)) for p in denied_paths]
    if any(_inside(_path_keys(str(t)), denied) for t in targets):
        _refuse("protected")
    if off_windows and any(_holds_windows_run(f.keys, 0) or _short_name(f.parts)
                           or f.in_profile_entry([]) for f in forms):
        _refuse("protected")
    if any(_in_tool_folder(t, worktree) for t in targets):
        _refuse("tool_folder")
    # (home, whether it is a Windows profile): natively on Windows every home is one.
    home_keys = [(_keys_of(_parts(h)), not off_windows) for h in homes]
    tops: dict[str, None] = {}
    for rel in rels:
        segments = rel.split("/")
        tops[segments[0]] = None
        if any(_inside(_path_keys(os.path.join(t, *segments)), denied) for t in targets):
            _refuse("protected")
        if off_windows and (_short_name(segments)
                            or any(f.holds_windows_run(segments) or f.in_profile_entry(segments)
                                   for f in forms)):
            _refuse("protected")
        if any(f.dot_name_below_home(
                segments, home_keys + ([(p, True) for p in f.profiles(segments)]
                                       if off_windows else []))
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

    def profiles(self, segments: list[str]) -> list[list[tuple[str, str]]]:
        """The keys of each mounted Windows profile (`<letter>/Users/<name>`, anywhere) that the
        target joined with `segments` lies at or below; empty when there is none."""
        names = self.parts + segments
        keys = self.keys + _keys_of(segments)
        return [keys[: i + 3] for i in range(len(names) - 2)
                if len(names[i]) == 1 and names[i].isascii() and names[i].isalpha()
                and _matches(keys[i + 1], _USERS_KEYS)]

    def in_profile_entry(self, segments: list[str]) -> bool:
        """Whether the target joined with `segments` is at or inside one of `PROFILE_ENTRIES`
        below a mounted Windows profile."""
        keys = self.keys + _keys_of(segments)
        return any(_starts_with(keys[len(profile):], entry)
                   for profile in self.profiles(segments) for entry in _PROFILE_ENTRY_KEYS)

    def dot_name_below_home(self, segments: list[str],
                            homes: list[tuple[list[tuple[str, str]], bool]]) -> bool:
        """Whether the first name below one of `homes` (each with whether it is a Windows
        profile, where `AppData` counts as a dot name) is a dot name that is not the root's."""
        for home, profile in homes:
            first = len(home)  # the index of the first name below home
            if first < self.root_len:
                continue  # that name is the root's own: the owner chose it
            names = self.parts + segments[: max(0, first + 1 - len(self.parts))]
            if len(names) <= first:
                continue  # home itself, or above it
            if _starts_with(self.keys + _keys_of(names[len(self.keys):]), home) and (
                    names[first].startswith(".")
                    or (profile and _matches(name_keys(names[first]), _APPDATA_KEYS))):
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


def holds_git_layout(rels: list[str]) -> bool:
    """Whether a folder inside the item (not its top level: the target's own is `deny.check`'s,
    with the names already there) holds `HEAD` with `objects` and `refs`, or with `commondir`."""
    children: dict[tuple[str, ...], dict[str, None]] = {}
    for rel in rels:
        segments = rel.split("/")
        for depth in range(1, len(segments)):  # every folder inside the item, and its children
            children.setdefault(tuple(segments[:depth]), {})[segments[depth]] = None
    return any(completes_git_layout(list(names)) for names in children.values())


def check_chain(segments: Sequence[str], listings: Sequence[Collection[str]]) -> None:
    """Refuse with `WriteRefused("denied", "git_layout")` a `sub` chain that would make or enter
    a git repository's own folder, as `completes_git_layout` defines one. `listings[i]` holds
    the names already in the folder that holds `segments[i]` (the base first; empty for a folder
    not made yet), and `listings[len(segments)]` the names in the target.

    - creating or entering `segments[i]` would complete a layout with `listings[i]` (`HEAD`
      there, then `sub` makes `objects` and `refs` one delivery at a time; or the reverse);
    - a folder of the chain below the base, the target included, already holds a layout:
      whatever goes into a repository's own folder (a hook, a `config`) is git's to run.

    Pure; the caller lists the folders. `drop get` has no `sub`, so only the target's own
    names (`check`'s `existing`) apply there."""
    for segment, names in zip(segments, listings, strict=False):
        if completes_git_layout([segment], names):
            _refuse("git_layout")
    if any(completes_git_layout(names) for names in listings[1:]):
        _refuse("git_layout")


def _path_keys(path: str) -> tuple[str, str]:
    # Both keys on every OS: refusing more than the filesystem would is safe.
    return name_keys(os.path.normcase(os.path.abspath(path)))


def _inside(keys: tuple[str, str], denied: list[tuple[str, str]]) -> bool:
    return any(_under(key, d_key) for d in denied for key, d_key in zip(keys, d, strict=True))


def _under(key: str, denied: str) -> bool:
    return key == denied or key.startswith(denied.rstrip(os.sep) + os.sep)
