"""Delta-maintained rollups must equal what a full rebuild derives, row for row.

``usage_by_conv_model`` and ``conversation_stats`` are maintained two ways: a full
rebuild (initial ingest, slice, backfill, pricing changes, migrations) and a
per-conversation delta (incremental ingest, merge, a scoped refresh). Two paths
that compute the same thing can drift, and drift here is silent — the numbers are
just wrong. So the delta path is not trusted by inspection: every test below ends
by re-deriving the same database with ``rebuild_rollups`` and comparing the two
tables exactly.

The fixture matrix is chosen for the shapes where the two paths could disagree:

* a prompt-only conversation (``conversation_stats`` has a row, the rollup has none)
* a NULL-model response, and the dominant-model tiebreak that prefers a named model
* harness-source fallback pricing (a NULL ``provider_id`` priced via ``harnesses.source``)
* cache tokens read from the polymorphic ``attributes`` table
* a billed-model attribute that moves a response to another model
* session billing (``conversation_model_usage``), and the purely-unallocated session
  that has an ``UNALLOCATED_SESSION_USAGE_ATTRIBUTE`` and no usage row at all

And the write paths that maintain it: ingest (new, replaced, deleted), merge, and
the two recovery cases — a run that dies between committing content and
maintaining the tier, and a tier that was truncated behind a clean flag.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest
from conftest import make_conversation, make_db

import siftd.storage.sqlite as sq
from siftd.adapters import aider
from siftd.adapters.contract import adapt
from siftd.api.ingest import run_ingest, run_rebuild_rollups
from siftd.api.merge import merge_database
from siftd.domain.models import (
    BILLED_MODEL_ATTRIBUTE,
    SESSION_COVERED_RESPONSE_ATTRIBUTE,
    UNALLOCATED_SESSION_USAGE_ATTRIBUTE,
)
from siftd.domain.source import Source
from siftd.ingestion import ingest_all
from siftd.ingestion import orchestration
from siftd.storage.derived_state import (
    FTS,
    ROLLUPS,
    is_dirty,
    mark_clean,
    mark_dirty,
)
from siftd.storage.fts import count_fts_drift
from siftd.storage.sql_helpers import SCOPE_TABLE
from siftd.storage.sqlite import delete_conversations, open_database
from siftd.storage.usage_rollup import (
    rebuild_rollups,
    refresh_rollups,
    rollup_sync_status,
)

# ---------------------------------------------------------------------------
# Snapshots: the two tables, in a comparable order
# ---------------------------------------------------------------------------

_ROLLUP_COLS = (
    "conversation_id, model_id, provider_id, input_tokens, output_tokens, "
    "response_count, responses_with_tokens, cost, cache_read_tokens, cache_creation_tokens"
)
_STATS_COLS = "conversation_id, prompt_count, response_count, total_tokens, model_name, cost"


def _snapshot(conn: sqlite3.Connection) -> tuple[list[tuple], list[tuple]]:
    """Both rollup tables, with costs rounded past float-addition noise.

    The two paths may sum the same addends in a different order, so the unrounded
    dollar column is compared at 9 decimal places. ``conversation_stats.cost`` is
    already rounded to 4 by the derivation and is compared exactly.
    """
    rollup = [
        tuple(r[:-3]) + (None if r[-3] is None else round(r[-3], 9),) + tuple(r[-2:])
        for r in conn.execute(
            f"SELECT {_ROLLUP_COLS} FROM usage_by_conv_model ORDER BY 1, 2, 3"
        ).fetchall()
    ]
    stats = [
        tuple(r)
        for r in conn.execute(f"SELECT {_STATS_COLS} FROM conversation_stats ORDER BY 1").fetchall()
    ]
    return rollup, stats


def _assert_matches_rebuild(conn: sqlite3.Connection) -> None:
    """The delta result must equal a rebuild of the same rows — in both tables."""
    delta = _snapshot(conn)
    rebuild_rollups(conn)
    assert _snapshot(conn) == delta


def _ids(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT id FROM conversations ORDER BY started_at")]


# ---------------------------------------------------------------------------
# A database covering every shape the rollup distinguishes
# ---------------------------------------------------------------------------


def _price(conn, model_id, provider_id, inp=3.0, out=15.0, cache_read=0.3, cache_creation=3.75):
    conn.execute(
        "INSERT INTO pricing (id, model_id, provider_id, input_per_mtok, output_per_mtok,"
        " cache_read_per_mtok, cache_creation_per_mtok) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (f"pr-{model_id}-{provider_id}", model_id, provider_id, inp, out, cache_read, cache_creation),
    )


def _prompt(conn, conv_id, external_id):
    prompt_id = sq.insert_prompt(conn, conv_id, external_id, "2024-01-01T00:00:00Z")
    sq.insert_prompt_content(conn, prompt_id, 0, "text", '{"text": "hello"}')
    return prompt_id


def _response(conn, conv_id, prompt_id, model_id, provider_id, external_id, inp=100, out=50):
    return sq.insert_response(
        conn, conv_id, prompt_id, model_id, provider_id, external_id,
        "2024-01-01T00:00:01Z", inp, out,
    )


def _seed(conn: sqlite3.Connection) -> dict[str, str]:
    """One conversation per shape; returns ``name -> conversation id``."""
    harness = sq.get_or_create_harness(conn, "claude_code", source="anthropic", log_format="jsonl")
    other_harness = sq.get_or_create_harness(conn, "codex_cli", source="openai", log_format="jsonl")
    ws = sq.get_or_create_workspace(conn, "/proj", "2024-01-01T00:00:00Z")
    model_a = sq.get_or_create_model(conn, "claude-a")
    model_b = sq.get_or_create_model(conn, "claude-b")
    model_c = sq.get_or_create_model(conn, "claude-c")
    anthropic = sq.get_or_create_provider(conn, "anthropic")
    openai = sq.get_or_create_provider(conn, "openai")
    _price(conn, model_a, anthropic, 3.0, 15.0)
    _price(conn, model_b, anthropic, 1.0, 5.0)
    _price(conn, model_c, openai, 2.0, 8.0)

    ids: dict[str, str] = {}

    def conv(name, harness_id=harness):
        ids[name] = sq.insert_conversation(
            conn, name, harness_id, ws, "2024-01-01T00:00:00Z"
        )
        return ids[name], _prompt(conn, ids[name], f"p-{name}")

    cid, pid = conv("plain")
    _response(conn, cid, pid, model_a, anthropic, "r-plain-1")
    _response(conn, cid, pid, model_a, anthropic, "r-plain-2")

    conv("prompt-only")

    cid, pid = conv("null-model")
    _response(conn, cid, pid, None, None, "r-null-1", inp=10, out=5)

    # Equal response counts for a named model and the NULL group: the named model
    # wins the dominant-model tiebreak.
    cid, pid = conv("tie")
    _response(conn, cid, pid, model_a, anthropic, "r-tie-1")
    _response(conn, cid, pid, None, None, "r-tie-2")

    # NULL provider: priced only through the harness's source provider.
    cid, pid = conv("fallback")
    _response(conn, cid, pid, model_b, None, "r-fallback-1", inp=1_000_000, out=0)

    # Cache tokens live in the polymorphic attributes table, keyed on the response.
    cid, pid = conv("cache")
    resp = _response(conn, cid, pid, model_a, anthropic, "r-cache-1", inp=1200, out=300)
    sq.set_attribute(conn, "response", resp, "cache_read_input_tokens", "1000", scope="provider")
    sq.set_attribute(conn, "response", resp, "cache_creation_input_tokens", "200", scope="provider")

    # Billed-model attribution: the response ran as model_a but the provider billed model_c.
    cid, pid = conv("billed", other_harness)
    resp = _response(conn, cid, pid, model_a, openai, "r-billed-1", inp=100, out=50)
    sq.set_attribute(conn, "response", resp, BILLED_MODEL_ATTRIBUTE, "claude-c", scope="provider")

    # Session billing: whole-session totals observed for two models, replacing the
    # response-derived groups but keeping the response counts.
    cid, pid = conv("session")
    _response(conn, cid, pid, model_a, anthropic, "r-session-1", inp=100, out=50)
    conn.executemany(
        "INSERT INTO conversation_model_usage VALUES (?, ?, ?, ?, ?, ?)",
        [(cid, model_a, 35, None, 7, None), (cid, model_b, 11, 0, 3, 1)],
    )

    # Purely unallocated session usage: an attribute and NO usage row. Its
    # NULL-model group is the session residuals, not the response-derived bucket.
    cid, pid = conv("unallocated")
    _response(conn, cid, pid, model_a, anthropic, "r-unalloc-1", inp=100, out=50)
    sq.set_attribute(
        conn,
        "conversation",
        cid,
        UNALLOCATED_SESSION_USAGE_ATTRIBUTE,
        '{"inputTokens": 900, "outputTokens": 40, "cacheReadTokens": 10, "cacheWriteTokens": 5}',
        scope="analyzer",
    )

    # A response covered by session billing loses its own token facts.
    cid, pid = conv("covered")
    resp = _response(conn, cid, pid, model_a, anthropic, "r-covered-1", inp=100, out=50)
    sq.set_attribute(conn, "response", resp, SESSION_COVERED_RESPONSE_ATTRIBUTE, "true", scope="provider")
    conn.executemany(
        "INSERT INTO conversation_model_usage VALUES (?, ?, ?, ?, ?, ?)",
        [(cid, model_a, 55, 22, 0, 0)],
    )

    conn.commit()
    return ids


@pytest.fixture
def conn(tmp_path):
    """A database holding every rollup shape, tier already built."""
    db = tmp_path / "matrix.db"
    connection = sq.create_database(db)
    sq.ensure_pricing_table(connection)
    _seed(connection)
    rebuild_rollups(connection, commit=True)
    yield connection
    connection.close()


def _seed_ids(conn: sqlite3.Connection) -> dict[str, str]:
    """``name -> conversation id`` for a database built by :func:`_seed`."""
    return {
        row[0]: row[1]
        for row in conn.execute("SELECT external_id, id FROM conversations")
    }


# ---------------------------------------------------------------------------
# The invariant: delta == rebuild
# ---------------------------------------------------------------------------


class TestDeltaEquivalence:
    def test_refresh_rebuilds_every_shape_identically(self, conn):
        """Wipe the tier and re-derive it one conversation at a time."""
        full = _snapshot(conn)
        conn.execute("DELETE FROM usage_by_conv_model")
        conn.execute("DELETE FROM conversation_stats")
        for cid in _ids(conn):
            refresh_rollups(conn, [cid])
        assert _snapshot(conn) == full
        _assert_matches_rebuild(conn)

    def test_refresh_all_at_once_identically(self, conn):
        full = _snapshot(conn)
        conn.execute("DELETE FROM usage_by_conv_model")
        conn.execute("DELETE FROM conversation_stats")
        refresh_rollups(conn, _ids(conn))
        assert _snapshot(conn) == full

    def test_refresh_leaves_untouched_conversations_alone(self, conn):
        """A scoped refresh must not silently rewrite the rest of the corpus."""
        target = _ids(conn)[0]
        before = {
            tuple(r)
            for r in conn.execute(
                f"SELECT {_ROLLUP_COLS} FROM usage_by_conv_model WHERE conversation_id != ?", (target,)
            )
        }
        refresh_rollups(conn, [target])
        after = {
            tuple(r)
            for r in conn.execute(
                f"SELECT {_ROLLUP_COLS} FROM usage_by_conv_model WHERE conversation_id != ?", (target,)
            )
        }
        assert after == before

    def test_refresh_is_idempotent(self, conn):
        once = _snapshot(conn)
        for _ in range(3):
            refresh_rollups(conn, _ids(conn))
        assert _snapshot(conn) == once

    def test_delta_does_not_clear_the_flag(self, conn):
        """Only a covering writer or a full rebuild may claim the tier is current."""
        mark_dirty(conn, ROLLUPS)
        conn.commit()
        refresh_rollups(conn, _ids(conn))
        assert is_dirty(conn, ROLLUPS) is True

    def test_a_full_rebuild_clears_the_flag(self, conn):
        mark_dirty(conn, ROLLUPS)
        rebuild_rollups(conn)
        assert is_dirty(conn, ROLLUPS) is False

    def test_the_scope_table_does_not_outlive_the_refresh(self, conn):
        refresh_rollups(conn, _ids(conn)[:1])
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = ?", (SCOPE_TABLE,)
        ).fetchone() is None
        assert conn.execute(
            "SELECT 1 FROM sqlite_temp_master WHERE name = ?", (SCOPE_TABLE,)
        ).fetchone() is None


class TestValues:
    """Pin what the rows MEAN, so equivalence cannot be two paths agreeing on a bug.

    Every assertion here is a value a reader of `siftd stats` sees, and each pins one
    way the derivation could be subtly wrong: the wrong price source, a cache token
    counted twice, a session override that replaces counts instead of tokens.
    """

    def _model(self, conn, name):
        return conn.execute("SELECT id FROM models WHERE name = ?", (name,)).fetchone()[0]

    def _row(self, conn, conv_id, model_id):
        return conn.execute(
            "SELECT input_tokens, output_tokens, response_count, responses_with_tokens,"
            " cost, cache_read_tokens, cache_creation_tokens"
            " FROM usage_by_conv_model WHERE conversation_id = ? AND model_id IS ?",
            (conv_id, model_id),
        ).fetchone()

    def test_a_prompt_only_conversation_has_stats_but_no_rollup_row(self, conn):
        ids = _seed_ids(conn)
        stats = conn.execute(
            "SELECT prompt_count, response_count, total_tokens, model_name, cost"
            " FROM conversation_stats WHERE conversation_id = ?", (ids["prompt-only"],)
        ).fetchone()
        assert tuple(stats) == (1, 0, 0, None, None)
        assert conn.execute(
            "SELECT COUNT(*) FROM usage_by_conv_model WHERE conversation_id = ?",
            (ids["prompt-only"],),
        ).fetchone()[0] == 0

    def test_cache_tokens_are_the_true_total_and_stored_disjointly(self, conn):
        row = self._row(conn, _seed_ids(conn)["cache"], self._model(conn, "claude-a"))
        input_tokens, _out, _resp, _with, _cost, cache_read, cache_creation = row
        assert (input_tokens, cache_read, cache_creation) == (2400, 1000, 200)
        assert input_tokens == 1200 + cache_read + cache_creation  # uncached + both components

    def test_a_null_provider_prices_through_the_harness_source(self, conn):
        row = self._row(conn, _seed_ids(conn)["fallback"], self._model(conn, "claude-b"))
        assert row["cost"] == pytest.approx(1.0)  # 1M input at $1/Mtok, harness source 'anthropic'

    def test_a_billed_model_attribute_moves_the_charge(self, conn):
        row = self._row(conn, _seed_ids(conn)["billed"], self._model(conn, "claude-c"))
        assert row["cost"] == pytest.approx((100 * 2.0 + 50 * 8.0) / 1_000_000)

    def test_a_named_model_wins_the_dominant_model_tiebreak(self, conn):
        name = conn.execute(
            "SELECT model_name FROM conversation_stats WHERE conversation_id = ?",
            (_seed_ids(conn)["tie"],),
        ).fetchone()[0]
        assert name == "claude-a"

    def test_session_billing_replaces_tokens_not_response_counts(self, conn):
        ids = _seed_ids(conn)
        main = self._row(conn, ids["session"], self._model(conn, "claude-a"))
        other = self._row(conn, ids["session"], self._model(conn, "claude-b"))
        # Token facts come from the session observation, response counts stay observed.
        assert (main["input_tokens"], main["output_tokens"]) == (35, 50)
        assert main["response_count"] == 1
        assert (other["input_tokens"], other["output_tokens"]) == (11, 0)
        assert other["response_count"] == 0

    def test_a_purely_unallocated_session_becomes_the_null_model_bucket(self, conn):
        """An attribute and no usage row: the residual session totals are the group."""
        row = self._row(conn, _seed_ids(conn)["unallocated"], None)
        assert (row["input_tokens"], row["output_tokens"]) == (900, 40)
        assert (row["cache_read_tokens"], row["cache_creation_tokens"]) == (10, 5)
        # ...and the response's own group is untouched beside it.
        named = self._row(conn, _seed_ids(conn)["unallocated"], self._model(conn, "claude-a"))
        assert (named["input_tokens"], named["output_tokens"]) == (100, 50)
        assert conn.execute(
            "SELECT total_tokens FROM conversation_stats WHERE conversation_id = ?",
            (_seed_ids(conn)["unallocated"],),
        ).fetchone()[0] == 1090

    def test_the_same_values_come_out_of_a_scoped_refresh(self, conn):
        """The deltas above are the rebuild's; a scoped refresh must reproduce them."""
        ids = _seed_ids(conn)
        expected = _snapshot(conn)
        conn.execute("DELETE FROM usage_by_conv_model")
        conn.execute("DELETE FROM conversation_stats")
        refresh_rollups(conn, list(ids.values()))
        assert _snapshot(conn) == expected


class TestStatusCounters:
    def test_a_current_tier_has_nothing_to_report(self, conn):
        status = rollup_sync_status(conn)
        assert status.conversations == len(_ids(conn))
        assert status.stats_rows == status.conversations
        assert status.rollup_rows == status.responses

    def test_a_truncated_stats_table_shows_missing_rows(self, conn):
        conn.execute("DELETE FROM conversation_stats WHERE conversation_id = ?", (_ids(conn)[0],))
        status = rollup_sync_status(conn)
        assert status.stats_rows == status.conversations - 1

    def test_a_raw_event_delete_shows_extra_rollup_rows(self, conn):
        target = _ids(conn)[0]
        conn.execute("DELETE FROM events WHERE conversation_id = ? AND kind = 'response'", (target,))
        status = rollup_sync_status(conn)
        assert status.rollup_rows > status.responses


# ---------------------------------------------------------------------------
# Ingest: the write path that maintains the tier
# ---------------------------------------------------------------------------

_SESSION_ONE = """# aider chat started at 2025-07-15 14:32:01

#### write a hello world script

Here it is.

> Tokens: 2.1k sent, 256 received. Cost: $0.01
"""

_SESSION_TWO = """
# aider chat started at 2025-07-15 15:10:00

#### fix the bug in auth.py

Fixed.

> Tokens: 4.5k sent, 1.2k received. Cost: $0.05
"""

_SESSION_THREE = """
# aider chat started at 2025-07-15 16:00:00

#### add a test

Added.
"""

_SESSION_FOUR = """
# aider chat started at 2025-07-15 16:30:00

#### document the api

Documented.
"""


def _aider_at(project_dir: Path):
    """The real aider parser, discovering only under ``project_dir``."""

    class _Adapter:
        ADAPTER_INTERFACE_VERSION = 1
        NAME = aider.NAME
        DEFAULT_LOCATIONS: list[str] = []
        DEDUP_STRATEGY = aider.DEDUP_STRATEGY
        HARNESS_SOURCE = aider.HARNESS_SOURCE
        HARNESS_LOG_FORMAT = aider.HARNESS_LOG_FORMAT
        HARNESS_DISPLAY_NAME = aider.HARNESS_DISPLAY_NAME
        TOOL_ALIASES = aider.TOOL_ALIASES
        can_handle = staticmethod(aider.can_handle)
        parse = staticmethod(adapt(aider).parse)

        @staticmethod
        def discover(locations=None):
            yield from aider.discover([str(project_dir)])

    return _Adapter


@pytest.fixture
def project(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".aider.chat.history.md").write_text(_SESSION_ONE)
    return proj


def _append(project: Path, text: str) -> None:
    path = project / ".aider.chat.history.md"
    path.write_text(path.read_text() + text)


class TestIngestPath:
    def test_initial_ingest_is_current_and_clean(self, tmp_path, project):
        _append(project, _SESSION_TWO)
        conn = sq.create_database(tmp_path / "siftd.db")
        ingest_all(conn, [_aider_at(project)])
        assert is_dirty(conn, ROLLUPS) is False
        _assert_matches_rebuild(conn)

    def test_incremental_ingest_matches_a_rebuild(self, tmp_path, project, monkeypatch):
        conn = sq.create_database(tmp_path / "siftd.db")
        ingest_all(conn, [_aider_at(project)])
        before = _snapshot(conn)

        def unexpected_rebuild(*args, **kwargs):
            pytest.fail("a clean ingest should use a conversation-scoped delta")

        _append(project, _SESSION_TWO)  # a new session, one new conversation
        with monkeypatch.context() as patch:
            patch.setattr("siftd.storage.usage_rollup.rebuild_rollups", unexpected_rebuild)
            ingest_all(conn, [_aider_at(project)])

        after = _snapshot(conn)
        assert after != before, "the new conversation must reach the tier"
        assert is_dirty(conn, ROLLUPS) is False
        _assert_matches_rebuild(conn)

    def test_grown_session_replaces_and_matches_a_rebuild(self, tmp_path, project):
        conn = sq.create_database(tmp_path / "siftd.db")
        ingest_all(conn, [_aider_at(project)])
        _append(project, _SESSION_THREE)  # the same session grew
        ingest_all(conn, [_aider_at(project)])
        assert is_dirty(conn, ROLLUPS) is False
        _assert_matches_rebuild(conn)

    def test_a_source_that_rolls_back_leaves_no_claim_behind(self, tmp_path, monkeypatch):
        """A stored-then-rolled-back conversation is not a touched conversation.

        ``_maintain_rollups`` passes ``len(touched)`` as the number of rollup flags
        this run raised and clears the flag only when the generation advanced by
        exactly that much. A store's own flag rolls back with its source, so a
        rolled-back id in ``touched`` inflates the count — and in a run that also
        committed a source it can never match: the flag stays dirty and every later
        run rebuilds the whole rollup, silently O(corpus) per ingest. Errored files
        are retried on every run, so one persistently failing file taxes every
        ingest.

        Both halves matter to reproduce: the flag must be clean at entry (else the
        rebuild branch runs) and the run must commit something (else the rollback
        leaves the flag exactly as it was).
        """
        conn = sq.create_database(tmp_path / "siftd.db")

        def adapter(path: Path, items: list):
            path.write_text("v1")

            class _SessionAdapter:
                NAME = "test_session"
                DEDUP_STRATEGY = "session"
                HARNESS_SOURCE = "test"

                @staticmethod
                def can_handle(source):
                    return True

                @staticmethod
                def parse(source):
                    return list(items)

                @staticmethod
                def discover():
                    yield Source(kind="file", location=str(path))

            return _SessionAdapter

        def conversation(external_id: str, day: int):
            return make_conversation(
                external_id=external_id, ended_at=f"2024-01-{day:02d}T11:00:00Z"
            )

        # A first run settles the flag (a fresh database opens with the tier dirty).
        ingest_all(conn, [adapter(tmp_path / "first.db", [conversation("sess-first", 1)])])
        assert is_dirty(conn, ROLLUPS) is False

        good = adapter(tmp_path / "good.db", [conversation("sess-good", 2)])
        bad = adapter(tmp_path / "bad.db", [conversation("sess-a", 3), conversation("sess-b", 4)])
        real_store = orchestration.store_conversation
        calls: list[str] = []

        def fail_on_sess_b(conn_, conv, *args, **kwargs):
            calls.append(conv.external_id)
            if conv.external_id == "sess-b":
                raise RuntimeError("second conversation of the file failed")
            return real_store(conn_, conv, *args, **kwargs)

        monkeypatch.setattr(orchestration, "store_conversation", fail_on_sess_b)

        stats = ingest_all(conn, [good, bad])
        assert calls == ["sess-good", "sess-a", "sess-b"], calls
        assert stats.files_errored == 1
        assert sorted(r[0] for r in conn.execute("SELECT external_id FROM conversations")) == [
            "sess-first", "sess-good",
        ], "the failing source rolled back; the good one committed"
        assert is_dirty(conn, ROLLUPS) is False, "the rolled-back store's claim kept the flag dirty"
        _assert_matches_rebuild(conn)

    def test_deleted_conversation_takes_its_rows_with_it(self, tmp_path, project):
        _append(project, _SESSION_TWO)
        conn = sq.create_database(tmp_path / "siftd.db")
        ingest_all(conn, [_aider_at(project)])
        [victim] = [r[0] for r in conn.execute("SELECT id FROM conversations LIMIT 1")]

        delete_conversations(conn, [victim])
        conn.commit()

        assert conn.execute(
            "SELECT 1 FROM usage_by_conv_model WHERE conversation_id = ?", (victim,)
        ).fetchone() is None
        assert conn.execute(
            "SELECT 1 FROM conversation_stats WHERE conversation_id = ?", (victim,)
        ).fetchone() is None
        _assert_matches_rebuild(conn)

    def test_an_entry_dirty_fts_flag_is_reverified_by_the_run(self, tmp_path, project):
        """A dirty FTS flag with no drift costs every search until something counts it.

        ``mark_dirty`` alone (an out-of-band write later undone, a cascade delete
        that took its index rows with it) leaves a flag whose anti-join is zero.
        Ingest already holds the write lock, so it verifies once here instead of
        leaving every search to pay — the doctor's only advice was a full rebuild.
        """
        db = tmp_path / "siftd.db"
        conn = sq.create_database(db)
        _append(project, _SESSION_TWO)
        ingest_all(conn, [_aider_at(project)])
        assert is_dirty(conn, FTS) is False

        mark_dirty(conn, FTS)  # flagged, but the index is in sync
        conn.commit()
        assert count_fts_drift(conn) == {"orphaned_count": 0, "missing_count": 0}

        _append(project, _SESSION_THREE)
        ingest_all(conn, [_aider_at(project)])
        assert is_dirty(conn, FTS) is False, "the run verified and cleared it"
        assert count_fts_drift(conn) == {"orphaned_count": 0, "missing_count": 0}

    def test_the_reconciliation_does_not_clear_real_drift(self, tmp_path, project):
        """Only a rebuild covers a write no indexer saw; a count must not clear it."""
        db = tmp_path / "siftd.db"
        conn = sq.create_database(db)
        _append(project, _SESSION_TWO)
        ingest_all(conn, [_aider_at(project)])

        # A row inserted straight into event_content: the trigger flags it, no
        # indexer has seen it, so the drift is real. (A no-op run afterwards: a
        # run that stored a conversation could legitimately delete this row with
        # the conversation that owns it, which is not what this test is about.)
        conn.execute(
            "INSERT INTO event_content (id, event_id, block_index, block_type, content)"
            " SELECT 'raw-1', id, 99, 'text', '{\"text\": \"smuggled\"}' FROM events LIMIT 1"
        )
        conn.commit()
        assert is_dirty(conn, FTS) is True
        before = count_fts_drift(conn)
        assert before["missing_count"] >= 1

        ingest_all(conn, [_aider_at(project)])
        assert is_dirty(conn, FTS) is True
        assert count_fts_drift(conn) == before

    def test_delete_then_ingest_leaves_the_rest_correct(self, tmp_path, project):
        _append(project, _SESSION_TWO)
        conn = sq.create_database(tmp_path / "siftd.db")
        ingest_all(conn, [_aider_at(project)])
        [victim] = [r[0] for r in conn.execute(
            "SELECT id FROM conversations WHERE external_id LIKE '%14:32:01%'"
        )]

        delete_conversations(conn, [victim])
        conn.commit()
        _append(project, _SESSION_THREE)
        ingest_all(conn, [_aider_at(project)])

        assert is_dirty(conn, ROLLUPS) is False
        _assert_matches_rebuild(conn)

    def test_a_noop_ingest_touches_no_rollup_statement(self, tmp_path, project):
        """The unchanged-file pass is most runs: it must do no derived work at all."""
        conn = sq.create_database(tmp_path / "siftd.db")
        ingest_all(conn, [_aider_at(project)])
        before = _snapshot(conn)

        seen: list[str] = []
        conn.set_trace_callback(seen.append)
        ingest_all(conn, [_aider_at(project)])
        conn.set_trace_callback(None)

        derived = [
            sql for sql in seen
            if "usage_by_conv_model" in sql
            or ("conversation_stats" in sql and "sqlite_master" not in sql)
        ]
        assert derived == []
        assert _snapshot(conn) == before

    def test_a_noop_ingest_on_an_unflagged_database_rebuilds_once(self, tmp_path, project):
        """A database that has never recorded its tier is dirty by absence."""
        conn = sq.create_database(tmp_path / "siftd.db")
        ingest_all(conn, [_aider_at(project)])
        conn.execute("DELETE FROM derived_state WHERE name = ?", (ROLLUPS,))
        conn.execute("DELETE FROM usage_by_conv_model")
        conn.commit()

        ingest_all(conn, [_aider_at(project)])  # nothing changed on disk

        assert is_dirty(conn, ROLLUPS) is False
        _assert_matches_rebuild(conn)


# ---------------------------------------------------------------------------
# Merge: the sync path
# ---------------------------------------------------------------------------


def _merge_source(path: Path, external_ids: list[str]) -> Path:
    db = sq.create_database(path)
    harness = sq.get_or_create_harness(db, "claude_code", source="anthropic", log_format="jsonl")
    ws = sq.get_or_create_workspace(db, "/proj", "2024-01-01T00:00:00Z")
    model = sq.get_or_create_model(db, "claude-a")
    for name in external_ids:
        cid = sq.insert_conversation(db, name, harness, ws, "2024-01-01T00:00:00Z")
        pid = sq.insert_prompt(db, cid, f"p-{name}", "2024-01-01T00:00:00Z")
        sq.insert_response(
            db, cid, pid, model, None, f"r-{name}", "2024-01-01T00:00:01Z", 100, 50,
        )
    rebuild_rollups(db)
    db.commit()
    db.close()
    return path


class TestConcurrentWriters:
    """A scope spans commits, so "the flag was clean at entry" is not a proof.

    An ingest run snapshots the rollups flag before its first store and settles it
    after many per-conversation commits. Any other writer that flags the product
    in between — a price change on the next ``open_database``, a concurrent merge
    that found the tier dirty — describes a write this run never covered, and
    clearing its flag would leave stale costs in place with nothing to notice:
    ``derived-rollups`` counts rows and response counts, not dollars.
    """

    def test_a_flag_set_during_the_run_survives_it(self, tmp_path, project):
        db = tmp_path / "siftd.db"
        conn = sq.create_database(db)
        _append(project, _SESSION_TWO + _SESSION_THREE)
        ingest_all(conn, [_aider_at(project)])
        assert is_dirty(conn, ROLLUPS) is False
        _append(project, _SESSION_FOUR)  # one conversation for this run to store
        # 1 touched of 4 conversations: the delta path, not a rebuild.

        # A second connection (another process, in the real case) flags the tier
        # while the run is in flight — between its first store and its maintenance.
        # This is the shape `open_database` produces on a changed price: the flag
        # plus an input change (here, the rate itself) that reaches conversations
        # this run never touched.
        held: list[sqlite3.Connection] = []

        def foreign_flag(source, path):
            if held:
                return
            other = sqlite3.connect(db)
            other.execute("PRAGMA busy_timeout = 5000")
            other.execute("UPDATE pricing SET input_per_mtok = input_per_mtok * 2")
            mark_dirty(other, ROLLUPS)
            other.commit()
            held.append(other)

        try:
            ingest_all(conn, [_aider_at(project)], on_file=foreign_flag)
        finally:
            for other in held:
                other.close()

        assert held, "the interleaving never ran"
        assert is_dirty(conn, ROLLUPS) is True, (
            "the other writer's flag describes a write this run did not cover"
        )

        # The next run sees the flag and rebuilds the tier instead of trusting a
        # delta over its own scope.
        ingest_all(conn, [_aider_at(project)])
        assert is_dirty(conn, ROLLUPS) is False
        _assert_matches_rebuild(conn)

    @pytest.mark.parametrize("outcome", ["commit", "rollback", "reset-then-commit"])
    def test_legacy_commit_during_a_current_delta(self, tmp_path, project, outcome):
        from contextlib import closing

        db = tmp_path / "siftd.db"
        with closing(sq.create_database(db)) as conn:
            ingest_all(conn, [_aider_at(project)])
            cid = conn.execute("SELECT id FROM conversations").fetchone()[0]
            assert not is_dirty(conn, ROLLUPS)
            _append(project, _SESSION_TWO)
            ran = False

            def legacy_write(source, status):
                nonlocal ran
                if ran or status.startswith("skipped"):
                    return
                ran = True
                assert is_dirty(conn, ROLLUPS), "the current writer already has a pending delta"
                if outcome == "reset-then-commit":
                    # A current rebuild in another process can reset generations.
                    # The legacy write's bump can then match the live delta's
                    # expected count, but it is still not covered by that delta.
                    with closing(sq.open_database(db)) as rebuild:
                        rebuild_rollups(rebuild, commit=True)
                with closing(sqlite3.connect(db)) as legacy:
                    legacy.execute(
                        "INSERT INTO events (id, conversation_id, kind, timestamp)"
                        " VALUES ('legacy-prompt', ?, 'prompt', '2026-01-01')", (cid,),
                    )
                    if outcome == "rollback":
                        legacy.rollback()
                    else:
                        legacy.commit()

            ingest_all(conn, [_aider_at(project)], on_file=legacy_write)
            assert ran
            assert is_dirty(conn, ROLLUPS) == (outcome != "rollback")
            ingest_all(conn, [_aider_at(project)])  # no-op on disk
            assert not is_dirty(conn, ROLLUPS)
            _assert_matches_rebuild(conn)

    def test_an_untouched_scope_still_settles(self, tmp_path, project):
        """The common case keeps clearing: no other connection, clean at entry."""
        db = tmp_path / "siftd.db"
        conn = sq.create_database(db)
        ingest_all(conn, [_aider_at(project)])
        _append(project, _SESSION_TWO)
        ingest_all(conn, [_aider_at(project)])
        assert is_dirty(conn, ROLLUPS) is False
        _assert_matches_rebuild(conn)


class TestMergePath:
    def test_a_new_conversation_matches_a_rebuild(self, tmp_path, monkeypatch):
        target = _merge_source(tmp_path / "target.db", ["existing"])
        source = _merge_source(tmp_path / "source.db", ["incoming"])

        def unexpected_rebuild(*args, **kwargs):
            pytest.fail("a clean merge should use a conversation-scoped delta")

        with monkeypatch.context() as patch:
            patch.setattr("siftd.storage.usage_rollup.rebuild_rollups", unexpected_rebuild)
            stats = merge_database(target, source)

        assert stats["conversations"] == 1
        assert "_rollup_conversation_ids" not in stats, "the private key must not leak"
        conn = open_database(target)
        try:
            assert is_dirty(conn, ROLLUPS) is False
            _assert_matches_rebuild(conn)
        finally:
            conn.close()

    def test_a_grown_conversation_matches_a_rebuild(self, tmp_path):
        target = tmp_path / "target.db"
        make_db(target, conversations=[{"external_id": "existing"}])
        source = _merge_source(tmp_path / "source.db", ["existing"])
        conn = open_database(target)
        _assert_matches_rebuild(conn)
        conn.close()

        merge_database(target, source)  # same id, source rows added

        conn = open_database(target)
        try:
            assert is_dirty(conn, ROLLUPS) is False
            _assert_matches_rebuild(conn)
        finally:
            conn.close()

    def test_an_idempotent_repush_changes_nothing(self, tmp_path):
        target = tmp_path / "target.db"
        make_db(target, conversations=[{"external_id": "existing"}])
        source = _merge_source(tmp_path / "source.db", ["incoming"])
        merge_database(target, source)

        conn = open_database(target)
        before = _snapshot(conn)
        conn.close()
        merge_database(target, source)  # nothing new
        conn = open_database(target)
        try:
            assert _snapshot(conn) == before
            assert is_dirty(conn, ROLLUPS) is False
        finally:
            conn.close()

    def test_a_dirty_target_is_repaired_by_the_merge(self, tmp_path):
        """A merge cannot vouch for writes it did not make — it rebuilds instead."""
        target = tmp_path / "target.db"
        make_db(target, conversations=[{"external_id": "existing"}])
        conn = open_database(target)
        conn.execute("DELETE FROM conversation_stats")  # stale, and flagged
        mark_dirty(conn, ROLLUPS)
        conn.commit()
        conn.close()

        source = _merge_source(tmp_path / "source.db", ["incoming"])
        merge_database(target, source)

        conn = open_database(target)
        try:
            status = rollup_sync_status(conn)
            assert status.stats_rows == status.conversations
            assert is_dirty(conn, ROLLUPS) is False
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Recovery: the paths that can leave the tier behind
# ---------------------------------------------------------------------------


class TestRecovery:
    def test_an_interrupted_ingest_is_repaired_by_the_next_one(self, tmp_path, project, monkeypatch):
        """Committing content and maintaining the tier are separate transactions."""
        from siftd.ingestion import orchestration

        def _boom(conn, touched, scope):
            raise RuntimeError("killed before the tier was maintained")

        conn = sq.create_database(tmp_path / "siftd.db")
        monkeypatch.setattr(orchestration, "_maintain_rollups", _boom)
        with pytest.raises(RuntimeError, match="killed"):
            ingest_all(conn, [_aider_at(project)])

        # The conversation is committed; the tier is not, and nothing may claim it is.
        assert conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 1
        assert is_dirty(conn, ROLLUPS) is True
        assert conn.execute("SELECT COUNT(*) FROM conversation_stats").fetchone()[0] == 0

        monkeypatch.undo()
        ingest_all(conn, [_aider_at(project)])  # the file is unchanged

        assert is_dirty(conn, ROLLUPS) is False
        assert conn.execute("SELECT COUNT(*) FROM conversation_stats").fetchone()[0] == 1
        _assert_matches_rebuild(conn)

    def test_storing_outside_ingest_leaves_the_flag_dirty(self, tmp_path):
        """Any writer that does not maintain the tier must say so."""
        conn = sq.create_database(tmp_path / "siftd.db")
        assert is_dirty(conn, ROLLUPS) is True  # absence
        rebuild_rollups(conn)
        assert is_dirty(conn, ROLLUPS) is False

        sq.store_conversation(conn, make_conversation("side-door"), commit=True)

        assert is_dirty(conn, ROLLUPS) is True
        rebuild_rollups(conn)
        assert is_dirty(conn, ROLLUPS) is False

    def _doctor(self, tmp_path, mutate, *, clean=True):
        """Findings for a database ``mutate`` damaged, behind a clean flag by default."""
        from siftd.doctor.checks import DerivedRollupsCheck
        from siftd.doctor.contract import CheckContext

        db = tmp_path / "siftd.db"
        make_db(db, conversations=[{"external_id": "a"}, {"external_id": "b"}])
        conn = open_database(db)
        mutate(conn)
        if clean:
            mark_clean(conn, ROLLUPS)  # the flag cannot see a hand-rolled edit
        conn.commit()
        conn.close()

        for name in ("adapters", "formatters", "queries"):
            (tmp_path / name).mkdir(exist_ok=True)
        ctx = CheckContext(
            db_path=db,
            embed_db_path=tmp_path / "embeddings.db",
            adapters_dir=tmp_path / "adapters",
            formatters_dir=tmp_path / "formatters",
            queries_dir=tmp_path / "queries",
        )
        try:
            return DerivedRollupsCheck().run(ctx)
        finally:
            ctx.close()

    def test_dropped_tables_behind_a_clean_flag_are_a_doctor_error(self, tmp_path):
        findings = self._doctor(
            tmp_path,
            lambda conn: (conn.execute("DROP TABLE conversation_stats"),
                          conn.execute("DROP TABLE usage_by_conv_model")),
        )
        assert [f.severity for f in findings] == ["error", "error"]
        assert {f.fix_command for f in findings} == {"siftd ingest --rebuild-rollups"}
        assert all("does not exist" in f.message for f in findings), [f.message for f in findings]

    def test_emptied_tables_behind_a_clean_flag_are_a_doctor_error(self, tmp_path):
        """The tables exist but describe nothing: a count mismatch, not an absence."""
        findings = self._doctor(
            tmp_path,
            lambda conn: (conn.execute("DELETE FROM conversation_stats"),
                          conn.execute("DELETE FROM usage_by_conv_model")),
        )
        assert [f.severity for f in findings] == ["error", "error"]
        assert all("disagree" in f.message or "accounts for" in f.message for f in findings)
        assert "have no conversation_stats row" in findings[0].message

    def test_a_dirty_flag_with_no_damage_is_info_only(self, tmp_path):
        findings = self._doctor(tmp_path, lambda conn: mark_dirty(conn, ROLLUPS), clean=False)
        assert [f.severity for f in findings] == ["info"]
        assert "flagged for maintenance" in findings[0].message

    def test_the_rebuild_command_repairs_a_truncated_tier(self, tmp_path):
        db = tmp_path / "siftd.db"
        make_db(db, conversations=[{"external_id": "a"}, {"external_id": "b"}])
        conn = open_database(db)
        conn.execute("DROP TABLE conversation_stats")
        conn.execute("DROP TABLE usage_by_conv_model")
        mark_clean(conn, ROLLUPS)
        conn.commit()
        conn.close()

        run_rebuild_rollups(db_path=db)

        conn = open_database(db)
        try:
            status = rollup_sync_status(conn)
            assert status.stats_rows == status.conversations
            assert status.rollup_rows == status.responses
            assert is_dirty(conn, ROLLUPS) is False
        finally:
            conn.close()

    def test_a_plain_ingest_does_not_repair_a_clean_flagged_tier(self, tmp_path, project):
        """Documented division of labour: the flag decides, `doctor` catches what it cannot."""
        conn = sq.create_database(tmp_path / "siftd.db")
        ingest_all(conn, [_aider_at(project)])
        conn.execute("DELETE FROM conversation_stats")
        mark_clean(conn, ROLLUPS)
        conn.commit()

        ingest_all(conn, [_aider_at(project)])

        assert conn.execute("SELECT COUNT(*) FROM conversation_stats").fetchone()[0] == 0
        assert rollup_sync_status(conn).stats_rows == 0


# ---------------------------------------------------------------------------
# Query plans: the delta must stay proportional to its scope
# ---------------------------------------------------------------------------


def _plan(conn: sqlite3.Connection, sql: str) -> list[str]:
    return [row[-1] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}")]


def _scoped_statements(conn: sqlite3.Connection, conversation_ids: list[str]) -> list[str]:
    """The statements one scoped refresh runs against the rollup tables."""
    captured: list[str] = []
    conn.set_trace_callback(captured.append)
    try:
        refresh_rollups(conn, conversation_ids)
    finally:
        conn.set_trace_callback(None)
    return [
        sql for sql in captured
        if ("usage_by_conv_model" in sql or "conversation_model_usage" in sql
            or "conversation_stats" in sql)
        and not sql.lstrip().upper().startswith(("CREATE INDEX", "CREATE TABLE"))
    ]


class TestScopedPlans:
    """Every corpus-sized table must be reached by index from the scope, not scanned.

    This is the invariant that makes a delta a delta: the statements run the same
    plan on a 4-conversation database and on a 4-million-conversation one, because
    every access starts from the scope table or a conversation id. `LIST SUBQUERY`
    with a `target_kind` prefix on `attributes` is the corpus-wide form that used to
    appear here (52 ms for a ONE-conversation refresh on the real anchor), so the
    assertion is on the *index constraints*, not merely on the word SEARCH.
    """

    #: Base tables whose whole contents must never be read by a scoped refresh.
    _TABLES = (
        "events",
        "attributes",
        "conversation_model_usage",
        "usage_by_conv_model",
        "conversation_stats",
        "conversations",
    )

    @pytest.fixture
    def big(self, tmp_path):
        """A corpus with session billing, so the override path is exercised too."""
        db = tmp_path / "big.db"
        make_db(
            db,
            conversations=[{"external_id": f"c{i}"} for i in range(40)],
            model_name="claude-a",
        )
        conn = open_database(db)
        model = conn.execute("SELECT id FROM models LIMIT 1").fetchone()[0]
        conn.execute(
            "INSERT INTO conversation_model_usage VALUES"
            " ((SELECT id FROM conversations ORDER BY id LIMIT 1), ?, 10, 5, 0, 0)",
            (model,),
        )
        rebuild_rollups(conn)
        conn.commit()
        yield conn
        conn.close()

    def _plans(self, big, ids: list[str]) -> list[tuple[str, list[str]]]:
        statements = _scoped_statements(big, ids)
        assert statements, "the refresh ran no rollup statements"
        # `EXPLAIN QUERY PLAN` needs the scope table the captured SQL refers to.
        big.execute(f"CREATE TEMP TABLE IF NOT EXISTS {SCOPE_TABLE} (id TEXT PRIMARY KEY)")
        big.executemany(f"INSERT OR IGNORE INTO {SCOPE_TABLE} VALUES (?)", [(i,) for i in ids])
        try:
            return [(sql, _plan(big, sql)) for sql in statements]
        finally:
            big.execute(f"DROP TABLE IF EXISTS {SCOPE_TABLE}")

    def test_no_base_table_is_scanned(self, big):
        ordered = _ids(big)
        billed, target = ordered[0], ordered[-1]
        for sql, lines in self._plans(big, [billed, target]):
            for line in lines:
                for table in self._TABLES:
                    assert not line.startswith(f"SCAN {table}"), (
                        f"{line} in the plan for:\n{sql}\n" + "\n".join(lines)
                    )

    def test_every_attribute_read_is_scoped_to_the_target(self, big):
        ordered = _ids(big)
        billed, target = ordered[0], ordered[-1]
        for sql, lines in self._plans(big, [billed, target]):
            for line in lines:
                if "attributes" not in line:
                    continue
                assert line.startswith("SEARCH "), f"{line} in the plan for:\n{sql}"
                assert "target_id=" in line, (
                    "attributes is reached by key prefix only — a corpus-wide read:\n"
                    f"{line}\n" + "\n".join(lines)
                )
                assert "LIST SUBQUERY" not in line

    def test_a_refresh_of_unbilled_conversations_skips_the_override(self, big):
        """Session billing elsewhere in the corpus must not reach a scoped refresh.

        The override runs ``model_usage_sql``, whose ``facts`` CTE is the expensive
        read; its absence from the captured statements is what says the scoped
        existence probe did its job.
        """
        target = _ids(big)[-1]  # not the session-billed conversation
        statements = _scoped_statements(big, [target])
        assert not [sql for sql in statements if "WITH facts" in sql]

    def test_the_scope_reaches_events_through_the_conversation_index(self, big):
        target = _ids(big)[-1]
        events = [s for s in _scoped_statements(big, [target]) if "FROM events" in s]
        assert events
        big.execute(f"CREATE TEMP TABLE IF NOT EXISTS {SCOPE_TABLE} (id TEXT PRIMARY KEY)")
        big.executemany(f"INSERT OR IGNORE INTO {SCOPE_TABLE} VALUES (?)", [(target,)])
        try:
            lines = [line for sql in events for line in _plan(big, sql)]
        finally:
            big.execute(f"DROP TABLE IF EXISTS {SCOPE_TABLE}")
        assert any("idx_events_conversation" in line for line in lines), lines


