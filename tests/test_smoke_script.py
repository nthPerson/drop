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


def _stub(behaviour):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if behaviour == "access":
                self.send_response(302)
                self.send_header("Location", "https://team.cloudflareaccess.com/cdn-cgi/access/login/x")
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
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _run(behaviour, *extra):
    server = _stub(behaviour)
    try:
        origin = f"http://127.0.0.1:{server.server_address[1]}"
        return subprocess.run(
            ["bash", str(SCRIPT), origin, *extra],
            check=False, capture_output=True, text=True, timeout=30,
        )
    finally:
        server.shutdown()
        server.server_close()


def test_access_like_origin_passes_and_skips_the_cookie_check():
    r = _run("access")
    assert r.returncode == 0, r.stdout
    assert r.stdout.count("PASS") == 4
    assert "SKIP authenticated check" in r.stdout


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
