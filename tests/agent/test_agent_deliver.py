import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from drop.agent import deliver, runner
from drop.agent.messages import MESSAGES
from drop.agent.policy import connector_vet, connector_vet_head, git_vet
from drop.common import results
from drop.common.safewrite import WRITE_REFUSED_CODES
from drop.common.timeutil import now_utc
from drop.server import deliveries

AGENT_URL = "http://127.0.0.1:8761"


def _via_connector(conn, events, lark_dev_id, item_id):
    """A delivery of the item to lark-dev's inbox as the Claude connector asks for one."""
    dest = deliveries.Destination(lark_dev_id, "folder", "inbox", "")
    return deliveries.create_delivery(conn, events, item_id=item_id, dest=dest, requested_by=None,
                                      requested_via="connector", now=now_utc())


def _got(dclient, d):
    return dclient.get(f"/api/v1/deliveries/{d['id']}").json()


def _executable(path: Path) -> bool:
    return bool(path.stat().st_mode & stat.S_IXUSR)


# --- the brief's tests -------------------------------------------------------------------------


def test_folder_lands_with_receipt(real_agent, send_dir, dclient, policy_files):
    d = send_dir({"proj/a.txt": b"a", "proj/sub/b.txt": b"b"}, root="inbox", sub="x")
    real_agent.drain()
    got = dclient.get(f"/api/v1/deliveries/{d['id']}").json()
    inbox = policy_files.inbox
    assert got["status"] == "delivered" and got["result"]["placed"] == ["x/proj"]
    assert got["result"]["path"] == str((inbox / "x" / "proj").resolve())
    assert (inbox / "x" / "proj" / "sub" / "b.txt").read_bytes() == b"b"


def test_sending_twice_never_overwrites(real_agent, send_dir, dclient, policy_files):
    d = send_dir({"proj/a.txt": b"a"})
    real_agent.drain()
    (policy_files.inbox / "proj" / "a.txt").write_bytes(b"changed here")
    r = dclient.post(f"/api/v1/items/{d['item_id']}/deliveries", json={
        "to": d["target"]["id"], "mode": "folder", "root": "inbox", "sub": ""})
    assert r.status_code == 201, r.text
    second = r.json()["delivery"]
    real_agent.drain()
    got = _got(dclient, second)
    assert got["status"] == "delivered"
    assert got["result"]["placed"] == ["proj (1)"]
    assert got["result"]["renames"] == [{"from": "proj", "to": "proj (1)"}]
    assert (policy_files.inbox / "proj" / "a.txt").read_bytes() == b"changed here"
    assert (policy_files.inbox / "proj (1)" / "a.txt").read_bytes() == b"a"


def test_text_to_a_folder_is_a_txt_and_notify_writes_nothing(real_agent, dclient, policy_files,
                                                            lark_dev_id):
    inbox = policy_files.inbox
    to = {"to": lark_dev_id, "mode": "folder", "root": "inbox", "sub": ""}
    text = dclient.post("/api/v1/items", json={"kind": "text", "text": "parking 4471#",
                                               "title": "", "deliver": to}).json()
    real_agent.drain()
    assert _got(dclient, text["deliveries"][0])["status"] == "delivered"
    assert (inbox / f"{text['id']}.txt").read_bytes() == b"parking 4471#\n"

    link = dclient.post("/api/v1/items", json={"kind": "text", "text": "https://example.com",
                                               "deliver": to}).json()
    assert link["kind"] == "link"
    real_agent.drain()
    got = _got(dclient, link["deliveries"][0])
    assert got["status"] == "delivered" and got["result"]["placed"] == [f"{link['id']}.txt"]
    assert (inbox / f"{link['id']}.txt").read_bytes() == b"https://example.com\n"
    assert not list(inbox.glob("*.url"))

    before = sorted(p.name for p in inbox.iterdir())
    notice = dclient.post("/api/v1/items", json={
        "kind": "text", "text": "a notice",
        "deliver": {"to": to["to"], "mode": "notify"}}).json()
    real_agent.drain()
    got = _got(dclient, notice["deliveries"][0])
    assert (got["status"], got["result"]) == ("delivered", None)
    assert sorted(p.name for p in inbox.iterdir()) == before


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_exec_flag_restored_except_for_the_connector(real_agent, conn, events, dclient,
                                                     policy_files, post_files, lark_dev_id):
    item = post_files({"run.sh": b"echo hi\n"}, executable={"run.sh"}, deliver={})
    real_agent.drain()
    assert _got(dclient, item["deliveries"][0])["status"] == "delivered"
    assert _executable(policy_files.inbox / "run.sh")

    d = _via_connector(conn, events, lark_dev_id, item["id"])
    real_agent.drain()
    got = _got(dclient, d)
    assert (got["status"], got["error"]["code"]) == ("failed", "blocked_type")
    assert sorted(p.name for p in policy_files.inbox.iterdir()) == ["run.sh"]


def test_connector_rules(real_agent, conn, events, dclient, policy_files, post_files,
                         lark_dev_id):
    inbox = policy_files.inbox

    def connector(files, **kw):
        d = _via_connector(conn, events, lark_dev_id, post_files(files, **kw)["id"])
        real_agent.drain()
        return _got(dclient, d)

    assert connector({"photo.jpg": b"\xff\xd8\xff"})["status"] == "delivered"
    assert (inbox / "photo.jpg").read_bytes() == b"\xff\xd8\xff"
    got = connector({"repo/.git/HEAD": b"ref: refs/heads/main\n"})
    assert (got["status"], got["error"]["code"]) == ("failed", "denied")
    got = connector({"notes.txt": b"#!/bin/sh\nrm -rf ~\n"})
    assert (got["status"], got["error"]["code"]) == ("failed", "blocked_type")
    got = connector({"plain.txt": b"just text"}, executable={"plain.txt"})
    assert got["status"] == "delivered"
    assert not _executable(inbox / "plain.txt")
    assert sorted(p.name for p in inbox.iterdir()) == ["photo.jpg", "plain.txt"]


@pytest.mark.parametrize("files", [{"proj/.git/config": b"[core]\n", "proj/a.txt": b"a"},
                                   {"proj/repo/HEAD": b"x", "proj/repo/objects/o": b"x",
                                    "proj/repo/refs/r": b"x"},
                                   {"proj/.hg/hgrc": b"[hooks]\n", "proj/a.txt": b"a"}])
def test_an_owners_delivery_holding_a_repository_is_refused(real_agent, send_dir, dclient,
                                                            policy_files, files):
    d = send_dir(files)
    real_agent.drain()
    got = _got(dclient, d)
    assert got["status"] == "failed" and got["error"]["code"] == "denied"
    assert got["error"]["message"] == MESSAGES["denied"]
    assert list(policy_files.inbox.iterdir()) == []


def test_an_owners_delivery_into_an_hg_folder_is_refused(real_agent, send_dir, dclient,
                                                        policy_files):
    (policy_files.inbox / "proj" / ".hg").mkdir(parents=True)
    d = send_dir({"hgrc": b"[hooks]\npre-status = x\n"}, sub="proj/.hg")
    real_agent.drain()
    got = _got(dclient, d)
    assert got["status"] == "failed" and got["error"]["code"] == "denied"
    assert got["error"]["message"] == MESSAGES["denied"]
    assert os.listdir(policy_files.inbox / "proj" / ".hg") == []


def test_a_repository_assembled_over_three_deliveries_is_refused_at_the_third(
        real_agent, send_dir, dclient, policy_files):
    first = send_dir({"HEAD": b"ref: refs/heads/main\n", "config": b"[core]\n"}, sub="proj")
    second = send_dir({"pack": b"x"}, sub="proj/objects")
    third = send_dir({"main": b"0" * 40}, sub="proj/refs")
    real_agent.drain()
    assert [_got(dclient, d)["status"] for d in (first, second, third)] == [
        "delivered", "delivered", "failed"]
    assert _got(dclient, third)["error"]["code"] == "denied"
    assert sorted(os.listdir(policy_files.inbox / "proj")) == ["HEAD", "config", "objects"]


@pytest.mark.skipif(sys.platform != "win32", reason="Mark of the Web")
def test_windows_marks_every_file(real_agent, send_dir, policy_files):
    send_dir({"proj/a.txt": b"a", "proj/sub/b.txt": b"b"})
    real_agent.drain()
    files = [p for p in (policy_files.inbox / "proj").rglob("*") if p.is_file()]
    assert len(files) == 2
    for p in files:
        with open(str(p) + ":Zone.Identifier") as fh:
            assert "ZoneId=3" in fh.read()


def test_progress_renews_the_claim(real_agent, send_big, dclient, monkeypatch):
    d = send_big(3 * 1024 * 1024)
    calls, progress = [], real_agent.api.progress

    def spy(c, bytes_done):
        calls.append(bytes_done)
        return progress(c, bytes_done)

    monkeypatch.setattr(real_agent.api, "progress", spy)
    real_agent.perform_options["progress_every_s"] = 0
    real_agent.drain()
    assert calls and calls[-1] == 3 * 1024 * 1024
    assert _got(dclient, d)["status"] == "delivered"


def test_every_code_has_a_message():
    assert set(MESSAGES) >= set(WRITE_REFUSED_CODES) | {"unknown_root", "not_connector_safe",
        "interrupted", "agent_error", "claim_lost", "bad_item"}


def test_nothing_runs_on_arrival(real_agent, send_dir, dclient, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("something was run")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(os, "system", refuse)
    if hasattr(os, "startfile"):
        monkeypatch.setattr(os, "startfile", refuse)
    d = send_dir({"run.sh": b"echo hi\n", "page.html": b"<script>1</script>", "a.lnk": b"L\0\0\0"})
    real_agent.drain()
    got = _got(dclient, d)
    assert got["status"] == "delivered", got["error"]
    assert sorted(got["result"]["placed"]) == ["a.lnk", "page.html", "run.sh"]


def test_a_partial_placement_says_so_in_the_receipt(real_agent, send_dir, dclient, policy_files):
    inbox = policy_files.inbox
    (inbox / "b.txt").write_bytes(b"old")
    for n in range(1, 1000):
        (inbox / f"b ({n}).txt").write_bytes(b"old")
    d = send_dir({"a.txt": b"a", "b.txt": b"b"})
    real_agent.drain()
    got = _got(dclient, d)
    assert (got["status"], got["error"]["code"]) == ("failed", "too_many_clashes")
    assert (inbox / "a.txt").read_bytes() == b"a"
    assert got["error"]["message"].endswith("1 of its top-level names were already placed.")


# --- the result: several names, limits ---------------------------------------------------------


def test_several_top_level_names_report_the_target_folder(real_agent, send_dir, dclient,
                                                          policy_files):
    d = send_dir({"a.txt": b"a", "b.txt": b"b"}, sub="two/levels")
    real_agent.drain()
    got = _got(dclient, d)
    assert got["status"] == "delivered"
    assert got["result"]["placed"] == ["two/levels/a.txt", "two/levels/b.txt"]
    assert got["result"]["path"] == str((policy_files.inbox / "two" / "levels").resolve())


def test_an_oversized_result_keeps_only_the_top_level_renames(home_policy, fake_api,
                                                              monkeypatch):
    policy = home_policy
    (policy.roots["inbox"].path / "proj").mkdir()  # the item's folder clashes: "proj (1)"
    files = {"proj/CON.txt": b"1", "proj/a.txt": b"2"}
    fake_api.send(files)
    full = deliver.perform(fake_api.claim(fake_api.pending()[0]["id"]), policy, fake_api,
                           host_url=AGENT_URL)
    assert [(r.original, r.written) for r in full.renames] == [
        ("proj/CON.txt", "proj (1)/_CON.txt"), ("proj", "proj (1)")]

    monkeypatch.setattr(results, "MAX_RESULT_RENAMES", 1)
    fake_api.send(files)
    trimmed = deliver.perform(fake_api.claim(fake_api.pending()[0]["id"]), policy, fake_api,
                              host_url=AGENT_URL)
    assert trimmed.placed == ["proj (2)"]
    assert [(r.original, r.written) for r in trimmed.renames] == [("proj", "proj (2)")]


def test_a_result_still_over_the_limits_is_refused_once_and_not_sent_again(
        real_agent, send_dir, dclient, monkeypatch):
    from drop.server import routes_agent

    for module in (results, routes_agent):  # this agent and the server: one name placed at most
        monkeypatch.setattr(module, "MAX_RESULT_PLACED", 1)
    sent, complete = [], real_agent.api.complete

    def spy(c, result):
        sent.append(result)
        return complete(c, result)

    monkeypatch.setattr(real_agent.api, "complete", spy)
    d = send_dir({"a.txt": b"a", "b.txt": b"b"})
    assert real_agent.drain() == 1
    got = _got(dclient, d)
    assert (got["status"], got["error"]["code"]) == ("failed", "agent_error")
    assert len(sent) == 1 and sent[0].placed == ["a.txt", "b.txt"]
    assert real_agent.drain() == 0 and len(sent) == 1


# --- the writer's arguments: the connector's rules cannot be dropped ---------------------------


def _spied_write(monkeypatch):
    calls, write = [], deliver.write_item

    def spy(*args, **kwargs):
        calls.append(kwargs)
        return write(*args, **kwargs)

    monkeypatch.setattr(deliver, "write_item", spy)
    return calls


@pytest.mark.parametrize("platform", ["linux", "win32"])
@pytest.mark.parametrize("via", ["connector", "shortcut"])
def test_the_connector_writes_with_every_rule(home_policy, fake_api, monkeypatch, platform, via):
    policy = home_policy
    calls = _spied_write(monkeypatch)
    fake_api.send({"a.txt": b"a"}, via=via)
    c = fake_api.claim(fake_api.pending()[0]["id"])
    deliver.perform(c, policy, fake_api, host_url=AGENT_URL, platform=platform)
    (kwargs,) = calls
    assert kwargs["vet"] is connector_vet and kwargs["vet_head"] is connector_vet_head
    assert kwargs["restore_exec"] is False and kwargs["allow_tool_files"] is False
    assert kwargs["home"] == policy.home and kwargs["denied_paths"] == policy.deny
    assert kwargs["host_url"] == AGENT_URL and kwargs["sub"] == ""


@pytest.mark.parametrize("via,platform,restore", [("cli", "linux", True), ("web", "linux", True),
                                                  ("web", "win32", False)])
def test_other_deliveries_keep_the_deny_list(home_policy, fake_api, monkeypatch, via, platform,
                                             restore):
    policy = home_policy
    calls = _spied_write(monkeypatch)
    fake_api.send({"a.txt": b"a"}, via=via)
    c = fake_api.claim(fake_api.pending()[0]["id"])
    deliver.perform(c, policy, fake_api, host_url=AGENT_URL, platform=platform)
    (kwargs,) = calls
    assert kwargs["vet"] is git_vet and kwargs["vet_head"] is None
    assert kwargs["restore_exec"] is restore and kwargs["allow_tool_files"] is False
    assert kwargs["home"] == policy.home and kwargs["denied_paths"] == policy.deny


@pytest.mark.parametrize("files,code", [
    ({"repo/.vscode/tasks.json": b"{}"}, "denied"),  # a tool name inside the item
    ({"tool.ps1": b"Write-Host hi"}, "blocked_type"),  # a blocked suffix
    ({"tool.bin": b"\x7fELF\x02\x01"}, "blocked_type"),  # an executable by its first bytes
])
def test_what_the_connector_refuses_other_deliveries_write(home_policy, fake_api, fake_agent,
                                                           files, code):
    agent = fake_agent(home_policy, platform="linux")
    fake_api.send(files, via="connector")
    fake_api.send(files, via="cli")
    agent.drain()
    (refused, written) = fake_api.receipts
    assert refused[:2] == ("fail", code)
    assert written[0] == "complete"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_the_executable_bit_only_without_the_connector(agent_home, home_policy, fake_api,
                                                       fake_agent):
    policy = home_policy
    agent = fake_agent(policy)
    fake_api.send({"a/tool.txt": b"x"}, via="cli", executable={"a/tool.txt"})
    fake_api.send({"b/tool.txt": b"x"}, via="connector", executable={"b/tool.txt"})
    agent.drain()
    assert [r[0] for r in fake_api.receipts] == ["complete", "complete"]
    inbox = agent_home / "Drop"
    assert _executable(inbox / "a" / "tool.txt") and not _executable(inbox / "b" / "tool.txt")


# --- progress: how often, and a claim lost on the way ------------------------------------------


def test_progress_at_most_every_interval(home_policy, fake_api, fake_agent, monkeypatch):
    times = iter([0, 10, 29, 31, 40, 62])  # the start, then once per chunk
    monkeypatch.setattr(deliver, "_clock", lambda: next(times))
    fake_api.chunk = 1
    fake_api.send({"a.txt": b"abcde"})
    fake_agent(home_policy, progress_every_s=30).drain()
    assert fake_api.progress_calls == [3, 5, 5]  # the last confirms the claim before placing
    assert fake_api.receipts[0][0] == "complete"


def test_a_lost_claim_stops_the_write_and_reports_nothing(agent_home, home_policy, fake_api,
                                                          fake_agent):
    fake_api.chunk = 1
    fake_api.lost = True
    d = fake_api.send({"proj/a.txt": b"abc"}, sub="x")
    agent = fake_agent(home_policy, progress_every_s=0)
    agent.drain()
    assert fake_api.progress_calls == [1]
    # `handle` still sends its failure; the server refuses it (409 `not_claimed`, the fake's
    # False), so nothing is recorded there and no receipt reaches the owner.
    assert fake_api.receipts == [("fail", "claim_lost", MESSAGES["claim_lost"])]
    assert agent.journal.lookup(d["id"], 1).state == "writing"
    inbox = agent_home / "Drop"
    assert list(inbox.iterdir()) == []  # neither the staging folder nor the `sub` folder


# --- the claim confirmed once more right before placing ----------------------------------------


def _after_the_download(monkeypatch, api, action):
    """Runs `action()` once the item's last file has been fetched, before anything is placed: a
    cancel, a delete or a revoke that comes while the agent is receiving a small item (shorter
    than one renewal interval, so no renewal saw it)."""
    fetch = api.fetch_file

    def fetched_then(item_id, idx, sink):
        fetch(item_id, idx, sink)
        action()

    monkeypatch.setattr(api, "fetch_file", fetched_then)


def test_a_cancel_while_receiving_places_nothing(real_agent, send_dir, dclient, policy_files,
                                                 monkeypatch):
    d = send_dir({"proj/a.txt": b"abc"}, sub="x")
    _after_the_download(monkeypatch, real_agent.api, lambda: dclient.post(
        f"/api/v1/deliveries/{d['id']}/cancel", json={}).raise_for_status())
    real_agent.drain()
    assert list(policy_files.inbox.iterdir()) == []  # no item, no staging, no `sub` folder
    got = _got(dclient, d)
    assert got["status"] == "cancelled" and got["error"]["code"] == "cancelled"


def test_deleting_the_item_while_receiving_places_nothing(real_agent, send_dir, dclient,
                                                          policy_files, monkeypatch):
    d = send_dir({"proj/a.txt": b"abc"})
    _after_the_download(monkeypatch, real_agent.api, lambda: dclient.delete(
        f"/api/v1/items/{d['item_id']}").raise_for_status())
    real_agent.drain()
    assert list(policy_files.inbox.iterdir()) == []
    assert _got(dclient, d)["error"]["code"] == "item_deleted"


def test_removing_the_machine_while_receiving_places_nothing(real_agent, send_dir, dclient,
                                                             policy_files, lark_dev_id,
                                                             monkeypatch):
    from drop.cli.errors import EXIT_AUTH, CliError

    d = send_dir({"proj/a.txt": b"abc"})
    _after_the_download(monkeypatch, real_agent.api, lambda: dclient.delete(
        f"/api/v1/devices/{lark_dev_id}").raise_for_status())
    with pytest.raises(CliError) as raised:  # the token is refused: the run stops on it
        real_agent.drain()
    assert raised.value.exit_code == EXIT_AUTH
    assert list(policy_files.inbox.iterdir()) == []
    assert _got(dclient, d)["error"]["code"] == "revoked"


def test_a_delivery_confirms_its_claim_once_before_placing(real_agent, send_dir, dclient,
                                                           monkeypatch):
    d = send_dir({"proj/a.txt": b"abc", "proj/b.txt": b"de"})
    calls, progress = [], real_agent.api.progress

    def spy(c, bytes_done):
        calls.append(bytes_done)
        return progress(c, bytes_done)

    monkeypatch.setattr(real_agent.api, "progress", spy)
    real_agent.drain()  # the default interval: no renewal while this small item downloads
    assert calls == [5]
    assert _got(dclient, d)["status"] == "delivered"


def test_a_claim_lost_at_the_last_moment_is_reported_as_lost(agent_home, home_policy, fake_api,
                                                             fake_agent, monkeypatch):
    d = fake_api.send({"proj/a.txt": b"abc"})
    agent = fake_agent(home_policy)
    fetch = fake_api.fetch_file

    def fetched_then_lost(item_id, idx, sink):
        fetch(item_id, idx, sink)
        fake_api.lost = True

    monkeypatch.setattr(fake_api, "fetch_file", fetched_then_lost)
    agent.drain()
    assert fake_api.progress_calls == [3]
    assert fake_api.receipts == [("fail", "claim_lost", MESSAGES["claim_lost"])]
    assert agent.journal.lookup(d["id"], 1).state == "writing"
    assert list((agent_home / "Drop").iterdir()) == []


def test_a_report_refused_after_placing_is_logged_with_the_delivery_id(
        agent_home, home_policy, fake_api, fake_agent, monkeypatch, caplog):
    """The one window left: the claim is taken back between the confirmation and `complete`.
    The files stay; the log says so, with ids and counts only."""
    d = fake_api.send({"proj/a.txt": b"abc"})
    agent = fake_agent(home_policy)
    complete = fake_api.complete

    def refused(c, result):
        fake_api.lost = True
        return complete(c, result)

    monkeypatch.setattr(fake_api, "complete", refused)
    with caplog.at_level("WARNING", logger="drop.agent.runner"):
        agent.drain()
    assert (agent_home / "Drop" / "proj" / "a.txt").read_bytes() == b"abc"
    assert agent.journal.lookup(d["id"], 1).state == "written"
    (record,) = [r for r in caplog.records if d["id"] in r.getMessage()
                 and r.levelname == "WARNING"]
    message = record.getMessage()
    assert "placed=1" in message and "not reported" in message
    assert "proj" not in message and str(agent_home) not in message


# --- drop agent run ----------------------------------------------------------------------------


def test_agent_run_writes_deliveries(agent_cli, enrolled_cli, policy_files, send_dir, dclient,
                                     monkeypatch):
    d = send_dir({"proj/a.txt": b"a"})
    drain = runner.Agent.drain

    def first_drain(self):
        try:
            return drain(self)
        finally:
            self._stop_event.set()

    monkeypatch.setattr(runner.Agent, "drain", first_drain)
    r = agent_cli("agent", "run", "--json")
    assert (r.code, r.out) == (0, {"ok": True, "stopped": True})
    got = _got(dclient, d)
    assert got["status"] == "delivered", got["error"]
    assert (policy_files.inbox / "proj" / "a.txt").read_bytes() == b"a"
