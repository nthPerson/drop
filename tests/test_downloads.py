import io
import zipfile

import pytest
from starlette.requests import ClientDisconnect


def _file_item(dclient, upload_bytes, name, data, mime):
    h = upload_bytes(dclient, data)
    return dclient.post("/api/v1/items", json={"kind": "file",
        "entries": [{"path": name, "sha256": h, "size": len(data), "mime": mime}]}).json()

def test_png_inline_with_safety_headers(dclient, upload_bytes):
    it = _file_item(dclient, upload_bytes, "a.png", b"\x89PNG....", "image/png")
    r = dclient.get(f"/api/v1/items/{it['id']}/files/0")
    assert r.content == b"\x89PNG...." and r.headers["content-type"] == "image/png"
    assert r.headers["content-disposition"].startswith("inline")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-security-policy"] == "sandbox; default-src 'none'"

def test_svg_and_html_are_attachments(dclient, upload_bytes):
    for name, mime in (("x.svg", "image/svg+xml"), ("x.html", "text/html"), ("x.pdf", "application/pdf")):
        it = _file_item(dclient, upload_bytes, name, b"<svg onload=alert(1)>", mime)
        r = dclient.get(f"/api/v1/items/{it['id']}/files/0")
        assert r.headers["content-type"] == "application/octet-stream"
        assert r.headers["content-disposition"].startswith("attachment")

def test_range(dclient, upload_bytes):
    it = _file_item(dclient, upload_bytes, "v.mp4", b"0123456789", "video/mp4")
    r = dclient.get(f"/api/v1/items/{it['id']}/files/0", headers={"Range": "bytes=2-5"})
    assert r.status_code == 206 and r.content == b"2345" and r.headers["content-range"] == "bytes 2-5/10"
    assert dclient.get(f"/api/v1/items/{it['id']}/files/0", headers={"Range": "bytes=50-"}).status_code == 416

def test_hostile_filename_header(dclient, upload_bytes):
    it = _file_item(dclient, upload_bytes, 'rés"umé.pdf', b"x", "application/pdf")
    cd = dclient.get(f"/api/v1/items/{it['id']}/files/0").headers["content-disposition"]
    assert cd.count('"') == 2 and "filename*=UTF-8''" in cd

def test_zip_keeps_tree_empty_dirs_and_zero_byte_files(dclient, upload_bytes):
    h1 = upload_bytes(dclient, b"one"); h0 = upload_bytes(dclient, b"")
    it = dclient.post("/api/v1/items", json={"kind": "dir", "entries": [
        {"path": "p/a/one.txt", "sha256": h1, "size": 3}, {"path": "p/zero.bin", "sha256": h0, "size": 0}],
        "empty_dirs": ["p/logs"]}).json()
    z = zipfile.ZipFile(io.BytesIO(dclient.get(f"/api/v1/items/{it['id']}/zip").content))
    assert set(z.namelist()) == {"p/a/one.txt", "p/zero.bin", "p/logs/"}
    assert z.read("p/a/one.txt") == b"one" and z.read("p/zero.bin") == b""

def test_zip_with_unicode_names(dclient, upload_bytes):
    ha = upload_bytes(dclient, b"a"); hb = upload_bytes(dclient, b"b")
    it = dclient.post("/api/v1/items", json={"kind": "files", "entries": [
        {"path": "résumé (1).txt", "sha256": ha, "size": 1}, {"path": "日本.txt", "sha256": hb, "size": 1}]}).json()
    r = dclient.get(f"/api/v1/items/{it['id']}/zip")
    assert set(zipfile.ZipFile(io.BytesIO(r.content)).namelist()) == {"résumé (1).txt", "日本.txt"}
    assert r.headers["content-disposition"].startswith("attachment")

def test_deleted_item_not_downloadable(dclient, upload_bytes):
    it = _file_item(dclient, upload_bytes, "a.txt", b"x", "text/plain")
    dclient.delete(f"/api/v1/items/{it['id']}")
    assert dclient.get(f"/api/v1/items/{it['id']}/files/0").status_code == 404


# ---- beyond the brief ----

def _url(it, idx=0, tail=""):
    return f"/api/v1/items/{it['id']}/files/{idx}{tail}"

def _code(r):
    return r.json()["error"]["code"]

def test_each_safety_header_has_exactly_one_value(dclient, upload_bytes):
    it = _file_item(dclient, upload_bytes, "a.png", b"png", "image/png")
    r = dclient.get(_url(it))
    for name, value in (("content-security-policy", "sandbox; default-src 'none'"),
                        ("x-content-type-options", "nosniff"),
                        ("cross-origin-resource-policy", "same-origin"),
                        ("accept-ranges", "bytes"),
                        ("cache-control", "private, no-store"),
                        ("content-length", "3")):
        assert r.headers.get_list(name) == [value], name

def test_full_response_content_length_and_download_flag(dclient, upload_bytes):
    it = _file_item(dclient, upload_bytes, "a.png", b"png", "image/png")
    r = dclient.get(_url(it) + "?download=1")
    assert r.headers["content-disposition"].startswith("attachment")
    assert r.headers["content-type"] == "image/png" and r.content == b"png"

def test_mime_with_params_and_case_is_not_sniffed(dclient, upload_bytes):
    it = _file_item(dclient, upload_bytes, "a.png", b"<html>", "IMAGE/PNG")
    r = dclient.get(_url(it))
    assert r.headers["content-type"] == "image/png"
    it = _file_item(dclient, upload_bytes, "b", b"<html>", "text/html")
    assert dclient.get(_url(it)).headers["content-type"] == "application/octet-stream"

@pytest.mark.parametrize("rng,status,body,crange", [
    ("bytes=2-", 206, b"23456789", "bytes 2-9/10"),
    ("bytes=-3", 206, b"789", "bytes 7-9/10"),
    ("bytes=-50", 206, b"0123456789", "bytes 0-9/10"),
    ("bytes=5-500", 206, b"56789", "bytes 5-9/10"),
    ("bytes=9-9", 206, b"9", "bytes 9-9/10"),
    ("bytes=10-", 416, None, "bytes */10"),
    ("bytes=5-2", 416, None, "bytes */10"),
    ("bytes=-0", 416, None, "bytes */10"),
    ("bytes=0-1,4-5", 200, b"0123456789", None),
    ("bytes=abc", 200, b"0123456789", None),
    ("items=0-1", 200, b"0123456789", None),
    ("bytes=-", 200, b"0123456789", None),
])
def test_range_forms(dclient, upload_bytes, rng, status, body, crange):
    it = _file_item(dclient, upload_bytes, "v.mp4", b"0123456789", "video/mp4")
    r = dclient.get(_url(it), headers={"Range": rng})
    assert r.status_code == status
    assert r.headers.get("content-range") == crange
    if body is not None:
        assert r.content == body and r.headers["content-length"] == str(len(body))
    else:
        assert _code(r) == "range_not_satisfiable"

def test_zero_length_file(dclient, upload_bytes):
    it = _file_item(dclient, upload_bytes, "e.bin", b"", "video/mp4")
    for rng in (None, "bytes=0-", "bytes=5-", "bytes=-3"):
        r = dclient.get(_url(it), headers={"Range": rng} if rng else {})
        assert r.status_code == 200 and r.content == b"" and r.headers["content-length"] == "0"

def test_large_file_streams_exact_range(dclient, upload_bytes):
    data = bytes(range(256)) * 4096 * 3  # 3 MiB
    it = _file_item(dclient, upload_bytes, "big.mp4", data, "video/mp4")
    assert dclient.get(_url(it)).content == data
    r = dclient.get(_url(it), headers={"Range": "bytes=1000-2000000"})
    assert r.content == data[1000:2000001]

def test_bad_index_dir_entry_and_text_item_are_404(dclient, upload_bytes):
    h = upload_bytes(dclient, b"x")
    it = dclient.post("/api/v1/items", json={"kind": "dir", "entries": [
        {"path": "p/a", "sha256": h, "size": 1}], "empty_dirs": ["p/d"]}).json()
    assert dclient.get(_url(it, 0)).status_code == 200
    for idx in ("1", "2", "-1", "x", "1.5", "00000000000000000000", "٣"):
        r = dclient.get(_url(it, idx))
        assert r.status_code == 404 and _code(r) == "not_found", idx
    text = dclient.post("/api/v1/items", json={"kind": "text", "text": "hi"}).json()
    assert dclient.get(_url(text)).status_code == 404
    assert dclient.get(f"/api/v1/items/{text['id']}/zip").status_code == 404
    assert dclient.get("/api/v1/items/nope/files/0").status_code == 404

def test_missing_blob_file_is_clean_404(dclient, upload_bytes, blobs):
    it = _file_item(dclient, upload_bytes, "a.png", b"gone", "image/png")
    import hashlib
    blobs.path(hashlib.sha256(b"gone").hexdigest()).unlink()
    r = dclient.get(_url(it))
    assert r.status_code == 404 and _code(r) == "not_found"
    assert dclient.get(f"/api/v1/items/{it['id']}/zip").status_code == 404

def test_thumb(dclient, upload_bytes):
    h = upload_bytes(dclient, b"full"); t = upload_bytes(dclient, b"RIFFthumb")
    it = dclient.post("/api/v1/items", json={"kind": "file", "entries": [
        {"path": "a.png", "sha256": h, "size": 4, "mime": "image/png", "thumb_sha256": t}]}).json()
    r = dclient.get(_url(it, 0, "/thumb"))
    assert r.status_code == 200 and r.content == b"RIFFthumb"
    assert r.headers["content-type"] == "image/webp"
    assert r.headers["content-security-policy"] == "sandbox; default-src 'none'"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cross-origin-resource-policy"] == "same-origin"
    plain = _file_item(dclient, upload_bytes, "b.png", b"zz", "image/png")
    assert dclient.get(_url(plain, 0, "/thumb")).status_code == 404
    dclient.delete(f"/api/v1/items/{it['id']}")
    assert dclient.get(_url(it, 0, "/thumb")).status_code == 404

def test_zip_names_title_mtime_and_files_kind(dclient, upload_bytes):
    ha = upload_bytes(dclient, b"a"); hb = upload_bytes(dclient, b"bb")
    it = dclient.post("/api/v1/items", json={"kind": "files", "title": 'My "pack"', "entries": [
        {"path": "a.txt", "sha256": ha, "size": 1, "mtime": "2020-03-04T05:06:08Z"},
        {"path": "b.txt", "sha256": hb, "size": 2}]}).json()
    r = dclient.get(f"/api/v1/items/{it['id']}/zip")
    assert r.headers["content-type"] == "application/zip"
    cd = r.headers["content-disposition"]
    assert cd.startswith("attachment") and "My%20%22pack%22.zip" in cd
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert all(i.compress_type == zipfile.ZIP_STORED for i in z.infolist())
    assert z.getinfo("a.txt").date_time == (2020, 3, 4, 5, 6, 8)
    created = it["created_at"]
    y, mo, d, h, mi = z.getinfo("b.txt").date_time[:5]
    assert f"{y}-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}" == created[:16]
    assert z.testzip() is None

def test_zip_untitled_falls_back_to_item_id(dclient, upload_bytes):
    ha = upload_bytes(dclient, b"a"); hb = upload_bytes(dclient, b"b")
    it = dclient.post("/api/v1/items", json={"kind": "files", "entries": [
        {"path": "a", "sha256": ha, "size": 1}, {"path": "b", "sha256": hb, "size": 1}]}).json()
    cd = dclient.get(f"/api/v1/items/{it['id']}/zip").headers["content-disposition"]
    assert f'filename="drop-{it["id"]}.zip"' in cd

def test_zip_of_deleted_item_404(dclient, upload_bytes):
    ha = upload_bytes(dclient, b"a"); hb = upload_bytes(dclient, b"b")
    it = dclient.post("/api/v1/items", json={"kind": "files", "entries": [
        {"path": "a", "sha256": ha, "size": 1}, {"path": "b", "sha256": hb, "size": 1}]}).json()
    dclient.delete(f"/api/v1/items/{it['id']}")
    assert dclient.get(f"/api/v1/items/{it['id']}/zip").status_code == 404

def test_downloads_need_owner(access_client):
    for path in ("/api/v1/items/x/files/0", "/api/v1/items/x/files/0/thumb", "/api/v1/items/x/zip"):
        r = access_client.get(path)
        assert r.status_code == 401 and _code(r) == "signed_out"

def test_zip_has_no_accept_ranges(dclient, upload_bytes):
    ha = upload_bytes(dclient, b"a"); hb = upload_bytes(dclient, b"b")
    it = dclient.post("/api/v1/items", json={"kind": "files", "entries": [
        {"path": "a", "sha256": ha, "size": 1}, {"path": "b", "sha256": hb, "size": 1}]}).json()
    r = dclient.get(f"/api/v1/items/{it['id']}/zip")
    assert "accept-ranges" not in r.headers
    assert r.headers["content-security-policy"] == "sandbox; default-src 'none'"
    assert r.headers.get_list("cache-control") == ["private, no-store"]

def test_streams_close_their_files_when_the_client_goes_away(tmp_path):
    import asyncio
    from datetime import UTC, datetime

    from drop.server.blobs import BlobStore
    from drop.server.downloads import _FileResponse, _zip_stream, _ZipEntry

    store = BlobStore(tmp_path)
    sha = "ab" * 32
    store.path(sha).parent.mkdir(parents=True)
    store.path(sha).write_bytes(b"x" * 1_000_000)
    opened = []
    real_open = store.open
    store.open = lambda s: opened.append(real_open(s)) or opened[-1]
    stamp = datetime(2024, 1, 1, tzinfo=UTC)
    entries = [_ZipEntry("a", False, sha, 1_000_000, False, stamp),
               _ZipEntry("b", False, sha, 1_000_000, False, stamp)]

    async def zip_case():
        gen = _zip_stream(entries, store)
        await anext(gen)
        await anext(gen)
        await gen.aclose()
    asyncio.run(zip_case())
    assert len(opened) == 1 and opened[0].closed  # never reached the second blob

    async def file_case():
        f = store.open(sha)
        response = _FileResponse(f, 1_000_000, status=200, headers={}, media_type="video/mp4")
        sent = 0

        async def send(message):
            nonlocal sent
            sent += 1
            if sent == 2:
                raise OSError("client gone")

        async def receive():
            await asyncio.sleep(10)
        with pytest.raises(ClientDisconnect):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        return f
    assert asyncio.run(file_case()).closed
