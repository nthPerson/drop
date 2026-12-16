"""`dropw tray [--config-dir DIR] [--token-store file]`: Drop's icon in the notification area.

The tray is a separate, small process that never does the agent's work. It reads the agent's
status file, its lock and `recent.json`; it writes or removes only the `paused` flag; and it
starts the agent only through `StartupService.start()`. Quitting it leaves the agent running.

Everything here is pure and tested on Linux: `view` (the icon and tooltip), `menu` (the entries),
`command` (what an entry does, through the `win32` seams). `win32tray.run_loop` is the Win32
side: a hidden window, the icon, the popup menu, and a refresh every `REFRESH_S`.

Feed text reaches a menu only through `menu_text`."""

from __future__ import annotations

import argparse
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from drop.agent import policy as agent_policy
from drop.agent.files import AgentFiles, agent_files
from drop.agent.lock import AgentLock
from drop.agent.runner import web_origin
from drop.agent.service import HEARTBEAT_FRESH_S, StartupService, heartbeat_age
from drop.agent.status import ERROR_CODE, read_status
from drop.cli.errors import EXIT_OK, EXIT_USAGE, CliError
from drop.common.fsops import is_link_like, write_atomically
from drop.common.timeutil import to_iso
from drop.desktop import actions, options_parser, recent, settings, toast, win32
from drop.desktop.recent import Arrival

log = logging.getLogger("drop.desktop.tray")

ICONS = ("online", "offline", "paused", "stopped")
TOOLTIP_CHARS = 127  # NOTIFYICONDATAW.szTip holds 128 characters with its NUL
MENU_CHARS = 60
MAX_RECENT = 10
REFRESH_S = 5
TOOLTIPS = {
    "online": "Drop: online",
    "offline": "Drop: offline, retrying",
    "paused": "Drop: paused, deliveries wait",
    "stopped": "Drop: agent stopped",
}
# Why the agent ended its run, for the codes that waiting will not cure (`runner._ends_run`).
STOPPED_BECAUSE = {
    "bad_token": "The server refused this machine's token: enrol it again.",
    "client_too_old": "This Drop is too old for the server: update it.",
    "server_too_old": "The server is too old for this Drop: update the server.",
}
ARRIVAL = "arrival:"


@dataclass(frozen=True)
class TrayView:
    """The icon (one of `ICONS`), the tooltip, and whether the pause flag is set (the menu
    offers Resume then, even while the agent is stopped)."""

    icon: str
    tooltip: str
    paused: bool = False


@dataclass(frozen=True)
class MenuEntry:
    id: str
    text: str
    enabled: bool
    children: tuple[MenuEntry, ...] = ()


def menu_text(s: object, limit: int = MENU_CHARS) -> str:
    """`s` for a menu: line breaks and tabs as spaces (a tab would start an accelerator's
    column); C0 and C1 controls and bidi overrides and isolates removed; cut to `limit`
    characters with "…"; then every `&` doubled, so none is taken for a mnemonic."""
    return toast.toast_text(s, limit).replace("&", "&&")  # type: ignore[arg-type]


def view(status: Any, agent_running: bool, paused_flag: bool, now: datetime) -> TrayView:
    """What the icon shows. Stopped when no agent holds its lock (`agent_running` False) or the
    status file's heartbeat is missing or older than `HEARTBEAT_FRESH_S`, with a sentence for the
    errors that ended its run; else paused when the flag is set; else online or offline as the
    agent says it is connected."""
    status = status if isinstance(status, Mapping) else {}
    age = heartbeat_age(status, now)
    if not agent_running or age is None or age > HEARTBEAT_FRESH_S:
        error = status.get("last_error")
        why = STOPPED_BECAUSE.get(error) if isinstance(error, str) else None
        tooltip = TOOLTIPS["stopped"] + (f". {why}" if why else "")
        return TrayView("stopped", tooltip[:TOOLTIP_CHARS], paused_flag)
    if paused_flag:
        return TrayView("paused", TOOLTIPS["paused"], True)
    icon = "online" if status.get("connected") is True else "offline"
    return TrayView(icon, TOOLTIPS[icon], False)


def menu(view: TrayView, arrivals: Sequence[Arrival], has_web_url: bool) -> list[MenuEntry]:
    """The entries, in order: the state (greyed); "Recent arrivals" (the newest `MAX_RECENT`,
    in the order given, newest first); "Open feed"; "Open inbox"; "Pause receiving" or "Resume
    receiving"; "Start agent" while the agent is stopped; "Settings"; "Quit tray". What needs
    the web app's address is greyed while there is none."""
    children = tuple(
        MenuEntry(ARRIVAL + a.delivery, menu_text(a.label) or "(untitled)",
                  a.mode == "folder" or has_web_url)
        for a in list(arrivals)[:MAX_RECENT])
    entries = [
        MenuEntry("state", menu_text(view.tooltip, TOOLTIP_CHARS), False),
        MenuEntry("recent", "Recent arrivals", bool(children), children),
        MenuEntry("open_feed", "Open feed", has_web_url),
        MenuEntry("open_inbox", "Open inbox", True),
        MenuEntry("resume", "Resume receiving", True) if view.paused
        else MenuEntry("pause", "Pause receiving", True),
    ]
    if view.icon == "stopped":
        entries.append(MenuEntry("start", "Start agent", True))
    entries += [MenuEntry("settings", "Settings", has_web_url),
                MenuEntry("quit", "Quit tray", True)]
    return entries


@dataclass(frozen=True)
class Context:
    """What `command` acts through: the configuration folder, the Win32 seams, how to start the
    agent (`StartupService.start`) and how to load the policy (for the roots)."""

    config_dir: Path
    environ: Mapping[str, str]
    seams: win32.Seams
    start_agent: Callable[[], object]
    load_policy: Callable[[], agent_policy.Policy]

    @property
    def files(self) -> AgentFiles:
        return agent_files(self.config_dir)


class _Refused(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _open_web(ctx: Context, path: str) -> None:
    status = read_status(ctx.files.status) or {}
    origin = web_origin(status.get("web_url"))
    url = actions.safe_web_url(origin + path) if origin else None
    if url is None:
        raise _Refused("no_web_url")
    _shell_open(ctx, url)


def _shell_open(ctx: Context, target: str) -> None:
    """`shell_open` only past the handler's gate (`actions.may_shell_open`)."""
    if not actions.may_shell_open(target):
        raise _Refused("refused")
    ctx.seams.shell_open(target)


def _policy(ctx: Context) -> agent_policy.Policy:
    try:
        return ctx.load_policy()
    except agent_policy.PolicyError:
        raise _Refused("bad_agent_config") from None


def _arrival(ctx: Context, delivery: str) -> None:
    arrival = next((a for a in recent.read(ctx.files.recent) if a.delivery == delivery), None)
    if arrival is None:
        raise _Refused("not_found")
    if arrival.mode == "notify":
        _open_web(ctx, f"/#/item/{arrival.item}")
        return
    path = actions.resolve(arrival, _policy(ctx))
    if path is None:
        raise _Refused("not_found")
    ctx.seams.show_in_folder(path)


def _open_inbox(ctx: Context) -> None:
    root = _policy(ctx).roots.get("inbox")
    if (root is None or actions.names_shell_folder(root.path) or is_link_like(root.path)
            or not root.path.is_dir()):
        raise _Refused("no_inbox")
    ctx.seams.open_folder(root.path)  # by its item id list, never by name (`shell_open`)


def _pause(ctx: Context) -> None:
    files = ctx.files
    files.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_atomically(files.paused, to_iso(datetime.now(UTC)) + "\n", newline="\n")


def _resume(ctx: Context) -> None:
    ctx.files.paused.unlink(missing_ok=True)


def command(entry_id: str, ctx: Context) -> bool:
    """Does what the entry `entry_id` says; False for "Quit tray" (the agent is left alone),
    True otherwise. A refusal or failure is logged by its code or type, and the tray goes on."""
    if entry_id == "quit":
        return False
    simple: dict[str, Callable[[], object]] = {
        "open_feed": lambda: _open_web(ctx, "/#/"),
        "settings": lambda: _open_web(ctx, "/#/settings"),
        "open_inbox": lambda: _open_inbox(ctx),
        "pause": lambda: _pause(ctx),
        "resume": lambda: _resume(ctx),
        "start": ctx.start_agent,
    }
    if entry_id.startswith(ARRIVAL):
        name, act = "arrival", (lambda: _arrival(ctx, entry_id[len(ARRIVAL):]))
    elif entry_id in simple:
        name, act = entry_id, simple[entry_id]
    else:
        log.warning("tray: no such entry")
        return True
    try:
        act()
    except _Refused as refused:
        log.info("tray: %s refused (%s)", name, refused.code)
    except CliError as error:
        code = error.code if ERROR_CODE.fullmatch(error.code) else "error"
        log.warning("tray: %s failed (%s)", name, code)
    except OSError as error:
        log.warning("tray: %s failed (%s)", name, type(error).__name__)
    return True


def agent_running(files: AgentFiles, status: Any, now: datetime) -> bool:
    """Whether an agent holds its lock. The lock is probed (taken and let go at once) only when
    the status file describes a live run: not stopped, heartbeat fresh. Otherwise the answer is
    already no, and a probe could take the lock just as a starting agent tries to, which that
    agent would read as another one running."""
    if not isinstance(status, Mapping) or status.get("stopped_at"):
        return False
    age = heartbeat_age(status, now)
    if age is None or age > HEARTBEAT_FRESH_S:
        return False
    lock = AgentLock(files.lock)
    try:
        if not lock.acquire():
            return True
    except OSError:
        return True  # cannot tell; the heartbeat is fresh
    lock.release()
    return False


def _flag_set(files: AgentFiles) -> bool:
    try:
        return files.paused.exists()
    except OSError:
        return False


class Tray:
    """What the Win32 loop drives: `refresh()` every `REFRESH_S` and after each command,
    `menu()` on a click, `command(entry_id)` for the entry chosen."""

    def __init__(self, ctx: Context, *, clock: Callable[[], datetime] | None = None):
        self.ctx = ctx
        self.clock = (lambda: datetime.now(UTC)) if clock is None else clock
        self.status: Any = None
        self.view = TrayView("stopped", TOOLTIPS["stopped"])

    def refresh(self) -> TrayView:
        files, now = self.ctx.files, self.clock()
        self.status = read_status(files.status)
        self.view = view(self.status, agent_running(files, self.status, now), _flag_set(files),
                         now)
        return self.view

    def menu(self) -> list[MenuEntry]:
        self.refresh()
        status = self.status if isinstance(self.status, Mapping) else {}
        return menu(self.view, recent.read(self.ctx.files.recent),
                    web_origin(status.get("web_url")) is not None)

    def command(self, entry_id: str) -> bool:
        return command(entry_id, self.ctx)


def run(argv: Sequence[str], *, environ: Mapping[str, str] | None = None,
        seams: win32.Seams | None = None,
        loop: Callable[[Tray], int] | None = None) -> int:
    """Runs the tray until it is quit or closed (`WM_CLOSE`). Exits 0 at once, silently, when
    another tray holds `tray.lock`. `seams` and `loop` (`win32tray.run_loop`) are for tests."""
    try:
        options, extra = options_parser("dropw tray").parse_known_args(list(argv))
    except (argparse.ArgumentError, SystemExit):
        options, extra = None, ["?"]
    if extra:
        log.info("tray: refused usage")
        return EXIT_USAGE
    config_dir, env = settings(options, os.environ if environ is None else environ)
    lock = AgentLock(agent_files(config_dir).tray_lock)
    if not lock.acquire():
        return EXIT_OK
    try:
        log.info("tray: started")
        ctx = Context(
            config_dir=config_dir, environ=env,
            seams=win32.seams() if seams is None else seams,
            start_agent=lambda: StartupService(config_dir=config_dir, environ=env).start(),
            load_policy=lambda: agent_policy.load_policy(config_dir, environ=env))
        if loop is None:
            from drop.desktop.win32tray import run_loop as loop
        code = int(loop(Tray(ctx)))
        log.info("tray: ended")
        return code
    finally:
        lock.release()
