"""Edge tests for the schema-v2 index lifecycle (base lane — fake backend, no fastembed).

Exercises the fingerprint staleness diff, prune, identity-meta-first, per-batch commit,
v1 detection, and the chunks-without-metadata rebuild guard against real SQLite DBs with
a stubbed embedding backend (so no ONNX model is loaded).
"""

import sqlite3

import pytest

from siftd.embeddings import indexer as ix
from siftd.storage.embeddings import (
    chunk_count,
    get_indexed_conversation_ids,
    get_indexed_state,
    get_meta,
    open_embeddings_db,
    upsert_indexed_state,
)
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

    def __init__(self):
        self.batch_calls = 0

    def embed_documents(self, texts):
        self.batch_calls += 1
        return [[0.1, 0.2, 0.3] for _ in texts]

    def embed_query(self, text):
        return [0.1, 0.2, 0.3]


def _make_main_db(path, convs):
    """convs: list of (conv_ext, [(prompt_text, response_text), ...])."""
    conn = create_database(path)
    h = get_or_create_harness(conn, "t", source="t", log_format="jsonl")
    m = get_or_create_model(conn, "test-model")
    w = get_or_create_workspace(conn, "/proj", "2024-01-01T00:00:00Z")
    ids = {}
    for ci, (ext, exchanges) in enumerate(convs):
        cid = insert_conversation(
            conn, external_id=ext, harness_id=h, workspace_id=w,
            started_at=f"2024-01-0{ci + 1}T00:00:00Z",
        )
        ids[ext] = cid
        for ei, (ptext, rtext) in enumerate(exchanges):
            pid = insert_prompt(conn, cid, f"{ext}-p{ei}", f"2024-01-0{ci + 1}T00:0{ei}:01Z")
            insert_prompt_content(conn, pid, 0, "text", f'{{"text": {ptext!r}}}')
            rid = insert_response(
                conn, cid, pid, m, None, f"{ext}-r{ei}", f"2024-01-0{ci + 1}T00:0{ei}:02Z",
                input_tokens=5, output_tokens=10,
            )
            insert_response_content(conn, rid, 0, "text", f'{{"text": {rtext!r}}}')
    conn.commit()
    conn.close()
    return ids


@pytest.fixture
def fake_backend(monkeypatch):
    backend = FakeBackend()
    monkeypatch.setattr(ix, "get_backend", lambda **_k: backend)
    return backend


def test_missing_db_raises(tmp_path, fake_backend):
    with pytest.raises(FileNotFoundError):
        ix.build_embeddings_index(db_path=tmp_path / "missing.db", embed_db_path=tmp_path / "e.db")


def test_empty_db_returns_zero(tmp_path, fake_backend):
    db = tmp_path / "main.db"
    create_database(db).close()
    stats = ix.build_embeddings_index(db_path=db, embed_db_path=tmp_path / "e.db")
    assert stats.chunks_added == 0 and stats.total_chunks == 0


def test_build_then_incremental_noop(tmp_path, fake_backend):
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("hello there", "hi back")]), ("c2", [("second one", "reply two")])])

    s1 = ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert s1.chunks_added == 2 and s1.conversations_indexed == 2

    s2 = ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert s2.chunks_added == 0 and s2.chunks_removed == 0


def test_identity_meta_written_first(tmp_path, fake_backend):
    """After a build, the index describes itself (backend/model/dimension/schema)."""
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("q one", "a one")])])
    ix.build_embeddings_index(db_path=db, embed_db_path=edb)

    conn = open_embeddings_db(edb, read_only=True)
    try:
        assert get_meta(conn, "schema_version") == str(ix.SCHEMA_VERSION)
        assert get_meta(conn, "backend") == "fake"
        assert get_meta(conn, "model") == "fake-model"
        assert get_meta(conn, "dimension") == "3"
        assert get_meta(conn, "built_at")
    finally:
        conn.close()


def test_append_reindexes_conversation(tmp_path, fake_backend):
    """Appending to an indexed conversation changes its fingerprint → re-index (v1 bug fix)."""
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    ids = _make_main_db(db, [("c1", [("first", "resp")])])
    ix.build_embeddings_index(db_path=db, embed_db_path=edb)

    # Append a second exchange to c1.
    conn = create_database(db)
    m = get_or_create_model(conn, "test-model")
    pid = insert_prompt(conn, ids["c1"], "c1-p1", "2024-01-01T00:10:00Z")
    insert_prompt_content(conn, pid, 0, "text", '{"text": "a follow up question"}')
    rid = insert_response(conn, ids["c1"], pid, m, None, "c1-r1", "2024-01-01T00:10:02Z", input_tokens=5, output_tokens=10)
    insert_response_content(conn, rid, 0, "text", '{"text": "a follow up answer"}')
    conn.commit()
    conn.close()

    s = ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert s.chunks_added >= 1 and s.chunks_removed >= 1 and s.conversations_indexed == 1


def test_build_populates_the_bridge_and_writes_the_sidecar(tmp_path, fake_backend):
    """A real build fills chunk_events and leaves a trustworthy vector sidecar."""
    from siftd.storage.embeddings import chunks_for_events
    from siftd.storage.vector_sidecar import read_manifest, sidecar_path

    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("bridge one", "bridge reply")]), ("c2", [("two", "three")])])
    ix.build_embeddings_index(db_path=db, embed_db_path=edb)

    assert sidecar_path(edb).exists()
    conn = open_embeddings_db(edb, read_only=True)
    try:
        assert read_manifest(conn)["vectors_state"] == "ok"
        event_ids = [r[0] for r in conn.execute(
            "SELECT DISTINCT event_id FROM chunk_events LIMIT 5"
        )]
        assert event_ids  # the build indexed source ids
        covering = chunks_for_events(conn, event_ids)
        assert set(covering) == set(event_ids)
        for chunks in covering.values():
            for chunk in chunks:
                assert chunk["text"]
    finally:
        conn.close()

    # An incremental rebuild refreshes it too (replacement shifts the prefix, so
    # this is a rewrite rather than an append — either way it must end current).
    ix.build_embeddings_index(db_path=db, embed_db_path=edb, rebuild=True)
    conn = open_embeddings_db(edb, read_only=True)
    try:
        assert read_manifest(conn)["vectors_state"] == "ok"
    finally:
        conn.close()


def test_a_grown_conversation_leaves_a_usable_sidecar(tmp_path, fake_backend):
    """Steady state: a live session grows, so an incremental embed replaces its chunks.

    That delete shifts every later row of the sidecar file, so the append path is
    closed. The build must leave the file *current* anyway — otherwise every
    search between here and the next rebuild streams 1.7 GB out of SQLite, which
    is the state the first (append-or-stale) policy left a real database in.
    """
    from siftd.storage import embeddings as estore
    from siftd.storage.vector_sidecar import read_manifest, sidecar_path

    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    # Enough conversations that one replacement is a *small* share of the corpus —
    # the shape a real database has, and the shape that made the old policy leave
    # the file stale (a 10% rewrite threshold that a live session never crosses).
    conn = create_database(db)
    h = get_or_create_harness(conn, "t", source="t", log_format="jsonl")
    m = get_or_create_model(conn, "test-model")
    w = get_or_create_workspace(conn, "/proj", "2024-01-01T00:00:00Z")
    ids = {}
    for ci in range(40):
        ext = f"c{ci}"
        cid = insert_conversation(
            conn, external_id=ext, harness_id=h, workspace_id=w,
            started_at=f"2024-01-01T00:{ci:02d}:00Z",
        )
        ids[ext] = cid
        pid = insert_prompt(conn, cid, f"{ext}-p0", f"2024-01-01T00:{ci:02d}:01Z")
        insert_prompt_content(conn, pid, 0, "text", f'{{"text": {f"question {ci}"!r}}}')
        rid = insert_response(
            conn, cid, pid, m, None, f"{ext}-r0", f"2024-01-01T00:{ci:02d}:02Z",
            input_tokens=5, output_tokens=10,
        )
        insert_response_content(conn, rid, 0, "text", f'{{"text": {f"answer {ci}"!r}}}')
    conn.commit()
    conn.close()
    ix.build_embeddings_index(db_path=db, embed_db_path=edb)

    # Grow c0: a new exchange changes its fingerprint, so the indexer deletes its
    # prior chunks and inserts new ones (the indexer's "replaced" path).
    conn = create_database(db)
    m = get_or_create_model(conn, "test-model")
    pid = insert_prompt(conn, ids["c0"], "c0-p1", "2024-01-01T00:10:00Z")
    insert_prompt_content(conn, pid, 0, "text", '{"text": "a follow up question"}')
    rid = insert_response(
        conn, ids["c0"], pid, m, None, "c0-r1", "2024-01-01T00:10:02Z",
        input_tokens=5, output_tokens=10,
    )
    insert_response_content(conn, rid, 0, "text", '{"text": "a follow up answer"}')
    conn.commit()
    conn.close()

    s = ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert s.chunks_removed >= 1, "the grown conversation must have been replaced"

    assert sidecar_path(edb).exists()
    conn = open_embeddings_db(edb, read_only=True)
    try:
        assert read_manifest(conn)["vectors_state"] == "ok"
        estore._embedding_cache.invalidate()
        snap = estore._embedding_cache.snapshot(conn, str(edb))
        assert isinstance(snap.matrix, __import__("numpy").memmap)
        # Still lossless against the SQLite path, row for row.
        rows = conn.execute(
            "SELECT id, embedding FROM chunks WHERE embedding IS NOT NULL ORDER BY rowid"
        ).fetchall()
        import numpy as np

        expected = np.stack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
        expected = expected / np.where(
            np.linalg.norm(expected, axis=1, keepdims=True) == 0, 1,
            np.linalg.norm(expected, axis=1, keepdims=True),
        )
        assert snap.chunk_ids == [r[0] for r in rows]
        # The replaced conversation's rows are tombstones in the file, so compare
        # through the live-row mapping.
        live = snap.matrix if snap.positions is None else snap.matrix[snap.positions]
        assert np.allclose(live, expected, atol=0, rtol=0)
    finally:
        conn.close()


def test_a_v2_index_upgrades_in_place_without_reembedding(tmp_path, fake_backend):
    """The v2 → v3 bump is an in-place upgrade: no model calls, no model needed.

    A server with 460k chunks must not push them all back through the embedder to
    gain an index it can derive: `chunk_events` comes from each chunk's own
    `source_ids`, and the vectors stay byte-identical.
    """
    from siftd.storage.embeddings import chunks_for_events, get_meta

    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("one", "two")]), ("c2", [("three", "four")])])
    ix.build_embeddings_index(db_path=db, embed_db_path=edb)

    # Convert the built index to the v2 shape: no bridge, no v3 stamp, identity kept.
    conn = open_embeddings_db(edb)
    try:
        vectors = {r[0]: r[1] for r in conn.execute("SELECT id, embedding FROM chunks")}
        conn.execute("DROP TABLE chunk_events")
        conn.execute("UPDATE index_meta SET value = '2' WHERE key = 'schema_version'")
        conn.commit()
    finally:
        conn.close()

    calls_before = fake_backend.batch_calls
    s = ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert fake_backend.batch_calls == calls_before, "the upgrade must not embed anything"
    assert (s.chunks_added, s.chunks_removed) == (0, 0)

    conn = open_embeddings_db(edb, read_only=True)
    try:
        assert get_meta(conn, "schema_version") == str(ix.SCHEMA_VERSION)
        assert {r[0]: r[1] for r in conn.execute("SELECT id, embedding FROM chunks")} == vectors
        event_ids = [r[0] for r in conn.execute(
            "SELECT DISTINCT event_id FROM chunk_events LIMIT 5"
        )]
        assert event_ids
        covering = chunks_for_events(conn, event_ids)
        assert set(covering) == set(event_ids)
    finally:
        conn.close()


@pytest.mark.parametrize("partial_index", [False, True])
def test_prune_removed_conversation(tmp_path, fake_backend, partial_index):
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    ids = _make_main_db(db, [("c1", [("keep me", "ok")]), ("c2", [("delete me", "ok")])])
    ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    if partial_index:
        index = open_embeddings_db(edb)
        try:
            index.execute("DELETE FROM indexed_state WHERE conversation_id = ?", (ids["c2"],))
            index.commit()
        finally:
            index.close()

    conn = create_database(db)
    conn.execute("DELETE FROM events WHERE conversation_id=?", (ids["c2"],))
    conn.execute("DELETE FROM conversations WHERE id=?", (ids["c2"],))
    conn.commit()
    conn.close()

    s = ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert (s.conversations_pruned, s.chunks_removed, s.chunks_added, s.total_chunks) == (1, 1, 0, 1)
    conn = open_embeddings_db(edb, read_only=True)
    try:
        kept, = conn.execute("SELECT conversation_id, text FROM chunks").fetchall()
        assert kept["conversation_id"] == ids["c1"]
        assert "keep me" in kept["text"]
        assert set(get_indexed_state(conn)) == {ids["c1"]}
    finally:
        conn.close()


def test_per_batch_commit_marks_each_conversation(tmp_path, fake_backend, monkeypatch):
    """With batch size 1, each conversation's state commits as its chunk stores."""
    monkeypatch.setattr(ix, "_BATCH_SIZE", 1)
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("aa", "bb")]), ("c2", [("cc", "dd")]), ("c3", [("ee", "ff")])])
    s = ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert s.conversations_indexed == 3
    assert fake_backend.batch_calls == 3  # one embed call per single-chunk batch


@pytest.mark.parametrize("versioned", [True, False], ids=["explicit-v1", "unversioned"])
def test_v1_index_detected_rebuild_required(tmp_path, fake_backend, versioned):
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("hello", "world")])])
    ix.build_embeddings_index(db_path=db, embed_db_path=edb)

    raw = sqlite3.connect(edb)
    if versioned:
        raw.execute("UPDATE index_meta SET value='1' WHERE key='schema_version'")
    else:
        raw.execute("DELETE FROM index_meta WHERE key='schema_version'")
    raw.commit()
    raw.close()

    with pytest.raises(ix.IncrementalCompatError) as exc:
        ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert exc.value.kind == "schema-too-old"

    s = ix.build_embeddings_index(db_path=db, embed_db_path=edb, rebuild=True)
    assert (s.chunks_added, s.total_chunks) == (1, 1)
    s = ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert (s.chunks_added, s.total_chunks) == (0, 1)


def test_chunks_without_identity_meta_rebuild_required(tmp_path, fake_backend):
    """Chunks present but backend metadata absent → rebuild-required (no silent mixing)."""
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("hello", "world")])])
    ix.build_embeddings_index(db_path=db, embed_db_path=edb)

    raw = sqlite3.connect(edb)
    raw.execute("DELETE FROM index_meta WHERE key='backend'")
    raw.commit()
    raw.close()

    with pytest.raises(ix.IncrementalCompatError, match="identity metadata"):
        ix.build_embeddings_index(db_path=db, embed_db_path=edb)


def test_backend_mismatch_incremental_refused(tmp_path, fake_backend, monkeypatch):
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("hello", "world")])])
    ix.build_embeddings_index(db_path=db, embed_db_path=edb)

    other = FakeBackend()
    other.name = "remote:voyage"
    other.model = "voyage-4-lite"
    monkeypatch.setattr(ix, "get_backend", lambda **_k: other)

    with pytest.raises(ix.IncrementalCompatError) as exc:
        ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert exc.value.kind == "backend-mismatch"
    s = ix.build_embeddings_index(db_path=db, embed_db_path=edb, rebuild=True)
    assert (s.backend_name, s.total_chunks) == ("remote:voyage", 1)


def test_dimension_mismatch_incremental_refused(tmp_path, fake_backend, monkeypatch):
    """Same backend + model but a different width (e.g. embed.dimensions narrowed via
    matryoshka truncation) must refuse the incremental rather than mix vector widths (F1)."""
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("hello", "world")])])
    ix.build_embeddings_index(db_path=db, embed_db_path=edb)  # stored dimension = 3

    narrowed = FakeBackend()
    narrowed.dimension = 5  # same name/model, different width
    monkeypatch.setattr(ix, "get_backend", lambda **_k: narrowed)

    with pytest.raises(ix.IncrementalCompatError) as exc:
        ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert exc.value.kind == "dimension-mismatch"
    s = ix.build_embeddings_index(db_path=db, embed_db_path=edb, rebuild=True)
    assert (s.dimension, s.total_chunks) == (5, 1)


def test_incremental_seeds_backend_dimension_from_stored(tmp_path, fake_backend, monkeypatch):
    """A remote backend that hasn't learned its width (dimension None) is seeded from the
    index's stored dimension while an incremental run is live — so its response validation
    enforces the index's width — then restored: the backend object is process-cached, and a
    stale seed must not leak into a later build in the same process (F1)."""
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    ids = _make_main_db(db, [("c1", [("hello", "world")])])
    ix.build_embeddings_index(db_path=db, embed_db_path=edb)  # stores dimension = 3

    # Append a second exchange so the incremental run has real embedding work.
    conn = create_database(db)
    m = get_or_create_model(conn, "test-model")
    pid = insert_prompt(conn, ids["c1"], "c1-p1", "2024-01-01T00:10:00Z")
    insert_prompt_content(conn, pid, 0, "text", '{"text": "a follow up question"}')
    rid = insert_response(conn, ids["c1"], pid, m, None, "c1-r1", "2024-01-01T00:10:02Z", input_tokens=5, output_tokens=10)
    insert_response_content(conn, rid, 0, "text", '{"text": "a follow up answer"}')
    conn.commit()
    conn.close()

    seen_at_embed: list[int | None] = []

    class UnlearnedBackend(FakeBackend):
        dimension = None  # not yet learned from a first response

        def embed_documents(self, texts):
            seen_at_embed.append(self.dimension)
            return super().embed_documents(texts)

    seeded = UnlearnedBackend()
    monkeypatch.setattr(ix, "get_backend", lambda **_k: seeded)

    ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert seen_at_embed and all(d == 3 for d in seen_at_embed)  # seed live during the run
    assert seeded.dimension is None  # restored — the cached backend isn't poisoned


def test_rebuild_clears_and_rewrites(tmp_path, fake_backend):
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("hello", "world")]), ("c2", [("second", "reply")])])
    s1 = ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    s2 = ix.build_embeddings_index(db_path=db, embed_db_path=edb, rebuild=True)
    assert s2.chunks_added == s1.total_chunks and s2.total_chunks == s1.total_chunks


def test_filter_conversations_with_tool_calls_batches(tmp_path):
    conn = sqlite3.connect(tmp_path / "m.db")
    conn.execute(
        "CREATE TABLE events (id TEXT PRIMARY KEY, kind TEXT NOT NULL, conversation_id TEXT NOT NULL)"
    )
    conn.executemany(
        "INSERT INTO events (id, kind, conversation_id) VALUES (?, 'tool_call', ?)",
        [(f"e{i}", f"c{i}") for i in range(1005)],
    )
    conn.commit()
    try:
        keep = ix._filter_conversations_with_tool_calls(conn, {f"c{i}" for i in range(1200)})
        assert len(keep) == 1005
        assert ix._filter_conversations_with_tool_calls(conn, set()) == set()
    finally:
        conn.close()


def test_status_reports_coverage_and_size(tmp_path, fake_backend):
    from siftd.storage.vector_sidecar import rows_path, sidecar_path

    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("hello", "world")]), ("c2", [("second", "reply")])])
    ix.build_embeddings_index(db_path=db, embed_db_path=edb)

    rep = ix.embed_index_status(db_path=db, embed_db_path=edb)
    assert rep.index_exists and not rep.needs_rebuild
    assert rep.stored_backend == "fake" and rep.stored_dimension == 3
    assert rep.conversations_total == 2 and rep.conversations_indexed == 2
    assert rep.conversations_stale == 0 and rep.db_size_bytes > 0
    assert rep.chunk_counts.get("exchange", 0) >= 2
    assert rep.db_size_bytes >= edb.stat().st_size + sidecar_path(edb).stat().st_size + rows_path(edb).stat().st_size



def test_status_no_index(tmp_path, fake_backend):
    db = tmp_path / "main.db"
    _make_main_db(db, [("c1", [("hello", "world")])])
    rep = ix.embed_index_status(db_path=db, embed_db_path=tmp_path / "none.db")
    assert not rep.index_exists and rep.conversations_stale == rep.conversations_total == 1


def test_zero_chunk_build_stamps_identity_and_marks_indexed(tmp_path, fake_backend, monkeypatch):
    """A build whose to_index conversations yield NO chunks still stamps identity metadata
    and marks them indexed — no 'schema vNone / needs_rebuild / indexed-yet-stale' self-
    contradiction (finding 1). Reproduces contentless conversations via an empty chunker."""
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("hello", "world")]), ("c2", [("second", "reply")])])

    monkeypatch.setattr(ix, "extract_exchange_window_chunks", lambda *a, **k: [])
    monkeypatch.setattr(ix, "extract_tool_summary_chunks", lambda *a, **k: [])

    stats = ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert stats.chunks_added == 0
    assert stats.total_chunks == 0
    assert stats.conversations_indexed == 2  # both marked so they aren't rescanned

    conn = open_embeddings_db(edb, read_only=True)
    try:
        assert get_meta(conn, "schema_version") == str(ix.SCHEMA_VERSION)
        assert get_meta(conn, "backend") == "fake"
        assert get_meta(conn, "model") == "fake-model"
    finally:
        conn.close()

    rep = ix.embed_index_status(db_path=db, embed_db_path=edb)
    assert rep.schema_version == ix.SCHEMA_VERSION
    assert rep.needs_rebuild is False
    assert rep.total_chunks == 0
    # Indexed AND zero stale — the two counts agree (the bug reported both == total).
    assert rep.conversations_indexed == 2
    assert rep.conversations_stale == 0


def test_status_empty_index_is_unbuilt_not_rebuild(tmp_path, fake_backend):
    """A schema-valid embed DB with no chunks reads as unbuilt: never needs_rebuild, never a
    'vNone' schema — an incremental embed suffices (finding 2)."""
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("hello", "world")])])
    open_embeddings_db(edb).close()  # create the file + schema, but never build

    rep = ix.embed_index_status(db_path=db, embed_db_path=edb)
    assert rep.index_exists is True
    assert rep.total_chunks == 0
    assert rep.needs_rebuild is False
    assert rep.backend_mismatch is False


def test_status_flags_backend_and_model_mismatch(tmp_path, fake_backend, monkeypatch):
    """After building, a configured backend/model that differs from the stored one is flagged
    so --status agrees with the next build's IncrementalCompatError (finding 3)."""
    from siftd.embeddings.availability import EmbedStatus

    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("hello", "world")])])
    ix.build_embeddings_index(db_path=db, embed_db_path=edb)  # stored backend = "fake"

    # Different backend name.
    monkeypatch.setattr(
        "siftd.embeddings.availability.embedding_status",
        lambda: EmbedStatus("remote:voyage", True, "remote backend (voyage-4)", model="voyage-4"),
    )
    rep = ix.embed_index_status(db_path=db, embed_db_path=edb)
    assert rep.stored_backend == "fake"
    assert rep.configured_backend == "remote:voyage"
    assert rep.backend_mismatch is True
    assert rep.stored_backend_config == "fake"  # config token, no remote: prefix

    # Same backend name, different model — also a mismatch.
    monkeypatch.setattr(
        "siftd.embeddings.availability.embedding_status",
        lambda: EmbedStatus("fake", True, "local", model="fake-model-v2"),
    )
    rep = ix.embed_index_status(db_path=db, embed_db_path=edb)
    assert rep.backend_mismatch is True

    # Matching backend + model — not a mismatch.
    monkeypatch.setattr(
        "siftd.embeddings.availability.embedding_status",
        lambda: EmbedStatus("fake", True, "local", model="fake-model"),
    )
    rep = ix.embed_index_status(db_path=db, embed_db_path=edb)
    assert rep.backend_mismatch is False


def test_interrupt_preserves_prior_coverage_of_uncommitted_conversations(tmp_path, fake_backend, monkeypatch):
    """A mid-build interrupt keeps the PRIOR chunks of conversations whose replacement batch
    never committed — old chunks are replaced per-conversation inside the batch txn, not
    bulk-deleted up front (finding 4)."""
    monkeypatch.setattr(ix, "_BATCH_SIZE", 1)
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    ids = _make_main_db(db, [("c1", [("alpha one", "beta one")]), ("c2", [("gamma two", "delta two")])])

    ix.build_embeddings_index(db_path=db, embed_db_path=edb)  # both indexed, 1 chunk each

    # Change BOTH conversations so both land in to_index next run.
    conn = create_database(db)
    m = get_or_create_model(conn, "test-model")
    for ext in ("c1", "c2"):
        pid = insert_prompt(conn, ids[ext], f"{ext}-p9", "2024-02-01T00:00:00Z")
        insert_prompt_content(conn, pid, 0, "text", '{"text": "a brand new follow up"}')
        rid = insert_response(conn, ids[ext], pid, m, None, f"{ext}-r9", "2024-02-01T00:00:02Z", input_tokens=5, output_tokens=10)
        insert_response_content(conn, rid, 0, "text", '{"text": "a brand new answer"}')
    conn.commit()
    conn.close()

    conn = open_embeddings_db(edb, read_only=True)
    before = get_indexed_state(conn)
    assert chunk_count(conn) == 2
    conn.close()

    class InterruptingBackend(FakeBackend):
        def embed_documents(self, texts):
            self.batch_calls += 1
            if self.batch_calls > 1:  # first conversation commits, then interrupt
                raise RuntimeError("simulated interrupt")
            return [[0.1, 0.2, 0.3] for _ in texts]

    monkeypatch.setattr(ix, "get_backend", lambda **_k: InterruptingBackend())

    with pytest.raises(RuntimeError, match="interrupt"):
        ix.build_embeddings_index(db_path=db, embed_db_path=edb)

    conn = open_embeddings_db(edb, read_only=True)
    try:
        after = get_indexed_state(conn)
        changed = [cid for cid in before if after.get(cid) != before.get(cid)]
        unchanged = [cid for cid in before if after.get(cid) == before.get(cid)]
        assert len(changed) == 1 and len(unchanged) == 1
        # The uncommitted conversation kept its prior chunk (was NOT bulk-deleted up front).
        assert unchanged[0] in get_indexed_conversation_ids(conn)
        # 1 replaced (new) + 1 preserved (old) = 2, versus 1 under the old upfront-delete bug.
        assert chunk_count(conn) == 2
    finally:
        conn.close()


def _add_preamble(db_path, conversation_id: str, text: str) -> None:
    """Store a response with no parent prompt: the preamble (see storage/turns.py)."""
    conn = create_database(db_path)
    m = get_or_create_model(conn, "test-model")
    rid = insert_response(
        conn, conversation_id, None, m, None, "pre-r0", "2023-12-31T23:59:00Z",
        input_tokens=1, output_tokens=1,
    )
    insert_response_content(conn, rid, 0, "text", f'{{"text": {text!r}}}')
    conn.commit()
    conn.close()


def _chunk_texts(edb, conversation_id: str) -> list[str]:
    conn = open_embeddings_db(edb, read_only=True)
    try:
        return [r[0] for r in conn.execute("SELECT text FROM chunks WHERE conversation_id = ?", (conversation_id,))]
    finally:
        conn.close()


def test_index_built_before_the_preamble_was_extracted_picks_it_up_incrementally(tmp_path, fake_backend):
    """An index built when the extractor skipped parent-less responses must not keep
    omitting them: the preamble conversations alone are re-indexed by the next
    incremental build, and conversations without one are left untouched.

    Regression for the stale-index defect: the fingerprint was event count, newest
    timestamp and content count, none of which an extractor change moves, so the
    incremental diff found nothing stale and the preamble stayed out of semantic
    search indefinitely.
    """
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    ids = _make_main_db(db, [("fork", [("question", "answer")]), ("plain", [("hello", "hi")])])
    _add_preamble(db, ids["fork"], "zebra preamble words")

    ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert any("zebra preamble words" in t for t in _chunk_texts(edb, ids["fork"]))

    # Rewind the index to what the old extractor produced: no preamble text, and the
    # fingerprint the old code recorded (the same three terms, no preamble term).
    econn = open_embeddings_db(edb)
    econn.execute("UPDATE chunks SET text = 'question\n\nanswer' WHERE conversation_id = ?", (ids["fork"],))
    old_fp, count = get_indexed_state(econn)[ids["fork"]]
    assert old_fp is not None
    assert old_fp.endswith(":p1"), "a conversation with a preamble carries it in its fingerprint"
    upsert_indexed_state(econn, ids["fork"], old_fp.rsplit(":", 1)[0], count, commit=True)
    plain_fp = get_indexed_state(econn)[ids["plain"]][0]
    econn.close()
    assert plain_fp is not None
    assert not plain_fp.rsplit(":", 1)[1].startswith("p"), "no preamble term, so these fingerprints (and their chunks) are unchanged"
    assert not any("zebra" in t for t in _chunk_texts(edb, ids["fork"]))

    stats = ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert stats.conversations_indexed == 1  # only the preamble conversation
    assert any("zebra preamble words" in t for t in _chunk_texts(edb, ids["fork"]))

    again = ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert again.conversations_indexed == 0 and again.chunks_added == 0


def test_clear_embeddings_index_removes_db_wal_shm_and_sidecar(tmp_path, fake_backend):
    from pathlib import Path

    from siftd.storage.vector_sidecar import rows_path, sidecar_path

    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("hello", "world")])])
    ix.build_embeddings_index(db_path=db, embed_db_path=edb)

    Path(f"{edb}-wal").touch()
    Path(f"{edb}-shm").touch()

    assert edb.exists()
    assert sidecar_path(edb).exists()
    assert rows_path(edb).exists()

    res = ix.clear_embeddings_index(embed_db_path=edb)
    assert res["cleared"] is True
    assert res["bytes_freed"] > 0
    assert res["path"] == str(edb)

    assert not edb.exists()
    assert not Path(f"{edb}-wal").exists()
    assert not Path(f"{edb}-shm").exists()
    assert not sidecar_path(edb).exists()
    assert not rows_path(edb).exists()

    res2 = ix.clear_embeddings_index(embed_db_path=edb)
    assert res2 == {"cleared": False, "bytes_freed": 0, "path": str(edb)}


def test_clear_embeddings_index_refuses_conversation_db_and_foreign_files(tmp_path, fake_backend):
    from siftd.api.search import clear_index
    from siftd.errors import UserInputError
    from siftd.paths import db_path as default_db_path

    # 1. Passing the same path for db_path and embed_db_path is refused and leaves DB intact.
    conv_db = tmp_path / "disposable.db"
    _make_main_db(conv_db, [("c1", [("hello", "world")])])
    with pytest.raises(UserInputError, match="conversation database"):
        clear_index(embed_db_path=conv_db, db_path=conv_db)
    assert conv_db.exists()

    # 2. Passing a conversation DB without db_path is still caught by schema inspection.
    with pytest.raises(UserInputError, match="conversation tables"):
        clear_index(embed_db_path=conv_db)
    assert conv_db.exists()

    # 3. Default main DB path is refused even before it exists.
    def_db = default_db_path()
    with pytest.raises(UserInputError, match="conversation database"):
        clear_index(embed_db_path=def_db)

    # 4. Non-SQLite file and arbitrary SQLite DB without embeddings schema are refused.
    notes = tmp_path / "notes.txt"
    notes.write_text("important notes")
    with pytest.raises(UserInputError, match="Refusing to clear"):
        clear_index(embed_db_path=notes)
    assert notes.read_text() == "important notes"

    other_sqlite = tmp_path / "other.db"
    conn = sqlite3.connect(other_sqlite)
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    with pytest.raises(UserInputError, match="embeddings index schema"):
        clear_index(embed_db_path=other_sqlite)
    assert other_sqlite.exists()

    # 5. Symlink to a valid embeddings DB is refused and directs caller to real path;
    #    both symlink alias and underlying index + sidecars remain intact.
    from siftd.storage.vector_sidecar import sidecar_path

    real_edb = tmp_path / "real_embed.db"
    ix.build_embeddings_index(db_path=conv_db, embed_db_path=real_edb)
    alias_edb = tmp_path / "alias_embed.db"
    alias_edb.symlink_to(real_edb)
    with pytest.raises(UserInputError, match=str(real_edb.resolve())) as exc_info:
        clear_index(embed_db_path=alias_edb, db_path=conv_db)
    assert str(real_edb.resolve()) in (exc_info.value.hint or "")
    assert alias_edb.is_symlink()
    assert real_edb.exists()
    assert sidecar_path(real_edb).exists()


def test_unpaired_db_refused_without_pruning_default_index(tmp_path, fake_backend):
    from siftd.api import clear_index
    from siftd.errors import UserInputError
    from siftd.paths import db_path as default_db_path
    from siftd.paths import embeddings_db_path as default_embed_path

    def_db = default_db_path()
    def_db.parent.mkdir(parents=True, exist_ok=True)
    _make_main_db(def_db, [("c1", [("keep one", "ans one")]), ("c2", [("keep two", "ans two")])])
    ix.build_embeddings_index()

    def_edb = default_embed_path()
    conn = open_embeddings_db(def_edb, read_only=True)
    assert chunk_count(conn) == 2
    conn.close()

    alt_db = tmp_path / "alt.db"
    _make_main_db(alt_db, [("other", [("different", "corpus")])])
    with pytest.raises(UserInputError, match="no paired embeddings database"):
        ix.build_embeddings_index(db_path=alt_db)
    with pytest.raises(UserInputError, match="no paired embeddings database"):
        clear_index(db_path=alt_db)

    assert def_edb.exists()
    conn = open_embeddings_db(def_edb, read_only=True)
    try:
        assert chunk_count(conn) == 2
    finally:
        conn.close()


def test_build_passes_allow_download_flag(tmp_path, monkeypatch):
    db = tmp_path / "main.db"
    edb = tmp_path / "e.db"
    _make_main_db(db, [("c1", [("hello", "world")])])

    calls = []
    def fake_get_backend(**kw):
        calls.append(kw)
        class FakeBackend:
            name = "fake"
            model = "test-model"
            dimension = 3
            dimensions = 3
            def embed_documents(self, docs):
                return [[0.1, 0.2, 0.3] for _ in docs]
        return FakeBackend()

    monkeypatch.setattr(ix, "get_backend", fake_get_backend)

    ix.build_embeddings_index(db_path=db, embed_db_path=edb)
    assert calls[-1].get("allow_download", False) is False

    ix.build_embeddings_index(db_path=db, embed_db_path=edb, allow_download=True)
    assert calls[-1].get("allow_download") is True




def test_egress_notice_skips_loopback_urls(tmp_path, monkeypatch):
    import siftd.config as config
    from siftd.embeddings import egress

    assert egress._is_loopback_url("http://localhost:11434/v1") is True
    assert egress._is_loopback_url("http://127.0.0.1:8080/v1") is True
    assert egress._is_loopback_url("http://[::1]:8080/v1") is True
    assert egress._is_loopback_url("https://api.voyageai.com/v1") is False
    assert egress._is_loopback_url("") is False

    monkeypatch.setattr(config, "get_config_table", lambda prefix: {"backend": "ollama", "model": "nomic-embed-text"} if prefix == "embed" else None)
    assert egress.pending_egress_notice("remote:ollama", tmp_path / "e.db") is None


def test_egress_notice_renotifies_on_provider_switch_and_rebuild(tmp_path, monkeypatch):
    import siftd.config as config
    from siftd.embeddings import egress

    edb = tmp_path / "e.db"
    open_embeddings_db(edb).close()

    table = {"backend": "voyage", "api_key": "k"}
    monkeypatch.setattr(config, "get_config_table", lambda prefix: dict(table) if prefix == "embed" else None)

    notice = egress.pending_egress_notice("remote:voyage", edb)
    assert notice is not None and "voyage" in notice

    egress.mark_egress_notified(edb, "remote:voyage")
    assert egress.pending_egress_notice("remote:voyage", edb) is None
    assert egress.pending_egress_notice("remote:voyage", edb, rebuild=True) is not None

    table["backend"] = "openai"
    notice2 = egress.pending_egress_notice("remote:openai", edb)
    assert notice2 is not None and "openai" in notice2

