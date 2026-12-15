"""The agent's journal: for each delivery attempt, whether it is being written, has been written
(with its result) or has been reported to the server. A restart reads it, so a delivery is never
written twice and a result already written is reported without writing again.

One JSON object per line, appended and synced to disk before the agent moves on; a line torn by a
crash, or any other line that does not read as a record, is ignored. The journal is state, not a
log: it holds the paths deliveries were written to."""
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from drop.agent.model import DeliveryResult
from drop.common.fsops import fsync_dir, write_atomically
from drop.common.timeutil import from_iso, now_utc, to_iso

STATES = ("writing", "written", "reported")


@dataclass(frozen=True)
class JournalEntry:
    state: Literal["writing", "written", "reported"]
    result: DeliveryResult | None


@dataclass(frozen=True)
class _Latest:
    entry: JournalEntry
    at: datetime


class Journal:
    def __init__(self, path: Path):
        self.path = Path(path)

    def lookup(self, delivery_id: str, attempt: int) -> JournalEntry | None:
        """The latest state of this attempt, with the result it was written with; None if the
        journal has never seen it."""
        latest = self._read().get((delivery_id, attempt))
        return None if latest is None else latest.entry

    def writing(self, delivery_id: str, attempt: int) -> None:
        self._append(delivery_id, attempt, "writing", None)

    def written(self, delivery_id: str, attempt: int, result: DeliveryResult | None) -> None:
        """`result` is None for a notify delivery, which writes nothing."""
        self._append(delivery_id, attempt, "written", result)

    def reported(self, delivery_id: str, attempt: int) -> None:
        self._append(delivery_id, attempt, "reported", None)

    def compact(self, keep: timedelta = timedelta(days=30)) -> int:
        """Rewrites the journal as one line per attempt last touched within `keep`; returns how
        many attempts it forgot. A journal it would not change is left as it is.

        Lines this version cannot read are dropped with the rest, including lines a newer
        version of Drop wrote in a shape this one does not know. The rewrite replaces the file,
        so it must not run while anything else appends to the journal: call it from the thread
        that handles deliveries, between deliveries (at start-up, for one)."""
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return 0
        latest = _fold(raw)
        cutoff = now_utc() - keep
        kept = {key: value for key, value in latest.items() if value.at >= cutoff}
        text = "".join(_line(d, a, value.entry.state, value.entry.result, value.at)
                       for (d, a), value in kept.items())
        if text.encode("ascii") != raw:
            write_atomically(self.path, text, newline="\n")
            fsync_dir(self.path.parent)  # else a power cut could bring the old file back
        return len(latest) - len(kept)

    def _append(self, delivery_id: str, attempt: int, state: str,
                result: DeliveryResult | None) -> None:
        data = _line(delivery_id, attempt, state, result, now_utc()).encode("ascii")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        created = not self.path.exists()
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
        with open(fd, "r+b") as f:
            end = f.seek(0, os.SEEK_END)
            if end:
                f.seek(end - 1)
                if f.read(1) != b"\n":  # a line torn by a crash: keep it on a line of its own
                    data = b"\n" + data
                f.seek(0, os.SEEK_END)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if created:  # the new file's name, as well as its first line, must survive a power cut
            fsync_dir(self.path.parent)

    def _read(self) -> dict[tuple[str, int], _Latest]:
        try:
            return _fold(self.path.read_bytes())
        except FileNotFoundError:
            return {}


def _fold(raw: bytes) -> dict[tuple[str, int], _Latest]:
    """Every attempt's latest state, in the order of their latest lines. `reported` keeps the
    result its `written` line gave."""
    latest: dict[tuple[str, int], _Latest] = {}
    for line in raw.split(b"\n"):
        record = _parse(line)
        if record is None:
            continue
        key, state, result, at = record
        previous = latest.pop(key, None)
        if state == "reported" and result is None and previous is not None:
            result = previous.entry.result
        latest[key] = _Latest(JournalEntry(state, result), at)
    return latest


def _line(delivery_id: str, attempt: int, state: str, result: DeliveryResult | None,
          at: datetime) -> str:
    # ASCII escapes: a path that is not valid UTF-8 (a lone surrogate on Linux) still fits.
    return json.dumps({"d": delivery_id, "a": attempt, "state": state, "at": to_iso(at),
                       "result": None if result is None else result.as_json()}) + "\n"


def _parse(line: bytes) -> tuple[tuple[str, int], str, DeliveryResult | None, datetime] | None:
    try:
        obj = json.loads(line)
    except ValueError:  # torn, empty or not UTF-8
        return None
    if not isinstance(obj, dict):
        return None
    d, a, state, at = obj.get("d"), obj.get("a"), obj.get("state"), obj.get("at")
    if not isinstance(d, str) or type(a) is not int or state not in STATES \
            or not isinstance(at, str):
        return None
    try:
        when = from_iso(at)
        result = None if obj.get("result") is None else DeliveryResult.from_json(obj["result"])
    except ValueError:
        return None
    if state == "writing" and result is not None:
        return None
    return (d, a), state, result, when
