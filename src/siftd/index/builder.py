"""Disposable index builder: vault + legacy v16 DB + annotations -> staged DB + atomic swap."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ftsvec import Embedder

from siftd.annotations import AnnotationState


@dataclass(frozen=True)
class RebuildResult:
    """Summary returned by :func:`rebuild_index`."""

    index_path: Path
    sessions_indexed: int
    from_vault: int
    from_legacy: int
    annotations_applied: int
    embedded_chunks: int = 0
    atlas_status: str = "no_index"


def rebuild_index(
    *,
    index_path: Path,
    vault_dir: Path | None = None,
    annotations_dir: Path | None = None,
    legacy_db: Path | None = None,
    vectors_dir: Path | None = None,
    embedder: Embedder | None = None,
    default_owner: str | None = None,
    build_atlas: bool = True,
) -> RebuildResult:
    """Rebuild the disposable SQLite index from durable inputs and swap it atomically."""
    raise NotImplementedError("Stage 1 index worker")


def apply_tag_mutation(
    *,
    index_path: Path,
    annotations_dir: Path,
    device: str,
    actor: str,
    action: str,
    tags: Sequence[str] = (),
    entity_id: str | None = None,
    old_name: str | None = None,
    new_name: str | None = None,
    tag_name: str | None = None,
    owner: str | None = None,
    state: AnnotationState | None = None,
) -> dict[str, object]:
    """Durably append annotation event(s) to ``<device>.jsonl`` and update live index under lock."""
    raise NotImplementedError("Stage 1 index worker")
