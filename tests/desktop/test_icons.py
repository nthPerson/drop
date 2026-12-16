import struct

import pytest

from drop.desktop import icons


def _png(width: int, height: int) -> bytes:
    return icons.PNG_SIGNATURE + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width,
                                                                                 height) + b"x" * 9


def test_ico_header_offsets_and_sizes():
    pngs = [_png(16, 16), _png(48, 48), _png(256, 256)]
    ico = icons.ico_from_pngs(pngs)
    assert struct.unpack("<HHH", ico[:6]) == (0, 1, 3)
    offset = 6 + 16 * 3
    for n, png in enumerate(pngs):
        w, h, colours, reserved, planes, bits, size, at = struct.unpack(
            "<BBBBHHII", ico[6 + 16 * n:22 + 16 * n])
        side = icons.png_size(png)[0]
        assert (w, h) == (side % 256, side % 256) and (colours, reserved, planes, bits) == (0, 0, 1, 32)
        assert (size, at) == (len(png), offset) and ico[at:at + size] == png
        offset += size
    assert len(ico) == offset


@pytest.mark.parametrize("bad", [b"", b"GIF89a" + b"\0" * 30, _png(0, 16), _png(257, 257)])
def test_ico_refuses_what_is_not_an_icon_png(bad):
    with pytest.raises(ValueError):
        icons.ico_from_pngs([bad])
    with pytest.raises(ValueError):
        icons.ico_from_pngs([])


def test_assets_present():
    for size in icons.APP_SIZES:
        assert icons.png_size(icons.asset(f"drop-{size}.png")) == (size, size)
    for state in icons.TRAY_STATES:
        for size in icons.TRAY_SIZES:
            png = icons.asset(f"tray-{state}-{size}.png")
            assert icons.png_size(png) == (size, size) and len(png) < 4096
    assert sum(len(p) for p in icons.app_pngs()) < 16 * 1024  # small: they are committed
    assert icons.app_ico()[:6] == struct.pack("<HHH", 0, 1, len(icons.APP_SIZES))
