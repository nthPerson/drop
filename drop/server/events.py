"""The event log (`events` table), the broker that wakes live streams, and SSE framing.

Every change to an item appends one event inside the same transaction as the change. Streams
read the log by sequence number, so a client that reconnects with its last sequence misses
nothing. The broker only says "something new may be there"; the log is the source of truth.
"""

import asyncio
import json
import sqlite3
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from typing import Any

from starlette.concurrency import run_in_threadpool

from drop.common.timeutil import now_utc, to_iso
from drop.server import db

EVENT_TYPES = frozenset({
    "item.created", "item.updated", "item.deleted", "item.expired", "item.seen",
    "delivery.created", "delivery.claimed", "delivery.delivered", "delivery.failed",
    "delivery.cancelled", "delivery.expired", "delivery.requeued",
    "device.online", "device.offline", "device.updated",
})

PING = ": ping\n\n"
# A stream is authorised once, when it opens; ending it after this long makes the client
# reconnect and pass `require_owner` again (expired Access token, revoked device).
MAX_STREAM_S = 600.0


def _wake(fut: asyncio.Future[None]) -> None:
    if not fut.done():  # a waiter that timed out has a cancelled future
        fut.set_result(None)


class Broker:
    """Wakes every waiting stream. One per process, in `app.state.broker`.

    `notify` may be called from any thread (sync handlers run in a threadpool); `wait` runs on an
    event loop. `generation` counts notifies, so a stream that read it before querying the log
    can pass it to `wait` and cannot sleep through a notify that came in between.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Future[None]]] = set()
        self._generation = 0
        self.closed = False

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def close(self) -> None:
        """The server is shutting down: every stream ends now instead of holding it up (its
        client reconnects to the next server with `Last-Event-ID`)."""
        self.closed = True
        self.notify()

    def notify(self) -> None:
        with self._lock:
            self._generation += 1
            waiters, self._waiters = self._waiters, set()
        for loop, fut in waiters:
            try:
                loop.call_soon_threadsafe(_wake, fut)
            except RuntimeError:  # that loop has closed; nobody is waiting there any more
                pass

    async def wait(self, timeout: float, *, seen: int | None = None) -> bool:
        """True when notified (or already notified after generation `seen`), False on timeout."""
        loop = asyncio.get_running_loop()
        waiter = (loop, loop.create_future())
        with self._lock:
            if self.closed or (seen is not None and seen != self._generation):
                return True
            self._waiters.add(waiter)
        try:
            await asyncio.wait_for(waiter[1], timeout)
            return True
        except TimeoutError:
            return False
        finally:
            with self._lock:
                self._waiters.discard(waiter)


class EventLog:
    """Appends to and reads the `events` table on one connection.

    Inside a transaction, use `EventLog.tx()` rather than `db.tx`: the broker is notified only
    after COMMIT, so a stream woken by it always finds the new rows.
    """

    def __init__(self, conn: sqlite3.Connection, broker: Broker | None = None) -> None:
        self.conn = conn
        self.broker = broker
        self._in_tx = False
        self._owed = False

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        self._in_tx, self._owed = True, False
        try:
            with db.tx(self.conn):
                yield self.conn
        except BaseException:
            self._owed = False
            raise
        finally:
            self._in_tx = False
        if self._owed:
            self._owed = False
            self._notify()

    def append(
        self,
        type: str,
        *,
        item_id: str | None = None,
        device_id: str | None = None,
        actor: str = "",
        detail: dict[str, Any] | None = None,
    ) -> int:
        if type not in EVENT_TYPES:
            raise ValueError(f"unknown event type {type!r}")
        if self.conn.in_transaction and not self._in_tx:
            raise RuntimeError("inside a transaction, append through EventLog.tx()")
        seq = self.conn.execute(
            "INSERT INTO events (at, type, item_id, device_id, actor, detail) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (to_iso(now_utc()), type, item_id, device_id, actor, json.dumps(detail or {})),
        ).lastrowid
        assert seq is not None
        if self._in_tx:
            self._owed = True  # fired by tx() after COMMIT
        else:
            self._notify()  # autocommit: the row is already visible
        return seq

    def _notify(self) -> None:
        if self.broker is not None:
            self.broker.notify()

    def since(self, seq: int, limit: int = 500) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT seq, at, type, item_id, device_id, actor, detail FROM events "
            "WHERE seq > ? ORDER BY seq LIMIT ?",
            (seq, limit),
        ).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]

    def last_seq(self) -> int:
        return self.conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]


def _frame(event: dict[str, Any]) -> str:
    data = {k: event[k] for k in ("seq", "type", "item_id", "at")}
    return f"id: {event['seq']}\nevent: {event['type']}\ndata: {json.dumps(data)}\n\n"


async def sse_frames(
    log: EventLog,
    since: int,
    ping_s: float = 20,
    max_s: float | None = None,
    *,
    accept: Callable[[dict[str, Any]], bool] | None = None,
    stop: Callable[[], bool] | None = None,
    clock: Callable[[], float] | None = None,
) -> AsyncIterator[str]:
    """One frame per event after `since`, then a ping whenever `ping_s` passes with nothing new.

    Reads run in a worker thread, each a short query, so the event loop never blocks on SQLite.
    A stream is authorised only when it opens, so it ends normally after `max_s` (default
    `MAX_STREAM_S`) and the client must reconnect (with `Last-Event-ID`) and pass the owner check
    again. At the deadline the current highest sequence is read once; events up to it are still
    sent, later ones are left for the next stream. The caller may also stop early.

    `accept(event)` narrows the stream (an agent sees only its own deliveries): an event it
    refuses is not sent, but the stream moves past it all the same. `stop()` true ends the
    stream at once; it is asked whenever the stream wakes, so whoever makes it true notifies the
    broker (an agent's stream when its machine is revoked). `clock` (seconds, monotonic) replaces
    the event loop's clock, for tests.
    """
    if clock is None:
        clock = asyncio.get_running_loop().time
    deadline = clock() + (MAX_STREAM_S if max_s is None else max_s)
    cut_off: int | None = None
    last = since
    quiet_since = clock()
    while True:
        if log.broker is not None and log.broker.closed:
            return  # shutting down
        if stop is not None and stop():
            return
        if cut_off is None and clock() >= deadline:
            cut_off = await run_in_threadpool(log.last_seq)
        seen = log.broker.generation if log.broker is not None else None
        events = await run_in_threadpool(log.since, last)
        if cut_off is not None:
            events = [e for e in events if e["seq"] <= cut_off]
        sent = False
        for event in events:
            last = event["seq"]
            if accept is None or accept(event):
                yield _frame(event)
                sent = True
        if sent:
            quiet_since = clock()
        if events:
            continue  # there may be more after this batch
        if cut_off is not None:
            return  # everything up to the cut-off has been sent
        now = clock()
        if now >= deadline:
            continue  # take the cut-off, then send what is left up to it
        until_ping = ping_s - (now - quiet_since)
        if until_ping <= 0:
            yield PING
            quiet_since = clock()
            continue
        remaining = min(until_ping, deadline - now)
        if log.broker is None:
            await asyncio.sleep(remaining)
        else:
            await log.broker.wait(remaining, seen=seen)
