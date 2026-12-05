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
    return d


def serialize_conversation_list(conversations: list[ConversationSummary]) -> list[dict[str, Any]]:
    """Serialize a list of ConversationSummary objects."""
    return [serialize_conversation_summary(c) for c in conversations]


def serialize_conversation_detail(
    detail: ConversationDetail | Any,
    *,
    fidelity: Fidelity | None = None,
    chars: int | None = None,
) -> dict[str, Any]:
    """Serialize a ConversationDetail to a JSON-safe dict.

    Includes full turn data with narrative blocks via JsonEmitter.
    Fidelity controls which blocks are included (thinking, tools, etc.).
    Default fidelity includes everything. When *chars* is provided, text
    fields are previewed to *chars* and ``truncated`` is set if any changed.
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

    turns_data: list[dict[str, Any]] = []
    for turn in detail.turns:
        emitter = JsonEmitter()
        narrative = getattr(turn, "narrative", [])
        walk_narrative(narrative, emitter, fidelity=fidelity)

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

    result: dict[str, Any] = {
        "id": detail.id,
        "workspace": detail.workspace_path,
        "model": detail.model,
        "started_at": detail.started_at,
        "tags": list(detail.tags),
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
    if (turn_window := getattr(detail, "turn_window", None)) is not None:
        window_start, total_turns = turn_window
        result["window"] = {
            "start": window_start if detail.turns else None,
            "end": window_start + len(detail.turns) - 1 if detail.turns else None,
            "total_turns": total_turns,
        }
    if chars is not None and chars > 0:
        from siftd.serialization.narrative import preview_fields

        records = (record for turn in turns_data for record in (turn, *turn["narrative"]))
        preview_fields(result, records, chars)
    return result
