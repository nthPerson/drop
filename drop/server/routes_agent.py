"""The agent protocol (contract C5), on listener T only: what the background agent on each
machine uses to report its folders, take its deliveries and say how each one went, and the event
stream that keeps it informed (and, while open, marks the machine online).

Every route acts only for the machine whose token the request carries: another machine's
delivery is answered 404, as if it did not exist. The agent's input is checked here, before
anything is stored.
"""

import asyncio
import json
import logging
import re
import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from drop.common.destinations import MACHINE_NAME, is_root_alias
from drop.common.ids import is_id
from drop.common.paths import has_unsafe_chars
from drop.common.timeutil import now_utc
from drop.server import db, deliveries, items
from drop.server.access import Identity
from drop.server.device_auth import require_device
from drop.server.errors import ApiError, not_found
from drop.server.events import EventLog, sse_frames
from drop.server.presence import Presence, Ticket
from drop.server.routes_items import _open_log

log = logging.getLogger(__name__)

# Every route here needs a device token. Included only in `build_tailnet_app`.
router = APIRouter(prefix="/api/v1", dependencies=[Depends(require_device)])

Conn = Annotated[sqlite3.Connection, Depends(db.get_conn)]
Machine = Annotated[Identity, Depends(require_device)]
JsonObject = Annotated[dict[str, Any], Body()]

MAX_STATE_BYTES = 16 * 1024
MAX_ROOTS = 32
MAX_STATE_TEXT = 1024  # a path, the home folder
MAX_STATE_WORD = 64  # the version, the platform
RUNS_AS = frozenset({"systemd", "startup", "foreground"})
_STATE_KEYS = frozenset({"version", "platform", "runs_as", "home", "roots", "aliases"})
_ROOT_KEYS = frozenset({"alias", "path", "configured"})

MAX_RESULT_PATH = 4096
MAX_RESULT_ENTRIES = 10_000
_RESULT_KEYS = frozenset({"path", "placed", "renames"})
_RENAME_KEYS = frozenset({"from", "to"})

MAX_BYTES = 2**63 - 1  # what SQLite holds

FAIL_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")
MAX_FAIL_MESSAGE = 500


def _events(request: Request, conn: sqlite3.Connection) -> EventLog:
    return EventLog(conn, request.app.state.broker)


# --- the state report ------------------------------------------------------------------------


class _BadState(ValueError):
    pass


def _bad_state() -> ApiError:
    return ApiError(422, "bad_state",
                    "The agent's report is not valid: version, platform, runs_as, home, at most "
                    f"{MAX_ROOTS} roots and aliases, in at most {MAX_STATE_BYTES} bytes.")


def _is_clean_text(value: Any, limit: int) -> bool:
    """A string of at most `limit` characters without control or bidi characters, which
    SQLite can store (no lone surrogate)."""
    if not isinstance(value, str) or len(value) > limit or has_unsafe_chars(value):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _text(value: Any, limit: int) -> str:
    if not _is_clean_text(value, limit):
        raise _BadState
    return value


def _parse_state(raw: bytes) -> tuple[dict[str, Any], list[str]]:
    """The agent object to store (without aliases) and the aliases asked for, in order and
    without repeats; raises `_BadState`."""
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):  # not UTF-8, not JSON, or nested past the parser
        raise _BadState from None
    if not isinstance(body, dict) or set(body) != _STATE_KEYS:
        raise _BadState
    # isinstance first: a JSON list or object is unhashable and would raise in the set lookup.
    if not isinstance(body["runs_as"], str) or body["runs_as"] not in RUNS_AS:
        raise _BadState
    roots = body["roots"]
    if not isinstance(roots, list) or len(roots) > MAX_ROOTS:
        raise _BadState
    parsed_roots = []
    for root in roots:
        if not isinstance(root, dict) or set(root) != _ROOT_KEYS:
            raise _BadState
        if not is_root_alias(root["alias"]):
            raise _BadState
        parsed_roots.append({"alias": root["alias"], "path": _text(root["path"], MAX_STATE_TEXT),
                             "configured": _text(root["configured"], MAX_STATE_TEXT)})
    if len({r["alias"] for r in parsed_roots}) != len(parsed_roots):
        raise _BadState
    aliases = body["aliases"]
    if not isinstance(aliases, list) or not all(
        isinstance(a, str) and MACHINE_NAME.fullmatch(a) for a in aliases
    ):
        raise _BadState
    state = {
        "version": _text(body["version"], MAX_STATE_WORD),
        "platform": _text(body["platform"], MAX_STATE_WORD),
        "runs_as": body["runs_as"],
        "home": _text(body["home"], MAX_STATE_TEXT),
        "roots": parsed_roots,
    }
    return state, list(dict.fromkeys(aliases))


async def _state_body(request: Request) -> bytes:
    """The raw report, refused as soon as it passes `MAX_STATE_BYTES`."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_STATE_BYTES:
            raise _bad_state()
    return bytes(body)


def _alias_taken(conn: sqlite3.Connection, device_id: str, alias: str) -> bool:
    """Another live device has `alias` as its name or one of its aliases (ignoring case)."""
    return conn.execute(
        "SELECT 1 FROM devices d WHERE d.id != ? AND d.revoked_at IS NULL AND"
        " (d.name = ? COLLATE NOCASE OR EXISTS (SELECT 1 FROM json_each(d.aliases) j"
        " WHERE j.type = 'text' AND j.value = ? COLLATE NOCASE))",
        (device_id, alias, alias),
    ).fetchone() is not None


@router.put("/agent/state")
def put_state(
    request: Request,
    raw: Annotated[bytes, Depends(_state_body)],
    identity: Machine,
    conn: Conn,
) -> dict[str, list[str]]:
    try:
        state, asked = _parse_state(raw)
    except _BadState:
        raise _bad_state() from None
    me = identity.device_id
    stored_state = json.dumps(state, sort_keys=True)
    events = _events(request, conn)
    with events.tx():
        refused = [a for a in asked if _alias_taken(conn, me, a)]
        stored_aliases = json.dumps([a for a in asked if a not in refused])
        before = conn.execute(
            "SELECT agent_state, aliases FROM devices WHERE id = ?", (me,)
        ).fetchone()
        if (before["agent_state"], before["aliases"]) != (stored_state, stored_aliases):
            conn.execute("UPDATE devices SET agent_state = ?, aliases = ? WHERE id = ?",
                         (stored_state, stored_aliases, me))
            events.append("device.updated", device_id=me, actor="agent")
            log.info("agent state updated: device=%s roots=%d aliases=%d refused=%d",
                     me, len(state["roots"]), len(asked) - len(refused), len(refused))
    return {"aliases_refused": refused}


# --- deliveries ------------------------------------------------------------------------------


@router.get("/agent/deliveries")
def pending(request: Request, identity: Machine, conn: Conn) -> dict[str, list[dict[str, Any]]]:
    return {"deliveries": deliveries.pending_for(conn, _events(request, conn),
                                                 identity.device_id, now_utc())}


@router.post("/deliveries/{delivery_id}/claim")
def claim(delivery_id: str, request: Request, identity: Machine, conn: Conn) -> dict[str, Any]:
    me = identity.device_id
    delivery, claim_id = deliveries.claim(conn, _events(request, conn), delivery_id, me,
                                          now_utc())
    return {"delivery": delivery, "claim": claim_id,
            "item": items.get_item(conn, delivery["item_id"], viewer=me)}


def _claim_of(body: dict[str, Any]) -> str:
    claim_id = body.get("claim")
    if not isinstance(claim_id, str) or not is_id(claim_id):
        raise ApiError(422, "bad_claim", "claim is the id the claim answered with.")
    return claim_id


@router.post("/deliveries/{delivery_id}/progress")
def progress(
    delivery_id: str, body: JsonObject, identity: Machine, conn: Conn
) -> dict[str, Any]:
    claim_id = _claim_of(body)
    done = body.get("bytes")
    if not isinstance(done, int) or isinstance(done, bool) or not 0 <= done <= MAX_BYTES:
        raise ApiError(422, "bad_bytes", "bytes is a whole number, 0 or more.")
    deliveries.renew(conn, delivery_id, identity.device_id, claim_id, done, now_utc())
    return {}


def _mode_of(conn: sqlite3.Connection, delivery_id: str, device_id: str) -> str:
    """The mode of this machine's delivery; 404 when it has none of this id."""
    row = conn.execute(
        "SELECT mode FROM deliveries WHERE id = ? AND target_device_id = ?",
        (delivery_id, device_id),
    ).fetchone()
    if row is None:
        raise not_found()
    return row["mode"]


def _is_text_list(value: Any) -> bool:
    return (isinstance(value, list) and len(value) <= MAX_RESULT_ENTRIES
            and all(isinstance(v, str) for v in value))


def _valid_result(mode: str, result: Any) -> bool:
    """`None` for a notice; for a folder `{path, placed, renames}` and nothing else (C1)."""
    if mode == "notify":
        return result is None
    if not isinstance(result, dict) or set(result) != _RESULT_KEYS:
        return False
    path, placed, renames = result["path"], result["placed"], result["renames"]
    return (
        isinstance(path, str) and len(path) <= MAX_RESULT_PATH
        and _is_text_list(placed)
        and isinstance(renames, list) and len(renames) <= MAX_RESULT_ENTRIES
        and all(isinstance(r, dict) and set(r) == _RENAME_KEYS
                and isinstance(r["from"], str) and isinstance(r["to"], str) for r in renames)
    )


@router.post("/deliveries/{delivery_id}/complete")
def complete(
    delivery_id: str, body: JsonObject, request: Request, identity: Machine, conn: Conn
) -> dict[str, Any]:
    me = identity.device_id
    mode = _mode_of(conn, delivery_id, me)
    # Checked before the claim: a result that cannot be stored leaves the claim as it was.
    if "result" not in body or not _valid_result(mode, body["result"]):
        raise ApiError(422, "bad_result",
                       "A delivered notice has no result; a delivered folder item has a path,"
                       " the names placed and the renames, and nothing else.")
    return deliveries.complete(conn, _events(request, conn), delivery_id, me, _claim_of(body),
                               body["result"], now_utc())


@router.post("/deliveries/{delivery_id}/fail")
def fail(
    delivery_id: str, body: JsonObject, request: Request, identity: Machine, conn: Conn
) -> dict[str, Any]:
    claim_id = _claim_of(body)
    code, message = body.get("code"), body.get("message")
    if not isinstance(code, str) or not FAIL_CODE.fullmatch(code):
        raise ApiError(422, "bad_code", "code is snake_case, at most 40 characters.")
    if not _is_clean_text(message, MAX_FAIL_MESSAGE):
        raise ApiError(422, "bad_message",
                       f"message is at most {MAX_FAIL_MESSAGE} characters, without control"
                       " characters.")
    return deliveries.fail(conn, _events(request, conn), delivery_id, identity.device_id,
                           claim_id, code, message, now_utc())


# --- the agent's event stream ----------------------------------------------------------------


class _AgentStream(StreamingResponse):
    """The agent's SSE stream: only the `delivery.*` events of its own deliveries, from now on.
    While it is open the machine is online; it ends after `events.MAX_STREAM_S`, when the
    client goes away, or at once when the machine is revoked (`Presence.kick`). It owns its
    log's connection and closes it when it ends."""

    def __init__(self, log: EventLog, since: int, presence: Presence, device_id: str) -> None:
        def accept(event: dict[str, Any]) -> bool:
            return event["type"].startswith("delivery.") and event["device_id"] == device_id

        super().__init__(
            sse_frames(log, since, accept=accept, stop=self._kicked),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        self._log = log
        self._presence = presence
        self._device_id = device_id
        self._ticket: Ticket | None = None

    def _kicked(self) -> bool:
        closed = self._ticket.closed if self._ticket is not None else None
        return closed is not None and closed.is_set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        presence, broker = self._presence, self._log.broker
        ticket = self._ticket = presence.join(self._device_id)

        async def wake_when_kicked() -> None:
            # The frames wait on the broker; a notify makes them look at `_kicked` again.
            assert ticket.closed is not None  # joined on this loop
            await ticket.closed.wait()
            if broker is not None:
                broker.notify()

        watcher = asyncio.ensure_future(wake_when_kicked())
        try:
            await super().__call__(scope, receive, send)
        finally:
            watcher.cancel()
            try:
                await self.body_iterator.aclose()  # type: ignore[attr-defined]
            finally:
                presence.leave(ticket)
                asyncio.get_running_loop().call_later(presence.grace_s + 0.1, presence.due)
                await run_in_threadpool(self._log.conn.close)


@router.get("/agent/events")
async def agent_events(request: Request, identity: Machine) -> StreamingResponse:
    # Its own connection, as `/events` has; from now on: the agent lists what is pending on
    # every connect.
    events_log, last = await run_in_threadpool(_open_log, request)
    return _AgentStream(events_log, last, request.app.state.presence, identity.device_id)
