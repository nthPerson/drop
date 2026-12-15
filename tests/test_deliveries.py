import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from drop.common.ids import is_id, new_id
from drop.common.timeutil import to_iso
from drop.server import db
from drop.server import deliveries as dl
from drop.server.deliveries import Destination
from drop.server.errors import ApiError
from drop.server.events import EventLog
from drop.server.sweeper import sweep

T0 = datetime(2026, 12, 15, 12, tzinfo=UTC)


def _item(dclient):
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": "hello"})
    assert r.status_code == 201, r.text
    return r.json()


def dest(machine, device=None, *, to=None, mode="folder", root=None, sub=""):
    if to == "browser":
        target = device["id"]
    elif to == "unknown":
        target = new_id()
    else:
        target = machine.device["id"]
    return Destination(target_id=target, mode=mode, root=root, sub=sub)


def _pending(conn, events, dclient, machine, *, item=None, **kw):
    item = item or _item(dclient)
    return dl.create_delivery(conn, events, item_id=item["id"],
                              dest=dest(machine, root="inbox", **kw),
                              requested_by=None, requested_via="web", now=T0)


def _types(conn):
    return [r[0] for r in conn.execute(
        "SELECT type FROM events WHERE type LIKE 'delivery.%' ORDER BY seq")]


def test_migration_adds_deliveries_seen_and_agent_state(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(devices)")}
    assert "agent_state" in cols
    latest = max(v for v, _ in db._migration_files())  # Task 3a adds 0004: never pin the number
    assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == latest
    assert conn.execute("SELECT 1 FROM schema_version WHERE version = 3").fetchone()


def test_create_claim_complete(conn, events, dclient, machine):
    item = _item(dclient)
    d = dl.create_delivery(conn, events, item_id=item["id"], dest=dest(machine, root="inbox"),
                           requested_by=None, requested_via="web", now=T0)
    assert (d["status"], d["attempt"], d["root"], d["sub"], d["target"]["name"]) == (
        "pending", 1, "inbox", "", "lark-dev")
    got, claim = dl.claim(conn, events, d["id"], machine.device["id"], T0)
    assert got["status"] == "claimed" and is_id(claim)
    done = dl.complete(conn, events, d["id"], machine.device["id"], claim,
                       {"path": "/h/Drop/x.txt", "placed": ["x.txt"], "renames": []}, T0)
    assert done["status"] == "delivered" and done["result"]["placed"] == ["x.txt"]
    rows = conn.execute(
        "SELECT type, device_id FROM events WHERE type LIKE 'delivery.%' ORDER BY seq").fetchall()
    assert [tuple(r) for r in rows] == [("delivery.created", machine.device["id"]),
        ("delivery.claimed", machine.device["id"]), ("delivery.delivered", machine.device["id"])]


def test_delivery_json_is_the_c1_shape(conn, events, dclient, machine, device):
    item = _item(dclient)
    d = dl.create_delivery(conn, events, item_id=item["id"],
                           dest=dest(machine, root="downloads", sub="receipts"),
                           requested_by=device["id"], requested_via="web", now=T0)
    assert set(d) == {"id", "item_id", "item_label", "target", "mode", "root", "sub", "status",
                      "attempt", "requested_via", "requested_by", "created_at", "updated_at",
                      "result", "error", "dismissed"}
    assert d["item_id"] == item["id"] and d["item_label"] == "hello"
    assert d["target"] == machine.device
    assert d["requested_by"] == {"id": device["id"], "name": device["name"], "kind": "browser"}
    assert (d["mode"], d["root"], d["sub"], d["requested_via"]) == (
        "folder", "downloads", "receipts", "web")
    assert d["created_at"] == d["updated_at"] == to_iso(T0)
    assert (d["result"], d["error"], d["dismissed"]) == (None, None, False)
    assert dl.delivery_json(conn, d["id"]) == d
    row = conn.execute("SELECT target_device_id FROM items WHERE id = ?", (item["id"],)).fetchone()
    assert row[0] == machine.device["id"]
    detail = json.loads(conn.execute(
        "SELECT detail FROM events WHERE type = 'delivery.created'").fetchone()[0])
    assert detail == {"delivery": d["id"], "status": "pending"}


def test_first_target_stays_the_items_target(conn, events, dclient, machine, other_machine):
    item = _item(dclient)
    _pending(conn, events, dclient, machine, item=item)
    dl.create_delivery(conn, events, item_id=item["id"],
                       dest=Destination(other_machine.device["id"], "notify"),
                       requested_by=None, requested_via="web", now=T0)
    row = conn.execute("SELECT target_device_id FROM items WHERE id = ?", (item["id"],)).fetchone()
    assert row[0] == machine.device["id"]


def test_missing_or_deleted_item_is_404(conn, events, dclient, machine):
    for item_id in (new_id(), "not-an-id"):
        with pytest.raises(ApiError) as e:
            dl.create_delivery(conn, events, item_id=item_id, dest=dest(machine, root="inbox"),
                               requested_by=None, requested_via="web", now=T0)
        assert (e.value.status, e.value.code) == (404, "not_found")
    item = _item(dclient)
    assert dclient.delete(f"/api/v1/items/{item['id']}").status_code == 204
    with pytest.raises(ApiError) as e:
        _pending(conn, events, dclient, machine, item=item)
    assert e.value.code == "not_found"
    assert conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0] == 0


def test_claim_is_atomic_under_threads(settings, conn, events, dclient, machine):
    d = _pending(conn, events, dclient, machine)

    def one(_):
        c = db.connect(settings.data_dir / "drop.db")
        try:
            return dl.claim(c, EventLog(c), d["id"], machine.device["id"], T0)[1]
        except ApiError as e:
            return e.code
        finally:
            c.close()
    with ThreadPoolExecutor(8) as pool:
        out = list(pool.map(one, range(8)))
    assert sum(is_id(x) for x in out) == 1 and out.count("not_pending") == 7


def test_claim_of_a_claimed_delivery_names_its_status(conn, events, dclient, machine):
    d = _pending(conn, events, dclient, machine)
    dl.claim(conn, events, d["id"], machine.device["id"], T0)
    with pytest.raises(ApiError) as e:
        dl.claim(conn, events, d["id"], machine.device["id"], T0)
    assert (e.value.status, e.value.code, e.value.extra) == (409, "not_pending",
                                                              {"status": "claimed"})


def test_another_machines_delivery_is_404(conn, events, dclient, machine, other_machine):
    d = _pending(conn, events, dclient, machine)
    other = other_machine.device["id"]
    with pytest.raises(ApiError) as e:
        dl.claim(conn, events, d["id"], other, T0)
    assert (e.value.status, e.value.code) == (404, "not_found")
    _, claim = dl.claim(conn, events, d["id"], machine.device["id"], T0)
    for call in (lambda: dl.complete(conn, events, d["id"], other, claim, None, T0),
                 lambda: dl.fail(conn, events, d["id"], other, claim, "denied", "No.", T0),
                 lambda: dl.renew(conn, d["id"], other, claim, 1, T0)):
        with pytest.raises(ApiError) as e:
            call()
        assert (e.value.status, e.value.code) == (404, "not_found")
    assert dl.delivery_json(conn, d["id"])["status"] == "claimed"
    with pytest.raises(ApiError) as e:
        dl.claim(conn, events, new_id(), machine.device["id"], T0)
    assert e.value.code == "not_found"


def test_complete_needs_the_current_claim(conn, events, dclient, machine):
    d = _pending(conn, events, dclient, machine)
    dl.claim(conn, events, d["id"], machine.device["id"], T0)
    with pytest.raises(ApiError) as e:
        dl.complete(conn, events, d["id"], machine.device["id"], new_id(), None, T0)
    assert (e.value.status, e.value.code, e.value.extra) == (409, "not_claimed",
                                                              {"status": "claimed"})
    assert dl.delivery_json(conn, d["id"])["status"] == "claimed"


def test_complete_of_a_pending_delivery_is_refused(conn, events, dclient, machine):
    d = _pending(conn, events, dclient, machine)
    with pytest.raises(ApiError) as e:
        dl.fail(conn, events, d["id"], machine.device["id"], new_id(), "denied", "No.", T0)
    assert (e.value.code, e.value.extra) == ("not_claimed", {"status": "pending"})


def test_stale_claim_returns_to_pending_after_ten_minutes(conn, events, dclient, machine):
    d = _pending(conn, events, dclient, machine)
    _, claim = dl.claim(conn, events, d["id"], machine.device["id"], T0)
    assert dl.pending_for(conn, events, machine.device["id"],
                          T0 + timedelta(minutes=9, seconds=59)) == []
    again = dl.pending_for(conn, events, machine.device["id"], T0 + timedelta(minutes=10))
    assert [x["id"] for x in again] == [d["id"]] and again[0]["attempt"] == 1
    with pytest.raises(ApiError) as e:
        dl.complete(conn, events, d["id"], machine.device["id"], claim, None,
                    T0 + timedelta(minutes=10))
    assert e.value.code == "not_claimed"
    assert _types(conn)[-1] == "delivery.requeued"


def test_a_stale_claim_cannot_complete_even_before_it_is_requeued(conn, events, dclient, machine):
    d = _pending(conn, events, dclient, machine)
    _, claim = dl.claim(conn, events, d["id"], machine.device["id"], T0)
    with pytest.raises(ApiError) as e:
        dl.complete(conn, events, d["id"], machine.device["id"], claim, None,
                    T0 + timedelta(minutes=10))
    assert (e.value.code, e.value.extra) == ("not_claimed", {"status": "claimed"})


def test_claim_requeues_the_machines_stale_claims_first(conn, events, dclient, machine):
    d = _pending(conn, events, dclient, machine)
    _, first = dl.claim(conn, events, d["id"], machine.device["id"], T0)
    got, second = dl.claim(conn, events, d["id"], machine.device["id"], T0 + timedelta(minutes=10))
    assert got["status"] == "claimed" and second != first and got["attempt"] == 1


def test_renew_keeps_a_slow_claim(conn, events, dclient, machine):
    d = _pending(conn, events, dclient, machine)
    _, claim = dl.claim(conn, events, d["id"], machine.device["id"], T0)
    dl.renew(conn, d["id"], machine.device["id"], claim, 4096, T0 + timedelta(minutes=9))
    assert dl.pending_for(conn, events, machine.device["id"], T0 + timedelta(minutes=15)) == []
    assert dl.delivery_json(conn, d["id"])["status"] == "claimed"
    row = conn.execute("SELECT progress_bytes FROM deliveries WHERE id = ?", (d["id"],)).fetchone()
    assert row[0] == 4096
    with pytest.raises(ApiError) as e:
        dl.renew(conn, d["id"], machine.device["id"], new_id(), 1, T0 + timedelta(minutes=15))
    assert (e.value.code, e.value.extra) == ("not_claimed", {"status": "claimed"})


def test_fail_then_retry(conn, events, dclient, machine):
    d = _pending(conn, events, dclient, machine)
    _, claim = dl.claim(conn, events, d["id"], machine.device["id"], T0)
    later = T0 + timedelta(minutes=1)
    failed = dl.fail(conn, events, d["id"], machine.device["id"], claim, "denied",
                     "The folder is not writable.", later)
    assert failed["status"] == "failed"
    assert failed["error"] == {"code": "denied", "message": "The folder is not writable."}
    assert failed["updated_at"] == to_iso(later)
    row = conn.execute("SELECT finished_at FROM deliveries WHERE id = ?", (d["id"],)).fetchone()
    assert row[0] == to_iso(later)
    again = dl.retry(conn, events, d["id"], T0 + timedelta(minutes=2), actor=None)
    assert (again["status"], again["attempt"], again["error"]) == ("pending", 2, None)
    row = conn.execute("SELECT finished_at, claim_id FROM deliveries WHERE id = ?",
                       (d["id"],)).fetchone()
    assert tuple(row) == (None, None)
    with pytest.raises(ApiError) as e:
        dl.retry(conn, events, d["id"], T0, actor=None)
    assert (e.value.status, e.value.code) == (409, "not_retryable")
    assert _types(conn) == ["delivery.created", "delivery.claimed", "delivery.failed",
                            "delivery.requeued"]


def test_retry_of_a_deleted_items_delivery_is_refused(conn, events, dclient, machine):
    item = _item(dclient)
    d = _pending(conn, events, dclient, machine, item=item)
    _, claim = dl.claim(conn, events, d["id"], machine.device["id"], T0)
    dl.fail(conn, events, d["id"], machine.device["id"], claim, "denied", "No.", T0)
    assert dclient.delete(f"/api/v1/items/{item['id']}").status_code == 204
    with pytest.raises(ApiError) as e:
        dl.retry(conn, events, d["id"], T0, actor=None)
    assert e.value.code == "not_retryable"


def test_cancel_and_dismiss_rules(conn, events, dclient, machine):
    d = _pending(conn, events, dclient, machine)
    with pytest.raises(ApiError) as e:
        dl.dismiss(conn, d["id"], T0)
    assert (e.value.status, e.value.code) == (409, "not_final")
    gone = dl.cancel(conn, events, d["id"], T0, actor=None)
    assert gone["status"] == "cancelled" and gone["error"]["code"] == "cancelled"
    with pytest.raises(ApiError) as e:
        dl.cancel(conn, events, d["id"], T0, actor=None)
    assert (e.value.status, e.value.code) == (409, "not_cancellable")
    assert dl.dismiss(conn, d["id"], T0)["dismissed"] is True
    assert dl.dismiss(conn, d["id"], T0)["dismissed"] is True  # twice is fine
    with pytest.raises(ApiError) as e:
        dl.cancel(conn, events, new_id(), T0, actor=None)
    assert e.value.code == "not_found"


def test_a_claimed_delivery_can_be_cancelled_and_its_claim_ends(conn, events, dclient, machine):
    d = _pending(conn, events, dclient, machine)
    _, claim = dl.claim(conn, events, d["id"], machine.device["id"], T0)
    dl.cancel(conn, events, d["id"], T0, actor=None)
    with pytest.raises(ApiError) as e:
        dl.complete(conn, events, d["id"], machine.device["id"], claim, None, T0)
    assert (e.value.code, e.value.extra) == ("not_claimed", {"status": "cancelled"})


@pytest.mark.parametrize("kw,code", [
    ({"to": "browser"}, "bad_target"), ({"to": "unknown"}, "bad_target"),
    ({"mode": "push"}, "bad_destination"), ({"mode": "notify", "root": "inbox"}, "bad_destination"),
    ({"root": "desktop"}, "unknown_root"), ({"root": "inbox", "sub": "../x"}, "bad_sub"),
    ({"root": "inbox", "sub": "D:evil"}, "bad_sub"), ({"root": "inbox", "sub": "a/CON"}, "bad_sub"),
    ({"root": "inbox", "sub": "a\u202eb"}, "bad_sub")])
def test_destination_validation(conn, events, dclient, machine, device, kw, code):
    with pytest.raises(ApiError) as e:
        dl.create_delivery(conn, events, item_id=_item(dclient)["id"],
                           dest=dest(machine, device, **kw),
                           requested_by=None, requested_via="web", now=T0)
    assert (e.value.status, e.value.code) == (422, code)
    if code == "bad_target":
        assert e.value.extra["machines"] == ["lark-dev"]
    if code == "unknown_root":
        assert e.value.extra["roots"] == ["inbox", "downloads"]
    assert conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0] == 0


def test_validation_follows_the_c2_order(conn, events, dclient, machine, other_machine, device):
    item_id = _item(dclient)["id"]

    def code_of(d, via="web"):
        with pytest.raises(ApiError) as e:
            dl.create_delivery(conn, events, item_id=item_id, dest=d, requested_by=None,
                               requested_via=via, now=T0)
        return e.value.code
    assert code_of(dest(machine, device, to="browser", mode="push")) == "bad_target"
    assert code_of(dest(machine, mode="notify", sub="x")) == "bad_destination"
    assert code_of(dest(machine, root=None)) == "unknown_root"
    assert code_of(dest(machine, root="desktop", sub="../x")) == "unknown_root"
    assert code_of(dest(machine, root="downloads", sub="../x"), "connector") == "bad_sub"
    conn.execute("UPDATE devices SET revoked_at = ? WHERE id = ?",
                 (to_iso(T0), other_machine.device["id"]))
    with pytest.raises(ApiError) as e:
        dl.create_delivery(conn, events, item_id=item_id,
                           dest=Destination(other_machine.device["id"], "notify"),
                           requested_by=None, requested_via="web", now=T0)
    assert (e.value.code, e.value.extra["machines"]) == ("bad_target", ["lark-dev"])


def test_notify_and_a_normalised_sub_are_stored(conn, events, dclient, machine):
    item_id = _item(dclient)["id"]
    n = dl.create_delivery(conn, events, item_id=item_id,
                           dest=Destination(machine.device["id"], "notify"),
                           requested_by=None, requested_via="cli", now=T0)
    assert (n["mode"], n["root"], n["sub"], n["requested_via"]) == ("notify", None, "", "cli")
    f = dl.create_delivery(conn, events, item_id=item_id,
                           dest=dest(machine, root="inbox", sub="cafe\u0301/x"),
                           requested_by=None, requested_via="web", now=T0)
    assert f["sub"] == "caf\u00e9/x"


def test_roots_come_from_the_agent_state(conn, events, dclient, machine):
    state = {"version": "0.3.0", "platform": "linux", "runs_as": "systemd", "home": "/home/o",
             "roots": [{"alias": "inbox", "path": "/home/o/Drop", "configured": "~/Drop"},
                       {"alias": "music", "path": "/home/o/Music", "configured": "~/Music"}],
             "aliases": []}
    conn.execute("UPDATE devices SET agent_state = ? WHERE id = ?",
                 (json.dumps(state), machine.device["id"]))
    item_id = _item(dclient)["id"]
    ok = dl.create_delivery(conn, events, item_id=item_id, dest=dest(machine, root="music"),
                            requested_by=None, requested_via="web", now=T0)
    assert ok["root"] == "music"
    with pytest.raises(ApiError) as e:
        dl.create_delivery(conn, events, item_id=item_id, dest=dest(machine, root="downloads"),
                           requested_by=None, requested_via="web", now=T0)
    assert (e.value.code, e.value.extra["roots"]) == ("unknown_root", ["inbox", "music"])


@pytest.mark.parametrize("dest_kw,ok", [({"root": "inbox"}, True), ({"mode": "notify"}, True),
    ({"root": "downloads"}, False), ({"root": "inbox", "sub": "x"}, False)])
def test_connector_requests_reach_the_inbox_only(conn, events, dclient, machine, dest_kw, ok):
    item_id = _item(dclient)["id"]

    def create():
        return dl.create_delivery(conn, events, item_id=item_id, dest=dest(machine, **dest_kw),
                                  requested_by=None, requested_via="connector", now=T0)
    if ok:
        assert create()["requested_via"] == "connector"
    else:
        with pytest.raises(ApiError) as e:
            create()
        assert (e.value.status, e.value.code) == (422, "inbox_only")


@pytest.mark.parametrize("raw", [
    None, [], "x", {}, {"to": 1, "mode": "folder"}, {"to": "x"}, {"to": "x", "mode": 2},
    {"to": "x", "mode": "folder", "root": 3}, {"to": "x", "mode": "folder", "sub": None}])
def test_parse_destination_checks_the_shape(raw):
    with pytest.raises(ApiError) as e:
        dl.parse_destination(raw)
    assert (e.value.status, e.value.code) == (422, "bad_destination")


def test_parse_destination():
    assert dl.parse_destination({"to": "A", "mode": "folder", "root": "inbox", "sub": "x"}) == (
        Destination("A", "folder", "inbox", "x"))
    assert dl.parse_destination({"to": "A", "mode": "notify", "root": None}) == (
        Destination("A", "notify"))


def test_for_items_and_list_deliveries(conn, events, dclient, machine, other_machine):
    a, b = _item(dclient), _item(dclient)
    d1 = _pending(conn, events, dclient, machine, item=a)
    d2 = dl.create_delivery(conn, events, item_id=a["id"],
                            dest=Destination(other_machine.device["id"], "notify"),
                            requested_by=None, requested_via="web", now=T0)
    d3 = _pending(conn, events, dclient, machine, item=b)
    found = dl.for_items(conn, [a["id"], b["id"], new_id()])
    assert [d["id"] for d in found[a["id"]]] == [d1["id"], d2["id"]]
    assert [d["id"] for d in found[b["id"]]] == [d3["id"]]
    assert list(found.values())[2] == []

    page, nxt = dl.list_deliveries(conn, limit=2)
    assert [d["id"] for d in page] == [d3["id"], d2["id"]] and nxt == d2["id"]
    page, nxt = dl.list_deliveries(conn, before=nxt, limit=2)
    assert [d["id"] for d in page] == [d1["id"]] and nxt is None
    page, _ = dl.list_deliveries(conn, target_id=machine.device["id"])
    assert [d["id"] for d in page] == [d3["id"], d1["id"]]
    dl.cancel(conn, events, d1["id"], T0, actor=None)
    page, _ = dl.list_deliveries(conn, statuses=frozenset({"cancelled"}))
    assert [d["id"] for d in page] == [d1["id"]]
    dl.dismiss(conn, d1["id"], T0)
    assert [d["id"] for d in dl.list_deliveries(conn, dismissed=True)[0]] == [d1["id"]]
    assert [d["id"] for d in dl.list_deliveries(conn, dismissed=False)[0]] == [d3["id"], d2["id"]]
    assert dl.list_deliveries(conn, target_id=new_id()) == ([], None)


def test_end_open_tx_ends_pending_and_claimed_only(conn, events, dclient, machine):
    item = _item(dclient)
    p = _pending(conn, events, dclient, machine, item=item)
    c = _pending(conn, events, dclient, machine, item=item)
    f = _pending(conn, events, dclient, machine, item=item)
    dl.claim(conn, events, c["id"], machine.device["id"], T0)
    _, claim = dl.claim(conn, events, f["id"], machine.device["id"], T0)
    dl.fail(conn, events, f["id"], machine.device["id"], claim, "denied", "No.", T0)
    with events.tx():
        n = dl.end_open_tx(conn, events, target_id=machine.device["id"], status="cancelled",
                           code="revoked", message="The machine was removed.", now=T0,
                           actor="A")
    assert n == 2
    for d in (p, c):
        got = dl.delivery_json(conn, d["id"])
        assert got["status"] == "cancelled" and got["error"]["code"] == "revoked"
    assert dl.delivery_json(conn, f["id"])["status"] == "failed"
    with events.tx():
        assert dl.end_open_tx(conn, events, item_ids=[], status="expired", code="item_expired",
                              message="x", now=T0, actor="sweeper") == 0


def test_item_expiry_expires_open_deliveries(conn, events, blobs, dclient, machine):
    item = _item(dclient)
    pending = _pending(conn, events, dclient, machine, item=item)
    claimed = _pending(conn, events, dclient, machine, item=item)
    delivered = _pending(conn, events, dclient, machine, item=item)
    dl.claim(conn, events, claimed["id"], machine.device["id"], T0)
    _, claim = dl.claim(conn, events, delivered["id"], machine.device["id"], T0)
    dl.complete(conn, events, delivered["id"], machine.device["id"], claim,
                {"path": "/h/Drop/hello.txt", "placed": ["hello.txt"], "renames": []}, T0)
    conn.execute("UPDATE items SET expires_at = ? WHERE id = ?",
                 (to_iso(T0 - timedelta(days=1)), item["id"]))
    result = sweep(conn, blobs, events, T0)
    assert result["expired"] == 1 and result["deliveries_expired"] == 2
    for d in (pending, claimed):
        got = dl.delivery_json(conn, d["id"])
        assert got["status"] == "expired" and got["error"]["code"] == "item_expired"
        assert got["error"]["message"] == "The item expired before the machine came online."
    assert dl.delivery_json(conn, delivered["id"])["status"] == "delivered"
    rows = conn.execute("SELECT device_id, actor FROM events WHERE type = 'delivery.expired'")
    assert [tuple(r) for r in rows] == [(machine.device["id"], "sweeper")] * 2
    assert dl.pending_for(conn, events, machine.device["id"], T0) == []


def test_sweep_requeues_stale_claims(conn, events, blobs, dclient, machine):
    d = _pending(conn, events, dclient, machine)
    dl.claim(conn, events, d["id"], machine.device["id"], T0)
    assert sweep(conn, blobs, events, T0 + timedelta(minutes=9))["claims_requeued"] == 0
    assert sweep(conn, blobs, events, T0 + timedelta(minutes=10))["claims_requeued"] == 1
    got = dl.delivery_json(conn, d["id"])
    assert (got["status"], got["attempt"]) == ("pending", 1)
    row = conn.execute("SELECT device_id, actor, detail FROM events"
                       " WHERE type = 'delivery.requeued'").fetchone()
    assert (row[0], row[1]) == (machine.device["id"], "sweeper")
    assert json.loads(row[2]) == {"delivery": d["id"], "status": "pending"}


def test_purged_items_leave_their_deliveries_for_thirty_days(conn, events, blobs, dclient,
                                                             machine):
    item = _item(dclient)
    d = _pending(conn, events, dclient, machine, item=item)
    conn.execute("UPDATE items SET expires_at = ? WHERE id = ?", (to_iso(T0), item["id"]))
    sweep(conn, blobs, events, T0)
    assert sweep(conn, blobs, events, T0 + timedelta(hours=25))["purged"] == 1
    kept = dl.delivery_json(conn, d["id"])
    assert (kept["item_id"], kept["item_label"], kept["status"]) == (None, "hello", "expired")
    almost = sweep(conn, blobs, events, T0 + timedelta(days=30, seconds=-1))
    assert almost["deliveries_purged"] == 0
    assert sweep(conn, blobs, events, T0 + timedelta(days=30))["deliveries_purged"] == 1
    assert conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0] == 0


def test_item_label(conn, events, dclient, machine, upload_bytes):
    titled = dclient.post("/api/v1/items", json={"kind": "text", "text": "x" * 100,
                                                 "title": "Notes"}).json()
    long = dclient.post("/api/v1/items", json={"kind": "text", "text": "y" * 100}).json()
    h = upload_bytes(dclient, b"data")
    file = dclient.post("/api/v1/items", json={
        "kind": "file", "entries": [{"path": "report.pdf", "sha256": h, "size": 4}]}).json()
    folder = dclient.post("/api/v1/items", json={
        "kind": "dir", "entries": [{"path": "build/a.txt", "sha256": h, "size": 4},
                                   {"path": "build/b.txt", "sha256": h, "size": 4}]}).json()
    labels = [_pending(conn, events, dclient, machine, item=i)["item_label"]
              for i in (titled, long, file, folder)]
    assert labels == ["Notes", "y" * 60, "report.pdf", "build"]


def test_delivery_logs_carry_ids_and_counts_only(conn, events, dclient, machine, caplog):
    caplog.set_level(logging.DEBUG, logger="drop")
    item = _item(dclient)
    d = _pending(conn, events, dclient, machine, item=item, sub="receipts/2026")
    _, claim = dl.claim(conn, events, d["id"], machine.device["id"], T0)
    dl.complete(conn, events, d["id"], machine.device["id"], claim,
                {"path": "/h/Drop/receipts/2026/x.txt", "placed": ["receipts/2026/x.txt"],
                 "renames": []}, T0)
    second = _pending(conn, events, dclient, machine, item=item)
    _, claim2 = dl.claim(conn, events, second["id"], machine.device["id"], T0)
    dl.fail(conn, events, second["id"], machine.device["id"], claim2, "denied", "secret words",
            T0)
    assert d["id"] in caplog.text  # the log does say what happened
    for leaked in ("receipts", "/h/Drop", "x.txt", "lark-dev", "secret words", "hello", claim):
        assert leaked not in caplog.text


def test_complete_stores_utf8_and_refuses_what_cannot_be_stored(conn, events, dclient, machine):
    d = _pending(conn, events, dclient, machine)
    _, claim = dl.claim(conn, events, d["id"], machine.device["id"], T0)
    with pytest.raises(UnicodeEncodeError):
        dl.complete(conn, events, d["id"], machine.device["id"], claim,
                    {"path": "/p", "placed": ["\ud800"], "renames": []}, T0)
    assert dl.delivery_json(conn, d["id"])["status"] == "claimed"
    assert not conn.in_transaction
    result = {"path": "/p/メモ", "placed": ["メモ"], "renames": []}
    dl.complete(conn, events, d["id"], machine.device["id"], claim, result, T0)
    stored = conn.execute("SELECT result FROM deliveries WHERE id = ?", (d["id"],)).fetchone()[0]
    assert stored == json.dumps(result, ensure_ascii=False) and "メ" in stored


def _phone(client):
    r = client.post("/api/v1/devices", json={"name": "Phone", "kind": "phone", "platform": "t"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_notify_to_phone_is_delivered_at_once(conn, events, client, dclient):
    phone = _phone(client)
    d = dl.create_delivery(conn, events, item_id=_item(dclient)["id"],
                           dest=Destination(target_id=phone, mode="notify"),
                           requested_by=None, requested_via="web", now=T0)
    created = json.loads(conn.execute(
        "SELECT detail FROM events WHERE type = 'delivery.created'").fetchone()[0])
    finished = conn.execute("SELECT finished_at FROM deliveries").fetchone()[0]
    assert (d["status"], created["status"], finished) == ("delivered", "delivered", to_iso(T0))


def test_folder_to_phone_refused(conn, events, client, dclient, machine):
    with pytest.raises(ApiError) as e:
        dl.create_delivery(conn, events, item_id=_item(dclient)["id"],
                           dest=Destination(target_id=_phone(client), mode="folder",
                                            root="inbox"),
                           requested_by=None, requested_via="web", now=T0)
    assert (e.value.status, e.value.code, e.value.message, e.value.extra) == (
        422, "bad_target", "Deliveries go to an enrolled machine.", {"machines": ["lark-dev"]})


def test_notify_to_browser_refused(conn, events, dclient, device):
    with pytest.raises(ApiError) as e:
        dl.create_delivery(conn, events, item_id=_item(dclient)["id"],
                           dest=Destination(target_id=device["id"], mode="notify"),
                           requested_by=None, requested_via="web", now=T0)
    assert (e.value.status, e.value.code) == (422, "bad_target")
