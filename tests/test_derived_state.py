"""The FTS tripwire: a write sets it, a covering indexer clears it, nobody forgets.

The subject is ``storage/derived_state.py`` plus the two functions that read and
write its flag in ``storage/fts.py``. What these tests defend, in order of how
much they cost when broken:

1. **Every writer sets it** — including paths that never touch ingest. A direct
   ``INSERT``/``UPDATE``/``DELETE`` on ``event_content`` (the out-of-band
   ``sqlite3`` case) and a cascade delete both mark the flag; only then does the
   flag mean what it says.
2. **Only a covering writer clears it** — a partial indexer that inherited a
   dirty flag leaves it set. Otherwise the next ingest would silently clear a
   drift it never indexed, which is the exact failure mode the tripwire exists
   to prevent. A full rebuild is the other covering write, and it clears.
3. **Absence is dirty** — a database that predates the table (or whose trigger
   was dropped) must never answer "clean"; it falls back to the exact anti-join.
4. **The fast path is real** — a clean flag answers the search-path question
   without the two Θ(event_content) anti-joins.

The last test pins the one thing the tripwire structurally cannot see: FTS5
virtual tables carry no triggers, so a raw ``DELETE FROM content_fts`` leaves
the flag clean. Doctor counts drift without trusting the flag, and that is the
check that catches it.
"""

import pytest

from siftd.domain.models import ContentBlock, Conversation, Harness, Prompt, Response, Usage
from siftd.storage.derived_state import (
    FTS,
    TRIGGER_NAMES,
    dirty_scope,
    ensure_derived_state,
    is_dirty,
    mark_clean,
    mark_dirty,
)
from siftd.storage.fts import (
    count_fts_drift,
    fts_flag_and_drift,
    get_fts_sync_status,
    rebuild_fts_index,
)
from siftd.storage.sqlite import (
    delete_conversations,
    get_or_create_harness,
    get_or_create_workspace,
    insert_conversation,
    insert_prompt,
    insert_prompt_content,
    open_database,
    store_conversation,
)


@pytest.fixture
def db(tmp_path):
    conn = open_database(tmp_path / "derived.db")
    yield conn
    conn.close()


def _conv(external_id="conv-1", text="Write a Python function"):
    """A minimal Conversation for the direct ``store_conversation`` path."""
    return Conversation(
        external_id=external_id,
        workspace_path="/test/project",
        started_at="2024-01-01T10:00:00Z",
        ended_at="2024-01-01T11:00:00Z",
        harness=Harness(name="test_harness", source="test", log_format="jsonl"),
        prompts=[Prompt(
            external_id=f"p-{external_id}",
            timestamp="2024-01-01T10:00:00Z",
            content=[ContentBlock(block_type="text", content={"text": text})],
            responses=[Response(
                external_id=f"r-{external_id}",
                timestamp="2024-01-01T10:00:01Z",
                model="claude-3-opus-20240229",
                usage=Usage(input_tokens=10, output_tokens=20),
                content=[ContentBlock(block_type="text", content={"text": "Here is one"})],
            )],
        )],
    )


def _scaffold(conn):
    """One conversation with one prompt block, written without the indexer."""
    harness_id = get_or_create_harness(conn, "test", source="test")
    workspace_id = get_or_create_workspace(conn, "/test", "2024-01-01T10:00:00Z")
    conv_id = insert_conversation(conn, "c1", harness_id, workspace_id, "2024-01-01T10:00:00Z")
    prompt_id = insert_prompt(conn, conv_id, "p1", "2024-01-01T10:00:00Z")
    insert_prompt_content(conn, prompt_id, 0, "text", '{"text": "hello world"}')
    return conv_id


def _content_ids(conn):
    return [row[0] for row in conn.execute("SELECT id FROM event_content ORDER BY id")]


# ---------------------------------------------------------------------------
# The table and its triggers
# ---------------------------------------------------------------------------


class TestEnsure:
    def test_creates_table_and_triggers(self, db):
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name = 'derived_state'").fetchone()
        installed = {
            row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
        }
        assert set(TRIGGER_NAMES) <= installed

    def test_is_idempotent_and_does_not_redirty(self, db):
        assert is_dirty(db, FTS) is False
        ensure_derived_state(db)
        ensure_derived_state(db)
        assert is_dirty(db, FTS) is False

    def test_recreates_a_dropped_trigger_and_asks_for_verification(self, db, tmp_path):
        """A dropped trigger is silent until a write-open notices and re-arms it.

        The return value is the contract: the open that recreates the trigger also
        re-derives the flag, because rows written while the trigger was gone went
        unrecorded. Here that content really is missing from the index, so the
        reconciled flag is dirty — the drift the trigger would have recorded.
        """
        path = tmp_path / "derived.db"
        store_conversation(db, _conv(), commit=True)
        db.execute(f"DROP TRIGGER {TRIGGER_NAMES[0]}")
        harness_id = get_or_create_harness(db, "test", source="test")
        workspace_id = get_or_create_workspace(db, "/test", "2024-01-01T10:00:00Z")
        conv_id = insert_conversation(db, "hidden", harness_id, workspace_id, "2024-01-02T00:00:00Z")
        prompt_id = insert_prompt(db, conv_id, "hidden-p", "2024-01-02T00:00:00Z")
        insert_prompt_content(db, prompt_id, 0, "text", '{"text": "unrecorded write"}')
        db.commit()
        assert is_dirty(db, FTS) is False, "the trigger that would have said otherwise is gone"
        db.close()

        conn = open_database(path)
        try:
            installed = {
                row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
            }
            assert set(TRIGGER_NAMES) <= installed, "the open must re-arm the tripwire"
            assert is_dirty(conn, FTS) is True
            assert count_fts_drift(conn)["missing_count"] > 0
        finally:
            conn.close()

    def test_missing_flag_row_is_rederived_on_open(self, db, tmp_path):
        """A deleted flag row is treated like an install: the open re-derives it."""
        path = tmp_path / "derived.db"
        store_conversation(db, _conv(), commit=True)
        db.execute("DELETE FROM derived_state")
        db.commit()
        assert is_dirty(db, FTS) is True
        db.close()

        conn = open_database(path)
        try:
            assert is_dirty(conn, FTS) is False
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Writes that never go through ingest or a store function
# ---------------------------------------------------------------------------


class TestOutsiderWrites:
    def test_direct_insert_marks_dirty(self, db):
        _scaffold(db)
        assert is_dirty(db, FTS) is True

    def test_direct_update_of_indexed_columns_marks_dirty(self, db):
        _scaffold(db)
        mark_clean(db, FTS)
        content_id = _content_ids(db)[0]
        db.execute(
            "UPDATE event_content SET content = ? WHERE id = ?",
            ('{"text": "rewritten"}', content_id),
        )
        assert is_dirty(db, FTS) is True

    def test_update_of_block_index_marks_dirty(self, db):
        _scaffold(db)
        mark_clean(db, FTS)
        content_id = _content_ids(db)[0]
        db.execute("UPDATE event_content SET block_index = 7 WHERE id = ?", (content_id,))
        assert is_dirty(db, FTS) is True

    def test_update_outside_the_indexed_columns_does_not(self, db):
        """The UPDATE trigger names its columns; a column the index cannot see
        changing is not drift, and flagging it would make every metadata edit
        look like a stale index."""
        _scaffold(db)
        mark_clean(db, FTS)
        content_id = _content_ids(db)[0]
        db.execute("UPDATE event_content SET block_type = 'text' WHERE id = ?", (content_id,))
        assert is_dirty(db, FTS) is False

    def test_direct_delete_marks_dirty(self, db):
        """A raw delete of a content row leaves its index row orphaned."""
        _scaffold(db)
        rebuild_fts_index(db)  # full: clears the flag
        assert is_dirty(db, FTS) is False
        db.execute("DELETE FROM event_content WHERE id = ?", (_content_ids(db)[0],))
        assert is_dirty(db, FTS) is True
        assert count_fts_drift(db)["orphaned_count"] == 1

    def test_cascade_delete_of_a_conversation_marks_dirty(self, db):
        """The trigger fires for rows removed by ON DELETE CASCADE, which a
        caller-side ``mark_dirty`` could never see."""
        conv_id = _scaffold(db)
        rebuild_fts_index(db)
        assert is_dirty(db, FTS) is False
        db.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
        assert is_dirty(db, FTS) is True
        assert count_fts_drift(db)["orphaned_count"] == 1


# ---------------------------------------------------------------------------
# Clearing is a claim about coverage
# ---------------------------------------------------------------------------


class TestClearing:
    def test_store_conversation_indexes_and_clears(self, db):
        store_conversation(db, _conv(), commit=True)
        assert is_dirty(db, FTS) is False
        assert count_fts_drift(db)["missing_count"] == 0

    def test_full_rebuild_clears(self, db):
        _scaffold(db)
        assert is_dirty(db, FTS) is True
        rebuild_fts_index(db)
        assert is_dirty(db, FTS) is False

    def test_scoped_rebuild_does_not_clear(self, db):
        """A scoped rebuild covers the conversations it names and nothing else."""
        _scaffold(db)
        rebuild_fts_index(db, conversation_ids=[])
        assert is_dirty(db, FTS) is True

    def test_partial_indexer_leaves_an_inherited_dirty_flag_alone(self, db):
        """The invariant: a store that found the flag already dirty must not clear it.

        An out-of-band insert is committed unindexed, so the flag is dirty. A
        later ``store_conversation`` indexes its own conversation and would clear
        the flag if it claimed coverage unconditionally — silently hiding the
        first row's absence from every subsequent search. It must stay dirty.
        """
        _scaffold(db)  # out-of-band content, never indexed
        db.commit()
        assert is_dirty(db, FTS) is True

        store_conversation(db, _conv(external_id="conv-2"), commit=True)

        assert is_dirty(db, FTS) is True
        assert count_fts_drift(db)["missing_count"] > 0

    def test_dirty_scope_settles_only_on_a_clean_entry(self, db):
        store_conversation(db, _conv(), commit=True)

        clean = dirty_scope(db, FTS)
        assert clean.was_dirty is False and clean.settle(db) is True

        _scaffold(db)  # sets the flag
        dirty = dirty_scope(db, FTS)
        assert dirty.was_dirty is True and dirty.settle(db) is False
        assert is_dirty(db, FTS) is True

    def test_delete_conversations_maintains_both_sides_and_clears(self, db):
        """It deletes the content *and* the index rows, so nothing is stale.

        This is the one delete path that may clear: a cascade delete from raw
        SQL (above) cannot, because it leaves the index rows behind.
        """
        conv_id = store_conversation(db, _conv(), commit=True)
        assert is_dirty(db, FTS) is False
        delete_conversations(db, [conv_id])
        db.commit()
        assert is_dirty(db, FTS) is False
        assert count_fts_drift(db) == {"orphaned_count": 0, "missing_count": 0}

    def test_delete_then_store_in_one_transaction_stays_clean(self, db):
        """The replacement order ingest uses: the old conversation goes first.

        The delete settles its own flag, the store settles its own, and the two
        are one transaction — so the committed state is clean and the rows match.
        """
        old = store_conversation(db, _conv(external_id="conv-1"), commit=True)
        delete_conversations(db, [old])
        store_conversation(db, _conv(external_id="conv-1"), commit=False)
        db.commit()

        assert is_dirty(db, FTS) is False
        assert count_fts_drift(db) == {"orphaned_count": 0, "missing_count": 0}


def test_merge_commits_a_clean_flag(tmp_path):
    """The scoped rebuild a merge ends with is covered by the merge's own scope."""
    import sqlite3 as _sqlite3

    from conftest import make_db

    from siftd.api.merge import merge_database

    target = make_db(
        tmp_path / "target.db",
        conversations=[{"external_id": "a", "prompt_text": "old", "response_text": "old"}],
    )
    conn = open_database(target)
    rebuild_fts_index(conn)
    conn.commit()
    conn.close()

    source = make_db(
        tmp_path / "source.db",
        conversations=[{"external_id": "b", "prompt_text": "new", "response_text": "new"}],
    )
    merge_database(target, source)

    # Read the committed row directly: opening through ``open_database`` would
    # reconcile a bad flag and hide exactly what this asserts.
    raw = _sqlite3.connect(str(target))
    try:
        assert raw.execute("SELECT dirty FROM derived_state WHERE name = 'fts'").fetchone()[0] == 0
    finally:
        raw.close()
    conn = open_database(target)
    try:
        assert count_fts_drift(conn) == {"orphaned_count": 0, "missing_count": 0}
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Absence, and the exact-count fallback
# ---------------------------------------------------------------------------


class TestAbsence:
    def test_absent_table_is_dirty(self, db):
        for name in TRIGGER_NAMES:
            db.execute(f"DROP TRIGGER {name}")
        db.execute("DROP TABLE derived_state")
        assert is_dirty(db, FTS) is True

    def test_absent_table_falls_back_to_exact_counts(self, db):
        conv_id = _scaffold(db)
        rebuild_fts_index(db)
        assert get_fts_sync_status(db) == {"orphaned_count": 0, "missing_count": 0}
        triggers = db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND sql LIKE '%derived_state%'"
        ).fetchall()
        for (name,) in triggers:
            db.execute(f"DROP TRIGGER {name}")
        db.execute("DROP TABLE derived_state")
        db.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
        # No flag to consult, so the anti-join answers — with the real counts.
        assert get_fts_sync_status(db)["orphaned_count"] == 1

    def test_mark_functions_are_noops_without_the_table(self, db):
        for name in TRIGGER_NAMES:
            db.execute(f"DROP TRIGGER {name}")
        db.execute("DROP TABLE derived_state")
        assert mark_dirty(db, FTS) is False
        assert mark_clean(db, FTS) is False


# ---------------------------------------------------------------------------
# The fast path, and the write-open that pays for it instead
# ---------------------------------------------------------------------------


class TestFastPath:
    def _statements(self, conn, fn):
        seen = []
        conn.set_trace_callback(seen.append)
        try:
            fn()
        finally:
            conn.set_trace_callback(None)
        return len(seen)

    def test_clean_flag_answers_without_the_anti_join(self, db):
        store_conversation(db, _conv(), commit=True)
        statements = self._statements(db, lambda: get_fts_sync_status(db))
        assert statements <= 4, f"clean-flag read ran {statements} statements"

    def test_dirty_flag_runs_the_anti_join(self, db):
        _scaffold(db)
        statements = self._statements(db, lambda: get_fts_sync_status(db))
        assert statements > 4, "a dirty flag must fall back to the exact counts"

    def test_write_open_reconciles_a_newly_installed_flag(self, db, tmp_path):
        """Installation is the one open that re-derives the flag.

        Dropping the table describes a database whose writes nothing recorded, so
        the write that recreates it also counts. Here the index is current, so the
        count clears the flag instead of leaving it dirty forever.
        """
        path = tmp_path / "derived.db"
        store_conversation(db, _conv(), commit=True)
        for name in TRIGGER_NAMES:
            db.execute(f"DROP TRIGGER {name}")
        db.execute("DROP TABLE derived_state")
        db.commit()
        db.close()

        conn = open_database(path)
        try:
            assert is_dirty(conn, FTS) is False
        finally:
            conn.close()

    def test_write_open_does_not_recount_an_already_dirty_flag(self, db, tmp_path, monkeypatch):
        """A dirty flag is not evidence of a lost write, so an open must not pay to count.

        Every index-writing path settles the flag in its own transaction, so a
        surviving dirty flag is a write nobody indexed — a rebuild's job. Counting
        it again on each ``search`` capture open would double the audit the search
        caveat already runs.
        """
        path = tmp_path / "derived.db"
        mark_dirty(db, FTS)
        db.commit()
        db.close()

        counts: list[dict] = []
        monkeypatch.setattr(
            "siftd.storage.fts.count_fts_drift",
            lambda conn: counts.append({}) or {"orphaned_count": 0, "missing_count": 0},
        )
        conn = open_database(path)
        try:
            assert is_dirty(conn, FTS) is True
        finally:
            conn.close()
        assert counts == [], "a dirty write-open re-ran the anti-joins"

    def test_write_open_keeps_a_flag_that_has_real_drift(self, db, tmp_path):
        path = tmp_path / "derived.db"
        _scaffold(db)
        db.commit()
        db.close()

        conn = open_database(path)
        try:
            assert is_dirty(conn, FTS) is True
            assert get_fts_sync_status(conn)["missing_count"] > 0
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# The one write the tripwire cannot see
# ---------------------------------------------------------------------------


class TestFtsOnlyWrites:
    def test_raw_fts_delete_is_repaired_by_a_rebuild(self, db):
        """FTS5 virtual tables carry no triggers, so this leaves the flag clean.

        The index is still a function of event_content, so the repair is the same
        reindex the flag's own finding names — not a second bookkeeping path.
        """
        store_conversation(db, _conv(), commit=True)
        assert is_dirty(db, FTS) is False

        db.execute("DELETE FROM content_fts")
        assert is_dirty(db, FTS) is False, "no trigger can fire for a virtual table"

        state = fts_flag_and_drift(db)
        assert state["dirty"] is False and state["missing_count"] > 0

        rebuild_fts_index(db)
        assert count_fts_drift(db) == {"orphaned_count": 0, "missing_count": 0}
        assert is_dirty(db, FTS) is False


# ---------------------------------------------------------------------------
# Doctor
# ---------------------------------------------------------------------------


def _check_context(db_path, tmp_path):
    from siftd.doctor.contract import CheckContext

    for name in ("adapters", "formatters", "queries"):
        (tmp_path / name).mkdir(exist_ok=True)
    return CheckContext(
        db_path=db_path,
        embed_db_path=tmp_path / "embeddings.db",
        adapters_dir=tmp_path / "adapters",
        formatters_dir=tmp_path / "formatters",
        queries_dir=tmp_path / "queries",
    )


class TestDoctorCheck:
    def _run(self, path, tmp_path):
        from siftd.doctor.checks import FtsTripwireCheck

        ctx = _check_context(path, tmp_path)
        try:
            return FtsTripwireCheck().run(ctx)
        finally:
            ctx.close()

    def test_clean_database_has_no_findings(self, tmp_path):
        path = tmp_path / "clean.db"
        conn = open_database(path)
        store_conversation(conn, _conv(), commit=True)
        conn.close()

        assert self._run(path, tmp_path) == []

    def test_missing_trigger_is_an_error(self, tmp_path):
        path = tmp_path / "clean.db"
        conn = open_database(path)
        store_conversation(conn, _conv(), commit=True)
        conn.execute(f"DROP TRIGGER {TRIGGER_NAMES[0]}")
        conn.commit()
        conn.close()

        findings = self._run(path, tmp_path)
        assert len(findings) == 1
        assert findings[0].severity == "error"
        assert "Missing FTS dirty trigger" in findings[0].message

    def test_clean_flag_beside_drift_is_an_error(self, tmp_path):
        """The raw-fts-delete case: the flag is clean and the index is not."""
        path = tmp_path / "clean.db"
        conn = open_database(path)
        store_conversation(conn, _conv(), commit=True)
        conn.execute("DELETE FROM content_fts")
        conn.commit()
        conn.close()

        findings = self._run(path, tmp_path)
        assert [f.severity for f in findings] == ["error"]
        assert "bypassed the tripwire" in findings[0].message

    def test_dirty_flag_without_drift_is_info(self, tmp_path):
        path = tmp_path / "clean.db"
        conn = open_database(path)
        store_conversation(conn, _conv(), commit=True)
        mark_dirty(conn, FTS)
        conn.commit()
        conn.close()

        findings = self._run(path, tmp_path)
        assert [f.severity for f in findings] == ["info"]
        assert findings[0].fix_command == "siftd ingest --rebuild-fts"

    def test_uninstalled_tripwire_is_a_warning(self, tmp_path):
        path = tmp_path / "clean.db"
        conn = open_database(path)
        store_conversation(conn, _conv(), commit=True)
        for name in TRIGGER_NAMES:
            conn.execute(f"DROP TRIGGER {name}")
        conn.execute("DROP TABLE derived_state")
        conn.commit()
        conn.close()

        findings = self._run(path, tmp_path)
        assert [f.severity for f in findings] == ["warning"]
        assert "not installed" in findings[0].message
