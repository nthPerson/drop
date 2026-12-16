"""Explorer's Send to shortcuts (`drop.desktop.sendto`): which machines get one, and the agent's
refresh as the machine list changes. PowerShell is `install_helpers.FakeRun`."""

import json
import os
import subprocess
import time

from install_helpers import FakeRun, Machine, created_by, devices

from drop.agent.lock import AgentLock
from drop.common.ids import new_id
from drop.desktop import install, sendto

ARROW = "Drop \u2192 "


def _installed(m: Machine, *names: str, others=()) -> list[str]:
    """A manifest as `drop install` leaves it, with Send to shortcuts for `names` (and the
    feed), their files present."""
    m.sendto.mkdir(parents=True, exist_ok=True)
    paths = [str(m.sendto / f"{ARROW}the feed.lnk"),
             *(str(m.sendto / f"{ARROW}{n}.lnk") for n in names)]
    for path in paths:
        with open(path, "wb") as fh:
            fh.write(b"lnk")
    m.manifest.parent.mkdir(parents=True, exist_ok=True)
    m.manifest.write_text(json.dumps({"version": 1, "send_to": True, "hotkey": None,
                                      "shortcuts": [*others, *paths], "registry": [],
                                      "token_store": "file"}), encoding="utf-8")
    return paths


def _refresh(m: Machine, listed: list[dict], run) -> bool:
    return sendto.refresh(listed, m.device_id, m.manifest, run, environ=m.environ,
                          python=m.python)


def test_wanted_skips_self_and_bad_names_and_caps_32(tmp_path):
    m = Machine(tmp_path)
    bad = ["Bad Name", "UPPER", "-lead", "trail-", "a" * 64, "a/b", "..", "x.y", "", "\u0430bc",
           "thin\u202ekpad", "con\u0000"]
    listed = [*devices(m, "ok-1", *bad, "ok-1"),
              {"id": new_id(), "name": "browser-pc", "kind": "browser"},
              {"id": new_id(), "name": 7, "kind": "machine"}, "not a device",
              {"id": m.device_id, "name": "renamed-self", "kind": "machine"},
              *({"id": new_id(), "name": f"m{n:02}", "kind": "machine"} for n in range(40))]
    want = sendto.wanted(listed, m.device_id, m.layout())
    names = list(want)
    assert names[0] == f"{ARROW}the feed.lnk" and names[1] == f"{ARROW}ok-1.lnk"
    assert len(names) == 1 + 32 and names[-1] == f"{ARROW}m30.lnk"
    assert not any("lark-dev" in n or "self" in n or "phone" in n or "browser" in n
                   for n in names)
    for name, spec in want.items():
        assert os.path.dirname(str(spec.lnk)) == str(m.sendto) and spec.lnk.name == name
    assert want[f"{ARROW}ok-1.lnk"].args.endswith(" --to ok-1 --")
    assert sendto.machine_names(devices(m), m.device_id) == []


def test_refresh_noop_when_unchanged(tmp_path):
    m = Machine(tmp_path)
    _installed(m, "thinkpad")
    before = m.manifest.read_bytes()

    def run(*args, **kwargs):
        raise AssertionError("nothing to write")

    assert _refresh(m, devices(m, "thinkpad", "Not Valid"), run) is True
    assert m.manifest.read_bytes() == before
    without = json.loads(before)
    without["send_to"] = False
    m.manifest.write_text(json.dumps(without), encoding="utf-8")
    assert _refresh(m, devices(m, "thinkpad", "new-box"), run) is True  # not installed: nothing


def test_refresh_writes_added_removes_gone(tmp_path):
    m = Machine(tmp_path)
    tray = str(m.startup / "Drop tray.lnk")
    elsewhere = m.home / f"{ARROW}old-box.lnk"  # recorded, but not in SendTo: never deleted
    elsewhere.write_bytes(b"keep")
    _installed(m, "thinkpad", "old-box", others=[tray, str(elsewhere)])
    hand_made = m.sendto / f"{ARROW}hand.lnk"
    hand_made.write_bytes(b"mine")
    os.remove(m.sendto / f"{ARROW}the feed.lnk")  # deleted by hand: written again
    run = FakeRun()
    assert _refresh(m, devices(m, "thinkpad", "new-box", "hand"), run) is True
    assert not (m.sendto / f"{ARROW}old-box.lnk").exists()
    assert hand_made.read_bytes() == b"mine" and elsewhere.read_bytes() == b"keep"
    assert len(run.scripts) == 1
    assert sorted(os.path.basename(p) for p in created_by(run.scripts[0])) == sorted(
        [f"{ARROW}new-box.lnk", f"{ARROW}the feed.lnk"])  # hand.lnk is someone else's
    assert "--config-dir" in run.scripts[0] and "'--token-store file" not in run.scripts[0]
    assert "--token-store file --to new-box --" in run.scripts[0]
    manifest = json.loads(m.manifest.read_text(encoding="utf-8"))
    assert manifest["shortcuts"][:2] == [tray, str(elsewhere)]
    assert sorted(os.path.basename(p) for p in manifest["shortcuts"][2:]) == sorted(
        [f"{ARROW}the feed.lnk", f"{ARROW}thinkpad.lnk", f"{ARROW}new-box.lnk"])
    before = m.manifest.read_bytes()
    assert _refresh(m, devices(m, "thinkpad", "new-box", "hand"), FakeRun(fail=True)) is True
    assert m.manifest.read_bytes() == before  # settled: nothing to write


def test_refresh_writes_more_than_twelve_in_several_scripts_and_never_raises(tmp_path):
    m = Machine(tmp_path)
    _installed(m)
    run = FakeRun()
    names = [f"box-{n}" for n in range(30)]
    assert _refresh(m, devices(m, *names), run) is True
    assert [len(created_by(s)) for s in run.scripts] == [12, 12, 6]
    failing = FakeRun(fail=True)
    assert _refresh(m, devices(m, "one-more"), failing) is False
    recorded = json.loads(m.manifest.read_text(encoding="utf-8"))["shortcuts"]
    assert str(m.sendto / f"{ARROW}one-more.lnk") in recorded  # recorded before writing

    def broken(*args, **kwargs):
        raise OSError("no PowerShell")

    assert _refresh(m, devices(m, "another"), broken) is False
    assert sendto.refresh([], m.device_id, tmp_path / "missing" / "installed.json", broken,
                          environ={}) is True


def test_refresh_uses_the_install_layout(tmp_path):
    m = Machine(tmp_path)
    _installed(m)
    run = FakeRun()
    _refresh(m, devices(m, "thinkpad"), run)
    spec = m.layout().send_spec("thinkpad")
    assert install.Layout.build(m.cfg, m.environ, m.python, token_file=True) == m.layout()
    assert f"$s.Arguments = '{spec.args}'" in run.scripts[0]


def test_refresh_skips_a_round_while_the_manifest_is_locked(tmp_path, monkeypatch):
    """Fix round 1: every manifest update holds `desktop/installed.lock`; the agent waits about
    a second for it at most, then skips this round."""
    m = Machine(tmp_path)
    _installed(m)
    held = AgentLock(m.cfg / "desktop" / install.MANIFEST_LOCK)
    assert held.acquire()

    def run(*args, **kwargs):
        raise AssertionError("nothing may be written without the lock")

    try:
        started = time.monotonic()
        assert _refresh(m, devices(m, "new-box"), run) is False
        assert time.monotonic() - started < 2
    finally:
        held.release()
    assert sendto.REFRESH_WAIT_S <= 1.0
    assert _refresh(m, devices(m, "new-box"), FakeRun()) is True


class HangingRun(FakeRun):
    """PowerShell that never ends: `subprocess.run` with a timeout raises `TimeoutExpired`."""

    def __call__(self, argv, **kw):
        self.scripts.append(argv[4])
        self.timeouts = [*getattr(self, "timeouts", []), kw.get("timeout")]
        raise subprocess.TimeoutExpired(argv, kw.get("timeout") or 0)


def test_a_hanging_powershell_is_a_skipped_round_and_frees_the_lock(tmp_path):
    """Task 4 re-review: PowerShell gets `SHORTCUT_TIMEOUT_S`; a timeout fails the round (the next
    machine list tries again) and the manifest's lock is let go."""
    m = Machine(tmp_path)
    _installed(m)
    run = HangingRun()
    assert _refresh(m, devices(m, "new-box"), run) is False
    assert run.timeouts == [install.SHORTCUT_TIMEOUT_S] and install.SHORTCUT_TIMEOUT_S == 60
    lock = AgentLock(m.cfg / "desktop" / install.MANIFEST_LOCK)
    assert lock.acquire()
    lock.release()
    assert _refresh(m, devices(m, "new-box"), FakeRun()) is True


def test_refresh_removes_a_leftover_saving_shortcut(tmp_path):
    """0.6.1: a `drop-saving-<hex>.lnk` left in SendTo by a run that died is removed, even on a
    round with nothing else to do; nothing else there is touched."""
    m = Machine(tmp_path)
    _installed(m, "thinkpad")
    before = m.manifest.read_bytes()
    leftover = m.sendto / "drop-saving-0badf00d.lnk"
    leftover.write_bytes(b"half")

    def run(*args, **kwargs):
        raise AssertionError("nothing to write")

    assert _refresh(m, devices(m, "thinkpad"), run) is True
    assert not leftover.exists() and m.manifest.read_bytes() == before
    assert sorted(p.name for p in m.sendto.iterdir()) == [f"{ARROW}the feed.lnk",
                                                         f"{ARROW}thinkpad.lnk"]
