"""`dropw feed [--config-dir DIR] [--token-store file]`: the Start Menu's "Drop". It opens the
feed in the browser, at the web address the agent last learned from the server (its status's
`web_url`, checked again by `actions.safe_web_url`), and starts the tray when none runs. With no
address yet it says so in a toast and exits 5."""

from __future__ import annotations

import argparse
import logging
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from drop.agent.files import agent_files
from drop.agent.runner import web_origin
from drop.agent.status import read_status
from drop.cli.errors import EXIT_OK, EXIT_REFUSED, EXIT_USAGE
from drop.desktop import actions, options_parser, settings, toast, win32
from drop.desktop.install import Layout, start_tray

log = logging.getLogger("drop.desktop.feed")

NOT_YET = "Drop has not reached the server yet."


def feed_url(config_dir: Path) -> str | None:
    """`<web_url>/#/` from the agent's status, when it reads as a safe web address."""
    origin = web_origin((read_status(agent_files(config_dir).status) or {}).get("web_url"))
    return actions.safe_web_url(origin + "/#/") if origin else None


def run(argv: Sequence[str], *, environ: Mapping[str, str] | None = None,
        shell_open: Callable[[str], None] | None = None, launch: Callable[..., Any] | None = None,
        toaster: Any = None, python: Path | None = None) -> int:
    """Opens the feed; see the module's docstring. The keyword arguments are seams for tests."""
    try:
        options, extra = options_parser("dropw feed").parse_known_args(list(argv))
    except (argparse.ArgumentError, SystemExit):
        return EXIT_USAGE
    if extra:
        return EXIT_USAGE
    config_dir, env = settings(options, os.environ if environ is None else environ)
    try:
        layout = Layout.build(config_dir, env, python)
        start_tray(layout, env, subprocess.Popen if launch is None else launch)
    except Exception as error:  # noqa: BLE001 - the feed opens without the tray
        log.warning("feed: tray not started (%s)", type(error).__name__)
    url = feed_url(config_dir)
    if url is None:
        log.info("feed: no web address yet")
        if not options.no_toast:
            shown = toaster if toaster is not None else toast.Toaster.for_windows(env, config_dir)
            shown.show(toast.line_xml(NOT_YET))
            shown.wait(toast.TIMEOUT_S + 5)
        return EXIT_REFUSED
    if not actions.may_shell_open(url):  # the one gate in front of every `shell_open`
        log.warning("feed: refused")
        return EXIT_REFUSED
    (win32.shell_open if shell_open is None else shell_open)(url)
    log.info("feed: opened")
    return EXIT_OK
