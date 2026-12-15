import hashlib
import json
import os
import sys
from contextlib import contextmanager

import pytest

from drop.cli.api import ApiClient


def _post_dir(mclient, upload_bytes, paths, *, mtime=None, title=None, kind="dir"):
    """A dir item (or `kind`) through `mclient` whose files all hold b"x"; returns the item."""
    sha = upload_bytes(mclient, b"x")
    entry = {"sha256": sha, "size": 1, **({"mtime": mtime} if mtime else {})}
    body = {"kind": kind, "entries": [{"path": p, **entry} for p in paths],
            **({"title": title} if title else {})}
    r = mclient.post("/api/v1/items", json=body)
    assert r.status_code == 201, r.text
    return r.json()


@contextmanager
def _no_fetch(self, path):
    raise AssertionError("a file was fetched")
    yield  # pragma: no cover


def test_get_a_folder_round_trip(enrolled_cli, tmp_path):
    src = tmp_path / "proj"; (src / "empty").mkdir(parents=True)
    (src / "run.sh").write_bytes(b"#!/bin/sh\n"); (src / "r\u00e9sum\u00e9.txt").write_bytes(b"cv")
    if sys.platform != "win32":
        (src / "run.sh").chmod(0o755)
    enrolled_cli("send", str(src), "--json")
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert r.code == 0 and r.out["written"] == [str((out / "proj").resolve())] and r.out["renames"] == []
    assert (out / "proj" / "run.sh").read_bytes() == b"#!/bin/sh\n"
    assert (out / "proj" / "r\u00e9sum\u00e9.txt").read_bytes() == b"cv"
    assert (out / "proj" / "empty").is_dir()
    if sys.platform != "win32":
        assert (out / "proj" / "run.sh").stat().st_mode & 0o111 == 0


def test_get_reports_the_item_and_its_kind(enrolled_cli, tmp_path):
    src = tmp_path / "proj"; src.mkdir(); (src / "a.txt").write_bytes(b"a")
    item = enrolled_cli("send", str(src), "--json").out["items"][0]
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", item["id"].lower(), "--out", str(out), "--json")
    assert (r.out["ok"], r.out["item"], r.out["kind"]) == (True, item["id"], "dir")


def test_get_restores_the_modification_time(enrolled_cli, tmp_path):
    src = tmp_path / "notes.txt"; src.write_bytes(b"n")
    os.utime(src, (1_700_000_000, 1_700_000_000))
    enrolled_cli("send", str(src), "--json")
    out = tmp_path / "out"; out.mkdir()
    assert enrolled_cli("get", "latest", "--out", str(out), "--json").code == 0
    assert int((out / "notes.txt").stat().st_mtime) == 1_700_000_000


def test_get_twice_never_overwrites(enrolled_cli, tmp_path):
    src = tmp_path / "proj"; src.mkdir(); (src / "a.txt").write_bytes(b"first")
    enrolled_cli("send", str(src), "--json")
    out = tmp_path / "out"; out.mkdir()
    assert enrolled_cli("get", "latest", "--out", str(out), "--json").code == 0
    (out / "proj" / "a.txt").write_bytes(b"edited here")
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert r.code == 0
    assert r.out["written"] == [str((out / "proj (1)").resolve())]
    assert r.out["renames"] == [{"from": "proj", "to": "proj (1)"}]
    assert (out / "proj" / "a.txt").read_bytes() == b"edited here"
    assert (out / "proj (1)" / "a.txt").read_bytes() == b"first"


def test_get_writes_to_the_current_directory_by_default(enrolled_cli, tmp_path, monkeypatch):
    (tmp_path / "one.txt").write_bytes(b"1")
    enrolled_cli("send", str(tmp_path / "one.txt"), "--json")
    out = tmp_path / "out"; out.mkdir()
    monkeypatch.chdir(out)
    r = enrolled_cli("get", "latest", "--json")
    assert r.code == 0 and r.out["written"] == [str((out / "one.txt").resolve())]
    assert (out / "one.txt").read_bytes() == b"1"


def test_get_text_writes_a_txt(enrolled_cli, tmp_path):
    item = enrolled_cli("text", "parking 4471#", "--json").out["item"]
    r = enrolled_cli("get", "latest:text", "--out", str(tmp_path), "--json")
    assert (tmp_path / f"{item['id']}.txt").read_text(encoding="utf-8") == "parking 4471#\n"
    assert r.out["written"] == [str((tmp_path / f"{item['id']}.txt").resolve())]


def test_get_a_titled_text_uses_a_safe_title(enrolled_cli, mclient, tmp_path):
    r = mclient.post("/api/v1/items", json={"kind": "text", "text": "line 1\nline 2",
                                            "title": "Parking: level 2"})
    assert r.status_code == 201
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert r.code == 0 and r.out["kind"] == "text"
    assert (out / "Parking_ level 2.txt").read_bytes() == b"line 1\nline 2\n"


@pytest.mark.parametrize(("title", "stem"), [
    ("t" * 256, "t" * 80),
    ("\u00e9" * 256, "\u00e9" * 80),  # two UTF-8 bytes each
    ("\u65e5" * 256, "\u65e5" * 80),  # three UTF-8 bytes each: 240 bytes
    ("\U0001d11e" * 256, "\U0001d11e" * 40),  # four bytes, two UTF-16 units: never split
    ("a" * 79 + ". " + "b" * 175, "a" * 79),  # the cut leaves no trailing dot
    ("a" * 79 + " " + "b" * 176, "a" * 79),  # nor a trailing space
], ids=["ascii", "two-byte", "three-byte", "astral", "dot-at-cut", "space-at-cut"])
def test_a_long_title_is_cut_to_a_name_every_machine_holds(enrolled_cli, mclient, tmp_path,
                                                            title, stem):
    r = mclient.post("/api/v1/items", json={"kind": "text", "text": "x", "title": title})
    assert r.status_code == 201, r.text
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert r.code == 0, r.out
    assert [p.name for p in out.iterdir()] == [stem + ".txt"]


def test_get_a_link_writes_a_txt_never_a_shortcut(enrolled_cli, tmp_path):
    item = enrolled_cli("text", "https://example.com/x", "--json").out["item"]
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest:link", "--out", str(out), "--json")
    assert r.code == 0 and r.out["kind"] == "link"
    assert [p.name for p in out.iterdir()] == [f"{item['id']}.txt"]
    assert (out / f"{item['id']}.txt").read_bytes() == b"https://example.com/x\n"


def test_get_a_text_twice_numbers_the_second(enrolled_cli, tmp_path):
    item = enrolled_cli("text", "hello", "--json").out["item"]
    out = tmp_path / "out"; out.mkdir()
    enrolled_cli("get", "latest", "--out", str(out), "--json")
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert r.out["renames"] == [{"from": f"{item['id']}.txt", "to": f"{item['id']} (1).txt"}]


def test_windows_hostile_names_are_renamed_and_reported(enrolled_cli, mclient, upload_bytes, tmp_path):
    _post_dir(mclient, upload_bytes, ["proj/CON.txt", "proj/notes:v2.txt"])
    r = enrolled_cli("get", "latest", "--out", str(tmp_path), "--json")
    assert sorted(map(tuple, (x.values() for x in r.out["renames"]))) == [
        ("proj/CON.txt", "proj/_CON.txt"), ("proj/notes:v2.txt", "proj/notes_v2.txt")]
    assert (tmp_path / "proj" / "_CON.txt").read_bytes() == b"x"
    assert (tmp_path / "proj" / "notes_v2.txt").read_bytes() == b"x"


def test_a_corrupted_blob_writes_nothing(enrolled_cli, blobs, tmp_path):
    (tmp_path / "a.txt").write_bytes(b"genuine")
    enrolled_cli("send", str(tmp_path / "a.txt"), "--json")
    stored = blobs.path(hashlib.sha256(b"genuine").hexdigest())
    stored.chmod(0o644)
    stored.write_bytes(b"forgery")
    (tmp_path / "out").mkdir()
    r = enrolled_cli("get", "latest", "--out", str(tmp_path / "out"), "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "hash_mismatch")
    assert list((tmp_path / "out").iterdir()) == []


def test_an_interrupted_get_leaves_nothing(enrolled_cli, monkeypatch, tmp_path):
    src = tmp_path / "proj"; src.mkdir()
    (src / "a.txt").write_bytes(b"a"); (src / "b.txt").write_bytes(b"b")
    enrolled_cli("send", str(src), "--json")
    real = ApiClient.stream
    calls = []

    @contextmanager
    def flaky(self, path):
        calls.append(path)
        if len(calls) == 2:
            raise KeyboardInterrupt
        with real(self, path) as response:
            yield response

    monkeypatch.setattr(ApiClient, "stream", flaky)
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert (r.code, r.out["error"]["code"]) == (130, "interrupted")
    assert len(calls) == 2
    assert list(out.iterdir()) == []


def test_a_malformed_mtime_is_refused_before_anything_is_fetched(
        enrolled_cli, mclient, upload_bytes, conn, monkeypatch, tmp_path):
    item = _post_dir(mclient, upload_bytes, ["proj/a.txt"])
    with conn:
        conn.execute("UPDATE item_entries SET mtime = 'yesterday' WHERE item_id = ?", (item["id"],))
    monkeypatch.setattr(ApiClient, "stream", _no_fetch)
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert (r.code, r.out["error"]["code"]) == (4, "bad_response")
    assert list(out.iterdir()) == []


def test_an_mtime_before_1601_is_written_without_it(enrolled_cli, mclient, upload_bytes, tmp_path):
    _post_dir(mclient, upload_bytes, ["proj/a.txt"], mtime="1500-01-01T00:00:00Z")
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert r.code == 0, r.out
    assert (out / "proj" / "a.txt").read_bytes() == b"x"


def test_a_partial_placement_lists_what_was_written(enrolled_cli, mclient, upload_bytes, tmp_path):
    _post_dir(mclient, upload_bytes, ["a.txt", "b.txt"], kind="files")
    out = tmp_path / "out"; out.mkdir()
    (out / "b.txt").write_bytes(b"old")
    for n in range(1, 1000):
        (out / f"b ({n}).txt").write_bytes(b"old")
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert (r.code, r.out["ok"], r.out["error"]["code"]) == (5, False, "too_many_clashes")
    assert r.out["written"] == [str((out / "a.txt").resolve())] and r.out["renames"] == []
    assert r.out["partial"] is None
    assert (out / "a.txt").read_bytes() == b"x"
    human = enrolled_cli("get", "latest", "--out", str(out))
    assert human.code == 5
    assert f"Wrote {(out / 'a (1).txt').resolve()}." in human.out
    assert "nothing was written" not in human.out + human.err


@pytest.mark.skipif(sys.platform == "win32", reason="the link-and-move fallback is POSIX only")
def test_a_partly_moved_folder_is_named(enrolled_cli, mclient, upload_bytes, monkeypatch, tmp_path):
    from drop.common import fsops

    _post_dir(mclient, upload_bytes, ["proj/a.txt"])
    monkeypatch.setattr(fsops, "_renameat2_noreplace", lambda src, dst: False)

    def broken(src, dst, *, follow_symlinks=True):
        raise PermissionError(13, "refused")

    monkeypatch.setattr(os, "link", broken)
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    partial = str((out / "proj").resolve())
    assert (r.code, r.out["ok"], r.out["error"]["code"]) == (5, False, "place_failed")
    assert (r.out["written"], r.out["partial"]) == ([], partial)
    assert partial in r.out["error"]["message"]
    assert "nothing was written" not in r.out["error"]["message"]
    assert [p.name for p in out.iterdir()] == ["proj"]
    human = enrolled_cli("get", "latest", "--out", str(out))
    assert human.code == 5 and "partly written" in human.out


def test_no_mark_of_the_web_has_its_hint(enrolled_cli, monkeypatch, tmp_path):
    from drop.common import safewrite

    def refuse(path, host_url=None):
        raise OSError(22, "no streams here")

    monkeypatch.setattr(safewrite, "mark_of_the_web", refuse)
    enrolled_cli("text", "x", "--json")
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "no_mark_of_the_web")
    assert "NTFS" in r.out["error"]["hint"]
    assert list(out.iterdir()) == []


def test_a_hostile_title_falls_back_to_the_id(enrolled_cli, monkeypatch, tmp_path):
    from drop.cli import cmd_get

    item_id = "01JFQ7Z2V4X8K3M5N6P7Q8R9ST"
    # The server refuses such a title, so the item is served by a stub.
    monkeypatch.setattr(cmd_get, "resolve_ref", lambda api, ref: {
        "id": item_id, "kind": "text", "title": "invoice\u202etxt.exe", "text": "hi"})
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert r.code == 0, r.out
    assert [p.name for p in out.iterdir()] == [f"{item_id}.txt"]


def test_a_malformed_file_entry_is_a_bad_response(enrolled_cli, mclient, upload_bytes, conn,
                                                  monkeypatch, tmp_path):
    item = _post_dir(mclient, upload_bytes, ["proj/a.txt"])
    with conn:
        conn.execute("UPDATE item_entries SET size = -1 WHERE item_id = ?", (item["id"],))
    monkeypatch.setattr(ApiClient, "stream", _no_fetch)
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert (r.code, r.out["error"]["code"]) == (4, "bad_response")
    assert list(out.iterdir()) == []


def test_a_server_url_with_a_control_character_is_refused(enrolled_cli, tmp_path):
    enrolled_cli("text", "x", "--json")
    cfg = tmp_path / "cfg" / "config.json"
    data = json.loads(cfg.read_text(encoding="utf-8"))
    cfg.write_text(json.dumps({**data, "server_url": data["server_url"] + "\r\nZoneId=0"}),
                   encoding="utf-8")
    # A token file names its server; one without that line (as older ones) is taken as it is,
    # so the hand-edited address reaches the writer's own check.
    token_file = tmp_path / "cfg" / "token"
    token = token_file.read_text(encoding="utf-8").splitlines()[0]
    token_file.write_text(f"{token}\n", encoding="utf-8")
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "bad_server_url")
    assert list(out.iterdir()) == []


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0,
                    reason="POSIX permissions; root writes anywhere")
def test_an_unwritable_out_is_a_clear_refusal(enrolled_cli, tmp_path):
    enrolled_cli("text", "x", "--json")
    out = tmp_path / "out"; out.mkdir(); out.chmod(0o500)
    try:
        r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    finally:
        out.chmod(0o700)
    assert (r.code, r.out["error"]["code"]) == (5, "write_failed")
    assert list(out.iterdir()) == []


def test_get_human_output_names_what_was_written(enrolled_cli, mclient, upload_bytes, tmp_path):
    _post_dir(mclient, upload_bytes, ["proj/CON.txt"])
    r = enrolled_cli("get", "latest", "--out", str(tmp_path))
    assert r.code == 0
    assert f"Wrote {(tmp_path / 'proj').resolve()}" in r.out
    assert "proj/CON.txt" in r.out and "proj/_CON.txt" in r.out


def test_pin_unpin_rm(enrolled_cli):
    item = enrolled_cli("text", "x", "--json").out["item"]
    pinned = enrolled_cli("pin", "latest", "--json").out["item"]
    assert (pinned["id"], pinned["pinned"], pinned["expires_at"]) == (item["id"], True, None)
    assert enrolled_cli("pin", item["id"], "--json").out["item"]["pinned"] is True  # idempotent
    assert enrolled_cli("unpin", item["id"], "--json").out["item"]["expires_at"] is not None
    assert enrolled_cli("rm", item["id"], "--json").out == {"ok": True, "deleted": item["id"]}
    assert enrolled_cli("show", item["id"], "--json").code == 2


def test_pin_rm_of_a_missing_item_is_not_found(enrolled_cli):
    missing = "01JFQ7Z2V4X8K3M5N6P7Q8R9ST"
    assert enrolled_cli("pin", missing, "--json").code == 2
    assert enrolled_cli("rm", missing, "--json").code == 2


def test_rm_refuses_latest(enrolled_cli):
    r = enrolled_cli("rm", "latest", "--json")
    assert (r.code, r.out["error"]["code"]) == (1, "bad_ref")


def test_out_must_be_a_directory(enrolled_cli, tmp_path):
    r = enrolled_cli("get", "latest", "--out", str(tmp_path / "missing"), "--json")
    assert (r.code, r.out["error"]["code"]) == (1, "not_a_directory")


# --- M2: the deny list ----------------------------------------------------------------------


def test_get_refuses_claude_md_into_the_folder(enrolled_cli, mclient, upload_bytes, tmp_path):
    _post_dir(mclient, upload_bytes, ["CLAUDE.md"], kind="file")
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "denied")
    assert "--allow-tool-files" in r.out["error"]["hint"]
    assert list(out.iterdir()) == []


def test_get_writes_a_project_folder_that_holds_claude_md(enrolled_cli, mclient, upload_bytes,
                                                          tmp_path):
    _post_dir(mclient, upload_bytes, ["myproject/CLAUDE.md", "myproject/.vscode/settings.json"])
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert r.code == 0, r
    assert (out / "myproject" / "CLAUDE.md").read_bytes() == b"x"
    assert (out / "myproject" / ".vscode" / "settings.json").read_bytes() == b"x"


def test_get_still_writes_a_repository_inside_a_folder(enrolled_cli, mclient, upload_bytes,
                                                      tmp_path):
    # Agent deliveries refuse a `.git` at any depth; `drop get` does not: the owner is here.
    _post_dir(mclient, upload_bytes, ["myproject/.git/config", "myproject/a.txt"])
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert r.code == 0, r
    assert (out / "myproject" / ".git" / "config").read_bytes() == b"x"


def test_get_still_writes_an_hg_folder_inside_a_folder(enrolled_cli, mclient, upload_bytes,
                                                       tmp_path):
    # Agent deliveries refuse a `.hg` at any depth; `drop get` does not: the owner is here.
    _post_dir(mclient, upload_bytes, ["myproject/.hg/hgrc", "myproject/a.txt"])
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert r.code == 0, r
    assert (out / "myproject" / ".hg" / "hgrc").read_bytes() == b"x"


def test_get_refuses_a_top_level_hg_as_it_refuses_a_tool_file(enrolled_cli, mclient,
                                                             upload_bytes, tmp_path):
    # `.hg/hgrc` straight into --out would make --out a Mercurial repository, hooks and all.
    _post_dir(mclient, upload_bytes, [".hg/hgrc", ".hg/requires"])
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "denied")
    assert "(tool_name)" in r.out["error"]["message"] and ".hg" in r.out["error"]["message"]
    assert "--allow-tool-files" in r.out["error"]["hint"]
    assert list(out.iterdir()) == []
    r = enrolled_cli("get", "latest", "--out", str(out), "--allow-tool-files", "--json")
    assert r.code == 0, r
    assert (out / ".hg" / "hgrc").read_bytes() == b"x"


def test_get_never_writes_into_an_hg_folder(enrolled_cli, mclient, upload_bytes, tmp_path):
    out = tmp_path / "repo" / ".hg"; out.mkdir(parents=True)
    _post_dir(mclient, upload_bytes, ["hgrc"], kind="file")
    r = enrolled_cli("get", "latest", "--out", str(out), "--allow-tool-files", "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "denied")
    assert "(tool_folder)" in r.out["error"]["message"]
    assert list(out.iterdir()) == []


def test_allow_tool_files_writes_it(enrolled_cli, mclient, upload_bytes, tmp_path):
    _post_dir(mclient, upload_bytes, ["CLAUDE.md"], kind="file")
    out = tmp_path / "out"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--allow-tool-files", "--json")
    assert r.code == 0, r
    assert (out / "CLAUDE.md").read_bytes() == b"x"


@pytest.mark.parametrize("flag", [[], ["--allow-tool-files"]])
def test_get_into_home_never_writes_into_ssh(enrolled_cli, mclient, upload_bytes, tmp_path,
                                             monkeypatch, flag):
    from pathlib import Path

    home = tmp_path / "home"; home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    _post_dir(mclient, upload_bytes, [".ssh/authorized_keys"])
    r = enrolled_cli("get", "latest", "--out", str(home), *flag, "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "denied")
    assert list(home.iterdir()) == []


# --- deny list, fix round 1: one accurate hint per reason -----------------------------------


def _home(monkeypatch, tmp_path):
    from pathlib import Path

    home = tmp_path / "home"; home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def test_a_top_level_tool_name_offers_the_flag(enrolled_cli, mclient, upload_bytes, tmp_path):
    _post_dir(mclient, upload_bytes, ["CLAUDE.md"], kind="file")
    r = enrolled_cli("get", "latest", "--out", str(tmp_path), "--json")
    error = r.out["error"]
    assert (r.code, error["code"]) == (5, "denied") and "(tool_name)" in error["message"]
    assert "--allow-tool-files" in error["hint"] and "empty folder" not in error["hint"]


def test_a_protected_folder_does_not_offer_the_flag(enrolled_cli, mclient, upload_bytes, tmp_path,
                                                    monkeypatch):
    home = _home(monkeypatch, tmp_path)
    (home / ".ssh").mkdir()
    _post_dir(mclient, upload_bytes, ["authorized_keys"], kind="file")
    r = enrolled_cli("get", "latest", "--out", str(home / ".ssh"), "--json")
    error = r.out["error"]
    assert (r.code, error["code"]) == (5, "denied") and "(protected)" in error["message"]
    assert "--allow-tool-files" not in error["hint"] and "another folder" in error["hint"]


def test_a_tool_folder_does_not_offer_the_flag(enrolled_cli, mclient, upload_bytes, tmp_path):
    out = tmp_path / ".vscode"; out.mkdir()
    _post_dir(mclient, upload_bytes, ["tasks.json"], kind="file")
    r = enrolled_cli("get", "latest", "--out", str(out), "--allow-tool-files", "--json")
    error = r.out["error"]
    assert (r.code, error["code"]) == (5, "denied") and "(tool_folder)" in error["message"]
    assert "--allow-tool-files" not in error["hint"] and "another folder" in error["hint"]


def test_a_dot_name_into_home_says_why(enrolled_cli, mclient, upload_bytes, tmp_path, monkeypatch):
    home = _home(monkeypatch, tmp_path)
    _post_dir(mclient, upload_bytes, [".unlisted"], kind="file")
    r = enrolled_cli("get", "latest", "--out", str(home), "--allow-tool-files", "--json")
    error = r.out["error"]
    assert (r.code, error["code"]) == (5, "denied") and "(home_dotfile)" in error["message"]
    assert "home folder" in error["message"] and "--allow-tool-files" not in error["hint"]
    assert list(home.iterdir()) == []


def test_a_repository_layout_says_why(enrolled_cli, mclient, upload_bytes, tmp_path):
    out = tmp_path / "out"; out.mkdir()
    (out / "HEAD").write_bytes(b"ref: refs/heads/main\n"); (out / "objects").mkdir()
    _post_dir(mclient, upload_bytes, ["refs/heads/main"])
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    error = r.out["error"]
    assert (r.code, error["code"]) == (5, "denied") and "(git_layout)" in error["message"]
    assert "git" in error["message"] and "--allow-tool-files" in error["hint"]
    assert enrolled_cli("get", "latest", "--out", str(out), "--allow-tool-files").code == 0


def test_relative_config_and_home_folders_keep_their_protection(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from drop.cli import cmd_get, config

    monkeypatch.chdir(tmp_path)
    environ = {"DROP_CONFIG_DIR": "cfg", "HOME": "h", "USERPROFILE": "h"}
    ctx = SimpleNamespace(environ=environ, config_dir=lambda: config.config_dir(environ))
    paths = cmd_get._denied_paths(ctx)
    assert (tmp_path / "cfg").resolve() in [p for p in paths]
    assert (tmp_path / "h" / ".ssh").resolve() in [p for p in paths]
    assert cmd_get._home(ctx) == (tmp_path / "h").resolve()


def test_a_commondir_layout_says_why(enrolled_cli, mclient, upload_bytes, tmp_path):
    out = tmp_path / "out"; out.mkdir()
    (out / "HEAD").write_bytes(b"ref: refs/heads/main\n")
    _post_dir(mclient, upload_bytes, ["commondir"], kind="file")
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    error = r.out["error"]
    assert (r.code, error["code"]) == (5, "denied") and "(git_layout)" in error["message"]
    assert "commondir" in error["message"] and "--allow-tool-files" in error["hint"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows resolves short names itself")
def test_get_into_a_folder_named_like_a_short_name_is_refused(enrolled_cli, tmp_path):
    enrolled_cli("text", "x", "--json")
    out = tmp_path / "PROGRA~1"; out.mkdir()
    r = enrolled_cli("get", "latest", "--out", str(out), "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "denied")
    assert list(out.iterdir()) == []
