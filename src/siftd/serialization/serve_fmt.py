"""Serve format — JSON serialization for serve route dispatch.

This module is the serve-side equivalent of output/json_fmt.py.
REST routes can serialize results independently of the presentation formatters.

Render methods match the format protocol interface: render_{name}(result, fidelity).
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from painted import Fidelity


def serialize_caveats(findings: list[Any]) -> list[dict]:
    """Serialize caveat Findings to JSON-ready dicts for the wire envelope.

    Mirrors the shape output/json_fmt emits (``asdict(finding)``) so the HTTP
    and CLI ``--json`` caveat envelopes agree. Lives here, not in serve/, so
    the serve layer never reaches for dataclasses.asdict directly.
    """
    return [f if isinstance(f, dict) else dataclasses.asdict(f) for f in findings]


def render_stats(stats: Any, fidelity: Fidelity) -> dict:
    """Serialize DatabaseStats to JSON-safe dict."""
    from siftd.serialization.stats import serialize_stats

    return serialize_stats(stats)


def render_economy(report: Any, fidelity: Fidelity) -> dict:
    """Serialize an EconomyReport (``GET /api/v1/stats/economy``) to JSON-safe dict."""
    from siftd.serialization.stats import serialize_economy_report

    return serialize_economy_report(report)


def render_atlas(atlas: Any, fidelity: Fidelity) -> dict:
    """Serialize the survey sheet (``GET /api/v1/atlas``) to a JSON-safe dict."""
    from siftd.serialization.atlas import serialize_atlas

    return serialize_atlas(atlas)


def render_related(related: Any, fidelity: Fidelity) -> dict:
    """Serialize a conversation's related neighbours (``GET /api/v1/conversations/{id}/related``)."""
    from siftd.serialization.atlas import serialize_related

    return serialize_related(related)


def render_files(result: Any, fidelity: Fidelity) -> dict:
    """Serialize a conversation's files (``GET /api/v1/conversations/{id}/files``)."""
    from siftd.serialization.files import serialize_conversation_files

    return serialize_conversation_files(result)


def render_workspaces(rows: list, fidelity: Fidelity) -> dict:
    """Serialize workspace rows to JSON-safe dict."""
    return {
        "workspaces": [
            {
                "id": r["id"],
                "path": r["path"],
                "git_remote": r["git_remote"],
                "conversations": r["convs"],
                "last_activity": r["last_activity"],
            }
            for r in rows
        ]
    }


def render_workspace_detail(detail: Any, fidelity: Fidelity) -> dict:
    """Serialize a WorkspaceDetail to a JSON-safe dict.

    The workspace is identified by its ULID ``id``; ``model_mix`` is the
    by-model breakdown within the workspace (GroupUsage rows) and ``recent``
    reuses the conversation-list serializer.
    """
    from siftd.serialization.conversations import serialize_conversation_list

    return {
        "id": detail.id,
        "path": detail.path,
        "git_remote": detail.git_remote,
        "sessions": detail.sessions,
        "input_tokens": detail.input_tokens,
        "output_tokens": detail.output_tokens,
        "cost": detail.cost,
        "model_mix": [dataclasses.asdict(g) for g in detail.model_mix],
        "recent": serialize_conversation_list(detail.recent),
        "cadence": [dataclasses.asdict(b) for b in detail.cadence],
        "tags": [{"name": name, "count": n} for name, n in detail.tags],
    }


def render_tags(tags: list, fidelity: Fidelity) -> dict:
    """Serialize TagInfo list to JSON-safe dict."""
    return {
        "tags": [
            t if isinstance(t, dict) else dataclasses.asdict(t)
            for t in tags
        ]
    }


def render_search(result: Any, fidelity: Fidelity, **context: Any) -> dict:
    """Serialize a :class:`SearchView` to the serve/REST envelope.

    Branches on the view shape (mirroring ``output/json_fmt`` so a REST consumer
    sees the same repertoire ``siftd search --json`` does), and carries
    ``tier1``/``tier2`` (thread), ``n_skipped`` (``--around`` filter) and
    ``empty_reason`` so the delegated CLI reconstructs a render-identical
    ``SearchView`` via :func:`siftd.api.deserialize.deserialize_search_view`.

    context keys:
        mode: str — resolved engine that ran ("fts"/"semantic"/"hybrid").
        view: str — fallback shape when a bare list is passed (the SearchView's
            own ``view`` is authoritative).
    """
    from siftd.domain.search_types import as_search_view
    from siftd.serialization.search import search_result_rows

    sv = as_search_view(result, view=context.get("view", "chunks"))
    # ``executed_mode`` (set when the engine degraded hybrid/semantic → fts at
    # runtime) is authoritative for the wire ``mode`` — the pre-resolved
    # render_context mode is fixed before execution and would misreport a degrade.
    count, rows = search_result_rows(sv, for_delegation=True)
    return {
        "mode": getattr(sv, "executed_mode", None) or context.get("mode"),
        "view": sv.view,
        "n_skipped": sv.n_skipped,
        "empty_reason": sv.empty_reason,
        "result_count": count,
        **rows,
    }


def render_export(conversations: list, fidelity: Fidelity) -> dict:
    """Serialize exported conversations to JSON-safe dict.

    Legacy export shape — returns the list of conversation dicts. Used by the
    pre-Phase-C export route which dispatched through ``export_conversations``.
    """
    from siftd.serialization.conversations import serialize_conversation_detail

    return {
        "conversations": [serialize_conversation_detail(c) for c in conversations],
    }


def render_export_artifact(artifact: Any, fidelity: Fidelity) -> dict:
    """Serialize an ``ExportArtifact`` to JSON-safe dict.

    Used by the format-aware export route which dispatches through
    ``export_document`` and returns a fully-rendered artifact (markdown or
    JSON content already in ``.content``). The CLI delegation client
    reconstructs the dataclass via
    :func:`siftd.api.deserialize.deserialize_export_artifact`.
    """
    return {
        "content": artifact.content,
        "media_type": artifact.media_type,
        "filename": artifact.filename,
        "count": artifact.count,
    }


def render_detail(detail: Any, fidelity: Fidelity) -> dict:
    """Serialize ConversationDetail to JSON-safe dict."""
    from siftd.serialization.conversations import serialize_conversation_detail

    if detail is None:
        return {"error": "conversation not found"}
    return {"conversation": serialize_conversation_detail(detail)}


def render_list(summaries: list, fidelity: Fidelity) -> dict:
    """Serialize conversation list to JSON-safe dict.

    A list asked for as ids only (``"ids"`` in ``fidelity.visible``) is just the ids.
    """
    from siftd.serialization.conversations import serialize_conversation_list

    if "ids" in getattr(fidelity, "visible", ()):
        return {"conversations": [{"id": c.id} for c in summaries]}
    return {"conversations": serialize_conversation_list(summaries)}
