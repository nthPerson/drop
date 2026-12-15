"""The agent as a per-user service, started at logon without a terminal: a `systemd --user` unit on
Linux, a Startup-folder shortcut on Windows (spec §6), both the user's own, never the system's.
Nothing depends on finding `drop` on `PATH`: both run the tool environment's own interpreter, `<python> -m drop.cli agent run`
(`~/.local/bin` is not on the `PATH` of a non-interactive SSH session, where these are installed).

Every outside command goes through the `run` (and on Windows `popen` and `kill`) the service is
built with, so tests never reach the real systemd or Startup folder.
"""
import getpass
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from typing import Any, Protocol

from drop.agent import policy as agent_policy
from drop.agent.files import agent_files
from drop.agent.lock import AgentLock
from drop.agent.status import read_status
from drop.cli.errors import EXIT_NOT_FOUND, EXIT_REFUSED, CliError
from drop.common import deny
from drop.common.fsops import write_atomically
from drop.common.timeutil import from_iso

UNIT_NAME = "drop-agent.service"
SHORTCUT_NAME = "Drop agent.lnk"
# What the unit carries from the installing environment, when set: where the configuration and
# token are (`drop.cli.config`), the home `agent.toml` paths are read against, and every
# variable the built-in deny list reads. Nothing else: no PATH, no token.
UNIT_ENVIRONMENT = tuple(dict.fromkeys(("DROP_CONFIG_DIR", "DROP_TOKEN_STORE", "HOME",
                                        "XDG_CONFIG_HOME",
                                        *(name for name, _ in deny.POSIX_VARIABLES))))
HEARTBEAT_FRESH_S = 90  # the agent writes one at least every 30 s while it runs
LOCK_WAIT_S = 10.0  # Windows may release a dead process's lock a little late
# Windows process creation flags (subprocess defines them on Windows only).
DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW = 0x00000008, 0x00000200, 0x08000000
# `-P`: the working folder (home, which deliveries write below) is never put on `sys.path`, so
# a `drop` folder there cannot stand in for the installed package.
_EXEC_ARGS = "-P -m drop.cli agent run --runs-as systemd"
_RUN_HINT = "Run the agent in a terminal instead: drop agent run"
_NOT_INSTALLED_HINT = "Install it: drop agent service install"


class Service(Protocol):
    def install(self) -> dict: ...
    def uninstall(self) -> dict: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def status(self) -> dict: ...


def heartbeat_age(status: Mapping[str, Any] | None, now: datetime) -> float | None:
    """Seconds since the status file's heartbeat; None when it has none that reads as a time."""
    beat = status.get("heartbeat_at") if status else None
    try:
        return (now - from_iso(beat)).total_seconds() if isinstance(beat, str) else None
    except ValueError:
        return None


# --- systemd ---------------------------------------------------------------------------------


def _unit_word(text: str, *, exec_line: bool = False) -> str:
    """`text` as one word of a unit file line: `%` (and on an `ExecStart` line `$`) doubled, and
    double-quoted with C escapes when it holds a space, a quote, a backslash or a control
    character, so no value can end the line or add a directive."""
    doubled = text.replace("%", "%%")
    if exec_line:
        doubled = doubled.replace("$", "$$")
    if not re.search(r"[\s'\";\\\x00-\x1f\x7f]", text):
        return doubled
    body = "".join(f"\\{c}" if c in '\\"' else
                   f"\\x{ord(c):02x}" if ord(c) < 0x20 or c == "\x7f" else c for c in doubled)
    return f'"{body}"'


def unit_variables(config_dir: Path | None) -> tuple[str, ...]:
    """`UNIT_ENVIRONMENT`, then each variable an `agent.toml` root or denied path in `config_dir`
    names (as Linux expands them). A file that cannot be read adds none: the agent refuses it
    anyway."""
    named: list[str] = []
    if config_dir is not None:
        try:
            cfg = agent_policy.read_config(Path(config_dir))
        except agent_policy.PolicyError:
            cfg = None
        if cfg is not None:
            for entry in [*cfg.roots.values(), *cfg.deny]:
                named += agent_policy.named_variables(entry, "linux")
    return tuple(dict.fromkeys([*UNIT_ENVIRONMENT, *named]))


def systemd_unit(python: Path, environ: Mapping[str, str],
                 variables: tuple[str, ...] = UNIT_ENVIRONMENT) -> str:
    """The user unit that runs the agent, carrying over each of `variables` that is set in
    `environ`: the user manager's environment is not the login shell's, and the agent must read
    its folders and deny list as `drop` does in a terminal. `python` is written as given: the
    tool environment's interpreter is a symlink, and its target does not see the tool's
    packages."""
    environment = [f"Environment={_unit_word(f'{name}={environ[name]}')}"
                   for name in variables if environ.get(name)]
    return "\n".join([
        "[Unit]",
        "Description=Drop agent (deliveries into this machine's folders)",
        "",
        "[Service]",
        f"ExecStart={_unit_word(python.as_posix(), exec_line=True)} {_EXEC_ARGS}",
        "Restart=on-failure",
        "RestartSec=10",
        "RestartPreventExitStatus=3 5",
        "Environment=PYTHONUNBUFFERED=1",
        *environment,
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ])


def _default_unit_dir(environ: Mapping[str, str]) -> Path:
    if environ.get("XDG_CONFIG_HOME"):
        return Path(environ["XDG_CONFIG_HOME"]) / "systemd" / "user"
    home = Path(environ["HOME"]) if environ.get("HOME") else Path.home()
    return home / ".config" / "systemd" / "user"


def _no_systemd() -> CliError:
    return CliError("no_systemd", "This machine has no systemd user manager to run the agent.",
                    exit_code=EXIT_REFUSED, hint=_RUN_HINT)


def _service_failed(what: str) -> CliError:
    return CliError("service_failed", f"systemctl could not {what} {UNIT_NAME}.",
                    exit_code=EXIT_REFUSED, hint=f"See why: systemctl --user status {UNIT_NAME}")


def _not_installed() -> CliError:
    return CliError("not_installed", "The agent service is not installed.",
                    exit_code=EXIT_NOT_FOUND, hint=_NOT_INSTALLED_HINT)


class SystemdUserService:
    def __init__(self, run: Callable[..., subprocess.CompletedProcess] | None = None,
                 unit_dir: Path | None = None, *, environ: Mapping[str, str] | None = None,
                 python: Path | None = None, config_dir: Path | None = None):
        self.environ = os.environ if environ is None else environ
        self.config_dir = config_dir  # its agent.toml may name more variables to carry
        self.run = subprocess.run if run is None else run
        self.unit_dir = _default_unit_dir(self.environ) if unit_dir is None else Path(unit_dir)
        self.python = Path(sys.executable) if python is None else python  # not resolved

    @property
    def unit_path(self) -> Path:
        return self.unit_dir / UNIT_NAME

    def _call(self, argv: list[str], fail: Callable[[], CliError]) -> str:
        try:
            done = self.run(argv, capture_output=True, text=True, check=False)
        except FileNotFoundError:
            raise _no_systemd() from None
        if done.returncode != 0:
            raise fail()
        return done.stdout or ""

    def _query(self, argv: list[str]) -> str | None:
        """The first word of a query's answer (these exit non-zero for "inactive" too); None
        when the command is missing or answers nothing that reads as a state."""
        try:
            done = self.run(argv, capture_output=True, text=True, check=False)
        except FileNotFoundError:
            return None
        word = (done.stdout or "").strip().split("\n")[0]
        return word if re.fullmatch(r"[a-z-]{1,40}", word) else None

    def install(self) -> dict:
        """Writes the unit when it changed, then reloads, enables and (re)starts it. The first
        command doubles as the check that a user manager exists: when it fails, the unit file is
        put back as it was."""
        text = systemd_unit(self.python, self.environ, unit_variables(self.config_dir))
        try:
            old: str | None = self.unit_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            old = None
        if old != text:
            self.unit_dir.mkdir(parents=True, exist_ok=True)
            write_atomically(self.unit_path, text, newline="\n")
        try:
            self._call(["systemctl", "--user", "daemon-reload"], _no_systemd)
        except CliError:
            if old is None:
                self.unit_path.unlink(missing_ok=True)
            elif old != text:
                write_atomically(self.unit_path, old, newline="\n")
            raise
        self._call(["systemctl", "--user", "enable", UNIT_NAME], lambda: _service_failed("enable"))
        self._call(["systemctl", "--user", "restart", UNIT_NAME],
                   lambda: _service_failed("start"))
        return self._report(True, True, f"Installed and started {UNIT_NAME} ({self.unit_path}).")

    def uninstall(self) -> dict:
        if not self.unit_path.exists():
            return self._report(False, False, "The agent service is not installed.")
        self._call(["systemctl", "--user", "disable", "--now", UNIT_NAME],
                   lambda: _service_failed("stop and disable"))
        self.unit_path.unlink(missing_ok=True)
        self._call(["systemctl", "--user", "daemon-reload"], _no_systemd)
        return self._report(False, False, f"Stopped and removed {UNIT_NAME}.")

    def start(self) -> None:
        if not self.unit_path.exists():
            raise _not_installed()
        self._call(["systemctl", "--user", "start", UNIT_NAME], lambda: _service_failed("start"))

    def stop(self) -> None:
        """Waits for the agent to stop, which can take as long as the delivery in hand."""
        if not self.unit_path.exists():
            raise _not_installed()
        self._call(["systemctl", "--user", "stop", UNIT_NAME], lambda: _service_failed("stop"))

    def status(self) -> dict:
        if not self.unit_path.exists():
            return self._report(False, False, "The agent service is not installed.")
        active = self._query(["systemctl", "--user", "is-active", UNIT_NAME])
        if active is None:
            raise _no_systemd()
        enabled = self._query(["systemctl", "--user", "is-enabled", UNIT_NAME]) or "unknown"
        detail = f"{UNIT_NAME} is {active} and {enabled}."
        user = self.environ.get("USER") or getpass.getuser()
        if self._query(["loginctl", "show-user", user, "-p", "Linger", "--value"]) == "no":
            detail += " Lingering is off: the agent stops when you log out."
        return self._report(active == "active", enabled == "enabled", detail)

    @staticmethod
    def _report(active: bool, enabled: bool, detail: str) -> dict:
        return {"service": "systemd", "active": active, "enabled": enabled, "detail": detail}


# --- Windows Startup folder ------------------------------------------------------------------


def _ps_quote(value: str) -> str:
    """A PowerShell single-quoted string. PowerShell ends one at any of its five single quotes
    (the ASCII one and four typographic ones), so each is doubled."""
    return "'" + re.sub("(['‘’‚‛])", r"\1\1", value) + "'"


def startup_shortcut_script(lnk: PureWindowsPath, target: PureWindowsPath, args: str,
                            workdir: PureWindowsPath) -> str:
    """One PowerShell command that writes the shortcut `lnk`, which runs `target args` in
    `workdir` minimised (`WindowStyle = 7`; `pythonw.exe` opens no window anyway)."""
    return ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut("
            f"{_ps_quote(str(lnk))}); "
            f"$s.TargetPath = {_ps_quote(str(target))}; "
            f"$s.Arguments = {_ps_quote(args)}; "
            f"$s.WorkingDirectory = {_ps_quote(str(workdir))}; "
            "$s.WindowStyle = 7; "
            "$s.Description = 'Drop agent'; "
            "$s.Save()")


class StartupService:
    """A shortcut in the user's Startup folder starts `pythonw.exe -P -m drop.cli agent run` at
    logon. Nothing supervises it: `start` launches it detached, `stop` ends the process the
    status file names, and only while the agent's lock is held (a lock this process can take
    means no agent runs, and the pid would be stale)."""

    def __init__(self, run: Callable[..., subprocess.CompletedProcess] | None = None,
                 popen: Callable[..., Any] | None = None, *, config_dir: Path,
                 environ: Mapping[str, str] | None = None, python: Path | None = None,
                 kill: Callable[[int, int], None] | None = None,
                 lock_wait_s: float = LOCK_WAIT_S, system_dir: str | None = None):
        self.environ = os.environ if environ is None else environ
        self._system_dir = system_dir  # tests; else asked of Windows (`system_dir`)
        self.run = subprocess.run if run is None else run
        self.popen = subprocess.Popen if popen is None else popen
        self.kill = os.kill if kill is None else kill  # TerminateProcess on Windows
        self.config_dir = Path(config_dir).resolve()  # as the agent at logon must find it
        self.files = agent_files(self.config_dir)
        self.python = Path(sys.executable) if python is None else python
        self.lock_wait_s = lock_wait_s

    @property
    def startup_dir(self) -> Path:
        if self.environ.get("DROP_STARTUP_DIR"):
            return Path(self.environ["DROP_STARTUP_DIR"])
        appdata = self.environ.get("APPDATA")
        if not appdata:
            raise CliError("no_startup_folder", "APPDATA is not set, so Drop cannot find the "
                           "Startup folder.", exit_code=EXIT_REFUSED, hint=_RUN_HINT)
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"

    @property
    def shortcut(self) -> Path:
        return self.startup_dir / SHORTCUT_NAME

    @property
    def target(self) -> Path:
        return self.python.with_name("pythonw.exe")

    @property
    def arguments(self) -> list[str]:
        """The agent's arguments. A shortcut cannot set environment variables, so it names the
        configuration folder in effect at install time, and the file token store when that is
        the one in use."""
        arguments = ["-P", "-m", "drop.cli", "agent", "run", "--runs-as", "startup",
                     "--config-dir", str(self.config_dir)]
        if self.environ.get("DROP_TOKEN_STORE") == "file":
            arguments += ["--token-store", "file"]
        return arguments

    @property
    def args(self) -> str:
        """`arguments` as the shortcut's command line, quoted as Windows splits it."""
        return subprocess.list2cmdline(self.arguments)

    @property
    def system_dir(self) -> str:
        """Windows' system folder (`System32`), from which system programs are run by absolute
        path: never found through the working folder or PATH."""
        found = self._system_dir
        if found is None and sys.platform == "win32":
            found = _windows_system_dir()
        if found is None:
            upper = {k.upper(): v for k, v in self.environ.items()}  # Windows ignores case
            root = upper.get("SYSTEMROOT")
            found = str(PureWindowsPath(root, "System32")) if root else None
        if found is None or not PureWindowsPath(found).is_absolute():
            raise CliError("no_system_folder", "Drop cannot find the Windows system folder.",
                           exit_code=EXIT_REFUSED, hint=_RUN_HINT)
        return found

    @property
    def powershell(self) -> str:
        return str(PureWindowsPath(self.system_dir, "WindowsPowerShell", "v1.0",
                                   "powershell.exe"))

    @property
    def workdir(self) -> str:
        return self.environ.get("USERPROFILE") or str(Path.home())

    def install(self) -> dict:
        script = startup_shortcut_script(PureWindowsPath(str(self.shortcut)),
                                         PureWindowsPath(str(self.target)), self.args,
                                         PureWindowsPath(self.workdir))
        try:
            done = self.run([self.powershell, "-NoProfile", "-NonInteractive", "-Command",
                             script], cwd=self.system_dir, capture_output=True, text=True,
                            check=False)
        except FileNotFoundError:
            done = None
        if done is None or done.returncode != 0:
            raise CliError("shortcut_failed", f"Drop could not write the shortcut "
                           f"{self.shortcut}.", exit_code=EXIT_REFUSED, hint=_RUN_HINT)
        self._end_running_agent()
        self._launch()
        return self._report(True, True, f"Installed {self.shortcut} and started the agent.")

    def uninstall(self) -> dict:
        self._end_running_agent()
        existed = self.shortcut.exists()
        self.shortcut.unlink(missing_ok=True)
        detail = f"Removed {self.shortcut}." if existed else "The agent service is not installed."
        return self._report(False, False, detail)

    def start(self) -> None:
        if not self.shortcut.exists():
            raise _not_installed()
        if not self._running():
            self._launch()

    def stop(self) -> None:
        self._end_running_agent()

    def status(self) -> dict:
        enabled, active = self.shortcut.exists(), self._running()
        detail = (f"The Startup shortcut {self.shortcut} is in place" if enabled
                  else "The Startup shortcut is not installed")
        if not active:
            return self._report(False, enabled, f"{detail}; no agent is running.")
        age = heartbeat_age(read_status(self.files.status), datetime.now(UTC))
        beat = "no heartbeat yet" if age is None else f"last heartbeat {max(0, round(age))} s ago"
        return self._report(True, enabled, f"{detail}; the agent is running ({beat}).")

    # --- the process ---------------------------------------------------------------------------

    def _launch(self) -> None:
        self.popen([str(self.target), *self.arguments], cwd=self.workdir,
                   env=dict(self.environ), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, close_fds=True,
                   creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW)

    def _lock_free(self) -> bool:
        """Takes the agent's lock and lets go of it at once: True when nothing held it."""
        lock = AgentLock(self.files.lock)
        if not lock.acquire():
            return False
        lock.release()
        return True

    def _running(self) -> bool:
        return not self._lock_free()

    def _end_running_agent(self) -> None:
        """Ends the agent that holds the lock, if one does, and waits (briefly) for its lock to
        be free."""
        if self._lock_free():
            return
        status = read_status(self.files.status) or {}
        pid = status.get("pid")
        if (not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or pid == os.getpid()
                or status.get("stopped_at")):
            raise CliError("cannot_stop", "An agent is running, but its status file does not say "
                           "which process it is.", exit_code=EXIT_REFUSED,
                           hint="Sign out of Windows and back in, or end the pythonw.exe "
                                "process that runs drop in Task Manager.")
        try:
            self.kill(pid, signal.SIGTERM)
        except OSError:
            pass  # it has ended already
        deadline = time.monotonic() + self.lock_wait_s
        while not self._lock_free():
            if time.monotonic() >= deadline:
                raise CliError("still_running", "The agent did not stop.",
                               exit_code=EXIT_REFUSED, hint="Try again in a moment.")
            time.sleep(0.1)

    @staticmethod
    def _report(active: bool, enabled: bool, detail: str) -> dict:
        return {"service": "startup", "active": active, "enabled": enabled, "detail": detail}


def _windows_system_dir() -> str | None:
    import ctypes  # Windows only

    buffer = ctypes.create_unicode_buffer(260)
    length = ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
    return buffer.value if 0 < length < len(buffer) else None


def service_for(platform: str = sys.platform, *, environ: Mapping[str, str],
                config_dir: Path) -> Service:
    """The service for this platform: systemd on Linux, the Startup folder on Windows."""
    if platform.startswith("linux"):
        return SystemdUserService(environ=environ, config_dir=config_dir)
    if platform == "win32":
        return StartupService(environ=environ, config_dir=config_dir)
    raise CliError("no_service", "Drop cannot install the agent as a service on this system.",
                   exit_code=EXIT_REFUSED, hint=_RUN_HINT)
