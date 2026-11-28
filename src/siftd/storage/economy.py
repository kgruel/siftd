"""Usage priced by token class: per-class dollars, the cache dividend, and the scoped totals the economy reads.

The rollup (``usage_by_conv_model``) holds each (conversation, model, provider)
group's tokens and its cost. That cost is a sum of four products — uncached
input, cache reads, cache writes and output, each times its rate — and every
group is billed at one price row, so the sum splits exactly by class. The split
here re-reads the group's price row through ``price_join_sql`` and its rates
through ``cost_rates_sql``, the same two helpers the rollup's cost is built from,
so the four parts add up to the stored cost (to float rounding). A group is
split only when it was priced (its cost is not NULL and its price row is
complete); an unpriced group's parts are NULL, never $0.

The cache dividend is what caching saved: the cache reads at the full input rate
minus what they were billed at, less the premium the cache writes paid over the
input rate. The rates are the cost column's, so a provider whose cache is billed
at the input rate contributes nothing either way, and a 1-hour cache write is
billed as a 5-minute one (there is one cache-creation rate).

The detail tokens (reasoning, and the 5-minute / 1-hour split of cache writes)
are response attributes a few adapters record; a conversation that records
none has no value for them, which is not zero.
"""

from __future__ import annotations

import sqlite3

from siftd.storage.sql_helpers import (
    batched_in_query,
    cost_rates_sql,
    has_conversation_owners_table,
    owner_predicate,
    price_is_complete_sql,
    price_join_sql,
    table_exists,
)

# Response attributes that break a token count down further, keyed by the name
# the economy reports them under. Reasoning is a subset of output (codex_cli
# records it); the two tiers split cache creation (claude_code records them).
DETAIL_TOKEN_KEYS: dict[str, str] = {
    "reasoning_output_tokens": "reasoning",
    "cache_creation_ephemeral_5m_input_tokens": "cache_creation_5m",
    "cache_creation_ephemeral_1h_input_tokens": "cache_creation_1h",
}

_MODEL_NAME_SQL = "COALESCE((SELECT COALESCE(_m.name, _m.raw_name) FROM models _m WHERE _m.id = {model_id}), 'unknown')"

# A request for at least this many conversations reads the detail tokens in one
# pass over the attribute index instead of probing each conversation's responses.
WHOLE_ARCHIVE_AT = 2000

# One value per (detail key, response), in the key index's own order: the rollup's
# MAX-per-response rule, so a key stored under two scopes counts once.
_DETAIL_VALUES = (
    "SELECT a.key, a.target_id, MAX(CAST(a.value AS INTEGER)) AS v FROM attributes a"
    f" WHERE a.key IN ({', '.join('?' * len(DETAIL_TOKEN_KEYS))}) AND a.target_kind = 'response'"
    " GROUP BY a.key, a.target_id"
)

_SUMS = (
    "COALESCE(SUM(p.input_tokens), 0) AS input_tokens,"
    " COALESCE(SUM(p.cache_read_tokens), 0) AS cache_read_tokens,"
    " COALESCE(SUM(p.cache_creation_tokens), 0) AS cache_creation_tokens,"
    " COALESCE(SUM(p.output_tokens), 0) AS output_tokens,"
    " SUM(p.cost) AS cost,"
    " SUM(p.cost_uncached_input) AS cost_uncached_input,"
    " SUM(p.cost_cache_read) AS cost_cache_read,"
    " SUM(p.cost_cache_write) AS cost_cache_write,"
    " SUM(p.cost_output) AS cost_output,"
    " SUM(p.cache_dividend) AS cache_dividend,"
    " COALESCE(SUM(CASE WHEN p.priced THEN p.input_tokens END), 0) AS priced_input_tokens,"
    " COALESCE(SUM(CASE WHEN p.priced THEN p.output_tokens END), 0) AS priced_output_tokens"
)


def has_economy_tables(conn: sqlite3.Connection) -> bool:
    """True when the rollup the economy reads exists (a never-ingested slice has none)."""
    return table_exists(conn, "usage_by_conv_model")


def model_name_sql(model_id: str) -> str:
    """SQL scalar: the canonical model name a usage row groups under.

    ``models.name``, else its raw name, else ``unknown`` (a NULL or dangling
    model id): the key ``get_usage_by_model`` and ``get_input_economy`` group
    and filter by, so a model scope means the same thing everywhere.
    """
    return _MODEL_NAME_SQL.format(model_id=model_id)


def _priced_usage_sql(conn: sqlite3.Connection, where: str) -> str:
    """The rollup rows ``where`` selects, each with its cost split by class.

    ``where`` sees the rollup row as ``u`` and its conversation as ``c``. The
    split is NULL for a row that was not priced, and everywhere when the
    database has no pricing table.
    """
    flatten = (
        "SELECT u.conversation_id, u.model_id, u.provider_id, u.input_tokens, u.output_tokens,"
        " u.cache_read_tokens, u.cache_creation_tokens, u.cost, h.source AS source"
        " FROM usage_by_conv_model u"
        " JOIN conversations c ON c.id = u.conversation_id"
        " LEFT JOIN harnesses h ON h.id = c.harness_id"
        f" WHERE {where}"
    )
    columns = (
        "r.conversation_id, r.model_id, r.input_tokens, r.output_tokens,"
        " r.cache_read_tokens, r.cache_creation_tokens, r.cost"
    )
    if not table_exists(conn, "pricing"):
        return (
            f"SELECT {columns}, 0 AS priced, NULL AS cost_uncached_input, NULL AS cost_cache_read,"
            " NULL AS cost_cache_write, NULL AS cost_output, NULL AS cache_dividend"
            f" FROM ({flatten}) r"
        )
    input_rate, read_rate, write_rate, output_rate = cost_rates_sql("pr")
    priced = f"(r.cost IS NOT NULL AND {price_is_complete_sql('pr')})"

    def billed(expr: str) -> str:
        return f"(CASE WHEN {priced} THEN {expr} END) / 1000000.0"

    # input_tokens is the true total (uncached + cache read + cache creation), so
    # the uncached part is the remainder; MAX(0, ...) as the rollup bills a
    # session-reported group whose cache exceeds its stated input.
    uncached = "MAX(0, r.input_tokens - r.cache_read_tokens - r.cache_creation_tokens)"
    return (
        f"SELECT {columns}, {priced} AS priced,"
        f" {billed(f'{uncached} * {input_rate}')} AS cost_uncached_input,"
        f" {billed(f'r.cache_read_tokens * {read_rate}')} AS cost_cache_read,"
        f" {billed(f'r.cache_creation_tokens * {write_rate}')} AS cost_cache_write,"
        f" {billed(f'r.output_tokens * {output_rate}')} AS cost_output,"
        f" {billed(f'r.cache_read_tokens * ({input_rate} - {read_rate}) - r.cache_creation_tokens * ({write_rate} - {input_rate})')}"
        " AS cache_dividend"
        f" FROM ({flatten}) r {price_join_sql('r', 'pr')}"
    )


def fetch_conversation_economy(
    conn: sqlite3.Connection,
    conversation_ids: list[str],
) -> dict[str, sqlite3.Row]:
    """Per conversation: its tokens by class, its cost split by class, its cache dividend.

    One row per conversation with any rollup row, with the columns
    ``input_tokens`` (true total), ``cache_read_tokens``, ``cache_creation_tokens``,
    ``output_tokens``, ``cost`` (the rollup's, unrounded), ``cost_uncached_input``,
    ``cost_cache_read``, ``cost_cache_write``, ``cost_output``, ``cache_dividend``
    (dollars; NULL when no group of the conversation was priced) and
    ``priced_input_tokens`` / ``priced_output_tokens``. A conversation with no
    usage is absent.
    """
    if not conversation_ids or not has_economy_tables(conn):
        return {}
    usage = _priced_usage_sql(conn, "u.conversation_id IN ({placeholders})")
    rows = batched_in_query(
        conn,
        f"SELECT p.conversation_id, {_SUMS} FROM ({usage}) p GROUP BY p.conversation_id",
        conversation_ids,
    )
    return {row["conversation_id"]: row for row in rows}


def fetch_detail_tokens(
    conn: sqlite3.Connection,
    conversation_ids: list[str],
) -> dict[str, dict[str, int]]:
    """Per conversation, the detail token sums it records: ``{name: tokens}``.

    Names are the values of :data:`DETAIL_TOKEN_KEYS`. A name is present only
    when at least one response of the conversation records it.
    """
    if not conversation_ids:
        return {}
    keys = list(DETAIL_TOKEN_KEYS)
    if len(conversation_ids) >= WHOLE_ARCHIVE_AT:
        # Most of an archive: one pass over the keys' index beats a probe per
        # response (~4x on 20,000 conversations); rows outside the ask are dropped.
        wanted = set(conversation_ids)
        rows = [
            row for row in conn.execute(
                f"SELECT e.conversation_id, x.key, SUM(x.v) AS tokens FROM ({_DETAIL_VALUES})"
                " x JOIN events e ON e.id = x.target_id WHERE e.kind = 'response'"
                " GROUP BY e.conversation_id, x.key",
                keys,
            )
            if row["conversation_id"] in wanted
        ]
    else:
        rows = batched_in_query(
            conn,
            "SELECT conversation_id, key, SUM(v) AS tokens FROM ("
            " SELECT e.conversation_id, a.target_id, a.key, MAX(CAST(a.value AS INTEGER)) AS v"
            " FROM events e JOIN attributes a ON a.target_kind = 'response' AND a.target_id = e.id"
            f" WHERE e.kind = 'response' AND a.key IN ({', '.join('?' * len(keys))})"
            " AND e.conversation_id IN ({placeholders})"
            " GROUP BY e.conversation_id, a.target_id, a.key"
            ") GROUP BY conversation_id, key",
            conversation_ids,
            prefix_params=keys,
        )
    out: dict[str, dict[str, int]] = {}
    for row in rows:
        out.setdefault(row["conversation_id"], {})[DETAIL_TOKEN_KEYS[row["key"]]] = row["tokens"] or 0
    return out


def _conversation_scope(
    conversation_id: str,
    *,
    owner: str | None,
    workspace_id: str | None,
) -> tuple[list[str], list[object]]:
    clauses: list[str] = []
    params: list[object] = []
    if owner:
        clauses.append(owner_predicate(conversation_id))
        params.append(owner)
    if workspace_id:
        clauses.append(f"{conversation_id} IN (SELECT _w.id FROM conversations _w WHERE _w.workspace_id = ?)")
        params.append(workspace_id)
    return clauses, params


def _used_model(conversation_id: str) -> str:
    """Predicate: the conversation has usage billed to the model bound at ``?``."""
    return (
        f"{conversation_id} IN (SELECT _u.conversation_id FROM usage_by_conv_model _u"
        f" WHERE {model_name_sql('_u.model_id')} = ?)"
    )


def fetch_economy_by_model(
    conn: sqlite3.Connection,
    *,
    owner: str | None = None,
    workspace_id: str | None = None,
    model_name: str | None = None,
) -> list[sqlite3.Row]:
    """The economy's rows grouped by canonical model, within the scope.

    The columns of :func:`fetch_conversation_economy` plus ``model`` and
    ``conversations`` (distinct conversations with usage of the model). A model
    scope keeps only that model's rows, the rule ``get_input_economy`` follows.
    """
    if not has_economy_tables(conn) or (owner and not has_conversation_owners_table(conn)):
        return []
    clauses, params = _conversation_scope("u.conversation_id", owner=owner, workspace_id=workspace_id)
    if model_name is not None:
        clauses.append(f"{model_name_sql('u.model_id')} = ?")
        params.append(model_name)
    usage = _priced_usage_sql(conn, " AND ".join(clauses) or "1")
    return conn.execute(
        f"SELECT {model_name_sql('p.model_id')} AS model,"
        f" COUNT(DISTINCT p.conversation_id) AS conversations, {_SUMS}"
        f" FROM ({usage}) p GROUP BY model"
        " ORDER BY COALESCE(SUM(p.input_tokens), 0) + COALESCE(SUM(p.output_tokens), 0) DESC, model",
        params,
    ).fetchall()


def fetch_detail_token_totals(
    conn: sqlite3.Connection,
    *,
    owner: str | None = None,
    workspace_id: str | None = None,
    model_name: str | None = None,
) -> dict[str, tuple[int, int]]:
    """``{name: (tokens, conversations recording it)}`` for each detail token, within the scope.

    A model scope keeps the responses of that model (by their response model).
    A name no response in scope records is absent.
    """
    if owner and not has_conversation_owners_table(conn):
        return {}
    keys = list(DETAIL_TOKEN_KEYS)
    clauses, params = _conversation_scope("e.conversation_id", owner=owner, workspace_id=workspace_id)
    join = ""
    if model_name is not None:
        join = " JOIN event_response er ON er.event_id = e.id"
        clauses.append(f"{model_name_sql('er.model_id')} = ?")
        params.append(model_name)
    where = "".join(f" AND {c}" for c in clauses)
    rows = conn.execute(
        "SELECT x.key, SUM(x.v) AS tokens, COUNT(DISTINCT e.conversation_id) AS conversations"
        f" FROM ({_DETAIL_VALUES}) x JOIN events e ON e.id = x.target_id{join}"
        f" WHERE e.kind = 'response'{where} GROUP BY x.key",
        [*keys, *params],
    ).fetchall()
    return {DETAIL_TOKEN_KEYS[row["key"]]: (row["tokens"] or 0, row["conversations"]) for row in rows}


def fetch_tool_call_totals(
    conn: sqlite3.Connection,
    *,
    owner: str | None = None,
    workspace_id: str | None = None,
    model_name: str | None = None,
) -> list[sqlite3.Row]:
    """``(tool, calls, errors)`` per canonical tool within the scope, most calls first.

    The totals of ``storage.queries.fetch_tool_call_counts``. A model scope keeps
    the conversations with usage billed to that model (a tool call names no model).
    """
    if owner and not has_conversation_owners_table(conn):
        return []
    clauses, params = _conversation_scope("e.conversation_id", owner=owner, workspace_id=workspace_id)
    if model_name is not None and has_economy_tables(conn):
        clauses.append(_used_model("e.conversation_id"))
        params.append(model_name)
    if clauses:
        where = "".join(f" AND {c}" for c in clauses)
        counts = (
            "SELECT etc.tool_id, COUNT(*) AS calls, SUM(etc.status = 'error') AS errors"
            " FROM events e JOIN event_tool_call etc ON etc.event_id = e.id"
            f" WHERE e.kind = 'tool_call'{where} GROUP BY etc.tool_id"
        )
    else:
        # Unscoped, the calls alone answer it: every event_tool_call row is a
        # tool-call event's (its event_id cascades), so no join is needed.
        counts = (
            "SELECT tool_id, COUNT(*) AS calls, SUM(status = 'error') AS errors"
            " FROM event_tool_call GROUP BY tool_id"
        )
    return conn.execute(
        "SELECT COALESCE(t.name, 'unknown') AS tool, SUM(c.calls) AS calls, SUM(c.errors) AS errors"
        f" FROM ({counts}) c LEFT JOIN tools t ON t.id = c.tool_id"
        " GROUP BY tool ORDER BY calls DESC, tool",
        params,
    ).fetchall()


def fetch_tool_call_tag_totals(
    conn: sqlite3.Connection,
    *,
    owner: str | None = None,
    workspace_id: str | None = None,
    model_name: str | None = None,
) -> list[sqlite3.Row]:
    """``(tag, calls)`` for each tag on a tool call within the scope, most calls first.

    The totals of ``storage.queries.fetch_tool_call_tag_counts``; scoped as
    :func:`fetch_tool_call_totals`.
    """
    if owner and not has_conversation_owners_table(conn):
        return []
    clauses, params = _conversation_scope("e.conversation_id", owner=owner, workspace_id=workspace_id)
    if model_name is not None and has_economy_tables(conn):
        clauses.append(_used_model("e.conversation_id"))
        params.append(model_name)
    where = "".join(f" AND {c}" for c in clauses)
    return conn.execute(
        "SELECT tg.name AS tag, COUNT(*) AS calls"
        " FROM tag_assignments ta"
        " JOIN tags tg ON tg.id = ta.tag_id"
        " JOIN events e ON e.id = ta.target_id"
        f" WHERE ta.target_kind = 'tool_call' AND e.kind = 'tool_call'{where}"
        " GROUP BY tg.name ORDER BY calls DESC, tg.name",
        params,
    ).fetchall()
