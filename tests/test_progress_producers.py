"""Progress producers emit typed phases, terminal outcomes, and no stdout chrome."""

from types import SimpleNamespace

import pytest
from conftest import make_db
from fakes.embeddings import FakeBackend

from siftd.domain.progress import ProgressEvent
from siftd.embeddings import indexer as ix


@pytest.fixture
def fake_backend(monkeypatch):
    backend = FakeBackend()
    monkeypatch.setattr(ix, "get_backend", lambda **_: backend)
    return backend


def _make_main_db(path, count=3):
    return make_db(path, conversations=[
        dict(external_id=f"c{i}", prompt_text="a question about things",
             response_text="an answer about things") for i in range(count)
    ])


class TestEmbeddingsIndexProgress:
    """``build_embeddings_index`` replaced its ``print()`` narration with events."""

    def test_build_reports_monotone_phases_and_leaves_stdout_to_the_cli(self, tmp_path, fake_backend, capsys):
        events: list[ProgressEvent] = []
        stats = ix.build_embeddings_index(
            db_path=_make_main_db(tmp_path / "main.db", count=4),
            embed_db_path=tmp_path / "e.db",
            on_progress=events.append,
            verbose=True,
        )

        assert capsys.readouterr().out == ""
        assert stats.chunks_added > 0
        assert events[0].terminal, "the row must exist before the first stage blocks"
        assert events[-1].status == "done", "the final frame must not be spinning"
        phases = ("scanning conversations", "chunking", "embedding", "writing vectors")
        messages = [event.message for event in events]
        assert [messages.index(phase) for phase in phases] == sorted(messages.index(phase) for phase in phases)
        assert {e.group for e in events} == {"embed"}  # One bar, not one row per stage.

        sized = [e for e in events if e.total]
        indexes = [e.index for e in sized]
        assert indexes == sorted(indexes)
        assert sized[-1].index == sized[-1].total == sized[-1].tally["chunks"]
        assert sized[-1].tally["conversations"] == 4

    def test_a_failing_sink_never_fails_the_build(self, tmp_path, fake_backend):
        _make_main_db(tmp_path / "main.db")

        def hostile(_event):
            raise RuntimeError("the renderer exploded")

        stats = ix.build_embeddings_index(
            db_path=tmp_path / "main.db",
            embed_db_path=tmp_path / "e.db",
            on_progress=hostile,
        )
        assert stats.chunks_added > 0

    def test_build_failure_resolves_the_bar_to_error(self, tmp_path, fake_backend, monkeypatch):
        _make_main_db(tmp_path / "main.db")
        events: list[ProgressEvent] = []
        monkeypatch.setattr(
            ix, "chunk_count", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom"))
        )

        with pytest.raises(RuntimeError):
            ix.build_embeddings_index(
                db_path=tmp_path / "main.db",
                embed_db_path=tmp_path / "e.db",
                on_progress=events.append,
            )
        assert events[-1].status == "error"


class TestIngestProgress:
    """Ingest's silent brackets — setup before the bars, the index after them."""

    def test_setup_phases_precede_the_first_adapter_event(self, tmp_path, monkeypatch):
        from siftd.api import ingest as ingest_api

        events: list[ProgressEvent] = []
        monkeypatch.setattr(ingest_api, "_maybe_auto_index", lambda *a, **k: None)

        ingest_api.run_ingest(
            db_path=tmp_path / "ing.db",
            adapter_names=None,
            scan_paths=[str(tmp_path / "nothing")],
            on_progress=events.append,
            no_fetch=True,
        )

        phases = [e.message for e in events]
        assert "acquiring sources" in phases
        assert "discovering adapters" in phases
        # The setup row resolves (it is work that finished), so the adapter bars
        # below it are not drawn under a spinner that never stops.
        assert events[-1].status == "done"
        assert all(e.group == "preparing" for e in events)

    def test_auto_index_tail_reports_under_its_own_group(self, tmp_path, monkeypatch):
        """The post-ingest index used to run invisibly after the bars settled."""
        from siftd.api import ingest as ingest_api

        seen: list[ProgressEvent] = []

        def fake_build_index(**kwargs):
            sink = kwargs["on_progress"]
            sink(ProgressEvent(group="embed", index=1, total=2, message="embedding"))
            return {"chunks_added": 1, "conversations_indexed": 1}

        monkeypatch.setattr("siftd.config.get_embed_auto_index", lambda: True)
        monkeypatch.setattr(
            "siftd.embeddings.availability.embedding_status",
            lambda: SimpleNamespace(usable=True, backend="fake"),
        )
        monkeypatch.setattr(
            "siftd.api.search.embed_status",
            lambda **_k: SimpleNamespace(conversations_stale=1, total_chunks=10),
        )
        monkeypatch.setattr("siftd.embeddings.egress.pending_egress_notice", lambda *a, **k: None)
        monkeypatch.setattr("siftd.api.search.build_index", fake_build_index)

        report = ingest_api._maybe_auto_index(
            tmp_path / "x.db", tmp_path / "e.db", on_progress=seen.append,
        )

        assert report is not None and report.ran
        assert [e.group for e in seen] == ["embedding"], "relabelled into the ingest block"
        assert seen[0].message == "embedding"


class TestPullProgress:
    """Pull was a still sweep for the whole transfer; now it reports stages."""

    def test_local_pull_reports_slicing_then_merging(self, tmp_path, monkeypatch):
        from siftd.api import sync

        events: list[ProgressEvent] = []
        remote_db = tmp_path / "remote.db"
        _make_main_db(remote_db, count=2)
        local_db = tmp_path / "local.db"
        make_db(local_db)

        monkeypatch.setattr("siftd.config_sync.update_last_pull", lambda *a, **k: None)
        result = sync.sync_pull(
            db_path=local_db,
            remote=sync.SyncRemote(name="r", host=None, path=str(remote_db)),
            pull_all=True,
            on_progress=events.append,
        )

        assert result.conversations == 2
        phases = [e.message for e in events if e.message]
        assert phases[0] == "connecting"
        assert "slicing the remote database" in phases
        assert "merging" in phases
        assert events[-1].status == "done"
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
        assert events[-1].status == "error"
