import hashlib
import os
import sys
from pathlib import Path, PureWindowsPath

import pytest

from drop.common import safewrite
from drop.common.names import Rename
from drop.common.safewrite import ManifestFile, WriteRefused, WriteResult, write_item
from drop.common.timeutil import from_iso

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX only")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def manifest(content: dict[str, bytes]) -> list[ManifestFile]:
    return [ManifestFile(p, sha256(b), len(b)) for p, b in content.items()]


def fetcher(content_by_path: dict[str, bytes]):
    def fetch(f, sink):
        sink(content_by_path[f.path])
    return fetch


def write(root: Path, content: dict[str, bytes], **kw) -> WriteResult:
    return write_item(root, manifest(content), kw.pop("empty_dirs", []), fetcher(content), **kw)


def after(root: Path) -> list[str]:
    """Every path under `root`, relative and sorted; symlinks are listed, not followed."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            out.append(Path(dirpath, name).relative_to(root).as_posix())
    return sorted(out)


def symlink(target, link, *, target_is_directory=False):
    try:
        os.symlink(target, link, target_is_directory=target_is_directory)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable here: {exc}")


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "root"
    r.mkdir()
    return r


@pytest.mark.parametrize("path,detail", [
    ("../evil.txt", "dotdot"), ("/etc/passwd", "absolute"),
    ("C:/Windows/win.ini", "drive_letter"), ("proj\\..\\x", "backslash"),
    ("proj/\u202etxt.exe", "bidi_override"),
])
def test_hostile_path_is_refused_and_nothing_is_written(root, path, detail):
    with pytest.raises(WriteRefused) as e:
        write(root, {path: b"x"})
    assert (e.value.code, e.value.detail) == ("bad_path", detail)
    assert after(root) == []


def test_duplicate_path_is_refused(root):
    files = manifest({"proj/a.txt": b"x"}) * 2
    with pytest.raises(WriteRefused) as e:
        write_item(root, files, [], fetcher({"proj/a.txt": b"x"}))
    assert (e.value.code, e.value.detail) == ("bad_path", "duplicate")
    assert after(root) == []


def test_reserved_windows_names_get_a_prefix(root):
    names = ["CON", "aux.txt", "Lpt1.log", "com9", "COM\u00b9.txt"]
    result = write(root, {f"proj/{n}": n.encode() for n in names})
    assert after(root) == sorted(["proj"] + [f"proj/_{n}" for n in names])
    assert (root / "proj" / "_aux.txt").read_bytes() == b"aux.txt"
    assert result.renames == [Rename(f"proj/{n}", f"proj/_{n}") for n in names]


def test_trailing_dots_and_spaces_are_stripped(root):
    write(root, {"proj/notes. ": b"1", "proj/v2..": b"2"})
    assert after(root) == ["proj", "proj/notes", "proj/v2"]


def test_characters_windows_cannot_hold_become_underscores(root):
    write(root, {"proj/a<b>:c?.txt": b"1"})
    assert after(root) == ["proj", "proj/a_b__c_.txt"]


def test_case_collision_of_files(root):
    result = write(root, {"proj/Readme.md": b"1", "proj/README.md": b"2"})
    assert after(root) == ["proj", "proj/README (1).md", "proj/Readme.md"]
    assert (root / "proj" / "README (1).md").read_bytes() == b"2"
    assert result.renames == [Rename("proj/README.md", "proj/README (1).md")]


def test_case_collision_of_directories(root):
    write(root, {"proj/Docs/a.txt": b"1", "proj/docs/b.txt": b"2"})
    assert after(root) == ["proj", "proj/Docs", "proj/Docs/a.txt", "proj/docs (1)",
                           "proj/docs (1)/b.txt"]


def test_collision_after_sanitising(root):
    write(root, {"proj/a:b": b"1", "proj/a_b": b"2"})
    assert (root / "proj" / "a_b").read_bytes() == b"1"
    assert (root / "proj" / "a_b (1)").read_bytes() == b"2"


def test_nfd_name_is_written_as_nfc(root):
    result = write(root, {"proj/cafe\u0301.txt": b"1"})
    assert after(root) == ["proj", "proj/caf\u00e9.txt"]
    assert result.renames == []


def test_symlink_in_sub_is_refused(tmp_path, root):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_bytes(b"keep")
    symlink(outside, root / "inbox", target_is_directory=True)
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1"}, sub="inbox/x")
    assert e.value.code == "symlink_in_path"
    assert after(outside) == ["keep.txt"]


def test_dangling_symlink_in_sub_is_refused(tmp_path, root):
    symlink(tmp_path / "nowhere", root / "inbox", target_is_directory=True)
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1"}, sub="inbox")
    assert e.value.code == "symlink_in_path"
    assert not (tmp_path / "nowhere").exists()


def test_root_may_be_a_symlink(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    symlink(real, link, target_is_directory=True)
    result = write(link, {"a.txt": b"1"})
    assert (real / "a.txt").read_bytes() == b"1"
    assert result.placed == [real.resolve() / "a.txt"]


def test_sub_is_created_below_root(root):
    result = write(root, {"a.txt": b"1"}, sub="inbox/new")
    assert after(root) == ["inbox", "inbox/new", "inbox/new/a.txt"]
    assert result.placed == [root.resolve() / "inbox" / "new" / "a.txt"]


def test_bad_sub_is_refused(root):
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1"}, sub="../up")
    assert (e.value.code, e.value.detail) == ("bad_path", "dotdot")
    assert after(root) == []


# Windows joins a segment that starts "<char>:" as a drive and drops the root before it.
HOSTILE_SUBS = ["D:evil", "x/D:evil", "x/1:y", "x/C:y", "inbox/CON", "inbox/aux.txt",
                "inbox/x.", "inbox/x ", "a<b", "a|b/c", "a?", "a*", 'a"b']


@pytest.mark.parametrize("sub", HOSTILE_SUBS)
def test_sub_with_a_name_windows_cannot_hold_is_refused(root, sub):
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1"}, sub=sub)
    assert (e.value.code, e.value.detail) == ("bad_path", "unsafe_name")
    assert after(root) == []


@pytest.mark.parametrize("sub", HOSTILE_SUBS)
def test_hostile_sub_is_refused_before_any_join(sub):
    with pytest.raises(WriteRefused):
        safewrite.sub_segments(sub)


@pytest.mark.parametrize("sub", ["", "inbox", "inbox/receipts 2026", "a/b.c/d", ".hidden/x"])
def test_accepted_sub_stays_under_a_windows_root(sub):
    base = PureWindowsPath("C:/Users/owner/Downloads")
    joined = base.joinpath(*safewrite.sub_segments(sub))
    assert joined.is_relative_to(base)
    assert joined.drive == base.drive


def test_target_outside_the_root_is_refused(tmp_path, root, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    # Stand in for any path trick that gets past the per-segment checks.
    monkeypatch.setattr(safewrite, "_walk_sub", lambda base, segments: outside)
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1"}, sub="inbox")
    assert (e.value.code, e.value.detail) == ("bad_path", "outside_root")
    assert after(outside) == [] and after(root) == []


def test_sub_through_a_file_is_refused(root):
    (root / "inbox").write_bytes(b"file")
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1"}, sub="inbox/x")
    assert e.value.code == "not_a_directory"
    assert after(root) == ["inbox"]


def test_root_must_be_an_existing_directory(tmp_path):
    (tmp_path / "file").write_bytes(b"x")
    for bad in (tmp_path / "file", tmp_path / "missing"):
        with pytest.raises(WriteRefused) as e:
            write(bad, {"a.txt": b"1"})
        assert e.value.code == "not_a_directory"
    assert not (tmp_path / "missing").exists()


def test_existing_file_is_never_overwritten(root):
    (root / "report.pdf").write_bytes(b"old")
    first = write(root, {"report.pdf": b"new1"})
    second = write(root, {"report.pdf": b"new2"})
    assert (root / "report.pdf").read_bytes() == b"old"
    assert (root / "report (1).pdf").read_bytes() == b"new1"
    assert (root / "report (2).pdf").read_bytes() == b"new2"
    assert first.renames == [Rename("report.pdf", "report (1).pdf")]
    assert second.renames == [Rename("report.pdf", "report (2).pdf")]
    assert second.placed == [root.resolve() / "report (2).pdf"]


def test_existing_directory_is_never_merged_into(root):
    (root / "proj").mkdir()
    (root / "proj" / "a.txt").write_bytes(b"old")
    result = write(root, {"proj/a.txt": b"new"})
    assert (root / "proj" / "a.txt").read_bytes() == b"old"
    assert (root / "proj (1)" / "a.txt").read_bytes() == b"new"
    assert result.renames == [Rename("proj", "proj (1)")]
    assert result.placed == [root.resolve() / "proj (1)"]


def test_clash_rename_carries_into_earlier_renames(root):
    (root / "proj").mkdir()
    result = write(root, {"proj/CON": b"1"})
    assert (root / "proj (1)" / "_CON").read_bytes() == b"1"
    assert result.renames == [Rename("proj/CON", "proj (1)/_CON"), Rename("proj", "proj (1)")]


def test_too_many_clashes(root):
    (root / "r.txt").write_bytes(b"old")
    for n in range(1, 1000):
        (root / f"r ({n}).txt").write_bytes(b"old")
    before = after(root)
    with pytest.raises(WriteRefused) as e:
        write(root, {"r.txt": b"new"})
    assert e.value.code == "too_many_clashes"
    assert after(root) == before


def test_placed_lists_top_level_names_in_manifest_order(root):
    result = write(root, {"b.txt": b"1", "a/x.txt": b"2", "a/y.txt": b"3", "c.txt": b"4"},
                   empty_dirs=["d/e"])
    r = root.resolve()
    assert result.placed == [r / "b.txt", r / "a", r / "c.txt", r / "d"]
    assert (root / "d" / "e").is_dir()
    assert after(root) == ["a", "a/x.txt", "a/y.txt", "b.txt", "c.txt", "d", "d/e"]


def test_hash_mismatch_places_nothing(root):
    files = manifest({"proj/good.txt": b"good"}) + [
        ManifestFile("proj/bad.txt", sha256(b"expected"), len(b"tampered"))]
    content = {"proj/good.txt": b"good", "proj/bad.txt": b"tampered"}
    with pytest.raises(WriteRefused) as e:
        write_item(root, files, [], fetcher(content))
    assert e.value.code == "hash_mismatch"
    assert after(root) == []


def test_short_file_places_nothing(root):
    files = [ManifestFile("a.txt", sha256(b"abc"), 4)]
    with pytest.raises(WriteRefused) as e:
        write_item(root, files, [], fetcher({"a.txt": b"abc"}))
    assert e.value.code == "size_mismatch"
    assert after(root) == []


def test_long_file_is_cut_off_and_places_nothing(root):
    files = [ManifestFile("a.txt", sha256(b"abc"), 3)]
    with pytest.raises(WriteRefused) as e:
        write_item(root, files, [], fetcher({"a.txt": b"abcdef"}))
    assert e.value.code == "size_mismatch"
    assert after(root) == []


def test_interrupt_propagates_and_places_nothing(root):
    content = {"proj/a.txt": b"1", "proj/b.txt": b"partial, then more"}

    def fetch(f, sink):
        if f.path == "proj/b.txt":
            sink(b"partial")
            raise KeyboardInterrupt
        sink(content[f.path])

    with pytest.raises(KeyboardInterrupt):
        write_item(root, manifest(content), [], fetch)
    assert after(root) == []


def test_mtime_is_set(root):
    stamp = "2026-01-02T03:04:05Z"
    files = [ManifestFile("a.txt", sha256(b"1"), 1, mtime=stamp)]
    write_item(root, files, [], fetcher({"a.txt": b"1"}))
    assert (root / "a.txt").stat().st_mtime == from_iso(stamp).timestamp()


@posix_only
def test_executable_bit_is_never_set(root):
    files = [ManifestFile("run.sh", sha256(b"#!/bin/sh\n"), 10, key={"mode_exec": True})]
    write_item(root, files, [], fetcher({"run.sh": b"#!/bin/sh\n"}))
    assert (root / "run.sh").stat().st_mode & 0o111 == 0


@windows_only
def test_every_written_file_has_the_mark_of_the_web(root):
    write(root, {"a.txt": b"1", "proj/b.txt": b"2"}, host_url="https://drop.example.com/")
    for p in (root / "a.txt", root / "proj" / "b.txt"):
        with open(str(p) + ":Zone.Identifier") as fh:
            assert "ZoneId=3" in fh.read()


@windows_only
def test_over_long_path_is_refused_on_windows(root):
    deep = "proj/" + "a" * 200 + "/" + "b" * 100
    assert len(str(root.resolve() / deep)) > 300
    with pytest.raises(WriteRefused) as e:
        write(root, {deep: b"1"})
    assert e.value.code == "path_too_long"
    assert after(root) == []
