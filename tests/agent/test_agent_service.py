"""The agent as a per-user service (`drop.agent.service`) and its three `drop doctor` checks.

Nothing here reaches the real machine: every systemctl, loginctl and PowerShell call goes to a
recording `run` stub, every start to a recording `popen` stub, every kill to a recording `kill`
stub; unit files, shortcuts, locks and status files live under `tmp_path`. An autouse fixture
makes the real `subprocess.run` and `subprocess.Popen` fail the test if anything calls them
(the Windows-only shortcut test runs PowerShell for real, into `tmp_path`)."""
import json
import os
import subprocess
import sys
from datetime import timedelta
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
PYTHON = Path("/home/o/.local/share/uv/tools/nth-drop/bin/python")
SYSTEM32 = r"C:\Windows\System32"


def ok(stdout: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


@pytest.fixture(autouse=True)
def no_real_processes(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test reached the real subprocess module")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)


def test_systemd_unit_text():
    unit = systemd_unit(Path("/home/o/.local/share/uv/tools/nth-drop/bin/python"), {})
    assert ("ExecStart=/home/o/.local/share/uv/tools/nth-drop/bin/python -P -m drop.cli agent run "
            "--runs-as systemd") in unit
    assert "RestartPreventExitStatus=3 5" in unit and "WantedBy=default.target" in unit
    assert "Environment=DROP_CONFIG_DIR" not in unit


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

    write_status(path, **{"pid": os.getpid(), "runs_as": "startup", "connected": True,
                          "heartbeat_at": now_utc(), **fields})


def _startup(tmp_path, *, environ=None, run=None, popen=None, kill=None, config_dir=None):
    environ = {"DROP_STARTUP_DIR": str(tmp_path / "Startup"), "USERPROFILE": str(tmp_path),
               **(environ or {})}
    return StartupService(run=run or (lambda argv, **kw: ok()),
                          popen=popen or (lambda argv, **kw: None),
                          kill=kill or (lambda pid, sig: None), environ=environ,
                          config_dir=config_dir or tmp_path / "cfg", lock_wait_s=0.5,
                          system_dir=SYSTEM32)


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
def test_startup_install_creates_the_shortcut(tmp_path, monkeypatch):
    monkeypatch.setenv("DROP_STARTUP_DIR", str(tmp_path))
    monkeypatch.delenv("DROP_TOKEN_STORE", raising=False)
    started = []
    svc = StartupService(run=REAL_RUN, popen=lambda argv, **kw: started.append((argv, kw)),
                         environ=dict(os.environ), config_dir=tmp_path / "cfg")
    assert PureWindowsPath(svc.powershell).is_absolute()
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

    report = SystemdUserService(run=run, unit_dir=tmp_path, environ={"USER": "o"}).status()
    assert report["service"] == "systemd" and report["active"] and report["enabled"]
    assert "Lingering is off: the agent stops when you log out." in report["detail"]
    assert calls[:2] == [["systemctl", "--user", "is-active", "drop-agent.service"],
                         ["systemctl", "--user", "is-enabled", "drop-agent.service"]]
    assert calls[2][:2] == ["loginctl", "show-user"] and calls[2][-3:] == ["-p", "Linger",
                                                                           "--value"]
    answers["show-user"] = "yes\n"
    assert "Lingering" not in SystemdUserService(run=run, unit_dir=tmp_path).status()["detail"]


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
    _status_at(files.status, pid=4242)
    killed = []
    held = AgentLock(files.lock)

    def kill(pid, sig):
        killed.append(pid)
        held.release()  # the agent ends, and its lock with it

    svc = _startup(tmp_path, kill=kill)
    svc.stop()
    assert killed == []  # nothing held the lock: nothing runs
    assert held.acquire()
    svc.stop()
    assert killed == [4242]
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
            _startup(tmp_path).stop()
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
            _startup(tmp_path, kill=lambda pid, sig: killed.append(pid)).stop()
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
        return SystemdUserService(run=run, unit_dir=tmp_path / "units", environ=environ)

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
