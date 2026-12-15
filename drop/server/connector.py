"""The Claude connector's row and token (C3), and its owner-only routes on listener W
(`/api/v1/connector`).

There is one `devices` row of kind `connector`, created by the first token and kept for ever:
replacing the token or turning it off changes the row, so items the connector sent keep their
sender. The token is shown once, stored only as its SHA-256 hash, compared in constant time and
never logged. Replacing or turning it off cancels the connector's open deliveries.
"""

import hmac
import logging
import re
import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from drop.common.ids import new_id
from drop.common.timeutil import now_utc, to_iso
from drop.server import db, deliveries
from drop.server.access import require_owner
from drop.server.enrollment import token_hash
from drop.server.errors import ApiError
from drop.server.events import EventLog

log = logging.getLogger(__name__)

CONNECTOR_NAME = "Claude (claude.ai)"
CONNECTOR_TOKEN = re.compile(r"dropc_[A-Za-z0-9_-]{43}")

_REVOKED_MESSAGE = "The Claude connector's token was replaced or turned off."

# Included into app_web's `api` router only (never listener T); carries `require_owner` itself
# so it is never open.
router = APIRouter(dependencies=[Depends(require_owner)])

Conn = Annotated[sqlite3.Connection, Depends(db.get_conn)]


@dataclass(frozen=True)
class Minted:
    token: str = field(repr=False)
    connector: dict[str, Any]


def new_token() -> str:
    """A fresh connector token: `dropc_` and 256 random bits (49 characters)."""
    return "dropc_" + secrets.token_urlsafe(32)


def connector_json(row: sqlite3.Row | None) -> dict[str, Any]:
    """The connector as the web app sees it; never the token or its hash."""
    if row is None:
        return {"id": None, "name": CONNECTOR_NAME, "enabled": False,
                "token_created_at": None, "last_used_at": None}
    return {
        "id": row["id"],
        "name": row["name"],
        "enabled": row["revoked_at"] is None and row["token_hash"] is not None,
        "token_created_at": row["token_created_at"],
        "last_used_at": row["last_seen_at"],
    }


def _row(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, name, kind, token_hash, token_created_at, last_seen_at, revoked_at"
        " FROM devices WHERE kind = 'connector'"
    ).fetchone()


def status(conn: sqlite3.Connection) -> dict[str, Any]:
    return connector_json(_row(conn))


def _cancel_open_tx(conn: sqlite3.Connection, events: EventLog, connector_id: str,
                    now: datetime) -> int:
    return deliveries.end_open_tx(
        conn, events, requested_by=connector_id, status="cancelled", code="connector_revoked",
        message=_REVOKED_MESSAGE, now=now, actor="",
    )


def mint(conn: sqlite3.Connection, events: EventLog, now: datetime) -> Minted:
    """Create the connector with a new token, revive a turned-off one (same id) or replace a
    live token. The old token stops working at once and the connector's open deliveries are
    cancelled (`connector_revoked`). The token is returned here and nowhere else."""
    token = new_token()
    at = to_iso(now)
    with events.tx():
        row = _row(conn)
        if row is None:
            connector_id, cancelled = new_id(), 0
            conn.execute(
                "INSERT INTO devices (id, name, kind, platform, token_hash, token_created_at,"
                " created_at) VALUES (?, ?, 'connector', '', ?, ?, ?)",
                (connector_id, CONNECTOR_NAME, token_hash(token), at, at),
            )
        else:
            connector_id = row["id"]
            cancelled = _cancel_open_tx(conn, events, connector_id, now)
            # A new token has not been used yet: "last used" describes the current token.
            conn.execute(
                "UPDATE devices SET token_hash = ?, token_created_at = ?, revoked_at = NULL,"
                " last_seen_at = NULL WHERE id = ?",
                (token_hash(token), at, connector_id),
            )
        events.append("device.updated", device_id=connector_id)
        connector = connector_json(_row(conn))
    log.info("connector minted id=%s cancelled=%d", connector_id, cancelled)
    return Minted(token=token, connector=connector)


def revoke(conn: sqlite3.Connection, events: EventLog, now: datetime) -> dict[str, Any]:
    """Turn the connector off: its token stops working at once and its open deliveries are
    cancelled (`connector_revoked`). The row stays. Turning off what is already off, or was
    never set up, changes nothing."""
    with events.tx():
        row = _row(conn)
        if row is None or row["revoked_at"] is not None:
            return connector_json(row)
        connector_id = row["id"]
        cancelled = _cancel_open_tx(conn, events, connector_id, now)
        conn.execute(
            "UPDATE devices SET revoked_at = ?, token_hash = NULL WHERE id = ?",
            (to_iso(now), connector_id),
        )
        events.append("device.updated", device_id=connector_id)
        connector = connector_json(_row(conn))
    log.info("connector revoked id=%s cancelled=%d", connector_id, cancelled)
    return connector


def connector_for_token(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    """The live connector row if `token` is its token, else None. A token of the wrong shape
    never reaches the database; the hashes are compared in constant time."""
    if not isinstance(token, str) or not CONNECTOR_TOKEN.fullmatch(token):
        return None
    presented = token_hash(token)
    row = conn.execute(
        "SELECT id, name, kind, token_hash, last_seen_at FROM devices"
        " WHERE kind = 'connector' AND revoked_at IS NULL AND token_hash IS NOT NULL"
    ).fetchone()
    if row is None or not hmac.compare_digest(row["token_hash"], presented):
        return None
    return row


def check_live_tx(conn: sqlite3.Connection, connector_id: str, token_hash: str | None) -> None:
    """Inside a write transaction: raise 401 `bad_token` unless `connector_id` is the live
    connector and `token_hash` is still its token's hash (it was not replaced or turned off
    since the request was let in)."""
    row = conn.execute(
        "SELECT token_hash FROM devices"
        " WHERE id = ? AND kind = 'connector' AND revoked_at IS NULL AND token_hash IS NOT NULL",
        (connector_id,),
    ).fetchone()
    if (row is None or not isinstance(token_hash, str)
            or not hmac.compare_digest(row["token_hash"], token_hash)):
        raise ApiError(401, "bad_token", _REVOKED_MESSAGE)


def _events(request: Request, conn: sqlite3.Connection) -> EventLog:
    return EventLog(conn, request.app.state.broker)


@router.get("/connector")
def get_connector(conn: Conn) -> dict[str, Any]:
    return {"connector": status(conn)}


@router.post("/connector/token", status_code=201)
def mint_token(request: Request, conn: Conn) -> dict[str, Any]:
    minted = mint(conn, _events(request, conn), now_utc())
    return {"token": minted.token, "connector": minted.connector}


@router.delete("/connector/token")
def revoke_token(request: Request, conn: Conn) -> dict[str, Any]:
    return {"connector": revoke(conn, _events(request, conn), now_utc())}
