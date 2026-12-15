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
