"""The device check of listener T: the machine holding the bearer token a request presents.

FastAPI resolves `require_device` twice per request on T (the routers' own dependency and the
override of `require_owner`), so it may only do what is harmless twice: its once-a-minute
`last_seen_at` write is. Presence is joined by the agent's event stream, never here.
"""

import logging
import sqlite3
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, Request

from drop.common.timeutil import from_iso, now_utc, to_iso
from drop.server import db
from drop.server.access import Identity
from drop.server.enrollment import TOKEN_SHAPE, device_for_token, token_hash
from drop.server.errors import ApiError

log = logging.getLogger(__name__)

_LAST_SEEN_EVERY = timedelta(seconds=60)


def _bad_token() -> ApiError:
    return ApiError(401, "bad_token", "This machine's token is not valid. Enrol it again.")


def _bearer_token(request: Request) -> str:
    # No database access here: a request without a well-formed token never reaches SQLite.
    values = request.headers.getlist("authorization")
    scheme, _, token = values[0].partition(" ") if len(values) == 1 else ("", "", "")
    if scheme.lower() != "bearer" or not TOKEN_SHAPE.fullmatch(token):
        log.info("device token refused: malformed")
        raise _bad_token()
    return token


def require_device(
    request: Request,
    token: Annotated[str, Depends(_bearer_token)],
    conn: Annotated[sqlite3.Connection, Depends(db.get_conn)],
) -> Identity:
    """The machine holding the bearer token. FastAPI resolves `_bearer_token` before `get_conn`
    opens a connection (pinned by a test). Notes when the machine was last seen, at most once
    a minute, so each request does not write."""
    row = device_for_token(conn, token)
    if row is None:
        log.info("device token refused: unknown")
        raise _bad_token()
    now = now_utc()
    seen = row["last_seen_at"]
    if seen is None or now - from_iso(seen) > _LAST_SEEN_EVERY:
        with db.tx(conn):
            conn.execute(
                "UPDATE devices SET last_seen_at = ? WHERE id = ?", (to_iso(now), row["id"])
            )
    return Identity(email="", device_id=row["id"], token_hash=token_hash(token))
