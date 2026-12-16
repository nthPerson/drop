import logging
import types

import pytest
from desktop_helpers import FakeToaster

from drop.agent.files import agent_files
from drop.desktop import __main__ as dropw


def test_off_windows_every_command_exits_5(tmp_path):
    for name in dropw.COMMANDS:
        assert dropw.main([name, "--config-dir", str(tmp_path)], platform="linux") == 5
    assert list(tmp_path.iterdir()) == []


def test_unknown_command_exits_1(tmp_path):
    assert dropw.main(["run", "--config-dir", str(tmp_path)], platform="win32") == 1
    assert dropw.main([], platform="win32") == 1


def test_dispatch_imports_only_the_command_asked_for(tmp_path, monkeypatch):
    assert dropw._command("handle").__name__ == "drop.desktop.handle"
    seen = []

    def load(name):
        seen.append(name)
        return types.SimpleNamespace(run=lambda argv: seen.append(argv) or 3)

    monkeypatch.setattr(dropw, "_command", load)
    code = dropw.main(["feed", "--config-dir", str(tmp_path), "--", "x"], platform="win32",
                      environ={})
    assert code == 3 and seen == ["feed", ["--config-dir", str(tmp_path), "--", "x"]]
    assert agent_files(tmp_path).desktop_log.exists()  # the log goes to desktop.log
    assert dropw.COMMANDS == ("tray", "send", "clip", "handle", "feed")


@pytest.mark.parametrize("no_toast", [False, True])
def test_unexpected_error_logged_by_type_toasts_and_exits_4(tmp_path, monkeypatch, caplog,
                                                           no_toast):
    def broken(argv):
        raise RuntimeError("secret text from the feed")

    toasters = []

    def make_toaster(environ, config_dir):
        toasters.append(FakeToaster())
        return toasters[-1]

    monkeypatch.setattr(dropw, "_command", lambda name: types.SimpleNamespace(run=broken))
    monkeypatch.setattr(dropw, "_toaster", make_toaster)
    caplog.set_level(logging.INFO, logger="drop")
    argv = ["send", "--config-dir", str(tmp_path), *(["--no-toast"] if no_toast else []),
            "--", "secret path"]
    assert dropw.main(argv, platform="win32", environ={}) == 4
    assert "RuntimeError" in caplog.text and "secret" not in caplog.text
    log = agent_files(tmp_path).desktop_log.read_text(encoding="utf-8")
    assert "RuntimeError" in log and "secret" not in log
    if no_toast:
        assert toasters == []
    else:
        assert len(toasters[0].shown) == 1 and "Drop failed unexpectedly." in toasters[0].shown[0]
