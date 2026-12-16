"""Rules checked on the source of the desktop and the agent: text files are UTF-8 whatever the
locale (Windows' is a code page such as cp1252), and nothing is handed to the shell outside the
gate `actions.may_shell_open`."""

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import drop

PACKAGE = Path(drop.__file__).parent
ENCODED = ("desktop", "agent", "common")  # `common` holds `write_atomically`, which they use


def _sources(*packages: str):
    for package in packages:
        for path in sorted((PACKAGE / package).rglob("*.py")):
            yield path, ast.parse(path.read_text(encoding="utf-8"), str(path))


def _keywords(call: ast.Call) -> set[str | None]:
    return {k.arg for k in call.keywords}


def _text_mode(call: ast.Call, position: int) -> bool:
    """Whether the call opens in text mode: its mode (argument `position`, or `mode=`) is not a
    constant holding `b`; a mode that is not a constant counts as text."""
    mode = next((k.value for k in call.keywords if k.arg == "mode"), None)
    if mode is None and len(call.args) > position:
        mode = call.args[position]
    if mode is None:
        return True
    return not (isinstance(mode, ast.Constant) and isinstance(mode.value, str)
                and "b" in mode.value)


def _locale_encoded(call: ast.Call) -> str | None:
    """What the call is when it reads or writes text in the locale's encoding; else None."""
    func, named = call.func, "encoding" in _keywords(call)
    if isinstance(func, ast.Name) and func.id == "open":
        return None if named or len(call.args) > 3 or not _text_mode(call, 1) else "open"
    if not isinstance(func, ast.Attribute):
        return None
    receiver = func.value.id if isinstance(func.value, ast.Name) else None
    if func.attr == "read_text":
        return None if named or call.args else "read_text"
    if func.attr == "write_text":
        return None if named or len(call.args) > 1 else "write_text"
    if func.attr in ("fdopen",) or (func.attr == "open" and receiver == "io"):
        return None if named or len(call.args) > 3 or not _text_mode(call, 1) else func.attr
    if func.attr == "open" and receiver != "os":  # `Path.open(mode, buffering, encoding)`
        return None if named or len(call.args) > 2 or not _text_mode(call, 0) else "open"
    return None


def test_no_text_file_is_left_to_the_locale_encoding():
    """W1: a manifest holding `Drop → x.lnk` written in UTF-8 and read in cp1252 comes back as
    `Drop â†’ x.lnk`. No `open`, `read_text` or `write_text` of text under `drop/desktop`,
    `drop/agent` or `drop/common` leaves the encoding to the locale."""
    found = [f"{path.relative_to(PACKAGE.parent)}:{node.lineno} {what}"
             for path, tree in _sources(*ENCODED) for node in ast.walk(tree)
             if isinstance(node, ast.Call) and (what := _locale_encoded(node))]
    assert found == []


def test_the_rule_finds_what_it_is_for():
    calls = {"open(p)": "open", "open(p, 'w')": "open", "open(p, mode)": "open",
             "p.read_text()": "read_text", "p.write_text(t)": "write_text",
             "p.open()": "open", "os.fdopen(fd, 'w')": "fdopen",
             "open(p, 'rb')": None, "open(p, encoding='utf-8')": None,
             "p.read_text(encoding='utf-8')": None, "p.write_text(t, 'utf-8')": None,
             "os.open(p, flags)": None, "p.open('rb')": None,
             "os.fdopen(fd, 'w', encoding='utf-8')": None}
    for source, expected in calls.items():
        call = ast.parse(source, mode="eval").body
        assert _locale_encoded(call) == expected, source


_ROUND_TRIP = r"""
import json, locale, sys, warnings
from pathlib import Path
from drop.desktop import install

warnings.simplefilter("error", EncodingWarning)  # from here on: the round trip only
folder = Path(sys.argv[1])
lnk = str(folder / ("Drop " + chr(0x2192) + " x.lnk"))
install.write_manifest(folder / "installed.json", {"version": 1, "shortcuts": [lnk]})
print(json.dumps({"encoding": locale.getencoding(), "utf8_mode": sys.flags.utf8_mode,
                  "back": install.recorded_shortcuts(
                      install.read_manifest(folder / "installed.json")),
                  "lnk": lnk}))
"""


def test_manifest_round_trip_under_a_non_utf8_locale(tmp_path):
    """W1: the manifest is written and read back in UTF-8 by a process whose locale encoding is
    not UTF-8 (on Windows its ANSI code page; elsewhere the C locale's ASCII), with every use
    of the locale's encoding an error."""
    env = {**os.environ, "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0", "LC_ALL": "C",
           "LANG": "C", "PYTHONIOENCODING": "utf-8"}
    env.pop("PYTHONWARNDEFAULTENCODING", None)
    done = subprocess.run([sys.executable, "-X", "warn_default_encoding", "-c", _ROUND_TRIP,
                           str(tmp_path)],
                          env=env, capture_output=True, check=False, timeout=120)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    out = json.loads(done.stdout)
    assert out["utf8_mode"] == 0 and out["encoding"].replace("-", "").lower() != "utf8"
    assert out["back"] == [out["lnk"]]
    raw = (tmp_path / "installed.json").read_bytes()
    assert "Drop \u2192 x.lnk".encode() in raw and b"\\u2192" not in raw


def _names(node: ast.AST) -> set[str]:
    return {n.id if isinstance(n, ast.Name) else n.attr for n in ast.walk(node)
            if isinstance(n, (ast.Name, ast.Attribute))}


def _ungated_shell_opens(tree: ast.AST) -> list[int]:
    """The lines of calls of `shell_open` (by any name or seam: `win32.shell_open`,
    `self.seams.shell_open`, `(a if b else shell_open)(x)`) in a function that has not called
    `may_shell_open` on an earlier line."""
    found = []
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        calls = [n for n in ast.walk(function) if isinstance(n, ast.Call)]
        gates = [n.lineno for n in calls if "may_shell_open" in _names(n.func)]
        found += [n.lineno for n in calls if "shell_open" in _names(n.func)
                  and not any(line < n.lineno for line in gates)]
    return found


def test_shell_open_only_behind_the_gate():
    """Review M3: under `drop/desktop`, `shell_open` is called only after
    `actions.may_shell_open` in the same function."""
    found = [f"{path.relative_to(PACKAGE.parent)}:{line}" for path, tree in _sources("desktop")
             for line in _ungated_shell_opens(tree)]
    assert found == []
    assert _ungated_shell_opens(ast.parse("def f(u):\n    (a if b else shell_open)(u)")) == [2]
    assert _ungated_shell_opens(ast.parse(
        "def f(u):\n    if not actions.may_shell_open(u):\n        return\n"
        "    self.seams.shell_open(u)")) == []
