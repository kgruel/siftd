"""JSON output format — renders conversations as structured JSON.

Selected via --json flag. Serializes the full data model.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from painted import Fidelity

FORMATTER_INTERFACE_VERSION = 1
name = "json"
media_type = "application/json"


def render_detail(result: Any, fidelity: Fidelity, **context: Any) -> dict:
    """Render conversation detail as a dict.

    Args:
        result: ConversationDetail object, or raw turns list (backward compat).

    Returns a dict (not a JSON string) so callers can compose
    (e.g. wrapping multiple conversations in an array for export).
    Caller serializes with json.dumps().
    """
    from siftd.serialization.conversations import serialize_conversation_detail

    if hasattr(result, "turns"):
        detail = result
        turns = context.get("turns", detail.turns)
    else:
        turns = result
        detail = context.get("detail")
    if detail is not None:
        return serialize_conversation_detail(detail, fidelity=fidelity)

    # Fallback for cases where only turns are provided (no detail object)
    from siftd.serialization.narrative import JsonEmitter, walk_narrative

    turns_data = []
    for turn in turns:
        emitter = JsonEmitter()
        narrative = getattr(turn, "narrative", [])
        walk_narrative(narrative, emitter, fidelity=fidelity)

        turns_data.append({
            "timestamp": getattr(turn, "timestamp", None),
            "prompt": getattr(turn, "prompt_text", None),
            "narrative": emitter.blocks,
            "tokens": {
                "input": getattr(turn, "total_input_tokens", 0),
                "output": getattr(turn, "total_output_tokens", 0),
            },
        })

    return {"turns": turns_data}


def render_list(summaries: list, fidelity: Fidelity, **context: Any) -> str:
    """Render conversation list as a JSON envelope.

    Shape (always): ``{"result": [...summaries...], "caveats": [...]}``.
    The envelope is unconditional — empty caveats render as ``[]`` —
    so downstream pipelines don't have to branch on shape. This is a
    one-time break from the prior bare-array shape; consumers that
    used ``siftd query --json | jq '.[]'`` should switch to ``.result[]``.

    Context keys:
        caveats: list[Finding] — threaded from dispatch.
    """
    import json
    from dataclasses import asdict

    from siftd.serialization.conversations import serialize_conversation_list

    caveats = context.get("caveats") or []
    envelope = {
        "result": serialize_conversation_list(summaries),
        "caveats": [asdict(c) for c in caveats],
    }
    return json.dumps(envelope, indent=2)


def render_search(result: Any, fidelity: Fidelity, **context: Any) -> dict:
    """Render a :class:`SearchView` as a dict (caller serializes).

    The positional argument is a ``SearchView`` (a bare list of render-dicts is
    tolerated and wrapped as a chunks view). The view shape and the thread
    ``tier1``/``tier2`` split ride the SearchView itself; ``context`` carries
    only the input-context framing:

        query: str — the search query
        mode: str — resolved search engine that ran: "fts", "semantic", or "hybrid"
        caveats: list[Finding] — threaded from dispatch; serialized as
            ``"caveats": [...]`` in the envelope (empty list when absent).
    """
    from dataclasses import asdict
    from datetime import UTC, datetime

    from siftd.domain.search_types import as_search_view
    from siftd.serialization.search import search_result_rows

    sv = as_search_view(result, view=context.get("view", "chunks"))
    query = context.get("query", "")
    view = sv.view
    mode = context.get("mode")  # resolved engine; None only for legacy callers
    caveats = context.get("caveats") or []

    count, rows = search_result_rows(sv)
    return {
        "query": query,
        "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "mode": mode,
        "view": view,
        "result_count": count,
        "caveats": [asdict(c) for c in caveats],
        **rows,
    }


def render_stats(stats: Any, fidelity: Fidelity, **context: Any) -> dict:
    """Render database stats as a dict."""
    from siftd.serialization.stats import serialize_stats

    return serialize_stats(stats)


def render_workspaces(rows: list, fidelity: Fidelity, **context: Any) -> dict:
    """Render workspace list as a dict."""
    from siftd.serialization.serve_fmt import render_workspaces as _impl

    return _impl(rows, fidelity)


def render_tags(tags: list, fidelity: Fidelity, **context: Any) -> dict:
    """Render tag list as a dict."""
    from siftd.serialization.serve_fmt import render_tags as _impl

    return _impl(tags, fidelity)
