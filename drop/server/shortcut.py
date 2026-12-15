"""The iPhone Shortcut (M4): its row and `drops_…` token, the owner's Cloudflare service-token
values, the owner-only routes on listener W (`/api/v1/shortcut…`), and `POST /api/v1/ingest`,
the one API route that does not take the owner's own sign-in.

There is one `devices` row of kind `shortcut`, created by the first token and kept for ever, as
the connector's is (connector.py): replacing the token or turning it off changes the row, so the
items it sent keep their sender. The token is shown once, stored only as its SHA-256 hash,
compared in constant time and never logged.

Ingest is let in by two checks, in this order, and reads no byte of the body before both pass:
1. the Cloudflare Access JWT, verified without touching the database. It must be a
   service-token JWT: one that carries `email` is a person's login, which another site could make
   the owner's browser send, and is refused;
2. in the database, its `common_name` against the saved Client ID, then the bearer token against
   the live row's hash, both in constant time.
It can then create one feed item, and nothing else: no delivery, no pin, no target, no reading.
"""

import hmac
import json
import logging
import mimetypes
import re
import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Annotated, Any
from urllib.parse import unquote_to_bytes

from fastapi import APIRouter, Body, Depends, Request
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from drop.common.ids import new_id
from drop.common.paths import PathError, validate_manifest
from drop.common.timeutil import from_iso, now_utc, to_iso
from drop.server import db, items, uploads
from drop.server.access import AuthError, Identity, SignedOut, require_owner
from drop.server.config import NON_PRODUCTION_ENVS
from drop.server.enrollment import token_hash
from drop.server.errors import ApiError
from drop.server.events import EventLog
from drop.server.guards import BODY_TOO_LARGE

log = logging.getLogger(__name__)

SHORTCUT_NAME = "iPhone Shortcut"
SHORTCUT_TOKEN = re.compile(r"drops_[A-Za-z0-9_-]{43}")
INGEST_MAX_BYTES = 99_000_000  # read at each request

CLIENT_ID = re.compile(r"[A-Za-z0-9]{8,64}\.access")
CLIENT_SECRET = re.compile(r"[\x21-\x7e]{16,128}")  # printable ASCII, no spaces
# A text body: the longest text item, each character JSON-escaped (at most 12 bytes), and room.
MAX_TEXT_BODY_BYTES = items.MAX_TEXT_CHARS * 12 + 65536
_LAST_SEEN_EVERY = timedelta(minutes=1)
_DIGITS = re.compile(r"[0-9]{1,20}")
# Python's own table only, never the system's (Windows' registry): one answer everywhere.
_TYPES = mimetypes.MimeTypes()

_BAD_TOKEN_MESSAGE = (
    "The Shortcut's Drop token is not valid. Create a new one in Drop's Settings.")
_TOO_LARGE_MESSAGE = (
    "This is over 99 MB, too large for the Shortcut. Send it from the Drop app.")

# Included into app_web's `api` router only (never listener T); carries `require_owner` itself
# so it is never open.
router = APIRouter(dependencies=[Depends(require_owner)])
# The one route outside `api`: included by `build_web_app`, guarded by `require_shortcut`.
ingest_router = APIRouter(prefix="/api/v1")

Conn = Annotated[sqlite3.Connection, Depends(db.get_conn)]
JsonObject = Annotated[dict[str, Any], Body()]


@dataclass(frozen=True)
class Minted:
    token: str = field(repr=False)
    shortcut: dict[str, Any]


def new_token() -> str:
    """A fresh Shortcut token: `drops_` and 256 random bits (49 characters)."""
    return "drops_" + secrets.token_urlsafe(32)


def shortcut_json(row: sqlite3.Row | None) -> dict[str, Any]:
    """The Shortcut as the web app sees it; never the token or its hash."""
    if row is None:
        return {"id": None, "name": SHORTCUT_NAME, "enabled": False,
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
        " FROM devices WHERE kind = 'shortcut'"
    ).fetchone()


def status(conn: sqlite3.Connection) -> dict[str, Any]:
    return shortcut_json(_row(conn))


def mint(conn: sqlite3.Connection, events: EventLog, now: datetime) -> Minted:
    """Create the Shortcut's row with a new token, revive a turned-off one (same id) or replace
    a live token, which stops working at once. The token is returned here and nowhere else."""
    token = new_token()
    at = to_iso(now)
    with events.tx():
        row = _row(conn)
        if row is None:
            shortcut_id = new_id()
            conn.execute(
                "INSERT INTO devices (id, name, kind, platform, token_hash, token_created_at,"
                " created_at) VALUES (?, ?, 'shortcut', '', ?, ?, ?)",
                (shortcut_id, SHORTCUT_NAME, token_hash(token), at, at),
            )
        else:
            shortcut_id = row["id"]
            # A new token has not been used yet: "last used" describes the current token.
            conn.execute(
                "UPDATE devices SET token_hash = ?, token_created_at = ?, revoked_at = NULL,"
                " last_seen_at = NULL WHERE id = ?",
                (token_hash(token), at, shortcut_id),
            )
        events.append("device.updated", device_id=shortcut_id)
        shortcut = shortcut_json(_row(conn))
    log.info("shortcut minted id=%s", shortcut_id)
    return Minted(token=token, shortcut=shortcut)


def revoke(conn: sqlite3.Connection, events: EventLog, now: datetime) -> dict[str, Any]:
    """Turn the Shortcut off: its token stops working at once. The row stays. Turning off what is
    already off, or was never set up, changes nothing."""
    with events.tx():
        row = _row(conn)
        if row is None or row["revoked_at"] is not None:
            return shortcut_json(row)
        shortcut_id = row["id"]
        conn.execute("UPDATE devices SET revoked_at = ?, token_hash = NULL WHERE id = ?",
                     (to_iso(now), shortcut_id))
        events.append("device.updated", device_id=shortcut_id)
        shortcut = shortcut_json(_row(conn))
    log.info("shortcut revoked id=%s", shortcut_id)
    return shortcut


def shortcut_for_token(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    """The live Shortcut row if `token` is its token, else None. A token of the wrong shape never
    reaches the database; the hashes are compared in constant time."""
    if not isinstance(token, str) or not SHORTCUT_TOKEN.fullmatch(token):
        return None
    presented = token_hash(token)
    row = conn.execute(
        "SELECT id, name, kind, token_hash, last_seen_at FROM devices"
        " WHERE kind = 'shortcut' AND revoked_at IS NULL AND token_hash IS NOT NULL"
    ).fetchone()
    if row is None or not hmac.compare_digest(row["token_hash"], presented):
        return None
    return row


def check_live_tx(conn: sqlite3.Connection, shortcut_id: str, token_hash: str | None) -> None:
    """Inside a write transaction: raise 401 `bad_token` unless `shortcut_id` is the live
    Shortcut and `token_hash` is still its token's hash (not replaced or turned off since the
    request was let in)."""
    row = conn.execute(
        "SELECT token_hash FROM devices"
        " WHERE id = ? AND kind = 'shortcut' AND revoked_at IS NULL AND token_hash IS NOT NULL",
        (shortcut_id,),
    ).fetchone()
    if (row is None or not isinstance(token_hash, str)
            or not hmac.compare_digest(row["token_hash"], token_hash)):
        raise _bad_token()


def _bad_token() -> ApiError:
    return ApiError(401, "bad_token", _BAD_TOKEN_MESSAGE)


# --- The owner's Cloudflare service-token values ---------------------------------------------


def cloudflare_status(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute("SELECT updated_at FROM shortcut_cloudflare WHERE id = 1").fetchone()
    return {"client_id_set": row is not None, "updated_at": row["updated_at"] if row else None}


def cloudflare_values(conn: sqlite3.Connection) -> dict[str, str | None]:
    row = conn.execute(
        "SELECT client_id, client_secret FROM shortcut_cloudflare WHERE id = 1").fetchone()
    return {"client_id": row["client_id"] if row else None,
            "client_secret": row["client_secret"] if row else None}


def save_cloudflare(conn: sqlite3.Connection, client_id: Any, client_secret: Any,
                    now: datetime) -> dict[str, Any]:
    """Store the Client ID and Secret, replacing any saved: 422 `bad_client_id` or
    `bad_client_secret` for values of the wrong shape (checked before any write)."""
    if not isinstance(client_id, str) or not CLIENT_ID.fullmatch(client_id):
        raise ApiError(422, "bad_client_id",
                       "A Client ID is 8 to 64 letters and digits followed by .access.")
    if not isinstance(client_secret, str) or not CLIENT_SECRET.fullmatch(client_secret):
        raise ApiError(422, "bad_client_secret",
                       "A Client Secret is 16 to 128 printable characters without spaces.")
    with db.tx(conn):
        conn.execute(
            "INSERT INTO shortcut_cloudflare (id, client_id, client_secret, updated_at)"
            " VALUES (1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET client_id = excluded.client_id,"
            " client_secret = excluded.client_secret, updated_at = excluded.updated_at",
            (client_id, client_secret, to_iso(now)),
        )
    log.info("shortcut cloudflare values saved")
    return cloudflare_status(conn)


def forget_cloudflare(conn: sqlite3.Connection) -> dict[str, Any]:
    with db.tx(conn):
        conn.execute("DELETE FROM shortcut_cloudflare")
    log.info("shortcut cloudflare values forgotten")
    return cloudflare_status(conn)


# --- Owner routes ----------------------------------------------------------------------------


def _events(request: Request, conn: sqlite3.Connection) -> EventLog:
    return EventLog(conn, request.app.state.broker)


@router.get("/shortcut")
def get_shortcut(conn: Conn) -> dict[str, Any]:
    return {"shortcut": status(conn), "cloudflare": cloudflare_status(conn)}


@router.post("/shortcut/token", status_code=201)
def mint_token(request: Request, conn: Conn) -> dict[str, Any]:
    minted = mint(conn, _events(request, conn), now_utc())
    return {"token": minted.token, "shortcut": minted.shortcut}


@router.delete("/shortcut/token")
def revoke_token(request: Request, conn: Conn) -> dict[str, Any]:
    return {"shortcut": revoke(conn, _events(request, conn), now_utc())}


@router.get("/shortcut/cloudflare")
def get_cloudflare(conn: Conn) -> dict[str, str | None]:
    # Only the phone's Copy buttons read this; nothing else shows the secret.
    return cloudflare_values(conn)


@router.put("/shortcut/cloudflare")
def put_cloudflare(body: JsonObject, conn: Conn) -> dict[str, Any]:
    return save_cloudflare(conn, body.get("client_id"), body.get("client_secret"), now_utc())


@router.delete("/shortcut/cloudflare")
def delete_cloudflare(conn: Conn) -> dict[str, Any]:
    return forget_cloudflare(conn)


# --- Ingest ----------------------------------------------------------------------------------


def _service_name(request: Request) -> str:
    """Step 1: the service-token JWT's `common_name`. No database access: a request without a
    valid service-token JWT never reaches SQLite. Dev mode (refused in production) skips it."""
    settings = request.app.state.settings
    if settings.auth_mode == "dev":
        if settings.env in NON_PRODUCTION_ENVS:
            return ""
        log.warning("ingest denied: dev auth refused for env %r", settings.env)
        raise SignedOut
    if settings.auth_mode == "access":
        values = request.headers.getlist("cf-access-jwt-assertion")
        try:
            return request.app.state.access_verifier.verify_service(
                values[0] if len(values) == 1 else "")
        except AuthError as exc:
            log.info("ingest denied: %s", exc.code)
            raise SignedOut from None
    log.warning("ingest denied: auth_mode %r unusable", settings.auth_mode)
    raise SignedOut


def _bearer(request: Request) -> str:
    values = request.headers.getlist("authorization")
    scheme, _, value = values[0].strip().partition(" ") if len(values) == 1 else ("", "", "")
    return value.strip() if scheme.lower() == "bearer" else ""


def require_shortcut(
    request: Request,
    common_name: Annotated[str, Depends(_service_name)],
    conn: Annotated[sqlite3.Connection, Depends(db.get_conn)],
) -> Identity:
    """Step 2, once the JWT has passed (FastAPI resolves `_service_name` before `get_conn` opens
    a connection): the JWT's `common_name` must be the saved Client ID (401 `signed_out`), and
    the bearer token the live Shortcut's (401 `bad_token`). Notes when the token was last used,
    at most once a minute, and only while the presented token is still the live one."""
    if request.app.state.settings.auth_mode == "access":
        saved = cloudflare_values(conn)["client_id"]
        if saved is None:
            log.info("ingest denied: no_client_id")
            raise SignedOut
        if not hmac.compare_digest(saved.encode(), common_name.encode()):
            log.info("ingest denied: client_id_mismatch")
            raise SignedOut
    token = _bearer(request)
    row = shortcut_for_token(conn, token)
    if row is None:
        log.info("ingest denied: bad_token")
        raise _bad_token()
    presented = token_hash(token)
    now = now_utc()
    seen = row["last_seen_at"]
    if seen is None or now - from_iso(seen) > _LAST_SEEN_EVERY:
        with db.tx(conn):
            conn.execute(
                "UPDATE devices SET last_seen_at = ? WHERE id = ? AND kind = 'shortcut'"
                " AND revoked_at IS NULL AND token_hash = ?",
                (to_iso(now), row["id"], presented),
            )
    return Identity(email="", device_id=row["id"], token_hash=presented)


def _bad_body() -> ApiError:
    return ApiError(422, "bad_body", 'A text is sent as JSON {"text": "…"} and nothing else.')


def _bad_name() -> ApiError:
    return ApiError(422, "bad_name", "The name is not an acceptable file name.")


def _incomplete() -> ApiError:
    return ApiError(400, "incomplete", "Not all of the body arrived, so nothing was stored.")


def _declared_length(request: Request) -> int | None:
    values = request.headers.getlist("content-length")
    if not values:
        return None
    if len(values) != 1 or not _DIGITS.fullmatch(values[0].strip()):
        raise _incomplete()
    return int(values[0])


def _refuse_nan(_constant: str) -> Any:
    raise ValueError("not a number")


async def _text_payload(request: Request) -> dict[str, Any]:
    """`{"text": …}` and no other key, bounded as it is read (the route's own bound: no layer
    reads this body before `require_shortcut`)."""
    declared = _declared_length(request)
    if declared is not None and declared > MAX_TEXT_BODY_BYTES:
        raise ApiError(*BODY_TOO_LARGE)
    body = bytearray()
    try:
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_TEXT_BODY_BYTES:
                raise ApiError(*BODY_TOO_LARGE)
    except ClientDisconnect:
        raise _incomplete() from None
    try:
        data = json.loads(body, parse_constant=_refuse_nan)
    except (ValueError, RecursionError):
        raise _bad_body() from None
    if not isinstance(data, dict) or set(data) != {"text"}:
        raise _bad_body()
    return {"kind": "text", "text": data["text"]}


def _query_names(request: Request) -> list[str]:
    """Every `name=` in the raw query, percent-decoded only: `+` stays `+` (form decoding would
    make it a space), and bytes that are not UTF-8 are refused, never replaced."""
    names = []
    for pair in request.scope.get("query_string", b"").split(b"&"):
        key, _, value = pair.partition(b"=")
        if unquote_to_bytes(key) != b"name":
            continue
        try:
            names.append(unquote_to_bytes(value).decode("utf-8"))
        except UnicodeDecodeError:
            raise _bad_name() from None
    return names


def _file_name(request: Request, mime: str | None, now: datetime) -> str:
    """`?name=`, one path segment as an item path allows it, or `shared-<UTC time><ext>`."""
    names = _query_names(request)
    if len(names) > 1:
        raise _bad_name()
    if names and names[0]:
        try:
            [name] = validate_manifest([names[0]])
        except PathError:
            raise _bad_name() from None
        if "/" in name:
            raise _bad_name()
        return name
    extension = _TYPES.guess_extension(mime) if mime else None
    return f"shared-{now:%Y%m%d-%H%M%S}{extension or ''}"


async def _file_payload(request: Request, conn: sqlite3.Connection, identity: Identity,
                        media: str) -> dict[str, Any]:
    mime = media if media and media != "application/octet-stream" and items._MIME.fullmatch(
        media) else None
    name = _file_name(request, mime, now_utc())  # before any byte: a bad name stores nothing
    if mime is None:
        mime = _TYPES.guess_type(name)[0]
    cap = min(INGEST_MAX_BYTES, request.app.state.settings.max_item_bytes)
    state = request.app.state
    try:
        sha256, size = await uploads.store_body(
            conn, state.blobs, state.settings, identity.device_id, request.stream(),
            declared=_declared_length(request), cap=cap)
    except ApiError as exc:
        if exc.code == "too_large":
            raise ApiError(413, "too_large", _TOO_LARGE_MESSAGE) from None
        raise
    return {"kind": "file", "entries": [{"path": name, "sha256": sha256, "size": size,
                                         "mime": mime}]}


@ingest_router.post("/ingest", status_code=201)
async def ingest(
    request: Request,
    identity: Annotated[Identity, Depends(require_shortcut)],
    conn: Conn,
) -> dict[str, Any]:
    """One feed item from the iPhone's share sheet: JSON `{"text"}` makes a text or link item;
    any other body (any content type, or none) is one file, named by `?name=`. The answer is
    the new item's id, kind and time, and nothing else of the feed."""
    shortcut_id, presented = identity.device_id, identity.token_hash
    assert shortcut_id is not None
    values = request.headers.getlist("content-type")
    media = values[0].split(";", 1)[0].strip().lower() if values else ""
    if media == "application/json":
        payload = await _text_payload(request)
    else:
        payload = await _file_payload(request, conn, identity, media)
    state = request.app.state

    def create() -> dict[str, Any]:
        return items.create_item(
            conn, EventLog(conn, state.broker), state.blobs, state.settings, identity, payload,
            origin="shortcut", guard=lambda c: check_live_tx(c, shortcut_id, presented))

    item = await run_in_threadpool(create)
    log.info("ingest item=%s kind=%s bytes=%d", item["id"], item["kind"],
             sum(e["size"] for e in payload.get("entries", [])))
    return {"item": {"id": item["id"], "kind": item["kind"], "created_at": item["created_at"]}}
