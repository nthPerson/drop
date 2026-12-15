from datetime import timedelta

from drop.common.ids import new_id
from drop.common.timeutil import now_utc, to_iso
from drop.server import deliveries as dl
from drop.server.sweeper import sweep


def _machine_id(dclient):
    return next(d["id"] for d in dclient.get("/api/v1/devices").json()["devices"] if d["name"] == "lark-dev")

def test_item_and_delivery_are_created_together(dclient, machine, upload_bytes):
    sha = upload_bytes(dclient, b"pdf")
    body = {"kind": "file", "entries": [{"path": "r.pdf", "sha256": sha, "size": 3}],
            "deliver": {"to": _machine_id(dclient), "mode": "folder", "root": "inbox", "sub": "receipts"}}
    item = dclient.post("/api/v1/items", json=body).json()
    (d,) = item["deliveries"]
    assert (d["status"], d["root"], d["sub"], d["requested_via"]) == ("pending", "inbox", "receipts", "web")
    assert item["target_device"]["name"] == "lark-dev"

def test_a_bad_destination_creates_no_item(dclient, machine, conn):
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": "x",
        "deliver": {"to": _machine_id(dclient), "mode": "folder", "root": "desktop"}})
    assert (r.status_code, r.json()["error"]["code"], r.json()["error"]["roots"]) == (422, "unknown_root", ["inbox", "downloads"])
    assert dclient.get("/api/v1/items").json()["items"] == []
    assert conn.execute("SELECT count(*) FROM events WHERE type IN"
                        " ('item.created', 'delivery.created')").fetchone()[0] == 0

def test_text_with_notify(dclient, machine):
    item = dclient.post("/api/v1/items", json={"kind": "text", "text": "Parking code is 4471#",
        "deliver": {"to": _machine_id(dclient), "mode": "notify"}}).json()
    assert item["deliveries"][0]["mode"] == "notify" and item["deliveries"][0]["root"] is None

def test_deliver_an_existing_item_from_each_listener(dclient, mclient, machine):
    item = dclient.post("/api/v1/items", json={"kind": "text", "text": "t"}).json()
    dest = {"to": _machine_id(dclient), "mode": "folder", "root": "inbox"}
    w = dclient.post(f"/api/v1/items/{item['id']}/deliveries", json=dest)
    t = mclient.post(f"/api/v1/items/{item['id']}/deliveries", json=dest)
    assert (w.status_code, t.status_code) == (201, 201)
    assert (w.json()["delivery"]["requested_via"], t.json()["delivery"]["requested_via"]) == ("web", "cli")
    assert t.json()["delivery"]["requested_by"]["name"] == "lark-dev"
    assert [d["id"] for d in t.json()["item"]["deliveries"]] == [w.json()["delivery"]["id"], t.json()["delivery"]["id"]]


def _sent(dclient, text="t", **dest):
    """A text item delivered to lark-dev (into its inbox unless `dest` says otherwise)."""
    deliver = {"to": _machine_id(dclient), "mode": "folder", "root": "inbox", **dest}
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": text, "deliver": deliver})
    assert r.status_code == 201, r.text
    return r.json()


def test_list_carries_receipts(dclient, machine):
    item = _sent(dclient)
    listed = dclient.get("/api/v1/items").json()["items"][0]
    read = dclient.get(f"/api/v1/items/{item['id']}").json()
    assert listed["deliveries"] == read["deliveries"] == item["deliveries"]
    assert len(listed["deliveries"]) == 1
    assert listed["target_device"] == read["target_device"] == {
        "id": machine.device["id"], "name": "lark-dev", "kind": "machine"}


def test_deleting_an_item_cancels_open_deliveries(dclient, machine, conn, device):
    item = _sent(dclient)
    (d,) = item["deliveries"]
    assert dclient.delete(f"/api/v1/items/{item['id']}").status_code == 204
    got = dclient.get(f"/api/v1/deliveries/{d['id']}").json()
    assert got["status"] == "cancelled"
    assert got["error"] == {"code": "item_deleted", "message": "The item was deleted."}
    rows = conn.execute("SELECT type, actor FROM events WHERE item_id = ? AND type IN"
                        " ('item.deleted', 'delivery.cancelled') ORDER BY seq", (item["id"],))
    assert [tuple(r) for r in rows] == [("item.deleted", ""), ("delivery.cancelled", device["id"])]


def test_retry_cancel_dismiss_routes(dclient, machine, conn, events, device):
    (d,) = _sent(dclient)["deliveries"]
    base = f"/api/v1/deliveries/{d['id']}"

    def code(r):
        return r.status_code, r.json()["error"]["code"]
    assert code(dclient.put(f"{base}/dismissed", json={})) == (409, "not_final")
    assert code(dclient.post(f"{base}/retry", json={})) == (409, "not_retryable")
    r = dclient.post(f"{base}/cancel", json={})
    assert r.status_code == 200
    assert (r.json()["status"], r.json()["error"]["code"]) == ("cancelled", "cancelled")
    assert code(dclient.post(f"{base}/cancel", json={})) == (409, "not_cancellable")
    assert code(dclient.post(f"{base}/retry", json={})) == (409, "not_retryable")
    r = dclient.put(f"{base}/dismissed", json={})
    assert (r.status_code, r.json()["dismissed"]) == (200, True)

    (f,) = _sent(dclient)["deliveries"]
    _, claim = dl.claim(conn, events, f["id"], machine.device["id"], now_utc())
    dl.fail(conn, events, f["id"], machine.device["id"], claim, "denied", "No.", now_utc())
    r = dclient.post(f"/api/v1/deliveries/{f['id']}/retry", json={})
    assert r.status_code == 200
    assert (r.json()["status"], r.json()["attempt"], r.json()["error"]) == ("pending", 2, None)
    rows = conn.execute("SELECT type, actor FROM events WHERE type IN"
                        " ('delivery.cancelled', 'delivery.requeued') ORDER BY seq")
    assert [tuple(r) for r in rows] == [("delivery.cancelled", device["id"]),
                                        ("delivery.requeued", device["id"])]

    for method, suffix in (("post", "/retry"), ("post", "/cancel"), ("put", "/dismissed"),
                           ("get", "")):
        for missing in (new_id(), "nope"):
            kw = {} if method == "get" else {"json": {}}
            r = getattr(dclient, method)(f"/api/v1/deliveries/{missing}{suffix}", **kw)
            assert code(r) == (404, "not_found"), (method, suffix, missing)


def test_list_deliveries_by_target_and_expired(dclient, machine, conn, events, blobs):
    older = _sent(dclient)["deliveries"][0]
    newer = _sent(dclient)["deliveries"][0]
    target = machine.device["id"]
    page = dclient.get(f"/api/v1/deliveries?target={target}&limit=1").json()
    assert [d["id"] for d in page["deliveries"]] == [newer["id"]]
    assert page["next_before"] == newer["id"]
    page = dclient.get(f"/api/v1/deliveries?target={target}&limit=1"
                       f"&before={page['next_before']}").json()
    assert [d["id"] for d in page["deliveries"]] == [older["id"]]
    assert page["next_before"] is None
    assert dclient.get(f"/api/v1/deliveries?target={new_id()}").json() == {
        "deliveries": [], "next_before": None}

    gone = _sent(dclient, text="Parking code")
    now = now_utc()
    conn.execute("UPDATE items SET expires_at = ? WHERE id = ?", (to_iso(now), gone["id"]))
    sweep(conn, blobs, events, now)
    assert sweep(conn, blobs, events, now + timedelta(hours=25))["purged"] == 1
    page = dclient.get("/api/v1/deliveries?status=expired&dismissed=false").json()
    (expired,) = page["deliveries"]
    assert (expired["id"], expired["item_id"], expired["item_label"], expired["status"]) == (
        gone["deliveries"][0]["id"], None, "Parking code", "expired")
    assert dclient.get("/api/v1/deliveries?status=pending,expired").json()["deliveries"] == [
        expired, newer, older]
    assert dclient.get("/api/v1/deliveries?status=expired&dismissed=true").json()[
        "deliveries"] == []

    for query, error in (("target=nope", "bad_target"), ("status=nope", "bad_status"),
                         ("status=pending,", "bad_status"), ("before=nope", "bad_before")):
        r = dclient.get(f"/api/v1/deliveries?{query}")
        assert (r.status_code, r.json()["error"]["code"]) == (422, error), query
    assert "machines" not in dclient.get("/api/v1/deliveries?target=nope").json()["error"]


def test_delivering_a_deleted_item_is_404(dclient, machine):
    item = dclient.post("/api/v1/items", json={"kind": "text", "text": "t"}).json()
    assert dclient.delete(f"/api/v1/items/{item['id']}").status_code == 204
    r = dclient.post(f"/api/v1/items/{item['id']}/deliveries",
                     json={"to": _machine_id(dclient), "mode": "notify"})
    assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found")


def test_the_first_target_stays_the_items_target(dclient, machine, other_machine):
    item = _sent(dclient)
    r = dclient.post(f"/api/v1/items/{item['id']}/deliveries",
                     json={"to": other_machine.device["id"], "mode": "notify"})
    assert r.status_code == 201
    assert r.json()["item"]["target_device"]["name"] == "lark-dev"
    assert dclient.get(f"/api/v1/items/{item['id']}").json()["target_device"]["name"] == "lark-dev"
    assert [d["target"]["name"] for d in r.json()["item"]["deliveries"]] == ["lark-dev", "thinkpad"]


def test_a_destination_of_the_wrong_shape_creates_no_item(dclient, machine):
    for deliver in (None, "lark-dev", {"to": _machine_id(dclient)}):
        r = dclient.post("/api/v1/items", json={"kind": "text", "text": "x", "deliver": deliver})
        assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_destination"), deliver
    assert dclient.get("/api/v1/items").json()["items"] == []


def test_an_item_delivered_through_t_is_requested_by_the_machine(mclient, machine, other_machine):
    r = mclient.post("/api/v1/items", json={"kind": "text", "text": "t",
        "deliver": {"to": other_machine.device["id"], "mode": "notify"}})
    assert r.status_code == 201, r.text
    (d,) = r.json()["deliveries"]
    assert d["requested_via"] == "cli"
    assert d["requested_by"] == machine.device
    assert d["target"] == other_machine.device


def test_deliver_from_an_origin_without_deliveries_is_refused(app, dclient, machine, conn):
    # No listener sets such an origin yet (`share` is the phone's, M4): set it as T sets `cli`.
    app.state.item_origin = "share"
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": "x",
        "deliver": {"to": machine.device["id"], "mode": "notify"}})
    assert r.status_code == 422
    assert set(r.json()) == {"error"} and r.json()["error"]["code"] == "cannot_deliver"
    assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 0
    # without a delivery the item is taken
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": "x"})
    assert (r.status_code, r.json()["origin"]) == (201, "share")


def test_list_pages_cut_long_rename_lists(dclient, machine, conn):
    import json

    item = _sent(dclient)
    (d,) = item["deliveries"]
    placed = [f"f{i}.txt" for i in range(150)]
    renames = [{"from": f"f{i}?.txt", "to": f"f{i}.txt"} for i in range(150)]
    conn.execute("UPDATE deliveries SET status = 'delivered', result = ? WHERE id = ?",
                 (json.dumps({"path": "/home/o/Drop", "placed": placed, "renames": renames}),
                  d["id"]))
    listed = dclient.get("/api/v1/items").json()["items"][0]["deliveries"][0]["result"]
    assert listed["renames"] == renames[:100] and listed["placed"] == placed
    assert dclient.get(f"/api/v1/items/{item['id']}").json()["deliveries"][0]["result"][
        "renames"] == renames
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["result"]["renames"] == renames
    page = dclient.get(f"/api/v1/deliveries?target={machine.device['id']}").json()
    assert page["deliveries"][0]["result"]["renames"] == renames
    r = dclient.put(f"/api/v1/deliveries/{d['id']}/dismissed", json={})
    assert r.json()["result"]["renames"] == renames


def test_delivering_an_item_from_an_origin_without_deliveries_is_refused(app, dclient, machine,
                                                                        conn):
    item = dclient.post("/api/v1/items", json={"kind": "text", "text": "t"}).json()
    app.state.item_origin = "share"  # as in the test above: no listener sets it yet
    r = dclient.post(f"/api/v1/items/{item['id']}/deliveries",
                     json={"to": machine.device["id"], "mode": "notify"})
    assert (r.status_code, r.json()["error"]["code"]) == (422, "cannot_deliver")
    assert set(r.json()) == {"error"}
    assert conn.execute("SELECT count(*) FROM deliveries").fetchone()[0] == 0


def test_item_for_phone_is_for_this_device_there(app, client, dclient):
    from starlette.testclient import TestClient

    phone = client.post("/api/v1/devices", json={"name": "Phone", "kind": "phone",
                                                 "platform": "t"}).json()["id"]
    item = dclient.post("/api/v1/items", json={"kind": "text", "text": "t"}).json()
    r = dclient.post(f"/api/v1/items/{item['id']}/deliveries", json={"to": phone, "mode": "notify"})
    assert r.status_code == 201, r.text
    with TestClient(app, headers={"Origin": "https://drop.test", "X-Drop-Device": phone}) as p:
        seen = p.get(f"/api/v1/items/{item['id']}").json()
    assert (seen["for_this_device"], r.json()["delivery"]["status"]) == (True, "delivered")
