"""SQL helper utilities for query building and result processing."""

import sqlite3
from collections.abc import Iterable
from contextlib import contextmanager
from typing import Any

from siftd.domain.models import (
    BILLED_MODEL_ATTRIBUTE,
    SESSION_COVERED_RESPONSE_ATTRIBUTE,
    UNALLOCATED_MODEL_USAGE_ATTRIBUTE,
    UNALLOCATED_SESSION_USAGE_ATTRIBUTE,
)

# SQLite default limit is SQLITE_MAX_VARIABLE_NUMBER = 999
# Use a safe batch size below this limit
SQLITE_MAX_VARIABLES = 999
DEFAULT_BATCH_SIZE = 500


def table_exists(conn: sqlite3.Connection, name: str, *, schema: str = "main") -> bool:
    """Check a connected schema for a named table, including virtual tables."""
    if not schema.isidentifier():
        raise ValueError(f"not a schema name: {schema!r}")
    return (
        conn.execute(
            f"""SELECT 1 FROM "{schema}".sqlite_master WHERE type='table' AND name=?""", (name,)
        ).fetchone()
        is not None
    )


def has_conversation_owners_table(conn: sqlite3.Connection) -> bool:
    """Return True if the conversation_owners table exists.

    This is used to keep owner scoping safe on pre-migration databases.
    """
    return table_exists(conn, "conversation_owners")


SCOPE_TABLE = "_writing_convs"


@contextmanager
def scoped_conversations(conn: sqlite3.Connection, conversation_ids: Iterable[str]):
    """Populate ``SCOPE_TABLE`` with the conversations a delta write covers.

    A temp table rather than an ``IN (...)`` list because the same scope is
    consulted by several statements (delete, insert, override) and because a
    reparse run can carry more ids than ``SQLITE_MAX_VARIABLE_NUMBER``. The
    statements that read it are written once and shared between the full and
    delta paths, so the delta path cannot drift from the rebuild SQL: the only
    difference is this predicate.
    """
    conn.execute(f"CREATE TEMP TABLE IF NOT EXISTS {SCOPE_TABLE} (id TEXT PRIMARY KEY)")
    conn.execute(f"DELETE FROM {SCOPE_TABLE}")
    conn.executemany(
        f"INSERT OR IGNORE INTO {SCOPE_TABLE} VALUES (?)",
        [(cid,) for cid in dict.fromkeys(conversation_ids)],
    )
    try:
        yield SCOPE_TABLE
    finally:
        conn.execute(f"DROP TABLE IF EXISTS {SCOPE_TABLE}")


def owner_predicate(conversation_id_expr: str) -> str:
    """Return a composable owner-scoping predicate for a conversation id expression."""
    return (
        f"{conversation_id_expr} IN "
        "(SELECT conversation_id FROM conversation_owners WHERE user_id = ?)"
    )


def owner_exists(conversation_id_expr: str) -> str:
    """Return an EXISTS form of the owner-scoping predicate."""
    return (
        "EXISTS (SELECT 1 FROM conversation_owners co "
        f"WHERE co.conversation_id = {conversation_id_expr} AND co.user_id = ?)"
    )


def placeholders(n: int) -> str:
    """Generate placeholder string for IN clause.

    Args:
        n: Number of placeholders needed.

    Returns:
        String like "?, ?, ?" for n=3.
    """
    return ", ".join("?" * n)


def in_clause(values: list[Any]) -> tuple[str, list[Any]]:
    """Generate IN clause placeholder string and values tuple.

    Args:
        values: List of values for IN clause.

    Returns:
        Tuple of (placeholder_string, values_list).
        Example: ("?, ?, ?", [1, 2, 3])
    """
    return placeholders(len(values)), list(values)


def fetchall_dicts(
    conn: sqlite3.Connection,
    sql: str,
    params: tuple | list = (),
) -> list[dict]:
    """Execute query and return results as list of dicts.

    Args:
        conn: Database connection (row_factory is temporarily set).
        sql: SQL query string.
        params: Query parameters.

    Returns:
        List of dict rows.
    """
    old_factory = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.row_factory = old_factory


def batched_in_query(
    conn: sqlite3.Connection,
    sql_template: str,
    ids: Iterable[Any],
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    prefix_params: tuple | list = (),
    suffix_params: tuple | list = (),
) -> list[sqlite3.Row]:
    """Execute a query with IN() clause in batches to avoid SQLite variable limits.

    Args:
        conn: Database connection.
        sql_template: SQL with {placeholders} where the IN clause values go.
            Example: "SELECT * FROM foo WHERE x = ? AND id IN ({placeholders})"
        ids: Iterable of IDs for the IN clause.
        batch_size: Max IDs per batch (default 500, must be < 999).
        prefix_params: Params that appear before the IN clause values.
        suffix_params: Params that appear after the IN clause values.

    Returns:
        Aggregated list of rows from all batches.
    """
    id_list = list(ids)
    if not id_list:
        return []

    results: list[sqlite3.Row] = []
    for i in range(0, len(id_list), batch_size):
        batch = id_list[i : i + batch_size]
        ph = placeholders(len(batch))
        sql = sql_template.format(placeholders=ph)
        params = list(prefix_params) + list(batch) + list(suffix_params)
        results.extend(conn.execute(sql, params).fetchall())

    return results


def uncached_input_sql(response_alias: str = "r", *, harness_name: str | None = None) -> str:
    """SQL fragment: per-response UNCACHED input tokens, normalized across the
    provider input-token conventions.

    Anthropic reports ``input_tokens`` EXCLUSIVE of cache — ``cache_read`` /
    ``cache_creation`` are separate, additive fields. OpenAI reports it INCLUSIVE
    — ``cache_read`` is a subset already counted in ``input_tokens``. Verified on
    the live corpus (claude: input ≪ cache_read; codex: input ≥ cache_read).
    For other harnesses, cache reads exceeding input imply exclusive input.

    OpenCode stores uncached input for every provider it serves. Pass the
    harness name column when available to distinguish it from other multiplexers,
    including on response rows stored by older versions of siftd.

    The default branch is the inclusive form, so every row that reaches it must
    store ``input_tokens`` INCLUSIVE. An adapter whose native input is exclusive
    but whose source falls through to this branch normalizes at parse time:
    ``antigravity_cli`` (source ``google``) stores native input + cache_read.

    The caller's flatten MUST expose ``{r}.input_tokens``, ``{r}.cache_read`` and
    ``{r}.source`` as columns. Returns a non-negative scalar expression.
    """
    r = response_alias
    it = f"COALESCE({r}.input_tokens, 0)"
    cr = f"COALESCE({r}.cache_read, 0)"
    exclusive = f"{r}.source = 'anthropic'"
    if harness_name:
        exclusive += f" OR {harness_name} = 'opencode'"
    return (
        f"CASE"
        f" WHEN {exclusive} THEN {it}"  # exclusive: input is already uncached
        f" WHEN {it} < {cr} THEN {it}"               # exclusive signature (claude-backed 'multi')
        f" ELSE {it} - {cr}"                          # inclusive (openai + default): strip the subset
        f" END"
    )


def usage_model_id_sql(response_alias: str = "er", *, correlated: bool = False) -> str:
    """Charge to the identified billed model; multi-model response aggregates remain unallocated.

    The indexed lists are normally empty. Only an alternate model needs a raw-name lookup.

    ``correlated`` swaps the corpus-wide ``IN (SELECT target_id FROM attributes ...)``
    lists for per-response ``EXISTS`` probes on ``idx_attributes_key``. The
    whole-corpus rebuild keeps the set form (three materialized lists amortized over
    every response); a scoped refresh MUST pass ``correlated=True`` — the set form
    reads every attribute row of those keys no matter how few conversations the
    refresh covers, which measured 52 ms for a ONE-conversation refresh on the real
    anchor. Both forms evaluate to the same model id per response.
    """
    if correlated:
        aliased = f"{response_alias}.event_id"

        def has(key_sql: str) -> str:
            return (
                "EXISTS (SELECT 1 FROM attributes a_u"
                f" WHERE a_u.target_kind = 'response' AND a_u.target_id = {aliased}"
                f" AND a_u.scope = 'provider' AND a_u.key {key_sql})"
            )

        billed = has(f"= '{BILLED_MODEL_ATTRIBUTE}'")
        unallocated = has(f"IN ('{UNALLOCATED_MODEL_USAGE_ATTRIBUTE}', '{SESSION_COVERED_RESPONSE_ATTRIBUTE}')")
        return f"""CASE WHEN {unallocated} THEN NULL
        WHEN {billed} THEN (
            SELECT m_bill.id FROM attributes a_bill JOIN models m_bill ON m_bill.raw_name = a_bill.value
            WHERE a_bill.target_kind = 'response' AND a_bill.target_id = {aliased}
              AND a_bill.key = '{BILLED_MODEL_ATTRIBUTE}' AND a_bill.scope = 'provider'
        ) ELSE {response_alias}.model_id END"""
    return f"""CASE WHEN {response_alias}.event_id IN (
        SELECT target_id FROM attributes
        WHERE key IN ('{UNALLOCATED_MODEL_USAGE_ATTRIBUTE}', '{SESSION_COVERED_RESPONSE_ATTRIBUTE}') AND target_kind = 'response' AND scope = 'provider'
    ) THEN NULL WHEN {response_alias}.event_id IN (
        SELECT target_id FROM attributes
        WHERE key = '{BILLED_MODEL_ATTRIBUTE}' AND target_kind = 'response' AND scope = 'provider'
    ) THEN (
        SELECT m_bill.id FROM attributes a_bill JOIN models m_bill ON m_bill.raw_name = a_bill.value
        WHERE a_bill.target_kind = 'response' AND a_bill.target_id = {response_alias}.event_id
          AND a_bill.key = '{BILLED_MODEL_ATTRIBUTE}' AND a_bill.scope = 'provider'
    ) ELSE {response_alias}.model_id END"""


def true_input_sql(response_alias: str = "r") -> str:
    """SQL fragment: per-response TRUE TOTAL input tokens (uncached + cache read + cache creation).

    The one definition of "input tokens" every reported number uses: the usage rollup
    (``usage_by_conv_model.input_tokens``, hence the listing's ``tokens``) and the
    conversation detail's per-turn and per-conversation sums. Provider conventions
    are normalized by :func:`uncached_input_sql`. The caller's flatten MUST expose
    ``{r}.input_tokens``, ``{r}.cache_read``, ``{r}.cache_creation``, ``{r}.source`` and ``{r}.harness_name``;
    :func:`response_usage_sql` is one.
    """
    r = response_alias
    uncached = uncached_input_sql(r, harness_name=f"{r}.harness_name")
    return f"(({uncached}) + {r}.cache_read + {r}.cache_creation)"


def response_usage_sql(where: str, *, correlated_model_ids: bool = False) -> str:
    """A flatten of response events with the columns :func:`true_input_sql` reads.

    Use as ``FROM ({response_usage_sql("e.conversation_id = ?")}) r``. The cache
    components are correlated lookups on ``idx_attributes_key``, so a flatten scoped
    to one conversation reads only its responses' attributes (the whole-corpus
    rollup keeps its grouped joins). Exposes ``id``, ``conversation_id``,
    ``parent_id``, ``timestamp``, ``sequence``, ``billed_model_id``,
    ``provider_id``, ``input_tokens``, ``output_tokens``, ``source``,
    ``harness_name``, ``cache_read`` and ``cache_creation``.

    ``where`` sees the response as ``e`` (and ``er``). The joined tables use
    ``usage_``-prefixed aliases so a correlated caller's ``c`` (``e.conversation_id
    = c.id``) still binds to the outer conversation instead of this flatten's join.
    """

    def cache(key: str) -> str:
        return (
            "COALESCE((SELECT MAX(CAST(usage_a.value AS INTEGER)) FROM attributes usage_a"
            f" WHERE usage_a.key = '{key}' AND usage_a.target_kind = 'response'"
            " AND usage_a.target_id = e.id), 0)"
        )

    return (
        "SELECT e.id, e.conversation_id, e.parent_id, e.timestamp, e.sequence,"
        f" {usage_model_id_sql(correlated=correlated_model_ids)} AS billed_model_id,"
        " er.input_tokens, er.output_tokens, er.provider_id, usage_h.source AS source,"
        " usage_h.name AS harness_name,"
        f" {cache('cache_read_input_tokens')} AS cache_read,"
        f" {cache('cache_creation_input_tokens')} AS cache_creation"
        " FROM events e JOIN event_response er ON er.event_id = e.id"
        " LEFT JOIN conversations usage_c ON usage_c.id = e.conversation_id"
        " LEFT JOIN harnesses usage_h ON usage_h.id = usage_c.harness_id"
        f" WHERE e.kind = 'response' AND {where}"
    )


def model_usage_sql(conversation_filter: str, *, correlated_model_ids: bool = False) -> str:
    """Live response counts and per-model usage, overlaid with whole-session observations.

    The filter is a SQL comparison on a conversation ID (e.g. `= ?1` or `= c.id`).
    Summaries can supply a model that has no response. Each observed direction,
    including a measured zero, takes precedence independently.

    ``correlated_model_ids`` reaches :func:`response_usage_sql`: pass it when the
    filter scopes to a handful of conversations, or the billed-model lookups read
    every attribute row of their keys regardless of the scope.
    """
    response_facts = response_usage_sql(
        f"e.conversation_id {conversation_filter}", correlated_model_ids=correlated_model_ids
    )
    return f"""
        WITH facts AS (
            SELECT r.conversation_id, r.billed_model_id AS model_id,
                   CASE WHEN covered.target_id IS NULL THEN {true_input_sql()} END AS inputs,
                   CASE WHEN covered.target_id IS NULL THEN r.output_tokens END AS outputs,
                   CASE WHEN covered.target_id IS NULL THEN r.cache_read END AS cache_read,
                   CASE WHEN covered.target_id IS NULL THEN r.cache_creation END AS cache_creation, 1 AS responses,
                   r.input_tokens IS NOT NULL AS with_input, r.output_tokens IS NOT NULL AS with_output,
                   COALESCE(r.input_tokens, r.output_tokens) IS NOT NULL AS with_tokens
            FROM ({response_facts}) r
            LEFT JOIN attributes covered ON covered.target_kind = 'response' AND covered.target_id = r.id
                   AND covered.scope = 'provider' AND covered.key = '{SESSION_COVERED_RESPONSE_ATTRIBUTE}'
            UNION ALL
            SELECT target_id, NULL, json_extract(value, '$.inputTokens'), json_extract(value, '$.outputTokens'),
                   json_extract(value, '$.cacheReadTokens'), json_extract(value, '$.cacheWriteTokens'), 0, 0, 0, 0
            FROM attributes WHERE target_kind = 'conversation' AND scope = 'analyzer'
              AND key = '{UNALLOCATED_SESSION_USAGE_ATTRIBUTE}' AND json_valid(value) AND target_id {conversation_filter}
            UNION ALL
            SELECT conversation_id, model_id, NULL, NULL, NULL, NULL, 0, 0, 0, 0
            FROM conversation_model_usage WHERE conversation_id {conversation_filter}
        )
        SELECT f.conversation_id, f.model_id,
               CASE WHEN s.input_tokens IS NOT NULL THEN s.input_tokens
                    WHEN s.cache_read_tokens > 0 OR s.cache_creation_tokens > 0 THEN
                        MAX(COALESCE(SUM(f.inputs), 0), COALESCE(s.cache_read_tokens, SUM(f.cache_read), 0)
                                                       + COALESCE(s.cache_creation_tokens, SUM(f.cache_creation), 0))
                    ELSE SUM(f.inputs) END AS input_tokens,
               COALESCE(s.output_tokens, SUM(f.outputs)) AS output_tokens,
               COALESCE(s.cache_read_tokens, SUM(f.cache_read)) AS cache_read,
               COALESCE(s.cache_creation_tokens, SUM(f.cache_creation)) AS cache_creation,
               SUM(f.responses) AS responses, SUM(f.with_input) AS with_input,
               SUM(f.with_output) AS with_output, SUM(f.with_tokens) AS with_tokens
        FROM facts f LEFT JOIN conversation_model_usage s
          ON s.conversation_id = f.conversation_id AND s.model_id = f.model_id
        GROUP BY f.conversation_id, f.model_id
    """


def fallback_session_model_sql(conversation_id: str) -> str:
    """Choose the largest billed model when no response names a model."""
    return f"""(SELECT m.name FROM conversation_model_usage u JOIN models m ON m.id = u.model_id
                WHERE u.conversation_id = {conversation_id}
                ORDER BY COALESCE(u.input_tokens, 0) + COALESCE(u.output_tokens, 0) DESC, m.name LIMIT 1)"""


def price_is_complete_sql(pricing_alias: str = "pr") -> str:
    """SQL predicate: ``pricing_alias`` is a row that can price a response.

    Cost multiplies tokens by BOTH base rates (:func:`cost_expr_sql`), and a NULL
    rate propagates to a NULL cost, so a row missing either one prices nothing. This
    is the one definition of "complete": :func:`price_provider_id_sql` skips an
    incomplete serving row (it must not shadow the maker's), and the unpriced report
    treats an incomplete or absent row as unpriced, so the two cannot disagree.
    Evaluates to 0 (not NULL) over a LEFT JOIN's missing row.
    """
    a = pricing_alias
    return f"({a}.input_per_mtok IS NOT NULL AND {a}.output_per_mtok IS NOT NULL)"


def price_provider_id_sql(
    model_id: str = "r.model_id",
    provider_id: str = "r.provider_id",
    source: str = "r.source",
) -> str:
    """SQL scalar: the ``providers.id`` whose ``pricing`` row prices a response.

    THE rule for which price a response gets — every read of "what does this
    response cost" goes through it (today: :func:`price_join_sql`, used by the rollup
    rebuild; everything else reads the rollup's ``cost``). Siftd's cost is the
    model maker's list price for the tokens, so a response is priced at::

        (model, serving provider)   when that price exists, else
        (model, models.creator)     the maker's, else
        NULL                        unpriced — cost stays NULL, never $0

    The serving provider is the response's ``provider_id``, else the provider named
    by the harness ``source`` (legacy rows). A router's own price, once filed for
    it, wins over the maker's. A row missing either base rate prices nothing
    (:func:`price_is_complete_sql`), so it does not shadow the maker's. A local model has no ``creator`` and stays
    unpriced.

    Inputs of the rule: ``model_id``, ``provider_id``, ``source`` (SQL expressions,
    default the rollup flatten's columns) and ``models.creator``. A copy of the data
    that rule can read (``api/slice.py``) must carry all of them — the serving and
    harness-source providers, the maker provider, and their pricing rows.

    Returns a scalar subquery expression (NULL when nothing prices the response).
    """
    return (
        "COALESCE("
        "(SELECT _ps.provider_id FROM pricing _ps"
        f" WHERE _ps.model_id = {model_id} AND {price_is_complete_sql('_ps')}"
        f" AND _ps.provider_id = COALESCE({provider_id},"
        f" (SELECT _pv.id FROM providers _pv WHERE _pv.name = {source}))),"
        " (SELECT _pk.id FROM models _pm JOIN providers _pk ON _pk.name = _pm.creator"
        f" WHERE _pm.id = {model_id}))"
    )


def price_join_sql(response_alias: str = "r", pricing_alias: str = "pr") -> str:
    """SQL fragment: ``LEFT JOIN pricing`` on the row :func:`price_provider_id_sql` picks.

    1:1 by construction (``pricing`` is UNIQUE ``(model_id, provider_id)`` and the
    provider id is a scalar), so it cannot fan a response out. The flatten must
    expose ``{r}.model_id``, ``{r}.provider_id`` and ``{r}.source``.
    """
    r = response_alias
    p = pricing_alias
    return (
        f"LEFT JOIN pricing {p} ON {p}.model_id = {r}.model_id"
        f" AND {p}.provider_id = {price_provider_id_sql(f'{r}.model_id', f'{r}.provider_id', f'{r}.source')}"
    )


def cost_rates_sql(
    pricing_alias: str = "pr", *, coalesce_pricing: bool = False,
) -> tuple[str, str, str, str]:
    """SQL scalars: the four $/Mtok rates a price row bills at, in the order
    ``(input, cache_read, cache_creation, output)``.

    The one definition of the rates :func:`cost_expr_sql` multiplies, so a reader
    that splits a cost by token class (the economy's per-class dollars, the cache
    dividend) bills each class exactly as the cost column does. Cache rates are
    OVERRIDE-ONLY columns: NULL defaults to the standard Anthropic multiple of the
    input rate (read ×0.1, creation ×1.25). There is a single cache-creation rate:
    a 1-hour cache write is billed as a 5-minute one. With ``coalesce_pricing``
    False a NULL base rate stays NULL (unpriced, never $0).
    """
    p = pricing_alias
    input_rate = f"COALESCE({p}.input_per_mtok, 0)" if coalesce_pricing else f"{p}.input_per_mtok"
    output_rate = f"COALESCE({p}.output_per_mtok, 0)" if coalesce_pricing else f"{p}.output_per_mtok"
    # When input_rate is NULL (unpriced) the cache defaults resolve to NULL too.
    cache_read_rate = f"COALESCE({p}.cache_read_per_mtok, {input_rate} * 0.1)"
    cache_creation_rate = f"COALESCE({p}.cache_creation_per_mtok, {input_rate} * 1.25)"
    return input_rate, cache_read_rate, cache_creation_rate, output_rate


def cost_expr_sql(
    response_alias: str = "r",
    pricing_alias: str = "pr",
    *,
    coalesce_pricing: bool = False,
    harness_name: str | None = None,
    inclusive_input: bool = False,
) -> str:
    """SQL fragment: per-response cost — cache-aware, four billed components.

    Computes (before the caller's ``/ 1e6``)::

        uncached_input * input_rate
      + cache_creation * cache_creation_rate
      + cache_read     * cache_read_rate
      + output         * output_rate

    where ``uncached_input`` is :func:`uncached_input_sql` (so the token total and
    the cost can never disagree about what's cached), and the three input-side
    components are DISJOINT — no double-charging. This supersedes the old
    "subtract cache_read, bill nothing" form, which billed cache_read at zero and
    collapsed Anthropic cost to output-only (input_tokens being uncached there,
    ``input − cache_read`` clamped to 0).

    Cache rates are OVERRIDE-ONLY pricing columns: when
    ``cache_read_per_mtok`` / ``cache_creation_per_mtok`` are NULL they default to
    the standard Anthropic multiples of the input rate (read ×0.1, creation ×1.25)
    — exact for Anthropic, an approximation for any provider whose cache pricing
    isn't a standard multiple (set the column to override). When
    ``coalesce_pricing`` is False (default) a NULL ``input_per_mtok`` propagates to
    NULL cost — the "unpriced ≠ free" / em-dash invariant.

    REQUIRES the flatten to expose ``{r}.cache_read``, ``{r}.cache_creation``,
    ``{r}.source``, ``{r}.input_tokens``, ``{r}.output_tokens`` — this no longer
    runs its own ``attributes`` subquery (the rebuild joins the cache sums once).

    Returns an expression for use inside ``SUM()``; wrap with
    ``ROUND(SUM(...) / 1000000.0, 4)``.
    """
    r = response_alias
    input_rate, cache_read_rate, cache_creation_rate, output_rate = cost_rates_sql(
        pricing_alias, coalesce_pricing=coalesce_pricing,
    )

    uncached = uncached_input_sql(r, harness_name=harness_name)
    cr = f"COALESCE({r}.cache_read, 0)"
    cc = f"COALESCE({r}.cache_creation, 0)"
    if inclusive_input:
        uncached = f"MAX(0, COALESCE({r}.input_tokens, 0) - {cr} - {cc})"
    out = f"COALESCE({r}.output_tokens, 0)"
    return (
        f"({uncached}) * {input_rate}"
        f" + {cc} * {cache_creation_rate}"
        f" + {cr} * {cache_read_rate}"
        f" + {out} * {output_rate}"
    )


def batched_execute(
    conn: sqlite3.Connection,
    sql_template: str,
    ids: Iterable[Any],
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> int:
    """Execute a modifying query (DELETE, UPDATE) with IN() clause in batches.

    Args:
        conn: Database connection.
        sql_template: SQL with {placeholders} where the IN clause values go.
            Example: "DELETE FROM foo WHERE id IN ({placeholders})"
        ids: Iterable of IDs for the IN clause.
        batch_size: Max IDs per batch (default 500, must be < 999).

    Returns:
        Total number of affected rows across all batches.
    """
    id_list = list(ids)
    if not id_list:
        return 0

    total_affected = 0
    for i in range(0, len(id_list), batch_size):
        batch = id_list[i : i + batch_size]
        ph = placeholders(len(batch))
        sql = sql_template.format(placeholders=ph)
        cur = conn.execute(sql, batch)
        total_affected += cur.rowcount

    return total_affected


# ---------------------------------------------------------------------------
# Event order
# ---------------------------------------------------------------------------
#
# Order inside a conversation is the *recorded* order: ``events.sequence``,
# assigned by ``store_conversation`` in tree-walk order. Timestamp cannot carry
# it — ULIDs are random within a millisecond, so ``(timestamp, id)`` breaks a
# tie arbitrarily, and some adapters stamp every event with the session start.
# Legacy rows (written before schema v13) have a NULL sequence and keep the old
# ``(timestamp, id)`` order, so every reader that defines order spells it here,
# once, and `tests/architecture/test_event_order.py` holds that to the sources.
#
# A conversation is written whole, so its sequences are all set or all NULL;
# that is what lets the two forms below share one expression.


def event_order(alias: str = "", *, desc: bool = False) -> str:
    """ORDER BY terms for events of one conversation: sequence, then (timestamp, id).

    ``ORDER BY e.sequence, e.timestamp, e.id`` needs no COALESCE: SQLite sorts
    NULL first ascending (last descending), so an all-NULL legacy conversation
    falls through to ``(timestamp, id)`` and a sequenced one orders by sequence.
    For events of several conversations, put ``conversation_id`` first.
    """
    prefix = f"{alias}." if alias else ""
    direction = " DESC" if desc else ""
    return ", ".join(f"{prefix}{col}{direction}" for col in ("sequence", "timestamp", "id"))


def event_key(alias: str = "") -> str:
    """The row-value form of :func:`event_order`, for position predicates.

    ``WHERE {event_key('e')} < (?, ?, ?)`` is "strictly before" in the same
    order ``event_order`` sorts by. Row-value comparison against NULL is NULL,
    so the sequence is coalesced to -1 (what NULL-first ordering treats it as).
    Bind the right-hand side with :func:`event_key_params`.
    """
    prefix = f"{alias}." if alias else ""
    return f"(COALESCE({prefix}sequence, -1), {prefix}timestamp, {prefix}id)"


def event_key_params(row: Any) -> tuple[int, str, str]:
    """Bind values for :func:`event_key` from a row carrying sequence, timestamp, id."""
    sequence = row["sequence"]
    return (-1 if sequence is None else sequence, row["timestamp"], row["id"])
