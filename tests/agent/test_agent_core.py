import contextlib
import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from drop.agent import runner
from drop.agent.api import AgentApi
from drop.agent.files import agent_files
from drop.agent.messages import MESSAGES, DeliveryRefused, clean_message
from drop.agent.model import DeliveryResult
from drop.agent.policy import Policy, Root
from drop.agent.sse import SseEvent
from drop.agent.status import read_status
from drop.cli.api import ApiClient
from drop.cli.errors import CliError
from drop.common.safewrite import WRITE_REFUSED_CODES, WriteRefused
from drop.common.version import VERSION
from drop.server import db
from tests.test_safewrite import ulid_at


def _revoke_by_sql(conn):
    with db.tx(conn):
        conn.execute("UPDATE devices SET revoked_at = '2026-12-15T00:00:00Z' "
                     "WHERE name = 'lark-dev'")


def _status_of(agent):
    return read_status(agent.status_path)


# --- the brief's tests -------------------------------------------------------------------------


def test_drain_claims_performs_and_reports(agent, deliver_to_machine, dclient):
    d = deliver_to_machine("a.txt", b"a")
    assert agent.drain() == 1
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["status"] == "delivered"


def test_written_but_unreported_is_reported_without_writing(agent, deliver_to_machine, dclient, conn, events):
    d = deliver_to_machine("a.txt", b"a")
    agent.journal.written(d["id"], 1, DeliveryResult("/x/a.txt", ["a.txt"], []))
    agent.drain()
    assert agent.performed == [] and dclient.get(f"/api/v1/deliveries/{d['id']}").json()["result"]["path"] == "/x/a.txt"


def test_writing_without_written_reports_interrupted(agent, deliver_to_machine, dclient):
    d = deliver_to_machine("a.txt", b"a"); agent.journal.writing(d["id"], 1)
    agent.drain()
    got = dclient.get(f"/api/v1/deliveries/{d['id']}").json()
    assert (got["status"], got["error"]["code"], agent.performed) == ("failed", "interrupted", [])


def test_retry_is_a_new_attempt_and_writes_again(agent, deliver_to_machine, dclient):
    d = deliver_to_machine("a.txt", b"a")
    agent.perform_raises = WriteRefused("denied", "x")
    assert agent.drain() == 1
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["status"] == "failed"
    r = dclient.post(f"/api/v1/deliveries/{d['id']}/retry", json={})
    assert (r.status_code, r.json()["attempt"]) == (200, 2)
    agent.perform_raises = None
    assert agent.drain() == 1
    got = dclient.get(f"/api/v1/deliveries/{d['id']}").json()
    assert (got["status"], got["attempt"]) == ("delivered", 2)
    assert [c.delivery["attempt"] for c in agent.performed] == [1, 2]
    assert agent.journal.lookup(d["id"], 2).state == "reported"


def test_a_refusal_becomes_a_failed_receipt(agent, deliver_to_machine, dclient):
    d = deliver_to_machine("a.txt", b"a")
    agent.perform_raises = WriteRefused("denied", "x")
    agent.drain()
    got = dclient.get(f"/api/v1/deliveries/{d['id']}").json()
    assert (got["status"], got["error"]["code"]) == ("failed", "denied")
    assert got["error"]["message"] == MESSAGES["denied"]


def test_a_partial_placement_says_so(agent, deliver_to_machine, dclient):
    d = deliver_to_machine("a.txt", b"a")
    agent.perform_raises = WriteRefused("too_many_clashes", "b.txt", placed=[Path("/x/a.txt")])
    agent.drain()
    got = dclient.get(f"/api/v1/deliveries/{d['id']}").json()
    assert (got["status"], got["error"]["code"]) == ("failed", "too_many_clashes")
    assert got["error"]["message"] == (MESSAGES["too_many_clashes"]
                                       + " 1 of its top-level names were already placed.")


def test_every_runner_code_has_a_message():
    assert set(MESSAGES) >= set(WRITE_REFUSED_CODES) | {"interrupted", "agent_error"}


def test_lost_claim_race_moves_on(agent, deliver_to_machine, dclient, monkeypatch):
    d = deliver_to_machine("a.txt", b"a")  # a real pending delivery, so drain has something to lose
    monkeypatch.setattr(agent.api, "claim", lambda delivery_id: None)  # another claimer won
    fails = []; monkeypatch.setattr(agent.api, "fail", lambda *a: fails.append(a) or True)
    assert agent.drain() == 0 and agent.performed == [] and fails == []
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["status"] == "pending"


def test_run_sweeps_staging_at_start(agent, policy_files, stop_after_first_drain):
    old = policy_files.inbox / f".drop-staging-{ulid_at(time.time() - 7200)}"; old.mkdir()
    assert agent.run(stop_after_first_drain) == 0 and not old.exists()


def test_bad_token_stops_the_agent_with_exit_3(agent, conn):
    _revoke_by_sql(conn)
    assert agent.run(threading.Event()) == 3
    assert _status_of(agent)["last_error"] == "bad_token" and agent.sleeps == []


def test_backoff_sequence(agent_with_dead_transport):
    agent, stop = agent_with_dead_transport, threading.Event()

    def sleep(seconds):
        agent.sleeps.append(seconds)
        if len(agent.sleeps) == 9:
            stop.set()

    agent.sleep = sleep
    assert agent.run(stop) == 0
    assert agent.sleeps == [1, 2, 4, 8, 16, 30, 60, 60, 60]
    assert _status_of(agent)["last_error"] == "unreachable"


def test_logs_carry_no_names(agent, deliver_to_machine, caplog):
    caplog.set_level(logging.INFO)
    d = deliver_to_machine("secret-name.txt", b"a")
    agent.drain()
    assert d["id"] in caplog.text and "secret-name" not in caplog.text


# --- receipts ----------------------------------------------------------------------------------


def test_an_unexpected_error_fails_as_agent_error_and_logs_its_type_only(agent, deliver_to_machine,
                                                                         dclient, caplog):
    caplog.set_level(logging.INFO)
    d = deliver_to_machine("a.txt", b"a")
    agent.perform_raises = PermissionError(13, "Permission denied", "/home/o/secret-folder")
    agent.drain()
    got = dclient.get(f"/api/v1/deliveries/{d['id']}").json()
    assert (got["status"], got["error"]) == (
        "failed", {"code": "agent_error", "message": MESSAGES["agent_error"]})
    assert "PermissionError" in caplog.text and d["id"] in caplog.text
    assert "secret-folder" not in caplog.text and "Traceback" not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)


@pytest.mark.parametrize("raised", [DeliveryRefused("no_such_code"),
                                    WriteRefused("no_such_code", "x")])
def test_an_unknown_refusal_code_fails_as_agent_error(agent, deliver_to_machine, dclient, raised):
    d = deliver_to_machine("a.txt", b"a")
    agent.perform_raises = raised
    agent.drain()
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["error"] == {
        "code": "agent_error", "message": MESSAGES["agent_error"]}


def test_a_delivery_refused_uses_its_own_message(agent, deliver_to_machine, dclient):
    d = deliver_to_machine("a.txt", b"a")
    agent.perform_raises = DeliveryRefused("blocked_type")
    agent.drain()
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["error"] == {
        "code": "blocked_type", "message": MESSAGES["blocked_type"]}


def test_a_requeue_with_a_new_attempt_is_journalled_under_the_claimed_attempt(
        agent, deliver_to_machine, dclient, conn):
    d = deliver_to_machine("a.txt", b"a")
    agent.journal.writing(d["id"], 1)  # a crash while writing attempt 1
    with db.tx(conn):  # the server put the claim back as attempt 2
        conn.execute("UPDATE deliveries SET attempt = 2 WHERE id = ?", (d["id"],))
    assert agent.drain() == 1
    got = dclient.get(f"/api/v1/deliveries/{d['id']}").json()
    assert (got["status"], got["attempt"]) == ("delivered", 2)
    assert [c.delivery["attempt"] for c in agent.performed] == [2]
    assert agent.journal.lookup(d["id"], 2).state == "reported"


def test_a_result_the_server_refuses_fails_the_delivery_once(agent, deliver_to_machine, dclient,
                                                              monkeypatch):
    d = deliver_to_machine("a.txt", b"a")
    agent.perform = lambda c: DeliveryResult("/x/a\x07.txt", ["a.txt"], [])  # 422 bad_result
    assert agent.drain() == 1
    got = dclient.get(f"/api/v1/deliveries/{d['id']}").json()
    assert (got["status"], got["error"]["code"]) == ("failed", "agent_error")
    assert agent.drain() == 0


def test_a_failure_cannot_be_refused_for_its_code_or_message(agent, deliver_to_machine, dclient):
    d = deliver_to_machine("a.txt", b"a")
    claimed = agent.api.claim(d["id"])
    message = "a\x00b\u202ec\ud800" + "x" * 600
    assert agent.api.fail(claimed, "Not A Code", message) is True
    got = dclient.get(f"/api/v1/deliveries/{d['id']}").json()["error"]
    assert got["code"] == "agent_error"
    assert got["message"] == clean_message(message) and len(got["message"]) == 500
    assert got["message"].startswith("abc")


def test_clean_message():
    assert clean_message("fine") == "fine"
    assert clean_message("a\nb\x7f\u2066c") == "abc"
    assert len(clean_message("y" * 501)) == 500


# --- the API client ----------------------------------------------------------------------------


def test_claim_progress_and_complete_through_the_api(agent, deliver_to_machine, dclient):
    d = deliver_to_machine("a.txt", b"a")
    claimed = agent.api.claim(d["id"])
    assert claimed.delivery["id"] == d["id"] and claimed.item["id"] == d["item_id"]
    assert agent.api.claim(d["id"]) is None  # not pending any more
    assert agent.api.progress(claimed, 1) is True
    chunks = []
    agent.api.fetch_file(d["item_id"], 0, chunks.append)
    assert b"".join(chunks) == b"a"
    assert agent.api.complete(claimed, DeliveryResult("/x/a.txt", ["a.txt"], [])) is True
    assert agent.api.complete(claimed, DeliveryResult("/x/a.txt", ["a.txt"], [])) is False
    assert agent.api.progress(claimed, 1) is False
    assert agent.api.fail(claimed, "agent_error", "x") is False


def test_other_errors_pass_through_the_api(agent, deliver_to_machine):
    with pytest.raises(CliError) as caught:
        agent.api.claim("01JF8Z3Q4X5Y6Z7A8B9C0D1E2F")
    assert (caught.value.code, caught.value.exit_code) == ("not_found", 2)


def _sse_client(chunks):
    def answer(request):
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              content=iter(chunks))

    return AgentApi(ApiClient("http://127.0.0.1:8761", "token",
                              http=httpx.Client(transport=httpx.MockTransport(answer))))


def test_the_stream_reads_lines_split_across_chunks():
    text = ': ping\r\n\r\nevent: delivery.created\r\ndata: {"item_id": "é€"}\r\n\r\n'.encode()
    cut = text.index("€".encode()) + 1  # inside a three-byte character
    chunks = [text[:5], text[5:cut], text[cut:]]
    with _sse_client(chunks).stream() as events:
        got = list(events)
    assert got[0].type == "ping"
    assert (got[1].type, json.loads(got[1].data)) == ("delivery.created", {"item_id": "é€"})


def test_a_stream_that_breaks_is_unreachable():
    def answer(request):
        def body():
            yield b": ping\n\n"
            raise httpx.ReadTimeout("no ping", request=request)

        return httpx.Response(200, content=body())

    api = AgentApi(ApiClient("http://127.0.0.1:8761", "token",
                             http=httpx.Client(transport=httpx.MockTransport(answer))))
    with pytest.raises(CliError) as caught, api.stream() as events:
        list(events)
    assert (caught.value.code, caught.value.exit_code) == ("unreachable", 4)


# --- the run loop ------------------------------------------------------------------------------


def test_run_reports_its_state_and_status(agent, client, stop_after_first_drain, policy_files):
    assert agent.run(stop_after_first_drain) == 0
    dev = next(d for d in client.get("/api/v1/devices").json()["devices"]
               if d["name"] == "lark-dev")
    assert dev["agent"]["runs_as"] == "foreground" and dev["agent"]["version"] == VERSION
    assert [(r["alias"], r["path"]) for r in dev["agent"]["roots"]] == [
        ("inbox", str(policy_files.inbox.resolve())),
        ("downloads", str(policy_files.downloads.resolve()))]
    status = _status_of(agent)
    assert status["runs_as"] == "foreground" and status["version"] == VERSION
    assert status["connected"] is False and status["last_error"] is None  # the stream closed
    assert status["problems"] == [] and status["heartbeat_at"] and status["started_at"]


def test_problems_with_roots_go_to_the_status_file_only(agent, stop_after_first_drain, caplog,
                                                        policy_files):
    caplog.set_level(logging.INFO)
    agent.policy = Policy(roots=agent.policy.roots, deny=agent.policy.deny, aliases=(),
                          problems=("Root work (/home/o/secret-place) is not used: gone.",),
                          home=agent.policy.home)
    assert agent.run(stop_after_first_drain) == 0
    assert _status_of(agent)["problems"] == ["Root work (/home/o/secret-place) is not used: gone."]
    assert "secret-place" not in caplog.text


def _policy_with(roots, aliases=(), home=Path("/home/o")):
    return Policy(roots={r.alias: r for r in roots}, deny=(), aliases=tuple(aliases), problems=(),
                  home=home)


def test_the_state_report_is_cut_to_what_the_server_accepts():
    roots = [Root(f"r{i}", f"~/r{i}", Path(f"/home/o/r{i}")) for i in range(40)]
    roots.insert(1, Root("long", "~/long", Path("/home/o/" + "l" * 1100)))
    roots.insert(2, Root("odd", "~/odd", Path("/home/o/odd\udcff")))  # not UTF-8 on disk
    state, cut = runner.build_state(_policy_with(roots, ["a-box", "a-box", "b-box"]), "systemd")
    assert cut is True
    assert [r["alias"] for r in state["roots"]] == [f"r{i}" for i in range(32)]
    assert state["aliases"] == ["a-box", "b-box"]
    assert set(state) == {"version", "platform", "runs_as", "home", "roots", "aliases"}
    state, cut = runner.build_state(_policy_with(roots[:3]), "systemd")
    assert cut is True and [r["alias"] for r in state["roots"]] == ["r0"]
    state, cut = runner.build_state(_policy_with([roots[0]]), "systemd")
    assert cut is False


def test_the_state_report_fits_in_16_kib():
    roots = [Root(f"r{i}", "/" + "c" * 1000, Path("/" + "p" * 1000 + str(i))) for i in range(32)]
    state, cut = runner.build_state(_policy_with(roots), "systemd")
    assert cut is True and 0 < len(state["roots"]) < 32
    assert len(json.dumps(state).encode()) <= 16 * 1024
    state, cut = runner.build_state(_policy_with([], home=Path("/" + "h" * 1100)), "systemd")
    assert cut is True and state["home"] == ""


def test_the_agents_state_limits_are_the_servers():
    from drop.server import routes_agent

    assert (runner.MAX_STATE_BYTES, runner.MAX_STATE_ROOTS, runner.MAX_STATE_TEXT) == (
        routes_agent.MAX_STATE_BYTES, routes_agent.MAX_ROOTS, routes_agent.MAX_STATE_TEXT)


def test_an_oversized_state_is_cut_accepted_and_noted(agent, client, stop_after_first_drain,
                                                      policy_files):
    many = {f"r{i}": Root(f"r{i}", "~/Drop", policy_files.inbox) for i in range(40)}
    agent.policy = Policy(roots=many, deny=(), aliases=("lark-box",) * 2, problems=(),
                          home=agent.policy.home)
    assert agent.run(stop_after_first_drain) == 0
    dev = next(d for d in client.get("/api/v1/devices").json()["devices"]
               if d["name"] == "lark-dev")
    assert len(dev["agent"]["roots"]) == 32 and dev["aliases"] == ["lark-box"]
    assert _status_of(agent)["last_error"] == "state_trimmed"


def test_a_refused_state_neither_stops_the_agent_nor_repeats(agent, stop_after_first_drain,
                                                             monkeypatch):
    calls = []

    def refuse(state):
        calls.append(state)
        raise CliError("bad_state", "The agent's report is not valid.", exit_code=1)

    monkeypatch.setattr(agent.api, "report_state", refuse)
    assert agent.run(stop_after_first_drain) == 0
    assert len(calls) == 1 and agent.sleeps == []
    assert _status_of(agent)["last_error"] == "bad_state"


@pytest.mark.parametrize("version", ["0.2.9", "0.0.0", "not a version", None])
def test_a_server_too_old_stops_the_agent(agent, monkeypatch, version):
    monkeypatch.setattr(agent.api, "me", lambda: {"server": {"version": version}})
    assert agent.run(threading.Event()) == 5
    assert _status_of(agent)["last_error"] == "server_too_old"


def test_a_client_too_old_stops_the_agent(agent, monkeypatch):
    def too_old():
        raise CliError("client_too_old", "This client is older than the server accepts.",
                       exit_code=5)

    monkeypatch.setattr(agent.api, "me", too_old)
    assert agent.run(threading.Event()) == 5
    assert _status_of(agent)["last_error"] == "client_too_old"


class _FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _fake_stream(agent, monkeypatch, plans, *, then_empty=False):
    """Replaces `agent.api.stream`: each connection plays the next plan, a list of events or
    numbers (seconds the fake clock moves on), or "refuse". Past the last plan, the stream refuses to connect,
    or with `then_empty` ends at once every time. A test whose agent reconnects more than 50
    times fails, rather than spin."""
    plans, connections = list(plans), []

    @contextlib.contextmanager
    def stream():
        connections.append(1)
        assert len(connections) <= 50, "the agent reconnected without waiting"
        if not plans and not then_empty:
            raise CliError("unreachable", "The Drop server cannot be reached.", exit_code=4)
        plan = plans.pop(0) if plans else []
        if plan == "refuse":
            raise CliError("unreachable", "The Drop server cannot be reached.", exit_code=4)

        def events():
            for step in plan:
                if isinstance(step, (int, float)):
                    agent.clock.now += step
                else:
                    yield step

        yield events()

    monkeypatch.setattr(agent.api, "stream", stream)


def test_a_stream_that_ends_at_once_backs_off(agent, monkeypatch):
    agent.clock = _FakeClock()
    stop = threading.Event()
    # as a revoked machine's stream does, in the moment before its requests are refused
    _fake_stream(agent, monkeypatch, [], then_empty=True)

    def sleep(seconds):
        agent.sleeps.append(seconds)
        if len(agent.sleeps) == 9:
            stop.set()

    agent.sleep = sleep
    assert agent.run(stop) == 0
    assert agent.sleeps == [1, 2, 4, 8, 16, 30, 60, 60, 60]
    assert _status_of(agent)["connected"] is False


def test_a_stream_that_stayed_up_resets_the_backoff(agent, monkeypatch):
    agent.clock = _FakeClock()
    stop = threading.Event()
    _fake_stream(agent, monkeypatch, [[], [], [61], [], [61]])

    def sleep(seconds):
        agent.sleeps.append(seconds)
        if len(agent.sleeps) == 4:
            stop.set()

    agent.sleep = sleep
    assert agent.run(stop) == 0
    # 1, 2 for the two short streams; none after the long one; 1 after the next short one; the
    # long one's end and the refused connection after it: 1 again
    assert agent.sleeps == [1, 2, 1, 1]


def test_delivery_frames_and_the_poll_interval_drain(agent, monkeypatch):
    agent.clock = _FakeClock()
    agent.poll_s = 300
    drains = []
    monkeypatch.setattr(agent, "drain", lambda: drains.append(agent.clock.now) or 0)
    ping, created = SseEvent("ping", "", None), SseEvent("delivery.created", "{}", "1")
    _fake_stream(agent, monkeypatch, [[ping, 10, created, ping, 100, ping, 200, ping, 61]])
    stop = threading.Event()
    agent.sleep = lambda seconds: stop.set()
    assert agent.run(stop) == 0
    # on connect; on the delivery frame; then at the first frame 300 s after that drain
    assert drains == [1000.0, 1010.0, 1310.0]


def test_heartbeats_while_connected_survive_a_status_that_cannot_be_written(agent, monkeypatch):
    agent.clock = _FakeClock()
    ping = SseEvent("ping", "", None)
    _fake_stream(agent, monkeypatch, [[ping, 31, ping, 31, ping, 61]])
    writes, real = [], runner.write_status

    def flaky(path, **fields):
        writes.append(fields)
        if "heartbeat_at" in fields and len(writes) % 2:
            raise PermissionError(13, "held open by a reader")
        real(path, **fields)

    monkeypatch.setattr(runner, "write_status", flaky)
    stop = threading.Event()
    agent.sleep = lambda seconds: stop.set()
    assert agent.run(stop) == 0
    assert sum("heartbeat_at" in w for w in writes) >= 4
    assert read_status(agent.status_path)["started_at"]


def test_the_first_status_write_is_retried_as_a_new_run(agent, monkeypatch):
    calls, real = [], runner.write_status

    def first_fails(path, **fields):
        calls.append(fields)
        if len(calls) == 1:
            raise PermissionError(13, "held open by a reader")
        real(path, **fields)

    monkeypatch.setattr(runner, "write_status", first_fails)
    _fake_stream(agent, monkeypatch, [])
    stop = threading.Event()
    agent.sleep = lambda seconds: stop.set()
    assert agent.run(stop) == 0
    assert "started_at" in calls[0] and "started_at" in calls[1]
    assert all("started_at" not in c for c in calls[2:])


def _held_status(monkeypatch, held):
    """`write_status` that fails with `PermissionError` (a reader holds the file, on Windows)
    while `held(fields)` says so; returns the status read back after each write that succeeded."""
    written, real = [], runner.write_status

    def write(path, **fields):
        if held(fields):
            raise PermissionError(13, "held open by a reader")
        real(path, **fields)
        written.append(read_status(path))

    monkeypatch.setattr(runner, "write_status", write)
    return written


def test_a_status_write_that_fails_keeps_its_fields_for_the_next(agent, monkeypatch):
    """Review M1: the one-shot writes of `connected` and `web_url` fail (every try); the next
    write, a heartbeat, carries them."""
    agent.clock, agent.status_wait = _FakeClock(), lambda seconds: None
    monkeypatch.setattr(agent.api, "me", lambda: {"server": {
        "version": "0.6.0", "web_url": "https://drop.example.com"}})
    ping = SseEvent("ping", "", None)
    _fake_stream(agent, monkeypatch, [[ping, 31, ping]])
    # Every write after the run's first is held until the clock has moved on to the heartbeat.
    written = _held_status(monkeypatch, lambda f: "started_at" not in f
                           and agent.clock.now < 1031)
    stop = threading.Event()
    agent.sleep = lambda seconds: stop.set()
    assert agent.run(stop) == 0
    first, beat = written[0], written[1]
    assert first["connected"] is False and "web_url" not in first
    assert beat["connected"] is True and beat["connected_since"]
    assert beat["web_url"] == "https://drop.example.com"


def test_a_status_write_held_once_is_tried_again(agent, monkeypatch):
    """As `recent.record`: a replace that a reader makes fail is tried again shortly."""
    waits, tries = [], []
    agent.status_wait = waits.append

    def held(fields):
        tries.append(1)
        return len(tries) <= 2

    written = _held_status(monkeypatch, held)
    assert agent._status(connected=True) is True
    assert written[-1]["connected"] is True and waits == [runner.STATUS_WAIT_S] * 2
    tries.clear()
    waits.clear()
    written = _held_status(monkeypatch, lambda f: True)
    assert agent._status(paused=True) is False
    assert waits == [runner.STATUS_WAIT_S] * (runner.STATUS_TRIES - 1)


def test_revocation_mid_run_ends_with_exit_3(agent, deliver_to_machine, client, conn,
                                             monkeypatch):
    me = conn.execute("SELECT id FROM devices WHERE name = 'lark-dev'").fetchone()["id"]
    drain = agent.drain
    revoked = []

    def drain_then_revoke():
        n = drain()
        if not revoked:
            revoked.append(client.delete(f"/api/v1/devices/{me}").status_code)
        return n

    monkeypatch.setattr(agent, "drain", drain_then_revoke)
    assert agent.run(threading.Event()) == 3  # the stream ends, the next connect is refused
    assert revoked == [204] and agent.sleeps == [1]
    assert _status_of(agent)["last_error"] == "bad_token"


def test_the_journal_is_compacted_at_start_and_when_it_grows(agent, deliver_to_machine,
                                                             stop_after_first_drain, monkeypatch):
    compactions = []
    real = agent.journal.compact
    monkeypatch.setattr(agent.journal, "compact", lambda: compactions.append(1) or real())
    monkeypatch.setattr(runner, "JOURNAL_COMPACT_BYTES", 1)
    deliver_to_machine("a.txt", b"a"); deliver_to_machine("b.txt", b"b")
    assert agent.run(stop_after_first_drain) == 0
    assert len(compactions) >= 2  # at start-up, and between the two deliveries


def test_an_error_on_one_delivery_does_not_stop_the_others(agent, deliver_to_machine, dclient,
                                                           monkeypatch):
    first = deliver_to_machine("a.txt", b"a"); second = deliver_to_machine("b.txt", b"b")
    claim = agent.api.claim

    def claim_or_vanish(delivery_id):
        if delivery_id == first["id"]:
            raise CliError("not_found", "There is nothing here.", exit_code=2)
        return claim(delivery_id)

    monkeypatch.setattr(agent.api, "claim", claim_or_vanish)
    assert agent.drain() == 1
    assert dclient.get(f"/api/v1/deliveries/{second['id']}").json()["status"] == "delivered"


# --- drop agent run ----------------------------------------------------------------------------


def test_agent_run_while_paused_claims_nothing(agent_cli, enrolled_cli, policy_files,
                                              deliver_to_machine, dclient, monkeypatch):
    """Review M5: `drop agent pause`, then `drop agent run` (the real wiring: `paused` is the
    flag file's `exists`) with a delivery pending: the agent waits paused and claims nothing."""
    from drop.cli import cmd_agent

    d = deliver_to_machine("a.txt", b"a")
    assert agent_cli("agent", "pause", "--json").code == 0
    waits = []

    class Bounded(runner.Agent):  # the run's own `stop.wait`, set after three pause polls
        def __init__(self, *args, sleep, **kwargs):
            stop = sleep.__self__

            def wait(seconds):
                waits.append(seconds)
                if len(waits) == 3:
                    stop.set()
                return stop.is_set()

            super().__init__(*args, sleep=wait, **kwargs)

        def _listen(self, stop):  # reached only unpaused: drain once instead of streaming
            self.drain()
            stop.set()

    monkeypatch.setattr(cmd_agent, "Agent", Bounded)
    r = agent_cli("agent", "run", "--json")
    assert r.code == 0, r.out
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["status"] == "pending"
    assert waits == [runner.PAUSE_POLL_S] * 3
    assert read_status(agent_files(policy_files.config).status)["paused"] is True


def test_agent_run_refuses_a_second_agent(agent_cli, enrolled_cli, policy_files, agent_environ,
                                         monkeypatch):
    from drop.agent.lock import AgentLock
    from drop.cli import cmd_agent

    sleeps = []
    monkeypatch.setattr(cmd_agent, "_lock_sleep", sleeps.append)
    held = AgentLock(agent_files(Path(agent_environ["DROP_CONFIG_DIR"])).lock)
    assert held.acquire()
    try:
        r = agent_cli("agent", "run", "--json")
    finally:
        held.release()
    assert (r.code, r.out["error"]["code"]) == (5, "already_running")
    assert "drop agent service status" in r.out["error"]["hint"]
    # It tried LOCK_TRIES times, LOCK_WAIT_S apart, before answering.
    assert sleeps == [cmd_agent.LOCK_WAIT_S] * (cmd_agent.LOCK_TRIES - 1)
    assert (cmd_agent.LOCK_TRIES, cmd_agent.LOCK_WAIT_S) == (5, 0.2)


def test_agent_run_takes_a_lock_freed_on_the_third_try(agent_cli, enrolled_cli, policy_files,
                                                      agent_environ, conn, monkeypatch):
    """The tray probes the lock, and both start at sign-in: a lock let go within about a second
    is taken. The revoked token ends the run, which shows the agent did start."""
    from drop.agent.lock import AgentLock
    from drop.cli import cmd_agent

    held = AgentLock(agent_files(Path(agent_environ["DROP_CONFIG_DIR"])).lock)
    assert held.acquire()
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            held.release()

    monkeypatch.setattr(cmd_agent, "_lock_sleep", sleep)
    _revoke_by_sql(conn)
    try:
        r = agent_cli("agent", "run", "--json")
    finally:
        held.release()
    assert (r.code, r.out["error"]["code"]) == (3, "bad_token")
    assert len(sleeps) == 2


def test_agent_run_with_a_revoked_token_exits_3_and_cleans_up(agent_cli, enrolled_cli,
                                                              policy_files, agent_environ, conn):
    from drop.agent.lock import AgentLock
    from drop.agent.log import AgentLogHandler

    _revoke_by_sql(conn)
    r = agent_cli("agent", "run", "--runs-as", "systemd", "--json")
    assert (r.code, r.out["error"]["code"]) == (3, "bad_token")
    files = agent_files(Path(agent_environ["DROP_CONFIG_DIR"]))
    status = read_status(files.status)
    assert status["runs_as"] == "systemd" and status["stopped_at"]
    assert status["last_error"] == "bad_token"
    assert files.log.exists()
    assert not any(isinstance(h, AgentLogHandler) for h in logging.getLogger("drop").handlers)
    lock = AgentLock(files.lock)
    assert lock.acquire()  # released
    lock.release()


def test_agent_run_needs_an_agent_configuration(agent_cli, enrolled_cli):
    r = agent_cli("agent", "run", "--json")
    assert (r.code, r.out["error"]["code"]) == (3, "agent_not_configured")


# --- fix round 1: stopping, heartbeats, claims kept across an outage, state re-reported ---------

posix_only = pytest.mark.skipif(sys.platform == "win32",
                                reason="Windows stops the agent with TerminateProcess")


def _statuses(dclient, deliveries):
    return [dclient.get(f"/api/v1/deliveries/{d['id']}").json()["status"] for d in deliveries]


def test_a_stop_ends_the_drain_after_the_delivery_in_progress(agent, deliver_to_machine, dclient):
    sent = [deliver_to_machine(f"{n}.txt", n.encode()) for n in "abc"]
    stop = threading.Event()
    perform = agent.perform

    def perform_then_stop(c):
        stop.set()  # asked to stop while the first delivery is being written
        return perform(c)

    agent.perform = perform_then_stop
    assert agent.run(stop) == 0
    assert len(agent.performed) == 1
    assert _statuses(dclient, sent) == ["delivered", "pending", "pending"]


def _when_connected(agent, then, *, within_s=10.0):
    """A thread that runs `then()` once the agent's status says it is connected; returns it."""
    def wait():
        deadline = time.monotonic() + within_s
        while time.monotonic() < deadline:
            status = read_status(agent.status_path)
            if status and status.get("connected"):
                then()
                return
            time.sleep(0.02)

    thread = threading.Thread(target=wait, daemon=True)
    thread.start()
    return thread


def _sigterm_if_handled(sent):
    # Only while the agent's handler is installed: the default action would end pytest.
    if callable(signal.getsignal(signal.SIGTERM)):
        sent.append(time.monotonic())
        os.kill(os.getpid(), signal.SIGTERM)


@posix_only
def test_sigterm_while_the_stream_is_idle_stops_the_run_at_once(agent, monkeypatch):
    from drop.cli.api import ApiClient as Client
    from drop.cli.cmd_agent import _stop_on_signals
    from drop.server import events

    monkeypatch.setattr(events, "MAX_STREAM_S", 30.0)  # idle: the next ping is 20 s away
    responses, open_stream = [], Client.stream

    @contextlib.contextmanager
    def recording(self, path, **kwargs):
        with open_stream(self, path, **kwargs) as response:
            responses.append(response)
            yield response

    monkeypatch.setattr(Client, "stream", recording)
    stop, sent = threading.Event(), []
    killer = _when_connected(agent, lambda: _sigterm_if_handled(sent))
    watchdog = threading.Timer(25, stop.set)  # never hangs: the stream ends by 30 s anyway
    watchdog.start()
    try:
        with _stop_on_signals(stop, agent):
            assert agent.run(stop) == 0
        ended = time.monotonic()
    finally:
        watchdog.cancel()
        killer.join(10)
    assert sent and ended - sent[0] < 5, "the idle read was not interrupted"
    assert responses and all(r.is_closed for r in responses)
    assert read_status(agent.status_path)["connected"] is False


@posix_only
def test_agent_run_stops_on_sigterm_and_records_it(agent_cli, enrolled_cli, policy_files,
                                                  agent_environ, client, conn):
    from drop.agent.lock import AgentLock

    files = agent_files(Path(agent_environ["DROP_CONFIG_DIR"]))
    me = conn.execute("SELECT id FROM devices WHERE name = 'lark-dev'").fetchone()["id"]
    sent = []
    probe = SimpleNamespace(status_path=files.status)
    killer = _when_connected(probe, lambda: _sigterm_if_handled(sent), within_s=20)
    # never hangs: a revoke ends the run with exit 3 (and fails the test) if the signal does not
    watchdog = threading.Timer(25, lambda: client.delete(f"/api/v1/devices/{me}"))
    watchdog.start()
    try:
        r = agent_cli("agent", "run", "--json")
        ended = time.monotonic()
    finally:
        watchdog.cancel()
        killer.join(10)
    assert (r.code, r.out) == (0, {"ok": True, "stopped": True})
    assert sent and ended - sent[0] < 5
    status = read_status(files.status)
    assert status["stopped_at"] and status["connected"] is False
    lock = AgentLock(files.lock)
    assert lock.acquire()
    lock.release()


@posix_only
def test_a_signal_during_a_delivery_does_not_interrupt_the_write(agent, deliver_to_machine,
                                                                dclient):
    from drop.cli.cmd_agent import _stop_on_signals

    sent = [deliver_to_machine(f"{n}.txt", n.encode()) for n in "abc"]
    perform, finished = agent.perform, []

    def perform_through_a_signal(c):
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(0.2)  # the handler runs here, in the middle of the write
        finished.append(c.delivery["id"])
        return perform(c)

    agent.perform = perform_through_a_signal
    stop = threading.Event()
    with _stop_on_signals(stop, agent):
        assert agent.run(stop) == 0
    assert finished == [sent[0]["id"]]
    assert _statuses(dclient, sent) == ["delivered", "pending", "pending"]


def _recording_status(monkeypatch, order):
    real = runner.write_status

    def write(path, **fields):
        if "heartbeat_at" in fields:
            order.append("beat")
        real(path, **fields)

    monkeypatch.setattr(runner, "write_status", write)


def test_the_heartbeat_is_written_between_deliveries(agent, deliver_to_machine, monkeypatch):
    agent.clock = _FakeClock()
    deliver_to_machine("a.txt", b"a"); deliver_to_machine("b.txt", b"b")
    order, perform = [], agent.perform

    def slow(c):
        order.append("perform")
        agent.clock.now += 31
        return perform(c)

    agent.perform = slow
    _recording_status(monkeypatch, order)
    assert agent.drain() == 2
    assert order == ["perform", "beat", "perform", "beat"]


def test_a_renewed_claim_writes_the_heartbeat(agent, deliver_to_machine, monkeypatch):
    agent.clock = _FakeClock()
    deliver_to_machine("a.txt", b"a")
    order, perform = [], agent.perform

    def long_write(c):
        for _ in range(3):
            agent.clock.now += 31
            order.append("progress")
            assert agent.api.progress(c, 1) is True
        return perform(c)

    agent.perform = long_write
    _recording_status(monkeypatch, order)
    agent.drain()
    assert order[:6] == ["progress", "beat"] * 3
    assert agent.api.on_renew is not None


def test_the_heartbeat_is_written_around_every_long_backoff(agent_with_dead_transport,
                                                           monkeypatch):
    agent, stop, order = agent_with_dead_transport, threading.Event(), []
    agent.clock = _FakeClock()
    me = agent.api.me

    def ask():
        order.append("me")
        return me()

    def sleep(seconds):
        order.append(seconds)
        agent.clock.now += seconds
        if seconds == 60:
            stop.set()

    monkeypatch.setattr(agent.api, "me", ask)
    agent.sleep = sleep
    _recording_status(monkeypatch, order)
    assert agent.run(stop) == 0
    sleeps = [i for i, step in enumerate(order) if isinstance(step, int)]
    assert all(order[i - 1] == "beat" for i in sleeps)  # never older than the sleep before it
    assert all(order[i + 1] == "beat" for i in sleeps if order[i] >= runner.HEARTBEAT_S
               and i + 1 < len(order))


def _drains_then_stop(agent, n):
    stop, drain, count = threading.Event(), agent.drain, []

    def counted():
        try:
            return drain()
        finally:
            count.append(1)
            if len(count) >= n:
                stop.set()

    agent.drain = counted
    return stop


def test_a_server_lost_during_a_write_is_reported_interrupted_on_the_same_claim(
        agent, deliver_to_machine, dclient):
    d = deliver_to_machine("a.txt", b"a")
    agent.perform_raises = CliError("unreachable", "The Drop server cannot be reached.",
                                    exit_code=4)
    stop = _drains_then_stop(agent, 2)
    assert agent.run(stop) == 0
    got = dclient.get(f"/api/v1/deliveries/{d['id']}").json()
    assert (got["status"], got["error"]["code"], got["attempt"]) == ("failed", "interrupted", 1)
    assert len(agent.performed) == 1 and agent.sleeps == [1]


def test_a_server_lost_before_the_report_completes_it_on_the_same_claim(
        agent, deliver_to_machine, dclient, monkeypatch):
    d = deliver_to_machine("a.txt", b"a")
    complete, calls = agent.api.complete, []

    def lost_once(c, result):
        calls.append(c.claim)
        if len(calls) == 1:
            raise CliError("unreachable", "The Drop server cannot be reached.", exit_code=4)
        return complete(c, result)

    monkeypatch.setattr(agent.api, "complete", lost_once)
    stop = _drains_then_stop(agent, 2)
    assert agent.run(stop) == 0
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["status"] == "delivered"
    assert len(agent.performed) == 1 and len(set(calls)) == 1 == len(calls) - 1


def test_a_kept_claim_that_lapsed_is_dropped_quietly(agent, deliver_to_machine, dclient):
    d = deliver_to_machine("a.txt", b"a")

    def lost_then_cancelled(c):
        agent.performed.append(c)
        assert dclient.post(f"/api/v1/deliveries/{d['id']}/cancel", json={}).status_code == 200
        raise CliError("unreachable", "The Drop server cannot be reached.", exit_code=4)

    agent.perform = lost_then_cancelled
    stop = _drains_then_stop(agent, 2)
    assert agent.run(stop) == 0  # the failure is answered 409 and dropped; the agent goes on
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["status"] == "cancelled"
    assert len(agent.performed) == 1 and agent.sleeps == [1]


def _count_reports(agent, monkeypatch, order):
    report = agent.api.report_state

    def counted(state):
        order.append("state")
        return report(state)

    monkeypatch.setattr(agent.api, "report_state", counted)


def test_the_state_is_reported_again_after_a_failed_connection(agent, monkeypatch):
    agent.clock, order, stop = _FakeClock(), [], threading.Event()
    _count_reports(agent, monkeypatch, order)
    _fake_stream(agent, monkeypatch, [[61], "refuse", [61]])

    def sleep(seconds):
        order.append("sleep")
        if order.count("sleep") == 2:
            stop.set()

    agent.sleep = sleep
    assert agent.run(stop) == 0
    assert order == ["state", "sleep", "state", "sleep"]


def test_the_state_is_not_reported_again_after_a_clean_rollover(agent, monkeypatch):
    agent.clock, order, stop = _FakeClock(), [], threading.Event()
    _count_reports(agent, monkeypatch, order)
    _fake_stream(agent, monkeypatch, [[61], [61], [61]])

    def sleep(seconds):
        order.append("sleep")
        stop.set()

    agent.sleep = sleep
    assert agent.run(stop) == 0
    assert order == ["state", "sleep"]


# --- M5 Task 2: pause, arrival hooks, notifies, web_url -----------------------------------------


class _Hooks:
    """An `AgentHooks` that records what it is given; `raises` is raised from `delivered`."""

    def __init__(self, notifies=True):
        self.notifies = notifies
        self.delivered_calls, self.machines_calls, self.raises = [], [], None

    def delivered(self, c, result):
        self.delivered_calls.append((c.delivery["id"], result))
        if self.raises is not None:
            raise self.raises

    def machines(self, devices):
        self.machines_calls.append(devices)


def _pause_switch(agent, paused=True):
    """`agent.paused` reads `switch["paused"]`; returns the switch."""
    switch = {"paused": paused}
    agent.paused = lambda: switch["paused"]
    return switch


def test_paused_agent_claims_nothing(agent, deliver_to_machine, dclient, monkeypatch):
    d = deliver_to_machine("a.txt", b"a")
    _pause_switch(agent)
    claims = []
    monkeypatch.setattr(agent.api, "claim", lambda delivery_id: claims.append(delivery_id))
    stop = threading.Event()

    def sleep(seconds):
        agent.sleeps.append(seconds)
        if len(agent.sleeps) == 3:
            stop.set()

    agent.sleep = sleep
    assert agent.run(stop) == 0
    assert agent.sleeps == [runner.PAUSE_POLL_S] * 3 and claims == [] and agent.performed == []
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["status"] == "pending"
    # a drain that starts while paused claims nothing either
    assert agent.drain() == 0 and claims == []


def test_pause_closes_stream_at_next_frame(agent, monkeypatch):
    agent.clock = _FakeClock()
    switch = _pause_switch(agent, paused=False)
    read, order = [], []
    ping = SseEvent("ping", "", None)

    @contextlib.contextmanager
    def stream():
        def events():
            for n in range(3):
                read.append(n)
                switch["paused"] = True  # paused while waiting for this frame
                yield ping

        # Closed as `api.stream` closes the response: when the agent leaves the `with`. (The
        # iterator's own `finally` would run only when the last reference to it goes, which a
        # reference cycle in the test client delays until the garbage collector runs.)
        try:
            yield events()
        finally:
            order.append("closed")

    monkeypatch.setattr(agent.api, "stream", stream)
    stop = threading.Event()

    def sleep(seconds):
        agent.sleeps.append(seconds)
        order.append("sleep")
        stop.set()

    agent.sleep = sleep
    assert agent.run(stop) == 0
    assert read == [0] and order == ["closed", "sleep"]  # the stream ended after the one frame
    assert agent.sleeps == [runner.PAUSE_POLL_S]  # no back-off: a pause is not a failure


def test_resume_drains_pending(agent, deliver_to_machine, dclient, stop_after_first_drain):
    d = deliver_to_machine("a.txt", b"a")
    switch = _pause_switch(agent)

    def sleep(seconds):
        agent.sleeps.append(seconds)
        assert _status_of(agent)["paused"] is True
        switch["paused"] = False  # resumed during the wait

    agent.sleep = sleep
    assert agent.run(stop_after_first_drain) == 0
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["status"] == "delivered"
    assert agent.sleeps == [runner.PAUSE_POLL_S] and _status_of(agent)["paused"] is False


def test_status_says_paused(agent):
    _pause_switch(agent)
    stop = threading.Event()
    agent.sleep = lambda seconds: stop.set()
    assert agent.run(stop) == 0
    status = _status_of(agent)
    assert (status["paused"], status["connected"]) == (True, False)


def test_a_pause_while_writing_finishes_the_delivery(agent, deliver_to_machine, dclient):
    sent = [deliver_to_machine(f"{n}.txt", n.encode()) for n in "ab"]
    switch = _pause_switch(agent, paused=False)
    perform = agent.perform

    def perform_then_pause(c):
        switch["paused"] = True  # paused while the first delivery is being written
        return perform(c)

    agent.perform = perform_then_pause
    assert agent.drain() == 1
    assert _statuses(dclient, sent) == ["delivered", "pending"]


def test_delivered_hook_once_per_reported_delivery(agent, deliver_to_machine, dclient,
                                                   monkeypatch):
    hooks = agent.hooks = _Hooks()
    good, refused, lapsed = (deliver_to_machine(f"{n}.txt", n.encode()) for n in "abc")
    perform = agent.perform

    def perform_some(c):
        if c.delivery["id"] == refused["id"]:
            raise WriteRefused("denied", "x")
        return perform(c)

    complete = agent.api.complete
    monkeypatch.setattr(agent.api, "complete", lambda c, result: (
        False if c.delivery["id"] == lapsed["id"] else complete(c, result)))
    agent.perform = perform_some
    assert agent.drain() == 3
    assert [i for i, _ in hooks.delivered_calls] == [good["id"]]
    assert hooks.delivered_calls[0][1].placed == ["a.txt"]


def test_hook_error_keeps_receipt_delivered(agent, deliver_to_machine, dclient, caplog):
    caplog.set_level(logging.INFO)
    hooks = agent.hooks = _Hooks()
    hooks.raises = RuntimeError("secret-name.txt")
    d = deliver_to_machine("a.txt", b"a")
    assert agent.drain() == 1
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["status"] == "delivered"
    assert agent.journal.lookup(d["id"], 1).state == "reported"
    assert "RuntimeError" in caplog.text and "secret-name" not in caplog.text


def test_a_hook_error_that_goes_up_is_raised_after_the_receipt(agent, deliver_to_machine,
                                                              dclient):
    hooks = agent.hooks = _Hooks()
    hooks.raises = CliError("unreachable", "The Drop server cannot be reached.", exit_code=4)
    d = deliver_to_machine("a.txt", b"a")
    with pytest.raises(CliError):
        agent.drain()
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["status"] == "delivered"


def test_a_hook_error_that_goes_up_leaves_no_claim_to_settle(agent, deliver_to_machine, dclient,
                                                             monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    hooks = agent.hooks = _Hooks()
    hooks.raises = CliError("unreachable", "The Drop server cannot be reached.", exit_code=4)
    completes = []
    complete = agent.api.complete
    monkeypatch.setattr(agent.api, "complete",
                        lambda c, result: completes.append(c.claim) or complete(c, result))
    deliver_to_machine("a.txt", b"a")
    with pytest.raises(CliError):
        agent.drain()
    hooks.raises = None
    assert agent._kept == [] and agent.drain() == 0
    assert len(completes) == 1 and "not reported" not in caplog.text


def test_a_hook_error_that_goes_up_while_settling_drops_the_kept_claim(agent, deliver_to_machine,
                                                                       dclient, monkeypatch,
                                                                       caplog):
    caplog.set_level(logging.INFO)
    d = deliver_to_machine("a.txt", b"a")
    agent.perform_raises = CliError("unreachable", "The Drop server cannot be reached.",
                                    exit_code=4)
    with pytest.raises(CliError):
        agent.drain()  # the write is cut short: the claim is kept
    assert len(agent._kept) == 1
    agent.perform_raises = None
    agent.journal.written(d["id"], 1, DeliveryResult("/x/a.txt", ["a.txt"], []))
    hooks = agent.hooks = _Hooks()
    hooks.raises = CliError("unreachable", "The Drop server cannot be reached.", exit_code=4)
    with pytest.raises(CliError):
        agent.drain()  # settled: delivered, then the hook's error goes up
    assert dclient.get(f"/api/v1/deliveries/{d['id']}").json()["status"] == "delivered"
    hooks.raises = None
    assert agent._kept == [] and agent.drain() == 0 and "not reported" not in caplog.text


def _recording_reports(agent, monkeypatch, order):
    def report(state):
        order.append(("state", state))
        return []

    monkeypatch.setattr(agent.api, "report_state", report)


@pytest.mark.parametrize("hooks,version,sent", [
    (_Hooks(notifies=True), "0.6.0", True), (_Hooks(notifies=True), "0.5.0", False),
    (_Hooks(notifies=True), "1.0.0", True), (_Hooks(notifies=False), "0.6.0", False),
    (None, "0.6.0", False)])
def test_notifies_sent_only_with_hooks_and_server_0_6(agent, monkeypatch,
                                                      stop_after_first_drain, hooks, version,
                                                      sent):
    agent.hooks, order = hooks, []
    monkeypatch.setattr(agent.api, "me", lambda: {"server": {"version": version}})
    _recording_reports(agent, monkeypatch, order)
    assert agent.run(stop_after_first_drain) == 0
    (_, state), = order
    assert ("notifies" in state) is sent and state.get("notifies", True) is True


def test_build_state_says_notifies_only_when_true():
    state, _ = runner.build_state(_policy_with([]), "startup")
    assert "notifies" not in state
    state, _ = runner.build_state(_policy_with([]), "startup", notifies=False)
    assert "notifies" not in state
    state, _ = runner.build_state(_policy_with([]), "startup", notifies=True)
    assert state["notifies"] is True


def test_machines_hook_gets_devices_after_state_report(agent, monkeypatch,
                                                       stop_after_first_drain):
    hooks, order = _Hooks(), []
    agent.hooks = hooks
    _recording_reports(agent, monkeypatch, order)
    machines = hooks.machines
    monkeypatch.setattr(hooks, "machines", lambda devices: order.append(("machines", devices))
                        or machines(devices))
    assert agent.run(stop_after_first_drain) == 0
    assert [kind for kind, _ in order] == ["state", "machines"]
    assert "lark-dev" in [d["name"] for d in hooks.machines_calls[0]]


def test_machines_hook_refreshes_at_most_every_machines_s(agent, monkeypatch):
    agent.clock = _FakeClock()
    hooks = agent.hooks = _Hooks()
    ping = SseEvent("ping", "", None)
    _fake_stream(agent, monkeypatch, [[ping, 100, ping, runner.MACHINES_S, ping, 10, ping]])
    stop = threading.Event()
    agent.sleep = lambda seconds: stop.set()
    assert agent.run(stop) == 0
    assert len(hooks.machines_calls) == 2  # after the report; once more 300 s later


def test_machines_hook_errors_are_logged_by_type(agent, monkeypatch, stop_after_first_drain,
                                                 caplog):
    caplog.set_level(logging.INFO)
    hooks = agent.hooks = _Hooks()

    def broken(devices):
        raise ValueError("secret-machine")

    hooks.machines = broken
    assert agent.run(stop_after_first_drain) == 0
    assert "ValueError" in caplog.text and "secret-machine" not in caplog.text


@pytest.mark.parametrize("url,recorded", [
    ("https://drop.example.com", "https://drop.example.com"),
    ("http://127.0.0.1:8760", "http://127.0.0.1:8760"),
    ("https://drop.example.com/", "https://drop.example.com"),
    ("https://[::1]:8760", "https://[::1]:8760"),
    ("javascript:x", None), ("https://h/p", None), ("https://h\x1b", None),
    ("https://h\x1b[31m", None), ("file:///etc/passwd", None), ("https://u@h", None),
    ("https://h:99999999", None), ("ftp://h", None), ("https://", None), (" https://h", None),
    ("https://h?q", None), ("https://h#f", None), ("https://" + "h" * 200, None),
    (None, None), (42, None)])
def test_web_url_recorded_only_when_http_origin(agent, monkeypatch, caplog, url, recorded):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(agent.api, "me", lambda: {"server": {"version": "0.6.0",
                                                             "web_url": url}})
    agent._check_server()
    assert _status_of(agent)["web_url"] == recorded
    assert "drop.example.com" not in caplog.text and "127.0.0.1" not in caplog.text


def test_agent_api_devices(agent):
    devices = agent.api.devices()
    assert "lark-dev" in [d["name"] for d in devices]


@pytest.mark.parametrize("body", [{}, {"devices": None}, {"devices": {}}, {"devices": [1]},
                                  {"devices": [{"id": "x"}, "y"]}, [], "x"])
def test_agent_api_devices_refuses_other_shapes(body):
    def answer(request):
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(answer)) as http:
        api = AgentApi(ApiClient("http://127.0.0.1:8761", "token", http=http))
        with pytest.raises(CliError) as caught:
            api.devices()
    assert caught.value.code == "bad_response"


def test_notifies_follows_server_version_across_reconnect(agent, monkeypatch):
    agent.clock, agent.hooks = _FakeClock(), _Hooks()
    versions, reports, stop = ["0.6.0", "0.5.0", "0.6.0"], [], threading.Event()
    answered = []

    def me():
        answered.append(versions[min(len(answered), len(versions) - 1)])
        return {"server": {"version": answered[-1]}}

    def report(state):
        reports.append((answered[-1], "notifies" in state))
        return []

    monkeypatch.setattr(agent.api, "me", me)
    monkeypatch.setattr(agent.api, "report_state", report)
    _fake_stream(agent, monkeypatch, [[], [], []])  # each ends at once: a reconnect

    def sleep(seconds):
        agent.sleeps.append(seconds)
        if len(agent.sleeps) == 3:
            stop.set()

    agent.sleep = sleep
    assert agent.run(stop) == 0
    assert reports == [("0.6.0", True), ("0.5.0", False), ("0.6.0", True)]


@pytest.mark.parametrize("first", ["unreachable", "bad_token", "0.2.0"])
def test_paused_start_checks_the_server_for_web_url(agent, monkeypatch, first):
    agent.clock = _FakeClock()
    _pause_switch(agent)
    calls, stop = [], threading.Event()

    def me():
        calls.append("me")
        if len(calls) == 1 and first == "unreachable":
            raise CliError("unreachable", "The Drop server cannot be reached.", exit_code=4)
        if len(calls) == 1 and first == "bad_token":
            raise CliError("bad_token", "The token is not valid.", exit_code=3)
        version = first if len(calls) == 1 else "0.6.0"
        return {"server": {"version": version, "web_url": "https://drop.example.com"}}

    monkeypatch.setattr(agent.api, "me", me)
    for name in ("claim", "report_state", "pending", "stream", "devices"):
        monkeypatch.setattr(agent.api, name, lambda *a, _n=name: calls.append(_n))

    def sleep(seconds):
        agent.sleeps.append(seconds)
        agent.clock.now += 200
        if len(agent.sleeps) == 5:
            stop.set()

    agent.sleep = sleep
    assert agent.run(stop) == 0  # a failure while paused stops nothing
    # tried at once, again 300 s later (the first failed), then not again: web_url is known
    assert calls == ["me", "me"]
    status = _status_of(agent)
    assert (status["web_url"], status["paused"], status["last_error"]) == (
        "https://drop.example.com", True, None)


def test_paused_start_with_web_url_known_checks_once(agent, monkeypatch):
    agent.clock = _FakeClock()
    _pause_switch(agent)
    calls, stop = [], threading.Event()
    monkeypatch.setattr(agent.api, "me", lambda: calls.append("me") or {
        "server": {"version": "0.6.0", "web_url": "https://drop.example.com"}})

    def sleep(seconds):
        agent.clock.now += 400
        agent.sleeps.append(seconds)
        if len(agent.sleeps) == 3:
            stop.set()

    agent.sleep = sleep
    assert agent.run(stop) == 0 and calls == ["me"]
