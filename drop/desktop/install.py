"""`drop install` and `drop uninstall` on Windows: the desktop for this user only (no
administrator, nothing outside the user's profile and `HKCU`).

`plan` works out everything that will be written, purely; `install` writes it through three
seams: `run` (PowerShell, which writes the shortcuts), `reg` (two `HKCU` keys) and `launch` (the
agent and the tray, detached). What it writes is recorded first in the manifest
`<config_dir>/desktop/installed.json`, so a failed install can be undone. Every path goes into a
PowerShell script as a single-quoted literal (`service.shortcuts_script`) and into a command line
through `subprocess.list2cmdline`. The one part of any of it that came from the server is a
machine's name in `Drop → <name>.lnk`, and only a name `MACHINE_NAME` accepts whole.

`uninstall` trusts fixed places, not the manifest: it deletes a recorded shortcut only when it
is a `.lnk` directly inside the user's Startup, `Programs\\Drop` or SendTo folder, and the two
registry keys by their fixed names."""

from __future__ import annotations

import json
import logging
import ntpath
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

from drop.agent.files import agent_files
from drop.agent.lock import AgentLock
from drop.agent.service import (
    CREATE_NEW_PROCESS_GROUP,
    CREATE_NO_WINDOW,
    DESKTOP_MANIFEST,
    DETACHED_PROCESS,
    MAX_SHORTCUTS_PER_SCRIPT,
    SAVING_LNK,
    SHORTCUT_NAME,
    ShortcutSpec,
    StartupService,
    shortcuts_script,
)
from drop.cli.errors import EXIT_REFUSED, EXIT_USAGE, CliError
from drop.common.destinations import MACHINE_NAME
from drop.common.fsops import is_link_like, write_atomically
from drop.desktop import icons

log = logging.getLogger("drop.desktop.install")

MANIFEST_VERSION = 1
DESKTOP_DIR, MANIFEST = DESKTOP_MANIFEST
MAX_MANIFEST_BYTES = 1024 * 1024
# Every update of the manifest (install, uninstall, the agent's refresh) holds this lock.
MANIFEST_LOCK = "installed.lock"
MANIFEST_WAIT_S = 30.0  # install and uninstall; the agent waits `sendto.REFRESH_WAIT_S`
ICO_NAME, PNG_NAME = "drop.ico", "drop.png"
DEFAULT_HOTKEY = "CTRL+ALT+D"
HOTKEY = re.compile(r"(?i)(ctrl\+alt|ctrl\+shift|alt\+shift|ctrl\+alt\+shift)\+"
                    r"([a-z0-9]|f([1-9]|1[0-2]))")
SHORTCUT_TIMEOUT_S = 60  # one PowerShell writing shortcuts; past it, a failure
TRAY_CLASS = "NthDropTray"
TRAY_WAIT_S = 10.0
PROTOCOL_KEY = "Software\\Classes\\nth-drop"
APP_ID_KEY = "Software\\Classes\\AppUserModelId\\nth.Drop"
REGISTRY_KEYS = (PROTOCOL_KEY, APP_ID_KEY)
TRAY_LNK, FEED_LNK, CLIP_LNK = "Drop tray.lnk", "Drop.lnk", "Drop clip.lnk"
SENDTO_PREFIX = "Drop \u2192 "
SENDTO_FEED_LNK = SENDTO_PREFIX + "the feed.lnk"
MAX_SENDTO_MACHINES = 32
AGAIN_HINT = "Run drop install again; drop uninstall removes what was written."
_DETACHED = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW


def path_key(path: object) -> str:
    """`path` as Windows compares paths (case and separators ignored, `.` and `..` resolved):
    the same on Linux, where the tests run."""
    return ntpath.normcase(ntpath.normpath(str(path)))


def parse_hotkey(keys: str) -> str:
    """`keys` upper-cased when it is one of the hotkeys Drop accepts (`HOTKEY`); else `usage`."""
    if not HOTKEY.fullmatch(keys):
        raise CliError("usage", "The hotkey must be Ctrl+Alt, Ctrl+Shift, Alt+Shift or "
                       "Ctrl+Alt+Shift, then a letter, a digit or F1 to F12.",
                       exit_code=EXIT_USAGE, hint="For example: drop install --hotkey ctrl+alt+d")
    return keys.upper()


class Registry(Protocol):
    """`HKCU`, the only hive Drop writes. `name` "" is a key's default value."""

    def set(self, key: str, name: str, value: str) -> None: ...
    def delete_tree(self, key: str) -> None: ...


class WinRegistry:
    """The real `HKCU` (`winreg`, imported when called). Values are `REG_SZ`, never expanded."""

    def set(self, key: str, name: str, value: str) -> None:
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)

    def delete_tree(self, key: str) -> None:
        """Deletes `key` and every key below it; nothing when it is missing."""
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0,
                                winreg.KEY_READ | winreg.KEY_WRITE) as k:
                while True:
                    try:
                        sub = winreg.EnumKey(k, 0)
                    except OSError:  # no more subkeys
                        break
                    self.delete_tree(f"{key}\\{sub}")
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
        except FileNotFoundError:
            return


@dataclass
class Seams:
    """What `install` and `uninstall` reach the machine through; tests pass fakes."""
    run: Callable[..., subprocess.CompletedProcess]
    reg: Registry
    launch: Callable[..., Any]
    post_close: Callable[[str], bool]
    python: Path | None = None  # the tool's interpreter; `sys.executable` when None
    sleep: Callable[[float], None] = field(default=time.sleep)


@dataclass(frozen=True)
class Layout:
    """Where everything goes for this user, and what every shortcut and command runs."""
    config_dir: Path
    target: Path  # pythonw.exe beside the tool's interpreter (`StartupService.target`)
    workdir: str
    startup: Path
    programs: Path  # ...\Start Menu\Programs\Drop
    sendto: Path
    token_file: bool

    @classmethod
    def build(cls, config_dir: Path, environ: Mapping[str, str], python: Path | None = None,
              *, token_file: bool | None = None) -> Layout:
        service = StartupService(config_dir=config_dir, environ=environ, python=python)
        appdata = environ.get("APPDATA")
        if not appdata:
            raise CliError("no_startup_folder", "APPDATA is not set, so Drop cannot find the "
                           "Start Menu.", exit_code=EXIT_REFUSED)
        windows = Path(os.path.normpath(appdata)) / "Microsoft" / "Windows"
        if token_file is None:
            token_file = environ.get("DROP_TOKEN_STORE") == "file"
        return cls(service.config_dir, service.target, service.workdir,
                   Path(os.path.normpath(service.startup_dir)),
                   windows / "Start Menu" / "Programs" / "Drop", windows / "SendTo", token_file)

    @property
    def cfg_args(self) -> list[str]:
        """`CFG`: a shortcut or a registry command cannot set environment variables."""
        args = ["--config-dir", str(self.config_dir)]
        return args + ["--token-store", "file"] if self.token_file else args

    @property
    def desktop_dir(self) -> Path:
        return self.config_dir / DESKTOP_DIR

    @property
    def manifest(self) -> Path:
        return self.desktop_dir / MANIFEST

    @property
    def icon(self) -> str:
        return f"{self.desktop_dir / ICO_NAME},0"

    @property
    def folders(self) -> tuple[Path, ...]:
        return self.startup, self.programs, self.sendto

    def spec(self, lnk: Path, command: Sequence[str], description: str,
             hotkey: str | None = None) -> ShortcutSpec:
        """A shortcut that runs `PY -P -m drop.desktop <command>`."""
        args = subprocess.list2cmdline(["-P", "-m", "drop.desktop", *command])
        return ShortcutSpec(lnk, self.target, args, self.workdir, description, icon=self.icon,
                            hotkey=hotkey)

    def send_spec(self, machine: str | None) -> ShortcutSpec:
        """"Send to" the feed (`machine` None) or to `machine`, a `MACHINE_NAME` already."""
        if machine is None:
            return self.spec(self.sendto / SENDTO_FEED_LNK, ["send", *self.cfg_args, "--feed",
                                                             "--"], "Send to your Drop feed")
        return self.spec(self.sendto / f"{SENDTO_PREFIX}{machine}.lnk",
                         ["send", *self.cfg_args, "--to", machine, "--"],
                         f"Send to {machine} through Drop")

    def own_name(self, folder: Path, name: str) -> bool:
        """Whether `name` is one Drop gives a shortcut in `folder`: `Drop agent.lnk` and
        `Drop tray.lnk` in Startup, `Drop.lnk` and `Drop clip.lnk` in `Programs\\Drop`,
        `Drop → the feed.lnk` and `Drop → <MACHINE_NAME>.lnk` in SendTo."""
        key, where = ntpath.normcase(name), path_key(folder)
        names = {path_key(self.startup): (SHORTCUT_NAME, TRAY_LNK),
                 path_key(self.programs): (FEED_LNK, CLIP_LNK),
                 path_key(self.sendto): (SENDTO_FEED_LNK,)}.get(where, ())
        if key in {ntpath.normcase(n) for n in names}:
            return True
        prefix = ntpath.normcase(SENDTO_PREFIX)
        return (where == path_key(self.sendto) and key.startswith(prefix) and key.endswith(".lnk")
                and MACHINE_NAME.fullmatch(key[len(prefix):-len(".lnk")]) is not None)

    def known(self, recorded: object, folders: Sequence[Path] | None = None) -> Path | None:
        """`recorded` as a path Drop may delete: directly inside one of `folders` (the Startup,
        `Programs\\Drop` and SendTo folders) and named as Drop names its shortcut there
        (`own_name`); else None. Folders are compared as Windows compares them."""
        if not isinstance(recorded, str) or "\x00" in recorded:
            return None
        path = Path(recorded)
        if not path.is_absolute() or ".." in path.parts or ":" in path.name:
            return None
        parent = path_key(path.parent)
        for folder in folders or self.folders:
            if path_key(folder) == parent and self.own_name(folder, path.name):
                return path
        return None


def protocol_command(layout: Layout) -> str:
    """What Windows runs for a `nth-drop:` URI: `dropw handle CFG -- "%1"`."""
    return subprocess.list2cmdline([str(layout.target), "-P", "-m", "drop.desktop", "handle",
                                    *layout.cfg_args, "--"]) + ' "%1"'


@dataclass(frozen=True)
class RegValue:
    key: str
    name: str
    value: str


@dataclass(frozen=True)
class Plan:
    layout: Layout
    agent_lnk: Path  # written by `StartupService`
    shortcuts: tuple[ShortcutSpec, ...]  # written by `shortcuts_script`
    registry: tuple[RegValue, ...]
    send_to: bool
    hotkey: str | None

    @property
    def paths(self) -> list[str]:
        return [str(self.agent_lnk), *(str(s.lnk) for s in self.shortcuts)]

    def manifest(self, also: Sequence[str] = ()) -> dict[str, Any]:
        """The manifest; `also` keeps shortcuts an earlier install recorded until they are
        gone."""
        shortcuts = {path_key(p): p for p in reversed([*self.paths, *also])}
        return {"version": MANIFEST_VERSION,
                "shortcuts": list(reversed(shortcuts.values())),
                "send_to": self.send_to, "hotkey": self.hotkey,
                "registry": [f"HKCU\\{key}" for key in REGISTRY_KEYS],
                "token_store": "file" if self.layout.token_file else None}


def _refuse_unsafe(layout: Layout) -> None:
    """Windows substitutes `%1`, `%*` and the like in a registry command, and Drop never asks
    it to expand anything: a `%` or `"` in the paths it names is refused."""
    for path in (layout.target, layout.config_dir):
        if re.search(r'[%"\x00-\x1f]', str(path)):
            raise CliError("unsafe_path", f"Drop cannot name {path} in a Windows command: it "
                           "holds a % or a quote.", exit_code=EXIT_REFUSED,
                           hint="Use a configuration folder whose path has neither "
                                "(DROP_CONFIG_DIR).")


def plan(layout: Layout, *, devices: list[dict], self_id: str, hotkey: str | None,
         send_to: bool) -> Plan:
    """Every shortcut and registry value `drop install` writes. Each shortcut runs
    `PY -P -m drop.desktop <command> CFG` with the icon `drop.ico,0`: in Startup the tray, in
    `Programs\\Drop` the feed and the clipboard (with `hotkey`), in SendTo (`send_to`) the feed
    and each live machine but this one (`sendto.wanted`). The agent's own Startup shortcut is
    `StartupService`'s. The registry holds the `nth-drop:` protocol, whose command ends
    `-- "%1"`, and the toasts' app id `nth.Drop`."""
    from drop.desktop import sendto

    _refuse_unsafe(layout)
    cfg = layout.cfg_args
    shortcuts = [
        layout.spec(layout.startup / TRAY_LNK, ["tray", *cfg], "Drop in the notification area"),
        layout.spec(layout.programs / FEED_LNK, ["feed", *cfg], "Open your Drop feed"),
        layout.spec(layout.programs / CLIP_LNK, ["clip", *cfg],
                    "Send the clipboard to your Drop feed", hotkey=hotkey),
    ]
    if send_to:
        shortcuts += sendto.wanted(devices, self_id, layout).values()
    registry = (
        RegValue(PROTOCOL_KEY, "", "URL:Drop"),
        RegValue(PROTOCOL_KEY, "URL Protocol", ""),
        RegValue(PROTOCOL_KEY + "\\shell\\open\\command", "", protocol_command(layout)),
        RegValue(APP_ID_KEY, "DisplayName", "Drop"),
        RegValue(APP_ID_KEY, "IconUri", str(layout.desktop_dir / PNG_NAME)),
    )
    return Plan(layout, layout.startup / SHORTCUT_NAME, tuple(shortcuts), registry, send_to,
                hotkey)


# --- the manifest and the files ------------------------------------------------------------------


def read_manifest(path: Path) -> dict[str, Any]:
    """The manifest as a dict; empty when it is missing, too big or not a JSON object."""
    try:
        with open(path, "rb") as fh:
            data = json.loads(fh.read(MAX_MANIFEST_BYTES + 1)[:MAX_MANIFEST_BYTES])
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def recorded_shortcuts(manifest: Mapping[str, Any]) -> list[str]:
    shortcuts = manifest.get("shortcuts")
    return [s for s in shortcuts if isinstance(s, str)] if isinstance(shortcuts, list) else []


def write_manifest(path: Path, manifest: Mapping[str, Any]) -> None:
    write_atomically(path, json.dumps(manifest, ensure_ascii=False, indent=1) + "\n")


@contextmanager
def manifest_lock(desktop_dir: Path, wait_s: float,
                  sleep: Callable[[float], None] = time.sleep) -> Iterator[bool]:
    """Holds `<desktop_dir>/installed.lock` (`AgentLock`, as the agent's and the tray's locks)
    for one read-modify-write of the manifest; yields False, holding nothing, when another
    process keeps it past `wait_s`."""
    lock = AgentLock(desktop_dir / MANIFEST_LOCK)
    deadline = time.monotonic() + wait_s
    while not lock.acquire():
        if time.monotonic() >= deadline:
            yield False
            return
        sleep(0.05)
    try:
        yield True
    finally:
        lock.release()


def _busy() -> CliError:
    return CliError("busy", "Another drop install, drop uninstall or the agent kept Drop's "
                    "desktop manifest busy.", exit_code=EXIT_REFUSED,
                    hint="Run the command again in a moment.")


def _write_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.new")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _desktop_dir(layout: Layout) -> Path:
    """`<config_dir>/desktop`, created; refused when it is a link (it would be written
    through)."""
    folder = layout.desktop_dir
    if is_link_like(folder) or (folder.exists() and not folder.is_dir()):
        raise CliError("unsafe_path", f"{folder} is a link or not a folder.",
                       exit_code=EXIT_REFUSED, hint="Remove it, then run drop install again.")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def remove_leftovers(folders: Sequence[Path]) -> int:
    """Removes the plain-named shortcuts (`service.SAVING_LNK`) a run that died between saving
    and moving left directly in `folders`; nothing else. Run under the manifest's lock, which
    every writer of these folders holds while its PowerShell runs."""
    removed = 0
    for folder in folders:
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            if not SAVING_LNK.fullmatch(entry.name):
                continue
            try:
                if entry.is_symlink() or entry.is_file(follow_symlinks=False):
                    os.unlink(entry.path)
                    removed += 1
            except OSError as error:
                log.warning("leftover shortcut not removed (%s)", type(error).__name__)
    if removed:
        log.info("removed %d leftover shortcuts", removed)
    return removed


def write_shortcuts(run: Callable[..., subprocess.CompletedProcess], powershell: str,
                    system_dir: str, specs: Sequence[ShortcutSpec]) -> bool:
    """Writes `specs`, `MAX_SHORTCUTS_PER_SCRIPT` to a PowerShell process, without a window;
    False at the first that fails or runs past `SHORTCUT_TIMEOUT_S` (`subprocess.run` ends
    it), so a hung PowerShell never holds the agent's loop or the manifest's lock."""
    specs = list(specs)
    for start in range(0, len(specs), MAX_SHORTCUTS_PER_SCRIPT):
        script = shortcuts_script(specs[start:start + MAX_SHORTCUTS_PER_SCRIPT])
        try:
            done = run([powershell, "-NoProfile", "-NonInteractive", "-Command", script],
                       cwd=system_dir, capture_output=True, text=True, errors="replace",
                       check=False, creationflags=CREATE_NO_WINDOW,  # the OEM code page
                       timeout=SHORTCUT_TIMEOUT_S)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if done.returncode != 0:
            return False
    return True


def _lock_free(path: Path) -> bool:
    lock = AgentLock(path)
    if not lock.acquire():
        return False
    lock.release()
    return True


def start_tray(layout: Layout, environ: Mapping[str, str],
               launch: Callable[..., Any]) -> bool:
    """Starts the tray, detached and without a window, unless one runs (`tray.lock` is held);
    True when it was started."""
    if not _lock_free(agent_files(layout.config_dir).tray_lock):
        return False
    try:
        launch([str(layout.target), "-P", "-m", "drop.desktop", "tray", *layout.cfg_args],
               cwd=layout.workdir, env=dict(environ), stdin=subprocess.DEVNULL,
               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
               creationflags=_DETACHED)
    except OSError as error:
        log.warning("tray not started (%s)", type(error).__name__)
        return False
    return True


# --- install and uninstall -----------------------------------------------------------------------


def _failed(code: str, what: str) -> CliError:
    return CliError(code, f"Drop could not write {what}.", exit_code=EXIT_REFUSED,
                    hint=AGAIN_HINT)


def install(config_dir: Path, environ: Mapping[str, str], seams: Seams, *, devices: list[dict],
            self_id: str, hotkey: str | None, send_to: bool) -> dict[str, Any]:
    """Writes the manifest, the icons, the registry, the agent's Startup shortcut (and restarts
    the agent with `--desktop`), the other shortcuts, then starts the tray. Safe to run again:
    what an earlier install recorded and this one does not write is removed at the end."""
    layout = Layout.build(config_dir, environ, seams.python)
    the_plan = plan(layout, devices=devices, self_id=self_id, hotkey=hotkey, send_to=send_to)
    service = StartupService(seams.run, seams.launch, config_dir=layout.config_dir,
                             environ=environ, python=seams.python, desktop=True)
    powershell, system_dir = service.powershell, service.system_dir  # refusals come first
    if not layout.target.is_file():
        raise CliError("no_service", f"Drop cannot find {layout.target}, which runs the desktop "
                       "without a window.", exit_code=EXIT_REFUSED)
    folder = _desktop_dir(layout)
    with manifest_lock(folder, MANIFEST_WAIT_S, seams.sleep) as locked:
        if not locked:
            raise _busy()
        earlier = [p for p in recorded_shortcuts(read_manifest(layout.manifest))
                   if layout.known(p)]
        # A Send to shortcut of Drop's name that the manifest does not list is someone else's
        # (as `sendto.refresh` judges): neither written over nor recorded. One that an earlier,
        # failed install recorded is replaced.
        recorded = {path_key(p) for p in earlier}
        the_plan = replace(the_plan, shortcuts=tuple(
            s for s in the_plan.shortcuts
            if path_key(Path(str(s.lnk)).parent) != path_key(layout.sendto)
            or path_key(s.lnk) in recorded or not Path(str(s.lnk)).exists()))
        write_manifest(layout.manifest, the_plan.manifest(also=earlier))  # first: undo needs it
    try:
        _write_bytes(folder / ICO_NAME, icons.app_ico())
        _write_bytes(folder / PNG_NAME, icons.asset("drop-256.png"))
    except OSError:
        raise _failed("icons_failed", f"the icons into {folder}") from None
    try:
        for value in the_plan.registry:
            seams.reg.set(value.key, value.name, value.value)
    except OSError:
        raise _failed("registry_failed", "the registry keys under HKCU\\Software\\Classes") \
            from None
    try:
        agent = service.install()
    except CliError as error:
        if error.code == "shortcut_failed":
            raise CliError(error.code, error.message, exit_code=EXIT_REFUSED,
                           hint=AGAIN_HINT) from None
        raise
    layout.programs.mkdir(parents=True, exist_ok=True)
    # The lock is held while PowerShell writes, so the agent's refresh never writes into
    # SendTo at the same time (it skips a round) nor takes a file being saved for a leftover.
    with manifest_lock(folder, MANIFEST_WAIT_S, seams.sleep) as locked:
        if not locked:
            raise _busy()
        remove_leftovers(layout.folders)
        if not write_shortcuts(seams.run, powershell, system_dir, the_plan.shortcuts):
            raise _failed("shortcut_failed", "the shortcuts")
        # The agent started above may have refreshed Send to meanwhile: what it recorded, and
        # that exists, stays recorded (it removes what it no longer wants itself).
        fresh = recorded_shortcuts(read_manifest(layout.manifest)) if send_to else []
        theirs = [p for p in fresh
                  if layout.known(p, (layout.sendto,)) is not None and Path(p).is_file()]
        kept = {path_key(p) for p in [*the_plan.paths, *theirs]}
        for text in earlier:
            path = layout.known(text)
            if path is not None and path_key(text) not in kept:
                try:
                    path.unlink(missing_ok=True)
                except OSError as error:
                    log.warning("old shortcut not removed (%s)", type(error).__name__)
        write_manifest(layout.manifest, the_plan.manifest(also=theirs))
    tray = start_tray(layout, environ, seams.launch)
    count = len(the_plan.paths)
    return {"installed": True, "shortcuts": count, "send_to": send_to, "hotkey": hotkey,
            "tray_started": tray, "agent": agent,
            "detail": f"Installed Drop for this user: {count} shortcuts, the nth-drop: links "
                      "and the agent with the desktop."}


def uninstall(config_dir: Path, environ: Mapping[str, str], seams: Seams, *,
              tray_wait_s: float = TRAY_WAIT_S,
              service: Any = None) -> dict[str, Any]:
    """Closes the tray and waits for it, ends the agent and removes its shortcut, deletes the
    recorded shortcuts in Drop's folders, the two registry keys and `desktop/`. The
    configuration, the token, `agent.toml` and `recent.json` stay."""
    layout = Layout.build(config_dir, environ, seams.python)
    tray_lock = agent_files(layout.config_dir).tray_lock
    seams.post_close(TRAY_CLASS)
    deadline = time.monotonic() + tray_wait_s
    while not _lock_free(tray_lock):
        if time.monotonic() >= deadline:
            raise CliError("still_running", "The Drop tray did not close.",
                           exit_code=EXIT_REFUSED,
                           hint="Quit it from its menu, then run drop uninstall again.")
        seams.sleep(0.1)
    if service is None:
        service = StartupService(seams.run, seams.launch, config_dir=layout.config_dir,
                                 environ=environ, python=seams.python, desktop=False)
    agent = service.uninstall()
    removed = 0
    desktop = layout.desktop_dir
    if desktop.is_dir() and not is_link_like(desktop):  # a linked one is not Drop's
        with manifest_lock(desktop, MANIFEST_WAIT_S, seams.sleep) as locked:
            if not locked:
                raise _busy()
            remove_leftovers(layout.folders)
            for text in recorded_shortcuts(read_manifest(layout.manifest)):
                path = layout.known(text)
                if path is None:
                    continue
                try:
                    if path.is_file() or is_link_like(path):
                        path.unlink()
                        removed += 1
                except OSError as error:
                    log.warning("shortcut not removed (%s)", type(error).__name__)
            layout.manifest.unlink(missing_ok=True)  # gone before the lock is let go
    registry_failed = False
    for key in REGISTRY_KEYS:
        try:
            seams.reg.delete_tree(key)
        except OSError as error:
            log.warning("registry key not removed (%s)", type(error).__name__)
            registry_failed = True
    try:
        if layout.desktop_dir.is_dir() and not is_link_like(layout.desktop_dir):
            shutil.rmtree(layout.desktop_dir)
    except OSError as error:
        log.warning("desktop folder not removed (%s)", type(error).__name__)
    try:
        layout.programs.rmdir()  # only when empty
    except OSError:
        pass
    if registry_failed:
        raise CliError("registry_failed", "Drop could not remove its registry keys under "
                       "HKCU\\Software\\Classes.", exit_code=EXIT_REFUSED,
                       hint="Run drop uninstall again.")
    return {"installed": False, "removed": removed, "agent": agent,
            "detail": f"Removed Drop's desktop for this user ({removed} shortcuts). The "
                      "configuration and the token stay."}
