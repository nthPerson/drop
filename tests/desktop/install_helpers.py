"""Fakes for `drop install`, Send to and their commands (`from install_helpers import ...`):
nothing here starts a process, touches a registry or writes outside `tmp_path`."""

import os
import re
import subprocess
from pathlib import Path, PureWindowsPath

from drop.agent.policy import save_config as save_agent_config
from drop.cli.config import ClientConfig, FileTokenStore, save_config
from drop.common.ids import new_id
from drop.desktop import install

_CREATED = re.compile(r"CreateShortcut\('((?:[^']|'')*)'\)")


def created_by(script: str) -> list[str]:
    """The shortcut paths a `shortcuts_script` writes. `StartupService` names its shortcut as a
    `PureWindowsPath`, which off Windows turns `/` into `\\`: turned back here, so the fake
    writes under `tmp_path`, never into the working folder."""
    paths = [m.group(1).replace("''", "'") for m in _CREATED.finditer(script)]
    if os.sep == "/":
        paths = [p.replace("\\", "/") if p.startswith("\\") else p for p in paths]
    for path in paths:
        assert Path(path).is_absolute(), path
    return paths


class FakeRun:
    """`subprocess.run` for PowerShell: records each script and, unless `fail`, creates the
    shortcut files it names (empty), as PowerShell would."""

    def __init__(self, events: list | None = None, fail: bool = False):
        self.scripts: list[str] = []
        self.events = [] if events is None else events
        self.fail = fail

    def __call__(self, argv, **kw):
        assert argv[1:4] == ["-NoProfile", "-NonInteractive", "-Command"], argv
        script = argv[4]
        self.scripts.append(script)
        paths = created_by(script)
        self.events.append(("run", [PureWindowsPath(p).name for p in paths]))
        if self.fail:
            return subprocess.CompletedProcess(argv, 1, "", "")
        for path in paths:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(b"lnk")
        return subprocess.CompletedProcess(argv, 0, "", "")


class FakeRegistry:
    """`HKCU` as a dict of `(key, name) -> value`; `fail` makes every call raise."""

    def __init__(self, events: list | None = None, fail: bool = False, watch: Path | None = None):
        self.values: dict[tuple[str, str], str] = {}
        self.deleted: list[str] = []
        self.events = [] if events is None else events
        self.fail = fail
        self.watch = watch  # a path whose existence each call records

    def set(self, key, name, value):
        self.events.append(("reg", self.watch.exists() if self.watch else None))
        if self.fail:
            raise PermissionError("denied")
        self.values[(key, name)] = value

    def delete_tree(self, key):
        self.events.append(("delete_tree", key))
        if self.fail:
            raise PermissionError("denied")
        self.deleted.append(key)
        self.values = {k: v for k, v in self.values.items()
                       if k[0] != key and not k[0].startswith(key + "\\")}


class Machine:
    """A Windows user's folders under `tmp_path`: home, APPDATA, the configuration (enrolled,
    with `agent.toml` unless told otherwise) and a tool environment with `pythonw.exe`."""

    def __init__(self, tmp_path: Path, *, enrolled: bool = True, agent_toml: bool = True,
                 config_name: str = "cfg"):
        self.home = tmp_path / "home"
        self.appdata = self.home / "AppData" / "Roaming"
        self.cfg = tmp_path / config_name
        self.py = tmp_path / "tool" / "Scripts"
        for folder in (self.home / "Drop", self.appdata, self.py):
            folder.mkdir(parents=True, exist_ok=True)
        for name in ("python.exe", "pythonw.exe"):
            (self.py / name).touch()
        self.device_id = new_id()
        if enrolled:
            save_config(self.cfg, ClientConfig("http://127.0.0.1:8761", self.device_id,
                                               "lark-dev"))
            FileTokenStore(self.cfg).set("drop_" + "a" * 43)
        if agent_toml:
            save_agent_config(self.cfg, {"inbox": "~/Drop"}, [], [])
        self.environ = {"DROP_CONFIG_DIR": str(self.cfg), "DROP_TOKEN_STORE": "file",
                        "HOME": str(self.home), "USERPROFILE": str(self.home),
                        "APPDATA": str(self.appdata), "SystemRoot": "C:\\Windows"}
        self.events: list = []
        self.run = FakeRun(self.events)
        self.reg = FakeRegistry(self.events, watch=self.cfg / "desktop" / "installed.json")
        self.launched: list[list[str]] = []
        self.closed: list[str] = []
        self.on_agent_start = None  # called when the agent is launched (its first refresh)

    @property
    def python(self) -> Path:
        return self.py / "python.exe"

    @property
    def windows(self) -> Path:
        return self.appdata / "Microsoft" / "Windows"

    @property
    def startup(self) -> Path:
        return self.windows / "Start Menu" / "Programs" / "Startup"

    @property
    def programs(self) -> Path:
        return self.windows / "Start Menu" / "Programs" / "Drop"

    @property
    def sendto(self) -> Path:
        return self.windows / "SendTo"

    @property
    def manifest(self) -> Path:
        return self.cfg / "desktop" / "installed.json"

    def launch(self, argv, **kw):
        self.events.append(("launch", argv[3:5]))
        self.launched.append([str(a) for a in argv])
        if list(argv[3:5]) == ["drop.cli", "agent"] and self.on_agent_start is not None:
            self.on_agent_start()

    def post_close(self, window_class):
        self.events.append(("post_close", window_class))
        self.closed.append(window_class)
        return True

    def seams(self) -> install.Seams:
        return install.Seams(run=self.run, reg=self.reg, launch=self.launch,
                             post_close=self.post_close, python=self.python,
                             sleep=lambda s: None)

    def layout(self) -> install.Layout:
        return install.Layout.build(self.cfg, self.environ, self.python)


def devices(machine: Machine, *names: str) -> list[dict]:
    """The server's device list: this machine, a phone, then machines called `names`."""
    return [{"id": machine.device_id, "name": "lark-dev", "kind": "machine"},
            {"id": new_id(), "name": "phone", "kind": "phone"},
            *({"id": new_id(), "name": n, "kind": "machine"} for n in names)]


class UndecodableRun(FakeRun):
    """PowerShell failing from its `fail_from`-th call on, its error in the OEM code page (a
    `C:\\Users\\M\u00fcller` path in cp850), decoded as `subprocess.run` would decode it with
    the arguments it was given."""

    def __init__(self, events: list | None = None, fail_from: int = 0):
        super().__init__(events)
        self.fail_from = fail_from

    def __call__(self, argv, **kw):
        if len(self.scripts) < self.fail_from:
            return super().__call__(argv, **kw)
        self.scripts.append(argv[4])
        raw = "Cannot save C:\\Users\\M\u00fcller\\Drop.lnk".encode("cp850")
        stderr = raw.decode(kw.get("encoding") or "cp1252", kw.get("errors") or "strict") \
            if kw.get("text") else raw
        return subprocess.CompletedProcess(argv, 1, "", stderr)
