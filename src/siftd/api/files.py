"""A conversation's files: what it read, edited and wrote, at which turns, and which other conversations touched them too.

``GET /api/v1/conversations/{id}/files`` reads :func:`conversation_files`. A
conversation's own files are read on the request (one indexed query). The
conversations that touched the same files come from an in-memory path index
built once from every file touch in the archive and then brought up to date
with the appended event rows. A shorter or discontinuous event sequence rebuilds
the index. The
first build always runs off the request; the request that starts it waits at
most :data:`WAIT_SECONDS` for it, and every answer until it is ready says
``shared_status: "building"`` with ``shared`` empty.

Coverage is stated, not hidden, and per conversation: one that names no file
in any call but worked through calls that touch files without naming them
(shell commands; a file call whose path is inside its input, like Codex's
``apply_patch``) says ``recorded: false`` with a note, since "no files" would
be a guess. One that named a file answers what it named; one that made neither
kind of call touched none. Paths are as the harness recorded them (absolute);
a worktree's copy of a file is a different path.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from siftd.api.stats import _Witness, db_witness
from siftd.dateparse import to_utc
from siftd.storage.file_touches import EventsHighWater

_logger = logging.getLogger(__name__)

WAIT_SECONDS = 0.25
SHARED_MAX = 50
SHARED_PATHS = 5


@dataclass
class ConversationFile:
    """One file a conversation touched: how often by operation, at which turns, first and last."""

    path: str
    basename: str
    ops: dict[str, int]
    turns: list[int]
    first_at: str | None
    last_at: str | None


@dataclass
class SharedConversation:
    """Another conversation that touched some of the same files."""

    id: str
    files: int
    paths: list[str]
    last_at: str | None


@dataclass
class FileCoverage:
    """Whether the files the conversation touched are known: false when its calls touched files without naming them."""

    harness: str | None
    recorded: bool
    note: str | None = None
    shell_commands: int = 0
    unnamed_file_calls: int = 0


@dataclass
class ConversationFiles:
    """``GET /api/v1/conversations/{id}/files``."""

    id: str
    files: list[ConversationFile] = field(default_factory=list)
    shared: list[SharedConversation] = field(default_factory=list)
    shared_status: str = "ready"
    coverage: FileCoverage | None = None


@dataclass
class _PathIndex:
    witness: _Witness
    high_water: EventsHighWater
    by_path: dict[str, dict[str, str | None]] = field(default_factory=dict)

    def add(self, rows: Iterable) -> None:
        for row in rows:
            seen = self.by_path.setdefault(row["path"], {})
            cid = row["conversation_id"]
            if cid not in seen or _later(row["timestamp"], seen[cid]):
                seen[cid] = row["timestamp"]


_LOCK = threading.RLock()
_INDEXES: dict[str, _PathIndex] = {}
_BUILDS: dict[str, threading.Thread] = {}


def clear_files_cache() -> None:
    """Forget every path index."""
    with _LOCK:
        _INDEXES.clear()


def index_building() -> bool:
    """True while a path index is being built."""
    with _LOCK:
        return any(t.is_alive() for t in _BUILDS.values())


def _build(db: Path) -> _PathIndex:
    from siftd.storage.file_touches import events_high_water, fetch_file_touches
    from siftd.storage.sqlite import open_database

    witness = db_witness(db)
    conn = open_database(db, read_only=True)
    try:
        conn.execute("BEGIN")
        index = _PathIndex(witness, events_high_water(conn))
        index.add(fetch_file_touches(conn, after_rowid=0))
        return index
    finally:
        conn.close()


def _path_index(conn, db: Path, witness: _Witness) -> _PathIndex | None:
    """The path index, current to the archive; None while a build runs off the request."""
    from siftd.storage.file_touches import events_appended, events_high_water, fetch_file_touches

    key = str(db)
    with _LOCK:
        index = _INDEXES.get(key)
        if index is not None:
            if index.witness == witness:
                return index
            high_water = events_high_water(conn)
            if events_appended(conn, index.high_water, high_water):
                index.add(fetch_file_touches(conn, after_rowid=index.high_water.rowid))
                index.witness = witness
                index.high_water = high_water
                return index
            del _INDEXES[key]
    started = None
    with _LOCK:
        running = _BUILDS.get(key)
        if running is None or not running.is_alive():
            def build() -> None:
                try:
                    built = _build(db)
                    with _LOCK:
                        _INDEXES[key] = built
                except Exception:
                    _logger.exception("files: the path index build failed")
                finally:
                    with _LOCK:
                        _BUILDS.pop(key, None)

            started = threading.Thread(target=build, name="siftd-path-index", daemon=True)
            _BUILDS[key] = started
            started.start()
    if started is not None:
        started.join(WAIT_SECONDS)
    with _LOCK:
        return _INDEXES.get(key)


def _instant(stamp: str | None) -> float:
    """A stamp as epoch seconds for ordering; an absent or unreadable one sorts first."""
    try:
        return to_utc(stamp).timestamp() if stamp else float("-inf")
    except ValueError:
        return float("-inf")


def _later(a: str | None, b: str | None) -> bool:
    """True when stamp ``a`` is a later instant than ``b`` (an unreadable stamp never is)."""
    if not a:
        return False
    if not b:
        return True
    try:
        return to_utc(a) > to_utc(b)
    except ValueError:
        return False


def _unrecorded_note(harness: str | None, shell: int, unnamed: int) -> str:
    """Why the files are not known, in counts: ``which files it touched is not recorded: codex_cli worked through 1,864 shell commands``."""
    ways = []
    if shell:
        ways.append(f"{shell:,} shell command{'s' if shell != 1 else ''}")
    if unnamed:
        ways.append(f"{unnamed:,} file call{'s' if unnamed != 1 else ''} that name{'' if unnamed != 1 else 's'} no path")
    return f"which files it touched is not recorded: {harness or 'its harness'} worked through {' and '.join(ways)}"


def conversation_files(id: str, *, db_path: Path | None = None, owner: str | None = None) -> ConversationFiles | None:
    """The files ``id`` touched and the conversations ``owner`` may see that touched them too; None for no such id."""
    from siftd.api.atlas import visible_conversation_ids
    from siftd.api.conversations import resolve_entity_id
    from siftd.paths import db_path as default_db_path
    from siftd.storage.file_touches import conversation_harness, fetch_file_touches, unnamed_file_work
    from siftd.storage.sqlite import open_database
    from siftd.storage.turns import load_turns, ordinals_by_event

    db = db_path or default_db_path()
    if not db.exists():
        raise FileNotFoundError(f"Database not found: {db}")
    witness = db_witness(db)
    conn = open_database(db, read_only=True)
    try:
        conn.execute("BEGIN")
        cid = resolve_entity_id(conn, "conversation", id, owner=owner)
        if not cid:
            return None
        touches = fetch_file_touches(conn, conversation_id=cid)
        shell, unnamed = (0, 0) if touches else unnamed_file_work(conn, cid)
        ordinal = ordinals_by_event(load_turns(conn, cid))
        harness = conversation_harness(conn, cid)
        index = _path_index(conn, db, witness)
    finally:
        conn.close()

    files: dict[str, ConversationFile] = {}
    for row in touches:
        path = row["path"]
        entry = files.get(path)
        if entry is None:
            entry = files[path] = ConversationFile(
                path=path, basename=path.rstrip("/").rsplit("/", 1)[-1].rsplit("\\", 1)[-1],
                ops={"r": 0, "e": 0, "w": 0}, turns=[], first_at=row["timestamp"], last_at=row["timestamp"],
            )
        entry.ops[row["op"]] += 1
        if (turn := ordinal.get(row["tool_call_id"])) is not None and turn not in entry.turns:
            entry.turns.append(turn)
        if _later(entry.first_at, row["timestamp"]):
            entry.first_at = row["timestamp"]
        if _later(row["timestamp"], entry.last_at):
            entry.last_at = row["timestamp"]
    for entry in files.values():
        entry.turns.sort()

    recorded = not (shell or unnamed)
    note = None if recorded else _unrecorded_note(harness, shell, unnamed)
    result = ConversationFiles(
        id=cid,
        files=list(files.values()),
        coverage=FileCoverage(
            harness=harness, recorded=recorded, note=note, shell_commands=shell, unnamed_file_calls=unnamed,
        ),
    )
    if index is None:
        result.shared_status = "building"
        return result

    visible = visible_conversation_ids(db, owner)
    agg: dict[str, SharedConversation] = {}
    with _LOCK:
        for path in files:
            for other, last in index.by_path.get(path, {}).items():
                if other == cid or other not in visible:
                    continue
                hit = agg.get(other)
                if hit is None:
                    hit = agg[other] = SharedConversation(id=other, files=0, paths=[], last_at=last)
                hit.files += 1
                if len(hit.paths) < SHARED_PATHS:
                    hit.paths.append(path)
                if _later(last, hit.last_at):
                    hit.last_at = last
    ranked = sorted(agg.values(), key=lambda s: s.id)
    ranked.sort(key=lambda s: _instant(s.last_at), reverse=True)
    ranked.sort(key=lambda s: s.files, reverse=True)
    result.shared = ranked[:SHARED_MAX]
    return result
