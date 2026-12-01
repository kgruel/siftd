"""One remedy for an unusable embeddings index, consumed by every surface (B3/B4).

`siftd search`, `siftd embed --status` and `siftd doctor` used to each phrase their
own fix for the same condition, and disagreed: a v2 index that `siftd embed`
upgrades in place (keeping every vector) was sent to `siftd embed --rebuild` — a
full re-embed — by two of the three, and `doctor fix` would have *run* it.

The remedy now lives in one function. These tests pin:
  - the truth about which transitions are upgradable (fixtures, not prose);
  - that each surface reports exactly what `index_remedy` decided (the ratchet
    walks `INDEX_COMPAT_KINDS`, so a new condition cannot be added without
    deciding its remedy in one place);
  - the error *shape* (facts in the message, remedy on `hint`, no layout);
  - search degrading to keyword search with a caveat instead of exiting 1.
"""

import sqlite3
from pathlib import Path

import pytest

from siftd.storage.embeddings import (
    INDEX_COMPAT_KINDS,
    IndexCompatError,
    index_compat_issues,
    index_remedy,
    open_embeddings_db,
    read_index_identity,
    set_meta,
    store_chunk,
    validate_index_compat,
)

CURRENT = 3
DIM = 3
BACKEND = "fastembed"
MODEL = "bge-small"

# Stored-metadata shape per condition. The fixture *is* the claim: each kind is
# reachable from a real index file, not only from a constructor argument.
CONDITIONS: dict[str, dict] = {
    "schema-upgradable": {"schema_version": "2"},
    "schema-too-old": {"schema_version": None},
    "schema-newer": {"schema_version": "4"},
    "missing-metadata": {"model": None},
    "backend-mismatch": {"backend": "remote:voyage"},
    "model-mismatch": {"model": "other-model"},
    "dimension-mismatch": {"dimension": "99"},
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


def _issues_for(tmp_path: Path, kind: str):
    path = _index(tmp_path, name=f"{kind}.db", **CONDITIONS[kind])
    conn = open_embeddings_db(path, read_only=True)
    try:
        identity = read_index_identity(conn)
        assert identity.pop("chunk_count") == 1
        return path, index_compat_issues(
            current_schema_version=CURRENT,
            backend_name=BACKEND,
            backend_model=MODEL,
            backend_dimension=DIM,
            **identity,
        )
    finally:
        conn.close()


class TestRemedySource:
    def test_every_kind_has_a_remedy(self):
        for kind in INDEX_COMPAT_KINDS:
            remedy = index_remedy(kind)
            assert remedy.kind == kind
            assert remedy.hint
            assert remedy.severity in ("info", "warning")

    def test_unknown_kind_is_a_programming_error(self):
        with pytest.raises(ValueError, match="unknown index compat kind"):
            index_remedy("not-a-kind")

    def test_v2_is_the_cheap_path(self):
        """The whole point: a v2 index is upgraded, never re-embedded."""
        remedy = index_remedy("schema-upgradable")
        assert remedy.command == "siftd embed"
        assert remedy.rebuilds is False
        assert "--rebuild" not in remedy.hint

    @pytest.mark.parametrize("kind", ["schema-too-old", "missing-metadata"])
    def test_only_unupgradable_conditions_prescribe_a_rebuild(self, kind):
        remedy = index_remedy(kind)
        assert remedy.command == "siftd embed --rebuild"
        assert remedy.rebuilds is True

    @pytest.mark.parametrize(
        "kind", ["backend-mismatch", "model-mismatch", "dimension-mismatch", "schema-newer"]
    )
    def test_config_decisions_carry_no_executable_command(self, kind):
        """`doctor fix` must never start a multi-hour re-embed over a config change."""
        remedy = index_remedy(kind)
        assert remedy.command is None
        assert "siftd embed --rebuild" in remedy.hint  # still offered, as a choice

    def test_backend_remedy_names_the_config_value_to_restore(self):
        remedy = index_remedy("backend-mismatch", stored_backend_config="voyage")
        assert "embed.backend = voyage" in remedy.hint

    def test_every_kind_is_reachable_from_a_real_index(self, tmp_path):
        seen = set()
        for kind in INDEX_COMPAT_KINDS:
            _, issues = _issues_for(tmp_path, kind)
            assert issues, f"{kind}: no issue produced"
            seen.add(issues[0].kind)
        assert seen == set(INDEX_COMPAT_KINDS)

    def test_a_current_index_has_no_issues(self, tmp_path):
        path = _index(tmp_path)
        conn = open_embeddings_db(path, read_only=True)
        try:
            identity = read_index_identity(conn)
            identity.pop("chunk_count")
            assert index_compat_issues(
                current_schema_version=CURRENT,
                backend_name=BACKEND,
                backend_model=MODEL,
                backend_dimension=DIM,
                **identity,
            ) == []
        finally:
            conn.close()

    def test_an_empty_index_is_unbuilt_not_incompatible(self, tmp_path):
        """No chunks → identity metadata isn't stamped yet; nothing to compare."""
        path = tmp_path / "empty.db"
        conn = open_embeddings_db(path)
        conn.commit()
        try:
            assert validate_index_compat(conn, BACKEND, MODEL, DIM, CURRENT) is None
        finally:
            conn.close()

    def test_unknown_current_backend_still_reports_schema(self):
        """`embed --status` resolves no live backend; the schema verdict still stands,
        and nothing it cannot compare is reported as a mismatch."""
        issues = index_compat_issues(
            current_schema_version=CURRENT,
            stored_schema="2",
            stored_backend=BACKEND,
            stored_model=MODEL,
            stored_dimension=str(DIM),
        )
        assert [i.kind for i in issues] == ["schema-upgradable"]

    def test_a_backend_swap_reports_one_cause_not_two(self, tmp_path):
        issues = index_compat_issues(
            current_schema_version=CURRENT,
            stored_schema=str(CURRENT),
            stored_backend="remote:voyage",
            stored_model="voyage-3",
            backend_name=BACKEND,
            backend_model=MODEL,
        )
        assert [i.kind for i in issues] == ["backend-mismatch"]


class TestUpgradeTruth:
    """What `siftd embed` actually does to a v2 index — the claim behind the remedy."""

    def test_plain_embed_upgrades_v2_in_place_keeping_vectors(self, tmp_path):
        from siftd.embeddings.indexer import _validate_incremental_compat

        path = _index(tmp_path, schema_version="2")
        conn = open_embeddings_db(path)
        try:
            conn.execute("DELETE FROM chunk_events")  # faithful v2: no bridge rows
            conn.commit()
            before = [r[0] for r in conn.execute("SELECT embedding FROM chunks ORDER BY rowid")]

            backend = type("B", (), {"name": BACKEND, "model": MODEL, "dimension": DIM})()
            assert _validate_incremental_compat(conn, backend) == "2\u21923"

            after = [r[0] for r in conn.execute("SELECT embedding FROM chunks ORDER BY rowid")]
            assert after == before
            assert conn.execute("SELECT COUNT(*) FROM chunk_events").fetchone()[0] == 1
            assert _validate_incremental_compat(conn, backend) is None
        finally:
            conn.close()

    def test_the_cheap_path_needs_the_matching_backend(self, tmp_path):
        """`siftd embed` upgrades the schema, then still refuses a mixed-identity index —
        which is why a mismatch remedy names the config change, not just a command."""
        from siftd.embeddings.indexer import IncrementalCompatError, _validate_incremental_compat

        path = _index(tmp_path, schema_version="2")
        conn = open_embeddings_db(path)
        try:
            other = type("B", (), {"name": "remote:voyage", "model": "v3", "dimension": DIM})()
            with pytest.raises(IncrementalCompatError) as exc:
                _validate_incremental_compat(conn, other)
            assert exc.value.kind == "backend-mismatch"
            # The schema upgrade itself still landed — it costs nothing and needs no model.
            assert conn.execute(
                "SELECT value FROM index_meta WHERE key = 'schema_version'"
            ).fetchone()[0] == "3"
        finally:
            conn.close()


class TestErrorShape:
    """B4: facts in the message, remedy on the hint channel, no layout in storage."""

    @pytest.mark.parametrize("kind", list(CONDITIONS))
    def test_message_is_one_line_and_hint_carries_the_remedy(self, tmp_path, kind):
        path, _issues = _issues_for(tmp_path, kind)
        conn = open_embeddings_db(path, read_only=True)
        try:
            with pytest.raises(IndexCompatError) as exc:
                validate_index_compat(conn, BACKEND, MODEL, DIM, CURRENT)
        finally:
            conn.close()
        err = exc.value
        assert "\n" not in str(err)
        assert "  " not in str(err), "no indented fact lines in the message"
        assert err.hint == index_remedy(kind, stored_backend_config=_stored_cfg(kind)).hint
        assert err.kind == kind


def _stored_cfg(kind: str) -> str | None:
    """The config token a backend-mismatch remedy names (``remote:`` stripped)."""
    return "voyage" if kind == "backend-mismatch" else None


class TestEverySurfaceAgrees:
    """The ratchet: search, `embed --status` and doctor all report `index_remedy`."""

    @pytest.mark.parametrize("kind", list(CONDITIONS))
    def test_three_surfaces_one_remedy(self, tmp_path, monkeypatch, kind):
        path, issues = _issues_for(tmp_path, kind)
        expected = index_remedy(kind, stored_backend_config=_stored_cfg(kind))

        # 1. search (the read path) — error/caveat hint.
        conn = open_embeddings_db(path, read_only=True)
        try:
            with pytest.raises(IndexCompatError) as exc:
                validate_index_compat(conn, BACKEND, MODEL, DIM, CURRENT)
        finally:
            conn.close()
        assert exc.value.hint == expected.hint

        # 2. siftd embed --status
        from siftd.embeddings.indexer import embed_index_status

        main_db = tmp_path / "main.db"
        _empty_main_db(main_db)
        monkeypatch.setattr(
            "siftd.embeddings.availability.embedding_status",
            lambda: type("S", (), {
                "backend": BACKEND, "usable": True, "reason": "test", "model": MODEL,
            })(),
        )
        report = embed_index_status(db_path=main_db, embed_db_path=path)
        if kind == "dimension-mismatch":
            # --status resolves no live backend, so it knows no width to compare.
            assert report.compat == []
        else:
            assert [i.kind for i in report.compat] == [kind]
            assert report.compat[0].hint == expected.hint
            assert report.needs_rebuild is expected.rebuilds

        # 3. siftd doctor (and therefore `doctor fix`, which runs fix_command)
        findings = _doctor_findings(tmp_path, path, monkeypatch)
        assert [f.context["kind"] for f in findings] == [kind]
        assert findings[0].fix_command == expected.command
        assert findings[0].fix_available is (expected.command is not None)
        assert findings[0].severity == expected.severity
        if expected.command is None:
            assert expected.hint in findings[0].message

    def test_doctor_fix_never_rebuilds_an_upgradable_index(self, tmp_path, monkeypatch):
        """B3's harm: `doctor fix` must not start a corpus re-embed for a v2 index."""
        from siftd.cli.data import _FIX_REGISTRY

        path = _index(tmp_path, name="v2.db", schema_version="2")
        findings = _doctor_findings(tmp_path, path, monkeypatch)
        assert findings[0].fix_command == "siftd embed"
        assert findings[0].fix_command in _FIX_REGISTRY  # doctor fix can run it
        label, _fn = _FIX_REGISTRY[findings[0].fix_command]
        assert "Rebuild" not in label

    def test_no_surface_hardcodes_a_rebuild(self):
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


def _empty_main_db(path: Path) -> None:
    from siftd.storage.sqlite import open_database

    conn = open_database(path)
    conn.close()


def _doctor_findings(tmp_path: Path, embed_db: Path, monkeypatch):
    from siftd.doctor.checks.embeddings_compat import EmbeddingsCompatCheck
    from siftd.doctor.contract import CheckContext

    monkeypatch.setattr("siftd.embeddings.embeddings_available", lambda: True)
    monkeypatch.setattr(
        "siftd.embeddings.base.get_backend",
        lambda **_k: type("B", (), {"name": BACKEND, "model": MODEL, "dimension": DIM})(),
    )
    ctx = CheckContext(
        db_path=tmp_path / "main.db",
        embed_db_path=embed_db,
        adapters_dir=tmp_path,
        formatters_dir=tmp_path,
        queries_dir=tmp_path,
    )
    try:
        return EmbeddingsCompatCheck().run(ctx)
    finally:
        ctx.close()


class TestSearchDegrades:
    """A stale index is drift to fix, not a reason to refuse an answer FTS can give."""

    def _patch_engine(self, monkeypatch, exc):
        import siftd.api.search as api_search
        from siftd.domain.search_types import SearchChunk

        calls = []

        def _fake_search_chunks(_q, **kwargs):
            calls.append(kwargs["mode"])
            if kwargs["mode"] == "fts":
                return [SearchChunk(conversation_id="c1", score=0.5, text="t", chunk_type="fts5")]
            raise exc

        monkeypatch.setattr(api_search, "search_chunks", _fake_search_chunks)
        monkeypatch.setattr(api_search, "process_search_view", _passthrough_view)
        monkeypatch.setattr(api_search, "_capture_search", lambda *_a, **_k: None)
        monkeypatch.setattr("siftd.storage.sqlite.open_database", lambda *_a, **_k: _NullConn())
        return calls

    def test_hybrid_degrades_to_fts_with_the_kind_recorded(self, monkeypatch, tmp_path):
        import siftd.api.search as api_search

        err = IndexCompatError("stale", hint="h", kind="schema-upgradable")
        calls = self._patch_engine(monkeypatch, err)
        sv = api_search.search_view("q", db_path=tmp_path / "db.db", mode="hybrid")
        assert calls == ["hybrid", "fts"]
        assert sv.executed_mode == "fts"
        assert sv.degraded_reason == "schema-upgradable"
        assert sv.results

    def test_hybrid_preserves_contextual_backend_remedy(self, monkeypatch, tmp_path):
        import siftd.api.search as api_search
        from siftd.api.caveats import _search_index_incompatible_caveats

        remedy = index_remedy("backend-mismatch", stored_backend_config="voyage")
        self._patch_engine(monkeypatch, IndexCompatError(
            "backend drift", hint=remedy.hint, kind="backend-mismatch",
        ))
        sv = api_search.search_view("q", db_path=tmp_path / "db.db", mode="hybrid")
        findings = _search_index_incompatible_caveats(_op(), sv, None)
        assert remedy.hint in findings[0].message
        assert "<backend>" not in findings[0].message

    def test_explicit_semantic_still_errors(self, monkeypatch, tmp_path):
        import siftd.api.search as api_search

        err = IndexCompatError("stale", hint="h", kind="schema-upgradable")
        self._patch_engine(monkeypatch, err)
        with pytest.raises(IndexCompatError):
            api_search.search_view("q", db_path=tmp_path / "db.db", mode="semantic")

    def test_caveat_names_the_one_remedy(self):
        from siftd.api.caveats import _search_index_incompatible_caveats
        from siftd.domain.search_types import SearchView

        for kind in INDEX_COMPAT_KINDS:
            sv = SearchView(results=[{"conversation_id": "c"}], view="chunks",
                            executed_mode="fts", degraded_reason=kind)
            findings = _search_index_incompatible_caveats(_op(), sv, None)
            assert len(findings) == 1
            remedy = index_remedy(kind)
            assert remedy.hint in findings[0].message
            assert findings[0].fix_command == remedy.command

    def test_unreachable_caveat_yields_to_the_index_cause(self):
        """Both fire on executed_mode='fts'; only one of them is true at a time."""
        from siftd.api.caveats import _search_degraded_unreachable_caveats
        from siftd.domain.search_types import SearchView

        op = _op({"mode": "hybrid"})
        stale = SearchView(results=[{"conversation_id": "c"}], view="chunks",
                           executed_mode="fts", degraded_reason="schema-upgradable")
        unreachable = SearchView(results=[{"conversation_id": "c"}], view="chunks",
                                 executed_mode="fts")
        assert _search_degraded_unreachable_caveats(op, stale, None) == []
        assert len(_search_degraded_unreachable_caveats(op, unreachable, None)) == 1

    def test_no_caveat_without_a_degrade(self):
        from siftd.api.caveats import _search_index_incompatible_caveats
        from siftd.domain.search_types import SearchView

        sv = SearchView(results=[{"conversation_id": "c"}], view="chunks")
        assert _search_index_incompatible_caveats(_op(), sv, None) == []


class TestInstallNudge:
    """I7: don't sell embeddings to someone who declined them or already has them."""

    def _finding(self, monkeypatch, *, available, requested):
        from siftd.api.caveats import _search_mode_degraded_caveats
        from siftd.domain.search_types import SearchView

        monkeypatch.setattr(
            "siftd.embeddings.availability.embeddings_available", lambda: available
        )
        params = {"mode": "fts"}
        if requested is not None:
            params["requested_mode"] = requested
        sv = SearchView(results=[{"conversation_id": "c"}], view="chunks")
        return _search_mode_degraded_caveats(_op(params), sv, None)

    def test_resolved_fts_without_embeddings_nudges(self, monkeypatch):
        assert len(self._finding(monkeypatch, available=False, requested="auto")) == 1

    def test_explicit_fts_never_nudges(self, monkeypatch):
        assert self._finding(monkeypatch, available=False, requested="fts") == []

    def test_installed_embeddings_never_nudges(self, monkeypatch):
        """Installed-but-unindexed is the embeddings-stale producer's nudge (siftd embed)."""
        assert self._finding(monkeypatch, available=True, requested="auto") == []

    def test_absent_annotation_behaves_like_auto(self, monkeypatch):
        assert len(self._finding(monkeypatch, available=False, requested=None)) == 1

    def test_around_hint_keeps_provenance_drops_the_sale(self, monkeypatch):
        from siftd.api.caveats import _search_fts5_around_turn_index_caveats
        from siftd.domain.search_types import SearchView

        monkeypatch.setattr(
            "siftd.embeddings.availability.embeddings_available", lambda: True
        )
        sv = SearchView(results=[{"conversation_id": "c"}], view="chunks")
        op = _op({"mode": "fts", "around": "phrase", "requested_mode": "auto"})
        finding = _search_fts5_around_turn_index_caveats(op, sv, None)[0]
        assert "FTS5 match position" in finding.message
        assert "siftd install embed" not in finding.message

    def test_requested_mode_never_reaches_the_api_fn_but_does_reach_the_wire(self):
        """An annotation for the caveats layer, not a search_view argument — but it
        DOES travel on the wire: the server's own nudge decision needs the literal
        choice, not the resolved engine the client already decided on (I7 across
        delegation; see serve/routes.py:search_route and op_spec.py).
        """
        from painted import Fidelity

        from siftd.api.dispatch import Operation
        from siftd.api.search import search_view

        op = Operation(
            path="/api/v1/search", method="GET", fn=search_view,
            params={"q": "x", "db_path": Path("/x/db"), "mode": "fts",
                    "requested_mode": "auto"},
            render_method="search", fidelity=Fidelity(), db=Path("/x/db"),
        )
        assert "requested_mode" not in op.to_local()
        assert op.to_wire()["requested_mode"] == "auto"


def _op(params: dict | None = None):
    from types import SimpleNamespace

    return SimpleNamespace(params=params if params is not None else {"mode": "hybrid"})


def _passthrough_view(chunks, _conn, **kwargs):
    from siftd.domain.search_types import SearchView

    return SearchView(results=list(chunks), view=kwargs.get("view", "chunks"))


class _NullConn:
    def close(self):
        return None

    def execute(self, *_a, **_k):
        raise sqlite3.OperationalError("not expected in this test")
