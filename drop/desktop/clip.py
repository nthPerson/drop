"""`dropw clip [--config-dir DIR] [--token-store file] [--to MACHINE] [--no-toast]`: posts what is
on the clipboard to the feed (or delivers it to MACHINE), from the `Drop clip` hotkey.

Text goes to `drop text -` on stdin, never in an argument. A picture is written as
`clip-<UTC yyyymmdd-HHMMSS>.png` in a new temporary folder, sent with `drop send -- PATH`, and the
folder is removed whatever happens. Both run in this process (`drop.cli.main.main`).

Exit codes: 0 sent; 5 `nothing_to_send` (no text or picture), a picture or text refused
(`png.ImageRefused`, `clipboard.ClipRefused`) or the clipboard busy; otherwise the CLI's own. A
toast says what happened; `--no-toast` leaves out those of failures. The log gets codes only."""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import tempfile
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path

from drop.agent.status import ERROR_CODE
from drop.cli.errors import EXIT_OK, EXIT_REFUSED, EXIT_USAGE, CliError
from drop.desktop import clipboard, options_parser, png, settings, toast
from drop.desktop.clipboard import ClipImage, ClipText

log = logging.getLogger("drop.desktop.clip")

NOTHING = "The clipboard holds no text or picture Drop can send."
BUSY = "Another program is holding the clipboard. Try again."
FAILED = "Drop could not send the clipboard."


def _parse(argv: Sequence[str]) -> argparse.Namespace | None:
    parser = options_parser("dropw clip")
    parser.add_argument("--to", metavar="MACHINE")
    try:
        options, extra = parser.parse_known_args(list(argv))
    except (argparse.ArgumentError, SystemExit):
        return None
    return None if extra else options


def _failure(stdout: str) -> tuple[str, str]:
    """(code, message) from the CLI's `--json` answer; Drop's own when it does not read."""
    try:
        error = json.loads(stdout.strip().splitlines()[-1]).get("error")
        code, message = error["code"], error["message"]
    except (ValueError, IndexError, AttributeError, KeyError, TypeError):
        return "send_failed", FAILED
    if not (isinstance(code, str) and ERROR_CODE.fullmatch(code) and isinstance(message, str)):
        return "send_failed", FAILED
    return code, message


def run(argv: Sequence[str], *, environ: Mapping[str, str] | None = None,
        read_clipboard: Callable[[], ClipText | ClipImage | None] | None = None,
        cli_main: Callable[..., int] | None = None,
        toaster: Callable[[Mapping[str, str], Path], toast.Toaster] | None = None,
        now: Callable[[], datetime] | None = None) -> int:
    """Sends the clipboard (see the module's docstring). The keyword arguments are seams for
    tests: the clipboard, `drop.cli.main.main`, the toaster and the clock."""
    options = _parse(argv)
    if options is None:
        log.info("clip: refused usage")
        return EXIT_USAGE
    config_dir, env = settings(options, os.environ if environ is None else environ)
    if cli_main is None:
        from drop.cli.main import main as cli_main
    make_toaster = toast.Toaster.for_windows if toaster is None else toaster
    clock = (lambda: datetime.now(UTC)) if now is None else now

    def say(text: str) -> None:
        try:
            shown = make_toaster(env, config_dir)
            shown.show(toast.line_xml(text))
            shown.wait(toast.TIMEOUT_S + 5)
        except CliError as error:  # no system folder: nothing can be shown
            log.warning("clip: no toast (%s)", error.code)

    def refuse(code: str, message: str, exit_code: int = EXIT_REFUSED) -> int:
        log.info("clip: refused %s", code)
        if not options.no_toast:
            say(message)
        return exit_code

    try:
        content = (clipboard.read if read_clipboard is None else read_clipboard)()
    except (png.ImageRefused, clipboard.ClipRefused) as refused:
        return refuse(refused.code, refused.message)
    except OSError:
        return refuse("clipboard_busy", BUSY)
    if content is None:
        return refuse("nothing_to_send", NOTHING)
    to = [f"--to={options.to}"] if options.to else []  # one argument, whatever the name
    stdout, stderr = StringIO(), StringIO()
    if isinstance(content, ClipText):
        what = "text"
        code = cli_main(["text", "-", "--json", *to], environ=env, stdin=StringIO(content.text),
                        stdout=stdout, stderr=stderr)
    else:
        what = "picture"
        folder = Path(tempfile.mkdtemp(prefix="drop-clip-"))
        try:
            path = folder / f"clip-{clock().astimezone(UTC):%Y%m%d-%H%M%S}.png"
            with open(path, "xb") as fh:
                fh.write(content.png)
            code = cli_main(["send", "--json", *to, "--", str(path)], environ=env,
                            stdin=StringIO(""), stdout=stdout, stderr=stderr)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
    if code != EXIT_OK:
        failed, message = _failure(stdout.getvalue())
        return refuse(failed, message, code)
    log.info("clip: sent %s", what)
    say(f"Sent the clipboard's {what} to {options.to or 'the feed'}")
    return EXIT_OK
