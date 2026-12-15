"""Where the CLI keeps its configuration and its device token.

One device token per OS instance (spec §7): on Windows in the Credential Manager, elsewhere in a
file only the owner can read. `DROP_TOKEN_STORE=file` uses the file on Windows too (tests, CI).
"""

import json
import os
import sys
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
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


_FOLDER_HINT = ("Check that folder's owner and permissions, or set DROP_CONFIG_DIR to another "
                "folder.")


def _bad_config() -> CliError:
    return CliError("bad_config", "This machine's Drop configuration is damaged.",
                    exit_code=EXIT_AUTH, hint=ENROLL_HINT + " --server URL")


def _unreadable(directory: Path, error: Exception) -> CliError:
    return CliError("config_unreadable",
                    f"Drop cannot read its configuration in {directory} "
                    f"({type(error).__name__}).", exit_code=EXIT_AUTH, hint=_FOLDER_HINT)


def load_config(directory: Path) -> ClientConfig | None:
    """The saved configuration; None when there is none."""
    try:
        raw = (directory / CONFIG_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as error:
        raise _unreadable(directory, error) from None
    try:
        data = json.loads(raw)
        values = [data[f] for f in ("server_url", "device_id", "device_name")]
    except (ValueError, TypeError, KeyError):
        raise _bad_config() from None
    if not all(isinstance(v, str) and v for v in values):
        raise _bad_config()
    return ClientConfig(*values)


def _unwritable(directory: Path, error: OSError) -> CliError:
    return CliError("config_unwritable",
                    f"Drop cannot write in its configuration folder {directory} "
                    f"({type(error).__name__}).", exit_code=EXIT_AUTH,
                    hint=_FOLDER_HINT)


@contextmanager
def _writing(directory: Path) -> Iterator[None]:
    """Creates `directory` (0700 on POSIX); an `OSError` inside becomes `config_unwritable`."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            directory.chmod(0o700)
        yield
    except OSError as error:
        raise _unwritable(directory, error) from None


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


def check_writable(directory: Path) -> None:
    """Creates and removes a scratch file in `directory`, so a folder Drop cannot write is found
    before anything else changes (`enroll` checks before the server rotates any token)."""
    with _writing(directory):
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".probe.")
        os.close(fd)
        os.unlink(tmp)


def save_config(directory: Path, cfg: ClientConfig) -> None:
    with _writing(directory):
        _write_atomically(directory / CONFIG_FILE, json.dumps(asdict(cfg), indent=2) + "\n")


class TokenStore(Protocol):
    def get(self) -> str | None: ...
    def set(self, token: str) -> None: ...
    def delete(self) -> None: ...
    def probe(self) -> None:
        """Raises `CliError` unless a token could be stored; leaves the stored token alone."""
        ...
    def backup(self) -> str | None:
        """What `restore` needs to put the stored token back as it is now."""
        ...
    def restore(self, backup: str | None) -> None: ...


def _other_server() -> CliError:
    return CliError("not_enrolled", "The saved device token is for another server than the "
                    "one this machine is configured for.", exit_code=EXIT_AUTH,
                    hint=ENROLL_HINT)


class FileTokenStore:
    """The token in `<dir>/token`, mode 0600 on POSIX (in a 0700 directory), with the server it
    was issued by on the line after it. Given `server_url`, `get` refuses a token saved for
    another server, so a token is never sent to a server that did not issue it. A file without
    a server line (written before 0.2.0 was final) is taken as it is."""

    def __init__(self, directory: Path, server_url: str | None = None) -> None:
        self.path = directory / TOKEN_FILE
        self.server_url = server_url

    def get(self) -> str | None:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return None
        except OSError as error:
            raise _unreadable(self.path.parent, error) from None
        except ValueError:  # UnicodeDecodeError
            raise CliError("not_enrolled", "This machine's device token file is damaged.",
                           exit_code=EXIT_AUTH, hint=ENROLL_HINT) from None
        token = lines[0].strip() if lines else ""
        saved_for = lines[1].strip() if len(lines) > 1 else ""
        if token and saved_for and self.server_url and saved_for != self.server_url:
            raise _other_server()
        return token or None

    def set(self, token: str) -> None:
        text = token + "\n" + (self.server_url + "\n" if self.server_url else "")
        with _writing(self.path.parent):
            _write_atomically(self.path, text)

    def delete(self) -> None:
        self.path.unlink(missing_ok=True)

    def probe(self) -> None:
        check_writable(self.path.parent)

    def backup(self) -> str | None:
        """None also for a file that cannot be read or decoded: nothing in it is worth putting
        back, and a damaged file must not stop the enrolment that replaces it."""
        try:
            return self.path.read_text(encoding="utf-8")
        except (OSError, ValueError):  # FileNotFoundError and UnicodeDecodeError included
            return None

    def restore(self, backup: str | None) -> None:
        with _writing(self.path.parent):
            if backup is None:
                self.path.unlink(missing_ok=True)
            else:
                _write_atomically(self.path, backup)


def _keyring_failed(error: Exception) -> CliError:
    # The class name only: a keyring's message is not ours to repeat.
    return CliError("token_store_unavailable",
                    "This machine's keyring cannot hold Drop's device token.",
                    exit_code=EXIT_AUTH,
                    hint=f"The keyring failed ({type(error).__name__}); on Windows it can over "
                         "SSH. Set DROP_TOKEN_STORE=file to keep the token in a file in Drop's "
                         "configuration folder instead, then run drop enroll again.")


class KeyringTokenStore:
    """The token in the system keyring (Windows Credential Manager), one entry per server.
    Any keyring failure is `token_store_unavailable` (exit 3)."""

    def __init__(self, server_url: str) -> None:
        self.username = "device-token " + server_url

    def get(self) -> str | None:
        try:
            import keyring  # Windows only: a dependency there, absent elsewhere

            return keyring.get_password(KEYRING_SERVICE, self.username) or None
        except Exception as error:  # noqa: BLE001 - any keyring failure, by class name only
            raise _keyring_failed(error) from None

    def set(self, token: str) -> None:
        self._set(self.username, token)

    def delete(self) -> None:
        self._delete(self.username)

    def probe(self) -> None:
        # Its own entry, so the stored token is never touched.
        self._set(self.username + " (probe)", "probe")
        self._delete(self.username + " (probe)")

    def backup(self) -> str | None:
        return self.get()

    def restore(self, backup: str | None) -> None:
        if backup is None:
            self.delete()
        else:
            self.set(backup)

    @staticmethod
    def _set(username: str, secret: str) -> None:
        try:
            import keyring

            keyring.set_password(KEYRING_SERVICE, username, secret)
        except Exception as error:  # noqa: BLE001 - any keyring failure, by class name only
            raise _keyring_failed(error) from None

    @staticmethod
    def _delete(username: str) -> None:
        try:
            import keyring
            import keyring.errors

            try:
                keyring.delete_password(KEYRING_SERVICE, username)
            except keyring.errors.PasswordDeleteError:
                pass  # nothing stored
        except Exception as error:  # noqa: BLE001 - any keyring failure, by class name only
            raise _keyring_failed(error) from None


def _keyring_wanted(environ: Mapping[str, str], platform: str | None) -> bool:
    platform = sys.platform if platform is None else platform
    return platform == "win32" and environ.get("DROP_TOKEN_STORE") != "file"


def token_store_for(directory: Path, environ: Mapping[str, str], server_url: str,
                    platform: str | None = None) -> TokenStore:
    """Where the token for `server_url` is kept: the keyring on Windows unless
    `DROP_TOKEN_STORE=file`, a file in `directory` everywhere else (`platform` defaults to
    `sys.platform`)."""
    if _keyring_wanted(environ, platform):
        return KeyringTokenStore(server_url)
    return FileTokenStore(directory, server_url)


def token_store(
    directory: Path, environ: Mapping[str, str], platform: str | None = None
) -> TokenStore:
    """The store for the configured server. On Windows the keyring entry is named after that
    server, so without a configuration this raises `not_enrolled`; the file store then gives
    any token it holds."""
    cfg = load_config(directory)
    if not _keyring_wanted(environ, platform):
        return FileTokenStore(directory, None if cfg is None else cfg.server_url)
    if cfg is None:
        raise not_enrolled()
    return KeyringTokenStore(cfg.server_url)
