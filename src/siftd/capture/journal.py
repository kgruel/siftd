"""Sources that are a database, kept as a journal: one line for each row that is new or says something else.

``harnesslog`` makes the lines (``Harness.journal``), out of the database and the lines that are here. So such a source
is a log like any other: it grows at its end, by what changed. What no other log has is that its last line is always
one that names what was captured. No erasure reaches those lines (:func:`said_lines`), or the next capture would bring
back what was erased.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import tempfile
import time
from collections.abc import Collection, Iterator
from pathlib import Path

from harnesslog import AdapterParseError, Bundle, Harness, Line, conversation_lines, records
from harnesslog.decoders import HARNESSES
from harnesslog.records import Ignored, Session
from rawcask import Address, Pass, Reader, Vault, VaultError

from siftd.ids import canonical_sid, session_ref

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

    def so_far() -> Iterator[Line]:
        nonlocal last
        for line in read_lines(vault, at) if at.generation else ():
            last = line
            yield line

    with _alone(vault):
        try:
            at = vault.generation(at).address
        except VaultError as exc:
            if exc.code != "source-unknown":
                raise
        if (grew_at := _grew_at(path)) is None:
            return Pass(at, "missing", 0, 0, 0, ())
        if not (added := harness.journal(path, so_far())):
            return Pass(at, "unchanged", 0, 0, 0, ())
        if not force and len(added) < target and time.time() - grew_at < idle_after:
            return Pass(at, "held", 0, 0, len(added), ())
        with tempfile.TemporaryDirectory(prefix="siftd-journal-") as tmp:
            # rawcask captures files. This one is as long as the journal, and has of it only the last line, which is
            # all that rawcask looks at of what it holds, and the new ones. Its name ends as the database's does: the
            # harness reads the session's id from it.
            staged = Path(tmp, *path.absolute().parts[-3:])
            staged.parent.mkdir(parents=True)
            with staged.open("wb") as out:
                if last is not None:
                    if last.data is None or last.offset is None:
                        raise AdapterParseError(f"{at}: the last line of its journal is erased, so none can follow it")
                    out.seek(last.offset)
                    out.write(last.data)
                out.write(added)
            return vault.capture(source, staged, target=target, seal="complete")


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
