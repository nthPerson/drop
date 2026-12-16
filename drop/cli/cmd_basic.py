"""`drop enroll`, `doctor`, `machines`, `ls` and `show`."""

import argparse
import json
import os
import platform
import socket
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from drop.agent import policy as agent_policy
from drop.agent.files import agent_files
from drop.agent.service import HEARTBEAT_FRESH_S, heartbeat_age
from drop.agent.status import ERROR_CODE, read_status
from drop.cli import cmd_agent
from drop.cli.api import ApiClient, bad_response, response_json
from drop.cli.config import (
    ClientConfig,
    KeyringTokenStore,
    check_writable,
    load_config,
    save_config,
)
from drop.cli.errors import (
    ENROLL_HINT,
    EXIT_AUTH,
    EXIT_NOT_FOUND,
    EXIT_REFUSED,
    EXIT_USAGE,
    CliError,
    error_from_response,
)
from drop.cli.output import Context, Result, terminal_safe
from drop.cli.refs import KINDS, parse_since, resolve_ref
from drop.common.envelope import wrap_untrusted
from drop.common.timeutil import from_iso
from drop.common.version import MIN_SEARCH_SERVER_VERSION, VERSION, parse_version

LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
PREVIEW_CHARS = 200
HUMAN_PREVIEW_CHARS = 60
MAX_CLOCK_SKEW_S = 300
DOCTOR_CHECKS = ("config", "server", "token", "version", "clock", "agent_config", "agent",
                 "presence")
NO_AGENT = "No agent on this machine."


def register(subparsers: Any) -> None:
    p = subparsers.add_parser("enroll", help="enrol this machine with a one-time code")
    p.add_argument("code", metavar="CODE", help="the code from the web app (Settings)")
    p.add_argument("--server", metavar="URL",
                   help="the server's tailnet address, such as https://host.example.ts.net:8443 "
                        "(needed the first time)")
    p.add_argument("--name", help="this machine's name (default: its host name, with -wsl "
                                  "inside WSL)")
    p.add_argument("--replace", action="store_true",
                   help="take the place of the enrolled machine of that name")
    p.set_defaults(func=enroll)

    p = subparsers.add_parser("doctor", help="check the configuration, server, token and clock")
    p.set_defaults(func=doctor)

    p = subparsers.add_parser("machines", help="list the devices that use this feed")
    p.set_defaults(func=machines)

    p = subparsers.add_parser("ls", help="list feed items, newest first")
    p.add_argument("--limit", type=_limit, default=20, metavar="N", help="1 to 100 (default 20)")
    p.add_argument("--kind", metavar="K", help=f"a comma list of {', '.join(KINDS)}")
    p.add_argument("--from", dest="sender", metavar="M", help="a device name or id")
    p.add_argument("--since", metavar="T", help="30m, 2h, 3d, 2w, 2026-12-14 or a time")
    p.add_argument("--pinned", action="store_true", help="pinned items only")
    p.add_argument("--search", metavar="TEXT",
                   help="words that must all appear in the title, text or file names")
    p.add_argument("--before", metavar="ID", help="the next_before of an earlier page")
    p.set_defaults(func=ls)

    p = subparsers.add_parser("show", help="show one item and its text")
    p.add_argument("ref", metavar="ID|latest[:kind]")
    p.set_defaults(func=show)


def _limit(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        n = 0
    if not 1 <= n <= 100:
        raise argparse.ArgumentTypeError("the limit is a whole number from 1 to 100")
    return n


# --- enroll ---------------------------------------------------------------------------------


def _server_url(raw: str) -> str:
    """`https://HOST[:PORT]`, or `http://` to this machine only (the token would otherwise
    cross the network in the clear)."""
    bad = CliError("bad_server", f"{raw!r} is not a server address Drop can use.",
                   exit_code=EXIT_USAGE,
                   hint="Use https://HOST:PORT (plain http:// only to 127.0.0.1 or localhost).")
    parts = urlsplit(raw)
    try:
        host, _ = parts.hostname, parts.port  # .port raises ValueError for a bad port
    except ValueError:
        raise bad from None
    if not host or "@" in parts.netloc or parts.path not in ("", "/") or parts.query \
            or parts.fragment:
        raise bad
    if parts.scheme != "https" and not (parts.scheme == "http" and host in LOOPBACK):
        raise bad
    return f"{parts.scheme}://{parts.netloc}"


OSRELEASE = Path("/proc/sys/kernel/osrelease")
MACHINE_NAME_MAX = 63  # the server's machine-name rule
WSL_SUFFIX = "-wsl"


def _is_wsl(path: Path = OSRELEASE) -> bool:
    """Whether this is Linux inside WSL, whose kernel release names Microsoft. Any failure to
    read it (no such file off Linux) means it is not."""
    try:
        return "microsoft" in path.read_text(encoding="utf-8").lower()
    except (OSError, ValueError):
        return False


def _default_name() -> str:
    """The lower-cased host name. Inside WSL, which shares its Windows host's name, that name
    with `-wsl`: enrolling under the host's name would take over the Windows machine."""
    host = socket.gethostname().split(".")[0].lower()
    if not _is_wsl():
        return host
    return host[:MACHINE_NAME_MAX - len(WSL_SUFFIX)] + WSL_SUFFIX


def _enrolled(body: object) -> tuple[dict[str, str], str, bool]:
    """The device, token and `replaced` flag from the enrol answer; `bad_response` otherwise."""
    if not isinstance(body, dict):
        raise bad_response()
    device, token, replaced = body.get("device"), body.get("token"), body.get("replaced")
    if not (isinstance(device, dict) and all(isinstance(device.get(k), str) and device[k]
                                             for k in ("id", "name", "kind"))
            and isinstance(token, str) and token and isinstance(replaced, bool)):
        raise bad_response()
    return {k: device[k] for k in ("id", "name", "kind")}, token, replaced


def _code_spent(error: CliError) -> CliError:
    """`error`, after the server has used the code: enrolling again needs a new one."""
    hint = f"{error.hint} " if error.hint else ""
    return CliError(error.code, f"{error.message} The enrolment code has been used.",
                    exit_code=error.exit_code,
                    hint=hint + "Then get a new code in the web app (Settings → Add a machine) "
                                "and run drop enroll again.")


_ANOTHER_NAME = "pick another name with --name NAME."


def _name_taken(error: CliError, name: str, server: str | None) -> CliError:
    """`error` with the way out the server's `holder` allows (the code was not used): `--replace`
    only when a live machine holds the name; a browser or phone is renamed on that device; an
    alias is removed on the machine that has it. `server`: the `--server` the command needed."""
    holder = error.details.get("holder")
    if holder == "machine":
        where = f" --server {server}" if server is not None else ""
        hint = (f"Pick another name with --name NAME. If this machine takes the place of the one "
                f"called {name}, run drop enroll CODE{where} --name {name} --replace.")
    elif holder in ("browser", "phone"):
        hint = (f"A {holder} has this name: rename it on that {holder} in the web app (Settings → "
                f"This device), or {_ANOTHER_NAME}")
    elif holder == "alias":
        machine = error.details.get("machine")
        on = f"on {machine}," if isinstance(machine, str) else "on the machine that has it,"
        hint = (f"{name} is an alias of {machine if isinstance(machine, str) else 'a machine'}: "
                f"{on} run drop agent alias remove {name} and restart its agent, or "
                f"{_ANOTHER_NAME}")
    else:  # a server that does not say: nothing that may not work
        hint = "Pick another name with --name NAME."
    return CliError(error.code, error.message, exit_code=error.exit_code, hint=hint)


def enroll(args: argparse.Namespace, ctx: Context) -> Result:
    directory = ctx.config_dir()
    if args.server is not None:
        server = _server_url(args.server)
        try:
            old = load_config(directory)
        except CliError:  # damaged: this enrolment replaces it
            old = None
    else:
        old = load_config(directory)
        if old is None:
            raise CliError("no_server", "This machine has no server yet.", exit_code=EXIT_USAGE,
                           hint="Run: drop enroll CODE --server https://HOST:PORT")
        server = old.server_url
    # Redeeming the code gives the machine a new token and kills its old one, so first make
    # sure both the configuration and the token can be stored.
    check_writable(directory)
    store = ctx.token_store_for(server)
    store.probe()
    backup = store.backup()
    name = args.name if args.name is not None else _default_name()
    request: dict[str, Any] = {"code": args.code, "name": name,
                               "platform": platform.system().lower() or "unknown"}
    if args.replace:
        request["replace"] = True
    try:
        answer = ctx.client(server, None).post_any("/api/v1/enroll", request)
    except CliError as error:
        if error.code == "name_taken":
            raise _name_taken(error, name, server if args.server is not None else None) from None
        raise
    try:
        device, token, replaced = _enrolled(answer)
    except CliError as error:  # the server answered 2xx: it has used the code
        raise _code_spent(error) from None
    # The token first, then the configuration that names its server: whatever fails, the two
    # never disagree, so a token is never sent to a server that did not issue it.
    try:
        store.set(token)
    except CliError as error:
        raise _code_spent(error) from None
    try:
        save_config(directory, ClientConfig(server, device["id"], device["name"]))
    except CliError as error:
        try:
            store.restore(backup)
        except CliError:
            pass  # the file store's token names its server, so it is never sent elsewhere
        raise _code_spent(error) from None
    if old is not None and old.server_url != server:
        stale = ctx.token_store_for(old.server_url)
        if isinstance(stale, KeyringTokenStore):  # one entry per server; one file was replaced
            try:
                stale.delete()
            except CliError:
                pass  # a stale entry for the old server does no harm
    line = f"Enrolled this machine as {device['name']} with {server}"
    line += f", replacing the earlier enrolment of {device['name']}." if replaced else "."
    return Result({"device": device, "server_url": server, "replaced": replaced}, [line])


# --- doctor ---------------------------------------------------------------------------------


class _NotChecked(Exception):
    pass


class _Doctor:
    """The checks in order; each needs what the ones before it found."""

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.cfg: ClientConfig | None = None
        self.api: ApiClient | None = None
        self.server_ok = False
        self.date: str | None = None  # the server's Date header
        self.me: dict[str, Any] | None = None
        self.has_agent = False  # `agent.toml` exists (set by the agent_config check)
        self.paused = False  # the agent is paused, or asked to be (set by the agent check)

    def config(self) -> str:
        cfg = self.ctx.config()
        token = self.ctx.token_store().get()
        if token is None:
            raise CliError("not_enrolled", "This machine has no device token.",
                           exit_code=EXIT_AUTH, hint=ENROLL_HINT)
        self.cfg, self.api = cfg, self.ctx.client(cfg.server_url, token)
        return f"Enrolled as {cfg.device_name} with {cfg.server_url}."

    def server(self) -> str:
        if self.api is None:
            raise _NotChecked
        try:
            r = self.api.request("GET", "/client/", versioned=False)
        except CliError as e:
            raise CliError(e.code, e.message, exit_code=e.exit_code,
                           hint="Check that the server runs and that this machine is on the "
                                "tailnet.") from None
        body = response_json(r)
        error = body.get("error") if isinstance(body, dict) else None
        offered = r.status_code == 200 and isinstance(body, dict)
        if not offered and not (r.status_code == 404 and isinstance(error, dict)
                                and error.get("code") == "no_client"):
            raise error_from_response(r.status_code, body)
        self.server_ok, self.date = True, r.headers.get("date")
        if offered:
            return f"{self.api.base_url} answers and offers client {body.get('version')}."
        return f"{self.api.base_url} answers (it offers no client to install)."

    def token(self) -> str:
        if not self.server_ok or self.api is None or self.cfg is None:
            raise _NotChecked
        # Without Drop-Client-Version, so a client too old is reported by the version check.
        me = self.api.get_json("/api/v1/me", versioned=False)
        device, server = me.get("device"), me.get("server")
        if not (isinstance(device, dict) and isinstance(device.get("id"), str)
                and isinstance(device.get("name"), str) and isinstance(server, dict)):
            raise bad_response()
        self.me = me
        if device["id"] != self.cfg.device_id:
            raise CliError("wrong_device",
                           f"The token is {device['name']}'s, not {self.cfg.device_name}'s.",
                           exit_code=EXIT_AUTH, hint=ENROLL_HINT)
        return f"The server knows this machine as {device['name']}."

    def version(self) -> str:
        if self.me is None or self.api is None:
            raise _NotChecked
        server = self.me["server"]
        ours, theirs = parse_version(VERSION), parse_version(server.get("version"))
        lowest = parse_version(server.get("min_client_version"))
        if ours is not None and lowest is not None and ours < lowest:
            raise self.api.too_old(server["min_client_version"])
        if ours is not None and theirs is not None and theirs > ours:
            return (f"drop {VERSION}; the server runs {server['version']}, so a newer client may "
                    "be available.")
        return f"drop {VERSION}; the server runs {server.get('version')}."

    def clock(self) -> str:
        if not self.server_ok:
            raise _NotChecked
        if self.date is None:
            return "The server sent no Date header, so the clock was not checked."
        try:
            theirs = parsedate_to_datetime(self.date)
        except (TypeError, ValueError):
            return "The server's Date header could not be read, so the clock was not checked."
        if theirs.tzinfo is None:  # "-0000": UTC, says RFC 5322
            theirs = theirs.replace(tzinfo=UTC)
        skew = abs((datetime.now(UTC) - theirs).total_seconds())
        if skew > MAX_CLOCK_SKEW_S:
            raise CliError("clock_skew",
                           f"This machine's clock is {round(skew)} s away from the server's.",
                           exit_code=EXIT_REFUSED,
                           hint="Set this machine's clock, ideally from network time.")
        return f"Within {round(skew)} s of the server's clock."

    # The agent's three checks need the token check (`self.me`), so on a machine that is not
    # enrolled they fail with every other; a machine without `agent.toml` has no agent to check.

    def _config_dir(self) -> Path:
        return Path(os.path.abspath(self.ctx.config_dir()))

    def agent_config(self) -> str:
        if self.me is None:
            raise _NotChecked
        config_dir = self._config_dir()
        try:
            policy = agent_policy.load_policy(config_dir, environ=self.ctx.environ)
        except agent_policy.PolicyError as error:
            if error.code == "agent_not_configured":
                return NO_AGENT
            self.has_agent = True
            raise cmd_agent.policy_error(error, config_dir) from None
        self.has_agent = True
        if policy.problems:  # sentences naming paths: shown here, never logged
            raise CliError("unusable_root", " ".join(policy.problems), exit_code=EXIT_REFUSED,
                           hint="See the roots: drop agent roots")
        return f"Deliveries may go into {', '.join(policy.roots)}."

    def agent(self) -> str:
        if self.me is None:
            raise _NotChecked
        if not self.has_agent:
            return NO_AGENT
        files = agent_files(self._config_dir())
        status = read_status(files.status)
        now = datetime.now(UTC)
        if status is None:
            raise _agent_not_running("The agent has not run on this machine.")
        if status.get("stopped_at"):
            raise _agent_not_running("The agent has stopped.")
        age = heartbeat_age(status, now)
        if age is None or age > HEARTBEAT_FRESH_S:
            since = "" if age is None else f" ({_age(status['heartbeat_at'], now)} ago)"
            raise _agent_not_running(f"The agent's last heartbeat is too old{since}: it is not "
                                     "running, or it is stuck.")
        self.paused = status.get("paused") is True or _flag_set(files.paused)
        connected = status.get("connected") is True
        if not connected and not self.paused:  # a pause closes the stream: not a failure
            last = status.get("last_error")
            known = isinstance(last, str) and ERROR_CODE.fullmatch(last)
            raise CliError("agent_offline", "The agent runs but is not connected to the server"
                           + (f" (last error: {last})." if known else "."),
                           exit_code=EXIT_REFUSED,
                           hint="It keeps trying. Check the server above, and the agent's log.")
        runs_as = status.get("runs_as")
        how = f" ({runs_as})" if runs_as in cmd_agent.RUNS_AS else ""
        started = _clock_time(status.get("started_at"), now)
        detail = (f"running since {started}{how}" if started else f"running{how}") \
            + (", connected" if connected else "")
        if status.get("previous_unclean_stop") is True:
            detail += "; came back after an unclean stop"
        booted = _wsl_boot() if _is_wsl() else None
        if booted is not None:
            detail += f"; WSL up since {_clock_time(booted, now)}"
        problems = status.get("problems")  # its sentences name paths: shown, never logged
        if isinstance(problems, list) and problems and all(isinstance(p, str) for p in problems):
            detail += "; it reports: " + _bounded(problems)
        if self.paused:
            detail += ". Paused (drop agent resume)."
        return detail

    def presence(self) -> str:
        if self.me is None or self.api is None or self.cfg is None:
            raise _NotChecked
        if not self.has_agent:
            return NO_AGENT
        devices = self.api.get_json("/api/v1/devices").get("devices")
        this = next((d for d in devices if isinstance(d, dict)
                     and d.get("id") == self.cfg.device_id), None) \
            if isinstance(devices, list) else None
        if this is None:
            raise bad_response()
        if this.get("online") is True:
            return f"The server sees {self.me['device']['name']} online."
        if self.paused:
            return "The agent is paused, so the server does not see this machine online."
        raise CliError("machine_offline", "The server does not see this machine online: no agent "
                       "of it is connected.", exit_code=EXIT_REFUSED,
                       hint="See the agent check above.")


MAX_PROBLEMS = 10
MAX_PROBLEM_CHARS = 300


def _bounded(sentences: list[str]) -> str:
    """At most `MAX_PROBLEMS` sentences, each cut to `MAX_PROBLEM_CHARS`: the status file is
    read as found, and a damaged one must not flood the terminal."""
    shown = [s if len(s) <= MAX_PROBLEM_CHARS else s[:MAX_PROBLEM_CHARS - 1] + "…"
             for s in sentences[:MAX_PROBLEMS]]
    rest = len(sentences) - len(shown)
    return " ".join(shown) + (f" … and {rest} more." if rest else "")


def _flag_set(path: Path) -> bool:
    """Whether the flag file exists; one that cannot be looked at counts as not set (on Python
    3.12 and 3.13 `Path.exists` raises on a permission error)."""
    try:
        return path.exists()
    except OSError:
        return False


def _agent_not_running(message: str) -> CliError:
    return CliError("agent_not_running", message, exit_code=EXIT_REFUSED,
                    hint="Start it: drop agent service start (the first time: drop agent service "
                         "install).")


def _clock_time(when: str | datetime | None, now: datetime) -> str | None:
    """`when` in local time: HH:MM today, else with the date; None when it is not a time."""
    if isinstance(when, str):
        try:
            when = from_iso(when)
        except ValueError:
            return None
    if not isinstance(when, datetime):
        return None
    local = when.astimezone()
    return local.strftime("%H:%M" if local.date() == now.astimezone().date() else "%Y-%m-%d %H:%M")


PROC_STAT = Path("/proc/stat")


def _wsl_boot(path: Path = PROC_STAT) -> datetime | None:
    """When the kernel started (`btime` in `/proc/stat`). WSL stops when Windows has no use for
    it, and the agent with it; this says when it last came up."""
    try:
        for line in path.read_text(encoding="ascii").splitlines():
            name, _, value = line.partition(" ")
            if name == "btime":
                return datetime.fromtimestamp(int(value), UTC)
    except (OSError, ValueError):
        pass
    return None


def doctor(args: argparse.Namespace, ctx: Context) -> Result:
    state = _Doctor(ctx)
    checks: list[dict[str, Any]] = []
    first: CliError | None = None
    for name in DOCTOR_CHECKS:
        try:
            detail, ok = getattr(state, name)(), True
        except _NotChecked:
            detail, ok = "Not checked: an earlier check failed.", False
        except CliError as e:
            detail, ok = e.message, False
            first = first or e
        checks.append({"name": name, "ok": ok, "detail": detail})
    lines = [f"{'ok' if c['ok'] else 'FAIL':<4}  {c['name']:<12}  {c['detail']}" for c in checks]
    if first is None:
        return Result({"checks": checks}, lines)
    if first.hint:
        lines.append(f"hint: {first.hint}")
    return Result({"ok": False, "checks": checks, "error": first.as_json()}, lines,
                  exit_code=first.exit_code)


# --- machines, ls, show ---------------------------------------------------------------------


def _age(iso: str | None, now: datetime) -> str:
    if iso is None:
        return "never"
    seconds = max(0, int((now - from_iso(iso)).total_seconds()))
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return "now"


def _roots(device: dict[str, Any]) -> list[str] | None:
    """The aliases of the folders a machine's agent reported; None for a machine whose agent
    never reported (the server then accepts `inbox` and `downloads`) and for other kinds."""
    agent = device.get("agent")
    if device["kind"] != "machine" or not isinstance(agent, dict):
        return None
    return [r["alias"] for r in agent.get("roots") or ()]


def _presence_and_roots(d: dict[str, Any]) -> str:
    if d["kind"] != "machine":
        return "-  -"
    roots = "folders not reported yet" if d["roots"] is None else ", ".join(d["roots"]) or "-"
    return f"{'online' if d['online'] else 'offline'}  {roots}"


def machines(args: argparse.Namespace, ctx: Context) -> Result:
    this = ctx.config().device_id
    devices = [
        {"id": d["id"], "name": d["name"], "kind": d["kind"], "platform": d["platform"],
         "last_seen_at": d["last_seen_at"], "this_device": d["id"] == this,
         "aliases": d.get("aliases") or [], "online": d.get("online"), "roots": _roots(d)}
        for d in ctx.api().get_json("/api/v1/devices")["devices"]
    ]
    now = datetime.now(UTC)
    lines = [f"{d['name']}  {d['kind']}  {_presence_and_roots(d)}  {d['platform'] or '-'}  seen "
             f"{_age(d['last_seen_at'], now)}{'  (this machine)' if d['this_device'] else ''}"
             for d in devices]
    return Result({"devices": devices}, lines)


def match_device(devices: list[dict[str, Any]], value: str, *,
                 aliases: bool = False) -> dict[str, Any]:
    """The one device of `devices` that `value` names: the device with that id, else the one
    with that exact name, else the one name that matches when case is ignored; with `aliases`,
    then the one device that has `value` among its aliases, case ignored. A name always wins
    over an alias. Several matches at one step are `ambiguous_device` (exit 1; the server keeps
    names unique ignoring ASCII case only, so names differing in another letter's case can
    both match), none at all `unknown_device` (exit 2)."""
    for d in devices:
        if d["id"] == value.upper():
            return d
    for d in devices:
        if d["name"] == value:
            return d
    folded = [d for d in devices if d["name"].lower() == value.lower()]
    if not folded and aliases:
        folded = [d for d in devices
                  if any(a.lower() == value.lower() for a in d.get("aliases") or ())]
    if len(folded) == 1:
        return folded[0]
    if folded:
        names = ", ".join(terminal_safe(d["name"]) for d in folded)
        raise CliError("ambiguous_device",
                       f"{len(folded)} devices match {value!r}: {names}.",
                       exit_code=EXIT_USAGE,
                       hint="Give --from the exact name, or the device id from drop machines.")
    names = ", ".join(d["name"] for d in devices)
    raise CliError("unknown_device", f"No device is named {value!r}.", exit_code=EXIT_NOT_FOUND,
                   hint=f"The devices are: {names}.")


def _device_id(api: ApiClient, value: str) -> str:
    return match_device(api.get_json("/api/v1/devices")["devices"], value)["id"]


def _summary(item: dict[str, Any]) -> dict[str, Any]:
    """The fields `ls` shows for an item; `preview` wraps the start of a text or link."""
    entries = item.get("entries") or []
    sender = item["sender"]["name"] if item["sender"] else None
    text = item["text"] if item["kind"] in ("text", "link") else None
    return {
        "id": item["id"],
        "kind": item["kind"],
        "name": item["title"] or (entries[0]["path"] if entries else None),
        "sender": sender,
        "created_at": item["created_at"],
        "expires_at": item["expires_at"],
        "pinned": item["pinned"],
        "total_bytes": item["total_bytes"],
        "file_count": item["file_count"],
        "preview": None if text is None else _wrap(text[:PREVIEW_CHARS], item),
    }


def _wrap(text: str, item: dict[str, Any]) -> str:
    sender = item["sender"]["name"] if item["sender"] else "unknown"
    return wrap_untrusted(text, item_id=item["id"], sender=sender)


def _require_search(api: ApiClient) -> None:
    """Refuses (exit 5, `server_too_old`) a server older than search: it would ignore `q` and
    list everything. A version that is missing or cannot be read counts as too old."""
    server = api.get_json("/api/v1/me").get("server")
    theirs = server.get("version") if isinstance(server, dict) else None
    found = parse_version(theirs)
    if found is not None and found >= parse_version(MIN_SEARCH_SERVER_VERSION):
        return
    shown = theirs if isinstance(theirs, str) and theirs else "an unknown version"
    raise CliError("server_too_old",
                   f"The Drop server runs {shown}; drop ls --search needs "
                   f"{MIN_SEARCH_SERVER_VERSION} or newer.", exit_code=EXIT_REFUSED,
                   hint="Upgrade the Drop server first.")


def ls(args: argparse.Namespace, ctx: Context) -> Result:
    api = ctx.api()
    params: dict[str, Any] = {"limit": args.limit}
    if args.search is not None:
        _require_search(api)
        params["q"] = args.search
    if args.before is not None:
        params["before"] = args.before
    if args.kind is not None:
        params["kind"] = args.kind
    if args.sender is not None:
        params["from"] = _device_id(api, args.sender)
    if args.since is not None:
        params["since"] = parse_since(args.since, datetime.now(UTC))
    if args.pinned:
        params["pinned"] = "true"
    page = api.get_json("/api/v1/items", params)
    now = datetime.now(UTC)
    summaries, lines = [], []
    for item in page["items"]:
        summary = _summary(item)
        summaries.append(summary)
        text = item["text"] if item["kind"] in ("text", "link") else None
        quoted = "" if text is None else json.dumps(text[:HUMAN_PREVIEW_CHARS], ensure_ascii=False)
        # main() escapes control and bidi characters in every human line.
        lines.append(f"{item['id']}  {item['kind']:<5}  {summary['sender'] or '-'}  "
                     f"{_age(item['created_at'], now):>4}  {summary['name'] or ''}  "
                     f"{quoted}".rstrip())
    return Result({"items": summaries, "next_before": page["next_before"]}, lines)


def show(args: argparse.Namespace, ctx: Context) -> Result:
    item = resolve_ref(ctx.api(), args.ref)
    text = item["text"] if item["kind"] in ("text", "link") else None
    content = None if text is None else _wrap(text, item)
    entries = [{k: e[k] for k in ("path", "type", "size", "mime")} for e in item["entries"]]
    summary = _summary(item)
    lines = [
        f"id       {item['id']}",
        f"kind     {item['kind']}",
        f"name     {summary['name'] or '-'}",
        f"from     {summary['sender'] or '-'}",
        f"created  {item['created_at']}",
        f"expires  {item['expires_at']}{'  (pinned)' if item['pinned'] else ''}",
    ]
    if entries:
        lines.append(f"size     {item['total_bytes']} bytes in {item['file_count']} files")
        lines += [f"  {e['path']}{'/' if e['type'] == 'dir' else ''}"
                  f"{'' if e['size'] is None else '  ' + str(e['size'])}" for e in entries]
    if content is not None:
        # One line each (CRLF counts as one break); main() escapes any other control character.
        lines += content.replace("\r\n", "\n").split("\n")
    return Result({"item": {**summary, "content": content, "entries": entries}}, lines)
