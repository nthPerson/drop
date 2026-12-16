"""The agent as a per-user service, started at logon without a terminal: a `systemd --user` unit on
Linux, a Startup-folder shortcut on Windows (spec §6), both the user's own, never the system's.
Nothing depends on finding `drop` on `PATH`: both run the tool environment's own interpreter, `<python> -m drop.cli agent run`
(`~/.local/bin` is not on the `PATH` of a non-interactive SSH session, where these are installed).

Every outside command goes through the `run` (and on Windows `popen` and `kill`) the service is
built with, so tests never reach the real systemd or Startup folder.
"""
import os
import re
import secrets
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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
# The agent's `started_at` is taken just after its process starts, and is cut to the second.
# So its process is created at most a second after it (2 s allows for the cut), and before it by
# the time Python takes to start and import Drop, which at logon on a busy, cold machine can be
# long: 300 s. A reused pid belongs to a process created after the agent's had ended, so later.
CREATED_AFTER_START_S = 2
CREATED_BEFORE_START_S = 300
MAX_PID = 2 ** 32 - 1  # a Windows process id is a DWORD
# Windows process creation flags (subprocess defines them on Windows only).
DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW = 0x00000008, 0x00000200, 0x08000000
# `-P`: the working folder (home, which deliveries write below) is never put on `sys.path`, so
# a `drop` folder there cannot stand in for the installed package.
_EXEC_ARGS = "-P -m drop.cli agent run --runs-as systemd"
_RUN_HINT = "Run the agent in a terminal instead: drop agent run"
_NOT_INSTALLED_HINT = "Install it: drop agent service install"


class Service(Protocol):
    """Each action returns the report `drop agent service` prints."""

    def install(self) -> dict: ...
    def uninstall(self) -> dict: ...
    def start(self) -> dict: ...
    def stop(self) -> dict: ...
    def status(self) -> dict: ...


def _lock_free(files: Any) -> bool:
    """Takes the agent's lock and lets go of it at once: True when nothing held it."""
    lock = AgentLock(files.lock)
    if not lock.acquire():
        return False
    lock.release()
    return True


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
        # On a stop the agent first finishes the delivery in hand; systemd's 90 s could cut it
        # off. Ten minutes is a claim's lifetime, after which the server requeues it anyway.
        "TimeoutStopSec=600",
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


def posix_uid() -> int:
    """This process's user id. `os.getuid` exists on POSIX only, so it is looked up here, when
    called, never at import."""
    return os.getuid()


class SystemdUserService:
    def __init__(self, run: Callable[..., subprocess.CompletedProcess] | None = None,
                 unit_dir: Path | None = None, *, environ: Mapping[str, str] | None = None,
                 python: Path | None = None, config_dir: Path | None = None,
                 uid: Callable[[], int] | None = None):
        self.environ = os.environ if environ is None else environ
        self.config_dir = config_dir  # its agent.toml may name more variables to carry
        self.uid = posix_uid if uid is None else uid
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
        put back as it was. An agent running outside the unit (in a terminal) is refused first:
        the unit's own would exit `already_running` and stay stopped."""
        if self.config_dir is not None and not _lock_free(agent_files(self.config_dir)):
            active = self._query(["systemctl", "--user", "is-active", UNIT_NAME])
            if active is None:  # no user manager: that is the cause to report
                raise _no_systemd()
            if active != "active":  # an active unit's own agent is replaced by the restart
                raise CliError("already_running", "An agent is running outside the service, "
                               "such as drop agent run in a terminal; it must be stopped first.",
                               exit_code=EXIT_REFUSED,
                               hint="Stop it (Ctrl-C where it runs), then run drop agent "
                                    "service install again.")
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

    def start(self) -> dict:
        if not self.unit_path.exists():
            raise _not_installed()
        self._call(["systemctl", "--user", "start", UNIT_NAME], lambda: _service_failed("start"))
        return self.status()

    def stop(self) -> dict:
        """Waits for the agent to stop, which can take as long as the delivery in hand."""
        if not self.unit_path.exists():
            raise _not_installed()
        self._call(["systemctl", "--user", "stop", UNIT_NAME], lambda: _service_failed("stop"))
        return self.status()

    def status(self) -> dict:
        if not self.unit_path.exists():
            return self._report(False, False, "The agent service is not installed.")
        active = self._query(["systemctl", "--user", "is-active", UNIT_NAME])
        if active is None:
            raise _no_systemd()
        enabled = self._query(["systemctl", "--user", "is-enabled", UNIT_NAME]) or "unknown"
        detail = f"{UNIT_NAME} is {active} and {enabled}."
        uid = str(self.uid())  # not $USER: a name starting with - would read as an option
        if self._query(["loginctl", "show-user", uid, "-p", "Linger", "--value"]) == "no":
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


MAX_SHORTCUTS_PER_SCRIPT = 12  # keeps each PowerShell command line far below Windows' limit
# Where `drop install` records what it wrote (`drop.desktop.install`); its presence means the
# agent's shortcut runs `--desktop`.
DESKTOP_MANIFEST = ("desktop", "installed.json")
_CONTROL = re.compile("[\x00-\x1f\x7f]")
# WScript.Shell can neither save nor open a `.lnk` whose name holds a character outside the
# ANSI code page (the arrow of `Drop → name.lnk`): each shortcut is saved under a plain name of
# this shape in its own folder, then moved to its name. A run that dies in between leaves one
# behind, which `drop install`, `drop uninstall` and the agent's refresh remove.
SAVING_LNK = re.compile(r"drop-saving-[0-9a-f]{8}\.lnk", re.IGNORECASE)


def saving_path(lnk: object) -> str:
    """A fresh plain temporary name for `lnk`, in `lnk`'s folder (either separator)."""
    text = str(lnk)
    cut = max(text.rfind("\\"), text.rfind("/"))
    if cut < 0:
        raise ValueError("a shortcut's path names its folder")
    return f"{text[:cut + 1]}drop-saving-{secrets.token_hex(4)}.lnk"


@dataclass(frozen=True)
class ShortcutSpec:
    """One `.lnk` file: it runs `target args` in `workdir`. `icon` is an `IconLocation`
    (`path,index`), `hotkey` a `WScript.Shell` hotkey such as `CTRL+ALT+D`, `window_style` 7
    (minimised; `pythonw.exe` opens no window anyway)."""
    lnk: PureWindowsPath | Path | str
    target: PureWindowsPath | Path | str
    args: str
    workdir: PureWindowsPath | Path | str
    description: str
    icon: str | None = None
    hotkey: str | None = None
    window_style: int = 7


def _value(value: object) -> str:
    """A shortcut's value for `_ps_quote`: refused when it holds a control character, which no
    Windows path and no argument Drop writes can hold."""
    text = str(value)
    if _CONTROL.search(text):
        raise ValueError("a shortcut value holds a control character")
    return _ps_quote(text)


def shortcuts_script(specs: Sequence[ShortcutSpec]) -> str:
    """One PowerShell command that writes each of `specs` (1 to `MAX_SHORTCUTS_PER_SCRIPT`)
    through one `WScript.Shell`: saved under a plain name (`saving_path`), then moved to its own
    name with `Move-Item -LiteralPath`; a failed move removes the plain one. Every value is a
    single-quoted literal (`_ps_quote`), so none can run anything; the window style is an int.
    The first error stops the script, so it exits non-zero."""
    if not 1 <= len(specs) <= MAX_SHORTCUTS_PER_SCRIPT:
        raise ValueError(f"1 to {MAX_SHORTCUTS_PER_SCRIPT} shortcuts per script")
    parts = ["$ErrorActionPreference = 'Stop'", "$w = New-Object -ComObject WScript.Shell"]
    for spec in specs:
        style = int(spec.window_style)
        if style not in (1, 3, 7):
            raise ValueError("window_style is 1, 3 or 7")
        final, temp = _value(spec.lnk), _value(saving_path(spec.lnk))
        parts += [f"$s = $w.CreateShortcut({temp})",
                  f"$s.TargetPath = {_value(spec.target)}",
                  f"$s.Arguments = {_value(spec.args)}",
                  f"$s.WorkingDirectory = {_value(spec.workdir)}",
                  f"$s.WindowStyle = {style}",
                  f"$s.Description = {_value(spec.description)}"]
        if spec.icon is not None:
            parts.append(f"$s.IconLocation = {_value(spec.icon)}")
        if spec.hotkey is not None:
            parts.append(f"$s.Hotkey = {_value(spec.hotkey)}")
        move = (f"try {{ Move-Item -LiteralPath {temp} -Destination {final} -Force }} catch {{ "
                f"Remove-Item -LiteralPath {temp} -Force -ErrorAction SilentlyContinue; throw }}")
        parts += ["$s.Save()", move]
    return "; ".join(parts)


def startup_shortcut_script(lnk: PureWindowsPath, target: PureWindowsPath, args: str,
                            workdir: PureWindowsPath) -> str:
    """One PowerShell command that writes the shortcut `lnk`, which runs `target args` in
    `workdir` minimised (`WindowStyle = 7`; `pythonw.exe` opens no window anyway)."""
    return shortcuts_script([ShortcutSpec(lnk, target, args, workdir, "Drop agent")])


class StartupService:
    """A shortcut in the user's Startup folder starts `pythonw.exe -P -m drop.cli agent run` at
    logon. Nothing supervises it: `start` launches it detached, and `stop` ends the process the
    status file names, only while the agent's lock is held (a lock this process can take means no
    agent runs), only an agent started from the shortcut (`runs_as` `startup`; one in a terminal
    is left alone), and only once `terminate` has proven that process to be that agent."""

    def __init__(self, run: Callable[..., subprocess.CompletedProcess] | None = None,
                 popen: Callable[..., Any] | None = None, *, config_dir: Path,
                 environ: Mapping[str, str] | None = None, python: Path | None = None,
                 terminate: Callable[[int, datetime, tuple[str, ...]], bool] | None = None,
                 lock_wait_s: float = LOCK_WAIT_S, system_dir: str | None = None,
                 desktop: bool | None = None):
        self._desktop = desktop  # None: whether `drop install` has run (its manifest exists)
        self.environ = os.environ if environ is None else environ
        self._system_dir = system_dir  # tests; else asked of Windows (`system_dir`)
        self.run = subprocess.run if run is None else run
        self.popen = subprocess.Popen if popen is None else popen
        self.terminate = terminate_if_agent if terminate is None else terminate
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
    def images(self) -> tuple[str, ...]:
        """The programs a running agent of this tool environment can be: `pythonw.exe` and
        `python.exe` beside `sys.executable`, and beside the base interpreter, which a virtual
        environment's launcher on Windows starts as a child that is the agent's own process.
        Each also with links resolved: Windows names a process by its resolved program, and uv
        reaches its interpreters through a link (`cpython-3.12-…` for `cpython-3.12.15-…`)."""
        folders = [self.python.parent]
        base = getattr(sys, "_base_executable", None)
        if base and self.python == Path(sys.executable):
            folders.append(Path(base).parent)
        paths = [str(folder / name) for folder in folders for name in ("pythonw.exe", "python.exe")]
        return tuple(dict.fromkeys([*paths, *(os.path.realpath(p) for p in paths)]))

    @property
    def arguments(self) -> list[str]:
        """The agent's arguments. A shortcut cannot set environment variables, so it names the
        configuration folder in effect at install time, and the file token store when that is
        the one in use; `--desktop` last when `desktop`."""
        arguments = ["-P", "-m", "drop.cli", "agent", "run", "--runs-as", "startup",
                     "--config-dir", str(self.config_dir)]
        if self.environ.get("DROP_TOKEN_STORE") == "file":
            arguments += ["--token-store", "file"]
        if self.desktop:
            arguments.append("--desktop")
        return arguments

    @property
    def desktop(self) -> bool:
        """Whether the agent runs with `--desktop`: as built, else when `drop install` has
        recorded its manifest, so `drop agent service install` keeps what `drop install` set."""
        if self._desktop is not None:
            return self._desktop
        return self.config_dir.joinpath(*DESKTOP_MANIFEST).is_file()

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

    def _check_target(self) -> None:
        if not self.target.is_file():
            raise CliError("no_service", f"Drop cannot find {self.target}, which runs the agent "
                           "without a window.", exit_code=EXIT_REFUSED, hint=_RUN_HINT)

    def install(self) -> dict:
        """Ends a running agent first (every refusal comes there, before anything is written:
        whether it may be ended can only be judged at that moment), then writes the shortcut and
        starts the new agent."""
        self._check_target()
        powershell, system_dir = self.powershell, self.system_dir  # refusals come before ending
        ended = self._end_running_agent()
        script = startup_shortcut_script(PureWindowsPath(str(self.shortcut)),
                                         PureWindowsPath(str(self.target)), self.args,
                                         PureWindowsPath(self.workdir))
        try:
            done = self.run([powershell, "-NoProfile", "-NonInteractive", "-Command", script],
                            cwd=system_dir, capture_output=True, text=True,
                            errors="replace", check=False)  # errors: the OEM code page
        except FileNotFoundError:
            done = None
        if done is None or done.returncode != 0:
            stopped = " The agent that was running has been stopped." if ended else ""
            raise CliError("shortcut_failed", f"Drop could not write the shortcut "
                           f"{self.shortcut}.{stopped}", exit_code=EXIT_REFUSED, hint=_RUN_HINT)
        self._launch()
        return self._report(True, True, f"Installed {self.shortcut} and started the agent.")

    def uninstall(self) -> dict:
        self._end_running_agent()
        existed = self.shortcut.exists()
        self.shortcut.unlink(missing_ok=True)
        detail = f"Removed {self.shortcut}." if existed else "The agent service is not installed."
        return self._report(False, False, detail)

    def start(self) -> dict:
        """Launches the agent unless one runs. The report after a launch is not a probe of the
        lock: the new agent is still starting, and a probe could take the lock just as it tries
        to, which it would read as another agent running."""
        if not self.shortcut.exists():
            raise _not_installed()
        if self._running():
            return self.status()
        self._launch()
        return self._report(True, True, "Started the agent.")

    def stop(self) -> dict:
        self._end_running_agent()
        return self.status()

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
        self._check_target()
        try:
            self.popen([str(self.target), *self.arguments], cwd=self.workdir,
                       env=dict(self.environ), stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                       creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
                       | CREATE_NO_WINDOW)
        except OSError as error:
            raise CliError("no_service", f"Drop could not start {self.target} "
                           f"({type(error).__name__}).", exit_code=EXIT_REFUSED,
                           hint=_RUN_HINT) from None

    def _lock_free(self) -> bool:
        return _lock_free(self.files)

    def _running(self) -> bool:
        return not self._lock_free()

    def _end_running_agent(self) -> bool:
        """Ends the agent that holds the lock, if one does (True), and waits (briefly) for its
        lock to be free. TerminateProcess never lets it write `stopped_at`, so the status file's
        pid is stale after every stop until the next run writes its own: the process is proven
        to be the agent before it is ended (`terminate`)."""
        if self._lock_free():
            return False
        status = read_status(self.files.status)
        hint = ("Try again in a minute (an agent that has just started may not have written "
                "its status yet). If it still fails, sign out of Windows and back in, or end the "
                "pythonw.exe process that runs drop in Task Manager.")
        unknown = CliError("cannot_stop", "An agent is running, but it could not be identified "
                           "as the agent this service started.", exit_code=EXIT_REFUSED,
                           hint=hint)
        if status is None:
            raise CliError("cannot_stop", "An agent is running, but its status file is missing "
                           "or unreadable, so it could not be identified.",
                           exit_code=EXIT_REFUSED, hint=hint)
        if status.get("runs_as") == "foreground":
            raise CliError("cannot_stop", "An agent is running in a terminal (drop agent run), "
                           "not from the Startup shortcut; it is left alone.",
                           exit_code=EXIT_REFUSED, hint="Stop it where it runs (Ctrl-C).")
        pid, started_at = status.get("pid"), _time(status.get("started_at"))
        if (not isinstance(pid, int) or isinstance(pid, bool) or not 1 <= pid <= MAX_PID
                or pid == os.getpid() or started_at is None or status.get("stopped_at")
                or status.get("runs_as") != "startup"):
            raise unknown
        try:
            ended = self.terminate(pid, started_at, self.images)
        except OSError as error:
            if self._lock_free():
                return True  # it ended on its own meanwhile
            raise CliError("cannot_stop", "The running agent was identified, but Windows "
                           f"refused to end it ({type(error).__name__}).",
                           exit_code=EXIT_REFUSED, hint=hint) from None
        if not ended:
            if self._lock_free():
                return True  # it ended on its own meanwhile
            raise unknown
        deadline = time.monotonic() + self.lock_wait_s
        while not self._lock_free():
            if time.monotonic() >= deadline:
                raise CliError("still_running", "The agent did not stop.",
                               exit_code=EXIT_REFUSED, hint="Try again in a moment.")
            time.sleep(0.1)
        return True

    @staticmethod
    def _report(active: bool, enabled: bool, detail: str) -> dict:
        return {"service": "startup", "active": active, "enabled": enabled, "detail": detail}


def _time(value: object) -> datetime | None:
    try:
        return from_iso(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _image_key(path: str) -> str:
    return str(PureWindowsPath(path)).casefold()


def is_agent_process(image: str, created: datetime, started_at: datetime,
                     images: tuple[str, ...]) -> bool:
    """Whether a process with program `image`, created at `created`, is the agent whose status
    file says it began at `started_at`: one of `images` (compared as Windows compares paths),
    and created within the bounds `CREATED_*_S` describe."""
    if _image_key(image) not in {_image_key(i) for i in images}:
        return False
    return (started_at - timedelta(seconds=CREATED_BEFORE_START_S) <= created
            <= started_at + timedelta(seconds=CREATED_AFTER_START_S))


def terminate_if_agent(pid: int, started_at: datetime, images: tuple[str, ...]) -> bool:
    """Ends process `pid` when `is_agent_process` says it is the agent; False, ending nothing,
    when it is not, cannot be opened or has gone; `OSError` when it is the agent but Windows
    refuses to end it. One handle serves the check and the termination, so the pid cannot be
    reused by another process in between. Windows only."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # a private instance
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                                    wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    process_terminate, process_query_limited_information = 0x0001, 0x1000
    handle = kernel32.OpenProcess(process_query_limited_information | process_terminate, False,
                                  pid)
    if not handle:
        return False
    try:
        size = wintypes.DWORD(32768)
        name = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size)):
            return False
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
            return False
        ticks = times[0].dwHighDateTime << 32 | times[0].dwLowDateTime  # 100 ns since 1601
        created = datetime(1601, 1, 1, tzinfo=UTC) + timedelta(microseconds=ticks // 10)
        if not is_agent_process(name.value, created, started_at, images):
            return False
        if not kernel32.TerminateProcess(handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())
        return True
    finally:
        kernel32.CloseHandle(handle)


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
