"""The tray's Win32 side (Windows only): a hidden window of class `NthDropTray` that owns the
notification-area icon (`Shell_NotifyIconW`), shows the menu `tray.Tray.menu()` gives on a click,
and refreshes the icon every `tray.REFRESH_S`.

- The icon's callback message is `WM_APP + 1`. A click calls `SetForegroundWindow`, then
  `TrackPopupMenu` (so the menu closes when the user clicks elsewhere).
- `TaskbarCreated` (Explorer restarted) adds the icon again; so does a refresh after an add
  failed (Explorer not ready yet at logon).
- The icons are the package's `assets/tray-<state>-<16|32>.png`, made by
  `CreateIconFromResourceEx` at `GetSystemMetrics(SM_CXSMICON)`; Windows' own application icon
  stands in for one that cannot be made.
- `WM_CLOSE` (from "Quit tray", or `win32.post_close` at uninstall) deletes the icon and ends
  the loop. The agent is not touched.
- Every window-procedure body is guarded: an exception is logged by its type, and the loop goes
  on.

`ctypes` is used inside `run_loop` only, so this module imports anywhere; `number_entries` and
`asset_name` are pure and tested on Linux."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from drop.desktop.tray import MenuEntry, Tray

log = logging.getLogger("drop.desktop.win32tray")

WINDOW_CLASS = "NthDropTray"
WM_NULL, WM_DESTROY, WM_CLOSE, WM_TIMER = 0x0000, 0x0002, 0x0010, 0x0113
WM_CONTEXTMENU, WM_LBUTTONUP, WM_RBUTTONUP = 0x007B, 0x0202, 0x0205
WM_APP = 0x8000
WM_TRAY = WM_APP + 1
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
MF_STRING, MF_GRAYED, MF_POPUP = 0x0, 0x1, 0x10
TPM_RIGHTBUTTON, TPM_NONOTIFY, TPM_RETURNCMD = 0x0002, 0x0080, 0x0100
SM_CXSMICON = 49
ICON_VERSION = 0x00030000
IDI_APPLICATION = 32512
ICON_ID = 1
TIMER_ID = 1
FIRST_COMMAND = 1
TIP_CHARS = 127
ASSET_SIZES = (16, 32)


class Item(NamedTuple):
    """One menu item for Win32: its command number (0 for a submenu or a greyed item), text,
    whether it is enabled, and its submenu's items."""

    number: int
    text: str
    enabled: bool
    children: tuple[Item, ...]


def number_entries(entries: Sequence[MenuEntry]) -> tuple[list[Item], dict[int, str]]:
    """The items for `entries`, each enabled leaf numbered from `FIRST_COMMAND` in order, and
    the entry id of each number. A submenu with no items is a greyed leaf."""
    ids: dict[int, str] = {}

    def walk(level: Sequence[MenuEntry]) -> list[Item]:
        items = []
        for entry in level:
            if entry.children:
                items.append(Item(0, entry.text, entry.enabled, tuple(walk(entry.children))))
            elif entry.enabled:
                number = FIRST_COMMAND + len(ids)
                ids[number] = entry.id
                items.append(Item(number, entry.text, True, ()))
            else:
                items.append(Item(0, entry.text, False, ()))
        return items

    return walk(entries), ids


def asset_name(state: str, pixels: int) -> str:
    """The asset for the icon `state` at a small-icon size of `pixels`: the 16-pixel one up to
    16, else the 32-pixel one (Windows scales it down)."""
    return f"tray-{state}-{ASSET_SIZES[0] if pixels <= ASSET_SIZES[0] else ASSET_SIZES[1]}.png"


def _asset(name: str) -> bytes:
    from importlib import resources

    return resources.files("drop.desktop").joinpath("assets").joinpath(name).read_bytes()


def run_loop(tray: Tray) -> int:  # pragma: no cover - needs Windows
    """Shows the icon and runs the window's message loop until `WM_CLOSE`; 0 then."""
    import ctypes
    from ctypes import wintypes

    from drop.desktop.tray import REFRESH_S

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    LRESULT = wintypes.LPARAM
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                 wintypes.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                    ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT),
                    ("hIcon", wintypes.HICON), ("szTip", wintypes.WCHAR * 128),
                    ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
                    ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT),
                    ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD),
                    ("guidItem", GUID), ("hBalloonIcon", wintypes.HICON)]

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = wintypes.ATOM
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                       wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, wintypes.HWND, wintypes.HMENU,
                                       wintypes.HINSTANCE, wintypes.LPVOID]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                      wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT
    user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t
    user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                                   wintypes.UINT]
    user32.GetMessageW.restype = wintypes.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                    wintypes.LPARAM]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t,
                                   wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
    user32.TrackPopupMenu.restype = ctypes.c_int
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.CreateIconFromResourceEx.argtypes = [ctypes.c_char_p, wintypes.DWORD, wintypes.BOOL,
                                                wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                                wintypes.UINT]
    user32.CreateIconFromResourceEx.restype = wintypes.HICON
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    user32.LoadIconW.restype = wintypes.HICON
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    instance = kernel32.GetModuleHandleW(None)
    pixels = user32.GetSystemMetrics(SM_CXSMICON) or ASSET_SIZES[0]
    made: dict[str, int] = {}
    fallback = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
    state = {"view": None, "added": False, "window": None}
    taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")

    def icon(name: str) -> int:
        if name not in made:
            handle = None
            try:
                data = _asset(asset_name(name, pixels))
                handle = user32.CreateIconFromResourceEx(data, len(data), True, ICON_VERSION,
                                                         pixels, pixels, 0)
            except OSError as error:
                log.warning("tray: icon %s unavailable (%s)", name, type(error).__name__)
            made[name] = handle or 0
        return made[name] or fallback

    def notify(action: int) -> bool:
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd = state["window"]
        data.uID = ICON_ID
        if action != NIM_DELETE and state["view"] is not None:
            data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            data.uCallbackMessage = WM_TRAY
            data.hIcon = icon(state["view"].icon)
            data.szTip = state["view"].tooltip[:TIP_CHARS]
        return bool(shell32.Shell_NotifyIconW(action, ctypes.byref(data)))

    def show(force_add: bool = False) -> None:
        if force_add or not state["added"]:
            state["added"] = notify(NIM_ADD)
        else:
            notify(NIM_MODIFY)

    def refresh() -> None:
        previous, state["view"] = state["view"], tray.refresh()
        if state["view"] != previous or not state["added"]:
            show()

    def build(items: Sequence[Item]) -> int:
        handle = user32.CreatePopupMenu()
        for item in items:
            flags = 0 if item.enabled else MF_GRAYED
            if item.children:
                sub = build(item.children)
                user32.AppendMenuW(handle, flags | MF_POPUP, sub, item.text)
            else:
                user32.AppendMenuW(handle, flags | MF_STRING, item.number, item.text)
        return handle

    def popup(window: int) -> None:
        items, ids = number_entries(tray.menu())
        handle = build(items)
        try:
            user32.SetForegroundWindow(window)
            point = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(point))
            chosen = user32.TrackPopupMenu(handle, TPM_RIGHTBUTTON | TPM_RETURNCMD
                                           | TPM_NONOTIFY, point.x, point.y, 0, window, None)
            user32.PostMessageW(window, WM_NULL, 0, 0)  # lets the menu close properly
        finally:
            user32.DestroyMenu(handle)  # and its submenus
        entry = ids.get(chosen)
        if entry is None:
            return
        if tray.command(entry):
            refresh()
        else:
            user32.PostMessageW(window, WM_CLOSE, 0, 0)

    def procedure(window, message, wparam, lparam):
        try:
            if message == WM_TRAY:
                if lparam & 0xFFFF in (WM_LBUTTONUP, WM_RBUTTONUP, WM_CONTEXTMENU):
                    popup(window)
                return 0
            if message == WM_TIMER:
                refresh()
                return 0
            if taskbar_created and message == taskbar_created:
                show(force_add=True)
                return 0
            if message == WM_CLOSE:
                user32.KillTimer(window, TIMER_ID)
                notify(NIM_DELETE)
                state["added"] = False
                user32.DestroyWindow(window)
                return 0
            if message == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception as error:  # noqa: BLE001 - logged by type; the loop goes on
            log.error("tray: message %#x failed (%s)", message, type(error).__name__)
        return user32.DefWindowProcW(window, message, wparam, lparam)

    callback = WNDPROC(procedure)  # kept referenced until the loop ends
    window_class = WNDCLASSW()
    window_class.lpfnWndProc = callback
    window_class.hInstance = instance
    window_class.lpszClassName = WINDOW_CLASS
    if not user32.RegisterClassW(ctypes.byref(window_class)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # A top-level window that is never shown (a message-only one would not get
        # TaskbarCreated, which is broadcast).
        window = user32.CreateWindowExW(0, WINDOW_CLASS, "Drop", 0, 0, 0, 0, 0, None, None,
                                        instance, None)
        if not window:
            raise ctypes.WinError(ctypes.get_last_error())
        state["window"] = window
        refresh()
        user32.SetTimer(window, TIMER_ID, REFRESH_S * 1000, None)
        message = wintypes.MSG()
        while True:
            got = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
            if got == 0:
                return 0
            if got == -1:
                raise ctypes.WinError(ctypes.get_last_error())
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))
    finally:
        if state["added"]:  # the loop failed: take the icon away all the same
            notify(NIM_DELETE)
        for handle in made.values():
            if handle:
                user32.DestroyIcon(handle)
        user32.UnregisterClassW(WINDOW_CLASS, instance)
