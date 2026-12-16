"""Web Push to the owner's devices: the server's VAPID key pair, each device's subscriptions,
the notices delivery events become, the notifier that sends them, and `/api/v1/push`.

Every endpoint is a URL a browser gave us, so it is treated as hostile both when it is stored
and again before each post: only https to a known push service (`endpoint_problem`), never a
redirect, and every post bounded by `SEND_TIMEOUT_S`. Posts run in worker threads, and every
network call comes before the transaction that records the outcomes, so a slow push service
holds neither the event loop nor the database. A push is best-effort: nothing that creates a
delivery waits for one or fails because of one.

Only a live browser, phone or machine (a browser that adopted it) holds subscriptions: removing
or replacing a device deletes its rows, and every read here also requires the device to be live.
Whenever a device's `push` flag (it has a subscription) changes, `device.updated` is appended.

Logs carry ids, counts, status codes and push hosts only: never an endpoint's path, a key, a
title or a body.
"""

import asyncio
import dataclasses
import ipaddress
import json
import logging
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import APIRouter, Body, Depends, Request

from drop.common.ids import new_id
from drop.common.timeutil import now_utc, to_iso
from drop.server import db, items, webpush
from drop.server.access import Identity, require_owner
from drop.server.errors import ApiError
from drop.server.events import Broker, EventLog

log = logging.getLogger(__name__)

PUSH_HOSTS = ("fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com")
PUSH_SUFFIXES = (".push.apple.com", ".notify.windows.com")
# Test stubs only (`https://push.invalid/<id>` in the end-to-end tests): never in production,
# where how a `.invalid` name resolves depends on resolver settings this code does not control.
TEST_SUFFIXES = (".invalid",)
# A name whose last label starts with a letter: never 2130706433 or 0x7f000001.
HOST_RE = re.compile(r"([a-z0-9-]+\.)*[a-z][a-z0-9-]*")
MAX_ENDPOINT = 2048
MAX_SUBSCRIPTIONS = 50
SUBSCRIBER_KINDS = ("browser", "phone", "machine")  # never the connector (nor a Shortcut)
_LIVE = ("EXISTS (SELECT 1 FROM devices v WHERE v.id = {sub}.device_id"
         " AND v.revoked_at IS NULL)")
NOT_PUSH = "not a push service address"
_B64U_RE = re.compile(r"[A-Za-z0-9_-]{1,128}={0,2}")  # a key or secret; far longer is no key

SEND_TIMEOUT_S = 10
NOTIFY_TTL = 86_400
WAKE_S = 30
ELLIPSIS = "…"


# --- the endpoint check --------------------------------------------------------------------


def endpoint_problem(endpoint: object, *, allow_test_hosts: bool = False) -> str | None:
    """Why the server must not post to `endpoint`, or None when it is a known push service.

    `NOT_PUSH` for what is no push service at all: not https, over `MAX_ENDPOINT` characters,
    anything but printable ASCII, credentials, an IP literal, localhost, a host that is not a
    plain DNS name, or one that `urlsplit` and `httpx` read differently. A `.invalid` host passes
    only with `allow_test_hosts` (outside production: `allows_test_hosts(settings)`)."""
    if not isinstance(endpoint, str) or not 0 < len(endpoint) <= MAX_ENDPOINT:
        return NOT_PUSH
    if not all("!" <= ch <= "~" for ch in endpoint) or "\\" in endpoint:
        return NOT_PUSH
    try:
        u = urlsplit(endpoint)
        host = (u.hostname or "").rstrip(".")
        u.port  # noqa: B018 -- raises on a port that is not a number
        other = httpx.URL(endpoint).raw_host.decode("ascii").lower().rstrip(".")
    except (ValueError, httpx.InvalidURL, UnicodeError):
        return NOT_PUSH
    if u.scheme != "https" or not host or u.username is not None or other != host:
        return NOT_PUSH  # the two parsers must agree on where it goes
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return NOT_PUSH
    if host == "localhost" or host.endswith(".localhost") or not HOST_RE.fullmatch(host):
        return NOT_PUSH
    if host in PUSH_HOSTS or host.endswith(PUSH_SUFFIXES):
        return None
    if allow_test_hosts and host.endswith(TEST_SUFFIXES):
        return None
    return f"{host} is not a known push service"


def allows_test_hosts(settings: Any) -> bool:
    """Whether `.invalid` stub hosts are accepted: anywhere but production."""
    return settings.env != "prod"


def _host(endpoint: str) -> str:
    """The host of an endpoint that passed `endpoint_problem`, for logs."""
    return urlsplit(endpoint).hostname or ""


# --- keys ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Keys:
    private: ec.EllipticCurvePrivateKey = field(repr=False)
    public: str  # the uncompressed point, base64url: what a browser subscribes with


def _load(private_b64: str, public_b64: str) -> Keys:
    scalar = int.from_bytes(webpush.unb64u(private_b64), "big")
    return Keys(ec.derive_private_key(scalar, ec.SECP256R1()), public_b64)


def keys(conn: sqlite3.Connection, *, create: bool,
         events: EventLog | None = None) -> Keys | None:
    """The server's key pair; None when there is none and `create` is false. Making one empties
    `push_subscriptions` in the same transaction (each was bound to the old public key), and
    appends `device.updated` for each device that had one."""
    sql = "SELECT private_key, public_key FROM push_keys WHERE id = 1"
    row = conn.execute(sql).fetchone()
    if row is not None or not create:
        return None if row is None else _load(row[0], row[1])
    events = events or EventLog(conn)
    with events.tx():
        row = conn.execute(sql).fetchone()  # another request may have made it meanwhile
        if row is None:
            private = ec.generate_private_key(ec.SECP256R1())
            scalar = private.private_numbers().private_value.to_bytes(32, "big")
            row = (webpush.b64u(scalar), webpush.b64u(webpush.public_bytes(private)))
            conn.execute(
                "INSERT INTO push_keys (id, private_key, public_key, created_at)"
                " VALUES (1, ?, ?, ?)", (*row, to_iso(now_utc())))
            had = [r[0] for r in conn.execute(
                "SELECT DISTINCT device_id FROM push_subscriptions ORDER BY device_id")]
            removed = conn.execute("DELETE FROM push_subscriptions").rowcount
            for device_id in had:
                events.append("device.updated", device_id=device_id, actor="")
            log.info("push key pair made: subscriptions removed=%d", removed)
    return _load(row[0], row[1])


# --- subscriptions -------------------------------------------------------------------------


def _bad_subscription() -> ApiError:
    return ApiError(422, "bad_subscription",
                    "A subscription's p256dh is a P-256 public key and its auth is 16 bytes.")


def _b64(value: object) -> bytes | None:
    if not isinstance(value, str) or not _B64U_RE.fullmatch(value):
        return None
    try:
        return webpush.unb64u(value.rstrip("="))
    except ValueError:
        return None


def subscribe(conn: sqlite3.Connection, device_id: str, endpoint: object, p256dh: object,
              auth: object, now: datetime, *, events: EventLog | None = None,
              allow_test_hosts: bool = False) -> dict[str, Any]:
    """Store (or move to `device_id`) the subscription for `endpoint`; returns its `id`,
    `device_id` and `created_at`. 422 `not_push_service`, 422 `bad_subscription`, 428
    `device_required` for a device that is not a live browser, phone or machine, or 429
    `too_many_subscriptions` past `MAX_SUBSCRIPTIONS` rows. `device.updated` is appended for a
    device whose `push` flag this changes (this one, and the endpoint's previous holder)."""
    if endpoint_problem(endpoint, allow_test_hosts=allow_test_hosts) is not None:
        raise ApiError(422, "not_push_service",
                       "Notifications go only through a known push service.")
    assert isinstance(endpoint, str)
    point, secret = _b64(p256dh), _b64(auth)
    if point is None or secret is None or len(secret) != 16:
        raise _bad_subscription()
    try:
        webpush.load_public(point)
    except ValueError:
        raise _bad_subscription() from None
    events = events or EventLog(conn)
    with events.tx():
        kind = conn.execute("SELECT kind FROM devices WHERE id = ? AND revoked_at IS NULL",
                            (device_id,)).fetchone()
        if kind is None or kind[0] not in SUBSCRIBER_KINDS:
            raise _device_required()
        known = conn.execute(
            "SELECT device_id FROM push_subscriptions WHERE endpoint = ?", (endpoint,)).fetchone()
        had = has_subscription(conn, device_id)
        count = conn.execute("SELECT count(*) FROM push_subscriptions").fetchone()[0]
        if known is None and count >= MAX_SUBSCRIPTIONS:
            raise ApiError(429, "too_many_subscriptions",
                           f"Drop keeps at most {MAX_SUBSCRIPTIONS} push subscriptions.")
        # fetchall: an unfinished RETURNING statement would block the COMMIT.
        rows = conn.execute(
            "INSERT INTO push_subscriptions (id, device_id, endpoint, p256dh, auth, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(endpoint) DO UPDATE SET"
            " device_id = excluded.device_id, p256dh = excluded.p256dh, auth = excluded.auth,"
            " last_failure_at = NULL, last_status = NULL"
            " RETURNING id, device_id, created_at",
            (new_id(), device_id, endpoint, webpush.b64u(point), webpush.b64u(secret),
             to_iso(now)),
        ).fetchall()
        if not had:
            events.append("device.updated", device_id=device_id, actor=device_id)
        previous = known[0] if known is not None else None
        if previous not in (None, device_id) and not has_subscription(conn, previous):
            events.append("device.updated", device_id=previous, actor=device_id)
    log.info("push subscription saved: id=%s device=%s host=%s",
             rows[0]["id"], device_id, _host(endpoint))
    return dict(rows[0])


def unsubscribe(conn: sqlite3.Connection, endpoint: str, *,
                events: EventLog | None = None) -> int:
    """Delete the subscription for `endpoint`; how many rows went (0 or 1)."""
    events = events or EventLog(conn)
    with events.tx():
        rows = conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ? RETURNING device_id",
                            (endpoint,)).fetchall()
        _lost_push(conn, events, {r[0] for r in rows})
    removed = len(rows)
    log.info("push subscription removed: count=%d", removed)
    return removed


def has_subscription(conn: sqlite3.Connection, device_id: str) -> bool:
    """The device is live and has at least one subscription."""
    return conn.execute(
        "SELECT 1 FROM push_subscriptions s WHERE s.device_id = ? AND "
        + _LIVE.format(sub="s") + " LIMIT 1", (device_id,)
    ).fetchone() is not None


def _lost_push(conn: sqlite3.Connection, events: EventLog, device_ids: set[str]) -> None:
    """`device.updated` for each of `device_ids` left without a subscription (inside
    `events.tx()`, after the delete)."""
    for device_id in sorted(device_ids):
        if not has_subscription(conn, device_id):
            events.append("device.updated", device_id=device_id, actor="")


def delete_for_device_tx(conn: sqlite3.Connection, device_id: str) -> int:
    """Delete every subscription of a device being removed or replaced, inside the caller's
    transaction (which appends the device's own `device.updated`); how many went."""
    return conn.execute(
        "DELETE FROM push_subscriptions WHERE device_id = ?", (device_id,)).rowcount


# --- notices -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Notice:
    title: str
    body: str
    path: str  # joined to the public origin: where a tap on the notification goes
    tag: str  # the notification's tag, and the push Topic when it is one
    ttl: int
    urgency: str
    badge: int | None = None  # the device's unread count, for the installed app's icon


def _encode(notice: Notice, origin: str, title: str, body: str) -> bytes:
    message: dict[str, Any] = {"web_push": 8030, "notification": {
        "title": title, "body": body, "navigate": origin + notice.path, "tag": notice.tag,
        "renotify": True}}
    if notice.badge is not None:
        # Where WebKit reads the badge in a declarative push is not yet checked on an iPhone (the
        # M6 plan's "Verify first", row 2): this line is the one place that decides it.
        message["notification"]["app_badge"] = str(notice.badge)
    # "replace": a lone surrogate in stored text becomes "?" instead of failing the push.
    return json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8", "replace")


def _cut(text: str, fits: Any) -> str:
    """The longest start of `text` with "…" that `fits`; "" when not even "…" does."""
    if not fits(ELLIPSIS):
        return ""
    lo, hi = 0, len(text) - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if fits(text[:mid] + ELLIPSIS):
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + ELLIPSIS


def payload(notice: Notice, origin: str) -> bytes:
    """The declarative push message (`web_push: 8030`), cut to `webpush.MAX_PLAINTEXT` bytes:
    the body first, then the title, each ending "…". `navigate`, `tag` and the badge are never
    cut."""
    title, body = notice.title, notice.body
    data = _encode(notice, origin, title, body)
    if len(data) > webpush.MAX_PLAINTEXT:
        body = _cut(body, lambda b: len(_encode(notice, origin, title, b))
                    <= webpush.MAX_PLAINTEXT)
        data = _encode(notice, origin, title, body)
    if len(data) > webpush.MAX_PLAINTEXT:
        title = _cut(title, lambda t: len(_encode(notice, origin, t, body))
                     <= webpush.MAX_PLAINTEXT)
        data = _encode(notice, origin, title, body)
    return data


_DELIVERY = (
    "SELECT d.id, d.item_id, d.item_label, d.target_device_id, d.mode, d.root,"
    " d.requested_by_device_id, d.error_message, t.name AS target_name, r.name AS by_name,"
    # The target machine's agent shows its own notification (M5), so a browser push would be
    # a second one. Only a JSON true counts: an agent that never sent the key reads as NULL.
    " CASE WHEN t.kind = 'machine' AND json_valid(t.agent_state)"  # CASE: never parses bad JSON
    " THEN json_extract(t.agent_state, '$.notifies') = 1 END AS target_notifies,"
    # The owner's choices (M6): 0 turns off arrivals for the target, problems for the requester.
    " t.push_arrivals AS target_arrivals, r.push_problems AS by_problems"
    " FROM deliveries d JOIN devices t ON t.id = d.target_device_id"
    " LEFT JOIN devices r ON r.id = d.requested_by_device_id WHERE d.id = ?"
)


def _notice(event: dict[str, Any], row: sqlite3.Row) -> tuple[str | None, Notice | None]:
    item_path = f"/#/item/{row['item_id']}" if row["item_id"] else "/#/"
    label, target = row["item_label"], row["target_name"]
    if event["type"] == "delivery.created":
        if row["mode"] != "notify" or row["target_notifies"] or row["target_arrivals"] == 0:
            return None, None
        return row["target_device_id"], Notice(
            title=row["by_name"] or "Drop", body=label, path=item_path,
            tag=row["item_id"] or row["id"], ttl=NOTIFY_TTL, urgency="high")
    if event["type"] in ("delivery.failed", "delivery.expired") and row["by_problems"] == 0:
        return None, None
    if event["type"] == "delivery.failed":
        where = f"{target}:{row['root']}" if row["root"] else target
        return row["requested_by_device_id"], Notice(
            title="Delivery failed", body=f'"{label}" on {where} — {row["error_message"] or ""}',
            path=item_path, tag=row["id"], ttl=NOTIFY_TTL, urgency="normal")
    if event["type"] == "delivery.expired":
        return row["requested_by_device_id"], Notice(
            title="Not delivered", body=f'"{label}" expired before {target} took it',
            path="/#/", tag=row["id"], ttl=NOTIFY_TTL, urgency="normal")
    return None, None


def notices_for(conn: sqlite3.Connection,
                events: list[dict[str, Any]]) -> list[tuple[str, Notice]]:
    """The pushes `events` call for, as (device id, notice): a notify delivery to its target,
    a failed or expired delivery to the device that asked for it. Nothing for any other event,
    for a device without a subscription, for a notify delivery to a machine whose agent said
    `notifies: true` (it shows its own notification; its failed and expired still go), for an
    arrival at a device that turned arrivals off, or for a failure or expiry to a requester that
    turned problems off. Each notice carries its device's unread count as `badge`."""
    out: list[tuple[str, Notice]] = []
    for event in events:
        if event["type"] not in ("delivery.created", "delivery.failed", "delivery.expired"):
            continue
        detail = event.get("detail")
        delivery_id = detail.get("delivery") if isinstance(detail, dict) else None
        if not isinstance(delivery_id, str):
            continue
        row = conn.execute(_DELIVERY, (delivery_id,)).fetchone()
        if row is None:
            continue
        device_id, notice = _notice(event, row)
        if device_id is not None and notice is not None and has_subscription(conn, device_id):
            out.append((device_id, dataclasses.replace(
                notice, badge=items.unread_count(conn, device_id))))
    return out


# --- sending -------------------------------------------------------------------------------


def _post(row: sqlite3.Row, data: bytes, notice: Notice, keys_: Keys, origin: str,
          transport: httpx.BaseTransport | None, allow_test_hosts: bool) -> int | None:
    """One post; its status code, or None when nothing was sent or nothing answered."""
    if endpoint_problem(row["endpoint"], allow_test_hosts=allow_test_hosts) is not None:  # a row from before a rule, or by hand
        log.warning("push refused: subscription=%s is no push service", row["id"])
        return None
    host = _host(row["endpoint"])
    try:
        response = webpush.send(
            row["endpoint"], row["p256dh"], row["auth"], data, keys_.private,
            sub=origin if origin.startswith("https://") else None, ttl=notice.ttl,
            urgency=notice.urgency, topic=notice.tag, transport=transport,
            timeout=SEND_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001 -- no answer (httpx), or an unusable key
        log.warning("push not sent: subscription=%s host=%s error=%s",
                    row["id"], host, type(e).__name__)
        return None
    if not 200 <= response.status_code < 300:
        log.info("push refused: subscription=%s host=%s status=%d",
                 row["id"], host, response.status_code)
    return response.status_code


def send_to_device(conn: sqlite3.Connection, device_id: str, notice: Notice, *, origin: str,
                   transport: httpx.BaseTransport | None = None,
                   broker: Broker | None = None,
                   allow_test_hosts: bool = False) -> dict[str, int]:
    """Push `notice` to every subscription of `device_id`; counts of `sent`, `failed` and
    `removed` (a 404 or 410: the push service no longer knows it). Blocking: call it from a
    worker thread. All posts come first, then one transaction records them."""
    counts = {"sent": 0, "failed": 0, "removed": 0}
    rows = conn.execute(  # a device removed since its notice was queued gets nothing
        "SELECT id, endpoint, p256dh, auth FROM push_subscriptions s WHERE s.device_id = ?"
        " AND " + _LIVE.format(sub="s") + " ORDER BY id", (device_id,)).fetchall()
    keys_ = keys(conn, create=False)
    if not rows:
        return counts
    if keys_ is None:  # cannot happen through the API: making the keys empties the table
        counts["failed"] = len(rows)
        return counts
    data = payload(notice, origin)
    outcomes = [(row["id"], _post(row, data, notice, keys_, origin, transport, allow_test_hosts))
                for row in rows]
    at = to_iso(now_utc())
    events = EventLog(conn, broker)
    with events.tx():
        for sub_id, status in outcomes:
            if status is not None and 200 <= status < 300:
                counts["sent"] += 1
                conn.execute("UPDATE push_subscriptions SET last_success_at = ?, last_status = ?"
                             " WHERE id = ?", (at, status, sub_id))
            elif status in (404, 410):
                counts["removed"] += 1
                conn.execute("DELETE FROM push_subscriptions WHERE id = ?", (sub_id,))
            else:
                counts["failed"] += 1
                conn.execute("UPDATE push_subscriptions SET last_failure_at = ?, last_status = ?"
                             " WHERE id = ?", (at, status, sub_id))
        if counts["removed"]:
            _lost_push(conn, events, {device_id})
    log.info("push to device: device=%s sent=%d failed=%d removed=%d",
             device_id, counts["sent"], counts["failed"], counts["removed"])
    return counts


# --- the notifier --------------------------------------------------------------------------


def push_since(settings: Any, cursor: int, *, transport: httpx.BaseTransport | None = None,
               stop: threading.Event | None = None, broker: Broker | None = None) -> int:
    """Send the pushes for every event after `cursor`, on a connection of its own; returns the
    new cursor. Blocking. An event is passed over once read, even when its push fails, so no
    event is pushed twice or retried for ever."""
    conn = db.connect(settings.data_dir / "drop.db")
    try:
        events = EventLog(conn)
        while stop is None or not stop.is_set():
            batch = events.since(cursor)
            if not batch:
                break
            cursor = batch[-1]["seq"]
            try:
                notices = notices_for(conn, batch)
            except Exception as e:  # noqa: BLE001 -- by type only; the next batch goes on
                log.warning("push notices failed: events=%d error=%s", len(batch), type(e).__name__)
                continue
            for device_id, notice in notices:
                if stop is not None and stop.is_set():
                    break
                try:
                    send_to_device(conn, device_id, notice, origin=settings.public_origin,
                                   transport=transport, broker=broker,
                                   allow_test_hosts=allows_test_hosts(settings))
                except Exception as e:  # noqa: BLE001 -- by type only; the next push goes on
                    log.warning("push failed: device=%s error=%s", device_id, type(e).__name__)
    finally:
        conn.close()
    return cursor


def _last_seq(settings: Any) -> int:
    conn = db.connect(settings.data_dir / "drop.db")
    try:
        return EventLog(conn).last_seq()
    finally:
        conn.close()


async def run_notifier(state: Any, *, transport: httpx.BaseTransport | None = None) -> None:
    """Turn new events into pushes until `state.broker` closes or the task is cancelled. The
    cursor starts at the newest event (older ones are never pushed) and lives in memory. Every
    pass runs in a worker thread; an exception is logged by its type and the loop goes on."""
    settings, broker = state.settings, state.broker
    stop = threading.Event()
    cursor: int | None = None
    try:
        while not broker.closed:
            seen = broker.generation
            try:
                if cursor is None:
                    cursor = await asyncio.to_thread(_last_seq, settings)
                else:
                    cursor = await asyncio.to_thread(
                        push_since, settings, cursor, transport=transport, stop=stop,
                        broker=broker)
            except Exception as e:  # noqa: BLE001 -- by type only; the loop goes on
                log.warning("push notifier pass failed: error=%s", type(e).__name__)
            if broker.closed:
                break
            await broker.wait(WAKE_S, seen=seen)
    finally:
        stop.set()  # a pass still in its thread stops before its next post


# --- routes (on app_web.api) ---------------------------------------------------------------

router = APIRouter(dependencies=[Depends(require_owner)])

Conn = Annotated[sqlite3.Connection, Depends(db.get_conn)]
Owner = Annotated[Identity, Depends(require_owner)]
JsonObject = Annotated[dict[str, Any], Body()]


def _device_required() -> ApiError:
    return ApiError(428, "device_required",
                    "Register this device before turning on notifications.")


def _device(identity: Identity) -> str:
    if identity.device_id is None:
        raise _device_required()
    return identity.device_id


def _events(request: Request, conn: sqlite3.Connection) -> EventLog:
    return EventLog(conn, request.app.state.broker)


def _prefs(conn: sqlite3.Connection, device_id: str | None) -> dict[str, bool]:
    """This device's notification choices; both on without a device."""
    row = None if device_id is None else conn.execute(
        "SELECT push_arrivals, push_problems FROM devices WHERE id = ?", (device_id,)).fetchone()
    if row is None:
        return {"arrivals": True, "problems": True}
    return {"arrivals": bool(row[0]), "problems": bool(row[1])}


@router.get("/push")
def get_push(request: Request, identity: Owner, conn: Conn) -> dict[str, Any]:
    pair = keys(conn, create=True, events=_events(request, conn))
    assert pair is not None
    subscribed = identity.device_id is not None and has_subscription(conn, identity.device_id)
    return {"public_key": pair.public, "subscribed": subscribed,
            **_prefs(conn, identity.device_id)}


_PREF_COLUMNS = {"arrivals": "push_arrivals", "problems": "push_problems"}


@router.put("/push/prefs")
def put_prefs(body: JsonObject, identity: Owner, conn: Conn) -> dict[str, bool]:
    """Set this device's notification choices: `arrivals`, `problems` or both, each a JSON
    boolean. Appends no event: the choices are read by this device's Settings and the notifier."""
    device_id = _device(identity)
    if not body or not all(k in _PREF_COLUMNS and isinstance(v, bool) for k, v in body.items()):
        raise ApiError(422, "bad_prefs", "Send arrivals, problems or both, each true or false.")
    sets = ", ".join(f"{_PREF_COLUMNS[k]} = ?" for k in sorted(body))  # names from the table only
    with db.tx(conn):
        # fetchall: an unfinished RETURNING statement would block the COMMIT.
        rows = conn.execute(
            f"UPDATE devices SET {sets} WHERE id = ? AND revoked_at IS NULL"
            " RETURNING push_arrivals, push_problems",
            (*(int(body[k]) for k in sorted(body)), device_id)).fetchall()
    if not rows:
        raise _device_required()
    arrivals, problems = rows[0]
    log.info("push prefs: device=%s arrivals=%d problems=%d", device_id, arrivals, problems)
    return {"arrivals": bool(arrivals), "problems": bool(problems)}


@router.put("/push/subscription")
def put_subscription(body: JsonObject, request: Request, identity: Owner,
                     conn: Conn) -> dict[str, Any]:
    device_id = _device(identity)
    raw = body.get("keys")
    if not isinstance(raw, dict):
        raw = {}
    sub = subscribe(conn, device_id, body.get("endpoint"), raw.get("p256dh"), raw.get("auth"),
                    now_utc(), events=_events(request, conn),
                    allow_test_hosts=allows_test_hosts(request.app.state.settings))
    return {"subscription": sub}


@router.post("/push/unsubscribe")
def post_unsubscribe(body: JsonObject, request: Request, conn: Conn) -> dict[str, int]:
    endpoint = body.get("endpoint")
    if not isinstance(endpoint, str):
        raise ApiError(422, "bad_subscription", "Name the subscription by its endpoint.")
    return {"removed": unsubscribe(conn, endpoint, events=_events(request, conn))}


@router.post("/push/test")
def post_test(body: JsonObject, request: Request, identity: Owner,
              conn: Conn) -> dict[str, int]:
    device_id = _device(identity)
    if not has_subscription(conn, device_id):
        raise ApiError(409, "not_subscribed", "Notifications are not on for this device.")
    notice = Notice(title="Drop", body="Notifications are on for this device.", path="/#/",
                    tag="test", ttl=60, urgency="normal")
    state = request.app.state
    return send_to_device(conn, device_id, notice, origin=state.settings.public_origin,
                          transport=getattr(state, "push_transport", None), broker=state.broker,
                          allow_test_hosts=allows_test_hosts(state.settings))
