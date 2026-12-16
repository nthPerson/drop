"""`drop install` and `drop uninstall` (`drop.desktop.install`, `drop.cli.cmd_desktop`). Every
PowerShell, registry and process call goes to a fake (`install_helpers`); the folders are under
`tmp_path`."""

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from desktop_helpers import FakeSeams, FakeToaster, claimed
from install_helpers import (
    FakeRegistry,
    FakeRun,
    Machine,
    UndecodableRun,
    command_line_to_argv,
    devices,
    real_command_line_to_argv,
)

import drop.cli.main
import drop.desktop.__main__ as dropw
from drop.agent.files import agent_files
from drop.agent.lock import AgentLock
from drop.agent.status import write_status
from drop.cli import cmd_desktop
from drop.cli.errors import CliError
from drop.cli.main import main
from drop.desktop import actions, handle, install, recent, sendto, toast, win32

ARROW = "Drop \u2192 "


@pytest.fixture
def machine(tmp_path):
    return Machine(tmp_path)


@pytest.fixture
def drop_cli(monkeypatch):
    """`drop_cli(machine, *argv, platform="win32", names=())` runs `drop` in-process on a
    faked Windows, the server's device list holding machines called `names`."""

    def run(m: Machine, *argv, platform="win32", names=("thinkpad",)):
        monkeypatch.setattr(cmd_desktop, "_platform", lambda: platform)
        monkeypatch.setattr(cmd_desktop, "_seams", m.seams)
        listed = {"devices": devices(m, *names)}
        out = io.StringIO()
        with httpx.Client(transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json=listed))) as http:
            code = main([*argv, "--json"], http=http, environ=m.environ, stdout=out,
                        stderr=io.StringIO())
        return code, json.loads(out.getvalue())

    return run


def _manifest(m: Machine) -> dict:
    """The manifest as written: UTF-8 (`Drop \u2192 ...`), whatever the locale's encoding."""
    return json.loads(m.manifest.read_text(encoding="utf-8"))


def _cmd(*command, cfg):
    return subprocess.list2cmdline(["-P", "-m", "drop.desktop", *command, "--config-dir",
                                    str(cfg), "--token-store", "file"])


def test_plan_lists_every_shortcut_and_key(machine):
    layout = machine.layout()
    cfg = layout.config_dir
    the_plan = install.plan(layout, devices=devices(machine, "thinkpad", "Bad Name"),
                            self_id=machine.device_id, hotkey="CTRL+ALT+D", send_to=True)
    by_path = {Path(str(s.lnk)): s for s in the_plan.shortcuts}
    assert set(by_path) == {machine.startup / "Drop tray.lnk",
                            machine.programs / "Drop.lnk", machine.programs / "Drop clip.lnk",
                            machine.sendto / f"{ARROW}the feed.lnk",
                            machine.sendto / f"{ARROW}thinkpad.lnk"}
    assert the_plan.agent_lnk == machine.startup / "Drop agent.lnk"
    tray, feed = by_path[machine.startup / "Drop tray.lnk"], by_path[machine.programs / "Drop.lnk"]
    clip = by_path[machine.programs / "Drop clip.lnk"]
    assert tray.args == _cmd("tray", cfg=cfg) and feed.args == _cmd("feed", cfg=cfg)
    assert clip.args == _cmd("clip", cfg=cfg) and clip.hotkey == "CTRL+ALT+D"
    to_feed = by_path[machine.sendto / f"{ARROW}the feed.lnk"]
    to_pad = by_path[machine.sendto / f"{ARROW}thinkpad.lnk"]
    assert to_feed.args == _cmd("send", cfg=cfg) + " --feed --"
    assert to_pad.args == _cmd("send", cfg=cfg) + " --to thinkpad --"
    for spec in the_plan.shortcuts:
        assert Path(str(spec.target)) == machine.py / "pythonw.exe"
        assert spec.icon == f"{cfg / 'desktop' / 'drop.ico'},0"
        assert spec.workdir == str(machine.home) and spec.window_style == 7
        assert spec.hotkey is None or spec is clip
    regs = {(v.key, v.name): v.value for v in the_plan.registry}
    command = subprocess.list2cmdline([str(machine.py / "pythonw.exe"), "-P", "-m",
                                       "drop.desktop", "handle", "--config-dir", str(cfg),
                                       "--token-store", "file", "--"]) + ' "%1"'
    assert regs == {
        ("Software\\Classes\\nth-drop", ""): "URL:Drop",
        ("Software\\Classes\\nth-drop", "URL Protocol"): "",
        ("Software\\Classes\\nth-drop\\shell\\open\\command", ""): command,
        ("Software\\Classes\\AppUserModelId\\nth.Drop", "DisplayName"): "Drop",
        ("Software\\Classes\\AppUserModelId\\nth.Drop", "IconUri"): str(cfg / "desktop" / "drop.png"),
    }
    manifest = the_plan.manifest()
    assert set(manifest) == {"version", "shortcuts", "send_to", "hotkey", "registry",
                             "token_store"}
    assert manifest["shortcuts"] == [str(the_plan.agent_lnk), *map(str, by_path)]
    assert manifest["registry"] == ["HKCU\\Software\\Classes\\nth-drop",
                                    "HKCU\\Software\\Classes\\AppUserModelId\\nth.Drop"]
    no_send = install.plan(layout, devices=devices(machine, "thinkpad"),
                           self_id=machine.device_id, hotkey=None, send_to=False)
    assert not any(Path(str(s.lnk)).parent == machine.sendto for s in no_send.shortcuts)
    assert all(s.hotkey is None for s in no_send.shortcuts)


def test_protocol_command_ends_with_dashdash_quoted_percent1(tmp_path):
    m = Machine(tmp_path, config_name="my cfg")
    command = install.protocol_command(m.layout())
    assert command.endswith(' -- "%1"') and command.count("%1") == 1
    assert f'"{m.layout().config_dir}"' in command  # a space: quoted, one argument
    for bad in ("100%", "x%1y"):  # Windows would substitute into these
        bad_machine = Machine(tmp_path / bad, config_name=bad)
        with pytest.raises(CliError) as e:
            install.plan(bad_machine.layout(), devices=[], self_id="", hotkey=None,
                         send_to=False)
        assert (e.value.code, e.value.exit_code) == ("unsafe_path", 5)


def _split(line: str) -> list[str]:
    """`line` as Windows hands it to the program; on Windows also checked against Windows' own
    `CommandLineToArgvW`."""
    argv = command_line_to_argv(line)
    if sys.platform == "win32":
        assert argv == real_command_line_to_argv(line), line
    return argv


SPLITS = {r'"C:\p y\pythonw.exe" -P a': ["C:\\p y\\pythonw.exe", "-P", "a"],
          r'prog a\\\"b "c d" e\f': ["prog", 'a\\"b', "c d", "e\\f"],
          r'prog "a\\" b': ["prog", "a\\", "b"], r'prog "x\"': ["prog", 'x"'],
          r'prog "a""b"': ["prog", 'a"b'], r'prog "" x': ["prog", "", "x"],
          r'prog a"b c"d': ["prog", "ab cd"], "prog  a\t b ": ["prog", "a", "b"]}


def test_the_splitter_splits_as_windows_does():
    for line, expected in SPLITS.items():
        assert _split(line) == expected, line


def test_protocol_command_reaches_handle(tmp_path, monkeypatch):
    """Review M4: the registry's command with a URI for `%1`, split as Windows splits it, runs
    `dropw handle` with that URI intact after the command's own options (a configuration folder
    holding a space). A hostile URI never adds an option before `--`: it is refused (exit 1)."""
    m = Machine(tmp_path, config_name="my cfg")
    layout = m.layout()
    cfg = layout.config_dir
    arrival = recent.arrival_for(claimed(mode="notify", kind="link", root=None), None)
    recent.record(agent_files(cfg).recent, arrival)
    write_status(agent_files(cfg).status, web_url="https://drop.example.com")
    seams, got, real_run = FakeSeams(), [], handle.run
    monkeypatch.setattr(win32, "seams", lambda: seams)
    monkeypatch.setattr(handle, "run", lambda argv, **kw: got.append(list(argv))
                        or real_run(argv, **kw))
    command = install.protocol_command(layout)
    own = ["--config-dir", str(cfg), "--token-store", "file", "--"]

    def launch(uri: str) -> tuple[int, list[str]]:
        argv = _split(command.replace("%1", uri))  # Windows puts the URI in place of %1
        assert argv[:4] == [str(layout.target), "-P", "-m", "drop.desktop"]
        got.clear()
        return dropw.main(argv[4:], environ={}, platform="win32"), got[0]

    good = actions.uri("item", arrival.delivery, arrival.key)
    assert launch(good) == (0, [*own, good])
    assert seams.calls == [("shell_open", f"https://drop.example.com/#/item/{arrival.item}")]
    for uri in (good + " x", good + "%", good.replace("k=", "k=%1"), good + "&k=0",
                "nth-drop:feed %USERPROFILE%"):  # a space, `%`, `&`: intact, then refused
        assert launch(uri) == (1, [*own, uri]), uri
    for uri in (good + '" --config-dir "' + str(tmp_path / "evil"), good + "\\",
                'nth-drop:feed\\" --token-store file', good + '"'):  # a quote, a backslash
        code, argv = launch(uri)
        assert code == 1 and argv[:len(own)] == own, uri
    assert len(seams.calls) == 1


SENT_NAMES = ["100% & 'x'.txt", "-rf", "a b.txt", "\u00e9t\u00e9.txt"]


@pytest.mark.parametrize("to", [None, "thinkpad"])
def test_send_to_shortcut_reaches_drop_send(tmp_path, monkeypatch, to):
    """Review M4: a Send to shortcut's target and Arguments, then the chosen files as Explorer
    appends them (each quoted when it holds a space), split as Windows splits them: every file
    reaches `drop send` whole, after `--`, with the shortcut's configuration."""
    m = Machine(tmp_path, config_name="my cfg")
    layout = m.layout()
    spec = layout.send_spec(to)
    paths = [str(tmp_path / "picked" / name) for name in SENT_NAMES]
    line = " ".join([subprocess.list2cmdline([str(spec.target)]), spec.args,
                     subprocess.list2cmdline(paths)])
    sent = []

    def cli(argv, *, environ, stdin, stdout, stderr):
        sent.append((list(argv), environ["DROP_CONFIG_DIR"], environ["DROP_TOKEN_STORE"]))
        stdout.write(json.dumps({"ok": True}))
        return 0

    monkeypatch.setattr(drop.cli.main, "main", cli)
    monkeypatch.setattr(toast.Toaster, "for_windows", lambda env, config_dir: FakeToaster())
    argv = _split(line)
    assert argv[:4] == [str(layout.target), "-P", "-m", "drop.desktop"]
    assert dropw.main(argv[4:], environ={}, platform="win32") == 0
    target = ["--to", to] if to else []
    assert sent == [(["send", "--json", *target, "--", *paths], str(layout.config_dir), "file")]


def test_hotkey_parsed_and_normalised(machine, drop_cli):
    assert install.parse_hotkey("ctrl+alt+d") == "CTRL+ALT+D"
    assert install.parse_hotkey("Alt+Shift+f12") == "ALT+SHIFT+F12"
    assert install.parse_hotkey("ctrl+alt+shift+7") == "CTRL+ALT+SHIFT+7"
    code, out = drop_cli(machine, "install", "--hotkey", "ctrl+shift+9")
    assert code == 0, out
    assert out["hotkey"] == "CTRL+SHIFT+9"
    assert _manifest(machine)["hotkey"] == "CTRL+SHIFT+9"
    assert any("$s.Hotkey = 'CTRL+SHIFT+9'" in s for s in machine.run.scripts)
    code, out = drop_cli(machine, "install", "--no-hotkey")
    assert code == 0 and out["hotkey"] is None
    assert not any("Hotkey" in s for s in machine.run.scripts[-1:])


@pytest.mark.parametrize("keys", ["ctrl+d", "ctrl+alt+f13", "ctrl+alt+dd", "win+d", "",
                                  "ctrl+alt+d; calc", "ctrl+alt+d\n", "ctrl+alt+\u0434"])
def test_bad_hotkey_exit_1(machine, drop_cli, keys):
    code, out = drop_cli(machine, "install", "--hotkey", keys)
    assert (code, out["error"]["code"]) == (1, "usage")
    assert machine.events == [] and not machine.manifest.exists()


def test_install_off_windows_exit_5(machine, drop_cli):
    for command in ("install", "uninstall"):
        code, out = drop_cli(machine, command, platform="linux")
        assert (code, out["error"]["code"]) == (5, "windows_only")
        assert out["error"]["hint"] == "On Linux: drop agent service install"
    assert machine.events == [] and not machine.manifest.exists()


def test_install_needs_enrolment_and_agent_toml(tmp_path, drop_cli):
    bare = Machine(tmp_path / "a", enrolled=False)
    code, out = drop_cli(bare, "install")
    assert (code, out["error"]["code"]) == (3, "not_enrolled")
    no_toml = Machine(tmp_path / "b", agent_toml=False)
    code, out = drop_cli(no_toml, "install")
    assert (code, out["error"]["code"]) == (3, "agent_not_configured")
    assert bare.events == no_toml.events == [] and not no_toml.manifest.exists()


def test_install_writes_in_order_and_starts_the_agent_with_desktop(machine, drop_cli):
    code, out = drop_cli(machine, "install")
    assert code == 0, out
    kinds = [e[0] for e in machine.events]
    first_reg = kinds.index("reg")
    assert all(e == ("reg", True) for e in machine.events if e[0] == "reg")  # manifest first
    assert (machine.cfg / "desktop" / "drop.ico").read_bytes()[:4] == b"\0\0\1\0"
    assert (machine.cfg / "desktop" / "drop.png").read_bytes()[:4] == b"\x89PNG"
    agent_script, launch_agent = kinds.index("run", first_reg), \
        machine.events.index(("launch", ["drop.cli", "agent"]))
    assert machine.events[agent_script] == ("run", ["Drop agent.lnk"])
    assert "--desktop'" in machine.run.scripts[0]  # the 0.5.0 shortcut gains --desktop
    assert machine.launched[0][-1] == "--desktop"
    shortcuts = kinds.index("run", launch_agent)
    assert machine.events[shortcuts][1] == ["Drop tray.lnk", "Drop.lnk", "Drop clip.lnk",
                                            f"{ARROW}the feed.lnk", f"{ARROW}thinkpad.lnk"]
    assert machine.events[-1] == ("launch", ["drop.desktop", "tray"])
    assert machine.launched[-1][-4:] == ["--config-dir", str(machine.layout().config_dir),
                                         "--token-store", "file"]
    manifest = _manifest(machine)
    assert manifest["send_to"] is True and len(manifest["shortcuts"]) == 6
    assert all(Path(p).exists() for p in manifest["shortcuts"])


def test_install_leaves_a_running_tray_alone(machine, drop_cli):
    held = AgentLock(agent_files(machine.cfg).tray_lock)
    assert held.acquire()
    try:
        code, out = drop_cli(machine, "install")
    finally:
        held.release()
    assert code == 0 and out["tray_started"] is False
    assert ("launch", ["drop.desktop", "tray"]) not in machine.events


@pytest.mark.parametrize("failing", ["run", "reg"])
def test_manifest_written_before_failing_step(machine, drop_cli, failing):
    if failing == "run":
        machine.run.fail = True
    else:
        machine.reg.fail = True
    code, out = drop_cli(machine, "install")
    expected = "shortcut_failed" if failing == "run" else "registry_failed"
    assert (code, out["error"]["code"]) == (5, expected)
    assert out["error"]["hint"] == "Run drop install again; drop uninstall removes what was written."
    manifest = _manifest(machine)
    names = [Path(p).name for p in manifest["shortcuts"]]
    assert names == ["Drop agent.lnk", "Drop tray.lnk", "Drop.lnk", "Drop clip.lnk",
                     f"{ARROW}the feed.lnk", f"{ARROW}thinkpad.lnk"]
    assert manifest["send_to"] is True
    assert ("launch", ["drop.desktop", "tray"]) not in machine.events


def test_install_again_follows_a_moved_python_and_drops_stale_shortcuts(machine, drop_cli,
                                                                         tmp_path):
    """The registry and the shortcuts name the tool's Python, which can move: running
    `drop install` again rewrites them, and what it no longer writes is removed."""
    assert drop_cli(machine, "install", names=("thinkpad", "old-box"))[0] == 0
    moved = tmp_path / "tool2" / "Scripts"
    moved.mkdir(parents=True)
    for name in ("python.exe", "pythonw.exe"):
        (moved / name).touch()
    machine.py = moved
    code, out = drop_cli(machine, "install", "--no-send-to")
    assert code == 0, out
    command = machine.reg.values[("Software\\Classes\\nth-drop\\shell\\open\\command", "")]
    assert command.startswith(subprocess.list2cmdline([str(moved / "pythonw.exe")]))
    assert str(moved / "pythonw.exe") in machine.run.scripts[-1]
    assert machine.launched[-2][0] == str(moved / "pythonw.exe")  # the agent, then the tray
    assert not any(machine.sendto.iterdir())  # Send to removed with --no-send-to
    manifest = _manifest(machine)
    assert manifest["send_to"] is False and len(manifest["shortcuts"]) == 4
    assert len(set(manifest["shortcuts"])) == 4
    assert all(Path(p).exists() for p in manifest["shortcuts"])  # what it keeps stays


def test_uninstall_removes_only_recorded(machine, drop_cli):
    assert drop_cli(machine, "install")[0] == 0
    hand_made = machine.sendto / f"{ARROW}x.lnk"
    hand_made.write_bytes(b"mine")
    other = machine.programs / "Notes.lnk"
    other.write_bytes(b"mine")
    recent = agent_files(machine.cfg).recent
    recent.write_text("[]", encoding="utf-8")
    code, out = drop_cli(machine, "uninstall")
    assert code == 0, out
    assert hand_made.read_bytes() == b"mine" and other.read_bytes() == b"mine"
    assert sorted(p.name for p in machine.sendto.iterdir()) == [f"{ARROW}x.lnk"]
    assert not any(machine.startup.iterdir())
    assert machine.reg.values == {} and machine.reg.deleted == list(install.REGISTRY_KEYS)
    assert not (machine.cfg / "desktop").exists()
    for kept in ("config.json", "token", "agent.toml"):
        assert any(p.name == kept for p in machine.cfg.iterdir()), kept
    assert recent.exists()
    assert drop_cli(machine, "uninstall")[0] == 0  # again: nothing left, still fine


def test_a_hanging_powershell_is_shortcut_failed(machine, drop_cli):
    """Task 4 re-review: `drop install`'s shortcuts PowerShell gets `SHORTCUT_TIMEOUT_S`; a
    timeout is `shortcut_failed`, and the manifest's lock is free afterwards."""
    timeouts = []

    def hang(argv, **kw):
        timeouts.append(kw.get("timeout"))
        if len(timeouts) == 1:  # the agent's own shortcut (`StartupService`) is written
            return machine.run(argv, **kw)
        raise subprocess.TimeoutExpired(argv, kw.get("timeout"))

    machine.seams = lambda: install.Seams(run=hang, reg=machine.reg, launch=machine.launch,
                                          post_close=machine.post_close, python=machine.python,
                                          sleep=lambda s: None)
    code, out = drop_cli(machine, "install")
    assert (code, out["error"]["code"]) == (5, "shortcut_failed")
    assert timeouts[1:] == [install.SHORTCUT_TIMEOUT_S]
    lock = AgentLock(machine.cfg / "desktop" / install.MANIFEST_LOCK)
    assert lock.acquire()
    lock.release()


def test_uninstall_removes_the_manifest_lock_and_a_later_refresh_keeps_it_gone(machine,
                                                                               drop_cli):
    """Task 4 re-review: `desktop/installed.lock` goes with the folder, and an agent's refresh
    after the uninstall (the manifest gone) does not make the folder again."""
    assert drop_cli(machine, "install")[0] == 0
    lock = machine.cfg / "desktop" / install.MANIFEST_LOCK
    assert lock.exists()
    assert drop_cli(machine, "uninstall")[0] == 0
    assert not lock.exists() and not lock.parent.exists()
    assert sendto.refresh(devices(machine, "desk"), machine.device_id, machine.manifest,
                          FakeRun(), environ=machine.environ, python=machine.python) is True
    assert not lock.parent.exists()


def test_uninstall_closes_tray_then_agent(machine):
    order = []

    class Service:
        def uninstall(self):
            order.append("agent")
            return {"service": "startup", "detail": "removed"}

    seams = machine.seams()
    seams.post_close = lambda cls: order.append(("post_close", cls)) or True
    seams.reg = FakeRegistry(order)
    install.uninstall(machine.cfg, machine.environ, seams, service=Service())
    assert order[:2] == [("post_close", "NthDropTray"), "agent"]
    held = AgentLock(agent_files(machine.cfg).tray_lock)
    assert held.acquire()
    order.clear()
    try:
        with pytest.raises(CliError) as e:
            install.uninstall(machine.cfg, machine.environ, seams, service=Service(),
                              tray_wait_s=0.2)
    finally:
        held.release()
    assert (e.value.code, e.value.exit_code) == ("still_running", 5)
    assert order == [("post_close", "NthDropTray")]  # the agent and the files untouched


def test_uninstall_ignores_manifest_paths_outside_known_folders(machine, tmp_path):
    layout = machine.layout()
    for folder in (machine.startup, machine.programs, machine.sendto, machine.sendto / "sub"):
        folder.mkdir(parents=True, exist_ok=True)
    victims = [machine.home / "important.lnk", machine.sendto / "sub" / "deep.lnk",
               machine.sendto / "notes.txt", machine.appdata / "x.lnk"]
    for victim in victims:
        victim.write_bytes(b"keep")
    ours = machine.sendto / f"{ARROW}thinkpad.lnk"
    ours.write_bytes(b"lnk")
    machine.manifest.parent.mkdir(parents=True)
    machine.manifest.write_text(json.dumps({
        "version": 1, "send_to": True, "hotkey": None,
        "shortcuts": [*map(str, victims), str(machine.sendto / ".." / "Roaming" / "x.lnk"),
                      f"{machine.sendto}{os.sep}..{os.sep}..{os.sep}x.lnk", "x.lnk",
                      str(machine.sendto / "a:b.lnk"), 42, None, str(ours)],
        "registry": ["HKCU\\Software\\Microsoft", "HKLM\\Software"]}), encoding="utf-8")
    seams = machine.seams()
    seams.post_close = lambda cls: False
    install.uninstall(machine.cfg, machine.environ, seams)
    assert all(v.read_bytes() == b"keep" for v in victims)
    assert not ours.exists()
    assert machine.reg.deleted == ["Software\\Classes\\nth-drop",
                                   "Software\\Classes\\AppUserModelId\\nth.Drop"]
    assert layout.known(str(ours)) == ours and layout.known(str(ours) + ".txt") is None


def test_uninstall_leaves_a_linked_desktop_dir(machine, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "precious.txt").write_text("keep", encoding="utf-8")
    try:
        os.symlink(elsewhere, machine.cfg / "desktop", target_is_directory=True)
    except OSError:
        pytest.skip("cannot create a directory link here")
    seams = machine.seams()
    install.uninstall(machine.cfg, machine.environ, seams)
    assert (elsewhere / "precious.txt").read_text(encoding="utf-8") == "keep"
    assert (machine.cfg / "desktop").is_symlink()


def test_install_refuses_a_linked_desktop_dir(machine, drop_cli, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    try:
        os.symlink(elsewhere, machine.cfg / "desktop", target_is_directory=True)
    except OSError:
        pytest.skip("cannot create a directory link here")
    code, out = drop_cli(machine, "install")
    assert (code, out["error"]["code"]) == (5, "unsafe_path")
    assert not any(elsewhere.iterdir()) and machine.events == []


def test_the_real_seams_are_built_lazily():
    seams = cmd_desktop._seams()
    assert seams.run is subprocess.run and isinstance(seams.reg, install.WinRegistry)


# --- fix round 1 -------------------------------------------------------------------------------


def test_a_refresh_during_install_is_kept(machine, drop_cli):
    """Important 1: the agent `drop install` starts refreshes Send to while install still runs
    (install's own device list empty). What that refresh records survives install's last write,
    so a later refresh and `drop uninstall` still manage it."""
    desk = machine.sendto / f"{ARROW}desk.lnk"

    def refresh(*names):
        return sendto.refresh(devices(machine, *names), machine.device_id, machine.manifest,
                              FakeRun(), environ=machine.environ, python=machine.python)

    machine.on_agent_start = lambda: refresh("desk")
    code, out = drop_cli(machine, "install", names=())
    assert code == 0, out
    recorded = _manifest(machine)["shortcuts"]
    assert str(desk) in recorded and desk.exists()
    assert refresh() is True and not desk.exists()  # desk retired: removed
    assert refresh("desk") is True and desk.exists()
    # Installed again, its device list still empty: the refresh keeps desk, install leaves it.
    assert drop_cli(machine, "install", names=())[0] == 0
    assert desk.exists() and str(desk) in _manifest(machine)["shortcuts"]
    assert drop_cli(machine, "uninstall")[0] == 0
    assert not desk.exists() and not any(machine.sendto.iterdir())


@pytest.mark.parametrize("step", ["uninstall", "reinstall"])
def test_only_drops_own_names_are_deleted(machine, drop_cli, step):
    """Minor 1: a recorded `.lnk` in Drop's folders is deleted only under one of Drop's own
    names, each in its own folder."""
    for folder in (machine.startup, machine.programs, machine.sendto):
        folder.mkdir(parents=True, exist_ok=True)
    foreign = [machine.startup / "OneDrive.lnk", machine.startup / "Drop.lnk",
               machine.programs / "Other.lnk", machine.programs / "Drop tray.lnk",
               machine.sendto / "Drop tray.lnk", machine.sendto / f"{ARROW}Bad Name.lnk",
               machine.sendto / f"{ARROW}-x.lnk", machine.sendto / "Mail recipient.lnk"]
    for path in foreign:
        path.write_bytes(b"keep")
    machine.manifest.parent.mkdir(parents=True)
    machine.manifest.write_text(json.dumps({"version": 1, "send_to": True, "hotkey": None,
                                            "shortcuts": [str(p) for p in foreign]}),
                                encoding="utf-8")
    code, out = drop_cli(machine, step if step == "uninstall" else "install")
    assert code == 0, out
    assert all(p.read_bytes() == b"keep" for p in foreign)
    assert install.Layout.known(machine.layout(), str(machine.sendto / f"{ARROW}desk.lnk"))


def test_install_leaves_a_hand_made_send_to_shortcut(machine, drop_cli):
    """Minor 2: as refresh does, install neither writes over nor records a `Drop -> <machine>`
    shortcut the manifest does not list; one an earlier (failed) install recorded is replaced."""
    machine.sendto.mkdir(parents=True)
    hand_made = machine.sendto / f"{ARROW}thinkpad.lnk"
    hand_made.write_bytes(b"mine")
    earlier = machine.sendto / f"{ARROW}desk.lnk"
    earlier.write_bytes(b"half")
    machine.manifest.parent.mkdir(parents=True)
    machine.manifest.write_text(json.dumps({"version": 1, "send_to": True,
                                            "shortcuts": [str(earlier)]}), encoding="utf-8")
    code, out = drop_cli(machine, "install", names=("thinkpad", "desk"))
    assert code == 0, out
    assert hand_made.read_bytes() == b"mine" and earlier.read_bytes() == b"lnk"
    recorded = _manifest(machine)["shortcuts"]
    assert str(hand_made) not in recorded and str(earlier) in recorded
    assert drop_cli(machine, "uninstall")[0] == 0
    assert hand_made.read_bytes() == b"mine" and not earlier.exists()


@pytest.mark.parametrize("fail_from", [0, 1])  # the agent's shortcut, then the others
def test_powershell_output_that_does_not_decode_is_shortcut_failed(machine, drop_cli, fail_from):
    """Minor 3: PowerShell writes its errors in the OEM code page; they never crash install."""
    machine.run = UndecodableRun(machine.events, fail_from=fail_from)
    code, out = drop_cli(machine, "install")
    assert (code, out["error"]["code"]) == (5, "shortcut_failed")
    assert install.write_shortcuts(UndecodableRun(), "ps", "sys",
                                   [machine.layout().send_spec(None)]) is False


def test_cleanup_compares_paths_as_windows_does(machine, drop_cli, monkeypatch):
    """Minor 4: an earlier install that spelled the folders in another case recorded the same
    files: the cleanup never deletes what this install has just written."""
    assert drop_cli(machine, "install")[0] == 0
    recorded = _manifest(machine)["shortcuts"]
    manifest = _manifest(machine)
    manifest["shortcuts"] = [p.upper() if os.sep == "\\" else p.swapcase() for p in recorded]
    machine.manifest.write_text(json.dumps(manifest), encoding="utf-8")
    unlinked = []
    real_unlink = Path.unlink
    monkeypatch.setattr(Path, "unlink", lambda self, *a, **k: unlinked.append(str(self))
                        or real_unlink(self, *a, **k))
    assert drop_cli(machine, "install")[0] == 0
    assert [p for p in unlinked if p.casefold().endswith(".lnk")] == []
    assert all(Path(p).exists() for p in recorded)


# --- 0.6.1: shortcuts saved under a plain name, then moved -----------------------------------


def _leftover(folder: Path, n: int) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"drop-saving-{n:08x}.lnk"
    path.write_bytes(b"half")
    return path


def test_leftover_saving_shortcuts_are_removed_and_never_recorded(machine, drop_cli):
    """A run that died between saving and moving leaves `drop-saving-<hex>.lnk` behind: install
    and uninstall remove it from Drop's three folders (nowhere else), and it is never recorded."""
    from drop.agent.service import SAVING_LNK

    left = [_leftover(f, n) for n, f in enumerate((machine.startup, machine.programs,
                                                   machine.sendto))]
    elsewhere = _leftover(machine.home, 9)
    lookalike = machine.sendto / "drop-saving-notahex.lnk"
    lookalike.write_bytes(b"keep")
    code, out = drop_cli(machine, "install")
    assert code == 0, out
    assert not any(p.exists() for p in left) and elsewhere.exists() and lookalike.exists()
    recorded = json.loads(machine.manifest.read_text())["shortcuts"]
    assert not any(SAVING_LNK.fullmatch(Path(p).name) for p in recorded)
    assert all(SAVING_LNK.fullmatch(Path(p).name) for s in machine.run.scripts
               for p in __import__("install_helpers").saved_by(s))
    left = [_leftover(f, n) for n, f in enumerate((machine.startup, machine.programs,
                                                   machine.sendto))]
    assert drop_cli(machine, "uninstall")[0] == 0
    assert not any(p.exists() for p in left) and elsewhere.exists() and lookalike.exists()
