"""The background job that expires items, collects garbage and snapshots the data.

This is the only code that ever deletes the owner's data, so every step errs towards keeping:
rows go before the files they describe, blobs get an hour's grace before they are collected, and
the "is it still referenced?" check and the delete happen in one write transaction.

Only a file whose row this database deletes is unlinked. A file with no row at all (an orphan)
may belong to another database, such as the one a restore set aside, so it is never unlinked:
it is moved to `<data_dir>/quarantine/<UTC date>/` and removed with that directory 14 days later.
"""

import asyncio
import contextlib
import logging
import os
import re
import shutil
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from drop.common.ids import is_id
from drop.common.timeutil import now_utc, to_iso
from drop.server import blobs as blob_fs
from drop.server import db, deliveries, enrollment, search, uploads
from drop.server.blobs import BlobStore, is_sha256
from drop.server.events import EventLog

log = logging.getLogger("drop.sweeper")

SWEEP_INTERVAL_S = 900
FIRST_SWEEP_DELAY_S = 10  # the first sweep runs soon after startup, not a full interval later
SNAPSHOT_AFTER_HOUR = 3  # UTC
SNAPSHOTS_KEPT = 14

PURGE_AFTER = timedelta(hours=24)
BLOB_GRACE = timedelta(hours=1)
UPLOAD_MAX_AGE = timedelta(hours=24)
EVENT_MAX_AGE = timedelta(days=365)
QUARANTINE_KEPT = timedelta(days=14)
# An orphan pass that finds more than this many orphans, making up more than this share of all
# blob files, moves nothing: the database and the disk disagree (a restore, a lost database).
MASS_ORPHAN_COUNT = 20
MASS_ORPHAN_SHARE = 0.25

_SNAPSHOT_DIR = re.compile(r"\d{4}-\d{2}-\d{2}")

UploadGuard = Callable[[str], AbstractContextManager[None]]


class Stopped(Exception):
    """The sweep was asked to stop (shutdown) between two units of work."""


def _check(stop: threading.Event | None) -> None:
    if stop is not None and stop.is_set():
        raise Stopped


def _expire(conn: sqlite3.Connection, events: EventLog, now: datetime) -> tuple[int, int]:
    """Soft-deletes expired items and expires their open deliveries; returns both counts."""
    return search.retry_without_index(lambda: _expire_tx(conn, events, now))


def _expire_tx(conn: sqlite3.Connection, events: EventLog, now: datetime) -> tuple[int, int]:
    with events.tx():
        ids = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM items WHERE deleted_at IS NULL AND pinned_at IS NULL"
                " AND expires_at IS NOT NULL AND expires_at <= ?",
                (to_iso(now),),
            )
        ]
        for item_id in ids:
            conn.execute("UPDATE items SET deleted_at = ? WHERE id = ?", (to_iso(now), item_id))
            events.append("item.expired", item_id=item_id, actor="sweeper")
        search.forget_tx(conn, ids)
        ended = deliveries.end_open_tx(
            conn, events, item_ids=ids, status="expired", code="item_expired",
            message="The item expired before the machine came online.", now=now,
            actor="sweeper",
        )
    return len(ids), ended


def _requeue_stale_claims(conn: sqlite3.Connection, events: EventLog, now: datetime) -> int:
    with events.tx():
        return deliveries.requeue_stale_tx(conn, events, now)


def _purge(conn: sqlite3.Connection, now: datetime) -> int:
    # item_entries and item_seen go with their item (ON DELETE CASCADE); its deliveries stay,
    # with item_id NULL (ON DELETE SET NULL), so a notice can still name the item.
    def write() -> int:
        with db.tx(conn):
            purged = conn.execute(
                "DELETE FROM items WHERE deleted_at IS NOT NULL AND deleted_at <= ?",
                (to_iso(now - PURGE_AFTER),),
            ).rowcount
            search.prune_tx(conn)  # also any row a process without the index left behind
            return purged

    return search.retry_without_index(write)


def _purge_deliveries(conn: sqlite3.Connection, now: datetime) -> int:
    """Deliveries whose item was purged, `ORPHAN_KEPT` after they finished."""
    with db.tx(conn):
        return conn.execute(
            "DELETE FROM deliveries WHERE item_id IS NULL AND finished_at <= ?",
            (to_iso(now - deliveries.ORPHAN_KEPT),),
        ).rowcount


_UNREFERENCED = (
    "NOT EXISTS (SELECT 1 FROM item_entries e WHERE e.blob_sha256 = b.sha256"
    " OR e.thumb_sha256 = b.sha256)"
)


def _unlink(path: Path) -> bool:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        log.exception("could not remove a blob file; a later sweep will retry")
        return False
    return True


def _collect_blobs(
    conn: sqlite3.Connection, blobs: BlobStore, now: datetime, stop: threading.Event | None
) -> int:
    cutoff = to_iso(now - BLOB_GRACE)
    candidates = [
        r[0]
        for r in conn.execute(
            f"SELECT sha256 FROM blobs b WHERE created_at < ? AND {_UNREFERENCED}", (cutoff,)
        )
    ]
    deleted = 0
    for sha256 in candidates:
        _check(stop)
        # One write transaction: an item being created either committed its reference first
        # (the blob is kept) or runs after this commit and refuses with unknown_blob. The file
        # goes while the write lock is still held, so an upload finishing the same content
        # cannot slip its fresh row in between and end up with a row but no file.
        with db.tx(conn):
            cur = conn.execute(
                f"DELETE FROM blobs AS b WHERE b.sha256 = ? AND b.created_at < ? AND {_UNREFERENCED}",
                (sha256, cutoff),
            )
            if cur.rowcount:
                _unlink(blobs.path(sha256))  # failure is logged; the orphan pass quarantines it
                deleted += 1
    return deleted


def _subdirs(path: Path) -> Iterator[os.DirEntry[str]]:
    with os.scandir(path) as it:
        yield from (e for e in list(it) if e.is_dir(follow_symlinks=False))


def _blob_files(root: Path) -> Iterator[Path]:
    """Real files at `root/ab/cd/<sha256>`; symlinks at any level, tmp/ and stray names are
    not ours to touch."""
    try:
        for first in _subdirs(root):
            if not re.fullmatch(r"[0-9a-f]{2}", first.name):
                continue
            for second in _subdirs(Path(first.path)):
                if not re.fullmatch(r"[0-9a-f]{2}", second.name):
                    continue
                with os.scandir(second.path) as it:
                    files = list(it)
                yield from (
                    Path(f.path) for f in files
                    if is_sha256(f.name) and f.is_file(follow_symlinks=False)
                )
    except FileNotFoundError:
        return


def _quarantine_root(blobs: BlobStore) -> Path:
    return blobs.root.parent / "quarantine"  # the blob store is <data_dir>/blobs


def _quarantine(src: Path, root: Path, name: str, now: datetime) -> bool:
    """Move `src` to `root/<UTC date>/<name>`, never replacing anything already there: a name
    taken that day gets a numeric suffix (`<name>.1`, `<name>.2`, ...). Same filesystem, so a
    rename. Failure is logged and the file stays where it was for a later sweep."""
    day = root / now.astimezone(UTC).strftime("%Y-%m-%d")
    try:
        blob_fs._make_dirs(day)
        dest, n = day / name, 0
        while os.path.lexists(dest):  # the sweeper is the only writer here
            n += 1
            dest = day / f"{name}.{n}"
        os.rename(src, dest)
        blob_fs._fsync_dir(day)
    except OSError:
        log.exception("could not quarantine an orphan file; a later sweep will retry")
        return False
    return True


def _quarantine_orphan_files(
    conn: sqlite3.Connection, blobs: BlobStore, now: datetime, stop: threading.Event | None
) -> tuple[int, bool]:
    """Moves blob files that have no row, over an hour old, to the quarantine. Returns how many
    were moved and whether the pass was skipped by the mass-orphan guard."""
    cutoff = (now - BLOB_GRACE).timestamp()
    has_row = "SELECT 1 FROM blobs WHERE sha256 = ?"
    seen = 0
    candidates = []
    for path in _blob_files(blobs.root):
        _check(stop)
        seen += 1
        try:
            if path.stat().st_mtime >= cutoff:
                continue
        except OSError:
            continue
        if not conn.execute(has_row, (path.name,)).fetchone():
            candidates.append(path)
    if len(candidates) > MASS_ORPHAN_COUNT and len(candidates) > MASS_ORPHAN_SHARE * seen:
        log.error("orphan pass skipped: %d of %d blob files have no database row",
                  len(candidates), seen)
        return 0, True
    moved = 0
    for path in candidates:
        _check(stop)
        # Confirm under the write lock: an upload finishing places the file and inserts the row
        # inside one transaction, so a row-less file seen here is a real orphan.
        with db.tx(conn):
            if not conn.execute(has_row, (path.name,)).fetchone() and _quarantine(
                path, _quarantine_root(blobs), path.name, now
            ):
                moved += 1
    return moved, False


def _delete_stale_uploads(
    conn: sqlite3.Connection,
    blobs: BlobStore,
    now: datetime,
    guard: UploadGuard | None,
    stop: threading.Event | None,
) -> int:
    cutoff = to_iso(now - UPLOAD_MAX_AGE)
    ids = [r[0] for r in conn.execute("SELECT id FROM uploads WHERE created_at < ?", (cutoff,))]
    deleted = 0
    for upload_id in ids:
        _check(stop)
        # The guard (in the server) holds the upload's request lock, so no chunk or finish for
        # it is in flight. The row goes first: any request after that gets 404, and only then
        # is the temp file removed.
        with guard(upload_id) if guard else nullcontext():
            with db.tx(conn):
                cur = conn.execute(
                    "DELETE FROM uploads WHERE id = ? AND created_at < ?", (upload_id, cutoff)
                )
            if cur.rowcount:
                if is_id(upload_id):
                    _unlink(blobs.tmp_path(upload_id))
                deleted += 1
    return deleted


def _quarantine_orphan_temp_files(
    conn: sqlite3.Connection, blobs: BlobStore, now: datetime, stop: threading.Event | None
) -> int:
    """Temp files with no upload row (a crash between row delete and unlink, or another
    database's upload), over an hour old: moved to the quarantine as `tmp-<upload id>`."""
    tmp_dir = blobs.tmp_dir
    if not tmp_dir.is_dir():
        return 0
    cutoff = (now - BLOB_GRACE).timestamp()
    moved = 0
    with os.scandir(tmp_dir) as it:
        entries = [e for e in it if is_id(e.name) and e.is_file(follow_symlinks=False)]
    for entry in entries:
        _check(stop)
        try:
            if entry.stat(follow_symlinks=False).st_mtime >= cutoff:
                continue
        except OSError:
            continue
        has_row = "SELECT 1 FROM uploads WHERE id = ?"
        if conn.execute(has_row, (entry.name,)).fetchone():
            continue
        with db.tx(conn):  # an upload being created inserts its row and file in one write tx
            if not conn.execute(has_row, (entry.name,)).fetchone() and _quarantine(
                Path(entry.path), _quarantine_root(blobs), f"tmp-{entry.name}", now
            ):
                moved += 1
    return moved


def _purge_quarantine(blobs: BlobStore, now: datetime) -> int:
    """Removes dated quarantine directories more than 14 days old, judged by their name. Only real
    directories named YYYY-MM-DD directly inside the quarantine; symlinks are never followed."""
    root = _quarantine_root(blobs)
    if root.is_symlink() or not root.is_dir():
        return 0
    oldest_kept = (now.astimezone(UTC) - QUARANTINE_KEPT).date()
    purged = 0
    for entry in _subdirs(root):
        if not _SNAPSHOT_DIR.fullmatch(entry.name):
            continue
        try:
            day = date.fromisoformat(entry.name)
        except ValueError:
            continue
        if day < oldest_kept:
            try:
                shutil.rmtree(entry.path)
            except OSError:
                log.exception("could not remove an old quarantine directory")
                continue
            purged += 1
    return purged


def _prune_events(conn: sqlite3.Connection, now: datetime) -> int:
    with db.tx(conn):
        return conn.execute(
            "DELETE FROM events WHERE at < ?", (to_iso(now - EVENT_MAX_AGE),)
        ).rowcount


def sweep(
    conn: sqlite3.Connection,
    blobs: BlobStore,
    events: EventLog,
    now: datetime,
    *,
    upload_guard: UploadGuard | None = None,
    stop: threading.Event | None = None,
) -> dict[str, int | bool]:
    """One pass: expire items (and their open deliveries), requeue stale claims, purge items,
    purge deliveries left without an item, collect blobs, quarantine orphan files, drop stale
    uploads, quarantine orphan temp files, prune events, purge old enrolment codes, purge old
    quarantine days, in that order.

    `upload_guard(upload_id)` returns a context manager held while that upload is deleted;
    `stop` is checked between units of work and raises `Stopped`.
    """
    expired, deliveries_expired = _expire(conn, events, now)
    claims_requeued = _requeue_stale_claims(conn, events, now)
    _check(stop)
    purged = _purge(conn, now)
    deliveries_purged = _purge_deliveries(conn, now)
    blobs_deleted = _collect_blobs(conn, blobs, now, stop)
    blobs_quarantined, orphan_pass_skipped = _quarantine_orphan_files(conn, blobs, now, stop)
    uploads_deleted = _delete_stale_uploads(conn, blobs, now, upload_guard, stop)
    uploads_quarantined = _quarantine_orphan_temp_files(conn, blobs, now, stop)
    events_pruned = _prune_events(conn, now)
    codes_purged = enrollment.purge_codes(conn, now)
    quarantine_purged = _purge_quarantine(blobs, now)
    return {
        "expired": expired,
        "purged": purged,
        "deliveries_expired": deliveries_expired,
        "claims_requeued": claims_requeued,
        "deliveries_purged": deliveries_purged,
        "blobs_deleted": blobs_deleted,
        "blobs_quarantined": blobs_quarantined,
        "orphan_pass_skipped": orphan_pass_skipped,
        "uploads_deleted": uploads_deleted,
        "uploads_quarantined": uploads_quarantined,
        "events_pruned": events_pruned,
        "codes_purged": codes_purged,
        "quarantine_purged": quarantine_purged,
    }


def _place(src: Path, dest: Path) -> None:
    """Hard-link `src` to `dest`, copying when the link fails for any reason. Atomic via rename."""
    if dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.tmp")
    tmp.unlink(missing_ok=True)
    try:
        try:
            os.link(src, tmp)
        except OSError:
            shutil.copyfile(src, tmp)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def snapshot(conn: sqlite3.Connection, data_dir: Path, now: datetime) -> Path:
    """Write `data_dir/snapshots/YYYY-MM-DD/`: a consistent copy of the database plus the blobs
    of pinned items. Safe to repeat on the same day. Keeps the 14 newest dated directories."""
    root = data_dir / "snapshots"
    target = root / now.astimezone(UTC).strftime("%Y-%m-%d")
    target.mkdir(parents=True, exist_ok=True)

    tmp_db = target / "drop.db.tmp"
    tmp_db.unlink(missing_ok=True)
    copy = sqlite3.connect(tmp_db)
    try:
        conn.backup(copy)
        # Read the pinned blobs from the copy, so the blobs always match the database in it.
        pinned = [
            r[0]
            for r in copy.execute(
                "SELECT e.blob_sha256 FROM item_entries e JOIN items i ON i.id = e.item_id"
                " WHERE i.pinned_at IS NOT NULL AND i.deleted_at IS NULL"
                " AND e.blob_sha256 IS NOT NULL"
                " UNION SELECT e.thumb_sha256 FROM item_entries e JOIN items i ON i.id = e.item_id"
                " WHERE i.pinned_at IS NOT NULL AND i.deleted_at IS NULL"
                " AND e.thumb_sha256 IS NOT NULL"
            )
        ]
    finally:
        copy.close()
    store = BlobStore(data_dir / "blobs")
    for sha256 in pinned:
        src = store.path(sha256)
        if not src.is_file():
            log.error("a pinned blob has no file; it is missing from the snapshot")
            continue
        _place(src, target / "blobs" / src.relative_to(store.root))
    # Last, so a drop.db in a snapshot directory means the directory is complete.
    os.replace(tmp_db, target / "drop.db")

    dated = sorted(
        p for p in root.iterdir()
        if _SNAPSHOT_DIR.fullmatch(p.name) and p.is_dir() and not p.is_symlink()
    )
    for old in dated[:-SNAPSHOTS_KEPT]:
        if old != target:
            shutil.rmtree(old)
    return target


@contextmanager
def _upload_guard(loop: asyncio.AbstractEventLoop, upload_id: str) -> Iterator[None]:
    """Hold the server's per-upload request lock (an asyncio lock) from a worker thread."""
    ready = threading.Event()

    async def hold() -> None:
        gate = asyncio.Event()
        async with uploads._locks.hold(upload_id):
            ready.set()
            await gate.wait()  # until cancelled below

    fut = asyncio.run_coroutine_threadsafe(hold(), loop)
    try:
        while not ready.wait(0.05):
            if fut.done():  # the loop is gone or the task failed
                fut.result()
                raise RuntimeError("upload lock was not acquired")
        yield
    finally:
        fut.cancel()


async def _in_thread(fn: Callable[..., Any], cancel: threading.Event, *args: Any, **kw: Any) -> Any:
    """Run `fn` in a thread. On cancellation, ask it to stop and wait for it before re-raising,
    so the caller can close the connection the thread was using."""
    task = asyncio.ensure_future(asyncio.to_thread(fn, *args, **kw))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        cancel.set()
        with contextlib.suppress(BaseException):  # only the cancellation matters now
            await task
        raise


def _snapshot_exists(data_dir: Path, day: str) -> bool:
    return (data_dir / "snapshots" / day / "drop.db").exists()


async def run_forever(app_state: Any, interval_s: float = SWEEP_INTERVAL_S) -> None:
    """Sweep every `interval_s` and snapshot once per UTC day after 03:00; never raises, except
    for cancellation, on which it stops promptly and closes its own connection."""
    settings = app_state.settings
    stop = threading.Event()
    loop = asyncio.get_running_loop()
    guard: UploadGuard = lambda upload_id: _upload_guard(loop, upload_id)
    conn: sqlite3.Connection | None = None
    events: EventLog | None = None
    snapshot_day = ""
    today = now_utc().strftime("%Y-%m-%d")
    if await asyncio.to_thread(_snapshot_exists, settings.data_dir, today):
        snapshot_day = today  # restarted after today's snapshot: do not repeat it
    try:
        await asyncio.sleep(FIRST_SWEEP_DELAY_S)
        while True:
            now = now_utc()
            try:
                if conn is None:
                    conn = await asyncio.to_thread(db.connect, settings.data_dir / "drop.db")
                    events = EventLog(conn, getattr(app_state, "broker", None))
                result = await _in_thread(
                    sweep, stop, conn, app_state.blobs, events, now,
                    upload_guard=guard, stop=stop,
                )
                app_state.last_sweep_at = to_iso(now)
                log.info("sweep done: %s", result)
            except Exception:
                log.exception("sweep failed")
                if conn is not None:  # start the next sweep on a fresh connection
                    with contextlib.suppress(Exception):
                        await asyncio.to_thread(conn.close)
                    conn = events = None
            today = now.strftime("%Y-%m-%d")
            if conn is not None and now.hour >= SNAPSHOT_AFTER_HOUR and snapshot_day != today:
                try:
                    await _in_thread(snapshot, stop, conn, settings.data_dir, now)
                    snapshot_day = today
                except Exception:
                    log.exception("snapshot failed")
            await asyncio.sleep(interval_s)
    finally:
        stop.set()
        if conn is not None:
            # Shielded, so the connection is closed even though this task is being cancelled.
            await asyncio.shield(asyncio.to_thread(conn.close))


def _expire_item_now(settings: Any, item_id: str) -> tuple[int, dict[str, int]] | str:
    """Set one item's `expires_at` to now and run one sweep. Returns the error message instead
    when the item is missing, already deleted or pinned (nothing is changed then)."""
    if not (settings.data_dir / "drop.db").is_file():
        return f"no database at {settings.data_dir / 'drop.db'}"
    conn = db.connect(settings.data_dir / "drop.db")
    try:
        now = now_utc()
        with db.tx(conn):
            row = conn.execute(
                "SELECT deleted_at, pinned_at FROM items WHERE id = ?", (item_id,)
            ).fetchone()
            if row is None:
                return "no such item"
            if row["deleted_at"] is not None:
                return "item is already deleted"
            if row["pinned_at"] is not None:
                return "item is pinned; unpin it first"
            conn.execute("UPDATE items SET expires_at = ? WHERE id = ?", (to_iso(now), item_id))
        result = sweep(conn, BlobStore(settings.data_dir / "blobs"), EventLog(conn), now)
        return 1, result
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    import argparse

    from drop.server.config import Settings

    parser = argparse.ArgumentParser(prog="python -m drop.server.sweeper")
    parser.add_argument(
        "--expire-item", metavar="ID", required=True,
        help="test hook: expire one unpinned item now and run one sweep",
    )
    args = parser.parse_args(argv)
    outcome = _expire_item_now(Settings.from_env(os.environ), args.expire_item)
    if isinstance(outcome, str):
        print(f"cannot expire {args.expire_item}: {outcome}")
        return 2
    print(f"expired {args.expire_item}; sweep: {outcome[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
