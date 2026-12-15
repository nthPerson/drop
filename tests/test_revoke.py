import asyncio

import httpx

from drop.common.version import VERSION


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


def test_only_machines_are_revocable(client, device):
    r = client.delete(f"/api/v1/devices/{device['id']}")
    assert (r.status_code, r.json()["error"]["code"]) == (409, "not_a_machine")
    assert device["id"] in {d["id"] for d in client.get("/api/v1/devices").json()["devices"]}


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
