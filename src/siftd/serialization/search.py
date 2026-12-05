"""Shared JSON projections for search results and delegated search views."""

from typing import Any

from siftd.domain.search_types import ScoreBreakdown, SearchView


def _file_ref(ref: Any, *, for_delegation: bool) -> dict:
    """A wire caller may already have serialized its file references."""
    if for_delegation and isinstance(ref, dict):
        return ref
    return {
        "basename": ref.basename,
        "path": ref.path,
        "op": ref.op,
        "content_length": len(ref.content) if ref.content else 0,
    }


def _chunk(r: dict, *, for_delegation: bool) -> dict:
    chunk: dict[str, Any] = {
        "conversation_id": r.get("conversation_id"),
        "score": round(r.get("score", 0.0), 4),
        "chunk_type": r.get("chunk_type", ""),
        "text": r.get("text", ""),
        "conversation": {
            "started_at": r.get("_started_at"),
            "workspace": r.get("_workspace"),
        },
        "chunk_id": r.get("chunk_id"),
        "source_ids": r.get("source_ids", []),
        "turn_index": r.get("turn_index"),
    }
    if r.get("event_id") is not None:
        chunk["event_id"] = r.get("event_id")
    breakdown = r.get("breakdown")
    if isinstance(breakdown, ScoreBreakdown):
        chunk["breakdown"] = breakdown.to_dict()

    file_refs = r.get("file_refs")
    if file_refs:
        chunk["file_refs"] = [_file_ref(ref, for_delegation=for_delegation) for ref in file_refs]

    if not for_delegation:
        return chunk

    chunk["display_label"] = r.get("display_label", "")
    if r.get("tags"):
        chunk["tags"] = r["tags"]
    exchanges = r.get("_exchanges")
    if exchanges:
        chunk["exchanges"] = [list(ex) for ex in exchanges]

    context_window = r.get("_context")
    if context_window:
        chunk["context"] = [list(c) for c in context_window]

    return chunk


def _compact_chunk(r: dict) -> dict:
    """Compact chunk projection keeping every match addressable within budget."""
    compact: dict[str, Any] = {
        "conversation_id": r.get("conversation_id"),
        "score": round(r.get("score") or 0.0, 4),
        "turn_index": r.get("turn_index"),
        "text": (r.get("text") or "")[:200],
    }
    if r.get("event_id") is not None:
        compact["event_id"] = r.get("event_id")
    return compact


def _conversation(r: dict) -> dict:
    """Serialize one conversations-view aggregate render-dict to wire shape."""
    return {
        "conversation_id": r.get("conversation_id"),
        "max_score": round(r.get("max_score", 0.0), 4),
        "mean_score": round(r.get("mean_score", 0.0), 4),
        "chunk_count": r.get("chunk_count", 0),
        "started_at": r.get("_started_at"),
        "workspace": r.get("_workspace"),
        "best_excerpt": r.get("best_excerpt", ""),
    }


def _compact_conversation(r: dict) -> dict:
    """Compact aggregate-view projection keeping every conversation addressable."""
    return {
        "conversation_id": r.get("conversation_id"),
        "max_score": round(r.get("max_score") or 0.0, 4),
        "best_excerpt": (r.get("best_excerpt") or "")[:200],
    }


def search_result_rows(
    view: SearchView, *, for_delegation: bool = False, compact: bool = False
) -> tuple[int, dict[str, list[dict]]]:
    """Return the result count and named row lists for a search envelope.

    Delegated clients also need the data for rendering thread and context views.
    Each surface owns its envelope metadata.
    """
    if view.view == "conversations":
        project_conv = _compact_conversation if compact else _conversation
        return len(view.results), {"results": [project_conv(r) for r in view.results]}

    def chunks(results: list[dict]) -> list[dict]:
        if compact:
            return [_compact_chunk(r) for r in results]
        return [_chunk(r, for_delegation=for_delegation) for r in results]

    if view.view == "thread":
        first = chunks(view.tier1 or [])
        second = chunks(view.tier2 or [])
        return len(first) + len(second), {"tier1": first, "tier2": second}

    return len(view.results), {"results": chunks(view.results)}
