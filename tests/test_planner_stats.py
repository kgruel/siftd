"""Planner statistics are a maintained state, not something a user has to ask for (#80).

With no ``sqlite_stat1`` SQLite picks join order from defaults, and for the
replacement snapshot's event-tag join that meant driving from every event-kind
tag assignment in the database instead of one conversation's events. These
tests pin that the write paths which change the corpus's size leave stats
behind, and that stats are what flip that plan.
"""

import logging
import sqlite3

from conftest import make_db

from siftd.api.database import refresh_planner_stats_after_write

from siftd.api.receive import receive_database
from siftd.storage.sqlite import open_database, refresh_planner_stats
from siftd.storage.tags import apply_tag, get_or_create_tag

# The snapshot query from storage/replacement.py, with its CROSS JOIN pin
# removed: what the planner chooses on its own.
_UNPINNED_SNAPSHOT = """
    SELECT ta.target_kind, e.kind, e.external_id, ta.tag_id, ta.applied_at
    FROM events e
    JOIN tag_assignments ta ON ta.target_id = e.id
    WHERE ta.target_kind IN ('prompt', 'response', 'tool_call') AND e.conversation_id = ?
"""


def _has_stats(conn) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_stat1'"
    ).fetchone() is not None


def _first_table(conn, conversation_id: str) -> str:
    detail = conn.execute(f"EXPLAIN QUERY PLAN {_UNPINNED_SNAPSHOT}", (conversation_id,)).fetchone()[3]
    return detail.split()[1]


def _tagged_corpus(path, n: int = 120):
    make_db(path, conversations=[{"external_id": f"c{i}"} for i in range(n)])
    conn = open_database(path)
    tag_id = get_or_create_tag(conn, "t")
    for (event_id,) in conn.execute("SELECT id FROM events WHERE kind = 'prompt'").fetchall():
        apply_tag(conn, "prompt", event_id, tag_id)
    conn.commit()
    return conn


def test_stats_flip_the_unpinned_snapshot_join(tmp_path):
    conn = _tagged_corpus(tmp_path / "t.db")
    conv = conn.execute("SELECT id FROM conversations LIMIT 1").fetchone()[0]

    assert not _has_stats(conn)
    assert _first_table(conn, conv) == "ta", "the statless plan this guards against"

    refresh_planner_stats(conn, commit=True)

    assert _has_stats(conn)
    assert _first_table(conn, conv) == "e"
    conn.close()


def test_refresh_with_existing_stats_is_safe_to_repeat(tmp_path):
    conn = _tagged_corpus(tmp_path / "t.db", n=10)
    refresh_planner_stats(conn, commit=True)
    before = conn.execute("SELECT COUNT(*) FROM sqlite_stat1").fetchone()[0]
    refresh_planner_stats(conn, commit=True)
    refresh_planner_stats(conn, full=True, commit=True)
    assert conn.execute("SELECT COUNT(*) FROM sqlite_stat1").fetchone()[0] >= before > 0
    assert not conn.in_transaction
    conn.close()


def test_merge_leaves_stats(tmp_path):
    """A receive-only server grows by merges alone."""
    target = make_db(tmp_path / "target.db", conversations=[{"external_id": "a"}])
    source = make_db(tmp_path / "source.db", conversations=[{"external_id": "b"}])
    conn = open_database(target, read_only=True)
    assert not _has_stats(conn)
    conn.close()

    assert receive_database(source, target)["status"] == "merged"

    conn = open_database(target, read_only=True)
    assert _has_stats(conn)
    conn.close()


def test_receive_create_leaves_stats(tmp_path):
    source = make_db(tmp_path / "source.db", conversations=[{"external_id": "b"}])
    target = tmp_path / "fresh.db"

    assert receive_database(source, target)["status"] == "created"

    conn = open_database(target, read_only=True)
    assert _has_stats(conn)
    conn.close()


def test_fresh_connection_gets_stats(tmp_path):
    """Stats are ensured by the refresh itself, not by whatever the connection
    happened to query (which is all ``PRAGMA optimize`` can see on an old
    SQLite, and it never analyzes a table it has not seen stats for)."""
    _tagged_corpus(tmp_path / "t.db", n=10).close()

    conn = open_database(tmp_path / "t.db")
    refresh_planner_stats(conn, commit=True)
    assert conn.execute("SELECT COUNT(*) FROM sqlite_stat1 WHERE tbl = 'tag_assignments'").fetchone()[0]
    conn.close()


def test_table_empty_at_first_refresh_is_analyzed_once_it_grows(tmp_path):
    """A table that was empty at the first refresh records no statistics, so it
    stays in the "missing stats" set and is analyzed on the run after it gains
    rows — however little the file grew."""
    conn = open_database(tmp_path / "t.db")
    refresh_planner_stats(conn, commit=True)
    assert not conn.execute("SELECT 1 FROM sqlite_stat1 WHERE tbl = 'tags'").fetchone()

    for i in range(50):
        get_or_create_tag(conn, f"tag-{i}")
    conn.commit()
    refresh_planner_stats(conn, commit=True)

    assert conn.execute("SELECT 1 FROM sqlite_stat1 WHERE tbl = 'tags'").fetchone()
    conn.close()


def test_write_path_refresh_is_best_effort(tmp_path, caplog):
    """The write has already committed; a stats failure must not turn it into an error."""
    conn = sqlite3.connect(tmp_path / "t.db")
    conn.close()  # any further use raises sqlite3.ProgrammingError

    with caplog.at_level(logging.WARNING):
        refresh_planner_stats_after_write(conn)

    assert "Planner statistics not refreshed" in caplog.text


# --- the refresh schedule: O(1) checks, O(corpus) ANALYZE only when warranted ---


def _analyzed_statements(conn):
    """Wrap the connection so a test can see which statements a refresh ran."""
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    return seen


def test_an_unchanged_database_is_not_analyzed(tmp_path):
    """The whole point: a write path that changed nothing must not pay O(corpus)."""
    conn = _tagged_corpus(tmp_path / "t.db", n=10)
    assert refresh_planner_stats(conn, commit=True) is True  # first time: no marker

    seen = _analyzed_statements(conn)
    assert refresh_planner_stats(conn, commit=True) is False
    conn.set_trace_callback(None)
    assert not [sql for sql in seen if sql.strip().upper().startswith("ANALYZE")], seen
    conn.close()


def test_growth_past_the_threshold_reanalyzes(tmp_path):
    conn = _tagged_corpus(tmp_path / "t.db", n=10)
    refresh_planner_stats(conn, commit=True)
    before = conn.execute("SELECT pages FROM planner_stats").fetchone()[0]

    # Grow the file well past _PLANNER_GROWTH_SHARE without touching statistics.
    conn.execute("CREATE TABLE ballast (pad BLOB)")
    conn.executemany(
        "INSERT INTO ballast VALUES (?)", [(b"x" * 4096,) for _ in range(before * 4)],
    )
    conn.commit()
    assert conn.execute("PRAGMA page_count").fetchone()[0] > before * 1.10

    assert refresh_planner_stats(conn, commit=True) is True
    assert conn.execute("SELECT pages FROM planner_stats").fetchone()[0] > before
    conn.close()


def test_a_shrunken_file_reanalyzes(tmp_path):
    conn = _tagged_corpus(tmp_path / "t.db", n=10)
    refresh_planner_stats(conn, commit=True)
    # A vacuum (or a delete plus page reuse) can leave the file smaller than the
    # page count recorded at the last analyze.
    conn.execute("UPDATE planner_stats SET pages = pages * 4")
    conn.commit()
    assert refresh_planner_stats(conn, commit=True) is True
    conn.close()


def test_stats_older_than_the_floor_are_reanalyzed(tmp_path, monkeypatch):
    monkeypatch.setattr("siftd.storage.sqlite._PLANNER_MAX_AGE_S", -1)
    conn = _tagged_corpus(tmp_path / "t.db", n=10)
    refresh_planner_stats(conn, commit=True)
    assert refresh_planner_stats(conn, commit=True) is True
    conn.close()


def test_a_new_table_is_analyzed_alone_and_keeps_the_growth_baseline(tmp_path):
    conn = _tagged_corpus(tmp_path / "t.db", n=10)
    refresh_planner_stats(conn, commit=True)
    pages = conn.execute("SELECT pages FROM planner_stats").fetchone()[0]

    conn.execute("CREATE TABLE brand_new (a TEXT)")
    conn.executemany("INSERT INTO brand_new VALUES (?)", [(f"v{i}",) for i in range(20)])
    conn.commit()
    assert not conn.execute("SELECT 1 FROM sqlite_stat1 WHERE tbl = 'brand_new'").fetchone()

    seen = _analyzed_statements(conn)
    assert refresh_planner_stats(conn, commit=True) is False
    conn.set_trace_callback(None)

    assert conn.execute("SELECT 1 FROM sqlite_stat1 WHERE tbl = 'brand_new'").fetchone()
    analyzed = [sql for sql in seen if sql.strip().upper().startswith("ANALYZE")]
    assert analyzed == ['ANALYZE "brand_new"']
    # A one-table repair must not reset the whole-schema baseline.
    assert conn.execute("SELECT pages FROM planner_stats").fetchone()[0] == pages
    conn.close()


def test_full_refresh_analyzes_everything_regardless(tmp_path, monkeypatch):
    monkeypatch.setattr("siftd.storage.sqlite._PLANNER_GROWTH_SHARE", 100.0)
    monkeypatch.setattr("siftd.storage.sqlite._PLANNER_MAX_AGE_S", 10**9)
    conn = _tagged_corpus(tmp_path / "t.db", n=10)
    refresh_planner_stats(conn, commit=True)
    assert refresh_planner_stats(conn, commit=True) is False

    seen = _analyzed_statements(conn)
    assert refresh_planner_stats(conn, full=True, commit=True) is True
    conn.set_trace_callback(None)
    assert [sql for sql in seen if sql.strip().upper() == "ANALYZE"]
    assert conn.execute("SELECT COUNT(*) FROM planner_stats").fetchone()[0] == 1
    conn.close()
