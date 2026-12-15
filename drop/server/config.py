import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

NON_PRODUCTION_ENVS = frozenset({"dev", "test"})
KNOWN_ENVS = NON_PRODUCTION_ENVS | {"prod"}
_PORT = re.compile(r"[0-9]{1,5}")


@dataclass(frozen=True)
class Settings:
    env: str  # "dev" | "test" | "prod"
    data_dir: Path
    public_origin: str
    access_team_domain: str
    access_aud: str
    owner_emails: frozenset[str]
    auth_mode: str  # "access" | "dev"
    web_dist: Path | None = None
    max_item_bytes: int = 104857600
    quota_bytes: int = 21474836480
    chunk_bytes: int = 8388608
    expiry_days: int = 30
    tailnet_url: str | None = None  # listener T as clients reach it, e.g. through tailscale serve
    client_dir: Path | None = None  # holds the client wheel that listener T serves
    tailnet_users: frozenset[str] = frozenset()  # Tailscale logins allowed on listener T
    web_port: int = 8760  # listener W
    tailnet_port: int = 8761  # listener T
    mcp_port: int = 8762  # listener M (the Claude connector)

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "Settings":
        env = environ.get("DROP_ENV", "dev")
        if env not in KNOWN_ENVS:
            raise ValueError(f"DROP_ENV must be one of {', '.join(sorted(KNOWN_ENVS))}")
        auth_mode = environ.get("DROP_AUTH_MODE", "access")
        team_domain = environ.get("DROP_ACCESS_TEAM_DOMAIN", "")
        aud = environ.get("DROP_ACCESS_AUD", "")
        owners = _lower_set(environ.get("DROP_OWNER_EMAILS", ""))
        tailnet_users = _lower_set(environ.get("DROP_TAILNET_USERS", ""))
        if env == "prod":
            if auth_mode != "access":
                raise ValueError("DROP_AUTH_MODE must be 'access' when DROP_ENV=prod")
            for name, value in (
                ("DROP_ACCESS_TEAM_DOMAIN", team_domain),
                ("DROP_ACCESS_AUD", aud),
                ("DROP_OWNER_EMAILS", owners),
            ):
                if not value:
                    raise ValueError(f"{name} is required when DROP_ENV=prod")
            if not tailnet_users:
                raise ValueError("DROP_TAILNET_USERS is required when DROP_ENV=prod")
        web_dist = environ.get("DROP_WEB_DIST")
        # Stripped of trailing slashes first, so a bare "https://" is refused too.
        tailnet_url = environ.get("DROP_TAILNET_URL", "").strip().rstrip("/") or None
        if tailnet_url is not None and not tailnet_url.startswith("https://"):
            raise ValueError("DROP_TAILNET_URL must start with https://")
        client_dir = environ.get("DROP_CLIENT_DIR")
        ports = {name: _port(environ, name, default) for name, default in (
            ("DROP_WEB_PORT", 8760), ("DROP_TAILNET_PORT", 8761), ("DROP_MCP_PORT", 8762))}
        names = list(ports)
        for i, first in enumerate(names):
            for second in names[i + 1:]:
                if ports[first] == ports[second]:
                    # One listener would fail to bind; worse, M could land on T's published port.
                    raise ValueError(f"{first} and {second} must be different ports")
        return cls(
            env=env,
            data_dir=Path(environ.get("DROP_DATA_DIR", "./data")),
            public_origin=environ.get("DROP_PUBLIC_ORIGIN", "http://localhost:8760"),
            access_team_domain=team_domain,
            access_aud=aud,
            owner_emails=owners,
            auth_mode=auth_mode,
            web_dist=Path(web_dist) if web_dist else None,
            tailnet_url=tailnet_url,
            client_dir=Path(client_dir) if client_dir else None,
            tailnet_users=tailnet_users,
            web_port=ports["DROP_WEB_PORT"],
            tailnet_port=ports["DROP_TAILNET_PORT"],
            mcp_port=ports["DROP_MCP_PORT"],
        )


def _port(environ: Mapping[str, str], name: str, default: int) -> int:
    """The port in variable `name`, or `default` when it is unset. Only ASCII digits are taken
    (no sign, space or underscore, which `int` would allow), and the error names the variable."""
    raw = environ.get(name)
    if raw is None:
        return default
    port = int(raw) if _PORT.fullmatch(raw) else 0
    if not 1 <= port <= 65535:
        raise ValueError(f"{name} must be a port number (1-65535)")
    return port


def _lower_set(comma_list: str) -> frozenset[str]:
    return frozenset(e.strip().lower() for e in comma_list.split(",") if e.strip())
