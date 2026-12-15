import asyncio
import hashlib
import os
import sqlite3
import threading
from dataclasses import replace
from datetime import timedelta

import pytest
from starlette.testclient import TestClient

from drop.common.ids import new_id
from drop.common.timeutil import now_utc, to_iso
from drop.server import sweeper, uploads
from drop.server.app_web import build_web_app
from drop.server.sweeper import snapshot, sweep

NOW = now_utc()
OCTETS = {"Content-Type": "application/octet-stream"}


def make_item(conn, *, created, expires, pinned=False, deleted=None, blob=None, thumb=None):
    item_id = new_id()
    conn.execute(
        "INSERT INTO items (id, kind, origin, created_at, expires_at, pinned_at, deleted_at)"
        " VALUES (?, ?, 'web', ?, ?, ?, ?)",
        (item_id, "file" if blob else "text", to_iso(created),
         to_iso(expires) if expires else None, to_iso(created) if pinned else None,
         to_iso(deleted) if deleted else None),
    )
    if blob:
        conn.execute(
            "INSERT INTO item_entries (item_id, idx, rel_path, type, blob_sha256, thumb_sha256)"
            " VALUES (?, 0, 'a', 'file', ?, ?)", (item_id, blob, thumb))
    return item_id


def put_blob(blobs, conn, data, created):
    h = hashlib.sha256(data).hexdigest()
    path = blobs.path(h)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    ts = created.timestamp()
    os.utime(path, (ts, ts))
    conn.execute("INSERT INTO blobs VALUES (?, ?, ?)", (h, len(data), to_iso(created)))
    return h


def test_expired_item_is_soft_deleted_then_purged(conn, blobs, events):
    i = make_item(conn, created=NOW - timedelta(days=31), expires=NOW - timedelta(days=1))
    assert sweep(conn, blobs, events, NOW)["expired"] == 1
    assert conn.execute("SELECT deleted_at FROM items WHERE id=?", (i,)).fetchone()[0] is not None
    assert conn.execute("SELECT type FROM events").fetchone()[0] == "item.expired"
    assert sweep(conn, blobs, events, NOW + timedelta(hours=25))["purged"] == 1
    assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 0


def test_sweep_reports_the_delivery_counts(conn, blobs, events):
    r = sweep(conn, blobs, events, NOW)
    assert (r["deliveries_expired"], r["claims_requeued"], r["deliveries_purged"]) == (0, 0, 0)


def test_pinned_item_survives(conn, blobs, events):
    make_item(conn, created=NOW - timedelta(days=400), expires=None, pinned=True)
    assert sweep(conn, blobs, events, NOW)["expired"] == 0


def test_shared_blob_survives_until_last_reference(conn, blobs, events):
    h = put_blob(blobs, conn, b"shared", created=NOW - timedelta(days=2))
    make_item(conn, created=NOW - timedelta(days=31), expires=NOW - timedelta(days=2),
              deleted=NOW - timedelta(days=2), blob=h)
    make_item(conn, created=NOW, expires=NOW + timedelta(days=30), blob=h)
    r = sweep(conn, blobs, events, NOW)
    assert r["purged"] == 1 and r["blobs_deleted"] == 0 and blobs.exists(h)


def test_orphan_blob_deleted_after_grace(conn, blobs, events):
    young = put_blob(blobs, conn, b"young", created=NOW - timedelta(minutes=10))
    old = put_blob(blobs, conn, b"old", created=NOW - timedelta(hours=2))
    assert sweep(conn, blobs, events, NOW)["blobs_deleted"] == 1
    assert blobs.exists(young) and not blobs.exists(old)
    assert conn.execute("SELECT sha256 FROM blobs").fetchall()[0][0] == young


def test_blob_kept_while_soft_deleted_item_or_thumbnail_references_it(conn, blobs, events):
    full = put_blob(blobs, conn, b"full", created=NOW - timedelta(days=3))
    thumb = put_blob(blobs, conn, b"thumb", created=NOW - timedelta(days=3))
    make_item(conn, created=NOW - timedelta(days=2), expires=NOW + timedelta(days=1),
              deleted=NOW - timedelta(hours=1), blob=full, thumb=thumb)
    assert sweep(conn, blobs, events, NOW)["blobs_deleted"] == 0
    assert blobs.exists(full) and blobs.exists(thumb)


def orphan_file(blobs, data, age):
    """A blob file with no `blobs` row, its mtime `age` ago."""
    h = hashlib.sha256(data).hexdigest()
    blobs.path(h).parent.mkdir(parents=True, exist_ok=True)
    blobs.path(h).write_bytes(data)
    ts = (NOW - age).timestamp()
    os.utime(blobs.path(h), (ts, ts))
    return h


def quarantine_day(blobs, now=NOW):
    return blobs.root.parent / "quarantine" / now.strftime("%Y-%m-%d")


def test_orphan_file_without_row_quarantined_only_when_old(conn, blobs, events):
    old = orphan_file(blobs, b"o", timedelta(hours=3))
    young = orphan_file(blobs, b"y", timedelta(minutes=5))
    stray = blobs.root / "tmp" / "keep"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_bytes(b"x")
    os.utime(stray, (0, 0))
    r = sweep(conn, blobs, events, NOW)
    assert r["blobs_deleted"] == 0 and r["blobs_quarantined"] == 1
    assert r["orphan_pass_skipped"] is False
    assert not blobs.exists(old) and blobs.exists(young) and stray.exists()
    assert (quarantine_day(blobs) / old).read_bytes() == b"o"
    assert sorted(p.name for p in quarantine_day(blobs).iterdir()) == [old]


def test_blob_unlink_failure_is_logged_and_orphan_pass_quarantines(conn, blobs, events,
                                                                    monkeypatch):
    old = put_blob(blobs, conn, b"old", created=NOW - timedelta(hours=2))
    monkeypatch.setattr(sweeper, "_unlink", lambda p: False)
    r = sweep(conn, blobs, events, NOW)
    # The row went and the unlink failed; the orphan pass of the same sweep moves the file.
    assert r["blobs_deleted"] == 1 and r["blobs_quarantined"] == 1
    assert not blobs.exists(old)
    assert (quarantine_day(blobs) / old).read_bytes() == b"old"


def test_quarantine_name_collision_keeps_both(conn, blobs, events):
    h = orphan_file(blobs, b"again", timedelta(hours=2))
    day = quarantine_day(blobs)
    day.mkdir(parents=True)
    (day / h).write_bytes(b"earlier")
    (day / f"{h}.1").write_bytes(b"earlier too")
    assert sweep(conn, blobs, events, NOW)["blobs_quarantined"] == 1
    assert (day / h).read_bytes() == b"earlier"
    assert (day / f"{h}.1").read_bytes() == b"earlier too"
    assert (day / f"{h}.2").read_bytes() == b"again"
    assert not blobs.exists(h)


def test_quarantine_directory_is_made_durable(conn, blobs, events, monkeypatch):
    from drop.server import blobs as blobs_mod

    synced = []
    real = blobs_mod._fsync_dir
    monkeypatch.setattr(blobs_mod, "_fsync_dir", lambda p: (synced.append(p), real(p)))
    orphan_file(blobs, b"durable", timedelta(hours=2))
    sweep(conn, blobs, events, NOW)
    day = quarantine_day(blobs)
    assert {day.parent.parent, day.parent, day} <= set(synced)


@pytest.mark.parametrize("orphans, kept, skipped", [
    (21, 0, True),    # more than 20, and more than 25 % of the files: the disk and db disagree
    (21, 79, False),  # 21 %: not a mass orphaning
    (20, 0, False),   # not more than 20
])
def test_mass_orphan_guard(conn, blobs, events, caplog, orphans, kept, skipped):
    files = [orphan_file(blobs, f"orphan {i}".encode(), timedelta(hours=2)) for i in range(orphans)]
    for i in range(kept):
        put_blob(blobs, conn, f"kept {i}".encode(), created=NOW)
    caplog.set_level("ERROR", logger="drop.sweeper")
    r = sweep(conn, blobs, events, NOW)
    assert r["orphan_pass_skipped"] is skipped
    if skipped:
        assert r["blobs_quarantined"] == 0
        assert all(blobs.exists(h) for h in files)
        assert not quarantine_day(blobs).exists()
        (record,) = [x for x in caplog.records if x.name == "drop.sweeper"]
        assert record.levelname == "ERROR"
        assert record.getMessage() == (
            f"orphan pass skipped: {orphans} of {orphans} blob files have no database row"
        )
    else:
        assert r["blobs_quarantined"] == orphans
        assert not any(blobs.exists(h) for h in files)


def test_old_quarantine_days_are_purged_by_name(conn, blobs, events, tmp_path):
    root = blobs.root.parent / "quarantine"
    days = {n: (NOW - timedelta(days=n)).strftime("%Y-%m-%d") for n in (13, 14, 15, 40)}
    for name in days.values():
        (root / name).mkdir(parents=True)
        (root / name / "f").write_bytes(b"x")
        os.utime(root / name, (0, 0))  # an old mtime does not count; the name does
    outside = tmp_path / "precious"
    outside.mkdir()
    (outside / "f").write_bytes(b"keep")
    old_link = (NOW - timedelta(days=30)).strftime("%Y-%m-%d")
    (root / old_link).symlink_to(outside, target_is_directory=True)
    (root / "notes").mkdir()
    (root / "2020-1-1").mkdir()
    (root / "2020-01-01.bak").mkdir()
    (root / "2020-01-02").write_bytes(b"a file, not a directory")
    r = sweep(conn, blobs, events, NOW)
    assert r["quarantine_purged"] == 2
    names = {p.name for p in root.iterdir()}
    assert days[13] in names and days[14] in names
    assert days[15] not in names and days[40] not in names
    assert {old_link, "notes", "2020-1-1", "2020-01-01.bak", "2020-01-02"} <= names
    assert (outside / "f").read_bytes() == b"keep"


def test_symlinked_quarantine_root_is_not_purged(conn, blobs, events, tmp_path):
    outside = tmp_path / "elsewhere"
    old = outside / (NOW - timedelta(days=30)).strftime("%Y-%m-%d")
    old.mkdir(parents=True)
    blobs.root.parent.mkdir(parents=True, exist_ok=True)
    (blobs.root.parent / "quarantine").symlink_to(outside, target_is_directory=True)
    assert sweep(conn, blobs, events, NOW)["quarantine_purged"] == 0
    assert old.is_dir()


def test_stale_upload_removed(conn, blobs, events):
    conn.execute("INSERT INTO uploads VALUES ('U1', NULL, 10, 4, ?)",
                 (to_iso(NOW - timedelta(hours=25)),))
    uid = new_id()
    conn.execute("INSERT INTO uploads VALUES (?, NULL, 10, 4, ?)",
                 (uid, to_iso(NOW - timedelta(hours=25))))
    blobs.tmp_path(uid).parent.mkdir(parents=True, exist_ok=True)
    blobs.tmp_path(uid).write_bytes(b"abcd")
    assert sweep(conn, blobs, events, NOW)["uploads_deleted"] == 2
    assert not blobs.tmp_path(uid).exists()


def test_orphan_temp_files_quarantined_only_when_old_and_rowless(conn, blobs, events):
    tmp = blobs.root / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    old, fresh, with_row = new_id(), new_id(), new_id()
    for name, age in ((old, timedelta(hours=2)), (fresh, timedelta(minutes=5)),
                      (with_row, timedelta(hours=2))):
        (tmp / name).write_bytes(b"x")
        ts = (NOW - age).timestamp()
        os.utime(tmp / name, (ts, ts))
    conn.execute("INSERT INTO uploads VALUES (?, NULL, 1, 1, ?)", (with_row, to_iso(NOW)))
    (tmp / "not-an-id").write_bytes(b"x")
    os.utime(tmp / "not-an-id", (0, 0))
    outside = blobs.root / "elsewhere"
    outside.write_bytes(b"x")
    os.utime(outside, (0, 0))
    link = new_id()
    (tmp / link).symlink_to(outside)
    r = sweep(conn, blobs, events, NOW)
    assert r["uploads_deleted"] == 0 and r["uploads_quarantined"] == 1
    assert not (tmp / old).exists()
    assert (quarantine_day(blobs) / f"tmp-{old}").read_bytes() == b"x"
    assert (tmp / fresh).exists() and (tmp / with_row).exists()
    assert (tmp / "not-an-id").exists() and (tmp / link).is_symlink() and outside.exists()


def test_old_events_pruned(conn, blobs, events):
    conn.execute("INSERT INTO events (at, type) VALUES (?, 'item.created')",
                 (to_iso(NOW - timedelta(days=366)),))
    conn.execute("INSERT INTO events (at, type) VALUES (?, 'item.created')", (to_iso(NOW),))
    assert sweep(conn, blobs, events, NOW)["events_pruned"] == 1


def test_sweep_purges_codes_a_day_past_expiry(conn, blobs, events):
    from drop.server import enrollment

    enrollment.mint_code(conn, NOW - timedelta(days=2))
    kept = enrollment.mint_code(conn, NOW - timedelta(hours=23))
    assert sweep(conn, blobs, events, NOW)["codes_purged"] == 1
    assert [r[0] for r in conn.execute("SELECT id FROM enroll_codes")] == [kept.id]


def test_expiry_notifies_streams_after_commit(conn, blobs):
    from drop.server.events import Broker, EventLog

    broker = Broker()
    make_item(conn, created=NOW - timedelta(days=31), expires=NOW - timedelta(days=1))
    before = broker.generation
    sweep(conn, blobs, EventLog(conn, broker), NOW)
    assert broker.generation == before + 1


def test_stale_upload_resumed_after_sweep_is_refused_cleanly(client, settings, conn, blobs, events):
    r = client.post("/api/v1/uploads", json={"size": 4})
    uid = r.json()["id"]
    client.put(f"/api/v1/uploads/{uid}?offset=0", content=b"ab", headers=OCTETS)
    conn.execute("UPDATE uploads SET created_at = ? WHERE id = ?",
                 (to_iso(NOW - timedelta(hours=30)), uid))
    assert sweep(conn, blobs, events, NOW)["uploads_deleted"] == 1
    assert not blobs.tmp_path(uid).exists()
    r = client.put(f"/api/v1/uploads/{uid}?offset=2", content=b"cd", headers=OCTETS)
    assert r.status_code == 404
    r = client.post(f"/api/v1/uploads/{uid}/finish", json={"sha256": "0" * 64})
    assert r.status_code == 404
    assert not blobs.tmp_path(uid).exists()
    assert conn.execute("SELECT count(*) FROM blobs").fetchone()[0] == 0


def test_upload_deletion_waits_for_the_request_lock(conn, blobs, events):
    uid = new_id()
    conn.execute("INSERT INTO uploads VALUES (?, NULL, 4, 2, ?)",
                 (uid, to_iso(NOW - timedelta(hours=30))))
    blobs.tmp_path(uid).parent.mkdir(parents=True, exist_ok=True)
    blobs.tmp_path(uid).write_bytes(b"ab")

    async def main():
        loop = asyncio.get_running_loop()
        done = threading.Event()
        result = {}

        def work():
            result.update(sweep(conn, blobs, events, NOW,
                                upload_guard=lambda i: sweeper._upload_guard(loop, i)))
            done.set()

        async with uploads._locks.hold(uid):  # a chunk request is in flight
            thread = threading.Thread(target=work)
            thread.start()
            await asyncio.sleep(0.3)
            assert not done.is_set() and blobs.tmp_path(uid).exists()
        await asyncio.to_thread(done.wait, 5)
        thread.join()
        return result

    assert asyncio.run(main())["uploads_deleted"] == 1
    assert not blobs.tmp_path(uid).exists()


def test_snapshot_contains_db_and_pinned_blobs_only(conn, blobs, tmp_path):
    hp = put_blob(blobs, conn, b"pinned", created=NOW)
    hu = put_blob(blobs, conn, b"unpinned", created=NOW)
    make_item(conn, created=NOW, expires=None, pinned=True, blob=hp)
    make_item(conn, created=NOW, expires=NOW + timedelta(days=30), blob=hu)
    d = snapshot(conn, tmp_path, NOW)
    assert (d / "drop.db").stat().st_size > 0
    assert {p.name for p in (d / "blobs").rglob("*") if p.is_file()} == {hp}
    copy = sqlite3.connect(d / "drop.db")
    assert copy.execute("SELECT count(*) FROM items").fetchone()[0] == 2
    copy.close()
    assert [p.name for p in d.iterdir() if p.name.endswith(".tmp")] == []


def test_snapshot_is_idempotent_and_falls_back_to_copy(conn, blobs, tmp_path, monkeypatch):
    hp = put_blob(blobs, conn, b"pinned", created=NOW)
    make_item(conn, created=NOW, expires=None, pinned=True, blob=hp)

    def no_link(*a, **k):
        raise PermissionError("no links here")

    monkeypatch.setattr(os, "link", no_link)
    d = snapshot(conn, tmp_path, NOW)
    assert snapshot(conn, tmp_path, NOW) == d
    copy = next(p for p in (d / "blobs").rglob("*") if p.is_file())
    assert copy.read_bytes() == b"pinned" and copy.stat().st_ino != blobs.path(hp).stat().st_ino
    assert len(list((tmp_path / "snapshots").iterdir())) == 1


def test_snapshot_hard_links_when_possible(conn, blobs, tmp_path):
    hp = put_blob(blobs, conn, b"pinned", created=NOW)
    make_item(conn, created=NOW, expires=None, pinned=True, blob=hp)
    d = snapshot(conn, tmp_path, NOW)
    link = next(p for p in (d / "blobs").rglob("*") if p.is_file())
    assert link.stat().st_ino == blobs.path(hp).stat().st_ino


def test_snapshot_keeps_14(conn, blobs, tmp_path):
    for n in range(16):
        snapshot(conn, tmp_path, NOW + timedelta(days=n))
    assert len(list((tmp_path / "snapshots").iterdir())) == 14


def test_snapshot_pruning_touches_only_dated_directories(conn, blobs, tmp_path):
    root = tmp_path / "snapshots"
    for name in ("notes", "2020-1-1", "2020-01-01.bak"):
        (root / name).mkdir(parents=True)
    outside = tmp_path / "precious"
    outside.mkdir()
    (root / "2019-01-01").symlink_to(outside, target_is_directory=True)
    for n in range(15):
        snapshot(conn, tmp_path, NOW + timedelta(days=n))
    names = {p.name for p in root.iterdir()}
    assert {"notes", "2020-1-1", "2020-01-01.bak", "2019-01-01"} <= names
    assert outside.exists()
    assert len([n for n in names if n.startswith("20") and len(n) == 10 and n[4] == "-"
                and n not in ("2019-01-01",)]) == 14


# --- run_forever and the lifespan ---------------------------------------------------------

def _state(settings, blobs):
    from types import SimpleNamespace

    return SimpleNamespace(settings=settings, blobs=blobs, broker=None)


def test_run_forever_sweeps_soon_records_time_and_stops_on_cancel(settings, conn, blobs,
                                                                  monkeypatch):
    monkeypatch.setattr(sweeper, "FIRST_SWEEP_DELAY_S", 0.01)
    monkeypatch.setattr(sweeper, "SNAPSHOT_AFTER_HOUR", 24)  # no real snapshot
    make_item(conn, created=NOW - timedelta(days=31), expires=NOW - timedelta(days=1))
    state = _state(settings, blobs)

    async def main():
        task = asyncio.create_task(sweeper.run_forever(state, interval_s=3600))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if getattr(state, "last_sweep_at", None):
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)

    asyncio.run(main())
    assert state.last_sweep_at
    assert conn.execute("SELECT deleted_at FROM items").fetchone()[0] is not None


def test_run_forever_survives_a_failing_sweep(settings, conn, blobs, monkeypatch, caplog):
    monkeypatch.setattr(sweeper, "FIRST_SWEEP_DELAY_S", 0)
    monkeypatch.setattr(sweeper, "SNAPSHOT_AFTER_HOUR", 24)  # no real snapshot
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise sqlite3.OperationalError("locked")

    monkeypatch.setattr(sweeper, "sweep", boom)
    state = _state(settings, blobs)

    async def main():
        task = asyncio.create_task(sweeper.run_forever(state, interval_s=0.05))
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert len(calls) >= 2 and "sweep failed" in caplog.text


def test_run_forever_snapshots_once_per_day(settings, conn, blobs, monkeypatch):
    monkeypatch.setattr(sweeper, "FIRST_SWEEP_DELAY_S", 0)
    monkeypatch.setattr(sweeper, "SNAPSHOT_AFTER_HOUR", 0)
    taken = []
    monkeypatch.setattr(sweeper, "snapshot", lambda *a: taken.append(a[2]))
    state = _state(settings, blobs)

    async def main():
        task = asyncio.create_task(sweeper.run_forever(state, interval_s=0.05))
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert len(taken) == 1


def test_lifespan_starts_and_stops_the_sweeper_outside_test_env(settings, monkeypatch):
    monkeypatch.setattr(sweeper, "FIRST_SWEEP_DELAY_S", 0.01)
    monkeypatch.setattr(sweeper, "SNAPSHOT_AFTER_HOUR", 24)  # no real snapshot
    monkeypatch.setattr(sweeper, "SWEEP_INTERVAL_S", 0.05)
    started, finished = [], []
    real = sweeper.run_forever

    async def spy(state, *a, **k):
        started.append(1)
        try:
            await real(state, *a, **k)
        finally:
            finished.append(1)

    monkeypatch.setattr(sweeper, "run_forever", spy)
    app = build_web_app(replace(settings, env="dev"))
    with TestClient(app):
        for _ in range(100):
            if getattr(app.state, "last_sweep_at", None):
                break
            threading.Event().wait(0.05)
        assert started == [1] and not finished and app.state.last_sweep_at
    assert finished == [1]


def test_lifespan_does_not_start_the_sweeper_in_test_env(settings, monkeypatch):
    called = []
    monkeypatch.setattr(sweeper, "run_forever", lambda *a, **k: called.append(1))
    with TestClient(build_web_app(settings)):
        pass
    assert called == []


# --- /readyz -------------------------------------------------------------------------------

def test_readyz_reports_the_four_fields(client, app):
    r = client.get("/readyz")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "used_bytes": 0, "quota_bytes": app.state.settings.quota_bytes,
                        "last_sweep_at": None}
    app.state.last_sweep_at = "2026-12-14T03:00:00Z"
    assert client.get("/readyz").json()["last_sweep_at"] == "2026-12-14T03:00:00Z"


def test_readyz_503_when_full(small_quota_client):
    r = small_quota_client.post("/api/v1/uploads", json={"size": 10})
    assert r.status_code == 201
    small_quota_client.put(f"/api/v1/uploads/{r.json()['id']}?offset=0", content=b"x" * 10, headers=OCTETS)
    r = small_quota_client.get("/readyz")
    assert r.status_code == 503 and r.json()["ok"] is False
    assert set(r.json()) == {"ok", "used_bytes", "quota_bytes", "last_sweep_at"}


def test_readyz_503_when_database_not_writable(client, settings, monkeypatch):
    from drop.server import db

    real = db.connect

    def quick(path):  # give up on the lock after 50 ms instead of the production 5 s
        c = real(path)
        c.execute("PRAGMA busy_timeout=50")
        return c

    monkeypatch.setattr(db, "connect", quick)
    blocker = sqlite3.connect(settings.data_dir / "drop.db", isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")  # holds the write lock
    try:
        r = client.get("/readyz")
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert r.status_code == 503 and r.json()["ok"] is False
    assert set(r.json()) == {"ok", "used_bytes", "quota_bytes", "last_sweep_at"}
    assert client.get("/readyz").status_code == 200


def test_readyz_leaves_no_trace_and_needs_no_owner(access_client, settings):
    assert access_client.get("/readyz").status_code == 200
    c = sqlite3.connect(settings.data_dir / "drop.db")
    assert c.execute("SELECT count(*) FROM schema_version WHERE version < 1").fetchone()[0] == 0
    c.close()


def test_readyz_is_not_answered_by_the_static_fallback(settings, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>")
    with TestClient(build_web_app(replace(settings, web_dist=dist))) as c:
        assert c.get("/readyz").json()["ok"] is True


# --- fix round 1 ---------------------------------------------------------------------------

def _age_blob(conn, h, delta=timedelta(hours=2)):
    conn.execute("UPDATE blobs SET created_at = ? WHERE sha256 = ?", (to_iso(now_utc() - delta), h))


def _post_file(dclient, h, size):
    return dclient.post("/api/v1/items", json={"kind": "file", "entries": [
        {"path": "a.bin", "sha256": h, "size": size, "mime": "application/octet-stream"}]})


def test_refinished_old_unreferenced_blob_survives_sweep(dclient, upload_bytes, conn, blobs, events):
    h = upload_bytes(dclient, b"again")
    _age_blob(conn, h)
    assert upload_bytes(dclient, b"again") == h  # the same content finished again, now
    assert sweep(conn, blobs, events, now_utc())["blobs_deleted"] == 0
    assert blobs.exists(h) and conn.execute("SELECT count(*) FROM blobs").fetchone()[0] == 1
    assert _post_file(dclient, h, 5).status_code == 201


def test_blob_reported_present_by_check_survives_sweep(dclient, upload_bytes, conn, blobs, events):
    h = upload_bytes(dclient, b"checked")
    _age_blob(conn, h)
    assert dclient.post("/api/v1/blobs/check", json={"sha256": [h]}).json() == {"present": [h]}
    assert sweep(conn, blobs, events, now_utc())["blobs_deleted"] == 0
    assert _post_file(dclient, h, 7).status_code == 201


def test_symlinked_shard_directories_are_not_followed(conn, blobs, events, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    h = hashlib.sha256(b"far").hexdigest()
    victim = outside / h
    victim.write_bytes(b"far")
    os.utime(victim, (0, 0))
    blobs.root.mkdir(parents=True, exist_ok=True)
    (blobs.root / "ab").symlink_to(outside, target_is_directory=True)
    real = blobs.root / "cd"
    real.mkdir()
    (real / "ef").symlink_to(outside, target_is_directory=True)
    (real / "01").mkdir()
    (real / "01" / h).symlink_to(victim)
    sweep(conn, blobs, events, NOW)
    assert victim.exists() and (real / "01" / h).is_symlink()


def test_run_forever_logs_and_retries_when_connect_fails(settings, conn, blobs, monkeypatch,
                                                         caplog):
    from drop.server import db

    monkeypatch.setattr(sweeper, "FIRST_SWEEP_DELAY_S", 0)
    monkeypatch.setattr(sweeper, "SNAPSHOT_AFTER_HOUR", 24)  # no real snapshot
    real = db.connect
    attempts = []

    def flaky(path):
        attempts.append(1)
        if len(attempts) == 1:
            raise sqlite3.OperationalError("unable to open database file")
        return real(path)

    monkeypatch.setattr(sweeper.db, "connect", flaky)
    state = _state(settings, blobs)

    async def main():
        task = asyncio.create_task(sweeper.run_forever(state, interval_s=0.05))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if getattr(state, "last_sweep_at", None):
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert len(attempts) >= 2 and state.last_sweep_at
    assert "database" in caplog.text


def test_item_expiring_exactly_now_is_expired(conn, blobs, events):
    # The boundary matches the brief: `expires_at <= now` expires.
    make_item(conn, created=NOW - timedelta(days=30), expires=NOW)
    assert sweep(conn, blobs, events, NOW)["expired"] == 1


def test_unexpired_item_survives(conn, blobs, events):
    i = make_item(conn, created=NOW, expires=NOW + timedelta(seconds=1))
    assert sweep(conn, blobs, events, NOW)["expired"] == 0
    assert conn.execute("SELECT deleted_at FROM items WHERE id=?", (i,)).fetchone()[0] is None


def test_pinned_item_with_past_expiry_is_not_expired(conn, blobs, events):
    i = make_item(conn, created=NOW - timedelta(days=40), expires=NOW - timedelta(days=1),
                  pinned=True)
    assert sweep(conn, blobs, events, NOW)["expired"] == 0
    assert conn.execute("SELECT deleted_at FROM items WHERE id=?", (i,)).fetchone()[0] is None


def test_run_forever_reopens_its_connection_after_a_failed_sweep(settings, conn, blobs,
                                                                monkeypatch):
    monkeypatch.setattr(sweeper, "FIRST_SWEEP_DELAY_S", 0)
    monkeypatch.setattr(sweeper, "SNAPSHOT_AFTER_HOUR", 24)  # no real snapshot
    real_connect, real_sweep = sweeper.db.connect, sweeper.sweep
    opened, seen = [], []

    def connect(path):
        opened.append(real_connect(path))
        return opened[-1]

    def flaky(c, *a, **k):
        seen.append(c)
        if len(seen) == 1:
            raise sqlite3.OperationalError("disk I/O error")
        return real_sweep(c, *a, **k)

    monkeypatch.setattr(sweeper.db, "connect", connect)
    monkeypatch.setattr(sweeper, "sweep", flaky)
    state = _state(settings, blobs)

    async def main():
        task = asyncio.create_task(sweeper.run_forever(state, interval_s=0.05))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if getattr(state, "last_sweep_at", None):
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert state.last_sweep_at
    assert len(opened) == 2 and seen[0] is opened[0] and seen[1] is opened[1]
    with pytest.raises(sqlite3.ProgrammingError):  # the failed sweep's connection was closed
        opened[0].execute("SELECT 1")
