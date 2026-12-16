import io
import json
import subprocess
import sys
import types
import xml.etree.ElementTree as ET

import httpx
import pytest
from desktop_helpers import FakeToaster, claimed, policy_with_root

from drop.agent.files import agent_files
from drop.agent.model import DeliveryResult
from drop.agent.policy import save_config as save_agent_config
from drop.cli.config import ClientConfig, FileTokenStore, save_config
from drop.common.ids import new_id
from drop.desktop import hooks, recent


def _buttons(xml):
    return [a.get("content") for a in ET.fromstring(xml).iter("action")]


def test_delivered_records_then_toasts(tmp_path):
    root, cfg = tmp_path / "home", tmp_path / "cfg"
    root.mkdir()
    (root / "report.pdf").write_bytes(b"%PDF-1.7")
    path = agent_files(cfg).recent
    toaster = FakeToaster(on_show=lambda: recent_seen.append(len(recent.read(path))))
    recent_seen: list[int] = []
    desktop = hooks.WindowsDesktop(cfg, policy_with_root("inbox", root), toaster,
                                   has_motw=lambda p: True)
    assert desktop.notifies is True
    c = claimed(entries=[{"path": "report.pdf", "type": "file", "size": 8}])
    desktop.delivered(c, DeliveryResult(str(root / "report.pdf"), ["report.pdf"], []))
    arrivals = recent.read(path)
    assert [a.delivery for a in arrivals] == [c.delivery["id"]] and recent_seen == [1]
    assert _buttons(toaster.shown[0]) == ["Open", "Show in folder"]
    assert arrivals[0].key in toaster.shown[0]

    (root / "tool.exe").write_bytes(b"MZ")
    desktop.delivered(claimed(title="tool.exe"),
                      DeliveryResult(str(root / "tool.exe"), ["tool.exe"], []))
    assert _buttons(toaster.shown[1]) == ["Show in folder"]
    unmarked = hooks.WindowsDesktop(cfg, policy_with_root("inbox", root), toaster,
                                    has_motw=lambda p: False)
    unmarked.delivered(c, DeliveryResult(str(root / "report.pdf"), ["report.pdf"], []))
    assert _buttons(toaster.shown[2]) == ["Show in folder"]

    notice = claimed(mode="notify", kind="text", text="hi there", root=None)
    desktop.delivered(notice, None)
    assert _buttons(toaster.shown[3]) == ["Copy", "Open in Drop"]
    assert recent.read(path)[0].delivery == notice.delivery["id"] and len(recent.read(path)) == 3

    quiet = hooks.WindowsDesktop(cfg, policy_with_root("inbox", root), toaster, notifies=False,
                                 has_motw=lambda p: True)
    quiet.delivered(claimed(mode="notify", kind="text", text="x", root=None), None)
    assert len(toaster.shown) == 4 and len(recent.read(path)) == 4  # recorded, not shown


@pytest.fixture
def fake_sendto(monkeypatch):
    calls = []
    module = types.ModuleType("drop.desktop.sendto")
    module.refresh = lambda *args: calls.append(args)
    monkeypatch.setitem(sys.modules, "drop.desktop.sendto", module)
    # Once the real module has been imported, `from drop.desktop import sendto` finds it as the
    # package's attribute: that is replaced too.
    import drop.desktop

    monkeypatch.setattr(drop.desktop, "sendto", module, raising=False)
    return calls


def test_machines_skipped_without_install_manifest(tmp_path, fake_sendto):
    cfg = tmp_path / "cfg"
    device_id = new_id()
    save_config(cfg, ClientConfig("http://127.0.0.1:8761", device_id, "lark-dev"))
    run = object()
    desktop = hooks.WindowsDesktop(cfg, policy_with_root("inbox", tmp_path), FakeToaster(),
                                   run=run)
    devices = [{"id": new_id(), "name": "other", "kind": "machine"}]
    desktop.machines(devices)
    manifest = cfg / "desktop" / "installed.json"
    manifest.parent.mkdir(parents=True)
    for written in (b"{", b"[]", json.dumps({"send_to": False}).encode(),
                    json.dumps({"send_to": "true"}).encode()):
        manifest.write_bytes(written)
        desktop.machines(devices)
    assert fake_sendto == []
    manifest.write_text(json.dumps({"version": 1, "send_to": True}), encoding="utf-8")
    desktop.machines(devices)
    assert fake_sendto == [(devices, device_id, manifest, run)]


def test_agent_run_desktop_builds_windows_hooks(tmp_path, monkeypatch):
    """`drop agent run --desktop` on Windows (faked) builds `for_agent`'s hooks; the agent is a
    stand-in, so no delivery, toast or process happens."""
    from drop.cli import cmd_agent
    from drop.cli.main import main

    home, cfg = tmp_path / "home", tmp_path / "cfg"
    (home / "Drop").mkdir(parents=True)
    save_agent_config(cfg, {"inbox": "~/Drop"}, [], [])
    save_config(cfg, ClientConfig("http://127.0.0.1:8761", new_id(), "lark-dev"))
    FileTokenStore(cfg).set("drop_" + "a" * 43)
    built = {}

    class StandInAgent:
        stopped_by = None

        def __init__(self, *args, **kwargs):
            built.update(kwargs)

        def run(self, stop):
            return 0

        def stop_now_if_idle(self):
            pass

    def no_process(*args, **kwargs):
        raise AssertionError("no process may start")

    monkeypatch.setattr(cmd_agent, "sys", types.SimpleNamespace(platform="win32"))
    monkeypatch.setattr(cmd_agent, "Agent", StandInAgent)
    monkeypatch.setattr(subprocess, "Popen", no_process)
    environ = {"DROP_CONFIG_DIR": str(cfg), "DROP_TOKEN_STORE": "file", "HOME": str(home),
               "USERPROFILE": str(home), "SYSTEMROOT": "C:\\Windows"}
    out = io.StringIO()
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))) as http:
        code = main(["agent", "run", "--desktop", "--json"], http=http, environ=environ,
                    stdout=out, stderr=io.StringIO())
    assert code == 0, out.getvalue()
    desktop = built["hooks"]
    assert isinstance(desktop, hooks.WindowsDesktop) and desktop.notifies is True
    # On Windows CI the folder comes from GetSystemDirectoryW, in its own case.
    assert desktop.toaster.powershell.casefold() == \
        "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe".casefold()
    assert desktop.toaster.system_dir.casefold() == "C:\\Windows\\System32".casefold()
    assert desktop.config_dir == cfg


def test_delivered_still_toasts_when_the_record_fails(tmp_path, monkeypatch, caplog):
    root, cfg = tmp_path / "home", tmp_path / "cfg"
    root.mkdir()
    (root / "report.pdf").write_bytes(b"%PDF")

    def held(*args, **kwargs):
        raise PermissionError("held by a reader")

    monkeypatch.setattr(hooks.recent, "record", held)
    toaster = FakeToaster()
    desktop = hooks.WindowsDesktop(cfg, policy_with_root("inbox", root), toaster,
                                   has_motw=lambda p: True)
    caplog.set_level("INFO", logger="drop")
    desktop.delivered(claimed(title="secret title"),
                      DeliveryResult(str(root / "report.pdf"), ["report.pdf"], []))
    shown = ET.fromstring(toaster.shown[0])
    assert shown.get("launch") is None and _buttons(toaster.shown[0]) == []
    assert "PermissionError" in caplog.text and "secret" not in caplog.text


CLSID = "{0AFACED1-E828-11D1-9187-B532F1E9575D}"


def test_a_delivery_that_does_not_resolve_offers_only_open_in_drop(tmp_path):
    """Review M2: an arrival `resolve` refuses (here a `.{CLSID}` folder, which Explorer would
    open as a shell folder) gets neither Open nor Show in folder; its body click opens the item
    in Drop."""
    root, cfg = tmp_path / "home", tmp_path / "cfg"
    (root / f"x.{CLSID}").mkdir(parents=True)
    (root / f"x.{CLSID}" / "a.pdf").write_bytes(b"%PDF-1.7")
    toaster = FakeToaster()
    desktop = hooks.WindowsDesktop(cfg, policy_with_root("inbox", root), toaster,
                                   has_motw=lambda p: True)
    c = claimed(entries=[{"path": f"x.{CLSID}", "type": "dir", "size": 0}])
    desktop.delivered(c, DeliveryResult(str(root / f"x.{CLSID}"), [f"x.{CLSID}/a.pdf"], []))
    xml = toaster.shown[0]
    assert _buttons(xml) == [] and "nth-drop:show" not in xml and "nth-drop:open" not in xml
    assert ET.fromstring(xml).get("launch").startswith("nth-drop:item?d=" + c.delivery["id"])
