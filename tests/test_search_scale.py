"""What a search costs, and what it must not start costing.

S8a's measurements are in `docs/dev/perf-campaign-state.md`. Three claims are
pinned here, because each is a *shape* rather than a timing:

* **The recall path reads one content row per hit it returns**, not one per match
  (`TestRecall`). `GROUP BY conversation_id ORDER BY MIN(rank)` reads the
  UNINDEXED `conversation_id` of *every* match — i.e. the content shadow table for
  the matched slice — 1.3 s cold and 11,587 statements for a common two-token
  query on the production anchor, against 147 ms and 6,132 for the same ranking
  paged. Order and distinctness are identical, which the oracle below checks.
* **Our own statements do not grow with the corpus or with `n`**
  (`TestStatementCounts`). FTS5's ranking statements do grow — with the number of
  *matching rows*, which is the query's selectivity, not the database size, and
  which is the floor for exact bm25: it scores every candidate and each score needs
  the document length. No plan scan is allowed to hide behind that.
* **No statement of ours scans a corpus table** (`TestPlans`), with one stated
  exception that is this slice's recorded follow-up.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from _plans import _main_scans
from conftest import make_db
from siftd.api.search import search_view
from siftd.storage.fts import fts5_recall_details
from siftd.storage.sqlite import open_database

TERM = "needle"
RARE = "zeugma"


def _corpus(path, n: int) -> Path:
    """`n` conversations, every one of them matching TERM, with a built FTS index."""
    from siftd.storage.fts import rebuild_fts_index

    # Distinct term frequencies, so bm25 ranks are distinct and an ordering
    # comparison means something (identical documents tie, and ties are the
    # engine's to break).
    make_db(path, conversations=[
        {"external_id": f"c{i}", "prompt_text": " ".join([TERM] * (i + 1)),
         "response_text": f"answer {i}"}
        for i in range(n)
    ])
    conn = open_database(path)
    try:
        rebuild_fts_index(conn, commit=True)
    finally:
        conn.close()
    return path


@pytest.fixture
def small(tmp_path):
    return _corpus(tmp_path / "small.db", 8)


@pytest.fixture
def large(tmp_path):
    return _corpus(tmp_path / "large.db", 40)


class _Captured:
    """Statements a call issues, split into ours and FTS5's internal shadow reads."""

    def __init__(self) -> None:
        self.all: list[str] = []
        self._connect = sqlite3.connect

    def __enter__(self):
        outer = self

        def connect(*args, **kw):  # type: ignore[no-untyped-def]
            conn = outer._connect(*args, **kw)
            conn.set_trace_callback(outer.all.append)
            return conn

        sqlite3.connect = connect  # type: ignore[assignment]
        return self

    def __exit__(self, *exc: object) -> None:
        sqlite3.connect = self._connect  # type: ignore[assignment]

    @property
    def internal(self) -> list[str]:
        """FTS5's own statements: the trace callback reports them comment-prefixed."""
        return [s for s in self.all if s.lstrip().startswith("--")]

    @property
    def ours(self) -> list[str]:
        return [s for s in self.all if not s.lstrip().startswith("--")]


class TestRecall:
    def test_the_paged_recall_matches_the_grouped_oracle(self, small):
        """Same conversations, same order, same distinctness — the shape changed only."""
        expected: list[str] = []
        conn = open_database(small, read_only=True)
        try:
            for row in conn.execute(
                """
                SELECT conversation_id FROM content_fts
                WHERE content_fts MATCH ?
                GROUP BY conversation_id
                ORDER BY MIN(rank)
                LIMIT 40
                """,
                (TERM,),
            ):
                expected.append(row["conversation_id"])
            got = fts5_recall_details(conn, TERM, limit=40)
        finally:
            conn.close()
        assert got.conversation_ids == expected, (
            "the paged recall changed the order or the set the grouped query produced"
        )
        assert len(got.conversation_ids) == len(set(got.conversation_ids))
        # 8 conversations is below min_and_hits (10), so the AND pass is extended
        # by the OR fallback — which must produce the same kind of answer.
        assert got.mode in ("and", "or")

    def test_the_limit_is_respected_and_conversations_are_distinct(self, small):
        conn = open_database(small, read_only=True)
        try:
            got = fts5_recall_details(conn, TERM, limit=3)
        finally:
            conn.close()
        assert len(got.conversation_ids) == 3
        assert len(set(got.conversation_ids)) == 3

    def test_a_query_that_matches_nothing_says_so(self, small):
        conn = open_database(small, read_only=True)
        try:
            got = fts5_recall_details(conn, RARE, limit=40)
        finally:
            conn.close()
        assert got.conversation_ids == []
        assert got.mode == "none"


class TestStatementCounts:
    """Our statements are a function of the result, not of the corpus."""

    def _search(self, db, n: int) -> _Captured:
        # One untraced search first: a first search on a fresh database also runs
        # the create-if-missing write-open (S2a/S6a/S7 tables, triggers, the tool
        # seed), which is ~250 statements that have nothing to do with searching.
        search_view(TERM, db_path=db, n=1, mode="fts")
        with _Captured() as captured:
            search_view(TERM, db_path=db, n=n, mode="fts")
        return captured

    def test_our_statements_do_not_grow_with_the_corpus(self, small, large):
        small_capture = self._search(small, 5)
        large_capture = self._search(large, 5)
        assert len(small_capture.ours) == len(large_capture.ours), (
            f"{len(small_capture.ours)} statements over 8 conversations, "
            f"{len(large_capture.ours)} over 40"
        )

    def test_our_statements_grow_with_n_at_a_bounded_slope(self, small):
        """Per-result work is O(results) at worst, never per corpus row.

        A chunk's fold reads its conversation's events once (`_Folds`), so a search
        returning 20 distinct conversations can cost more statements than one
        returning 5. What must not happen is a slope that is really "corpus": a
        handful per result, not one per stored conversation.
        """
        five = self._search(small, 5)
        twenty = self._search(small, 20)
        growth = len(twenty.ours) - len(five.ours)
        assert growth <= (20 - 5) * 6, (
            f"{len(five.ours)} statements for n=5, {len(twenty.ours)} for n=20 "
            f"({growth} for {20 - 5} more results)"
        )

    def test_fts5_ranking_is_bounded_by_the_matches(self, small):
        """One statement per *match*, from FTS5's bm25, not one per returned hit.

        The bound is `matches + a constant` for the segment/configuration reads and
        the content rows of the returned page. If this ever becomes one per
        *corpus* row, the query lost its `MATCH` constraint; if it becomes one per
        *returned hit*, someone reintroduced a per-hit loop on top.
        """
        conn = open_database(small, read_only=True)
        try:
            matches = conn.execute(
                "SELECT COUNT(*) FROM content_fts WHERE content_fts MATCH ?", (TERM,)
            ).fetchone()[0]
        finally:
            conn.close()
        captured = self._search(small, 10)
        assert matches > 0
        assert len(captured.internal) <= matches + 400, (
            f"{len(captured.internal)} FTS5 statements for {matches} matches"
        )


class TestPlans:
    def test_no_statement_of_ours_scans_a_corpus_table(self, small):
        captured = self._search_and_plan(small)
        bad: list[str] = []
        for sql, lines in captured:
            bad.extend(_main_scans(sql, lines, exempt=frozenset({"conversations"})))
        assert not bad, "corpus-sized scans in a search:\n" + "\n".join(bad)

    def test_the_exemption_is_the_one_recorded_scan(self, small):
        """`conversations` is exempt for one statement, and it is the known one.

        The derivative-tag default resolves to "every conversation except these",
        so the search path materialises the whole conversation id set (20,668 ids,
        one `SCAN conversations`, ~12 ms on the production anchor) to exclude a few
        hundred. Removing it means passing an *exclusion* through `resolve_candidates`
        into the vector path's `conversation_ids` argument, which is an include-set;
        that is S8a's recorded follow-up, and this test is here so the exemption
        cannot quietly become two.
        """
        found = [
            (sql, line)
            for sql, lines in self._search_and_plan(small)
            for line in _main_scans(sql, lines)
        ]
        assert len(found) == 1, f"expected exactly one corpus scan, got {found}"
        assert "NOT IN" in " ".join(found[0][0].split()), found[0][0]

    @staticmethod
    def _search_and_plan(db: Path) -> list[tuple[str, list[str]]]:
        with _Captured() as captured:
            search_view(TERM, db_path=db, n=10, mode="fts")
        plans: list[tuple[str, list[str]]] = []
        seen: set[str] = set()
        conn = sqlite3.connect(db)
        try:
            for sql in captured.ours:
                text = " ".join(sql.split())
                if text in seen:
                    continue
                seen.add(text)
                if sql.lstrip().upper().startswith(
                    ("BEGIN", "COMMIT", "PRAGMA", "CREATE", "DROP", "ATTACH", "DETACH")
                ):
                    continue
                plans.append((sql, [row[-1] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}")]))
        finally:
            conn.close()
        assert plans, "the search ran no plannable statements"
        return plans
