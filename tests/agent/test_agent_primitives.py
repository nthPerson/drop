import json
import os
import sys
from datetime import timedelta

import pytest

from drop.agent import journal as journal_module
from drop.agent.journal import Journal, JournalEntry
from drop.agent.lock import AgentLock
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


def test_the_lock_is_held_until_released_and_releasing_twice_is_harmless(tmp_path):
    a = AgentLock(tmp_path / "agent" / "agent.lock")  # the folder is made on first use
    assert a.acquire() and a.acquire()
    a.release(); a.release()
    assert AgentLock(tmp_path / "agent" / "agent.lock").acquire()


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
    notify = DeliveryResult(None, [], [])
    j.written("N", 1, notify)
    assert Journal(j.path).lookup("N", 1) == JournalEntry("written", notify)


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


def test_a_none_stderr_is_a_sink(monkeypatch):
    monkeypatch.setattr(sys, "stderr", None)
    with open(os.devnull, "w", encoding="utf-8") as out:
        assert main([], stdout=out) == 1  # the help goes to stderr
