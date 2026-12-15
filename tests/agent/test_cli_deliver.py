"""`drop send --to`, `drop text --to`, `drop deliver`, `drop status` and `drop machines` (Task 8).

Waits never take real seconds: `fake_wait` replaces the wait's clock and sleep.
"""

import functools
import time

import pytest

from drop.cli import dest
from drop.cli.cmd_basic import match_device
from drop.cli.dest import outcome, receipt_text, refused, resolve_destination, summary, wait_for
from drop.cli.errors import CliError

DEVICES = [{"id": "01JA", "name": "thinkpad", "kind": "machine", "aliases": [], "platform": "win32", "online": False,
            "agent": {"roots": [{"alias": "inbox", "path": "C:\\Users\\o\\Downloads\\Drop", "configured": "~/Downloads/Drop"},
                                {"alias": "downloads", "path": "C:\\Users\\o\\Downloads", "configured": "~/Downloads"}],
                      "home": "C:\\Users\\o", "platform": "win32"}},
           {"id": "01JB", "name": "lark-server", "kind": "machine", "aliases": ["bg-pc"], "platform": "linux",
            "online": True, "agent": None}]


@pytest.mark.parametrize("text,is_text,want", [
    ("thinkpad", False, ("folder", "inbox", "")), ("thinkpad", True, ("notify", None, "")),
    ("THINKPAD:downloads/receipts", False, ("folder", "downloads", "receipts")),
    ("thinkpad:notify", False, ("notify", None, "")),
    ("thinkpad:~/Downloads/receipts/2026", False, ("folder", "downloads", "receipts/2026")),
    ("thinkpad:~/downloads/drop", False, ("folder", "inbox", "")),
    (r"thinkpad:C:\Users\o\Downloads\x", False, ("folder", "downloads", "x")),
    ("bg-pc:inbox", False, ("folder", "inbox", "")),
])
def test_resolve_destination(text, is_text, want):
    t = resolve_destination(text, DEVICES, is_text=is_text)
    assert (t.mode, t.root, t.sub) == want


@pytest.mark.parametrize("text,code,exit_code,hint", [
    ("nosuch", "unknown_device", 2, "lark-server, thinkpad"), ("thinkpad:music", "unknown_root", 5, "inbox (~/Downloads/Drop)"),
    ("thinkpad:~/Pictures", "unknown_root", 5, "downloads (~/Downloads)"),
    ("lark-server:~/x", "unknown_root", 5, "has not reported its folders yet"),
    ("thinkpad:inbox/../x", "bad_sub", 5, "Use plain folder names joined by /"),
    # Fix round 1: a path form climbing out of its root, and empty parts.
    ("thinkpad:~/Downloads/../x", "bad_sub", 5, "no .., drive letters"),
    (":inbox", "unknown_device", 2, "Machines: lark-server, thinkpad."),
    ("thinkpad:", "unknown_root", 5, "thinkpad accepts: inbox (~/Downloads/Drop)"),
    ("thinkpad:inbox//x", "bad_sub", 5, "Use plain folder names joined by /")])
def test_destination_errors(text, code, exit_code, hint):
    with pytest.raises(CliError) as e:
        resolve_destination(text, DEVICES, is_text=False)
    assert (e.value.code, e.value.exit_code) == (code, exit_code)
    assert hint and hint in e.value.hint


def test_an_ambiguous_machine_is_a_usage_error():
    two = [dict(DEVICES[0], aliases=["box"]), dict(DEVICES[1], aliases=["BOX"])]
    with pytest.raises(CliError) as e:
        resolve_destination("Box", two, is_text=False)
    assert (e.value.code, e.value.exit_code) == ("ambiguous_device", 1) and "thinkpad" in e.value.message


# --- which machine `--to` names -------------------------------------------------------------------

def _machine(name, ident, aliases=(), **extra):
    return {"id": ident, "name": name, "kind": "machine", "aliases": list(aliases),
            "platform": "linux", "online": False, "agent": None, **extra}


THINKPAD, LARK = _machine("thinkpad", "01JA"), _machine("lark-server", "01JB", ["bg-pc"])


@pytest.mark.parametrize("devices,value,want", [
    ([THINKPAD, LARK], "thinkpad", "01JA"),
    ([THINKPAD, LARK], "ThinkPad", "01JA"),  # names ignore ASCII case
    ([THINKPAD, LARK], "01ja", "01JA"),  # an id
    ([THINKPAD, LARK], "BG-PC", "01JB"),  # one machine's alias
    # One machine's name and another's alias: the name wins, in any case.
    ([THINKPAD, _machine("mf-pc", "01JC", ["thinkpad"])], "thinkpad", "01JA"),
    ([_machine("mf-pc", "01JC", ["thinkpad"]), THINKPAD], "THINKPAD", "01JA"),
    # A revoked machine of that name is no candidate; the live alias is.
    ([_machine("thinkpad", "01JD", revoked_at="2026-12-14T10:00:00Z"),
      _machine("mf-pc", "01JC", ["thinkpad"])], "thinkpad", "01JC"),
])
def test_to_matches_a_live_machine_by_name_then_alias(devices, value, want):
    assert resolve_destination(value, devices, is_text=False).device["id"] == want


@pytest.mark.parametrize("devices,value,code,exit_code", [
    ([THINKPAD, LARK], "nosuch", "unknown_device", 2),
    ([THINKPAD, _machine("mf-pc", "01JC", ["box"]), _machine("lark-dev", "01JE", ["box"])], "box",
     "ambiguous_device", 1),  # an alias of two machines
    ([_machine("thinkpad", "01JD", revoked_at="2026-12-14T10:00:00Z"), LARK], "thinkpad",
     "unknown_device", 2),  # revoked: not a candidate
    ([{"id": "01JF", "name": "pixel", "kind": "phone", "aliases": [], "platform": "android",
       "online": None, "agent": None}, THINKPAD], "pixel", "unknown_device", 2),  # not a machine
    ([THINKPAD, LARK], "thin\u212apad", "unknown_device", 2),  # Kelvin sign: not ASCII case
])
def test_to_refuses_an_unknown_or_ambiguous_machine(devices, value, code, exit_code):
    with pytest.raises(CliError) as e:
        resolve_destination(value, devices, is_text=False)
    assert (e.value.code, e.value.exit_code) == (code, exit_code)
    if code == "unknown_device":
        live = sorted(d["name"] for d in devices
                      if d["kind"] == "machine" and not d.get("revoked_at"))
        assert e.value.hint == f"Machines: {', '.join(live)}."
    else:
        assert "--to" in e.value.hint


def test_from_never_matches_an_alias():
    with pytest.raises(CliError) as e:
        match_device([THINKPAD, LARK], "bg-pc")
    assert (e.value.code, e.value.exit_code) == ("unknown_device", 2)
    assert match_device([THINKPAD, LARK], "bg-pc", aliases=True)["id"] == "01JB"


@pytest.mark.parametrize("text,is_text,want", [
    ("lark-server:downloads/x/", False, ("folder", "downloads", "x")),
    ("thinkpad:inbox", True, ("folder", "inbox", "")),  # a text into a folder, when named
    ("thinkpad:~/Downloads", False, ("folder", "downloads", "")),
    ("thinkpad:c:/users/o/downloads/drop/a b", False, ("folder", "inbox", "a b")),
    ("lark-server:notify", True, ("notify", None, "")),
])
def test_more_destinations(text, is_text, want):
    t = resolve_destination(text, DEVICES, is_text=is_text)
    assert (t.mode, t.root, t.sub) == want


def test_a_posix_machine_matches_paths_by_case_and_segment():
    box = _machine("box", "01JG", agent={"home": "/home/o", "platform": "linux", "roots": [
        {"alias": "inbox", "path": "/home/o/Drop", "configured": "~/Drop"},
        {"alias": "code", "path": "/home/o/code", "configured": "~/code"}]})
    assert resolve_destination("box:/home/o/code/x", [box], is_text=False).sub == "x"
    assert resolve_destination("box:~/Drop", [box], is_text=False).root == "inbox"
    for wrong in ("box:~/drop", "box:/home/o/codex", "box:~/code\\x"):
        with pytest.raises(CliError) as e:
            resolve_destination(wrong, [box], is_text=False)
        assert e.value.code in ("unknown_root", "bad_sub") and e.value.exit_code == 5


def test_target_body_is_the_c2_destination():
    t = resolve_destination("thinkpad:downloads/r", DEVICES, is_text=False)
    assert t.body() == {"to": "01JA", "mode": "folder", "root": "downloads", "sub": "r"}
    n = resolve_destination("thinkpad", DEVICES, is_text=True)
    assert n.body() == {"to": "01JA", "mode": "notify", "root": None, "sub": ""}


def test_a_machine_that_reported_no_roots_accepts_none():
    bare = _machine("bare", "01JH", agent={"home": "/h", "platform": "linux", "roots": []})
    with pytest.raises(CliError) as e:
        resolve_destination("bare:inbox", [bare], is_text=False)
    assert (e.value.code, e.value.exit_code) == ("unknown_root", 5)
    assert "no folder" in e.value.hint


# --- receipt wording (C9), the same table as web/src/api/deliveries.test.ts ------------------------

def _d(**over):
    d = {"id": "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F", "item_id": "01JF8Z3Q4X5Y6Z7A8B9C0ITEM",
         "target": {"id": "01JF0000000000000000THINKP", "name": "thinkpad", "kind": "machine"},
         "mode": "folder", "root": "inbox", "sub": "", "status": "pending", "attempt": 1,
         "result": None, "error": None}
    return {**d, **over}


def _res(placed):
    return {"path": "/home/o/Drop", "placed": placed, "renames": []}


MFPC = {"id": "01JF00000000000000000MFPC0", "name": "mf-pc", "kind": "machine"}
DENIED = {"code": "denied",
          "message": "Drop never writes there: a protected folder, or a file tools load on their own."}


@pytest.mark.parametrize("delivery,online,text", [
    (_d(status="pending"), True, "Sending to thinkpad:inbox…"),
    (_d(status="pending"), None, "Sending to thinkpad:inbox…"),
    (_d(status="claimed"), False, "Sending to thinkpad:inbox…"),
    (_d(status="pending", root="downloads"), False, "Queued for thinkpad:downloads — thinkpad is offline"),
    (_d(status="delivered", result=_res(["build-output"])), True, "Delivered to thinkpad:inbox/build-output"),
    (_d(status="delivered", sub="receipts", result=_res(["receipts/a", "receipts/b", "receipts/c"])), True,
     "Delivered to thinkpad:inbox/receipts (3 items)"),
    (_d(status="delivered", sub="receipts", result=_res(["receipts/build-output"])), True,
     "Delivered to thinkpad:inbox/receipts/build-output"),
    (_d(status="delivered", sub="receipts", result=_res([])), True, "Delivered to thinkpad:inbox/receipts"),
    (_d(status="delivered", result=None), True, "Delivered to thinkpad:inbox"),
    (_d(status="delivered", mode="notify", root=None, target=MFPC), True, "Shown on mf-pc with a notification"),
    (_d(status="failed", error=DENIED), True,
     "Failed on thinkpad:inbox — Drop never writes there: a protected folder, or a file tools load on their own."),
    (_d(status="failed", error=None), True, "Failed on thinkpad:inbox"),
    (_d(status="cancelled", error={"code": "cancelled", "message": "x"}), True, "Cancelled — not sent to thinkpad:inbox"),
    (_d(status="expired"), False, "Expired before thinkpad came online"),
    (_d(status="pending", mode="notify", root=None), False, "Queued for thinkpad — thinkpad is offline"),
])
def test_receipt_text_is_c9(delivery, online, text):
    assert receipt_text(delivery, online) == text


@pytest.mark.parametrize("status,online,word", [
    ("pending", True, "pending"), ("pending", None, "pending"), ("pending", False, "queued"),
    ("claimed", True, "claimed"), ("claimed", None, "claimed"), ("claimed", False, "claimed"),
    ("delivered", False, "delivered"), ("failed", False, "failed"),
    ("cancelled", False, "cancelled"), ("expired", False, "expired"),
])
def test_the_json_word_is_queued_only_while_pending_and_offline(status, online, word):
    d = _d(status=status, result=_res(["a"]) if status == "delivered" else None)
    assert summary(d, online)["status"] == word
    # One decision for both: the human sentence says "Queued" exactly when the word does, and a
    # claimed delivery reads "Sending to …" whatever the presence (C9, as the web app).
    assert receipt_text(d, online).startswith("Queued for ") == (word == "queued")
    if status == "claimed":
        assert receipt_text(d, online) == "Sending to thinkpad:inbox…"


# --- waiting -------------------------------------------------------------------------------------

class ScriptedApi:
    """Answers `GET /api/v1/deliveries/{id}` from a script: each id's statuses in turn, the last
    repeated."""

    def __init__(self, script):
        self.script = {k: list(v) for k, v in script.items()}
        self.gets = []

    def get_json(self, path, params=None):
        delivery_id = path.rsplit("/", 1)[1]
        self.gets.append(delivery_id)
        statuses = self.script[delivery_id]
        status = statuses.pop(0) if len(statuses) > 1 else statuses[0]
        return _d(id=delivery_id, status=status)


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.mark.parametrize("final", ["delivered", "failed", "cancelled", "expired"])
def test_wait_ends_on_each_final_status(final):
    api, clock = ScriptedApi({"A": ["pending", "claimed", final]}), FakeClock()
    got = wait_for(api, ["A"], timeout_s=30, sleep=clock.sleep, clock=clock)
    assert [d["status"] for d in got] == [final]
    assert clock.sleeps == [1, 1] and api.gets == ["A", "A", "A"]


def test_wait_polls_once_a_second_until_the_timeout_and_never_refetches_a_final_one():
    api, clock = ScriptedApi({"A": ["delivered"], "B": ["pending"]}), FakeClock()
    got = wait_for(api, ["A", "B"], timeout_s=3, sleep=clock.sleep, clock=clock)
    assert [d["status"] for d in got] == ["delivered", "pending"]
    assert clock.sleeps == [1, 1, 1] and api.gets == ["A", "B", "B", "B", "B"]


def test_wait_with_no_time_reads_once_and_never_sleeps():
    api, clock = ScriptedApi({"A": ["pending"]}), FakeClock()
    assert wait_for(api, ["A"], timeout_s=0, sleep=clock.sleep, clock=clock)[0]["status"] == "pending"
    assert clock.sleeps == [] and api.gets == ["A"]


def test_wait_never_sleeps_past_the_timeout():
    api, clock = ScriptedApi({"A": ["pending"]}), FakeClock()
    wait_for(api, ["A"], timeout_s=1.5, sleep=clock.sleep, clock=clock)
    assert clock.sleeps == [1, 0.5]


def test_ctrl_c_ends_the_wait():
    def interrupt(_):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        wait_for(ScriptedApi({"A": ["pending"]}), ["A"], timeout_s=30, sleep=interrupt,
                 clock=FakeClock())


@pytest.mark.parametrize("statuses,online,want", [
    (["delivered", "delivered"], False, (0, None)),
    (["delivered", "failed"], True, (5, "delivery_failed")),
    (["cancelled"], True, (5, "delivery_failed")),
    (["expired"], False, (5, "delivery_failed")),
    (["pending", "failed"], False, (5, "delivery_failed")),  # a failure outranks a queue
    (["pending"], False, (0, None)),  # queued: the machine is offline
    (["claimed"], False, (0, None)),
    (["pending"], True, (6, "timed_out")),
    (["pending"], None, (6, "timed_out")),
    (["delivered", "claimed"], True, (6, "timed_out")),
])
def test_outcome_rule(statuses, online, want):
    got = [_d(id=f"01JF8Z3Q4X5Y6Z7A8B9C0D1E2{i}", status=s,
              error={"code": "denied", "message": "m"} if s == "failed" else None)
           for i, s in enumerate(statuses)]
    error = outcome(got, {"01JF0000000000000000THINKP": online})
    assert ((error.exit_code, error.code) if error else (0, None)) == want
    if error is not None and error.code == "delivery_failed":
        # The agent's error code, else the status, is in the hint.
        failed = next(d for d in got if d["status"] in ("failed", "cancelled", "expired"))
        code = failed["error"]["code"] if failed["error"] else failed["status"]
        assert f"code is {code};" in error.hint
    if error is not None and error.code == "timed_out":
        assert error.hint.startswith("drop status ") and error.hint.endswith(" --json")


# --- through the CLI ------------------------------------------------------------------------------

@pytest.fixture
def fake_wait(monkeypatch):
    """The wait's clock and sleep, faked: a sleep moves the clock on at once (and yields 10 ms of
    real time to a thread that is delivering). `on_sleep` runs before each sleep."""
    clock = FakeClock()
    clock.on_sleep = None
    sleep = clock.sleep

    def fake_sleep(seconds):
        if clock.on_sleep is not None:
            clock.on_sleep()
        sleep(seconds)
        time.sleep(0.01)

    clock.sleep = fake_sleep
    monkeypatch.setattr(dest, "wait_for", functools.partial(dest.wait_for, sleep=fake_sleep,
                                                            clock=clock))
    return clock


def _items(mclient):
    return mclient.get("/api/v1/items").json()["items"]


def test_send_to_an_offline_machine_reports_queued(enrolled_cli, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "lark-dev:inbox", "--timeout", "0", "--json")
    assert r.code == 0 and r.out["deliveries"][0]["status"] == "queued"
    assert r.out["deliveries"][0]["destination"] == "lark-dev:inbox"


def test_send_to_returns_the_m1_object_and_the_receipts(enrolled_cli, mclient, fake_wait, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "LARK-DEV:downloads/r", "--json")
    assert r.code == 0, r
    assert {"items", "skipped", "uploaded_bytes", "reused_bytes", "deliveries"} <= set(r.out)
    (d,) = r.out["deliveries"]
    assert set(d) == {"id", "target", "destination", "status", "path", "renames", "error"}
    assert (d["destination"], d["status"], d["path"], d["renames"], d["error"]) == \
        ("lark-dev:downloads/r", "queued", None, [], None)
    assert d["target"]["name"] == "lark-dev"
    item = mclient.get(f"/api/v1/items/{r.out['items'][0]['id']}").json()
    assert [x["id"] for x in item["deliveries"]] == [d["id"]]
    assert item["deliveries"][0]["requested_via"] == "cli"
    assert fake_wait.sleeps == [1] * 30  # it waited the 30 s default, a second at a time


def test_send_to_waits_on_every_item(enrolled_cli, mclient, fake_wait, tmp_path):
    for name in ("a", "b"):  # two folders: two items
        (tmp_path / name).mkdir()
        (tmp_path / name / "x.txt").write_text(name)
    r = enrolled_cli("send", str(tmp_path / "a"), str(tmp_path / "b"), "--to", "lark-dev",
                     "--timeout", "2", "--json")
    assert r.code == 0 and len(r.out["items"]) == 2
    assert [d["status"] for d in r.out["deliveries"]] == ["queued", "queued"]
    assert len({d["id"] for d in r.out["deliveries"]}) == 2 and fake_wait.sleeps == [1, 1]


def test_send_waits_for_the_receipt(enrolled_cli, agent_thread, policy_files, fake_wait, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "lark-dev", "--timeout", "600", "--json")
    assert r.code == 0, r
    (d,) = r.out["deliveries"]
    assert d["status"] == "delivered" and d["destination"] == "lark-dev:inbox"
    assert d["path"] == str(policy_files.inbox / "a.txt")
    assert (policy_files.inbox / "a.txt").read_text() == "a"
    human = enrolled_cli("status", d["id"]).out
    assert human == "Delivered to lark-dev:inbox/a.txt\n"


def test_send_human_output_has_the_receipt_line(enrolled_cli, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "lark-dev", "--no-wait")
    assert r.code == 0
    assert r.out.splitlines()[-1] == "Queued for lark-dev:inbox — lark-dev is offline"


def test_timed_out_while_online_is_exit_6(enrolled_cli, hold_presence, fake_wait, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "lark-dev", "--timeout", "1", "--json")
    assert r.code == 6 and r.out["ok"] is False and r.out["error"]["code"] == "timed_out"
    d = r.out["deliveries"][0]
    assert r.out["error"]["hint"] == f"drop status {d['id']} --json"
    assert d["status"] == "pending" and fake_wait.sleeps == [1]  # open, and the machine online


def test_failed_delivery_is_exit_5(enrolled_cli, agent_thread_refusing, fake_wait, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "lark-dev", "--timeout", "600", "--json")
    assert r.code == 5 and r.out["error"]["code"] == "delivery_failed"
    assert "denied" in r.out["error"]["hint"]
    d = r.out["deliveries"][0]
    assert d["status"] == "failed" and d["error"]["code"] == "denied" and d["path"] is None


def test_a_cancelled_delivery_ends_the_wait_with_exit_5(enrolled_cli, mclient, fake_wait, tmp_path):
    def cancel():
        for item in _items(mclient):
            for d in item["deliveries"]:
                if d["status"] == "pending":
                    assert mclient.post(f"/api/v1/deliveries/{d['id']}/cancel", json={}).status_code == 200

    fake_wait.on_sleep = cancel
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "lark-dev", "--json")
    assert r.code == 5 and r.out["error"]["code"] == "delivery_failed"
    assert r.out["deliveries"][0]["status"] == "cancelled" and len(fake_wait.sleeps) == 1


def test_ctrl_c_while_waiting_is_exit_130_and_names_the_delivery(enrolled_cli, fake_wait, tmp_path):
    def interrupt():
        raise KeyboardInterrupt

    fake_wait.on_sleep = interrupt
    for name in ("a", "b"):  # two items, two deliveries
        (tmp_path / name).mkdir()
        (tmp_path / name / "x.txt").write_text(name)
    r = enrolled_cli("send", str(tmp_path / "a"), str(tmp_path / "b"), "--to", "lark-dev", "--json")
    assert r.code == 130 and r.out["ok"] is False and r.out["error"]["code"] == "interrupted"
    ids = [d["id"] for d in r.out["deliveries"]]
    assert len(ids) == 2 and len(r.out["items"]) == 2
    assert all(f"drop status {i} --json" in r.out["error"]["hint"] for i in ids)
    human = enrolled_cli("send", str(tmp_path / "a"), "--to", "lark-dev")
    assert human.code == 130 and "drop status " in human.out


def test_the_ctrl_c_hint_names_a_few_deliveries_and_counts_the_rest():
    ids = [f"01JF8Z3Q4X5Y6Z7A8B9C0D1E2{i}" for i in range(5)]
    hint = dest.status_hint(ids)
    assert all(f"drop status {i} --json" in hint for i in ids[:3])
    assert ids[3] not in hint and hint.endswith("and 2 more.")
    assert dest.status_hint(ids[:1]) == f"drop status {ids[0]} --json"


def test_no_wait_returns_at_once(enrolled_cli, hold_presence, fake_wait, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "lark-dev", "--no-wait", "--json")
    # Online: the server's own word.
    assert r.code == 0 and r.out["deliveries"][0]["status"] == "pending" and fake_wait.sleeps == []


def test_no_wait_to_an_offline_machine_is_queued(enrolled_cli, fake_wait, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "lark-dev", "--no-wait", "--json")
    assert r.code == 0 and r.out["deliveries"][0]["status"] == "queued" and fake_wait.sleeps == []


def _claim_on_first_sleep(fake_wait, mclient):
    def claim():
        if fake_wait.sleeps:
            return
        for item in _items(mclient):
            for d in item["deliveries"]:
                if d["status"] == "pending":
                    r = mclient.post(f"/api/v1/deliveries/{d['id']}/claim", json={})
                    assert r.status_code == 200, r.text

    fake_wait.on_sleep = claim


def test_claimed_while_offline_is_claimed_and_exit_0(enrolled_cli, mclient, fake_wait, tmp_path):
    _claim_on_first_sleep(fake_wait, mclient)
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "lark-dev", "--timeout", "2", "--json")
    assert r.code == 0 and r.out["ok"] is True  # open, the machine offline: not a time-out
    assert r.out["deliveries"][0]["status"] == "claimed"
    fake_wait.sleeps.clear()
    (tmp_path / "b.txt").write_text("b")
    human = enrolled_cli("send", str(tmp_path / "b.txt"), "--to", "lark-dev", "--timeout", "2")
    assert human.code == 0 and human.out.splitlines()[-1] == "Sending to lark-dev:inbox…"


def test_claimed_while_online_times_out_as_claimed(enrolled_cli, mclient, hold_presence,
                                                   fake_wait, tmp_path):
    _claim_on_first_sleep(fake_wait, mclient)
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "lark-dev", "--timeout", "2", "--json")
    assert (r.code, r.out["error"]["code"]) == (6, "timed_out")
    assert r.out["deliveries"][0]["status"] == "claimed"


@pytest.mark.parametrize("claimed,online,word", [
    (False, False, "queued"), (False, True, "pending"), (True, False, "claimed"),
    (True, True, "claimed")])
def test_status_reports_the_word_by_presence(enrolled_cli, mclient, app, lark_dev_id, claimed,
                                             online, word):
    assert mclient.post("/api/v1/items", json={"kind": "text", "text": "a"}).status_code == 201
    out = enrolled_cli("deliver", "latest", "--to", "lark-dev:inbox", "--no-wait", "--json").out
    if claimed:
        delivery_id = out["deliveries"][0]["id"]
        assert mclient.post(f"/api/v1/deliveries/{delivery_id}/claim", json={}).status_code == 200
    ticket = app.state.presence.join(lark_dev_id) if online else None
    try:
        r = enrolled_cli("status", "latest", "--json")
        human = enrolled_cli("status", "latest").out
    finally:
        if ticket is not None:
            app.state.presence.leave(ticket)
    assert r.code == 0 and r.out["deliveries"][0]["status"] == word
    assert human == ("Queued for lark-dev:inbox — lark-dev is offline\n" if word == "queued"
                     else "Sending to lark-dev:inbox…\n")


@pytest.mark.parametrize("argv", [
    ["send", "a.txt", "--no-wait", "--json"], ["send", "a.txt", "--timeout", "3", "--json"],
    ["send", "a.txt", "--to", "lark-dev", "--no-wait", "--timeout", "3", "--json"],
    ["send", "a.txt", "--to", "lark-dev", "--timeout", "-1", "--json"],
    ["send", "a.txt", "--to", "lark-dev", "--timeout", "nan", "--json"],
    ["text", "hi", "--no-wait", "--json"], ["deliver", "latest", "--json"]])
def test_wait_flags_need_to_and_a_sane_timeout(enrolled_cli, mclient, tmp_path, monkeypatch, argv):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli(*argv)
    assert (r.code, r.out["error"]["code"]) == (1, "usage")
    assert _items(mclient) == []


def test_a_bad_to_sends_nothing(enrolled_cli, mclient, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "nosuch", "--json")
    assert (r.code, r.out["error"]["code"]) == (2, "unknown_device")
    assert r.out["error"]["hint"] == "Machines: lark-dev."
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "lark-dev:music", "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "unknown_root")
    assert "inbox" in r.out["error"]["hint"] and "downloads" in r.out["error"]["hint"]
    assert _items(mclient) == []
    assert mclient.post("/api/v1/blobs/check", json={"sha256": [
        "ca978112ca1bbdcafac231b39a23dc4da786eff8147c4e72b9807785afee48bb"]}).json()["present"] == []


@pytest.fixture
def stale_roots(monkeypatch):
    """`--to` resolves as if the machine had a root `music` the server does not know."""
    from dataclasses import replace

    resolve = dest.resolve_destination
    monkeypatch.setattr(dest, "resolve_destination",
                        lambda *a, **k: replace(resolve(*a, **k), root="music"))


def test_a_destination_the_server_refuses_is_exit_5(enrolled_cli, mclient, stale_roots, tmp_path):
    (tmp_path / "a.txt").write_text("a")
    r = enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "lark-dev:inbox", "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "unknown_root")
    assert r.out["error"]["hint"] == "lark-dev accepts: inbox, downloads."  # the server's list
    r = enrolled_cli("text", "hi", "--to", "lark-dev:inbox", "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "unknown_root")
    assert _items(mclient) == []
    assert mclient.post("/api/v1/items", json={"kind": "text", "text": "x"}).status_code == 201
    r = enrolled_cli("deliver", "latest", "--to", "lark-dev:inbox", "--json")
    assert (r.code, r.out["error"]["code"]) == (5, "unknown_root")


def test_text_to_a_machine_is_notify(enrolled_cli, mclient):
    r = enrolled_cli("text", "the parking code", "--to", "lark-dev", "--no-wait", "--json")
    assert r.code == 0, r
    assert r.out["item"]["kind"] == "text"
    (d,) = r.out["deliveries"]
    assert (d["destination"], d["status"]) == ("lark-dev", "queued")
    got = mclient.get(f"/api/v1/deliveries/{d['id']}").json()
    assert (got["mode"], got["root"], got["sub"]) == ("notify", None, "")
    assert "parking" not in str(r.out["deliveries"])  # no item text in a delivery object


def test_text_to_a_named_folder_is_a_folder_delivery(enrolled_cli, mclient):
    r = enrolled_cli("text", "-", "--to", "lark-dev:inbox", "--no-wait", "--json", stdin="note")
    got = mclient.get(f"/api/v1/deliveries/{r.out['deliveries'][0]['id']}").json()
    assert (got["mode"], got["root"]) == ("folder", "inbox")


def test_deliver_and_status(enrolled_cli, mclient):
    assert mclient.post("/api/v1/items", json={"kind": "text", "text": "a"}).status_code == 201
    r = enrolled_cli("deliver", "latest", "--to", "lark-dev:inbox", "--no-wait", "--json")
    assert r.code == 0, r
    item_id = _items(mclient)[0]["id"]
    assert r.out["item"] == item_id and r.out["deliveries"][0]["status"] == "queued"
    s = enrolled_cli("status", item_id, "--json")
    assert s.code == 0 and s.out["item"] == item_id
    assert [d["id"] for d in s.out["deliveries"]] == [r.out["deliveries"][0]["id"]]
    assert s.out["deliveries"][0]["destination"] == "lark-dev:inbox"


def test_deliver_a_text_without_a_root_is_notify(enrolled_cli, mclient):
    assert mclient.post("/api/v1/items", json={"kind": "text", "text": "a"}).status_code == 201
    r = enrolled_cli("deliver", "latest:text", "--to", "lark-dev", "--no-wait", "--json")
    assert r.out["deliveries"][0]["destination"] == "lark-dev"


def test_deliver_waits_like_send(enrolled_cli, mclient, hold_presence, fake_wait):
    assert mclient.post("/api/v1/items", json={"kind": "text", "text": "a"}).status_code == 201
    r = enrolled_cli("deliver", "latest", "--to", "lark-dev:inbox", "--timeout", "2", "--json")
    assert (r.code, r.out["error"]["code"]) == (6, "timed_out") and fake_wait.sleeps == [1, 1]
    assert r.out["item"] == _items(mclient)[0]["id"]


def test_deliver_a_missing_item_is_exit_2(enrolled_cli):
    r = enrolled_cli("deliver", "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F", "--to", "lark-dev", "--json")
    assert (r.code, r.out["error"]["code"]) == (2, "not_found")


def test_status_takes_a_delivery_id_or_an_item_ref(enrolled_cli, mclient):
    assert mclient.post("/api/v1/items", json={"kind": "text", "text": "a"}).status_code == 201
    first = enrolled_cli("deliver", "latest", "--to", "lark-dev:inbox", "--no-wait", "--json").out
    second = enrolled_cli("deliver", "latest", "--to", "lark-dev", "--no-wait", "--json").out
    by_delivery = enrolled_cli("status", first["deliveries"][0]["id"].lower(), "--json")
    by_item = enrolled_cli("status", first["item"], "--json")
    by_latest = enrolled_cli("status", "latest", "--json")
    assert by_delivery.code == by_item.code == by_latest.code == 0
    assert by_delivery.out == by_item.out == by_latest.out
    assert by_item.out["item"] == first["item"]
    assert [d["id"] for d in by_item.out["deliveries"]] == \
        [first["deliveries"][0]["id"], second["deliveries"][0]["id"]]
    missing = enrolled_cli("status", "01JF8Z3Q4X5Y6Z7A8B9C0D1E2F", "--json")
    assert (missing.code, missing.out["error"]["code"]) == (2, "not_found")
    bad = enrolled_cli("status", "nonsense", "--json")
    assert (bad.code, bad.out["error"]["code"]) == (1, "bad_ref")


def test_status_of_a_delivery_whose_item_is_deleted_shows_that_delivery(enrolled_cli, mclient):
    assert mclient.post("/api/v1/items", json={"kind": "text", "text": "a"}).status_code == 201
    out = enrolled_cli("deliver", "latest", "--to", "lark-dev:inbox", "--no-wait", "--json").out
    assert mclient.delete(f"/api/v1/items/{out['item']}").status_code == 204
    s = enrolled_cli("status", out["deliveries"][0]["id"], "--json")
    assert s.code == 0 and s.out["item"] == out["item"]
    assert [(d["id"], d["status"]) for d in s.out["deliveries"]] == \
        [(out["deliveries"][0]["id"], "cancelled")]
    assert s.out["deliveries"][0]["error"]["code"] == "item_deleted"


def test_status_human_lines_use_c9(enrolled_cli, mclient):
    assert mclient.post("/api/v1/items", json={"kind": "text", "text": "a"}).status_code == 201
    enrolled_cli("deliver", "latest", "--to", "lark-dev:inbox", "--no-wait")
    r = enrolled_cli("status", "latest")
    assert r.code == 0 and r.out.splitlines() == ["Queued for lark-dev:inbox — lark-dev is offline"]


def test_machines_shows_online_and_roots(enrolled_cli, mclient, app, lark_dev_id, client):
    client.post("/api/v1/devices", json={"name": "Phone", "kind": "phone", "platform": "ios"})
    r = enrolled_cli("machines", "--json")
    by_name = {d["name"]: d for d in r.out["devices"]}
    assert (by_name["lark-dev"]["roots"], by_name["lark-dev"]["online"]) == (None, False)
    assert (by_name["Phone"]["roots"], by_name["Phone"]["online"]) == (None, None)
    assert "folders not reported yet" in enrolled_cli("machines").out
    state = {"version": "0.3.0", "platform": "linux", "runs_as": "foreground", "home": "/home/o",
             "roots": [{"alias": "inbox", "path": "/home/o/Drop", "configured": "~/Drop"},
                       {"alias": "code", "path": "/home/o/code", "configured": "~/code"}],
             "aliases": ["lark-dev-box"]}
    assert mclient.put("/api/v1/agent/state", json=state).status_code == 200
    ticket = app.state.presence.join(lark_dev_id)
    try:
        r = enrolled_cli("machines", "--json")
    finally:
        app.state.presence.leave(ticket)
    lark = {d["name"]: d for d in r.out["devices"]}["lark-dev"]
    assert (lark["roots"], lark["online"], lark["aliases"]) == (["inbox", "code"], True, ["lark-dev-box"])
    assert set(lark) == {"id", "name", "kind", "platform", "last_seen_at", "this_device",
                         "aliases", "online", "roots"}
    line = next(x for x in enrolled_cli("machines").out.splitlines() if x.startswith("lark-dev"))
    assert "online" in line and "inbox, code" in line
    # The alias it reported is a name --to takes.
    q = enrolled_cli("text", "x", "--to", "LARK-DEV-BOX:code/sub", "--no-wait", "--json")
    assert q.code == 0 and q.out["deliveries"][0]["destination"] == "lark-dev:code/sub"


def test_receipts_keep_item_text_out(enrolled_cli, mclient):
    secret = "the start of a secret text"
    assert mclient.post("/api/v1/items", json={"kind": "text", "text": secret}).status_code == 201
    enrolled_cli("deliver", "latest", "--to", "lark-dev", "--no-wait")
    r = enrolled_cli("status", "latest", "--json")
    assert "secret" not in str(r.out) and "item_label" not in str(r.out)
    assert "secret" not in enrolled_cli("status", "latest").out



# --- fix round 1: a refused destination's hint, per code (M3) ---------------------------------------

class DevicesApi:
    def __init__(self, devices):
        self.devices, self.gets = devices, 0

    def get_json(self, path, params=None):
        assert path == "/api/v1/devices"
        self.gets += 1
        return {"devices": self.devices}


def _refusal(code, **details):
    return CliError(code, "The server says no.", exit_code=1, details=details)


THINKPAD_TARGET = resolve_destination("thinkpad:inbox", DEVICES, is_text=False)


@pytest.mark.parametrize("code,details,hint,reads_devices", [
    ("unknown_root", {"roots": ["inbox", "code"]}, "thinkpad accepts: inbox, code.", False),
    ("unknown_root", {"roots": ["in\x1b[2Jbox"]}, "thinkpad accepts: in\\x1b[2Jbox.", False),
    ("unknown_root", {}, "thinkpad accepts: inbox (~/Downloads/Drop), downloads (~/Downloads).",
     True),
    ("bad_target", {"machines": ["lark-server", "mf-pc"]},
     "thinkpad is no longer an enrolled machine. Machines: lark-server, mf-pc.", False),
    ("bad_target", {}, ("thinkpad is no longer an enrolled machine. Run drop machines to see "
                       "which are."), False),
    ("bad_sub", {}, ("Use plain folder names joined by /, such as receipts/2026: no .., drive "
                    "letters or names Windows reserves."), False),
    ("inbox_only", {}, "Only the machine's inbox, with no sub-folder, can be chosen here.", False),
    ("bad_destination", {}, ("This drop sent a destination the server does not understand; run "
                            "drop doctor."), False),
    ("cannot_deliver", {}, ("This server does not take deliveries from this listener; run drop "
                           "doctor."), False),
])
def test_each_refused_destination_has_its_own_hint(code, details, hint, reads_devices):
    api = DevicesApi(DEVICES)
    error = refused(_refusal(code, **details), THINKPAD_TARGET, api)
    assert (error.code, error.exit_code, error.message) == (code, 5, "The server says no.")
    assert error.hint == hint
    assert "\x1b" not in error.hint and (api.gets == 1) == reads_devices
    if code in ("bad_target", "cannot_deliver"):
        assert "folder" not in error.hint and "inbox" not in error.hint


def test_other_errors_pass_through_refused():
    error = CliError("not_found", "x", exit_code=2)
    assert refused(error, THINKPAD_TARGET, DevicesApi(DEVICES)) is error
    usage = CliError("bad_request", "x", exit_code=1)
    assert refused(usage, THINKPAD_TARGET, DevicesApi(DEVICES)) is usage


# --- fix round 1: a server older than deliveries (I1) ----------------------------------------------

@pytest.fixture
def m1_server(monkeypatch):
    """Listener T reports version 0.2.0 in `/me`, as an M1 server does."""
    monkeypatch.setattr("drop.server.app_tailnet.VERSION", "0.2.0")


def _blob_present(mclient, data: bytes) -> bool:
    import hashlib

    sha = hashlib.sha256(data).hexdigest()
    return mclient.post("/api/v1/blobs/check", json={"sha256": [sha]}).json()["present"] == [sha]


def _too_old(r):
    assert (r.code, r.out["error"]["code"]) == (5, "server_too_old"), r
    assert "0.2.0" in r.out["error"]["message"] and "0.3.0" in r.out["error"]["message"]
    assert "upgrade" in r.out["error"]["hint"].lower()


def test_send_to_an_old_server_uploads_nothing(enrolled_cli, mclient, m1_server, tmp_path):
    (tmp_path / "a.txt").write_bytes(b"old server")
    _too_old(enrolled_cli("send", str(tmp_path / "a.txt"), "--to", "lark-dev", "--json"))
    assert _items(mclient) == [] and not _blob_present(mclient, b"old server")
    assert enrolled_cli("send", str(tmp_path / "a.txt"), "--json").code == 0  # no --to: as M1


def test_text_to_an_old_server_posts_nothing(enrolled_cli, mclient, m1_server):
    _too_old(enrolled_cli("text", "hi", "--to", "lark-dev", "--json"))
    assert _items(mclient) == []


def test_deliver_and_status_on_an_old_server_are_refused(enrolled_cli, mclient, m1_server):
    assert mclient.post("/api/v1/items", json={"kind": "text", "text": "a"}).status_code == 201
    _too_old(enrolled_cli("deliver", "latest", "--to", "lark-dev", "--json"))
    _too_old(enrolled_cli("status", "latest", "--json"))
    (item,) = _items(mclient)
    assert item["deliveries"] == []


@pytest.mark.parametrize("version", ["", "0.3", "x.y.z", None])
def test_an_unreadable_server_version_counts_as_too_old(version):
    with pytest.raises(CliError) as e:
        dest.require_deliveries({"version": version})
    assert (e.value.code, e.value.exit_code) == ("server_too_old", 5)
    dest.require_deliveries({"version": "0.3.0"})
    dest.require_deliveries({"version": "1.0.0"})


@pytest.fixture
def drops_deliveries(monkeypatch):
    """`POST /api/v1/items` answers as if the server had ignored `deliver`."""
    from drop.cli.api import ApiClient

    post = ApiClient.post_json

    def post_json(self, path, body):
        answer = post(self, path, body)
        if path == "/api/v1/items":
            answer = {**answer, "deliveries": []}
        return answer

    monkeypatch.setattr(ApiClient, "post_json", post_json)


def test_an_item_back_without_its_delivery_is_a_clear_refusal(enrolled_cli, drops_deliveries,
                                                               tmp_path):
    (tmp_path / "a.txt").write_text("a")
    for argv in (["send", str(tmp_path / "a.txt")], ["text", "hi"]):
        r = enrolled_cli(*argv, "--to", "lark-dev", "--json")
        assert (r.code, r.out["error"]["code"]) == (5, "delivery_missing"), r
        assert "drop deliver" in r.out["error"]["hint"]


def test_the_two_agent_threads_refuse_to_share_a_test():
    from types import SimpleNamespace

    from agent_policy_helpers import claim_agent_thread

    node = SimpleNamespace()
    claim_agent_thread(node)
    with pytest.raises(pytest.fail.Exception, match="one journal"):
        claim_agent_thread(node)
