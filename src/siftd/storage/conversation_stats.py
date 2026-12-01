"""Materialized conversation stats table.

A lightweight summary table rebuilt at the end of each ingest.
Holds precomputed metrics (prompt_count, response_count, total_tokens,
dominant model, cost) so list_conversations can read a single row per
conversation instead of joining/aggregating the responses table.
"""

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from siftd.storage.derived_state import ROLLUPS, is_dirty
from siftd.storage.sql_helpers import fallback_session_model_sql, scoped_conversations, table_exists

_TABLE = "conversation_stats"
_ROLLUP = "usage_by_conv_model"
_LEGACY_INSERT_TRIGGER = "tr_conversation_stats_legacy_insert"

# Older writers name their columns, so this defaults to 0 on every legacy
# rebuild. Current writers explicitly store 1, including for zero tool calls.
_ADDITIVE_COLUMNS = {
    "tool_call_count": "INTEGER NOT NULL DEFAULT 0",
    "maintains_tool_stats": "INTEGER NOT NULL DEFAULT 0",
}

_CREATE_SQL = f"""
CREATE TABLE IF NOT EXISTS {_TABLE} (
    conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
    prompt_count    INTEGER NOT NULL DEFAULT 0,
    response_count  INTEGER NOT NULL DEFAULT 0,
    tool_call_count INTEGER NOT NULL DEFAULT 0,
    total_tokens    INTEGER NOT NULL DEFAULT 0,
    model_name      TEXT,
    cost            REAL,
    maintains_tool_stats INTEGER NOT NULL DEFAULT 0
)
"""


def ensure_conversation_stats_table(conn: sqlite3.Connection, *, commit: bool = False) -> bool:
    """Create the table if absent, and add any column the schema has grown.

    Returns whether a table or column had to be created. The write-open path
    flags that projection for maintenance.
    """
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({_TABLE})")}
    if not columns:
        conn.execute(_CREATE_SQL)
    else:
        for column, definition in _ADDITIVE_COLUMNS.items():
            if column not in columns:
                conn.execute(f"ALTER TABLE {_TABLE} ADD COLUMN {column} {definition}")
    if commit:
        conn.commit()
    return not _ADDITIVE_COLUMNS.keys() <= columns


def _has_rollup_writer_guard(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'trigger' AND name = ?",
        (_LEGACY_INSERT_TRIGGER,),
    ).fetchone() is not None


def ensure_rollup_writer_guard(conn: sqlite3.Connection) -> bool:
    """Install the legacy writer trigger after the rollup flag table exists."""
    if _has_rollup_writer_guard(conn):
        return False
    ensure_conversation_stats_table(conn)
    # Advance the generation even if ingest has already marked the tier
    # dirty. Its pending delta cannot vouch for the legacy writer's changes.
    conn.execute(f"""
        CREATE TRIGGER {_LEGACY_INSERT_TRIGGER}
        AFTER INSERT ON {_TABLE}
        WHEN NEW.maintains_tool_stats = 0
        BEGIN
            INSERT INTO derived_state (name, dirty, generation) VALUES ('{ROLLUPS}', 1, 1)
                ON CONFLICT(name) DO UPDATE SET dirty = 1, generation = generation + 1;
        END
    """)
    return True


def stats_rollups_current(conn: sqlite3.Connection) -> bool:
    """Whether stats may read the rollups without checking the source events."""
    # A clean flag from a database without the trigger offers no protection
    # against a legacy rewrite that happened before this version opened it.
    return not is_dirty(conn, ROLLUPS) and _has_rollup_writer_guard(conn)


def has_tool_call_count_column(conn: sqlite3.Connection) -> bool:
    """Whether the tier can answer the tool-call count (see ``refresh_rollups``)."""
    return has_conversation_stats_column(conn, "tool_call_count")


def has_conversation_stats_column(conn: sqlite3.Connection, column: str) -> bool:
    """Whether the tier carries ``column`` — the capability probe every reader needs.

    Absence is normal on a read-only open of an older database: the tier grows by
    create-if-missing at the first *write*, and a read may always come first (an
    upgraded server's first stats request, a client's `siftd db stats` before its next
    ingest, read-only media). Readers must ask before they sum, and fall back to the
    raw rows rather than raising or reporting zero.

    One ``PRAGMA table_info`` per call, over a table with a handful of columns.
    """
    return table_exists(conn, _TABLE) and _has_column(conn, column)


def _has_column(conn: sqlite3.Connection, column: str) -> bool:
    return any(row[1] == column for row in conn.execute(f"PRAGMA table_info({_TABLE})"))


def has_conversation_stats_table(conn: sqlite3.Connection) -> bool:
    """Check if the conversation_stats table exists."""
    return table_exists(conn, _TABLE)


def get_conversation_cost(conn: sqlite3.Connection, conversation_id: str) -> float | None:
    """Return the rollup's canonical cost for one conversation, or None.

    Reads the single precomputed cost definition (``conversation_stats.cost``,
    a SUM over ``usage_by_conv_model``). None means no priced usage — distinct
    from a genuine 0.0 — so callers can render "unknown" rather than fabricate
    a $0 that would re-introduce the mispricing the rollup work removed.
    """
    row = conn.execute(
        f"SELECT cost FROM {_TABLE} WHERE conversation_id = ?",
        (conversation_id,),
    ).fetchone()
    return row[0] if row else None


def rebuild_conversation_stats(conn: sqlite3.Connection, *, commit: bool = False) -> int:
    """Rebuild conversation_stats as a cache derived from ``usage_by_conv_model``.

    Precondition: the rollup must be current.  Call
    :func:`siftd.storage.usage_rollup.rebuild_rollups` to rebuild both in order;
    this function alone assumes the rollup already reflects the events.

    ``response_count`` / ``total_tokens`` / ``cost`` are SUMs over the rollup
    (the single usage-fact source — cost is *not* recomputed from raw here).
    Because each rollup group is single-provider and thus uniformly priced or
    unpriced, ``SUM(cost)`` ignoring NULLs matches the historical per-response
    behaviour exactly; the round happens once here, at conversation grain.
    ``model_name`` counts selected response models independently of billing
    allocation (an all-NULL-model conversation still resolves to a NULL label), with a
    deterministic tiebreak: on equal response counts a *named* model beats the
    NULL-model group (``(m.name IS NULL)``), then alphabetical (``m.name``) — a
    NULL "dominant model" is the least useful label.  ``prompt_count`` still
    counts prompt events (not a usage fact).

    Returns the number of rows written.
    """
    ensure_conversation_stats_table(conn)
    conn.execute(f"DELETE FROM {_TABLE}")
    written = _insert_stats(conn)
    if table_exists(conn, "conversation_model_usage"):
        conn.execute(f"""UPDATE {_TABLE} AS cs SET model_name = {fallback_session_model_sql('cs.conversation_id')}
            WHERE cs.model_name IS NULL AND EXISTS (SELECT 1 FROM conversation_model_usage u
                WHERE u.conversation_id = cs.conversation_id)""")
    if commit:
        conn.commit()
    return written


def refresh_conversation_stats(
    conn: sqlite3.Connection, conversation_ids: Iterable[str], *, commit: bool = False
) -> int:
    """Re-derive conversation_stats for ``conversation_ids`` only.

    The delta form of :func:`rebuild_conversation_stats`: the same INSERT with one
    extra predicate. A conversation with no responses still gets a row — the row
    set comes from ``conversations``, not from the rollup — so a prompt-only
    conversation is covered exactly as the rebuild covers it.

    Returns the number of rows written.
    """
    ids = list(dict.fromkeys(conversation_ids))
    if not ids:
        return 0
    ensure_conversation_stats_table(conn)
    with scoped_conversations(conn, ids) as scope:
        conn.execute(f"DELETE FROM {_TABLE} WHERE conversation_id IN (SELECT id FROM {scope})")
        written = _insert_stats(conn, scope=scope)
        if table_exists(conn, "conversation_model_usage"):
            conn.execute(f"""UPDATE {_TABLE} AS cs SET model_name = {fallback_session_model_sql('cs.conversation_id')}
                WHERE cs.model_name IS NULL AND EXISTS (SELECT 1 FROM conversation_model_usage u
                    WHERE u.conversation_id = cs.conversation_id)
                  AND cs.conversation_id IN (SELECT id FROM {scope})""")
    if commit:
        conn.commit()
    return written


def _insert_stats(conn: sqlite3.Connection, *, scope: str | None = None) -> int:
    """The one conversation_stats derivation; ``scope`` restricts it to that temp table."""
    where = f" WHERE c.id IN (SELECT id FROM {scope})" if scope else ""
    return conn.execute(f"""
        INSERT INTO {_TABLE} (conversation_id, prompt_count, response_count,
                              tool_call_count, total_tokens, model_name, cost, maintains_tool_stats)
        SELECT
            c.id,
            (SELECT COUNT(*) FROM events WHERE kind = 'prompt' AND conversation_id = c.id),
            COALESCE((SELECT SUM(u.response_count) FROM {_ROLLUP} u
                      WHERE u.conversation_id = c.id), 0),
            (SELECT COUNT(*) FROM events WHERE kind = 'tool_call' AND conversation_id = c.id),
            COALESCE((SELECT SUM(u.input_tokens) + SUM(u.output_tokens) FROM {_ROLLUP} u
                      WHERE u.conversation_id = c.id), 0),
            (SELECT m.name
             FROM events e
             JOIN event_response er ON er.event_id = e.id
             LEFT JOIN models m ON m.id = er.model_id
             WHERE e.conversation_id = c.id AND e.kind = 'response'
             GROUP BY m.name
             ORDER BY COUNT(*) DESC, (m.name IS NULL), m.name LIMIT 1),
            (SELECT ROUND(SUM(u.cost), 4) FROM {_ROLLUP} u
             WHERE u.conversation_id = c.id),
            1
        FROM conversations c{where}
    """).rowcount


@dataclass
class CostCoverage:
    """Cost coverage across conversations with token data."""

    total_with_tokens: int
    with_positive_cost: int
    with_null_cost: int
    pct_covered: float


def get_cost_coverage(
    conn: sqlite3.Connection, *, owner: str | None = None
) -> CostCoverage | None:
    """Get cost coverage statistics from conversation_stats.

    This is the single definition of cost coverage; the public API wrapper
    (:func:`siftd.api.stats.get_cost_coverage`) opens a connection and delegates
    here so the FILTER definition lives in one place.

    Returns None if the conversation_stats table does not exist.

    Cost coverage is measured as the fraction of token-bearing conversations
    that have a positive computed cost (cost > 0).  Conversations with NULL cost
    have no pricing data available; conversations with cost = 0.0 have tokens
    but were priced at zero (indicates stale stats -- run siftd ingest to rebuild).

    When ``owner`` is set, scoped to conversations owned by that user_id (via
    :func:`owner_predicate`); ``owner=None`` is unscoped (single-tenant/local
    default).
    """
    from siftd.storage.sql_helpers import (
        has_conversation_owners_table,
        owner_predicate,
    )

    if not has_conversation_stats_table(conn):
        return None
    if owner and not has_conversation_owners_table(conn):
        return CostCoverage(0, 0, 0, 0.0)

    owner_where = f" WHERE {owner_predicate('conversation_id')}" if owner else ""
    params = [owner] if owner else []
    row = conn.execute(
        "SELECT"
        " COUNT(*) FILTER (WHERE total_tokens > 0) AS with_tokens,"
        " COUNT(*) FILTER (WHERE cost > 0) AS with_cost,"
        " COUNT(*) FILTER (WHERE total_tokens > 0 AND cost IS NULL) AS null_cost"
        f" FROM conversation_stats{owner_where}",
        params,
    ).fetchone()

    with_tokens = row["with_tokens"] or 0
    with_cost = row["with_cost"] or 0
    null_cost = row["null_cost"] or 0
    pct = round((with_cost / with_tokens) * 100, 2) if with_tokens else 0.0

    return CostCoverage(
        total_with_tokens=with_tokens,
        with_positive_cost=with_cost,
        with_null_cost=null_cost,
        pct_covered=pct,
    )
