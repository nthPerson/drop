"""Enrolment: one-time codes minted on W, redeemed on T for a machine's device token.

Codes and tokens are secrets: only their SHA-256 hex is stored, lookups are by hash, and log
lines name ids only, never a code, a token or a device name.
"""

import hashlib
import logging
import re
import secrets
import sqlite3
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from drop.common.destinations import MACHINE_NAME
from drop.common.ids import new_id
from drop.common.timeutil import now_utc, to_iso
from drop.server import db, push
from drop.server.access import require_owner
from drop.server.client_dist import find_wheel
from drop.server.device_names import alias_holder, taken_by_another
from drop.server.errors import ApiError
from drop.server.events import EventLog

log = logging.getLogger(__name__)

CODE_TTL = timedelta(minutes=10)
CODE_PURGE_AFTER = timedelta(days=1)  # past its expiry
TOKEN_SHAPE = re.compile(r"drop_[A-Za-z0-9_-]{43}")

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # base32 without I, L, O and U
_CODE_LEN = 10
_LOOKALIKES = str.maketrans({"I": "1", "L": "1", "O": "0"})
_MAX_PLATFORM = 64


@dataclass(frozen=True)
class MintedCode:
    id: str
    code: str  # shown once, as XXXXX-XXXXX
    expires_at: str


@dataclass(frozen=True)
class Enrolled:
    device: dict[str, str]  # id, name, kind
    token: str  # shown once
    replaced: bool  # a machine of that name, live or revoked, was given this new token


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def normalize_code(raw: str) -> str | None:
    """The code's 10 Crockford characters as stored (hashed), or None if `raw` is not a code.
    Spaces and hyphens are ignored, case too, and I, L and O read as 1, 1 and 0."""
    if not isinstance(raw, str):
        return None
    code = raw.replace(" ", "").replace("-", "").upper().translate(_LOOKALIKES)
    if len(code) != _CODE_LEN or any(c not in _CROCKFORD for c in code):
        return None
    return code


def mint_code(conn: sqlite3.Connection, now: datetime) -> MintedCode:
    """A new single-use code that lasts `CODE_TTL`: 50 random bits."""
    code = "".join(secrets.choice(_CROCKFORD) for _ in range(_CODE_LEN))
    code_id = new_id()
    expires_at = to_iso(now + CODE_TTL)
    with db.tx(conn):
        conn.execute(
            "INSERT INTO enroll_codes (id, code_hash, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (code_id, _sha256(code), to_iso(now), expires_at),
        )
    log.info("enroll code minted: id=%s", code_id)
    return MintedCode(id=code_id, code=f"{code[:5]}-{code[5:]}", expires_at=expires_at)


def new_token() -> str:
    return "drop_" + secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return _sha256(token)


def _bad_code() -> ApiError:
    return ApiError(403, "bad_code", "This code is wrong, used or expired.")


# A 409 `name_taken` carries `holder` (`machine`, `browser`, `phone` or `alias`; for `alias`
# also `machine`, the machine whose alias it is), so a client can word the way out: only a live
# machine's name can be taken over with `replace`.
def _machine_name_taken(name: str) -> ApiError:
    return ApiError(
        409, "name_taken",
        f"A machine called {name} is already enrolled. Pick another name with --name, or add "
        "--replace if this machine takes its place.",
        holder="machine",
    )


def _other_name_taken(kind: str) -> ApiError:
    return ApiError(409, "name_taken",
                    "A browser or phone already has this name. Pick another with --name.",
                    holder=kind)


def _alias_taken(name: str, machine: str | None) -> ApiError:
    return ApiError(409, "name_taken",
                    f"{name} is another machine's alias. Pick another name with --name.",
                    holder="alias", **({"machine": machine} if machine is not None else {}))


def redeem_code(
    conn: sqlite3.Connection,
    raw_code: str,
    name: str,
    platform: str,
    now: datetime,
    *,
    replace: bool = False,
    events: EventLog | None = None,
) -> Enrolled:
    """Exchange a code for a device token. The name's holder, found ignoring case among every
    device, revoked ones included, decides what happens: nobody, a new `machine`; a live
    machine, a new token for it only when `replace` is true (409 `name_taken` otherwise); a
    revoked machine, the same row brought back with a new token, since revoking freed its name;
    anything else, 409 `name_taken`. A name that is another live device's alias is refused too
    (409 `name_taken`). Everything happens in one transaction, so a refusal leaves the code
    unused.

    A replaced or revived machine takes the enrolled (lower-case) name and forgets its old
    agent's report and aliases (its new agent reports its own). Every enrolment appends one
    `device.updated` for the machine, which `events` announces after the commit. The caller ends
    the streams of the old token."""
    events = EventLog(conn) if events is None else events
    machine_name = name.strip().lower() if isinstance(name, str) else ""
    if not MACHINE_NAME.fullmatch(machine_name):
        raise ApiError(
            422, "bad_name",
            "A machine name has 1 to 63 letters, digits and hyphens, and does not start or end "
            "with a hyphen.",
        )
    code = normalize_code(raw_code)
    if code is None:
        raise _bad_code()
    token = new_token()
    platform = platform.strip()[:_MAX_PLATFORM]
    with events.tx():
        # fetchall, not fetchone: an unfinished RETURNING statement would block the COMMIT.
        claimed = conn.execute(
            "UPDATE enroll_codes SET used_at = ? "
            "WHERE code_hash = ? AND used_at IS NULL AND expires_at > ? RETURNING id",
            (to_iso(now), _sha256(code), to_iso(now)),
        ).fetchall()
        if not claimed:
            raise _bad_code()
        # Names are unique ignoring ASCII case across all devices, revoked ones included (the
        # index devices_name_nocase), so there is at most one holder.
        holder = conn.execute(
            "SELECT id, kind, revoked_at FROM devices WHERE name = ? COLLATE NOCASE",
            (machine_name,),
        ).fetchone()
        if holder is not None and holder["kind"] != "machine":
            raise _other_name_taken(holder["kind"])
        if holder is not None and holder["revoked_at"] is None and not replace:
            raise _machine_name_taken(machine_name)
        if taken_by_another(conn, machine_name,
                            except_id=None if holder is None else holder["id"]):
            # The name itself is the holder's alone, so another device has it as an alias.
            raise _alias_taken(machine_name, alias_holder(
                conn, machine_name, except_id=None if holder is None else holder["id"]))
        if holder is None:
            device_id, replaced = new_id(), False
            conn.execute(
                "INSERT INTO devices (id, name, kind, platform, token_hash, created_at) "
                "VALUES (?, ?, 'machine', ?, ?, ?)",
                (device_id, machine_name, platform, token_hash(token), to_iso(now)),
            )
        else:  # a live machine taken over on purpose, or a revoked one revived
            device_id, replaced = holder["id"], True
            conn.execute(
                "UPDATE devices SET name = ?, token_hash = ?, platform = ?, revoked_at = NULL,"
                " aliases = '[]', agent_state = NULL WHERE id = ?",
                (machine_name, token_hash(token), platform, device_id),
            )
            # Whatever browser adopted the old machine is not this one's: no notices for it.
            push.delete_for_device_tx(conn, device_id)
        # A new row too: other tabs' device lists and the "To:" picker show the machine at once.
        events.append("device.updated", device_id=device_id, actor=device_id)
        conn.execute(
            "UPDATE enroll_codes SET device_id = ? WHERE id = ?", (device_id, claimed[0]["id"])
        )
    log.info("device enrolled: device=%s replaced=%s", device_id, replaced)
    return Enrolled(
        device={"id": device_id, "name": machine_name, "kind": "machine"},
        token=token,
        replaced=replaced,
    )


def device_for_token(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    """The live machine holding `token` (`id, name, kind, last_seen_at`), or None."""
    if not isinstance(token, str) or not TOKEN_SHAPE.fullmatch(token):
        return None
    return conn.execute(
        "SELECT id, name, kind, last_seen_at FROM devices "
        "WHERE token_hash = ? AND kind = 'machine' AND revoked_at IS NULL",
        (token_hash(token),),
    ).fetchone()


def purge_codes(conn: sqlite3.Connection, now: datetime) -> int:
    """Deletes codes, used or not, whose expiry is more than a day past."""
    with db.tx(conn):
        return conn.execute(
            "DELETE FROM enroll_codes WHERE expires_at < ?", (to_iso(now - CODE_PURGE_AFTER),)
        ).rowcount


class FailureLimiter:
    """Blocked while `max_failures` failures fall within the last `window_s` seconds. Keeps only
    the newest `max_failures` failure times, so its memory is bounded whatever the traffic."""

    def __init__(
        self,
        max_failures: int = 10,
        window_s: float = 600,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._failures: deque[float] = deque(maxlen=max_failures)
        self._window_s = window_s
        self._clock = clock

    def blocked(self) -> bool:
        failures = self._failures
        return (
            len(failures) == failures.maxlen and self._clock() - failures[0] < self._window_s
        )

    def record_failure(self) -> None:
        self._failures.append(self._clock())


def enroll_command(code: str, tailnet_url: str | None) -> str:
    if tailnet_url is None:
        return f"drop enroll {code}"
    return f"drop enroll --server {tailnet_url} {code}"


# Included into app_web's `api` router; carries `require_owner` itself so it is never open.
web_router = APIRouter(dependencies=[Depends(require_owner)])

Conn = Annotated[sqlite3.Connection, Depends(db.get_conn)]


@web_router.post("/enroll-codes", status_code=201)
def create_enroll_code(request: Request, conn: Conn) -> dict[str, str | None]:
    settings = request.app.state.settings
    minted = mint_code(conn, now_utc())
    url = settings.tailnet_url
    wheel = find_wheel(settings.client_dir) if url else None
    return {
        "code": minted.code,
        "expires_at": minted.expires_at,
        "command": enroll_command(minted.code, url),
        "server_url": url,
        "install": f'uv tool install "nth-drop @ {url}/client/{wheel.name}"' if wheel else None,
    }
