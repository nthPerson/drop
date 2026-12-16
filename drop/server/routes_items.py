"""Feed routes: `/api/v1/items` and the live event stream `/api/v1/events`."""

import asyncio
import re
import sqlite3
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from drop.common.ids import is_id
from drop.common.timeutil import from_iso, now_utc, to_iso
from drop.server import db, items, search
from drop.server.access import Identity, require_owner
from drop.server.errors import ApiError
from drop.server.events import EventLog, sse_frames
from drop.server.presence import Presence, Ticket

# Included into app_web's `api` router; carries `require_owner` itself so it is never open.
router = APIRouter(dependencies=[Depends(require_owner)])

Conn = Annotated[sqlite3.Connection, Depends(db.get_conn)]
Owner = Annotated[Identity, Depends(require_owner)]
JsonObject = Annotated[dict[str, Any], Body()]

_SEQ = re.compile(r"[0-9]{1,18}")


def _events(request: Request, conn: sqlite3.Connection) -> EventLog:
    return EventLog(conn, request.app.state.broker)


@router.post("/items", status_code=201)
def create_item(
    body: JsonObject,
    request: Request,
    identity: Owner,
    conn: Conn,
) -> dict[str, Any]:
    state = request.app.state
    # Which listener accepted the request says where the item came from.
    return items.create_item(conn, _events(request, conn), state.blobs, state.settings,
                             identity, body, origin=getattr(state, "item_origin", "web"))


def _is_timestamp(value: str) -> bool:
    """True only for the exact `to_iso` form, such as 2026-12-14T19:03:22Z."""
    try:
        return to_iso(from_iso(value)) == value
    except ValueError:
        return False


@router.get("/items")
def list_items(
    identity: Owner,
    conn: Conn,
    before: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    pinned: bool | None = None,
    kind: str | None = None,
    sender: Annotated[str | None, Query(alias="from")] = None,
    since: str | None = None,
    q: str | None = None,
    count: bool = False,
) -> dict[str, Any]:
    """A page of the feed, newest first; every filter given is ANDed. `q` is words that must all
    occur in the title, the text or a file name. With `count`, `total` is how many items match
    on every page (`before` and `limit` aside)."""
    if before is not None and not is_id(before):
        raise ApiError(422, "bad_before", "before is the id of an item.")
    if sender is not None and not is_id(sender):
        raise ApiError(422, "bad_from", "from is the id of a device.")
    if since is not None and not _is_timestamp(since):
        raise ApiError(422, "bad_since", "since is a UTC timestamp such as 2026-12-14T19:03:22Z.")
    filters = items.ListFilters(
        pinned=pinned,
        kinds=frozenset() if kind is None else items.parse_kinds(kind),
        sender_id=sender,
        since=since,
        terms=() if q is None else search.parse_query(q),
    )
    page, next_before = items.list_items(conn, before, limit, filters,
                                         viewer=identity.device_id)
    answer: dict[str, Any] = {"items": page, "next_before": next_before}
    if count:
        answer["total"] = items.count_items(conn, filters)
    return answer


@router.get("/items/{item_id}")
def get_item(item_id: str, identity: Owner, conn: Conn) -> dict[str, Any]:
    return items.get_item(conn, item_id, viewer=identity.device_id)


@router.put("/items/{item_id}/pin")
def pin_item(item_id: str, request: Request, identity: Owner, conn: Conn) -> dict[str, Any]:
    return items.set_pinned(conn, _events(request, conn), request.app.state.settings,
                            item_id, True, now_utc(), identity.device_id)


@router.delete("/items/{item_id}/pin")
def unpin_item(item_id: str, request: Request, identity: Owner, conn: Conn) -> dict[str, Any]:
    return items.set_pinned(conn, _events(request, conn), request.app.state.settings,
                            item_id, False, now_utc(), identity.device_id)


@router.put("/items/{item_id}/seen")
def mark_seen(item_id: str, request: Request, identity: Owner, conn: Conn) -> dict[str, str | None]:
    seen_at = items.mark_seen(conn, _events(request, conn), item_id, identity.device_id,
                              now_utc())
    return {"item_id": item_id, "seen_at": seen_at}


@router.delete("/items/{item_id}", status_code=204)
def delete_item(item_id: str, request: Request, identity: Owner, conn: Conn) -> Response:
    items.delete_item(conn, _events(request, conn), item_id, now_utc(), identity.device_id)
    return Response(status_code=204)


def _start_after(last_event_id: str | None, since: str | None) -> int | None:
    """The sequence to start after: `Last-Event-ID` wins over `?since=`; None means "now"."""
    value = last_event_id or since
    if value is None:
        return None
    if not _SEQ.fullmatch(value):
        raise ApiError(422, "bad_since", "since is a whole number, 0 or more.")
    return int(value)


class _EventStream(StreamingResponse):
    """An SSE response that owns its log's connection and closes it when it ends.

    It ends normally after `events.MAX_STREAM_S`, so the browser reconnects with `Last-Event-ID`
    and is authorised again. Starlette cancels it earlier if the client disconnects. Either way
    the `finally` here closes the frame generator and the connection.

    A stream opened for a device (`device_id`) also ends at once when that device is revoked,
    or when the token it was opened with (`token_hash`, on T) is replaced. It watches the device
    in `presence` (which never makes it online) before it checks, on its own connection, that
    the device is still live and still holds that token: a revocation or a replacing enrolment
    that committed after the request was authorised is seen by the check or kicks the ticket,
    so the stream sends nothing further either way.
    """

    def __init__(
        self,
        log: EventLog,
        since: int,
        *,
        presence: Presence | None = None,
        device_id: str | None = None,
        token_hash: str | None = None,
        accept: Callable[[dict[str, Any]], bool] | None = None,
    ) -> None:
        super().__init__(
            sse_frames(log, since, accept=accept, stop=self._stopped),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        self._log = log
        self._presence = presence
        self._device_id = device_id
        self._token_hash = token_hash
        self._ticket: Ticket | None = None
        self._refused = False

    def _stopped(self) -> bool:
        return self._refused or (self._ticket is not None and self._ticket.kicked)

    def _gone(self) -> bool:
        """The device was revoked, or the token this stream was opened with was replaced."""
        row = self._log.conn.execute(
            "SELECT revoked_at, token_hash FROM devices WHERE id = ?", (self._device_id,)
        ).fetchone()
        return row is None or row["revoked_at"] is not None or (
            self._token_hash is not None and row["token_hash"] != self._token_hash)

    def _admit(self, presence: Presence, ticket: Ticket) -> bool:
        """The stream may run (its device was live after the ticket was registered)."""
        return not ticket.kicked

    def _release(self, presence: Presence, ticket: Ticket) -> None:
        presence.unwatch(ticket)

    async def _wake_when_kicked(self, closed: asyncio.Event) -> None:
        # The frames wait on the broker; a notify makes them look at `_stopped` again.
        await closed.wait()
        if self._log.broker is not None:
            self._log.broker.notify()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        presence, device_id = self._presence, self._device_id
        ticket = watcher = None
        if presence is not None and device_id is not None:
            ticket = self._ticket = presence.watch(device_id)
            if ticket.closed is not None:
                watcher = asyncio.ensure_future(self._wake_when_kicked(ticket.closed))
        try:
            if presence is not None and ticket is not None:
                self._refused = (await run_in_threadpool(self._gone)
                                 or not self._admit(presence, ticket))
            await super().__call__(scope, receive, send)
        finally:
            if watcher is not None:
                watcher.cancel()
            try:
                await self.body_iterator.aclose()  # type: ignore[attr-defined]
            finally:
                try:
                    if presence is not None and ticket is not None:
                        self._release(presence, ticket)
                finally:
                    await run_in_threadpool(self._log.conn.close)


def _open_log(request: Request) -> tuple[EventLog, int]:
    conn = db.connect(request.app.state.settings.data_dir / "drop.db")
    try:
        log = EventLog(conn, request.app.state.broker)
        return log, log.last_seq()
    except BaseException:
        conn.close()
        raise


@router.get("/events")
async def stream_events(
    request: Request, identity: Owner, since: str | None = None
) -> StreamingResponse:
    start = _start_after(request.headers.get("last-event-id"), since)
    # Its own connection, not `get_conn`'s: this one lives as long as the stream and only ever
    # runs short reads in a worker thread.
    log, last = await run_in_threadpool(_open_log, request)
    # A sequence past the end comes from another database (a restore): follow from now on.
    # Revoking the device it was opened for ends it (on W, only a stream naming a machine).
    return _EventStream(log, last if start is None else min(start, last),
                        presence=request.app.state.presence, device_id=identity.device_id,
                        token_hash=identity.token_hash)
