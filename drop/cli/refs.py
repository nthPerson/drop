"""How a command names an item (`ID`, `latest`, `latest:image`) and a time (`--since`)."""

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from drop.cli.api import ApiClient
from drop.cli.errors import EXIT_NOT_FOUND, EXIT_USAGE, CliError
from drop.common.ids import is_id
from drop.common.timeutil import to_iso

KINDS = ("text", "link", "file", "files", "dir", "image")  # as `GET /api/v1/items?kind=`

_UNITS = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}
_RELATIVE = re.compile(r"([0-9]{1,9})([mhdw])")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_LOCAL = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}")
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def resolve_ref(api: ApiClient, ref: str) -> dict[str, Any]:
    """The full item `ref` names: an item id, `latest`, or `latest:<kind>`."""
    if is_id(ref.upper()):
        return api.get_json(f"/api/v1/items/{ref.upper()}")
    head, sep, kind = ref.partition(":")
    if head != "latest" or (sep and kind not in KINDS):
        raise CliError("bad_ref", f"{ref!r} is not an item id, latest or latest:KIND.",
                       exit_code=EXIT_USAGE, hint=f"KIND is one of {', '.join(KINDS)}.")
    params = {"limit": 1, **({"kind": kind} if sep else {})}
    page = api.get_json("/api/v1/items", params)["items"]
    if not page:
        raise CliError("not_found", f"No item matches {ref}.", exit_code=EXIT_NOT_FOUND)
    return api.get_json(f"/api/v1/items/{page[0]['id']}")


def parse_since(value: str, now: datetime) -> str:
    """A start time as `to_iso`: `30m`, `2h`, `3d` or `2w` before `now`; `2026-12-14` (local
    midnight); `2026-12-14T10:00` (local time); or `2026-12-14T10:00:00Z` (UTC)."""
    try:
        if m := _RELATIVE.fullmatch(value):
            return to_iso(now - timedelta(**{_UNITS[m[2]]: int(m[1])}))
        if _UTC.fullmatch(value):
            return to_iso(datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC))
        if _LOCAL.fullmatch(value):
            return to_iso(datetime.strptime(value, "%Y-%m-%dT%H:%M").astimezone(UTC))
        if _DATE.fullmatch(value):
            return to_iso(datetime.strptime(value, "%Y-%m-%d").astimezone(UTC))
    except (ValueError, OverflowError, OSError):  # OSError: out of range for the local clock
        pass
    raise CliError("bad_since", f"{value!r} is not a time Drop understands.", exit_code=EXIT_USAGE,
                   hint="Use 30m, 2h, 3d, 2w, 2026-12-14, 2026-12-14T10:00 or "
                        "2026-12-14T10:00:00Z.")
