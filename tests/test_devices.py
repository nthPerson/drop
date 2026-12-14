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
