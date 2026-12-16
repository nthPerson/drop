"""Text search (`drop.server.search`): the query parser, both modes, and the FTS5 index following
the items through create, delete, expiry, purge, a rollback gap and a restore."""

import logging
import random
import sqlite3
from datetime import timedelta

import pytest

from drop.common.timeutil import now_utc, to_iso
from drop.server import db, items, search, sweeper
from drop.server.access import Identity
from drop.server.errors import ApiError


def _has_fts() -> bool:
    c = sqlite3.connect(":memory:")
    try:
        return search._fts_works(c)
    finally:
        c.close()


FTS = _has_fts()
needs_fts = pytest.mark.skipif(not FTS, reason="needs FTS5 trigram")
MODES = [pytest.param("fts", marks=needs_fts), "like"]
_REAL_PROBE = search._fts_works


def force(conn, monkeypatch, mode: str) -> None:
    """Put this process in `mode` through the probe, as a start would."""
    monkeypatch.setattr(search, "_fts_works",
                        _REAL_PROBE if mode == "fts" else (lambda _conn: False))
    assert search.ensure_index(conn) == mode == search.mode()


@pytest.fixture(params=MODES)
def mode(request, conn, monkeypatch):
    force(conn, monkeypatch, request.param)
    return request.param


@pytest.fixture
def post(conn, events, blobs, settings, device):
    identity = Identity(email="", device_id=device["id"])

    def post(text: str, **extra) -> str:
        return items.create_item(conn, events, blobs, settings, identity,
                                 {"kind": "text", "text": text, **extra})["id"]

    return post


def found(conn, q: str) -> set[str]:
    page, _ = items.list_items(conn, None, 100, items.ListFilters(terms=search.parse_query(q)))
    return {it["id"] for it in page}


def indexed(conn) -> list[str]:
    return sorted(r[0] for r in conn.execute(f"SELECT item_id FROM {search.TABLE}"))


def live(conn) -> list[str]:
    return sorted(r[0] for r in conn.execute("SELECT id FROM items WHERE deleted_at IS NULL"))


def _lower_ascii(s: str) -> str:
    return s.translate(search._ASCII_LOWER)


def reference(corpus: dict[str, tuple[str, str]], q: str) -> set[str]:
    """What a search must find: every word in the title or the text, ASCII case ignored."""
    words = [_lower_ascii(w) for w in search.parse_query(q)]
    return {i for i, (title, text) in corpus.items()
            if all(w in _lower_ascii(title) or w in _lower_ascii(text) for w in words)}


# --- parse_query --------------------------------------------------------------------------------


def test_parse_query_splits_dedupes_and_bounds():
    assert search.parse_query("  budget  2026 Budget\tplan BUDGET\n") == ("budget", "2026", "plan")
    assert search.parse_query("Ärger ärger") == ("Ärger", "ärger")  # ASCII case only
    assert search.parse_query("a\u00a0b") == ("a", "b")  # any Unicode space separates
    assert search.parse_query("a\x1fb\r\nc") == ("a", "b", "c")  # so do these, never a word
    assert search.parse_query("x" * 200) == ("x" * 200,)
    assert search.parse_query("  " + "x" * 200 + "  ") == ("x" * 200,)
    eight = " ".join(f"w{i}" for i in range(8))
    assert search.parse_query(eight) == tuple(eight.split())
    assert search.parse_query("a " * 9) == ("a",)  # repeats are not words


@pytest.mark.parametrize("raw,message", [
    ("", "A search is 1 to 200 characters."),
    ("   ", "A search is 1 to 200 characters."),
    ("x" * 201, "A search is 1 to 200 characters."),
    (" ".join(f"w{i}" for i in range(9)), "A search has at most 8 words."),
    ("a\x00b", "A search has no control characters."),
    ("a\x1bb", "A search has no control characters."),
    ("ok a\x08b", "A search has no control characters."),
    ("a\x7fb", "A search has no control characters."),
    ("abc\u202e", "A search has no control characters."),
    ("abc\u2066", "A search has no control characters."),
    ("a\ud800", "A search has no control characters."),
])
def test_parse_query_refuses(raw, message):
    with pytest.raises(ApiError) as caught:
        search.parse_query(raw)
    assert (caught.value.status, caught.value.code, caught.value.message) == (422, "bad_q", message)


# --- what a search finds ------------------------------------------------------------------------

HOSTILE = ['"', 'a"b', "abc*", "^abc", "-abc", "abc OR def", "NEAR(abc def)", "title:abc",
           "(abc", "AND", "%", "_", "\\", '"""', "abc AND NOT def", "{title body}:abc", "abc +",
           # past the ASCII: a 3-character phrase outside the BMP, punctuation alone, a
           # combining mark and a zero-width joiner
           "\U0001f600\U0001f600\U0001f600", "!!!", "...", "e\u0301e", "x\u200dyz"]
# Each string once as a text, plus look-alikes that must not match the literal strings.
OTHERS = ["abc", "def", "abcdef", "plain and simple", "x\U0001f600\U0001f600\U0001f600y",
          "\U0001f600\U0001f600", "it is NEAR", "a b"]


@pytest.mark.parametrize("q", HOSTILE)
def test_fts_syntax_is_literal(conn, post, mode, q):
    corpus = {post(text): ("", text) for text in HOSTILE + OTHERS}
    titled = post("zzz plain", title="abc")  # `title:abc` is no column filter
    corpus[titled] = ("abc", "zzz plain")
    want = reference(corpus, q)
    assert found(conn, q) == want
    own = next(i for i, (_, text) in corpus.items() if text == q)
    assert own in want


def test_short_words_use_like(conn, post, mode):
    xaby = post("xaby")
    post("xa by")
    assert found(conn, "ab") == {xaby}
    assert found(conn, "AB xab") == {xaby}  # one short word: the whole query on LIKE
    assert "MATCH" not in search.where(("ab", "xyz"))[0]
    assert ("MATCH" in search.where(("abc",))[0]) == (mode == "fts")


def test_modes_agree(conn, post, monkeypatch):
    """The escape corpus (moved from test_mcp_read) and words ANDed, in each mode there is."""
    pct = post("50% off")
    plain = post("500 off")
    slash = post("a\\b")
    under = post("x_y")
    xay = post("xay")
    titled = post("body", title="Fifty%")
    cases = {
        "50%": {pct}, "50": {pct, plain}, "\\": {slash}, "x_y": {under}, "_": {under},
        "FIFTY%": {titled}, "%": {pct, titled}, "xay": {xay},
        "off 500": {plain}, "OFF 50%": {pct}, "50 off": {pct, plain}, "x_y xay": set(),
        "body fifty": {titled}, "500 off missing": set(),
    }
    for m in ("fts", "like") if FTS else ("like",):
        force(conn, monkeypatch, m)
        assert {q: found(conn, q) for q in cases} == cases, m


def test_folder_entry_names_found(dclient, upload_bytes, mode):
    sha = upload_bytes(dclient, b"x")
    r = dclient.post("/api/v1/items", json={"kind": "dir", "entries": [
        {"path": "proj/src/budget-2026.xlsx", "sha256": sha, "size": 1},
        {"path": "proj/notes.txt", "sha256": sha, "size": 1}]})
    assert r.status_code == 201, r.text
    dclient.post("/api/v1/items", json={"kind": "text", "text": "no files here"})

    def ids(q):
        r = dclient.get("/api/v1/items", params={"q": q})
        assert r.status_code == 200, r.text
        return [i["id"] for i in r.json()["items"]]

    want = [r.json()["id"]]
    for q in ("budget", "BUDGET-2026", "src/budget", "proj", "notes budget", "xlsx"):
        assert ids(q) == want, q
    assert ids("notes.txt/proj") == []  # one entry's path, never two run together


@pytest.mark.parametrize("m", MODES)
def test_index_follows_create_delete_expire_purge(conn, events, post, monkeypatch, m):
    force(conn, monkeypatch, m)

    def in_step():
        if m == "fts":
            assert indexed(conn) == live(conn)

    kept = post("alphaword kept")
    deleted = post("alphaword deleted")
    expired = post("alphaword expired")
    purged = post("alphaword purged")
    in_step()
    assert found(conn, "alphaword") == {kept, deleted, expired, purged}

    items.delete_item(conn, events, deleted, now_utc())
    in_step()
    assert found(conn, "alphaword") == {kept, expired, purged}

    now = now_utc()
    conn.execute("UPDATE items SET expires_at = ? WHERE id = ?", (to_iso(now), expired))
    assert sweeper._expire(conn, events, now) == (1, 0)
    in_step()
    assert found(conn, "alphaword") == {kept, purged}

    # Deleted behind the index's back (a process without it), then purged a day later.
    conn.execute("UPDATE items SET deleted_at = ? WHERE id = ?",
                 (to_iso(now - timedelta(days=2)), purged))
    assert found(conn, "alphaword") == {kept}  # a deleted item is never found
    assert sweeper._purge(conn, now) == 1
    in_step()
    assert found(conn, "alphaword") == {kept}
    if m == "fts":
        assert indexed(conn) == [kept]


@pytest.mark.parametrize("m", MODES)
def test_create_with_deliver_rollback_leaves_no_row(conn, events, blobs, settings, device,
                                                     monkeypatch, m):
    force(conn, monkeypatch, m)
    identity = Identity(email="", device_id=device["id"])
    with pytest.raises(ApiError):
        items.create_item(conn, events, blobs, settings, identity, {
            "kind": "text", "text": "refusedword",
            "deliver": {"to": "01JF00000000000000000000ZZ", "mode": "folder", "root": "inbox"}})
    assert live(conn) == []
    if m == "fts":
        assert indexed(conn) == []
    assert found(conn, "refusedword") == set()


def _insert_behind(conn, text: str, item_id: str | None = None) -> str:
    """An item as a version that does not maintain the index (0.6.0) writes it."""
    from drop.common.ids import new_id

    item_id = item_id or new_id()
    conn.execute("INSERT INTO items (id, kind, body_text, origin, created_at) VALUES"
                 " (?, 'text', ?, 'web', ?)", (item_id, text, to_iso(now_utc())))
    return item_id


@needs_fts
def test_ensure_index_builds_for_existing_items(conn, post, monkeypatch, caplog):
    force(conn, monkeypatch, "like")
    a = post("gammaword one")
    b = post("gammaword two")
    conn.execute(f"DROP TABLE IF EXISTS {search.TABLE}")  # a database from 0.6.0
    with caplog.at_level(logging.INFO, logger="drop.search"):
        force(conn, monkeypatch, "fts")
    assert "rebuilt=True items=2" in caplog.text
    assert indexed(conn) == sorted([a, b])
    assert found(conn, "gammaword") == {a, b}


@needs_fts
def test_rebuilds_after_rollback_gap(conn, events, post, monkeypatch, caplog):
    force(conn, monkeypatch, "fts")
    a = post("deltaword a")
    b = post("deltaword b")
    # 0.6.0 runs a while: it creates one item and deletes another, the index untouched.
    c = _insert_behind(conn, "deltaword c")
    conn.execute("UPDATE items SET deleted_at = ? WHERE id = ?", (to_iso(now_utc()), a))
    assert found(conn, "deltaword") == {b}  # c is missing until the rebuild
    with caplog.at_level(logging.INFO, logger="drop.search"):
        assert db.migrate(conn) == max(v for v, _ in db._migration_files())
    assert "rebuilt=True" in caplog.text
    assert indexed(conn) == live(conn) == sorted([b, c])
    assert found(conn, "deltaword") == {b, c}


@needs_fts
def test_rebuilds_when_count_and_newest_agree_but_items_differ(conn, post, monkeypatch):
    """A gap that deletes one item and creates one with an older id (a clock that stepped
    back) leaves the count and the newest id as they were."""
    force(conn, monkeypatch, "fts")
    first, last = sorted([post("epsword a"), post("epsword b")])
    older = "0" * 26  # sorts before every other id
    _insert_behind(conn, "epsword older", older)
    conn.execute("UPDATE items SET deleted_at = ? WHERE id = ?", (to_iso(now_utc()), first))
    force(conn, monkeypatch, "fts")
    assert found(conn, "epsword") == {last, older}


@needs_fts
def test_second_ensure_does_not_rebuild(conn, post, monkeypatch, caplog):
    force(conn, monkeypatch, "fts")
    post("zetaword")
    with caplog.at_level(logging.INFO, logger="drop.search"):
        force(conn, monkeypatch, "fts")
        post("zetaword again")
        force(conn, monkeypatch, "fts")
    lines = [r.getMessage() for r in caplog.records if r.name == "drop.search"]
    assert len(lines) == 2 and all("mode=fts rebuilt=False" in line for line in lines), lines


@needs_fts
def test_other_versions_tables_are_left_alone(conn, post, monkeypatch):
    conn.execute("CREATE VIRTUAL TABLE item_search_v2 USING fts5(x)")
    conn.execute("INSERT INTO item_search_v2 VALUES ('kept')")
    force(conn, monkeypatch, "fts")
    a = post("etaword")
    force(conn, monkeypatch, "fts")
    assert [tuple(r) for r in conn.execute("SELECT x FROM item_search_v2")] == [("kept",)]
    assert found(conn, "etaword") == {a}


@needs_fts
def test_restore_of_an_older_file_searches_right(conn, settings, post, monkeypatch):
    force(conn, monkeypatch, "fts")
    old = post("thetaword old")
    copy = settings.data_dir / "older.db"
    backup = sqlite3.connect(copy)
    conn.backup(backup)
    backup.close()
    post("thetaword new")
    restored = db.connect(copy)
    try:
        db.migrate(restored)
        assert search.mode() == "fts"
        assert found(restored, "thetaword") == {old}
        assert indexed(restored) == [old]
    finally:
        restored.close()


def test_without_fts5_runs_on_like(conn, dclient, monkeypatch):
    force(conn, monkeypatch, "like")
    latest = max(v for v, _ in db._migration_files())
    assert db.migrate(conn) == latest and search.mode() == "like"
    assert dclient.get("/api/v1/me").json()["server"]["search"] == "like"
    r = dclient.post("/api/v1/items", json={"kind": "text", "text": "iotaword here"})
    dclient.post("/api/v1/items", json={"kind": "text", "text": "other"})
    page = dclient.get("/api/v1/items", params={"q": "IOTAWORD", "count": "true"}).json()
    assert [i["id"] for i in page["items"]] == [r.json()["id"]] and page["total"] == 1


@needs_fts
def test_index_failure_falls_back_to_like(conn, post, monkeypatch, caplog):
    """The probe passes but the index cannot be made: the start goes on, on LIKE."""
    a = post("kappaword")
    monkeypatch.setattr(search, "_CREATE",
                        "CREATE VIRTUAL TABLE item_search_vx USING fts5(x, tokenize='nosuch')")
    with caplog.at_level(logging.INFO, logger="drop.search"):
        assert db.migrate(conn) == max(v for v, _ in db._migration_files())
    assert search.mode() == "like"
    assert "OperationalError" in caplog.text and "nosuch" not in caplog.text
    assert not conn.in_transaction
    assert found(conn, "kappaword") == {a}


def test_logs_carry_no_query_or_text(conn, dclient, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    force(conn, monkeypatch, "like")
    dclient.post("/api/v1/items", json={"kind": "text", "text": "secretword inside",
                                        "title": "secrettitle"})
    force(conn, monkeypatch, "fts" if FTS else "like")  # a rebuild, where FTS5 is there
    for q in ("secretword", "secretword secrettitle", "se", "secretword\x00"):
        dclient.get("/api/v1/items", params={"q": q, "count": "true"})
    server = [r for r in caplog.records if not r.name.startswith("httpx")]  # the test client's
    assert server
    for record in server:
        line = record.getMessage() + repr(record.args) + str(record.exc_info)
        assert "secret" not in line, line


@pytest.mark.parametrize("m", MODES)
def test_search_paged_newest_first(conn, post, dclient, monkeypatch, m):
    force(conn, monkeypatch, m)
    want = []
    for i in range(120):
        want.append(post(f"page item {i} lambdaword"))
        if i % 10 == 0:
            post(f"page item {i} other")
    want.reverse()
    seen, before, totals = [], None, set()
    while True:
        params = {"q": "lambdaword page", "limit": 50, "count": "true"}
        if before:
            params["before"] = before
        page = dclient.get("/api/v1/items", params=params).json()
        assert len(page["items"]) == (50 if len(seen) < 100 else 20)
        seen += [i["id"] for i in page["items"]]
        totals.add(page["total"])
        if not (before := page["next_before"]):
            break
    assert seen == want and totals == {120}


@pytest.mark.parametrize("m", MODES)
def test_random_queries_agree_with_substrings(conn, post, monkeypatch, m):
    """Random words over an alphabet of FTS5 syntax, LIKE wildcards and non-ASCII characters
    find exactly the items that hold them (no exception, no false match)."""
    force(conn, monkeypatch, m)
    rng = random.Random(6)
    alphabet = 'abcAB%_\\"*^:()-+. é\U0001f600'
    corpus = {}
    for _ in range(40):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(3, 14))).strip() or "x"
        corpus[post(text)] = ("", text)
    for _ in range(200):
        words = ["".join(rng.choice(alphabet.replace(" ", "")) for _ in range(rng.randint(1, 5)))
                 for _ in range(rng.randint(1, 3))]
        q = " ".join(words)
        assert found(conn, q) == reference(corpus, q), q


# --- a damaged or foreign index -----------------------------------------------------------------
# The index is derived data: a fault in it never fails the write of an item, a delete, an expiry
# or a purge, never answers a search wrongly or with an error, and is repaired at the next start.

_DAMAGE = {
    "data scrambled":
        f"UPDATE {search.TABLE}_data SET block = randomblob(length(block)) WHERE id > 10",
    # SQLite rolls back the caller's whole transaction on this one.
    "data rows deleted": f"DELETE FROM {search.TABLE}_data WHERE id > 1",
    "docsize dropped": f"DROP TABLE {search.TABLE}_docsize",
    # No error shows this one: every lookup finds nothing. Only the start check sees it.
    "idx emptied": f"DELETE FROM {search.TABLE}_idx",
    "plain table": f"DROP TABLE {search.TABLE};"
                   f" CREATE TABLE {search.TABLE} (item_id, title, body, names)",
    "fts5 table, other columns": f"DROP TABLE {search.TABLE};"
                                 f" CREATE VIRTUAL TABLE {search.TABLE} USING fts5(a, b)",
}
# What an SQLite message about these says; none of it may reach a log.
_SQLITE_WORDS = ("malformed", "logic error", "no such", "no column", "constructor", "fts5",
                 "secretmsg")


def _corpus(conn, post, monkeypatch, n: int = 300) -> list[str]:
    """`n` items under one word, indexed in one go, then a few more in segments of their own."""
    force(conn, monkeypatch, "like")
    for k in range(n):
        _insert_behind(conn, f"loremword number {k} " * 20)
    force(conn, monkeypatch, "fts")
    for k in range(10):
        post(f"loremword segment {k}")
    return live(conn)


def _no_sqlite_text(caplog, *words: str) -> None:
    for record in caplog.records:
        line = (record.getMessage() + repr(record.args) + str(record.exc_info)).lower()
        for word in (*_SQLITE_WORDS, *words):
            assert word not in line, line


def _count(conn, q: str) -> int:
    return items.count_items(conn, items.ListFilters(terms=search.parse_query(q)))


@needs_fts
@pytest.mark.parametrize("damage", list(_DAMAGE))
def test_damaged_index_never_blocks_writes_or_search(conn, events, post, monkeypatch, caplog,
                                                     damage):
    _corpus(conn, post, monkeypatch)
    conn.executescript(_DAMAGE[damage])
    caplog.set_level(logging.DEBUG)

    made = [post(f"loremword new {k} privateword") for k in range(20)]
    items.delete_item(conn, events, made[0], now_utc())
    now = now_utc()
    conn.execute("UPDATE items SET expires_at = ? WHERE id = ?", (to_iso(now), made[1]))
    assert sweeper._expire(conn, events, now) == (1, 0)
    conn.execute("UPDATE items SET deleted_at = ? WHERE id = ?",
                 (to_iso(now - timedelta(days=2)), made[2]))
    assert sweeper._purge(conn, now) == 1
    assert not conn.in_transaction
    everything = live(conn)
    newest = set(sorted(everything, reverse=True)[:100])
    assert set(made[3:]) <= set(everything) and made[0] not in everything

    if damage != "idx emptied":
        assert found(conn, "privateword") == set(made[3:])
        assert found(conn, "loremword") == newest
        assert _count(conn, "loremword") == len(everything)
        assert search.mode() == "like"
    _no_sqlite_text(caplog, "loremword", "privateword")

    # The next start finds the damage and rebuilds the index.
    caplog.clear()
    assert db.migrate(conn) == max(v for v, _ in db._migration_files())
    assert search.mode() == "fts"
    # By now FTS5's merges of the new rows have rewritten the segment whose `_idx` was emptied
    # (lookups find everything again): `test_start_check_finds_lookups_that_find_nothing`.
    if damage != "idx emptied":
        assert "repaired=True" in caplog.text and "rebuilt=True" in caplog.text
    assert indexed(conn) == live(conn) == everything
    assert found(conn, "privateword") == set(made[3:])
    assert found(conn, "loremword") == newest
    assert _count(conn, "loremword") == len(everything)
    _no_sqlite_text(caplog, "loremword", "privateword")
    caplog.clear()
    db.migrate(conn)  # and the one after it trusts the repaired index
    assert "rebuilt=False" in caplog.text and "repaired=False" in caplog.text


@needs_fts
def test_start_check_finds_lookups_that_find_nothing(conn, post, monkeypatch, caplog):
    """FTS5's integrity check passes an index whose `_idx` is empty; its lookups find nothing."""
    everything = _corpus(conn, post, monkeypatch)
    conn.execute(f"DELETE FROM {search.TABLE}_idx")
    assert _count(conn, "loremword") < len(everything)
    with caplog.at_level(logging.INFO, logger="drop.search"):
        db.migrate(conn)
    assert search.mode() == "fts" and "rebuilt=True" in caplog.text
    assert "repaired=True" in caplog.text
    assert _count(conn, "loremword") == len(everything)


@needs_fts
@pytest.mark.parametrize("damage", [
    f"DROP TABLE {search.TABLE}_config",
    f"UPDATE {search.TABLE}_config SET v = 99 WHERE k = 'version'",
])
def test_start_repairs_a_table_fts5_cannot_open(conn, settings, post, monkeypatch, caplog,
                                                damage):
    """FTS5 refuses to open (or drop) the table; its own shadow tables are dropped instead."""
    everything = _corpus(conn, post, monkeypatch, 40)
    conn.execute(damage)
    others = _schema(conn)
    restarted = db.connect(settings.data_dir / "drop.db")  # FTS5 opens the table anew
    try:
        with caplog.at_level(logging.INFO, logger="drop.search"):
            db.migrate(restarted)
        assert search.mode() == "fts" and "repaired=True" in caplog.text
        assert indexed(restarted) == everything
        assert _count(restarted, "loremword") == len(everything)
        assert _schema(restarted) == others
    finally:
        restarted.close()
    _no_sqlite_text(caplog, "loremword")


def _schema(conn) -> list[tuple]:
    """Every table, index and trigger but the index's own, with the row count of each table."""
    rows = conn.execute("SELECT type, name, sql FROM sqlite_master"
                        f" WHERE name NOT LIKE '{search.TABLE}%' ORDER BY name").fetchall()
    return [(*r, conn.execute(f"SELECT count(*) FROM '{r[1]}'").fetchone()[0]
             if r[0] == "table" else None) for r in rows]


@needs_fts
def test_failed_repair_changes_nothing_and_runs_on_like(conn, settings, post, monkeypatch,
                                                        caplog):
    everything = _corpus(conn, post, monkeypatch, 40)
    conn.execute(f"DROP TABLE {search.TABLE}_config")
    before = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
    others = _schema(conn)
    monkeypatch.setattr(search, "_FORMAT", 99)  # the stand-in _config is refused too
    restarted = db.connect(settings.data_dir / "drop.db")
    try:
        with caplog.at_level(logging.INFO, logger="drop.search"):
            db.migrate(restarted)
        assert search.mode() == "like" and not restarted.in_transaction
        # What it dropped before the failure is back: the repair is one transaction.
        after = restarted.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name")
        assert [tuple(r) for r in after] == [tuple(r) for r in before]
        assert _schema(restarted) == others
        page, _ = items.list_items(restarted, None, 100,
                                   items.ListFilters(terms=search.parse_query("loremword")))
        assert {it["id"] for it in page} == set(everything)
    finally:
        restarted.close()
    assert "search index unavailable (" in caplog.text  # the error's type, which SQLite varies
    _no_sqlite_text(caplog, "loremword")


def test_index_fault_never_fails_a_write_or_a_search(conn, events, post, monkeypatch, caplog):
    """Runs without FTS5 too: a plain table in the index's place, without its columns, while the
    process believes it is on the index."""
    force(conn, monkeypatch, "like")
    conn.executescript(f"DROP TABLE IF EXISTS {search.TABLE}; CREATE TABLE {search.TABLE} (x)")
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(search, "_mode", "fts")
    a = post("nuword one")
    assert search.mode() == "like" and not conn.in_transaction
    b = post("nuword two")
    monkeypatch.setattr(search, "_mode", "fts")
    assert found(conn, "nuword") == {a, b}  # MATCH fails on the plain table; LIKE answers
    assert search.mode() == "like"
    monkeypatch.setattr(search, "_mode", "fts")
    assert _count(conn, "nuword") == 2 and search.mode() == "like"
    monkeypatch.setattr(search, "_mode", "fts")
    items.delete_item(conn, events, a, now_utc())
    assert live(conn) == [b] and search.mode() == "like"
    assert "OperationalError" in caplog.text
    _no_sqlite_text(caplog, "nuword")


def test_index_fault_that_ends_the_transaction_never_fails_a_write(conn, events, post,
                                                                    monkeypatch, caplog):
    """Runs without FTS5 too. Some faults (corruption, here a trigger) make SQLite roll back the
    whole transaction, not only the statement: the write runs once more without the index."""
    force(conn, monkeypatch, "like")
    conn.executescript(f"""
        DROP TABLE IF EXISTS {search.TABLE};
        CREATE TABLE {search.TABLE} (item_id, title, body, names);
        INSERT INTO {search.TABLE}(item_id) VALUES ('orphan');
        CREATE TRIGGER {search.TABLE}_ins BEFORE INSERT ON {search.TABLE}
            BEGIN SELECT RAISE(ROLLBACK, 'secretmsg'); END;
        CREATE TRIGGER {search.TABLE}_del BEFORE DELETE ON {search.TABLE}
            BEGIN SELECT RAISE(ROLLBACK, 'secretmsg'); END;
    """)
    caplog.set_level(logging.DEBUG)
    made = []
    for k in range(4):
        monkeypatch.setattr(search, "_mode", "fts")
        made.append(post(f"xiword {k}"))
        assert search.mode() == "like"
    assert live(conn) == sorted(made)
    monkeypatch.setattr(search, "_mode", "fts")
    items.delete_item(conn, events, made[0], now_utc())
    now = now_utc()
    conn.execute("UPDATE items SET expires_at = ? WHERE id = ?", (to_iso(now), made[1]))
    monkeypatch.setattr(search, "_mode", "fts")
    assert sweeper._expire(conn, events, now) == (1, 0)
    conn.execute("UPDATE items SET deleted_at = ? WHERE id = ?",
                 (to_iso(now - timedelta(days=2)), made[2]))
    monkeypatch.setattr(search, "_mode", "fts")
    assert sweeper._purge(conn, now) == 1
    assert live(conn) == [made[3]] and not conn.in_transaction
    assert found(conn, "xiword") == {made[3]}
    created = [e for e in events.since(0) if e["type"] == "item.created"]
    assert sorted(e["item_id"] for e in created) == sorted(made)  # each event once
    _no_sqlite_text(caplog, "xiword")


def test_foreign_table_is_left_alone_without_fts5(conn, post, monkeypatch):
    """Where SQLite has no FTS5, a table of the index's name is not the server's to touch."""
    force(conn, monkeypatch, "like")
    conn.executescript(f"DROP TABLE IF EXISTS {search.TABLE}; CREATE TABLE {search.TABLE} (x);"
                       f" INSERT INTO {search.TABLE} VALUES ('kept');")
    a = post("omicronword")
    assert db.migrate(conn) == max(v for v, _ in db._migration_files())
    assert search.mode() == "like"
    assert found(conn, "omicronword") == {a}
    assert [tuple(r) for r in conn.execute(f"SELECT x FROM {search.TABLE}")] == [("kept",)]


@needs_fts
@pytest.mark.parametrize("damage", [*_DAMAGE, "config dropped"])
def test_damaged_index_never_fails_a_create_over_http(conn, events, post, dclient, monkeypatch,
                                                      damage):
    """As in production: each request has its own connection, which opens the damaged table
    afresh. On some SQLite versions a statement after `ROLLBACK TO` the index's savepoint still
    fails, so the whole transaction must go."""
    _corpus(conn, post, monkeypatch)
    conn.executescript(_DAMAGE.get(damage, f"DROP TABLE {search.TABLE}_config"))
    made = []
    for k in range(5):
        r = dclient.post("/api/v1/items", json={"kind": "text", "text": f"freshword{k} here"})
        assert r.status_code == 201, (k, r.status_code)
        made.append(r.json()["id"])
    for k, item_id in enumerate(made):
        assert conn.execute("SELECT count(*) FROM items WHERE id = ?", (item_id,)).fetchone()[0] == 1
        assert [e["type"] for e in events.since(0) if e["item_id"] == item_id] == ["item.created"]
        page = dclient.get("/api/v1/items", params={"q": f"freshword{k}", "count": "true"}).json()
        if damage != "idx emptied":  # its lookups find nothing until the next start
            assert [i["id"] for i in page["items"]] == [item_id] and page["total"] == 1
