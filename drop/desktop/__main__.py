"""`dropw <command> ...` (`pythonw -m drop.desktop`): the Windows desktop's commands, each run by
`drop.desktop.<command>.run(argv) -> int`. A command's module is imported only when it is asked
for, so one that fails to import never takes the others down.

The log is `<config_dir>/agent/desktop.log` (`--config-dir`, else the usual folder). An
unexpected exception is logged by its type only, shown as the toast "Drop failed unexpectedly."
unless `--no-toast` was given, and exits 4. Off Windows every command exits 5 (`windows_only`)."""

from __future__ import annotations

import importlib
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType

from drop.agent.log import open_log
from drop.cli.errors import EXIT_REFUSED, EXIT_USAGE
from drop.desktop import leading_options, settings, toast

COMMANDS = ("tray", "send", "clip", "handle", "feed")
EXIT_UNEXPECTED = 4
UNEXPECTED = "Drop failed unexpectedly."
LOG_NAME = "desktop.log"

log = logging.getLogger("drop.desktop")


def _command(name: str) -> ModuleType:
    return importlib.import_module(f"drop.desktop.{name}")


def _toaster(environ: Mapping[str, str], config_dir: Path) -> toast.Toaster:
    return toast.Toaster.for_windows(environ, config_dir)


def _say(text: str) -> None:
    if sys.stderr is not None:  # pythonw has no console
        print(text, file=sys.stderr)


def _toast_failure(environ: Mapping[str, str], config_dir: Path) -> None:
    try:
        toaster = _toaster(environ, config_dir)
        toaster.show(toast.line_xml(UNEXPECTED))
        toaster.wait(toast.TIMEOUT_S + 5)
    except Exception as error:  # noqa: BLE001 - nothing more can be shown
        log.warning("failure toast failed (%s)", type(error).__name__)


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None,
         platform: str | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    if not argv or argv[0] not in COMMANDS:
        _say(f"usage: dropw {{{','.join(COMMANDS)}}} ...")
        return EXIT_USAGE
    if platform != "win32":
        _say("windows_only: dropw runs on Windows only.")
        return EXIT_REFUSED
    name, rest = argv[0], argv[1:]
    options = leading_options(rest)
    config_dir, env = settings(options, environ)
    try:
        handler = open_log(config_dir, name=LOG_NAME)
    except OSError:
        handler = None  # an unwritable folder: the command reports its own failure
    try:
        return int(_command(name).run(rest))
    except Exception as error:  # noqa: BLE001 - logged by type, never its text
        log.error("dropw %s failed unexpectedly (%s)", name, type(error).__name__)
        if not options.no_toast:
            _toast_failure(env, config_dir)
        return EXIT_UNEXPECTED
    finally:
        if handler is not None:
            handler.close()


if __name__ == "__main__":
    sys.exit(main())
