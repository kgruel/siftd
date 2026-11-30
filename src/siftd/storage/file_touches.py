"""File touches: the one reading of which file a tool call read, edited or wrote, over every harness's spelling.

Harnesses name the same act differently. Claude Code and Pi call the canonical
``file.read`` / ``file.edit`` / ``file.write``, keyed ``file_path`` (Claude
Code) or ``path`` (Pi); Antigravity calls ``read_file`` / ``edit_file`` /
``write_file`` keyed ``Path``. Codex CLI has no file tool at all (it edits
through the shell), so its touches are not recorded as calls. This module is
the only place those spellings are written down: :func:`fetch_file_touches`
reads every touch, by conversation, by call, or since an event row.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence

from siftd.storage.sql_helpers import batched_in_query, event_order

#: Tool name -> the operation it performs: ``r`` read, ``e`` edit, ``w`` write.
FILE_TOOLS: dict[str, str] = {
    "file.read": "r", "file.edit": "e", "file.write": "w",
    "read_file": "r", "edit_file": "e", "write_file": "w",
}
#: The input keys a file tool names its path by, in the order they are tried.
PATH_KEYS = ("file_path", "path", "Path")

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


def events_high_water(conn: sqlite3.Connection) -> tuple[int, int]:
    """``(last event rowid, conversations)``: changes whenever a conversation's events are written or removed."""
    rowid = conn.execute("SELECT MAX(rowid) FROM events").fetchone()[0] or 0
    count = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
    return int(rowid), int(count)


def conversation_harness(conn: sqlite3.Connection, conversation_id: str) -> str | None:
    """The name of the harness that recorded ``conversation_id``."""
    row = conn.execute(
        "SELECT h.name FROM conversations c JOIN harnesses h ON h.id = c.harness_id WHERE c.id = ?",
        (conversation_id,),
    ).fetchone()
    return row[0] if row else None


def harnesses_of(conn: sqlite3.Connection, conversation_ids: Iterable[str]) -> dict[str, str]:
    """``conversation id -> harness name``."""
    rows = batched_in_query(
        conn,
        "SELECT c.id, h.name FROM conversations c JOIN harnesses h ON h.id = c.harness_id"
        " WHERE c.id IN ({placeholders})",
        list(conversation_ids),
    )
    return {row[0]: row[1] for row in rows}
