def test_post_without_origin_refused(client):
    r = client.post("/api/v1/devices", json={"name": "x", "kind": "browser"}, headers={"Origin": ""})
    assert r.status_code == 403 and r.json()["error"]["code"] == "bad_origin"

def test_post_cross_site_refused(client):
    r = client.post("/api/v1/devices", json={"name": "x", "kind": "browser"},
                    headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "cross_site"

def test_form_post_refused(client):
    r = client.post("/api/v1/devices", data={"name": "x"})
    assert r.status_code == 415

def test_api_responses_are_no_store(client):
    assert client.get("/api/v1/me").headers["cache-control"] == "private, no-store"


# --- Additional checks beyond the brief ---------------------------------------------------

import pytest

CSP = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; "
       "img-src 'self' blob: data:; media-src 'self' blob:; object-src 'none'; "
       "frame-ancestors 'none'; base-uri 'none'")


def test_other_origin_refused(client):
    r = client.post("/api/v1/devices", json={}, headers={"Origin": "https://evil.test"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "bad_origin"
    assert r.headers["cache-control"] == "private, no-store"


def test_missing_origin_header_refused(app):
    from starlette.testclient import TestClient
    with TestClient(app) as c:
        r = c.post("/api/v1/devices", json={})
    assert r.status_code == 403 and r.json()["error"]["code"] == "bad_origin"


@pytest.mark.parametrize("ctype", ["text/plain", "multipart/form-data; boundary=x",
                                   "application/octet-stream", "application/jsonx"])
def test_post_needs_json(client, ctype):
    r = client.post("/api/v1/devices", content=b"{}", headers={"Content-Type": ctype})
    assert r.status_code == 415 and r.json()["error"]["code"] == "bad_content_type"


@pytest.mark.parametrize("method", ["PUT", "PATCH"])
def test_put_patch_need_json(client, method):
    r = client.request(method, "/api/v1/items/X", content=b"x",
                       headers={"Content-Type": "text/plain"})
    assert r.status_code == 415


def test_json_with_charset_passes_guard(client):
    r = client.post("/api/v1/devices", content=b"{}",
                    headers={"Content-Type": "application/json; charset=utf-8",
                             "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "bad_name"  # reached the route


def test_upload_put_accepts_octet_stream(client):
    ok = client.put("/api/v1/uploads/01ABC?offset=0", content=b"x",
                    headers={"Content-Type": "application/octet-stream"})
    assert ok.status_code == 404 and ok.json()["error"]["code"] == "not_found"  # reached the route
    bad = client.post("/api/v1/uploads/01ABC", content=b"x",
                      headers={"Content-Type": "application/octet-stream"})
    assert bad.status_code == 415
    nested = client.put("/api/v1/uploads/01ABC/x", content=b"x",
                        headers={"Content-Type": "application/octet-stream"})
    assert nested.status_code == 415


def test_delete_exempt_from_content_type_but_not_origin(client):
    assert client.delete("/api/v1/items/X").status_code == 404
    r = client.delete("/api/v1/items/X", headers={"Origin": "https://evil.test"})
    assert r.status_code == 403


def test_safe_methods_not_guarded(client):
    r = client.get("/api/v1/me", headers={"Origin": "https://evil.test",
                                           "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 200


def test_non_api_security_headers(client):
    r = client.get("/healthz")
    assert r.headers["content-security-policy"] == CSP
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert "cache-control" not in r.headers


def test_unknown_api_path_is_no_store(client):
    assert client.get("/api/v1/nothing").headers["cache-control"] == "private, no-store"
