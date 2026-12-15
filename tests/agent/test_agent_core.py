import contextlib
import json
import logging
import threading
import time
from pathlib import Path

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
    numbers (seconds the fake clock moves on). Past the last plan, the stream refuses to connect,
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


def test_agent_run_refuses_a_second_agent(agent_cli, enrolled_cli, policy_files, agent_environ):
    from drop.agent.lock import AgentLock

    held = AgentLock(agent_files(Path(agent_environ["DROP_CONFIG_DIR"])).lock)
    assert held.acquire()
    try:
        r = agent_cli("agent", "run", "--json")
    finally:
        held.release()
    assert (r.code, r.out["error"]["code"]) == (5, "already_running")
    assert "drop agent service status" in r.out["error"]["hint"]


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
