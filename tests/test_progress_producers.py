"""Public ingest, index, and pull progress streams against local fixtures."""

import pytest
from conftest import ClaudeSession, make_db
from fakes.embeddings import FakeBackend

from siftd.api.ingest import run_ingest
from siftd.api.search import build_index, embed_status
from siftd.domain.progress import ProgressEvent
from siftd.embeddings import availability, indexer


@pytest.fixture
def backend(monkeypatch):
    def install(backend):
        monkeypatch.setattr(indexer, "get_backend", lambda **_: backend)
        monkeypatch.setattr(availability, "embedding_status", lambda: availability.EmbedStatus(
            backend.name, True, "test backend", model=backend.model,
        ))
        return backend

    install(FakeBackend())
    return install


def _make_main_db(path, count=3):
    return make_db(path, conversations=[
        dict(external_id=f"c{i}", prompt_text="a question about things",
             response_text="an answer about things") for i in range(count)
    ])


def _build(tmp_path, db_path, on_progress):
    return build_index(db_path=db_path, embed_db_path=tmp_path / "e.db", on_progress=on_progress, verbose=True)


class TestEmbeddingsIndexProgress:
    def test_build_reports_monotone_phases_and_leaves_stdout_to_the_cli(self, tmp_path, backend, capsys):
        events: list[ProgressEvent] = []
        db = _make_main_db(tmp_path / "main.db", count=4)
        stats = _build(tmp_path, db, events.append)

        assert capsys.readouterr().out == ""
        assert stats["chunks_added"] == 4
        assert (events[0].message, events[0].terminal) == ("starting", True)
        phases = list(dict.fromkeys(e.message for e in events if e.message is not None))
        assert phases == ["starting", "scanning conversations", "chunking", "embedding", "writing vectors"]
        assert {e.group for e in events} == {"embed"}
        assert all(e.status == "progress" for e in events[:-1])
        indexes = [e.index for e in events if e.total is not None]
        assert indexes[0] == 0 and indexes == sorted(indexes)
        assert events[-1] == ProgressEvent(group="embed", index=4, total=4, status="done", terminal=True,
                                           tally={"chunks": 4, "conversations": 4})

    def test_a_failing_sink_never_fails_the_build(self, tmp_path, backend):
        db = _make_main_db(tmp_path / "main.db")
        seen = []

        def hostile(event):
            seen.append(event)
            raise RuntimeError

        stats = _build(tmp_path, db, hostile)
        assert seen  # The exception was actually raised at the sink boundary.
        assert stats["chunks_added"] == 3
        assert embed_status(db_path=db, embed_db_path=tmp_path / "e.db").conversations_stale == 0

    def test_build_failure_resolves_the_bar_to_error(self, tmp_path, backend):
        from siftd.embeddings.contract import EmbeddingTransientError

        class UnavailableBackend(FakeBackend):
            def embed_documents(self, texts):
                raise EmbeddingTransientError("rate limited")

        backend(UnavailableBackend())
        db = _make_main_db(tmp_path / "main.db")
        events: list[ProgressEvent] = []
        with pytest.raises(EmbeddingTransientError):
            _build(tmp_path, db, events.append)
        assert events[-1] == ProgressEvent(group="embed", index=0, total=3, status="error", terminal=True,
                                           tally={"chunks": 0, "conversations": 0})


class TestIngestProgress:
    @pytest.mark.parametrize("adapter_names", [["claude_code"], None], ids=["scoped", "all-adapters"])
    def test_setup_phases_precede_the_first_adapter_event(self, tmp_path, monkeypatch, adapter_names):
        monkeypatch.setattr(availability, "embedding_status", lambda: availability.EmbedStatus(None, False, "off"))
        events = []
        ClaudeSession(tmp_path).build()
        result = run_ingest(
            db_path=tmp_path / "ing.db",
            adapter_names=adapter_names,
            scan_paths=[str(tmp_path)],
            on_event=lambda event: events.append(event),
            on_progress=events.append,
            no_fetch=True,
        )
        assert result.stats.files_ingested == 1
        first_adapter = next(i for i, event in enumerate(events) if not isinstance(event, ProgressEvent))
        assert [(e.group, e.message, e.status) for e in events[:first_adapter - 1]] == [
            ("preparing", "acquiring sources", "progress"),
            ("preparing", "opening the database", "progress"),
            ("preparing", "preparing the schema", "progress"),
            ("preparing", "discovering adapters", "progress"),
        ]
        resolved = events[first_adapter - 1]
        assert resolved.group == "preparing" and resolved.status == "done" and resolved.terminal
        assert resolved.message == ("1 adapter(s)" if adapter_names else f"{len(result.adapters)} adapter(s)")

    def test_auto_index_tail_reports_under_its_own_group(self, tmp_path, backend):
        from siftd.config import set_config
        from siftd.paths import embeddings_db_path

        db = _make_main_db(tmp_path / "main.db", count=1)
        set_config("db.path", str(db))
        assert build_index(db_path=db)["chunks_added"] == 1
        ClaudeSession(tmp_path).build()
        events = []
        result = run_ingest(
            db_path=db,
            adapter_names=["claude_code"],
            scan_paths=[str(tmp_path)],
            no_fetch=True,
            on_progress=events.append,
        )
        assert result.auto_index is not None and result.auto_index.ran
        assert result.auto_index.chunks_added == 1
        first_index = next(i for i, e in enumerate(events) if e.message == "starting")
        assert events[first_index - 1].group == "preparing" and events[first_index - 1].status == "done"
        assert {e.group for e in events[first_index:]} == {"embedding"}
        assert any(e.message == "embedding" for e in events[first_index:])
        assert events[-1] == ProgressEvent(group="embedding", index=1, total=1, status="done", terminal=True,
                                           tally={"chunks": 1, "conversations": 1})
        assert embed_status(db_path=db, embed_db_path=embeddings_db_path()).total_chunks == 2


class TestPullProgress:
    def test_local_pull_reports_slicing_then_merging(self, tmp_path):
        from siftd.api import sync
        from siftd.config_sync import set_sync_remote

        events: list[ProgressEvent] = []
        remote_db = _make_main_db(tmp_path / "remote.db", count=2)
        local_db = make_db(tmp_path / "local.db")
        set_sync_remote("r", None, str(remote_db))
        result = sync.sync_pull(
            db_path=local_db,
            remote=sync.SyncRemote(name="r", host=None, path=str(remote_db)),
            pull_all=True,
            on_progress=events.append,
        )

        assert result.conversations == 2
        assert [(e.message, e.status, e.terminal) for e in events] == [
            ("connecting", "progress", True),
            ("slicing the remote database", "progress", True),
            ("merging", "progress", True),
            (None, "done", True),
        ]
        assert events[-1].tally["conversations"] == 2

    def test_a_failing_transfer_resolves_to_error(self, tmp_path):
        from siftd.api import sync

        events: list[ProgressEvent] = []
        with pytest.raises(sync.SyncError):
            sync.sync_pull(
                db_path=tmp_path / "local.db",
                remote=sync.SyncRemote(name="r", host=None, path=str(tmp_path / "nope.db")),
                pull_all=True,
                on_progress=events.append,
            )
        assert [(e.group, e.message, e.status, e.terminal) for e in events] == [
            ("pull", "connecting", "progress", True), ("pull", None, "error", True),
        ]
        assert events[-1].tally == {"conversations": 0, "bytes": 0}
