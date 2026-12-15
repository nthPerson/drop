"""Where the CLI keeps its configuration and its device token.

One device token per OS instance (spec §7): on Windows in the Credential Manager, elsewhere in a
file only the owner can read. `DROP_TOKEN_STORE=file` uses the file on Windows too (tests, CI).
"""

import json
import os
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

from drop.cli.errors import ENROLL_HINT, EXIT_AUTH, CliError, not_enrolled

CONFIG_FILE = "config.json"
TOKEN_FILE = "token"
KEYRING_SERVICE = "drop"


def config_dir(environ: Mapping[str, str], platform: str = sys.platform) -> Path:
    """`DROP_CONFIG_DIR`, else `%APPDATA%\\Drop` on Windows, else `$XDG_CONFIG_HOME/drop` or
    `~/.config/drop`."""
    if environ.get("DROP_CONFIG_DIR"):
        return Path(environ["DROP_CONFIG_DIR"])
    if platform == "win32":
        appdata = environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / "Drop"
    if environ.get("XDG_CONFIG_HOME"):
        return Path(environ["XDG_CONFIG_HOME"]) / "drop"
    home = Path(environ["HOME"]) if environ.get("HOME") else Path.home()
    return home / ".config" / "drop"


@dataclass(frozen=True)
class ClientConfig:
    server_url: str
    device_id: str
    device_name: str


def _bad_config() -> CliError:
    return CliError("bad_config", "This machine's Drop configuration is damaged.",
                    exit_code=EXIT_AUTH, hint=ENROLL_HINT + " --server URL")


def load_config(directory: Path) -> ClientConfig | None:
    """The saved configuration; None when there is none."""
    try:
        raw = (directory / CONFIG_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        data = json.loads(raw)
        values = [data[f] for f in ("server_url", "device_id", "device_name")]
    except (ValueError, TypeError, KeyError):
        raise _bad_config() from None
    if not all(isinstance(v, str) and v for v in values):
        raise _bad_config()
    return ClientConfig(*values)


def _make_dir(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        directory.chmod(0o700)


def _write_atomically(path: Path, text: str) -> None:
    """Writes `text` to a new file beside `path`, then renames it over `path`. `mkstemp` creates
    the file with mode 0600 on POSIX, so a token is never readable by others, even briefly."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def save_config(directory: Path, cfg: ClientConfig) -> None:
    _make_dir(directory)
    _write_atomically(directory / CONFIG_FILE, json.dumps(asdict(cfg), indent=2) + "\n")


class TokenStore(Protocol):
    def get(self) -> str | None: ...
    def set(self, token: str) -> None: ...
    def delete(self) -> None: ...


class FileTokenStore:
    """The token in `<dir>/token`, mode 0600 on POSIX (in a 0700 directory)."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / TOKEN_FILE

    def get(self) -> str | None:
        try:
            token = self.path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        return token or None

    def set(self, token: str) -> None:
        _make_dir(self.path.parent)
        _write_atomically(self.path, token + "\n")

    def delete(self) -> None:
        self.path.unlink(missing_ok=True)


class KeyringTokenStore:
    """The token in the system keyring (Windows Credential Manager), one entry per server."""

    def __init__(self, server_url: str) -> None:
        self.username = "device-token " + server_url

    def get(self) -> str | None:
        import keyring  # Windows only: a dependency there, absent elsewhere

        return keyring.get_password(KEYRING_SERVICE, self.username) or None

    def set(self, token: str) -> None:
        import keyring

        keyring.set_password(KEYRING_SERVICE, self.username, token)

    def delete(self) -> None:
        import keyring
        import keyring.errors

        try:
            keyring.delete_password(KEYRING_SERVICE, self.username)
        except keyring.errors.PasswordDeleteError:
            pass


def token_store(
    directory: Path, environ: Mapping[str, str], platform: str = sys.platform
) -> TokenStore:
    """The keyring on Windows (its entry named after the configured server, so call this once
    a configuration is saved) unless `DROP_TOKEN_STORE=file`; the file everywhere else."""
    if platform == "win32" and environ.get("DROP_TOKEN_STORE") != "file":
        cfg = load_config(directory)
        if cfg is None:
            raise not_enrolled()
        return KeyringTokenStore(cfg.server_url)
    return FileTokenStore(directory)
