"""Logging: one JSON object per line on stderr (spec §11). Messages carry ids, never content.

`configure_logging` is called once at process start: by `main` (the container), which also hands
uvicorn's own loggers to it, and by the `create_app` factory (the e2e server), which leaves
uvicorn's loggers as its command line set them. It touches only the loggers it names and never
the root logger, so pytest's capture keeps working.
"""

import json
import logging
import logging.config
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, TextIO

from drop.common.timeutil import to_iso

_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


class JsonFormatter(logging.Formatter):
    """`{"time", "level", "logger", "message"}`, plus `exc` (the traceback) when there is one."""

    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "time": to_iso(datetime.fromtimestamp(record.created, UTC)),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        if record.stack_info:
            out["stack"] = self.formatStack(record.stack_info)
        return json.dumps(out, ensure_ascii=False)  # newlines are escaped: one line per record


class StderrHandler(logging.StreamHandler):
    """Writes to whatever `sys.stderr` is when a record is emitted, so a stream replaced and
    closed later (as pytest does per test) is never written to."""

    def __init__(self) -> None:
        super().__init__()

    @property
    def stream(self) -> TextIO:  # type: ignore[override]
        return sys.stderr

    @stream.setter
    def stream(self, _value: TextIO) -> None:
        pass


def _level(environ: Mapping[str, str]) -> str | None:
    """`DROP_LOG_LEVEL` in upper case, or None when it is not a level name."""
    level = environ.get("DROP_LOG_LEVEL", "INFO").strip().upper()
    return level if level in _LEVELS else None


def configure_logging(environ: Mapping[str, str], *, uvicorn: bool = False) -> None:
    """`drop.*` at INFO (or `DROP_LOG_LEVEL`) as JSON on stderr. With `uvicorn`, its error log at
    INFO as JSON too, and its access log off in prod (Cloudflare and the tunnel log requests).
    An unknown `DROP_LOG_LEVEL` must not keep the server from starting: it logs at INFO and says
    so in one WARNING line."""
    level = _level(environ)
    loggers: dict[str, Any] = {
        # Propagates as well, so a handler on the root (pytest's) still sees the records; in the
        # server the root has no handler, so each record is written once.
        "drop": {"level": level or "INFO", "handlers": ["json"], "propagate": True},
    }
    if uvicorn:
        loggers["uvicorn"] = {"level": "INFO", "handlers": ["json"], "propagate": False}
        loggers["uvicorn.error"] = {"level": "INFO", "propagate": True}
        if environ.get("DROP_ENV", "dev") == "prod":
            loggers["uvicorn.access"] = {"level": "CRITICAL", "handlers": [], "propagate": False}
        else:
            loggers["uvicorn.access"] = {"level": "INFO", "handlers": ["json"], "propagate": False}
    logging.config.dictConfig({
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"json": {"()": JsonFormatter}},
        "handlers": {"json": {"()": StderrHandler, "formatter": "json"}},
        "loggers": loggers,
    })
    if level is None:
        logging.getLogger(__name__).warning(
            "DROP_LOG_LEVEL is not one of %s; logging at INFO", ", ".join(_LEVELS))
