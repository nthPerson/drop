"""Delivery routes, on both listeners: sending an item to a machine, reading deliveries, and the
owner's retry, cancel and dismiss (contracts C2 to C4). The agent's routes are T's alone."""

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Request

from drop.common.ids import is_id
from drop.common.timeutil import now_utc
from drop.server import db, deliveries, items
from drop.server.access import Identity, require_owner
from drop.server.errors import ApiError
from drop.server.events import EventLog

# Included into W's and T's `api` routers; carries `require_owner` itself so it is never open
# (on T, `require_owner` is overridden by the device check).
router = APIRouter(dependencies=[Depends(require_owner)])

Conn = Annotated[sqlite3.Connection, Depends(db.get_conn)]
Owner = Annotated[Identity, Depends(require_owner)]
JsonObject = Annotated[dict[str, Any], Body()]


def _events(request: Request, conn: sqlite3.Connection) -> EventLog:
    return EventLog(conn, request.app.state.broker)


@router.post("/items/{item_id}/deliveries", status_code=201)
def create_delivery(
    item_id: str, body: JsonObject, request: Request, identity: Owner, conn: Conn
) -> dict[str, Any]:
    # Which listener accepted the request says how the delivery was asked for.
    requested_via = deliveries.via(getattr(request.app.state, "item_origin", "web"))
    delivery = deliveries.create_delivery(
        conn, _events(request, conn), item_id=item_id,
        dest=deliveries.parse_destination(body), requested_by=identity.device_id,
        requested_via=requested_via, now=now_utc(),
    )
    return {"delivery": delivery,
            "item": items.get_item(conn, item_id, viewer=identity.device_id)}


def _statuses(raw: str) -> frozenset[str]:
    statuses = raw.split(",")
    if not all(s in deliveries.STATUSES for s in statuses):
        raise ApiError(422, "bad_status", "status is a comma list of pending, claimed, delivered,"
                                          " failed, cancelled and expired.")
    return frozenset(statuses)


@router.get("/deliveries")
def list_deliveries(
    conn: Conn,
    target: str | None = None,
    status: str | None = None,
    dismissed: bool | None = None,
    before: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> dict[str, Any]:
    if target is not None and not is_id(target):
        raise ApiError(422, "bad_target", "target is the id of a device.")
    statuses = frozenset() if status is None else _statuses(status)
    if before is not None and not is_id(before):
        raise ApiError(422, "bad_before", "before is the id of a delivery.")
    page, next_before = deliveries.list_deliveries(
        conn, target_id=target, statuses=statuses, dismissed=dismissed, before=before,
        limit=limit,
    )
    return {"deliveries": page, "next_before": next_before}


@router.get("/deliveries/{delivery_id}")
def get_delivery(delivery_id: str, conn: Conn) -> dict[str, Any]:
    return deliveries.delivery_json(conn, delivery_id)


@router.post("/deliveries/{delivery_id}/retry")
def retry_delivery(
    delivery_id: str, request: Request, identity: Owner, conn: Conn
) -> dict[str, Any]:
    return deliveries.retry(conn, _events(request, conn), delivery_id, now_utc(),
                            actor=identity.device_id)


@router.post("/deliveries/{delivery_id}/cancel")
def cancel_delivery(
    delivery_id: str, request: Request, identity: Owner, conn: Conn
) -> dict[str, Any]:
    return deliveries.cancel(conn, _events(request, conn), delivery_id, now_utc(),
                             actor=identity.device_id)


@router.put("/deliveries/{delivery_id}/dismissed")
def dismiss_delivery(delivery_id: str, conn: Conn) -> dict[str, Any]:
    return deliveries.dismiss(conn, delivery_id, now_utc())
