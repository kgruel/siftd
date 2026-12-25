"""Bringing captures from one store to another: what is missing there, and taking it in. No transport here.

A store is a vault and its annotations. A device writes only its own logs, and a log only grows. So what one store
lacks of a device is the end of some of its logs, and the chunks those ends name. Push and pull are the same
exchange with the sides swapped, and one cut short is finished by the next: nothing remembers how far it got.

The logs of tags and of erasures are about every session, and a server may be sent the lines about some
(:class:`Chosen`). So copies of them differ by more than their length, and are sets of lines: one takes in what it
lacks, in any order, since no reader of these logs goes by the order. ``specs/chosen_push.spock`` has the rules, and
``specs/said_projects.spock`` those for what is said of projects.

Which project a conversation is in decides what such a server is sent, so it has no say in that: what it says of
projects is not taken in, and its logs are noted (:func:`siftd.capture.vault.received_logs`) before they are, and
pushed to nobody. Nor does it say anything in this machine's name, add to a log that is here from anywhere else, or
erase what it was not sent (:class:`_FromOne`).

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
from functools import cache, cached_property, lru_cache, partial
from pathlib import Path
from typing import BinaryIO, NamedTuple, Protocol

from rawcask import DEVICE, TARGET, Address, Chunk, Reader, Vault, VaultError, normalize_device
from rawcask.address import disk_name, source_name

from siftd.annotations import AnnotationEvent, is_said_by_agent, of_another_kind
from siftd.capture.vault import (
    LINE_COSTS,
    MAX_LOG,
    in_bytes,
    note_received,
    primary_of,
    received_logs,
    sync_lock,
    too_large,
)
from siftd.ids import parse_target

if sys.version_info >= (3, 14):
    from compression import zstd
else:
    from backports import zstd

ERASURES, ANNOTATIONS = "erasures.jsonl", "annotations.jsonl"
_ABOUT_ALL = frozenset({ERASURES, ANNOTATIONS})  # The logs that are about every session; the others are one's each.
MAX_CHUNK = 1 << 28  # bytes a chunk may unpack to: one line of a log is never split, and it may hold pictures
PARCEL_LOG_BYTES, _PARCEL_CHUNKS = 4 << 20, 64  # what is sent at once, or one line of a log
# How much text may come of the bytes that are kept of it: so many times as much, and as much as one chunk may hold
# besides. Every line of a real log has an id and a time of its own, and packs to a fiftieth at the very best. What
# says more is one text, named or packed over and over, and costs its sender nothing.
UNPACKS_TO, BESIDES = 100, MAX_CHUNK
# The most a log of tags or of erasures holds, about 250,000 lines: every reader reads all of it, each time.
_MAX_ABOUT_ALL = 1 << 26
_STAGED_FOR = 3600.0  # seconds a chunk waits for its log: an exchange given up must not keep text for good
# The most of them that wait at once, in bytes: what the largest log there may be packs to at the worst. For more, those
# that have waited longest go, and whose push that breaks off sends them again.
MAX_STAGED = MAX_LOG >> 2
_LOOKED_EVERY = 1 << 24  # so many bytes that arrive, how much waits is looked at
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
    #: What was not taken in for whose word it is: lines that say which project something is in, lines in this machine's
    #: own name, logs of sessions that are here from elsewhere, or in its name too; and erasures of what the server was
    #: not sent, or of what this machine has yet to capture.
    not_heard: int = 0
    in_our_name: int = 0
    not_theirs: int = 0
    not_erased: int = 0
    #: The erasures by which something went that was here, each with the device on which it was recorded.
    erased: tuple[tuple[str, bytes], ...] = ()

    def __add__(self, other: Moved) -> Moved:
        return replace(
            self, size=self.size + other.size, left_out=self.left_out + other.left_out, logs=self.logs | other.logs
        )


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
        server heard what it takes back (:func:`offered`). What an agent says of projects is for no such server."""
        target, project = str(said.get("target")), said.get("project")
        if of_another_kind(said) is not None or is_said_by_agent(said):
            return False
        if project is not None and project not in self.projects:
            return False
        kind, name = parse_target(target)
        return target in self.refs or target in self.places or (kind == "project" and name in self.projects)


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


def _records_of_erasures(tail: Tail) -> Iterator[tuple[Address, dict]]:
    """What each line of an erasure log is about, and the line."""
    try:
        for record in _records(tail.log, tail.data):
            at = _erased(record)
            if "erase" in record and at.line is not None:
                record |= {key: int(record[key]) for key in ("lines", "first_byte", "bytes")}
            yield at, record
    except (*_MISSHAPEN, VaultError) as exc:
        raise ExchangeError(f"{tail.log}: a record is not one siftd writes") from exc


def _is_in(at: Address, record: dict, manifest: bytes) -> bool:
    """Whether a ``manifest`` tells of all that ``record`` erases, or puts something in the place of. One that names no
    lines of a log that has them, or more than there are, would hold for what comes later too."""
    told = _generations(at.source, _records(at.source, manifest), known=0) if manifest else ()
    if (gen := next((gen for gen in told if gen.number == at.generation), None)) is None:
        return False
    if gen.shape != "lines":
        return at.line is None
    if at.line is None or at.line < 1:
        return False
    if "replace" in record:
        return at.line <= gen.lines
    return at.line + record["lines"] - 1 <= gen.lines and record["first_byte"] + record["bytes"] <= gen.bytes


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
    """A chunk on its way into a store: written to a file beside where it is to be, and never held. It is told to
    ``make_room`` as it grows, and raises what that does."""

    def __init__(self, sha256: str, staged: Path, make_room: Callable[[], None]) -> None:
        self._sha256, self._staged, self._make_room = sha256, staged, make_room
        self._unseen = 0
        fd, self._name = tempfile.mkstemp(dir=staged.parent, prefix=".tmp-")
        self._file: BinaryIO = os.fdopen(fd, "w+b")

    def write(self, piece: bytes) -> None:
        self._file.write(piece)
        self._unseen += len(piece)
        if self._unseen >= _LOOKED_EVERY:
            self._look()

    def _look(self) -> None:
        self._file.flush()
        self._make_room()
        self._unseen = 0

    def keep(self) -> None:
        """Put it where it is to be, now that all of it is here. Raises :class:`ExchangeError` if it is not what its
        name says."""
        self._file.seek(0)
        if _measured(self._sha256, self._file) is None:
            raise ExchangeError(f"chunk {self._sha256} arrived damaged")
        self._look()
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

    def as_it_stands(self, device: str, instead: Callable[[str], Held | None]) -> Mapping[str, Held]:
        """What :meth:`held` says, but of each log when it is asked for: to be sent more of one that has just grown. Of
        a log that ``instead`` gives something for, that."""
        return _AsItStands(self, device, instead)

    def logs_of(self, device: str) -> dict[str, list[str]]:
        """The logs of ``device``'s sessions that are here, by the source of each session's own: that and what stood
        beside it."""
        found: dict[str, list[str]] = {}
        for log in self._log_names(device):
            if log not in _ABOUT_ALL:
                found.setdefault(primary_of(source_of(log)), []).append(log)
        return found

    def held_of(self, device: str, log: str) -> Held:
        return Held.of(self._read(device, log), log)

    def holds(self, device: str, log: str, there: Held) -> bool:
        """Whether a log goes on here from ``there``, or stands there too."""
        return Held.of(self._read(device, log)[: there.size]) == there

    def forget(self, device: str, logs: Iterable[str]) -> None:
        """Do away with logs, for others in their place."""
        with sync_lock(self.vault):
            for log in logs:
                for path in self._paths(device, log):
                    path.unlink(missing_ok=True)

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
        return Arriving(sha256, self._staged(sha256), self._make_room)

    def _make_room(self) -> None:
        """Do away with the chunks that have waited longest, for as long as more than :data:`MAX_STAGED` wait. Raises
        :class:`TooLarge` when those that are still arriving are too many by themselves."""
        waiting: list[tuple[int, int, Path]] = []
        for path in self._staging.iterdir():
            with contextlib.suppress(FileNotFoundError):
                stat = path.stat()
                waiting.append((stat.st_mtime_ns, stat.st_size, path))
        over = sum(size for _, size, _ in waiting) - MAX_STAGED
        for _, size, path in sorted(waiting) if over > 0 else ():
            if _SHA256.match(path.stem) is None:
                continue
            if not self._has(path.stem):  # One that was taken in takes no room, and tidy() has to find it.
                path.unlink(missing_ok=True)
            over -= size
            if over <= 0:
                return
        if over > 0:
            raise TooLarge(f"more than {in_bytes(MAX_STAGED)} of text arrived at once")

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

    def without_lies(self, parcel: Parcel) -> Parcel:
        """``parcel`` without erasures of what this machine itself has yet to capture. Nobody else could know of that,
        and all that it says later would be erased as it comes in."""
        tails = []
        for tail in parcel.tails:
            if tail.log == ERASURES:
                said = zip(_lines(tail.data), _records_of_erasures(tail), strict=True)
                own = normalize_device(self.device)
                kept = [line for line, (at, record) in said if at.device != own or self.has_all_of(at, record)]
                tail = replace(tail, data=b"".join(kept))
            tails.append(tail)
        return Parcel(tuple(tail for tail in tails if tail.data))

    def has_all_of(self, at: Address, record: dict, *, of: Held | None = None) -> bool:
        """Whether all that a ``record`` erases ``at`` some address is in a log here, or in so much ``of`` it."""
        manifest = self._read(at.device, log_of(at.source))
        return _is_in(at, record, manifest if of is None else manifest[: of.size])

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
                # A stand-in without the erasure it is for goes with the next sweep, so that has to be here first
                stand_ins = gone.stand_ins.get((gen.number, chunk.first_line), ()) if gone.any(gen, chunk) else ()
                named = (chunk.sha256, *stand_ins)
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

    def any(self, gen: _Told, chunk: Chunk) -> bool:
        """Whether a line of ``chunk`` is erased."""
        runs = self.runs.get(gen.number, [])
        i = bisect_right(runs, chunk.first_line + chunk.lines - 1, key=lambda run: run[0]) - 1
        return i >= 0 and runs[i][1] > chunk.first_line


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
    def __init__(self, store: Store, device: str, instead: Callable[[str], Held | None]) -> None:
        self._store, self._device, self._instead = store, device, instead

    def __getitem__(self, log: str) -> Held:
        if (told := self._instead(log)) is not None:
            return told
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
        raise TooLarge(f"{len(lacking)} of its chunks were sent and are not there any more: exchange again")
    except (Unexplained, TooLarge) as exc:
        if len(parcel.tails) == 1:
            return Moved(left_out=(LeftOut(device, parcel.tails[0].log, exc),))
        return _deliver_all(((device, Parcel((tail,))) for tail in parcel.tails), of, to)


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
    project something is in, where a line of that is there. A log that came from a server that is sent some projects
    goes nowhere: only that server says that it is this machine's.
    Of anything else the other side hears nothing, not even in what it is asked: only about devices it names itself.

    Raises :class:`Diverged` when the other side holds more of a session's log than this machine does: then the two
    are not one history, or this one has lost part of it.
    """
    me = ours.device
    if normalize_device(me) == normalize_device(theirs.device):
        raise ExchangeError(f"the other side writes under the name {me} too: give this machine another")
    named = {me, *theirs.devices()}
    held = cache(lambda device: theirs.held(device) if device in named else {})
    noted = {source for device, source in received_logs(ours.vault) if device == me}

    def own(logs: Mapping[str, Held]) -> dict[str, Held]:
        """Those of ``logs`` that are the sessions of this machine, and here as it captured them."""
        return {n: at for n, at in logs.items() if n not in _ABOUT_ALL and primary_of(source_of(n)) not in noted}

    @cache
    def said_there(device: str) -> dict[str, frozenset[bytes]]:
        manifests = {log: there for log, there in held(device).items() if log not in _ABOUT_ALL}
        tails = [tail for parcel in theirs.parcels(device, manifests) for tail in parcel.tails]
        return {tail.log: frozenset(_lines(tail.data)) for tail in tails if tail.log in _ABOUT_ALL}

    @cache
    def erased_there() -> frozenset[str]:
        """The sessions of this machine that something was erased of on the other side: a new disk does not take those
        from a server that is sent some projects (:meth:`_FromOne._erases`), and is not behind for that."""
        said = (_erased(json.loads(line)) for d in named for line in said_there(d).get(ERASURES, ()))
        return frozenset(primary_of(at.source) for at in said if at.device == me)

    here = own(ours.held(me))
    ahead = [log for log, there in own(held(me)).items() if there.size > here.get(log, _NOTHING).size]
    if ahead := [n for n in ahead if n in here or chosen is None or primary_of(source_of(n)) not in erased_there()]:
        raise Diverged(f"the other side holds more of {me} than this machine does ({len(ahead)} logs)")

    def goes(device: str, source: str) -> bool:
        return chosen is None or (device, primary_of(source)) in chosen.logs

    def erasure_goes(line: bytes) -> bool:
        at = _erased(json.loads(line))
        return chosen is None or device_is_sent(at) or log_of(at.source) in held(at.device)

    def device_is_sent(at: Address) -> bool:
        return at.device == me and goes(at.device, at.source)

    def line_goes(line: bytes) -> bool:
        if chosen is None or chosen.may_hear(said := json.loads(line)):
            return True
        is_taken_back = "project" in said and said["project"] is None and not is_said_by_agent(said)
        return is_taken_back and said["target"] in placed_there()

    @cache
    def placed_there() -> frozenset[str]:
        """What the other side has a line about that says which project it is in: one that this machine holds too, for
        whoever makes one up is told nothing."""
        both = (said_there(d).get(ANNOTATIONS, frozenset()).intersection(ours.said(d, ANNOTATIONS)) for d in named)
        return frozenset(said["target"] for lines in both for said in map(json.loads, lines) if "project" in said)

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
    manifests = [log for log in here if goes(me, source_of(log))]
    yield from ((me, parcel) for parcel in ours.parcels(me, held(me), manifests))
    yield from unsaid(me, ANNOTATIONS, line_goes)


class _FromOne:
    """What a machine takes in of what a server holds.

    A server that is sent some projects only, ``some`` by its name here, is not to say more than what is its own:

    - nothing in this machine's name, once this machine has any log of its own: neither a log nor a tag. A log that
      this machine never wrote would be a witness for where its folders are. One that has none yet, on a new disk,
      takes back what it once sent there: the logs, and the tags as the server's words.
    - nothing more of a log that is here from anywhere else. One of another machine goes on from where it came.
    - not which project anything is in.
    - that something is erased, only of a log that it was sent: it tells of the same one that is here. A log that came
      from there goes when it says that something of that is erased, all of it and without a record, for another copy
      may come from elsewhere. And nothing that is to stand in for an erased text: that is made here.

    What does come from it is noted first. It hears nothing of what is here besides: neither how much of a log that it
    may not add to, nor how long the logs about every session are.

    A server that gets everything is heard on all of it, but for an erasure of what this machine itself has not captured
    and that server does not hold either. Where it holds a log that is noted here, its copy stands in the place of what
    is here, also when it says less, and is in no doubt.
    """

    def __init__(self, ours: Store, theirs: Side, some: str | None) -> None:
        self._ours, self._theirs, self._some = ours, theirs, some
        self._me, self._them = normalize_device(ours.device), normalize_device(theirs.device)
        if some is not None and self._me == self._them:
            raise ExchangeError(f"the other side writes under the name {self._me} too: give this machine another")
        self._there: dict[str, dict[str, Held]] = {}
        self._noted = received_logs(ours.vault)
        self._here = {device: ours.logs_of(device) for device in ours.devices()}
        self._has_its_own = any((self._me, source) not in self._noted for source in self._here.get(self._me, ()))
        self._erased_there: set[tuple[str, str]] = set()  # logs that are here from there, if at all
        self.not_heard: set[bytes] = set()
        self.in_our_name: set[bytes] = set()
        self.not_theirs: set[tuple[str, str]] = set()
        self.not_erased: set[bytes] = set()
        self.erased: dict[tuple[str, bytes], None] = {}

    @cached_property
    def _reader(self) -> Reader:
        return Reader(self._ours.vault)

    def _held_there(self, device: str) -> dict[str, Held]:
        if device not in self._there:
            self._there[device] = self._theirs.held(device)
        return self._there[device]

    def parcels(self) -> Iterator[tuple[str, Parcel]]:
        """What this machine lacks and takes, of every device."""
        self._there.clear()
        for device in self._theirs.devices():
            there = self._held_there(device)
            if self._some is None:
                self._give_way(device, there)
            else:
                refused = [log for log in there if log not in _ABOUT_ALL and not self._takes(device, log)]
                ahead = (log for log in refused if not self._ours.holds(device, log, there[log]))
                more = {(device, primary_of(source_of(log))) for log in ahead}
                self.not_theirs |= more - self._erased_there
            for parcel in self._theirs.parcels(device, self._ours.as_it_stands(device, partial(self._told, device))):
                taken = Parcel(tuple(self._let_in(device, parcel)))
                self._note(device, taken)
                words = tuple(tail for tail in taken.tails if tail.log == ANNOTATIONS and self._is_ours(device))
                yield device, self._ours.news(device, Parcel(tuple(tail for tail in taken.tails if tail not in words)))
                if words:
                    yield self._them, self._ours.news(self._them, Parcel(words))

    def _is_ours(self, device: str) -> bool:
        """Whether a server that is not to speak for this machine does so."""
        return self._some is not None and normalize_device(device) == self._me

    def _takes(self, device: str, log: str) -> bool:
        """Whether a log of a session may be more of what is here, or come in, by whom it is from."""
        self._ours._paths(device, log)  # Raises for what is no log
        if self._some is None:
            return True
        is_theirs = self._is_from_there(device, source := primary_of(source_of(log)))
        may_speak = not (self._is_ours(device) and self._has_its_own)
        return is_theirs and may_speak and (device, source) not in self._erased_there

    def _is_from_there(self, device: str, source: str) -> bool:
        """Whether this server gave a log, or would, as nobody else has."""
        return source not in self._here.get(device, ()) or self._noted.get((device, source)) == self._some

    def _told(self, device: str, log: str) -> Held | None:
        """What the server is told instead of what is here of a log: what it says itself of one that it may not add to,
        and that there is nothing where it would hear that there is more. A log that it gave may have gone on here."""
        if log in _ABOUT_ALL:
            return _NOTHING if self._some is not None else None
        there = self._there[device].get(log, _NOTHING)
        if self._takes(device, log) and (self._some is None or self._ours.held_of(device, log).size <= there.size):
            return None
        return there

    def _let_in(self, device: str, parcel: Parcel) -> Iterator[Tail]:
        for tail in parcel.tails:
            if tail.log == ERASURES:
                yield replace(tail, data=b"".join(self._erases(device, tail)))
            elif tail.log == ANNOTATIONS and self._some is not None:
                yield replace(tail, data=b"".join(self._heard(device, tail)))
            elif tail.log == ANNOTATIONS or self._takes(device, tail.log):
                yield tail

    def _erases(self, device: str, tail: Tail) -> Iterator[bytes]:
        """The erasures that this server may tell of."""
        here, records = set(self._ours.said(device, ERASURES)), list(_records_of_erasures(tail))
        anew = [(line, *said) for line, said in zip(_lines(tail.data), records, strict=True) if line not in here]
        if self._some is None:
            own = {at.source for _, at, _ in anew if at.device == self._me}
            told = self._told_of_own(own) if own else {}
            for line, at, record in anew:
                if at.device != self._me or _is_in(at, record, told[at.source]):
                    self._say_what_goes(device, line, at, record)
                    yield line
                else:
                    self.not_erased.add(line)
            return
        for line, at, record in anew:
            source = primary_of(at.source)
            if self._is_from_there(at.device, source):
                self._say_what_goes(device, line, at, record)
                self._let_go(at.device, source)
            elif "erase" not in record:
                continue  # What stands in for a text that is erased here too, the vault makes itself.
            elif not (self._is_ours(device) and self._has_its_own) and self._was_sent(at, record):
                self._say_what_goes(device, line, at, record)
                yield line
            else:
                self.not_erased.add(line)

    def _say_what_goes(self, device: str, line: bytes, at: Address, record: dict) -> None:
        """Keep an erasure of what is here, and is not erased by another record already."""
        try:
            erased = self._reader.generation(replace(at, line=None)).erased
        except VaultError:
            return  # nothing of it is here, if there is a vault at all
        first, end = record.get("first_byte", 0), record.get("first_byte", 0) + record.get("bytes", 0)
        is_known = any(start <= first and end <= start + size for start, size in erased) if at.line else bool(erased)
        if "erase" in record and not is_known:
            self.erased[device, line] = None

    def _was_sent(self, at: Address, record: dict) -> bool:
        """Whether this server has a log as it is here, with all that a ``record`` erases of it."""
        log, there = log_of(at.source), self._held_there(at.device).get(log_of(at.source), _NOTHING)
        if there == _NOTHING or (at.device, primary_of(at.source)) in self._noted:
            return False
        return self._ours.holds(at.device, log, there) and self._ours.has_all_of(at, record, of=there)

    def _told_of_own(self, sources: Iterable[str]) -> dict[str, bytes]:
        """The manifests of this machine's own ``sources``, as they are here; or as the server holds them where that is
        more, as it is on a new disk: they are about to come in, and what is erased of them comes before."""
        told = {source: self._ours._read(self._me, log_of(source)) for source in sources}
        there = self._held_there(self._me)
        more = {log_of(s) for s, data in told.items() if there.get(log_of(s), _NOTHING).size > len(data)}
        if more:
            others = {log: held for log, held in there.items() if log not in more}
            tails = [tail for parcel in self._theirs.parcels(self._me, others) for tail in parcel.tails]
            told |= {
                s: b"".join(tail.data for tail in tails if tail.log == log_of(s)) for s in told if log_of(s) in more
            }
        return told

    def _let_go(self, device: str, source: str) -> None:
        """Do away with a log that is here from this server alone, which has erased something of it."""
        self._erased_there.add((device, source))
        if logs := self._ours.logs_of(device).get(source):
            self._ours.forget(device, logs)
        note_received(self._ours.vault, self._me, {(device, source): None})

    def _heard(self, device: str, tail: Tail) -> Iterator[bytes]:
        """The tags that such a server may tell of. What a newer siftd says here is not among them, for nobody can tell
        what that decides; it is still there when this one is newer."""
        refused = self._is_ours(device) and self._has_its_own
        here = {line for at in (device, self._them) for line in self._ours.said(at, ANNOTATIONS)} if refused else set()
        for line, said in zip(_lines(tail.data), _records(tail.log, tail.data), strict=True):
            if refused:
                self.in_our_name.update({line} - here)
            elif "project" in said or of_another_kind(said) is not None:
                self.not_heard.add(line)
            else:
                yield line

    def _note(self, device: str, parcel: Parcel) -> None:
        """Note, before the logs in ``parcel`` are taken in, that they are from such a server."""
        if self._some is not None:
            sources = {primary_of(source_of(tail.log)) for tail in parcel.tails if tail.log not in _ABOUT_ALL}
            note_received(self._ours.vault, self._me, {(device, source): self._some for source in sources})

    def _give_way(self, device: str, there: Mapping[str, Held]) -> None:
        """Have the copy of a server that gets everything stand in the place of what is noted here. A log that says the
        same there is in no doubt any more."""
        noted = [source for at, source in received_logs(self._ours.vault) if at == device and log_of(source) in there]
        here = self._ours.logs_of(device) if noted else {}
        for source in noted:  # A note may be here without its log, which could not be taken in.
            if any(self._ours.held_of(device, log) != there.get(log) for log in here.get(source, ())):
                self._ours.forget(device, here[source])
            note_received(self._ours.vault, self._me, {(device, source): None})


def pull(ours: Store, theirs: Side, *, sent_some: str | None = None) -> Moved:
    """Take in what ``theirs`` holds and this machine does not, of every device. From a server that is ``sent_some``
    projects only, by its name here, not all of that is taken (:class:`_FromOne`).

    A log may name a chunk that another device's erasure did away with, and is left out until that erasure is here.
    The first round brings every erasure, so the second brings those logs.
    """
    ours.tidy()
    of_them = _FromOne(ours, theirs, sent_some)
    moved = _deliver_all(of_them.parcels(), theirs, ours)
    if any(isinstance(left.why, Unexplained) for left in moved.left_out):
        moved = replace(moved, left_out=()) + _deliver_all(of_them.parcels(), theirs, ours)
    return replace(
        moved,
        not_heard=len(of_them.not_heard),
        in_our_name=len(of_them.in_our_name),
        not_theirs=len(of_them.not_theirs),
        not_erased=len(of_them.not_erased),
        erased=tuple(of_them.erased),
    )
