"""The agent's log, `<config_dir>/agent/agent.log`, and the desktop's, `desktop.log`: each
rotated at 1 MiB with three old files kept.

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

    def doRollover(self) -> None:
        """Moves `agent.log` to `agent.log.1`, shifting the older files up, and starts a new one.

        On Windows the rename fails while another process holds `agent.log` open. The current
        file is moved aside first, before any older file is touched, so such a failure changes
        nothing: this handler goes on appending to the current file and tries again at the next
        record."""
        if self.stream:
            self.stream.close()
            self.stream = None  # type: ignore[assignment]
        try:
            self._rotate_files()
        except OSError:
            pass  # keep the current file; the next record's `shouldRollover` tries again
        self.stream = self._open()

    def _rotate_files(self) -> None:
        base = self.baseFilename
        aside = base + ".rotating"
        os.replace(base, aside)  # the step another process's open handle makes fail
        try:
            for i in range(self.backupCount - 1, 0, -1):
                older = f"{base}.{i}"
                if os.path.exists(older):
                    os.replace(older, f"{base}.{i + 1}")
            os.replace(aside, base + ".1")
        except OSError:
            if not os.path.exists(base):
                os.replace(aside, base)  # put the current file back and append to it
            raise

    def close(self) -> None:
        logger = logging.getLogger(AGENT_LOGGER)
        if self in logger.handlers:
            logger.removeHandler(self)
            logger.setLevel(self.previous_level)
        super().close()


def open_log(config_dir: Path, *, name: str = "agent.log") -> AgentLogHandler:
    """Makes `<config_dir>/agent/` if needed and sends the `drop` logger's records from INFO up to
    the file `name` there (`agent.log`; the desktop processes use `desktop.log`, so they never
    rotate the agent's file). A second call for the same file returns the handler already
    installed. Close the handler to stop (tests must, before removing the folder on Windows)."""
    if not name or name in (".", "..") or any(c in name for c in "/\\:"):
        raise ValueError("not a file name")
    files = agent_files(config_dir)
    path = os.path.abspath(files.folder / name)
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
