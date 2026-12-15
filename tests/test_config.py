"""Settings read from the environment (more of them are tested in tests/test_health.py and
tests/test_tailnet.py)."""

import pytest

from drop.server.config import Settings


def test_mcp_port_default_and_env():
    assert Settings.from_env({"DROP_ENV": "dev"}).mcp_port == 8762
    assert Settings.from_env({"DROP_ENV": "dev", "DROP_MCP_PORT": "9000"}).mcp_port == 9000


def test_bad_port_names_its_variable():
    for name in ("DROP_WEB_PORT", "DROP_TAILNET_PORT", "DROP_MCP_PORT"):
        for value in ("x", "0", "70000", "", " 80", "+80", "8_0", "٨٠"):
            with pytest.raises(ValueError) as caught:
                Settings.from_env({"DROP_ENV": "dev", name: value})
            assert str(caught.value) == f"{name} must be a port number (1-65535)", (name, value)


def test_every_port_in_range_is_accepted():
    s = Settings.from_env({"DROP_ENV": "dev", "DROP_WEB_PORT": "1", "DROP_TAILNET_PORT": "65535",
                           "DROP_MCP_PORT": "08762"})
    assert (s.web_port, s.tailnet_port, s.mcp_port) == (1, 65535, 8762)


def test_the_three_ports_must_differ():
    pairs = [("DROP_WEB_PORT", "DROP_TAILNET_PORT"), ("DROP_WEB_PORT", "DROP_MCP_PORT"),
             ("DROP_TAILNET_PORT", "DROP_MCP_PORT")]
    for first, second in pairs:
        with pytest.raises(ValueError) as caught:
            Settings.from_env({"DROP_ENV": "dev", first: "9100", second: "9100"})
        assert str(caught.value) == f"{first} and {second} must be different ports"
    # The defaults clash with a variable set to one of them, too.
    with pytest.raises(ValueError, match="^DROP_TAILNET_PORT and DROP_MCP_PORT must"):
        Settings.from_env({"DROP_ENV": "dev", "DROP_MCP_PORT": "8761"})
    with pytest.raises(ValueError, match="^DROP_WEB_PORT and DROP_TAILNET_PORT must"):
        Settings.from_env({"DROP_ENV": "dev", "DROP_WEB_PORT": "1", "DROP_TAILNET_PORT": "1",
                           "DROP_MCP_PORT": "1"})
