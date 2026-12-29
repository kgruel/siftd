"""Sources that are a database, kept as a journal: one line for each row that is new or says something else.

``harnesslog`` makes the lines (``Harness.journal``), out of the database and the lines that are here. So such a source
is a log like any other: it grows at its end, by what changed. What no other log has is that its last line is always
one that names what was captured. siftd erases none of those, nor the one that names a conversation
(:func:`said_lines`), for by them the next capture knows what was erased, and what is said later has its place. Where
such a line is gone all the same, by whatever wrote an erasure, the journal is begun anew (:func:`_anew`).
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
import time
from collections.abc import Collection, Iterable, Iterator
from dataclasses import replace
from itertools import groupby
from pathlib import Path, PurePath

from harnesslog import Bundle, Harness, Line, conversation_lines, records, said_again
from harnesslog.decoders import HARNESSES
from harnesslog.records import Ignored, Session
from rawcask import Address, Pass, Reader, Span, Vault, VaultError
from rawcask.address import disk_name

from siftd.ids import canonical_sid, session_ref

_TO_SECOND = len("2026-12-24T10:00:00")

BEGUN_ANEW = "erased in the generation before"  # why something is erased from a journal that was begun anew
_BLANK = b"\n"  # what stands in a journal begun anew for a line that was erased from the one before

_JOURNALED = {harness.name: harness for harness in HARNESSES if harness.journal is not None}


def journaled(source: str) -> Harness | None:
    """The harness of the source in the vault, if its logs are journals."""
    return _JOURNALED.get(source.partition("/")[0])


def read_lines(vault: Reader, at: Address) -> Iterator[Line]:
    """The sealed lines of a generation, as harnesslog takes them, each as it is asked for."""
    return (Line(line.address.line or 0, line.offset, line.data) for line in vault.lines(at))


def capture_journal(
    vault: Vault, harness: Harness, source: str, path: Path, *, target: int, idle_after: float, force: bool
) -> Pass:
    """Add to ``source`` what the database at ``path`` says and the journal does not yet.

    As ``Vault.capture`` does, it holds back what a session that was written to in the last ``idle_after`` seconds has
    added, until that is ``target`` bytes: a row that is still changing would be a line each time. AdapterParseError
    when the database cannot be read.
    """
    assert harness.journal is not None
    at = Address(vault.device, source)
    last: Line | None = None
    blank: list[int] = []
    holes = False

    def so_far() -> Iterator[Line]:
        nonlocal last, holes
        for line in read_lines(vault, at) if at.generation else ():
            last = line
            holes |= line.data is None
            if line.data == _BLANK:
                blank.append(line.n)
            yield line

    with _alone(vault):
        try:
            at = vault.generation(at).address
        except VaultError as exc:
            if exc.code != "source-unknown":
                raise
        if (grew_at := _grew_at(path)) is None:
            return Pass(at, "missing", 0, 0, 0, ())
        added = harness.journal(path, so_far())
        _erase_blank(vault, at, blank)  # if whoever began it anew was stopped before that
        if not added:
            return Pass(at, "unchanged", 0, 0, 0, ())
        unnamed = (holes or bool(blank)) and bool(unnamed_lines(read_lines(vault, at)))
        # Where nobody can tell what was erased, some goes of what is said until the journal is begun anew: do not wait.
        if not force and not unnamed and len(added) < target and time.time() - grew_at < idle_after:
            return Pass(at, "held", 0, 0, len(added), ())
        ended = last is not None and last.data is None
        anew = _anew(vault, at, harness, path, ended=ended, unnamed=unnamed) if holes or blank else None
        if ended and anew is None:
            return Pass(at, "unchanged", 0, 0, 0, ())
        with tempfile.TemporaryDirectory(prefix="siftd-journal-") as tmp:
            # rawcask captures files. This one is as long as the journal, and has of it only the last line, which is
            # all that rawcask looks at of what it holds, and the new ones. Its name ends as the database's does: the
            # harness reads the session's id from it.
            staged = Path(tmp, *path.absolute().parts[-3:])
            staged.parent.mkdir(parents=True)
            with staged.open("wb") as out:
                if anew is not None:
                    out.writelines(anew)
                else:
                    if last is not None and last.data is not None and last.offset is not None:
                        out.seek(last.offset)
                        out.write(last.data)
                    out.write(added)
            captured = vault.capture(source, staged, target=target, seal="complete")
        _erase_blank(vault, captured.address, [n for n, line in enumerate(anew or (), 1) if line == _BLANK])
        return captured


def _anew(
    vault: Reader, at: Address, harness: Harness, path: Path, *, ended: bool, unnamed: bool
) -> list[bytes] | None:
    """The lines of the generation to follow ``at`` where that cannot go on, None where it can. It cannot after a last
    line that is erased (``ended``); nor where something is erased and nothing names it (``unnamed``), for that would
    come back; nor where the line that names a conversation is, for what is said in it later would have no place.

    They are a journal of all that the database says now, blank where it was erased from ``at``. It names what is blank
    as any capture does, so that comes back only when its row says something else. What is ``unnamed`` is not among what
    still stands, nor is it a row that was written after the last capture, by a time of its own. All others are blank
    then. So of what is new since that capture this loses the rows that have no time, which say how the work went on,
    and what an older row says now.
    """
    assert harness.journal is not None
    whole = Bundle.of(harness, path, harness.journal(path, ())).lines  # none while the database is empty
    erased = set(said_again(read_lines(vault, at), whole))
    if unnamed:
        standing = {line.data for line in read_lines(vault, at)}
        later = _written_after(_last_captured(vault, at), harness, path, whole)
        erased |= {line.n for line in whole[:-1] if line.data not in standing and line.n not in later}
    names = naming_lines(harness, path, [line for line in whole if line.n in erased])
    if not whole or not (ended or unnamed or names):
        return None
    return [_BLANK if line.n in erased - names else line.data or b"" for line in whole]


def _last_captured(vault: Reader, at: Address) -> str:
    """When the vault noted something of the log at ``at`` last: all that is there was read from the database before."""
    noted = vault.root / "devices" / at.device / "sources" / f"{disk_name(at.source)}.jsonl"
    return json.loads(noted.read_bytes().split(b"\n")[-2])["when"]


def _written_after(when: str, harness: Harness, path: PurePath, lines: tuple[Line, ...]) -> set[int]:
    """Which of these rows are from a later second than ``when``. None, if one is a riddle to harnesslog."""
    times: dict[int, str] = {}
    try:
        for _, rec, line in records(Bundle(harness, path, lines)):
            if line is not None and (at := getattr(rec, "at", None)) is not None:
                times[line.n] = min(at, times.get(line.n, at))
    except Exception:
        return set()
    return {n for n, at in times.items() if at[:_TO_SECOND] > when[:_TO_SECOND]}


def _erase_blank(vault: Vault, at: Address, blank: list[int]) -> None:
    """Have it on record that these lines of ``at`` are erased ones: whoever looks for what was erased goes by that.
    Their text is not in the vault, so it is enough to have it on record where a damaged log lets nothing be settled."""
    runs = ([n for _, n in run] for _, run in groupby(enumerate(blank), lambda each: each[1] - each[0]))
    if spans := [Span(replace(at, line=run[0]), len(run)) for run in runs]:
        with contextlib.suppress(VaultError):
            vault.erase_many(spans, reason=BEGUN_ANEW)


def unnamed_lines(journal: Iterable[Line]) -> list[int]:
    """The erased lines of a journal of which nobody can tell what they said. The line that ends a capture names those
    before it, each with a sum, also when they are erased; and where it is erased itself, nothing names them."""
    unnamed: list[int] = []
    n = 0
    for line in journal:
        n = line.n
        if line.data is None:
            unnamed.append(n)
        elif (named := _named(line.data)) is not None:
            while unnamed and unnamed[-1] >= n - named - 1:  # with the line that ended the capture before
                unnamed.pop()
    return [each for each in unnamed if each != n]


def _named(line: bytes) -> int | None:
    """How many lines before this one it names, if it is one that ends a capture."""
    if not line.startswith(b'{"captured":'):
        return None
    try:
        return sum(said is not None for _, said in json.loads(line)["captured"])
    except (ValueError, TypeError, RecursionError):
        return None


def said_lines(bundle: Bundle, refs: Collection[str] | None) -> list[int]:
    """The lines of a journal that hold what the conversations ``refs`` say, or with None what any says: all but those
    that name a conversation or what was captured, and hold no text."""
    if refs is None:
        naming = {
            line.n
            for _, rec, line in records(bundle)
            if line and (isinstance(rec, Session) or (isinstance(rec, Ignored) and rec.reason == "captured"))
        }
        return [line.n for line in bundle.lines if line.data is not None and line.n not in naming]
    name = bundle.harness.name
    return sorted(
        n
        for external_id, lines in conversation_lines(bundle).items()
        if session_ref(name, canonical_sid(name, external_id)) in refs
        for n in lines
    )


def naming_lines(harness: Harness, path: PurePath, lines: Iterable[Line]) -> set[int]:
    """Which of these rows of a journal only name something and hold no text. None, if one is a riddle to harnesslog:
    then nobody can tell them apart, and what is to be erased goes with what names it."""
    bundle = Bundle(harness, path, tuple(lines))
    try:
        return {line.n for line in bundle.lines}.difference(said_lines(bundle, None))
    except Exception:
        return set()


def _grew_at(path: Path) -> float | None:
    """When the database was last written to, itself or the log beside it; None when it is not there. An empty log says
    nothing: SQLite makes one for whoever only reads."""
    try:
        grew_at = path.stat().st_mtime
    except FileNotFoundError:
        return None
    with contextlib.suppress(FileNotFoundError):
        if (log := path.with_name(f"{path.name}-wal").stat()).st_size:
            grew_at = max(grew_at, log.st_mtime)
    return grew_at


@contextlib.contextmanager
def _alone(vault: Vault) -> Iterator[None]:
    """Keep other captures of this device's journals waiting: what is to be added goes by what is there."""
    folder = vault.root / "devices" / vault.device
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)
