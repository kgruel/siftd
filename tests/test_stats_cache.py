"""Tests for the statistics cache and the standalone CLI read-through."""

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
    get_stats,
    read_stats_cache,
    stats_cache_path,
    write_stats_cache,
)
from siftd.cli import main
from siftd.serialization.stats import serialize_stats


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


@pytest.mark.parametrize("cache_state", ["legacy", "changed_db", "previous_version"])
def test_standalone_stats_replaces_stale_cache(tmp_path, monkeypatch, capsys, cache_state):
    db = tmp_path / "local.db"
    open_database(db).close()
    empty = get_stats(db_path=db)
    assert empty.counts.conversations == 0
    write_stats_cache(empty)
    if cache_state == "legacy":
        cache = stats_cache_path()
        payload = json.loads(cache.read_text())
        payload["_meta"].pop("version", None)
        payload["_meta"].pop("db_witness")
        cache.write_text(json.dumps(payload))

    corpus = Path(__file__).parent / "fixtures" / "v014" / "corpus"
    run_ingest(db_path=db, adapter_names=["claude_code"], scan_paths=[str(corpus)], no_fetch=True)
    if cache_state == "previous_version":
        # A previous build could cache incorrect stats even with a fresh witness.
        cache = stats_cache_path()
        payload = json.loads(cache.read_text())
        payload["_meta"]["db_witness"] = list(db_witness(db))
        payload["_meta"].pop("version", None)
        cache.write_text(json.dumps(payload))
    monkeypatch.setattr("siftd.serve.delegation.try_serve", lambda op: None)
    args = ["--db", str(db), "db", "stats", "--json"]

    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["conversations"] == 3
    refreshed = read_stats_cache(db_path=db, require_fresh=True)
    assert refreshed is not None and refreshed.counts.conversations == 3

    def unexpected_sweep(**kw):
        pytest.fail("A fresh cache should satisfy the second invocation")

    monkeypatch.setattr("siftd.api.stats.get_stats", unexpected_sweep)
    monkeypatch.setattr("siftd.api.get_stats", unexpected_sweep)
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["conversations"] == 3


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

    def test_write_read_roundtrip(self, tmp_path, monkeypatch):
        db_file = tmp_path / "siftd.db"
        db_file.write_bytes(b"x" * 1024)
        stats = _make_stats(db_file)

        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path / "cache")
        monkeypatch.setattr("siftd.api.stats.default_db_path", lambda: db_file)

        write_stats_cache(stats)

        cache = stats_cache_path()
        payload = json.loads(cache.read_text())
        del payload["_meta"]
        assert payload == serialize_stats(stats)

        restored = read_stats_cache(db_path=db_file)
        assert restored is not None
        assert restored.counts.conversations == 10
        assert restored.models == ["claude-3-opus", "gpt-4"]

    def test_write_read_with_none_activity_window(self, tmp_path, monkeypatch):
        db_file = tmp_path / "siftd.db"
        db_file.write_bytes(b"x" * 1024)
        stats = _make_stats(db_file)
        # Override with None values
        stats = DatabaseStats(
            **{**stats.__dict__, "activity_window": (None, None), "last_ingest_at": None}
        )

        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path / "cache")
        monkeypatch.setattr("siftd.api.stats.default_db_path", lambda: db_file)

        write_stats_cache(stats)
        restored = read_stats_cache(db_path=db_file)
        assert restored is not None
        assert restored.activity_window == (None, None)
        assert restored.last_ingest_at is None


class TestCacheMiss:
    """Cases where read_stats_cache returns None."""

    def test_missing_cache_returns_none(self, tmp_path, monkeypatch):
        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path / "no-such-dir")
        assert read_stats_cache() is None

    def test_corrupt_cache_returns_none(self, tmp_path, monkeypatch):
        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path)
        cache = tmp_path / "stats.json"
        cache.write_text("not valid json {{{")
        assert read_stats_cache() is None

    def test_wrong_db_path_returns_none(self, tmp_path, monkeypatch):
        db_file = tmp_path / "siftd.db"
        db_file.write_bytes(b"x" * 1024)
        stats = _make_stats(db_file)

        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path / "cache")
        write_stats_cache(stats)

        # Read with a different db_path
        other_db = tmp_path / "other.db"
        other_db.write_bytes(b"y" * 512)
        assert read_stats_cache(db_path=other_db) is None


class TestCacheMeta:
    """Cache file includes metadata for staleness detection."""

    def test_cache_has_meta(self, tmp_path, monkeypatch):
        db_file = tmp_path / "siftd.db"
        db_file.write_bytes(b"x" * 1024)
        stats = _make_stats(db_file)

        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path / "cache")
        write_stats_cache(stats)

        raw = json.loads((tmp_path / "cache" / "stats.json").read_text())
        assert "_meta" in raw
        assert "computed_at" in raw["_meta"]
        assert "db_mtime_ns" in raw["_meta"]
        assert isinstance(raw["_meta"]["db_mtime_ns"], int)
        # The witness is what freshness actually compares (see TestWalWitness).
        assert len(raw["_meta"]["db_witness"]) == 4


class TestCacheOwnerAndFreshness:
    """Per-owner cache files + opt-in db-mtime staleness check."""

    def test_owner_scoped_cache_is_separate_file(self, tmp_path, monkeypatch):
        db_file = tmp_path / "siftd.db"
        db_file.write_bytes(b"x" * 1024)
        stats = _make_stats(db_file)
        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path / "cache")
        monkeypatch.setattr("siftd.api.stats.default_db_path", lambda: db_file)

        write_stats_cache(stats)
        write_stats_cache(stats, owner="alice@example.com")

        assert stats_cache_path() != stats_cache_path("alice@example.com")
        # An owner never reads the unscoped (cross-tenant) file, and vice versa.
        assert read_stats_cache(db_path=db_file, owner="alice@example.com") is not None
        assert read_stats_cache(db_path=db_file, owner="bob@example.com") is None
        assert read_stats_cache(db_path=db_file) is not None

    def test_require_fresh_rejects_changed_db(self, tmp_path, monkeypatch):
        db_file = tmp_path / "siftd.db"
        db_file.write_bytes(b"x" * 1024)
        stats = _make_stats(db_file)
        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path / "cache")
        monkeypatch.setattr("siftd.api.stats.default_db_path", lambda: db_file)

        write_stats_cache(stats)
        assert read_stats_cache(db_path=db_file, require_fresh=True) is not None

        # Touch the DB: the loose read still serves; the fresh read refuses.
        import os
        st = db_file.stat()
        os.utime(db_file, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        assert read_stats_cache(db_path=db_file) is not None
        assert read_stats_cache(db_path=db_file, require_fresh=True) is None

    def test_pre_read_mtime_defeats_the_mid_recompute_race(self, tmp_path, monkeypatch):
        """A write landing mid-recompute must not be certified fresh.

        Stamping mtime at write time (the default) pins the POST-write mtime onto
        PRE-write content, so require_fresh wrongly serves stale. Threading the
        mtime captured BEFORE the read (effective_db_mtime_ns) leaves the stamp
        older than the live mtime, so the next fresh read recomputes instead."""
        import os

        db_file = tmp_path / "siftd.db"
        db_file.write_bytes(b"x" * 1024)
        stats = _make_stats(db_file)
        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path / "cache")
        monkeypatch.setattr("siftd.api.stats.default_db_path", lambda: db_file)

        # Capture mtime, THEN a concurrent writer advances the DB mid-"read".
        captured = db_witness(db_file)
        st = db_file.stat()
        os.utime(db_file, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))

        # Default (stamp-at-write) certifies the now-stale content as fresh — the bug.
        write_stats_cache(stats)
        assert read_stats_cache(db_path=db_file, require_fresh=True) is not None

        # Threading the pre-read stamp leaves it stale → fresh read recomputes.
        write_stats_cache(stats, witness=captured)
        assert read_stats_cache(db_path=db_file, require_fresh=True) is None


class TestWalWitness:
    """A WAL commit must invalidate the cache even though it leaves `siftd.db` alone.

    In WAL mode a commit appends to `-wal`; the main file is only written when a
    checkpoint copies pages back, and with any other connection open that does not
    happen. `serve` always has connections open, so a witness over the main file's
    mtime alone certifies pre-write totals as fresh — indefinitely, until the next
    checkpoint.
    """

    @staticmethod
    def _wal_db(path: Path) -> None:
        make_db(path, conversations=[{"external_id": "c1"}])
        conn = sqlite3.connect(path)
        try:
            assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
            conn.commit()
        finally:
            conn.close()

    def test_a_wal_commit_in_another_connection_invalidates_the_cache(self, tmp_path, monkeypatch):
        db_file = tmp_path / "siftd.db"
        self._wal_db(db_file)
        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path / "cache")
        monkeypatch.setattr("siftd.api.stats.default_db_path", lambda: db_file)

        stale = _make_stats(db_file)
        write_stats_cache(stale, witness=db_witness(db_file))

        # A request in flight holds a reader, so the writer's commit cannot
        # checkpoint back into the main file.
        reader = sqlite3.connect(db_file)
        try:
            reader.execute("SELECT COUNT(*) FROM conversations").fetchall()
            before = db_file.stat().st_mtime_ns
            writer = sqlite3.connect(db_file)
            try:
                writer.execute(
                    "INSERT INTO conversations (id, external_id, harness_id,"
                    " workspace_id, started_at, ended_at)"
                    " SELECT 'conv-wal-1', 'wal-push', harness_id, workspace_id,"
                    " '2024-06-01T00:00:00Z', '2024-06-01T00:00:01Z'"
                    " FROM conversations LIMIT 1"
                )
                writer.commit()
            finally:
                writer.close()

            # The premise: the main file did not move, so an mtime-only witness
            # would still call the cache fresh. (This is why the test fails for
            # the reason it is written for on the pre-fix code.)
            assert db_file.stat().st_mtime_ns == before

            assert read_stats_cache(db_path=db_file, require_fresh=True) is None
        finally:
            reader.close()

    def test_a_commit_during_the_sweep_is_not_certified_fresh(self, tmp_path, monkeypatch):
        """The stamp is captured before the sweep, so a mid-sweep commit leaves it behind.

        This is the coalescing-refresh case: push B lands while the refresh for
        push A is sweeping. Push A's sweep cannot see B, and the main file does not
        move, so the stamp must disagree with the live witness afterwards.
        """
        db_file = tmp_path / "siftd.db"
        self._wal_db(db_file)
        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path / "cache")
        monkeypatch.setattr("siftd.api.stats.default_db_path", lambda: db_file)

        stale = _make_stats(db_file)
        captured = db_witness(db_file)

        reader = sqlite3.connect(db_file)
        try:
            reader.execute("SELECT COUNT(*) FROM conversations").fetchall()
            before = db_file.stat().st_mtime_ns
            writer = sqlite3.connect(db_file)
            try:
                writer.execute("UPDATE conversations SET branch = 'wal-branch'")
                writer.commit()
            finally:
                writer.close()
            assert db_file.stat().st_mtime_ns == before

            write_stats_cache(stale, witness=captured)
            assert read_stats_cache(db_path=db_file, require_fresh=True) is None
        finally:
            reader.close()

    def test_the_witness_is_stable_until_something_writes(self, tmp_path):
        """Idempotent when nothing happens, and it moves on a commit *and* on the
        checkpoint that a closing connection performs."""
        db_file = tmp_path / "siftd.db"
        self._wal_db(db_file)
        before = db_witness(db_file)
        assert db_witness(db_file) == before  # two stats must not look like a write

        reader = sqlite3.connect(db_file)
        reader.execute("SELECT COUNT(*) FROM conversations").fetchall()
        writer = sqlite3.connect(db_file)
        writer.execute("UPDATE conversations SET branch = 'wal-branch'")
        writer.commit()
        writer.close()
        assert db_witness(db_file) != before  # the WAL append

        reader.close()
        assert db_witness(db_file) != before  # the checkpoint it triggered

    def test_a_checkpoint_after_the_sweep_costs_one_recompute_not_many(self, tmp_path, monkeypatch):
        """Closing the last connection checkpoints and truncates the WAL.

        That moves the main file, so a stamp taken before it is stale — once. The
        recompute that follows stamps the post-checkpoint state (empty WAL
        normalised away), and every later read hits. Without the normalisation the
        truncation itself would invalidate the cache again, forever.
        """
        db_file = tmp_path / "siftd.db"
        self._wal_db(db_file)
        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path / "cache")
        monkeypatch.setattr("siftd.api.stats.default_db_path", lambda: db_file)

        writer = sqlite3.connect(db_file)
        try:
            writer.execute("UPDATE conversations SET branch = 'wal-branch'")
            writer.commit()
            write_stats_cache(_make_stats(db_file), witness=db_witness(db_file))
        finally:
            writer.close()  # the checkpoint: main file written, WAL gone

        assert read_stats_cache(db_path=db_file, require_fresh=True) is None
        from siftd.api.stats import refresh_stats_cache

        refresh_stats_cache(db_file)
        assert read_stats_cache(db_path=db_file, require_fresh=True) is not None
        assert read_stats_cache(db_path=db_file, require_fresh=True) is not None

    def test_an_idle_reader_does_not_invalidate_the_cache(self, tmp_path, monkeypatch):
        """Opening and closing a connection with no write must not move the stamp."""
        db_file = tmp_path / "siftd.db"
        self._wal_db(db_file)
        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path / "cache")
        monkeypatch.setattr("siftd.api.stats.default_db_path", lambda: db_file)

        write_stats_cache(_make_stats(db_file), witness=db_witness(db_file))
        reader = sqlite3.connect(db_file)
        reader.execute("SELECT COUNT(*) FROM conversations").fetchall()
        reader.close()
        assert read_stats_cache(db_path=db_file, require_fresh=True) is not None

    def test_a_cache_without_a_witness_is_not_fresh(self, tmp_path, monkeypatch):
        """A cache written before the witness existed cannot certify anything."""
        db_file = tmp_path / "siftd.db"
        db_file.write_bytes(b"x" * 1024)
        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path / "cache")
        monkeypatch.setattr("siftd.api.stats.default_db_path", lambda: db_file)
        write_stats_cache(_make_stats(db_file))

        path = tmp_path / "cache" / "stats.json"
        raw = json.loads(path.read_text())
        raw["_meta"].pop("db_witness", None)
        path.write_text(json.dumps(raw))

        assert read_stats_cache(db_path=db_file) is not None
        assert read_stats_cache(db_path=db_file, require_fresh=True) is None


class TestIngestLeavesTheCacheToReaders:
    """Integration: ingest no longer warms the stats cache (S7).

    It used to: every ingest paid a full sweep to spare the next reader one. The
    sweep now reads the derived tier (~30 ms warm, ~270 ms cold), so the warm-up
    cost more than the reader it anticipated — and a one-conversation ingest was
    295 ms, of which 245 ms was the warm-up. The CLI is a tiered reader: serve,
    then cache, then compute.
    """

    def test_ingest_does_not_write_a_cache_and_reading_still_works(self, tmp_path, monkeypatch):
        from siftd.cli import main

        monkeypatch.setattr("siftd.api.stats.cache_dir", lambda: tmp_path / "cache")
        db = tmp_path / "test.db"

        # Create a DB with a conversation so ingest has something to count
        make_db(db, conversations=[{"external_id": "c1"}])

        # Exercise a no-op ingest without discovering the developer's personal logs.
        sources = tmp_path / "sessions"
        sources.mkdir()
        assert main(["--db", str(db), "ingest", "--adapter", "codex_cli", "--path", str(sources), "--quiet"]) == 0

        assert not (tmp_path / "cache" / "stats.json").exists(), (
            "ingest warmed the cache again: it should leave that to the reader"
        )

        # ... and a reader computes the same numbers without it.
        stats = get_stats(db_path=db)
        assert stats.counts.conversations == 1
        assert read_stats_cache(db_path=db) is None


def test_refresh_uses_pre_sweep_witness_and_owner(tmp_path, monkeypatch):
    """The witness is captured before the sweep, so a write landing inside it can
    only ever leave the cache looking stale — never the reverse."""
    db = tmp_path / "test.db"
    db.write_bytes(b"db")
    stats = _make_stats(db)
    witnesses = iter([(1, 2, 3, 4), (5, 6, 7, 8)])
    written = []
    monkeypatch.setattr("siftd.api.stats.db_witness", lambda path: next(witnesses))

    def sweep(*, db_path, owner):
        assert (db_path, owner) == (db, "alice")
        assert next(witnesses) == (5, 6, 7, 8)  # the DB moved mid-sweep
        return stats

    def cache(result, *, owner, witness):
        written.append((result, owner, witness))
        raise OSError("cache unavailable")

    from siftd.api.stats import refresh_stats_cache

    monkeypatch.setattr("siftd.api.stats.get_stats", sweep)
    monkeypatch.setattr("siftd.api.stats.write_stats_cache", cache)
    assert refresh_stats_cache(db, owner="alice") is stats
    assert written == [(stats, "alice", (1, 2, 3, 4))]
