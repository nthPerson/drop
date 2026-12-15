"""The connector's three write tools (`mcp_write`): `drop_post`, `drop_deliver` and `drop_pin`,
through listener M as Claude calls them (C4).

They are the only ways Claude changes the feed or puts a file on a machine, so each is tested
against what a prompt-injected model could send: a delivery goes only to the inbox, the rules
for what it may carry are checked before anything is queued, an owner's pin stays, and a token
replaced or turned off while a call is in flight changes nothing."""

import hashlib
import json
import logging

import pytest

from drop.common.timeutil import now_utc
from drop.server import connector as connector_module
from drop.server import deliveries
from drop.server.connector import CONNECTOR_NAME
from drop.server.enrollment import token_hash
from drop.server.events import EventLog

DESCRIPTIONS = {
    "drop_post": (
        "Post text or a link to the owner's feed. With to, that machine is also notified; nothing"
        " is written to its disk. Use only when the owner asked for it."),
    "drop_deliver": (
        "Deliver a file, files or a folder already in the feed to a machine's inbox folder. The"
        " inbox is the only destination. Returns at once; follow it with drop_status. Use only"
        " when the owner asked for it."),
    "drop_pin": (
        "Pin an item so it does not expire, or unpin an item that Claude pinned. Items the owner"
        " pinned are unpinned only in the Drop app. Use only when the owner asked for it."),
}
ANNOTATIONS = {
    "drop_post": (False, False, False, False),
    "drop_deliver": (False, True, True, False),
    "drop_pin": (False, False, True, False),
}
ULID = "01KCN6M0Q8W3F8S1Y4T8V5B9ZX"


# --- helpers ------------------------------------------------------------------------------------


def post_text(dclient, text: str) -> dict:
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": text})
    assert r.status_code == 201, r.text
    return r.json()


def post_files(dclient, upload_bytes, files: dict[str, bytes],
               empty_dirs: list[str] | None = None) -> dict:
    entries = [{"path": path, "sha256": upload_bytes(dclient, data), "size": len(data)}
               for path, data in files.items()]
    kind = "dir" if "/" in next(iter(files)) else ("file" if len(files) == 1 else "files")
    body = {"kind": kind, "entries": entries}
    if empty_dirs:
        body["empty_dirs"] = empty_dirs
    r = dclient.post("/api/v1/items", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def count(conn, table: str) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def snapshot(conn) -> tuple:
    """Everything a write tool could change: items, deliveries, pins, events."""
    return (
        conn.execute("SELECT id, pinned_at, pinned_by_device_id, expires_at, target_device_id"
                     " FROM items ORDER BY id").fetchall(),
        conn.execute("SELECT id, status FROM deliveries ORDER BY id").fetchall(),
        count(conn, "events"),
    )


def machine_id(machine) -> str:
    return machine.device["id"]


# --- the tools as listed ------------------------------------------------------------------------


def test_write_tools_are_listed_with_c4s_descriptions_and_annotations(mcp):
    tools = {t["name"]: t for t in mcp.call_list()}
    for name, description in DESCRIPTIONS.items():
        tool = tools[name]
        assert tool["description"] == description
        a = tool["annotations"]
        assert (a["readOnlyHint"], a["destructiveHint"], a["idempotentHint"],
                a["openWorldHint"]) == ANNOTATIONS[name]
        assert tool["title"] and "outputSchema" not in tool
        assert tool["inputSchema"]["additionalProperties"] is False
    assert tools["drop_post"]["inputSchema"]["required"] == ["text"]
    assert set(tools["drop_post"]["inputSchema"]["properties"]) == {"text", "title", "to"}
    assert tools["drop_deliver"]["inputSchema"]["required"] == ["id", "machine"]
    assert tools["drop_pin"]["inputSchema"]["required"] == ["id", "pinned"]
    assert [t["name"] for t in mcp.call_list()] == [
        "drop_list", "drop_read", "drop_status", "drop_machines", "drop_post", "drop_deliver",
        "drop_pin"]


# --- drop_post ----------------------------------------------------------------------------------


def test_post_is_from_the_connector(mcp, client, connector, settings):
    meta = mcp.tool_meta("drop_post", text="note from claude")
    item = client.get(f"/api/v1/items/{meta['id']}").json()
    assert item["origin"] == "connector" and item["sender"]["name"] == "Claude (claude.ai)"
    assert item["kind"] == "text" and item["text"] == "note from claude"
    assert item["sender"]["id"] == connector.connector["id"]
    assert meta == {"id": item["id"], "kind": "text", "created_at": item["created_at"],
                    "web_url": settings.public_origin + "/#/item/" + item["id"],
                    "notified": None}
    assert item["deliveries"] == []
    titled = mcp.tool_meta("drop_post", text="https://example.com/x", title="A link")
    item = client.get(f"/api/v1/items/{titled['id']}").json()
    assert titled["kind"] == "link" and item["title"] == "A link"


def test_post_to_a_machine_is_a_notice(mcp, client, machine, conn):
    meta = mcp.tool_meta("drop_post", text="look at this", to="LARK-DEV")
    assert meta["notified"] == "lark-dev"
    item = client.get(f"/api/v1/items/{meta['id']}").json()
    (d,) = item["deliveries"]
    assert d["mode"] == "notify" and d["requested_via"] == "connector" and d["root"] is None
    assert d["target"]["id"] == machine_id(machine) and d["status"] == "pending"
    assert d["requested_by"]["name"] == CONNECTOR_NAME
    # An alias names the machine too, ignoring case.
    conn.execute("UPDATE devices SET aliases = ? WHERE id = ?",
                 (json.dumps(["dev-box"]), machine_id(machine)))
    assert mcp.tool_meta("drop_post", text="again", to="Dev-Box")["notified"] == "lark-dev"

    before = snapshot(conn)
    for name in ("nope", "inbox", CONNECTOR_NAME, "Test browser"):
        error = mcp.tool_error("drop_post", text="x", to=name)
        assert error["code"] == "unknown_machine", name
        assert error["machines"] == ["lark-dev"]
        assert name not in error["message"]
    assert snapshot(conn) == before  # no item without its notice


def test_post_limits(mcp, conn):
    before = count(conn, "items")
    assert mcp.tool_error("drop_post", text="x" * 20_001)["code"] == "bad_arguments"
    assert mcp.tool_error("drop_post", text="")["code"] == "bad_arguments"
    assert mcp.tool_error("drop_post", text="x", title="t" * 257)["code"] == "bad_arguments"
    # Characters are items.create_item's to judge, with its codes and words.
    assert mcp.tool_error("drop_post", text="a\x01b")["code"] == "bad_text"
    assert mcp.tool_error("drop_post", text="   ")["code"] == "bad_text"
    assert mcp.tool_error("drop_post", text="x", title="a\x01b")["code"] == "bad_title"
    assert mcp.tool_error("drop_post", text="x", title="a/b")["code"] == "bad_title"
    assert mcp.tool_error("drop_post", text="x", title="a\u202eb")["code"] == "bad_title"
    assert count(conn, "items") == before
    assert mcp.tool_meta("drop_post", text="y" * 20_000)["kind"] == "text"
    assert mcp.tool_meta("drop_post", text="tab\tand\nlines")["kind"] == "text"


def test_post_logs_no_content(mcp, machine, caplog):
    caplog.set_level(logging.DEBUG)
    mcp.tool_meta("drop_post", text="SENTINEL-TEXT", title="SENTINEL-TITLE", to="lark-dev")
    mcp.tool_error("drop_post", text="SENTINEL-TEXT", to="SENTINEL-MACHINE")
    assert "SENTINEL" not in caplog.text
    assert "mcp tool=drop_post outcome=ok" in caplog.text
    assert "mcp tool=drop_post outcome=unknown_machine" in caplog.text


# --- drop_deliver -------------------------------------------------------------------------------


def test_deliver_goes_to_the_inbox_only(mcp, client, machine, dclient, upload_bytes, conn,
                                        connector):
    item = post_files(dclient, upload_bytes, {"notes.txt": b"hello"})
    meta = mcp.tool_meta("drop_deliver", id=item["id"], machine="lark-dev")
    shown = meta["delivery"]
    assert meta["already"] is False and meta["check_with"] == "drop_status"
    assert shown["target"] == "lark-dev" and shown["root"] == "inbox"
    assert shown["target_online"] is False and shown["status"] == "queued"
    d = deliveries.delivery_json(conn, shown["id"])
    assert (d["mode"], d["root"], d["sub"], d["requested_via"], d["status"]) == (
        "folder", "inbox", "", "connector", "pending")
    assert d["requested_by"]["id"] == connector.connector["id"]
    assert d["item_id"] == item["id"] and d["target"]["id"] == machine_id(machine)
    after = client.get(f"/api/v1/items/{item['id']}").json()
    assert after["target_device"]["name"] == "lark-dev"

    schema = {t["name"]: t for t in mcp.call_list()}["drop_deliver"]["inputSchema"]
    assert set(schema["properties"]) == {"id", "machine"}
    before = count(conn, "deliveries")
    for extra in ({"root": "downloads"}, {"sub": "x"}, {"mode": "folder"}, {"to": "lark-dev"}):
        error = mcp.tool_error("drop_deliver", id=item["id"], machine="lark-dev", **extra)
        assert error["code"] == "bad_arguments", extra
    assert count(conn, "deliveries") == before


def test_deliver_by_alias_and_status_while_online(mcp, machine, dclient, upload_bytes, conn, app):
    conn.execute("UPDATE devices SET aliases = ? WHERE id = ?",
                 (json.dumps(["dev-box"]), machine_id(machine)))
    item = post_files(dclient, upload_bytes, {"a.txt": b"a", "b.txt": b"b"})
    ticket = app.state.presence.join(machine_id(machine))
    try:
        shown = mcp.tool_meta("drop_deliver", id=item["id"], machine="DEV-BOX")["delivery"]
    finally:
        app.state.presence.leave(ticket)
    assert shown["target"] == "lark-dev" and shown["target_online"] is True
    assert shown["status"] == "pending"


def test_deliver_refuses_text_and_links(mcp, dclient, machine, conn):
    for text in ("plain words", "https://example.com/page"):
        item = post_text(dclient, text)
        error = mcp.tool_error("drop_deliver", id=item["id"], machine="lark-dev")
        assert error["code"] == "not_a_file"
    assert count(conn, "deliveries") == 0


@pytest.mark.parametrize(("files", "code"), [
    ({"tools/run.sh": b"echo", "tools/readme.md": b"read me"}, "blocked_type"),
    ({"tools/Setup.EXE.": b"\x00\x00"}, "blocked_type"),
    ({"a.txt": b"a", "b.lnk": b"x"}, "blocked_type"),
    ({"proj/.git/config": b"[core]"}, "refused"),
    ({"proj/.hg/hgrc": b"[hooks]"}, "refused"),
    ({"proj/src/.claude/settings.json": b"{}"}, "refused"),
    ({"CLAUDE.md": b"# notes"}, "refused"),
    ({"p/x/HEAD": b"ref", "p/x/objects/pack-0001": b"o", "p/x/refs/main": b"r"}, "refused"),
    ({"HEAD": b"ref", "commondir": b"o"}, "refused"),
    ({"HEAD": b"ref", "objects": b"o", "refs": b"r", "a.txt": b"a"}, "refused"),
    ({"report.pdf": b"MZ\x90\x00not a pdf"}, "blocked_type"),
    ({"doc/notes.txt": b"#!/bin/sh\nrm -rf ~"}, "blocked_type"),
    ({"doc/fine.txt": b"fine", "doc/app.bin": b"\x7fELF\x02\x01"}, "blocked_type"),
])
def test_deliver_refuses_blocked_files_before_queueing(mcp, dclient, machine, upload_bytes, conn,
                                                       files, code):
    item = post_files(dclient, upload_bytes, files)
    before = snapshot(conn)
    error = mcp.tool_error("drop_deliver", id=item["id"], machine="lark-dev")
    assert error["code"] == code
    for path in files:  # the message holds counts, never a name
        for name in (path, path.rsplit("/", 1)[-1]):
            assert name not in error["message"], name
    assert set(error) == {"code", "message"}
    assert snapshot(conn) == before


def test_deliver_refuses_a_tool_folder_among_empty_folders(mcp, dclient, machine, upload_bytes,
                                                           conn):
    item = post_files(dclient, upload_bytes, {"proj/a.txt": b"a"}, empty_dirs=["proj/.vscode"])
    assert mcp.tool_error("drop_deliver", id=item["id"], machine="lark-dev")["code"] == "refused"
    assert count(conn, "deliveries") == 0


def test_deliver_message_counts(mcp, dclient, machine, upload_bytes):
    item = post_files(dclient, upload_bytes, {
        "d/a.sh": b"x", "d/b.ps1": b"x", "d/c.txt": b"MZ", "d/ok.txt": b"fine"},
        empty_dirs=["d/e.lnk", "d/f"])
    message = mcp.tool_error("drop_deliver", id=item["id"], machine="lark-dev")["message"]
    assert "4 of its 6 entries" in message
    item = post_files(dclient, upload_bytes, {"d/.git/config": b"x", "d/ok.txt": b"fine"},
                      empty_dirs=["d/.vscode."])
    message = mcp.tool_error("drop_deliver", id=item["id"], machine="lark-dev")["message"]
    assert "2 of its 3 entries" in message


# Fix round 1: the agent vets the names `plan_paths` gives (trailing dots and spaces dropped,
# Windows-reserved characters replaced), empty folders included; the precheck must see those.
@pytest.mark.parametrize(("files", "empty_dirs", "code"), [
    ({"p/.git./config": b"[core]", "p/a.txt": b"a"}, [], "refused"),
    ({"p/.git /config": b"[core]", "p/a.txt": b"a"}, [], "refused"),
    ({"p/CLAUDE.md.": b"# notes", "p/a.txt": b"a"}, [], "refused"),
    ({"p/.claude./settings.json": b"{}", "p/a.txt": b"a"}, [], "refused"),
    ({"p/a.txt": b"a"}, ["p/.vscode."], "refused"),
    ({"p/HEAD": b"ref", "p/objects./pack-0001": b"o", "p/refs/main": b"r"}, [], "refused"),
    ({"p/a.txt": b"a"}, ["p/x.lnk"], "blocked_type"),
    ({"p/a.txt": b"a"}, ["p/tools.sh"], "blocked_type"),
])
def test_deliver_refuses_names_as_the_agent_plans_them(mcp, dclient, machine, upload_bytes,
                                                       conn, files, empty_dirs, code):
    item = post_files(dclient, upload_bytes, files, empty_dirs=empty_dirs)
    before = snapshot(conn)
    assert mcp.tool_error("drop_deliver", id=item["id"], machine="lark-dev")["code"] == code
    assert snapshot(conn) == before


# Hostile item shapes (the agent's hostile suite and the review's probe, where they apply to a
# connector delivery): files with their first bytes, then empty folders.
HOSTILE_SHAPES = [
    ({"run.sh": b"echo"}, []),
    ({"CLAUDE.md": b"#"}, []),
    ({".claude/settings.json": b"{}"}, []),
    ({"proj/CLAUDE.md": b"#", "proj/.vscode/tasks.json": b"{}", "proj/a.txt": b"a"}, []),
    ({"proj/CON.txt": b"a", "proj/Readme.md": b"a", "proj/README.md": b"a"}, []),
    ({"proj/.git/config": b"x", "proj/a.txt": b"a"}, []),
    ({"proj/sub/.git/hooks/pre-commit": b"#!/bin/sh", "proj/a.txt": b"a"}, []),
    ({"proj/.GIT/config": b"x", "proj/a.txt": b"a"}, []),
    ({"proj/.Git": b"gitdir: x", "proj/a.txt": b"a"}, []),
    ({"proj/.git./config": b"x", "proj/a.txt": b"a"}, []),
    ({"proj/repo/HEAD": b"r", "proj/repo/objects/x": b"o", "proj/repo/refs/y": b"r"}, []),
    ({"proj/.github/ci.yml": b"a", "proj/.gitignore": b"a", "proj/git/x": b"a"}, []),
    ({"proj/.hg/hgrc": b"x", "proj/a.txt": b"a"}, []),
    ({"proj/.HG/hgrc": b"x", "proj/a.txt": b"a"}, []),
    ({"proj/.Hg": b"x", "proj/a.txt": b"a"}, []),
    ({"proj/.hg./hgrc": b"x", "proj/a.txt": b"a"}, []),
    ({"proj/.hgignore": b"a", "proj/.hgtags": b"a", "proj/hg/x": b"a"}, []),
    ({"p/.git /config": b"x", "p/a.txt": b"a"}, []),
    ({"p/CLAUDE.md.": b"#", "p/a.txt": b"a"}, []),
    ({"p/CLAUDE.md :": b"#", "p/a.txt": b"a"}, []),
    ({"p/.claude./x": b"a", "p/a.txt": b"a"}, []),
    ({"p/a.txt": b"a"}, ["p/.vscode."]),
    ({"p/a.txt": b"a"}, ["p/.vscode"]),
    ({"p/HEAD": b"r", "p/objects./x": b"o", "p/refs/y": b"r"}, []),
    ({"p/HEAD": b"r", "p/commondir ": b"o"}, []),
    ({"p/a.txt": b"a"}, ["p/x.lnk"]),
    ({"p/a.txt": b"a"}, ["p/tools.sh"]),
    ({"p/a.txt": b"a"}, ["p/tools.sh.", "p/ok"]),
    ({"p/run.SH.": b"a", "p/a.txt": b"a"}, []),
    ({"p/run.sh ": b"a", "p/a.txt": b"a"}, []),
    ({"p/x.exe:": b"a", "p/a.txt": b"a"}, []),
    ({"p/x.e*e": b"a", "p/a.txt": b"a"}, []),
    ({"p/report.pdf": b"MZ\x90\x00", "p/a.txt": b"a"}, []),
    ({"p/a.txt": b"\x7fELF\x02", "p/b.txt": b"b"}, []),
    ({"p/a.txt": b"a", "p/b.txt": b"b"}, ["p/empty"]),
    ({"notes.txt": b"hello"}, []),
    # Loose names that lay out the inbox itself as a git repository (`deny.check`'s top level).
    ({"HEAD": b"r", "commondir": b"o"}, []),
    ({"HEAD": b"r", "objects": b"o", "refs": b"r"}, []),
    ({"HEAD.": b"r", "commondir ": b"o"}, []),
    ({"HEAD": b"r", "commondir": b"o", "run.sh": b"echo"}, []),
    ({"HEAD": b"r", "objects": b"o", "notes.txt": b"n"}, []),
]


@pytest.mark.parametrize(("files", "empty_dirs"), HOSTILE_SHAPES)
def test_precheck_agrees_with_the_agent_on_hostile_shapes(tmp_path, blobs, files, empty_dirs):
    """The precheck's answer is the one the agent gives on the names it plans, so the two cannot
    drift apart silently: the deny list's check into an empty inbox (which `write_item` runs
    first: the top level's git layout), then the connector vets."""
    from types import SimpleNamespace

    from drop.agent.policy import connector_vet, connector_vet_head
    from drop.common import deny
    from drop.common.names import plan_paths
    from drop.common.paths import validate_manifest
    from drop.common.safewrite import HEAD_BYTES, WriteRefused
    from drop.server import mcp_write

    paths = validate_manifest([*files, *empty_dirs])  # as the server stores them
    entries = []
    for idx, (path, data) in enumerate(zip(paths, files.values(), strict=False)):
        sha = hashlib.sha256(data).hexdigest()
        blobs.path(sha).parent.mkdir(parents=True, exist_ok=True)
        blobs.path(sha).write_bytes(data)
        entries.append({"idx": idx, "path": path, "type": "file", "sha256": sha,
                        "size": len(data)})
    entries += [{"idx": len(files) + i, "path": p, "type": "dir", "sha256": None, "size": 0}
                for i, p in enumerate(paths[len(files):])]
    answer = mcp_write.precheck(SimpleNamespace(blobs=blobs), {"entries": entries})

    planned, _ = plan_paths(paths, dir_count=len(empty_dirs))
    try:
        deny.check(tmp_path, planned, [], root=tmp_path)
        connector_vet(tmp_path, planned)
        for rel, data in zip(planned, files.values(), strict=False):
            connector_vet_head(rel, data[:HEAD_BYTES])
        agent = None
    except WriteRefused as e:
        agent = {"denied": "refused", "blocked_type": "blocked_type"}[e.code]
    assert (answer.code if answer is not None else None) == agent


def test_deliver_twice_returns_the_same_delivery(mcp, dclient, machine, upload_bytes, conn,
                                                 events):
    item = post_files(dclient, upload_bytes, {"notes.txt": b"hello"})
    first = mcp.tool_meta("drop_deliver", id=item["id"], machine="lark-dev")
    second = mcp.tool_meta("drop_deliver", id=item["id"], machine="LARK-DEV")
    assert first["already"] is False and second["already"] is True
    assert second["delivery"]["id"] == first["delivery"]["id"]
    d_id = first["delivery"]["id"]
    _, claim = deliveries.claim(conn, events, d_id, machine_id(machine), now_utc())
    claimed = mcp.tool_meta("drop_deliver", id=item["id"], machine="lark-dev")
    assert claimed["already"] is True and claimed["delivery"]["id"] == d_id
    assert claimed["delivery"]["status"] == "claimed"
    deliveries.complete(conn, events, d_id, machine_id(machine), claim,
                        {"path": "Drop", "placed": ["notes.txt"], "renames": []}, now_utc())
    third = mcp.tool_meta("drop_deliver", id=item["id"], machine="lark-dev")
    assert third["already"] is False and third["delivery"]["id"] != d_id
    assert count(conn, "deliveries") == 2


def test_an_owners_open_delivery_is_not_the_connectors(mcp, client, dclient, machine,
                                                       upload_bytes, conn):
    item = post_files(dclient, upload_bytes, {"notes.txt": b"hello"})
    r = dclient.post(f"/api/v1/items/{item['id']}/deliveries",
                     json={"to": machine_id(machine), "mode": "folder", "root": "inbox"})
    assert r.status_code == 201, r.text
    meta = mcp.tool_meta("drop_deliver", id=item["id"], machine="lark-dev")
    assert meta["already"] is False and meta["delivery"]["id"] != r.json()["delivery"]["id"]


def test_deliver_to_a_machine_without_an_inbox_says_so(mcp, dclient, machine, upload_bytes,
                                                       conn):
    """An agent leaves out a root whose folder is unusable: with no inbox among the roots it
    reported, Claude is told the machine has no inbox, not that it named an unknown folder."""
    state = {"version": "0.4.0", "platform": "linux", "runs_as": "systemd", "home": "/home/o",
             "roots": [{"alias": "music", "path": "/home/o/Music", "configured": "~/Music"}],
             "aliases": []}
    conn.execute("UPDATE devices SET agent_state = ? WHERE id = ?",
                 (json.dumps(state), machine.device["id"]))
    item = post_files(dclient, upload_bytes, {"notes.txt": b"hello"})
    error = mcp.tool_error("drop_deliver", id=item["id"], machine="lark-dev")
    assert set(error) == {"code", "message"}
    assert error["code"] == "no_inbox"
    assert "no inbox" in error["message"]
    assert "drop agent roots add inbox" in error["message"]
    assert "music" not in error["message"]
    assert count(conn, "deliveries") == 0


def test_deliver_to_unknown_or_revoked_machine(mcp, client, dclient, machine, upload_bytes,
                                               conn):
    item = post_files(dclient, upload_bytes, {"notes.txt": b"hello"})
    error = mcp.tool_error("drop_deliver", id=item["id"], machine="nope")
    assert error["code"] == "unknown_machine" and error["machines"] == ["lark-dev"]
    assert mcp.tool_error("drop_deliver", id=ULID, machine="lark-dev")["code"] == "not_found"
    assert client.delete(f"/api/v1/devices/{machine_id(machine)}").status_code == 204
    error = mcp.tool_error("drop_deliver", id=item["id"], machine="lark-dev")
    assert error["code"] == "unknown_machine" and error["machines"] == []
    assert count(conn, "deliveries") == 0


def test_deliver_of_a_deleted_item_is_not_found(mcp, dclient, machine, upload_bytes, conn):
    item = post_files(dclient, upload_bytes, {"notes.txt": b"hello"})
    assert dclient.delete(f"/api/v1/items/{item['id']}").status_code == 204
    assert mcp.tool_error("drop_deliver", id=item["id"], machine="lark-dev")["code"] == "not_found"
    assert count(conn, "deliveries") == 0


# --- drop_pin -----------------------------------------------------------------------------------


def test_pin_and_unpin_own_pin(mcp, dclient, conn, connector):
    item = post_text(dclient, "keep me")
    meta = mcp.tool_meta("drop_pin", id=item["id"], pinned=True)
    assert meta == {"id": item["id"], "pinned": True, "expires_at": None}
    row = conn.execute("SELECT pinned_by_device_id FROM items WHERE id = ?",
                       (item["id"],)).fetchone()
    assert row[0] == connector.connector["id"]
    meta = mcp.tool_meta("drop_pin", id=item["id"], pinned=False)
    assert meta["pinned"] is False and meta["expires_at"] is not None
    row = conn.execute("SELECT pinned_at, pinned_by_device_id FROM items WHERE id = ?",
                       (item["id"],)).fetchone()
    assert tuple(row) == (None, None)
    assert mcp.tool_error("drop_pin", id=ULID, pinned=True)["code"] == "not_found"


def test_connector_cannot_unpin_the_owners_pin(mcp, client, dclient, conn, mclient):
    item = post_text(dclient, "the owner's")
    assert dclient.put(f"/api/v1/items/{item['id']}/pin", json={}).status_code == 200
    # Pinning a pinned item changes nothing: the owner stays its pinner.
    assert mcp.tool_meta("drop_pin", id=item["id"], pinned=True)["pinned"] is True
    error = mcp.tool_error("drop_pin", id=item["id"], pinned=False)
    assert error["code"] == "pinned_by_owner"
    assert client.get(f"/api/v1/items/{item['id']}").json()["pinned"] is True
    # A pin from before migration 0005 has no pinner: not the connector's either.
    conn.execute("UPDATE items SET pinned_by_device_id = NULL WHERE id = ?", (item["id"],))
    assert mcp.tool_error("drop_pin", id=item["id"], pinned=False)["code"] == "pinned_by_owner"
    # The owner unpins anything, in the web app and with the CLI.
    assert client.delete(f"/api/v1/items/{item['id']}/pin").status_code == 200
    assert client.get(f"/api/v1/items/{item['id']}").json()["pinned"] is False
    assert mcp.tool_meta("drop_pin", id=item["id"], pinned=True)["pinned"] is True
    r = mclient.delete(f"/api/v1/items/{item['id']}/pin")
    assert r.status_code == 200, r.text
    assert client.get(f"/api/v1/items/{item['id']}").json()["pinned"] is False


def test_connector_cannot_notify_an_existing_item(mcp, dclient, machine, upload_bytes, conn):
    for tool in mcp.call_list():
        assert "mode" not in tool["inputSchema"]["properties"], tool["name"]
    item = post_files(dclient, upload_bytes, {"notes.txt": b"hello"})
    error = mcp.tool_error("drop_deliver", id=item["id"], machine="lark-dev", mode="notify")
    assert error["code"] == "bad_arguments"
    assert count(conn, "deliveries") == 0


# --- the live-token check -----------------------------------------------------------------------


def _write_calls(item_id: str, file_id: str) -> list[tuple[str, dict]]:
    return [
        ("drop_post", {"text": "posted after the token went", "to": "lark-dev"}),
        ("drop_deliver", {"id": file_id, "machine": "lark-dev"}),
        ("drop_pin", {"id": item_id, "pinned": True}),
        ("drop_pin", {"id": ULID, "pinned": True}),  # the check comes before the item lookup
    ]


@pytest.mark.parametrize("how", ["revoke", "replace"])
def test_revoked_between_auth_and_write_writes_nothing(conn, events, blobs, settings, connector,
                                                       machine, dclient, upload_bytes, app, how):
    from drop.server import mcp_registry, mcp_tools

    item = post_text(dclient, "pin me")
    file_item = post_files(dclient, upload_bytes, {"notes.txt": b"hello"})
    # Let in as `require_connector` lets a request in: the live row for the token presented.
    row = connector_module.connector_for_token(conn, connector.token)
    assert row is not None
    ctx = mcp_tools.ToolContext(conn=conn, events=events, blobs=blobs, settings=settings,
                                presence=app.state.presence, connector_id=row["id"],
                                token_hash=token_hash(connector.token), now=now_utc())
    tools = mcp_tools.registry(ctx, mcp_registry.TOOLS)
    assert tools.call("drop_machines", {})["isError"] is False
    if how == "revoke":
        connector_module.revoke(conn, EventLog(conn), now_utc())
    else:
        connector_module.mint(conn, EventLog(conn), now_utc())
    before = snapshot(conn)
    for name, arguments in _write_calls(item["id"], file_item["id"]):
        result = tools.call(name, arguments)
        assert result["isError"] is True, name
        assert json.loads(result["content"][0]["text"])["error"] == {
            "code": "bad_token",
            "message": "The Claude connector's token was replaced or turned off."}, name
    assert snapshot(conn) == before


@pytest.mark.parametrize("tool", ["drop_post", "drop_deliver", "drop_pin"])
def test_replaced_while_in_flight_through_the_app(mcp, conn, connector, machine, dclient,
                                                  upload_bytes, monkeypatch, tool):
    """The token is replaced after `require_connector` let the request in and before the tool
    writes: the write transaction's own check refuses it."""
    from drop.server import app_mcp

    item = post_text(dclient, "pin me")
    file_item = post_files(dclient, upload_bytes, {"notes.txt": b"hello"})
    arguments = dict(_write_calls(item["id"], file_item["id"]))[tool]
    real = connector_module.connector_for_token

    def let_in_then_replaced(c, token):
        row = real(c, token)
        connector_module.mint(conn, EventLog(conn), now_utc())
        return row

    monkeypatch.setattr(app_mcp.connector, "connector_for_token", let_in_then_replaced)
    before = snapshot(conn)
    error = mcp.tool_error(tool, **arguments)
    assert error["code"] == "bad_token"
    after = snapshot(conn)
    # The replacement itself appended `device.updated`; nothing else changed.
    assert after[:2] == before[:2]
    assert after[2] == before[2] + 1


def test_replaced_after_the_precheck_queues_nothing(mcp, conn, connector, machine, dclient,
                                                    upload_bytes, monkeypatch):
    from drop.server import mcp_write

    file_item = post_files(dclient, upload_bytes, {"notes.txt": b"hello"})
    real = mcp_write.precheck

    def checked_then_replaced(ctx, item):
        answer = real(ctx, item)
        connector_module.revoke(conn, EventLog(conn), now_utc())
        return answer

    monkeypatch.setattr(mcp_write, "precheck", checked_then_replaced)
    error = mcp.tool_error("drop_deliver", id=file_item["id"], machine="lark-dev")
    assert error["code"] == "bad_token"
    assert count(conn, "deliveries") == 0


def test_a_hash_that_is_not_the_live_one_writes_nothing(conn, events, blobs, settings, connector,
                                                        dclient, app):
    from drop.server import mcp_registry, mcp_tools

    item = post_text(dclient, "pin me")
    ctx = mcp_tools.ToolContext(conn=conn, events=events, blobs=blobs, settings=settings,
                                presence=app.state.presence,
                                connector_id=connector.connector["id"],
                                token_hash=hashlib.sha256(b"another").hexdigest(),
                                now=now_utc())
    result = mcp_tools.registry(ctx, mcp_registry.TOOLS).call(
        "drop_pin", {"id": item["id"], "pinned": True})
    assert json.loads(result["content"][0]["text"])["error"]["code"] == "bad_token"
    assert conn.execute("SELECT pinned_at FROM items WHERE id = ?",
                        (item["id"],)).fetchone()[0] is None
