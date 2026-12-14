import json
import logging
import re

import pytest

from drop.server import logs

LOGGERS = ("drop", "uvicorn", "uvicorn.error", "uvicorn.access")


@pytest.fixture(autouse=True)
def restore_logging():
    saved = {n: (lg.handlers[:], lg.level, lg.propagate, lg.disabled)
             for n in LOGGERS for lg in [logging.getLogger(n)]}
    yield
    for name, (handlers, level, propagate, disabled) in saved.items():
        lg = logging.getLogger(name)
        lg.handlers[:] = handlers
        lg.setLevel(level)
        lg.propagate = propagate
        lg.disabled = disabled


def lines(capsys):
    return [line for line in capsys.readouterr().err.splitlines() if line]


def test_an_info_record_is_one_json_line_on_stderr(capsys):
    logs.configure_logging({})
    logging.getLogger("drop.sweeper").info("sweep done: %s", {"expired": 1})
    (line,) = lines(capsys)
    record = json.loads(line)
    assert record == {"time": record["time"], "level": "INFO", "logger": "drop.sweeper",
                      "message": "sweep done: {'expired': 1}"}
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", record["time"])


def test_an_exception_keeps_its_traceback_inside_the_json(capsys):
    logs.configure_logging({})
    try:
        raise ValueError("boom")
    except ValueError:
        logging.getLogger("drop.x").exception("sweep failed")
    (line,) = lines(capsys)
    record = json.loads(line)
    assert record["level"] == "ERROR" and record["message"] == "sweep failed"
    assert record["exc"].startswith("Traceback") and "ValueError: boom" in record["exc"]


def test_debug_is_dropped_unless_drop_log_level_asks_for_it(capsys):
    logs.configure_logging({})
    logging.getLogger("drop.x").debug("hidden")
    assert lines(capsys) == []
    logs.configure_logging({"DROP_LOG_LEVEL": "debug"})
    logging.getLogger("drop.x").debug("shown")
    assert json.loads(lines(capsys)[0])["message"] == "shown"


def test_an_unknown_log_level_falls_back_to_info_with_a_warning(capsys):
    # A typo in .env must not keep the server from starting: it logs at INFO and says so.
    logs.configure_logging({"DROP_LOG_LEVEL": "loud"})
    (line,) = lines(capsys)
    record = json.loads(line)
    assert record["level"] == "WARNING" and record["logger"] == "drop.server.logs"
    assert "DROP_LOG_LEVEL" in record["message"] and "INFO" in record["message"]
    logging.getLogger("drop.x").debug("hidden")
    logging.getLogger("drop.x").info("shown")
    assert [json.loads(x)["message"] for x in lines(capsys)] == ["shown"]


def test_pytest_capture_still_sees_drop_records(caplog, capsys):
    logs.configure_logging({})
    with caplog.at_level(logging.INFO, logger="drop"):
        logging.getLogger("drop.y").info("seen twice")
    assert "seen twice" in caplog.text
    assert json.loads(lines(capsys)[0])["message"] == "seen twice"


def test_uvicorn_logs_as_json_with_the_access_log_off_in_prod(capsys):
    logs.configure_logging({"DROP_ENV": "prod"}, uvicorn=True)
    logging.getLogger("uvicorn.error").info("Started server process")
    logging.getLogger("uvicorn.access").info("GET / 200")
    (line,) = lines(capsys)
    assert json.loads(line)["logger"] == "uvicorn.error"


def test_uvicorn_access_log_is_json_outside_prod(capsys):
    logs.configure_logging({"DROP_ENV": "dev"}, uvicorn=True)
    logging.getLogger("uvicorn.access").info('%s - "%s"', "127.0.0.1:1", "GET /x")
    (line,) = lines(capsys)
    assert json.loads(line)["message"] == '127.0.0.1:1 - "GET /x"'
