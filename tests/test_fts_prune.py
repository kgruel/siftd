"""The rowid-addressed FTS prune: fast, and incapable of deleting a stranger.

S8b's measurements are in `docs/dev/perf-campaign-state.md`. The prune is the
delete half of every *replacing* push — the server's most common one, a live
session re-sent — and it used to be a predicate on `content_fts.conversation_id`,
which is an FTS5 **UNINDEXED** column, so it read the whole index (2.65 s cold on
the production anchor).

`content_fts.rowid` now equals `event_content.rowid`, which makes a conversation's
index rows addressable. That is an *assumption about two tables staying in step*,
and the tests here are mostly about what happens when it is false:

* a rowid that names someone else's index row must not be deleted (`TestMisaligned`)
  — the delete carries `event_content_id IN (<ours>)` and a stranger cannot pass it;
* a failed ownership/coverage probe falls back to a scoped scan and dirties
  both flags, even inside a replacement (`TestPruneMismatch`);
* `siftd db vacuum` may renumber `event_content` (TEXT primary key, so its rowids
  are not stable), and drops the claim rather than guessing (`TestVacuum`).
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from conftest import make_conversation, make_db, make_test_adapter

from siftd.api import search_chunks
from siftd.ingestion.orchestration import ingest_all
from siftd.storage.derived_state import FTS, is_dirty, mark_dirty
from siftd.storage.fts import (
    ROWID_ALIGNMENT,
    realign_fts_rowids,
    rebuild_fts_index,
    reconcile_fts_state,
    rowids_aligned,
)
from siftd.storage.sqlite import (
    delete_conversations,
    insert_prompt_content,
    open_database,
    store_conversation,
    vacuum_database,
)


def _corpus(path, conversations) -> None:
    make_db(path, conversations=conversations)
    conn = open_database(path)
    try:
        rebuild_fts_index(conn, commit=True)
    finally:
        conn.close()


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "fts.db"
    _corpus(path, [
        {"external_id": "c1", "prompt_text": "alpha needle", "response_text": "beta"},
        {"external_id": "c2", "prompt_text": "gamma needle", "response_text": "delta"},
        {"external_id": "c3", "prompt_text": "epsilon", "response_text": "zeta"},
    ])
    return path


def _indexed(db) -> dict[str, int]:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return {
            "rows": conn.execute("SELECT COUNT(*) FROM content_fts").fetchone()[0],
            "docs": conn.execute("SELECT COUNT(*) FROM event_content").fetchone()[0],
        }
    finally:
        conn.close()


def _conv_id(db, external_id: str) -> str:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return conn.execute(
            "SELECT id FROM conversations WHERE external_id = ?", (external_id,)
        ).fetchone()[0]
    finally:
        conn.close()


class TestAlignment:
    def test_a_rebuild_aligns_the_index_and_records_it(self, db):
        conn = open_database(db, read_only=True)
        try:
            assert rowids_aligned(conn) is True
            mismatched = conn.execute("""
                SELECT COUNT(*) FROM content_fts f
                JOIN event_content ec ON ec.rowid = f.rowid
                WHERE ec.id != f.event_content_id
            """).fetchone()[0]
            assert mismatched == 0
        finally:
            conn.close()

    def test_deleting_a_conversation_removes_exactly_its_rows(self, db):
        before = _indexed(db)
        conv = _conv_id(db, "c1")
        conn = open_database(db)
        try:
            assert rowids_aligned(conn) is True
            delete_conversations(conn, [conv])
            conn.commit()
            # 1 prompt + 1 response block for c1; nobody else's rows move.
            assert _indexed(db)["rows"] == before["rows"] - 2
            assert _indexed(db)["docs"] == before["docs"] - 2
            assert conn.execute(
                "SELECT COUNT(*) FROM content_fts WHERE conversation_id = ?", (conv,)
            ).fetchone()[0] == 0
        finally:
            conn.close()


class TestMisaligned:
    """The fast path must be wrong-and-safe, never wrong-and-destructive."""

    def _misalign(self, db) -> str:
        """Shift one conversation's index rows onto rowids belonging to another.

        This is what a broken alignment looks like from the delete's point of view:
        the rowid addresses a row that is not ours. Done by rewriting the index with
        explicit rowids taken from a *different* conversation's content rows, then
        claiming the marker is clean — i.e. the worst case, a lying marker.
        """
        victim, thief = _conv_id(db, "c1"), _conv_id(db, "c2")
        conn = sqlite3.connect(db)
        try:
            stolen = [r[0] for r in conn.execute(
                "SELECT ec.rowid FROM event_content ec JOIN events e ON e.id = ec.event_id"
                " WHERE e.conversation_id = ? ORDER BY ec.rowid", (thief,)
            )]
            conn.execute("DELETE FROM content_fts WHERE conversation_id = ?", (thief,))
            # Put the thief's *content ids* at the victim's rowids: a rowid-addressed
            # delete of the victim would now hit the thief's rows.
            conn.execute("DELETE FROM content_fts WHERE conversation_id = ?", (victim,))
            ids = [r[0] for r in conn.execute(
                "SELECT id FROM event_content WHERE rowid IN (SELECT ec.rowid"
                " FROM event_content ec JOIN events e ON e.id = ec.event_id"
                " WHERE e.conversation_id = ?) ORDER BY rowid", (victim,)
            ).fetchall()]
            for rowid, content_id in zip(stolen, ids):
                conn.execute(
                    "INSERT INTO content_fts (rowid, text_content, event_content_id,"
                    " event_id, conversation_id) VALUES (?, ?, ?, ?, ?)",
                    (rowid, "stolen", content_id, "", thief),
                )
            mark_dirty(conn, ROWID_ALIGNMENT)
            conn.execute("DELETE FROM derived_state WHERE name = ?", (ROWID_ALIGNMENT,))
            conn.execute(
                "INSERT INTO derived_state (name, dirty, generation) VALUES (?, 0, 1)",
                (ROWID_ALIGNMENT,),
            )
            conn.commit()
            return victim
        finally:
            conn.close()

    def test_a_misaligned_prune_deletes_nothing_it_does_not_own(self, db):
        victim = self._misalign(db)
        conn = open_database(db)
        try:
            before = conn.execute("SELECT COUNT(*) FROM content_fts").fetchone()[0]
            delete_conversations(conn, [victim])
            conn.commit()
            after = conn.execute("SELECT COUNT(*) FROM content_fts").fetchone()[0]
            # The victim's rows had been replaced by the thief's, so nothing of the
            # victim was actually indexed: the guarded delete must remove *nothing*.
            assert after == before, "the fast path deleted rows it did not own"
            # The mismatch stays recorded even if the scope started clean.
            assert is_dirty(conn, FTS) is True
            assert is_dirty(conn, ROWID_ALIGNMENT) is True
        finally:
            conn.close()

    def test_a_lie_about_alignment_cannot_reach_a_foreign_row(self, db):
        """The marker is a cache; the `event_content_id` check is the guarantee."""
        conn = open_database(db)
        try:
            victim = _conv_id(db, "c1")
            other = _conv_id(db, "c3")
            # The victim's rowids point at rows that belong to someone else.
            victim_rowids = [r[0] for r in conn.execute(
                "SELECT ec.rowid FROM event_content ec JOIN events e ON e.id = ec.event_id"
                " WHERE e.conversation_id = ?", (victim,)
            )]
            other_ids = {r[0] for r in conn.execute(
                "SELECT ec.id FROM event_content ec JOIN events e ON e.id = ec.event_id"
                " WHERE e.conversation_id = ?", (other,)
            )}
            foreign_before = conn.execute(
                "SELECT COUNT(*) FROM content_fts WHERE conversation_id = ?", (other,)
            ).fetchone()[0]
            assert foreign_before > 0
            # Claim alignment regardless of what the index actually holds.
            conn.execute(
                "INSERT INTO derived_state (name, dirty, generation) VALUES (?, 0, 1)"
                " ON CONFLICT(name) DO UPDATE SET dirty = 0", (ROWID_ALIGNMENT,)
            )
            # Rewrite the index so the victim's rowids name the other conversation's
            # content ids; a naive rowid delete would take them out.
            for rowid in victim_rowids:
                conn.execute(
                    "UPDATE content_fts SET event_content_id ="
                    " (SELECT id FROM event_content WHERE rowid = ?) WHERE rowid = ?",
                    (sorted(other_ids)[0], rowid),
                )
            conn.commit()
            conn.execute("DELETE FROM derived_state WHERE name = ?", (FTS,))
            conn.execute(
                "INSERT INTO derived_state (name, dirty, generation) VALUES (?, 0, 1)", (FTS,)
            )
            conn.commit()
            delete_conversations(conn, [victim])
            conn.commit()
            foreign_after = conn.execute(
                "SELECT COUNT(*) FROM content_fts WHERE conversation_id = ?", (other,)
            ).fetchone()[0]
            assert foreign_after == foreign_before, "a foreign row was deleted"
        finally:
            conn.close()


class TestPruneMismatch:
    def test_a_displaced_doc_falls_back_and_dirties_both_markers(self, db):
        """A bounded probe misses one of ours; the scan still removes it."""
        conn = open_database(db)
        try:
            victim = _conv_id(db, "c1")
            # Break the delete's reach: point one of our index rows at a rowid that
            # is not in our captured set, so the guarded delete cannot find it.
            rowid = conn.execute(
                "SELECT f.rowid FROM content_fts f WHERE f.conversation_id = ? LIMIT 1",
                (victim,),
            ).fetchone()[0]
            conn.execute("UPDATE content_fts SET rowid = rowid + 100000 WHERE rowid = ?", (rowid,))
            conn.commit()
            delete_conversations(conn, [victim])
            conn.commit()
            assert is_dirty(conn, FTS) is True
            assert is_dirty(conn, ROWID_ALIGNMENT) is True
            assert not conn.execute(
                "SELECT 1 FROM content_fts WHERE conversation_id = ?", (victim,)
            ).fetchone()
        finally:
            conn.close()

    def test_a_clean_delete_leaves_the_flags_clean(self, db):
        conn = open_database(db)
        try:
            victim = _conv_id(db, "c1")
            prompt = conn.execute(
                "SELECT id FROM events WHERE conversation_id = ? AND kind = 'prompt'", (victim,)
            ).fetchone()[0]
            insert_prompt_content(conn, prompt, 1, "text", "not-json")
            insert_prompt_content(conn, prompt, 2, "text", '{"text": ""}')
            rebuild_fts_index(conn)
            delete_conversations(conn, [victim])
            conn.commit()
            assert is_dirty(conn, FTS) is False
            assert is_dirty(conn, ROWID_ALIGNMENT) is False
        finally:
            conn.close()


@pytest.mark.parametrize("claimed", [False, True], ids=["unproven", "bad-claim"])
def test_a_store_cannot_clobber_or_drop_a_colliding_document(db, claimed):
    with closing(open_database(db)) as conn, conn:
        # The next store writes two text blocks. The first rowid is free; the
        # second already belongs to a different FTS document. A failed explicit
        # statement must not leak its first insert into the implicit retry.
        collision = conn.execute("SELECT max(rowid) + 2 FROM event_content").fetchone()[0]
        conn.execute("UPDATE content_fts SET rowid = ? WHERE text_content = 'zeta'", (collision,))
        if not claimed:
            mark_dirty(conn, ROWID_ALIGNMENT)
        foreign = tuple(conn.execute("SELECT rowid, * FROM content_fts WHERE rowid = ?", (collision,)).fetchone())
        new_id = store_conversation(conn, make_conversation(prompt_text="addedsafely"))
        assert conn.execute("""
            SELECT count(*), count(DISTINCT event_content_id) FROM content_fts
            WHERE conversation_id = ?
        """, (new_id,)).fetchone()[:] == (2, 2)
        assert tuple(conn.execute("SELECT rowid, * FROM content_fts WHERE rowid = ?", (collision,)).fetchone()) == foreign
        assert is_dirty(conn, FTS) is claimed
        assert is_dirty(conn, ROWID_ALIGNMENT)
    assert {hit.conversation_id for hit in search_chunks("addedsafely", db_path=db, mode="fts")} == {new_id}


def test_reparse_preserves_a_nested_prune_mismatch(db, tmp_path):
    source = tmp_path / "chat.jsonl"
    source.write_text("{}")
    revision = make_conversation(external_id="reparse", prompt_text="beforeparse")
    adapter = make_test_adapter(source, parse_fn=lambda _: iter([revision]), harness_log_format="jsonl")
    with closing(open_database(db)) as conn:
        assert ingest_all(conn, [adapter]).files_ingested == 1
        old_id = _conv_id(db, "reparse")
        assert rowids_aligned(conn)
        with conn:
            conn.execute("UPDATE content_fts SET rowid = rowid + 1000 WHERE conversation_id = ?", (old_id,))
            # Occupy a replacement rowid with an unrelated doc. The nested
            # delete now sees a foreign row where it expected one of ours.
            collision = conn.execute("SELECT max(rowid) FROM event_content").fetchone()[0]
            conn.execute("UPDATE content_fts SET rowid = ? WHERE text_content = 'zeta'", (collision,))
        revision.prompts[0].content[0].content["text"] = "afterparse"
        stats = ingest_all(conn, [adapter], reparse=True)
        assert stats.conversations_replaced == 1 and stats.files_errored == 0
        assert is_dirty(conn, FTS) and is_dirty(conn, ROWID_ALIGNMENT)
        assert conn.execute("SELECT text_content FROM content_fts WHERE rowid = ?", (collision,)).fetchone()[0] == "zeta"
    assert not search_chunks("beforeparse", db_path=db, mode="fts")
    assert search_chunks("afterparse", db_path=db, mode="fts")


def test_coverage_reconciliation_does_not_recertify_an_old_writers_rowids(db):
    with closing(open_database(db)) as conn, conn:
        # Simulate a released writer: the content trigger fires, but it writes
        # an FTS rowid of its own and leaves the existing alignment marker alone.
        conn.execute("UPDATE event_content SET content = content WHERE rowid = 1")
        conn.execute("UPDATE content_fts SET rowid = rowid + 1000 WHERE rowid = 1")
        assert is_dirty(conn, FTS) and not is_dirty(conn, ROWID_ALIGNMENT)
        assert reconcile_fts_state(conn) is False
        assert not rowids_aligned(conn)


class TestVacuum:
    def test_vacuum_drops_the_alignment_claim(self, db):
        conn = open_database(db, read_only=True)
        try:
            assert rowids_aligned(conn) is True
        finally:
            conn.close()
        vacuum_database(db)  # may renumber event_content's rowids
        conn = open_database(db, read_only=True)
        try:
            assert is_dirty(conn, ROWID_ALIGNMENT) is True, (
                "vacuum renumbers rowids, so the claim cannot survive it"
            )
        finally:
            conn.close()


class TestUnprovenIndexFallsBack:
    def test_an_index_without_the_marker_prunes_by_scan(self, db):
        """The upgrade case: no marker, so the prune must not address by rowid."""
        conn = open_database(db)
        try:
            conn.execute("DELETE FROM derived_state WHERE name = ?", (ROWID_ALIGNMENT,))
            conn.commit()
            assert rowids_aligned(conn) is False
            before = conn.execute("SELECT COUNT(*) FROM content_fts").fetchone()[0]
            conv = _conv_id(db, "c1")
            delete_conversations(conn, [conv])
            conn.commit()
            assert conn.execute("SELECT COUNT(*) FROM content_fts").fetchone()[0] < before
            assert conn.execute(
                "SELECT COUNT(*) FROM content_fts WHERE conversation_id = ?", (conv,)
            ).fetchone()[0] == 0
        finally:
            conn.close()


class TestRealignmentRunsOnMaintenance:
    """The claim is established by maintenance, never by an open.

    A write-open is reached by reads-as-writes (search-log capture, clicked-signal
    capture, `doctor`), so a rebuild there lands inside a read -- on a server, holding
    the write lock that pushes need. These pin the property, not the timing.
    """

    def _unproven(self, db):
        """A database whose index agrees but carries no claim (the upgrade case)."""
        conn = open_database(db)
        try:
            conn.execute("DELETE FROM derived_state WHERE name = ?", (ROWID_ALIGNMENT,))
            conn.commit()
            assert rowids_aligned(conn) is False
            return conn
        except Exception:
            conn.close()
            raise

    def test_a_write_open_does_not_realign(self, db):
        conn = self._unproven(db)
        try:
            content_before = conn.execute("SELECT COUNT(*) FROM content_fts").fetchone()[0]
        finally:
            conn.close()
        for _ in range(2):
            open_database(db).close()  # a write-open, like the capture path
        conn = open_database(db, read_only=True)
        try:
            assert rowids_aligned(conn) is False, "an open realigned the index"
            assert conn.execute("SELECT COUNT(*) FROM content_fts").fetchone()[0] == content_before
        finally:
            conn.close()

    def test_maintenance_rebuilds_and_then_is_a_no_op(self, db):
        conn = self._unproven(db)
        try:
            content_before = conn.execute("SELECT COUNT(*) FROM content_fts").fetchone()[0]
            assert realign_fts_rowids(conn) == "rebuilt"
            conn.commit()
            assert rowids_aligned(conn) is True
            # Same documents: the rebuild changes rowids, not content.
            assert conn.execute("SELECT COUNT(*) FROM content_fts").fetchone()[0] == content_before
            assert realign_fts_rowids(conn) is None, "a second run must be a no-op"
        finally:
            conn.close()

    def test_an_empty_index_is_claimed_for_free(self, db):
        conn = open_database(db)
        try:
            conn.execute("DELETE FROM content_fts")
            conn.execute("DELETE FROM derived_state WHERE name = ?", (ROWID_ALIGNMENT,))
            conn.commit()
            assert realign_fts_rowids(conn) == "marked"
            conn.commit()
            assert rowids_aligned(conn) is True
        finally:
            conn.close()

    def test_maintenance_rebuilds_an_index_that_disagrees(self, db):
        conn = open_database(db)
        try:
            conn.execute("DELETE FROM derived_state WHERE name = ?", (ROWID_ALIGNMENT,))
            # Point one rowid at a different content row: verification must notice.
            conn.execute(
                "UPDATE content_fts SET rowid = rowid + 100000 WHERE"
                " rowid = (SELECT MIN(rowid) FROM content_fts)"
            )
            conn.commit()
            assert realign_fts_rowids(conn) == "rebuilt"
            conn.commit()
            assert rowids_aligned(conn) is True
            mismatched = conn.execute("""
                SELECT COUNT(*) FROM content_fts f
                WHERE f.event_content_id IS NOT (
                    SELECT ec.id FROM event_content ec WHERE ec.rowid = f.rowid)
            """).fetchone()[0]
            assert mismatched == 0
        finally:
            conn.close()

    def test_ingest_establishes_the_claim(self, db, tmp_path):
        """The vehicle is ingest, and it is a no-op probe once the claim holds."""
        from siftd.ingestion.orchestration import ingest_all

        self._unproven(db).close()
        conn = open_database(db)
        try:
            assert rowids_aligned(conn) is False
            ingest_all(conn, [])  # the ingest tail is where the claim is made
            assert rowids_aligned(conn) is True, "ingest did not establish the claim"
        finally:
            conn.close()
