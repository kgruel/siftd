"""Tests for stats serialization and the process-local stats cache."""

import json
import sqlite3
from dataclasses import fields as dataclass_fields
from pathlib import Path

import pytest
from conftest import make_db

from siftd.api import open_database, run_ingest
from siftd.api.stats import (
    DatabaseStats,
    HarnessCount,
    HarnessInfo,
    TableCounts,
    TagStats,
    TokenCoverage,
    TokenCoverageByHarness,
    ToolStats,
    WorkspaceStats,
    _dict_to_stats,
    db_witness,
    dict_to_stats,
    get_cached_stats,
    get_stats,
    invalidate_stats_cache,
)
from siftd.cli import main
from siftd.serialization.stats import serialize_stats


@pytest.fixture(autouse=True)
def _clear_stats_cache():
    invalidate_stats_cache()
    yield
    invalidate_stats_cache()


def _make_stats(db_path: Path) -> DatabaseStats:
    """Build a minimal DatabaseStats for testing."""
    return DatabaseStats(
        db_path=db_path,
        db_size_bytes=1024,
        counts=TableCounts(
            conversations=10,
            prompts=20,
            responses=20,
            tool_calls=5,
            harnesses=2,
            workspaces=3,
            tools=4,
            models=2,
            ingested_files=15,
        ),
        harnesses=[
            HarnessInfo(name="claude_code", source="~/.claude", log_format="jsonl"),
            HarnessInfo(name="aider", source="~/.aider", log_format=None),
        ],
        harness_counts=[
            HarnessCount(name="claude_code", conversation_count=7),
            HarnessCount(name="aider", conversation_count=3),
        ],
        top_workspaces=[
            WorkspaceStats(path="/home/user/project", conversation_count=5, last_activity="2024-06-01T10:00:00Z"),
        ],
        models=["claude-3-opus", "gpt-4"],
        top_tools=[
            ToolStats(name="Read", usage_count=100),
            ToolStats(name="Write", usage_count=50),
        ],
        top_tags=[
            TagStats(name="debug", count=3),
        ],
        token_coverage=TokenCoverage(
            responses=20,
            with_tokens=18,
            pct_with_tokens=90.0,
            by_harness=[
                TokenCoverageByHarness(name="claude_code", responses=14, with_tokens=14, pct_with_tokens=100.0),
                TokenCoverageByHarness(name="aider", responses=6, with_tokens=4, pct_with_tokens=66.67),
            ],
        ),
        activity_window=("2024-01-01T00:00:00Z", "2024-06-01T10:00:00Z"),
        last_ingest_at="2024-06-01T12:00:00Z",
    )


class TestStatsRoundTrip:
    """Serialize → deserialize preserves all fields."""

    def test_dict_roundtrip(self, tmp_path):
        db_file = tmp_path / "siftd.db"
        db_file.write_bytes(b"x" * 1024)
        stats = _make_stats(db_file)

        d = serialize_stats(stats)
        restored = dict_to_stats(d)

        assert restored.counts == stats.counts
        assert restored.models == stats.models
        assert len(restored.harnesses) == len(stats.harnesses)
        assert restored.harnesses[0].name == stats.harnesses[0].name
        assert restored.harnesses[1].log_format is None
        assert restored.top_workspaces[0].conversation_count == 5
        assert restored.top_tools[0].usage_count == 100
        assert restored.top_tags[0].count == 3
        assert restored.token_coverage.pct_with_tokens == 90.0
        assert restored.token_coverage.by_harness[1].pct_with_tokens == 66.67
        assert restored.activity_window == ("2024-01-01T00:00:00Z", "2024-06-01T10:00:00Z")
        assert restored.last_ingest_at == "2024-06-01T12:00:00Z"
        assert restored.harness_counts[0].conversation_count == 7

    def test_private_alias_matches_public(self, tmp_path):
        db_file = tmp_path / "siftd.db"
        db_file.write_bytes(b"x" * 1024)
        stats = _make_stats(db_file)

        d = serialize_stats(stats)
        assert _dict_to_stats(d) == dict_to_stats(d)

    def test_serialize_stats_contract_matches_dataclasses(self, tmp_path):
        db_file = tmp_path / "siftd.db"
        db_file.write_bytes(b"x" * 1024)
        stats = _make_stats(db_file)

        payload = serialize_stats(stats)
        assert set(payload) == {f.name for f in dataclass_fields(DatabaseStats)}
        assert set(payload["counts"]) == {f.name for f in dataclass_fields(TableCounts)}
        assert set(payload["token_coverage"]) == {f.name for f in dataclass_fields(TokenCoverage)}
        assert set(payload["token_coverage"]["by_harness"][0]) == {
            f.name for f in dataclass_fields(TokenCoverageByHarness)
        }


class TestStandaloneCliStats:
    """Standalone `siftd db stats` computes fresh stats directly without a disk cache."""

    def test_standalone_stats_reflects_ingest_immediately(self, tmp_path, monkeypatch, capsys):
        db = tmp_path / "local.db"
        open_database(db).close()
        assert get_stats(db_path=db).counts.conversations == 0

        corpus = Path(__file__).parent / "fixtures" / "v014" / "corpus"
        run_ingest(db_path=db, adapter_names=["claude_code"], scan_paths=[str(corpus)], no_fetch=True)
        monkeypatch.setattr("siftd.serve.delegation.try_serve", lambda op: None)

        assert main(["--db", str(db), "db", "stats", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["counts"]["conversations"] == 3


class TestInMemoryStatsCache:
    """Process-local cache: per-(db, owner), WAL-witnessed, explicit invalidation."""

    def test_cache_hit_and_owner_isolation(self, tmp_path, monkeypatch):
        db = tmp_path / "siftd.db"
        make_db(db, conversations=[{"external_id": "c1"}])

        calls: list[str | None] = []
        real_get_stats = get_stats

        def counting_get_stats(*, db_path=None, owner=None):
            calls.append(owner)
            return real_get_stats(db_path=db_path, owner=owner)

        monkeypatch.setattr("siftd.api.stats.get_stats", counting_get_stats)

        first = get_cached_stats(db)
        second = get_cached_stats(db)
        assert second is first
        assert calls == [None]

        alice = get_cached_stats(db, owner="alice")
        assert alice is not first
        assert calls == [None, "alice"]
        assert get_cached_stats(db, owner="alice") is alice
        assert calls == [None, "alice"]

    def test_invalidate_drops_entries_for_db(self, tmp_path, monkeypatch):
        db1 = tmp_path / "one.db"
        db2 = tmp_path / "two.db"
        make_db(db1, conversations=[{"external_id": "c1"}])
        make_db(db2, conversations=[{"external_id": "c2"}])

        calls: list[Path] = []
        real_get_stats = get_stats

        def counting_get_stats(*, db_path=None, owner=None):
            calls.append(db_path)
            return real_get_stats(db_path=db_path, owner=owner)

        monkeypatch.setattr("siftd.api.stats.get_stats", counting_get_stats)

        get_cached_stats(db1)
        get_cached_stats(db2)
        assert len(calls) == 2

        invalidate_stats_cache(db1)
        get_cached_stats(db1)
        get_cached_stats(db2)
        assert calls == [db1, db2, db1]

    def test_wal_commit_invalidates_while_reader_open(self, tmp_path):
        db = tmp_path / "wal.db"
        make_db(db, conversations=[{"external_id": "c1"}])

        # Hold a read connection open so the writer's commit stays in the WAL.
        reader = open_database(db, read_only=True)
        try:
            before = get_cached_stats(db)
            assert before.counts.conversations == 1

            writer = open_database(db)
            try:
                from siftd.storage.sqlite import get_or_create_harness, get_or_create_workspace, insert_conversation

                h = get_or_create_harness(writer, "claude_code", source="anthropic", log_format="jsonl")
                w = get_or_create_workspace(writer, "/proj", "2024-01-01T00:00:00Z")
                insert_conversation(writer, "c2", h, w, "2024-01-02T00:00:00Z")
                writer.commit()
            finally:
                writer.close()

            after = get_cached_stats(db)
            assert after.counts.conversations == 2
        finally:
            reader.close()

    def test_economy_is_cached_per_owner_and_scope_until_a_write(self, tmp_path, monkeypatch):
        """``GET /api/v1/stats/economy`` reads through the same witnessed cache as stats."""
        from siftd.api import stats as stats_api
        from siftd.storage.sqlite import get_or_create_harness, get_or_create_workspace, insert_conversation

        db = tmp_path / "economy.db"
        make_db(db, conversations=[{"external_id": "c1"}])
        calls: list[tuple] = []
        real = stats_api.get_economy

        def counting(*, db_path=None, owner=None, model_name=None, workspace_id=None):
            calls.append((owner, model_name))
            return real(db_path=db_path, owner=owner, model_name=model_name, workspace_id=workspace_id)

        monkeypatch.setattr("siftd.api.stats.get_economy", counting)
        first = stats_api.get_cached_economy(db)
        assert stats_api.get_cached_economy(db) is first
        scoped = stats_api.get_cached_economy(db, model_name="m")
        alice = stats_api.get_cached_economy(db, owner="alice")
        assert scoped is not first and alice is not first
        assert stats_api.get_cached_economy(db, model_name="m") is scoped
        assert calls == [(None, None), (None, "m"), ("alice", None)]

        reader = open_database(db, read_only=True)  # the commit stays in the WAL, as under serve
        try:
            writer = open_database(db)
            try:
                h = get_or_create_harness(writer, "claude_code", source="anthropic", log_format="jsonl")
                w = get_or_create_workspace(writer, "/proj", "2024-01-01T00:00:00Z")
                insert_conversation(writer, "c2", h, w, "2024-01-02T00:00:00Z")
                writer.commit()
            finally:
                writer.close()
            after = stats_api.get_cached_economy(db)
        finally:
            reader.close()
        assert after is not first and calls[-1] == (None, None)
        # Storing the fresh answer dropped the answers the write outdated.
        assert {k[3] for k in stats_api._stats_cache if k[2] == "economy"} == {(None, None)}
        invalidate_stats_cache(db)
        assert not stats_api._stats_cache

    def test_write_mid_sweep_is_not_certified_fresh(self, tmp_path, monkeypatch):
        db = tmp_path / "race.db"
        make_db(db, conversations=[{"external_id": "c1"}])

        witnesses = iter([(1, 100, 0, 0), (1, 100, 2, 4096), (1, 100, 2, 4096)])
        monkeypatch.setattr("siftd.api.stats.db_witness", lambda path: next(witnesses))

        calls = 0
        real_get_stats = get_stats

        def counting_get_stats(*, db_path=None, owner=None):
            nonlocal calls
            calls += 1
            return real_get_stats(db_path=db_path, owner=owner)

        monkeypatch.setattr("siftd.api.stats.get_stats", counting_get_stats)

        get_cached_stats(db)  # stamps pre-sweep witness (1, 100, 0, 0)
        get_cached_stats(db)  # sees (1, 100, 2, 4096) -> recomputes
        get_cached_stats(db)  # sees (1, 100, 2, 4096) -> hits cache
        assert calls == 2

    def test_empty_wal_normalizes_to_zero(self, tmp_path):
        db = tmp_path / "empty_wal.db"
        db.write_bytes(b"sqlite")
        wal = Path(f"{db}-wal")

        without_wal = db_witness(db)
        wal.write_bytes(b"")
        with_empty_wal = db_witness(db)
        assert with_empty_wal == without_wal

        wal.write_bytes(b"frame")
        with_live_wal = db_witness(db)
        assert with_live_wal != without_wal
        assert with_live_wal[3] == 5

    def test_missing_db_witness_is_zero(self, tmp_path):
        assert db_witness(tmp_path / "missing.db") == (0, 0, 0, 0)
