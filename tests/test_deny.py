import os
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from drop.common import deny
from drop.common.safewrite import WriteRefused

WIN_HOME = PureWindowsPath(r"C:\Users\o")
WIN_ENV = {"APPDATA": r"C:\Users\o\AppData\Roaming", "PROGRAMDATA": r"C:\ProgramData",
           "OneDrive": r"C:\Users\o\OneDrive"}
LINUX_HOME = PurePosixPath("/home/o")


def windows_paths(environ=None):
    return deny.builtin_paths(platform="win32", home=WIN_HOME,
                              environ=WIN_ENV if environ is None else environ,
                              config_dir=PureWindowsPath(r"C:\Users\o\AppData\Roaming\Drop"))


def linux_paths(environ=None):
    return deny.builtin_paths(platform="linux", home=LINUX_HOME, environ=environ or {},
                              config_dir=PurePosixPath("/home/o/.config/drop"))


def covered(path, denied):
    return any(path == d or path.is_relative_to(d) for d in denied)


def refused(target, rels, denied=(), **kw):
    with pytest.raises(WriteRefused) as e:
        deny.check(target, rels, denied, **kw)
    return e.value


@pytest.mark.parametrize("rel,denied", [
    ("CLAUDE.md", True), (".claude/settings.json", True), (".MCP.json", True),
    (".vscode/tasks.json", True), (".envrc", True), (".git/config", True),
    ("proj/CLAUDE.md", False), ("proj/.claude/settings.json", False), ("proj/.MCP.json", False),
    ("repo/.git/hooks/pre-commit", False), ("claude-notes.md", False), (".github/x", False),
])
def test_tool_names_are_refused_only_at_the_top(tmp_path, rel, denied):
    if denied:
        e = refused(tmp_path, ["a.txt", rel])
        assert (e.code, e.detail) == ("denied", "tool_name")
    else:
        deny.check(tmp_path, ["a.txt", rel], ())


@pytest.mark.parametrize("allow", [False, True])
@pytest.mark.parametrize("sub", [".claude", "proj/.vscode", "repo/.git/hooks"])
def test_a_tool_folder_as_destination_is_refused(tmp_path, sub, allow):
    e = refused(tmp_path.joinpath(*sub.split("/")), ["a.txt"], allow_tool_files=allow)
    assert (e.code, e.detail) == ("denied", "tool_folder")


def test_allow_tool_files_lifts_the_top_level_half(tmp_path):
    deny.check(tmp_path, ["CLAUDE.md", ".vscode/tasks.json"], (), allow_tool_files=True)


def test_allow_tool_files_never_lifts_protected_paths(tmp_path):
    home = tmp_path / "home"
    denied = [home / ".ssh"]
    e = refused(home, [".ssh/authorized_keys"], denied, allow_tool_files=True)
    assert (e.code, e.detail) == ("denied", "protected")
    e = refused(home / ".ssh", ["authorized_keys"], denied, allow_tool_files=True)
    assert (e.code, e.detail) == ("denied", "protected")


def test_a_protected_file_is_refused_and_its_neighbours_pass(tmp_path):
    denied = [tmp_path / ".bashrc"]
    assert refused(tmp_path, [".BASHRC"], denied).code == "denied"
    deny.check(tmp_path, [".bashrc.bak", "notes/.bashrc"], denied)


def test_windows_deny_list_on_any_os():
    paths = windows_paths()
    assert PureWindowsPath(r"C:\Users\o\AppData\Roaming\Microsoft\Windows\Start Menu") in paths
    assert PureWindowsPath(r"C:\Users\o\OneDrive\Documents\PowerShell") in paths


LINUX_SPEC = [  # spec §6, one row per entry, as a path that must be refused
    ("startup", "/home/o/.config/autostart/evil.desktop"),
    ("~/.ssh", "/home/o/.ssh/authorized_keys"),
    ("shell profile", "/home/o/.bashrc"),
    ("shell profile", "/home/o/.profile"),
    ("shell profile", "/home/o/.zshrc"),
    ("~/.config/autostart", "/home/o/.config/autostart"),
    ("systemd user", "/home/o/.config/systemd/user/evil.service"),
    ("systemd user", "/home/o/.local/share/systemd/user/evil.service"),
    (".claude", "/home/o/.claude/settings.json"),
    ("PowerShell profile", "/home/o/.config/powershell/Microsoft.PowerShell_profile.ps1"),
]
WINDOWS_SPEC = [
    ("startup", r"C:\Users\o\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\x.lnk"),
    ("Start Menu", r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs\Startup\x.lnk"),
    ("SendTo", r"C:\Users\o\AppData\Roaming\Microsoft\Windows\SendTo\x.lnk"),
    ("~/.ssh", r"C:\Users\o\.ssh\authorized_keys"),
    (".claude", r"C:\Users\o\.claude\settings.json"),
    ("PowerShell profile", r"C:\Users\o\Documents\WindowsPowerShell\profile.ps1"),
    ("PowerShell profile", r"C:\Users\o\Documents\PowerShell\profile.ps1"),
    ("PowerShell profile", r"C:\Users\o\OneDrive\Documents\PowerShell\profile.ps1"),
]


@pytest.mark.parametrize("platform,entry,path",
                         [("linux", e, p) for e, p in LINUX_SPEC]
                         + [("win32", e, p) for e, p in WINDOWS_SPEC])
def test_the_spec_list_is_covered(platform, entry, path):
    if platform == "win32":
        assert covered(PureWindowsPath(path), windows_paths()), entry
    else:
        assert covered(PurePosixPath(path), linux_paths()), entry


def test_the_config_folder_is_denied_on_every_platform():
    assert covered(PurePosixPath("/home/o/.config/drop/agent.toml"), linux_paths())
    assert covered(PureWindowsPath(r"C:\Users\o\AppData\Roaming\Drop\token"), windows_paths())


def test_absent_windows_variables_add_nothing():
    paths = windows_paths(environ={})
    assert all(p.is_absolute() for p in paths)
    assert not any("start menu" in str(p).lower() for p in paths)
    assert not any("sendto" in str(p).lower() for p in paths)
    assert windows_paths(environ={"APPDATA": "", "PROGRAMDATA": "", "OneDrive": ""}) == paths


def test_windows_variables_are_found_whatever_their_case():
    upper = {k.upper(): v for k, v in WIN_ENV.items()}
    assert windows_paths(environ=upper) == windows_paths()


# --- fix round 1 ----------------------------------------------------------------------------


def test_more_shell_start_up_files_are_protected_on_linux():
    for name in (".bash_aliases", ".zlogout"):
        assert covered(LINUX_HOME / name, linux_paths()), name


@pytest.mark.parametrize("name", [".bashrc", ".bash_profile", ".bash_login", ".bash_logout",
                                  ".bash_aliases", ".profile", ".zshrc", ".zshenv",
                                  ".zprofile", ".zlogin", ".zlogout"])
def test_bash_and_zsh_start_up_files_are_protected_on_windows(name):
    assert covered(WIN_HOME / name, windows_paths()), name


@pytest.mark.parametrize("rel", [".anything", ".unlisted/x", ".Profile.d/y"])
def test_a_dot_name_straight_into_home_is_refused(tmp_path, rel):
    e = refused(tmp_path, ["a.txt", rel], homes=[tmp_path], allow_tool_files=True)
    assert (e.code, e.detail) == ("denied", "home_dotfile")


def test_dot_names_below_home_or_inside_an_item_pass(tmp_path):
    deny.check(tmp_path, ["notes/.hidden", "a.txt"], (), homes=[tmp_path])
    deny.check(tmp_path / "Downloads", [".hidden"], (), homes=[tmp_path])


@pytest.mark.parametrize("rels,existing", [
    (["HEAD", "objects/ab/cd", "refs/heads/main"], ()),
    (["head", "OBJECTS/ab/cd", "Refs/heads/main"], ()),
    (["refs/heads/main"], ("HEAD", "objects")),
    (["HEAD"], ("objects", "refs")),
])
def test_a_bare_repository_layout_is_refused(tmp_path, rels, existing):
    e = refused(tmp_path, rels, existing=existing)
    assert (e.code, e.detail) == ("denied", "git_layout")
    deny.check(tmp_path, rels, (), existing=existing, allow_tool_files=True)


@pytest.mark.parametrize("rels,existing", [
    (["HEAD", "objects/x"], ()),                     # two of the three
    (["notes.txt"], ("HEAD", "objects", "refs")),    # the item adds none of them
    (["repo/HEAD", "repo/objects/x", "repo/refs/y"], ()),  # inside a folder item
])
def test_part_of_a_repository_layout_passes(tmp_path, rels, existing):
    deny.check(tmp_path, rels, (), existing=existing)


def test_protected_paths_match_as_tool_names_do(tmp_path):
    # NTFS takes the dotless i for an i; and the denied path may come in NFD.
    assert refused(tmp_path, ["b\u0131n/x"], [tmp_path / "bin"]).detail == "protected"
    assert refused(tmp_path, ["caf\u00e9/x"], [tmp_path / "cafe\u0301"]).detail == "protected"


def test_xdg_and_zdotdir_folders_are_protected_too():
    env = {"XDG_CONFIG_HOME": "/x/cfg", "XDG_DATA_HOME": "/x/data", "ZDOTDIR": "/x/zsh"}
    paths = linux_paths(env)
    for path in ("/x/cfg/autostart/a.desktop", "/x/cfg/systemd/user/s.service",
                 "/x/cfg/drop/token", "/x/cfg/git/config", "/x/cfg/fish/config.fish",
                 "/x/cfg/environment.d/e.conf", "/x/cfg/powershell/p.ps1",
                 "/x/data/systemd/user/s.service", "/x/data/applications/a.desktop",
                 "/x/zsh/.zshrc", "/x/zsh/.zshenv", "/x/zsh/.zprofile", "/x/zsh/.zlogin",
                 "/x/zsh/.zlogout",
                 "/home/o/.config/autostart/a.desktop", "/home/o/.zshrc"):
        assert covered(PurePosixPath(path), paths), path


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX variables, made absolute natively")
def test_relative_xdg_values_are_made_absolute():
    paths = deny.builtin_paths(platform="linux", home=Path("/home/o"),
                               environ={"XDG_CONFIG_HOME": "cfg"},
                               config_dir=Path("/home/o/.config/drop"))
    assert covered(Path(os.path.abspath("cfg")) / "autostart", paths)


def test_a_relative_home_or_config_folder_is_made_absolute():
    paths = deny.builtin_paths(platform=sys.platform, home=Path("rel-home"), environ={},
                               config_dir=Path("rel-cfg"))
    assert Path(os.path.abspath("rel-cfg")) in paths
    assert Path(os.path.abspath("rel-home")) / ".ssh" in paths
    assert all(p.is_absolute() for p in paths)


WT = PurePosixPath("/r/.claude/worktrees/wt")


@pytest.mark.parametrize("base,root", [
    ("/r/.claude/worktrees/wt", WT),
    ("/r/.claude/worktrees/wt/src/deep", WT),
    ("/r/.Claude/WORKTREES/wt", PurePosixPath("/r/.Claude/WORKTREES/wt")),
    ("/r/.claude/worktrees/a/.claude/worktrees/b", PurePosixPath("/r/.claude/worktrees/a/.claude/worktrees/b")),
    ("/r/.claude/worktrees", None),
    ("/r/.claude", None),
    ("/r/.claude/commands/x", None),
])
def test_worktree_root_is_the_last_claude_worktrees_name_run(base, root):
    assert deny.worktree_root(PurePosixPath(base)) == root


def test_a_worktree_is_a_destination_like_any_checkout(tmp_path):
    wt = tmp_path / ".claude" / "worktrees" / "wt"
    deny.check(wt, ["a.txt", "proj/CLAUDE.md"], (), worktree=wt)
    deny.check(wt / "src", ["a.txt"], (), worktree=wt)


@pytest.mark.parametrize("below", [".claude/commands", ".vscode", ".git", ".claude/worktrees/x",
                                   "src/.claude"])
def test_tool_folders_inside_a_worktree_are_refused(tmp_path, below):
    wt = tmp_path / ".claude" / "worktrees" / "wt"
    target = wt.joinpath(*below.split("/"))
    e = refused(target, ["a.txt"], worktree=wt, allow_tool_files=True)
    assert e.detail == "tool_folder"


def test_the_top_level_half_still_applies_in_a_worktree(tmp_path):
    wt = tmp_path / ".claude" / "worktrees" / "wt"
    assert refused(wt, ["CLAUDE.md"], worktree=wt).detail == "tool_name"


@pytest.mark.parametrize("target", [".claude", ".claude/worktrees", ".claude/commands",
                                    ".claude/skills/s", ".claude/worktrees/wt"])
def test_claude_folders_without_the_exemption_are_refused(tmp_path, target):
    assert refused(tmp_path.joinpath(*target.split("/")), ["a.txt"]).detail == "tool_folder"


def test_a_tool_folder_in_the_real_target_is_refused(tmp_path):
    e = refused(tmp_path / "STARTU~1", ["a.txt"], real_target=tmp_path / ".vscode")
    assert e.detail == "tool_folder"
    e = refused(tmp_path / "STARTU~1", ["a.txt"], [tmp_path / "Startup"],
                real_target=tmp_path / "Startup")
    assert e.detail == "protected"


# --- fix round 2: a repository through commondir --------------------------------------------


@pytest.mark.parametrize("rels,existing", [
    (["HEAD", "commondir", "x/objects/ab", "x/refs/heads/main", "x/config"], ()),
    (["Commondir"], ("HEAD",)),
    (["head"], ("commondir",)),
])
def test_a_commondir_repository_layout_is_refused(tmp_path, rels, existing):
    e = refused(tmp_path, rels, existing=existing)
    assert (e.code, e.detail) == ("denied", "git_layout")
    deny.check(tmp_path, rels, (), existing=existing, allow_tool_files=True)


@pytest.mark.parametrize("rels,existing", [
    (["commondir"], ()),                          # into an empty folder
    (["notes.txt"], ("HEAD", "commondir")),       # the item adds neither
    (["repo/HEAD", "repo/commondir"], ()),        # inside a folder item
])
def test_part_of_a_commondir_layout_passes(tmp_path, rels, existing):
    deny.check(tmp_path, rels, (), existing=existing)


class _Recording(dict):
    """A mapping that records every variable name looked up in it."""

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.read: set[str] = set()

    def get(self, key, default=None):
        self.read.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.read.add(key)
        return super().__getitem__(key)

    def __contains__(self, key):
        self.read.add(key)
        return super().__contains__(key)

    def items(self):
        raise AssertionError("builtin_paths reads every variable on Linux")

    keys = values = __iter__ = items


def test_builtin_paths_on_linux_reads_only_the_variables_it_names():
    # The systemd unit carries exactly these (drop.agent.service), so the agent's deny list
    # matches the one a terminal sees: a variable read here and not named there would differ.
    environ = _Recording({"XDG_CONFIG_HOME": "/x/c", "XDG_DATA_HOME": "/x/d", "ZDOTDIR": "/x/z"})
    deny.builtin_paths(platform="linux", home=LINUX_HOME, environ=environ,
                       config_dir=PurePosixPath("/home/o/.config/drop"))
    names = {name for name, _ in deny.POSIX_VARIABLES}
    assert environ.read and environ.read <= names
    assert {"XDG_CONFIG_HOME", "XDG_DATA_HOME", "ZDOTDIR"} <= names
