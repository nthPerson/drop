"""Feed routes: `/api/v1/items` and the live event stream `/api/v1/events`."""

import re
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from drop.common.ids import is_id
from drop.common.timeutil import from_iso, now_utc, to_iso
from drop.server import db, items
from drop.server.access import Identity, require_owner
from drop.server.errors import ApiError
from drop.server.events import EventLog, sse_frames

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
) -> dict[str, Any]:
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
    )
    page, next_before = items.list_items(conn, before, limit, filters,
                                         viewer=identity.device_id)
    return {"items": page, "next_before": next_before}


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
def mark_seen(item_id: str, request: Request, identity: Owner, conn: Conn) -> dict[str, str]:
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
    """

    def __init__(self, log: EventLog, since: int) -> None:
        super().__init__(
            sse_frames(log, since),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        self._log = log

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                await self.body_iterator.aclose()  # type: ignore[attr-defined]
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
async def stream_events(request: Request, since: str | None = None) -> StreamingResponse:
    start = _start_after(request.headers.get("last-event-id"), since)
    # Its own connection, not `get_conn`'s: this one lives as long as the stream and only ever
    # runs short reads in a worker thread.
    log, last = await run_in_threadpool(_open_log, request)
    # A sequence past the end comes from another database (a restore): follow from now on.
    return _EventStream(log, last if start is None else min(start, last))
