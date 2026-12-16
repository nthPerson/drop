import re
from dataclasses import replace
from datetime import timedelta

import httpx
import pytest
from starlette.testclient import TestClient
from test_access import _walk

from drop.common.timeutil import from_iso, now_utc, to_iso
from drop.common.version import VERSION, parse_version
from drop.server import db, enrollment
from drop.server.app_tailnet import build_tailnet_app
from drop.server.blobs import BlobStore
from drop.server.config import Settings
from drop.server.events import Broker

WHEEL = "nth_drop-0.2.0-py3-none-any.whl"


def test_every_route_but_token_free_ones_requires_a_token(tailnet_app):
    exempt = {"/client/", "/client/{filename}", "/api/v1/enroll"}
    walked = list(_walk(tailnet_app.routes))
    paths = {path for path, _ in walked}
    assert exempt <= paths
    assert {"/api/v1/me", "/api/v1/devices", "/api/v1/items", "/api/v1/uploads",
            "/api/v1/events", "/api/v1/items/{item_id}/zip"} <= paths
    with TestClient(tailnet_app, base_url="http://127.0.0.1:8761") as client:
        for path, methods in walked:
            if path in exempt:
                continue
            assert path.startswith("/api/"), f"unexpected route {path}"
            url = re.sub(r"\{[^}]+\}", "X", path)
            for method in methods:
                if method in ("HEAD", "OPTIONS"):
                    continue
                r = client.request(method, url, json={})
                assert r.status_code == 401, (method, path, r.status_code)
                assert r.json()["error"]["code"] == "bad_token"


def test_dev_auth_does_not_open_the_tailnet(tclient, settings):
    assert settings.auth_mode == "dev"
    r = tclient.get("/api/v1/me")
    assert (r.status_code, r.json()["error"]["code"]) == (401, "bad_token")
    assert r.json()["error"]["message"] == "This machine's token is not valid. Enrol it again."


@pytest.mark.parametrize("value", ["drop_" + "A" * 43, "Basic abc", "Bearer", "Bearer drop_short",
                                   "bearer " + "drop_" + "A" * 43 + " x"])
def test_unknown_or_malformed_tokens_are_refused(conn, tclient, value):
    r = tclient.get("/api/v1/me", headers={"Authorization": value})
    assert (r.status_code, r.json()["error"]["code"]) == (401, "bad_token")


def test_an_unknown_well_formed_token_is_refused(conn, tclient):
    r = tclient.get("/api/v1/me", headers={"Authorization": "Bearer drop_" + "A" * 43})
    assert (r.status_code, r.json()["error"]["code"]) == (401, "bad_token")


def test_a_revoked_machine_token_is_refused(conn, tclient, machine):
    with db.tx(conn):
        conn.execute("UPDATE devices SET revoked_at = ? WHERE id = ?",
                     (to_iso(now_utc()), machine.device["id"]))
    r = tclient.get("/api/v1/me", headers={"Authorization": f"Bearer {machine.token}"})
    assert (r.status_code, r.json()["error"]["code"]) == (401, "bad_token")


def test_listeners_do_not_accept_each_others_credentials(access_client, access_keys, tclient,
                                                         machine):
    # W in Access mode: a device token alone is not a sign-in
    r = access_client.get("/api/v1/me", headers={"Authorization": f"Bearer {machine.token}"})
    assert (r.status_code, r.json()["error"]["code"]) == (401, "signed_out")
    # T: a valid Access JWT alone is not a device token
    jwt = access_keys.make_token(aud="AUD", iss="https://team.cloudflareaccess.com",
                                 email="owner@example.com")
    r = tclient.get("/api/v1/me", headers={"Cf-Access-Jwt-Assertion": jwt})
    assert (r.status_code, r.json()["error"]["code"]) == (401, "bad_token")


def test_x_drop_device_is_ignored(mclient, device):
    me = mclient.get("/api/v1/me", headers={"X-Drop-Device": device["id"]}).json()
    assert me["device"]["name"] == "lark-dev" and me["device"]["kind"] == "machine"


def test_me_names_the_machine_and_the_server(mclient, machine, settings):
    r = mclient.get("/api/v1/me")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "private, no-store"
    me = r.json()
    assert set(me) == {"device", "server"}
    assert me["device"] == machine.device
    server = me["server"]
    assert server["version"] == VERSION and server["min_client_version"] == "0.2.0"
    assert server["chunk_bytes"] == settings.chunk_bytes
    assert server["quota_bytes"] == settings.quota_bytes and server["used_bytes"] == 0


def test_me_server_carries_web_url(mclient, client, settings):
    """Both listeners' `/me` carry the public origin exactly as configured: the tray and the
    toasts open the feed with it."""
    assert mclient.get("/api/v1/me").json()["server"]["web_url"] == settings.public_origin
    assert client.get("/api/v1/me").json()["server"]["web_url"] == settings.public_origin


def test_devices_lists_every_live_device(mclient, machine, device):
    devices = mclient.get("/api/v1/devices").json()["devices"]
    assert {d["name"] for d in devices} == {"lark-dev", device["name"]}
    lark = next(d for d in devices if d["name"] == "lark-dev")
    assert lark["kind"] == "machine" and lark["platform"] == "linux"
    assert lark["last_seen_at"] is not None


@pytest.mark.parametrize("path", ["/", "/healthz", "/readyz", "/index.html", "/api/v1/nothing"])
def test_everything_else_is_404(mclient, path):
    assert mclient.get(path).status_code == 404


def test_web_only_routes_are_not_on_the_tailnet(mclient):
    assert mclient.post("/api/v1/enroll-codes", json={}).status_code == 404
    assert mclient.post("/api/v1/devices", json={"name": "x", "kind": "browser"}).status_code \
        == 405


@pytest.mark.parametrize("headers,status", [
    ([("Tailscale-User-Login", "someone@example.org")], 403),
    ([("Tailscale-User-Login", "Owner@Example.com")], 200),
    ([], 200),
    ([("Tailscale-User-Login", "owner@example.com"), ("Tailscale-User-Login", "owner@example.com")], 403)])
def test_tailscale_identity_header(mclient, headers, status):
    r = mclient.get("/api/v1/me", headers=httpx.Headers(headers))
    assert r.status_code == status
    if status == 403:
        assert r.json()["error"]["code"] == "wrong_user"


def test_wrong_tailscale_user_is_refused_before_anything_else(tclient):
    r = tclient.post("/api/v1/enroll", content=b"x", headers={
        "Tailscale-User-Login": "someone@example.org", "Origin": "https://drop.example.com",
        "Drop-Client-Version": "0.0.1", "Content-Type": "text/plain"})
    assert (r.status_code, r.json()["error"]["code"]) == (403, "wrong_user")
    r = tclient.get("/client/", headers={"Tailscale-User-Login": "someone@example.org"})
    assert (r.status_code, r.json()["error"]["code"]) == (403, "wrong_user")


@pytest.mark.parametrize("header", ["Origin", "Sec-Fetch-Site"])
def test_browser_requests_are_refused(mclient, header):
    r = mclient.get("/api/v1/me", headers={header: "https://drop.example.com"})
    assert (r.status_code, r.json()["error"]["code"]) == (403, "browser_refused")


@pytest.mark.parametrize("version", ["0.1.9", "garbage", "0.2"])
def test_old_clients_are_refused(mclient, version):
    r = mclient.get("/api/v1/me", headers={"Drop-Client-Version": version})
    assert r.status_code == 426
    assert r.json()["error"]["code"] == "client_too_old" and r.json()["error"]["min_version"] == "0.2.0"


@pytest.mark.parametrize("version", ["0.2.0", "0.2.1", "0.10.0", "1.0.0"])
def test_current_and_newer_clients_are_accepted(mclient, version):
    assert mclient.get("/api/v1/me", headers={"Drop-Client-Version": version}).status_code == 200


def test_mutations_must_be_json(mclient):
    r = mclient.post("/api/v1/items", content=b"kind=text",
                     headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert (r.status_code, r.json()["error"]["code"]) == (415, "bad_content_type")


@pytest.mark.parametrize("raw,want", [("0.2.0", (0, 2, 0)), ("10.20.30", (10, 20, 30)),
                                      ("0.2", None), ("0.2.0.1", None), ("v0.2.0", None),
                                      ("0.2.0-rc1", None), ("", None), ("a.b.c", None),
                                      ("٠.٢.٠", None)])
def test_parse_version(raw, want):
    assert parse_version(raw) == want


def test_enroll_over_tailnet_then_use_the_token(conn, tclient):
    code = enrollment.mint_code(conn, now_utc()).code
    r = tclient.post("/api/v1/enroll", json={"code": code, "name": "Lark-Dev", "platform": "linux"})
    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"device", "token", "replaced", "server"}
    assert body["device"]["name"] == "lark-dev" and body["device"]["kind"] == "machine"
    assert body["replaced"] is False
    assert body["server"] == {"version": VERSION, "min_client_version": "0.2.0"}
    assert enrollment.TOKEN_SHAPE.fullmatch(body["token"])
    me = tclient.get("/api/v1/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.status_code == 200 and me.json()["device"] == body["device"]


def test_enroll_again_replaces_the_token(conn, tclient, machine):
    code = enrollment.mint_code(conn, now_utc()).code
    r = tclient.post("/api/v1/enroll", json={"code": code, "name": "lark-dev", "platform": "linux",
                                             "replace": True})
    assert r.status_code == 201 and r.json()["replaced"] is True
    assert r.json()["device"]["id"] == machine.device["id"]
    old = tclient.get("/api/v1/me", headers={"Authorization": f"Bearer {machine.token}"})
    assert old.status_code == 401


@pytest.mark.parametrize("body,status,code", [
    ({"code": "00000-00000", "name": "x", "platform": "linux"}, 403, "bad_code"),
    ({"code": "GOOD", "name": "-bad-", "platform": "linux"}, 422, "bad_name"),
    ({"code": "GOOD", "name": "phone", "platform": "linux"}, 409, "name_taken"),
    ({"code": "GOOD", "name": "x", "platform": ["linux"]}, 422, "bad_platform"),
    ({"code": "GOOD", "name": "x"}, 422, "bad_platform"),
])
def test_enroll_refusals(conn, tclient, client, body, status, code):
    assert client.post("/api/v1/devices", json={"name": "phone", "kind": "phone"}).status_code == 201
    good = enrollment.mint_code(conn, now_utc()).code
    body = {k: good if v == "GOOD" else v for k, v in body.items()}
    r = tclient.post("/api/v1/enroll", json=body)
    assert (r.status_code, r.json()["error"]["code"]) == (status, code)
    if code != "bad_code":  # the code is still good
        r = tclient.post("/api/v1/enroll", json={"code": good, "name": "y", "platform": "linux"})
        assert r.status_code == 201


@pytest.mark.parametrize("body", [[], "code", 1])
def test_enroll_body_must_be_an_object(conn, tclient, body):
    r = tclient.post("/api/v1/enroll", json=body)
    assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_request")


def test_enroll_failures_are_rate_limited(conn, tclient):
    for _ in range(10):
        assert tclient.post("/api/v1/enroll", json={"code": "00000-00000", "name": "x",
                            "platform": "linux"}).status_code == 403
    good = enrollment.mint_code(conn, now_utc()).code
    r = tclient.post("/api/v1/enroll", json={"code": good, "name": "x", "platform": "linux"})
    assert (r.status_code, r.json()["error"]["code"]) == (429, "too_many_attempts")


def test_enroll_logs_carry_no_secrets(conn, tclient, caplog):
    code = enrollment.mint_code(conn, now_utc()).code
    with caplog.at_level("DEBUG"):
        r = tclient.post("/api/v1/enroll",
                         json={"code": code, "name": "secret-name", "platform": "linux"})
        tclient.get("/api/v1/me", headers={"Authorization": f"Bearer {r.json()['token']}",
                                            "Tailscale-User-Login": "owner@example.com"})
        tclient.get("/api/v1/me", headers={"Authorization": "Bearer drop_" + "B" * 43})
    text = caplog.text
    for secret in (code, code.replace("-", ""), "secret-name", r.json()["token"],
                   "owner@example.com", "drop_" + "B" * 43):
        assert secret not in text


def test_malformed_token_never_touches_the_database(tclient, monkeypatch):
    def unusable_conn():
        raise RuntimeError("database must not be touched")

    def unusable_connect(*_args):
        raise RuntimeError("database must not be touched")

    tclient.app.dependency_overrides[db.get_conn] = unusable_conn
    monkeypatch.setattr(db, "connect", unusable_connect)
    for headers in ({}, {"Authorization": "Bearer garbage"}, {"Authorization": "drop_" + "A" * 43}):
        r = tclient.get("/api/v1/me", headers=headers)
        assert (r.status_code, r.json()["error"]["code"]) == (401, "bad_token")
        r = tclient.get("/api/v1/items", headers=headers)
        assert (r.status_code, r.json()["error"]["code"]) == (401, "bad_token")


def test_cli_item_reaches_the_web_feed(mclient, client, app):
    gen = app.state.broker.generation
    item = mclient.post("/api/v1/items", json={"kind": "text", "text": "from cli"}).json()
    assert item["origin"] == "cli" and item["sender"]["name"] == "lark-dev"
    assert client.get("/api/v1/items").json()["items"][0]["id"] == item["id"]
    assert app.state.broker.generation > gen


def test_file_upload_and_download_over_tailnet(mclient, client, upload_bytes):
    sha = upload_bytes(mclient, b"hello tailnet")
    item = mclient.post("/api/v1/items", json={
        "kind": "file", "entries": [{"path": "a.txt", "sha256": sha, "size": 13}]}).json()
    assert item["origin"] == "cli"
    r = mclient.get(f"/api/v1/items/{item['id']}/files/0")
    assert r.status_code == 200 and r.content == b"hello tailnet"
    assert client.get(f"/api/v1/items/{item['id']}/files/0").content == b"hello tailnet"


def test_last_seen_is_written_at_most_once_a_minute(mclient, machine, conn):
    def last_seen():
        return conn.execute("SELECT last_seen_at FROM devices WHERE id = ?",
                            (machine.device["id"],)).fetchone()[0]

    assert last_seen() is None
    assert mclient.get("/api/v1/me").status_code == 200
    first = last_seen()
    assert first is not None and abs((from_iso(first) - now_utc()).total_seconds()) < 5
    assert mclient.get("/api/v1/me").status_code == 200
    assert last_seen() == first
    stale = to_iso(from_iso(first) - timedelta(seconds=61))
    with db.tx(conn):
        conn.execute("UPDATE devices SET last_seen_at = ? WHERE id = ?",
                     (stale, machine.device["id"]))
    assert mclient.get("/api/v1/me").status_code == 200
    third = last_seen()
    assert third != stale and abs((from_iso(third) - now_utc()).total_seconds()) < 5


def test_client_index_and_wheel(tailnet_settings, tmp_path):
    client_dir = tmp_path / "client"
    client_dir.mkdir()
    (client_dir / WHEEL).write_bytes(b"wheel")
    (tmp_path / "drop.db").write_bytes(b"secret")

    def tailnet(settings):
        return TestClient(build_tailnet_app(settings, broker=Broker(),
                                            blobs=BlobStore(tmp_path / "blobs")),
                          base_url="http://127.0.0.1:8761")

    with tailnet(replace(tailnet_settings, client_dir=client_dir)) as c:
        r = c.get("/client/")
        assert r.status_code == 200
        assert r.json() == {"version": "0.2.0", "wheel": WHEEL}
        assert r.headers["cache-control"] == "no-store"
        r = c.get(f"/client/{WHEEL}")
        assert r.status_code == 200 and r.content == b"wheel"
        assert r.headers["content-type"] == "application/octet-stream"
        assert r.headers["content-disposition"].startswith("attachment")
        assert r.headers["cache-control"] == "no-store"
        for path in ("/client/other.whl", "/client/..%2Fdrop.db", "/client/../drop.db"):
            r = c.get(path)
            assert r.status_code == 404 and r.content != b"secret", path
    with tailnet(replace(tailnet_settings, client_dir=None)) as c:
        r = c.get("/client/")
        assert (r.status_code, r.json()["error"]["code"]) == (404, "no_client")
        assert c.get(f"/client/{WHEEL}").status_code == 404


def test_prod_requires_tailnet_users():
    with pytest.raises(ValueError, match="DROP_TAILNET_USERS"):
        Settings.from_env({"DROP_ENV": "prod", "DROP_AUTH_MODE": "access",
                           "DROP_ACCESS_TEAM_DOMAIN": "t.example", "DROP_ACCESS_AUD": "a",
                           "DROP_OWNER_EMAILS": "owner@example.com"})


def test_tailnet_settings_from_env():
    s = Settings.from_env({"DROP_ENV": "prod", "DROP_AUTH_MODE": "access",
                           "DROP_ACCESS_TEAM_DOMAIN": "t.example", "DROP_ACCESS_AUD": "a",
                           "DROP_OWNER_EMAILS": "owner@example.com",
                           "DROP_TAILNET_USERS": " Owner@Example.com, ,b@example.com ",
                           "DROP_WEB_PORT": "9000", "DROP_TAILNET_PORT": "9001"})
    assert s.tailnet_users == frozenset({"owner@example.com", "b@example.com"})
    assert (s.web_port, s.tailnet_port) == (9000, 9001)
    d = Settings.from_env({"DROP_ENV": "dev"})
    assert (d.tailnet_users, d.web_port, d.tailnet_port) == (frozenset(), 8760, 8761)


def test_unknown_paths_on_t_answer_the_envelope(tclient, mclient):
    for c in (tclient, mclient):
        r = c.get("/api/v1/nothing-here")
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert mclient.put("/client/", json={}).json()["error"]["code"] == "method_not_allowed"


def test_404_and_405_on_t_are_not_stored(mclient):
    r = mclient.get("/nothing-here")
    assert r.json() == {"error": {"code": "not_found", "message": "There is nothing here."}}
    assert r.headers["cache-control"] == "no-store"
    r = mclient.put("/client/", json={})
    assert r.status_code == 405 and r.headers["cache-control"] == "no-store"
    assert "GET" in r.headers["allow"]
    r = mclient.delete("/api/v1/me")
    assert (r.status_code, r.json()["error"]["code"]) == (405, "method_not_allowed")
    assert "no-store" in r.headers["cache-control"]


def test_events_stream_over_t(mclient, monkeypatch):
    from drop.server import events

    monkeypatch.setattr(events, "MAX_STREAM_S", 0.05)
    assert mclient.post("/api/v1/items", json={"kind": "text", "text": "x"}).status_code == 201
    r = mclient.get("/api/v1/events?since=0")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert "event: item.created" in r.text


def test_browser_refused_comes_before_client_too_old(tclient):
    r = tclient.get("/api/v1/me", headers={"Origin": "https://drop.test", "Drop-Client-Version": "0.1.0"})
    assert (r.status_code, r.json()["error"]["code"]) == (403, "browser_refused")


def test_t_alone_has_a_presence_of_its_own(tailnet_settings, tmp_path):
    from drop.server.presence import Presence

    app = build_tailnet_app(tailnet_settings, broker=Broker(), blobs=BlobStore(tmp_path / "b"))
    assert isinstance(app.state.presence, Presence)
    shared = Presence()
    app = build_tailnet_app(tailnet_settings, broker=Broker(), blobs=BlobStore(tmp_path / "b"),
                            presence=shared)
    assert app.state.presence is shared


def test_require_device_still_comes_from_app_tailnet():
    from drop.server import app_tailnet, device_auth

    assert app_tailnet.require_device is device_auth.require_device


def test_enroll_replace_must_be_a_boolean(tclient, conn, machine):
    code = enrollment.mint_code(conn, now_utc()).code
    for replace_ in ("yes", 1, None, ["true"]):
        r = tclient.post("/api/v1/enroll", json={"code": code, "name": "lark-dev",
                                                 "platform": "linux", "replace": replace_})
        assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_replace"), replace_
    r = tclient.post("/api/v1/enroll", json={"code": code, "name": "lark-dev", "platform": "linux"})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "name_taken")
    r = tclient.post("/api/v1/enroll", json={"code": code, "name": "lark-dev", "platform": "linux",
                                             "replace": True})
    assert r.status_code == 201 and r.json()["replaced"] is True
    assert r.json()["device"]["id"] == machine.device["id"]


def _t(tailnet_app, token=None):
    headers = {"Drop-Client-Version": VERSION}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=tailnet_app),
                             base_url="http://127.0.0.1:8761", headers=headers)


@pytest.mark.parametrize("path", ["/api/v1/agent/events", "/api/v1/events"])
def test_a_replacing_enrolment_ends_the_old_tokens_streams_not_the_new_ones(
        app, tailnet_app, conn, machine, path, monkeypatch):
    import asyncio

    from drop.server import events

    monkeypatch.setattr(events, "MAX_STREAM_S", 2.0)
    me = machine.device["id"]
    presence = app.state.presence
    watched = []
    real_watch = presence.watch

    def watch(device_id):
        watched.append(device_id)
        return real_watch(device_id)
    monkeypatch.setattr(presence, "watch", watch)
    code = enrollment.mint_code(conn, now_utc()).code

    async def main():
        async with _t(tailnet_app, machine.token) as old, _t(tailnet_app) as anon:
            old_stream = asyncio.create_task(old.get(path))
            async with asyncio.timeout(2):
                while len(watched) < 1:
                    await asyncio.sleep(0.01)
            r = await anon.post("/api/v1/enroll", json={"code": code, "name": "lark-dev",
                                                        "platform": "linux", "replace": True})
            assert r.status_code == 201
            ended = await asyncio.wait_for(old_stream, 1.5)  # kicked, not at its 2 s
            assert ended.status_code == 200
            async with _t(tailnet_app, r.json()["token"]) as new:
                new_stream = asyncio.create_task(new.get(path))
                async with asyncio.timeout(2):
                    while len(watched) < 2:
                        await asyncio.sleep(0.01)
                await asyncio.sleep(0.5)
                assert not new_stream.done()  # the kick came before its ticket
                assert (await asyncio.wait_for(new_stream, 5)).status_code == 200

    asyncio.run(main())
    assert watched == [me, me]


@pytest.mark.parametrize("path", ["/api/v1/agent/events", "/api/v1/events"])
def test_a_stream_authorised_just_before_a_replace_ends_at_once(app, tailnet_app, machine, path,
                                                                monkeypatch):
    """Authenticate with the old token, replace (which kicks before this stream has a ticket),
    then let the stream start: it ends with nothing sent and never marks the machine online."""
    import asyncio

    from drop.server import routes_agent, routes_items

    me = machine.device["id"]
    presence = app.state.presence
    module = routes_agent if path.startswith("/api/v1/agent") else routes_items
    real_open_log = module._open_log

    def open_log_after_a_replace(request):  # runs after require_device has passed
        c = db.connect(app.state.settings.data_dir / "drop.db")
        try:
            code = enrollment.mint_code(c, now_utc()).code
            enrollment.redeem_code(c, code, "lark-dev", "linux", now_utc(), replace=True)
            presence.kick(me)
        finally:
            c.close()
        return real_open_log(request)
    monkeypatch.setattr(module, "_open_log", open_log_after_a_replace)

    async def main():
        async with _t(tailnet_app, machine.token) as t:
            return await asyncio.wait_for(t.get(path), 3)  # not its 600 s

    r = asyncio.run(main())
    assert r.status_code == 200 and r.text == ""
    assert not presence.online(me)
