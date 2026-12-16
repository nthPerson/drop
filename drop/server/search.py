"""Text search over the feed: an FTS5 `trigram` index when SQLite has one, `LIKE` otherwise.

A query is untrusted. `parse_query` bounds it and splits it into words; every word must occur,
literally, in the title, the text or one entry's path of an item. In `"fts"` mode the words reach
FTS5 only as double-quoted phrases (a `"` inside doubled), so no FTS5 syntax (`OR`, `NEAR`, `*`,
`^`, `col:`) means anything; the string is always bound, never formatted into SQL. A word shorter
than `FTS_MIN` characters has no trigram, so a query holding one runs on `LIKE` as a whole.

The index lives in the same database and is written in the same transaction as its item. It is
checked against the live items at every start (`ensure_index`, from `db.migrate`) and rebuilt
when the two differ: after a rollback to a version that did not maintain it, or a restore.
A deleted item is never found in either mode: every list query also requires `deleted_at IS NULL`.
"""

import logging
import sqlite3
import time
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
_CREATE = (
    f"CREATE VIRTUAL TABLE IF NOT EXISTS {TABLE} USING fts5("
    f"item_id UNINDEXED, title, body, names, {_TOKENIZE})"
)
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


def ensure_index(conn: sqlite3.Connection) -> Mode:
    """Decide the mode for this process and bring the index in step with the live items,
    rebuilding it when they differ. Safe to repeat; never raises for an SQLite error (the mode
    is then `"like"`)."""
    global _mode
    started = time.monotonic()
    rebuilt, count = False, 0
    new_mode: Mode = "like"
    if _fts_works(conn):
        try:
            with db.tx(conn):
                conn.execute(_CREATE)
                if not _in_step(conn):
                    conn.execute(f"DELETE FROM {TABLE}")
                    conn.execute(_ROWS)
                    rebuilt = True
                count = conn.execute(f"SELECT count(*) FROM {TABLE}").fetchone()[0]
            new_mode = "fts"
        except sqlite3.Error as exc:
            # The type only: an SQLite message can quote what it failed on.
            log.error("search index unavailable (%s); searching without it",
                      type(exc).__name__)
            rebuilt, count = False, 0
    _mode = new_mode
    log.info("search index: mode=%s rebuilt=%s items=%d ms=%d", new_mode, rebuilt, count,
             round((time.monotonic() - started) * 1000))
    return new_mode


def index_item_tx(conn: sqlite3.Connection, item_id: str) -> None:
    """Index one stored item from its row and entries; inside the caller's transaction."""
    if _mode == "fts":
        conn.execute(f"{_ROWS} AND i.id = ?", (item_id,))


def forget_tx(conn: sqlite3.Connection, item_ids: list[str]) -> None:
    """Drop these items' rows; inside the caller's transaction."""
    if _mode != "fts" or not item_ids:
        return
    for i in range(0, len(item_ids), 500):
        batch = item_ids[i : i + 500]
        conn.execute(
            f"DELETE FROM {TABLE} WHERE item_id IN ({','.join('?' * len(batch))})", batch)


def prune_tx(conn: sqlite3.Connection) -> None:
    """Drop every row whose item is not live; inside the caller's transaction."""
    if _mode == "fts":
        conn.execute(
            f"DELETE FROM {TABLE} WHERE item_id NOT IN"
            " (SELECT id FROM items WHERE deleted_at IS NULL)"
        )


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
    if _mode == "fts" and all(len(t) >= FTS_MIN for t in terms):
        return (f"i.id IN (SELECT item_id FROM {TABLE} WHERE {TABLE} MATCH ?)",
                [fts_expression(terms)])
    params: list[str] = []
    for t in terms:
        params += [like(t)] * 3
    return " AND ".join([_LIKE_ONE] * len(terms)), params
