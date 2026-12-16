"""Windows toasts. A toast is XML (`toast_xml`) shown by a short-lived PowerShell process
(`Toaster`) that runs one constant script and reads the XML from stdin: no text from the feed is
ever on a command line or in a script body.

Text from the feed (labels, sender names, file names) reaches a toast only through `toast_text`,
and the XML is ASCII with character references for everything else, since PowerShell 5.1 reads
stdin in the console's code page. Every button and the body click are protocol activations of a
`nth-drop:` URI that carries only a delivery id and its key (`actions.URI`)."""

from __future__ import annotations

import logging
import queue
import re
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape, quoteattr

from drop.agent.messages import UNCLEAN

if TYPE_CHECKING:
    from drop.desktop.recent import Arrival

log = logging.getLogger("drop.desktop.toast")

APP_ID = "nth.Drop"
CREATE_NO_WINDOW = 0x08000000  # subprocess.CREATE_NO_WINDOW, which exists on Windows only
TIMEOUT_S = 20
MAX_QUEUE = 50
TITLE_CHARS = 80
LABEL_CHARS = 200
BODY_CHARS = 300

# Shows the toast whose XML is on stdin. Constant: nothing in it comes from the feed.
POWERSHELL_TOAST = (
    "$ErrorActionPreference = 'Stop'; "
    "[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
    "ContentType = WindowsRuntime]; "
    "[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, "
    "ContentType = WindowsRuntime]; "
    "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
    "$xml.LoadXml([Console]::In.ReadToEnd()); "
    f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{APP_ID}')"
    ".Show([Windows.UI.Notifications.ToastNotification]::new($xml))")

_SPACES = str.maketrans({c: " " for c in "\t\n\v\f\r\u2028\u2029"})
# C1 controls, the noncharacters, and the invisible marks `BIDI_CHARS` leaves out: zero-width
# space, joiners and marks (U+200B to U+200F), the Arabic letter mark, word joiner and invisible
# operators (U+2060 to U+2064) and the byte order mark.
_C1_AND_NONCHARS = re.compile("[\x80-\x9f\u200b-\u200f\u061c\u2060-\u2064\ufeff\ufffe\uffff]")
# What XML 1.0 cannot hold even as a character reference.
_NOT_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def toast_text(s: str, limit: int) -> str:
    """`s` for a toast: line breaks and tabs as spaces; C0 and C1 controls, bidi overrides,
    isolates and marks, zero-width and other invisible characters, lone surrogates and the
    noncharacters U+FFFE and U+FFFF removed; cut to `limit`
    characters with "…". Anything but a string gives ""."""
    if not isinstance(s, str):
        return ""
    text = _C1_AND_NONCHARS.sub("", UNCLEAN.sub("", s.translate(_SPACES)))
    return text if len(text) <= limit else text[:max(limit - 1, 0)] + "\u2026"


def _text(s: str) -> str:
    return escape(_NOT_XML.sub("", s))


def _attr(s: str) -> str:
    return quoteattr(_NOT_XML.sub("", s))


def toast_xml(title: str, body: str, actions: list[tuple[str, str]], launch: str | None) -> str:
    """A `ToastGeneric` toast: `title` and `body`, a button for each `(content, uri)` of
    `actions`, and `launch` as the body click (none when None); every activation is a protocol
    one. The result is ASCII: anything else is a character reference."""
    head = "<toast>" if launch is None else \
        f'<toast activationType="protocol" launch={_attr(launch)}>'
    parts = [head, '<visual><binding template="ToastGeneric">',
             f"<text>{_text(title)}</text><text>{_text(body)}</text>", "</binding></visual>"]
    if actions:
        parts.append("<actions>")
        parts += [f'<action content={_attr(content)} activationType="protocol" '
                  f"arguments={_attr(uri)}/>" for content, uri in actions]
        parts.append("</actions>")
    parts.append("</toast>")
    return "".join(parts).encode("ascii", "xmlcharrefreplace").decode("ascii")


def line_xml(text: str, *, title: str = "Drop") -> str:
    """A toast of one line of text with no buttons (Tasks 4 and 5: "Sent to …", errors)."""
    return toast_xml(toast_text(title, TITLE_CHARS), toast_text(text, BODY_CHARS), [], None)


def _uri(action: str, arrival: Arrival) -> str:
    # The same shape as `actions.uri`, which this module cannot import (actions imports recent,
    # which imports this module); `test_uris_carry_only_id_and_key` checks it against `URI`.
    return f"nth-drop:{action}?d={arrival.delivery}&k={arrival.key}"


def arrival_toast(arrival: Arrival, open_kind: str, *, recorded: bool = True,
                  resolved: bool = True) -> str:
    """The toast for `arrival`. A folder delivery offers Open only when `open_kind` is "open"
    (`actions.open_kind`, judged again at the click), and Show in folder; its body click shows
    it. With `resolved` False (`actions.resolve` refused what was saved, so both would fail at
    the click) it offers neither, and its body click opens the item in Drop. A notice of a text
    offers Copy and Open in Drop, of a link Open link and Copy, of anything else Open in Drop;
    its body click opens the item in Drop. With `recorded` False (the arrival
    could not be written to `recent.json`, where every button would look for it) the toast has
    no buttons and no body click.

    A folder toast names what was saved when that is one name, or was renamed: the last segment
    of the first placed name, not the title the sender chose."""
    title = toast_text(f"From {arrival.sender}", TITLE_CHARS) if arrival.sender else "Drop"
    if arrival.mode == "folder":
        where = arrival.root or ""
        sub, _, saved = arrival.placed[0].rpartition("/") if arrival.placed else ("", "", "")
        if sub:
            where += "/" + sub
        label = arrival.label
        if saved and (arrival.renamed or len(arrival.placed) == 1):
            label = toast_text(saved, LABEL_CHARS)
        body = f'"{label}" saved to {where}' + (" (renamed)" if arrival.renamed else "")
        buttons = [("Open", _uri("open", arrival))] if open_kind == "open" else []
        buttons.append(("Show in folder", _uri("show", arrival)))
        launch = _uri("show", arrival)
        if not resolved:
            buttons, launch = [], _uri("item", arrival)
    else:
        body = arrival.label
        if arrival.kind == "text":
            buttons = [("Copy", _uri("copy", arrival)), ("Open in Drop", _uri("item", arrival))]
        elif arrival.kind == "link":
            buttons = [("Open link", _uri("open", arrival)), ("Copy", _uri("copy", arrival))]
        else:
            buttons = [("Open in Drop", _uri("item", arrival))]
        launch = _uri("item", arrival)
    if not recorded:
        buttons, launch = [], None
    return toast_xml(title, toast_text(body, BODY_CHARS), buttons, launch)


class Toaster:
    """Shows toasts one at a time on a daemon thread, each by a PowerShell process started with
    a constant argv, the XML on its stdin, from the system folder, without a window, and given
    `TIMEOUT_S`. At most `MAX_QUEUE` wait; more are dropped. A failure is logged by its type or
    exit code only. `run` is `subprocess.run` (a fake in tests); `powershell` and `system_dir` are
    `StartupService`'s absolute paths."""

    def __init__(self, run: Callable[..., subprocess.CompletedProcess], powershell: str,
                 system_dir: str):
        self.run = run
        self.powershell = powershell
        self.system_dir = system_dir
        self._queue: queue.Queue[str] = queue.Queue(maxsize=MAX_QUEUE)
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None

    @classmethod
    def for_windows(cls, environ: Mapping[str, str], config_dir: Path) -> Toaster:
        """The real one: PowerShell and the system folder as `StartupService` finds them
        (`CliError` `no_system_folder` when it cannot)."""
        from drop.agent.service import StartupService

        service = StartupService(environ=environ, config_dir=config_dir)
        return cls(subprocess.run, service.powershell, service.system_dir)

    @property
    def argv(self) -> list[str]:
        return [self.powershell, "-NoProfile", "-NonInteractive", "-Command", POWERSHELL_TOAST]

    def show(self, xml: str) -> bool:
        """Queues the toast `xml`; False when the queue is full and it was dropped."""
        try:
            self._queue.put_nowait(xml)
        except queue.Full:
            log.warning("toast dropped: %d waiting", MAX_QUEUE)
            return False
        with self._lock:
            if self._worker is None:
                self._worker = threading.Thread(target=self._work, name="drop-toaster",
                                                daemon=True)
                self._worker.start()
        return True

    def wait(self, timeout: float) -> bool:
        """Waits until every queued toast has been shown or has failed; False on timeout. A
        short-lived process calls it before it exits, which would end the daemon thread."""
        deadline = time.monotonic() + timeout
        with self._queue.all_tasks_done:
            while self._queue.unfinished_tasks:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._queue.all_tasks_done.wait(remaining)
        return True

    def _work(self) -> None:
        while True:
            xml = self._queue.get()
            try:
                self._show_now(xml)
            finally:
                self._queue.task_done()

    def _show_now(self, xml: str) -> None:
        try:
            done = self.run(self.argv, input=xml.encode("ascii"), cwd=self.system_dir,
                            creationflags=CREATE_NO_WINDOW, timeout=TIMEOUT_S,
                            capture_output=True, check=False)
        except Exception as error:  # noqa: BLE001 - a toast never takes its caller down
            log.warning("toast failed (%s)", type(error).__name__)
            return
        code = getattr(done, "returncode", 0)
        if code != 0:
            log.warning("toast failed (exit %d)", code if isinstance(code, int) else -1)
