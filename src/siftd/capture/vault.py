"""Collector envelope bridging ``rawcask`` and ``harnesslog``.

Layout: ``<harness>/<source_id>`` (lines, a :mod:`~siftd.capture.journal`, or a blob),
``.../side/<role>[/<name>]`` (blobs),
and ``.../facts.json`` (harness facts, host facts, identity_path, side_manifest, source_path).
What ``siftd db import`` took out of ``siftd.db`` lies beside them, a blob for each conversation
(:func:`siftd.ids.imported_source`).
Sync holds shared ``flock -s`` on ``vault.json`` (:func:`sync_lock`).
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import weakref
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, tzinfo
from itertools import chain, islice
from pathlib import Path, PurePath
from types import MappingProxyType
from typing import Any, BinaryIO, Literal, NamedTuple
from urllib.parse import quote, unquote

from harnesslog import (
    Bundle,
    Harness,
    Line,
    SideCache,
    discover,
    parse_zone,
    read_facts,
    records,
    said_again,
    zone,
)
from harnesslog.decoders import HARNESSES
from harnesslog.records import Session
from rawcask import TARGET, Address, Chunk, Erased, Generation, Pass, Reader, Span, Vault, VaultError, normalize_device
from rawcask import Line as VaultLine
from rawcask.address import disk_name

from siftd.capture import opencode
from siftd.capture.host import Git, HostFacts
from siftd.capture.journal import (
    BEGUN_ANEW,
    capture_journal,
    journaled,
    naming_lines,
    read_lines,
    said_lines,
    unnamed_lines,
)
from siftd.ids import (
    OLD_KINDS,
    OLD_MORE,
    OLD_NAMES,
    OLD_ROWS,
    canonical_sid,
    clean_remote,
    imported_ref,
    imported_source,
    parse_session_ref,
    session_ref,
)
from siftd.paths import has_anything, is_there, local_tz
from siftd.progress import Step, each, nobody

IDLE_AFTER = 900.0  # seconds without a word before the end of a log is captured too
ENVELOPE_VERSION = 1
#: The most that is read of one log, wherever it comes from: a copy of it is laid out on disk, or its lines are held in
#: memory, while it is indexed. OpenCode keeps all of a person's sessions in one database, and the largest archive we
#: know, 21,000 conversations of every harness, was 8 GB in that of siftd 0.17.
MAX_LOG = 1 << 34
#: And the most lines. Folding one takes some 4 kB of memory, so a log of so many is one that no machine here folds.
MAX_LINES = 1 << 22
#: What a line costs to read besides its bytes, in bytes: a million empty ones take 500 MB.
LINE_COSTS = 1 << 10
#: The most of what stands beside a log and is held in memory with it. Real ones have a few MB.
MAX_BESIDE = 1 << 29
MAX_FACTS = 1 << 22  # and of a facts.json, which is a page and the names of the files in a folder
#: The harnesses that keep several sessions in a file, or whose path still names the one (:func:`called_by_path`).
_CONTAINERS = {h.name for h in HARNESSES if h.container}
_BY_NAME = {h.name: h for h in HARNESSES}
#: What of :mod:`errno` says that this machine has run out of something. Then no file is at fault, and nobody's store.
RAN_OUT = frozenset({errno.EMFILE, errno.ENFILE, errno.ENOMEM, errno.ENOSPC, errno.EDQUOT})
ErasedPolicy = Literal["tombstone", "error"]
_HOST_TEXTS = ("git_remote", "branch", "repository")
_SPREAD_REASON = "erased in another copy"
#: The reasons of siftd's own erasures, that follow on another. Which conversations it was is said with that one.
_AS_SAID_BEFORE = (_SPREAD_REASON, BEGUN_ANEW)
_OF = "of "  # what the conversations stand after, at the head of a reason
# What _resolve_source_name gives a second file of one name. The last group of a UUID looks like it and is none: two
# sessions that differ only there are two logs.
_MOVED_SUFFIX = re.compile(r"(?<![0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4})-[0-9a-f]{12}\Z")


class LogTooLarge(ValueError):
    """A log holds more than siftd reads. It says which and how much, and nothing of what is in it."""


def in_bytes(size: int) -> str:
    """``size`` as a person reads it."""
    for unit, name in ((1 << 30, "GB"), (1 << 20, "MB"), (1 << 10, "kB")):
        if size >= unit:
            return f"{size / unit:,.1f} {name}"
    return f"{size} bytes"


def too_large(what: str, size: int, lines: int = 0) -> str | None:
    """Why ``what`` is not read, when it says that it holds more than :data:`MAX_LOG` and :data:`MAX_LINES` allow."""
    if size <= MAX_LOG and lines <= MAX_LINES:
        return None
    says = in_bytes(size) if size > MAX_LOG else f"{lines:,} lines"
    return (
        f"{what} says that it holds {says}, and siftd reads logs of up to {in_bytes(MAX_LOG)} and {MAX_LINES:,} lines"
    )


#: Those that keep one conversation in a file and write all of it anew when it goes on. Nobody can tell in there what
#: was erased of it before, so nothing more is captured of one that was.
_WRITTEN_ANEW = {h.name for h in HARNESSES if not (h.lines or h.journal) and h.key(PurePath("session.json"))}


def written_anew(source: str) -> bool:
    """Whether the harness of the source in the vault is one of :data:`_WRITTEN_ANEW`."""
    return source.partition("/")[0] in _WRITTEN_ANEW


def _up_to(limit: int, blocks: Iterable[bytes], what: Address) -> Iterator[bytes]:
    """``blocks``, which raise :class:`LogTooLarge` once they come to more than ``limit``."""
    size = 0
    for block in blocks:
        size += len(block)
        if size > limit:
            raise LogTooLarge(f"{what} holds more than the {in_bytes(limit)} that siftd reads of it")
        yield block


@dataclass(frozen=True)
class CaptureResult:
    """Summary of one :func:`capture_source` pass."""

    source: str
    address: Address
    primary: Pass
    side_passes: dict[str, Pass | dict[str, Pass]]
    facts_pass: Pass


@dataclass(frozen=True)
class DecodedEnvelope:
    """A :class:`harnesslog.Bundle` reconstructed headlessly from a ``rawcask.Vault``."""

    bundle: Bundle
    generation: Generation
    host_facts: HostFacts
    erased_lines: tuple[int, ...] = ()
    erased_side_roles: tuple[str, ...] = ()
    peeled_held: bool = False


@dataclass(frozen=True)
class OldRows:
    """A format that no harness wrote and harnesslog does not read: rows of ``siftd.db`` (:mod:`siftd.legacy.rows`)."""

    name: str
    lines: bool = False


IMPORTS = tuple(OldRows(kind) for kind in OLD_KINDS)
Format = Harness | OldRows


@dataclass(frozen=True, slots=True)
class ClassifiedSource:
    """Parsed vault source layout classification: primary, ``facts.json``, or ``side/<rel>``."""

    kind: Literal["primary", "facts", "side"]
    harness_seg: str
    parent_source: str
    side_rel: str = ""

    @property
    def holds_conversation(self) -> bool:
        """Whether it is what a conversation is read from: no side file, nor rows of ``siftd.db`` beside a log."""
        return self.kind == "primary" and self.harness_seg not in (OLD_NAMES, OLD_MORE)


def classify_vault_source(source: str) -> ClassifiedSource | None:
    """Classify a vault source string into primary, ``facts.json``, or ``side/<rel>`` under its primary parent."""
    harness_seg, sep, rest = source.partition("/")
    if not sep or not harness_seg or not rest:
        return None
    if "/" not in rest:
        return ClassifiedSource("primary", harness_seg, source)
    source_id, _, sub = rest.partition("/")
    if not source_id:
        return None
    parent_source = f"{harness_seg}/{source_id}"
    if sub == "facts.json":
        return ClassifiedSource("facts", harness_seg, parent_source)
    if sub.startswith("side/"):
        side_rel = sub[len("side/") :]
        if side_rel:
            return ClassifiedSource("side", harness_seg, parent_source, side_rel)
    return None


def primary_of(source: str) -> str:
    """The source of the log that ``source`` is, or stands beside."""
    layout = classify_vault_source(source)
    return layout.parent_source if layout is not None else source


#: Beside a device's erasures: the logs that this device was given by a server that is sent some projects only.
RECEIVED = "received.jsonl"


def _noted_in(vault_dir: Path | None) -> Iterator[tuple[Path, dict[tuple[str, str], str]]]:
    for path in sorted(vault_dir.glob(f"devices/*/{RECEIVED}")) if vault_dir is not None else ():
        last: dict[tuple[str, str], str | None] = {}
        for noted in map(json.loads, path.read_bytes().split(b"\n")[:-1]):
            last[noted["device"], noted["source"]] = noted["from"]
        yield path, {at: server for at, server in last.items() if server is not None}


def received_logs(vault_dir: Path | None) -> dict[tuple[str, str], str]:
    """The logs, by device and source, that came here from a server that is sent some projects only, each with the name
    of that server here. Whoever keeps such a server can write into these what they like. So none is pushed as this
    machine's own, no server is sent more for what one says, and where another copy of a conversation is here, the
    conversation is what that says."""
    return {at: server for _, noted in _noted_in(vault_dir) for at, server in noted.items()}


def note_received(vault_dir: Path, device: str, logs: Mapping[tuple[str, str], str | None]) -> None:
    """Have ``device``, this machine, note from which server each of ``logs`` came; or with None that it is in no doubt
    any more, as it was captured here, or a server that gets everything has it so. What is noted is not noted again."""
    files = dict(_noted_in(vault_dir))
    own = vault_dir / "devices" / normalize_device(device) / RECEIVED
    for path in {own, *files}:
        noted = files.get(path, {})
        new = [
            {"device": at[0], "source": at[1], "from": server}
            for at, server in sorted(logs.items())
            if noted.get(at) != server and (server is None or path == own)
        ]
        if new:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a+b") as log:
                fcntl.flock(log, fcntl.LOCK_EX)
                log.seek(0)
                log.truncate(log.read().rfind(b"\n") + 1)  # a line that was cut off is none
                log.write(b"".join(json.dumps(line, separators=(",", ":")).encode() + b"\n" for line in new))
                log.flush()
                os.fsync(log.fileno())


@dataclass(frozen=True)
class UnknownFormat:
    """What a vault may hold from a machine with a newer siftd: the logs of a harness that this one has not heard of."""

    name: str


@dataclass(frozen=True)
class ScannedSource:
    """One primary vault source with its pre-fetched primary, facts, and side generations; or with the ``damage`` met
    in the files that say what these are, and as much of them as could be read. ``cut`` is whether something of it is
    on record as erased, were it in an older generation or in what stood beside it. ``said`` is what all of it costs to
    read, in bytes, by the sha256 of the chunk that each part is in."""

    harness: Format | UnknownFormat
    address: Address
    generation: Generation | None
    facts_generation: Generation | None = None
    side_generations: tuple[tuple[str, Generation], ...] = ()
    damage: VaultError | OSError | None = None
    cut: bool = False
    said: Mapping[str, int] = field(default_factory=dict)


@contextlib.contextmanager
def sync_lock(vault_root: Path) -> Iterator[None]:
    """Acquire shared ``flock -s`` on ``vault.json`` for safe chunks-first additive sync."""
    fd = os.open(vault_root / "vault.json", os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def beside(vault_root: Path) -> Path:
    """The folder for what is no part of a vault: chunks that wait for their logs, what :class:`Owing` notes, and which
    erasures were not taken in (:data:`siftd.capture.exchange.REFUSED`)."""
    return vault_root.with_name(f"{vault_root.name}-incoming")


OWED = ".owed"  # what the names of such notes end in
_TRIED = f".tried{OWED}"  # and of those that could not be done yet


class Owing:
    """For whoever puts text into a vault, or erases some, and then has it settled, which does away with what may not
    stay.

    Anything may stop a process in between. So what is owed is noted in a file before the first of it is on the disk.
    When ``with Owing(...)`` is left without an error it has been done, and the file goes. Otherwise it stays, and as
    nobody has it locked any more, :func:`settle_owed` finds it."""

    def __init__(self, vault_root: Path) -> None:
        self._folder, self._note = beside(vault_root), None

    def __enter__(self) -> Owing:
        return self

    def note(self, sent: Mapping[Address, str] | None = None) -> None:
        """A settle is owed from now on, and ``sent`` for it."""
        self._folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        while self._note is None:
            note = tempfile.NamedTemporaryFile(dir=self._folder, suffix=OWED, delete=False)  # noqa: SIM115
            with contextlib.suppress(BlockingIOError):
                fcntl.flock(note, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if os.path.exists(note.name):
                    self._note = note
                    break
            note.close()  # somebody took it for one that was left, before it was locked, and does away with it
        self._note.write(json.dumps({str(at): sha256 for at, sha256 in (sent or {}).items()}).encode())
        self._note.flush()
        for path in (self._note.name, self._folder, self._folder.parent):
            fd = os.open(path, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def __exit__(self, kind: object, *_error: object) -> None:
        if self._note is not None:
            if kind is None:
                os.unlink(self._note.name)
            self._note.close()


def settle_owed(vault_root: Path, device: str, *, tried: bool = True) -> None:
    """Settle a vault that somebody was stopped over, as :class:`Owing` has it: text that they erased, or that no log
    came for, may still be on the disk. Where nothing is owed this looks into one folder. In a vault with a damaged log
    nobody can tell what may go, so it stays owed until the damage is mended or taken away. To find that out takes a
    look at every log: without ``tried`` this leaves alone what could not be done before."""
    waiting = beside(vault_root)
    with contextlib.ExitStack() as opened:
        left: list[tuple[Path, BinaryIO]] = []
        for path in sorted(waiting.glob(f"*{OWED}")):
            if path.name.endswith(_TRIED) and not tried:
                continue
            with contextlib.suppress(FileNotFoundError, BlockingIOError):  # done meanwhile, or still at it
                note = opened.enter_context(path.open("rb"))
                fcntl.flock(note, fcntl.LOCK_EX | fcntl.LOCK_NB)
                left.append((path, note))
        if not left or not (vault_root / "vault.json").is_file():
            return
        sent: dict[Address, str] = {}
        for _, note in left:
            with contextlib.suppress(ValueError):  # cut off before anything else was done
                sent |= {Address.parse(at): sha256 for at, sha256 in json.load(note).items()}
        try:
            (vault := Vault(vault_root, device)).settle(gc=True, sent=sent)
            drop_erased_beside(vault)
        except (VaultError, OSError):
            for path, _ in left:
                if not path.name.endswith(_TRIED):
                    path.rename(path.with_suffix(_TRIED))
        else:
            for path, _ in left:
                path.unlink(missing_ok=True)


def drop_erased_beside(vault: Reader) -> None:
    """Do away with each chunk that waits beside ``vault`` and has in it what is erased there. Any other stays, or
    whoever is about to send the log it is for would have to send it again. Of a chunk that no log here names nobody
    can tell what is in it: its log says so when it comes, and until then it waits for no longer than it may."""
    waiting = {path.stem: path for path in beside(vault.root).glob("*.zst")}
    erasures = _read_erasures(vault) if waiting else _Erasures([], {})
    for gen in erasures.generations:
        for chunk in gen.chunks:
            place = replace(gen.address, line=chunk.first_line or None)
            named = waiting.keys() & {chunk.sha256, *erasures.stand_ins.get(place, ())}
            if named and _erased_in(gen, chunk):
                read = {each.first_line: each.sha256 for each in vault.read_from(gen.address)}
                for sha in named - {read.get(chunk.first_line)}:
                    waiting[sha].unlink(missing_ok=True)


def _erased_in(gen: Generation, chunk: Chunk) -> int:
    """How many bytes of ``chunk`` are erased."""
    first, end = chunk.first_byte, chunk.first_byte + chunk.bytes
    return sum(max(0, min(end, start + n) - max(first, start)) for start, n in gen.erased)


def encode_segment(name: str) -> str:
    """Encode one path/role/filename segment as a canonical rawcask source segment."""
    if name in ("", ".", ".."):
        raise ValueError(f"cannot encode reserved segment {name!r}")
    return quote(name, safe="")


def source_id_for(harness: Harness, path: PurePath | str) -> str:
    """Derive a single-segment rawcask source_id for ``(harness, path)``."""
    p = PurePath(path)
    key = harness.key(p)
    if key is not None and key.sid not in ("", ".", ".."):
        return encode_segment(key.sid)
    return f"path-{hashlib.sha256(str(p).encode('utf-8')).hexdigest()[:24]}"


def primary_source_name(harness: Harness, path: PurePath | str, source_id: str | None = None) -> str:
    """Canonical vault source name ``<harness>/<source_id>``."""
    sid = encode_segment(source_id) if source_id is not None else source_id_for(harness, path)
    return f"{encode_segment(harness.name)}/{sid}"


def _canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _side_inputs_for(harness: Harness, path: Path) -> dict[str, Path]:
    out = {role: Path(side_path) for role, side_path in harness.side_inputs(PurePath(path)).items()}
    if not harness.lines and harness.name == "opencode":
        out.setdefault("wal", path.with_name(path.name + "-wal"))
    elif not harness.lines and harness.name == "vscode":
        out.setdefault("workspace", path.parent.parent / "workspace.json")
    return out


def _capture_side_dir(
    vault: Vault, prefix: str, side_path: Path, target: int
) -> tuple[dict[str, Pass] | None, dict[str, Any]]:
    try:
        entries = sorted(side_path.iterdir())
    except OSError:
        return None, {"kind": "absent"}
    dir_passes: dict[str, Pass] = {}
    file_names: list[str] = []
    for entry in entries:
        if entry.is_file():
            name = f"{prefix}/{encode_segment(entry.name)}"
            if _is_gone(vault, name):
                file_names.append(entry.name)
                continue
            put_res = vault.put_file(name, entry, target=target)
            if put_res.reason != "missing":
                file_names.append(entry.name)
                dir_passes[entry.name] = put_res
    return dir_passes, {"kind": "dir", "files": file_names}


def _capture_side_inputs(
    vault: Vault, source: str, side_inputs: dict[str, Path], *, target: int
) -> tuple[dict[str, Pass | dict[str, Pass]], dict[str, dict[str, Any]]]:
    side_passes: dict[str, Pass | dict[str, Pass]] = {}
    side_manifest: dict[str, dict[str, Any]] = {}
    for role, side_path in sorted(side_inputs.items()):
        prefix = f"{source}/side/{encode_segment(role)}"
        if side_path.is_dir():
            dir_passes, spec = _capture_side_dir(vault, prefix, side_path, target)
            if dir_passes is not None:
                side_passes[role] = dir_passes
            side_manifest[role] = spec
        elif side_path.is_file():
            if _is_gone(vault, prefix):
                side_manifest[role] = {"kind": "file"}
            else:
                put_res = vault.put_file(prefix, side_path, target=target)
                if put_res.reason != "missing":
                    side_passes[role] = put_res
                    side_manifest[role] = {"kind": "file"}
                else:
                    side_manifest[role] = {"kind": "absent"}
        else:
            side_manifest[role] = {"kind": "absent"}
    return side_passes, side_manifest


def _is_gone(vault: Vault, source: str) -> bool:
    """Whether what stood beside a log was erased. It is always written anew as a whole, with what was."""
    with contextlib.suppress(VaultError):  # nothing was captured before
        return bool(vault.generation(Address(vault.device, source)).erased)
    return False


def _bound_path(vault: Vault, source: str) -> str | None:
    try:
        gen = vault.generation(Address(vault.device, source))
    except VaultError as exc:
        if exc.code == "source-unknown":
            return None
        raise
    if gen.path is not None and not journaled(source):
        return gen.path
    try:
        doc = json.loads(vault.read(Address(vault.device, f"{source}/facts.json")).decode("utf-8"))
        sp = doc.get("source_path")
        return sp if isinstance(sp, str) else ""
    except (VaultError, ValueError):
        return ""


def _matches_path(bound: str, where: str, path: Path) -> bool:
    if not bound:
        return False
    if bound == where:
        return True
    with contextlib.suppress(OSError):
        return os.path.samefile(bound, path)
    return False


def _name_by_place(base: str, where: str) -> str:
    """The name a log goes by where another has its own name ``base`` already."""
    return f"{base}-{hashlib.sha256(where.encode('utf-8')).hexdigest()[:12]}"


def _resolve_source_name(vault: Vault, harness: Harness, path: Path, *, force_suffix: bool = False) -> str:
    where = os.path.abspath(path)
    base = primary_source_name(harness, path)
    hashed = _name_by_place(base, where)
    base_bound = _bound_path(vault, base)
    if base_bound == "" and (journaled(base) or written_anew(base)) and _bound_path(vault, hashed) is None:
        # Nobody can say any more which file this is of. If it is this one's, all that was erased from it would be
        # captured again under another name.
        return base
    if base_bound is not None:
        return base if _matches_path(base_bound, where, path) else hashed
    if force_suffix or _bound_path(vault, hashed) is not None:
        return hashed
    return base


def _is_erased(vault: Reader, at: Address) -> bool:
    """Whether nothing is left of what was captured last of the source ``at``."""
    try:
        gen = vault.generation(at)
    except VaultError as exc:
        if exc.code != "source-unknown":
            raise
        return False
    if gen.shape != "blob" or gen.erased:
        return gen.shape == "blob"
    # rawcask passes over a device whose folder it cannot look at, and what that says is erased.
    said = (text for record in _erasure_records(vault) if (text := record.get("erase")))
    return any(_generation_of(Address.parse(text)) == gen.address for text in said)


@contextlib.contextmanager
def _without_erased(vault: Vault, source: str, path: Path) -> Iterator[Path]:
    """The file to capture as ``source``: the one at ``path``, or, of a database of OpenCode's from which something was
    erased altogether, a copy that has all the rest (:mod:`siftd.capture.opencode`)."""
    gone = _erased_altogether(vault) if leaves_out(source) and path.exists() else {}
    refs = frozenset[str]().union(*(cut.refs for cut in gone.values()))
    if conversation_named(source) not in gone and not (refs and opencode.has_any(refs, path)):
        yield path
        return
    with tempfile.TemporaryDirectory(prefix="siftd-opencode-") as tmp:
        whole = opencode.as_it_stands(path, Path(tmp, "whole.db"))
        copy = opencode.copy_without(refs, whole, Path(tmp, "copy.db"))
        if not _is_kept(vault, Address(vault.device, source), copy):
            opencode.compare(copy, whole, but=refs)
        yield copy


def leaves_out(source: str) -> bool:
    """Whether a log is captured without the conversations that were erased from it."""
    return called_by_path(source) and source.startswith(f"{opencode.HARNESS.name}/")


def left_out(vault: Reader, source: str) -> frozenset[str]:
    """The conversations that no capture of the file takes in again that is, or was, captured as ``source``."""
    return _erased_altogether(vault).get(conversation_named(source), Cut()).refs if leaves_out(source) else frozenset()


def taken_in_again(vault: Reader) -> list[Address]:
    """The files of OpenCode's that are captured again with what was erased, as nobody knows which conversations these
    were."""
    gone = _erased_altogether(vault)
    files = [at for at in vault.sources() if leaves_out(at.source) and _is_primary(at)]
    return [
        at for at in files if gone.get(conversation_named(at.source), Cut()).untold and not vault.generation(at).erased
    ]


def _erased_altogether(vault: Reader) -> dict[str, Cut]:
    """What erasures say of OpenCode's files that nothing was left of then, by what such a file is called, and of the
    conversations that were imported, by whichever machine. Who erases an older generation alone means that one: what it
    said is still in the file. It is ``untold`` where the last of them does not say which conversations these were."""
    said: dict[Address, list[tuple[str, int | None, object]]] = {}  # when, of which generation, and why
    gone, times = dict[str, Cut](), _Times(vault)
    for record in _erasure_records(vault):
        at = Address.parse(record["erase"]) if record.get("erase") else None
        if at is not None and leaves_out(at.source) and _is_primary(at):
            of_file = said.setdefault(Address(at.device, at.source), [])
            of_file.append((record["when"], at.generation, record.get("reason")))
        elif at is not None and (ref := imported_ref(at.source)) and at.source.startswith(f"{OLD_ROWS}/"):
            gone[ref] = Cut(frozenset({ref}))
    whole: list[tuple[str, str, frozenset[str], bool]] = []
    for at, of_file in said.items():
        captured: Iterable[tuple[str, int, int]] = ()
        with contextlib.suppress(FileNotFoundError):  # it may have come here without what was captured
            captured = times.captured(at)
        for when in sorted({when for when, _, _ in of_file}, reverse=True):
            by_then = {generation for then, generation, _ in of_file if then <= when}
            if all(generation in by_then for then, generation, _ in captured if then < when):
                told = [(then, why) for then, _, why in of_file if then <= when and why not in _AS_SAID_BEFORE]
                named = {then: _named_by(why, opencode.HARNESS.name) for then, why in told}
                refs = frozenset[str]().union(*(refs or () for refs in named.values()))
                whole.append((when, conversation_named(at.source), refs, named.get(when, refs) is None))
                break
    for _, file, refs, untold in sorted(whole, key=lambda each: (each[0], each[3])):
        gone[file] = Cut(refs | gone.get(file, Cut()).refs, untold)
    return gone


def _is_kept(vault: Reader, at: Address, file: Path) -> bool:
    """Whether a file is what the vault has of ``at`` last, chunk for chunk."""
    try:
        gen = vault.generation(at)
    except VaultError as exc:
        if exc.code != "source-unknown":
            raise
        return False
    with file.open("rb") as data:
        same = all(hashlib.sha256(data.read(chunk.bytes)).hexdigest() == chunk.sha256 for chunk in gen.chunks)
        return same and not data.read(1)


def _capture_named(
    vault: Vault,
    harness: Harness,
    path: Path,
    source: str,
    *,
    host_facts: HostFacts | None,
    git: Git,
    tz: tzinfo | None,
    cache: SideCache | None,
    identity_path: str | None,
    target: int,
    idle_after: float,
    force: bool,
) -> CaptureResult:
    file = path
    if written_anew(source) and _is_erased(vault, at := Address(vault.device, source)):
        primary_pass = Pass(at, "unchanged", 0, 0, 0, ())
    elif harness.journal:
        primary_pass = capture_journal(vault, harness, source, path, target=target, idle_after=idle_after, force=force)
    elif harness.lines:
        primary_pass = vault.capture(source, path, target=target, idle_after=idle_after, force=force)
    else:
        with _without_erased(vault, source, path) as file:
            primary_pass = vault.put_file(source, file, target=target)
    if primary_pass.reason == "missing" or primary_pass.address.generation is None:
        facts_pass = Pass(Address(vault.device, f"{source}/facts.json"), "missing", 0, 0, 0, ())
        return CaptureResult(source, primary_pass.address, primary_pass, {}, facts_pass)

    side_passes, side_manifest = _capture_side_inputs(vault, source, _side_inputs_for(harness, file), target=target)
    extracted = read_facts(harness, path, cache) if harness.lines else {}
    hf, was_received = host_facts, received_logs(vault.root).get((vault.device, source)) is not None
    if hf is None:
        hf, asked = _host_facts_so_far(vault, source) if not was_received else (HostFacts(), False)
        if not asked or primary_pass.reason not in ("unchanged", "held"):
            lines = vault.lines(primary_pass.address) if harness.lines else ()
            hf = replace(git.of_log(harness, path, lines, extracted).and_before(hf), tz=None)
        hf = replace(hf, tz=tz or hf.tz or (local_tz() if harness.local_time else None))
    facts_doc = {
        "v": ENVELOPE_VERSION,
        "harness": harness.name,
        "source_path": os.path.abspath(path),
        "harness_facts": extracted,
        "host_facts": {
            "git_remote": hf.git_remote,
            "branch": hf.branch,
            "tz": zone(hf.tz),
            "repository": hf.repository,
        },
        "identity_path": (identity_path or str(path.resolve())) if harness.local_time else identity_path,
        "side_manifest": side_manifest,
    }
    facts_pass = vault.put(f"{source}/facts.json", _canonical_json(facts_doc), target=target)
    if was_received and not harness.journal and (not harness.lines or _begins_with(path, vault, primary_pass.address)):
        note_received(vault.root, vault.device, {(vault.device, source): None})
    return CaptureResult(source, primary_pass.address, primary_pass, side_passes, facts_pass)


def _begins_with(path: Path, vault: Vault, log: Address) -> bool:
    """Whether a file begins with all that the vault has of it. A capture looks at the end of that, and what is before
    it may be from a server."""
    with path.open("rb") as file:
        return all(line.data is not None and file.read(len(line.data)) == line.data for line in vault.lines(log))


def _host_facts_so_far(vault: Vault, source: str) -> tuple[HostFacts, bool]:
    """What is known already of where a log ran, and whether git was asked. Of a log that is erased it is not asked
    again until that goes on."""
    facts = Address(vault.device, f"{source}/facts.json")
    try:
        doc = json.loads(vault.read(facts))
    except VaultError as exc:
        if exc.code not in ("source-unknown", "erased"):
            raise
        return HostFacts(), exc.code == "erased"
    return _read_host_facts(doc), "repository" in (doc.get("host_facts") or ())


def capture_source(
    vault: Vault,
    harness: Harness,
    path: Path | str,
    *,
    source_id: str | None = None,
    host_facts: HostFacts | None = None,
    cache: SideCache | None = None,
    identity_path: str | None = None,
    target: int = TARGET,
    idle_after: float = IDLE_AFTER,
    force: bool = False,
) -> CaptureResult:
    """Capture a harnesslog source, its declared side inputs, and its facts envelope into ``vault``. What this machine
    knows of where it ran is asked unless ``host_facts`` say it."""
    p = Path(path)
    source = (
        primary_source_name(harness, p, source_id=source_id)
        if source_id is not None
        else _resolve_source_name(vault, harness, p)
    )
    return _capture_named(
        vault,
        harness,
        p,
        source,
        host_facts=host_facts,
        git=Git(),
        tz=None,
        cache=cache,
        identity_path=identity_path,
        target=target,
        idle_after=idle_after,
        force=force,
    )


@dataclass(frozen=True)
class NotCaptured:
    """A log that could not be captured, and what it met with, by a name."""

    harness: str
    path: Path
    kind: str


def capture_all(
    vault: Vault,
    *,
    harnesses: Iterable[Harness],
    roots: dict[str, Iterable[Path]] | None = None,
    tz: tzinfo | None = None,
    idle_after: float = IDLE_AFTER,
    force: bool = False,
    failed: list[NotCaptured] | None = None,
    step: Step = nobody,
) -> list[CaptureResult]:
    """Discover and capture all sources of ``harnesses`` (:func:`siftd.config.harnesses`). One that cannot be captured
    is put with those ``failed``, if there is such a list, and keeps nobody from the others. What ails the vault or the
    machine does."""
    cache = SideCache()
    git = Git()
    results: list[CaptureResult] = []

    for harness in harnesses:
        harness_roots: list[Path] | None = None
        if roots is not None and harness.name in roots:
            harness_roots = list(roots[harness.name])
            if not harness_roots:
                continue
        if not (discovered := sorted(discover(harness, harness_roots))):
            continue
        base_counts = Counter(primary_source_name(harness, p) for p in discovered)
        for path in each(discovered, step, f"capturing logs of {harness.name}", of=len(discovered)):
            try:
                source = _resolve_source_name(
                    vault, harness, path, force_suffix=base_counts[primary_source_name(harness, path)] > 1
                )
                captured = _capture_named(
                    vault,
                    harness,
                    path,
                    source,
                    host_facts=None,
                    git=git,
                    tz=tz,
                    cache=cache,
                    identity_path=None,
                    target=TARGET,
                    idle_after=idle_after,
                    force=force,
                )
            except Exception as exc:
                if failed is None or not _is_of_one_log(vault, exc):
                    raise
                failed.append(NotCaptured(harness.name, path, name_of(exc)))
            else:
                results.append(captured)
    return results


def cannot_leave_out(vault: Vault, harnesses: Iterable[Harness]) -> list[NotCaptured]:
    """The databases of this machine that no capture takes in, as what was erased from them cannot be left out."""
    found: list[NotCaptured] = []
    for harness in (harness for harness in harnesses if harness.name == opencode.HARNESS.name):
        for path in discover(harness):
            try:
                with _without_erased(vault, _resolve_source_name(vault, harness, path), path):
                    pass
            except Exception as exc:
                if not _is_of_one_log(vault, exc):
                    raise
                found.append(NotCaptured(harness.name, path, name_of(exc)))
    return found


def capture_these(
    vault: Vault, harness: Harness, paths: Iterable[Path], *, failed: list[NotCaptured]
) -> list[CaptureResult]:
    """:func:`capture_all` of these logs alone, with what was written to them just now."""
    looked_for = [*paths]
    these = replace(harness, discover=lambda _roots: iter(looked_for))
    return capture_all(vault, harnesses=[these], force=True, failed=failed)


def captured_from(vault: Vault, source: str) -> Path | None:
    """The file that this machine captured ``source`` from, whether or not it is still there."""
    return Path(bound) if (bound := _bound_path(vault, source)) else None


def never_captured(vault: Vault, harness: Harness) -> Iterator[Path]:
    """The logs of ``harness`` on this machine that the vault has nothing of."""
    kept = vault.root / "devices" / vault.device / "sources"
    for path in discover(harness):
        if not any(noted.is_file() for noted in _may_be_kept_as(harness, path, kept).values()):
            yield path


def _may_be_kept_as(harness: Harness, path: Path, kept: Path) -> dict[str, Path]:
    """Both names that the log at ``path`` may have in the vault, each with where that is noted among the ``kept``."""
    base = primary_source_name(harness, path)
    return {n: kept / f"{disk_name(n)}.jsonl" for n in (base, _name_by_place(base, os.path.abspath(path)))}


def logs_since_capture(harnesses: Iterable[Harness], vault_dir: Path, device: str, *, now: float) -> tuple[int, int]:
    """How many logs of ``harnesses`` (:func:`siftd.config.harnesses`) say more than the vault has of them and wait
    only to be captured, and how many are being written still, whose end, or all if there is little yet, a capture
    leaves until they have been quiet.

    It goes by the times of the files alone, as somebody waits for it: a log that was only touched counts too.
    """
    kept = vault_dir / "devices" / device / "sources"
    waiting = running = 0
    for harness in harnesses:
        for path in discover(harness):
            named = _may_be_kept_as(harness, path, kept)
            try:
                log = path.stat()
                captured = {n: m.stat().st_mtime for n, m in named.items() if m.is_file()}
            except OSError:  # it went away meanwhile
                continue
            if not log.st_size or log.st_mtime + IDLE_AFTER <= max(captured.values(), default=0.0):
                continue
            if captured and written_anew(primary_source_name(harness, path)):
                with contextlib.suppress(VaultError, OSError):  # an ingest meets that and says so
                    if all(_is_erased(Reader(vault_dir), Address(device, name)) for name in captured):
                        continue
            if now - log.st_mtime < IDLE_AFTER:
                running += 1
            else:
                waiting += 1
    return waiting, running


def last_kept(vault_dir: Path | None) -> int:
    """When the vault was last told of anything, a log or an erasure, in nanoseconds since 1970; 0 where it never was.
    It goes by when each file there got its place, which is after it was written where it was moved or copied in."""
    noted = (vault_dir / "devices").glob("**/*.jsonl") if vault_dir is not None else ()
    return max((path.stat().st_ctime_ns for path in noted), default=0)


def has_logs(vault_dir: Path) -> bool:
    """Whether a vault is there with a log in it, also of an erased one. Raises ``OSError`` where nobody can look."""
    devices = vault_dir / "devices"
    if not (is_there(vault_dir / "vault.json") and is_there(devices)):
        return False
    return any(has_anything(device / "sources") for device in devices.iterdir())


def erasure_logs(vault_dir: Path) -> dict[Path, os.stat_result]:
    """Each log of erasures in a vault, one for a device at most. All of them, or an ``OSError``: whoever took one that
    cannot be looked at for none would show, send or keep what was erased. ``FileNotFoundError`` is that there is no
    vault, or nothing in it yet."""
    logs, devices = dict[Path, os.stat_result](), vault_dir / "devices"
    for device in sorted(devices.iterdir()):
        with contextlib.suppress(FileNotFoundError, NotADirectoryError):
            logs[device / "erasures.jsonl"] = (device / "erasures.jsonl").stat()
    devices.stat()  # or it went away while this looked, and what was not there says nothing
    return logs


def as_it_was(vault_dir: Path, folder: Path, logs: Mapping[tuple[str, str], int]) -> Path:
    """In ``folder``, a vault to read these ``logs`` from as they were, each by its device and its source, when so many
    bytes of its manifest were written; less what is erased by now. It reads the texts where they are, and is not to be
    written in."""
    for path in (*erasure_logs(vault_dir), vault_dir / "vault.json"):
        there = folder / path.relative_to(vault_dir)
        there.parent.mkdir(parents=True, exist_ok=True)
        there.write_bytes(path.read_bytes())
    for (device, source), size in logs.items():
        manifest = Path("devices", device, "sources", f"{disk_name(source)}.jsonl")
        (folder / manifest).parent.mkdir(parents=True, exist_ok=True)
        (folder / manifest).write_bytes((vault_dir / manifest).read_bytes()[:size])
    (folder / "chunks").symlink_to((vault_dir / "chunks").absolute())
    return folder


def erasures_told(vault_dir: Path) -> int | None:
    """How many bytes a vault has of what was erased; None where there is no vault. Another answer than before means
    that something was erased since, or that nobody can say."""
    try:
        return sum(log.st_size for log in erasure_logs(vault_dir).values())
    except FileNotFoundError:
        return None


def _is_of_one_log(vault: Vault, exc: Exception) -> bool:
    """Whether a log could not be captured for what it is, or for what the vault has noted of it, and any other could
    be. What may not be opened or written in the vault stops them all."""
    if isinstance(exc, OSError):
        named = Path(str(exc.filename)) if exc.filename is not None else vault.root
        return exc.errno not in RAN_OUT and not named.is_relative_to(vault.root)
    return not isinstance(exc, VaultError) or _is_of_one_source(vault, exc)


def name_of(exc: BaseException) -> str:
    """What to call an exception that a log's files gave rise to. Its message may quote them, so it is not for this."""
    if isinstance(exc, VaultError):
        return exc.code
    if isinstance(exc, OSError):
        return errno.errorcode.get(exc.errno or 0, type(exc).__name__)
    return type(exc).__name__


def scan_vault_sources(
    vault: Reader,
    *,
    harnesses: Iterable[Format] = HARNESSES,
    device: str | None = None,
    also_unknown: bool = False,
) -> Iterator[ScannedSource]:
    """Walk ``vault`` once and fetch ``generation()`` once per primary, facts, and side source, each as it is asked for:
    all of them together are more than anybody needs to hold. With ``also_unknown`` those of any other harness come
    last.

    A source whose own files are damaged comes with that said, and keeps nobody from the others. What does is an
    erasure that cannot be followed, for then nobody can say what may still be shown: a damaged erasure log, or the
    damaged manifest of a source that one names. That is raised.
    """
    harness_list: list[Format | UnknownFormat] = [*harnesses]
    by_harness_seg = {encode_segment(h.name): h for h in harness_list}
    primaries_by_harness: dict[str, list[Address]] = {h.name: [] for h in harness_list}
    facts_by_parent: dict[tuple[str, str], Address] = {}
    sides_by_parent: dict[tuple[str, str], list[tuple[str, Address]]] = {}

    for at in vault.sources(device=device):
        cls = classify_vault_source(at.source)
        if cls is None:
            continue
        harness = by_harness_seg.get(cls.harness_seg)
        if harness is None and also_unknown:
            harness = by_harness_seg[cls.harness_seg] = UnknownFormat(cls.harness_seg)
            harness_list.append(harness)
            primaries_by_harness[harness.name] = []
        if harness is None:
            continue
        if cls.kind == "primary":
            primaries_by_harness[harness.name].append(at)
        elif cls.kind == "facts":
            facts_by_parent[(at.device, cls.parent_source)] = at
        elif cls.kind == "side":
            sides_by_parent.setdefault((at.device, cls.parent_source), []).append((cls.side_rel, at))

    cut: Mapping[tuple[str, str], Cut] | None = None
    for harness in sorted(harness_list, key=lambda h: h.name if isinstance(h, UnknownFormat) else ""):
        addrs = sorted(
            primaries_by_harness[harness.name],
            key=lambda a: (a.device, a.source, a.generation or 0),
        )
        for at in addrs:
            beside = sorted(sides_by_parent.get((at.device, at.source), ()), key=lambda side: (side[0], side[1].source))
            scanned = _scan_source(vault, harness, at, facts_by_parent.get((at.device, at.source)), beside)
            if cut is None:  # rawcask has read the erasure logs by now, and would have refused damaged ones
                cut = cut_sources(vault)
            if (at.device, at.source) in cut:
                if scanned.damage is not None and scanned.generation is None:
                    raise scanned.damage
                scanned = replace(scanned, cut=True)
            gens = (scanned.generation, scanned.facts_generation, *(side for _, side in scanned.side_generations))
            yield replace(scanned, said=_said_in(vault, filter(None, gens)))


def _scan_source(
    vault: Reader,
    harness: Format | UnknownFormat,
    at: Address,
    facts_at: Address | None,
    beside: Iterable[tuple[str, Address]],
) -> ScannedSource:
    gen = facts = None
    side: list[tuple[str, Generation]] = []
    damage: VaultError | OSError | None = None
    try:
        gen = vault.generation(at)
        if not isinstance(harness, UnknownFormat) and gen.shape != ("lines" if harness.lines else "blob"):
            raise VaultError("shape-mismatch", str(at))
        facts = _generation_if_there(vault, facts_at) if facts_at is not None else None
        side = [(rel, found) for rel, sat in beside if (found := _generation_if_there(vault, sat)) is not None]
    except (VaultError, OSError) as exc:
        if not _is_of_one_source(vault, exc):
            raise
        damage = exc
    return ScannedSource(harness, at, gen, facts, tuple(side), damage)


def _generation_if_there(vault: Reader, at: Address) -> Generation | None:
    try:
        return vault.generation(at)
    except VaultError as exc:
        if exc.code != "source-unknown":
            raise
        return None


def _is_of_one_source(vault: Reader, exc: VaultError | OSError) -> bool:
    """Whether what was met while a source was read is the matter of that source alone: not of an erasure log, which
    every reading begins with, nor of a machine that has run out of something."""
    if isinstance(exc, OSError) and exc.errno in RAN_OUT:
        return False
    logs = [str(device / "erasures.jsonl") for device in (vault.root / "devices").iterdir()]
    if isinstance(exc, OSError):
        return str(exc.filename) not in logs
    # rawcask names the file before it quotes what it could not read there.
    return not any(str(exc).startswith(f"{exc.code}: {log}: ") for log in logs)


def _said_in(vault: Reader, gens: Iterable[Generation]) -> dict[str, int]:
    """What ``gens`` cost to read, by the sha256 of the chunk that each part is read from: of one with something erased
    in it that is what stands in for it here, and one that is erased whole costs nothing."""
    said: Counter[str] = Counter()
    for gen in gens:
        with contextlib.suppress(VaultError, OSError):  # A chunk that is damaged is met again by who reads the log.
            for chunk in vault.read_from(gen.address) if gen.erased else gen.chunks:
                said[chunk.sha256] += chunk.bytes + LINE_COSTS * chunk.lines
    return dict(said)


def kept_of(vault: Reader, sha256: str) -> int | None:
    """The bytes that ``vault`` keeps of a chunk; None where it has none, or nobody can tell."""
    try:
        return (vault.root / "chunks" / sha256[:2] / f"{sha256}.zst").stat().st_size
    except OSError:
        return None


def called_by_path(source: str) -> bool:
    """Whether a log is a file of several conversations, as Aider's and OpenCode's are, and called by where it is."""
    harness, _, name = source.partition("/")
    return harness in _CONTAINERS and name.startswith("path-")


def keeps_several(source: str) -> bool:
    """Whether a log may be about several conversations, which its name does not say: one :func:`called_by_path`, or a
    journal of Pi Roam, that is of a session with its agents."""
    return called_by_path(source) or journaled(source) is not None


class Cut(NamedTuple):
    """What the records of its erasures say of a log. Only of one that :func:`keeps_several` do they name conversations,
    for any other says itself which it is about."""

    refs: frozenset[str] = frozenset()  # the conversations that something was erased from
    #: Whether one of them does not say which: an earlier siftd wrote it, or could not read the log. Or all of them only
    #: follow on others, and these are not here.
    untold: bool = False


def cut_sources(vault: Reader) -> dict[tuple[str, str], Cut]:
    """The primary sources that something is on record as erased from, by device and source, whatever their own files
    say. What one device noted of its own capture is no part of them."""
    said: dict[tuple[str, str], dict[str, list[frozenset[str]]]] = {}
    for record in _erasure_records(vault):
        at = Address.parse(text) if (text := record.get("erase")) else None
        if at is None or (cls := classify_vault_source(at.source)) is None or cls.kind == "facts":
            continue
        of_log = said.setdefault((at.device, cls.parent_source), {})
        if keeps_several(cls.parent_source) and (reason := record.get("reason")) not in _AS_SAID_BEFORE:
            named = of_log.setdefault(repr({**record, "reason": None}), [])  # it may be here also without the names
            if (refs := _named_by(reason, cls.harness_seg)) is not None:
                named.append(refs)
    somewhere = {source for (_, source), of_log in said.items() if of_log}
    return {
        at: Cut(
            frozenset().union(*chain(*of_log.values())),
            untold=not all(of_log.values()) or (keeps_several(at[1]) and at[1] not in somewhere),
        )
        for at, of_log in said.items()
    }


def naming(refs: Iterable[str], reason: str) -> str:
    """The reason of an erasure as it is recorded, with the conversations at its head that something is erased from."""
    return f"{_OF}{json.dumps(sorted(refs), separators=(',', ':'))} {reason}".strip()


def names_and_reason(reason: object) -> tuple[list[Any] | None, str]:
    """What :func:`naming` made one reason of: the conversations, if it names any. Another machine may have written
    anything there."""
    said = str(reason)
    with contextlib.suppress(ValueError, RecursionError):
        if said.startswith(f"{_OF}["):
            refs, end = json.JSONDecoder().raw_decode(said, len(_OF))
            return refs, said[end:].strip()
    return None, said


def _named_by(reason: object, harness: str) -> frozenset[str] | None:
    """The conversations that a record of an erasure from a log of ``harness`` names; None where that makes no sense."""
    refs, _ = names_and_reason(reason)
    with contextlib.suppress(AttributeError, TypeError, ValueError):
        if refs is not None and all(ref.encode() and parse_session_ref(ref)[0] == harness for ref in refs):
            return frozenset(refs)
    return None


def _read_host_facts(doc: Mapping[str, Any]) -> HostFacts:
    """The host's facts in a ``facts.json``, which may be of another machine, or of a siftd that kept an address with
    its credentials: these go no further."""
    said = doc.get("host_facts")
    if not isinstance(said, dict):
        return HostFacts()
    remote, branch, at = (text if isinstance(text := said.get(key), str) else None for key in _HOST_TEXTS)
    return HostFacts(clean_remote(remote) if remote else None, branch, parse_zone(said.get("tz")), at)


def _read_facts_envelope(
    vault: Reader, at: Address, *, erased_policy: ErasedPolicy
) -> tuple[dict[str, object], HostFacts, str | None, str | None, dict[str, dict[str, Any]] | None]:
    try:
        facts = Address(at.device, f"{at.source}/facts.json")
        doc = json.loads(b"".join(_up_to(MAX_FACTS, vault.blocks(facts), facts)).decode("utf-8"))
    except VaultError as exc:
        if (exc.code == "erased" and erased_policy == "error") or exc.code not in ("source-unknown", "erased"):
            raise
        return {}, HostFacts(), None, None, None

    return (
        doc["harness_facts"] if isinstance(doc.get("harness_facts"), dict) else {},
        _read_host_facts(doc),
        doc["identity_path"] if isinstance(doc.get("identity_path"), str) else None,
        doc["source_path"] if isinstance(doc.get("source_path"), str) else None,
        doc["side_manifest"] if isinstance(doc.get("side_manifest"), dict) else None,
    )


def _read_side(
    vault: Reader,
    at: Address,
    declared_roles: set[str],
    side_manifest: dict[str, dict[str, Any]] | None,
    *,
    beside: Iterable[Address] | None,
    erased_policy: ErasedPolicy,
    lay_out: Mapping[str, Path] = MappingProxyType({}),
) -> tuple[dict[str, bytes | dict[str, bytes] | None], tuple[str, ...]]:
    """What stands beside the log at ``at``, by role, and what of it is erased. A role in ``lay_out`` goes into the
    file named there, as large as a log may be; of all the others no more is held than :data:`MAX_BESIDE`. The
    sources are looked for in the whole vault unless the manifest names them, or whoever knows them all does."""
    side: dict[str, bytes | dict[str, bytes] | None] = {role: None for role in declared_roles}
    erased_roles: list[str] = []
    room = MAX_BESIDE

    def read(addr: Address, label: str, *, allow_missing: bool) -> bytes | None:
        nonlocal room
        try:
            path = lay_out.get(label)
            blocks = _up_to(room if path is None else MAX_LOG, vault.blocks(addr), addr)
            if path is not None:
                with path.open("wb") as out:
                    out.writelines(blocks)
                return None
            data = b"".join(blocks)
        except VaultError as exc:
            if exc.code == "erased":
                if erased_policy == "error":
                    raise
                erased_roles.append(label)
                return None
            if allow_missing and exc.code == "source-unknown":
                return None
            raise
        room -= len(data)
        return data

    if side_manifest is not None:
        for role, spec in sorted(side_manifest.items()):
            kind, role_seg = spec.get("kind"), encode_segment(role)
            if kind == "absent":
                side[role] = None
            elif kind == "file":
                side[role] = read(Address(at.device, f"{at.source}/side/{role_seg}"), role, allow_missing=True)
            elif kind == "dir":
                entries: dict[str, bytes] = {}
                for fname in dict.fromkeys(spec.get("files", [])):
                    file_at = Address(at.device, f"{at.source}/side/{role_seg}/{encode_segment(fname)}")
                    data = read(file_at, f"{role}/{fname}", allow_missing=True)
                    if data is not None:
                        entries[fname] = data
                side[role] = entries
        return side, tuple(erased_roles)

    side_prefix = f"{at.source}/side/"
    for side_at in vault.sources(device=at.device, prefix=side_prefix) if beside is None else beside:
        parts = side_at.source[len(side_prefix) :].split("/")
        if len(parts) == 1:
            role = unquote(parts[0])
            side[role] = read(side_at, role, allow_missing=False)
        elif len(parts) == 2:
            role, fname = unquote(parts[0]), unquote(parts[1])
            existing = side.get(role)
            bucket: dict[str, bytes] = existing if isinstance(existing, dict) else {}
            side[role] = bucket
            data = read(side_at, f"{role}/{fname}", allow_missing=False)
            if data is not None:
                bucket[fname] = data
    return side, tuple(erased_roles)


def _safe_segment(name: str, fallback: str) -> str:
    return fallback if (not name or name in (".", "..") or "/" in name or "\\" in name) else name


def _reconstruct_blob_bundle(
    vault: Reader,
    harness: Harness,
    gen: Generation,
    at: Address,
    *,
    source_path_str: str | None,
    host_facts: HostFacts,
    side_manifest: dict[str, dict[str, Any]] | None,
    beside: Iterable[Address] | None,
    erased_policy: ErasedPolicy,
) -> DecodedEnvelope:
    if gen.shape != "blob":
        raise ValueError(f"{at} has shape {gen.shape!r}, expected 'blob'")
    blocks = _up_to(MAX_LOG, vault.blocks(gen.address), at)
    orig_path = (
        PurePath(source_path_str) if source_path_str is not None else PurePath(unquote(at.source.split("/")[-1]))
    )
    parent_name = _safe_segment(orig_path.parent.name, "chatSessions" if harness.name == "vscode" else "snapshot")
    file_name = _safe_segment(orig_path.name, "snapshot")

    stage_dir = Path(tempfile.mkdtemp(prefix="siftd-snap-"))
    try:
        root_dir = stage_dir / "root"
        staged_path = root_dir / parent_name / file_name
        staged_path.parent.mkdir(parents=True, exist_ok=True)
        with open(staged_path, "wb") as out:
            out.writelines(blocks)
        lay_out = {
            "opencode": {"wal": staged_path.with_name(staged_path.name + "-wal")},
            "vscode": {"workspace": root_dir / "workspace.json"},
        }.get(harness.name, {})
        _, erased_side_roles = _read_side(
            vault, at, set(), side_manifest, beside=beside, erased_policy=erased_policy, lay_out=lay_out
        )
        bundle = Bundle(harness=harness, path=staged_path)
    except BaseException:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise

    weakref.finalize(bundle, shutil.rmtree, stage_dir, True)
    return DecodedEnvelope(bundle=bundle, generation=gen, host_facts=host_facts, erased_side_roles=erased_side_roles)


def reconstruct_bundle(
    vault: Reader,
    harness: Harness,
    at: Address,
    *,
    tail: bool = False,
    peel_unterminated: bool = True,
    erased_policy: ErasedPolicy = "tombstone",
    generation: Generation | None = None,
    beside: Iterable[Address] | None = None,
) -> DecodedEnvelope:
    """Reconstruct a :class:`harnesslog.Bundle` purely from ``vault`` (headless when ``tail=False``). Only a
    :class:`rawcask.Vault` knows of a tail. Whoever has scanned the vault knows the sources ``beside`` this one, and
    saves going through all of them for each log."""
    if erased_policy not in ("tombstone", "error"):
        raise ValueError(f"unknown erased_policy: {erased_policy!r}")
    if generation is not None and (generation.address.device != at.device or generation.address.source != at.source):
        raise ValueError(f"generation address {generation.address} does not match {at}")

    gen = generation if generation is not None else vault.generation(at)
    harness_facts, host_facts, identity_path, source_path_str, side_manifest = _read_facts_envelope(
        vault, at, erased_policy=erased_policy
    )
    if not harness.lines:
        return _reconstruct_blob_bundle(
            vault,
            harness,
            gen,
            at,
            source_path_str=source_path_str,
            host_facts=host_facts,
            side_manifest=side_manifest,
            beside=beside,
            erased_policy=erased_policy,
        )
    if gen.shape != "lines":
        raise ValueError(f"{at} has shape {gen.shape!r}, expected 'lines'")
    if why := too_large(str(gen.address), gen.through_byte, gen.through_line):
        raise LogTooLarge(why)
    # A journal is captured from a file made for it, so its manifest does not name the database.
    raw_path = (source_path_str or gen.path) if harness.journal else (gen.path or source_path_str)
    if raw_path is None:
        raise ValueError(f"{at} has no bound path in generation metadata")
    source_path = PurePath(raw_path)

    raw_lines = list(vault.lines(gen.address, tail=tail) if isinstance(vault, Vault) else vault.lines(gen.address))
    held, peeled_held, erased_lines = b"", False, []
    if peel_unterminated and raw_lines and not gen.terminated and raw_lines[-1].sealed:
        last = raw_lines.pop()
        if last.data is not None:
            held = last.data
        else:
            assert last.address.line is not None
            if erased_policy == "error":
                raise VaultError("erased", str(last.address))
            erased_lines.append(last.address.line)
        peeled_held = True

    hl_lines: list[Line] = []
    for cap_line in raw_lines:
        assert cap_line.address.line is not None
        if cap_line.data is None:
            if erased_policy == "error":
                raise VaultError("erased", str(cap_line.address))
            erased_lines.append(cap_line.address.line)
            hl_lines.append(Line(cap_line.address.line, cap_line.offset, None))
        else:
            hl_lines.append(Line(cap_line.address.line, cap_line.offset, cap_line.data))
    erased_lines.sort()

    side, erased_side_roles = _read_side(
        vault, at, set(harness.side_inputs(source_path)), side_manifest, beside=beside, erased_policy=erased_policy
    )
    bundle = Bundle(
        harness,
        source_path,
        tuple(hl_lines),
        held,
        side=side,
        facts=harness_facts,
        tz=host_facts.tz if harness.local_time else None,
        identity_path=identity_path,
    )
    return DecodedEnvelope(bundle, gen, host_facts, tuple(erased_lines), erased_side_roles, peeled_held)


def _generation_of(at: Address) -> Address:
    return Address(at.device, at.source, at.generation)


def _copy_names(source: str) -> frozenset[str]:
    """The names under which captures of one file can meet: its own, and the one without a moved file's suffix."""
    harness, _, rest = source.partition("/")
    source_id, slash, tail = rest.partition("/")
    return frozenset(f"{harness}/{sid}{slash}{tail}" for sid in (source_id, _MOVED_SUFFIX.sub("", source_id)))


def _is_facts(at: Address) -> bool:
    """``facts.json`` is what one device noted of its own capture, not text the log holds: it has no copies."""
    cls = classify_vault_source(at.source)
    return cls is not None and cls.kind == "facts"


def _generations(vault: Reader, at: Address) -> list[Generation]:
    """The generation ``at`` names, or every generation of its source. A capture passes over the numbers that an erasure
    had named before, so some may be missing."""
    last, found = vault.generation(at), list[Generation]()
    for number in range(1, last.address.generation or 0) if at.generation is None else ():
        try:
            found.append(vault.generation(Address(at.device, at.source, number)))
        except VaultError as exc:
            if exc.code != "generation-unknown":
                raise
    return [*found, last]


def _unless_damaged[Found](
    vault: Reader, at: Address, unsure: set[Address], read: Callable[..., list[Found]], *args: Any
) -> list[Found]:
    """What ``read`` finds in the source ``at``. Nothing where its files are damaged: nobody knows what it holds, and it
    is put with those ``unsure``."""
    try:
        return read(vault, *args)
    except (VaultError, OSError) as exc:
        if not _is_of_one_source(vault, exc):
            raise
        unsure.add(at)
        return []


def _compared(
    vault: Reader,
    gens: Iterable[Generation],
    compare: Callable[[Reader, Generation, Generation], list[Span]],
    unsure: set[Address],
) -> Iterator[Span]:
    """What ``compare`` finds in every other generation that may hold the same log as one of ``gens``, whichever device
    captured it."""
    gens = list(gens)
    wanted = frozenset().union(*(_copy_names(gen.address.source) for gen in gens))
    named: dict[str, list[Address]] = {}
    if wanted:
        for at in vault.sources():
            for name in _copy_names(at.source) & wanted:
                named.setdefault(name, []).append(at)
    copies: dict[Address, list[Generation]] = {}  # by source: a database has one for each time that it was captured
    for gen in gens:
        for at in dict.fromkeys(at for name in sorted(_copy_names(gen.address.source)) for at in named.get(name, ())):
            if at not in copies:
                copies[at] = _unless_damaged(vault, at, unsure, _generations, at)
            for copy in copies[at]:
                if copy.address != gen.address and copy.shape == gen.shape:
                    yield from _unless_damaged(vault, copy.address, unsure, compare, gen, copy)


def _same_blob(gen: Generation, copy: Generation) -> list[Span]:
    """``copy``, where it says what ``gen`` does. What a conversation was called goes in with all that it was called
    before (:func:`siftd.legacy.rows.join_names`), so of that every generation of a source says what the others do."""
    mine, other = gen.address, copy.address
    of_names = mine.source.startswith(f"{OLD_NAMES}/") and (mine.device, mine.source) == (other.device, other.source)
    same = of_names or [c.sha256 for c in gen.chunks] == [c.sha256 for c in copy.chunks]
    return [Span(copy.address)] if same and not copy.erased else []


def _spans(lines: Iterable[VaultLine]) -> list[Span]:
    """``lines`` of one generation as few spans, each a run of lines that follow one another."""
    runs: list[list[int]] = []
    at = None
    for line in lines:
        at, number = line.address, line.address.line or 0
        if runs and number == runs[-1][0] + runs[-1][1]:
            runs[-1][1] += 1
        else:
            runs.append([number, 1])
    return [Span(replace(at, line=first), count) for first, count in runs] if at is not None else []


def _same_lines(vault: Reader, gen: Generation, line: int | None, copy: Generation) -> list[Span]:
    """The lines of ``copy`` that say what ``gen`` says at the same line: at ``line``, or anywhere."""
    if gen.shape == "blob":
        return _same_blob(gen, copy)
    pairs = zip(vault.lines(gen.address), vault.lines(copy.address), strict=False)
    if line is not None:
        pairs = islice(pairs, line - 1, line)
    return _spans(held for mine, held in pairs if mine.data is not None and mine.data == held.data)


@dataclass(frozen=True)
class _Erasures:
    """What the erasure logs of every device in a vault say."""

    generations: list[Generation]  # those with something erased
    stand_ins: dict[Address, set[str]]  # chunks that stood in for the one starting at a line, by their sha256


def _erasure_records(vault: Reader) -> Iterator[dict[str, Any]]:
    logs: Iterable[Path] = ()
    with contextlib.suppress(FileNotFoundError):  # nothing is captured yet
        logs = erasure_logs(vault.root)
    for log in logs:
        try:
            yield from map(json.loads, log.read_bytes().split(b"\n")[:-1])
        except ValueError as exc:
            raise VaultError("format-unknown", f"{log}: not a JSON object") from exc


def _read_erasures(vault: Reader) -> _Erasures:
    named: dict[Address, None] = {}
    stand_ins: dict[Address, set[str]] = {}
    for record in _erasure_records(vault):
        if text := record.get("erase"):
            named[_generation_of(Address.parse(text))] = None
        elif text := record.get("replace"):
            stand_ins.setdefault(Address.parse(text), set()).add(record["replacement"])
    found = []
    for at in named:
        if _is_facts(at):
            continue
        try:
            found.append(vault.generation(at))
        except VaultError as exc:
            if exc.code not in ("source-unknown", "generation-unknown"):  # not copied here yet
                raise
    return _Erasures([gen for gen in found if gen.erased], stand_ins)


def parts_read(vault: Reader) -> Iterator[tuple[Address, str | None]]:
    """:func:`parts_of` every generation in ``vault``, by its source."""
    for at in vault.sources():
        for gen in _generations(vault, at):
            yield from ((at, sha) for sha in parts_of(vault, gen))


def parts_of(vault: Reader, gen: Generation) -> Iterator[str | None]:
    """Every part of ``gen`` that is not erased whole: the chunk that it is read from (``Reader.read_from``), by its
    sha256; None for one with something erased in it of which nothing is left. It does not look whether a chunk that
    nothing was erased from is there."""
    if not gen.erased:
        yield from (chunk.sha256 for chunk in gen.chunks)
        return
    read: dict[int, str] = {}
    with _unless_altered():
        read = {chunk.first_line: chunk.sha256 for chunk in vault.read_from(gen.address)}
    for chunk in gen.chunks:
        if _erased_in(gen, chunk) < chunk.bytes:
            yield read.get(chunk.first_line)


def chunks_read(vault: Reader) -> dict[Address, str]:
    """What is read here for the chunk that starts at each of these lines, of every log with something erased in it. For
    whoever copies the vault: what stands in for a chunk was chosen here, and nothing in the logs says which it is. Of a
    log with a damaged chunk it says nothing."""
    read: dict[Address, str] = {}
    for gen in _read_erasures(vault).generations:
        if gen.shape == "lines":
            with _unless_altered():
                read |= {
                    replace(gen.address, line=chunk.first_line): chunk.sha256 for chunk in vault.read_from(gen.address)
                }
    return read


@contextlib.contextmanager
def _unless_altered() -> Iterator[None]:
    try:
        yield
    except VaultError as exc:
        if exc.code != "chunk-altered":
            raise


def _is_covered(erased: Generation, copy: Generation) -> bool:
    """Whether ``copy`` already has erased every byte range that ``erased`` has, as far as it reaches."""
    return all(
        first >= copy.through_byte
        or any(at <= first and min(first + n, copy.through_byte) <= at + size for at, size in copy.erased)
        for first, n in erased.erased
    )


def _erased_lines_in(
    vault: Reader, erased: Generation, copy: Generation, stand_ins: Mapping[Address, set[str]]
) -> tuple[list[Span], bool]:
    """The lines of ``copy`` proven to be lines erased in ``erased``, and whether it may hold others.

    The erased text is gone, but not the sha256 of the chunk it was in, nor of the chunks that stood in for that one
    after each erasure. So the chunk is put together again with ``copy``'s lines in the gaps: if the sum is one of
    those, they are the erased lines. If it is not, a lone gap is proof of the opposite. With several gaps some of
    the lines may still be the same, unless the logs had parted before them.
    """
    if erased.shape == "blob":
        same = _same_blob(erased, copy)
        return same, not same and _is_primary(copy.address) and written_anew(copy.address.source)
    if harness := journaled(erased.address.source):
        # Its rows stand elsewhere in another journal, and it names those that are erased. One that says something else
        # there is another text. Where what names them is erased too, nobody can tell. A conversation's name stays in
        # the copy, if it is erased here: it holds no text, and what is said later goes by it.
        again = set(said_again(read_lines(vault, erased.address), read_lines(vault, copy.address)))
        found = [line for line in vault.lines(copy.address) if line.address.line in again]
        lines = (Line(line.address.line or 0, line.offset, line.data) for line in found)
        names = naming_lines(harness, PurePath(copy.path or ""), lines)
        spans = _spans(line for line in found if line.address.line not in names)
        untold = sum(size for _, size in copy.erased) < copy.through_byte
        return spans, untold and bool(unnamed_lines(read_lines(vault, erased.address)))
    spans: list[Span] = []
    unsure = False
    gone_lines, copy_lines = vault.lines(erased.address), vault.lines(copy.address)
    for chunk in erased.chunks:
        gaps: list[
            tuple[VaultLine, bool]
        ] = []  # the copy's lines in this chunk's gaps, and whether they could be the same
        lost, parted, whole = 0, False, hashlib.sha256()
        for gone in islice(gone_lines, chunk.lines):
            held = next(copy_lines, None)
            if gone.data is not None:
                whole.update(gone.data)
                parted = parted or (held is not None and held.data is not None and held.data != gone.data)
                continue
            lost += 1
            if held is None or held.data is None or held.offset is None:
                whole.update(b"\n")  # as in the chunk that stands in for one with this line erased
                continue
            whole.update(held.data)
            end = held.offset + len(held.data)
            fits = any(first <= held.offset and end <= first + n for first, n in erased.erased)
            gaps.append((held, fits and not parted))
        at = Address(erased.address.device, erased.address.source, erased.address.generation, chunk.first_line)
        if gaps and whole.hexdigest() in {chunk.sha256, *stand_ins.get(at, ())}:
            spans.extend(_spans(held for held, _ in gaps))
        elif lost > 1 and any(could_be for _, could_be in gaps):
            unsure = True
        if parted:
            break
    return spans, unsure


class _Run(NamedTuple):
    """Bytes of a log that one record erases."""

    when: str
    untimely: bool  # when says nothing of when a person erased them
    first: int
    size: float


class _Times:
    """When what the logs in a vault say was captured, and when all that there was of one had been erased, by the clocks
    of the machines that did it. What siftd erased in a copy, as a person had in another, says nothing of when that was;
    nor does a clock that was ahead, by which all that is ever captured would be older."""

    def __init__(self, vault: Reader) -> None:
        self._vault = vault
        now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._erased: dict[Address, list[_Run]] = {}
        for record in _erasure_records(vault):
            if text := record.get("erase"):
                what = record.get("first_byte", 0), record.get("bytes", math.inf)
                run = _Run(record["when"], record.get("reason") == _SPREAD_REASON or record["when"] > now, *what)
                self._erased.setdefault(_generation_of(Address.parse(text)), []).append(run)
        self._captured: dict[Address, list[tuple[str, int, int]]] = {}  # when, which generation, and as far as where

    def captured(self, at: Address) -> list[tuple[str, int, int]]:
        source = Address(at.device, at.source)
        if source not in self._captured:
            noted = self._vault.root / "devices" / at.device / "sources" / f"{disk_name(at.source)}.jsonl"
            records = map(json.loads, noted.read_bytes().split(b"\n")[:-1])
            self._captured[source] = [(r["when"], r["generation"], r["through_byte"]) for r in records]
        return self._captured[source]

    def all_before(self, at: Address, when: str) -> bool:
        """Whether every word of a source was captured by then. The seconds are whole, so not in the same one."""
        return max(self.captured(at))[0] < when

    def erased_whole(self, at: Address, *, by_anyone: bool = False) -> str | None:
        """When a person last erased all that there was of a source, or of a generation; None if something was left of
        it each time. ``by_anyone``: when siftd did, too."""
        captured = [one for one in self.captured(at) if at.generation in (None, one[1])]
        runs = {n: self._erased.get(Address(at.device, at.source, n), []) for _, n, _ in captured}
        whens = {run.when for some in runs.values() for run in some if by_anyone or not run.untimely}
        for when in sorted(whens, reverse=True):
            ends = {n: end for then, n, end in captured if then <= when}
            by_then = {n: [r for r in runs[n] if r.when <= when or (r.untimely and not by_anyone)] for n in ends}
            if ends and all(_gone_to(by_then[n]) >= end for n, end in ends.items()):
                return when
        return None


def _gone_to(runs: Iterable[_Run]) -> float:
    """As far as where a log is erased from its beginning."""
    end = 0.0
    for run in sorted(runs, key=lambda run: run.first):
        end = max(end, run.first + run.size) if run.first <= end else end
    return end


def _erased_beside_rows(
    vault: Reader, erased: Iterable[Generation], times: _Times, cut: Mapping[tuple[str, str], Cut]
) -> tuple[list[Span], dict[Address, str], set[Address]]:
    """What there is of a conversation both as its log and as rows of ``siftd.db``, where one of them is erased. Rows of
    one that is erased whole go: they are of that one conversation, and older. So does either, all of it, if every word
    was captured before the other was erased whole. And the copies of which nobody can tell: the others, where a
    conversation was erased in part or went on, but for a log that was erased too and went on."""
    gone: set[str] = set()
    whole_at: dict[str, str] = {}  # by what a copy may be called, when the other was last erased whole; "" for never
    for gen in erased:
        cls = classify_vault_source(gen.address.source)
        if cls is None or cls.kind != "primary" or cls.harness_seg == OLD_NAMES:
            continue  # nothing said is in it
        imported = imported_ref(gen.address.source)
        named = cut.get((gen.address.device, gen.address.source), Cut()).refs
        refs = {imported} if imported is not None else named or _named_by_log(gen.address.source)
        copies = {imported_source(ref, kind) for ref in refs for kind in (OLD_ROWS, OLD_MORE)}
        if gen.current and sum(size for _, size in gen.erased) >= gen.through_byte:
            gone.update(imported_source(ref, kind) for ref in refs for kind in OLD_KINDS)
            copies = set()
            if imported is not None:
                harness, sid = parse_session_ref(imported)
                copies = {f"{harness}/{encode_segment(sid)}"}
        when = times.erased_whole(Address(gen.address.device, gen.address.source)) or ""
        whole_at |= {name: max(whole_at.get(name, ""), when) for name in copies}
    spans: list[Span] = []
    older: dict[Address, str] = {}
    unsure: set[Address] = set()
    for at in vault.sources() if gone or whole_at else ():
        called = whole_at.keys() & _copy_names(at.source)
        if at.source not in gone and not called:
            continue
        gens = _unless_damaged(vault, at, unsure, _generations, at)
        left = [gen.address for gen in gens if not gen.erased]
        if at.source in gone:
            spans += map(Span, left)
        elif not left if imported_ref(at.source) else not gens or begins_erased(gens[0]):
            continue
        elif times.all_before(at, when := max(whole_at[name] for name in called)):
            older[at] = when
        else:
            unsure.update(left if imported_ref(at.source) else {gens[-1].address})
    return spans, older, unsure


def begins_erased(gen: Generation) -> bool:
    """Whether what is erased of a log is its beginning, as far as some capture of it went: it was erased whole, and
    what is there now it said since. Of that, something may be erased again."""
    end = 0
    for first, size in sorted(gen.erased):
        if first != end:
            break
        end += size
    return any(chunk.first_byte + chunk.bytes == end for chunk in gen.chunks)


def _named_by_log(source: str) -> set[str]:
    """The conversations that a log's name may be of, by reference."""
    refs = set()
    for name in _copy_names(source):
        harness, _, sid = name.partition("/")
        with contextlib.suppress(ValueError):
            refs.add(session_ref(harness, canonical_sid(harness, unquote(sid))))
    return refs


def conversation_named(source: str) -> str:
    """The conversation that a log is about by its name alone, by reference, or that name where it makes none. Several
    may be about one: its copies, and what was imported of it from ``siftd.db``."""
    return imported_ref(source) or min(_named_by_log(source), key=lambda ref: len(ref), default=source)


def has_erasures(vault_dir: Path) -> bool:
    """Whether a vault says that anything was erased."""
    return bool(erasures_told(vault_dir))


def find_erased_copies(vault: Reader) -> tuple[list[Span], list[Address]]:
    """What is still to be erased in ``vault`` as it was erased in another copy, and the copies that may hold more of
    it. It writes nothing.

    Where a conversation was erased whole, that is all that was captured of it before, with what stands beside it:
    a copy that says more, less or something else is what another machine had of it then. Of any other copy it is the
    lines that are proven to be the same; so it is of a file that has another conversation too, or may have. What is
    captured of a copy after it was erased whole was said since, or is taken for that.
    """
    erasures, times, cut = _read_erasures(vault), _Times(vault), cut_sources(vault)
    unsure: set[Address] = set()
    older: dict[Address, str] = {}  # with when the other was erased

    def is_all_of(copy: Address, erased: Cut) -> bool:
        """Whether ``copy`` names no conversation that was not in what was erased."""
        held = _conversations_at(vault, [copy]) if called_by_path(copy.source) else set[str]()
        return held is not None and held <= erased.refs

    def still_there(vault: Reader, gen: Generation, copy: Generation) -> list[Span]:
        journal = journaled(gen.address.source)
        if not journal and _is_primary(copy.address) and (copy.shape == "lines" or written_anew(copy.address.source)):
            left = sum(size for _, size in copy.erased) < copy.through_byte
            mine, other = (Address(one.address.device, one.address.source) for one in (gen, copy))
            whole = times.erased_whole(mine) if left else None
            if whole and times.all_before(other, whole) and is_all_of(other, cut[mine.device, mine.source]):
                older[other] = whole
                return []
        if not journal and _is_covered(gen, copy):
            return []
        found, more = _erased_lines_in(vault, gen, copy, erasures.stand_ins)
        if more and (journal or not times.erased_whole(copy.address, by_anyone=True)):
            unsure.add(copy.address)
        return found

    spans = [*_compared(vault, erasures.generations, still_there, unsure)]
    rows, logs_older, untold = _erased_beside_rows(vault, erasures.generations, times, cut)
    older |= logs_older
    all_of_it = [
        at
        for at in vault.sources()
        for up in (at.source, *_folders(at.source))
        if (when := older.get(Address(at.device, up))) and (not _is_primary(at) or times.all_before(at, when))
    ]
    unsure = {at for at in unsure | untold if Address(at.device, at.source) not in older}
    return [*dict.fromkeys([*spans, *rows, *map(Span, all_of_it)])], sorted(unsure, key=lambda at: str(at))


def spread_erasures(vault: Vault) -> Erased:
    """Erase in every copy of a log what is erased in one of them.

    A log has another copy when a second device captured it, or when its file was rewritten or moved and captured
    again. ``rawcask`` erases the lines it is told to and leaves finding the copies to its caller; until they are
    erased too, the text stays in the vault and in the index. The records go in this device's own erasure log.
    Run it after another device's captures or erasures arrive. It writes nothing when every copy agrees.

    Only what :func:`find_erased_copies` finds is erased. ``held_by`` names the copies that may hold more of it.
    """
    return erase_copies(vault, *find_erased_copies(vault))


def erase_copies(vault: Vault, spans: Collection[Span], unsure: Iterable[Address]) -> Erased:
    """What :func:`spread_erasures` does with what :func:`find_erased_copies` found."""
    done = _erase_all(vault, spans, reason=_SPREAD_REASON) if spans else Erased((), ())
    return Erased(done.removed, tuple(sorted({*done.held_by, *unsure}, key=lambda at: str(at))))


def _erase_all(vault: Vault, spans: Collection[Span], *, reason: str, settle: bool = False, gc: bool = False) -> Erased:
    """``vault.erase_many``, also where what the vault has noted of another log is damaged.

    ``rawcask`` records what is erased, and then sweeps the chunks that no log needs any more. Of a damaged log nobody
    can tell what it needs, so the text stays on the disk until the damage is mended or taken away, and that it goes
    then stays :class:`Owing`. It is erased all the same, and shown nowhere; ``held_by`` names it.
    """
    records = vault.root / "devices" / vault.device / "erasures.jsonl"
    before = records.stat().st_size if records.exists() else 0
    try:
        with Owing(vault.root) as owing:
            owing.note()
            done = vault.erase_many(spans, reason=reason)
            swept = vault.settle(gc=gc) if settle else ()
    except (VaultError, OSError) as exc:
        on_record = records.exists() and records.stat().st_size > before  # A refusal writes nothing.
        if gc or not on_record or not _is_of_one_source(vault, exc):
            raise
        return Erased((), tuple(dict.fromkeys(_generation_of(span.at) for span in spans)))
    return Erased(tuple(sorted({*done.removed, *swept})), done.held_by)


def _folders(source: str) -> list[str]:
    """The sources that ``source`` lies below, if they are any."""
    parts = source.split("/")
    return ["/".join(parts[:n]) for n in range(1, len(parts))]


def erase_source(
    vault: Vault,
    address: Address,
    *,
    reason: str = "",
    settle: bool = True,
    gc: bool = False,
) -> Erased:
    """Erase a line, generation, or whole source in every copy ``vault`` holds, and optionally settle chunks.

    A copy is another capture of the same log. What it says at the same line, word for word, is erased with it. Where
    one of the two cannot be read nobody can tell, and ``held_by`` names the copy.
    Of a journal, the lines stay that only name something: by them the next capture knows what was erased, and adds a
    row again only when it says something else.
    """
    return erase_sources(vault, [address], reason=reason, settle=settle, gc=gc)


def erase_sources(
    vault: Vault,
    addresses: Iterable[Address],
    *,
    refs: Collection[str] | None = None,
    reason: str = "",
    settle: bool = True,
    gc: bool = False,
) -> Erased:
    """:func:`erase_source` of several, all of them or none, going over the vault once for all.

    With ``refs``, a journal loses what those conversations say and keeps the others. No other log can.

    Where a log :func:`keeps_several`, nobody could say afterwards which conversations something was erased from, and
    ``siftd.db`` may have more of them. So the record says it, at the head of the reason: those ``refs``, or all that
    say something at these addresses. It does not where the log cannot be read.
    """
    addresses = list(dict.fromkeys(addresses))
    several = [at for at in addresses if keeps_several(at.source)]
    unsure: set[Address] = set()
    spans: list[Span] = []
    for at in [at for at in addresses if journaled(at.source) and _is_primary(at)]:
        try:
            spans += _said_in_journal(vault, at, refs, unsure)
        except Exception as exc:
            if refs is not None or at.line is not None or _is_of_the_store(vault, exc):
                raise
            continue  # Nobody can tell its lines apart, so it goes as any other log does, with those that name things.
        addresses.remove(at)
    whole = {(at.device, at.source) for at in addresses if at.generation is None and at.line is None}
    below = [at for at in vault.sources() if any((at.device, up) in whole for up in _folders(at.source))]
    erasing = [*addresses, *below]
    gens: dict[Address, Generation] = {}
    lines: dict[Address, list[int | None]] = {}
    for at in (at for at in erasing if not _is_facts(at)):
        for gen in _generations(vault, _generation_of(at)):
            gens[gen.address] = gen
            lines.setdefault(gen.address, []).append(at.line)
    own = whole | {(at.device, at.source) for at in below}
    named = _conversations_at(vault, several) if refs is None else refs

    def said_there_too(vault: Reader, gen: Generation, copy: Generation) -> list[Span]:
        if (copy.address.device, copy.address.source) in own:
            return []
        return [span for line in lines[gen.address] for span in _same_lines(vault, gen, line, copy)]

    for at in erasing:
        # What was captured since these were read stays: nobody has named the conversations in it.
        read = gens.values() if at in several and at.line is None and refs is None and named is not None else ()
        spans += [_all_there(gen) for gen in read if _is_in(gen.address, at)] or [Span(at)]
    spans += _compared(vault, gens.values(), said_there_too, unsure)
    if several and named is not None:
        reason = naming(named, reason)  # in the record of each capture, so that all of them go at once, or none
    done = _erase_all(vault, spans, reason=reason, settle=settle, gc=gc)
    return Erased(done.removed, tuple(sorted({*done.held_by, *unsure}, key=lambda at: str(at))))


def _is_in(gen: Address, at: Address) -> bool:
    return (gen.device, gen.source) == (at.device, at.source) and at.generation in (None, gen.generation)


def _all_there(gen: Generation) -> Span:
    """All of ``gen`` as it was read, and nothing that it gains later."""
    return Span(replace(gen.address, line=1), gen.through_line) if gen.through_line else Span(gen.address)


def _conversations_at(vault: Reader, addresses: Iterable[Address]) -> set[str] | None:
    """The conversations that logs which keep several of them have something of at ``addresses``; None where nobody can
    tell, as one of them cannot be read."""
    found: set[str] = set()
    for at in addresses:
        try:
            for gen in _generations(vault, _generation_of(at)):
                if sum(size for _, size in gen.erased) < gen.through_byte:
                    found |= _conversations_in(vault, gen, at.line)
        except Exception as exc:
            if _is_of_the_store(vault, exc):
                raise
            return None
    return found


def _conversations_in(vault: Reader, gen: Generation, line: int | None) -> set[str]:
    """Those of :func:`_conversations_at` in one generation, at ``line`` or anywhere. A line that says nothing by itself
    is of the conversation that the one before it is of."""
    harness = _BY_NAME[gen.address.source.partition("/")[0]]
    bundle = reconstruct_bundle(vault, harness, Address(gen.address.device, gen.address.source), generation=gen).bundle
    held: dict[int, set[str]] = {0: set()}  # by the line
    ref = None
    for _, record, at in records(bundle):
        if isinstance(record, Session):
            ref = session_ref(harness.name, canonical_sid(harness.name, record.external_id))
        if ref is not None:
            held.setdefault(at.n if at is not None else 0, set()).add(ref)
    return set().union(*held.values()) if line is None else held[max(n for n in held if n <= line)]


def log_of_part(at: Address) -> Address:
    """The generation that a line is of, and the log that something stands beside."""
    cls = classify_vault_source(at.source)
    if cls is None or cls.kind == "primary":
        return _generation_of(at)
    return Address(at.device, cls.parent_source)


def _is_primary(at: Address) -> bool:
    cls = classify_vault_source(at.source)
    return cls is not None and cls.kind == "primary"


def _is_of_the_store(vault: Reader, exc: Exception) -> bool:
    return isinstance(exc, (VaultError, OSError)) and not _is_of_one_source(vault, exc)


def _said_in_journal(vault: Vault, at: Address, refs: Collection[str] | None, unsure: set[Address]) -> list[Span]:
    """What there is to erase of a journal and of every copy of it, where the same rows are other lines: the line that
    ``at`` names, or what the conversations ``refs`` say, or with None any. A copy that nobody can read is put with
    those ``unsure``; ``at`` itself has to be read."""
    harness = journaled(at.source)
    assert harness is not None
    text: bytes | None = None

    def said_in(vault: Reader, gen: Generation) -> list[Span]:
        if text is not None:
            return _spans(line for line in vault.lines(gen.address) if line.data == text)
        bundle = reconstruct_bundle(vault, harness, _generation_of(gen.address), generation=gen).bundle
        said = set(said_lines(bundle, refs))
        return _spans(line for line in vault.lines(gen.address) if line.address.line in said)

    def said_there_too(vault: Reader, _gen: Generation, copy: Generation) -> list[Span]:
        try:
            return said_in(vault, copy)
        except Exception as exc:
            if _is_of_the_store(vault, exc):
                raise
            unsure.add(copy.address)
            return []

    gens = _generations(vault, _generation_of(at))
    if at.line is not None:
        bundle = reconstruct_bundle(vault, harness, _generation_of(at), generation=gens[0]).bundle
        text = next((line.data for line in bundle.lines if line.n == at.line), None)
        if text is None:
            return [Span(at)]
        if at.line not in said_lines(bundle, None):
            raise ValueError(f"{at} only names what was captured, by which siftd knows what is erased")
    own = [span for gen in gens for span in said_in(vault, gen)]
    return list(dict.fromkeys([*own, *_compared(vault, gens, said_there_too, unsure)]))
