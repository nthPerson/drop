"""Device registration for browsers and phones: `/api/v1/devices`."""

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends

from drop.common.ids import is_id, new_id
from drop.common.timeutil import now_utc, to_iso
from drop.server import db
from drop.server.access import require_owner
from drop.server.errors import ApiError, not_found

# Included into app_web's `api` router; carries `require_owner` itself so it is never open.
router = APIRouter(dependencies=[Depends(require_owner)])

Conn = Annotated[sqlite3.Connection, Depends(db.get_conn)]
JsonObject = Annotated[dict[str, Any], Body()]

_KINDS = frozenset({"browser", "phone"})
_MAX_NAME = 64
_MAX_PLATFORM = 64


def _name(value: Any) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if not 1 <= len(name) <= _MAX_NAME:
        raise ApiError(422, "bad_name", f"A device name has 1 to {_MAX_NAME} characters.")
    return name


def _name_taken() -> ApiError:
    return ApiError(409, "name_taken", "Another device already has this name.")


@router.post("/devices", status_code=201)
def create_device(body: JsonObject, conn: Conn) -> dict[str, str]:
    name = _name(body.get("name"))
    kind = body.get("kind")
    # isinstance first: a JSON list or object is unhashable and would raise in the set lookup.
    if not isinstance(kind, str) or kind not in _KINDS:
        raise ApiError(422, "bad_kind", "A device kind is 'browser' or 'phone'.")
    platform = body.get("platform", "")
    if not isinstance(platform, str) or len(platform) > _MAX_PLATFORM:
        raise ApiError(422, "bad_platform", f"A platform has at most {_MAX_PLATFORM} characters.")
    device_id = new_id()
    try:
        with db.tx(conn):
            conn.execute(
                "INSERT INTO devices (id, name, kind, platform, created_at) VALUES (?, ?, ?, ?, ?)",
                (device_id, name, kind, platform.strip(), to_iso(now_utc())),
            )
    except sqlite3.IntegrityError:
        raise _name_taken() from None
    return {"id": device_id, "name": name, "kind": kind}


def list_all(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every live device, browsers, phones and machines alike, oldest first."""
    rows = conn.execute(
        "SELECT id, name, kind, platform, created_at, last_seen_at FROM devices "
        "WHERE revoked_at IS NULL ORDER BY id"
    ).fetchall()
    return [dict(r) for r in rows]


@router.get("/devices")
def list_devices(conn: Conn) -> dict[str, list[dict[str, Any]]]:
    return {"devices": list_all(conn)}


@router.patch("/devices/{device_id}")
def rename_device(device_id: str, body: JsonObject, conn: Conn) -> dict[str, str]:
    if not is_id(device_id):
        raise not_found()
    name = _name(body.get("name"))
    try:
        with db.tx(conn):
            # fetchall, not fetchone: an unfinished RETURNING statement would block the COMMIT.
            rows = conn.execute(
                "UPDATE devices SET name = ? WHERE id = ? AND revoked_at IS NULL "
                "RETURNING id, name, kind",
                (name, device_id),
            ).fetchall()
    except sqlite3.IntegrityError:
        raise _name_taken() from None
    if not rows:
        raise not_found()
    return dict(rows[0])
