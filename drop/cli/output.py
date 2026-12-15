"""What a command returns, and what it is given to run with."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

import httpx

from drop.cli import config as client_config
from drop.cli.api import ApiClient
from drop.cli.errors import EXIT_OK, not_enrolled


@dataclass
class Result:
    """`data` is the `--json` object without `"ok": true` (a command may set `ok` itself, as
    `doctor` does when a check fails); `lines` are the human output. `exit_code` is not 0 only
    for a command that reports a failure in its own shape rather than raising `CliError`."""

    data: dict[str, Any]
    lines: list[str]
    exit_code: int = EXIT_OK


@dataclass
class Context:
    environ: Mapping[str, str]
    stdin: TextIO
    stderr: TextIO
    http: httpx.Client | None  # tests pass an in-process client; None means real HTTP
    json: bool
    _api: ApiClient | None = field(default=None, init=False, repr=False)

    def config_dir(self) -> Path:
        return client_config.config_dir(self.environ)

    def config(self) -> client_config.ClientConfig:
        """The saved configuration; `not_enrolled` when there is none."""
        cfg = client_config.load_config(self.config_dir())
        if cfg is None:
            raise not_enrolled()
        return cfg

    def token_store(self) -> client_config.TokenStore:
        return client_config.token_store(self.config_dir(), self.environ)

    def client(self, server_url: str, token: str | None) -> ApiClient:
        """A client for `server_url`, closed with this context."""
        self.close()
        self._api = ApiClient(server_url, token, http=self.http)
        return self._api

    def api(self) -> ApiClient:
        """The client for the enrolled server with this machine's token."""
        if self._api is not None:
            return self._api
        cfg = self.config()
        token = self.token_store().get()
        if token is None:
            raise not_enrolled()
        return self.client(cfg.server_url, token)

    def close(self) -> None:
        if self._api is not None:
            self._api.close()
            self._api = None
