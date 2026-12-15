import asyncio
import threading

from drop.server.presence import PRESENCE_GRACE_S, Presence


def test_join_leave_grace_and_due():
    t = [0.0]; changes = []
    p = Presence(grace_s=15, clock=lambda: t[0]); p.on_change = lambda d, on: changes.append((d, on))
    a = p.join("M"); b = p.join("M")
    assert p.online("M") and changes == [("M", True)]
    p.leave(a); p.leave(b); t[0] = 14.9
    assert p.online("M") and p.due() == []
    t[0] = 15.0
    assert p.due() == ["M"] and not p.online("M") and changes[-1] == ("M", False)


def test_a_quick_reconnect_is_not_a_transition():
    t = [0.0]; changes = []
    p = Presence(grace_s=15, clock=lambda: t[0]); p.on_change = lambda d, on: changes.append((d, on))
    p.leave(p.join("M"))
    t[0] = 3.0
    p.join("M")
    t[0] = 20.0
    assert p.due() == [] and p.online("M")
    assert changes == [("M", True)]


def test_grace_defaults_to_fifteen_seconds():
    assert PRESENCE_GRACE_S == 15.0
    t = [0.0]
    p = Presence(clock=lambda: t[0])
    p.leave(p.join("M"))
    t[0] = 14.9
    assert p.due() == []
    t[0] = 15.0
    assert p.due() == ["M"]


def test_unknown_devices_are_offline_and_leaving_twice_is_harmless():
    p = Presence()
    assert not p.online("M")
    a = p.join("M")
    p.leave(a); p.leave(a)
    p.kick("nobody")
    assert p.online("M")


def test_kick_closes_every_stream_of_a_device():
    async def main():
        p = Presence()
        a, b, other = p.join("M"), p.join("M"), p.join("N")
        assert a.device_id == "M" and a.closed is not None and not a.closed.is_set()
        await asyncio.to_thread(p.kick, "M")  # revocation kicks from a worker thread
        await asyncio.wait_for(asyncio.gather(a.closed.wait(), b.closed.wait()), 2)
        assert not other.closed.is_set()

    asyncio.run(main())


def test_join_and_leave_work_from_another_thread():
    p = Presence()
    seen = {}

    def run():
        try:
            ticket = p.join("M")
            seen["closed"] = ticket.closed
            seen["online"] = p.online("M")
            p.kick("M")
            p.leave(ticket)
        except Exception as exc:  # noqa: BLE001 - reported by the assertion below
            seen["error"] = exc

    thread = threading.Thread(target=run)
    thread.start(); thread.join(5)
    assert "error" not in seen
    assert seen["closed"] is None and seen["online"] is True
    assert p.online("M")  # inside its grace


def test_on_change_runs_after_the_lock_is_released():
    p = Presence(clock=lambda: 100.0, grace_s=0)
    seen = []
    p.on_change = lambda d, on: seen.append((d, on, p.online(d)))  # would deadlock under the lock
    p.leave(p.join("M"))
    assert p.due() == ["M"]
    assert seen == [("M", True, True), ("M", False, False)]


def test_a_watched_stream_is_kicked_but_never_online():
    changes = []
    p = Presence(clock=lambda: 0.0, grace_s=0)
    p.on_change = lambda d, on: changes.append((d, on))

    async def main():
        watched, other = p.watch("M"), p.watch("N")
        assert watched.device_id == "M" and not p.online("M")
        await asyncio.to_thread(p.kick, "M")
        await asyncio.wait_for(watched.closed.wait(), 2)
        assert not other.closed.is_set()
        p.unwatch(watched); p.unwatch(watched); p.unwatch(other)

    asyncio.run(main())
    assert changes == [] and p.due() == [] and not p.online("M")


def test_a_watched_stream_is_promoted_unless_kicked_first():
    changes = []
    p = Presence(clock=lambda: 0.0, grace_s=0)
    p.on_change = lambda d, on: changes.append((d, on))
    early = p.watch("M")
    p.kick("M")  # no loop: nothing to wake, but the ticket remembers it at once
    assert early.kicked and p.promote(early) is False and not p.online("M")
    late = p.watch("M")
    assert not late.kicked and p.promote(late) is True and p.online("M")
    assert changes == [("M", True)]
    p.kick("M")
    assert late.kicked
    p.leave(late)
    assert p.due() == ["M"] and changes[-1] == ("M", False)
