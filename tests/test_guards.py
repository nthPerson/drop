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
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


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


def test_unhandled_errors_keep_headers_and_json_body(app, caplog):
    import logging

    from starlette.testclient import TestClient

    def boom():
        raise RuntimeError("secret detail")
    app.add_api_route("/api/v1/boom", boom)
    app.add_api_route("/boom", boom)
    with caplog.at_level(logging.ERROR), \
            TestClient(app, raise_server_exceptions=False) as c:
        r = c.get("/api/v1/boom")
        assert r.status_code == 500
        assert r.json() == {"error": {"code": "internal",
                                      "message": "Something went wrong on the server."}}
        assert r.headers["cache-control"] == "private, no-store"
        assert "secret detail" not in r.text
        page = c.get("/boom")
        assert page.status_code == 500
        assert page.headers["content-security-policy"] == CSP
        assert page.headers["x-content-type-options"] == "nosniff"
        assert page.headers["referrer-policy"] == "no-referrer"
    assert any(r.exc_info for r in caplog.records if r.name.startswith("drop."))


# --- final review: headers (F14) and JSON body size (F9) -----------------------------------


def test_api_json_responses_are_nosniff_once(client):
    for r in (client.get("/api/v1/me"), client.get("/api/v1/nothing"),
              client.post("/api/v1/devices", json={}, headers={"Origin": "https://evil.test"})):
        assert r.headers.get_list("x-content-type-options") == ["nosniff"]


def test_json_body_over_the_bound_is_refused_before_parsing(client, monkeypatch):
    from drop.server import guards

    monkeypatch.setattr(guards, "MAX_JSON_BODY_BYTES", 64)
    big = {"name": "x" * 100, "kind": "browser"}
    r = client.post("/api/v1/devices", json=big)
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "body_too_large"
    assert r.headers["cache-control"] == "private, no-store"
    assert client.get("/api/v1/devices").json() == {"devices": []}  # nothing was created


def test_json_body_without_content_length_is_counted_as_it_arrives(client, monkeypatch):
    from drop.server import guards

    monkeypatch.setattr(guards, "MAX_JSON_BODY_BYTES", 64)

    def chunks():
        yield b'{"name": "'
        for _ in range(10):
            yield b"x" * 10
        yield b'", "kind": "browser"}'

    r = client.post("/api/v1/devices", content=chunks(),
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["error"]["code"] == "body_too_large"


def test_json_body_within_the_bound_is_accepted(client, monkeypatch):
    from drop.server import guards

    monkeypatch.setattr(guards, "MAX_JSON_BODY_BYTES", 200)

    def chunks():
        yield b'{"name": "streamed", '
        yield b'"kind": "browser"}'

    r = client.post("/api/v1/devices", content=chunks(),
                    headers={"Content-Type": "application/json"})
    assert r.status_code == 201, r.text


def test_the_json_bound_admits_the_largest_manifest_and_text():
    from drop.common.paths import MAX_DEPTH, MAX_MANIFEST_ENTRIES, MAX_SEGMENT_BYTES
    from drop.server import guards
    from drop.server.items import MAX_TEXT_CHARS

    longest_path = MAX_DEPTH * MAX_SEGMENT_BYTES + MAX_DEPTH - 1
    assert guards.MAX_JSON_BODY_BYTES >= MAX_MANIFEST_ENTRIES * (longest_path + 2 * 64 + 255)
    assert guards.MAX_JSON_BODY_BYTES >= MAX_TEXT_CHARS * 12  # every character \\uXXXX-escaped


def test_chunk_uploads_are_not_held_to_the_json_bound(client, monkeypatch):
    from drop.server import guards

    monkeypatch.setattr(guards, "MAX_JSON_BODY_BYTES", 20)
    uid = client.post("/api/v1/uploads", json={"size": 100}).json()["id"]
    r = client.put(f"/api/v1/uploads/{uid}?offset=0", content=b"x" * 100,
                   headers={"Content-Type": "application/octet-stream"})
    assert r.status_code == 200 and r.json() == {"received": 100}


def test_only_ingest_skips_the_origin_check(app):
    # Every mutating API route refuses a request without Origin, except exactly one POST.
    import re

    from fastapi.routing import iter_route_contexts
    from starlette.testclient import TestClient

    exempt = []
    with TestClient(app) as c:  # no Origin
        for context in iter_route_contexts(app.routes):
            methods = getattr(context.route, "methods", None) or set()
            for method in sorted(methods - {"GET", "HEAD", "OPTIONS"}):
                url = re.sub(r"\{[^}]+\}", "X", context.path)
                r = c.request(method, url, json={})
                if r.status_code != 403:
                    exempt.append((method, context.path))
        # matched exactly: a neighbouring path keeps the check
        near = [c.post(p, json={}).status_code for p in
                ("/api/v1/ingest/", "/api/v1/ingestx", "/api/v1//ingest", "/API/v1/ingest")]
    assert exempt == [("POST", "/api/v1/ingest")] and near[:2] == [403, 403]


@pytest.mark.parametrize(("headers", "code"), [
    ({"Sec-Fetch-Site": "cross-site"}, "cross_site"),
    ({"Sec-Fetch-Site": "same-site"}, "cross_site"),
    ({"Origin": "https://evil.example"}, "bad_origin"),
    ({"Origin": "null"}, "bad_origin"),
])
def test_ingest_refuses_browser_cross_site_headers(app, headers, code):
    from starlette.testclient import TestClient

    with TestClient(app) as c:
        r = c.post("/api/v1/ingest", json={"text": "x"}, headers=headers)
    assert (r.status_code, r.json()["error"]["code"]) == (403, code)


def test_ingest_refuses_two_content_types(app):
    from starlette.testclient import TestClient

    with TestClient(app) as c:
        r = c.post("/api/v1/ingest", content=b"x",
                   headers=[("Content-Type", "image/jpeg"), ("Content-Type", "text/plain")])
    assert (r.status_code, r.json()["error"]["code"]) == (415, "bad_content_type")
