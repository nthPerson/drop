"""Feed items: validation, storage and the item JSON the web app renders.

Kinds: `text` (or `link` when the text is one http(s) URL), `file` (one file), `files` (two or
more loose files) and `dir` (one folder, possibly with empty sub-folders). File contents are
blobs already uploaded; an item only refers to them by hash.
"""

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from drop.common.ids import is_id, new_id
from drop.common.paths import PathError, has_unsafe_chars, validate_manifest
from drop.common.timeutil import from_iso, now_utc, to_iso
from drop.server import deliveries, search
from drop.server.access import Identity
from drop.server.blobs import BlobStore, normal_sha256
from drop.server.config import Settings
from drop.server.errors import ApiError, not_found
from drop.server.events import EventLog

MAX_TEXT_CHARS = 1_048_576
MAX_TITLE_CHARS = 256
LIST_ENTRIES_MAX = 50
LIST_RENAMES_MAX = 100  # per delivery result in a list page; the item and delivery routes give all
UNPIN_GRACE = timedelta(days=7)
_KINDS = frozenset({"text", "file", "files", "dir"})
LIST_KINDS = frozenset({"text", "link", "file", "files", "dir", "image"})
_ORIGINS = frozenset({"web", "share", "cli", "connector", "shortcut"})  # the schema's CHECK
_DEFAULT_MIME = "application/octet-stream"
_MIME = re.compile(r"[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,126}/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,126}")
_BATCH = 500
_TEXT_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # all C0 but \t \n \r, and DEL

_ITEM_COLUMNS = (
    "i.id, i.kind, i.title, i.body_text, i.origin, i.total_bytes, i.file_count, i.created_at, "
    "i.expires_at, i.pinned_at, d.id AS sender_id, d.name AS sender_name, d.kind AS sender_kind,"
    " t.id AS target_id, t.name AS target_name, t.kind AS target_kind"
)
_ITEM_FROM = (
    "items i LEFT JOIN devices d ON d.id = i.sender_device_id"
    " LEFT JOIN devices t ON t.id = i.target_device_id"
)
# A `file` item whose file is an image (`kind=image` in the list filter).
_IMAGE = (
    "(i.kind = 'file' AND EXISTS (SELECT 1 FROM item_entries e WHERE e.item_id = i.id"
    " AND e.type = 'file' AND e.mime LIKE 'image/%'))"
)


@dataclass(frozen=True)
class ListFilters:
    """What `list_items` narrows the feed to; every field set is ANDed. Values are validated."""

    pinned: bool | None = None
    kinds: frozenset[str] = frozenset()  # any of `LIST_KINDS`; empty means every kind
    sender_id: str | None = None
    since: str | None = None  # a `to_iso` timestamp; items created at or after it
    # Words (`search.parse_query`) that must each occur, literally, in the title, the text or an
    # entry's path (`search.where`).
    terms: tuple[str, ...] = ()


def parse_kinds(raw: str) -> frozenset[str]:
    """`text,link,...,image` as a set; 422 `bad_kind` for an empty or unknown member."""
    kinds = raw.split(",")
    if not all(k in LIST_KINDS for k in kinds):
        raise ApiError(422, "bad_kind", "kind is a comma list of text, link, file, files, dir "
                                        "and image.")
    return frozenset(kinds)


def unpinned_expiry(created_at: datetime, now: datetime, expiry_days: int) -> datetime:
    """When an unpinned item expires: its normal expiry, but never sooner than a week from now."""
    return max(created_at + timedelta(days=expiry_days), now + UNPIN_GRACE)


def _encodable(text: str) -> bool:
    """False for text holding lone surrogates (valid JSON escapes, but not storable)."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def is_link(text: str) -> bool:
    """True when all of `text` is one http(s) URL with a host, no whitespace, no controls."""
    if not text or any(c.isspace() for c in text) or has_unsafe_chars(text):
        return False
    try:
        url = urlsplit(text)
        url.port  # noqa: B018 -- raises ValueError for a malformed port
    except ValueError:
        return False
    return url.scheme.lower() in ("http", "https") and bool(url.hostname)


def _bad_entries(message: str = "These entries do not fit the item kind.") -> ApiError:
    return ApiError(422, "bad_entries", message)


def _unknown_blob() -> ApiError:
    return ApiError(422, "unknown_blob", "An entry refers to content that was not uploaded.")


def _title(payload: dict[str, Any]) -> str:
    title = payload.get("title", "")
    if title is None:
        title = ""
    if not isinstance(title, str) or len(title.strip()) > MAX_TITLE_CHARS:
        raise ApiError(422, "bad_title", f"A title has at most {MAX_TITLE_CHARS} characters.")
    # The title becomes a download name: no controls, bidi tricks or path separators.
    if not _encodable(title) or has_unsafe_chars(title) or "/" in title or "\\" in title:
        raise ApiError(422, "bad_title", "A title has no control characters or slashes.")
    return title.strip()


def _text(payload: dict[str, Any]) -> str:
    text = payload.get("text")
    text = text.strip() if isinstance(text, str) else ""
    if not 1 <= len(text) <= MAX_TEXT_CHARS:
        raise ApiError(422, "bad_text", f"A text has 1 to {MAX_TEXT_CHARS} characters.")
    if not _encodable(text) or _TEXT_CONTROL.search(text):
        raise ApiError(422, "bad_text", "A text has no control characters but tabs and newlines.")
    return text


def _sha(value: Any) -> str:
    sha256 = normal_sha256(value)  # either case, as finish and /blobs/check accept
    if sha256 is None:
        raise _bad_entries("A hash is 64 hexadecimal characters.")
    return sha256


def _entry(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or not isinstance(raw.get("path"), str):
        raise _bad_entries("Each entry needs a path, a hash and a size.")
    size = raw.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise _bad_entries("An entry size is a whole number of bytes.")
    mime = raw.get("mime")
    if mime is not None and not isinstance(mime, str):
        raise _bad_entries("A media type is a string.")
    # Anything but a plain `type/subtype` (it later becomes a Content-Type header) is dropped.
    mime = mime.lower() if mime and _MIME.fullmatch(mime) else _DEFAULT_MIME
    mode_exec = raw.get("mode_exec", False)
    if not isinstance(mode_exec, bool):
        raise _bad_entries("mode_exec is true or false.")
    mtime = raw.get("mtime")
    if mtime is not None:
        # Exactly the project's timestamp form; strptime alone would also take `T1:3:2Z`.
        try:
            exact = to_iso(from_iso(mtime)) == mtime
        except (TypeError, ValueError):
            exact = False
        if not exact:
            raise _bad_entries("mtime is a UTC timestamp such as 2026-12-14T19:03:22Z.")
    thumb = raw.get("thumb_sha256")
    return {
        "path": raw["path"],
        "sha256": _sha(raw.get("sha256")),
        "size": size,
        "mime": mime,
        "mode_exec": int(mode_exec),
        "mtime": mtime,
        "thumb_sha256": None if thumb is None else _sha(thumb),
    }


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise _bad_entries()
    return value


def _check_shape(kind: str, files: list[str], dirs: list[str]) -> None:
    if kind == "file" and (len(files) != 1 or dirs):
        raise _bad_entries("A file item has exactly one file.")
    if kind == "files" and (len(files) < 2 or dirs):
        raise _bad_entries("A files item has two or more files.")
    if kind in ("file", "files") and any("/" in p for p in files):
        raise _bad_entries("Loose files have no folder in their path.")
    if kind == "dir":
        if not files and not dirs:
            raise _bad_entries("A folder item has at least one file or folder.")
        if len({p.split("/", 1)[0] for p in files + dirs}) != 1:
            raise _bad_entries("All paths in a folder item start with the same folder.")
        if any("/" not in p for p in files):
            raise _bad_entries("The top of a folder item is a folder, not a file.")


def _check_blobs(conn: sqlite3.Connection, blobs: BlobStore, entries: list[dict]) -> None:
    stated: dict[str, int | None] = {}
    for e in entries:
        if stated.setdefault(e["sha256"], e["size"]) != e["size"]:
            raise _unknown_blob()
    for e in entries:  # a second pass: thumbnails have no stated size, and may also be entries
        if e["thumb_sha256"] is not None:
            stated.setdefault(e["thumb_sha256"], None)
    hashes = list(stated)
    for i in range(0, len(hashes), _BATCH):
        batch = hashes[i : i + _BATCH]
        marks = ",".join("?" * len(batch))
        found = dict(
            conn.execute(f"SELECT sha256, size FROM blobs WHERE sha256 IN ({marks})", batch)
            .fetchall()
        )
        for h in batch:
            if h not in found or stated[h] not in (None, found[h]) or not blobs.exists(h):
                raise _unknown_blob()


def create_item(
    conn: sqlite3.Connection,
    events: EventLog,
    blobs: BlobStore,
    settings: Settings,
    identity: Identity,
    payload: dict[str, Any],
    *,
    origin: str = "web",
    guard: Callable[[sqlite3.Connection], None] | None = None,
) -> dict[str, Any]:
    """Validate and store a new item. `origin` is the listener it came through. With a
    `deliver` destination the item and its delivery are stored together, or neither is.
    `guard(conn)` runs first inside the write transaction; whatever it raises stores nothing."""
    if origin not in _ORIGINS:
        raise ValueError(f"unknown item origin {origin!r}")
    dest = None
    if "deliver" in payload:
        deliveries.via(origin)
        dest = deliveries.parse_destination(payload["deliver"])
    if identity.device_id is None:
        raise ApiError(428, "device_required", "Register this device before sending items.")
    kind = payload.get("kind")
    if kind not in _KINDS:
        raise ApiError(422, "bad_kind", "An item kind is text, file, files or dir.")
    pin = payload.get("pin", False)
    if not isinstance(pin, bool):
        raise ApiError(422, "bad_pin", "pin is true or false.")
    title = _title(payload)
    raw_entries = _as_list(payload.get("entries"))
    raw_dirs = _as_list(payload.get("empty_dirs"))

    text: str | None = None
    entries: list[dict[str, Any]] = []
    dirs: list[str] = []
    if kind == "text":
        if raw_entries or raw_dirs:
            raise _bad_entries("A text item has no entries.")
        text = _text(payload)
        if is_link(text):
            kind = "link"
    else:
        if payload.get("text") is not None:
            raise ApiError(422, "bad_text", "Only a text item carries text.")
        entries = [_entry(e) for e in raw_entries]
        if not all(isinstance(d, str) for d in raw_dirs):
            raise _bad_entries("An empty folder is a path.")
        try:
            paths = validate_manifest([e["path"] for e in entries] + raw_dirs)
        except PathError as exc:
            raise ApiError(422, "bad_path", f"A path is not acceptable ({exc.code}).") from None
        for e, path in zip(entries, paths, strict=False):
            e["path"] = path
        dirs = paths[len(entries) :]
        _check_shape(kind, paths[: len(entries)], dirs)
        if kind == "dir" and not title:
            title = paths[0].split("/", 1)[0]

    total = sum(e["size"] for e in entries)
    if total > settings.max_item_bytes:
        raise ApiError(413, "item_too_large", "This item is larger than the server accepts.")

    item_id = new_id()
    created = now_utc()
    expires = None if pin else to_iso(created + timedelta(days=settings.expiry_days))

    def write() -> None:  # one transaction: the item, its entries, index row, event, delivery
        with events.tx():
            if guard is not None:
                guard(conn)
            # Inside the write transaction, so no blob can vanish between this check and the insert.
            _check_blobs(conn, blobs, entries)
            conn.execute(
                "INSERT INTO items (id, kind, title, body_text, sender_device_id, origin, total_bytes,"
                " file_count, created_at, expires_at, pinned_at, pinned_by_device_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (item_id, kind, title, text, identity.device_id, origin, total, len(entries),
                 to_iso(created), expires, to_iso(created) if pin else None,
                 identity.device_id if pin else None),
            )
            conn.executemany(
                "INSERT INTO item_entries (item_id, idx, rel_path, type, blob_sha256, thumb_sha256,"
                " size, mime, mode_exec, mtime) VALUES (?, ?, ?, 'file', ?, ?, ?, ?, ?, ?)",
                [(item_id, idx, e["path"], e["sha256"], e["thumb_sha256"], e["size"], e["mime"],
                  e["mode_exec"], e["mtime"]) for idx, e in enumerate(entries)],
            )
            conn.executemany(
                "INSERT INTO item_entries (item_id, idx, rel_path, type) VALUES (?, ?, ?, 'dir')",
                [(item_id, len(entries) + i, d) for i, d in enumerate(dirs)],
            )
            search.index_item_tx(conn, item_id)
            events.append("item.created", item_id=item_id, device_id=identity.device_id)
            if dest is not None:
                # A refused destination raises here and rolls the item back with it.
                deliveries.insert_tx(conn, events, item_id=item_id, dest=dest,
                                     requested_by=identity.device_id, requested_via=origin,
                                     now=created)
                conn.execute("UPDATE items SET target_device_id = ? WHERE id = ?",
                             (dest.target_id, item_id))

    search.retry_without_index(write)
    return get_item(conn, item_id, viewer=identity.device_id)


def _entry_json(row: sqlite3.Row) -> dict[str, Any]:
    is_file = row["type"] == "file"
    return {
        "idx": row["idx"],
        "path": row["rel_path"],
        "type": row["type"],
        "size": row["size"],
        "mime": row["mime"] if is_file else None,
        "has_thumb": row["thumb_sha256"] is not None,
        "sha256": row["blob_sha256"],  # None for a folder, as is mtime
        "mtime": row["mtime"],
        "mode_exec": bool(row["mode_exec"]),
    }


def _entries_of(conn: sqlite3.Connection, item_ids: list[str]) -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {i: [] for i in item_ids}
    for i in range(0, len(item_ids), _BATCH):
        batch = item_ids[i : i + _BATCH]
        marks = ",".join("?" * len(batch))
        rows = conn.execute(
            "SELECT item_id, idx, rel_path, type, size, mime, thumb_sha256, blob_sha256, mtime,"
            f" mode_exec FROM item_entries WHERE item_id IN ({marks}) ORDER BY item_id, idx",
            batch,
        )
        for row in rows:
            found[row["item_id"]].append(_entry_json(row))
    return found


def _item_json(row: sqlite3.Row) -> dict[str, Any]:
    sender = target = None
    if row["sender_id"] is not None:
        sender = {"id": row["sender_id"], "name": row["sender_name"], "kind": row["sender_kind"]}
    if row["target_id"] is not None:
        target = {"id": row["target_id"], "name": row["target_name"], "kind": row["target_kind"]}
    return {
        "id": row["id"],
        "kind": row["kind"],
        "title": row["title"],
        "text": row["body_text"],
        "sender": sender,
        "target_device": target,
        "origin": row["origin"],
        "total_bytes": row["total_bytes"],
        "file_count": row["file_count"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "pinned": row["pinned_at"] is not None,
        "entries": [],
        "deliveries": [],
        "for_this_device": False,
        "seen": False,
    }


def _add_receipts(
    conn: sqlite3.Connection, items: list[dict[str, Any]], viewer: str | None
) -> None:
    """Fill each item's `deliveries`, and `for_this_device` and `seen` as `viewer` sees them:
    the item has a delivery to the viewer that was not cancelled, and the viewer marked it seen."""
    ids = [it["id"] for it in items]
    found = deliveries.for_items(conn, ids)
    seen: set[str] = set()
    if viewer is not None:
        for i in range(0, len(ids), _BATCH):
            batch = ids[i : i + _BATCH]
            marks = ",".join("?" * len(batch))
            seen.update(r[0] for r in conn.execute(
                f"SELECT item_id FROM item_seen WHERE device_id = ? AND item_id IN ({marks})",
                (viewer, *batch),
            ))
    for it in items:
        it["deliveries"] = found[it["id"]]
        # "For this device" is decided here and in SQL by `_FOR_VIEWER` (`unread_count`,
        # `mark_seen`): change them together.
        it["for_this_device"] = viewer is not None and any(
            d["target"]["id"] == viewer and d["status"] != "cancelled" for d in it["deliveries"]
        )
        it["seen"] = it["for_this_device"] and it["id"] in seen


def get_item(conn: sqlite3.Connection, item_id: str, *, viewer: str | None = None) -> dict[str, Any]:
    """The live item with all of its entries and deliveries, as `viewer` (a device id) sees it;
    404 when missing or deleted."""
    row = None
    if is_id(item_id):
        row = conn.execute(
            f"SELECT {_ITEM_COLUMNS} FROM {_ITEM_FROM} WHERE i.id = ? AND i.deleted_at IS NULL",
            (item_id,),
        ).fetchone()
    if row is None:
        raise not_found()
    item = _item_json(row)
    item["entries"] = _entries_of(conn, [item_id])[item_id]
    _add_receipts(conn, [item], viewer)
    return item


def _where(before: str | None, filters: ListFilters) -> tuple[str, list[Any]]:
    """The list query's WHERE clause and its parameters; values are only ever bound."""
    clauses, params = ["i.deleted_at IS NULL"], []
    if before is not None:
        clauses.append("i.id < ?")
        params.append(before)
    if filters.pinned is not None:
        clauses.append("i.pinned_at IS NOT NULL" if filters.pinned else "i.pinned_at IS NULL")
    if filters.kinds:
        plain = sorted(filters.kinds - {"image"})
        either = []
        if plain:
            either.append(f"i.kind IN ({','.join('?' * len(plain))})")
            params += plain
        if "image" in filters.kinds:
            either.append(_IMAGE)
        clauses.append(f"({' OR '.join(either)})")
    if filters.sender_id is not None:
        clauses.append("i.sender_device_id = ?")
        params.append(filters.sender_id)
    if filters.since is not None:
        clauses.append("i.created_at >= ?")
        params.append(filters.since)
    if filters.terms:
        found, found_params = search.where(filters.terms)
        clauses.append(f"({found})")
        params += found_params
    return " AND ".join(clauses), params


def list_items(
    conn: sqlite3.Connection,
    before: str | None,
    limit: int,
    filters: ListFilters = ListFilters(),
    *,
    viewer: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Live items matching `filters`, newest first, older than `before`, as `viewer` (a device
    id) sees them; the cursor for the next page or None."""

    def run() -> list[sqlite3.Row]:
        where, params = _where(before, filters)  # again on LIKE after the index failed
        return conn.execute(
            f"SELECT {_ITEM_COLUMNS} FROM {_ITEM_FROM} WHERE {where} ORDER BY i.id DESC LIMIT ?",
            (*params, limit + 1),
        ).fetchall()

    rows = search.answered(run, filters.terms)
    more = len(rows) > limit
    items = [_item_json(r) for r in rows[:limit]]
    # The row's file_count only counts files, so count entries to decide on truncation.
    ids = [it["id"] for it in items]
    counts: dict[str, int] = {}
    for i in range(0, len(ids), _BATCH):
        batch = ids[i : i + _BATCH]
        marks = ",".join("?" * len(batch))
        counts.update(conn.execute(
            f"SELECT item_id, COUNT(*) FROM item_entries WHERE item_id IN ({marks})"
            " GROUP BY item_id",
            batch,
        ).fetchall())
    small = [i for i in ids if counts.get(i, 0) <= LIST_ENTRIES_MAX]
    entries = _entries_of(conn, small)
    for it in items:
        if it["id"] in entries:
            it["entries"] = entries[it["id"]]
        else:
            del it["entries"]
            it["entries_truncated"] = True
    _add_receipts(conn, items, viewer)
    for it in items:
        for d in it["deliveries"]:
            if d["result"] is not None:  # parsed once by `deliveries.for_items`; cut here
                d["result"]["renames"] = d["result"]["renames"][:LIST_RENAMES_MAX]
    return items, (items[-1]["id"] if more else None)


def count_items(conn: sqlite3.Connection, filters: ListFilters = ListFilters()) -> int:
    """How many live items match `filters`, on every page."""

    def run() -> int:
        where, params = _where(None, filters)
        return conn.execute(f"SELECT COUNT(*) FROM items i WHERE {where}", params).fetchone()[0]

    return search.answered(run, filters.terms)


def pinned_count(conn: sqlite3.Connection) -> int:
    """How many live items are pinned."""
    return conn.execute(
        "SELECT COUNT(*) FROM items WHERE deleted_at IS NULL AND pinned_at IS NOT NULL"
    ).fetchone()[0]


# The item (an SQL expression) has a delivery to the viewer (the next parameter) that was not
# cancelled: the SQL form of `for_this_device` in `_add_receipts`; change them together.
_FOR_VIEWER = (
    "EXISTS (SELECT 1 FROM deliveries d WHERE d.item_id = {item}"
    " AND d.target_device_id = ? AND d.status != 'cancelled')"
)


def unread_count(conn: sqlite3.Connection, viewer: str | None) -> int:
    """How many live items are for `viewer` (a delivery to it that was not cancelled) and not yet
    marked seen by it; 0 without a viewer."""
    if viewer is None:
        return 0
    # `_FOR_VIEWER` is "for this device", decided in Python too by `_add_receipts`: change them
    # together.
    return conn.execute(
        "SELECT COUNT(*) FROM items i WHERE i.deleted_at IS NULL"
        f" AND {_FOR_VIEWER.format(item='i.id')}"
        " AND NOT EXISTS (SELECT 1 FROM item_seen s WHERE s.item_id = i.id AND s.device_id = ?)",
        (viewer, viewer),
    ).fetchone()[0]


def mark_seen(
    conn: sqlite3.Connection, events: EventLog, item_id: str, viewer: str | None, now: datetime
) -> str | None:
    """`viewer` has seen the live item; returns when it first did, or None when the item is not
    for it (no delivery to it that was not cancelled): then nothing is recorded, so a later
    delivery of the item to it starts unread. Only the first time is recorded, and only it
    appends `item.seen`."""
    if viewer is None:
        raise ApiError(428, "device_required", "Register this device to mark items seen.")
    with events.tx():
        _live_row(conn, item_id)
        added = conn.execute(
            "INSERT OR IGNORE INTO item_seen (item_id, device_id, seen_at) SELECT ?, ?, ?"
            f" WHERE {_FOR_VIEWER.format(item='?')}",
            (item_id, viewer, to_iso(now), item_id, viewer),
        ).rowcount
        if added:
            events.append("item.seen", item_id=item_id, device_id=viewer)
        row = conn.execute(
            "SELECT seen_at FROM item_seen WHERE item_id = ? AND device_id = ?", (item_id, viewer)
        ).fetchone()
        return None if row is None else row[0]


def _live_row(conn: sqlite3.Connection, item_id: str) -> sqlite3.Row:
    row = None
    if is_id(item_id):
        row = conn.execute(
            "SELECT created_at, pinned_at, pinned_by_device_id FROM items"
            " WHERE id = ? AND deleted_at IS NULL",
            (item_id,),
        ).fetchone()
    if row is None:
        raise not_found()
    return row


def set_pinned(
    conn: sqlite3.Connection,
    events: EventLog,
    settings: Settings,
    item_id: str,
    pinned: bool,
    now: datetime,
    device_id: str | None = None,
    *,
    only_if_pinned_by: str | None = None,
    guard: Callable[[sqlite3.Connection], None] | None = None,
) -> dict[str, Any]:
    """Pin (no expiry) or unpin (see `unpinned_expiry`). Pinning a pinned item changes nothing,
    so the device that pinned it first stays its pinner. `device_id` is the acting device,
    recorded in the event and, for a pin, as the pinner. With `only_if_pinned_by`, an unpin of
    an item that device did not pin (a pin made before migration 0005 included) is refused
    with 409 `pinned_by_owner`. `guard(conn)` runs first inside the write transaction; whatever
    it raises changes nothing."""
    with events.tx():
        if guard is not None:
            guard(conn)
        row = _live_row(conn, item_id)
        if (row["pinned_at"] is not None) != pinned:
            if pinned:
                pinned_at, expires, pinned_by = to_iso(now), None, device_id
            else:
                if (only_if_pinned_by is not None
                        and row["pinned_by_device_id"] != only_if_pinned_by):
                    raise ApiError(409, "pinned_by_owner",
                                   "This item was pinned in Drop, not by Claude. Unpin it in the"
                                   " Drop app if it should expire.")
                created = from_iso(row["created_at"])
                pinned_at, pinned_by = None, None
                expires = to_iso(unpinned_expiry(created, now, settings.expiry_days))
            conn.execute(
                "UPDATE items SET pinned_at = ?, expires_at = ?, pinned_by_device_id = ?"
                " WHERE id = ?",
                (pinned_at, expires, pinned_by, item_id),
            )
            events.append("item.updated", item_id=item_id, device_id=device_id)
    return get_item(conn, item_id, viewer=device_id)


def delete_item(
    conn: sqlite3.Connection,
    events: EventLog,
    item_id: str,
    now: datetime,
    device_id: str | None = None,
) -> None:
    """Soft-delete: sets `deleted_at`, so the item leaves the feed and `get_item`, and cancels its
    open deliveries. `device_id` is the acting device, recorded in the events."""

    def write() -> None:
        with events.tx():
            _live_row(conn, item_id)
            conn.execute("UPDATE items SET deleted_at = ? WHERE id = ?", (to_iso(now), item_id))
            search.forget_tx(conn, [item_id])
            events.append("item.deleted", item_id=item_id, device_id=device_id)
            deliveries.end_open_tx(conn, events, item_ids=[item_id], status="cancelled",
                                   code="item_deleted", message="The item was deleted.",
                                   now=now, actor=device_id or "")

    search.retry_without_index(write)
