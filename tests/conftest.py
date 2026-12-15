import base64
import io
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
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
def tailnet_app(tailnet_settings, app, conn):
    """Listener T over `app`'s broker and blob store, so W and T see one database (migrated:
    `conn` creates the schema, as `main` does before either listener starts)."""
    from drop.server.app_tailnet import build_tailnet_app

    return build_tailnet_app(tailnet_settings, broker=app.state.broker, blobs=app.state.blobs,
                             presence=app.state.presence)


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
def other_machine(conn):
    from drop.common.timeutil import now_utc
    from drop.server import enrollment

    code = enrollment.mint_code(conn, now_utc()).code
    return enrollment.redeem_code(conn, code, "thinkpad", "linux", now_utc())


@pytest.fixture
def mclient(tailnet_app, machine):
    """A tailnet client holding `machine`'s token, as the CLI sends it."""
    with TestClient(tailnet_app, base_url="http://127.0.0.1:8761",
                    headers={"Authorization": f"Bearer {machine.token}",
                             "Drop-Client-Version": "0.2.0"}) as c:
        yield c


MCP_MODERN = "2026-07-28"
MCP_LEGACY = "2025-11-25"


class McpSession:
    """A Claude-like client of listener M over `client` (which carries the connector token).
    Each request gets its own id; the modern era fills `_meta`, `Mcp-Method`, `Mcp-Name` and the
    version header, the legacy era sends `MCP-Protocol-Version: 2025-11-25` and no `_meta`."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self._next_id = 0

    def request(self, method: str, params: dict | None = None, *, era: str = "modern",
                headers: dict | None = None) -> httpx.Response:
        params = dict(params or {})
        sent = {}
        if era == "modern":
            params.setdefault("_meta", {
                "io.modelcontextprotocol/protocolVersion": MCP_MODERN,
                "io.modelcontextprotocol/clientCapabilities": {},
                "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
            })
            sent = {"MCP-Protocol-Version": MCP_MODERN, "Mcp-Method": method}
            if method == "tools/call":
                name = params.get("name", "")
                sent["Mcp-Name"] = name if name.isascii() and name.isprintable() else (
                    "=?base64?" + base64.b64encode(name.encode()).decode() + "?=")
        else:
            assert era == "legacy", era
            sent = {"MCP-Protocol-Version": MCP_LEGACY}
        self._next_id += 1
        message = {"jsonrpc": "2.0", "id": self._next_id, "method": method}
        if params:
            message["params"] = params
        return self.client.post("/mcp", json=message, headers={**sent, **(headers or {})})

    def result(self, method: str, params: dict | None = None, *, era: str = "modern") -> dict:
        r = self.request(method, params, era=era)
        assert r.status_code == 200, r.text
        body = r.json()
        assert "error" not in body, body
        return body["result"]

    def call_list(self) -> list[dict]:
        return self.result("tools/list")["tools"]

    def tool(self, name: str, **arguments) -> dict:
        return self.result("tools/call", {"name": name, "arguments": arguments})

    def tool_text(self, name: str, **arguments) -> str:
        return self.tool(name, **arguments)["content"][0]["text"]

    def tool_meta(self, name: str, **arguments) -> dict:
        result = self.tool(name, **arguments)
        assert result["isError"] is False, result
        return json.loads(result["content"][0]["text"].split("\n\n", 1)[0])

    def tool_error(self, name: str, **arguments) -> dict:
        result = self.tool(name, **arguments)
        assert result["isError"] is True, result
        return json.loads(result["content"][0]["text"])["error"]


@pytest.fixture
def connector(conn):
    """The `Minted` of a fresh connector token (its row created)."""
    from drop.common.timeutil import now_utc
    from drop.server import connector as connector_module
    from drop.server.events import EventLog

    return connector_module.mint(conn, EventLog(conn), now_utc())


@pytest.fixture
def mcp_app(settings, app, conn):
    """Listener M over `app`'s broker, blob store and presence, as `tailnet_app` is (the database
    migrated by `conn`)."""
    from drop.server.app_mcp import build_mcp_app

    return build_mcp_app(settings, broker=app.state.broker, blobs=app.state.blobs,
                         presence=app.state.presence)


@pytest.fixture
def mcp_client(mcp_app, connector):
    """A client of listener M holding the connector's token."""
    with TestClient(mcp_app, base_url="http://127.0.0.1:8762",
                    headers={"Authorization": f"Bearer {connector.token}"}) as c:
        yield c


@pytest.fixture
def mcp_anon(mcp_app):
    """A client of listener M without a token."""
    with TestClient(mcp_app, base_url="http://127.0.0.1:8762") as c:
        yield c


@pytest.fixture
def mcp(mcp_client):
    return McpSession(mcp_client)


@dataclass
class CliRun:
    code: int
    out: dict | str  # parsed JSON when `--json` was among the arguments
    err: str


@pytest.fixture
def make_cli(tailnet_app):
    """`make_cli(cfg_dir)` is a function that runs `drop` against listener T in-process, with its
    configuration and token (in a file) under `cfg_dir`."""
    from drop.cli.main import main

    opened: list[TestClient] = []

    def make(cfg_dir: Path) -> Callable[..., CliRun]:
        http = TestClient(tailnet_app, base_url="http://127.0.0.1:8761")
        opened.append(http)

        def run(*argv: str, stdin: str | None = None) -> CliRun:
            out, err = io.StringIO(), io.StringIO()
            code = main(list(argv), http=http,
                        environ={"DROP_CONFIG_DIR": str(cfg_dir), "DROP_TOKEN_STORE": "file"},
                        stdin=io.StringIO(stdin or ""), stdout=out, stderr=err)
            text = out.getvalue()
            return CliRun(code, json.loads(text) if "--json" in argv else text, err.getvalue())

        return run

    yield make
    for http in opened:
        http.close()


@pytest.fixture
def cli(make_cli, tmp_path):
    return make_cli(tmp_path / "cfg")


@pytest.fixture
def enrolled_cli(cli, conn, mclient, tmp_path):
    """`cli` enrolled as `lark-dev`. That is `machine`'s name, so the enrolment gives `machine` a
    new token; `mclient` is switched to it, so the two act as the one machine they are."""
    from drop.common.timeutil import now_utc
    from drop.server import enrollment

    code = enrollment.mint_code(conn, now_utc()).code
    r = cli("enroll", code, "--server", "http://127.0.0.1:8761", "--name", "lark-dev", "--replace",
            "--json")
    assert r.code == 0, r
    token = (tmp_path / "cfg" / "token").read_text(encoding="utf-8").splitlines()[0]
    mclient.headers["Authorization"] = f"Bearer {token}"
    return cli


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
