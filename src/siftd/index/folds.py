"""Pure folds over decoded ``harnesslog.tree.Conversation`` trees.

Computes:
- Session catalog aggregates (whole numbers + UTC Z instants)
- Derived ``shell:*`` tags from tool calls (never persisted in ``annotations.jsonl``)
- ``opening`` snippet, tool/error rollups, touched ``files``, per-turn ``turn_metrics``
- Cache-aware ``economy`` and per-model usage via :mod:`siftd.pricing`
- ``ftsvec.Unit`` and ``ftsvec.Chunk`` projections for search + embeddings
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ftsvec import Chunk, Unit
from harnesslog import SessionKey
from harnesslog.tree import Conversation

from siftd.pricing import PricingTable


@dataclass(frozen=True)
class FoldedSession:
    """Pure, deterministic derived projection of one conversation ready for index insertion."""

    session_id: str
    canonical_ref: str
    catalog: dict[str, Any]
    economy: dict[str, Any]
    model_usage: tuple[dict[str, Any], ...]
    tools: tuple[dict[str, Any], ...]
    tool_tags: tuple[dict[str, Any], ...]
    files: tuple[dict[str, Any], ...]
    turn_metrics: tuple[dict[str, Any], ...]
    events: tuple[dict[str, Any], ...]
    event_content: tuple[dict[str, Any], ...]
    links: tuple[dict[str, Any], ...]
    derived_tags: tuple[str, ...]
    search_units: tuple[Unit, ...]
    search_chunks: tuple[Chunk, ...]


def fold_conversation(
    conv: Conversation,
    *,
    harness: str,
    harness_source: str | None,
    pricing: PricingTable,
    path_key: SessionKey | None = None,
    source_kind: str = "vault",
    source_device: str | None = None,
    source_ref: str | None = None,
    cache_key: str | None = None,
    git_remote: str | None = None,
    fallback_branch: str | None = None,
    erased_lines: int = 0,
    capture_refs: dict[tuple[str, int], str] | None = None,
    event_legacy_ids: dict[tuple[str, int], str] | None = None,
) -> FoldedSession:
    """Fold one decoded :class:`Conversation` into all index tables + ftsvec inputs."""
    raise NotImplementedError("Stage 1 index worker")
