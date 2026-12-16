"""A Windows clipboard bitmap (a DIB: `CF_DIB` or `CF_DIBV5`) to PNG, in pure Python, and a walk
of a PNG's chunks (the clipboard's `PNG` format).

Both read bytes another program put on the clipboard, so they are hostile: every size is
checked before anything is allocated from it, nothing is read past the data, and anything this
does not plainly understand is refused (`ImageRefused`) rather than guessed at. The only layouts
taken are the ones Windows programs put there: a 40-, 108- or 124-byte header; 24 or 32 bits a
pixel; `BI_RGB`, or `BI_BITFIELDS` with the masks of BGRA; rows bottom-up or top-down."""

from __future__ import annotations

import struct
import zlib

BI_RGB, BI_BITFIELDS = 0, 3
HEADER_SIZES = (40, 108, 124)  # BITMAPINFOHEADER, BITMAPV4HEADER, BITMAPV5HEADER
BGRA_MASKS = (0x00FF0000, 0x0000FF00, 0x000000FF)  # red, green, blue
ALPHA_MASK = 0xFF000000
MAX_COLORS = 256  # a colour table, which a 24- or 32-bit DIB may carry and nothing reads
MAX_PIXELS = 50_000_000
MAX_PNG_BYTES = 99 * 1024 * 1024  # under the 100 MiB an item may hold
# The most a DIB within MAX_PIXELS can need: a row of 24 or 32 bits a pixel, padded to 4 bytes,
# is at most 4 bytes a pixel; then the largest header, its masks and colour table.
MAX_DIB_BYTES = 4 * MAX_PIXELS + max(HEADER_SIZES) + 12 + 4 * MAX_COLORS
IDAT_BYTES = 1024 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_CHUNK = 0x7FFFFFFF

MESSAGES = {
    "unsupported_image": "Drop cannot read the picture on the clipboard: its format is not one "
                         "it converts.",
    "truncated_image": "The picture on the clipboard is incomplete.",
    "image_too_large": "The picture on the clipboard is too large to send.",
}


class ImageRefused(Exception):
    """The picture is refused: `code` is a key of `MESSAGES`, `message` its sentence."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code
        self.message = MESSAGES[code]


def _header(dib: bytes) -> tuple[int, int, int, bool, int, bool]:
    """(width, rows, bits, top_down, pixel offset, has_alpha) of `dib`, every field checked."""
    if len(dib) < 4:
        raise ImageRefused("truncated_image")
    (size,) = struct.unpack_from("<I", dib, 0)
    if size not in HEADER_SIZES:
        raise ImageRefused("unsupported_image")
    if len(dib) < size:
        raise ImageRefused("truncated_image")
    width, height, planes, bits, compression = struct.unpack_from("<iiHHI", dib, 4)
    (colors,) = struct.unpack_from("<I", dib, 32)
    if (planes != 1 or bits not in (24, 32) or compression not in (BI_RGB, BI_BITFIELDS)
            or width <= 0 or height == 0 or colors > MAX_COLORS):
        raise ImageRefused("unsupported_image")
    offset, has_alpha = size, bits == 32
    if compression == BI_BITFIELDS:
        if bits != 32:
            raise ImageRefused("unsupported_image")
        if size == 40:  # the three masks follow the header
            if len(dib) < size + 12:
                raise ImageRefused("truncated_image")
            masks, alpha = struct.unpack_from("<III", dib, size), 0
            offset += 12
        else:
            masks, (alpha,) = struct.unpack_from("<III", dib, 40), struct.unpack_from("<I", dib, 52)
        if masks != BGRA_MASKS or alpha not in (0, ALPHA_MASK):
            raise ImageRefused("unsupported_image")
        has_alpha = alpha == ALPHA_MASK
    rows = abs(height)
    if width * rows > MAX_PIXELS:
        raise ImageRefused("image_too_large")
    offset += 4 * colors
    stride = (width * bits + 31) // 32 * 4
    if offset + stride * rows > len(dib):
        raise ImageRefused("truncated_image")
    return width, rows, bits, height < 0, offset, has_alpha


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def dib_to_png(dib: bytes) -> bytes:
    """The PNG of the DIB `dib` (see the module's docstring), 8 bits a channel: RGBA when the
    DIB has an alpha channel that is not all zero, else RGB (an all-zero alpha is what programs
    that ignore it leave, and means opaque). `ImageRefused` with `unsupported_image`,
    `truncated_image` (the rows run past the data) or `image_too_large` (over `MAX_PIXELS`, or
    a PNG over `MAX_PNG_BYTES`)."""
    width, rows, bits, top_down, offset, has_alpha = _header(dib)
    size = bits // 8
    stride = (width * bits + 31) // 32 * 4
    used = width * size
    order = range(rows) if top_down else range(rows - 1, -1, -1)
    if has_alpha:
        zeros = bytes(width)
        has_alpha = any(dib[offset + r * stride + 3:offset + r * stride + used:4] != zeros
                        for r in order)
    channels = 4 if has_alpha else 3
    line = bytearray(1 + width * channels)  # line[0], the filter, stays 0 (none)
    packer = zlib.compressobj(6)
    parts, total = [], 0
    for r in order:  # not a list of the rows' offsets: there may be 50,000,000 of them
        start = offset + r * stride
        row = dib[start:start + used]
        line[1::channels] = row[2::size]
        line[2::channels] = row[1::size]
        line[3::channels] = row[0::size]
        if has_alpha:
            line[4::4] = row[3::4]
        part = packer.compress(line)
        total += len(part)
        if total > MAX_PNG_BYTES:
            raise ImageRefused("image_too_large")
        if part:
            parts.append(part)
    parts.append(packer.flush())
    data = b"".join(parts)
    ihdr = struct.pack(">IIBBBBB", width, rows, 8, 6 if has_alpha else 2, 0, 0, 0)
    out = b"".join([PNG_SIGNATURE, _chunk(b"IHDR", ihdr),
                    *(_chunk(b"IDAT", data[i:i + IDAT_BYTES])
                      for i in range(0, max(len(data), 1), IDAT_BYTES)),
                    _chunk(b"IEND", b"")])
    if len(out) > MAX_PNG_BYTES:
        raise ImageRefused("image_too_large")
    return out


def png_end(data: bytes) -> int | None:
    """Where `data`'s PNG ends (just after its `IEND` chunk), when it starts with the PNG
    signature, its first chunk is a 13-byte `IHDR`, and every chunk up to an empty `IEND` lies
    within `data`, has a type of four ASCII letters and a correct CRC. None otherwise. Bytes after
    `IEND` (a clipboard rounds its blocks up) are not looked at."""
    if not data.startswith(PNG_SIGNATURE):
        return None
    view = memoryview(data)
    pos, first = len(PNG_SIGNATURE), True
    while True:
        if pos + 12 > len(data):
            return None
        length, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 12 + length
        if length > MAX_CHUNK or end > len(data) or not (kind.isascii() and kind.isalpha()):
            return None
        (crc,) = struct.unpack_from(">I", data, end - 4)
        if zlib.crc32(view[pos + 4:end - 4]) != crc:
            return None
        if first and (kind != b"IHDR" or length != 13):
            return None
        first = False
        if kind == b"IEND":
            return end if length == 0 else None
        pos = end


def png_chunks_ok(data: bytes) -> bool:
    """Whether `data` holds a PNG whose chunks all lie within it (`png_end`)."""
    return png_end(data) is not None
