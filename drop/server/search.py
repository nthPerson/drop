"""Text search over the feed: an FTS5 `trigram` index when SQLite has one, `LIKE` otherwise.

A query is untrusted. `parse_query` bounds it and splits it into words; every word must occur,
literally, in the title, the text or one entry's path of an item. In `"fts"` mode the words reach
FTS5 only as double-quoted phrases (a `"` inside doubled), so no FTS5 syntax (`OR`, `NEAR`, `*`,
`^`, `col:`) means anything; the string is always bound, never formatted into SQL. A word shorter
than `FTS_MIN` characters has no trigram, so a query holding one runs on `LIKE` as a whole.

The index lives in the same database and is written in the same transaction as its item. It is
checked at every start (`ensure_index`, from `db.migrate`): its shape, FTS5's own integrity check
and a sample of lookups, then against the live items. It is dropped and rebuilt when any of these
fails: after damage, a rollback to a version that did not maintain it, or a restore.
A deleted item is never found in either mode: every list query also requires `deleted_at IS NULL`.

The index is derived data: no fault in it may fail the write it follows. Each index write runs in
a savepoint; on an error the process gives the index up (`like` until the next start, whose check
repairs it) and `IndexLost` rolls back the caller's whole transaction, which the caller
(`retry_without_index`) runs once more, now without the index. A search the index fails is
answered once more on `LIKE`.
"""

import logging
import sqlite3
import time
from collections.abc import Callable
from typing import Literal

from drop.common.paths import has_unsafe_chars
from drop.server import db
from drop.server.errors import ApiError

log = logging.getLogger("drop.search")

QUERY_MAX = 200
MAX_WORDS = 8
FTS_MIN = 3
# A changed definition gets a new name, never an ALTER: an older or newer version's table is
# left alone, and this one is checked against the items at every start.
TABLE = "item_search_v1"

Mode = Literal["fts", "like"]

_TOKENIZE = "tokenize='trigram case_sensitive 0'"
# Also the text SQLite keeps for the table in `sqlite_master`: anything else there is not ours.
_CREATE = (
    f"CREATE VIRTUAL TABLE {TABLE} USING fts5("
    f"item_id UNINDEXED, title, body, names, {_TOKENIZE})"
)
# FTS5's own tables for TABLE, as `TABLE_<suffix>`.
_SHADOWS = ("data", "idx", "content", "docsize", "config")
# The `version` FTS5 needs in `_config` before it will open (and so drop) a table.
_FORMAT = 4
# How many of the index's newest and of its oldest rows the start check looks up.
_SAMPLE = 8
# One row per live item: its title, its text and its entries' paths, one per line in `idx` order.
_ROWS = (
    f"INSERT INTO {TABLE} (item_id, title, body, names)"
    " SELECT i.id, i.title, i.body_text,"
    " (SELECT group_concat(rel_path, char(10)) FROM"
    "   (SELECT e.rel_path FROM item_entries e WHERE e.item_id = i.id ORDER BY e.idx))"
    " FROM items i WHERE i.deleted_at IS NULL"
)
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")

_mode: Mode = "like"  # one uvicorn worker: one process-wide value, set by `ensure_index`


def _bad(message: str) -> ApiError:
    return ApiError(422, "bad_q", message)


def parse_query(raw: str) -> tuple[str, ...]:
    """The words of a search, in order, without empty words or repeats (ASCII case ignored; the
    first spelling is kept). 422 `bad_q` for anything out of bounds."""
    if not isinstance(raw, str):
        raise _bad(f"A search is 1 to {QUERY_MAX} characters.")
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError:
        raise _bad("A search has no control characters.") from None
    text = raw.strip()
    if not 1 <= len(text) <= QUERY_MAX:
        raise _bad(f"A search is 1 to {QUERY_MAX} characters.")
    # Whitespace (tabs and line breaks too, as str.split sees it) only separates words; any
    # control or bidi character left inside a word is refused.
    words: list[str] = []
    seen: set[str] = set()
    for word in text.split():
        if has_unsafe_chars(word):
            raise _bad("A search has no control characters.")
        key = word.translate(_ASCII_LOWER)
        if key not in seen:
            seen.add(key)
            words.append(word)
    if len(words) > MAX_WORDS:
        raise _bad(f"A search has at most {MAX_WORDS} words.")
    return tuple(words)


def mode() -> Mode:
    """`"fts"` or `"like"`: what `ensure_index` last decided for this process."""
    return _mode


def _fts_works(conn: sqlite3.Connection) -> bool:
    """True when this SQLite has FTS5 and its trigram tokenizer. Touches nothing but `temp`."""
    try:
        conn.execute(f"CREATE VIRTUAL TABLE temp.fts_probe USING fts5(x, {_TOKENIZE})")
    except sqlite3.OperationalError:
        return False
    try:
        conn.execute("DROP TABLE temp.fts_probe")
    except sqlite3.OperationalError:
        return False
    return True


def _in_step(conn: sqlite3.Connection) -> bool:
    """The index holds exactly the live items, each once. Equal counts and no live item missing
    prove it; the newest id is checked too, cheaply."""
    indexed = tuple(conn.execute(f"SELECT count(*), max(item_id) FROM {TABLE}").fetchone())
    live = tuple(conn.execute(
        "SELECT count(*), max(id) FROM items WHERE deleted_at IS NULL").fetchone())
    if indexed != live:
        return False
    missing = conn.execute(
        f"SELECT EXISTS (SELECT 1 FROM items WHERE deleted_at IS NULL"
        f" AND id NOT IN (SELECT item_id FROM {TABLE}))"
    ).fetchone()[0]
    return not missing


def _finds_its_rows(conn: sqlite3.Connection) -> bool:
    """Lookups find a sample of the index's own rows by their first three characters. FTS5's
    integrity check passes an index whose `_idx` lost its rows, though no lookup then finds
    anything."""
    for order in ("DESC", "ASC"):
        rows = conn.execute(f"SELECT rowid, body, title, names FROM {TABLE}"
                            f" ORDER BY rowid {order} LIMIT {_SAMPLE}").fetchall()
        for rowid, *texts in rows:
            word = next((t[:FTS_MIN] for t in texts
                         if isinstance(t, str) and len(t) >= FTS_MIN), None)
            if word is None:
                continue
            if not conn.execute(
                f"SELECT EXISTS (SELECT 1 FROM {TABLE} WHERE {TABLE} MATCH ? AND rowid = ?)",
                (fts_expression((word,)), rowid),
            ).fetchone()[0]:
                return False
    return True


def _sound(conn: sqlite3.Connection) -> bool:
    """The table is absent, or it is this version's index and FTS5 finds it whole. Reads only,
    but for the integrity check's own short transaction; False on any SQLite error."""
    row = conn.execute("SELECT type, sql FROM sqlite_master WHERE name = ?", (TABLE,)).fetchone()
    if row is None:
        return True
    if tuple(row) != ("table", _CREATE):
        return False
    try:
        with db.tx(conn):
            conn.execute(f"INSERT INTO {TABLE}({TABLE}) VALUES('integrity-check')")
        return _finds_its_rows(conn)
    except sqlite3.DatabaseError:
        return False


def _drop(conn: sqlite3.Connection) -> None:
    """Drops the index and its shadow tables, nothing else; inside the caller's transaction.
    When FTS5 cannot open the table (its `_config` is gone or unreadable) it cannot drop it
    either: a stand-in `_config` replaces only that one, and FTS5 then opens and drops it. (With
    the other shadow tables gone too, SQLite 3.46 still cannot open it.) Some damage, such as lost
    `_data` rows on SQLite 3.46, still refuses: the caller's transaction then rolls back."""
    try:
        conn.execute(f"DROP TABLE IF EXISTS {TABLE}")
    except sqlite3.DatabaseError:
        if not conn.in_transaction:
            raise
        conn.execute(f"DROP TABLE IF EXISTS {TABLE}_config")
        conn.execute(f"CREATE TABLE {TABLE}_config (k PRIMARY KEY, v) WITHOUT ROWID")
        conn.execute(f"INSERT INTO {TABLE}_config (k, v) VALUES ('version', ?)", (_FORMAT,))
        conn.execute(f"DROP TABLE {TABLE}")
    for suffix in _SHADOWS:  # left by a foreign table of the same name, or by the stand-in
        conn.execute(f"DROP TABLE IF EXISTS {TABLE}_{suffix}")


def ensure_index(conn: sqlite3.Connection) -> Mode:
    """Decide the mode for this process and bring the index in step with the live items:
    dropped and rebuilt when it is foreign or damaged (`repaired`) or behind the items. Safe to
    repeat; never raises for an SQLite error (the mode is then `"like"`). Touches no table but
    the index and its shadow tables, and those only in one transaction."""
    global _mode
    started = time.monotonic()
    rebuilt, repaired, count = False, False, 0
    new_mode: Mode = "like"
    if _fts_works(conn):
        try:
            repaired = not _sound(conn)
            with db.tx(conn):
                exists = conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?",
                                      (TABLE,)).fetchone() is not None
                if repaired or not exists or not _in_step(conn):
                    _drop(conn)
                    conn.execute(_CREATE)
                    conn.execute(_ROWS)
                    rebuilt = True
                count = conn.execute(f"SELECT count(*) FROM {TABLE}").fetchone()[0]
            new_mode = "fts"
        except sqlite3.Error as exc:
            # The type only: an SQLite message can quote what it failed on.
            log.error("search index unavailable (%s); searching without it",
                      type(exc).__name__)
            rebuilt, repaired, count = False, False, 0
    _mode = new_mode
    log.info("search index: mode=%s rebuilt=%s items=%d ms=%d repaired=%s", new_mode, rebuilt,
             count, round((time.monotonic() - started) * 1000), repaired)
    return new_mode


class IndexLost(Exception):
    """An index write failed and SQLite rolled back the caller's whole transaction with it. The
    process is on `like` now: run the write once more (`retry_without_index`)."""


def give_up(exc: BaseException) -> None:
    """The index failed under a write or a search: the process runs on `like` until the next
    start, whose check repairs the index. Logs the error's type only (its message can quote
    text)."""
    global _mode
    if _mode == "fts":
        _mode = "like"
        log.error("search index failed (%s); searching without it until the next start",
                  type(exc).__name__)


def _write(conn: sqlite3.Connection, sql: str, params: tuple | list = ()) -> None:
    """One index write in its own savepoint, inside the caller's transaction. On an error the
    index is given up and `IndexLost` ends the caller's transaction, to be run again without the
    index: rolling back to the savepoint is not enough (on SQLite 3.50 a statement after it can
    still fail on the damaged table, and some damage ends the transaction itself)."""
    try:
        conn.execute("SAVEPOINT search_index")
        conn.execute(sql, params)
        # FTS5 keeps what a statement wrote in memory until the next savepoint or the COMMIT. This
        # one makes it write (and merge) now, so a fault there is caught here, not at COMMIT.
        conn.execute("SAVEPOINT search_flush")
        conn.execute("RELEASE search_flush")
        conn.execute("RELEASE search_index")
    except sqlite3.DatabaseError as exc:
        give_up(exc)
        raise IndexLost from None


def retry_without_index[T](write: Callable[[], T]) -> T:
    """Runs `write` (one transaction that also writes the index) and, when the index took that
    transaction down with it, once more: the process is then on `like` and leaves the index
    out."""
    try:
        return write()
    except IndexLost:
        return write()


def index_item_tx(conn: sqlite3.Connection, item_id: str) -> None:
    """Index one stored item from its row and entries; inside the caller's transaction."""
    if _mode == "fts":
        _write(conn, f"{_ROWS} AND i.id = ?", (item_id,))


def forget_tx(conn: sqlite3.Connection, item_ids: list[str]) -> None:
    """Drop these items' rows; inside the caller's transaction."""
    for i in range(0, len(item_ids), 500):
        if _mode != "fts":
            return
        batch = item_ids[i : i + 500]
        _write(conn, f"DELETE FROM {TABLE} WHERE item_id IN ({','.join('?' * len(batch))})",
               batch)


def prune_tx(conn: sqlite3.Connection) -> None:
    """Drop every row whose item is not live; inside the caller's transaction."""
    if _mode == "fts":
        _write(conn, f"DELETE FROM {TABLE} WHERE item_id NOT IN"
                     " (SELECT id FROM items WHERE deleted_at IS NULL)")


def uses_index(terms: tuple[str, ...]) -> bool:
    """`where(terms)` asks the index (rather than `LIKE`) in this process's current mode."""
    return bool(terms) and _mode == "fts" and all(len(t) >= FTS_MIN for t in terms)


def answered[T](run: Callable[[], T], terms: tuple[str, ...]) -> T:
    """`run()`, a query built through `where(terms)`; when the index fails under it, the index
    is given up and `run()` answers once more on `LIKE`."""
    asked = uses_index(terms)
    try:
        return run()
    except sqlite3.DatabaseError as exc:
        if not asked:
            raise
        give_up(exc)
        return run()


def like(text: str) -> str:
    """`text` as a LIKE pattern for "contains", its wildcards escaped with `\\`."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


_LIKE_ONE = (
    "(i.title LIKE ? ESCAPE '\\' OR i.body_text LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1"
    " FROM item_entries e WHERE e.item_id = i.id AND e.rel_path LIKE ? ESCAPE '\\'))"
)


def fts_expression(terms: tuple[str, ...]) -> str:
    """The FTS5 query for `terms`: an implicit AND of literal phrases."""
    return " ".join('"' + t.replace('"', '""') + '"' for t in terms)


def where(terms: tuple[str, ...]) -> tuple[str, list[str]]:
    """The SQL condition (on `items i`) for "every term occurs", and its parameters."""
    if not terms:
        raise ValueError("no search terms")
    if uses_index(terms):
        return (f"i.id IN (SELECT item_id FROM {TABLE} WHERE {TABLE} MATCH ?)",
                [fts_expression(terms)])
    params: list[str] = []
    for t in terms:
        params += [like(t)] * 3
    return " AND ".join([_LIKE_ONE] * len(terms)), params
