"""`dropw send` (Explorer's Send to) and `dropw feed` (the Start Menu's Drop). The CLI, the
toasts, the browser and the tray's start are fakes."""

import io
import json
import xml.etree.ElementTree as ET

from desktop_helpers import FakeToaster
from install_helpers import Machine

from drop.agent.files import agent_files
from drop.agent.lock import AgentLock
from drop.agent.status import write_status
from drop.cli.main import main as real_cli_main
from drop.desktop import feed, send

ODD = ["-rf", "a&b.txt", "100%.txt", "\u00e9t\u00e9", "it's \u2019q\u2019.txt",
       "C:\\dir with space", "--to", '"quoted" x', "%USERPROFILE%"]


def _text(xml: str) -> str:
    return " ".join(t.text or "" for t in ET.fromstring(xml).iter("text"))


class FakeCli:
    def __init__(self, answer: dict, code: int = 0):
        self.answer, self.code, self.calls = answer, code, []

    def __call__(self, argv, *, environ, stdin, stdout, stderr):
        self.calls.append((list(argv), dict(environ)))
        stdout.write(json.dumps(self.answer) + "\n")
        return self.code


def test_paths_after_dashdash_reach_cli_intact(tmp_path):
    cli = FakeCli({"ok": True, "items": [], "deliveries": [
        {"id": "D1", "destination": "thinkpad:inbox", "status": "delivered"}]})
    toaster = FakeToaster()
    cfg = str(tmp_path / "cfg")
    for paths in (ODD, [f"C:\\photos\\IMG_{n:04}.jpg" for n in range(400)]):
        code = send.run(["--config-dir", cfg, "--token-store", "file", "--to", "thinkpad", "--",
                         *paths], environ={}, cli_main=cli, toaster=toaster)
        assert code == 0
        argv, environ = cli.calls[-1]
        assert argv == ["send", "--json", "--to", "thinkpad", "--", *paths]
        assert environ["DROP_CONFIG_DIR"] == cfg and environ["DROP_TOKEN_STORE"] == "file"
    assert _text(toaster.shown[0]) == "Drop Delivered to thinkpad:inbox."


def test_error_toast_has_message_not_traceback(tmp_path):
    cli = FakeCli({"ok": False, "error": {"code": "unknown_device",
                                          "message": "No machine is called <x&y>.",
                                          "hint": "See them: drop machines"}}, code=2)
    toaster = FakeToaster()
    assert send.run(["--to", "x", "--", "a.txt"], environ={}, cli_main=cli, toaster=toaster) == 2
    assert _text(toaster.shown[0]) == "Drop No machine is called <x&y>. See them: drop machines"
    # The real CLI, not enrolled: its error, never a traceback.
    toaster = FakeToaster()
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    code = send.run(["--config-dir", str(tmp_path / "none"), "--feed", "--",
                     str(tmp_path / "a.txt")],
                    environ={}, cli_main=real_cli_main, toaster=toaster)
    shown = _text(toaster.shown[0])
    assert code == 3 and "enroll" in shown and "Traceback" not in shown
    broken = FakeCli({}, code=4)
    broken.answer = "not json"  # type: ignore[assignment]
    toaster = FakeToaster()
    send.run(["--feed", "--", "a.txt"], environ={}, cli_main=broken, toaster=toaster)
    assert _text(toaster.shown[0]) == "Drop Drop could not send."


def test_feed_sends_without_to(tmp_path):
    cli = FakeCli({"ok": True, "items": [{"id": "I1"}]})
    toaster = FakeToaster()
    assert send.run(["--feed", "--", "-a.txt"], environ={}, cli_main=cli, toaster=toaster) == 0
    assert cli.calls[0][0] == ["send", "--json", "--", "-a.txt"]
    assert _text(toaster.shown[0]) == "Drop Sent to your feed."
    quiet = FakeToaster()
    send.run(["--feed", "--no-toast", "--", "a"], environ={}, cli_main=cli, toaster=quiet)
    assert quiet.shown == []


def test_send_refuses_what_explorer_never_runs(tmp_path):
    cli = FakeCli({"ok": True})
    toaster = FakeToaster()
    assert send.run(["--feed", "--"], environ={}, cli_main=cli, toaster=toaster) == 1
    assert _text(toaster.shown[0]) == "Drop Select files or folders, then Send to."
    for argv in (["--feed", "a.txt"], ["--to", "x", "--feed", "--", "a"], ["--", "a"],
                 ["--feed", "--bogus", "--", "a"], ["--to", "--", "a"]):
        assert send.run(argv, environ={}, cli_main=cli, toaster=toaster) == 1, argv
    assert cli.calls == []


def test_feed_opens_the_web_url_and_starts_the_tray(tmp_path):
    m = Machine(tmp_path)
    opened, toaster = [], FakeToaster()
    argv = ["--config-dir", str(m.cfg), "--token-store", "file"]
    assert feed.run(argv, environ=m.environ, shell_open=opened.append, launch=m.launch,
                    toaster=toaster, python=m.python) == 5
    assert opened == [] and _text(toaster.shown[0]) == "Drop Drop has not reached the server yet."
    assert m.launched[-1][3:] == ["drop.desktop", "tray", "--config-dir",
                                  str(m.layout().config_dir), "--token-store", "file"]
    write_status(agent_files(m.cfg).status, web_url="https://drop.example.com")
    held = AgentLock(agent_files(m.cfg).tray_lock)
    assert held.acquire()
    try:
        assert feed.run(argv, environ=m.environ, shell_open=opened.append, launch=m.launch,
                        toaster=toaster, python=m.python) == 0
    finally:
        held.release()
    assert opened == ["https://drop.example.com/#/"] and len(m.launched) == 1  # tray runs
    for bad in ("javascript:alert(1)", "https://drop.example.com/x y", "file:///C:/x",
                "https://user@drop.example.com"):
        write_status(agent_files(m.cfg).status, web_url=bad)
        assert feed.run([*argv, "--no-toast"], environ=m.environ, shell_open=opened.append,
                        launch=m.launch, toaster=toaster, python=m.python) == 5
    assert opened == ["https://drop.example.com/#/"]
    assert feed.run([*argv, "extra"], environ=m.environ, shell_open=opened.append,
                    launch=m.launch, toaster=toaster, python=m.python) == 1


def test_feed_opens_only_past_the_gate(tmp_path, monkeypatch):
    """Review M3: whatever `feed_url` gives, `dropw feed` opens it only when
    `actions.may_shell_open` says so."""
    m = Machine(tmp_path)
    opened = []
    monkeypatch.setattr(feed, "feed_url", lambda config_dir: "file:///C:/Windows/x.exe")
    assert feed.run(["--config-dir", str(m.cfg), "--no-toast"], environ=m.environ,
                    shell_open=opened.append, launch=m.launch, toaster=FakeToaster(),
                    python=m.python) == 5
    assert opened == []


def test_send_output_is_one_json_object():
    out = io.StringIO()
    assert real_cli_main(["send", "--json", "--"], environ={}, stdin=io.StringIO(""),
                         stdout=out, stderr=io.StringIO()) == 1
    assert json.loads(out.getvalue())["error"]["code"] == "usage"
