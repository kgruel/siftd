"""Producer-side contract tests for the ProgressEvent stream (base lane).

The sibling of ``test_sync_progress.py`` (which pins push's stream): every
long-running command is supposed to say what it is doing through the one typed
stream, so these pin what each producer *emits* — the shape a renderer can rely
on — rather than how a terminal happens to draw it.

What a producer owes its renderer:
  - a terminal event at the start, so the row exists before the work blocks;
  - phase messages for stages that can take minutes;
  - a resolved (``done``) or ``error`` event, so nothing is deposited into
    scrollback still spinning;
  - never a raised exception out of the sink (decoration must not break work).
"""

from __future__ import annotations

import pytest

from siftd.domain.progress import ProgressEvent
from siftd.embeddings import indexer as ix
from siftd.storage.sqlite import (
    create_database,
    get_or_create_harness,
    get_or_create_model,
    get_or_create_workspace,
    insert_conversation,
    insert_prompt,
    insert_prompt_content,
    insert_response,
    insert_response_content,
)


class FakeBackend:
    name = "fake"
    model = "fake-model"
    dimension = 3

    def embed_documents(self, texts):
        return [[0.1, 0.2, 0.3] for _ in texts]

    def embed_query(self, text):
        return [0.1, 0.2, 0.3]


@pytest.fixture
def fake_backend(monkeypatch):
    backend = FakeBackend()
    monkeypatch.setattr(ix, "get_backend", lambda **_k: backend)
    return backend


def _make_main_db(path, count=3):
    conn = create_database(path)
    h = get_or_create_harness(conn, "t", source="t", log_format="jsonl")
    m = get_or_create_model(conn, "test-model")
    w = get_or_create_workspace(conn, "/proj", "2024-01-01T00:00:00Z")
    for i in range(count):
        cid = insert_conversation(
            conn, external_id=f"c{i}", harness_id=h, workspace_id=w,
            started_at="2024-01-01T00:00:00Z",
        )
        pid = insert_prompt(conn, cid, f"c{i}-p", "2024-01-01T00:00:01Z")
        insert_prompt_content(conn, pid, 0, "text", '{"text": "a question about things"}')
        rid = insert_response(
            conn, cid, pid, m, None, f"c{i}-r", "2024-01-01T00:00:02Z",
            input_tokens=5, output_tokens=10,
        )
        insert_response_content(conn, rid, 0, "text", '{"text": "an answer about things"}')
    conn.commit()
    conn.close()


class TestEmbeddingsIndexProgress:
    """``build_embeddings_index`` replaced its ``print()`` narration with events."""

    def test_build_emits_phases_and_resolves_done(self, tmp_path, fake_backend):
        _make_main_db(tmp_path / "main.db")
        events: list[ProgressEvent] = []

        stats = ix.build_embeddings_index(
            db_path=tmp_path / "main.db",
            embed_db_path=tmp_path / "e.db",
            on_progress=events.append,
        )

        assert stats.chunks_added > 0
        assert events[0].terminal, "the row must exist before the first stage blocks"
        assert events[-1].status == "done", "the deposited frame must be resolved, not spinning"
        phases = [e.message for e in events if e.message]
        for expected in ("scanning conversations", "chunking", "embedding", "writing vectors"):
            assert expected in phases, f"missing phase: {expected}"
        # One group throughout: the whole build is one bar, not a row per stage.
        assert {e.group for e in events} == {"embed"}

    def test_chunk_counts_are_determinate_and_monotonic(self, tmp_path, fake_backend):
        _make_main_db(tmp_path / "main.db", count=4)
        events: list[ProgressEvent] = []

        ix.build_embeddings_index(
            db_path=tmp_path / "main.db",
            embed_db_path=tmp_path / "e.db",
            on_progress=events.append,
        )

        sized = [e for e in events if e.total]
        assert sized, "the chunk set is known up front, so the bar is determinate"
        total = sized[-1].total
        indexes = [e.index for e in sized]
        assert indexes == sorted(indexes), "progress must never go backwards"
        assert sized[-1].index == total, "the resolved frame is a full bar"
        assert sized[-1].tally["chunks"] == total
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

    def test_lower_layers_no_longer_print(self, tmp_path, fake_backend, capsys):
        """The build narrates through events; stdout belongs to the command."""
        _make_main_db(tmp_path / "main.db")
        ix.build_embeddings_index(
            db_path=tmp_path / "main.db",
            embed_db_path=tmp_path / "e.db",
            verbose=True,
        )
        assert capsys.readouterr().out == ""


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
            lambda: type("S", (), {"usable": True, "backend": "fake"})(),
        )
        monkeypatch.setattr(
            "siftd.api.search.embed_status",
            lambda **_k: type("St", (), {"conversations_stale": 1, "total_chunks": 10})(),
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
        create_database(local_db).close()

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

    def test_a_failing_transfer_resolves_to_error(self, tmp_path, monkeypatch):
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
