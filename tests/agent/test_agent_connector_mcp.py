"""Deliveries the Claude connector asks for, written (or refused) by the real agent (Task 6).

`drop_deliver` is called through listener M as Claude calls it; the agent is `real_agent`, in this
process, with the real `deliver.perform`, draining once. The server's precheck tells Claude at once
what the agent would refuse; these tests are the other half: what the precheck lets through, the
agent writes into the inbox and nowhere else, and what it refuses, the agent refuses on its own
even when the precheck is switched off."""

import json
import re
from pathlib import Path

from drop.server import mcp_write
from tests.test_mcp_write import HOSTILE_SHAPES

ENVELOPE = re.compile(r'<drop-item-([0-9a-f]{16}) id="([^"]*)" sender="([^"]*)">\n(.*?)\n'
                      r"</drop-item-\1>", re.DOTALL)
AGENT_CODE = {"refused": "denied", "blocked_type": "blocked_type"}  # precheck code -> agent's


def _tree(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*")}


def _delivery(dclient, delivery_id: str) -> dict:
    r = dclient.get(f"/api/v1/deliveries/{delivery_id}")
    assert r.status_code == 200, r.text
    return r.json()


def _post(dclient, upload_bytes, files: dict[str, bytes], empty_dirs: list[str]) -> dict:
    entries = [{"path": path, "sha256": upload_bytes(dclient, data), "size": len(data)}
               for path, data in files.items()]
    kind = "dir" if all("/" in p for p in files) else ("file" if len(files) == 1 else "files")
    body = {"kind": kind, "entries": entries}
    if empty_dirs:
        body["empty_dirs"] = empty_dirs
    r = dclient.post("/api/v1/items", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_deliver_through_the_connector_lands_in_the_inbox(mcp, real_agent, policy_files,
                                                          post_files, lark_dev_id, dclient):
    item = post_files({"report/a.pdf": b"%PDF-1.7 ..."})
    downloads = _tree(policy_files.downloads)
    meta = mcp.tool_meta("drop_deliver", id=item["id"], machine="lark-dev")
    assert meta["delivery"]["root"] == "inbox" and meta["already"] is False
    real_agent.drain()

    assert (policy_files.inbox / "report" / "a.pdf").read_bytes() == b"%PDF-1.7 ..."
    assert _tree(policy_files.downloads) == downloads
    d = _delivery(dclient, meta["delivery"]["id"])
    assert (d["status"], d["requested_via"], d["root"], d["sub"]) == (
        "delivered", "connector", "inbox", "")
    assert d["target"]["id"] == lark_dev_id

    text = mcp.tool_text("drop_status", id=meta["delivery"]["id"])
    head, _, rest = text.partition("\n\n")
    (shown,) = json.loads(head)["deliveries"]
    assert (shown["status"], shown["target"], shown["root"]) == ("delivered", "lark-dev", "inbox")
    assert "report" not in head and "Drop" not in head
    ((_, delivery_id, sender, body),) = ENVELOPE.findall(rest)
    assert (delivery_id, sender) == (meta["delivery"]["id"], "lark-dev")
    (path,) = [line for line in body.split("\n") if line.startswith("path: ")]
    assert path.endswith("report")


def test_agent_refuses_even_without_the_server_precheck(mcp, real_agent, policy_files, post_files,
                                                        dclient, monkeypatch):
    item = post_files({"tools/run.sh": b"echo"})
    assert mcp.tool_error("drop_deliver", id=item["id"], machine="lark-dev")["code"] == (
        "blocked_type")
    monkeypatch.setattr(mcp_write, "precheck", lambda ctx, item: None)
    meta = mcp.tool_meta("drop_deliver", id=item["id"], machine="lark-dev")
    real_agent.drain()

    d = _delivery(dclient, meta["delivery"]["id"])
    assert (d["status"], d["error"]["code"]) == ("failed", "blocked_type"), d
    assert not (policy_files.inbox / "tools" / "run.sh").exists()
    assert _tree(policy_files.inbox) == set()


def test_precheck_and_the_real_agent_agree_on_hostile_shapes(mcp, real_agent, policy_files,
                                                             dclient, upload_bytes, monkeypatch):
    """Every hostile shape of `tests/test_mcp_write.py`: what the precheck lets through, the real
    agent delivers; what it refuses, the real agent refuses with the same reason once the
    precheck is switched off."""
    asked: list[tuple[tuple, str | None]] = []  # (shape, the precheck's code)
    items = []
    for files, empty_dirs in HOSTILE_SHAPES:
        item = _post(dclient, upload_bytes, files, empty_dirs)
        result = mcp.tool("drop_deliver", id=item["id"], machine="lark-dev")
        if result["isError"]:
            code = json.loads(result["content"][0]["text"])["error"]["code"]
            assert code in AGENT_CODE, (files, empty_dirs, code)
        else:
            code = None
        asked.append(((files, empty_dirs), code))
        items.append((item, result))

    monkeypatch.setattr(mcp_write, "precheck", lambda ctx, item: None)
    delivery_ids = []
    for (item, result), (_, code) in zip(items, asked, strict=True):
        if code is not None:
            result = mcp.tool("drop_deliver", id=item["id"], machine="lark-dev")
        assert result["isError"] is False, result
        delivery_ids.append(json.loads(result["content"][0]["text"])["delivery"]["id"])
    real_agent.drain()

    for delivery_id, (shape, code) in zip(delivery_ids, asked, strict=True):
        d = _delivery(dclient, delivery_id)
        if code is None:
            assert d["status"] == "delivered", (shape, d)
        else:
            assert (d["status"], d["error"]["code"]) == ("failed", AGENT_CODE[code]), (shape, d)
    assert sum(code is None for _, code in asked) >= 5  # look-alikes that must pass do pass
    assert sum(code is not None for _, code in asked) >= 25
    assert not [p for p in _tree(policy_files.inbox) if ".drop-staging" in p]
    # Every refused shape wrote nothing: the inbox holds exactly the delivered shapes' files (by
    # count and by content) and empty folders, whatever names their clashes were given.
    delivered = [shape for shape, code in asked if code is None]
    inbox = policy_files.inbox
    assert sorted(p.read_bytes() for p in inbox.rglob("*") if p.is_file()) == sorted(
        data for files, _ in delivered for data in files.values())
    assert len([p for p in inbox.rglob("*") if p.is_dir() and not any(p.iterdir())]) == sum(
        len(empty_dirs) for _, empty_dirs in delivered)

