"""Per-response and per-call facts a conversation's turn metrics are summed from: tokens, cost, model, times.

A turn's tokens, context and cost are sums over its responses, and its span of
time runs from its prompt to the last thing it recorded. The fold that says
which responses and calls a turn holds is :mod:`siftd.storage.turns`; this
module only reads the facts per event, in recorded order.

Cost is the rollup's own rule applied to one response at a time: the billed
model (:func:`~siftd.storage.sql_helpers.usage_model_id_sql`, through the
flatten), the price row :func:`~siftd.storage.sql_helpers.price_join_sql` picks
and :func:`~siftd.storage.sql_helpers.cost_expr_sql`, so the responses of a
conversation sum to its ``usage_by_conv_model`` cost. An unpriced response has
a NULL cost, never 0.
"""

from __future__ import annotations

import sqlite3

from siftd.storage.economy import model_name_sql
from siftd.storage.sql_helpers import (
    cost_expr_sql,
    event_order,
    price_join_sql,
    response_usage_sql,
    table_exists,
    true_input_sql,
)


def fetch_response_ledger(conn: sqlite3.Connection, conversation_id: str) -> list[sqlite3.Row]:
    """Every response of one conversation, in recorded order, with what its turn sums.

    Columns: ``id``, ``timestamp``, ``input_tokens`` (the true total,
    :func:`~siftd.storage.sql_helpers.true_input_sql`), ``output_tokens``,
    ``cache_read``, ``cache_creation``, ``has_input`` (1 when the response
    recorded any input, so a 0 is a measurement and not a gap), ``model`` (the
    model's name, NULL when the response names none) and ``cost`` (dollars,
    NULL when nothing prices it).
    """
    if table_exists(conn, "pricing"):
        cost = f"({cost_expr_sql('r', 'pr', harness_name='r.harness_name')}) / 1000000.0"
        pricing = price_join_sql("r", "pr")
    else:
        cost, pricing = "NULL", ""
    model = "COALESCE(r.model_id, r.response_model_id)"
    flatten = (
        "SELECT x.*, x.billed_model_id AS model_id, er2.provider_id, er2.model_id AS response_model_id"
        f" FROM ({response_usage_sql('e.conversation_id = ?')}) x"
        " JOIN event_response er2 ON er2.event_id = x.id"
    )
    return conn.execute(
        f"SELECT r.id, r.timestamp, {true_input_sql('r')} AS input_tokens,"
        " r.output_tokens, r.cache_read, r.cache_creation,"
        " (r.input_tokens IS NOT NULL OR r.cache_read > 0 OR r.cache_creation > 0) AS has_input,"
        f" CASE WHEN {model} IS NULL THEN NULL ELSE {model_name_sql(model)} END AS model,"
        f" {cost} AS cost"
        f" FROM ({flatten}) r {pricing}"
        f" ORDER BY {event_order('r')}",
        (conversation_id,),
    ).fetchall()


def fetch_tool_call_times(
    conn: sqlite3.Connection, conversation_id: str,
) -> dict[str, tuple[str | None, str | None]]:
    """Each tool call of one conversation: ``id -> (timestamp, completed_at)``.

    ``timestamp`` is when the call was made; ``completed_at`` when its result
    came back, where the adapter recorded one (whole seconds for some harnesses).
    """
    rows = conn.execute(
        "SELECT e.id, e.timestamp,"
        " (SELECT MAX(a.value) FROM attributes a WHERE a.target_kind = 'tool_call'"
        "   AND a.target_id = e.id AND a.key = 'completed_at') AS completed_at"
        " FROM events e WHERE e.conversation_id = ? AND e.kind = 'tool_call'",
        (conversation_id,),
    ).fetchall()
    return {row["id"]: (row["timestamp"], row["completed_at"]) for row in rows}
