import time

import pytest

from drop.server import search

GOOD = {"aud": "AUD", "iss": "https://team.cloudflareaccess.com", "email": "Owner@Example.com"}

def test_valid_token(access_client, access_keys):
    r = access_client.get("/api/v1/me", headers={"Cf-Access-Jwt-Assertion": access_keys.make_token(**GOOD)})
    assert r.status_code == 200 and r.json()["email"] == "owner@example.com"

@pytest.mark.parametrize("claims", [
    {**GOOD, "aud": "OTHER"}, {**GOOD, "iss": "https://evil.cloudflareaccess.com"},
    {**GOOD, "email": "someone@else.com"}, {**GOOD, "exp": int(time.time()) - 10},
])
def test_rejected_claims(access_client, access_keys, claims):
    r = access_client.get("/api/v1/me", headers={"Cf-Access-Jwt-Assertion": access_keys.make_token(**claims)})
    assert r.status_code == 401 and r.json()["error"]["code"] == "signed_out"

def test_missing_header(access_client):
    assert access_client.get("/api/v1/me").status_code == 401

def test_wrong_key(access_client, access_keys):
    assert access_client.get("/api/v1/me", headers={
        "Cf-Access-Jwt-Assertion": access_keys.make_token(**GOOD, sign_with_other_key=True)}).status_code == 401

def test_alg_none_rejected(access_client, access_keys):
    assert access_client.get("/api/v1/me", headers={
        "Cf-Access-Jwt-Assertion": access_keys.make_token(**GOOD, alg="none")}).status_code == 401

def test_healthz_needs_no_token(access_client):
    assert access_client.get("/healthz").status_code == 200


# --- Additional checks beyond the brief's table -------------------------------------------

from drop.server.access import AccessVerifier, AuthError

OWNERS = frozenset({"owner@example.com"})


def _verifier(jwks, calls, now):
    def fetch():
        calls.append(1)
        return jwks() if callable(jwks) else jwks
    return AccessVerifier("team.cloudflareaccess.com", "AUD", OWNERS, fetch_jwks=fetch,
                          clock=lambda: now[0])


def _code(verifier, token):
    with pytest.raises(AuthError) as e:
        verifier.verify(token)
    return e.value.code


def test_verifier_error_codes(access_keys):
    v = _verifier(access_keys.jwks, [], [0.0])
    assert v.verify(access_keys.make_token(**GOOD)) == "owner@example.com"
    assert _code(v, "") == "missing"
    assert _code(v, "not-a-jwt") == "invalid"
    assert _code(v, access_keys.make_token(**{**GOOD, "aud": "OTHER"})) == "wrong_audience"
    assert _code(v, access_keys.make_token(**{**GOOD, "iss": "https://evil"})) == "wrong_issuer"
    assert _code(v, access_keys.make_token(**{**GOOD, "exp": int(time.time()) - 10})) == "expired"
    assert _code(v, access_keys.make_token(**{**GOOD, "email": "x@y.z"})) == "not_owner"
    assert _code(v, access_keys.make_token(**GOOD, sign_with_other_key=True)) == "invalid"
    assert _code(v, access_keys.make_token(**GOOD, alg="none")) == "invalid"
    assert _code(v, access_keys.make_token(**GOOD, kid=None)) == "invalid"
    assert _code(v, access_keys.make_token(**GOOD, kid="unknown")) == "invalid"


@pytest.mark.parametrize("drop", ["exp", "email"])
def test_required_claims(access_keys, drop):
    import jwt
    claims = {k: val for k, val in {**GOOD, "exp": int(time.time()) + 60}.items() if k != drop}
    token = jwt.encode(claims, access_keys.private_key, algorithm="RS256",
                       headers={"kid": access_keys.kid})
    assert _code(_verifier(access_keys.jwks, [], [0.0]), token) == "invalid"


def test_hs256_with_public_key_rejected(access_keys):
    # Algorithm confusion: an HMAC token keyed with the public JWK must never verify.
    import base64
    import hashlib
    import hmac
    import json
    def b64(b): return base64.urlsafe_b64encode(b).rstrip(b"=")
    header = b64(json.dumps({"alg": "HS256", "kid": access_keys.kid}).encode())
    body = b64(json.dumps({**GOOD, "exp": int(time.time()) + 60}).encode())
    secret = json.dumps(access_keys.jwks["keys"][0]).encode()
    sig = b64(hmac.new(secret, header + b"." + body, hashlib.sha256).digest())
    token = (header + b"." + body + b"." + sig).decode()
    assert _code(_verifier(access_keys.jwks, [], [0.0]), token) == "invalid"


def test_unknown_kid_refetch_is_throttled(access_keys):
    calls, now = [], [1000.0]
    v = _verifier(access_keys.jwks, calls, now)
    for i in range(20):
        _code(v, access_keys.make_token(**GOOD, kid=f"bogus-{i}"))
    assert len(calls) == 1
    now[0] += 59
    _code(v, access_keys.make_token(**GOOD, kid="bogus-later"))
    assert len(calls) == 1
    now[0] += 2
    _code(v, access_keys.make_token(**GOOD, kid="bogus-later"))
    assert len(calls) == 2


def test_rotated_key_is_picked_up_on_unknown_kid(access_keys):
    calls, now = [], [1000.0]
    current = {"keys": []}
    v = _verifier(lambda: current, calls, now)
    assert _code(v, access_keys.make_token(**GOOD)) == "invalid"
    current = access_keys.jwks
    now[0] += 61
    assert v.verify(access_keys.make_token(**GOOD)) == "owner@example.com"
    assert len(calls) == 2
    v.verify(access_keys.make_token(**GOOD))
    assert len(calls) == 2


def test_jwks_cached_for_one_hour(access_keys):
    calls, now = [], [1000.0]
    v = _verifier(access_keys.jwks, calls, now)
    v.verify(access_keys.make_token(**GOOD))
    now[0] += 3599
    v.verify(access_keys.make_token(**GOOD))
    assert len(calls) == 1
    now[0] += 2
    v.verify(access_keys.make_token(**GOOD))
    assert len(calls) == 2


def test_failed_refresh_keeps_cached_keys(access_keys):
    calls, now, fail = [], [1000.0], [False]
    def jwks():
        if fail[0]:
            raise OSError("down")
        return access_keys.jwks
    v = _verifier(jwks, calls, now)
    v.verify(access_keys.make_token(**GOOD))
    fail[0] = True
    now[0] += 3601
    assert v.verify(access_keys.make_token(**GOOD)) == "owner@example.com"
    v.verify(access_keys.make_token(**GOOD))
    assert len(calls) == 2  # the failed attempt is not retried within 60 seconds


def test_jwks_failure_without_cache_is_invalid(access_keys):
    def boom():
        raise OSError("down")
    assert _code(_verifier(boom, [], [0.0]), access_keys.make_token(**GOOD)) == "invalid"


def test_verifier_refuses_empty_configuration():
    with pytest.raises(ValueError):
        AccessVerifier("", "AUD", OWNERS)
    with pytest.raises(ValueError):
        AccessVerifier("team.cloudflareaccess.com", "", OWNERS)
    with pytest.raises(ValueError):
        AccessVerifier("team.cloudflareaccess.com", "AUD", frozenset())


def test_401_body_does_not_reveal_reason(access_client, access_keys):
    bodies = {access_client.get("/api/v1/me", headers=h).text for h in (
        {}, {"Cf-Access-Jwt-Assertion": "garbage"},
        {"Cf-Access-Jwt-Assertion": access_keys.make_token(**{**GOOD, "aud": "OTHER"})},
        {"Cf-Access-Jwt-Assertion": access_keys.make_token(**{**GOOD, "email": "x@y.z"})},
    )}
    assert len(bodies) == 1


def test_me_in_dev_mode(client):
    r = client.get("/api/v1/me")
    assert r.status_code == 200
    assert r.json() == {"email": "owner@example.com", "device": None, "server": {
        "chunk_bytes": 8388608, "max_item_bytes": 104857600, "quota_bytes": 21474836480,
        "used_bytes": 0, "expiry_days": 30,
        # the manifest rules the web app checks before uploading (drop.common.paths)
        "max_manifest_entries": 10000, "max_path_depth": 32, "max_segment_bytes": 255,
        "web_url": "https://drop.test",
        # how a search is answered (test_search checks which, against the probe)
        "search": search.mode()},
        "counts": {"pinned": 0, "unread": 0}}


def test_device_header(client, conn):
    from drop.server import db
    with db.tx(conn):
        conn.execute("INSERT INTO devices (id, name, kind, created_at) VALUES "
                     "('D1', 'laptop', 'browser', '2026-12-14T00:00:00Z'), "
                     "('D2', 'old', 'phone', '2026-12-14T00:00:00Z')")
        conn.execute("UPDATE devices SET revoked_at = '2026-12-14T01:00:00Z' WHERE id = 'D2'")
    me = lambda dev: client.get("/api/v1/me", headers={"X-Drop-Device": dev}).json()["device"]
    assert me("D1") == {"id": "D1", "name": "laptop", "kind": "browser"}
    assert me("D2") is None
    assert me("nope") is None


@pytest.mark.parametrize("env", ["prod", "staging", "production", ""])
def test_dev_identity_only_in_dev_and_test(settings, env):
    from dataclasses import replace

    from starlette.testclient import TestClient

    from drop.server.app_web import build_web_app
    app = build_web_app(replace(settings, env=env))
    with TestClient(app) as c:
        assert c.get("/api/v1/me").status_code == 401


@pytest.mark.parametrize("env", ["staging", "production", "PROD", ""])
def test_from_env_rejects_unknown_env(env):
    from drop.server.config import Settings
    with pytest.raises(ValueError, match="DROP_ENV"):
        Settings.from_env({"DROP_ENV": env, "DROP_AUTH_MODE": "dev"})


@pytest.mark.parametrize("env", ["dev", "test"])
def test_from_env_accepts_non_production_envs(env):
    from drop.server.config import Settings
    assert Settings.from_env({"DROP_ENV": env, "DROP_AUTH_MODE": "dev"}).env == env


def _walk(routes, prefix=""):
    # Yields (full_path_template, methods) for every route and mount, via FastAPI's public
    # iter_route_contexts (app.routes holds opaque include wrappers in current FastAPI).
    from fastapi.routing import iter_route_contexts

    for context in iter_route_contexts(routes):
        path, route = prefix + context.path, context.route
        if hasattr(route, "routes"):  # a Mount: probe everything beneath it
            yield from _walk(route.routes, path)
        else:
            yield path, sorted(getattr(route, "methods", None) or ["GET"])


def test_every_route_but_exempt_ones_requires_owner(access_settings, access_keys, tmp_path):
    # Walks app.routes (including routes hidden from the OpenAPI schema and mounts) and checks
    # that each /api/ route answers 401 without a token. Exempt by name: /healthz, /readyz and the static
    # catch-all. Any other route outside /api/ fails the test rather than being skipped.
    import re
    from dataclasses import replace

    from starlette.testclient import TestClient

    from drop.server.app_web import build_web_app
    from drop.server.static import STATIC_ROUTE_PATH

    exempt = {"/healthz", "/readyz", STATIC_ROUTE_PATH}
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>")
    app = build_web_app(replace(access_settings, web_dist=dist), fetch_jwks=lambda: access_keys.jwks)
    with TestClient(app, headers={"Origin": "https://drop.test"}) as client:
        walked = list(_walk(app.routes))
        paths = {path for path, _ in walked}
        assert "/api/v1/me" in paths
        assert exempt <= paths
        for path, methods in walked:
            if path in exempt:
                continue
            assert path.startswith("/api/"), f"unexpected unprotected route {path}"
            url = re.sub(r"\{[^}]+\}", "X", path)
            for method in methods:
                if method in ("HEAD", "OPTIONS"):
                    continue
                r = client.request(method, url, json={})
                assert r.status_code == 401, (method, path, r.status_code)
                assert r.json()["error"]["code"] == "signed_out"


def test_default_fetcher_url_and_timeout(access_keys, monkeypatch):
    import io
    import json
    import urllib.request
    seen = {}
    def fake_urlopen(url, timeout):
        seen.update(url=url, timeout=timeout)
        return io.BytesIO(json.dumps(access_keys.jwks).encode())
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    v = AccessVerifier("team.cloudflareaccess.com", "AUD", OWNERS)
    assert v.verify(access_keys.make_token(**GOOD)) == "owner@example.com"
    assert seen == {"url": "https://team.cloudflareaccess.com/cdn-cgi/access/certs", "timeout": 5}


def test_clock_skew_leeway_for_iat_and_nbf(access_keys):
    v = _verifier(access_keys.jwks, [], [0.0])
    soon = int(time.time()) + 10
    assert v.verify(access_keys.make_token(**GOOD, iat=soon, nbf=soon)) == "owner@example.com"
    assert _code(v, access_keys.make_token(**{**GOOD, "exp": int(time.time()) - 60})) == "expired"
    assert _code(v, access_keys.make_token(**GOOD, nbf=int(time.time()) + 120)) == "invalid"
    assert _code(v, access_keys.make_token(**{**GOOD, "exp": str(int(time.time()) - 5)})) == "expired"
    assert v.verify(access_keys.make_token(**{**GOOD, "exp": str(int(time.time()) + 60)}))


def test_stale_cache_warns_then_is_dropped_after_a_day(access_keys, caplog):
    import logging
    calls, now, fail = [], [1000.0], [False]
    def jwks():
        if fail[0]:
            raise OSError("down")
        return access_keys.jwks
    v = _verifier(jwks, calls, now)
    v.verify(access_keys.make_token(**GOOD))
    fail[0] = True
    now[0] += 3601
    with caplog.at_level(logging.WARNING, logger="drop.server.access"):
        assert v.verify(access_keys.make_token(**GOOD)) == "owner@example.com"
    assert any("cached" in r.getMessage() for r in caplog.records)
    now[0] += 86400 - 3601 - 1
    assert v.verify(access_keys.make_token(**GOOD)) == "owner@example.com"
    now[0] += 2
    assert _code(v, access_keys.make_token(**GOOD)) == "invalid"
    fail[0] = False
    now[0] += 61
    assert v.verify(access_keys.make_token(**GOOD)) == "owner@example.com"


def test_unauthenticated_request_never_touches_database(access_client, monkeypatch):
    from drop.server import db

    def unusable_conn():
        raise RuntimeError("database must not be touched")
    def unusable_connect(*_args):
        raise RuntimeError("database must not be touched")
    access_client.app.dependency_overrides[db.get_conn] = unusable_conn
    monkeypatch.setattr(db, "connect", unusable_connect)
    r = access_client.get("/api/v1/me", headers={"X-Drop-Device": "D1"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "signed_out"
    r = access_client.get("/api/v1/me", headers={"Cf-Access-Jwt-Assertion": "garbage"})
    assert r.status_code == 401


def test_verify_service_requires_common_name_and_no_email(access_keys):
    v = _verifier(access_keys.jwks, [], [0.0])
    base = {"aud": "AUD", "iss": "https://team.cloudflareaccess.com", "sub": "", "type": "app"}
    assert v.verify_service(access_keys.make_token(**base, common_name="abc12345.access")) \
        == "abc12345.access"
    assert [_service_code(v, access_keys.make_token(**claims)) for claims in (
        base, {**base, "common_name": ""}, {**base, "common_name": 7},
        {**base, "common_name": "abc12345.access", "email": "owner@example.com"},
        {**GOOD, "common_name": "abc12345.access"},
        {**base, "common_name": "abc12345.access", "aud": "OTHER"},
        {**base, "common_name": "abc12345.access", "exp": int(time.time()) - 1},
    )] == ["invalid", "invalid", "invalid", "not_service", "not_service", "wrong_audience",
           "expired"]
    # and the owner's check refuses the service token, which has no email
    assert _code(v, access_keys.make_token(**base, common_name="abc12345.access")) == "invalid"


def _service_code(verifier, token):
    with pytest.raises(AuthError) as e:
        verifier.verify_service(token)
    return e.value.code
