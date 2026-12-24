"""Bringing captures from one store to another: what is missing there, and taking it in. No transport here.

A store is a vault and its annotations. A device writes only its own logs, and a log only grows. So what one store
lacks of a device is the end of some of its logs, and the chunks those ends name. Push and pull are the same
exchange with the sides swapped, and one cut short is finished by the next: nothing remembers how far it got.

The logs of tags and of erasures are about every session, and a server may be sent the lines about some
(:class:`Chosen`). So copies of them differ by more than their length, and are sets of lines: one takes in what it
lacks, in any order, since no reader of these logs goes by the order. ``specs/chosen_push.spock`` has the rules, and
``specs/said_projects.spock`` those for what is said of projects.

Which project a conversation is in decides what such a server is sent, so it has no say in that: what it says of
projects is not taken in, and its logs are noted as :func:`received_logs` before they are.

Chunks arrive before the logs that name them, in a folder beside the vault, and move in under the lock that keeps
an erasure from sweeping them meanwhile (DESIGN.md of ``rawcask``, "Replication and sync").

A log costs whoever reads it what it says it holds, and whoever sends it only what it names: one chunk may be named a
thousand times, and one of a few kB may unpack to 256 MB. So what a log says is held against the chunks themselves,
and weighed, before anything is taken in (:meth:`Store.receive`).
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import itertools
import json
import math
import os
import re
import sys
import tempfile
import time
from bisect import bisect_right
from collections.abc import Callable, Container, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import cache, lru_cache
from pathlib import Path
from typing import BinaryIO, NamedTuple, Protocol

from rawcask import DEVICE, TARGET, Address, Chunk, Reader, Vault, VaultError, normalize_device
from rawcask.address import disk_name, source_name

from siftd.annotations import AnnotationEvent, of_another_kind
from siftd.capture.vault import classify_vault_source, in_bytes, sync_lock, too_large
from siftd.ids import parse_target

if sys.version_info >= (3, 14):
    from compression import zstd
else:
    from backports import zstd

ERASURES, ANNOTATIONS = "erasures.jsonl", "annotations.jsonl"
RECEIVED = "received.jsonl"  # beside a device's erasures, and told to nobody
_ABOUT_ALL = frozenset({ERASURES, ANNOTATIONS})  # the logs that are about every session; the others are one's each
MAX_CHUNK = 1 << 28  # bytes a chunk may unpack to: one line of a log is never split, and it may hold pictures
PARCEL_LOG_BYTES, _PARCEL_CHUNKS = 4 << 20, 64  # what is sent at once, or one line of a log
# How much text may come of the bytes that are kept of it: so many times as much, and as much as one chunk may hold
# besides. Every line of a real log has an id and a time of its own, and packs to a fiftieth at the very best. What
# says more is one text, named or packed over and over, and costs its sender nothing.
UNPACKS_TO, BESIDES = 100, MAX_CHUNK
LINE_COSTS = 1 << 10  # what a line costs to read besides its bytes, in bytes: a million empty ones take 500 MB
# The most a log of tags or of erasures holds, about 250,000 lines: every reader reads all of it, each time.
_MAX_ABOUT_ALL = 1 << 26
_STAGED_FOR = 3600.0  # seconds a chunk waits for its log: an exchange given up must not keep text for good
_STAGED_AGAIN = 3  # times that chunks are sent for one parcel: an erasure that comes in meanwhile clears what waits
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


class ExchangeError(ValueError):
    """An exchange that cannot go on: what was sent is damaged, or belongs to something else."""


class Unexplained(ExchangeError):
    """A log names a chunk that the sender no longer has, and nothing here says that its text was erased."""


class TooLarge(ExchangeError):
    """A log says that it holds more than siftd reads, or more than can come of the chunks it names."""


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


class LeftOut(NamedTuple):
    """A log that could not be taken in, while the others were."""

    device: str
    log: str
    why: Unexplained | TooLarge


@dataclass(frozen=True)
class Moved:
    """What an exchange did, each log by its device and its name."""

    size: int = 0  # the bytes that went over
    left_out: tuple[LeftOut, ...] = ()
    logs: frozenset[tuple[str, str]] = frozenset()  # the logs that there is more of now
    not_heard: int = 0  # the lines that say which project something is in, and were not taken in for whose they are

    def __add__(self, other: Moved) -> Moved:
        not_heard = self.not_heard + other.not_heard
        return Moved(self.size + other.size, self.left_out + other.left_out, self.logs | other.logs, not_heard)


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
    """The sessions a server is meant to hold, where it is not meant to hold them all."""

    logs: Container[tuple[str, str]]  # where each is captured: the device, and the primary source in the vault
    refs: Container[str]  # the reference that tags name each by
    projects: Container[str] = ()  # the names of those it is sent
    places: Container[str] = ()  # the references of the folders and repositories that the sessions ran in or below

    def may_hear(self, said: Mapping[str, object]) -> bool:
        """Whether a line of the tag log is for that server: it says something of what the server is meant to hold, and
        no line names a project that is not. A line that takes a project back names none, so that also goes where the
        server heard what it takes back (:func:`offered`)."""
        target, project = str(said.get("target")), said.get("project")
        if of_another_kind(said) is not None or (project is not None and project not in self.projects):
            return False
        kind, name = parse_target(target)
        return target in self.refs or target in self.places or (kind == "project" and name in self.projects)


def received_logs(vault_dir: Path | None) -> dict[tuple[str, str], frozenset[str]]:
    """The logs, by device and source, that came here from a server that is sent some projects only, all of a log or
    its end; and the servers that had all of it first, by their names here. No server is sent more for what is in it."""
    found: dict[tuple[str, str], frozenset[str]] = {}
    for path in vault_dir.glob(f"devices/*/{RECEIVED}") if vault_dir is not None else ():
        for noted in map(json.loads, _lines(_whole_lines(path.read_bytes()))):
            at = (noted["device"], noted["source"])
            found[at] = found.get(at, frozenset()) | {noted["from"] for whole in (noted["whole"],) if whole}
    return found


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
        except (ValueError, RecursionError):
            record = None
        if not isinstance(record, dict):
            raise ExchangeError(f"{log}: a line is not a JSON object")
        if not _is_flat(record):
            raise ExchangeError(f"{log}: a line is nested as no record of siftd is")
        yield record


def _is_flat(record: dict) -> bool:
    """Whether ``record`` holds plain values, and in ``chunks`` a list of such records, as all that siftd writes does.
    One nested deeply may be read here, and overflow the stack of the next reader."""
    chunks = record.get("chunks")
    parts = chunks if isinstance(chunks, list) else [{"chunks": chunks}]
    return all(
        isinstance(part, dict) and not any(isinstance(value, (dict, list)) for value in part.values())
        for part in [{key: value for key, value in record.items() if key != "chunks"}, *parts]
    )


def _erased(record: dict) -> Address:
    """What a record of an erasure log is about."""
    return Address.parse(record["erase"] if "erase" in record else record["replace"])


def log_of(source: str) -> str:
    """The manifest of ``source`` in its device's folder, as a disk that knows no capitals keeps it."""
    return f"sources/{disk_name(source)}.jsonl"


def source_of(log: str) -> str:
    """The source that :func:`log_of` keeps under ``log``."""
    return source_name(log.removeprefix("sources/").removesuffix(".jsonl"))


def _is_manifest(log: str) -> bool:
    """Whether ``log`` is what a source is kept under. A source has no part that is empty, ``.`` or ``..``."""
    try:
        return log_of(Address("local", source_of(log)).source) == log
    except VaultError:
        return False


@lru_cache(maxsize=64)
def _erasures_in(logs: tuple[tuple[Path, int, int], ...]) -> dict[tuple[str, str], list[tuple[str, bytes]]]:
    found: dict[tuple[str, str], list[tuple[str, bytes]]] = {}
    for path, _size, _changed in logs:
        for line in _lines(_whole_lines(path.read_bytes())):
            at = _erased(json.loads(line))
            found.setdefault((at.device, at.source), []).append((path.parent.name, line))
    return found


def _named_chunks(log: str, data: bytes) -> Iterator[str]:
    """The chunks a session's log names. A log about every session needs none."""
    for record in _records(log, data) if log not in _ABOUT_ALL else ():
        yield from (chunk["sha256"] for chunk in record.get("chunks", ()))


def _spoken(tail: Tail) -> int:
    """How much ``tail`` adds to a parcel, with its name and the like."""
    return len(tail.data) + len(tail.log) + 200


def _cut(log: str, data: bytes, start: int = 0) -> Iterator[Tail]:
    """What ``data`` says from ``start`` on, in pieces that fit into a parcel: whole lines, and as many as name so many
    chunks that no piece before them did."""
    before, named = hashlib.sha256(data[:start]), set[str]()
    at = end = start
    new: set[str] = set()

    def piece() -> Tail:
        after = _NOTHING if log in _ABOUT_ALL else Held(at, before.hexdigest())
        before.update(data[at:end])
        return Tail(log, after, data[at:end])

    for line in _lines(data[start:]):
        if end > at and end + len(line) - at > PARCEL_LOG_BYTES:
            yield piece()
            at, new = end, set()
        end += len(line)
        new.update(sha for sha in _named_chunks(log, line) if sha not in named)
        if len(new) >= _PARCEL_CHUNKS:
            yield piece()
            named |= new
            at, new = end, set()
    if end > at:
        yield piece()


class Arriving:
    """A chunk on its way into a store: written to a file beside where it is to be, and never held."""

    def __init__(self, sha256: str, staged: Path) -> None:
        self._sha256, self._staged = sha256, staged
        fd, self._name = tempfile.mkstemp(dir=staged.parent, prefix=".tmp-")
        self._file: BinaryIO = os.fdopen(fd, "w+b")

    def write(self, piece: bytes) -> None:
        self._file.write(piece)

    def keep(self) -> None:
        """Put it where it is to be, now that all of it is here. Raises :class:`ExchangeError` if it is not what its
        name says."""
        self._file.seek(0)
        if _measured(self._sha256, self._file) is None:
            raise ExchangeError(f"chunk {self._sha256} arrived damaged")
        os.replace(self._name, self._staged)

    def discard(self) -> None:
        """Be done with it; what was not kept is gone."""
        self._file.close()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self._name)


@dataclass(frozen=True)
class Store:
    """The vault and the annotations of one owner on this machine. ``device`` is the name it writes under."""

    vault: Path
    annotations: Path
    device: str

    @property
    def _staging(self) -> Path:
        return self.vault.with_name(f"{self.vault.name}-incoming")

    def _staged(self, sha256: str) -> Path:
        return self._staging / f"{sha256}.zst"

    def _chunk_path(self, sha256: str) -> Path:
        if not _SHA256.match(sha256):
            raise ExchangeError(f"not a sha256: {sha256!r:.80}")
        return self.vault / "chunks" / sha256[:2] / f"{sha256}.zst"

    def _annotation_logs(self, device: str) -> list[Path]:
        """``device``'s annotations. They go by the machine's name as it is spelled, and what is pulled of it by the
        plain form that the vault uses: where both are there, they are one log."""
        spelled = [p for p in sorted(self.annotations.glob("*.jsonl")) if normalize_device(p.stem) == device]
        return spelled or [self.annotations / f"{device}.jsonl"]

    def _paths(self, device: str, log: str) -> list[Path]:
        """Where ``log`` of ``device`` is kept, or would be. The other side names both, and here they are a path: one
        that names no device, or no source as ``rawcask`` allows them, could lead out of the device's folder."""
        if not DEVICE.fullmatch(device):
            raise ExchangeError(f"not a device name: {device!r:.80}")
        if log == ANNOTATIONS:
            return self._annotation_logs(device)
        if log != ERASURES and not _is_manifest(log):
            raise ExchangeError(f"not a log of a device: {log!r:.120}")
        return [self.vault / "devices" / device / log]

    def _read(self, device: str, log: str) -> bytes:
        return b"".join(_whole_lines(p.read_bytes()) for p in self._paths(device, log) if p.is_file())

    def _log_names(self, device: str) -> list[str]:
        """Every log ``device`` may have here, in the order to send them: what an erasure did away with, a manifest
        names in vain."""
        if not DEVICE.fullmatch(device):
            raise ExchangeError(f"not a device name: {device!r:.80}")
        folder = self.vault / "devices" / device
        manifests = sorted(str(p.relative_to(folder)) for p in folder.glob("sources/**/*.jsonl"))
        return [ERASURES, *manifests, ANNOTATIONS]

    def _logs(self, device: str, names: Iterable[str] | None = None) -> Iterator[tuple[str, bytes]]:
        for log in names if names is not None else self._log_names(device):
            if data := self._read(device, log):
                yield log, data

    def devices(self) -> list[str]:
        """The devices this store holds something of."""
        captured = {p.name for p in self.vault.glob("devices/*") if DEVICE.fullmatch(p.name)}
        return sorted(captured | {normalize_device(p.stem) for p in self.annotations.glob("*.jsonl")})

    def _erasure_logs(self) -> list[Path]:
        return [p for p in sorted(self.vault.glob(f"devices/*/{ERASURES}")) if DEVICE.fullmatch(p.parent.name)]

    def erased_by(self) -> list[str]:
        """The devices whose erasures this store holds."""
        return [p.parent.name for p in self._erasure_logs()]

    def _erasures(self) -> dict[tuple[str, str], list[tuple[str, bytes]]]:
        """Every record of an erasure, and whose it is, by the device and the source it is about."""
        stats = ((p, p.stat()) for p in self._erasure_logs())
        return _erasures_in(tuple((p, stat.st_size, stat.st_mtime_ns) for p, stat in stats))

    def held(self, device: str) -> dict[str, Held]:
        return {log: Held.of(data, log) for log, data in self._logs(device)}

    def as_it_stands(self, device: str) -> Mapping[str, Held]:
        """What :meth:`held` says, but of each log when it is asked for: to be sent more of one that has just grown."""
        return _AsItStands(self, device)

    def said(self, device: str, log: str) -> list[bytes]:
        """The lines of a log about every session."""
        return _lines(self._read(device, log))

    def parcels(self, device: str, theirs: Mapping[str, Held], names: Iterable[str] | None = None) -> Iterator[Parcel]:
        """What a store that holds ``theirs`` of ``device`` lacks: of every log, or of those in ``names``.

        Of a session's log it has more of, there is nothing to send. Of a log about every session it gets the lines
        after those it holds, or all of them when it holds others, and at once. An erasure here may sweep a chunk that
        a parcel offers before it is asked for: then :meth:`chunks` says so, and the next exchange sends what is left.
        """
        lacking: list[tuple[str, int]] = []  # each log, and where it goes on
        for log, data in self._logs(device, names):
            after = theirs.get(log, _NOTHING)
            if log in _ABOUT_ALL:
                if Held.of(data, log) != after:
                    lacking.append((log, after.size if Held.of(data[: after.size], log) == after else 0))
            elif len(data) >= after.size:
                if Held.of(data[: after.size]) != after:
                    raise Diverged(f"{device}: {log} says something else there than here")
                if len(data) > after.size:
                    lacking.append((log, after.size))
        batch: list[Tail] = []
        named: set[str] = set()
        for log, start in lacking:
            data = self._read(device, log)
            for tail in _cut(log, data, start) if log not in _ABOUT_ALL else [Tail(log, _NOTHING, data[start:])]:
                if batch and sum(map(_spoken, (*batch, tail))) > PARCEL_LOG_BYTES:
                    yield self._parcel(device, batch)
                    batch, named = [], set()
                batch.append(tail)
                named.update(_named_chunks(log, tail.data))
                if len(named) >= _PARCEL_CHUNKS:
                    yield self._parcel(device, batch)
                    batch, named = [], set()
        if batch:
            yield self._parcel(device, batch)

    def _parcel(self, device: str, tails: list[Tail]) -> Parcel:
        with sync_lock(self.vault) if any(tail.log not in _ABOUT_ALL for tail in tails) else contextlib.nullcontext():
            return Parcel(tuple(replace(tail, chunks=tuple(self._read_with(device, tail))) for tail in tails))

    def _has(self, sha256: str) -> bool:
        return self._chunk_path(sha256).is_file()

    def _read_with(self, device: str, tail: Tail) -> Iterator[str]:
        """The chunks to read ``tail`` with. Of one that text was erased from, what stands in for it, also where the
        whole one is still here for another log's sake; and none for one that is erased altogether."""
        named = dict.fromkeys(_named_chunks(tail.log, tail.data))
        if not named or not (records := self._erasures().get((device, source_of(tail.log)))):
            yield from (sha for sha in named if self._has(sha))
            return
        stand_ins: dict[str, list[str]] = {}
        for record in (json.loads(line) for _, line in records):
            if "replace" in record:
                stand_ins.setdefault(record["original"], []).append(record["replacement"])
        reader, given = Reader(self.vault), set()
        erased_of = cache(lambda number: reader.generation(Address(device, source_of(tail.log), number)).erased)
        for record in _records(tail.log, tail.data):
            erased = erased_of(record["generation"])
            for chunk in record.get("chunks", ()):
                sha, first, end = chunk["sha256"], chunk["first_byte"], chunk["first_byte"] + chunk["bytes"]
                if any(at <= first and end <= at + size for at, size in erased):
                    continue
                touched = any(at < end and first < at + size for at, size in erased)
                whole = [sha] if self._has(sha) else []
                given.update([s for s in stand_ins.get(sha, ()) if self._has(s)] or whole if touched else whole)
        yield from sorted(given)

    def chunks(self, sha256s: Iterable[str]) -> Iterator[tuple[str, bytes]]:
        """Chunks as they are kept, packed. Raises :class:`ExchangeError` for one that is no longer here."""
        for sha in sha256s:
            with self.open_chunk(sha) as packed:
                yield sha, packed.read()

    def open_chunk(self, sha256: str) -> BinaryIO:
        try:
            return self._chunk_path(sha256).open("rb")
        except FileNotFoundError as exc:
            raise ExchangeError(f"chunk {sha256} is not here any more: exchange again") from exc

    def stage(self, chunks: Iterable[tuple[str, bytes]]) -> None:
        """Keep chunks beside the vault until their logs arrive, each if it is what its name says."""
        for sha, packed in chunks:
            arriving = self.arriving(sha)
            try:
                arriving.write(packed)
                arriving.keep()
            finally:
                arriving.discard()

    def arriving(self, sha256: str) -> Arriving:
        """A chunk to be staged a piece at a time."""
        self._chunk_path(sha256)
        self._staging.mkdir(parents=True, exist_ok=True, mode=0o700)
        return Arriving(sha256, self._staged(sha256))

    def tidy(self) -> None:
        """Do away with what exchanges that were cut off left here an hour ago. To be called when one begins."""
        if self._clear_staging(older_than=_STAGED_FOR):
            Vault(self.vault, self.device).settle(gc=True)

    def _clear_staging(self, *, older_than: float) -> bool:
        """Delete the chunks that have waited so long; whether one had been taken in already, for a log that then may
        never have come."""
        taken_in = False
        for path in self._staging.glob("*") if self._staging.is_dir() else ():
            with contextlib.suppress(FileNotFoundError):
                if path.stat().st_mtime <= time.time() - older_than:
                    path.unlink()
                    taken_in |= _SHA256.match(path.stem) is not None and self._has(path.stem)
        return taken_in

    def receive(self, device: str, parcel: Parcel) -> tuple[str, ...]:
        """Take ``parcel`` in, or name the chunks to :meth:`stage` first and take in nothing.

        Taking the same parcel in twice is taking it in once. Raises :class:`Unexplained` for a log that could not be
        read here: the erasure that did away with its text has to come first; and :class:`TooLarge` for one that nobody
        should have to read. Text that is erased here already, or by what the parcel says, is gone when this returns;
        other copies of the session follow when the index does (:func:`siftd.capture.vault.spread_erasures`).
        """
        paths = [(tail, self._paths(device, tail.log)) for tail in parcel.tails]
        self._check(parcel)
        for tail, kept in paths:
            if tail.log in _ABOUT_ALL and sum(p.stat().st_size for p in kept if p.is_file()) > _MAX_ABOUT_ALL:
                raise TooLarge(f"{device}: {tail.log} is full, with {in_bytes(_MAX_ABOUT_ALL)}")
        vault = Vault(self.vault, self.device)
        news: set[str] = set()
        with sync_lock(self.vault):
            told = self._told(device, parcel)
            absent = [sha for sha in parcel.chunks if not self._has(sha)]
            if lacking := tuple(sha for sha in absent if not self._staged(sha).is_file()):
                return lacking
            try:
                self._hold_against_chunks(device, parcel, told)
            except ExchangeError:
                for sha in absent:
                    self._staged(sha).unlink(missing_ok=True)
                raise
            for sha in absent:
                self._chunk_path(sha).parent.mkdir(parents=True, exist_ok=True)
                # It stays here too until its log is in: if this is cut off, tidy() finds it
                with contextlib.suppress(FileExistsError):  # another exchange has just brought it
                    os.link(self._staged(sha), self._chunk_path(sha))
            os.sync()  # a log must not outlive, in a power cut, the chunks it names
            for tail, kept in paths:
                if _append(tail, kept):
                    news.add(tail.log)
            os.sync()  # once: each by itself would wait for the disk as long as all of them
        if ERASURES in news:
            self._clear_staging(older_than=0)
            vault.settle(gc=True)  # also of chunks that came in for a log which then never did
        elif any((device, source_of(t.log)) in self._erasures() for t in parcel.tails if t.log not in _ABOUT_ALL):
            vault.settle()  # what is erased here may just have come in once more
        for sha in absent:
            self._staged(sha).unlink(missing_ok=True)
        return ()

    def news(self, device: str, parcel: Parcel) -> Parcel:
        """``parcel`` without the lines about every session that are here already."""
        tails = []
        for tail in parcel.tails:
            if tail.log in _ABOUT_ALL:
                here = set(self.said(device, tail.log))
                tail = replace(tail, data=b"".join(line for line in _lines(tail.data) if line not in here))
            if tail.data:
                tails.append(tail)
        return Parcel(tuple(tails))

    def note_received(self, device: str, parcel: Parcel, server: str) -> None:
        """Note, before ``parcel`` is taken in, that the logs of sessions in it came from ``server``: all of a log, or
        what comes after that of it which is here."""
        noted, new = received_logs(self.vault), set[str]()
        for tail in (tail for tail in parcel.tails if tail.log not in _ABOUT_ALL and _is_manifest(tail.log)):
            layout = classify_vault_source(source := source_of(tail.log))
            source = layout.parent_source if layout else source
            if (device, source) not in noted:
                whole = not self._paths(device, log_of(source))[0].exists()
                noted[device, source] = frozenset()
                said = {"device": device, "from": server, "source": source, "whole": whole}
                new.add(json.dumps(said, sort_keys=True, separators=(",", ":")) + "\n")
        if new:
            path = self.vault / "devices" / normalize_device(self.device) / RECEIVED
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("ab") as log:
                fcntl.flock(log, fcntl.LOCK_EX)
                log.write("".join(sorted(new)).encode())
                log.flush()
                os.fsync(log.fileno())

    def _check(self, parcel: Parcel) -> None:
        """Refuse a tag or an erasure that the readers of these logs would trip over, for they read them whole."""
        for tail in parcel.tails:
            if tail.log not in _ABOUT_ALL:
                continue
            records = list(_records(tail.log, tail.data))
            try:
                if tail.log == ANNOTATIONS:
                    for record in records:
                        of_another_kind(record) or AnnotationEvent.from_dict(record)
                    continue
                for record in records:
                    _erased(record)
                with tempfile.TemporaryDirectory(prefix="siftd-parcel-") as tmp:
                    scratch = Vault(tmp, "check")
                    (scratch.root / "devices" / "check").mkdir(parents=True)
                    (scratch.root / "devices" / "check" / ERASURES).write_bytes(tail.data)
                    scratch.settle()  # reads every record as a vault does
            except (*_MISSHAPEN, VaultError) as exc:
                raise ExchangeError(f"{tail.log}: a record is not one siftd writes") from exc

    def _told(self, device: str, parcel: Parcel) -> list[_Told]:
        """What the sessions' logs in ``parcel`` say anew, generation by generation. Raises where a log is not in the
        form a vault reads, where it does not go on as ``rawcask`` writes it, and where it says too much."""
        told: list[_Told] = []
        with tempfile.TemporaryDirectory(prefix="siftd-parcel-") as tmp:
            trial = Vault(tmp, "check")
            for tail in (tail for tail in parcel.tails if tail.log not in _ABOUT_ALL):
                held = self._read(device, tail.log)[: tail.after.size]
                if Held.of(held) != tail.after:
                    raise Diverged(f"{device}: {tail.log} has changed since it was compared")
                going_on = _last_generation(held)
                path = trial.root / "devices" / device / tail.log
                try:
                    records = list(_records(tail.log, going_on + tail.data))
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(going_on + tail.data)
                    trial.generation(Address(device, source_of(tail.log)))  # reads every record as a vault does
                    told += _generations(tail.log, records, known=going_on.count(b"\n"))
                except ExchangeError:
                    raise
                except (*_MISSHAPEN, VaultError, OSError) as exc:
                    what = exc.code if isinstance(exc, VaultError) else type(exc).__name__
                    raise ExchangeError(f"{device}: {tail.log} is not a manifest siftd writes ({what})") from exc
        for gen in told:
            if why := too_large(f"{device}: {gen.log}", gen.bytes, gen.lines):
                raise TooLarge(why)
        return told

    def _hold_against_chunks(self, device: str, parcel: Parcel, told: list[_Told]) -> None:
        """Raise unless the chunks that ``told`` names are here, or are erased; hold what it says of them; and would
        not come to far more text than is kept of it. Each is unpacked once, however often it is named, and only when
        all of that has been found of its size."""
        sent, erased = set(parcel.chunks), self._erased_of(device, parcel, {source_of(gen.log) for gen in told})

        @cache
        def kept(sha256: str) -> tuple[Path, int] | None:
            for path in (self._chunk_path(sha256), *([self._staged(sha256)] if sha256 in sent else [])):
                with contextlib.suppress(FileNotFoundError):
                    return path, path.stat().st_size
            return None

        said: dict[str, set[tuple[int | None, int | None]]] = {}  # of each chunk to read: its bytes and its lines
        new_of: dict[str, _Weighed] = {}  # by log, of the generation with the most: of them all only the last is read
        for gen in told:
            all_of_it, new, gone = _Weighed(), _Weighed(), erased[source_of(gen.log)]
            for i, chunk in enumerate(gen.chunks):
                if gone.whole(gen, chunk):
                    continue
                named = (chunk.sha256, *gone.stand_ins.get((gen.number, chunk.first_line), ()))
                sha = next((sha for sha in named if kept(sha)), None)
                if sha is None:
                    if i < gen.known:
                        continue
                    why = f"{device}: some of the text of {gen.log} is gone, and nothing says that it was erased"
                    raise Unexplained(why)
                _, packed = kept(sha) or (None, 0)
                all_of_it.add(chunk, sha, packed)
                if i >= gen.known:
                    new.add(chunk, sha, packed)
                    # What stands in for a chunk has a line for each of its lines, and an erased one is empty
                    size = chunk.bytes if sha == chunk.sha256 else None
                    said.setdefault(sha, set()).add((size, chunk.lines if gen.shape == "lines" else None))
            all_of_it.check(f"{device}: {gen.log}")
            new_of[gen.log] = max(new_of.get(gen.log, new), new, key=lambda weighed: weighed.says)
        _Weighed.sum(new_of.values()).check(f"what is sent of {device} at once")
        for sha, as_said in said.items():
            path, _ = kept(sha) or (self._chunk_path(sha), 0)
            with path.open("rb") as packed_chunk:
                held = _measured(sha, packed_chunk)
            if held is None or any(
                size not in (held[0], None) or lines not in (held[1], None) for size, lines in as_said
            ):
                raise ExchangeError(f"{device}: a log says something else of chunk {sha} than what it holds")

    def _erased_of(self, device: str, parcel: Parcel, sources: set[str]) -> dict[str, _Erased]:
        """What is erased of ``sources``, here already or by what ``parcel`` says."""
        said = {source: [line for _, line in self._erasures().get((device, source), ())] for source in sources}
        for tail in (tail for tail in parcel.tails if tail.log == ERASURES):
            for line in _lines(tail.data):
                if (at := _erased(json.loads(line))).device == device and at.source in sources:
                    said[at.source].append(line)
        return {source: _Erased.of(map(json.loads, lines)) for source, lines in said.items()}


@dataclass(frozen=True)
class _Told:
    """A generation of a session's log as its records tell it."""

    log: str
    number: int
    shape: str
    chunks: list[Chunk]
    known: int  # so many of the chunks were told of before
    lines: int
    bytes: int


def _last_generation(held: bytes) -> bytes:
    """The records of a manifest that say something of its last generation: what comes next goes on from there. They
    were looked at when they came in, like the ones before them."""
    lines = _lines(held)
    numbers = (json.loads(line)["generation"] for line in reversed(lines))
    last = next(numbers, None)
    return b"".join(lines[-1 - sum(1 for _ in itertools.takewhile(lambda number: number == last, numbers)) :])


def _generations(log: str, records: Iterable[dict], known: int) -> Iterator[_Told]:
    """The generations that the records of a manifest after the first ``known`` say something of. Raises ValueError
    unless every record goes on where the one before it ended, as ``rawcask`` writes them: what is erased is counted by
    these numbers, so with others the text of older records could be missed."""
    before = 0
    numbered = enumerate(records)
    for number, group in itertools.groupby(numbered, key=lambda item: item[1]["generation"]):
        if number <= before:
            raise ValueError(f"generation {number} after {before}")
        before, shape, chunks, known_chunks, line, byte, news = number, None, [], 0, 1, 0, False
        for i, record in group:
            shape = shape or record["shape"]
            if record["shape"] != shape:
                raise ValueError(f"generation {number} is of two shapes")
            for said in record["chunks"]:
                chunk = Chunk(
                    said["sha256"], said.get("first_line", 0), said.get("lines", 0), said["first_byte"], said["bytes"]
                )
                if (chunk.first_line, chunk.first_byte) != (line if shape == "lines" else 0, byte):
                    raise ValueError(f"a chunk of generation {number} is out of place")
                if chunk.bytes < 1 or (chunk.lines > 0) != (shape == "lines"):
                    raise ValueError(f"a chunk of generation {number} holds nothing, or lines where there are none")
                chunks.append(chunk)
                line, byte = line + chunk.lines, byte + chunk.bytes
            if (record.get("through_line", 0), record["through_byte"]) != (line - 1, byte):
                raise ValueError(f"generation {number} ends elsewhere")
            if i < known:
                known_chunks = len(chunks)
            else:
                news = True
        if news:
            yield _Told(log, number, shape or "", chunks, known_chunks, line - 1, byte)


@dataclass(frozen=True)
class _Erased:
    """What is erased of one source: runs of lines by generation, each from its first to the one after its last; and
    the chunks that stand in for the one that starts at a line."""

    runs: dict[int, list[tuple[int, float]]]
    stand_ins: dict[tuple[int, int], list[str]]

    @classmethod
    def of(cls, records: Iterable[dict]) -> _Erased:
        found: dict[int, list[tuple[int, float]]] = {}
        stand_ins: dict[tuple[int, int], list[str]] = {}
        for record in records:
            at = _erased(record)
            line = at.line or 0
            if "erase" in record:
                end = line + record["lines"] if at.line is not None else math.inf
                found.setdefault(at.generation or 0, []).append((line, end))
            else:
                stand_ins.setdefault((at.generation or 0, line), []).append(record["replacement"])
        runs: dict[int, list[tuple[int, float]]] = {}
        for number, spans in found.items():
            merged = runs[number] = []
            for first, end in sorted(spans):
                if merged and first <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], end))
                else:
                    merged.append((first, end))
        return cls(runs, stand_ins)

    def whole(self, gen: _Told, chunk: Chunk) -> bool:
        """Whether nothing of ``chunk`` is left to read. Of a file that is kept as it is, all or nothing is erased."""
        runs = self.runs.get(gen.number, [])
        if gen.shape != "lines":
            return bool(runs)
        i = bisect_right(runs, chunk.first_line, key=lambda run: run[0]) - 1
        return i >= 0 and chunk.first_line + chunk.lines <= runs[i][1]


class _Weighed:
    """What logs say they hold, against the size of the chunks that it is read from."""

    def __init__(self) -> None:
        self.says, self._kept = 0, dict[str, int]()

    @classmethod
    def sum(cls, parts: Iterable[_Weighed]) -> _Weighed:
        whole = cls()
        for part in parts:
            whole.says += part.says
            whole._kept |= part._kept
        return whole

    def add(self, chunk: Chunk, sha256: str, packed: int) -> None:
        self.says += chunk.bytes + LINE_COSTS * chunk.lines
        self._kept[sha256] = packed

    def check(self, what: str) -> None:
        kept = sum(self._kept.values())
        if self.says > BESIDES + UNPACKS_TO * kept:
            raise TooLarge(
                f"{what} says the same over and over: the {in_bytes(kept)} that it names would come to "
                f"{in_bytes(self.says)}, and siftd reads up to {UNPACKS_TO} times as much and {in_bytes(BESIDES)}"
            )


class _AsItStands(Mapping[str, Held]):
    def __init__(self, store: Store, device: str) -> None:
        self._store, self._device = store, device

    def __getitem__(self, log: str) -> Held:
        if data := self._store._read(self._device, log):
            return Held.of(data, log)
        raise KeyError(log)

    def __iter__(self) -> Iterator[str]:
        return (log for log, _ in self._store._logs(self._device))

    def __len__(self) -> int:
        return sum(1 for _ in self)


#: What a reader of these logs runs into where a record has another shape than siftd gives it.
_MISSHAPEN = (AttributeError, KeyError, TypeError, ValueError)


def _measured(sha256: str, packed: BinaryIO) -> tuple[int, int] | None:
    """How many bytes and lines the chunk ``sha256`` holds; None when ``packed`` does not unpack to it, or to more than
    a chunk holds. Only it says how much, so it is unpacked a piece at a time, and no piece is kept. A chunk ends with
    the line that fills it, so it has a line a byte at most."""
    unpacker, digest, size, lines, last = zstd.ZstdDecompressor(), hashlib.sha256(), 0, 0, b""
    try:
        while not unpacker.eof and size <= MAX_CHUNK and lines <= TARGET:
            more = packed.read(1 << 20) if unpacker.needs_input else b""
            if unpacker.needs_input and not more:
                return None
            piece = unpacker.decompress(more, 1 << 20)
            digest.update(piece)
            size, lines, last = size + len(piece), lines + piece.count(b"\n"), piece[-1:] or last
    except zstd.ZstdError:
        return None
    if not unpacker.eof or unpacker.unused_data or packed.read(1) or size > MAX_CHUNK or digest.hexdigest() != sha256:
        return None
    return size, lines + (last not in (b"", b"\n"))


def _append(tail: Tail, kept: list[Path]) -> bool:
    """Put ``tail`` at the end of the log that ``kept`` holds, and say whether it says anything new."""
    path, *others = kept
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = path.open("a+b")
    except OSError as exc:
        if exc.errno in (errno.EEXIST, errno.ENOTDIR, errno.EISDIR, errno.ENAMETOOLONG):
            raise ExchangeError(f"{tail.log} cannot be kept here: {exc.strerror}") from exc
        raise
    with fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        whole = _whole_lines(fh.read())
        after = whole[tail.after.size :]
        if tail.log in _ABOUT_ALL:
            held = {line for data in (whole, *(p.read_bytes() for p in others)) for line in _lines(data)}
            new = b"".join(line for line in dict.fromkeys(_lines(tail.data)) if line not in held)
        elif Held.of(whole[: tail.after.size]) == tail.after and after.startswith(tail.data):
            new = b""  # another exchange brought it, and perhaps more
        elif Held.of(whole[: tail.after.size]) == tail.after and tail.data.startswith(after):
            new = tail.data[len(after) :]
        else:
            raise Diverged(f"{tail.log} has changed since it was compared")
        fh.truncate(len(whole))
        fh.write(new)
        return bool(new)


def _deliver(device: str, parcel: Parcel, of: Side, to: Side) -> Moved:
    """Hand ``parcel`` over, chunks first. If a log in it cannot be taken in, the others still are."""
    sent = sum(len(tail.data) for tail in parcel.tails)
    try:
        for _ in range(_STAGED_AGAIN + 1):
            if not (lacking := to.receive(device, parcel)):
                return Moved(sent, logs=frozenset((device, tail.log) for tail in parcel.tails))
            for some in itertools.batched(lacking, _PARCEL_CHUNKS):
                batch = list(of.chunks(some))
                sent += sum(len(packed) for _, packed in batch)
                to.stage(batch)
    except (Unexplained, TooLarge) as exc:
        if len(parcel.tails) == 1:
            return Moved(left_out=(LeftOut(device, parcel.tails[0].log, exc),))
        return _deliver_all(((device, Parcel((tail,))) for tail in parcel.tails), of, to)
    raise ExchangeError(f"{device}: {len(lacking)} chunks were sent and are still not there: exchange again")


def _deliver_all(parcels: Iterable[tuple[str, Parcel]], of: Side, to: Side) -> Moved:
    """Hand each over in turn. Of a log that was left out, what comes after it is left out too."""
    moved = Moved()
    for device, parcel in parcels:
        out = {left.log for left in moved.left_out if left.device == device}
        if tails := tuple(tail for tail in parcel.tails if tail.log not in out):
            moved += _deliver(device, Parcel(tails), of, to)
    return moved


def push(ours: Store, theirs: Side, chosen: Chosen | None = None) -> Moved:
    """Send what ``theirs`` lacks of this machine's own captures and tags, all of them or the ``chosen`` ones, and of
    every erasure that this machine knows of (:func:`offered`)."""
    return _deliver_all(offered(ours, theirs, chosen), ours, theirs)


def offered(ours: Store, theirs: Side, chosen: Chosen | None = None) -> Iterator[tuple[str, Parcel]]:
    """What a :func:`push` sends, by the device whose logs they are.

    A session's log goes if it is ``chosen``, and so do its tags and what is said of its project
    (:meth:`Chosen.may_hear`). An erasure goes where the log goes and where it already is: a server hears of it when no
    index knows the session any more, or when its project is no longer chosen. So does a line that takes back which
    project something is in, where a line of that is there.
    Of anything else the other side hears nothing, not even in what it is asked: only about devices it names itself.

    Raises :class:`Diverged` when the other side holds more of a session's log than this machine does: then the two
    are not one history, or this one has lost part of it.
    """
    me = ours.device
    if normalize_device(me) == normalize_device(theirs.device):
        raise ExchangeError(f"the other side writes under the name {me} too: give this machine another")
    named = {me, *theirs.devices()}
    held = cache(lambda device: theirs.held(device) if device in named else {})
    here = ours.held(me)
    if ahead := [
        log for log, there in held(me).items() if log not in _ABOUT_ALL and there.size > here.get(log, _NOTHING).size
    ]:
        raise Diverged(f"the other side holds more of {me} than this machine does ({len(ahead)} logs)")

    def goes(device: str, source: str) -> bool:
        layout = classify_vault_source(source)
        return chosen is None or (device, layout.parent_source if layout else source) in chosen.logs

    def erasure_goes(line: bytes) -> bool:
        at = _erased(json.loads(line))
        return chosen is None or device_is_sent(at) or log_of(at.source) in held(at.device)

    def device_is_sent(at: Address) -> bool:
        return at.device == me and goes(at.device, at.source)

    def line_goes(line: bytes) -> bool:
        if chosen is None or chosen.may_hear(said := json.loads(line)):
            return True
        return "project" in said and said["project"] is None and said["target"] in placed_there()

    @cache
    def placed_there() -> frozenset[str]:
        """What the other side has a line about that says which project it is in: one that this machine holds too, for
        whoever makes one up is told nothing."""
        both = (said_there(d).get(ANNOTATIONS, frozenset()).intersection(ours.said(d, ANNOTATIONS)) for d in named)
        return frozenset(said["target"] for lines in both for said in map(json.loads, lines) if "project" in said)

    @cache
    def said_there(device: str) -> dict[str, frozenset[bytes]]:
        manifests = {log: there for log, there in held(device).items() if log not in _ABOUT_ALL}
        tails = [tail for parcel in theirs.parcels(device, manifests) for tail in parcel.tails]
        return {tail.log: frozenset(_lines(tail.data)) for tail in tails if tail.log in _ABOUT_ALL}

    def unsaid(device: str, log: str, is_for_them: Callable[[bytes], bool]) -> Iterator[tuple[str, Parcel]]:
        """The lines of a log about every session that are for the other side and that it lacks."""
        lines = [line for line in ours.said(device, log) if is_for_them(line)]
        if lines and Held.of(b"".join(lines), log) != (there := held(device).get(log)):
            known = said_there(device).get(log, frozenset()) if there else frozenset()
            for tail in _cut(log, b"".join(line for line in lines if line not in known)):
                yield device, Parcel((tail,))

    # Erasures first, others' too: this machine may have no more of a log than they left of it.
    for device in [d for d in ours.erased_by() if d != theirs.device]:
        yield from unsaid(device, ERASURES, erasure_goes)
    manifests = [log for log in here if log not in _ABOUT_ALL and goes(me, source_of(log))]
    yield from ((me, parcel) for parcel in ours.parcels(me, held(me), manifests))
    yield from unsaid(me, ANNOTATIONS, line_goes)


def _without_projects(parcel: Parcel) -> tuple[Parcel, set[bytes]]:
    """``parcel`` without what it says of the project that something is in, and that. What a newer siftd says here goes
    with it, for nobody can tell what that decides; it is still there when this one is newer."""
    tails, left = [], set[bytes]()
    for tail in parcel.tails:
        if tail.log == ANNOTATIONS:
            records = zip(_lines(tail.data), _records(tail.log, tail.data), strict=True)
            left |= {line for line, said in records if "project" in said or of_another_kind(said) is not None}
            tail = replace(tail, data=b"".join(line for line in _lines(tail.data) if line not in left))
        if tail.data:
            tails.append(tail)
    return Parcel(tuple(tails)), left


def pull(ours: Store, theirs: Side, *, sent_some: str | None = None) -> Moved:
    """Take in what ``theirs`` holds and this machine does not, of every device. A server that is ``sent_some`` projects
    only, by its name here, is not heard on which project anything is in, and what comes from it is noted.

    A log may name a chunk that another device's erasure did away with, and is left out until that erasure is here.
    The first round brings every erasure, so the second brings those logs.
    """
    ours.tidy()
    not_heard: set[bytes] = set()

    def news() -> Iterator[tuple[str, Parcel]]:
        for device in theirs.devices():
            for parcel in theirs.parcels(device, ours.as_it_stands(device)):
                parcel = ours.news(device, parcel)
                if sent_some is not None:
                    parcel, left = _without_projects(parcel)
                    not_heard.update(left)
                    ours.note_received(device, parcel, sent_some)
                yield device, parcel

    moved = _deliver_all(news(), theirs, ours)
    if any(isinstance(left.why, Unexplained) for left in moved.left_out):
        moved = replace(moved, left_out=()) + _deliver_all(news(), theirs, ours)
    return replace(moved, not_heard=len(not_heard))
