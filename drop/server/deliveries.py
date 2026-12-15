"""Deliveries: an item sent to one of the owner's machines, into a folder or as a notice, or
to a phone as a notice (stored `delivered` at once; the push is best-effort).

A delivery is `pending` until the machine's agent claims it; a claim lasts `CLAIM_TTL` unless
the agent renews it, and a stale claim returns to `pending` (attempt unchanged) the next time
anyone lists or claims for that machine, or at the next sweep. The agent ends a claim with
`delivered` or `failed`; the owner may cancel an open delivery, retry a failed one and dismiss a
finished one; an item that expires takes its open deliveries with it (`expired`).

Every status change appends a `delivery.*` event whose `device_id` is the target device (a
machine, or a phone for its notice), so a machine's agent can follow its own deliveries. Functions named `*_tx` run inside the caller's
`EventLog.tx()`; the others open their own. Logs carry ids and counts only.
"""

import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from drop.common.destinations import DEFAULT_ROOTS, is_root_alias, normalize_sub
from drop.common.ids import is_id, new_id
from drop.common.results import stored_result
from drop.common.timeutil import to_iso
from drop.server import db, device_names
from drop.server.errors import ApiError, not_found
from drop.server.events import EventLog

log = logging.getLogger(__name__)

CLAIM_TTL = timedelta(minutes=10)
ORPHAN_KEPT = timedelta(days=30)  # a delivery whose item was purged, after it finished
LABEL_CHARS = 60

MODES = frozenset({"folder", "notify"})
VIA = frozenset({"web", "cli", "connector", "shortcut"})  # the schema's CHECK
STATUSES = frozenset({"pending", "claimed", "delivered", "failed", "cancelled", "expired"})
FINAL = frozenset({"delivered", "failed", "cancelled", "expired"})
_WITH_ERROR = frozenset({"failed", "cancelled", "expired"})
_BATCH = 500

_SELECT = (
    "SELECT d.*, t.name AS target_name, t.kind AS target_kind,"
    " r.name AS by_name, r.kind AS by_kind FROM deliveries d"
    " JOIN devices t ON t.id = d.target_device_id"
    " LEFT JOIN devices r ON r.id = d.requested_by_device_id"
)
_RETURNING = " RETURNING id, item_id, target_device_id"


@dataclass(frozen=True)
class Destination:
    target_id: str
    mode: str
    root: str | None = None
    sub: str = ""


def _bad_destination() -> ApiError:
    return ApiError(
        422, "bad_destination",
        "A destination is a machine and a mode (folder or notify); a folder also names a root "
        "and may name a sub-folder, a notification names neither.",
    )


def via(origin: str) -> str:
    """The `requested_via` of a delivery asked for through a listener whose items have `origin`;
    422 `cannot_deliver` for an origin no delivery can have (`share`, the phone's)."""
    if origin not in VIA:
        raise ApiError(422, "cannot_deliver",
                       "An item sent from here cannot be delivered to a machine.")
    return origin


def parse_destination(raw: object) -> Destination:
    """The destination body's shape (C2): strings where strings belong. Values are checked by
    `validate_tx`."""
    if not isinstance(raw, dict):
        raise _bad_destination()
    to, mode, root, sub = raw.get("to"), raw.get("mode"), raw.get("root"), raw.get("sub", "")
    if not (isinstance(to, str) and isinstance(mode, str) and isinstance(sub, str)
            and (root is None or isinstance(root, str))):
        raise _bad_destination()
    return Destination(target_id=to, mode=mode, root=root, sub=sub)


def _roots(agent_state: str | None) -> list[str]:
    """The root aliases a machine's agent reported, in its order; the defaults before it has."""
    try:
        state = json.loads(agent_state) if agent_state is not None else None
    except ValueError:
        state = None
    roots = state.get("roots") if isinstance(state, dict) else None
    if not isinstance(roots, list):
        return list(DEFAULT_ROOTS)
    return [r["alias"] for r in roots if isinstance(r, dict) and is_root_alias(r.get("alias"))]


def _bad_target(conn: sqlite3.Connection) -> ApiError:
    return ApiError(422, "bad_target", "Deliveries go to an enrolled machine.",
                    machines=device_names.live_machine_names(conn))


def validate_tx(conn: sqlite3.Connection, dest: Destination, requested_via: str) -> Destination:
    """Check `dest` in C2's order and return it normalised (the sub-folder in NFC; a notice
    without root or sub-folder). Raises 422 with the first failing condition's code."""
    if requested_via not in VIA:
        raise ValueError(f"unknown requested_via {requested_via!r}")
    target = conn.execute(
        "SELECT id, kind, agent_state FROM devices WHERE id = ? AND kind IN ('machine', 'phone')"
        " AND revoked_at IS NULL",
        (dest.target_id,),
    ).fetchone()
    if target is None:
        raise _bad_target(conn)
    if dest.mode not in MODES:
        raise _bad_destination()
    if target["kind"] == "phone" and dest.mode != "notify":  # a phone takes notices only
        raise _bad_target(conn)
    if dest.mode == "notify":
        if dest.root is not None or dest.sub != "":
            raise _bad_destination()
        return Destination(target_id=dest.target_id, mode="notify")
    roots = _roots(target["agent_state"])
    if dest.root is None or dest.root not in roots:
        raise ApiError(422, "unknown_root", "That machine has no folder by this name.",
                       roots=roots)
    try:
        sub = normalize_sub(dest.sub)
    except ValueError:  # PathError is one too
        raise ApiError(422, "bad_sub",
                       "A sub-folder is a relative path of names every system can hold.") from None
    if requested_via == "connector" and (dest.root != "inbox" or sub != ""):
        raise ApiError(422, "inbox_only",
                       "A connector delivers only to a machine's inbox, or as a notification.")
    return Destination(target_id=dest.target_id, mode="folder", root=dest.root, sub=sub)


def _label(conn: sqlite3.Connection, item_id: str) -> str:
    """What a notice calls the item once it is gone: its title, else its first entry's top
    segment, else the start of its text."""
    row = conn.execute("SELECT title, body_text FROM items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        raise not_found()
    if row["title"]:
        return row["title"]
    entry = conn.execute(
        "SELECT rel_path FROM item_entries WHERE item_id = ? ORDER BY idx LIMIT 1", (item_id,)
    ).fetchone()
    if entry is not None:
        return entry[0].split("/", 1)[0]
    return (row["body_text"] or "")[:LABEL_CHARS]


def _append(events: EventLog, row: sqlite3.Row, status: str, actor: str | None,
            **extra: Any) -> None:
    """The event for `row` (`id, item_id, target_device_id`) entering `status`:
    `delivery.<status>`, or `delivery.requeued` for a return to `pending`."""
    events.append(
        f"delivery.{status}" if status != "pending" else "delivery.requeued",
        item_id=row["item_id"], device_id=row["target_device_id"], actor=actor or "",
        detail={"delivery": row["id"], "status": status, **extra},
    )


def insert_tx(
    conn: sqlite3.Connection,
    events: EventLog,
    *,
    item_id: str,
    dest: Destination,
    requested_by: str | None,
    requested_via: str,
    now: datetime,
) -> str:
    """Validate `dest` and store a delivery of `item_id` (which must exist); returns its id.
    It is `pending` for a machine's agent to claim; a notice to a phone is `delivered` at once,
    because nothing there claims it: the push the notifier sends is best-effort, and nothing
    here waits for it."""
    dest = validate_tx(conn, dest, requested_via)
    label = _label(conn, item_id)
    delivery_id, at = new_id(), to_iso(now)
    kind = conn.execute("SELECT kind FROM devices WHERE id = ?", (dest.target_id,)).fetchone()[0]
    status = "delivered" if kind == "phone" else "pending"
    conn.execute(
        "INSERT INTO deliveries (id, item_id, item_label, target_device_id, mode, root, sub,"
        " status, requested_by_device_id, requested_via, created_at, updated_at, finished_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (delivery_id, item_id, label, dest.target_id, dest.mode, dest.root, dest.sub, status,
         requested_by, requested_via, at, at, at if status == "delivered" else None),
    )
    events.append("delivery.created", item_id=item_id, device_id=dest.target_id,
                  actor=requested_by or "", detail={"delivery": delivery_id, "status": status})
    log.info("delivery created: id=%s item=%s target=%s", delivery_id, item_id, dest.target_id)
    return delivery_id


def create_delivery(
    conn: sqlite3.Connection,
    events: EventLog,
    *,
    item_id: str,
    dest: Destination,
    requested_by: str | None,
    requested_via: str,
    now: datetime,
) -> dict[str, Any]:
    """Send a live item to a machine (C2). The item's target becomes this machine if it had
    none. 404 for a missing or deleted item; 422 for a refused destination (nothing stored)."""
    with events.tx():
        delivery_id = _create_tx(conn, events, item_id=item_id, dest=dest,
                                 requested_by=requested_by, requested_via=requested_via, now=now)
    return delivery_json(conn, delivery_id)


def create_delivery_once(
    conn: sqlite3.Connection,
    events: EventLog,
    *,
    item_id: str,
    dest: Destination,
    requested_by: str | None,
    requested_via: str,
    now: datetime,
    guard: Callable[[sqlite3.Connection], None] | None = None,
) -> tuple[dict[str, Any], bool]:
    """`create_delivery`, unless the same device already asked for the same delivery and it is
    still open: then that one is returned, and nothing is stored. Returns the delivery and
    whether it is new. "The same" is the item, target, mode, root and sub-folder as given, and
    `requested_by`; `pending` and `claimed` are open. `guard(conn)` runs first inside the write
    transaction; whatever it raises stores nothing."""
    with events.tx():
        if guard is not None:
            guard(conn)
        row = conn.execute(
            "SELECT d.id FROM deliveries d JOIN items i ON i.id = d.item_id"
            " WHERE d.item_id = ? AND i.deleted_at IS NULL AND d.target_device_id = ?"
            " AND d.mode = ? AND d.root IS ? AND d.sub = ? AND d.requested_by_device_id IS ?"
            " AND d.status IN ('pending', 'claimed') ORDER BY d.id DESC LIMIT 1",
            (item_id, dest.target_id, dest.mode, dest.root, dest.sub, requested_by),
        ).fetchone()
        if row is not None:
            delivery_id, created = row["id"], False
        else:
            delivery_id = _create_tx(conn, events, item_id=item_id, dest=dest,
                                     requested_by=requested_by, requested_via=requested_via,
                                     now=now)
            created = True
    return delivery_json(conn, delivery_id), created


def _create_tx(
    conn: sqlite3.Connection,
    events: EventLog,
    *,
    item_id: str,
    dest: Destination,
    requested_by: str | None,
    requested_via: str,
    now: datetime,
) -> str:
    """`create_delivery`'s body, inside the caller's `EventLog.tx()`; returns the new id."""
    if not is_id(item_id) or conn.execute(
        "SELECT 1 FROM items WHERE id = ? AND deleted_at IS NULL", (item_id,)
    ).fetchone() is None:
        raise not_found()
    delivery_id = insert_tx(conn, events, item_id=item_id, dest=dest,
                            requested_by=requested_by, requested_via=requested_via, now=now)
    conn.execute(
        "UPDATE items SET target_device_id = ? WHERE id = ? AND target_device_id IS NULL",
        (dest.target_id, item_id),
    )
    return delivery_id


def _device(id_: str | None, name: str | None, kind: str | None) -> dict[str, Any] | None:
    return None if id_ is None or name is None else {"id": id_, "name": name, "kind": kind}


def _json(row: sqlite3.Row) -> dict[str, Any]:
    status = row["status"]
    error = None
    if status in _WITH_ERROR and row["error_code"] is not None:
        error = {"code": row["error_code"], "message": row["error_message"] or ""}
    result = None
    if status == "delivered" and row["result"] is not None:
        result = json.loads(row["result"])
    return {
        "id": row["id"],
        "item_id": row["item_id"],
        "item_label": row["item_label"],
        "target": _device(row["target_device_id"], row["target_name"], row["target_kind"]),
        "mode": row["mode"],
        "root": row["root"],
        "sub": row["sub"],
        "status": status,
        "attempt": row["attempt"],
        "requested_via": row["requested_via"],
        "requested_by": _device(row["requested_by_device_id"], row["by_name"], row["by_kind"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "result": result,
        "error": error,
        "dismissed": row["dismissed_at"] is not None,
    }


def delivery_json(conn: sqlite3.Connection, delivery_id: str) -> dict[str, Any]:
    """The delivery as C1; 404 when there is none."""
    row = None
    if is_id(delivery_id):
        row = conn.execute(f"{_SELECT} WHERE d.id = ?", (delivery_id,)).fetchone()
    if row is None:
        raise not_found()
    return _json(row)


def for_items(conn: sqlite3.Connection, item_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Every delivery of each item, oldest first; an item without any maps to `[]`."""
    found: dict[str, list[dict[str, Any]]] = {i: [] for i in item_ids}
    for i in range(0, len(item_ids), _BATCH):
        batch = item_ids[i : i + _BATCH]
        marks = ",".join("?" * len(batch))
        for row in conn.execute(f"{_SELECT} WHERE d.item_id IN ({marks}) ORDER BY d.id", batch):
            found[row["item_id"]].append(_json(row))
    return found


def list_deliveries(
    conn: sqlite3.Connection,
    *,
    target_id: str | None = None,
    statuses: frozenset[str] = frozenset(),
    dismissed: bool | None = None,
    before: str | None = None,
    limit: int = 20,
) -> tuple[list[dict[str, Any]], str | None]:
    """Deliveries matching every filter given, newest first, older than `before`; the cursor for
    the next page or None. Values are validated by the caller and only ever bound."""
    clauses, params = ["1"], []
    if target_id is not None:
        clauses.append("d.target_device_id = ?")
        params.append(target_id)
    if statuses:
        clauses.append(f"d.status IN ({','.join('?' * len(statuses))})")
        params += sorted(statuses)
    if dismissed is not None:
        clauses.append("d.dismissed_at IS NOT NULL" if dismissed else "d.dismissed_at IS NULL")
    if before is not None:
        clauses.append("d.id < ?")
        params.append(before)
    rows = conn.execute(
        f"{_SELECT} WHERE {' AND '.join(clauses)} ORDER BY d.id DESC LIMIT ?",
        (*params, limit + 1),
    ).fetchall()
    page = [_json(r) for r in rows[:limit]]
    return page, (page[-1]["id"] if len(rows) > limit else None)


def requeue_stale_tx(
    conn: sqlite3.Connection, events: EventLog, now: datetime, *, target_id: str | None = None
) -> int:
    """Return claims older than `CLAIM_TTL` (on `target_id`'s deliveries, or everyone's) to
    `pending`, attempt unchanged; returns how many."""
    sql = (
        "UPDATE deliveries SET status = 'pending', claim_id = NULL, claimed_at = NULL,"
        " progress_bytes = 0, updated_at = ? WHERE status = 'claimed' AND claimed_at <= ?"
    )
    params: list[Any] = [to_iso(now), to_iso(now - CLAIM_TTL)]
    if target_id is not None:
        sql += " AND target_device_id = ?"
        params.append(target_id)
    rows = conn.execute(sql + _RETURNING, params).fetchall()
    for row in rows:
        _append(events, row, "pending", "sweeper")
    if rows:
        log.info("stale claims requeued: count=%d", len(rows))
    return len(rows)


def pending_for(
    conn: sqlite3.Connection, events: EventLog, device_id: str, now: datetime
) -> list[dict[str, Any]]:
    """The machine's `pending` deliveries, oldest first, after requeuing its stale claims."""
    with events.tx():
        requeue_stale_tx(conn, events, now, target_id=device_id)
        rows = conn.execute(
            f"{_SELECT} WHERE d.target_device_id = ? AND d.status = 'pending' ORDER BY d.id",
            (device_id,),
        ).fetchall()
    return [_json(r) for r in rows]


def _status_of(conn: sqlite3.Connection, delivery_id: str, device_id: str | None) -> str | None:
    """The delivery's status, or None when there is none (to `device_id`, when given)."""
    row = conn.execute(
        "SELECT status, target_device_id FROM deliveries WHERE id = ?", (delivery_id,)
    ).fetchone()
    if row is None or (device_id is not None and row["target_device_id"] != device_id):
        return None
    return row["status"]


def claim(
    conn: sqlite3.Connection, events: EventLog, delivery_id: str, device_id: str, now: datetime
) -> tuple[dict[str, Any], str]:
    """The machine takes a `pending` delivery of its own; returns it and the new claim id.
    One conditional UPDATE, so of several claims at once exactly one wins."""
    claim_id, at = new_id(), to_iso(now)
    with events.tx():
        requeue_stale_tx(conn, events, now, target_id=device_id)
        status = None
        rows = conn.execute(
            "UPDATE deliveries SET status = 'claimed', claim_id = ?, claimed_at = ?,"
            " progress_bytes = 0, updated_at = ?"
            " WHERE id = ? AND target_device_id = ? AND status = 'pending'" + _RETURNING,
            (claim_id, at, at, delivery_id, device_id),
        ).fetchall()
        if rows:
            _append(events, rows[0], "claimed", "agent")
        else:
            status = _status_of(conn, delivery_id, device_id)
    if not rows:
        if status is None:
            raise not_found()
        raise ApiError(409, "not_pending", "This delivery is not waiting to be claimed.",
                       status=status)
    log.info("delivery claimed: id=%s device=%s", delivery_id, device_id)
    return delivery_json(conn, delivery_id), claim_id


def _update_held(
    conn: sqlite3.Connection,
    delivery_id: str,
    device_id: str,
    claim_id: str,
    now: datetime,
    sets: str,
    params: tuple[Any, ...],
) -> sqlite3.Row:
    """Apply `sets` to the delivery while `claim_id` is its live claim; else 404 (not this
    machine's) or 409 `not_claimed`. Runs inside the caller's transaction."""
    rows = conn.execute(
        f"UPDATE deliveries SET {sets} WHERE id = ? AND target_device_id = ?"
        " AND status = 'claimed' AND claim_id = ? AND claimed_at > ?" + _RETURNING,
        (*params, delivery_id, device_id, claim_id, to_iso(now - CLAIM_TTL)),
    ).fetchall()
    if rows:
        return rows[0]
    status = _status_of(conn, delivery_id, device_id)
    if status is None:
        raise not_found()
    raise ApiError(409, "not_claimed", "This machine does not hold a live claim on this delivery.",
                   status=status)


def renew(
    conn: sqlite3.Connection,
    delivery_id: str,
    device_id: str,
    claim_id: str,
    bytes_done: int,
    now: datetime,
) -> None:
    """Progress: the claim lasts another `CLAIM_TTL` from `now`."""
    with db.tx(conn):
        _update_held(conn, delivery_id, device_id, claim_id, now,
                     "claimed_at = ?, progress_bytes = ?", (to_iso(now), bytes_done))


def complete(
    conn: sqlite3.Connection,
    events: EventLog,
    delivery_id: str,
    device_id: str,
    claim_id: str,
    result: dict[str, Any] | None,
    now: datetime,
) -> dict[str, Any]:
    """The agent placed the item (`result` as C1, checked by the caller; None for a notice).
    It is stored as UTF-8 JSON (`results.stored_result`); a result holding a string that is not
    valid Unicode raises `UnicodeEncodeError` before anything is written."""
    at = to_iso(now)
    stored = None if result is None else stored_result(result)[0]
    with events.tx():
        row = _update_held(
            conn, delivery_id, device_id, claim_id, now,
            "status = 'delivered', result = ?, updated_at = ?, finished_at = ?",
            (stored, at, at),
        )
        size = conn.execute(
            "SELECT total_bytes FROM items WHERE id = ?", (row["item_id"],)
        ).fetchone()
        _append(events, row, "delivered", "agent", bytes=size[0] if size is not None else 0)
    log.info("delivery delivered: id=%s device=%s", delivery_id, device_id)
    return delivery_json(conn, delivery_id)


def fail(
    conn: sqlite3.Connection,
    events: EventLog,
    delivery_id: str,
    device_id: str,
    claim_id: str,
    code: str,
    message: str,
    now: datetime,
) -> dict[str, Any]:
    """The agent could not place the item; `code` and `message` say why (shown to the owner)."""
    at = to_iso(now)
    with events.tx():
        row = _update_held(
            conn, delivery_id, device_id, claim_id, now,
            "status = 'failed', error_code = ?, error_message = ?, updated_at = ?,"
            " finished_at = ?",
            (code, message, at, at),
        )
        _append(events, row, "failed", "agent")
    log.info("delivery failed: id=%s device=%s", delivery_id, device_id)
    return delivery_json(conn, delivery_id)


def cancel(
    conn: sqlite3.Connection, events: EventLog, delivery_id: str, now: datetime, *,
    actor: str | None,
) -> dict[str, Any]:
    """The owner stops an open delivery (`pending` or `claimed`); else 409 `not_cancellable`.
    An agent holding the claim gets `not_claimed` when it reports back."""
    at = to_iso(now)
    with events.tx():
        status = None
        rows = conn.execute(
            "UPDATE deliveries SET status = 'cancelled', error_code = 'cancelled',"
            " error_message = 'The delivery was cancelled.', updated_at = ?, finished_at = ?"
            " WHERE id = ? AND status IN ('pending', 'claimed')" + _RETURNING,
            (at, at, delivery_id),
        ).fetchall()
        if rows:
            _append(events, rows[0], "cancelled", actor)
        else:
            status = _status_of(conn, delivery_id, None)
    if not rows:
        if status is None:
            raise not_found()
        raise ApiError(409, "not_cancellable", "Only a delivery not yet finished can be cancelled.")
    log.info("delivery cancelled: id=%s", delivery_id)
    return delivery_json(conn, delivery_id)


def retry(
    conn: sqlite3.Connection, events: EventLog, delivery_id: str, now: datetime, *,
    actor: str | None,
) -> dict[str, Any]:
    """A `failed` delivery goes back to `pending` as its next attempt, its error cleared. Only
    while its item is live and its machine enrolled; else 409 `not_retryable`."""
    with events.tx():
        status = None
        rows = conn.execute(
            "UPDATE deliveries SET status = 'pending', attempt = attempt + 1, claim_id = NULL,"
            " claimed_at = NULL, progress_bytes = 0, result = NULL, error_code = NULL,"
            " error_message = NULL, finished_at = NULL, dismissed_at = NULL, updated_at = ?"
            " WHERE id = ? AND status = 'failed'"
            " AND EXISTS (SELECT 1 FROM items i WHERE i.id = deliveries.item_id"
            " AND i.deleted_at IS NULL)"
            " AND EXISTS (SELECT 1 FROM devices v WHERE v.id = deliveries.target_device_id"
            " AND v.revoked_at IS NULL)" + _RETURNING,
            (to_iso(now), delivery_id),
        ).fetchall()
        if rows:
            _append(events, rows[0], "pending", actor)
        else:
            status = _status_of(conn, delivery_id, None)
    if not rows:
        if status is None:
            raise not_found()
        raise ApiError(409, "not_retryable",
                       "Only a failed delivery of an item still in the feed, to a machine still"
                       " enrolled, can be retried.")
    log.info("delivery retried: id=%s", delivery_id)
    return delivery_json(conn, delivery_id)


def dismiss(conn: sqlite3.Connection, delivery_id: str, now: datetime) -> dict[str, Any]:
    """The owner has read a finished delivery's notice; repeating it changes nothing."""
    with db.tx(conn):
        status = _status_of(conn, delivery_id, None)
        if status is None:
            raise not_found()
        if status not in FINAL:
            raise ApiError(409, "not_final", "Only a finished delivery can be dismissed.")
        conn.execute(
            "UPDATE deliveries SET dismissed_at = ? WHERE id = ? AND dismissed_at IS NULL",
            (to_iso(now), delivery_id),
        )
    return delivery_json(conn, delivery_id)


def end_open_tx(
    conn: sqlite3.Connection,
    events: EventLog,
    *,
    item_ids: list[str] | None = None,
    target_id: str | None = None,
    requested_by: str | None = None,
    status: str,
    code: str,
    message: str,
    now: datetime,
    actor: str,
) -> int:
    """End the open (`pending`/`claimed`) deliveries of `item_ids`, to `target_id` and/or asked
    for by device `requested_by` (the filters given all apply) as `cancelled` or `expired`, with
    error `code` and `message`; returns how many."""
    if status not in ("cancelled", "expired"):
        raise ValueError(f"an open delivery ends cancelled or expired, not {status!r}")
    if item_ids is None and target_id is None and requested_by is None:
        raise ValueError("end_open_tx needs item_ids, target_id or requested_by")
    at = to_iso(now)
    sql = (
        "UPDATE deliveries SET status = ?, error_code = ?, error_message = ?, updated_at = ?,"
        " finished_at = ? WHERE status IN ('pending', 'claimed')"
    )
    params: list[Any] = [status, code, message, at, at]
    if target_id is not None:
        sql += " AND target_device_id = ?"
        params.append(target_id)
    if requested_by is not None:
        sql += " AND requested_by_device_id = ?"
        params.append(requested_by)
    batches: list[list[str] | None] = [None] if item_ids is None else [
        item_ids[i : i + _BATCH] for i in range(0, len(item_ids), _BATCH)]
    ended = 0
    for batch in batches:
        batch_sql, batch_params = sql, list(params)
        if batch is not None:
            batch_sql += f" AND item_id IN ({','.join('?' * len(batch))})"
            batch_params += batch
        rows = conn.execute(batch_sql + _RETURNING, batch_params).fetchall()
        for row in rows:
            _append(events, row, status, actor)
        ended += len(rows)
    if ended:
        log.info("open deliveries ended: status=%s count=%d", status, ended)
    return ended
