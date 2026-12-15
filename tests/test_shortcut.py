"""The iPhone Shortcut's row and token, and the owner's Cloudflare service-token values (M4 Task 2):
minting, replacing and turning off its `drops_…` token, the owner-only routes on listener W, the
name it holds, and what its row can never be used for."""

import hashlib
import os

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from drop.common.timeutil import now_utc
from drop.server import push, shortcut
from drop.server import webpush as W
from drop.server.enrollment import token_hash

CLIENT_ID = "0123456789abcdef.access"
SECRET = "Secret-value_0123456789abcdef"


def _row(conn):
    return conn.execute("SELECT * FROM devices WHERE kind = 'shortcut'").fetchone()


def _mint(client):
    r = client.post("/api/v1/shortcut/token", json={})
    assert r.status_code == 201, r.text
    return r.json()


def _ingest(client, token, text="hello"):
    # Dev mode: the JWT and Client ID steps are skipped, the token is still checked.
    return client.post("/api/v1/ingest", json={"text": text},
                       headers={"Authorization": f"Bearer {token}"})


def test_mint_shows_token_once_and_stores_hash(client, conn):
    minted = _mint(client)
    token = minted["token"]
    dump = "\n".join(conn.iterdump())
    assert (shortcut.SHORTCUT_TOKEN.fullmatch(token)
            and _row(conn)["token_hash"] == token_hash(token)
            and token not in dump and token[6:] not in dump
            and token not in client.get("/api/v1/shortcut").text
            and minted["shortcut"]["enabled"] is True
            and minted["shortcut"]["name"] == "iPhone Shortcut")


def test_replace_kills_old_token(client, conn):
    first, second = _mint(client), _mint(client)
    r = _ingest(client, first["token"])
    assert ((r.status_code, r.json()["error"]["code"]) == (401, "bad_token")
            and first["shortcut"]["id"] == second["shortcut"]["id"]
            and _ingest(client, second["token"]).status_code == 201)


def test_turn_off_kills_token(client, conn):
    token = _mint(client)["token"]
    off = client.delete("/api/v1/shortcut/token").json()["shortcut"]
    r = _ingest(client, token)
    assert ((r.status_code, r.json()["error"]["code"]) == (401, "bad_token")
            and off["enabled"] is False and _row(conn)["token_hash"] is None
            and _row(conn)["revoked_at"] is not None)


def test_turn_on_again_revives_the_same_row(client, conn):
    sid = _mint(client)["shortcut"]["id"]
    client.delete("/api/v1/shortcut/token")
    again = _mint(client)
    assert (again["shortcut"]["id"] == sid and again["shortcut"]["last_used_at"] is None
            and conn.execute("SELECT count(*) FROM devices WHERE kind = 'shortcut'"
                             ).fetchone()[0] == 1)


@pytest.mark.parametrize("name", ["iPhone Shortcut", "IPHONE SHORTCUT", " iphone shortcut "])
def test_shortcut_name_reserved(client, device, name):
    made = client.post("/api/v1/devices", json={"name": name, "kind": "phone"})
    renamed = client.patch(f"/api/v1/devices/{device['id']}", json={"name": name})
    assert ([(r.status_code, r.json()["error"]["code"]) for r in (made, renamed)]
            == [(409, "name_reserved")] * 2)


def test_shortcut_row_cannot_be_renamed(client):
    sid = _mint(client)["shortcut"]["id"]
    r = client.patch(f"/api/v1/devices/{sid}", json={"name": "My Shortcut"})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "shortcut_name_fixed")


def test_cloudflare_values_round_trip(client):
    empty = client.get("/api/v1/shortcut/cloudflare").json()
    put = client.put("/api/v1/shortcut/cloudflare",
                     json={"client_id": CLIENT_ID, "client_secret": SECRET}).json()
    got = client.get("/api/v1/shortcut/cloudflare").json()
    status = client.get("/api/v1/shortcut").json()["cloudflare"]
    forgot = client.delete("/api/v1/shortcut/cloudflare").json()
    after = client.get("/api/v1/shortcut/cloudflare").json()
    assert (empty == after == {"client_id": None, "client_secret": None}
            and put["client_id_set"] is True and isinstance(put["updated_at"], str)
            and got == {"client_id": CLIENT_ID, "client_secret": SECRET}
            and status == put
            and forgot == {"client_id_set": False, "updated_at": None})


@pytest.mark.parametrize(("body", "code"), [
    ({"client_id": "abc.access", "client_secret": SECRET}, "bad_client_id"),
    ({"client_id": "0123456789abcdef", "client_secret": SECRET}, "bad_client_id"),
    ({"client_id": "0123456789abcdef.access\n", "client_secret": SECRET}, "bad_client_id"),
    ({"client_id": "0123-456789abcdef.access", "client_secret": SECRET}, "bad_client_id"),
    ({"client_id": "a" * 65 + ".access", "client_secret": SECRET}, "bad_client_id"),
    ({"client_id": 12345678, "client_secret": SECRET}, "bad_client_id"),
    ({"client_secret": SECRET}, "bad_client_id"),
    ({"client_id": CLIENT_ID, "client_secret": "x" * 15}, "bad_client_secret"),
    ({"client_id": CLIENT_ID, "client_secret": "x" * 129}, "bad_client_secret"),
    ({"client_id": CLIENT_ID, "client_secret": "has a space 0123456789"}, "bad_client_secret"),
    ({"client_id": CLIENT_ID, "client_secret": "é" * 20}, "bad_client_secret"),
    ({"client_id": CLIENT_ID, "client_secret": "tab\tinside0123456789"}, "bad_client_secret"),
    ({"client_id": CLIENT_ID, "client_secret": None}, "bad_client_secret"),
])
def test_cloudflare_values_validated(client, conn, body, code):
    r = client.put("/api/v1/shortcut/cloudflare", json=body)
    assert ((r.status_code, r.json()["error"]["code"]) == (422, code)
            and conn.execute("SELECT count(*) FROM shortcut_cloudflare").fetchone()[0] == 0)


def test_status_never_carries_secret(client, conn):
    _mint(client)
    client.put("/api/v1/shortcut/cloudflare", json={"client_id": CLIENT_ID, "client_secret": SECRET})
    text = client.get("/api/v1/shortcut").text
    assert (SECRET not in text and hashlib.sha256(SECRET.encode()).hexdigest() not in text
            and _row(conn)["token_hash"] not in text and CLIENT_ID not in text)


def test_x_drop_device_cannot_name_the_shortcut(client):
    sid = _mint(client)["shortcut"]["id"]
    assert client.get("/api/v1/me", headers={"X-Drop-Device": sid}).json()["device"] is None


def test_drops_token_refused_on_t(client, tclient):
    token = _mint(client)["token"]
    r = tclient.get("/api/v1/items", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


def test_shortcut_cannot_subscribe_to_push(client, conn):
    sid = _mint(client)["shortcut"]["id"]
    point = W.b64u(W.public_bytes(ec.generate_private_key(ec.SECP256R1())))
    with pytest.raises(push.ApiError) as e:
        push.subscribe(conn, sid, "https://fcm.googleapis.com/fcm/send/x", point,
                       W.b64u(os.urandom(16)), now_utc())
    assert (e.value.status, e.value.code) == (428, "device_required")


def test_mint_and_revoke_log_ids_only(client, conn, caplog):
    import logging

    caplog.set_level(logging.DEBUG, logger="drop")
    token = _mint(client)["token"]
    client.put("/api/v1/shortcut/cloudflare", json={"client_id": CLIENT_ID, "client_secret": SECRET})
    client.delete("/api/v1/shortcut/token")
    logged = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("drop"))
    assert (f"shortcut minted id={_row(conn)['id']}" in logged and token not in logged
            and token_hash(token) not in logged and SECRET not in logged
            and CLIENT_ID not in logged)
