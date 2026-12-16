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
        gen = _zip_stream(entries, lambda e: store.open(e.sha256))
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


def _dir_item(dclient, upload_bytes, files, empty_dirs=(), title=None):
    entries = [{"path": p, "sha256": upload_bytes(dclient, data), "size": len(data),
                "mode_exec": exe} for p, data, exe in files]
    body = {"kind": "dir", "entries": entries, "empty_dirs": list(empty_dirs)}
    if title:
        body["title"] = title
    r = dclient.post("/api/v1/items", json=body)
    assert r.status_code == 201, r.text
    return r.json()


_LONG = "n" * 196 + ".txt"
_ZIP_CASES = {
    "one empty folder": ([], ["p"]),
    "an empty file": ([("p/e.bin", b"", False)], []),
    "non-ascii": ([("été/ñ.txt", "ñ".encode(), False)], []),
    "200-character name": ([(f"d/{_LONG}", b"long", False)], []),
    "exec file": ([("bin/run.sh", b"#!/bin/sh\n", True)], []),
    "a file of CHUNK + 1 bytes": ([("p/big.bin", b"\x01" * (256 * 1024 + 1), False)], []),
    "3 files and 2 empty folders": (
        [("d/a.txt", b"a", False), ("d/b/c.txt", b"cc", True), ("d/z", b"", False)],
        ["d/e1", "d/b/e2"]),
}


@pytest.mark.parametrize("case", list(_ZIP_CASES))
def test_zip_content_length_equals_body(dclient, upload_bytes, case):
    files, dirs = _ZIP_CASES[case]
    assert len(_LONG) == 200
    it = _dir_item(dclient, upload_bytes, files, dirs)
    r = dclient.get(f"/api/v1/items/{it['id']}/zip")
    assert r.status_code == 200
    assert int(r.headers["content-length"]) == len(r.content)
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert z.testzip() is None
    assert set(z.namelist()) == {p for p, _, _ in files} | {d + "/" for d in dirs}
    for path, data, exe in files:
        assert z.read(path) == data
        assert bool((z.getinfo(path).external_attr >> 16) & 0o111) == exe
    for d in dirs:
        assert z.getinfo(d + "/").is_dir()


def test_untitled_files_zip_named_after_first_file(dclient, upload_bytes):
    entries = [{"path": p, "sha256": upload_bytes(dclient, p.encode()), "size": len(p)}
               for p in ("report.pdf", "b.txt", "c")]
    it = dclient.post("/api/v1/items", json={"kind": "files", "entries": entries}).json()
    cd = dclient.get(f"/api/v1/items/{it['id']}/zip").headers["content-disposition"]
    assert cd.endswith("filename*=UTF-8''report%20and%202%20more.zip")
    assert 'filename="report and 2 more.zip"' in cd


@pytest.mark.parametrize("first,expected", [
    ("archive.tar.gz", "archive.tar%20and%201%20more.zip"),  # stem: before the last dot
    ("README", "README%20and%201%20more.zip"),  # no dot: the whole name
    (".bashrc", ".bashrc%20and%201%20more.zip"),  # nothing before the dot: the whole name
])
def test_untitled_files_zip_stem_forms(dclient, upload_bytes, first, expected):
    entries = [{"path": p, "sha256": upload_bytes(dclient, p.encode()), "size": len(p)}
               for p in (first, "other")]
    it = dclient.post("/api/v1/items", json={"kind": "files", "entries": entries}).json()
    cd = dclient.get(f"/api/v1/items/{it['id']}/zip").headers["content-disposition"]
    assert cd.endswith("''" + expected)


def test_titled_and_dir_zip_names_unchanged(dclient, upload_bytes, conn):
    ha = upload_bytes(dclient, b"a"); hb = upload_bytes(dclient, b"b")
    titled = dclient.post("/api/v1/items", json={"kind": "files", "title": "Holiday", "entries": [
        {"path": "a.txt", "sha256": ha, "size": 1}, {"path": "b.txt", "sha256": hb, "size": 1}]}).json()
    cd = dclient.get(f"/api/v1/items/{titled['id']}/zip").headers["content-disposition"]
    assert cd.endswith("''Holiday.zip")
    folder = _dir_item(dclient, upload_bytes, [("photos/a.jpg", b"a", False)])
    cd = dclient.get(f"/api/v1/items/{folder['id']}/zip").headers["content-disposition"]
    assert cd.endswith("''photos.zip")
    with conn:  # a folder item without a title (none is made today) keeps the id fallback
        conn.execute("UPDATE items SET title = '' WHERE id = ?", (folder["id"],))
    cd = dclient.get(f"/api/v1/items/{folder['id']}/zip").headers["content-disposition"]
    assert f'filename="drop-{folder["id"]}.zip"' in cd


def test_missing_blob_still_404_before_any_byte(dclient, upload_bytes, blobs):
    import hashlib
    it = _dir_item(dclient, upload_bytes, [("p/a.txt", b"present", False),
                                           ("p/b.txt", b"vanishes", False)])
    blobs.path(hashlib.sha256(b"vanishes").hexdigest()).unlink()
    with dclient.stream("GET", f"/api/v1/items/{it['id']}/zip") as r:
        assert r.status_code == 404
        assert r.headers["content-type"] == "application/json"
        assert r.read().startswith(b'{"error"')


@pytest.mark.parametrize("on_disk", [b"shorte", b"shorter!"], ids=["shorter", "longer"])
def test_blob_of_another_size_is_404_before_any_byte(dclient, upload_bytes, blobs, on_disk):
    import hashlib
    it = _dir_item(dclient, upload_bytes, [("p/a.txt", b"present", False),
                                           ("p/b.txt", b"shorter", False)])
    blobs.path(hashlib.sha256(b"shorter").hexdigest()).write_bytes(on_disk)
    r = dclient.get(f"/api/v1/items/{it['id']}/zip")
    assert r.status_code == 404 and _code(r) == "not_found"


@pytest.mark.parametrize("on_disk", [b"x" * 9, b"x" * 11], ids=["shorter", "longer"])
def test_blob_changing_size_mid_stream_raises_never_pads(on_disk):
    import asyncio
    from datetime import UTC, datetime

    from drop.server.downloads import BlobSizeError, _zip_stream, _ZipEntry, zip_length

    stamp = datetime(2024, 1, 1, tzinfo=UTC)
    entries = [_ZipEntry("a", False, "ab" * 32, 10, False, stamp),
               _ZipEntry("b", False, "cd" * 32, 1, False, stamp)]
    sources = {"a": on_disk, "b": b"y"}
    got = []

    async def run():
        async for part in _zip_stream(entries, lambda e: io.BytesIO(sources[e.path])):
            got.append(part)
    with pytest.raises(BlobSizeError):
        asyncio.run(run())
    sent = b"".join(got)
    assert len(sent) < zip_length(entries)
    assert b"PK\x05\x06" not in sent  # no end record: the client never gets a closed archive
    assert b"y" not in sent and sent.count(b"x") <= 10


def test_zip_length_reads_no_blob_and_stays_small():
    import tracemalloc
    from datetime import UTC, datetime

    from drop.server.downloads import _zip_parts, _ZipEntry, zip_length

    stamp = datetime(2024, 1, 1, tzinfo=UTC)
    size = 100 * 1024 * 1024
    entries = [_ZipEntry("big.bin", False, "ab" * 32, size, True, stamp),
               _ZipEntry("dir", True, None, 0, False, stamp)]
    tracemalloc.start()
    try:
        length = zip_length(entries)  # sha256 points nowhere: a read would fail
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 8 * 1024 * 1024
    assert length > size

    class Zeros(io.RawIOBase):  # an independent source of the same bytes
        def __init__(self, n):
            self.n = n

        def read(self, k=-1):
            k = min(k, self.n); self.n -= k
            return bytes(k)
    assert sum(len(p) for p in _zip_parts(entries, lambda e: Zeros(e.size))) == length


def test_zip_head_and_range_unchanged(dclient, upload_bytes):
    it = _dir_item(dclient, upload_bytes, [("p/a.txt", b"abc", False)])
    url = f"/api/v1/items/{it['id']}/zip"
    full = dclient.get(url)
    r = dclient.get(url, headers={"Range": "bytes=0-9"})
    assert r.status_code == 200 and r.content == full.content
    assert r.headers["content-length"] == full.headers["content-length"]
    assert "content-range" not in r.headers
    assert dclient.head(url).status_code == 405  # no HEAD today (FastAPI adds none); kept
