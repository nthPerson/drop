"""The Windows desktop (M5): a toast for each arrival, the `nth-drop:` handler its buttons launch,
the tray, Send to and the clipboard hotkey. Each is a command, `dropw <name>`
(`drop.desktop.__main__`), whose module has `run(argv) -> int`.

Everything here imports on any OS. Win32 is reached only inside functions (`win32`), and every
call that would touch Windows is an injected seam, so the logic is tested on Linux.

The options every command takes before its `--` are its configuration: `--config-dir DIR` and
`--token-store file` (a shortcut or a registry command cannot set environment variables), and
`--no-toast`."""

import argparse
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

from drop.cli import config as client_config


def add_options(parser: argparse.ArgumentParser) -> None:
    """Adds the options every `dropw` command takes."""
    parser.add_argument("--config-dir", metavar="DIR",
                        help="use this configuration folder, as DROP_CONFIG_DIR=DIR does")
    parser.add_argument("--token-store", choices=("file",),
                        help="read the token from the file store, as DROP_TOKEN_STORE=file does")
    parser.add_argument("--no-toast", action="store_true", help="show no toast for a failure")


def options_parser(prog: str) -> argparse.ArgumentParser:
    """A parser with `add_options` that raises instead of printing and exiting (`pythonw` has no
    console): catch `argparse.ArgumentError` and `SystemExit`."""
    parser = argparse.ArgumentParser(prog=prog, add_help=False, allow_abbrev=False,
                                     exit_on_error=False)
    add_options(parser)
    return parser


def leading_options(argv: Sequence[str]) -> argparse.Namespace:
    """The common options among the arguments before the first `--`, others ignored; the
    defaults when they do not parse. For `__main__`, which needs the configuration folder before
    the command has parsed its own arguments."""
    before = list(argv[:argv.index("--")] if "--" in argv else argv)
    parser = options_parser("dropw")
    try:
        return parser.parse_known_args(before)[0]
    except (argparse.ArgumentError, SystemExit):
        return parser.parse_known_args([])[0]


def settings(options: argparse.Namespace,
             environ: Mapping[str, str]) -> tuple[Path, dict[str, str]]:
    """The absolute configuration folder and the environment the options give."""
    env = dict(environ)
    if getattr(options, "token_store", None) == "file":
        env["DROP_TOKEN_STORE"] = "file"
    if getattr(options, "config_dir", None):
        env["DROP_CONFIG_DIR"] = options.config_dir
    return Path(os.path.abspath(client_config.config_dir(env))), env
