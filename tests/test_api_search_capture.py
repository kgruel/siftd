"""Search-log capture at the api/search.py::search_view Operation (S2)."""

import sqlite3

import pytest

from siftd.api.search import search_view
from siftd.storage.search_log import has_search_log_table
from siftd.storage.sqlite import open_database


def _events(test_db):
    conn = open_database(test_db, read_only=True)
    try:
        assert has_search_log_table(conn)
        return conn.execute("SELECT * FROM search_events ORDER BY id").fetchall()
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _logging_on(monkeypatch):
    """Capture is opt-in (`search.log`, default false) — these tests exercise it."""
    monkeypatch.setattr("siftd.config.get_search_log_enabled", lambda: True)


@pytest.fixture(autouse=True)
def _fts_ready(test_db):
    """These tests need FTS-searchable content — test_db's fixture data isn't
    guaranteed to be indexed yet."""
    from siftd.storage.fts import rebuild_fts_index

    conn = open_database(test_db, read_only=False)
    try:
        rebuild_fts_index(conn)
        conn.commit()
    finally:
        conn.close()


class TestCaptureOnFtsSearch:
    def test_records_one_row_with_fingerprint(self, test_db):
        sv = search_view("Python", db_path=test_db, mode="fts")
        assert sv.results  # sanity: the search actually found something

        rows = _events(test_db)
        assert len(rows) == 1
        row = rows[0]
        assert row["query"] == "Python"
        assert row["fp_mode"] == "fts"
        assert row["executed_mode"] == "fts"
        assert row["fp_strategy"] == "fts"
        assert row["fp_backend"] is None
        assert row["result_count"] == len(sv.results)
        assert row["issuer"] in ("cli", "agent")  # session-registration-derived (OJ-7)

    def test_empty_query_facet_search_records_nothing(self, test_db):
        # No query text, no tag facet → falls through the engine as usual, but
        # with q='' there is nothing for the capture path to key on (OJ-6).
        search_view("", db_path=test_db, mode="fts")
        assert _events(test_db) == []

    def test_zero_results_still_captured(self, test_db):
        search_view("zzznonexistentqueryzzz", db_path=test_db, mode="fts")
        rows = _events(test_db)
        assert len(rows) == 1
        assert rows[0]["result_count"] == 0

    def test_opt_out_disables_capture(self, test_db, monkeypatch):
        monkeypatch.setattr("siftd.config.get_search_log_enabled", lambda: False)
        search_view("Python", db_path=test_db, mode="fts")
        assert _events(test_db) == []

    def test_capture_failure_never_fails_the_search(self, test_db, monkeypatch):
        def _boom(*a, **k):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr("siftd.storage.search_log.record_search", _boom)
        sv = search_view("Python", db_path=test_db, mode="fts")
        assert sv.results  # the search itself still succeeded
        assert _events(test_db) == []

    def test_web_issuer_override(self, test_db):
        search_view("Python", db_path=test_db, mode="fts", issuer="web")
        rows = _events(test_db)
        assert rows[0]["issuer"] == "web"

    def test_env_issuer_overrides_everything(self, test_db, monkeypatch):
        monkeypatch.setenv("SIFTD_ISSUER", "agent")
        search_view("Python", db_path=test_db, mode="fts", issuer="web")
        rows = _events(test_db)
        assert rows[0]["issuer"] == "agent"


class TestCaptureIsLean:
    """A logged search is one insert on its own connection, not a write-open.

    Logging is opt-in, but a user who turns it on should not pay ~250 statements and
    a write lock — contended with pushes on a server — for each search.
    """

    def test_a_logged_search_does_not_take_a_write_open(self, test_db, monkeypatch):
        import siftd.storage.sqlite as sq

        seen = []
        real = sq.open_database

        def spy(path, **kwargs):
            seen.append(bool(kwargs.get("read_only")))
            return real(path, **kwargs)

        monkeypatch.setattr(sq, "open_database", spy)
        search_view("zzznonexistentqueryzzz", db_path=test_db, mode="fts")
        assert seen.count(False) == 0, f"the capture took a write open: {seen}"
        assert len(_events(test_db)) == 1

    def test_a_logged_search_issues_a_handful_of_statements(self, test_db, monkeypatch):
        import siftd.storage.search_log as sl

        statements = []
        real = sl.capture_connection

        def spy(db_path, **kwargs):
            conn, needs = real(db_path, **kwargs)
            conn.set_trace_callback(statements.append)
            return conn, needs

        monkeypatch.setattr(sl, "capture_connection", spy)
        search_view("zzznonexistentqueryzzz", db_path=test_db, mode="fts")
        assert len(statements) <= 6, f"capture statements: {statements}"
        assert any("insert into search_events" in s.lower() for s in statements)

    def test_the_fallback_is_a_full_open_when_the_table_is_absent(self, tmp_path, monkeypatch):
        """A database this build has never written still gets its tables made."""
        from conftest import make_db

        path = tmp_path / "fresh.db"
        make_db(path, conversations=[{"external_id": "c1", "prompt_text": "x", "response_text": "y"}])
        import sqlite3

        conn = sqlite3.connect(str(path))
        conn.execute("DROP TABLE search_events")
        conn.commit()
        conn.close()

        search_view("x", db_path=path, mode="fts")
        assert has_search_log_table(open_database(path, read_only=True))
        assert len(_events(path)) == 1
