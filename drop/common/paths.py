"""Relative-path acceptance rules and Content-Disposition building. Pure, no I/O."""
import re
import unicodedata
from urllib.parse import quote

MAX_SEGMENT_BYTES = 255
MAX_DEPTH = 32
MAX_MANIFEST_ENTRIES = 10_000
MAX_FILENAME_CHARS = 200

# Bidirectional overrides and isolates: refused in paths, escaped on a terminal (drop.cli).
BIDI_CHARS = frozenset(chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))
_DRIVE = re.compile(r"[A-Za-z]:")
# Where Windows keeps a user's roaming application data, below the profile, and the folder in it
# that holds Drop's configuration there (`drop.cli.config.config_dir`; `drop.common.deny`
# protects it below a Windows profile reached off Windows).
WINDOWS_APPDATA = ("AppData", "Roaming")
WINDOWS_CONFIG_FOLDER = "Drop"


class PathError(ValueError):
    def __init__(self, code: str, message: str | None = None):
        super().__init__(message or code)
        self.code = code


def _is_control(ch: str) -> bool:
    return ch < " " or ch == "\x7f"


def has_unsafe_chars(text: str) -> bool:
    """True if `text` holds a control character or a bidi override/isolate (as paths reject)."""
    return any(_is_control(c) or c in BIDI_CHARS for c in text)


def normalize_rel_path(raw: str) -> str:
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError:
        raise PathError("control_char") from None
    path = unicodedata.normalize("NFC", raw)
    if not path:
        raise PathError("empty")
    if path.startswith("/"):
        raise PathError("absolute")
    if "\\" in path:
        raise PathError("backslash")
    if any(_is_control(c) for c in path):
        raise PathError("control_char")
    if any(c in BIDI_CHARS for c in path):
        raise PathError("bidi_override")
    segments = path.split("/")
    if any(s == "" for s in segments):
        raise PathError("empty_segment")
    if any(s in (".", "..") for s in segments):
        raise PathError("dotdot")
    if _DRIVE.fullmatch(segments[0]):
        raise PathError("drive_letter")
    if any(len(s.encode("utf-8")) > MAX_SEGMENT_BYTES for s in segments):
        raise PathError("segment_too_long")
    if len(segments) > MAX_DEPTH:
        raise PathError("too_deep")
    return path


def validate_manifest(paths: list[str]) -> list[str]:
    if len(paths) > MAX_MANIFEST_ENTRIES:
        raise PathError("too_many")
    normalized = [normalize_rel_path(p) for p in paths]
    seen: set[str] = set()
    for p in normalized:
        if p in seen:
            raise PathError("duplicate")
        seen.add(p)
    for p in normalized:
        parts = p.split("/")
        if any("/".join(parts[:i]) in seen for i in range(1, len(parts))):
            raise PathError("file_is_dir")
    return normalized


def _truncate(filename: str) -> str:
    if len(filename) <= MAX_FILENAME_CHARS:
        return filename
    dot = filename.rfind(".")
    ext = filename[dot:] if 0 < dot and len(filename) - dot <= 20 else ""
    return filename[: MAX_FILENAME_CHARS - len(ext)] + ext


def content_disposition(filename: str, inline: bool) -> str:
    name = _truncate(filename.encode("utf-8", "replace").decode("utf-8"))
    fallback = "".join(
        "_" if (ord(c) > 126 or _is_control(c) or c in '"\\') else c for c in name
    )
    encoded = quote(name, safe="")
    kind = "inline" if inline else "attachment"
    return f"{kind}; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"
