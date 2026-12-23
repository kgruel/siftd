"""A siftd server at the other end of a push or a pull: its settings, the token to show it, and its store over HTTP.

A server is ``[sync.remotes.<name>]`` in config.toml: ``path`` is its address, ``push`` says what it is sent.
"""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cached_property
from itertools import islice
from pathlib import Path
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
_ASK = 256  # logs asked about at a time
_TRIES = (1.0, 4.0)  # seconds to wait before trying again: every step may be made twice
_TIMEOUT = httpx.Timeout(300.0, connect=15.0)


class RemoteError(Exception):
    """Why a server cannot be pushed to or pulled from, in words for the person who has to act on it."""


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
        own = "" if self.auth_table == "[auth]" else f" {self.name}"
        return Issuer.of(self.auth, self.auth_table, login=f"siftd auth login{own}")

    @classmethod
    def configured(cls, name: str, config_path: Path | None = None) -> Remote:
        config = load_config(config_path)
        remotes = _table(_table(config, "sync"), "remotes")
        if name not in remotes:
            known = f"; there is {', '.join(sorted(remotes))}" if remotes else ""
            raise RemoteError(f"no server is called {name!r}: add [sync.remotes.{name}] to config.toml{known}")
        said, where = _table(remotes, name), f"[sync.remotes.{name}]"
        url = str(said.get("path") or "")
        if said.get("host") or urlsplit(url).scheme not in ("http", "https"):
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
            if auth and len(shared) > 1:
                raise RemoteError(
                    f"[auth] would sign in to {' and '.join(shared)} alike, and show each the other's token. Give all "
                    f"but one of them a table of its own, as in [sync.remotes.{shared[-1]}.auth]"
                )
        return cls(name, url.rstrip("/"), _push(said.get("push"), where), auth, table)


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
            if (env := os.environ.get("SIFTD_SERVE_TOKEN")) and not own:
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


class HttpSide:
    """The store that a server keeps of whoever is signed in, as one end of an exchange."""

    def __init__(self, remote: Remote, *, client: httpx.Client | None = None) -> None:
        self._remote, self._token = remote, _Token(remote)
        self._client = client if client is not None else httpx.Client(timeout=_TIMEOUT)
        self._shown = self._token.now()

    def __enter__(self) -> HttpSide:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._client.close()

    def _send(self, method: str, path: str, **body: Any) -> httpx.Response:
        """One request, made again when the network fails. A step of an exchange may be made twice."""
        for wait in (*_TRIES, None):
            headers = {"Authorization": f"Bearer {self._shown}"} if self._shown else {}
            try:
                return self._client.request(method, f"{self._remote.url}/api/v1/sync/{path}", headers=headers, **body)
            except httpx.TransportError as exc:
                if wait is None:
                    raise RemoteError(f"cannot reach {self._remote.name}: {type(exc).__name__}: {exc}") from exc
                time.sleep(wait)
            except httpx.InvalidURL as exc:
                raise RemoteError(f"{self._remote.url} is not an address: {exc}") from exc
        raise AssertionError("the last try returns or raises")

    def _ask(self, method: str, path: str, **body: Any) -> httpx.Response:
        shown = self._shown
        answer = self._send(method, path, **body)
        if answer.status_code == 401 and (renewed := self._token.now(rejected=shown)):
            self._shown = renewed
            answer = self._send(method, path, **body)
        if answer.is_success:
            return answer
        try:
            told = answer.json()
        except ValueError:
            told = {}
        if refusal := refusal_from_json(told):
            raise refusal
        why = (told.get("error") or told.get("detail") or "") if isinstance(told, dict) else ""
        if answer.status_code == 401:
            why = self._token.problem or f"it did not take the token ({why})"
            raise RemoteError(f"{self._remote.name} wants a sign-in: {why}")
        raise RemoteError(f"{self._remote.name} answered with HTTP {answer.status_code}{f': {why}' if why else ''}")

    def check(self) -> None:
        """Refuse, before anything is sent, a server that does not speak this exchange."""
        answer = self._send("GET", "status")
        try:
            told = answer.json() if answer.is_success else {}
            spoken = told.get("protocol_version") if isinstance(told, dict) else None
        except ValueError:
            spoken = None
        if spoken == PROTOCOL:
            return
        if not isinstance(spoken, int):
            raise RemoteError(f"no siftd server answers at {self._remote.url} (HTTP {answer.status_code})")
        behind = f"{self._remote.name} runs siftd 0.17 or older: upgrade it first"
        raise RemoteError(behind if spoken < PROTOCOL else f"{self._remote.name} runs a newer siftd: upgrade this one")

    @cached_property
    def device(self) -> str:
        return str(self._ask("GET", "devices").json()["device"])

    def devices(self) -> list[str]:
        return list(self._ask("GET", "devices").json()["devices"])

    def held(self, device: str) -> dict[str, Held]:
        return held_from_json(self._ask("GET", f"devices/{quote(device, safe='')}").json())

    def parcels(self, device: str, theirs: Mapping[str, Held]) -> Iterator[Parcel]:
        """What the server has of ``device`` and a store that holds ``theirs`` has not. Each log is asked for once."""
        nothing = Held.of(b"")
        ask = {log: theirs.get(log, nothing) for log, there in self.held(device).items() if theirs.get(log) != there}
        while ask:
            batch = dict(islice(ask.items(), _ASK))
            path = f"devices/{quote(device, safe='')}/lacking"
            parcel = parcel_from_json(self._ask("POST", path, json=held_to_json(batch)).json())
            if parcel.tails:
                yield parcel
            for log in [tail.log for tail in parcel.tails] or batch:
                ask.pop(log, None)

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
        return tuple(self._ask("POST", path, json=parcel_to_json(parcel)).json()["lacking"])
