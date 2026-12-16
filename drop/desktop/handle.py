"""`dropw handle [--config-dir DIR] [--token-store file] -- URI`: what Windows runs when a toast's
button (or anything else, a web page too) launches a `nth-drop:` URI.

The one argument after `--` may have been chosen by an attacker. Until it has matched
`actions.URI` whole and its arrival has been found in `recent.json` by delivery id and key, this
does nothing anyone could see: no request, no file read but `recent.json`, no toast. A refusal is
logged by its code only; nothing from the URI is ever logged.

Exit codes: 0 done; 1 `bad_uri`; 2 `not_found` (no arrival with that id and key, or the item is
gone); 5 `refused` (a check failed at the click: the path no longer resolves, the link is not
http(s), there is no web address yet). Every check runs again here, whatever the toast offered.
"""

from __future__ import annotations

import argparse
import logging
import os
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path

import httpx

from drop.agent import policy as agent_policy
from drop.agent.files import agent_files
from drop.agent.runner import web_origin
from drop.agent.status import ERROR_CODE, read_status
from drop.cli import config as client_config
from drop.cli.api import ApiClient
from drop.cli.errors import EXIT_NOT_FOUND, EXIT_OK, EXIT_REFUSED, EXIT_USAGE, CliError
from drop.desktop import actions, options_parser, recent, settings, win32
from drop.desktop.recent import Arrival

log = logging.getLogger("drop.desktop.handle")


class _Refused(Exception):
    def __init__(self, code: str = "refused"):
        super().__init__(code)
        self.code = code


def _refuse(code: str, exit_code: int) -> int:
    log.info("handle: refused %s", code)
    return exit_code


def _parse(argv: Sequence[str]) -> tuple[argparse.Namespace, str] | None:
    """The options before `--` and the one argument after it; None for anything else."""
    argv = list(argv)
    if "--" not in argv:
        return None
    split = argv.index("--")
    before, after = argv[:split], argv[split + 1:]
    if len(after) != 1:
        return None
    try:
        options, extra = options_parser("dropw handle").parse_known_args(before)
    except (argparse.ArgumentError, SystemExit):
        return None
    return (options, after[0]) if not extra else None


class _Handler:
    def __init__(self, config_dir: Path, environ: Mapping[str, str], http: httpx.Client | None,
                 seams: win32.Seams):
        self.config_dir = config_dir
        self.environ = environ
        self.http = http
        self.seams = seams
        self.files = agent_files(config_dir)

    def _path(self, arrival: Arrival) -> Path:
        if arrival.mode != "folder":
            raise _Refused()
        try:
            policy = agent_policy.load_policy(self.config_dir, environ=self.environ)
        except agent_policy.PolicyError:
            raise _Refused() from None
        path = actions.resolve(arrival, policy)
        if path is None:
            raise _Refused()
        return path

    def _item_text(self, arrival: Arrival) -> str:
        """The item's text, as `GET /api/v1/items/{id}` on T gives it now."""
        cfg = client_config.load_config(self.config_dir)
        token = client_config.token_store(self.config_dir, self.environ).get() if cfg else None
        if cfg is None or token is None:
            raise _Refused("not_enrolled")
        api = ApiClient(cfg.server_url, token, http=self.http)
        try:
            body = api.get_json(f"/api/v1/items/{arrival.item}")
        finally:
            api.close()
        text = body.get("text")
        if not isinstance(text, str):
            raise _Refused()
        return text

    def _open_web(self, path: str) -> None:
        status = read_status(self.files.status) or {}
        origin = web_origin(status.get("web_url"))
        url = actions.safe_web_url(origin + path) if origin else None
        if url is None:
            raise _Refused()
        self._shell_open(url)

    def _shell_open(self, target: str) -> None:
        """`shell_open` only for an http(s) URL or a file of a type on `actions.OPEN_TYPES`,
        whatever the caller judged: anything else is refused here."""
        if not actions.may_shell_open(target):
            raise _Refused()
        self.seams.shell_open(target)

    def open(self, arrival: Arrival) -> None:
        if arrival.mode == "folder":
            path = self._path(arrival)
            if actions.open_kind(path, has_motw=self.seams.has_motw) != "open":
                self.seams.show_in_folder(path)
            elif stat.S_ISDIR(os.lstat(path).st_mode):
                self.seams.open_folder(path)  # by its item id list, never by name
            else:
                self._shell_open(str(path))
        elif arrival.kind == "link":
            url = actions.safe_web_url(self._item_text(arrival).strip())
            if url is None:
                raise _Refused()
            self._shell_open(url)
        else:
            raise _Refused()

    def show(self, arrival: Arrival) -> None:
        self.seams.show_in_folder(self._path(arrival))

    def copy(self, arrival: Arrival) -> None:
        self.seams.set_clipboard_text(self._item_text(arrival))

    def item(self, arrival: Arrival) -> None:
        self._open_web(f"/#/item/{arrival.item}")


def run(argv: Sequence[str], *, environ: Mapping[str, str] | None = None,
        http: httpx.Client | None = None, seams: win32.Seams | None = None) -> int:
    """Handles one `nth-drop:` URI; see the module's docstring. `http` and `seams` are for
    tests (the real HTTP client and the Win32 calls otherwise)."""
    parsed = _parse(argv)
    found = actions.parse_uri(parsed[1]) if parsed is not None else None
    if parsed is None or found is None:
        return _refuse("bad_uri", EXIT_USAGE)
    action, delivery, key = found
    config_dir, env = settings(parsed[0], os.environ if environ is None else environ)
    handler = _Handler(config_dir, env, http, win32.seams() if seams is None else seams)
    try:
        if action == "feed":
            handler._open_web("/#/")
        else:
            arrival = recent.find(handler.files.recent, delivery or "", key or "")
            if arrival is None:
                return _refuse("not_found", EXIT_NOT_FOUND)
            act = {"open": handler.open, "show": handler.show, "copy": handler.copy,
                   "item": handler.item}[action]
            act(arrival)
    except _Refused as refused:
        return _refuse(refused.code, EXIT_REFUSED)
    except FileNotFoundError:  # the path went away between the checks and the action
        return _refuse("refused", EXIT_REFUSED)
    except CliError as error:
        code = error.code if ERROR_CODE.fullmatch(error.code) else "server_error"
        return _refuse(code, error.exit_code)
    log.info("handle: done")
    return EXIT_OK
