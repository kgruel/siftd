"""OpenCode's database without the conversations that were erased from the vault.

OpenCode keeps all its conversations in one database, and the vault has that file as it is, once for each time that it
changed. It still has what was erased here, so whatever changed in it next would bring all of that in again. From then
on a copy is captured, with the others alone. The copy is a new database, as the old text may stand in what is free
again of a page. And it has only the tables that harnesslog reads, for of any other nobody knows what it holds.

It is the one place where siftd knows a harness's tables. It goes when harnesslog makes a journal of OpenCode's
database, as it does of Pi Roam's: that says of each row whose it is (:mod:`siftd.capture.journal`).
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Container
from contextlib import closing
from pathlib import Path

from harnesslog import Bundle, records
from harnesslog.decoders.opencode import HARNESS
from harnesslog.records import CONTENT_REVISION_ATTRIBUTE, Session

from siftd.ids import canonical_sid, session_ref

#: The tables, each with the column that names the conversation. What comes first is the same in each copy up to where
#: something was added, and the vault keeps that once. So the largest do.
TABLES = {
    "part": "session_id",
    "session_part": "session_id",
    "message": "session_id",
    "session_message": "session_id",
    "session": "id",
    "session_v2": "id",
}
_NAMING = ("session", "session_v2")  # those with a row for each conversation


class CannotLeaveOut(ValueError):
    """What was erased cannot be left out of a copy that has all the rest as the database does."""


def has_any(refs: Container[str], database: Path) -> bool:
    """Whether any of these conversations is in OpenCode's ``database``."""
    with closing(_connect(database)) as conn:
        return any(_ref_of(id_) in refs for table in _stored(conn) & {*_NAMING} for id_ in _ids(conn, table))


def as_it_stands(database: Path, copy: Path) -> Path:
    """``copy``, as the last commit left ``database``, while OpenCode may be writing to it."""
    with closing(_connect(database)) as theirs, closing(_connect(copy, new=True)) as ours:
        theirs.backup(ours)
    return copy


def copy_without(refs: Container[str], database: Path, copy: Path) -> Path:
    """``copy``, with what harnesslog reads of ``database`` but the conversations ``refs``. The same database and the
    same ``refs`` make the same bytes."""
    with closing(_connect(database)) as theirs:
        stored = _stored(theirs)
        kept = {id_ for table in _NAMING if table in stored for id_ in _ids(theirs, table) if _ref_of(id_) not in refs}
    there = {table: column for table, column in TABLES.items() if table in stored}
    with closing(_connect(copy, new=True)) as conn:
        conn.execute("PRAGMA synchronous = OFF")  # it is read once, and thrown away
        conn.execute("ATTACH ? AS theirs", (str(database),))
        conn.execute("CREATE TEMP TABLE kept (id PRIMARY KEY)")
        conn.executemany("INSERT INTO kept VALUES (?)", ((id_,) for id_ in kept))
        for table, column in there.items():
            # The plus is there for the rows to keep their order, and not to get that of an index.
            rows = f"SELECT * FROM theirs.{table} WHERE +{column} IN (SELECT id FROM kept)"
            conn.execute(f"CREATE TABLE main.{table} AS {rows}")
        for table, column in there.items():
            conn.execute(f"CREATE INDEX main.of_{table} ON {table} ({column})")
        conn.commit()
    return copy


def compare(copy: Path, database: Path, *, but: Container[str]) -> None:
    """Raise :class:`CannotLeaveOut` unless harnesslog reads of ``copy`` what it does of ``database``, ``but`` for
    those: a newer OpenCode may keep its conversations in tables that are not among :data:`TABLES`."""
    there = {ref: said for ref, said in _read(database).items() if ref not in but}
    with contextlib.suppress(Exception):  # whatever harnesslog misses in a copy that lacks a table
        if _read(copy) == there:
            return
    raise CannotLeaveOut(f"{database} has more than a copy of it would")


def _read(database: Path) -> dict[str, str]:
    """Every conversation that harnesslog reads there, with a sum of all that it reads of it."""
    found = (rec for _, rec, _ in records(Bundle.of(HARNESS, database)) if isinstance(rec, Session))
    return {_ref_of(rec.external_id): rec.attributes[CONTENT_REVISION_ATTRIBUTE] for rec in found}


def _connect(database: Path, *, new: bool = False) -> sqlite3.Connection:
    """To OpenCode's own only to read it, and to a copy to make it."""
    return sqlite3.connect(f"{database.absolute().as_uri()}?mode={'rwc' if new else 'ro'}", uri=True)


def _stored(conn: sqlite3.Connection) -> set[str]:
    """The tables there. A view is none, and what one computes is not read."""
    return {name for (name,) in conn.execute("SELECT name FROM sqlite_schema WHERE type = 'table' AND rootpage > 0")}


def _ids(conn: sqlite3.Connection, table: str) -> list[str]:
    return [id_ for (id_,) in conn.execute(f"SELECT id FROM {table}") if isinstance(id_, str) and id_.strip()]


def _ref_of(external_id: str) -> str:
    return session_ref(HARNESS.name, canonical_sid(HARNESS.name, external_id))
