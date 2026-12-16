"""The Windows desktop as the agent's hooks (`drop.agent.hooks.AgentHooks`): each arrival is
recorded in `recent.json` and shown as a toast, and the machine list keeps the Send to shortcuts
current once `drop install` has made them. `drop agent run --desktop` builds it (`for_agent`)."""

from __future__ import annotations

import json
import logging
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path

from drop.agent.files import agent_files
from drop.agent.model import Claimed, DeliveryResult
from drop.agent.policy import Policy
from drop.cli import config as client_config
from drop.desktop import actions, recent, toast, win32

log = logging.getLogger("drop.desktop.hooks")

DESKTOP_DIR = "desktop"
MANIFEST = "installed.json"
MAX_MANIFEST_BYTES = 1024 * 1024


class WindowsDesktop:
    """`AgentHooks` for the Windows desktop. `toaster` shows the toasts (`toast.Toaster`);
    `has_motw` and `run` are seams (`win32.has_motw`, `subprocess.run`). With `notifies` False
    the arrivals are recorded but no toast is shown."""

    def __init__(self, config_dir: Path, policy: Policy, toaster: toast.Toaster, *,
                 notifies: bool = True, has_motw: Callable[[Path], bool] | None = None,
                 run: Callable[..., subprocess.CompletedProcess] | None = None):
        self.config_dir = Path(config_dir)
        self.policy = policy
        self.toaster = toaster
        self.notifies = notifies
        self.has_motw = win32.has_motw if has_motw is None else has_motw
        self.run = subprocess.run if run is None else run
        self.recent_path = agent_files(self.config_dir).recent

    @property
    def manifest(self) -> Path:
        """What `drop install` wrote (Task 4), `<config_dir>/desktop/installed.json`."""
        return self.config_dir / DESKTOP_DIR / MANIFEST

    def delivered(self, c: Claimed, result: DeliveryResult | None) -> None:
        """Records the arrival first (a toast's buttons find it there), then queues its toast:
        Open is offered only when its first path resolves and `open_kind` says "open", Show in
        folder only when it resolves (else the body click opens the item in Drop). When the
        record cannot be written, the failure is logged by its type and the toast is shown
        without buttons or body click."""
        arrival = recent.arrival_for(c, result)
        try:
            recent.record(self.recent_path, arrival)
            recorded = True
        except OSError as error:  # still show the arrival, without the buttons that need it
            log.warning("delivery %s: recent.json not written (%s)", arrival.delivery,
                        type(error).__name__)
            recorded = False
        if not self.notifies:
            return
        kind, resolved = "show", True
        if arrival.mode == "folder":
            path = actions.resolve(arrival, self.policy)
            resolved = path is not None
            if path is not None:
                kind = actions.open_kind(path, has_motw=self.has_motw)
        self.toaster.show(toast.arrival_toast(arrival, kind, recorded=recorded,
                                              resolved=resolved))

    def machines(self, devices: list[dict]) -> None:
        """Refreshes the Send to shortcuts (`drop.desktop.sendto.refresh`), only when
        `drop install` made them (`send_to: true` in its manifest)."""
        if not self._send_to():
            return
        cfg = client_config.load_config(self.config_dir)
        if cfg is None:
            return
        from drop.desktop import sendto  # Task 4's; imported only once installed

        sendto.refresh(devices, cfg.device_id, self.manifest, self.run)

    def _send_to(self) -> bool:
        try:
            with open(self.manifest, "rb") as fh:
                data = json.loads(fh.read(MAX_MANIFEST_BYTES))
        except (OSError, ValueError):
            return False
        return isinstance(data, dict) and data.get("send_to") is True


def for_agent(config_dir: Path, policy: Policy, environ: Mapping[str, str]) -> WindowsDesktop:
    """The hooks `drop agent run --desktop` runs with: toasts by PowerShell from the system
    folder (`CliError` `no_system_folder` when Drop cannot find it)."""
    return WindowsDesktop(config_dir, policy, toast.Toaster.for_windows(environ, config_dir))
