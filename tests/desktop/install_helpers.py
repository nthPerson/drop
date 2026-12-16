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

_LITERAL = "'(?:[^'\u2018\u2019\u201a\u201b]|['\u2018\u2019\u201a\u201b]{2})*'"
_SAVED = re.compile(rf"CreateShortcut\(({_LITERAL})\)")
_MOVED = re.compile(rf"Move-Item -LiteralPath ({_LITERAL}) -Destination ({_LITERAL}) -Force")


def _path(literal: str) -> str:
    """A PowerShell literal's path. `StartupService` names its shortcut as a `PureWindowsPath`,
    which off Windows turns `/` into `\\`: turned back here, so the fake writes under
    `tmp_path`, never into the working folder."""
    path = re.sub("(['\u2018\u2019\u201a\u201b])\\1", r"\1", literal[1:-1])
    if os.sep == "/" and path.startswith("\\"):
        path = path.replace("\\", "/")
    assert Path(path).is_absolute(), path
    return path


def saved_by(script: str) -> list[str]:
    """The paths a `shortcuts_script` saves shortcuts to (plain temporary names)."""
    return [_path(m.group(1)) for m in _SAVED.finditer(script)]


def moves_in(script: str) -> list[tuple[str, str]]:
    return [(_path(m.group(1)), _path(m.group(2))) for m in _MOVED.finditer(script)]


def created_by(script: str) -> list[str]:
    """The shortcut paths a `shortcuts_script` writes: where each saved one is moved."""
    return [final for _, final in moves_in(script)]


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
        assert saved_by(script) == [temp for temp, _ in moves_in(script)]  # each one moved
        self.events.append(("run", [PureWindowsPath(p).name for p in paths]))
        if self.fail:
            return subprocess.CompletedProcess(argv, 1, "", "")
        for temp, final in moves_in(script):  # saved, then moved, as PowerShell would
            Path(temp).parent.mkdir(parents=True, exist_ok=True)
            Path(temp).write_bytes(b"lnk")
            os.replace(temp, final)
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


def command_line_to_argv(line: str) -> list[str]:
    """`line` split as Windows' `CommandLineToArgvW` splits it (on Windows the tests check this
    against the real one). The program name runs to the next quote when it starts with one,
    else to the first space or tab, and backslashes in it are plain. After it:
    - spaces and tabs outside quotes end an argument;
    - 2n backslashes then a quote give n backslashes, and the quote opens or closes a quoted
      part; 2n+1 backslashes then a quote give n backslashes and a literal quote;
    - backslashes not followed by a quote are plain;
    - inside a quoted part, `""` gives a literal quote and ends the quoted part."""
    args: list[str] = []
    i, n = 0, len(line)
    if line.startswith('"'):
        end = line.find('"', 1)
        end = n if end < 0 else end
        args.append(line[1:end])
        i = end + 1
    else:
        while i < n and line[i] not in " \t":
            i += 1
        args.append(line[:i])
    while i < n and line[i] in " \t":
        i += 1
    if i >= n:
        return args
    current: list[str] = []
    quotes = 0  # odd: inside a quoted part
    while i < n:
        c = line[i]
        if c in " \t" and quotes % 2 == 0:
            args.append("".join(current))
            current = []
            while i < n and line[i] in " \t":
                i += 1
            if i >= n:
                return args
            continue
        if c == "\\":
            count = 0
            while i < n and line[i] == "\\":
                count += 1
                i += 1
            if i < n and line[i] == '"':
                current.append("\\" * (count // 2))
                if count % 2:
                    current.append('"')
                    i += 1
                    continue
            else:
                current.append("\\" * count)
                continue
            c = '"'
        if c == '"':
            quotes += 1
            i += 1
            while i < n and line[i] == '"':  # consecutive quotes
                quotes += 1
                i += 1
                if quotes == 3:
                    current.append('"')
                    quotes = 0
            if quotes == 2:
                quotes = 0
            continue
        current.append(c)
        i += 1
    args.append("".join(current))
    return args


def real_command_line_to_argv(line: str) -> list[str]:
    """Windows' own `CommandLineToArgvW` (ctypes; on Windows only)."""
    import ctypes
    from ctypes import wintypes

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    count = ctypes.c_int()
    argv = shell32.CommandLineToArgvW(line, ctypes.byref(count))
    if not argv:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return [argv[k] for k in range(count.value)]
    finally:
        kernel32.LocalFree(ctypes.cast(argv, wintypes.HLOCAL))
