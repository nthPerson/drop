import importlib
import pkgutil
import sys

import pytest

import drop.desktop


def test_every_desktop_module_imports_off_windows():
    """Every module of `drop.desktop`, those of later tasks too, imports without Windows: Win32
    is reached only inside functions."""
    names = [m.name for m in pkgutil.walk_packages(drop.desktop.__path__, "drop.desktop.")]
    assert {"drop.desktop.__main__", "drop.desktop.handle", "drop.desktop.win32"} <= set(names)
    for name in names:
        importlib.import_module(name)
    if sys.platform != "win32":
        assert "winreg" not in sys.modules and "msvcrt" not in sys.modules


def test_win32_off_windows():
    from drop.desktop import win32

    if sys.platform != "win32":
        assert win32.has_motw(__file__) is True  # nothing is marked off Windows
    seams = win32.seams()
    assert callable(seams.show_in_folder) and callable(seams.post_close)


def test_clipboard_open_is_retried_ten_times():
    from drop.desktop import win32

    tries, sleeps = [], []
    assert not win32.retry(lambda: tries.append(1) and False, sleep=sleeps.append)
    assert len(tries) == 10 and sleeps == [0.05] * 9
    answers = iter([False, False, True])
    assert win32.retry(lambda: next(answers), sleep=sleeps.append)


def test_seams_need_every_call_named():
    """No seam defaults to the real call: `Seams` built from fakes never reaches Windows."""
    from drop.desktop import win32

    def noop(*args):
        return None

    five = {"show_in_folder": noop, "shell_open": noop, "set_clipboard_text": noop,
            "has_motw": noop, "post_close": noop}
    with pytest.raises(TypeError):
        win32.Seams(**five)
    assert win32.Seams(**five, open_folder=noop).open_folder is noop
    assert win32.seams().open_folder is win32.open_folder


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_has_motw_reads_the_zone_stream(tmp_path):
    from drop.common.names import ZONE_STREAM
    from drop.desktop import win32

    path = tmp_path.resolve() / "a.pdf"
    path.write_bytes(b"%PDF")
    assert win32.has_motw(path) is False
    with open(str(path) + ZONE_STREAM, "wb") as fh:
        fh.write(b"[ZoneTransfer]\r\nZoneId=3\r\n")
    assert win32.has_motw(path) is True
