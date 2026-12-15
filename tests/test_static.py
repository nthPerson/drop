from dataclasses import replace

import pytest
from starlette.testclient import TestClient

from drop.server.app_web import build_web_app
from drop.server.guards import CSP

INDEX = "<!doctype html><title>Drop</title><script type=module src=/assets/app-abc123.js></script>"
SCRIPT = "console.log('drop');"
SW = "self.addEventListener('fetch', () => {});"
MANIFEST = '{"name": "Drop", "start_url": "/"}'


@pytest.fixture
def web_dist(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(INDEX)
    (dist / "assets" / "app-abc123.js").write_text(SCRIPT)
    (dist / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    (dist / "sw.js").write_text(SW)
    (dist / "manifest.webmanifest").write_text(MANIFEST)
    return dist


@pytest.fixture
def web_client(settings, web_dist):
    app = build_web_app(replace(settings, web_dist=web_dist))
    with TestClient(app, headers={"Origin": "https://drop.test"}) as c:
        yield c


def test_root_serves_index_with_csp_and_no_cache(web_client):
    r = web_client.get("/")
    assert r.status_code == 200
    assert r.text == INDEX
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-cache"
    assert r.headers["content-security-policy"] == CSP


def test_client_route_falls_back_to_index(web_client):
    r = web_client.get("/some/client/route")
    assert r.status_code == 200
    assert r.text == INDEX
    assert r.headers["cache-control"] == "no-cache"
    assert r.headers["content-security-policy"] == CSP


def test_hashed_asset_is_immutable(web_client):
    r = web_client.get("/assets/app-abc123.js")
    assert r.status_code == 200
    assert r.text == SCRIPT
    assert "javascript" in r.headers["content-type"]
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_missing_asset_is_404_not_index(web_client):
    r = web_client.get("/assets/missing.js")
    assert r.status_code == 404
    assert INDEX not in r.text


def test_plain_file_is_served(web_client):
    r = web_client.get("/favicon.svg")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in r.text


def test_sw_and_manifest_no_cache(web_client):
    # A browser checks for a new worker and manifest on its own schedule: neither may sit in a cache
    # unchecked, or an update (and a fix to the worker's rules) would never be picked up.
    sw = web_client.get("/sw.js")
    assert sw.status_code == 200
    assert sw.text == SW
    assert sw.headers["cache-control"] == "no-cache"
    # A worker script must be served as JavaScript (Windows' registry can say text/plain).
    assert sw.headers["content-type"].startswith("text/javascript")
    manifest = web_client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.headers["cache-control"] == "no-cache"


def test_manifest_content_type(web_client):
    r = web_client.get("/manifest.webmanifest")
    assert r.headers["content-type"].startswith("application/manifest+json")
    assert r.json()["name"] == "Drop"


def test_sw_is_only_at_the_root(web_client):
    # Only `/sw.js` is the worker; the same name elsewhere is the app's shell, as any unknown path.
    r = web_client.get("/assets/sw.js")
    assert r.status_code == 404


def test_unknown_api_path_is_json_404(web_client):
    r = web_client.get("/api/v1/nope")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")
    assert r.json()["error"]["code"] == "not_found"
    assert r.headers["cache-control"] == "private, no-store"


def test_healthz_still_works(web_client):
    assert web_client.get("/healthz").json() == {"ok": True}


def test_api_still_works(web_client):
    assert web_client.get("/api/v1/me").status_code == 200


@pytest.mark.parametrize(
    "path",
    [
        "/../pyproject.toml",
        "/%2e%2e/pyproject.toml",
        "/assets/..%2f..%2fpyproject.toml",
        "/assets/../../pyproject.toml",
        "/..%5cpyproject.toml",
        "/assets/..%5c..%5cpyproject.toml",
        "/%2e%2e/%2e%2e/etc/passwd",
    ],
)
def test_traversal_never_leaves_web_dist(web_client, path):
    r = web_client.get(path)
    assert "[project]" not in r.text
    assert "root:" not in r.text
    assert r.status_code in (200, 404)
    if r.status_code == 200:
        assert r.text == INDEX


def test_symlink_out_of_dist_is_not_followed(web_client, web_dist, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret")
    try:
        (web_dist / "leak.txt").symlink_to(secret)
    except OSError:
        pytest.skip("symlinks unavailable")
    r = web_client.get("/leak.txt")
    assert "top secret" not in r.text


def test_post_to_root_is_not_served(web_client):
    assert web_client.post("/", json={}).status_code in (404, 405)


def test_head_is_served(web_client):
    r = web_client.head("/")
    assert r.status_code == 200
    assert r.content == b""


def test_no_web_dist_means_no_static_routes(client):
    assert client.get("/").status_code == 404
    assert client.get("/assets/app-abc123.js").status_code == 404


def test_dist_without_index_registers_nothing(settings, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    app = build_web_app(replace(settings, web_dist=empty))
    with TestClient(app) as c:
        assert c.get("/").status_code == 404
