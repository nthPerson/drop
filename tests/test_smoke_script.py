import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "smoke.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("bash") or not shutil.which("curl"),
    reason="smoke.sh needs bash and curl on a POSIX host",
)


def _stub(behaviour, location="https://team.cloudflareaccess.com/cdn-cgi/access/login/x"):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if behaviour == "access":
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b"{}"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            if behaviour == "origin-cacheable":
                self.send_header("Cache-Control", "public, max-age=60")
                self.send_header("CF-Cache-Status", "HIT")
            else:
                self.send_header("Cache-Control", "private, no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return server


def _run(behaviour, *extra, location=None, team=None):
    server = _stub(behaviour, *([location] if location else []))
    try:
        origin = f"http://127.0.0.1:{server.server_address[1]}"
        env = {k: v for k, v in os.environ.items() if k != "DROP_ACCESS_TEAM_DOMAIN"}
        if team:
            env["DROP_ACCESS_TEAM_DOMAIN"] = team
        return subprocess.run(
            ["bash", str(SCRIPT), origin, *extra],
            check=False, capture_output=True, text=True, timeout=30, env=env,
        )
    finally:
        server.shutdown()
        server.server_close()


def test_access_like_origin_passes_and_skips_the_cookie_check():
    r = _run("access")
    assert r.returncode == 0, r.stdout
    assert r.stdout.count("PASS") == 4
    assert "SKIP authenticated check" in r.stdout
    assert "team not checked" in r.stdout


def test_origin_answering_200_fails_every_redirect_check():
    r = _run("origin-open")
    assert r.returncode != 0
    assert r.stdout.count("FAIL") == 4


def test_cookie_check_passes_and_never_prints_the_cookie():
    r = _run("origin-open", "CF_Authorization=sekrit-value")
    assert "PASS GET /api/v1/me" in r.stdout
    assert "sekrit-value" not in r.stdout + r.stderr


def test_cacheable_response_fails_the_cookie_check():
    r = _run("origin-cacheable", "CF_Authorization=sekrit-value")
    assert "FAIL GET /api/v1/me" in r.stdout
    assert r.returncode != 0


@pytest.mark.parametrize(
    "location",
    [
        "https://cloudflareaccess.com.evil.example/login",
        "https://evilcloudflareaccess.com/login",
    ],
)
def test_look_alike_access_host_fails(location):
    r = _run("access", location=location)
    assert r.returncode != 0
    assert r.stdout.count("FAIL") == 4


def test_expected_team_domain_must_match_exactly():
    other = "https://other.cloudflareaccess.com/cdn-cgi/access/login/x"
    r = _run("access", location=other, team="team.cloudflareaccess.com")
    assert r.returncode != 0
    assert r.stdout.count("FAIL") == 4


def test_expected_team_domain_passes_for_the_right_team():
    r = _run("access", team="team.cloudflareaccess.com")
    assert r.returncode == 0, r.stdout
    assert r.stdout.count("PASS") == 4
    assert "team not checked" not in r.stdout


TEAM = "team.cloudflareaccess.com"


@pytest.mark.parametrize("team", [None, TEAM])
@pytest.mark.parametrize(
    "location",
    [
        "https://team.cloudflareaccess.com:x@evil.example/p",
        "https://team.cloudflareaccess.com:443@evil.example/p",
        "https://evil.example\\.team.cloudflareaccess.com/",
        "https://team.cloudflareaccess.com\\@evil.example/",
        "https://",
    ],
)
def test_tricky_locations_fail(location, team):
    r = _run("access", location=location, team=team)
    assert r.returncode != 0, r.stdout
    assert r.stdout.count("FAIL") == 4


@pytest.mark.parametrize("team", [None, TEAM])
@pytest.mark.parametrize(
    "location",
    [
        "https://team.cloudflareaccess.com:443/cdn-cgi/access/login/x",
        "https://TEAM.CloudflareAccess.com/cdn-cgi/access/login/x",
    ],
)
def test_port_and_case_variants_of_the_right_team_pass(location, team):
    r = _run("access", location=location, team=team)
    assert r.returncode == 0, r.stdout
    assert r.stdout.count("PASS") == 4
