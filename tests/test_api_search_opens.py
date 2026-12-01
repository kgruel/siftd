"""Opened-signal linkage at api/conversations.py::get_conversation (S3)."""

import pytest
from painted import Fidelity

from siftd.api.conversations import get_conversation
from siftd.storage.search_log import SearchEventFingerprint, record_search
from siftd.storage.sqlite import open_database


@pytest.fixture(autouse=True)
def _logging_on(monkeypatch):
    """Capture is opt-in (`search.log`, default false) — these tests exercise it."""
    monkeypatch.setattr("siftd.config.get_search_log_enabled", lambda: True)


def _seed_search(test_db, *, result_ids, session_id=None, owner=""):
    conn = open_database(test_db, read_only=False)
    try:
        sid = record_search(
            conn, query="python", issuer="cli", fingerprint=SearchEventFingerprint(),
            executed_mode="fts", result_ids=result_ids, result_count=len(result_ids),
            session_id=session_id, owner=owner, commit=True,
        )
        return sid
    finally:
        conn.close()


def _opens(test_db):
    conn = open_database(test_db, read_only=True)
    try:
        return conn.execute("SELECT * FROM search_opens ORDER BY id").fetchall()
    finally:
        conn.close()


def _conv_id(test_db, external_id):
    conn = open_database(test_db, read_only=True)
    try:
        return conn.execute(
            "SELECT id FROM conversations WHERE external_id = ?", (external_id,)
        ).fetchone()["id"]
    finally:
        conn.close()


class TestWebClickLinkage:
    def test_precise_search_event_id_records_open(self, test_db):
        conv2 = _conv_id(test_db, "conv2")
        sid = _seed_search(test_db, result_ids=[conv2])

        get_conversation(conv2, fidelity=Fidelity(depth=1), db_path=test_db, search_event_id=sid)

        opens = _opens(test_db)
        assert len(opens) == 1
        assert opens[0]["search_event_id"] == sid
        assert opens[0]["conversation_id"] == conv2
        assert opens[0]["rank"] == 1
        assert opens[0]["surface"] == "web-click"

    def test_cross_owner_search_event_id_records_nothing_in_auth_mode(self, test_db):
        # AUTH MODE (owner is a string — serve always passes the token sub):
        # a search owned by someone else must not be bindable by this caller's
        # click, even if they supply its (guessed/leaked) event id. Exercised
        # via _capture_open directly because get_conversation's owner-scoped
        # resolution would reject the conversation read first.
        from siftd.api.conversations import _capture_open

        conv2 = _conv_id(test_db, "conv2")
        sid = _seed_search(test_db, result_ids=[conv2], owner="victim")

        _capture_open(conv2, db=test_db, owner="attacker", search_event_id=sid)

        assert _opens(test_db) == []

    def test_nonexistent_search_event_id_records_nothing(self, test_db):
        conv2 = _conv_id(test_db, "conv2")

        get_conversation(
            conv2, fidelity=Fidelity(depth=1), db_path=test_db,
            search_event_id="01BOGUSNONEXISTENTEVENTID00",
        )

        assert _opens(test_db) == []

    def test_unauth_owner_facet_search_open_records(self, test_db):
        # NO-AUTH REGIME (owner=None — serve with auth disabled, single-user):
        # a search captured with the ADVISORY owner facet (owner='x' rode the
        # /query capture) must still link when the folio open resolves no
        # owner. The result-membership gate replaces the owner predicate.
        conv2 = _conv_id(test_db, "conv2")
        sid = _seed_search(test_db, result_ids=[conv2], owner="facet-x")

        get_conversation(
            conv2, fidelity=Fidelity(depth=1), db_path=test_db, search_event_id=sid,
        )

        opens = _opens(test_db)
        assert len(opens) == 1
        assert opens[0]["search_event_id"] == sid
        assert opens[0]["rank"] == 1
        assert opens[0]["surface"] == "web-click"

    def test_unauth_open_requires_result_membership(self, test_db):
        # NO-AUTH REGIME: without the owner predicate, result-membership is the
        # remaining integrity gate — an event id whose search never surfaced
        # this conversation records nothing.
        conv1 = _conv_id(test_db, "conv1")
        conv2 = _conv_id(test_db, "conv2")
        sid = _seed_search(test_db, result_ids=[conv2], owner="facet-x")

        get_conversation(
            conv1, fidelity=Fidelity(depth=1), db_path=test_db, search_event_id=sid,
        )

        assert _opens(test_db) == []


class TestCliHeuristicLinkage:
    def test_binds_to_recent_search_containing_the_id(self, test_db):
        conv2 = _conv_id(test_db, "conv2")
        sid = _seed_search(test_db, result_ids=[conv2])

        get_conversation(conv2, fidelity=Fidelity(depth=1), db_path=test_db)

        opens = _opens(test_db)
        assert len(opens) == 1
        assert opens[0]["search_event_id"] == sid
        assert opens[0]["surface"] == "cli-heuristic"

    def test_unrelated_open_records_nothing(self, test_db):
        conv1 = _conv_id(test_db, "conv1")
        conv2 = _conv_id(test_db, "conv2")
        _seed_search(test_db, result_ids=[conv2])  # conv1 not in this search's results

        get_conversation(conv1, fidelity=Fidelity(depth=1), db_path=test_db)

        assert _opens(test_db) == []

    def test_no_prior_search_records_nothing(self, test_db):
        conv1 = _conv_id(test_db, "conv1")
        get_conversation(conv1, fidelity=Fidelity(depth=1), db_path=test_db)
        assert _opens(test_db) == []


class TestCaptureDoesNotWriteOnTheReadPath:
    """The opened-signal capture may not turn a detail view into a write.

    A write-open runs migration checks, reader/writer pragmas and the pricing
    bootstrap - ~320 statements - and `siftd show` used to pay it before it knew
    whether there was anything to record. The lookups are reads; only the final
    record_open mutates.
    """

    def _opens_with(self, test_db, monkeypatch):
        import siftd.storage.sqlite as sq

        seen = []
        real = sq.open_database

        def spy(path, **kwargs):
            seen.append(bool(kwargs.get("read_only")))
            return real(path, **kwargs)

        monkeypatch.setattr(sq, "open_database", spy)
        return seen

    def test_nothing_to_link_never_opens_for_write(self, test_db, monkeypatch):
        seen = self._opens_with(test_db, monkeypatch)
        get_conversation(_conv_id(test_db, "conv1"), db_path=test_db, fidelity=Fidelity())
        assert seen, "expected the detail view to open the database"
        assert all(seen), f"read path took a write connection: {seen}"

    def test_linked_open_writes_once_without_a_write_open(self, test_db, monkeypatch):
        """One row, on the lean connection — not the ~320-statement write-open.

        The lean path is `capture_connection`: a plain connection, `busy_timeout 0`,
        one insert. A write-open here would pay the create-if-missing chain on a
        detail view, which is the cost this class exists to refuse.
        """
        conv = _conv_id(test_db, "conv1")
        sid = _seed_search(test_db, result_ids=[conv], session_id="sess-1")
        monkeypatch.setenv("SIFTD_SESSION_ID", "sess-1")
        seen = self._opens_with(test_db, monkeypatch)
        statements = []

        import siftd.storage.search_log as sl

        real = sl.capture_connection

        def spy(db_path, **kwargs):
            conn, needs = real(db_path, **kwargs)
            conn.set_trace_callback(statements.append)
            return conn, needs

        monkeypatch.setattr(sl, "capture_connection", spy)
        get_conversation(conv, db_path=test_db, fidelity=Fidelity(), search_event_id=sid)
        assert seen.count(False) == 0, f"a write open crept back in: {seen}"
        assert len(_opens(test_db)) == 1
        # One probe for the table, one insert, one commit. Not a few hundred.
        assert len(statements) <= 6, f"the capture is not lean any more: {statements}"


class TestRunQueryFileStaysReadOnly:
    def test_never_opens_for_write(self, test_db, monkeypatch):
        """A user query file is arbitrary SQL; mode=ro enforces that, query_only
        only asked. It is also cheaper: no migration/pricing bootstrap."""
        import siftd.api.conversations as conv_api

        seen = []
        real = conv_api.open_database

        def spy(path, **kwargs):
            seen.append(bool(kwargs.get("read_only")))
            return real(path, **kwargs)

        monkeypatch.setattr(conv_api, "open_database", spy)
        from siftd.api.conversations import run_query_file
        monkeypatch.setattr(
            "siftd.api.conversations._read_builtin_query",
            lambda name: "SELECT count(*) FROM conversations",
        )
        result = run_query_file("count-all", db_path=test_db)
        assert seen == [True], f"query file took a write connection: {seen}"
        assert result.rows == [[2]]
