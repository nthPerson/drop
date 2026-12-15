import hashlib
import logging
import re
from dataclasses import replace
from datetime import timedelta

import pytest
from starlette.testclient import TestClient

from drop.common.timeutil import now_utc, to_iso
from drop.server import enrollment as en
from drop.server.app_web import build_web_app
from drop.server.errors import ApiError

CODE = re.compile(r"[0-9A-HJKMNP-TV-Z]{5}-[0-9A-HJKMNP-TV-Z]{5}")


def test_code_shape_and_only_its_hash_is_stored(conn):
    m = en.mint_code(conn, now_utc())
    assert CODE.fullmatch(m.code)
    row = dict(conn.execute("SELECT * FROM enroll_codes").fetchone())
    assert row["code_hash"] == hashlib.sha256(m.code.replace("-", "").encode()).hexdigest()
    assert m.code not in repr(row) and m.code.replace("-", "") not in repr(row)


def test_code_expires_ten_minutes_after_minting(conn):
    now = now_utc()
    m = en.mint_code(conn, now)
    assert m.expires_at == to_iso(now + timedelta(minutes=10))
    assert conn.execute("SELECT id FROM enroll_codes").fetchone()["id"] == m.id


@pytest.mark.parametrize("raw,want", [
    ("abcde-fghjk", "ABCDEFGHJK"), ("ABCDE FGHJK", "ABCDEFGHJK"), ("IL0O0-11111", "1100011111"),
    ("ABCDE-FGHJ", None), ("ABCDE-FGHJU", None), ("", None)])
def test_normalize_code(raw, want):
    assert en.normalize_code(raw) == want


def test_redeem_makes_a_machine_with_a_token(conn):
    now = now_utc()
    m = en.mint_code(conn, now)
    e = en.redeem_code(conn, m.code.lower(), "Lark-Dev", "linux", now)
    assert e.device["name"] == "lark-dev" and e.device["kind"] == "machine" and not e.replaced
    assert en.TOKEN_SHAPE.fullmatch(e.token)
    assert en.device_for_token(conn, e.token)["id"] == e.device["id"]
    row = conn.execute("SELECT token_hash, platform FROM devices").fetchone()
    assert row["token_hash"] == en.token_hash(e.token) and row["platform"] == "linux"
    code = conn.execute("SELECT used_at, device_id FROM enroll_codes").fetchone()
    assert code["used_at"] == to_iso(now) and code["device_id"] == e.device["id"]


def test_code_is_single_use_and_lasts_ten_minutes(conn):
    now = now_utc()
    a = en.mint_code(conn, now)
    en.redeem_code(conn, a.code, "a", "linux", now + timedelta(minutes=9, seconds=59))
    with pytest.raises(ApiError) as e:
        en.redeem_code(conn, a.code, "b", "linux", now)
    assert (e.value.status, e.value.code) == (403, "bad_code")
    assert e.value.message == "This code is wrong, used or expired."
    b = en.mint_code(conn, now)
    with pytest.raises(ApiError):
        en.redeem_code(conn, b.code, "c", "linux", now + timedelta(minutes=10))


def test_a_wrong_code_is_refused(conn):
    now = now_utc()
    en.mint_code(conn, now)
    for raw in ("00000-00000", "not a code", ""):
        with pytest.raises(ApiError) as e:
            en.redeem_code(conn, raw, "x", "linux", now)
        assert (e.value.status, e.value.code) == (403, "bad_code")
    assert conn.execute("SELECT count(*) FROM devices").fetchone()[0] == 0


def test_reenrolling_a_name_rotates_its_token(conn):
    now = now_utc()
    first = en.redeem_code(conn, en.mint_code(conn, now).code, "thinkpad", "win32", now)
    second = en.redeem_code(conn, en.mint_code(conn, now).code, "thinkpad", "win32", now,
                            replace=True)
    assert second.replaced and second.device["id"] == first.device["id"]
    assert en.device_for_token(conn, first.token) is None
    assert en.device_for_token(conn, second.token)["id"] == first.device["id"]


def test_a_browser_name_is_taken_and_the_code_survives(conn, client):
    client.post("/api/v1/devices", json={"name": "phone", "kind": "phone"})
    now = now_utc()
    m = en.mint_code(conn, now)
    with pytest.raises(ApiError) as e:
        en.redeem_code(conn, m.code, "phone", "linux", now)
    assert (e.value.status, e.value.code) == (409, "name_taken")
    assert en.redeem_code(conn, m.code, "lark-server", "linux", now).device["name"] == "lark-server"


@pytest.mark.parametrize("name", ["", "lark dev", "-x", "x-", "thinkpad:inbox", "a/b", "a" * 64])
def test_bad_machine_names(conn, name):
    now = now_utc()
    with pytest.raises(ApiError) as e:
        en.redeem_code(conn, en.mint_code(conn, now).code, name, "linux", now)
    assert e.value.code == "bad_name"


def test_a_bad_name_consumes_nothing(conn):
    now = now_utc()
    m = en.mint_code(conn, now)
    with pytest.raises(ApiError):
        en.redeem_code(conn, m.code, "a/b", "linux", now)
    assert conn.execute("SELECT used_at FROM enroll_codes").fetchone()[0] is None
    assert en.redeem_code(conn, m.code, "  Good-Name ", "linux", now).device["name"] == "good-name"


def test_revoked_machine_token_is_refused(conn):
    now = now_utc()
    e = en.redeem_code(conn, en.mint_code(conn, now).code, "old-box", "linux", now)
    conn.execute("UPDATE devices SET revoked_at = ? WHERE id = ?", (to_iso(now), e.device["id"]))
    assert en.device_for_token(conn, e.token) is None


def test_a_revoked_machine_name_is_revived(conn, client):
    now = now_utc()
    e = en.redeem_code(conn, en.mint_code(conn, now).code, "box", "linux", now)
    item = client.post("/api/v1/items", json={"kind": "text", "text": "hello"},
                       headers={"X-Drop-Device": e.device["id"]}).json()
    conn.execute("UPDATE devices SET revoked_at = ? WHERE id = ?", (to_iso(now), e.device["id"]))
    m = en.mint_code(conn, now)
    again = en.redeem_code(conn, m.code, "box", "win32", now)
    assert again.replaced and again.device == e.device
    row = conn.execute("SELECT revoked_at, platform FROM devices WHERE id = ?",
                       (e.device["id"],)).fetchone()
    assert (row["revoked_at"], row["platform"]) == (None, "win32")
    assert conn.execute("SELECT count(*) FROM devices").fetchone()[0] == 1
    assert en.device_for_token(conn, again.token)["id"] == e.device["id"]
    assert en.device_for_token(conn, e.token) is None
    code = conn.execute("SELECT used_at, device_id FROM enroll_codes WHERE id = ?",
                        (m.id,)).fetchone()
    assert (code["used_at"], code["device_id"]) == (to_iso(now), e.device["id"])
    got = client.get(f"/api/v1/items/{item['id']}").json()
    assert got["sender"]["name"] == "box"


@pytest.mark.parametrize("revoked", [False, True])
def test_a_browsers_name_is_still_taken(conn, client, revoked):
    browser = client.post("/api/v1/devices", json={"name": "box", "kind": "browser"}).json()
    now = now_utc()
    if revoked:
        conn.execute("UPDATE devices SET revoked_at = ? WHERE id = ?",
                     (to_iso(now), browser["id"]))
    m = en.mint_code(conn, now)
    for replace_ in (False, True):
        with pytest.raises(ApiError) as err:
            en.redeem_code(conn, m.code, "box", "linux", now, replace=replace_)
        assert (err.value.status, err.value.code) == (409, "name_taken")
        assert "--name" in err.value.message and "--replace" not in err.value.message
    assert conn.execute(
        "SELECT used_at FROM enroll_codes WHERE id = ?", (m.id,)).fetchone()[0] is None


def test_a_removed_phones_name_used_again_is_still_refused_to_a_machine(conn, client):
    # final fix wave F3: a removed phone frees its name for another phone, never for a machine
    old = client.post("/api/v1/devices", json={"name": "box", "kind": "phone"}).json()
    assert client.delete(f"/api/v1/devices/{old['id']}").status_code == 204
    assert client.post("/api/v1/devices", json={"name": "Box", "kind": "phone"}).status_code == 201
    now = now_utc()
    m = en.mint_code(conn, now)
    with pytest.raises(ApiError) as err:
        en.redeem_code(conn, m.code, "box", "linux", now, replace=True)
    assert (err.value.code, err.value.extra["holder"]) == ("name_taken", "phone")
    assert conn.execute(
        "SELECT used_at FROM enroll_codes WHERE id = ?", (m.id,)).fetchone()[0] is None


def test_a_live_machines_name_needs_replace(conn):
    now = now_utc()
    first = en.redeem_code(conn, en.mint_code(conn, now).code, "box", "linux", now)
    m = en.mint_code(conn, now)
    with pytest.raises(ApiError) as err:
        en.redeem_code(conn, m.code, "box", "linux", now)
    assert (err.value.status, err.value.code) == (409, "name_taken")
    assert "--name" in err.value.message and "--replace" in err.value.message
    assert conn.execute("SELECT used_at FROM enroll_codes WHERE id = ?", (m.id,)).fetchone()[0] is None
    again = en.redeem_code(conn, m.code, "box", "linux", now, replace=True)
    assert again.replaced and again.device["id"] == first.device["id"]


def test_names_are_matched_without_case(conn, client):
    assert client.post("/api/v1/devices", json={"name": "Box", "kind": "browser"}).status_code \
        == 201
    now = now_utc()
    m = en.mint_code(conn, now)
    for replace_ in (False, True):
        with pytest.raises(ApiError) as err:
            en.redeem_code(conn, m.code, "box", "linux", now, replace=replace_)
        assert (err.value.status, err.value.code) == (409, "name_taken")
    en.redeem_code(conn, m.code, "lark-dev", "linux", now)
    r = client.post("/api/v1/devices", json={"name": "LARK-DEV", "kind": "browser"})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "name_taken")


def test_malformed_token_is_not_a_device(conn):
    assert en.device_for_token(conn, "drop_short") is None
    assert en.device_for_token(conn, "") is None


def test_web_route_mints_a_code(client):
    r = client.post("/api/v1/enroll-codes", json={})
    body = r.json()
    assert r.status_code == 201 and CODE.fullmatch(body["code"])
    assert body["command"] == f"drop enroll {body['code']}"
    assert body["server_url"] is None and body["install"] is None
    assert set(body) == {"code", "expires_at", "command", "server_url", "install"}


def test_web_route_with_tailnet_url_and_wheel(settings, tmp_path):
    client_dir = tmp_path / "client"
    client_dir.mkdir()
    (client_dir / "nth_drop-0.2.0-py3-none-any.whl").write_bytes(b"")
    app = build_web_app(replace(settings, tailnet_url="https://host.example.ts.net:8443",
                                client_dir=client_dir))
    with TestClient(app, headers={"Origin": "https://drop.test"}) as c:
        r = c.post("/api/v1/enroll-codes", json={})
    body = r.json()
    assert r.status_code == 201
    assert body["server_url"] == "https://host.example.ts.net:8443"
    assert body["command"] == f"drop enroll --server https://host.example.ts.net:8443 {body['code']}"
    assert body["install"] == ('uv tool install "nth-drop @ https://host.example.ts.net:8443'
                               '/client/nth_drop-0.2.0-py3-none-any.whl"')


def test_web_route_with_tailnet_url_and_no_wheel(settings, tmp_path):
    app = build_web_app(replace(settings, tailnet_url="https://host.example.ts.net:8443",
                                client_dir=tmp_path / "missing"))
    with TestClient(app, headers={"Origin": "https://drop.test"}) as c:
        body = c.post("/api/v1/enroll-codes", json={}).json()
    assert body["server_url"] == "https://host.example.ts.net:8443" and body["install"] is None


def test_web_route_requires_the_owner(access_client):
    r = access_client.post("/api/v1/enroll-codes", json={})
    assert r.status_code == 401


def test_logs_name_the_id_never_the_code(conn, caplog):
    caplog.set_level(logging.INFO, logger="drop")
    now = now_utc()
    m = en.mint_code(conn, now)
    e = en.redeem_code(conn, m.code, "secret-box", "linux", now)
    assert f"enroll code minted: id={m.id}" in caplog.text
    assert f"device enrolled: device={e.device['id']} replaced=False" in caplog.text
    for secret in (m.code, m.code.replace("-", ""), e.token, en.token_hash(e.token), "secret-box"):
        assert secret not in caplog.text


def test_failure_limiter():
    t = [0.0]
    lim = en.FailureLimiter(clock=lambda: t[0])
    for _ in range(10):
        assert not lim.blocked()
        lim.record_failure()
    assert lim.blocked()
    t[0] = 601.0
    assert not lim.blocked()


def test_purge_codes_drops_codes_a_day_past_expiry(conn):
    now = now_utc()
    en.mint_code(conn, now - timedelta(days=1, minutes=11))  # expired a day and a minute ago
    kept = en.mint_code(conn, now - timedelta(days=1, minutes=9))
    assert en.purge_codes(conn, now) == 1
    assert [r[0] for r in conn.execute("SELECT id FROM enroll_codes")] == [kept.id]


def test_tailnet_url_must_be_https():
    from drop.server.config import Settings
    with pytest.raises(ValueError, match="DROP_TAILNET_URL"):
        Settings.from_env({"DROP_TAILNET_URL": "http://host.example.ts.net:8443"})


def test_tailnet_url_and_client_dir_settings(tmp_path):
    from drop.server.config import Settings
    s = Settings.from_env({"DROP_TAILNET_URL": "https://host.example.ts.net:8443/",
                           "DROP_CLIENT_DIR": str(tmp_path)})
    assert s.tailnet_url == "https://host.example.ts.net:8443" and s.client_dir == tmp_path
    s = Settings.from_env({})
    assert s.tailnet_url is None and s.client_dir is None


def test_find_wheel(tmp_path):
    from drop.server.client_dist import find_wheel
    assert find_wheel(None) is None
    assert find_wheel(tmp_path / "missing") is None
    assert find_wheel(tmp_path) is None
    (tmp_path / "nth_drop-0.2.0.tar.gz").write_bytes(b"")
    wheel = tmp_path / "nth_drop-0.2.0-py3-none-any.whl"
    wheel.write_bytes(b"")
    assert find_wheel(tmp_path) == wheel
    (tmp_path / "nth_drop-0.1.0-py3-none-any.whl").write_bytes(b"")
    assert find_wheel(tmp_path) is None


def _m1_machine(conn, name, *, revoked=False, aliases="[]"):
    """A machine row as M1 could leave it: renamed in the web app to any text, with an agent's
    report and aliases (M2) on it."""
    from drop.common.ids import new_id

    device_id = new_id()
    conn.execute(
        "INSERT INTO devices (id, name, kind, platform, token_hash, created_at, revoked_at,"
        " aliases, agent_state) VALUES (?, ?, 'machine', 'linux', ?, ?, ?, ?, '{\"roots\": []}')",
        (device_id, name, None if revoked else en.token_hash(device_id), to_iso(now_utc()),
         to_iso(now_utc()) if revoked else None, aliases))
    return device_id


@pytest.mark.parametrize("revoked", [False, True])
def test_replace_and_revive_take_the_enrolled_name_and_forget_the_old_agent(conn, revoked):
    device_id = _m1_machine(conn, "Thinkpad", revoked=revoked, aliases='["thinkpad-wsl"]')
    now = now_utc()
    e = en.redeem_code(conn, en.mint_code(conn, now).code, "thinkpad", "win32", now,
                       replace=True)
    assert e.replaced and e.device == {"id": device_id, "name": "thinkpad", "kind": "machine"}
    row = conn.execute("SELECT name, aliases, agent_state FROM devices WHERE id = ?",
                       (device_id,)).fetchone()
    assert tuple(row) == ("thinkpad", "[]", None)


def test_a_live_devices_alias_is_not_a_free_name(conn):
    _m1_machine(conn, "mf-pc", aliases='["mf-pc-wsl"]')
    revoked = _m1_machine(conn, "old-pc", revoked=True, aliases='["spare"]')
    now = now_utc()
    m = en.mint_code(conn, now)
    for name, replace_ in (("mf-pc-wsl", False), ("MF-PC-WSL", True)):
        with pytest.raises(ApiError) as err:
            en.redeem_code(conn, m.code, name, "linux", now, replace=replace_)
        assert (err.value.status, err.value.code) == (409, "name_taken")
        assert "alias" in err.value.message and "--name" in err.value.message
    assert conn.execute("SELECT used_at FROM enroll_codes WHERE id = ?", (m.id,)).fetchone()[0] is None
    # a revoked machine's alias is free, and so is a machine's own alias of its own name
    assert en.redeem_code(conn, m.code, "spare", "linux", now).device["id"] != revoked
    _m1_machine(conn, "box", aliases='["box"]')
    assert en.redeem_code(conn, en.mint_code(conn, now).code, "box", "linux", now,
                          replace=True).replaced


def test_reviving_onto_a_name_that_became_an_alias_is_refused(conn):
    _m1_machine(conn, "old-pc", revoked=True)
    _m1_machine(conn, "new-pc", aliases='["old-pc"]')  # allowed: the name's holder is revoked
    now = now_utc()
    m = en.mint_code(conn, now)
    with pytest.raises(ApiError) as err:
        en.redeem_code(conn, m.code, "old-pc", "linux", now)
    assert (err.value.code, "alias" in err.value.message) == ("name_taken", True)
    assert conn.execute("SELECT used_at FROM enroll_codes WHERE id = ?", (m.id,)).fetchone()[0] is None


def test_every_enrolment_appends_one_device_update_after_the_commit(conn, settings):
    from drop.server import db
    from drop.server.events import Broker, EventLog

    seen_at_notify = []

    class Spy(Broker):
        def notify(self):
            other = db.connect(settings.data_dir / "drop.db")
            try:  # what any other connection can see when listeners are woken
                seen_at_notify.append(other.execute(
                    "SELECT count(*) FROM events WHERE type = 'device.updated'").fetchone()[0])
            finally:
                other.close()

    events = EventLog(conn, Spy())
    now = now_utc()
    new = en.redeem_code(conn, en.mint_code(conn, now).code, "box", "linux", now, events=events)
    # A new machine too, so other tabs' device lists and the "To:" picker show it at once.
    assert seen_at_notify == [1]
    en.redeem_code(conn, en.mint_code(conn, now).code, "box", "linux", now, replace=True,
                   events=events)
    conn.execute("UPDATE devices SET revoked_at = ? WHERE id = ?", (to_iso(now), new.device["id"]))
    en.redeem_code(conn, en.mint_code(conn, now).code, "box", "linux", now, events=events)
    rows = conn.execute("SELECT type, device_id, item_id, actor FROM events").fetchall()
    assert [tuple(r) for r in rows] == [("device.updated", new.device["id"], None,
                                         new.device["id"])] * 3
    assert seen_at_notify == [1, 2, 3]
    with pytest.raises(ApiError):  # a refusal appends nothing
        en.redeem_code(conn, en.mint_code(conn, now).code, "box", "linux", now, events=events)
    assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == 3


# --- final fix wave, B2: the 409 says who holds the name ----------------------------------------


@pytest.mark.parametrize("holder", ["machine", "browser", "phone", "alias"])
def test_name_taken_says_who_holds_the_name(conn, client, holder):
    now = now_utc()
    if holder == "machine":
        en.redeem_code(conn, en.mint_code(conn, now).code, "box", "linux", now)
    elif holder == "alias":
        _m1_machine(conn, "mf-pc", aliases='["box"]')
    else:
        client.post("/api/v1/devices", json={"name": "Box", "kind": holder})
    with pytest.raises(ApiError) as err:
        en.redeem_code(conn, en.mint_code(conn, now).code, "box", "linux", now)
    assert (err.value.code, err.value.extra["holder"]) == ("name_taken", holder)
    if holder == "alias":
        assert err.value.extra["machine"] == "mf-pc"
    else:
        assert "machine" not in err.value.extra


def test_name_taken_on_the_wire_keeps_code_and_message_beside_the_holder(conn, tclient):
    _m1_machine(conn, "mf-pc", aliases='["box"]')
    code = en.mint_code(conn, now_utc()).code
    r = tclient.post("/api/v1/enroll", json={"code": code, "name": "box", "platform": "linux"})
    assert r.status_code == 409
    error = r.json()["error"]
    assert error["code"] == "name_taken" and "alias" in error["message"]
    assert (error["holder"], error["machine"]) == ("alias", "mf-pc")
