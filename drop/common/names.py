"""Names every OS can hold: one item gets the same names on Linux and on Windows. Pure, no I/O."""
import unicodedata
from dataclasses import dataclass

from drop.common.paths import validate_manifest

WINDOWS_MAX_PATH = 259
# CreateDirectory takes at most 248 units including the terminating null.
WINDOWS_MAX_DIR = 247
# The alternate data stream the Mark of the Web adds to every file's path on Windows.
ZONE_STREAM = ":Zone.Identifier"

_FORBIDDEN = str.maketrans({c: "_" for c in '<>:"|?*'})
_RESERVED = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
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


def utf16_units(s: str) -> int:
    """The length of `s` as Windows counts it: a character above U+FFFF is two units."""
    return sum(2 if ord(c) > 0xFFFF else 1 for c in s)


def name_keys(segment: str) -> tuple[str, str]:
    """Two names in one directory collide when either key matches: the NFC casefold one, or the
    per-character simple uppercase one NTFS compares through its upcase table (which makes `ı`
    and `I` one name although casefold tells them apart). Over-numbering where only one rule
    matches (`ß` and `ss`) is harmless."""
    nfc = unicodedata.normalize("NFC", segment)
    upper = "".join(u if len(u := c.upper()) == 1 else c for c in nfc)
    return nfc.casefold(), upper


def plan_paths(paths: list[str], *, dir_count: int = 0) -> tuple[list[str], list[Rename]]:
    """Validate `paths`, then give each the name it is written under.

    The last `dir_count` paths are empty directories, so their last segment is numbered as a
    directory. Every segment goes through `safe_segment`; two names in one directory that differ
    only in case (see `name_keys`) or that sanitise to the same name are told apart by numbering
    the later one, in manifest order. A renamed directory is renamed for everything beneath it.
    Raises `PathError` for a path that `validate_manifest` refuses.
    """
    normalized = validate_manifest(paths)
    first_dir = len(normalized) - dir_count
    written_dirs: dict[str, str] = {}  # original directory prefix -> written prefix
    # written parent -> (casefold keys, uppercase keys) of the names already in it
    taken: dict[str, tuple[set[str], set[str]]] = {}
    out: list[str] = []
    renames: list[Rename] = []
    for index, path in enumerate(normalized):
        segments = path.split("/")
        parent = ""
        for i, segment in enumerate(segments):
            is_dir = i < len(segments) - 1 or index >= first_dir
            original = "/".join(segments[: i + 1])
            if is_dir and original in written_dirs:
                parent = written_dirs[original]
                continue
            folded, upper = taken.setdefault(parent, (set(), set()))
            base = safe_segment(segment)
            name, n = base, 0
            while (keys := name_keys(name))[0] in folded or keys[1] in upper:
                n += 1
                name = numbered(base, n, is_dir=is_dir)
            folded.add(keys[0])
            upper.add(keys[1])
            parent = f"{parent}/{name}" if parent else name
            if is_dir:
                written_dirs[original] = parent
        out.append(parent)
        if parent != path:
            renames.append(Rename(path, parent))
    return out, renames
