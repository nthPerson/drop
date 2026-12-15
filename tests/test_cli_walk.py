import os
import sys
from datetime import datetime
from pathlib import Path

import pytest

from drop.cli import walk
from drop.cli.errors import CliError
from drop.cli.walk import DEFAULT_EXCLUDES, plan_send


def _symlink_or_skip(target, link, *, target_is_directory=False):
    try:
        os.symlink(target, link, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks cannot be made here")


def _refusal(paths, excludes=DEFAULT_EXCLUDES):
    with pytest.raises(CliError) as caught:
        plan_send(paths, excludes=excludes)
    return caught.value


def test_walk_defaults_and_skips(tmp_path):
    p = tmp_path / "proj"; (p / "sub").mkdir(parents=True); (p / ".git").mkdir()
    (p / "a.txt").write_text("a"); (p / ".git" / "HEAD").write_text("x")
    (p / "node_modules").mkdir(); (p / "node_modules" / "m.js").write_text("m")
    (p / ".DS_Store").write_bytes(b"\0")
    items, skipped = plan_send([p], excludes=DEFAULT_EXCLUDES)
    assert [(i.kind, i.title, [f.rel for f in i.files], i.empty_dirs) for i in items] == \
        [("dir", "proj", ["proj/a.txt"], ["proj/sub"])]
    assert sorted((s.rel, s.reason) for s in skipped) == [
        ("proj/.DS_Store", "excluded"), ("proj/.git", "excluded"), ("proj/node_modules", "excluded")]


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_symlinks_are_skipped(tmp_path):
    outside = tmp_path / "outside"; outside.mkdir(); (outside / "secret.txt").write_text("s")
    p = tmp_path / "proj"; p.mkdir(); (p / "a.txt").write_text("a")
    _symlink_or_skip(p / "a.txt", p / "link")
    _symlink_or_skip(outside, p / "away", target_is_directory=True)
    items, skipped = plan_send([p], excludes=DEFAULT_EXCLUDES)
    assert [f.rel for f in items[0].files] == ["proj/a.txt"] and items[0].empty_dirs == []
    assert sorted((s.rel, s.reason) for s in skipped) == [
        ("proj/away", "symlink"), ("proj/link", "symlink")]


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_a_symlink_named_on_the_line_is_skipped_too(tmp_path):
    (tmp_path / "a.txt").write_text("a")
    _symlink_or_skip(tmp_path / "a.txt", tmp_path / "link.txt")
    items, skipped = plan_send([tmp_path / "a.txt", tmp_path / "link.txt"],
                               excludes=DEFAULT_EXCLUDES)
    assert [(i.kind, [f.rel for f in i.files]) for i in items] == [("file", ["a.txt"])]
    assert [(s.rel, s.reason) for s in skipped] == [("link.txt", "symlink")]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
def test_special_files_are_skipped(tmp_path):
    p = tmp_path / "proj"; p.mkdir(); (p / "a.txt").write_text("a")
    os.mkfifo(p / "pipe")
    items, skipped = plan_send([p], excludes=DEFAULT_EXCLUDES)
    assert [f.rel for f in items[0].files] == ["proj/a.txt"]
    assert [(s.rel, s.reason) for s in skipped] == [("proj/pipe", "special")]


def test_flags_override_the_defaults(tmp_path):
    p = tmp_path / "proj"; (p / ".git").mkdir(parents=True)
    (p / ".git" / "HEAD").write_text("x"); (p / "x.log").write_text("log"); (p / "a.txt").write_text("a")
    items, skipped = plan_send([p], excludes=())
    assert [f.rel for f in items[0].files] == ["proj/.git/HEAD", "proj/a.txt", "proj/x.log"]
    assert skipped == []
    items, skipped = plan_send([p], excludes=(*DEFAULT_EXCLUDES, "*.log"))
    assert [f.rel for f in items[0].files] == ["proj/a.txt"]
    assert sorted((s.rel, s.reason) for s in skipped) == [
        ("proj/.git", "excluded"), ("proj/x.log", "excluded")]


def test_loose_files_are_one_item_in_argument_order_and_each_folder_its_own(tmp_path):
    for name in ("b.txt", "a.txt"):
        (tmp_path / name).write_text(name)
    for d in ("d1", "d2"):
        (tmp_path / d).mkdir(); (tmp_path / d / "x").write_text(d)
    items, _ = plan_send([tmp_path / "d1", tmp_path / "b.txt", tmp_path / "d2",
                          tmp_path / "a.txt"], excludes=DEFAULT_EXCLUDES)
    assert [(i.kind, i.title, [f.rel for f in i.files]) for i in items] == [
        ("files", "2 files", ["b.txt", "a.txt"]), ("dir", "d1", ["d1/x"]), ("dir", "d2", ["d2/x"])]
    one, _ = plan_send([tmp_path / "a.txt"], excludes=DEFAULT_EXCLUDES)
    assert [(i.kind, i.title) for i in one] == [("file", "a.txt")]


def test_local_file_fields(tmp_path):
    f = tmp_path / "run.sh"; f.write_bytes(b"#!/bin/sh\n")  # bytes: Windows text mode writes \r\n
    os.utime(f, (1_800_000_000, 1_800_000_000))
    if sys.platform != "win32":
        f.chmod(0o755)
    [item], _ = plan_send([f], excludes=DEFAULT_EXCLUDES)
    [local] = item.files
    assert (local.path, local.rel, local.size, local.mtime) == (f, "run.sh", 10,
                                                                "2027-01-15T08:00:00Z")
    assert local.mode_exec is (sys.platform != "win32")


@pytest.mark.parametrize("error", [OSError, ValueError, OverflowError])
def test_a_modification_time_that_cannot_be_converted_is_sent_as_none(tmp_path, monkeypatch,
                                                                      error):
    # Windows raises OSError for a time before 1970; absurd times raise the other two anywhere.
    class Unconvertible(datetime):
        @classmethod
        def fromtimestamp(cls, *args, **kwargs):
            raise error("timestamp out of range")

    monkeypatch.setattr(walk, "datetime", Unconvertible)
    f = tmp_path / "old.txt"; f.write_text("x")
    [item], _ = plan_send([f], excludes=DEFAULT_EXCLUDES)
    assert [(local.rel, local.mtime) for local in item.files] == [("old.txt", None)]


def test_empty_folders_are_listed_only_where_nothing_is_below(tmp_path):
    p = tmp_path / "proj"; (p / "a" / "b").mkdir(parents=True); (p / "c").mkdir()
    (p / "c" / "Thumbs.db").write_bytes(b"x")
    items, _ = plan_send([p], excludes=DEFAULT_EXCLUDES)
    assert (items[0].files, items[0].empty_dirs) == ([], ["proj/a/b", "proj/c"])
    (tmp_path / "empty").mkdir()
    items, _ = plan_send([tmp_path / "empty"], excludes=DEFAULT_EXCLUDES)
    assert [(i.kind, i.files, i.empty_dirs) for i in items] == [("dir", [], ["empty"])]


def test_a_named_path_is_matched_against_the_excludes_by_its_own_name(tmp_path):
    (tmp_path / "node_modules").mkdir(); (tmp_path / "node_modules" / "m.js").write_text("m")
    (tmp_path / "a.txt").write_text("a"); (tmp_path / "x.log").write_text("l")
    paths = [tmp_path / "a.txt", tmp_path / "node_modules", tmp_path / "x.log"]
    items, skipped = plan_send(paths, excludes=(*DEFAULT_EXCLUDES, "*.log"))
    assert [(i.kind, [f.rel for f in i.files]) for i in items] == [("file", ["a.txt"])]
    assert [(s.rel, s.reason) for s in skipped] == [
        ("node_modules", "excluded"), ("x.log", "excluded")]
    items, skipped = plan_send([tmp_path / "node_modules"], excludes=())
    assert [f.rel for f in items[0].files] == ["node_modules/m.js"] and skipped == []


class _VanishingEntry:
    """A directory entry whose file is gone by the time it is stat'ed."""

    name, path = "gone.txt", "/nowhere/gone.txt"

    def is_symlink(self): return False
    def is_junction(self): return False
    def is_dir(self, follow_symlinks=True): return False
    def is_file(self, follow_symlinks=True): return True
    def stat(self, follow_symlinks=True): raise FileNotFoundError(2, "gone")


class _Scan(list):
    def __enter__(self): return self
    def __exit__(self, *exc): return False


def test_an_entry_that_vanishes_during_the_walk_is_unreadable(tmp_path, monkeypatch):
    p = tmp_path / "proj"; p.mkdir()
    monkeypatch.setattr(os, "scandir", lambda path: _Scan([_VanishingEntry()]))
    items, skipped = plan_send([p], excludes=DEFAULT_EXCLUDES)
    assert [(i.files, i.empty_dirs) for i in items] == [([], ["proj"])]
    assert [(s.rel, s.reason) for s in skipped] == [("proj/gone.txt", "unreadable")]


def test_the_current_folder_is_named_after_itself(tmp_path, monkeypatch):
    p = tmp_path / "proj"; p.mkdir(); (p / "a.txt").write_text("a")
    monkeypatch.chdir(p)
    items, _ = plan_send([Path(".")], excludes=DEFAULT_EXCLUDES)
    assert [(i.title, [f.rel for f in i.files]) for i in items] == [("proj", ["proj/a.txt"])]


def test_a_missing_path_is_not_found(tmp_path):
    e = _refusal([tmp_path / "nope.txt"])
    assert (e.exit_code, e.code) == (2, "not_found") and "nope.txt" in e.message


def test_two_loose_files_with_one_name_clash(tmp_path):
    for d in ("one", "two"):
        (tmp_path / d).mkdir(); (tmp_path / d / "x.txt").write_text(d)
    e = _refusal([tmp_path / "one" / "x.txt", tmp_path / "two" / "x.txt"])
    assert (e.exit_code, e.code) == (1, "name_clash")
    assert e.message == "Two files are both named x.txt; send them separately or inside a folder."


def test_names_are_nfc(tmp_path):
    p = tmp_path / "résumés"; p.mkdir(); (p / "é.txt").write_text("e")
    items, _ = plan_send([p], excludes=DEFAULT_EXCLUDES)
    assert items[0].title == "résumés"
    assert [f.rel for f in items[0].files] == ["résumés/é.txt"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot hold such names")
def test_a_path_the_server_would_refuse_is_refused_before_anything_is_sent(tmp_path):
    p = tmp_path / "proj"; p.mkdir(); (p / "bad\x01name").write_text("x")
    e = _refusal([p])
    assert (e.exit_code, e.code) == (5, "bad_path") and "proj/bad" in e.message


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot hold such names")
def test_names_equal_after_nfc_are_refused(tmp_path):
    p = tmp_path / "proj"; p.mkdir()
    (p / "é").write_text("1"); (p / "é").write_text("2")
    if len(os.listdir(p)) != 2:
        pytest.skip("this file system normalises names")
    assert (_refusal([p]).exit_code, _refusal([p]).code) == (5, "bad_path")


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0,
                    reason="permissions do not bind here")
def test_an_unreadable_folder_or_file_is_skipped(tmp_path):
    p = tmp_path / "proj"; (p / "locked").mkdir(parents=True)
    (p / "a.txt").write_text("a"); (p / "secret.txt").write_text("s")
    (p / "locked").chmod(0); (p / "secret.txt").chmod(0)
    try:
        items, skipped = plan_send([p], excludes=DEFAULT_EXCLUDES)
    finally:
        (p / "locked").chmod(0o700); (p / "secret.txt").chmod(0o600)
    assert [f.rel for f in items[0].files] == ["proj/a.txt"] and items[0].empty_dirs == []
    assert sorted((s.rel, s.reason) for s in skipped) == [
        ("proj/locked", "unreadable"), ("proj/secret.txt", "unreadable")]


def test_hg_is_left_out_by_default_like_git(tmp_path):
    p = tmp_path / "proj"; (p / ".hg").mkdir(parents=True)
    (p / "a.txt").write_text("a"); (p / ".hg" / "hgrc").write_text("x"); (p / ".hgignore").write_text("i")
    items, skipped = plan_send([p], excludes=DEFAULT_EXCLUDES)
    assert sorted(f.rel for f in items[0].files) == ["proj/.hgignore", "proj/a.txt"]
    assert [(s.rel, s.reason) for s in skipped] == [("proj/.hg", "excluded")]
    assert DEFAULT_EXCLUDES[:2] == (".git", ".hg")
