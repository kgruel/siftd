"""Sync inbox — stage received payloads for deferred merge.

The inbox decouples payload delivery from processing. A push sender gets
a fast ACK after the payload is staged; the merge happens later via
``process_inbox()``.

Staged payloads live as SQLite files in ``paths.inbox_dir()`` and are
tracked in the ``sync_inbox`` table of the target database.
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

from siftd.storage.sql_helpers import table_exists
from siftd.storage.sqlite import open_database


def stage_payload(
    payload_path: Path,
    db_path: Path,
    *,
    source_host: str | None = None,
    user_id: str | None = None,
    push_id: str | None = None,
) -> dict:
    """Move a push payload into the inbox and record it in sync_inbox.

    ``user_id`` is the pushing identity; it is persisted and replayed into the
    owner-partitioned merge at process time, so a deferred (staged) push is
    owner-scoped exactly like the synchronous path. Without it a staged push
    would merge unscoped and bypass the multi-tenant write-IDOR guard.

    Returns a dict with ``id`` and ``status`` suitable for JSON response.
    """
    from siftd.paths import inbox_dir

    inbox = inbox_dir()
    inbox.mkdir(parents=True, exist_ok=True)

    from siftd.ids import ulid

    payload_id = ulid()
    inbox_payload_path = inbox / f"{payload_id}.db"
    size_bytes = payload_path.stat().st_size

    shutil.move(str(payload_path), str(inbox_payload_path))

    conn = open_database(db_path)
    try:
        conn.execute(
            """INSERT INTO sync_inbox
               (id, received_at, status, source_host, size_bytes, user_id, push_id)
               VALUES (?, ?, 'staged', ?, ?, ?, ?)""",
            (payload_id, datetime.now(UTC).isoformat(), source_host,
             size_bytes, user_id, push_id),
        )
        conn.commit()
    except Exception:
        inbox_payload_path.unlink(missing_ok=True)
        raise
    finally:
        conn.close()

    return {"id": payload_id, "status": "staged"}


# Rows stuck in 'processing' longer than this are considered stale
# (crashed worker) and eligible for reclaim.
STALE_PROCESSING_MINUTES = 5


def process_inbox(db_path: Path) -> list[dict]:
    """Merge all staged inbox payloads into the target database.

    Also reclaims rows stuck in ``processing`` for longer than
    :data:`STALE_PROCESSING_MINUTES` (crashed worker recovery).

    Returns a list of per-payload result dicts with ``id``, ``status``,
    ``conversations`` (on success), or ``error`` (on failure).
    """
    from siftd.paths import inbox_dir

    inbox = inbox_dir()
    conn = open_database(db_path)
    try:
        # Reclaim stale processing rows back to staged
        cutoff = (
            datetime.now(UTC) - timedelta(minutes=STALE_PROCESSING_MINUTES)
        ).isoformat()
        conn.execute(
            """UPDATE sync_inbox
               SET status = 'staged', processing_started_at = NULL
               WHERE status = 'processing'
                 AND processing_started_at IS NOT NULL
                 AND processing_started_at < ?""",
            (cutoff,),
        )
        conn.commit()

        rows = conn.execute(
            "SELECT id, user_id, push_id FROM sync_inbox "
            "WHERE status = 'staged' ORDER BY received_at",
        ).fetchall()
    finally:
        conn.close()

    results: list[dict] = []
    for payload_id, user_id, push_id in rows:
        payload_path = inbox / f"{payload_id}.db"
        result = _process_one(
            db_path, payload_id, payload_path, user_id=user_id, push_id=push_id,
        )
        results.append(result)

    return results


def _process_one(
    db_path: Path,
    payload_id: str,
    payload_path: Path,
    *,
    user_id: str | None = None,
    push_id: str | None = None,
) -> dict:
    """Process a single staged payload. Returns a result dict.

    ``user_id``/``push_id`` carry the original pusher identity (persisted at
    stage time) into the owner-partitioned merge, so a deferred push is
    owner-scoped exactly like the synchronous receive path.
    """
    now = datetime.now(UTC).isoformat()

    # Atomically claim staged payload (avoid double-processing with concurrent processors).
    conn = open_database(db_path)
    try:
        cur = conn.execute(
            """UPDATE sync_inbox
               SET status = 'processing', processing_started_at = ?,
                   processed_at = NULL, error = NULL, conversations = NULL
               WHERE id = ? AND status = 'staged'""",
            (now, payload_id),
        )
        conn.commit()
    finally:
        conn.close()

    if cur.rowcount == 0:
        return {"id": payload_id, "status": "skipped"}

    if not payload_path.exists():
        _update_status(db_path, payload_id, "error", now,
                       error="Staged file missing")
        return {"id": payload_id, "status": "error",
                "error": "Staged file missing"}

    try:
        from siftd.api.receive import receive_database

        result = receive_database(
            payload_path, db_path,
            user_id=user_id, push_id=push_id,
        )
        conversations = result.get("conversations", 0)

        _update_status(db_path, payload_id, "done", now,
                       conversations=conversations)

        # Clean up staged file
        payload_path.unlink(missing_ok=True)

        return {"id": payload_id, "status": "done",
                "conversations": conversations}
    except Exception as e:
        _update_status(db_path, payload_id, "error", now, error=str(e))
        return {"id": payload_id, "status": "error", "error": str(e)}


def _update_status(
    db_path: Path,
    payload_id: str,
    status: str,
    processed_at: str | None = None,
    *,
    error: str | None = None,
    conversations: int | None = None,
) -> None:
    """Update a sync_inbox row."""
    conn = open_database(db_path)
    try:
        conn.execute(
            """UPDATE sync_inbox
               SET status = ?, processed_at = ?, error = ?, conversations = ?
               WHERE id = ?""",
            (status, processed_at, error, conversations, payload_id),
        )
        conn.commit()
    finally:
        conn.close()


def get_inbox_status(db_path: Path) -> dict:
    """Return inbox status summary.

    Returns dict with ``pending``, ``total``, and optionally ``last``
    (the most recent entry).
    """
    if not db_path.exists():
        return {"pending": 0, "total": 0}

    conn = open_database(db_path, read_only=True, auto_upgrade=False)
    try:
        if not table_exists(conn, "sync_inbox"):
            return {"pending": 0, "total": 0}
        pending = conn.execute(
            "SELECT COUNT(*) FROM sync_inbox WHERE status IN ('staged', 'processing')",
        ).fetchone()[0]
        total = conn.execute(
            "SELECT COUNT(*) FROM sync_inbox",
        ).fetchone()[0]

        last_row = conn.execute(
            """SELECT id, received_at, processed_at, status, error,
                      size_bytes, conversations
               FROM sync_inbox ORDER BY received_at DESC LIMIT 1""",
        ).fetchone()
    finally:
        conn.close()

    result: dict = {"pending": pending, "total": total}
    if last_row:
        result["last"] = {
            "id": last_row[0],
            "received_at": last_row[1],
            "processed_at": last_row[2],
            "status": last_row[3],
            "error": last_row[4],
            "size_bytes": last_row[5],
            "conversations": last_row[6],
        }
    return result
