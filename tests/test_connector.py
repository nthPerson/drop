"""The connector's row and token (C3): minting, replacing and turning off its `dropc_…` token,
the owner-only routes on listener W, and the name it holds."""

import hashlib
import json
import logging

import pytest

from drop.common.timeutil import now_utc
from drop.server import connector, deliveries
from drop.server.enrollment import token_hash
from drop.server.errors import ApiError


def _row(conn):
    return conn.execute("SELECT * FROM devices WHERE kind = 'connector'").fetchone()


def _mark(conn):
    return conn.execute("SELECT coalesce(max(seq), 0) FROM events").fetchone()[0]


def _events_since(conn, mark, type_):
    return conn.execute("SELECT device_id, detail FROM events WHERE seq > ? AND type = ?"
                        " ORDER BY seq", (mark, type_)).fetchall()


def test_mint_returns_a_token_once_and_stores_its_hash(conn, events):
    m = connector.mint(conn, events, now_utc())
    assert connector.CONNECTOR_TOKEN.fullmatch(m.token)
    row = conn.execute("SELECT * FROM devices WHERE kind = 'connector'").fetchone()
    assert row["token_hash"] == token_hash(m.token) and row["name"] == "Claude (claude.ai)"
    assert "token" not in m.connector and connector.status(conn)["enabled"] is True


def test_token_is_never_stored_or_logged(client, conn, caplog):
    caplog.set_level(logging.DEBUG, logger="drop")
    r = client.post("/api/v1/connector/token", json={})
    token = r.json()["token"]
    dump = "\n".join(conn.iterdump())
    assert token not in dump and token[6:] not in dump and token not in caplog.text
    assert token not in client.get("/api/v1/connector").text and r.headers["cache-control"] == "private, no-store"


# --- The rest of the brief's list, written out ---------------------------------------------


def test_mint_again_replaces_and_old_token_fails(conn, events):
    first = connector.mint(conn, events, now_utc())
    second = connector.mint(conn, events, now_utc())
    assert first.token != second.token
    assert first.connector["id"] == second.connector["id"]
    assert conn.execute("SELECT count(*) FROM devices WHERE kind = 'connector'").fetchone()[0] == 1
    assert connector.connector_for_token(conn, first.token) is None
    found = connector.connector_for_token(conn, second.token)
    assert found is not None and found["id"] == second.connector["id"]


def test_revoke_is_idempotent_and_mint_revives_the_same_row(conn, events):
    # Turning off what was never set up is fine and appends nothing.
    mark = _mark(conn)
    off = connector.revoke(conn, events, now_utc())
    assert off == {"id": None, "name": "Claude (claude.ai)", "enabled": False,
                   "token_created_at": None, "last_used_at": None}
    assert _events_since(conn, mark, "device.updated") == []

    m = connector.mint(conn, events, now_utc())
    mark = _mark(conn)
    off = connector.revoke(conn, events, now_utc())
    assert off["id"] == m.connector["id"] and off["enabled"] is False
    row = _row(conn)
    assert row["revoked_at"] is not None and row["token_hash"] is None
    assert connector.connector_for_token(conn, m.token) is None
    assert [r["device_id"] for r in _events_since(conn, mark, "device.updated")] == [row["id"]]

    mark = _mark(conn)
    again = connector.revoke(conn, events, now_utc())  # already off: nothing changes
    assert again == off and _events_since(conn, mark, "device.updated") == []

    revived = connector.mint(conn, events, now_utc())
    assert revived.connector["id"] == m.connector["id"] and revived.connector["enabled"] is True
    assert conn.execute("SELECT count(*) FROM devices WHERE kind = 'connector'").fetchone()[0] == 1
    assert _row(conn)["revoked_at"] is None
    assert connector.connector_for_token(conn, revived.token)["id"] == m.connector["id"]


class _CountingConn:
    """A connection that counts the statements run through it."""

    def __init__(self, conn):
        self._conn, self.calls = conn, 0

    def execute(self, *args):
        self.calls += 1
        return self._conn.execute(*args)


@pytest.mark.parametrize("token", [
    "drop_" + "a" * 43, "dropc_" + "a" * 42, "dropc_" + "a" * 42 + "!", "dropc_" + "a" * 44,
    "DROPC_" + "a" * 43, " dropc_" + "a" * 43, "dropc_" + "a" * 43 + "\n", "", None, 7,
    b"dropc_" + b"a" * 43,
])
def test_connector_for_token_checks_shape_first(conn, events, token):
    connector.mint(conn, events, now_utc())
    counting = _CountingConn(conn)
    assert connector.connector_for_token(counting, token) is None
    assert counting.calls == 0


def test_connector_for_token_of_the_right_shape_asks_the_database(conn, events):
    m = connector.mint(conn, events, now_utc())
    counting = _CountingConn(conn)
    assert connector.connector_for_token(counting, "dropc_" + "a" * 43) is None
    assert counting.calls == 1
    assert connector.connector_for_token(counting, m.token)["id"] == m.connector["id"]


def test_connector_for_token_without_a_connector(conn):
    assert connector.connector_for_token(conn, connector.new_token()) is None


def test_connector_for_token_never_returns_a_machine(conn, machine):
    # A machine's token is the wrong shape; and a machine row whose hash were a connector
    # token's would still not be the connector.
    assert connector.connector_for_token(conn, machine.token) is None
    token = connector.new_token()
    conn.execute("UPDATE devices SET token_hash = ? WHERE id = ?",
                 (token_hash(token), machine.device["id"]))
    assert connector.connector_for_token(conn, token) is None


def test_new_token_shape():
    tokens = {connector.new_token() for _ in range(20)}
    assert len(tokens) == 20
    for t in tokens:
        assert len(t) == 49 and connector.CONNECTOR_TOKEN.fullmatch(t)


def test_check_live_tx(conn, events):
    first = connector.mint(conn, events, now_utc())
    cid = first.connector["id"]
    with events.tx():
        assert connector.check_live_tx(conn, cid, token_hash(first.token)) is None
    second = connector.mint(conn, events, now_utc())
    with pytest.raises(ApiError) as exc, events.tx():
        connector.check_live_tx(conn, cid, token_hash(first.token))
    assert (exc.value.status, exc.value.code) == (401, "bad_token")
    assert exc.value.message == "The Claude connector's token was replaced or turned off."
    with events.tx():
        connector.check_live_tx(conn, cid, token_hash(second.token))
    connector.revoke(conn, events, now_utc())
    for h in (token_hash(second.token), None, ""):
        with pytest.raises(ApiError) as exc, events.tx():
            connector.check_live_tx(conn, cid, h)
        assert (exc.value.status, exc.value.code) == (401, "bad_token")


def test_check_live_tx_refuses_another_device(conn, events, machine):
    m = connector.mint(conn, events, now_utc())
    h = token_hash(m.token)
    with pytest.raises(ApiError) as exc, events.tx():
        connector.check_live_tx(conn, machine.device["id"], h)
    assert exc.value.code == "bad_token"


def _connector_deliveries(conn, events, machine, item_id, cid, browser_id):
    def insert(requested_by, via):
        with events.tx():
            return deliveries.insert_tx(
                conn, events, item_id=item_id,
                dest=deliveries.Destination(machine.device["id"], "folder", "inbox", ""),
                requested_by=requested_by, requested_via=via, now=now_utc())

    pending, claimed = insert(cid, "connector"), insert(cid, "connector")
    browsers = insert(browser_id, "web")
    deliveries.claim(conn, events, claimed, machine.device["id"], now_utc())
    return pending, claimed, browsers


@pytest.mark.parametrize("act", ["mint", "revoke"])
def test_replacing_or_revoking_cancels_open_connector_deliveries(conn, events, machine, dclient,
                                                                 device, upload_bytes, act):
    sha = upload_bytes(dclient, b"hello")
    item = dclient.post("/api/v1/items", json={"kind": "file", "entries": [
        {"path": "a.txt", "sha256": sha, "size": 5}]}).json()
    cid = connector.mint(conn, events, now_utc()).connector["id"]
    pending, claimed, browsers = _connector_deliveries(conn, events, machine, item["id"], cid,
                                                       device["id"])
    mark = _mark(conn)
    getattr(connector, act)(conn, events, now_utc())
    for d in (pending, claimed):
        got = deliveries.delivery_json(conn, d)
        assert got["status"] == "cancelled" and got["error"]["code"] == "connector_revoked"
        assert got["error"]["message"] == (
            "The Claude connector's token was replaced or turned off.")
    assert deliveries.delivery_json(conn, browsers)["status"] == "pending"
    cancelled = _events_since(conn, mark, "delivery.cancelled")
    assert sorted(json.loads(r["detail"])["delivery"] for r in cancelled) == sorted(
        [pending, claimed])
    assert [r["device_id"] for r in _events_since(conn, mark, "device.updated")] == [cid]


def test_end_open_tx_needs_a_filter(conn, events):
    with pytest.raises(ValueError), events.tx():
        deliveries.end_open_tx(conn, events, status="cancelled", code="x", message="x",
                               now=now_utc(), actor="")


def test_end_open_tx_by_requester_leaves_other_requesters_alone(conn, events, machine, dclient,
                                                                device):
    item = dclient.post("/api/v1/items", json={"kind": "text", "text": "t"}).json()
    cid = connector.mint(conn, events, now_utc()).connector["id"]
    pending, claimed, browsers = _connector_deliveries(conn, events, machine, item["id"], cid,
                                                       device["id"])
    with events.tx():
        n = deliveries.end_open_tx(conn, events, requested_by=device["id"], target_id=machine.device["id"],
                                   status="cancelled", code="x", message="m", now=now_utc(),
                                   actor="")
    assert n == 1
    assert deliveries.delivery_json(conn, browsers)["status"] == "cancelled"
    assert deliveries.delivery_json(conn, pending)["status"] == "pending"
    assert deliveries.delivery_json(conn, claimed)["status"] == "claimed"


def test_connector_routes_exist_on_w_only(client, tclient, mclient):
    r = client.get("/api/v1/connector")
    assert r.status_code == 200
    assert r.json() == {"connector": {"id": None, "name": "Claude (claude.ai)", "enabled": False,
                                      "token_created_at": None, "last_used_at": None}}
    for c in (tclient, mclient):
        assert c.get("/api/v1/connector").status_code in (401, 404)
    r = mclient.get("/api/v1/connector")
    assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found")
    for method in ("POST", "DELETE"):
        r = mclient.request(method, "/api/v1/connector/token", json={})
        assert r.status_code in (404, 405), method


def test_connector_routes_on_w(client, conn):
    mark = _mark(conn)
    r = client.post("/api/v1/connector/token", json={})
    assert r.status_code == 201
    body = r.json()
    assert set(body) == {"token", "connector"}
    assert connector.CONNECTOR_TOKEN.fullmatch(body["token"])
    c = body["connector"]
    assert set(c) == {"id", "name", "enabled", "token_created_at", "last_used_at"}
    assert c["enabled"] is True and c["name"] == "Claude (claude.ai)"
    assert c["token_created_at"].endswith("Z") and c["last_used_at"] is None
    assert [r["device_id"] for r in _events_since(conn, mark, "device.updated")] == [c["id"]]
    got = client.get("/api/v1/connector")
    assert got.json() == {"connector": c}
    assert got.headers["cache-control"] == "private, no-store"

    replaced = client.post("/api/v1/connector/token", json={}).json()
    assert replaced["token"] != body["token"] and replaced["connector"]["id"] == c["id"]

    mark = _mark(conn)
    r = client.delete("/api/v1/connector/token")
    assert r.status_code == 200 and r.headers["cache-control"] == "private, no-store"
    assert r.json()["connector"]["enabled"] is False and r.json()["connector"]["id"] == c["id"]
    assert set(r.json()) == {"connector"}
    assert client.delete("/api/v1/connector/token").json() == r.json()  # idempotent
    assert [r["device_id"] for r in _events_since(conn, mark, "device.updated")] == [c["id"]]


def test_minting_needs_a_json_body(client):
    r = client.post("/api/v1/connector/token")
    assert r.status_code == 415


def test_last_used_is_the_rows_last_seen_and_a_new_token_starts_unused(conn, events):
    m = connector.mint(conn, events, now_utc())
    conn.execute("UPDATE devices SET last_seen_at = '2026-12-15T10:00:00Z' WHERE id = ?",
                 (m.connector["id"],))
    assert connector.status(conn)["last_used_at"] == "2026-12-15T10:00:00Z"
    assert connector.mint(conn, events, now_utc()).connector["last_used_at"] is None


def test_name_is_reserved(client, conn, device):
    mark = _mark(conn)
    for name in ("claude (CLAUDE.AI)", "Claude (claude.ai)", "  Claude (claude.ai)  "):
        r = client.post("/api/v1/devices", json={"name": name, "kind": "browser"})
        assert (r.status_code, r.json()["error"]["code"]) == (409, "name_reserved"), name
        assert "holder" not in r.json()["error"]
        r = client.patch(f"/api/v1/devices/{device['id']}", json={"name": name})
        assert (r.status_code, r.json()["error"]["code"]) == (409, "name_reserved"), name
        assert "holder" not in r.json()["error"]
    assert _events_since(conn, mark, "device.updated") == []
    assert conn.execute("SELECT name FROM devices WHERE id = ?",
                        (device["id"],)).fetchone()[0] == "Test browser"


def test_connector_row_cannot_be_renamed_or_removed_as_a_device(client, conn, events):
    cid = connector.mint(conn, events, now_utc()).connector["id"]
    mark = _mark(conn)
    r = client.patch(f"/api/v1/devices/{cid}", json={"name": "Claude elsewhere"})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "connector_name_fixed")
    r = client.delete(f"/api/v1/devices/{cid}")
    assert (r.status_code, r.json()["error"]["code"]) == (409, "not_a_machine")
    assert _events_since(conn, mark, "device.updated") == []
    row = _row(conn)
    assert row["name"] == "Claude (claude.ai)" and row["revoked_at"] is None


def test_x_drop_device_naming_the_connector_is_ignored(client, conn, events):
    cid = connector.mint(conn, events, now_utc()).connector["id"]
    r = client.post("/api/v1/items", json={"kind": "text", "text": "hi"},
                    headers={"X-Drop-Device": cid})
    assert (r.status_code, r.json()["error"]["code"]) == (428, "device_required")
    assert client.get("/api/v1/me", headers={"X-Drop-Device": cid}).json()["device"] is None
    assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 0


def test_mint_and_revoke_log_ids_and_counts(conn, events, caplog):
    caplog.set_level(logging.INFO, logger="drop")
    m = connector.mint(conn, events, now_utc())
    cid = m.connector["id"]
    connector.revoke(conn, events, now_utc())
    assert f"connector minted id={cid} cancelled=0" in caplog.text
    assert f"connector revoked id={cid} cancelled=0" in caplog.text
    assert m.token not in caplog.text
    assert hashlib.sha256(m.token.encode()).hexdigest() not in caplog.text
