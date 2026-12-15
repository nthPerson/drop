import errno
import hashlib
import os
import re
import sys
import time
from pathlib import Path, PureWindowsPath

import pytest

from drop.common import fsops, safewrite
from drop.common.ids import new_id, ulid_ms
from drop.common.names import Rename
from drop.common.safewrite import (
    ManifestFile,
    WriteRefused,
    WriteResult,
    sweep_staging,
    text_item_file,
    write_item,
)
from drop.common.timeutil import from_iso

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX only")

UMASK = os.umask(0)
os.umask(UMASK)

STAGING = re.compile(r"\.drop-staging-[0-7][0-9A-HJKMNP-TV-Z]{25}")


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


def ulid_at(seconds: float) -> str:
    """A ULID whose timestamp is `seconds` since the epoch (its random part all zeros)."""
    ms, chars = int(seconds * 1000), []
    for _ in range(10):
        chars.append("0123456789ABCDEFGHJKMNPQRSTVWXYZ"[ms & 31])
        ms >>= 5
    return "".join(reversed(chars)) + "0" * 16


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


# --- M2: refuse before touching the disk, clean up, report partial placement --------------------


def test_nothing_is_created_before_a_refusal(root):
    def vet(target, rels):
        raise WriteRefused("denied", rels[0])
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1"}, sub="new/deeper", vet=vet)
    assert e.value.code == "denied" and after(root) == []


def test_vet_sees_the_lexical_target_and_planned_names(root):
    seen = []
    write(root, {"proj/CON.txt": b"x"}, sub="a", vet=lambda t, r: seen.append((t, r)))
    assert seen == [(root.resolve() / "a", ["proj/_CON.txt"])]


@pytest.mark.parametrize("mtime", ["yesterday", "2026-12-14T10:00:00", "2026-12-14T10:00:00.5Z", ""])
def test_a_malformed_mtime_is_refused_before_anything_is_written(root, mtime):
    with pytest.raises(WriteRefused) as e:
        write_item(root, [ManifestFile("a.txt", sha256(b"x"), 1, mtime=mtime)], [], fetcher({"a.txt": b"x"}))
    assert (e.value.code, e.value.detail) == ("bad_manifest", "a.txt") and after(root) == []


@pytest.mark.parametrize("mtime,kept", [("1970-01-01T00:00:00Z", True), ("1601-01-01T00:00:00Z", False)])
def test_an_unsettable_mtime_writes_the_file_without_it(root, mtime, kept):
    write_item(root, [ManifestFile("a.txt", sha256(b"x"), 1, mtime=mtime)], [], fetcher({"a.txt": b"x"}))
    assert (root / "a.txt").read_bytes() == b"x"
    assert ((root / "a.txt").stat().st_mtime == from_iso(mtime).timestamp()) is kept


def test_an_mtime_os_utime_refuses_writes_the_file_without_it(root, monkeypatch):
    def refuse(path, times=None):
        raise OverflowError("timestamp out of range for platform time_t")
    monkeypatch.setattr(os, "utime", refuse)
    write_item(root, [ManifestFile("a.txt", sha256(b"x"), 1, mtime="2026-01-02T03:04:05Z")], [],
               fetcher({"a.txt": b"x"}))
    assert (root / "a.txt").read_bytes() == b"x"


def test_a_bad_host_url_is_refused_up_front(root):
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1"}, host_url="https://drop.test/\r\nZoneId=0")
    assert e.value.code == "bad_server_url" and after(root) == []


@posix_only
@pytest.mark.parametrize("restore,want", [(True, 0o111 & ~UMASK), (False, 0)])
def test_exec_flag_only_when_asked(root, restore, want):
    # replaces M1's test_executable_bit_is_never_set, which passed mode_exec in `key` and could not fail
    write_item(root, [ManifestFile("run.sh", sha256(b"#!/bin/sh\n"), 10, mode_exec=True)], [],
               fetcher({"run.sh": b"#!/bin/sh\n"}), restore_exec=restore)
    assert (root / "run.sh").stat().st_mode & 0o111 == want


@posix_only
def test_exec_flag_never_without_mode_exec(root):
    write_item(root, [ManifestFile("a.sh", sha256(b"x"), 1)], [], fetcher({"a.sh": b"x"}),
               restore_exec=True)
    assert (root / "a.sh").stat().st_mode & 0o111 == 0


def test_write_item_never_touches_the_process_umask(root, monkeypatch):
    # os.umask changes the mask for every thread: another thread's files would be world-writable
    def forbidden(mask):
        raise AssertionError("os.umask was called")
    monkeypatch.setattr(os, "umask", forbidden)
    write_item(root, [ManifestFile("run.sh", sha256(b"#!/bin/sh\n"), 10, mode_exec=True),
                      ManifestFile("a.txt", sha256(b"a"), 1)], ["empty"],
               fetcher({"run.sh": b"#!/bin/sh\n", "a.txt": b"a"}), sub="new", restore_exec=True)
    assert after(root) == ["new", "new/a.txt", "new/empty", "new/run.sh"]


def test_vet_gets_a_copy_of_the_planned_names(root):
    def vet(target, rels):
        rels[0] = "evil.txt"
        rels.append("more.txt")
    write(root, {"a.txt": b"1"}, vet=vet)
    assert after(root) == ["a.txt"]


def test_a_sub_folder_swapped_for_a_link_during_the_download_is_refused(tmp_path, root):
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "inbox").mkdir()

    def fetch(f, sink):
        # while the file downloads, inbox is moved away and a link to outside put in its place
        os.rename(root / "inbox", root / "was-inbox")
        symlink(outside, root / "inbox", target_is_directory=True)
        sink(b"1")

    with pytest.raises(WriteRefused) as e:
        write_item(root, manifest({"a.txt": b"1"}), [], fetch, sub="inbox")
    assert (e.value.code, e.value.detail, e.value.placed) == ("symlink_in_path", "inbox", [])
    assert after(outside) == []
    assert after(root) == ["inbox", "was-inbox"]  # no staging folder left


def test_vet_head_gets_the_first_bytes(root):
    heads = []
    write(root, {"a.bin": b"MZ\x90\x00rest"}, vet_head=lambda r, h: heads.append((r, h)))
    assert heads == [("a.bin", b"MZ\x90\x00rest")]


def test_vet_head_gets_at_most_eight_bytes_under_the_planned_name(root):
    heads = []
    write(root, {"proj/CON": b"0123456789"}, vet_head=lambda r, h: heads.append((r, h)))
    assert heads == [("proj/_CON", b"01234567")]


def test_a_vet_head_refusal_places_nothing(root):
    def refuse(rel, head):
        raise WriteRefused("blocked_type", rel)
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.bin": b"MZ"}, sub="new", vet_head=refuse)
    assert (e.value.code, e.value.placed) == ("blocked_type", []) and after(root) == []


def test_staging_lives_at_the_root(root):
    seen = []

    def fetch(f, sink):
        seen.append(sorted(os.listdir(root)))
        sink(b"1")

    write_item(root, manifest({"a.txt": b"1"}), [], fetch, sub="x/y")
    [names] = seen
    staging = [n for n in names if n.startswith(".drop-staging-")]
    assert len(staging) == 1 and STAGING.fullmatch(staging[0]) and "x" in names
    assert after(root) == ["x", "x/y", "x/y/a.txt"]


def test_created_sub_folders_are_removed_after_a_failure(root):
    with pytest.raises(WriteRefused):
        write_item(root, manifest({"a.txt": b"1"}), [], fetcher({"a.txt": b"2"}), sub="new/deeper")  # hash_mismatch
    assert after(root) == []


def test_an_existing_sub_folder_is_kept_after_a_failure(root):
    (root / "inbox").mkdir()
    with pytest.raises(WriteRefused):
        write_item(root, manifest({"a.txt": b"1"}), [], fetcher({"a.txt": b"2"}), sub="inbox/new")
    assert after(root) == ["inbox"]


def test_each_sub_segment_is_checked_for_containment(tmp_path, root, monkeypatch):
    # replaces M1's test_target_outside_the_root_is_refused, which patched _walk_sub as a whole
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "inbox").mkdir()
    real = Path.resolve
    tricked = {root / "inbox", root.resolve() / "inbox"}

    def resolve(self, strict=False):
        # a stand-in for any trick past is_link_like: root/inbox resolves outside the root
        return real(outside if self in tricked else self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1"}, sub="inbox/x")
    assert (e.value.code, e.value.detail) == ("bad_path", "outside_root")
    assert after(root) == ["inbox"] and after(outside) == []


def test_a_sub_folder_created_outside_the_root_is_refused(tmp_path, root, monkeypatch):
    # the same check right after each mkdir: a new folder that resolves outside is refused and removed
    outside = tmp_path / "outside"
    outside.mkdir()
    real = Path.resolve
    tricked = {root / "new", root.resolve() / "new"}
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: real(
        outside if self in tricked else self, strict=strict))
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1"}, sub="new/x")
    assert (e.value.code, e.value.detail) == ("bad_path", "outside_root")
    assert after(root) == [] and after(outside) == []


def test_ulid_ms_reads_the_timestamp():
    assert ulid_ms(ulid_at(1_800_000_000.5)) == 1_800_000_000_500
    assert abs(ulid_ms(new_id()) - time.time() * 1000) < 60_000


def test_stale_staging_is_swept(root):
    now = 1_800_000_000.0
    old = root / f".drop-staging-{ulid_at(now - 7200)}"; old.mkdir(); (old / "f").write_bytes(b"x")
    fresh = root / f".drop-staging-{ulid_at(now - 60)}"; fresh.mkdir()
    (root / ".drop-staging-notaulid").mkdir()
    assert sweep_staging(root, now=lambda: now) == 1
    assert not old.exists() and fresh.exists() and (root / ".drop-staging-notaulid").exists()


def test_sweep_skips_links_and_files(tmp_path, root):
    now = 1_800_000_000.0
    elsewhere = tmp_path / "elsewhere"; elsewhere.mkdir(); (elsewhere / "keep").write_bytes(b"k")
    (root / f".drop-staging-{ulid_at(now - 7200)}").write_bytes(b"a file")
    symlink(elsewhere, root / f".drop-staging-{ulid_at(now - 7201)}", target_is_directory=True)
    assert sweep_staging(root, now=lambda: now) == 0
    assert (elsewhere / "keep").exists() and len(os.listdir(root)) == 2


@posix_only  # the fallback is the POSIX path without renameat2; Windows never takes it
def test_a_clash_inside_a_fallback_move_is_not_a_name_clash(root, monkeypatch):
    monkeypatch.setattr(fsops, "_renameat2_noreplace", lambda src, dst: False)

    def clash(src, dst, *, follow_symlinks=True):
        raise FileExistsError(errno.EEXIST, "taken meanwhile")

    monkeypatch.setattr(os, "link", clash)
    tried = []
    real = safewrite.no_replace_rename
    monkeypatch.setattr(safewrite, "no_replace_rename",
                        lambda src, dst: (tried.append(dst.name), real(src, dst)))
    with pytest.raises(WriteRefused) as e:
        write(root, {"proj/a.txt": b"1"})
    assert (e.value.code, e.value.detail, e.value.placed) == ("place_failed", "proj", [])
    assert tried == ["proj"] and not (root / "proj (1)").exists()
    # the claimed folder stays, holding what was moved before the break: the refusal names it
    assert e.value.partial == "proj" and after(root) == ["proj"]


def test_a_refusal_without_a_cut_short_move_has_no_partial(root, monkeypatch):
    with pytest.raises(WriteRefused) as e:
        write_item(root, manifest({"a.txt": b"1"}), [], fetcher({"a.txt": b"2"}))
    assert e.value.partial is None


def test_any_other_placement_error_is_place_failed(root, monkeypatch):
    real = safewrite.no_replace_rename

    def rename(src, dst):
        if dst.name == "b.txt":
            raise OSError(errno.EXDEV, os.strerror(errno.EXDEV))
        real(src, dst)

    monkeypatch.setattr(safewrite, "no_replace_rename", rename)
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1", "b.txt": b"2"})
    assert (e.value.code, e.value.detail) == ("place_failed", "b.txt")
    assert e.value.placed == [root.resolve() / "a.txt"]
    assert after(root) == ["a.txt"]


def test_a_partial_placement_says_what_was_placed(root):
    (root / "b.txt").write_bytes(b"old")
    for n in range(1, 1000):
        (root / f"b ({n}).txt").write_bytes(b"old")
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1", "b.txt": b"2"})
    assert e.value.code == "too_many_clashes" and e.value.placed == [root.resolve() / "a.txt"]


def test_a_partial_placement_keeps_a_created_sub_folder(root, monkeypatch):
    real = safewrite.no_replace_rename

    def rename(src, dst):
        if dst.name == "b.txt":
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        real(src, dst)

    monkeypatch.setattr(safewrite, "no_replace_rename", rename)
    with pytest.raises(WriteRefused) as e:
        write(root, {"CON": b"1", "b.txt": b"2"}, sub="new")
    assert e.value.placed == [root.resolve() / "new" / "_CON"]
    assert e.value.renames == [Rename("CON", "_CON")]
    assert after(root) == ["new", "new/_CON"]


def test_no_mark_of_the_web_is_its_own_refusal(root, monkeypatch):
    def refuse(path, host_url=None):
        raise OSError(errno.EINVAL, "no streams here")
    monkeypatch.setattr(safewrite, "mark_of_the_web", refuse)
    with pytest.raises(WriteRefused) as e:
        write(root, {"a.txt": b"1"}, host_url="https://drop.test/")
    assert (e.value.code, e.value.detail) == ("no_mark_of_the_web", "a.txt") and after(root) == []


def test_a_sanitised_and_clashed_top_level_name_has_one_rename(root):
    (root / "_CON").write_bytes(b"old")
    assert write(root, {"CON": b"1"}).renames == [Rename("CON", "_CON (1)")]


def test_empty_directories_are_numbered_as_directories(root):
    result = write(root, {}, empty_dirs=["v1.2", "V1.2"])
    assert after(root) == ["V1.2 (1)", "v1.2"]
    assert result.renames == [Rename("V1.2", "V1.2 (1)")]


def test_files_are_fsynced_before_they_are_placed(root, monkeypatch):
    events = []
    real_fsync, real_rename = os.fsync, safewrite.no_replace_rename
    monkeypatch.setattr(os, "fsync", lambda fd: (events.append("fsync"), real_fsync(fd)))
    monkeypatch.setattr(safewrite, "no_replace_rename",
                        lambda src, dst: (events.append("rename"), real_rename(src, dst)))
    write(root, {"a.txt": b"1", "proj/b.txt": b"2", "proj/c.txt": b"3"})
    first_rename = events.index("rename")
    assert events[:first_rename] == ["fsync"] * 3
    if sys.platform != "win32":  # and the target directory after the last placement
        assert events[-1] == "fsync"


# base is 24 units; the staging folder and its two separators add 42
@pytest.mark.parametrize("planned,dir_count,ok", [
    (["a" * 150 + ".txt"], 0, True),           # 220 units staged, 236 with the stream
    (["a" * 186 + ".txt"], 0, False),          # 256 staged: M1 let it through, the stream does not fit
    (["d" * 190], 1, False),                   # an empty directory of 256 units, over 247
    (["\U0001F600" * 90 + ".txt"], 0, False)])  # 184 UTF-16 units, though only 94 characters
def test_windows_length_counts_units_stream_and_directories(planned, dir_count, ok):
    base = "C:\\Users\\owner\\Downloads"
    problem = safewrite.windows_length_problem(base, [], planned, dir_count, ".drop-staging-" + "0" * 26)
    assert (problem is None) is ok


def test_windows_length_counts_the_clash_suffix_and_the_sub_folders():
    base, staging = "C:\\Users\\owner\\Downloads", ".drop-staging-" + "0" * 26
    # staged: 66 + 176 + 16 = 258; final under a 40-unit sub: 66 + 6 (" (999)") + 176 + 16 = 264
    fits = ["p" * 170 + "/" + "x.txt"]
    assert safewrite.windows_length_problem(base, [], fits, 0, staging) is None
    assert safewrite.windows_length_problem(base, ["s" * 40], fits, 0, staging) == fits[0]
    # a file directly in the target: its parent folder, the sub, must hold too
    assert safewrite.windows_length_problem(base, ["s" * 230], ["a"], 0, staging) == "a"


def test_text_item_file():
    f, data = text_item_file({"id": "01J", "title": "a:b", "text": "hi"})
    assert (f.path, data) == ("a_b.txt", b"hi\n")
    assert text_item_file({"id": "01J", "title": "", "text": "hi"})[0].path == "01J.txt"
    assert text_item_file({"id": "01J", "title": "a\u202eb", "text": "hi"})[0].path == "01J.txt"
    assert text_item_file({"id": "01J", "title": "notes.TXT", "text": "hi"})[0].path == "notes.TXT"


def test_text_item_file_refuses_a_text_that_is_not_a_string():
    with pytest.raises(ValueError):
        text_item_file({"id": "01J", "title": "t", "text": None})


def test_every_refusal_code_is_listed():
    src = Path(safewrite.__file__).read_text(encoding="utf-8")
    assert set(re.findall(r'WriteRefused\("([a-z_]+)"', src)) <= safewrite.WRITE_REFUSED_CODES


# --- M2: the deny list ----------------------------------------------------------------------


def test_a_tool_file_inside_a_folder_item_is_written(root):
    write(root, {"myproject/CLAUDE.md": b"x", "myproject/.vscode/tasks.json": b"{}",
                 "myproject/a.txt": b"a"})
    assert (root / "myproject" / "CLAUDE.md").read_bytes() == b"x"
    assert (root / "myproject" / ".vscode" / "tasks.json").read_bytes() == b"{}"
    assert (root / "myproject" / "a.txt").read_bytes() == b"a"


@pytest.mark.parametrize("content", [{"CLAUDE.md": b"x"}, {".claude/settings.json": b"{}"}])
def test_a_top_level_tool_file_or_folder_is_refused(root, content):
    with pytest.raises(WriteRefused) as e:
        write(root, content)
    assert e.value.code == "denied" and after(root) == []


def test_allow_tool_files_writes_it(root):
    write(root, {"CLAUDE.md": b"x"}, allow_tool_files=True)
    assert (root / "CLAUDE.md").read_bytes() == b"x"


def test_a_denied_path_is_refused_before_anything_is_created(root):
    with pytest.raises(WriteRefused) as e:
        write(root, {"authorized_keys": b"k"}, sub=".ssh", denied_paths=[root / ".ssh"],
              allow_tool_files=True)
    assert (e.value.code, e.value.detail) == ("denied", "protected") and after(root) == []


def test_a_tool_folder_sub_is_refused(root):
    with pytest.raises(WriteRefused) as e:
        write(root, {"pre-commit": b"x"}, sub=".git/hooks", allow_tool_files=True)
    assert e.value.code == "denied" and after(root) == []


def test_the_deny_check_runs_before_vet(root):
    with pytest.raises(WriteRefused) as e:
        write(root, {"CLAUDE.md": b"x"}, vet=lambda t, r: pytest.fail("vet ran"))
    assert e.value.code == "denied"


def test_a_denied_path_reached_through_a_link_is_refused(tmp_path):
    real = tmp_path / "real"; (real / ".ssh").mkdir(parents=True)
    home = tmp_path / "home"
    symlink(real, home, target_is_directory=True)
    with pytest.raises(WriteRefused) as e:
        write(home, {".ssh/authorized_keys": b"k"}, denied_paths=[home / ".ssh"])
    assert e.value.code == "denied" and after(real) == [".ssh"]


# --- deny list, fix round 1 -----------------------------------------------------------------


def refused_write(root, content, **kw):
    with pytest.raises(WriteRefused) as e:
        write(root, content, **kw)
    assert e.value.code == "denied"
    return e.value.detail


@pytest.fixture
def worktree(tmp_path):
    wt = tmp_path / "repo" / ".claude" / "worktrees" / "wt"
    wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: ../../../.git/worktrees/wt\n", encoding="utf-8")
    return wt


def test_a_worktree_with_a_git_entry_is_accepted(worktree):
    write(worktree, {"a.txt": b"a", "proj/CLAUDE.md": b"x"})
    (worktree / "src").mkdir()
    write(worktree / "src", {"b.txt": b"b"})
    assert (worktree / "a.txt").read_bytes() == b"a" and (worktree / "src" / "b.txt").exists()


def test_the_same_layout_without_git_is_refused(worktree):
    (worktree / ".git").unlink()
    assert refused_write(worktree, {"a.txt": b"a"}) == "tool_folder"
    assert after(worktree) == []


@pytest.mark.parametrize("below", [".claude/commands", ".vscode", ".git-dir"])
def test_tool_folders_inside_a_worktree_are_refused(worktree, below):
    if below == ".git-dir":  # a worktree whose .git is a folder, as a main checkout's is
        (worktree / ".git").unlink(); (worktree / ".git").mkdir()
        below = ".git"
    target = worktree.joinpath(*below.split("/")); target.mkdir(parents=True, exist_ok=True)
    assert refused_write(target, {"a.txt": b"a"}, allow_tool_files=True) == "tool_folder"
    assert list(target.iterdir()) == []


@pytest.mark.parametrize("out", [".claude", ".claude/worktrees", ".claude/skills/s"])
def test_claude_folders_of_a_checkout_are_refused(worktree, out):
    target = worktree.parents[2].joinpath(*out.split("/")); target.mkdir(parents=True, exist_ok=True)
    assert refused_write(target, {"a.txt": b"a"}, allow_tool_files=True) == "tool_folder"


def test_a_worktree_like_sub_is_refused(worktree):
    assert refused_write(worktree, {"a.txt": b"a"}, sub=".claude/worktrees/x") == "tool_folder"
    assert refused_write(worktree.parents[2], {"a.txt": b"a"},
                         sub=".claude/worktrees/wt") == "tool_folder"
    assert not (worktree / ".claude").exists()


def test_a_top_level_tool_name_is_still_refused_in_a_worktree(worktree):
    assert refused_write(worktree, {"CLAUDE.md": b"x"}) == "tool_name"


def test_a_worktree_under_a_protected_folder_is_refused(tmp_path):
    wt = tmp_path / "home" / ".claude" / "worktrees" / "wt"; wt.mkdir(parents=True)
    (wt / ".git").write_text("gitdir: x\n", encoding="utf-8")
    assert refused_write(wt, {"a.txt": b"a"}, denied_paths=[tmp_path / "home" / ".claude"]) \
        == "protected"


def test_a_dot_name_straight_into_home_is_refused(root):
    assert refused_write(root, {".unlisted": b"x"}, home=root, allow_tool_files=True) \
        == "home_dotfile"
    write(root, {"notes/.hidden": b"x"}, home=root)
    assert (root / "notes" / ".hidden").exists()


def test_a_home_reached_through_a_link_is_still_home(tmp_path):
    real = tmp_path / "real"; real.mkdir()
    home = tmp_path / "home"
    symlink(real, home, target_is_directory=True)
    assert refused_write(real, {".unlisted": b"x"}, home=home) == "home_dotfile"


def test_a_repository_layout_completed_across_items_is_refused(root):
    (root / "HEAD").write_bytes(b"ref: refs/heads/main\n"); (root / "objects").mkdir()
    assert refused_write(root, {"refs/heads/main": b"0" * 40}) == "git_layout"
    assert sorted(os.listdir(root)) == ["HEAD", "objects"]
    write(root, {"refs/heads/main": b"0" * 40}, allow_tool_files=True)
    assert (root / "refs" / "heads" / "main").exists()


# Off Windows `STARTU~1` is refused by its shape alone (SHORT_NAME); `StartupAlias` keeps the
# resolved-target check itself under test there.
@pytest.mark.parametrize("alias", ["STARTU~1", "StartupAlias"])
def test_a_short_name_alias_of_a_protected_folder_is_refused(root, monkeypatch, alias):
    # Windows 8.3 names (STARTU~1 for Startup) cannot be made on the CI runners: an existing
    # folder whose real path the patched realpath reports as the protected one stands in.
    (root / "Startup").mkdir(); (root / alias).mkdir()
    real_realpath = os.path.realpath

    def realpath(path, *args, **kwargs):
        if os.fspath(path).endswith(alias):
            return str(root / "Startup")
        return real_realpath(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", realpath)
    assert refused_write(root, {"a.txt": b"a"}, sub=alias,
                         denied_paths=[root / "Startup"]) == "protected"
    assert refused_write(root, {"a.txt": b"a"}, sub=f"{alias}/more",
                         denied_paths=[root / "Startup"]) == "protected"
    monkeypatch.undo()
    assert after(root) == sorted([alias, "Startup"])


def test_with_real_paths_adds_where_a_link_leads(tmp_path):
    from drop.common.fsops import with_real_paths

    real = tmp_path / "real"; real.mkdir()
    link = tmp_path / "link"
    symlink(real, link, target_is_directory=True)
    assert with_real_paths([link / ".ssh"]) == [link / ".ssh", real.resolve() / ".ssh"]
    assert with_real_paths([real]) == [real]


def test_a_commondir_repository_is_refused_in_one_item_or_across_two(root):
    item = {"HEAD": b"ref: refs/heads/main\n", "commondir": b"x\n", "x/objects/ab": b"o",
            "x/refs/heads/main": b"0" * 40, "x/config": b"[core]\n"}
    assert refused_write(root, item) == "git_layout"
    assert after(root) == []
    write(root, {"HEAD": b"ref: refs/heads/main\n"})
    assert refused_write(root, {"commondir": b"x\n"}) == "git_layout"
    write(root, {"commondir": b"x\n"}, allow_tool_files=True)
    assert sorted(os.listdir(root)) == ["HEAD", "commondir"]


# --- security fix after push: F1, F2 --------------------------------------------------------


@pytest.mark.parametrize("sub", [".vim/plugin", ".config/nvim", ".x", ".bashrc.d"])
def test_a_dot_folder_below_home_through_the_sub_is_refused(root, sub):
    assert refused_write(root, {"evil.vim": b"x"}, sub=sub, home=root) == "home_dotfile"
    assert after(root) == []


def test_a_root_inside_a_dot_folder_of_home_still_takes_deliveries(tmp_path):
    home = tmp_path / "home"
    inbox = home / ".drop-inbox"; inbox.mkdir(parents=True)
    write(inbox, {"a.txt": b"a"}, home=home)
    write(inbox, {"b.txt": b"b"}, sub="x", home=home)
    work = home / "work"; work.mkdir()
    write(work, {"ci.yml": b"c"}, sub=".github", home=home)
    assert sorted(after(home)) == [".drop-inbox", ".drop-inbox/a.txt", ".drop-inbox/x",
                                   ".drop-inbox/x/b.txt", "work", "work/.github",
                                   "work/.github/ci.yml"]


def test_an_item_climbing_out_of_a_root_below_home_stays_refused(tmp_path):
    home = tmp_path / "home"; work = home / "work"; work.mkdir(parents=True)
    with pytest.raises(WriteRefused) as e:
        write(work, {"../.ssh/authorized_keys": b"k"}, home=home)
    assert e.value.code == "bad_path" and after(home) == ["work"]


@pytest.mark.skipif(sys.platform == "win32", reason="the rule for mounted Windows drives")
def test_a_windows_startup_folder_on_a_mounted_drive_is_refused(tmp_path):
    root = tmp_path / "mnt" / "c" / "Users" / "o" / "AppData"
    root.mkdir(parents=True)
    with pytest.raises(WriteRefused) as e:
        write(root, {"Start Menu/Programs/Startup/x.lnk": b"x"},
              sub="Roaming/Microsoft/Windows")
    assert (e.value.code, e.value.detail) == ("denied", "protected") and after(root) == []


@pytest.mark.skipif(sys.platform == "win32", reason="the rule for mounted Windows drives")
@pytest.mark.parametrize("sub,item", [
    ("Roaming/MICROS~1/Windows", "STARTM~1/Programs/Startup/x.lnk"),
    ("Roaming", "micros~1/windows/startm~1/programs/startup/x.lnk"),
])
def test_a_short_name_spelling_of_a_startup_folder_is_refused(tmp_path, sub, item):
    root = tmp_path / "mnt" / "c" / "Users" / "o" / "AppData"
    root.mkdir(parents=True)
    with pytest.raises(WriteRefused) as e:
        write(root, {item: b"x"}, sub=sub)
    assert (e.value.code, e.value.detail) == ("denied", "protected") and after(root) == []


@pytest.mark.skipif(sys.platform == "win32", reason="the rule for mounted Windows drives")
def test_a_root_with_a_short_name_is_refused_off_windows(tmp_path):
    root = tmp_path / "PROGRA~1"; root.mkdir()
    assert refused_write(root, {"a.txt": b"a"}, sub="x") == "protected"
    assert after(root) == []


@windows_only
def test_a_real_short_name_of_a_protected_folder_is_refused_on_windows(root):
    import ctypes

    protected = root / "Protected Folder Long Name"
    protected.mkdir()
    buffer = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetShortPathNameW(str(protected), buffer, len(buffer))
    short = Path(buffer.value).name
    if not short or short == protected.name:
        pytest.skip("this volume makes no 8.3 names")
    assert refused_write(root, {"a.txt": b"a"}, sub=short, denied_paths=[protected]) == "protected"
    assert list(protected.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32", reason="the rule for mounted Windows drives")
def test_a_windows_profile_on_a_mount_keeps_its_home_rules(tmp_path):
    profile = tmp_path / "mnt" / "c" / "Users" / "o"
    (profile / "Downloads").mkdir(parents=True)
    assert refused_write(profile, {"authorized_keys": b"k"}, sub=".ssh") == "protected"
    assert refused_write(profile, {"evil.vim": b"x"}, sub=".vim/plugin") == "home_dotfile"
    assert refused_write(tmp_path / "mnt" / "c" / "Users", {"k": b"k"}, sub="o/.ssh") == "protected"
    write(profile / "Downloads", {".x/a.txt": b"a"})
    write(profile, {"a.txt": b"a"}, sub="Documents/notes")
    assert sorted(after(profile)) == ["Documents", "Documents/notes", "Documents/notes/a.txt",
                                      "Downloads", "Downloads/.x", "Downloads/.x/a.txt"]


@pytest.mark.skipif(sys.platform == "win32", reason="the rule for mounted Windows drives")
def test_windows_drops_config_on_a_mounted_profile_is_refused(tmp_path):
    profile = tmp_path / "c" / "Users" / "o"; profile.mkdir(parents=True)
    assert refused_write(profile, {"agent.toml": b"x"}, sub="AppData/Roaming/Drop") == "protected"
    assert refused_write(profile, {"AppData/Roaming/Drop/agent.toml": b"x"}) == "protected"
    assert after(profile) == []


# --- final fix wave, A3b: a repository layout assembled through the sub chain -----------------


def test_a_layout_assembled_through_sub_folders_is_refused_at_the_step_that_completes_it(root):
    write(root, {"HEAD": b"ref: refs/heads/main\n", "config": b"[core]\n"}, sub="proj")
    write(root, {"pack": b"x"}, sub="proj/objects")  # HEAD and objects: not a repository yet
    assert refused_write(root, {"main": b"0" * 40}, sub="proj/refs") == "git_layout"
    assert sorted(os.listdir(root / "proj")) == ["HEAD", "config", "objects"]
    assert refused_write(root, {"main": b"0" * 40}, sub="proj/refs/heads") == "git_layout"
    assert sorted(os.listdir(root / "proj")) == ["HEAD", "config", "objects"]


def test_the_reverse_order_is_refused_too(root):
    write(root, {"a": b"x"}, sub="proj/objects")
    write(root, {"b": b"x"}, sub="proj/refs")
    assert refused_write(root, {"HEAD": b"ref: refs/heads/main\n", "config": b"[core]\n"},
                         sub="proj") == "git_layout"
    assert sorted(os.listdir(root / "proj")) == ["objects", "refs"]


def test_a_worktree_style_layout_through_a_sub_folder_is_refused(root):
    write(root, {"HEAD": b"ref: refs/heads/main\n"}, sub="wt")
    assert refused_write(root, {"x": b"x"}, sub="wt/commondir") == "git_layout"


def test_layout_names_through_sub_compare_ignoring_case(root):
    write(root, {"head": b"ref: refs/heads/main\n"}, sub="proj")
    write(root, {"a": b"x"}, sub="proj/Objects")
    assert refused_write(root, {"b": b"x"}, sub="proj/REFS") == "git_layout"


def test_nothing_is_written_into_a_repository_that_is_already_there(root):
    repo = root / "repo"
    for name in ("objects", "refs", "hooks"):
        (repo / name).mkdir(parents=True)
    (repo / "HEAD").write_bytes(b"ref: refs/heads/main\n")
    assert refused_write(root, {"pre-commit": b"x"}, sub="repo/hooks") == "git_layout"
    assert refused_write(root, {"a.txt": b"x"}, sub="repo") == "git_layout"
    assert os.listdir(repo / "hooks") == []


def test_a_git_name_in_the_sub_path_is_a_tool_folder(root):
    assert refused_write(root, {"x": b"x"}, sub="proj/.git/hooks") == "tool_folder"
    assert refused_write(root, {"x": b"x"}, sub="proj/.GIT") == "tool_folder"


def test_an_hg_name_in_the_sub_path_or_the_root_is_a_tool_folder(root):
    # `.hg` is a tool name: `deny.check` refuses a target inside one, root included, whoever
    # writes (the agent never lifts it; `--allow-tool-files` does not lift it either).
    assert refused_write(root, {"hgrc": b"x"}, sub="proj/.hg") == "tool_folder"
    assert refused_write(root, {"x": b"x"}, sub="proj/.HG/store") == "tool_folder"
    assert refused_write(root, {"x": b"x"}, sub="proj/.Hg", allow_tool_files=True) == "tool_folder"
    (root / "repo" / ".hg" / "inbox").mkdir(parents=True)
    assert refused_write(root / "repo" / ".hg" / "inbox", {"x": b"x"}) == "tool_folder"
    assert refused_write(root / "repo" / ".hg", {"hgrc": b"x"}) == "tool_folder"
    assert after(root) == ["repo", "repo/.hg", "repo/.hg/inbox"]


def test_a_short_name_alias_of_an_hg_folder_is_refused(root, monkeypatch):
    # An 8.3 alias of an existing .hg (Windows resolves `HG~1`): a folder whose real path the
    # patched realpath reports as the .hg stands in, as the protected-folder test above does.
    (root / "proj" / ".hg").mkdir(parents=True)
    (root / "proj" / "HgAlias").mkdir()
    real_realpath = os.path.realpath

    def realpath(path, *args, **kwargs):
        if os.fspath(path).endswith("HgAlias"):
            return str(root / "proj" / ".hg")
        return real_realpath(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", realpath)
    assert refused_write(root, {"hgrc": b"x"}, sub="proj/HgAlias") == "tool_folder"
    assert refused_write(root, {"x": b"x"}, sub="proj/HgAlias/store") == "tool_folder"
    monkeypatch.undo()
    assert after(root) == ["proj", "proj/.hg", "proj/HgAlias"]


def test_folders_merely_named_objects_or_refs_are_written(root):
    write(root, {"a.txt": b"x"}, sub="proj/objects")
    write(root, {"b.txt": b"x"}, sub="proj/refs")
    write(root, {"notes.md": b"x"}, sub="proj")
    write(root, {"c.txt": b"x"}, sub="proj/objects/more")
    assert sorted(os.listdir(root / "proj")) == ["notes.md", "objects", "refs"]


def test_drop_gets_flag_still_lifts_the_layout_rule_through_sub(root):
    write(root, {"HEAD": b"ref: refs/heads/main\n"}, sub="proj")
    write(root, {"a": b"x"}, sub="proj/objects")
    write(root, {"main": b"0" * 40}, sub="proj/refs", allow_tool_files=True)
    assert (root / "proj" / "refs" / "main").exists()
