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
