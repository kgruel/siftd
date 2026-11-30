"""Canonical JSON serialization for conversation objects.

Defines the single source of truth for how conversations are serialized
to JSON-safe dicts. Field names here are the API contract.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from painted import Fidelity

    from siftd.api.conversations import ConversationDetail, ConversationSummary


def serialize_conversation_summary(conv: ConversationSummary) -> dict[str, Any]:
    """Serialize a ConversationSummary to a JSON-safe dict."""
    d = {
        "id": conv.id,
        "workspace": conv.workspace_path,
        "model": conv.model,
        "started_at": conv.started_at,
        "prompts": conv.prompt_count,
        "responses": conv.response_count,
        "tokens": conv.total_tokens,
        "cost": conv.cost,
        "tags": conv.tags,
    }
    if (coverage := getattr(conv, "token_coverage", None)) is not None:
        d["token_coverage"] = asdict(coverage)
    owner = getattr(conv, "owner", None)
    if owner is not None:
        d["owner"] = owner
    # Carried only when true, so a conversation without a preamble keeps the
    # payload it always had; "prompts" still counts prompt events.
    if getattr(conv, "has_preamble", False):
        d["preamble"] = True
    # Present only when the caller asked for it (?visible=opening) and the
    # conversation has prompt text; the default payload is unchanged.
    if (opening := getattr(conv, "opening", None)) is not None:
        d["opening"] = opening
    # Likewise only on request (?visible=harness) and when the harness is known.
    if (harness := getattr(conv, "harness", None)) is not None:
        d["harness"] = harness
    if (lineage := getattr(conv, "lineage", None)) is not None:
        d.update(serialize_lineage(lineage))
    if (timing := getattr(conv, "timing", None)) is not None:
        d.update(serialize_timing(timing))
    if (economy := getattr(conv, "economy", None)) is not None:
        d.update(serialize_economy(economy))
    return d


def serialize_lineage(lineage: Any) -> dict[str, Any]:
    """``?visible=lineage``: sparse, a key only when known.

    ``parent_id`` (the sub-agent parent), ``agent_type``, ``agent_description``,
    and ``links`` (every parent edge as ``{"kind", "parent_id"}``, containment
    first, ``parent_id`` null for a parent that is not stored). A top-level
    conversation with no edge carries none of them.
    """
    d: dict[str, Any] = {}
    for key in ("parent_id", "agent_type", "agent_description"):
        if (value := getattr(lineage, key, None)) is not None:
            d[key] = value
    if links := getattr(lineage, "links", None):
        d["links"] = [{"kind": link.kind, "parent_id": link.parent_id} for link in links]
    return d


def serialize_timing(timing: Any) -> dict[str, Any]:
    """``?visible=timing``: ``ended_at`` and ``branch`` when known; the counts always."""
    d: dict[str, Any] = {}
    if (ended_at := getattr(timing, "ended_at", None)) is not None:
        d["ended_at"] = ended_at
    if (branch := getattr(timing, "branch", None)) is not None:
        d["branch"] = branch
    d["error_count"] = timing.error_count
    d["tool_calls"] = dict(timing.tool_calls)
    d["tool_errors"] = dict(timing.tool_errors)
    d["tool_tags"] = dict(timing.tool_tags)
    return d


# Every key always present under ?visible=economy, null when unknown, so a client
# can sum any subset without a missing-key branch.
_ECONOMY_KEYS = (
    "input_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "cache_creation_5m_tokens",
    "cache_creation_1h_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cost_uncached_input",
    "cost_cache_read",
    "cost_cache_write",
    "cost_output",
    "cache_dividend",
)


def serialize_economy(economy: Any) -> dict[str, Any]:
    """``?visible=economy``: every key, null when unknown (see ConversationEconomy)."""
    return {key: getattr(economy, key, None) for key in _ECONOMY_KEYS}


def serialize_conversation_list(conversations: list[ConversationSummary]) -> list[dict[str, Any]]:
    """Serialize a list of ConversationSummary objects."""
    return [serialize_conversation_summary(c) for c in conversations]


def serialize_conversation_detail(
    detail: ConversationDetail | Any,
    *,
    fidelity: Fidelity | None = None,
) -> dict[str, Any]:
    """Serialize a ConversationDetail to a JSON-safe dict.

    Includes full turn data with narrative blocks via JsonEmitter.
    Fidelity controls which blocks are included (thinking, tools, etc.).
    Default fidelity includes everything.
    """
    from painted import Fidelity as _Fidelity

    from siftd.serialization.narrative import JsonEmitter, walk_narrative

    if fidelity is None:
        # API default: include everything
        fidelity = _Fidelity(visible=frozenset({"text", "thinking", "tools"}))

    total_tokens = getattr(detail, "total_tokens", None)
    if total_tokens is None:
        total_tokens = (
            getattr(detail, "total_input_tokens", 0)
            + getattr(detail, "total_output_tokens", 0)
        )

    # ?visible=metrics also tags each tool_call block with its calls' element tags.
    metrics = getattr(detail, "turn_metrics", None)
    event_tags = getattr(detail, "event_tags", None) or {}

    turns_data = []
    for turn in detail.turns:
        emitter = JsonEmitter()
        narrative = getattr(turn, "narrative", [])
        walk_narrative(narrative, emitter, fidelity=fidelity)
        if metrics is not None:
            _tag_tool_call_blocks(emitter.blocks, narrative, event_tags)

        turn_dict: dict[str, Any] = {
            "timestamp": getattr(turn, "timestamp", None),
            "prompt": getattr(turn, "prompt_text", None),
            "narrative": emitter.blocks,
            "tokens": {
                "input": getattr(turn, "total_input_tokens", 0),
                "output": getattr(turn, "total_output_tokens", 0),
            },
        }
        prompt_id = getattr(turn, "prompt_id", None)
        if prompt_id:
            turn_dict["prompt_id"] = prompt_id
        response_ids = getattr(turn, "response_ids", None) or []
        if response_ids:
            turn_dict["response_ids"] = list(response_ids)
        tool_call_ids = getattr(turn, "tool_call_ids", None) or []
        if tool_call_ids:
            turn_dict["tool_call_ids"] = list(tool_call_ids)
        # The turn before the first prompt has no "prompt"/"prompt_id"; say so
        # explicitly rather than leaving a consumer to infer it from their absence.
        if getattr(turn, "preamble", False):
            turn_dict["preamble"] = True
            continued_from = getattr(turn, "continued_from", None)
            if continued_from:
                turn_dict["continued_from"] = continued_from
        turns_data.append(turn_dict)

    result = {
        "id": detail.id,
        "workspace": detail.workspace_path,
        "model": detail.model,
        "started_at": detail.started_at,
        "tags": detail.tags,
        "total_tokens": total_tokens,
        "cost": getattr(detail, "cost", None),
        "turns": turns_data,
    }
    if (coverage := getattr(detail, "token_coverage", None)) is not None:
        result["token_coverage"] = asdict(coverage)
    if session_usage := getattr(detail, "session_usage", None):
        result["session_usage"] = [asdict(u) for u in session_usage]
    if hasattr(detail, "total_input_tokens") and hasattr(detail, "total_output_tokens"):
        result["total_input_tokens"] = detail.total_input_tokens
        result["total_output_tokens"] = detail.total_output_tokens
    # Only on request (?visible=lineage), sparse as on the listing row.
    if (lineage := getattr(detail, "lineage", None)) is not None:
        result.update(serialize_lineage(lineage))
    # Only on request (?visible=metrics): one row per turn of the whole fold.
    if metrics is not None:
        result["turn_metrics"] = serialize_turn_metrics(metrics)
    return result


def _tag_tool_call_blocks(blocks: list[dict], narrative: list, event_tags: dict) -> None:
    """Give each emitted ``tool_call`` block ``tags``: the element tags of the calls it stands for.

    The walker emits one ``tool_call`` block per tool-call entry, in narrative
    order, so the two sequences pair up one to one. A collapsed run (``count`` >
    1) carries the union of its calls' tags. Sorted names; empty when untagged.
    """
    entries = [
        tc
        for block in narrative
        if getattr(block, "block_type", None) == "tool_calls"
        for tc in getattr(block, "tool_calls", [])
    ]
    emitted = [b for b in blocks if b.get("type") == "tool_call"]
    if len(entries) != len(emitted):
        return  # tool calls were summarized, not emitted one by one
    for block, entry in zip(emitted, entries, strict=True):
        ids = getattr(entry, "member_ids", ()) or (
            (entry.tool_call_id,) if getattr(entry, "tool_call_id", None) else ()
        )
        block["tags"] = sorted({
            name for cid in ids for name, kind in event_tags.get(cid, ()) if kind == "tool_call"
        })


_TURN_METRIC_KEYS = (
    "turn", "started_at", "ended_at", "duration_ms", "responses", "input_tokens", "output_tokens",
    "cache_read_tokens", "cache_creation_tokens", "context_tokens", "cost", "cumulative_cost",
    "cumulative_tokens", "models", "tool_calls", "tool_errors", "tool_tags",
)


def serialize_turn_metrics(metrics: Any) -> dict[str, Any]:
    """``?visible=metrics``: ``{"cost_basis", "rows"}``, every key in every row, null when unmeasured."""
    return {
        "cost_basis": metrics.cost_basis,
        "rows": [{key: getattr(row, key) for key in _TURN_METRIC_KEYS} for row in metrics.rows],
    }
