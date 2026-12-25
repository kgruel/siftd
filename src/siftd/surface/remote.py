"""A siftd server at the other end of a push or a pull: its settings, the token to show it, and its store over HTTP.

A server is ``[sync.remotes.<name>]`` in config.toml: ``path`` is its address, ``push`` says what it is sent.
"""

from __future__ import annotations

import os
import subprocess
import time
import tomllib
from collections.abc import Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from siftd.capture.exchange import Held, Parcel
from siftd.capture.wire import (
    PROTOCOL,
    held_from_json,
    held_to_json,
    parcel_from_json,
    parcel_to_json,
    refusal_from_json,
)
from siftd.config import load_config
from siftd.surface.credentials import Issuer, SignInError, current

EVERYTHING = "everything"  # ``push`` set to this instead of a list: every session on this machine

_AT_ONCE = 8  # chunks on their way at a time: one after the other, a first push waits for the network all day
ASKED_AT_ONCE = 256  # logs in one question
_TRIES = (1.0, 4.0)  # seconds to wait before trying again: every step may be made twice
_NOT_NOW = frozenset({502, 503, 504})  # what a proxy says for a server that is starting again, and a busy one itself
_TOKEN_ENV = "SIFTD_SERVE_TOKEN"
_TIMEOUT = httpx.Timeout(300.0, connect=15.0)


class RemoteError(Exception):
    """Why a server cannot be pushed to or pulled from, in words for the person who has to act on it.

    ``quoted`` ends them, and is what somebody else said: the server, or the command that gets the token. Nobody knows
    what is in that, so ``said`` is without it, for the log."""

    def __init__(self, said: str, quoted: str = "") -> None:
        super().__init__(f"{said}: {quoted}" if quoted else said)
        self.said = said


@dataclass(frozen=True)
class Remote:
    """What config.toml says of a server."""

    name: str
    url: str
    push: str | tuple[str, ...] | None  # EVERYTHING, the names of projects, or None where it does not say
    auth: Mapping[str, Any]
    auth_table: str  # what the table with ``auth`` is called

    @property
    def issuer(self) -> Issuer:
        """Whom to sign in to for this server."""
        if self.auth_table == "[auth]":
            return Issuer.of(self.auth, self.auth_table)
        return Issuer.of(self.auth, self.auth_table, login=f"siftd auth login {self.name}", of_client=True)

    @classmethod
    def configured(cls, name: str, config_path: Path | None = None) -> Remote:
        try:
            config = load_config(config_path)
        except tomllib.TOMLDecodeError as exc:
            raise RemoteError("config.toml cannot be read", str(exc)) from exc
        remotes = _table(_table(config, "sync"), "remotes")
        if name not in remotes:
            known = f"; there is {', '.join(sorted(remotes))}" if remotes else ""
            raise RemoteError(f"no server is called {name!r}: add [sync.remotes.{name}] to config.toml{known}")
        said, where = _table(remotes, name), f"[sync.remotes.{name}]"
        url = str(said.get("path") or "")
        if said.get("host") or not _is_address(url):
            raise RemoteError(
                f'{where} must say path = "https://...", the address of a siftd server: siftd no longer goes over '
                "SSH or to a file"
            )
        if said.get("filters"):
            raise RemoteError(
                f"{where} has filters, which siftd 0.18 does not read. Delete them, and say in push what the server "
                "is to get"
            )
        auth, table = _table(said, "auth"), f"[sync.remotes.{name}.auth]"
        if not auth:
            shared = sorted(n for n in remotes if not _table(_table(remotes, n), "auth"))
            auth, table = _table(config, "auth"), "[auth]"
            if len(shared) > 1 and (auth or os.environ.get(_TOKEN_ENV)):
                raise RemoteError(
                    f"{'[auth]' if auth else _TOKEN_ENV} would sign in to {' and '.join(shared)} alike, and show each "
                    f"the other's token. Give all but one of them a table of its own, as in "
                    f"[sync.remotes.{shared[-1]}.auth]"
                )
        return cls(name, url.rstrip("/"), _push(said.get("push"), where), auth, table)


def _is_address(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False


def _table(config: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = config.get(key)
    return value if isinstance(value, dict) else {}


def _push(said: object, where: str) -> str | tuple[str, ...] | None:
    if said is None:
        return None
    if said == EVERYTHING:
        return EVERYTHING
    if isinstance(said, list) and said and all(isinstance(name, str) and name for name in said):
        return tuple(dict.fromkeys(said))
    raise RemoteError(f'{where} push must be "{EVERYTHING}" or a list of project names, as in ["siftd"]; got {said!r}')


class _Token:
    """The token to show a server: from the environment, from a command or a setting, or from a sign-in."""

    def __init__(self, remote: Remote) -> None:
        self._remote = remote
        self.problem: str | None = None  # why there is none to show

    def now(self, rejected: str | None = None) -> str | None:
        """The token to show; another than the ``rejected`` one, or None. A server without sign-in needs none."""
        auth, self.problem = self._remote.auth, None
        own = self._remote.auth_table != "[auth]"
        try:
            if (env := os.environ.get(_TOKEN_ENV)) and not own:
                token = env
            elif command := auth.get("token_command"):
                token = self._from_command(str(command))
            elif auth.get("issuer"):
                token = current(self._remote.issuer, rejected=rejected)[0].access_token
            else:
                token = _referred(str(auth.get("token") or ""))
        except SignInError as exc:
            self.problem = str(exc)
            return None
        token = token.strip()
        if not token.isascii() or not token.isprintable() or " " in token:
            self.problem = "the token has a space, a line break or a sign in it that no token has"
            return None
        return token if token and token != rejected else None

    def _from_command(self, command: str) -> str:
        try:
            done = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=60, check=False)
        except subprocess.TimeoutExpired as exc:
            raise SignInError(f"{self._remote.auth_table} token_command did not finish") from exc
        if done.returncode:
            raise SignInError(f"{self._remote.auth_table} token_command failed: {done.stderr.strip()[:300]}")
        return done.stdout.strip()


def _referred(ref: str) -> str:
    """The token a setting stands for: ``env:NAME``, ``file:PATH``, or the token itself."""
    kind, _, rest = ref.partition(":")
    if kind == "env":
        if not (value := os.environ.get(rest)):
            raise SignInError(f"the token is to come from the environment, and {rest} is not set")
        return value
    if kind == "file":
        try:
            return Path(rest).expanduser().read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise SignInError(f"cannot read the token from {rest}: {exc.strerror}") from exc
    return ref


def _json_of(answer: httpx.Response) -> Any:
    """What a server answered; None for what is not JSON, the page of a proxy say."""
    try:
        return answer.json()
    except ValueError:
        return None


class HttpSide:
    """The store that a server keeps of whoever is signed in, as one end of an exchange."""

    def __init__(self, remote: Remote, *, client: httpx.Client | None = None) -> None:
        self._remote, self._token = remote, _Token(remote)
        self._client = client if client is not None else httpx.Client(timeout=_TIMEOUT)
        self._shown = self._token.now()
        self._renewing = Lock()

    def __enter__(self) -> HttpSide:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._client.close()

    def _send(self, method: str, path: str, *, shown: str | None, **body: Any) -> httpx.Response:
        """One request, made again when the network or the server fails. A step of an exchange may be made twice."""
        headers = {"Authorization": f"Bearer {shown}"} if shown else {}
        for wait in (*_TRIES, None):
            try:
                answer = self._client.request(method, f"{self._remote.url}/api/v1/sync/{path}", headers=headers, **body)
                if answer.status_code not in _NOT_NOW or wait is None:
                    return answer
            except httpx.TransportError as exc:
                if wait is None:  # its message may quote what was sent
                    raise RemoteError(f"cannot reach {self._remote.name}: {type(exc).__name__}") from exc
            except httpx.InvalidURL as exc:
                raise RemoteError(f"{self._remote.url} is not an address", str(exc)) from exc
            time.sleep(wait or 0)
        raise AssertionError("the last try returns or raises")

    def _renewed(self, shown: str | None) -> str | None:
        """Another token than the one ``shown``, which the server turned down: one for all who were turned down."""
        with self._renewing:
            if shown is not None and self._shown == shown:
                self._shown = self._token.now(rejected=shown)
            return self._shown if self._shown != shown else None

    def _ask(self, method: str, path: str, **body: Any) -> httpx.Response:
        shown = self._shown
        answer = self._send(method, path, shown=shown, **body)
        if answer.status_code == 401 and (renewed := self._renewed(shown)):
            answer = self._send(method, path, shown=renewed, **body)
        if answer.is_success:
            return answer
        told = _json_of(answer)
        if refusal := refusal_from_json(told):
            raise refusal
        why = (told.get("error") or told.get("detail") or "") if isinstance(told, dict) else ""
        if answer.status_code == 401:
            why = self._token.problem or f"it did not take the token ({why})"
            raise RemoteError(f"{self._remote.name} wants a sign-in", why)
        raise RemoteError(f"{self._remote.name} answered with HTTP {answer.status_code}", str(why))

    def check(self) -> None:
        """Refuse, before anything is sent and any token shown, a server that does not speak this exchange."""
        answer = self._send("GET", "status", shown=None)  # nobody has said yet that this is the server
        told = _json_of(answer) if answer.is_success else None
        spoken = told.get("protocol_version") if isinstance(told, dict) else None
        if type(spoken) is not int:
            raise RemoteError(f"no siftd server answers at {self._remote.url} (HTTP {answer.status_code})")
        if spoken == PROTOCOL:
            return
        behind = f"{self._remote.name} runs siftd 0.17 or older: upgrade it first"
        raise RemoteError(behind if spoken < PROTOCOL else f"{self._remote.name} runs a newer siftd: upgrade this one")

    def _told(self, key: str, method: str, path: str, **body: Any) -> Any:
        told = _json_of(self._ask(method, path, **body))
        if not isinstance(told, dict) or key not in told:
            raise RemoteError(f"what answers at {self._remote.url} is not a siftd server")
        return told[key]

    @cached_property
    def device(self) -> str:
        return str(self._told("device", "GET", "devices"))

    def devices(self) -> list[str]:
        return [str(name) for name in self._told("devices", "GET", "devices")]

    def held(self, device: str) -> dict[str, Held]:
        return held_from_json(_json_of(self._ask("GET", f"devices/{quote(device, safe='')}")))

    def parcels(self, device: str, theirs: Mapping[str, Held]) -> Iterator[Parcel]:
        """What the server has of ``device`` and a store that holds ``theirs`` has not. Of a log longer than a parcel it
        sends the beginning, and is asked on from there for as long as ``theirs`` has grown by it."""
        nothing = Held.of(b"")
        here = self.held(device)
        ask = [(log, held) for log, there in here.items() if (held := theirs.get(log, nothing)) != there]
        path = f"devices/{quote(device, safe='')}/lacking"
        while ask:
            batch = ask[:ASKED_AT_ONCE]
            parcel = parcel_from_json(_json_of(self._ask("POST", path, json=held_to_json(dict(batch)))))
            if parcel.tails:
                yield parcel
            # It answers in the order asked: of a log before the last one it answered with, it has nothing to send.
            answered = {tail.log for tail in parcel.tails}
            last = max((i for i, (log, _) in enumerate(batch) if log in answered), default=len(batch) - 1)
            log, asked = batch[last]
            now = theirs.get(log, nothing) if log in answered else asked
            ask = [*([(log, now)] if asked.size < now.size < here[log].size else []), *ask[last + 1 :]]

    def chunks(self, sha256s: Iterable[str]) -> Iterator[tuple[str, bytes]]:
        wanted = list(sha256s)
        with ThreadPoolExecutor(_AT_ONCE) as pool:
            yield from zip(wanted, pool.map(lambda sha: self._ask("GET", f"chunks/{sha}").content, wanted), strict=True)

    def stage(self, chunks: Iterable[tuple[str, bytes]]) -> None:
        with ThreadPoolExecutor(_AT_ONCE) as pool:
            for _ in pool.map(lambda chunk: self._ask("PUT", f"chunks/{chunk[0]}", content=chunk[1]), chunks):
                pass

    def receive(self, device: str, parcel: Parcel) -> tuple[str, ...]:
        path = f"devices/{quote(device, safe='')}"
        return tuple(self._told("lacking", "POST", path, json=parcel_to_json(parcel)))
