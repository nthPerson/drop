"""Listener M (contract C1): only `POST /mcp` and `GET /healthz`, the connector's bearer token on
everything but `/healthz`, its Origin rule, body bound and headers; and the real listener,
started as `main` starts it."""

import json
import logging
from datetime import timedelta

import httpx
import pytest
from starlette.testclient import TestClient

from drop.common.timeutil import from_iso, now_utc, to_iso
from drop.common.version import VERSION
from drop.server import connector as connector_module
from drop.server import db, mcp_registry
from drop.server.events import EventLog

PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}  # legacy era (no version header)


def _unusable_connect(*_args):
    raise RuntimeError("database must not be touched")


def _ping(client, **kwargs):
    return client.post("/mcp", json=PING, **kwargs)


def _bad_token(r):
    assert r.status_code == 401, (r.status_code, r.text)
    assert r.json() == {"error": {"code": "bad_token",
                                  "message": "The connector's token is not valid."}}
    assert r.headers["www-authenticate"] == 'Bearer realm="drop"'


# --- the brief's tests -----------------------------------------------------------------------


def test_every_route_but_healthz_requires_the_connector_token(mcp_app, mcp_anon):
    from test_access import _walk
    walked = list(_walk(mcp_app.routes))
    assert {("/mcp", "POST"), ("/healthz", "GET")} <= {(p, m) for p, ms in walked for m in ms}
    for path, methods in walked:
        if path == "/healthz":
            continue
        for method in methods:
            r = mcp_anon.request(method, path, json={})
            assert r.status_code == 401 and r.json()["error"]["code"] == "bad_token", (method, path)
            assert r.headers["www-authenticate"] == 'Bearer realm="drop"'


def test_m_serves_these_routes_and_no_others(mcp_app):
    from test_access import _walk
    assert sorted((p, m) for p, ms in _walk(mcp_app.routes) for m in ms) == [
        ("/healthz", "GET"), ("/mcp", "DELETE"), ("/mcp", "GET"), ("/mcp", "POST")]


def test_no_connector_means_every_call_is_401(mcp_app, settings, conn):
    with TestClient(mcp_app, headers={"Authorization": "Bearer dropc_" + "A" * 43}) as c:
        _bad_token(_ping(c))
    now = now_utc()
    minted = connector_module.mint(conn, EventLog(conn), now)
    connector_module.revoke(conn, EventLog(conn), now)
    with TestClient(mcp_app, headers={"Authorization": f"Bearer {minted.token}"}) as c:
        _bad_token(_ping(c))


def test_a_replaced_token_is_refused_and_the_new_one_accepted(mcp_app, conn, connector):
    with TestClient(mcp_app, headers={"Authorization": f"Bearer {connector.token}"}) as c:
        assert _ping(c).status_code == 200
        new = connector_module.mint(conn, EventLog(conn), now_utc())
        _bad_token(_ping(c))
        c.headers["Authorization"] = f"Bearer {new.token}"
        assert _ping(c).status_code == 200


def test_refused_tokens(mcp_anon, connector, machine, monkeypatch):
    token = connector.token
    malformed = [
        {"headers": {"Authorization": f"Bearer {machine.token}"}},
        {"headers": {"Authorization": f"Bearer {token}x"}},
        {"headers": {"Authorization": f"Bearer {token[:-1]}"}},
        {"headers": {"Authorization": "Basic b3duZXI6c2VjcmV0"}},
        {"headers": {"Authorization": f"Basic {token}"}},
        {"headers": {"Authorization": f"bearer  {token}"}},
        {"headers": {"Authorization": f"Bearer {token} "}},
        {"headers": {"Authorization": f"Bearer\t{token}"}},
        {"headers": {"Authorization": token}},
        {"headers": {"Authorization": "Bearer"}},
        {"headers": {"Authorization": ""}},
        {"headers": [("Authorization", f"Bearer {token}"), ("Authorization", f"Bearer {token}")]},
        {"params": {"token": token}},
        {"headers": {"Authorisation": f"Bearer {token}"}},
        {},
    ]
    for kwargs in malformed:
        _bad_token(_ping(mcp_anon, **kwargs))
    # A request refused for its shape never reaches the database.
    monkeypatch.setattr(db, "connect", _unusable_connect)
    for kwargs in malformed:
        _bad_token(_ping(mcp_anon, **kwargs))
    monkeypatch.undo()
    for scheme in ("BEARER", "bearer", "bEaReR"):  # the scheme ignores case
        r = _ping(mcp_anon, headers={"Authorization": f"{scheme} {token}"})
        assert r.status_code == 200 and r.json()["result"] == {}, r.text


def test_a_well_formed_unknown_token_asks_the_database(mcp_anon, connector, caplog):
    caplog.set_level(logging.INFO)
    _bad_token(_ping(mcp_anon, headers={"Authorization": "Bearer dropc_" + "A" * 43}))
    _bad_token(_ping(mcp_anon, headers={"Authorization": "Bearer drop_" + "A" * 43}))
    lines = [r.getMessage() for r in caplog.records if "token refused" in r.getMessage()]
    assert lines == ["connector token refused: unknown", "connector token refused: malformed"]


def test_refusals_log_neither_the_header_nor_the_token(mcp_anon, connector, caplog):
    caplog.set_level(logging.DEBUG)
    token = connector.token
    for value in (f"Bearer {token}x", f"Basic {token}", "Bearer dropc_" + "Q" * 43, token):
        _bad_token(_ping(mcp_anon, headers={"Authorization": value}))
    assert token[6:20] not in caplog.text and "Q" * 10 not in caplog.text
    assert "Basic" not in caplog.text and "Bearer" not in caplog.text


def test_connector_token_is_refused_on_t(tclient, connector):
    r = tclient.get("/api/v1/items", headers={"Authorization": f"Bearer {connector.token}"})
    assert (r.status_code, r.json()["error"]["code"]) == (401, "bad_token")


def test_unknown_paths_are_404_without_touching_the_database(mcp_anon, mcp_client, monkeypatch):
    paths = ["/", "/api/v1/items", "/client/", "/.well-known/oauth-protected-resource", "/mcp/",
             "/MCP", "/healthz/", "/readyz", "/api/v1/enroll", "/mcp/x"]
    monkeypatch.setattr(db, "connect", _unusable_connect)
    for c in (mcp_anon, mcp_client):
        for path in paths:
            for method in ("GET", "POST"):
                r = c.request(method, path, json={})
                assert r.status_code == 404, (method, path, r.status_code)
                assert r.json() == {"error": {"code": "not_found",
                                              "message": "There is nothing here."}}


def test_get_and_delete_on_mcp_are_405_after_auth(mcp_client, mcp_anon):
    for method in ("GET", "DELETE"):
        r = mcp_client.request(method, "/mcp")
        assert (r.status_code, r.json()["error"]["code"]) == (405, "method_not_allowed"), method
        assert r.headers["allow"] == "POST"
        _bad_token(mcp_anon.request(method, "/mcp"))


def test_other_methods_on_mcp_are_405_without_touching_the_database(mcp_client, mcp_anon,
                                                                    monkeypatch):
    monkeypatch.setattr(db, "connect", _unusable_connect)
    for c in (mcp_client, mcp_anon):
        for method in ("PUT", "PATCH", "OPTIONS"):
            r = c.request(method, "/mcp", json={})
            assert (r.status_code, r.json()["error"]["code"]) == (405, "method_not_allowed")
            assert r.headers["allow"] == "POST"
        r = c.head("/mcp")
        assert (r.status_code, r.headers["allow"]) == (405, "POST")
        # A CORS preflight from Claude's own origin gets no CORS answer: a browser can never
        # read anything from M.
        for origin in ("https://claude.ai", "https://claude.com"):
            r = c.options("/mcp", headers={"Origin": origin,
                                           "Access-Control-Request-Method": "POST",
                                           "Access-Control-Request-Headers": "authorization"})
            assert (r.status_code, r.headers["allow"]) == (405, "POST")
            assert not [h for h in r.headers if h.lower().startswith("access-control-")]


def test_origin_guard(mcp_client, mcp_anon):
    for origin in ("https://evil.example", "null", "https://claude.ai.evil.example",
                   "http://claude.ai", "https://claude.ai/", "https://CLAUDE.AI"):
        for c in (mcp_client, mcp_anon):
            r = _ping(c, headers={"Origin": origin})
            assert r.status_code == 403 and r.json()["error"]["code"] == "bad_origin", origin
        r = mcp_anon.get("/healthz", headers={"Origin": origin})  # before routing: every path
        assert r.status_code == 403 and r.json()["error"]["code"] == "bad_origin", origin
    for origin in ("https://claude.ai", "https://claude.com"):
        assert _ping(mcp_client, headers={"Origin": origin}).status_code == 200, origin
    assert _ping(mcp_client).status_code == 200  # none: a server-to-server call
    r = _ping(mcp_client, headers=[("Origin", "https://claude.ai"), ("Origin", "https://claude.ai")])
    assert r.status_code == 403 and r.json()["error"]["code"] == "bad_origin"


def test_body_limit_and_content_type(mcp_client, mcp_anon):
    from drop.server.app_mcp import MAX_MCP_BODY_BYTES

    assert MAX_MCP_BODY_BYTES == 524_288

    def body_of(size: int) -> bytes:
        head, tail = b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"pad": "', b'"}}'
        return head + b"x" * (size - len(head) - len(tail)) + tail

    json_type = {"Content-Type": "application/json"}

    def chunks():  # no Content-Length: counted as it arrives
        yield body_of(300_000)
        yield body_of(224_289)

    # With the token: too large is 413, from the length at once or by counting.
    r = mcp_client.post("/mcp", content=body_of(524_289), headers=json_type)
    assert r.json() == {"error": {"code": "body_too_large", "message": "This request is too large."}}
    assert r.status_code == 413
    r = mcp_client.post("/mcp", content=chunks(), headers=json_type)
    assert (r.status_code, r.json()["error"]["code"]) == (413, "body_too_large")
    # Without one: the token is checked before a byte of the body is read.
    _bad_token(mcp_anon.post("/mcp", content=body_of(524_289), headers=json_type))
    _bad_token(mcp_anon.post("/mcp", content=chunks(), headers=json_type))
    r = mcp_client.post("/mcp", content=body_of(524_288), headers=json_type)
    assert r.status_code == 200 and r.json()["result"] == {}, r.text
    for ctype in ("text/plain", "application/x-www-form-urlencoded", "application/jsonx"):
        r = mcp_client.post("/mcp", content=json.dumps(PING), headers={"Content-Type": ctype})
        assert (r.status_code, r.json()["error"]["code"]) == (415, "bad_content_type"), ctype
    r = mcp_client.post("/mcp", content=json.dumps(PING))  # no content type at all
    assert (r.status_code, r.json()["error"]["code"]) == (415, "bad_content_type")
    r = mcp_client.post("/mcp", content=json.dumps(PING),
                        headers={"Content-Type": "application/json; charset=utf-8"})
    assert r.status_code == 200
    _bad_token(mcp_anon.post("/mcp", content=b"x", headers={"Content-Type": "text/plain"}))


def test_the_body_bound_admits_the_largest_post():
    # C4: drop_post takes text of at most POST_MAX_CHARS characters and a title of at most
    # items.MAX_TITLE_CHARS; each character is at most 12 bytes once JSON-escaped (a surrogate
    # pair, \uXXXX\uXXXX). The rest of the message (ids, _meta, names) fits in 64 KiB.
    from drop.server.app_mcp import MAX_MCP_BODY_BYTES
    from drop.server.items import MAX_TITLE_CHARS
    from drop.server.mcp_tools import POST_MAX_CHARS

    assert MAX_MCP_BODY_BYTES >= (POST_MAX_CHARS + MAX_TITLE_CHARS) * 12 + 65_536


def test_headers_on_every_answer(mcp_client, mcp_anon, mcp_app, monkeypatch):
    def check(r, status):
        assert r.status_code == status, (r.status_code, r.text)
        assert r.headers["cache-control"] == "private, no-store"
        assert r.headers.get_list("x-content-type-options") == ["nosniff"]
        assert r.headers["referrer-policy"] == "no-referrer"

    check(_ping(mcp_client), 200)
    check(mcp_client.get("/healthz"), 200)
    check(_ping(mcp_anon), 401)
    check(mcp_client.get("/nothing"), 404)
    check(mcp_client.get("/mcp"), 405)
    check(_ping(mcp_client, headers={"Origin": "https://evil.example"}), 403)
    check(mcp_client.post("/mcp", content=b"x", headers={"Content-Type": "text/plain"}), 415)
    check(mcp_client.post("/mcp", content=b"{" * 600_000,
                          headers={"Content-Type": "application/json"}), 413)
    check(mcp_client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}),
          202)

    def broken(_ctx):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(mcp_app.state, "tools_factory", broken)
    with TestClient(mcp_app, raise_server_exceptions=False,
                    headers=dict(mcp_client.headers)) as c:
        r = _ping(c)
    check(r, 500)
    assert r.json() == {"error": {"code": "internal",
                                  "message": "Something went wrong on the server."}}


def test_a_500_logs_the_route_not_the_path(mcp_app, mcp_client, monkeypatch, caplog):
    def broken(_ctx):
        raise RuntimeError("boom")

    monkeypatch.setattr(mcp_app.state, "tools_factory", broken)
    with TestClient(mcp_app, raise_server_exceptions=False,
                    headers=dict(mcp_client.headers)) as c:
        r = c.post("/mcp?sentinel-path-part", json=PING)
    assert r.status_code == 500
    assert "unhandled error on POST /mcp" in caplog.text
    assert "sentinel-path-part" not in caplog.text


def test_last_seen_written_at_most_once_a_minute(mcp_client, conn, connector):
    connector_id = connector.connector["id"]

    def last_seen():
        return conn.execute("SELECT last_seen_at FROM devices WHERE id = ?",
                            (connector_id,)).fetchone()[0]

    assert last_seen() is None
    assert _ping(mcp_client).status_code == 200
    first = last_seen()
    assert first is not None and abs((from_iso(first) - now_utc()).total_seconds()) < 5
    assert _ping(mcp_client).status_code == 200
    assert last_seen() == first
    stale = to_iso(from_iso(first) - timedelta(seconds=61))
    with db.tx(conn):
        conn.execute("UPDATE devices SET last_seen_at = ? WHERE id = ?", (stale, connector_id))
    assert _ping(mcp_client).status_code == 200
    third = last_seen()
    assert third != stale and abs((from_iso(third) - now_utc()).total_seconds()) < 5
    assert connector_module.status(conn)["last_used_at"] == third


def test_last_used_is_not_stamped_on_a_token_that_replaced_the_one_presented(
        mcp_client, conn, connector, monkeypatch):
    # A request let in with the old token just before "Replace" must not make the new token
    # look used: mint clears last_seen_at, and the write matches the presented token's hash only.
    from drop.server import app_mcp

    real = connector_module.connector_for_token
    replaced = []

    def let_in_then_replaced(c, token):
        row = real(c, token)
        replaced.append(connector_module.mint(conn, EventLog(conn), now_utc()))
        return row

    monkeypatch.setattr(app_mcp.connector, "connector_for_token", let_in_then_replaced)
    assert _ping(mcp_client).status_code == 200
    assert len(replaced) == 1
    assert connector_module.status(conn)["last_used_at"] is None
    monkeypatch.undo()
    mcp_client.headers["Authorization"] = f"Bearer {replaced[0].token}"
    assert _ping(mcp_client).status_code == 200
    assert connector_module.status(conn)["last_used_at"] is not None


def test_initialize_and_discover_through_the_app(mcp, connector):
    legacy = mcp.result("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                       "clientInfo": {"name": "claude-ai", "version": "1"}},
                        era="legacy")
    assert legacy["protocolVersion"] == "2025-11-25"
    assert legacy["serverInfo"] == {"name": "drop", "title": "Drop", "version": VERSION}
    assert legacy["capabilities"] == {"tools": {"listChanged": False}}
    assert legacy["instructions"].startswith("Drop is the owner's private feed")
    names = [t.name for t in mcp_registry.TOOLS]
    assert [t["name"] for t in mcp.result("tools/list", era="legacy")["tools"]] == names
    modern = mcp.result("server/discover")
    assert "2026-07-28" in modern["supportedVersions"] and modern["resultType"] == "complete"
    assert modern["_meta"]["io.modelcontextprotocol/serverInfo"]["version"] == VERSION
    assert [t["name"] for t in mcp.call_list()] == names
    r = mcp.request("tools/list")
    assert r.status_code == 200 and r.headers["content-type"] == "application/json"


def test_the_tools_get_the_request_identity_and_connection(mcp, mcp_app, connector, settings,
                                                           monkeypatch):
    from drop.server import mcp_tools
    from drop.server.enrollment import token_hash

    seen, checked_on = [], []
    real = connector_module.connector_for_token

    def recording(c, token):
        checked_on.append(c)
        return real(c, token)

    def factory(ctx):
        seen.append(ctx)
        assert ctx.conn.execute("SELECT 1").fetchone()[0] == 1  # open during the request
        return mcp_tools.registry(ctx)

    monkeypatch.setattr(connector_module, "connector_for_token", recording)
    monkeypatch.setattr(mcp_app.state, "tools_factory", factory)
    mcp.result("tools/list")
    (ctx,) = seen
    assert len(checked_on) == 1 and ctx.conn is checked_on[0]  # the very Conn the token passed on
    assert ctx.connector_id == connector.connector["id"]
    assert ctx.token_hash == token_hash(connector.token)
    assert ctx.settings is settings and ctx.blobs is mcp_app.state.blobs
    assert ctx.presence is mcp_app.state.presence and ctx.events.conn is ctx.conn
    assert abs((ctx.now - now_utc()).total_seconds()) < 5


def test_deep_nesting_is_a_parse_error(mcp_client):
    for raw in (b"[" * 50_000, b'{"a":' * 50_000, b'{"jsonrpc": "2.0", "id": 1, "method": "ping",'
                b' "params": {"x": ' + b"[" * 50_000 + b"]" * 50_000 + b"}}"):
        r = mcp_client.post("/mcp", content=raw, headers={"Content-Type": "application/json"})
        assert r.status_code == 400 and r.json()["error"]["code"] == -32700, r.text
        assert r.json()["id"] is None
    assert _ping(mcp_client).status_code == 200
    # One level over the explicit limit, which any interpreter parses, is refused the same way;
    # at the limit it is answered.
    from drop.server.mcp_protocol import MAX_JSON_DEPTH

    inner = MAX_JSON_DEPTH - 2  # the message and its params
    for n, status in ((inner, 200), (inner + 1, 400)):
        r = mcp_client.post("/mcp", json={**PING, "params": {"x": json.loads(
            b"[" * n + b"]" * n)}})
        assert r.status_code == status, (n, r.text)
        if status == 400:
            assert r.json()["error"]["code"] == -32700 and r.json()["id"] is None


def test_healthz_needs_no_token_and_no_database(mcp_anon, monkeypatch):
    monkeypatch.setattr(db, "connect", _unusable_connect)
    r = mcp_anon.get("/healthz")
    assert (r.status_code, r.json()) == (200, {"ok": True})


def test_m_adds_nothing_to_w_or_t(client, mclient):
    # What each listener answers today for M's path (W here without the web app's files).
    for method in ("POST", "GET", "DELETE"):
        r = client.request(method, "/mcp", json=PING)
        assert (r.status_code, r.json()) == (404, {"detail": "Not Found"}), method
        r = mclient.request(method, "/mcp", json=PING)
        assert r.status_code == 404 and r.json()["error"]["code"] == "not_found", method


def test_an_anonymous_body_that_never_arrives_is_answered_401(mcp_app, connector):
    """The ASGI app itself, with a `receive` that never returns: the 401 cannot depend on the body
    (a hang here fails on the timeout). With a token of the right shape that is not the live one,
    the database is asked, and still no body is awaited."""
    import asyncio

    def scope(method: str, token: str | None, length: int) -> dict:
        headers = [(b"content-type", b"application/json"), (b"content-length", b"%d" % length),
                   (b"host", b"127.0.0.1:8762")]
        if token is not None:
            headers.append((b"authorization", f"Bearer {token}".encode()))
        return {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
                "http_version": "1.1", "method": method, "scheme": "http", "path": "/mcp",
                "raw_path": b"/mcp", "root_path": "", "query_string": b"", "headers": headers,
                "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8762)}

    async def answer(method: str, token: str | None, length: int) -> tuple[int, bytes]:
        sent = []

        async def receive():
            await asyncio.Event().wait()  # the body never comes

        async def send(message):
            sent.append(message)

        await asyncio.wait_for(mcp_app(scope(method, token, length), receive, send), 5)
        body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
        return sent[0]["status"], body

    for method, token, length, status, code in (
            ("POST", None, 500_000, 401, "bad_token"),
            ("POST", "dropc_" + "B" * 43, 500_000, 401, "bad_token"),
            ("POST", connector.token + "x", 500_000, 401, "bad_token"),
            ("PUT", None, 500_000, 405, "method_not_allowed"),
            ("PATCH", None, 500_000, 405, "method_not_allowed"),
            ("POST", connector.token, 524_289, 413, "body_too_large")):  # the length says so
        got, body = asyncio.run(answer(method, token, length))
        assert (got, json.loads(body)["error"]["code"]) == (status, code), (method, token)


# --- the real listener --------------------------------------------------------------------------


def _status_without_sending_the_body(port: int, method: str, headers: dict[str, str]) -> int:
    """Sends the head of a request that declares a body, and ten bytes of it, then waits (at
    most 3 s, so a server that waits for the rest fails the test) for the status line."""
    import socket

    head = f"{method} /mcp HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n" + "".join(
        f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n"
    with socket.create_connection(("127.0.0.1", port), timeout=3) as sock:
        sock.settimeout(3)
        sock.sendall(head.encode("latin-1") + b'{"jsonrpc"')
        answer = b""
        while b"\r\n" not in answer:
            chunk = sock.recv(4096)  # socket.timeout (an OSError) if no answer comes
            assert chunk, "the server closed the connection without answering"
            answer += chunk
    return int(answer.split(b" ", 2)[1])


def _answered_before_the_body(port: int, token: str) -> None:
    """M checks the token before it reads a byte of the body: a request that declares a large
    body and sends ten bytes is answered at once, unless it carries the live token."""
    json_body = {"Content-Type": "application/json", "Content-Length": "500000"}
    for method, extra, status in (
            ("POST", {}, 401),
            ("POST", {"Authorization": "Bearer dropc_" + "C" * 43}, 401),  # right shape, unknown
            ("POST", {"Authorization": "Bearer " + token + "x"}, 401),
            ("PUT", {}, 405),
            ("PATCH", {}, 405),
            ("POST", {"Authorization": f"Bearer {token}", "Content-Length": "524289"}, 413)):
        got = _status_without_sending_the_body(port, method, {**json_body, **extra})
        assert got == status, (method, extra, got)


def test_the_real_listener(tmp_path):
    """`python -P -m drop.server.main` from a scratch folder: M answers on its own port, a deeply
    nested body is a clean JSON-RPC parse error, and the server still answers afterwards."""
    from tests.agent.test_agent_e2e import _stop
    from tests.test_e2e_cli import Server

    scratch = tmp_path / "cwd"
    scratch.mkdir()
    server = Server(tmp_path, cwd=scratch, isolate=True)
    try:
        server.wait_until_ready()
        c = db.connect(tmp_path / "data" / "drop.db")
        try:
            minted = connector_module.mint(c, EventLog(c), now_utc())
        finally:
            c.close()
        url = f"http://127.0.0.1:{server.mcp}"
        auth = {"Authorization": f"Bearer {minted.token}", "Content-Type": "application/json"}
        http = server.http
        assert http.get(f"{url}/healthz").json() == {"ok": True}
        r = http.post(f"{url}/mcp", content=json.dumps(PING), headers=auth)
        assert (r.status_code, r.json()["result"]) == (200, {}), r.text
        assert r.headers["cache-control"] == "private, no-store"
        for raw in (b"[" * 100_000, b'{"a":' * 100_000, b"[" * 500_000):
            r = http.post(f"{url}/mcp", content=raw, headers=auth)
            assert r.status_code == 400, (r.status_code, r.text, server.output())
            assert r.json()["error"]["code"] == -32700 and r.json()["id"] is None
        r = http.post(f"{url}/mcp", content=b"[" * 600_000, headers=auth)
        assert (r.status_code, r.json()["error"]["code"]) == (413, "body_too_large")
        r = http.post(f"{url}/mcp", content=json.dumps(PING), headers=auth)
        assert (r.status_code, r.json()["result"]) == (200, {}), server.output()
        r = http.post(f"{url}/mcp", content=json.dumps(PING),
                      headers={"Content-Type": "application/json"})
        assert r.status_code == 401 and r.headers["www-authenticate"] == 'Bearer realm="drop"'
        assert http.get(f"{url}/api/v1/items").status_code == 404
        # M is not W or T: neither takes the connector's token, and T is still up.
        r = http.get(f"http://127.0.0.1:{server.tail}/api/v1/items", headers=auth)
        assert r.status_code == 401
        _answered_before_the_body(server.mcp, minted.token)
        r = http.post(f"{url}/mcp", content=json.dumps(PING), headers=auth)
        assert (r.status_code, r.json()["result"]) == (200, {}), server.output()
        assert server.proc.poll() is None
    except httpx.TransportError:
        pytest.fail(f"the server stopped answering:\n{server.output()}")
    finally:
        _stop(server.proc)  # its whole tree on Windows
        server.stop()
