"""Reads must work on a database the current build has never written.

Every slice since S2a adds something at the *first write*: `derived_state` (S2a),
`planner_stats` (S6a), `tool_usage_by_conv` and `conversation_stats.tool_call_count`
(S7). The upgrade story is therefore "create-if-missing, and a read may come first" —
and a read that comes first is the normal case, not a corner:

* an upgraded server's first `GET /api/v1/stats` or `/dashboard`, before any push
  (the old cache has no witness, so it recomputes);
* a client's `siftd db stats` after `uv tool upgrade` and before its next ingest;
* any read-only open — a `db pull` copy, a database on read-only media.

S7 broke exactly that: the kind-count reader checked for the *table* and then summed
a *column* that 0.14.0 does not have, so `tool_calls` raised on the first read of an
un-upgraded database. The S6a-gate rehearsal missed it because S7 landed after it,
and because it rehearsed a *pull* of the server's data — a copy already written by a
newer build.

`tests/fixtures/v014/v0.14.0.db` is a real database from the released 0.14.0 build
(see its README). This file drives the whole read surface against a copy of it
before any write, then once after a write, and checks the upgraded answers agree
with a database the current build built from the same corpus.
"""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from painted import Fidelity

from siftd.api import (
    get_conversation,
    list_conversations,
    open_database,
    receive_database,
    run_checks,
    run_ingest,
    search_chunks,
)
from siftd.api.stats import get_stats

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "v014"
V014_DB = FIXTURE_DIR / "v0.14.0.db"
CORPUS = FIXTURE_DIR / "corpus"

#: What 0.14.0 wrote, and what every read below must therefore report.
CONVERSATIONS = 3
PROMPTS = 9
RESPONSES = 9
TOOL_CALLS = 9


@pytest.fixture
def old_db(tmp_path) -> Path:
    """A writable copy of the released database, still un-upgraded."""
    db = tmp_path / "siftd.db"
    shutil.copy2(V014_DB, db)
    return db


@pytest.fixture
def read_only_copy(tmp_path) -> Path:
    """A copy opened the way a read always can be: no migration, no writes."""
    db = tmp_path / "readonly.db"
    shutil.copy2(V014_DB, db)
    return db


def _assert_the_numbers(stats) -> None:
    assert stats.counts.conversations == CONVERSATIONS
    assert stats.counts.prompts == PROMPTS
    assert stats.counts.responses == RESPONSES
    # The one that raised before the fix: the tier has no tool_call_count column
    # in 0.14.0, so the read has to come from the event table.
    assert stats.counts.tool_calls == TOOL_CALLS
    assert stats.top_tools, "tool usage should be readable before the tier exists"
    assert stats.models


class TestTheReleasedDatabaseBeforeAnyWrite:
    """The read surface on an un-upgraded file. None of these may write."""

    def test_statistics(self, read_only_copy):
        _assert_the_numbers(get_stats(db_path=read_only_copy))

    def test_owner_scoped_statistics(self, read_only_copy):
        """A tenant-scoped read on a database nobody owns yet: zeros, not an error."""
        stats = get_stats(db_path=read_only_copy, owner="alice")
        assert stats.counts.conversations == 0
        assert stats.counts.tool_calls == 0
        assert stats.top_tools == []

    def test_listing(self, read_only_copy):
        listed = list_conversations(fidelity=Fidelity(), db_path=read_only_copy)
        assert len(listed) == CONVERSATIONS

    def test_show(self, read_only_copy):
        listed = list_conversations(fidelity=Fidelity(), db_path=read_only_copy)
        detail = get_conversation(listed[0].id, db_path=read_only_copy, fidelity=Fidelity())
        assert detail is not None

    def test_keyword_search(self, read_only_copy):
        """The FTS index 0.14.0 wrote is readable; the dirty triggers are absent."""
        results = search_chunks("alpha", db_path=read_only_copy, n=5, mode="fts")
        assert results

    def test_fts_stale_caveat(self, read_only_copy):
        """The caveat reads the dirty flag, which needs `derived_state` — absent here.

        Without the flag it falls back to the exact anti-joins, which is the whole
        point of the flag being optional: a 0.14.0 database has no `derived_state`
        table, and the caveat must still answer (from the index itself).
        """
        from siftd.api.caveats import ProducerContext, run_producers
        from siftd.api.dispatch import Operation

        op = Operation(
            path="/test", method="GET", fn=lambda: [], params={},
            render_method="search", fidelity=Fidelity(depth=3), db=read_only_copy,
        )
        findings = run_producers(op, [], ProducerContext(db_path=read_only_copy))
        assert isinstance(findings, list)

    def test_doctor(self, read_only_copy):
        """Doctor runs on read-only opens, so it cannot assume the new columns."""
        findings = run_checks(db_path=read_only_copy)
        errors = [f for f in findings if getattr(f, "severity", "") == "error"]
        assert not [f for f in errors if "does not exist" in getattr(f, "message", "")], (
            "doctor reports a missing tier on a database that has simply not been "
            "written since the upgrade"
        )

    def test_nothing_was_written(self, read_only_copy):
        """The reads above must not have migrated anything into existence."""
        conn = sqlite3.connect(f"file:{read_only_copy}?mode=ro", uri=True)
        try:
            names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            columns = [row[1] for row in conn.execute("PRAGMA table_info(conversation_stats)")]
        finally:
            conn.close()
        assert "derived_state" not in names
        assert "planner_stats" not in names
        assert "tool_usage_by_conv" not in names
        assert "tool_call_count" not in columns


class TestAfterOneWrite:
    """One write upgrades the file; the answers must still be the same answers."""

    def test_write_open_without_maintenance_keeps_statistics(self, old_db):
        before = get_stats(db_path=old_db)
        open_database(old_db).close()
        after = get_stats(db_path=old_db)

        assert after.counts == before.counts
        assert after.top_tools == before.top_tools

    def test_first_receive_maintains_old_slice_statistics(self, old_db, tmp_path):
        from siftd.storage.derived_state import ROLLUPS, is_dirty

        target = tmp_path / "received.db"
        assert receive_database(old_db, target, user_id="alice")["status"] == "created"
        with closing(open_database(target, read_only=True)) as conn:
            assert not is_dirty(conn, ROLLUPS)
            assert conn.execute("SELECT SUM(uses) FROM tool_usage_by_conv").fetchone()[0] == TOOL_CALLS
        _assert_the_numbers(get_stats(db_path=target))
        _assert_the_numbers(get_stats(db_path=target, owner="alice"))

    def test_noop_ingest_repairs_a_legacy_local_writer(self, old_db, tmp_path):
        from siftd.storage.derived_state import ROLLUPS, is_dirty

        def ingest_without_sources():
            return run_ingest(db_path=old_db, adapter_names=["claude_code"],
                              scan_paths=[str(tmp_path / "empty")], no_fetch=True)

        ingest_without_sources()
        with closing(sqlite3.connect(old_db)) as legacy:
            legacy.execute("PRAGMA foreign_keys = ON")
            assert not is_dirty(legacy, ROLLUPS)
            cid = legacy.execute("SELECT id FROM conversations ORDER BY id LIMIT 1").fetchone()[0]
            survivors = legacy.execute(
                "SELECT rowid, event_content_id FROM content_fts WHERE conversation_id != ? "
                "ORDER BY rowid", (cid,),
            ).fetchall()
            # 0.14.0 deletes the conversation's FTS rows and cascades its data,
            # then rebuilds conversation_stats using only the released columns.
            # After a deletion those column values are unchanged for survivors.
            legacy.execute("DELETE FROM content_fts WHERE conversation_id = ?", (cid,))
            legacy.execute("DELETE FROM conversations WHERE id = ?", (cid,))
            columns = "conversation_id, prompt_count, response_count, total_tokens, model_name, cost"
            legacy.execute(f"CREATE TEMP TABLE legacy_stats AS SELECT {columns} FROM conversation_stats")
            legacy.execute("DELETE FROM conversation_stats")
            legacy.execute(f"INSERT INTO conversation_stats ({columns}) SELECT {columns} FROM legacy_stats")
            legacy.commit()
            assert legacy.execute(
                "SELECT rowid, event_content_id FROM content_fts ORDER BY rowid"
            ).fetchall() == survivors

        before_repair = get_stats(db_path=old_db)
        ingest_without_sources()
        with closing(open_database(old_db, read_only=True)) as conn:
            assert not is_dirty(conn, ROLLUPS)
            assert conn.execute("SELECT SUM(tool_call_count) FROM conversation_stats").fetchone()[0] == 6
        assert before_repair.counts.tool_calls == 6
        assert get_stats(db_path=old_db).counts.tool_calls == 6

    @pytest.mark.parametrize("same_conversation", [False, True], ids=["store", "merge"])
    def test_legacy_commit_before_maintenance(self, old_db, tmp_path, same_conversation):
        from siftd.storage.derived_state import ROLLUPS, generation, is_dirty

        def noop_ingest():
            return run_ingest(db_path=old_db, adapter_names=["claude_code"],
                              scan_paths=[str(tmp_path / "empty")], no_fetch=True)

        noop_ingest()
        with closing(sqlite3.connect(old_db)) as legacy:
            cid = legacy.execute("SELECT id FROM conversations ORDER BY id LIMIT 1").fetchone()[0]
            legacy.execute(
                "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at)"
                " VALUES (?, 'alice', '2026-01-01')", (cid,),
            )
            legacy.commit()
        before = {owner: get_stats(db_path=old_db, owner=owner) for owner in (None, "alice", "bob")}

        with closing(sqlite3.connect(old_db)) as legacy:
            legacy.execute("PRAGMA foreign_keys = ON")
            assert not is_dirty(legacy, ROLLUPS)
            if not same_conversation:
                # Released store opens a new conversation. Released merge can
                # instead append to an existing conversation with the same id.
                legacy.execute(
                    "INSERT INTO conversations (id, external_id, harness_id, workspace_id, started_at)"
                    " SELECT 'legacy-conv', 'legacy-conv', harness_id, workspace_id, started_at"
                    " FROM conversations WHERE id = ?", (cid,),
                )
                cid = "legacy-conv"
                legacy.execute(
                    "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at)"
                    " VALUES (?, 'alice', '2026-01-01')", (cid,),
                )
            legacy.executemany(
                "INSERT OR IGNORE INTO events (id, conversation_id, kind, parent_id, timestamp)"
                " VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z')",
                [("legacy-prompt", cid, "prompt", None),
                 ("legacy-response", cid, "response", "legacy-prompt"),
                 ("legacy-call", cid, "tool_call", "legacy-response")],
            )
            legacy.execute(
                "INSERT OR IGNORE INTO event_response (event_id, model_id, provider_id, input_tokens, output_tokens)"
                " SELECT 'legacy-response', model_id, provider_id, 10, 5 FROM event_response LIMIT 1"
            )
            legacy.execute(
                "INSERT OR IGNORE INTO event_tool_call (event_id, tool_id)"
                " SELECT 'legacy-call', tool_id FROM event_tool_call WHERE tool_id IS NOT NULL LIMIT 1"
            )
            # No event_content to fire a content trigger, and no maintenance to
            # fire the legacy conversation_stats INSERT trigger.
            legacy.commit()
            assert is_dirty(legacy, ROLLUPS)
            assert generation(legacy, ROLLUPS) == 1  # one witness, not a per-row write
            assert legacy.execute("SELECT SUM(tool_call_count) FROM conversation_stats").fetchone()[0] == TOOL_CALLS

        after = {owner: get_stats(db_path=old_db, owner=owner) for owner in before}
        for owner in (None, "alice"):
            assert after[owner].counts.conversations == before[owner].counts.conversations + (not same_conversation)
            assert after[owner].counts.prompts == before[owner].counts.prompts + 1
            assert after[owner].counts.responses == before[owner].counts.responses + 1
            assert after[owner].counts.tool_calls == before[owner].counts.tool_calls + 1
            assert sum(row.usage_count for row in after[owner].top_tools) == (
                sum(row.usage_count for row in before[owner].top_tools) + 1
            )
            assert after[owner].token_coverage.with_tokens == before[owner].token_coverage.with_tokens + 1
        assert after["bob"].counts == before["bob"].counts
        assert after["bob"].top_tools == []

        result = noop_ingest()
        assert result.stats is not None and result.stats.conversations == 0
        with closing(open_database(old_db, read_only=True)) as conn:
            assert not is_dirty(conn, ROLLUPS)
            assert conn.execute("SELECT SUM(tool_call_count) FROM conversation_stats").fetchone()[0] == TOOL_CALLS + 1
        for owner in after:
            repaired = get_stats(db_path=old_db, owner=owner)
            assert repaired.counts == after[owner].counts
            assert repaired.token_coverage == after[owner].token_coverage

    def test_missing_input_witness_is_not_clean(self, old_db, tmp_path):
        from siftd.storage.derived_state import ROLLUPS, is_dirty

        run_ingest(db_path=old_db, adapter_names=["claude_code"],
                   scan_paths=[str(tmp_path / "empty")], no_fetch=True)
        with closing(sqlite3.connect(old_db)) as legacy:
            legacy.execute("DROP TRIGGER tr_events_rollups_insert")
            legacy.execute(
                "INSERT INTO events (id, conversation_id, kind, timestamp)"
                " SELECT 'missed-prompt', id, 'prompt', '2026-01-01' FROM conversations LIMIT 1"
            )
            legacy.commit()
        with closing(open_database(old_db, read_only=True)) as read:
            assert is_dirty(read, ROLLUPS)
        assert get_stats(db_path=old_db).counts.prompts == PROMPTS + 1

        with closing(open_database(old_db)) as write:
            # Reinstalling the guard cannot cover the writes it missed.
            assert is_dirty(write, ROLLUPS)
        run_ingest(db_path=old_db, adapter_names=["claude_code"],
                   scan_paths=[str(tmp_path / "empty")], no_fetch=True)
        with closing(open_database(old_db, read_only=True)) as read:
            assert not is_dirty(read, ROLLUPS)
            assert read.execute("SELECT SUM(prompt_count) FROM conversation_stats").fetchone()[0] == PROMPTS + 1

    def test_the_write_upgrades_the_tier_and_the_reads_agree(self, old_db, tmp_path):
        # A no-op ingest is the smallest write that goes through the real path
        # (open → create-if-missing → tier maintenance).
        run_ingest(db_path=old_db, adapter_names=["claude_code"],
                   scan_paths=[str(tmp_path / "empty-corpus")], no_fetch=True)
        _assert_the_numbers(get_stats(db_path=old_db))

        # ... and they agree with what the current build says about the same corpus,
        # built from scratch.
        fresh = tmp_path / "fresh.db"
        run_ingest(db_path=fresh, adapter_names=["claude_code"],
                   scan_paths=[str(CORPUS)], no_fetch=True)
        old_stats = get_stats(db_path=old_db)
        new_stats = get_stats(db_path=fresh)
        assert old_stats.counts == new_stats.counts
        assert (old_stats.counts.prompts, old_stats.counts.responses,
                old_stats.counts.tool_calls) == (PROMPTS, RESPONSES, TOOL_CALLS)
        assert [t.name for t in old_stats.top_tools] == [t.name for t in new_stats.top_tools]
        assert [t.usage_count for t in old_stats.top_tools] == [
            t.usage_count for t in new_stats.top_tools
        ]
        assert old_stats.models == new_stats.models
        assert old_stats.token_coverage.responses == new_stats.token_coverage.responses

    def test_the_tier_exists_after_the_write(self, old_db):
        run_ingest(db_path=old_db, adapter_names=["claude_code"],
                   scan_paths=[str(old_db.parent / "empty")], no_fetch=True)
        conn = open_database(old_db, read_only=True)
        try:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(conversation_stats)")]
            assert "tool_call_count" in columns
            # One row per (conversation, tool): three conversations, one tool each.
            assert conn.execute(
                "SELECT SUM(uses) FROM tool_usage_by_conv"
            ).fetchone()[0] == TOOL_CALLS
        finally:
            conn.close()


@pytest.mark.serve
class TestTheServeReadRoutesOnAnUnUpgradedDatabase:
    """The server reads before its first push: the dashboard must not 500."""

    @pytest.fixture
    def client(self, read_only_copy):
        from litestar.testing import TestClient

        from siftd.serve.app import create_app

        app = create_app(db_path=read_only_copy, auth_config=None)
        with TestClient(app) as test_client:
            yield test_client

    def test_stats(self, client):
        resp = client.get("/api/v1/stats")
        assert resp.status_code == 200
        assert resp.json()["counts"]["tool_calls"] == TOOL_CALLS

    def test_conversations(self, client):
        resp = client.get("/api/v1/conversations")
        assert resp.status_code == 200

    def test_dashboard(self, client):
        resp = client.get("/dashboard")
        assert resp.status_code == 200


class TestTheRowidClaimIsNotEstablishedByARead:
    """The S8b realignment must not land inside a read.

    `content_fts.rowid = event_content.rowid` is a Θ(corpus) rebuild for a database
    that predates it, and the capture paths reach a *write* connection from a search
    and a click-through — on a server, inside a request, holding the write lock that
    pushes queue on. So the claim is established by maintenance (ingest, merge,
    `db rebuild-fts`), and until it is, the prune falls back to the scan: correct,
    just slower. These pin that a read-shaped write-open leaves it unproven.
    """

    def _state(self, db) -> dict:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            return dict(conn.execute("SELECT name, dirty FROM derived_state").fetchall())
        finally:
            conn.close()

    def _fts_rows(self, db) -> int:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            return conn.execute("SELECT COUNT(*) FROM content_fts").fetchone()[0]
        finally:
            conn.close()

    def test_search_click_and_doctor_do_not_realign(self, old_db, monkeypatch):
        """With capture *on* (the hazard case), no read may rebuild the index."""
        monkeypatch.setattr("siftd.config.get_search_log_enabled", lambda: True)
        from siftd.storage.fts import rowids_aligned

        conn = open_database(old_db, read_only=True)
        try:
            assert rowids_aligned(conn) is False, "the fixture must start unproven"
            index_rows = conn.execute("SELECT COUNT(*) FROM content_fts").fetchone()[0]
        finally:
            conn.close()

        result = search_chunks("python", db_path=old_db, n=5, mode="fts")
        assert result is not None  # the search itself is unaffected

        conv = list_conversations(fidelity=Fidelity(), db_path=old_db)[0]
        conv_id = getattr(conv, "id", None) or conv["id"]
        get_conversation(conv_id, db_path=old_db, fidelity=Fidelity())

        checks = run_checks(db_path=old_db)
        assert checks is not None

        state = self._state(old_db)
        assert "fts_rowids" not in state or state.get("fts_rowids"), (
            "a read claimed alignment it did not prove"
        )
        conn = open_database(old_db, read_only=True)
        try:
            assert rowids_aligned(conn) is False, "a read realigned the index"
        finally:
            conn.close()
        assert self._fts_rows(old_db) == index_rows, "a read rebuilt the index"

    def test_the_first_ingest_establishes_it(self, old_db):
        from siftd.storage.fts import rowids_aligned

        run_ingest(db_path=old_db, adapter_names=["claude_code"],
                   scan_paths=[str(CORPUS)], no_fetch=True)
        conn = open_database(old_db, read_only=True)
        try:
            assert rowids_aligned(conn) is True, "ingest is the vehicle and it did not run"
        finally:
            conn.close()


class TestThePricingCaveatOnAnUnUpgradedDatabase:
    """The facet answers before the first write, through the raw form.

    The scoped facet deliberately does not read the S7 tier: while `rollups` is dirty
    (an old build's write, or before the first write after an upgrade) the tier can be
    empty, and a caveat that silently disappears is worse than a slow one.
    """

    def test_the_scoped_facet_works_before_any_write(self, old_db):
        from siftd.storage.sqlite import (
            get_models_without_pricing,
            unpriced_models_for_conversations,
        )

        conn = open_database(old_db, read_only=True)
        try:
            listed = list_conversations(fidelity=Fidelity(), db_path=old_db)
            ids = [getattr(c, "id", None) or c["id"] for c in listed]
            scoped = unpriced_models_for_conversations(conn, ids)
            assert isinstance(scoped, list)
            # Agreement with the oracle on an old schema: the scoped answer is a
            # subset of the corpus-wide answer.
            global_ = {r["model_name"] for r in get_models_without_pricing(conn)}
            assert {r["model_name"] for r in scoped} <= global_
        finally:
            conn.close()
        conn = open_database(old_db, read_only=True)
        try:
            rows = conn.execute("SELECT COUNT(*) FROM derived_state").fetchone()[0] if (
                conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='derived_state'")
                .fetchone()[0]
            ) else 0
            assert rows == 0, "a read created the derived tier"
        finally:
            conn.close()
