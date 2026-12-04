"""Rendering tests for 'siftd embed --status' without loading an embedding model."""

import argparse
import json
from pathlib import Path
from typing import Any

import pytest
from fakes.embedding_corpus import index_metadata, make_corpus

from siftd.cli import main
from siftd.cli.embed import _embed_status
from siftd.embeddings.indexer import EmbedIndexStatus


def _status(**over) -> EmbedIndexStatus:
    base: dict[str, Any] = dict(
        configured_backend="fastembed",
        configured_usable=True,
        configured_reason="local fastembed backend installed",
        index_exists=True,
        needs_rebuild=False,
        stored_backend="fastembed",
        stored_model="BAAI/bge-small-en-v1.5",
        stored_dimension=384,
        schema_version=2,
        strategy="exchange-window",
        built_at="2026-07-04T00:00:00Z",
        total_chunks=10,
        backend_mismatch=False,
        stored_backend_config="fastembed",
        chunk_counts={"exchange": 10},
        conversations_indexed=5,
        conversations_total=5,
        conversations_stale=0,
        db_size_bytes=2048,
        compat=[],
    )
    base.update(over)
    return EmbedIndexStatus(**base)


def _args(**over) -> argparse.Namespace:
    d = dict(db=None, embed_db=None, rebuild=False, status=True, json=False)
    d.update(over)
    return argparse.Namespace(**d)


def _run(monkeypatch, capsys, report):
    monkeypatch.setattr("siftd.api.embed_status", lambda **_k: report)
    rc = _embed_status(_args(), Path("/x/main.db"), Path("/x/embed.db"))
    cap = capsys.readouterr()
    return rc, cap.out + cap.err


def test_empty_index_renders_not_built_never_rebuild(monkeypatch, capsys):
    rc, text = _run(monkeypatch, capsys, _status(total_chunks=0, conversations_stale=5))
    assert rc == 0
    assert "not built" in text
    assert "outdated" not in text and "vNone" not in text and "rebuild" not in text.lower()


@pytest.mark.parametrize(("metadata", "schema", "hint"), [
    ({"schema_version": None}, "v1", "siftd embed --rebuild"),
    ({"schema_version": "2"}, "v2", "keeping every vector: siftd embed"),
    ({"backend": "remote:voyage"}, "v3", "embed.backend = voyage"),
], ids=["v1-rebuild", "v2-upgrade", "backend-mismatch"])
def test_status_prints_schema_on_stdout_and_advice_on_stderr(
    tmp_path, monkeypatch, capsys, metadata, schema, hint
):
    from siftd.config import set_config

    db, index = make_corpus(tmp_path, monkeypatch)
    set_config("embed.backend", "fastembed")
    index_metadata(index, **metadata)
    assert main(["--db", str(db), "embed", "--status"]) == 0
    out, err = capsys.readouterr()
    schema_line, = (line for line in out.splitlines() if line.strip().startswith("Schema"))
    assert schema_line.split()[-1] == schema
    assert hint in err
    if schema == "v2":
        assert "--rebuild" not in err
    if "backend" in metadata:
        assert "built with backend remote:voyage" in err


def test_status_json_serializes_new_fields(monkeypatch, capsys):
    monkeypatch.setattr(
        "siftd.api.embed_status",
        lambda **_k: _status(backend_mismatch=True, stored_backend_config="voyage"),
    )
    rc = _embed_status(_args(json=True), Path("/x/main.db"), Path("/x/embed.db"))
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["backend_mismatch"] is True
    assert data["stored_backend_config"] == "voyage"
    assert data["schema_version"] == 2
