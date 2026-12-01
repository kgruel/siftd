"""S3 — vector loader, candidate masking, cache safety, determinism.

Four invariants, one test class each:

* **Residency is bounded and lossless.** The matrix is allocated once and filled
  in blocks (never `fetchall` + join + copy), and when a memory-mapped float32
  sidecar is used the values are *bit-identical* to the SQLite decode — a load
  may get faster, never different.
* **The sidecar can only be a speed-up.** Every chunk mutation marks it stale,
  and a stale/absent/truncated/foreign/mismatched sidecar falls back to
  streaming. Nothing about a wrong sidecar is allowed to reach a score.
* **One closure per mutation.** `chunk_events` rows, `indexed_state` and the
  sidecar manifest move together, so the bridge cannot describe a corpus that no
  longer exists.
* **Ranking is deterministic.** Candidate order is hash-seed independent, and the
  gather and mask scope paths produce the same winners in the same order — ties
  included — because `_top_k` is canonical `(-score, ascending row)`.
"""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

pytestmark = pytest.mark.embeddings

from siftd.storage import embeddings as estore
from siftd.storage import vector_sidecar as sidecar
from siftd.storage.embeddings import (
    _top_k,
    chunks_for_events,
    clear_all,
    delete_indexed_conversations,
    open_embeddings_db,
    migrate_schema,
    prune_orphaned_chunks,
    search_similar,
    set_meta,
    store_chunk,
)
from siftd.storage.vector_sidecar import SIDECAR_ENV, refresh as refresh_sidecar

DIM = 8


def _vectors(n, *, dim=DIM, per_conv=2, seed=0, identical=False):
    """Deterministic embeddings: distinct unless ``identical`` (forces ties)."""
    rng = np.random.default_rng(seed)
    rows = []
    for i in range(n):
        if identical:
            rows.append([1.0] + [0.0] * (dim - 1))
        else:
            rows.append(rng.standard_normal(dim).tolist())
    return rows


def _stack(conn, n, *, dim=DIM, per_conv=2, seed=0, identical=False, prefix="c",
           commit=True):
    """Store ``n`` chunks across ``n // per_conv`` conversations, with source ids."""
    chunk_ids = []
    for i, emb in enumerate(_vectors(n, dim=dim, seed=seed, identical=identical)):
        chunk_ids.append(
            store_chunk(
                conn,
                f"{prefix}{i // per_conv:04d}",
                "exchange",
                f"chunk text {i}",
                emb,
                token_count=3,
                source_ids=[f"e{i}", f"e{i}b"],
                commit=False,
            )
        )
    if commit:
        conn.commit()
    return chunk_ids


def _stack_interleaved(conn, n, *, convs=20, dim=DIM, seed=0):
    """Chunks round-robin over conversations: rowid order != conversation order.

    Without this shape, "sort the gathered row indices" looks like a no-op (sorted
    conversation ids happen to map to ascending rowids) and the tie-order tests
    would pass on luck.
    """
    chunk_ids = []
    for i, emb in enumerate(_vectors(n, dim=dim, seed=seed, identical=True)):
        chunk_ids.append(
            store_chunk(
                conn,
                f"k{i % convs:04d}",
                "exchange",
                f"chunk text {i}",
                emb,
                token_count=3,
                source_ids=[f"e{i}"],
                commit=False,
            )
        )
    conn.commit()
    return chunk_ids


@pytest.fixture(autouse=True)
def _fresh_cache():
    """Every test starts and ends with no resident matrix."""
    estore._embedding_cache.invalidate()
    yield
    estore._embedding_cache.invalidate()


# ---------------------------------------------------------------------------
# Top-k selection: canonical and never drops results
# ---------------------------------------------------------------------------

class TestTopK:
    def test_fewer_unmasked_rows_than_the_limit_keeps_them_all(self):
        """The mask boundary is not a ranking boundary (0 < unmasked < limit)."""
        scores = np.array([0.9, 0.4, -np.inf, -np.inf, -np.inf], dtype=np.float32)
        assert list(_top_k(scores, 300)) == [0, 1]

    def test_fewer_unmasked_than_the_limit_in_the_partition_branch(self):
        """n > limit with fewer unmasked rows than limit (the -inf k-boundary).

        This is the branch where the k-th value is a mask boundary: returning
        "only the boundary group" would return nothing at all.
        """
        scores = np.array([0.9, 0.5, 0.2] + [-np.inf] * 7, dtype=np.float32)
        assert list(_top_k(scores, 8)) == [0, 1, 2]

    def test_all_rows_masked_is_empty(self):
        scores = np.full(5, -np.inf, dtype=np.float32)
        assert list(_top_k(scores, 3)) == []

    def test_ties_break_by_ascending_row_index(self):
        scores = np.zeros(6, dtype=np.float32)
        assert list(_top_k(scores, 3)) == [0, 1, 2]

    def test_boundary_ties_are_ordered_canonically(self):
        # Top 3 by score; rows 1/3/4 tie at 0.5 and must resolve by index.
        scores = np.array([0.9, 0.5, 0.7, 0.5, 0.5, 0.1], dtype=np.float32)
        assert list(_top_k(scores, 3)) == [0, 2, 1]

    def test_selection_is_permutation_invariant(self):
        rng = np.random.default_rng(7)
        scores = rng.random(200).astype(np.float32)
        scores[::5] = 0.5  # plenty of ties
        base = list(_top_k(scores, 25))
        for _ in range(5):
            perm = rng.permutation(len(scores))
            shuffled = scores[perm]
            got = [int(perm[i]) for i in _top_k(shuffled, 25)]
            # Same winners; ties may map to different-but-equal-score rows, so
            # compare the score multiset and the leading (strictly ordered) part.
            assert sorted(scores[got].tolist(), reverse=True) == sorted(
                scores[base].tolist(), reverse=True
            )
            assert got[:10] == base[:10] or _no_tie_at_boundary(scores, base)

    def test_end_to_end_masked_boundary_keeps_every_unmasked_row(self, tmp_path, monkeypatch):
        """Mask path (scope most of the corpus), limit above the unmasked count."""
        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            _stack(conn, 50, per_conv=2)  # 25 conversations
            scope = {f"c{i:04d}" for i in range(23)}  # 46 of 50 rows -> mask path
            monkeypatch.setattr(estore, "_MASK_SCOPE_SHARE", 0.0)
            # limit (48) < corpus (50) but > unmasked (46): the partition branch.
            results = search_similar(conn, [1.0] * DIM, limit=48, conversation_ids=scope)
            assert len(results) == 46
            # ...and the 4 excluded rows really are excluded.
            assert {r["conversation_id"] for r in results} == scope
        finally:
            conn.close()

    def test_end_to_end_fewer_in_scope_chunks_than_the_limit(self, tmp_path):
        """RRF asks for 300; a 4-chunk scope must return 4, not 0."""
        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            _stack(conn, 50, per_conv=2)  # 25 conversations
            scope = {"c0000", "c0001"}
            results = search_similar(
                conn, [1.0] * DIM, limit=300, conversation_ids=scope
            )
            assert len(results) == 4
            assert {r["conversation_id"] for r in results} == scope
        finally:
            conn.close()


def _no_tie_at_boundary(scores, top_idx):
    ordered = scores[top_idx]
    return ordered[-1] > scores[np.argsort(-scores)][len(top_idx)]


# ---------------------------------------------------------------------------
# Scope paths: gather and mask must agree exactly
# ---------------------------------------------------------------------------

class TestScopePathsAgree:
    def _pair(self, conn, monkeypatch, **kwargs):
        monkeypatch.setattr(estore, "_MASK_SCOPE_SHARE", 0.0)  # force mask
        masked = search_similar(conn, [1.0] * DIM, **kwargs)
        monkeypatch.setattr(estore, "_MASK_SCOPE_SHARE", 1.0)  # force gather
        gathered = search_similar(conn, [1.0] * DIM, **kwargs)
        return masked, gathered

    def test_gather_and_mask_return_the_same_rows_and_order(self, tmp_path, monkeypatch):
        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            _stack(conn, 120, per_conv=3)
            scope = {f"c{i:04d}" for i in range(0, 30, 2)}
            masked, gathered = self._pair(
                conn, monkeypatch, limit=20, conversation_ids=scope
            )
            assert [r["chunk_id"] for r in masked] == [r["chunk_id"] for r in gathered]
            assert [r["score"] for r in masked] == [r["score"] for r in gathered]
        finally:
            conn.close()

    def test_gather_and_mask_agree_on_ties(self, tmp_path, monkeypatch):
        """Identical vectors everywhere: only the tie-breaking rule decides."""
        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            _stack_interleaved(conn, 60, convs=20)
            scope = {f"k{i:04d}" for i in range(0, 12, 3)}
            masked, gathered = self._pair(
                conn, monkeypatch, limit=6, conversation_ids=scope
            )
            assert [r["chunk_id"] for r in masked] == [r["chunk_id"] for r in gathered]
        finally:
            conn.close()

    def test_exclude_masks_matches_subtracting_the_scope(self, tmp_path):
        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            _stack(conn, 40, per_conv=2)
            keep = {f"c{i:04d}" for i in range(10)}
            drop = {f"c{i:04d}" for i in range(10, 20)}
            excluded = search_similar(
                conn, [1.0] * DIM, limit=10, exclude_conversation_ids=drop
            )
            positive = search_similar(
                conn, [1.0] * DIM, limit=10, conversation_ids=keep
            )
            assert {r["conversation_id"] for r in excluded}.isdisjoint(drop)
            assert [r["chunk_id"] for r in positive] == [r["chunk_id"] for r in excluded]
        finally:
            conn.close()


_HASHSEED_SCRIPT = """
import sys
import numpy as np
sys.path.insert(0, {src!r})
from pathlib import Path

from siftd.storage.embeddings import open_embeddings_db, store_chunk, search_similar

db = Path({db!r})
conn = open_embeddings_db(db)
rng = np.random.default_rng(0)
# Round-robin conversations: rowid order must not follow conversation order,
# otherwise a hash-order-dependent candidate list would still look sorted.
for i in range(80):
    emb = [1.0, 0.0, 0.0, 0.0]
    store_chunk(conn, "k%03d" % (i % 20), "exchange", "t%d" % i, emb,
                source_ids=["e%d" % i], commit=False)
conn.commit()
# Hash order of a set of strings differs between seeds; the ranked output must not.
scope = {{"k%03d" % i for i in range(0, 20, 2)}}
for r in search_similar(conn, [1.0, 0.0, 0.0, 0.0], limit=5,
                        conversation_ids=scope):
    print(r["chunk_id"], repr(r["score"]))
"""

_REEMBED_SCRIPT = '''
import sys
sys.path.insert(0, {src!r})
from pathlib import Path
from siftd.storage import embeddings as estore
from siftd.storage.vector_sidecar import refresh

db = Path({db!r})
conn = estore.open_embeddings_db(db)
estore.delete_indexed_conversations(conn, {{"c0009"}}, commit=True)
for i in range(2):
    estore.store_chunk(conn, "c0009", "exchange", f"rewritten chunk {{i}}",
                       [0.0] * 7 + [1.0], source_ids=[f"e{{i}}"], commit=False)
conn.commit()
print(refresh(conn, db))
'''


def test_ranking_is_identical_across_hash_seeds(tmp_path):
    db = tmp_path / "embeddings.db"
    script = tmp_path / "rank.py"
    src = str((__import__("pathlib").Path(__file__).parent.parent / "src").resolve())
    script.write_text(_HASHSEED_SCRIPT.format(src=src, db=str(db)))
    outputs = set()
    for seed in ("0", "1", "12345"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        out = subprocess.run(
            [sys.executable, str(script)], capture_output=True, text=True, env=env,
            timeout=120,
        )
        assert out.returncode == 0, out.stderr[-2000:]
        outputs.add(out.stdout)
    assert len(outputs) == 1, outputs

# ---------------------------------------------------------------------------
# Identity scans: the covering index, not the chunk rows
# ---------------------------------------------------------------------------

def _plan(conn, sql: str) -> list[str]:
    return [row[-1] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}")]


class TestIdentityScanPlans:
    """Both identity scans must read the covering index, never a chunk row.

    The loader (``_identity_snapshot``) and the sidecar's refresh (``_live_rows``)
    both ask "which chunks are live, and in which rowid order". Answering that
    from the table means visiting every row, whose ``text`` and ~1.5 KB embedding
    blob make it a 3.9 GB read at 460k chunks (measured 11 s cold). The partial
    covering index holds exactly the columns needed, and only for live rows.

    Pinned rather than assumed, because the planner's preference is not a
    contract and one detail flips it: with ``ORDER BY rowid`` SQLite correctly
    picks the *table* scan instead (the table is already in rowid order), which
    is why the queries restore that order in numpy. Reviewed with
    ``EXPLAIN QUERY PLAN`` on a 200k-chunk index: index scan 140 ms and no sort,
    ``ORDER BY rowid`` 167 ms and a temp b-tree, table scan 143 ms.
    """

    _QUERIES = (estore._IDENTITY_SQL, sidecar._LIVE_ROWS_SQL)

    def test_the_scans_use_the_covering_index_unsorted(self, tmp_path):
        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            _stack(conn, 20)
            assert conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
                (estore.IDENTITY_INDEX,),
            ).fetchone()
            for sql in self._QUERIES:
                plan = _plan(conn, sql)
                assert any(f"USING INDEX {estore.IDENTITY_INDEX}" in line for line in plan), plan
                assert not any("TEMP B-TREE" in line for line in plan), plan
                assert not any(line == "SCAN chunks" for line in plan), plan
        finally:
            conn.close()

    def test_the_index_covers_exactly_the_live_rows(self, tmp_path):
        """A partial index: a chunk with no embedding is not in it."""
        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            _stack(conn, 4)
            conn.execute(
                "INSERT INTO chunks (id, conversation_id, chunk_type, text, embedding,"
                " token_count, source_ids, created_at) VALUES"
                " ('no-embedding', 'c0000', 'exchange', 'x', NULL, 1, NULL, '2025-01-01')"
            )
            conn.commit()
            rows = conn.execute(estore._IDENTITY_SQL).fetchall()
            assert [r[0] for r in rows] != [] and len(rows) == 4
            # ...and the rowid order helper is what the callers rely on.
            rowids = [r[0] for r in rows]
            ordered, ids = sidecar.in_rowid_order(rowids, [r[1] for r in rows])
            assert ordered.tolist() == sorted(rowids)
            assert ids == [i for _, i in sorted(zip(rowids, [r[1] for r in rows], strict=True))]
        finally:
            conn.close()

    def test_an_existing_index_gains_the_covering_index_once(self, tmp_path):
        """Create-if-missing convergence: the version stamp does not describe indexes."""
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 12)
            set_meta(conn, "schema_version", "3")
            conn.execute(f"DROP INDEX {estore.IDENTITY_INDEX}")
            conn.commit()

            assert estore.migrate_schema(conn, current=3) is None  # no version change
            assert conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
                (estore.IDENTITY_INDEX,),
            ).fetchone()
            # Idempotent: a second run touches nothing (the catalog check short-circuits).
            traces: list[str] = []
            conn.set_trace_callback(traces.append)
            try:
                estore.migrate_schema(conn, current=3)
            finally:
                conn.set_trace_callback(None)
            assert not [sql for sql in traces if "CREATE INDEX" in sql.upper()], traces
        finally:
            conn.close()

    def test_in_rowid_order_does_not_reorder_a_sorted_scan(self):
        ordered, ids = sidecar.in_rowid_order([1, 2, 3], ["a", "b", "c"])
        assert ordered.tolist() == [1, 2, 3] and ids == ["a", "b", "c"]
        ordered, ids = sidecar.in_rowid_order([3, 1, 2], ["c", "a", "b"])
        assert ordered.tolist() == [1, 2, 3] and ids == ["a", "b", "c"]
        ordered, ids = sidecar.in_rowid_order([], [])
        assert ordered.size == 0 and ids == []



# ---------------------------------------------------------------------------
# Loader: bounded residency, lossless sidecar, on-demand payload
# ---------------------------------------------------------------------------

class TestLoader:
    def test_matrix_rows_are_unit_norm(self, tmp_path):
        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            _stack(conn, 20)
            snap = estore._embedding_cache.snapshot(conn, str(tmp_path / "embeddings.db"))
            norms = np.linalg.norm(snap.matrix, axis=1)
            assert np.allclose(norms, 1.0, atol=1e-6)
        finally:
            conn.close()

    def test_sidecar_and_sqlite_paths_are_bit_identical(self, tmp_path, monkeypatch):
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 40)
            assert refresh_sidecar(conn, db) == "rewritten"

            cache = estore._embedding_cache
            cache.invalidate()
            mapped = cache.snapshot(conn, str(db))
            assert isinstance(mapped.matrix, np.memmap)

            cache.invalidate()
            monkeypatch.setenv(SIDECAR_ENV, "off")
            streamed = cache.snapshot(conn, str(db))
            assert isinstance(streamed.matrix, np.ndarray)
            assert not isinstance(streamed.matrix, np.memmap)

            assert np.array_equal(mapped.matrix, streamed.matrix)
            assert mapped.chunk_ids == streamed.chunk_ids
            assert mapped.conversation_ids == streamed.conversation_ids
            assert mapped.conv_id_to_indices == streamed.conv_id_to_indices
        finally:
            conn.close()

    def test_loader_grows_when_a_writer_appends_mid_load(self, tmp_path, monkeypatch):
        """The count that sizes the matrix can be beaten by a concurrent append."""
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 30)
            real = estore._chunk_shape

            def short(conn_):
                n, dim, empty = real(conn_)
                return max(n - 3, 1), dim, empty

            monkeypatch.setattr(estore, "_chunk_shape", short)
            snap = estore._embedding_cache.snapshot(conn, str(db))
            assert snap.n == 30
            assert np.allclose(np.linalg.norm(snap.matrix, axis=1), 1.0, atol=1e-6)
        finally:
            conn.close()

    def test_empty_index_loads_an_empty_matrix(self, tmp_path):
        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            snap = estore._embedding_cache.snapshot(conn, str(tmp_path / "embeddings.db"))
            assert snap.n == 0
            assert snap.matrix.shape == (0, 0)
            assert search_similar(conn, [1.0] * DIM, limit=5) == []
        finally:
            conn.close()

    def test_text_is_read_for_winners_only(self, tmp_path):
        """Text/source_ids are not cached; they come back from the payload query."""
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 25)
            payload_sql = []
            conn.set_trace_callback(
                lambda sql: payload_sql.append(sql) if "FROM chunks WHERE id IN" in sql else None
            )
            results = search_similar(conn, [1.0] * DIM, limit=3)
            conn.set_trace_callback(None)
            assert len(payload_sql) == 1
            assert len(results) == 3
            for r in results:
                row = conn.execute(
                    "SELECT text FROM chunks WHERE id = ?", (r["chunk_id"],)
                ).fetchone()
                assert r["text"] == row[0]
                assert r["source_ids"] == [f"{r['source_ids'][0]}", f"{r['source_ids'][0]}b"]
            assert not hasattr(estore._embedding_cache, "texts")
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Cache lifecycle: release, in-flight safety, one load per stampede
# ---------------------------------------------------------------------------

class TestCacheLifecycle:
    def test_invalidate_releases_the_matrix(self, tmp_path):
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 10)
            estore._embedding_cache.snapshot(conn, str(db))
            assert estore._embedding_cache.embeddings_normalized is not None
            estore._embedding_cache.invalidate()
            assert estore._embedding_cache.embeddings_normalized is None
            assert estore._embedding_cache.chunk_ids == []
            assert estore._embedding_cache._snapshot is None
        finally:
            conn.close()

    def test_an_inflight_snapshot_survives_invalidate(self, tmp_path):
        """A write in another thread must not free the matrix under a scan."""
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 10)
            snap = estore._embedding_cache.snapshot(conn, str(db))
            estore._embedding_cache.invalidate()  # e.g. store_chunk elsewhere
            scores = snap.matrix @ np.asarray([1.0] * DIM, dtype=np.float32)
            assert scores.shape == (10,)
            assert snap.chunk_ids and snap.conv_id_to_indices
            # ...and the next caller reloads rather than reusing the dropped one.
            assert estore._embedding_cache.snapshot(conn, str(db)).n == 10
        finally:
            conn.close()

    def test_a_commit_in_another_process_retires_the_snapshot(self, tmp_path):
        """A WAL commit by another process must retire serve's snapshot (S3c).

        The index is WAL-journaled: a commit appends to ``-wal`` and the main
        file moves only at checkpoint — which SQLite skips while another
        connection has the database open, i.e. always, under ``serve``. Validity
        used to be the main file's mtime, so the snapshot survived an
        ``siftd embed``; since S3b that embed *patches* tombstoned rows in place
        (a replaced tail conversation reuses its rowids), so the stale snapshot
        scored a live chunk id against a different chunk's vector and the
        payload lookup for the replaced id returned "" — strong hits with empty
        text. The child here is a real second process, and the parent keeps its
        connection open the way serve does.
        """
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)  # serve: one long-lived connection
        try:
            _stack(conn, 20)  # conversations c0000..c0009, 2 chunks each
            refresh_sidecar(conn, db)
            query = [0.0] * (DIM - 1) + [1.0]
            assert all(hit["text"] for hit in search_similar(conn, query, limit=5))
            dead = {r[0] for r in conn.execute(
                "SELECT id FROM chunks WHERE conversation_id = 'c0009'"
            )}
            main_before = estore._file_witness(str(db))

            script = tmp_path / "embed.py"
            script.write_text(_REEMBED_SCRIPT.format(
                src=str((Path(__file__).resolve().parent.parent / "src").resolve()),
                db=str(db),
            ))
            out = subprocess.run(
                [sys.executable, str(script)], capture_output=True, text=True, timeout=120,
            )
            assert out.returncode == 0, out.stderr[-2000:]
            assert out.stdout.strip() == "patched", "the tail conversation was rewritten in place"

            # The commit is in the WAL only: the old witness (main file) is
            # unmoved, so this test still fails for the reason it was written.
            assert estore._file_witness(str(db)) == main_before
            assert estore._embedding_cache.is_valid(str(db)) is False

            hits = search_similar(conn, query, limit=2)  # same cache, no invalidate
            assert [hit["text"] for hit in hits] == ["rewritten chunk 0", "rewritten chunk 1"]
            assert not {hit["chunk_id"] for hit in hits} & dead
        finally:
            conn.close()

    def test_concurrent_cold_searches_load_the_matrix_once(self, tmp_path, monkeypatch):
        db = tmp_path / "embeddings.db"
        seed_conn = open_embeddings_db(db)
        try:
            _stack(seed_conn, 40)
        finally:
            seed_conn.close()
        calls = []
        real = estore._EmbeddingCache._load_locked

        def counting(self, conn_, hint):
            calls.append(1)
            time.sleep(0.02)  # widen the window a stampede would exploit
            return real(self, conn_, hint)

        monkeypatch.setattr(estore._EmbeddingCache, "_load_locked", counting)
        estore._embedding_cache.invalidate()
        errors = []

        def worker():
            # One connection per thread (sqlite3 forbids sharing, and serve
            # opens one per request). The cache is keyed by path, so they must
            # still share a single load.
            thread_conn = open_embeddings_db(db, read_only=True)
            try:
                search_similar(thread_conn, [1.0] * DIM, limit=5)
            except Exception as exc:  # pragma: no cover - failure detail
                errors.append(exc)
            finally:
                thread_conn.close()

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors
        assert len(calls) == 1


# ---------------------------------------------------------------------------
# Sidecar: writes, appends, staleness, fallbacks
# ---------------------------------------------------------------------------

class TestSidecar:
    def test_a_write_marks_it_stale_and_the_loader_falls_back(self, tmp_path):
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 12)
            refresh_sidecar(conn, db)
            assert sidecar.read_manifest(conn)[sidecar._STATE] == "ok"

            store_chunk(conn, "cnew", "exchange", "added later", [1.0] * DIM, commit=True)
            assert sidecar.read_manifest(conn)[sidecar._STATE] == "stale"
            estore._embedding_cache.invalidate()
            snap = estore._embedding_cache.snapshot(conn, str(db))
            assert snap.n == 13  # streamed from SQLite, sidecar ignored
            assert not isinstance(snap.matrix, np.memmap)
            assert search_similar(conn, [1.0] * DIM, limit=1)[0]["chunk_id"] == snap.chunk_ids[-1]
        finally:
            conn.close()

    def test_append_extends_instead_of_rewriting(self, tmp_path):
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 20)
            refresh_sidecar(conn, db)
            before = db.parent / "embeddings.vectors.f32"
            size_before = before.stat().st_size

            _stack(conn, 6, seed=1, prefix="n")  # new conversations only: no deletes
            assert refresh_sidecar(conn, db) == "appended"
            assert before.stat().st_size == size_before + 6 * DIM * 4

            estore._embedding_cache.invalidate()
            mapped = estore._embedding_cache.snapshot(conn, str(db))
            assert isinstance(mapped.matrix, np.memmap)
            assert mapped.n == 26
            expected = _streamed(conn, db)
            assert np.array_equal(mapped.matrix, expected.matrix)
            assert mapped.chunk_ids == expected.chunk_ids
        finally:
            conn.close()

    def test_a_replaced_conversation_appends_over_its_dead_rows(self, tmp_path):
        """The steady state of a live session: replace one conversation, stay current.

        The replacement's chunks are new rowids, so the refresh appends them and
        the replaced chunks' rows stay behind as tombstones; the loader maps the
        live rows and ignores the dead ones. Cost: the delta, not the corpus.
        """
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 60)
            refresh_sidecar(conn, db)
            replaced = [r[0] for r in conn.execute(
                "SELECT id FROM chunks WHERE conversation_id = 'c0001' ORDER BY rowid"
            )]
            assert len(replaced) == 2
            delete_indexed_conversations(conn, {"c0001"}, commit=True)
            _stack(conn, 2, seed=2, prefix="r")  # replacement chunks (2/60 = 3%)

            assert refresh_sidecar(conn, db) == "appended"
            assert sidecar.read_manifest(conn)[sidecar._STATE] == "ok"

            estore._embedding_cache.invalidate()
            mapped = estore._embedding_cache.snapshot(conn, str(db))
            expected = _streamed(conn, db)
            assert isinstance(mapped.matrix, np.memmap)
            assert mapped.n == expected.n == 60
            assert mapped.matrix.shape[0] == 62, "the two dead rows stay in the file"
            assert mapped.positions is not None
            assert np.array_equal(mapped.matrix[mapped.positions], expected.matrix)
            assert mapped.chunk_ids == expected.chunk_ids
            assert not set(replaced) & set(mapped.chunk_ids)

            # Scores are bit-identical to the streaming path: the file's dead rows
            # are scored and then dropped, they never enter the ranking.
            q = _vectors(1, seed=99)[0]
            mapped_hits = search_similar(conn, q, limit=52)
            os.environ[SIDECAR_ENV] = "off"
            try:
                estore._embedding_cache.invalidate()
                streamed_hits = search_similar(conn, q, limit=52)
            finally:
                os.environ.pop(SIDECAR_ENV, None)
            assert [(h["chunk_id"], h["score"]) for h in mapped_hits] == [
                (h["chunk_id"], h["score"]) for h in streamed_hits
            ]
        finally:
            conn.close()

    @pytest.mark.parametrize(
        ("scope", "expected_indices"),
        [(None, [0, 1]), ({"c1"}, [1])],
        ids=["unscoped", "masked"],
    )
    def test_tail_tombstones_are_excluded_from_scores(
        self, tmp_path, monkeypatch, scope, expected_indices
    ):
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            monkeypatch.setenv(SIDECAR_ENV, "on")
            vectors = [[0.0, 1.0], [-1.0, 0.0], [1.0, 0.0]]
            chunk_ids = [
                store_chunk(conn, f"c{i}", "exchange", f"chunk {i}", vector)
                for i, vector in enumerate(vectors)
            ]
            conn.commit()
            assert refresh_sidecar(conn, db) == "rewritten"
            delete_indexed_conversations(conn, {"c2"}, commit=True)
            assert refresh_sidecar(conn, db) == "skipped"
            side = sidecar.load_sidecar(conn, db)
            assert side is not None and side.n == 3

            query = vectors[-1]  # The deleted row would be the top hit.
            hits = search_similar(
                conn, query, limit=2, conversation_ids=scope, include_embeddings=True
            )
            assert isinstance(estore._embedding_cache.embeddings_normalized, np.memmap)
            assert [hit["chunk_id"] for hit in hits] == [chunk_ids[i] for i in expected_indices]

            monkeypatch.setenv(SIDECAR_ENV, "off")
            estore._embedding_cache.invalidate()
            streamed = search_similar(
                conn, query, limit=2, conversation_ids=scope, include_embeddings=True
            )
            for actual, expected in zip(hits, streamed, strict=True):
                np.testing.assert_array_equal(actual.pop("embedding"), expected.pop("embedding"))
                assert actual == expected
        finally:
            conn.close()

    def test_a_reused_rowid_patches_the_dead_row(self, tmp_path):
        """SQLite reuses the max rowid after a tail delete; the row's chunk id tells us.

        The reused row's vector must be replaced in place — appending a second row
        for the same rowid would leave the mapping pointing at the dead vector.
        """
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 6)
            refresh_sidecar(conn, db)
            tail = conn.execute("SELECT MAX(rowid) FROM chunks").fetchone()[0]
            conn.execute("DELETE FROM chunks WHERE rowid = ?", (tail,))
            conn.commit()
            new_id = store_chunk(conn, "cnew", "exchange", "reused slot",
                                 [0.5] * DIM, token_count=3, source_ids=["e-new"])
            assert conn.execute(
                "SELECT rowid FROM chunks WHERE id = ?", (new_id,)
            ).fetchone()[0] == tail, "the test needs rowid reuse, not an append"

            assert refresh_sidecar(conn, db) == "patched"
            estore._embedding_cache.invalidate()
            snap = estore._embedding_cache.snapshot(conn, str(db))
            # The patched row became live again, so there are no dead rows left.
            assert snap.positions is None
            row = np.asarray(snap.matrix[snap.file_row(snap.chunk_ids.index(new_id))])
            assert np.allclose(row, np.asarray([0.5] * DIM) / np.linalg.norm([0.5] * DIM))
            hits = search_similar(conn, [0.5] * DIM, limit=1)
            assert hits[0]["chunk_id"] == new_id, "the live chunk owns the row now"
        finally:
            conn.close()

    def test_a_gap_in_the_position_index_forces_a_rewrite(self, tmp_path):
        """A live rowid below the file's tail with no row must not be appended."""
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 8)
            refresh_sidecar(conn, db)
            # Rowid 9 is created and dropped before any refresh records it; rowid 10
            # survives, so the refresh advances the file to 10 and leaves a hole at 9.
            scratch = store_chunk(conn, "tmp", "exchange", "scratch", [1.0] * DIM,
                                  source_ids=["e-scratch"])
            keeper = store_chunk(conn, "keep", "exchange", "keeper", [1.0] * DIM,
                                 source_ids=["e-keep"])
            assert conn.execute(
                "SELECT rowid FROM chunks WHERE id = ?", (scratch,)
            ).fetchone()[0] == 9
            assert conn.execute(
                "SELECT rowid FROM chunks WHERE id = ?", (keeper,)
            ).fetchone()[0] == 10
            conn.execute("DELETE FROM chunks WHERE id = ?", (scratch,))
            conn.commit()
            refresh_sidecar(conn, db)
            conn.execute("DELETE FROM chunks WHERE id = ?", (keeper,))
            conn.commit()
            # Rowid 9 comes back to life; the file has no row for it, and it sits
            # below the file's tail, so the position index cannot stay ordered.
            reused = store_chunk(conn, "cnew", "exchange", "into the gap", [0.5] * DIM,
                                 source_ids=["e-gap"])
            assert conn.execute(
                "SELECT rowid FROM chunks WHERE id = ?", (reused,)
            ).fetchone()[0] == 9

            assert refresh_sidecar(conn, db) == "rewritten"
            estore._embedding_cache.invalidate()
            snap = estore._embedding_cache.snapshot(conn, str(db))
            assert snap.positions is None
            assert snap.n == 9
            assert np.array_equal(snap.matrix, _streamed(conn, db).matrix)
        finally:
            conn.close()

    def test_dead_rows_are_compacted_at_the_threshold(self, tmp_path):
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 4000, per_conv=100)  # 40 conversations of 100 chunks
            refresh_sidecar(conn, db)
            assert sidecar.read_manifest(conn)[sidecar._ROWS] == "4000"
            delete_indexed_conversations(conn, {f"c{i:04d}" for i in range(21)}, commit=True)
            # 2100 dead rows > _COMPACT_FLOOR and > 25% of the file.
            assert refresh_sidecar(conn, db) == "rewritten"
            assert sidecar.read_manifest(conn)[sidecar._ROWS] == "1900"
            estore._embedding_cache.invalidate()
            snap = estore._embedding_cache.snapshot(conn, str(db))
            assert snap.positions is None
            assert snap.n == 1900
        finally:
            conn.close()

    def test_truncated_sidecar_falls_back(self, tmp_path):
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 16)
            refresh_sidecar(conn, db)
            path = db.parent / "embeddings.vectors.f32"
            path.write_bytes(path.read_bytes()[:-DIM * 4])
            estore._embedding_cache.invalidate()
            snap = estore._embedding_cache.snapshot(conn, str(db))
            assert snap.n == 16 and not isinstance(snap.matrix, np.memmap)
        finally:
            conn.close()

    def test_sidecar_from_a_different_database_is_rejected(self, tmp_path):
        """Same shape, other corpus: the file header token is the only tell."""
        db_a = tmp_path / "a" / "embeddings.db"
        db_b = tmp_path / "b" / "embeddings.db"
        db_b.parent.mkdir(parents=True)
        ca = open_embeddings_db(db_a)
        cb = open_embeddings_db(db_b)
        try:
            _stack(ca, 10)
            refresh_sidecar(ca, db_a)
            _stack(cb, 10, seed=9)
            refresh_sidecar(cb, db_b)
            path_a = db_a.parent / "embeddings.vectors.f32"
            path_b = db_b.parent / "embeddings.vectors.f32"
            assert path_a.stat().st_size == path_b.stat().st_size
            # B's manifest still checks out (counts/rowids/tail id are B's); only
            # A's vectors are now on disk. A 48-byte header read catches it.
            path_b.write_bytes(path_a.read_bytes())

            estore._embedding_cache.invalidate()
            snap = estore._embedding_cache.snapshot(cb, str(db_b))
            assert not isinstance(snap.matrix, np.memmap)
            expected = _streamed(cb, db_b)
            assert np.array_equal(snap.matrix, expected.matrix)
            rows_b = [r[0] for r in cb.execute(
                "SELECT id FROM chunks WHERE embedding IS NOT NULL ORDER BY rowid"
            )]
            assert snap.chunk_ids == rows_b
        finally:
            ca.close()
            cb.close()

    def test_clear_all_discards_the_file(self, tmp_path):
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 8)
            refresh_sidecar(conn, db)
            path = db.parent / "embeddings.vectors.f32"
            assert path.exists()
            clear_all(conn)
            assert not path.exists()
            assert sidecar.read_manifest(conn) == {}
        finally:
            conn.close()

    def test_env_off_disables_reading_and_writing(self, tmp_path, monkeypatch):
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 8)
            monkeypatch.setenv(SIDECAR_ENV, "off")
            assert refresh_sidecar(conn, db) == "skipped"
            assert not (db.parent / "embeddings.vectors.f32").exists()
            estore._embedding_cache.invalidate()
            assert not isinstance(estore._embedding_cache.snapshot(conn, str(db)).matrix, np.memmap)
        finally:
            conn.close()

    def test_read_only_connection_uses_the_sidecar(self, tmp_path):
        db = tmp_path / "embeddings.db"
        writer = open_embeddings_db(db)
        _stack(writer, 12)
        refresh_sidecar(writer, db)
        writer.close()
        reader = open_embeddings_db(db, read_only=True)
        try:
            snap = estore._embedding_cache.snapshot(reader, str(db))
            assert isinstance(snap.matrix, np.memmap)
            assert len(search_similar(reader, [1.0] * DIM, limit=2)) == 2
        finally:
            reader.close()

    def test_emptying_the_index_removes_the_file(self, tmp_path):
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 6)
            refresh_sidecar(conn, db)
            delete_indexed_conversations(conn, {f"c{i:04d}" for i in range(3)}, commit=True)
            assert refresh_sidecar(conn, db) == "skipped"
            assert not (db.parent / "embeddings.vectors.f32").exists()
        finally:
            conn.close()


def _streamed(conn, db) -> object:
    """The SQLite-path snapshot (sidecar disabled), for bit-comparison."""
    prev = os.environ.get(SIDECAR_ENV)
    os.environ[SIDECAR_ENV] = "off"
    try:
        estore._embedding_cache.invalidate()
        return estore._embedding_cache.snapshot(conn, str(db))
    finally:
        if prev is None:
            os.environ.pop(SIDECAR_ENV, None)
        else:
            os.environ[SIDECAR_ENV] = prev
        estore._embedding_cache.invalidate()


# ---------------------------------------------------------------------------
# chunk_events: the bridge is an index, and it moves with its chunks
# ---------------------------------------------------------------------------

class TestChunkEvents:
    def test_bridge_matches_a_source_ids_scan(self, tmp_path):
        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            _stack(conn, 30, per_conv=3)
            event_ids = [f"e{i}" for i in range(0, 30, 7)]
            got = chunks_for_events(conn, event_ids)

            expected: dict[str, set[str]] = {}
            for row in conn.execute("SELECT id, source_ids FROM chunks"):
                for eid in json.loads(row[1] or "[]"):
                    expected.setdefault(eid, set()).add(row[0])
            assert set(got) == {e for e in event_ids if e in expected}
            for eid, chunks in got.items():
                assert {c["chunk_id"] for c in chunks} == expected[eid]
                for c in chunks:
                    assert c["text"].startswith("chunk text")
                    assert c["source_ids"] == [eid, f"{eid}b"]
        finally:
            conn.close()

    def test_unknown_events_are_absent_not_empty(self, tmp_path):
        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            _stack(conn, 4)
            assert chunks_for_events(conn, ["nope"]) == {}
            assert chunks_for_events(conn, []) == {}
        finally:
            conn.close()

    def test_deleting_a_conversation_drops_its_bridge_rows(self, tmp_path):
        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            _stack(conn, 12, per_conv=2)
            doomed = "c0002"
            chunk_ids = {
                row[0] for row in conn.execute(
                    "SELECT id FROM chunks WHERE conversation_id = ?", (doomed,)
                )
            }
            assert chunk_ids
            delete_indexed_conversations(conn, {doomed}, commit=True)
            left = conn.execute(
                "SELECT COUNT(*) FROM chunk_events WHERE chunk_id IN ({})".format(
                    ",".join("?" * len(chunk_ids))
                ),
                list(chunk_ids),
            ).fetchone()[0]
            assert left == 0
            assert chunks_for_events(conn, ["e4", "e5"]) == {}
        finally:
            conn.close()

    def test_bridge_ignores_the_vector_cache(self, tmp_path, monkeypatch):
        """The bridge is SQL: it works with the sidecar stale and no matrix."""
        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            _stack(conn, 8)
            store_chunk(conn, "zzz", "exchange", "later", [1.0] * DIM, commit=True)
            estore._embedding_cache.invalidate()
            out = chunks_for_events(conn, ["e1"])
            assert out and out["e1"][0]["conversation_id"] == "c0000"
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# One deletion closure / schema compat
# ---------------------------------------------------------------------------

class TestMutationClosure:
    def test_prune_orphans_cleans_bridge_and_manifest(self, tmp_path):
        from conftest import make_db

        from siftd.storage.sqlite import open_database

        main = tmp_path / "main.db"
        make_db(main, conversations=[{"external_id": "keep"}])
        main_conn = open_database(main)
        keep = main_conn.execute("SELECT id FROM conversations").fetchone()[0]

        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            store_chunk(conn, keep, "exchange", "kept", [1.0] * DIM,
                        source_ids=["e-keep"], commit=False)
            store_chunk(conn, "gone", "exchange", "orphan", [1.0] * DIM,
                        source_ids=["e-gone"], commit=True)
            refresh_sidecar(conn, tmp_path / "embeddings.db")

            assert prune_orphaned_chunks(main_conn, conn) == 1
            assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM chunk_events").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM indexed_state").fetchone()[0] == 0
            assert chunks_for_events(conn, ["e-gone"]) == {}
            assert sidecar.read_manifest(conn)[sidecar._STATE] == "stale"
        finally:
            conn.close()
            main_conn.close()

    def test_a_described_v2_index_upgrades_in_place(self, tmp_path):
        """v2 → v3 derives the bridge from `source_ids`: no model, no re-embedding."""
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        try:
            _stack(conn, 4)
            vectors = [r[0] for r in conn.execute(
                "SELECT embedding FROM chunks ORDER BY rowid"
            )]
            # Faithful v2 shape: no bridge table, no v3 stamp, full identity meta.
            conn.execute("DROP TABLE chunk_events")
            conn.executemany(
                "INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)",
                [("schema_version", "2"), ("backend", "fastembed"),
                 ("model", "m"), ("dimension", str(DIM))],
            )
            conn.commit()

            # The read path cannot write, so it names the command — on the hint
            # channel (B4), from the one remedy source (B3).
            with pytest.raises(estore.IndexCompatError) as exc:
                estore.validate_index_compat(
                    conn, "fastembed", "m", DIM, current_schema_version=3
                )
            assert exc.value.kind == "schema-upgradable"
            assert exc.value.hint == estore.index_remedy("schema-upgradable").hint
            assert exc.value.hint.endswith("siftd embed")

            from siftd.embeddings.indexer import _validate_incremental_compat

            class _Backend:
                name = "fastembed"
                model = "m"
                dimension = DIM

            assert _validate_incremental_compat(conn, _Backend()) == "2\u21923"
            assert estore.get_meta(conn, "schema_version") == "3"
            assert [r[0] for r in conn.execute(
                "SELECT embedding FROM chunks ORDER BY rowid"
            )] == vectors, "the upgrade must not touch a single vector"

            expected = sum(
                len(json.loads(r[0]))
                for r in conn.execute("SELECT source_ids FROM chunks")
            )
            assert conn.execute("SELECT COUNT(*) FROM chunk_events").fetchone()[0] == expected
            # Idempotent: a second run has nothing to do.
            assert _validate_incremental_compat(conn, _Backend()) is None
        finally:
            conn.close()

    def test_a_version_less_index_still_needs_a_rebuild(self, tmp_path):
        """v1 has no per-chunk event identity to derive the bridge from."""
        conn = open_embeddings_db(tmp_path / "embeddings.db")
        try:
            _stack(conn, 4)
            conn.execute("DELETE FROM index_meta WHERE key = 'schema_version'")
            conn.commit()
            with pytest.raises(estore.IndexCompatError) as exc:
                estore.validate_index_compat(
                    conn, "fastembed", "m", DIM, current_schema_version=3
                )
            assert exc.value.kind == "schema-too-old"
            assert "siftd embed --rebuild" in exc.value.hint

            from siftd.embeddings.indexer import _validate_incremental_compat

            class _Backend:
                name = "fastembed"
                model = "m"
                dimension = DIM

            with pytest.raises(Exception, match="predates schema versioning"):
                _validate_incremental_compat(conn, _Backend())
        finally:
            conn.close()

    def test_opening_a_v2_file_adds_the_bridge_table(self, tmp_path):
        db = tmp_path / "embeddings.db"
        conn = open_embeddings_db(db)
        conn.execute("DROP TABLE chunk_events")
        conn.commit()
        conn.close()
        conn = open_embeddings_db(db)  # create-if-missing path
        try:
            assert conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE name = 'chunk_events'"
            ).fetchone()[0] == 1
        finally:
            conn.close()


def test_api_passes_exclude_through(monkeypatch):
    from siftd.api import search as api_search

    seen = {}

    def fake(conn, query_embedding, **kwargs):
        seen.update(kwargs)
        return []

    monkeypatch.setattr(estore, "search_similar", fake)
    api_search.search_similar(None, [1.0], limit=3, exclude_conversation_ids={"x"})
    assert seen["exclude_conversation_ids"] == {"x"}
