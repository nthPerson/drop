import io
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from drop.agent.policy import save_config


@dataclass
class CliRun:  # the shape of `tests/conftest.py`'s, which cannot be imported from here
    code: int
    out: dict | str  # parsed JSON when `--json` was among the arguments
    err: str


@pytest.fixture
def agent_home(tmp_path):
    """A fake home folder."""
    home = tmp_path / "home"
    home.mkdir()
    return home


@pytest.fixture
def agent_environ(tmp_path, agent_home):
    return {"DROP_CONFIG_DIR": str(tmp_path / "cfg"), "DROP_TOKEN_STORE": "file",
            "HOME": str(agent_home), "USERPROFILE": str(agent_home),
            "APPDATA": str(agent_home / "AppData" / "Roaming")}


@pytest.fixture
def agent_cli(tailnet_app, agent_environ) -> Callable[..., CliRun]:
    """Runs `drop` in-process against listener T, with `agent_environ` (M1's `make_cli` passes
    no HOME, USERPROFILE or APPDATA)."""
    from drop.cli.main import main

    with TestClient(tailnet_app, base_url="http://127.0.0.1:8761") as http:
        def run(*argv: str, stdin: str | None = None) -> CliRun:
            out, err = io.StringIO(), io.StringIO()
            code = main(list(argv), http=http, environ=agent_environ,
                        stdin=io.StringIO(stdin or ""), stdout=out, stderr=err)
            text = out.getvalue()
            return CliRun(code, json.loads(text) if "--json" in argv else text, err.getvalue())

        yield run


@pytest.fixture
def policy_files(agent_environ, agent_home):
    """`agent.toml` with `inbox` and `downloads` under the fake home, both folders created."""
    config = Path(agent_environ["DROP_CONFIG_DIR"])
    inbox, downloads = agent_home / "Drop", agent_home / "Downloads"
    inbox.mkdir()
    downloads.mkdir()
    save_config(config, {"inbox": "~/Drop", "downloads": "~/Downloads"}, [], [])
    return SimpleNamespace(inbox=inbox, downloads=downloads, config=config)
