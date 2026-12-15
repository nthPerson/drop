"""The connector's three write tools (C4): `drop_post`, `drop_deliver` and `drop_pin`. They are
the only ways Claude changes the owner's feed or puts a file on one of the owner's machines.

Every argument is checked by the `Param` table, then by the functions the routes use
(`items.create_item` and `set_pinned`, `deliveries.create_delivery_once`), so a text, a title
or a destination is held to the same rules as one from the web app. Each write runs
`connector.check_live_tx` first inside its own transaction (the `guard`), so a token replaced or
turned off while a call was in flight changes nothing.

- `drop_post` posts a text or link; with `to`, the machine gets only a notice (nothing on disk).
- `drop_deliver` has no destination parameter: it delivers to the machine's inbox, as
  `{"mode": "folder", "root": "inbox", "sub": ""}` with `requested_via="connector"`. The server
  (`deliveries.validate_tx`, `inbox_only`) and the agent (`drop.agent.deliver`) enforce that.
  Before it queues anything it checks the connector rules (`precheck`), so Claude learns at once
  that an item will be refused; the agent stays the enforcement.
- `drop_pin` pins anything, and unpins only what the connector pinned itself.

The connector never sends a notice for an item already in the feed, and cannot delete. Nothing
here logs: the registry's one line per call carries the tool's name, the outcome and the time.
"""

import sqlite3
from collections.abc import Callable
from typing import Any

from drop.common import connector_rules
from drop.common.destinations import MACHINE_NAME, is_queued
from drop.common.paths import MAX_MANIFEST_ENTRIES
from drop.common.safewrite import HEAD_BYTES
from drop.server import connector, deliveries, device_names, devices, items
from drop.server.access import Identity
from drop.server.mcp_tools import (
    ID_PATTERN,
    POST_MAX_CHARS,
    Param,
    Tool,
    ToolContext,
    ToolError,
    ToolResult,
    web_url,
)

INBOX = "inbox"
_FILE_KINDS = frozenset({"file", "files", "dir"})
_OWNER_CAN = " Claude cannot deliver this item; the owner can send it from the Drop app."


def _guard(ctx: ToolContext) -> Callable[[sqlite3.Connection], None]:
    """The live-token check each write runs first inside its own transaction."""
    return lambda conn: connector.check_live_tx(conn, ctx.connector_id, ctx.token_hash)


def _name(name: Any) -> str | None:
    """A machine's name if it still has a machine name's form, else None."""
    return name if isinstance(name, str) and MACHINE_NAME.fullmatch(name) else None


def _machine_id(ctx: ToolContext, name: str) -> str:
    """The live machine `name` names (its name or an alias, ignoring ASCII case);
    `unknown_machine` with the names of the owner's machines otherwise."""
    found = device_names.live_machine(ctx.conn, name)
    if found is not None:
        return found
    rows = ctx.conn.execute(
        "SELECT name FROM devices WHERE kind = 'machine' AND revoked_at IS NULL ORDER BY name"
    )
    machines = [n for (n,) in rows if _name(n) is not None]
    raise ToolError("unknown_machine",
                    "No machine has that name or alias; machines lists the owner's machines.",
                    machines=machines)


# --- drop_post ----------------------------------------------------------------------------------


def _post(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    payload: dict[str, Any] = {"kind": "text", "text": args["text"]}
    if "title" in args:
        payload["title"] = args["title"]
    if "to" in args:  # a notice only: the connector never sends a file to a disk this way
        payload["deliver"] = {"to": _machine_id(ctx, args["to"]), "mode": "notify"}
    identity = Identity(email="", device_id=ctx.connector_id, token_hash=ctx.token_hash)
    item = items.create_item(ctx.conn, ctx.events, ctx.blobs, ctx.settings, identity, payload,
                             origin="connector", guard=_guard(ctx))
    notified = None
    if "to" in args and item["deliveries"]:
        notified = _name(item["deliveries"][0]["target"]["name"])
    return ToolResult({"id": item["id"], "kind": item["kind"], "created_at": item["created_at"],
                       "web_url": web_url(ctx.settings, item["id"]), "notified": notified})


POST = Tool(
    name="drop_post",
    title="Post to the Drop feed",
    description=(
        "Post text or a link to the owner's feed. With to, that machine is also notified; nothing"
        " is written to its disk. Use only when the owner asked for it."
    ),
    params=(
        Param("text", "str", required=True, min=1, max=POST_MAX_CHARS, free_text=True,
              description=f"The text or link to post, 1 to {POST_MAX_CHARS} characters."),
        Param("title", "str", max=items.MAX_TITLE_CHARS, free_text=True,
              description=f"A title, at most {items.MAX_TITLE_CHARS} characters, without"
                          " slashes."),
        Param("to", "str", min=1, max=devices.MAX_NAME,
              description="A machine's name or alias (case is ignored): it is notified of the"
                          " post."),
    ),
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False,
                 "openWorldHint": False},
    run=_post,
)


# --- drop_deliver -------------------------------------------------------------------------------


def _heads_refused(ctx: ToolContext, files: list[dict[str, Any]]) -> set[int]:
    """The indexes of the files whose first `HEAD_BYTES` bytes make them an executable. At most
    `MAX_MANIFEST_ENTRIES` blobs are opened, each once; a missing one is the agent's to fail."""
    refused: set[int] = set()
    seen: dict[str, bool] = {}
    for e in files[:MAX_MANIFEST_ENTRIES]:
        sha256 = e["sha256"]
        if sha256 not in seen:
            try:
                with ctx.blobs.open(sha256) as f:
                    seen[sha256] = connector_rules.head_refused(f.read(HEAD_BYTES))
            except OSError:
                seen[sha256] = False
        if seen[sha256]:
            refused.add(e["idx"])
    return refused


def precheck(ctx: ToolContext, item: dict[str, Any]) -> ToolError | None:
    """The connector rules (`connector_rules`) over the item, before anything is queued: the
    refusal Claude would otherwise learn of only when the machine refuses it. `refusal` over
    every entry's path, folders included, as the agent sees them; then the first bytes of each
    file. Messages hold counts, never a name. What only the machine can judge (its inbox, the
    names there, `deny.check`'s rules) stays the agent's: this is a courtesy, not the
    enforcement."""
    entries = item["entries"]
    rels = [e["path"] for e in entries]
    files = [e for e in entries if e["type"] == "file"]
    refused = connector_rules.refusal(rels)
    if refused == ("denied", "git_layout"):
        return ToolError("refused", "A folder inside this item is laid out as a git repository."
                         + _OWNER_CAN)
    if refused is not None and refused[0] == "denied":
        n = sum(connector_rules.refusal([rel]) == ("denied", "tool_name") for rel in rels)
        return ToolError("refused", f"{n} of its {len(rels)} paths hold a name that a tool loads"
                         " or runs on its own, such as a git or Claude Code folder." + _OWNER_CAN)
    by_name = {e["idx"] for e in files
               if connector_rules.windows_extension(e["path"].rsplit("/", 1)[-1])
               in connector_rules.BLOCKED_SUFFIXES}
    blocked = by_name | _heads_refused(ctx, files)
    if not blocked:
        return None
    what = ("is a shortcut, script or program" if len(blocked) == 1
            else "are shortcuts, scripts or programs")
    return ToolError("blocked_type",
                     f"{len(blocked)} of its {len(files)} files {what}, by name or by content."
                     + _OWNER_CAN)


def _deliver(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    item = items.get_item(ctx.conn, args["id"], viewer=ctx.connector_id)
    if item["kind"] not in _FILE_KINDS:
        raise ToolError("not_a_file",
                        "Only a file, files or folder item is delivered to a machine. A text or"
                        " link reaches a machine as a new post: drop_post with to.")
    target_id = _machine_id(ctx, args["machine"])
    refused = precheck(ctx, item)
    if refused is not None:
        raise refused
    d, created = deliveries.create_delivery_once(
        ctx.conn, ctx.events, item_id=item["id"],
        dest=deliveries.Destination(target_id, "folder", INBOX, ""),
        requested_by=ctx.connector_id, requested_via="connector", now=ctx.now,
        guard=_guard(ctx))
    online = ctx.presence.online(d["target"]["id"])
    return ToolResult({
        "delivery": {"id": d["id"],
                     "status": "queued" if is_queued(d, online) else d["status"],
                     "target": _name(d["target"]["name"]), "target_online": online,
                     "root": INBOX},
        "already": not created,
        "check_with": "drop_status",
    })


DELIVER = Tool(
    name="drop_deliver",
    title="Deliver to a machine's inbox",
    description=(
        "Deliver a file, files or a folder already in the feed to a machine's inbox folder. The"
        " inbox is the only destination. Returns at once; follow it with drop_status. Use only"
        " when the owner asked for it."
    ),
    params=(
        Param("id", "str", required=True, min=26, max=26, pattern=ID_PATTERN,
              description="The id of a file, files or folder item in the feed."),
        Param("machine", "str", required=True, min=1, max=devices.MAX_NAME,
              description="The machine's name or alias (case is ignored); drop_machines lists"
                          " them."),
    ),
    annotations={"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True,
                 "openWorldHint": False},
    run=_deliver,
)


# --- drop_pin -----------------------------------------------------------------------------------


def _pin(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    pinned = args["pinned"]
    item = items.set_pinned(ctx.conn, ctx.events, ctx.settings, args["id"], pinned, ctx.now,
                            device_id=ctx.connector_id,
                            only_if_pinned_by=None if pinned else ctx.connector_id,
                            guard=_guard(ctx))
    return ToolResult({"id": item["id"], "pinned": item["pinned"],
                       "expires_at": item["expires_at"]})


PIN = Tool(
    name="drop_pin",
    title="Pin or unpin a Drop item",
    description=(
        "Pin an item so it does not expire, or unpin an item that Claude pinned. Items the owner"
        " pinned are unpinned only in the Drop app. Use only when the owner asked for it."
    ),
    params=(
        Param("id", "str", required=True, min=26, max=26, pattern=ID_PATTERN,
              description="The item's id."),
        Param("pinned", "bool", required=True,
              description="true to pin, false to unpin an item Claude pinned."),
    ),
    annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True,
                 "openWorldHint": False},
    run=_pin,
)


TOOLS: tuple[Tool, ...] = (POST, DELIVER, PIN)
