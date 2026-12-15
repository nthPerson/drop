import logging
import re
import subprocess
import sys

import pytest

from drop.common.timeutil import now_utc
from drop.server import admin, db, enrollment  # noqa: F401

CODE_LINE = re.compile(r"[0-9A-HJKMNP-TV-Z]{5}-[0-9A-HJKMNP-TV-Z]{5}\n")


@pytest.fixture(autouse=True)
def restore_drop_logger():
    """`admin.main` configures logging for the process; undo it so later tests are unaffected."""
    lg = logging.getLogger("drop")
    saved = (lg.handlers[:], lg.level, lg.propagate, lg.disabled)
    yield
    lg.handlers[:], level, lg.propagate, lg.disabled = saved
    lg.setLevel(level)


def _env(monkeypatch, tmp_path):
    for k, v in {"DROP_ENV": "test", "DROP_AUTH_MODE": "dev", "DROP_DATA_DIR": str(tmp_path),
                 "DROP_OWNER_EMAILS": "owner@example.com"}.items():
        monkeypatch.setenv(k, v)


def test_prints_only_a_redeemable_code(conn, settings, monkeypatch, capsys):
    _env(monkeypatch, settings.data_dir)
    assert admin.main(["enroll-code"]) == 0
    out = capsys.readouterr().out
    assert CODE_LINE.fullmatch(out)
    assert enrollment.redeem_code(conn, out.strip(), "lark-server", "linux", now_utc())


def test_without_a_database_exits_2_and_creates_nothing(tmp_path, monkeypatch, capsys):
    _env(monkeypatch, tmp_path)
    assert admin.main(["enroll-code"]) == 2
    assert capsys.readouterr().out == "" and list(tmp_path.iterdir()) == []


def test_runs_as_a_module(conn, settings, monkeypatch):
    _env(monkeypatch, settings.data_dir)
    r = subprocess.run([sys.executable, "-m", "drop.server.admin", "enroll-code"],
                       check=False, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and CODE_LINE.fullmatch(r.stdout)
    assert r.stdout.strip() not in r.stderr  # the log line names the id only
    assert "enroll code minted: id=" in r.stderr
