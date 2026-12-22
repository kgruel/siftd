"""Tests for siftd.api.ingest."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from siftd.api import ingest as ingest_api
from siftd.ingestion import IngestStats


@pytest.fixture(autouse=True)
def _no_planner_stats(monkeypatch):
    """Planner statistics are a real-connection concern (tests/test_planner_stats.py).

    Every test here stands a fake in for the ingestion connection, and the
    refresh reads a page count back off it.
    """
    monkeypatch.setattr(ingest_api, "refresh_planner_stats_after_write", lambda _conn: None)


class _FakeConn:
    """Stands in for the ingest connection; records the SQL run on it directly."""

    def __init__(self) -> None:
        self.closed = False
        self.executed: list[str] = []

    def execute(self, sql, *_args):
        self.executed.append(sql)
        return SimpleNamespace(fetchone=lambda: None)

    def commit(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def test_run_ingest_returns_result_without_warming_the_stats_cache(tmp_path, monkeypatch):
    db = tmp_path / "ingest.db"
    conn = _FakeConn()
    stats = IngestStats(files_found=2, files_ingested=1)

    monkeypatch.setattr(ingest_api, "create_database", lambda path: conn)
    monkeypatch.setattr(
        ingest_api,
        "load_all_adapters",
        lambda **_kw: [SimpleNamespace(name="claude_code", origin="builtin", module="mod:claude")],
    )
    monkeypatch.setattr(
        ingest_api,
        "ingest_all",
        lambda _conn, adapters, on_event=None, filter_binary=None, reparse=False, force=False: (
            stats if adapters == ["mod:claude"] else None
        ),
    )

    stats_calls = []
    monkeypatch.setattr(
        "siftd.api.stats.get_stats",
        lambda db_path, **_kw: stats_calls.append(db_path) or {"db": str(db_path)},
    )
    refreshed = []
    monkeypatch.setattr(
        ingest_api, "refresh_planner_stats_after_write", lambda conn: refreshed.append(conn),
    )

    result = ingest_api.run_ingest(db_path=db, adapter_names=["claude_code"])

    assert result.mode == "ingest"
    assert result.db_created is True
    assert result.adapters == ["claude_code"]
    assert result.scan_paths == []
    assert result.stats is stats
    assert result.elapsed_ms >= 0
    # Ingest does not sweep stats; readers compute on demand.
    assert stats_calls == []
    # The #80 hook still runs before the connection closes; what it analyzes —
    # and what it skips when nothing changed — is tests/test_planner_stats.py.
    assert refreshed == [conn]
    assert conn.closed is True


def test_run_ingest_with_scan_paths_wraps_adapters(tmp_path, monkeypatch):
    db = tmp_path / "ingest.db"
    conn = _FakeConn()
    stats = IngestStats(files_found=1)

    monkeypatch.setattr(ingest_api, "create_database", lambda path: conn)
    monkeypatch.setattr(
        ingest_api,
        "load_all_adapters",
        lambda **_kw: [SimpleNamespace(name="aider", origin="builtin", module="mod:aider")],
    )
    monkeypatch.setattr(
        ingest_api,
        "wrap_adapter_paths",
        lambda module, paths: f"wrapped:{module}:{','.join(paths)}",
    )

    seen = {}

    def _fake_ingest(_conn, adapters, on_event=None, filter_binary=None, reparse=False, force=False):
        seen["adapters"] = adapters
        return stats

    monkeypatch.setattr(ingest_api, "ingest_all", _fake_ingest)
    monkeypatch.setattr("siftd.api.stats.get_stats", lambda db_path, **_kw: {})

    result = ingest_api.run_ingest(db_path=db, scan_paths=["/logs"])

    assert seen["adapters"] == ["wrapped:mod:aider:/logs"]
    assert result.scan_paths == ["/logs"]


def test_run_ingest_unknown_adapter_raises_and_closes_connection(tmp_path, monkeypatch):
    db = tmp_path / "ingest.db"
    conn = _FakeConn()

    monkeypatch.setattr(ingest_api, "create_database", lambda path: conn)
    monkeypatch.setattr(
        ingest_api,
        "load_all_adapters",
        lambda **_kw: [SimpleNamespace(name="claude_code", origin="builtin", module="mod")],
    )

    with pytest.raises(ingest_api.AdapterSelectionError) as exc:
        ingest_api.run_ingest(db_path=db, adapter_names=["missing"])

    assert str(exc.value) == "No adapters matched: missing"
    assert conn.closed is True


def _fake_load_with_disabled(disabled_names, enabled_plugins):
    def _load(**kw):
        out = kw.get("disabled_out")
        if out is not None:
            out.extend(disabled_names)
        return enabled_plugins

    return _load


def test_run_ingest_skips_disabled_adapter_and_reports_it(tmp_path, monkeypatch):
    db = tmp_path / "ingest.db"
    conn = _FakeConn()
    stats = IngestStats(files_found=0)

    monkeypatch.setattr(ingest_api, "create_database", lambda path: conn)
    monkeypatch.setattr(
        ingest_api,
        "load_all_adapters",
        _fake_load_with_disabled(["aider"], [SimpleNamespace(name="claude_code", origin="builtin", module="mod:claude")]),
    )
    seen = {}

    def _fake_ingest(_conn, adapters, on_event=None, filter_binary=None, reparse=False, force=False):
        seen["adapters"] = adapters
        return stats

    monkeypatch.setattr(ingest_api, "ingest_all", _fake_ingest)
    monkeypatch.setattr("siftd.api.stats.get_stats", lambda db_path, **_kw: {})

    result = ingest_api.run_ingest(db_path=db)

    assert seen["adapters"] == ["mod:claude"]
    assert result.adapters == ["claude_code"]
    assert result.disabled_adapters == ["aider"]


def test_run_ingest_explicit_disabled_adapter_raises_with_hint(tmp_path, monkeypatch):
    db = tmp_path / "ingest.db"
    conn = _FakeConn()

    monkeypatch.setattr(ingest_api, "create_database", lambda path: conn)
    monkeypatch.setattr(
        ingest_api,
        "load_all_adapters",
        _fake_load_with_disabled(["aider"], [SimpleNamespace(name="claude_code", origin="builtin", module="mod:claude")]),
    )

    with pytest.raises(ingest_api.AdapterSelectionError) as exc:
        ingest_api.run_ingest(db_path=db, adapter_names=["aider"])

    assert exc.value.disabled == ["aider"]
    assert "disabled via config" in str(exc.value)
    assert conn.closed is True


def test_run_rebuild_fts_returns_result(tmp_path, monkeypatch):
    db = tmp_path / "ingest.db"
    conn = _FakeConn()
    calls = []

    monkeypatch.setattr(ingest_api, "create_database", lambda path: conn)
    monkeypatch.setattr(ingest_api, "rebuild_fts_index", lambda _conn: calls.append("rebuilt"))

    result = ingest_api.run_rebuild_fts(db_path=db)

    assert result.mode == "rebuild_fts"
    assert result.stats is None
    assert calls == ["rebuilt"]
    assert conn.closed is True


class TestIngestLock:
    """Concurrent ingests corrupt each other's bookkeeping, so they serialize.

    Two processes that both parse the same changed transcript both insert the
    same conversation; one loses the UNIQUE race (kgruel/siftd#29). The lock
    removes the race at the source, and a locked-out run is a quiet no-op —
    skipping is correct when an ingest of the same sources is already running.
    """

    @staticmethod
    def _wire(monkeypatch, stats):
        """Make run_ingest's body cheap: fake connection, one fake adapter."""
        conn = _FakeConn()
        monkeypatch.setattr(ingest_api, "create_database", lambda path: conn)
        monkeypatch.setattr(
            ingest_api,
            "load_all_adapters",
            lambda **_kw: [SimpleNamespace(name="claude_code", origin="builtin", module="mod:claude")],
        )
        monkeypatch.setattr(
            ingest_api,
            "ingest_all",
            lambda _conn, adapters, on_event=None, filter_binary=None, reparse=False, force=False: stats,
        )
        return conn

    def test_acquisition_failure_without_callback_is_logged_and_ingest_continues(
        self, tmp_path, monkeypatch, caplog
    ):
        import logging

        db = tmp_path / "acquisition-failure.db"
        stats = IngestStats(files_found=1)
        self._wire(monkeypatch, stats)
        monkeypatch.setattr(ingest_api, "_maybe_auto_index", lambda *_args, **_kwargs: None)

        def fail_acquisition(**_kwargs):
            with ingest_api._ingest_lock(db) as acquired:
                assert acquired, "acquisition ran while holding the database lock"
            raise OSError("fixture import unavailable")

        monkeypatch.setattr("siftd.api.fetch.acquire", fail_acquisition)
        with caplog.at_level(logging.WARNING, logger="siftd.api.fetch"):
            result = ingest_api.run_ingest(db_path=db)

        assert result.stats is stats
        assert result.skipped_locked is False
        assert "Acquisition failed: fixture import unavailable" in caplog.text

    def test_second_invocation_skips_quietly(self, tmp_path, monkeypatch):
        db = tmp_path / "locked.db"
        self._wire(monkeypatch, IngestStats(files_found=1))

        # flock conflicts across file descriptors, so an in-process holder is
        # indistinguishable from another process here.
        with ingest_api._ingest_lock(db) as held:
            assert held is True
            result = ingest_api.run_ingest(db_path=db)

        assert result.skipped_locked is True
        assert result.stats is None
        assert result.db_created is False
        assert not db.exists(), "a locked-out run must not create the database"

    def test_lock_is_released_for_the_next_run(self, tmp_path, monkeypatch):
        db = tmp_path / "locked.db"
        stats = IngestStats(files_found=1)
        self._wire(monkeypatch, stats)

        with ingest_api._ingest_lock(db) as held:
            assert held is True
        result = ingest_api.run_ingest(db_path=db)

        assert result.skipped_locked is False
        assert result.stats is stats

    def test_different_databases_do_not_block_each_other(self, tmp_path, monkeypatch):
        stats = IngestStats(files_found=1)
        self._wire(monkeypatch, stats)

        with ingest_api._ingest_lock(tmp_path / "one.db") as held:
            assert held is True
            result = ingest_api.run_ingest(db_path=tmp_path / "two.db")

        assert result.skipped_locked is False
        assert result.stats is stats

    def test_same_database_spelled_differently_contends(self, tmp_path):
        db = tmp_path / "sub" / "same.db"
        db.parent.mkdir()
        alias = tmp_path / "sub" / ".." / "sub" / "same.db"

        with ingest_api._ingest_lock(db) as held:
            assert held is True
            with ingest_api._ingest_lock(alias) as second:
                assert second is False

    def test_lock_is_held_for_the_whole_ingest(self, tmp_path, monkeypatch):
        """The lock must cover the work, not just the entry.

        Every other test here takes the lock itself and calls run_ingest as the
        loser, which only pins "run_ingest respects someone else's lock". Hoist
        the ingest out of the ``with`` block and all of them still pass while
        the race is fully back — so this one runs as the winner and has a second
        acquirer try mid-ingest. flock contends across file descriptors, so no
        threads, subprocesses or sleeps are involved.
        """
        db = tmp_path / "held.db"
        stats = IngestStats(files_found=1)
        self._wire(monkeypatch, stats)
        seen = {}

        def _ingest_all(_conn, adapters, on_event=None, filter_binary=None, reparse=False, force=False):
            with ingest_api._ingest_lock(db) as second:
                seen["during"] = second
            return stats

        monkeypatch.setattr(ingest_api, "ingest_all", _ingest_all)

        result = ingest_api.run_ingest(db_path=db)

        assert result.skipped_locked is False
        assert seen["during"] is False, "the lock was not held during the ingest"
        # ...and released afterwards.
        with ingest_api._ingest_lock(db) as after:
            assert after is True

    def test_lock_is_released_before_the_auto_index(self, tmp_path, monkeypatch):
        from conftest import ClaudeSession
        from fakes.embedding_corpus import use_backend
        from fakes.embeddings import FakeBackend
        from painted import Fidelity

        from siftd.api import list_conversations
        from siftd.api.search import build_index
        from siftd.config import set_config

        db = tmp_path / "phased.db"
        set_config("db.path", str(db))
        for session in ("initial", "outer", "overlap"):
            logs = tmp_path / session
            logs.mkdir()
            ClaudeSession(logs, session_id=session, name=f"{session}.jsonl").build()

        def ingest(session, **kwargs):
            return ingest_api.run_ingest(
                db_path=db, adapter_names=["claude_code"],
                scan_paths=[str(tmp_path / session)], no_fetch=True, **kwargs,
            )

        use_backend(monkeypatch, FakeBackend("fastembed", "bge-small"))
        assert ingest("initial").stats.files_ingested == 1
        build_index(db_path=db)
        during_ingest = []
        during_embedding = []

        def on_file(_event):
            during_ingest.append(ingest("overlap"))

        class OverlappingBackend(FakeBackend):
            def embed_documents(self, texts):
                # Let the overlapping ingest write its own log without starting
                # another embedding while the first request is still in flight.
                set_config("embed.auto_index", "false")
                try:
                    during_embedding.append(ingest("overlap"))
                finally:
                    set_config("embed.auto_index", "true")
                return super().embed_documents(texts)

        use_backend(monkeypatch, OverlappingBackend("fastembed", "bge-small"))
        result = ingest("outer", on_event=on_file)

        competing, = during_ingest
        assert competing.skipped_locked is True
        overlap, = during_embedding
        assert overlap.skipped_locked is False and overlap.stats.files_ingested == 1
        assert result.skipped_locked is False and result.stats.files_ingested == 1
        assert result.auto_index.ran is True and result.auto_index.chunks_added == 1
        assert {c.external_id for c in list_conversations(db_path=db, fidelity=Fidelity())} == {
            "claude_code::initial", "claude_code::outer", "claude_code::overlap",
        }

    def test_database_phase_still_locks_out_an_overlapping_run(self, tmp_path, monkeypatch):
        """Narrowing the scope must not narrow it past the writes it protects.

        The sibling above would also pass if the lock were removed entirely, so
        pin the other end: during `ingest_all` itself, a second run is still a
        quiet no-op.
        """
        db = tmp_path / "phased2.db"
        stats = IngestStats(files_found=1)
        self._wire(monkeypatch, stats)
        seen = {}

        def _ingest_all(_conn, adapters, on_event=None, filter_binary=None, reparse=False, force=False):
            seen["nested"] = ingest_api.run_ingest(db_path=db)
            return stats

        monkeypatch.setattr(ingest_api, "ingest_all", _ingest_all)
        monkeypatch.setattr(ingest_api, "_maybe_auto_index", lambda *_a, **_kw: None)

        result = ingest_api.run_ingest(db_path=db)

        assert result.skipped_locked is False
        assert seen["nested"].skipped_locked is True
        assert seen["nested"].stats is None

    def test_unlockable_filesystem_degrades_with_a_warning(self, tmp_path, monkeypatch, caplog):
        """Degrading is deliberate; degrading silently is not.

        An NFS/CIFS mount that refuses flock leaves both ingests racing exactly
        as before the lock existed. Nothing else — not --json, not the summary,
        not doctor — says so, so the log line is the only signal a user has that
        their ingests are not serialized.
        """
        import errno
        import fcntl
        import logging

        def _refuse(*_args, **_kwargs):
            raise OSError(errno.ENOLCK, "No locks available")

        monkeypatch.setattr(fcntl, "flock", _refuse)

        db = tmp_path / "nfs.db"
        with caplog.at_level(logging.WARNING, logger="siftd.api.ingest"):
            with ingest_api._ingest_lock(db) as held:
                assert held is True
                with ingest_api._ingest_lock(db) as second:
                    assert second is True, "unlockable means unserialized, by design"

        assert "unserialized" in caplog.text
        assert str(db) in caplog.text

    def test_missing_fcntl_degrades_to_unlocked(self, tmp_path, monkeypatch):
        """No advisory lock on a platform without flock — never a hard failure."""
        import builtins

        real_import = builtins.__import__

        def _no_fcntl(name, *args, **kwargs):
            if name == "fcntl":
                raise ImportError("no fcntl here")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _no_fcntl)

        with ingest_api._ingest_lock(tmp_path / "x.db") as held:
            assert held is True
            with ingest_api._ingest_lock(tmp_path / "x.db") as second:
                assert second is True
