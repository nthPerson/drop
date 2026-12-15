import hashlib
import io
import json
import os
import sys
from dataclasses import replace

import pytest
from starlette.testclient import TestClient

from drop.cli import cmd_send, uploader, walk
from drop.cli.api import ApiClient
from drop.cli.errors import CliError
from drop.cli.main import main
from drop.cli.uploader import Uploader, sha256_file
from drop.cli.walk import LocalFile
from drop.common.timeutil import now_utc
from drop.server import enrollment

UPLOAD_ID = "01JFQ7Z2V4X8K3M5N6P7Q8R9ST"


@pytest.fixture
def tailnet_settings(settings, request):
    """As conftest's, with the overrides a test passes through indirect parametrisation."""
    return replace(settings, tailnet_users=frozenset({"owner@example.com"}),
                   **getattr(request, "param", {}))


class FakeUploadApi:
    """An in-memory stand-in for `ApiClient` serving the upload routes. By default its second PUT
    stores the bytes and then raises, as a response lost after the server took it."""

    def __init__(self) -> None:
        self.size: int | None = None
        self.stored = b""
        self.puts = 0
        self.status_gets = 0
        self.finished_with: str | None = None
        self.deleted: list[str] = []
        self.every_put_fails = False
        self.loses_bytes_before_put = 0  # the PUT number before which the server loses all bytes

    def post_json(self, path: str, body: dict) -> dict:
        if path == "/api/v1/uploads":
            self.size = body["size"]
            return {"id": UPLOAD_ID, "chunk_bytes": 1024, "received": 0}
        assert path == f"/api/v1/uploads/{UPLOAD_ID}/finish"
        self.finished_with = body["sha256"]
        return {"sha256": body["sha256"], "size": self.size}

    def put_bytes(self, path: str, data: bytes, params: dict) -> dict:
        assert path == f"/api/v1/uploads/{UPLOAD_ID}"
        self.puts += 1
        if self.every_put_fails:
            raise CliError("unreachable", "The Drop server cannot be reached.", exit_code=4)
        if self.puts == self.loses_bytes_before_put:
            self.stored = b""
        offset = params["offset"]
        if offset > len(self.stored):
            raise CliError("offset_gap", "The chunk starts after the bytes received so far.",
                           exit_code=5)
        self.stored += data[len(self.stored) - offset:]
        if self.puts == 2:
            raise CliError("unreachable", "The Drop server cannot be reached.", exit_code=4)
        return {"received": len(self.stored)}

    def get_json(self, path: str, params: dict | None = None) -> dict:
        assert path == f"/api/v1/uploads/{UPLOAD_ID}"
        self.status_gets += 1
        return {"id": UPLOAD_ID, "size": self.size, "received": len(self.stored)}

    def delete(self, path: str) -> None:
        self.deleted.append(path)


@pytest.fixture
def fake_upload_api():
    return FakeUploadApi()


def _local(tmp_path, data: bytes) -> LocalFile:
    f = tmp_path / "data.bin"
    f.write_bytes(data)
    return LocalFile(path=f, rel="data.bin", size=len(data), mtime="2026-12-14T19:03:22Z",
                     mode_exec=False)


def _enrolled(make_cli, conn, tmp_path):
    cli = make_cli(tmp_path / "cfg")
    code = enrollment.mint_code(conn, now_utc()).code
    assert cli("enroll", code, "--server", "http://127.0.0.1:8761", "--name", "lark-dev",
               "--json").code == 0
    return cli


def test_sha256_file(tmp_path):
    f = tmp_path / "x"; f.write_bytes(b"abc" * 1_000_000)
    assert sha256_file(f) == hashlib.sha256(b"abc" * 1_000_000).hexdigest()


def test_resume_after_a_dropped_chunk(fake_upload_api, tmp_path):
    up = Uploader(fake_upload_api, chunk_bytes=1024, sleep=lambda s: None)
    data = os.urandom(5000)
    up.upload(_local(tmp_path, data), hashlib.sha256(data).hexdigest())
    assert fake_upload_api.stored == data and fake_upload_api.status_gets == 1
    assert fake_upload_api.finished_with == hashlib.sha256(data).hexdigest()
    assert fake_upload_api.deleted == []


def test_five_failures_in_a_row_give_up_with_exit_4(fake_upload_api, tmp_path):
    fake_upload_api.every_put_fails = True
    sleeps: list[float] = []
    up = Uploader(fake_upload_api, chunk_bytes=1024, sleep=sleeps.append)
    data = os.urandom(5000)
    with pytest.raises(CliError) as caught:
        up.upload(_local(tmp_path, data), hashlib.sha256(data).hexdigest())
    assert caught.value.exit_code == 4 and fake_upload_api.puts == 5
    assert sleeps == [1, 2, 4, 8]
    assert fake_upload_api.deleted == [f"/api/v1/uploads/{UPLOAD_ID}"]


def test_an_offset_gap_continues_from_what_the_server_holds(fake_upload_api, tmp_path):
    fake_upload_api.loses_bytes_before_put = 2  # the server lost the first chunk: 409 at 1024
    sleeps: list[float] = []
    progress: list[tuple[int, int]] = []
    up = Uploader(fake_upload_api, chunk_bytes=1024, sleep=sleeps.append,
                  progress=lambda done, total: progress.append((done, total)))
    data = os.urandom(3000)
    up.upload(_local(tmp_path, data), hashlib.sha256(data).hexdigest())
    assert fake_upload_api.stored == data and sleeps == []
    assert progress[-1] == (3000, 3000)


def test_an_empty_file_is_created_and_finished(fake_upload_api, tmp_path):
    up = Uploader(fake_upload_api, chunk_bytes=1024, sleep=lambda s: None)
    up.upload(_local(tmp_path, b""), hashlib.sha256(b"").hexdigest())
    assert (fake_upload_api.size, fake_upload_api.puts) == (0, 0)
    assert fake_upload_api.finished_with == hashlib.sha256(b"").hexdigest()


def test_loose_files_are_one_item_each_folder_its_own(enrolled_cli, tmp_path):
    (tmp_path / "a.txt").write_text("a"); (tmp_path / "b.txt").write_text("b")
    for d in ("d1", "d2"):
        (tmp_path / d).mkdir(); (tmp_path / d / "x").write_text(d)
    r = enrolled_cli("send", *(str(tmp_path / n) for n in ("a.txt", "b.txt", "d1", "d2")),
                     "--json")
    assert r.code == 0, r
    assert [i["kind"] for i in r.out["items"]] == ["files", "dir", "dir"]
    assert [(i["title"], i["file_count"], i["total_bytes"]) for i in r.out["items"]] == [
        ("", 2, 2), ("d1", 1, 2), ("d2", 1, 2)]
    assert set(r.out["items"][0]) == {"id", "kind", "title", "total_bytes", "file_count"}


def test_send_a_folder_round_trip(enrolled_cli, mclient, tmp_path):
    p = tmp_path / "proj"; (p / "sub").mkdir(parents=True); (p / "a.txt").write_bytes(b"a")
    (p / ".git").mkdir(); (p / ".git" / "HEAD").write_text("x")
    r = enrolled_cli("send", str(tmp_path / "proj"), "--json")
    assert r.code == 0 and r.out["items"][0]["kind"] == "dir"
    assert r.out["skipped"] == [{"path": "proj/.git", "reason": "excluded"}]
    item = mclient.get(f"/api/v1/items/{r.out['items'][0]['id']}").json()
    assert item["origin"] == "cli" and item["sender"]["name"] == "lark-dev"
    assert {e["path"]: e["sha256"] for e in item["entries"] if e["type"] == "file"} == {
        "proj/a.txt": hashlib.sha256(b"a").hexdigest()}
    assert "proj/sub" in {e["path"] for e in item["entries"] if e["type"] == "dir"}
    assert item["entries"][0]["mime"] == "text/plain"


def test_human_output_names_what_was_sent_and_skipped(enrolled_cli, tmp_path):
    p = tmp_path / "proj"; (p / ".git").mkdir(parents=True); (p / "a.txt").write_text("a")
    r = enrolled_cli("send", str(p))
    assert r.code == 0 and "proj" in r.out and "proj/.git" in r.out and "excluded" in r.out
    assert r.err == ""  # progress only on a terminal


def test_sending_the_same_file_again_uploads_nothing(enrolled_cli, tmp_path):
    f = tmp_path / "big.bin"; f.write_bytes(os.urandom(50_000))
    assert enrolled_cli("send", str(f), "--json").out["uploaded_bytes"] == 50_000
    again = enrolled_cli("send", str(f), "--json").out
    assert (again["uploaded_bytes"], again["reused_bytes"]) == (0, 50_000)


def test_identical_files_are_uploaded_once(enrolled_cli, tmp_path):
    (tmp_path / "a.bin").write_bytes(b"same"); (tmp_path / "b.bin").write_bytes(b"same")
    out = enrolled_cli("send", str(tmp_path / "a.bin"), str(tmp_path / "b.bin"), "--json").out
    assert (out["uploaded_bytes"], out["reused_bytes"]) == (4, 4)


def test_unknown_blob_uploads_the_item_again_once(enrolled_cli, tmp_path, monkeypatch):
    post_json = ApiClient.post_json

    def check_says_everything_is_there(self, path, body):
        if path == "/api/v1/blobs/check":
            return {"present": list(body["sha256"])}
        return post_json(self, path, body)

    monkeypatch.setattr(ApiClient, "post_json", check_says_everything_is_there)
    f = tmp_path / "f.bin"; f.write_bytes(os.urandom(3000))
    r = enrolled_cli("send", str(f), "--json")
    assert r.code == 0, r
    assert (r.out["uploaded_bytes"], r.out["reused_bytes"]) == (3000, 0)


@pytest.mark.parametrize("tailnet_settings", [{"chunk_bytes": 1024}], indirect=True)
def test_interrupt_cancels_the_upload(enrolled_cli, conn, tmp_path, monkeypatch):
    def interrupt(done: int, total: int) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cmd_send, "progress_reporter", lambda stream: interrupt)
    f = tmp_path / "f.bin"; f.write_bytes(os.urandom(5000))
    r = enrolled_cli("send", str(f), "--json")
    assert (r.code, r.out["error"]["code"]) == (130, "interrupted")
    assert conn.execute("SELECT count(*) FROM uploads").fetchone()[0] == 0


@pytest.mark.parametrize("tailnet_settings", [{"max_item_bytes": 10}], indirect=True)
def test_too_large_is_refused_before_any_upload(make_cli, conn, tmp_path):
    cli = _enrolled(make_cli, conn, tmp_path)
    (tmp_path / "small.txt").write_bytes(b"x")
    (tmp_path / "big.txt").write_bytes(b"0123456789" * 2)
    r = cli("send", str(tmp_path / "small"), "--json")  # missing: exit 2 first
    assert (r.code, r.out["error"]["code"]) == (2, "not_found")
    (tmp_path / "d").mkdir(); (tmp_path / "d" / "small.txt").write_bytes(b"x")
    r = cli("send", str(tmp_path / "d"), str(tmp_path / "big.txt"), "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "item_too_large")
    assert "big.txt" in r.out["error"]["message"]
    assert conn.execute("SELECT count(*) FROM uploads").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM blobs").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 0


def test_text_link_and_stdin(enrolled_cli, mclient):
    assert enrolled_cli("text", "https://example.com", "--json").out["item"]["kind"] == "link"
    r = enrolled_cli("text", "-", "--json", stdin="hello\n")
    assert r.out["item"]["kind"] == "text" and set(r.out["item"]) == {"id", "kind"}
    assert mclient.get(f"/api/v1/items/{r.out['item']['id']}").json()["text"] == "hello"


def test_empty_text_is_a_usage_error(enrolled_cli):
    r = enrolled_cli("text", "-", "--json", stdin="  \n")
    assert (r.code, r.out["error"]["code"]) == (1, "empty_text")


def test_text_can_be_pinned(enrolled_cli, mclient):
    r = enrolled_cli("text", "keep me", "--pin", "--json")
    assert mclient.get(f"/api/v1/items/{r.out['item']['id']}").json()["pinned"] is True


def test_note_and_pin(enrolled_cli, mclient, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--note", "build output", "--pin", "--json")
    assert r.code == 0 and r.out["items"][0]["title"] == "build output"
    item = mclient.get(f"/api/v1/items/{r.out['items'][0]['id']}").json()
    assert (item["title"], item["pinned"]) == ("build output", True)


def test_exclude_flags_reach_the_walk(enrolled_cli, mclient, tmp_path):
    p = tmp_path / "proj"; (p / ".git").mkdir(parents=True)
    (p / ".git" / "HEAD").write_text("x"); (p / "x.log").write_text("l"); (p / "a.txt").write_text("a")
    r = enrolled_cli("send", str(p), "--no-default-excludes", "--exclude", "*.log", "--json")
    item = mclient.get(f"/api/v1/items/{r.out['items'][0]['id']}").json()
    assert [e["path"] for e in item["entries"]] == ["proj/.git/HEAD", "proj/a.txt"]
    assert r.out["skipped"] == [{"path": "proj/x.log", "reason": "excluded"}]


def test_to_is_not_an_option_yet(enrolled_cli, tmp_path):
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "thinkpad", "--json")
    assert (r.code, r.out["error"]["code"]) == (1, "usage")


def test_send_needs_enrolment(cli, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    r = cli("send", str(tmp_path / "a.txt"), "--json")
    assert (r.code, r.out["error"]["code"]) == (3, "not_enrolled")


def test_non_ascii_names_are_sent_nfc(enrolled_cli, mclient, tmp_path):
    (tmp_path / "résumé.pdf").write_bytes(b"%PDF")
    r = enrolled_cli("send", str(tmp_path / "résumé.pdf"), "--json")
    item = mclient.get(f"/api/v1/items/{r.out['items'][0]['id']}").json()
    assert item["entries"][0]["path"] == "résumé.pdf"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
def test_nothing_left_to_send_is_refused(enrolled_cli, tmp_path):
    os.mkfifo(tmp_path / "pipe")
    r = enrolled_cli("send", str(tmp_path / "pipe"), "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "nothing_to_send")


def test_drop_send_of_an_excluded_name_alone_is_nothing_to_send(enrolled_cli, tmp_path):
    (tmp_path / "node_modules").mkdir(); (tmp_path / "node_modules" / "m.js").write_text("m")
    r = enrolled_cli("send", str(tmp_path / "node_modules"), "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "nothing_to_send")
    assert "node_modules (excluded)" in r.out["error"]["message"]
    assert "--no-default-excludes" in r.out["error"]["hint"]
    assert "Symlinks" not in r.out["error"]["hint"]
    r = enrolled_cli("send", str(tmp_path / "node_modules"), "--no-default-excludes", "--json")
    assert r.code == 0 and [i["title"] for i in r.out["items"]] == ["node_modules"]


def test_a_named_excluded_folder_is_skipped_next_to_a_file(enrolled_cli, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / ".git").mkdir(); (tmp_path / ".git" / "HEAD").write_text("x")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), str(tmp_path / ".git"), "--json")
    assert r.code == 0 and [i["kind"] for i in r.out["items"]] == ["file"]
    assert r.out["skipped"] == [{"path": ".git", "reason": "excluded"}]


def test_a_file_gone_before_hashing_is_file_changed(enrolled_cli, conn, tmp_path, monkeypatch):
    plan = walk.plan_send

    def plan_then_delete(paths, *, excludes):
        planned = plan(paths, excludes=excludes)
        (tmp_path / "proj" / "b.txt").unlink()
        return planned

    monkeypatch.setattr(cmd_send, "plan_send", plan_then_delete)
    p = tmp_path / "proj"; p.mkdir(); (p / "a.txt").write_text("a"); (p / "b.txt").write_text("b")
    r = enrolled_cli("send", str(p), "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "file_changed")
    assert "proj/b.txt" in r.out["error"]["message"]
    assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 0


def test_a_file_gone_before_upload_is_file_changed_and_released(enrolled_cli, conn, tmp_path,
                                                                monkeypatch):
    real_hash = uploader.sha256_file

    def hash_then_delete(path):
        digest = real_hash(path)
        path.unlink()
        return digest

    monkeypatch.setattr(uploader, "sha256_file", hash_then_delete)
    f = tmp_path / "f.bin"; f.write_bytes(os.urandom(3000))
    r = enrolled_cli("send", str(f), "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "file_changed")
    assert "f.bin" in r.out["error"]["message"]
    assert conn.execute("SELECT count(*) FROM uploads").fetchone()[0] == 0


def test_a_file_edited_in_place_during_the_upload_is_file_changed_and_released(
        enrolled_cli, conn, tmp_path, monkeypatch):
    real_hash = uploader.sha256_file

    def hash_then_edit(path):
        digest = real_hash(path)
        path.write_bytes(os.urandom(3000))  # same size, other bytes: only finish can tell
        return digest

    monkeypatch.setattr(uploader, "sha256_file", hash_then_edit)
    f = tmp_path / "f.bin"; f.write_bytes(os.urandom(3000))
    r = enrolled_cli("send", str(f), "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "file_changed")
    assert "f.bin" in r.out["error"]["message"]
    assert conn.execute("SELECT count(*) FROM uploads").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 0


def _text_from_real_stdin(enrolled_cli, tailnet_app, tmp_path, monkeypatch, raw: bytes):
    """`drop text - --json` with `sys.stdin` a real text stream over `raw` that, like a piped
    stdin on Windows, decodes with a code page other than UTF-8."""
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw), encoding="cp1252"))
    out, err = io.StringIO(), io.StringIO()
    with TestClient(tailnet_app, base_url="http://127.0.0.1:8761") as http:
        code = main(["text", "-", "--json"], http=http,
                    environ={"DROP_CONFIG_DIR": str(tmp_path / "cfg"),
                             "DROP_TOKEN_STORE": "file"},
                    stdout=out, stderr=err)
    return code, json.loads(out.getvalue())


def test_piped_stdin_is_read_as_utf8(enrolled_cli, mclient, tailnet_app, tmp_path,
                                     monkeypatch):
    code, out = _text_from_real_stdin(enrolled_cli, tailnet_app, tmp_path, monkeypatch,
                                      "café → ok\n".encode())
    assert code == 0, out
    assert mclient.get(f"/api/v1/items/{out['item']['id']}").json()["text"] == "café → ok"


def test_stdin_that_is_not_utf8_is_refused(enrolled_cli, conn, tailnet_app, tmp_path,
                                           monkeypatch):
    code, out = _text_from_real_stdin(enrolled_cli, tailnet_app, tmp_path, monkeypatch,
                                      b"caf\xe9\n")
    assert (code, out["error"]["code"]) == (1, "not_utf8")
    assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 0
