import os
import sys
from pathlib import Path, PureWindowsPath

import pytest
from desktop_helpers import KEY, make_arrival, policy_with_root

from drop.common.ids import new_id
from drop.desktop import actions


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / "home"
    (folder / "sub").mkdir(parents=True)
    (folder / "sub" / "a.txt").write_bytes(b"hello")
    return folder


def test_resolve_gives_the_placed_path_and_the_root(root):
    policy = policy_with_root("inbox", root)
    assert actions.resolve(make_arrival(placed=("sub/a.txt",)), policy) == root / "sub" / "a.txt"
    assert actions.resolve(make_arrival(placed=("sub",)), policy) == root / "sub"
    assert actions.resolve(make_arrival(placed=()), policy) == root  # nothing placed: the root
    two = make_arrival(placed=("sub/a.txt", "sub"))
    assert actions.resolve(two, policy, index=1) == root / "sub"
    assert actions.resolve(two, policy, index=2) is None
    assert actions.resolve(two, policy, index=-1) is None
    assert actions.resolve(make_arrival(mode="notify", root=None, placed=()), policy) is None


@pytest.mark.parametrize("placed", ["../a.txt", "sub/../sub/a.txt", "..", ".", "C:", "C:/x",
                                    "sub/C:a.txt", "c:a.txt", "/etc/passwd", "sub\\a.txt", "",
                                    "sub//a.txt", "sub/a.txt\x00", "sub/a.txt:Zone.Identifier",
                                    "\\\\server\\share\\a.txt", "sub/\u202ea.txt"])
def test_resolve_refuses_dotdot_and_drive_segments(root, placed):
    (root.parent / "a.txt").write_bytes(b"outside")
    assert actions.resolve(make_arrival(placed=(placed,)), policy_with_root("inbox", root)) is None


def test_drive_segment_would_escape_on_windows():
    # Why `:` is refused in every segment: Windows joins `D:evil` as a drive (lessons).
    assert PureWindowsPath("C:/base").joinpath("D:evil") == PureWindowsPath("D:evil")


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows (lessons)")
def test_resolve_refuses_symlink_on_the_way(root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.txt").write_bytes(b"MZ")
    policy = policy_with_root("inbox", root)
    (root / "linked").symlink_to(outside, target_is_directory=True)
    assert actions.resolve(make_arrival(placed=("linked/a.txt",)), policy) is None
    assert actions.resolve(make_arrival(placed=("linked",)), policy) is None
    (root / "file-link.txt").symlink_to(outside / "a.txt")
    assert actions.resolve(make_arrival(placed=("file-link.txt",)), policy) is None
    inside = root / "inside-link"
    inside.symlink_to(root / "sub", target_is_directory=True)  # a link that stays inside
    assert actions.resolve(make_arrival(placed=("inside-link/a.txt",)), policy) is None
    # The root itself turned into a link after the policy was read.
    os.rename(root, tmp_path / "moved")
    root.symlink_to(tmp_path / "moved", target_is_directory=True)
    assert actions.resolve(make_arrival(placed=("sub/a.txt",)), policy) is None
    assert actions.resolve(make_arrival(placed=()), policy) is None


def test_resolve_refuses_alias_no_longer_configured(root):
    arrival = make_arrival(root="work", placed=("sub/a.txt",))
    assert actions.resolve(arrival, policy_with_root("inbox", root)) is None
    assert actions.resolve(arrival, policy_with_root("work", root)) == root / "sub" / "a.txt"


def test_resolve_refuses_missing(root):
    policy = policy_with_root("inbox", root)
    arrival = make_arrival(placed=("sub/a.txt",))
    (root / "sub" / "a.txt").unlink()
    assert actions.resolve(arrival, policy) is None
    gone = policy_with_root("inbox", root / "gone")
    assert actions.resolve(make_arrival(placed=()), gone) is None


def _file(folder: Path, name: str, data: bytes = b"%PDF-1.7\n") -> Path:
    path = folder / name
    path.write_bytes(data)
    return path


def test_open_kind(tmp_path):
    marked, unmarked = (lambda p: True), (lambda p: False)
    assert actions.open_kind(_file(tmp_path, "a.pdf"), has_motw=marked) == "open"
    assert actions.open_kind(_file(tmp_path, "notes.txt", b"hi"), has_motw=marked) == "open"
    for name in ("x.exe", "x.lnk", "x.url", "x.iso", "x.ps1", "x.bat", "x.exe.", "x.EXE",
                 "x.exe  ", "x.website", "x.hlp", ".bat"):
        assert actions.open_kind(_file(tmp_path, name, b"plain"), has_motw=marked) == "show", name
    assert actions.open_kind(_file(tmp_path, "mz.txt", b"MZ\x90\x00"), has_motw=marked) == "show"
    assert actions.open_kind(_file(tmp_path, "elf.pdf", b"\x7fELF"), has_motw=marked) == "show"
    assert actions.open_kind(_file(tmp_path, "b.pdf"), has_motw=unmarked) == "show"
    assert actions.open_kind(tmp_path / "missing.pdf", has_motw=marked) == "show"

    def broken(path):
        raise OSError("no stream")

    assert actions.open_kind(_file(tmp_path, "c.pdf"), has_motw=broken) == "show"
    folder = tmp_path / "photos"
    folder.mkdir()
    assert actions.open_kind(folder, has_motw=unmarked) == "open"  # a folder carries no mark
    for name in ("tools.exe", "cp.{21EC2020-3AEA-1069-A2DD-08002B30309D}"):
        (tmp_path / name).mkdir()
        assert actions.open_kind(tmp_path / name, has_motw=marked) == "show", name


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows (lessons)")
def test_open_kind_shows_a_link(tmp_path):
    (tmp_path / "l.pdf").symlink_to(_file(tmp_path, "real.pdf"))
    assert actions.open_kind(tmp_path / "l.pdf", has_motw=lambda p: True) == "show"


def test_safe_web_url():
    for good in ("https://example.com/", "http://drop.example.com:8443/#/item/x",
                 "https://example.com/a?b=c&d=%20e#f", "https://de.example.com/wiki/M\u00fcller",
                 "HTTPS://EXAMPLE.COM/"):
        assert actions.safe_web_url(good) == good
    for bad in ("file:///C:/Windows/System32/calc.exe", "javascript:alert(1)", "ms-settings:",
                "ms-settings:privacy", "https://exa mple.com/", "https://example.com/\x07",
                "https://example.com/\x85", "https://example.com/\u202e", "https://", "http:/x",
                "http:x", "https:///path", "//example.com/", "https://example.com/\"q\"",
                "https://example.com\\@evil.com/", "https://user@example.com/",
                "https://example.com:99999/", "https://[::1/", "https://example.com/\n",
                " https://example.com/", "https://example.com/" + "a" * 2030, "", None, 7,
                "nth-drop:feed", "https://example.com/<x>", "https://example.com/`x`"):
        assert actions.safe_web_url(bad) is None, bad
    assert actions.safe_web_url("https://example.com/" + "a" * 2028) is not None  # 2,048


def test_uri_grammar():
    d = new_id()
    for action in ("open", "show", "copy", "item"):
        assert actions.parse_uri(f"nth-drop:{action}?d={d}&k={KEY}") == (action, d, KEY)
        assert actions.parse_uri(f"nth-drop:{action}") is None  # every other action needs both
    assert actions.parse_uri("nth-drop:feed") == ("feed", None, None)
    for bad in (f"nth-drop:feed?d={d}&k={KEY}", f"nth-drop:run?d={d}&k={KEY}",
                f"nth-drop:open?d={d}", f"nth-drop:open?k={KEY}", f"nth-drop:open?k={KEY}&d={d}",
                f"nth-drop:open?d={d}&k={KEY}&x=1", f"nth-drop:open?d={d}&k={KEY.upper()}",
                f"nth-drop:open?d={d.lower()}&k={KEY}", f"NTH-DROP:open?d={d}&k={KEY}",
                f"nth-drop:open?d={d}&k={KEY}\n", f" nth-drop:open?d={d}&k={KEY}",
                f"nth-drop:open?d={d}&k={KEY}/", f"nth-drop:open/?d={d}&k={KEY}",
                f"nth-drop:open?d={'I' * 26}&k={KEY}", f"nth-drop:open?d={d}&k={KEY[:-1]}",
                f"nth-drop:open?d={d}&k={KEY}0", f"nth-drop://open?d={d}&k={KEY}",
                "nth-drop:feed" + "x" * 188, "", None, "nth-drop:", "nth-drop:Feed",
                f"nth-drop:open?d={d}&k={KEY}\" --config-dir \"C:\\x"):
        assert actions.parse_uri(bad) is None, bad
    uri = actions.uri("show", d, KEY)
    assert uri == f"nth-drop:show?d={d}&k={KEY}" and actions.URI.fullmatch(uri)


CLSID = "{0AFACED1-E828-11D1-9187-B532F1E9575D}"


@pytest.mark.parametrize("placed", [f"x.{CLSID}/a.pdf", f"sub/x.{CLSID}/deeper/a.pdf",
                                    f"a.pdf.{CLSID}", f"sub/x.{CLSID.lower()}/a.pdf"])
def test_resolve_refuses_a_shell_folder_on_the_way(root, placed):
    target = root.joinpath(*placed.split("/"))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"%PDF-1.7")
    assert actions.resolve(make_arrival(placed=(placed,)), policy_with_root("inbox", root)) is None


def test_resolve_refuses_a_root_named_as_a_shell_folder(tmp_path):
    shell_root = tmp_path / f"Drop.{CLSID}"
    shell_root.mkdir()
    (shell_root / "a.pdf").write_bytes(b"%PDF")
    policy = policy_with_root("inbox", shell_root)
    assert actions.resolve(make_arrival(placed=("a.pdf",)), policy) is None


def test_open_kind_opens_only_the_allow_list(tmp_path):
    marked = (lambda p: True)
    assert actions.OPEN_TYPES == {
        ".pdf", ".txt", ".md", ".log", ".json", ".docx", ".xlsx", ".pptx", ".odt", ".ods",
        ".odp", ".epub", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff",
        ".heic", ".heif", ".avif", ".mp3", ".wav", ".flac", ".m4a", ".ogg", ".opus", ".aac",
        ".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi"}
    for extension in sorted(actions.OPEN_TYPES):
        path = _file(tmp_path, "f" + extension, b"plain bytes")
        assert actions.open_kind(path, has_motw=marked) == "open", extension
    for name in ("x.html", "x.htm", "x.xhtml", "x.svg", "x.xml", "x.xsl", "x.csv", "x.rtf",
                 "x.zip", "x.docm", "x.xlsm", "x.pptm", "x.dotm", "x.one", "x.onepkg", "x.xyz",
                 "noext", "x.pdf\u200b", "x."):
        assert actions.open_kind(_file(tmp_path, name, b"plain"), has_motw=marked) == "show", name
    # As Windows opens them: trailing dots and spaces dropped, case ignored.
    assert actions.open_kind(_file(tmp_path, "y.pdf.", b"plain"), has_motw=marked) == "open"
    assert actions.open_kind(_file(tmp_path, "Y2.PDF", b"plain"), has_motw=marked) == "open"
    assert actions.may_shell_open(_file(tmp_path, "z.pdf", b"plain"))
    assert not actions.may_shell_open(_file(tmp_path, "z.exe", b"plain"))
    assert not actions.may_shell_open(tmp_path)  # a folder goes to open_folder
    assert actions.may_shell_open("https://example.com/")
    assert not actions.may_shell_open("javascript:alert(1)")


def test_safe_web_url_refuses_invisible_characters():
    for ch in ("\u200b", "\u200c", "\u200d", "\u200e", "\u200f", "\u061c", "\u2060", "\u2064",
               "\ufeff", "\ufffe"):
        assert actions.safe_web_url(f"https://example.com/a{ch}b") is None, hex(ord(ch))


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_resolve_refuses_junction_on_the_way(tmp_path):
    import _winapi

    base = tmp_path.resolve()
    root, outside = base / "home", base / "outside"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "a.txt").write_bytes(b"hello")
    outside.mkdir()
    (outside / "a.txt").write_bytes(b"MZ")
    policy = policy_with_root("inbox", root)
    _winapi.CreateJunction(str(outside), str(root / "j"))
    assert actions.resolve(make_arrival(placed=("j/a.txt",)), policy) is None
    assert actions.resolve(make_arrival(placed=("j",)), policy) is None
    assert actions.resolve(make_arrival(placed=("sub/a.txt",)), policy) == root / "sub" / "a.txt"
    os.rename(root, base / "moved")  # the root itself turned into a junction
    _winapi.CreateJunction(str(base / "moved"), str(root))
    assert actions.resolve(make_arrival(placed=("sub/a.txt",)), policy) is None
