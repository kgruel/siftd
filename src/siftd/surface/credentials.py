"""Signing in to a remote siftd from this machine: the OAuth device flow, renewal, and the stored sign-in.

The server only ever checks a token; every way one comes into being is here. Settings are ``[auth]`` in
config.toml. A sign-in is stored per issuer, readable by its owner alone, in the file 0.17 wrote too. No token
appears in a message or an exception.

A sign-in is renewed once half its life is over, not when it is about to end. An identity provider may let the
renewal token end together with the access token (Authentik does by default), so a client that waits for the end
and runs twice a day finds both gone.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import json
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

import httpx

from siftd.config import load_config
from siftd.paths import atomic_write_secure, credential_file

_DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
_SKEW = 120.0  # seconds before its end that a token no longer counts as good: clocks differ, requests take time


class SignInError(Exception):
    """Why there is no usable sign-in, in words for the person who has to act on it."""


@dataclass(frozen=True)
class Issuer:
    """The ``[auth]`` settings: whom to sign in to, and as which client."""

    url: str
    client_id: str
    scope: str = "openid offline_access"
    device_endpoint: str = ""
    token_endpoint: str = ""
    login: str = "siftd auth login"  # the command that signs in to it
    of_client: bool = False  # keep its sign-in apart from another client's of the same issuer

    @property
    def key(self) -> str:
        """What the sign-in is stored under: a token is for one client, and 0.17 knew one client an issuer."""
        return f"{self.url} {self.client_id}" if self.of_client else self.url

    @classmethod
    def configured(cls, config_path: Path | None = None) -> Issuer:
        table = load_config(config_path).get("auth")
        return cls.of(table if isinstance(table, dict) else {}, "[auth]")

    @classmethod
    def of(cls, auth: Mapping[str, Any], where: str, *, login: str = login, of_client: bool = False) -> Issuer:
        """The issuer a table of config.toml names; ``where`` is what the table is called there."""
        missing = [key for key in ("issuer", "client_id") if not auth.get(key)]
        if missing:
            raise SignInError(f"sign-in is not set up: add {' and '.join(missing)} under {where} in config.toml")
        return cls(
            url=str(auth["issuer"]),
            client_id=str(auth["client_id"]),
            scope=str(auth.get("scope") or cls.scope),
            device_endpoint=str(auth.get("device_authorization_endpoint") or ""),
            token_endpoint=str(auth.get("token_endpoint") or ""),
            login=login,
            of_client=of_client,
        )


@dataclass(frozen=True)
class Credential:
    """A stored sign-in. Times are POSIX seconds; ``expires_at`` is None when the issuer never said."""

    issuer: str
    access_token: str
    refresh_token: str | None = None
    expires_at: float | None = None
    obtained_at: float | None = None
    token_type: str = "Bearer"
    scope: str = ""

    def expired(self, now: float) -> bool:
        return self.expires_at is not None and now + _SKEW >= self.expires_at

    def due(self, now: float) -> bool:
        """Whether to renew now: past the middle of its life, or near its end when nobody knows when it began."""
        if self.expires_at is None:
            return False
        began = self.obtained_at or _claim(self.access_token, "iat")
        if began is None or began >= self.expires_at:
            return self.expired(now)
        return self.expired(now) or now >= (began + self.expires_at) / 2


def _claim(token: str, name: str) -> float | None:
    """A time claim of a JWT, unverified: it schedules a renewal and decides nothing about trust."""
    with contextlib.suppress(ValueError, IndexError, AttributeError):
        part = token.split(".")[1]
        value = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get(name)
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
    return None


def load(key: str) -> Credential | None:
    """The sign-in stored under an :attr:`Issuer.key`, or None when there is none that can be read."""
    try:
        raw = json.loads(credential_file(key).read_text(encoding="utf-8"))
        return Credential(**{f.name: raw[f.name] for f in fields(Credential) if f.name in raw})
    except (OSError, ValueError, TypeError):
        return None


def forget(key: str) -> bool:
    """Delete the stored sign-in; whether there was one."""
    with _locked(key):
        path = credential_file(key)
        existed = path.exists()
        path.unlink(missing_ok=True)
        return existed


def _save(key: str, credential: Credential) -> None:
    atomic_write_secure(credential_file(key), json.dumps(asdict(credential)))


@contextmanager
def _locked(key: str) -> Iterator[None]:
    """One renewal at a time: a renewal token works once, and a second use of it can end the whole sign-in."""
    path = credential_file(key).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    with path.open("w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def _request(method: str, url: str, form: Mapping[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    try:
        response = httpx.request(method, url, data=form, headers={"Accept": "application/json"}, timeout=30.0)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise SignInError(f"cannot reach {httpx.URL(url).host or url}: {type(exc).__name__}") from exc
    with contextlib.suppress(ValueError):
        if isinstance(body := response.json(), dict):
            return response.status_code, body
    return response.status_code, {}


def _endpoints(issuer: Issuer) -> tuple[str, str]:
    """The device-authorization and token endpoints: as configured, else as the issuer announces them."""
    if issuer.device_endpoint and issuer.token_endpoint:
        return issuer.device_endpoint, issuer.token_endpoint
    status, found = _request("GET", f"{issuer.url.rstrip('/')}/.well-known/openid-configuration")
    device = issuer.device_endpoint or str(found.get("device_authorization_endpoint") or "")
    token = issuer.token_endpoint or str(found.get("token_endpoint") or "")
    if not device or not token:
        raise SignInError(f"{issuer.url} does not say where to sign in (HTTP {status})")
    return device, token


def _granted(issuer: Issuer, body: Mapping[str, Any], prior: Credential | None = None) -> Credential:
    token = str(body.get("access_token") or "")
    if not token:
        raise SignInError("the issuer answered without a token")
    now, lasts = time.time(), body.get("expires_in")
    return Credential(
        issuer=issuer.url,
        access_token=token,
        refresh_token=body.get("refresh_token") or (prior.refresh_token if prior else None),
        expires_at=now + lasts if isinstance(lasts, (int, float)) and lasts > 0 else _claim(token, "exp"),
        obtained_at=now,
        token_type=str(body.get("token_type") or "Bearer"),
        scope=str(body.get("scope") or (prior.scope if prior else "")),
    )


def sign_in(issuer: Issuer, tell: Callable[[str, str, str | None], None]) -> Credential:
    """Run the device flow (RFC 8628) and store what it grants.

    ``tell`` gets the address to visit, the code to enter there, and an address with the code in it, if any.
    """
    device_url, token_url = _endpoints(issuer)
    status, asked = _request("POST", device_url, {"client_id": issuer.client_id, "scope": issuer.scope})
    code, user_code, visit = (str(asked.get(k) or "") for k in ("device_code", "user_code", "verification_uri"))
    if status != 200 or not (code and user_code and visit):
        raise SignInError(f"the issuer refused to start a sign-in (HTTP {status})")
    tell(visit, user_code, asked.get("verification_uri_complete"))

    wait, deadline = float(asked.get("interval") or 5), time.monotonic() + float(asked.get("expires_in") or 600)
    form = {"grant_type": _DEVICE_GRANT, "device_code": code, "client_id": issuer.client_id}
    while time.monotonic() < deadline:
        time.sleep(wait)
        status, body = _request("POST", token_url, form)
        if status == 200:
            granted = _granted(issuer, body)
            with _locked(issuer.key):
                _save(issuer.key, granted)
            return granted
        match error := str(body.get("error") or ""):
            case "authorization_pending":
                continue
            case "slow_down":
                wait += 5
            case "access_denied":
                raise SignInError("the sign-in was denied")
            case "expired_token":
                break
            case _:
                raise SignInError(f"the sign-in failed (HTTP {status}{f', {error}' if error else ''})")
    raise SignInError("the code ran out before anybody entered it")


def _renew(issuer: Issuer, credential: Credential) -> Credential:
    """Trade the renewal token (RFC 6749, section 6)."""
    if not credential.refresh_token:
        raise SignInError("the issuer gave no renewal token")
    form = {"grant_type": "refresh_token", "refresh_token": credential.refresh_token, "client_id": issuer.client_id}
    status, body = _request("POST", _endpoints(issuer)[1], form)
    if status != 200:
        error = str(body.get("error") or "")
        raise SignInError(f"the issuer refused to renew it (HTTP {status}{f', {error}' if error else ''})")
    return _granted(issuer, body, prior=credential)


def current(issuer: Issuer, *, rejected: str | None = None) -> tuple[Credential, str | None]:
    """The sign-in to present now, renewed if it is time, and why a renewal failed while it still works.

    ``rejected`` is a token the server just turned down: it is renewed whatever its age, unless another process
    has already replaced it. Raises :class:`SignInError` when there is nothing left to present.
    """
    credential = load(issuer.key)
    if credential is None:
        raise SignInError(f"not signed in to {issuer.url}: run `{issuer.login}`")
    if not credential.due(time.time()) and credential.access_token != rejected:
        return credential, None
    with _locked(issuer.key):
        credential = load(issuer.key) or credential
        if not credential.due(time.time()) and credential.access_token != rejected:
            return credential, None
        try:
            credential = _renew(issuer, credential)
        except SignInError as exc:
            if credential.expired(time.time()) or credential.access_token == rejected:
                raise SignInError(f"the sign-in to {issuer.url} has ended ({exc}): run `{issuer.login}`") from exc
            return credential, str(exc)
        _save(issuer.key, credential)
        return credential, None
