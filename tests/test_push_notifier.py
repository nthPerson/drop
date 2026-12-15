import asyncio
import threading
import time
from contextlib import contextmanager
from datetime import timedelta

import pytest
from starlette.testclient import TestClient
from test_push import Stub, Sub

from drop.common.timeutil import now_utc
from drop.server import deliveries as dl
from drop.server import push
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
