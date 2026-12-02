"""File touches: the one reading of which file a tool call read, edited or wrote, over every harness's spelling.

Harnesses name the same act differently. Claude Code and Pi call the canonical
``file.read`` / ``file.edit`` / ``file.write``, keyed ``file_path`` (Claude
Code) or ``path`` (Pi); Antigravity calls ``read_file`` / ``edit_file`` /
``write_file`` keyed ``Path``. Codex CLI works mostly through the shell; its
``apply_patch`` is a ``file.edit`` whose paths are inside the patch, and only
its ``view_image`` names a path. This module is the only place those spellings
are written down: :func:`fetch_file_touches` reads every touch, by
conversation, by call, or since an event row, and :func:`unnamed_file_work`
counts the calls that may touch files without naming them.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import NamedTuple

from siftd.storage.sql_helpers import batched_in_query, event_order

FILE_TOOLS: dict[str, str] = {
    "file.read": "r", "file.edit": "e", "file.write": "w",
    "read_file": "r", "edit_file": "e", "write_file": "w",
}
PATH_KEYS = ("file_path", "path", "Path")
SHELL_TOOL = "shell.execute"

_PATH_SQL = (
    "CASE WHEN json_valid(etc.input) THEN COALESCE("
    + ", ".join(f"json_extract(etc.input, '$.{key}')" for key in PATH_KEYS)
    + ") END"
)
_TOOLS_SQL = ", ".join(f"'{name}'" for name in FILE_TOOLS)
_OP_SQL = "CASE t.name " + " ".join(f"WHEN '{name}' THEN '{op}'" for name, op in FILE_TOOLS.items()) + " END"


def fetch_file_touches(
    conn: sqlite3.Connection,
    *,
    conversation_id: str | None = None,
    call_ids: Sequence[str] | None = None,
    after_rowid: int | None = None,
    with_result: bool = False,
) -> list[sqlite3.Row]:
    """Every file touch the selection holds, in recorded order within a conversation.

    Exactly one of ``conversation_id`` (one conversation's), ``call_ids``
    (those calls') or ``after_rowid`` (every touch whose event row is past it;
    ``0`` for all) selects. Columns: ``tool_call_id``, ``conversation_id``,
    ``rowid`` (the event's), ``op`` (``r``/``e``/``w``), ``path``,
    ``timestamp``, and with ``with_result`` the result blob as ``result_json``.
    A call whose input names no path is left out.
    """
    result = ", cb.content AS result_json" if with_result else ""
    join = " LEFT JOIN content_blobs cb ON etc.result_hash = cb.hash" if with_result else ""
    head = (
        f"SELECT e.id AS tool_call_id, e.conversation_id, e.rowid AS rowid, {_OP_SQL} AS op,"
        f" {_PATH_SQL} AS path, e.timestamp{result}"
        " FROM events e JOIN event_tool_call etc ON etc.event_id = e.id"
        f" JOIN tools t ON t.id = etc.tool_id{join}"
        f" WHERE e.kind = 'tool_call' AND t.name IN ({_TOOLS_SQL})"
    )
    tail = f" AND COALESCE({_PATH_SQL}, '') != ''"
    if conversation_id is not None:
        return conn.execute(
            head + " AND e.conversation_id = ?" + tail + f" ORDER BY {event_order('e')}",
            (conversation_id,),
        ).fetchall()
    if call_ids is not None:
        return batched_in_query(conn, head + " AND e.id IN ({placeholders})" + tail, list(call_ids))
    if after_rowid is not None:
        return conn.execute(head + " AND e.rowid > ?" + tail + " ORDER BY e.rowid", (after_rowid,)).fetchall()
    raise ValueError("fetch_file_touches needs conversation_id, call_ids or after_rowid")


def unnamed_file_work(conn: sqlite3.Connection, conversation_id: str) -> tuple[int, int]:
    """``(shell commands, file calls that name no path)`` in ``conversation_id``.

    These are the calls that may read or change files :func:`fetch_file_touches`
    cannot name: a shell command's files are in its command line, an
    ``apply_patch``'s inside its patch. One indexed pass over the conversation's
    own tool calls.
    """
    row = conn.execute(
        "SELECT COUNT(CASE WHEN t.name = ? THEN 1 END),"
        f" COUNT(CASE WHEN t.name IN ({_TOOLS_SQL}) AND COALESCE({_PATH_SQL}, '') = '' THEN 1 END)"
        " FROM events e JOIN event_tool_call etc ON etc.event_id = e.id JOIN tools t ON t.id = etc.tool_id"
        " WHERE e.conversation_id = ? AND e.kind = 'tool_call'",
        (SHELL_TOOL, conversation_id),
    ).fetchone()
    return int(row[0]), int(row[1])


class EventsHighWater(NamedTuple):
    rowid: int
    event_id: str | None
    count: int


def events_high_water(conn: sqlite3.Connection) -> EventsHighWater:
    """Capture the last event and total count in the current read snapshot."""
    row = conn.execute("SELECT rowid, id FROM events ORDER BY rowid DESC LIMIT 1").fetchone()
    count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    return EventsHighWater(int(row[0]), row[1], int(count)) if row else EventsHighWater(0, None, 0)


def events_appended(conn: sqlite3.Connection, previous: EventsHighWater, current: EventsHighWater) -> bool:
    """Check for a contiguous addition of event rows at the old end."""
    added = current.rowid - previous.rowid
    if added <= 0 or current.count - previous.count != added:
        return False
    if previous.event_id is None:
        return True
    row = conn.execute("SELECT id FROM events WHERE rowid = ?", (previous.rowid,)).fetchone()
    return row is not None and row[0] == previous.event_id


def conversation_harness(conn: sqlite3.Connection, conversation_id: str) -> str | None:
    """The name of the harness that recorded ``conversation_id``."""
    row = conn.execute(
        "SELECT h.name FROM conversations c JOIN harnesses h ON h.id = c.harness_id WHERE c.id = ?",
        (conversation_id,),
    ).fetchone()
    return row[0] if row else None
