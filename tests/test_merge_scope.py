"""A push must cost what the slice costs, not what the database costs.

S6a moved the *server* off the merge's path; this file pins the merge itself. The
measurements behind it — before/after per push size, cold and warm, owner-scoped
and not — are in `docs/dev/perf-campaign-state.md` under S6b, where they can go
stale next to the code that moved them instead of inside a docstring.

Timings cannot gate CI, so what is pinned here is what made them true:

* **no plan scans a corpus-sized table** — the statement-by-statement version of
  "the work is proportional to the slice", in both ownership states
  (`TestMergePlans`);
* **the statement count is a function of the slice** — the same slice into targets
  of different sizes issues the same statements (`TestStatementCount`);
* **one violation channel, still complete** — the FK check is generated from a
  declaration that is held to the schema, an orphan child row in the slice still
  fails the push, and a gap in the declaration is still atomic
  (`TestForeignKeyCoverage`);
* **the FTS prune only runs when there is something to prune** (`TestFtsPrune`).

The owner-scoped half matters because the anchor is a *pull*, and a slice does not
carry `conversation_owners`: a database built by pulling from the server says
"nobody owns anything", so a benchmark run against it silently exercises the
unscoped path. A server's database does not.
"""


from __future__ import annotations

import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from _plans import _main_scans
from conftest import make_db
from painted import Fidelity

from siftd.api import get_conversation, search_chunks
from siftd.api.merge import _FK_COVERAGE, merge_database
from siftd.api.receive import receive_database
from siftd.api.slice import slice_conversation_ids
from siftd.storage.derived_state import FTS, is_dirty
from siftd.storage.fts import ROWID_ALIGNMENT, rebuild_fts_index, rowids_aligned
from siftd.storage.sqlite import insert_prompt, insert_prompt_content, open_database

V014_DB = Path(__file__).parent / "fixtures" / "v014" / "v0.14.0.db"

_SKIP_PREFIXES = ("ATTACH", "DETACH", "BEGIN", "COMMIT", "PRAGMA", "CREATE TEMP", "DROP")


def _merge_with_plans(target, source, **kwargs):
    """Run the merge, recording every statement and its plan afterwards.

    Plans are taken on a *fresh* connection per distinct statement: a merge
    statement refers to temp tables that only exist inside its transaction, and
    planning on a connection that has already run part of the merge returns
    unrelated plans (measured — it was reporting the rollup statements' plans).
    """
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
        merge_database(target, source, **kwargs)
    finally:
        sqlite3.connect = real_connect  # type: ignore[assignment]
        for conn in calls:
            conn.close()

    plans: list[tuple[str, list[str]]] = []
    seen: set[str] = set()
    for sql in statements:
        text = " ".join(sql.split())
        if text in seen:
            continue
        seen.add(text)
        if sql.lstrip().startswith("--") or sql.lstrip().upper().startswith(_SKIP_PREFIXES):
            continue
        plans.append((sql, _explain(target, source, sql)))
    return statements, plans


def _explain(target, source, sql: str) -> list[str]:
    conn = sqlite3.connect(str(target))
    try:
        if "_deleting_" in sql:
            # Include the cascade in the replacement-closure plans.
            conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("ATTACH DATABASE ? AS src", (str(source),))
        conn.execute(
            "CREATE TEMP TABLE IF NOT EXISTS _id_map ("
            " table_name TEXT, source_id TEXT, target_id TEXT,"
            " PRIMARY KEY (table_name, source_id))"
        )
        conn.execute(
            "CREATE TEMP TABLE IF NOT EXISTS _eligible_convs (conversation_id TEXT PRIMARY KEY)"
        )
        conn.execute("CREATE TEMP TABLE _fts_scope (id TEXT PRIMARY KEY)")
        conn.execute("CREATE TEMP TABLE _deleting_convs (id TEXT PRIMARY KEY)")
        conn.execute("""
            CREATE TEMP TABLE _deleting_content (
                rowid INTEGER PRIMARY KEY, id TEXT NOT NULL,
                conversation_id TEXT NOT NULL, indexable INTEGER NOT NULL
            )
        """)
        try:
            return [row[-1] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}")]
        except sqlite3.Error as exc:  # pragma: no cover - defensive
            return [f"unplannable: {exc}"]
    finally:
        conn.close()


def _conversation_count(db) -> int:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
    finally:
        conn.close()


def _fts_docs(db) -> int:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return conn.execute("SELECT COUNT(*) FROM content_fts").fetchone()[0]
    finally:
        conn.close()


class TestMergePlans:
    """No statement a push issues may scan a table that grows with the corpus."""

    @pytest.fixture
    def pair(self, tmp_path):
        target = tmp_path / "target.db"
        source = tmp_path / "source.db"
        make_db(target, conversations=[
            {"external_id": f"c{i}", "prompt_text": f"p{i}", "response_text": f"r{i}",
             "tool_name": "bash", "tags": ["t1"]}
            for i in range(6)
        ])
        make_db(source, conversations=[
            {"external_id": "new-1", "prompt_text": "hello", "response_text": "world",
             "tool_name": "bash", "tags": ["t1", "brand-new"]},
        ])
        return target, source

    @pytest.fixture
    def scoped_pair(self, pair):
        """The same pair, with ownership populated the way a server's is.

        Mostly the pusher's, some a second tenant's, a few unowned — which is what
        `_eligible` logic has to partition. Without this the owner guard is never
        planned, and the guard is the one predicate that could have been a scan of
        every conversation (and used to be: a materialised copy of them).
        """
        target, source = pair
        conn = sqlite3.connect(target)
        try:
            ids = [r[0] for r in conn.execute("SELECT id FROM conversations ORDER BY id")]
            conn.executemany(
                "INSERT OR IGNORE INTO conversation_owners (conversation_id, user_id, assigned_at)"
                " VALUES (?, 'bench', '2026-01-01T00:00:00Z')",
                [(i,) for i in ids[:4]],
            )
            conn.executemany(
                "INSERT OR IGNORE INTO conversation_owners (conversation_id, user_id, assigned_at)"
                " VALUES (?, 'someone-else', '2026-01-01T00:00:00Z')",
                [(i,) for i in ids[4:5]],
            )
            conn.commit()
        finally:
            conn.close()
        return target, source

    def test_no_corpus_table_is_scanned(self, pair):
        _statements, plans = _merge_with_plans(*pair, preflight=False)
        assert plans, "the merge ran no plannable statements"
        bad: list[str] = []
        for sql, lines in plans:
            bad.extend(_main_scans(sql, lines))
        assert not bad, "corpus-sized scans in the push path:\n" + "\n".join(bad)

    def test_no_corpus_table_is_scanned_when_owner_scoped(self, scoped_pair):
        _statements, plans = _merge_with_plans(*scoped_pair, preflight=False, user_id="bench")
        assert plans, "the merge ran no plannable statements"
        bad: list[str] = []
        for sql, lines in plans:
            bad.extend(_main_scans(sql, lines))
        assert not bad, "corpus-sized scans in the owner-scoped push path:\n" + "\n".join(bad)

    def test_the_check_can_see_a_scan_when_there_is_one(self):
        """The assertion above is worth what its failure mode is worth."""
        scan = _main_scans("SELECT COUNT(*) FROM main.events", ["SCAN events"])
        assert scan and "SCAN events" in scan[0]
        assert not _main_scans("SELECT COUNT(*) FROM src.events s", ["SCAN s"])


class TestStatementCount:
    """The same slice into a bigger target issues the same statements.

    Statement counts are deterministic where wall times are not, which is why the
    proportional-cost claim can be a CI fact at all.
    """

    def _count(self, target_size: int, tmp_path, *, scoped: bool = False) -> int:
        tmp_path.mkdir(parents=True, exist_ok=True)
        target = tmp_path / f"target-{target_size}.db"
        source = tmp_path / f"source-{target_size}.db"
        make_db(target, conversations=[
            {"external_id": f"c{i}", "prompt_text": f"p{i}", "response_text": f"r{i}"}
            for i in range(target_size)
        ])
        make_db(source, conversations=[
            {"external_id": "new-1", "prompt_text": "hello", "response_text": "world"},
        ])
        if scoped:
            conn = sqlite3.connect(target)
            try:
                conn.execute(
                    "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at)"
                    " SELECT id, 'bench', '2026-01-01T00:00:00Z' FROM conversations"
                )
                conn.commit()
            finally:
                conn.close()
        statements, _ = _merge_with_plans(
            target, source, preflight=False, user_id="bench" if scoped else None
        )
        return len([s for s in statements if s])

    @pytest.mark.parametrize("scoped", [False, True], ids=["unscoped", "owner-scoped"])
    def test_the_target_size_does_not_change_the_statement_count(self, tmp_path, scoped):
        small = self._count(3, tmp_path / "small", scoped=scoped)
        large = self._count(40, tmp_path / "large", scoped=scoped)
        assert small == large, (
            f"a push issues {small} statements into a 3-conversation target and "
            f"{large} into a 40-conversation one: something is iterating the target"
        )


class TestForeignKeyCoverage:
    """One violation channel: complete, schema-derived, and atomic."""

    def test_every_declared_fk_matches_the_schema(self, tmp_path):
        db = make_db(tmp_path / "schema.db", conversations=[{"external_id": "c1"}])
        conn = open_database(db)
        try:
            for table, (_key, fks) in _FK_COVERAGE.items():
                declared = set(fks)
                actual = {
                    (row[3], row[2], row[4])
                    for row in conn.execute(f"PRAGMA foreign_key_list('{table}')")
                }
                assert declared == actual, (
                    f"{table}: declaration {sorted(declared)} != schema {sorted(actual)}"
                    " — a column was added to the schema without a line in"
                    " _FK_COVERAGE, which is how merge's copy of the schema went stale"
                    " twice (#20, #51)"
                )
        finally:
            conn.close()

    def test_every_table_the_merge_writes_is_covered_or_exempt(self, tmp_path):
        target = tmp_path / "target.db"
        source = tmp_path / "source.db"
        make_db(target, conversations=[{"external_id": "c1", "prompt_text": "p"}])
        make_db(source, conversations=[{"external_id": "new", "tool_name": "bash",
                                        "tags": ["x"], "prompt_text": "q"}])
        no_fk = {
            "content_blobs", "attributes", "harnesses", "models", "providers",
            "tools", "workspaces", "tags", "content_fts", "derived_state",
            "planner_stats", "_id_map", "_fts_scope", "_writing_convs", "_deleting_convs",
        }
        statements, _ = _merge_with_plans(target, source, preflight=False)
        written = set()
        for sql in statements:
            match = re.match(r"\s*INSERT\s+(?:OR\s+\w+\s+)?INTO\s+([\w\"]+)", sql, re.I)
            if match:
                written.add(match.group(1).strip('"'))
        assert written, "no inserts were captured"
        uncovered = written - set(_FK_COVERAGE) - no_fk
        assert not uncovered, f"merge writes {sorted(uncovered)} with no FK coverage"

    def _orphan_tag_slice(self, tmp_path) -> tuple:
        target = tmp_path / "target.db"
        source = tmp_path / "source.db"
        make_db(target, conversations=[{"external_id": "c1", "prompt_text": "p"}])
        make_db(source, conversations=[{"external_id": "new", "prompt_text": "q",
                                        "tags": ["orphan"]}])
        conn = sqlite3.connect(source)
        try:
            # A slice whose tag assignment names a tag row it does not carry: the FK
            # is dangling, which is what a corrupted or truncated slice looks like.
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute(
                "UPDATE tag_assignments SET tag_id = 'no-such-tag'"
                " WHERE target_kind = 'conversation'"
            )
            conn.commit()
        finally:
            conn.close()
        return target, source

    def test_an_orphan_child_row_in_the_slice_fails_the_push(self, tmp_path):
        target, source = self._orphan_tag_slice(tmp_path)
        before = _conversation_count(target)
        with pytest.raises(RuntimeError, match="Foreign key violations after merge"):
            merge_database(target, source, preflight=False)
        assert _conversation_count(target) == before, "the failed push left rows behind"

    def test_a_gap_in_the_declaration_is_still_atomic(self, tmp_path, monkeypatch):
        """COMMIT is the backstop: a miss must roll the push back, not corrupt it.

        The declaration is checked against the schema above, so a gap should not be
        reachable — but "should not happen" is no reason to leave the only remaining
        guarantee untested. Deleting the entry reproduces a schema change merge did
        not learn about; the outcome must still be a push that wrote nothing.
        """
        monkeypatch.delitem(_FK_COVERAGE, "tag_assignments")
        target, source = self._orphan_tag_slice(tmp_path)
        before = _conversation_count(target)
        with pytest.raises(sqlite3.IntegrityError):
            merge_database(target, source, preflight=False)
        assert _conversation_count(target) == before


class TestFtsPrune:
    """New IDs never prune; aligned replacements prune without a corpus scan."""

    def _replacement(self, tmp_path):
        target = make_db(tmp_path / "target.db", conversations=[
            {"external_id": "replace", "prompt_text": "retired text"},
            {"external_id": "keep", "prompt_text": "unrelated text"},
            # Give ANALYZE a non-trivial corpus: for two rows SQLite is right
            # to prefer scanning the entire (single-page) relational table.
            *[{"external_id": f"other-{i}"} for i in range(80)],
        ])
        source = make_db(tmp_path / "source.db", conversations=[
            {"external_id": "replace", "prompt_text": "replacement text"},
        ])
        # The newer-source branch must not depend on the wall clock or a sleep.
        with closing(sqlite3.connect(source)) as conn, conn:
            newer = "7ZZZZZZZZZZZZZZZZZZZZZZZZZ"
            conn.execute("UPDATE conversations SET id = ?", (newer,))
            conn.execute("UPDATE events SET conversation_id = ?", (newer,))
            conn.execute("DELETE FROM conversation_stats")
            conn.execute("DELETE FROM usage_by_conv_model")
        with closing(open_database(target)) as conn:
            rebuild_fts_index(conn, commit=True)
        return target, source

    def test_aligned_replacement_plans_every_prune_statement(self, tmp_path):
        target, source = self._replacement(tmp_path)
        statements, plans = _merge_with_plans(target, source, preflight=False)
        assert any("DELETE FROM conversations" in sql for sql in statements)
        prune_plans = [(sql, lines) for sql, lines in plans if "_deleting_" in sql]
        assert all(not line.startswith("unplannable:") for _, lines in prune_plans for line in lines)
        assert not [scan for sql, lines in prune_plans for scan in _main_scans(sql, lines)]
        # SQLite says SCAN even for a virtual-table rowid seek. `:=` is its
        # equality constraint; `0:` (no constraint) walks the entire FTS index.
        # Include every FTS read/delete, so a hidden leftover scan fails too.
        fts_plans = [lines for sql, lines in plans
                     if re.search(r"\b(?:FROM|JOIN)\s+(?:main\.)?content_fts\b", sql, re.I)]
        assert len(fts_plans) == 2, fts_plans  # verification and guarded delete
        for lines in fts_plans:
            access = [line for line in lines if "VIRTUAL TABLE INDEX" in line]
            assert len(access) == 1 and re.search(r"VIRTUAL TABLE INDEX \d+:=(?: |$)", access[0]), lines
        assert not search_chunks("retired", db_path=target, mode="fts")
        assert search_chunks("replacement", db_path=target, mode="fts")

    def test_replacement_does_not_clear_a_nested_prunes_mismatch(self, tmp_path):
        target, source = self._replacement(tmp_path)
        with closing(open_database(target)) as conn, conn:
            conn.execute("""
                UPDATE content_fts SET rowid = rowid + 1000 WHERE conversation_id = (
                    SELECT id FROM conversations WHERE external_id = 'replace'
                )
            """)
            unrelated = tuple(conn.execute("""
                SELECT rowid, * FROM content_fts WHERE text_content = 'unrelated text'
            """).fetchone())
            assert rowids_aligned(conn)
        assert merge_database(target, source, preflight=False)["replaced_conversations"] == 1
        with closing(open_database(target, read_only=True)) as conn:
            assert is_dirty(conn, FTS) and is_dirty(conn, ROWID_ALIGNMENT)
            assert tuple(conn.execute("""
                SELECT rowid, * FROM content_fts WHERE text_content = 'unrelated text'
            """).fetchone()) == unrelated
            assert conn.execute("SELECT 1 FROM content_fts WHERE text_content = 'retired text'").fetchone() is None
        assert search_chunks("replacement", db_path=target, mode="fts")

    def test_first_overlapping_receive_into_released_database_then_retry(self, tmp_path):
        target = tmp_path / "released.db"
        source = tmp_path / "overlap.db"
        shutil.copy2(V014_DB, target)
        with closing(open_database(target, read_only=True)) as conn:
            overlap = conn.execute("SELECT conversation_id FROM content_fts WHERE rowid = 1").fetchone()[0]
            other = conn.execute("SELECT conversation_id FROM content_fts WHERE rowid = 7").fetchone()[0]
            # An actual 0.14.0 layout: explicit inserts into the overlap would
            # hit FTS rows still owned by a different conversation after pruning.
            assert conn.execute("""
                SELECT 1 FROM events e JOIN event_content ec ON ec.event_id = e.id
                JOIN content_fts f ON f.rowid = ec.rowid
                WHERE e.conversation_id = ? AND f.conversation_id != e.conversation_id
            """, (overlap,)).fetchone()
            assert not rowids_aligned(conn)
        copied, _ = slice_conversation_ids(target, source, [overlap])
        assert copied == [overlap]
        with closing(open_database(source)) as conn, conn:
            event_id = insert_prompt(conn, overlap, "after-release", "2026-01-01T10:00:00Z", sequence=99)
            insert_prompt_content(conn, event_id, 0, "text", '{"text": "overlapupgrade"}')

        for _ in range(2):  # the first write to the released target, then a retry
            result = receive_database(source, target)
            assert result["status"] == "merged"
            assert result["conversations"] == result["replaced_conversations"] == 0
            with closing(open_database(target, read_only=True)) as conn:
                assert rowids_aligned(conn)
                assert conn.execute("""
                    SELECT count(*), count(DISTINCT event_content_id) FROM content_fts
                """).fetchone()[:] == (19, 19)
            for query, expected in [("overlapupgrade", overlap), ("q20", overlap), ("q10", other)]:
                hits = search_chunks(query, db_path=target, mode="fts")
                assert {hit.conversation_id for hit in hits} == {expected}
                detail = get_conversation(expected, db_path=target, fidelity=Fidelity())
                assert detail is not None
                assert any(query in (turn.prompt_text or "") for turn in detail.turns)

    def test_a_new_conversation_does_not_prune_the_index(self, tmp_path):
        target = make_db(tmp_path / "target.db", conversations=[
            {"external_id": f"c{i}", "prompt_text": f"p{i}", "response_text": f"r{i}"}
            for i in range(3)
        ])
        source = tmp_path / "new.db"
        make_db(source, conversations=[
            {"external_id": "fresh", "prompt_text": "hello", "response_text": "world"},
        ])
        statements, _ = _merge_with_plans(target, source, preflight=False)
        assert not [s for s in statements if "DELETE FROM content_fts" in s], (
            "a push of a conversation the target has never seen still pruned the index"
        )
        assert _fts_docs(target) > 0

    def test_a_grown_conversation_under_the_same_id_prunes_and_does_not_duplicate(
        self, tmp_path
    ):
        """The one case that needs the prune, because the insert would duplicate.

        A conversation present in both databases under the same id (neither new nor
        replaced) keeps its index rows, and the scoped rebuild re-inserts every
        indexable block of the scope — so it has to remove them first.
        """
        target = make_db(tmp_path / "target.db", conversations=[
            {"external_id": "c1", "prompt_text": "original", "response_text": "answer"},
        ])
        source = tmp_path / "grown.db"
        shutil.copy2(target, source)
        conn = open_database(source)
        try:
            conv_id = conn.execute("SELECT id FROM conversations").fetchone()[0]
            event_id = "01AAAAAAAAAAAAAAAAAAAAAAAA"
            conn.execute(
                "INSERT INTO events (id, kind, conversation_id, external_id, timestamp, sequence)"
                " VALUES (?, 'prompt', ?, 'extra', '2024-01-15T11:00:00Z', 99)",
                (event_id, conv_id),
            )
            conn.execute(
                "INSERT INTO event_content (id, event_id, block_index, block_type, content)"
                ' VALUES (\'01BBBBBBBBBBBBBBBBBBBBBBBB\', ?, 0, \'text\','
                ' \'{"type": "text", "text": "added later"}\')',
                (event_id,),
            )
            conn.commit()
            rebuild_fts_index(conn, commit=True)
        finally:
            conn.close()
        statements, _ = _merge_with_plans(target, source, preflight=False)
        assert [s for s in statements if "DELETE FROM content_fts" in s], (
            "the overlap case skipped its prune, which duplicates index rows"
        )
        conn = sqlite3.connect(f"file:{target}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT event_content_id) FROM content_fts"
            ).fetchone()
        finally:
            conn.close()
        assert rows[0] == rows[1], f"{rows[0]} index rows for {rows[1]} content rows"
