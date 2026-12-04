"""Real temporary indexes backed by a deterministic stand-in for model inference."""

import sqlite3
from contextlib import closing

import pytest
from conftest import make_db

from fakes.embeddings import FakeBackend
from siftd.api.ingest import run_rebuild_fts
from siftd.api.search import build_index
from siftd.embeddings.availability import EmbedStatus
from siftd.paths import embeddings_db_path


class NoReembedding(FakeBackend):
    def embed_documents(self, texts):
        pytest.fail("existing chunks must not be sent for embedding")


def use_backend(monkeypatch, backend):
    status_fn = lambda: EmbedStatus(backend.name, True, "test backend", backend.model)  # noqa: E731
    monkeypatch.setattr("siftd.embeddings.base.resolve_backend", lambda **_kw: backend)
    monkeypatch.setattr("siftd.embeddings.availability.embedding_status", status_fn)
    monkeypatch.setattr("siftd.embeddings.embedding_status", status_fn)


def make_corpus(tmp_path, monkeypatch, *, built=True):
    from siftd.config import set_config

    monkeypatch.setenv("SIFTD_SERVE_DELEGATE", "0")
    db = make_db(tmp_path / "main.db", conversations=[
        dict(external_id="example", prompt_text="needle", response_text="thread"),
    ])
    set_config("db.path", str(db))
    run_rebuild_fts(db_path=db)
    index = embeddings_db_path()
    if built:
        use_backend(monkeypatch, FakeBackend("fastembed", "bge-small"))
        build_index(db_path=db, embed_db_path=index)
    return db, index


def index_metadata(index, **overrides):
    with closing(sqlite3.connect(index)) as conn, conn:
        for key, value in overrides.items():
            if value is None:
                conn.execute("DELETE FROM index_meta WHERE key = ?", (key,))
            else:
                conn.execute("INSERT OR REPLACE INTO index_meta VALUES (?, ?)", (key, value))


def as_v2(index):
    with closing(sqlite3.connect(index)) as conn, conn:
        conn.execute("DROP TABLE chunk_events")
        conn.execute("UPDATE index_meta SET value = '2' WHERE key = 'schema_version'")
