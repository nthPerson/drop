"""The desktop's record of recent arrivals, `<config_dir>/agent/recent.json`: what a toast's
buttons act on. The agent writes it (`hooks.WindowsDesktop`); the `nth-drop:` handler reads it.

A toast's URI names an arrival by its delivery id and a random key (`key`), so a web page that
launches a `nth-drop:` URI finds nothing: it cannot know the key. The file holds the newest
`MAX_ARRIVALS`, newest first, written whole and atomically."""

from __future__ import annotations

import hmac
import json
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path

from drop.agent.model import Claimed, DeliveryResult
from drop.common.destinations import is_root_alias
from drop.common.fsops import write_atomically
from drop.common.ids import is_id
from drop.common.results import MAX_RESULT_PATH
from drop.common.timeutil import now_utc, to_iso
from drop.desktop.toast import toast_text

MAX_ARRIVALS = 20
MAX_PLACED = 20  # the names kept of one delivery; only the first is acted on
MAX_FILE_BYTES = 4 * 1024 * 1024
RECORD_TRIES = 10
RECORD_WAIT_S = 0.05
LABEL_CHARS = 200
SENDER_CHARS = 64
MODES = ("folder", "notify")
KEY = re.compile(r"[0-9a-f]{32}")
_KIND = re.compile(r"[a-z]{1,16}")
_AT = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z")


@dataclass(frozen=True)
class Arrival:
    """One delivery as the desktop shows it. `root` is the alias it went to (None for a
    notice); `placed` the result's names relative to the root, `/`-separated; `renamed` whether
    any name was changed on the way; `label` and `sender` already `toast_text`."""

    delivery: str
    item: str
    kind: str
    mode: str
    root: str | None
    placed: tuple[str, ...]
    renamed: bool
    label: str
    sender: str
    at: str
    key: str

    def as_json(self) -> dict:
        return {**asdict(self), "placed": list(self.placed)}

    @classmethod
    def from_json(cls, obj: object) -> Arrival:
        """The inverse of `as_json`; `ValueError` for anything else."""
        if not isinstance(obj, dict) or set(obj) != {f.name for f in fields(cls)}:
            raise ValueError("not an arrival")
        placed = obj["placed"]
        if not (isinstance(placed, list) and len(placed) <= MAX_PLACED
                and all(isinstance(p, str) and len(p) <= MAX_RESULT_PATH for p in placed)):
            raise ValueError("bad placed")
        arrival = cls(**{**obj, "placed": tuple(placed)})
        if not _valid(arrival):
            raise ValueError("bad arrival")
        return arrival


def _valid(a: Arrival) -> bool:
    def text(value: object, limit: int) -> bool:
        return isinstance(value, str) and toast_text(value, limit) == value

    return (is_id(a.delivery) and is_id(a.item) and isinstance(a.kind, str)
            and _KIND.fullmatch(a.kind) is not None and a.mode in MODES
            and (a.root is None if a.mode == "notify" else is_root_alias(a.root))
            and isinstance(a.renamed, bool) and text(a.label, LABEL_CHARS)
            and text(a.sender, SENDER_CHARS) and isinstance(a.at, str)
            and _AT.fullmatch(a.at) is not None
            and isinstance(a.key, str) and KEY.fullmatch(a.key) is not None)


def label_of(item: dict) -> str:
    """What a toast calls the item, as the server's notices do: its title, else its first
    entry's top segment, else the start of its text."""
    title = item.get("title")
    if isinstance(title, str) and title:
        return title
    entries = item.get("entries")
    if isinstance(entries, list) and entries and isinstance(entries[0], dict) \
            and isinstance(entries[0].get("path"), str):
        return entries[0]["path"].split("/", 1)[0]
    text = item.get("text")
    return text if isinstance(text, str) else ""


def arrival_for(c: Claimed, result: DeliveryResult | None, *,
                now: datetime | None = None) -> Arrival:
    """The arrival of the delivery `c` that landed as `result` (None for a notice), with a new
    key; `ValueError` when the delivery does not read as one."""
    delivery, item = c.delivery, c.item
    mode = delivery.get("mode")
    sender = item.get("sender")
    name = sender.get("name") if isinstance(sender, dict) else None
    arrival = Arrival(
        delivery=delivery.get("id"), item=item.get("id"), kind=item.get("kind"), mode=mode,
        root=delivery.get("root") if mode == "folder" else None,
        placed=tuple(result.placed[:MAX_PLACED]) if result is not None else (),
        renamed=bool(result is not None and result.renames),
        label=toast_text(label_of(item), LABEL_CHARS), sender=toast_text(name, SENDER_CHARS),
        at=to_iso(now or now_utc()), key=secrets.token_hex(16))
    if not _valid(arrival) or not all(isinstance(p, str) for p in arrival.placed):
        raise ValueError("not a delivery the desktop can show")
    return arrival


def read(path: Path) -> list[Arrival]:
    """The arrivals recorded, newest first; [] for a missing or damaged file. An entry that
    does not read as an arrival is skipped."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_FILE_BYTES + 1)
        data = json.loads(raw) if len(raw) <= MAX_FILE_BYTES else None
    except (OSError, ValueError):
        return []
    entries = data.get("arrivals") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return []
    found = []
    for entry in entries[:MAX_ARRIVALS]:
        try:
            found.append(Arrival.from_json(entry))
        except (TypeError, ValueError):
            continue
    return found


def record(path: Path, arrival: Arrival, *,
           sleep: Callable[[float], None] = time.sleep) -> None:
    """Puts `arrival` first (replacing an earlier record of the same delivery) and keeps the
    newest `MAX_ARRIVALS`, writing the file atomically.

    On Windows the replace fails with `PermissionError` while another process (the handler, the
    tray) has the file open, so it is tried `RECORD_TRIES` times, `RECORD_WAIT_S` apart, before
    the error is raised."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for attempt in range(RECORD_TRIES):
        kept = [a for a in read(path) if a.delivery != arrival.delivery]
        arrivals = [arrival, *kept][:MAX_ARRIVALS]
        text = json.dumps({"arrivals": [a.as_json() for a in arrivals]}) + "\n"
        try:
            write_atomically(path, text, newline="\n")
            return
        except PermissionError:
            if attempt == RECORD_TRIES - 1:
                raise
            sleep(RECORD_WAIT_S)


def find(path: Path, delivery: str, key: str) -> Arrival | None:
    """The arrival of `delivery` whose key is `key` (compared in constant time); None when
    there is none."""
    if not (isinstance(key, str) and KEY.fullmatch(key)):
        return None
    for arrival in read(path):
        if arrival.delivery == delivery and hmac.compare_digest(arrival.key.encode("ascii"),
                                                               key.encode("ascii")):
            return arrival
    return None
