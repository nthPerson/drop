"""The agent's log, `<config_dir>/agent/agent.log`, rotated at 1 MiB with three old files kept.

It receives everything Drop's own code logs (the `drop` logger: the agent, and the safe writer
it calls). Like the server's log it carries ids and counts only, never file names, paths, text,
device names, tokens or claim ids. Under `pythonw.exe` the agent has no console, so this file is
the only place its output goes."""
import logging
import os
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from drop.agent.files import agent_files

AGENT_LOGGER = "drop"
MAX_BYTES = 1024 * 1024
BACKUPS = 3


class AgentLogHandler(RotatingFileHandler):
    """Writes the log file with mode 0600 on POSIX, at rotation too. `close()` also takes the
    handler off the `drop` logger and puts back the level that logger had before."""

    def __init__(self, path: Path, previous_level: int):
        super().__init__(path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
        self.previous_level = previous_level

    def _open(self):
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
        return open(os.open(self.baseFilename, flags, 0o600), self.mode, encoding=self.encoding,
                    errors=self.errors)

    def close(self) -> None:
        logger = logging.getLogger(AGENT_LOGGER)
        if self in logger.handlers:
            logger.removeHandler(self)
            logger.setLevel(self.previous_level)
        super().close()


def open_log(config_dir: Path) -> AgentLogHandler:
    """Makes `<config_dir>/agent/` if needed and sends the `drop` logger's records from INFO up to
    `agent.log` there. A second call for the same folder returns the handler already installed.
    Close the handler to stop (tests must, before removing the folder on Windows)."""
    files = agent_files(config_dir)
    path = os.path.abspath(files.log)
    logger = logging.getLogger(AGENT_LOGGER)
    for handler in logger.handlers:
        if isinstance(handler, AgentLogHandler) and handler.baseFilename == path:
            return handler
    files.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    handler = AgentLogHandler(Path(path), logger.level)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s",
                                  datefmt="%Y-%m-%dT%H:%M:%SZ")
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    handler.setLevel(logging.INFO)
    logger.addHandler(handler)
    if logger.level == logging.NOTSET or logger.level > logging.INFO:
        logger.setLevel(logging.INFO)
    return handler
