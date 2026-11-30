"""Usage rollup — the keystone derived-tier fact table.

``usage_by_conv_model`` at grain ``(conversation_id, model_id, provider_id)`` is
the single usage fact for the corpus.  ``conversation_stats`` is its
model/provider-dropped cache, re-derived from it (see :func:`rebuild_rollups`).
Every per-model / per-workspace / per-harness / per-provider / global token+cost
breakdown is a ``GROUP BY`` over this table — which is why the per-response cost
definition lives *here only* (:func:`rebuild_usage_by_conv_model`) and is never
re-implemented at read time.

Grain note: ``provider_id`` is in the PK even though it is functionally
dependent on ``(conversation_id, model_id)`` in today's corpus (it adds 0 rows).
It is kept so per-provider spend/coverage is a ``GROUP BY`` rather than a
re-descent to raw, and so a future conversation that genuinely spans two
providers for one model splits into correct rows instead of a lossy merge.  A
side effect that keeps cost coherent: each group is single-provider, so its
pricing join resolves to exactly one row (or none) — a group is uniformly
priced or uniformly unpriced, never mixed, so per-group ``cost`` is cleanly a
number-or-NULL. "Unpriced" is therefore exactly ``cost IS NULL`` on this table:
readers that report unpriced models read it here instead of re-deriving the
price rule.
"""

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from siftd.domain.models import UNALLOCATED_SESSION_USAGE_ATTRIBUTE
from siftd.storage.derived_state import ROLLUPS, mark_clean
from siftd.storage.sql_helpers import (
    cost_expr_sql,
    model_usage_sql,
    price_join_sql,
    response_usage_sql,
    scoped_conversations,
    table_exists,
    true_input_sql,
    usage_model_id_sql,
)

_TABLE = "usage_by_conv_model"

_CREATE_SQL = f"""
CREATE TABLE IF NOT EXISTS {_TABLE} (
    conversation_id       TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    model_id              TEXT REFERENCES models(id) ON DELETE SET NULL,
    provider_id           TEXT REFERENCES providers(id) ON DELETE SET NULL,
    input_tokens          INTEGER NOT NULL DEFAULT 0,
    output_tokens         INTEGER NOT NULL DEFAULT 0,
    response_count        INTEGER NOT NULL DEFAULT 0,
    responses_with_tokens INTEGER NOT NULL DEFAULT 0,
    cost                  REAL,
    -- v10 cache columns. Listed LAST to match ALTER ADD COLUMN's append order, so
    -- a fresh DB and a v9→v10-migrated DB have identical column order (the slice
    -- copies by position; divergence would corrupt it).
    cache_read_tokens     INTEGER NOT NULL DEFAULT 0,
    cache_creation_tokens INTEGER NOT NULL DEFAULT 0
    , PRIMARY KEY (conversation_id, model_id, provider_id)
)
"""
# input_tokens here is the TRUE TOTAL input (uncached + cache_read + cache_creation),
# NOT raw event_response.input_tokens (provider-native: uncached-only for Anthropic,
# cache-inclusive for OpenAI). cache_read_tokens / cache_creation_tokens are the disjoint
# cache components, broken out so cost bills each at its own rate. Normalization to this
# common representation happens once, in rebuild_usage_by_conv_model (the only place that
# knows the per-provider input convention) — see sql_helpers.uncached_input_sql.

_CREATE_INDEX_SQL = f"CREATE INDEX IF NOT EXISTS idx_{_TABLE}_model ON {_TABLE}(model_id)"


def ensure_usage_by_conv_model_table(conn: sqlite3.Connection, *, commit: bool = False) -> None:
    """Create the usage_by_conv_model table + supporting index if absent."""
    conn.execute(_CREATE_SQL)
    conn.execute(_CREATE_INDEX_SQL)
    if commit:
        conn.commit()


def has_usage_by_conv_model_table(conn: sqlite3.Connection) -> bool:
    """Check whether the usage_by_conv_model table exists."""
    return table_exists(conn, _TABLE)


def _rollup_shape(conn: sqlite3.Connection) -> tuple[bool, bool]:
    """Whether the database has pricing, and whether it is cache-aware (v10).

    Cache-awareness is gated on the v10 schema. The discriminator is the PRICING
    cache-rate columns: only the v10 migration adds them, whereas the rollup table
    gets cache columns from the fresh DDL the moment v9 CREATEs it (so the rollup's
    own columns can't distinguish v9-mid-migration from v10). Gating on pricing
    means the v9 rebuild step runs the FROZEN legacy path — reproducing v9-era
    cost/tokens so v9's cost-parity assertion still holds — and only a true v10 DB
    (fresh schema or post-ALTER) folds cache in, with the pricing cache-rate columns
    cost_expr_sql reads guaranteed present. With no pricing table at all (synthetic
    DBs) cost is NULL regardless, so the rollup's own cache columns gate the tokens.
    """

    def _has_col(table: str, col: str) -> bool:
        return any(row[1] == col for row in conn.execute(f"PRAGMA table_info({table})"))

    has_pricing = table_exists(conn, "pricing")
    cache_aware = (
        _has_col("pricing", "cache_read_per_mtok")
        if has_pricing
        else _has_col(_TABLE, "cache_read_tokens")
    )
    return has_pricing, cache_aware


def rebuild_usage_by_conv_model(conn: sqlite3.Connection, *, commit: bool = False) -> int:
    """Rebuild the entire usage_by_conv_model rollup from the event tables.

    One set-based ``GROUP BY (conversation_id, model_id, provider_id)``.  The
    flatten ``r`` spans ``events`` + ``event_response`` + the harness ``source``
    (the per-provider input-token convention key) + per-response cache sums from
    the polymorphic ``attributes`` table (keyed on ``e.id``, the response event id).

    Token normalization: ``input_tokens`` is stored as the TRUE TOTAL input —
    ``uncached + cache_read + cache_creation`` — via :func:`true_input_sql`, the
    same definition the conversation detail reads (over :func:`response_usage_sql`),
    and the two cache components are also stored disjointly so cost can bill each
    at its rate (:func:`cost_expr_sql`). The token total and the cost share the
    same ``uncached`` definition, so they cannot disagree about what's cached.

    All joins are 1:1 — conversations/harnesses by PK, the two cache subqueries
    GROUP BY ``target_id`` (one row per response), ``providers.name`` UNIQUE,
    ``pricing`` UNIQUE(model_id, provider_id) behind a scalar provider id — so no row
    fans out before the aggregate (the precondition that keeps the 290x fan-out class structurally out
    of reach).  ``cost`` is stored UNROUNDED (dollars); the per-conversation round
    happens once, when ``conversation_stats`` sums these rows.

    Returns the number of rollup rows written.
    """
    ensure_usage_by_conv_model_table(conn)
    conn.execute(f"DELETE FROM {_TABLE}")

    has_pricing, cache_aware = _rollup_shape(conn)

    if cache_aware:
        insert_cols = (
            "(conversation_id, model_id, provider_id, input_tokens, output_tokens, "
            "response_count, responses_with_tokens, cost, "
            "cache_read_tokens, cache_creation_tokens)"
        )
        # input_tokens stores the TRUE total; cache components stored disjointly.
        metric_cols = (
            f"COALESCE(SUM({true_input_sql('r')}), 0),\n"
            "            COALESCE(SUM(r.output_tokens), 0),"
        )
        cache_cols = (
            "            COALESCE(SUM(r.cache_read), 0),\n"
            "            COALESCE(SUM(r.cache_creation), 0)"
        )
        per_response_cost = cost_expr_sql("r", "pr", harness_name="r.harness_name")
    else:
        insert_cols = (
            "(conversation_id, model_id, provider_id, input_tokens, output_tokens, "
            "response_count, responses_with_tokens, cost)"
        )
        metric_cols = (
            "COALESCE(SUM(r.input_tokens), 0),\n"
            "            COALESCE(SUM(r.output_tokens), 0),"
        )
        cache_cols = None
        # FROZEN v9-era per-response cost: subtract cache_read from input, bill the
        # remainder at the input rate, bill nothing for cache. Uses r.cache_read from
        # the flatten (same value the old attributes subquery produced).
        per_response_cost = (
            "(CASE WHEN COALESCE(r.input_tokens, 0) - r.cache_read < 0 THEN 0 "
            "ELSE COALESCE(r.input_tokens, 0) - r.cache_read END) * pr.input_per_mtok "
            "+ COALESCE(r.output_tokens, 0) * pr.output_per_mtok"
        )

    cost_expr = "NULL"
    cost_join = ""
    if has_pricing:
        # Unrounded per-group dollars.  NULL propagates when unpriced (no COALESCE
        # on the per-mtok rates), preserving the cost>0 vs IS NULL distinction.
        cost_expr = f"SUM({per_response_cost}) / 1000000.0"
        if cache_aware:
            # Which price row a response gets (serving provider, else the model's
            # maker) is decided once, in price_join_sql.
            cost_join = price_join_sql("r", "pr")
        else:
            # FROZEN with the v9-era cost above: the serving provider's price only,
            # so v9's cost-parity assertion compares like with like.
            cost_join = (
                "LEFT JOIN providers p_fallback ON p_fallback.name = r.source "
                "LEFT JOIN pricing pr "
                "ON pr.model_id = r.model_id "
                "AND pr.provider_id = COALESCE(r.provider_id, p_fallback.id)"
            )

    # Trailing cache columns (when cache_aware) keep the SELECT aligned with the
    # column list, which ends with cost then the two cache columns.
    tail = f",\n            {cost_expr}" + (f",\n{cache_cols}" if cache_cols else "")

    conn.execute(f"""
        INSERT INTO {_TABLE} {insert_cols}
        SELECT
            r.conversation_id,
            r.model_id,
            r.provider_id,
            {metric_cols}
            COUNT(*),
            SUM(CASE WHEN r.input_tokens IS NOT NULL OR r.output_tokens IS NOT NULL
                     THEN 1 ELSE 0 END){tail}
        FROM (
            SELECT e.id, e.conversation_id, er.input_tokens, er.output_tokens,
                   {usage_model_id_sql()} AS model_id, er.provider_id,
                   h.source AS source, h.name AS harness_name,
                   COALESCE(cr.v, 0) AS cache_read,
                   COALESCE(cc.v, 0) AS cache_creation
            FROM events e
            JOIN event_response er ON er.event_id = e.id
            LEFT JOIN conversations c ON c.id = e.conversation_id
            LEFT JOIN harnesses h ON h.id = c.harness_id
            LEFT JOIN (
                SELECT target_id, MAX(CAST(value AS INTEGER)) AS v
                FROM attributes
                WHERE target_kind = 'response' AND key = 'cache_read_input_tokens'
                GROUP BY target_id
            ) cr ON cr.target_id = e.id
            LEFT JOIN (
                SELECT target_id, MAX(CAST(value AS INTEGER)) AS v
                FROM attributes
                WHERE target_kind = 'response' AND key = 'cache_creation_input_tokens'
                GROUP BY target_id
            ) cc ON cc.target_id = e.id
            WHERE e.kind = 'response'
        ) r
        {cost_join}
        GROUP BY r.conversation_id, r.model_id, r.provider_id
    """)
    if cache_aware and table_exists(conn, "conversation_model_usage"):
        _apply_session_model_usage(conn, has_pricing=has_pricing)
    count = conn.execute(f"SELECT COUNT(*) FROM {_TABLE}").fetchone()[0]
    if commit:
        conn.commit()
    return count


def _has_session_billing(conn: sqlite3.Connection, scope: str | None) -> bool:
    """Whether any conversation (in ``scope``, or anywhere) is session-billed.

    Two sources qualify, and both must be asked: a conversation with
    ``conversation_model_usage`` rows (whole-session totals observed for specific
    models), and a conversation carrying ``UNALLOCATED_SESSION_USAGE_ATTRIBUTE``
    (session usage that could not be allocated to a model at all — the residual
    session bucket). The second is not implied by the first: a session whose usage
    was entirely unallocated writes the attribute and no usage row, and it still
    needs its NULL-model group replaced. Asking only the first left that case with
    a response-derived bucket that a rebuild never replaced.

    One definition for both paths, so the scoped refresh cannot enter this work
    under a different condition than the rebuild does.
    """
    scope_conv = f" WHERE conversation_id IN (SELECT id FROM {scope})" if scope else ""
    if conn.execute(
        f"SELECT 1 FROM conversation_model_usage{scope_conv} LIMIT 1"
    ).fetchone() is not None:
        return True
    scope_target = f" AND target_id IN (SELECT id FROM {scope})" if scope else ""
    return conn.execute(
        "SELECT 1 FROM attributes WHERE target_kind = 'conversation'"
        f" AND scope = 'analyzer' AND key = ?{scope_target} LIMIT 1",
        (UNALLOCATED_SESSION_USAGE_ATTRIBUTE,),
    ).fetchone() is not None


def _apply_session_model_usage(
    conn: sqlite3.Connection, *, has_pricing: bool, scope: str | None = None
) -> None:
    """Replace only groups with authoritative session billing, leaving response counts intact.

    ``scope`` names a temp table of conversation ids to confine the replacement to
    (the delta path); None covers every conversation with session billing. Both
    forms share the statement text, so a scoped refresh cannot compute a different
    value from the rebuild — it can only touch fewer rows.

    The early return is part of the cost story, not just an optimization. Asked
    globally, it lets a single session-billed conversation anywhere in the corpus
    drag every one-conversation refresh through this function, whose ``live`` union
    reads the covered-by-session attributes. Scoped, the question is asked of the
    scope only: is any conversation here session-billed, or carrying unallocated
    session usage?
    """
    if not _has_session_billing(conn, scope):
        return
    scope_target = f" AND target_id IN (SELECT id FROM {scope})" if scope else ""
    # The scope predicate goes *inside* the answer-set subquery, not beside it:
    # outside, SQLite materializes every usage row in the corpus before filtering
    # (measured: a covering SCAN of conversation_model_usage for a two-conversation
    # refresh); inside, it seeks the scope's rows and nothing else.
    in_scope = f" WHERE conversation_id IN (SELECT id FROM {scope})" if scope else ""
    conn.execute(f"""DELETE FROM {_TABLE} WHERE (conversation_id, model_id) IN
                 (SELECT conversation_id, model_id FROM conversation_model_usage{in_scope})""")
    unallocated = f"""SELECT target_id FROM attributes WHERE target_kind = 'conversation'
                     AND scope = 'analyzer' AND key = '{UNALLOCATED_SESSION_USAGE_ATTRIBUTE}'{scope_target}"""
    conn.execute(f"DELETE FROM {_TABLE} WHERE model_id IS NULL AND conversation_id IN ({unallocated})")
    # Every conversation ``_has_session_billing`` admitted, or the rebuild would
    # delete the NULL-model group above and then never restore it: a session whose
    # usage was entirely unallocated has an attribute and no usage row, so it is
    # named by the attribute alone.
    live = model_usage_sql(
        f"IN (SELECT id FROM {scope})" if scope
        else "IN (SELECT conversation_id FROM conversation_model_usage"
             f" UNION SELECT target_id FROM attributes WHERE target_kind = 'conversation'"
             f" AND scope = 'analyzer' AND key = '{UNALLOCATED_SESSION_USAGE_ATTRIBUTE}')",
        correlated_model_ids=bool(scope),
    )
    cost = f"({cost_expr_sql(inclusive_input=True)}) / 1000000.0" if has_pricing else "NULL"
    pricing = price_join_sql("r", "pr") if has_pricing else ""
    conn.execute(f"""
        INSERT INTO {_TABLE} (conversation_id, model_id, provider_id, input_tokens, output_tokens,
                              cache_read_tokens, cache_creation_tokens, response_count, responses_with_tokens, cost)
        SELECT r.conversation_id, r.model_id, r.provider_id, COALESCE(r.input_tokens, 0), COALESCE(r.output_tokens, 0),
               COALESCE(r.cache_read, 0), COALESCE(r.cache_creation, 0), r.responses, r.with_tokens, {cost}
        FROM (
            SELECT l.*, h.source, p.id AS provider_id FROM ({live}) l
            LEFT JOIN conversation_model_usage s ON s.conversation_id = l.conversation_id AND s.model_id = l.model_id
            JOIN conversations c ON c.id = l.conversation_id JOIN harnesses h ON h.id = c.harness_id
            LEFT JOIN providers p ON p.name = h.source
            WHERE s.model_id IS NOT NULL OR (l.model_id IS NULL AND l.conversation_id IN ({unallocated}))
        ) r {pricing}
    """)


def refresh_usage_by_conv_model(
    conn: sqlite3.Connection, conversation_ids: Iterable[str], *, commit: bool = False
) -> int:
    """Re-derive the rollup for ``conversation_ids`` only, leaving other rows alone.

    The delta form of :func:`rebuild_usage_by_conv_model`, with the same value
    semantics and the same shared fragments (``true_input_sql``, ``cost_expr_sql``,
    ``price_join_sql``, the session-billing override). It differs in two ways,
    both deliberate:

    - **The flatten is correlated, not grouped.** A scoped refresh reads one
      conversation's responses and their cache attributes through
      ``idx_attributes_key`` instead of grouping every response attribute in the
      corpus. That is the point of the slice: a one-conversation ingest must not
      scan a corpus-sized ``attributes`` table. The value at the grain is the
      same either way, and ``tests/test_rollup_delta.py`` pins the equivalence
      row-for-row across ingest, replace, delete and merge.
    - **It cannot run on a v9-era schema.** The frozen legacy cost definition
      only exists in the grouped rebuild, and a scoped path would be a second
      copy of it. Such a database is mid-migration; nothing ingests into one, so
      this falls back to the full rebuild rather than duplicating that path.

    Returns the number of rollup rows written. The caller settles the ``rollups``
    dirty flag (see ``storage/derived_state.py``): a delta covers only its scope.
    """
    ids = list(dict.fromkeys(conversation_ids))
    if not ids:
        return 0
    has_pricing, cache_aware = _rollup_shape(conn)
    if not cache_aware:  # pragma: no cover — v9-era schema; see the docstring
        return rebuild_usage_by_conv_model(conn, commit=commit)
    ensure_usage_by_conv_model_table(conn)
    with scoped_conversations(conn, ids) as scope:
        conn.execute(f"DELETE FROM {_TABLE} WHERE conversation_id IN (SELECT id FROM {scope})")
        cost_expr = "NULL"
        cost_join = ""
        if has_pricing:
            # Unrounded per-group dollars, exactly as the rebuild computes them.
            cost_expr = f"SUM({cost_expr_sql('r', 'pr', harness_name='r.harness_name')}) / 1000000.0"
            cost_join = price_join_sql("r", "pr")
        # The flatten is MATERIALIZED, not inlined. SQLite otherwise flattens it and
        # re-evaluates its correlated per-response lookups (billed model, the two
        # cache components) once per reference — for price_join_sql, the GROUP BY,
        # the token sum and the cost sum. Materialized: 89 -> 57 ms for a 100-
        # conversation refresh on the real anchor, 469 -> 281 ms for all 548, with
        # identical rows (the equivalence tests below pin that). Requires SQLite
        # 3.35 (2021), far below any interpreter the project supports.
        written = conn.execute(f"""
            WITH r AS MATERIALIZED (
                SELECT f.*, f.billed_model_id AS model_id
                FROM ({response_usage_sql(f"e.conversation_id IN (SELECT id FROM {scope})", correlated_model_ids=True)}) f
            )
            INSERT INTO {_TABLE}
                (conversation_id, model_id, provider_id, input_tokens, output_tokens,
                 response_count, responses_with_tokens, cost,
                 cache_read_tokens, cache_creation_tokens)
            SELECT r.conversation_id, r.billed_model_id, r.provider_id,
                   COALESCE(SUM({true_input_sql('r')}), 0),
                   COALESCE(SUM(r.output_tokens), 0),
                   COUNT(*),
                   SUM(CASE WHEN r.input_tokens IS NOT NULL OR r.output_tokens IS NOT NULL
                            THEN 1 ELSE 0 END),
                   {cost_expr},
                   COALESCE(SUM(r.cache_read), 0),
                   COALESCE(SUM(r.cache_creation), 0)
            FROM r
            {cost_join}
            GROUP BY r.conversation_id, r.billed_model_id, r.provider_id
        """).rowcount
        if table_exists(conn, "conversation_model_usage"):
            _apply_session_model_usage(conn, has_pricing=has_pricing, scope=scope)
    if commit:
        conn.commit()
    return written


def refresh_rollups(
    conn: sqlite3.Connection, conversation_ids: Iterable[str], *, commit: bool = False
) -> int:
    """Delta-maintain both rollup tables for ``conversation_ids``.

    Nothing outside the scope is written, so the cost is proportional to the
    conversations the caller touched — a no-op ingest touches none and calls
    nothing. Deleted conversations need no entry here: their rollup and stats rows
    cascade with the conversation row (both are ``ON DELETE CASCADE``).

    Returns the number of conversation_stats rows written, mirroring
    :func:`rebuild_rollups` (the count of conversations whose row was refreshed).
    """
    from siftd.storage.conversation_stats import (
        has_tool_call_count_column,
        refresh_conversation_stats,
    )
    from siftd.storage.tool_usage import has_tool_usage_table, refresh_tool_usage

    if not has_tool_usage_table(conn) or not has_tool_call_count_column(conn):
        # The tier is mid-migration — this database was written before the
        # statistics tier grew the tool table or the count column. A delta would
        # leave every conversation it did not touch reporting zero, so derive the
        # whole tier once and let this be the last time the shape is checked.
        # (Same shape as the v9 fallback in ``refresh_usage_by_conv_model``.)
        return rebuild_rollups(conn, commit=commit)

    refresh_usage_by_conv_model(conn, conversation_ids)
    count = refresh_conversation_stats(conn, conversation_ids)
    # Same delta, same scope, same flag: the statistics sweep's tool counts are a
    # projection of the events this write touched, exactly like the token totals.
    refresh_tool_usage(conn, conversation_ids)
    if commit:
        conn.commit()
    return count


@dataclass(frozen=True)
class RollupSyncStatus:
    """What :func:`rollup_sync_status` measured (a dataclass so callers can narrow)."""

    conversations: int
    responses: int
    stats_rows: int | None
    rollup_rows: int | None
    #: Raw ``event_tool_call`` rows naming a tool, and the same count as the two
    #: derived projections carry it — the statistics sweep now reads both.
    tool_calls: int | None = None
    stats_tool_calls: int | None = None
    tool_uses: int | None = None


def rollup_sync_status(conn: sqlite3.Connection) -> RollupSyncStatus:
    """Counts that say whether the derived usage tier still describes the raw rows.

    The counterpart of :func:`siftd.storage.fts.fts_flag_and_drift`, for the tier
    that has no triggers: it derives the answer without consulting the ``rollups``
    dirty flag, so a write that never recorded itself is still visible.

    ``rollup_rows`` is ``SUM(usage_by_conv_model.response_count)``, not a row count —
    the table is at (conversation, model, provider) grain, while every response
    event lands in exactly one group, so the SUM is the count that must equal
    ``responses``. ``None`` means the table is absent (never built), which is a
    different fault from being empty.
    """
    from siftd.storage.conversation_stats import has_conversation_stats_column
    from siftd.storage.tool_usage import tool_usage_sync_status

    conversations = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
    responses = conn.execute("SELECT COUNT(*) FROM events WHERE kind = 'response'").fetchone()[0]
    stats_rows = rollup_rows = stats_tool_calls = None
    if table_exists(conn, "conversation_stats"):
        stats_rows = conn.execute("SELECT COUNT(*) FROM conversation_stats").fetchone()[0]
    if has_conversation_stats_column(conn, "tool_call_count"):
        # Absent before the first write on an upgraded database, and `doctor` runs
        # on read-only opens too: the tool count is then simply not derivable yet.
        stats_tool_calls = conn.execute(
            "SELECT COALESCE(SUM(tool_call_count), 0) FROM conversation_stats"
        ).fetchone()[0]
    if table_exists(conn, _TABLE):
        rollup_rows = conn.execute(
            f"SELECT COALESCE(SUM(response_count), 0) FROM {_TABLE}"
        ).fetchone()[0]
    tool_calls, tool_uses = tool_usage_sync_status(conn)
    return RollupSyncStatus(
        conversations=conversations,
        responses=responses,
        stats_rows=stats_rows,
        rollup_rows=rollup_rows,
        tool_calls=tool_calls,
        stats_tool_calls=stats_tool_calls,
        tool_uses=tool_uses,
    )


def rebuild_rollups(conn: sqlite3.Connection, *, commit: bool = False) -> int:
    """Rebuild the derived tier in dependency order.

    ``usage_by_conv_model`` (the usage fact) first, then ``conversation_stats``
    (its model/provider-dropped cache) re-derived from it.  This is the entry
    point ingest and the v9 migration call — ``rebuild_conversation_stats``
    alone assumes the rollup is already current.

    Returns the conversation_stats row count.
    """
    from siftd.storage.conversation_stats import rebuild_conversation_stats
    from siftd.storage.tool_usage import rebuild_tool_usage

    rebuild_usage_by_conv_model(conn)
    count = rebuild_conversation_stats(conn)
    rebuild_tool_usage(conn)
    # A rebuild derives every row, so it may clear the delta path's flag outright
    # (the scope rule in ``dirty_scope`` does not apply). Readers do not consult
    # this flag; it only decides whether the next ingest may skip the rollup work.
    mark_clean(conn, ROLLUPS)
    if commit:
        conn.commit()
    return count
