"""Conversation listing and detail API."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from painted import Fidelity

from siftd.api.turn_metrics import TurnMetrics, build_turn_metrics
from siftd.domain.models import SessionModelUsage, continued_link
from siftd.domain.search_types import ROLE_ASSISTANT, ROLE_USER
from siftd.domain.stats import ConversationTokenCoverage
from siftd.errors import UserInputError
from siftd.paths import db_path as default_db_path
from siftd.safecall import parse_json
from siftd.safecall import read_text as _safe_read_text
from siftd.storage.conversation_stats import (
    get_conversation_cost,
    has_conversation_stats_table,
)
from siftd.storage.economy import WHOLE_ARCHIVE_AT, fetch_conversation_economy, fetch_detail_tokens
from siftd.storage.filters import WhereBuilder
from siftd.storage.fts import fts5_first_event_in_conversation, fts5_query_error
from siftd.storage.fts import sanitize_fts5_query as sanitize_fts5_query  # re-export for the api boundary
from siftd.storage.links import get_conversation_links, get_subagent_children, subagent_parent_sql
from siftd.storage.queries import (
    fetch_agent_attributes,
    fetch_conversation_by_id_or_prefix,
    fetch_conversation_ends,
    fetch_conversation_model,
    fetch_conversation_tags,
    fetch_conversation_token_coverage,
    fetch_conversation_usage,
    fetch_harness_names,
    fetch_opening_prompt_texts,
    fetch_prompt_text_contents,
    fetch_prompts_for_conversation,
    fetch_response_content_blocks,
    fetch_responses_for_conversation,
    fetch_session_model_usage,
    fetch_tags_for_conversations,
    fetch_tool_call_counts,
    fetch_tool_call_tag_counts,
    fetch_tool_calls_for_conversation,
)
from siftd.storage.sql_helpers import (
    batched_in_query,
    fallback_session_model_sql,
    has_conversation_owners_table,
    model_usage_sql,
    owner_predicate,
    response_usage_sql,
    table_exists,
    true_input_sql,
)
from siftd.storage.sqlite import open_database
from siftd.storage.turns import PREAMBLE_RESPONSE_SQL, fold_turns

_logger = logging.getLogger(__name__)


class AnchorError(UserInputError):
    """Raised when an anchor cannot be resolved during get_conversation."""


class AnchorOutOfRange(AnchorError):
    """--at-turn N is out of range for this conversation."""

    def __init__(self, turn_count: int, requested: int | None = None) -> None:
        self.turn_count = turn_count
        self.requested = requested
        flag = f"--at-turn {requested}" if requested is not None else "--at-turn"
        super().__init__(f"{flag} is out of range (conversation has {turn_count} turns)")


class AnchorNotFound(AnchorError):
    """--around PHRASE matched nothing in this conversation."""

    def __init__(self, phrase: str) -> None:
        self.phrase = phrase
        self.hint = (
            f"Try 'siftd search \"{phrase}\"' to locate conversations containing "
            f"this phrase, or shorten the phrase."
        )
        super().__init__(f"--around {phrase!r} not found in conversation")


class AnchorPhraseInvalid(AnchorError):
    """--around PHRASE could not be parsed by FTS5."""

    def __init__(self, phrase: str) -> None:
        self.phrase = phrase
        super().__init__(f"--around {phrase!r} is not a valid FTS5 phrase")


class InvalidSearchQuery(UserInputError):
    """A listing's ``search`` is not an FTS5 expression the index accepts (a 400, not a crash)."""

    def __init__(self, query: str, reason: str) -> None:
        self.query = query
        self.reason = reason
        super().__init__(
            f"invalid search {query!r}: {reason}. The search filter is an FTS5 expression:"
            ' put words with punctuation in double quotes ("like this").'
        )


class AmbiguousPrefix(UserInputError):
    """Prefix matches multiple targets — caller must use a longer prefix or full ID.

    ``candidate_kinds`` (when supplied) is parallel to ``matched_ids`` and labels
    each candidate by target kind, used when a bare-ULID prefix collides across
    conversations and events (e.g. ``01HX… (response)`` vs ``01HX… (conversation)``).
    ``noun`` names the collided population for the summary line.
    """

    def __init__(
        self,
        prefix: str,
        matched_ids: list[str],
        total: int,
        *,
        candidate_kinds: list[str] | None = None,
        noun: str = "conversations",
    ) -> None:
        self.prefix = prefix
        self.matched_ids = matched_ids  # up to 5
        self.total = total
        self.candidate_kinds = candidate_kinds  # parallel to matched_ids, or None
        self.noun = noun
        super().__init__(f"prefix {prefix!r} matches {total} {noun}")

    def to_dict(self) -> dict[str, object]:
        """The wire body, so an agent can pick a longer prefix programmatically.

        One definition for all three emitters — `siftd id --json`, serve's
        `_dispatch`, and serve's app-level handler for the routes that resolve
        outside it. They had drifted into three copies of the same four keys
        while `candidate_kinds` and `noun`, which the CLI's *text* renderer
        already uses, reached none of them.
        """
        return {
            "error": str(self),
            "kind": "ambiguous_prefix",
            "prefix": self.prefix,
            "matched_ids": list(self.matched_ids),
            "candidate_kinds": list(self.candidate_kinds) if self.candidate_kinds else None,
            "noun": self.noun,
            "total": self.total,
        }


@dataclass
class ToolCallSummary:
    """Collapsed tool call for timeline display."""

    tool_name: str
    status: str
    count: int = 1


@dataclass
class ToolCallDetail:
    """Tool call with optional input/result for --tools mode."""

    tool_name: str
    status: str
    count: int = 1
    input: str | None = None
    result: str | None = None
    tool_call_id: str | None = None
    # Every stored call the entry stands for, in order: one id, or a collapsed
    # run's ids (``tool_call_id`` is None when ``count`` > 1). Not serialized;
    # it lets a reader find the run's element tags.
    member_ids: list[str] = field(default_factory=list)


@dataclass
class NarrativeBlock:
    """A single block in the response narrative."""

    block_type: str  # "text", "thinking", "tool_calls", "tool_result", "tool_output"
    content: str | None = None
    tool_calls: list[ToolCallDetail] = field(default_factory=list)
    event_id: str | None = None
    # The block's own event_content ULID — the target_kind='block' tag/copy
    # address. None for "tool_calls" blocks (they aggregate several tool_use
    # rows; the tool_call EVENT id is the address there) and for peek-sourced
    # narratives (no DB rows pre-ingest).
    block_id: str | None = None


@dataclass
class Turn:
    """One turn: an optional prompt and the full response narrative that followed it.

    The fold that makes turns is :func:`siftd.storage.turns.fold_turns`. A turn
    with ``preamble`` set has no prompt: it holds the responses stored before the
    first prompt (a forked sub-agent's transcript, a leading tool announcement),
    and is always the first turn. ``continued_from`` names the conversation it
    continues when the conversation has a lineage link.
    """

    PROMPT_ROLE_LABEL: ClassVar[str] = ROLE_USER
    RESPONSE_ROLE_LABEL: ClassVar[str] = ROLE_ASSISTANT

    timestamp: str | None
    prompt_text: str | None
    total_input_tokens: int
    total_output_tokens: int
    narrative: list[NarrativeBlock] = field(default_factory=list)
    _tool_call_summaries: list[ToolCallSummary] = field(
        default_factory=list, repr=False,
    )
    prompt_id: str | None = None
    response_ids: list[str] = field(default_factory=list)
    tool_call_ids: list[str] = field(default_factory=list)
    preamble: bool = False
    continued_from: str | None = None

    @property
    def response_text(self) -> str | None:
        """Concatenated text blocks (excludes thinking/tool_calls)."""
        parts = [b.content for b in self.narrative
                 if b.block_type == "text" and b.content]
        return " ".join(parts) if parts else None

    @property
    def tool_call_summaries(self) -> list[ToolCallSummary]:
        """Collapsed tool calls for this turn."""
        return self._tool_call_summaries


@dataclass
class Exchange:
    """One turn as a prompt-response pair (``prompt_text`` is None for the preamble turn)."""

    timestamp: str | None
    prompt_text: str | None
    response_text: str | None
    input_tokens: int
    output_tokens: int
    tool_calls: list[ToolCallSummary] = field(default_factory=list)


@dataclass
class LineageLink:
    """One parent edge: how a conversation relates to the one it came from.

    ``kind`` is ``subagent`` (it ran inside the parent: a spawned sub-agent) or
    what it continues: ``fork``, ``resume`` or ``branch``. ``parent_id`` is the
    stored parent's id, None when the parent was never ingested or is not
    visible to the caller (a dangling edge).
    """

    kind: str
    parent_id: str | None


@dataclass
class ConversationLineage:
    """Where a conversation came from: its parent edges and, for a sub-agent, what it was.

    ``parent_id`` is the sub-agent parent (the edge of kind ``subagent``, the id
    the listing nests by), None for a top-level conversation or an orphan.
    ``links`` holds every edge, containment first; a forked sub-agent has two.
    ``agent_type`` / ``agent_description`` come from the Claude Code sidecar
    and are None for every other harness.
    """

    parent_id: str | None = None
    agent_type: str | None = None
    agent_description: str | None = None
    links: list[LineageLink] = field(default_factory=list)


@dataclass
class ConversationTiming:
    """When a conversation ended, on which branch, and what its tool calls did.

    ``tool_calls`` counts calls per canonical tool name; ``tool_errors`` holds
    the tools with at least one failed call (status ``error``); ``tool_tags``
    counts the tool calls carrying each tag (``shell:vcs``, ...).
    """

    ended_at: str | None = None
    branch: str | None = None
    tool_calls: dict[str, int] = field(default_factory=dict)
    tool_errors: dict[str, int] = field(default_factory=dict)
    tool_tags: dict[str, int] = field(default_factory=dict)

    @property
    def error_count(self) -> int:
        """Failed tool calls in the conversation."""
        return sum(self.tool_errors.values())


@dataclass
class ConversationEconomy:
    """One conversation's tokens by class and its cost split by class, summable across rows.

    Tokens are the rollup's: ``input_tokens`` is the true total (uncached +
    cache read + cache creation). The detail counts are None when no response
    of the conversation records them (unknown, not zero): reasoning (a subset of
    output, recorded by codex_cli) and the 5-minute / 1-hour split of cache
    creation (recorded by claude_code). Dollars are None when nothing in the
    conversation was priced; the four ``cost_*`` parts add up to its cost, and
    ``cache_dividend`` is what caching saved at the same rates.
    """

    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    output_tokens: int = 0
    cache_creation_5m_tokens: int | None = None
    cache_creation_1h_tokens: int | None = None
    reasoning_tokens: int | None = None
    cost_uncached_input: float | None = None
    cost_cache_read: float | None = None
    cost_cache_write: float | None = None
    cost_output: float | None = None
    cache_dividend: float | None = None


@dataclass
class ConversationSummary:
    """Summary row for conversation listing."""

    id: str
    workspace_path: str | None
    model: str | None
    started_at: str | None
    prompt_count: int
    response_count: int
    total_tokens: int
    cost: float | None
    tags: list[str] = field(default_factory=list)
    owner: str | None = None
    # True when the conversation holds responses before its first prompt (the
    # preamble turn, see siftd.storage.turns). Only false for a summary built from
    # a wire payload that predates the field.
    has_preamble: bool = False
    # Adapter-scoped identity (e.g. "claude_code::<uuid>"). parent_external_id is
    # the parent session's, from the conversation_links edge; a legacy sub-agent
    # with no edge yet (ingested before schema v13, not re-parsed) falls back to
    # the "<root>::agent::<agentId>" spelling of its external_id.
    external_id: str | None = None
    parent_external_id: str | None = None
    # The stored parent conversation's id, resolved within this conversation's
    # harness (external_ids are only unique per harness, so nesting must group by
    # this, never by parent_external_id). None for a top-level conversation and
    # for a sub-agent whose parent is not stored (an orphan).
    parent_id: str | None = None
    # Sub-agent type (e.g. "Explore", "feature-dev:code-reviewer"), captured at
    # ingest from the Claude Code agent-<id>.meta.json sidecar (scope='analyzer'
    # 'subagent_type' attribute). None for top-level sessions and for historical
    # sub-agents whose sidecar had rotated off disk before ingest.
    agent_type: str | None = None
    token_coverage: ConversationTokenCoverage | None = None
    # The first prompt's text, collapsed and cut to a line: the listing's human
    # handle. Filled only when the caller asks (``"opening"`` in
    # ``Fidelity.visible``); None otherwise, and for a conversation with no
    # prompt text.
    opening: str | None = None
    # The harness that produced it (``harnesses.name``: "claude_code",
    # "codex_cli", ...). Filled only when the caller asks (``"harness"`` in
    # ``Fidelity.visible``); None otherwise, and for a conversation whose harness
    # row is missing.
    harness: str | None = None
    # Each filled only when the caller asks (``"lineage"`` / ``"timing"`` /
    # ``"economy"`` in ``Fidelity.visible``), None otherwise.
    lineage: ConversationLineage | None = None
    timing: ConversationTiming | None = None
    economy: ConversationEconomy | None = None

    @property
    def turn_count(self) -> int:
        """Turns: one per prompt, plus the preamble turn if there is one.

        What every "turns" column shows. ``prompt_count`` stays the count of
        prompt events, so a forked sub-agent with 21 responses and no prompts
        reads as one turn, not zero.
        """
        return self.prompt_count + (1 if self.has_preamble else 0)


@dataclass
class ConversationDetail:
    """Full conversation with timeline."""

    id: str
    workspace_path: str | None
    model: str | None
    started_at: str | None
    total_input_tokens: int
    total_output_tokens: int
    turns: list[Turn]
    tags: list[str] = field(default_factory=list)
    cost: float | None = None
    # Element-level tags keyed by event id (prompt/response/tool_call/exchange
    # targets; exchange tags land on their anchor prompt's id). Batch-fetched.
    # Each value is a list of (tag name, target_kind) pairs — the kind rides the
    # chip so a remove posts against the assignment the user actually clicked.
    event_tags: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    # Block-level tags keyed by event_content id — a separate map from
    # event_tags on purpose: block ids and event ids are distinct keyspaces,
    # and keying both through one map is exactly the one-hop mismatch that
    # produced the WS8 block-chip leak. Values are (tag name, kind) pairs
    # like event_tags; kind is always 'block' today but the pair shape keeps
    # chip-remove semantics uniform across maps.
    block_tags: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    token_coverage: ConversationTokenCoverage | None = None
    session_usage: list[SessionModelUsage] = field(default_factory=list)
    # Zero-based start and full turn count for an anchored read.
    turn_window: tuple[int, int] | None = None
    # Filled only when the caller asks (``"lineage"`` in ``Fidelity.visible``).
    lineage: ConversationLineage | None = None
    # Every turn's time, tokens, context, cost and calls, whatever the anchor or
    # window; filled only when the caller asks (``"metrics"``).
    turn_metrics: TurnMetrics | None = None

    @property
    def exchanges(self) -> list[Exchange]:
        """Backward-compat: one exchange per turn, derived from ``turns`` (so never a second count)."""
        return _turns_to_exchanges(self.turns)


def _turns_to_exchanges(turns: list[Turn]) -> list[Exchange]:
    """Convert turns to backward-compat exchanges (one per turn, the preamble turn included)."""
    return [
        Exchange(
            timestamp=t.timestamp,
            prompt_text=t.prompt_text,
            response_text=t.response_text,
            input_tokens=t.total_input_tokens,
            output_tokens=t.total_output_tokens,
            tool_calls=t.tool_call_summaries,
        )
        for t in turns
    ]


def list_conversations(
    *,
    fidelity: Fidelity,
    db_path: Path | None = None,
    workspace: str | None = None,
    workspace_id: str | None = None,
    model: str | None = None,
    since: str | None = None,
    before: str | None = None,
    search: str | None = None,
    tool: str | None = None,
    tag: str | list[str] | None = None,
    all_tags: list[str] | None = None,
    no_tag: list[str] | None = None,
    tag_kind: list[str] | None = None,
    tool_tag: str | None = None,
    n: int = 10,
    oldest: bool = False,
    owner: str | None = None,
    group_subagents: bool = False,
) -> list[ConversationSummary]:
    """List conversations with optional filtering.

    Args:
        fidelity: Cross-stage rendering contract carried through to the
            renderer, which emits the cost column at ``depth >= 3``. Cost
            itself is no longer recomputed here: the fast path reads the
            precomputed ``conversation_stats.cost`` (the rollup's single
            canonical definition), and the no-stats fallback emits NULL cost
            rather than re-deriving it (see ``_list_conversations_impl``).
        db_path: Path to database. Uses default if not specified.
        workspace: Filter by workspace path substring.
        workspace_id: Filter by exact workspace ULID (workspaces.id); distinct
            from ``workspace`` path/remote substring.
        model: Filter by model name substring.
        since: Filter conversations started after this date (ISO format).
        before: Filter conversations started before this date.
        search: FTS5 full-text search query.
        tool: Filter by canonical tool name (e.g., 'shell.execute').
        tag: OR filter — conversations with any of these tags. Also accepts
            a single string for backward compat.
        all_tags: AND filter — conversations with all of these tags.
        no_tag: NOT filter — exclude conversations with any of these tags.
        tag_kind: Scope tag/all_tags/no_tag matching to specific target_kinds
            (e.g., ['conversation'], ['response', 'tool_call']). Defaults to
            all conversation-bearing kinds when None.
        tool_tag: Filter by tool call tag (e.g., 'shell:test').
        n: Maximum results to return (0 = unlimited).
        oldest: Sort by oldest first instead of newest.
        owner: Filter to conversations owned by this user_id.
        group_subagents: Page by root session — ``n`` then counts only
            top-level sessions, and every sub-agent of a paged root is pulled
            in (owner-scoped) regardless of the limit, so the renderer can nest
            them. Sub-agents are those ``storage.links.subagent_parent_sql``
            names; one whose parent is not visible to ``owner`` is a top-level
            entry. Off by default (flat listing).

    Returns:
        List of ConversationSummary objects.

    Raises:
        FileNotFoundError: If database does not exist.
    """
    db = db_path or default_db_path()

    if not db.exists():
        raise FileNotFoundError(f"Database not found: {db}")

    conn = open_database(db, read_only=True)
    try:
        return _list_conversations_impl(conn, workspace, model, since, before, search, tool, tag, all_tags, no_tag, tool_tag, n, oldest, fidelity, owner, tag_kind, workspace_id, group_subagents)
    finally:
        conn.close()


def _list_conversations_impl(
    conn,
    workspace: str | None,
    model: str | None,
    since: str | None,
    before: str | None,
    search: str | None,
    tool: str | None,
    tag: str | list[str] | None,
    all_tags: list[str] | None,
    no_tag: list[str] | None,
    tool_tag: str | None,
    n: int,
    oldest: bool,
    fidelity: Fidelity,
    owner: str | None = None,
    tag_kind: list[str] | None = None,
    workspace_id: str | None = None,
    group_subagents: bool = False,
) -> list[ConversationSummary]:
    """Implementation of list_conversations with connection already open."""
    # Build WHERE clauses
    wb = WhereBuilder()
    wb.workspace(workspace)
    wb.workspace_id(workspace_id)
    session_usage = table_exists(conn, "conversation_model_usage")
    wb.model(model, include_session_usage=session_usage)
    wb.since(since)
    wb.before(before)
    if owner and not has_conversation_owners_table(conn):
        return []
    wb.owner(owner)

    if search:
        if (reason := fts5_query_error(conn, search)) is not None:
            raise InvalidSearchQuery(search, reason)
        wb.add(
            "c.id IN (SELECT conversation_id FROM content_fts WHERE content_fts MATCH ?)",
            search,
        )

    wb.tool(tool)

    # Normalize tag: accept str (single) or list (OR filter)
    effective_tags = [tag] if isinstance(tag, str) else list(tag or [])

    wb.tags_any(effective_tags or None, kinds=tag_kind)
    wb.tags_all(all_tags, kinds=tag_kind)
    wb.tags_none(no_tag, kinds=tag_kind)

    wb.tool_tag(tool_tag)

    if group_subagents:
        # Page by ROOT session: a sub-agent is excluded here when its parent is
        # visible to this owner, so the n-limit counts top-level sessions only.
        # Its sub-agents are pulled in below, so a parent and its children travel
        # together. A sub-agent whose parent is not visible (never ingested,
        # deleted, outside a slice, or owned by someone else) has nothing on this
        # page to nest under, so it is a top-level entry: an excluded child with
        # no parent on the page would vanish from the listing.
        parent_visible = owner_predicate("p.id") if owner else "1 = 1"
        wb.add(
            "NOT EXISTS (SELECT 1 FROM conversations p"
            " WHERE p.harness_id = c.harness_id"
            f" AND p.external_id = {subagent_parent_sql('c')}"
            f" AND {parent_visible})",
            *((owner,) if owner else ()),
        )

    where = wb.where_sql()
    params = wb.params
    order = "ASC" if oldest else "DESC"
    limit_clause = f"LIMIT {n}" if n > 0 else ""

    # Phase 1: Identify the target conversations quickly.
    # WhereBuilder tracks which JOINs its filters actually need, so we only
    # join responses/models when a filter (e.g. --model) requires them.
    phase1_joins = wb.joins_sql()
    id_sql = f"""
        SELECT c.id
        FROM conversations c
        {phase1_joins}
        {where}
        ORDER BY c.started_at {order}
        {limit_clause}
    """
    id_rows = conn.execute(id_sql, params).fetchall()
    conv_ids = [row["id"] for row in id_rows]

    if not conv_ids:
        return []

    if "ids" in fidelity.visible:
        return [
            ConversationSummary(
                id=cid, workspace_path=None, model=None, started_at=None,
                prompt_count=0, response_count=0, total_tokens=0, cost=None,
            )
            for cid in conv_ids
        ]

    if group_subagents:
        # Pull every descendant of the paged roots (owner-scoped, no n-limit) so
        # the renderer can nest them — they were excluded from the count above.
        # Walk generation by generation: a grandchild's parent is a child, not a
        # root. ``seen`` stops a malformed edge cycle from looping.
        seen = set(conv_ids)
        frontier = list(conv_ids)
        while frontier:
            found = get_subagent_children(conn, frontier, owner=owner)
            frontier = [cid for cid in found if cid not in seen]
            seen.update(frontier)
            conv_ids.extend(frontier)

    placeholders = ",".join("?" * len(conv_ids))
    has_preamble = _has_preamble_sql(len(conv_ids))
    use_stats = has_conversation_stats_table(conn)

    live_tokens = _LIVE_TOKENS_SQL
    live_model = """(SELECT m2.name FROM events e2 JOIN event_response er2 ON er2.event_id = e2.id
                     LEFT JOIN models m2 ON m2.id = er2.model_id
                     WHERE e2.kind = 'response' AND e2.conversation_id = c.id
                     GROUP BY m2.name ORDER BY COUNT(*) DESC, (m2.name IS NULL), m2.name LIMIT 1)"""
    if session_usage:
        live_tokens = f"""CASE WHEN EXISTS (SELECT 1 FROM conversation_model_usage s WHERE s.conversation_id = c.id)
            THEN (SELECT COALESCE(SUM(input_tokens), 0) + COALESCE(SUM(output_tokens), 0)
                  FROM ({model_usage_sql('= c.id')})) ELSE {_LIVE_TOKENS_SQL} END"""
        live_model = f"COALESCE({live_model}, {fallback_session_model_sql('c.id')})"
    if use_stats:
        # Fast path: read precomputed stats from conversation_stats table.
        # COALESCEs to live subqueries for any rows missing from the stats
        # table (e.g. conversations inserted since the last ingest rebuild).
        rows = conn.execute(
            f"""SELECT c.id AS conversation_id, w.path AS workspace,
                    c.started_at, c.external_id AS external_id,
                    COALESCE(cs.prompt_count,
                        (SELECT COUNT(*) FROM events WHERE kind = 'prompt' AND conversation_id = c.id)
                    ) AS prompts,
                    COALESCE(cs.response_count,
                        (SELECT COUNT(*) FROM events WHERE kind = 'response' AND conversation_id = c.id)
                    ) AS responses,
                    {has_preamble} AS has_preamble,
                    COALESCE(cs.total_tokens, {live_tokens}) AS tokens,
                    COALESCE(cs.model_name, {live_model}) AS model,
                    cs.cost
                FROM conversations c
                LEFT JOIN workspaces w ON w.id = c.workspace_id
                LEFT JOIN conversation_stats cs ON cs.conversation_id = c.id
                WHERE c.id IN ({placeholders})
                ORDER BY c.started_at {order}""",
            conv_ids,
        ).fetchall()
    else:
        # Fallback: compute from source tables when the materialized derived
        # tier is absent — a sliced / never-ingested DB that hasn't built
        # conversation_stats (and therefore has no usage_by_conv_model either,
        # since both are ensured together at write-open).  Cost is the rollup's
        # single canonical definition, so it is NOT re-derived here: with no
        # materialized tier, cost is NULL (unknown), never a divergently-priced
        # number.  (The retired fallback used coalesce_pricing=True with a plain
        # provider join and no harness-source fallback, which mispriced the ~21%
        # of responses with a NULL provider_id and emitted 0.0 where the
        # canonical path emits NULL.)
        rows = conn.execute(
            f"""SELECT c.id AS conversation_id, w.path AS workspace,
                    {live_model} AS model,
                    c.started_at, c.external_id AS external_id,
                    (SELECT COUNT(*) FROM events WHERE kind = 'prompt' AND conversation_id = c.id) AS prompts,
                    (SELECT COUNT(*) FROM events WHERE kind = 'response' AND conversation_id = c.id) AS responses,
                    {has_preamble} AS has_preamble,
                    {live_tokens} AS tokens,
                    NULL AS cost
                FROM conversations c
                LEFT JOIN workspaces w ON w.id = c.workspace_id
                WHERE c.id IN ({placeholders})
                ORDER BY c.started_at {order}""",
            conv_ids,
        ).fetchall()

    with_coverage = "no_token_coverage" not in fidelity.visible
    coverage_by_conv = fetch_conversation_token_coverage(conn, conv_ids) if with_coverage else {}
    # Bulk-fetch tags, owners, and sub-agent types
    tags_by_conv = fetch_tags_for_conversations(conn, conv_ids)
    owner_by_conv = _fetch_owners_for_conversations(conn, conv_ids)
    agent_by_conv = fetch_agent_attributes(conn, conv_ids)
    parents_by_conv = _fetch_subagent_parents(conn, conv_ids, owner=owner)
    asked = fidelity.visible
    opening_by_conv = _fetch_openings(conn, conv_ids) if "opening" in asked else {}
    harness_by_conv = fetch_harness_names(conn, conv_ids) if "harness" in asked else {}
    lineage_by_conv = (
        _fetch_lineage(conn, conv_ids, parents_by_conv, agent_by_conv, owner=owner)
        if "lineage" in asked else {}
    )
    timing_by_conv = _fetch_timing(conn, conv_ids) if "timing" in asked else {}
    economy_by_conv = _fetch_economy(conn, conv_ids) if "economy" in asked else {}

    summaries: list[ConversationSummary] = []
    for row in rows:
        ext = row["external_id"]
        parent_ext, parent_id = parents_by_conv.get(row["conversation_id"], (None, None))
        summaries.append(
            ConversationSummary(
                id=row["conversation_id"],
                workspace_path=row["workspace"],
                model=row["model"],
                started_at=row["started_at"],
                prompt_count=row["prompts"],
                response_count=row["responses"],
                has_preamble=bool(row["has_preamble"]),
                total_tokens=row["tokens"],
                cost=row["cost"],
                token_coverage=(
                    coverage_by_conv.get(row["conversation_id"], ConversationTokenCoverage()) if with_coverage else None
                ),
                tags=tags_by_conv.get(row["conversation_id"], []),
                owner=owner_by_conv.get(row["conversation_id"]),
                external_id=ext,
                parent_external_id=parent_ext,
                parent_id=parent_id,
                agent_type=agent_by_conv.get(row["conversation_id"], (None, None))[0],
                opening=opening_by_conv.get(row["conversation_id"]),
                harness=harness_by_conv.get(row["conversation_id"]),
                lineage=lineage_by_conv.get(row["conversation_id"]),
                timing=timing_by_conv.get(row["conversation_id"]),
                economy=economy_by_conv.get(row["conversation_id"]),
            )
        )
    return summaries


# How much of the first prompt text block is read to find the person's words: the
# workflow harness's relay preamble alone is ~420 characters, and a window that
# ends inside a wrapper yields nothing rather than wrapper text.
OPENING_WINDOW = 4000
OPENING_CHARS = 240


def _fetch_openings(conn: sqlite3.Connection, conversation_ids: list[str]) -> dict[str, str]:
    """Each conversation's opening: the person's first words, cut to a line.

    The harness's wrapping is taken off before the cut (``siftd.api.opening``),
    so a long preamble cannot fill it. A conversation whose first prompt text is
    only wrapping is absent, as is one with no prompt text.
    """
    from siftd.api.opening import cut_line, person_opening

    windows = fetch_opening_prompt_texts(conn, conversation_ids, max_chars=None, read_chars=OPENING_WINDOW)
    openings: dict[str, str] = {}
    for cid, window in windows.items():
        if text := person_opening(window):
            openings[cid] = cut_line(text, OPENING_CHARS)
    return openings


def _fetch_lineage(
    conn: sqlite3.Connection,
    conversation_ids: list[str],
    parents_by_conv: dict[str, tuple[str | None, str | None]],
    agent_by_conv: dict[str, tuple[str | None, str | None]],
    *,
    owner: str | None,
) -> dict[str, ConversationLineage]:
    """Every conversation's lineage: its edges (owner-scoped parents) and its agent attributes."""
    links_by_conv = get_conversation_links(conn, conversation_ids, owner=owner)
    out: dict[str, ConversationLineage] = {}
    for cid in conversation_ids:
        parent_ext, parent_id = parents_by_conv.get(cid, (None, None))
        links = [LineageLink(e.kind, e.parent_id) for e in links_by_conv.get(cid, [])]
        if not links and parent_ext:
            # A legacy sub-agent with no stored edge: subagent_parent_sql reads
            # its parent from the "<root>::agent::<id>" spelling.
            links = [LineageLink("subagent", parent_id)]
        agent_type, description = agent_by_conv.get(cid, (None, None))
        out[cid] = ConversationLineage(
            parent_id=parent_id, agent_type=agent_type, agent_description=description, links=links,
        )
    return out


def _fetch_timing(conn: sqlite3.Connection, conversation_ids: list[str]) -> dict[str, ConversationTiming]:
    """Every conversation's end, branch, tool-call counts and tool-call tag counts."""
    ends = fetch_conversation_ends(conn, conversation_ids)
    tools = fetch_tool_call_counts(conn, conversation_ids)
    tags = fetch_tool_call_tag_counts(conn, conversation_ids)
    out: dict[str, ConversationTiming] = {}
    for cid in conversation_ids:
        ended_at, branch = ends.get(cid, (None, None))
        counts = tools.get(cid, {})
        out[cid] = ConversationTiming(
            ended_at=ended_at,
            branch=branch,
            tool_calls={name: calls for name, (calls, _) in sorted(counts.items(), key=lambda kv: (-kv[1][0], kv[0]))},
            tool_errors={name: errors for name, (_, errors) in sorted(counts.items()) if errors},
            tool_tags=dict(sorted(tags.get(cid, {}).items(), key=lambda kv: (-kv[1], kv[0]))),
        )
    return out


_DOLLAR_PLACES = 6


def _dollars(value: float | None) -> float | None:
    return None if value is None else round(value, _DOLLAR_PLACES)


def _fetch_economy(conn: sqlite3.Connection, conversation_ids: list[str]) -> dict[str, ConversationEconomy]:
    """Every conversation's tokens by class, cost by class and cache dividend (see ConversationEconomy)."""
    usage = fetch_conversation_economy(conn, conversation_ids)
    details = fetch_detail_tokens(conn, conversation_ids)
    out: dict[str, ConversationEconomy] = {}
    for cid in conversation_ids:
        row = usage.get(cid)
        detail = details.get(cid, {})
        economy = ConversationEconomy(
            cache_creation_5m_tokens=detail.get("cache_creation_5m"),
            cache_creation_1h_tokens=detail.get("cache_creation_1h"),
            reasoning_tokens=detail.get("reasoning"),
        )
        if row is not None:
            economy.input_tokens = row["input_tokens"]
            economy.cache_read_tokens = row["cache_read_tokens"]
            economy.cache_creation_tokens = row["cache_creation_tokens"]
            economy.output_tokens = row["output_tokens"]
            economy.cost_uncached_input = _dollars(row["cost_uncached_input"])
            economy.cost_cache_read = _dollars(row["cost_cache_read"])
            economy.cost_cache_write = _dollars(row["cost_cache_write"])
            economy.cost_output = _dollars(row["cost_output"])
            economy.cache_dividend = _dollars(row["cache_dividend"])
        out[cid] = economy
    return out


# SQL for "conversation c has a preamble turn": a response stored with no parent
# prompt. It is the SQL form of the rule in siftd.storage.turns.fold_turns (the
# only thing that makes a turn without a prompt), kept beside the listing that
# adds it to prompt_count.
# A conversation's tokens from its events, for rows the rollup hasn't reached (no
# conversation_stats row yet, or no derived tier at all): the true total, cache
# included, by the rollup's own definition, so a row reads the same before and
# after the next rebuild.
_LIVE_TOKENS_SQL = (
    f"(SELECT COALESCE(SUM({true_input_sql('r')}), 0) + COALESCE(SUM(r.output_tokens), 0)"
    f" FROM ({response_usage_sql('e.conversation_id = c.id')}) r)"
)

_HAS_PREAMBLE_SQL = f"EXISTS (SELECT 1 FROM events WHERE {PREAMBLE_RESPONSE_SQL} AND conversation_id = c.id)"
# The same predicate for a whole-archive ask: the parentless responses read once
# as a set (the index on parent_id is usable here, and the `+` above is what turns
# it off for the per-row form). At a handful of rows the set costs more than the probes.
_HAS_PREAMBLE_SET_SQL = (
    "c.id IN (SELECT conversation_id FROM events WHERE parent_id IS NULL AND kind = 'response')"
)


def _has_preamble_sql(row_count: int) -> str:
    return _HAS_PREAMBLE_SET_SQL if row_count >= WHOLE_ARCHIVE_AT else _HAS_PREAMBLE_SQL

def _fetch_subagent_parents(
    conn, conversation_ids: list[str], *, owner: str | None = None,
) -> dict[str, tuple[str | None, str | None]]:
    """Map conversation_id -> (parent external_id, stored parent's id) for sub-agents.

    Top-level conversations are absent. The parent id is resolved within the
    child's own harness and is None when the parent is not stored, or not
    visible to ``owner``: another user's conversation id is never listed.
    """
    parent_visible = f" AND {owner_predicate('p.id')}" if owner else ""
    rows = batched_in_query(
        conn,
        f"SELECT c.id, {subagent_parent_sql('c')} AS parent_ext,"
        " (SELECT p.id FROM conversations p"
        "   WHERE p.harness_id = c.harness_id"
        f"   AND p.external_id = {subagent_parent_sql('c')}{parent_visible}) AS parent_id"
        " FROM conversations c WHERE c.id IN ({placeholders})",
        conversation_ids,
        prefix_params=(owner,) if owner else (),
    )
    return {r["id"]: (r["parent_ext"], r["parent_id"]) for r in rows if r["parent_ext"]}


def _fetch_owners_for_conversations(
    conn,
    conversation_ids: list[str],
) -> dict[str, str]:
    """Bulk fetch owners for multiple conversations.

    Returns dict mapping conversation_id to user_id.
    Returns empty dict if the conversation_owners table doesn't exist
    (e.g. hand-built DBs, pre-migration schemas).
    """
    if not conversation_ids:
        return {}

    # Table may not exist on DBs created outside open_database()
    if not has_conversation_owners_table(conn):
        return {}

    rows = batched_in_query(
        conn,
        "SELECT conversation_id, user_id "
        "FROM conversation_owners "
        "WHERE conversation_id IN ({placeholders})",
        conversation_ids,
    )
    return {row["conversation_id"]: row["user_id"] for row in rows}


def _extract_text(raw: str) -> str:
    """Extract plain text from a content block (may be JSON-wrapped)."""
    obj = parse_json(raw)
    if isinstance(obj, dict) and "text" in obj:
        return obj["text"]
    return raw


def _resolve_anchor(
    turns: list,
    anchor: str,
    anchor_value: int | str | None,
    conn,
    conv_id: str,
) -> int:
    """Map an anchor spec to a turn index.

    Raises:
        AnchorOutOfRange: For 'at_turn' when N >= len(turns).
        AnchorNotFound: For 'around' when phrase has no match.
        AnchorPhraseInvalid: For 'around' when phrase fails FTS5 parsing.
    """
    if anchor == "from_start":
        return 0
    if anchor == "from_end":
        return max(0, len(turns) - 1)
    if anchor == "at_turn":
        n = int(anchor_value)  # type: ignore[arg-type]
        if n < 0 or n >= len(turns):
            raise AnchorOutOfRange(len(turns), requested=n)
        return n
    if anchor == "around":
        phrase = str(anchor_value)
        try:
            event_id = fts5_first_event_in_conversation(conn, phrase, conversation_id=conv_id)
        except sqlite3.OperationalError as e:
            raise AnchorPhraseInvalid(phrase) from e
        if event_id is None:
            raise AnchorNotFound(phrase)
        # Map event_id to turn index via Turn.prompt_id / Turn.response_ids.
        for idx, turn in enumerate(turns):
            if turn.prompt_id == event_id:
                return idx
            if event_id in turn.response_ids:
                return idx
            if event_id in turn.tool_call_ids:
                return idx
        # Event found in FTS but not in any turn (e.g. orphaned event).
        raise AnchorNotFound(phrase)
    raise ValueError(f"unknown anchor: {anchor!r}")


def get_conversation(
    id: str,
    *,
    fidelity: Fidelity,
    db_path: Path | None = None,
    tool_filter: str | None = None,
    owner: str | None = None,
    anchor: str | None = None,
    anchor_value: int | str | None = None,
    window_start: int | None = None,
    window_end: int | None = None,
    search_event_id: str | None = None,
    record_open: bool = True,
    viewer: str | None = None,
) -> ConversationDetail | None:
    """Get full conversation detail by ID.

    Supports prefix matching on conversation ID.

    Args:
        id: Full or prefix of conversation ULID.
        fidelity: Cross-stage rendering contract. ``fidelity.shows("thinking")``
            decides whether thinking blocks appear in turns;
            ``fidelity.shows("tools")`` decides whether tool inputs/results
            are fetched and inlined.
        db_path: Path to database. Uses default if not specified.
        tool_filter: Filter tool calls — 'errors' for failed only,
            or a tool name prefix (e.g. 'shell', 'file.read').
        anchor: Anchor axis — one of 'from_start', 'from_end', 'at_turn',
            'around'. None means no anchor (whole conversation returned).
        anchor_value: Value for the anchor: int for 'at_turn', str for
            'around'. Ignored for 'from_start' and 'from_end'.
        window_start: Turn offset from anchor (inclusive). None = anchor only.
        window_end: Turn offset from anchor (inclusive). None = anchor only.
        search_event_id: When this open followed a specific search result click,
            the originating search_events.id — precise 'web-click' open-signal
            linkage. Omitted (the CLI path) falls back to the session/window
            heuristic (see docs/dev/search-log-design-2026-07-07.md). Best-effort;
            never affects the return value.
        viewer: Whose searches the open is bound to; defaults to ``owner``.
            ``owner`` filters what may be read, ``viewer`` is who is reading:
            a server passes the caller's own identity, so a caller who may
            read beyond their own conversations never binds an open to another
            owner's search.

    Returns:
        ConversationDetail with timeline, or None if not found.

    Raises:
        FileNotFoundError: If database does not exist.
        AmbiguousPrefix: If ``id`` is a prefix matching more than one conversation.
            Programmatic callers should catch this; CLI callers print the matched IDs
            and exit 2.
        AnchorOutOfRange: If ``anchor='at_turn'`` and N >= turn count.
        AnchorNotFound: If ``anchor='around'`` and phrase has no match.
        AnchorPhraseInvalid: If ``anchor='around'`` phrase cannot be parsed by FTS5.
    """
    include_thinking = fidelity.shows("thinking")
    include_tool_content = fidelity.shows("tools")
    db = db_path or default_db_path()

    if not db.exists():
        raise FileNotFoundError(f"Database not found: {db}")

    conn = open_database(db, read_only=True)
    try:
        # Resolve prefix → full ID; raises AmbiguousPrefix if multiple matches.
        # Owner filter is applied inside resolve_entity_id, making the explicit
        # owner check that was here redundant.
        conv_id = resolve_entity_id(conn, "conversation", id, owner=owner)
        if not conv_id:
            return None

        if record_open:
            _capture_open(
                conv_id, db=db, owner=owner if viewer is None else viewer, search_event_id=search_event_id,
            )

        # Fetch metadata (workspace, started_at) by the now-resolved full ID.
        # conv_id was just resolved, so this is an exact match; None means a
        # concurrent delete, which we treat as not found.
        conv = fetch_conversation_by_id_or_prefix(conn, conv_id)
        if not conv:
            return None

        # Model (most frequent) and token totals
        model_name = fetch_conversation_model(conn, conv_id)
        session_usage = fetch_session_model_usage(conn, conv_id)
        total_input, total_output, coverage = fetch_conversation_usage(conn, conv_id, session_usage=session_usage)

        # Fetch prompts and their text content (bulk)
        prompts = fetch_prompts_for_conversation(conn, conv_id)
        prompt_ids = [p["id"] for p in prompts]
        all_prompt_blocks = fetch_prompt_text_contents(conn, prompt_ids)
        prompt_texts: dict[str, str] = {}
        for pid in prompt_ids:
            blocks = all_prompt_blocks.get(pid, [])
            parts = [_extract_text(b["content"]) for b in blocks]
            prompt_texts[pid] = " ".join(parts).strip()

        # Fetch responses
        responses = fetch_responses_for_conversation(conn, conv_id)
        response_ids = [r["id"] for r in responses]

        # Always fetch text blocks for narrative; gate extra block kinds by fidelity.
        block_types: list[str] = ["text", "tool_use"]
        if include_thinking:
            block_types.append("thinking")
        if include_tool_content:
            block_types.extend(["tool_result", "tool_output"])
        all_content_blocks = fetch_response_content_blocks(
            conn, response_ids, tuple(block_types),
        )

        # Fetch tool calls grouped by response
        tool_calls = fetch_tool_calls_for_conversation(
            conn, conv_id, include_content=include_tool_content,
        )
        tc_by_response: dict[str, list] = {}
        for tc in tool_calls:
            tc_by_response.setdefault(tc["response_id"], []).append(tc)

        # One fold decides which events make up each turn (preamble turn first,
        # then one per prompt); this loop only dresses the spans in text.
        response_by_id = {r["id"]: r for r in responses}
        spans = fold_turns(
            prompt_ids,
            [(r["id"], r["prompt_id"]) for r in responses],
            [(tc["tool_call_id"], tc["response_id"]) for tc in tool_calls],
        )
        prompt_by_id = {p["id"]: p for p in prompts}

        turns = []
        for span in spans:
            turn_responses = [response_by_id[rid] for rid in span.response_ids]
            preamble = span.prompt_id is None
            if span.prompt_id is None:
                # A preamble turn has no prompt text and is stamped by its first response.
                prompt_text = None
                stamp = turn_responses[0]["timestamp"] if turn_responses else None
            else:
                prompt_text = prompt_texts.get(span.prompt_id, "") or None
                stamp = prompt_by_id[span.prompt_id]["timestamp"]
            if not turn_responses:
                # Prompt with no response yet
                turns.append(
                    Turn(
                        timestamp=stamp,
                        prompt_text=prompt_text,
                        total_input_tokens=0,
                        total_output_tokens=0,
                        prompt_id=span.prompt_id,
                        preamble=preamble,
                    )
                )
                continue

            narrative = _build_narrative(
                turn_responses,
                all_content_blocks,
                tc_by_response,
                include_thinking=include_thinking,
                include_tool_content=include_tool_content,
                tool_filter=tool_filter,
            )

            # Tool call summaries come from DB data (independent of narrative),
            # grouped per response as the narrative reads them.
            span_calls = set(span.tool_call_ids)
            all_tcs = [
                tc
                for r in turn_responses
                for tc in tc_by_response.get(r["id"], [])
                if tc["tool_call_id"] in span_calls
            ]

            turns.append(
                Turn(
                    timestamp=stamp,
                    prompt_text=prompt_text,
                    total_input_tokens=sum(r["input_tokens"] or 0 for r in turn_responses),
                    total_output_tokens=sum(r["output_tokens"] or 0 for r in turn_responses),
                    narrative=narrative,
                    _tool_call_summaries=_collapse_tool_call_rows(all_tcs),
                    prompt_id=span.prompt_id,
                    response_ids=list(span.response_ids),
                    tool_call_ids=[tc["tool_call_id"] for tc in all_tcs],
                    preamble=preamble,
                    continued_from=_continued_from(conn, conv_id, owner=owner) if preamble else None,
                )
            )

        # Tags + cost render in list/detail at depth >= 3. Cost is the rollup's
        # canonical precomputed value (None when no priced usage), never faked.
        tags = fetch_conversation_tags(conn, conv_id) if fidelity.depth >= 3 else []
        # Element tags always fetched (one batched query, no N+1) so transcript
        # chips appear at any depth. Block tags ride the same rule via their
        # own map (separate keyspace — see ConversationDetail.block_tags).
        event_tags = _fetch_conversation_event_tags(conn, conv_id)
        block_tags = _fetch_conversation_block_tags(conn, conv_id)
        cost = (
            get_conversation_cost(conn, conv_id)
            if fidelity.depth >= 3 and has_conversation_stats_table(conn)
            else None
        )

        turn_metrics = None
        if "metrics" in fidelity.visible:
            turn_metrics = build_turn_metrics(
                conn, conv_id, spans,
                prompt_stamps={p["id"]: p["timestamp"] for p in prompts},
                call_status={tc["tool_call_id"]: tc["status"] for tc in tool_calls},
                event_tags=event_tags,
                session_billed=bool(session_usage),
            )

        # Anchor + window resolution (fetch-layer concern per fidelity-as-contract).
        # All turns are fetched above; we slice here to return only the requested window.
        turn_window = None
        if anchor is not None:
            anchor_idx = _resolve_anchor(turns, anchor, anchor_value, conn, conv_id)
            start = anchor_idx + (window_start or 0)
            end = anchor_idx + (window_end or 0)
            start = min(len(turns), max(0, start))
            end = max(-1, min(len(turns) - 1, end))
            turn_window = (start, len(turns))
            turns = turns[start : end + 1]

        lineage = None
        if "lineage" in fidelity.visible:
            lineage = _fetch_lineage(
                conn, [conv_id],
                _fetch_subagent_parents(conn, [conv_id], owner=owner),
                fetch_agent_attributes(conn, [conv_id]),
                owner=owner,
            )[conv_id]

        return ConversationDetail(
            id=conv_id,
            workspace_path=conv["workspace"],
            model=model_name,
            started_at=conv["started_at"],
            token_coverage=coverage,
            session_usage=session_usage,
            total_input_tokens=total_input,
            total_output_tokens=total_output,
            turns=turns,
            tags=tags,
            cost=cost,
            event_tags=event_tags,
            block_tags=block_tags,
            turn_window=turn_window,
            lineage=lineage,
            turn_metrics=turn_metrics,
        )
    finally:
        conn.close()


def _continued_from(conn: sqlite3.Connection, conversation_id: str, *, owner: str | None = None) -> str | None:
    """What the conversation continues, spelled for a header, or None with no lineage link.

    The relation that says what it continues (fork, resume, branch) wins over
    the one that says where it ran (subagent), so a forked sub-agent reads as
    a fork of its parent's transcript. A parent that is stored is named by its
    short id; one that was never ingested by the id the source gave it. Under
    ``owner`` a parent the owner cannot read is one that was never ingested:
    named by the source's id, which the child's own link carries, never by
    another owner's stored id.
    """
    links = get_conversation_links(conn, [conversation_id], owner=owner).get(conversation_id, [])
    link = continued_link(links)
    if link is None:
        return None
    parent = link.parent_id[:12] if link.parent_id else link.parent_external_id
    return f"{parent} ({link.kind})"


def _capture_open(
    conversation_id: str,
    *,
    db: Path,
    owner: str | None,
    search_event_id: str | None,
) -> None:
    """Best-effort opened-signal capture (S3): binds this detail-view open back
    to the search that surfaced it. Never raises and never slows the read —
    see docs/dev/search-log-design-2026-07-07.md, 'Opened signal'.

    ``search_event_id`` given → precise 'web-click' linkage (rank looked up
    from that search's own result_ids). Omitted → the CLI heuristic: bind to
    the most recent search sharing this invocation's session (or, absent a
    session, within the 30-minute window) that had ``conversation_id`` in its
    result_ids — the load-bearing safety against spurious labels.
    """
    try:
        from siftd.config import get_search_log_enabled

        if not get_search_log_enabled():
            return

        from siftd.api._search_log_capture import resolve_session_id
        from siftd.storage.search_log import find_open_link, has_search_log_table
        from siftd.storage.sqlite import open_database

        # Reads first, on a read-only connection. The write connection is what
        # costs: a write-open runs migration checks, pragmas and the pricing
        # bootstrap (~320 statements on every `siftd show`), and the common case
        # here is "nothing to record" - no search-log table, or no prior search
        # that surfaced this conversation. Paying that to discover there is
        # nothing to write made the opened-signal instrumentation a tax on the
        # read path it is supposed to observe (audit finding: show opened 341
        # statements, 17 of them the actual read).
        # resolve inside this read-only scope, then write after it closes: the
        # capture must not hold a read connection open across the write, which
        # matters on a non-WAL database (and keeps the two phases disjoint even
        # though WAL would tolerate the overlap).
        pending: tuple[str, int | None, str] | None = None
        conn = open_database(db, read_only=True)
        try:
            if not has_search_log_table(conn):
                return
            if search_event_id is not None:
                if owner is None:
                    # No ownership regime: the caller carries no authenticated
                    # identity (CLI, or serve with auth disabled — single-user
                    # by definition, so every search_events row was written by
                    # the same human even when the web UI's ADVISORY owner
                    # facet stamped a non-'' owner on the capture; an owner
                    # predicate here would orphan those opens). Look up by id
                    # alone and gate on result-membership instead: the open
                    # only records against a search that actually surfaced
                    # this conversation. Cross-owner injection is impossible
                    # in this regime — there is no other owner to injure.
                    # (An authenticated caller never lands here: serve keys
                    # opens on the caller's own identity, never on an owner
                    # filter that a reader of all leaves unset.)
                    row = conn.execute(
                        "SELECT result_ids FROM search_events WHERE id = ?",
                        (search_event_id,),
                    ).fetchone()
                    if row is None:
                        return
                    ids = json.loads(row["result_ids"])
                    if conversation_id not in ids:
                        return
                    rank = ids.index(conversation_id) + 1
                else:
                    # Authenticated multi-user mode (serve always passes the
                    # caller's own identity, never the owner filter): STRICT
                    # owner scoping — a click may only bind to a search this
                    # caller owns. A cross-owner or
                    # nonexistent id resolves to no row and records nothing
                    # (guards against forged/injected event ids).
                    row = conn.execute(
                        "SELECT result_ids FROM search_events WHERE id = ? AND owner = ?",
                        (search_event_id, owner),
                    ).fetchone()
                    if row is None:
                        return
                    ids = json.loads(row["result_ids"])
                    rank = ids.index(conversation_id) + 1 if conversation_id in ids else None
                pending = (search_event_id, rank, "web-click")
            else:
                session_id = resolve_session_id()
                link = find_open_link(
                    conn, conversation_id=conversation_id, owner=owner or "", session_id=session_id,
                )
                if link is not None:
                    sid, rank = link
                    pending = (sid, rank, "cli-heuristic")
        finally:
            conn.close()

        if pending is not None:
            sid, rank, surface = pending
            _record_open_signal(
                db,
                search_event_id=sid,
                conversation_id=conversation_id,
                rank=rank,
                surface=surface,
            )
    except Exception:
        _logger.debug("open-signal capture failed", exc_info=True)


def _record_open_signal(
    db: Path,
    *,
    search_event_id: str,
    conversation_id: str,
    rank: int | None,
    surface: str,
) -> None:
    """Write the open, in its own write connection.

    Split out so the lookup above never needs write access: this is the only
    statement group in the capture that mutates, and the caller reaches it only
    after a read-only probe found a search worth linking to. The probe and this
    write are not one transaction - the capture is best-effort by contract
    (the enclosing handler swallows failures), so a search log that disappears
    between them records nothing rather than failing the detail view.
    """
    from siftd.storage.search_log import capture_connection, record_open
    from siftd.storage.sqlite import open_database

    conn, needs_full_open = capture_connection(db, table="search_opens")
    if needs_full_open:
        conn.close()
        conn = open_database(db, read_only=False)
    try:
        record_open(
            conn,
            search_event_id=search_event_id,
            conversation_id=conversation_id,
            rank=rank,
            surface=surface,
            commit=True,
        )
    finally:
        conn.close()


def _fetch_conversation_event_tags(
    conn: sqlite3.Connection, conversation_id: str
) -> dict[str, list[tuple[str, str]]]:
    """Batch-fetch element tags for a conversation, keyed by event id.

    One query for all element (prompt/response/tool_call/exchange) tag
    assignments whose target is an event of this conversation — no N+1. Exchange
    tags anchor on the prompt event, so they key on that prompt's id.

    Each value is a list of ``(tag name, target_kind)`` pairs: the kind travels
    with the chip so a remove posts the kind the user clicked (an exchange chip
    sharing a prompt's id removes the exchange assignment, not the prompt one).
    """
    rows = conn.execute(
        "SELECT ta.target_id, ta.target_kind, tg.name FROM tag_assignments ta "
        "JOIN tags tg ON tg.id = ta.tag_id "
        "JOIN events e ON e.id = ta.target_id "
        "WHERE e.conversation_id = ? "
        "AND ta.target_kind IN ('prompt','response','tool_call','exchange') "
        "ORDER BY tg.name",
        (conversation_id,),
    ).fetchall()
    out: dict[str, list[tuple[str, str]]] = {}
    for row in rows:
        out.setdefault(row["target_id"], []).append((row["name"], row["target_kind"]))
    return out


def _fetch_conversation_block_tags(
    conn: sqlite3.Connection, conversation_id: str
) -> dict[str, list[tuple[str, str]]]:
    """Batch-fetch block tags for a conversation, keyed by event_content id.

    The block sibling of :func:`_fetch_conversation_event_tags` — one query,
    no N+1, descending one hop further (event_content → events). Kept as a
    separate map because block ids live in a different keyspace than event
    ids; see ``ConversationDetail.block_tags``.
    """
    rows = conn.execute(
        "SELECT ta.target_id, tg.name FROM tag_assignments ta "
        "JOIN tags tg ON tg.id = ta.tag_id "
        "JOIN event_content ec ON ec.id = ta.target_id "
        "JOIN events e ON e.id = ec.event_id "
        "WHERE e.conversation_id = ? AND ta.target_kind = 'block' "
        "ORDER BY tg.name",
        (conversation_id,),
    ).fetchall()
    out: dict[str, list[tuple[str, str]]] = {}
    for row in rows:
        out.setdefault(row["target_id"], []).append((row["name"], "block"))
    return out


# The copy-source vocabulary of the trace surface: a content block's own text,
# or one of a tool call's two payloads. Each kind names its resolver arm and
# its storage read; the raw-text route clamps to this tuple.
COPY_TEXT_KINDS = ("block", "tool_input", "tool_result")


def get_copy_text(
    kind: str,
    target_id: str,
    *,
    db_path: Path | None = None,
    owner: str | None = None,
) -> str | None:
    """Verbatim text of one copyable trace element, full fidelity.

    The copy source for the trace surface: the rendered trace is not a
    faithful copy source (markdown re-rendering, presenter line caps), so
    copy reads the store. ``kind`` picks the payload:

    - ``block`` — a content block (event_content ULID); extraction matches
      ``_build_narrative``'s per-type extractors, so what copies is what the
      trace shows, unabridged. A block type without an extractor returns its
      stored content string as-is.
    - ``tool_input`` / ``tool_result`` — a tool call's stored input string /
      result blob, keyed by the tool_call event ULID (the same address the
      tool panel tags). Empty payloads are ``None``.

    Owner-scoped through the owning conversation via the resolver's block /
    tool_call arms: an unresolvable, foreign, or unknown-kind target is
    ``None`` — 404-shaped, existence not leaked.

    Raises:
        AmbiguousPrefix: If ``target_id`` is a prefix matching several
            targets. The web affordance always sends full ULIDs; this
            surfaces only to programmatic callers.
    """
    if kind not in COPY_TEXT_KINDS:
        return None
    db = db_path or default_db_path()
    if not db.exists():
        return None

    conn = open_database(db, read_only=True)
    try:
        if kind == "block":
            resolved = resolve_entity_id(conn, "block", target_id, owner=owner)
            if not resolved:
                return None
            row = conn.execute(
                "SELECT block_type, content FROM event_content WHERE id = ?",
                (resolved,),
            ).fetchone()
            if row is None:
                return None
            block_type = row["block_type"]
            raw = row["content"] or ""
            if block_type == "text":
                return _extract_text(raw)
            if block_type == "thinking":
                return _extract_thinking(raw)
            if block_type in ("tool_result", "tool_output"):
                return _extract_tool_result(raw)
            return raw

        resolved = resolve_entity_id(conn, "tool_call", target_id, owner=owner)
        if not resolved:
            return None
        if kind == "tool_input":
            row = conn.execute(
                "SELECT input FROM event_tool_call WHERE event_id = ?",
                (resolved,),
            ).fetchone()
            return row["input"] if row and row["input"] else None
        row = conn.execute(
            "SELECT cb.content AS result FROM event_tool_call etc "
            "LEFT JOIN content_blobs cb ON cb.hash = etc.result_hash "
            "WHERE etc.event_id = ?",
            (resolved,),
        ).fetchone()
        return row["result"] if row and row["result"] else None
    finally:
        conn.close()


def _matches_tool_filter(tool_name: str, status: str, tool_filter: str | None) -> bool:
    """Check if a tool call matches the given filter."""
    if tool_filter is None:
        return True
    if tool_filter == "errors":
        return status == "error"
    name = tool_name or ""
    return name == tool_filter or name.startswith(tool_filter + ".")


def _collapse_tool_call_rows(tool_calls: list) -> list[ToolCallSummary]:
    """Collapse consecutive tool call DB rows with same name+status."""
    if not tool_calls:
        return []

    collapsed = []
    prev_key = None
    count = 0

    for tc in tool_calls:
        name = tc["tool_name"] or "unknown"
        status = tc["status"] or "unknown"
        key = (name, status)

        if key == prev_key:
            count += 1
        else:
            if prev_key is not None:
                collapsed.append(
                    ToolCallSummary(tool_name=prev_key[0], status=prev_key[1], count=count)
                )
            prev_key = key
            count = 1

    if prev_key is not None:
        collapsed.append(
            ToolCallSummary(tool_name=prev_key[0], status=prev_key[1], count=count)
        )

    return collapsed


def _build_narrative(
    prompt_responses: list,
    all_content_blocks: dict[str, list],
    tc_by_response: dict[str, list],
    *,
    include_thinking: bool,
    include_tool_content: bool,
    tool_filter: str | None,
) -> list[NarrativeBlock]:
    """Build interleaved narrative blocks from response content.

    Walks all response content blocks in order (across all responses for
    a prompt), building text/thinking/tool_calls NarrativeBlocks.
    """
    narrative: list[NarrativeBlock] = []

    for r in prompt_responses:
        resp_id = r["id"]
        content_blocks = all_content_blocks.get(resp_id, [])
        resp_tool_calls = tc_by_response.get(resp_id, [])

        # Index into tool_calls list for fallback order; tool_use blocks
        # are best matched by external_id when available.
        tc_idx = 0
        tc_by_id = {}
        for tc in resp_tool_calls:
            tc_id = tc["external_id"]
            if tc_id:
                tc_by_id[tc_id] = tc
        used_ids: set[str] = set()
        # Stored calls a tool_use block accounted for (rendered or filtered out).
        matched_calls: set[str] = set()
        # Accumulate consecutive tool calls for collapsing
        pending_tools: list[ToolCallDetail] = []

        def _flush_tools(narrative=narrative, resp_id=resp_id):
            nonlocal pending_tools
            if pending_tools:
                narrative.append(NarrativeBlock(
                    block_type="tool_calls",
                    tool_calls=_collapse_tool_details(
                        pending_tools,
                        collapse=not include_tool_content,
                    ),
                    event_id=resp_id,
                ))
                pending_tools = []

        for block in content_blocks:
            block_type = block["block_type"]

            if block_type == "text":
                _flush_tools()

                text = _extract_text(block["content"])
                if text.strip():
                    narrative.append(NarrativeBlock(
                        block_type="text",
                        content=text,
                        event_id=resp_id,
                        block_id=block["id"],
                    ))

            elif block_type == "thinking":
                if include_thinking:
                    _flush_tools()

                    text = _extract_thinking(block["content"])
                    if text.strip():
                        narrative.append(NarrativeBlock(
                            block_type="thinking",
                            content=text,
                            event_id=resp_id,
                            block_id=block["id"],
                        ))

            elif block_type == "tool_use":
                # Match to corresponding tool_call row by external_id (preferred),
                # fallback to order when missing or unmatched.
                tc = None
                tool_use_id = _extract_tool_use_id(block["content"])
                if tool_use_id:
                    tc = tc_by_id.get(tool_use_id)
                    if tc:
                        used_ids.add(tool_use_id)
                if tc is None:
                    while tc_idx < len(resp_tool_calls):
                        candidate = resp_tool_calls[tc_idx]
                        tc_idx += 1
                        candidate_id = candidate["external_id"]
                        if candidate_id and candidate_id in used_ids:
                            continue
                        tc = candidate
                        if candidate_id:
                            used_ids.add(candidate_id)
                        break

                if tc:
                    matched_calls.add(tc["tool_call_id"])
                    detail = _tool_call_detail(
                        tc, include_tool_content=include_tool_content, tool_filter=tool_filter,
                    )
                    if detail is not None:
                        pending_tools.append(detail)

            elif block_type in ("tool_result", "tool_output"):
                _flush_tools()

                text = _extract_tool_result(block["content"])
                if text.strip():
                    narrative.append(NarrativeBlock(
                        block_type=block_type,
                        content=text,
                        event_id=resp_id,
                        block_id=block["id"],
                    ))

        # A stored call no tool_use block names still belongs to this response:
        # the assembler's synthesized container (a call with no response since
        # the last prompt, as in a preamble) holds calls and no blocks at all.
        # Render them after the response's blocks, in stored order, so a call
        # present in the store is present on every surface.
        for tc in resp_tool_calls:
            if tc["tool_call_id"] in matched_calls:
                continue
            detail = _tool_call_detail(
                tc, include_tool_content=include_tool_content, tool_filter=tool_filter,
            )
            if detail is not None:
                pending_tools.append(detail)

        # Flush remaining tool calls
        _flush_tools()

    return narrative


def _tool_call_detail(
    tc,
    *,
    include_tool_content: bool,
    tool_filter: str | None,
) -> ToolCallDetail | None:
    """The narrative's view of one stored tool call, or None when the filter drops it."""
    name = tc["tool_name"] or "unknown"
    status = tc["status"] or "unknown"
    if not _matches_tool_filter(name, status, tool_filter):
        return None
    return ToolCallDetail(
        tool_name=name,
        status=status,
        input=tc["input"] if include_tool_content else None,
        result=tc["result"] if include_tool_content else None,
        tool_call_id=tc["tool_call_id"],
        member_ids=[tc["tool_call_id"]],
    )


def _extract_thinking(raw: str) -> str:
    """Extract thinking text from a content block."""
    obj = raw if isinstance(raw, dict) else parse_json(raw)
    if isinstance(obj, dict):
        if "thinking" in obj:
            return obj.get("thinking", "")
        if "text" in obj:
            return obj.get("text", "")
        if "description" in obj or "subject" in obj:
            subject = obj.get("subject")
            description = obj.get("description")
            if subject and description:
                return f"{subject}: {description}"
            return description or subject or ""
    return raw


def _extract_tool_use_id(raw: str) -> str | None:
    """Extract tool_use id from a content block."""
    obj = raw if isinstance(raw, dict) else parse_json(raw)
    if isinstance(obj, dict):
        return obj.get("id") or obj.get("tool_use_id") or obj.get("call_id")
    return None


def _extract_tool_result(raw: str) -> str:
    """Extract display text from a tool_result/tool_output block."""
    obj = raw if isinstance(raw, dict) else parse_json(raw)
    if isinstance(obj, dict):
        for key in ("text", "content", "output", "result"):
            if key in obj:
                val = obj[key]
                if isinstance(val, str):
                    return val
                if isinstance(val, dict):
                    if "text" in val and isinstance(val["text"], str):
                        return val["text"]
                    return json.dumps(val)
                if isinstance(val, list):
                    parts = []
                    for item in val:
                        if isinstance(item, str):
                            parts.append(item)
                        elif isinstance(item, dict) and "text" in item:
                            parts.append(str(item["text"]))
                        else:
                            parts.append(json.dumps(item))
                    return "\n".join(parts)
                return str(val)
    return raw


def _collapse_tool_details(
    tools: list[ToolCallDetail],
    *,
    collapse: bool,
) -> list[ToolCallDetail]:
    """Collapse consecutive tool calls with same name+status."""
    if not tools:
        return []
    if not collapse:
        return tools

    collapsed: list[ToolCallDetail] = []
    prev = tools[0]
    count = 1
    members: list[str] = list(prev.member_ids)

    for tc in tools[1:]:
        if tc.tool_name == prev.tool_name and tc.status == prev.status:
            count += 1
            members.extend(tc.member_ids)
        else:
            collapsed.append(ToolCallDetail(
                tool_name=prev.tool_name,
                status=prev.status,
                count=count,
                input=prev.input,
                result=prev.result,
                tool_call_id=prev.tool_call_id if count == 1 else None,
                member_ids=members,
            ))
            prev = tc
            count = 1
            members = list(tc.member_ids)

    collapsed.append(ToolCallDetail(
        tool_name=prev.tool_name,
        status=prev.status,
        count=count,
        input=prev.input,
        result=prev.result,
        tool_call_id=prev.tool_call_id if count == 1 else None,
        member_ids=members,
    ))
    return collapsed


# =============================================================================
# User-defined SQL query files
# =============================================================================


@dataclass
class QueryFile:
    """Metadata about an available SQL report (builtin or user-defined).

    Attributes:
        name: Query file stem (without .sql extension).
        path: Path to the .sql file, or None for a packaged builtin.
        template_vars: Variables using $var syntax (text substitution).
        param_vars: Variables using :var syntax (parameterized, safe).
        variables: All variable names (union of template_vars and param_vars).
    """

    name: str
    path: Path | None
    template_vars: list[str]
    param_vars: list[str]

    @property
    def variables(self) -> list[str]:
        """All variable names (template + param)."""
        return sorted(set(self.template_vars + self.param_vars))


@dataclass
class QueryResult:
    """Result of running a SQL query file."""

    columns: list[str]
    rows: list[list]


def _extract_query_vars(sql: str) -> tuple[list[str], list[str]]:
    """Split a report's variables into ($var template, :var param) name lists."""
    import re

    template_pattern = re.compile(r"\$\{(\w+)\}|\$(\w+)")
    # Match :var but not ::var (Postgres cast) or :=var (assignment)
    param_pattern = re.compile(r"(?<!:):(\w+)\b(?!=)")
    template_vars = sorted(set(m[0] or m[1] for m in template_pattern.findall(sql)))
    param_vars = sorted(set(param_pattern.findall(sql)))
    return template_vars, param_vars


def _read_builtin_query(name: str) -> str | None:
    """Return a packaged builtin report's SQL, or None if there is no such builtin.

    Builtins are the fresh source of truth; unlike copied-and-forked files in the
    user queries dir they track the current schema automatically.
    """
    import importlib.resources

    try:
        ref = importlib.resources.files("siftd.builtin_queries").joinpath(f"{name}.sql")
        if ref.is_file():
            return ref.read_text(encoding="utf-8")
    except (ModuleNotFoundError, TypeError, OSError, UnicodeDecodeError):
        return None
    return None


def list_query_files() -> list[QueryFile]:
    """List available SQL reports — packaged builtins plus user overrides.

    Resolution mirrors how pricing and adapters work (builtin + user override),
    so reports never go stale the way copied-and-forked files do:
    - Builtins are packaged with the tool and always available (the fresh source).
    - Files in the user queries dir overlay them: a file with the same stem
      overrides the builtin; user-only files add new reports.

    Returns:
        List of QueryFile (sorted by name) with name, path, and required vars.
        ``path`` is None for a builtin, or the user file's path for an override.
    """
    from siftd.api.resources import list_builtin_queries
    from siftd.paths import queries_dir

    by_name: dict[str, QueryFile] = {}

    # 1. Builtins first — the fresh source of truth.
    for name in list_builtin_queries():
        sql = _read_builtin_query(name)
        if sql is None:
            continue
        template_vars, param_vars = _extract_query_vars(sql)
        by_name[name] = QueryFile(
            name=name, path=None, template_vars=template_vars, param_vars=param_vars
        )

    # 2. User dir overlays — override a builtin by stem, or add a new report.
    qdir = queries_dir()
    if qdir.exists():
        for f in sorted(qdir.glob("*.sql")):
            sql = _safe_read_text(f, context="list_query_files")
            if sql is None:
                continue
            template_vars, param_vars = _extract_query_vars(sql)
            by_name[f.stem] = QueryFile(
                name=f.stem, path=f, template_vars=template_vars, param_vars=param_vars
            )

    return [by_name[name] for name in sorted(by_name)]


class QueryError(UserInputError):
    """Error running a SQL query file."""

    pass


def run_query_file(
    name: str,
    variables: dict[str, str] | None = None,
    *,
    db_path: Path | None = None,
) -> QueryResult:
    """Run a user-defined SQL query file.

    Supports two variable syntaxes:
    - $var or ${var}: Text substitution (for structural elements like tables)
    - :var: Parameterized query (for values, with safe quoting)

    Args:
        name: Query file name (without .sql extension).
        variables: Dict of variable values. Same dict serves both syntaxes.
        db_path: Path to database. Uses default if not specified.

    Returns:
        QueryResult with columns and rows.

    Raises:
        FileNotFoundError: If database or query file doesn't exist.
        QueryError: If variables are missing or SQL fails.

    Example:
        SQL file with both syntaxes::

            SELECT * FROM $table
            WHERE workspace LIKE '%' || :ws || '%'
              AND started_at > :since

        Call with: run_query_file("myquery", {"table": "conversations",
                                              "ws": "project", "since": "2025-01"})
    """
    import re
    import sqlite3
    from string import Template

    from siftd.paths import queries_dir

    db = db_path or default_db_path()
    if not db.exists():
        raise FileNotFoundError(f"Database not found: {db}")

    qdir = queries_dir()
    sql_file = qdir / f"{name}.sql"
    if sql_file.exists():
        # User dir overrides the builtin (intentional customization).
        try:
            sql = sql_file.read_text()
        except (OSError, UnicodeDecodeError) as e:
            raise QueryError(f"Cannot read query file {sql_file}: {e}") from e
    else:
        # Fall back to the packaged builtin — the fresh source of truth, so
        # builtins run without a copy-and-fork step and never go stale.
        sql = _read_builtin_query(name)
        if sql is None:
            raise QueryError(f"Query file not found: {sql_file}")
    variables = variables or {}

    # 1. Extract :param names before $var substitution
    # Match :var but not ::var (Postgres cast) or :=var (assignment)
    param_pattern = re.compile(r"(?<!:):(\w+)\b(?!=)")
    param_names = set(param_pattern.findall(sql))

    # 2. Text-substitute $var / ${var}
    sql = Template(sql).safe_substitute(variables)

    # 3. Check for unsubstituted $vars
    remaining_template = re.findall(r"\$\{(\w+)\}|\$(\w+)", sql)
    if remaining_template:
        missing = sorted(set(m[0] or m[1] for m in remaining_template))
        raise QueryError(f"Missing template variables: {', '.join(missing)}")

    # 4. Build params dict for :var (only those present in SQL)
    params = {k: v for k, v in variables.items() if k in param_names}

    # 5. Check for unbound :params
    unbound = param_names - set(params.keys())
    if unbound:
        raise QueryError(f"Missing parameter variables: {', '.join(sorted(unbound))}")

    # 6. Execute with params. A user query file is arbitrary SQL, so the open is
    # read-only rather than read-write plus `PRAGMA query_only`: mode=ro is
    # enforced by SQLite below the statement layer, and it keeps a report from
    # paying (or needing) the write-open's migration and pricing bootstrap.
    conn = open_database(db, read_only=True)

    try:
        statements = [s.strip() for s in sql.split(";") if s.strip()]
        last_rows = None
        for stmt in statements:
            # Pass params to each statement (sqlite3 uses :name syntax)
            cursor = conn.execute(stmt, params)
            if cursor.description:
                last_rows = (cursor.description, cursor.fetchall())

        if last_rows:
            desc, rows = last_rows
            columns = [d[0] for d in desc]
            row_data = [
                [v if v is not None else None for v in row] for row in rows
            ]
            return QueryResult(columns=columns, rows=row_data)
        else:
            return QueryResult(columns=[], rows=[])

    except sqlite3.Error as e:
        raise QueryError(f"SQL error: {e}") from e
    finally:
        conn.close()


def get_recent_conversation_ids(
    conn: sqlite3.Connection,
    limit: int,
    *,
    owner: str | None = None,
) -> list[str]:
    """Get IDs of the most recent conversations.

    Args:
        conn: Database connection.
        limit: Number of conversations to return.

    Returns:
        List of conversation IDs, most recent first.
    """
    if owner and not has_conversation_owners_table(conn):
        return []

    where: list[str] = []
    params: list[object] = []
    if owner:
        where.append(owner_predicate("c.id"))
        params.append(owner)

    where_sql = f" WHERE {' AND '.join(where)}" if where else ""
    rows = conn.execute(
        f"SELECT c.id FROM conversations c{where_sql} ORDER BY c.started_at DESC LIMIT ?",
        (*params, limit),
    ).fetchall()
    return [row["id"] for row in rows]


def prefix_predicate(id_expr: str, prefix: str) -> tuple[str, list[object]]:
    """SQL matching every row whose ``id_expr`` starts with ``prefix``.

    A **half-open range**, not ``LIKE``, because the two plan differently: an
    id column is BINARY-collated and SQLite's default LIKE is case-insensitive,
    so ``id LIKE 'p%'`` can never use the index and degrades to a full scan of
    it. On the author's 1.36M-row ``events`` table that is ~42 ms per lookup
    against ~0.3 ms for the range — `SCAN` versus
    `SEARCH ... (id>? AND id<?)`.

    The prefix is upper-cased first: every id in these tables is Crockford
    base32 from ``ids.ulid``'s uppercase alphabet, so normalizing keeps the
    case-insensitive input that LIKE gave for free while the comparison itself
    stays BINARY. A non-ASCII prefix falls back to LIKE — it matches no real id
    either way, and incrementing its last character is not always defined.

    An empty prefix matches everything, which is what ``LIKE '%'`` did; the
    predicate is `1` rather than nothing so the caller's ``WHERE`` is never
    empty.
    """
    if not prefix:
        return "1", []
    if not prefix.isascii():
        return f"{id_expr} LIKE ?", [f"{prefix}%"]
    lo = prefix.upper()
    hi = lo[:-1] + chr(ord(lo[-1]) + 1)
    return f"{id_expr} >= ? AND {id_expr} < ?", [lo, hi]


def prefix_candidates(
    conn: sqlite3.Connection,
    *,
    from_sql: str,
    id_expr: str,
    prefix: str,
    where: list[str] | None = None,
    params: list[object] | None = None,
    extra_columns: list[str] | None = None,
) -> tuple[list[sqlite3.Row], Callable[[], int]]:
    """Fetch ``id``-prefix candidates plus a lazy exact-count thunk.

    Shared by every id-prefix resolution site. It owns the prefix predicate
    itself (:func:`prefix_predicate`) — callers pass the raw ``prefix`` plus
    whatever *else* narrows their arm in ``where``/``params`` (a kind filter,
    an owner clause). Seven arms used to spell ``(x.id = ? OR x.id LIKE ?)``
    and its two parameters themselves, which is how one of them ended up on a
    plan the others had already moved off.

    Fetches at most 6 rows ordered by id (5 to display + 1 sentinel beyond the
    cap, so a collision with hundreds of matches doesn't load them all),
    ordered/aliased on ``id_expr`` as ``id``. ``extra_columns`` adds columns
    beyond ``id`` (e.g. ``events.kind``, needed when one arm resolves across
    heterogeneous kinds).

    This is a fetch, not a resolver — it does not decide ambiguity. Callers
    compose resolve-or-raise per arm (:func:`resolve_entity_id`) or
    union-then-raise across arms (``TargetRef._resolve_cross_kind``) on top.
    The exact count only runs a query when the returned thunk is called, so a
    non-ambiguous resolution never pays for the COUNT(*).
    """
    prefix_sql, prefix_params = prefix_predicate(id_expr, prefix)
    where_sql = " AND ".join([prefix_sql, *(where or [])])
    all_params = [*prefix_params, *(params or [])]
    select = ", ".join([f"{id_expr} AS id", *(extra_columns or [])])
    rows = conn.execute(
        f"SELECT {select} FROM {from_sql} WHERE {where_sql} ORDER BY {id_expr} LIMIT 6",
        all_params,
    ).fetchall()

    def exact_count() -> int:
        return conn.execute(
            f"SELECT COUNT(*) AS n FROM {from_sql} WHERE {where_sql}",
            all_params,
        ).fetchone()["n"]

    return rows, exact_count


def resolve_unique_row(
    entity_id: str,
    rows: list[sqlite3.Row],
    exact_count: Callable[[], int],
    *,
    noun: str,
    kind_column: str | None = None,
) -> sqlite3.Row | None:
    """Resolve-or-raise on top of :func:`prefix_candidates` for a single arm.

    Returns the whole row, not just its id, so an arm that needs more columns
    (``api.events.resolve_event_row``) shares this decision instead of
    re-deriving it — a first-matching arm is the #33 defect.

    ``noun`` names the collided population and has no default on purpose: it
    defaulted to ``"conversations"`` while three of the four arms resolved
    events or blocks, so a colliding event prefix reported "matches 3
    conversations". Required, it is a type error to forget rather than a
    wrong noun in the user's error. ``kind_column`` names a column on ``rows``
    to label individual candidates by.
    """
    if not rows:
        return None
    if len(rows) == 1:
        return rows[0]
    shown = rows[:5]
    raise AmbiguousPrefix(
        entity_id,
        [r["id"] for r in shown],
        exact_count(),
        candidate_kinds=[r[kind_column] for r in shown] if kind_column else None,
        noun=noun,
    )


def _resolve_unique(
    entity_id: str,
    rows: list[sqlite3.Row],
    exact_count: Callable[[], int],
    *,
    noun: str,
) -> str | None:
    """:func:`resolve_unique_row`, narrowed to the id — what id-resolvers want."""
    row = resolve_unique_row(entity_id, rows, exact_count, noun=noun)
    return row["id"] if row is not None else None


def resolve_entity_id(
    conn: sqlite3.Connection,
    entity_type: str,
    entity_id: str,
    *,
    owner: str | None = None,
) -> str | None:
    """Resolve an entity ID, supporting prefix match for conversations.

    For the 'conversation' entity type, raises AmbiguousPrefix if the given
    prefix matches more than one conversation. Callers at the CLI boundary
    should catch AmbiguousPrefix and exit with code 2.

    Args:
        conn: Database connection.
        entity_type: One of 'conversation', 'workspace', 'tool_call', 'prompt',
            'response', 'exchange', or 'block'.
        entity_id: Full or prefix ID to look up.

    Returns:
        Resolved full ID, or None if not found.

    Raises:
        AmbiguousPrefix: If entity_type is 'conversation' and the prefix matches
            more than one row.
    """
    if entity_type == "conversation":
        if owner and not has_conversation_owners_table(conn):
            return None

        where: list[str] = []
        params: list[object] = []
        if owner:
            where.append(owner_predicate("c.id"))
            params.append(owner)

        rows, exact_count = prefix_candidates(
            conn, from_sql="conversations c", id_expr="c.id", prefix=entity_id,
            where=where, params=params,
        )
        return _resolve_unique(entity_id, rows, exact_count, noun="conversations")
    elif entity_type == "workspace":
        # Owner scope is participation (any owned conversation in the workspace),
        # matching the workspace-pin guard's semantics. A non-participant gets
        # None (404-shaped), not an error — existence isn't leaked.
        if owner and not has_conversation_owners_table(conn):
            return None
        where = ["w.id = ?"]
        ws_params: list[object] = [entity_id]
        join = ""
        if owner:
            join = " JOIN conversations c ON c.workspace_id = w.id"
            where.append(owner_predicate("c.id"))
            ws_params.append(owner)
        row = conn.execute(
            f"SELECT DISTINCT w.id FROM workspaces w{join} WHERE {' AND '.join(where)}",
            ws_params,
        ).fetchone()
        return row["id"] if row else None
    elif entity_type in ("tool_call", "prompt", "response", "exchange"):
        # Prefix-match across event kinds so `siftd query <event_prefix>` /
        # `siftd tag <kind> <prefix>` work like conversation IDs. Mirror the
        # conversation branch: a colliding prefix must raise AmbiguousPrefix,
        # not silently resolve to an arbitrary match. ('exchange' anchors on a
        # prompt event.)
        #
        # Owner-scoped through the owning conversation (mirrors the conversation
        # branch and TargetRef._resolve_cross_kind): an owner-scoped caller must
        # not resolve — and then tag — another tenant's event by ULID/prefix.
        # This completes the resolver's owner safety so the serve /tag route can
        # trust resolve() on the kind-narrowed path, not just the bare-id one.
        kind = "prompt" if entity_type == "exchange" else entity_type
        if owner and not has_conversation_owners_table(conn):
            return None
        where = ["e.kind = ?"]
        evt_params: list[object] = [kind]
        if owner:
            where.append(owner_predicate("e.conversation_id"))
            evt_params.append(owner)
        rows, exact_count = prefix_candidates(
            conn, from_sql="events e", id_expr="e.id", prefix=entity_id,
            where=where, params=evt_params,
        )
        return _resolve_unique(entity_id, rows, exact_count, noun="events")
    elif entity_type == "block":
        # Content-block ids (event_content.id), owner-scoped through the owning
        # event's conversation — mirrors the events branch (WS8).
        if owner and not has_conversation_owners_table(conn):
            return None
        from_sql = "event_content ec"
        where = []
        blk_params: list[object] = []
        if owner:
            from_sql = "event_content ec JOIN events e ON e.id = ec.event_id"
            where.append(owner_predicate("e.conversation_id"))
            blk_params.append(owner)
        rows, exact_count = prefix_candidates(
            conn, from_sql=from_sql, id_expr="ec.id", prefix=entity_id,
            where=where, params=blk_params,
        )
        return _resolve_unique(entity_id, rows, exact_count, noun="content blocks")
    else:
        return None


def get_conversation_metadata(
    conn: sqlite3.Connection,
    conversation_id: str,
) -> dict | None:
    """Fetch workspace and started_at for a fully-resolved conversation ID.

    Delegates to the storage primitive, which uses `c.id = ? OR c.id LIKE ?`.
    For a full ID (already resolved via resolve_entity_id), the equality arm
    matches first and the LIKE expansion is never reached — behavior is
    effectively exact-match. This wrapper exists because the CLI layer cannot
    import storage directly (architecture boundary).

    Returns:
        Dict with keys 'id', 'workspace', 'started_at', or None if not found.
    """
    return fetch_conversation_by_id_or_prefix(conn, conversation_id)
