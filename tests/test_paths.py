import pytest

from drop.common.paths import PathError, content_disposition, normalize_rel_path, validate_manifest


@pytest.mark.parametrize("raw,code", [
    ("", "empty"), ("/etc/passwd", "absolute"), ("a\\b", "backslash"),
    ("a/../b", "dotdot"), ("..", "dotdot"), ("a//b", "empty_segment"), ("a/", "empty_segment"),
    ("a\x00b", "control_char"), ("a\nb", "control_char"), ("ab\u202ecod.exe", "bidi_override"),
    ("C:/x", "drive_letter"), ("x" * 256, "segment_too_long"), ("/".join(["a"] * 33), "too_deep"),
])
def test_rejects(raw, code):
    with pytest.raises(PathError) as e:
        normalize_rel_path(raw)
    assert e.value.code == code

def test_nfc():
    assert normalize_rel_path("re\u0301sume\u0301.pdf") == "r\u00e9sum\u00e9.pdf"

def test_accepts_dots_and_spaces():
    assert normalize_rel_path("a/.env") == "a/.env"
    assert normalize_rel_path("my file (1).txt") == "my file (1).txt"

def test_manifest_duplicate_after_normalisation():
    with pytest.raises(PathError) as e:
        validate_manifest(["re\u0301.txt", "r\u00e9.txt"])
    assert e.value.code == "duplicate"

def test_manifest_file_is_dir():
    with pytest.raises(PathError) as e:
        validate_manifest(["a", "a/b.txt"])
    assert e.value.code == "file_is_dir"

def test_content_disposition_hostile():
    v = content_disposition('r\u00e9s"um\u00e9\r\n.pdf', inline=False)
    assert v.startswith('attachment; filename="')
    assert "\r" not in v and "\n" not in v and v.count('"') == 2
    assert "filename*=UTF-8''r%C3%A9s" in v

def test_content_disposition_long():
    v = content_disposition("a" * 300 + ".pdf", inline=True)
    assert v.startswith("inline; ") and ".pdf" in v and len(v) < 700


def test_lone_surrogate():
    with pytest.raises(PathError) as e:
        normalize_rel_path("a\ud800b")
    assert e.value.code == "control_char"
    v = content_disposition("a\ud800b.txt", False)
    assert isinstance(v, str) and v.endswith(".txt")


@pytest.mark.parametrize("raw", ["a/./b", "."])
def test_dot_segment_is_dotdot(raw):
    with pytest.raises(PathError) as e:
        normalize_rel_path(raw)
    assert e.value.code == "dotdot"


def test_manifest_prefix_is_whole_segment():
    assert validate_manifest(["a", "ab/c.txt"]) == ["a", "ab/c.txt"]


def test_drive_letter_only_exact():
    with pytest.raises(PathError) as e:
        normalize_rel_path("C:/x")
    assert e.value.code == "drive_letter"
    assert normalize_rel_path("C:foo/bar") == "C:foo/bar"


def test_manifest_too_many():
    with pytest.raises(PathError) as e:
        validate_manifest([f"f{i}" for i in range(10_001)])
    assert e.value.code == "too_many"


@pytest.mark.parametrize("text,unsafe", [
    ("photos", False), ("ünïcode name.txt", False), ("a b", False),
    ("a\x00b", True), ("a\nb", True), ("a\tb", True), ("a\x7fb", True),
    ("photos\u202egpj.exe", True), ("x\u2066y", True), ("x\u2069", True),
])
def test_has_unsafe_chars(text, unsafe):
    from drop.common.paths import has_unsafe_chars
    assert has_unsafe_chars(text) is unsafe
