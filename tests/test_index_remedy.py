"""One embeddings remedy from the real index through search, status, and doctor."""

import json
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import make_db
from fakes.embeddings import FakeBackend

from siftd.cli import main
from siftd.storage.embeddings import (
    INDEX_COMPAT_KINDS,
    IndexCompatError,
    index_compat_issues,
    index_remedy,
    open_embeddings_db,
    set_meta,
    store_chunk,
    validate_index_compat,
)

CURRENT = 3
DIM = 3
BACKEND = "fastembed"
MODEL = "bge-small"

# Each condition must be reachable from a real file. Only the middle column is
# executable by doctor fix; a configuration decision must not trigger a rebuild.
REMEDIES = {
    "schema-upgradable": ({"schema_version": "2"}, "siftd embed", False),
    "schema-too-old": ({"schema_version": None}, "siftd embed --rebuild", True),
    "schema-newer": ({"schema_version": "4"}, None, False),
    "missing-metadata": ({"model": None}, "siftd embed --rebuild", True),
    "backend-mismatch": ({"backend": "remote:voyage"}, None, False),
    "model-mismatch": ({"model": "other-model"}, None, False),
    "dimension-mismatch": ({"dimension": "99"}, None, False),
}


def _index(tmp_path: Path, name: str = "e.db", **overrides) -> Path:
    """A populated index whose stored identity is current, minus ``overrides``."""
    path = tmp_path / name
    conn = open_embeddings_db(path)
    try:
        meta = {
            "schema_version": str(CURRENT),
            "backend": BACKEND,
            "model": MODEL,
            "dimension": str(DIM),
        }
        meta.update(overrides)
        for key, value in meta.items():
            if value is None:
                conn.execute("DELETE FROM index_meta WHERE key = ?", (key,))
            else:
                set_meta(conn, key, value)
        store_chunk(conn, "c1", "exchange", "hello", [0.1] * DIM, source_ids=["e1"])
        conn.commit()
    finally:
        conn.close()
    return path


@pytest.fixture
def embedding_corpus(tmp_path, monkeypatch):
    from siftd.api.ingest import run_rebuild_fts
    from siftd.paths import embeddings_db_path

    backend = FakeBackend(BACKEND, MODEL, DIM)
    monkeypatch.setattr("siftd.api.embeddings_available", lambda: True)
    monkeypatch.setattr("siftd.embeddings.embeddings_available", lambda: True)
    monkeypatch.setattr("siftd.embeddings.base.get_backend", lambda **_: backend)
    monkeypatch.setattr("siftd.embeddings.availability.embedding_status", lambda: SimpleNamespace(
        backend=BACKEND, usable=True, reason="test backend", model=MODEL,
    ))
    db = make_db(tmp_path / "main.db", conversations=[dict(external_id="example", prompt_text="needle")])
    run_rebuild_fts(db_path=db)
    embed = embeddings_db_path()
    embed.parent.mkdir(parents=True)
    return db, embed


def test_remedy_table_covers_every_compat_kind():
    assert set(REMEDIES) == set(INDEX_COMPAT_KINDS)
    with pytest.raises(ValueError, match="unknown index compat kind"):
        index_remedy("not-a-kind")


@pytest.mark.parametrize("kind", REMEDIES)
def test_search_status_and_doctor_agree_on_the_remedy(kind, embedding_corpus, capsys):
    db, embed = embedding_corpus
    overrides, command, rebuilds = REMEDIES[kind]
    _index(embed.parent, embed.name, **overrides)
    remedy = index_remedy(kind, stored_backend_config="voyage" if kind == "backend-mismatch" else None)
    assert remedy.kind == kind and remedy.command == command and remedy.rebuilds is rebuilds
    assert remedy.hint and remedy.severity in ("info", "warning")
    if kind == "schema-upgradable":
        assert "--rebuild" not in remedy.hint
        # Doctor fix can execute this command, but it must not select a re-embed.
        from siftd.cli.data import _FIX_REGISTRY

        assert "Rebuild" not in _FIX_REGISTRY[command][0]
    if kind == "backend-mismatch":
        assert "embed.backend = voyage" in remedy.hint
    if command is None:
        assert "siftd embed --rebuild" in remedy.hint  # A choice, not an instruction.

    with closing(open_embeddings_db(embed, read_only=True)) as conn:
        with pytest.raises(IndexCompatError) as exc:
            validate_index_compat(conn, BACKEND, MODEL, DIM, CURRENT)
    assert exc.value.kind == kind
    assert exc.value.hint == remedy.hint
    assert "\n" not in str(exc.value) and "  " not in str(exc.value)

    def run_json(*args):
        assert main(["--db", str(db), *args, "--json"]) == 0
        out, err = capsys.readouterr()
        assert err == ""
        return json.loads(out)

    search = run_json("search", "--mode", "hybrid", "needle")
    assert search["mode"] == "fts" and search["result_count"] > 0
    caveats = {finding["check"]: finding for finding in search["caveats"]}
    assert "search-degraded-unreachable" not in caveats
    assert remedy.hint in caveats["search-index-incompatible"]["message"]
    assert caveats["search-index-incompatible"]["fix_command"] == command

    report = run_json("embed", "--status")
    if kind == "dimension-mismatch":  # Status never resolves a live backend.
        assert report["compat"] == []
    else:
        issue, = report["compat"]
        assert issue["remedy"]["kind"] == kind
        assert issue["remedy"]["hint"] == remedy.hint
        assert report["needs_rebuild"] is rebuilds

    finding, = run_json("doctor", "run", "embeddings-compat")["findings"]
    assert finding["context"]["kind"] == kind and finding["severity"] == remedy.severity
    assert finding["fix_command"] == command and finding["fix_available"] is (command is not None)
    if command is None:
        assert remedy.hint in finding["message"]


def test_explicit_semantic_does_not_silently_fall_back(embedding_corpus, capsys):
    db, embed = embedding_corpus
    _index(embed.parent, embed.name, schema_version="2")
    assert main(["--db", str(db), "search", "--mode", "semantic", "needle"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "siftd embed" in err and "--rebuild" not in err


@pytest.mark.parametrize("matching", [True, False], ids=["upgrade", "upgrade-then-refuse-mismatch"])
def test_v2_upgrade_preserves_vectors_and_backfills_bridge(tmp_path, matching):
    from siftd.embeddings.indexer import IncrementalCompatError, _validate_incremental_compat

    with closing(open_embeddings_db(_index(tmp_path, schema_version="2"))) as conn:
        conn.execute("DELETE FROM chunk_events")  # Faithful v2 has no bridge.
        conn.commit()
        before = conn.execute("SELECT embedding FROM chunks ORDER BY rowid").fetchall()
        backend = FakeBackend(BACKEND, MODEL, DIM) if matching else FakeBackend("remote:voyage")

        if matching:
            assert _validate_incremental_compat(conn, backend) == "2→3"
            assert _validate_incremental_compat(conn, backend) is None
        else:
            with pytest.raises(IncrementalCompatError) as exc:
                _validate_incremental_compat(conn, backend)
            assert exc.value.kind == "backend-mismatch"

        assert conn.execute("SELECT value FROM index_meta WHERE key = 'schema_version'").fetchone()[0] == "3"
        assert conn.execute("SELECT COUNT(*) FROM chunk_events").fetchone()[0] == 1
        assert conn.execute("SELECT embedding FROM chunks ORDER BY rowid").fetchall() == before


@pytest.mark.parametrize("populated", [False, True])
def test_current_or_unbuilt_index_needs_no_remedy(tmp_path, populated):
    path = _index(tmp_path) if populated else tmp_path / "empty.db"
    with closing(open_embeddings_db(path)) as conn:
        assert validate_index_compat(conn, BACKEND, MODEL, DIM, CURRENT) is None


@pytest.mark.parametrize(("identity", "kind"), [
    (dict(stored_schema="2", stored_backend=BACKEND, stored_model=MODEL, stored_dimension=str(DIM)),
     "schema-upgradable"),
    (dict(stored_schema="3", stored_backend="remote:voyage", stored_model="voyage-3",
          backend_name=BACKEND, backend_model=MODEL), "backend-mismatch"),
])
def test_one_root_cause_without_a_live_backend_or_with_backend_drift(identity, kind):
    assert [i.kind for i in index_compat_issues(current_schema_version=CURRENT, **identity)] == [kind]


def test_no_surface_hardcodes_a_rebuild():
    """Ratchet: the remedy string lives in one module (plus the fix registry
    that maps commands to actions and the help text that documents the flag)."""
    import siftd

    root = Path(siftd.__file__).parent
    allowed = {
        "storage/embeddings.py",  # the remedy source
        "cli/data.py",            # _FIX_REGISTRY: command → action mapping
        "cli/embed.py",           # --rebuild's own help/epilog
        "cli/install.py",         # install flow's own guidance
        "embeddings/base.py",     # docstring prose about switching backends
        "cli/search.py",          # removed-flag note pointing at `siftd embed`
    }
    offenders = [
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if "siftd embed --rebuild" in p.read_text()
        and str(p.relative_to(root)) not in allowed
    ]
    assert offenders == [], (
        "these modules phrase their own embeddings remedy instead of reading "
        f"index_remedy(): {offenders}"
    )


@pytest.mark.parametrize(("available", "requested", "nudges"), [
    (False, "auto", True), (False, "fts", False), (True, "auto", False), (False, None, True),
])
def test_install_nudge_only_when_embeddings_were_unavailable_and_not_declined(monkeypatch, available, requested, nudges):
    from siftd.api.caveats import _search_mode_degraded_caveats
    from siftd.domain.search_types import SearchView

    monkeypatch.setattr("siftd.embeddings.availability.embeddings_available", lambda: available)
    params = {"mode": "fts"}
    if requested is not None:
        params["requested_mode"] = requested
    sv = SearchView(results=[{"conversation_id": "c"}], view="chunks")
    assert len(_search_mode_degraded_caveats(_op(params), sv, None)) == int(nudges)


def test_around_hint_keeps_provenance_without_selling_installed_embeddings(monkeypatch):
    from siftd.api.caveats import _search_fts5_around_turn_index_caveats
    from siftd.domain.search_types import SearchView

    monkeypatch.setattr("siftd.embeddings.availability.embeddings_available", lambda: True)
    sv = SearchView(results=[{"conversation_id": "c"}], view="chunks")
    op = _op({"mode": "fts", "around": "phrase", "requested_mode": "auto"})
    finding, = _search_fts5_around_turn_index_caveats(op, sv, None)
    assert "FTS5 match position" in finding.message
    assert "siftd install embed" not in finding.message


def _op(params: dict | None = None):
    from types import SimpleNamespace

    return SimpleNamespace(params=params if params is not None else {"mode": "hybrid"})
