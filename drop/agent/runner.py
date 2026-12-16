"""The agent's loop (spec §6, C5): report this machine's folders, listen on the agent's event
stream, and claim, write and report each delivery to this machine.

Deliveries are handled one at a time on the thread that calls `run`, which is also the only one
that touches the journal. The journal makes a restart safe: an attempt written but not yet
reported is reported without writing again, and one cut short while writing is reported as
`interrupted` rather than written twice.

A pause (`paused()`, the flag file `drop agent pause` writes) closes the stream at its next frame
and claims nothing until it is lifted; a delivery being written is always finished first. Hooks
(`drop.agent.hooks`) hear of each delivery after its receipt, and never change one.

Logs carry ids, codes and counts only: never a name, a path, the server's text or an exception's
message (which can hold a path). What the owner needs to read goes to the status file.
"""
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from drop.agent.api import AgentApi
from drop.agent.hooks import AgentHooks
from drop.agent.journal import Journal
from drop.agent.messages import DeliveryRefused, is_clean, receipt
from drop.agent.model import Claimed, DeliveryResult
from drop.agent.policy import Policy
from drop.agent.sse import SseEvent
from drop.agent.status import ERROR_CODE, write_status
from drop.cli.errors import EXIT_AUTH, EXIT_REFUSED, EXIT_UNREACHABLE, CliError
from drop.common.destinations import MACHINE_NAME, is_root_alias
from drop.common.safewrite import WriteRefused, sweep_staging
from drop.common.timeutil import now_utc
from drop.common.version import VERSION, parse_version

log = logging.getLogger(__name__)

BACKOFF_S = (1, 2, 4, 8, 16, 30, 60)  # then 60 s steady
POLL_S = 300  # list what is pending at least this often, whatever the stream says
HEARTBEAT_S = 30
STABLE_S = 60  # a stream that stayed up this long resets the back-off
MIN_SERVER_VERSION = (0, 3, 0)
NOTIFIES_SERVER_VERSION = (0, 6, 0)  # the first server that accepts `notifies` in the report
PAUSE_POLL_S = 2  # while paused, look at the flag this often
MACHINES_S = 300  # while listening, give the hooks the device list at most this often
# On Windows a reader of `status.json` (the tray, `drop doctor`) makes its replace fail: a write
# is tried this often, this far apart, as `drop.desktop.recent.record` does.
STATUS_TRIES = 10
STATUS_WAIT_S = 0.05
MAX_WEB_URL = 200
# An `http(s)` origin: a host name or address, an optional port, no user, path, query or
# fragment (one trailing `/` is dropped first).
_WEB_ORIGIN = re.compile(r"https?://(?:[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?"
                         r"|\[[0-9A-Fa-f:.]+\])(?::(?P<port>[0-9]{1,5}))?", re.ASCII)
# Compact the journal once it reaches this size, or twice its size after the last compaction.
JOURNAL_COMPACT_BYTES = 1024 * 1024

# The server's limits on the state report (`drop.server.routes_agent`, which the agent does not
# import; a test keeps the two equal). A report over any of them is refused whole.
MAX_STATE_BYTES = 16 * 1024
MAX_STATE_ROOTS = 32
MAX_STATE_TEXT = 1024


class _Stopped(Exception):
    """Ends `run` with `exit_code`; `code` goes into the status file."""

    def __init__(self, exit_code: int, code: str):
        super().__init__(code)
        self.exit_code = exit_code
        self.code = code


class _StopNow(Exception):
    """Raised by the signal handler, through `Agent.stop_now_if_idle`, into an idle stream read."""


def _ends_run(error: CliError) -> _Stopped | None:
    """The token is refused (revoked, or the machine enrolled again), or this client is too old:
    waiting will not help."""
    if error.exit_code == EXIT_AUTH:
        return _Stopped(EXIT_AUTH, error.code if ERROR_CODE.fullmatch(error.code) else "bad_token")
    if error.code == "client_too_old":
        return _Stopped(EXIT_REFUSED, "client_too_old")
    return None


def _goes_up(error: CliError) -> bool:
    """An error that concerns more than one delivery: it ends the run, or the server is down."""
    return _ends_run(error) is not None or error.exit_code == EXIT_UNREACHABLE


def _code(error: CliError) -> str:
    return error.code if ERROR_CODE.fullmatch(error.code) else "server_error"


def web_origin(value: object) -> str | None:
    """`value` when it is an `http(s)://host[:port]` origin of at most `MAX_WEB_URL` characters
    (one trailing `/` dropped), else None."""
    if not isinstance(value, str):
        return None
    origin = value.removesuffix("/")
    match = _WEB_ORIGIN.fullmatch(origin) if len(origin) <= MAX_WEB_URL else None
    if match is None or (match["port"] is not None and not 0 < int(match["port"]) <= 65535):
        return None
    return origin


def build_state(policy: Policy, runs_as: str, *,
                notifies: bool = False) -> tuple[dict[str, Any], bool]:
    """The state report (C5) for `policy`, and whether something was left out of it. It says
    `"notifies": true` only when `notifies` is true (an older server refuses the key).

    The server refuses a report whole if any part breaks its rules, so this keeps only what
    passes: the first `MAX_STATE_ROOTS` usable roots whose paths are clean text of at most
    `MAX_STATE_TEXT` characters, each alias once, all within `MAX_STATE_BYTES`."""
    cut = False
    home = str(policy.home)
    if not is_clean(home, MAX_STATE_TEXT):
        home, cut = "", True
    state: dict[str, Any] = {"version": VERSION, "platform": sys.platform, "runs_as": runs_as,
                             "home": home, "roots": [], "aliases": []}
    if notifies:
        state["notifies"] = True
    for root in policy.roots.values():
        entry = {"alias": root.alias, "path": str(root.path), "configured": root.configured}
        if (len(state["roots"]) < MAX_STATE_ROOTS and is_root_alias(root.alias)
                and is_clean(entry["path"], MAX_STATE_TEXT)
                and is_clean(entry["configured"], MAX_STATE_TEXT)
                and _fits(state, "roots", entry)):
            state["roots"].append(entry)
        else:
            cut = True
    for alias in dict.fromkeys(policy.aliases):
        if MACHINE_NAME.fullmatch(alias) and _fits(state, "aliases", alias):
            state["aliases"].append(alias)
        else:
            cut = True
    return state, cut


def _fits(state: dict[str, Any], key: str, value: Any) -> bool:
    # Measured with ASCII escapes, the longest way the report can be encoded.
    grown = {**state, key: [*state[key], value]}
    return len(json.dumps(grown).encode("ascii")) <= MAX_STATE_BYTES


class Agent:
    def __init__(self, api: AgentApi, journal: Journal,
                 perform: Callable[[Claimed], DeliveryResult | None], *, policy: Policy,
                 runs_as: str, status_path: Path, sleep: Callable[[float], Any] = time.sleep,
                 clock: Callable[[], float] = time.monotonic, poll_s: float = POLL_S,
                 hooks: AgentHooks | None = None, paused: Callable[[], bool] = lambda: False):
        self.api = api
        self.journal = journal
        self.perform = perform
        self.policy = policy
        self.runs_as = runs_as
        self.status_path = Path(status_path)
        self.sleep = sleep
        self.clock = clock
        self.poll_s = poll_s
        self.hooks = hooks
        self.paused = paused
        self.server_version: tuple[int, int, int] | None = None  # from `/me`, as last checked
        self.stopped_by: str | None = None  # the code `run` stopped with, when not 0
        self._compact_at = JOURNAL_COMPACT_BYTES
        self._last_drain = clock()
        self._next_heartbeat = float("-inf")  # the first check writes one
        self._started_at = now_utc()
        self._begun = False
        self._standing: str | None = None
        self._up_since: float | None = None
        self._stop_event: threading.Event | None = None
        self._idle = False  # True only while waiting for the server's next frame
        self._kept: list[Claimed] = []  # claims a lost connection cut short, settled on reconnect
        self._next_machines = float("-inf")  # when the hooks are next given the device list
        self._marked_paused = False  # the status file says paused
        self._web_url: str | None = None  # as last recorded in this run's status file
        self._unwritten: dict[str, Any] = {}  # the fields of status writes that failed
        self.status_wait: Callable[[float], Any] = time.sleep  # between tries of a status write
        self._next_paused_check = float("-inf")  # while paused: when `/me` may be asked again
        self._reported_claim: str | None = None  # the claim whose receipt was reported last
        api.on_renew = self._beat  # a long write renews its claim every 30 s: a sign of life

    # --- the loop ------------------------------------------------------------------------------

    def run(self, stop: threading.Event) -> int:
        """Runs until `stop` is set (0), the server refuses this machine's token (3), or the
        server or this client is too old for the other (5). Any other failure to reach the
        server is waited out, backing off through `BACKOFF_S`. While paused it waits, polling
        every `PAUSE_POLL_S` and beating, without the event stream; it asks `/me` only for the
        server's web address (`_check_while_paused`).

        The server is checked again before each state report (at start, and after every
        reconnect that followed a failure), so `notifies` always follows the version of the
        server the report goes to."""
        self.stopped_by, self._standing, self._stop_event = None, None, stop
        self._started_at, self._begun, self._unwritten = now_utc(), False, {}
        self._marked_paused, self._web_url = False, None
        self._next_paused_check = float("-inf")
        self._status(connected=False, connected_since=None, last_error=None, paused=False)
        failures, started, report_due = 0, False, True
        while not stop.is_set():
            if self._is_paused():
                if not self._marked_paused:
                    self._marked_paused = self._status(paused=True, connected=False,
                                                       connected_since=None)
                    if self._marked_paused:
                        log.info("paused")
                self._check_while_paused()
                self.sleep(PAUSE_POLL_S)
                self._beat()
                continue
            if self._marked_paused:
                self._marked_paused = not self._status(paused=False)
                if not self._marked_paused:
                    log.info("resumed")
            self._up_since = None
            error_code = None
            try:
                if report_due:  # at start, and after a failure: the server may have lost it,
                    self._check_server()  # or changed version
                    self._report_state()
                    report_due = False
                    self._machines()
                if not started:
                    self._start_up()
                    started = True
                self._listen(stop)
            except _Stopped as ended:
                return self._stop(ended)
            except CliError as error:
                ended = _ends_run(error)
                if ended is not None:
                    return self._stop(ended)
                error_code = _code(error)
                log.warning("no connection to the server: %s", error_code)
            stayed = self._up_since is not None and self.clock() - self._up_since >= STABLE_S
            if stayed:
                failures = 0
            self._status(connected=False, connected_since=None,
                         last_error=error_code or self._standing)
            if stop.is_set():
                break
            if error_code is None and self._is_paused():
                continue  # the stream was closed for the pause: no back-off
            if stayed and error_code is None:
                continue  # the stream's normal end after `MAX_STREAM_S`: reconnect at once
            # A failure, or a stream that ended at once (a revoked machine's is cut before its
            # requests are refused): wait before trying again.
            self.sleep(BACKOFF_S[min(failures, len(BACKOFF_S) - 1)])
            failures += 1
            report_due = True
            self._beat()  # the status was written just before the sleep; and now again if due
        return 0

    def stop_now_if_idle(self) -> None:
        """For the signal handler, after it has set `stop`: interrupts the run at once if it is
        waiting for the server's next frame, and does nothing otherwise, so a delivery being
        written is finished and reported first. Call it only from a signal handler on the
        thread that runs `run` (Python runs handlers there)."""
        if self._idle:
            raise _StopNow

    def _stop(self, ended: _Stopped) -> int:
        self.stopped_by = ended.code
        self._status(connected=False, connected_since=None, last_error=ended.code)
        log.warning("agent stopped: %s", ended.code)
        return ended.exit_code

    def _check_server(self) -> None:
        """Keeps the server's version, and records its web address in the status file (only an
        `http(s)` origin; anything else as None). Never logs the address."""
        server = self.api.me().get("server")
        if not isinstance(server, dict):
            server = {}
        version = parse_version(server.get("version"))
        if version is None or version < MIN_SERVER_VERSION:
            raise _Stopped(EXIT_REFUSED, "server_too_old")
        self.server_version = version
        web_url = web_origin(server.get("web_url"))
        if self._status(web_url=web_url):
            self._web_url = web_url

    def _check_while_paused(self) -> None:
        """While paused and the status has no web address (an agent that starts paused never
        connects), asks `/me` at once and then at most every `MACHINES_S`. Any failure, even
        one that would end the run, is left for the end of the pause."""
        if self._web_url is not None or self.clock() < self._next_paused_check:
            return
        self._next_paused_check = self.clock() + MACHINES_S
        try:
            self._check_server()
        except _Stopped as ended:
            log.info("paused: server check: %s", ended.code)
        except CliError as error:
            log.info("paused: server check: %s", _code(error))

    def _is_paused(self) -> bool:
        try:
            return bool(self.paused())
        except Exception as error:  # noqa: BLE001 - an unreadable flag must not stop the agent
            log.warning("pause flag not read (%s)", type(error).__name__)
            return False

    def _notifies(self) -> bool:
        return (self.hooks is not None and self.hooks.notifies is True
                and self.server_version is not None
                and self.server_version >= NOTIFIES_SERVER_VERSION)

    def _machines(self) -> None:
        """Gives the hooks the device list. A failure is logged by its code or type only, and
        changes nothing; a `CliError` that goes up is raised."""
        if self.hooks is None:
            return
        self._next_machines = self.clock() + MACHINES_S
        try:
            devices = self.api.devices()
            self.hooks.machines(devices)
        except CliError as error:
            if _goes_up(error):
                raise
            log.warning("machines hook: %s", _code(error))
        except Exception as error:  # noqa: BLE001 - a hook never stops the agent
            log.warning("machines hook failed (%s)", type(error).__name__)
        else:
            log.info("machines hook: devices=%d", len(devices))

    def _report_state(self) -> None:
        state, cut = build_state(self.policy, self.runs_as, notifies=self._notifies())
        self._standing = "state_trimmed" if cut else None
        try:
            refused = self.api.report_state(state)
        except CliError as error:
            if _goes_up(error):
                raise
            # This report will never be accepted: say so, and carry on without it.
            self._standing = _code(error)
            log.warning("state report refused: %s", self._standing)
            return
        log.info("state reported: roots=%d aliases=%d refused=%d left_out=%s",
                 len(state["roots"]), len(state["aliases"]), len(refused), cut)

    def _start_up(self) -> None:
        """Removes what a writer killed mid-delivery left behind, once, before any delivery."""
        removed = unreadable = 0
        for root in self.policy.roots.values():
            try:
                removed += sweep_staging(root.path)
            except OSError:
                unreadable += 1
        log.info("start-up: staging folders removed=%d roots_unreadable=%d", removed, unreadable)
        self._compact()

    def _listen(self, stop: threading.Event) -> None:
        with self.api.stream() as events:
            self._up_since = self.clock()
            self._status(connected=True, connected_since=now_utc(), last_error=self._standing)
            log.info("connected to the agent stream")
            self._drain()  # the stream starts at "now": what came before is listed here
            while (event := self._next_event(events, stop)) is not None:
                if self._is_paused():
                    log.info("pausing: closing the agent stream")
                    return
                if event.type.startswith("delivery.") \
                        or self.clock() - self._last_drain >= self.poll_s:
                    self._drain()
                self._beat()
                if self.hooks is not None and self.clock() >= self._next_machines:
                    self._machines()

    def _next_event(self, events: Iterator[SseEvent], stop: threading.Event) -> SseEvent | None:
        """The stream's next frame; None when it has ended or a stop has come.

        The idle flag is up only inside the outer `try`, and the inner `finally` lowers it before
        anything else runs: a `_StopNow` raised by a signal that lands anywhere in here, even
        just after `next` has returned, is caught here and never reaches a delivery."""
        try:
            try:
                self._idle = True
                if stop.is_set():  # set before the flag went up: the handler did not raise
                    return None
                return next(events, None)
            finally:
                self._idle = False
        except _StopNow:
            return None

    def _drain(self) -> None:
        self._last_drain = self.clock()
        self.drain()

    # --- deliveries ----------------------------------------------------------------------------

    def drain(self) -> int:
        """Settles the claims a lost connection cut short, then claims and handles each pending
        delivery until `run`'s stop is set or a pause begins; returns how many it handled."""
        self._settle_kept()
        handled = 0
        for delivery in self.api.pending():
            if (self._stop_event is not None and self._stop_event.is_set()) \
                    or self._is_paused():
                break  # the rest stay pending for the next run, or the end of the pause
            delivery_id = delivery["id"]
            claimed = None
            try:
                claimed = self.api.claim(delivery_id)
                if claimed is None:
                    log.info("delivery %s: no longer pending", delivery_id)
                    continue
                self.handle(claimed)
            except CliError as error:
                if claimed is not None and error.exit_code == EXIT_UNREACHABLE \
                        and claimed.claim != self._reported_claim:
                    self._kept.append(claimed)  # the claim is still ours: settle it on reconnect
                if _goes_up(error):
                    raise
                log.warning("delivery %s: %s", delivery_id, _code(error))
                continue
            handled += 1
            self._compact_if_large()
            self._beat()
        return handled

    def _settle_kept(self) -> None:
        """Handles each kept claim again: the journal says what is left, a report of what was
        written or `interrupted` for a write cut short. A claim that lapsed meanwhile is answered
        409, and dropped: the server puts the delivery back and the journal handles it then."""
        while self._kept:
            c = self._kept[0]
            try:
                self.handle(c)
            except CliError as error:
                if _goes_up(error):
                    if c.claim == self._reported_claim:
                        self._kept.pop(0)  # reported: only a hook's error came after it
                    raise  # otherwise still kept
                log.warning("delivery %s: %s", c.delivery["id"], _code(error))
            self._kept.pop(0)

    def handle(self, c: Claimed) -> None:
        """Writes and reports one claimed delivery, journalled by (delivery id, attempt) as the
        claim returned them."""
        delivery_id, attempt = c.delivery["id"], c.delivery["attempt"]
        try:
            entry = self.journal.lookup(delivery_id, attempt)
        except OSError as error:  # whether it was written cannot be known: write nothing
            log.error("delivery %s attempt %d: journal unreadable (%s)", delivery_id, attempt,
                      type(error).__name__)
            self._fail(c, "agent_error")
            return
        if entry is not None and entry.state != "writing":
            log.info("delivery %s attempt %d: written before, reporting it", delivery_id, attempt)
            self._complete(c, entry.result)
            return
        if entry is not None:
            self._fail(c, "interrupted")
            return
        if not self._journal(self.journal.writing, delivery_id, attempt):
            self._fail(c, "agent_error")
            return
        log.info("delivery %s attempt %d: writing", delivery_id, attempt)
        try:
            result = self.perform(c)
        except DeliveryRefused as refused:
            self._fail(c, refused.code)
            return
        except WriteRefused as refused:
            self._fail(c, refused.code, len(refused.placed))
            return
        except CliError as error:
            if _goes_up(error):
                raise  # the journal says "writing": `drain` keeps the claim and fails it later
            log.error("delivery %s attempt %d: server answered %s", delivery_id, attempt,
                      _code(error))
            self._fail(c, "agent_error")
            return
        except Exception as error:  # noqa: BLE001 - any failure must still end in a receipt
            # The type only: an exception's text and traceback can hold names and paths.
            log.error("delivery %s attempt %d: unexpected %s", delivery_id, attempt,
                      type(error).__name__)
            self._fail(c, "agent_error")
            return
        # Reported even if this record could not be written: the files are in place, and the
        # server's receipt is the record that matters (a claim requeued later would be failed
        # as interrupted, which is the safe side).
        self._journal(self.journal.written, delivery_id, attempt, result)
        self._complete(c, result)

    def _complete(self, c: Claimed, result: DeliveryResult | None) -> None:
        delivery_id, attempt = c.delivery["id"], c.delivery["attempt"]
        try:
            done = self.api.complete(c, result)
        except CliError as error:
            if error.code != "bad_result":
                raise
            # The same result would be refused again: end the delivery instead.
            log.error("delivery %s attempt %d: result refused by the server", delivery_id,
                      attempt)
            self._fail(c, "agent_error")
            return
        if not done:
            # The claim was confirmed right before placing, so only a cancel, a delete or a
            # removal in the moment since then ends here (or a lapse, whose re-claim the journal
            # reports): the files stay where they were placed, and the receipt does not say so.
            log.warning("delivery %s attempt %d: placed=%d but not reported: the server no longer "
                        "holds the claim", delivery_id, attempt,
                        len(result.placed) if result else 0)
            return
        self._reported_claim = c.claim
        self._journal(self.journal.reported, delivery_id, attempt)
        log.info("delivery %s attempt %d: delivered, placed=%d renamed=%d", delivery_id, attempt,
                 len(result.placed) if result else 0, len(result.renames) if result else 0)
        self._delivered_hook(c, result)

    def _delivered_hook(self, c: Claimed, result: DeliveryResult | None) -> None:
        """After the receipt: an error here is logged by its type and changes nothing, except
        a `CliError` that goes up, which is raised (the receipt stands)."""
        if self.hooks is None:
            return
        try:
            self.hooks.delivered(c, result)
        except CliError as error:
            if _goes_up(error):
                raise
            log.warning("delivery %s: delivered hook: %s", c.delivery["id"], _code(error))
        except Exception as error:  # noqa: BLE001 - a hook never changes a receipt
            log.warning("delivery %s: delivered hook failed (%s)", c.delivery["id"],
                        type(error).__name__)

    def _fail(self, c: Claimed, code: str, placed: int = 0) -> None:
        delivery_id, attempt = c.delivery["id"], c.delivery["attempt"]
        code, message = receipt(code, placed)
        if self.api.fail(c, code, message):
            log.warning("delivery %s attempt %d: failed, %s, placed=%d", delivery_id, attempt,
                        code, placed)
        else:
            log.warning("delivery %s attempt %d: claim lapsed before the failure was reported",
                        delivery_id, attempt)

    # --- the journal and the status file -------------------------------------------------------

    def _journal(self, record: Callable[..., None], *args: Any) -> bool:
        try:
            record(*args)
        except OSError as error:
            log.error("journal not written (%s)", type(error).__name__)
            return False
        return True

    def _compact(self) -> None:
        """Only between deliveries, on this thread: the rewrite replaces the file."""
        try:
            forgotten = self.journal.compact()
            size = self.journal.path.stat().st_size if self.journal.path.exists() else 0
        except OSError as error:
            log.warning("journal not compacted (%s)", type(error).__name__)
            size = 0
        else:
            log.info("journal compacted: attempts_forgotten=%d", forgotten)
        self._compact_at = max(JOURNAL_COMPACT_BYTES, 2 * size)

    def _compact_if_large(self) -> None:
        try:
            size = self.journal.path.stat().st_size
        except OSError:
            return
        if size >= self._compact_at:
            self._compact()

    def _beat(self) -> None:
        """Writes the heartbeat if one is due."""
        if self.clock() >= self._next_heartbeat:
            self._status()

    def _status(self, **fields: Any) -> bool:
        """Sets `fields` and the heartbeat in the status file. Until a write has succeeded, each
        one carries the run's own fields too (`started_at` begins a new run). On Windows a reader
        holding the file makes the replace fail: it is tried `STATUS_TRIES` times. A write that
        still fails returns False, and its fields go into the next write, so a one-shot field
        (`connected`, `web_url`, `paused`) is never lost."""
        fields = {**self._unwritten, **fields, "heartbeat_at": now_utc()}
        if not self._begun:
            fields = {"pid": os.getpid(), "version": VERSION, "runs_as": self.runs_as,
                      "started_at": self._started_at, "problems": list(self.policy.problems),
                      **fields}
        for attempt in range(STATUS_TRIES):
            try:
                write_status(self.status_path, **fields)
                break
            except PermissionError as error:
                if attempt == STATUS_TRIES - 1:
                    return self._unwritten_status(fields, error)
                self.status_wait(STATUS_WAIT_S)
            except OSError as error:
                return self._unwritten_status(fields, error)
        self._begun, self._unwritten = True, {}
        self._next_heartbeat = self.clock() + HEARTBEAT_S
        return True

    def _unwritten_status(self, fields: dict[str, Any], error: OSError) -> bool:
        log.warning("status file not written (%s)", type(error).__name__)
        self._unwritten = {k: v for k, v in fields.items() if k != "heartbeat_at"}
        return False
