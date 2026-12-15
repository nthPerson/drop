"""Names every OS can hold: one item gets the same names on Linux and on Windows. Pure, no I/O."""
import unicodedata
from dataclasses import dataclass

from drop.common.paths import validate_manifest

WINDOWS_MAX_PATH = 259

_FORBIDDEN = str.maketrans({c: "_" for c in '<>:"|?*'})
_RESERVED = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"{dev}{n}" for dev in ("COM", "LPT") for n in [*"123456789", "¹", "²", "³"]]
)


@dataclass(frozen=True)
class Rename:
    original: str
    written: str


def safe_segment(segment: str) -> str:
    """One path segment made acceptable to Windows; applied on every OS."""
    name = segment.translate(_FORBIDDEN).rstrip(". ")
    # Windows also ignores spaces before the extension: "CON .txt" is the device too.
    if name.split(".", 1)[0].rstrip(" ").upper() in _RESERVED:
        name = "_" + name
    return name or "_"


def numbered(name: str, n: int, *, is_dir: bool) -> str:
    """`report.pdf` -> `report (n).pdf`; a directory or a dot-file gets the suffix at the end."""
    dot = -1 if is_dir else name.rfind(".")
    if dot <= 0:
        return f"{name} ({n})"
    return f"{name[:dot]} ({n}){name[dot:]}"


def _key(segment: str) -> str:
    return unicodedata.normalize("NFC", segment).casefold()


def plan_paths(paths: list[str]) -> tuple[list[str], list[Rename]]:
    """Validate `paths`, then give each the name it is written under.

    Every segment goes through `safe_segment`; two names in one directory that differ only in
    case (after NFC and casefold) or that sanitise to the same name are told apart by numbering
    the later one, in manifest order. A renamed directory is renamed for everything beneath it.
    Raises `PathError` for a path that `validate_manifest` refuses.
    """
    normalized = validate_manifest(paths)
    written_dirs: dict[str, str] = {}  # original directory prefix -> written prefix
    taken: dict[str, set[str]] = {}  # written parent -> keys of the names already in it
    out: list[str] = []
    renames: list[Rename] = []
    for path in normalized:
        segments = path.split("/")
        parent = ""
        for i, segment in enumerate(segments):
            is_dir = i < len(segments) - 1
            original = "/".join(segments[: i + 1])
            if is_dir and original in written_dirs:
                parent = written_dirs[original]
                continue
            siblings = taken.setdefault(parent, set())
            base = safe_segment(segment)
            name, n = base, 0
            while _key(name) in siblings:
                n += 1
                name = numbered(base, n, is_dir=is_dir)
            siblings.add(_key(name))
            parent = f"{parent}/{name}" if parent else name
            if is_dir:
                written_dirs[original] = parent
        out.append(parent)
        if parent != path:
            renames.append(Rename(path, parent))
    return out, renames
