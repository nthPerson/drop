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
                              "has_thumb": False}]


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
    types = [r[0] for r in conn.execute("SELECT type FROM events ORDER BY seq")]
    assert types == ["item.created"]  # pinning a pinned item changes nothing
    dclient.delete(f"/api/v1/items/{it['id']}/pin")
    dclient.delete(f"/api/v1/items/{it['id']}")
    types = [r[0] for r in conn.execute("SELECT type FROM events ORDER BY seq")]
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
    rows = conn.execute("SELECT type, device_id FROM events ORDER BY seq").fetchall()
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
