"""The agent's policy (spec §6): the folders this machine accepts deliveries into, the paths it
never writes into, and the stricter rules for deliveries the Claude connector asked for.

The folders live in `<config_dir>/agent.toml`, which the owner edits with `drop agent
roots|deny|alias` (or by hand). The deny list is `drop.common.deny`'s, shared with `drop get`;
the file can add paths to it, never take one away.
"""
import os
import re
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePath

from drop.common import deny
from drop.common.destinations import MACHINE_NAME, is_root_alias
from drop.common.fsops import with_real_paths, write_atomically
from drop.common.paths import has_unsafe_chars
from drop.common.safewrite import Vet, WriteRefused

AGENT_FILE = "agent.toml"
INBOX = "inbox"
_HEADER = ("# Drop agent: the folders this machine accepts. Drop can read this file, never change "
           "it.\n"
           "# Edit with `drop agent roots|deny|alias`, then restart the agent.\n")

# Why a folder cannot be a root, in words, by `deny.check`'s reason.
ROOT_REFUSALS = {
    "protected": "is, or is inside, a folder Drop never writes into (such as ~/.ssh, start-up "
                 "folders or Drop's own configuration)",
    "tool_folder": "is inside a folder that tools load on their own (such as .claude, .git or "
                   ".vscode)",
    # Off Windows only: no deny rule can see past a short name to the folder it stands for.
    "short_name": "names a folder by a Windows short name (such as PROGRA~1), behind which Drop "
                  "cannot see where it leads; give the folder's long name instead",
}

# Shortcuts, executables, scripts and libraries: a connector-requested delivery never brings one.
CONNECTOR_BLOCKED_SUFFIXES = frozenset({
    ".lnk", ".url", ".desktop", ".exe", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".psd1",
    ".ps1xml", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta", ".msi", ".msp", ".scr",
    ".pif", ".cpl", ".reg", ".jar", ".sh", ".bash", ".zsh", ".fish", ".py", ".pyw", ".rb", ".pl",
    ".appimage", ".run", ".command", ".scpt", ".dll", ".so",
    # Windows types that run code or point at something that does when opened.
    ".msc", ".application", ".appref-ms", ".ws", ".wsc", ".sct", ".chm", ".settingcontent-ms",
    ".library-ms", ".search-ms", ".searchconnector-ms", ".inf", ".xll", ".msix", ".appx",
    ".appinstaller", ".jnlp", ".diagcab", ".msixbundle", ".appxbundle", ".rdp", ".mst", ".iqy",
    ".scf", ".pyz", ".pyzw", ".pyc", ".mjs", ".cjs",
    # Disk images: what they hold loses its Mark of the Web once the image is mounted.
    ".iso", ".img", ".vhd", ".vhdx"})
# Windows (MZ), ELF, a script's `#!`, Mach-O (both byte orders, 32 and 64 bit) and fat binaries.
CONNECTOR_BLOCKED_HEADS = (b"MZ", b"\x7fELF", b"#!", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf",
                           b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe")
_VARIABLE = re.compile(r"\$\{(\w+)\}|\$(\w+)|%(\w+)%")


class PolicyError(Exception):
    """`agent_not_configured` (no `agent.toml`) or `bad_agent_config` (`detail` says why)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Root:
    alias: str
    configured: str  # as written in agent.toml
    path: Path  # absolute and resolved


@dataclass(frozen=True)
class Policy:
    roots: dict[str, Root]  # the usable roots, in the file's order
    deny: tuple[PurePath, ...]  # the shared built-in list, then the file's, each also resolved
    aliases: tuple[str, ...]
    problems: tuple[str, ...]  # one sentence per root left out, and for a missing inbox
    home: Path  # absolute: the home folder the deny list was built for


@dataclass(frozen=True)
class AgentConfig:
    """`agent.toml` as written: `~` and variables not expanded."""

    roots: dict[str, str]
    deny: list[str]
    aliases: list[str]


def default_config(platform: str, environ: Mapping[str, str]) -> AgentConfig:
    inbox = "~/Downloads/Drop" if platform == "win32" else "~/Drop"
    return AgentConfig(roots={INBOX: inbox, "downloads": "~/Downloads"}, deny=[], aliases=[])


def default_home(environ: Mapping[str, str], platform: str = sys.platform) -> Path:
    """USERPROFILE on Windows, HOME elsewhere, else `Path.home()`; absolute."""
    value = environ.get("USERPROFILE" if platform == "win32" else "HOME")
    return Path(os.path.abspath(value if value else Path.home()))


# --- reading and writing the file ------------------------------------------------------------


def read_config(config_dir: Path) -> AgentConfig:
    """The file's contents, checked for shape; `PolicyError` when it is missing or damaged."""
    try:
        raw = (config_dir / AGENT_FILE).read_bytes()
    except FileNotFoundError:
        raise PolicyError("agent_not_configured") from None
    except OSError as error:
        raise PolicyError("bad_agent_config", f"it cannot be read ({type(error).__name__})") \
            from None
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except UnicodeDecodeError:
        raise PolicyError("bad_agent_config", "it is not UTF-8") from None
    except tomllib.TOMLDecodeError as error:
        raise PolicyError("bad_agent_config", str(error)) from None
    _only(data, {"roots", "deny", "machine"}, "")
    roots = _table(data, "roots")
    for alias, value in roots.items():
        if not is_root_alias(alias):
            raise PolicyError("bad_agent_config", f"{alias!r} is not a root alias")
        _path_value(value, f"roots.{alias}")
    deny_table, machine = _table(data, "deny"), _table(data, "machine")
    _only(deny_table, {"paths"}, "deny.")
    _only(machine, {"aliases"}, "machine.")
    paths = _list(deny_table, "paths", "deny.paths")
    for value in paths:
        _path_value(value, "deny.paths")
    aliases = _list(machine, "aliases", "machine.aliases")
    if not all(isinstance(a, str) and MACHINE_NAME.fullmatch(a) for a in aliases):
        raise PolicyError("bad_agent_config", "machine.aliases holds something not a machine name")
    return AgentConfig(roots=dict(roots), deny=list(paths), aliases=list(aliases))


def _only(table: dict, keys: set[str], prefix: str) -> None:
    for key in table:
        if key not in keys:
            raise PolicyError("bad_agent_config", f"it has an unknown key {prefix}{key}")


def _table(data: dict, key: str) -> dict:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise PolicyError("bad_agent_config", f"{key} is not a table")
    return value


def _list(table: dict, key: str, name: str) -> list:
    value = table.get(key, [])
    if not isinstance(value, list):
        raise PolicyError("bad_agent_config", f"{name} is not a list")
    return value


def _path_value(value: object, name: str) -> None:
    if not isinstance(value, str) or not value or has_unsafe_chars(value):
        raise PolicyError("bad_agent_config", f"{name} is not a usable path")


def save_config(config_dir: Path, roots: dict[str, str], deny: list[str],
                aliases: list[str]) -> None:
    """Writes `agent.toml` in its one shape, atomically (mode 0600 on POSIX, from `mkstemp`)."""
    for alias in roots:
        if not is_root_alias(alias):
            raise ValueError("not a root alias")
    text = "\n".join([
        _HEADER,
        "[roots]",
        *(f"{alias} = {_toml_string(path)}" for alias, path in roots.items()),
        "",
        "[deny]",
        f"paths = {_toml_array(deny)}",
        "",
        "[machine]",
        f"aliases = {_toml_array(aliases)}",
    ]) + "\n"
    config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_atomically(config_dir / AGENT_FILE, text, newline="\n")


def _toml_string(value: str) -> str:
    """A TOML basic string: `\\` and `"` escaped, and any control character as `\\uXXXX`."""
    def char(c: str) -> str:
        if c in '\\"':
            return "\\" + c
        return f"\\u{ord(c):04x}" if c < " " or c == "\x7f" else c

    return '"' + "".join(char(c) for c in value) + '"'


def _toml_array(values: list[str]) -> str:
    return "[" + ", ".join(_toml_string(v) for v in values) + "]"


# --- the policy --------------------------------------------------------------------------------


class UnusablePath(ValueError):
    """`configured` names no absolute path: it uses the unset `variable`, or (None) it is
    relative once expanded. A path is never taken from a variable's literal name or from the
    current folder: a denied path must not quietly protect nothing."""

    def __init__(self, configured: str, variable: str | None = None):
        super().__init__(configured)
        self.configured = configured
        self.variable = variable

    def why(self) -> str:
        if self.variable is not None:
            return f"the variable {self.variable} is not set"
        return "it is not an absolute path"


def expand(configured: str, *, home: Path, environ: Mapping[str, str], platform: str) -> Path:
    """`expand_text`, normalised; `UnusablePath` unless it is absolute."""
    text = expand_text(configured, home=home, environ=environ, platform=platform)
    if not Path(text).is_absolute():
        raise UnusablePath(configured)
    return Path(os.path.abspath(text))


def expand_text(configured: str, *, home: Path, environ: Mapping[str, str], platform: str) -> str:
    """`configured` with a leading `~` and `$VAR`, `${VAR}` (and `%VAR%` on Windows) expanded
    from `home` and `environ`; `UnusablePath` names a variable that is not set."""
    text = configured
    if text == "~" or text.startswith(("~/", "~\\") if platform == "win32" else ("~/",)):
        text = str(home) + text[1:]
    windows = platform == "win32"
    names = {k.upper(): v for k, v in environ.items()} if windows else environ

    def value(m: re.Match[str]) -> str:
        if m.group(3) is not None and not windows:
            return m.group(0)
        name = next(g for g in m.groups() if g is not None)
        found = names.get(name.upper() if windows else name)
        if not found:
            raise UnusablePath(configured, name)
        return found

    return _VARIABLE.sub(value, text)


def named_variables(configured: str, platform: str) -> list[str]:
    """The variables `expand_text` reads to expand `configured` on `platform`."""
    windows = platform == "win32"
    return [next(g for g in m.groups() if g is not None) for m in _VARIABLE.finditer(configured)
            if windows or m.group(3) is None]


def reads_as_written(stored: str, *, home: Path, environ: Mapping[str, str]) -> bool:
    """Whether `stored` comes back unchanged when the file is read, under Linux's rules and
    Windows' alike: no `~` at its start and nothing `$VAR`, `${VAR}` or `%VAR%` would replace."""
    for platform in ("linux", "win32"):
        try:
            if expand_text(stored, home=home, environ=environ, platform=platform) != stored:
                return False
        except UnusablePath:
            return False
    return True


def locate(configured: str, *, home: Path, environ: Mapping[str, str],
           platform: str) -> tuple[Path, Path]:
    """(`expand`'s absolute path, where it really is with links resolved); `UnusablePath` as
    `expand`."""
    lexical = expand(configured, home=home, environ=environ, platform=platform)
    try:
        return lexical, lexical.resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return lexical, lexical


def root_refusal(lexical: Path, real: Path, denied: tuple[PurePath, ...], *,
                 platform: str = sys.platform) -> str | None:
    """`protected`, `tool_folder` or (off Windows) `short_name` when a root at `lexical` (really
    at `real`) could never take a delivery, else None. Each is a key of `ROOT_REFUSALS`."""
    if platform != "win32" and any(deny.SHORT_NAME.fullmatch(name)
                                   for path in (lexical, real) for name in path.parts):
        return "short_name"
    try:
        deny.check(lexical, [], denied, root=lexical, real_target=real, platform=platform)
    except WriteRefused as refused:
        return refused.detail
    return None


def root_problem(alias: str, configured: str, lexical: Path, real: Path,
                 denied: tuple[PurePath, ...], *, platform: str = sys.platform) -> str | None:
    """Why the root cannot be used, as a sentence; None when it can."""
    if not os.path.exists(real):
        why = f"{real} does not exist"
    elif not os.path.isdir(real):
        why = f"{real} is not a folder"
    else:
        reason = root_refusal(lexical, real, denied, platform=platform)
        if reason is None:
            return None
        why = f"it {ROOT_REFUSALS[reason]}"
    return f"Root {alias} ({configured}) is not used: {why}."


def load_policy(config_dir: Path, *, environ: Mapping[str, str], platform: str = sys.platform,
                home: Path | None = None) -> Policy:
    """The policy in `<config_dir>/agent.toml`; `PolicyError` when it is missing or damaged.

    `home` defaults to `default_home(environ, platform)`. A `[deny]` entry that names no
    absolute path makes the whole file `bad_agent_config`. A root that names none, is missing,
    is not a folder, or is at or inside a denied path or a tool's folder is left out and named in
    `problems`.
    """
    home = Path(os.path.abspath(default_home(environ, platform) if home is None else home))
    config_dir = Path(os.path.abspath(config_dir))
    cfg = read_config(config_dir)
    place = {"home": home, "environ": environ, "platform": platform}
    machine = []
    for entry in cfg.deny:
        try:
            machine.append(expand(entry, **place))
        except UnusablePath as unusable:
            raise PolicyError("bad_agent_config",
                              f"the deny.paths entry {entry!r} cannot be used: {unusable.why()}") \
                from None
    builtin = deny.builtin_paths(platform=platform, home=home, environ=environ,
                                 config_dir=config_dir)
    denied = tuple(with_real_paths([*builtin, *machine]))
    roots: dict[str, Root] = {}
    problems: list[str] = []
    for alias, configured in cfg.roots.items():
        try:
            lexical, real = locate(configured, **place)
        except UnusablePath as unusable:
            problems.append(f"Root {alias} ({configured}) is not used: {unusable.why()}.")
            continue
        problem = root_problem(alias, configured, lexical, real, denied, platform=platform)
        if problem is None:
            roots[alias] = Root(alias, configured, real)
        else:
            problems.append(problem)
    if INBOX not in cfg.roots:
        problems.append("There is no inbox root: deliveries that name none have nowhere to go.")
    return Policy(roots=roots, deny=denied, aliases=tuple(cfg.aliases),
                  problems=tuple(problems), home=home)


def check_target(policy: Policy) -> Vet:
    return lambda target, rels: deny.check(target, rels, policy.deny, root=target,
                                           allow_tool_files=False)


# --- deliveries the Claude connector asked for ---------------------------------------------------


def git_vet(target: Path, rels: list[str]) -> None:
    """A `vet` for every agent delivery, whoever asked: no `.git` or `.hg` at any depth, no
    target inside a `.hg` (one inside a `.git` is `deny.check`'s), and no folder inside the item
    laid out as a git repository. git runs what a repository's `config` names
    (`core.fsmonitor`) as soon as a prompt or an editor looks at the folder, and a pushed
    delivery arrives with nobody at the destination to look first. Mercurial runs what
    `.hg/hgrc` names on any `hg` command, and finds a repository only by a folder named `.hg`,
    so the name is the whole rule. (`drop get` keeps only the top-level rule: the owner is there
    and chooses.)"""
    if _in_hg_folder(target):
        raise WriteRefused("denied", "tool_folder")
    if any(deny.is_git_name(s) or deny.is_hg_name(s) for rel in rels for s in rel.split("/")):
        raise WriteRefused("denied", "tool_name")
    if _holds_git_layout(rels):
        raise WriteRefused("denied", "git_layout")


def _in_hg_folder(target: Path) -> bool:
    """Whether `target` lies in a `.hg` folder, as given or where it really is (non-strict
    `realpath`: an existing 8.3 alias such as `HG~1` on Windows becomes the `.hg` it names).
    `.hg` is not in `deny.TOOL_NAMES`, so `deny.check`'s `tool_folder` rule does not see it."""
    real = Path(os.path.realpath(target))
    return any(deny.is_hg_name(part) for part in (*target.parts, *real.parts))


def _holds_git_layout(rels: list[str]) -> bool:
    """Whether a folder inside the item (not its top level: the target's own is `deny.check`'s,
    with the names already there) holds `HEAD` with `objects` and `refs`, or with `commondir`."""
    children: dict[tuple[str, ...], dict[str, None]] = {}
    for rel in rels:
        segments = rel.split("/")
        for depth in range(1, len(segments)):  # every folder inside the item, and its children
            children.setdefault(tuple(segments[:depth]), {})[segments[depth]] = None
    return any(deny.completes_git_layout(list(names)) for names in children.values())


def connector_vet(target: Path, rels: list[str]) -> None:
    """A `vet` for connector-requested deliveries: no tool name (`.git`, `.claude`, `.vscode`,
    `CLAUDE.md`, ...) or `.hg` at any depth, no target inside a `.hg`, no folder inside the item
    laid out as a git repository, and no shortcut, script or executable type. (The target's own
    top level, with the names already there, is `deny.check`'s.)"""
    if _in_hg_folder(target):
        raise WriteRefused("denied", "tool_folder")
    for rel in rels:
        segments = rel.split("/")
        if any(deny.is_tool_name(s) or deny.is_hg_name(s) for s in segments):
            raise WriteRefused("denied", "tool_name")
        if windows_extension(segments[-1]) in CONNECTOR_BLOCKED_SUFFIXES:
            raise WriteRefused("blocked_type", rel)
    if _holds_git_layout(rels):
        raise WriteRefused("denied", "git_layout")


def windows_extension(name: str) -> str:
    """The extension Windows opens `name` by, casefolded: from the last dot, even a leading one
    (`.bat` is a batch file), after the trailing dots and spaces Windows drops (`x.exe.`)."""
    name = name.rstrip(". ")
    dot = name.rfind(".")
    return name[dot:].casefold() if dot >= 0 else ""


def connector_vet_head(rel: str, head: bytes) -> None:
    """A `vet_head` for connector-requested deliveries: no executable, whatever its name."""
    if head.startswith(CONNECTOR_BLOCKED_HEADS):
        raise WriteRefused("blocked_type", rel)
