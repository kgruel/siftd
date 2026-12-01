"""Centralized SQL read queries for siftd storage.

This module is the canonical read layer:
- Conversation listing and detail queries
- Stats and aggregation queries
- Prompt/response text extraction

All functions accept a connection and return rows/dicts.
The API layer handles parameter validation and dataclass mapping.
"""

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from siftd.domain.models import UNALLOCATED_SESSION_USAGE_ATTRIBUTE, SessionModelUsage
from siftd.domain.stats import ConversationTokenCoverage
from siftd.storage.conversation_stats import stats_rollups_current
from siftd.storage.economy import WHOLE_ARCHIVE_AT
from siftd.storage.sql_helpers import (
    batched_in_query,
    event_order,
    fallback_session_model_sql,
    has_conversation_owners_table,
    model_usage_sql,
    owner_predicate,
    response_usage_sql,
    table_exists,
    true_input_sql,
    usage_model_id_sql,
)
from siftd.storage.turns import PREAMBLE_RESPONSE_SQL, TurnSpan, fold_turns, load_turns


@dataclass
class ExchangeRow:
    """One turn's text: its prompt (if any) and the responses that followed it.

    ``prompt_id`` is None for the preamble turn (responses before the first
    prompt); its ``prompt_text`` is empty and ``prompt_timestamp`` is its first
    response's.
    """

    conversation_id: str
    prompt_id: str | None
    prompt_timestamp: str | None
    prompt_text: str
    response_text: str
    response_ids: list[str] = field(default_factory=list)
    """Event IDs of the responses in this exchange (recorded order). Carried so an
    embedding chunk's ``source_ids`` can cover response events too — the bridge the
    hybrid engine uses to map an FTS hit on response text back to its chunk."""


def _exchange_rows(
    conn: sqlite3.Connection,
    turns: list[tuple[str, TurnSpan]],
) -> list[ExchangeRow]:
    """Text of each ``(conversation_id, turn)``, in the order given.

    Prompt text joins its text blocks with newlines; a turn's response text joins
    its responses' blocks with a blank line, in the turn's recorded response order.
    """
    prompt_ids = [t.prompt_id for _, t in turns if t.prompt_id is not None]
    response_ids = [rid for _, t in turns for rid in t.response_ids]

    def texts(event_ids: list[str]) -> dict[str, list[str]]:
        rows = batched_in_query(
            conn,
            "SELECT event_id, json_extract(content, '$.text') AS text "
            "FROM event_content "
            "WHERE event_id IN ({placeholders}) "
            "AND block_type = 'text' "
            "AND json_extract(content, '$.text') IS NOT NULL "
            "ORDER BY event_id, block_index",
            event_ids,
        )
        by_event: dict[str, list[str]] = {}
        for row in rows:
            by_event.setdefault(row[0], []).append(row[1])
        return by_event

    prompt_texts = texts(prompt_ids)
    response_texts = texts(response_ids)
    # A turn is stamped by its prompt, or by its first response when it has none.
    stamped = [t.prompt_id or t.response_ids[0] for _, t in turns if t.prompt_id or t.response_ids]
    stamps = {
        row[0]: row[1]
        for row in batched_in_query(
            conn, "SELECT id, timestamp FROM events WHERE id IN ({placeholders})", stamped,
        )
    }

    result: list[ExchangeRow] = []
    for conv_id, turn in turns:
        parts = []
        for rid in turn.response_ids:
            blocks = response_texts.get(rid, [])
            if blocks:
                parts.append("\n".join(blocks))
        anchor = turn.prompt_id or (turn.response_ids[0] if turn.response_ids else None)
        result.append(
            ExchangeRow(
                conversation_id=conv_id,
                prompt_id=turn.prompt_id,
                prompt_timestamp=stamps.get(anchor) if anchor else None,
                prompt_text="\n".join(prompt_texts.get(turn.prompt_id, [])).strip() if turn.prompt_id else "",
                response_text="\n\n".join(parts).strip(),
                response_ids=list(turn.response_ids),
            )
        )
    return result


def fetch_exchanges(
    conn: sqlite3.Connection,
    *,
    conversation_id: str | None = None,
    prompt_ids: list[str] | None = None,
    exclude_conversation_ids: set[str] | None = None,
) -> list[ExchangeRow]:
    """Fetch the text of turns (:mod:`siftd.storage.turns`) with deterministic ordering.

    One row per turn, so a conversation's preamble turn is a row with no
    ``prompt_id``. Returns rows where:
    - prompt text is ordered by prompt_content.block_index
    - response text is ordered by recorded order (events.sequence, falling back to
      timestamp for legacy rows), then response_content.block_index
    - multiple responses per turn are concatenated in recorded order

    Args:
        conn: Database connection.
        conversation_id: Filter to a single conversation.
        prompt_ids: Filter to specific prompt IDs. Selects those prompts' turns
            only, so no preamble turn is returned.
        exclude_conversation_ids: Conversation IDs to exclude from results.

    Returns:
        ExchangeRow grouped by conversation (conversation id order), each
        conversation's turns in recorded order. Every consumer groups by
        conversation or addresses prompts by id; none relies on a global
        timestamp order across conversations.
    """
    if prompt_ids is not None and len(prompt_ids) == 0:
        return []

    # Build filter conditions and params dynamically
    # This allows combining conversation_id, prompt_ids, and exclude_conversation_ids
    conditions: list[str] = []
    params: list[str] = []

    if conversation_id is not None:
        conditions.append("conversation_id = ?")
        params.append(conversation_id)

    if exclude_conversation_ids:
        # Batch NOT IN clauses to avoid SQLite variable limits (max ~999)
        exclude_list = list(exclude_conversation_ids)
        batch_size = 500
        not_in_clauses = []
        for i in range(0, len(exclude_list), batch_size):
            batch = exclude_list[i : i + batch_size]
            ph = ",".join("?" * len(batch))
            not_in_clauses.append(f"conversation_id NOT IN ({ph})")
            params.extend(batch)
        # All batches must pass (AND), so combine them
        conditions.append("(" + " AND ".join(not_in_clauses) + ")")

    if prompt_ids is not None:
        # Use batched_in_query for prompt_ids, with other conditions as prefix
        # Note: ORDER BY in query is per-batch; we sort globally after
        where_prefix = " AND ".join([*conditions, "kind = 'prompt'"]) + " AND "
        prompt_rows = batched_in_query(
            conn,
            f"SELECT conversation_id, id, sequence, timestamp FROM events "
            f"WHERE {where_prefix}id IN ({{placeholders}}) "
            f"ORDER BY conversation_id, {event_order()}",
            prompt_ids,
            prefix_params=tuple(params),
        )
        # Restore the global order across batches. NULL sequence (legacy rows)
        # sorts first, as it does in SQL.
        prompt_rows = sorted(
            prompt_rows,
            key=lambda r: (
                r["conversation_id"],
                -1 if r["sequence"] is None else r["sequence"],
                r["timestamp"],
                r["id"],
            ),
        )
        # Only these prompts' own responses: a turn is selected, not a conversation.
        response_rows = batched_in_query(
            conn,
            "SELECT conversation_id, id, parent_id FROM events "
            "WHERE kind = 'response' AND parent_id IN ({placeholders}) "
            f"ORDER BY parent_id, {event_order()}",
            [row["id"] for row in prompt_rows],
        )
    else:
        where = ("WHERE " + " AND ".join(conditions) + " AND ") if conditions else "WHERE "
        prompt_rows = conn.execute(
            f"SELECT conversation_id, id FROM events {where}kind = 'prompt' "
            f"ORDER BY conversation_id, {event_order()}",
            params,
        ).fetchall()
        # Every response of the matching conversations, parented or not: the
        # preamble's have no parent, which is why they cannot be found by prompt.
        response_rows = conn.execute(
            f"SELECT conversation_id, id, parent_id FROM events {where}kind = 'response' "
            f"ORDER BY conversation_id, {event_order()}",
            params,
        ).fetchall()

    prompts_by_conv: dict[str, list[str]] = {}
    for row in prompt_rows:
        prompts_by_conv.setdefault(row["conversation_id"], []).append(row["id"])
    responses_by_conv: dict[str, list[tuple[str, str | None]]] = {}
    for row in response_rows:
        responses_by_conv.setdefault(row["conversation_id"], []).append((row["id"], row["parent_id"]))

    turns: list[tuple[str, TurnSpan]] = []
    for conv_id in sorted(prompts_by_conv.keys() | responses_by_conv.keys()):
        for span in fold_turns(prompts_by_conv.get(conv_id, []), responses_by_conv.get(conv_id, [])):
            turns.append((conv_id, span))
    return _exchange_rows(conn, turns)


def fetch_turn_exchanges(
    conn: sqlite3.Connection,
    conversation_id: str,
    ordinals: Sequence[int],
    *,
    turns: Sequence[TurnSpan] | None = None,
) -> list[ExchangeRow]:
    """The text of the turns at ``ordinals`` of one conversation, in ordinal order.

    Ordinals past the end are skipped. This is how a window around a turn is
    read: by turn ordinal, the same numbering ``--at-turn`` and search positions use.
    A caller that already folded the conversation passes its ``turns`` so the
    transcript is not read and folded again.
    """
    if turns is None:
        turns = load_turns(conn, conversation_id)
    return _exchange_rows(conn, [(conversation_id, turns[o]) for o in sorted(set(ordinals)) if 0 <= o < len(turns)])


def fetch_prompt_response_texts(
    conn: sqlite3.Connection,
    prompt_ids: list[str],
) -> list[tuple[str, str, str]]:
    """Fetch prompt and response text for a list of prompt IDs.

    Returns list of (prompt_id, prompt_text, response_text) tuples,
    in the prompts' recorded order (``events.sequence``, else timestamp then id
    for legacy rows). Text values are stripped; missing text returns empty string.

    Note: Multiple responses per prompt are concatenated in recorded order.
    """
    exchanges = fetch_exchanges(conn, prompt_ids=prompt_ids)
    return [
        (ex.prompt_id, ex.prompt_text, ex.response_text)
        for ex in exchanges
        if ex.prompt_id is not None
    ]


def fetch_conversation_exchanges(
    conn: sqlite3.Connection,
    *,
    conversation_id: str | None = None,
    exclude_conversation_ids: set[str] | None = None,
) -> dict[str, list[dict]]:
    """Load turn text grouped by conversation, in recorded order.

    Each exchange is: {"text": str, "prompt_id": str | None, "event_ids": list[str]}
    where text is prompt_text + response_text concatenated and ``event_ids`` is the
    prompt id (none for a preamble turn) followed by every response event id in the
    turn (the widened source_ids the chunker records — the bridge that lets the hybrid
    engine map an FTS hit on prompt OR response text back to its covering chunk).

    Args:
        conn: Database connection.
        conversation_id: Filter to a single conversation.
        exclude_conversation_ids: Conversation IDs to exclude from results.

    If conversation_id is given, only loads that conversation's exchanges.
    Otherwise loads all conversations (expensive for large DBs).
    """
    exchanges = fetch_exchanges(
        conn,
        conversation_id=conversation_id,
        exclude_conversation_ids=exclude_conversation_ids,
    )

    result: dict[str, list[dict]] = {}
    for ex in exchanges:
        if not ex.prompt_text and not ex.response_text:  # pragma: no cover
            continue

        if ex.conversation_id not in result:
            result[ex.conversation_id] = []

        # Combine prompt and response text
        exchange_text = ""
        if ex.prompt_text:
            exchange_text = ex.prompt_text
        if ex.response_text:
            if exchange_text:
                exchange_text += "\n\n"
            exchange_text += ex.response_text

        result[ex.conversation_id].append({
            "text": exchange_text,
            "prompt_id": ex.prompt_id,
            # Prompt id stays first so consumers that anchor on source_ids[0] (turn
            # positioning) are unaffected; response ids follow. A preamble turn has
            # only response ids.
            "event_ids": [*([ex.prompt_id] if ex.prompt_id else []), *ex.response_ids],
        })

    return result


# The characters ``str.strip()`` removes (``str.isspace``), for SQLite's ``trim``.
_BLANK = "".join(c for c in map(chr, range(0x3001)) if c.isspace())


def conversations_without_exchange(conn: sqlite3.Connection, conversation_ids: Sequence[str]) -> set[str]:
    """Of ``conversation_ids``, those :func:`fetch_conversation_exchanges` yields nothing for.

    An exchange needs text: a ``text`` block on a prompt or a response that is not
    blank once stripped (every prompt and response belongs to a turn, so this is
    "no turn has text"). A conversation with no events, a prompt with no text and
    no answer, or only tool calls has nothing for the embedding chunker to make an
    exchange from, so ``siftd embed`` never places it however often it runs. One
    ``EXISTS`` per conversation, which stops at its first text block.
    """
    ids = list(dict.fromkeys(conversation_ids))
    with_text = batched_in_query(
        conn,
        "SELECT c.id FROM conversations c WHERE c.id IN ({placeholders}) AND EXISTS ("
        " SELECT 1 FROM events e JOIN event_content ec ON ec.event_id = e.id"
        " WHERE e.conversation_id = c.id AND e.kind IN ('prompt', 'response')"
        " AND ec.block_type = 'text' AND trim(json_extract(ec.content, '$.text'), ?) != '')",
        ids,
        suffix_params=(_BLANK,),
    )
    return set(ids) - {row[0] for row in with_text}


def fetch_conversation_fingerprints(conn: sqlite3.Connection) -> dict[str, str]:
    """Return a cheap staleness fingerprint per conversation.

    Fingerprint = ``"{event_count}:{max_event_timestamp}:{event_content_count}"``,
    plus ``":p{n}"`` when the conversation has ``n`` preamble responses (no parent
    prompt: see :mod:`siftd.storage.turns`). The event-content count catches
    block-level appends to existing events (ingest is INSERT-OR-IGNORE on both
    events and (event_id, block_index)), which an events-only fingerprint would
    miss. The preamble term is how an index built before the preamble was
    extracted is invalidated: those conversations alone acquire a new fingerprint
    and are re-indexed by the next incremental build, while every conversation
    without a preamble keeps its fingerprint (and its chunks) unchanged. One
    GROUP BY over ``events`` LEFT JOIN ``event_content``; the ``events.timestamp``
    column is the ingest-time ordering key (there is no ``events.created_at``).
    """
    rows = conn.execute(
        f"""
        SELECT e.conversation_id AS cid,
               COUNT(DISTINCT e.id) AS event_count,
               MAX(e.timestamp) AS max_ts,
               COUNT(ec.id) AS content_count,
               COUNT(DISTINCT CASE WHEN {PREAMBLE_RESPONSE_SQL} THEN e.id END) AS preamble_count
        FROM events e
        LEFT JOIN event_content ec ON ec.event_id = e.id
        GROUP BY e.conversation_id
        """
    ).fetchall()
    return {
        row["cid"]: (
            f"{row['event_count']}:{row['max_ts'] or ''}:{row['content_count']}"
            + (f":p{row['preamble_count']}" if row["preamble_count"] else "")
        )
        for row in rows
    }


# =============================================================================
# Conversation queries
# =============================================================================


def has_pricing_table(conn: sqlite3.Connection) -> bool:
    """Check if pricing table exists in database."""
    return table_exists(conn, "pricing")


def fetch_conversation_by_id_or_prefix(
    conn: sqlite3.Connection,
    conversation_id: str,
) -> dict | None:
    """Find conversation by exact ID or prefix match.

    Uses fetchone() — silently returns the first matching row when multiple
    conversations share a prefix. Callers passing a raw prefix (not yet
    resolved to a full ID) must pre-resolve via api.resolve_entity_id at the
    CLI boundary, which raises AmbiguousPrefix instead of silently first-matching.

    Returns dict with id, started_at, workspace or None if not found.
    """
    row = conn.execute(
        "SELECT c.id, c.started_at, w.path AS workspace "
        "FROM conversations c LEFT JOIN workspaces w ON w.id = c.workspace_id "
        "WHERE c.id = ? OR c.id LIKE ?",
        (conversation_id, f"{conversation_id}%"),
    ).fetchone()
    return dict(row) if row else None


def fetch_conversation_model(
    conn: sqlite3.Connection,
    conversation_id: str,
) -> str | None:
    """Get most frequently used model name for a conversation."""
    row = conn.execute(
        "SELECT m.name FROM events e "
        "JOIN event_response er ON er.event_id = e.id "
        "LEFT JOIN models m ON m.id = er.model_id "
        "WHERE e.conversation_id = ? AND e.kind = 'response' "
        "GROUP BY m.name ORDER BY COUNT(*) DESC, (m.name IS NULL), m.name LIMIT 1",
        (conversation_id,),
    ).fetchone()
    if (not row or row["name"] is None) and table_exists(conn, "conversation_model_usage"):
        return conn.execute(f"SELECT {fallback_session_model_sql('?')}", (conversation_id,)).fetchone()[0]
    return row["name"] if row else None


# COUNT(column) includes measured zeroes and skips NULLs. Use the native
# response columns before true_input_sql normalizes missing components.
_COVERAGE_COLUMNS = """
    COUNT(*) AS responses,
    COUNT(r.input_tokens) AS with_input,
    COUNT(r.output_tokens) AS with_output,
    COUNT(COALESCE(r.input_tokens, r.output_tokens)) AS with_tokens
"""


def _token_coverage(row: sqlite3.Row) -> ConversationTokenCoverage:
    return ConversationTokenCoverage(row["responses"], row["with_input"], row["with_output"], row["with_tokens"])


def fetch_conversation_token_coverage(
    conn: sqlite3.Connection, conversation_ids: Sequence[str],
) -> dict[str, ConversationTokenCoverage]:
    """Read coverage for a listing page, including responses committed before rollup."""
    rows = batched_in_query(
        conn, f"SELECT e.conversation_id, {_COVERAGE_COLUMNS} FROM events e "
        "JOIN event_response r ON r.event_id = e.id "
        "WHERE e.kind = 'response' AND e.conversation_id IN ({placeholders}) GROUP BY e.conversation_id",
        conversation_ids,
    )
    return {row["conversation_id"]: _token_coverage(row) for row in rows}


def fetch_conversation_token_totals(
    conn: sqlite3.Connection,
    conversation_id: str,
) -> tuple[int, int]:
    """Get total input and output tokens for a conversation.

    Returns (input_tokens, output_tokens). Input is the true total, cache included
    (:func:`~siftd.storage.sql_helpers.true_input_sql`), as on every aggregate.
    """
    inputs, outputs, _ = fetch_conversation_usage(conn, conversation_id)
    return inputs, outputs


def fetch_session_model_usage(conn: sqlite3.Connection, conversation_id: str) -> list[SessionModelUsage]:
    """The original per-model session counts, including unreported directions."""
    if not table_exists(conn, "conversation_model_usage"):
        return []
    rows = conn.execute("""
        SELECT m.raw_name AS model, u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_creation_tokens
        FROM conversation_model_usage u JOIN models m ON m.id = u.model_id
        WHERE u.conversation_id = ? ORDER BY m.raw_name
    """, (conversation_id,))
    return [SessionModelUsage(**dict(row)) for row in rows]


def fetch_conversation_usage(
    conn: sqlite3.Connection, conversation_id: str, *, session_usage: list[SessionModelUsage] | None = None,
) -> tuple[int, int, ConversationTokenCoverage]:
    """Whole-conversation totals and attribution coverage; turn totals remain response-only."""
    if session_usage is None:
        session_usage = fetch_session_model_usage(conn, conversation_id)
    if session_usage:
        row = conn.execute(f"""
            SELECT COALESCE(SUM(input_tokens), 0) AS input_tok, COALESCE(SUM(output_tokens), 0) AS output_tok,
                   SUM(responses) AS responses, SUM(with_input) AS with_input,
                   SUM(with_output) AS with_output, SUM(with_tokens) AS with_tokens
            FROM ({model_usage_sql('= ?1')})
        """, (conversation_id,)).fetchone()
        return row["input_tok"], row["output_tok"], _token_coverage(row)
    row = conn.execute(
        f"SELECT COALESCE(SUM({true_input_sql('r')}), 0) AS input_tok, "
        f"COALESCE(SUM(r.output_tokens), 0) AS output_tok, {_COVERAGE_COLUMNS} "
        f"FROM ({response_usage_sql('e.conversation_id = ?')}) r",
        (conversation_id,),
    ).fetchone()
    return row["input_tok"], row["output_tok"], _token_coverage(row)


def fetch_prompts_for_conversation(
    conn: sqlite3.Connection,
    conversation_id: str,
) -> list[sqlite3.Row]:
    """Fetch all prompts for a conversation, in recorded order."""
    return conn.execute(
        "SELECT id, timestamp FROM events WHERE conversation_id = ? AND kind = 'prompt' "
        f"ORDER BY {event_order()}",
        (conversation_id,),
    ).fetchall()


def fetch_prompt_text_content(
    conn: sqlite3.Connection,
    prompt_id: str,
) -> list[sqlite3.Row]:
    """Fetch text content blocks for a prompt."""
    return conn.execute(
        "SELECT content FROM event_content "
        "WHERE event_id = ? AND block_type = 'text' ORDER BY block_index",
        (prompt_id,),
    ).fetchall()


def fetch_prompt_text_contents(
    conn: sqlite3.Connection,
    prompt_ids: list[str],
) -> dict[str, list[sqlite3.Row]]:
    """Fetch text content blocks for multiple prompts, ordered by block_index.

    Returns dict mapping prompt_id to list of rows with content.
    """
    if not prompt_ids:
        return {}

    rows = batched_in_query(
        conn,
        "SELECT event_id AS prompt_id, content FROM event_content "
        "WHERE event_id IN ({placeholders}) "
        "AND block_type = 'text' "
        "ORDER BY event_id, block_index",
        prompt_ids,
    )

    result: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        result.setdefault(row["prompt_id"], []).append(row)
    return result


def _keep_opening(openings: dict[str, str], cid: str, raw: str | None, max_chars: int | None) -> None:
    """Collapse whitespace, cut to ``max_chars``, and keep the text if any is left."""
    text = " ".join(str(raw or "").split())
    if text:
        openings[cid] = text if max_chars is None or len(text) <= max_chars else text[: max_chars - 1].rstrip() + "…"


def fetch_opening_prompt_texts(
    conn: sqlite3.Connection,
    conversation_ids: list[str],
    *,
    max_chars: int | None = 240,
    read_chars: int | None = None,
) -> dict[str, str]:
    """Each conversation's opening: the text of its first prompt that has any.

    A listing's human handle. Whitespace is collapsed and the text cut to
    ``max_chars`` so a row carries a line, not a document. A conversation with
    no prompt text (a forked sub-agent, a prompt that is only injected
    instructions or an image) is absent.

    ``read_chars`` bounds how much of the block is read (default four times the
    cut). ``max_chars=None`` returns the whole read window, collapsed and uncut,
    for a caller that takes a harness's wrapping off before it cuts
    (``siftd.api.opening``): a long preamble would otherwise fill the cut.
    """
    if not conversation_ids:
        return {}
    if read_chars is None:
        read_chars = (max_chars or 240) * 4

    # Two steps. The first prompt of each conversation comes from events alone
    # (no content rows), then only that prompt's text blocks are read. A
    # conversation whose first prompt carries no text block falls back to the
    # per-conversation pick at the end, which looks past it to a later prompt.
    first_prompt = {
        row["cid"]: row["pid"]
        for row in batched_in_query(
            conn,
            "SELECT c.id AS cid, (SELECT f.id FROM events f"
            " WHERE f.conversation_id = c.id AND f.kind = 'prompt'"
            f" ORDER BY {event_order('f')} LIMIT 1) AS pid"
            " FROM conversations c WHERE c.id IN ({placeholders})",
            conversation_ids,
        )
        if row["pid"]
    }
    first_text: dict[str, str | None] = {}
    for row in batched_in_query(
        conn,
        "SELECT event_id, substr(json_extract(content, '$.text'), 1, ?) AS text FROM event_content"
        " WHERE event_id IN ({placeholders}) AND block_type = 'text'"
        " ORDER BY event_id, block_index",
        list(first_prompt.values()),
        # Read past the cut: leading whitespace collapses away below.
        prefix_params=(read_chars,),
    ):
        first_text.setdefault(row["event_id"], row["text"])

    openings: dict[str, str] = {}
    for cid, pid in first_prompt.items():
        if pid in first_text:
            _keep_opening(openings, cid, first_text[pid], max_chars)
    undecided = [cid for cid in conversation_ids if cid not in first_prompt or first_prompt[cid] not in first_text]
    # One pick per conversation: its earliest text block of any prompt, by the
    # canonical event order. The pick reads no JSON (block_type alone decides it),
    # so the only content parsed is the one block each conversation keeps. Asking
    # the question per prompt instead costs ~30x on a real archive.
    for row in batched_in_query(
        conn,
        "SELECT c.id AS conversation_id,"
        " (SELECT substr(json_extract(x.content, '$.text'), 1, ?) FROM event_content x"
        "   WHERE x.id = (SELECT ec.id FROM events f"
        "     JOIN event_content ec ON ec.event_id = f.id"
        "     WHERE f.conversation_id = c.id AND f.kind = 'prompt' AND ec.block_type = 'text'"
        f"     ORDER BY {event_order('f')}, ec.block_index LIMIT 1)) AS text"
        " FROM conversations c WHERE c.id IN ({placeholders})",
        undecided,
        prefix_params=(read_chars,),
    ) if undecided else ():
        _keep_opening(openings, row["conversation_id"], row["text"], max_chars)
    return openings


def fetch_harness_names(
    conn: sqlite3.Connection,
    conversation_ids: list[str],
) -> dict[str, str]:
    """Each conversation's harness: the name of the tool that produced it.

    The same ``harnesses.name`` the stats harness counts report
    (``claude_code``, ``codex_cli``, ...). A conversation whose harness row is
    missing is absent.
    """
    if not conversation_ids:
        return {}

    rows = batched_in_query(
        conn,
        "SELECT c.id AS conversation_id, h.name FROM conversations c"
        " JOIN harnesses h ON h.id = c.harness_id"
        " WHERE c.id IN ({placeholders})",
        conversation_ids,
    )
    return {row["conversation_id"]: row["name"] for row in rows if row["name"]}


def fetch_agent_attributes(
    conn: sqlite3.Connection,
    conversation_ids: list[str],
    *,
    description_chars: int = 200,
) -> dict[str, tuple[str | None, str | None]]:
    """Each sub-agent's ``(type, description)``, from its conversation attributes.

    ``subagent_type`` and ``agent_description`` are written at ingest from the
    Claude Code ``agent-<id>.meta.json`` sidecar (scope 'analyzer'). A
    conversation with neither is absent: top-level sessions, sub-agents of other
    harnesses (no adapter records a type for them), and historical sub-agents
    whose sidecar rotated off disk before ingest. The description is cut to
    ``description_chars`` with an ellipsis. Degrades to ``{}`` on a pre-v4
    database with no attributes table.
    """
    if not conversation_ids:
        return {}
    try:
        rows = batched_in_query(
            conn,
            "SELECT target_id, key,"
            " CASE WHEN key = 'agent_description' THEN substr(value, 1, ?) ELSE value END AS value"
            " FROM attributes"
            " WHERE target_kind = 'conversation' AND key IN ('subagent_type', 'agent_description')"
            " AND target_id IN ({placeholders})",
            conversation_ids,
            # One past the cut, so an overlong description is known to be cut.
            prefix_params=(description_chars + 1,),
        )
    except sqlite3.OperationalError:
        return {}
    found: dict[str, dict[str, str]] = {}
    for row in rows:
        found.setdefault(row["target_id"], {})[row["key"]] = row["value"]
    out: dict[str, tuple[str | None, str | None]] = {}
    for cid, attrs in found.items():
        description = attrs.get("agent_description")
        if description is not None:
            description = " ".join(description.split())
            if len(description) > description_chars:
                description = description[: description_chars - 1].rstrip() + "…"
        out[cid] = (attrs.get("subagent_type"), description or None)
    return out


def fetch_conversation_ends(
    conn: sqlite3.Connection,
    conversation_ids: list[str],
) -> dict[str, tuple[str | None, str | None]]:
    """Each conversation's ``(ended_at, branch)`` as stored.

    ``ended_at`` is the adapter's last timestamp for the session (NULL when the
    source states none); ``branch`` is the git branch the harness recorded, NULL
    when it records none.
    """
    if not conversation_ids:
        return {}
    rows = batched_in_query(
        conn,
        "SELECT id, ended_at, branch FROM conversations WHERE id IN ({placeholders})",
        conversation_ids,
    )
    return {row["id"]: (row["ended_at"], row["branch"] or None) for row in rows}


def fetch_tool_call_counts(
    conn: sqlite3.Connection,
    conversation_ids: list[str],
) -> dict[str, dict[str, tuple[int, int]]]:
    """Per conversation, ``{canonical tool name: (calls, failed calls)}``.

    The tool is ``tools.name`` (``shell.execute``, ``file.read``, ...), the
    canonical name every harness's raw tool name maps to; a call with no tool is
    ``unknown``. A failed call is one stored with status ``error``. A
    conversation with no tool calls is absent.
    """
    if not conversation_ids:
        return {}
    rows = batched_in_query(
        conn,
        "SELECT e.conversation_id, COALESCE(t.name, 'unknown') AS tool,"
        " COUNT(*) AS calls, SUM(etc.status = 'error') AS errors"
        " FROM events e JOIN event_tool_call etc ON etc.event_id = e.id"
        " LEFT JOIN tools t ON t.id = etc.tool_id"
        " WHERE e.kind = 'tool_call' AND e.conversation_id IN ({placeholders})"
        " GROUP BY e.conversation_id, tool",
        conversation_ids,
    )
    out: dict[str, dict[str, tuple[int, int]]] = {}
    for row in rows:
        out.setdefault(row["conversation_id"], {})[row["tool"]] = (row["calls"], row["errors"] or 0)
    return out


def fetch_tool_call_tag_counts(
    conn: sqlite3.Connection,
    conversation_ids: list[str],
) -> dict[str, dict[str, int]]:
    """Per conversation, ``{tag name: tool calls carrying it}``.

    Every tag assigned to a tool call of the conversation: the ``shell:*``
    categories ingest applies to shell commands, and any tag a person put on a
    call. A conversation with no tagged tool call is absent.
    """
    if not conversation_ids:
        return {}
    if len(conversation_ids) >= WHOLE_ARCHIVE_AT:
        # Most of an archive: walk the assignments once (their index finds the
        # tool-call events) instead of probing every event of every conversation
        # for a tag; rows outside the ask are dropped.
        wanted = set(conversation_ids)
        rows = [
            row for row in conn.execute(
                "SELECT e.conversation_id, tg.name, COUNT(*) AS n FROM tag_assignments ta"
                " CROSS JOIN events e ON e.id = ta.target_id JOIN tags tg ON tg.id = ta.tag_id"
                " WHERE ta.target_kind = 'tool_call' AND e.kind = 'tool_call'"
                " GROUP BY e.conversation_id, tg.name"
            )
            if row["conversation_id"] in wanted
        ]
    else:
        rows = batched_in_query(
            conn,
            "SELECT e.conversation_id, tg.name, COUNT(*) AS n"
            " FROM events e"
            " JOIN tag_assignments ta ON ta.target_kind = 'tool_call' AND ta.target_id = e.id"
            " JOIN tags tg ON tg.id = ta.tag_id"
            " WHERE e.kind = 'tool_call' AND e.conversation_id IN ({placeholders})"
            " GROUP BY e.conversation_id, tg.name",
            conversation_ids,
        )
    out: dict[str, dict[str, int]] = {}
    for row in rows:
        out.setdefault(row["conversation_id"], {})[row["name"]] = row["n"]
    return out


def fetch_responses_for_conversation(
    conn: sqlite3.Connection,
    conversation_id: str,
) -> list[sqlite3.Row]:
    """Fetch all responses for a conversation, in recorded order.

    ``input_tokens`` is the true total, cache included
    (:func:`~siftd.storage.sql_helpers.true_input_sql`), as on every aggregate.
    """
    return conn.execute(
        f"SELECT r.id, r.parent_id AS prompt_id, r.timestamp, {true_input_sql('r')} AS input_tokens,"
        " r.output_tokens"
        f" FROM ({response_usage_sql('e.conversation_id = ?')}) r ORDER BY {event_order('r')}",
        (conversation_id,),
    ).fetchall()


def fetch_response_text_content(
    conn: sqlite3.Connection,
    response_id: str,
) -> list[sqlite3.Row]:
    """Fetch text content blocks for a response."""
    return conn.execute(
        "SELECT content FROM event_content "
        "WHERE event_id = ? AND block_type = 'text' ORDER BY block_index",
        (response_id,),
    ).fetchall()


def fetch_tool_calls_for_conversation(
    conn: sqlite3.Connection,
    conversation_id: str,
    *,
    include_content: bool = False,
) -> list[sqlite3.Row]:
    """Fetch tool calls for a conversation with tool names.

    Args:
        conn: Database connection.
        conversation_id: Conversation ULID.
        include_content: If True, join content_blobs for tool result.
    """
    if include_content:
        return conn.execute(
            "SELECT e.id AS tool_call_id, e.parent_id AS response_id, "
            "e.external_id, t.name AS tool_name, "
            "etc.status, etc.input, cb.content AS result "
            "FROM events e "
            "JOIN event_tool_call etc ON etc.event_id = e.id "
            "LEFT JOIN tools t ON t.id = etc.tool_id "
            "LEFT JOIN content_blobs cb ON cb.hash = etc.result_hash "
            "WHERE e.conversation_id = ? AND e.kind = 'tool_call' "
            f"ORDER BY {event_order('e')}",
            (conversation_id,),
        ).fetchall()
    return conn.execute(
        "SELECT e.id AS tool_call_id, e.parent_id AS response_id, "
        "e.external_id, t.name AS tool_name, etc.status "
        "FROM events e "
        "JOIN event_tool_call etc ON etc.event_id = e.id "
        "LEFT JOIN tools t ON t.id = etc.tool_id "
        "WHERE e.conversation_id = ? AND e.kind = 'tool_call' "
        f"ORDER BY {event_order('e')}",
        (conversation_id,),
    ).fetchall()


def fetch_response_content_blocks(
    conn: sqlite3.Connection,
    response_ids: list[str],
    block_types: tuple[str, ...] | None = None,
) -> dict[str, list[sqlite3.Row]]:
    """Fetch all content blocks for responses, ordered by block_index.

    Returns dict mapping response_id to list of rows with
    id, block_type, content, and block_index. ``id`` is the block's own
    event_content ULID — the target_kind='block' tag address (WS8).
    """
    if not response_ids:
        return {}

    sql = (
        "SELECT id, event_id AS response_id, block_type, content, block_index "
        "FROM event_content "
        "WHERE event_id IN ({placeholders})"
    )
    if block_types:
        sql += " AND block_type IN (" + ",".join("?" * len(block_types)) + ")"
    sql += " ORDER BY event_id, block_index"
    rows = batched_in_query(
        conn, sql, response_ids, suffix_params=list(block_types or ()),
    )

    result: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        result.setdefault(row["response_id"], []).append(row)
    return result


def fetch_conversation_tags(
    conn: sqlite3.Connection,
    conversation_id: str,
) -> list[str]:
    """Fetch tag names for a conversation."""
    rows = conn.execute(
        "SELECT t.name FROM tag_assignments ta "
        "JOIN tags t ON t.id = ta.tag_id "
        "WHERE ta.target_kind = 'conversation' AND ta.target_id = ? ORDER BY t.name",
        (conversation_id,),
    ).fetchall()
    return [row["name"] for row in rows]


def fetch_tags_for_conversations(
    conn: sqlite3.Connection,
    conversation_ids: list[str],
) -> dict[str, list[str]]:
    """Bulk fetch tags for multiple conversations.

    Returns dict mapping conversation_id to list of tag names.
    """
    if not conversation_ids:
        return {}

    rows = batched_in_query(
        conn,
        "SELECT ta.target_id AS conversation_id, t.name "
        "FROM tag_assignments ta "
        "JOIN tags t ON t.id = ta.tag_id "
        "WHERE ta.target_kind = 'conversation' AND ta.target_id IN ({placeholders}) "
        "ORDER BY t.name",
        conversation_ids,
    )

    tags_by_conv: dict[str, list[str]] = {}
    for row in rows:
        tags_by_conv.setdefault(row["conversation_id"], []).append(row["name"])
    return tags_by_conv


# =============================================================================
# Stats queries
# =============================================================================

_COUNTABLE_TABLES = frozenset({
    "conversations",
    "prompts",    # counts events WHERE kind='prompt'
    "responses",  # counts events WHERE kind='response'
    "tool_calls", # counts events WHERE kind='tool_call'
    "harnesses",
    "workspaces",
    "tools",
    "models",
    "ingested_files",
})


#: The statistics sweep's three event-kind counts, and where the derived tier
#: carries them: one column per conversation in ``conversation_stats``. Summing
#: them is one pass over 21k rows instead of counting 1.8M event index entries.
_EVENT_KIND_COLUMNS = {
    "prompts": ("prompt_count", "prompt"),
    "responses": ("response_count", "response"),
    "tool_calls": ("tool_call_count", "tool_call"),
}


def _use_stats_rollups(conn: sqlite3.Connection, current: bool | None) -> bool:
    # A sweep shares one probe across its read transaction; standalone queries
    # check the flag themselves.
    return stats_rollups_current(conn) if current is None else current


def fetch_event_kind_counts(
    conn: sqlite3.Connection,
    *,
    names: Sequence[str] = tuple(_EVENT_KIND_COLUMNS),
    owner: str | None = None,
    rollups_current: bool | None = None,
) -> dict[str, int]:
    """Count requested event kinds in one pass, using raw events if necessary."""
    if not names or (owner and not has_conversation_owners_table(conn)):
        return dict.fromkeys(names, 0)
    params: tuple = (owner,) if owner else ()
    columns, kinds = zip(*(_EVENT_KIND_COLUMNS[name] for name in names), strict=True)
    if _use_stats_rollups(conn, rollups_current):
        available = {row[1] for row in conn.execute("PRAGMA table_info(conversation_stats)")}
        if available.issuperset(columns):
            where_sql = f" WHERE {owner_predicate('cs.conversation_id')}" if owner else ""
            sums = ", ".join(f"COALESCE(SUM(cs.{column}), 0)" for column in columns)
            row = conn.execute(f"SELECT {sums} FROM conversation_stats cs{where_sql}", params).fetchone()
            return dict(zip(names, row, strict=True))

    markers = ", ".join("?" for _ in kinds)
    owner_sql = f" AND {owner_predicate('e.conversation_id')}" if owner else ""
    counts = dict(conn.execute(
        f"SELECT e.kind, COUNT(*) FROM events e WHERE e.kind IN ({markers}){owner_sql} GROUP BY e.kind",
        (*kinds, *params),
    ).fetchall())
    return {name: counts.get(kind, 0) for name, kind in zip(names, kinds, strict=True)}


def fetch_table_count(
    conn: sqlite3.Connection,
    table_name: str,
    *,
    owner: str | None = None,
    rollups_current: bool | None = None,
) -> int:
    """Get a row count for a table, optionally scoped to an owner.

    When owner is provided, counts are computed in a tenant-safe way (e.g. distinct
    vocabulary "in use" vs total rows) to avoid leaking cross-tenant metadata.
    """
    if table_name not in _COUNTABLE_TABLES:
        raise ValueError(
            f"unknown table: {table_name!r}; allowed: {sorted(_COUNTABLE_TABLES)}"
        )
    if table_name in _EVENT_KIND_COLUMNS:
        return fetch_event_kind_counts(
            conn, names=(table_name,), owner=owner, rollups_current=rollups_current,
        )[table_name]
    if owner and not has_conversation_owners_table(conn):
        return 0
    if not owner:
        if table_name == "models":
            # Canonical grain: one logical model, not one raw spelling. Two
            # spellings of the same model (claude-haiku-4.5 / claude-haiku-4-5)
            # are one model here, matching the ledger's GROUP BY models.name.
            return conn.execute("SELECT COUNT(DISTINCT name) FROM models").fetchone()[0]
        return conn.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]

    if table_name == "conversations":
        return conn.execute(
            f"SELECT COUNT(*) FROM conversations c WHERE {owner_predicate('c.id')}",
            (owner,),
        ).fetchone()[0]
    if table_name == "harnesses":
        return conn.execute(
            f"SELECT COUNT(DISTINCT c.harness_id) FROM conversations c "
            f"WHERE c.harness_id IS NOT NULL AND {owner_predicate('c.id')}",
            (owner,),
        ).fetchone()[0]
    if table_name == "workspaces":
        return conn.execute(
            f"SELECT COUNT(DISTINCT c.workspace_id) FROM conversations c "
            f"WHERE c.workspace_id IS NOT NULL AND {owner_predicate('c.id')}",
            (owner,),
        ).fetchone()[0]
    if table_name == "tools":
        from siftd.storage.tool_usage import has_tool_usage_table

        if _use_stats_rollups(conn, rollups_current) and has_tool_usage_table(conn):
            # The derived projection knows which tools each conversation used;
            # asking it is a scan of one row per (conversation, tool) instead of a
            # join over every tool-call event the owner has.
            return conn.execute(
                f"SELECT COUNT(DISTINCT u.tool_id) FROM tool_usage_by_conv u "
                f"WHERE {owner_predicate('u.conversation_id')}",
                (owner,),
            ).fetchone()[0]
        return conn.execute(
            f"SELECT COUNT(DISTINCT etc.tool_id) FROM events e "
            f"JOIN event_tool_call etc ON etc.event_id = e.id "
            f"WHERE e.kind = 'tool_call' AND etc.tool_id IS NOT NULL "
            f"AND {owner_predicate('e.conversation_id')}",
            (owner,),
        ).fetchone()[0]
    if table_name == "models":
        return conn.execute(
            f"SELECT COUNT(DISTINCT m.name) FROM ({_owned_model_ids_sql(conn, rollups_current)}) ids "
            "JOIN models m ON m.id = ids.model_id",
            {"owner": owner},
        ).fetchone()[0]
    if table_name == "ingested_files":
        return conn.execute(
            f"SELECT COUNT(*) FROM ingested_files f WHERE {owner_predicate('f.conversation_id')}",
            (owner,),
        ).fetchone()[0]

    raise ValueError(f"no owner-scoped branch for table: {table_name!r}")  # pragma: no cover


def fetch_harnesses(conn: sqlite3.Connection, *, owner: str | None = None) -> list[sqlite3.Row]:
    """Fetch all harness records, optionally scoped to an owner."""
    if owner and not has_conversation_owners_table(conn):
        return []
    if owner:
        return conn.execute(
            f"SELECT DISTINCT h.name, h.source, h.log_format "
            f"FROM harnesses h "
            f"JOIN conversations c ON c.harness_id = h.id "
            f"WHERE {owner_predicate('c.id')} "
            f"ORDER BY h.name",
            (owner,),
        ).fetchall()
    return conn.execute("SELECT name, source, log_format FROM harnesses").fetchall()


# Workspace pins — per-owner UI preference state for the Workspaces head, an
# exact mirror of the tag_pins slice (storage.tags): lazy-ensured on write-open,
# guarded by has_workspace_pins_table on reads so a read-only open of an
# older DB degrades to "nothing pinned" rather than raising "no such table".
def ensure_workspace_pins_table(conn: sqlite3.Connection) -> None:
    """Create the per-owner workspace-pin table if absent. Idempotent.

    Same rationale as ``ensure_tag_pins_table``: pins are owner-scoped UI state
    and the ``workspaces`` table is global (no owner column). ``owner`` is stored
    as ``''`` for the unscoped/local case so the composite PRIMARY KEY de-dupes
    (SQLite treats NULLs as distinct). Ensured on every write-open; reads guard.
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS workspace_pins (
            owner         TEXT NOT NULL,
            workspace_id  TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
            pinned_at     TEXT NOT NULL,
            PRIMARY KEY (owner, workspace_id)
        )
        """
    )


def has_workspace_pins_table(conn: sqlite3.Connection) -> bool:
    """Return True if the workspace_pins table exists (created lazily on write-open)."""
    return table_exists(conn, "workspace_pins")


def workspace_exists(conn: sqlite3.Connection, workspace_id: str) -> bool:
    """Return True if a workspace with this ULID exists.

    The pin write guards on this so a bogus id is a clean no-op rather than a
    foreign-key violation (FK enforcement is on for normal opens).
    """
    return (
        conn.execute(
            "SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)
        ).fetchone()
        is not None
    )


def owner_participates_in_workspace(
    conn: sqlite3.Connection, owner: str, workspace_id: str
) -> bool:
    """Return True if ``owner`` has at least one conversation in this workspace.

    The owner-scoped analogue of :func:`workspace_exists`: the Workspaces list is
    owner-scoped (a workspace renders only where the owner participates), so the
    pin write guards on participation too — otherwise a crafted request could
    pin a workspace the owner can't see, stranding the pin until access changes.
    """
    if not has_conversation_owners_table(conn):
        return False
    return (
        conn.execute(
            f"SELECT 1 FROM conversations c"
            f" WHERE c.workspace_id = ? AND {owner_predicate('c.id')} LIMIT 1",
            (workspace_id, owner),
        ).fetchone()
        is not None
    )


def pin_workspace(
    conn: sqlite3.Connection,
    *,
    owner: str | None,
    workspace_id: str,
    pinned_at: str | None = None,
    commit: bool = False,
) -> bool:
    """Pin a workspace for an owner. Returns True if newly pinned, False if already pinned."""
    ensure_workspace_pins_table(conn)
    ts = pinned_at or datetime.now(UTC).isoformat()
    cur = conn.execute(
        "INSERT OR IGNORE INTO workspace_pins (owner, workspace_id, pinned_at) VALUES (?, ?, ?)",
        (owner or "", workspace_id, ts),
    )
    if commit:
        conn.commit()
    return cur.rowcount > 0


def unpin_workspace(
    conn: sqlite3.Connection,
    *,
    owner: str | None,
    workspace_id: str,
    commit: bool = False,
) -> bool:
    """Unpin a workspace for an owner. Returns True if a pin was removed."""
    if not has_workspace_pins_table(conn):
        return False
    cur = conn.execute(
        "DELETE FROM workspace_pins WHERE owner = ? AND workspace_id = ?",
        (owner or "", workspace_id),
    )
    if commit:
        conn.commit()
    return cur.rowcount > 0


# Workspace list sort → ORDER BY measure. Magnitude sorts (sessions/tokens/cost)
# also drive the render-layer bar; "recent" is the recency sort (no bar). The
# inner form orders the aggregate subquery (so LIMIT picks the right top-N), the
# outer form re-orders the final join; both DESC. tokens/cost need the usage
# columns, so they fall back to sessions when with_usage is off.
_WS_SORT_INNER = {
    "sessions": "convs",
    "recent": "last_activity",
    "tokens": "(inp + out)",
    "cost": "cost",
}
_WS_SORT_OUTER = {
    "sessions": "counts.convs",
    "recent": "counts.last_activity",
    "tokens": "(counts.inp + counts.out)",
    "cost": "counts.cost",
}
_WS_USAGE_SORTS = frozenset({"tokens", "cost"})


def fetch_top_workspaces(
    conn: sqlite3.Connection,
    limit: int = 10,
    *,
    owner: str | None = None,
    with_usage: bool = False,
    sort: str = "sessions",
) -> list[sqlite3.Row]:
    """Fetch workspaces with conversation counts and last activity.

    Uses subquery pattern: aggregate first on indexed column (workspace_id),
    then join only the top N rows with the workspaces table for paths.

    ``with_usage`` adds ``inp``/``out``/``cost`` columns from the rollup
    (``usage_by_conv_model``), aggregated at the *workspace_id* (ULID) grain so
    duplicate workspaces that share a git_remote stay distinct rows rather than
    collapsing the way the path-grouped dashboard mix does. Cost carries no
    COALESCE: a workspace with no priced usage sums to NULL → ``None``
    ("unknown"), never a fabricated $0. Default off keeps the query byte-identical
    for the name-only callers (the workspaces CLI listing, ``/meta``, the JSON
    master route) — it is the depth-gated enrichment the Workspaces view opts into.

    ``sort`` is one of ``sessions`` (default, conversation count), ``recent``
    (last activity), ``tokens``, or ``cost``; the token/cost sorts fall back to
    ``sessions`` when ``with_usage`` is off (those columns don't exist then).
    A ``pinned`` column (0/1) rides every row via a guarded LEFT JOIN on
    workspace_pins (owner-scoped), so the view can lift pinned workspaces into
    the head without a second query.
    """
    if owner and not has_conversation_owners_table(conn):
        return []
    if sort in _WS_USAGE_SORTS and not with_usage:
        sort = "sessions"
    inner_order = _WS_SORT_INNER.get(sort, "convs")
    outer_order = _WS_SORT_OUTER.get(sort, "counts.convs")
    owner_where = ""
    owner_params: tuple[object, ...] = ()
    join_type = "JOIN"
    if owner:
        join_type = "LEFT JOIN"
        owner_where = f"WHERE {owner_predicate('c.id')}"
        owner_params = (owner,)
    if with_usage:
        # COUNT(DISTINCT c.id) — the rollup LEFT JOIN fans each conversation by
        # model, so a plain COUNT(*) would overcount sessions; MAX/SUM are
        # fan-stable so last_activity and the token/cost sums stay correct.
        convs_expr = "COUNT(DISTINCT c.id)"
        usage_inner = (
            ", COALESCE(SUM(u.input_tokens), 0) AS inp"
            ", COALESCE(SUM(u.output_tokens), 0) AS out"
            ", SUM(u.cost) AS cost"
        )
        usage_join = "LEFT JOIN usage_by_conv_model u ON u.conversation_id = c.id"
        usage_outer = ", counts.inp, counts.out, counts.cost"
    else:
        convs_expr = "COUNT(*)"
        usage_inner = usage_join = usage_outer = ""
    # Guarded pin join (outer): a pinned column the view reads to seed the head.
    if has_workspace_pins_table(conn):
        pin_outer = ", (wp.workspace_id IS NOT NULL) AS pinned"
        pin_join = "LEFT JOIN workspace_pins wp ON wp.workspace_id = w.id AND wp.owner = ?"
        pin_params: tuple[object, ...] = (owner or "",)
    else:
        pin_outer = ", 0 AS pinned"
        pin_join = ""
        pin_params = ()
    return conn.execute(
        f"""
        SELECT w.id, w.path, w.git_remote, counts.convs, counts.last_activity{usage_outer}{pin_outer}
        FROM (
            SELECT
                c.workspace_id,
                {convs_expr} as convs,
                MAX(COALESCE(c.ended_at, c.started_at)) as last_activity{usage_inner}
            FROM conversations c
            {usage_join}
            {owner_where}
            GROUP BY c.workspace_id
            ORDER BY {inner_order} DESC
            LIMIT ?
        ) counts
        {join_type} workspaces w ON w.id = counts.workspace_id
        {pin_join}
        ORDER BY {outer_order} DESC
        """,
        (*owner_params, limit, *pin_params),
    ).fetchall()


def fetch_conversation_time_window(
    conn: sqlite3.Connection,
    *,
    owner: str | None = None,
) -> tuple[str | None, str | None]:
    """Fetch earliest and latest conversation start times, optionally scoped to an owner."""
    if owner and not has_conversation_owners_table(conn):
        return None, None
    sql = "SELECT MIN(started_at) AS earliest, MAX(started_at) AS latest FROM conversations c"
    params: tuple[object, ...] = ()
    if owner:
        sql += f" WHERE {owner_predicate('c.id')}"
        params = (owner,)
    row = conn.execute(sql, params).fetchone()
    # Aggregate queries always return a row; values are None on empty table
    return row["earliest"], row["latest"]


def fetch_harness_conversation_counts(
    conn: sqlite3.Connection,
    *,
    owner: str | None = None,
) -> list[sqlite3.Row]:
    """Fetch conversation counts per harness, optionally scoped to an owner."""
    if owner and not has_conversation_owners_table(conn):
        return []
    if owner:
        return conn.execute(
            f"""
            SELECT h.name, COUNT(c.id) AS conversations
            FROM harnesses h
            JOIN conversations c ON c.harness_id = h.id
            WHERE {owner_predicate('c.id')}
            GROUP BY h.id
            ORDER BY conversations DESC, h.name
            """,
            (owner,),
        ).fetchall()
    return conn.execute(
        """
        SELECT h.name, COUNT(c.id) AS conversations
        FROM harnesses h
        LEFT JOIN conversations c ON c.harness_id = h.id
        GROUP BY h.id
        ORDER BY conversations DESC, h.name
        """
    ).fetchall()


def fetch_top_conversation_tags(
    conn: sqlite3.Connection,
    limit: int = 5,
    *,
    owner: str | None = None,
) -> list[sqlite3.Row]:
    """Fetch top conversation tags by usage."""
    if owner and not has_conversation_owners_table(conn):
        return []
    where_clauses = ["ta.target_kind = 'conversation'"]
    params: list[object] = []
    if owner:
        where_clauses.append(owner_predicate("ta.target_id"))
        params.append(owner)
    params.append(limit)
    where_sql = "WHERE " + " AND ".join(where_clauses)
    return conn.execute(
        f"""
        SELECT t.name, COUNT(ta.id) AS count
        FROM tags t
        JOIN tag_assignments ta ON ta.tag_id = t.id
        {where_sql}
        GROUP BY t.id
        ORDER BY count DESC, t.name
        LIMIT ?
        """,
        params,
    ).fetchall()


def fetch_last_ingest_time(conn: sqlite3.Connection, *, owner: str | None = None) -> str | None:
    """Fetch the most recent ingest timestamp, optionally scoped to an owner."""
    if owner and not has_conversation_owners_table(conn):
        return None
    if not table_exists(conn, "ingested_files"):
        return None
    sql = "SELECT MAX(ingested_at) AS last_ingest FROM ingested_files f"
    params: tuple[object, ...] = ()
    if owner:
        sql += f" WHERE {owner_predicate('f.conversation_id')}"
        params = (owner,)
    row = conn.execute(sql, params).fetchone()
    # Aggregate queries always return a row; value is None on empty table
    return row["last_ingest"]


def _owned_model_ids_sql(conn: sqlite3.Connection, rollups_current: bool | None) -> str:
    """Model ids this owner's usage is attributed to, at the ledger's grain.

    Read from ``usage_by_conv_model`` — one row per (conversation, model, provider)
    that the rollup already maintains — plus ``conversation_model_usage`` (the
    session-billing snapshot, which can name a model no single response did). The
    event-table form this replaces joined every one of the owner's response events
    to ``event_response`` and deduplicated: 2.0 s warm for the anchor's owner, to
    list 80 names.

    The grain is the *billed* model, which is the same id the response selected
    unless a per-response billing attribute overrides it — and when it does, the
    ledger those numbers sit next to attributes the usage the same way
    (``get_usage_by_model`` also reads this table). On the production anchor the
    two forms resolve to identical (conversation, model) pairs; the test pins that.
    """
    owned = "IN (SELECT conversation_id FROM conversation_owners WHERE user_id = :owner)"
    from siftd.storage.usage_rollup import has_usage_by_conv_model_table

    if not (_use_stats_rollups(conn, rollups_current) and has_usage_by_conv_model_table(conn)):
        response_models = (
            "SELECT model_id FROM ("
            f"SELECT {usage_model_id_sql(correlated=True)} AS model_id FROM events e "
            f"JOIN event_response er ON er.event_id = e.id "
            f"WHERE e.kind = 'response' AND e.conversation_id {owned}"
            ") WHERE model_id IS NOT NULL"
        )
    else:
        response_models = (
            f"SELECT model_id FROM usage_by_conv_model WHERE model_id IS NOT NULL"
            f" AND conversation_id {owned}"
        )
    if table_exists(conn, "conversation_model_usage"):
        return f"{response_models} UNION ALL SELECT model_id FROM conversation_model_usage WHERE conversation_id {owned}"
    return response_models


def fetch_model_names(
    conn: sqlite3.Connection, *, owner: str | None = None, rollups_current: bool | None = None,
) -> list[str]:
    """Fetch model names at the v11 canonical grain, optionally scoped to an owner.

    Returns ``models.name`` (canonical) deduped, not ``raw_name`` (adapter spelling),
    so one logical model collapses its spellings into a single entry — matching the
    dashboard ledger archetype (``get_usage_by_model``). The model filter matches
    ``raw_name LIKE ? OR name LIKE ?`` (filters.py), so a canonical value still
    selects every raw spelling it subsumes.
    """
    if owner and not has_conversation_owners_table(conn):
        return []
    if owner:
        rows = conn.execute(
            f"SELECT DISTINCT COALESCE(m.name, m.raw_name, 'unknown') AS name "
            f"FROM ({_owned_model_ids_sql(conn, rollups_current)}) ids "
            "LEFT JOIN models m ON m.id = ids.model_id ORDER BY name",
            {"owner": owner},
        ).fetchall()
        return [row["name"] for row in rows if row["name"]]
    rows = conn.execute(
        "SELECT DISTINCT COALESCE(name, raw_name, 'unknown') AS name "
        "FROM models ORDER BY name"
    ).fetchall()
    return [row["name"] for row in rows if row["name"]]


def fetch_top_tools(
    conn: sqlite3.Connection,
    limit: int = 10,
    *,
    owner: str | None = None,
    rollups_current: bool | None = None,
) -> list[sqlite3.Row]:
    """Fetch tools by usage count, ordered by count desc.

    Reads ``tool_usage_by_conv`` — one row per (conversation, tool), maintained by
    the same delta as the usage rollups — so the answer is O(rows of that table),
    not a join over `events` × `event_tool_call`. On the production anchor that is
    25 ms warm instead of 610 ms, and 35 ms cold instead of 8.7 s; the scoped form
    is what makes the server's per-owner sweep cheap, because the owner filter is
    a conversation probe on a 60k-row table rather than on 690k tool-call events.

    Two aggregates rather than one grouped join, because they are different
    questions: unscoped is "across the corpus" (sum the table), scoped is "over
    this tenant's conversations" (sum the rows whose conversation they own).

    The aggregation subquery keeps the shape it had — aggregate, order, take the
    top N, then resolve names for those N — so the tools join stays small.
    """
    if owner and not has_conversation_owners_table(conn):
        return []
    from siftd.storage.tool_usage import has_tool_usage_table

    if not (_use_stats_rollups(conn, rollups_current) and has_tool_usage_table(conn)):
        return _fetch_top_tools_raw(conn, limit, owner=owner)

    where_sql = ""
    params: list[object] = [limit]
    if owner:
        where_sql = f" WHERE {owner_predicate('u.conversation_id')}"
        params = [owner, limit]
    return conn.execute(
        f"""
        SELECT t.name, counts.uses
        FROM (
            SELECT u.tool_id, SUM(u.uses) as uses
            FROM tool_usage_by_conv u{where_sql}
            GROUP BY u.tool_id
            ORDER BY uses DESC
            LIMIT ?
        ) counts
        JOIN tools t ON t.id = counts.tool_id
        ORDER BY counts.uses DESC
        """,
        params,
    ).fetchall()


def _fetch_top_tools_raw(
    conn: sqlite3.Connection,
    limit: int = 10,
    *,
    owner: str | None = None,
) -> list[sqlite3.Row]:
    """The pre-derived-table query: count tool calls out of the event tables.

    Used when the tool projection is absent or needs maintenance, and as the
    oracle the equivalence tests compare against.

    ``e.kind = 'tool_call'`` drops nothing today — a tool-call row exists only as
    the child of an event the one writer creates with that kind, and the child's FK
    makes the parent exist — but it is the predicate the derived table reproduces,
    so leaving it here keeps the two definitions visibly identical.
    """
    where_sql = "WHERE e.kind = 'tool_call' AND etc.tool_id IS NOT NULL"
    params: list[object] = [limit]
    if owner:
        where_sql += f" AND {owner_predicate('e.conversation_id')}"
        params = [owner, limit]
    return conn.execute(
        f"""
        SELECT t.name, counts.uses
        FROM (
            SELECT etc.tool_id, COUNT(*) as uses
            FROM events e JOIN event_tool_call etc ON etc.event_id = e.id
            {where_sql}
            GROUP BY etc.tool_id
            ORDER BY uses DESC
            LIMIT ?
        ) counts
        JOIN tools t ON t.id = counts.tool_id
        ORDER BY counts.uses DESC
        """,
        params,
    ).fetchall()


def _response_coverage_source(
    conn: sqlite3.Connection, rollups_current: bool | None, *, by_harness: bool = False,
) -> str:
    if _use_stats_rollups(conn, rollups_current):
        return "usage_by_conv_model"

    source = """
        SELECT e.conversation_id, 1 AS response_count,
               (er.input_tokens IS NOT NULL OR er.output_tokens IS NOT NULL) AS responses_with_tokens
        FROM events e JOIN event_response er ON er.event_id = e.id
        WHERE e.kind = 'response'
    """
    if by_harness and table_exists(conn, "conversation_model_usage"):
        # A harness can have session-level usage without any response events.
        # Include it with zero response coverage, as the rollup does.
        source += f"""
            UNION ALL SELECT conversation_id, 0, 0 FROM conversation_model_usage
            UNION ALL SELECT target_id, 0, 0 FROM attributes
            WHERE target_kind = 'conversation' AND scope = 'analyzer'
              AND key = '{UNALLOCATED_SESSION_USAGE_ATTRIBUTE}' AND json_valid(value)
        """
    return f"({source})"


def fetch_response_token_coverage(
    conn: sqlite3.Connection,
    *,
    owner: str | None = None,
    rollups_current: bool | None = None,
) -> tuple[int, int]:
    """Fetch total responses and count with any token usage, optionally scoped to an owner.

    Reads the ``usage_by_conv_model`` rollup (S3): ``response_count`` and
    ``responses_with_tokens`` are materialized from the same
    ``events JOIN event_response`` flatten this used to scan, so the totals are
    identical. If the rollup needs maintenance, count from the response facts.
    """
    if owner and not has_conversation_owners_table(conn):
        return 0, 0
    sql = (
        "SELECT COALESCE(SUM(response_count), 0) AS total, "
        "COALESCE(SUM(responses_with_tokens), 0) AS with_tokens "
        f"FROM {_response_coverage_source(conn, rollups_current)} u"
    )
    params: tuple[object, ...] = ()
    if owner:
        sql += f" WHERE {owner_predicate('u.conversation_id')}"
        params = (owner,)
    row = conn.execute(sql, params).fetchone()
    return row["total"], row["with_tokens"]


def fetch_token_coverage_by_harness(
    conn: sqlite3.Connection,
    *,
    owner: str | None = None,
    rollups_current: bool | None = None,
) -> list[sqlite3.Row]:
    """Fetch response token coverage grouped by harness, optionally scoped to an owner.

    Reads the ``usage_by_conv_model`` rollup (S3), joined up to the harness via
    ``conversations.harness_id``.  The INNER JOINs to ``conversations`` and
    ``harnesses`` mirror the pre-rollup query, so responses on harness-less
    conversations are dropped identically. Reads the raw facts when the
    rollup needs maintenance.
    """
    if owner and not has_conversation_owners_table(conn):
        return []
    extra_where = ""
    params: tuple[object, ...] = ()
    if owner:
        extra_where = f"WHERE {owner_predicate('u.conversation_id')}"
        params = (owner,)
    return conn.execute(
        f"""
        SELECT h.name AS harness,
               COALESCE(SUM(u.response_count), 0) AS responses,
               COALESCE(SUM(u.responses_with_tokens), 0) AS with_tokens
        FROM {_response_coverage_source(conn, rollups_current, by_harness=True)} u
        JOIN conversations c ON c.id = u.conversation_id
        JOIN harnesses h ON h.id = c.harness_id
        {extra_where}
        GROUP BY h.name
        ORDER BY responses DESC
        """,
        params,
    ).fetchall()

def fetch_all_conversation_ids(conn: sqlite3.Connection) -> list[str]:
    """Fetch all conversation IDs."""
    rows = conn.execute("SELECT id FROM conversations").fetchall()
    return [row["id"] for row in rows]


# =============================================================================
# Search queries
# =============================================================================


def fetch_conversation_timestamps(
    conn: sqlite3.Connection,
    conversation_ids: list[str],
) -> dict[str, str]:
    """Fetch started_at timestamps for conversations.

    Returns dict mapping conversation_id to started_at (or empty string).
    """
    if not conversation_ids:
        return {}

    rows = batched_in_query(
        conn,
        "SELECT id, started_at FROM conversations WHERE id IN ({placeholders})",
        conversation_ids,
    )
    return {row["id"]: row["started_at"] or "" for row in rows}


def fetch_prompt_timestamps(
    conn: sqlite3.Connection,
    prompt_ids: list[str],
) -> dict[str, str]:
    """Fetch timestamps for prompts.

    Returns dict mapping prompt_id to timestamp (or empty string).
    """
    if not prompt_ids:
        return {}

    rows = batched_in_query(
        conn,
        "SELECT id, timestamp FROM events WHERE kind = 'prompt' AND id IN ({placeholders})",
        prompt_ids,
    )
    return {row["id"]: row["timestamp"] or "" for row in rows}
