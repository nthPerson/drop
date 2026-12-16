# tests/test_items.py
def test_text_item(dclient):
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": "  hello  "})
    assert r.status_code == 201
    it = r.json()
    assert it["kind"] == "text" and it["text"] == "hello" and it["pinned"] is False
    assert it["expires_at"] is not None and it["sender"]["name"]

def test_single_url_becomes_link(dclient):
    assert dclient.post("/api/v1/items", json={"kind": "text", "text": "https://example.com/a?b=1"}).json()["kind"] == "link"
    assert dclient.post("/api/v1/items", json={"kind": "text", "text": "see https://example.com"}).json()["kind"] == "text"

def test_device_required(client):
    r = client.post("/api/v1/items", json={"kind": "text", "text": "x"})
    assert r.status_code == 428 and r.json()["error"]["code"] == "device_required"

def test_file_item(dclient, upload_bytes):
    h = upload_bytes(dclient, b"pdfbytes")
    it = dclient.post("/api/v1/items", json={"kind": "file",
        "entries": [{"path": "a.pdf", "sha256": h, "size": 8, "mime": "application/pdf"}]}).json()
    assert it["total_bytes"] == 8 and it["file_count"] == 1 and it["entries"][0]["path"] == "a.pdf"

def test_dir_with_empty_folder_and_zero_byte_file(dclient, upload_bytes):
    h0 = upload_bytes(dclient, b"")
    r = dclient.post("/api/v1/items", json={"kind": "dir",
        "entries": [{"path": "proj/empty.txt", "sha256": h0, "size": 0}],
        "empty_dirs": ["proj/logs"]})
    assert r.status_code == 201
    it = r.json()
    assert it["title"] == "proj" and it["file_count"] == 1
    assert {(e["path"], e["type"]) for e in it["entries"]} == {("proj/empty.txt", "file"), ("proj/logs", "dir")}

def test_unknown_blob(dclient):
    r = dclient.post("/api/v1/items", json={"kind": "file", "entries": [{"path": "a", "sha256": "0"*64, "size": 1}]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_blob"

def test_traversal_rejected(dclient, upload_bytes):
    h = upload_bytes(dclient, b"x")
    r = dclient.post("/api/v1/items", json={"kind": "dir", "entries": [{"path": "p/../../x", "sha256": h, "size": 1}]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_path"

def test_list_newest_first_and_paged(dclient):
    ids = [dclient.post("/api/v1/items", json={"kind": "text", "text": str(i)}).json()["id"] for i in range(3)]
    page = dclient.get("/api/v1/items?limit=2").json()
    assert [i["id"] for i in page["items"]] == ids[::-1][:2] and page["next_before"] == ids[1]
    assert [i["id"] for i in dclient.get(f"/api/v1/items?before={ids[1]}").json()["items"]] == [ids[0]]

def test_pin_and_unpin(dclient):
    i = dclient.post("/api/v1/items", json={"kind": "text", "text": "x"}).json()
    p = dclient.put(f"/api/v1/items/{i['id']}/pin", json={}).json()
    assert p["pinned"] is True and p["expires_at"] is None
    u = dclient.delete(f"/api/v1/items/{i['id']}/pin").json()
    assert u["pinned"] is False and u["expires_at"] == i["expires_at"]   # original is later than now+7d

def test_delete_hides(dclient):
    i = dclient.post("/api/v1/items", json={"kind": "text", "text": "x"}).json()
    assert dclient.delete(f"/api/v1/items/{i['id']}").status_code == 204
    assert dclient.get(f"/api/v1/items/{i['id']}").status_code == 404
    assert dclient.get("/api/v1/items").json()["items"] == []


def test_unpinned_expiry_keeps_seven_days():
    from datetime import timedelta

    from drop.common.timeutil import now_utc
    from drop.server.items import unpinned_expiry

    now = now_utc()
    assert unpinned_expiry(now - timedelta(days=29), now, 30) == now + timedelta(days=7)


# --- Additional checks beyond the brief ---------------------------------------------------

import pytest


@pytest.mark.parametrize("text,kind", [
    ("HTTP://Example.com", "link"), ("http://example.com:8080/x#y", "link"),
    ("javascript:alert(1)", "text"), ("data:text/html,hi", "text"), ("https://", "text"),
    ("ftp://example.com", "text"), ("https://exa mple.com", "text"),
    ("https://a.com\nhttps://b.com", "text"), ("https://example.com:99999", "text"),
])
def test_link_detection(text, kind):
    from drop.server.items import is_link
    assert is_link(text) is (kind == "link")


@pytest.mark.parametrize("payload,code", [
    ({"kind": "note", "text": "x"}, "bad_kind"),
    ({"kind": "text", "text": "   "}, "bad_text"),
    ({"kind": "text", "text": "x" * 1_048_577}, "bad_text"),
    ({"kind": "text", "text": "x", "pin": "yes"}, "bad_pin"),
    ({"kind": "text", "text": "x", "title": 5}, "bad_title"),
    ({"kind": "file", "entries": []}, "bad_entries"),
])
def test_create_rejects(dclient, payload, code):
    r = dclient.post("/api/v1/items", json=payload)
    assert r.status_code == 422 and r.json()["error"]["code"] == code


def test_entry_shapes(dclient, upload_bytes):
    h = upload_bytes(dclient, b"x")
    def post(kind, paths, **extra):
        entries = [{"path": p, "sha256": h, "size": 1} for p in paths]
        return dclient.post("/api/v1/items", json={"kind": kind, "entries": entries, **extra})
    for kind, paths in [("file", ["a/b"]), ("file", ["a", "b"]), ("files", ["a"]),
                        ("files", ["a", "d/b"]), ("dir", ["a/x", "b/y"]), ("dir", ["a"])]:
        r = post(kind, paths)
        assert r.status_code == 422 and r.json()["error"]["code"] == "bad_entries", (kind, paths)
    r = post("dir", ["a/x", "a/x"])
    assert r.status_code == 422 and r.json()["error"]["message"].endswith("(duplicate).")
    it = post("files", ["a", "b"], title="two").json()
    assert it["kind"] == "files" and it["title"] == "two" and it["file_count"] == 2
    assert post("file", ["a"]).status_code == 201
    r = dclient.post("/api/v1/items", json={"kind": "file",
                                            "entries": [{"path": "a", "sha256": h, "size": 2}]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_blob"


def test_empty_folder_alone(dclient):
    it = dclient.post("/api/v1/items", json={"kind": "dir", "empty_dirs": ["proj"]}).json()
    assert it["title"] == "proj" and it["file_count"] == 0 and it["total_bytes"] == 0
    assert it["entries"] == [{"idx": 0, "path": "proj", "type": "dir", "size": 0, "mime": None,
                              "has_thumb": False, "sha256": None, "mtime": None,
                              "mode_exec": False}]


def test_item_too_large(conn, events, blobs, settings, device):
    from dataclasses import replace

    from drop.server.access import Identity
    from drop.server.errors import ApiError
    from drop.server.items import create_item

    small = replace(settings, max_item_bytes=10)
    payload = {"kind": "files", "entries": [{"path": "a", "sha256": "a" * 64, "size": 6},
                                            {"path": "b", "sha256": "b" * 64, "size": 5}]}
    with pytest.raises(ApiError) as exc:
        create_item(conn, events, blobs, small, Identity("o@example.com", device["id"]), payload)
    assert exc.value.status == 413 and exc.value.code == "item_too_large"


def test_pin_on_create_and_idempotent_pin(dclient, conn):
    it = dclient.post("/api/v1/items", json={"kind": "text", "text": "x", "pin": True}).json()
    assert it["pinned"] is True and it["expires_at"] is None
    assert dclient.put(f"/api/v1/items/{it['id']}/pin", json={}).json()["pinned"] is True
    types = [r[0] for r in conn.execute("SELECT type FROM events WHERE type LIKE 'item.%'"
                                        " ORDER BY seq")]
    assert types == ["item.created"]  # pinning a pinned item changes nothing
    dclient.delete(f"/api/v1/items/{it['id']}/pin")
    dclient.delete(f"/api/v1/items/{it['id']}")
    types = [r[0] for r in conn.execute("SELECT type FROM events WHERE type LIKE 'item.%'"
                                        " ORDER BY seq")]
    assert types == ["item.created", "item.updated", "item.deleted"]


def test_missing_items_are_404(dclient):
    for method, url in [("GET", "/api/v1/items/01ARZ3NDEKTSV4RRFFQ69G5FAV"),
                        ("PUT", "/api/v1/items/nope/pin"),
                        ("DELETE", "/api/v1/items/01ARZ3NDEKTSV4RRFFQ69G5FAV/pin"),
                        ("DELETE", "/api/v1/items/01ARZ3NDEKTSV4RRFFQ69G5FAV")]:
        r = dclient.request(method, url, json={} if method == "PUT" else None)
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", (method, url)


def test_list_parameters_validated(dclient):
    assert dclient.get("/api/v1/items?before=x").json()["error"]["code"] == "bad_before"
    assert dclient.get("/api/v1/items?limit=101").status_code == 422
    assert dclient.get("/api/v1/items?limit=0").status_code == 422


def test_large_items_truncated_in_list_only(dclient, upload_bytes):
    h = upload_bytes(dclient, b"x")
    entries = [{"path": f"{i}.txt", "sha256": h, "size": 1} for i in range(51)]
    it = dclient.post("/api/v1/items", json={"kind": "files", "entries": entries}).json()
    listed = dclient.get("/api/v1/items").json()["items"][0]
    assert listed["entries_truncated"] is True and "entries" not in listed
    assert len(dclient.get(f"/api/v1/items/{it['id']}").json()["entries"]) == 51


def test_sender_survives_rename_and_revoke(dclient, device, conn):
    it = dclient.post("/api/v1/items", json={"kind": "text", "text": "x"}).json()
    dclient.patch(f"/api/v1/devices/{device['id']}", json={"name": "Renamed"})
    conn.execute("UPDATE devices SET revoked_at = '2026-12-14T00:00:00Z' WHERE id = ?",
                 (device["id"],))
    sender = dclient.get(f"/api/v1/items/{it['id']}").json()["sender"]
    assert sender == {"id": device["id"], "name": "Renamed", "kind": "browser"}


def test_mime_kept_only_when_plain(dclient, upload_bytes):
    h = upload_bytes(dclient, b"x")
    def mime_of(mime):
        it = dclient.post("/api/v1/items", json={"kind": "file", "entries": [
            {"path": "a", "sha256": h, "size": 1, "mime": mime}]}).json()
        return it["entries"][0]["mime"]
    assert mime_of("Image/PNG") == "image/png"
    assert mime_of("text/html\r\nX-Evil: 1") == "application/octet-stream"
    assert mime_of("") == "application/octet-stream"


def test_entry_mtime(dclient, upload_bytes, conn):
    h = upload_bytes(dclient, b"x")
    def post(**extra):
        return dclient.post("/api/v1/items", json={"kind": "file", "entries": [
            {"path": "a", "sha256": h, "size": 1, **extra}]})
    ok = post(mtime="2026-12-14T19:03:22Z")
    assert ok.status_code == 201
    assert post().status_code == 201 and post(mtime=None).status_code == 201
    stored = [r[0] for r in conn.execute("SELECT mtime FROM item_entries ORDER BY item_id")]
    assert stored == ["2026-12-14T19:03:22Z", None, None]
    for bad in ["2026-12-14T19:03:22", "2026-12-14T19:03:22.5Z", "2026-12-14T19:03:22+00:00",
                "2026-12-14T1:3:2Z", "2026-12-14 19:03:22Z", "", 1765738999, "yesterday"]:
        r = post(mtime=bad)
        assert r.status_code == 422 and r.json()["error"]["code"] == "bad_entries", bad


# --- Fix round 1 ----------------------------------------------------------------------------

def _post_raw(client, body: bytes):
    return client.post("/api/v1/items", content=body,
                       headers={"Content-Type": "application/json"})


@pytest.mark.parametrize("title", [
    "photos\u202egpj.exe", "a\u2066b", "a\x00b", "a\x1fb", "a\x7fb", "a/b", "a\\b",
])
def test_unsafe_titles_rejected(dclient, title):
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": "x", "title": title})
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_title", repr(title)


def test_lone_surrogates_are_422_not_500(dclient):
    r = _post_raw(dclient, b'{"kind": "text", "text": "x", "title": "a\\ud800"}')
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_title"
    r = _post_raw(dclient, b'{"kind": "text", "text": "a\\udc00b"}')
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_text"


def test_folder_title_comes_only_from_a_valid_path(dclient):
    r = dclient.post("/api/v1/items", json={"kind": "dir", "empty_dirs": ["a\u202eb/c"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_path"


@pytest.mark.parametrize("text", ["a\x00b", "a\x01b", "a\x1bb", "a\x7fb", "https://ex\x00.com"])
def test_control_characters_in_text_rejected(dclient, text):
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": text})
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_text", repr(text)


def test_tab_and_newlines_allowed_in_text(dclient):
    it = dclient.post("/api/v1/items", json={"kind": "text", "text": "a\tb\r\nc\nd"}).json()
    assert it["kind"] == "text" and it["text"] == "a\tb\r\nc\nd"


@pytest.mark.parametrize("text", ["https://exa\x01mple.com", "https://example.com/\x00",
                                  "https://example.com/\x7f", "https://example.com/\x1b[0m"])
def test_is_link_false_with_control_characters(text):
    from drop.server.items import is_link
    assert is_link(text) is False


@pytest.mark.parametrize("thumb_first", [True, False])
def test_thumbnail_may_also_be_an_entry(dclient, upload_bytes, thumb_first):
    h1, h2 = upload_bytes(dclient, b"photo"), upload_bytes(dclient, b"th")
    photo = {"path": "a.jpg", "sha256": h1, "size": 5, "thumb_sha256": h2}
    thumb = {"path": "a-thumb.jpg", "sha256": h2, "size": 2}
    entries = [photo, thumb] if thumb_first else [thumb, photo]
    r = dclient.post("/api/v1/items", json={"kind": "files", "entries": entries})
    assert r.status_code == 201, r.json()
    wrong = [dict(photo), {**thumb, "size": 3}]
    r = dclient.post("/api/v1/items", json={"kind": "files", "entries": wrong})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_blob"


# --- final review: the audit log records who (F11), one hash rule (F12) -------------------


def test_update_and_delete_events_record_the_acting_device(dclient, device, conn):
    item = dclient.post("/api/v1/items", json={"kind": "text", "text": "who"}).json()
    assert dclient.put(f"/api/v1/items/{item['id']}/pin", json={}).status_code == 200
    assert dclient.delete(f"/api/v1/items/{item['id']}/pin").status_code == 200
    assert dclient.delete(f"/api/v1/items/{item['id']}").status_code == 204
    rows = conn.execute("SELECT type, device_id FROM events WHERE type LIKE 'item.%'"
                        " ORDER BY seq").fetchall()
    assert [tuple(r) for r in rows] == [
        ("item.created", device["id"]), ("item.updated", device["id"]),
        ("item.updated", device["id"]), ("item.deleted", device["id"]),
    ]


def test_upper_case_hashes_are_accepted_like_finish_and_check(dclient, upload_bytes):
    h = upload_bytes(dclient, b"case")
    r = dclient.post("/api/v1/items", json={"kind": "file", "entries": [
        {"path": "a.txt", "sha256": h.upper(), "size": 4, "thumb_sha256": h.upper()}]})
    assert r.status_code == 201, r.text
    assert r.json()["entries"][0]["has_thumb"] is True


# --- M1 Task 1: list filters, entry fields and item origin ---------------------------------

def _text(c, text, **kw):
    r = c.post("/api/v1/items", json={"kind": "text", "text": text, **kw})
    assert r.status_code == 201
    return r.json()

def test_pinned_filter_reaches_past_the_first_page(dclient):
    oldest = _text(dclient, "oldest")
    for i in range(60):
        _text(dclient, f"n{i}")
    assert dclient.put(f"/api/v1/items/{oldest['id']}/pin", json={}).status_code == 200
    page = dclient.get("/api/v1/items?pinned=true&limit=50").json()
    assert [i["id"] for i in page["items"]] == [oldest["id"]] and page["next_before"] is None
    unpinned = dclient.get("/api/v1/items?pinned=false&limit=50").json()
    assert len(unpinned["items"]) == 50 and oldest["id"] not in {i["id"] for i in unpinned["items"]}

def test_kind_filter_takes_a_list_and_image(dclient, upload_bytes):
    # make: text "t", link "https://example.com", file a.png (mime image/png),
    # file b.pdf (application/pdf), dir proj/x.txt
    _text(dclient, "t")
    _text(dclient, "https://example.com")
    for name, data, mime in (("a.png", b"png", "image/png"), ("b.pdf", b"pdf", "application/pdf")):
        sha = upload_bytes(dclient, data)
        r = dclient.post("/api/v1/items", json={"kind": "file", "entries": [
            {"path": name, "sha256": sha, "size": len(data), "mime": mime}]})
        assert r.status_code == 201
    sha = upload_bytes(dclient, b"x")
    r = dclient.post("/api/v1/items", json={"kind": "dir", "entries": [
        {"path": "proj/x.txt", "sha256": sha, "size": 1}]})
    assert r.status_code == 201
    label = lambda i: i["title"] or i["text"] or i["entries"][0]["path"]
    kinds = lambda q: sorted(i["kind"] + ":" + label(i)
                             for i in dclient.get(f"/api/v1/items?{q}").json()["items"])
    assert kinds("kind=image") == ["file:a.png"]
    assert kinds("kind=file") == ["file:a.png", "file:b.pdf"]
    assert kinds("kind=link,dir") == ["dir:proj", "link:https://example.com"]
    for bad in ("kind=", "kind=bogus", "kind=text,,dir"):
        r = dclient.get(f"/api/v1/items?{bad}")
        assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_kind")

def test_from_filter_by_sender_device_id(app, dclient, device):
    # a second browser device posts "theirs"; dclient posts "mine"
    from starlette.testclient import TestClient

    other = dclient.post("/api/v1/devices",
                         json={"name": "Other browser", "kind": "browser", "platform": "test"})
    assert other.status_code == 201
    with TestClient(app, headers={"Origin": "https://drop.test",
                                  "X-Drop-Device": other.json()["id"]}) as theirs:
        _text(theirs, "theirs")
    _text(dclient, "mine")
    mine = dclient.get(f"/api/v1/items?from={device['id']}").json()["items"]
    assert [i["text"] for i in mine] == ["mine"]
    assert dclient.get("/api/v1/items?from=01JF00000000000000000000ZZ").json()["items"] == []
    r = dclient.get("/api/v1/items?from=lark-dev")
    assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_from")

def test_since_filter(dclient):
    _text(dclient, "a")
    assert len(dclient.get("/api/v1/items?since=2000-01-01T00:00:00Z").json()["items"]) == 1
    assert dclient.get("/api/v1/items?since=2999-01-01T00:00:00Z").json()["items"] == []
    for bad in ("yesterday", "2026-12-14T10:00:00", "2026-12-14"):
        r = dclient.get(f"/api/v1/items?since={bad}")
        assert (r.status_code, r.json()["error"]["code"]) == (422, "bad_since")

def test_filters_page_with_before(dclient):
    ids = [_text(dclient, f"p{i}", pin=True)["id"] for i in range(5)]
    _text(dclient, "not pinned")
    seen, before = [], None
    while True:
        q = "pinned=true&limit=2" + (f"&before={before}" if before else "")
        page = dclient.get(f"/api/v1/items?{q}").json()
        seen += [i["id"] for i in page["items"]]
        if not (before := page["next_before"]):
            break
    assert seen == ids[::-1]

def test_entries_carry_hash_mtime_and_exec(dclient, upload_bytes):
    sha = upload_bytes(dclient, b"#!/bin/sh\n")
    item = dclient.post("/api/v1/items", json={"kind": "dir", "entries": [
        {"path": "p/run.sh", "sha256": sha.upper(), "size": 10, "mode_exec": True,
         "mtime": "2026-12-14T10:40:00Z"}], "empty_dirs": ["p/empty"]}).json()
    f, d = item["entries"]
    assert (f["sha256"], f["mtime"], f["mode_exec"]) == (sha, "2026-12-14T10:40:00Z", True)
    assert (d["sha256"], d["mtime"], d["mode_exec"]) == (None, None, False)
    listed = dclient.get("/api/v1/items").json()["items"][0]["entries"]
    assert listed == item["entries"]

def test_origin_comes_from_the_listener(app, dclient):
    assert _text(dclient, "w")["origin"] == "web"
    app.state.item_origin = "cli"
    assert _text(dclient, "t")["origin"] == "cli"


def test_a_plain_item_has_empty_delivery_fields(dclient):
    created = dclient.post("/api/v1/items", json={"kind": "text", "text": "x"}).json()
    read = dclient.get(f"/api/v1/items/{created['id']}").json()
    listed = dclient.get("/api/v1/items").json()["items"][0]
    for it in (created, read, listed):
        assert (it["target_device"], it["deliveries"], it["for_this_device"], it["seen"]) == (
            None, [], False, False)


def _other_device(dclient):
    r = dclient.post("/api/v1/devices", json={"name": "Other browser", "kind": "browser"})
    assert r.status_code == 201
    return r.json()["id"]


def _pinned_by(conn, item_id):
    return conn.execute("SELECT pinned_by_device_id FROM items WHERE id = ?",
                        (item_id,)).fetchone()[0]


def test_pin_records_who_pinned(conn, events, settings, dclient, device):
    from drop.common.timeutil import now_utc
    from drop.server import items

    it = dclient.post("/api/v1/items", json={"kind": "text", "text": "x"}).json()
    assert _pinned_by(conn, it["id"]) is None
    assert dclient.put(f"/api/v1/items/{it['id']}/pin", json={}).json()["pinned"] is True
    assert _pinned_by(conn, it["id"]) == device["id"]
    # Pinning a pinned item changes nothing, so a later pin never takes over an earlier one.
    items.set_pinned(conn, events, settings, it["id"], True, now_utc(), _other_device(dclient))
    assert _pinned_by(conn, it["id"]) == device["id"]
    assert dclient.delete(f"/api/v1/items/{it['id']}/pin").json()["pinned"] is False
    assert _pinned_by(conn, it["id"]) is None
    # A pin made at creation is the sender's.
    pinned = dclient.post("/api/v1/items", json={"kind": "text", "text": "y", "pin": True}).json()
    assert _pinned_by(conn, pinned["id"]) == device["id"]
    plain = dclient.post("/api/v1/items", json={"kind": "text", "text": "z"}).json()
    assert _pinned_by(conn, plain["id"]) is None


def test_only_if_pinned_by(conn, events, settings, dclient, device):
    import pytest

    from drop.common.timeutil import now_utc
    from drop.server import items
    from drop.server.errors import ApiError

    other = _other_device(dclient)
    it = dclient.post("/api/v1/items", json={"kind": "text", "text": "x", "pin": True}).json()
    with pytest.raises(ApiError) as exc:
        items.set_pinned(conn, events, settings, it["id"], False, now_utc(), other,
                         only_if_pinned_by=other)
    assert (exc.value.status, exc.value.code) == (409, "pinned_by_owner")
    assert exc.value.message == ("This item was pinned in Drop, not by Claude. Unpin it in the"
                                 " Drop app if it should expire.")
    assert dclient.get(f"/api/v1/items/{it['id']}").json()["pinned"] is True
    done = items.set_pinned(conn, events, settings, it["id"], False, now_utc(), device["id"],
                            only_if_pinned_by=device["id"])
    assert done["pinned"] is False and _pinned_by(conn, it["id"]) is None
    # Pinning is never limited, and an unpinned item unpins quietly.
    assert items.set_pinned(conn, events, settings, it["id"], False, now_utc(), other,
                            only_if_pinned_by=other)["pinned"] is False
    assert items.set_pinned(conn, events, settings, it["id"], True, now_utc(), other,
                            only_if_pinned_by=device["id"])["pinned"] is True
    assert _pinned_by(conn, it["id"]) == other
    # A pin with no pinner (made before migration 0005) is nobody's to unpin this way.
    conn.execute("UPDATE items SET pinned_by_device_id = NULL WHERE id = ?", (it["id"],))
    for who in (other, device["id"]):
        with pytest.raises(ApiError) as exc:
            items.set_pinned(conn, events, settings, it["id"], False, now_utc(), who,
                             only_if_pinned_by=who)
        assert exc.value.code == "pinned_by_owner"
    assert dclient.get(f"/api/v1/items/{it['id']}").json()["pinned"] is True
    # The W route unpins anything.
    assert dclient.delete(f"/api/v1/items/{it['id']}/pin").json()["pinned"] is False


def test_refused_unpin_appends_nothing(conn, events, settings, dclient):
    import pytest

    from drop.common.ids import new_id
    from drop.common.timeutil import now_utc
    from drop.server import items
    from drop.server.errors import ApiError

    it = dclient.post("/api/v1/items", json={"kind": "text", "text": "x", "pin": True}).json()
    mark = conn.execute("SELECT coalesce(max(seq), 0) FROM events").fetchone()[0]
    with pytest.raises(ApiError):
        items.set_pinned(conn, events, settings, it["id"], False, now_utc(), new_id(),
                         only_if_pinned_by=new_id())
    assert conn.execute("SELECT count(*) FROM events WHERE seq > ?", (mark,)).fetchone()[0] == 0


# --- search: q and count (drop.server.search) -----------------------------------------------------


def _ids(c, **params):
    r = c.get("/api/v1/items", params=params)
    assert r.status_code == 200, r.text
    return [i["id"] for i in r.json()["items"]]


def test_list_q_filters_route(dclient):
    a = _text(dclient, "Quarterly budget review")["id"]
    b = _text(dclient, "budget only")["id"]
    _text(dclient, "something else")
    assert _ids(dclient, q="budget") == [b, a]
    assert _ids(dclient, q="BUDGET quarterly") == [a]  # every word, case ignored
    assert _ids(dclient, q="budget nothing") == []
    assert _ids(dclient, q="  review  ") == [a]


def test_list_q_bad_is_422(dclient):
    for q, message in (("", "A search is 1 to 200 characters."),
                       ("   ", "A search is 1 to 200 characters."),
                       ("x" * 201, "A search is 1 to 200 characters."),
                       (" ".join("abcdefghi"), "A search has at most 8 words."),
                       ("a\x00b", "A search has no control characters."),
                       ("abc\u202e", "A search has no control characters.")):
        r = dclient.get("/api/v1/items", params={"q": q})
        assert (r.status_code, r.json()["error"]) == (422, {"code": "bad_q", "message": message})
    # Bytes that are not UTF-8 arrive replaced, never as a lone surrogate, and never fail.
    r = dclient.get("/api/v1/items?q=a%ED%A0%80bc")
    assert r.status_code == 200, r.text


def test_count_true_gives_total_ignoring_cursor(dclient):
    ids = [_text(dclient, f"counted {i}")["id"] for i in range(5)]
    _text(dclient, "not this one")
    page = dclient.get("/api/v1/items", params={"q": "counted", "limit": 2,
                                                "count": "true"}).json()
    assert set(page) == {"items", "next_before", "total"}
    assert page["total"] == 5 and len(page["items"]) == 2
    later = dclient.get("/api/v1/items", params={"q": "counted", "limit": 2, "count": "true",
                                                 "before": page["next_before"]}).json()
    assert later["total"] == 5 and [i["id"] for i in later["items"]] == ids[2:0:-1]
    every = dclient.get("/api/v1/items", params={"count": "true", "limit": 1}).json()
    assert every["total"] == 6


def test_no_total_without_count(dclient):
    _text(dclient, "x")
    for params in ({}, {"q": "x"}, {"count": "false"}):
        assert set(dclient.get("/api/v1/items", params=params).json()) == {"items", "next_before"}


def test_q_and_kind_from_pinned_combine(app, dclient, device):
    from starlette.testclient import TestClient

    link = _text(dclient, "https://example.com/budget")["id"]
    pinned = _text(dclient, "budget pinned", pin=True)["id"]
    plain = _text(dclient, "budget plain")["id"]
    other = dclient.post("/api/v1/devices",
                         json={"name": "Other browser", "kind": "browser", "platform": "test"})
    with TestClient(app, headers={"Origin": "https://drop.test",
                                  "X-Drop-Device": other.json()["id"]}) as theirs:
        _text(theirs, "budget theirs")
    assert _ids(dclient, q="budget", kind="link") == [link]
    assert _ids(dclient, q="budget", pinned="true") == [pinned]
    assert _ids(dclient, q="budget", **{"from": device["id"]}) == [plain, pinned, link]
    assert _ids(dclient, q="budget plain", kind="text", pinned="false",
                since="2000-01-01T00:00:00Z") == [plain]
    page = dclient.get("/api/v1/items", params={"q": "budget", "kind": "text",
                                                "count": "true"}).json()
    assert page["total"] == 3


def test_me_server_says_search_mode(dclient):
    import sqlite3

    from drop.server import search

    probe = sqlite3.connect(":memory:")
    try:
        expected = "fts" if search._fts_works(probe) else "like"
    finally:
        probe.close()
    assert dclient.get("/api/v1/me").json()["server"]["search"] == expected == search.mode()
