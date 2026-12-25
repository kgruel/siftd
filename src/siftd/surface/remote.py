"""A siftd server at the other end of a push or a pull: its settings, the token to show it, and its store over HTTP.

A server is ``[sync.remotes.<name>]`` in config.toml: ``path`` is its address, ``push`` says what it is sent.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import tomllib
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cached_property
from itertools import islice
from pathlib import Path
from threading import Lock
from typing import Any, NamedTuple
from urllib.parse import quote

import httpx
from rawcask import TARGET

from siftd.capture.exchange import ANNOTATIONS, ERASURES, MAX_ABOUT_ALL, Held, Parcel, TooLarge
from siftd.capture.vault import in_bytes
from siftd.capture.wire import (
    MAX_HELD,
    MAX_PACKED,
    MAX_PARCEL,
    MAX_WORDS,
    PROTOCOL,
    held_from_json,
    held_to_json,
    parcel_from_json,
    parcel_to_json,
    refusal_from_json,
)
from siftd.config import load_config
from siftd.keys import EVERYTHING, as_address, names_or
from siftd.surface.credentials import Issuer, SignInError, current

_AT_ONCE = 8  # chunks on their way at a time: one after the other, a first push waits for the network all day
ASKED_AT_ONCE = 256  # logs in one question
#: Characters in the texts of an answer, for each beside them. What is held of 100,000 conversations has 23, and that is
#: the least of all long answers: a parcel of the shortest logs has 12, and is not as long as what any may have besides.
TEXT_FOR_ONE = 16
_NOTHING = Held.of(b"")
_TRIES = (1.0, 4.0)  # seconds to wait before trying again: every step may be made twice
_NOT_NOW = frozenset({502, 503, 504})  # what a proxy says for a server that is starting again, and a busy one itself
_TOKEN_ENV = "SIFTD_SERVE_TOKEN"
_TIMEOUT = httpx.Timeout(300.0, connect=15.0)
_TEXTS = re.compile(rb'"(?:[^"\\]++|\\.)*+"?', re.DOTALL)  # the strings in JSON; the last may have no end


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
        try:
            if said.get("host"):
                raise ValueError
            url = as_address(said.get("path"))
        except ValueError:
            raise RemoteError(
                f'{where} must say path = "https://...", the address of a siftd server: siftd no longer goes over '
                "SSH or to a file"
            ) from None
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


def _table(config: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = config.get(key)
    return value if isinstance(value, dict) else {}


def _push(said: object, where: str) -> str | tuple[str, ...] | None:
    if said is None:
        return None
    try:
        projects = names_or(EVERYTHING, said)
    except ValueError as exc:
        raise RemoteError(f"{where} push says what a server is sent, and {exc}") from None
    return EVERYTHING if projects is None else tuple(dict.fromkeys(projects))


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


class _Endless(RemoteError):
    """An answer that goes on where none of a siftd server does."""


class _Answer(NamedTuple):
    status: int
    body: bytes

    def told(self) -> Any:
        """What a server answered; None for what is not JSON, the page of a proxy say."""
        try:
            return json.loads(self.body) if _is_text(self.body) else None
        except (ValueError, RecursionError):
            return None


def _is_text(body: bytes) -> bool:
    """Whether JSON is mostly text, names and hashes and lines of a log, as all that siftd says is. Any other may take
    thirty times its size in memory: ``[],`` takes 80 bytes."""
    most = (1 << 16) + len(body) // TEXT_FOR_ONE
    texts = islice(_TEXTS.finditer(body), most // 2)  # with more of them, their quotes are too many already
    return len(body) - sum(len(text[0]) - 2 for text in texts) <= most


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

    def _send(self, method: str, path: str, *, shown: str | None, at_most: int, **body: Any) -> _Answer:
        """One request, made again when the network or the server fails. A step of an exchange may be made twice."""
        headers = {"Accept-Encoding": "gzip"} | ({"Authorization": f"Bearer {shown}"} if shown else {})
        url = f"{self._remote.url}/api/v1/sync/{path}"
        for wait in (*_TRIES, None):
            try:
                with self._client.stream(method, url, headers=headers, **body) as answering:
                    answer = _Answer(answering.status_code, self._read(answering, at_most))
                if answer.status not in _NOT_NOW or wait is None:
                    return answer
            except httpx.TransportError as exc:
                if wait is None:  # its message may quote what was sent
                    raise RemoteError(f"cannot reach {self._remote.name}: {type(exc).__name__}") from exc
            except httpx.DecodingError as exc:
                raise RemoteError(f"what {self._remote.name} answered cannot be unpacked") from exc
            except httpx.InvalidURL as exc:
                raise RemoteError(f"{self._remote.url} is not an address", str(exc)) from exc
            time.sleep(wait or 0)
        raise AssertionError("the last try returns or raises")

    def _read(self, answering: httpx.Response, at_most: int) -> bytes:
        """What comes in, unpacked, and no further than ``at_most``: no server is trusted with this machine's memory. A
        piece of gzip, as it arrives, unpacks to 64 MB at most. What packs tighter may be of any size."""
        if (packed := answering.headers.get("Content-Encoding", "identity")) not in ("identity", "gzip"):
            raise RemoteError(f"{self._remote.name} answered packed as {packed[:40]!r}, which siftd did not ask for")
        body = bytearray()
        for piece in answering.iter_bytes():
            body += piece
            if len(body) > at_most:
                raise _Endless(
                    f"{self._remote.name} answered with more than {in_bytes(at_most)}, as no siftd server does"
                )
        return bytes(body)

    def _renewed(self, shown: str | None) -> str | None:
        """Another token than the one ``shown``, which the server turned down: one for all who were turned down."""
        with self._renewing:
            if shown is not None and self._shown == shown:
                self._shown = self._token.now(rejected=shown)
            return self._shown if self._shown != shown else None

    def _ask(self, method: str, path: str, *, at_most: int = MAX_WORDS, **body: Any) -> _Answer:
        shown = self._shown
        answer = self._send(method, path, shown=shown, at_most=at_most, **body)
        if answer.status == 401 and (renewed := self._renewed(shown)):
            answer = self._send(method, path, shown=renewed, at_most=at_most, **body)
        if httpx.codes.is_success(answer.status):
            return answer
        told = answer.told()
        if refusal := refusal_from_json(told):
            raise refusal
        why = (told.get("error") or told.get("detail") or "") if isinstance(told, dict) else ""
        if answer.status == 401:
            why = self._token.problem or f"it did not take the token ({why})"
            raise RemoteError(f"{self._remote.name} wants a sign-in", why)
        raise RemoteError(f"{self._remote.name} answered with HTTP {answer.status}", str(why))

    def check(self) -> None:
        """Refuse, before anything is sent and any token shown, a server that does not speak this exchange."""
        # No token: nobody has said yet that this is the server.
        answer = self._send("GET", "status", shown=None, at_most=MAX_WORDS)
        told = answer.told() if httpx.codes.is_success(answer.status) else None
        spoken = told.get("protocol_version") if isinstance(told, dict) else None
        if type(spoken) is not int:
            raise RemoteError(f"no siftd server answers at {self._remote.url} (HTTP {answer.status})")
        if spoken == PROTOCOL:
            return
        behind = f"{self._remote.name} runs siftd 0.17 or older: upgrade it first"
        raise RemoteError(behind if spoken < PROTOCOL else f"{self._remote.name} runs a newer siftd: upgrade this one")

    def _told(self, key: str, method: str, path: str, **body: Any) -> Any:
        told = self._ask(method, path, **body).told()
        if not isinstance(told, dict) or key not in told:
            raise RemoteError(f"what answers at {self._remote.url} is not a siftd server")
        return told[key]

    @cached_property
    def device(self) -> str:
        return str(self._told("device", "GET", "devices"))

    def devices(self) -> list[str]:
        return [str(name) for name in self._told("devices", "GET", "devices")]

    def held(self, device: str) -> dict[str, Held]:
        return held_from_json(self._ask("GET", f"devices/{quote(device, safe='')}", at_most=MAX_HELD).told())

    def parcels(self, device: str, theirs: Mapping[str, Held]) -> Iterator[Parcel]:
        """What the server has of ``device`` and a store that holds ``theirs`` has not. Of a log longer than a parcel it
        sends the beginning, and is asked on from there for as long as ``theirs`` has grown by it. Erasures first."""
        here = self.held(device)
        ask = [(log, held) for log, there in here.items() if (held := theirs.get(log, _NOTHING)) != there]
        if (erased := dict(ask).get(ERASURES)) is not None:
            yield from self._about_every_session(device, ERASURES, erased, theirs)
        tagged = dict(ask).get(ANNOTATIONS)
        ask = [(log, held) for log, held in ask if log not in (ERASURES, ANNOTATIONS)]
        while ask:
            batch = dict(ask[:ASKED_AT_ONCE])
            parcel = self._lacking(device, batch)
            answered = {tail.log for tail in parcel.tails}
            if parcel.tails:
                yield parcel
            # It answers in the order asked: of a log before the last one it answered with, it has nothing to send.
            last = max((i for i, log in enumerate(batch) if log in answered), default=len(batch) - 1)
            log, asked = ask[last]
            now = theirs.get(log, _NOTHING) if log in answered else asked
            ask = [*([(log, now)] if asked.size < now.size < here[log].size else []), *ask[last + 1 :]]
        if tagged is not None:
            yield from self._about_every_session(device, ANNOTATIONS, tagged, theirs)

    def _about_every_session(self, device: str, log: str, held: Held, theirs: Mapping[str, Held]) -> Iterator[Parcel]:
        """What the server has of such a log and ``theirs`` has not, a parcel at a time. It goes on after what is
        ``held`` where the server's begins with the same lines. Otherwise it sends its own from the first line, and is
        asked on by what it has sent so far, for how ``theirs`` has grown by that says nothing then."""
        sent, size = None, 0
        while (parcel := self._lacking(device, {log: held})).tails:
            yield parcel
            if sent is None and parcel.tails[0].after == _NOTHING:
                sent = hashlib.sha256()
            if sent is None:
                now = theirs.get(log, _NOTHING)
            else:
                for tail in parcel.tails:
                    sent.update(tail.data)
                    size += len(tail.data)
                now = Held(size, sent.hexdigest())
            if now == held or now.size > MAX_ABOUT_ALL:  # more than that no store takes in
                break
            held = now

    def _lacking(self, device: str, theirs: Mapping[str, Held]) -> Parcel:
        """One question: of the logs in ``theirs``, what the server has besides."""
        path = f"devices/{quote(device, safe='')}/lacking"
        parcel = parcel_from_json(self._ask("POST", path, at_most=MAX_PARCEL, json=held_to_json(theirs)).told())
        if not {tail.log for tail in parcel.tails} <= theirs.keys():
            raise RemoteError(f"{self._remote.name} answered with logs that it was not asked for")
        return parcel

    def chunks(self, sha256s: Iterable[str]) -> Iterator[tuple[str, bytes]]:
        """Several at a time, for nearly all are small. One that is not is given up, and asked for again when it is its
        turn: together they may be more than fits in memory. Raises :class:`TooLarge` for one that siftd does not read.
        """
        wanted = list(sha256s)
        with ThreadPoolExecutor(_AT_ONCE) as pool:
            for sha, packed in zip(wanted, pool.map(lambda sha: self._chunk(sha, TARGET), wanted), strict=True):
                if packed is None and (packed := self._chunk(sha, MAX_PACKED)) is None:
                    raise TooLarge(f"chunk {sha} has more than {in_bytes(MAX_PACKED)}")
                yield sha, packed

    def _chunk(self, sha256: str, at_most: int) -> bytes | None:
        """A chunk as it is kept; None for a larger one."""
        try:
            return self._ask("GET", f"chunks/{sha256}", at_most=at_most).body
        except _Endless:
            return None

    def stage(self, chunks: Iterable[tuple[str, bytes]]) -> None:
        with ThreadPoolExecutor(_AT_ONCE) as pool:
            for _ in pool.map(lambda chunk: self._ask("PUT", f"chunks/{chunk[0]}", content=chunk[1]), chunks):
                pass

    def receive(self, device: str, parcel: Parcel) -> tuple[str, ...]:
        path = f"devices/{quote(device, safe='')}"
        lacking = self._told("lacking", "POST", path, at_most=MAX_PARCEL, json=parcel_to_json(parcel))
        named = isinstance(lacking, list) and all(isinstance(sha, str) for sha in lacking)
        if not named or Counter(lacking) - Counter(parcel.chunks):
            raise RemoteError(f"{self._remote.name} asked for text that it was not offered")
        return tuple(lacking)
