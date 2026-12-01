"""Embeddings storage for semantic search.

Separate SQLite DB from the main siftd.db — embeddings are derived data
that can be rebuilt from the main DB at any time.

Two derived shapes live here besides the chunk rows themselves:

* ``chunk_events`` maps an event id to the chunk(s) whose ``source_ids`` cover
  it, so the FTS→vector bridge is an indexed lookup instead of a per-process
  decode of every chunk's JSON (schema v3).
* The in-memory matrix is the only thing a search needs resident: ids, types
  and the conversation index are cheap lists, while ``text``/``source_ids`` are
  read from SQLite for the handful of rows a query actually returns.
"""

import json
import os
import sqlite3
import struct
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np

from siftd.errors import DriftError
from siftd.ids import ulid as _ulid
from siftd.storage.sql_helpers import batched_execute, batched_in_query, table_exists
from siftd.storage.sqlite import connect_read_only


def open_embeddings_db(db_path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    """Open embeddings database.

    Args:
        db_path: Path to embeddings DB.
        read_only: If True, open without forcing WAL or creating/migrating schema.
            This allows read-only operations in restricted environments.
    """
    if read_only and not db_path.exists():
        raise FileNotFoundError(f"Embeddings database not found: {db_path}")

    if not read_only:
        db_path.parent.mkdir(parents=True, exist_ok=True)

    if read_only:
        conn = connect_read_only(db_path)
    else:
        conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    if not read_only:
        conn.execute("PRAGMA journal_mode=WAL")

        try:
            _create_schema(conn)
        except Exception:
            conn.close()
            raise

    return conn


def _create_schema(conn: sqlite3.Connection) -> None:
    """Create the embeddings schema (v3), converging the shape of an older one.

    ``CREATE … IF NOT EXISTS`` throughout, so this both creates a new index and
    adds what an existing v3 one lacks (the identity covering index) — the
    version stamp alone does not describe every index the loader wants.
    """
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS chunks (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            chunk_type TEXT NOT NULL,  -- 'exchange' | 'tool_summary'
            text TEXT NOT NULL,
            embedding BLOB,
            token_count INTEGER,
            source_ids TEXT,  -- JSON array of constituent event IDs (prompt + response)
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_chunks_conversation
            ON chunks(conversation_id);

        CREATE INDEX IF NOT EXISTS idx_chunks_type
            ON chunks(chunk_type);

        CREATE TABLE IF NOT EXISTS index_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        -- Per-conversation staleness state (schema v2). The fingerprint lets the
        -- indexer detect appends to an already-indexed conversation (the v1 append
        -- bug: any chunk row marked a conversation permanently "indexed").
        CREATE TABLE IF NOT EXISTS indexed_state (
            conversation_id TEXT PRIMARY KEY,
            fingerprint TEXT,
            chunk_count INTEGER,
            indexed_at TEXT
        );

        -- Event → covering chunk (schema v3). The bridge from an FTS hit to the
        -- chunk(s) whose source_ids contain its event id. One row per (chunk,
        -- source id) instead of decoding every chunk's JSON per process: 200k
        -- chunks × ~28 ids is a 5.6M-row index, and the lookup is an index seek
        -- on a few hundred ids. WITHOUT ROWID keyed by chunk first because rows
        -- are written one chunk at a time (append-friendly) and deleted by
        -- chunk; idx_chunk_events_event serves the only read direction.
        CREATE TABLE IF NOT EXISTS chunk_events (
            chunk_id TEXT NOT NULL,
            event_id TEXT NOT NULL,
            PRIMARY KEY (chunk_id, event_id)
        ) WITHOUT ROWID;

        CREATE INDEX IF NOT EXISTS idx_chunk_events_event
            ON chunk_events(event_id);
    """)
    _ensure_identity_index(conn)
    conn.commit()


#: Covering index behind every "which chunks are live, and in what order" scan
#: (the loader's identity check and the sidecar's refresh). It holds exactly the
#: columns those scans need, so they read index pages — ~32 MB at 460k chunks —
#: instead of every chunk row, whose text and 1.5 KB embedding blob make that a
#: 3.9 GB read (measured: 11 s cold, and 4× slower warm than the index).
IDENTITY_INDEX = "idx_chunks_identity"

#: The loader's identity scan. No ``ORDER BY``: the covering index is what keeps
#: this off the row payloads, and SQLite can only use it unordered (an index
#: cannot be keyed on ``rowid``), so rowid order is restored in numpy
#: (:func:`siftd.storage.vector_sidecar.in_rowid_order`). Asking for the order in
#: SQL makes the planner choose the table scan instead — pinned by
#: ``tests/test_vector_loader.py::TestIdentityScanPlans``.
_IDENTITY_SQL = (
    "SELECT rowid, id, conversation_id, chunk_type FROM chunks"
    " WHERE embedding IS NOT NULL"
)


def _ensure_identity_index(conn: sqlite3.Connection) -> None:
    """Add the identity covering index to an index that predates it.

    Create-if-missing rather than a schema bump: an index changes no stored row's
    meaning, and the build is one table pass that the first post-upgrade embed
    pays once. Called from :func:`_create_schema`, so both a new index and
    :func:`migrate_schema`'s convergence path reach it.
    """
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (IDENTITY_INDEX,)
    ).fetchone():
        return
    conn.execute(
        f"CREATE INDEX {IDENTITY_INDEX} ON chunks(id, conversation_id, chunk_type)"
        " WHERE embedding IS NOT NULL"
    )


#: In-place schema upgrades, keyed by the version they start from. Only v2 → v3
#: exists: it adds the `chunk_events` bridge, which is *derivable* from each
#: chunk's own `source_ids`, so the upgrade needs no embedding model and no
#: re-indexing. Anything older (a v1/version-less index) has no per-chunk event
#: identity to derive from — the validators send it to `--rebuild`.
_MIGRATION_STEPS: dict[int, "Callable[[sqlite3.Connection, int], None]"] = {}


class IndexSchemaTooOld(DriftError):
    """An index version this build cannot upgrade in place (rebuild is the fix)."""


def migrate_schema(conn: sqlite3.Connection, *, current: int) -> str | None:
    """Upgrade an older index in place. Returns ``"2→3"``-style text, or None when current.

    Transactions: one ``BEGIN IMMEDIATE`` per step, so an interrupted upgrade
    leaves the old version stamped and every step re-runnable (each is idempotent:
    ``INSERT OR IGNORE`` into a bridge derived from rows that do not change).

    Raises :class:`IndexSchemaTooOld` when the stored version has no step — a v1 or
    version-less index, whose remediation is ``siftd embed --rebuild``.

    Called on every incremental build, not only on an upgrade: the version stamp
    does not describe indexes, so this is also where an existing index gains the
    identity covering index (create-if-missing). A current index therefore costs
    one catalog lookup.
    """
    raw = get_meta(conn, "schema_version")
    if raw is None:
        return None  # v1: validators explain the rebuild
    version = int(raw)
    if version > current:
        return None  # newer than this build: the validators refuse it
    started = version
    if version < current:
        if chunk_count(conn) == 0:
            return None
        while version < current:
            step = _MIGRATION_STEPS.get(version)
            if step is None:
                raise IndexSchemaTooOld(
                    f"No in-place upgrade from index schema v{version}; "
                    f"run `siftd embed --rebuild`."
                )
            step(conn, version + 1)
            version += 1
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (IDENTITY_INDEX,)
    ).fetchone() is None:
        _ensure_identity_index(conn)
        conn.commit()
    return None if started == version else f"{started}\u2192{version}"


def _upgrade_v2_to_v3(conn: sqlite3.Connection, to_version: int) -> None:
    """v2 → v3: fill ``chunk_events`` from ``source_ids`` and stamp the version.

    The bridge is the only thing v3 adds, and every row of it already exists in
    the chunks table — 348,788 rows on the 12,708-chunk real anchor, derived in
    one `json_each` pass rather than 12.9M Python tuples at 460k chunks.
    """
    _create_schema(conn)  # chunk_events + its event index; IF NOT EXISTS
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("""
            INSERT OR IGNORE INTO chunk_events (chunk_id, event_id)
            SELECT c.id, j.value FROM chunks c JOIN json_each(c.source_ids) j
            WHERE c.source_ids IS NOT NULL
              AND json_valid(c.source_ids)
              AND json_type(c.source_ids) = 'array'
        """)
        conn.execute(
            "INSERT OR REPLACE INTO index_meta (key, value) VALUES ('schema_version', ?)",
            (str(to_version),),
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


_MIGRATION_STEPS[2] = _upgrade_v2_to_v3


def store_chunk(
    conn: sqlite3.Connection,
    conversation_id: str,
    chunk_type: str,
    text: str,
    embedding: list[float],
    *,
    token_count: int | None = None,
    source_ids: list[str] | None = None,
    commit: bool = False,
) -> str:
    """Store a text chunk with its embedding vector."""
    chunk_id = _ulid()
    embedding_blob = _encode_embedding(embedding)
    created_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    actual_token_count = token_count if token_count is not None else len(text.split())
    source_ids_json = json.dumps(source_ids) if source_ids else None

    conn.execute(
        """INSERT INTO chunks (id, conversation_id, chunk_type, text, embedding, token_count, source_ids, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (chunk_id, conversation_id, chunk_type, text, embedding_blob, actual_token_count, source_ids_json, created_at),
    )
    if source_ids:
        conn.executemany(
            "INSERT OR IGNORE INTO chunk_events (chunk_id, event_id) VALUES (?, ?)",
            [(chunk_id, eid) for eid in source_ids],
        )
    _invalidate_vectors_meta(conn)
    if commit:
        conn.commit()
    _embedding_cache.invalidate()
    return chunk_id


def _invalidate_vectors_meta(conn: sqlite3.Connection) -> None:
    """Drop the sidecar manifest so no reader trusts a matrix older than this write.

    Called from every function that mutates ``chunks``. The manifest lives in
    ``index_meta`` rather than in a file next to the database: a sidecar then can
    never describe a different database, and there is no second artifact to keep
    in sync. ``stale`` (not deleted) keeps the row-count/tail identity the
    writer needs to append instead of rewriting the whole file; absence is the
    safe state, and the loader simply streams from SQLite.
    """
    from siftd.storage.vector_sidecar import mark_stale

    mark_stale(conn)


def get_indexed_conversation_ids(conn: sqlite3.Connection) -> set[str]:
    """Return set of conversation IDs that already have embeddings."""
    cur = conn.execute("SELECT DISTINCT conversation_id FROM chunks")
    return {row["conversation_id"] for row in cur.fetchall()}


def get_indexed_state(conn: sqlite3.Connection) -> dict[str, tuple[str | None, int]]:
    """Return ``{conversation_id: (fingerprint, chunk_count)}`` from indexed_state.

    Empty when the table is absent (a v1 index that predates schema v2), so a
    consumer treats every conversation as un-indexed and forces a rebuild.
    """
    if not table_exists(conn, "indexed_state"):
        return {}
    return {
        row["conversation_id"]: (row["fingerprint"], row["chunk_count"] or 0)
        for row in conn.execute(
            "SELECT conversation_id, fingerprint, chunk_count FROM indexed_state"
        ).fetchall()
    }


def get_indexed_state_ids(conn: sqlite3.Connection) -> set[str]:
    """Return the conversation IDs recorded as indexed in ``indexed_state``.

    Distinct from :func:`get_indexed_conversation_ids` (which reads ``chunks``): a
    conversation counts as indexed only once its ``indexed_state`` row is written —
    the marker the fingerprint lifecycle sets after a conversation is fully stored.
    Empty when the table is absent (v1 index).
    """
    if not table_exists(conn, "indexed_state"):
        return set()
    return {
        row["conversation_id"]
        for row in conn.execute("SELECT conversation_id FROM indexed_state").fetchall()
    }


def upsert_indexed_state(
    conn: sqlite3.Connection,
    conversation_id: str,
    fingerprint: str,
    chunk_count: int,
    *,
    commit: bool = False,
) -> None:
    """Record (or refresh) a conversation's indexed fingerprint + chunk count."""
    indexed_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    conn.execute(
        "INSERT OR REPLACE INTO indexed_state "
        "(conversation_id, fingerprint, chunk_count, indexed_at) VALUES (?, ?, ?, ?)",
        (conversation_id, fingerprint, chunk_count, indexed_at),
    )
    if commit:
        conn.commit()


def delete_indexed_conversations(
    conn: sqlite3.Connection, conversation_ids: set[str], *, commit: bool = False
) -> int:
    """Delete chunks + indexed_state for the given conversations (batched).

    The single sweep the incremental indexer runs before re-indexing changed
    conversations and pruning removed ones. Returns the number of chunk rows deleted.
    A brand-new conversation (no chunks yet) is a harmless no-op.

    Named for the *index*, not for the conversation (#79).
    ``storage/sqlite.py::delete_conversations`` is a different closure on a
    different database, with the opposite obligation: that one destroys a
    conversation, this one drops derived rows for one that still exists.
    """
    if not conversation_ids:
        return 0
    # chunk_events first (it has no FK to chunks — cross-file derived data is not
    # under FK enforcement here), and by chunk_id range so both deletes use a btree.
    batched_execute(
        conn,
        "DELETE FROM chunk_events WHERE chunk_id IN "
        "(SELECT id FROM chunks WHERE conversation_id IN ({placeholders}))",
        conversation_ids,
    )
    deleted = batched_execute(
        conn, "DELETE FROM chunks WHERE conversation_id IN ({placeholders})", conversation_ids
    )
    _invalidate_vectors_meta(conn)
    if table_exists(conn, "indexed_state"):
        batched_execute(
            conn,
            "DELETE FROM indexed_state WHERE conversation_id IN ({placeholders})",
            conversation_ids,
        )
    if commit:
        conn.commit()
    if deleted:
        _embedding_cache.invalidate()
    return deleted


def chunk_counts_by_type(conn: sqlite3.Connection) -> dict[str, int]:
    """Return chunk counts grouped by ``chunk_type`` (e.g. exchange, tool_summary)."""
    return {
        row["chunk_type"]: row["cnt"]
        for row in conn.execute(
            "SELECT chunk_type, COUNT(*) AS cnt FROM chunks GROUP BY chunk_type"
        ).fetchall()
    }


def clear_all(conn: sqlite3.Connection) -> None:
    """Drop chunks, index_meta, and indexed_state, then recreate (full rebuild).

    A rebuild starts from a clean slate: stale identity metadata and per-conversation
    state must not survive, or an interrupted rebuild could leave the index describing
    a backend it no longer holds.
    """
    db_path = conn.execute("PRAGMA database_list").fetchone()[2]
    conn.execute("DROP TABLE IF EXISTS chunk_events")
    conn.execute("DROP TABLE IF EXISTS chunks")
    conn.execute("DROP TABLE IF EXISTS index_meta")
    conn.execute("DROP TABLE IF EXISTS indexed_state")
    _create_schema(conn)
    conn.commit()
    if db_path:
        # Dropping index_meta already makes the sidecar untrusted; this also stops a
        # standalone `clear_all` from leaving a matrix-sized orphan file behind.
        from siftd.storage.vector_sidecar import discard

        discard(db_path)
    _embedding_cache.invalidate()


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Set a metadata key-value pair."""
    conn.execute(
        "INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)",
        (key, value),
    )
    conn.commit()


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    """Get a metadata value by key."""
    cur = conn.execute("SELECT value FROM index_meta WHERE key = ?", (key,))
    row = cur.fetchone()
    return row["value"] if row else None


@dataclass(frozen=True)
class _CacheSnapshot:
    """One loaded generation of the index, handed to a caller as a unit.

    A search holds this for its whole duration, so a concurrent ``invalidate()``
    (any ``store_chunk`` in the same process — ``serve`` writes while it serves)
    cannot free the matrix out from under a scan or half-clear the id lists.
    When the last in-flight search drops its snapshot the memory goes.
    """

    matrix: np.ndarray  # (rows, dim) float32, L2-normalized; `rows` may exceed n
    chunk_ids: list[str]
    conversation_ids: list[str]
    chunk_types: list[str]
    conv_id_to_indices: dict[str, list[int]]
    #: Live row index -> row in ``matrix``, when the sidecar's dead rows make them
    #: differ. When ``None``, the matrix contains exactly the live rows in order.
    #: With a map, scores are computed over the file and gathered to live order.
    positions: np.ndarray | None = None

    @property
    def n(self) -> int:
        return len(self.chunk_ids)

    def file_row(self, live_index: int) -> int:
        if self.positions is None:
            return int(live_index)
        return int(self.positions[int(live_index)])

    def file_rows(self, live_indices: np.ndarray) -> np.ndarray:
        if self.positions is None:
            return live_indices
        return self.positions[live_indices]


class _EmbeddingCache:
    """Process-global cache of the embedding matrix and its per-row identity.

    What is resident: the ``(N, D)`` float32 matrix plus three lists of small
    strings (chunk id, conversation id, chunk type). What is *not*: ``text`` and
    ``source_ids``, which are read from SQLite for the rows a query actually
    returns (:func:`_chunk_payload`) — at 200k chunks the text alone is ~0.36 GB,
    and every search threw it away except for the ~300 rows it kept.

    ``load()`` streams: the matrix is allocated once at its final size and filled
    in blocks of ``_LOAD_BLOCK`` rows, each block normalized in place while it is
    still hot in cache. The previous shape — ``fetchall()``, then a
    ``b"".join`` of every blob, then ``.copy()`` — held three full copies at once
    (measured 5.0 GB peak for a 1.2 GB matrix). When a trustworthy vector sidecar
    exists the matrix is memory-mapped instead and only the identity is read.

    Concurrency: one lock guards loading and invalidation, and readers take a
    :class:`_CacheSnapshot` rather than the mutable fields. ``serve`` runs sync
    route handlers on a thread pool, so (a) N concurrent cold searches must not
    each load the matrix, and (b) ``invalidate()`` must not free the matrix while
    a scan is using it. The lock is never held across BLAS.
    """

    # Rows per streamed block. 1024 × 6 KB at D=1536 is ~6 MB: big enough that the
    # per-block join/reshape is amortized, small enough to stay in L2/L3 while it
    # is normalized.
    _LOAD_BLOCK = 1024

    def __init__(self):
        self._lock = threading.RLock()
        self._snapshot: _CacheSnapshot | None = None
        self._db_path: str | None = None
        self._witness: tuple | None = None

    # -- read-only views, for callers that just want the state (bench, tests) --
    @property
    def embeddings_normalized(self) -> np.ndarray | None:
        snap = self._snapshot
        return snap.matrix if snap is not None else None

    @property
    def chunk_ids(self) -> list[str]:
        snap = self._snapshot
        return snap.chunk_ids if snap is not None else []

    @property
    def conversation_ids(self) -> list[str]:
        snap = self._snapshot
        return snap.conversation_ids if snap is not None else []

    @property
    def chunk_types(self) -> list[str]:
        snap = self._snapshot
        return snap.chunk_types if snap is not None else []

    @property
    def conv_id_to_indices(self) -> dict[str, list[int]]:
        snap = self._snapshot
        return snap.conv_id_to_indices if snap is not None else {}

    @property
    def _chunk_count(self) -> int:
        snap = self._snapshot
        return snap.n if snap is not None else 0

    def is_valid(self, db_path_hint: str) -> bool:
        """Is the snapshot loaded, and does it still describe the files on disk?

        Path identity plus :func:`_write_witness` — four ``stat`` calls (~10 µs),
        no SQL. See that function for why the main file's mtime alone is not
        enough in WAL mode.
        """
        if not db_path_hint or self._snapshot is None or self._db_path != db_path_hint:
            return False
        return self._witness == _write_witness(db_path_hint)

    def snapshot(self, conn: sqlite3.Connection, db_path_hint: str) -> _CacheSnapshot:
        """Return a loaded snapshot, (re)loading only when it is missing or stale.

        The validity check happens under the lock, so concurrent cold callers
        serialize on one load and the losers adopt the winner's matrix instead of
        each allocating their own.
        """
        with self._lock:
            snap = self._snapshot
            if snap is not None and self._db_path == db_path_hint and self._witness == _write_witness(db_path_hint):
                return snap
            return self._load_locked(conn, db_path_hint)

    def invalidate(self) -> None:
        """Drop everything so the next access reloads (e.g., after ingest).

        Clearing the snapshot — rather than only ``_db_path = None``, the old
        behaviour — releases the matrix for real: in-flight searches keep their
        own reference (so they cannot crash), and the next ``load()`` allocates
        one matrix rather than adding a second to a leaked first. That leak is
        why peak RSS measured ~5 GB for a 1.2 GB matrix.
        """
        with self._lock:
            self._snapshot = None
            self._db_path = None
            self._witness = None

    def load(self, conn: sqlite3.Connection, db_path_hint: str) -> None:
        """Load unconditionally (the bench's cold-load entrypoint)."""
        with self._lock:
            self._load_locked(conn, db_path_hint)

    def _load_locked(self, conn: sqlite3.Connection, db_path_hint: str) -> _CacheSnapshot:
        from siftd.storage.vector_sidecar import load_sidecar

        # Witness *before* reading, never after: a write landing mid-load then
        # leaves the published witness older than the disk, so the next call
        # reloads. Witnessing after would certify a half-old matrix as current.
        witness = _write_witness(db_path_hint)
        side = load_sidecar(conn, db_path_hint) if db_path_hint else None
        if side is not None:
            snap = self._identity_snapshot(conn, side)
            if snap is not None:
                self._publish(snap, db_path_hint, witness)
                return snap

        n_expected, dim, empty = _chunk_shape(conn)
        if empty:
            snap = _CacheSnapshot(
                matrix=np.empty((0, 0), dtype=np.float32),
                chunk_ids=[], conversation_ids=[], chunk_types=[],
                conv_id_to_indices={},
            )
            self._publish(snap, db_path_hint, witness)
            return snap

        # Allocate once, at final size: the matrix is the only large object.
        capacity = n_expected
        matrix = np.empty((capacity, dim), dtype=np.float32)
        chunk_ids: list[str] = []
        conversation_ids: list[str] = []
        chunk_types: list[str] = []
        filled = 0

        cur = conn.execute(
            "SELECT id, conversation_id, chunk_type, embedding FROM chunks"
            " WHERE embedding IS NOT NULL ORDER BY rowid"
        )
        while True:
            rows = cur.fetchmany(self._LOAD_BLOCK)
            if not rows:
                break
            block_n = len(rows)
            if filled + block_n > capacity:
                # A concurrent writer appended between the count and the scan (the
                # cache is a process-global; another process may commit). Grow once
                # — bounded by the extra rows, not the matrix.
                capacity = max(filled + block_n, int(capacity * 1.5) or 1)
                grown = np.empty((capacity, dim), dtype=np.float32)
                grown[:filled] = matrix[:filled]
                matrix = grown
            # One decode for the whole block: a block-local join costs ~6 MB of
            # transient memory instead of a full second copy of the matrix.
            blob = b"".join(row[3] for row in rows)
            view = matrix[filled:filled + block_n]
            view[:] = np.frombuffer(blob, dtype=np.float32).reshape(block_n, dim)
            _normalize_rows_in_place(view)
            chunk_ids.extend(row[0] for row in rows)
            conversation_ids.extend(row[1] for row in rows)
            chunk_types.extend(row[2] for row in rows)
            filled += block_n

        if filled != capacity:
            matrix = matrix[:filled]
        snap = _CacheSnapshot(
            matrix=matrix,
            chunk_ids=chunk_ids,
            conversation_ids=conversation_ids,
            chunk_types=chunk_types,
            conv_id_to_indices=_conversation_index(conversation_ids),
        )
        self._publish(snap, db_path_hint, witness)
        return snap

    def _identity_snapshot(
        self, conn: sqlite3.Connection, side
    ) -> _CacheSnapshot | None:
        """Adopt a sidecar, reading its identity from SQLite and mapping every live row.

        The file's rows belong to chunks (append order), not to the corpus order,
        so the identity scan carries each chunk's ``rowid`` and the map is a
        ``searchsorted`` into the file's own rowid index. Every live chunk must
        have a row whose chunk id matches it; if any does not, ``None`` makes the
        caller stream from SQLite — a matrix is never served offset from its
        identities.
        """
        from siftd.storage.vector_sidecar import in_rowid_order

        chunk_ids: list[str] = []
        conversation_ids: list[str] = []
        chunk_types: list[str] = []
        rowids: list[int] = []
        cur = conn.execute(_IDENTITY_SQL)
        while True:
            block = cur.fetchmany(self._LOAD_BLOCK)
            if not block:
                break
            for rowid, chunk_id, cid, ctype in block:
                rowids.append(int(rowid))
                chunk_ids.append(chunk_id)
                conversation_ids.append(cid)
                chunk_types.append(ctype)
        live, chunk_ids, conversation_ids, chunk_types = in_rowid_order(
            rowids, chunk_ids, conversation_ids, chunk_types
        )
        n = len(chunk_ids)
        if n == 0 or side.matrix.shape[0] < n:
            return None

        live = live.astype(np.int64, copy=False)
        file_rowids = np.asarray(side.rows["rowid"], dtype=np.int64)
        pos = np.searchsorted(file_rowids, live)
        if pos.size and int(pos[-1]) >= len(file_rowids):
            return None
        if not np.array_equal(file_rowids[pos], live):
            return None  # a live chunk with no row: stream from SQLite
        if not np.array_equal(
            np.asarray(side.rows["id"])[pos], _encode_chunk_ids(chunk_ids)
        ):
            return None  # the row belongs to a chunk that was replaced under us
        positions = None if np.array_equal(pos, np.arange(n, dtype=np.intp)) else pos
        # An identity map can still leave dead rows at the end of the file.
        return _CacheSnapshot(
            matrix=side.matrix[:n] if positions is None else side.matrix,
            chunk_ids=chunk_ids,
            conversation_ids=conversation_ids,
            chunk_types=chunk_types,
            conv_id_to_indices=_conversation_index(conversation_ids),
            positions=positions,
        )

    def _publish(self, snap: _CacheSnapshot, db_path_hint: str, witness: tuple) -> None:
        self._snapshot = snap
        self._db_path = db_path_hint
        self._witness = witness


def _file_witness(path: str) -> tuple[int, int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _write_witness(db_path: str) -> tuple:
    """What a writer to this index changes: 4 ``stat`` calls, no SQL, no lock.

    The main database file's mtime is not a write witness. The embeddings index
    is WAL-journaled, so a commit appends to ``-wal`` and the main file moves
    only when a checkpoint folds it in — which SQLite skips while another
    connection (``serve``) has the database open. A long-lived reader that
    trusted the main file's mtime therefore kept serving a pre-commit snapshot,
    and since S3b an ``siftd embed`` in another process *patches* tombstoned rows
    of the sidecar in place: the stale snapshot scored a live chunk id against a
    vector that now belonged to a different chunk, and the text lookup for the
    replaced id returned nothing — a strong hit with empty text.

    So witness every file a write touches: the database, its WAL, and both
    sidecar files (a refresh rewrites ``.rows`` always and the matrix on a
    patch/rewrite). ``-shm`` is deliberately absent: it changes on every reader's
    read mark, so including it would invalidate the cache on every search.
    """
    from siftd.storage.vector_sidecar import rows_path, sidecar_path

    return (
        _file_witness(db_path),
        _file_witness(db_path + "-wal"),
        _file_witness(str(sidecar_path(db_path))),
        _file_witness(str(rows_path(db_path))),
    )


def _encode_chunk_ids(chunk_ids: list[str]) -> np.ndarray:
    return np.array([c.encode("utf-8") for c in chunk_ids], dtype="S32")


def _conversation_index(conversation_ids: list[str]) -> dict[str, list[int]]:
    index: dict[str, list[int]] = {}
    for i, cid in enumerate(conversation_ids):
        index.setdefault(cid, []).append(i)
    return index


def _normalize_rows_in_place(block: np.ndarray) -> None:
    """L2-normalize each row of ``block`` in place (zero rows stay zero)."""
    norms = np.linalg.norm(block, axis=1, keepdims=True)
    np.divide(block, np.where(norms == 0, 1, norms), out=block)


def _chunk_shape(conn: sqlite3.Connection) -> tuple[int, int, bool]:
    """``(row count, dimension, is_empty)`` for the chunk matrix.

    Two cheap statements rather than one expensive one: ``COUNT(*)`` walks the
    rowid btree (~5 ms at 200k) and ``LENGTH(blob)`` reads a record header, so the
    dimension comes from one row without touching a blob.
    """
    n = conn.execute("SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL").fetchone()[0]
    if not n:
        return 0, 0, True
    dim_raw = conn.execute(
        "SELECT LENGTH(embedding) FROM chunks WHERE embedding IS NOT NULL LIMIT 1"
    ).fetchone()[0]
    dim = int(dim_raw or 0) // 4
    if dim <= 0:  # pragma: no cover — malformed blob (not float32-aligned)
        return 0, 0, True
    return int(n), dim, False


_embedding_cache = _EmbeddingCache()


def _ensure_cache_loaded(conn: sqlite3.Connection) -> "_CacheSnapshot":
    """Load (or reuse) the in-memory embedding cache for ``conn``'s DB.

    The caller's connection is always the one read from: read-only opens
    now derive immutability rather
    than asserting it, and neither outcome leaves a connection that could serve
    a stale snapshot. A plain ``mode=ro`` connection takes WAL read marks and
    sees every commit; the ``immutable=1`` fallback is reached only when the
    ``-shm`` sidecar cannot be created, which is a medium no writer can reach —
    so its pinned snapshot cannot go out of date in the first place.

    Reloading through a second connection was the workaround for the case that
    no longer exists: an immutable open over a *writable* file.
    """
    db_path_hint = conn.execute("PRAGMA database_list").fetchone()[2] or ""
    return _embedding_cache.snapshot(conn, db_path_hint)


# Above this share of the corpus, a positive scope is applied by masking the
# full-matrix scores instead of gathering the in-scope rows into a second matrix.
# Measured at N=200k, D=1536 (warm): a gather of s·N rows costs ~250·s ms (the
# copy is memory-bandwidth bound) + ~25·s ms of BLAS, while scoring everything and
# masking costs a flat ~25 ms + ~5 ms. Break-even is s ≈ 0.12; 0.15 keeps the
# gather for genuinely selective scopes (a workspace, a tag: a few percent).
_MASK_SCOPE_SHARE = 0.15


def _scope_row_count(snap: "_CacheSnapshot", conversation_ids) -> int:
    """Rows covered by ``conversation_ids`` without building the index array."""
    conv_index = snap.conv_id_to_indices
    return sum(len(conv_index.get(cid, ())) for cid in conversation_ids)


def _mask_excluding(
    snap: "_CacheSnapshot", conversation_ids: set[str] | frozenset[str], total: int
) -> np.ndarray:
    """``True`` for every row NOT covered by ``conversation_ids``.

    Builds the index array from the *smaller* side (the scope or its complement),
    so masking a scope that covers 99% of the corpus costs the 1% — the row-index
    list is the only Python-level loop left in the scope path.
    """
    conv_index = snap.conv_id_to_indices
    scope_rows = _scope_row_count(snap, conversation_ids)
    if scope_rows <= total - scope_rows:
        mask = np.ones(total, dtype=bool)
        mask[_sorted_indices(snap, conversation_ids)] = False
    else:
        mask = np.zeros(total, dtype=bool)
        mask[_sorted_indices(snap, set(conv_index) - set(conversation_ids))] = True
    return mask


def _sorted_indices(snap: "_CacheSnapshot", conversation_ids) -> np.ndarray:
    """Row indices for ``conversation_ids``, ascending — the matrix's own order.

    Two properties, both required for determinism: the caller's ``set`` is never
    iterated directly (that made row order depend on ``PYTHONHASHSEED``), and the
    result is *sorted by row index*, so a gathered candidate array is the same
    ascending sequence a full-matrix scan would produce. Without that, a tie
    between two equal scores could resolve in one order on the gather path and
    the other on the mask path.
    """
    conv_index = snap.conv_id_to_indices
    out: list[int] = []
    for cid in sorted(conversation_ids):
        out.extend(conv_index.get(cid, ()))
    if len(out) > 1:
        out.sort()
    return np.array(out, dtype=np.intp)


def _chunk_payload(
    conn: sqlite3.Connection, chunk_ids: list[str]
) -> dict[str, tuple[str, list[str]]]:
    """Read ``text`` + decoded ``source_ids`` for the given chunk ids.

    Deferred out of the cache on purpose: a search keeps ~300 of 200k rows, and
    the text is the single largest column in the chunks table. One batched
    statement over the winners costs well under a millisecond from the page cache.
    """
    if not chunk_ids:
        return {}
    out: dict[str, tuple[str, list[str]]] = {}
    rows = batched_in_query(
        conn,
        "SELECT id, text, source_ids FROM chunks WHERE id IN ({placeholders})",
        chunk_ids,
    )
    for row in rows:
        raw = row["source_ids"]
        out[row["id"]] = (row["text"] or "", json.loads(raw) if raw else [])
    return out


def _top_k(scores: np.ndarray, limit: int) -> np.ndarray:
    """Indices of the top ``limit`` scored rows, ordered ``(-score, row index)``.

    Canonical so that every scope path agrees: the winners are exactly "the
    ``limit`` highest scores, ties broken by ascending row index". ``argpartition``
    alone does not give that — it is unstable at the k-th value, so two candidate
    arrays holding the same scores in different order (a gather and a full-matrix
    mask) could keep different members of a tie group. The partition still does
    the O(n) work; only the boundary group is expanded and stably re-sorted.

    Masked rows (``-inf``; a cosine never is) are never returned, in either
    branch: a limit larger than the number of unmasked rows means *all* unmasked
    rows, not "the k-th value is a mask boundary" (that bug returned nothing).
    """
    n = len(scores)
    k = min(limit, n)
    if k <= 0:
        return np.empty(0, dtype=np.intp)
    if n <= k:
        order = np.argsort(-scores, kind="stable")
        return order[scores[order] > float("-inf")]
    partitioned = np.argpartition(-scores, k)[:k]
    kth = scores[partitioned].min()
    if kth == float("-inf"):
        # Fewer than k unmasked rows: keep every one of them, canonically.
        pool = np.flatnonzero(scores > float("-inf"))
    else:
        # Rows above the boundary (all must be kept) plus the whole tie group at
        # it, in ascending row order; the stable sort then decides only within the
        # group.
        pool = np.concatenate([np.flatnonzero(scores > kth), np.flatnonzero(scores == kth)])
        pool.sort()
    return pool[np.argsort(-scores[pool], kind="stable")][:k]


def search_similar(
    conn: sqlite3.Connection,
    query_embedding: list[float],
    limit: int = 10,
    conversation_ids: set[str] | None = None,
    include_embeddings: bool = False,
    exclude_conversation_ids: set[str] | None = None,
) -> list[dict]:
    """Find chunks most similar to the query embedding (cosine similarity).

    If conversation_ids is provided, only search within those conversations.
    If exclude_conversation_ids is provided, mask those conversations from
    results (scores set to -inf before top-k selection, so they never appear
    regardless of how many high-scoring chunks they have).
    If include_embeddings is True, each result dict includes an 'embedding' key
    with the decoded float list (used by MMR reranking).
    Returns list of dicts: conversation_id, chunk_type, text, score, source_ids.

    ``conversation_ids`` is applied by *masking* when the scope covers more than
    :data:`_MASK_SCOPE_SHARE` of the corpus and by *gathering* below it: the
    gather allocates a second copy of every in-scope row, which at 200k rows made
    the default ``exclude_active=True`` search (one live session ⇒ a scope of
    everything but it) pay ~250 ms and +1.2 GB per query for a 25 ms scan.
    """
    if conversation_ids is not None and not conversation_ids:
        return []

    snap = _ensure_cache_loaded(conn)

    if snap.n == 0:
        return []

    embedding_dim = snap.matrix.shape[1]

    # Validate query embedding dimension matches index
    if len(query_embedding) != embedding_dim:
        raise ValueError(
            f"Query embedding dimension ({len(query_embedding)}) does not match index dimension ({embedding_dim}). "
            f"Rebuild the index with 'siftd embed --rebuild' using the same embedding backend."
        )

    # Choose the cheaper way to serve a positive scope, then the mask.
    indices_arr: np.ndarray | None = None
    candidate_norm = snap.matrix  # may include tombstones when positions is set
    mask: np.ndarray | None = None  # True = excluded
    total = snap.n

    if conversation_ids is not None:
        scope_rows = _scope_row_count(snap, conversation_ids)
        if scope_rows == 0:
            return []
        if scope_rows <= _MASK_SCOPE_SHARE * total:
            indices_arr = _sorted_indices(snap, conversation_ids)
            candidate_norm = snap.matrix[snap.file_rows(indices_arr)]
        else:
            mask = _mask_excluding(snap, conversation_ids, total)

    if exclude_conversation_ids:
        if mask is None:
            mask = np.zeros(total, dtype=bool)
        mask[_sorted_indices(snap, exclude_conversation_ids)] = True

    query_array = np.asarray(query_embedding, dtype=np.float32)
    query_norm = np.linalg.norm(query_array)
    if query_norm == 0:
        scores = np.zeros(candidate_norm.shape[0], dtype=np.float32)
    else:
        scores = candidate_norm @ (query_array / query_norm)
    if indices_arr is None and snap.positions is not None:
        # Dead rows were scored too, in place; keep the live ones in live order.
        scores = scores[snap.positions]

    if mask is not None:
        # Mask in the scored array's own coordinates: with a gather, ``mask`` is
        # indexed by global row, so select through ``indices_arr``.
        if indices_arr is not None:
            scores[mask[indices_arr]] = -np.inf
        else:
            scores[mask] = -np.inf

    top_local = _top_k(scores, limit)

    # Map the winners back to global rows, then read the payload for those only.
    from siftd.domain.search_types import ScoreBreakdown

    winners: list[tuple[float, int]] = [
        (float(scores[int(local_idx)]),
         int(indices_arr[int(local_idx)]) if indices_arr is not None else int(local_idx))
        for local_idx in top_local  # already mask-free and canonically ordered
    ]
    payload = _chunk_payload(conn, [snap.chunk_ids[g] for _score, g in winners])

    results = []
    for score_val, global_i in winners:
        text, source_ids_val = payload.get(snap.chunk_ids[global_i], ("", []))
        result = {
            "chunk_id": snap.chunk_ids[global_i],
            "conversation_id": snap.conversation_ids[global_i],
            "chunk_type": snap.chunk_types[global_i],
            "text": text,
            "score": score_val,
            "source_ids": source_ids_val,
            "breakdown": ScoreBreakdown(embedding_sim=score_val),
        }
        if include_embeddings:
            result["embedding"] = snap.matrix[snap.file_row(global_i)]
        results.append(result)

    return results


def chunks_for_events(
    conn: sqlite3.Connection,
    event_ids: list[str],
) -> dict[str, list[dict]]:
    """Map event ids to the chunk(s) whose ``source_ids`` cover them.

    The FTS→embed bridge for RRF hybrid fusion: a keyword hit on a prompt/response
    event resolves to its covering exchange chunk(s). Returns ``{event_id: [chunk
    dicts]}`` including only events with at least one covering chunk (callers treat
    an absent/empty entry as "no covering chunk" → an FTS-only fusion entrant).
    Each chunk dict carries ``chunk_id``/``conversation_id``/``chunk_type``/``text``/
    ``source_ids`` — no cosine (these chunks were not scored against the query); the
    engine leaves their ``embedding_sim`` absent, exempting them from the
    similarity threshold.

    Served by the ``chunk_events`` index (schema v3): a few hundred index seeks
    instead of decoding every chunk's ``source_ids`` JSON, which measured 0.68 s
    and +206 MB retained at 200k chunks. Text/source_ids come along in the same
    join, so nothing is ever cached for this path.
    """
    unique = list(dict.fromkeys(eid for eid in event_ids if eid))
    if not unique:
        return {}

    rows = batched_in_query(
        conn,
        "SELECT ce.event_id, c.id, c.conversation_id, c.chunk_type, c.text, c.source_ids"
        " FROM chunk_events ce JOIN chunks c ON c.id = ce.chunk_id"
        " WHERE ce.event_id IN ({placeholders})"
        " ORDER BY ce.event_id, ce.chunk_id",
        unique,
    )
    out: dict[str, list[dict]] = {}
    for row in rows:
        raw = row["source_ids"]
        out.setdefault(row["event_id"], []).append({
            "chunk_id": row["id"],
            "conversation_id": row["conversation_id"],
            "chunk_type": row["chunk_type"],
            "text": row["text"] or "",
            "source_ids": json.loads(raw) if raw else [],
        })
    return out


def chunk_count(conn: sqlite3.Connection) -> int:
    """Return total number of chunks in the index."""
    cur = conn.execute("SELECT COUNT(*) as cnt FROM chunks")
    return cur.fetchone()["cnt"]


def _encode_embedding(embedding: list[float]) -> bytes:
    """Encode embedding as packed float32 blob."""
    return struct.pack(f"{len(embedding)}f", *embedding)


def _decode_embedding(blob: bytes) -> list[float]:
    """Decode packed float32 blob to list of floats."""
    n = len(blob) // 4
    return list(struct.unpack(f"{n}f", blob))


def _decode_embedding_numpy(blob: bytes) -> np.ndarray:
    """Decode packed float32 blob to numpy array (zero-copy)."""
    return np.frombuffer(blob, dtype=np.float32)


class IndexCompatError(DriftError):
    """Raised when index metadata is incompatible with current backend configuration.

    Message = the facts, one line, no layout. The remediation rides ``hint``
    (rendered by the CLI backstop as ``↳``), so a painted callout cannot flatten an
    indented block into one run-on line. ``kind`` names the condition, so a
    degrading caller (``search_view``) can re-derive the same remedy.
    """

    def __init__(self, message: str, *, hint: str | None = None, kind: str | None = None):
        super().__init__(message)
        self.hint = hint
        self.kind = kind

    @classmethod
    def from_issue(cls, issue: "IndexCompatIssue") -> "IndexCompatError":
        return cls(issue.message, hint=issue.remedy.hint, kind=issue.kind)


# ---------------------------------------------------------------------------
# Index compatibility — ONE source for "what should the user run?"
# ---------------------------------------------------------------------------
#
# Three surfaces report this condition (`siftd search`, `siftd embed --status`,
# `siftd doctor` + `doctor fix`). They each used to phrase their own remedy, and
# disagreed: a v2 index that `siftd embed` upgrades in place, keeping every
# vector, was sent to `--rebuild` — a full re-embed of the corpus — by two of
# the three. The remedy is decided here, once; the surfaces only render it.

#: Every way a *populated* index can be incompatible with this build/config.
#: Enumerable on purpose: the ratchet test walks it and asserts each surface
#: routes through :func:`index_remedy` (tests/test_index_remedy.py).
INDEX_COMPAT_KINDS: tuple[str, ...] = (
    "schema-upgradable",
    "schema-too-old",
    "schema-newer",
    "missing-metadata",
    "backend-mismatch",
    "model-mismatch",
    "dimension-mismatch",
)


@dataclass(frozen=True)
class IndexRemedy:
    """What the user should do about one incompatibility kind.

    ``command`` is set only when a single command is unambiguously the fix — it is
    what ``doctor fix`` would *execute*, so it stays None whenever the cheaper path
    is a config decision siftd must not make on the user's behalf (backend/model/
    dimension drift: restoring `embed.backend` costs nothing, re-embedding costs
    hours). ``hint`` always names the whole remedy, including the options a single
    command cannot express.
    """

    kind: str
    hint: str
    command: str | None
    severity: Literal["info", "warning"]
    rebuilds: bool  # True when the remedy re-embeds the corpus from scratch


@dataclass(frozen=True)
class IndexCompatIssue:
    """One incompatibility: the facts (``message``) plus its :class:`IndexRemedy`."""

    kind: str
    message: str
    remedy: IndexRemedy
    context: dict

    @property
    def hint(self) -> str:
        return self.remedy.hint

    @property
    def command(self) -> str | None:
        return self.remedy.command

    def line(self) -> str:
        """Facts + remedy on one line — for surfaces with no hint channel."""
        return f"{self.message} {self.remedy.hint}"


#: Shared command vocabulary. Public so a remedy for a *different* condition
#: (e.g. orphaned chunks, not an index-compat verdict) can still name the same
#: two commands instead of phrasing its own string.
EMBED_UPGRADE_COMMAND = "siftd embed"
EMBED_REBUILD_COMMAND = "siftd embed --rebuild"
_REBUILD = EMBED_REBUILD_COMMAND
_UPGRADE = EMBED_UPGRADE_COMMAND


def index_remedy(kind: str, *, stored_backend_config: str | None = None) -> IndexRemedy:
    """The one remedy for an incompatibility ``kind``.

    ``schema-upgradable`` is the cheap path, and the reason this function exists:
    a described v2 index gains v3's ``chunk_events`` bridge from data already in
    the file (:func:`_upgrade_v2_to_v3`), and a plain ``siftd embed`` performs it
    (:func:`siftd.embeddings.indexer._validate_incremental_compat` →
    :func:`migrate_schema`) — no model, no re-embedding, every vector kept.
    """
    if kind == "schema-upgradable":
        return IndexRemedy(
            kind,
            hint=f"Upgrade it in place, keeping every vector: {_UPGRADE}",
            command=_UPGRADE,
            severity="info",
            rebuilds=False,
        )
    if kind == "schema-too-old":
        return IndexRemedy(
            kind,
            hint=f"This version has no in-place upgrade path; re-embed: {_REBUILD}",
            command=_REBUILD,
            severity="warning",
            rebuilds=True,
        )
    if kind == "schema-newer":
        return IndexRemedy(
            kind,
            hint=f"Upgrade siftd — or re-embed with this build: {_REBUILD}",
            command=None,  # upgrading siftd is not something `doctor fix` can run
            severity="warning",
            rebuilds=False,
        )
    if kind == "missing-metadata":
        return IndexRemedy(
            kind,
            hint=f"Re-embed to restore a self-describing index: {_REBUILD}",
            command=_REBUILD,
            severity="warning",
            rebuilds=True,
        )
    if kind in ("backend-mismatch", "model-mismatch", "dimension-mismatch"):
        restore = {
            "backend-mismatch": f"embed.backend = {stored_backend_config or '<backend>'}",
            "model-mismatch": "embed.model to the index's model",
            "dimension-mismatch": "embed.model / embed.dimensions to match the index",
        }[kind]
        return IndexRemedy(
            kind,
            hint=(
                f"Restore {restore} and run '{_UPGRADE}', "
                f"or re-embed with the configured one: {_REBUILD}"
            ),
            command=None,  # a config decision: never start a re-embed on the user's behalf
            severity="warning",
            rebuilds=False,
        )
    raise ValueError(f"unknown index compat kind: {kind!r}")


def index_compat_issues(
    *,
    current_schema_version: int,
    stored_schema: str | int | None,
    stored_backend: str | None = None,
    stored_model: str | None = None,
    stored_dimension: str | int | None = None,
    backend_name: str | None = None,
    backend_model: str | None = None,
    backend_dimension: int | None = None,
) -> list[IndexCompatIssue]:
    """Every incompatibility of a *populated* index, worst-first.

    Callers pass raw ``index_meta`` values plus whatever they know about the
    configured backend; a comparison is skipped for anything passed as None, so
    ``siftd embed --status`` (which resolves no live backend, and therefore knows
    no dimension) runs the same function as ``search`` and ``doctor``. An empty
    index has nothing to be incompatible with — callers early-out on chunk count.

    The first element is what a single-remedy surface reports; ``doctor`` reports
    them all.
    """
    issues: list[IndexCompatIssue] = []

    stored_ver = int(stored_schema) if stored_schema is not None else None
    if stored_ver != current_schema_version:
        if stored_ver is None:
            kind = "schema-too-old"
            facts = (
                f"Embeddings index predates schema versioning (v1); "
                f"this build writes v{current_schema_version}."
            )
        elif stored_ver > current_schema_version:
            kind = "schema-newer"
            facts = (
                f"Embeddings index is at schema v{stored_ver}, newer than this "
                f"build's v{current_schema_version}."
            )
        else:
            kind = "schema-upgradable" if stored_ver in _MIGRATION_STEPS else "schema-too-old"
            facts = (
                f"Embeddings index is at schema v{stored_ver}; "
                f"this build uses v{current_schema_version}."
            )
        issues.append(IndexCompatIssue(
            kind=kind,
            message=facts,
            remedy=index_remedy(kind),
            context={"stored_version": stored_ver, "current_version": current_schema_version},
        ))

    missing = [
        key for key, value in (("backend", stored_backend), ("model", stored_model))
        if value is None
    ]
    if missing:
        issues.append(IndexCompatIssue(
            kind="missing-metadata",
            message=f"Embeddings index is missing identity metadata: {', '.join(missing)}.",
            remedy=index_remedy("missing-metadata"),
            context={"missing_keys": missing},
        ))

    backend_differs = (
        stored_backend is not None
        and backend_name is not None
        and stored_backend != backend_name
    )
    if backend_differs:
        stored_model_display = f" ({stored_model})" if stored_model else ""
        current_display = f" ({backend_model})" if backend_model else ""
        issues.append(IndexCompatIssue(
            kind="backend-mismatch",
            message=(
                f"Embeddings index was built with backend {stored_backend}"
                f"{stored_model_display}; the configured backend is "
                f"{backend_name}{current_display}."
            ),
            remedy=index_remedy(
                "backend-mismatch",
                stored_backend_config=config_backend_name(stored_backend),
            ),
            context={"stored_backend": stored_backend, "current_backend": backend_name},
        ))
    elif (
        stored_model is not None
        and backend_model is not None
        and stored_model != backend_model
    ):
        # Only when the backend itself matches — a backend swap already explains the
        # model difference, and two findings for one cause is noise.
        issues.append(IndexCompatIssue(
            kind="model-mismatch",
            message=(
                f"Embeddings index was built with model {stored_model}; "
                f"the configured model is {backend_model}."
            ),
            remedy=index_remedy("model-mismatch"),
            context={"stored_model": stored_model, "current_model": backend_model},
        ))

    if stored_dimension is not None and backend_dimension is not None:
        stored_dim = int(stored_dimension)
        if stored_dim != backend_dimension:
            issues.append(IndexCompatIssue(
                kind="dimension-mismatch",
                message=(
                    f"Embeddings index vectors are {stored_dim}-dimensional; "
                    f"{backend_name or 'the configured backend'} produces "
                    f"{backend_dimension}."
                ),
                remedy=index_remedy("dimension-mismatch"),
                context={"stored_dimension": stored_dim, "current_dimension": backend_dimension},
            ))

    return issues


def read_index_identity(conn: sqlite3.Connection) -> dict:
    """Stored identity metadata + chunk count — the input to :func:`index_compat_issues`."""
    return {
        "stored_schema": get_meta(conn, "schema_version"),
        "stored_backend": get_meta(conn, "backend"),
        "stored_model": get_meta(conn, "model"),
        "stored_dimension": get_meta(conn, "dimension"),
        "chunk_count": conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
    }


def validate_index_compat(
    conn: sqlite3.Connection,
    backend_name: str,
    backend_model: str,
    backend_dimension: int,
    current_schema_version: int,
) -> None:
    """Raise if the stored index is incompatible with the current backend.

    The read path: it cannot write, so it reports the remedy :func:`index_remedy`
    decides (facts in the message, remediation on ``hint``) rather than performing
    it. An empty index (no chunks) has nothing to be incompatible with — a freshly
    created DB carries no identity metadata until build time — so only a
    *populated* index is validated.

    Raises:
        IndexCompatError: carrying ``.hint`` (the remedy) and ``.kind`` (the
            condition, so ``search_view`` can degrade and name the same remedy).
    """
    identity = read_index_identity(conn)
    if identity.pop("chunk_count") == 0:
        return

    issues = index_compat_issues(
        current_schema_version=current_schema_version,
        backend_name=backend_name,
        backend_model=backend_model,
        backend_dimension=backend_dimension,
        **identity,
    )
    if issues:
        raise IndexCompatError.from_issue(issues[0])


def config_backend_name(stored_backend: str | None) -> str:
    """Turn a stored backend name into the value the user would set in config.

    Stored names carry the ``remote:`` prefix (e.g. ``remote:voyage``); ``embed.backend``
    takes the bare preset name (``voyage``). ``fastembed`` and unknown names pass through.
    """
    if stored_backend and stored_backend.startswith("remote:"):
        return stored_backend[len("remote:"):]
    return stored_backend or "<backend>"


def prune_orphaned_chunks(
    main_conn: sqlite3.Connection,
    embeddings_conn: sqlite3.Connection,
) -> int:
    """Delete chunks whose conversation_id no longer exists in the main DB.

    Cross-database: no FK between embeddings DB and main DB, so orphans
    accumulate when conversations are deleted from main.

    Returns count of pruned chunks.
    """
    # Conversation IDs present in main DB
    main_ids = {
        row[0]
        for row in main_conn.execute("SELECT id FROM conversations").fetchall()
    }

    # Conversation IDs referenced by chunks in embeddings DB
    embed_ids = get_indexed_conversation_ids(embeddings_conn)

    orphaned_ids = embed_ids - main_ids
    if not orphaned_ids:
        return 0
    # One deletion closure, not a second hand-rolled DELETE: the same sweep has to
    # drop the chunk_events rows, the indexed_state marker, and the sidecar
    # manifest (a direct DELETE FROM chunks left all three behind).
    return delete_indexed_conversations(embeddings_conn, orphaned_ids, commit=True)
