"""The desktop's icons: PNGs in `drop/desktop/assets` (rendered by `web/scripts/make-icons.ts`),
and the `.ico` Windows wants for shortcuts, made from them (PNG-in-ICO, Windows Vista on)."""

from __future__ import annotations

import struct
from importlib import resources

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
APP_SIZES = (16, 32, 48, 256)
TRAY_STATES = ("online", "offline", "paused", "stopped")
TRAY_SIZES = (16, 32)
_HEADER = struct.Struct("<HHH")
_ENTRY = struct.Struct("<BBBBHHII")


def png_size(png: bytes) -> tuple[int, int]:
    """The width and height in a PNG's IHDR; `ValueError` for anything that is not a PNG."""
    if len(png) < 24 or not png.startswith(PNG_SIGNATURE) or png[12:16] != b"IHDR":
        raise ValueError("not a PNG")
    width, height = struct.unpack(">II", png[16:24])
    return width, height


def ico_from_pngs(pngs: list[bytes]) -> bytes:
    """An `.ico` holding each of `pngs` as it is, its size read from its IHDR (1 to 256 px a
    side; 256 is written as 0, as the format says)."""
    if not pngs:
        raise ValueError("an icon needs at least one image")
    entries, offset = [], _HEADER.size + _ENTRY.size * len(pngs)
    for png in pngs:
        width, height = png_size(png)
        if not (1 <= width <= 256 and 1 <= height <= 256):
            raise ValueError("an icon image is 1 to 256 px a side")
        entries.append(_ENTRY.pack(width % 256, height % 256, 0, 0, 1, 32, len(png), offset))
        offset += len(png)
    return _HEADER.pack(0, 1, len(pngs)) + b"".join(entries) + b"".join(pngs)


def asset(name: str) -> bytes:
    """A file of `drop/desktop/assets`, from the installed package."""
    return resources.files("drop.desktop").joinpath("assets", name).read_bytes()


def app_pngs() -> list[bytes]:
    return [asset(f"drop-{size}.png") for size in APP_SIZES]


def app_ico() -> bytes:
    """`drop.ico`, every size of the app's icon."""
    return ico_from_pngs(app_pngs())
