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


def iter_conversation_vectors(
    conn: sqlite3.Connection,
    conversation_ids: list[str] | None = None,
    *,
    chunk_type: str = "exchange",
    batch: int = 8192,
) -> Iterator[tuple[str, np.ndarray, int]]:
    """THE vector reader: each conversation's mean vector, a conversation at a time, ``(id, vector, chunks)``.

    The mean of its ``chunk_type`` chunks, each normalised first, the mean then
    normalised (float32); a conversation with no chunk of that type falls back
    to all of its chunks. ``chunks`` counts every chunk it has. One pass ordered
    by conversation, decoded ``batch`` rows at a time, so memory stays one
    batch plus one vector per conversation, never every chunk at once.
    ``conversation_ids`` restricts the pass to those.
    """
    sql = "SELECT conversation_id, chunk_type, embedding FROM chunks WHERE embedding IS NOT NULL"
    if conversation_ids is None:
        cursor = conn.execute(sql + " ORDER BY conversation_id")

        def batches() -> Iterator[list]:
            while rows := cursor.fetchmany(batch):
                yield rows
    else:
        found = batched_in_query(
            conn, sql + " AND conversation_id IN ({placeholders}) ORDER BY conversation_id",
            sorted(conversation_ids),
        )
        found.sort(key=lambda row: row[0])  # batches each come ordered; the whole must be too

        def batches() -> Iterator[list]:
            for i in range(0, len(found), batch):
                yield found[i:i + batch]

    carry: list | None = None  # the batch's last conversation, which may go on in the next
    for rows in batches():
        ids = [row[0] for row in rows]
        typed = np.fromiter((row[1] == chunk_type for row in rows), dtype=bool, count=len(rows))
        X = np.frombuffer(b"".join(row[2] for row in rows), dtype="<f4").reshape(len(rows), -1).astype(np.float64)
        norms = np.linalg.norm(X, axis=1, keepdims=True)
        X /= np.where(norms > 0, norms, 1.0)
        starts = [0] + [i for i in range(1, len(ids)) if ids[i] != ids[i - 1]]
        everything = np.add.reduceat(X, starts)
        of_type = np.add.reduceat(X * typed[:, None], starts)
        n_typed = np.add.reduceat(typed.astype(np.int64), starts)
        n_all = np.diff([*starts, len(ids)])
        for j, at in enumerate(starts):
            run = [ids[at], of_type[j], everything[j], int(n_typed[j]), int(n_all[j])]
            if carry is not None:
                if carry[0] == run[0]:
                    run = [run[0], carry[1] + run[1], carry[2] + run[2], carry[3] + run[3], carry[4] + run[4]]
                else:
                    yield _mean(carry)
                carry = None
            if j == len(starts) - 1:
                carry = run
            else:
                yield _mean(run)
    if carry is not None:
        yield _mean(carry)


def _mean(run: list) -> tuple[str, np.ndarray, int]:
    """``(id, normalised mean, chunks)`` from a run's sums: of the asked type when it has any, else of all."""
    cid, of_type, everything, n_typed, n_all = run
    total = of_type if n_typed else everything
    return str(cid), (total / (np.linalg.norm(total) or 1.0)).astype(np.float32), n_all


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
