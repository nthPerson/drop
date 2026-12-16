import pytest


def test_migrate_is_idempotent(tmp_path):
    from drop.server import db
    c = db.connect(tmp_path / "d.db")
    latest = max(version for version, _ in db._migration_files())
    assert latest >= 2
    assert db.migrate(c) == latest
    assert db.migrate(c) == latest
    names = {r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"devices","blobs","uploads","items","item_entries","events","schema_version",
            "enroll_codes", "deliveries", "item_seen", "push_keys",
            "push_subscriptions"} <= names

def test_pragmas(conn):
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1

def test_tx_rolls_back(conn):
    import pytest

    from drop.server import db
    with pytest.raises(RuntimeError), db.tx(conn):
        conn.execute("INSERT INTO blobs VALUES ('a', 1, 'x')")
        raise RuntimeError
    assert conn.execute("SELECT count(*) FROM blobs").fetchone()[0] == 0


def test_get_conn_sync_and_async_handlers(app, client):
    import sqlite3
    from typing import Annotated

    import pytest
    from fastapi import Depends

    from drop.server import db

    seen = []

    @app.get("/t/sync")
    def sync_route(c: Annotated[sqlite3.Connection, Depends(db.get_conn)]):
        seen.append(c)
        return {"n": c.execute("SELECT count(*) FROM blobs").fetchone()[0]}

    @app.get("/t/async")
    async def async_route(c: Annotated[sqlite3.Connection, Depends(db.get_conn)]):
        seen.append(c)
        return {"n": c.execute("SELECT count(*) FROM blobs").fetchone()[0]}

    for path in ("/t/sync", "/t/async"):
        assert client.get(path).json() == {"n": 0}
    assert len(seen) == 2
    for c in seen:
        with pytest.raises(sqlite3.ProgrammingError):
            c.execute("SELECT 1")


def test_migrate_failure_rolls_back(tmp_path, monkeypatch):
    import pytest

    from drop.server import db

    c = db.connect(tmp_path / "d.db")
    monkeypatch.setattr(
        db, "_migration_files", lambda: [(1, "CREATE TABLE a (x);"), (2, "CREATE TABLE bad (")]
    )
    with pytest.raises(Exception):  # noqa: B017
        db.migrate(c)
    assert not c.in_transaction
    assert c.execute("SELECT max(version) FROM schema_version").fetchone()[0] == 1


def _deferred_fk_violation(c):
    """A write whose COMMIT fails: a deferred foreign key is checked only at COMMIT."""
    c.execute("INSERT INTO k VALUES (42)")


@pytest.fixture
def conn(conn):
    conn.execute("CREATE TABLE p (id INTEGER PRIMARY KEY)")
    conn.execute("CREATE TABLE k (pid INTEGER REFERENCES p(id) DEFERRABLE INITIALLY DEFERRED)")
    return conn


def test_tx_rolls_back_when_commit_fails(settings, conn):
    import sqlite3

    import pytest

    from drop.server import db

    with pytest.raises(sqlite3.IntegrityError), db.tx(conn):
        _deferred_fk_violation(conn)
    assert not conn.in_transaction
    other = sqlite3.connect(settings.data_dir / "drop.db", isolation_level=None, timeout=0.05)
    try:
        other.execute("BEGIN IMMEDIATE")  # the write lock was released
        other.execute("ROLLBACK")
    finally:
        other.close()
    assert conn.execute("SELECT count(*) FROM k").fetchone()[0] == 0


def test_event_log_tx_rolls_back_and_does_not_notify_when_commit_fails(conn):
    import sqlite3

    import pytest

    from drop.server.events import Broker, EventLog

    broker = Broker()
    log = EventLog(conn, broker)
    before = broker.generation
    with pytest.raises(sqlite3.IntegrityError), log.tx():
        log.append("item.created", item_id="x")
        _deferred_fk_violation(conn)
    assert not conn.in_transaction
    assert broker.generation == before
    assert log.since(0) == []


def _db_before_0004(tmp_path, monkeypatch, rows):
    """A database at schema 3 holding `rows` (name, kind, revoked, id or None for a new one),
    inserted oldest first; the ids by name, and the full list of migrations."""
    from drop.common.ids import new_id
    from drop.server import db

    every = db._migration_files()
    c = db.connect(tmp_path / "d.db")
    monkeypatch.setattr(db, "_migration_files", lambda: [m for m in every if m[0] <= 3])
    assert db.migrate(c) == 3
    ids = {}
    for name, kind, revoked, id_ in rows:
        ids[name] = id_ or new_id()  # ids are ULIDs: each later than the one before
        c.execute("INSERT INTO devices (id, name, kind, created_at, revoked_at) VALUES"
                  " (?, ?, ?, '2026-12-01T00:00:00Z', ?)",
                  (ids[name], name, kind, "2026-12-02T00:00:00Z" if revoked else None))
    monkeypatch.setattr(db, "_migration_files", lambda: every)
    return c, ids, every


def test_0004_renames_colliding_non_machines(tmp_path, monkeypatch):
    import sqlite3

    from drop.common.ids import new_id
    from drop.server import db

    c, ids, every = _db_before_0004(tmp_path, monkeypatch, [
        ("box", "machine", False, None), ("Box", "browser", False, None),
        ("pad", "browser", True, None), ("PAD", "phone", False, None),
        ("solo", "browser", False, None)])
    assert db.migrate(c) == max(v for v, _ in every)
    names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM devices")}
    assert names == {ids["box"]: "box", ids["Box"]: f"Box ({ids['Box'][-4:]})",
                     ids["pad"]: "pad", ids["PAD"]: f"PAD ({ids['PAD'][-4:]})",
                     ids["solo"]: "solo"}
    assert c.execute("SELECT count(*) FROM devices").fetchone()[0] == 5
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO devices (id, name, kind, created_at) VALUES (?, 'BOX', 'browser',"
                  " '2026-12-03T00:00:00Z')", (new_id(),))


def test_0004_builds_its_index_on_anything_m1_could_hold(tmp_path, monkeypatch):
    """M1 let the owner rename a machine to any text and matched enrolment names exactly, so
    machines can collide too; three or more rows can collide; a short suffix can itself be
    taken. Every name ends up unique ignoring case, and no row is lost."""
    from drop.common.ids import new_id
    from drop.server import db

    older_tab, tab = new_id(), new_id()
    base = new_id()[:21]  # ids in order whose last four characters are alike for CAM and cam
    c, ids, every = _db_before_0004(tmp_path, monkeypatch, [
        # M1: thinkpad renamed Thinkpad in the web app, then enrolled again as thinkpad
        ("Thinkpad", "machine", False, None), ("thinkpad", "machine", False, None),
        # the same, the older one since revoked, and a browser and a phone on the name too
        ("Desk", "machine", True, None), ("DESK", "machine", False, None),
        ("desk", "browser", False, None),
        # three browsers, the oldest keeps its name
        ("Pixel", "browser", False, None), ("PIXEL", "browser", True, None),
        ("pixel", "phone", False, None),
        # a short suffix that is already somebody's name
        ("Tab", "browser", False, older_tab), (f"tab ({tab[-4:]})", "browser", False, None),
        ("TAB", "browser", False, tab),
        # two rows whose ids end alike, so their short suffixes would collide
        ("Cam", "browser", False, base + "0ZZZZ"), ("CAM", "browser", False, base + "1AAAA"),
        ("cam", "phone", False, base + "2AAAA")])
    assert db.migrate(c) == max(v for v, _ in every)
    names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM devices")}

    def short(n):
        return f"{n} ({ids[n][-4:]})"

    assert names == {
        # a lower-case machine name is the one a CLI stored at enrolment: it is kept
        ids["Thinkpad"]: short("Thinkpad"), ids["thinkpad"]: "thinkpad",
        ids["Desk"]: "Desk", ids["DESK"]: short("DESK"), ids["desk"]: short("desk"),
        ids["Pixel"]: "Pixel", ids["PIXEL"]: short("PIXEL"), ids["pixel"]: short("pixel"),
        ids["Tab"]: "Tab", ids[f"tab ({tab[-4:]})"]: f"tab ({tab[-4:]})",
        ids["TAB"]: f"TAB ({tab})",
        ids["Cam"]: "Cam", ids["CAM"]: f"CAM ({ids['CAM']})", ids["cam"]: f"cam ({ids['cam']})",
    }
    assert len({n.lower() for n in names.values()}) == len(names) == 14
    assert c.execute("SELECT name FROM sqlite_master WHERE name = 'devices_name_nocase'"
                     ).fetchone() is not None
    assert c.execute("SELECT count(*) FROM sqlite_temp_master").fetchone()[0] == 0


def _db_at_4(tmp_path, monkeypatch, name):
    """A database at schema 4, as M2 left it, and the full list of migrations."""
    from drop.server import db

    every = db._migration_files()
    c = db.connect(tmp_path / name)
    monkeypatch.setattr(db, "_migration_files", lambda: [m for m in every if m[0] <= 4])
    assert db.migrate(c) == 4
    monkeypatch.setattr(db, "_migration_files", lambda: every)
    return c, max(v for v, _ in every)


def _add_device(c, name, kind="browser", id_=None):
    from drop.common.ids import new_id

    id_ = id_ or new_id()
    c.execute("INSERT INTO devices (id, name, kind, created_at) VALUES"
              " (?, ?, ?, '2026-12-01T00:00:00Z')", (id_, name, kind))
    return id_


def test_0005_suffixes_a_device_named_like_the_connector(tmp_path, monkeypatch):
    import sqlite3

    from drop.common.ids import new_id
    from drop.server import db

    # A browser on the connector's name (ignoring case) gets the short suffix.
    c, latest = _db_at_4(tmp_path, monkeypatch, "a.db")
    named = _add_device(c, "CLAUDE (claude.ai)")
    keep = _add_device(c, "lark-dev", "machine")
    c.execute("INSERT INTO items (id, kind, title, body_text, sender_device_id, origin,"
              " created_at, pinned_at) VALUES (?, 'text', '', 'x', ?, 'web',"
              " '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')", (new_id(), keep))
    assert db.migrate(c) == latest
    names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM devices")}
    assert names == {named: f"CLAUDE (claude.ai) ({named[-4:]})", keep: "lark-dev"}
    # An existing pin is not the connector's.
    rows = c.execute("SELECT pinned_at, pinned_by_device_id FROM items").fetchall()
    assert [(r[0] is not None, r[1]) for r in rows] == [(True, None)]
    assert "token_created_at" in {r["name"] for r in c.execute("PRAGMA table_info(devices)")}
    # One connector row, never two; the name is now free for it.
    c.execute("INSERT INTO devices (id, name, kind, created_at) VALUES"
              " (?, 'Claude (claude.ai)', 'connector', '2026-12-15T00:00:00Z')", (new_id(),))
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO devices (id, name, kind, created_at) VALUES"
                  " (?, 'Another', 'connector', '2026-12-15T00:00:00Z')", (new_id(),))
    assert c.execute("SELECT count(*) FROM sqlite_temp_master").fetchone()[0] == 0
    c.close()

    # When that short name is taken (ignoring case), the whole id is the suffix.
    c, latest = _db_at_4(tmp_path, monkeypatch, "b.db")
    named = _add_device(c, "claude (CLAUDE.AI)")
    short = _add_device(c, f"Claude (claude.ai) ({named[-4:].lower()})", "phone")
    assert db.migrate(c) == latest
    names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM devices")}
    assert names == {named: f"claude (CLAUDE.AI) ({named})",
                     short: f"Claude (claude.ai) ({named[-4:].lower()})"}
    assert c.execute("SELECT name FROM sqlite_master WHERE name = 'devices_one_connector'"
                     ).fetchone() is not None
    c.close()


def test_0005_leaves_other_names_alone(tmp_path, monkeypatch):
    from drop.server import db

    c, latest = _db_at_4(tmp_path, monkeypatch, "c.db")
    ids = {n: _add_device(c, n) for n in ("Claude", "Claude (claude.ai) at work",
                                          "Claude (claude.ai", "claude.ai")}
    revoked = _add_device(c, "Claude (Claude.AI)", "phone")
    c.execute("UPDATE devices SET revoked_at = '2026-12-02T00:00:00Z' WHERE id = ?", (revoked,))
    assert db.migrate(c) == latest
    names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM devices")}
    # A revoked device keeps its row but not the name: names stay unique across all of them.
    assert names == {**{i: n for n, i in ids.items()},
                     revoked: f"Claude (Claude.AI) ({revoked[-4:]})"}
    c.close()


def test_0007_suffixes_a_device_named_like_the_shortcut(tmp_path, monkeypatch):
    import sqlite3

    from drop.common.ids import new_id
    from drop.server import db

    c, latest = _db_at_4(tmp_path, monkeypatch, "s.db")
    named = _add_device(c, "IPHONE shortcut", "phone")
    keep = _add_device(c, "iPhone Shortcuts")
    assert db.migrate(c) == latest
    names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM devices")}
    assert names == {named: f"IPHONE shortcut ({named[-4:]})", keep: "iPhone Shortcuts"}
    assert c.execute("SELECT count(*) FROM shortcut_cloudflare").fetchone()[0] == 0
    c.execute("INSERT INTO devices (id, name, kind, created_at) VALUES"
              " (?, 'iPhone Shortcut', 'shortcut', '2026-12-15T00:00:00Z')", (new_id(),))
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO devices (id, name, kind, created_at) VALUES"
                  " (?, 'Another', 'shortcut', '2026-12-15T00:00:00Z')", (new_id(),))
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO shortcut_cloudflare VALUES (2, 'a', 'b', 'c')")
    assert c.execute("SELECT count(*) FROM sqlite_temp_master").fetchone()[0] == 0
    c.close()

    # When that short name is taken (ignoring case), the whole id is the suffix.
    c, latest = _db_at_4(tmp_path, monkeypatch, "t.db")
    named = _add_device(c, "iphone Shortcut")
    short = _add_device(c, f"IPHONE SHORTCUT ({named[-4:]})", "phone")
    assert db.migrate(c) == latest
    names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM devices")}
    assert names == {named: f"iphone Shortcut ({named})",
                     short: f"IPHONE SHORTCUT ({named[-4:]})"}
    c.close()


def test_0008_adds_push_prefs_defaulting_on(tmp_path, monkeypatch):
    from drop.server import db

    every = db._migration_files()
    c = db.connect(tmp_path / "p.db")
    monkeypatch.setattr(db, "_migration_files", lambda: [m for m in every if m[0] <= 7])
    assert db.migrate(c) == 7
    phone = _add_device(c, "iPhone", "phone")
    monkeypatch.setattr(db, "_migration_files", lambda: every)
    assert db.migrate(c) == max(v for v, _ in every)
    row = c.execute("SELECT push_arrivals, push_problems FROM devices WHERE id = ?",
                    (phone,)).fetchone()
    assert tuple(row) == (1, 1)
    # A row made after the migration without naming them is on too, and neither takes NULL.
    later = _add_device(c, "Laptop browser")
    assert tuple(c.execute("SELECT push_arrivals, push_problems FROM devices WHERE id = ?",
                           (later,)).fetchone()) == (1, 1)
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("UPDATE devices SET push_arrivals = NULL WHERE id = ?", (phone,))
    c.close()
