"""The statistics sweep reads the derived tier; these pin what that must not change.

S7 moved the sweep's corpus-sized statements onto the derived tier that ingest
already maintains (``conversation_stats`` for the kind counts, ``tool_usage_by_conv``
for the tool fan-out, ``usage_by_conv_model`` for the scoped model list). Numbers
per statement are in `docs/dev/perf-campaign-state.md` under S7.

Three things must stay true, and none of them is "it got faster":

* **The answer is identical.** The derived reads are compared against the raw
  queries they replace, unscoped and per owner, on a database built by the real
  writer. ``fetch_top_tools``' event-table query survives as
  ``_fetch_top_tools_raw`` precisely to be this oracle.
* **A database that predates the tier still answers.** A read-only open of an
  older file has no ``tool_usage_by_conv``, and a database written before the
  count column existed has rows that read 0: the first falls back to the raw
  query, the second rebuilds the tier rather than serving zeros.
* **Nothing scans a corpus table.** The sweep's statements are planned and the
  count is pinned, the way the push path is (``tests/_plans.py``).
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from _plans import _main_scans
from conftest import make_db

from siftd.api.stats import get_stats
from siftd.storage.derived_state import ROLLUPS, mark_dirty
from siftd.storage.queries import (
    _fetch_top_tools_raw,
    fetch_model_names,
    fetch_table_count,
    fetch_top_tools,
)
from siftd.storage.sql_helpers import owner_predicate
from siftd.storage.sqlite import open_database
from siftd.storage.tool_usage import ensure_tool_usage_table
from siftd.storage.usage_rollup import rebuild_rollups, refresh_rollups

KINDS = {"prompts": "prompt", "responses": "response", "tool_calls": "tool_call"}

#: What the sweep may scan, stated rather than implied. These are the derived tier
#: and the conversation table — one row per conversation (21k on the production
#: database) or one per (conversation, tool) — which is exactly the grain the sweep
#: moved to: aggregating over them *is* the intended cost, and 21k rows is three
#: orders of magnitude below the 1.8M event rows the sweep used to walk. The event
#: tables stay forbidden: `_plans._main_scans` still rejects any scan of `events`,
#: `event_content`, `event_response`, `event_tool_call`, `attributes`,
#: `tag_assignments`, `content_blobs`, `conversation_links` or
#: `conversation_model_usage`.
_SWEEP_EXEMPT = frozenset({
    "conversation_stats",
    "usage_by_conv_model",
    "tool_usage_by_conv",
    "conversations",
})


@pytest.fixture
def corpus(tmp_path):
    """Ownership + tool calls, built by the real writer path, tier maintained."""
    db = make_db(
        tmp_path / "corpus.db",
        conversations=[
            {"external_id": f"c{i}", "prompt_text": f"p{i}", "response_text": f"r{i}",
             "tool_name": "bash"}
            for i in range(4)
        ]
        + [
            {"external_id": "edits", "prompt_text": "p", "response_text": "r",
             "tool_name": "edit", "tags": ["t"]},
        ],
    )
    conn = open_database(db)
    try:
        rebuild_rollups(conn)
        ids = [r[0] for r in conn.execute("SELECT id FROM conversations ORDER BY id")]
        conn.executemany(
            "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at)"
            " VALUES (?, ?, '2026-01-01T00:00:00Z')",
            [(i, "bench") for i in ids[:3]] + [(ids[3], "someone-else")],
        )
        conn.commit()
    finally:
        conn.close()
    return db


def _raw_kind_count(conn, kind: str, owner: str | None = None) -> int:
    if owner:
        return conn.execute(
            f"SELECT COUNT(*) FROM events e WHERE e.kind = ? AND {owner_predicate('e.conversation_id')}",
            (kind, owner),
        ).fetchone()[0]
    return conn.execute("SELECT COUNT(*) FROM events WHERE kind = ?", (kind,)).fetchone()[0]


class TestDerivedCountsAgreeWithTheRawRows:
    @pytest.mark.parametrize("owner", [None, "bench"])
    def test_dirty_tier_falls_back_to_raw_statistics(self, corpus, owner):
        expected = get_stats(db_path=corpus, owner=owner)
        with closing(open_database(corpus)) as conn:
            conn.execute("DELETE FROM conversation_stats")
            conn.execute("DELETE FROM tool_usage_by_conv")
            conn.execute("DELETE FROM usage_by_conv_model")
            mark_dirty(conn, ROLLUPS)
            conn.commit()

        actual = get_stats(db_path=corpus, owner=owner)
        assert actual.counts == expected.counts
        assert actual.top_tools == expected.top_tools
        assert actual.models == expected.models
        assert actual.token_coverage == expected.token_coverage

    @pytest.mark.parametrize("owner", [None, "bench", "someone-else", "nobody"])
    def test_kind_counts(self, corpus, owner):
        conn = open_database(corpus, read_only=True)
        try:
            for table, kind in KINDS.items():
                assert fetch_table_count(conn, table, owner=owner) == _raw_kind_count(conn, kind, owner), (
                    f"{table} scoped to {owner!r} disagrees with the event table"
                )
        finally:
            conn.close()

    @pytest.mark.parametrize("owner", [None, "bench"])
    def test_top_tools(self, corpus, owner):
        conn = open_database(corpus, read_only=True)
        try:
            derived = [tuple(r) for r in fetch_top_tools(conn, owner=owner)]
            raw = [tuple(r) for r in _fetch_top_tools_raw(conn, owner=owner)]
            assert derived == raw
            assert derived, "the fixture should have tool calls"
        finally:
            conn.close()

    def test_scoped_model_ids_match_the_selected_response_models(self, corpus):
        """The rollup is the ledger's grain; without billing overrides it is the same set."""
        conn = open_database(corpus, read_only=True)
        try:
            from_rollup = {
                row[0]
                for row in conn.execute("""
                    SELECT DISTINCT model_id FROM usage_by_conv_model
                    WHERE model_id IS NOT NULL
                      AND conversation_id IN (SELECT conversation_id FROM conversation_owners
                                              WHERE user_id = 'bench')
                """)
            }
            from_events = {
                row[0]
                for row in conn.execute("""
                    SELECT DISTINCT er.model_id FROM events e
                    JOIN event_response er ON er.event_id = e.id
                    WHERE e.kind = 'response' AND er.model_id IS NOT NULL
                      AND e.conversation_id IN (SELECT conversation_id FROM conversation_owners
                                                WHERE user_id = 'bench')
                """)
            }
            assert from_rollup == from_events
            assert fetch_model_names(conn, owner="bench")
        finally:
            conn.close()


class TestAnOlderDatabaseStillAnswers:
    def test_no_tool_table_falls_back_to_the_event_tables(self, corpus):
        conn = sqlite3.connect(corpus)
        try:
            conn.execute("DROP TABLE tool_usage_by_conv")
            conn.commit()
        finally:
            conn.close()
        conn = open_database(corpus, read_only=True)
        try:
            assert [tuple(r) for r in fetch_top_tools(conn)] == [
                tuple(r) for r in _fetch_top_tools_raw(conn)
            ]
        finally:
            conn.close()

    def test_a_missing_count_column_rebuilds_instead_of_serving_zeros(self, tmp_path):
        """A pre-S7 database: the column is absent, so every row would read 0."""
        db = make_db(tmp_path / "old.db", conversations=[
            {"external_id": "c1", "prompt_text": "p", "response_text": "r", "tool_name": "bash"},
        ])
        conn = sqlite3.connect(db)
        try:
            conn.execute("ALTER TABLE conversation_stats DROP COLUMN tool_call_count")
            conn.execute("DROP TABLE tool_usage_by_conv")
            conn.commit()
        finally:
            conn.close()

        # A delta that finds the tier mid-migration derives the whole tier once,
        # because the scope it was given cannot repair the rows it did not touch.
        conn = open_database(db)
        try:
            conv_id = conn.execute("SELECT id FROM conversations").fetchone()[0]
            refresh_rollups(conn, [conv_id])
            conn.commit()
            assert fetch_table_count(conn, "tool_calls") > 0
            assert fetch_top_tools(conn)
        finally:
            conn.close()


class TestDoctorNoticesAStaleToolTier:
    def test_rollup_sync_status_reports_the_tool_counts(self, corpus):
        from siftd.storage.usage_rollup import rollup_sync_status

        conn = open_database(corpus, read_only=True)
        try:
            status = rollup_sync_status(conn)
            raw = _raw_kind_count(conn, "tool_call")
            assert status.tool_calls == raw
            assert status.tool_uses == raw
            assert status.stats_tool_calls == raw
        finally:
            conn.close()

    def test_a_raw_write_shows_up_as_a_mismatch(self, corpus):
        """The tripwire: rows changed behind the tier's back."""
        from siftd.storage.sqlite import get_or_create_tool, insert_event, insert_event_tool_call
        from siftd.storage.usage_rollup import rollup_sync_status

        conn = open_database(corpus)
        try:
            conv_id = conn.execute("SELECT id FROM conversations LIMIT 1").fetchone()[0]
            tool_id = get_or_create_tool(conn, "bash")
            event_id = "01ZZZZZZZZZZZZZZZZZZZZZZZZ"
            insert_event(conn, event_id, "tool_call", conv_id, "2026-01-01T00:00:00Z")
            insert_event_tool_call(conn, event_id, tool_id=tool_id)
            conn.commit()
            status = rollup_sync_status(conn)
            assert status.tool_calls == status.tool_uses + 1
            assert status.stats_tool_calls == status.tool_calls - 1
        finally:
            conn.close()


class TestTheTierIsBuiltLikeTheRestOfTheTier:
    def test_an_empty_database_creates_the_table(self, tmp_path):
        db = tmp_path / "fresh.db"
        conn = open_database(db)
        try:
            assert conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='tool_usage_by_conv'"
            ).fetchone() is not None
            assert ensure_tool_usage_table(conn) is None
        finally:
            conn.close()

    def test_a_replaced_conversation_does_not_leave_its_tool_rows(self, corpus):
        """Deleting a conversation takes its derived rows with it (FK cascade)."""
        conn = open_database(corpus)
        try:
            conv_id = conn.execute("SELECT id FROM conversations ORDER BY id LIMIT 1").fetchone()[0]
            before = conn.execute(
                "SELECT COUNT(*) FROM tool_usage_by_conv WHERE conversation_id = ?", (conv_id,)
            ).fetchone()[0]
            assert before > 0
            conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
            conn.commit()
            after = conn.execute(
                "SELECT COUNT(*) FROM tool_usage_by_conv WHERE conversation_id = ?", (conv_id,)
            ).fetchone()[0]
            assert after == 0
        finally:
            conn.close()


class TestTheSweep:
    """Statement count and plans, unscoped and per owner."""

    @staticmethod
    def _sweep_plans(db, owner):
        statements: list[str] = []
        real_connect = sqlite3.connect
        calls: list[sqlite3.Connection] = []

        def connect(*args, **kw):  # type: ignore[no-untyped-def]
            conn = real_connect(*args, **kw)
            conn.set_trace_callback(statements.append)
            calls.append(conn)
            return conn

        sqlite3.connect = connect  # type: ignore[assignment]
        try:
            get_stats(db_path=db, owner=owner)
        finally:
            sqlite3.connect = real_connect  # type: ignore[assignment]
            for conn in calls:
                conn.close()
        plans: list[tuple[str, list[str]]] = []
        seen: set[str] = set()
        probe = sqlite3.connect(str(db))
        try:
            for sql in statements:
                text = " ".join(sql.split())
                if text in seen:
                    continue
                seen.add(text)
                if sql.lstrip().upper().startswith(
                    ("BEGIN", "COMMIT", "PRAGMA", "CREATE", "DROP", "ATTACH", "DETACH")
                ) or sql.lstrip().startswith("--"):
                    continue
                plans.append((sql, [row[-1] for row in probe.execute(f"EXPLAIN QUERY PLAN {sql}")]))
        finally:
            probe.close()
        return statements, plans

    @pytest.mark.parametrize("owner", [None, "bench"])
    def test_no_statement_scans_a_corpus_table(self, corpus, owner):
        _statements, plans = self._sweep_plans(corpus, owner)
        assert plans, "the sweep ran no plannable statements"
        bad: list[str] = []
        for sql, lines in plans:
            bad.extend(_main_scans(sql, lines, exempt=_SWEEP_EXEMPT))
        assert not bad, "corpus-sized scans in the statistics sweep:\n" + "\n".join(bad)

    def test_the_statement_count_is_pinned(self, corpus):
        """The rollup dirty check runs in one statement before the sweep reads."""
        _statements, unscoped = self._sweep_plans(corpus, None)
        _scoped_statements, scoped = self._sweep_plans(corpus, "bench")
        assert len(unscoped) == 21
        assert len(scoped) == 24
