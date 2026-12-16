"""`dropw clip` and `drop.desktop.clipboard`, with the clipboard, the CLI and the toaster fakes."""

import json
import logging
import struct
import tempfile
import zlib
from datetime import UTC, datetime
from pathlib import Path

import pytest
from desktop_helpers import FakeToaster

from drop.desktop import clip, clipboard, png
from drop.desktop.clipboard import ClipImage, ClipText

NOW = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)
PNG_FORMAT = 0xC123


def tiny_png():
    def chunk(kind, body):
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body)))
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(b"\x00\x01\x02\x03")) + chunk(b"IEND", b""))


def tiny_dib():
    return struct.pack("<IiiHHIIiiII", 40, 1, 1, 1, 32, 0, 4, 0, 0, 0, 0) + b"\x03\x02\x01\xff"


def fake_clipboard(formats):
    """`open_clipboard` for `clipboard.read`: `formats` maps a format to its bytes."""
    asked = []

    def get(fmt, limit):
        asked.append((fmt, limit))
        data = formats.get(fmt)
        return None if data is None else data[:limit]

    def open_clipboard(take):
        return take(get, PNG_FORMAT)

    open_clipboard.asked = asked
    return open_clipboard


def utf16(text):
    return text.encode("utf-16-le") + b"\x00\x00"


class FakeCli:
    """`drop.cli.main.main`: records each call, and for `send` the file as it was then."""

    def __init__(self, code=0, error=None):
        self.calls = []
        self.code = code
        self.error = error

    def __call__(self, argv, *, environ, stdin, stdout, stderr):
        call = {"argv": list(argv), "stdin": stdin.read(), "environ": dict(environ)}
        if argv[0] == "send":
            path = Path(argv[-1])
            call["file"] = (path, path.read_bytes())
        self.calls.append(call)
        if self.code:
            stdout.write(json.dumps({"ok": False, "error": self.error}) + "\n")
        else:
            stdout.write(json.dumps({"ok": True}) + "\n")
        return self.code


def run_clip(tmp_path, monkeypatch, content, *argv, cli=None):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir(exist_ok=True)
    cli = FakeCli() if cli is None else cli
    toaster = FakeToaster()

    def read():
        if isinstance(content, Exception):
            raise content
        return content

    code = clip.run(["--config-dir", str(tmp_path / "cfg"), *argv], environ={},
                    read_clipboard=read, cli_main=cli, toaster=lambda env, cfg: toaster,
                    now=lambda: NOW)
    return code, cli, toaster


def test_text_wins_over_image():
    formats = {clipboard.CF_UNICODETEXT: utf16("hello"), PNG_FORMAT: tiny_png(),
               clipboard.CF_DIBV5: tiny_dib(), clipboard.CF_DIB: tiny_dib()}
    assert clipboard.read(open_clipboard=fake_clipboard(formats)) == ClipText("hello")
    del formats[clipboard.CF_UNICODETEXT]
    assert clipboard.read(open_clipboard=fake_clipboard(formats)) == ClipImage(tiny_png())
    del formats[PNG_FORMAT]
    image = clipboard.read(open_clipboard=fake_clipboard(formats))
    assert isinstance(image, ClipImage) and png.png_chunks_ok(image.png)


def test_clipboard_order_and_checks():
    # A PNG whose chunks do not walk is skipped for the DIB; slack after IEND is cut off.
    opened = fake_clipboard({PNG_FORMAT: tiny_png()[:-3], clipboard.CF_DIB: tiny_dib()})
    image = clipboard.read(open_clipboard=opened)
    assert image == ClipImage(png.dib_to_png(tiny_dib()))
    opened = fake_clipboard({PNG_FORMAT: tiny_png() + b"\x00" * 32})
    assert clipboard.read(open_clipboard=opened) == ClipImage(tiny_png())
    # DIBV5 before DIB; text cut at its NUL; empty or blank text falls through.
    v5 = struct.pack("<IiiHHIIiiII", 124, 1, 1, 1, 32, 0, 4, 0, 0, 0, 0) + bytes(84) \
        + b"\x09\x08\x07\xff"
    opened = fake_clipboard({clipboard.CF_DIBV5: v5, clipboard.CF_DIB: tiny_dib()})
    assert clipboard.read(open_clipboard=opened) == ClipImage(png.dib_to_png(v5))
    opened = fake_clipboard({clipboard.CF_UNICODETEXT: utf16("ab") + utf16("junk")})
    assert clipboard.read(open_clipboard=opened) == ClipText("ab")
    for blank in (b"", b"\x00\x00", utf16(" \r\n\t")):
        opened = fake_clipboard({clipboard.CF_UNICODETEXT: blank})
        assert clipboard.read(open_clipboard=opened) is None
    # A lone surrogate becomes U+FFFD rather than failing later.
    opened = fake_clipboard({clipboard.CF_UNICODETEXT: b"a\x00\x00\xd8b\x00\x00\x00"})
    assert clipboard.read(open_clipboard=opened) == ClipText("a" + chr(0xFFFD) + "b")
    # Without a registered PNG format the PNG is not asked for.
    assert clipboard.read(open_clipboard=lambda take: take(lambda f, n: None, None)) is None


def test_clipboard_reads_are_capped():
    opened = fake_clipboard({clipboard.CF_UNICODETEXT: utf16("x")})
    clipboard.read(open_clipboard=opened)
    opened = fake_clipboard({})
    clipboard.read(open_clipboard=opened)
    assert dict(opened.asked) == {clipboard.CF_UNICODETEXT: clipboard.MAX_TEXT_BYTES,
                                  PNG_FORMAT: png.MAX_PNG_BYTES + 1,
                                  clipboard.CF_DIBV5: png.MAX_DIB_BYTES,
                                  clipboard.CF_DIB: png.MAX_DIB_BYTES}


def test_too_long_text_refused(monkeypatch):
    monkeypatch.setattr(clipboard, "MAX_TEXT_CHARS", 4)
    monkeypatch.setattr(clipboard, "MAX_TEXT_BYTES", 18)
    for text in ("abcde", "a" * 20):
        opened = fake_clipboard({clipboard.CF_UNICODETEXT: utf16(text)})
        with pytest.raises(clipboard.ClipRefused) as caught:
            clipboard.read(open_clipboard=opened)
        assert caught.value.code == "text_too_large"
    opened = fake_clipboard({clipboard.CF_UNICODETEXT: utf16("abcd")})
    assert clipboard.read(open_clipboard=opened) == ClipText("abcd")


def test_text_goes_by_stdin(tmp_path, monkeypatch):
    code, cli, toaster = run_clip(tmp_path, monkeypatch, ClipText("--to x"))
    assert code == 0
    [call] = cli.calls
    assert call["argv"] == ["text", "-", "--json"] and call["stdin"] == "--to x"
    assert call["environ"]["DROP_CONFIG_DIR"] == str(tmp_path / "cfg")
    assert "Sent the clipboard's text to the feed" in toaster.shown[0]


def test_image_sent_then_temp_removed(tmp_path, monkeypatch):
    data = tiny_png()
    code, cli, toaster = run_clip(tmp_path, monkeypatch, ClipImage(data))
    assert code == 0
    [call] = cli.calls
    path, sent = call["file"]
    assert call["argv"] == ["send", "--json", "--", str(path)]
    assert sent == data and path.name == "clip-20261215-100000.png"
    assert path.parent.name.startswith("drop-clip-") and path.parent.parent == tmp_path / "tmp"
    assert not path.parent.exists()
    assert "Sent the clipboard's picture to the feed" in toaster.shown[0]


def test_temp_removed_when_the_send_raises(tmp_path, monkeypatch):
    def broken(argv, **kwargs):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        run_clip(tmp_path, monkeypatch, ClipImage(tiny_png()), cli=broken)
    assert list((tmp_path / "tmp").iterdir()) == []


def test_empty_clipboard_exit_5(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="drop")
    code, cli, toaster = run_clip(tmp_path, monkeypatch, None)
    assert code == 5 and cli.calls == []
    assert toaster.shown and clip.NOTHING in toaster.shown[0]
    assert clip.NOTHING == "The clipboard holds no text or picture Drop can send."
    assert "nothing_to_send" in caplog.text
    code, cli, toaster = run_clip(tmp_path, monkeypatch, None, "--no-toast")
    assert code == 5 and toaster.shown == []


def test_refused_image_exit_5_with_its_sentence(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="drop")
    refused = png.ImageRefused("image_too_large")
    code, cli, toaster = run_clip(tmp_path, monkeypatch, refused)
    assert code == 5 and cli.calls == []
    assert png.MESSAGES["image_too_large"] in toaster.shown[0]
    assert "image_too_large" in caplog.text


def test_clip_to_machine_passes_to(tmp_path, monkeypatch):
    code, cli, toaster = run_clip(tmp_path, monkeypatch, ClipText("hi"), "--to", "laptop")
    assert code == 0
    assert cli.calls[0]["argv"] == ["text", "-", "--json", "--to=laptop"]
    assert "Sent the clipboard's text to laptop" in toaster.shown[0]
    # The value stays one argument, even one that looks like an option.
    code, cli, toaster = run_clip(tmp_path, monkeypatch, ClipText("hi"), "--to=-x")
    assert cli.calls[0]["argv"] == ["text", "-", "--json", "--to=-x"]
    code, cli, toaster = run_clip(tmp_path, monkeypatch, ClipImage(tiny_png()), "--to", "desk")
    assert cli.calls[0]["argv"][:3] == ["send", "--json", "--to=desk"]
    assert cli.calls[0]["argv"][3] == "--"
    assert "Sent the clipboard's picture to desk" in toaster.shown[0]


def test_cli_failure_passes_its_code_and_logs_only_the_code(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="drop")
    cli = FakeCli(code=2, error={"code": "unknown_destination",
                                 "message": "No machine is named Secretbox."})
    code, _, toaster = run_clip(tmp_path, monkeypatch, ClipText("secret text"), "--to",
                                "Secretbox", cli=cli)
    assert code == 2
    assert "No machine is named Secretbox." in toaster.shown[0]
    assert "unknown_destination" in caplog.text
    assert "Secret" not in caplog.text and "secret" not in caplog.text
    # An answer that is not JSON still fails, with a sentence of Drop's own.
    cli = FakeCli(code=4)
    cli.error = None
    code, _, toaster = run_clip(tmp_path, monkeypatch, ClipText("x"), cli=cli)
    assert code == 4 and toaster.shown


def test_clip_usage(tmp_path, monkeypatch):
    for argv in (["stray"], ["--to"], ["--bogus"]):
        code, cli, _ = run_clip(tmp_path, monkeypatch, ClipText("x"), *argv)
        assert code == 1 and cli.calls == []
