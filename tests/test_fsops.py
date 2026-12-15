import errno
import os
import sys

import pytest

from drop.common import fsops
from drop.common.fsops import PartialMove, is_link_like, mark_of_the_web, no_replace_rename

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX only")


def symlink(target, link, *, target_is_directory=False):
    try:
        os.symlink(target, link, target_is_directory=target_is_directory)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable here: {exc}")


@pytest.fixture(params=["native", "fallback"])
def rename_mode(request, monkeypatch):
    """Run each rename test through the syscall and through the link/mkdir fallback."""
    if request.param == "fallback":
        if sys.platform == "win32":
            pytest.skip("the fallback is the Linux path for filesystems without renameat2")
        monkeypatch.setattr(fsops, "_renameat2_noreplace", lambda src, dst: False)
    return request.param


def make_src(tmp_path, kind):
    src = tmp_path / "src"
    if kind == "file":
        src.write_bytes(b"new")
    else:
        (src / "sub").mkdir(parents=True)
        (src / "sub" / "f.txt").write_bytes(b"inner")
        (src / "top.txt").write_bytes(b"top")
    return src


@pytest.mark.parametrize("kind", ["file", "dir"])
def test_rename_moves_when_destination_is_free(tmp_path, rename_mode, kind):
    src = make_src(tmp_path, kind)
    dst = tmp_path / "dst"
    no_replace_rename(src, dst)
    assert not os.path.lexists(src)
    if kind == "file":
        assert dst.read_bytes() == b"new"
    else:
        assert (dst / "sub" / "f.txt").read_bytes() == b"inner"
        assert (dst / "top.txt").read_bytes() == b"top"


@pytest.mark.parametrize("kind", ["file", "dir"])
def test_rename_refuses_existing_file(tmp_path, rename_mode, kind):
    src = make_src(tmp_path, kind)
    dst = tmp_path / "dst"
    dst.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        no_replace_rename(src, dst)
    assert dst.read_bytes() == b"old"
    assert src.exists()


@pytest.mark.parametrize("kind", ["file", "dir"])
def test_rename_refuses_existing_empty_directory(tmp_path, rename_mode, kind):
    src = make_src(tmp_path, kind)
    dst = tmp_path / "dst"
    dst.mkdir()
    with pytest.raises(FileExistsError):
        no_replace_rename(src, dst)
    assert dst.is_dir() and list(dst.iterdir()) == []
    assert src.exists()


@pytest.mark.parametrize("kind", ["file", "dir"])
def test_rename_refuses_existing_full_directory(tmp_path, rename_mode, kind):
    src = make_src(tmp_path, kind)
    dst = tmp_path / "dst"
    dst.mkdir()
    (dst / "keep.txt").write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        no_replace_rename(src, dst)
    assert [p.name for p in dst.iterdir()] == ["keep.txt"]
    assert src.exists()


@pytest.mark.parametrize("kind", ["file", "dir"])
def test_rename_refuses_dangling_symlink(tmp_path, rename_mode, kind):
    src = make_src(tmp_path, kind)
    dst = tmp_path / "dst"
    symlink(tmp_path / "nowhere", dst)
    with pytest.raises(FileExistsError):
        no_replace_rename(src, dst)
    assert dst.is_symlink()
    assert not (tmp_path / "nowhere").exists()
    assert src.exists()


@posix_only  # the fallback is the POSIX path without renameat2
@pytest.mark.parametrize("error", [FileExistsError, PermissionError])
def test_a_failure_inside_the_fallback_is_a_partial_move(tmp_path, monkeypatch, error):
    monkeypatch.setattr(fsops, "_renameat2_noreplace", lambda src, dst: False)

    def refuse(src, dst, *, follow_symlinks=True):
        raise error(errno.EEXIST if error is FileExistsError else errno.EACCES, "refused")

    monkeypatch.setattr(os, "link", refuse)
    src = make_src(tmp_path, "dir")
    with pytest.raises(PartialMove) as e:
        no_replace_rename(src, tmp_path / "dst")
    assert not isinstance(e.value, FileExistsError)
    assert (tmp_path / "dst").is_dir()  # the destination was claimed before the child failed


def test_is_link_like_plain_paths(tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "f").write_bytes(b"x")
    assert not is_link_like(tmp_path / "d")
    assert not is_link_like(tmp_path / "f")
    assert not is_link_like(tmp_path / "missing")


def test_is_link_like_symlinks(tmp_path):
    (tmp_path / "d").mkdir()
    symlink(tmp_path / "d", tmp_path / "to_dir", target_is_directory=True)
    symlink(tmp_path / "nowhere", tmp_path / "dangling")
    assert is_link_like(tmp_path / "to_dir")
    assert is_link_like(tmp_path / "dangling")


@windows_only
def test_is_link_like_junction(tmp_path):
    import _winapi

    (tmp_path / "d").mkdir()
    _winapi.CreateJunction(str(tmp_path / "d"), str(tmp_path / "j"))
    assert is_link_like(tmp_path / "j")


@windows_only
def test_mark_of_the_web_writes_zone_identifier(tmp_path):
    f = tmp_path / "f.txt"
    f.write_bytes(b"x")
    mark_of_the_web(f, "https://drop.example.com/")
    with open(str(f) + ":Zone.Identifier", "rb") as fh:
        stream = fh.read()
    assert stream == b"[ZoneTransfer]\r\nZoneId=3\r\nHostUrl=https://drop.example.com/\r\n"
    assert f.read_bytes() == b"x"


@windows_only
def test_mark_of_the_web_without_host_url(tmp_path):
    f = tmp_path / "f.txt"
    f.write_bytes(b"x")
    mark_of_the_web(f)
    with open(str(f) + ":Zone.Identifier", "rb") as fh:
        assert fh.read() == b"[ZoneTransfer]\r\nZoneId=3\r\n"


def test_mark_of_the_web_refuses_a_host_url_with_a_line_break(tmp_path):
    f = tmp_path / "f.txt"
    f.write_bytes(b"x")
    with pytest.raises(ValueError):
        mark_of_the_web(f, "https://drop.example.com/\r\nZoneId=0")


@posix_only
def test_mark_of_the_web_does_nothing_elsewhere(tmp_path):
    f = tmp_path / "f.txt"
    f.write_bytes(b"x")
    mark_of_the_web(f, "https://drop.example.com/")
    assert [p.name for p in tmp_path.iterdir()] == ["f.txt"]
    assert f.read_bytes() == b"x"


# --- write_atomically ---------------------------------------------------------------------------


def test_write_atomically_replaces_the_file_whole(tmp_path):
    target = tmp_path / "f.txt"
    target.write_text("old", encoding="utf-8")
    fsops.write_atomically(target, "a\nb\n", newline="\n")
    assert target.read_bytes() == b"a\nb\n"  # "\n" kept as it is, on every OS
    assert [p.name for p in tmp_path.iterdir()] == ["f.txt"]
    if sys.platform != "win32":
        assert target.stat().st_mode & 0o777 == 0o600


def test_write_atomically_translates_newlines_by_default(tmp_path):
    fsops.write_atomically(tmp_path / "f.txt", "a\n")
    assert (tmp_path / "f.txt").read_bytes() == ("a" + os.linesep).encode()


def test_write_atomically_leaves_nothing_behind_on_failure(tmp_path):
    target = tmp_path / "f.txt"
    target.write_text("old", encoding="utf-8")
    with pytest.raises(UnicodeEncodeError):
        fsops.write_atomically(target, "bad \udcff")
    assert target.read_text(encoding="utf-8") == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["f.txt"]
