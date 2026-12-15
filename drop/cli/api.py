"""The CLI's HTTP client for listener T.

Every request names this client's version, so the server can refuse a client it no longer
understands (426), and carries the device token when there is one. The token never appears in
an error, a hint or a log.
"""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx

from drop.cli.errors import (
    DOCTOR_HINT,
    EXIT_REFUSED,
    EXIT_UNREACHABLE,
    CliError,
    error_from_response,
)
from drop.common.version import VERSION

WHEEL_NAME = re.compile(r"nth_drop-[0-9A-Za-z.+!_-]+-py3-none-any\.whl")


def _unreachable() -> CliError:
    return CliError("unreachable", "The Drop server cannot be reached.",
                    exit_code=EXIT_UNREACHABLE, hint=DOCTOR_HINT)


def bad_response() -> CliError:
    return CliError("bad_response", "The server's answer was not what Drop expected.",
                    exit_code=EXIT_UNREACHABLE, hint=DOCTOR_HINT)


def _request_failed(error: httpx.RequestError) -> CliError:
    # Connecting, sending or receiving failed: unreachable. Anything else (an answer that
    # cannot be decoded, a redirect loop) means the answer was not Drop's.
    return _unreachable() if isinstance(error, httpx.TransportError) else bad_response()


def response_json(response: httpx.Response) -> object:
    """The response's JSON body, or None when it has none."""
    try:
        return response.json()
    except ValueError:
        return None


class ApiClient:
    """Requests to `base_url` (such as `https://host.example.ts.net:8443`); every `path` is
    relative to it (`/api/v1/me`, `/client/`)."""

    def __init__(self, base_url: str, token: str | None, *, http: httpx.Client | None = None,
                 timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._owns_http = http is None
        # trust_env off: tailnet traffic never needs a proxy, and a proxy from the environment
        # (or the Windows registry) must never see requests that carry the device token.
        self._http = httpx.Client(timeout=timeout, trust_env=False) if http is None else http

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def _headers(self, versioned: bool) -> dict[str, str]:
        headers = {"User-Agent": f"drop-cli/{VERSION}"}
        if versioned:
            headers["Drop-Client-Version"] = VERSION
        if self._token is not None:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def request(self, method: str, path: str, *, versioned: bool = True,
                headers: dict[str, str] | None = None, **kwargs: Any) -> httpx.Response:
        """The raw response, whatever its status. `versioned=False` leaves out
        `Drop-Client-Version`, so a too-old client can still ask the server what it offers."""
        try:
            return self._http.request(method, self.base_url + path,
                                      headers={**self._headers(versioned), **(headers or {})},
                                      **kwargs)
        except httpx.RequestError as error:
            raise _request_failed(error) from None

    def _checked(self, response: httpx.Response) -> httpx.Response:
        if response.status_code == 426:
            body = response_json(response)
            error = body.get("error") if isinstance(body, dict) else None
            raise self.too_old(error.get("min_version") if isinstance(error, dict) else None)
        if response.status_code >= 400:
            raise error_from_response(response.status_code, response_json(response))
        return response

    def _json(self, response: httpx.Response) -> dict[str, Any]:
        body = response_json(self._checked(response))
        if not isinstance(body, dict):
            raise bad_response()
        return body

    def install_command(self) -> str | None:
        """The command that installs the client this server offers, or None."""
        try:
            response = self.request("GET", "/client/", versioned=False)
        except CliError:
            return None
        body = response_json(response)
        wheel = body.get("wheel") if isinstance(body, dict) else None
        # The hint is a shell command a model may run: only a plain wheel name goes into it.
        if response.status_code != 200 or not isinstance(wheel, str) \
                or not WHEEL_NAME.fullmatch(wheel):
            return None
        return f'uv tool install --reinstall "nth-drop @ {self.base_url}/client/{wheel}"'

    def too_old(self, min_version: object) -> CliError:
        """`client_too_old`, with the command that installs the server's client as its hint."""
        wanted = f" ({min_version} or newer)" if isinstance(min_version, str) else ""
        return CliError("client_too_old",
                        f"This client ({VERSION}) is older than the server accepts{wanted}.",
                        exit_code=EXIT_REFUSED,
                        hint=self.install_command() or "Install a newer drop client.")

    def get_json(self, path: str, params: dict[str, Any] | None = None, *,
                 versioned: bool = True) -> dict[str, Any]:
        return self._json(self.request("GET", path, params=params, versioned=versioned))

    def post_json(self, path: str, body: object) -> dict[str, Any]:
        return self._json(self.request("POST", path, json=body))

    def post_any(self, path: str, body: object) -> object:
        """The checked answer's JSON whatever its type (None when it has none), for callers
        that must treat a malformed 2xx answer themselves."""
        return response_json(self._checked(self.request("POST", path, json=body)))

    def put_json(self, path: str, body: object) -> dict[str, Any]:
        return self._json(self.request("PUT", path, json=body))

    def delete_json(self, path: str) -> dict[str, Any]:
        return self._json(self.request("DELETE", path))

    def put_bytes(self, path: str, data: bytes, params: dict[str, Any]) -> dict[str, Any]:
        return self._json(self.request("PUT", path, content=data, params=params,
                                       headers={"Content-Type": "application/octet-stream"}))

    def delete(self, path: str) -> None:
        self._checked(self.request("DELETE", path))

    @contextmanager
    def stream(self, path: str, *,
               timeout: httpx.Timeout | None = None) -> Iterator[httpx.Response]:
        """A streamed GET; the response is checked before the body is read. `timeout` replaces
        the client's own for this request (the agent's event stream waits longer for a read)."""
        extra = {} if timeout is None else {"timeout": timeout}
        try:
            with self._http.stream("GET", self.base_url + path, headers=self._headers(True),
                                   **extra) as response:
                if response.status_code >= 400:
                    response.read()
                    self._checked(response)
                yield response
        except httpx.RequestError as error:
            raise _request_failed(error) from None
