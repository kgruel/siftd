"""What ``siftd.db`` has of one conversation, taken out as it is, and read again without the file.

``siftd db import`` puts these rows in the vault, where they are a source like any other. They are rows and not a
decoded conversation, so that a mistake in the decoder can be mended later: every column of every row that is about the
conversation, and the shared rows those name. Reading them lays them in an empty database in memory and runs the
reader of ``siftd.db`` over that (:func:`siftd.legacy.reader.read_legacy_conversations`), so what comes out is what it
gives for the whole file.

Left out is what 0.17 made of these rows and could make again (``content_fts``, ``conversation_stats``,
``usage_by_conv_model``) and what is about no one conversation (its search log, pins, prices, tool aliases, tags on
folders, and those that waited for a session it never took in).

Of a conversation whose log says and counts all that these rows do, only the names are taken: its own row with the ids,
the branch and the times, its folder, whose it is and its tags. Then this stays behind: the ids of single messages, and
the tags on them; which files it was read from; and what a log has said since in another way, or was guessed: who
served a model, what a reply cost by its harness, and the value of an attribute, a title say, that both have.

The form is JSON: ``{"v": 1, "user_version": ..., "tables": {name: {"columns": [...], "rows": [[...]]}}}``. A table or a
column the file does not have is not there. NULL, whole numbers, REAL and text are JSON's own; what JSON cannot say is
an object with one key: ``blob`` or ``text`` (text that is not UTF-8) in base64, ``real`` for an infinity. The same
conversation gives the same bytes: columns go by name, rows by their key.
"""

from __future__ import annotations

import base64
import contextlib
import json
import math
import sqlite3
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from siftd.ids import canonical_sid, clean_remote, session_ref
from siftd.legacy.reader import LegacySession, open_legacy_ro, read_legacy_conversations

ROWS_VERSION = 1
_AT_ONCE = 500  # values in one IN (...): every SQLite takes 999

#: The tables whose rows are taken, and the columns their rows go by.
_KEYS: dict[str, tuple[str, ...]] = {
    "conversations": ("id",),
    "harnesses": ("id",),
    "workspaces": ("id",),
    "conversation_owners": ("conversation_id", "user_id"),
    "conversation_links": ("conversation_id", "kind"),
    "conversation_model_usage": ("conversation_id", "model_id"),
    "ingested_files": ("id",),  # which log it was read from: what its folder was called, where the row of it says less
    "events": ("id",),
    "event_response": ("event_id",),
    "event_tool_call": ("event_id",),
    "event_content": ("id",),
    "content_blobs": ("hash",),
    "attributes": ("id",),
    "tag_assignments": ("id",),
    "tags": ("id",),
    "models": ("id",),
    "providers": ("id",),
    "tools": ("id",),
}
_OF_CONVERSATION = ("conversation_owners", "conversation_links", "conversation_model_usage", "ingested_files", "events")
_OF_EVENT = ("event_response", "event_tool_call", "event_content")
#: What a tag or an attribute may be on, besides the conversation: the kinds of an event, and a block of its content.
_EVENT_KINDS, _BLOCK_KINDS = ("prompt", "response", "tool_call", "exchange"), ("block",)
#: The shared rows, by the columns that name them.
_NAMED_BY: dict[str, tuple[tuple[str, str], ...]] = {
    "harnesses": (("conversations", "harness_id"),),
    "workspaces": (("conversations", "workspace_id"),),
    "content_blobs": (("event_tool_call", "result_hash"),),
    "tools": (("event_tool_call", "tool_id"),),
    "providers": (("event_response", "provider_id"),),
    "models": (("event_response", "model_id"), ("conversation_model_usage", "model_id")),
    "tags": (("tag_assignments", "tag_id"),),
}


class RowsError(ValueError):
    """Why ``siftd.db``, or rows that were taken out of it, cannot be read. It says nothing of what is in them."""


class _OddText(bytes):
    """Text of the file that is not UTF-8, by its bytes."""


def _text(raw: bytes) -> str | _OddText:
    try:
        return raw.decode()
    except UnicodeDecodeError:
        return _OddText(raw)


@dataclass(frozen=True)
class OldConversation:
    """A conversation of ``siftd.db``: its id there, what the index calls it, and whose the file says it is."""

    id: str
    ref: str
    owners: tuple[str, ...]


@dataclass(frozen=True)
class _Table:
    columns: tuple[str, ...]
    rows: list[tuple[Any, ...]]

    def values(self, column: str) -> list[Any]:
        """What ``column`` holds, each value once and no NULL."""
        if column not in self.columns:
            return []
        at = self.columns.index(column)
        return [value for value in dict.fromkeys(row[at] for row in self.rows) if value is not None]


class OldDatabase:
    """``siftd.db``, open read-only in one snapshot (:func:`open_old_database`)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        conn.text_factory = _text
        self._conn = conn
        self._version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        self._columns: dict[str, tuple[str, ...]] = {}
        for table in _KEYS:
            if names := sorted(str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})")):
                self._columns[table] = tuple(names)

    def conversations(self) -> Iterator[OldConversation]:
        """Every conversation the index can take from the file."""
        owners: dict[str, dict[str, None]] = {}
        if "conversation_owners" in self._columns:
            for cid, user in self._conn.execute(
                "SELECT conversation_id, user_id FROM conversation_owners ORDER BY conversation_id, user_id"
            ):
                if user:
                    owners.setdefault(cid, {})[user] = None
        for cid, external_id, harness in self._conn.execute(
            "SELECT c.id, c.external_id, h.name FROM conversations c JOIN harnesses h ON h.id = c.harness_id "
            "ORDER BY c.started_at, c.id"
        ):
            ref = session_ref(harness, canonical_sid(harness, external_id))
            yield OldConversation(cid, ref, tuple(owners.get(cid, ())))

    def refs_by_owner(self, *, over_accounts: bool) -> dict[str, set[str]]:
        """What the index calls each conversation, by whose it is there; "" for this machine's own, as all are that is
        not ``over_accounts``."""
        found: dict[str, set[str]] = {}
        for one in self.conversations():
            for whose in (one.owners if over_accounts else ()) or ("",):
                found.setdefault(whose, set()).add(one.ref)
        return found

    def rows_of(self, ids: Sequence[str], *, owner: str | None = None, names_only: bool = False) -> bytes:
        """The rows about the conversations ``ids``: one, or those that the index takes for one.

        For the vault of an account, ``owner``, that a conversation is somebody else's too is left out. With
        ``names_only`` they are the rows that say what it was called and tagged and of which project it is, and nothing
        of what was said in it.
        """
        taken: dict[str, _Table] = {}

        def take(table: str, column: str, values: Iterable[Any], kinds: tuple[str, ...] = ()) -> None:
            if (found := self._select(table, column, list(values), kinds)) is not None:
                taken[table] = _Table(found.columns, [*held(table).rows, *found.rows])

        def held(table: str) -> _Table:
            return taken.get(table, _Table((), []))

        take("conversations", "id", ids)
        if names_only:
            take("conversation_owners", "conversation_id", ids)
            take("events", "conversation_id", ())  # none, but the reader looks for the table
            take("tag_assignments", "target_id", ids, ("conversation",))
        else:
            for table in _OF_CONVERSATION:
                take(table, "conversation_id", ids)
            events = held("events").values("id")
            for table in _OF_EVENT:
                take(table, "event_id", events)
            for table in ("attributes", "tag_assignments"):
                take(table, "target_id", ids, ("conversation",))
                take(table, "target_id", events, _EVENT_KINDS)
                take(table, "target_id", held("event_content").values("id"), _BLOCK_KINDS)
        for table in _NAMED_BY if not names_only else ("harnesses", "workspaces", "tags"):
            named = [value for by, column in _NAMED_BY[table] for value in held(by).values(column)]
            take(table, _KEYS[table][0], dict.fromkeys(named))
        if owner is not None and "conversation_owners" in taken:
            owners = held("conversation_owners")
            theirs = [row for row in owners.rows if row[owners.columns.index("user_id")] == owner]
            taken["conversation_owners"] = _Table(owners.columns, theirs)
        return _to_json(self._version, taken)

    def _select(self, table: str, column: str, values: list[Any], kinds: tuple[str, ...]) -> _Table | None:
        """The rows of ``table`` with one of ``values`` in ``column``, or None where the file has no such thing."""
        columns = self._columns.get(table, ())
        if column not in columns or (kinds and "target_kind" not in columns):
            return None
        cursor = self._conn.cursor()
        cursor.row_factory = None
        rows: list[tuple[Any, ...]] = []
        of_kind = f"target_kind IN ({', '.join('?' * len(kinds))}) AND " if kinds else ""
        for start in range(0, len(values), _AT_ONCE):
            part = values[start : start + _AT_ONCE]
            rows += cursor.execute(
                f"SELECT {', '.join(map(_quoted, columns))} FROM {table} "
                f"WHERE {of_kind}{column} IN ({', '.join('?' * len(part))})",
                (*kinds, *part),
            )
        if table == "workspaces" and "git_remote" in columns:  # The one cell that may hold a password.
            at = columns.index("git_remote")
            rows = [
                (*row[:at], clean_remote(row[at]) if isinstance(row[at], str) else None, *row[at + 1 :]) for row in rows
            ]
        return _Table(columns, rows)


@contextlib.contextmanager
def open_old_database(db_path: Path) -> Iterator[OldDatabase]:
    """Open ``siftd.db`` strictly read-only, for as long as rows are taken out of it."""
    try:
        with contextlib.closing(open_legacy_ro(db_path)) as conn:
            conn.execute("BEGIN")
            yield OldDatabase(conn)
    except sqlite3.Error as exc:
        raise RowsError(f"{db_path} cannot be read: {exc}") from exc


def still_in_old_database(db_path: Path | None, ids: Sequence[str]) -> frozenset[str]:
    """Which of these conversations, by the ids they have there, the file at ``db_path`` holds; all of them where it
    cannot be read to tell."""
    if db_path is None or not ids or not db_path.is_file():
        return frozenset()
    try:
        with contextlib.closing(open_legacy_ro(db_path)) as conn:
            marks = ", ".join("?" * len(ids))
            found = conn.execute(f"SELECT id FROM conversations WHERE id IN ({marks})", ids)
            return frozenset(str(row["id"]) for row in found)
    except sqlite3.Error:
        return frozenset(ids)


def read_rows(data: bytes) -> list[LegacySession]:
    """The conversation that :meth:`OldDatabase.rows_of` took out, as the reader of ``siftd.db`` gives it: one, or
    several that the index takes for one. Raises :class:`RowsError` for anything else."""
    try:
        doc = json.loads(data)
        if doc["v"] != ROWS_VERSION:
            raise RowsError(f"rows of siftd.db in a form of another siftd (version {int(doc['v'])}): upgrade this one")
        with contextlib.closing(open_legacy_ro(None)) as conn:
            conn.execute("PRAGMA query_only = OFF")
            for table, held in doc["tables"].items():
                _lay_in(conn, table, held["columns"], held["rows"])
            return list(read_legacy_conversations(conn))
    except RowsError:
        raise
    except (sqlite3.Error, ValueError, TypeError, LookupError, AttributeError, ArithmeticError, RecursionError) as exc:
        raise RowsError(f"rows of siftd.db that cannot be read ({type(exc).__name__})") from exc


def join_names(held: bytes, now: bytes) -> bytes:
    """What a conversation was called at two times, by the rows that say no more: all ids and tags of both, and of a
    cell that both have a value for, what ``now`` does. It is of the project that ``now`` says, for every id, if any.
    When something was tagged says nothing where the tags are not there to say with what: those rows are left out, for
    with the tags of the other they would be read, and nobody has seen whether they can be."""
    before, after = json.loads(held), json.loads(now)
    outdated = ("workspace_id", "git_remote") if any(said.git_remote for said in read_rows(now)) else ()
    joined: dict[str, dict[tuple[Any, ...], dict[str, Any]]] = {}
    columns: dict[str, set[str]] = {}
    for doc, without in ((before, outdated), (after, ())):
        for name, table in doc["tables"].items():
            if name == "tag_assignments" and "tags" not in doc["tables"]:
                continue
            columns.setdefault(name, set()).update(table["columns"])
            rows = joined.setdefault(name, {})
            for row in table["rows"]:
                cells = [_from_json(cell) if isinstance(cell, dict) else cell for cell in row]
                said = {c: v for c, v in zip(table["columns"], cells, strict=True) if v is not None}
                rows.setdefault(tuple(said.get(c) for c in _KEYS[name]), {}).update(
                    {c: v for c, v in said.items() if c not in without}
                )
    taken = {
        name: _Table(of_it := tuple(sorted(columns[name])), [tuple(map(row.get, of_it)) for row in rows.values()])
        for name, rows in joined.items()
    }
    return _to_json(after["user_version"], taken)


def _lay_in(conn: sqlite3.Connection, table: str, columns: list[str], rows: list[list[Any]]) -> None:
    """Make ``table`` of ``rows``. Its columns have no type, for a type would turn some values into others."""
    if table not in _KEYS:
        raise RowsError("rows of a table that no siftd.db has")
    conn.execute(f"CREATE TABLE {table} ({', '.join(map(_quoted, columns))})")
    for row in rows:
        cells = [_from_json(cell) if isinstance(cell, dict) else cell for cell in row]
        marks = ", ".join(["CAST(? AS TEXT)" if isinstance(cell, _OddText) else "?" for cell in cells])
        conn.execute(f"INSERT INTO {table} VALUES ({marks})", cells)


def _quoted(column: str) -> str:
    return '"' + column.replace('"', '""') + '"'


def _to_json(version: int, tables: dict[str, _Table]) -> bytes:
    doc = {
        "v": ROWS_VERSION,
        "user_version": version,
        "tables": {name: {"columns": table.columns, "rows": _in_order(name, table)} for name, table in tables.items()},
    }
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_as_object).encode()


def _in_order(name: str, table: _Table) -> list[list[Any]]:
    at = [table.columns.index(column) for column in _KEYS[name] if column in table.columns]
    rows = sorted(table.rows, key=lambda row: [(type(row[i]).__name__, row[i]) for i in at if row[i] is not None])
    return [[_Infinite(cell) if isinstance(cell, float) and math.isinf(cell) else cell for cell in r] for r in rows]


@dataclass(frozen=True)
class _Infinite:
    value: float


def _as_object(cell: object) -> dict[str, str]:
    """What JSON has no word for."""
    if isinstance(cell, _Infinite):
        return {"real": str(cell.value)}
    if isinstance(cell, bytes):
        return {"text" if isinstance(cell, _OddText) else "blob": base64.b64encode(cell).decode()}
    raise TypeError(type(cell).__name__)


def _from_json(cell: dict[str, str]) -> bytes | float:
    ((kind, value),) = cell.items()
    if kind == "real":
        return float(value)
    raw = base64.b64decode(value, validate=True)
    return {"text": _OddText, "blob": bytes}[kind](raw)
