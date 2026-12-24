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
import errno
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
from functools import cache, lru_cache
from pathlib import Path
from typing import Protocol

from rawcask import DEVICE, TARGET, Address, Reader, Vault, VaultError, normalize_device
from rawcask.address import disk_name, source_name

from siftd.annotations import AnnotationEvent
from siftd.capture.vault import classify_vault_source, sync_lock

if sys.version_info >= (3, 14):
    from compression import zstd
else:
    from backports import zstd

ERASURES, ANNOTATIONS = "erasures.jsonl", "annotations.jsonl"
_ABOUT_ALL = frozenset({ERASURES, ANNOTATIONS})  # the logs that are about every session; the others are one's each
MAX_CHUNK = 1 << 28  # bytes a chunk may unpack to: one line of a log is never split, and it may hold pictures
_PARCEL_LOG_BYTES, _PARCEL_CHUNKS = 8 << 20, 64
_STAGED_FOR = 3600.0  # seconds a chunk waits for its log: an exchange given up must not keep text for good
_STAGED_AGAIN = 3  # times that chunks are sent for one parcel: an erasure that comes in meanwhile clears what waits
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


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
    """The sessions a server is meant to hold, where it is not meant to hold them all."""

    logs: Container[tuple[str, str]]  # where each is captured: the device, and the primary source in the vault
    refs: Container[str]  # the reference that tags name each by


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
        yield record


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

    def _logs(self, device: str, names: Iterable[str] | None = None) -> dict[str, bytes]:
        names = names if names is not None else self._log_names(device)
        return {log: data for log in names if (data := self._read(device, log))}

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
        return {log: Held.of(data, log) for log, data in self._logs(device).items()}

    def said(self, device: str, log: str) -> list[bytes]:
        """The lines of a log about every session."""
        return _lines(self._read(device, log))

    def parcels(self, device: str, theirs: Mapping[str, Held], names: Iterable[str] | None = None) -> Iterator[Parcel]:
        """What a store that holds ``theirs`` of ``device`` lacks: of every log, or of those in ``names``.

        Of a session's log it has more of, there is nothing to send. Of a log about every session it gets the lines
        after those it holds, or all of them when it holds others. An erasure here may sweep a chunk that a parcel
        offers before it is asked for: then :meth:`chunks` says so, and the next exchange sends what is left.
        """
        tails = []
        for log, data in self._logs(device, names).items():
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
                    parcel = Parcel(tuple(replace(t, chunks=tuple(self._read_with(device, t))) for t in batch))
                yield parcel
                batch, named = [], set()

    def _has(self, sha256: str) -> bool:
        return self._chunk_path(sha256).is_file()

    def _read_with(self, device: str, tail: Tail) -> Iterator[str]:
        """The chunks to read ``tail`` with. Of one that text was erased from, what stands in for it, also where the
        whole one is still here for another log's sake; and none for one that is erased altogether."""
        named = dict.fromkeys(_named_chunks(tail))
        if not named or not (records := self._erasures().get((device, source_of(tail.log)))):
            yield from (sha for sha in named if self._has(sha))
            return
        stand_ins: dict[str, list[str]] = {}
        for record in (json.loads(line) for _, line in records):
            if "replace" in record:
                stand_ins.setdefault(record["original"], []).append(record["replacement"])
        reader, given = Reader(self.vault), set()
        for record in _records(tail.log, tail.data):
            erased = reader.generation(Address(device, source_of(tail.log), record["generation"])).erased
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
            try:
                yield sha, self._chunk_path(sha).read_bytes()
            except FileNotFoundError as exc:
                raise ExchangeError(f"chunk {sha} is not here any more: exchange again") from exc

    def stage(self, chunks: Iterable[tuple[str, bytes]]) -> None:
        """Keep chunks beside the vault until their logs arrive, each if it is what its name says."""
        for sha, packed in chunks:
            self._chunk_path(sha)
            if not _is_chunk(sha, packed):
                raise ExchangeError(f"chunk {sha} arrived damaged")
            self._staging.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, name = tempfile.mkstemp(dir=self._staging, prefix=".tmp-")
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(packed)
                os.replace(name, self._staging / f"{sha}.zst")
            except BaseException:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(name)
                raise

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
        read here: the erasure that did away with its text has to come first. Text that is erased here already, or by
        what the parcel says, is gone when this returns; other copies of the session follow when the index does
        (:func:`siftd.capture.vault.spread_erasures`).
        """
        paths = [(tail, self._paths(device, tail.log)) for tail in parcel.tails]
        self._check(parcel)
        vault = Vault(self.vault, self.device)
        news: set[str] = set()
        with sync_lock(self.vault):
            absent = [sha for sha in parcel.chunks if not self._has(sha)]
            if lacking := tuple(sha for sha in absent if not (self._staging / f"{sha}.zst").is_file()):
                return lacking
            for sha in absent:
                self._chunk_path(sha).parent.mkdir(parents=True, exist_ok=True)
                # It stays here too until its log is in: if this is cut off, tidy() finds it
                with contextlib.suppress(FileExistsError):  # another exchange has just brought it
                    os.link(self._staging / f"{sha}.zst", self._chunk_path(sha))
            os.sync()  # a log must not outlive, in a power cut, the chunks it names
            unread = self._unreadable(device, parcel)
            for tail, kept in paths if not unread else ():
                if _append(tail, kept):
                    news.add(tail.log)
            os.sync()  # once: each by itself would wait for the disk as long as all of them
        if unread:
            for sha in absent:
                (self._staging / f"{sha}.zst").unlink(missing_ok=True)
            vault.settle(gc=True)  # nothing names the chunks that just came in
            raise unread
        if ERASURES in news:
            self._clear_staging(older_than=0)
            vault.settle(gc=True)  # also of chunks that came in for a log which then never did
        elif any((device, source_of(t.log)) in self._erasures() for t in parcel.tails if t.log not in _ABOUT_ALL):
            vault.settle()  # what is erased here may just have come in once more
        for sha in absent:
            (self._staging / f"{sha}.zst").unlink(missing_ok=True)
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

    def _check(self, parcel: Parcel) -> None:
        """Refuse a tag or an erasure that the readers of these logs would trip over, for they read them whole."""
        for tail in parcel.tails:
            if tail.log not in _ABOUT_ALL:
                continue
            records = list(_records(tail.log, tail.data))
            try:
                if tail.log == ANNOTATIONS:
                    for record in records:
                        AnnotationEvent.from_dict(record)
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

    def _unreadable(self, device: str, parcel: Parcel) -> ExchangeError | None:
        """Why the first session's log in ``parcel`` that this vault could not read cannot be taken in: each is read
        from where it goes on, with its chunks, as it would stand."""
        manifests = [tail for tail in parcel.tails if tail.log not in _ABOUT_ALL]
        if not manifests:
            return None
        with tempfile.TemporaryDirectory(prefix="siftd-parcel-") as tmp:
            trial = Vault(tmp, "check")
            (trial.root / "chunks").symlink_to((self.vault / "chunks").resolve())
            sources = {source_of(tail.log) for tail in manifests}
            erasures = {source: self._erasures().get((device, source), []) for source in sources}
            for tail in (t for t in parcel.tails if t.log == ERASURES):
                for line in _lines(tail.data):
                    if (at := _erased(json.loads(line))).device == device and at.source in sources:
                        erasures[at.source] = [*erasures[at.source], (device, line)]
            for by, line in ((by, line) for said in erasures.values() for by, line in said):
                log = trial.root / "devices" / by / ERASURES
                log.parent.mkdir(parents=True, exist_ok=True)
                with log.open("ab") as fh:
                    fh.write(line)
            for tail in manifests:
                try:
                    self._try(trial, device, tail)
                except VaultError as exc:
                    if exc.code == "chunk-missing":
                        return Unexplained(f"{device}: {tail.log} names text that is nowhere to be had")
                    return ExchangeError(f"{device}: {tail.log} is not a manifest siftd writes ({exc.code})")
                except (*_MISSHAPEN, OSError) as exc:
                    return ExchangeError(f"{device}: {tail.log} is not a manifest siftd writes ({type(exc).__name__})")
        return None

    def _try(self, trial: Vault, device: str, tail: Tail) -> None:
        path = trial.root / "devices" / device / tail.log
        path.parent.mkdir(parents=True, exist_ok=True)
        before = self._read(device, tail.log)[: tail.after.size]
        path.write_bytes(before + tail.data)
        for number, line in _new_from(_records(tail.log, before + tail.data), after=before.count(b"\n")).items():
            gen = trial.generation(Address(device, source_of(tail.log), number))
            if gen.shape == "lines":
                for _ in trial.lines(replace(gen.address, line=line)):
                    pass
            elif not gen.erased:
                trial.read(gen.address)


def _new_from(records: Iterable[dict], after: int) -> dict[int, int]:
    """The generations that the records of a manifest ``after`` so many say something of, and the line each goes on
    at. Raises ValueError unless every record goes on where the one before it ended, as ``rawcask`` writes them: what
    is erased is counted by these numbers, so with others the text of older records could be missed."""
    fresh: dict[int, int] = {}
    number, line, byte = 0, 1, 0
    for i, record in enumerate(records):
        if record["generation"] != number:
            if record["generation"] < number:
                raise ValueError(f"generation {record['generation']} after {number}")
            number, line, byte = record["generation"], 1, 0
        if i >= after:
            fresh.setdefault(number, line)
        for chunk in record["chunks"]:
            if (chunk.get("first_line") or line, chunk["first_byte"]) != (line, byte):
                raise ValueError(f"a chunk of generation {number} is out of place")
            line, byte = line + chunk.get("lines", 0), byte + chunk["bytes"]
        if (record.get("through_line", 0), record["through_byte"]) != (line - 1, byte):
            raise ValueError(f"generation {number} ends elsewhere")
    return fresh


#: What a reader of these logs runs into where a record has another shape than siftd gives it.
_MISSHAPEN = (AttributeError, KeyError, TypeError, ValueError)


def _is_chunk(sha256: str, packed: bytes) -> bool:
    """Whether ``packed`` unpacks to what ``sha256`` names, and to no more than a chunk holds: only it says how much,
    so it is unpacked a piece at a time. A chunk ends with the line that fills it, so it has a line a byte at most."""
    unpacker, digest, size, lines = zstd.ZstdDecompressor(), hashlib.sha256(), 0, 0
    try:
        while not unpacker.eof and size <= MAX_CHUNK and lines <= TARGET:
            piece = unpacker.decompress(packed, 1 << 20)
            if not piece and not unpacker.eof and unpacker.needs_input:
                return False
            packed = b""
            digest.update(piece)
            size, lines = size + len(piece), lines + piece.count(b"\n")
    except zstd.ZstdError:
        return False
    return unpacker.eof and not unpacker.unused_data and size <= MAX_CHUNK and digest.hexdigest() == sha256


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
            batch = list(of.chunks(lacking))
            sent += sum(len(packed) for _, packed in batch)
            to.stage(batch)
    except Unexplained:
        if len(parcel.tails) == 1:
            return Moved(left_out=((device, parcel.tails[0].log),))
        return sum((_deliver(device, Parcel((tail,)), of, to) for tail in parcel.tails), Moved())
    raise ExchangeError(f"{device}: {len(lacking)} chunks were sent and are still not there: exchange again")


def push(ours: Store, theirs: Side, chosen: Chosen | None = None) -> Moved:
    """Send what ``theirs`` lacks of this machine's own captures and tags, all of them or the ``chosen`` ones, and of
    every erasure that this machine knows of (:func:`offered`)."""
    return sum((_deliver(device, p, ours, theirs) for device, p in offered(ours, theirs, chosen)), Moved())


def offered(ours: Store, theirs: Side, chosen: Chosen | None = None) -> Iterator[tuple[str, Parcel]]:
    """What a :func:`push` sends, by the device whose logs they are.

    A session's log goes if it is ``chosen``, and so do its tags. An erasure goes where the log goes and where it
    already is: a server hears of it when no index knows the session any more, or when its project is no longer chosen.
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

    def tag_goes(line: bytes) -> bool:
        return chosen is None or json.loads(line)["target"] in chosen.refs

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
            if new := b"".join(line for line in lines if line not in known):
                yield device, Parcel((Tail(log, _NOTHING, new),))

    # Erasures first, others' too: this machine may have no more of a log than they left of it.
    for device in [d for d in ours.erased_by() if d != theirs.device]:
        yield from unsaid(device, ERASURES, erasure_goes)
    manifests = [log for log in here if log not in _ABOUT_ALL and goes(me, source_of(log))]
    yield from ((me, parcel) for parcel in ours.parcels(me, held(me), manifests))
    yield from unsaid(me, ANNOTATIONS, tag_goes)


def pull(ours: Store, theirs: Side) -> Moved:
    """Take in what ``theirs`` holds and this machine does not, of every device.

    A log may name a chunk that another device's erasure did away with, and is left out until that erasure is here.
    The first round brings every erasure, so the second brings those logs.
    """
    ours.tidy()
    moved = Moved()
    for _ in range(2):
        moved = replace(moved, left_out=())
        for device in theirs.devices():
            for parcel in theirs.parcels(device, ours.held(device)):
                if (news := ours.news(device, parcel)).tails:
                    moved += _deliver(device, news, theirs, ours)
        if not moved.left_out:
            break
    return moved
