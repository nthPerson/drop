"""The rules for what a delivery the Claude connector asked for may carry, in one place
(`drop.common.connector_rules`): the server's pre-check reads them, and the agent's
`connector_vet` and `connector_vet_head` enforce them, so the two never disagree."""

import pytest

from drop.common.safewrite import WriteRefused


def test_policy_binds_the_one_copy():
    from drop.agent import policy
    from drop.common import connector_rules as cr

    assert policy.CONNECTOR_BLOCKED_SUFFIXES is cr.BLOCKED_SUFFIXES


REFUSAL_ROWS = [
    (["a.txt"], None),
    (["x/.git/config"], ("denied", "tool_name")),
    (["x/.HG/hgrc"], ("denied", "tool_name")),
    (["d/run.SH."], ("blocked_type", "d/run.SH.")),
    (["p/HEAD", "p/objects/x", "p/refs/y"], ("denied", "git_layout")),
    (["CLAUDE.md"], ("denied", "tool_name")),
    (["ok/readme.md", "ok/script.ps1"], ("blocked_type", "ok/script.ps1")),
    # The order: a tool name or a blocked type in the first rel that has one, then the layout.
    (["p/HEAD", "p/objects/x", "p/refs/y", "p/run.sh"], ("blocked_type", "p/run.sh")),
    (["a/b.exe", "a/.claude/x"], ("blocked_type", "a/b.exe")),
    (["a/.claude/x", "a/b.exe"], ("denied", "tool_name")),
    ([], None),
]


@pytest.mark.parametrize(("rels", "expected"), REFUSAL_ROWS)
def test_refusal_matches_connector_vet_on_a_table(tmp_path, rels, expected):
    from drop.agent.policy import connector_vet
    from drop.common.connector_rules import refusal

    assert refusal(rels) == expected
    if expected is None:
        assert connector_vet(tmp_path, rels) is None
        return
    with pytest.raises(WriteRefused) as e:
        connector_vet(tmp_path, rels)
    assert (e.value.code, e.value.detail) == expected


def test_holds_git_layout_moved_unchanged(tmp_path):
    from drop.agent import policy
    from drop.common import deny

    assert deny.holds_git_layout(["p/HEAD", "p/objects/x", "p/refs/y"]) is True
    assert deny.holds_git_layout(["p/HEAD", "p/commondir"]) is True
    # The top level is `deny.check`'s, with the names already in the target.
    assert deny.holds_git_layout(["HEAD", "objects/x", "refs/y"]) is False
    assert deny.holds_git_layout(["p/HEAD", "p/objects/x"]) is False
    assert not hasattr(policy, "_holds_git_layout")
    with pytest.raises(WriteRefused) as e:
        policy.git_vet(tmp_path, ["p/HEAD", "p/objects/x", "p/refs/y"])
    assert (e.value.code, e.value.detail) == ("denied", "git_layout")


def test_the_moved_names_left_policy():
    from drop.agent import policy

    for name in ("CONNECTOR_BLOCKED_HEADS", "windows_extension"):
        assert not hasattr(policy, name), name


def test_head_refused():
    from drop.common.connector_rules import BLOCKED_HEADS, head_refused

    for prefix in BLOCKED_HEADS:
        assert head_refused(prefix) is True
        assert head_refused(prefix + b"\x00\x01rest") is True
    assert head_refused(b"%PDF") is False
    assert head_refused(b"") is False
    assert head_refused(b"#") is False  # a script's `#!` needs both bytes


def test_head_refused_agrees_with_connector_vet_head():
    from drop.agent.policy import connector_vet_head
    from drop.common.connector_rules import BLOCKED_HEADS, head_refused

    for head in (*BLOCKED_HEADS, b"%PDF-1.7", b"MZ\x90\x00", b"PK\x03\x04", b""):
        if head_refused(head):
            with pytest.raises(WriteRefused) as e:
                connector_vet_head("a.bin", head)
            assert (e.value.code, e.value.detail) == ("blocked_type", "a.bin")
        else:
            assert connector_vet_head("a.bin", head) is None


@pytest.mark.parametrize(("name", "ext"), [
    ("x.exe", ".exe"), ("x.EXE.", ".exe"), ("x.exe. . ", ".exe"), (".bat", ".bat"),
    ("noext", ""), ("a.tar.gz", ".gz"), ("", ""),
])
def test_windows_extension(name, ext):
    from drop.common.connector_rules import windows_extension

    assert windows_extension(name) == ext


def test_connector_rules_imports_nothing_from_server_or_agent():
    import ast
    from pathlib import Path

    import drop.common.connector_rules as cr

    tree = ast.parse(Path(cr.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module is not None
            assert not node.module.startswith(("drop.server", "drop.agent")), node.module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(("drop.server", "drop.agent")), alias.name
