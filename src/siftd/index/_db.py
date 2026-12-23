"""Shared index error types, read-only connection wrapper, kept values, and ID/prefix resolvers."""

from __future__ import annotations

import contextlib
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterator
from pathlib import Path
from typing import Any

from siftd.index.schema import INDEX_SCHEMA_VERSION, open_index_ro, read_schema_version


class IndexBusyError(Exception):
    """Raised when SQLite reports busy/locked beyond ``busy_timeout``."""


class IndexUnavailableError(Exception):
    """Raised when the index database does not exist, is unreadable, or was written by another version."""


class AmbiguousPrefixError(ValueError):
    """Raised when an ID prefix matches more than one entity."""

    def __init__(self, prefix: str, matched_ids: list[str], total: int, *, noun: str = "conversations") -> None:
        self.prefix, self.matched_ids, self.total, self.noun = prefix, list(matched_ids[:5]), total, noun
        super().__init__(f"prefix {prefix!r} matches {total} {noun}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "error": str(self),
            "kind": "ambiguous_prefix",
            "prefix": self.prefix,
            "matched_ids": list(self.matched_ids),
            "noun": self.noun,
            "total": self.total,
        }


_SQLITE_READONLY_ROLLBACK = getattr(sqlite3, "SQLITE_READONLY_ROLLBACK", 776)


def is_sqlite_busy(exc: BaseException) -> bool:
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        return (code & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _open_read_snapshot(index_path: Path) -> sqlite3.Connection:
    for attempt in range(3):
        conn = open_index_ro(index_path)
        try:
            conn.execute("BEGIN")
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
            return conn
        except sqlite3.OperationalError as exc:
            with contextlib.suppress(sqlite3.Error):
                conn.close()
            if getattr(exc, "sqlite_errorcode", None) != _SQLITE_READONLY_ROLLBACK or attempt == 2:
                raise
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.close()
            raise
    raise AssertionError("unreachable")


def require_index(conn: sqlite3.Connection, *, any_version: bool = False) -> None:
    """Refuse a database that is no index, or one of another version than this siftd reads (unless ``any_version``):
    its tables are others, and an answer from them would be a guess."""
    version = read_schema_version(conn)
    if version is None:
        raise IndexUnavailableError("index database is uninitialized")
    if version != INDEX_SCHEMA_VERSION and not any_version:
        raise IndexUnavailableError("index was written by another version of siftd; run 'siftd ingest' to make it anew")


@contextlib.contextmanager
def ro_connection(index_path: Path, *, any_version: bool = False) -> Iterator[sqlite3.Connection]:
    """Open a read-only index snapshot via ``schema.open_index_ro`` with domain error mapping.

    Holds a ``BEGIN`` read transaction (SQLite ``SHARED`` lock) for the full read call
    (including Python row building) so each call reads a single consistent snapshot and
    pre-swap readers never hit ``SQLITE_READONLY_ROLLBACK`` (776) on a post-swap journal.

    Only an index of this siftd's own version opens (:func:`require_index`); ``any_version`` is for the health check,
    which has to say that another one stands there.

    Known cost: in SQLite's unix VFS, 4+ back-to-back reader threads in one process (e.g.
    ``serve`` above ~400 reads/s) keep the in-process ``SHARED`` count continuously non-zero
    without checking ``PENDING``. A cross-process in-place ``update_index`` can wait its full
    5 s ``busy_timeout`` while holding ``index.db.lock`` and raise :class:`IndexBusyError`
    (mapped to ``Unavailable(retry_after=1)``), causing live tag writes to queue behind that
    wait (3-5 s latency). Nothing is corrupted and the next ingest catches up; pausing ~20 ms
    between reads or running readers in separate processes eliminates the starvation.
    """
    if not index_path.is_file():
        raise IndexUnavailableError("index database not found")
    conn: sqlite3.Connection | None = None
    ready = False
    try:
        conn = _open_read_snapshot(index_path)
        require_index(conn, any_version=any_version)
        ready = True
        yield conn
    except sqlite3.OperationalError as exc:
        if is_sqlite_busy(exc):
            raise IndexBusyError("index database is busy") from exc
        if not ready:
            raise IndexUnavailableError("index database is unreadable") from exc
        raise
    except sqlite3.DatabaseError as exc:
        if not ready:
            raise IndexUnavailableError("index database is unreadable") from exc
        raise
    finally:
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
            with contextlib.suppress(sqlite3.Error):
                conn.close()


class Kept[T]:
    """The last value made under each name, kept for as long as the version it was made at stands.

    ``ask`` answers with the value kept under ``name`` when it was made at ``version``, and makes it otherwise. Asks
    for one name that arrive together share one making; asks for other names do not wait for it. A making that fails
    is kept by nobody. At most ``size`` names are kept: the one asked for longest ago leaves first.

    A version is whatever the value depends on and nothing else: a digest of the rows it was read from, or, for a value
    made from the whole index, :func:`file_identity`. Every asker gets the same object, so none may change it.
    """

    def __init__(self, size: int) -> None:
        self._size, self._door = size, threading.Lock()
        self._slots: OrderedDict[Hashable, tuple[threading.Lock, list[tuple[Hashable, T]]]] = OrderedDict()

    def ask(self, name: Hashable, version: Hashable, make: Callable[[], T]) -> T:
        with self._door:
            making, held = self._slots.setdefault(name, (threading.Lock(), []))
            self._slots.move_to_end(name)
            while len(self._slots) > self._size:
                self._slots.popitem(last=False)
        with making:
            if held and held[0][0] == version:
                return held[0][1]
            held.clear()  # the old value goes before the new one is made: the two are never held together
            value = make()
            held.append((version, value))
            return value


def file_identity(path: Path) -> tuple[int, int, int, int] | None:
    """Which file stands at ``path`` and in which state, without opening it; None when there is none.

    For the index: every commit rewrites the file in place (``journal_mode=DELETE``) and every rebuild swaps in a new
    one, so these four numbers change with either. Take them before the read they name: a commit between the two then
    leaves a newer answer under an older name, which costs one more making and never hides the commit. The clock behind
    ``st_mtime_ns`` ticks every few milliseconds, so two commits inside one tick, with a read between them, look alike.
    """
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size


def _unique_row(
    conn: sqlite3.Connection, table: str, prefix: str, matches: list[sqlite3.Row], noun: str
) -> sqlite3.Row | None:
    if not matches:
        return None
    if len(matches) > 1:
        ids = [str(r["id"]) for r in matches]
        raise AmbiguousPrefixError(prefix, ids[:5], len(ids), noun=noun)
    return conn.execute(f"SELECT * FROM {table} WHERE id = ?", (matches[0]["id"],)).fetchone()


_AFTER_ANY = "\U0010ffff"  # sorts after every character an id may go on with


def _like_prefix(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def resolve_session_row(conn: sqlite3.Connection, ref_or_id: str) -> sqlite3.Row | None:
    """Resolve a session ID, canonical ref, legacy ULID alias, or unique prefix."""
    if not (raw := (ref_or_id or "").strip()):
        return None
    for sql, args in (
        # The two names with an index of their own come first: a full id is found without reading the other sessions.
        ("SELECT * FROM sessions WHERE id = ? OR canonical_ref = ? ORDER BY id LIMIT 1", (raw, raw)),
        ("SELECT * FROM sessions WHERE external_id = ? ORDER BY id LIMIT 1", (raw,)),
        (
            "SELECT s.* FROM session_aliases a JOIN sessions s ON s.id = a.session_id WHERE a.alias = ? LIMIT 1",
            (raw,),
        ),
    ):
        if row := conn.execute(sql, args).fetchone():
            return row
    pat = _like_prefix(raw)
    matches = conn.execute(
        "SELECT DISTINCT s.id FROM sessions s LEFT JOIN session_aliases a ON a.session_id = s.id WHERE s.id "
        "LIKE ? ESCAPE '\\' OR a.alias LIKE ? ESCAPE '\\' ORDER BY s.id",
        (pat, pat),
    ).fetchall()
    return _unique_row(conn, "sessions", raw, matches, "conversations")


def resolve_event_row(conn: sqlite3.Connection, event_id_or_prefix: str) -> sqlite3.Row | None:
    """Resolve a full event ID, legacy event ULID, or unique prefix."""
    if not (raw := (event_id_or_prefix or "").strip()):
        return None
    if row := conn.execute("SELECT * FROM events WHERE id = ? OR legacy_id = ? LIMIT 1", (raw, raw)).fetchone():
        return row
    # A prefix is a range of the index that holds the column, so an id nobody has costs two probes, not a read of every
    # event (which is most of the file). Event ids are lower case and legacy ULIDs upper, whichever way they are typed.
    low, up = raw.lower(), raw.upper()
    matches = conn.execute(
        "SELECT id FROM events WHERE (id >= ? AND id < ?) OR (legacy_id >= ? AND legacy_id < ?) ORDER BY id",
        (low, low + _AFTER_ANY, up, up + _AFTER_ANY),
    ).fetchall()
    return _unique_row(conn, "events", raw, matches, "events")
