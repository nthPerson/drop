"""Which machines are online: a machine is online while at least one of its agent's event streams
is open, and for `PRESENCE_GRACE_S` after the last one closes, so the stream's regular rollover
(every `events.MAX_STREAM_S`) never shows it going offline and back.

A machine's other streams (`/events` opened with its token, or naming it on W) are watched, not
joined: revoking the machine ends them too, but they never make it online.

The registry lives in the process (one per process, shared by both listeners) and knows nothing
of the database: `on_change` hears each transition, and the app records it with
`record_presence` on a single writer thread, which keeps the writes in order. Logs carry ids only.
"""

import asyncio
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from drop.common.timeutil import now_utc, to_iso
from drop.server import db
from drop.server.config import Settings
from drop.server.events import Broker, EventLog

log = logging.getLogger(__name__)

PRESENCE_GRACE_S = 15.0


@dataclass(eq=False)
class Ticket:
    """One open stream of a device. When the machine is revoked, `kicked` becomes true at once
    (under the registry's lock) and `closed` is set on the ticket's loop; `closed` is None for a
    ticket taken outside an event loop, which nothing can wake."""

    device_id: str
    closed: asyncio.Event | None
    _loop: asyncio.AbstractEventLoop | None = field(default=None, repr=False)
    kicked: bool = False


class Presence:
    """Every method is safe from any thread. `on_change(device_id, online)` is called after the
    lock is released, in the caller's thread, once per transition: online at the first stream
    of a device that was offline, offline from `due()` once its grace has passed."""

    def __init__(
        self, *, grace_s: float = PRESENCE_GRACE_S, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.grace_s = grace_s
        self.clock = clock
        self.on_change: Callable[[str, bool], None] | None = None
        self._lock = threading.Lock()
        self._streams: dict[str, set[Ticket]] = {}
        self._watched: dict[str, set[Ticket]] = {}  # streams kicked too, never online
        self._left_at: dict[str, float] = {}  # no stream open, grace not yet over

    @staticmethod
    def _ticket(device_id: str) -> Ticket:
        try:
            loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        return Ticket(device_id, asyncio.Event() if loop is not None else None, loop)

    def join(self, device_id: str) -> Ticket:
        ticket = self.watch(device_id)
        self.promote(ticket)
        return ticket

    def leave(self, ticket: Ticket) -> None:
        with self._lock:
            streams = self._streams.get(ticket.device_id)
            if streams is None or ticket not in streams:
                return
            streams.discard(ticket)
            if not streams:
                del self._streams[ticket.device_id]
                self._left_at[ticket.device_id] = self.clock()

    def watch(self, device_id: str) -> Ticket:
        """A stream that `kick` must end but that says nothing about presence."""
        ticket = self._ticket(device_id)
        with self._lock:
            self._watched.setdefault(device_id, set()).add(ticket)
        return ticket

    def promote(self, ticket: Ticket) -> bool:
        """A watched ticket becomes a joined one (the device online, as `join`), unless it has
        been kicked already: then False, and nothing changes. A stream that watches first,
        checks that its device is not revoked, then promotes cannot miss a revocation."""
        device_id = ticket.device_id
        with self._lock:
            if ticket.kicked:
                return False
            watched = self._watched.get(device_id)
            if watched is not None:
                watched.discard(ticket)
                if not watched:
                    del self._watched[device_id]
            came_online = device_id not in self._streams and device_id not in self._left_at
            self._left_at.pop(device_id, None)
            self._streams.setdefault(device_id, set()).add(ticket)
        if came_online:
            self._changed(device_id, True)
        return True

    def unwatch(self, ticket: Ticket) -> None:
        with self._lock:
            watched = self._watched.get(ticket.device_id)
            if watched is not None:
                watched.discard(ticket)
                if not watched:
                    del self._watched[ticket.device_id]

    def due(self) -> list[str]:
        """The devices whose grace is over: forgotten, and reported offline."""
        with self._lock:
            now = self.clock()
            gone = [d for d, at in self._left_at.items() if now - at >= self.grace_s]
            for device_id in gone:
                del self._left_at[device_id]
        for device_id in gone:
            self._changed(device_id, False)
        return gone

    def online(self, device_id: str) -> bool:
        with self._lock:
            return device_id in self._streams or device_id in self._left_at

    def kick(self, device_id: str) -> None:
        """End every open stream of the device, joined or watched."""
        with self._lock:
            tickets = [*self._streams.get(device_id, ()), *self._watched.get(device_id, ())]
            for ticket in tickets:
                ticket.kicked = True
        for ticket in tickets:
            if ticket.closed is None or ticket._loop is None:
                continue
            try:
                ticket._loop.call_soon_threadsafe(ticket.closed.set)
            except RuntimeError:  # that loop has closed; its stream has ended with it
                pass

    def _changed(self, device_id: str, online: bool) -> None:
        if self.on_change is not None:
            self.on_change(device_id, online)


def record_presence(settings: Settings, broker: Broker, device_id: str, online: bool) -> None:
    """A transition, in one transaction: the machine's `last_seen_at` and `device.online` or
    `device.offline`."""
    try:
        _record(settings, broker, device_id, online)
    except (sqlite3.Error, OSError) as exc:
        log.error("presence not recorded: device=%s (%s)", device_id, type(exc).__name__)
        return
    log.info("device %s: id=%s", "online" if online else "offline", device_id)


def _record(settings: Settings, broker: Broker, device_id: str, online: bool) -> None:
    conn = db.connect(settings.data_dir / "drop.db")
    try:
        events = EventLog(conn, broker)
        with events.tx():
            conn.execute(
                "UPDATE devices SET last_seen_at = ? WHERE id = ?", (to_iso(now_utc()), device_id)
            )
            events.append("device.online" if online else "device.offline", device_id=device_id)
    finally:
        conn.close()
