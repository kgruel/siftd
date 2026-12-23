"""Bringing captures from one store to another: what is missing there, and taking it in. No transport here.

A store is a vault and its annotations. A device writes only its own logs, and a log only grows. So what one store
lacks of a device is the end of some of its logs, and the chunks those ends name. Push and pull are the same
exchange with the sides swapped, and one cut short is finished by the next: nothing remembers how far it got.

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
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from rawcask import DEVICE, Address, Vault, VaultError, normalize_device

from siftd.annotations import AnnotationEvent
from siftd.capture.vault import sync_lock

if sys.version_info >= (3, 14):
    from compression import zstd
else:
    from backports import zstd

ERASURES, ANNOTATIONS = "erasures.jsonl", "annotations.jsonl"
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
    """A log as far as its last whole line: its size, and the sha256 of its bytes."""

    size: int
    sha256: str

    @classmethod
    def of(cls, data: bytes) -> Held:
        return cls(len(data), hashlib.sha256(data).hexdigest())


@dataclass(frozen=True)
class Tail:
    """The end of a log, for a store that holds ``after`` of it."""

    log: str  # ERASURES, ANNOTATIONS, or the path of a manifest in the device's folder
    after: Held
    data: bytes


@dataclass(frozen=True)
class Parcel:
    """What is sent at once: ends of logs, the chunks they name, and those of them that the sender has no more."""

    tails: tuple[Tail, ...]
    chunks: tuple[str, ...]
    absent: tuple[str, ...] = ()


@dataclass(frozen=True)
class Moved:
    """What an exchange did: the bytes that went over, and the logs that could not (see :class:`Unexplained`)."""

    size: int = 0
    left_out: tuple[tuple[str, str], ...] = ()  # (device, log)

    def __add__(self, other: Moved) -> Moved:
        return Moved(self.size + other.size, self.left_out + other.left_out)


class Side(Protocol):
    """One end of an exchange: a :class:`Store` here, or a client for one somewhere else."""

    def devices(self) -> list[str]: ...
    def held(self, device: str) -> dict[str, Held]: ...
    def parcels(self, device: str, theirs: Mapping[str, Held]) -> Iterator[Parcel]: ...
    def chunk(self, sha256: str) -> bytes: ...
    def stage(self, sha256: str, packed: bytes) -> None: ...
    def receive(self, device: str, parcel: Parcel) -> tuple[str, ...]: ...


def _whole_lines(data: bytes) -> bytes:
    return data[: data.rfind(b"\n") + 1]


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


def _named_chunks(tail: Tail) -> Iterator[str]:
    if tail.log == ANNOTATIONS:
        return
    for record in _records(tail.log, tail.data):
        if tail.log == ERASURES:
            named = [record["replacement"]] if "replace" in record else []
        else:
            named = [chunk["sha256"] for chunk in record.get("chunks", ())]
        yield from named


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

    def _logs(self, device: str) -> dict[str, bytes]:
        """Every log of ``device``, in the order to send them: a manifest may name a chunk an erasure has replaced."""
        folder = self.vault / "devices" / device
        paths = {ERASURES: folder / ERASURES}
        paths |= {p.relative_to(folder).as_posix(): p for p in sorted(folder.glob("sources/**/*.jsonl"))}
        paths[ANNOTATIONS] = self._annotation_log(device)
        logs = {log: _whole_lines(path.read_bytes()) for log, path in paths.items() if path.is_file()}
        return {log: data for log, data in logs.items() if data}

    def devices(self) -> list[str]:
        """The devices this store holds something of."""
        captured = {p.name for p in self.vault.glob("devices/*") if DEVICE.fullmatch(p.name)}
        return sorted(captured | {normalize_device(p.stem) for p in self.annotations.glob("*.jsonl")})

    def held(self, device: str) -> dict[str, Held]:
        return {log: Held.of(data) for log, data in self._logs(device).items()}

    def parcels(self, device: str, theirs: Mapping[str, Held]) -> Iterator[Parcel]:
        """What a store that holds ``theirs`` of ``device`` lacks. Of a log it has more of, there is nothing to send.

        No chunk that a parcel offers is swept from this vault before the next parcel is asked for.
        """
        tails = []
        for log, data in self._logs(device).items():
            after = theirs.get(log, Held.of(b""))
            if len(data) >= after.size:
                if Held.of(data[: after.size]) != after:
                    raise Diverged(f"{device}: {log} says something else there than here")
                if len(data) > after.size:
                    tails.append(Tail(log, after, data[after.size :]))
        batch: list[Tail] = []
        named: dict[str, None] = {}
        for i, tail in enumerate(tails):
            batch.append(tail)
            named.update(dict.fromkeys(_named_chunks(tail)))
            size = sum(len(t.data) for t in batch)
            if i + 1 == len(tails) or size >= _PARCEL_LOG_BYTES or len(named) >= _PARCEL_CHUNKS:
                with sync_lock(self.vault) if named else contextlib.nullcontext():
                    here = {sha for sha in named if self._chunk_path(sha).is_file()}
                    chunks, absent = (tuple(sha for sha in named if (sha in here) is has) for has in (True, False))
                    yield Parcel(tuple(batch), chunks, absent)
                batch, named = [], {}

    def chunk(self, sha256: str) -> bytes:
        """A chunk as it is kept, packed."""
        return self._chunk_path(sha256).read_bytes()

    def stage(self, sha256: str, packed: bytes) -> None:
        """Keep a chunk beside the vault until its log arrives, if it is what its name says."""
        self._chunk_path(sha256)
        try:
            unpacker = zstd.ZstdDecompressor()
            data = unpacker.decompress(packed, MAX_CHUNK)
        except zstd.ZstdError as exc:
            raise ExchangeError(f"chunk {sha256} arrived damaged") from exc
        if not unpacker.eof or unpacker.unused_data or hashlib.sha256(data).hexdigest() != sha256:
            raise ExchangeError(f"chunk {sha256} arrived damaged")
        self._staging.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._drop_forgotten()
        fd, name = tempfile.mkstemp(dir=self._staging, prefix=".tmp-")
        with os.fdopen(fd, "wb") as fh:
            fh.write(packed)
        os.replace(name, self._staging / f"{sha256}.zst")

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
            absent = [sha for sha in parcel.chunks if not self._chunk_path(sha).is_file()]
            if lacking := tuple(sha for sha in absent if not (self._staging / f"{sha}.zst").is_file()):
                return lacking
            for sha in absent:
                self._chunk_path(sha).parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.replace(self._staging / f"{sha}.zst", self._chunk_path(sha))
                except FileNotFoundError:
                    if not self._chunk_path(sha).is_file():  # else another exchange has just moved it in
                        raise
            os.sync()  # a log must not outlive, in a power cut, the chunks it names
            unread = self._unreadable(device, parcel)
            for tail, path in paths if not unread else ():
                _append(tail, path)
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
                            Address.parse(record["erase"] if "erase" in record else record["replace"])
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
        doubtful = [t for t in parcel.tails if t.log != ERASURES and not {*parcel.absent}.isdisjoint(_named_chunks(t))]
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


def _append(tail: Tail, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        data = fh.read()
        whole = _whole_lines(data)
        if Held.of(whole[: tail.after.size]) != tail.after or not tail.data.startswith(whole[tail.after.size :]):
            raise Diverged(f"{tail.log} has changed since it was compared")
        fh.truncate(len(whole))
        fh.write(tail.data[len(whole) - tail.after.size :])
        fh.flush()
        os.fsync(fh.fileno())


def _deliver(device: str, parcel: Parcel, chunk: Callable[[str], bytes], to: Side) -> Moved:
    """Hand ``parcel`` over, chunks first. If a log in it cannot be taken in, the others still are."""
    sent = sum(len(tail.data) for tail in parcel.tails)
    staged: set[str] = set()
    try:
        while lacking := to.receive(device, parcel):
            if staged >= set(lacking):
                raise ExchangeError(f"{device}: {len(lacking)} chunks were sent and are still not there")
            for sha in lacking:
                packed = chunk(sha)
                to.stage(sha, packed)
                staged.add(sha)
                sent += len(packed)
    except Unexplained:
        if len(parcel.tails) == 1:
            return Moved(left_out=((device, parcel.tails[0].log),))
        moved = Moved()
        for tail in parcel.tails:
            named = set(_named_chunks(tail))
            chunks, absent = (tuple(s for s in shas if s in named) for shas in (parcel.chunks, parcel.absent))
            moved += _deliver(device, Parcel((tail,), chunks, absent), chunk, to)
        return moved
    return Moved(sent)


def push(ours: Store, theirs: Side) -> Moved:
    """Send what ``theirs`` lacks of this machine's own captures, erasures and annotations.

    Raises :class:`Diverged` when the other side holds something of this machine that this machine does not: then
    the two are not one history, or this one has lost part of it.
    """
    there = theirs.held(ours.device)
    here = ours.held(ours.device)
    if ahead := [log for log, held in there.items() if held.size > here.get(log, Held.of(b"")).size]:
        raise Diverged(f"the other side holds more of {ours.device} than this machine does ({len(ahead)} logs)")
    return sum((_deliver(ours.device, p, ours.chunk, theirs) for p in ours.parcels(ours.device, there)), Moved())


def pull(ours: Store, theirs: Side) -> Moved:
    """Take in what ``theirs`` holds and this machine does not, of every device.

    A log may name a chunk that another device's erasure did away with, and is left out until that erasure is here.
    The first round brings every erasure, so the second brings those logs.
    """
    moved = Moved()
    for _ in range(2):
        moved = Moved(moved.size)
        for device in theirs.devices():
            for parcel in theirs.parcels(device, ours.held(device)):
                moved += _deliver(device, parcel, theirs.chunk, ours)
        if not moved.left_out:
            break
    return moved
