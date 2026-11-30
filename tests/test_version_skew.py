"""Slices travel between releases, so a merge may not assume anything about them.

The deployment skews on purpose: the server tracks `main` (its container is built
on every push), while the client machines update from release tags. So a server
regularly receives slices built by an *older* client — databases with no
``derived_state`` and no ``planner_stats`` table at all — and, after a client
upgrade, a slice that does carry ``derived_state`` with its own clean flags.

Neither flag says anything about the *receiving* database: they describe the
sender's tier. These tests pin the two halves of that: what a slice carries, and
that a merge recomputes the target's tier regardless of what arrived.
"""

import sqlite3

from conftest import make_db

from siftd.api.merge import merge_database
from siftd.api.receive import receive_database
from siftd.api.slice import slice_database
from siftd.storage.derived_state import ROLLUPS, is_dirty
from siftd.storage.usage_rollup import rollup_sync_status


def _tables(db) -> set[str]:
    conn = sqlite3.connect(str(db))
    try:
        return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


def _strip_derived_tier(db) -> None:
    """Make ``db`` look like a slice built by the last release (0.14.0)."""
    conn = sqlite3.connect(str(db))
    try:
        conn.execute("DROP TABLE IF EXISTS derived_state")
        conn.execute("DROP TABLE IF EXISTS planner_stats")
        conn.commit()
    finally:
        conn.close()


def _assert_tier_describes_content(db) -> None:
    conn = sqlite3.connect(str(db))
    try:
        status = rollup_sync_status(conn)
        assert status.stats_rows == status.conversations
        assert status.rollup_rows == status.responses
    finally:
        conn.close()


class TestWhatASliceCarries:
    def test_a_slice_carries_the_data_and_no_planner_state(self, tmp_path):
        """`planner_statistics` are the sender's; sending them would only mislead.

        A slice is a fresh database built from the schema, so it gets the
        derived-tier tables that `create_empty_database` writes — but a receiver
        must never adopt its own statistics from them.
        """
        source = make_db(tmp_path / "source.db", conversations=[{"external_id": "c1"}])
        target = tmp_path / "slice.db"
        slice_database(source, target)

        tables = _tables(target)
        assert "planner_stats" not in tables
        if "derived_state" in tables:
            conn = sqlite3.connect(str(target))
            try:
                rows = conn.execute("SELECT name, dirty FROM derived_state").fetchall()
            finally:
                conn.close()
            assert all(dirty == 0 for _name, dirty in rows), (
                "a slice is not a write in progress: it cannot ship a dirty flag"
            )

    def test_a_slice_built_by_an_older_client_has_no_derived_tables(self, tmp_path):
        """The shape that actually arrives from a 0.14.0 client."""
        source = make_db(tmp_path / "source.db", conversations=[{"external_id": "c1"}])
        _strip_derived_tier(source)

        tables = _tables(source)
        assert "derived_state" not in tables
        assert "planner_stats" not in tables


class TestMergingASliceFromAnotherRelease:
    def test_an_older_slice_merges_with_honest_flags(self, tmp_path):
        target = make_db(tmp_path / "target.db", conversations=[{"external_id": "local"}])
        source = make_db(tmp_path / "source.db", conversations=[{"external_id": "remote"}])
        _strip_derived_tier(source)

        result = receive_database(source, target)

        assert result["status"] == "merged"
        _assert_tier_describes_content(target)
        conn = sqlite3.connect(str(target))
        try:
            assert is_dirty(conn, ROLLUPS) is False
        finally:
            conn.close()

    def test_a_slice_with_clean_flags_does_not_describe_the_target(self, tmp_path):
        """The incoming flag is about the sender's tier, never the receiver's.

        A HEAD client's slice says `clean` — true of the slice, which was built in
        one pass. If a merge trusted it, the target would keep a tier that has never
        heard of the conversations that just arrived.
        """
        target = make_db(tmp_path / "target.db", conversations=[{"external_id": "local"}])
        source = make_db(tmp_path / "source.db", conversations=[{"external_id": "remote"}])
        slice_db = tmp_path / "slice.db"
        slice_database(source, slice_db)

        conn = sqlite3.connect(str(slice_db))
        try:
            flags = conn.execute("SELECT dirty FROM derived_state").fetchall()
        finally:
            conn.close()
        assert flags and all(dirty == 0 for (dirty,) in flags), (
            "the slice should arrive claiming a settled tier"
        )

        merge_database(target, slice_db)

        _assert_tier_describes_content(target)
        conn = sqlite3.connect(str(target))
        try:
            conversations = conn.execute("SELECT count(*) FROM conversations").fetchone()[0]
            stats_rows = conn.execute("SELECT count(*) FROM conversation_stats").fetchone()[0]
        finally:
            conn.close()
        assert conversations == 2, "the merge did not write the conversation at all"
        assert stats_rows == 2, "the target's tier never heard about the incoming conversation"
