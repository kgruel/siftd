"""Disposable SQLite index domain: schema, pure folds, rebuild/swap, and query API."""

from __future__ import annotations

from siftd.index.builder import FOLD_VERSION, RebuildResult, apply_tag_mutation, rebuild_index, update_index
from siftd.index.folds import FoldedSession, fold_conversation
from siftd.index.query import IndexBusyError, IndexUnavailableError, resolve_session_id
from siftd.index.schema import (
    INDEX_SCHEMA_VERSION,
    ensure_index_schema,
    finalize_and_swap_index,
    index_write_lock,
    is_hot_journal_error,
    open_index_ro,
    open_index_rw,
    open_staging_index,
    read_schema_version,
    recover_hot_journal,
)

__all__ = [
    "FOLD_VERSION",
    "INDEX_SCHEMA_VERSION",
    "FoldedSession",
    "IndexBusyError",
    "IndexUnavailableError",
    "RebuildResult",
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
    "resolve_session_id",
    "update_index",
]
