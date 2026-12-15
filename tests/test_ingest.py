"""`POST /api/v1/ingest`, the iPhone Shortcut's one route (M4 Task 2): the order of its checks
(the service-token JWT before the database, then the Client ID and the bearer token, and no byte
of the body before both), what a body may look like, and what it can never do."""

import asyncio
import hashlib
import json
import logging
import os
import re
from dataclasses import replace

import pytest
from fastapi.routing import iter_route_contexts
from starlette.testclient import TestClient

from drop.server import db, shortcut
from drop.server.app_web import build_web_app

ISS = "https://team.cloudflareaccess.com"
CLIENT_ID = "0123456789abcdef.access"
SECRET = "Secret-value_0123456789abcdef"
SERVICE = {"aud": "AUD", "iss": ISS, "common_name": CLIENT_ID, "sub": "", "type": "app"}
OWNER = {"aud": "AUD", "iss": ISS, "email": "owner@example.com"}
CAP_MESSAGE = "This is over 99 MB, too large for the Shortcut. Send it from the Drop app."
BIDI = chr(0x202E)


@pytest.fixture
def owner(access_keys):
    return {"Cf-Access-Jwt-Assertion": access_keys.make_token(**OWNER)}


@pytest.fixture
def token(access_client, owner):
    """A live Shortcut token, with the Cloudflare values saved."""
    r = access_client.post("/api/v1/shortcut/token", json={}, headers=owner)
    assert r.status_code == 201, r.text
    saved = access_client.put("/api/v1/shortcut/cloudflare", headers=owner,
                              json={"client_id": CLIENT_ID, "client_secret": SECRET})
    assert saved.status_code == 200, saved.text
    return r.json()["token"]


def _headers(access_keys, token, **claims):
    return {"Cf-Access-Jwt-Assertion": access_keys.make_token(**{**SERVICE, **claims}),
            "Authorization": f"Bearer {token}"}


@pytest.fixture
def phone(access_client, access_keys, token):
    """The Shortcut as the Shortcuts app is: no Origin, no browser headers."""
    c = TestClient(access_client.app)  # no `with`: the app's lifespan already runs
    c.headers.update(_headers(access_keys, token))
    return c


def _count(conn, table):
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def _tmp_files(settings):
    tmp = settings.data_dir / "blobs" / "tmp"
    return sorted(os.listdir(tmp)) if tmp.exists() else []


def _nothing_stored(conn, settings):
    return (_count(conn, "uploads"), _count(conn, "items"), _count(conn, "blobs"),
            _tmp_files(settings)) == (0, 0, 0, [])


def _code(r):
    return r.status_code, r.json()["error"]["code"]


def _entry(conn, item_id):
    return conn.execute("SELECT rel_path, mime, size, blob_sha256 FROM item_entries"
                        " WHERE item_id = ?", (item_id,)).fetchone()


def _asgi(app, headers, messages=(), *, query=b""):
    """Calls the app directly with a `receive` that counts its calls: (status, body, reads)."""
    pending = list(messages)
    reads, sent = [], []

    async def receive():
        reads.append(1)
        return pending.pop(0) if pending else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "https", "path": "/api/v1/ingest", "raw_path": b"/api/v1/ingest",
        "root_path": "", "query_string": query, "client": ("127.0.0.1", 50000),
        "server": ("drop.test", 443),
        "headers": [(k.lower().encode("latin-1"), v.encode("latin-1"))
                    for k, v in headers.items()],
    }
    asyncio.run(app(scope, receive, send))
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return status, json.loads(body), len(reads)


# --- What a request may carry ----------------------------------------------------------------


def test_photo_bytes_stored_exactly(phone, access_client, owner, conn):
    data = os.urandom(300_000)
    r = phone.post("/api/v1/ingest?name=photo.jpg", content=data,
                   headers={"Content-Type": "image/jpeg"})
    item = r.json()["item"]
    got = access_client.get(f"/api/v1/items/{item['id']}/files/0", headers=owner)
    assert (r.status_code, set(item), item["kind"]) == (201, {"id", "kind", "created_at"}, "file")
    assert hashlib.sha256(got.content).hexdigest() == hashlib.sha256(data).hexdigest()


def test_item_sender_is_iphone_shortcut_and_origin_shortcut(phone, conn):
    item = phone.post("/api/v1/ingest", json={"text": "hello"}).json()["item"]
    row = conn.execute("SELECT i.origin, d.name, d.kind FROM items i JOIN devices d"
                       " ON d.id = i.sender_device_id WHERE i.id = ?", (item["id"],)).fetchone()
    assert tuple(row) == ("shortcut", "iPhone Shortcut", "shortcut")


def test_text_body_makes_text_item(phone, conn):
    r = phone.post("/api/v1/ingest", json={"text": "Buy milk"})
    body = conn.execute("SELECT kind, body_text FROM items").fetchone()
    assert (r.status_code, r.json()["item"]["kind"], tuple(body)) == (
        201, "text", ("text", "Buy milk"))


def test_url_text_makes_link_item(phone):
    r = phone.post("/api/v1/ingest", json={"text": "https://example.com/a?b=c"})
    assert (r.status_code, r.json()["item"]["kind"]) == (201, "link")


def test_json_with_charset_is_text(phone):
    r = phone.post("/api/v1/ingest", content=json.dumps({"text": "hi"}).encode(),
                   headers={"Content-Type": "application/json; charset=utf-8"})
    assert (r.status_code, r.json()["item"]["kind"]) == (201, "text")


def test_name_query_non_ascii(phone, conn):
    r = phone.post("/api/v1/ingest?name=%C3%A9t%C3%A9.heic", content=b"heic",
                   headers={"Content-Type": "image/heic"})
    assert tuple(_entry(conn, r.json()["item"]["id"]))[:2] == ("été.heic",
                                                                "image/heic")


# final fix wave F4: `?name=` is percent-decoded only, and only from UTF-8
@pytest.mark.parametrize(("query", "stored"), [
    ("a+b.jpg", "a+b.jpg"),
    ("C%2B%2B%20notes.jpg", "C++ notes.jpg"),
    ("a%20b+c.jpg", "a b+c.jpg"),
])
def test_name_is_percent_decoded_only(phone, conn, query, stored):
    r = phone.post(f"/api/v1/ingest?name={query}", content=b"jpeg",
                   headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 201, r.text
    assert _entry(conn, r.json()["item"]["id"])[0] == stored


@pytest.mark.parametrize("query", ["name=%FF.jpg", "name=%C3.jpg", "name=a%ED%A0%80.jpg",
                                   "name=x.jpg&name=%FF"])
def test_name_not_utf8_refused(phone, conn, settings, query):
    r = phone.post(f"/api/v1/ingest?{query}", content=b"data",
                   headers={"Content-Type": "image/jpeg"})
    assert _code(r) == (422, "bad_name") and _nothing_stored(conn, settings)


def test_other_query_keys_do_not_count_as_name(phone, conn):
    r = phone.post("/api/v1/ingest?names=a.txt&xname=b.txt&name=c.txt&other=%FF",
                   content=b"c", headers={"Content-Type": "text/plain"})
    assert (r.status_code, _entry(conn, r.json()["item"]["id"])[0]) == (201, "c.txt")


def test_missing_name_gets_default_with_extension(phone, conn):
    r = phone.post("/api/v1/ingest", content=b"jpeg", headers={"Content-Type": "image/jpeg"})
    path, mime, _, _ = _entry(conn, r.json()["item"]["id"])
    assert re.fullmatch(r"shared-\d{8}-\d{6}\.jpg", path) and mime == "image/jpeg"


def test_empty_name_counts_as_none(phone, conn):
    r = phone.post("/api/v1/ingest?name=", content=b"png", headers={"Content-Type": "image/png"})
    assert re.fullmatch(r"shared-\d{8}-\d{6}\.png", _entry(conn, r.json()["item"]["id"])[0])


@pytest.mark.parametrize("ctype", [None, "application/octet-stream", "not a type", ""])
def test_odd_or_missing_content_type_guesses_from_name(phone, conn, ctype):
    headers = {} if ctype is None else {"Content-Type": ctype}
    r = phone.post("/api/v1/ingest?name=scan.pdf", content=b"%PDF-1.7", headers=headers)
    assert tuple(_entry(conn, r.json()["item"]["id"]))[:3] == ("scan.pdf", "application/pdf", 8)


def test_no_name_and_no_type_is_octet_stream(phone, conn):
    r = phone.post("/api/v1/ingest", content=b"?", headers={"Content-Type": ""})
    path, mime, _, _ = _entry(conn, r.json()["item"]["id"])
    assert re.fullmatch(r"shared-\d{8}-\d{6}", path) and mime == "application/octet-stream"


def test_empty_file_is_stored(phone, conn):
    r = phone.post("/api/v1/ingest?name=empty.txt", content=b"",
                   headers={"Content-Type": "text/plain"})
    assert (r.status_code, _entry(conn, r.json()["item"]["id"])[2]) == (201, 0)


@pytest.mark.parametrize("name", ["a/b", "..", f"x{BIDI}gpj.exe", "/etc", "a\\b", "x\x00y"])
def test_bad_name_refused(phone, conn, settings, name):
    r = phone.post("/api/v1/ingest", params={"name": name}, content=b"data",
                   headers={"Content-Type": "image/jpeg"})
    assert _code(r) == (422, "bad_name") and _nothing_stored(conn, settings)


def test_two_names_refused(phone, conn, settings):
    r = phone.post("/api/v1/ingest?name=a.txt&name=b.txt", content=b"data")
    assert _code(r) == (422, "bad_name") and _nothing_stored(conn, settings)


# --- What it refuses -------------------------------------------------------------------------


def test_without_content_length_streams_and_caps(phone, conn, settings, monkeypatch):
    monkeypatch.setattr(shortcut, "INGEST_MAX_BYTES", 1000)

    def body():
        for _ in range(3):
            yield b"x" * 600

    r = phone.post("/api/v1/ingest?name=big.bin", content=body())
    assert "content-length" not in {k.lower() for k in r.request.headers}
    assert (_code(r), r.json()["error"]["message"]) == ((413, "too_large"), CAP_MESSAGE)
    assert _nothing_stored(conn, settings)


def test_without_content_length_under_cap_is_stored(phone, conn, settings, monkeypatch):
    monkeypatch.setattr(shortcut, "INGEST_MAX_BYTES", 1000)

    def body():
        yield b"y" * 500
        yield b"y" * 500

    r = phone.post("/api/v1/ingest?name=fits.bin", content=body())
    assert ((r.status_code, _entry(conn, r.json()["item"]["id"])[2]) == (201, 1000)
            and (_count(conn, "uploads"), _tmp_files(settings)) == (0, []))


def test_content_length_over_cap_refused_unread(access_client, access_keys, token, conn,
                                                settings):
    headers = {**_headers(access_keys, token), "Content-Length": str(99_000_001),
               "Content-Type": "image/jpeg"}
    status, body, reads = _asgi(access_client.app, headers)
    assert ((status, body["error"]["code"], body["error"]["message"], reads)
            == (413, "too_large", CAP_MESSAGE, 0)) and _nothing_stored(conn, settings)


def test_short_body_is_incomplete(access_client, access_keys, token, conn, settings):
    headers = {**_headers(access_keys, token), "Content-Length": "100"}
    status, body, _ = _asgi(access_client.app, headers,
                            [{"type": "http.request", "body": b"x" * 50, "more_body": False}])
    assert (status, body["error"]["code"]) == (400, "incomplete")
    assert _nothing_stored(conn, settings)


def test_longer_body_than_declared_is_incomplete(access_client, access_keys, token, conn,
                                                 settings):
    headers = {**_headers(access_keys, token), "Content-Length": "10"}
    status, body, _ = _asgi(access_client.app, headers,
                            [{"type": "http.request", "body": b"x" * 50, "more_body": False}])
    assert (status, body["error"]["code"]) == (400, "incomplete")
    assert _nothing_stored(conn, settings)


def test_client_disconnect_stores_nothing(access_client, access_keys, token, conn, settings):
    headers = _headers(access_keys, token)  # no Content-Length: the cap is reserved
    status, body, _ = _asgi(access_client.app, headers,
                            [{"type": "http.request", "body": b"x" * 50, "more_body": True}])
    assert (status, body["error"]["code"]) == (400, "incomplete")
    assert _nothing_stored(conn, settings)


@pytest.mark.parametrize("declared", [True, False])
def test_quota_refused(access_settings, access_keys, token, conn, settings, declared):
    app = build_web_app(replace(access_settings, quota_bytes=10),
                        fetch_jwks=lambda: access_keys.jwks)
    c = TestClient(app, headers=_headers(access_keys, token))
    r = c.post("/api/v1/ingest?name=a.bin",
               content=b"x" * 100 if declared else iter([b"x" * 100]))
    assert _code(r) == (507, "quota_exceeded") and _nothing_stored(conn, settings)


def test_owner_login_jwt_refused(access_client, access_keys, token, conn):
    # The CSRF case: another site posts from the owner's browser, so Cloudflare forwards the
    # owner's login JWT. Even with the token (and a common_name) it is refused.
    for claims in (OWNER, {**SERVICE, "email": "owner@example.com"}):
        r = access_client.post("/api/v1/ingest", json={"text": "x"}, headers={
            "Cf-Access-Jwt-Assertion": access_keys.make_token(**claims),
            "Authorization": f"Bearer {token}"})
        assert _code(r) == (401, "signed_out")
    assert _count(conn, "items") == 0


def test_service_jwt_with_other_client_id_refused(phone, access_keys, token, conn):
    for name in ("fedcba9876543210.access", CLIENT_ID.upper(), CLIENT_ID + " ", ""):
        r = phone.post("/api/v1/ingest", json={"text": "x"},
                       headers=_headers(access_keys, token, common_name=name))
        assert _code(r) == (401, "signed_out"), name
    assert _count(conn, "items") == 0


@pytest.mark.parametrize("claims", [
    {"aud": "OTHER"}, {"iss": "https://evil.cloudflareaccess.com"},
    {"exp": 1}, {"common_name": None},
])
def test_bad_service_jwt_refused(phone, access_keys, token, claims):
    r = phone.post("/api/v1/ingest", json={"text": "x"},
                   headers=_headers(access_keys, token, **claims))
    assert _code(r) == (401, "signed_out")


def test_no_client_id_saved_refuses_all(phone, access_client, owner, conn):
    access_client.delete("/api/v1/shortcut/cloudflare", headers=owner)
    r = phone.post("/api/v1/ingest", json={"text": "x"})
    assert _code(r) == (401, "signed_out") and _count(conn, "items") == 0


@pytest.mark.parametrize("auth", [
    "Bearer drops_" + "A" * 43, "Bearer dropc_" + "A" * 43, "Bearer", "", "Basic xyz",
])
def test_valid_jwt_wrong_token_refused(phone, access_keys, conn, auth):
    headers = {"Cf-Access-Jwt-Assertion": access_keys.make_token(**SERVICE)}
    if auth:
        headers["Authorization"] = auth
    c = TestClient(phone.app, headers=headers)
    r = c.post("/api/v1/ingest", json={"text": "x"})
    assert _code(r) == (401, "bad_token") and r.json()["error"]["message"] == (
        "The Shortcut's Drop token is not valid. Create a new one in Drop's Settings.")
    assert _count(conn, "items") == 0


@pytest.mark.parametrize("payload", [
    {"text": "hi", "deliver": {"to": "X", "mode": "notify"}}, {"text": "hi", "pin": True},
    {"text": "hi", "kind": "text"}, {"text": "hi", "title": "t"}, ["hi"], "hi", {},
])
def test_deliver_or_pin_key_refused(phone, conn, payload):
    r = phone.post("/api/v1/ingest", json=payload)
    assert _code(r) == (422, "bad_body") and _count(conn, "items") == 0


@pytest.mark.parametrize("raw", [b"{", b"\xff\xfe", b"[" * 100_000, b'{"text": NaN}'])
def test_unparsable_json_is_bad_body(phone, conn, raw):
    r = phone.post("/api/v1/ingest", content=raw, headers={"Content-Type": "application/json"})
    assert _code(r) == (422, "bad_body") and _count(conn, "items") == 0


def test_ingest_creates_no_delivery(phone, access_client, owner, conn):
    target = access_client.post("/api/v1/devices", headers=owner,
                                json={"name": "Phone", "kind": "phone"}).json()["id"]
    before = _count(conn, "deliveries")
    phone.post(f"/api/v1/ingest?to={target}", json={"text": "hi"})
    phone.post(f"/api/v1/ingest?to={target}&name=a.txt", content=b"a")
    rows = conn.execute("SELECT target_device_id, pinned_at FROM items").fetchall()
    assert (_count(conn, "deliveries"), [tuple(r) for r in rows]) == (before, [(None, None)] * 2)


def _walk(routes, prefix=""):
    for context in iter_route_contexts(routes):
        path, route = prefix + context.path, context.route
        if hasattr(route, "routes"):
            yield from _walk(route.routes, path)
        else:
            yield path, sorted(getattr(route, "methods", None) or ["GET"])


def test_service_jwt_refused_on_every_owner_route(access_client, access_keys, token):
    walked = list(_walk(access_client.app.routes))
    headers = _headers(access_keys, token)
    let_in = []
    for path, methods in walked:
        if not path.startswith("/api/"):
            continue
        url = re.sub(r"\{[^}]+\}", "X", path)
        for method in methods:
            if method in ("HEAD", "OPTIONS"):
                continue
            r = access_client.request(method, url, json={}, headers=headers)
            if _code(r) != (401, "signed_out"):
                let_in.append((method, path))
    assert let_in == [("POST", "/api/v1/ingest")]


def test_cross_site_fetch_refused(phone, conn):
    r = phone.post("/api/v1/ingest", json={"text": "x"},
                   headers={"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"})
    assert _code(r) == (403, "cross_site") and _count(conn, "items") == 0


def test_logs_carry_no_name_or_text(phone, access_keys, token, caplog):
    caplog.set_level(logging.DEBUG, logger="drop")
    phone.post("/api/v1/ingest?name=secret-holiday.jpg", content=b"jpeg",
               headers={"Content-Type": "image/jpeg"})
    phone.post("/api/v1/ingest", json={"text": "my private words"})
    phone.post("/api/v1/ingest", json={"text": "x"},
               headers=_headers(access_keys, token, common_name="fedcba9876543210.access"))
    phone.post("/api/v1/ingest", json={"text": "x"}, headers={"Authorization": "Bearer nope"})
    logged = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("drop"))
    assert "ingest item=" in logged and "client_id_mismatch" in logged
    for secret in ("secret-holiday", "private words", token, CLIENT_ID, SECRET,
                   "fedcba9876543210", "nope"):
        assert secret not in logged, secret


# --- The order of the checks -----------------------------------------------------------------


def test_jwt_checked_before_database(access_client, access_keys, token, monkeypatch):
    def unusable(*_args):
        raise RuntimeError("database must not be touched")

    access_client.app.dependency_overrides[db.get_conn] = unusable
    monkeypatch.setattr(db, "connect", unusable)
    try:
        for jwt in ("", "garbage", access_keys.make_token(**OWNER),
                    access_keys.make_token(**{**SERVICE, "aud": "OTHER"})):
            r = access_client.post("/api/v1/ingest", json={"text": "x"},
                                   headers={"Cf-Access-Jwt-Assertion": jwt,
                                            "Authorization": f"Bearer {token}"})
            assert _code(r) == (401, "signed_out")
    finally:
        access_client.app.dependency_overrides.clear()


@pytest.mark.parametrize("ctype", ["application/json", "image/jpeg"])
def test_body_unread_until_both_checks_pass(access_client, access_keys, token, ctype):
    body = [{"type": "http.request", "body": b'{"text": "x"}', "more_body": False}]
    refusals = [
        ({"Cf-Access-Jwt-Assertion": access_keys.make_token(**OWNER),
          "Authorization": f"Bearer {token}"}, (401, "signed_out")),
        (_headers(access_keys, token, common_name="fedcba9876543210.access"),
         (401, "signed_out")),
        (_headers(access_keys, "drops_" + "B" * 43), (401, "bad_token")),
    ]
    for headers, expected in refusals:
        status, answer, reads = _asgi(access_client.app,
                                      {**headers, "Content-Type": ctype, "Content-Length": "13"},
                                      body)
        assert ((status, answer["error"]["code"]), reads) == (expected, 0)
    status, _, reads = _asgi(access_client.app, {**_headers(access_keys, token),
                                                 "Content-Type": ctype, "Content-Length": "13"},
                             body)
    assert (status, reads >= 1) == (201, True)


def test_token_compared_in_constant_time(phone, monkeypatch):
    calls = []
    real = shortcut.hmac.compare_digest

    def spy(a, b):
        calls.append(1)
        return real(a, b)

    monkeypatch.setattr(shortcut.hmac, "compare_digest", spy)
    assert phone.post("/api/v1/ingest", json={"text": "x"}).status_code == 201
    assert len(calls) >= 2  # the Client ID and the token's hash


def test_last_used_noted(phone, access_client, owner):
    phone.post("/api/v1/ingest", json={"text": "x"})
    status = access_client.get("/api/v1/shortcut", headers=owner).json()["shortcut"]
    assert status["enabled"] is True and isinstance(status["last_used_at"], str)
