import re
from pathlib import Path

COMPOSE = (Path(__file__).parents[1] / "deploy" / "compose.yml").read_text(encoding="utf-8")


def test_every_published_port_is_loopback_only():
    published = re.findall(r'^\s*-\s*"?([^"\s]+:\d+:\d+)"?\s*$', COMPOSE, re.MULTILINE)
    assert published == ["127.0.0.1:8761:8761"]


def test_tailnet_users_is_required():
    assert "DROP_TAILNET_USERS: ${DROP_TAILNET_USERS:?" in COMPOSE


def test_the_image_carries_the_client_wheel():
    dockerfile = (Path(__file__).parents[1] / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY --from=wheel /dist/*.whl /app/client/" in dockerfile
    assert "DROP_CLIENT_DIR=/app/client" in dockerfile
