"""`drop`: the command line for the owner's feed (spec §7).

With `--json` anywhere on the line, a command prints exactly one object to stdout,
`{"ok": true, ...}` or `{"ok": false, "error": {"code", "message", "hint"}}`, and its exit code
says what happened (`drop.cli.errors`); an unexpected failure is `internal` (exit 4). Without
it, results go to stdout and errors to stderr, with control and bidi characters escaped.
"""

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from contextlib import ExitStack, redirect_stdout
from typing import Any, NoReturn, TextIO

import httpx

from drop.cli import cmd_agent, cmd_basic, cmd_deliver, cmd_desktop, cmd_get, cmd_send
from drop.cli.errors import EXIT_INTERRUPTED, EXIT_UNREACHABLE, EXIT_USAGE, CliError
from drop.cli.output import Context, Result, terminal_safe
from drop.common.paths import BIDI_CHARS
from drop.common.version import VERSION

COMMANDS = (cmd_basic, cmd_send, cmd_get, cmd_agent, cmd_deliver, cmd_desktop)
INTERNAL_HINT = "drop failed unexpectedly. Run drop doctor; if it passes, this is a bug in drop."
# What json.dumps leaves raw but a terminal may act on: C1 controls (U+009B is an 8-bit CSI),
# bidi overrides and the two Unicode line breaks. They occur only inside JSON strings.
_JSON_UNSAFE = re.compile("[\x80-\x9f\u2028\u2029" + "".join(sorted(BIDI_CHARS)) + "]")


class _Parser(argparse.ArgumentParser):
    """Usage errors become `CliError("usage")` (exit 1), so `--json` reports them too."""

    def error(self, message: str) -> NoReturn:
        raise CliError("usage", message[:1].upper() + message[1:] + ".", exit_code=EXIT_USAGE,
                       hint=f"Run: {self.prog} --help")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="drop", description="Pass text, files and folders between your "
                                              "devices through your Drop feed.")
    parser.add_argument("--version", action="version", version=f"drop {VERSION}")
    json_help = "print one JSON object (for scripts and Claude Code)"
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=json_help)
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)
    for module in COMMANDS:
        module.register(subparsers)
    for command in subparsers.choices.values():
        command.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                             help=json_help)
    return parser


def _utf8(stream: TextIO, errors: str = "replace") -> TextIO:
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(encoding="utf-8", errors=errors)
    return stream


def _emit(obj: dict[str, Any], stdout: TextIO) -> None:
    text = json.dumps(obj, ensure_ascii=False)
    # Escaped, the output is still the same JSON value, and it cannot drive a terminal.
    stdout.write(_JSON_UNSAFE.sub(lambda m: f"\\u{ord(m.group()):04x}", text) + "\n")


def _report_error(error: CliError, as_json: bool, stdout: TextIO, stderr: TextIO) -> int:
    if as_json:
        _emit({"ok": False, "error": error.as_json()}, stdout)
    else:
        stderr.write(terminal_safe(f"drop: {error.message}") + "\n")
        if error.hint:
            stderr.write(terminal_safe(f"hint: {error.hint}") + "\n")
    return error.exit_code


def _run(argv: list[str], ctx: Context, stdout: TextIO) -> Result | int:
    parser = build_parser()
    with redirect_stdout(stdout):  # where argparse writes --help and --version
        try:
            args = parser.parse_args(argv)
        except SystemExit as done:  # --help or --version
            return done.code if isinstance(done.code, int) else 0
    return args.func(args, ctx)


def main(
    argv: Sequence[str] | None = None,
    *,
    http: httpx.Client | None = None,
    environ: Mapping[str, str] | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    with ExitStack() as sinks:
        stdout = _console(sys.stdout, sinks) if stdout is None else stdout
        stderr = _console(sys.stderr, sinks) if stderr is None else stderr
        # Piped stdin is decoded with the ANSI code page on Windows unless told otherwise. Strict:
        # `drop text -` refuses bytes that are not UTF-8 rather than send altered text.
        stdin = _utf8(sys.stdin, errors="strict") if stdin is None else stdin
        return _main(args, http=http, environ=environ, stdin=stdin, stdout=stdout, stderr=stderr)


def _console(stream: TextIO | None, sinks: ExitStack) -> TextIO:
    """`sys.stdout` or `sys.stderr` in UTF-8; a sink when there is none, as under `pythonw.exe`
    (the agent's Windows Startup shortcut), whose output goes to its log instead."""
    if stream is None:
        return sinks.enter_context(open(os.devnull, "w", encoding="utf-8"))
    return _utf8(stream)


def _main(args: list[str], *, http: httpx.Client | None, environ: Mapping[str, str] | None,
          stdin: TextIO, stdout: TextIO, stderr: TextIO) -> int:
    as_json = "--json" in args
    if not args:
        build_parser().print_help(stderr)
        return EXIT_USAGE
    ctx = Context(environ=os.environ if environ is None else environ,
                  stdin=stdin, stderr=stderr, http=http,
                  json=as_json)
    try:
        result = _run(args, ctx, stdout)
    except CliError as error:
        return _report_error(error, as_json, stdout, stderr)
    except KeyboardInterrupt:
        return _report_error(CliError("interrupted", "Interrupted.", exit_code=EXIT_INTERRUPTED),
                             as_json, stdout, stderr)
    except Exception as unexpected:  # noqa: BLE001 - keep the contract whatever went wrong
        # A bug or a failure no command expected. Only the class name is reported: the
        # exception's text could hold file names or item content.
        return _report_error(CliError("internal", type(unexpected).__name__,
                                      exit_code=EXIT_UNREACHABLE, hint=INTERNAL_HINT),
                             as_json, stdout, stderr)
    finally:
        ctx.close()
    if isinstance(result, int):
        return result
    if as_json:
        _emit({"ok": True, **result.data}, stdout)
    else:
        # Lines carry names from other devices: escape controls.
        stdout.writelines(terminal_safe(line) + "\n" for line in result.lines)
    return result.exit_code
