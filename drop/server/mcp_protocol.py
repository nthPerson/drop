"""The MCP dispatcher: one JSON-RPC message in, one reply out, for both protocol eras.

Why this is hand-rolled (spec §12's fallback), from the spike of 2026-12-15:

- Every stable `mcp` 2.x release (2.0.0 to 2.3.0, and the pre-releases from 2.0.0b2 on)
  requires `httpx2`, which this project never installs. `uv pip compile` of `mcp>=2` resolves
  `mcp==2.3.0` with `httpx2==2.18.1`. Only the pre-releases 2.0.0a1 to 2.0.0b1 resolve without
  it; they predate the 2026-07-28 revision's release, pin `mcp-types` pre-releases, and are
  betas, so they are not a base for a production server.
- `mcp` 1.x (`mcp<2` resolves 1.30.0) stops at `LATEST_PROTOCOL_VERSION = "2025-11-25"`: it has
  no 2026-07-28 (`server/discover`, per-request `_meta`, the `Mcp-Method` header).

So this module speaks the protocol itself and is checked against `mcp-types` (a test-only
dependency: the protocol's own pydantic models, which need only `pydantic`). We could switch to
the SDK once an `mcp` release serves both eras without `httpx2` and the tests in
`tests/test_mcp_protocol.py` pass against it.

The module is pure: no web framework, no database. `handle` takes the raw body, the request
headers (names in any case; each with its list of values) and the tools, and returns a `Reply`.
Every malformed request ends in a JSON-RPC error with the HTTP status of `HTTP_STATUS`; no
exception leaves `handle`. Error messages are fixed sentences: nothing the client sent is
echoed except a valid request id and, for an unsupported version, the version it asked for.

Eras: the `initialize` era (`LEGACY_VERSIONS`, or no `MCP-Protocol-Version` header) and the
`server/discover` era (`MODERN_VERSIONS`), chosen by the header alone.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from drop.common.version import VERSION

log = logging.getLogger(__name__)

LEGACY_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")  # initialize era
MODERN_VERSIONS = ("2026-07-28",)  # discover era
SUPPORTED_VERSIONS = LEGACY_VERSIONS + MODERN_VERSIONS
LATEST_LEGACY = "2025-11-25"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
HEADER_MISMATCH = -32020
UNSUPPORTED_PROTOCOL_VERSION = -32022

LEGACY = "legacy"
MODERN = "modern"

# The HTTP status of each JSON-RPC error, by era (contract C2).
HTTP_STATUS: dict[tuple[str, int], int] = {
    (LEGACY, PARSE_ERROR): 400,
    (LEGACY, INVALID_REQUEST): 400,
    (LEGACY, METHOD_NOT_FOUND): 200,
    (LEGACY, INVALID_PARAMS): 200,
    (LEGACY, INTERNAL_ERROR): 200,
    (LEGACY, UNSUPPORTED_PROTOCOL_VERSION): 400,
    (MODERN, PARSE_ERROR): 400,
    (MODERN, INVALID_REQUEST): 400,
    (MODERN, METHOD_NOT_FOUND): 404,
    (MODERN, INVALID_PARAMS): 400,
    (MODERN, INTERNAL_ERROR): 500,
    (MODERN, HEADER_MISMATCH): 400,
    (MODERN, UNSUPPORTED_PROTOCOL_VERSION): 400,
}

SERVER_INFO = {"name": "drop", "title": "Drop", "version": VERSION}
TTL_MS = 3_600_000
MAX_METHOD_CHARS = 128
MAX_ID_CHARS = 128
MAX_TOOL_NAME_CHARS = 64
MAX_REQUESTED_CHARS = 64
# How deep a message may nest: arrays and objects inside one another, the message itself level 1.
# The deepest legitimate request is shallow: a tools/call is message, params, arguments (3), with
# scalar arguments; its `_meta` and an initialize's client capabilities reach 5 to 7 levels. 32 is
# generous for those, and is checked before parsing, so the answer to a deeper body does not
# depend on the interpreter's recursion limit (3.12 raises RecursionError near 1,000 levels;
# newer interpreters parse 50,000 levels and would hand them on to tool code).
MAX_JSON_DEPTH = 32

_META_VERSION = "io.modelcontextprotocol/protocolVersion"
_META_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
_META_CLIENT = "io.modelcontextprotocol/clientInfo"
_META_SERVER = "io.modelcontextprotocol/serverInfo"

_MODERN_METHODS = frozenset({"server/discover", "tools/list", "tools/call"})
# One token of the depth scan: a JSON string (escapes skipped two characters at a time; an
# unterminated one runs to the end) or a bracket. Every alternative moves forward without
# backtracking, so `finditer` is one linear pass. It works on the raw bytes: no byte of a
# multi-byte UTF-8 character is a quote, a backslash or a bracket.
_DEPTH_TOKEN = re.compile(rb'"[^"\\]*(?:\\.[^"\\]*)*"?|[\[\]{}]', re.DOTALL)
_OPENERS = frozenset(b"[{")
_QUOTE = ord('"')
_ENCODED = re.compile(r"=\?base64\?(.*)\?=", re.DOTALL)
_INTERNAL_MESSAGE = "Something went wrong on the server."
_TOOL_INTERNAL = json.dumps({"error": {"code": "internal", "message": _INTERNAL_MESSAGE}})


@dataclass(frozen=True)
class Reply:
    """The HTTP status and the JSON body; a `None` body is 202 with no content."""

    status: int
    body: dict[str, Any] | None


class Tools(Protocol):
    """What the dispatcher serves. `call` returns a `CallToolResult` body without `resultType`."""

    instructions: str

    def list(self) -> list[dict[str, Any]]: ...

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


class _Refusal(Exception):
    def __init__(self, code: int, message: str, data: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def decode_mcp_name(value: str) -> str | None:
    """An `Mcp-Name` header value as text: `=?base64?<b64>?=` is decoded (strict base64, then
    UTF-8), anything else is taken as it is. `None` when an encoded value does not decode."""
    match = _ENCODED.fullmatch(value)
    if match is None:
        return value
    try:
        return base64.b64decode(match.group(1), validate=True).decode("utf-8")
    except (binascii.Error, ValueError):  # bad base64, or bytes that are not UTF-8
        return None


def handle(raw: bytes, headers: Mapping[str, list[str]], tools: Tools) -> Reply:
    """Answer one POSTed message (contract C2)."""
    era = LEGACY
    request_id: str | int | None = None
    try:
        lowered = _lower(headers)
        era, version = _choose_era(lowered)
        message = _parse(raw)
        request_id = _request_id(message)
        return _dispatch(era, version, message, request_id, lowered, tools)
    except _Refusal as refusal:
        return _error(era, request_id, refusal.code, refusal.message, refusal.data)
    except Exception as exc:  # noqa: BLE001 - a fault of ours: no detail to client or log
        log.error("mcp outcome=internal error=%s", type(exc).__name__)  # the type, never text
        return _error(era, request_id, INTERNAL_ERROR, _INTERNAL_MESSAGE)


def _lower(headers: Mapping[str, list[str]]) -> dict[str, list[str]]:
    """Header names lower-cased; values of names that differ only in case are joined."""
    out: dict[str, list[str]] = {}
    for name, values in headers.items():
        out.setdefault(name.lower(), []).extend([values] if isinstance(values, str) else values)
    return out


def _choose_era(headers: dict[str, list[str]]) -> tuple[str, str | None]:
    values = headers.get("mcp-protocol-version", [])
    if len(values) > 1:
        raise _Refusal(INVALID_REQUEST, "Send one MCP-Protocol-Version header.")
    if not values:
        return LEGACY, None
    value = values[0]
    if value in LEGACY_VERSIONS:
        return LEGACY, value
    if value in MODERN_VERSIONS:
        return MODERN, value
    requested = value[:MAX_REQUESTED_CHARS].encode("utf-8", "replace").decode("utf-8")
    raise _Refusal(
        UNSUPPORTED_PROTOCOL_VERSION,
        "This protocol version is not supported.",
        {"supported": list(SUPPORTED_VERSIONS), "requested": requested},
    )


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise _DuplicateKey
        out[key] = value
    return out


class _DuplicateKey(Exception):
    """A JSON object names a key twice: the request is refused, never read last-wins."""


def _refuse_constant(name: str) -> Any:
    raise ValueError(name)  # NaN, Infinity, -Infinity


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):  # 1e999 parses as infinity
        raise ValueError(text)
    return value


def _nests_too_deep(raw: bytes) -> bool:
    """True when arrays and objects outside strings nest deeper than `MAX_JSON_DEPTH`. One pass
    over the bytes, no recursion, stopping at the first bracket over the limit; brackets inside
    strings, escaped quotes included, do not count. Malformed input is left to the parser."""
    depth = 0
    for token in _DEPTH_TOKEN.finditer(raw):
        first = raw[token.start()]
        if first in _OPENERS:
            depth += 1
            if depth > MAX_JSON_DEPTH:
                return True
        elif first != _QUOTE:
            depth = max(depth - 1, 0)
    return False


def _parse(raw: bytes) -> Any:
    if not isinstance(raw, bytes | bytearray):
        raise _Refusal(PARSE_ERROR, "The body is not valid JSON.")
    if _nests_too_deep(bytes(raw)):
        raise _Refusal(PARSE_ERROR, "The body is not valid JSON.")
    try:
        return json.loads(
            bytes(raw).decode("utf-8"),
            object_pairs_hook=_unique_keys,
            parse_constant=_refuse_constant,
            parse_float=_finite_float,
        )
    except _DuplicateKey:
        raise _Refusal(INVALID_REQUEST, "A JSON object names a key twice.") from None
    except (ValueError, RecursionError):  # not UTF-8, not JSON, not finite; or too deep
        # for this interpreter, the second line behind _nests_too_deep
        raise _Refusal(PARSE_ERROR, "The body is not valid JSON.") from None


def _valid_id(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, str) and len(value) <= MAX_ID_CHARS:
        try:
            value.encode("utf-8")  # a lone surrogate could not be sent back
        except UnicodeEncodeError:
            return False
        return True
    return False


def _request_id(message: Any) -> str | int | None:
    """The message's id when it is one we can answer to, else `None`."""
    if isinstance(message, dict) and _valid_id(message.get("id")):
        return message["id"]
    return None


def _dispatch(
    era: str,
    version: str | None,
    message: Any,
    request_id: str | int | None,
    headers: dict[str, list[str]],
    tools: Tools,
) -> Reply:
    if not isinstance(message, dict):
        raise _Refusal(INVALID_REQUEST, "The body must be one JSON-RPC message, not a batch.")
    if message.get("jsonrpc") != "2.0":
        raise _Refusal(INVALID_REQUEST, 'The message needs "jsonrpc": "2.0".')
    if "result" in message or "error" in message:
        return _response_sent_to_us(era, message)
    method = message.get("method")
    if not isinstance(method, str) or len(method) > MAX_METHOD_CHARS:
        raise _Refusal(INVALID_REQUEST, "The message needs a method.")
    params = message.get("params", {})
    if not isinstance(params, dict):
        raise _Refusal(INVALID_REQUEST, "The params must be an object.")
    if "id" not in message:
        return Reply(202, None)  # a notification: nothing to answer, nothing to do
    if request_id is None:
        raise _Refusal(INVALID_REQUEST, "The id must be a string or an integer.")
    if era == LEGACY:
        result = _legacy(method, params, tools)
    else:
        result = _modern(method, params, version, headers, tools)
    return Reply(200, {"jsonrpc": "2.0", "id": request_id, "result": result})


def _response_sent_to_us(era: str, message: dict[str, Any]) -> Reply:
    if era == MODERN:  # the 2026-07-28 transport: the client MUST NOT send responses
        raise _Refusal(INVALID_REQUEST, "Responses are not accepted.")
    well_formed = (
        ("result" in message) != ("error" in message)
        and "method" not in message
        and "id" in message
        and (message["id"] is None or _valid_id(message["id"]))
    )
    if not well_formed:
        raise _Refusal(INVALID_REQUEST, "The message is not a valid JSON-RPC response.")
    return Reply(202, None)  # no request of ours is waiting for it


def _legacy(method: str, params: dict[str, Any], tools: Tools) -> dict[str, Any]:
    if method == "initialize":
        asked = params.get("protocolVersion")
        chosen = asked if isinstance(asked, str) and asked in LEGACY_VERSIONS else LATEST_LEGACY
        return {
            "protocolVersion": chosen,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": dict(SERVER_INFO),
            "instructions": tools.instructions,
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": tools.list()}
    if method == "tools/call":
        name, arguments = _call_params(params)
        return _call(name, arguments, tools)
    raise _Refusal(METHOD_NOT_FOUND, "Method not found.")


def _modern(
    method: str,
    params: dict[str, Any],
    version: str | None,
    headers: dict[str, list[str]],
    tools: Tools,
) -> dict[str, Any]:
    if headers.get("mcp-method") != [method]:
        raise _Refusal(HEADER_MISMATCH, "The Mcp-Method header must match the method.")
    if method not in _MODERN_METHODS:
        raise _Refusal(METHOD_NOT_FOUND, "Method not found.")
    meta = params.get("_meta")
    if not (
        isinstance(meta, dict)
        and isinstance(meta.get(_META_VERSION), str)
        and isinstance(meta.get(_META_CAPABILITIES), dict)
        and isinstance(meta.get(_META_CLIENT, {}), dict)
    ):
        raise _Refusal(
            INVALID_PARAMS, "The request's _meta needs a protocol version and client capabilities."
        )
    if meta[_META_VERSION] != version:
        raise _Refusal(HEADER_MISMATCH, "The _meta protocol version must match the header.")
    if method == "server/discover":
        result: dict[str, Any] = {
            "supportedVersions": list(SUPPORTED_VERSIONS),
            "capabilities": {"tools": {}},
            "instructions": tools.instructions,
            "ttlMs": TTL_MS,
            "cacheScope": "private",
        }
    elif method == "tools/list":
        result = {"tools": tools.list(), "ttlMs": TTL_MS, "cacheScope": "private"}
    else:
        name, arguments = _call_params(params)
        names = headers.get("mcp-name", [])
        if len(names) != 1 or decode_mcp_name(names[0]) != name:
            raise _Refusal(HEADER_MISMATCH, "The Mcp-Name header must match the tool name.")
        result = _call(name, arguments, tools)
    return {**result, "resultType": "complete", "_meta": {_META_SERVER: dict(SERVER_INFO)}}


def _call_params(params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    name = params.get("name")
    if not isinstance(name, str) or len(name) > MAX_TOOL_NAME_CHARS:
        raise _Refusal(INVALID_PARAMS, "The tool name must be a string.")
    arguments = params.get("arguments", {})
    if not isinstance(arguments, dict):
        raise _Refusal(INVALID_PARAMS, "The tool arguments must be an object.")
    return name, arguments


def _call(name: str, arguments: dict[str, Any], tools: Tools) -> dict[str, Any]:
    if name not in {tool.get("name") for tool in tools.list()}:
        raise _Refusal(INVALID_PARAMS, "There is no tool of that name.")
    try:
        return dict(tools.call(name, arguments))
    except Exception:  # noqa: BLE001 - a tool's fault is a tool error, without its detail
        log.error("mcp tool=%s outcome=internal", name)  # a registered name, never client text
        return {"content": [{"type": "text", "text": _TOOL_INTERNAL}], "isError": True}


def _error(
    era: str,
    request_id: str | int | None,
    code: int,
    message: str,
    data: dict[str, Any] | None = None,
) -> Reply:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return Reply(HTTP_STATUS[(era, code)], {"jsonrpc": "2.0", "id": request_id, "error": error})
