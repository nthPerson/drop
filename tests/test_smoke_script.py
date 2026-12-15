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
            self.send_response(401 if behaviour == "origin-refuses" else 200)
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


# --- Why Access turned the cookie away -------------------------------------------------------

AUD = "ab" * 32
LOGIN = f"https://team.cloudflareaccess.com/cdn-cgi/access/login/drop.example?kid={AUD}&meta=x"


def _token(**claims):
    """An unsigned token in the Access shape: the script reads claims, it does not verify."""
    import base64
    import json
    import time

    payload = {"aud": [AUD], "exp": int(time.time()) + 3600, "type": "app",
               "email": "Owner@Example.com", "iss": "https://team.cloudflareaccess.com"}
    payload.update(claims)

    def part(obj):
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    return f"{part({'alg': 'RS256', 'kid': 'k1'})}.{part(payload)}.c2lnbmF0dXJl"


def _refused(cookie):
    r = _run("access", cookie, location=LOGIN)
    assert r.returncode != 0
    assert "FAIL GET /api/v1/me (authenticated): expected 200, got 302" in r.stdout
    hints = [line for line in r.stdout.splitlines() if line.startswith("HINT ")]
    assert len(hints) == 1, r.stdout
    value = cookie.partition("=")[2]
    if value:
        assert value not in r.stdout + r.stderr
    assert "Owner@Example.com" not in r.stdout + r.stderr
    return hints[0]


def test_refused_cookie_with_an_empty_value_says_so():
    assert "empty" in _refused("CF_Authorization=")


def test_refused_cookie_with_another_name_says_so():
    assert "must be named CF_Authorization" in _refused(f"CF_AppSession={_token()}")


@pytest.mark.parametrize("value", ["abc", "a.b", "a.b.c.d", "eyJhbGciOi…", "a b.c.d"])
def test_refused_cookie_that_is_not_a_whole_token_says_so(value):
    assert "not a whole token" in _refused(f"CF_Authorization={value}")


def test_refused_cookie_that_does_not_decode_says_so():
    assert "could not be read" in _refused("CF_Authorization=aaaa.bbbb.cccc")


def test_refused_cookie_from_the_team_site_says_which_cookie_to_copy():
    hint = _refused(f"CF_Authorization={_token(type='org', aud=['cd' * 32])}")
    assert "cloudflareaccess.com" in hint and "the site of the app itself" in hint


def test_refused_cookie_that_expired_says_so():
    import time

    hint = _refused(f"CF_Authorization={_token(exp=int(time.time()) - 7200)}")
    assert "expired 2 hours ago" in hint


def test_refused_cookie_of_another_application_says_so():
    assert "another Access application" in _refused(f"CF_Authorization={_token(aud=['cd' * 32])}")


def test_refused_cookie_that_looks_right_says_what_is_left():
    hint = _refused(f"CF_Authorization={_token()}")
    assert "looks right" in hint and "sign in again" in hint


@pytest.mark.parametrize("length", range(4))
def test_refused_cookie_decodes_whatever_the_padding(length):
    # The payload's base64 length depends on the claims: every remainder must still decode.
    hint = _refused(f"CF_Authorization={_token(type='org', pad='x' * length)}")
    assert "the site of the app itself" in hint


def test_no_hint_when_the_cookie_check_passes():
    r = _run("origin-open", f"CF_Authorization={_token()}")
    assert "PASS GET /api/v1/me" in r.stdout
    assert "HINT" not in r.stdout


def test_token_refused_by_the_app_points_at_its_log():
    token = _token()
    r = _run("origin-refuses", f"CF_Authorization={token}")
    assert "FAIL GET /api/v1/me (authenticated): expected 200, got 401" in r.stdout
    hints = [line for line in r.stdout.splitlines() if line.startswith("HINT ")]
    assert len(hints) == 1 and "access denied" in hints[0]
    assert token not in r.stdout + r.stderr
