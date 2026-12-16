"""The agent's status file, `<config_dir>/agent/status.json`: what `drop doctor` and `drop agent
service status` read about the running agent. Written whole each time (atomically), never
appended. `last_error` is a code, never text from the server; times are ISO-8601 UTC.
`problems` holds `Policy.problems`, the agent's own sentences about roots it cannot use: they
name paths, so they are kept here and never logged. `paused` says the agent is paused
(`drop agent pause`); `web_url` is the server's web address as `/me` gave it, checked to be an
`http(s)` origin (`drop.agent.runner.web_origin`), or None."""
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from drop.common.fsops import write_atomically
from drop.common.timeutil import to_iso

FIELDS = frozenset({"pid", "version", "runs_as", "started_at", "heartbeat_at", "connected",
                    "connected_since", "last_error", "stopped_at", "previous_unclean_stop",
                    "problems", "paused", "web_url"})
# An error code, as the server's and the CLI's are: never a sentence that could hold its text.
ERROR_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")


def write_status(path: Path, **fields: Any) -> None:
    """Sets `fields` in the status file and keeps the rest. A write that sets `started_at` (a
    run's first) begins a new run: nothing of the previous run is kept but
    `previous_unclean_stop`, which says whether that run ended without writing `stopped_at`
    (killed, or the machine lost power). Datetimes are written with `to_iso`."""
    unknown = set(fields) - FIELDS
    if unknown:
        raise TypeError(f"not a status field: {', '.join(sorted(unknown))}")
    last_error = fields.get("last_error")
    if last_error is not None and not (isinstance(last_error, str)
                                       and ERROR_CODE.fullmatch(last_error)):
        raise ValueError("last_error must be an error code or None")
    if "paused" in fields and not isinstance(fields["paused"], bool):
        raise ValueError("paused must be a bool")
    if "web_url" in fields and not (fields["web_url"] is None or isinstance(fields["web_url"], str)):
        raise ValueError("web_url must be a string or None")
    fields = {k: to_iso(v) if isinstance(v, datetime) else v for k, v in fields.items()}
    previous = read_status(path)
    if "started_at" in fields:
        status = {"previous_unclean_stop": previous is not None and not previous.get("stopped_at")}
    else:
        status = dict(previous or {})
    status.update(fields)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_atomically(path, json.dumps(status, indent=2) + "\n", newline="\n")


def read_status(path: Path) -> dict | None:
    """The status file's contents; None when there is none or it does not read as one."""
    try:
        status = json.loads(Path(path).read_bytes())
    except (OSError, ValueError):
        return None
    return status if isinstance(status, dict) else None
