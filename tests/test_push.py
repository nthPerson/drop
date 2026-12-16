import json
import os

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.testclient import TestClient

from drop.server import db, push
from drop.server import webpush as W

FCM = "https://fcm.googleapis.com/fcm/send/"


class Sub:
    """A browser's push subscription: its endpoint and keys, and what it can decrypt."""

    def __init__(self, endpoint=None):
        self.endpoint = endpoint or FCM + W.b64u(os.urandom(12))
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.auth = os.urandom(16)

    def body(self, **over):
        keys = {"p256dh": W.b64u(W.public_bytes(self.private)), "auth": W.b64u(self.auth)}
        return {"endpoint": self.endpoint, "keys": {**keys, **over}}

    def read(self, content):
        return json.loads(W.decrypt(content, self.private, self.auth))


class Stub:
    """The push services: records each post, answers `status` (by endpoint, else 201)."""

    def __init__(self):
        self.posts: list[tuple[str, bytes]] = []
        self.status: dict[str, int] = {}

    def __call__(self, request):
        url = str(request.url)
        self.posts.append((url, request.content))
        return httpx.Response(self.status.get(url, 201))

    @property
    def transport(self):
        return httpx.MockTransport(self)


@pytest.fixture
def stub(app):
    s = Stub()
    app.state.push_transport = s.transport
    return s


def _device_client(app, client, name, kind="phone"):
    r = client.post("/api/v1/devices", json={"name": name, "kind": kind, "platform": "test"})
    assert r.status_code == 201, r.text
    return TestClient(app, headers={"Origin": "https://drop.test", "X-Drop-Device": r.json()["id"]})


@pytest.fixture
def phone(app, client):
    with _device_client(app, client, "Phone") as c:
        yield c


def _subscribe(c, sub=None):
    sub = sub or Sub()
    c.get("/api/v1/push")
    r = c.put("/api/v1/push/subscription", json=sub.body())
    assert r.status_code == 200, r.text
    return sub


def _count(conn):
    return conn.execute("SELECT count(*) FROM push_subscriptions").fetchone()[0]


def test_get_push_makes_one_key_pair_and_keeps_it(client, conn):
    first, second = client.get("/api/v1/push").json(), client.get("/api/v1/push").json()
    assert (first == second == {"public_key": first["public_key"], "subscribed": False,
                                "arrivals": True, "problems": True}
            and len(W.unb64u(first["public_key"])) == 65)


def test_new_key_pair_empties_subscriptions(phone, conn):
    _subscribe(phone)
    conn.execute("DELETE FROM push_keys")
    phone.get("/api/v1/push")
    assert _count(conn) == 0


def test_public_key_only_in_answers(phone, conn, stub):
    answers = [phone.get("/api/v1/push").text]
    answers.append(phone.put("/api/v1/push/subscription", json=Sub().body()).text)
    answers.append(phone.post("/api/v1/push/test", json={}).text)
    answers.append(phone.get("/api/v1/push").text)
    answers.append(phone.get("/api/v1/devices").text)
    private = conn.execute("SELECT private_key FROM push_keys").fetchone()[0]
    assert not any(private in a for a in answers)


def test_subscribe_needs_a_device(client):
    r = client.put("/api/v1/push/subscription", json=Sub().body())
    assert (r.status_code, r.json()["error"]["code"]) == (428, "device_required")


@pytest.mark.parametrize("endpoint", [
    "http://fcm.googleapis.com/fcm/send/x",
    "https://142.250.0.1/fcm/send/x",
    "https://[::1]/x",
    "https://localhost/x",
    "https://fcm.googleapis.com.evil.com/x",
    "https://user:pass@fcm.googleapis.com/x",
    FCM + "x" * (2049 - len(FCM)),
    # inputs the brief did not list: parser disagreement, numbers as names, odd characters
    "https://fcm.googleapis.com\\@evil.com/x",
    "https://evil.com\\@fcm.googleapis.com/x",
    "https://2130706433/x",
    "https://0x7f000001/x",
    "https://fcm.googleapis.com /x",
    "https://fcm.googleapis.com\t/x",
    "https://fcm.googleapis.com:notaport/x",
    "https://evil.localhost/x",
    "https://xn--fcm-googleapis-com/x",
    "https://fcm.googleapis.com@evil.com/x",
    "",
    42,
    None,
])
def test_subscribe_refuses_non_push_hosts(phone, conn, endpoint):
    r = phone.put("/api/v1/push/subscription", json={**Sub().body(), "endpoint": endpoint})
    assert (r.status_code, r.json()["error"]["code"], _count(conn)) == (422, "not_push_service", 0)


def test_endpoint_check_takes_the_known_services():
    ok = [FCM + "x", "https://updates.push.services.mozilla.com/wpush/v2/x",
          "https://web.push.apple.com/x", "https://api.push.apple.com/x",
          "https://wns2-par02p.notify.windows.com/w/?token=x",
          FCM + "x" * (2048 - len(FCM))]
    assert [push.endpoint_problem(e) for e in ok] == [None] * len(ok)


@pytest.mark.parametrize("over", [
    {"p256dh": W.b64u(os.urandom(64))},
    {"auth": W.b64u(os.urandom(15))},
    # not in the brief: a point off the curve, odd base64, wrong types, overlong values
    {"p256dh": W.b64u(b"\x04" + b"\x01" * 64)},
    {"p256dh": "!!!" + W.b64u(os.urandom(65))},
    {"auth": W.b64u(os.urandom(17))},
    {"auth": "a$" * 11},
    {"auth": 16},
    {"p256dh": None},
    {"p256dh": "A" * 100_000},
])
def test_subscribe_refuses_bad_keys(phone, conn, over):
    r = phone.put("/api/v1/push/subscription", json=Sub().body(**over))
    assert (r.status_code, r.json()["error"]["code"], _count(conn)) == (422, "bad_subscription", 0)


def test_subscribe_refuses_a_body_without_keys(phone, conn):
    r = phone.put("/api/v1/push/subscription", json={"endpoint": FCM + "x", "keys": "no"})
    assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_subscription")


def test_resubscribe_moves_the_endpoint_to_this_device(app, client, phone, conn):
    sub = _subscribe(phone)
    with _device_client(app, client, "Laptop browser", "browser") as other:
        r = other.put("/api/v1/push/subscription", json=sub.body())
        owner = other.headers["X-Drop-Device"]
    rows = conn.execute("SELECT device_id FROM push_subscriptions").fetchall()
    assert (r.json()["subscription"]["device_id"], [x[0] for x in rows]) == (owner, [owner])


def test_too_many_subscriptions(phone, conn):
    _subscribe(phone)
    conn.executemany(
        "INSERT INTO push_subscriptions (id, device_id, endpoint, p256dh, auth, created_at)"
        " SELECT ?, device_id, ?, p256dh, auth, created_at FROM push_subscriptions LIMIT 1",
        [(f"s{i}", f"{FCM}n{i}") for i in range(49)])
    r = phone.put("/api/v1/push/subscription", json=Sub().body())
    again = phone.put("/api/v1/push/subscription",
                      json={**Sub().body(), "endpoint": conn.execute(
                          "SELECT endpoint FROM push_subscriptions LIMIT 1").fetchone()[0]})
    assert (r.status_code, r.json()["error"]["code"], again.status_code) == (
        429, "too_many_subscriptions", 200)


def test_unsubscribe_removes_by_endpoint(phone, conn):
    sub = _subscribe(phone)
    first = phone.post("/api/v1/push/unsubscribe", json={"endpoint": sub.endpoint}).json()
    second = phone.post("/api/v1/push/unsubscribe", json={"endpoint": sub.endpoint}).json()
    assert (first, second) == ({"removed": 1}, {"removed": 0})


def test_get_push_says_subscribed(phone):
    _subscribe(phone)
    assert phone.get("/api/v1/push").json()["subscribed"] is True


def test_push_test_sends_to_this_device_only(app, client, phone, stub):
    mine = [_subscribe(phone), _subscribe(phone)]
    with _device_client(app, client, "Laptop browser", "browser") as other:
        _subscribe(other)
    r = phone.post("/api/v1/push/test", json={})
    assert (r.json(), sorted(u for u, _ in stub.posts)) == (
        {"sent": 2, "failed": 0, "removed": 0}, sorted(s.endpoint for s in mine))


def test_push_test_needs_a_subscription(phone, client, stub):
    phone.get("/api/v1/push")
    r = phone.post("/api/v1/push/test", json={})
    anon = client.post("/api/v1/push/test", json={})
    assert ((r.status_code, r.json()["error"]["code"]), anon.status_code) == (
        (409, "not_subscribed"), 428)


@pytest.mark.parametrize("status", [410, 404])
def test_410_removes_the_subscription(phone, conn, stub, status):
    sub = _subscribe(phone)
    stub.status[sub.endpoint] = status
    r = phone.post("/api/v1/push/test", json={})
    assert (r.json(), _count(conn)) == ({"sent": 0, "failed": 0, "removed": 1}, 0)


def test_500_keeps_the_subscription_and_records_failure(phone, conn, stub):
    sub = _subscribe(phone)
    stub.status[sub.endpoint] = 500
    phone.post("/api/v1/push/test", json={})
    row = conn.execute("SELECT last_status, last_failure_at FROM push_subscriptions").fetchone()
    assert (row["last_status"], row["last_failure_at"] is not None) == (500, True)


def test_endpoint_rechecked_before_send(phone, conn, stub):
    _subscribe(phone)
    conn.execute("UPDATE push_subscriptions SET endpoint = 'https://127.0.0.1/x'")
    r = phone.post("/api/v1/push/test", json={})
    assert (stub.posts, r.json()) == ([], {"sent": 0, "failed": 1, "removed": 0})


def test_unreachable_push_service_is_a_failure(app, phone, conn):
    def down(request):
        raise httpx.ConnectTimeout("no answer", request=request)

    _subscribe(phone)
    app.state.push_transport = httpx.MockTransport(down)
    r = phone.post("/api/v1/push/test", json={})
    assert (r.status_code, r.json(), _count(conn)) == (200, {"sent": 0, "failed": 1, "removed": 0}, 1)


def test_push_is_decryptable_and_signed(phone, stub):
    sub = _subscribe(phone)
    phone.post("/api/v1/push/test", json={})
    ((_, content),) = stub.posts
    assert sub.read(content)["notification"]["navigate"] == "https://drop.test/#/"


def test_payload_is_trimmed_to_3993_bytes():
    notice = push.Notice(title="Phone", body="é" * 10_000, path="/#/item/x", tag="x",
                         ttl=60, urgency="high")
    data = push.payload(notice, "https://drop.example.com")
    n = json.loads(data)["notification"]
    assert (len(data) <= W.MAX_PLAINTEXT, n["navigate"], n["title"], n["body"][-2:]) == (
        True, "https://drop.example.com/#/item/x", "Phone", "é…")


def test_payload_cuts_the_title_after_the_body():
    notice = push.Notice(title="T" * 5000, body="b" * 100, path="/#/", tag="x",
                         ttl=60, urgency="high")
    data = push.payload(notice, "https://drop.example.com")
    n = json.loads(data)["notification"]
    assert (len(data) <= W.MAX_PLAINTEXT, n["body"], n["title"][-2:]) == (True, "", "T…")


def test_devices_list_says_which_have_push(app, client, phone, machine):
    _subscribe(phone)
    with _device_client(app, client, "Laptop browser", "browser") as other:
        other.get("/api/v1/push")
    rows = client.get("/api/v1/devices").json()["devices"]
    assert {d["name"]: d["push"] for d in rows} == {
        "Phone": True, "Laptop browser": False, "lark-dev": False}


# --- fix round 1: removed devices, and device.updated when `push` changes ---------------------


def _adopted(app, machine):
    return TestClient(app, headers={"Origin": "https://drop.test",
                                    "X-Drop-Device": machine.device["id"]})


def _updates(conn, since):
    return [r[0] for r in conn.execute(
        "SELECT device_id FROM events WHERE type = 'device.updated' AND seq > ? ORDER BY seq",
        (since,))]


def _last(conn):
    return conn.execute("SELECT coalesce(max(seq), 0) FROM events").fetchone()[0]


def test_revoking_deletes_subscriptions(app, client, conn, machine):
    with _adopted(app, machine) as adopted:
        _subscribe(adopted)
    assert client.delete(f"/api/v1/devices/{machine.device['id']}").status_code == 204
    assert _count(conn) == 0


def test_replaced_machine_loses_old_subscriptions(app, conn, machine):
    from drop.common.timeutil import now_utc
    from drop.server import enrollment

    with _adopted(app, machine) as adopted:
        _subscribe(adopted)
    code = enrollment.mint_code(conn, now_utc()).code
    enrollment.redeem_code(conn, code, "lark-dev", "linux", now_utc(), replace=True)
    assert _count(conn) == 0


def test_subscribe_refuses_a_revoked_device(app, client, conn, machine):
    with _adopted(app, machine) as adopted:
        adopted.get("/api/v1/push")
        client.delete(f"/api/v1/devices/{machine.device['id']}")
        r = adopted.put("/api/v1/push/subscription", json=Sub().body())
    with pytest.raises(push.ApiError) as e:  # and below the route too
        push.subscribe(conn, machine.device["id"], FCM + "x", Sub().body()["keys"]["p256dh"],
                       W.b64u(os.urandom(16)), push.now_utc())
    assert (r.status_code, e.value.status, _count(conn)) == (428, 428, 0)


def test_subscribe_refuses_the_connector(conn, connector):
    with pytest.raises(push.ApiError) as e:
        push.subscribe(conn, connector.connector["id"], FCM + "x",
                       Sub().body()["keys"]["p256dh"], W.b64u(os.urandom(16)), push.now_utc())
    assert (e.value.status, _count(conn)) == (428, 0)


def test_a_revoked_device_has_no_push(phone, conn):
    _subscribe(phone)
    conn.execute("UPDATE devices SET revoked_at = '2026-12-15T00:00:00Z'"
                 " WHERE id = ?", (phone.headers["X-Drop-Device"],))
    assert push.has_subscription(conn, phone.headers["X-Drop-Device"]) is False


def test_subscribing_emits_one_device_updated(phone, conn):
    phone.get("/api/v1/push")
    before = _last(conn)
    _subscribe(phone)
    middle = _last(conn)
    _subscribe(phone)
    assert (_updates(conn, before), _updates(conn, middle)) == (
        [phone.headers["X-Drop-Device"]], [])


def test_losing_the_last_subscription_emits_device_updated(phone, conn, stub):
    me = phone.headers["X-Drop-Device"]
    first, second = _subscribe(phone), _subscribe(phone)
    before = _last(conn)
    phone.post("/api/v1/push/unsubscribe", json={"endpoint": first.endpoint})
    middle = _last(conn)
    stub.status[second.endpoint] = 410
    phone.post("/api/v1/push/test", json={})
    # the first unsubscribe leaves one subscription: nothing; the 410 takes the last one
    assert (_updates(conn, before), _updates(conn, middle)) == ([me], [me])


# --- review fix: `.invalid` push hosts only outside production ------------------------------

INVALID = "https://push.example.invalid/x"


def _app_in(env, access_settings, access_keys):
    from dataclasses import replace

    from drop.server.app_web import build_web_app

    app = build_web_app(replace(access_settings, env=env), fetch_jwks=lambda: access_keys.jwks)
    stub = Stub()
    app.state.push_transport = stub.transport
    jwt = access_keys.make_token(aud="AUD", iss="https://team.cloudflareaccess.com",
                                 email="owner@example.com")
    owner = TestClient(app, headers={"Origin": "https://drop.test",
                                     "Cf-Access-Jwt-Assertion": jwt})  # no lifespan: no tasks
    device = owner.post("/api/v1/devices", json={"name": "Phone", "kind": "phone"}).json()["id"]
    owner.headers["X-Drop-Device"] = device
    owner.get("/api/v1/push")
    return owner, stub, device


def test_invalid_suffix_refused_in_prod(access_settings, access_keys, conn):
    owner, stub, device = _app_in("prod", access_settings, access_keys)
    r = owner.put("/api/v1/push/subscription", json=Sub(INVALID).body())
    assert (r.status_code, r.json()["error"]["code"], _count(conn)) == (422, "not_push_service", 0)
    # a row written by hand (or before this rule) is never posted to in prod
    keys = Sub(INVALID).body()["keys"]
    conn.execute("INSERT INTO push_subscriptions (id, device_id, endpoint, p256dh, auth,"
                 " created_at) VALUES ('S1', ?, ?, ?, ?, '2026-12-15T00:00:00Z')",
                 (device, INVALID, keys["p256dh"], keys["auth"]))
    sent = owner.post("/api/v1/push/test", json={}).json()
    assert (stub.posts, sent["sent"]) == ([], 0)
    assert push.endpoint_problem(INVALID) is not None
    assert push.endpoint_problem(INVALID, allow_test_hosts=True) is None


@pytest.mark.parametrize("env", ["dev", "test"])
def test_invalid_suffix_accepted_outside_prod(access_settings, access_keys, conn, env):
    owner, stub, _ = _app_in(env, access_settings, access_keys)
    r = owner.put("/api/v1/push/subscription", json=Sub(INVALID).body())
    sent = owner.post("/api/v1/push/test", json={}).json()
    assert (r.status_code, _count(conn), [u for u, _ in stub.posts], sent["sent"]) == (
        200, 1, [INVALID], 1)


# --- notification choices (M6) -------------------------------------------------------------


def test_get_push_reports_prefs(client, phone, conn):
    # Without a device both are on; a device reads its own row.
    assert {k: client.get("/api/v1/push").json()[k] for k in ("arrivals", "problems")} == {
        "arrivals": True, "problems": True}
    with db.tx(conn):
        conn.execute("UPDATE devices SET push_problems = 0 WHERE id = ?",
                     (phone.headers["X-Drop-Device"],))
    got = phone.get("/api/v1/push").json()
    assert (got["arrivals"], got["problems"]) == (True, False)


def test_put_prefs_partial_update(phone, conn, caplog):
    caplog.set_level("INFO", logger="drop")
    me = phone.headers["X-Drop-Device"]
    seq = conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
    r = phone.put("/api/v1/push/prefs", json={"arrivals": False})
    assert (r.status_code, r.json()) == (200, {"arrivals": False, "problems": True})
    r = phone.put("/api/v1/push/prefs", json={"problems": False})
    assert r.json() == {"arrivals": False, "problems": False}
    r = phone.put("/api/v1/push/prefs", json={"arrivals": True, "problems": True})
    assert r.json() == {"arrivals": True, "problems": True}
    row = conn.execute("SELECT push_arrivals, push_problems FROM devices WHERE id = ?",
                       (me,)).fetchone()
    assert tuple(row) == (1, 1)
    # No event, and the log names the device and the two choices only.
    assert conn.execute("SELECT count(*) FROM events WHERE seq > ?", (seq,)).fetchone()[0] == 0
    assert f"push prefs: device={me} arrivals=0 problems=1" in caplog.text


@pytest.mark.parametrize("body", [{}, {"arrivals": 1}, {"x": True}, {"arrivals": None},
                                  {"arrivals": True, "x": True}, {"problems": "false"}])
def test_put_prefs_bad_422(phone, conn, body):
    me = phone.headers["X-Drop-Device"]
    r = phone.put("/api/v1/push/prefs", json=body)
    assert (r.status_code, r.json()["error"]) == (422, {
        "code": "bad_prefs", "message": "Send arrivals, problems or both, each true or false."})
    row = conn.execute("SELECT push_arrivals, push_problems FROM devices WHERE id = ?",
                       (me,)).fetchone()
    assert tuple(row) == (1, 1)


def test_put_prefs_bad_422_on_a_body_that_is_no_object(phone):
    r = phone.put("/api/v1/push/prefs", json=[{"arrivals": True}])
    assert r.status_code == 422


def test_put_prefs_needs_device_428(client):
    r = client.put("/api/v1/push/prefs", json={"arrivals": False})
    assert (r.status_code, r.json()["error"]["code"]) == (428, "device_required")


def test_put_prefs_requires_owner(access_client):
    r = access_client.put("/api/v1/push/prefs", json={"arrivals": False})
    assert (r.status_code, r.json()["error"]["code"]) == (401, "signed_out")
