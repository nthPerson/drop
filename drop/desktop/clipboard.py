"""What is on the Windows clipboard, as Drop would send it: `read() -> ClipText | ClipImage | None`.

Text (`CF_UNICODETEXT`) wins. Then a picture, in this order: the registered `PNG` format when
its chunks walk (`png.png_chunks_ok`), `CF_DIBV5`, `CF_DIB`; a DIB is converted by
`png.dib_to_png` once the clipboard is closed again. Every read is capped before it is copied
out of the clipboard's memory, which another program filled.

The Win32 calls are reached only inside `_windows_clipboard`, the seam `read` takes as
`open_clipboard`: it opens the clipboard (retried as `win32.retry` does), hands `pick` a getter
of `(format, limit) -> bytes | None`, and closes it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from drop.desktop import png, win32

CF_DIB = 8
CF_UNICODETEXT = win32.CF_UNICODETEXT
CF_DIBV5 = 17
PNG_FORMAT_NAME = "PNG"
MAX_TEXT_CHARS = 1_048_576  # the most a text item may hold (`drop.server.items.MAX_TEXT_CHARS`)
# UTF-16: two bytes a unit, at most two units a character, and the terminating NUL.
MAX_TEXT_BYTES = 4 * MAX_TEXT_CHARS + 2

Getter = Callable[[int, int], "bytes | None"]


@dataclass(frozen=True)
class ClipText:
    text: str


@dataclass(frozen=True)
class ClipImage:
    png: bytes


class ClipRefused(Exception):
    """What is on the clipboard cannot be sent (`text_too_large`)."""

    def __init__(self, code: str, message: str):
        super().__init__(code)
        self.code = code
        self.message = message


def _text(data: bytes, limit: int) -> str:
    """The text of `CF_UNICODETEXT` bytes, up to its NUL; a lone surrogate becomes U+FFFD."""
    text = data[:len(data) // 2 * 2].decode("utf-16-le", errors="replace")
    end = text.find("\x00")
    if (end < 0 and len(data) >= limit) or len(text if end < 0 else text[:end]) > MAX_TEXT_CHARS:
        raise ClipRefused("text_too_large", f"The text on the clipboard is longer than Drop "
                                            f"takes ({MAX_TEXT_CHARS:,} characters).")
    return text if end < 0 else text[:end]


def pick(get: Getter, png_format: int | None) -> tuple[str, object] | None:
    """While the clipboard is open: `("text", str)`, `("png", bytes)` or `("dib", bytes)`, the
    first usable in the module's order; None when there is none."""
    data = get(CF_UNICODETEXT, MAX_TEXT_BYTES)
    if data:
        text = _text(data, MAX_TEXT_BYTES)
        if text.strip():
            return "text", text
    if png_format:
        data = get(png_format, png.MAX_PNG_BYTES + 1)
        end = png.png_end(data) if data else None
        if end is not None:
            return "png", data[:end]
    for fmt in (CF_DIBV5, CF_DIB):
        data = get(fmt, png.MAX_DIB_BYTES)
        if data:
            return "dib", data
    return None


def read(*, open_clipboard: Callable[[Callable[[Getter, int | None], object]], object]
         | None = None) -> ClipText | ClipImage | None:
    """What is on the clipboard (see the module's docstring). `png.ImageRefused` for a picture
    that cannot be converted, `ClipRefused` for text that is too long, `OSError` when the
    clipboard stays busy. `open_clipboard` is for tests."""
    picked = (_windows_clipboard if open_clipboard is None else open_clipboard)(pick)
    if picked is None:
        return None
    kind, value = picked
    if kind == "text":
        return ClipText(value)
    return ClipImage(value if kind == "png" else png.dib_to_png(value))


def _windows_clipboard(take: Callable[[Getter, int | None], object]) -> object:
    """Opens the clipboard, calls `take(get, png_format)` and closes it again."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterClipboardFormatW.restype = wintypes.UINT
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    def get(fmt: int, limit: int) -> bytes | None:
        if not user32.IsClipboardFormatAvailable(fmt):
            return None
        handle = user32.GetClipboardData(fmt)
        if not handle:
            return None
        size = kernel32.GlobalSize(handle)
        pointer = kernel32.GlobalLock(handle) if size else None
        if not pointer:
            return None
        try:
            return ctypes.string_at(pointer, min(size, limit))
        finally:
            kernel32.GlobalUnlock(handle)

    png_format = user32.RegisterClipboardFormatW(PNG_FORMAT_NAME) or None
    if not win32.retry(lambda: bool(user32.OpenClipboard(None))):
        raise OSError("the clipboard is busy")
    try:
        return take(get, png_format)
    finally:
        user32.CloseClipboard()
