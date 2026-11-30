"""Lossless float32 sidecar for the embedding matrix (schema-independent).

Streaming 200k × 1536 vectors out of SQLite means 1.2 GB of blob decode plus an
L2 normalization pass, paid by every search process. The sidecar is the same
matrix — normalized, row-major little-endian float32, in the loader's row order
(`chunks ORDER BY rowid`) — memory-mapped, so a load becomes a `stat`, two
identity queries and two file opens. `tests/test_vector_loader.py` asserts bit
equality against the SQLite path.

**Append-only, with tombstones.** A live session grows between ingests, so nearly
every embed run replaces a conversation: delete some chunk rows, insert new ones.
A file whose rows are positions in the *current* corpus would have to be rewritten
from the delete onward — O(corpus) per push — and leaving it stale instead charges
every search the streamed SQLite load. So a row's position belongs to the *chunk*
(`rowid`), never to the corpus order:

* appended rows are new chunks (``rowid`` past the file's last one),
* a replaced conversation's old rows stay in place as **dead** rows (their chunk
  is gone), and delete-then-reuse of a ``rowid`` is detected by comparing the
  row's recorded chunk id and rewritten in place,
* the loader maps each live chunk to its row through ``<stem>.vectors.rows``
  (one record per row: its ``rowid`` and the chunk id it was written for), so a
  *dead* row is simply never selected. Scores are computed over the whole file
  and gathered to the live rows in live order — the order the streaming loader
  produces, so ranking and tie-breaking are unchanged.
* dead rows are compacted away on a rebuild, or when they pass
  ``_COMPACT_SHARE`` of the file (a rewrite costs ~one streamed load; it is not
  paid per push).

Four invariants, each guarded where it could be broken:

- **Lossless.** Exactly the float32 values the loader would compute. No
  quantization, no reordering, no dtype change.
- **Never another database's matrix.** Both files start with a header carrying a
  per-database token stamped on first write (``index_meta.vectors_db_token``),
  so a file restored from a backup of another corpus is rejected after a 48-byte
  read.
- **Identity lives in the database, not beside the file** (``index_meta`` keys):
  no second manifest can desync, and every mutation in `storage/embeddings.py`
  calls ``_invalidate_vectors_meta``, which flips ``vectors_state`` to
  ``stale``. ``stale`` means "do not trust", never "delete".
- **A file that cannot describe every live row is never read.** Absent,
  truncated, wrong shape, wrong token, a live chunk with no row: every one falls
  back to SQLite. The sidecar can only ever be a speed-up.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import numpy as np

#: Set to `off`/`0` to disable both reading and writing the sidecar (tests, and
#: anyone who does not want a file the size of the matrix on disk).
SIDECAR_ENV = "SIFTD_VECTOR_SIDECAR"

_STATE = "vectors_state"
_TOKEN = "vectors_db_token"
_ROWS = "vectors_rows"
_DIM = "vectors_dim"
_LAST_ROWID = "vectors_last_rowid"
_WRITTEN_AT = "vectors_written_at"
_MANIFEST_KEYS = (_STATE, _TOKEN, _ROWS, _DIM, _LAST_ROWID, _WRITTEN_AT)

#: File header: 8-byte magic, 1-byte file kind, 32-byte database token, padding to
#: 48 bytes so the payload stays 16-byte aligned. The kind keeps the two files
#: from being mistaken for each other.
_MAGIC = b"SIFTDV01"
_HEADER_SIZE = 48
_TOKEN_SIZE = 32
_KIND_MATRIX = 1
_KIND_ROWS = 2

#: One row of the position index: the chunk whose vector lives at this row, and
#: the chunk id that row was written for. The id is what tells an *append*-only
#: file that a reused ``rowid`` (SQLite reuses the max after a tail delete) now
#: names a different chunk, whose vector must replace the dead row's.
_ROW_DTYPE = np.dtype([("rowid", "<i8"), ("id", "S32")])

#: Dead rows are compacted once they pass this share of the file (and this many
#: rows, so a small index does not rewrite itself over one replaced conversation).
_COMPACT_SHARE = 0.25
_COMPACT_FLOOR = 2048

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


def rows_path(db_path: Path | str) -> Path:
    """``embeddings.db`` → ``embeddings.vectors.rows`` (the position index)."""
    p = Path(db_path)
    return p.with_name(f"{p.stem}.vectors.rows")


@dataclass(frozen=True)
class Sidecar:
    """A mapped, trustworthy sidecar: the matrix plus its row identity."""

    matrix: np.ndarray  # (rows, dim) float32, L2-normalized, read-only memmap
    rows: np.ndarray  # (rows,) _ROW_DTYPE, read-only memmap
    dim: int

    @property
    def n(self) -> int:
        return int(self.matrix.shape[0])


# ---------------------------------------------------------------------------
# Manifest (lives in index_meta)
# ---------------------------------------------------------------------------

def read_manifest(conn: sqlite3.Connection) -> dict[str, str]:
    """The ``vectors_*`` manifest rows, or ``{}`` when absent."""
    # Positional access: the manifest is read from connections opened with and
    # without `sqlite3.Row` (the indexer opens its own, the bench builds a
    # synthetic index on a plain connection).
    rows = conn.execute(
        "SELECT key, value FROM index_meta WHERE key LIKE 'vectors_%'"
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def mark_stale(conn: sqlite3.Connection) -> None:
    """Flag an existing sidecar as not-current (called by every chunk mutation).

    Keeps the row count and last rowid so :func:`refresh` can still append;
    absence stays absence (nothing to invalidate).
    """
    conn.execute(
        "UPDATE index_meta SET value = 'stale' WHERE key = ? AND value != 'stale'", (_STATE,)
    )


def _stamp(conn: sqlite3.Connection, *, rows: int, dim: int, last_rowid: int,
           written_at: str) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)",
        [
            (_STATE, "ok"),
            (_ROWS, str(rows)),
            (_DIM, str(dim)),
            (_LAST_ROWID, str(last_rowid)),
            (_WRITTEN_AT, written_at),
        ],
    )


def _clear_manifest(conn: sqlite3.Connection) -> None:
    conn.executemany(
        "DELETE FROM index_meta WHERE key = ?", [(k,) for k in _MANIFEST_KEYS]
    )


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------

def load_sidecar(conn: sqlite3.Connection, db_path: Path | str) -> Sidecar | None:
    """Return a trustworthy sidecar, else ``None``.

    ``matrix`` is a read-only ``np.memmap`` that BLAS can consume directly: no
    decode, no normalization pass, and no resident copy of the matrix. Whether it
    covers every *live* chunk is decided by the caller's identity scan
    (``embeddings._EmbeddingCache._identity_snapshot``) — that is the only place
    that knows the live set, and it can compare without reading a blob.
    """
    if not sidecar_enabled():
        return None
    manifest = read_manifest(conn)
    if manifest.get(_STATE) != "ok":
        return None
    return _map_files(manifest, db_path)


def _map_files(manifest: dict[str, str], db_path: Path | str) -> Sidecar | None:
    """Map the two files when they are shaped and stamped for this database.

    Ignores ``vectors_state``: the writer must be able to append to a file a
    mutation has marked stale. Readers go through :func:`load_sidecar`, which
    requires the state as well.
    """
    try:
        rows = int(manifest[_ROWS])
        dim = int(manifest[_DIM])
    except (KeyError, ValueError):
        return None
    if rows <= 0 or dim <= 0:
        return None
    token = manifest.get(_TOKEN)
    if not token:
        return None

    matrix_path = sidecar_path(db_path)
    rows_file = rows_path(db_path)
    try:
        if matrix_path.stat().st_size != _HEADER_SIZE + rows * dim * 4:
            return None  # truncated, or a different shape/corpus
        if rows_file.stat().st_size != _HEADER_SIZE + rows * _ROW_DTYPE.itemsize:
            return None
    except OSError:
        return None
    if not (
        _header_matches(_read_header(matrix_path), token, _KIND_MATRIX)
        and _header_matches(_read_header(rows_file), token, _KIND_ROWS)
    ):
        return None  # another database's files: a 48-byte rejection, not a scan

    try:
        matrix = np.memmap(
            matrix_path, dtype=np.float32, mode="r", shape=(rows, dim), offset=_HEADER_SIZE
        )
        row_map = np.memmap(
            rows_file, dtype=_ROW_DTYPE, mode="r", shape=(rows,), offset=_HEADER_SIZE
        )
    except (OSError, ValueError):
        return None
    return Sidecar(matrix=matrix, rows=row_map, dim=dim)


def _read_header(path: Path) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read(_HEADER_SIZE)
    except OSError:
        return b""


def _header_matches(header: bytes, token: str, kind: int) -> bool:
    if len(header) < _HEADER_SIZE or header[:8] != _MAGIC:
        return False
    if header[8] != kind:
        return False
    return header[9:9 + _TOKEN_SIZE].decode("ascii", "replace") == token


def _header_for(token: str, kind: int) -> bytes:
    body = token.encode("ascii")[:_TOKEN_SIZE].ljust(_TOKEN_SIZE, b"0")
    return (
        _MAGIC + bytes([kind]) + body + b"\x00" * (_HEADER_SIZE - 9 - _TOKEN_SIZE)
    )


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

def _dim(conn: sqlite3.Connection) -> int:
    raw = conn.execute(
        "SELECT LENGTH(embedding) FROM chunks WHERE embedding IS NOT NULL LIMIT 1"
    ).fetchone()
    return (int(raw[0]) // 4) if raw and raw[0] else 0


#: The writer's identity scan; see ``storage.embeddings._IDENTITY_SQL`` for why
#: there is no ``ORDER BY`` and why it must stay on the covering index.
_LIVE_ROWS_SQL = "SELECT rowid, id FROM chunks WHERE embedding IS NOT NULL"


def in_rowid_order(rowids: list[int], *columns: list[str]):
    """``rowids`` as int64 (and each parallel string column) in ascending rowid order.

    The identity scans select no ``ORDER BY``: the covering index behind them
    (``storage.embeddings.IDENTITY_INDEX``) is keyed by chunk id — an index cannot
    be keyed on ``rowid`` — and sorting in SQL costs more than reading the index
    pages it saves (measured at 200k chunks: index scan + numpy sort 25 ms vs
    167 ms for index scan + ``ORDER BY rowid``). Rowid order is the loader's
    order, so it is restored here once, in bulk.
    """
    rows = np.asarray(rowids, dtype=np.int64)
    if rows.size < 2 or bool(np.all(rows[1:] > rows[:-1])):
        return (rows, *columns)
    order = np.argsort(rows, kind="stable")
    perm = order.tolist()
    return (rows[order], *([column[i] for i in perm] for column in columns))


def _live_rows(conn: sqlite3.Connection) -> tuple[np.ndarray, list[str]]:
    """Every live chunk's rowid and id, in rowid order (the loader's order).

    Reads two small columns out of the identity covering index, never a row's
    text or embedding — that is the price of knowing exactly which chunks the
    file must cover, and it is paid once per embed run rather than per search.
    """
    rowids: list[int] = []
    ids: list[str] = []
    cur = conn.execute(_LIVE_ROWS_SQL)
    while True:
        block = cur.fetchmany(_BLOCK)
        if not block:
            break
        for rowid, chunk_id in block:
            rowids.append(int(rowid))
            ids.append(chunk_id)
    return in_rowid_order(rowids, ids)


def _write_vectors(conn: sqlite3.Connection, fh, *, dim: int,
                   from_rowid: int | None) -> int:
    """Stream normalized float32 rows from ``chunks`` into ``fh``.

    Constant memory: one block of ``_BLOCK`` rows is decoded, normalized in
    place and written before the next is read. ``from_rowid`` limits the write to
    the rows past it (an append); ``None`` writes every row (a rewrite).
    """
    sql = "SELECT id, embedding FROM chunks WHERE embedding IS NOT NULL"
    params: tuple = ()
    if from_rowid is not None:
        sql += " AND rowid > ?"
        params = (int(from_rowid),)
    sql += " ORDER BY rowid"

    written = 0
    cur = conn.execute(sql, params)
    while True:
        block = cur.fetchmany(_BLOCK)
        if not block:
            break
        blob = b"".join(row[1] for row in block)
        matrix = np.frombuffer(blob, dtype=np.float32).reshape(len(block), dim)
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        matrix = matrix / np.where(norms == 0, 1, norms)
        fh.write(matrix.astype(np.float32, copy=False).tobytes())
        written += len(block)
    return written


def _encode_ids(ids) -> np.ndarray:
    return np.array([str(i).encode("utf-8") for i in ids], dtype="S32")


def _write_rows_records(fh, rowids: np.ndarray, ids: list[str]) -> None:
    """Write the position-index records for a run of chunk rowids."""
    records = np.zeros(len(rowids), dtype=_ROW_DTYPE)
    records["rowid"] = rowids
    records["id"] = _encode_ids(ids)
    fh.write(records.tobytes())


def _vectors_in_rowid_order(conn: sqlite3.Connection, rowids: np.ndarray, dim: int) -> np.ndarray:
    """Read + normalize the vectors of ``rowids`` (bounded by the change)."""
    sql = (
        "SELECT embedding FROM chunks WHERE embedding IS NOT NULL AND rowid IN ("
        + ",".join("?" * len(rowids))
        + ") ORDER BY rowid"
    )
    rows = conn.execute(sql, tuple(int(r) for r in rowids)).fetchall()
    matrix = np.frombuffer(b"".join(r[0] for r in rows), dtype=np.float32).reshape(len(rows), dim)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.where(norms == 0, 1, norms)


def refresh(conn: sqlite3.Connection, db_path: Path | str, *, verbose: bool = False) -> str:
    """Bring the sidecar up to date after a build. Returns what it did.

    ``"skipped"`` (disabled, empty index, or already covering every live chunk),
    ``"appended"`` (new chunks only; cost proportional to them), ``"patched"``
    (a reused ``rowid``: a dead row rewritten in place) or ``"rewritten"`` (first
    build, a shape/token mismatch, a gap, or dead rows past the compaction
    threshold).
    """
    if not sidecar_enabled():
        return "skipped"
    live_rowids, live_ids = _live_rows(conn)
    if len(live_rowids) == 0:
        discard(db_path)
        _clear_manifest(conn)
        conn.commit()
        return "skipped"

    dim = _dim(conn)
    if dim <= 0:  # pragma: no cover — malformed blob
        return "skipped"
    token = _db_token(conn)
    side = _map_files(read_manifest(conn), db_path)

    if side is not None and side.dim != dim:
        side = None  # a dimension change cannot be appended to

    if side is None:
        return _rewrite(conn, db_path, live_rowids, live_ids, dim, token, verbose)

    file_rowids = np.array(side.rows["rowid"], dtype=np.int64)
    file_ids = np.array(side.rows["id"])
    last_rowid = int(file_rowids[-1])

    pos = np.searchsorted(file_rowids, live_rowids)
    in_range = pos < side.n
    covered = np.zeros(len(live_rowids), dtype=bool)
    if in_range.any():
        hit_pos = pos[in_range]
        same_row = file_rowids[hit_pos] == live_rowids[in_range]
        same_chunk = file_ids[hit_pos] == _encode_ids(live_ids)[in_range]
        covered[in_range] = same_row & same_chunk

    dead = side.n - int(covered.sum())
    new = ~covered
    new_rowids = live_rowids[new]
    new_ids = [live_ids[i] for i in np.flatnonzero(new)]

    # A new chunk below the file's last row is either a reused `rowid` (its dead
    # row can be rewritten in place) or a hole (the row was never written: only a
    # rewrite keeps the id map ordered).
    patch: list[tuple[int, int, str]] = []
    append_rowids: list[int] = []
    append_ids: list[str] = []
    for rowid, chunk_id in zip(new_rowids.tolist(), new_ids, strict=True):
        if rowid <= last_rowid:
            slot = int(np.searchsorted(file_rowids, rowid))
            if slot < side.n and int(file_rowids[slot]) == rowid:
                patch.append((slot, rowid, chunk_id))
            else:
                return _rewrite(conn, db_path, live_rowids, live_ids, dim, token, verbose)
        else:
            append_rowids.append(rowid)
            append_ids.append(chunk_id)

    if dead > _COMPACT_FLOOR and dead > _COMPACT_SHARE * side.n:
        return _rewrite(conn, db_path, live_rowids, live_ids, dim, token, verbose)

    if not patch and not append_rowids:
        _stamp(conn, rows=side.n, dim=dim, last_rowid=last_rowid, written_at=_stamp_now())
        conn.commit()
        return "skipped"

    matrix_file = sidecar_path(db_path)
    rows_file = rows_path(db_path)
    file_rows = side.n
    if patch:
        block = _ROW_DTYPE.itemsize
        with open(matrix_file, "r+b") as mfh, open(rows_file, "r+b") as rfh:
            for slot, rowid, chunk_id in patch:
                vector = _vectors_in_rowid_order(
                    conn, np.asarray([rowid], dtype=np.int64), dim
                )
                mfh.seek(_HEADER_SIZE + slot * dim * 4)
                mfh.write(vector.astype(np.float32, copy=False).tobytes())
                rfh.seek(_HEADER_SIZE + slot * block)
                _write_rows_records(rfh, np.asarray([rowid], dtype=np.int64), [chunk_id])
            mfh.flush()
            os.fsync(mfh.fileno())
            rfh.flush()
            os.fsync(rfh.fileno())
    if append_rowids:
        rowids_arr = np.asarray(append_rowids, dtype=np.int64)
        with open(matrix_file, "ab") as fh:
            written = _write_vectors(conn, fh, dim=dim, from_rowid=last_rowid)
            fh.flush()
            os.fsync(fh.fileno())
        if written != len(append_rowids):  # pragma: no cover — concurrent delete
            discard(db_path)
            _clear_manifest(conn)
            conn.commit()
            return "skipped"
        with open(rows_file, "ab") as fh:
            _write_rows_records(fh, rowids_arr, append_ids)
            fh.flush()
            os.fsync(fh.fileno())
        file_rows += len(append_rowids)

    _stamp(
        conn,
        rows=file_rows,
        dim=dim,
        last_rowid=int(live_rowids[-1]),
        written_at=_stamp_now(),
    )
    conn.commit()
    if verbose:
        print(
            f"Vector sidecar updated ({len(append_rowids)} appended, {len(patch)} patched)."
        )
    return "patched" if patch and not append_rowids else "appended"


def _rewrite(conn: sqlite3.Connection, db_path: Path | str, live_rowids: np.ndarray,
             live_ids: list[str], dim: int, token: str, verbose: bool) -> str:
    """Write both files from scratch, in live rowid order, and stamp them current."""
    matrix_path = sidecar_path(db_path)
    rows_file = rows_path(db_path)
    tmp = matrix_path.with_suffix(matrix_path.suffix + ".tmp")
    tmp_rows = rows_file.with_suffix(rows_file.suffix + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(_header_for(token, _KIND_MATRIX))
        written = _write_vectors(conn, fh, dim=dim, from_rowid=None)
        fh.flush()
        os.fsync(fh.fileno())
    if written != len(live_rowids):
        # A concurrent writer deleted rows under the rewrite, so the pairs of
        # vector and id would be misaligned. Publish nothing: searches stream from
        # SQLite until a refresh succeeds.
        tmp.unlink(missing_ok=True)
        discard(db_path)
        _clear_manifest(conn)
        conn.commit()
        return "skipped"
    with open(tmp_rows, "wb") as fh:
        fh.write(_header_for(token, _KIND_ROWS))
        _write_rows_records(fh, live_rowids, live_ids)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, matrix_path)
    os.replace(tmp_rows, rows_file)
    _stamp(
        conn,
        rows=written,
        dim=dim,
        last_rowid=int(live_rowids[-1]),
        written_at=_stamp_now(),
    )
    conn.commit()
    if verbose:
        print(f"Vector sidecar written ({written} rows x {dim}).")
    return "rewritten"


def discard(db_path: Path | str) -> None:
    """Delete both sidecar files (used with a full rebuild, and by tests)."""
    sidecar_path(db_path).unlink(missing_ok=True)
    rows_path(db_path).unlink(missing_ok=True)


def _stamp_now() -> str:
    import time

    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
