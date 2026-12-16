import logging
import types

import httpx
import pytest
from desktop_helpers import KEY, FakeSeams, make_arrival

from drop.agent.files import agent_files
from drop.agent.policy import save_config as save_agent_config
from drop.agent.status import write_status
from drop.cli.config import ClientConfig, FileTokenStore, save_config
from drop.common.ids import new_id
from drop.desktop import handle, recent

TOKEN = "drop_" + "a" * 43


@pytest.fixture
def place(tmp_path):
    """A configuration folder beside a home folder whose `Drop` is the inbox."""
    home, cfg = tmp_path / "home", tmp_path / "cfg"
    (home / "Drop").mkdir(parents=True)
    save_agent_config(cfg, {"inbox": "~/Drop"}, [], [])
    environ = {"HOME": str(home), "USERPROFILE": str(home), "DROP_CONFIG_DIR": str(tmp_path / "x")}
    return (home / "Drop").resolve(), cfg, environ  # as the policy resolves it (8.3 names)


def _record(cfg, **changes):
    arrival = make_arrival(**changes)
    recent.record(agent_files(cfg).recent, arrival)
    return arrival


def _uri(action, arrival, key=KEY):
    return f"nth-drop:{action}?d={arrival.delivery}&k={key}"


def _no_network(request):
    raise AssertionError("the handler must not reach the server here")


def _run(cfg, environ, seams, *args, handler=_no_network):
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        return handle.run(["--config-dir", str(cfg), "--token-store", "file", *args],
                          environ=environ, http=http, seams=seams)


def _files(folder):
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))


def test_bad_uri_exits_1_and_acts_not(place, caplog):
    inbox, cfg, environ = place
    (inbox / "report.pdf").write_bytes(b"%PDF")
    arrival = _record(cfg)
    good = _uri("open", arrival)
    before = _files(cfg.parent)
    caplog.set_level(logging.INFO, logger="drop")
    seams = FakeSeams()
    for argv in (["--", good + "&x="], ["--", good + "&x=1"], ["--", good, good],
                 ["--", good + '"', "--config-dir", "C:\\evil"], ["--", '"' + good + '"'],
                 ["--", "nth-drop:feed" + "x" * 188], ["--", good[:-1] + "x" * 125],
                 ["--", "nth-drop:run?d=" + arrival.delivery + "&k=" + KEY],
                 ["--", "nth-drop:open?d=" + arrival.delivery], ["--", good.replace("open", "OPEN")],
                 ["--"], [good], ["--", ""], ["--bogus", "--", good], ["--", good + "\n"],
                 ["--", "nth-drop:feed?d=" + arrival.delivery + "&k=" + KEY]):
        assert _run(cfg, environ, seams, *argv) == 1, argv
    assert len(good[:-1] + "x" * 125) == 201
    assert seams.calls == []
    assert _files(cfg.parent) == before  # not even a log folder: nothing touched
    assert arrival.delivery not in caplog.text and KEY not in caplog.text
    assert "evil" not in caplog.text
    assert {r.getMessage() for r in caplog.records} == {"handle: refused bad_uri"}


def test_wrong_key_exits_2(place, caplog):
    inbox, cfg, environ = place
    (inbox / "report.pdf").write_bytes(b"%PDF")
    arrival = _record(cfg)
    caplog.set_level(logging.INFO, logger="drop")
    seams = FakeSeams()
    for uri in (_uri("open", arrival, "f" * 32), _uri("show", arrival, "0" * 32),
                f"nth-drop:copy?d={new_id()}&k={KEY}"):
        assert _run(cfg, environ, seams, "--", uri) == 2
    agent_files(cfg).recent.unlink()
    assert _run(cfg, environ, seams, "--", _uri("open", arrival)) == 2
    assert seams.calls == []
    assert {r.getMessage() for r in caplog.records} == {"handle: refused not_found"}
    assert arrival.delivery not in caplog.text


def test_open_rechecks_at_click(place):
    inbox, cfg, environ = place
    target = inbox / "report.pdf"
    target.write_bytes(b"%PDF-1.7")
    arrival = _record(cfg)
    seams = FakeSeams()
    assert _run(cfg, environ, seams, "--", _uri("open", arrival)) == 0
    assert seams.calls == [("shell_open", str(target))]
    target.write_bytes(b"MZ\x90\x00 swapped after the toast was built")
    seams = FakeSeams()
    assert _run(cfg, environ, seams, "--", _uri("open", arrival)) == 0
    assert seams.calls == [("show_in_folder", target)]
    target.write_bytes(b"%PDF-1.7")
    seams = FakeSeams(motw=False)  # the file lost its Mark of the Web
    assert _run(cfg, environ, seams, "--", _uri("open", arrival)) == 0
    assert seams.calls == [("show_in_folder", target)]
    target.unlink()
    seams = FakeSeams()
    assert _run(cfg, environ, seams, "--", _uri("open", arrival)) == 5
    assert _run(cfg, environ, seams, "--", _uri("show", arrival)) == 5
    assert seams.calls == []


def test_show_selects_the_placed_name_or_the_root(place):
    inbox, cfg, environ = place
    (inbox / "report.pdf").write_bytes(b"%PDF")
    seams = FakeSeams()
    assert _run(cfg, environ, seams, "--", _uri("show", _record(cfg))) == 0
    assert _run(cfg, environ, seams, "--", _uri("show", _record(cfg, placed=()))) == 0
    assert seams.calls == [("show_in_folder", inbox / "report.pdf"), ("show_in_folder", inbox)]
    gone = _record(cfg, root="work")  # an alias the current agent.toml no longer has
    assert _run(cfg, environ, seams, "--", _uri("show", gone)) == 5
    hostile = _record(cfg, placed=("../../cfg/agent.toml",))
    assert _run(cfg, environ, seams, "--", _uri("open", hostile)) == 5
    assert _run(cfg, environ, seams, "--", _uri("show", hostile)) == 5
    notice = _record(cfg, mode="notify", kind="text", root=None, placed=())
    assert _run(cfg, environ, seams, "--", _uri("show", notice)) == 5
    assert _run(cfg, environ, seams, "--", _uri("open", notice)) == 5
    assert len(seams.calls) == 2


def _enrol(cfg):
    save_config(cfg, ClientConfig("http://127.0.0.1:8761", new_id(), "lark-dev"))
    FileTokenStore(cfg).set(TOKEN)


def _item_server(arrival, text, seen):
    def handler(request):
        seen.append(request)
        assert request.method == "GET" and request.url.path == f"/api/v1/items/{arrival.item}"
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        return httpx.Response(200, json={"id": arrival.item, "kind": "text", "text": text})
    return handler


def test_copy_sets_item_text(place):
    _, cfg, environ = place
    _enrol(cfg)
    arrival = _record(cfg, mode="notify", kind="text", root=None, placed=())
    text = "line one\nline two \u202e & <tags> \U0001F600"
    seen, seams = [], FakeSeams()
    assert _run(cfg, environ, seams, "--", _uri("copy", arrival),
                handler=_item_server(arrival, text, seen)) == 0
    assert len(seen) == 1 and seams.calls == [("set_clipboard_text", text)]
    seams = FakeSeams()
    assert _run(cfg, environ, seams, "--", _uri("copy", arrival),
                handler=_item_server(arrival, None, [])) == 5  # an item with no text
    assert seams.calls == []

    def gone(request):
        return httpx.Response(404, json={"error": {"code": "not_found", "message": "gone"}})

    assert _run(cfg, environ, seams, "--", _uri("copy", arrival), handler=gone) == 2
    assert seams.calls == []


def test_item_opens_web_url_item_path(place):
    _, cfg, environ = place
    arrival = _record(cfg, mode="notify", kind="text", root=None, placed=())
    seams = FakeSeams()
    assert _run(cfg, environ, seams, "--", _uri("item", arrival)) == 5  # no status yet
    assert _run(cfg, environ, seams, "--", "nth-drop:feed") == 5
    write_status(agent_files(cfg).status, web_url=None)
    assert _run(cfg, environ, seams, "--", _uri("item", arrival)) == 5
    write_status(agent_files(cfg).status, web_url="javascript:alert(1)//")
    assert _run(cfg, environ, seams, "--", _uri("item", arrival)) == 5
    assert seams.calls == []
    write_status(agent_files(cfg).status, web_url="https://drop.example.com")
    assert _run(cfg, environ, seams, "--", _uri("item", arrival)) == 0
    assert _run(cfg, environ, seams, "--", "nth-drop:feed") == 0
    assert seams.calls == [("shell_open", f"https://drop.example.com/#/item/{arrival.item}"),
                           ("shell_open", "https://drop.example.com/#/")]


def test_link_open_refuses_non_http(place):
    _, cfg, environ = place
    _enrol(cfg)
    arrival = _record(cfg, mode="notify", kind="link", root=None, placed=())
    for text in ("javascript:alert(1)", "file:///C:/Windows/System32/calc.exe", "ms-settings:",
                 "https://example.com/\" --new-window", "https://exa mple.com/"):
        seams = FakeSeams()
        assert _run(cfg, environ, seams, "--", _uri("open", arrival),
                    handler=_item_server(arrival, text, [])) == 5, text
        assert seams.calls == []
    seams = FakeSeams()
    assert _run(cfg, environ, seams, "--", _uri("open", arrival),
                handler=_item_server(arrival, "https://example.com/a?b=c", [])) == 0
    assert seams.calls == [("shell_open", "https://example.com/a?b=c")]


def test_open_folder_goes_through_open_folder(place):
    inbox, cfg, environ = place
    (inbox / "photos").mkdir()
    (inbox / "photos" / "a.jpg").write_bytes(b"\xff\xd8")
    seams = FakeSeams(motw=False)  # a folder carries no mark
    assert _run(cfg, environ, seams, "--", _uri("open", _record(cfg, placed=("photos",)))) == 0
    assert _run(cfg, environ, seams, "--", _uri("open", _record(cfg, placed=()))) == 0
    assert seams.calls == [("open_folder", inbox / "photos"), ("open_folder", inbox)]


def test_shell_open_only_for_allowed_files(place, monkeypatch):
    inbox, cfg, environ = place
    (inbox / "tool.exe").write_bytes(b"plain")
    (inbox / "folder").mkdir()
    monkeypatch.setattr(handle.actions, "open_kind", lambda path, has_motw: "open")
    seams = FakeSeams()
    assert _run(cfg, environ, seams, "--", _uri("open", _record(cfg, placed=("tool.exe",)))) == 5
    assert seams.calls == []
    # A folder never reaches shell_open, whatever open_kind says.
    assert _run(cfg, environ, seams, "--", _uri("open", _record(cfg, placed=("folder",)))) == 0
    assert seams.calls == [("open_folder", inbox / "folder")]


class _FailingSeams(FakeSeams):
    def __init__(self, error):
        super().__init__(motw=False)
        self.error = error

    def open_folder(self, path):
        raise self.error


def test_a_folder_gone_before_the_open_exits_5(place, caplog):
    inbox, cfg, environ = place
    (inbox / "photos").mkdir()
    caplog.set_level(logging.INFO, logger="drop")
    seams = _FailingSeams(FileNotFoundError(2, "gone"))
    assert _run(cfg, environ, seams, "--", _uri("open", _record(cfg, placed=("photos",)))) == 5
    assert "handle: refused refused" in caplog.text


def test_another_windows_failure_is_unexpected(place, monkeypatch):
    """Only a vanished path is a refusal; any other failing call is exit 4 with the toast."""
    from desktop_helpers import FakeToaster

    from drop.desktop import __main__ as dropw

    inbox, cfg, environ = place
    (inbox / "photos").mkdir()
    arrival = _record(cfg, placed=("photos",))
    seams = _FailingSeams(PermissionError(13, "denied"))
    with pytest.raises(PermissionError):
        _run(cfg, environ, seams, "--", _uri("open", arrival))
    toaster = FakeToaster()
    monkeypatch.setattr(dropw, "_toaster", lambda environ, config_dir: toaster)
    command = types.SimpleNamespace(run=lambda argv: handle.run(argv, environ=environ,
                                                                seams=seams))
    monkeypatch.setattr(dropw, "_command", lambda name: command)
    argv = ["handle", "--config-dir", str(cfg), "--token-store", "file", "--",
            _uri("open", arrival)]
    assert dropw.main(argv, platform="win32", environ=environ) == 4
    assert "Drop failed unexpectedly." in toaster.shown[0]
