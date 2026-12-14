import hashlib


def _finish(client, uid, data):
    return client.post(f"/api/v1/uploads/{uid}/finish", json={"sha256": hashlib.sha256(data).hexdigest()})

def _put(client, uid, offset, body):
    return client.put(f"/api/v1/uploads/{uid}?offset={offset}", content=body,
                      headers={"Content-Type": "application/octet-stream"})

def test_two_chunks_then_finish(client, settings):
    data = b"a" * 10 + b"b" * 7
    uid = client.post("/api/v1/uploads", json={"size": len(data)}).json()["id"]
    assert _put(client, uid, 0, data[:10]).json() == {"received": 10}
    assert _put(client, uid, 10, data[10:]).json() == {"received": 17}
    r = _finish(client, uid, data)
    assert r.status_code == 200 and r.json()["size"] == 17
    assert client.get(f"/api/v1/uploads/{uid}").status_code == 404

def test_replayed_chunk_is_idempotent(client):
    data = b"x" * 20
    uid = client.post("/api/v1/uploads", json={"size": 20}).json()["id"]
    _put(client, uid, 0, data[:10])
    assert _put(client, uid, 0, data[:10]).json() == {"received": 10}   # replay
    assert _put(client, uid, 5, data[5:15]).json() == {"received": 15}  # overlap writes tail only
    _put(client, uid, 15, data[15:])
    assert _finish(client, uid, data).status_code == 200

def test_offset_gap(client):
    uid = client.post("/api/v1/uploads", json={"size": 20}).json()["id"]
    r = _put(client, uid, 5, b"zzz")
    assert r.status_code == 409 and r.json()["error"]["code"] == "offset_gap"

def test_zero_byte_file(client):
    uid = client.post("/api/v1/uploads", json={"size": 0}).json()["id"]
    assert _finish(client, uid, b"").json()["sha256"] == hashlib.sha256(b"").hexdigest()

def test_hash_mismatch(client):
    uid = client.post("/api/v1/uploads", json={"size": 3}).json()["id"]
    _put(client, uid, 0, b"abc")
    r = client.post(f"/api/v1/uploads/{uid}/finish", json={"sha256": "0" * 64})
    assert r.status_code == 422 and r.json()["error"]["code"] == "hash_mismatch"

def test_too_large(client, settings):
    r = client.post("/api/v1/uploads", json={"size": settings.max_item_bytes + 1})
    assert r.status_code == 413 and r.json()["error"]["code"] == "item_too_large"

def test_quota(small_quota_client):
    r = small_quota_client.post("/api/v1/uploads", json={"size": 11})
    assert r.status_code == 507 and r.json()["error"]["code"] == "quota_exceeded"

def test_same_content_twice_stores_one_blob(client, conn, upload_bytes):
    a = upload_bytes(client, b"same"); b = upload_bytes(client, b"same")
    assert a == b and conn.execute("SELECT count(*) FROM blobs").fetchone()[0] == 1

def test_blob_check(client, upload_bytes):
    h = upload_bytes(client, b"hello")
    assert client.post("/api/v1/blobs/check", json={"sha256": [h, "f" * 64]}).json() == {"present": [h]}


# --- Additional checks beyond the brief's list ---------------------------------------------

import asyncio

import httpx
import pytest


def _tmp_len(settings, uid):
    return (settings.data_dir / "blobs" / "tmp" / uid).stat().st_size


def _received(conn, uid):
    return conn.execute("SELECT received FROM uploads WHERE id = ?", (uid,)).fetchone()[0]


def test_create_returns_chunk_size_and_records_device(dclient, device, conn, settings):
    r = dclient.post("/api/v1/uploads", json={"size": 5})
    assert r.status_code == 201
    body = r.json()
    assert body["chunk_bytes"] == settings.chunk_bytes and body["received"] == 0
    row = conn.execute("SELECT device_id, size FROM uploads WHERE id = ?", (body["id"],)).fetchone()
    assert row["device_id"] == device["id"] and row["size"] == 5


def test_status(client):
    uid = client.post("/api/v1/uploads", json={"size": 9}).json()["id"]
    _put(client, uid, 0, b"1234")
    assert client.get(f"/api/v1/uploads/{uid}").json() == {"id": uid, "size": 9, "received": 4}


def test_offset_gap_reports_received(client):
    uid = client.post("/api/v1/uploads", json={"size": 20}).json()["id"]
    _put(client, uid, 0, b"abcd")
    r = _put(client, uid, 6, b"zz")
    assert r.status_code == 409
    assert r.json()["error"]["received"] == 4 and r.json()["error"]["message"]


def test_too_many_bytes_writes_nothing(client, conn, settings):
    uid = client.post("/api/v1/uploads", json={"size": 5}).json()["id"]
    _put(client, uid, 0, b"ab")
    r = _put(client, uid, 2, b"cdefgh")
    assert r.status_code == 413 and r.json()["error"]["code"] == "too_many_bytes"
    assert _received(conn, uid) == 2 and _tmp_len(settings, uid) == 2


def test_too_many_bytes_even_when_the_head_is_a_replay(client, conn, settings):
    uid = client.post("/api/v1/uploads", json={"size": 4}).json()["id"]
    _put(client, uid, 0, b"abcd")
    assert _put(client, uid, 0, b"abcde").status_code == 413
    assert _received(conn, uid) == 4 and _tmp_len(settings, uid) == 4


def test_received_matches_temp_file(client, conn, settings):
    uid = client.post("/api/v1/uploads", json={"size": 30}).json()["id"]
    for offset, body in ((0, b"a" * 10), (0, b"a" * 10), (4, b"a" * 12), (16, b"b" * 4)):
        _put(client, uid, offset, body)
        assert _received(conn, uid) == _tmp_len(settings, uid)
    assert _received(conn, uid) == 20


def test_incomplete(client):
    uid = client.post("/api/v1/uploads", json={"size": 4}).json()["id"]
    _put(client, uid, 0, b"ab")
    r = _finish(client, uid, b"abcd")
    assert r.status_code == 409 and r.json()["error"]["code"] == "incomplete"


def test_hash_mismatch_deletes_temp_file_and_row(client, conn, settings):
    uid = client.post("/api/v1/uploads", json={"size": 3}).json()["id"]
    _put(client, uid, 0, b"abc")
    client.post(f"/api/v1/uploads/{uid}/finish", json={"sha256": "0" * 64})
    assert client.get(f"/api/v1/uploads/{uid}").status_code == 404
    assert not (settings.data_dir / "blobs" / "tmp" / uid).exists()


def test_finish_stores_blob(client, conn, blobs):
    data = b"payload"
    uid = client.post("/api/v1/uploads", json={"size": len(data)}).json()["id"]
    _put(client, uid, 0, data)
    h = _finish(client, uid, data).json()["sha256"]
    with blobs.open(h) as f:
        assert f.read() == data
    assert conn.execute("SELECT size FROM blobs WHERE sha256 = ?", (h,)).fetchone()[0] == 7
    assert not blobs.tmp_path(uid).exists()


@pytest.mark.parametrize("uid", ["%2E%2E", "nope", "0" * 25, "0" * 27, "8" + "0" * 25, "0" * 25 + "U"])
def test_bad_upload_ids_are_not_found(client, uid):
    assert client.get(f"/api/v1/uploads/{uid}").status_code == 404
    r = _put(client, uid, 0, b"x")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    r = client.post(f"/api/v1/uploads/{uid}/finish", json={"sha256": "0" * 64})
    assert r.status_code == 404


def test_unknown_upload_is_not_found(client):
    uid = "01" + "0" * 24
    assert client.get(f"/api/v1/uploads/{uid}").json()["error"]["code"] == "not_found"
    assert _put(client, uid, 0, b"x").status_code == 404


@pytest.mark.parametrize("body", [{}, {"size": -1}, {"size": "5"}, {"size": 1.5}, {"size": True}])
def test_bad_size(client, body):
    r = client.post("/api/v1/uploads", json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_request"


def test_negative_offset(client):
    uid = client.post("/api/v1/uploads", json={"size": 4}).json()["id"]
    r = _put(client, uid, -1, b"x")
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_request"


def test_used_bytes_counts_blobs_and_received(small_quota_client, upload_bytes):
    upload_bytes(small_quota_client, b"1234")  # 4 stored
    uid = small_quota_client.post("/api/v1/uploads", json={"size": 6}).json()["id"]
    _put(small_quota_client, uid, 0, b"12")  # 2 received of 6 reserved
    assert small_quota_client.get("/api/v1/me").json()["server"]["used_bytes"] == 6


def test_quota_reserves_declared_sizes_before_any_byte(small_quota_client):
    c = small_quota_client
    assert c.post("/api/v1/uploads", json={"size": 4}).status_code == 201
    assert c.post("/api/v1/uploads", json={"size": 5}).status_code == 201
    r = c.post("/api/v1/uploads", json={"size": 2})  # 4 + 5 + 2 > 10, nothing sent yet
    assert r.status_code == 507 and r.json()["error"]["code"] == "quota_exceeded"
    assert c.post("/api/v1/uploads", json={"size": 1}).status_code == 201  # exactly 10


def test_finish_releases_reservation_and_counts_blob_once(small_quota_client):
    c = small_quota_client
    uid = c.post("/api/v1/uploads", json={"size": 6}).json()["id"]
    assert c.post("/api/v1/uploads", json={"size": 5}).status_code == 507
    _put(c, uid, 0, b"123456")
    assert _finish(c, uid, b"123456").status_code == 200
    assert c.post("/api/v1/uploads", json={"size": 5}).status_code == 507  # blob still counts
    assert c.post("/api/v1/uploads", json={"size": 4}).status_code == 201  # 6 + 4 = 10


def test_deleted_upload_releases_reservation(small_quota_client):
    c = small_quota_client
    uid = c.post("/api/v1/uploads", json={"size": 8}).json()["id"]
    assert c.post("/api/v1/uploads", json={"size": 8}).status_code == 507
    _put(c, uid, 0, b"x" * 8)
    assert c.post(f"/api/v1/uploads/{uid}/finish", json={"sha256": "0" * 64}).status_code == 422
    assert c.post("/api/v1/uploads", json={"size": 8}).status_code == 201


def test_short_temp_file_is_the_truth(client, conn, settings):
    data = bytes(range(20))
    uid = client.post("/api/v1/uploads", json={"size": 20}).json()["id"]
    _put(client, uid, 0, data[:10])
    with open(settings.data_dir / "blobs" / "tmp" / uid, "r+b") as f:
        f.truncate(4)  # lost behind the server's back
    r = _put(client, uid, 10, data[10:])
    assert r.status_code == 409 and r.json()["error"]["code"] == "offset_gap"
    assert r.json()["error"]["received"] == 4
    assert _tmp_len(settings, uid) == 4  # not zero-extended
    assert client.get(f"/api/v1/uploads/{uid}").json()["received"] == 4
    assert _put(client, uid, 4, data[4:]).json() == {"received": 20}
    assert _finish(client, uid, data).status_code == 200


def test_short_temp_file_corrected_on_a_replay(client, conn, settings):
    data = bytes(range(20))
    uid = client.post("/api/v1/uploads", json={"size": 20}).json()["id"]
    _put(client, uid, 0, data[:10])
    with open(settings.data_dir / "blobs" / "tmp" / uid, "r+b") as f:
        f.truncate(4)
    assert _put(client, uid, 0, data[:10]).json() == {"received": 10}  # rewrites bytes 4..10
    assert _received(conn, uid) == _tmp_len(settings, uid) == 10
    _put(client, uid, 10, data[10:])
    assert _finish(client, uid, data).status_code == 200


def test_blob_check_is_case_insensitive(client, upload_bytes):
    h = upload_bytes(client, b"hello")
    assert client.post("/api/v1/blobs/check", json={"sha256": [h.upper()]}).json() == {
        "present": [h]}


@pytest.mark.parametrize("bad", ["f" * 63, "g" * 64, "", 7, None, ["f" * 64]])
def test_blob_check_rejects_malformed_hashes(client, bad):
    r = client.post("/api/v1/blobs/check", json={"sha256": ["f" * 64, bad]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_sha256"


def test_blob_check_limit(client):
    r = client.post("/api/v1/blobs/check", json={"sha256": ["f" * 64] * 10_001})
    assert r.status_code == 422
    assert client.post("/api/v1/blobs/check", json={"sha256": ["f" * 64] * 10_000}).json() == {
        "present": []}


def test_racing_puts_keep_received_equal_to_file_length(app, client, conn, settings):
    # A slow PUT of the first half is overtaken by a fast PUT of the whole file (a client retry
    # with different chunking). Without per-upload serialisation the slow one would record
    # received=1024 after the fast one recorded 2048, while the file holds 2048 bytes.
    data = bytes(range(256)) * 8
    uid = client.post("/api/v1/uploads", json={"size": len(data)}).json()["id"]

    async def slow_head():
        for i in range(0, 1024, 128):
            await asyncio.sleep(0.02)
            yield data[i:i + 128]

    async def whole():
        yield data

    async def race():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver",
                                     headers={"Origin": "https://drop.test"}) as ac:
            def put(body):
                return ac.put(f"/api/v1/uploads/{uid}?offset=0", content=body,
                              headers={"Content-Type": "application/octet-stream"})
            slow = asyncio.create_task(put(slow_head()))
            await asyncio.sleep(0.05)  # let the slow request start streaming first
            fast = await put(whole())
            return await slow, fast

    slow, fast = asyncio.run(race())
    assert slow.status_code == 200 and fast.json() == {"received": len(data)}
    assert _received(conn, uid) == _tmp_len(settings, uid) == len(data)
    assert _finish(client, uid, data).status_code == 200


def _asgi_put(app, uid, pieces, disconnect=False):
    """Drive the ASGI app directly so the test controls exactly what the client sends."""
    sent, messages = [], []
    stream = iter(pieces)

    async def receive():
        try:
            piece = next(stream)
        except StopIteration:
            if disconnect:
                return {"type": "http.disconnect"}
            return {"type": "http.request", "body": b"", "more_body": False}
        sent.append(piece)
        return {"type": "http.request", "body": piece, "more_body": True}

    async def send(message):
        messages.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "PUT",
             "scheme": "http", "path": f"/api/v1/uploads/{uid}", "raw_path": b"",
             "root_path": "", "query_string": b"offset=0", "server": ("testserver", 80),
             "client": ("testclient", 1),
             "headers": [(b"host", b"testserver"), (b"origin", b"https://drop.test"),
                         (b"content-type", b"application/octet-stream"),
                         (b"content-length", b"1")]}  # a lie: never trusted
    asyncio.run(app(scope, receive, send))
    return messages[0]["status"], len(sent)


def test_disconnect_mid_chunk_keeps_what_arrived(app, client, conn, settings):
    uid = client.post("/api/v1/uploads", json={"size": 100}).json()["id"]
    _asgi_put(app, uid, [b"a" * 10, b"b" * 10], disconnect=True)
    assert client.get(f"/api/v1/uploads/{uid}").json()["received"] == 20
    assert _tmp_len(settings, uid) == 20


def test_oversized_body_is_cut_off_early(app, client, conn, settings):
    uid = client.post("/api/v1/uploads", json={"size": 100}).json()["id"]
    status, pieces_read = _asgi_put(app, uid, (b"z" * 30 for _ in range(1000)))
    assert status == 413 and pieces_read == 4
    assert _received(conn, uid) == 0 and _tmp_len(settings, uid) == 0


# --- DELETE /uploads/{id} -------------------------------------------------------------------


def test_delete_releases_reservation(small_quota_client, settings):
    c = small_quota_client
    uid = c.post("/api/v1/uploads", json={"size": 10}).json()["id"]
    _put(c, uid, 0, b"12345")
    assert c.post("/api/v1/uploads", json={"size": 1}).status_code == 507
    r = c.delete(f"/api/v1/uploads/{uid}")
    assert r.status_code == 204 and r.content == b""
    assert c.post("/api/v1/uploads", json={"size": 10}).status_code == 201
    assert not (settings.data_dir / "blobs" / "tmp" / uid).exists()


def test_after_delete_everything_is_not_found(client, settings):
    uid = client.post("/api/v1/uploads", json={"size": 3}).json()["id"]
    _put(client, uid, 0, b"abc")
    assert client.delete(f"/api/v1/uploads/{uid}").status_code == 204
    for r in (client.get(f"/api/v1/uploads/{uid}"), _put(client, uid, 0, b"abc"),
              _finish(client, uid, b"abc"), client.delete(f"/api/v1/uploads/{uid}")):
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert not (settings.data_dir / "blobs" / "tmp" / uid).exists()


def test_delete_of_finished_upload_is_not_found(client, blobs):
    uid = client.post("/api/v1/uploads", json={"size": 2}).json()["id"]
    _put(client, uid, 0, b"ok")
    h = _finish(client, uid, b"ok").json()["sha256"]
    assert client.delete(f"/api/v1/uploads/{uid}").status_code == 404
    assert blobs.exists(h)


def test_delete_with_missing_temp_file(client, settings):
    uid = client.post("/api/v1/uploads", json={"size": 2}).json()["id"]
    (settings.data_dir / "blobs" / "tmp" / uid).unlink()
    assert client.delete(f"/api/v1/uploads/{uid}").status_code == 204


@pytest.mark.parametrize("uid", ["%2E%2E", "nope", "0" * 25, "8" + "0" * 25, "01" + "0" * 24])
def test_delete_bad_or_unknown_id(client, uid):
    r = client.delete(f"/api/v1/uploads/{uid}")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


def _traced(monkeypatch):
    """Log the order in which a chunk is recorded and an upload is deleted."""
    from drop.server import uploads

    events = []
    record, delete = uploads._record, uploads._delete

    def traced_record(*args):
        record(*args)
        events.append("record")

    def traced_delete(*args):
        result = delete(*args)
        events.append("delete")
        return result

    monkeypatch.setattr(uploads, "_record", traced_record)
    monkeypatch.setattr(uploads, "_delete", traced_delete)
    return events


def _async_client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                             headers={"Origin": "https://drop.test"})


def test_delete_waits_for_a_streaming_put(app, client, conn, settings, monkeypatch):
    events = _traced(monkeypatch)
    data = bytes(range(256)) * 4
    uid = client.post("/api/v1/uploads", json={"size": len(data)}).json()["id"]

    async def slow_body():
        for i in range(0, len(data), 128):
            await asyncio.sleep(0.02)
            yield data[i:i + 128]

    async def race():
        async with _async_client(app) as ac:
            put = asyncio.create_task(ac.put(
                f"/api/v1/uploads/{uid}?offset=0", content=slow_body(),
                headers={"Content-Type": "application/octet-stream"}))
            await asyncio.sleep(0.05)  # the PUT is streaming and holds the upload
            deleted = await ac.delete(f"/api/v1/uploads/{uid}")
            return await put, deleted

    put, deleted = asyncio.run(race())
    assert put.json() == {"received": len(data)} and deleted.status_code == 204
    assert events == ["record", "delete"]  # the DELETE waited for the PUT to finish
    assert not (settings.data_dir / "blobs" / "tmp" / uid).exists()
    assert client.get(f"/api/v1/uploads/{uid}").status_code == 404


def test_put_queued_behind_a_delete_is_not_found(app, client, settings, monkeypatch):
    from drop.server import uploads

    events = _traced(monkeypatch)
    uid = client.post("/api/v1/uploads", json={"size": 4}).json()["id"]

    async def race():
        async with _async_client(app) as ac:
            async with uploads._locks.hold(uid):  # stand-in for a request already in progress
                deleted = asyncio.create_task(ac.delete(f"/api/v1/uploads/{uid}"))
                await asyncio.sleep(0.05)  # the DELETE is queued on the lock first
                put = asyncio.create_task(ac.put(
                    f"/api/v1/uploads/{uid}?offset=0", content=b"abcd",
                    headers={"Content-Type": "application/octet-stream"}))
                await asyncio.sleep(0.05)  # then the PUT
            return await deleted, await put

    deleted, put = asyncio.run(race())
    assert deleted.status_code == 204
    assert put.status_code == 404 and put.json()["error"]["code"] == "not_found"
    assert events == ["delete"]
    assert not (settings.data_dir / "blobs" / "tmp" / uid).exists()


@pytest.mark.parametrize("delay", [0, 0.01, 0.03, 0.06])
def test_put_racing_delete_never_errors_or_leaves_a_file(app, client, settings, delay):
    data = b"q" * 1024
    uid = client.post("/api/v1/uploads", json={"size": len(data)}).json()["id"]

    async def body():
        for i in range(0, len(data), 256):
            await asyncio.sleep(0.01)
            yield data[i:i + 256]

    async def race():
        async with _async_client(app) as ac:
            put = asyncio.create_task(ac.put(
                f"/api/v1/uploads/{uid}?offset=0", content=body(),
                headers={"Content-Type": "application/octet-stream"}))
            await asyncio.sleep(delay)
            deleted = await ac.delete(f"/api/v1/uploads/{uid}")
            return await put, deleted

    put, deleted = asyncio.run(race())
    assert deleted.status_code == 204
    completed = put.status_code == 200 and put.json() == {"received": len(data)}
    refused = put.status_code == 404 and put.json()["error"]["code"] == "not_found"
    assert completed or refused
    assert not (settings.data_dir / "blobs" / "tmp" / uid).exists()


# --- final review: a row without its file (F2) ---------------------------------------------


def test_blob_check_reports_a_row_without_its_file_as_missing(client, upload_bytes, blobs, conn):
    h = upload_bytes(client, b"row but no file")
    blobs.path(h).unlink()
    conn.execute("UPDATE blobs SET created_at = '2000-01-01T00:00:00Z' WHERE sha256 = ?", (h,))
    assert client.post("/api/v1/blobs/check", json={"sha256": [h]}).json() == {"present": []}


def test_blob_check_refreshes_what_it_reports_present(client, upload_bytes, conn):
    h = upload_bytes(client, b"refresh me")
    conn.execute("UPDATE blobs SET created_at = '2000-01-01T00:00:00Z' WHERE sha256 = ?", (h,))
    assert client.post("/api/v1/blobs/check", json={"sha256": [h]}).json() == {"present": [h]}
    created = conn.execute("SELECT created_at FROM blobs WHERE sha256 = ?", (h,)).fetchone()[0]
    assert created > "2000-01-01T00:00:00Z"


def test_blob_check_of_unknown_hashes_takes_no_write_lock(client, settings, monkeypatch):
    import sqlite3

    from drop.server import db

    real = db.connect

    def quick(path):  # give up on a lock after 50 ms instead of the production 5 s
        c = real(path)
        c.execute("PRAGMA busy_timeout=50")
        return c

    monkeypatch.setattr(db, "connect", quick)
    blocker = sqlite3.connect(settings.data_dir / "drop.db", isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")  # another writer holds the lock
    try:
        r = client.post("/api/v1/blobs/check", json={"sha256": ["a" * 64]})
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert r.status_code == 200 and r.json() == {"present": []}


def test_blob_check_across_batches(client, upload_bytes):
    h = upload_bytes(client, b"in the second batch")
    wanted = [f"{i:064x}" for i in range(700)] + [h]
    assert client.post("/api/v1/blobs/check", json={"sha256": wanted}).json() == {"present": [h]}


def test_finishing_again_puts_back_a_file_whose_row_survived(dclient, upload_bytes, blobs, conn):
    h = upload_bytes(dclient, b"lost file")
    blobs.path(h).unlink()  # a row without its file (a failed COMMIT after GC, a restore)
    assert upload_bytes(dclient, b"lost file") == h
    assert blobs.path(h).read_bytes() == b"lost file"
    assert conn.execute("SELECT count(*) FROM blobs").fetchone()[0] == 1
    r = dclient.post("/api/v1/items", json={"kind": "file", "entries": [
        {"path": "a.bin", "sha256": h, "size": 9}]})
    assert r.status_code == 201


def test_pending_uploads_are_capped(client, monkeypatch):
    from drop.server import uploads

    monkeypatch.setattr(uploads, "MAX_PENDING_UPLOADS", 3)
    ids = [client.post("/api/v1/uploads", json={"size": 1}).json()["id"] for _ in range(3)]
    r = client.post("/api/v1/uploads", json={"size": 1})
    assert r.status_code == 429 and r.json()["error"]["code"] == "too_many_uploads"
    assert client.delete(f"/api/v1/uploads/{ids[0]}").status_code == 204
    assert client.post("/api/v1/uploads", json={"size": 1}).status_code == 201


def test_pending_upload_cap_is_1000():
    from drop.server import uploads

    assert uploads.MAX_PENDING_UPLOADS == 1000
