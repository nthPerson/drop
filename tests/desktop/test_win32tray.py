"""`drop.desktop.win32tray`'s pure parts; the loop itself needs Windows (the owner checks it)."""

from drop.desktop import tray, win32tray
from drop.desktop.tray import MenuEntry


def test_menu_entries_are_numbered_in_order():
    entries = tray.menu(tray.view(None, False, True, tray.datetime.now(tray.UTC)), [], False)
    items, ids = win32tray.number_entries(entries)
    assert [i.text for i in items] == [e.text for e in entries]
    # Greyed entries and an empty submenu get no number; the others count up from 1.
    assert ids == {1: "open_inbox", 2: "resume", 3: "start", 4: "quit"}
    assert [i.number for i in items] == [0, 0, 0, 1, 2, 3, 0, 4]


def test_submenu_children_are_numbered_too():
    sub = (MenuEntry("arrival:a", "a", True), MenuEntry("arrival:b", "b", False),
           MenuEntry("arrival:c", "c", True))
    items, ids = win32tray.number_entries([MenuEntry("recent", "Recent", True, sub),
                                           MenuEntry("quit", "Quit tray", True)])
    assert ids == {1: "arrival:a", 2: "arrival:c", 3: "quit"}
    assert items[0].number == 0 and [c.number for c in items[0].children] == [1, 0, 2]


def test_asset_names():
    assert win32tray.asset_name("online", 16) == "tray-online-16.png"
    assert win32tray.asset_name("paused", 20) == "tray-paused-32.png"
    assert win32tray.asset_name("stopped", 32) == "tray-stopped-32.png"
    assert {s for s in tray.ICONS} == {"online", "offline", "paused", "stopped"}
    assert win32tray.WINDOW_CLASS == "NthDropTray" and win32tray.WM_TRAY == 0x8001
