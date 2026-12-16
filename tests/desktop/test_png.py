"""`drop.desktop.png`: clipboard bitmaps (DIBs) to PNG, read back by a small reader here, and the
PNG chunk walk. The DIB is another program's bytes: every refusal is tried."""

import struct
import tracemalloc
import zlib

import pytest

from drop.desktop import png
from drop.desktop.png import ImageRefused, dib_to_png, png_chunks_ok, png_end

BI_RGB, BI_BITFIELDS = 0, 3
BGRA = (0x00FF0000, 0x0000FF00, 0x000000FF)


def dib(rows, *, bits=32, header=40, compression=BI_RGB, masks=None, alpha_mask=0,
        top_down=False, pad=b"\x00", clr_used=0, planes=1, width=None, height=None):
    """A DIB of `rows` (top row first, each a list of (b, g, r[, a]) pixels)."""
    width = len(rows[0]) if width is None else width
    count = len(rows) if height is None else height
    stride = ((width * bits + 31) // 32) * 4
    lines = []
    for row in rows:
        raw = bytes(c for px in row for c in px)
        lines.append(raw + (pad * stride)[:stride - len(raw)])
    data = b"".join(lines if top_down else reversed(lines))
    head = struct.pack("<IiiHHIIiiII", header, width, -count if top_down else count, planes,
                       bits, compression, len(data), 0, 0, clr_used, 0)
    if header > 40:
        head += struct.pack("<IIII", *(masks or (0, 0, 0)), alpha_mask)
        head += bytes(header - len(head))
    elif masks is not None:
        head += struct.pack("<III", *masks)
    return head + bytes(4 * clr_used) + data


def read_png(data):
    """(width, height, channels, rows of pixel tuples): a reader of what `dib_to_png` writes."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, ihdr = 8, b"", None
    while True:
        length, kind = struct.unpack_from(">I4s", data, pos)
        body = data[pos + 8:pos + 8 + length]
        assert zlib.crc32(kind + body) == struct.unpack_from(">I", data, pos + 8 + length)[0]
        if kind == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
        if kind == b"IEND":
            break
    assert pos == len(data)
    width, height, depth, colour, compression, filtering, interlace = ihdr
    assert (depth, compression, filtering, interlace) == (8, 0, 0, 0)
    channels = {2: 3, 6: 4}[colour]
    raw = zlib.decompress(idat)
    line = 1 + width * channels
    assert len(raw) == line * height
    rows = []
    for r in range(height):
        chunk = raw[r * line:(r + 1) * line]
        assert chunk[0] == 0
        rows.append([tuple(chunk[1 + i * channels:1 + (i + 1) * channels])
                     for i in range(width)])
    return width, height, channels, rows


def rgba(row):
    return [(r, g, b, a) for b, g, r, a in row]


def refused(data):
    with pytest.raises(ImageRefused) as caught:
        dib_to_png(data)
    assert caught.value.message == png.MESSAGES[caught.value.code]
    return caught.value.code


ROWS32 = [[(1, 2, 3, 255), (4, 5, 6, 128), (7, 8, 9, 0)],
          [(10, 11, 12, 1), (13, 14, 15, 2), (16, 17, 18, 3)]]


def test_bottom_up_32bit_round_trips():
    assert read_png(dib_to_png(dib(ROWS32))) == (3, 2, 4, [rgba(r) for r in ROWS32])


def test_top_down_32bit_round_trips():
    assert read_png(dib_to_png(dib(ROWS32, top_down=True))) == (3, 2, 4, [rgba(r) for r in ROWS32])


def test_24bit_padded_rows():
    rows = [[(1, 2, 3), (4, 5, 6), (7, 8, 9)], [(10, 11, 12), (13, 14, 15), (16, 17, 18)],
            [(19, 20, 21), (22, 23, 24), (25, 26, 27)]]
    data = dib(rows, bits=24, pad=b"\xee")  # 9 bytes of pixels in a 12-byte row: padding skipped
    assert read_png(dib_to_png(data)) == (3, 3, 3, [[(r, g, b) for b, g, r in row] for row in rows])


@pytest.mark.parametrize("header", [108, 124])
def test_bitfields_bgra(header):
    data = dib(ROWS32, header=header, compression=BI_BITFIELDS, masks=BGRA, alpha_mask=0xFF000000)
    assert read_png(dib_to_png(data)) == (3, 2, 4, [rgba(r) for r in ROWS32])
    # No alpha mask: the fourth byte is not alpha, and the picture is opaque.
    data = dib(ROWS32, header=header, compression=BI_BITFIELDS, masks=BGRA, alpha_mask=0)
    assert read_png(dib_to_png(data))[2:] == (3, [[(r, g, b) for b, g, r, _ in row]
                                                  for row in ROWS32])
    # A 40-byte header carries its three masks after it.
    data = dib(ROWS32, header=40, compression=BI_BITFIELDS, masks=BGRA)
    assert read_png(dib_to_png(data))[2] == 3
    # Any other layout is refused rather than guessed at.
    for masks in [(0x000000FF, 0x0000FF00, 0x00FF0000), (0x7C00, 0x03E0, 0x001F)]:
        assert refused(dib(ROWS32, header=124, compression=BI_BITFIELDS, masks=masks,
                           alpha_mask=0xFF000000)) == "unsupported_image"
    assert refused(dib(ROWS32, header=124, compression=BI_BITFIELDS, masks=BGRA,
                       alpha_mask=0x000000FF)) == "unsupported_image"


def test_zero_alpha_is_opaque():
    rows = [[(b, g, r, 0) for b, g, r, _ in row] for row in ROWS32]
    _, _, channels, out = read_png(dib_to_png(dib(rows)))
    assert channels == 3 and out == [[(r, g, b) for b, g, r, _ in row] for row in rows]
    # One non-zero alpha anywhere keeps the channel.
    rows[1][2] = (1, 1, 1, 7)
    assert read_png(dib_to_png(dib(rows)))[2] == 4


def test_color_table_is_skipped():
    data = dib(ROWS32, clr_used=3)
    assert read_png(dib_to_png(data))[3] == [rgba(r) for r in ROWS32]


def test_truncated_refused():
    whole = dib(ROWS32)
    assert refused(whole[:-1]) == "truncated_image"
    assert refused(whole[:39]) == "truncated_image"  # the header itself
    assert refused(whole[:3]) == "truncated_image"
    assert refused(b"") == "truncated_image"
    # A 40-byte header with bitfields but no room for its masks.
    assert refused(dib(ROWS32, compression=BI_BITFIELDS, masks=BGRA)[:48]) == "truncated_image"
    # A colour table that claims to run past the data.
    head = bytearray(whole)
    struct.pack_into("<I", head, 32, 256)
    assert refused(bytes(head)) == "truncated_image"
    # Trailing bytes (a clipboard rounds its blocks up) are fine.
    assert read_png(dib_to_png(whole + b"\xff" * 64))[3] == [rgba(r) for r in ROWS32]


@pytest.mark.parametrize("change", [
    {"header": 12}, {"header": 64}, {"bits": 16}, {"bits": 8}, {"compression": 1},
    {"compression": 6}, {"planes": 2}, {"clr_used": 257},
])
def test_unsupported_refused(change):
    rows = ROWS32 if change.get("bits", 32) == 32 else [[(1, 2)] * 3] * 2
    if "header" in change and change["header"] < 40:
        data = struct.pack("<IHHHH", 12, 3, 2, 1, 32) + bytes(24)
    else:
        data = dib(rows, **change)
    assert refused(data) == "unsupported_image"


def test_bitfields_with_24_bits_refused():
    rows = [[(1, 2, 3)] * 3] * 2
    assert refused(dib(rows, bits=24, compression=BI_BITFIELDS, masks=BGRA)) == "unsupported_image"


@pytest.mark.parametrize("width,height", [(0, 2), (-3, 2), (3, 0)])
def test_empty_or_negative_size_refused(width, height):
    data = bytearray(dib(ROWS32))
    struct.pack_into("<ii", data, 4, width, height)
    assert refused(bytes(data)) == "unsupported_image"


def test_huge_dimensions_refused_before_allocating():
    for width, height in [(100_000, 100_000), (2**31 - 1, -(2**31 - 1)), (50_000_001, 1),
                          (1, -(2**31))]:
        data = bytearray(dib(ROWS32))
        struct.pack_into("<ii", data, 4, width, height)
        tracemalloc.start()
        try:
            code = refused(bytes(data))
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < 1024 * 1024
        assert code in ("image_too_large", "unsupported_image")  # -2**31 has no absolute value
    # Exactly the limit is not too large; there is just no data for it.
    data = bytearray(dib(ROWS32))
    struct.pack_into("<ii", data, 4, 10_000, 5_000)
    assert refused(bytes(data)) == "truncated_image"


def test_png_over_the_limit_refused(monkeypatch):
    rows = [[(i % 251, (i * 7) % 253, (i * 13) % 255, 255) for i in range(200)] for _ in range(50)]
    data = dib(rows)
    assert len(dib_to_png(data)) > 1000
    monkeypatch.setattr(png, "MAX_PNG_BYTES", 1000)
    assert refused(data) == "image_too_large"


def chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def test_png_chunk_walk_refuses_overrun():
    good = dib_to_png(dib(ROWS32))
    assert png_chunks_ok(good) and png_end(good) == len(good)
    assert png_end(good + b"\x00" * 100) == len(good)  # slack after IEND is not the picture
    assert not png_chunks_ok(good[:-1])
    assert not png_chunks_ok(good[:-12])  # no IEND
    assert not png_chunks_ok(b"")
    assert not png_chunks_ok(b"\x89PNG\r\n\x1a\n")
    assert not png_chunks_ok(b"GIF89a" + good[6:])
    # The IDAT's length (just after IHDR, 8 + 25 bytes in) claims more than there is.
    for length in (len(good), 0x7FFFFFFF, 0xFFFFFFFF):
        bad = bytearray(good)
        struct.pack_into(">I", bad, 33, length)
        assert not png_chunks_ok(bytes(bad))
    # A damaged CRC, a chunk type that is not letters, IHDR not first, IEND with a body.
    bad = bytearray(good)
    bad[40] ^= 0xFF
    assert not png_chunks_ok(bytes(bad))
    sig, ihdr = good[:8], good[8:33]
    assert not png_chunks_ok(sig + ihdr + chunk(b"ID\x00T", b"x") + chunk(b"IEND", b""))
    assert not png_chunks_ok(sig + chunk(b"IDAT", b"x") + ihdr + chunk(b"IEND", b""))
    assert not png_chunks_ok(sig + ihdr + chunk(b"IEND", b"x"))
    assert png_chunks_ok(sig + ihdr + chunk(b"tEXt", b"a\x00b") + chunk(b"IEND", b""))
