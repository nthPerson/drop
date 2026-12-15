"""A server that sends what the real one never would: every case is refused with the right code,
or written exactly as the rules say, and nothing lands anywhere else."""
from dataclasses import replace

import pytest
from agent_policy_helpers import policy_with_root

from drop.agent.policy import Root

SSH_KEYS = b"ssh-ed25519 AAAA owner\n"


def _policy(agent_home):
    """`inbox` at ~/Drop plus a `home` root at the fake home, with Linux's deny list for that home
    on every OS (so the `.config/autostart` row holds on Windows too)."""
    inbox = agent_home / "Drop"
    inbox.mkdir()
    policy = policy_with_root("home", agent_home, platform="linux")
    return replace(policy, roots={"inbox": Root("inbox", "~/Drop", inbox), **policy.roots})


def _files_under(folder):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


@pytest.mark.parametrize("case,code,written", [
    ({"paths": ["../evil.txt"]}, "bad_path", []),
    ({"paths": ["/etc/passwd"]}, "bad_path", []),
    ({"paths": ["C:/Windows/win.ini"]}, "bad_path", []),
    ({"sub": "../../.ssh"}, "bad_path", []),
    ({"sub": "D:evil"}, "bad_path", []),
    ({"sub": "a\u202eb"}, "bad_path", []),
    ({"root": "nosuch"}, "unknown_root", []),
    ({"root": "home", "paths": [".ssh/authorized_keys"]}, "denied", []),
    ({"root": "home", "sub": ".config/autostart"}, "denied", []),
    ({"paths": ["proj/CON.txt", "proj/Readme.md", "proj/README.md"]}, None,
         ["proj/_CON.txt", "proj/Readme.md", "proj/README (1).md"]),
    ({"via": "connector", "root": "downloads"}, "not_connector_safe", []),
    ({"via": "connector", "paths": ["run.sh"]}, "blocked_type", []),
    ({"mtime": "garbage"}, "bad_manifest", []),
    ({"paths": ["CLAUDE.md"]}, "denied", []),
    ({"paths": [".claude/settings.json"]}, "denied", []),
    ({"sub": "proj/.vscode"}, "denied", []),
    ({"paths": ["proj/CLAUDE.md", "proj/.vscode/tasks.json", "proj/a.txt"]}, None,
         ["proj/CLAUDE.md", "proj/.vscode/tasks.json", "proj/a.txt"]),
    ({"entry": {"path": "a.txt", "type": "file", "sha256": "x", "size": 1, "idx": 0}},
         "bad_item", []),
    ({"short": True}, "size_mismatch", []),
])
def test_hostile_server_suite(agent_home, fake_api, fake_agent, case, code, written):
    ssh = agent_home / ".ssh"
    ssh.mkdir()
    (ssh / "authorized_keys").write_bytes(SSH_KEYS)
    policy = _policy(agent_home)
    paths = case.get("paths", ["a.txt"])
    files = {p: f"contents of {p}".encode() for p in paths}
    served = None
    if case.get("short"):
        served = {i: data[:-1] for i, data in enumerate(files.values())}
    entries = [case["entry"]] if "entry" in case else None
    fake_api.send(files, root=case.get("root", "inbox"), sub=case.get("sub", ""),
                  via=case.get("via", "cli"), mtime=case.get("mtime"), entries=entries,
                  served=served)
    fake_agent(policy).drain()

    (receipt,) = fake_api.receipts
    if code is None:
        assert receipt[0] == "complete"
    else:
        assert receipt[:2] == ("fail", code)
    inbox = agent_home / "Drop"
    assert _files_under(inbox) == sorted(written)
    outside = [p for p in _files_under(agent_home)
               if not p.startswith(("Drop/", ".ssh/"))]
    assert outside == []
    assert not [p for p in agent_home.rglob(".drop-staging-*")]
    assert _files_under(ssh) == ["authorized_keys"]
    assert (ssh / "authorized_keys").read_bytes() == SSH_KEYS
    if code is None:
        assert {(inbox / rel).read_bytes() for rel in written} == set(files.values())
