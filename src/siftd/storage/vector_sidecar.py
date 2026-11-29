"""Lossless float32 sidecar for the embedding matrix (schema-independent).

The embeddings DB stores each vector as a BLOB row. Reading 200k × 1536 of them
means 1.2 GB of SQLite blob decode plus an L2 normalization pass — measured
1.5 s with the streamed loader, and it is paid by every `siftd search` process
(the cache is process-global and is invalidated by every ingest).

The sidecar is the same matrix, already normalized, in row-major little-endian
float32, in the same row order the loader reads (`chunks ORDER BY rowid`). It is
memory-mapped, so a load becomes: `stat` + two identity queries + two file opens.

**A file that is not this database's is never used.** The file starts with a
header carrying a per-database token stamped on the first write (stored in
``index_meta`` as ``vectors_db_token``), so a sidecar restored from another
database — or from a backup of one — is rejected after a 48-byte read instead of
silently serving another corpus's vectors. The matrix begins at that offset.

**Lossless by construction:** the file holds exactly the float32 values the
loader would compute (`embedding_blob → float32 → / ||row||`), so a query sees
bit-identical scores whether it came from the sidecar or from SQLite. No
quantization, no reordering, no dtype change. `tests/test_vector_sidecar.py`
asserts bit equality against the SQLite path.

**Identity is stored in the database, not next to the file** (`index_meta`
keys). A sidecar therefore cannot describe a different database, and there is no
second manifest to desync: every function in `storage/embeddings.py` that mutates
`chunks` calls `_invalidate_vectors_meta`, which flips `vectors_state` to
`stale`. `stale` means "do not trust it", never "delete it" — the writer may be
able to append or rewrite it, and the loader simply streams from SQLite.

**Read-only media and absence are the safe state:** no manifest, no file, a
truncated file, or a mismatched row count all fall back to the streaming SQLite
load. A sidecar can only ever be a speed-up.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import numpy as np

#: Set to `off`/`0` to disable both reading and writing the sidecar (tests, and
#: anyone who does not want a file the size of the matrix on disk).
SIDECAR_ENV = "SIFTD_VECTOR_SIDECAR"

_STATE = "vectors_state"
_TOKEN = "vectors_db_token"
_ROWS = "vectors_rows"
_TOTAL = "vectors_total"
_DIM = "vectors_dim"
_LAST_ROWID = "vectors_last_rowid"
_LAST_ID = "vectors_last_chunk_id"
_WRITTEN_AT = "vectors_written_at"
_MANIFEST_KEYS = (_STATE, _ROWS, _TOTAL, _DIM, _LAST_ROWID, _LAST_ID, _WRITTEN_AT)

#: File header: 8-byte magic, 1-byte format version, 32-byte database token,
#: padding to 48 bytes so the matrix stays 16-byte aligned.
_MAGIC = b"SIFTDV01"
_HEADER_SIZE = 48
_TOKEN_SIZE = 32

#: A build that rewrote this share of the corpus refreshes the sidecar even when
#: an append is impossible; below it, a stale file is left for the next big run
#: (rewriting 1.2 GB to save a 1.5 s load is not a trade to make per ingest).
_REWRITE_SHARE = 0.10

_BLOCK = 2048


def sidecar_enabled() -> bool:
    """Whether the sidecar may be read or written (``SIFTD_VECTOR_SIDECAR``)."""
    raw = os.environ.get(SIDECAR_ENV)
    if raw is None:
        return True
    return raw.strip().lower() not in {"0", "off", "no", "false", ""}


def sidecar_path(db_path: Path | str) -> Path:
    """``embeddings.db`` → ``embeddings.vectors.f32`` (next to the database)."""
    p = Path(db_path)
    return p.with_name(f"{p.stem}.vectors.f32")


# ---------------------------------------------------------------------------
# Manifest (lives in index_meta)
# ---------------------------------------------------------------------------

def read_manifest(conn: sqlite3.Connection) -> dict[str, str]:
    """The ``vectors_*`` manifest rows, or ``{}`` when absent."""
    rows = conn.execute(
        "SELECT key, value FROM index_meta WHERE key LIKE 'vectors_%'"
    ).fetchall()
    return {row["key"]: row["value"] for row in rows}


def mark_stale(conn: sqlite3.Connection) -> None:
    """Flag an existing sidecar as not-current (called by every chunk mutation).

    Keeps the row count/last-row identity so :func:`refresh` can still append;
    absence stays absence (nothing to invalidate).
    """
    conn.execute(
        "UPDATE index_meta SET value = 'stale' WHERE key = ? AND value != 'stale'", (_STATE,)
    )


def _stamp(conn: sqlite3.Connection, *, rows: int, total: int, dim: int, last_rowid: int,
           last_chunk_id: str, written_at: str) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)",
        [
            (_STATE, "ok"),
            (_ROWS, str(rows)),
            (_TOTAL, str(total)),
            (_DIM, str(dim)),
            (_LAST_ROWID, str(last_rowid)),
            (_LAST_ID, last_chunk_id),
            (_WRITTEN_AT, written_at),
        ],
    )


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------

def load_matrix(
    conn: sqlite3.Connection, db_path: Path | str
) -> tuple[np.ndarray, int] | None:
    """Return ``(matrix, rows)`` from a trustworthy sidecar, else ``None``.

    ``matrix`` is a read-only ``np.memmap`` that BLAS can consume directly: no
    decode, no normalization pass, and no resident copy of the matrix.
    """
    if not sidecar_enabled():
        return None
    manifest = read_manifest(conn)
    if manifest.get(_STATE) != "ok":
        return None
    try:
        rows = int(manifest[_ROWS])
        dim = int(manifest[_DIM])
        last_rowid = int(manifest[_LAST_ROWID])
        last_id = manifest[_LAST_ID]
    except (KeyError, ValueError):
        return None
    if rows <= 0 or dim <= 0:
        return None

    path = sidecar_path(db_path)
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size != _HEADER_SIZE + rows * dim * 4:
        return None  # truncated, or a different shape/corpus

    # The manifest can only be stale in ways `mark_stale` did not see (a chunk
    # promoted between databases, a hand-edited file). Three cheap identity checks
    # — an *unfiltered* COUNT(*) is served from the smallest covering index (~0 ms
    # at 200k), where `COUNT(*) WHERE embedding IS NOT NULL` scans the 1.7 GB table
    # (~170 ms, more than the map it validates):
    #   * total rows unchanged     -> catches a delete anywhere
    #   * MAX(rowid) unchanged     -> catches an append
    #   * the tail row is the same -> a replaced tail must have a higher rowid
    # The matrix/identity row count is checked by the identity scan itself, which
    # only keeps a sidecar whose rows line up exactly.
    try:
        total = int(manifest[_TOTAL])
    except (KeyError, ValueError):
        return None
    if conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] != total:
        return None
    max_rowid = conn.execute("SELECT MAX(rowid) FROM chunks").fetchone()[0]
    if max_rowid != last_rowid:
        return None
    tail = conn.execute("SELECT id FROM chunks WHERE rowid = ?", (last_rowid,)).fetchone()
    if tail is None or tail[0] != last_id:
        return None

    token = manifest.get(_TOKEN)
    if not token:
        return None
    try:
        with open(path, "rb") as fh:
            header = fh.read(_HEADER_SIZE)
    except OSError:
        return None
    if not _header_matches(header, token):
        return None  # another database's matrix: a 48-byte rejection, not a scan

    try:
        matrix = np.memmap(
            path, dtype=np.float32, mode="r", shape=(rows, dim), offset=_HEADER_SIZE
        )
    except (OSError, ValueError):
        return None
    return matrix, rows


def _header_matches(header: bytes, token: str) -> bool:
    if len(header) < _HEADER_SIZE or header[:8] != _MAGIC:
        return False
    return header[9:9 + _TOKEN_SIZE].decode("ascii", "replace") == token


def _header_for(token: str) -> bytes:
    body = token.encode("ascii")[:_TOKEN_SIZE].ljust(_TOKEN_SIZE, b"0")
    return _MAGIC + b"\x00" + body + b"\x00" * (_HEADER_SIZE - 9 - _TOKEN_SIZE)


def _db_token(conn: sqlite3.Connection) -> str:
    """This database's sidecar token, created on first use (never invalidated)."""
    row = conn.execute("SELECT value FROM index_meta WHERE key = ?", (_TOKEN,)).fetchone()
    if row is not None:
        return row["value"]
    import uuid

    token = uuid.uuid4().hex[: _TOKEN_SIZE]
    conn.execute(
        "INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)", (_TOKEN, token)
    )
    return token


# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------

def _row_count(conn: sqlite3.Connection, rowid_gt: int | None = None) -> int:
    if rowid_gt is None:
        return conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL"
        ).fetchone()[0]
    return conn.execute(
        "SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL AND rowid > ?",
        (rowid_gt,),
    ).fetchone()[0]


def _write_rows(conn: sqlite3.Connection, fh, *, dim: int, from_rowid: int | None) -> int:
    """Stream normalized float32 blocks from ``chunks`` into ``fh``.

    Constant memory: one block of ``_BLOCK`` rows is decoded, normalized in place
    and written before the next is read. Returns the number of rows written.
    """
    sql = "SELECT id, rowid, embedding FROM chunks WHERE embedding IS NOT NULL"
    params: tuple = ()
    if from_rowid is not None:
        sql += " AND rowid > ?"
        params = (from_rowid,)
    sql += " ORDER BY rowid"

    written = 0
    cur = conn.execute(sql, params)
    while True:
        block = cur.fetchmany(_BLOCK)
        if not block:
            break
        blob = b"".join(row[2] for row in block)
        matrix = np.frombuffer(blob, dtype=np.float32).reshape(len(block), dim)
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        matrix = matrix / np.where(norms == 0, 1, norms)
        fh.write(matrix.astype(np.float32, copy=False).tobytes())
        written += len(block)
    return written


def refresh(
    conn: sqlite3.Connection,
    db_path: Path | str,
    *,
    rebuilt_corpus: int = 0,
    force: bool = False,
    verbose: bool = False,
) -> str:
    """Bring the sidecar up to date after a build. Returns what it did.

    ``"skipped"`` (disabled or already current), ``"appended"``, ``"rewritten"``
    or ``"stale"`` (left alone: the change was small and an append impossible —
    reads fall back to SQLite until a rebuild or a larger change).
    """
    if not sidecar_enabled():
        return "skipped"
    manifest = read_manifest(conn)
    state = manifest.get(_STATE)
    total = _row_count(conn)
    path = sidecar_path(db_path)

    if total == 0:
        # An empty index needs no sidecar; drop a stale file so it cannot be
        # mistaken for this database's matrix.
        path.unlink(missing_ok=True)
        conn.executemany("DELETE FROM index_meta WHERE key = ?", [(k,) for k in _MANIFEST_KEYS])
        return "skipped"

    dim = _dim(conn)
    if dim <= 0:  # pragma: no cover — malformed blob
        return "stale"
    last = conn.execute(
        "SELECT rowid, id FROM chunks WHERE embedding IS NOT NULL ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    total_rows = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    stamp = _stamp_now()

    token = _db_token(conn)
    if (
        state == "ok"
        and path.exists()
        and path.stat().st_size == _HEADER_SIZE + total * dim * 4
        and _header_matches(path.open("rb").read(_HEADER_SIZE), token)
    ):
        return "skipped"

    prefix = _appendable_prefix(conn, manifest, path)
    if prefix is not None:
        last_rowid, prev_rows = prefix
        if total > prev_rows:
            # Rows are covered, not rowids: earlier deletes leave `last_rowid`
            # above the row count, so the two are never comparable.
            with open(path, "ab") as fh:
                written = _write_rows(conn, fh, dim=dim, from_rowid=last_rowid)
                fh.flush()
                os.fsync(fh.fileno())
            if written == total - prev_rows:
                _stamp(conn, rows=total, total=total_rows, dim=dim,
                       last_rowid=last[0], last_chunk_id=last[1], written_at=stamp)
                conn.commit()
                if verbose:
                    print(f"Vector sidecar appended ({written} rows).")
                return "appended"
            # A concurrent writer changed the corpus under the append: the file now
            # holds rows that are not this corpus's next rows. Discard, restamp
            # below (rewrite or leave stale).
            path.unlink(missing_ok=True)

    if not force and path.exists() and rebuilt_corpus < _REWRITE_SHARE * total:
        if verbose:
            print("Vector sidecar is stale; searches will read SQLite until a rebuild.")
        mark_stale(conn)
        conn.commit()
        return "stale"

    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(_header_for(token))
        _write_rows(conn, fh, dim=dim, from_rowid=None)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    _stamp(conn, rows=total, total=total_rows, dim=dim, last_rowid=last[0],
           last_chunk_id=last[1], written_at=stamp)
    conn.commit()
    if verbose:
        print(f"Vector sidecar written ({total} rows x {dim}).")
    return "rewritten"


def discard(db_path: Path | str) -> None:
    """Delete the sidecar file (used with a full rebuild, and by tests)."""
    sidecar_path(db_path).unlink(missing_ok=True)


def _dim(conn: sqlite3.Connection) -> int:
    raw = conn.execute(
        "SELECT LENGTH(embedding) FROM chunks WHERE embedding IS NOT NULL LIMIT 1"
    ).fetchone()
    return (int(raw[0]) // 4) if raw and raw[0] else 0


def _appendable_prefix(
    conn: sqlite3.Connection, manifest: dict[str, str], path: Path
) -> tuple[int, int] | None:
    """The rows up to here are still byte-exactly the sidecar's prefix.

    Returns ``(last covered rowid, rows covered)`` — the writer appends every row
    with a greater rowid — or ``None`` when the file cannot be extended: the file
    or manifest is absent, the prefix was mutated (a delete anywhere shifts every
    later row), or the recorded tail chunk is gone.
    """
    if not path.exists():
        return None
    try:
        rows = int(manifest[_ROWS])
        last_rowid = int(manifest[_LAST_ROWID])
        last_id = manifest[_LAST_ID]
        dim = int(manifest[_DIM])
    except (KeyError, ValueError):
        return None
    if path.stat().st_size != _HEADER_SIZE + rows * dim * 4:
        return None
    prefix_rows = _row_count_prefix(conn, last_rowid)
    if prefix_rows != rows:
        return None
    tail = conn.execute("SELECT id FROM chunks WHERE rowid = ?", (last_rowid,)).fetchone()
    if tail is None or tail[0] != last_id:
        return None
    return last_rowid, rows


def _row_count_prefix(conn: sqlite3.Connection, rowid_le: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL AND rowid <= ?", (rowid_le,)
    ).fetchone()[0]


def _stamp_now() -> str:
    import time

    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
