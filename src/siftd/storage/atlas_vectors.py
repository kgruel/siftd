"""Per-conversation vectors for the atlas and related conversations, read from the embeddings index.

Every read of a vector for those two routes goes through
:func:`iter_conversation_vectors`, so pointing them at another store of the same
matrix is a change in one place.

What this module assumes about the index, and nothing more: a ``chunks`` table
with ``conversation_id``, ``chunk_type`` and ``embedding`` columns, where
``embedding`` is a little-endian float32 blob of ``index_meta.dimension``
values, and optionally ``index_meta`` keys (``built_at``, ``backend``,
``model``, ``dimension``, ``schema_version``) and an ``indexed_state`` table
(``conversation_id``, ``fingerprint``, ``indexed_at``). The schema version is
reported, never required: an index whose chunks read this way is readable.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import numpy as np

from siftd.storage.sql_helpers import batched_in_query, table_exists

_REQUIRED_COLUMNS = frozenset({"conversation_id", "chunk_type", "embedding", "text"})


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


def iter_conversation_vectors(
    conn: sqlite3.Connection,
    conversation_ids: list[str] | None = None,
    *,
    chunk_type: str = "exchange",
) -> Iterator[tuple[str, np.ndarray, int]]:
    """THE vector reader: each conversation's mean vector, a conversation at a time, ``(id, vector, chunks)``.

    The mean of its ``chunk_type`` chunks, each normalised first, the mean then
    normalised (float32); a conversation with no chunk of that type falls back
    to all of its chunks. ``chunks`` counts every chunk it has. One pass ordered
    by conversation, so memory is one vector per conversation, never every
    chunk at once. ``conversation_ids`` restricts the pass to those.
    """
    sql = "SELECT conversation_id, chunk_type, embedding FROM chunks WHERE embedding IS NOT NULL"
    if conversation_ids is None:
        rows: Iterator = iter(conn.execute(sql + " ORDER BY conversation_id"))
    else:
        rows = iter(batched_in_query(
            conn, sql + " AND conversation_id IN ({placeholders}) ORDER BY conversation_id",
            sorted(conversation_ids),
        ))
    acc = _VectorSum()
    for cid, kind, blob in rows:
        if cid != acc.conversation_id:
            if acc.conversation_id is not None:
                yield acc.result()
            acc = _VectorSum(cid)
        acc.add(np.frombuffer(blob, dtype="<f4"), kind == chunk_type)
    if acc.conversation_id is not None:
        yield acc.result()


class _VectorSum:
    """One conversation's running sums: of its chunks of the asked type, and of all of them."""

    def __init__(self, conversation_id: str | None = None) -> None:
        self.conversation_id = conversation_id
        self.typed: np.ndarray | float = 0.0
        self.everything: np.ndarray | float = 0.0
        self.n_typed = 0
        self.n_all = 0

    def add(self, vector: np.ndarray, typed: bool) -> None:
        v = vector.astype(np.float64)
        v /= np.linalg.norm(v) or 1.0
        self.everything = self.everything + v
        self.n_all += 1
        if typed:
            self.typed = self.typed + v
            self.n_typed += 1

    def result(self) -> tuple[str, np.ndarray, int]:
        total = np.asarray(self.typed if self.n_typed else self.everything, dtype=np.float64)
        mean = (total / (np.linalg.norm(total) or 1.0)).astype(np.float32)
        return str(self.conversation_id), mean, self.n_all


def fetch_chunk_heads(
    conn: sqlite3.Connection,
    conversation_ids: list[str],
    *,
    per: int = 3,
    chunk_type: str = "exchange",
) -> dict[str, list[str]]:
    """The text of each conversation's first ``per`` chunks of ``chunk_type``, in stored order."""
    rows = batched_in_query(
        conn,
        "SELECT conversation_id, text FROM ("
        " SELECT conversation_id, text, ROW_NUMBER() OVER (PARTITION BY conversation_id ORDER BY rowid) AS k"
        " FROM chunks WHERE chunk_type = ? AND conversation_id IN ({placeholders})"
        ") WHERE k <= ? ORDER BY conversation_id, k",
        conversation_ids,
        prefix_params=(chunk_type,),
        suffix_params=(per,),
    )
    out: dict[str, list[str]] = {}
    for row in rows:
        out.setdefault(row[0], []).append(row[1])
    return out
