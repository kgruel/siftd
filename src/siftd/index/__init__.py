"""Disposable SQLite index domain: schema, pure folds, rebuild/swap, and query API."""

from __future__ import annotations

from siftd.index._db import NewerIndexError, StoresGoneError
from siftd.index.embedder import (
    EMBEDDER_BACKENDS,
    EmbedderConfigError,
    EmbedderExtraMissingError,
    SearchEmbedder,
    resolve_embedder,
    resolve_search_embedder,
)
from siftd.index.folds import FoldedSession, fold_conversation
from siftd.index.query import IndexBusyError, IndexUnavailableError, resolve_session_id
from siftd.index.rebuild import RebuildResult, rebuild_index
from siftd.index.schema import (
    INDEX_SCHEMA_VERSION,
    NotAnIndexError,
    ensure_index_schema,
    finalize_and_swap_index,
    index_write_lock,
    is_hot_journal_error,
    open_index_ro,
    open_index_rw,
    open_staging_index,
    read_schema_version,
    recover_hot_journal,
    refuse_early,
)
from siftd.index.stamp import FOLD_VERSION
from siftd.index.tagmut import apply_tag_mutation
from siftd.index.update import require_stores, update_index

__all__ = [
    "EMBEDDER_BACKENDS",
    "FOLD_VERSION",
    "INDEX_SCHEMA_VERSION",
    "EmbedderConfigError",
    "EmbedderExtraMissingError",
    "FoldedSession",
    "IndexBusyError",
    "IndexUnavailableError",
    "NewerIndexError",
    "NotAnIndexError",
    "RebuildResult",
    "SearchEmbedder",
    "StoresGoneError",
    "apply_tag_mutation",
    "ensure_index_schema",
    "finalize_and_swap_index",
    "fold_conversation",
    "index_write_lock",
    "is_hot_journal_error",
    "open_index_ro",
    "open_index_rw",
    "open_staging_index",
    "read_schema_version",
    "rebuild_index",
    "recover_hot_journal",
    "refuse_early",
    "require_stores",
    "resolve_embedder",
    "resolve_search_embedder",
    "resolve_session_id",
    "update_index",
]
