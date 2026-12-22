"""Shared index error types, read-only connection wrapper, and ID/prefix resolvers."""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from siftd.index.schema import open_index_ro, read_schema_version


class IndexBusyError(Exception):
    """Raised when SQLite reports busy/locked beyond ``busy_timeout``."""


class IndexUnavailableError(Exception):
    """Raised when the index database does not exist or is unreadable."""


class AmbiguousPrefixError(ValueError):
    """Raised when an ID prefix matches more than one visible entity."""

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


@contextlib.contextmanager
def ro_connection(index_path: Path) -> Iterator[sqlite3.Connection]:
    """Open a read-only index snapshot via ``schema.open_index_ro`` with domain error mapping.

    Holds a ``BEGIN`` read transaction (SQLite ``SHARED`` lock) for the full read call
    (including Python row building) so each call reads a single consistent snapshot and
    pre-swap readers never hit ``SQLITE_READONLY_ROLLBACK`` (776) on a post-swap journal.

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
        if read_schema_version(conn) is None:
            raise IndexUnavailableError("index database is uninitialized")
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


def owner_sql(session_col: str, owner: str | None) -> tuple[str, tuple[Any, ...]]:
    return (
        (f"{session_col} IN (SELECT session_id FROM session_owners WHERE owner = ?)", (owner,))
        if owner is not None
        else ("", ())
    )


def _unique_row(
    conn: sqlite3.Connection, table: str, prefix: str, matches: list[sqlite3.Row], noun: str
) -> sqlite3.Row | None:
    if not matches:
        return None
    if len(matches) > 1:
        ids = [str(r["id"]) for r in matches]
        raise AmbiguousPrefixError(prefix, ids[:5], len(ids), noun=noun)
    return conn.execute(f"SELECT * FROM {table} WHERE id = ?", (matches[0]["id"],)).fetchone()


def _like_prefix(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def resolve_session_row(conn: sqlite3.Connection, ref_or_id: str, *, owner: str | None = None) -> sqlite3.Row | None:
    """Resolve a session ID, canonical ref, legacy ULID alias, or unique prefix."""
    if not (raw := (ref_or_id or "").strip()):
        return None
    own_c, own_p = owner_sql("s.id", owner)
    own_and = f" AND {own_c}" if own_c else ""
    for sql, args in (
        # The two unique keys first: ``external_id`` alone has no index, and a session's own id must not pay its scan.
        (
            f"SELECT s.* FROM sessions s WHERE (s.id = ? OR s.canonical_ref = ?){own_and} ORDER BY s.id LIMIT 1",
            (raw, raw, *own_p),
        ),
        (f"SELECT s.* FROM sessions s WHERE s.external_id = ?{own_and} ORDER BY s.id LIMIT 1", (raw, *own_p)),
        (
            (
                f"SELECT s.* FROM session_aliases a JOIN sessions s ON s.id = a.session_id WHERE a.alias = ?{own_and} "
                "LIMIT 1"
            ),
            (raw, *own_p),
        ),
    ):
        if row := conn.execute(sql, args).fetchone():
            return row
    pat = _like_prefix(raw)
    matches = conn.execute(
        (
            "SELECT DISTINCT s.id FROM sessions s LEFT JOIN session_aliases a ON a.session_id = s.id WHERE (s.id "
            f"LIKE ? ESCAPE '\\' OR a.alias LIKE ? ESCAPE '\\'){own_and} ORDER BY s.id"
        ),
        (pat, pat, *own_p),
    ).fetchall()
    return _unique_row(conn, "sessions", raw, matches, "conversations")


def resolve_event_row(
    conn: sqlite3.Connection, event_id_or_prefix: str, *, owner: str | None = None
) -> sqlite3.Row | None:
    """Resolve a full event ID, legacy event ULID, or unique prefix (owner-scoped)."""
    if not (raw := (event_id_or_prefix or "").strip()):
        return None
    own_c, own_p = owner_sql("e.session_id", owner)
    own_and = f" AND {own_c}" if own_c else ""
    if row := conn.execute(
        f"SELECT e.* FROM events e WHERE (e.id = ? OR e.legacy_id = ?){own_and} LIMIT 1", (raw, raw, *own_p)
    ).fetchone():
        return row
    pat = _like_prefix(raw)
    matches = conn.execute(
        (
            f"SELECT e.id FROM events e WHERE (e.id LIKE ? ESCAPE '\\' OR e.legacy_id LIKE ? ESCAPE '\\'){own_and} "
            "ORDER BY e.id"
        ),
        (pat, pat, *own_p),
    ).fetchall()
    return _unique_row(conn, "events", raw, matches, "events")
