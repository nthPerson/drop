# tests/test_events.py
def test_append_and_since(conn):
    from drop.server.events import EventLog
    log = EventLog(conn)
    a = log.append("item.created", item_id="I1"); b = log.append("item.deleted", item_id="I1")
    assert b == a + 1 and [e["type"] for e in log.since(a)] == ["item.deleted"]

def test_item_create_emits_event(dclient, conn):
    dclient.post("/api/v1/items", json={"kind": "text", "text": "x"})
    # (registering the browser appended a `device.updated` before it)
    assert conn.execute("SELECT type FROM events WHERE type LIKE 'item.%'").fetchone()[0] \
        == "item.created"

def test_sse_frames_replay_then_ping(conn):
    import asyncio

    from drop.server.events import EventLog, sse_frames
    log = EventLog(conn)
    log.append("item.created", item_id="A"); log.append("item.created", item_id="B")
    async def take(n):
        out = []
        async for frame in sse_frames(log, since=1, ping_s=0.01):
            out.append(frame)
            if len(out) == n:
                break
        return out
    frames = asyncio.run(take(2))
    assert frames[0].startswith("id: 2\nevent: item.created\ndata: ")
    assert frames[1] == ": ping\n\n"


# --- Additional checks beyond the brief ---------------------------------------------------

import asyncio
import sqlite3
import threading

import pytest

from drop.server import db
from drop.server.events import Broker, EventLog, sse_frames


def test_broker_notify_from_a_thread_wakes_every_waiter():
    async def main():
        broker = Broker()
        waiters = [asyncio.create_task(broker.wait(5)) for _ in range(3)]
        await asyncio.sleep(0.01)
        threading.Thread(target=broker.notify).start()
        return await asyncio.wait_for(asyncio.gather(*waiters), 2)
    assert asyncio.run(main()) == [True, True, True]


def test_broker_wait_times_out_and_sees_earlier_notify():
    async def main():
        broker = Broker()
        seen = broker.generation
        timed_out = await broker.wait(0.01)
        broker.notify()  # between a stream's read of `generation` and its wait
        return timed_out, await broker.wait(5, seen=seen)
    assert asyncio.run(main()) == (False, True)


class _RecordingBroker(Broker):
    def __init__(self, conn):
        super().__init__()
        self.conn, self.calls = conn, []

    def notify(self):
        self.calls.append(self.conn.in_transaction)
        super().notify()


def test_notify_only_after_commit(conn):
    broker = _RecordingBroker(conn)
    log = EventLog(conn, broker)
    with log.tx():
        log.append("item.created", item_id="A")
        log.append("item.updated", item_id="A")
        assert broker.calls == []
    assert broker.calls == [False]  # once, after COMMIT
    with pytest.raises(RuntimeError), log.tx():
        log.append("item.deleted", item_id="A")
        raise RuntimeError("roll back")
    assert broker.calls == [False] and [e["type"] for e in log.since(0)] == [
        "item.created", "item.updated"]


def test_append_inside_plain_tx_refused(events, conn):
    with pytest.raises(RuntimeError), db.tx(conn):
        events.append("item.created", item_id="A")
    with pytest.raises(ValueError):
        events.append("item.exploded")


def test_sse_frames_wake_on_commit_from_another_thread(settings, conn):
    broker = Broker()
    reader = EventLog(conn, broker)

    def write():
        other = db.connect(settings.data_dir / "drop.db")
        writer = EventLog(other, broker)
        with writer.tx():
            writer.append("item.created", item_id="LATE")
        other.close()

    async def main():
        frames = sse_frames(reader, since=0, ping_s=30)
        first = asyncio.ensure_future(frames.__anext__())
        await asyncio.sleep(0.05)  # the stream is now asleep in broker.wait
        threading.Thread(target=write).start()
        frame = await asyncio.wait_for(first, 2)
        await frames.aclose()
        return frame
    assert '"item_id": "LATE"' in asyncio.run(main())


def _stream_scope(query, headers):
    return {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1", "method": "GET", "scheme": "https",
            "path": "/api/v1/events", "raw_path": b"/api/v1/events", "root_path": "",
            "query_string": query, "headers": [(b"host", b"drop.test"), *headers],
            "client": ("127.0.0.1", 1), "server": ("drop.test", 443)}


async def _first_chunk(app, query=b"", headers=()):
    """Drive the stream over raw ASGI: read until the first body chunk, then hang up."""
    sent = []
    hung_up = asyncio.Event()

    async def receive():
        await hung_up.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)
        if message["type"] == "http.response.body" and message.get("body"):
            hung_up.set()

    await asyncio.wait_for(app(_stream_scope(query, headers), receive, send), 5)
    start = sent[0]
    body = next(m["body"] for m in sent if m["type"] == "http.response.body")
    return start["status"], {k.decode(): v.decode() for k, v in start["headers"]}, body


def test_event_stream_route_replays_and_closes_its_connections(app, conn, monkeypatch):
    log = EventLog(conn)
    log.append("item.created", item_id="A"); log.append("item.created", item_id="B")
    opened = []
    real_connect = db.connect

    def connect(path):
        c = real_connect(path)
        opened.append(c)
        return c
    monkeypatch.setattr(db, "connect", connect)

    status, headers, body = asyncio.run(_first_chunk(app, b"since=0"))
    assert status == 200 and body.startswith(b"id: 1\nevent: item.created\ndata: ")
    assert headers["content-type"].startswith("text/event-stream")
    assert headers["cache-control"] == "no-cache" and headers["x-accel-buffering"] == "no"
    assert len(opened) == 2
    for c in opened:  # the stream's own connection and the request's are both closed
        with pytest.raises(sqlite3.ProgrammingError):
            c.execute("SELECT 1")

    _, _, body = asyncio.run(_first_chunk(app, b"since=0", [(b"last-event-id", b"1")]))
    assert body.startswith(b"id: 2\n")  # Last-Event-ID wins over ?since=


@pytest.mark.parametrize("query,headers", [
    ("?since=-1", {}), ("?since=abc", {}), ("?since=1.5", {}),
    ("", {"Last-Event-ID": "x"}), ("?since=1", {"Last-Event-ID": "-2"}),
])
def test_event_stream_rejects_bad_start(client, query, headers):
    r = client.get(f"/api/v1/events{query}", headers=headers)
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_since"
    assert r.headers["cache-control"] == "private, no-store"


# --- Stream lifetime ------------------------------------------------------------------------

def _ids(frames):
    return [int(f.split("\n", 1)[0][4:]) for f in frames if f.startswith("id: ")]


async def _all_frames(log, since, **kw):
    return [frame async for frame in sse_frames(log, since=since, ping_s=30, **kw)]


def test_sse_frames_end_after_max_lifetime_and_drain_first(conn):
    log = EventLog(conn)
    log.append("item.created", item_id="A"); log.append("item.created", item_id="B")
    frames = asyncio.run(asyncio.wait_for(_all_frames(log, 0, max_s=0), 2))
    assert _ids(frames) == [1, 2]  # already past the cut-off, but nothing committed is dropped


def test_event_appended_just_before_cut_off_is_delivered(settings, conn):
    broker = Broker()
    reader = EventLog(conn, broker)

    def write():
        other = db.connect(settings.data_dir / "drop.db")
        writer = EventLog(other, broker)
        with writer.tx():
            writer.append("item.created", item_id="LATE")
        other.close()

    async def main():
        loop = asyncio.get_running_loop()
        loop.call_later(0.2, threading.Thread(target=write).start)
        started = loop.time()
        frames = await asyncio.wait_for(_all_frames(reader, 0, max_s=0.3), 2)
        return frames, loop.time() - started
    frames, took = asyncio.run(main())
    assert _ids(frames) == [1] and took < 1  # delivered, then the stream ended on time


def test_reconnect_with_last_id_resumes_without_loss_or_duplication(conn):
    log = EventLog(conn)
    for item in "ABC":
        log.append("item.created", item_id=item)
    first = _ids(asyncio.run(asyncio.wait_for(_all_frames(log, 0, max_s=0), 2)))
    log.append("item.deleted", item_id="A")  # while the client is reconnecting
    log.append("item.created", item_id="D")
    second = _ids(asyncio.run(asyncio.wait_for(_all_frames(log, first[-1], max_s=0), 2)))
    assert first == [1, 2, 3] and second == [4, 5]


def test_event_stream_route_ends_cleanly_after_max_lifetime(app, conn, monkeypatch):
    from drop.server import events

    EventLog(conn).append("item.created", item_id="A")
    monkeypatch.setattr(events, "MAX_STREAM_S", 0.05)
    opened = []
    real_connect = db.connect

    def connect(path):
        c = real_connect(path)
        opened.append(c)
        return c
    monkeypatch.setattr(db, "connect", connect)

    async def main():
        sent = []
        never = asyncio.Event()

        async def receive():  # the client never hangs up: only the server can end this
            await never.wait()

        async def send(message):
            sent.append(message)
        await asyncio.wait_for(app(_stream_scope(b"since=0", ()), receive, send), 2)
        return sent
    sent = asyncio.run(main())
    assert sent[0]["type"] == "http.response.start" and sent[0]["status"] == 200
    bodies = [m for m in sent if m["type"] == "http.response.body"]
    assert bodies[-1] == {"type": "http.response.body", "body": b"", "more_body": False}
    assert b"".join(m["body"] for m in bodies).startswith(b"id: 1\nevent: item.created\n")
    assert len(opened) == 2
    for c in opened:
        with pytest.raises(sqlite3.ProgrammingError):
            c.execute("SELECT 1")


def test_stream_ends_at_cut_off_despite_a_steady_flow_of_events(conn):
    captured = []

    class Log(EventLog):
        def since(self, seq, limit=500):
            self.append("item.created", item_id="X")  # a steady flow: one more on every read
            return super().since(seq, limit)

        def last_seq(self):
            captured.append(super().last_seq())
            return captured[-1]
    reader = Log(conn)
    ticks = [0.0]

    def clock():  # every read of the clock is 0.1 s later
        ticks[0] += 0.1
        return ticks[0]

    ids = _ids(asyncio.run(_all_frames(reader, 0, max_s=0.25, clock=clock)))
    assert len(captured) == 1 and captured[0] >= 1
    assert ids == list(range(1, captured[0] + 1))  # everything up to the cut-off, exactly once
    assert reader.last_seq() > captured[0]  # and the flow went on past it


def test_accept_filters_frames(conn):
    log = EventLog(conn)
    log.append("item.created", item_id="A")
    log.append("item.created", item_id="B")
    log.append("item.created", item_id="C")
    frames = asyncio.run(asyncio.wait_for(
        _all_frames(log, 0, max_s=0, accept=lambda e: e["item_id"] != "B"), 2))
    assert _ids(frames) == [1, 3]

    async def first_after_skipped():
        # A skipped event still moves the stream on: it is not read again, and the next frame
        # is a ping, not a repeat.
        stream = sse_frames(log, since=1, ping_s=0.01, accept=lambda e: e["item_id"] == "A")
        try:
            return [await stream.__anext__(), await stream.__anext__()]
        finally:
            await stream.aclose()
    assert asyncio.run(asyncio.wait_for(first_after_skipped(), 2)) == [": ping\n\n"] * 2


def test_stop_ends_a_waiting_stream_once_the_broker_is_notified(conn):
    broker = Broker()
    log = EventLog(conn, broker)
    log.append("item.created", item_id="A")
    stopped = [False]

    async def main():
        frames = []

        async def read():
            async for frame in sse_frames(log, 0, max_s=60, stop=lambda: stopped[0]):
                frames.append(frame)

        reader = asyncio.create_task(read())
        while not frames:
            await asyncio.sleep(0.01)
        stopped[0] = True
        broker.notify()
        await asyncio.wait_for(reader, 2)  # long before its 60 s or a ping
        return frames

    assert _ids(asyncio.run(main())) == [1]
