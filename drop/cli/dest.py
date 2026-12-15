"""Where `--to` sends something (contract C8), waiting for the receipt, and how a receipt reads
(C9, word for word as the web app's `receiptText` in `web/src/api/deliveries.ts`).

A delivery object the CLI prints (`summary`) never carries `item_label`: it can be the start of
a text, and feed text is shown only inside the boundary envelope.
"""

import argparse
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from drop.cli.api import ApiClient
from drop.cli.cmd_basic import match_device
from drop.cli.errors import (
    EXIT_INTERRUPTED,
    EXIT_NOT_FOUND,
    EXIT_REFUSED,
    EXIT_TIMEOUT,
    EXIT_USAGE,
    CliError,
)
from drop.cli.output import Result, terminal_safe
from drop.common.destinations import DEFAULT_ROOTS, normalize_sub
from drop.common.version import MIN_DELIVERY_SERVER_VERSION, parse_version

DEFAULT_TIMEOUT_S = 30.0
POLL_S = 1.0
FINAL = frozenset({"delivered", "failed", "cancelled", "expired"})
FAILED = frozenset({"failed", "cancelled", "expired"})
# The server's answers (422) to a destination it will not take, which `ApiClient` reports as a
# usage error (exit 1): a refused destination is exit 5 however it is found.
REFUSED_DESTINATION = frozenset({"bad_target", "unknown_root", "bad_sub", "inbox_only",
                                 "bad_destination", "cannot_deliver"})
_PATH_FORM = re.compile(r"[~/\\]|[A-Za-z]:([/\\]|$)")
SUB_HINT = ("Use plain folder names joined by /, such as receipts/2026: no .., drive letters or "
            "names Windows reserves.")
STATUS_HINT_IDS = 3  # delivery ids a hint names before it counts the rest
TO_HELP = ("deliver it to a machine: MACHINE (its inbox; a text becomes a notification), "
           "MACHINE:ROOT[/SUB], MACHINE:notify, or MACHINE:PATH inside one of its folders")


@dataclass(frozen=True)
class Target:
    device: dict
    mode: str  # folder or notify
    root: str | None
    sub: str

    def body(self) -> dict[str, Any]:
        """The destination body of contract C2."""
        return {"to": self.device["id"], "mode": self.mode, "root": self.root, "sub": self.sub}


# --- resolving a destination ----------------------------------------------------------------------


def resolve_destination(text: str, devices: list[dict], *, is_text: bool) -> Target:
    """The destination `text` names (C8) among `devices` (as `GET /devices` lists them). Without
    a root, a text or link is a notification and anything else goes to the inbox."""
    name, sep, rest = text.partition(":")
    device = _machine(name, devices)
    if not sep:
        return Target(device, "notify", None, "") if is_text \
            else Target(device, "folder", "inbox", "")
    if rest == "notify":
        return Target(device, "notify", None, "")
    if _PATH_FORM.match(rest):
        root, sub = _root_holding(device, rest)
    else:
        root, _, sub = rest.partition("/")
        if root not in _root_aliases(device):
            raise _unknown_root(device, f"{device['name']} has no folder called {root!r}.")
    return Target(device, "folder", root, _checked_sub(sub.rstrip("/")))


def _machine(name: str, devices: list[dict]) -> dict:
    """The live machine `name` names: its id, its name or one of its aliases, ASCII case
    ignored; a name wins over an alias. Browsers and phones are never candidates."""
    machines = [d for d in devices if d["kind"] == "machine" and not d.get("revoked_at")]
    names = ", ".join(sorted(d["name"] for d in machines))
    unknown = CliError("unknown_device", f"No machine is named {name!r}.",
                       exit_code=EXIT_NOT_FOUND,
                       hint=f"Machines: {names}." if names else "No machine is enrolled yet.")
    if not name.isascii():  # names and aliases are ASCII: no other letter folds into one
        raise unknown
    try:
        return match_device(machines, name, aliases=True)
    except CliError as error:
        if error.code == "unknown_device":
            raise unknown from None
        raise CliError(error.code, error.message, exit_code=error.exit_code,
                       hint="Give --to the machine's name, or its id from drop machines."
                       ) from None


def _agent(device: dict) -> dict | None:
    agent = device.get("agent")
    return agent if isinstance(agent, dict) else None


def _reported_roots(device: dict) -> list[dict]:
    agent = _agent(device)
    roots = agent.get("roots") if agent is not None else None
    return [r for r in roots or () if isinstance(r, dict) and isinstance(r.get("alias"), str)
            and isinstance(r.get("path"), str)]


def _root_aliases(device: dict) -> list[str]:
    """What the server accepts: the roots the agent reported, else the defaults."""
    if _agent(device) is None:
        return list(DEFAULT_ROOTS)
    return [r["alias"] for r in _reported_roots(device)]


def _unknown_root(device: dict, message: str) -> CliError:
    name = device["name"]
    if _agent(device) is None:
        hint = f"{name} accepts: {', '.join(DEFAULT_ROOTS)}."
    elif roots := _reported_roots(device):
        hint = f"{name} accepts: " + ", ".join(f"{r['alias']} ({r.get('configured') or r['path']})"
                                               for r in roots) + "."
    else:
        hint = f"{name} reported no folder it accepts; its agent.toml names them."
    return CliError("unknown_root", message, exit_code=EXIT_REFUSED, hint=terminal_safe(hint))


def _root_holding(device: dict, raw: str) -> tuple[str, str]:
    """The reported root whose path is the longest prefix of the path `raw` (`~` is the
    machine's home; on Windows, case is ignored and `\\` is `/`), and the rest of `raw` as the
    sub-folder."""
    name, agent = device["name"], _agent(device)
    if agent is None:
        raise CliError("unknown_root", f"{name} has not reported its folders yet.",
                       exit_code=EXIT_REFUSED,
                       hint=f"{name} has not reported its folders yet; use {name}:inbox or "
                            f"{name}:downloads.")
    windows = agent.get("platform") == "win32"

    def segments(path: str) -> list[str]:
        return (path.replace("\\", "/") if windows else path).rstrip("/").split("/")

    def same(a: str, b: str) -> bool:
        return a.lower() == b.lower() if windows else a == b

    path = segments(raw)
    if path[0] == "~":
        home = agent.get("home")
        if not isinstance(home, str) or not home:
            raise _unknown_root(device, f"{name} has not reported its home folder.")
        path = segments(home) + path[1:]
    best: tuple[str, int] | None = None
    for root in _reported_roots(device):
        prefix = segments(root["path"])
        if len(prefix) <= len(path) and all(map(same, prefix, path)) \
                and (best is None or len(prefix) > best[1]):
            best = (root["alias"], len(prefix))
    if best is None:
        raise _unknown_root(device, f"No folder {name} accepts holds {raw!r}.")
    return best[0], "/".join(path[best[1]:])


def _checked_sub(sub: str) -> str:
    try:
        return normalize_sub(sub)
    except ValueError:  # PathError is one
        raise CliError("bad_sub", f"{sub!r} is not a sub-folder Drop can deliver into.",
                       exit_code=EXIT_REFUSED, hint=SUB_HINT) from None


def _names(value: object) -> list[str] | None:
    """A list of strings from the server's error, made safe to print; None otherwise."""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return None
    return [terminal_safe(v) for v in value]


def refused(error: CliError, target: Target, api: ApiClient) -> CliError:
    """`error`, as exit 5 with a hint of its own when it is the server refusing the destination
    `target` (its roots or the machine changed since `/devices` was read); otherwise `error`."""
    if error.code not in REFUSED_DESTINATION or error.exit_code != EXIT_USAGE:
        return error
    name = target.device["name"]
    if error.code == "unknown_root":
        roots = _names(error.details.get("roots"))
        if roots is None:  # the server named none: read the machine's folders again
            fresh = next((d for d in devices(api) if d["id"] == target.device["id"]),
                         target.device)
            hint = _unknown_root(fresh, "").hint
        elif roots:
            hint = f"{name} accepts: {', '.join(roots)}."
        else:
            hint = f"{name} reported no folder it accepts; its agent.toml names them."
    elif error.code == "bad_target":
        machines = _names(error.details.get("machines"))
        hint = f"{name} is no longer an enrolled machine. " + (
            f"Machines: {', '.join(machines)}." if machines
            else "Run drop machines to see which are.")
    else:
        hint = {
            "bad_sub": SUB_HINT,
            "inbox_only": "Only the machine's inbox, with no sub-folder, can be chosen here.",
            "bad_destination": "This drop sent a destination the server does not understand; "
                               "run drop doctor.",
            "cannot_deliver": "This server does not take deliveries from this listener; run drop "
                              "doctor.",
        }[error.code]
    return CliError(error.code, error.message, exit_code=EXIT_REFUSED, hint=hint)


def require_deliveries(server: dict[str, Any]) -> None:
    """Refuses (exit 5, `server_too_old`) a server older than deliveries, before anything is
    sent: an older one ignores `deliver` and has no delivery routes. A version that is missing
    or cannot be read counts as too old."""
    theirs = server.get("version") if isinstance(server, dict) else None
    found = parse_version(theirs)
    if found is not None and found >= parse_version(MIN_DELIVERY_SERVER_VERSION):
        return
    shown = theirs if isinstance(theirs, str) and theirs else "an unknown version"
    raise CliError("server_too_old",
                   f"The Drop server runs {shown}; delivering to a machine needs "
                   f"{MIN_DELIVERY_SERVER_VERSION} or newer.", exit_code=EXIT_REFUSED,
                   hint="Upgrade the Drop server first. drop send and drop text without --to "
                        "work as before.")


def server_info(api: ApiClient) -> dict[str, Any]:
    return api.get_json("/api/v1/me")["server"]


def delivery_of(item: dict[str, Any]) -> dict[str, Any]:
    """The delivery an item was created with; a refusal (exit 5) when the server left it out."""
    deliveries = item.get("deliveries")
    if not deliveries:
        raise CliError("delivery_missing",
                       f"The server created item {item['id']} but not the delivery asked for.",
                       exit_code=EXIT_REFUSED,
                       hint=f"Run drop doctor. The item is in the feed: once the server takes "
                            f"deliveries, run drop deliver {item['id']} --to DEST.")
    return deliveries[-1]


# --- the command-line flags -----------------------------------------------------------------------


def _timeout(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        seconds = -1.0
    if not math.isfinite(seconds) or seconds < 0:
        raise argparse.ArgumentTypeError("the timeout is a number of seconds, 0 or more")
    return seconds


def add_arguments(p: argparse.ArgumentParser, *, required: bool = False) -> None:
    p.add_argument("--to", metavar="DEST", required=required, help=TO_HELP)
    wait = p.add_mutually_exclusive_group()
    wait.add_argument("--no-wait", action="store_true",
                      help="with --to: return at once, the delivery queued")
    wait.add_argument("--timeout", type=_timeout, metavar="S",
                      help=f"with --to: wait at most S seconds for the receipt (default "
                           f"{DEFAULT_TIMEOUT_S:g})")


def check_arguments(args: argparse.Namespace) -> None:
    """`--no-wait` and `--timeout` mean nothing without `--to`."""
    if args.to is None and (args.no_wait or args.timeout is not None):
        raise CliError("usage", "--no-wait and --timeout go with --to.", exit_code=EXIT_USAGE,
                       hint="Add --to MACHINE, or leave them out.")


# --- reading and waiting ----------------------------------------------------------------------


def devices(api: ApiClient) -> list[dict]:
    return api.get_json("/api/v1/devices")["devices"]


def wait_for(api: ApiClient, delivery_ids: list[str], *, timeout_s: float,
             sleep: Callable[[float], Any] = time.sleep,
             clock: Callable[[], float] = time.monotonic) -> list[dict]:
    """The deliveries, read once a second until every one is final or `timeout_s` has passed
    (read once, without sleeping, for 0). A final one is not read again."""
    deadline = clock() + timeout_s
    got: dict[str, dict] = {}
    while True:
        for delivery_id in delivery_ids:
            if delivery_id not in got or got[delivery_id]["status"] not in FINAL:
                got[delivery_id] = api.get_json(f"/api/v1/deliveries/{delivery_id}")
        left = deadline - clock()
        if all(got[i]["status"] in FINAL for i in delivery_ids) or left <= 0:
            return [got[i] for i in delivery_ids]
        sleep(min(POLL_S, left))


def outcome(deliveries: list[dict], online: dict[str, bool | None]) -> CliError | None:
    """After waiting: None when every delivery arrived, or when those still open wait for a
    machine that is offline (queued); `delivery_failed` (exit 5) when one failed, was cancelled
    or expired; `timed_out` (exit 6) when one is open while its machine is online."""
    for d in deliveries:
        if d["status"] in FAILED:
            error = d.get("error") or {}
            code = error.get("code") or d["status"]
            return CliError("delivery_failed", receipt_text(d, None), exit_code=EXIT_REFUSED,
                            hint=f"The reason's code is {code}; drop status {d['id']} --json "
                                 "shows the receipt.")
    for d in deliveries:
        if d["status"] not in FINAL and not is_queued(d, _online(d, online)):
            return CliError("timed_out",
                            f"{destination_text(d)} has not confirmed the delivery yet.",
                            exit_code=EXIT_TIMEOUT, hint=status_hint([d["id"]]))
    return None


def is_queued(d: dict, target_online: bool | None) -> bool:
    """The outcome rule's "queued": still open (`pending` or `claimed`) while its machine is
    offline. It decides both the `--json` word and exit 0 after a wait."""
    return d["status"] in ("pending", "claimed") and target_online is False


def _online(d: dict, online: dict[str, bool | None]) -> bool | None:
    return online.get(d["target"]["id"])


def status_hint(delivery_ids: list[str]) -> str:
    """`drop status <id> --json` for the first few deliveries, then how many more there are."""
    shown = ", ".join(f"drop status {i} --json" for i in delivery_ids[:STATUS_HINT_IDS])
    more = len(delivery_ids) - STATUS_HINT_IDS
    return f"{shown}, and {more} more." if more > 0 else shown


def report(api: ApiClient, data: dict[str, Any], lines: list[str], deliveries: list[dict], *,
           wait: bool, timeout_s: float | None) -> Result:
    """`data` and `lines` with the deliveries' receipts, after waiting for them unless `wait` is
    false; a failure or a time-out (C9's outcome rule) is reported in the result itself, so
    the receipts are printed with it."""
    error = None
    online: dict[str, bool | None] = {}
    try:
        if wait:
            deliveries = wait_for(api, [d["id"] for d in deliveries],
                                  timeout_s=DEFAULT_TIMEOUT_S if timeout_s is None else timeout_s)
        online = online_by_device(api)
    except KeyboardInterrupt:
        # Reported with the receipts as they were created (presence unknown), every id named.
        error = CliError("interrupted", "Interrupted while waiting; the deliveries go on.",
                         exit_code=EXIT_INTERRUPTED,
                         hint=status_hint([d["id"] for d in deliveries]))
    data = {**data, "deliveries": [summary(d, _online(d, online)) for d in deliveries]}
    lines = lines + [receipt_text(d, _online(d, online)) for d in deliveries]
    if error is None and wait:
        error = outcome(deliveries, online)
    if error is None:
        return Result(data, lines)
    if error.message not in lines:
        lines.append(error.message)
    lines.append(f"hint: {error.hint}")
    return Result({"ok": False, **data, "error": error.as_json()}, lines,
                  exit_code=error.exit_code)


def online_by_device(api: ApiClient) -> dict[str, bool | None]:
    return {d["id"]: d.get("online") for d in devices(api)}


# --- how a delivery reads ---------------------------------------------------------------------


def destination_text(d: dict) -> str:
    """`thinkpad:downloads/receipts`, `thinkpad:inbox`, or `thinkpad` for a notification."""
    name = d["target"]["name"]
    if d["mode"] == "notify" or d["root"] is None:
        return name
    return f"{name}:{d['root']}/{d['sub']}" if d["sub"] else f"{name}:{d['root']}"


def receipt_text(d: dict, target_online: bool | None) -> str:
    """C9's sentence for the delivery; `target_online` None (unknown) counts as online."""
    where, machine = destination_text(d), d["target"]["name"]
    status = d["status"]
    # C9 words a claimed delivery as in progress whatever the presence; only a pending one reads
    # "Queued" (as `is_queued`, which also counts a claimed one for the JSON word and exit code).
    if status == "pending" and is_queued(d, target_online):
        return f"Queued for {where} — {machine} is offline"
    if status in ("pending", "claimed"):
        return f"Sending to {where}…"
    if status == "delivered":
        if d["mode"] == "notify":
            return f"Shown on {machine} with a notification"
        placed = (d.get("result") or {}).get("placed") or []
        if len(placed) == 1:
            return f"Delivered to {machine}:{d['root']}/{placed[0]}"
        if len(placed) > 1:
            return f"Delivered to {where} ({len(placed)} items)"
        return f"Delivered to {where}"
    if status == "failed":
        error = d.get("error")
        return f"Failed on {where} — {error['message']}" if error else f"Failed on {where}"
    if status == "cancelled":
        return f"Cancelled — not sent to {where}"
    if status == "expired":
        return f"Expired before {machine} came online"
    return f"{where}: {status}"  # a status this client does not know yet


def summary(d: dict, target_online: bool | None) -> dict[str, Any]:
    """The delivery as the CLI prints it: the server's status, except `queued` while it is open
    and its machine offline (`is_queued`); no item text."""
    result = d.get("result") or {}
    return {"id": d["id"], "target": d["target"], "destination": destination_text(d),
            "status": "queued" if is_queued(d, target_online) else d["status"],
            "path": result.get("path"), "renames": result.get("renames") or [],
            "error": d.get("error")}
