"""The MCP dispatcher (contract C2): both eras, framing refusals, and replies checked against
`mcp-types`, the protocol's own pydantic models."""

import json
import logging

import mcp_types._v2025_11_25 as v2025
import mcp_types._v2026_07_28 as v2026
import pytest
from mcp_types.jsonrpc import JSONRPCError

from drop.common.version import VERSION
from drop.server import mcp_protocol as p

MODERN = "2026-07-28"
META = {
    "io.modelcontextprotocol/protocolVersion": MODERN,
    "io.modelcontextprotocol/clientCapabilities": {},
}
ECHO = {
    "name": "echo",
    "title": "Echo",
    "description": "Repeat the arguments.",
    "inputSchema": {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "additionalProperties": False,
    },
    "annotations": {"readOnlyHint": True},
}


class Stub:
    """A `Tools` with one tool, `echo`, which returns its arguments as text."""

    instructions = "Stub instructions."

    def __init__(self, call_raises: Exception | None = None, list_raises: bool = False):
        self.call_raises = call_raises
        self.list_raises = list_raises
        self.calls: list[tuple[str, dict]] = []

    def list(self) -> list[dict]:
        if self.list_raises:
            raise RuntimeError("list broke")
        return [ECHO]

    def call(self, name: str, arguments: dict) -> dict:
        self.calls.append((name, arguments))
        if self.call_raises is not None:
            raise self.call_raises
        return {"content": [{"type": "text", "text": json.dumps(arguments)}], "isError": False}


def body(method: str, params: dict | None = None, id_: object = 1, **extra: object) -> bytes:
    msg: dict = {"jsonrpc": "2.0", "method": method, **extra}
    if id_ is not None:
        msg["id"] = id_
    if params is not None:
        msg["params"] = params
    return json.dumps(msg).encode()


def legacy(raw: bytes, version: str | None = None, tools: Stub | None = None) -> p.Reply:
    headers = {} if version is None else {"mcp-protocol-version": [version]}
    return p.handle(raw, headers, tools or Stub())


def modern_headers(method: str | None, name: str | None = None, version: str = MODERN) -> dict:
    headers = {"mcp-protocol-version": [version]}
    if method is not None:
        headers["mcp-method"] = [method]
    if name is not None:
        headers["mcp-name"] = [name]
    return headers


def modern(
    method: str,
    params: dict | None = None,
    *,
    header_method: str | None = "same",
    name: str | None = None,
    tools: Stub | None = None,
    id_: object = 1,
) -> p.Reply:
    params = {"_meta": META} if params is None else params
    hm = method if header_method == "same" else header_method
    return p.handle(body(method, params, id_), modern_headers(hm, name), tools or Stub())


def call_params(name: str = "echo", arguments: dict | None = None, meta: bool = True) -> dict:
    params: dict = {"name": name, "arguments": {"text": "hi"} if arguments is None else arguments}
    if meta:
        params["_meta"] = META
    return params


def assert_error(reply: p.Reply, status: int, code: int, id_: object = 1) -> dict:
    assert reply.status == status, reply
    assert reply.body is not None
    assert reply.body["error"]["code"] == code, reply.body
    assert reply.body["id"] == id_
    assert reply.body["jsonrpc"] == "2.0"
    assert "result" not in reply.body
    JSONRPCError.model_validate(reply.body)
    return reply.body


def result_of(reply: p.Reply) -> dict:
    assert reply.status == 200, reply
    assert reply.body is not None and "error" not in reply.body, reply.body
    assert reply.body["jsonrpc"] == "2.0" and reply.body["id"] == 1
    return reply.body["result"]


def test_versions_match_mcp_types():
    from mcp_types import jsonrpc
    from mcp_types import version as v
    from mcp_types.methods import CLIENT_REQUESTS

    # mcp-types 2.3.0 names them KNOWN_PROTOCOL_VERSIONS and LATEST_HANDSHAKE_VERSION.
    assert set(p.SUPPORTED_VERSIONS) == set(v.KNOWN_PROTOCOL_VERSIONS)
    assert p.LATEST_LEGACY == v.LATEST_HANDSHAKE_VERSION
    assert p.LEGACY_VERSIONS == v.HANDSHAKE_PROTOCOL_VERSIONS
    assert p.MODERN_VERSIONS == v.MODERN_PROTOCOL_VERSIONS
    assert p.SUPPORTED_VERSIONS == p.LEGACY_VERSIONS + p.MODERN_VERSIONS
    assert p.HEADER_MISMATCH == -32020 and p.UNSUPPORTED_PROTOCOL_VERSION == -32022
    for name in (
        "PARSE_ERROR",
        "INVALID_REQUEST",
        "METHOD_NOT_FOUND",
        "INVALID_PARAMS",
        "INTERNAL_ERROR",
        "HEADER_MISMATCH",
        "UNSUPPORTED_PROTOCOL_VERSION",
    ):
        assert getattr(p, name) == getattr(jsonrpc, name), name
    # Every method served is a method of its era, and ping is not a 2026-07-28 method.
    for version in p.LEGACY_VERSIONS:
        for method in ("initialize", "ping", "tools/list", "tools/call"):
            assert (method, version) in CLIENT_REQUESTS
    for method in ("server/discover", "tools/list", "tools/call"):
        assert (method, MODERN) in CLIENT_REQUESTS
    assert ("ping", MODERN) not in CLIENT_REQUESTS
    assert ("initialize", MODERN) not in CLIENT_REQUESTS
    assert JSONRPCError.model_fields["id"].is_required()
    JSONRPCError.model_validate({"jsonrpc": "2.0", "id": None, "error": {"code": 1, "message": "m"}})


def test_legacy_initialize_echoes_a_supported_version():
    for version in p.LEGACY_VERSIONS:
        result = result_of(legacy(body("initialize", {"protocolVersion": version})))
        assert result["protocolVersion"] == version
    for asked in ("2024-01-01", MODERN, None, 7, ["2025-06-18"], {"v": 1}):
        params = {} if asked is None else {"protocolVersion": asked}
        result = result_of(legacy(body("initialize", params)))
        assert result["protocolVersion"] == p.LATEST_LEGACY
    result = result_of(legacy(body("initialize")))  # params absent
    assert result == {
        "protocolVersion": p.LATEST_LEGACY,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": "drop", "title": "Drop", "version": VERSION},
        "instructions": "Stub instructions.",
    }


def test_legacy_methods():
    assert result_of(legacy(body("ping"), "2025-11-25")) == {}
    assert result_of(legacy(body("tools/list"), "2025-06-18")) == {"tools": [ECHO]}
    tools = Stub()
    result = result_of(legacy(body("tools/call", call_params(meta=False)), tools=tools))
    assert result == {"content": [{"type": "text", "text": '{"text": "hi"}'}], "isError": False}
    assert tools.calls == [("echo", {"text": "hi"})]
    # arguments absent: an empty object
    result_of(legacy(body("tools/call", {"name": "echo"}), tools=tools))
    assert tools.calls[-1] == ("echo", {})
    # a session id is ignored, and none is issued
    reply = p.handle(body("ping"), {"mcp-session-id": ["abc"]}, Stub())
    assert result_of(reply) == {}


def test_legacy_tools_call_bad_params_are_32602_with_200():
    bad = (
        None,
        {},
        {"name": 5},
        {"name": None},
        {"name": "x" * 65},
        {"name": "nope"},
        {"name": "echo", "arguments": []},
        {"name": "echo", "arguments": None},
        {"name": "echo", "arguments": "text"},
    )
    for params in bad:
        tools = Stub()
        assert_error(legacy(body("tools/call", params), tools=tools), 200, p.INVALID_PARAMS)
        assert tools.calls == []


def test_legacy_notification_is_202_without_body():
    assert legacy(body("notifications/initialized", id_=None)) == p.Reply(202, None)
    assert legacy(body("notifications/cancelled", {"requestId": 1}, id_=None)) == p.Reply(202, None)
    tools = Stub()  # a request method sent as a notification calls nothing
    assert legacy(body("tools/call", call_params(), id_=None), tools=tools) == p.Reply(202, None)
    assert tools.calls == []


def test_legacy_response_bodies_are_accepted():
    for msg in (
        {"jsonrpc": "2.0", "id": 1, "result": {}},
        {"jsonrpc": "2.0", "id": "a", "error": {"code": -1, "message": "no"}},
        {"jsonrpc": "2.0", "id": None, "error": {"code": -1, "message": "no"}},
    ):
        assert legacy(json.dumps(msg).encode()) == p.Reply(202, None)
    for msg in (
        {"jsonrpc": "2.0", "id": 1, "result": {}, "error": {"code": 1, "message": "m"}},
        {"jsonrpc": "2.0", "id": 1, "method": "ping", "result": {}},
        {"jsonrpc": "2.0", "result": {}},
        {"jsonrpc": "2.0", "id": True, "result": {}},
        {"jsonrpc": "1.0", "id": 1, "result": {}},
    ):
        reply = legacy(json.dumps(msg).encode())
        assert reply.status == 400 and reply.body["error"]["code"] == p.INVALID_REQUEST


def test_legacy_unknown_method_is_32601_with_200():
    for method in ("server/discover", "resources/list", "nope", ""):
        assert_error(legacy(body(method, {}), "2025-11-25"), 200, p.METHOD_NOT_FOUND)


def test_modern_discover():
    meta = {**META, "io.modelcontextprotocol/clientInfo": {"name": "c", "version": "1"}}
    for params in ({"_meta": META}, {"_meta": meta}):
        result = result_of(modern("server/discover", params))
        assert result == {
            "supportedVersions": list(p.SUPPORTED_VERSIONS),
            "capabilities": {"tools": {}},
            "instructions": "Stub instructions.",
            "ttlMs": 3600000,
            "cacheScope": "private",
            "resultType": "complete",
            "_meta": {
                "io.modelcontextprotocol/serverInfo": {
                    "name": "drop",
                    "title": "Drop",
                    "version": VERSION,
                }
            },
        }
        assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["version"] == VERSION


def test_modern_tools():
    result = result_of(modern("tools/list"))
    assert result["tools"] == [ECHO]
    assert (result["ttlMs"], result["cacheScope"], result["resultType"]) == (
        3600000,
        "private",
        "complete",
    )
    tools = Stub()
    result = result_of(modern("tools/call", call_params(), name="echo", tools=tools))
    assert result["content"] == [{"type": "text", "text": '{"text": "hi"}'}]
    assert result["isError"] is False and result["resultType"] == "complete"
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["version"] == VERSION
    assert tools.calls == [("echo", {"text": "hi"})]


def test_modern_missing_meta_is_32602():
    no_caps = {"io.modelcontextprotocol/protocolVersion": MODERN}
    no_version = {"io.modelcontextprotocol/clientCapabilities": {}}
    for params in (
        {},
        {"_meta": None},
        {"_meta": []},
        {"_meta": no_caps},
        {"_meta": no_version},
        {"_meta": {**META, "io.modelcontextprotocol/clientCapabilities": []}},
        {"_meta": {**META, "io.modelcontextprotocol/protocolVersion": 20260728}},
        {"_meta": {**META, "io.modelcontextprotocol/clientInfo": "me"}},
    ):
        assert_error(modern("server/discover", params), 400, p.INVALID_PARAMS)
    # params absent altogether
    reply = p.handle(body("tools/list"), modern_headers("tools/list"), Stub())
    assert_error(reply, 400, p.INVALID_PARAMS)
    tools = Stub()
    reply = modern("tools/call", call_params(meta=False), name="echo", tools=tools)
    assert_error(reply, 400, p.INVALID_PARAMS)
    assert tools.calls == []


def test_modern_tools_call_bad_params_are_32602_with_400():
    for params, name in (
        ({"_meta": META}, "echo"),
        ({"_meta": META, "name": 5}, "5"),
        (call_params(name="x" * 65), "x" * 65),
        (call_params(name="nope"), "nope"),
        ({"_meta": META, "name": "echo", "arguments": [1]}, "echo"),
    ):
        tools = Stub()
        assert_error(modern("tools/call", params, name=name, tools=tools), 400, p.INVALID_PARAMS)
        assert tools.calls == []


def test_modern_header_mismatches_are_32020():
    other = {**META, "io.modelcontextprotocol/protocolVersion": "2025-11-25"}
    tools = Stub()
    for reply in (
        modern("tools/list", {"_meta": other}),
        modern("tools/list", header_method=None),
        modern("tools/list", header_method="tools/List"),
        modern("tools/call", call_params(), header_method="tools/list", name="echo", tools=tools),
        modern("tools/call", call_params(), tools=tools),  # Mcp-Name missing
        modern("tools/call", call_params(), name="other", tools=tools),
        modern("tools/call", call_params(), name="=?base64?%%%?=", tools=tools),
        modern("tools/call", call_params(), name="=?base64?ZWNobw?=", tools=tools),  # no padding
        modern("tools/call", call_params(), name="=?base64?/w==?=", tools=tools),  # not UTF-8
        modern("tools/call", call_params(), name="=?BASE64?ZWNobw==?=", tools=tools),
    ):
        assert_error(reply, 400, p.HEADER_MISMATCH)
    assert tools.calls == []
    # two values of a header are a mismatch
    headers = modern_headers("tools/list")
    headers["mcp-method"] = ["tools/list", "tools/list"]
    assert_error(p.handle(body("tools/list", {"_meta": META}), headers, Stub()), 400, -32020)
    headers = modern_headers("tools/call", "echo")
    headers["mcp-name"] = ["echo", "echo"]
    reply = p.handle(body("tools/call", call_params()), headers, tools)
    assert_error(reply, 400, p.HEADER_MISMATCH)
    assert tools.calls == []
    # the encoded name passes
    result_of(modern("tools/call", call_params(), name="=?base64?ZWNobw==?=", tools=tools))
    assert tools.calls == [("echo", {"text": "hi"})]


def test_header_names_ignore_case():
    headers = {
        "MCP-Protocol-Version": [MODERN],
        "Mcp-Method": ["tools/call"],
        "MCP-NAME": ["echo"],
    }
    tools = Stub()
    result_of(p.handle(body("tools/call", call_params()), headers, tools))
    assert tools.calls == [("echo", {"text": "hi"})]
    # the same header under two spellings is two values
    headers = {"MCP-Protocol-Version": ["2025-11-25"], "mcp-protocol-version": ["2025-11-25"]}
    assert_error(p.handle(body("ping"), headers, Stub()), 400, p.INVALID_REQUEST, None)


def test_decode_mcp_name():
    assert p.decode_mcp_name("echo") == "echo"
    assert p.decode_mcp_name("=?base64?ZWNobw==?=") == "echo"
    assert p.decode_mcp_name("=?base64?w6l0w6k=?=") == "été"
    assert p.decode_mcp_name("=?base64??=") == ""
    for bad in ("=?base64?%%%?=", "=?base64?ZWNobw?=", "=?base64?/w==?=", "=?base64?ZW Nobw==?="):
        assert p.decode_mcp_name(bad) is None, bad


def test_modern_ping_and_unknown_method_are_404():
    for method in ("ping", "initialize", "logging/setLevel", "resources/list", "nope"):
        assert_error(modern(method), 404, p.METHOD_NOT_FOUND)


def test_modern_notification_is_202():
    reply = p.handle(
        body("notifications/cancelled", {"requestId": 1}, id_=None),
        modern_headers("notifications/cancelled"),
        Stub(),
    )
    assert reply == p.Reply(202, None)


def test_modern_response_body_is_refused():
    raw = b'{"jsonrpc":"2.0","id":1,"result":{}}'
    assert_error(p.handle(raw, modern_headers(None), Stub()), 400, p.INVALID_REQUEST)


def test_unsupported_version_is_32022_with_data():
    for value, requested in (("2099-01-01", "2099-01-01"), ("x" * 200, "x" * 64), ("", "")):
        reply = p.handle(body("ping"), {"mcp-protocol-version": [value]}, Stub())
        err = assert_error(reply, 400, p.UNSUPPORTED_PROTOCOL_VERSION, None)
        assert err["error"]["data"] == {
            "supported": list(p.SUPPORTED_VERSIONS),
            "requested": requested,
        }
        v2026.UnsupportedProtocolVersionError.model_validate(err)


@pytest.mark.parametrize("version", [None, "2025-11-25", MODERN])
def test_framing_refusals(version):
    headers = {} if version is None else modern_headers("ping", version=version)
    ok = {"jsonrpc": "2.0", "id": 1, "method": "ping"}

    def send(raw: bytes) -> p.Reply:
        return p.handle(raw, headers, Stub())

    for raw in (
        b"{",
        b"",
        b"\xff\xfe{}",  # not UTF-8
        b"\xef\xbb\xbf" + json.dumps(ok).encode(),  # a byte-order mark
        b'{"jsonrpc":"2.0","id":1,"method":"ping","x":NaN}',
        b'{"jsonrpc":"2.0","id":1,"method":"ping","x":Infinity}',
        b'{"jsonrpc":"2.0","id":1,"method":"ping","x":-Infinity}',
        b'{"jsonrpc":"2.0","id":1,"method":"ping","x":1e999}',
        b'{"jsonrpc":"2.0","id":1,"method":"ping","x":' + b"9" * 5000 + b"}",
        b"[" * 100_000,
        b'{"a":' * 100_000,
    ):
        assert_error(send(raw), 400, p.PARSE_ERROR, None)

    refused: list[tuple[bytes, object]] = [
        (json.dumps([ok]).encode(), None),  # a batch
        (b"[]", None),
        (b"1", None),
        (b'"ping"', None),
        (b"null", None),
        (b'{"jsonrpc":"2.0","id":1,"id":2,"method":"ping"}', None),  # duplicate key
        (b'{"jsonrpc":"2.0","id":1,"method":"ping","method":"ping"}', None),
        (json.dumps({**ok, "id": True}).encode(), None),
        (json.dumps({**ok, "id": None}).encode(), None),
        (json.dumps({**ok, "id": 1.5}).encode(), None),
        (json.dumps({**ok, "id": [1]}).encode(), None),
        (json.dumps({**ok, "id": "x" * 129}).encode(), None),
        (json.dumps({**ok, "id": "\ud800"}).encode(), None),  # a lone surrogate
        (json.dumps({**ok, "method": "m" * 129}).encode(), 1),
        (json.dumps({**ok, "method": 5}).encode(), 1),
        (json.dumps({"jsonrpc": "2.0", "id": 1}).encode(), 1),
        (json.dumps({**ok, "params": []}).encode(), 1),
        (json.dumps({**ok, "params": None}).encode(), 1),
        (json.dumps({**ok, "params": "x"}).encode(), 1),
        (json.dumps({**ok, "jsonrpc": "1.0"}).encode(), 1),
        (json.dumps({"id": 1, "method": "ping"}).encode(), 1),
    ]
    for raw, id_ in refused:
        assert_error(send(raw), 400, p.INVALID_REQUEST, id_)
    # a nested duplicate key is refused too
    nested = b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"a":1,"a":2}}'
    assert_error(send(nested), 400, p.INVALID_REQUEST, None)
    # two MCP-Protocol-Version headers
    two = {"mcp-protocol-version": ["2025-11-25", MODERN]}
    assert_error(p.handle(json.dumps(ok).encode(), two, Stub()), 400, p.INVALID_REQUEST, None)


def _ping_with(value: bytes) -> bytes:
    """A valid ping whose params hold `value` under "x": the message is depth 1, params 2."""
    return b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"x":' + value + b"}}"


def _depth(raw: bytes) -> int:
    """How deep the parsed value nests (the test's own measure, on a body without strings that
    hold brackets)."""
    def depth(v) -> int:
        if isinstance(v, dict):
            return 1 + max(map(depth, v.values()), default=0)
        if isinstance(v, list):
            return 1 + max(map(depth, v), default=0)
        return 0
    return depth(json.loads(raw))


@pytest.mark.parametrize("version", [None, "2025-11-25", MODERN])
def test_nesting_deeper_than_the_limit_is_a_parse_error(version):
    # One level over the limit, which every interpreter parses happily: refused by the check,
    # not by the interpreter's recursion limit.
    headers = {} if version is None else modern_headers("ping", version=version)
    meta = {} if version != MODERN else {"_meta": META}

    def send(raw: bytes) -> p.Reply:
        return p.handle(raw, headers, Stub())

    def ok(value: bytes) -> bytes:  # a valid ping, of this era, holding `value` under "x"
        params = json.dumps(meta)[1:-1].encode()
        return (b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{' + params
                + (b"," if params else b"") + b'"x":' + value + b"}}")

    limit = p.MAX_JSON_DEPTH
    assert limit == 32
    inner = limit - 2  # the message and its params are two levels already
    shapes = {
        "arrays": lambda n: b"[" * n + b"]" * n,
        "objects": lambda n: b'{"a":' * n + b"1" + b"}" * n if n else b"1",
        "mixed": lambda n: b"".join(b'{"a":' if i % 2 else b"[" for i in range(n)) + b"1"
        + b"".join(b"}" if i % 2 else b"]" for i in reversed(range(n))),  # one level each
    }
    for name, shape in shapes.items():
        at_limit, over = ok(shape(inner)), ok(shape(inner + 1))
        assert _depth(at_limit) == limit and _depth(over) == limit + 1, name
        json.loads(over)  # the interpreter itself takes it
        reply = send(at_limit)
        if version == MODERN:  # ping is not a 2026-07-28 method; it got past the parser
            assert_error(reply, 404, p.METHOD_NOT_FOUND)
        else:
            assert (reply.status, reply.body["result"]) == (200, {}), (name, reply)
        assert_error(send(over), 400, p.PARSE_ERROR, None)
    # A bare value nested one level over the limit, of each kind.
    for raw in (b"[" * (limit + 1) + b"]" * (limit + 1),
                b'{"a":' * (limit + 1) + b"1" + b"}" * (limit + 1)):
        assert_error(send(raw), 400, p.PARSE_ERROR, None)
    # The interpreter-sized cases still answer the same.
    for raw in (b"[" * 50_000, b'{"a":' * 50_000,
                _ping_with(b"[" * 50_000 + b"]" * 50_000)):
        assert_error(send(raw), 400, p.PARSE_ERROR, None)


def test_brackets_inside_strings_do_not_count():
    deep = b"[" * 100 + b"{" * 100
    for value in (
        b'"' + deep + b'"',  # brackets inside a string
        b'"\\\\\\"' + deep + b'"',  # an escaped backslash, then an escaped quote: still inside
        b'["\\\\", "' + deep + b'"]',  # a string ending in an escaped backslash
        b'"' + b"\\u005b" * 50 + b'"',  # escaped brackets
        '"é€\U0001f600 \\"[[[["'.encode(),  # multi-byte UTF-8 around it
    ):
        reply = legacy(_ping_with(value))
        assert (reply.status, reply.body["result"]) == (200, {}), (value[:40], reply)
    # A body that is one string full of brackets is not refused for its depth: it is valid JSON,
    # refused for not being an object.
    assert_error(legacy(b'"' + b"[" * 1000 + b'"'), 400, p.INVALID_REQUEST, None)
    # An unterminated string full of brackets is not valid JSON at all.
    assert_error(legacy(b'"' + b"[" * 1000), 400, p.PARSE_ERROR, None)
    # A quote that closes a string, then real nesting over the limit, is refused.
    over = p.MAX_JSON_DEPTH - 1
    assert_error(legacy(_ping_with(b'["\\\\",' + b"[" * over + b"]" * over + b"]")),
                 400, p.PARSE_ERROR, None)


def test_the_limit_admits_the_deepest_legitimate_request():
    # The deepest shapes a client sends: a tools/call with _meta and its arguments (C4's
    # arguments are scalars), and initialize with nested client capabilities.
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "echo", "arguments": {"text": "x"},
                       "_meta": {**META, "io.modelcontextprotocol/clientCapabilities": {
                           "experimental": {"a": {"b": {"c": {"d": {}}}}}}}}}
    reply = modern("tools/call", call["params"], name="echo")
    assert reply.status == 200, reply
    init = {"protocolVersion": "2025-11-25", "clientInfo": {"name": "c", "version": "1"},
            "capabilities": {"sampling": {"tools": {}}, "elicitation": {"form": {}, "url": {}},
                             "experimental": {"a": {"b": {"c": {"d": {"e": [[{}]]}}}}}}}
    assert legacy(body("initialize", init)).status == 200


def test_ids_are_echoed():
    for id_ in (0, -5, 2**70, "", "abc", "x" * 128):
        reply = legacy(body("ping", id_=id_))
        assert reply.status == 200 and reply.body["id"] == id_


def _trigger(era: str, code: int) -> p.Reply:
    """A request that `handle` answers with `code` in `era`."""
    if code == p.PARSE_ERROR:
        raw, method, params = b"{", "ping", None
    elif code == p.INVALID_REQUEST:
        raw, method, params = b"[]", "ping", None
    elif code == p.METHOD_NOT_FOUND:
        method, params = "nope", {"_meta": META}
        raw = body(method, params)
    elif code == p.INVALID_PARAMS:
        method, params = "tools/call", {"_meta": META, "name": "nope"}
        raw = body(method, params)
    elif code == p.INTERNAL_ERROR:
        method = "tools/list"
        raw = body(method, {"_meta": META})
        headers = modern_headers(method) if era == "modern" else {}
        return p.handle(raw, headers, Stub(list_raises=True))
    elif code == p.HEADER_MISMATCH:
        method = "tools/list"
        raw = body(method, {"_meta": META})
        return p.handle(raw, modern_headers("tools/call"), Stub())
    elif code == p.UNSUPPORTED_PROTOCOL_VERSION:
        return p.handle(body("ping"), {"mcp-protocol-version": ["2099-01-01"]}, Stub())
    else:
        raise AssertionError(code)
    headers = modern_headers(method, "nope") if era == "modern" else {}
    return p.handle(raw, headers, Stub())


def test_status_table_is_applied():
    assert p.HTTP_STATUS == {
        ("legacy", -32700): 400,
        ("legacy", -32600): 400,
        ("legacy", -32601): 200,
        ("legacy", -32602): 200,
        ("legacy", -32603): 200,
        ("legacy", -32022): 400,
        ("modern", -32700): 400,
        ("modern", -32600): 400,
        ("modern", -32601): 404,
        ("modern", -32602): 400,
        ("modern", -32603): 500,
        ("modern", -32020): 400,
        ("modern", -32022): 400,
    }
    for (era, code), status in p.HTTP_STATUS.items():
        reply = _trigger(era, code)
        assert reply.status == status, (era, code)
        assert reply.body["error"]["code"] == code, (era, code)
        JSONRPCError.model_validate(reply.body)


def test_tool_exception_becomes_internal_tool_error(caplog):
    caplog.set_level(logging.DEBUG, logger="drop")
    tools = Stub(call_raises=RuntimeError("secret text"))
    replies = [
        legacy(body("tools/call", call_params(meta=False)), tools=tools),
        modern("tools/call", call_params(), name="echo", tools=tools),
    ]
    for reply in replies:
        result = result_of(reply)
        assert result["isError"] is True
        [content] = result["content"]
        assert content["type"] == "text"
        assert json.loads(content["text"])["error"]["code"] == "internal"
        assert "secret text" not in json.dumps(reply.body)
    assert "secret text" not in caplog.text
    assert "Traceback" not in caplog.text
    lines = [r.getMessage() for r in caplog.records]
    assert lines == ["mcp tool=echo outcome=internal"] * 2
    v2025.CallToolResult.model_validate(result_of(replies[0]))
    v2026.CallToolResult.model_validate(result_of(replies[1]))


def test_dispatcher_failure_is_32603_without_detail(caplog):
    caplog.set_level(logging.DEBUG, logger="drop")
    for era in ("legacy", "modern"):
        reply = _trigger(era, p.INTERNAL_ERROR)
        assert "list broke" not in json.dumps(reply.body)
    assert "list broke" not in caplog.text and "Traceback" not in caplog.text
    lines = [r.getMessage() for r in caplog.records]
    assert lines == ["mcp outcome=internal error=RuntimeError"] * 2


def test_responses_validate_against_mcp_types():
    # legacy successes
    for version in p.LEGACY_VERSIONS:
        result = result_of(legacy(body("initialize", {"protocolVersion": version})))
        v2025.InitializeResult.model_validate(result)
        v2025.Implementation.model_validate(result["serverInfo"])
    v2025.EmptyResult.model_validate(result_of(legacy(body("ping"))))
    listed = result_of(legacy(body("tools/list")))
    v2025.ListToolsResult.model_validate(listed)
    for tool in listed["tools"]:
        v2025.Tool.model_validate(tool)
    called = result_of(legacy(body("tools/call", call_params(meta=False))))
    v2025.CallToolResult.model_validate(called)
    # modern successes
    discovered = result_of(modern("server/discover"))
    v2026.DiscoverResult.model_validate(discovered)
    server_info = discovered["_meta"]["io.modelcontextprotocol/serverInfo"]
    v2026.Implementation.model_validate(server_info)
    listed = result_of(modern("tools/list"))
    v2026.ListToolsResult.model_validate(listed)
    for tool in listed["tools"]:
        v2026.Tool.model_validate(tool)
    called = result_of(modern("tools/call", call_params(), name="echo"))
    v2026.CallToolResult.model_validate(called)
    for result in (discovered, listed, called):
        v2026.Result.model_validate(result)
        assert result["resultType"] == "complete"
    # errors, by their own models where the 2026-07-28 schema has one
    mismatch = modern("tools/list", header_method="tools/call").body
    v2026.HeaderMismatchError.model_validate(mismatch)
    v2026.JSONRPCErrorResponse.model_validate(mismatch)
    for (era, code) in p.HTTP_STATUS:
        reply = _trigger(era, code)
        JSONRPCError.model_validate(reply.body)
        model = v2026.JSONRPCErrorResponse if era == "modern" else v2025.JSONRPCErrorResponse
        model.model_validate(reply.body)
