"""`drop.desktop.tray`: the view, the menu and its commands, with the Win32 loop a fake."""

import json
import logging
import os
from datetime import UTC, datetime
from itertools import product

import pytest
from desktop_helpers import FakeSeams, make_arrival, policy_with_root

from drop.agent.files import agent_files
from drop.agent.lock import AgentLock
from drop.desktop import recent, tray

NOW = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)
FRESH = "2026-12-15T09:59:50Z"
STALE = "2026-12-15T09:58:00Z"  # 120 s: older than HEARTBEAT_FRESH_S
WEB = "https://drop.example.com"
BIDI = chr(0x202E)  # RIGHT-TO-LEFT OVERRIDE, written by number so no tool turns it raw


def status(**changes):
    return {"heartbeat_at": FRESH, "connected": True, "last_error": None, "paused": False,
            "web_url": WEB, **changes}


STOPPED = "Drop: agent stopped"


@pytest.mark.parametrize("state,running,flag,icon,tooltip", [
    (status(), True, False, "online", "Drop: online"),
    (status(connected=False, last_error="unreachable"), True, False, "offline",
     "Drop: offline, retrying"),
    (status(connected=False, paused=True), True, True, "paused", "Drop: paused, deliveries wait"),
    (status(), True, True, "paused", "Drop: paused, deliveries wait"),  # the flag, at once
    (status(), False, False, "stopped", STOPPED),  # the lock is free
    (status(heartbeat_at=STALE), True, False, "stopped", STOPPED),
    (status(heartbeat_at=None), True, False, "stopped", STOPPED),
    (None, False, False, "stopped", STOPPED),
    (status(), False, True, "stopped", STOPPED),  # stopped wins over paused
    (status(last_error="bad_token"), False, False, "stopped",
     f"{STOPPED}. {tray.STOPPED_BECAUSE['bad_token']}"),
    (status(last_error="client_too_old"), False, False, "stopped",
     f"{STOPPED}. {tray.STOPPED_BECAUSE['client_too_old']}"),
    (status(last_error="server_too_old", heartbeat_at=STALE), True, False, "stopped",
     f"{STOPPED}. {tray.STOPPED_BECAUSE['server_too_old']}"),
    (status(last_error="server_error"), False, False, "stopped", STOPPED),
    (status(last_error="bad_token"), True, False, "online", "Drop: online"),
])
def test_view_states(state, running, flag, icon, tooltip):
    view = tray.view(state, running, flag, NOW)
    assert (view.icon, view.tooltip) == (icon, tooltip)
    assert view.paused is flag
    assert view.icon in tray.ICONS


def test_tooltip_at_most_127():
    errors = [None, "bad_token", "client_too_old", "server_too_old", "x" * 40, ["bad_token"],
              {"a": 1}, 7]
    beats = [FRESH, STALE, None, "not a time", 12, ["x"]]
    statuses = [None, {}, [], "text"] + [
        status(last_error=e, heartbeat_at=b, connected=c)
        for e, b, c in product(errors, beats, [True, False, "yes"])]
    for state, running, flag in product(statuses, [True, False], [True, False]):
        view = tray.view(state, running, flag, NOW)
        assert 0 < len(view.tooltip) <= 127 and view.icon in tray.ICONS
    for sentence in tray.STOPPED_BECAUSE.values():
        assert len(f"{STOPPED}. {sentence}") <= 127


def test_menu_text_doubles_ampersand_and_strips_bidi():
    hostile = f"Q&A {BIDI}fdp.exe{chr(0x2066)}\tx{chr(0x85)}\r\ny{chr(0)}{chr(0x1b)}[2J"
    assert tray.menu_text(hostile) == "Q&&A fdp.exe x  y[2J"
    long = "&" * 10_000
    text = tray.menu_text(long)
    assert text == "&&" * 59 + chr(0x2026)  # cut at 60 shown characters, then doubled
    assert tray.menu_text("a" * 60) == "a" * 60
    assert tray.menu_text(None) == ""
    # Feed text reaches the menu only through menu_text.
    arrival = make_arrival(label=f"Tom & Jerry {BIDI}gnp.exe")
    entries = tray.menu(tray.view(status(), True, False, NOW), [arrival], True)
    child = entries[1].children[0]
    assert child.text == "Tom && Jerry gnp.exe" and child.id == f"arrival:{arrival.delivery}"


def ids(entries):
    return [e.id for e in entries]


def test_menu_order():
    stopped = tray.menu(tray.view(None, False, False, NOW), [], True)
    assert ids(stopped) == ["state", "recent", "open_feed", "open_inbox", "pause", "start",
                            "settings", "quit"]
    assert stopped[0].text == STOPPED and not stopped[0].enabled
    assert [e.text for e in stopped[1:]] == ["Recent arrivals", "Open feed", "Open inbox",
                                             "Pause receiving", "Start agent", "Settings",
                                             "Quit tray"]
    assert not stopped[1].enabled and stopped[1].children == ()  # no arrivals yet
    paused = tray.menu(tray.view(status(), True, True, NOW), [make_arrival()], False)
    assert ids(paused) == ["state", "recent", "open_feed", "open_inbox", "resume", "settings",
                           "quit"]
    assert paused[4].text == "Resume receiving"
    # No web address yet: the web entries are there, greyed.
    assert not paused[2].enabled and not paused[5].enabled and paused[3].enabled
    # A stopped agent with the flag set still offers Resume.
    assert "resume" in ids(tray.menu(tray.view(None, False, True, NOW), [], True))


def test_recent_capped_at_10():
    arrivals = [make_arrival(label=f"n{i}") for i in range(15)]
    notice = make_arrival(mode="notify", root=None, kind="text", placed=())
    recent_entry = tray.menu(tray.view(status(), True, False, NOW), arrivals, True)[1]
    assert recent_entry.enabled
    assert [c.text for c in recent_entry.children] == [f"n{i}" for i in range(10)]
    # A notice opens the web page: greyed while there is no web address.
    [child] = tray.menu(tray.view(status(), True, False, NOW), [notice], False)[1].children
    assert not child.enabled


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        return {"active": True}


def context(tmp_path, *, policy=None, state=None):
    cfg = tmp_path / "cfg"
    files = agent_files(cfg)
    files.folder.mkdir(parents=True, exist_ok=True)
    if state is not None:
        files.status.write_text(json.dumps(state), encoding="utf-8")
    inbox = tmp_path / "inbox"
    inbox.mkdir(exist_ok=True)
    policy = policy_with_root("inbox", inbox) if policy is None else policy
    start = Recorder()
    ctx = tray.Context(config_dir=cfg, environ={}, seams=FakeSeams(), start_agent=start,
                       load_policy=lambda: policy)
    return ctx, files, start


def test_pause_entry_writes_flag_and_resume_removes(tmp_path):
    ctx, files, _ = context(tmp_path)
    assert tray.command("pause", ctx) is True
    assert files.paused.is_file()
    assert tray.command("pause", ctx) is True and files.paused.is_file()  # twice is fine
    assert tray.command("resume", ctx) is True
    assert not files.paused.exists()
    assert tray.command("resume", ctx) is True  # nothing to remove


def test_quit_leaves_agent_alone(tmp_path):
    ctx, files, start = context(tmp_path, state=status())
    before = sorted(os.listdir(files.folder)), files.status.read_bytes()
    assert tray.command("quit", ctx) is False
    assert (sorted(os.listdir(files.folder)), files.status.read_bytes()) == before
    assert start.calls == [] and ctx.seams.calls == []


def test_start_runs_startup_service_and_errors_are_logged_by_code(tmp_path, caplog):
    from drop.cli.errors import CliError

    ctx, _, start = context(tmp_path)
    assert tray.command("start", ctx) is True and start.calls == [()]

    def refuse():
        raise CliError("no_service", "secret words", exit_code=5)

    caplog.set_level(logging.INFO, logger="drop")
    ctx = tray.Context(config_dir=ctx.config_dir, environ={}, seams=FakeSeams(),
                       start_agent=refuse, load_policy=ctx.load_policy)
    assert tray.command("start", ctx) is True
    assert "no_service" in caplog.text and "secret" not in caplog.text


def test_second_tray_exits_0_when_locked(tmp_path):
    cfg = tmp_path / "cfg"
    held = AgentLock(agent_files(cfg).tray_lock)
    assert held.acquire()
    loops = []
    try:
        assert tray.run(["--config-dir", str(cfg)], environ={}, seams=FakeSeams(),
                        loop=loops.append) == 0
        assert loops == []
    finally:
        held.release()
    # Free: the loop runs with a tray for that folder, and the lock is let go afterwards.
    assert tray.run(["--config-dir", str(cfg)], environ={}, seams=FakeSeams(),
                    loop=lambda t: loops.append(t) or 0) == 0
    assert len(loops) == 1 and loops[0].ctx.config_dir == cfg.absolute()
    assert AgentLock(agent_files(cfg).tray_lock).acquire()


def test_run_refuses_other_arguments(tmp_path):
    loops = []
    assert tray.run(["--config-dir", str(tmp_path), "extra"], environ={}, loop=loops.append) == 1
    assert tray.run(["--bogus"], environ={}, loop=loops.append) == 1
    assert loops == []


def test_open_inbox_refuses_link(tmp_path):
    ctx, _, _ = context(tmp_path)
    assert tray.command("open_inbox", ctx) is True
    assert ctx.seams.calls == [("open_folder", tmp_path / "inbox")]  # never shell_open
    real = tmp_path / "elsewhere"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("cannot make a symbolic link here")
    ctx, _, _ = context(tmp_path, policy=policy_with_root("inbox", link))
    assert tray.command("open_inbox", ctx) is True and ctx.seams.calls == []
    # Not a folder, or no inbox at all: nothing either.
    afile = tmp_path / "afile"
    afile.write_text("x")
    for policy in (policy_with_root("inbox", afile), policy_with_root("docs", real)):
        ctx, _, _ = context(tmp_path, policy=policy)
        assert tray.command("open_inbox", ctx) is True and ctx.seams.calls == []


def test_arrival_shows_in_folder_or_opens_its_page(tmp_path):
    ctx, files, _ = context(tmp_path, state=status())
    (tmp_path / "inbox" / "report.pdf").write_bytes(b"%PDF")
    placed = make_arrival()
    notice = make_arrival(mode="notify", root=None, kind="text", placed=())
    gone = make_arrival(placed=("missing.pdf",))
    for a in (gone, notice, placed):
        recent.record(files.recent, a)
    assert tray.command(f"arrival:{placed.delivery}", ctx) is True
    assert tray.command(f"arrival:{notice.delivery}", ctx) is True
    assert tray.command(f"arrival:{gone.delivery}", ctx) is True  # no longer there: nothing
    assert tray.command("arrival:01ARZ3NDEKTSV4RRFFQ69G5FAV", ctx) is True  # unknown: nothing
    assert ctx.seams.calls == [
        ("show_in_folder", (tmp_path / "inbox" / "report.pdf").resolve()),
        ("shell_open", f"{WEB}/#/item/{notice.item}")]


def test_web_entries_need_a_checked_web_url(tmp_path):
    ctx, _, _ = context(tmp_path, state=status())
    assert tray.command("open_feed", ctx) and tray.command("settings", ctx)
    assert ctx.seams.calls == [("shell_open", f"{WEB}/#/"), ("shell_open", f"{WEB}/#/settings")]
    for bad in (None, "javascript:alert(1)", "https://drop.example.com/x\"y", 5):
        ctx, _, _ = context(tmp_path / str(abs(hash(str(bad)))), state=status(web_url=bad))
        assert tray.command("open_feed", ctx) is True and ctx.seams.calls == []


def test_unknown_entry_does_nothing(tmp_path):
    ctx, files, start = context(tmp_path)
    assert tray.command("rm -rf", ctx) is True
    assert ctx.seams.calls == [] and start.calls == [] and not files.paused.exists()


def test_agent_running_probes_the_lock_only_for_a_live_run(tmp_path):
    files = agent_files(tmp_path)
    # A run that ended, or a stale heartbeat: no probe, and no lock file is made.
    assert not tray.agent_running(files, status(stopped_at=FRESH), NOW)
    assert not tray.agent_running(files, status(heartbeat_at=STALE), NOW)
    assert not tray.agent_running(files, None, NOW)
    assert not files.lock.exists()
    assert not tray.agent_running(files, status(), NOW)  # fresh, but nothing holds the lock
    held = AgentLock(files.lock)
    assert held.acquire()
    try:
        assert tray.agent_running(files, status(), NOW)
    finally:
        held.release()


def test_tray_refresh_and_menu_read_the_agent_files(tmp_path):
    ctx, files, _ = context(tmp_path, state=status(connected=False))
    held = AgentLock(files.lock)
    assert held.acquire()
    try:
        t = tray.Tray(ctx, clock=lambda: NOW)
        assert t.refresh().icon == "offline"
        files.paused.write_text("x")
        assert t.refresh().icon == "paused"
        recent.record(files.recent, make_arrival(label="a&b"))
        entries = t.menu()
        assert ids(entries)[4] == "resume" and entries[1].children[0].text == "a&&b"
        assert entries[2].enabled  # the status has a web address
    finally:
        held.release()
    assert t.refresh().icon == "stopped"
    assert "start" in ids(t.menu())


def test_open_inbox_uses_open_folder_never_shell_open(tmp_path):
    ctx, _, _ = context(tmp_path)
    assert tray.command("open_inbox", ctx) is True
    assert [c[0] for c in ctx.seams.calls] == ["open_folder"]
    # An inbox with a shell-folder name on any segment of its path is refused.
    for name in ("x.{645FF040-5081-101B-9F08-00AA002F954E}", "a.{clsid}"):
        shell = tmp_path / name / "inbox"
        shell.mkdir(parents=True)
        ctx, _, _ = context(tmp_path, policy=policy_with_root("inbox", shell))
        assert tray.command("open_inbox", ctx) is True and ctx.seams.calls == []
        ctx, _, _ = context(tmp_path, policy=policy_with_root("inbox", tmp_path / name))
        assert tray.command("open_inbox", ctx) is True and ctx.seams.calls == []


def test_tray_shell_open_goes_through_the_handler_gate(tmp_path, monkeypatch):
    for bad in ("ftp://drop.example.com", "file:///C:/Windows", "drop.example.com"):
        ctx, _, _ = context(tmp_path / bad.replace(":", "_").replace("/", "_"),
                            state=status(web_url=bad))
        assert tray.command("open_feed", ctx) is True and ctx.seams.calls == []
    # The gate itself decides: what it refuses is not opened, even a checked https address.
    seen = []
    monkeypatch.setattr(tray.actions, "may_shell_open", lambda target: seen.append(target))
    ctx, _, _ = context(tmp_path / "gated", state=status())
    assert tray.command("settings", ctx) is True and tray.command("open_feed", ctx) is True
    assert ctx.seams.calls == [] and seen == [f"{WEB}/#/settings", f"{WEB}/#/"]
