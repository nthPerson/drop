import logging
import subprocess
import threading
import xml.etree.ElementTree as ET

from desktop_helpers import KEY, make_arrival, ok_run

from drop.desktop import actions, toast

PS = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
SYSTEM = r"C:\Windows\System32"


def _parts(xml: str) -> tuple[ET.Element, list[str], list[tuple[str, str]]]:
    root = ET.fromstring(xml)
    texts = [t.text or "" for t in root.iter("text")]
    buttons = [(a.get("content"), a.get("arguments")) for a in root.iter("action")]
    return root, texts, buttons


def test_xml_is_ascii_and_parses():
    title = "From <&\"'>"
    body = "caf\u00e9 \U0001F600 <b>&amp;\"'</b>"
    button = "Say \"hi\" & <go> '\u00e9'"
    xml = toast.toast_xml(title, body, [(button, "nth-drop:feed")], "nth-drop:feed")
    assert xml.isascii()
    assert "\u00e9" not in xml and "&#233;" in xml and "&#128512;" in xml
    root, texts, buttons = _parts(xml)
    assert texts == [title, body]
    assert buttons == [(button, "nth-drop:feed")]
    assert (root.tag, root.get("launch"), root.get("activationType")) == \
        ("toast", "nth-drop:feed", "protocol")
    assert root.find("visual/binding").get("template") == "ToastGeneric"
    assert [a.get("activationType") for a in root.iter("action")] == ["protocol"]


def test_xml_without_launch_or_buttons():
    root, texts, buttons = _parts(toast.line_xml("Drop failed unexpectedly."))
    assert root.get("launch") is None and root.find("actions") is None
    assert texts == ["Drop", "Drop failed unexpectedly."] and buttons == []


def test_xml_drops_characters_xml_cannot_hold():
    xml = toast.toast_xml("a\x00b\ufffe", "c\x1bd\uffff\ud800", [], None)
    assert _parts(xml)[1] == ["ab", "cd"]


def test_toast_text_strips_controls_bidi_and_cuts():
    assert toast.toast_text("a\x1b[2Jb\u202ec\x85d\u2066e\x7ff\x9bg", 100) == "a[2Jbcdefg"
    assert toast.toast_text("line1\nline2\tx\r\ny\u2028z", 100) == "line1 line2 x  y z"
    assert toast.toast_text("\ud800ok\ufffe\uffff", 10) == "ok"
    assert toast.toast_text("x" * 200, 200) == "x" * 200
    cut = toast.toast_text("y" * 10_000, 200)
    assert len(cut) == 200 and cut == "y" * 199 + "\u2026"
    assert toast.toast_text(None, 10) == ""  # type: ignore[arg-type]


def test_powershell_argv_is_constant():
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0)

    toaster = toast.Toaster(run, PS, SYSTEM)
    toaster.show(toast.arrival_toast(make_arrival(label="first secret label", placed=()),
                                     "open"))
    toaster.show(toast.arrival_toast(make_arrival(label="second secret '; calc", placed=()),
                                     "show"))
    assert toaster.wait(10)
    assert len(calls) == 2
    argv = [PS, "-NoProfile", "-NonInteractive", "-Command", toast.POWERSHELL_TOAST]
    assert calls[0][0] == calls[1][0] == argv
    assert not any("secret" in part for part in argv)
    assert b"first secret label" in calls[0][1]["input"]
    assert b"second secret" in calls[1][1]["input"]
    for _, kwargs in calls:
        assert kwargs["cwd"] == SYSTEM and kwargs["timeout"] == 20
        assert kwargs["creationflags"] == toast.CREATE_NO_WINDOW == 0x08000000
        assert isinstance(kwargs["input"], bytes) and kwargs["input"].isascii()
        assert kwargs.get("shell") is not True
    script = toast.POWERSHELL_TOAST
    assert "[Console]::In.ReadToEnd()" in script and "Windows.Data.Xml.Dom.XmlDocument" in script
    assert "CreateToastNotifier('nth.Drop').Show(" in script and toast.APP_ID == "nth.Drop"


def test_folder_toast_open_only_when_open_kind_open():
    arrival = make_arrival(label="report.pdf", placed=("work/q4/report (1).pdf",), renamed=True)
    root, texts, buttons = _parts(toast.arrival_toast(arrival, "open"))
    assert texts == ["From Phone", "\"report (1).pdf\" saved to inbox/work/q4 (renamed)"]
    assert [b[0] for b in buttons] == ["Open", "Show in folder"]
    assert buttons[0][1].startswith("nth-drop:open?") and buttons[1][1].startswith("nth-drop:show?")
    assert root.get("launch").startswith("nth-drop:show?")
    root, texts, buttons = _parts(toast.arrival_toast(arrival, "show"))
    assert [b[0] for b in buttons] == ["Show in folder"]
    assert root.get("launch").startswith("nth-drop:show?")
    plain = make_arrival(sender="", placed=("a.txt",))
    assert _parts(toast.arrival_toast(plain, "open"))[1] == ["Drop", "\"a.txt\" saved to inbox"]


def test_text_toast_copy_and_item():
    text = make_arrival(mode="notify", kind="text", root=None, placed=(), label="hello there")
    root, texts, buttons = _parts(toast.arrival_toast(text, "show"))
    assert texts == ["From Phone", "hello there"]
    assert [b[0] for b in buttons] == ["Copy", "Open in Drop"]
    assert buttons[0][1].startswith("nth-drop:copy?") and buttons[1][1].startswith("nth-drop:item?")
    assert root.get("launch").startswith("nth-drop:item?")
    link = make_arrival(mode="notify", kind="link", root=None, placed=(),
                        label="https://example.com/")
    root, texts, buttons = _parts(toast.arrival_toast(link, "show"))
    assert [b[0] for b in buttons] == ["Open link", "Copy"]
    assert buttons[0][1].startswith("nth-drop:open?") and buttons[1][1].startswith("nth-drop:copy?")
    assert root.get("launch").startswith("nth-drop:item?")
    files = make_arrival(mode="notify", kind="files", root=None, placed=())
    assert [b[0] for b in _parts(toast.arrival_toast(files, "open"))[2]] == ["Open in Drop"]


def test_uris_carry_only_id_and_key():
    hostile = "evil\" launch=\"nth-drop:open?d=X&k=Y\" <x> &amp; \u202e"
    for arrival, kind in ((make_arrival(label=hostile, sender=hostile), "open"),
                          (make_arrival(mode="notify", kind="link", root=None, placed=(),
                                        label=hostile, sender=hostile), "show")):
        root, _, buttons = _parts(toast.arrival_toast(arrival, kind))
        uris = [root.get("launch")] + [b[1] for b in buttons]
        for uri in uris:
            match = actions.URI.fullmatch(uri)
            assert match is not None, uri
            assert (match[3], match[4]) == (arrival.delivery, KEY)
        attributes = [v for el in root.iter() for v in el.attrib.values()]
        assert not any("evil" in v for v in attributes)


def test_toaster_failure_logged_by_type_only(caplog):
    def broken(argv, **kwargs):
        raise RuntimeError("the secret label")

    def failing(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, stdout=b"the secret label",
                                           stderr=b"the secret label")

    caplog.set_level(logging.INFO, logger="drop")
    for run in (broken, failing):
        toaster = toast.Toaster(run, PS, SYSTEM)
        toaster.show(toast.arrival_toast(make_arrival(label="the secret label"), "open"))
        assert toaster.wait(10)
    assert "RuntimeError" in caplog.text and "exit 1" in caplog.text
    assert "secret" not in caplog.text


def test_toaster_queue_holds_at_most_50(caplog):
    release = threading.Event()
    started = threading.Event()

    def slow(argv, **kwargs):
        started.set()
        release.wait(10)
        return ok_run(argv)

    toaster = toast.Toaster(slow, PS, SYSTEM)
    assert toaster.show(toast.line_xml("first"))
    assert started.wait(10)  # the worker holds the first; the queue holds 50 more
    results = [toaster.show(toast.line_xml(f"n{i}")) for i in range(51)]
    assert results.count(True) == 50 and results[-1] is False
    release.set()
    assert toaster.wait(10)


def test_toast_text_strips_invisible_characters():
    hidden = "\u200b\u200c\u200d\u200e\u200f\u061c\u2060\u2061\u2062\u2063\u2064\ufeff"
    assert toast.toast_text(f"a{hidden}b", 100) == "ab"


def test_folder_toast_names_what_was_saved():
    renamed = make_arrival(label="invoice.pdf", placed=("sub/invoice (1).pdf",), renamed=True)
    assert _parts(toast.arrival_toast(renamed, "open"))[1][1] == \
        "\"invoice (1).pdf\" saved to inbox/sub (renamed)"
    one = make_arrival(label="invoice.pdf", placed=("invoice.pdf.lnk",))
    assert _parts(toast.arrival_toast(one, "show"))[1][1] == "\"invoice.pdf.lnk\" saved to inbox"
    many = make_arrival(label="Photos", placed=("a.jpg", "b.jpg"))
    assert _parts(toast.arrival_toast(many, "open"))[1][1] == "\"Photos\" saved to inbox"


def test_toast_without_record_has_no_buttons():
    for arrival in (make_arrival(), make_arrival(mode="notify", kind="text", root=None,
                                                 placed=(), label="hello")):
        root, texts, buttons = _parts(toast.arrival_toast(arrival, "open", recorded=False))
        assert root.get("launch") is None and buttons == [] and len(texts) == 2
