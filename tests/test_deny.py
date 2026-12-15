from pathlib import PurePosixPath, PureWindowsPath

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


def linux_paths():
    return deny.builtin_paths(platform="linux", home=LINUX_HOME, environ={},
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
        assert (e.code, e.detail) == ("denied", rel)
    else:
        deny.check(tmp_path, ["a.txt", rel], ())


@pytest.mark.parametrize("allow", [False, True])
@pytest.mark.parametrize("sub", [".claude", "proj/.vscode", "repo/.git/hooks"])
def test_a_tool_folder_as_destination_is_refused(tmp_path, sub, allow):
    e = refused(tmp_path.joinpath(*sub.split("/")), ["a.txt"], allow_tool_files=allow)
    assert (e.code, e.detail) == ("denied", "a.txt")


def test_allow_tool_files_lifts_the_top_level_half(tmp_path):
    deny.check(tmp_path, ["CLAUDE.md", ".vscode/tasks.json"], (), allow_tool_files=True)


def test_allow_tool_files_never_lifts_protected_paths(tmp_path):
    home = tmp_path / "home"
    denied = [home / ".ssh"]
    e = refused(home, [".ssh/authorized_keys"], denied, allow_tool_files=True)
    assert (e.code, e.detail) == ("denied", ".ssh/authorized_keys")
    e = refused(home / ".ssh", ["authorized_keys"], denied, allow_tool_files=True)
    assert (e.code, e.detail) == ("denied", "authorized_keys")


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
