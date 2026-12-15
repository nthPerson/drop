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
    kw.setdefault("root", target)  # these tests write straight into the root unless they say
    with pytest.raises(WriteRefused) as e:
        deny.check(target, rels, denied, **kw)
    return e.value


def allowed(target, rels, denied=(), **kw):
    kw.setdefault("root", target)
    deny.check(target, rels, denied, **kw)


@pytest.mark.parametrize("rel,denied", [
    ("CLAUDE.md", True), (".claude/settings.json", True), (".MCP.json", True),
    (".vscode/tasks.json", True), (".envrc", True), (".git/config", True),
    ("proj/CLAUDE.md", False), ("proj/.claude/settings.json", False), ("proj/.MCP.json", False),
    ("repo/.git/hooks/pre-commit", False), ("claude-notes.md", False), (".github/x", False),
    (".hg/hgrc", True), (".HG/hgrc", True), ("repo/.hg/hgrc", False), (".hgignore", False),
])
def test_tool_names_are_refused_only_at_the_top(tmp_path, rel, denied):
    if denied:
        e = refused(tmp_path, ["a.txt", rel])
        assert (e.code, e.detail) == ("denied", "tool_name")
    else:
        allowed(tmp_path, ["a.txt", rel], ())


@pytest.mark.parametrize("allow", [False, True])
@pytest.mark.parametrize("sub", [".claude", "proj/.vscode", "repo/.git/hooks", "repo/.hg",
                                 "repo/.Hg/store"])
def test_a_tool_folder_as_destination_is_refused(tmp_path, sub, allow):
    e = refused(tmp_path.joinpath(*sub.split("/")), ["a.txt"], allow_tool_files=allow)
    assert (e.code, e.detail) == ("denied", "tool_folder")


def test_allow_tool_files_lifts_the_top_level_half(tmp_path):
    allowed(tmp_path, ["CLAUDE.md", ".vscode/tasks.json"], (), allow_tool_files=True)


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
    allowed(tmp_path, [".bashrc.bak", "notes/.bashrc"], denied)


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


@pytest.mark.parametrize(("platform", "path"), [
    ("linux", "/home/o/.gitconfig"),
    ("linux", "/home/o/.config/git/config"),
    ("linux", "/home/o/.config/hg/hgrc"),
    ("linux", "/home/o/mercurial.ini"),
    ("win32", r"C:\Users\o\.gitconfig"),
    ("win32", r"C:\Users\o\mercurial.ini"),
    ("win32", r"C:\Users\o\.config\hg\hgrc"),
])
def test_git_and_mercurial_user_configuration_is_protected(platform, path):
    """Both run hooks from the user's configuration: Mercurial's is protected as git's is."""
    if platform == "win32":
        assert covered(PureWindowsPath(path), windows_paths()), path
    else:
        assert covered(PurePosixPath(path), linux_paths()), path


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_hgrc_in_home_is_refused_by_the_home_rule(tmp_path, platform):
    """`~/.hgrc` is a dot name straight into home, so the home rule refuses it as it refuses
    any other; it needs no entry of its own."""
    e = refused(tmp_path, [".hgrc"], homes=[tmp_path], allow_tool_files=True, platform=platform)
    assert (e.code, e.detail) == ("denied", "home_dotfile")


@pytest.mark.parametrize("rel", [".anything", ".unlisted/x", ".Profile.d/y"])
def test_a_dot_name_straight_into_home_is_refused(tmp_path, rel):
    e = refused(tmp_path, ["a.txt", rel], homes=[tmp_path], allow_tool_files=True)
    assert (e.code, e.detail) == ("denied", "home_dotfile")


def test_dot_names_below_home_or_inside_an_item_pass(tmp_path):
    allowed(tmp_path, ["notes/.hidden", "a.txt"], (), homes=[tmp_path])
    allowed(tmp_path / "Downloads", [".hidden"], (), homes=[tmp_path])


@pytest.mark.parametrize("rels,existing", [
    (["HEAD", "objects/ab/cd", "refs/heads/main"], ()),
    (["head", "OBJECTS/ab/cd", "Refs/heads/main"], ()),
    (["refs/heads/main"], ("HEAD", "objects")),
    (["HEAD"], ("objects", "refs")),
])
def test_a_bare_repository_layout_is_refused(tmp_path, rels, existing):
    e = refused(tmp_path, rels, existing=existing)
    assert (e.code, e.detail) == ("denied", "git_layout")
    allowed(tmp_path, rels, (), existing=existing, allow_tool_files=True)


@pytest.mark.parametrize("rels,existing", [
    (["HEAD", "objects/x"], ()),                     # two of the three
    (["notes.txt"], ("HEAD", "objects", "refs")),    # the item adds none of them
    (["repo/HEAD", "repo/objects/x", "repo/refs/y"], ()),  # inside a folder item
])
def test_part_of_a_repository_layout_passes(tmp_path, rels, existing):
    allowed(tmp_path, rels, (), existing=existing)


def test_protected_paths_match_as_tool_names_do(tmp_path):
    # NTFS takes the dotless i for an i; and the denied path may come in NFD.
    assert refused(tmp_path, ["b\u0131n/x"], [tmp_path / "bin"]).detail == "protected"
    assert refused(tmp_path, ["caf\u00e9/x"], [tmp_path / "cafe\u0301"]).detail == "protected"


def test_xdg_and_zdotdir_folders_are_protected_too():
    env = {"XDG_CONFIG_HOME": "/x/cfg", "XDG_DATA_HOME": "/x/data", "ZDOTDIR": "/x/zsh"}
    paths = linux_paths(env)
    for path in ("/x/cfg/autostart/a.desktop", "/x/cfg/systemd/user/s.service",
                 "/x/cfg/drop/token", "/x/cfg/git/config", "/x/cfg/hg/hgrc",
                 "/x/cfg/fish/config.fish",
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
    allowed(wt, ["a.txt", "proj/CLAUDE.md"], (), worktree=wt)
    allowed(wt / "src", ["a.txt"], (), worktree=wt)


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
    e = refused(tmp_path / "alias", ["a.txt"], real_target=tmp_path / ".vscode")
    assert e.detail == "tool_folder"
    e = refused(tmp_path / "alias", ["a.txt"], [tmp_path / "Startup"],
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
    allowed(tmp_path, rels, (), existing=existing, allow_tool_files=True)


@pytest.mark.parametrize("rels,existing", [
    (["commondir"], ()),                          # into an empty folder
    (["notes.txt"], ("HEAD", "commondir")),       # the item adds neither
    (["repo/HEAD", "repo/commondir"], ()),        # inside a folder item
])
def test_part_of_a_commondir_layout_passes(tmp_path, rels, existing):
    allowed(tmp_path, rels, (), existing=existing)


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


# --- security fix after push: F1, a dot folder below home through the sub-path ---------------


def home_rows(home):
    """The built-in Linux list for `home` (so `.local/bin` is protected on every OS)."""
    return deny.builtin_paths(platform="linux", home=home, environ={},
                              config_dir=home / ".config" / "drop")


@pytest.mark.parametrize("root,sub,rels,reason", [
    ("", ".vim/plugin", ["evil.vim"], "home_dotfile"),
    ("", ".config/nvim", ["init.lua"], "home_dotfile"),
    ("", ".local/bin", ["evil"], "protected"),  # a protected folder still wins
    ("", ".x", ["a.txt"], "home_dotfile"),
    ("", ".oh-my-zsh/custom", ["evil.zsh"], "home_dotfile"),
    ("", "", [".bashrc.d/evil.sh"], "home_dotfile"),
    ("", "notes/.hidden", ["a.txt"], None),   # the dot is not the first name below home
    ("work", ".github", ["ci.yml"], None),     # below the owner's root, not below home
    (".drop-inbox", "", ["a.txt"], None),      # the owner chose a root in a dot folder
    (".drop-inbox", "x", ["a.txt"], None),
    (".drop-inbox", "", [".x"], None),
])
def test_dot_folders_below_home_are_judged_below_the_root(tmp_path, root, sub, rels, reason):
    home = tmp_path / "home"
    base = home.joinpath(*root.split("/")) if root else home
    target = base.joinpath(*sub.split("/")) if sub else base
    if reason is None:
        allowed(target, rels, home_rows(home), homes=[home], root=base)
    else:
        assert refused(target, rels, home_rows(home), homes=[home], root=base).detail == reason


def test_a_root_above_home_is_judged_from_home_down(tmp_path):
    home = tmp_path / "home"
    e = refused(tmp_path / "home" / ".vim", ["evil.vim"], homes=[home], root=tmp_path)
    assert e.detail == "home_dotfile"
    assert refused(tmp_path, ["home/.vim/evil.vim"], homes=[home]).detail == "home_dotfile"
    allowed(tmp_path, ["home/notes/.x", "other/.vim/a"], (), homes=[home])


def test_both_spellings_of_a_linked_home_are_home(tmp_path):
    link, real = tmp_path / "link", tmp_path / "real"
    for root in (link, real):
        assert refused(root / ".vim", ["a"], homes=[link, real], root=root).detail \
            == "home_dotfile"


def test_home_matches_in_another_case(tmp_path):
    home = tmp_path / "Home"
    target = tmp_path / "HOME" / ".vim"
    assert refused(target, ["a"], homes=[home], root=tmp_path / "home").detail == "home_dotfile"


def test_without_a_root_the_target_is_the_root(tmp_path):
    home = tmp_path / "home"
    assert refused(home, [".x"], homes=[home]).detail == "home_dotfile"
    allowed(home / ".vim", ["a"], (), homes=[home])  # as before: the target is the root


# --- security fix after push: F2, Windows autostart folders reached off Windows --------------


@pytest.mark.parametrize("target,rels", [
    ("Users/o/AppData/Roaming/Microsoft/Windows", ["Start Menu/Programs/Startup/x.lnk"]),
    ("Users/o/AppData", ["Roaming/Microsoft/Windows/Start Menu/Programs/Startup/x.lnk"]),
    ("Users/o", ["AppData/Roaming/Microsoft/Windows/SendTo/x.lnk"]),
    ("Users/o/AppData/Roaming/Microsoft/Windows/SendTo", ["x.lnk"]),
    ("ProgramData/Microsoft/Windows/Start Menu/Programs/StartUp", ["x.lnk"]),
    ("Users/o/Documents", ["WindowsPowerShell/profile.ps1"]),
    ("Users/o", ["Documents/PowerShell/profile.ps1"]),
    ("Users/o/OneDrive/Documents/PowerShell", ["profile.ps1"]),
    ("users/o/appdata/roaming/microsoft/windows", ["start menu/programs/startup/x.lnk"]),
    ("Users/o/AppData/Roaming/MICROSOFT/windows/START MENU", ["x.lnk"]),
])
def test_windows_autostart_runs_are_protected_off_windows(tmp_path, target, rels):
    e = refused(tmp_path.joinpath(*target.split("/")), rels, platform="linux")
    assert e.detail == "protected"


def test_a_run_split_across_root_sub_and_item_is_protected(tmp_path):
    root = tmp_path / "Users" / "o" / "AppData"
    target = root / "Roaming" / "Microsoft" / "Windows"
    e = refused(target, ["Start Menu/Programs/Startup/x.lnk"], root=root, platform="linux")
    assert e.detail == "protected"


@pytest.mark.parametrize("target,rels", [
    ("Startup", ["a.txt"]),
    ("Documents", ["notes/a.txt"]),
    ("Users/o/Documents", ["Work/PowerShell/a.ps1"]),
    ("Users/o/Microsoft/Windows", ["notes.txt"]),
    ("Users/o", ["Start Menu/a.txt", "SendTo/b.txt"]),
])
def test_paths_that_merely_hold_those_words_pass(tmp_path, target, rels):
    allowed(tmp_path.joinpath(*target.split("/")), rels, (), platform="linux")


def test_windows_itself_is_unchanged(tmp_path):
    target = tmp_path / "Users" / "o" / "AppData" / "Roaming" / "Microsoft" / "Windows"
    allowed(target, ["Start Menu/Programs/Startup/x.lnk"], (), platform="win32")


def test_every_windows_only_entry_is_a_run_off_windows(tmp_path):
    # What the Windows branch protects beyond what every platform gets: each of those folders,
    # reached on a mounted drive off Windows, must be refused by the cross-platform rule.
    def flat(paths):
        return {p for p in paths if isinstance(p, PureWindowsPath)}

    windows = flat(windows_paths())
    elsewhere = flat(deny.builtin_paths(platform="linux", home=WIN_HOME, environ=WIN_ENV,
                                        config_dir=PureWindowsPath(r"C:\Users\o\AppData\Roaming\Drop")))
    only_windows = windows - elsewhere
    assert only_windows
    for entry in only_windows:
        mounted = tmp_path.joinpath("mnt", "c", *entry.parts[1:])
        assert refused(mounted, ["x"], platform="linux").detail == "protected", entry


# --- security fix after push, round 2: F3, 8.3 short names; F4, a Windows profile on a mount ----


@pytest.mark.parametrize("sub,rels", [
    ("Roaming/MICROS~1/Windows", ["STARTM~1/Programs/Startup/x.lnk"]),
    ("Roaming/micros~1/windows/startm~1", ["Programs/Startup/x.lnk"]),
    ("Roaming", ["Microsoft/Windows/StA1B2~1/Programs/Startup/x.lnk"]),
    ("", ["Roaming/MICROS~1/WINDOWS/STARTM~1/PROGRA~1/STARTUP/x.lnk"]),
    ("", ["report~1.txt"]),  # the price of the rule: a name shaped like one is refused
])
def test_short_name_spellings_from_the_sender_are_protected_off_windows(tmp_path, sub, rels):
    root = tmp_path / "Users" / "o" / "AppData"
    target = root.joinpath(*sub.split("/")) if sub else root
    assert refused(target, rels, root=root, platform="linux").detail == "protected"
    allowed(target, rels, (), root=root, platform="win32")  # Windows resolves real paths


@pytest.mark.parametrize("rels", [["notes~draft.txt"], ["a~b"], ["~1"], ["abcdefg~1"],
                                  ["a~1.text"], ["dir~x/b.txt"]])
def test_names_not_shaped_like_short_names_pass(tmp_path, rels):
    allowed(tmp_path, rels, (), root=tmp_path, platform="linux")


def test_a_root_with_a_short_name_is_unusable_off_windows(tmp_path):
    # Round 3, Minor 1: a run hidden behind a short name in the root cannot be seen.
    root = tmp_path / "PROGRA~1" / "inbox"
    assert refused(root, ["a.txt"], platform="linux").detail == "protected"
    assert refused(root / "sub", ["a.txt"], root=root, platform="linux").detail == "protected"
    assert refused(root, [], platform="linux").detail == "protected"
    hidden = tmp_path / "Users" / "o" / "AppData" / "Roaming" / "MICROS~1"
    assert refused(hidden / "Windows" / "Start Menu", ["x.lnk"], root=hidden,
                   platform="linux").detail == "protected"
    allowed(root, ["a.txt"], platform="win32")  # Windows resolves real paths itself


def test_root_is_required(tmp_path):
    with pytest.raises(TypeError):
        deny.check(tmp_path, ["a.txt"], ())


@pytest.fixture
def mnt(tmp_path):
    """A stand-in for WSL's `/mnt`."""
    return tmp_path / "mnt"


@pytest.mark.parametrize("root,sub,rels,reason", [
    ("c/Users/o", ".ssh", ["authorized_keys"], "protected"),
    ("c/Users/o", "", [".ssh/authorized_keys"], "protected"),
    ("c/Users/o", "", [".gitconfig"], "protected"),
    ("c/Users/o", "", ["mercurial.ini"], "protected"),
    ("c/Users/o", "", ["Mercurial.INI"], "protected"),
    ("c/Users/o", ".config/hg", ["hgrc"], "protected"),
    ("c/Users/o", "", [".hgrc"], "home_dotfile"),  # a dot name: the home rule already holds it
    ("c/Users/o", "", [".bashrc"], "protected"),
    ("c/Users/o", "Documents/PowerShell", ["profile.ps1"], "protected"),
    ("c/Users/o", ".x", ["a.txt"], "home_dotfile"),
    ("c/Users/o", "", [".vim/plugin/evil.vim"], "home_dotfile"),
    ("C/users/o", ".vim", ["a"], "home_dotfile"),
    ("c/Users", "o/.ssh", ["authorized_keys"], "protected"),
    ("c/Users", "o/.vim", ["a"], "home_dotfile"),
    ("c", "", ["Users/o/.ssh/authorized_keys"], "protected"),
    ("c/Users/o", "Documents/notes", ["a.txt"], None),
    ("c/Users/o/Downloads", "", ["a.txt"], None),
    ("c/Users/o/Downloads", "", [".x/a.txt"], None),  # not the first name below the profile
    ("c/Users/o/.drop-inbox", "", ["a.txt"], None),   # the owner chose a root in a dot folder
    ("data/Users/o", ".ssh", ["authorized_keys"], None),  # not a single-letter drive
    ("cd/Users/o", ".ssh", ["authorized_keys"], None),
])
def test_a_windows_profile_on_a_mount_is_a_home(mnt, root, sub, rels, reason):
    base = mnt.joinpath(*root.split("/"))
    target = base.joinpath(*sub.split("/")) if sub else base
    if reason is None:
        allowed(target, rels, (), root=base, platform="linux")
    else:
        assert refused(target, rels, root=base, platform="linux").detail == reason
        allowed(target, rels, (), root=base, platform="win32")


def test_a_root_inside_a_profiles_protected_folder_is_refused(mnt):
    assert refused(mnt / "c" / "Users" / "o" / ".ssh", [], platform="linux").detail == "protected"


def test_the_profile_entries_are_the_home_entries():
    # Derived, not retyped: every home-relative entry of both platforms' lists is one.
    for platform, home in (("linux", LINUX_HOME), ("win32", WIN_HOME)):
        for entry in deny.builtin_paths(platform=platform, home=home, environ={},
                                        config_dir=home / "cfg"):
            if entry.is_relative_to(home) and entry != home / "cfg":
                assert entry.relative_to(home).as_posix() in deny.PROFILE_ENTRIES, entry


# --- security fix after push, round 3: F5, F6, every entry ----------------------------------


@pytest.mark.parametrize("prefix", ["mnt/c", "c", "windows/c", "mnt/C", "media/x/d"])
def test_a_windows_profile_is_found_below_any_mount(tmp_path, prefix):
    profile = tmp_path.joinpath(*prefix.split("/"), "Users", "o")
    for sub, reason in ((".ssh", "protected"), (".x", "home_dotfile")):
        assert refused(profile / sub, ["a"], root=profile, platform="linux").detail == reason
    allowed(profile / "Documents" / "notes", ["a.txt"], root=profile, platform="linux")


@pytest.mark.parametrize("path", ["home/o/.ssh", "cd/Users/o/.ssh", "c/Usersx/o/.ssh",
                                  "c/Users", "data/USERS/o/.x"])
def test_an_ordinary_path_is_not_a_profile(tmp_path, path):
    target = tmp_path.joinpath(*path.split("/"))
    allowed(target, ["a.txt"], root=target, platform="linux")
    allowed(target.parent, [f"{target.name}/a.txt"], root=target.parent, platform="linux")


@pytest.mark.parametrize("root,sub,rels", [
    ("c/Users/o", "AppData/Roaming/Drop", ["agent.toml"]),
    ("c/Users/o", "", ["AppData/Roaming/Drop/token"]),
    ("c", "Users/o/AppData/Roaming/Drop", ["config.json"]),
    ("c/Users/o/AppData/Roaming/Drop", "", ["agent.toml"]),  # the root itself is unusable
    ("c/Users/o/appdata/ROAMING/drop", "", ["agent.toml"]),
])
def test_windows_drops_own_config_below_a_mounted_profile_is_protected(tmp_path, root, sub,
                                                                        rels):
    base = tmp_path.joinpath(*root.split("/"))
    target = base.joinpath(*sub.split("/")) if sub else base
    assert refused(target, rels, root=base, platform="linux").detail == "protected"


def test_the_windows_config_folder_comes_from_the_cli_config():
    from drop.cli import config

    windows = config.config_dir({"APPDATA": r"C:\Users\o\AppData\Roaming"}, platform="win32")
    assert PurePosixPath(*PureWindowsPath(windows).parts[-3:]).as_posix() in deny.PROFILE_ENTRIES


# Entries of the Windows list that cannot be reached below a mounted drive, with the reason.
# Empty today: every entry is a folder or file on a drive. A new entry that cannot be mapped
# must be listed here, or the test below fails.
UNMAPPED: dict[str, str] = {}


def test_every_windows_entry_is_refused_below_a_mount_by_every_route(tmp_path):
    drive = tmp_path / "mnt" / "c"
    for entry in windows_paths():
        if str(entry) in UNMAPPED:
            continue
        assert entry.drive.upper() == "C:", f"cannot map {entry}: list it in UNMAPPED"
        rel = PurePosixPath(*entry.parts[1:]).as_posix()
        mounted = drive.joinpath(*rel.split("/"))
        routes = {
            "sub-path": refused(mounted, ["x"], root=drive, platform="linux"),
            "item": refused(drive, [rel], root=drive, platform="linux"),
            "root": refused(mounted, [], root=mounted, platform="linux"),
        }
        for route, e in routes.items():
            assert e.detail == "protected", (entry, route, e.detail)


# --- final fix wave, A2: the Windows profile's `AppData` counts as a dot folder of home --------


APPDATA_RUNS = ["AppData/Roaming/Microsoft/Excel/XLSTART", "AppData/Roaming/Microsoft/Word/STARTUP",
                "AppData/Local/Microsoft/WindowsApps"]


@pytest.mark.parametrize("run", APPDATA_RUNS)
def test_appdata_below_a_windows_home_is_refused(tmp_path, run):
    home = tmp_path / "home"
    by_sub = refused(home.joinpath(*run.split("/")), ["evil.xlam"], homes=[home], root=home,
                     platform="win32")
    by_item = refused(home, [f"{run}/evil.xlam"], homes=[home], root=home, platform="win32")
    assert by_sub.detail == by_item.detail == "home_dotfile"


@pytest.mark.parametrize("run", APPDATA_RUNS)
def test_appdata_below_a_mounted_windows_profile_is_refused(mnt, run):
    profile = mnt / "c" / "Users" / "o"
    by_sub = refused(profile.joinpath(*run.split("/")), ["evil.xlam"], root=profile,
                     platform="linux")
    by_item = refused(profile, [f"{run}/evil.xlam"], root=profile, platform="linux")
    from_the_drive = refused(mnt / "c", [f"Users/o/{run}/evil.xlam"], root=mnt / "c",
                             platform="linux")
    assert by_sub.detail == by_item.detail == from_the_drive.detail == "home_dotfile"


def test_appdata_compares_as_names_do(tmp_path):
    home = tmp_path / "home"
    for name in ("appdata", "APPDATA", "aPPDATA"):  # names are planned: no trailing dots
        assert refused(home, [f"{name}/Local/x"], homes=[home], root=home,
                       platform="win32").detail == "home_dotfile"


def test_a_root_the_owner_put_inside_appdata_is_the_owners_choice(tmp_path):
    home = tmp_path / "home"
    temp = home / "AppData" / "Local" / "Temp"  # `drop get --out $env:TEMP`
    allowed(temp, ["a.txt"], homes=[home], root=temp, platform="win32")
    allowed(temp / "x", ["a.txt"], homes=[home], root=temp, platform="win32")
    mounted = tmp_path / "mnt" / "c" / "Users" / "o" / "AppData" / "Local" / "Temp"
    allowed(mounted, ["a.txt"], root=mounted, platform="linux")


def test_the_windows_default_inbox_is_unchanged(tmp_path):
    home = tmp_path / "home"
    inbox = home / "Downloads" / "Drop"
    allowed(inbox, ["a.txt", "AppData/x.txt"], homes=[home], root=inbox, platform="win32")


def test_drops_windows_config_stays_refused_inside_an_appdata_root(tmp_path):
    roaming = tmp_path / "mnt" / "c" / "Users" / "o" / "AppData" / "Roaming"
    assert refused(roaming / "Drop", ["agent.toml"], root=roaming,
                   platform="linux").detail == "protected"
    home = tmp_path / "home"
    config = home / "AppData" / "Roaming" / "Drop"
    assert refused(config, ["agent.toml"], [config], homes=[home], root=home / "AppData",
                   platform="win32").detail == "protected"


def test_appdata_in_a_linux_home_is_an_ordinary_name(tmp_path):
    home = tmp_path / "home"
    allowed(home, ["AppData/Local/x.txt"], homes=[home], root=home, platform="linux")


@pytest.mark.parametrize("name,hg", [(".hg", True), (".HG", True), (".Hg", True), ("hg", False),
                                     (".hgignore", False), (".hgtags", False), (".git", False)])
def test_is_hg_name(name, hg):
    assert deny.is_hg_name(name) is hg
    assert deny.is_tool_name(name) is (hg or name == ".git")  # a tool name, as `.git` is
