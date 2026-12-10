"""Public facade for the disposable index builder: full rebuild, incremental update, and live tag mutations."""

from __future__ import annotations

from pathlib import Path

from ftsvec import Embedder

from siftd.index import rebuild as idx_rebuild
from siftd.index import update as idx_update
from siftd.index.rebuild import RebuildResult
from siftd.index.schema import finalize_and_swap_index
from siftd.index.stamp import FOLD_VERSION
from siftd.index.tagmut import apply_tag_mutation

__all__ = [
    "FOLD_VERSION",
    "RebuildResult",
    "apply_tag_mutation",
    "finalize_and_swap_index",
    "rebuild_index",
    "update_index",
]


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
    incremental: bool = False,
) -> RebuildResult:
    """Rebuild the disposable SQLite index from durable inputs (or update incrementally when ``incremental=True``)."""
    if incremental:
        return update_index(
            index_path=index_path,
            vault_dir=vault_dir,
            annotations_dir=annotations_dir,
            legacy_db=legacy_db,
            vectors_dir=vectors_dir,
            embedder=embedder,
            default_owner=default_owner,
            build_atlas=build_atlas,
        )
    return idx_rebuild.rebuild_index(
        index_path=index_path,
        vault_dir=vault_dir,
        annotations_dir=annotations_dir,
        legacy_db=legacy_db,
        vectors_dir=vectors_dir,
        embedder=embedder,
        default_owner=default_owner,
        build_atlas=build_atlas,
        swap=finalize_and_swap_index,
        fold_version=FOLD_VERSION,
    )


def update_index(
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
    """Incrementally update ``index_path`` in place, falling back to full rebuild on global invalidation."""
    return idx_update.update_index(
        index_path=index_path,
        vault_dir=vault_dir,
        annotations_dir=annotations_dir,
        legacy_db=legacy_db,
        vectors_dir=vectors_dir,
        embedder=embedder,
        default_owner=default_owner,
        build_atlas=build_atlas,
        swap=finalize_and_swap_index,
        fold_version=FOLD_VERSION,
    )
