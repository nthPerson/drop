"""A server that sends what the real one never would: every case is refused with the right code,
or written exactly as the rules say, and nothing lands anywhere else."""
import hashlib
import sys

import pytest

SSH_KEYS = b"ssh-ed25519 AAAA owner\n"
OMITTED = "omitted"  # in a row, `"via": OMITTED` leaves `requested_via` out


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
    # Security fix after push (F1): a dot folder below home, reached through the sub-path.
    ({"root": "home", "sub": ".vim/plugin", "paths": ["evil.vim"]}, "denied", []),
    ({"root": "home", "sub": ".config/nvim", "paths": ["init.lua"]}, "denied", []),
    ({"root": "home", "sub": ".x"}, "denied", []),
    ({"root": "home", "paths": [".bashrc.d/evil.sh"]}, "denied", []),
    # (F2): a Windows start-up folder on a mounted drive, its run split across sub and item.
    pytest.param({"root": "home", "sub": "AppData/Roaming/Microsoft/Windows",
                  "paths": ["Start Menu/Programs/Startup/x.lnk"]}, "denied", [],
                 marks=pytest.mark.skipif(sys.platform == "win32",
                                          reason="Windows protects its own folders by path")),
    # (F3): the same folder spelled with 8.3 short names, in another case.
    pytest.param({"root": "home", "sub": "AppData/Roaming/micros~1/WINDOWS",
                  "paths": ["STARTM~1/Programs/Startup/x.lnk"]}, "denied", [],
                 marks=pytest.mark.skipif(sys.platform == "win32",
                                          reason="Windows resolves short names itself")),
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
    ({"entry": {"sha256": "x"}}, "bad_item", []),
    ({"short": True}, "size_mismatch", []),
    # Fix round 1: an origin that is not one of the four is refused before anything is written;
    # `shortcut` gets the connector's rules; both halves of the inbox-only rule.
    ({"via": OMITTED}, "bad_item", []),
    ({"via": None}, "bad_item", []),
    ({"via": "Connector"}, "bad_item", []),
    ({"via": "email"}, "bad_item", []),
    ({"via": 7}, "bad_item", []),
    ({"via": ["cli"]}, "bad_item", []),
    ({"via": "shortcut", "root": "downloads"}, "not_connector_safe", []),
    ({"via": "shortcut", "paths": ["run.sh"]}, "blocked_type", []),
    ({"via": "shortcut"}, None, ["a.txt"]),
    ({"via": "connector", "sub": "x"}, "not_connector_safe", []),
    ({"via": "connector", "root": "home"}, "not_connector_safe", []),
    # ... and what else a server could get wrong about the item
    ({"long": True}, "size_mismatch", []),
    ({"mode": "push"}, "bad_item", []),
    ({"kind": "image"}, "bad_item", []),
    ({"item_id": "not-an-id"}, "bad_item", []),
    ({"entry": {"idx": True}}, "bad_item", []),
    ({"entry": {"size": -1}}, "bad_item", []),
    # Final fix wave (A3): a `.git` at any depth is refused for every origin, so that a delivered
    # `.git/config` never reaches a folder git looks at; and a folder laid out as a repository.
    ({"paths": ["proj/.git/config", "proj/a.txt"]}, "denied", []),
    ({"via": "web", "paths": ["proj/sub/.git/hooks/pre-commit", "proj/a.txt"]}, "denied", []),
    ({"paths": ["proj/.GIT/config", "proj/a.txt"]}, "denied", []),
    ({"paths": ["proj/.Git", "proj/a.txt"]}, "denied", []),  # a `.git` file (a gitdir link)
    ({"paths": ["proj/.git./config", "proj/a.txt"]}, "denied", []),  # planned as `.git`
    ({"paths": ["proj/repo/HEAD", "proj/repo/objects/x", "proj/repo/refs/y"]}, "denied", []),
    pytest.param({"paths": ["proj/GIT~1/config", "proj/a.txt"]}, "denied", [],
                 marks=pytest.mark.skipif(sys.platform == "win32",
                                          reason="refused by its 8.3 shape off Windows")),
    ({"paths": ["proj/.github/ci.yml", "proj/.gitignore", "proj/git/x"]}, None,
         ["proj/.github/ci.yml", "proj/.gitignore", "proj/git/x"]),
    # M3 Task 0: a `.hg` is refused exactly as a `.git` is, for every origin, in the item and
    # in the target.
    ({"paths": ["proj/.hg/hgrc", "proj/a.txt"]}, "denied", []),
    ({"via": "web", "paths": ["proj/sub/.hg/hgrc", "proj/a.txt"]}, "denied", []),
    ({"paths": ["proj/.HG/hgrc", "proj/a.txt"]}, "denied", []),
    ({"paths": ["proj/.Hg", "proj/a.txt"]}, "denied", []),  # a `.hg` file
    ({"paths": ["proj/.hg./hgrc", "proj/a.txt"]}, "denied", []),  # planned as `.hg`
    ({"paths": [".hg/hgrc"]}, "denied", []),  # the item's own top level
    ({"sub": "proj/.hg", "paths": ["hgrc"]}, "denied", []),  # the target, through `sub`
    ({"sub": "proj/.HG/store", "paths": ["x"]}, "denied", []),
    ({"via": "connector", "paths": ["proj/.hg/hgrc", "proj/a.txt"]}, "denied", []),
    # These two guard the off-Windows short-name refusal (`deny.SHORT_NAME`, `protected`), not the
    # `.hg` rule: no rule off Windows can see which folder `HG~1` stands for. On Windows the alias
    # is resolved instead (test_safewrite: test_a_short_name_alias_of_an_hg_folder_is_refused).
    pytest.param({"paths": ["proj/HG~1/hgrc", "proj/a.txt"]}, "denied", [],
                 marks=pytest.mark.skipif(sys.platform == "win32",
                                          reason="refused by its 8.3 shape off Windows")),
    pytest.param({"sub": "proj/HG~1", "paths": ["hgrc"]}, "denied", [],
                 marks=pytest.mark.skipif(sys.platform == "win32",
                                          reason="refused by its 8.3 shape off Windows")),
    ({"paths": ["proj/.hgignore", "proj/.hgtags", "proj/hg/x"]}, None,
         ["proj/.hgignore", "proj/.hgtags", "proj/hg/x"]),
])
def test_hostile_server_suite(agent_home, home_policy, fake_api, fake_agent, case, code,
                              written):
    ssh = agent_home / ".ssh"
    ssh.mkdir()
    (ssh / "authorized_keys").write_bytes(SSH_KEYS)
    paths = case.get("paths", ["a.txt"])
    files = {p: f"contents of {p}".encode() for p in paths}
    served = None
    if case.get("short"):
        served = {i: data[:-1] for i, data in enumerate(files.values())}
    if case.get("long"):
        served = {i: data + b"!" for i, data in enumerate(files.values())}
    entries = None
    if "entry" in case:  # the first entry as `send` makes it, with these fields changed
        data = files[paths[0]]
        entries = [{"idx": 0, "path": paths[0], "type": "file", "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(), "mtime": None,
                    "mode_exec": False, **case["entry"]}]
    via = case.get("via", "cli")
    fake_api.send(files, root=case.get("root", "inbox"), sub=case.get("sub", ""),
                  via=fake_api.OMIT if via == OMITTED else via, mode=case.get("mode", "folder"),
                  kind=case.get("kind"), mtime=case.get("mtime"), entries=entries, served=served,
                  item_id=case.get("item_id"))
    fake_agent(home_policy).drain()

    (receipt,) = fake_api.receipts
    if code is None:
        assert receipt[0] == "complete"
    else:
        assert receipt[:2] == ("fail", code)
    inbox = agent_home / "Drop"
    assert _files_under(inbox) == sorted(written)
    if code is not None:
        assert list(inbox.iterdir()) == []  # not a folder either
    assert sorted(p.name for p in agent_home.iterdir()) == [".ssh", "Drop"]
    outside = [p for p in _files_under(agent_home)
               if not p.startswith(("Drop/", ".ssh/"))]
    assert outside == []
    assert not [p for p in agent_home.rglob(".drop-staging-*")]
    assert _files_under(ssh) == ["authorized_keys"]
    assert (ssh / "authorized_keys").read_bytes() == SSH_KEYS
    if code is None:
        assert {(inbox / rel).read_bytes() for rel in written} == set(files.values())
