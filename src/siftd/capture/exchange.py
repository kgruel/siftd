"""Bringing captures from one store to another: what is missing there, and taking it in. No transport here.

A store is a vault and its annotations. A device writes only its own logs, and a log only grows. So what one store
lacks of a device is the end of some of its logs, and the chunks those ends name. Push and pull are the same
exchange with the sides swapped, and one cut short is finished by the next: nothing remembers how far it got.

The logs of tags and of erasures are about every session, and a server may be sent the lines about some
(:class:`Chosen`). So copies of them differ by more than their length, and are sets of lines: one takes in what it
lacks, in any order, since no reader of these logs goes by the order. ``specs/chosen_push.spock`` has the rules.

Chunks arrive before the logs that name them, in a folder beside the vault, and move in under the lock that keeps
an erasure from sweeping them meanwhile (DESIGN.md of ``rawcask``, "Replication and sync").
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Container, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from typing import Protocol

from rawcask import DEVICE, Address, Vault, VaultError, normalize_device

from siftd.annotations import AnnotationEvent
from siftd.capture.vault import classify_vault_source, sync_lock

if sys.version_info >= (3, 14):
    from compression import zstd
else:
    from backports import zstd

ERASURES, ANNOTATIONS = "erasures.jsonl", "annotations.jsonl"
_ABOUT_ALL = frozenset({ERASURES, ANNOTATIONS})  # the logs that are about every session; the others are one's each
MAX_CHUNK = 1 << 30  # bytes a chunk may unpack to: one line of a log is never split, however long
_PARCEL_LOG_BYTES, _PARCEL_CHUNKS = 8 << 20, 64
_STAGED_FOR = 86400.0  # seconds a chunk waits for its log: an exchange given up must not keep text for good
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_SOURCE_LOG = re.compile(r"sources(/[A-Za-z0-9._~%-]+)+\.jsonl\Z")


class ExchangeError(ValueError):
    """An exchange that cannot go on: what was sent is damaged, or belongs to something else."""


class Unexplained(ExchangeError):
    """A log names a chunk that the sender no longer has, and nothing here says that its text was erased."""


class Diverged(ExchangeError):
    """Two stores hold different histories under one device's name."""


@dataclass(frozen=True)
class Held:
    """What a store has of a log, as far as its last whole line: the size, and the sha256 of its bytes.

    Two copies of a log about every session (``_ABOUT_ALL``) are alike when they hold the same lines.
    """

    size: int
    sha256: str

    @classmethod
    def of(cls, data: bytes, log: str = "") -> Held:
        data = b"".join(sorted(set(_lines(data)))) if log in _ABOUT_ALL else data
        return cls(len(data), hashlib.sha256(data).hexdigest())


_NOTHING = Held.of(b"")


@dataclass(frozen=True)
class Tail:
    """The end of a log, for a store that holds ``after`` of it; of one about every session, lines it may lack."""

    log: str  # ERASURES, ANNOTATIONS, or the path of a manifest in the device's folder
    after: Held
    data: bytes
    #: The chunks it is read with: those it names, and for one that text was erased from, what stands in for it.
    chunks: tuple[str, ...] = ()


@dataclass(frozen=True)
class Parcel:
    """What is sent at once: ends of logs, each with its chunks."""

    tails: tuple[Tail, ...]

    @property
    def chunks(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(sha for tail in self.tails for sha in tail.chunks))


@dataclass(frozen=True)
class Moved:
    """What an exchange did, each log by its device and its name."""

    size: int = 0  # the bytes that went over
    left_out: tuple[tuple[str, str], ...] = ()  # the logs that could not be taken in (see :class:`Unexplained`)
    logs: frozenset[tuple[str, str]] = frozenset()  # the logs that there is more of now

    def __add__(self, other: Moved) -> Moved:
        return Moved(self.size + other.size, self.left_out + other.left_out, self.logs | other.logs)


class Side(Protocol):
    """One end of an exchange: a :class:`Store` here, or a client for one somewhere else."""

    @property
    def device(self) -> str: ...
    def devices(self) -> list[str]: ...
    def held(self, device: str) -> dict[str, Held]: ...
    def parcels(self, device: str, theirs: Mapping[str, Held]) -> Iterator[Parcel]: ...
    def chunks(self, sha256s: Iterable[str]) -> Iterator[tuple[str, bytes]]: ...
    def stage(self, chunks: Iterable[tuple[str, bytes]]) -> None: ...
    def receive(self, device: str, parcel: Parcel) -> tuple[str, ...]: ...


@dataclass(frozen=True)
class Chosen:
    """The sessions a server is meant to hold, where it is not meant to hold them all.

    A session is named by where its log is: the device, and the primary source in the vault. ``captured`` has that
    place for every session this machine can tell it of, chosen or not, by the reference tags name it by.
    """

    logs: Container[tuple[str, str]]
    captured: Mapping[str, tuple[str, str]]


#: Of one log, by its name: whether it goes, or which of its records do.
_Part = Callable[[str], bool | Callable[[dict], bool]]


def _whole_lines(data: bytes) -> bytes:
    return data[: data.rfind(b"\n") + 1]


def _lines(data: bytes) -> list[bytes]:
    return [line + b"\n" for line in data.split(b"\n")[:-1]]


def _records(log: str, data: bytes) -> Iterator[dict]:
    if not data.endswith(b"\n"):
        raise ExchangeError(f"{log}: its last line is cut off")
    for raw in data.split(b"\n")[:-1]:
        try:
            record = json.loads(raw)
        except ValueError:
            record = None
        if not isinstance(record, dict):
            raise ExchangeError(f"{log}: a line is not a JSON object")
        yield record


def _erased(record: dict) -> Address:
    """What a record of an erasure log is about."""
    return Address.parse(record["erase"] if "erase" in record else record["replace"])


def _named_chunks(tail: Tail) -> Iterator[str]:
    """The chunks a session's log names. A log about every session needs none."""
    for record in _records(tail.log, tail.data) if tail.log not in _ABOUT_ALL else ():
        yield from (chunk["sha256"] for chunk in record.get("chunks", ()))


@dataclass(frozen=True)
class Store:
    """The vault and the annotations of one owner on this machine. ``device`` is the name it writes under."""

    vault: Path
    annotations: Path
    device: str

    @property
    def _staging(self) -> Path:
        return self.vault.with_name(f"{self.vault.name}-incoming")

    def _chunk_path(self, sha256: str) -> Path:
        if not _SHA256.match(sha256):
            raise ExchangeError(f"not a sha256: {sha256!r:.80}")
        return self.vault / "chunks" / sha256[:2] / f"{sha256}.zst"

    def _annotation_log(self, device: str) -> Path:
        """``device``'s annotations: they go by the machine's name as it is spelled, the vault by its plain form."""
        spelled = [p for p in sorted(self.annotations.glob("*.jsonl")) if normalize_device(p.stem) == device]
        if len(spelled) > 1:
            raise ExchangeError(f"{spelled[0]} and {spelled[1]} are both the annotations of {device}: merge them")
        return spelled[0] if spelled else self.annotations / f"{device}.jsonl"

    def _path(self, device: str, log: str) -> Path:
        if not DEVICE.fullmatch(device):
            raise ExchangeError(f"not a device name: {device!r:.80}")
        if log == ANNOTATIONS:
            return self._annotation_log(device)
        if log != ERASURES and (not _SOURCE_LOG.match(log) or {".", ".."} & set(log.split("/"))):
            raise ExchangeError(f"not a log of a device: {log!r:.120}")
        return self.vault / "devices" / device / log

    def _log_names(self, device: str) -> list[str]:
        """Every log ``device`` may have here, in the order to send them: what an erasure did away with, a manifest
        names in vain."""
        folder = self.vault / "devices" / device
        manifests = sorted(str(p.relative_to(folder)) for p in folder.glob("sources/**/*.jsonl"))
        return [ERASURES, *manifests, ANNOTATIONS]

    def _logs(
        self, device: str, names: Iterable[str] | None = None, part: _Part = lambda log: True
    ) -> dict[str, bytes]:
        logs = {}
        for log in names if names is not None else self._log_names(device):
            if (goes := part(log)) and (path := self._path(device, log)).is_file():
                data = _whole_lines(path.read_bytes())
                if callable(goes):
                    data = b"".join(line for line, record in zip(_lines(data), _records(log, data)) if goes(record))
                if data:
                    logs[log] = data
        return logs

    def devices(self) -> list[str]:
        """The devices this store holds something of."""
        captured = {p.name for p in self.vault.glob("devices/*") if DEVICE.fullmatch(p.name)}
        return sorted(captured | {normalize_device(p.stem) for p in self.annotations.glob("*.jsonl")})

    def erased_by(self) -> list[str]:
        """The devices whose erasures this store holds."""
        return sorted(
            p.parent.name for p in self.vault.glob(f"devices/*/{ERASURES}") if DEVICE.fullmatch(p.parent.name)
        )

    def held(self, device: str) -> dict[str, Held]:
        return {log: Held.of(data, log) for log, data in self._logs(device).items()}

    def parcels(
        self,
        device: str,
        theirs: Mapping[str, Held],
        names: Iterable[str] | None = None,
        part: _Part = lambda log: True,
    ) -> Iterator[Parcel]:
        """What a store that holds ``theirs`` of ``device`` lacks: of every log or of those in ``names``, and of these
        the ``part`` that is for it to have.

        Of a session's log it has more of, there is nothing to send. Of a log about every session it gets the lines
        after those it holds, or all of them when it holds others. No chunk that a parcel offers is swept from this
        vault before the next parcel is asked for.
        """
        tails = []
        for log, data in self._logs(device, names, part).items():
            after = theirs.get(log, _NOTHING)
            if log in _ABOUT_ALL:
                if Held.of(data, log) != after:
                    known = after.size if Held.of(data[: after.size], log) == after else 0
                    tails.append(Tail(log, _NOTHING, data[known:]))
            elif len(data) >= after.size:
                if Held.of(data[: after.size]) != after:
                    raise Diverged(f"{device}: {log} says something else there than here")
                if len(data) > after.size:
                    tails.append(Tail(log, after, data[after.size :]))
        batch: list[Tail] = []
        named: set[str] = set()
        for i, tail in enumerate(tails):
            batch.append(tail)
            named.update(_named_chunks(tail))
            size = sum(len(t.data) for t in batch)
            if i + 1 == len(tails) or size >= _PARCEL_LOG_BYTES or len(named) >= _PARCEL_CHUNKS:
                with sync_lock(self.vault) if named else contextlib.nullcontext():
                    stand_ins = self._stand_ins(device) if not all(map(self._has, named)) else {}
                    yield Parcel(tuple(replace(t, chunks=tuple(self._read_with(t, stand_ins))) for t in batch))
                batch, named = [], set()

    def _has(self, sha256: str) -> bool:
        return self._chunk_path(sha256).is_file()

    def _stand_ins(self, device: str) -> dict[tuple[str, str], list[str]]:
        """What erasures put in the place of a chunk of ``device``'s, by the manifest and the chunk it names."""
        found: dict[tuple[str, str], list[str]] = {}
        for by in self.erased_by():
            path = self.vault / "devices" / by / ERASURES
            for record in _records(ERASURES, _whole_lines(path.read_bytes())):
                if "replace" in record and (at := _erased(record)).device == device:
                    key = (f"sources/{at.source}.jsonl", record["original"])
                    found.setdefault(key, []).append(record["replacement"])
        return found

    def _read_with(self, tail: Tail, stand_ins: Mapping[tuple[str, str], list[str]]) -> Iterator[str]:
        for sha in dict.fromkeys(_named_chunks(tail)):
            yield from [sha] if self._has(sha) else filter(self._has, stand_ins.get((tail.log, sha), ()))

    def chunks(self, sha256s: Iterable[str]) -> Iterator[tuple[str, bytes]]:
        """Chunks as they are kept, packed. Raises :class:`ExchangeError` for one that is no longer here."""
        for sha in sha256s:
            try:
                yield sha, self._chunk_path(sha).read_bytes()
            except FileNotFoundError as exc:
                raise ExchangeError(f"chunk {sha} was swept while it was asked for: exchange again") from exc

    def stage(self, chunks: Iterable[tuple[str, bytes]]) -> None:
        """Keep chunks beside the vault until their logs arrive, each if it is what its name says."""
        for sha, packed in chunks:
            self._chunk_path(sha)
            if not _is_chunk(sha, packed):
                raise ExchangeError(f"chunk {sha} arrived damaged")
            self._staging.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, name = tempfile.mkstemp(dir=self._staging, prefix=".tmp-")
            with os.fdopen(fd, "wb") as fh:
                fh.write(packed)
            os.replace(name, self._staging / f"{sha}.zst")
        self._drop_forgotten()

    def _drop_forgotten(self) -> None:
        for path in self._staging.glob("*"):
            with contextlib.suppress(FileNotFoundError):
                if path.stat().st_mtime < time.time() - _STAGED_FOR:
                    path.unlink()

    def receive(self, device: str, parcel: Parcel) -> tuple[str, ...]:
        """Take ``parcel`` in, or name the chunks to :meth:`stage` first and take in nothing.

        Taking the same parcel in twice is taking it in once. Raises :class:`Unexplained` for a log that could not be
        read here: the erasure that did away with its text has to come first.
        """
        paths = [(tail, self._path(device, tail.log)) for tail in parcel.tails]
        self._check(device, parcel)
        vault = Vault(self.vault, self.device)
        with sync_lock(self.vault):
            absent = [sha for sha in parcel.chunks if not self._has(sha)]
            if lacking := tuple(sha for sha in absent if not (self._staging / f"{sha}.zst").is_file()):
                return lacking
            for sha in absent:
                self._chunk_path(sha).parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.replace(self._staging / f"{sha}.zst", self._chunk_path(sha))
                except FileNotFoundError:
                    if not self._has(sha):  # else another exchange has just moved it in
                        raise
            os.sync()  # a log must not outlive, in a power cut, the chunks it names
            unread = self._unreadable(device, parcel)
            for tail, path in paths if not unread else ():
                _append(tail, path)
            os.sync()  # once: each by itself would wait for the disk as long as all of them
        if unread:
            vault.settle(gc=True)  # nothing names the chunks that just came in
            raise Unexplained(f"{device}: {unread} names text that is nowhere to be had")
        if any(self.vault.glob(f"devices/*/{ERASURES}")):
            vault.settle()  # an erasure may have come, or text that was erased here before
        if self._staging.is_dir():
            self._drop_forgotten()
        return ()

    def _check(self, device: str, parcel: Parcel) -> None:
        """Refuse what the readers of a vault would trip over, before any of it is in this one."""
        with tempfile.TemporaryDirectory(prefix="siftd-parcel-") as tmp:
            scratch, sources = Vault(tmp, "check"), 0
            for tail in parcel.tails:
                records = list(_records(tail.log, tail.data))
                try:
                    if tail.log == ANNOTATIONS:
                        for record in records:
                            AnnotationEvent.from_dict(record)
                    elif tail.log == ERASURES:
                        for record in records:
                            _erased(record)
                    else:
                        sources += 1
                        copy = Path(tmp) / "devices" / device / tail.log
                        copy.parent.mkdir(parents=True, exist_ok=True)
                        copy.write_bytes(tail.data)
                except (KeyError, TypeError, ValueError, VaultError) as exc:
                    raise ExchangeError(f"{tail.log}: a record is not one siftd writes") from exc
            try:
                read = [scratch.generation(at) for at in scratch.sources()]
            except VaultError as exc:
                raise ExchangeError(f"{device}: a manifest is not one siftd writes ({exc.code})") from exc
            if len(read) != sources:
                raise ExchangeError(f"{device}: a manifest is not named as siftd names them")

    def _unreadable(self, device: str, parcel: Parcel) -> str | None:
        """The first log in ``parcel`` that would lack a chunk here, by reading it as it would stand."""
        doubtful = [t for t in parcel.tails if not all(map(self._has, _named_chunks(t)))]
        if not doubtful:
            return None
        with tempfile.TemporaryDirectory(prefix="siftd-parcel-") as tmp:
            trial = Vault(tmp, "check")
            (trial.root / "chunks").symlink_to((self.vault / "chunks").resolve())
            for log in self.vault.glob(f"devices/*/{ERASURES}"):
                (trial.root / "devices" / log.parent.name).mkdir(parents=True)
                (trial.root / "devices" / log.parent.name / ERASURES).write_bytes(log.read_bytes())
            for tail in (t for t in parcel.tails if t.log == ERASURES):
                _append(tail, trial.root / "devices" / device / ERASURES)
            for tail in doubtful:
                path, now = trial.root / "devices" / device / tail.log, self._path(device, tail.log)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(
                    (_whole_lines(now.read_bytes()) if now.is_file() else b"")[: tail.after.size] + tail.data
                )
                (at,) = trial.sources(device=device)
                try:
                    for number in range(1, (trial.generation(at).address.generation or 0) + 1):
                        gen = trial.generation(Address(device, at.source, number))
                        for _ in trial.lines(gen.address) if gen.shape == "lines" else ():
                            pass
                        if gen.shape == "blob" and not gen.erased:
                            trial.read(gen.address)
                except VaultError as exc:
                    if exc.code != "chunk-missing":
                        raise
                    return tail.log
                path.unlink()
        return None


def _is_chunk(sha256: str, packed: bytes) -> bool:
    """Whether ``packed`` unpacks to what ``sha256`` names. A piece at a time: how much it unpacks to, only it says."""
    unpacker, digest, size = zstd.ZstdDecompressor(), hashlib.sha256(), 0
    try:
        while not unpacker.eof and size <= MAX_CHUNK:
            piece = unpacker.decompress(packed, 1 << 20)
            if not piece and not unpacker.eof and unpacker.needs_input:
                return False
            packed = b""
            digest.update(piece)
            size += len(piece)
    except zstd.ZstdError:
        return False
    return unpacker.eof and not unpacker.unused_data and size <= MAX_CHUNK and digest.hexdigest() == sha256


def _append(tail: Tail, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        data = fh.read()
        whole = _whole_lines(data)
        if tail.log in _ABOUT_ALL:
            held = set(_lines(whole))
            new = b"".join(line for line in dict.fromkeys(_lines(tail.data)) if line not in held)
        elif Held.of(whole[: tail.after.size]) != tail.after or not tail.data.startswith(whole[tail.after.size :]):
            raise Diverged(f"{tail.log} has changed since it was compared")
        else:
            new = tail.data[len(whole) - tail.after.size :]
        fh.truncate(len(whole))
        fh.write(new)


def _deliver(device: str, parcel: Parcel, of: Side, to: Side) -> Moved:
    """Hand ``parcel`` over, chunks first. If a log in it cannot be taken in, the others still are."""
    sent = sum(len(tail.data) for tail in parcel.tails)
    staged: set[str] = set()
    try:
        while lacking := to.receive(device, parcel):
            if staged >= set(lacking):
                raise ExchangeError(f"{device}: {len(lacking)} chunks were sent and are still not there")
            for sha, packed in (batch := list(of.chunks(lacking))):
                staged.add(sha)
                sent += len(packed)
            to.stage(batch)
    except Unexplained:
        if len(parcel.tails) == 1:
            return Moved(left_out=((device, parcel.tails[0].log),))
        return sum((_deliver(device, Parcel((tail,)), of, to) for tail in parcel.tails), Moved())
    return Moved(sent, logs=frozenset((device, tail.log) for tail in parcel.tails))


def push(ours: Store, theirs: Side, chosen: Chosen | None = None) -> Moved:
    """Send what ``theirs`` lacks of this machine's own captures and tags, all of them or the ``chosen`` ones, and of
    every erasure that this machine knows of (:func:`offered`)."""
    return sum((_deliver(device, p, ours, theirs) for device, p in offered(ours, theirs, chosen)), Moved())


def offered(ours: Store, theirs: Side, chosen: Chosen | None = None) -> Iterator[tuple[str, Parcel]]:
    """What a :func:`push` sends, by the device whose logs they are.

    What is said about a session goes where its log goes, and where it already is: a server hears of an erasure when
    no index knows the session any more, and never hears of a session it is not meant to hold.

    Raises :class:`Diverged` when the other side holds more of a session's log than this machine does: then the two
    are not one history, or this one has lost part of it.
    """
    if normalize_device(ours.device) == normalize_device(theirs.device):
        raise ExchangeError(f"the other side writes under the name {ours.device} too: give this machine another")
    held = cache(theirs.held)
    here, there = ours.held(ours.device), held(ours.device)
    if ahead := [log for log in there if log not in _ABOUT_ALL and there[log].size > here.get(log, _NOTHING).size]:
        raise Diverged(f"the other side holds more of {ours.device} than this machine does ({len(ahead)} logs)")

    def goes(device: str, source: str) -> bool:
        layout = classify_vault_source(source)
        return chosen is None or (device, layout.parent_source if layout else source) in chosen.logs

    def is_there(device: str, source: str) -> bool:
        return device == ours.device and goes(device, source) or f"sources/{source}.jsonl" in held(device)

    def erasure(record: dict) -> bool:
        at = _erased(record)
        return is_there(at.device, at.source)

    def tag(record: dict) -> bool:
        at = chosen.captured.get(record["target"]) if chosen is not None else None
        return at is not None and (goes(*at) or is_there(*at))

    def of_ours(log: str) -> bool | Callable[[dict], bool]:
        if log in _ABOUT_ALL:
            return chosen is None or (erasure if log == ERASURES else tag)
        return goes(ours.device, log.removeprefix("sources/").removesuffix(".jsonl"))

    # The erasures of others come first: this machine may have no more of a log than they left of it.
    for device in [d for d in ours.erased_by() if d not in (ours.device, theirs.device)]:
        yield from ((device, parcel) for parcel in ours.parcels(device, held(device), [ERASURES], of_ours))
    yield from ((ours.device, parcel) for parcel in ours.parcels(ours.device, there, part=of_ours))


def pull(ours: Side, theirs: Side) -> Moved:
    """Take in what ``theirs`` holds and this machine does not, of every device.

    A log may name a chunk that another device's erasure did away with, and is left out until that erasure is here.
    The first round brings every erasure, so the second brings those logs.
    """
    moved = Moved()
    for _ in range(2):
        moved = replace(moved, left_out=())
        for device in theirs.devices():
            for parcel in theirs.parcels(device, ours.held(device)):
                moved += _deliver(device, parcel, theirs, ours)
        if not moved.left_out:
            break
    return moved
