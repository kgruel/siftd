"""Session management API for siftd.

Exposes live session registration and pending tag operations to CLI.
"""

import os
import sqlite3
from pathlib import Path

from siftd.paths import db_path as _default_db_path
from siftd.paths import session_id_file as _session_id_file
from siftd.storage.sessions import (
    DISCARDABLE_KIND,
    PendingTagRecovery,
    UnresolvedKind,
)
from siftd.storage.sessions import (
    find_active_session as _find_active_session,
)
from siftd.storage.sessions import (
    is_session_registered as _is_session_registered,
)
from siftd.storage.sessions import (
    queue_tag as _queue_tag,
)
from siftd.storage.sessions import (
    recover_pending_tags as _recover_pending_tags,
)
from siftd.storage.sessions import (
    register_session as _register_session,
)
from siftd.storage.sqlite import open_database as _open_database

__all__ = [
    "DISCARDABLE_KIND",
    "PendingTagRecovery",
    "UnresolvedKind",
    "detect_current_session",
    "find_active_session",
    "is_session_registered",
    "queue_tag",
    "recover_pending_tags",
    "register_session",
]


def detect_current_session(
    workspace_path: str | None = None,
    *,
    db: Path | None = None,
) -> str | None:
    """Return the active session ID for a workspace, or None.

    Checks two sources:
    1. Session ID file (~/.local/state/siftd/sessions/<hash>/session-id)
    2. Active sessions table in the database (fallback)
    """
    resolved_workspace = str(Path(workspace_path or os.getcwd()).resolve())

    sid_file = _session_id_file(resolved_workspace)
    if sid_file.exists():
        session_id = sid_file.read_text().strip()
        if session_id:
            return session_id

    target_db = db if db is not None else _default_db_path()
    try:
        if target_db.exists():
            conn = _open_database(target_db, read_only=True)
            try:
                session_id = _find_active_session(conn, resolved_workspace)
                if session_id:
                    return session_id
            finally:
                conn.close()
    except Exception:
        pass

    return None


def register_session(
    conn: sqlite3.Connection,
    harness_session_id: str,
    adapter_name: str,
    workspace_path: str | None = None,
    *,
    commit: bool = False,
) -> str:
    """Upsert into active_sessions. Returns harness_session_id."""
    return _register_session(conn, harness_session_id, adapter_name, workspace_path, commit=commit)


def queue_tag(
    conn: sqlite3.Connection,
    harness_session_id: str,
    tag_name: str,
    *,
    entity_type: str = "conversation",
    exchange_index: int | None = None,
    last_marker: str | None = None,
    commit: bool = False,
) -> str | None:
    """Insert into pending_tags. Returns ULID or None if duplicate.

    last_marker (one of 'last_prompt', 'last_response', 'last_exchange',
    'last_tool_call') defers target resolution to ingest time, when the
    most-recent event of the matching kind is selected.
    """
    return _queue_tag(
        conn,
        harness_session_id,
        tag_name,
        entity_type=entity_type,
        exchange_index=exchange_index,
        last_marker=last_marker,
        commit=commit,
    )


def find_active_session(
    conn: sqlite3.Connection,
    workspace_path: str,
) -> str | None:
    """Find most recent active session for a workspace path."""
    return _find_active_session(conn, workspace_path)


def is_session_registered(
    conn: sqlite3.Connection,
    harness_session_id: str,
) -> bool:
    """Check if session exists in active_sessions."""
    return _is_session_registered(conn, harness_session_id)


def recover_pending_tags(
    conn: sqlite3.Connection,
    *,
    max_age_hours: int = 48,
    discard_unresolved: bool = False,
    commit: bool = False,
) -> PendingTagRecovery:
    """Apply queued session tags whose session has already been ingested.

    Prunes stale session registrations, applies every orphaned pending tag
    that resolves to an ingested conversation (consuming its queue row), and
    reports the ones that don't. Unresolved rows are kept unless
    ``discard_unresolved`` is set.
    """
    return _recover_pending_tags(
        conn,
        max_age_hours=max_age_hours,
        discard_unresolved=discard_unresolved,
        commit=commit,
    )
