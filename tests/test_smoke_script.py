import os
import shutil
import ssl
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


MARKER = "body-that-must-not-be-printed"


def _stub(behaviour, location="https://team.cloudflareaccess.com/cdn-cgi/access/login/x",
          answers=None, tls=None):
    """A local origin. `answers` maps (method, path) to (status, headers) and wins over
    `behaviour`; every request is recorded as (method, path, headers). `tls` is a (cert, key)
    pair: the stub then speaks HTTPS."""
    answers = answers or {}
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            seen.append((self.command, self.path, dict(self.headers.items())))
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            if (self.command, self.path) in answers:
                status, headers = answers[self.command, self.path]
                body = f'{{"note": "{MARKER}"}}'.encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return True
            return False

        def do_POST(self):
            if not self._answer():
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        def do_GET(self):
            if self._answer():
                return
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
    if tls:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(*tls)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    server.seen = seen
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return server


def _run(behaviour, *extra, location=None, team=None, mcp=None, ca=None):
    server = _stub(behaviour, *([location] if location else []))
    try:
        origin = f"http://127.0.0.1:{server.server_address[1]}"
        env = {k: v for k, v in os.environ.items()
               if k not in {"DROP_ACCESS_TEAM_DOMAIN", "DROP_MCP_ORIGIN", "CURL_CA_BUNDLE"}}
        if team:
            env["DROP_ACCESS_TEAM_DOMAIN"] = team
        if mcp is not None:
            env["DROP_MCP_ORIGIN"] = mcp
        if ca:
            env["CURL_CA_BUNDLE"] = str(ca)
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


# --- The Claude connector's hostname (DROP_MCP_ORIGIN) ---------------------------------------

BAD_TOKEN = "dropc_" + "A" * 43
ACCESS_LOGIN = "https://team.cloudflareaccess.com/cdn-cgi/access/login/drop-mcp.example.com"
BYPASS_HINT = ("HINT the MCP hostname is behind Access; it needs a Bypass app "
               "(docs/SETUP.md, Part I)")
RIGHT = {
    ("POST", "/mcp"): (401, {"WWW-Authenticate": 'Bearer realm="drop"',
                             "Content-Type": "application/json"}),
    ("GET", "/"): (404, {"Content-Type": "application/json"}),
    ("GET", "/api/v1/items"): (404, {"Content-Type": "application/json"}),
    ("GET", "/healthz"): (200, {"Content-Type": "application/json"}),
}


@pytest.fixture(scope="module")
def tls(tmp_path_factory):
    """A self-signed certificate for 127.0.0.1: DROP_MCP_ORIGIN must be https, and curl is told
    to trust it through CURL_CA_BUNDLE, so the script itself takes no TLS shortcut.

    It is valid from a day ago to a day ahead. `openssl req -x509` (3.0) can only start it at
    the current second, and a backward step of the wall clock then made curl refuse it as "not
    yet valid" (exit 60) for every request until the clock caught up: the flaky failures."""
    import datetime
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    folder = tmp_path_factory.mktemp("tls")
    cert, key_file = folder / "cert.pem", folder / "key.pem"
    cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    return cert, key_file


def test_the_test_certificate_survives_the_clock_stepping_back(tls):
    """The wall clock can step back by seconds (WSL resyncs it every half minute or so; NTP can
    step a CI runner's). A certificate valid only from the second it was made is then "not yet
    valid" and curl fails every request with exit 60. Valid from a day earlier, it cannot be."""
    import datetime

    from cryptography import x509

    cert = x509.load_pem_x509_certificate(tls[0].read_bytes())
    now = datetime.datetime.now(datetime.UTC)
    assert cert.not_valid_before_utc <= now - datetime.timedelta(hours=12)
    assert cert.not_valid_after_utc >= now + datetime.timedelta(hours=12)


def _run_mcp(tls, answers, suffix=""):
    """W answers like Access does; M is a TLS stub with `answers`. Returns (result, seen).
    `suffix` is appended to the origin given in DROP_MCP_ORIGIN."""
    m = _stub("none", answers=answers, tls=tls)
    try:
        r = _run("access", mcp=f"https://127.0.0.1:{m.server_address[1]}{suffix}", ca=tls[0])
        return r, m.seen
    finally:
        m.shutdown()
        m.server_close()


def _lines(r, word):
    return [line for line in r.stdout.splitlines() if line.startswith(f"{word} mcp-")]


def _names(r, word):
    """The check names on the PASS or FAIL lines: "PASS mcp-healthz: ..." gives mcp-healthz."""
    return [line.split()[1].rstrip(":") for line in _lines(r, word)]


@pytest.mark.parametrize("value", [None, ""])
def test_mcp_checks_skip_without_origin(value):
    r = _run("access", mcp=value)
    assert r.returncode == 0, r.stdout
    assert "SKIP mcp (DROP_MCP_ORIGIN not set)" in r.stdout
    assert r.stdout.count("PASS") == 4
    assert "mcp-" not in r.stdout


def test_mcp_skip_leaves_a_failure_a_failure():
    r = _run("origin-open")
    assert r.returncode != 0
    assert "SKIP mcp (DROP_MCP_ORIGIN not set)" in r.stdout


def test_mcp_checks_pass_on_the_right_answers(tls):
    r, seen = _run_mcp(tls, RIGHT)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _names(r, "PASS") == [
        "mcp-anonymous", "mcp-bad-token", "mcp-unrouted", "mcp-healthz"], r.stdout
    assert _lines(r, "FAIL") == []
    output = r.stdout + r.stderr
    assert MARKER not in output
    assert BAD_TOKEN not in output
    # What M was asked: the two POSTs differ only in the token, and nothing sent an Origin.
    posts = [h for method, path, h in seen if (method, path) == ("POST", "/mcp")]
    assert len(posts) == 2
    assert "Authorization" not in posts[0]
    assert posts[1]["Authorization"] == f"Bearer {BAD_TOKEN}"
    assert all(h["Content-Type"] == "application/json" for h in posts)
    assert {(m, p) for m, p, _ in seen} == set(RIGHT)
    assert not any("Origin" in h for _, _, h in seen)


@pytest.mark.parametrize(("change", "failing", "hint"), [
    ({("POST", "/mcp"): (200, {})}, {"mcp-anonymous", "mcp-bad-token"}, False),
    ({("POST", "/mcp"): (401, {})}, {"mcp-anonymous"}, False),
    ({("POST", "/mcp"): (401, {"WWW-Authenticate": 'Basic realm="drop"'})},
     {"mcp-anonymous"}, False),
    ({("POST", "/mcp"): (302, {"Location": ACCESS_LOGIN})},
     {"mcp-anonymous", "mcp-bad-token"}, True),
    ({("GET", "/healthz"): (302, {"Location": ACCESS_LOGIN})}, {"mcp-healthz"}, True),
    ({("GET", "/"): (200, {})}, {"mcp-unrouted"}, False),
    ({("GET", "/api/v1/items"): (401, {})}, {"mcp-unrouted"}, False),
    ({("GET", "/healthz"): (401, {})}, {"mcp-healthz"}, False),
    ({("GET", "/healthz"): (302, {"Location": "https://elsewhere.example/healthz"})},
     {"mcp-healthz"}, False),
])
def test_mcp_checks_fail_on_each_wrong_answer(tls, change, failing, hint):
    r, seen = _run_mcp(tls, {**RIGHT, **change})
    assert r.returncode == 1, r.stdout + r.stderr
    assert set(_names(r, "FAIL")) == failing, r.stdout
    assert len(_lines(r, "PASS")) == 4 - len(failing), r.stdout
    assert r.stdout.count(BYPASS_HINT) == (1 if hint else 0), r.stdout
    assert MARKER not in r.stdout + r.stderr
    # A redirect is reported, never followed.
    assert {(m, p) for m, p, _ in seen} == set(RIGHT)


def test_mcp_origin_that_does_not_answer_fails(tls):
    import socket

    # Bound and not listening, for the whole run: a connection is refused at once, and no other
    # process can take the port. (Closing it first let a parallel run's stub take it: curl then
    # reached that stub and failed with exit 35 or 60 instead.)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        r = _run("access", mcp=f"https://127.0.0.1:{s.getsockname()[1]}", ca=tls[0])
    assert r.returncode == 1
    assert len(_lines(r, "FAIL")) == 4, r.stdout
    assert "no answer (curl exit 7)" in r.stdout


def test_mcp_origin_with_a_final_slash_is_used_without_it(tls):
    """As for the public origin, a final `/` is forgiven: the checks run against the origin."""
    r, seen = _run_mcp(tls, RIGHT, suffix="/")
    assert r.returncode == 0, r.stdout + r.stderr
    assert _names(r, "PASS") == [
        "mcp-anonymous", "mcp-bad-token", "mcp-unrouted", "mcp-healthz"], r.stdout
    assert {(m, p) for m, p, _ in seen} == set(RIGHT)


@pytest.mark.parametrize("value", [
    "http://x", "https://x/path", "https://x y", "https://x//", "https://", "x",
    "https://user@x", "https://x:port", " https://x", "https://x/mcp", "https://x/mcp/",
])
def test_mcp_origin_is_validated(value):
    r = _run("access", mcp=value)
    assert r.returncode == 2, r.stdout
    assert "PASS" not in r.stdout
    # The message names the variable and what it must be: the origin alone, without /mcp.
    assert "DROP_MCP_ORIGIN" in r.stderr
    assert "https://drop-mcp.example.com" in r.stderr
    assert "without /mcp" in r.stderr
