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
def conn(settings):
    c = db.connect(settings.data_dir / "drop.db")
    db.migrate(c)
    yield c
    c.close()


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
