"""Per-conversation tool usage, maintained with the usage rollups.

The statistics sweep answers one question that used to be a join over the whole
corpus: *which tools are used, and how often?* Asked of the raw tables it is
`events` (1.8M rows) joined to `event_tool_call` (690k) and grouped —
~8.7 s cold on the production database for a number that changes by one row per
tool call. It also cannot be indexed into shape for the scoped (per-owner) form:
the owner is a property of the *event*, so a per-tool index still has to visit
every one of the owner's tool-call events.

This table is the derived form, at the same grain as ``usage_by_conv_model`` and
maintained by the same delta: one row per (conversation, tool), re-derived for the
conversations a write touched. Reading it is O(rows) — 60k at 21k conversations,
9k at 1k — and a scoped read filters by the row's conversation, so the owner
question is answered without a join to the corpus.

Deliberately *not* keyed by owner: ownership changes after a push (the receive
path stamps it in `before_commit`, after the merge has already written the tier),
so an owner key stored here would go stale the moment a conversation is claimed.
Joined at read time instead.
"""

import sqlite3
from collections.abc import Iterable

from siftd.storage.sql_helpers import scoped_conversations, table_exists

_TABLE = "tool_usage_by_conv"

_CREATE_SQL = f"""
CREATE TABLE IF NOT EXISTS {_TABLE} (
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    tool_id         TEXT NOT NULL REFERENCES tools(id) ON DELETE CASCADE,
    uses            INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (conversation_id, tool_id)
)
"""

#: Only resolved tools are counted, matching what the statistics answered before
#: this table existed (`etc.tool_id IS NOT NULL`): a tool call whose tool did not
#: resolve to a row in `tools` cannot be attributed, so it is not a "tool use".
_USES_SELECT = """
    SELECT e.conversation_id, etc.tool_id, COUNT(*)
    FROM events e JOIN event_tool_call etc ON etc.event_id = e.id
    WHERE e.kind = 'tool_call' AND etc.tool_id IS NOT NULL
"""


def ensure_tool_usage_table(conn: sqlite3.Connection, *, commit: bool = False) -> None:
    """Create the table if absent. Idempotent; called from the write-open path."""
    conn.execute(_CREATE_SQL)
    if commit:
        conn.commit()


def has_tool_usage_table(conn: sqlite3.Connection) -> bool:
    return table_exists(conn, _TABLE)


def rebuild_tool_usage(conn: sqlite3.Connection, *, commit: bool = False) -> int:
    """Derive every row from the raw tables. Idempotent.

    Driven from ``event_tool_call`` (the smaller side) and probing ``events`` by
    primary key: a rebuild is a one-off, and the alternative — scanning 1.8M
    events to find 690k tool calls — reads more than twice as much.
    """
    ensure_tool_usage_table(conn)
    conn.execute(f"DELETE FROM {_TABLE}")
    written = conn.execute(f"""
        INSERT INTO {_TABLE} (conversation_id, tool_id, uses)
        SELECT e.conversation_id, etc.tool_id, COUNT(*)
        FROM event_tool_call etc JOIN events e ON e.id = etc.event_id
        WHERE e.kind = 'tool_call' AND etc.tool_id IS NOT NULL
        GROUP BY e.conversation_id, etc.tool_id
    """).rowcount
    if commit:
        conn.commit()
    return written


def refresh_tool_usage(
    conn: sqlite3.Connection, conversation_ids: Iterable[str], *, commit: bool = False
) -> int:
    """Re-derive the rows of ``conversation_ids`` only, leaving the rest alone.

    The delta form: delete what the scope contributed, re-insert it from its own
    events. Cost is proportional to the conversations the caller touched, and a
    conversation that disappeared needs nothing here (the FK cascade took its rows).

    Returns the number of rows written.
    """
    ids = list(dict.fromkeys(conversation_ids))
    if not ids:
        return 0
    ensure_tool_usage_table(conn)
    with scoped_conversations(conn, ids) as scope:
        conn.execute(f"DELETE FROM {_TABLE} WHERE conversation_id IN (SELECT id FROM {scope})")
        written = conn.execute(f"""
            INSERT INTO {_TABLE} (conversation_id, tool_id, uses)
            SELECT e.conversation_id, etc.tool_id, COUNT(*)
            FROM events e JOIN event_tool_call etc ON etc.event_id = e.id
            WHERE e.conversation_id IN (SELECT id FROM {scope})
              AND e.kind = 'tool_call' AND etc.tool_id IS NOT NULL
            GROUP BY e.conversation_id, etc.tool_id
        """).rowcount
    if commit:
        conn.commit()
    return written


def tool_usage_sync_status(conn: sqlite3.Connection) -> tuple[int | None, int | None]:
    """(raw tool-call rows, derived uses) — the two numbers doctor compares.

    ``None`` for either means "absent", which is a different fault from empty: a
    database that has never written the tier reads zero uses for every tool.
    """
    raw = conn.execute(
        "SELECT COUNT(*) FROM event_tool_call WHERE tool_id IS NOT NULL"
    ).fetchone()[0]
    derived = None
    if has_tool_usage_table(conn):
        derived = conn.execute(f"SELECT COALESCE(SUM(uses), 0) FROM {_TABLE}").fetchone()[0]
    return raw, derived
