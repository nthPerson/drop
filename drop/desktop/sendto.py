"""Explorer's "Send to" menu: `Drop → the feed` and `Drop → <machine>` for each of the owner's
other machines. `drop install` writes them; the agent keeps the machines current (`refresh`,
from `hooks.WindowsDesktop.machines`) once the manifest says `send_to`.

A machine's name is the one thing from the server that reaches a file name, and only when
`MACHINE_NAME` accepts it whole: any other name is skipped, never cleaned up into another. A
shortcut is removed only when the manifest records it and it is a `.lnk` directly inside the
SendTo folder; nothing else in that folder is ever touched."""

from __future__ import annotations

import logging
import ntpath
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from drop.agent.service import ShortcutSpec, StartupService
from drop.common.destinations import MACHINE_NAME
from drop.common.fsops import is_link_like
from drop.desktop.install import (
    MAX_SENDTO_MACHINES,
    Layout,
    manifest_lock,
    read_manifest,
    recorded_shortcuts,
    remove_leftovers,
    write_manifest,
    write_shortcuts,
)

log = logging.getLogger("drop.desktop.sendto")

# The agent calls `refresh` on its own thread: it waits this long at most for the manifest's lock
# (`install.manifest_lock`), then skips the round; the next machine list tries again.
REFRESH_WAIT_S = 1.0


def machine_names(devices: list[dict], self_id: str) -> list[str]:
    """The live machines' names but this one's, in the server's order, each a `MACHINE_NAME`,
    at most `MAX_SENDTO_MACHINES`."""
    names: list[str] = []
    for device in devices:
        if not isinstance(device, dict) or device.get("kind") != "machine":
            continue
        name = device.get("name")
        if device.get("id") == self_id or not isinstance(name, str):
            continue
        if MACHINE_NAME.fullmatch(name) and name not in names:
            names.append(name)
        if len(names) == MAX_SENDTO_MACHINES:
            break
    return names


def wanted(devices: list[dict], self_id: str,
           layout: Layout | None = None) -> dict[str, ShortcutSpec]:
    """The Send to shortcuts there should be, by file name: the feed, then each machine of
    `machine_names`. `layout` is this process's (its environment and configuration folder)
    when None."""
    if layout is None:
        from drop.cli import config as client_config

        layout = Layout.build(Path(os.path.abspath(client_config.config_dir(os.environ))),
                              os.environ)
    specs = [layout.send_spec(None), *(layout.send_spec(n) for n in machine_names(devices,
                                                                                 self_id))]
    return {Path(str(spec.lnk)).name: spec for spec in specs}


def refresh(devices: list[dict], self_id: str, manifest_path: Path,
            run: Callable[..., subprocess.CompletedProcess], *,
            environ: Mapping[str, str] | None = None, python: Path | None = None) -> bool:
    """Brings the Send to shortcuts in line with `devices`. Nothing happens (`run` is not
    called) when the wanted names are the recorded ones and their files exist. Otherwise it
    records the new list first, removes recorded shortcuts no longer wanted, and writes the
    missing ones in one script per twelve, all under the manifest's lock (`REFRESH_WAIT_S`). A
    file of a wanted name that the manifest does not list is someone else's: it is neither
    written over nor recorded. False when something failed or the lock stayed busy (logged by
    type); the next machine list tries again. Never raises."""
    try:
        return _refresh(devices, self_id, Path(manifest_path), run,
                        os.environ if environ is None else environ,
                        Path(sys.executable) if python is None else python)
    except Exception as error:  # noqa: BLE001 - the agent's thread must go on
        log.warning("send to refresh failed (%s)", type(error).__name__)
        return False


def _refresh(devices: list[dict], self_id: str, manifest_path: Path,
             run: Callable[..., subprocess.CompletedProcess], environ: Mapping[str, str],
             python: Path) -> bool:
    folder = manifest_path.parent
    if is_link_like(folder) or not manifest_path.is_file():
        return True  # not installed (or not by Drop): nothing to keep current
    with manifest_lock(folder, REFRESH_WAIT_S) as locked:
        if not locked:
            log.info("send to refresh skipped: the manifest is busy")
            return False
        return _refresh_locked(devices, self_id, manifest_path, run, environ, python)


def _refresh_locked(devices: list[dict], self_id: str, manifest_path: Path,
                    run: Callable[..., subprocess.CompletedProcess],
                    environ: Mapping[str, str], python: Path) -> bool:
    manifest = read_manifest(manifest_path)
    if manifest.get("send_to") is not True:
        return True
    layout = Layout.build(manifest_path.parent.parent, environ, python,
                          token_file=manifest.get("token_store") == "file")
    remove_leftovers((layout.sendto,))
    want = {ntpath.normcase(name): spec for name, spec in wanted(devices, self_id,
                                                                  layout).items()}
    recorded = recorded_shortcuts(manifest)
    ours = {ntpath.normcase(p.name): text for text in recorded
            if (p := layout.known(text, (layout.sendto,))) is not None}
    # A shortcut of that name that Drop did not record was made by someone else: left alone.
    mine = {name: spec for name, spec in want.items()
            if name in ours or not Path(str(spec.lnk)).exists()}
    missing = [spec for spec in mine.values() if not Path(str(spec.lnk)).is_file()]
    if set(ours) == set(mine) and not missing:
        return True
    others = [text for text in recorded if layout.known(text, (layout.sendto,)) is None]
    manifest = {**manifest, "shortcuts": list(dict.fromkeys(
        [*others, *(str(spec.lnk) for spec in mine.values())]))}
    write_manifest(manifest_path, manifest)  # first: what is about to exist is recorded
    for name, text in ours.items():
        if name not in mine:
            try:
                Path(text).unlink(missing_ok=True)
            except OSError as error:
                log.warning("send to shortcut not removed (%s)", type(error).__name__)
    if not missing:
        return True
    service = StartupService(config_dir=layout.config_dir, environ=environ, python=python)
    layout.sendto.mkdir(parents=True, exist_ok=True)
    if not write_shortcuts(run, service.powershell, service.system_dir, missing):
        log.warning("send to shortcuts not written")
        return False
    log.info("send to refreshed: %d shortcuts written", len(missing))
    return True
