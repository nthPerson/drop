import os
import sys
from pathlib import Path

import pytest
from agent_policy_helpers import policy_with_root

from drop.agent.policy import (
    AGENT_FILE,
    CONNECTOR_BLOCKED_SUFFIXES,
    AgentConfig,
    PolicyError,
    UnusablePath,
    check_target,
    connector_vet,
    connector_vet_head,
    default_config,
    expand_text,
    git_vet,
    load_policy,
    read_config,
    save_config,
)
from drop.common import deny
from drop.common.fsops import with_real_paths
from drop.common.names import plan_paths
from drop.common.safewrite import WriteRefused


def _config(agent_environ) -> Path:
    return Path(agent_environ["DROP_CONFIG_DIR"])


def _default_inbox() -> str:
    """The inbox `agent init` writes on this OS (`~/Downloads/Drop` on Windows, `~/Drop`
    elsewhere)."""
    return default_config(sys.platform, {}).roots["inbox"]


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create symlinks here")


# --- the brief's tests -------------------------------------------------------------------------


def test_init_writes_defaults_and_creates_folders(agent_cli, agent_home):
    r = agent_cli("agent", "init", "--json")
    assert r.code == 0 and r.out["created"] is True
    roots = agent_cli("agent", "roots", "--json").out["roots"]
    assert [(x["alias"], x["usable"]) for x in roots] == [("inbox", True), ("downloads", True)]


@pytest.mark.parametrize("rel", [".ssh/authorized_keys", ".bashrc", ".config/autostart/x.desktop",
    ".config/systemd/user/evil.service", ".claude/settings.json", ".vscode/tasks.json",
    ".git/config", ".local/bin/ls", ".config/drop/agent.toml"])
def test_builtin_deny_refuses_under_a_home_root(agent_home, rel):
    policy = policy_with_root("home", agent_home, platform="linux")  # every row on every OS
    with pytest.raises(WriteRefused) as e:
        check_target(policy)(agent_home, [rel])
    assert e.value.code == "denied"


def test_a_plain_file_in_the_inbox_is_fine(agent_home):
    inbox = agent_home / "Drop"
    assert check_target(policy_with_root("inbox", inbox))(inbox, ["a.txt"]) is None


def test_a_project_holding_tool_files_passes(agent_home):
    policy = policy_with_root("home", agent_home)
    rels = ["proj/.claude/hooks.json", "repo/.git/hooks/pre-commit", "repo/.git/config",
            "proj/CLAUDE.md"]
    assert check_target(policy)(agent_home, rels) is None


def test_config_cannot_unblock_the_builtin_list(agent_environ, agent_home):
    save_config(_config(agent_environ), {"inbox": "~", "home": "~"}, [], [])
    policy = load_policy(_config(agent_environ), environ=agent_environ)
    assert set(policy.roots) == {"inbox", "home"}
    with pytest.raises(WriteRefused) as e:
        check_target(policy)(policy.roots["home"].path, [".ssh/x"])
    assert e.value.code == "denied"


def test_machine_deny_paths(agent_environ, agent_home):
    save_config(_config(agent_environ), {"inbox": "~"}, ["~/LARK"], [])
    policy = load_policy(_config(agent_environ), environ=agent_environ)
    with pytest.raises(WriteRefused) as e:
        check_target(policy)(policy.roots["inbox"].path, ["LARK/x"])
    assert (e.value.code, e.value.detail) == ("denied", "protected")
    assert check_target(policy)(policy.roots["inbox"].path, ["LARKS/x"]) is None


def test_a_root_inside_a_denied_path_is_unusable(agent_cli, agent_environ, agent_home):
    (agent_home / ".ssh" / "keys").mkdir(parents=True)  # exists: only the deny rule refuses it
    assert agent_cli("agent", "init", "--json").code == 0
    r = agent_cli("agent", "roots", "add", "keys", "~/.ssh/keys", "--json")
    assert r.code == 5 and r.out["error"]["code"] == "denied"
    assert "allow-tool-files" not in str(r.out)
    save_config(_config(agent_environ), {"inbox": _default_inbox(), "keys": "~/.ssh/keys"}, [],
                [])  # the inbox init made, so only `keys` is unusable
    out = agent_cli("agent", "roots", "--json").out
    assert [(x["alias"], x["usable"]) for x in out["roots"]] == [("inbox", True), ("keys", False)]
    assert any("keys" in p for p in out["problems"])
    assert "keys" not in load_policy(_config(agent_environ), environ=agent_environ).roots


@pytest.mark.parametrize("rel,code", [("a.lnk", "blocked_type"), ("x/run.SH", "blocked_type"),
    ("repo/.git/HEAD", "denied"), ("x/.GIT/config", "denied"), ("notes.txt", None),
    ("photo.jpg", None)])
def test_connector_vet(tmp_path, rel, code):
    if code is None:
        assert connector_vet(tmp_path, [rel]) is None
        return
    with pytest.raises(WriteRefused) as e:
        connector_vet(tmp_path, [rel])
    # `denied` carries a fixed reason word, never a path (Task 4b); `blocked_type` the rel.
    assert (e.value.code, e.value.detail) == (code, "tool_name" if code == "denied" else rel)


@pytest.mark.parametrize("suffix", sorted(CONNECTOR_BLOCKED_SUFFIXES))
def test_every_blocked_suffix_is_refused(tmp_path, suffix):
    for rel in (f"a{suffix}", f"dir/b{suffix.upper()}", suffix):  # `.bat` alone is a .bat too
        with pytest.raises(WriteRefused) as e:
            connector_vet(tmp_path, [rel])
        assert (e.value.code, e.value.detail) == ("blocked_type", rel)


@pytest.mark.parametrize("rel", [".bat", ".hta", ".url", "a.EXE", "x.exe.", "x.exe ",
                                 "d/x.exe. . ", "x.msc", "x.appref-ms", "x.settingcontent-ms",
                                 "x.jnlp", "x.diagcab"])
def test_connector_takes_the_extension_as_windows_does(tmp_path, rel):
    with pytest.raises(WriteRefused) as e:
        connector_vet(tmp_path, [rel])
    assert (e.value.code, e.value.detail) == ("blocked_type", rel)


@pytest.mark.parametrize("rel", ["notes.txt", "archive.tar.gz", "README", "dir/no-dot",
                                 "photo.jpeg", "x.exe.txt"])
def test_connector_passes_inert_names(tmp_path, rel):
    assert connector_vet(tmp_path, [rel]) is None


@pytest.mark.parametrize("rel", ["proj/.vscode/tasks.json", "proj/.claude/settings.json",
                                 "a/b/CLAUDE.md", "x/.GIT/config", "p/.mcp.json", "p/.envrc"])
def test_connector_refuses_a_tool_name_at_any_depth(tmp_path, rel):
    with pytest.raises(WriteRefused) as e:
        connector_vet(tmp_path, [rel])
    assert (e.value.code, e.value.detail) == ("denied", "tool_name")


@pytest.mark.parametrize("rels", [
    ["proj/HEAD", "proj/objects/x", "proj/refs/x"],
    ["proj/HEAD", "proj/commondir"],
    ["a/b/head", "a/b/Commondir"],                       # at depth, names compared as tool names
    ["proj/HEAD", "proj/objects", "proj/refs"],           # empty folders: the vet is given them
    ["proj/HEAD", "proj/objects/pack/p", "proj/refs/heads"],
])
def test_connector_refuses_a_git_repository_layout_inside_the_item(tmp_path, rels):
    with pytest.raises(WriteRefused) as e:
        connector_vet(tmp_path, rels)
    assert (e.value.code, e.value.detail) == ("denied", "git_layout")


@pytest.mark.parametrize("rels", [
    ["proj/HEAD"],
    ["proj/objects/x", "proj/refs/x"],
    ["proj/HEAD", "proj/sub/objects/x", "proj/sub/refs/x"],  # the names in different folders
    ["HEAD", "objects/x", "refs/x"],  # the top level is `deny.check`'s, with the names there
])
def test_connector_passes_part_of_a_layout(tmp_path, rels):
    assert connector_vet(tmp_path, rels) is None


def test_the_writer_gives_the_vet_empty_folders(tmp_path):
    from drop.common.safewrite import write_item

    seen: list[list[str]] = []
    with pytest.raises(WriteRefused) as e:
        write_item(tmp_path, [], ["proj/HEAD", "proj/objects", "proj/refs"], lambda f, sink: None,
                   vet=lambda target, rels: (seen.append(rels), connector_vet(target, rels)))
    assert seen == [["proj/HEAD", "proj/objects", "proj/refs"]]
    assert (e.value.code, e.value.detail) == ("denied", "git_layout")
    assert list(tmp_path.iterdir()) == []  # refused before anything was created


def test_connector_judges_a_deep_file_by_its_suffix_only(tmp_path):
    with pytest.raises(WriteRefused) as e:
        connector_vet(tmp_path, ["proj/src/main.py"])
    assert (e.value.code, e.value.detail) == ("blocked_type", "proj/src/main.py")
    assert connector_vet(tmp_path, ["proj/notes/readme.md"]) is None


def test_the_writer_plans_names_without_trailing_dots_or_spaces():
    # `write_item` vets the planned names: `safe_segment` already drops what Windows drops.
    planned, _ = plan_paths(["x.exe.", "y.exe ", "d/z.bat. "])
    assert planned == ["x.exe", "y.exe", "d/z.bat"]


@pytest.mark.parametrize("head,blocked", [(b"MZ\x90\x00", True), (b"\x7fELF\x02", True),
    (b"#!/bin/sh", True), (b"%PDF-1.7", False), (b"\xcf\xfa\xed\xfe", True)])
def test_connector_vet_head(head, blocked):
    if not blocked:
        assert connector_vet_head("a.bin", head) is None
        return
    with pytest.raises(WriteRefused) as e:
        connector_vet_head("a.bin", head)
    assert (e.value.code, e.value.detail) == ("blocked_type", "a.bin")


@pytest.mark.parametrize("vet", [git_vet, connector_vet])
@pytest.mark.parametrize("rel", [".hg/hgrc", "proj/.hg/hgrc", "a/b/.HG/hgrc", "proj/.Hg",
                                 "x/.hg/requires"])
def test_git_vet_refuses_hg_at_any_depth(tmp_path, vet, rel):
    with pytest.raises(WriteRefused) as e:
        vet(tmp_path, [rel])
    assert (e.value.code, e.value.detail) == ("denied", "tool_name")


@pytest.mark.parametrize("vet", [git_vet, connector_vet])
def test_git_vet_refuses_a_target_inside_hg(tmp_path, vet, monkeypatch):
    for target in (tmp_path / "proj" / ".hg", tmp_path / "proj" / ".HG" / "store"):
        with pytest.raises(WriteRefused) as e:
            vet(target, ["hgrc"])
        assert (e.value.code, e.value.detail) == ("denied", "tool_folder")
    # An 8.3 alias of an existing .hg (Windows resolves `HG~1`): a folder whose real path the
    # patched realpath reports as the .hg stands in, as test_safewrite's short-name test does.
    (tmp_path / "proj" / ".hg").mkdir(parents=True)
    (tmp_path / "proj" / "HgAlias").mkdir()
    real_realpath = os.path.realpath

    def realpath(path, *args, **kwargs):
        if os.fspath(path).endswith("HgAlias"):
            return str(tmp_path / "proj" / ".hg")
        return real_realpath(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", realpath)
    with pytest.raises(WriteRefused) as e:
        vet(tmp_path / "proj" / "HgAlias", ["hgrc"])
    assert (e.value.code, e.value.detail) == ("denied", "tool_folder")


@pytest.mark.parametrize("vet", [git_vet, connector_vet])
def test_hg_lookalikes_pass(tmp_path, vet):
    assert vet(tmp_path / "proj", ["a/.hgignore", "a/.hgtags", "a/hg/x.txt"]) is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows folders")
def test_windows_startup_and_sendto_are_denied(agent_home, agent_environ, policy_files):
    policy = load_policy(policy_files.config, environ=agent_environ)
    windows = Path(agent_environ["APPDATA"]) / "Microsoft" / "Windows"
    for target in (windows / "Start Menu" / "Programs" / "Startup", windows / "SendTo"):
        with pytest.raises(WriteRefused) as e:
            check_target(policy)(target, ["x.lnk"])
        assert (e.value.code, e.value.detail) == ("denied", "protected")


def test_without_agent_toml_commands_say_how_to_start(agent_cli):
    r = agent_cli("agent", "roots", "--json")
    assert r.code == 3 and r.out["error"]["code"] == "agent_not_configured"
    assert "drop agent init" in r.out["error"]["hint"]


def test_policy_deny_starts_with_the_shared_list(agent_home, agent_environ):
    config = _config(agent_environ)
    save_config(config, {"inbox": "~"}, ["~/LARK"], [])
    policy = load_policy(config, environ=agent_environ)
    # Each path is followed by where it really is when that differs (an 8.3 name on Windows CI).
    shared = tuple(with_real_paths(deny.builtin_paths(
        platform=sys.platform, home=agent_home, environ=agent_environ, config_dir=config)))
    assert policy.deny[:len(shared)] == shared
    assert agent_home / "LARK" in policy.deny[len(shared):]
    assert policy.home == agent_home
    # There is no key that takes a path off the list: an unknown one is refused.
    (config / AGENT_FILE).write_text('[roots]\ninbox = "~"\n\n[allow]\npaths = ["~/.ssh"]\n',
                                     encoding="utf-8")
    with pytest.raises(PolicyError) as e:
        load_policy(config, environ=agent_environ)
    assert e.value.code == "bad_agent_config"


# --- the file ----------------------------------------------------------------------------------


def test_save_config_writes_the_fixed_shape(tmp_path):
    save_config(tmp_path, {"inbox": "~/Drop", "downloads": "~/Downloads"},
                ["~/src/private-checkout"], [])
    assert (tmp_path / AGENT_FILE).read_text(encoding="utf-8") == (
        "# Drop agent: the folders this machine accepts. Drop can read this file, never change "
        "it.\n"
        "# Edit with `drop agent roots|deny|alias`, then restart the agent.\n"
        "\n"
        "[roots]\n"
        'inbox = "~/Drop"\n'
        'downloads = "~/Downloads"\n'
        "\n"
        "[deny]\n"
        'paths = ["~/src/private-checkout"]\n'
        "\n"
        "[machine]\n"
        "aliases = []\n")
    if os.name == "posix":
        assert (tmp_path / AGENT_FILE).stat().st_mode & 0o777 == 0o600


def test_paths_with_backslashes_and_quotes_survive_a_round_trip(tmp_path):
    roots, denied = {"inbox": 'C:\\Users\\o "x"\\Drop'}, ['~/a\\b "c"']
    save_config(tmp_path, roots, denied, ["mf-pc-wsl"])
    assert read_config(tmp_path) == AgentConfig(roots=roots, deny=denied, aliases=["mf-pc-wsl"])


def test_defaults_per_platform():
    assert default_config("linux", {}).roots == {"inbox": "~/Drop", "downloads": "~/Downloads"}
    assert default_config("win32", {}).roots == {"inbox": "~/Downloads/Drop",
                                                 "downloads": "~/Downloads"}


@pytest.mark.parametrize("text", [
    "[roots\n",                                    # not TOML
    '[roots]\ninbox = 3\n',                        # not a string
    '[roots]\nNotify = "~"\n',                     # not a root alias
    '[roots]\nnotify = "~"\n',                     # never a root alias
    '[deny]\npaths = "~/x"\n',                     # not a list
    '[machine]\naliases = ["Not A Name"]\n',       # not a machine name
    '[roots]\ninbox = "~/a\\u0007b"\n',            # a control character
    'extra = 1\n',                                 # an unknown key
])
def test_a_damaged_file_is_bad_agent_config(tmp_path, text):
    (tmp_path / AGENT_FILE).write_text(text, encoding="utf-8")
    with pytest.raises(PolicyError) as e:
        load_policy(tmp_path, environ={}, home=tmp_path)
    assert e.value.code == "bad_agent_config"


def test_damaged_file_through_the_cli(agent_cli, agent_environ):
    _config(agent_environ).mkdir()
    (_config(agent_environ) / AGENT_FILE).write_text("[roots\n", encoding="utf-8")
    r = agent_cli("agent", "roots", "--json")
    assert r.code == 3 and r.out["error"]["code"] == "bad_agent_config"
    assert "drop agent init --force" in r.out["error"]["hint"]
    # The hint says what --force costs.
    assert "every root, denied path and alias" in r.out["error"]["hint"]


def test_variables_and_tilde_are_expanded_from_the_given_environ(tmp_path, agent_home):
    (agent_home / "box").mkdir()
    save_config(tmp_path / "cfg", {"inbox": "$BOXES/box", "home": "~"}, [], [])
    policy = load_policy(tmp_path / "cfg", environ={"BOXES": str(agent_home)}, platform="linux",
                         home=agent_home)
    assert policy.roots["inbox"].path == (agent_home / "box").resolve()
    assert policy.roots["home"].path == agent_home.resolve()


@pytest.mark.parametrize("entry", ["$DROP_TEST_UNSET/secret", "${DROP_TEST_UNSET}",
                                   "relative/secret", "~someone/secret"])
def test_a_deny_entry_that_is_not_an_absolute_path_fails_closed(tmp_path, agent_home, entry):
    save_config(tmp_path / "cfg", {"inbox": "~"}, ["~/fine", entry], [])
    with pytest.raises(PolicyError) as e:
        load_policy(tmp_path / "cfg", environ={}, home=agent_home)
    assert e.value.code == "bad_agent_config" and entry in e.value.detail


def test_a_root_that_is_not_an_absolute_path_is_a_problem(tmp_path, agent_home, monkeypatch):
    (agent_home / "$DROP_TEST_UNSET").mkdir()  # a literal folder of that name exists
    (agent_home / "rel").mkdir()
    monkeypatch.chdir(agent_home)
    save_config(tmp_path / "cfg", {"inbox": "~", "box": "~/$DROP_TEST_UNSET", "rel": "rel"},
                [], [])
    policy = load_policy(tmp_path / "cfg", environ={}, home=agent_home)
    assert list(policy.roots) == ["inbox"]
    assert "box" in policy.problems[0] and "DROP_TEST_UNSET" in policy.problems[0]
    assert "rel" in policy.problems[1] and "absolute" in policy.problems[1]


def test_percent_variables_expand_on_windows_only():
    environ = {"AppData": "C:\\Users\\o\\AppData\\Roaming"}
    home = Path("/h")
    assert expand_text("%APPDATA%\\Drop", home=home, environ=environ, platform="win32") == (
        "C:\\Users\\o\\AppData\\Roaming\\Drop")  # names compare ignoring case there
    assert expand_text("/srv/%APPDATA%", home=home, environ=environ, platform="linux") == (
        "/srv/%APPDATA%")
    with pytest.raises(UnusablePath) as e:
        expand_text("%NOPE%\\x", home=home, environ=environ, platform="win32")
    assert e.value.variable == "NOPE"


def test_missing_and_file_roots_are_problems(tmp_path, agent_home):
    (agent_home / "file").write_text("x", encoding="utf-8")
    save_config(tmp_path / "cfg", {"inbox": "~/gone", "downloads": "~/file"}, [], [])
    policy = load_policy(tmp_path / "cfg", environ={}, home=agent_home)
    assert policy.roots == {}
    assert len(policy.problems) == 2
    assert "inbox" in policy.problems[0] and "does not exist" in policy.problems[0]
    assert "downloads" in policy.problems[1] and "not a folder" in policy.problems[1]


def test_a_config_without_inbox_names_the_problem(tmp_path, agent_home):
    save_config(tmp_path / "cfg", {"downloads": "~"}, [], [])
    policy = load_policy(tmp_path / "cfg", environ={}, home=agent_home)
    assert list(policy.roots) == ["downloads"]
    assert any("inbox" in p for p in policy.problems)


# --- the commands ------------------------------------------------------------------------------


def test_init_does_not_overwrite_without_force(agent_cli, agent_environ):
    assert agent_cli("agent", "init", "--json").code == 0
    save_config(_config(agent_environ), {"inbox": "~/Drop"}, ["~/x"], [])
    r = agent_cli("agent", "init", "--json")
    assert r.code == 0 and r.out["created"] is False
    assert "~/x" in (_config(agent_environ) / AGENT_FILE).read_text(encoding="utf-8")
    r = agent_cli("agent", "init", "--force", "--json")
    assert r.code == 0 and r.out["created"] is True
    assert r.out["config"] == str(_config(agent_environ) / AGENT_FILE)
    assert "~/x" not in (_config(agent_environ) / AGENT_FILE).read_text(encoding="utf-8")


def test_roots_add_replace_and_remove(agent_cli, agent_home):
    agent_cli("agent", "init", "--json")
    (agent_home / "work").mkdir()
    (agent_home / "other").mkdir()
    r = agent_cli("agent", "roots", "add", "work", "~/work", "--json")
    assert r.code == 0, r
    assert r.out["root"] == {"alias": "work", "configured": "~/work",
                             "path": str((agent_home / "work").resolve()), "usable": True}
    assert agent_cli("agent", "roots", "add", "work", "~/other", "--json").code == 0
    roots = agent_cli("agent", "roots", "--json").out["roots"]
    assert [(x["alias"], x["configured"]) for x in roots] == [
        ("inbox", _default_inbox()), ("downloads", "~/Downloads"), ("work", "~/other")]
    assert agent_cli("agent", "roots", "remove", "work", "--json").code == 0
    assert [x["alias"] for x in agent_cli("agent", "roots", "--json").out["roots"]] == [
        "inbox", "downloads"]


def test_roots_add_stores_a_relative_path_as_an_absolute_one(agent_cli, agent_home,
                                                             monkeypatch):
    agent_cli("agent", "init", "--json")
    (agent_home / "rel").mkdir()
    monkeypatch.chdir(agent_home)
    r = agent_cli("agent", "roots", "add", "rel", "rel", "--json")
    assert r.code == 0 and r.out["root"]["configured"] == str(agent_home / "rel")


@pytest.mark.parametrize("argv,code,exit_code", [
    (("roots", "add", "Work", "~"), "bad_alias", 1),
    (("roots", "add", "notify", "~"), "bad_alias", 1),
    (("roots", "add", "work", "~/missing"), "not_a_directory", 1),
    (("roots", "remove", "nothing"), "not_found", 2),
    (("roots", "remove", "inbox"), "inbox_required", 5),
    (("deny", "remove", "~/never-added"), "not_found", 2),
    (("alias", "add", "Not_A_Name"), "bad_alias", 1),
    (("alias", "remove", "absent"), "not_found", 2),
])
def test_command_refusals(agent_cli, argv, code, exit_code):
    agent_cli("agent", "init", "--json")
    r = agent_cli("agent", *argv, "--json")
    assert (r.code, r.out["error"]["code"]) == (exit_code, code)


def test_roots_add_refuses_a_tool_folder_in_plain_words(agent_cli, agent_home):
    agent_cli("agent", "init", "--json")
    (agent_home / "proj" / ".git").mkdir(parents=True)
    r = agent_cli("agent", "roots", "add", "proj", "~/proj/.git", "--json")
    assert r.code == 5 and r.out["error"]["code"] == "denied"
    assert "tool" in r.out["error"]["message"]
    (agent_home / ".ssh").mkdir()
    protected = agent_cli("agent", "roots", "add", "keys", "~/.ssh", "--json")
    assert protected.out["error"]["message"] != r.out["error"]["message"]


def test_roots_add_refuses_a_link_into_a_denied_path(agent_cli, agent_home):
    agent_cli("agent", "init", "--json")
    (agent_home / ".ssh").mkdir()
    _symlink_or_skip(agent_home / "innocent", agent_home / ".ssh")
    r = agent_cli("agent", "roots", "add", "innocent", "~/innocent", "--json")
    assert r.code == 5 and r.out["error"]["code"] == "denied"


def test_roots_add_refuses_a_path_inside_a_machine_denied_one(agent_cli, agent_home):
    agent_cli("agent", "init", "--json")
    (agent_home / "LARK" / "sub").mkdir(parents=True)
    assert agent_cli("agent", "deny", "add", "~/LARK", "--json").code == 0
    r = agent_cli("agent", "roots", "add", "lark", "~/LARK/sub", "--json")
    assert r.code == 5 and r.out["error"]["code"] == "denied"


def test_deny_add_stores_the_absolute_path_and_remove_matches_any_spelling(agent_cli,
                                                                           agent_environ,
                                                                           agent_home):
    agent_cli("agent", "init", "--json")
    lark = str(agent_home / "LARK")
    assert agent_cli("agent", "deny", "add", "~/LARK", "--json").out["deny"] == [lark]
    assert agent_cli("agent", "deny", "add", lark, "--json").out["deny"] == [lark]
    assert agent_cli("agent", "deny", "remove", "~/LARK", "--json").out["deny"] == []
    # An entry written by hand as `~/LARK` is removed by its absolute spelling too.
    save_config(_config(agent_environ), {"inbox": "~/Drop"}, ["~/LARK", "~/keep"], [])
    assert agent_cli("agent", "deny", "remove", lark, "--json").out["deny"] == ["~/keep"]


@pytest.mark.parametrize("argv", [("deny", "add", "$DROP_TEST_UNSET/secret"),
                                  ("roots", "add", "box", "~/$DROP_TEST_UNSET")])
def test_an_unset_variable_is_refused_by_the_commands(agent_cli, agent_home, argv):
    agent_cli("agent", "init", "--json")
    (agent_home / "$DROP_TEST_UNSET").mkdir()  # the literal folder must not be taken instead
    r = agent_cli("agent", *argv, "--json")
    assert (r.code, r.out["error"]["code"]) == (1, "variable_not_set")
    assert "DROP_TEST_UNSET" in r.out["error"]["message"] and "not set" in r.out["error"]["message"]


def test_alias_add_and_remove(agent_cli, agent_environ):
    agent_cli("agent", "init", "--json")
    assert agent_cli("agent", "alias", "add", "mf-pc-wsl", "--json").out["aliases"] == [
        "mf-pc-wsl"]
    assert load_policy(_config(agent_environ), environ=agent_environ).aliases == ("mf-pc-wsl",)
    assert agent_cli("agent", "alias", "remove", "mf-pc-wsl", "--json").out["aliases"] == []


def test_human_output_lists_roots_and_problems(agent_cli, agent_environ):
    agent_cli("agent", "init", "--json")
    save_config(_config(agent_environ), {"inbox": "~/Drop", "gone": "~/gone"}, [], [])
    r = agent_cli("agent", "roots")
    assert r.code == 0
    assert "inbox" in r.out and "gone" in r.out and "not usable" in r.out


@pytest.mark.parametrize("folder", ["$HOME", "%APPDATA%", "${HOME}"])
def test_a_name_that_would_read_as_a_variable_is_not_stored(agent_cli, agent_environ, agent_home,
                                                           monkeypatch, folder):
    agent_cli("agent", "init", "--json")
    odd = agent_home / folder
    (odd / "sub").mkdir(parents=True)
    before = (_config(agent_environ) / AGENT_FILE).read_bytes()
    agent_environ["ODD"] = str(odd)  # a variable whose value holds the odd name
    monkeypatch.chdir(odd)  # and a relative path below it
    for argv in (("deny", "add", "$ODD"), ("deny", "add", "sub"), ("roots", "add", "odd", "sub")):
        r = agent_cli("agent", *argv, "--json")
        assert (r.code, r.out["error"]["code"]) == (1, "ambiguous_path"), argv
        assert "variable" in r.out["error"]["message"]
    assert (_config(agent_environ) / AGENT_FILE).read_bytes() == before


def test_an_ordinary_path_round_trips(agent_cli, agent_environ, agent_home, monkeypatch):
    agent_cli("agent", "init", "--json")
    (agent_home / "plain" / "sub").mkdir(parents=True)
    monkeypatch.chdir(agent_home / "plain")
    assert agent_cli("agent", "deny", "add", "sub", "--json").code == 0
    assert agent_cli("agent", "roots", "add", "plain", ".", "--json").code == 0
    policy = load_policy(_config(agent_environ), environ=agent_environ)
    assert agent_home / "plain" / "sub" in policy.deny
    assert policy.roots["plain"].path == (agent_home / "plain").resolve()


@pytest.mark.parametrize("argv", [("deny", "add", "~/bad\udcff"),
                                  ("roots", "add", "bad", "~/bad\udcff")])
def test_a_path_that_is_not_utf8_is_bad_path(agent_cli, agent_environ, argv):
    # A non-UTF-8 name reaches Python on Linux as surrogate escapes such as U+DCFF.
    agent_cli("agent", "init", "--json")
    before = (_config(agent_environ) / AGENT_FILE).read_bytes()
    r = agent_cli("agent", *argv, "--json")
    assert (r.code, r.out["error"]["code"]) == (1, "bad_path")
    assert (_config(agent_environ) / AGENT_FILE).read_bytes() == before


# --- deny-list round 3, Minor 1: a root spelled with a Windows short name ----------------------


def test_a_root_with_a_short_name_is_unusable_off_windows(tmp_path, agent_home):
    (agent_home / "PROGRA~1").mkdir()
    (agent_home / "Programs").mkdir()
    save_config(tmp_path / "cfg", {"inbox": "~/Programs", "short": "~/PROGRA~1"}, [], [])
    policy = load_policy(tmp_path / "cfg", environ={}, platform="linux", home=agent_home)
    assert list(policy.roots) == ["inbox"]
    (problem,) = policy.problems
    assert "short" in problem and "short name" in problem and "long name" in problem
    on_windows = load_policy(tmp_path / "cfg", environ={}, platform="win32", home=agent_home)
    assert "short" in on_windows.roots
