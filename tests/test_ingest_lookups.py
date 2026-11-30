"""The per-run lookup memo: what it saves, and what a rollback does to it.

Ingest resolved the same handful of rows once per event: a 100-transcript run issued
300 `SELECT id FROM models`, 300 `SELECT id FROM tags`, 201 harness lookups and 224
model-or-provider joins, ~800 statements that a dict answers. The memo is only valid
while the transaction that created those rows is alive, so the first test here is the
*problem*: a cached id outliving its row writes a dangling reference, and deferred
foreign keys only mention it at COMMIT (and only where the declaration covers it).
`_Run.invalidate_lookups` is the answer, and the second test pins the saving.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from conftest import make_db
from siftd.ingestion.orchestration import _Run, _invalidate_lookups
from siftd.storage.sqlite import get_or_create_model, open_database, store_conversation
from siftd.storage.tags import get_or_create_tag


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "lookups.db"
    make_db(path, conversations=[{"external_id": "c1", "prompt_text": "hi", "response_text": "yo"}])
    return path


class TestARolledBackIdIsNotReused:
    def test_the_problem_a_cache_outliving_its_row(self, db):
        """Without invalidation, the memo hands back an id whose row is gone."""
        conn = open_database(db)
        try:
            cache: dict[tuple[str, str], str] = {}
            conn.execute("SAVEPOINT probe")
            minted = get_or_create_model(conn, "rollback-model", _cache=cache)
            assert cache[("models", "rollback-model")] == minted
            conn.execute("ROLLBACK TO probe")
            conn.execute("RELEASE probe")
            # The row is gone; the memo is not.
            assert conn.execute(
                "SELECT COUNT(*) FROM models WHERE id = ?", (minted,)
            ).fetchone()[0] == 0
            reused = get_or_create_model(conn, "rollback-model", _cache=cache)
            assert reused == minted, "the memo still answers"
            assert conn.execute(
                "SELECT COUNT(*) FROM models WHERE id = ?", (reused,)
            ).fetchone()[0] == 0, "so it names a row that does not exist"
            with pytest.raises(sqlite3.IntegrityError):
                # A write that trusts the memo is only caught at commit.
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO conversation_model_usage (conversation_id, model_id)"
                    " SELECT id, ? FROM conversations LIMIT 1", (reused,)
                )
                conn.execute("COMMIT")
        finally:
            conn.rollback()
            conn.close()

    def test_invalidating_the_memo_makes_the_next_lookup_correct(self, db):
        conn = open_database(db)
        try:
            run = _Run(stats=None, filter_binary=True, reparse=False, force=False, rollups=None)  # type: ignore[arg-type]
            conn.execute("SAVEPOINT probe")
            minted = get_or_create_model(conn, "gone-model", _cache=run.lookups)
            conn.execute("ROLLBACK TO probe")
            conn.execute("RELEASE probe")
            _invalidate_lookups(run)
            fresh = get_or_create_model(conn, "gone-model", _cache=run.lookups)
            assert fresh != minted, "a re-created row must get a new id, not the dead one"
            assert conn.execute(
                "SELECT COUNT(*) FROM models WHERE id = ?", (fresh,)
            ).fetchone()[0] == 1
        finally:
            conn.rollback()
            conn.close()


class TestTheMemoSavesStatements:
    def test_a_reparse_does_not_relook_up_the_rows_it_already_knows(self, tmp_path):
        """The pin: one lookup per distinct row per run, not one per event."""
        from siftd.api.ingest import run_ingest

        corpus = Path(__file__).parent / "fixtures" / "v014" / "corpus"
        db = tmp_path / "memo.db"
        run_ingest(db_path=db, adapter_names=["claude_code"],
                   scan_paths=[str(corpus)], no_fetch=True)

        statements: list[str] = []
        real_connect = sqlite3.connect

        def connect(*args, **kwargs):
            conn = real_connect(*args, **kwargs)
            conn.set_trace_callback(statements.append)
            return conn

        sqlite3.connect = connect  # type: ignore[assignment]
        try:
            run_ingest(db_path=db, adapter_names=["claude_code"],
                       scan_paths=[str(corpus)], no_fetch=True, reparse=True)
        finally:
            sqlite3.connect = real_connect  # type: ignore[assignment]

        model_lookups = [s for s in statements if "SELECT id FROM models WHERE raw_name" in s]
        tag_lookups = [s for s in statements if "SELECT id FROM tags" in s or "FROM tags" in s]
        harness_lookups = [s for s in statements if "FROM harnesses WHERE name" in s]
        # The fixture corpus has one model per transcript family and one shell tag;
        # per-event resolution would be a multiple of the event count. Harness
        # resolution is still per source in the plan/lookup helpers, not per event —
        # that residue is measured and noted in the state doc, not claimed away.
        assert len(model_lookups) <= 3, model_lookups
        assert len(harness_lookups) <= 6, harness_lookups
        assert len(tag_lookups) <= 4, tag_lookups


class TestTagsMemo:
    def test_tag_ids_are_memoized(self, db):
        conn = open_database(db)
        try:
            cache: dict[tuple[str, str], str] = {}
            first = get_or_create_tag(conn, "shell:read", _cache=cache)
            statements: list[str] = []
            conn.set_trace_callback(statements.append)
            second = get_or_create_tag(conn, "shell:read", _cache=cache)
            conn.set_trace_callback(None)
            assert first == second
            assert not any("FROM tags" in s for s in statements), statements
        finally:
            conn.rollback()
            conn.close()
