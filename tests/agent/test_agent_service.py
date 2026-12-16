"""The agent as a per-user service (`drop.agent.service`) and its three `drop doctor` checks.

Nothing here reaches the real machine: every systemctl, loginctl and PowerShell call goes to a
recording `run` stub, every start to a recording `popen` stub, every kill to a recording `kill`
stub; unit files, shortcuts, locks and status files live under `tmp_path`. An autouse fixture
makes the real `subprocess.run` and `subprocess.Popen` fail the test if anything calls them,
unless the test named that one program with `no_real_processes.allow` (the Windows-only
shortcut test runs PowerShell for real, into `tmp_path`; the Windows-only identity test starts
and ends a sleeping Python)."""
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path, PureWindowsPath

import pytest

from drop.agent import service
from drop.agent.files import agent_files
from drop.agent.lock import AgentLock
from drop.agent.service import (
    StartupService,
    SystemdUserService,
    startup_shortcut_script,
    systemd_unit,
)
from drop.cli import cmd_agent
from drop.cli.errors import CliError
from drop.common.timeutil import now_utc

REAL_RUN = subprocess.run
REAL_POPEN = subprocess.Popen
PYTHON = Path("/home/o/.local/share/uv/tools/nth-drop/bin/python")
SYSTEM32 = r"C:\Windows\System32"


def ok(stdout: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


class _ProcessGuard:
    """`subprocess.run` and `subprocess.Popen` while a test runs: they fail the test unless
    its program was named with `allow` first (the two Windows-only tests that run a real
    program say so that way). `subprocess.run` calls the module's `Popen`, so a real `run` has
    to pass this guard too: a test cannot opt out by keeping a reference to the real `run`."""

    def __init__(self):
        self.allowed: set[str] = set()

    def allow(self, program) -> None:
        self.allowed.add(os.path.normcase(os.fspath(program)))

    def _check(self, args, kwargs) -> None:
        argv = args[0] if args else kwargs.get("args")
        program = argv[0] if isinstance(argv, (list, tuple)) else argv
        if not isinstance(program, (str, os.PathLike)) or \
                os.path.normcase(os.fspath(program)) not in self.allowed:
            raise AssertionError("a test reached the real subprocess module")

    def run(self, *args, **kwargs):
        self._check(args, kwargs)
        return REAL_RUN(*args, **kwargs)

    def popen(self, *args, **kwargs):
        self._check(args, kwargs)
        return REAL_POPEN(*args, **kwargs)


@pytest.fixture(autouse=True)
def no_real_processes(monkeypatch):
    guard = _ProcessGuard()
    monkeypatch.setattr(subprocess, "run", guard.run)
    monkeypatch.setattr(subprocess, "Popen", guard.popen)
    return guard


def test_the_process_guard_refuses_any_program_not_allowed(no_real_processes):
    with pytest.raises(AssertionError, match="real subprocess"):
        subprocess.run([sys.executable, "-c", "pass"], check=False)
    with pytest.raises(AssertionError, match="real subprocess"):
        subprocess.Popen([sys.executable, "-c", "pass"])
    with pytest.raises(AssertionError, match="real subprocess"):
        REAL_RUN([sys.executable, "-c", "pass"], check=False)  # it reaches the guarded Popen
    no_real_processes.allow(sys.executable)
    with pytest.raises(AssertionError, match="real subprocess"):
        subprocess.run(["true"], check=False)  # another program still is refused
    assert subprocess.run([sys.executable, "-c", "pass"], check=False).returncode == 0


def test_systemd_unit_text():
    unit = systemd_unit(Path("/home/o/.local/share/uv/tools/nth-drop/bin/python"), {})
    assert ("ExecStart=/home/o/.local/share/uv/tools/nth-drop/bin/python -P -m drop.cli agent run "
            "--runs-as systemd") in unit
    assert "RestartPreventExitStatus=3 5" in unit and "WantedBy=default.target" in unit
    assert "Environment=DROP_CONFIG_DIR" not in unit
    service_part = unit.split("[Service]")[1].split("[Install]")[0]
    assert "\nTimeoutStopSec=600\n" in service_part  # fix round 1: a delivery in hand finishes


def test_systemd_install_runs_exactly_these_commands(tmp_path):
    calls = []
    svc = SystemdUserService(run=lambda argv, **kw: calls.append(argv) or ok(), unit_dir=tmp_path)
    svc.install()
    assert calls == [["systemctl", "--user", "daemon-reload"],
                     ["systemctl", "--user", "enable", "drop-agent.service"],
                     ["systemctl", "--user", "restart", "drop-agent.service"]]
    assert (tmp_path / "drop-agent.service").read_text().startswith("[Unit]")
    assert not any("sudo" in " ".join(c) for c in calls)


def test_startup_shortcut_script_quotes_values():
    s = startup_shortcut_script(PureWindowsPath(r"C:\Users\o'n\…\Startup\Drop agent.lnk"),
                                PureWindowsPath(r"C:\tools\drop\Scripts\pythonw.exe"),
                                "-m drop.cli agent run --runs-as startup", PureWindowsPath(r"C:\Users\o'n"))
    assert "o''n" in s and "WindowStyle = 7" in s and "-m drop.cli agent run --runs-as startup" in s


@pytest.mark.parametrize("quote", ["\u2019", "\u2018", "\u201a", "\u201b"])
def test_the_shortcut_script_doubles_typographic_single_quotes(quote):
    # PowerShell ends a single-quoted string at any of these as well as at '.
    s = startup_shortcut_script(PureWindowsPath(f"C:\\Users\\O{quote}Neil\\Drop agent.lnk"),
                                PureWindowsPath(r"C:\t\pythonw.exe"), "-P", PureWindowsPath(r"C:\t"))
    assert f"O{quote}{quote}Neil" in s and f"O{quote}Neil" not in s.replace(quote * 2, "")


def test_no_systemd_is_refused_without_an_extra_call(tmp_path):
    calls = []
    def run(argv, **kw):
        calls.append(argv); raise FileNotFoundError("systemctl")
    with pytest.raises(CliError) as e:
        SystemdUserService(run=run, unit_dir=tmp_path).install()
    assert (e.value.code, e.value.exit_code) == ("no_systemd", 5)
    assert calls == [["systemctl", "--user", "daemon-reload"]] and not (tmp_path / "drop-agent.service").exists()


def _status_at(path, **fields):
    """A running agent's status file at `path` (the Startup service tests have no
    `DROP_CONFIG_DIR` of the CLI's)."""
    from drop.agent.status import write_status

    write_status(path, **{"pid": 4242, "runs_as": "startup", "connected": True,
                          "started_at": now_utc(), "heartbeat_at": now_utc(), **fields})


def _startup(tmp_path, *, environ=None, run=None, popen=None, terminate=None, config_dir=None,
             python=None):
    """A `StartupService` under `tmp_path` whose interpreter folder holds `python.exe` and
    `pythonw.exe`; `terminate` (pid, started_at, images) -> bool is a fake that kills nothing."""
    environ = {"DROP_STARTUP_DIR": str(tmp_path / "Startup"), "USERPROFILE": str(tmp_path),
               **(environ or {})}
    if python is None:
        (tmp_path / "py").mkdir(exist_ok=True)
        for name in ("python.exe", "pythonw.exe"):
            (tmp_path / "py" / name).touch()
        python = tmp_path / "py" / "python.exe"
    return StartupService(run=run or (lambda argv, **kw: ok()),
                          popen=popen or (lambda argv, **kw: None),
                          terminate=terminate or (lambda pid, started_at, images: False),
                          environ=environ, config_dir=config_dir or tmp_path / "cfg",
                          lock_wait_s=0.5, system_dir=SYSTEM32, python=python)


def test_the_shortcut_carries_the_file_token_store(tmp_path):
    config = str((tmp_path / "cfg").resolve())
    with_file = _startup(tmp_path, environ={"DROP_TOKEN_STORE": "file"})
    assert with_file.args == (f"-P -m drop.cli agent run --runs-as startup --config-dir {config} "
                              "--token-store file")
    without = _startup(tmp_path)
    assert without.args == f"-P -m drop.cli agent run --runs-as startup --config-dir {config}"
    assert not _startup(tmp_path, environ={"DROP_TOKEN_STORE": "keyring"}).args.endswith(
        "--token-store file")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcut")
def test_startup_install_creates_the_shortcut(tmp_path, monkeypatch, no_real_processes):
    """Runs the real PowerShell (and nothing else: the agent's start is a stub) to write the
    shortcut into `tmp_path`."""
    monkeypatch.setenv("DROP_STARTUP_DIR", str(tmp_path))
    monkeypatch.delenv("DROP_TOKEN_STORE", raising=False)
    started = []
    svc = StartupService(run=subprocess.run, popen=lambda argv, **kw: started.append((argv, kw)),
                         environ=dict(os.environ), config_dir=tmp_path / "cfg")
    assert PureWindowsPath(svc.powershell).is_absolute()
    no_real_processes.allow(svc.powershell)
    report = svc.install()
    assert (tmp_path / "Drop agent.lnk").exists()
    assert len(started) == 1 and started[0][0][1:] == [
        "-P", "-m", "drop.cli", "agent", "run", "--runs-as", "startup",
        "--config-dir", str((tmp_path / "cfg").resolve())]
    assert report["service"] == "startup" and report["enabled"] is True


# --- beyond the brief's list: the unit's environment, status, and the Startup service --------


def test_the_unit_carries_the_config_dir_and_token_store_quoted():
    unit = systemd_unit(PYTHON, {"DROP_CONFIG_DIR": "/home/o/my cfg/100%",
                                 "DROP_TOKEN_STORE": "file", "PATH": "/usr/bin"})
    assert 'Environment="DROP_CONFIG_DIR=/home/o/my cfg/100%%"' in unit
    assert "Environment=DROP_TOKEN_STORE=file" in unit
    assert "PATH" not in unit
    service_part = unit.split("[Service]")[1].split("[Install]")[0]
    assert "DROP_CONFIG_DIR" in service_part and "Environment=PYTHONUNBUFFERED=1" in service_part


def test_the_unit_quotes_an_interpreter_path_with_a_space():
    unit = systemd_unit(Path("/home/o/py env/bin/python"), {})
    assert 'ExecStart="/home/o/py env/bin/python" -P -m drop.cli agent run --runs-as systemd' in unit


@pytest.mark.parametrize("value", ["/home/o/a\nExecStartPre=/bin/evil", "/home/o/\x1b[2J"])
def test_a_control_character_cannot_add_a_line_to_the_unit(value):
    unit = systemd_unit(PYTHON, {"DROP_CONFIG_DIR": value})
    assert "\nExecStartPre" not in unit and "\x1b" not in unit
    assert len(unit.splitlines()) == len(systemd_unit(PYTHON, {"DROP_CONFIG_DIR": "/x"})
                                         .splitlines())


def test_a_failing_daemon_reload_is_no_systemd_and_puts_back_the_old_unit(tmp_path):
    (tmp_path / "drop-agent.service").write_text("[Unit]\nold\n")
    def run(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="Failed to connect to bus")
    with pytest.raises(CliError) as e:
        SystemdUserService(run=run, unit_dir=tmp_path).install()
    assert (e.value.code, e.value.exit_code) == ("no_systemd", 5)
    assert "drop agent run" in e.value.hint
    assert (tmp_path / "drop-agent.service").read_text() == "[Unit]\nold\n"


def test_systemd_status_reads_state_and_lingering(tmp_path):
    (tmp_path / "drop-agent.service").write_text("[Unit]\n")
    calls = []
    answers = {"is-active": "active\n", "is-enabled": "enabled\n", "show-user": "no\n"}

    def run(argv, **kw):
        calls.append(argv)
        return ok(next(v for k, v in answers.items() if k in argv))

    report = SystemdUserService(run=run, unit_dir=tmp_path, environ={"USER": "o"},
                                uid=lambda: 1000).status()
    assert report["service"] == "systemd" and report["active"] and report["enabled"]
    assert "Lingering is off: the agent stops when you log out." in report["detail"]
    assert calls[:2] == [["systemctl", "--user", "is-active", "drop-agent.service"],
                         ["systemctl", "--user", "is-enabled", "drop-agent.service"]]
    assert calls[2][:2] == ["loginctl", "show-user"] and calls[2][-3:] == ["-p", "Linger",
                                                                           "--value"]
    answers["show-user"] = "yes\n"
    assert "Lingering" not in SystemdUserService(run=run, unit_dir=tmp_path,
                                                 uid=lambda: 1000).status()["detail"]


def test_systemd_uninstall_stops_disables_and_removes_the_unit(tmp_path):
    (tmp_path / "drop-agent.service").write_text("[Unit]\n")
    calls = []
    report = SystemdUserService(run=lambda argv, **kw: calls.append(argv) or ok(),
                                unit_dir=tmp_path).uninstall()
    assert calls == [["systemctl", "--user", "disable", "--now", "drop-agent.service"],
                     ["systemctl", "--user", "daemon-reload"]]
    assert not (tmp_path / "drop-agent.service").exists()
    assert (report["active"], report["enabled"]) == (False, False)


def test_systemd_start_without_the_unit_is_not_installed(tmp_path):
    calls = []
    svc = SystemdUserService(run=lambda argv, **kw: calls.append(argv) or ok(), unit_dir=tmp_path)
    with pytest.raises(CliError) as e:
        svc.start()
    assert (e.value.code, calls) == ("not_installed", [])


def test_startup_install_writes_the_shortcut_then_starts_the_agent_detached(tmp_path):
    ran, started = [], []
    svc = _startup(tmp_path, environ={"DROP_TOKEN_STORE": "file"},
                   run=lambda argv, **kw: ran.append(argv) or ok(),
                   popen=lambda argv, **kw: started.append((argv, kw)))
    report = svc.install()
    assert len(ran) == 1 and ran[0][1:4] == ["-NoProfile", "-NonInteractive", "-Command"]
    assert "Drop agent.lnk" in ran[0][4] and "pythonw.exe" in ran[0][4]
    argv, kw = started[0]
    assert Path(argv[0]).name == "pythonw.exe"
    assert argv[1:] == ["-P", "-m", "drop.cli", "agent", "run", "--runs-as", "startup",
                        "--config-dir", str((tmp_path / "cfg").resolve()), "--token-store", "file"]
    assert kw["creationflags"] == 0x00000008 | 0x00000200 | 0x08000000
    assert kw["cwd"] == str(tmp_path)
    assert report == {"service": "startup", "active": True, "enabled": True,
                      "detail": report["detail"]}


def test_a_failed_shortcut_starts_nothing(tmp_path):
    started = []
    svc = _startup(tmp_path, run=lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", ""),
                   popen=lambda argv, **kw: started.append(argv))
    with pytest.raises(CliError) as e:
        svc.install()
    assert (e.value.code, e.value.exit_code, started) == ("shortcut_failed", 5, [])


def test_startup_stop_kills_the_pid_only_while_the_lock_is_held(tmp_path):
    files = agent_files(tmp_path / "cfg")
    started = now_utc()
    _status_at(files.status, pid=4242, started_at=started)
    killed = []
    held = AgentLock(files.lock)

    def kill(pid, started_at, images):
        killed.append((pid, started_at))
        held.release()  # the agent ends, and its lock with it
        return True

    svc = _startup(tmp_path, terminate=kill)
    svc.stop()
    assert killed == []  # nothing held the lock: nothing runs
    assert held.acquire()
    svc.stop()
    assert killed == [(4242, started)]
    probe = AgentLock(files.lock)
    assert probe.acquire()  # stop's own probes let go of the lock
    probe.release()


def test_startup_stop_gives_up_when_the_agent_keeps_its_lock(tmp_path):
    files = agent_files(tmp_path / "cfg")
    _status_at(files.status, pid=4242)
    held = AgentLock(files.lock)
    assert held.acquire()
    try:
        with pytest.raises(CliError) as e:
            _startup(tmp_path, terminate=lambda pid, started_at, images: True).stop()
    finally:
        held.release()
    assert (e.value.code, e.value.exit_code) == ("still_running", 5)


def test_startup_stop_never_kills_a_pid_it_cannot_trust(tmp_path):
    files = agent_files(tmp_path / "cfg")
    _status_at(files.status, pid=4242, stopped_at=now_utc())  # an earlier run's pid
    killed = []
    held = AgentLock(files.lock)
    assert held.acquire()
    try:
        with pytest.raises(CliError) as e:
            _startup(tmp_path, terminate=lambda *a: killed.append(a) or True).stop()
    finally:
        held.release()
    assert (e.value.code, killed) == ("cannot_stop", [])


def test_startup_status(tmp_path):
    files = agent_files(tmp_path / "cfg")
    svc = _startup(tmp_path)
    assert (svc.status()["active"], svc.status()["enabled"]) == (False, False)
    (tmp_path / "Startup").mkdir()
    (tmp_path / "Startup" / "Drop agent.lnk").write_bytes(b"")
    _status_at(files.status)
    held = AgentLock(files.lock)
    assert held.acquire()
    try:
        report = svc.status()
    finally:
        held.release()
    assert (report["active"], report["enabled"]) == (True, True)
    assert "heartbeat" in report["detail"]


def test_service_for_picks_by_platform(tmp_path):
    kw = {"environ": {}, "config_dir": tmp_path}
    assert isinstance(service.service_for("linux", **kw), SystemdUserService)
    assert isinstance(service.service_for("win32", **kw), StartupService)
    with pytest.raises(CliError) as e:
        service.service_for("darwin", **kw)
    assert e.value.exit_code == 5


# --- the command line ------------------------------------------------------------------------


@pytest.fixture
def systemd_calls(monkeypatch, tmp_path):
    """`drop agent service …` against a systemd whose every call is recorded and answered."""
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return ok({"is-active": "active\n", "is-enabled": "enabled\n"}.get(argv[2], "yes\n"))

    def fake_service_for(platform=sys.platform, *, environ, config_dir):
        calls.append({"environ": dict(environ)})
        return SystemdUserService(run=run, unit_dir=tmp_path / "units", environ=environ,
                                  uid=lambda: 1000)

    monkeypatch.setattr(service, "service_for", fake_service_for)
    return calls


def test_service_install_needs_an_agent_configuration(agent_cli, enrolled_cli, systemd_calls):
    r = agent_cli("agent", "service", "install", "--json")
    assert (r.code, r.out["error"]["code"]) == (3, "agent_not_configured")
    assert [c for c in systemd_calls if isinstance(c, list)] == []


@pytest.mark.skipif(sys.platform == "win32", reason="a systemd unit names POSIX paths")
def test_service_install_and_status_through_the_cli(agent_cli, enrolled_cli, policy_files,
                                                    systemd_calls, tmp_path, agent_environ):
    r = agent_cli("agent", "service", "install", "--json")
    assert r.code == 0, r
    assert {k: r.out[k] for k in ("ok", "service", "active", "enabled")} == {
        "ok": True, "service": "systemd", "active": True, "enabled": True}
    unit = (tmp_path / "units" / "drop-agent.service").read_text()
    config_dir = os.path.abspath(agent_environ["DROP_CONFIG_DIR"])
    assert f"Environment=DROP_CONFIG_DIR={config_dir}" in unit
    assert "Environment=DROP_TOKEN_STORE=file" in unit
    assert f"ExecStart={Path(sys.executable).as_posix()} -P -m drop.cli agent run" in unit
    s = agent_cli("agent", "service", "status", "--json")
    assert (s.code, s.out["active"], s.out["enabled"]) == (0, True, True)
    human = agent_cli("agent", "service", "status")
    assert human.code == 0 and "drop-agent.service" in human.out


def test_agent_run_token_store_file_runs_with_the_file_store(agent_cli, agent_environ,
                                                              monkeypatch):
    seen = []

    def load(ctx):
        seen.append(ctx.environ.get("DROP_TOKEN_STORE"))
        raise CliError("stop_here", "stop", exit_code=5)

    monkeypatch.setattr(cmd_agent, "_load", load)
    del agent_environ["DROP_TOKEN_STORE"]
    agent_cli("agent", "run", "--json")
    agent_cli("agent", "run", "--token-store", "file", "--json")
    assert seen == [None, "file"]
    r = agent_cli("agent", "run", "--token-store", "keyring", "--json")
    assert (r.code, r.out["error"]["code"]) == (1, "usage")


# --- drop doctor -----------------------------------------------------------------------------


def _check(out, name):
    return next(c for c in out["checks"] if c["name"] == name)


def test_doctor_without_an_agent_passes_agent_checks(enrolled_cli):
    d = enrolled_cli("doctor", "--json")
    assert d.code == 0 and len(d.out["checks"]) == 8
    assert [c["name"] for c in d.out["checks"][5:]] == ["agent_config", "agent", "presence"]
    assert all(c["ok"] and c["detail"] == "No agent on this machine."
               for c in d.out["checks"][5:])


def test_doctor_reports_a_stale_heartbeat(agent_cli, enrolled_cli, policy_files, fresh_status):
    fresh_status(heartbeat_at=now_utc() - timedelta(minutes=5))
    d = agent_cli("doctor", "--json")
    assert _check(d.out, "agent")["ok"] is False
    assert _check(d.out, "agent_config")["ok"] is True
    assert d.code != 0 and d.out["ok"] is False


def test_doctor_says_the_agent_came_back(agent_cli, enrolled_cli, policy_files, fresh_status):
    fresh_status(previous_unclean_stop=True, started_at=now_utc())
    d = agent_cli("doctor", "--json")
    agent = _check(d.out, "agent")
    assert agent["ok"] is True and "came back" in agent["detail"]
    assert "(systemd), connected" in agent["detail"]


def test_doctor_agent_checks_fail_when_the_agent_is_not_connected(agent_cli, enrolled_cli,
                                                                   policy_files, fresh_status):
    fresh_status(connected=False, last_error="unreachable")
    d = agent_cli("doctor", "--json")
    assert _check(d.out, "agent")["ok"] is False
    assert "unreachable" in _check(d.out, "agent")["detail"]
    presence = _check(d.out, "presence")
    assert presence["ok"] is False  # no agent stream is open in this test


def test_doctor_reports_a_stopped_agent(agent_cli, enrolled_cli, policy_files, fresh_status):
    fresh_status(stopped_at=now_utc())
    assert _check(agent_cli("doctor", "--json").out, "agent")["ok"] is False


def test_doctor_without_a_status_file_says_the_agent_has_not_run(agent_cli, enrolled_cli,
                                                                  policy_files):
    agent = _check(agent_cli("doctor", "--json").out, "agent")
    assert agent["ok"] is False and agent["detail"]


def test_doctor_names_an_unusable_root(agent_cli, enrolled_cli, policy_files, fresh_status):
    policy_files.downloads.rmdir()
    fresh_status()
    d = agent_cli("doctor", "--json")
    config = _check(d.out, "agent_config")
    assert config["ok"] is False and "downloads" in config["detail"]


def test_doctor_sees_a_connected_agent_online(agent_cli, enrolled_cli, policy_files,
                                              fresh_status, tailnet_app, agent_environ):
    fresh_status(started_at=now_utc())
    config = json.loads((Path(agent_environ["DROP_CONFIG_DIR"]) / "config.json").read_text())
    presence = tailnet_app.state.presence
    ticket = presence.join(config["device_id"])  # as an open agent stream does
    try:
        d = agent_cli("doctor", "--json")
    finally:
        presence.leave(ticket)
    assert d.code == 0, d.out
    assert _check(d.out, "presence") == {"name": "presence", "ok": True,
                                         "detail": _check(d.out, "presence")["detail"]}


def test_doctor_says_when_wsl_came_up(agent_cli, enrolled_cli, policy_files, fresh_status,
                                      monkeypatch):
    from drop.cli import cmd_basic

    booted = now_utc() - timedelta(minutes=4)
    monkeypatch.setattr(cmd_basic, "_is_wsl", lambda: True)
    monkeypatch.setattr(cmd_basic, "_wsl_boot", lambda: booted)
    fresh_status(started_at=now_utc())
    agent = _check(agent_cli("doctor", "--json").out, "agent")
    assert agent["ok"] and "; WSL up since " in agent["detail"]
    monkeypatch.setattr(cmd_basic, "_is_wsl", lambda: False)
    assert "WSL" not in _check(agent_cli("doctor", "--json").out, "agent")["detail"]


def test_wsl_boot_reads_btime(tmp_path):
    from drop.cli.cmd_basic import _wsl_boot

    stat = tmp_path / "stat"
    stat.write_text("cpu  1 2 3\nbtime 1765800000\nprocesses 9\n")
    assert _wsl_boot(stat).timestamp() == 1765800000
    stat.write_text("cpu  1 2 3\n")
    assert _wsl_boot(stat) is None and _wsl_boot(tmp_path / "missing") is None



# --- fix round 1 (security): -P, absolute system programs, the policy's variables, --config-dir


def test_every_start_runs_python_with_safe_path(tmp_path):
    """S1: `-P` keeps the working folder (home, where deliveries land) off `sys.path`."""
    assert f"ExecStart={PYTHON.as_posix()} -P -m drop.cli agent run --runs-as systemd" in \
        systemd_unit(PYTHON, {})
    started = []
    svc = _startup(tmp_path, popen=lambda argv, **kw: started.append(argv))
    assert svc.args.startswith("-P -m drop.cli agent run ")
    svc.install()
    assert started[0][1:4] == ["-P", "-m", "drop.cli"]
    script = []
    _startup(tmp_path, run=lambda argv, **kw: script.append(argv[-1]) or ok()).install()
    assert "$s.Arguments = '-P -m drop.cli agent run" in script[0]


def test_powershell_is_called_by_absolute_path_from_the_system_folder(tmp_path):
    """S2: never a bare `powershell.exe` found through the working folder or PATH."""
    ran = []
    _startup(tmp_path, run=lambda argv, **kw: ran.append((argv, kw)) or ok()).install()
    argv, kw = ran[0]
    assert argv[0] == r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    assert kw["cwd"] == SYSTEM32
    assert all(PureWindowsPath(a[0]).is_absolute() for a, _ in ran)


def test_the_system_folder_falls_back_to_systemroot_and_is_never_guessed(tmp_path):
    if sys.platform == "win32":
        pytest.skip("Windows asks GetSystemDirectoryW first")
    svc = StartupService(environ={"SystemRoot": r"D:\Win"}, config_dir=tmp_path)
    assert svc.powershell == r"D:\Win\System32\WindowsPowerShell\v1.0\powershell.exe"
    assert StartupService(environ={"SYSTEMROOT": r"D:\Win"}, config_dir=tmp_path).powershell \
        .startswith("D:\\Win\\System32\\")
    with pytest.raises(CliError) as e:
        assert not StartupService(environ={}, config_dir=tmp_path).powershell
    assert e.value.exit_code == 5
    with pytest.raises(CliError):
        assert not StartupService(environ={"SystemRoot": "Windows"}, config_dir=tmp_path).powershell


def test_the_unit_carries_the_variables_the_policy_reads_and_nothing_else(tmp_path):
    """S3: the agent under systemd builds the same deny list and roots as a terminal does."""
    from drop.agent.policy import save_config
    from drop.common import deny

    config = tmp_path / "cfg"
    save_config(config, {"inbox": "$MYROOT/Drop", "other": "${UNSET_ONE}/x", "win": "%WINVAR%/y"},
                ["$MYDENY/secret"], [])
    environ = {"HOME": "/home/o", "XDG_CONFIG_HOME": "/home/o/.cfg", "XDG_DATA_HOME": "/d",
               "ZDOTDIR": "/home/o/zsh", "DROP_CONFIG_DIR": str(config),
               "DROP_TOKEN_STORE": "file", "MYROOT": "/srv/root", "MYDENY": "/srv/deny",
               "WINVAR": "/w", "PATH": "/usr/bin", "DROP_TOKEN": "drop_secret", "LANG": "C"}
    svc = SystemdUserService(run=lambda argv, **kw: ok(), unit_dir=tmp_path / "units",
                             environ=environ, config_dir=config)
    svc.install()
    unit = (tmp_path / "units" / "drop-agent.service").read_text()
    carried = {line.split("=", 2)[1].lstrip('"') for line in unit.splitlines()
               if line.startswith("Environment=") and "PYTHONUNBUFFERED" not in line}
    assert carried == {"HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "ZDOTDIR", "DROP_CONFIG_DIR",
                       "DROP_TOKEN_STORE", "MYROOT", "MYDENY"}
    assert {name for name, _ in deny.POSIX_VARIABLES} <= set(service.unit_variables(None))
    assert "drop_secret" not in unit and "/usr/bin" not in unit


def test_the_unit_variables_survive_a_damaged_agent_toml(tmp_path):
    (tmp_path / "agent.toml").write_text("not toml [")
    assert "DROP_CONFIG_DIR" in service.unit_variables(tmp_path)


def test_the_shortcut_passes_the_config_folder_quoted_for_the_command_line(tmp_path):
    """S4: a shortcut cannot set DROP_CONFIG_DIR, so it names the folder itself."""
    spaced = tmp_path / "my cfg"
    started = []
    svc = _startup(tmp_path, config_dir=spaced, popen=lambda argv, **kw: started.append(argv))
    assert f'--config-dir "{spaced.resolve()}"' in svc.args
    svc.install()
    assert started[0][started[0].index("--config-dir") + 1] == str(spaced.resolve())
    quoted = _startup(tmp_path, config_dir=tmp_path / 'a"b c')
    assert '--config-dir "' + str((tmp_path / 'a"b c').resolve()).replace('"', '\\"') + '"' \
        in quoted.args


def test_the_cli_gives_the_service_the_config_folder_in_effect(agent_cli, agent_environ,
                                                               monkeypatch):
    from drop.cli.config import config_dir as default_config_dir

    seen = []

    def fake_service_for(platform=sys.platform, *, environ, config_dir):
        seen.append(config_dir)
        raise CliError("stop_here", "stop", exit_code=5)

    monkeypatch.setattr(service, "service_for", fake_service_for)
    agent_cli("agent", "service", "status", "--json")
    del agent_environ["DROP_CONFIG_DIR"]
    agent_cli("agent", "service", "status", "--json")
    expected = Path(os.path.abspath(default_config_dir(agent_environ)))
    assert seen[1] == expected and seen[1].is_absolute() and seen[0] != seen[1]


def test_agent_run_config_dir_reads_that_folder(agent_cli, enrolled_cli, policy_files,
                                                agent_environ, conn, tmp_path):
    from drop.agent.status import read_status
    from drop.server import db

    with db.tx(conn):
        conn.execute("UPDATE devices SET revoked_at = '2026-12-15T00:00:00Z' "
                     "WHERE name = 'lark-dev'")
    real = agent_environ["DROP_CONFIG_DIR"]
    agent_environ["DROP_CONFIG_DIR"] = str(tmp_path / "empty")
    r = agent_cli("agent", "run", "--json")
    assert (r.code, r.out["error"]["code"]) == (3, "agent_not_configured")
    r = agent_cli("agent", "run", "--config-dir", real, "--json")
    # It read agent.toml, config.json and the token from `real`, reached the server, and was
    # told the token is revoked; its status file is in `real` too.
    assert (r.code, r.out["error"]["code"]) == (3, "bad_token")
    assert read_status(agent_files(Path(real)).status)["last_error"] == "bad_token"
    assert not (tmp_path / "empty" / "agent").exists()


# --- fix round 1, part 2 (review): start, identifying the agent, minors ------------------------


class _LockSpy:
    """Stands in for `AgentLock` in `drop.agent.service`: records each probe, and fails the
    test if anything takes the lock once the agent has been launched."""

    launched = False
    probes = 0
    held = False

    def __init__(self, path):
        pass

    def acquire(self):
        assert not _LockSpy.launched, "the lock was probed after the agent was launched"
        _LockSpy.probes += 1
        return not _LockSpy.held

    def release(self):
        pass


@pytest.fixture
def lock_spy(monkeypatch):
    monkeypatch.setattr(service, "AgentLock", _LockSpy)
    _LockSpy.launched, _LockSpy.probes, _LockSpy.held = False, 0, False
    return _LockSpy


def _installed(tmp_path):
    (tmp_path / "Startup").mkdir(exist_ok=True)
    (tmp_path / "Startup" / "Drop agent.lnk").write_bytes(b"")


def test_startup_start_launches_and_reports_without_probing_again(tmp_path, lock_spy):
    """Important 1: a probe after the launch would race the new agent's own acquire."""
    _installed(tmp_path)
    started = []

    def popen(argv, **kw):
        started.append(argv)
        lock_spy.launched = True

    report = _startup(tmp_path, popen=popen).start()
    assert len(started) == 1 and lock_spy.probes == 1
    assert (report["service"], report["active"], report["enabled"]) == ("startup", True, True)


def test_startup_start_does_nothing_while_an_agent_holds_the_lock(tmp_path, lock_spy):
    _installed(tmp_path)
    _status_at(agent_files(tmp_path / "cfg").status)
    lock_spy.held = True
    started = []
    report = _startup(tmp_path, popen=lambda argv, **kw: started.append(argv)).start()
    assert started == [] and report["active"] is True


def test_startup_start_without_the_shortcut_is_not_installed(tmp_path, lock_spy):
    with pytest.raises(CliError) as e:
        _startup(tmp_path).start()
    assert (e.value.code, lock_spy.probes) == ("not_installed", 0)


def test_the_cli_start_reports_what_start_returned(agent_cli, monkeypatch):
    class Fake:
        def start(self):
            return {"service": "startup", "active": True, "enabled": True, "detail": "Started."}

        def status(self):
            raise AssertionError("status after start probes the lock")

    monkeypatch.setattr(service, "service_for", lambda *a, **kw: Fake())
    r = agent_cli("agent", "service", "start", "--json")
    assert (r.code, r.out["active"], r.out["detail"]) == (0, True, "Started.")


def _held_with(tmp_path, **fields):
    files = agent_files(tmp_path / "cfg")
    _status_at(files.status, **fields)
    held = AgentLock(files.lock)
    assert held.acquire()
    return held


@pytest.mark.parametrize("fields", [
    {"heartbeat_at": now_utc() - timedelta(minutes=10),  # the reviewer's stale status: a run
     "started_at": now_utc() - timedelta(hours=1)},       # ended by TerminateProcess
    {"pid": None}, {"pid": "4242"}, {"pid": True}, {"pid": 0}, {"pid": 2 ** 32},
    {"pid": 2 ** 70}, {"pid": os.getpid()}, {"started_at": None}, {"started_at": "yesterday"},
    {"stopped_at": now_utc()},
])
def test_stop_terminates_only_a_process_proven_to_be_the_agent(tmp_path, fields):
    """Important 2 and Minor 5: nothing is ended unless the identity check (the fake here
    refuses, as a dead or reused pid would) accepts it, and a bad pid never reaches it."""
    held = _held_with(tmp_path, **fields)
    asked = []
    try:
        with pytest.raises(CliError) as e:
            _startup(tmp_path, terminate=lambda *a: asked.append(a) or False).stop()
    finally:
        held.release()
    assert e.value.code == "cannot_stop" and e.value.exit_code == 5
    if "heartbeat_at" in fields:
        assert len(asked) == 1 and "could not be identified" in e.value.message
    else:
        assert asked == []


@pytest.mark.parametrize("runs_as", ["foreground"])
@pytest.mark.parametrize("action", ["stop", "uninstall", "install"])
def test_a_foreground_agent_is_never_terminated_on_windows(tmp_path, runs_as, action):
    """Minor 4: on Windows only the Startup agent is ended; one in a terminal is left alone."""
    held = _held_with(tmp_path, runs_as=runs_as)
    asked, started, ran = [], [], []
    svc = _startup(tmp_path, terminate=lambda *a: asked.append(a) or True,
                   popen=lambda argv, **kw: started.append(argv),
                   run=lambda argv, **kw: ran.append(argv) or ok())
    try:
        with pytest.raises(CliError) as e:
            getattr(svc, action)()
    finally:
        held.release()
    assert e.value.code == "cannot_stop" and "terminal" in e.value.message
    assert asked == [] and started == [] and ran == []  # install changed nothing


def test_the_identity_check_gets_the_tool_interpreters(tmp_path):
    held = _held_with(tmp_path)
    asked = []

    def terminate(pid, started_at, images):
        asked.append(images)
        held.release()
        return True

    _startup(tmp_path, terminate=terminate).stop()
    images = {PureWindowsPath(i).name.lower() for i in asked[0]}
    assert images == {"python.exe", "pythonw.exe"}
    assert str(tmp_path / "py" / "pythonw.exe") in asked[0]
    assert os.path.realpath(tmp_path / "py" / "pythonw.exe") in asked[0]


def test_a_terminate_that_lost_the_race_to_a_clean_exit_is_a_stop(tmp_path):
    held = _held_with(tmp_path)

    def gone(*a):
        held.release()  # it exited on its own just before the check
        return False

    _startup(tmp_path, terminate=gone).stop()


def _when(seconds):
    return datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC) + timedelta(seconds=seconds)


@pytest.mark.parametrize("image,created,accepted", [
    (r"C:\tools\drop\Scripts\pythonw.exe", -1.5, True),
    (r"c:\TOOLS\drop\scripts\PYTHONW.EXE", -1.5, True),        # Windows ignores case
    (r"C:\tools\drop\Scripts\python.exe", 0.9, True),          # started_at has no fraction
    (r"C:\tools\drop\Scripts\pythonw.exe", -299, True),        # a slow start at logon
    (r"C:\tools\drop\Scripts\pythonw.exe", 3, False),          # created after the agent began
    (r"C:\tools\drop\Scripts\pythonw.exe", -400, False),       # far older than the run
    (r"C:\tools\other\Scripts\pythonw.exe", -1, False),        # another environment
    (r"C:\Windows\System32\notepad.exe", -1, False),
])
def test_is_agent_process(image, created, accepted):
    images = (r"C:\tools\drop\Scripts\pythonw.exe", r"C:\tools\drop\Scripts\python.exe")
    assert service.is_agent_process(image, _when(created), _when(0), images) is accepted


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process identity")
def test_terminate_if_agent_with_a_real_process(no_real_processes):
    import time as time_module

    # The base interpreter, as the agent's own process is under a venv launcher; by its
    # resolved path, as Windows names a process.
    program = os.path.realpath(getattr(sys, "_base_executable", None) or sys.executable)
    no_real_processes.allow(program)
    child = subprocess.Popen([program, "-c", "import time; time.sleep(60)"])
    try:
        time_module.sleep(0.5)
        began = now_utc()  # as the agent's started_at: just after its process was created
        images = (program,)
        assert not service.terminate_if_agent(child.pid, began, (r"C:\nowhere\python.exe",))
        assert not service.terminate_if_agent(child.pid, began - timedelta(hours=1), images)
        assert not service.terminate_if_agent(child.pid, began + timedelta(hours=1), images)
        assert child.poll() is None  # each refusal left it running
        assert service.terminate_if_agent(child.pid, began, images)
        child.wait(timeout=10)
    finally:
        if child.poll() is None:
            child.kill()


def test_startup_install_refuses_a_missing_pythonw(tmp_path):
    """Minor 7: no shortcut to a missing target; a failed launch is not `internal`."""
    (tmp_path / "bare").mkdir()
    (tmp_path / "bare" / "python.exe").touch()
    ran = []
    svc = _startup(tmp_path, python=tmp_path / "bare" / "python.exe",
                   run=lambda argv, **kw: ran.append(argv) or ok())
    with pytest.raises(CliError) as e:
        svc.install()
    assert (e.value.code, e.value.exit_code, ran) == ("no_service", 5, [])

    def refuse(argv, **kw):
        raise PermissionError("blocked")

    _installed(tmp_path)
    with pytest.raises(CliError) as e:
        _startup(tmp_path, popen=refuse).start()
    assert (e.value.code, e.value.exit_code) == ("no_service", 5)


def test_systemd_install_refuses_while_an_agent_runs_outside_the_unit(tmp_path):
    """Minor 3: its agent would exit 5 and stay stopped."""
    files = agent_files(tmp_path / "cfg")
    held = AgentLock(files.lock)
    assert held.acquire()
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return ok("inactive\n")

    try:
        with pytest.raises(CliError) as e:
            SystemdUserService(run=run, unit_dir=tmp_path / "units",
                               config_dir=tmp_path / "cfg").install()
        assert (e.value.code, e.value.exit_code) == ("already_running", 5)
        assert calls == [["systemctl", "--user", "is-active", "drop-agent.service"]]
        assert not (tmp_path / "units" / "drop-agent.service").exists()
        calls.clear()
        active = SystemdUserService(run=lambda argv, **kw: calls.append(argv) or ok("active\n"),
                                    unit_dir=tmp_path / "units", config_dir=tmp_path / "cfg")
        assert active.install()["active"] is True  # the unit's own agent: restarted
    finally:
        held.release()
    probe = AgentLock(files.lock)
    assert probe.acquire()
    probe.release()


def test_lingering_is_asked_by_user_id_not_by_name(tmp_path):
    """Minor 6: a $USER starting with - would be read as an option."""
    (tmp_path / "drop-agent.service").write_text("[Unit]\n")
    calls = []
    SystemdUserService(run=lambda argv, **kw: calls.append(argv) or ok("active\n"),
                       unit_dir=tmp_path, environ={"USER": "--evil"}, uid=lambda: 1234).status()
    assert calls[2] == ["loginctl", "show-user", "1234", "-p", "Linger", "--value"]


@pytest.mark.skipif(sys.platform == "win32", reason="os.getuid is POSIX")
def test_the_default_user_id_is_this_processs():
    assert service.posix_uid() == os.getuid()


def test_an_unchanged_unit_is_not_rewritten(tmp_path, monkeypatch):
    svc = SystemdUserService(run=lambda argv, **kw: ok(), unit_dir=tmp_path, environ={})
    svc.install()

    def no_write(*a, **kw):
        raise AssertionError("the unit was rewritten")

    monkeypatch.setattr(service, "write_atomically", no_write)
    svc.install()


def test_systemd_start_and_stop(tmp_path):
    (tmp_path / "drop-agent.service").write_text("[Unit]\n")
    calls = []
    answers = iter(["", "active\n", "enabled\n", "yes\n", "", "inactive\n", "enabled\n", "yes\n"])
    svc = SystemdUserService(run=lambda argv, **kw: calls.append(argv) or ok(next(answers)),
                             unit_dir=tmp_path, uid=lambda: 1000)
    assert svc.start()["active"] is True
    assert svc.stop()["active"] is False
    assert [c[:3] for c in calls if c[0] == "systemctl" and c[2] in ("start", "stop")] == [
        ["systemctl", "--user", "start"], ["systemctl", "--user", "stop"]]


def test_cannot_stop_without_a_pid_or_with_its_own(tmp_path):
    for pid in (None, os.getpid()):
        held = _held_with(tmp_path, pid=pid)
        try:
            with pytest.raises(CliError) as e:
                _startup(tmp_path, terminate=lambda *a: True).stop()
        finally:
            held.release()
        assert e.value.code == "cannot_stop"


def test_doctor_neutralises_control_characters_in_the_agents_problems(
        agent_cli, enrolled_cli, policy_files, fresh_status, tailnet_app, agent_environ):
    """Minor 10: the status file's `problems` reach the terminal only through terminal_safe."""
    fresh_status(started_at=now_utc(), problems=["Root x (/home/o/\x1b[2Jevil) is not used."])
    config = json.loads((Path(agent_environ["DROP_CONFIG_DIR"]) / "config.json").read_text())
    ticket = tailnet_app.state.presence.join(config["device_id"])
    try:
        human = agent_cli("doctor")
        machine = agent_cli("doctor", "--json")
    finally:
        tailnet_app.state.presence.leave(ticket)
    assert "\x1b" not in human.out and "\\x1b[2Jevil" in human.out
    assert machine.out["ok"] is True
    assert "\x1b[2Jevil" in _check(machine.out, "agent")["detail"]  # JSON escapes it



# --- fix round 2 ----------------------------------------------------------------------------


@pytest.mark.parametrize("runs_as", ["systemd", None, "startup-ish"])
def test_an_agent_of_unknown_origin_is_not_terminated_and_not_called_a_terminal(tmp_path,
                                                                                runs_as):
    held = _held_with(tmp_path, runs_as=runs_as)
    asked = []
    try:
        with pytest.raises(CliError) as e:
            _startup(tmp_path, terminate=lambda *a: asked.append(a) or True).stop()
    finally:
        held.release()
    assert e.value.code == "cannot_stop" and "terminal" not in e.value.message
    assert "could not be identified" in e.value.message and asked == []


def test_a_held_lock_without_a_status_file_says_so(tmp_path):
    """m3: not "running in a terminal": nothing says how it was started."""
    files = agent_files(tmp_path / "cfg")
    held = AgentLock(files.lock)
    assert held.acquire()
    try:
        for action in ("stop", "install"):
            with pytest.raises(CliError) as e:
                getattr(_startup(tmp_path), action)()
            assert e.value.code == "cannot_stop" and "status file" in e.value.message
            assert "terminal" not in e.value.message
    finally:
        held.release()


def test_a_terminate_windows_refused_says_so(tmp_path):
    """m3: the agent was identified; ending it failed."""
    held = _held_with(tmp_path)

    def refused(*a):
        raise PermissionError(5, "Access is denied")

    try:
        with pytest.raises(CliError) as e:
            _startup(tmp_path, terminate=refused).stop()
    finally:
        held.release()
    assert e.value.code == "cannot_stop" and "Windows refused to end it" in e.value.message
    assert "could not be identified" not in e.value.message


def _refusing(kind, held):
    if kind == "not_proven":
        return lambda *a: False
    if kind == "refused":
        def refuse(*a):
            raise PermissionError(5, "Access is denied")
        return refuse
    return lambda *a: True  # never reached: the status file is refused first


@pytest.mark.parametrize("old", [None, b"old shortcut"])
@pytest.mark.parametrize("kind,fields", [("bad_pid", {"pid": None}),
                                         ("not_proven", {}), ("refused", {})])
def test_a_refused_windows_install_changes_nothing(tmp_path, old, kind, fields):
    """m2: every refusal comes before the shortcut is written."""
    lnk = tmp_path / "Startup" / "Drop agent.lnk"
    if old is not None:
        lnk.parent.mkdir()
        lnk.write_bytes(old)
    held = _held_with(tmp_path, **fields)
    ran, started = [], []
    svc = _startup(tmp_path, terminate=_refusing(kind, held),
                   run=lambda argv, **kw: ran.append(argv) or ok(),
                   popen=lambda argv, **kw: started.append(argv))
    try:
        with pytest.raises(CliError) as e:
            svc.install()
    finally:
        held.release()
    assert e.value.code == "cannot_stop"
    assert ran == [] and started == []
    assert (lnk.read_bytes() if lnk.exists() else None) == old


def test_a_windows_install_ends_the_old_agent_before_writing_the_shortcut(tmp_path):
    held = _held_with(tmp_path)
    order = []

    def terminate(*a):
        order.append("terminate")
        held.release()
        return True

    _startup(tmp_path, terminate=terminate, run=lambda argv, **kw: order.append("shortcut") or ok(),
             popen=lambda argv, **kw: order.append("launch")).install()
    assert order == ["terminate", "shortcut", "launch"]


def test_a_failed_shortcut_after_ending_the_agent_says_it_was_stopped(tmp_path):
    held = _held_with(tmp_path)

    def terminate(*a):
        held.release()
        return True

    svc = _startup(tmp_path, terminate=terminate,
                   run=lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", ""))
    with pytest.raises(CliError) as e:
        svc.install()
    assert e.value.code == "shortcut_failed" and "stopped" in e.value.message


def test_systemd_install_with_the_lock_held_and_no_systemctl_is_no_systemd(tmp_path):
    """m4: the missing user manager is the cause to report, not the other agent."""
    files = agent_files(tmp_path / "cfg")
    held = AgentLock(files.lock)
    assert held.acquire()

    def run(argv, **kw):
        raise FileNotFoundError("systemctl")

    try:
        with pytest.raises(CliError) as e:
            SystemdUserService(run=run, unit_dir=tmp_path / "units",
                               config_dir=tmp_path / "cfg").install()
    finally:
        held.release()
    assert (e.value.code, e.value.exit_code) == ("no_systemd", 5)


def test_doctor_shows_at_most_ten_short_problems(agent_cli, enrolled_cli, policy_files,
                                                  fresh_status):
    """m5: a damaged status file cannot flood the terminal."""
    sentences = [f"Problem {n}: " + "x" * 1000 for n in range(500)]
    fresh_status(started_at=now_utc(), problems=sentences)
    agent = _check(agent_cli("doctor", "--json").out, "agent")
    reported = agent["detail"].split("; it reports: ", 1)[1]
    assert reported.count("Problem ") == 10 and "Problem 9:" in reported
    assert "Problem 10:" not in reported and reported.endswith("and 490 more.")
    assert len(reported) < 10 * 310 + 50
    human = agent_cli("doctor").out
    assert "and 490 more." in human


def test_the_help_of_service_stop_says_what_happens_on_each_platform():
    import argparse

    from drop.cli.main import build_parser

    def subparsers(parser):
        return next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))

    service_actions = subparsers(subparsers(subparsers(build_parser()).choices["agent"])
                                 .choices["service"])
    (stop,) = [a.help for a in service_actions._choices_actions if a.dest == "stop"]
    assert "on Linux it finishes the delivery in hand" in stop
    assert "on Windows that delivery ends as interrupted and can be retried" in stop


# --- M5: several shortcuts in one script, and the agent's --desktop -----------------------------

_PS_LITERAL = __import__("re").compile("'(?:[^'\u2018\u2019\u201a\u201b]|['\u2018\u2019\u201a\u201b]{2})*'")


def test_shortcuts_script_quotes_every_value():
    from drop.agent.service import ShortcutSpec, _ps_quote, shortcuts_script

    nasty = "a'b\u2019c $x `d %e%"
    spec = ShortcutSpec(lnk=f"C:\\SendTo\\{nasty}.lnk", target=f"C:\\py {nasty}\\pythonw.exe",
                        args=f'-P -m drop.desktop send --to "{nasty}" --',
                        workdir=f"C:\\Users\\{nasty}", description=f"Drop {nasty}",
                        icon=f"C:\\cfg {nasty}\\drop.ico,0", hotkey=f"CTRL+ALT+{nasty}")
    script = shortcuts_script([spec])
    for value in (spec.lnk, spec.target, spec.args, spec.workdir, spec.description, spec.icon,
                  spec.hotkey):
        assert _ps_quote(value) in script
    code = _PS_LITERAL.sub("''", script)  # what PowerShell runs once the literals are taken out
    for piece in ("$x", "`", "%", "\u2019", "a'b"):
        assert piece not in code
    assert "$s.WindowStyle = 7" in code and code.count("$s.Save()") == 1
    with pytest.raises(ValueError):  # no control character reaches a script
        shortcuts_script([ShortcutSpec("C:\\a\n.lnk", "C:\\p.exe", "", "C:\\", "Drop")])


def test_at_most_12_shortcuts_per_script():
    from drop.agent.service import MAX_SHORTCUTS_PER_SCRIPT, ShortcutSpec, shortcuts_script

    specs = [ShortcutSpec(f"C:\\S\\{n}.lnk", "C:\\p.exe", "", "C:\\", "Drop") for n in range(13)]
    assert MAX_SHORTCUTS_PER_SCRIPT == 12
    script = shortcuts_script(specs[:12])
    assert script.count("CreateShortcut(") == 12 and script.count("New-Object") == 1
    with pytest.raises(ValueError):
        shortcuts_script(specs)
    with pytest.raises(ValueError):
        shortcuts_script([])


def test_startup_args_end_with_desktop_once_installed(tmp_path):
    svc = _startup(tmp_path)
    assert svc.desktop is False and "--desktop" not in svc.arguments
    manifest = tmp_path / "cfg" / "desktop" / "installed.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("{}", encoding="utf-8")
    assert svc.arguments[-1] == "--desktop" and svc.arguments.count("--desktop") == 1
    with_file = _startup(tmp_path, environ={"DROP_TOKEN_STORE": "file"})
    assert with_file.arguments[-3:] == ["--token-store", "file", "--desktop"]
    assert StartupService(config_dir=tmp_path / "cfg", desktop=False).arguments[-1] != "--desktop"
    assert StartupService(config_dir=tmp_path / "x", desktop=True).arguments[-1] == "--desktop"


def test_service_install_keeps_desktop_after_drop_install(agent_cli, enrolled_cli, policy_files,
                                                          agent_environ, monkeypatch, tmp_path):
    """After `drop install` (its manifest), `drop agent service install` rewrites the agent's
    shortcut and starts the agent with `--desktop` still on."""
    calls, started = [], []

    def fake_service_for(platform=sys.platform, *, environ, config_dir):
        svc = _startup(tmp_path, environ=dict(environ), config_dir=config_dir,
                       run=lambda argv, **kw: calls.append(argv) or ok(),
                       popen=lambda argv, **kw: started.append(argv))
        assert svc._desktop is None  # as `service_for` builds it
        return svc

    monkeypatch.setattr(service, "service_for", fake_service_for)
    manifest = Path(agent_environ["DROP_CONFIG_DIR"]) / "desktop" / "installed.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"version": 1, "send_to": True}), encoding="utf-8")
    r = agent_cli("agent", "service", "install", "--json")
    assert r.code == 0, r
    assert started[0][-1] == "--desktop"
    assert "--desktop'" in calls[0][-1]  # the shortcut's Arguments end with it


def test_a_powershell_error_in_the_oem_code_page_is_shortcut_failed(tmp_path):
    """M5 fix round 1: PowerShell 5.1 writes its errors in the OEM code page (a `Müller` path
    in cp850 holds 0x81, undefined in cp1252); they never crash `install`."""
    raw = "Cannot save C:\\Users\\M\u00fcller\\Drop agent.lnk".encode("cp850")

    def run(argv, **kw):
        stderr = raw.decode(kw.get("encoding") or "cp1252", kw.get("errors") or "strict") \
            if kw.get("text") else raw
        return subprocess.CompletedProcess(argv, 1, "", stderr)

    with pytest.raises(CliError) as e:
        _startup(tmp_path, run=run).install()
    assert (e.value.code, e.value.exit_code) == ("shortcut_failed", 5)


# --- 0.6.1: WScript.Shell saves only plain (ANSI) names ------------------------------------------

_QUOTES = "'\u2018\u2019\u201a\u201b"


def _unquote(literal: str) -> str:
    assert literal[0] in _QUOTES and literal[-1] in _QUOTES
    return __import__("re").sub(f"([{_QUOTES}])\\1", r"\1", literal[1:-1])


def test_each_shortcut_is_saved_under_a_plain_name_then_moved():
    """WScript.Shell cannot save (or open) a `.lnk` whose name holds a character outside the
    ANSI code page, such as the arrow of `Drop \u2192 name.lnk`: each shortcut is saved under a
    plain temporary name in its own folder, then moved to its name with `-LiteralPath`."""
    import ntpath
    import re

    from drop.agent.service import SAVING_LNK, ShortcutSpec, _ps_quote, shortcuts_script

    odd = "C:\\Users\\o'n \u2019q $x `b %p%\\SendTo"
    finals = [f"{odd}\\Drop \u2192 a.lnk", "C:\\S\\Drop \u2192 the feed.lnk",
              "C:\\Start\\Drop tray.lnk"]
    script = shortcuts_script([ShortcutSpec(f, "C:\\p.exe", "-P", "C:\\", "Drop")
                               for f in finals])
    literal = f"'(?:[^{_QUOTES}]|[{_QUOTES}]{{2}})*'"
    saved = [_unquote(m) for m in re.findall(rf"CreateShortcut\(({literal})\)", script)]
    assert len(saved) == 3 and len(set(saved)) == 3
    for temp, final in zip(saved, finals, strict=True):
        name = ntpath.basename(temp)
        assert name.isascii() and SAVING_LNK.fullmatch(name)
        assert ntpath.dirname(temp) == ntpath.dirname(final)
        t, f = _ps_quote(temp), _ps_quote(final)
        move = (f"try {{ Move-Item -LiteralPath {t} -Destination {f} -Force }} catch {{ "
                f"Remove-Item -LiteralPath {t} -Force -ErrorAction SilentlyContinue; throw }}")
        assert script.index(f"$s = $w.CreateShortcut({t})") < script.index(move)
        assert script.index("$s.Save()", script.index(t)) < script.index(move)
    code = _PS_LITERAL.sub("''", script)
    for piece in ("$x", "`", "%", "\u2019", "\u2192"):
        assert piece not in code
    assert code.count("$s.Save()") == 3 and code.count("Move-Item -LiteralPath") == 3
    assert shortcuts_script([ShortcutSpec(finals[0], "C:\\p.exe", "", "C:\\", "D")]) != \
        shortcuts_script([ShortcutSpec(finals[0], "C:\\p.exe", "", "C:\\", "D")])  # random
