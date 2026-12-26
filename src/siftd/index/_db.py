"""Shared index error types, read-only connection wrapper, kept values, and ID/prefix resolvers."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterator, Mapping
from pathlib import Path
from typing import Any

import harnesslog

from siftd import __version__
from siftd.capture.vault import RAN_OUT
from siftd.index import schema as idx_schema
from siftd.index.schema import INDEX_SCHEMA_VERSION, open_index_ro, read_schema_version
from siftd.index.stamp import FOLD_VERSION, made_with_newer

#: What makes the indexes of this siftd: an index notes it.
MADE_BY = {"siftd": __version__, "harnesslog": harnesslog.__version__}


class IndexBusyError(Exception):
    """Raised when SQLite reports busy/locked beyond ``busy_timeout``."""


class IndexUnavailableError(Exception):
    """Raised when the index database does not exist, is unreadable, or was written by another version."""


class NewerIndexError(IndexUnavailableError):
    """Raised instead of changing an index that a newer siftd made, or of reading one whose tables it changed.

    ``made_with`` says with what: only the version of the newer one can do more with it."""

    def __init__(self, name: str = "siftd", *, made: str | None = None, own: str = __version__) -> None:
        versions = f" ({made}, and this is {own})" if made not in (None, own) else ""
        self.made_with = f"a newer {name}{versions}"
        super().__init__(
            f"the index was made with {self.made_with}: upgrade this one (`siftd upgrade`), start it again if it has "
            "been running since before an upgrade, or make the index anew with this one (`siftd rebuild`), which "
            "takes many minutes with thousands of conversations"
        )


class StoresGoneError(FileNotFoundError):
    """Raised instead of changing an index whose conversations came from folders or files that are not there now."""


class AmbiguousPrefixError(ValueError):
    """Raised when what was asked for, a name or the beginning of an ID, matches more than one entity."""

    def __init__(self, prefix: str, matched_ids: list[str], total: int, *, noun: str = "conversations") -> None:
        self.prefix, self.matched_ids, self.total, self.noun = prefix, list(matched_ids[:5]), total, noun
        more = ", ..." if total > len(self.matched_ids) else ""
        super().__init__(f"{prefix!r} matches {total} {noun}: {', '.join(self.matched_ids)}{more}")

    def to_dict(self) -> dict[str, Any]:
        """What a server answers with, so that a page can offer the ones it fits (the first five of ``total``)."""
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


def ran_out(exc: BaseException) -> bool:
    """Whether the machine ran out of something, such as room on the disk. That is nothing an index is at fault for, and
    to make it anew takes more of it."""
    if isinstance(exc, sqlite3.Error):
        return (getattr(exc, "sqlite_errorcode", 0) & 0xFF) == sqlite3.SQLITE_FULL
    return isinstance(exc, OSError) and exc.errno in RAN_OUT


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
        if newer := newer_index(read_index_meta(conn)):
            raise newer
        raise IndexUnavailableError("index was written by another version of siftd; run 'siftd ingest' to make it anew")


def read_index_meta(conn: sqlite3.Connection) -> dict[str, str]:
    return {str(key): str(value) for key, value in conn.execute("SELECT key, value FROM index_meta")}


def newer_index(meta: Mapping[str, str], stamp: str | None = None) -> NewerIndexError | None:
    """What to say of an index with this ``index_meta`` that a newer siftd made in another form: with other tables, or
    other things in them. Given the build ``stamp`` of what this siftd would make of the same stores, also of one that
    is newer only in its prices, or in how the logs were read: this one reads and tags that like its own, but does not
    make it anew (:func:`siftd.index.stamp.made_with_newer`)."""
    form = json.dumps({"schema_version": INDEX_SCHEMA_VERSION, "fold_version": FOLD_VERSION})
    with contextlib.suppress(LookupError, ValueError, TypeError, AttributeError):  # it does not say what made it
        if name := made_with_newer(meta, stamp=stamp or form, releases=MADE_BY):
            return NewerIndexError(name, made=json.loads(meta.get("made_by") or "{}").get(name), own=MADE_BY[name])
    return None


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
        raise IndexUnavailableError("there is no index yet; run 'siftd ingest' to make it")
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


def leave_a_newer(index_path: Path, stamp: str) -> None:
    """Raise :class:`NewerIndexError` where the index that stands is none for this siftd to replace."""
    meta: dict[str, str] = {}
    with contextlib.suppress(IndexUnavailableError, sqlite3.DatabaseError):
        with ro_connection(index_path, any_version=True) as conn:
            meta = read_index_meta(conn)
    if newer := newer_index(meta, stamp):
        raise newer


@contextlib.contextmanager
def index_to_change(index_path: Path, *, may_lack: bool) -> Iterator[sqlite3.Connection | None]:
    """The index, locked: committed at the end, and as it was when anything is refused, as where a newer siftd made it.
    ``may_lack``: None where there is none that this siftd can change, as before the next ingest makes it anew."""
    with idx_schema.index_write_lock(index_path):
        conn: sqlite3.Connection | None = None
        try:
            idx_schema.recover_hot_journal(index_path)
            if index_path.is_file():
                conn = idx_schema.open_index_rw(index_path, ensure_schema=False)
                try:
                    require_index(conn)
                    if newer := newer_index(read_index_meta(conn)):
                        raise newer
                except IndexUnavailableError:
                    if not may_lack:
                        raise
                    conn.close()
                    conn = None
            elif not may_lack:
                raise IndexUnavailableError(f"index not found: {index_path}")
            yield conn
            if conn is not None:
                conn.commit()
        except sqlite3.DatabaseError as exc:
            if is_sqlite_busy(exc):
                raise IndexBusyError("index database is busy") from exc
            raise IndexUnavailableError("index database is unreadable") from exc
        finally:
            if conn is not None:
                with contextlib.suppress(sqlite3.Error):
                    conn.rollback()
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


def _ranges_of(prefix: str) -> tuple[tuple[str, str], tuple[str, str]]:
    """The two ranges of an index that hold what begins with ``prefix``: a range is found in a probe, where a pattern
    is held against every id there is. siftd's own ids are in lower case and legacy ULIDs in upper, whichever way
    they are typed."""
    low, up = prefix.lower(), prefix.upper()
    return (low, low + _AFTER_ANY), (up, up + _AFTER_ANY)


def resolve_session_row(conn: sqlite3.Connection, ref_or_id: str) -> sqlite3.Row | None:
    """Resolve a session ID; else its canonical ref, external id or an alias (a legacy ULID, or the ID it has on its
    account's own machine); else the beginning of an ID or alias. AmbiguousPrefixError when that fits several: a fork
    has its parent's external id, and two accounts' copies of one session share every name but their IDs."""
    if not (raw := (ref_or_id or "").strip()):
        return None
    if row := conn.execute("SELECT * FROM sessions WHERE id = ?", (raw,)).fetchone():
        return row
    named = conn.execute(
        "SELECT id FROM sessions WHERE canonical_ref = ? UNION SELECT id FROM sessions WHERE external_id = ? "
        "UNION SELECT session_id FROM session_aliases WHERE alias = ? ORDER BY 1",
        (raw, raw, raw),
    ).fetchall()
    if not named:
        low, up = _ranges_of(raw)
        named = conn.execute(
            "SELECT id FROM sessions WHERE id >= ? AND id < ? UNION SELECT session_id FROM session_aliases "
            "WHERE (alias >= ? AND alias < ?) OR (alias >= ? AND alias < ?) ORDER BY 1",
            (*low, *low, *up),
        ).fetchall()
    return _unique_row(conn, "sessions", raw, named, "conversations")


def resolve_event_row(conn: sqlite3.Connection, event_id_or_prefix: str) -> sqlite3.Row | None:
    """Resolve a full event ID, legacy event ULID, or unique prefix. AmbiguousPrefixError when that fits several: a
    conversation the old database says is two people's is indexed for each."""
    if not (raw := (event_id_or_prefix or "").strip()):
        return None
    if row := conn.execute("SELECT * FROM events WHERE id = ?", (raw,)).fetchone():
        return row
    named = conn.execute("SELECT id FROM events WHERE legacy_id = ? ORDER BY id", (raw,)).fetchall()
    if not named:
        # Events are most of the file.
        low, up = _ranges_of(raw)
        named = conn.execute(
            "SELECT id FROM events WHERE (id >= ? AND id < ?) OR (legacy_id >= ? AND legacy_id < ?) ORDER BY id",
            (*low, *up),
        ).fetchall()
    return _unique_row(conn, "events", raw, named, "events")
