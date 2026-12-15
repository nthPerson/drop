import pytest

from drop.common.names import (
    WINDOWS_MAX_DIR,
    WINDOWS_MAX_PATH,
    ZONE_STREAM,
    Rename,
    numbered,
    plan_paths,
    safe_segment,
    utf16_units,
)
from drop.common.paths import PathError


@pytest.mark.parametrize("raw,want", [
    ("CON", "_CON"), ("aux.txt", "_aux.txt"), ("Lpt1.log", "_Lpt1.log"), ("com9", "_com9"),
    ("COM\u00b9.txt", "_COM\u00b9.txt"), ("lpt\u00b3", "_lpt\u00b3"), ("nul.tar.gz", "_nul.tar.gz"),
    ("notes. ", "notes"), ("v2..", "v2"), ("a<b>:c?.txt", "a_b__c_.txt"), ('x"y|z*', "x_y_z_"),
    ("...", "_"), (" ", "_"), ("CONSOLE", "CONSOLE"), ("COM0", "COM0"), ("COM10", "COM10"),
    ("xCON", "xCON"), ("CON .txt", "_CON .txt"), ("report.pdf", "report.pdf"),
    ("CONIN$", "_CONIN$"), ("conout$.txt", "_conout$.txt"),
])
def test_safe_segment(raw, want):
    assert safe_segment(raw) == want


@pytest.mark.parametrize("name,n,is_dir,want", [
    ("report.pdf", 1, False, "report (1).pdf"), ("archive.tar.gz", 2, False, "archive.tar (2).gz"),
    (".bashrc", 1, False, ".bashrc (1)"), ("proj", 1, True, "proj (1)"),
    ("v1.2", 1, True, "v1.2 (1)")])
def test_numbered(name, n, is_dir, want):
    assert numbered(name, n, is_dir=is_dir) == want


def test_plan_paths_renames_a_directory_for_all_its_descendants():
    paths, renames = plan_paths(["p/Docs/a", "p/docs/b", "p/docs/c/d"])
    assert paths == ["p/Docs/a", "p/docs (1)/b", "p/docs (1)/c/d"]
    assert renames == [Rename("p/docs/b", "p/docs (1)/b"), Rename("p/docs/c/d", "p/docs (1)/c/d")]


def test_plan_paths_case_collision_of_files():
    paths, renames = plan_paths(["proj/Readme.md", "proj/README.md"])
    assert paths == ["proj/Readme.md", "proj/README (1).md"]
    assert renames == [Rename("proj/README.md", "proj/README (1).md")]


def test_plan_paths_collision_after_sanitising():
    paths, renames = plan_paths(["proj/a:b", "proj/a_b"])
    assert paths == ["proj/a_b", "proj/a_b (1)"]
    assert renames == [Rename("proj/a:b", "proj/a_b"), Rename("proj/a_b", "proj/a_b (1)")]


def test_plan_paths_numbered_name_that_is_taken_moves_on():
    paths, _ = plan_paths(["p/a", "p/a (1)", "p/A"])
    assert paths == ["p/a", "p/a (1)", "p/A (2)"]


def test_plan_paths_nfd_becomes_nfc_without_rename():
    paths, renames = plan_paths(["proj/cafe\u0301.txt"])
    assert paths == ["proj/caf\u00e9.txt"]
    assert renames == []


def test_plan_paths_collision_after_casefold_and_nfc():
    paths, _ = plan_paths(["p/STRASSE.txt", "p/stra\u00dfe.txt"])
    assert paths == ["p/STRASSE.txt", "p/stra\u00dfe (1).txt"]


def test_plan_paths_keeps_order_and_leaves_clean_paths_alone():
    clean = ["b/x.txt", "a/y.txt", "b/sub/z"]
    assert plan_paths(clean) == (clean, [])


@pytest.mark.parametrize("raw,code", [
    (["../evil.txt"], "dotdot"), (["/etc/passwd"], "absolute"),
    (["C:/Windows/win.ini"], "drive_letter"), (["proj\\..\\x"], "backslash"),
    (["proj/\u202etxt.exe"], "bidi_override"), (["proj/a.txt", "proj/a.txt"], "duplicate"),
])
def test_plan_paths_validates_first(raw, code):
    with pytest.raises(PathError) as e:
        plan_paths(raw)
    assert e.value.code == code


def test_windows_max_path():
    assert WINDOWS_MAX_PATH == 259


def test_plan_paths_numbers_an_empty_directory_as_a_directory():
    assert plan_paths(["a/x", "v1.2", "V1.2"], dir_count=2) == (
        ["a/x", "v1.2", "V1.2 (1)"], [Rename("V1.2", "V1.2 (1)")])


def test_plan_paths_names_ntfs_upcases_alike_collide():
    # casefold keeps dotless i apart from I; NTFS's upcase table makes them one name
    assert plan_paths(["\u0131.txt", "I.txt"])[0] == ["\u0131.txt", "I (1).txt"]


def test_utf16_units_and_windows_constants():
    assert utf16_units("abc") == 3
    assert utf16_units("\u00e9\U0001F600") == 3
    assert (WINDOWS_MAX_DIR, utf16_units(ZONE_STREAM)) == (247, 16)
