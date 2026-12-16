"""Devices: registering browsers and phones, the device list with machines' presence, and
removing a machine, phone or browser (`/api/v1/devices`)."""

import json
import logging
import sqlite3
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request, Response

from drop.common.ids import is_id, new_id
from drop.common.timeutil import now_utc, to_iso
from drop.server import db, deliveries, push
from drop.server.access import Identity, require_owner
from drop.server.connector import CONNECTOR_NAME
from drop.server.errors import ApiError, not_found
from drop.server.events import EventLog
from drop.server.presence import Presence
from drop.server.shortcut import SHORTCUT_NAME

log = logging.getLogger(__name__)

# Included into app_web's `api` router; carries `require_owner` itself so it is never open.
router = APIRouter(dependencies=[Depends(require_owner)])

Conn = Annotated[sqlite3.Connection, Depends(db.get_conn)]
JsonObject = Annotated[dict[str, Any], Body()]

_KINDS = frozenset({"browser", "phone"})
_REMOVABLE = frozenset({"machine", "browser", "phone"})
_NOT_REMOVABLE = {
    "connector": "The Claude connector is turned off in Settings, not removed.",
    "shortcut": "The iPhone Shortcut is turned off in Settings, not removed.",
}
MAX_NAME = 64
_MAX_PLATFORM = 64


def _name(value: Any) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if not 1 <= len(name) <= MAX_NAME:
        raise ApiError(422, "bad_name", f"A device name has 1 to {MAX_NAME} characters.")
    return name


def _refuse_reserved(name: str) -> None:
    """The connector's and the Shortcut's names belong to them alone, whatever the case.
    Checked before any write, so a refusal appends nothing."""
    if name.casefold() == CONNECTOR_NAME.casefold():
        raise ApiError(409, "name_reserved", "This name is reserved for the Claude connector.")
    if name.casefold() == SHORTCUT_NAME.casefold():
        raise ApiError(409, "name_reserved", "This name is reserved for the iPhone Shortcut.")


def _name_taken() -> ApiError:
    return ApiError(409, "name_taken", "Another device already has this name.")


def _free_name_tx(conn: sqlite3.Connection, name: str) -> None:
    """A removed browser or phone frees its name: when a live browser or phone takes it, the
    removed row that holds it (ignoring case) takes a suffix, as migration 0004 renames: " (" ||
    its id's last 4 characters || ")", or the whole id when that is taken too. Until then its
    items keep the sender's name unchanged. A removed machine keeps its name, since enrolling
    again revives it by that name. No row is deleted; ids and receipts stay."""
    row = conn.execute(
        "SELECT id, name FROM devices WHERE name = ? COLLATE NOCASE"
        " AND revoked_at IS NOT NULL AND kind IN ('browser', 'phone')", (name,)
    ).fetchone()
    if row is None:
        return
    for candidate in (f"{row['name']} ({row['id'][-4:]})", f"{row['name']} ({row['id']})"):
        taken = conn.execute(
            "SELECT 1 FROM devices WHERE name = ? COLLATE NOCASE", (candidate,)
        ).fetchone()
        if taken is None:
            conn.execute("UPDATE devices SET name = ? WHERE id = ?", (candidate, row["id"]))
            log.info("removed device's name freed: id=%s", row["id"])
            return


def _events(request: Request, conn: sqlite3.Connection) -> EventLog:
    return EventLog(conn, request.app.state.broker)


@router.post("/devices", status_code=201)
def create_device(body: JsonObject, request: Request, conn: Conn) -> dict[str, str]:
    name = _name(body.get("name"))
    _refuse_reserved(name)
    kind = body.get("kind")
    # isinstance first: a JSON list or object is unhashable and would raise in the set lookup.
    if not isinstance(kind, str) or kind not in _KINDS:
        raise ApiError(422, "bad_kind", "A device kind is 'browser' or 'phone'.")
    platform = body.get("platform", "")
    if not isinstance(platform, str) or len(platform) > _MAX_PLATFORM:
        raise ApiError(422, "bad_platform", f"A platform has at most {_MAX_PLATFORM} characters.")
    device_id = new_id()
    events = _events(request, conn)
    try:
        with events.tx():
            _free_name_tx(conn, name)
            conn.execute(
                "INSERT INTO devices (id, name, kind, platform, created_at) VALUES (?, ?, ?, ?, ?)",
                (device_id, name, kind, platform.strip(), to_iso(now_utc())),
            )
            # Other tabs' device lists follow at once (Settings, "This browser is on").
            events.append("device.updated", device_id=device_id, actor=device_id)
    except sqlite3.IntegrityError:  # the name, ignoring case, is another device's
        raise _name_taken() from None
    return {"id": device_id, "name": name, "kind": kind}


# `notifies` (M5): the agent shows its own notifications; null from an agent that never says.
_AGENT_KEYS = ("version", "platform", "runs_as", "home", "roots", "notifies")


def _json_or(raw: str | None, default: Any) -> Any:
    try:
        return json.loads(raw) if raw is not None else default
    except ValueError:
        return default


def _device_json(row: sqlite3.Row, presence: Presence) -> dict[str, Any]:
    out = _device_fields(row, presence)
    if "push" in row.keys():  # noqa: SIM118 -- `in` on a Row looks at values, not names
        # Notifications can reach it: it has at least one push subscription.
        out["push"] = bool(row["push"])
    return out


def _device_fields(row: sqlite3.Row, presence: Presence) -> dict[str, Any]:
    aliases = _json_or(row["aliases"], [])
    state = _json_or(row["agent_state"], None)
    machine = row["kind"] == "machine"
    return {
        "id": row["id"],
        "name": row["name"],
        "kind": row["kind"],
        "platform": row["platform"],
        "created_at": row["created_at"],
        "last_seen_at": row["last_seen_at"],
        "aliases": aliases if isinstance(aliases, list) else [],
        "online": presence.online(row["id"]) if machine else None,
        "agent": ({k: state.get(k) for k in _AGENT_KEYS}
                  if machine and isinstance(state, dict) else None),
    }


def list_all(conn: sqlite3.Connection, presence: Presence, *,
             push: bool = False) -> list[dict[str, Any]]:
    """Every live device, browsers, phones and machines alike, oldest first (C7). With `push`
    (the web app's list only), each says whether it has a push subscription: a machine's token
    on T, and the connector, have no business knowing which devices have notifications on."""
    extra = (", EXISTS (SELECT 1 FROM push_subscriptions p WHERE p.device_id = devices.id)"
             " AS push" if push else "")
    rows = conn.execute(
        "SELECT id, name, kind, platform, created_at, last_seen_at, aliases, agent_state"
        f"{extra} FROM devices WHERE revoked_at IS NULL ORDER BY id"
    ).fetchall()
    return [_device_json(r, presence) for r in rows]


@router.get("/devices")
def list_devices(request: Request, conn: Conn) -> dict[str, list[dict[str, Any]]]:
    return {"devices": list_all(conn, request.app.state.presence, push=True)}


def revoke(
    conn: sqlite3.Connection,
    events: EventLog,
    presence: Presence,
    device_id: str,
    now: datetime,
    *,
    actor: str | None,
) -> None:
    """Remove a machine, a phone or a browser: a machine's token stops working, its open
    deliveries are cancelled (`revoked`), its push subscriptions are deleted, `device.updated`
    is appended and every stream opened for it is closed. Its row stays, so its items keep
    their sender; a browser or phone that names it in `X-Drop-Device` counts as naming no device
    and registers again, under the same name if it likes (`_free_name_tx`). 404 for no live device; 409 `not_removable` for the Claude
    connector and the iPhone Shortcut, which are turned off through their own routes."""
    with events.tx():
        row = None
        if is_id(device_id):
            row = conn.execute(
                "SELECT kind FROM devices WHERE id = ? AND revoked_at IS NULL", (device_id,)
            ).fetchone()
        if row is None:
            raise not_found()
        kind = row["kind"]
        if kind not in _REMOVABLE:
            raise ApiError(409, "not_removable", _NOT_REMOVABLE.get(
                kind, "This device cannot be removed this way."))
        deliveries.end_open_tx(
            conn, events, target_id=device_id, status="cancelled", code="revoked",
            message="The machine was removed." if kind == "machine" else
            "The device was removed.", now=now, actor=actor or "",
        )
        # Notified no more, and the list says so (also a browser that adopted a machine).
        push.delete_for_device_tx(conn, device_id)
        conn.execute(
            "UPDATE devices SET revoked_at = ?, token_hash = NULL WHERE id = ?",
            (to_iso(now), device_id),
        )
        # so every open tab refetches the device list, open deliveries or not
        events.append("device.updated", device_id=device_id, actor=actor or "")
    presence.kick(device_id)
    log.info("device revoked: id=%s kind=%s", device_id, kind)


@router.delete("/devices/{device_id}", status_code=204)
def revoke_device(
    device_id: str,
    request: Request,
    identity: Annotated[Identity, Depends(require_owner)],
    conn: Conn,
) -> Response:
    state = request.app.state
    revoke(conn, EventLog(conn, state.broker), state.presence, device_id, now_utc(),
           actor=identity.device_id)
    return Response(status_code=204)


@router.patch("/devices/{device_id}")
def rename_device(
    device_id: str,
    body: JsonObject,
    request: Request,
    identity: Annotated[Identity, Depends(require_owner)],
    conn: Conn,
) -> dict[str, str]:
    if not is_id(device_id):
        raise not_found()
    name = _name(body.get("name"))
    _refuse_reserved(name)
    events = _events(request, conn)
    try:
        with events.tx():
            row = conn.execute(
                "SELECT kind FROM devices WHERE id = ? AND revoked_at IS NULL", (device_id,)
            ).fetchone()
            if row is None:
                raise not_found()
            # A machine's name is its address everywhere (--to NAME:ROOT, aliases, receipts,
            # the name its own drop and agent report): it changes only by enrolling again.
            if row["kind"] == "machine":
                raise ApiError(409, "machine_name_fixed",
                               "A machine keeps the name it was enrolled with.")
            if row["kind"] == "connector":
                raise ApiError(409, "connector_name_fixed",
                               "The Claude connector keeps its name.")
            if row["kind"] == "shortcut":
                raise ApiError(409, "shortcut_name_fixed", "The iPhone Shortcut keeps its name.")
            _free_name_tx(conn, name)
            # fetchall, not fetchone: an unfinished RETURNING statement would block the COMMIT.
            rows = conn.execute(
                "UPDATE devices SET name = ? WHERE id = ? RETURNING id, name, kind",
                (name, device_id),
            ).fetchall()
            events.append("device.updated", device_id=device_id, actor=identity.device_id or "")
    except sqlite3.IntegrityError:  # the name, ignoring case, is another device's
        raise _name_taken() from None
    return dict(rows[0])
