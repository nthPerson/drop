import unicodedata
from pathlib import PureWindowsPath

import pytest

from drop.common import destinations, safewrite
from drop.common.destinations import (
    DEFAULT_ROOTS,
    MACHINE_NAME,
    ROOT_ALIAS,
    is_root_alias,
    normalize_sub,
)
from drop.common.paths import PathError
from tests.test_safewrite import HOSTILE_SUBS

NFD = unicodedata.normalize("NFD", "caf\u00e9")
NFC = unicodedata.normalize("NFC", "caf\u00e9")


@pytest.mark.parametrize("raw,expected", [("", ""), ("a/b", "a/b"), (NFD, NFC),
                                          (f"x/{NFD}", f"x/{NFC}")])
def test_normalize_sub_accepts(raw, expected):
    assert normalize_sub(raw) == expected


@pytest.mark.parametrize("raw", ["../x", "/x", "a//b", "a/./b", "a\\b", "a\u202eb", "a\x00b"])
def test_normalize_sub_refuses_a_bad_path(raw):
    with pytest.raises(PathError):
        normalize_sub(raw)


@pytest.mark.parametrize("raw", ["D:evil", "CON", "x.", "a/CON", "a?", "x "])
def test_normalize_sub_refuses_a_name_windows_would_change(raw):
    with pytest.raises(ValueError):
        normalize_sub(raw)


@pytest.mark.parametrize("sub", HOSTILE_SUBS)
def test_normalize_sub_agrees_with_the_writer(sub):
    with pytest.raises(safewrite.WriteRefused):
        safewrite.sub_segments(sub)
    with pytest.raises(ValueError):
        normalize_sub(sub)


@pytest.mark.parametrize("sub", ["", "inbox", "inbox/receipts 2026", "a/b.c/d", ".hidden/x"])
def test_accepted_subs_are_the_writers_too(sub):
    assert normalize_sub(sub).split("/") == (safewrite.sub_segments(sub) or [""])


def test_a_drive_like_segment_never_reaches_a_windows_join():
    for raw in ("D:evil", "a/C:x", "x:"):
        with pytest.raises((ValueError, PathError)):
            normalize_sub(raw)
    assert PureWindowsPath("C:/root").joinpath(*normalize_sub("a/b").split("/")).drive == "C:"


@pytest.mark.parametrize("alias,ok", [
    ("inbox", True), ("downloads", True), ("music_2", True), ("a-b", True), ("a" * 32, True),
    ("notify", False), ("", False), ("Inbox", False), ("1abc", False), ("a" * 33, False),
    ("a b", False), ("a/b", False), ("inbox\n", False)])
def test_root_alias(alias, ok):
    assert is_root_alias(alias) is ok


def test_default_roots_are_aliases():
    assert DEFAULT_ROOTS == ("inbox", "downloads")
    assert all(is_root_alias(r) for r in DEFAULT_ROOTS)
    assert ROOT_ALIAS.pattern == r"[a-z][a-z0-9_-]{0,31}"


def test_machine_name_moved_unchanged():
    from drop.server import enrollment

    assert enrollment.MACHINE_NAME is MACHINE_NAME is destinations.MACHINE_NAME
    assert MACHINE_NAME.pattern == r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
