import asyncio

import httpx
import pytest

from drop.common.version import VERSION
from drop.server import db


def _send(dclient, to, mode="folder"):
    deliver = {"to": to, "mode": mode, **({"root": "inbox"} if mode == "folder" else {})}
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": "t", "deliver": deliver})
    assert r.status_code == 201, r.text
    return r.json()["deliveries"][0]


def test_revoke_kills_token_and_cancels(client, mclient, machine, conn, events, dclient):
    me = machine.device["id"]
    sent = mclient.post("/api/v1/items", json={"kind": "text", "text": "from lark-dev"}).json()
    pending = _send(dclient, me)
    claimed = _send(dclient, me)
    assert mclient.post(f"/api/v1/deliveries/{claimed['id']}/claim", json={}).status_code == 200
    r = client.delete(f"/api/v1/devices/{me}")
    assert r.status_code == 204 and r.content == b""
    r = mclient.get("/api/v1/me")
    assert (r.status_code, r.json()["error"]["code"]) == (401, "bad_token")
    for d in (pending, claimed):
        got = client.get(f"/api/v1/deliveries/{d['id']}").json()
        assert got["status"] == "cancelled" and got["error"]["code"] == "revoked"
    assert "lark-dev" not in {d["name"] for d in client.get("/api/v1/devices").json()["devices"]}
    assert client.get(f"/api/v1/items/{sent['id']}").json()["sender"]["name"] == "lark-dev"
    row = conn.execute("SELECT token_hash, revoked_at FROM devices WHERE id = ?", (me,)).fetchone()
    assert row["token_hash"] is None and row["revoked_at"] is not None
    assert conn.execute(
        "SELECT count(*) FROM events WHERE type = 'delivery.cancelled'").fetchone()[0] == 2
    assert client.delete(f"/api/v1/devices/{me}").status_code == 404  # already gone


def test_revoke_leaves_finished_deliveries_and_other_machines_alone(client, mclient, machine,
                                                                     other_machine, dclient):
    me = machine.device["id"]
    done = _send(dclient, me, mode="notify")
    claim = mclient.post(f"/api/v1/deliveries/{done['id']}/claim", json={}).json()["claim"]
    mclient.post(f"/api/v1/deliveries/{done['id']}/complete", json={"claim": claim, "result": None})
    other = _send(dclient, other_machine.device["id"])
    assert client.delete(f"/api/v1/devices/{me}").status_code == 204
    assert client.get(f"/api/v1/deliveries/{done['id']}").json()["status"] == "delivered"
    assert client.get(f"/api/v1/deliveries/{other['id']}").json()["status"] == "pending"


def test_browsers_are_revocable_too(client, device):
    # Since M4 (amendment A6) a browser or phone is removed through the same route.
    r = client.delete(f"/api/v1/devices/{device['id']}")
    assert r.status_code == 204
    assert device["id"] not in {d["id"] for d in client.get("/api/v1/devices").json()["devices"]}


def test_revoking_nothing_is_404(client):
    for did in ("01JF8Z3Q4X5Y6Z7A8B9C0D1E2F", "nope"):
        r = client.delete(f"/api/v1/devices/{did}")
        assert (r.status_code, r.json()["error"]["code"]) == (404, "not_found")


def test_revoke_is_web_only(mclient, machine):
    assert mclient.delete(f"/api/v1/devices/{machine.device['id']}").status_code == 404


def test_revoke_closes_the_agent_stream(app, tailnet_app, machine):
    me = machine.device["id"]
    presence = app.state.presence

    async def main():
        w = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                              headers={"Origin": "https://drop.test"})
        t = httpx.AsyncClient(transport=httpx.ASGITransport(app=tailnet_app),
                              base_url="http://127.0.0.1:8761",
                              headers={"Authorization": f"Bearer {machine.token}",
                                       "Drop-Client-Version": VERSION})
        async with w, t:
            stream = asyncio.create_task(t.get("/api/v1/agent/events"))  # open for 10 minutes
            async with asyncio.timeout(5):
                while not presence.online(me):
                    await asyncio.sleep(0.01)
            assert (await w.delete(f"/api/v1/devices/{me}")).status_code == 204
            r = await asyncio.wait_for(stream, 5)  # kicked: ends now
            assert r.status_code == 200
            assert (await t.get("/api/v1/agent/events")).status_code == 401

    asyncio.run(main())


def test_revoke_ends_the_machines_feed_streams_and_no_other(app, tailnet_app, machine, other_machine,
                                                            monkeypatch):
    """`/events` opened with the machine's token on T, or naming it in X-Drop-Device on W, ends at
    once; another machine's stream goes on; neither counts towards being online."""
    from drop.server import events

    me = machine.device["id"]
    presence = app.state.presence
    monkeypatch.setattr(events, "MAX_STREAM_S", 3.0)
    watched = []
    real_watch = presence.watch

    def watch(device_id):
        ticket = real_watch(device_id)
        watched.append(device_id)
        return ticket
    monkeypatch.setattr(presence, "watch", watch)

    def tclient(token):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=tailnet_app),
                                 base_url="http://127.0.0.1:8761",
                                 headers={"Authorization": f"Bearer {token}",
                                          "Drop-Client-Version": VERSION})

    async def main():
        w = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                              headers={"Origin": "https://drop.test"})
        mine, theirs = tclient(machine.token), tclient(other_machine.token)
        async with w, mine, theirs:
            t_mine = asyncio.create_task(mine.get("/api/v1/events"))
            w_mine = asyncio.create_task(w.get("/api/v1/events", headers={"X-Drop-Device": me}))
            t_theirs = asyncio.create_task(theirs.get("/api/v1/events"))
            async with asyncio.timeout(2):
                while len(watched) < 3:
                    await asyncio.sleep(0.01)
            assert sorted(watched) == sorted([me, me, other_machine.device["id"]])
            assert not presence.online(me) and not presence.online(other_machine.device["id"])
            assert (await w.delete(f"/api/v1/devices/{me}")).status_code == 204
            ended = await asyncio.wait_for(asyncio.gather(t_mine, w_mine), 1.5)  # not at 3 s
            assert [r.status_code for r in ended] == [200, 200]
            assert not t_theirs.done()
            assert (await asyncio.wait_for(t_theirs, 5)).status_code == 200  # at its 3 s

    asyncio.run(main())


def test_revoke_appends_one_device_update_after_the_commit(app, client, machine, conn, monkeypatch):
    me = machine.device["id"]
    seen_at_notify = []
    real_notify = app.state.broker.notify

    def notify():
        other = db.connect(app.state.settings.data_dir / "drop.db")
        try:  # what any other connection can see when listeners are woken
            seen_at_notify.append(other.execute(
                "SELECT count(*) FROM events WHERE type = 'device.updated' AND device_id = ?",
                (me,)).fetchone()[0])
        finally:
            other.close()
        real_notify()
    monkeypatch.setattr(app.state.broker, "notify", notify)
    since = conn.execute("SELECT coalesce(max(seq), 0) FROM events").fetchone()[0]  # enrolment's
    assert client.delete(f"/api/v1/devices/{me}").status_code == 204
    rows = conn.execute("SELECT type, device_id, item_id FROM events WHERE seq > ?",
                        (since,)).fetchall()
    assert [tuple(r) for r in rows] == [("device.updated", me, None)]
    assert seen_at_notify == [2]  # the enrolment's and the revoke's


@pytest.mark.parametrize("path", ["/api/v1/agent/events", "/api/v1/events"])
def test_a_stream_authorised_just_before_the_revoke_ends_at_once(app, tailnet_app, machine, path,
                                                                  monkeypatch):
    """Authenticate, revoke, then let the stream start: it ends with nothing sent and never
    marks the revoked machine online."""
    from drop.common.timeutil import now_utc
    from drop.server import devices, routes_agent, routes_items
    from drop.server.events import EventLog

    me = machine.device["id"]
    presence = app.state.presence
    module = routes_agent if path.startswith("/api/v1/agent") else routes_items
    real_open_log = module._open_log

    def open_log_after_a_revoke(request):  # runs after require_device has passed
        c = db.connect(app.state.settings.data_dir / "drop.db")
        try:
            devices.revoke(c, EventLog(c, app.state.broker), presence, me, now_utc(), actor="")
        finally:
            c.close()
        return real_open_log(request)
    monkeypatch.setattr(module, "_open_log", open_log_after_a_revoke)

    async def main():
        t = httpx.AsyncClient(transport=httpx.ASGITransport(app=tailnet_app),
                              base_url="http://127.0.0.1:8761",
                              headers={"Authorization": f"Bearer {machine.token}",
                                       "Drop-Client-Version": VERSION})
        async with t:
            return await asyncio.wait_for(t.get(path), 3)  # not its 600 s

    r = asyncio.run(main())
    assert r.status_code == 200 and r.text == ""
    assert not presence.online(me)
    app.state.presence_writer.submit(lambda: None).result(timeout=5)
    c = db.connect(app.state.settings.data_dir / "drop.db")
    try:
        assert c.execute("SELECT count(*) FROM events WHERE type = 'device.online'").fetchone()[0] == 0
    finally:
        c.close()
