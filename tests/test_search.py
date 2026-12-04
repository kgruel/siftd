"""Tests for search module."""

from types import SimpleNamespace

import pytest

import siftd.api.search as api_search
import siftd.search as search_mod
from siftd.search import ScoreBreakdown, apply_temporal_weight, mmr_rerank


class TestScoreBreakdown:
    def test_defaults(self):
        s = ScoreBreakdown(embedding_sim=0.85)
        assert s.recency_boost == 1.0
        assert s.pre_mmr_score == 0.85
        assert s.final_score == 0.85
        assert s.fts5_matched is False

    def test_to_dict(self):
        s = ScoreBreakdown(embedding_sim=0.85, recency_boost=1.2)
        d = s.to_dict()
        assert d["embedding_sim"] == 0.85
        assert d["recency_boost"] == 1.2
        assert "pre_mmr_score" in d


class TestApplyTemporalWeight:
    def test_empty_results(self):
        assert apply_temporal_weight([], {}) == []

    def test_no_boost(self):
        results = [{"conversation_id": "c1", "score": 0.8}]
        assert apply_temporal_weight(results, {}, max_boost=1.0) == results

    def test_with_timestamps(self):
        results = [
            {"conversation_id": "c1", "score": 0.8},
            {"conversation_id": "c2", "score": 0.8},
        ]
        timestamps = {
            "c1": "2026-03-20T00:00:00Z",  # yesterday
            "c2": "2020-01-01T00:00:00Z",  # years ago
        }
        weighted = apply_temporal_weight(results, timestamps)
        assert weighted[0]["score"] >= weighted[1]["score"]  # recent gets more boost

    def test_with_breakdown(self):
        bd = ScoreBreakdown(embedding_sim=0.9)
        results = [{"conversation_id": "c1", "score": 0.9, "breakdown": bd}]
        timestamps = {"c1": "2026-03-20T00:00:00Z"}
        weighted = apply_temporal_weight(results, timestamps)
        assert weighted[0]["breakdown"].recency_boost >= 1.0

    def test_missing_timestamp_skipped(self):
        results = [{"conversation_id": "c1", "score": 0.8}]
        weighted = apply_temporal_weight(results, {})  # no timestamps
        assert weighted[0]["score"] == 0.8  # unchanged

    def test_no_timezone_timestamp(self):
        results = [{"conversation_id": "c1", "score": 0.8}]
        weighted = apply_temporal_weight(results, {"c1": "2024-01-01T00:00:00"})
        assert weighted[0]["score"] > 0  # didn't crash, score adjusted

    def test_invalid_timestamp(self):
        results = [{"conversation_id": "c1", "score": 0.8}]
        weighted = apply_temporal_weight(results, {"c1": "not-a-date"})
        assert weighted[0]["score"] == 0.8  # unchanged, error caught


@pytest.mark.embeddings
class TestMMRRerank:
    def test_empty(self):
        assert mmr_rerank([], [0.1, 0.2]) == []

    def test_basic_reranking(self):
        results = [
            {"conversation_id": "c1", "score": 0.9, "embedding": [1.0, 0.0]},
            {"conversation_id": "c2", "score": 0.8, "embedding": [0.0, 1.0]},
            {"conversation_id": "c3", "score": 0.7, "embedding": [0.7, 0.7]},
        ]
        reranked = mmr_rerank(results, [1.0, 0.0], limit=3)
        assert len(reranked) == 3
        assert "embedding" not in reranked[0]  # embedding stripped
        assert reranked[0]["conversation_id"] == "c1"  # highest relevance first

    def test_same_conversation_suppressed(self):
        results = [
            {"conversation_id": "c1", "score": 0.9, "embedding": [1.0, 0.0]},
            {"conversation_id": "c1", "score": 0.85, "embedding": [0.9, 0.1]},
            {"conversation_id": "c2", "score": 0.5, "embedding": [0.0, 1.0]},
        ]
        reranked = mmr_rerank(results, [1.0, 0.0], limit=2)
        conv_ids = [r["conversation_id"] for r in reranked]
        assert conv_ids == ["c1", "c2"]  # c2 selected over c1 duplicate

    def test_with_breakdown(self):
        bd = ScoreBreakdown(embedding_sim=0.9)
        results = [
            {"conversation_id": "c1", "score": 0.9, "embedding": [1.0, 0.0], "breakdown": bd},
        ]
        reranked = mmr_rerank(results, [1.0, 0.0], limit=1)
        assert reranked[0]["breakdown"].mmr_rank == 1
        assert reranked[0]["breakdown"].mmr_penalty == 0.0

    def test_lambda_one_keeps_duplicate_conversations_and_reports_no_penalty(self):
        """λ=1.0 is a pure relevance list: the penalty term has zero weight.

        Both same-conversation chunks are selected (dedup is a separate stage in
        the RRF pipeline), and `mmr_penalty` is 0.0 because no penalty was
        applied - the old value of 1.0 was a side effect of computing a penalty
        that was then multiplied by zero.
        """
        results = [
            {"conversation_id": "c1", "score": 0.95, "embedding": [1.0, 0.0],
             "breakdown": ScoreBreakdown(embedding_sim=0.95)},
            {"conversation_id": "c1", "score": 0.90, "embedding": [0.99, 0.1],
             "breakdown": ScoreBreakdown(embedding_sim=0.90)},
        ]
        reranked = mmr_rerank(results, [1.0, 0.0], lambda_=1.0, limit=2)
        assert len(reranked) == 2
        assert [r["breakdown"].mmr_penalty for r in reranked] == [0.0, 0.0]
        assert [r["breakdown"].final_score for r in reranked] == [0.95, 0.90]

    def test_limit(self):
        results = [
            {"conversation_id": f"c{i}", "score": 0.9 - i * 0.1, "embedding": [float(i), 0.0]}
            for i in range(5)
        ]
        reranked = mmr_rerank(results, [1.0, 0.0], limit=2)
        assert len(reranked) == 2


class TestFilterConversations:
    def test_no_filters_returns_none(self, tmp_path):
        from siftd.search import filter_conversations
        from siftd.storage.sqlite import open_database
        db = tmp_path / "test.db"
        conn = open_database(db)
        conn.close()
        assert filter_conversations(db) is None

    def test_workspace_filter(self, tmp_path):
        from siftd.search import filter_conversations
        from siftd.storage.sqlite import open_database
        db = tmp_path / "test.db"
        conn = open_database(db)
        conn.execute("INSERT INTO harnesses (id, name) VALUES ('h1', 'test')")
        conn.execute("INSERT INTO workspaces (id, path, discovered_at) VALUES ('w1', '/proj/foo', '2024-01-01')")
        conn.execute(
            "INSERT INTO conversations (id, external_id, harness_id, workspace_id, started_at) "
            "VALUES ('c1', 'ext1', 'h1', 'w1', '2024-01-01')"
        )
        conn.commit()
        conn.close()
        result = filter_conversations(db, workspace="foo")
        assert "c1" in result
        result = filter_conversations(db, workspace="bar")
        assert len(result) == 0

    @staticmethod
    def _ext_to_id(db) -> dict[str, str]:
        from siftd.storage.sqlite import open_database
        conn = open_database(db, read_only=True)
        try:
            rows = conn.execute("SELECT external_id, id FROM conversations").fetchall()
        finally:
            conn.close()
        return {r["external_id"]: r["id"] for r in rows}

    def test_tool_filter(self, test_db_with_tool_tags):
        # All three fixture conversations use the shell.execute tool; a
        # non-matching name yields the empty set (a constraint that matched
        # nothing), distinct from None (no constraint applied).
        from siftd.search import filter_conversations

        db = test_db_with_tool_tags
        ids = self._ext_to_id(db)
        matched = filter_conversations(db, tool="shell.execute")
        assert matched == {ids["conv1"], ids["conv2"], ids["conv3"]}
        assert filter_conversations(db, tool="no.such.tool") == set()

    def test_tool_tag_filter(self, test_db_with_tool_tags):
        # shell:test tags conv1 + conv3; shell:vcs tags conv2 only. The
        # trailing-colon prefix match (shell:) spans both tags → all three.
        from siftd.search import filter_conversations

        db = test_db_with_tool_tags
        ids = self._ext_to_id(db)
        assert filter_conversations(db, tool_tag="shell:test") == {ids["conv1"], ids["conv3"]}
        assert filter_conversations(db, tool_tag="shell:vcs") == {ids["conv2"]}
        assert filter_conversations(db, tool_tag="shell:") == {
            ids["conv1"], ids["conv2"], ids["conv3"]
        }

    def test_owner_filter_no_table(self, tmp_path):
        import sqlite3

        from siftd.search import _filter_conversations_conn
        # Use a bare DB without conversation_owners table
        db = tmp_path / "bare.db"
        conn = sqlite3.connect(str(db))
        conn.row_factory = sqlite3.Row
        # owner filter with no conversation_owners table returns empty set
        result = _filter_conversations_conn(conn, owner="alice")
        assert result == set()
        conn.close()


class TestGetActiveConversationIds:
    def test_no_active_sessions(self, tmp_path, monkeypatch):
        import siftd.search
        from siftd.search import get_active_conversation_ids
        from siftd.storage.sqlite import open_database
        # Reset cache
        siftd.search._active_ids_cache = None
        db = tmp_path / "test.db"
        conn = open_database(db)
        conn.close()
        # Mock scanner to return no live paths
        monkeypatch.setattr(
            "siftd.peek.scanner.list_active_session_paths",
            lambda **kw: [],
        )
        result = get_active_conversation_ids(db)
        assert result == set()

    def test_never_assembles_live_sessions(self, tmp_path, monkeypatch):
        """The active-set needs file identity only: assembling is discarded work.

        Discovery answers "which paths are live" from one stat each; building a
        SessionInfo additionally parses every file (94% of a keyword search's
        wall time before this seam existed). Assert the parse path is unreachable
        from here, so a future edit cannot silently reintroduce it.
        """
        import siftd.search
        from siftd.peek import scanner
        from siftd.search import get_active_conversation_ids
        from siftd.storage.sqlite import open_database

        siftd.search._active_ids_cache = None
        db = tmp_path / "test.db"
        conn = open_database(db)
        conn.close()

        def boom(*_args, **_kwargs):
            raise AssertionError("search must not assemble live session files")

        monkeypatch.setattr(scanner, "list_active_sessions", boom)
        monkeypatch.setattr(scanner, "_scan_session_file", boom)
        monkeypatch.setattr(scanner, "list_active_session_paths", lambda **kw: [])
        assert get_active_conversation_ids(db) == set()
        siftd.search._active_ids_cache = None

    def test_cache_hit(self, tmp_path, monkeypatch):
        import time as _time

        import siftd.search
        from siftd.search import get_active_conversation_ids
        from siftd.storage.sqlite import open_database
        db = tmp_path / "test.db"
        conn = open_database(db)
        conn.close()
        # Seed cache
        siftd.search._active_ids_cache = (_time.monotonic(), db, {"cached_id"})
        result = get_active_conversation_ids(db)
        assert result == {"cached_id"}
        # Reset
        siftd.search._active_ids_cache = None

    def test_import_error(self, tmp_path, monkeypatch):
        import siftd.search
        from siftd.search import get_active_conversation_ids
        from siftd.storage.sqlite import open_database
        siftd.search._active_ids_cache = None
        db = tmp_path / "test.db"
        conn = open_database(db)
        conn.close()
        # Force ImportError by patching
        import builtins
        original_import = builtins.__import__
        def mock_import(name, *args, **kwargs):
            if name == "siftd.peek.scanner":
                raise ImportError("no scanner")
            return original_import(name, *args, **kwargs)
        monkeypatch.setattr(builtins, "__import__", mock_import)
        result = get_active_conversation_ids(db)
        assert result == set()
        siftd.search._active_ids_cache = None


class TestResolveCandidates:
    def test_derivative_exclusion_is_independent_of_user_tag_scope(self, tmp_path):
        from contextlib import closing

        from conftest import make_db

        from siftd.storage.sqlite import open_database
        from siftd.storage.tags import DERIVATIVE_TAG, apply_tag, get_or_create_tag

        db = make_db(
            tmp_path / "search.db",
            conversations=[
                {"external_id": "derivative", "tags": [DERIVATIVE_TAG]},
                {"external_id": "muted_prompt"},
                {"external_id": "muted_conversation", "tags": ["muted"]},
                {"external_id": "derivative_prompt"},
            ],
        )
        with closing(open_database(db)) as conn:
            ids = {row["external_id"]: row["id"] for row in conn.execute(
                "SELECT external_id, id FROM conversations",
            )}
            for key, tag_name in [("muted_prompt", "muted"), ("derivative_prompt", DERIVATIVE_TAG)]:
                prompt_id = conn.execute(
                    "SELECT id FROM events WHERE conversation_id = ? AND kind = 'prompt'",
                    (ids[key],),
                ).fetchone()["id"]
                apply_tag(conn, "prompt", prompt_id, get_or_create_tag(conn, tag_name))
            conn.commit()

        expected = {ids["muted_conversation"], ids["derivative_prompt"]}
        assert search_mod.resolve_candidates(
            db, no_tag=["muted"], tag_kind=["prompt"], exclude_active=False,
        ) == expected
        assert search_mod.resolve_candidates(
            db, no_tag=["muted"], tag_kind=["prompt"], exclude_active=False, include_derivative=True,
        ) == expected | {ids["derivative"]}

    def test_no_filters_returns_none(self, tmp_path):
        assert search_mod.resolve_candidates(
            tmp_path / "test.db", exclude_active=False, include_derivative=True,
        ) is None

    def test_exclude_active(self, tmp_path, monkeypatch):
        from siftd.search import resolve_candidates
        from siftd.storage.sqlite import open_database
        db = tmp_path / "test.db"
        conn = open_database(db)
        conn.execute("INSERT INTO harnesses (id, name) VALUES ('h1', 'test')")
        conn.execute("INSERT INTO workspaces (id, path, discovered_at) VALUES ('w1', '/proj', '2024-01-01')")
        for i in range(3):
            conn.execute(
                "INSERT INTO conversations (id, external_id, harness_id, workspace_id, started_at) "
                "VALUES (?, ?, 'h1', 'w1', '2024-01-01')",
                (f"c{i}", f"ext{i}"),
            )
        conn.commit()
        conn.close()
        # Mock active IDs to exclude c0
        monkeypatch.setattr(
            "siftd.search.get_active_conversation_ids",
            lambda db: {"c0"},
        )
        result = resolve_candidates(db, workspace="proj", exclude_active=True)
        assert "c0" not in result
        assert "c1" in result

    def test_exclude_active_no_other_filters(self, tmp_path, monkeypatch):
        """When only exclude_active applies and no other filters, fetch all IDs."""
        from siftd.search import resolve_candidates
        from siftd.storage.sqlite import open_database

        db = tmp_path / "test.db"
        conn = open_database(db)
        conn.execute("INSERT INTO harnesses (id, name) VALUES ('h1', 'test')")
        conn.execute("INSERT INTO workspaces (id, path, discovered_at) VALUES ('w1', '/p', '2024-01-01')")
        for i in range(3):
            conn.execute(
                "INSERT INTO conversations (id, external_id, harness_id, workspace_id, started_at) "
                "VALUES (?, ?, 'h1', 'w1', '2024-01-01')",
                (f"c{i}", f"ext{i}"),
            )
        conn.commit()
        conn.close()
        monkeypatch.setattr(
            "siftd.search.get_active_conversation_ids",
            lambda db: {"c0"},
        )
        # include_derivative=True means no derivative tag filter
        # no workspace/model/since/before/tag — so filter_conversations returns None
        # But exclude_active is on with active_ids, so must fetch all IDs
        result = resolve_candidates(db, exclude_active=True, include_derivative=True)
        assert result is not None
        assert "c0" not in result
        assert "c1" in result and "c2" in result


class TestAPIHybridSearchBranches:
    @pytest.mark.embeddings
    def test_index_compat_error_propagates(self, monkeypatch, tmp_path):
        """A compat mismatch raises out of the engine — never silently degraded."""
        class _Backend:
            name = "b"
            model = "m"
            dimension = 2

            def embed_query(self, _q):
                return [1.0, 0.0]

        import siftd.embeddings.base as emb_base
        import siftd.embeddings.indexer as emb_indexer

        monkeypatch.setattr(emb_indexer, "SCHEMA_VERSION", 1, raising=False)
        monkeypatch.setattr(emb_base, "get_backend", lambda **_k: _Backend(), raising=False)

        class _Conn:
            def close(self):
                return None

        monkeypatch.setattr("siftd.storage.sqlite.open_database", lambda *_a, **_k: _Conn())
        monkeypatch.setattr("siftd.search.resolve_candidates", lambda *_a, **_k: None)
        monkeypatch.setattr("siftd.api.search.open_embeddings_db", lambda *_a, **_k: _Conn())

        class CompatErr(Exception):
            pass

        monkeypatch.setattr("siftd.api.search.validate_index_compat", lambda *_a, **_k: (_ for _ in ()).throw(CompatErr("x")))
        monkeypatch.setattr("siftd.api.search.search_similar", lambda *_a, **_k: [])

        with pytest.raises(CompatErr):
            api_search.hybrid_search("q", db_path=tmp_path / "db.db", embed_db=tmp_path / "e.db", mode="semantic")

    @pytest.mark.embeddings
    def test_transient_error_propagates_from_engine(self, monkeypatch, tmp_path):
        # Slice-4: the engine no longer retries. A transient embed failure propagates
        # to search_view, which owns the degrade-to-fts. hybrid_search itself just raises.
        from siftd.embeddings.base import EmbeddingTransientError

        class _Backend:
            name = "remote:voyage"
            model = "m"
            dimension = 2

            def embed_query(self, _q):
                raise EmbeddingTransientError("voyage 429")

        import siftd.embeddings.base as emb_base
        import siftd.embeddings.indexer as emb_indexer

        monkeypatch.setattr(emb_indexer, "SCHEMA_VERSION", 1, raising=False)
        monkeypatch.setattr(emb_base, "get_backend", lambda **_k: _Backend(), raising=False)

        class _Conn:
            def close(self):
                return None

        monkeypatch.setattr("siftd.storage.sqlite.open_database", lambda *_a, **_k: _Conn())
        monkeypatch.setattr("siftd.search.resolve_candidates", lambda *_a, **_k: None)

        with pytest.raises(EmbeddingTransientError):
            api_search.hybrid_search("q", db_path=tmp_path / "db.db", embed_db=tmp_path / "e.db", mode="semantic")

    def test_recency_relevance_resorts_after_weighting(self, monkeypatch, tmp_path):
        backend = SimpleNamespace(name="b", model="m", dimension=2, embed_query=lambda _q: [1.0, 0.0])

        class _Conn:
            def close(self):
                return None

        monkeypatch.setattr("siftd.storage.sqlite.open_database", lambda *_a, **_k: _Conn())
        monkeypatch.setattr("siftd.search.resolve_candidates", lambda *_a, **_k: None)
        monkeypatch.setattr("siftd.api.search.open_embeddings_db", lambda *_a, **_k: _Conn())
        monkeypatch.setattr("siftd.api.search.validate_index_compat", lambda *_a, **_k: None)
        monkeypatch.setattr("siftd.api.search.fts5_recall_conversations", lambda *_a, **_k: (set(), "and"))
        monkeypatch.setattr("siftd.search.annotate_fts5_breakdown", lambda *_a, **_k: None)

        # Intentionally pre-recency ordered: old first, new second.
        monkeypatch.setattr(
            "siftd.api.search.search_similar",
            lambda *_a, **_k: [
                {
                    "conversation_id": "c_old",
                    "score": 0.80,
                    "text": "t",
                    "chunk_type": "exchange",
                    "chunk_id": "b",
                    "source_ids": [],
                    "breakdown": ScoreBreakdown(embedding_sim=0.80),
                },
                {
                    "conversation_id": "c_new",
                    "score": 0.79,
                    "text": "t",
                    "chunk_type": "exchange",
                    "chunk_id": "a",
                    "source_ids": [],
                    "breakdown": ScoreBreakdown(embedding_sim=0.79),
                },
            ],
        )

        # Future timestamp ensures max recency boost deterministically.
        monkeypatch.setattr(
            "siftd.api.search.fetch_conversation_timestamps",
            lambda *_a, **_k: {
                "c_old": "2000-01-01T00:00:00Z",
                "c_new": "9999-01-01T00:00:00Z",
            },
        )

        out = api_search.hybrid_search(
            "q",
            db_path=tmp_path / "db.db",
            embed_db=tmp_path / "e.db",
            embed_backend=backend,
            mode="semantic",
            recency=True,
            rerank="relevance",
        )
        assert [r["conversation_id"] for r in out[:2]] == ["c_new", "c_old"]

    def test_mmr_candidate_cap_threshold_and_score_reporting(self, monkeypatch, tmp_path):
        # semantic mode exercises the shared vector-list builder: MMR candidate cap,
        # MMR-final score reporting, and the cosine-based threshold rewire.
        backend = SimpleNamespace(name="b", model="m", dimension=2, embed_query=lambda _q: [1.0, 0.0])

        class _Conn:
            def close(self):
                return None

        monkeypatch.setattr("siftd.storage.sqlite.open_database", lambda *_a, **_k: _Conn())
        monkeypatch.setattr("siftd.search.resolve_candidates", lambda *_a, **_k: None)
        monkeypatch.setattr("siftd.api.search.open_embeddings_db", lambda *_a, **_k: _Conn())
        monkeypatch.setattr("siftd.api.search.validate_index_compat", lambda *_a, **_k: None)

        raw = [
            {
                "conversation_id": f"c{i}",
                "score": 1.0 - i / 2000.0,
                "text": "t",
                "chunk_type": "exchange",
                "embedding": [1.0, 0.0],
                "chunk_id": f"k{i:04d}",
                "source_ids": [],
                "breakdown": ScoreBreakdown(embedding_sim=1.0 - i / 2000.0),
            }
            for i in range(search_mod.MAX_MMR_CANDIDATES + 2)
        ]
        monkeypatch.setattr("siftd.api.search.search_similar", lambda *_a, **_k: raw)

        seen = {"n": 0}

        def fake_mmr(results, _query_embedding, **_k):
            seen["n"] = len(results)
            bd0 = ScoreBreakdown(embedding_sim=0.99)
            bd0.final_score = 0.95
            bd1 = ScoreBreakdown(embedding_sim=0.2)
            bd1.final_score = 0.2
            return [
                {"conversation_id": "c0", "score": 0.99, "text": "t", "chunk_type": "exchange", "chunk_id": "k0", "source_ids": [], "breakdown": bd0},
                {"conversation_id": "c1", "score": 0.2, "text": "t", "chunk_type": "exchange", "chunk_id": "k1", "source_ids": [], "breakdown": bd1},
            ]

        monkeypatch.setattr("siftd.search.mmr_rerank", fake_mmr)

        out = api_search.hybrid_search(
            "q",
            db_path=tmp_path / "db.db",
            embed_db=tmp_path / "e.db",
            embed_backend=backend,
            threshold=0.9,
            rerank="mmr",
            mode="semantic",
        )
        assert seen["n"] == search_mod.MAX_MMR_CANDIDATES
        # threshold now tests cosine (embedding_sim): c1's 0.2 is filtered, c0's 0.99 kept.
        assert len(out) == 1 and out[0]["conversation_id"] == "c0"
        # outward score is the MMR-adjusted final.
        assert out[0]["score"] == pytest.approx(0.95)


class TestPureRelevanceFastPath:
    """λ=1.0 must be a sort, not a greedy loop with a zero-weighted penalty.

    The fast path is only safe if it reproduces the loop's *selection* exactly,
    including its tie-break, so these tests compare against a reference
    implementation of the loop rather than against hand-written expectations.
    """

    @staticmethod
    def _reference(results, limit):
        """The MMR loop at λ=1.0: greedy max of (score, chunk_id)."""
        remaining = set(range(len(results)))
        selected = []
        chunk_ids = [r.get("chunk_id", "") for r in results]
        while remaining and len(selected) < limit:
            best = max(
                remaining,
                key=lambda i: (results[i]["score"], chunk_ids[i]),
            )
            remaining.remove(best)
            selected.append(best)
        return [dict(results[i]) for i in selected]

    def test_matches_the_loop_including_ties(self):
        import random

        rng = random.Random(20261129)
        for _ in range(200):
            n = rng.randint(1, 12)
            results = [
                {
                    # Deliberately coarse scores so exact ties happen often.
                    "conversation_id": f"c{rng.randint(0, 3)}",
                    "score": round(rng.choice([0.9, 0.5, 0.5, 0.1]), 2),
                    "chunk_id": f"{rng.randint(0, 99):03d}",
                    "embedding": [rng.uniform(-1, 1) for _ in range(4)],
                }
                for _ in range(n)
            ]
            limit = rng.randint(1, n)
            got = mmr_rerank(results, [1.0, 0.0, 0.0, 0.0], lambda_=1.0, limit=limit)
            want = self._reference(results, limit)
            assert [r["chunk_id"] for r in got] == [r["chunk_id"] for r in want]
            assert "embedding" not in got[0]

    def test_does_not_touch_the_embedding_matrix(self, monkeypatch):
        """No matrix setup at all: the penalty cannot influence a λ=1.0 selection.

        Guarding `np.vstack` rather than `np.dot` covers the whole vectorized
        preamble (stack, norm, normalize), so a future λ<1 vectorization that
        uses `@` instead of `np.dot` still cannot leak into this path.
        """
        import numpy as np

        results = [
            {"conversation_id": "c1", "score": 0.9, "embedding": [1.0, 0.0]},
            {"conversation_id": "c2", "score": 0.8, "embedding": [0.0, 1.0]},
        ]
        monkeypatch.setattr(
            np, "vstack", lambda *a, **k: (_ for _ in ()).throw(AssertionError("λ=1.0 built a matrix"))
        )
        assert len(mmr_rerank(results, [1.0, 0.0], lambda_=1.0, limit=2)) == 2
