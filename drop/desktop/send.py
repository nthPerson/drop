"""`dropw send [--config-dir DIR] [--token-store file] (--to MACHINE | --feed) [--no-toast] --
PATH...`: what Explorer's "Send to" runs, the selected files and folders appended after `--`.

It runs `drop send` in-process, the paths after `--` exactly as Windows gave them, and shows the
outcome as a toast: "Sent to …", or the error's message and hint (never a traceback). It exits
with the CLI's code. Windows starts nothing at all when the paths pass its 32,767-character
command line; sending their folder instead works."""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from drop.cli.errors import EXIT_USAGE
from drop.desktop import options_parser, settings, toast

log = logging.getLogger("drop.desktop.send")

NO_PATHS = "Select files or folders, then Send to."
FAILED = "Drop could not send."


def _parse(argv: Sequence[str]) -> tuple[argparse.Namespace, list[str]] | None:
    argv = list(argv)
    if "--" not in argv:
        return None
    split = argv.index("--")
    parser = options_parser("dropw send")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--to", metavar="MACHINE")
    where.add_argument("--feed", action="store_true")
    try:
        options = parser.parse_args(argv[:split])
    except (argparse.ArgumentError, SystemExit):
        return None
    return options, argv[split + 1:]


def _receipt(delivery: dict) -> str:
    where = delivery.get("destination")
    where = where if isinstance(where, str) else "the machine"
    status = delivery.get("status")
    if status == "delivered":
        return f"Delivered to {where}."
    if status == "queued":
        return f"Queued for {where}: it is offline."
    if status == "failed":
        error = delivery.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        return f"Failed on {where}: {message}" if isinstance(message, str) else \
            f"Failed on {where}."
    return f"Sent to {where}."


def outcome_text(out: str, machine: str | None) -> str:
    """The toast's line for the CLI's one JSON object `out`."""
    try:
        result: Any = json.loads(out)
    except ValueError:
        return FAILED
    if not isinstance(result, dict):
        return FAILED
    error = result.get("error")
    deliveries = result.get("deliveries")
    if isinstance(deliveries, list) and deliveries and all(isinstance(d, dict)
                                                           for d in deliveries):
        text = " ".join(_receipt(d) for d in deliveries)
        if result.get("ok") is True or not isinstance(error, dict):
            return text
    if result.get("ok") is True:
        return "Sent to your feed." if machine is None else f"Sent to {machine}."
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        hint = error.get("hint")
        return error["message"] + (f" {hint}" if isinstance(hint, str) and hint else "")
    return FAILED


def run(argv: Sequence[str], *, environ: Mapping[str, str] | None = None,
        cli_main: Callable[..., int] | None = None, toaster: Any = None) -> int:
    """Sends; see the module's docstring. `cli_main` (`drop.cli.main.main`) and `toaster`
    (`toast.Toaster.for_windows`) are for tests."""
    parsed = _parse(argv)
    if parsed is None:
        log.info("send: refused bad_arguments")
        return EXIT_USAGE
    options, paths = parsed
    config_dir, env = settings(options, os.environ if environ is None else environ)

    def say(text: str) -> None:
        if options.no_toast:
            return
        try:
            shown = toaster if toaster is not None else toast.Toaster.for_windows(env, config_dir)
            shown.show(toast.line_xml(text))
            shown.wait(toast.TIMEOUT_S + 5)
        except Exception as error:  # noqa: BLE001 - a toast never changes the outcome
            log.warning("send: toast failed (%s)", type(error).__name__)

    if not paths:
        say(NO_PATHS)
        return EXIT_USAGE
    if cli_main is None:
        from drop.cli.main import main as cli_main
    to = [] if options.feed else ["--to", options.to]
    out = io.StringIO()
    code = cli_main(["send", "--json", *to, "--", *paths], environ=env, stdin=io.StringIO(""),
                    stdout=out, stderr=io.StringIO())
    log.info("send: %d paths, exit %d", len(paths), code)
    say(outcome_text(out.getvalue(), None if options.feed else options.to))
    return int(code)
