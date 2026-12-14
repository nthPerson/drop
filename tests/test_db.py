def test_migrate_is_idempotent(tmp_path):
    from drop.server import db
    c = db.connect(tmp_path / "d.db")
    assert db.migrate(c) == 1
    assert db.migrate(c) == 1
    names = {r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"devices","blobs","uploads","items","item_entries","events","schema_version"} <= names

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
