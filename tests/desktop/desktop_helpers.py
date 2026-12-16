"""Plain helpers for the desktop's tests (`from desktop_helpers import ...`)."""

import subprocess
from dataclasses import replace
from pathlib import Path

from drop.agent.model import Claimed
from drop.agent.policy import Policy, Root
from drop.common import deny
from drop.common.ids import new_id
from drop.desktop.recent import Arrival

KEY = "0123456789abcdef" * 2


def policy_with_root(alias: str, path: Path) -> Policy:
    """One usable root `alias` at `path`, which is also the home folder."""
    denied = deny.builtin_paths(platform="linux", home=path, environ={},
                                config_dir=path / ".config" / "drop")
    return Policy(roots={alias: Root(alias, str(path), path)}, deny=denied, aliases=(),
                  problems=(), home=path)


def make_arrival(**changes) -> Arrival:
    """A folder arrival of `report.pdf` into the inbox; `changes` replace its fields."""
    base = Arrival(delivery=new_id(), item=new_id(), kind="file", mode="folder", root="inbox",
                   placed=("report.pdf",), renamed=False, label="report.pdf", sender="Phone",
                   at="2026-12-15T10:00:00Z", key=KEY)
    return replace(base, **changes)


def claimed(*, mode="folder", kind="file", title="", text=None, root="inbox", sub="",
            sender="Phone", entries=None) -> Claimed:
    item_id = new_id()
    item = {"id": item_id, "kind": kind, "title": title, "text": text,
            "sender": {"id": new_id(), "name": sender, "kind": "browser"},
            "entries": [] if entries is None else entries}
    delivery = {"id": new_id(), "item_id": item_id, "mode": mode, "root": root, "sub": sub,
                "status": "claimed", "attempt": 1, "requested_via": "cli"}
    return Claimed(delivery, item, new_id())


class FakeSeams:
    """The Win32 seams, recording each call; `motw` is what `has_motw` answers."""

    def __init__(self, motw: bool = True):
        self.calls: list[tuple] = []
        self.motw = motw

    def show_in_folder(self, path):
        self.calls.append(("show_in_folder", Path(path)))

    def open_folder(self, path):
        self.calls.append(("open_folder", Path(path)))

    def shell_open(self, target):
        self.calls.append(("shell_open", str(target)))

    def set_clipboard_text(self, text):
        self.calls.append(("set_clipboard_text", text))

    def has_motw(self, path):
        return self.motw

    def post_close(self, window_class):
        self.calls.append(("post_close", window_class))
        return False


class FakeToaster:
    """Records each toast's XML instead of starting PowerShell."""

    def __init__(self, on_show=None):
        self.shown: list[str] = []
        self.on_show = on_show

    def show(self, xml: str) -> bool:
        if self.on_show is not None:
            self.on_show()
        self.shown.append(xml)
        return True

    def wait(self, timeout: float) -> bool:
        return True


def ok_run(argv, **kwargs):
    return subprocess.CompletedProcess(argv, 0)
