"""Resumable chunked uploads into the blob store: `/api/v1/uploads` and `/api/v1/blobs/check`.

An upload is a row in `uploads` plus a temp file `blobs/tmp/<id>` whose length always equals the
row's `received`. Chunks are `PUT` at an offset and are idempotent: bytes the server already has
are skipped, only the new tail is appended. `finish` hashes the temp file and moves it into the
content-addressed store.
"""

import asyncio
import hashlib
import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, BinaryIO

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from drop.common.ids import is_id, new_id
from drop.common.timeutil import now_utc, to_iso
from drop.server import db
from drop.server.access import Identity, require_owner
from drop.server.blobs import BlobStore, normal_sha256
from drop.server.errors import ApiError, not_found

# Included into app_web's `api` router; carries `require_owner` itself so it is never open.
router = APIRouter(dependencies=[Depends(require_owner)])

Conn = Annotated[sqlite3.Connection, Depends(db.get_conn)]

MAX_CHECK_HASHES = 10_000
MAX_PENDING_UPLOADS = 1000  # unfinished uploads at once; each holds a temp file and a reservation
_CHECK_BATCH = 500
_HASH_BLOCK = 1 << 20


def used_bytes(conn: sqlite3.Connection) -> int:
    """Bytes on disk: stored blobs plus what pending uploads have received so far.

    Files in `<data_dir>/quarantine` (orphans the sweeper set aside) are not counted: they have no
    row, and they go when their dated directory is purged after 14 days.
    """
    return conn.execute(
        "SELECT (SELECT COALESCE(SUM(size), 0) FROM blobs)"
        " + (SELECT COALESCE(SUM(received), 0) FROM uploads)"
    ).fetchone()[0]


def _committed_bytes(conn: sqlite3.Connection) -> int:
    """Stored blobs plus the full declared size of every pending upload (its reservation)."""
    return conn.execute(
        "SELECT (SELECT COALESCE(SUM(size), 0) FROM blobs)"
        " + (SELECT COALESCE(SUM(size), 0) FROM uploads)"
    ).fetchone()[0]


class _UploadLocks:
    """One asyncio lock per upload id, dropped when nobody holds or waits for it.

    The server is a single process with one event loop, so this serialises every request that
    touches an upload's temp file (a retry overlapping its original, or a finish).
    """

    def __init__(self) -> None:
        self._locks: dict[str, tuple[asyncio.Lock, int]] = {}

    @asynccontextmanager
    async def hold(self, upload_id: str) -> AsyncIterator[None]:
        lock, users = self._locks.get(upload_id, (asyncio.Lock(), 0))
        self._locks[upload_id] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            lock, users = self._locks[upload_id]
            if users == 1:
                del self._locks[upload_id]
            else:
                self._locks[upload_id] = (lock, users - 1)


_locks = _UploadLocks()


def _store(request: Request) -> BlobStore:
    return request.app.state.blobs


def _load(conn: sqlite3.Connection, upload_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, size, received FROM uploads WHERE id = ?", (upload_id,)
    ).fetchone()


class NewUpload(BaseModel):
    size: Annotated[int, Field(strict=True, ge=0)]


@router.post("/uploads", status_code=201)
def create_upload(
    body: NewUpload,
    request: Request,
    identity: Annotated[Identity, Depends(require_owner)],
    conn: Conn,
) -> dict[str, Any]:
    settings = request.app.state.settings
    if body.size > settings.max_item_bytes:
        raise ApiError(413, "item_too_large", "This item is larger than the server accepts.")
    upload_id = new_id()
    tmp = _store(request).tmp_path(upload_id)
    with db.tx(conn):
        # Reserve the declared size up front: uploads created before any byte arrives must
        # still fit together. Finishing or deleting an upload releases its reservation.
        if _committed_bytes(conn) + body.size > settings.quota_bytes:
            raise ApiError(507, "quota_exceeded", "The server has no room left for this item.")
        if conn.execute("SELECT count(*) FROM uploads").fetchone()[0] >= MAX_PENDING_UPLOADS:
            raise ApiError(429, "too_many_uploads",
                           "Too many uploads are unfinished; finish or cancel some first.")
        conn.execute(
            "INSERT INTO uploads (id, device_id, size, received, created_at) "
            "VALUES (?, ?, ?, 0, ?)",
            (upload_id, identity.device_id, body.size, to_iso(now_utc())),
        )
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.touch(exist_ok=False)
    return {"id": upload_id, "chunk_bytes": settings.chunk_bytes, "received": 0}


@router.get("/uploads/{upload_id}")
def upload_status(upload_id: str, conn: Conn) -> dict[str, Any]:
    row = _load(conn, upload_id) if is_id(upload_id) else None
    if row is None:
        raise not_found()
    return dict(row)


def _write_all(f: BinaryIO, data: memoryview) -> None:
    while data:
        data = data[f.write(data) :]


async def _append_tail(
    chunks: AsyncIterator[bytes], f: BinaryIO, offset: int, received: int, size: int
) -> int:
    """Stream the body (which starts at `offset`) and append the bytes past `received` to `f`.

    Returns the new length. Raises 413 before writing any byte that would pass `size`.
    """
    position = offset
    try:
        async for piece in chunks:
            end = position + len(piece)
            if end > size:
                raise ApiError(413, "too_many_bytes", "The chunk runs past the end of the upload.")
            if end > received:
                tail = memoryview(piece)[received - position :]
                await run_in_threadpool(_write_all, f, tail)
                received = end
            position = end
    except ClientDisconnect:
        pass  # keep what arrived; the client asks for `received` and resumes from there
    return received


def _record(conn: sqlite3.Connection, f: BinaryIO, upload_id: str, received: int) -> None:
    os.fsync(f.fileno())  # the bytes are on disk before the row says they are
    with db.tx(conn):
        conn.execute("UPDATE uploads SET received = ? WHERE id = ?", (received, upload_id))


@router.put("/uploads/{upload_id}")
async def put_chunk(
    upload_id: str,
    offset: Annotated[int, Query(ge=0)],
    request: Request,
    conn: Conn,
) -> dict[str, int]:
    if not is_id(upload_id):
        raise not_found()
    tmp = _store(request).tmp_path(upload_id)
    async with _locks.hold(upload_id):
        row = await run_in_threadpool(_load, conn, upload_id)
        if row is None:
            raise not_found()
        size, recorded = row["size"], row["received"]
        with tmp.open("r+b", buffering=0) as f:
            # The row and the file can disagree after a crash or outside interference. A longer
            # file is cut back to the row (a crash between write and record). A shorter file
            # wins: it is never zero-extended, and the row is corrected to its length.
            received = min(recorded, os.fstat(f.fileno()).st_size)
            f.truncate(received)
            f.seek(received)
            if offset > received:
                if received != recorded:
                    await run_in_threadpool(_record, conn, f, upload_id, received)
                raise ApiError(
                    409, "offset_gap", "The chunk starts after the bytes received so far.",
                    received=received,
                )
            try:
                new_received = await _append_tail(request.stream(), f, offset, received, size)
                if new_received != received or received != recorded:
                    await run_in_threadpool(_record, conn, f, upload_id, new_received)
            except BaseException:
                f.truncate(received)  # all or nothing, so the row and the file still agree
                raise
    return {"received": new_received}


class Finish(BaseModel):
    sha256: str


def _normal_sha256(value: Any) -> str:
    """Lower-case hex digest, or 422 `bad_sha256`: clients may send either case."""
    sha256 = normal_sha256(value)
    if sha256 is None:
        raise ApiError(422, "bad_sha256", "A hash is 64 hexadecimal characters.")
    return sha256


def _sha256_of(path: os.PathLike[str]) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(_HASH_BLOCK):
            digest.update(block)
    return digest.hexdigest()


def _finish(
    conn: sqlite3.Connection, store: BlobStore, upload_id: str, sha256: str
) -> dict[str, Any]:
    row = _load(conn, upload_id)
    if row is None:
        raise not_found()
    if row["received"] != row["size"]:
        raise ApiError(409, "incomplete", "Not all bytes of this upload have arrived.")
    tmp = store.tmp_path(upload_id)
    if _sha256_of(tmp) != sha256:
        with db.tx(conn):
            conn.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))
            tmp.unlink(missing_ok=True)
        raise ApiError(422, "hash_mismatch", "The uploaded bytes do not match the hash.")
    _commit(conn, store, upload_id, sha256, row["size"])
    return {"sha256": sha256, "size": row["size"]}


def _commit(conn: sqlite3.Connection, store: BlobStore, upload_id: str, sha256: str,
            size: int) -> None:
    """The upload's temp file becomes blob `sha256`, and its row (its reservation) goes."""
    with db.tx(conn):
        conn.execute(
            "INSERT INTO blobs (sha256, size, created_at) VALUES (?, ?, ?)"
            # Finishing known content again restarts its grace period against blob GC.
            " ON CONFLICT(sha256) DO UPDATE SET created_at = excluded.created_at",
            (sha256, size, to_iso(now_utc())),
        )
        conn.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))
        store.commit(store.tmp_path(upload_id), sha256)  # last: a failure rolls the rows back


@router.post("/uploads/{upload_id}/finish")
async def finish_upload(
    upload_id: str, body: Finish, request: Request, conn: Conn
) -> dict[str, Any]:
    if not is_id(upload_id):
        raise not_found()
    sha256 = _normal_sha256(body.sha256)
    async with _locks.hold(upload_id):
        return await run_in_threadpool(_finish, conn, _store(request), upload_id, sha256)


def _delete(conn: sqlite3.Connection, store: BlobStore, upload_id: str) -> bool:
    with db.tx(conn):
        deleted = conn.execute("DELETE FROM uploads WHERE id = ?", (upload_id,)).rowcount
    if deleted:
        store.tmp_path(upload_id).unlink(missing_ok=True)
    return bool(deleted)


@router.delete("/uploads/{upload_id}", status_code=204, response_class=Response)
async def delete_upload(upload_id: str, request: Request, conn: Conn) -> Response:
    """Abandon an unfinished upload, releasing its quota reservation."""
    if not is_id(upload_id):
        raise not_found()
    # The same lock as PUT and finish: a streaming chunk completes first, and a chunk queued
    # behind this finds no row and answers 404 without touching the (gone) temp file.
    async with _locks.hold(upload_id):
        deleted = await run_in_threadpool(_delete, conn, _store(request), upload_id)
    if not deleted:
        raise not_found()
    return Response(status_code=204)


def _incomplete() -> ApiError:
    return ApiError(400, "incomplete", "Not all of the body arrived, so nothing was stored.")


def _reserve(conn: sqlite3.Connection, store: BlobStore, settings: Any, device_id: str | None,
             upload_id: str, size: int) -> None:
    """`create_upload`'s rule: the row reserves `size` against the quota, with its temp file."""
    tmp = store.tmp_path(upload_id)
    with db.tx(conn):
        if _committed_bytes(conn) + size > settings.quota_bytes:
            raise ApiError(507, "quota_exceeded", "The server has no room left for this item.")
        if conn.execute("SELECT count(*) FROM uploads").fetchone()[0] >= MAX_PENDING_UPLOADS:
            raise ApiError(429, "too_many_uploads",
                           "Too many uploads are unfinished; finish or cancel some first.")
        conn.execute(
            "INSERT INTO uploads (id, device_id, size, received, created_at) "
            "VALUES (?, ?, ?, 0, ?)",
            (upload_id, device_id, size, to_iso(now_utc())),
        )
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.touch(exist_ok=False)


def _write_and_hash(f: BinaryIO, digest: Any, piece: bytes) -> None:
    _write_all(f, memoryview(piece))
    digest.update(piece)


def _discard(conn: sqlite3.Connection, store: BlobStore, upload_id: str) -> None:
    """Remove a failed body's row (its reservation) and its temp file. Synchronous, so a
    cancelled request cannot interrupt it half-way."""
    try:
        if conn.in_transaction:  # a failure inside a transaction has rolled it back already
            conn.execute("ROLLBACK")
        with db.tx(conn):
            conn.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))
    finally:
        store.tmp_path(upload_id).unlink(missing_ok=True)


async def store_body(
    conn: sqlite3.Connection,
    store: BlobStore,
    settings: Any,
    device_id: str | None,
    chunks: AsyncIterator[bytes],
    *,
    declared: int | None,
    cap: int,
) -> tuple[str, int]:
    """Store one whole request body as a blob: `(sha256, size)`. For a client that sends a file
    in one request (the iPhone Shortcut) rather than in chunks.

    It reserves `declared` bytes (the cap when the length is not known) as `create_upload`
    does, streams into a temp file, hashing as it goes, and commits as `_finish` does. Never
    holds the body in memory. On every failure its row and temp file are removed, so nothing
    stays reserved: 413 `too_large` once the bytes pass `cap`, 400 `incomplete` when fewer (or
    more) bytes arrive than declared or the client goes away, 507 `quota_exceeded`."""
    if declared is not None and declared > cap:
        raise ApiError(413, "too_large", "This is too large.")
    limit = cap if declared is None else declared
    upload_id = new_id()
    await run_in_threadpool(_reserve, conn, store, settings, device_id, upload_id, limit)
    try:
        async with _locks.hold(upload_id):
            digest = hashlib.sha256()
            size = 0
            with store.tmp_path(upload_id).open("r+b", buffering=0) as f:
                try:
                    async for piece in chunks:
                        if not piece:
                            continue
                        size += len(piece)
                        if size > limit:
                            if declared is None:
                                raise ApiError(413, "too_large", "This is too large.")
                            raise _incomplete()
                        await run_in_threadpool(_write_and_hash, f, digest, piece)
                except ClientDisconnect:
                    raise _incomplete() from None
                if declared is not None and size != declared:
                    raise _incomplete()
                await run_in_threadpool(os.fsync, f.fileno())
            sha256 = digest.hexdigest()
            await run_in_threadpool(_commit, conn, store, upload_id, sha256, size)
    except BaseException:
        _discard(conn, store, upload_id)
        raise
    return sha256, size


class BlobCheck(BaseModel):
    sha256: Annotated[list[Any], Field(max_length=MAX_CHECK_HASHES)]


def _batches(hashes: list[str]) -> list[tuple[list[str], str]]:
    return [
        (hashes[i : i + _CHECK_BATCH], ",".join("?" * len(hashes[i : i + _CHECK_BATCH])))
        for i in range(0, len(hashes), _CHECK_BATCH)
    ]


@router.post("/blobs/check")
def check_blobs(body: BlobCheck, request: Request, conn: Conn) -> dict[str, list[str]]:
    """Which hashes the server holds: a row and its file. The client skips the upload of a blob
    reported present and posts its item next, so the answer also restarts its grace against GC."""
    wanted = list(dict.fromkeys(_normal_sha256(h) for h in body.sha256))
    store = _store(request)
    # A read first, so a check of new content takes no write lock.
    if not any(
        conn.execute(f"SELECT 1 FROM blobs WHERE sha256 IN ({marks}) LIMIT 1", batch).fetchone()
        for batch, marks in _batches(wanted)
    ):
        return {"present": []}
    present: set[str] = set()
    # One write transaction decides: a row this refreshes cannot be collected before the item
    # that uses it is posted, and GC unlinks files only under this lock, so the file check holds.
    with db.tx(conn):
        now = to_iso(now_utc())
        for batch, marks in _batches(wanted):
            refreshed = conn.execute(
                f"UPDATE blobs SET created_at = ? WHERE sha256 IN ({marks}) RETURNING sha256",
                [now, *batch],
            ).fetchall()
            present.update(r[0] for r in refreshed if store.exists(r[0]))
    return {"present": [h for h in wanted if h in present]}
