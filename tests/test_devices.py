import pytest


def _create(client, name="Pixel browser", kind="browser", platform="android"):
    return client.post("/api/v1/devices", json={"name": name, "kind": kind, "platform": platform})


def test_create(client):
    r = _create(client)
    assert r.status_code == 201
    body = r.json()
    assert body["name"] == "Pixel browser" and body["kind"] == "browser" and len(body["id"]) == 26


def test_duplicate_name(client):
    _create(client)
    r = _create(client, kind="phone")
    assert r.status_code == 409 and r.json()["error"]["code"] == "name_taken"


def test_me_reflects_device_header(client):
    did = _create(client).json()["id"]
    r = client.get("/api/v1/me", headers={"X-Drop-Device": did})
    assert r.json()["device"] == {"id": did, "name": "Pixel browser", "kind": "browser"}


# --- Additional checks beyond the brief's list ---------------------------------------------


def test_me_without_device(client):
    assert client.get("/api/v1/me").json()["device"] is None


def test_dclient_sends_device(dclient, device):
    assert dclient.get("/api/v1/me").json()["device"]["id"] == device["id"]


@pytest.mark.parametrize("kind", ["machine", "connector", "shortcut", "", "BROWSER", 3, None,
                                  [], ["browser"], {}, {"browser": 1}])
def test_bad_kind(client, kind):
    r = _create(client, kind=kind)
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_kind"


@pytest.mark.parametrize("name", ["", "   ", "x" * 65, 7, None, [], ["A"], {}, {"A": 1}])
def test_bad_name(client, name):
    r = _create(client, name=name)
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_name"


def test_name_is_stripped(client):
    assert _create(client, name="  Laptop  ").json()["name"] == "Laptop"
    assert _create(client, name="x" * 64 + "  ").status_code == 201


def test_list(client):
    a = _create(client, name="A").json()["id"]
    b = _create(client, name="B", kind="phone").json()["id"]
    devices = client.get("/api/v1/devices").json()["devices"]
    assert [(d["id"], d["name"], d["kind"]) for d in devices] == [
        (a, "A", "browser"), (b, "B", "phone")]


def test_rename(client):
    did = _create(client).json()["id"]
    r = client.patch(f"/api/v1/devices/{did}", json={"name": " Work laptop "})
    assert r.status_code == 200 and r.json() == {"id": did, "name": "Work laptop", "kind": "browser"}
    assert client.get("/api/v1/devices").json()["devices"][0]["name"] == "Work laptop"


def test_rename_to_own_name_is_fine(client):
    did = _create(client).json()["id"]
    assert client.patch(f"/api/v1/devices/{did}", json={"name": "Pixel browser"}).status_code == 200


def test_rename_conflicts(client):
    _create(client, name="A")
    did = _create(client, name="B").json()["id"]
    r = client.patch(f"/api/v1/devices/{did}", json={"name": "A"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "name_taken"
    assert client.patch(f"/api/v1/devices/{did}", json={"name": ""}).json()["error"]["code"] == (
        "bad_name")


@pytest.mark.parametrize("did", ["01" + "0" * 24, "nope"])
def test_rename_unknown(client, did):
    r = client.patch(f"/api/v1/devices/{did}", json={"name": "X"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize("platform", ["x" * 65, 7, None, [], ["android"], {}, {"a": 1}])
def test_bad_platform(client, platform):
    r = _create(client, platform=platform)
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_platform"


@pytest.mark.parametrize("name", [[], {"A": 1}])
def test_rename_with_non_string_name(client, name):
    did = _create(client).json()["id"]
    r = client.patch(f"/api/v1/devices/{did}", json={"name": name})
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_name"


def test_browser_rename_is_unique_without_case(client, device):
    other = client.post("/api/v1/devices", json={"name": "Second", "kind": "browser"}).json()
    r = client.patch(f"/api/v1/devices/{other['id']}", json={"name": "TEST BROWSER"})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "name_taken")
    assert client.patch(f"/api/v1/devices/{device['id']}",
                        json={"name": "TEST BROWSER"}).status_code == 200


def test_a_machine_keeps_its_name(client, machine, device):
    r = client.patch(f"/api/v1/devices/{machine.device['id']}", json={"name": "My Box: home"})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "machine_name_fixed")
    assert r.json()["error"]["message"] == "A machine keeps the name it was enrolled with."
    names = {d["id"]: d["name"] for d in client.get("/api/v1/devices").json()["devices"]}
    assert names[machine.device["id"]] == "lark-dev"
    r = client.patch(f"/api/v1/devices/{device['id']}", json={"name": "Kitchen"})
    assert r.status_code == 200 and r.json()["name"] == "Kitchen"


def _device_updates(conn):
    return [r[0] for r in conn.execute(
        "SELECT device_id FROM events WHERE type = 'device.updated' ORDER BY seq")]


def test_registering_a_browser_appends_one_device_update(client, conn):
    did = _create(client).json()["id"]
    assert _device_updates(conn) == [did]
    assert _create(client).status_code == 409  # a refusal appends nothing
    assert _device_updates(conn) == [did]


def test_renaming_a_browser_appends_one_device_update(client, conn):
    did = _create(client).json()["id"]
    other = _create(client, name="Other").json()["id"]
    assert client.patch(f"/api/v1/devices/{did}", json={"name": "Work laptop"}).status_code == 200
    assert _device_updates(conn) == [did, other, did]
    assert client.patch(f"/api/v1/devices/{did}", json={"name": "Other"}).status_code == 409
    assert _device_updates(conn) == [did, other, did]


def test_the_connector_is_listed_by_its_kind_while_on(client, conn):
    from drop.common.timeutil import now_utc
    from drop.server import connector
    from drop.server.events import EventLog

    cid = connector.mint(conn, EventLog(conn), now_utc()).connector["id"]
    listed = {d["id"]: d for d in client.get("/api/v1/devices").json()["devices"]}
    assert listed[cid]["kind"] == "connector" and listed[cid]["name"] == "Claude (claude.ai)"
    assert listed[cid]["online"] is None and listed[cid]["agent"] is None
    assert "token_hash" not in listed[cid]
    connector.revoke(conn, EventLog(conn), now_utc())
    assert cid not in {d["id"] for d in client.get("/api/v1/devices").json()["devices"]}


def test_a_name_like_the_connectors_but_longer_is_fine(client):
    for name in ("Claude", "Claude (claude.ai) 2", "Claude claude.ai"):
        assert _create(client, name=name).status_code == 201, name


# --- M4 amendment A6: phones and browsers can be removed -----------------------------------


def _add_subscription(conn, device_id):
    from drop.common.ids import new_id

    conn.execute("INSERT INTO push_subscriptions (id, device_id, endpoint, p256dh, auth,"
                 " created_at) VALUES (?, ?, ?, 'p', 'a', '2026-12-15T00:00:00Z')",
                 (new_id(), device_id, f"https://fcm.googleapis.com/fcm/send/{device_id}"))


def _updates(conn, device_id):
    return conn.execute("SELECT count(*) FROM events WHERE type = 'device.updated'"
                        " AND device_id = ?", (device_id,)).fetchone()[0]


def test_phone_can_be_removed_and_loses_push(client, conn):
    phone = _create(client, "Pixel", kind="phone").json()["id"]
    _add_subscription(conn, phone)
    before = _updates(conn, phone)
    r = client.delete(f"/api/v1/devices/{phone}")
    listed = {d["id"] for d in client.get("/api/v1/devices").json()["devices"]}
    subs = conn.execute("SELECT count(*) FROM push_subscriptions").fetchone()[0]
    assert (r.status_code, phone in listed, subs, _updates(conn, phone) - before) == (
        204, False, 0, 1)


def test_browser_can_be_removed(client, device, conn):
    r = client.delete(f"/api/v1/devices/{device['id']}")
    row = conn.execute("SELECT name, revoked_at FROM devices WHERE id = ?",
                       (device["id"],)).fetchone()
    assert (r.status_code, row["name"], row["revoked_at"] is not None) == (
        204, "Test browser", True)
    assert client.delete(f"/api/v1/devices/{device['id']}").status_code == 404


def test_removed_browser_header_counts_as_no_device(client, dclient, device):
    client.delete(f"/api/v1/devices/{device['id']}")
    assert dclient.get("/api/v1/me").json()["device"] is None
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": "hi"})
    assert (r.status_code, r.json()["error"]["code"]) == (428, "device_required")
    # it registers again, under its old name (final fix wave F3)
    again = _create(client, "Test browser")
    assert again.status_code == 201 and again.json()["id"] != device["id"]


# --- final fix wave F3: removing a phone or browser frees its name ------------------------------


@pytest.mark.parametrize("kind", ["phone", "browser"])
def test_removed_phone_or_browser_frees_its_name(client, conn, kind):
    old = _create(client, "iPhone – app", kind=kind).json()["id"]
    item = client.post("/api/v1/items", json={"kind": "text", "text": "hi"},
                       headers={"X-Drop-Device": old}).json()["id"]
    assert client.delete(f"/api/v1/devices/{old}").status_code == 204
    # until the name is used again, the removed row keeps it
    sender = client.get(f"/api/v1/items/{item}").json()["sender"]
    assert sender == {"id": old, "name": "iPhone – app", "kind": kind}
    again = _create(client, "iPhone – app", kind=kind)
    assert again.status_code == 201, again.text
    # then what it sent is told apart from the new device by the end of its id, as 0004 renames
    sender = client.get(f"/api/v1/items/{item}").json()["sender"]
    assert sender == {"id": old, "name": f"iPhone – app ({old[-4:]})", "kind": kind}
    # still one live holder at a time, ignoring case
    taken = _create(client, "IPHONE – APP", kind="browser")
    assert (taken.status_code, taken.json()["error"]["code"]) == (409, "name_taken")
    # removed again: the name is free a third time
    second = again.json()["id"]
    assert client.delete(f"/api/v1/devices/{second}").status_code == 204
    assert _create(client, "iphone – app", kind=kind).status_code == 201
    names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM devices")}
    assert (names[old], names[second]) == (f"iPhone – app ({old[-4:]})",
                                           f"iPhone – app ({second[-4:]})")


def test_freeing_a_name_takes_the_whole_id_when_the_short_suffix_is_taken(client, conn):
    old = _create(client, "Pixel", kind="phone").json()["id"]
    client.delete(f"/api/v1/devices/{old}")
    assert _create(client, f"pixel ({old[-4:]})", kind="browser").status_code == 201
    assert _create(client, "Pixel", kind="phone").status_code == 201
    name = conn.execute("SELECT name FROM devices WHERE id = ?", (old,)).fetchone()[0]
    assert name == f"Pixel ({old})"


def test_a_removed_phones_name_can_be_taken_by_a_rename(client):
    old = _create(client, "Pixel", kind="phone").json()["id"]
    other = _create(client, "Tablet", kind="phone").json()["id"]
    client.delete(f"/api/v1/devices/{old}")
    r = client.patch(f"/api/v1/devices/{other}", json={"name": "Pixel"})
    assert (r.status_code, r.json()["name"]) == (200, "Pixel")


def test_a_removed_machines_name_stays_taken_for_browsers(client, conn, machine):
    client.delete(f"/api/v1/devices/{machine.device['id']}")
    r = _create(client, "Lark-Dev", kind="phone")
    assert (r.status_code, r.json()["error"]["code"]) == (409, "name_taken")
    renamed = _create(client, "Pixel", kind="phone").json()["id"]
    r = client.patch(f"/api/v1/devices/{renamed}", json={"name": "lark-dev"})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "name_taken")
    row = conn.execute("SELECT name FROM devices WHERE id = ?", (machine.device["id"],)).fetchone()
    assert row["name"] == "lark-dev"


def test_removed_phone_open_notify_is_cancelled_and_items_keep_target(client, conn, events):
    from drop.common.ids import new_id

    phone = _create(client, "Pixel", kind="phone").json()["id"]
    item = new_id()
    conn.execute("INSERT INTO items (id, kind, title, body_text, sender_device_id, origin,"
                 " created_at, target_device_id) VALUES (?, 'text', '', 'x', NULL, 'web',"
                 " '2026-12-15T00:00:00Z', ?)", (item, phone))
    conn.execute("INSERT INTO deliveries (id, item_id, target_device_id, mode, status,"
                 " requested_via, created_at, updated_at) VALUES (?, ?, ?, 'notify', 'pending',"
                 " 'web', '2026-12-15T00:00:00Z', '2026-12-15T00:00:00Z')",
                 (new_id(), item, phone))
    client.delete(f"/api/v1/devices/{phone}")
    status = conn.execute("SELECT status, error_code, error_message FROM deliveries").fetchone()
    target = client.get(f"/api/v1/items/{item}").json()["target_device"]
    assert tuple(status) == ("cancelled", "revoked", "The device was removed.")
    assert target == {"id": phone, "name": "Pixel", "kind": "phone"}


def test_connector_and_shortcut_rows_cannot_be_removed_this_way(client, conn):
    connector = client.post("/api/v1/connector/token", json={}).json()["connector"]["id"]
    shortcut = client.post("/api/v1/shortcut/token", json={}).json()["shortcut"]["id"]
    for did, word in ((connector, "Claude connector"), (shortcut, "iPhone Shortcut")):
        r = client.delete(f"/api/v1/devices/{did}")
        error = r.json()["error"]
        assert (r.status_code, error["code"], word in error["message"]) == (
            409, "not_removable", True)
    live = conn.execute("SELECT count(*) FROM devices WHERE revoked_at IS NULL"
                        " AND kind IN ('connector', 'shortcut')").fetchone()[0]
    assert live == 2
