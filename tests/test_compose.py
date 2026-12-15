from pathlib import Path

import pytest
import yaml  # PyYAML, through uvicorn[standard]

COMPOSE = (Path(__file__).parents[1] / "deploy" / "compose.yml").read_text(encoding="utf-8")


def published_ports(compose_text):
    """Every entry under every service's `ports:`, in short or long syntax."""
    services = yaml.safe_load(compose_text).get("services") or {}
    return [p for service in services.values() for p in (service.get("ports") or [])]


def _loopback(port):
    if isinstance(port, dict):  # long syntax
        return port.get("host_ip") == "127.0.0.1"
    # Short syntax. A bare number, or "HOST:CONTAINER" without an address, binds every interface.
    return isinstance(port, str) and port.startswith("127.0.0.1:")


def not_loopback(compose_text):
    """The published ports that other machines could reach."""
    return [p for p in published_ports(compose_text) if not _loopback(p)]


def test_every_published_port_is_loopback_only():
    assert published_ports(COMPOSE) == ["127.0.0.1:8761:8761"]
    assert not_loopback(COMPOSE) == []


@pytest.mark.parametrize("ports", [
    '      - "8760:8760"',
    "      - 8760:8760",
    "      - 8760",
    '      - "0.0.0.0:8761:8761"',
    "      - target: 8760\n        published: 8760",
    "      - target: 8760\n        published: 8760\n        host_ip: 0.0.0.0",
])
def test_a_port_open_beyond_loopback_is_caught(ports):
    snippet = f"services:\n  app:\n    image: x\n    ports:\n{ports}\n"
    assert not_loopback(snippet) != []


@pytest.mark.parametrize("ports", [
    '      - "127.0.0.1:8761:8761"',
    "      - target: 8761\n        published: 8761\n        host_ip: 127.0.0.1",
])
def test_a_loopback_port_passes(ports):
    snippet = f"services:\n  app:\n    image: x\n    ports:\n{ports}\n"
    assert len(published_ports(snippet)) == 1
    assert not_loopback(snippet) == []


def test_tailnet_users_is_required():
    assert "DROP_TAILNET_USERS: ${DROP_TAILNET_USERS:?" in COMPOSE


def test_the_image_carries_the_client_wheel():
    dockerfile = (Path(__file__).parents[1] / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY --from=wheel /dist/*.whl /app/client/" in dockerfile
    assert "DROP_CLIENT_DIR=/app/client" in dockerfile


def test_dockerfile_exposes_the_three_listeners():
    dockerfile = (Path(__file__).parents[1] / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    exposed = [line.split()[1:] for line in dockerfile.splitlines() if line.startswith("EXPOSE")]
    assert exposed == [["8760", "8761", "8762"]]
