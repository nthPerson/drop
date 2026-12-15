import pytest
from starlette.testclient import TestClient

from drop.server import db
from drop.server.app_web import build_web_app
from drop.server.config import Settings


@pytest.fixture
def settings(tmp_path):
    return Settings(
        env="test",
        data_dir=tmp_path,
        public_origin="https://drop.test",
        access_team_domain="",
        access_aud="",
        owner_emails=frozenset({"owner@example.com"}),
        auth_mode="dev",
        web_dist=None,
    )


@pytest.fixture
def app(settings):
    return build_web_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app, headers={"Origin": "https://drop.test"}) as c:
        yield c


@pytest.fixture
def tailnet_settings(settings):
    from dataclasses import replace

    return replace(settings, tailnet_users=frozenset({"owner@example.com"}))


@pytest.fixture
def tailnet_app(tailnet_settings, app):
    """Listener T over `app`'s broker and blob store, so W and T see one database."""
    from drop.server.app_tailnet import build_tailnet_app

    return build_tailnet_app(tailnet_settings, broker=app.state.broker, blobs=app.state.blobs)


@pytest.fixture
def tclient(tailnet_app):
    """A tailnet client without a device token."""
    with TestClient(tailnet_app, base_url="http://127.0.0.1:8761") as c:
        yield c


@pytest.fixture
def machine(conn):
    from drop.common.timeutil import now_utc
    from drop.server import enrollment

    code = enrollment.mint_code(conn, now_utc()).code
    return enrollment.redeem_code(conn, code, "lark-dev", "linux", now_utc())


@pytest.fixture
def mclient(tailnet_app, machine):
    """A tailnet client holding `machine`'s token, as the CLI sends it."""
    with TestClient(tailnet_app, base_url="http://127.0.0.1:8761",
                    headers={"Authorization": f"Bearer {machine.token}",
                             "Drop-Client-Version": "0.2.0"}) as c:
        yield c


@pytest.fixture
def blobs(settings):
    from drop.server.blobs import BlobStore

    return BlobStore(settings.data_dir / "blobs")


@pytest.fixture
def device(client):
    r = client.post("/api/v1/devices",
                    json={"name": "Test browser", "kind": "browser", "platform": "test"})
    assert r.status_code == 201
    return r.json()


@pytest.fixture
def dclient(app, device):
    with TestClient(app, headers={"Origin": "https://drop.test",
                                  "X-Drop-Device": device["id"]}) as c:
        yield c


@pytest.fixture
def small_quota_client(settings):
    from dataclasses import replace

    with TestClient(build_web_app(replace(settings, quota_bytes=10)),
                    headers={"Origin": "https://drop.test"}) as c:
        yield c


@pytest.fixture
def upload_bytes():
    import hashlib

    def upload(client, data: bytes) -> str:
        r = client.post("/api/v1/uploads", json={"size": len(data)})
        assert r.status_code == 201
        uid = r.json()["id"]
        r = client.put(f"/api/v1/uploads/{uid}?offset=0", content=data,
                       headers={"Content-Type": "application/octet-stream"})
        assert r.status_code == 200
        r = client.post(f"/api/v1/uploads/{uid}/finish",
                        json={"sha256": hashlib.sha256(data).hexdigest()})
        assert r.status_code == 200
        return r.json()["sha256"]

    return upload


@pytest.fixture
def conn(settings):
    c = db.connect(settings.data_dir / "drop.db")
    db.migrate(c)
    yield c
    c.close()


@pytest.fixture
def events(conn):
    from drop.server.events import EventLog

    return EventLog(conn)


_KID = "test-key"


def _rsa_key():
    from cryptography.hazmat.primitives.asymmetric import rsa

    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="session")
def access_keys():
    import json
    import time
    from types import SimpleNamespace

    import jwt
    from jwt.algorithms import RSAAlgorithm

    key, other_key = _rsa_key(), _rsa_key()
    public_jwk = {**json.loads(RSAAlgorithm.to_jwk(key.public_key())), "kid": _KID,
                  "alg": "RS256", "use": "sig"}
    jwks = {"keys": [public_jwk]}
    _default_kid = object()

    def make_token(*, sign_with_other_key=False, alg="RS256", kid=_default_kid, **claims):
        payload = {"exp": int(time.time()) + 300, **claims}
        headers = {} if kid is None else {"kid": _KID if kid is _default_kid else kid}
        if alg == "none":
            return jwt.encode(payload, None, algorithm="none", headers=headers)
        signer = other_key if sign_with_other_key else key
        return jwt.encode(payload, signer, algorithm=alg, headers=headers)

    return SimpleNamespace(private_key=key, other_key=other_key, kid=_KID, jwks=jwks,
                           make_token=make_token)


@pytest.fixture
def access_settings(settings):
    from dataclasses import replace

    return replace(settings, auth_mode="access", access_team_domain="team.cloudflareaccess.com",
                   access_aud="AUD")


@pytest.fixture
def access_client(access_settings, access_keys):
    app = build_web_app(access_settings, fetch_jwks=lambda: access_keys.jwks)
    with TestClient(app, headers={"Origin": "https://drop.test"}) as c:
        yield c
