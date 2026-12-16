import asyncio
import json

import httpx
import pytest
from starlette.testclient import TestClient

from drop.common.ids import new_id
from drop.common.version import VERSION
from drop.server import db

STATE = {"version": "0.3.0", "platform": "linux", "runs_as": "systemd", "home": "/home/o",
         "roots": [{"alias": "inbox", "path": "/home/o/Drop", "configured": "~/Drop"}],
         "aliases": ["mf-pc-wsl"]}
RESULT = {"path": "/home/o/Drop/t.txt", "placed": ["t.txt"], "renames": []}


def _send(dclient, to, mode="folder", **extra):
    """A text item delivered to `to` (into its inbox for a folder delivery); its delivery."""
    deliver = {"to": to, "mode": mode, **({"root": "inbox"} if mode == "folder" else {}), **extra}
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": "t", "deliver": deliver})
    assert r.status_code == 201, r.text
    return r.json()["deliveries"][0]


def _claimed(mclient, dclient, machine, mode="folder"):
    d = _send(dclient, machine.device["id"], mode)
    r = mclient.post(f"/api/v1/deliveries/{d['id']}/claim", json={})
    assert r.status_code == 200, r.text
    return d["id"], r.json()["claim"]


def _status(dclient, delivery_id):
    return dclient.get(f"/api/v1/deliveries/{delivery_id}").json()["status"]


@pytest.mark.parametrize("method,path", [("GET", "/api/v1/agent/deliveries"), ("PUT", "/api/v1/agent/state"),
    ("POST", "/api/v1/deliveries/01JF8Z3Q4X5Y6Z7A8B9C0D1E2F/claim"), ("GET", "/api/v1/agent/events")])
def test_agent_routes_exist_only_on_T(client, method, path):
    assert client.request(method, path, json={} if method != "GET" else None).status_code == 404


def test_state_report_is_stored_and_listed(mclient, client, conn):
    state = {"version": "0.3.0", "platform": "linux", "runs_as": "systemd", "home": "/home/o",
             "roots": [{"alias": "inbox", "path": "/home/o/Drop", "configured": "~/Drop"}], "aliases": ["mf-pc-wsl"]}
    updates = "SELECT count(*) FROM events WHERE type='device.updated'"
    enrolled = conn.execute(updates).fetchone()[0]  # the enrolment's own
    assert mclient.put("/api/v1/agent/state", json=state).json() == {"aliases_refused": []}
    dev = next(d for d in client.get("/api/v1/devices").json()["devices"] if d["name"] == "lark-dev")
    assert dev["agent"]["roots"][0]["path"] == "/home/o/Drop" and dev["aliases"] == ["mf-pc-wsl"]
    assert dev["online"] is False
    mclient.put("/api/v1/agent/state", json=state)  # unchanged -> no second device.updated
    assert conn.execute(updates).fetchone()[0] == enrolled + 1


def test_device_list_shape(mclient, client, machine, device):
    devices = {d["name"]: d for d in client.get("/api/v1/devices").json()["devices"]}
    keys = {"id", "name", "kind", "platform", "created_at", "last_seen_at", "aliases", "online", "agent"}
    # W's list says which devices have notifications on (M4 amendment A2); T's never does.
    assert set(devices["lark-dev"]) == set(devices[device["name"]]) == keys | {"push"}
    assert devices["lark-dev"]["agent"] is None and devices["lark-dev"]["aliases"] == []
    assert devices[device["name"]]["online"] is None  # only machines have presence
    mclient.put("/api/v1/agent/state", json=STATE)
    listed = mclient.get("/api/v1/devices").json()["devices"]  # T lists the same
    lark = next(d for d in listed if d["name"] == "lark-dev")
    assert all(set(d) == keys for d in listed)
    assert lark["agent"] == {**{k: STATE[k] for k in ("version", "platform", "runs_as", "home", "roots")},
                             "notifies": None}


def test_a_changed_state_is_an_update_and_its_roots_are_used(mclient, dclient, machine, conn):
    since = conn.execute("SELECT coalesce(max(seq), 0) FROM events").fetchone()[0]
    mclient.put("/api/v1/agent/state", json=STATE)
    roots = [*STATE["roots"], {"alias": "desk", "path": "/home/o/Desktop", "configured": "~/Desktop"}]
    mclient.put("/api/v1/agent/state", json={**STATE, "roots": roots})
    rows = conn.execute("SELECT device_id, item_id FROM events WHERE type='device.updated'"
                        " AND seq > ?", (since,)).fetchall()
    assert [tuple(r) for r in rows] == [(machine.device["id"], None)] * 2
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": "t",
        "deliver": {"to": machine.device["id"], "mode": "folder", "root": "downloads"}})
    assert (r.status_code, r.json()["error"]["roots"]) == (422, ["inbox", "desk"])


@pytest.mark.parametrize("bad", [{"roots": [{"alias": "Inbox", "path": "/x", "configured": "/x"}]},
    {"roots": [{"alias": "notify", "path": "/x", "configured": "/x"}]},
    {"roots": [{"alias": f"r{i}", "path": "/x", "configured": "/x"} for i in range(33)]},
    {"home": "/h\x00"},
    {"roots": [{"alias": "inbox", "path": "/x" * 513, "configured": "/x"}]},
    {"roots": [{"alias": "inbox", "path": "/x\n", "configured": "/x"}]},
    {"roots": [{"alias": "inbox", "path": "/x"}]},
    {"roots": [{"alias": "inbox", "path": "/x", "configured": "/x", "extra": 1}]},
    {"roots": "inbox"}, {"runs_as": "cron"}, {"runs_as": ["systemd"]}, {"runs_as": {}}, {"version": 3}, {"aliases": "mf-pc-wsl"},
    {"roots": [{"alias": "inbox", "path": "/x", "configured": "/x"}] * 2},
    {"aliases": ["Not A Name"]}, {"aliases": [1]}, {"extra": 1}])
def test_bad_state_is_refused(mclient, bad, conn):
    r = mclient.put("/api/v1/agent/state", json={**STATE, **bad})
    assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_state")
    assert conn.execute("SELECT agent_state FROM devices WHERE name='lark-dev'").fetchone()[0] is None


@pytest.mark.parametrize("missing", ["version", "platform", "runs_as", "home", "roots", "aliases"])
def test_every_state_field_is_required(mclient, missing):
    r = mclient.put("/api/v1/agent/state", json={k: v for k, v in STATE.items() if k != missing})
    assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_state")


def test_a_state_over_16_kib_or_not_an_object_is_refused(mclient):
    big = {**STATE, "roots": [
        {"alias": f"r{i}", "path": "/" + "p" * 1000, "configured": "c"} for i in range(17)]}
    assert len(json.dumps(big)) > 16 * 1024
    for body in (json.dumps(big).encode(), b"[]", b"{", b'"x"', b"[" * 10_000, b"\xff{}"):
        r = mclient.put("/api/v1/agent/state", content=body,
                        headers={"Content-Type": "application/json"})
        assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_state"), body[:20]


def test_an_alias_taken_by_another_device_is_refused(mclient, other_machine, conn):
    with db.tx(conn):
        conn.execute("UPDATE devices SET aliases = '[\"old-box\"]' WHERE name = 'thinkpad'")
    r = mclient.put("/api/v1/agent/state", json={**STATE, "aliases": ["thinkpad"]})
    assert r.json() == {"aliases_refused": ["thinkpad"]}
    r = mclient.put("/api/v1/agent/state",
                    json={**STATE, "aliases": ["thinkpad", "old-box", "mf-pc-wsl", "lark-dev"]})
    assert r.json() == {"aliases_refused": ["thinkpad", "old-box"]}
    stored = conn.execute("SELECT aliases FROM devices WHERE name = 'lark-dev'").fetchone()[0]
    assert json.loads(stored) == ["mf-pc-wsl", "lark-dev"]  # its own name is not another's


def test_a_revoked_devices_alias_is_free(mclient, other_machine, conn):
    with db.tx(conn):
        conn.execute("UPDATE devices SET aliases = '[\"old-box\"]', revoked_at = '2026-12-14T00:00:00Z'"
                     " WHERE name = 'thinkpad'")
    r = mclient.put("/api/v1/agent/state", json={**STATE, "aliases": ["thinkpad", "old-box"]})
    assert r.json() == {"aliases_refused": []}


def test_an_alias_is_compared_ignoring_case(mclient, client):
    client.post("/api/v1/devices", json={"name": "My-Phone", "kind": "phone"})
    r = mclient.put("/api/v1/agent/state", json={**STATE, "aliases": ["my-phone"]})
    assert r.json() == {"aliases_refused": ["my-phone"]}


def test_pending_claim_progress_complete_over_http(mclient, dclient, machine):
    d = _send(dclient, machine.device["id"])
    listed = mclient.get("/api/v1/agent/deliveries").json()["deliveries"]
    assert [x["id"] for x in listed] == [d["id"]]
    r = mclient.post(f"/api/v1/deliveries/{d['id']}/claim", json={})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"delivery", "claim", "item"}
    assert body["delivery"]["status"] == "claimed" and body["item"]["id"] == d["item_id"]
    assert body["item"]["entries"] == [] and body["item"]["for_this_device"] is True
    claim = body["claim"]
    r = mclient.post(f"/api/v1/deliveries/{d['id']}/progress", json={"claim": claim, "bytes": 10})
    assert (r.status_code, r.json()) == (200, {})
    r = mclient.post(f"/api/v1/deliveries/{d['id']}/complete", json={"claim": claim, "result": RESULT})
    assert r.status_code == 200
    assert r.json()["status"] == "delivered" and r.json()["result"] == RESULT
    r = mclient.post(f"/api/v1/deliveries/{d['id']}/claim", json={})
    assert (r.status_code, r.json()["error"]["code"], r.json()["error"]["status"]) == (
        409, "not_pending", "delivered")
    assert mclient.get("/api/v1/agent/deliveries").json() == {"deliveries": []}


def test_a_notice_completes_with_a_null_result(mclient, dclient, machine):
    did, claim = _claimed(mclient, dclient, machine, mode="notify")
    r = mclient.post(f"/api/v1/deliveries/{did}/complete", json={"claim": claim, "result": None})
    assert (r.status_code, r.json()["status"], r.json()["result"]) == (200, "delivered", None)


def test_fail_over_http(mclient, dclient, machine):
    did, claim = _claimed(mclient, dclient, machine)
    r = mclient.post(f"/api/v1/deliveries/{did}/fail",
                     json={"claim": claim, "code": "disk_full", "message": "The disk is full."})
    assert r.status_code == 200
    assert r.json()["status"] == "failed"
    assert r.json()["error"] == {"code": "disk_full", "message": "The disk is full."}
    r = mclient.post(f"/api/v1/deliveries/{did}/fail",
                     json={"claim": claim, "code": "disk_full", "message": "Again."})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "not_claimed")


@pytest.mark.parametrize("body,code", [
    ({"claim": 1, "code": "x", "message": "y"}, "bad_claim"),
    ({"code": "x", "message": "y"}, "bad_claim"),
    ({"claim": "\ud800", "code": "x", "message": "y"}, "bad_claim"),
    ({"claim": "C", "code": "Disk-Full", "message": "y"}, "bad_code"),
    ({"claim": "C", "code": "a" * 41, "message": "y"}, "bad_code"),
    ({"claim": "C", "code": "", "message": "y"}, "bad_code"),
    ({"claim": "C", "code": None, "message": "y"}, "bad_code"),
    ({"claim": "C", "code": "x", "message": "m" * 501}, "bad_message"),
    ({"claim": "C", "code": "x", "message": "line\nbreak"}, "bad_message"),
    ({"claim": "C", "code": "x", "message": ["y"]}, "bad_message"),
    ({"claim": "C", "code": "x", "message": "\ud800"}, "bad_message"),
    ({"claim": "C", "code": "x", "message": "\u202ey"}, "bad_message")])
def test_fail_checks_its_input(mclient, dclient, machine, body, code):
    did, claim = _claimed(mclient, dclient, machine)
    body = {**body, "claim": claim} if body.get("claim") == "C" else body
    # json.dumps escapes a lone surrogate, which httpx's own encoder cannot send
    r = mclient.post(f"/api/v1/deliveries/{did}/fail", content=json.dumps(body),
                     headers={"Content-Type": "application/json"})
    assert (r.status_code, r.json()["error"]["code"]) == (422, code)
    assert _status(dclient, did) == "claimed"


def test_fail_accepts_the_longest_code_and_message(mclient, dclient, machine):
    did, claim = _claimed(mclient, dclient, machine)
    r = mclient.post(f"/api/v1/deliveries/{did}/fail",
                     json={"claim": claim, "code": "a" * 40, "message": "m" * 500})
    assert r.status_code == 200


@pytest.mark.parametrize("body,code", [({"claim": 5, "bytes": 1}, "bad_claim"),
    ({"bytes": 1}, "bad_claim"), ({"claim": "C", "bytes": -1}, "bad_bytes"),
    ({"claim": "C", "bytes": "1"}, "bad_bytes"), ({"claim": "C", "bytes": True}, "bad_bytes"),
    ({"claim": "C", "bytes": 1.5}, "bad_bytes"), ({"claim": "C"}, "bad_bytes"),
    ({"claim": "C", "bytes": 2**63}, "bad_bytes"), ({"claim": "not-an-id", "bytes": 1}, "bad_claim")])
def test_progress_checks_its_input(mclient, dclient, machine, body, code):
    did, claim = _claimed(mclient, dclient, machine)
    body = {**body, "claim": claim} if body.get("claim") == "C" else body
    r = mclient.post(f"/api/v1/deliveries/{did}/progress", json=body)
    assert (r.status_code, r.json()["error"]["code"]) == (422, code)


def test_a_wrong_claim_is_not_claimed(mclient, dclient, machine):
    did, _ = _claimed(mclient, dclient, machine)
    for action, extra in (("progress", {"bytes": 1}), ("complete", {"result": RESULT}),
                          ("fail", {"code": "x", "message": "y"})):
        r = mclient.post(f"/api/v1/deliveries/{did}/{action}", json={"claim": new_id(), **extra})
        assert (r.status_code, r.json()["error"]["code"], r.json()["error"]["status"]) == (
            409, "not_claimed", "claimed"), action


def test_another_machines_token_gets_404(tailnet_app, mclient, dclient, machine, other_machine):
    other = TestClient(tailnet_app, base_url="http://127.0.0.1:8761",
                       headers={"Authorization": f"Bearer {other_machine.token}", "Drop-Client-Version": VERSION})
    did, c = _claimed(mclient, dclient, machine)
    for path, body in (("claim", {}), ("progress", {"claim": c, "bytes": 1}),
                       ("complete", {"claim": c, "result": None}),
                       ("fail", {"claim": c, "code": "x", "message": "y"})):
        r = other.post(f"/api/v1/deliveries/{did}/{path}", json=body)
        assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found"), path
    assert other.get("/api/v1/agent/deliveries").json() == {"deliveries": []}
    assert _status(dclient, did) == "claimed"
    other.close()


def test_unknown_deliveries_are_404(mclient, machine):
    c = new_id()
    for did in ("01JF8Z3Q4X5Y6Z7A8B9C0D1E2F", "not-an-id"):
        for path, body in (("claim", {}), ("progress", {"claim": c, "bytes": 1}),
                           ("complete", {"claim": c, "result": None}),
                           ("fail", {"claim": c, "code": "x", "message": "y"})):
            r = mclient.post(f"/api/v1/deliveries/{did}/{path}", json=body)
            assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found"), (did, path)


@pytest.mark.parametrize("result", [{"path": 1, "placed": [], "renames": []}, {"path": "/p", "placed": "x", "renames": []},
    {"path": "/p", "placed": [], "renames": [{"from": "a"}]}, {"path": "/p", "placed": [], "renames": [], "extra": 1}, [],
    None, {"path": "/p", "placed": []}, {"path": "p" * 4097, "placed": [], "renames": []},
    {"path": "/p", "placed": ["a"] * 10_001, "renames": []}, {"path": "/p", "placed": [1], "renames": []},
    {"path": "/p", "placed": [], "renames": [{"from": "a", "to": "b"}] * 20_001},
    {"path": "/p", "placed": [], "renames": [{"from": "a", "to": 2}]},
    {"path": "/p", "placed": [], "renames": [{"from": "a", "to": "b", "why": "c"}]},
    {"path": "/p", "placed": [], "renames": ["a"]}])
def test_complete_checks_the_result(mclient, dclient, machine, result):
    did, claim = _claimed(mclient, dclient, machine)
    r = mclient.post(f"/api/v1/deliveries/{did}/complete", json={"claim": claim, "result": result})
    assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_result")
    assert _status(dclient, did) == "claimed"


@pytest.mark.parametrize("body", [{"result": RESULT}, {"result": {}}, {}])
def test_a_notice_takes_only_a_null_result(mclient, dclient, machine, body):
    did, claim = _claimed(mclient, dclient, machine, mode="notify")
    r = mclient.post(f"/api/v1/deliveries/{did}/complete", json={"claim": claim, **body})
    assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_result")
    assert _status(dclient, did) == "claimed"


def test_complete_accepts_the_largest_result(mclient, dclient, machine):
    did, claim = _claimed(mclient, dclient, machine)
    result = {"path": "p" * 4096, "placed": ["a"] * 10_000,
              "renames": [{"from": "a", "to": "b"}] * 20_000}
    r = mclient.post(f"/api/v1/deliveries/{did}/complete", json={"claim": claim, "result": result})
    assert r.status_code == 200 and r.json()["result"] == result


def _complete_raw(mclient, did, claim, result):
    # json.dumps escapes a lone surrogate, which httpx's own encoder cannot send
    return mclient.post(f"/api/v1/deliveries/{did}/complete",
                        content=json.dumps({"claim": claim, "result": result}),
                        headers={"Content-Type": "application/json"})


def _with(field, value):
    """A valid folder result with `value` in `field`."""
    result = {"path": "/home/o/Drop/t", "placed": ["t", "u"],
              "renames": [{"from": "t/a", "to": "t/b"}]}
    if field == "path":
        result["path"] = value
    elif field == "placed":
        result["placed"] = ["t", value]
    else:
        result["renames"] = [{"from": "t/a", "to": "t/b"}, {"from": "x", "to": "y", field: value}]
    return result


@pytest.mark.parametrize("field", ["path", "placed", "from", "to"])
@pytest.mark.parametrize("value", ["\ud800", "a\nb", "a\x7fb", "\u202eexe.txt", "p" * 4097])
def test_every_result_string_is_clean_and_bounded(mclient, dclient, machine, field, value):
    did, claim = _claimed(mclient, dclient, machine)
    r = _complete_raw(mclient, did, claim, _with(field, value))
    assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_result")
    assert _status(dclient, did) == "claimed"
    r = _complete_raw(mclient, did, claim, _with(field, "p" * 4096))  # the longest is fine
    assert r.status_code == 200, r.text


def _stored_size(result):
    return len(json.dumps(result, ensure_ascii=False).encode("utf-8"))


def _result_of_size(n, ch="p"):
    """A folder result that is exactly `n` bytes stored (UTF-8 JSON), its names made of `ch`,
    built in a fixed number of steps: whole names of `ch` up to a little below `n`, then ASCII
    names of up to 4,096 characters for the rest. Each name after the first costs its bytes
    plus 4 (two quotes and ", ")."""
    result = {"path": "/p", "placed": [ch * 4096], "renames": []}
    cost = 4096 * len(ch.encode("utf-8")) + 4
    full = (n - _stored_size(result)) // cost - 2
    result["placed"] += [ch * 4096] * full
    gap = n - _stored_size(result)  # between 2 and 3 costs, at least 8,200
    while gap > 8200:
        result["placed"].append("q" * 4096)
        gap -= 4100
    first = min(4096, gap - 8)
    result["placed"] += ["q" * first, "q" * (gap - 8 - first)]
    assert _stored_size(result) == n
    return result


def test_the_text_check_refuses_exactly_what_paths_refuses_and_lone_surrogates():
    from drop.common.paths import has_unsafe_chars
    from drop.server.routes_agent import _is_clean_text

    for cp in range(0x10000):
        c = chr(cp)
        assert _is_clean_text(f"a{c}b", 3) is not (has_unsafe_chars(c) or 0xD800 <= cp <= 0xDFFF), cp


def test_the_largest_result_is_accepted(mclient, dclient, machine):
    """20,000 renames and 10,000 names, just under the cap: checked and stored in well under a
    second on this machine (see the report)."""
    from drop.common.results import MAX_RESULT_BYTES

    did, claim = _claimed(mclient, dclient, machine)
    renames = [{"from": f"{i:05d}" + "\u30e1" * 131, "to": f"{i:05d}" + "\u30e2" * 131}
               for i in range(20_000)]
    result = {"path": "/p", "placed": [f"{i:05d}" for i in range(10_000)], "renames": renames}
    assert MAX_RESULT_BYTES - 400_000 < _stored_size(result) <= MAX_RESULT_BYTES
    r = _complete_raw(mclient, did, claim, result)
    assert r.status_code == 200 and r.json()["result"] == result


def test_the_result_limits_are_shared_with_the_agent():
    from drop.common import results
    from drop.server import routes_agent

    assert (results.MAX_RESULT_PATH, results.MAX_RESULT_PLACED, results.MAX_RESULT_RENAMES,
            results.MAX_RESULT_BYTES) == (4096, 10_000, 20_000, 16 * 1024 * 1024)
    assert routes_agent.MAX_RESULT_BYTES is results.MAX_RESULT_BYTES


@pytest.mark.parametrize("ch", ["p", "\u30e1"])  # ASCII, and a name of 3-byte characters
def test_the_stored_result_is_capped_in_utf8(mclient, dclient, machine, conn, ch):
    from drop.common.results import MAX_RESULT_BYTES

    did, claim = _claimed(mclient, dclient, machine)
    r = _complete_raw(mclient, did, claim, _result_of_size(MAX_RESULT_BYTES + 1, ch))
    assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_result")
    assert _status(dclient, did) == "claimed"
    result = _result_of_size(MAX_RESULT_BYTES, ch)
    r = _complete_raw(mclient, did, claim, result)
    assert r.status_code == 200 and r.json()["result"] == result
    # the check and the store measure the same thing: what is stored is exactly at the cap
    stored = conn.execute("SELECT length(CAST(result AS BLOB)) FROM deliveries WHERE id = ?",
                          (did,)).fetchone()[0]
    assert stored == MAX_RESULT_BYTES


def test_a_renamed_non_ascii_folder_of_the_largest_item_is_accepted(mclient, dclient, machine, conn):
    """10,000 files under `メモ: 2026` (the colon forces a rename of the folder, so of every
    entry beneath it), 88-character paths: 9.6 MB escaped, under 6 MB as UTF-8."""
    did, claim = _claimed(mclient, dclient, machine)
    top, renamed = "\u30e1\u30e2: 2026", "\u30e1\u30e2_ 2026"
    names = [f"{i:05d}" + "\u6587" * (88 - len(top) - 1 - 5) for i in range(10_000)]
    renames = [{"from": f"{top}/{n}", "to": f"{renamed}/{n}"} for n in names]
    assert {len(r["from"]) for r in renames} == {len(r["to"]) for r in renames} == {88}
    result = {"path": f"C:\\Users\\o\\Drop\\{renamed}", "placed": [renamed], "renames": renames}
    # over round 1's 8 MiB measured escaped; well under the cap as stored now
    assert len(json.dumps(result)) > 8 * 1024 * 1024 and _stored_size(result) < 6_000_000
    r = _complete_raw(mclient, did, claim, result)
    assert r.status_code == 200 and r.json()["result"] == result
    assert dclient.get(f"/api/v1/deliveries/{did}").json()["result"] == result


def test_renames_may_be_one_per_entry_and_one_per_top_level_clash(mclient, dclient, machine):
    did, claim = _claimed(mclient, dclient, machine)
    renames = [{"from": f"a/{i}", "to": f"a_/{i}"} for i in range(10_000)] + [
        {"from": "a_", "to": "a_ (1)"}]
    result = {"path": "/p", "placed": ["a_ (1)"], "renames": renames}
    r = _complete_raw(mclient, did, claim, result)
    assert r.status_code == 200 and r.json()["result"] == result


def test_a_non_ascii_result_reads_back_from_every_route(mclient, dclient, machine):
    did, claim = _claimed(mclient, dclient, machine)
    result = {"path": "/home/o/Drop/\u30e1\u30e2", "placed": ["\u30e1\u30e2", "caf\u00e9 \U0001f600"],
              "renames": [{"from": "\u30e1\u30e2:", "to": "\u30e1\u30e2_"}]}
    r = mclient.post(f"/api/v1/deliveries/{did}/complete", json={"claim": claim, "result": result})
    assert r.json()["result"] == result
    item_id = r.json()["item_id"]
    assert dclient.get(f"/api/v1/deliveries/{did}").json()["result"] == result
    listed = dclient.get("/api/v1/deliveries").json()["deliveries"]
    assert next(d for d in listed if d["id"] == did)["result"] == result
    assert dclient.get(f"/api/v1/items/{item_id}").json()["deliveries"][0]["result"] == result
    page = dclient.get("/api/v1/items").json()["items"]
    assert next(i for i in page if i["id"] == item_id)["deliveries"][0]["result"] == result
    assert mclient.get(f"/api/v1/items/{item_id}").json()["deliveries"][0]["result"] == result


def test_a_result_stored_escaped_still_reads_back(mclient, dclient, machine, conn):
    """Rows written before results were stored as UTF-8 hold `\\uXXXX` escapes."""
    did, claim = _claimed(mclient, dclient, machine)
    mclient.post(f"/api/v1/deliveries/{did}/complete",
                 json={"claim": claim, "result": {"path": "/p", "placed": ["x"], "renames": []}})
    result = {"path": "/home/o/\u30e1\u30e2", "placed": ["caf\u00e9"], "renames": []}
    with db.tx(conn):
        conn.execute("UPDATE deliveries SET result = ? WHERE id = ?", (json.dumps(result), did))
    assert "\\u30e1" in conn.execute("SELECT result FROM deliveries WHERE id = ?", (did,)).fetchone()[0]
    assert dclient.get(f"/api/v1/deliveries/{did}").json()["result"] == result


def test_the_result_is_checked_before_the_claim(mclient, dclient, machine):
    did, _ = _claimed(mclient, dclient, machine)
    r = mclient.post(f"/api/v1/deliveries/{did}/complete", json={"claim": "not-a-claim", "result": []})
    assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_result")


# --- the agent's event stream and presence ---------------------------------------------------


def _clients(app, tailnet_app, token, device_id=""):
    w = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                          headers={"Origin": "https://drop.test", "X-Drop-Device": device_id})
    t = httpx.AsyncClient(transport=httpx.ASGITransport(app=tailnet_app),
                          base_url="http://127.0.0.1:8761",
                          headers={"Authorization": f"Bearer {token}", "Drop-Client-Version": VERSION})
    return w, t


async def _until(condition, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


def _online(devices, name):
    return next(d["online"] for d in devices["devices"] if d["name"] == name)


def test_agent_stream_marks_online_and_carries_only_own_deliveries(app, tailnet_app, machine, other_machine,
                                                                    device, monkeypatch, conn):
    from drop.server import events

    t = [0.0]
    presence = app.state.presence
    monkeypatch.setattr(presence, "clock", lambda: t[0])
    monkeypatch.setattr(events, "MAX_STREAM_S", 1.0)
    me = machine.device["id"]

    def flush():
        app.state.presence_writer.submit(lambda: None).result(timeout=5)

    async def main():
        w, tc = _clients(app, tailnet_app, machine.token, device["id"])
        async with w, tc:
            stream = asyncio.create_task(tc.get("/api/v1/agent/events"))
            await _until(lambda: presence.online(me))
            await asyncio.to_thread(flush)
            devices = (await w.get("/api/v1/devices")).json()
            assert _online(devices, "lark-dev") is True and _online(devices, "thinkpad") is False
            for to in (me, other_machine.device["id"]):
                r = await w.post("/api/v1/items", json={"kind": "text", "text": "t",
                                 "deliver": {"to": to, "mode": "notify"}})
                assert r.status_code == 201
            r = await asyncio.wait_for(stream, 5)
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
            assert presence.online(me)  # inside its grace
            t[0] += 20
            assert presence.due() == [me]
            await asyncio.to_thread(flush)
            return r.text, (await w.get("/api/v1/devices")).json()

    text, devices = asyncio.run(main())
    assert text.count("event: delivery.created") == 1
    assert "event: device." not in text and "event: item." not in text
    frame = next(f for f in text.split("\n\n") if "event: delivery.created" in f)
    data = json.loads(frame.split("data: ", 1)[1])
    mine = conn.execute("SELECT item_id FROM deliveries WHERE target_device_id = ?", (me,)).fetchone()[0]
    assert data["item_id"] == mine and set(data) == {"seq", "type", "item_id", "at"}
    assert _online(devices, "lark-dev") is False
    rows = conn.execute("SELECT type FROM events WHERE device_id = ? AND type IN"
                        " ('device.online', 'device.offline') ORDER BY seq", (me,)).fetchall()
    assert [r[0] for r in rows] == ["device.online", "device.offline"]
    last_seen = conn.execute("SELECT last_seen_at FROM devices WHERE id = ?", (me,)).fetchone()[0]
    assert last_seen is not None


def test_the_agent_stream_starts_at_now(app, tailnet_app, machine, dclient, monkeypatch):
    from drop.server import events

    _send(dclient, machine.device["id"])  # before the stream opens: not replayed
    monkeypatch.setattr(events, "MAX_STREAM_S", 0.2)

    async def main():
        _, tc = _clients(app, tailnet_app, machine.token)
        async with tc:
            return await tc.get("/api/v1/agent/events", params={"since": "0"})

    r = asyncio.run(main())
    assert r.status_code == 200 and "event: " not in r.text


def _listed_agent(client, name="lark-dev"):
    return next(d for d in client.get("/api/v1/devices").json()["devices"] if d["name"] == name)["agent"]


def test_state_may_say_it_notifies(mclient, client, conn):
    assert mclient.put("/api/v1/agent/state", json={**STATE, "notifies": True}).status_code == 200
    assert _listed_agent(client)["notifies"] is True
    assert _listed_agent(mclient)["notifies"] is True  # T lists the same
    stored = conn.execute("SELECT json_extract(agent_state, '$.notifies') FROM devices"
                          " WHERE name='lark-dev'").fetchone()[0]
    assert stored == 1
    mclient.put("/api/v1/agent/state", json={**STATE, "notifies": False})
    assert _listed_agent(client)["notifies"] is False


@pytest.mark.parametrize("value", [1, 0, "yes", "true", None, [], {}])
def test_notifies_must_be_a_bool(mclient, conn, value):
    r = mclient.put("/api/v1/agent/state", json={**STATE, "notifies": value})
    assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_state")
    assert conn.execute("SELECT agent_state FROM devices WHERE name='lark-dev'").fetchone()[0] is None


def test_an_unknown_state_key_is_still_refused(mclient):
    for extra in ({"notify": True}, {"notifies": True, "web_url": "x"}):
        r = mclient.put("/api/v1/agent/state", json={**STATE, **extra})
        assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_state")


def test_state_without_notifies_lists_null(mclient, client):
    mclient.put("/api/v1/agent/state", json={**STATE, "notifies": True})
    mclient.put("/api/v1/agent/state", json=STATE)  # an older agent, or one that stopped
    assert _listed_agent(client)["notifies"] is None
