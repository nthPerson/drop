import pytest

from drop.common.timeutil import now_utc
from drop.server import db, sweeper
from tests.test_sweeper import make_item


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DROP_ENV", "test")
    monkeypatch.setenv("DROP_AUTH_MODE", "dev")
    monkeypatch.setenv("DROP_DATA_DIR", str(tmp_path))
    conn = db.connect(tmp_path / "drop.db")
    db.migrate(conn)
    yield conn
    conn.close()


def _deleted(conn, item_id):
    return conn.execute("SELECT deleted_at FROM items WHERE id=?", (item_id,)).fetchone()[0]


def test_expire_item_soft_deletes_it_and_logs_the_event(env, capsys):
    now = now_utc()
    item = make_item(env, created=now, expires=None)
    other = make_item(env, created=now, expires=None)
    assert sweeper.main(["--expire-item", item]) == 0
    assert _deleted(env, item) is not None
    assert _deleted(env, other) is None
    row = env.execute("SELECT type, item_id FROM events").fetchone()
    assert (row[0], row[1]) == ("item.expired", item)
    assert capsys.readouterr().out.count("\n") == 1


@pytest.mark.parametrize("state", ["missing", "deleted", "pinned"])
def test_expire_item_refuses_with_exit_2(env, capsys, state):
    now = now_utc()
    item = "01HZZZZZZZZZZZZZZZZZZZZZZZ"
    if state != "missing":
        item = make_item(env, created=now, expires=None, pinned=state == "pinned",
                         deleted=now if state == "deleted" else None)
    before = env.execute("SELECT deleted_at, pinned_at, expires_at FROM items").fetchall()
    assert sweeper.main(["--expire-item", item]) == 2
    assert capsys.readouterr().out.startswith("cannot expire")
    assert env.execute("SELECT deleted_at, pinned_at, expires_at FROM items").fetchall() == before
    assert env.execute("SELECT count(*) FROM events").fetchone()[0] == 0
