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
