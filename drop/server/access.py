"""Origin-side verification of the Cloudflare Access JWT.

Cloudflare Access sits in front of the server, but the server does not trust that alone: every
request under /api/v1 must carry a valid `Cf-Access-Jwt-Assertion` signed by the team's Access
keys, addressed to this application's AUD and naming an owner.
"""

import json
import logging
import sqlite3
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Any

import jwt
from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from jwt.algorithms import RSAAlgorithm

from drop.server import db
from drop.server.config import NON_PRODUCTION_ENVS

log = logging.getLogger(__name__)

_ALGORITHMS = ["RS256"]  # fixed; never taken from the token
_CACHE_SECONDS = 3600
_MAX_KEY_AGE_SECONDS = 24 * 3600  # without a successful refresh, cached keys are dropped
_LEEWAY_SECONDS = 30  # clock skew tolerated for iat and nbf
_MIN_REFETCH_SECONDS = 60
_FETCH_TIMEOUT_SECONDS = 5
_MAX_JWKS_BYTES = 1 << 20


class AuthError(Exception):
    """Authentication failed; `code` is for server logs only, never for the client."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Identity:
    email: str
    device_id: str | None
    # On T, the hash of the token the request presented, so a stream can tell when it has been
    # replaced; None on W.
    token_hash: str | None = field(default=None, repr=False)


class SignedOut(Exception):
    """Raised by `require_owner`; answered with a uniform 401 by `signed_out_response`."""


def signed_out_response(_request: Request, _exc: Exception) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "signed_out", "message": "Sign in through Cloudflare Access."}},
        status_code=401,
    )


def _https_fetcher(url: str) -> Callable[[], dict]:
    def fetch() -> dict:
        with urllib.request.urlopen(url, timeout=_FETCH_TIMEOUT_SECONDS) as resp:
            return json.loads(resp.read(_MAX_JWKS_BYTES))

    return fetch


def _parse_jwks(jwks: dict) -> dict[str, Any]:
    keys = {}
    for jwk in jwks.get("keys", []):
        if not isinstance(jwk, dict) or jwk.get("kty") != "RSA":
            continue
        if jwk.get("alg", "RS256") != "RS256" or jwk.get("use", "sig") != "sig":
            continue
        kid = jwk.get("kid")
        if isinstance(kid, str) and kid:
            keys[kid] = RSAAlgorithm.from_jwk(jwk)
    return keys


class AccessVerifier:
    def __init__(
        self,
        team_domain: str,
        aud: str,
        owner_emails: frozenset[str],
        fetch_jwks: Callable[[], dict] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not team_domain or not aud or not owner_emails:
            raise ValueError("Access verification needs a team domain, an AUD and owner emails")
        self._aud = aud
        self._issuer = f"https://{team_domain}"
        self._owners = frozenset(e.lower() for e in owner_emails)
        self._fetch = fetch_jwks or _https_fetcher(
            f"https://{team_domain}/cdn-cgi/access/certs"
        )
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: dict[str, Any] = {}
        self._fetched_at: float | None = None
        self._attempted_at: float | None = None

    def verify(self, token: str) -> str:
        """The owner's email from a login JWT, lower-cased; AuthError otherwise."""
        claims = self._claims(token, "email")
        email = claims["email"]
        if not isinstance(email, str):
            raise AuthError("invalid")
        email = email.lower()
        if email not in self._owners:
            raise AuthError("not_owner")
        return email

    def verify_service(self, token: str) -> str:
        """The `common_name` (a service token's Client ID) of a service-token JWT; AuthError
        otherwise. A token that carries `email` is a person's login, never a service: refusing
        it is what keeps another site from posting with the owner's browser session."""
        claims = self._claims(token, "common_name")
        if "email" in claims:
            raise AuthError("not_service")
        name = claims["common_name"]
        if not isinstance(name, str) or not name:
            raise AuthError("invalid")
        return name

    def _claims(self, token: str, identity_claim: str) -> dict[str, Any]:
        """The claims of `token` once its signature, `aud`, `iss` and (strict) `exp` are
        checked and `identity_claim` is present."""
        if not token:
            raise AuthError("missing")
        try:
            kid = jwt.get_unverified_header(token).get("kid")
        except jwt.InvalidTokenError:
            raise AuthError("invalid") from None
        if not isinstance(kid, str) or not kid:
            raise AuthError("invalid")
        key = self._key_for(kid)
        if key is None:
            raise AuthError("invalid")
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=_ALGORITHMS,
                audience=self._aud,
                issuer=self._issuer,
                options={"require": ["exp", "aud", "iss", identity_claim]},
                leeway=_LEEWAY_SECONDS,
            )
            # The leeway is for tokens minted slightly "in the future" by Cloudflare's clock;
            # expiry stays strict, so a token is never honoured after its exp.
            if int(claims["exp"]) <= time.time():  # PyJWT has checked int() works
                raise jwt.ExpiredSignatureError
        except jwt.ExpiredSignatureError:
            raise AuthError("expired") from None
        except jwt.InvalidAudienceError:
            raise AuthError("wrong_audience") from None
        except jwt.InvalidIssuerError:
            raise AuthError("wrong_issuer") from None
        except jwt.InvalidTokenError:
            raise AuthError("invalid") from None
        return claims

    def _key_for(self, kid: str) -> Any:
        with self._lock:
            now = self._clock()
            stale = self._fetched_at is None or now - self._fetched_at >= _CACHE_SECONDS
            if stale or kid not in self._keys:
                self._refresh(now)
            if self._keys and now - self._fetched_at >= _MAX_KEY_AGE_SECONDS:
                log.warning("access jwks dropped: no successful refresh for 24 hours")
                self._keys = {}
            return self._keys.get(kid)

    def _refresh(self, now: float) -> None:
        # At most one fetch per minute, whatever triggered it, so tokens with made-up key ids
        # cannot be used to hammer Cloudflare. A failed fetch keeps the keys already cached.
        if self._attempted_at is not None and now - self._attempted_at < _MIN_REFETCH_SECONDS:
            return
        self._attempted_at = now
        try:
            keys = _parse_jwks(self._fetch())
        except Exception as exc:  # noqa: BLE001 -- network, JSON or key format; fail closed
            log.warning("access jwks fetch failed: %s", type(exc).__name__)
            if self._keys:
                log.warning(
                    "access jwks: serving cached keys %d s old", now - self._fetched_at
                )
            return
        self._keys = keys
        self._fetched_at = now


def _verified_email(request: Request) -> str:
    # No database access here: an unauthenticated request must never reach SQLite.
    settings = request.app.state.settings
    if settings.auth_mode == "dev":
        if settings.env in NON_PRODUCTION_ENVS and settings.owner_emails:
            return min(settings.owner_emails)
        log.warning("access denied: dev auth refused for env %r", settings.env)
        raise SignedOut
    if settings.auth_mode == "access":
        token = request.headers.get("cf-access-jwt-assertion", "")
        try:
            return request.app.state.access_verifier.verify(token)
        except AuthError as exc:
            log.info("access denied: %s", exc.code)
            raise SignedOut from None
    log.warning("access denied: auth_mode %r unusable", settings.auth_mode)
    raise SignedOut


def require_owner(
    request: Request,
    email: Annotated[str, Depends(_verified_email)],
    conn: Annotated[sqlite3.Connection, Depends(db.get_conn)],
) -> Identity:
    # Plain `def`s: FastAPI runs them in worker threads, where a blocking JWKS fetch is fine.
    # FastAPI resolves sub-dependencies in parameter order, so `_verified_email` has passed
    # before `get_conn` opens a connection (pinned by a test).
    device_id = request.headers.get("x-drop-device")
    if device_id:
        # The connector and the Shortcut are never devices a browser can speak as: naming one
        # counts as naming no device, so nothing sent through W is ever "from Claude" or "from
        # the Shortcut".
        row = conn.execute(
            "SELECT id FROM devices WHERE id = ? AND revoked_at IS NULL"
            " AND kind <> 'connector' AND kind <> 'shortcut'", (device_id,)
        ).fetchone()
        device_id = row["id"] if row else None
    return Identity(email=email, device_id=device_id or None)
