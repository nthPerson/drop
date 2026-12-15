import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
from datetime import timedelta

import pytest

from drop.agent import journal as journal_module
from drop.agent.files import agent_files
from drop.agent.journal import Journal, JournalEntry
from drop.agent.lock import AgentLock
from drop.agent.log import AGENT_LOGGER, open_log
from drop.agent.model import DeliveryResult
from drop.agent.status import read_status, write_status
from drop.cli.main import main
from drop.common.names import Rename
from drop.common.timeutil import now_utc, to_iso

RESULT = DeliveryResult("/home/o/Drop/build", ["build"], [Rename("build/CON.txt", "build/_CON.txt")])


def test_second_agent_refuses_to_start(tmp_path):
    a, b = AgentLock(tmp_path / "agent.lock"), AgentLock(tmp_path / "agent.lock")
    assert a.acquire() and not b.acquire()
    a.release(); assert b.acquire()
    b.release()


def test_the_lock_is_held_until_released_and_releasing_twice_is_harmless(tmp_path):
    a = AgentLock(tmp_path / "agent" / "agent.lock")  # the folder is made on first use
    assert a.acquire() and a.acquire()
    a.release(); a.release()
    c = AgentLock(tmp_path / "agent" / "agent.lock")
    assert c.acquire()
    c.release()


def test_a_lock_is_freed_when_its_holder_dies(tmp_path):
    path = tmp_path / "agent.lock"
    # The holder names its own process id: in a Windows virtual environment `sys.executable` can
    # be a launcher whose child is the real interpreter, and killing the launcher alone would
    # leave the lock held.
    hold = ("import os, sys, time; from pathlib import Path; from drop.agent.lock import AgentLock; "
            "assert AgentLock(Path(sys.argv[1])).acquire(); print('held', os.getpid(), flush=True); "
            "time.sleep(60)")
    child = subprocess.Popen([sys.executable, "-c", hold, str(path)], stdout=subprocess.PIPE,
                             text=True)
    mine = AgentLock(path)
    try:
        word, pid = child.stdout.readline().split()
        assert word == "held"
        assert not mine.acquire()
        os.kill(int(pid), getattr(signal, "SIGKILL", signal.SIGTERM))  # TerminateProcess on Windows
        child.wait(10)
        deadline = time.monotonic() + 10  # Windows may free a dead process's lock a little late
        while not mine.acquire():
            assert time.monotonic() < deadline, "the dead holder's lock was never freed"
            time.sleep(0.1)
    finally:
        mine.release()
        child.kill()
        child.wait(10)
        child.stdout.close()


def test_journal_survives_a_torn_line(tmp_path):
    j = Journal(tmp_path / "j.jsonl"); j.writing("D", 1)
    with open(tmp_path / "j.jsonl", "ab") as f: f.write(b'{"d": "D", "a": 1, "st')
    assert Journal(tmp_path / "j.jsonl").lookup("D", 1).state == "writing"


def test_a_record_after_a_torn_line_is_kept(tmp_path):
    j = Journal(tmp_path / "j.jsonl"); j.writing("D", 1)
    with open(tmp_path / "j.jsonl", "ab") as f: f.write(b'{"d": "D", "a": 1, "st')
    j.written("D", 1, RESULT)
    assert Journal(tmp_path / "j.jsonl").lookup("D", 1) == JournalEntry("written", RESULT)


def test_journal_keeps_the_latest_state_and_the_result(tmp_path):
    j = Journal(tmp_path / "agent" / "journal.jsonl")
    assert j.lookup("D", 1) is None
    j.writing("D", 1)
    assert j.lookup("D", 1) == JournalEntry("writing", None)
    j.written("D", 1, RESULT)
    j.writing("D", 2)
    j.reported("D", 1)
    assert j.lookup("D", 1) == JournalEntry("reported", RESULT)  # the result outlives "written"
    assert j.lookup("D", 2) == JournalEntry("writing", None)
    assert j.lookup("E", 1) is None


def test_a_notify_delivery_is_written_with_no_result(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    j.writing("N", 1); j.written("N", 1, None)  # perform returns None for a notify delivery
    assert Journal(tmp_path / "j.jsonl").lookup("N", 1) == JournalEntry("written", None)
    j.reported("N", 1)
    assert Journal(tmp_path / "j.jsonl").lookup("N", 1) == JournalEntry("reported", None)


def test_journal_lines_are_json_and_hold_the_result_as_sent(tmp_path):
    j = Journal(tmp_path / "j.jsonl"); j.written("D", 1, RESULT)
    line = json.loads((tmp_path / "j.jsonl").read_bytes().decode("utf-8"))
    assert (line["d"], line["a"], line["state"]) == ("D", 1, "written")
    assert line["result"] == {"path": "/home/o/Drop/build", "placed": ["build"],
                              "renames": [{"from": "build/CON.txt", "to": "build/_CON.txt"}]}
    if sys.platform != "win32":
        assert (tmp_path / "j.jsonl").stat().st_mode & 0o077 == 0


def test_compact_drops_old_deliveries_and_superseded_lines(tmp_path, monkeypatch):
    j = Journal(tmp_path / "j.jsonl")
    j.writing("OLD", 1); j.written("OLD", 1, RESULT)
    later = now_utc() + timedelta(days=31)
    monkeypatch.setattr(journal_module, "now_utc", lambda: later)
    j.writing("NEW", 1); j.written("NEW", 1, RESULT); j.reported("NEW", 1)
    with open(tmp_path / "j.jsonl", "ab") as f: f.write(b"not json\n")
    assert j.compact() == 1
    assert j.lookup("OLD", 1) is None and j.lookup("NEW", 1) == JournalEntry("reported", RESULT)
    assert len((tmp_path / "j.jsonl").read_bytes().splitlines()) == 1
    assert j.compact() == 0 and Journal(tmp_path / "missing.jsonl").compact() == 0
    assert not (tmp_path / "missing.jsonl").exists()


def test_compact_leaves_a_journal_it_would_not_change_alone(tmp_path, monkeypatch):
    j = Journal(tmp_path / "j.jsonl")
    j.reported("A", 1); j.written("B", 1, RESULT)  # one line per attempt: nothing to fold
    before = (tmp_path / "j.jsonl").stat()

    def no_rewrite(*args, **kwargs):
        raise AssertionError("compact rewrote a journal it had no reason to change")

    monkeypatch.setattr(journal_module, "write_atomically", no_rewrite)
    assert j.compact() == 0
    after = (tmp_path / "j.jsonl").stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_the_folder_is_synced_after_the_journal_is_made_and_after_a_compaction(tmp_path,
                                                                               monkeypatch):
    synced = []
    monkeypatch.setattr(journal_module, "fsync_dir", synced.append)
    j = Journal(tmp_path / "agent" / "j.jsonl")
    j.writing("D", 1)
    assert synced == [tmp_path / "agent"]  # the new file's name is on disk before we go on
    j.written("D", 1, RESULT); j.reported("D", 1)
    assert synced == [tmp_path / "agent"]  # appending to it needs no folder sync
    assert j.compact() == 0  # three lines fold into one
    assert synced == [tmp_path / "agent"] * 2
    assert len((tmp_path / "agent" / "j.jsonl").read_bytes().splitlines()) == 1


def test_status_reports_an_unclean_previous_stop(tmp_path):
    path = tmp_path / "agent" / "status.json"
    assert read_status(path) is None
    write_status(path, pid=1, started_at="2026-12-15T10:00:00Z", connected=False)
    assert read_status(path)["previous_unclean_stop"] is False  # no previous status at all
    write_status(path, connected=True, heartbeat_at="2026-12-15T10:00:30Z")
    # the machine lost power: no stopped_at; then a new run's first write
    write_status(path, pid=2, started_at="2026-12-15T11:00:00Z", connected=False)
    got = read_status(path)
    assert got["previous_unclean_stop"] is True
    assert got["pid"] == 2 and "heartbeat_at" not in got  # nothing of the old run is carried over
    write_status(path, stopped_at="2026-12-15T11:00:00Z")
    # a run that starts within the same second as the last is a new run all the same
    write_status(path, pid=3, started_at="2026-12-15T11:00:00Z")
    assert read_status(path) == {"pid": 3, "started_at": "2026-12-15T11:00:00Z",
                                 "previous_unclean_stop": False}


def test_status_after_a_clean_stop(tmp_path):
    path = tmp_path / "status.json"
    started = now_utc()
    write_status(path, pid=1, version="0.3.0", runs_as="systemd", started_at=started)
    write_status(path, connected=True, connected_since=started, last_error=None)
    write_status(path, stopped_at=started)
    got = read_status(path)
    assert got == {"pid": 1, "version": "0.3.0", "runs_as": "systemd", "started_at": to_iso(started),
                   "connected": True, "connected_since": to_iso(started), "last_error": None,
                   "stopped_at": to_iso(started), "previous_unclean_stop": False}
    write_status(path, pid=2, started_at=to_iso(started + timedelta(hours=1)))
    assert read_status(path)["previous_unclean_stop"] is False
    if sys.platform != "win32":
        assert path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("code", [None, "bad_token", "server_too_old", "x", "a" * 40])
def test_last_error_takes_a_code(tmp_path, code):
    write_status(tmp_path / "status.json", last_error=code)
    assert read_status(tmp_path / "status.json")["last_error"] == code


@pytest.mark.parametrize("bad", ["The server said: no", "Bad_token", "_x", "a" * 41, "1x", "",
                                 "bad token", "bad_token\n", 3, ["bad_token"]])
def test_last_error_refuses_anything_but_a_code(tmp_path, bad):
    with pytest.raises(ValueError):
        write_status(tmp_path / "status.json", last_error=bad)
    assert read_status(tmp_path / "status.json") is None


def test_status_takes_only_its_own_fields_and_reads_damage_as_none(tmp_path):
    path = tmp_path / "status.json"
    with pytest.raises(TypeError):
        write_status(path, message="text from the server")
    path.write_text("{not json", encoding="utf-8")
    assert read_status(path) is None
    path.write_text("[]", encoding="utf-8")
    assert read_status(path) is None


def test_a_none_stdout_is_a_sink(monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)
    assert main(["--version"]) == 0  # pythonw.exe gives the agent no console


def test_an_error_with_no_stderr_goes_to_a_sink(monkeypatch):
    monkeypatch.setattr(sys, "stderr", None)
    with open(os.devnull, "w", encoding="utf-8") as out:
        assert main(["no-such-command"], stdout=out) == 1  # the usage error goes to stderr


def test_a_json_error_with_no_stdout_goes_to_a_sink(monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)
    with open(os.devnull, "w", encoding="utf-8") as err:
        assert main(["no-such-command", "--json"], stderr=err) == 1  # the error object: stdout


def test_agent_files_live_in_one_folder_under_the_config_folder(tmp_path):
    files = agent_files(tmp_path / "cfg")
    assert files.folder == tmp_path / "cfg" / "agent"
    assert (files.journal, files.status, files.lock, files.log) == (
        files.folder / "journal.jsonl", files.folder / "status.json",
        files.folder / "agent.lock", files.folder / "agent.log")


def test_the_agent_log_is_made_once_and_rotates_at_its_size(tmp_path):
    files = agent_files(tmp_path / "cfg")
    drop_logger = logging.getLogger(AGENT_LOGGER)
    level = drop_logger.level
    handler = open_log(tmp_path / "cfg")
    try:
        assert open_log(tmp_path / "cfg") is handler  # a second call adds no second handler
        assert drop_logger.handlers.count(handler) == 1
        assert (handler.maxBytes, handler.backupCount) == (1024 * 1024, 3)
        log = logging.getLogger("drop.agent.anything")
        log.info("delivery %s claimed: %d files", "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F", 3)
        handler.flush()
        assert "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F claimed: 3 files" in files.log.read_text("utf-8")
        if sys.platform != "win32":
            assert files.log.stat().st_mode & 0o077 == 0
        for _ in range(1100):
            log.info("%s", "x" * 1000)
        handler.flush()
        assert (files.folder / "agent.log.1").exists()
        assert files.log.stat().st_size <= 1024 * 1024
        if sys.platform != "win32":  # the file made at rotation is private too
            assert files.log.stat().st_mode & 0o077 == 0
    finally:
        handler.close()
    assert handler not in drop_logger.handlers and drop_logger.level == level
    log.info("after the close")  # goes nowhere, and the folder can be removed (Windows)
    shutil.rmtree(files.folder)


def test_rotation_that_cannot_rename_keeps_writing_and_tries_again_later(tmp_path, monkeypatch):
    """On Windows another process holding agent.log open makes the rename fail: no record may be
    lost, and the old files must stay where they are until a rotation succeeds."""
    from drop.agent import log as log_module

    files = agent_files(tmp_path / "cfg")
    handler = open_log(tmp_path / "cfg")
    try:
        handler.maxBytes = 2000
        (files.folder / "agent.log.1").write_text("one\n", encoding="utf-8")
        (files.folder / "agent.log.2").write_text("two\n", encoding="utf-8")
        log = logging.getLogger("drop.agent.anything")
        real_replace, attempts = os.replace, []

        def held_open(src, dst):
            attempts.append(src)
            raise PermissionError(13, "The process cannot access the file")

        monkeypatch.setattr(log_module.os, "replace", held_open)
        for i in range(60):
            log.info("record %03d %s", i, "x" * 60)
        monkeypatch.setattr(log_module.os, "replace", real_replace)
        handler.flush()
        text = files.log.read_text("utf-8")
        assert all(f"record {i:03d}" in text for i in range(60))  # nothing was dropped
        assert len(attempts) > 1  # tried again at a later record
        assert (files.folder / "agent.log.1").read_text("utf-8") == "one\n"  # nothing shifted
        assert (files.folder / "agent.log.2").read_text("utf-8") == "two\n"
        assert not (files.folder / "agent.log.3").exists()
        log.info("record after")  # the rename works again: this record rotates
        handler.flush()
        assert "record 059" in (files.folder / "agent.log.1").read_text("utf-8")
        assert (files.folder / "agent.log.2").read_text("utf-8") == "one\n"
        assert (files.folder / "agent.log.3").read_text("utf-8") == "two\n"
        assert "record after" in files.log.read_text("utf-8")
    finally:
        handler.close()


def test_agent_files_for_the_desktop(tmp_path):
    files = agent_files(tmp_path / "cfg")
    folder = tmp_path / "cfg" / "agent"
    assert (files.paused, files.recent, files.tray_lock, files.desktop_log) == (
        folder / "paused", folder / "recent.json", folder / "tray.lock", folder / "desktop.log")


def test_status_accepts_paused_and_web_url(tmp_path):
    path = tmp_path / "status.json"
    write_status(path, paused=True, web_url="https://drop.example.com")
    assert read_status(path) == {"paused": True, "web_url": "https://drop.example.com"}
    write_status(path, paused=False, web_url=None)
    assert read_status(path) == {"paused": False, "web_url": None}
    for bad in ({"paused": "yes"}, {"paused": 1}, {"web_url": 5}, {"web_url": ["x"]}):
        with pytest.raises(ValueError):
            write_status(path, **bad)


def test_open_log_named_file(tmp_path):
    files = agent_files(tmp_path / "cfg")
    agent_handler = open_log(tmp_path / "cfg")
    desktop = open_log(tmp_path / "cfg", name="desktop.log")
    try:
        assert desktop is not agent_handler
        assert open_log(tmp_path / "cfg", name="desktop.log") is desktop
        assert desktop.baseFilename == os.path.abspath(files.desktop_log)
        assert (desktop.maxBytes, desktop.backupCount) == (1024 * 1024, 3)
        desktop.doRollover()  # rotates desktop.log only
        assert files.log.exists() and not (files.folder / "agent.log.1").exists()
        assert (files.folder / "desktop.log.1").exists()
    finally:
        desktop.close()
        agent_handler.close()
    for bad in ("", ".", "..", "../x.log", "sub/x.log", "sub\\x.log"):
        with pytest.raises(ValueError):
            open_log(tmp_path / "cfg", name=bad)
