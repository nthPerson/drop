import stat
import sys
import types
import uuid
from pathlib import Path

import pytest

from drop.cli.config import (
    ClientConfig,
    FileTokenStore,
    KeyringTokenStore,
    config_dir,
    load_config,
    save_config,
    token_store,
)
from drop.cli.errors import CliError

SERVER = "https://host.example.ts.net:8443"


def test_config_dir_per_platform():
    assert config_dir({"APPDATA": r"C:\Users\o\AppData\Roaming"}, "win32") == \
        Path(r"C:\Users\o\AppData\Roaming") / "Drop"
    assert config_dir({"XDG_CONFIG_HOME": "/x", "HOME": "/h"}, "linux") == Path("/x/drop")
    assert config_dir({"DROP_CONFIG_DIR": "/c", "XDG_CONFIG_HOME": "/x"}, "linux") == Path("/c")
    assert config_dir({"HOME": "/h"}, "linux") == Path("/h") / ".config" / "drop"


def test_config_round_trip(tmp_path):
    cfg = ClientConfig(SERVER, "01JF0000000000000000000000", "lark-dev")
    assert load_config(tmp_path / "cfg") is None
    save_config(tmp_path / "cfg", cfg)
    assert load_config(tmp_path / "cfg") == cfg
    assert [p.name for p in (tmp_path / "cfg").iterdir()] == ["config.json"]
    if sys.platform != "win32":
        assert stat.S_IMODE((tmp_path / "cfg").stat().st_mode) == 0o700


@pytest.mark.parametrize("text", ["{", "[]", '{"server_url": "x"}'])
def test_a_damaged_config_says_enrol_again(tmp_path, text):
    (tmp_path / "config.json").write_text(text)
    with pytest.raises(CliError) as e:
        load_config(tmp_path)
    assert (e.value.code, e.value.exit_code) == ("bad_config", 3) and "drop enroll" in e.value.hint


def test_file_token_store(tmp_path):
    store = FileTokenStore(tmp_path / "cfg")
    assert store.get() is None
    store.set("drop_" + "a" * 43)
    assert store.get() == "drop_" + "a" * 43
    if sys.platform != "win32":
        assert stat.S_IMODE((tmp_path / "cfg" / "token").stat().st_mode) == 0o600
    store.set("drop_" + "b" * 43)
    assert store.get() == "drop_" + "b" * 43
    store.delete()
    store.delete()
    assert store.get() is None


def _fake_keyring(monkeypatch):
    saved: dict[tuple[str, str], str] = {}

    class PasswordDeleteError(Exception):
        pass

    def delete_password(service, username):
        if (service, username) not in saved:
            raise PasswordDeleteError
        del saved[(service, username)]

    errors = types.SimpleNamespace(PasswordDeleteError=PasswordDeleteError)
    fake = types.SimpleNamespace(
        get_password=lambda service, username: saved.get((service, username)),
        set_password=lambda service, username, pw: saved.__setitem__((service, username), pw),
        delete_password=delete_password,
        errors=errors,
    )
    monkeypatch.setitem(sys.modules, "keyring", fake)
    monkeypatch.setitem(sys.modules, "keyring.errors", errors)
    return saved


def test_token_store_choice(tmp_path, monkeypatch):
    saved = _fake_keyring(monkeypatch)
    save_config(tmp_path, ClientConfig(SERVER, "01JF0000000000000000000000", "mf-pc"))
    store = token_store(tmp_path, {}, "win32")
    assert isinstance(store, KeyringTokenStore)
    store.set("drop_" + "a" * 43)
    assert saved == {("drop", "device-token " + SERVER): "drop_" + "a" * 43}
    assert store.get() == "drop_" + "a" * 43
    store.delete()
    store.delete()
    assert store.get() is None and not (tmp_path / "token").exists()
    assert isinstance(token_store(tmp_path, {"DROP_TOKEN_STORE": "file"}, "win32"), FileTokenStore)
    assert isinstance(token_store(tmp_path, {}, "linux"), FileTokenStore)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Manager")
def test_real_keyring_round_trip():
    store = KeyringTokenStore(f"https://test-{uuid.uuid4().hex}.example.ts.net")
    try:
        assert store.get() is None
        store.set("drop_" + "c" * 43)
        assert store.get() == "drop_" + "c" * 43
    finally:
        store.delete()
    assert store.get() is None


def test_keyring_failures_are_a_cli_error_without_the_token(tmp_path, monkeypatch):
    def fail(*args):
        raise OSError("CredWrite failed: 1312 drop_" + "z" * 43)

    errors_ns = types.SimpleNamespace(PasswordDeleteError=type("E", (Exception,), {}))
    monkeypatch.setitem(sys.modules, "keyring", types.SimpleNamespace(
        get_password=fail, set_password=fail, delete_password=fail, errors=errors_ns))
    monkeypatch.setitem(sys.modules, "keyring.errors", errors_ns)
    store = KeyringTokenStore(SERVER)
    for call in (store.get, lambda: store.set("drop_" + "z" * 43), store.delete, store.probe):
        with pytest.raises(CliError) as e:
            call()
        assert (e.value.code, e.value.exit_code) == ("token_store_unavailable", 3)
        assert "DROP_TOKEN_STORE=file" in e.value.hint and "OSError" in e.value.hint
        assert "drop_" not in e.value.message + e.value.hint


def test_probes_leave_the_real_token_alone(tmp_path, monkeypatch):
    saved = _fake_keyring(monkeypatch)
    keyring_store = KeyringTokenStore(SERVER)
    keyring_store.set("drop_" + "a" * 43)
    keyring_store.probe()
    assert saved == {("drop", "device-token " + SERVER): "drop_" + "a" * 43}
    file_store = FileTokenStore(tmp_path / "cfg")
    file_store.set("drop_" + "b" * 43)
    file_store.probe()
    assert file_store.get() == "drop_" + "b" * 43
    assert [p.name for p in (tmp_path / "cfg").iterdir()] == ["token"]


def test_a_file_token_is_bound_to_its_server(tmp_path):
    FileTokenStore(tmp_path, SERVER).set("drop_" + "a" * 43)
    assert (tmp_path / "token").read_text().splitlines() == ["drop_" + "a" * 43, SERVER]
    assert FileTokenStore(tmp_path, SERVER).get() == "drop_" + "a" * 43
    assert FileTokenStore(tmp_path).get() == "drop_" + "a" * 43
    with pytest.raises(CliError) as e:
        FileTokenStore(tmp_path, "https://other.example.ts.net:8443").get()
    assert (e.value.code, e.value.exit_code) == ("not_enrolled", 3)
    assert "drop_" not in e.value.message + e.value.hint


def test_a_token_file_without_its_server_still_works(tmp_path):
    (tmp_path / "token").write_text("drop_" + "a" * 43 + "\n")
    assert FileTokenStore(tmp_path, SERVER).get() == "drop_" + "a" * 43


@pytest.mark.parametrize("before", [None, "drop_old\n" + SERVER + "\n"])
def test_a_file_token_backup_restores_what_was_there(tmp_path, before):
    store = FileTokenStore(tmp_path, SERVER)
    if before is not None:
        (tmp_path / "token").write_text(before)
    backup = store.backup()
    store.set("drop_new")
    store.restore(backup)
    path = tmp_path / "token"
    assert (path.read_text() if path.exists() else None) == before
