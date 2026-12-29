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
import shutil
import sys
import tempfile
import threading
import time
from bisect import bisect_right
from collections.abc import Callable, Collection, Container, Iterable, Iterator, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from functools import cache, cached_property, lru_cache, partial
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple, Protocol

from rawcask import DEVICE, TARGET, Address, Chunk, Reader, Span, Vault, VaultError, normalize_device
from rawcask.address import disk_name, source_name

from siftd.annotations import (
    AnnotationEvent,
    append_annotations,
    fold_annotations,
    of_another_kind,
    parse_utc_instant,
    read_annotations,
    whole_lines,
)
from siftd.capture.vault import (
    LINE_COSTS,
    MAX_LOG,
    OWED,
    Owing,
    beside,
    classify_vault_source,
    conversation_named,
    drop_erased_beside,
    erasure_logs,
    in_bytes,
    names_and_reason,
    note_received,
    primary_of,
    received_logs,
    settle_owed,
    sync_lock,
    too_large,
)
from siftd.ids import parse_target
from siftd.paths import is_there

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
MAX_ABOUT_ALL = 1 << 26
_STAGED_FOR = 3600.0  # seconds a chunk waits for its log: an exchange given up must not keep text for good
# The most of them that wait at once, with those that are still arriving, in bytes: what the largest log there may be
# packs to at the worst. For more, some go, and whose push that breaks off sends them again.
MAX_STAGED = MAX_LOG >> 2
# Room is counted in multiples of this: no less than a disk takes for a file, be it tiny, and so much that no more files
# fit than are counted in a second.
_BLOCK = 1 << 16
_STAGED_AGAIN = 3  # times that chunks are sent for one parcel: others may need the room where they wait meanwhile
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_NAMED = re.compile(rb'"sha256"\s*:\s*"([0-9a-f]{64})"')


class ExchangeError(ValueError):
    """An exchange that cannot go on: what was sent is damaged, or belongs to something else."""


class Unexplained(ExchangeError):
    """A log names a chunk that the sender no longer has, and nothing here says that its text was erased."""


class Damaged(Unexplained):
    """A chunk that arrived is not what its name says: its file is damaged where it was, or was on the way."""


class TooLarge(ExchangeError):
    """A log says that it holds more than siftd reads, or more than can come of the chunks it names."""


class Misplaced(ExchangeError):
    """An erasure gives other bytes for its lines than they have. It harms no vault that has the text; but one that is
    sent what was left of it has nothing else to go by. It is left out by itself: ``lines`` names each that is one, by
    its sha256."""

    def __init__(self, said: str, lines: Iterable[str] = ()) -> None:
        super().__init__(said)
        self.lines = frozenset(lines)


class Diverged(ExchangeError):
    """Two stores hold different histories under one device's name."""


@dataclass(frozen=True)
class Held:
    """What a store has of a log, as far as its last whole line: the size, and the sha256 of its bytes.

    Two copies of a log about every session (``_ABOUT_ALL``) are alike when they hold the same lines.
    """

    size: int
    sha256: str
    #: As much of a session's log as has its text there, where some is lost: from there on it is to be sent again.
    whole: Held | None = field(default=None, compare=False)

    @classmethod
    def of(cls, data: bytes, log: str = "") -> Held:
        data = b"".join(sorted(set(_lines(data)))) if log in _ABOUT_ALL else data
        return cls(len(data), hashlib.sha256(data).hexdigest())


_NOTHING = Held.of(b"")


class StandIn(NamedTuple):
    """What a store reads in place of a chunk that something was erased from: the one that starts at this line."""

    generation: int
    first_line: int
    sha256: str


@dataclass(frozen=True)
class Tail:
    """The end of a log, for a store that holds ``after`` of it, or as much of it as a parcel takes. Of one about every
    session, lines that it may lack: ``after`` says how far into the sender's they stand."""

    log: str  # ERASURES, ANNOTATIONS, or the path of a manifest in the device's folder
    after: Held
    data: bytes
    #: The chunks it is read with, of those it names; and what the sender reads for the others.
    chunks: tuple[str, ...] = ()
    stand_ins: tuple[StandIn, ...] = ()


@dataclass(frozen=True)
class Parcel:
    """What is sent at once: ends of logs, each with its chunks."""

    tails: tuple[Tail, ...]

    @property
    def chunks(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(sha for tail in self.tails for sha in (*tail.chunks, *(one.sha256 for one in tail.stand_ins)))
        )


class LeftOut(NamedTuple):
    """A log that could not be sent or taken in, while the others were; or some lines of it (:class:`Misplaced`)."""

    device: str
    log: str
    why: Unexplained | TooLarge | Misplaced | Diverged


@dataclass(frozen=True)
class Moved:
    """What an exchange did, each log by its device and its name."""

    size: int = 0  # the bytes that went over
    left_out: tuple[LeftOut, ...] = ()
    logs: frozenset[tuple[str, str]] = frozenset()  # the logs that there is more of now
    erasures: int = 0  # the records of one among it
    #: What was not taken in for whose word it is: lines that say which project something is in, lines in this machine's
    #: own name, logs of sessions that are here from elsewhere, or in its name too; and erasures of what the server was
    #: not sent.
    not_heard: int = 0
    in_our_name: int = 0
    not_theirs: int = 0
    not_erased: int = 0
    #: The erasures by which something went that was here, each with the device on which it was recorded.
    erased: tuple[tuple[str, bytes], ...] = ()
    refused: tuple[tuple[str, bytes], ...] = ()  # erasures that the other side did not take: Misplaced

    @classmethod
    def of(cls, device: str, parcel: Parcel, size: int) -> Moved:
        said = sum(tail.data.count(b"\n") for tail in parcel.tails if tail.log == ERASURES)
        return cls(size, logs=frozenset((device, tail.log) for tail in parcel.tails), erasures=said)

    def __add__(self, other: Moved) -> Moved:
        return replace(
            self,
            size=self.size + other.size,
            left_out=self.left_out + other.left_out,
            logs=self.logs | other.logs,
            erasures=self.erasures + other.erasures,
            refused=self.refused + other.refused,
        )

    @property
    def said_in(self) -> frozenset[tuple[str, str]]:
        """Those of the logs that a conversation is read from, each by its device and its source."""
        return frozenset((device, source_of(log)) for device, log in self.logs if holds_conversation(log))

    @property
    def sessions(self) -> int:
        """How many conversations have a log among it, as far as the names of the logs say."""
        return len({conversation_named(source) for _, source in self.said_in})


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

    logs: AbstractSet[tuple[str, str]]  # where each is captured: the device, and the primary source in the vault
    refs: Container[str]  # the reference that tags name each by
    projects: Container[str] = ()  # the names of those it is sent
    places: Container[str] = ()  # the references of the folders and repositories that the sessions ran in or below
    #: Of each log of this machine, also of those that are not chosen, the references of what decides the project of
    #: the sessions in it: these, what sent them, and where they ran.
    about: Mapping[tuple[str, str], Collection[str]] = field(default_factory=dict)

    def may_hear(self, said: Mapping[str, object]) -> bool:
        """Whether a line of the tag log is for that server: it says something of what the server is meant to hold, and
        no line names a project that is not. What it says of a project also goes where the server knows of what it is
        about (:class:`Offer`)."""
        target, project = str(said.get("target")), said.get("project")
        if of_another_kind(said) is not None or (project is not None and project not in self.projects):
            return False
        kind, name = parse_target(target)
        return target in self.refs or target in self.places or (kind == "project" and name in self.projects)


def _is_of_a_project(said: Mapping[str, object]) -> bool:
    """Whether a line of the tag log says which project something is in, or takes that back."""
    return "project" in said and of_another_kind(said) is None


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


def holds_conversation(log: str) -> bool:
    """Whether ``log`` is the one a session is read from, and none of what stood beside it."""
    layout = classify_vault_source(source_of(log)) if log.startswith("sources/") else None
    return layout is not None and layout.holds_conversation


def words_of(remote: str) -> str:
    """The name under which the tags and erasures of a server for some projects are kept, by what it is called in this
    machine's config. What it calls itself it chooses, and that may be another's name. This ends with a dash, which no
    name of a machine does (:func:`siftd.keys.as_device`)."""
    plain = normalize_device(remote)
    return f"{plain}-" if plain == remote else f"{plain}-{hashlib.sha256(remote.encode()).hexdigest()[:12]}--"


def _are_words(device: str) -> bool:
    return device.endswith("-") and DEVICE.fullmatch(device) is not None


def device_named(name: str) -> str:
    """The device that somebody calls so, as a vault spells it: a machine, or whose :func:`words_of` it is."""
    return name if _are_words(name) else normalize_device(name)


def _is_manifest(log: str) -> bool:
    """Whether ``log`` is what a source is kept under. A source has no part that is empty, ``.`` or ``..``."""
    try:
        return log_of(Address("local", source_of(log)).source) == log
    except VaultError:
        return False


class _Erasures(NamedTuple):
    """Every record of an erasure, and whose it is, by the device and the source it is about; and the chunks that
    something else stands in for."""

    of: dict[tuple[str, str], list[tuple[str, bytes]]]
    cut: set[str]


@lru_cache(maxsize=64)
def _erasures_in(logs: tuple[tuple[Path, int, int], ...]) -> _Erasures:
    found = _Erasures({}, set())
    for path, _size, _changed in logs:
        for line in _lines(whole_lines(path.read_bytes())):
            at = _erased(record := json.loads(line))
            found.of.setdefault((at.device, at.source), []).append((path.parent.name, line))
            if "replace" in record:
                found.cut.add(str(record.get("original")))  # nothing else holds it against anything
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


def _names(line: bytes) -> tuple[list[Any], bytes]:
    """The conversations that a line of an erasure log names, and the line without them, as a server hears it that may
    not know them all. It is another line then, which stands for this one wherever both sides are compared."""
    if b"of [" in line:
        with contextlib.suppress(*_MISSHAPEN):
            record = json.loads(line)
            names, reason = names_and_reason(record.get("reason"))
            if names is not None:
                return names, json.dumps({**record, "reason": reason}).encode() + b"\n"
    return [], line


def _in_any_form(lines: Iterable[bytes]) -> set[bytes]:
    """These lines of an erasure log, and each without the conversations that it names."""
    return {form for line in lines for form in (line, _names(line)[1])}


def _is_in(at: Address, record: dict, manifest: bytes) -> bool:
    """Whether a ``manifest`` tells of all the lines that ``record`` erases, or puts something in the place of. One that
    names no lines of a log that has them, or more than there are, would hold for what comes later too. Whether they
    have the bytes that it gives for them, is asked when it is taken in (:meth:`Store.receive`)."""
    told = _generations(at.source, _records(at.source, manifest), known=0) if manifest else ()
    if (gen := next((gen for gen in told if gen.number == at.generation), None)) is None:
        return False
    if gen.shape != "lines":
        return at.line is None
    if at.line is None or at.line < 1:
        return False
    if "replace" in record:
        return at.line <= gen.lines
    return at.line + record["lines"] - 1 <= gen.lines


def _named_chunks(log: str, data: bytes) -> Iterator[str]:
    """The chunks a session's log names. A log about every session needs none."""
    for record in _records(log, data) if log not in _ABOUT_ALL else ():
        yield from (chunk["sha256"] for chunk in record.get("chunks", ()))


def _names_in(data: bytes) -> Iterator[str]:
    """The same without reading the records, for logs by the thousand."""
    return (name.decode() for name in _NAMED.findall(data))


def _stand_ins_of(device: str, parcel: Parcel) -> dict[Address, str]:
    """What whoever sent ``parcel`` reads for the chunk that starts at each of these lines."""
    return {
        Address(device, source_of(tail.log), one.generation, one.first_line): one.sha256
        for tail in parcel.tails
        if tail.log not in _ABOUT_ALL
        for one in tail.stand_ins
    }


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
        after = Held(at, before.hexdigest())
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


def _room_of(size: int) -> int:
    return max(1, -(-size // _BLOCK)) * _BLOCK


class _Room:
    """The room that is left in one folder where chunks arrive, and wait for their logs.

    Whoever writes there takes the room first, however many do so at once. So what is there is known without a look at
    the folder until it may be too much: only then is it counted, and what nobody has written to for longest goes."""

    def __init__(self) -> None:
        self._lock, self._taken = threading.Lock(), MAX_LOG  # at most; nobody has looked yet

    def take(self, size: int, folder: Path, own: str = "") -> None:
        """Room for ``size`` more in ``folder``, for the file named ``own`` there. Raises :class:`TooLarge` when that
        is too much by itself."""
        with self._lock:
            if self._taken + size > MAX_STAGED:
                self._taken = self._make_room(size, folder, own)
            self._taken += size

    @staticmethod
    def _make_room(size: int, folder: Path, own: str) -> int:
        """What is taken once there is room for ``size`` more. A sixteenth is left free besides, so that not every chunk
        that comes to a full folder has it counted again. Those that are still arriving go first, or whoever holds them
        up would have what is here whole go for them."""
        taken, others = 0, list[tuple[bool, int, int, Path]]()
        for path in folder.iterdir():
            with contextlib.suppress(FileNotFoundError):
                stat = path.stat()
                taken += _room_of(stat.st_size)
                if path.name != own and path.suffix != OWED:
                    others.append((path.suffix == ".zst", stat.st_mtime_ns, _room_of(stat.st_size), path))
        if taken + size > MAX_STAGED:
            for _, _, room, path in sorted(others):
                with contextlib.suppress(FileNotFoundError):  # it is whole just now, or was taken in
                    _give_up(path)
                taken -= room
                if taken + size <= MAX_STAGED - (MAX_STAGED >> 4):
                    break
        if taken + size > MAX_STAGED:
            raise TooLarge(f"a chunk is more than the {in_bytes(MAX_STAGED)} that may arrive at once")
        return taken


def _give_up(path: Path) -> None:
    """Do away with a file that may still be written to: it takes no room from now on, and :class:`Arriving` sees that
    it is gone. One that the vault has too stays whole there."""
    with path.open("r+b") as file:
        path.unlink()
        if not os.fstat(file.fileno()).st_nlink:
            file.truncate()


class Arriving:
    """A chunk on its way into a store: written to a file beside where it is to be, and never held. It takes its room
    before each piece. When others need that and this one is held up, it is given up, and the next piece raises
    :class:`TooLarge`. Its file is locked for as long as it goes on, by which others know it from one that was left
    behind."""

    def __init__(self, sha256: str, staged: Path, room: _Room) -> None:
        self._sha256, self._staged, self._room, self._size = sha256, staged, room, 0
        room.take(_room_of(0), staged.parent)
        fd, self._name = tempfile.mkstemp(dir=staged.parent, prefix=".tmp-")
        self._file: BinaryIO = os.fdopen(fd, "w+b")
        fcntl.flock(self._file, fcntl.LOCK_EX)

    def _still_there(self) -> None:
        if not os.fstat(self._file.fileno()).st_nlink:
            raise TooLarge("others needed the room, and this chunk was held up for longer: exchange again")

    def write(self, piece: bytes) -> None:
        self._still_there()
        more = _room_of(self._size + len(piece)) - _room_of(self._size)
        self._room.take(more, self._staged.parent, os.path.basename(self._name))
        self._size += len(piece)
        self._file.write(piece)
        self._file.flush()  # by the size of the file, others see how much room is left

    def keep(self) -> None:
        """Put it where it is to be, now that all of it is here. Raises :class:`Damaged` if it is not what its name
        says."""
        self._file.seek(0)
        is_whole = _measured(self._sha256, self._file) is not None
        self._still_there()
        if not is_whole:
            raise Damaged(f"chunk {self._sha256} arrived damaged")
        # The oldest go first, and by the system's own clock all that come within some milliseconds are as old.
        os.utime(self._file.fileno(), ns=(now := time.time_ns(), now))
        try:
            os.replace(self._name, self._staged)
        except FileNotFoundError:
            self._still_there()
            raise

    def discard(self) -> None:
        """Be done with it; what was not kept is gone."""
        self._file.close()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self._name)


@dataclass(frozen=True)
class Store:
    """The vault and the annotations of one owner on this machine. ``device`` is the name it writes under. ``unread``
    says which sessions' logs, by device and source, were found to be damaged. Chunks that arrive at once arrive in one
    object of these, which knows how much they are together."""

    vault: Path
    annotations: Path
    device: str
    unread: Callable[[], Container[tuple[str, str]]] = field(default=frozenset, repr=False, compare=False)
    _room: _Room = field(default_factory=_Room, repr=False, compare=False)

    @property
    def _staging(self) -> Path:
        return beside(self.vault)

    def _staged(self, sha256: str) -> Path:
        return self._staging / f"{sha256}.zst"

    def _chunk_path(self, sha256: str) -> Path:
        if not _SHA256.match(sha256):
            raise ExchangeError(f"not a sha256: {sha256!r:.80}")
        return self.vault / "chunks" / sha256[:2] / f"{sha256}.zst"

    def _annotation_logs(self, device: str) -> list[Path]:
        """``device``'s annotations. They go by the machine's name as it is spelled, and what is pulled of it by the
        plain form that the vault uses: where both are there, they are one log."""
        spelled = [p for p in sorted(self.annotations.glob("*.jsonl")) if device_named(p.stem) == device]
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
        if log != ERASURES and _are_words(device):
            raise ExchangeError(f"no machine is called {device!r:.80}, and so none has a session")
        return [self.vault / "devices" / device / log]

    def _read(self, device: str, log: str) -> bytes:
        # Not `Path.is_file`: before Python 3.14 it raises for a name that is too long for any disk, as a peer may send.
        here = is_there if log == ERASURES else os.path.isfile
        return b"".join(whole_lines(p.read_bytes()) for p in self._paths(device, log) if here(p))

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
        return sorted(captured | {device_named(p.stem) for p in self.annotations.glob("*.jsonl")})

    def _erasure_logs(self) -> dict[Path, os.stat_result]:
        try:
            return {p: stat for p, stat in erasure_logs(self.vault).items() if DEVICE.fullmatch(p.parent.name)}
        except FileNotFoundError:
            return {}

    def erased_by(self) -> list[str]:
        """The devices whose erasures this store holds."""
        return [p.parent.name for p in self._erasure_logs()]

    def _erasures(self) -> _Erasures:
        return _erasures_in(tuple((p, log.st_size, log.st_mtime_ns) for p, log in self._erasure_logs().items()))

    def held(self, device: str) -> dict[str, Held]:
        unread = self.unread()
        return {log: self._held(device, log, data, unread) for log, data in self._logs(device)}

    def _held(self, device: str, log: str, data: bytes, unread: Container[tuple[str, str]]) -> Held:
        whole = self._as_far_as_whole(device, log, data, unread)
        return replace(Held.of(data, log), whole=None if len(whole) == len(data) else Held.of(whole))

    def as_it_stands(self, device: str, instead: Callable[[str], Held | None]) -> Mapping[str, Held]:
        """What :meth:`held` says, but of each log when it is asked for: to be sent more of one that has just grown. Of
        one that has lost a part, as much as is whole, to be sent that again; and of a log that ``instead`` gives
        something for, that."""
        return _AsItStands(self, device, instead, self.unread())

    def _as_far_as_whole(self, device: str, log: str, data: bytes, unread: Container[tuple[str, str]]) -> bytes:
        """``data`` up to the first record of a chunk that is not here; or, in a log that was found to be damaged, is
        not what its name says. One that something was erased from may be gone for that. Of a log whose records nobody
        can read, all of it."""
        if log in _ABOUT_ALL:
            return data
        source, size = source_of(log), 0
        is_damaged = (device, primary_of(source)) in unread
        if not is_damaged and all(
            os.path.isfile(f"{self.vault}/chunks/{sha[:2]}/{sha}.zst") for sha in _names_in(data)
        ):
            return data  # as nearly always, and somebody waits
        is_here = self._is_whole if is_damaged else self._has
        is_cut = (device, source) in self._erasures().of

        @cache
        def erased(number: int) -> tuple[tuple[int, int], ...]:
            return Reader(self.vault).generation(Address(device, source, number)).erased if is_cut else ()

        with contextlib.suppress(ExchangeError, VaultError, *_MISSHAPEN):
            for line, record in zip(_lines(data), _records(log, data), strict=True):
                for chunk in record.get("chunks", ()):
                    first, end = chunk["first_byte"], chunk["first_byte"] + chunk["bytes"]
                    is_erased = any(at < end and first < at + n for at, n in erased(record["generation"]))
                    if not is_erased and not is_here(chunk["sha256"]):
                        return data[:size]
                size += len(line)
        return data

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

    def say(self, events: Iterable[AnnotationEvent]) -> None:
        """Write them in the annotations of this device."""
        append_annotations(self.annotations, self._annotation_logs(self.device)[0].stem, events)

    def heard(self, device: str, log: str) -> list[bytes]:
        """The lines of such a log that are here, and those that were not taken in (:class:`Misplaced`)."""
        refused = _refused_here(self.vault) if log == ERASURES else ()
        return self.said(device, log) + [line for of, line in refused if of == device]

    def parcels(self, device: str, theirs: Mapping[str, Held], names: Iterable[str] | None = None) -> Iterator[Parcel]:
        """What a store that holds ``theirs`` of ``device`` lacks: of every log, or of those in ``names``.

        Of a session's log it has more of, there is nothing to send. Of a log about every session it gets the lines
        after those it holds, or all of them when it holds others; or those after what ``theirs`` says it was sent of
        the log so far, which is then as with a session's: so many bytes, as they stand here. An erasure here may sweep
        a chunk that a parcel offers before it is asked for: then :meth:`chunks` says so, and the next exchange sends
        what is left.
        """
        lacking: list[tuple[str, int]] = []  # each log, and where it goes on
        for log, data in self._logs(device, names):
            after = theirs.get(log, _NOTHING)
            if log in _ABOUT_ALL:
                before = data[: after.size]
                start = after.size if after in (Held.of(before, log), Held.of(before)) else 0
                if start < len(data) and Held.of(data, log) != after:
                    lacking.append((log, start))
            elif len(data) >= after.size:
                if Held.of(data[: after.size]) != after:
                    raise Diverged(f"{device}: {log} says something else there than here")
                if len(data) > after.size:
                    lacking.append((log, after.size))
        batch: list[Tail] = []
        named: set[str] = set()
        for log, start in lacking:
            for tail in _cut(log, self._read(device, log), start):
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
            return Parcel(tuple(self._with_chunks(device, tail) for tail in tails))

    def _has(self, sha256: str) -> bool:
        return self._chunk_path(sha256).is_file()

    def _is_whole(self, sha256: str) -> bool:
        with contextlib.suppress(FileNotFoundError), self._chunk_path(sha256).open("rb") as packed:
            return _measured(sha256, packed) is not None
        return False

    def _with_chunks(self, device: str, tail: Tail) -> Tail:
        """``tail`` with the chunks to read it with. Of one that text was erased from, what stands in for it, also where
        the whole one is still here for another log's sake; and none for one that is erased altogether, or where the
        text is still owed (:func:`siftd.capture.vault.settle_owed`). Where the lines that are erased were blank, the
        chunk itself is what is left of it, and nothing else stands in for it."""
        named = dict.fromkeys(_named_chunks(tail.log, tail.data))
        if not named or (device, source_of(tail.log)) not in self._erasures().of:
            return replace(tail, chunks=tuple(filter(self._has, named)))
        reader, whole, stand_ins = Reader(self.vault), dict[str, None](), list[StandIn]()

        @cache
        def read_from(number: int) -> tuple[dict[int, str], tuple[tuple[int, int], ...]]:
            at = Address(device, source_of(tail.log), number)
            return {chunk.first_byte: chunk.sha256 for chunk in reader.read_from(at)}, reader.generation(at).erased

        for record in _records(tail.log, tail.data):
            for chunk in record.get("chunks", ()):
                (chunks, erased), first, size = read_from(record["generation"]), chunk["first_byte"], chunk["bytes"]
                sha = chunks.get(first)
                if sha is None or not self._has(sha):
                    continue
                if sha == chunk["sha256"]:
                    gone = [(at - first, at + n - first) for at, n in erased if at < first + size and first < at + n]
                    if not gone or self._is_blank(sha, gone):
                        whole[sha] = None
                else:
                    stand_ins.append(StandIn(record["generation"], chunk["first_line"], sha))
        return replace(tail, chunks=tuple(whole), stand_ins=tuple(stand_ins))

    def _is_blank(self, sha256: str, parts: Iterable[tuple[int, int]]) -> bool:
        """Whether these parts of a chunk, each from one byte to another, are blank lines and nothing else."""
        try:
            data = zstd.decompress(self._chunk_path(sha256).read_bytes())
        except (FileNotFoundError, zstd.ZstdError):
            return False
        return not any(data[max(0, first) : end].strip(b"\n") for first, end in parts)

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
        return Arriving(sha256, self._staged(sha256), self._room)

    def tidy(self) -> None:
        """Do what exchanges and erasures that were cut off still owe, and away with the chunks that they left here an
        hour ago. To be called when an exchange begins, and before the index is brought up to date."""
        settle_owed(self.vault, self.device)
        for path in (*self._staging.glob("*.zst"), *self._staging.glob(".tmp-*")):
            with contextlib.suppress(FileNotFoundError, BlockingIOError):  # gone meanwhile, or still arriving
                if path.stat().st_mtime <= time.time() - _STAGED_FOR:
                    with path.open("rb") as left:
                        fcntl.flock(left, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        path.unlink()

    def receive(self, device: str, parcel: Parcel) -> tuple[str, ...]:
        """Take ``parcel`` in, or name the chunks to :meth:`stage` first and take in nothing.

        Taking the same parcel in twice is taking it in once. Raises :class:`Unexplained` for a log that could not be
        read here: the erasure that did away with its text has to come first; and :class:`TooLarge` for one that nobody
        should have to read. Text that is erased here already, or by what the parcel says, is gone when this returns;
        other copies of the session follow when the index does (:func:`siftd.capture.vault.spread_erasures`).
        """
        paths = [(tail, self._paths(device, tail.log)) for tail in parcel.tails]
        for tail, (path, *_) in paths:
            if os.path.isdir(path) or any(map(os.path.isfile, path.parents)):
                raise ExchangeError(f"{device}: {tail.log} cannot be kept beside the logs that are here")
        self._check(device, parcel)
        for tail, kept in paths:
            if tail.log in _ABOUT_ALL and sum(p.stat().st_size for p in kept if p.is_file()) > MAX_ABOUT_ALL:
                raise TooLarge(f"{device}: {tail.log} is full, with {in_bytes(MAX_ABOUT_ALL)}")
        settle_owed(self.vault, self.device, tried=False)  # this may come again because the first time was cut off
        try:
            return self._receive(device, parcel, paths)
        except ExchangeError:
            settle_owed(self.vault, self.device, tried=False)  # another exchange was faster, after this had begun
            raise

    def _receive(self, device: str, parcel: Parcel, paths: list[tuple[Tail, list[Path]]]) -> tuple[str, ...]:
        vault, sent = Vault(self.vault, self.device), _stand_ins_of(device, parcel)
        with Owing(self.vault) as owing:
            with sync_lock(self.vault), tempfile.TemporaryDirectory(prefix="siftd-parcel-") as tmp:
                trial = Vault(tmp, "check")
                told = self._told(device, parcel, trial)
                again = {sha for tail, _ in paths if self._goes_on(device, tail) for sha in tail.chunks}
                absent = [sha for sha in parcel.chunks if not (self._is_whole if sha in again else self._has)(sha)]
                if lacking := tuple(sha for sha in absent if not self._staged(sha).is_file()):
                    return lacking
                try:
                    read_from, put_right = self._hold_against_chunks(device, parcel, told, trial, absent)
                except ExchangeError:
                    for sha in absent:
                        self._staged(sha).unlink(missing_ok=True)
                    raise
                if any(tail.log != ANNOTATIONS for tail in parcel.tails):
                    owing.note(sent)
                taken = read_from.intersection(absent)  # no log here would be read from any other
                if put_right:
                    paths = [(Tail(ERASURES, _NOTHING, put_right), self._paths(self.device, ERASURES)), *paths]
                news = self._take_in(taken, paths)
            for waiting in map(self._staged, absent):
                waiting.unlink(missing_ok=True)
            if ERASURES in news:
                vault.settle(gc=True, sent=sent)
                drop_erased_beside(vault)
            elif not taken.isdisjoint((on_record := self._erasures()).cut) or any(
                (device, source_of(t.log)) in on_record.of for t in parcel.tails if t.log not in _ABOUT_ALL
            ):
                vault.settle(sent=sent)  # what is erased here may just have come in once more
        return ()

    def waiting(self, chunks: Iterable[str]) -> int:
        """How many bytes of ``chunks`` have come, for a log that is still to be taken in."""
        size = 0
        for path in map(self._staged, chunks):
            with contextlib.suppress(FileNotFoundError):  # here already, or taken in by another exchange just now
                size += path.stat().st_size
        return size

    def _goes_on(self, device: str, tail: Tail) -> bool:
        """Whether there is more of a session's log here than where ``tail`` begins: then it is sent once more."""
        return tail.log not in _ABOUT_ALL and len(self._read(device, tail.log)) > tail.after.size

    def _take_in(self, chunks: Iterable[str], paths: list[tuple[Tail, list[Path]]]) -> set[str]:
        """Put ``chunks`` into the vault, and then the ends of logs that name them where each is kept. The logs that
        there is more of now."""
        for sha in chunks:
            self._chunk_path(sha).parent.mkdir(parents=True, exist_ok=True)
            os.replace(self._staged(sha), self._chunk_path(sha))  # also where a damaged one is
        os.sync()  # a log must not outlive, in a power cut, the chunks it names
        news = {tail.log for tail, kept in paths if _append(tail, kept)}
        os.sync()  # once: each by itself would wait for the disk as long as all of them
        return news

    def news(self, device: str, parcel: Parcel) -> Parcel:
        """``parcel`` without the lines about every session that are here already."""
        tails = []
        for tail in parcel.tails:
            if tail.log in _ABOUT_ALL:
                here = set(self.heard(device, tail.log))
                tail = replace(tail, data=b"".join(line for line in _lines(tail.data) if line not in here))
            if tail.data:
                tails.append(tail)
        return Parcel(tuple(tails))

    def _check(self, device: str, parcel: Parcel) -> None:
        """Refuse a tag or an erasure that the readers of these logs would trip over, for they read them whole; and
        each erasure that gives other bytes for its lines than they have here (:class:`Misplaced`)."""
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
                    here = Reader(self.vault) if (self.vault / "vault.json").is_file() else scratch
                    misplaced = _misplaced_in(here, ((device, line) for line in _lines(tail.data)))
            except (*_MISSHAPEN, VaultError) as exc:
                raise ExchangeError(f"{tail.log}: a record is not one siftd writes") from exc
            if misplaced:
                raise _misplaced(device, [line for _, line in misplaced], self.device)

    def _told(self, device: str, parcel: Parcel, trial: Vault) -> list[_Told]:
        """What the sessions' logs in ``parcel`` say anew, generation by generation, and they in the vault for a
        ``trial``. Raises where a log is not in the form a vault reads, where it does not go on as ``rawcask`` writes
        it, and where it says too much."""
        told: list[_Told] = []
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

    def _hold_against_chunks(
        self, device: str, parcel: Parcel, told: list[_Told], trial: Vault, staged: Collection[str]
    ) -> tuple[set[str], bytes]:
        """The chunks that ``told`` will be read from, and the erasures to be said once more for that
        (:meth:`_put_right`). Raises unless they are here, or are erased; hold what it says of
        them; and would not come to far more text than is kept of it. Each is unpacked once, however often it is named,
        and only when all of that has been found of its size.

        Of what stands in for a chunk with something erased in it, only what the sender reads there is taken, and only
        where ``rawcask`` would read it, had it nothing else: anybody can make one and say so. Those ``staged`` are to
        be read there.
        """
        erased = self._erased_of(device, parcel, {source_of(gen.log) for gen in told})
        stand_ins = _stand_ins_of(device, parcel)

        @cache
        def kept(sha256: str) -> tuple[Path, int] | None:
            path = self._staged(sha256) if sha256 in staged else self._chunk_path(sha256)
            with contextlib.suppress(FileNotFoundError):
                return path, path.stat().st_size
            return None

        said: dict[str, set[tuple[int, int | None]]] = {}  # of each chunk to read: its bytes and its lines
        new_of: dict[str, _Weighed] = {}  # by log, of the generation with the most: of them all only the last is read
        stands_in: dict[Address, list[tuple[Chunk, str]]] = {}
        for gen in told:
            at = Address(device, source_of(gen.log), gen.number)
            all_of_it, new, gone = _Weighed(), _Weighed(), erased[at.source]
            here = Reader(self.vault).read_from(at) if gen.known and gone.runs.get(gen.number) else ()
            reads = {chunk.first_line: chunk.sha256 for chunk in here}
            for i, chunk in enumerate(gen.chunks):
                if gone.whole(gen, chunk):
                    continue
                sha = chunk.sha256
                if not kept(sha):
                    place = replace(at, line=chunk.first_line or None)
                    sha = reads.get(chunk.first_line, sha) if i < gen.known else stand_ins.get(place, sha)
                if (there := kept(sha)) is None:
                    if i < gen.known:
                        continue
                    raise Unexplained(_GONE.format(device=device, log=gen.log))
                _, packed = there
                all_of_it.add(chunk, sha, packed)
                if i >= gen.known:
                    new.add(chunk, sha, packed)
                    if sha == chunk.sha256:
                        said.setdefault(sha, set()).add((chunk.bytes, chunk.lines if gen.shape == "lines" else None))
                    else:
                        stands_in.setdefault(at, []).append((chunk, sha))
            all_of_it.check(f"{device}: {gen.log}")
            new_of[gen.log] = max(new_of.get(gen.log, new), new, key=lambda weighed: weighed.says)
        _Weighed.sum(new_of.values()).check(f"what is sent of {device} at once")
        for sha, as_said in said.items():
            path, _ = kept(sha) or (self._chunk_path(sha), 0)
            with path.open("rb") as packed_chunk:
                held = _measured(sha, packed_chunk)
            if held is None or any(size != held[0] or lines not in (held[1], None) for size, lines in as_said):
                raise ExchangeError(f"{device}: a log says something else of chunk {sha} than what it holds")
        lines = [line for source in {at.source for at in stands_in} for line in erased[source].lines]
        put_right = self._hold_stand_ins(stands_in, lines, stand_ins, trial, staged)
        return {*said, *(sha for places in stands_in.values() for _, sha in places)}, put_right

    def _hold_stand_ins(
        self,
        stands_in: dict[Address, list[tuple[Chunk, str]]],
        erasures: list[tuple[str, bytes]],
        sent: dict[Address, str],
        trial: Vault,
        staged: Collection[str],
    ) -> bytes:
        """Raise unless each generation that is new, in the vault for a ``trial``, would be read from what is said to
        stand in for these chunks of it; with the erasures to be said once more for that. None is unpacked further than
        the longest chunk that it stands in for."""
        longest: dict[str, int] = {}
        for chunk, sha in itertools.chain.from_iterable(stands_in.values()):
            longest[sha] = max(longest.get(sha, 0), chunk.bytes)
        for sha, most in longest.items():
            path = self._staged(sha) if sha in staged else self._chunk_path(sha)
            with path.open("rb") as packed_chunk:
                if _measured(sha, packed_chunk, at_most=most) is None:
                    continue  # so the vault for the trial has none of it
            there = trial.root / "chunks" / sha[:2] / path.name
            there.parent.mkdir(parents=True, exist_ok=True)
            there.symlink_to(path.absolute())
        log = trial.root / "devices" / "check" / ERASURES
        log.parent.mkdir(parents=True, exist_ok=True)

        def lacking(said: Iterable[bytes]) -> Address | None:
            """The first that would not be read so, going by these erasures."""
            log.write_bytes(b"".join(said))
            for at, places in stands_in.items():
                reads = {chunk.first_line: chunk.sha256 for chunk in trial.read_from(at, sent=sent)}
                if any(reads.get(chunk.first_line) != sha for chunk, sha in places):
                    return at
            return None

        if (at := lacking(lines := [line for _, line in erasures])) is None:
            return b""
        # The sender has not heard of an erasure of a line that is still in what it sent, or took none that is misplaced
        news = self._naming_lines_with_text(erasures, stands_in, trial)
        if news and lacking(line for line in lines if line not in news) is None:
            said_again = self._put_right(news, trial, sent)
            if lacking([*lines, said_again]) is None:
                return said_again
        raise Unexplained(_GONE.format(device=at.device, log=log_of(at.source)))

    @staticmethod
    def _naming_lines_with_text(
        erasures: Iterable[tuple[str, bytes]], stands_in: dict[Address, list[tuple[Chunk, str]]], trial: Vault
    ) -> dict[bytes, list[Span]]:
        """Those of ``erasures`` that name a line which has text in what stands in for its chunk, with all that each
        names of such chunks.

        Not where the device that erased the line had this very chunk: then its record has the bytes of the line, and
        whoever sends others is not believed. It noted then what stands in for the chunk since, or nothing new where the
        line was blank. A note from before that alone may be of a disk that it lost, and the line of another text."""
        records = [(by, line, record := json.loads(line), _erased(record)) for by, line in erasures]
        noted: dict[tuple[str, Address, str], str] = {}
        for by, _, record, of in records:
            if "replace" in record:
                key = by, of, str(record.get("original"))
                noted[key] = max(noted.get(key, ""), str(record.get("when", "")))

        def had(by: str, record: dict, at: Address, chunk: Chunk) -> bool:
            last = noted.get((by, replace(at, line=chunk.first_line), chunk.sha256))
            is_blank = record["bytes"] == record["lines"]
            return last is not None and (is_blank or last >= str(record.get("when", "")))

        found: dict[bytes, list[Span]] = {}
        for at, chunk, sha in ((at, *place) for at, places in stands_in.items() for place in places):
            path = trial.root / "chunks" / sha[:2] / f"{sha}.zst"
            left = _lines(zstd.decompress(path.read_bytes())) if path.is_file() else []
            for by, line, record, of in records:
                if "erase" not in record or of.line is None or replace(of, line=None) != at:
                    continue
                if not had(by, record, at, chunk):
                    first = max(of.line, chunk.first_line)
                    end = min(of.line + record["lines"], chunk.first_line + chunk.lines)
                    if any(
                        text != b"\n" for text in left[first - chunk.first_line : max(first, end) - chunk.first_line]
                    ):
                        found.setdefault(line, []).append(Span(replace(at, line=first), end - first))
        return found

    @staticmethod
    def _put_right(erasures: Mapping[bytes, list[Span]], trial: Vault, sent: dict[Address, str]) -> bytes:
        """The same said again, with the bytes that these lines have by what is in the ``trial``, whose own erasures are
        all the others.

        An erasure names lines, and those that went by it may have been another copy's: of a log that somebody made up,
        or that gave way since (:meth:`_FromOne._give_way`). Where all the text comes in, ``rawcask`` puts such a record
        right by itself. Where another erasure left only some, that does not fit the record, and without this the log
        would be left out for good."""
        with tempfile.TemporaryDirectory(prefix="siftd-parcel-") as tmp:
            vault = Vault(shutil.copytree(trial.root, Path(tmp, "vault"), symlinks=True), trial.device)
            vault.settle(sent=sent)
            log = vault.root / "devices" / vault.device / ERASURES
            known = log.stat().st_size
            for line, spans in erasures.items():
                vault.erase_many(spans, reason=json.loads(line).get("reason", ""))
            return b"".join(line for line in _lines(log.read_bytes()[known:]) if "erase" in json.loads(line))

    def _erased_of(self, device: str, parcel: Parcel, sources: set[str]) -> dict[str, _Erased]:
        """What is erased of ``sources``, here already or by what ``parcel`` says."""
        said = {source: [*self._erasures().of.get((device, source), ())] for source in sources}
        for tail in (tail for tail in parcel.tails if tail.log == ERASURES):
            for line in _lines(tail.data):
                if (at := _erased(json.loads(line))).device == device and at.source in sources:
                    said[at.source].append((device, line))
        return {source: _Erased.of(lines) for source, lines in said.items()}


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
    the ``lines`` that say so, each with the device in whose log it is."""

    runs: dict[int, list[tuple[int, float]]]
    lines: list[tuple[str, bytes]]

    @classmethod
    def of(cls, lines: list[tuple[str, bytes]]) -> _Erased:
        found: dict[int, list[tuple[int, float]]] = {}
        for record in (record for _, line in lines if "erase" in (record := json.loads(line))):
            at = _erased(record)
            line = at.line or 0
            end = line + record["lines"] if at.line is not None else math.inf
            found.setdefault(at.generation or 0, []).append((line, end))
        runs: dict[int, list[tuple[int, float]]] = {}
        for number, spans in found.items():
            merged = runs[number] = []
            for first, end in sorted(spans):
                if merged and first <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], end))
                else:
                    merged.append((first, end))
        return cls(runs, lines)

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
    def __init__(
        self, store: Store, device: str, instead: Callable[[str], Held | None], unread: Container[tuple[str, str]]
    ) -> None:
        self._store, self._device, self._instead, self._unread = store, device, instead, unread

    def __getitem__(self, log: str) -> Held:
        if (told := self._instead(log)) is not None:
            return told
        heard = self._store.heard(self._device, log) if log == ERASURES else [self._store._read(self._device, log)]
        if data := b"".join(heard):
            held = self._store._held(self._device, log, data, self._unread)
            return held.whole or held
        raise KeyError(log)

    def __iter__(self) -> Iterator[str]:
        there = {log: None for log, _ in self._store._logs(self._device)}
        return iter({ERASURES: None, **there} if self._store.heard(self._device, ERASURES) else there)

    def __len__(self) -> int:
        return sum(1 for _ in self)


_GONE = "{device}: some of the text of {log} is gone, and nothing that is erased there explains it"

#: What a reader of these logs runs into where a record has another shape than siftd gives it.
_MISSHAPEN = (AttributeError, KeyError, TypeError, ValueError)


def _measured(sha256: str, packed: BinaryIO, at_most: int = MAX_CHUNK) -> tuple[int, int] | None:
    """How many bytes and lines the chunk ``sha256`` holds; None when ``packed`` does not unpack to it, or to more than
    it may hold. Only it says how much, so it is unpacked a piece at a time, and no piece is kept. A chunk ends with
    the line that fills it, so it has a line a byte at most."""
    unpacker, digest, size, lines, last = zstd.ZstdDecompressor(), hashlib.sha256(), 0, 0, b""
    try:
        while not unpacker.eof and size <= at_most and lines <= TARGET:
            more = packed.read(1 << 20) if unpacker.needs_input else b""
            if unpacker.needs_input and not more:
                return None
            piece = unpacker.decompress(more, 1 << 20)
            digest.update(piece)
            size, lines, last = size + len(piece), lines + piece.count(b"\n"), piece[-1:] or last
    except zstd.ZstdError:
        return None
    if not unpacker.eof or unpacker.unused_data or packed.read(1) or size > at_most or digest.hexdigest() != sha256:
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
        whole = whole_lines(fh.read())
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


def _misplaced_in(here: Reader, erasures: Iterable[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    """Those of ``erasures``, lines in the log of a device, that are :class:`Misplaced` by what is ``here``."""
    said = ((one, json.loads(one[1])) for one in erasures)
    spans = [
        (one, Span(at, record["lines"]), record["first_byte"], record["bytes"])
        for one, record in said
        if "erase" in record and (at := _erased(record)).line is not None
    ]
    # The very ones that were given: another record may name the same lines, with their bytes.
    found = {id(span) for span in here.misplaced((span, at, size) for _, span, at, size in spans)}
    return [one for one, span, *_ in spans if id(span) in found]


def _misplaced(device: str, lines: list[bytes], by: str) -> Misplaced:
    """That these ``lines`` of an erasure log are left out, as they are misplaced on the side that writes as ``by``."""
    first, there = _erased(json.loads(lines[0])), f"on {by}" if by else "here"
    if len(lines) == 1:
        said = f"an erasure in the name of {device} gives other bytes for {first} than are {there}"
    else:
        said = f"{len(lines):,} erasures in the name of {device} give other bytes than are {there}, one for {first}"
    return Misplaced(said, map(_name_of, lines))


def _name_of(line: bytes) -> str:
    return hashlib.sha256(line).hexdigest()


#: Beside a vault: the erasures that exchanges left out as :class:`Misplaced`, each with whose log it is in, by the name
#: of the server that did not take them, or "" where this vault did not. An exchange reads there what it need not ask
#: for again. Without the file it asks once more: so no backup holds it, and what does not fit is asked for each time.
REFUSED = "refused.json"
MAX_REFUSED = 1 << 24


def _refused_by(vault: Path) -> dict[str, list[tuple[str, bytes]]]:
    try:
        noted = json.loads((beside(vault) / REFUSED).read_bytes())
        return {by: [(of, line.encode("utf-8", "surrogateescape")) for of, line in noted[by]] for by in noted}
    except (FileNotFoundError, *_MISSHAPEN):
        return {}


def _refused_here(vault: Path) -> list[tuple[str, bytes]]:
    """Those that this vault did not take, and would not take now: another copy may have come in the place of the text
    that they were held against (:meth:`_FromOne._give_way`), and they after it."""
    if not (noted := _refused_by(vault).get("")):
        return []
    logs = {device: vault / "devices" / device / ERASURES for device, _ in noted}
    said = {(of, line) for of, log in logs.items() if log.is_file() for line in _lines(whole_lines(log.read_bytes()))}
    return _misplaced_in(Reader(vault), (one for one in noted if one not in said))


def _note_refused(vault: Path, by: str, refused: Iterable[tuple[str, bytes]]) -> None:
    """Have ``refused``, from now on, be all that ``by`` did not take."""
    some, size = list[tuple[str, bytes]](), 0
    for device, line in refused:
        if (size := size + len(line)) <= MAX_REFUSED:
            some.append((device, line))
    if some == _refused_by(vault).get(by, []):
        return
    noted = {**_refused_by(vault), by: some}
    said = {by: [(of, line.decode("utf-8", "surrogateescape")) for of, line in noted[by]] for by in noted}
    (folder := beside(vault)).mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=folder, prefix=".tmp-")
    with os.fdopen(fd, "w") as file:
        json.dump(said, file)
    os.replace(name, folder / REFUSED)


def erasures_left_out(vault: Path) -> Iterator[LeftOut]:
    """The erasures that were not taken into ``vault``, or by a server that it was pushed to last, for ``siftd doctor``:
    those in the name of a device in one."""
    for by, refused in {**_refused_by(vault), "": _refused_here(vault)}.items():
        yield from _left_out(by, refused)


def _left_out(by: str, refused: Iterable[tuple[str, bytes]]) -> Iterator[LeftOut]:
    lines: dict[str, list[bytes]] = {}
    for device, line in refused:
        lines.setdefault(device, []).append(line)
    return (LeftOut(device, ERASURES, _misplaced(device, said, by)) for device, said in lines.items())


def _without(parcel: Parcel, lines: Container[str]) -> tuple[Parcel, list[bytes]]:
    """``parcel`` without the erasures that these are the names of, and those."""
    tails, out = [], list[bytes]()
    for tail in parcel.tails:
        if tail.log == ERASURES:
            said = _lines(tail.data)
            out += [line for line in said if _name_of(line) in lines]
            tail = replace(tail, data=b"".join(line for line in said if _name_of(line) not in lines))
        if tail.data:
            tails.append(tail)
    return Parcel(tuple(tails)), out


def _deliver(device: str, parcel: Parcel, of: Side, to: Side) -> Moved:
    """Hand ``parcel`` over. If a log in it cannot be taken in, the others still are; and of the erasures in it all
    those that are not :class:`Misplaced`."""
    moved = Moved()
    while parcel.tails:
        try:
            return moved + _hand_over(device, parcel, of, to)
        except (Unexplained, TooLarge, Misplaced) as exc:
            rest, refused = _without(parcel, exc.lines) if isinstance(exc, Misplaced) else (parcel, [])
            if refused:
                parcel, moved = rest, moved + Moved(refused=tuple((device, line) for line in refused))
                continue
            if len(parcel.tails) > 1:
                return moved + _deliver_all(((device, Parcel((tail,))) for tail in parcel.tails), of, to)
            log = parcel.tails[0].log
            why = Damaged(f"{device}: a part of {log} is damaged: {exc}") if isinstance(exc, Damaged) else exc
            return moved + Moved(left_out=(LeftOut(device, log, why),))
    return moved


def _hand_over(device: str, parcel: Parcel, of: Side, to: Side) -> Moved:
    """Send ``parcel``, chunks first."""
    sent = sum(len(tail.data) for tail in parcel.tails)

    def counted(chunks: Iterable[tuple[str, bytes]]) -> Iterator[tuple[str, bytes]]:
        nonlocal sent
        for sha, packed in chunks:
            sent += len(packed)
            yield sha, packed

    for _ in range(_STAGED_AGAIN + 1):
        if not (lacking := to.receive(device, parcel)):
            return Moved.of(device, parcel, sent)
        for some in itertools.batched(lacking, _PARCEL_CHUNKS):
            to.stage(counted(of.chunks(some)))  # one by one: together they may be more than fits in memory
    raise TooLarge(f"{len(lacking)} of its chunks were sent and are not there any more: exchange again")


def _deliver_all(parcels: Iterable[tuple[str, Parcel] | LeftOut], of: Side, to: Side) -> Moved:
    """Hand each over in turn. Of a log that was left out, what comes after it is left out too."""
    moved = Moved()
    for one in parcels:
        if isinstance(one, LeftOut):
            moved += Moved(left_out=(one,))
            continue
        device, parcel = one
        out = {left.log for left in moved.left_out if left.device == device}
        if tails := tuple(tail for tail in parcel.tails if tail.log not in out):
            moved += _deliver(device, Parcel(tails), of, to)
    return moved


def push(ours: Store, theirs: Side, chosen: Chosen | None = None) -> Moved:
    """Send what ``theirs`` lacks of this machine's own captures and tags, all of them or the ``chosen`` ones, and of
    every erasure that this machine knows of (:class:`Offer`)."""
    return Offer(ours, theirs).push(chosen)


class Then(NamedTuple):
    """What the other side has once it was sent something."""

    logs: frozenset[tuple[str, str]]  # each by its device and its source
    said: list[AnnotationEvent]  # of which project a thing is in, by this machine
    heard: list[AnnotationEvent]  # the same, and what it says that others said of that
    #: Those of the logs that went on here since: how long the manifest of each source is there, its own and those of
    #: what stands beside it.
    before: Mapping[tuple[str, str], Mapping[str, int]]
    otherwise: frozenset[tuple[str, str]]  # those of which it has something that is not here
    erased: frozenset[tuple[str, str]]  # those that something was erased of there and not here


class Offer:
    """What this machine and the other side have of each other's, and what goes there by that. The other side is asked
    once, however often it is asked here what would go with other sessions ``chosen``.

    A session's log goes if it is ``chosen``, and so do its tags and what is said of its project
    (:meth:`Chosen.may_hear`). An erasure goes where the log goes and where it already is: a server hears of it when no
    index knows the session any more, or when its project is no longer chosen. So does the last word on the project of
    a session, whether that is about itself or about where it ran; and the other side shall have the session where it
    is here, or in none that it knows. Who said it may have said it on another machine, or name a project that the
    other side is not to hear of. So this machine says it too, with ``say`` in its own log, where that has no such line
    yet: by the same person and at the same time, and without that name. It is the last word nowhere that it was not
    before. A log that came from a server that is sent some projects goes nowhere: only that server says that it is
    this machine's. Nor does one that ``stays``, by its device and its source, whatever the other side has of it.
    Of anything else the other side hears nothing, not even in what it is asked: only about devices it names itself.

    A log of which the other side holds as much or less, but something else, is left out with all that stands beside it,
    and so is what was erased of these: the lines that this names are others there. Raises :class:`Diverged` when the
    other side holds more of a session's log than this machine does: then the two are not one history, or this one has
    lost part of it.
    """

    def __init__(self, ours: Store, theirs: Side, stays: Callable[[], Container[tuple[str, str]]] = tuple) -> None:
        self._ours, self._theirs, self._me = ours, theirs, ours.device
        if normalize_device(self._me) == normalize_device(theirs.device):
            raise ExchangeError(f"the other side writes under the name {self._me} too: give this machine another")
        self._named = {self._me, *theirs.devices()}
        self._there: dict[str, dict[str, Held]] = {}
        self._lines_there: dict[str, dict[str, set[bytes]]] = {}
        self._noted = {source for device, source in received_logs(ours.vault) if device == self._me}
        self._refused = {*_refused_by(ours.vault).get(normalize_device(theirs.device), ())}
        self._mine = ours.held(self._me)
        self.staying = stays()  # by the logs that there were by then, for no other one goes

    def push(self, chosen: Chosen | None) -> Moved:
        moved = _deliver_all(self.parcels(chosen, say=self._ours.say), self._ours, self._theirs)
        _note_refused(self._ours.vault, by := normalize_device(self._theirs.device), moved.refused)
        return replace(moved, left_out=(*moved.left_out, *_left_out(by, moved.refused)))

    @property
    def name(self) -> str:
        """What the other side calls itself."""
        return self._theirs.device

    def held(self, device: str) -> dict[str, Held]:
        """What the other side has of ``device``."""
        if device not in self._there:
            self._there[device] = self._theirs.held(device) if device in self._named else {}
        return self._there[device]

    def may_go(self, source: str) -> bool:
        """Whether the log of a session of this machine may go: not one that only a server says is, or that stays."""
        return (primary := primary_of(source)) not in self._noted and (self._me, primary) not in self.staying

    def _that_may_go(self, logs: Mapping[str, Held]) -> dict[str, Held]:
        return {log: at for log, at in logs.items() if log not in _ABOUT_ALL and self.may_go(source_of(log))}

    @cached_property
    def _here(self) -> dict[str, Held]:
        """The logs that go, where they are chosen."""
        return self._that_may_go(self._mine)

    @cached_property
    def _captured(self) -> frozenset[tuple[str, str]]:
        """The same, each by its device and its source."""
        return frozenset((self._me, source_of(log)) for log in self._here)

    @cached_property
    def _apart(self) -> set[str]:
        """The sessions of which the other side has something else than is here."""
        both = ((log, there) for log, there in self.held(self._me).items() if self._here.get(log, there) != there)
        return {primary_of(source_of(log)) for log, there in both if not self._ours.holds(self._me, log, there)}

    @cached_property
    def _otherwise(self) -> frozenset[tuple[str, str]]:
        """The logs of sessions of which the other side does not have what is here, or not all the text of it, each by
        its device and source."""
        logs = [(device, log, at) for device in self._named for log, at in self.held(device).items()]
        those = (
            (device, log)
            for device, log, at in logs
            if log not in _ABOUT_ALL and (at.whole is not None or self._held_here(device, log) != at)
        )
        return frozenset((device, primary_of(source_of(log))) for device, log in those)

    @cached_property
    def _behind(self) -> dict[tuple[str, str], dict[str, int]]:
        """Those of which it has just what was here once."""
        there: dict[tuple[str, str], dict[str, Held]] = {at: {} for at in self._otherwise}
        for device in {device for device, _ in there}:
            for log, held in self.held(device).items():
                if log not in _ABOUT_ALL and (at := (device, primary_of(source_of(log)))) in there:
                    there[at][log] = held
        return {
            at: {source_of(log): held.size for log, held in logs.items()}
            for at, logs in there.items()
            if all(held.whole is None and self._ours.holds(at[0], log, held) for log, held in logs.items())
        }

    def _held_here(self, device: str, log: str) -> Held:
        its_own = self._here.get(log) if device == self._me else None
        return its_own or self._ours.held_of(device, log)

    def _said_there(self, device: str) -> dict[str, set[bytes]]:
        if device not in self._lines_there:
            manifests = {log: there for log, there in self.held(device).items() if log not in _ABOUT_ALL}
            said = self._lines_there[device] = {log: set() for log in _ABOUT_ALL}
            if all(self._ours.held_of(device, log) == self.held(device).get(log, _NOTHING) for log in said):
                said.update({log: set(self._ours.said(device, log)) for log in said})  # nobody has to be asked
                return said
            for tail in (tail for parcel in self._theirs.parcels(device, manifests) for tail in parcel.tails):
                if tail.log in _ABOUT_ALL:  # A long one comes in several parcels.
                    said[tail.log].update(_lines(tail.data))
        return self._lines_there[device]

    @cached_property
    def _erased_there(self) -> frozenset[str]:
        """The sessions of this machine that something was erased of on the other side: a new disk does not take those
        from a server that is sent some projects (:meth:`_FromOne._erases`), and is not behind for that."""
        return frozenset(source for _, (device, source) in self._erasures_there if device == self._me)

    @cached_property
    def _erasures_there(self) -> list[tuple[bytes, tuple[str, str]]]:
        """Each line of an erasure that the other side has, and the log it is about, by its device and its source."""
        lines = sorted({line for device in self._named for line in self._said_there(device)[ERASURES]})
        told = _records_of_erasures(Tail(ERASURES, _NOTHING, b"".join(lines))) if lines else ()
        return [(line, (at.device, primary_of(at.source))) for line, (at, _) in zip(lines, told, strict=True)]

    @cached_property
    def _erased_only_there(self) -> frozenset[tuple[str, str]]:
        """The logs that something was erased of there and not here."""
        here = _in_any_form(line for device in self._ours.erased_by() for line in self._ours.said(device, ERASURES))
        return frozenset(at for line, at in self._erasures_there if line not in here)

    @cached_property
    def _placed_there(self) -> frozenset[str]:
        """What the other side has a line about that says which project it is in: one that this machine holds too, for
        whoever makes one up is told nothing."""
        both = (self._said_there(d)[ANNOTATIONS].intersection(self._ours.said(d, ANNOTATIONS)) for d in self._named)
        return frozenset(said["target"] for lines in both for said in map(json.loads, lines) if "project" in said)

    @cached_property
    def _heard_there(self) -> list[AnnotationEvent]:
        """What the other side has been told of which project a thing is in, by whatever machine. What makes no sense
        it leaves out itself, once it reads that."""
        heard = list[AnnotationEvent]()
        for line in {line for device in self._named for line in self._said_there(device)[ANNOTATIONS]}:
            with contextlib.suppress(*_MISSHAPEN):
                record = json.loads(line)
                if _is_of_a_project(record):
                    parse_target((said := AnnotationEvent.from_dict(record)).target)
                    parse_utc_instant(said.at)
                    heard.append(said)
        return heard

    @cached_property
    def _said_here(self) -> dict[bytes, dict]:
        """The lines of this machine's own annotations, each with its record."""
        return {line: json.loads(line) for line in self._ours.said(self._me, ANNOTATIONS)}

    @cached_property
    def _said_of_projects(self) -> list[AnnotationEvent]:
        """What anybody said here of which project a thing is in."""
        return [ev for ev in read_annotations(self._ours.annotations) if ev.tag is None]

    @cached_property
    def there(self) -> frozenset[tuple[str, str]]:
        """The logs that the other side has, each by its device and its source."""
        logs = ((device, log) for device in self._named for log in self.held(device) if log not in _ABOUT_ALL)
        return frozenset((device, source_of(log)) for device, log in logs)

    def then_there(self, chosen: Chosen) -> Then:
        """What the other side has once it has all that is ``chosen``."""
        words = (json.loads(line) for line in self._words_for(chosen))
        said = [AnnotationEvent.from_dict(record) for record in words if _is_of_a_project(record)]
        going = self._captured & chosen.logs
        not_as_here = self._otherwise - {at for at in going if at[1] not in self._apart}
        before = {at: self._behind[at] for at in not_as_here if at in self._behind}
        return Then(
            logs=self.there | going,
            said=said,
            heard=[*said, *self._heard_there],
            before=before,
            otherwise=not_as_here - before.keys(),
            erased=self._erased_only_there,
        )

    def parcels(
        self, chosen: Chosen | None = None, *, say: Callable[[Iterable[AnnotationEvent]], None] | None = None
    ) -> Iterator[tuple[str, Parcel] | LeftOut]:
        """What a push sends, by the device whose logs they are, and what it has to leave out."""
        me, here = self._me, self._here
        ahead = [
            log for log, there in self._that_may_go(self.held(me)).items() if there.size > here.get(log, _NOTHING).size
        ]
        if ahead := [
            log
            for log in ahead
            if log in here or chosen is None or primary_of(source_of(log)) not in self._erased_there
        ]:
            raise Diverged(f"the other side holds more of {me} than this machine does ({len(ahead)} logs)")

        def goes(device: str, source: str) -> bool:
            return chosen is None or (device, primary_of(source)) in chosen.logs

        def erasure_goes(line: bytes) -> bool:
            at = _erased(json.loads(line))
            if at.device == me and primary_of(at.source) in self._apart:
                return False
            is_sent = at.device == me and goes(at.device, at.source)
            return chosen is None or is_sent or log_of(at.source) in self.held(at.device)

        def told(device: str, line: bytes) -> bytes:
            """A line of an erasure as it goes: without the conversations that it names, where the other side does not
            have all of the log that they were in, nor is meant to hold them. What it was told once it is told again."""
            names, bare = _names(line)
            if chosen is None or not names:
                return line
            at = _erased(json.loads(line))
            log, there = log_of(at.source), self._said_there(device)[ERASURES]
            knows = self.held(at.device).get(log) == self._held_here(at.device, log)
            as_is = line in there or (bare not in there and (knows or all(ref in chosen.refs for ref in names)))
            return line if as_is else bare

        for source in (source for source in sorted(self._apart) if goes(me, source)):
            yield LeftOut(me, log_of(source), Diverged(f"{me}: {source} is something else there than here"))
        # Erasures first, others' too: this machine may have no more of a log than they left of it.
        for device in self._ours.erased_by():
            erasures = [told(device, line) for line in self._ours.said(device, ERASURES) if erasure_goes(line)]
            yield from self._unsaid(device, ERASURES, erasures)
        manifests = [log for log in here if goes(me, source_of(log)) and primary_of(source_of(log)) not in self._apart]
        whole = {log: there.whole or there for log, there in self.held(me).items()}
        yield from ((me, parcel) for parcel in self._ours.parcels(me, whole, manifests))
        words = self._ours.said(me, ANNOTATIONS) if chosen is None else self._words_for(chosen, say)
        yield from self._unsaid(me, ANNOTATIONS, words)

    def _unsaid(self, device: str, log: str, lines: list[bytes]) -> Iterator[tuple[str, Parcel]]:
        """The lines of a log about every session that are for the other side and that it lacks. Of what it wrote itself
        it lacks some when it was put back from an older backup: this machine says that again, under its own name. It is
        offered again what it did not take, and only that where it holds the rest."""
        there = self.held(device).get(log, _NOTHING)
        if lines and Held.of(b"".join(lines), log) != there:
            says = self._me if device == normalize_device(self._theirs.device) else device
            known = {line for line in lines if (says, line) not in self._refused}
            if Held.of(b"".join(known), log) != there:
                those = (name for name in {device, says} if log in self.held(name))
                known = {line for name in those for line in self._said_there(name)[log]}
            for tail in _cut(log, b"".join(line for line in lines if line not in known)):
                yield says, Parcel((tail,))

    def _words_for(self, chosen: Chosen, say: Callable[[Iterable[AnnotationEvent]], None] | None = None) -> list[bytes]:
        """The lines of this machine's annotations for a server that is meant to hold the ``chosen`` sessions, with what
        this machine is to ``say`` for that first."""
        # What the project of each session goes by that the other side has of this machine, as it is here, or is sent
        # now: about one that it makes up it is told nothing.
        has = {primary_of(source_of(log)) for log, at in self.held(self._me).items() if log in self._here and at.size}
        has -= self._apart
        told_of = {ref for at, refs in chosen.about.items() if at[1] in has or at in chosen.logs for ref in refs}
        were_chosen = {ev.target for ev in self._said_of_projects if ev.project in chosen.projects}

        def goes(record: dict) -> bool:
            if chosen.may_hear(record):
                return True
            if not _is_of_a_project(record) or not (record["project"] is None or record["project"] in chosen.projects):
                return False
            target = record["target"]
            return target in told_of or (target in were_chosen and target in self._placed_there)

        its_own = {AnnotationEvent.from_dict(record) for record in self._said_here.values() if _is_of_a_project(record)}
        last = (
            ev if ev.project is None or ev.project in chosen.projects else ev.without_the_name()
            for ev in fold_annotations(self._said_of_projects).values()
        )
        new = [ev for ev in last if ev not in its_own and goes(ev.to_dict())]
        if new and say is not None:
            say(new)
        return [*(line for line, record in self._said_here.items() if goes(record)), *(ev.to_json_line() for ev in new)]


class _FromOne:
    """What a machine takes in of what a server holds.

    A server that is sent some projects only, ``some`` by its name here, is not to say more than what is its own:

    - nothing in this machine's name, once this machine has any log of its own: neither a log nor a tag. A log that
      this machine never wrote would be a witness for where its folders are. One that has none yet, on a new disk,
      takes back what it once sent there.
    - nothing more of a log that is here from anywhere else. One of another machine goes on from where it came.
    - not which project anything is in.
    - that something is erased, only of a log that it was sent: it tells of the same one that is here. A log that came
      from there goes when it says that something of that is erased, all of it and without a record, for another copy
      may come from elsewhere. And nothing that is to stand in for an erased text: that would be read here also in
      place of what another copy has.

    What does come from it is noted first. Its tags and erasures are kept as its own words (:func:`words_of`), whichever
    machine it says they are of, and an erasure goes on to other servers as such. It hears nothing of what is here
    besides: neither how much of a log that it may not add to, nor how long the logs about every session are.

    A server that gets everything is heard on all of it. What this machine has yet to capture none of them erases: the
    vault passes over the numbers that an erasure names. Where it holds a log that is noted here, its copy stands in the
    place of what is here, also when it says less, and is in no doubt.
    """

    def __init__(self, ours: Store, theirs: Side, some: str | None) -> None:
        self._ours, self._theirs, self._some = ours, theirs, some
        self._me, self._them = normalize_device(ours.device), normalize_device(theirs.device)
        if some is not None and self._me == self._them:
            raise ExchangeError(f"the other side writes under the name {self._me} too: give this machine another")
        self._them = self._them if some is None else words_of(some)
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
                words = tuple(tail for tail in taken.tails if self._some is not None and tail.log in _ABOUT_ALL)
                if words:
                    yield self._them, self._ours.news(self._them, Parcel(words))
                yield device, self._ours.news(device, Parcel(tuple(tail for tail in taken.tails if tail not in words)))

    def _is_ours(self, device: str) -> bool:
        """Whether a server that is not to speak for this machine does so."""
        return self._some is not None and device == self._me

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
            elif tail.log == ANNOTATIONS:
                yield tail
            elif tail.stand_ins and self._some is not None and self._takes(device, tail.log):
                # Something of it is erased there, and here by a word that was heard before
                self._let_go(device, primary_of(source_of(tail.log)))
            elif self._takes(device, tail.log):
                yield tail

    def _erases(self, device: str, tail: Tail) -> Iterator[bytes]:
        """The erasures that this server may tell of."""
        here, records = _in_any_form(self._said_here(device, ERASURES)), list(_records_of_erasures(tail))
        anew = [(line, *said) for line, said in zip(_lines(tail.data), records, strict=True) if line not in here]
        for line, at, record in anew:
            source = primary_of(at.source)
            if self._some is None:
                self._say_what_goes(device, line, at, record)
                yield line
            elif self._is_from_there(at.device, source):
                self._say_what_goes(self._them, line, at, record)
                self._let_go(at.device, source)
            elif "erase" not in record:
                continue  # What stands in for a text that is erased here too, the vault makes itself.
            elif not (self._is_ours(device) and self._has_its_own) and self._was_sent(at, record):
                self._say_what_goes(self._them, line, at, record)
                yield line
            else:
                self.not_erased.add(line)

    def _said_here(self, device: str, log: str) -> set[bytes]:
        """The lines of a log about every session that are here of ``device``, or as the words of a server that is not
        to speak for it."""
        whose = {device} if self._some is None else {device, self._them}
        return {line for at in whose for line in self._ours.heard(at, log)}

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
        return self._ours.holds(at.device, log, there) and _is_in(
            at, record, self._ours._read(at.device, log)[: there.size]
        )

    def _let_go(self, device: str, source: str) -> None:
        """Do away with a log that is here from this server alone, which has erased something of it."""
        self._erased_there.add((device, source))
        if logs := self._ours.logs_of(device).get(source):
            self._ours.forget(device, logs)
        note_received(self._ours.vault, self._me, {(device, source): None})

    def _heard(self, device: str, tail: Tail) -> Iterator[bytes]:
        """The tags that such a server may tell of. What a newer siftd says here is not among them, for nobody can tell
        what that decides; it is still there when this one is newer."""
        refused, here = self._is_ours(device) and self._has_its_own, self._said_here(device, ANNOTATIONS)
        for line, said in zip(_lines(tail.data), _records(tail.log, tail.data), strict=True):
            if line in here:
                continue
            if refused:
                self.in_our_name.add(line)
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
    not_taken = {(left.device, left.log) for left in moved.left_out}
    refused = dict.fromkeys((*_refused_here(ours.vault), *moved.refused))
    _note_refused(ours.vault, "", refused)
    return replace(
        moved,
        left_out=(*moved.left_out, *_left_out("", refused)),
        not_heard=len(of_them.not_heard),
        in_our_name=len(of_them.in_our_name),
        not_theirs=len({conversation_named(source) for _, source in of_them.not_theirs}),
        not_erased=len(of_them.not_erased),
        erased=tuple(one for one in of_them.erased if (one[0], ERASURES) not in not_taken and one not in refused),
    )
