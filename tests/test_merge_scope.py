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

import pytest

from conftest import make_db
from siftd.api.merge import _FK_COVERAGE, merge_database
from siftd.storage.fts import rebuild_fts_index
from siftd.storage.sqlite import open_database

#: Tables whose size grows with the corpus. A merge may not SCAN one of them: every
#: access has to start from the slice, an id, or an index.
_CORPUS_TABLES = frozenset({
    "events",
    "event_content",
    "event_response",
    "event_tool_call",
    "attributes",
    "tag_assignments",
    "conversations",
    "conversation_model_usage",
    "conversation_links",
    "content_blobs",
    "usage_by_conv_model",
    "conversation_stats",
})

#: A named exception, not an oversight. `content_fts.conversation_id` is FTS5
#: UNINDEXED, so pruning a scope reads the whole index (2.7 s cold on the anchor).
#: The merge avoids the prune whenever the scope has no index rows to remove (see
#: `TestFtsPrune`), and the delete that replaces a conversation pays one scan
#: anyway. Making the prune itself O(slice) means an external-content FTS table
#: keyed by `event_content.rowid` — an index redesign, deferred in S6b's write-up.
_FTS_EXEMPT = "content_fts"

_PAREN = re.compile(r"\(.*?\)")
_SKIP_PREFIXES = ("ATTACH", "DETACH", "BEGIN", "COMMIT", "PRAGMA", "CREATE TEMP", "DROP")


def _merge_with_plans(target, source, **kwargs):
    """Run the merge, recording every statement and its plan as it executes.

    The plan is taken *on the connection that runs it*, inside the trace callback:
    a merge statement refers to temp tables (`_id_map`, `_fts_scope`) that only
    exist for the duration of the transaction and to the source attached as `src`,
    so re-planning captured text afterwards asks a different question.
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

    # Planned afterwards, one *fresh* connection per distinct statement: a merge
    # statement refers to temp tables that only exist inside its transaction, and
    # planning on a connection that has already run part of the merge returns
    # unrelated plans (measured — it was reporting the rollup statements' plans).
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
        conn.execute("ATTACH DATABASE ? AS src", (str(source),))
        conn.execute(
            "CREATE TEMP TABLE IF NOT EXISTS _id_map ("
            " table_name TEXT, source_id TEXT, target_id TEXT,"
            " PRIMARY KEY (table_name, source_id))"
        )
        conn.execute(
            "CREATE TEMP TABLE IF NOT EXISTS _eligible_convs (conversation_id TEXT PRIMARY KEY)"
        )
        conn.execute("CREATE TEMP TABLE IF NOT EXISTS _fts_scope (id TEXT PRIMARY KEY)")
        # The merge fills this with the conversations it is indexing; an *empty*
        # scope makes the plan a different question (the IN-subquery becomes a
        # filter over a full scan of `events`), which is not what the merge runs.
        conn.execute("INSERT OR IGNORE INTO _fts_scope SELECT id FROM main.conversations")
        try:
            return [row[-1] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}")]
        except sqlite3.Error as exc:  # pragma: no cover - defensive
            return [f"unplannable: {exc}"]
    finally:
        conn.close()


def _relations(sql: str) -> dict[str, tuple[str, str]]:
    """alias (or bare name) -> (schema, table) for the FROM/JOIN items in `sql`."""
    found: dict[str, tuple[str, str]] = {}
    for match in re.finditer(
        r"\b(?:FROM|JOIN)\s+(?:(src|main)\s*\.\s*)?([A-Za-z_]\w*)"
        r"(?:\s+(?:AS\s+)?([A-Za-z_]\w*))?",
        sql,
        re.I,
    ):
        schema, table, alias = match.group(1), match.group(2), match.group(3)
        if alias and alias.upper() in {
            "ON", "USING", "WHERE", "LEFT", "JOIN", "CROSS", "INNER", "GROUP", "ORDER",
            "LIMIT", "SELECT", "AND", "OUTER", "NATURAL", "UNION", "AS",
        }:
            alias = None
        found[(alias or table).lower()] = (schema.lower() if schema else "", table.lower())
    return found


def _main_scans(sql: str, plan: list[str]) -> list[str]:
    """Plan lines that SCAN a relation this module treats as corpus-sized."""
    relations = _relations(sql)
    src_tables = {table for schema, table in relations.values() if schema == "src"}
    scans: list[str] = []
    for line in plan:
        if not line.upper().startswith("SCAN"):
            continue
        item = _PAREN.sub("", line[4:]).strip().split()[0].rstrip(",").lower()
        if item in {"(", "constant", "row", "1"} or item.isdigit():
            continue
        schema, table = relations.get(item, ("main", item))
        if table == _FTS_EXEMPT or schema == "src":
            continue
        if schema == "" and table in src_tables and f"main.{table}" not in sql.lower():
            # An un-aliased `src.x` prints bare, exactly like a `main.x` would; a
            # statement that references both without aliases would be ambiguous
            # here, and is treated as main (the conservative reading).
            continue
        if table in _CORPUS_TABLES:
            scans.append(f"{line}  [{' '.join(sql.split())[:90]}]")
    return scans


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
    """The prune is a scan of the whole index, so it may only run when it must."""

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
