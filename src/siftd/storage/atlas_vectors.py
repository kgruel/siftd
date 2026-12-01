"""What the atlas and related conversations ask of the embeddings index besides its vectors.

The vectors themselves come from the index's loaded matrix
(:func:`siftd.storage.embeddings.conversation_vectors`, the reader search
uses). This module holds the cheap probes around it: the index's identity, whether
its chunks can be read, a content fingerprint that says when to read again, each
conversation's indexed state, and the text of a conversation's first chunks.

What it assumes about the index, and nothing more: a ``chunks`` table with
``conversation_id``, ``chunk_type``, ``text`` and ``embedding`` columns, where
``embedding`` is a little-endian float32 blob of ``index_meta.dimension``
values, and optionally ``index_meta`` keys (``built_at``, ``backend``,
``model``, ``dimension``, ``schema_version``) and an ``indexed_state`` table
(``conversation_id``, ``fingerprint``, ``indexed_at``). The schema version is
reported, never required: a v2 index not yet upgraded by ``siftd embed`` reads
as one that has been.
"""

from __future__ import annotations

import sqlite3

from siftd.storage.sql_helpers import table_exists

_REQUIRED_COLUMNS = frozenset({"conversation_id", "chunk_type", "embedding", "text"})

#: The unary ``+`` keeps ``idx_chunks_type`` out of the plan: with it, SQLite walks
#: every chunk of the type in rowid order to find one conversation's (measured: about
#: ten minutes for 2,000 lookups on a 455,838-chunk index, against milliseconds).
CHUNK_HEADS_SQL = (
    "SELECT text FROM chunks WHERE conversation_id = ? AND +chunk_type = ? ORDER BY rowid LIMIT ?"
)


def index_meta(conn: sqlite3.Connection) -> dict[str, str]:
    """The identity keys of the index (``built_at``, ``backend``, ``model``, ``dimension``, ``schema_version``)."""
    if not table_exists(conn, "index_meta"):
        return {}
    return {
        row[0]: row[1]
        for row in conn.execute(
            "SELECT key, value FROM index_meta"
            " WHERE key IN ('built_at', 'backend', 'model', 'dimension', 'schema_version')"
        )
    }


def chunks_readable(conn: sqlite3.Connection) -> bool:
    """True when ``chunks`` has the columns this module reads and its vectors have the stated width."""
    if not table_exists(conn, "chunks"):
        return False
    columns = {row[1] for row in conn.execute("PRAGMA table_info(chunks)")}
    if not _REQUIRED_COLUMNS <= columns:
        return False
    row = conn.execute("SELECT length(embedding) FROM chunks WHERE embedding IS NOT NULL LIMIT 1").fetchone()
    dimension = index_meta(conn).get("dimension")
    if row is None or not dimension:
        return True
    try:
        return int(row[0]) == 4 * int(dimension)
    except (TypeError, ValueError):
        return False


def has_chunks(conn: sqlite3.Connection) -> bool:
    """True when the index holds at least one vector."""
    return conn.execute("SELECT 1 FROM chunks WHERE embedding IS NOT NULL LIMIT 1").fetchone() is not None


def index_fingerprint(conn: sqlite3.Connection) -> tuple:
    """What the index holds, read in well under a millisecond; it changes whenever the content does.

    The identity keys, the count and latest ``indexed_at`` of ``indexed_state``,
    and the last chunk ``rowid``. Keyed on content, not on the file's mtime:
    the index is in WAL mode, so the main file's mtime lags its commits.
    """
    meta = index_meta(conn)
    if table_exists(conn, "indexed_state"):
        state = tuple(conn.execute("SELECT COUNT(*), MAX(indexed_at) FROM indexed_state").fetchone())
    else:
        state = (None, None)
    last_chunk = conn.execute("SELECT MAX(rowid) FROM chunks").fetchone()[0]
    return (
        meta.get("built_at"), meta.get("backend"), meta.get("model"), meta.get("dimension"),
        meta.get("schema_version"), *state, last_chunk,
    )


def conversation_states(conn: sqlite3.Connection) -> dict[str, str] | None:
    """Each indexed conversation's state, ``id -> "fingerprint|indexed_at"``; None without ``indexed_state``.

    A conversation whose state is unchanged has the same chunks, so its vector
    need not be read again.
    """
    if not table_exists(conn, "indexed_state"):
        return None
    return {
        row[0]: f"{row[1]}|{row[2]}"
        for row in conn.execute("SELECT conversation_id, fingerprint, indexed_at FROM indexed_state")
    }


def fetch_chunk_heads(
    conn: sqlite3.Connection,
    conversation_ids: list[str],
    *,
    per: int = 3,
    chunk_type: str = "exchange",
) -> dict[str, list[str]]:
    """The text of each conversation's first ``per`` chunks of ``chunk_type``, in stored order.

    One lookup a conversation on its index, reading only the texts it returns.
    """
    out: dict[str, list[str]] = {}
    for cid in conversation_ids:
        texts = [row[0] for row in conn.execute(CHUNK_HEADS_SQL, (cid, chunk_type, per))]
        if texts:
            out[cid] = texts
    return out
