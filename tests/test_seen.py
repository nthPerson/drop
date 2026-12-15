from starlette.testclient import TestClient

from drop.common.ids import new_id


def _notified(dclient, machine):
    """An item delivered (notify) to the machine `lark-dev`; its id."""
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": "Parking code is 4471#",
        "deliver": {"to": machine.device["id"], "mode": "notify"}})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _as(app, machine):
    return TestClient(app, headers={"Origin": "https://drop.test", "X-Drop-Device": machine.device["id"]})


def test_for_this_device_and_seen_follow_the_viewer(app, client, dclient, device, machine, conn, events):
    item_id = _notified(dclient, machine)
    as_machine = _as(app, machine)
    mine = as_machine.get(f"/api/v1/items/{item_id}").json()
    assert (mine["for_this_device"], mine["seen"]) == (True, False)
    assert as_machine.get("/api/v1/me").json()["counts"]["unread"] == 1
    other = dclient.get(f"/api/v1/items/{item_id}").json()
    assert (other["for_this_device"], other["seen"]) == (False, False)
    r = as_machine.put(f"/api/v1/items/{item_id}/seen", json={})
    first = r.json()["seen_at"]
    assert as_machine.put(f"/api/v1/items/{item_id}/seen", json={}).json()["seen_at"] == first
    assert as_machine.get("/api/v1/me").json()["counts"]["unread"] == 0
    assert conn.execute("SELECT count(*) FROM events WHERE type='item.seen'").fetchone()[0] == 1

    assert r.json() == {"item_id": item_id, "seen_at": first}
    listed = as_machine.get("/api/v1/items").json()["items"][0]
    assert (listed["for_this_device"], listed["seen"]) == (True, True)
    assert dclient.get("/api/v1/me").json()["counts"]["unread"] == 0
    row = conn.execute("SELECT item_id, device_id FROM events WHERE type='item.seen'").fetchone()
    assert tuple(row) == (item_id, machine.device["id"])


def test_a_cancelled_delivery_is_not_for_this_device(app, dclient, machine):
    item_id = _notified(dclient, machine)
    (d,) = dclient.get(f"/api/v1/items/{item_id}").json()["deliveries"]
    assert dclient.post(f"/api/v1/deliveries/{d['id']}/cancel", json={}).status_code == 200
    as_machine = _as(app, machine)
    got = as_machine.get(f"/api/v1/items/{item_id}").json()
    assert (got["for_this_device"], got["seen"]) == (False, False)
    assert as_machine.get("/api/v1/me").json()["counts"]["unread"] == 0
    # seen is recorded all the same, but means nothing while the item is not for this device
    assert as_machine.put(f"/api/v1/items/{item_id}/seen", json={}).status_code == 200
    assert as_machine.get(f"/api/v1/items/{item_id}").json()["seen"] is False


def test_a_deleted_item_is_not_unread(app, dclient, machine):
    item_id = _notified(dclient, machine)
    as_machine = _as(app, machine)
    assert as_machine.get("/api/v1/me").json()["counts"]["unread"] == 1
    assert dclient.delete(f"/api/v1/items/{item_id}").status_code == 204
    assert as_machine.get("/api/v1/me").json()["counts"]["unread"] == 0
    r = as_machine.put(f"/api/v1/items/{item_id}/seen", json={})
    assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found")


def test_seen_needs_a_device(client):
    r = client.put(f"/api/v1/items/{new_id()}/seen", json={})
    assert (r.status_code, r.json()["error"]["code"]) == (428, "device_required")
