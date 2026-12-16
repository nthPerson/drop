"""File downloads, thumbnails and zip downloads: `/api/v1/items/{id}/files/{idx}`, `.../zip`.

Files are untrusted. Only the stored media type decides how a file is sent, never its content:
a type in `INLINE_TYPES` is served as itself, anything else as an `application/octet-stream`
attachment. Every file response also carries a sandboxing CSP, `nosniff` and a same-origin
resource policy, so a file can never run as a page on the app's origin.

Bodies are streamed in chunks from files opened in worker threads; nothing is read whole.
A zip's `Content-Length` comes from a dry run of the same writer over zeros (`zip_length`).
"""

import io
import os
import re
import sqlite3
import stat
import zipfile
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, BinaryIO

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from drop.common.ids import is_id
from drop.common.paths import content_disposition
from drop.common.timeutil import from_iso
from drop.server import db
from drop.server.access import require_owner
from drop.server.blobs import BlobStore
from drop.server.errors import not_found

INLINE_TYPES = frozenset({
    "image/png", "image/jpeg", "image/gif", "image/webp", "image/avif",
    "audio/mpeg", "audio/mp4", "audio/ogg", "audio/wav", "video/mp4", "video/webm",
})
CHUNK = 256 * 1024
_SAFETY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "sandbox; default-src 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Accept-Ranges": "bytes",
}
_ZIP_HEADERS = {k: v for k, v in _SAFETY_HEADERS.items() if k != "Accept-Ranges"}
_OCTET = "application/octet-stream"
_INDEX = re.compile(r"[0-9]{1,9}")
_RANGE = re.compile(r"bytes=([0-9]{1,18})?-([0-9]{1,18})?")

router = APIRouter(dependencies=[Depends(require_owner)])
Conn = Annotated[sqlite3.Connection, Depends(db.get_conn)]


@dataclass(frozen=True)
class Entry:
    path: str
    sha256: str
    thumb_sha256: str | None
    mime: str
    size: int  # as stored with the item, so a caller can refuse a large file before opening it


def file_entry(conn: sqlite3.Connection, item_id: str, idx: str) -> Entry:
    """The file entry `idx` of a live item; 404 for anything else (also a folder entry). Used by
    the download routes and the connector's `drop_read`."""
    row = None
    if is_id(item_id) and _INDEX.fullmatch(idx):
        row = conn.execute(
            "SELECT e.rel_path, e.blob_sha256, e.thumb_sha256, e.mime, e.size FROM item_entries e"
            " JOIN items i ON i.id = e.item_id"
            " WHERE e.item_id = ? AND e.idx = ? AND e.type = 'file' AND i.deleted_at IS NULL",
            (item_id, int(idx)),
        ).fetchone()
    if row is None:
        raise not_found()
    return Entry(row["rel_path"], row["blob_sha256"], row["thumb_sha256"], row["mime"],
                 row["size"])


def _open_blob(blobs: BlobStore, sha256: str) -> BinaryIO:
    try:
        return blobs.open(sha256)
    except FileNotFoundError:
        raise not_found() from None


def _parse_range(header: str | None, size: int) -> tuple[int, int] | None | str:
    """The inclusive byte range to send, None for "send it all", or "unsatisfiable".

    One range of the forms `a-b`, `a-` and `-n` is honoured. Anything else (malformed,
    several ranges, another unit) is ignored, which HTTP allows. An empty file has no
    satisfiable range, so it is always sent whole.
    """
    match = _RANGE.fullmatch(header.strip()) if header else None
    if match is None or size == 0:
        return None
    first, last = match.groups()
    if first is None:
        if last is None:
            return None
        if int(last) == 0:
            return "unsatisfiable"
        return max(size - int(last), 0), size - 1
    start = int(first)
    end = size - 1 if last is None else min(int(last), size - 1)
    if start >= size or start > end:
        return "unsatisfiable"
    return start, end


class _FileResponse(StreamingResponse):
    """Streams `length` bytes of an open file and closes the file when the response ends."""

    def __init__(self, file: BinaryIO, length: int, *, status: int, headers: dict[str, str],
                 media_type: str) -> None:
        super().__init__(self._chunks(file, length), status_code=status, headers=headers,
                         media_type=media_type)
        self._file = file

    @staticmethod
    async def _chunks(file: BinaryIO, remaining: int) -> AsyncIterator[bytes]:
        while remaining > 0:
            data = await run_in_threadpool(file.read, min(CHUNK, remaining))
            if not data:
                return  # the file shrank under us; the client sees a short body
            remaining -= len(data)
            yield data

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._file.close()


def _file_response(
    request: Request, file: BinaryIO, media_type: str, disposition: str | None
) -> Response:
    try:
        size = os.fstat(file.fileno()).st_size
        headers = dict(_SAFETY_HEADERS)
        if disposition is not None:
            headers["Content-Disposition"] = disposition
        wanted = _parse_range(request.headers.get("range"), size)
        if wanted == "unsatisfiable":
            file.close()
            return JSONResponse(
                {"error": {"code": "range_not_satisfiable",
                           "message": "That byte range is outside the file."}},
                status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"},
            )
        if isinstance(wanted, tuple):
            start, end = wanted
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        else:
            start, end, status = 0, size - 1, 200
        length = end - start + 1
        headers["Content-Length"] = str(length)
        file.seek(start)
        return _FileResponse(file, length, status=status, headers=headers, media_type=media_type)
    except BaseException:
        file.close()
        raise


@router.get("/items/{item_id}/files/{idx}")
def download_file(item_id: str, idx: str, request: Request, conn: Conn,
                  download: str | None = None) -> Response:
    entry = file_entry(conn, item_id, idx)
    file = _open_blob(request.app.state.blobs, entry.sha256)
    mime = entry.mime.split(";", 1)[0].strip().lower()
    inline = mime in INLINE_TYPES and download != "1"
    media_type = mime if mime in INLINE_TYPES else _OCTET
    name = entry.path.rsplit("/", 1)[-1]
    return _file_response(request, file, media_type, content_disposition(name, inline))


@router.get("/items/{item_id}/files/{idx}/thumb")
def download_thumb(item_id: str, idx: str, request: Request, conn: Conn) -> Response:
    entry = file_entry(conn, item_id, idx)
    if entry.thumb_sha256 is None:
        raise not_found()
    file = _open_blob(request.app.state.blobs, entry.thumb_sha256)
    return _file_response(request, file, "image/webp", None)


class _Sink(io.RawIOBase):
    """An unseekable write target: `zipfile` appends here and the stream drains it."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []

    def writable(self) -> bool:
        return True

    def write(self, b) -> int:  # type: ignore[override]
        self._parts.append(bytes(b))
        return len(b)

    def drain(self) -> bytes:
        data = b"".join(self._parts)
        self._parts.clear()
        return data


def _zip_time(stamp: datetime) -> tuple[int, int, int, int, int, int]:
    # The zip format holds 1980 to 2107 in two-second steps.
    stamp = min(max(stamp, datetime(1980, 1, 1, tzinfo=stamp.tzinfo)),
                datetime(2107, 12, 31, 23, 59, 58, tzinfo=stamp.tzinfo))
    return (stamp.year, stamp.month, stamp.day, stamp.hour, stamp.minute, stamp.second)


@dataclass(frozen=True)
class _ZipEntry:
    path: str
    is_dir: bool
    sha256: str | None
    size: int
    mode_exec: bool
    stamp: datetime


class BlobSizeError(OSError):
    """A stored file is not the size its item records. Raised mid-stream it aborts the response,
    so the client sees a body shorter than its `Content-Length` (an error), never a padded or
    silently short archive. The message names nothing: a logged traceback must not hold content."""

    def __init__(self) -> None:
        super().__init__("a stored file is not the size its item records")


class _Zeros(io.RawIOBase):
    """`size` zero bytes, handed out one read at a time: the dry run's stand-in for a blob."""

    def __init__(self, size: int) -> None:
        self._left = size

    def readable(self) -> bool:
        return True

    def read(self, n: int = -1) -> bytes:  # type: ignore[override]
        n = self._left if n < 0 else min(n, self._left)
        self._left -= n
        return bytes(n)


def _zip_parts(
    entries: list[_ZipEntry], open_source: Callable[[_ZipEntry], BinaryIO]
) -> Iterator[bytes]:
    """The archive, one bounded step per part: at most one CHUNK of file data plus headers.

    Both the response and `zip_length` run this, so the length is exact by construction: every
    byte but the file data and CRCs follows from the entries alone (names, sizes, modes, stamps
    from the database; Zip64 decided by the declared size and the offsets). Each file is read for
    exactly its recorded size; a source that ends early or has more raises `BlobSizeError`.
    """
    sink = _Sink()
    archive = zipfile.ZipFile(sink, "w", zipfile.ZIP_STORED)  # unseekable: streams, Zip64 as needed
    target = None
    try:
        for entry in entries:
            if entry.is_dir:
                info = zipfile.ZipInfo(entry.path + "/", _zip_time(entry.stamp))
                info.external_attr = (0o40755 << 16) | 0x10
                archive.writestr(info, b"")
                yield sink.drain()
                continue
            info = zipfile.ZipInfo(entry.path, _zip_time(entry.stamp))
            info.compress_type = zipfile.ZIP_STORED
            info.file_size = entry.size  # lets zipfile switch to Zip64 only for a large file
            info.external_attr = (0o100755 if entry.mode_exec else 0o100644) << 16
            source = open_source(entry)
            try:
                target = archive.open(info, "w")
                remaining = entry.size
                while remaining > 0:
                    data = source.read(min(CHUNK, remaining))
                    if not data:
                        raise BlobSizeError
                    target.write(data)
                    remaining -= len(data)
                    yield sink.drain()
                if source.read(1):
                    raise BlobSizeError
                target.close()
                target = None
            finally:
                source.close()  # a cancelled stream (client gone) stops here without reading on
            yield sink.drain()
        archive.close()
        yield sink.drain()
    finally:
        # Abandoned midway (client gone, or a size error): settle zipfile's state into the sink,
        # which nobody drains again, so it is not left to complain from its deallocator.
        if target is not None:
            target.close()
        archive.close()  # does nothing after the normal close above


def zip_length(entries: list[_ZipEntry]) -> int:
    """The exact byte length of the archive `_zip_stream` sends for `entries`: the same writer
    over zeros. Reads no blob and holds one part at a time, never the item's size."""
    return sum(len(part) for part in _zip_parts(entries, lambda e: _Zeros(e.size)))


async def _zip_stream(
    entries: list[_ZipEntry], open_source: Callable[[_ZipEntry], BinaryIO]
) -> AsyncIterator[bytes]:
    parts = _zip_parts(entries, open_source)
    try:
        while (part := await run_in_threadpool(next, parts, None)) is not None:
            if part:
                yield part
    finally:
        parts.close()  # no await here: a cancelled stream's clean-up is cancelled again


def _blob_has_size(blobs: BlobStore, sha256: str, size: int) -> bool:
    try:
        st = os.stat(blobs.path(sha256))
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size == size


def _zip_name(item_id: str, kind: str, title: str | None, entries: list[_ZipEntry]) -> str:
    if title:
        return f"{title}.zip"
    if kind == "files" and entries:
        name = entries[0].path.rsplit("/", 1)[-1]
        stem = name.rsplit(".", 1)[0] or name
        more = len(entries) - 1
        return f"{stem} and {more} more.zip" if more else f"{stem}.zip"
    return f"drop-{item_id}.zip"


@router.get("/items/{item_id}/zip")
def download_zip(item_id: str, request: Request, conn: Conn) -> Response:
    item = None
    if is_id(item_id):
        item = conn.execute(
            "SELECT kind, title, created_at FROM items WHERE id = ? AND deleted_at IS NULL",
            (item_id,),
        ).fetchone()
    if item is None or item["kind"] not in ("files", "dir"):
        raise not_found()
    created = from_iso(item["created_at"])
    entries = [
        _ZipEntry(r["rel_path"], r["type"] == "dir", r["blob_sha256"], r["size"],
                  bool(r["mode_exec"]), from_iso(r["mtime"]) if r["mtime"] else created)
        for r in conn.execute(
            "SELECT rel_path, type, blob_sha256, size, mode_exec, mtime FROM item_entries"
            " WHERE item_id = ? ORDER BY idx", (item_id,))
    ]
    blobs: BlobStore = request.app.state.blobs
    # Decided before the first byte: once the archive has started, a gap could only truncate it.
    # A blob of another size than recorded would break the promised length, so it counts as gone.
    if any(e.sha256 is not None and not _blob_has_size(blobs, e.sha256, e.size) for e in entries):
        raise not_found()
    length = zip_length(entries)  # this handler runs in a worker thread, before the response
    name = _zip_name(item_id, item["kind"], item["title"], entries)

    def open_blob(entry: _ZipEntry) -> BinaryIO:
        assert entry.sha256 is not None  # only file entries are opened
        return blobs.open(entry.sha256)

    return StreamingResponse(
        _zip_stream(entries, open_blob),
        media_type="application/zip",
        headers={**_ZIP_HEADERS, "Content-Disposition": content_disposition(name, False),
                 "Content-Length": str(length)},
    )
