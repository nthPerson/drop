import asyncio
import json
import threading
import time
from contextlib import contextmanager
from datetime import timedelta

import pytest
from starlette.testclient import TestClient
from test_push import Stub, Sub

from drop.common.timeutil import now_utc
from drop.server import db, push
from drop.server import deliveries as dl
from drop.server import webpush as W
from drop.server.events import EventLog
from drop.server.sweeper import sweep


def _client(app, device_id):
    return TestClient(app, headers={"Origin": "https://drop.test", "X-Drop-Device": device_id})


@pytest.fixture
def phone(app, client):
    r = client.post("/api/v1/devices", json={"name": "Phone", "kind": "phone", "platform": "t"})
    with _client(app, r.json()["id"]) as c:
        yield c


def _subscribe(c):
    sub = Sub()
    c.get("/api/v1/push")
    assert c.put("/api/v1/push/subscription", json=sub.body()).status_code == 200
    return sub


def _send(c, to, mode="notify", text="Parking code is 4471#"):
    deliver = {"to": to, "mode": mode, **({"root": "inbox"} if mode == "folder" else {})}
    r = c.post("/api/v1/items", json={"kind": "text", "text": text, "deliver": deliver})
    assert r.status_code == 201, r.text
    return r.json()


def _since(settings, conn, act):
    """Run `act`, then one notifier pass over what it appended; the stub's posts."""
    stub = Stub()
    cursor = EventLog(conn).last_seq()
    act()
    push.push_since(settings, cursor, transport=stub.transport)
    return stub.posts


def _until(check, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


@contextmanager
def _notifier(app, stub):
    thread = threading.Thread(
        target=asyncio.run, args=(push.run_notifier(app.state, transport=stub.transport),),
        daemon=True)
    thread.start()
    _until(lambda: app.state.broker._waiters)  # it has its cursor and waits for news
    try:
        yield
    finally:
        app.state.broker.close()
        thread.join(10)


def test_notify_to_phone_pushes_to_that_phone(settings, conn, dclient, phone):
    sub = _subscribe(phone)
    item = {}
    posts = _since(settings, conn, lambda: item.update(
        _send(dclient, phone.headers["X-Drop-Device"])))
    ((url, content),) = posts
    n = sub.read(content)["notification"]
    assert (url, n["navigate"].endswith(f"/#/item/{item['id']}"), n["title"], n["body"]) == (
        sub.endpoint, True, "Test browser", "Parking code is 4471#")


def test_notify_to_machine_pushes_to_its_subscriptions(app, settings, conn, dclient, machine):
    with _client(app, machine.device["id"]) as adopted:  # a browser that adopted the machine
        sub = _subscribe(adopted)
    posts = _since(settings, conn, lambda: _send(dclient, machine.device["id"]))
    assert [u for u, _ in posts] == [sub.endpoint]


def test_failed_delivery_pushes_to_requester(settings, conn, phone, machine):
    sub = _subscribe(phone)
    item = _send(phone, machine.device["id"], mode="folder")
    events, did = EventLog(conn), item["deliveries"][0]["id"]

    def fail():
        _, claim_id = dl.claim(conn, events, did, machine.device["id"], now_utc())
        dl.fail(conn, events, did, machine.device["id"], claim_id, "disk_full", "The disk is full.",
                now_utc())

    ((_, content),) = _since(settings, conn, fail)
    n = sub.read(content)["notification"]
    assert (n["title"], n["body"], n["navigate"].endswith(f"/#/item/{item['id']}")) == (
        "Delivery failed", '"Parking code is 4471#" on lark-dev:inbox — The disk is full.', True)


def test_expired_delivery_pushes_to_requester(settings, conn, blobs, phone, machine):
    sub = _subscribe(phone)
    _send(phone, machine.device["id"])
    ((_, content),) = _since(settings, conn, lambda: sweep(
        conn, blobs, EventLog(conn), now_utc() + timedelta(days=31)))
    n = sub.read(content)["notification"]
    assert (n["title"], n["body"], n["navigate"]) == (
        "Not delivered", '"Parking code is 4471#" expired before lark-dev took it',
        "https://drop.test/#/")


def test_folder_delivery_created_pushes_nothing(app, settings, conn, dclient, phone, machine):
    _subscribe(phone)
    with _client(app, machine.device["id"]) as adopted:
        _subscribe(adopted)
    _subscribe(dclient)
    assert _since(settings, conn, lambda: _send(dclient, machine.device["id"], "folder")) == []


def test_notifier_starts_at_last_seq(app, dclient, phone):
    sub, stub, to = _subscribe(phone), Stub(), phone.headers["X-Drop-Device"]
    _send(dclient, to, text="before")
    with _notifier(app, stub):
        _send(dclient, to, text="after")
        _until(lambda: stub.posts)
    assert [sub.read(c)["notification"]["body"] for _, c in stub.posts] == ["after"]


def test_notifier_survives_a_send_error(app, dclient, phone, monkeypatch):
    sub, stub, to = _subscribe(phone), Stub(), phone.headers["X-Drop-Device"]
    real, calls = push.send_to_device, []

    def flaky(*args, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("the push service fell over")
        return real(*args, **kw)

    monkeypatch.setattr(push, "send_to_device", flaky)
    with _notifier(app, stub):
        _send(dclient, to, text="first")
        _until(lambda: calls)
        _send(dclient, to, text="second")
        _until(lambda: stub.posts)
    assert [sub.read(c)["notification"]["body"] for _, c in stub.posts] == ["second"]


def test_revoked_phone_gets_no_push(settings, conn, dclient, phone):
    # No route removes a phone yet (only machines are revoked): the row is revoked by hand, as
    # a later removal would leave it. A notice queued before the removal is dropped.
    _subscribe(phone)
    to = phone.headers["X-Drop-Device"]

    def send_then_revoke():
        _send(dclient, to)
        conn.execute("UPDATE devices SET revoked_at = '2026-12-15T00:00:00Z' WHERE id = ?", (to,))

    posts = _since(settings, conn, send_then_revoke)
    after = dclient.post("/api/v1/items", json={"kind": "text", "text": "t",
                                                "deliver": {"to": to, "mode": "notify"}})
    assert (posts, after.status_code, after.json()["error"]["code"]) == ([], 422, "bad_target")


AGENT_STATE = {"version": "0.6.0", "platform": "windows", "runs_as": "startup", "home": "C:/o",
               "roots": [{"alias": "inbox", "path": "C:/o/Drop", "configured": "~/Drop"}],
               "aliases": []}


def _agent_state(mclient, **extra):
    r = mclient.put("/api/v1/agent/state", json={**AGENT_STATE, **extra})
    assert r.status_code == 200, r.text


def test_notify_to_machine_whose_agent_notifies_is_not_pushed(app, settings, conn, dclient, machine,
                                                              mclient):
    with _client(app, machine.device["id"]) as adopted:
        _subscribe(adopted)
    _agent_state(mclient, notifies=True)
    assert _since(settings, conn, lambda: _send(dclient, machine.device["id"])) == []


def test_failed_delivery_still_pushed_to_notifying_requester(app, settings, conn, machine, mclient,
                                                             other_machine):
    _agent_state(mclient, notifies=True)
    with _client(app, machine.device["id"]) as adopted:  # the machine asks, from its browser
        sub = _subscribe(adopted)
        item = _send(adopted, other_machine.device["id"], mode="folder")
    events, did = EventLog(conn), item["deliveries"][0]["id"]
    target = other_machine.device["id"]

    def fail():
        _, claim_id = dl.claim(conn, events, did, target, now_utc())
        dl.fail(conn, events, did, target, claim_id, "disk_full", "The disk is full.", now_utc())

    ((url, content),) = _since(settings, conn, fail)
    assert (url, sub.read(content)["notification"]["title"]) == (sub.endpoint, "Delivery failed")


def test_expired_delivery_still_pushed_to_notifying_requester(app, settings, conn, blobs, machine,
                                                              mclient, other_machine):
    _agent_state(mclient, notifies=True)
    with _client(app, machine.device["id"]) as adopted:
        sub = _subscribe(adopted)
        _send(adopted, other_machine.device["id"])
    ((url, content),) = _since(settings, conn, lambda: sweep(
        conn, blobs, EventLog(conn), now_utc() + timedelta(days=31)))
    assert (url, sub.read(content)["notification"]["title"]) == (sub.endpoint, "Not delivered")


@pytest.mark.parametrize("extra", [{}, {"notifies": False}])
def test_notify_to_machine_without_notifies_still_pushed(app, settings, conn, dclient, machine,
                                                         mclient, extra):
    with _client(app, machine.device["id"]) as adopted:
        sub = _subscribe(adopted)
    _agent_state(mclient, **extra)  # a Linux agent never sends it (amendment B3)
    posts = _since(settings, conn, lambda: _send(dclient, machine.device["id"]))
    assert [u for u, _ in posts] == [sub.endpoint]


def test_notifies_is_read_only_from_a_machines_own_state(settings, conn, dclient, phone):
    """A notify delivery to a phone is pushed even when a row claims `notifies` (only a machine
    reports agent state; a phone never does)."""
    sub = _subscribe(phone)
    with db.tx(conn):
        conn.execute("UPDATE devices SET agent_state = ? WHERE id = ?",
                     ('{"notifies": true}', phone.headers["X-Drop-Device"]))
    posts = _since(settings, conn, lambda: _send(dclient, phone.headers["X-Drop-Device"]))
    assert [u for u, _ in posts] == [sub.endpoint]


# --- notification choices and the badge (M6) -----------------------------------------------


def _prefs(c, **prefs):
    r = c.put("/api/v1/push/prefs", json=prefs)
    assert r.status_code == 200, r.text


def _fail(conn, item, target):
    events, did = EventLog(conn), item["deliveries"][0]["id"]
    _, claim_id = dl.claim(conn, events, did, target, now_utc())
    dl.fail(conn, events, did, target, claim_id, "disk_full", "The disk is full.", now_utc())


def test_arrivals_off_phone_gets_no_notify_push(settings, conn, dclient, phone):
    _subscribe(phone)
    _prefs(phone, arrivals=False)
    assert _since(settings, conn, lambda: _send(dclient, phone.headers["X-Drop-Device"])) == []


def test_problems_off_requester_gets_no_failed_push(settings, conn, phone, machine):
    _subscribe(phone)
    _prefs(phone, problems=False)
    item = _send(phone, machine.device["id"], mode="folder")
    assert _since(settings, conn, lambda: _fail(conn, item, machine.device["id"])) == []


def test_problems_off_requester_gets_no_expired_push(settings, conn, blobs, phone, machine):
    _subscribe(phone)
    _prefs(phone, problems=False)
    _send(phone, machine.device["id"])
    assert _since(settings, conn, lambda: sweep(
        conn, blobs, EventLog(conn), now_utc() + timedelta(days=31))) == []


def test_arrivals_off_does_not_stop_problems(settings, conn, blobs, dclient, phone, machine):
    sub = _subscribe(phone)
    _prefs(phone, arrivals=False)
    item = _send(phone, machine.device["id"], mode="folder")
    ((url, content),) = _since(settings, conn, lambda: _fail(conn, item, machine.device["id"]))
    assert (url, sub.read(content)["notification"]["title"]) == (sub.endpoint, "Delivery failed")
    _send(phone, machine.device["id"])
    ((_, content),) = _since(settings, conn, lambda: sweep(
        conn, blobs, EventLog(conn), now_utc() + timedelta(days=31)))
    assert sub.read(content)["notification"]["title"] == "Not delivered"


def test_problems_off_does_not_stop_arrivals(settings, conn, dclient, phone):
    sub = _subscribe(phone)
    _prefs(phone, problems=False)
    ((url, _),) = _since(settings, conn, lambda: _send(dclient, phone.headers["X-Drop-Device"]))
    assert url == sub.endpoint


def test_arrivals_on_still_skips_a_notifying_machine(app, settings, conn, dclient, machine,
                                                     mclient):
    with _client(app, machine.device["id"]) as adopted:
        _subscribe(adopted)
        _prefs(adopted, arrivals=True, problems=True)
    _agent_state(mclient, notifies=True)
    assert _since(settings, conn, lambda: _send(dclient, machine.device["id"])) == []


def test_notify_payload_carries_unread_badge(settings, conn, dclient, phone):
    sub, to = _subscribe(phone), phone.headers["X-Drop-Device"]
    _send(dclient, to, text="first")
    ((_, content),) = _since(settings, conn, lambda: _send(dclient, to, text="second"))
    raw = W.decrypt(content, sub.private, sub.auth)
    assert b'"app_badge":"2"' in raw
    assert sub.read(content)["notification"]["app_badge"] == "2"


def test_failed_push_carries_the_requesters_own_badge(settings, conn, phone, machine):
    sub = _subscribe(phone)
    item = _send(phone, machine.device["id"], mode="folder")
    ((_, content),) = _since(settings, conn, lambda: _fail(conn, item, machine.device["id"]))
    assert sub.read(content)["notification"]["app_badge"] == "0"


def test_badge_survives_body_cut():
    notice = push.Notice(title="T" * 2000, body="B" * 9000, path="/#/", tag="t", ttl=60,
                         urgency="normal", badge=7)
    data = push.payload(notice, "https://drop.test")
    n = json.loads(data)["notification"]
    assert len(data) <= W.MAX_PLAINTEXT
    assert (n["app_badge"], n["body"].endswith(push.ELLIPSIS)) == ("7", True)
    # Without a badge there is no member at all.
    plain = json.loads(push.payload(push.Notice(title="T", body="B", path="/#/", tag="t", ttl=60,
                                                urgency="normal"), "https://drop.test"))
    assert "app_badge" not in plain["notification"]
