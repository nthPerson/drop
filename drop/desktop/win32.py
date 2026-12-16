"""The Win32 calls the desktop makes, each one a seam: callers take them as `Seams` (`seams()`
gives these, `open_folder` among them), and tests pass fakes. `ctypes` is used inside the functions only, so this module
imports anywhere; off Windows only `has_motw` answers (True: nothing is marked there).

None of them takes a command line: a path is opened by ShellExecute (`os.startfile`, with the
zone checks Explorer applies) or selected in Explorer by its item id list."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from drop.common.names import ZONE_STREAM

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
WM_CLOSE = 0x0010
COINIT_APARTMENTTHREADED = 0x2
SEE_MASK_IDLIST = 0x00000004
SEE_MASK_NOASYNC = 0x00000100
SW_SHOWNORMAL = 1
CLIPBOARD_TRIES = 10
CLIPBOARD_WAIT_S = 0.05


def show_in_folder(path: Path) -> None:
    """Opens Explorer on `path`'s folder with `path` selected (`SHOpenFolderAndSelectItems`);
    `OSError` when it cannot."""
    import ctypes
    from ctypes import wintypes

    ole32 = ctypes.WinDLL("ole32")
    shell32 = ctypes.WinDLL("shell32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    shell32.ILFree.restype = None
    shell32.SHOpenFolderAndSelectItems.argtypes = [ctypes.c_void_p, wintypes.UINT,
                                                   ctypes.c_void_p, wintypes.DWORD]
    shell32.SHOpenFolderAndSelectItems.restype = ctypes.c_long
    initialised = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    try:
        pidl = _item_id_list(shell32, path)
        try:
            result = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
        finally:
            shell32.ILFree(pidl)
        if result != 0:
            raise OSError(f"SHOpenFolderAndSelectItems failed ({result & 0xFFFFFFFF:#x})")
    finally:
        if initialised in (0, 1):  # S_OK, S_FALSE: this call initialised COM on this thread
            ole32.CoUninitialize()


def _item_id_list(shell32: object, path: Path) -> int:
    pidl = shell32.ILCreateFromPathW(os.path.abspath(path))  # type: ignore[attr-defined]
    if not pidl:
        raise OSError("ILCreateFromPathW failed")
    return pidl


def open_folder(path: Path) -> None:
    """Opens the folder `path` in Explorer by its item id list (`ShellExecuteExW` with
    `SEE_MASK_IDLIST`), never by name: ShellExecute given a bare name may append `.exe` or
    `.bat` and run a sibling of that name. Zone checks stay on. `OSError` when it cannot."""
    import ctypes
    from ctypes import wintypes

    class ShellExecuteInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG),
                    ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
                    ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int),
                    ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE),
                    ("hProcess", wintypes.HANDLE)]

    ole32 = ctypes.WinDLL("ole32")
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    shell32.ILFree.restype = None
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(ShellExecuteInfo)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    initialised = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    try:
        pidl = _item_id_list(shell32, path)
        try:
            info = ShellExecuteInfo(cbSize=ctypes.sizeof(ShellExecuteInfo),
                                    fMask=SEE_MASK_IDLIST | SEE_MASK_NOASYNC, lpVerb="open",
                                    nShow=SW_SHOWNORMAL, lpIDList=pidl)
            if not shell32.ShellExecuteExW(ctypes.byref(info)):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            shell32.ILFree(pidl)
    finally:
        if initialised in (0, 1):
            ole32.CoUninitialize()


def shell_open(target: str) -> None:
    """Opens `target` as Explorer would (`os.startfile`, with its zone checks). Only a file
    whose type is on `actions.OPEN_TYPES`, or an http(s) URL: the handler checks
    `actions.may_shell_open` first. Never a folder (`open_folder`)."""
    os.startfile(target)  # type: ignore[attr-defined]  # Windows only


def retry(attempt: Callable[[], bool], *, sleep: Callable[[float], None] = time.sleep,
          tries: int = CLIPBOARD_TRIES, wait_s: float = CLIPBOARD_WAIT_S) -> bool:
    """Calls `attempt` until it answers True, at most `tries` times, `wait_s` apart."""
    for n in range(tries):
        if attempt():
            return True
        if n < tries - 1:
            sleep(wait_s)
    return False


def set_clipboard_text(text: str) -> None:
    """Puts `text` on the clipboard as `CF_UNICODETEXT`, trying `OpenClipboard` 10 times 50 ms
    apart (another program may hold it); `OSError` when it cannot."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    data = text.encode("utf-16-le", "surrogatepass") + b"\x00\x00"
    if not retry(lambda: bool(user32.OpenClipboard(None))):
        raise OSError("the clipboard is busy")
    try:
        if not user32.EmptyClipboard():
            raise ctypes.WinError(ctypes.get_last_error())
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            kernel32.GlobalFree(handle)
            raise ctypes.WinError(ctypes.get_last_error())
        ctypes.memmove(pointer, data, len(data))
        kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)  # still ours: the clipboard did not take it
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        user32.CloseClipboard()


def has_motw(path: Path) -> bool:
    """Whether `path` carries its Mark of the Web: its `:Zone.Identifier` stream opens. Always
    True off Windows, where there is no such mark."""
    if sys.platform != "win32":
        return True
    try:
        with open(str(path) + ZONE_STREAM, "rb"):
            return True
    except OSError:
        return False


def post_close(window_class: str) -> bool:
    """Asks the window of class `window_class` to close (`WM_CLOSE`); False when there is none
    or the message could not be posted."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                    wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    window = user32.FindWindowW(window_class, None)
    if not window:
        return False
    return bool(user32.PostMessageW(window, WM_CLOSE, 0, 0))


@dataclass(frozen=True)
class Seams:
    """The Win32 calls, for injection. `open_folder` is last and defaults to the real one, so a
    caller that names only the first five by keyword still works."""

    show_in_folder: Callable[[Path], None]
    shell_open: Callable[[str], None]
    set_clipboard_text: Callable[[str], None]
    has_motw: Callable[[Path], bool]
    post_close: Callable[[str], bool]
    open_folder: Callable[[Path], None] = open_folder


def seams() -> Seams:
    """The real ones."""
    return Seams(show_in_folder, shell_open, set_clipboard_text, has_motw, post_close,
                 open_folder)
