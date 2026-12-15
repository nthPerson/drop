"""Uploading planned items: hash, skip what the server holds, send the rest in resumable chunks,
then create the item. The same protocol as the web uploader (`web/src/api/uploader.ts`).

File bytes go from disk to the request a chunk at a time; a file is never read whole.
"""

import hashlib
import mimetypes
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, BinaryIO

from drop.cli.api import ApiClient
from drop.cli.errors import EXIT_REFUSED, EXIT_UNREACHABLE, CliError
from drop.cli.walk import LocalFile, PlannedItem

MAX_FAILURES = 5  # in a row, without the server's count moving
BACKOFF_S = (1, 2, 4, 8)  # before the 2nd .. 5th attempt
_HASH_BLOCK = 1 << 20
_DEFAULT_MIME = "application/octet-stream"

Progress = Callable[[int, int], None]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(_HASH_BLOCK):
            digest.update(block)
    return digest.hexdigest()


def file_changed(rel: str) -> CliError:
    """A planned file that is gone, unreadable, shorter or edited since it was walked."""
    return CliError("file_changed", f"{rel} changed or went away while it was being sent.",
                    exit_code=EXIT_REFUSED, hint="Send it again once it is finished.")


def _hash(local: LocalFile) -> str:
    try:
        return sha256_file(local.path)
    except OSError:
        raise file_changed(local.rel) from None


class Uploader:
    """Sends one file into a new upload. A chunk that fails with exit 4 (the server could not be
    reached, or failed) is retried after a back-off, from what the server says it holds; five
    failures in a row give up. Giving up or an interrupt releases the upload (its quota
    reservation) and re-raises."""

    def __init__(self, api: ApiClient, chunk_bytes: int, *, progress: Progress | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.api = api
        self.chunk_bytes = chunk_bytes
        self.progress = progress
        self.sleep = sleep

    def upload(self, local: LocalFile, sha256: str) -> None:
        created = self.api.post_json("/api/v1/uploads", {"size": local.size})
        path = f"/api/v1/uploads/{created['id']}"
        try:
            try:
                with open(local.path, "rb") as f:
                    self._send_chunks(f, path, local, created["received"])
            except OSError:
                raise file_changed(local.rel) from None
            try:
                self.api.post_json(f"{path}/finish", {"sha256": sha256})
            except CliError as e:
                if e.code != "hash_mismatch":
                    raise
                # The bytes sent are not the bytes hashed: the file was edited meanwhile.
                raise file_changed(local.rel) from None
        except BaseException:
            self._release(path)
            raise

    def _release(self, path: str) -> None:
        try:
            self.api.delete(path)
        except CliError:
            pass  # best effort: the server's sweep removes what is left

    def _send_chunks(self, f: BinaryIO, path: str, local: LocalFile, offset: int) -> None:
        failures = 0
        while offset < local.size:
            attempt = offset
            try:
                f.seek(offset)
                data = f.read(min(self.chunk_bytes, local.size - offset))
                if not data:
                    raise file_changed(local.rel)
                received = self.api.put_bytes(path, data, {"offset": offset})["received"]
                if received <= offset:
                    raise CliError("no_progress", "The upload is not making progress.",
                                   exit_code=EXIT_UNREACHABLE)
                offset, failures = received, 0
                self._report(offset, local.size)
                continue
            except CliError as e:
                if e.code != "offset_gap":  # a gap: the server lost bytes; go on from its count
                    failures = self._failed(failures, e)
            offset, failures = self._received(path, failures)
            if offset > attempt:
                failures = 0
            self._report(offset, local.size)

    def _received(self, path: str, failures: int) -> tuple[int, int]:
        """How many bytes the server holds, asked until it answers or the budget is spent."""
        while True:
            try:
                return self.api.get_json(path)["received"], failures
            except CliError as e:
                failures = self._failed(failures, e)

    def _failed(self, failures: int, error: CliError) -> int:
        """One more failure in a row: back off, or re-raise `error` when it is not worth
        retrying or the budget is spent."""
        failures += 1
        if error.exit_code != EXIT_UNREACHABLE or failures >= MAX_FAILURES:
            raise error
        self.sleep(BACKOFF_S[failures - 1])
        return failures

    def _report(self, done: int, total: int) -> None:
        if self.progress is not None:
            self.progress(done, total)


def _mime(rel: str) -> str:
    return mimetypes.guess_type(rel)[0] or _DEFAULT_MIME


def _too_large(item: PlannedItem, limit: int) -> CliError:
    return CliError("item_too_large",
                    f"{item.title} is {sum(f.size for f in item.files)} bytes; the server takes "
                    f"at most {limit} bytes in one item.",
                    exit_code=EXIT_REFUSED, hint="Send it in smaller parts.")


def send_items(api: ApiClient, items: list[PlannedItem], *, note: str | None, pin: bool,
               server: dict[str, Any], progress: Progress | None = None,
               deliver: dict[str, Any] | None = None,
               ) -> tuple[list[dict[str, Any]], int, int]:
    """Uploads and creates each item; returns the created items, the bytes uploaded and the
    bytes the server already held. Every item too large is refused before anything is sent.
    With `deliver` (a C2 destination), each item is created with one delivery there."""
    limit = server["max_item_bytes"]
    for item in items:
        if sum(f.size for f in item.files) > limit:
            raise _too_large(item, limit)
    uploader = Uploader(api, server["chunk_bytes"], progress=progress)
    sent: set[str] = set()  # hashes uploaded in this run
    created: list[dict[str, Any]] = []
    uploaded = reused = 0
    for item in items:
        hashes = {f.path: _hash(f) for f in item.files}
        present = set(api.post_json("/api/v1/blobs/check",
                                    {"sha256": sorted(set(hashes.values()))})["present"])
        moved = _upload(uploader, item, hashes, skip=present | sent)
        body: dict[str, Any] = {
            "kind": item.kind,
            "pin": pin,
            "entries": [{"path": f.rel, "sha256": hashes[f.path], "size": f.size,
                         "mime": _mime(f.rel), "mode_exec": f.mode_exec, "mtime": f.mtime}
                        for f in item.files],
        }
        if item.empty_dirs:
            body["empty_dirs"] = item.empty_dirs
        if note is not None:
            body["title"] = note
        if deliver is not None:
            body["deliver"] = deliver
        try:
            created.append(api.post_json("/api/v1/items", body))
        except CliError as e:
            if e.code != "unknown_blob":
                raise
            # The server lost content it reported as stored: send every file once more.
            uploaded += moved
            moved = _upload(uploader, item, hashes, skip=set())
            created.append(api.post_json("/api/v1/items", body))
        uploaded += moved
        reused += sum(f.size for f in item.files) - moved
        sent.update(hashes.values())
    return created, uploaded, reused


def _upload(uploader: Uploader, item: PlannedItem, hashes: dict, *, skip: set[str]) -> int:
    """Uploads each file of `item` whose content is not in `skip`, each content once; returns
    the bytes sent."""
    done = set(skip)
    moved = 0
    for f in item.files:
        if hashes[f.path] not in done:
            uploader.upload(f, hashes[f.path])
            done.add(hashes[f.path])
            moved += f.size
    return moved
