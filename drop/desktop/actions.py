"""What a toast's buttons may do, judged without side effects: the `nth-drop:` URI grammar, where
an arrival is on disk now (`resolve`), whether a path may be opened or only shown in its folder
(`open_kind`), and which web addresses may be opened (`safe_web_url`). The Win32 calls that act
on the answers are seams (`win32`), injected by the caller.

Each check runs when the toast is built and again at the click (`handle`): what was delivered
may have been replaced since, or its root turned into a link."""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from drop.agent.messages import UNCLEAN
from drop.agent.policy import Policy
from drop.common.connector_rules import BLOCKED_SUFFIXES, head_refused, windows_extension
from drop.common.fsops import is_link_like
from drop.common.safewrite import WriteRefused, sub_segments
from drop.desktop.recent import Arrival
from drop.desktop.toast import toast_text

# The whole of a URI a toast launches; matched with `fullmatch` only. Groups: the action, the
# parameters, the delivery id (a ULID) and the key.
URI = re.compile(r"nth-drop:(open|show|copy|item|feed)"
                 r"(\?d=([0-9A-HJKMNP-TV-Z]{26})&k=([0-9a-f]{32}))?")
MAX_URI = 200
MAX_WEB_URL = 2048
HEAD_BYTES = 8

# Types Windows' attachment manager also counts as high risk, beyond the connector's list: they
# get Show in folder only.
MORE_BLOCKED = frozenset({
    ".website", ".xbap", ".gadget", ".vb", ".vbscript", ".shb", ".shs", ".hlp", ".hpj", ".cnt",
    ".grp", ".ins", ".isp", ".its", ".prf", ".prg", ".psc1", ".psc2", ".ps2", ".ps2xml", ".msh",
    ".msh1", ".msh2", ".mshxml", ".msh1xml", ".msh2xml", ".ade", ".adp", ".app", ".bas", ".crt",
    ".cer", ".der", ".csh", ".ksh", ".fxp", ".mad", ".maf", ".mag", ".mam", ".maq", ".mar",
    ".mas", ".mat", ".mau", ".mav", ".maw", ".mda", ".mdb", ".mde", ".mdt", ".mdw", ".mdz",
    ".accde", ".ops", ".pcd", ".plg", ".pst", ".tmp", ".vsmacros", ".vsw", ".xnk", ".theme",
    ".themepack", ".deskthemepack", ".mht", ".mhtml"})

# The only types "Open" may open (by `windows_extension`): documents, images, audio and video
# whose usual handlers run no code from the file. Not on it on purpose: web pages, SVG, XML and
# XSL (script in the browser), CSV and RTF, archives, macro-enabled Office types and OneNote
# (embedded attachments). Everything else gets Show in folder.
OPEN_TYPES = frozenset({
    ".pdf", ".txt", ".md", ".log", ".json", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp",
    ".epub", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic",
    ".heif", ".avif", ".mp3", ".wav", ".flac", ".m4a", ".ogg", ".opus", ".aac", ".mp4", ".m4v",
    ".mov", ".mkv", ".webm", ".avi"})

# The ASCII characters a URL may hold (RFC 3986); `"`, `<`, `>`, `\`, `^`, `` ` ``, `{`, `|`
# and `}` could end a quoted argument or confuse a browser, so they are refused.
_URL_ASCII = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
                       "-._~:/?#[]@!$&'()*+,;=%")


def uri(action: str, delivery: str, key: str) -> str:
    """The URI of `action` on the arrival of `delivery` with `key` (`feed` takes neither)."""
    return f"nth-drop:{action}?d={delivery}&k={key}"


def parse_uri(text: object) -> tuple[str, str | None, str | None] | None:
    """`(action, delivery, key)` when all of `text` is a `nth-drop:` URI, at most `MAX_URI`
    characters; `feed` takes no parameters and every other action needs both. Else None."""
    if not isinstance(text, str) or len(text) > MAX_URI:
        return None
    match = URI.fullmatch(text)
    if match is None or (match[1] == "feed") != (match[2] is None):
        return None
    return match[1], match[3], match[4]


def resolve(arrival: Arrival, policy: Policy, *, index: int = 0) -> Path | None:
    """Where `arrival`'s placed name `index` is now (its root when nothing was placed); None
    unless all of these hold: its root alias is in the current `policy`; the name passes
    `safewrite.sub_segments` (no `..`, no drive, no `:`); nothing from the root down is a link,
    junction or other reparse point, nor named as a shell folder (`x.{CLSID}`, which hands the
    rest of the path to that CLSID's code); its real path lies inside the root's; and it
    exists."""
    root = policy.roots.get(arrival.root) if isinstance(arrival.root, str) else None
    if root is None:
        return None
    if arrival.placed:
        if not 0 <= index < len(arrival.placed):
            return None
        try:
            segments = sub_segments(arrival.placed[index])
        except WriteRefused:
            return None
        if not segments:
            return None
    else:
        segments = []
    if any(_shell_folder(name) for name in (Path(root.path).name, *segments)):
        return None
    try:
        path = Path(root.path)
        if is_link_like(path):
            return None
        for segment in segments:
            path = path / segment
            if is_link_like(path):
                return None
        real_root = os.path.normcase(os.path.realpath(root.path))
        real = os.path.normcase(os.path.realpath(path))
        if os.path.commonpath([real_root, real]) != real_root or not os.path.exists(path):
            return None
    except (OSError, ValueError):  # ValueError: paths on two drives
        return None
    return path


def _shell_folder(name: str) -> bool:
    """Whether Windows reads `name` as a shell folder junction (`name.{CLSID}`)."""
    return windows_extension(name).startswith(".{")


def names_shell_folder(path: str | Path) -> bool:
    """Whether any segment of `path` is named as a shell folder (`x.{CLSID}`): Explorer would
    hand the rest of the path to that CLSID's code."""
    return any(_shell_folder(part) for part in Path(path).parts)


def _blocked(name: str) -> bool:
    extension = windows_extension(name)
    return extension in BLOCKED_SUFFIXES or extension in MORE_BLOCKED


def _openable_type(name: str) -> bool:
    return windows_extension(name) in OPEN_TYPES and not _blocked(name)


def may_shell_open(target: str | Path) -> bool:
    """Whether `win32.shell_open` may be given `target`: an http(s) URL `safe_web_url` accepts
    as it is, or a regular file (not a link) whose type `open_kind` may open. Never a folder:
    ShellExecute may append `.exe` or `.bat` to a folder's name and run a sibling."""
    if isinstance(target, str) and safe_web_url(target) == target:
        return True
    try:
        path = Path(target)
        return (not is_link_like(path) and stat.S_ISREG(os.lstat(path).st_mode)
                and _openable_type(path.name))
    except (OSError, ValueError):
        return False


def open_kind(path: Path, *, has_motw: Callable[[Path], bool]) -> str:
    """Gives "open" when `path` may be opened as Explorer would open it, else "show" (Show in folder).

    A folder is opened (by `win32.open_folder`), unless its name ends as a blocked type or as
    `.{CLSID}` (a shell folder). A file is opened only when its type is on `OPEN_TYPES` and not
    blocked (`BLOCKED_SUFFIXES`, `MORE_BLOCKED`), both by `windows_extension`; its first bytes
    are not an executable's (`head_refused`); and it carries its Mark of the Web (`has_motw`). Anything else, a link or
    anything that cannot be read, is shown."""
    try:
        if is_link_like(path):
            return "show"
        mode = os.lstat(path).st_mode
        if stat.S_ISDIR(mode):
            extension = windows_extension(path.name)
            return "show" if _blocked(path.name) or extension.startswith(".{") else "open"
        if not stat.S_ISREG(mode) or not _openable_type(path.name):
            return "show"
        with open(path, "rb") as fh:
            head = fh.read(HEAD_BYTES)
        if head_refused(head):
            return "show"
        return "open" if has_motw(path) is True else "show"
    except Exception:  # noqa: BLE001 - whatever cannot be checked is only shown
        return "show"


def safe_web_url(text: object) -> str | None:
    """`text` when it is an `http` or `https` URL with a host and no user name, at most
    `MAX_WEB_URL` characters, with no space, control, bidi or invisible character (none that
    `toast_text` would strip) and only the ASCII characters a URL may hold; else None."""
    if not isinstance(text, str) or not text or len(text) > MAX_WEB_URL:
        return None
    if toast_text(text, len(text)) != text:
        return None
    for ch in text:
        if ch.isspace() or UNCLEAN.match(ch) or "\x80" <= ch <= "\x9f":
            return None
        if ch.isascii() and ch not in _URL_ASCII:
            return None
    try:
        parts = urlsplit(text)
        host, _ = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or "@" in parts.netloc:
        return None
    if not text[len(parts.scheme):].startswith("://"):
        return None
    return text
