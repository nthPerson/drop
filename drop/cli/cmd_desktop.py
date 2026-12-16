"""`drop install` and `drop uninstall`: the Windows desktop for this user (`drop.desktop.install`).
Both refuse off Windows; on Linux the agent is a systemd unit (`drop agent service install`)."""

import argparse
import sys
from pathlib import Path
from typing import Any

from drop.agent.api import AgentApi
from drop.cli import cmd_agent
from drop.cli.errors import EXIT_REFUSED, CliError
from drop.cli.output import Context, Result


def register(subparsers: Any) -> None:
    p = subparsers.add_parser("install", help="install the Windows desktop for this user: the "
                                              "agent at logon, the tray, Send to, the Start Menu")
    keys = p.add_mutually_exclusive_group()
    keys.add_argument("--hotkey", metavar="KEYS",
                      help="the clipboard's hotkey, such as ctrl+alt+d (the default)")
    keys.add_argument("--no-hotkey", action="store_true", help="give the clipboard no hotkey")
    p.add_argument("--no-send-to", action="store_true",
                   help="leave Drop out of Explorer's Send to menu")
    p.set_defaults(func=install)
    p = subparsers.add_parser("uninstall", help="remove the Windows desktop for this user; the "
                                                "configuration and the token stay")
    p.set_defaults(func=uninstall)


def _platform() -> str:
    return sys.platform


def _seams() -> Any:
    """The real machine: PowerShell, `HKCU`, detached processes, the tray's window."""
    import subprocess

    from drop.desktop import install as desktop_install
    from drop.desktop import win32

    return desktop_install.Seams(run=subprocess.run, reg=desktop_install.WinRegistry(),
                                 launch=subprocess.Popen, post_close=win32.post_close)


def _windows_only(command: str) -> None:
    if _platform() != "win32":
        raise CliError("windows_only", f"drop {command} runs on Windows only.",
                       exit_code=EXIT_REFUSED, hint="On Linux: drop agent service install")


def _environ(ctx: Context) -> dict[str, str]:
    """`ctx.environ` with the configuration folder made absolute, as the shortcuts name it."""
    environ = dict(ctx.environ)
    if environ.get("DROP_CONFIG_DIR"):
        environ["DROP_CONFIG_DIR"] = str(cmd_agent._config_dir(ctx))
    return environ


def install(args: argparse.Namespace, ctx: Context) -> Result:
    from drop.desktop import install as desktop_install

    hotkey = None if args.no_hotkey else desktop_install.parse_hotkey(
        desktop_install.DEFAULT_HOTKEY if args.hotkey is None else args.hotkey)
    _windows_only("install")
    cfg = ctx.config()  # an enrolment (exit 3 without one)
    cmd_agent._load(ctx)  # and agent.toml, as drop agent service install needs
    devices: list[dict] = []
    if not args.no_send_to:
        try:
            devices = AgentApi(ctx.api()).devices()
        except CliError:
            devices = []  # the agent writes the machines' shortcuts once it reaches the server
    report = desktop_install.install(Path(cmd_agent._config_dir(ctx)), _environ(ctx), _seams(),
                                     devices=devices, self_id=cfg.device_id, hotkey=hotkey,
                                     send_to=not args.no_send_to)
    return Result(report, [report["detail"]])


def uninstall(args: argparse.Namespace, ctx: Context) -> Result:
    from drop.desktop import install as desktop_install

    _windows_only("uninstall")
    report = desktop_install.uninstall(Path(cmd_agent._config_dir(ctx)), _environ(ctx), _seams())
    return Result(report, [report["detail"]])
