"""Caveats — editorial annotations threaded from execute through render.

A Caveat is a `Finding` with a `target`. Producers register against an
`(kind, applies_to)` pair via `@caveat_producer`; dispatch runs them after
execute() and threads their output into the renderer through
`render_context["caveats"]`. This is the substrate for editorial honesty:
the data layer reports values, the caveats layer reports the gaps.

Vocabulary distinction lives in the namespace (`siftd.api.caveats`), not
in a new structural type. `Caveat = Finding`; the alias preserves field
names so renderer code reads naturally.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC
from pathlib import Path
from typing import TYPE_CHECKING, Any

from siftd.doctor.contract import Finding
from siftd.storage.sql_helpers import table_exists

_log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from siftd.api.dispatch import Operation

# Vocabulary alias — same shape as Finding, distinct namespace.
Caveat = Finding


@dataclass
class ProducerContext:
    """Shared state threaded through all producers for a single dispatch call.

    Holds a lazily-opened read-only SQLite connection so 10+ producers
    don't each open their own connection on the same call.
    """

    db_path: str | Path
    _conn: sqlite3.Connection | None = field(default=None, init=False, repr=False)

    def db(self) -> sqlite3.Connection:
        if self._conn is None:
            from siftd.api.database import open_database
            self._conn = open_database(Path(self.db_path), read_only=True)
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None


@dataclass(frozen=True)
class ProducerSpec:
    """Registered caveat producer.

    Attributes:
        kind: Caveat kind name (e.g. "pricing-missing"). Matches Finding.check.
        fn: (op, result, ctx) -> list[Finding]. Result type depends on op.
        applies_to: (op) -> bool. Gates execution; the producer's compute is
            paid only when the predicate returns True.
    """

    kind: str
    fn: Callable[[Any, Any, ProducerContext], list[Finding]]
    applies_to: Callable[[Any], bool]


_producers: list[ProducerSpec] = []


def caveat_producer(
    kind: str,
    applies_to: Callable[[Any], bool],
) -> Callable[
    [Callable[[Any, Any, ProducerContext], list[Finding]]],
    Callable[[Any, Any, ProducerContext], list[Finding]],
]:
    """Register a function as a caveat producer for `kind`.

    `applies_to(op)` is the gate — return True to run the producer for this
    Operation. Predicates should be cheap (attribute checks, identity
    comparisons); expensive work belongs inside the producer body.
    """
    def decorator(fn):
        _producers.append(ProducerSpec(kind=kind, fn=fn, applies_to=applies_to))
        return fn
    return decorator


# Cap constants
_MAX_HINTS = 1
_MAX_INFOS = 3


def run_producers(op: Operation, result: Any, ctx: ProducerContext) -> list[Finding]:
    """Run all registered producers whose `applies_to` accepts the op.

    After collecting, applies cap policy:
    - unknown severities: uncapped pass-through (kept for forward compatibility)
    - errors: uncapped
    - warnings: uncapped
    - infos: capped at 3; overflow emits a single "findings-truncated" info
    - hints: capped at 1
    Assembly order: unknown → errors → warnings → infos (capped + overflow) → hints
    """
    # I4 — multi-tenant leak guard. Every producer queries the whole DB (corpus
    # counts, ingest health, FTS / embedding staleness, pending-tag totals); none
    # are owner-bounded yet. On an owner-scoped request (serve binds `owner` to
    # the authenticated identity) a scoped tenant would otherwise receive caveats
    # computed over *every* tenant's data — an operational-metadata leak across
    # the tenant boundary, the caveat-channel sibling of the I03/I04 read-path
    # IDOR. Until per-producer owner-scoping lands (deferred post-0.9.0), the only
    # safe behavior on a scoped request is to emit no caveats. The result rows are
    # already owner-scoped by execute(op); this blanks only the advisory channel.
    if op.params.get("owner"):
        return []

    raw: list[Finding] = []
    for spec in _producers:
        if spec.applies_to(op):
            try:
                raw.extend(spec.fn(op, result, ctx))
            except Exception:
                _log.debug("caveat producer %r failed", spec.kind, exc_info=True)
                pass  # producers are advisory; don't break the primary result

    errors = [f for f in raw if f.severity == "error"]
    warnings = [f for f in raw if f.severity == "warning"]
    infos = [f for f in raw if f.severity == "info"]
    hints = [f for f in raw if f.severity == "hint"]
    others = [
        f
        for f in raw
        if f.severity not in {"error", "warning", "info", "hint"}
    ]

    capped_hints = hints[:_MAX_HINTS]

    overflow: list[Finding] = []
    if len(infos) > _MAX_INFOS:
        n = len(infos) - _MAX_INFOS
        overflow = [Finding(
            check="findings-truncated",
            severity="info",
            message=f"+{n} more info finding{'s' if n != 1 else ''} (use --verbose to show all)",
            fix_available=False,
        )]
    capped_infos = infos[:_MAX_INFOS]

    return others + errors + warnings + capped_infos + overflow + capped_hints


# ---------------------------------------------------------------------------
# Pricing producer (slice 1)
# ---------------------------------------------------------------------------

def _is_list_conversations_at_depth(op) -> bool:
    """Predicate: list_conversations rendered as a list, depth>=3.

    Restricted to `render_method == "list"` (not "detail") — a list-typed
    result is required for iteration. Restricted to depth>=3 because the
    cost column itself only renders at full depth.
    """
    from siftd.api.conversations import list_conversations
    return (
        op.fn is list_conversations
        and op.render_method == "list"
        and op.fidelity.depth >= 3
    )


@caveat_producer(kind="pricing-missing", applies_to=_is_list_conversations_at_depth)
def _pricing_caveats(op, summaries, ctx: ProducerContext) -> list[Finding]:
    """Per-row caveat: response references a model with no pricing data.

    Cost gating: if every row has a computed cost, short-circuit before
    touching the database. Otherwise one query against the pricing table
    serves the whole result set.
    """
    if not summaries:
        return []
    if not any(s.cost is None for s in summaries):
        return []

    # Scoped to the page: the corpus-wide form scanned `event_response` (1.8M rows,
    # 13.1 s cold / 1.8 s warm on the server) to answer a question about at most the
    # rows on screen. Only the unpriced row's own conversations are asked about, and
    # the answer uses the same price rule, so it cannot disagree with `cost IS NULL`.
    from siftd.storage.sqlite import unpriced_models_for_conversations

    candidates = [s for s in summaries if s.model and s.cost is None]
    if not candidates:
        return []
    unpriced_rows = unpriced_models_for_conversations(
        ctx.db(), [s.id for s in candidates]
    )
    if not unpriced_rows:
        return []
    unpriced_models = {r["model_name"] for r in unpriced_rows}

    return [
        Finding(
            check="pricing-missing",
            severity="warning",
            message=f"No pricing data for {s.model}",
            fix_available=False,
            context={"model": s.model},
            target=s.id,
        )
        for s in candidates
        if s.model in unpriced_models
    ]


# ---------------------------------------------------------------------------
# Active sessions producer (B7)
# ---------------------------------------------------------------------------

def _is_list_conversations_with_workspace_filter(op) -> bool:
    """Predicate: list_conversations rendered as list with workspace filter.

    Producer fires only when filtering by workspace — prevents noise from
    running against unscoped results.
    """
    from siftd.api.conversations import list_conversations
    return (
        op.fn is list_conversations
        and op.render_method == "list"
        and op.params.get("workspace") is not None
    )


@caveat_producer(kind="active-sessions", applies_to=_is_list_conversations_with_workspace_filter)
def _active_sessions_caveats(op, summaries, ctx: ProducerContext) -> list[Finding]:
    """Aggregated finding: active sessions not yet ingested in this workspace.

    Active sessions are by definition not yet ingested (still being written).
    Reports count of live sessions for awareness.
    """
    if not summaries:
        return []

    workspace = op.params.get("workspace")
    if not workspace:
        return []

    from siftd.peek import list_active_sessions

    active = list_active_sessions(workspace=workspace)
    if not active:
        return []

    n = len(active)
    return [
        Finding(
            check="active-sessions",
            severity="info",
            message=f"{n} active session{'s' if n != 1 else ''} in this workspace not yet ingested",
            fix_available=True,
            fix_command="siftd ingest",
            context={"count": n, "workspace": workspace},
        )
    ]


# ---------------------------------------------------------------------------
# Workspace identity producer (slice 1)
# ---------------------------------------------------------------------------

def _is_list_conversations_with_workspace(op) -> bool:
    """Predicate: list_conversations rendered as a list, depth>=2.

    Workspace column appears at depth>=2. Restricted to render_method == "list"
    for list-typed iteration.
    """
    from siftd.api.conversations import list_conversations
    return (
        op.fn is list_conversations
        and op.render_method == "list"
        and op.fidelity.depth >= 2
    )


@caveat_producer(kind="workspace-identity", applies_to=_is_list_conversations_with_workspace)
def _workspace_identity_caveats(op, summaries, ctx: ProducerContext) -> list[Finding]:
    """Per-workspace caveat: workspace_id is unresolvable (no entry in workspaces table).

    A conversation with workspace_id = NULL or orphaned to a missing workspace
    cannot be filtered or grouped by workspace. One query identifies unresolvable
    workspace_ids across the whole result set.
    """
    if not summaries:
        return []

    conv_ids = [s.id for s in summaries]

    conn = ctx.db()

    # Find workspace_ids referenced by these conversations
    placeholders = ",".join("?" * len(conv_ids))
    workspace_rows = conn.execute(
        f"""SELECT DISTINCT c.workspace_id FROM conversations c
           WHERE c.id IN ({placeholders}) AND c.workspace_id IS NOT NULL""",
        conv_ids,
    ).fetchall()

    if not workspace_rows:
        return []

    workspace_ids = {r["workspace_id"] for r in workspace_rows}

    # Find which workspace_ids don't exist in the workspaces table
    ws_placeholders = ",".join("?" * len(workspace_ids))
    existing_rows = conn.execute(
        f"""SELECT id FROM workspaces WHERE id IN ({ws_placeholders})""",
        list(workspace_ids),
    ).fetchall()
    existing_ids = {r["id"] for r in existing_rows}

    unresolvable_ids = workspace_ids - existing_ids

    from siftd.output._id_format import short_id

    return [
        Finding(
            check="workspace-identity",
            severity="info",
            message=f"Workspace {short_id(wid)} has no entry in workspaces table — workspace filter may not resolve correctly",
            fix_available=False,
            context={"workspace_id": wid},
        )
        for wid in sorted(unresolvable_ids)
    ]


# ---------------------------------------------------------------------------
# Workspace duplicates producer — surfaces doctor finding into ambient flow
# ---------------------------------------------------------------------------

@caveat_producer(kind="workspace-duplicates", applies_to=_is_list_conversations_with_workspace)
def _workspace_duplicates_caveats(op, summaries, ctx: ProducerContext) -> list[Finding]:
    """Caveat: workspaces share a git remote (legacy duplicates pre-dating
    preventive dedup at storage/sqlite.py:get_or_create_workspace).

    New ingests cannot accrete duplicates because the upsert path reuses
    rows by git_remote. This producer surfaces the legacy condition into
    `siftd query` so users don't have to run `siftd doctor` to discover it.
    """
    if not Path(ctx.db_path).exists():
        return []

    from siftd.storage.migrate_workspaces import find_duplicate_workspaces

    duplicates = find_duplicate_workspaces(ctx.db())
    if not duplicates:
        return []

    n_groups = len(duplicates)
    n_extras = sum(len(d["workspace_ids"]) - 1 for d in duplicates)

    return [Finding(
        check="workspace-duplicates",
        severity="warning",
        message=(
            f"{n_groups} workspace group{'s' if n_groups != 1 else ''} "
            f"share a git remote ({n_extras} duplicate row{'s' if n_extras != 1 else ''}) — "
            "run 'siftd migrate --merge-workspaces' to collapse"
        ),
        fix_available=True,
        fix_command="siftd migrate --merge-workspaces",
        context={"groups": n_groups, "duplicates": n_extras},
    )]


# ---------------------------------------------------------------------------
# Fresh-corpus producer (slice 1)
# ---------------------------------------------------------------------------

def _is_list_conversations_list(op) -> bool:
    """Predicate: list_conversations rendered as a list."""
    from siftd.api.conversations import list_conversations
    return op.fn is list_conversations and op.render_method == "list"


@caveat_producer(kind="fresh-corpus", applies_to=_is_list_conversations_list)
def _fresh_corpus_caveats(op, result, ctx: ProducerContext) -> list[Finding]:
    """Caveat: result is a thin slice of the corpus.

    Emitted when result < 10 items and the total corpus is also < 10.
    If result >= 10, short-circuit to avoid the DB call.
    """
    if not result:
        return []

    if len(result) >= 10:
        return []

    if not Path(ctx.db_path).exists():
        return []

    cursor = ctx.db().cursor()
    total = cursor.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]

    if total >= 10:
        return []

    return [
        Finding(
            check="fresh-corpus",
            severity="info",
            message=f"Corpus contains {total} conversation{'s' if total != 1 else ''} — results reflect a narrow slice",
            fix_available=False,
            context={"total": total},
        )
    ]


# ---------------------------------------------------------------------------
# Embeddings staleness producer (B2)
# ---------------------------------------------------------------------------

def _is_search_view_for_render(op) -> bool:
    """Predicate: the search_view Operation rendered as search.

    Embeddings staleness matters most when the user is searching. The op fn is
    ``search_view`` (engine + recipe composed); its result is a ``SearchView``.
    """
    from siftd.api.search import search_view
    return (
        op.fn is search_view
        and op.render_method == "search"
    )


@caveat_producer(kind="embeddings-stale", applies_to=_is_search_view_for_render)
def _embeddings_stale_caveats(op, result, ctx: ProducerContext) -> list[Finding]:
    """Caveat: conversations in main db not indexed in embeddings db.

    When embeddings are not available or the embeddings db is missing,
    search results may be incomplete. Alerts users to index conversations.
    """
    from siftd.embeddings.availability import embeddings_available
    if not embeddings_available():
        return []

    if not Path(ctx.db_path).exists():
        return []

    from siftd.paths import embeddings_db_path
    embed_path = embeddings_db_path()

    # Compare against conversations in main db
    conn = ctx.db()
    from siftd.storage.turns import conversation_ids_with_turns

    main_ids = conversation_ids_with_turns(conn)

    # Presence-based (indexed_state markers), not fingerprint-diff: a fingerprint pass
    # would re-query event_content on every list render (a hot path). This catches
    # unindexed *new* conversations cheaply; changed-content staleness is surfaced by
    # `siftd embed --status`. indexed_state (not chunk presence) is the "fully indexed"
    # marker — an empty conversation counts as indexed, and a v1 index reads as empty.
    if not Path(embed_path).exists():
        # Index has never been built — all conversations are unindexed
        missing = main_ids
    else:
        from siftd.api.database import open_database
        embed_conn = open_database(Path(embed_path), read_only=True)
        try:
            from siftd.storage.embeddings import get_indexed_state_ids
            indexed_ids = get_indexed_state_ids(embed_conn)
        finally:
            embed_conn.close()
        missing = main_ids - indexed_ids

    if not missing:
        return []

    n = len(missing)
    return [Finding(
        check="embeddings-stale",
        severity="warning",
        message=f"{n} conversation{'s' if n != 1 else ''} not indexed — search results may be incomplete",
        fix_available=True,
        fix_command="siftd embed",
        context={"count": n},
    )]


# ---------------------------------------------------------------------------
# Pending tags producer (B3)
# ---------------------------------------------------------------------------

@caveat_producer(kind="pending-tags", applies_to=_is_list_conversations_list)
def _pending_tags_caveats(op, result, ctx: ProducerContext) -> list[Finding]:
    """Caveat: pending tag intents not yet applied.

    Checks pending_tags table and reports count of queued tagging actions
    awaiting the next ingest.
    """
    if not Path(ctx.db_path).exists():
        return []

    if not table_exists(ctx.db(), "pending_tags"):
        return []

    count = ctx.db().execute("SELECT COUNT(*) FROM pending_tags").fetchone()[0]
    if count == 0:
        return []

    return [
        Finding(
            check="pending-tags",
            severity="info",
            message=f"{count} pending tag intent{'s' if count != 1 else ''} — run 'siftd ingest' to apply",
            fix_available=True,
            fix_command="siftd ingest",
            context={"count": count},
        )
    ]


# ---------------------------------------------------------------------------
# Ingest-status producer (B4)
# ---------------------------------------------------------------------------

@caveat_producer(kind="ingest-status", applies_to=_is_list_conversations_list)
def _ingest_status_caveats(op, result, ctx: ProducerContext) -> list[Finding]:
    """Caveats for ingest state: errors in ingested_files or stale last-ingest time.

    Two findings emitted if applicable:
    - ingest-errors: files failed ingestion (warning severity)
    - ingest-never-run: no ingest recorded (info severity)
    - ingest-stale: last ingest > 7 days ago (info severity)
    """
    if not Path(ctx.db_path).exists():
        return []

    conn = ctx.db()
    findings = []

    # Part 1: ingestion errors
    from siftd.storage.sqlite import get_ingest_errors
    errors = get_ingest_errors(conn)
    if errors:
        n = len(errors)
        findings.append(Finding(
            check="ingest-errors",
            severity="warning",
            message=f"{n} file{'s' if n != 1 else ''} failed ingestion — run 'siftd doctor' for details",
            fix_available=True,
            fix_command="siftd doctor",
            context={"count": n},
        ))

    # Part 2: stale last-ingest (>7 days or never)
    from siftd.storage.queries import fetch_last_ingest_time
    last = fetch_last_ingest_time(conn)
    if last is None:
        findings.append(Finding(
            check="ingest-never-run",
            severity="info",
            message="No ingest recorded — run 'siftd ingest' to populate the database",
            fix_available=True,
            fix_command="siftd ingest",
        ))
    else:
        from datetime import datetime

        from siftd.dateparse import to_utc
        age_days = (datetime.now(UTC) - to_utc(last)).days
        if age_days > 7:
            findings.append(Finding(
                check="ingest-stale",
                severity="info",
                message=f"Last ingest was {age_days} days ago — run 'siftd ingest' to catch up",
                fix_available=True,
                fix_command="siftd ingest",
                context={"age_days": age_days},
            ))

    return findings


# ---------------------------------------------------------------------------
# Query empty-result tips (H2)
# ---------------------------------------------------------------------------

@caveat_producer(kind="query-empty-tip", applies_to=_is_list_conversations_list)
def _query_empty_tip_caveats(op, result, ctx: ProducerContext) -> list[Finding]:
    """Hint: contextual tip when siftd query returns no conversations.

    Three cases based on what filters are active:
    - workspace filter → suggest siftd peek (live sessions in that workspace)
    - any other filter active → suggest broadening the search
    - no filters → suggest siftd ingest / siftd peek to populate the DB

    channel="text" so the tip is excluded from --json output.
    Only fires on empty result to avoid noise on non-empty runs.
    """
    if result:
        return []

    workspace = op.params.get("workspace")
    filter_keys = ["workspace", "model", "since", "before", "tool", "tag", "all_tags", "no_tag", "tool_tag", "search"]
    has_filters = any(op.params.get(k) for k in filter_keys)

    if workspace:
        msg = "Try 'siftd peek' for active sessions not yet ingested."
    elif has_filters:
        msg = "No matches for current filters. Try broadening your search or run 'siftd query' without filters."
    else:
        msg = "Run 'siftd ingest' to import recent sessions, or 'siftd peek' to check live sessions."

    return [Finding(
        check="query-empty-tip",
        severity="hint",
        channel="text",
        message=msg,
        fix_available=False,
    )]


# ---------------------------------------------------------------------------
# FTS stale producer (B5)
# ---------------------------------------------------------------------------

def _is_search_view_op(op) -> bool:
    """Predicate: the search_view Operation (any engine mode in use)."""
    from siftd.api.search import search_view
    return op.fn is search_view


@caveat_producer(kind="fts-stale", applies_to=_is_search_view_op)
def _fts_stale_caveats(op, result, ctx: ProducerContext) -> list[Finding]:
    """Caveat: FTS index out of sync with event_content.

    Missing: content blocks not yet indexed.
    Orphaned: FTS entries pointing to deleted content blocks.
    """
    if not Path(ctx.db_path).exists():
        return []

    from siftd.storage.fts import get_fts_sync_status
    status = get_fts_sync_status(ctx.db())
    missing = status["missing_count"]
    orphaned = status["orphaned_count"]

    if missing == 0 and orphaned == 0:
        return []

    parts = []
    if missing:
        parts.append(f"{missing} content block{'s' if missing != 1 else ''} not indexed")
    if orphaned:
        parts.append(f"{orphaned} orphaned FTS entr{'ies' if orphaned != 1 else 'y'}")

    return [Finding(
        check="fts-stale",
        severity="warning",
        message=f"FTS index out of sync: {', '.join(parts)} — run 'siftd db vacuum' to rebuild",
        fix_available=True,
        fix_command="siftd db vacuum",
        context={"missing_count": missing, "orphaned_count": orphaned},
    )]


# Search-mode-degraded producer (B8)
# ---------------------------------------------------------------------------

def _should_nudge_install(op) -> bool:
    """Is "install embeddings" an honest suggestion for this FTS-mode search? (I7)

    Only when the user *didn't choose* keyword search and semantic ranking is
    genuinely out of reach. ``mode`` is the resolved engine, so it can't answer
    this alone: ``requested_mode`` carries what was asked for (``"auto"`` or
    absent = the engine was resolved for the user). An installed-but-unindexed
    backend is the ``embeddings-stale`` producer's nudge (``siftd embed``), not
    this one's.
    """
    requested = op.params.get("requested_mode")
    if requested is not None and requested != "auto":
        return False
    from siftd.embeddings.availability import embeddings_available

    return not embeddings_available()


@caveat_producer(kind="search-index-incompatible", applies_to=_is_search_view_for_render)
def _search_index_incompatible_caveats(op, result, ctx: ProducerContext) -> list[Finding]:
    """Caveat: the embeddings index is unusable, so the query ran keyword-only.

    ``search_view`` degrades a hybrid query instead of failing it when the index
    is incompatible (stale schema, backend drift) and records the condition as
    ``SearchView.degraded_reason``. The remedy is not re-decided here — it comes
    from :func:`siftd.storage.embeddings.index_remedy`, the same source
    ``siftd embed --status`` and ``siftd doctor`` read (B3), so a v2 index is
    never sent to a multi-hour ``--rebuild`` when ``siftd embed`` upgrades it in
    place.
    """
    kind = getattr(result, "degraded_reason", None)
    if not kind:
        return []

    from siftd.storage.embeddings import index_remedy

    remedy = index_remedy(kind)
    return [Finding(
        check="search-index-incompatible",
        severity="warning",
        channel="both",
        message=(
            "Embeddings index is not usable by this build — search ran keyword-only "
            f"(fts). {remedy.hint}"
        ),
        fix_available=remedy.command is not None,
        fix_command=remedy.command,
        context={"kind": kind},
    )]


@caveat_producer(kind="search-mode-degraded", applies_to=_is_search_view_for_render)
def _search_mode_degraded_caveats(op, result, ctx: ProducerContext) -> list[Finding]:
    """Hint: search ran in FTS-only (keyword) mode because embeddings are unavailable.

    op.params["mode"] is set to "fts" by the CLI when embeddings are not installed
    or the embeddings index doesn't exist. The mode="fts" branch of hybrid_search
    returns SearchChunks with breakdown=None, so chunk-level fts5_mode inference
    is not reliable — the params signal is authoritative.

    Suppressed when --around is in use: search-fts5-around-turn-index carries
    the same install-embeddings nudge plus turn-position provenance, so they're
    mutually exclusive at the producer level (avoids hint-cap collision). Also
    suppressed when FTS was the user's own choice or embeddings are installed
    (I7) — see :func:`_should_nudge_install`.

    ``result`` is the ``SearchView``; ``.results`` is the post-recipe row set.
    """
    if not result.results:
        return []
    if op.params.get("mode") != "fts":
        return []
    if op.params.get("around") is not None:
        return []
    # I7: don't sell what the user declined or already owns.
    if not _should_nudge_install(op):
        return []

    return [Finding(
        check="search-mode-degraded",
        severity="hint",
        channel="both",
        message="Search running in keyword-only mode — install embeddings for semantic ranking: siftd install embed",
        fix_available=False,
    )]


@caveat_producer(kind="search-degraded-unreachable", applies_to=_is_search_view_for_render)
def _search_degraded_unreachable_caveats(op, result, ctx: ProducerContext) -> list[Finding]:
    """Caveat: a hybrid/semantic query degraded to keyword search at runtime.

    Distinct from ``search-mode-degraded`` (the "no embeddings installed → resolved
    to fts from the start" nudge): here the backend IS configured but was unreachable
    at query time (429/5xx/network), so ``search_view`` degraded THIS query and set
    ``SearchView.executed_mode == "fts"`` while the requested mode stayed
    hybrid/semantic. The two are mutually exclusive on ``op.params["mode"]``.

    Also distinct from ``search-index-incompatible``: that degrade records a
    ``degraded_reason``, and the backend may be perfectly reachable, so this
    producer yields rather than misattribute the cause.

    Owner-scoped requests receive no caveats at all (the multi-tenant guard blanks
    them), so for those the envelope ``mode`` field is the only honest channel — this
    producer serves the un-scoped local/REST paths.
    """
    if getattr(result, "executed_mode", None) != "fts":
        return []
    if op.params.get("mode") not in ("hybrid", "semantic"):
        return []
    if getattr(result, "degraded_reason", None):
        return []  # an unusable index, not an unreachable backend — see above
    return [Finding(
        check="search-degraded-unreachable",
        severity="warning",
        channel="both",
        message=(
            "Embedding backend configured but unreachable — search degraded to "
            "keyword-only (fts). Results are ranked by keyword match, not semantics."
        ),
        fix_available=False,
    )]


@caveat_producer(kind="search-fts5-around-turn-index", applies_to=_is_search_view_for_render)
def _search_fts5_around_turn_index_caveats(op, result, ctx: ProducerContext) -> list[Finding]:
    """Hint: --around turn positions derived from FTS5 match position (no embeddings).

    Only fires when --around is used in FTS5 mode — plain FTS5 search without
    --around is covered by search-mode-degraded. Emits once per result set.
    """
    if not result.results:
        return []
    if op.params.get("mode") != "fts":
        return []
    if op.params.get("around") is None:
        return []

    # The provenance is always worth stating; the install nudge only when it's
    # honest (I7 — same gate as search-mode-degraded).
    message = (
        "Turn positions for --around derived from FTS5 match position (no embeddings). "
        "In semantic mode these may differ"
    )
    message += (
        " — install embeddings for semantic ranking: siftd install embed"
        if _should_nudge_install(op)
        else "."
    )
    return [Finding(
        check="search-fts5-around-turn-index",
        severity="hint",
        channel="both",
        message=message,
        fix_available=False,
    )]


@caveat_producer(kind="search-tagging-tip", applies_to=_is_search_view_for_render)
def _search_tagging_tip_caveats(op, result, ctx: ProducerContext) -> list[Finding]:
    """Hint: tag useful search results for future retrieval.

    channel="text" so the tip is suppressed in --json output and silenceable
    via --no-hints.
    """
    if not result.results:
        return []
    first = result.results[0]
    conv_id = first.conversation_id if hasattr(first, "conversation_id") else first.get("conversation_id", "")
    if not conv_id:
        return []
    from siftd.output._id_format import short_id
    sid = short_id(conv_id)
    return [Finding(
        check="search-tagging-tip",
        severity="hint",
        channel="text",
        message=f"Tag useful results for future retrieval: siftd tag {sid} research:<topic>",
        fix_available=False,
    )]
