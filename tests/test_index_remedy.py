"""Index compatibility advice and recovery, through the search, embed, and doctor commands."""

import json
import sqlite3
from contextlib import closing

import pytest
from fakes.embedding_corpus import NoReembedding, as_v2, index_metadata, make_corpus, use_backend

from siftd.cli import main
from siftd.config import set_config
from siftd.storage.embeddings import chunks_for_events, open_embeddings_db


@pytest.mark.parametrize(("kind", "metadata", "command", "resolution", "hint"), [
    ("schema-upgradable", {"schema_version": "2"}, "siftd embed", "run", "keeping every vector"),
    ("schema-too-old", {"schema_version": None}, "siftd embed --rebuild", "run", "no in-place upgrade"),
    ("schema-newer", {"schema_version": "4"}, None, "upgrade-siftd", "Upgrade siftd"),
    ("missing-metadata", {"model": None}, "siftd embed --rebuild", "run", "self-describing index"),
    ("backend-mismatch", {"backend": "remote:voyage", "model": "voyage-3"}, None, "configure", "embed.backend = voyage"),
    ("model-mismatch", {"model": "other-model"}, None, "configure", "embed.model"),
    ("dimension-mismatch", {"dimension": "99"}, None, "configure", "embed.dimensions"),
], ids=["v2", "v1", "newer", "missing-model", "backend", "model", "dimension"])
def test_search_status_and_doctor_report_actionable_remedy(
    tmp_path, monkeypatch, capsys, kind, metadata, command, resolution, hint
):
    db, index = make_corpus(tmp_path, monkeypatch)
    index_metadata(index, **metadata)
    if kind == "schema-too-old":
        with closing(sqlite3.connect(index)) as conn, conn:
            conn.execute("DROP TABLE indexed_state")
    rebuilds = command == "siftd embed --rebuild"
    severity = "info" if kind == "schema-upgradable" else "warning"

    def run_json(*args):
        assert main(["--db", str(db), *args, "--json"]) == 0
        out, err = capsys.readouterr()
        assert err == ""
        return json.loads(out)

    search = run_json("search", "--mode", "hybrid", "needle")
    assert search["mode"] == "fts"
    assert search["result_count"] == 1
    assert "needle" in search["results"][0]["text"]
    caveats = {finding["check"]: finding for finding in search["caveats"]}
    assert "search-degraded-unreachable" not in caveats
    finding = caveats["search-index-incompatible"]
    assert finding["context"]["kind"] == kind
    assert finding["fix_command"] == command
    if command:
        assert finding["hint"] is None
    else:
        assert hint in finding["hint"] and "siftd embed --rebuild" in finding["hint"]

    report = run_json("embed", "--status")
    assert report["needs_rebuild"] is rebuilds
    if kind == "schema-too-old":
        assert (report["conversations_indexed"], report["conversations_stale"]) == (0, 1)
    if kind == "dimension-mismatch":
        # Status does not load the configured model to compare vector widths.
        assert report["compat"] == []
    else:
        issue, = report["compat"]
        remedy = issue["remedy"]
        assert (remedy["kind"], remedy["command"], remedy["resolution"]) == (kind, command, resolution)
        assert remedy["severity"] == severity
        assert remedy["rebuilds"] is rebuilds
        assert hint in remedy["hint"]

    finding, = run_json("doctor", "run", "embeddings-compat")["findings"]
    assert finding["context"]["kind"] == kind and finding["severity"] == severity
    assert finding["fix_command"] == command and finding["fix_available"] is (command is not None)
    if command:
        assert finding["hint"] is None
    else:
        assert hint in finding["hint"] and hint not in finding["message"]


def test_explicit_semantic_does_not_silently_fall_back(tmp_path, monkeypatch, capsys):
    db, index = make_corpus(tmp_path, monkeypatch)
    as_v2(index)
    assert main(["--db", str(db), "search", "--mode", "semantic", "needle"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "siftd embed" in err and "--rebuild" not in err


@pytest.mark.parametrize("matching", [True, False], ids=["matching", "wrong-backend"])
def test_embed_upgrades_v2_without_replacing_vectors(tmp_path, monkeypatch, capsys, matching):
    db, index = make_corpus(tmp_path, monkeypatch)
    as_v2(index)
    with closing(sqlite3.connect(db)) as conn:
        event_ids = [row[0] for row in conn.execute("SELECT id FROM events")]
    with closing(sqlite3.connect(index)) as conn:
        vectors = conn.execute("SELECT id, embedding FROM chunks ORDER BY id").fetchall()
    use_backend(monkeypatch, NoReembedding("fastembed" if matching else "remote:voyage", "bge-small"))

    args = ["--db", str(db), "embed"]
    assert main(args) == (0 if matching else 1)
    out, err = capsys.readouterr()
    if matching:
        assert "up to date" in out
    else:
        assert out == ""
        assert "embed.backend = fastembed" in err
        use_backend(monkeypatch, NoReembedding("fastembed", "bge-small"))

    with closing(open_embeddings_db(index, read_only=True)) as conn:
        assert [tuple(row) for row in conn.execute("SELECT id, embedding FROM chunks ORDER BY id")] == vectors
        assert len(event_ids) == 2
        covering = chunks_for_events(conn, event_ids)
        assert {event: [chunk["chunk_id"] for chunk in chunks] for event, chunks in covering.items()} == {
            event: [vectors[0][0]] for event in event_ids
        }
    assert main(["--db", str(db), "search", "--mode", "semantic", "needle", "--json"]) == 0
    search = json.loads(capsys.readouterr().out)
    assert search["mode"] == "semantic" and search["result_count"] == 1

    assert main(args) == 0
    assert "up to date" in capsys.readouterr().out


@pytest.mark.parametrize("built", [False, True], ids=["unbuilt", "current"])
def test_embed_status_does_not_recommend_unnecessary_repairs(tmp_path, monkeypatch, capsys, built):
    db, _ = make_corpus(tmp_path, monkeypatch, built=built)
    assert main(["--db", str(db), "embed", "--status", "--json"]) == 0
    out, err = capsys.readouterr()
    assert err == ""
    report = json.loads(out)
    assert report["total_chunks"] == int(built)
    assert report["compat"] == [] and report["needs_rebuild"] is False


def test_v2_status_advises_upgrade_even_without_an_installed_backend(tmp_path, monkeypatch, capsys):
    with monkeypatch.context() as patch:
        db, index = make_corpus(tmp_path, patch)
    as_v2(index)
    set_config("embed.backend", "off")
    assert main(["--db", str(db), "embed", "--status", "--json"]) == 0
    out, err = capsys.readouterr()
    assert err == ""
    report = json.loads(out)
    assert report["configured_usable"] is False
    issue, = report["compat"]
    assert issue["remedy"]["kind"] == "schema-upgradable"
    assert issue["remedy"]["command"] == "siftd embed"
