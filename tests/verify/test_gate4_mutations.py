"""Gate 4: Isolated targeted mutation kills across capture, legacy, index, pricing, surface, and serve/auth.

Every mutant runs strictly in-memory (via ``monkeypatch``) or against an isolated
temp copy under ``tmp_path`` — ``src/siftd/**`` is NEVER modified on disk.
Each test proves two things:
1. The real production code passes the adversarial oracle.
2. Injecting the targeted fault causes the exact oracle to fail (mutant KILLED).
"""

from __future__ import annotations

import importlib.util
import shutil
import sqlite3
import sys
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from harnesslog.decoders import HARNESSES
from rawcask import Vault, VaultError

from siftd import pricing as real_pricing
from siftd.annotations import append_annotation
from siftd.capture import vault as cap_vault
from siftd.ids import workspace_id
from siftd.index import query as idx_query
from siftd.index import rebuild as idx_rebuild
from siftd.index import schema as idx_schema
from siftd.index.schema import finalize_and_swap_index as real_finalize_and_swap
from siftd.legacy import reader as real_legacy
from siftd.surface import render as real_render
from verify.helpers import REPO_ROOT, asks_of_every_data_route, build_rich_v16_db

FIXTURES = REPO_ROOT / "tests" / "fixtures"


def _load_mutated_copy(tmp_path: Path, src_rel: str, old: str, new: str, mod_name: str) -> ModuleType:
    """Copy a source file into ``tmp_path``, apply a single mutation, and import it in isolation."""
    src_file = REPO_ROOT / src_rel
    original = src_file.read_text(encoding="utf-8")
    assert old in original, f"mutation target snippet not found in {src_rel}"
    patched = original.replace(old, new, 1)
    assert patched != original
    mut_path = tmp_path / f"{mod_name}.py"
    mut_path.write_text(patched, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(mod_name, mut_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(mod_name, None)
    return mod


def test_mutant_01_capture_colliding_source_disambiguation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """M1 (capture): disabling ``_resolve_source_name`` hash suffix crashes colliding ``journal.jsonl``."""
    cc = next(h for h in HARNESSES if h.name == "claude_code")
    root = tmp_path / "projects"
    for i in range(2):
        p = root / "p" / f"s{i}" / "subagents" / "workflows" / f"wf_{i}" / "journal.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f'{{"run":{i}}}\n', encoding="utf-8")

    # Control: real code captures both cleanly
    ok = cap_vault.capture_all(
        Vault(tmp_path / "v_ok", "dev"), harnesses=[cc], roots={"claude_code": [root]}, force=True
    )
    assert len(ok) == 2

    # Mutant: always return unhashed primary_source_name
    monkeypatch.setattr(
        cap_vault, "_resolve_source_name", lambda _v, h, p, force_suffix=False: cap_vault.primary_source_name(h, p)
    )
    with pytest.raises(VaultError) as exc_info:
        cap_vault.capture_all(
            Vault(tmp_path / "v_mut", "dev"), harnesses=[cc], roots={"claude_code": [root]}, force=True
        )
    assert exc_info.value.code == "path-conflict"


def test_mutant_02_capture_unterminated_held_tail_peeling(tmp_path: Path) -> None:
    """M2 (capture): disabling ``peel_unterminated`` corrupts held trailing bytes on unterminated captures."""
    cc = next(h for h in HARNESSES if h.name == "claude_code")
    log = tmp_path / "partial.jsonl"
    log.write_bytes(b'{"type":"user","message":{"role":"user","content":"hi"}}\n{"type":"assistant","partial":')
    v = Vault(tmp_path / "vault", "dev")
    res = cap_vault.capture_source(v, cc, log, force=True)

    # Control: real default peel_unterminated=True peels unterminated tail into bundle.held
    env_ok = cap_vault.reconstruct_bundle(v, cc, res.address, tail=False, peel_unterminated=True)
    assert env_ok.peeled_held is True
    assert env_ok.bundle.held == b'{"type":"assistant","partial":'
    assert len(env_ok.bundle.lines) == 1

    # Mutant: peel_unterminated=False leaves partial fragment in sealed lines and empties held
    env_mut = cap_vault.reconstruct_bundle(v, cc, res.address, tail=False, peel_unterminated=False)
    assert env_mut.peeled_held is False
    assert env_mut.bundle.held == b""
    assert len(env_mut.bundle.lines) == 2


def test_mutant_03_legacy_pre_v13_null_sequence_order(tmp_path: Path) -> None:
    """M3 (legacy): breaking ``ORDER BY sequence, timestamp, id`` flips pre-v13 same-timestamp tiebreaks."""
    leg_db = tmp_path / "v16.db"
    meta = build_rich_v16_db(leg_db)

    def _first_prompt(reader_mod: Any) -> str:
        sess = next(s for s in reader_mod.read_legacy_db(leg_db) if s.legacy_id == meta["pre_v13_legacy_id"])
        return str(sess.conversation.prompts[0].content[0].content["text"])

    # Control
    assert _first_prompt(real_legacy) == "First pre-v13 prompt about vector embeddings"

    # Mutant (isolated temp copy!)
    mut_legacy = _load_mutated_copy(
        tmp_path,
        "src/siftd/legacy/reader.py",
        'order = "e.conversation_id, e.sequence, e.timestamp, e.id" '
        'if has_seq else "e.conversation_id, e.timestamp, e.id"',
        'order = "e.conversation_id, e.sequence, e.timestamp, e.id DESC" '
        'if has_seq else "e.conversation_id, e.timestamp, e.id DESC"',
        "mut_legacy_order",
    )
    assert _first_prompt(mut_legacy) != "First pre-v13 prompt about vector embeddings"


def test_mutant_04_legacy_strict_readonly_guard(tmp_path: Path) -> None:
    """M4 (legacy): removing ``mode=ro`` + ``PRAGMA query_only = ON`` allows writes to legacy DB."""
    leg_db = tmp_path / "v16.db"
    build_rich_v16_db(leg_db)

    # Control: real open_legacy_ro refuses writes
    ro_conn = real_legacy.open_legacy_ro(leg_db)
    try:
        with pytest.raises(sqlite3.OperationalError):
            ro_conn.execute("CREATE TABLE forbidden_write (x INT)")
    finally:
        ro_conn.close()

    # Mutant (isolated temp copy opening RW without query_only)
    mut_legacy = _load_mutated_copy(
        tmp_path,
        "src/siftd/legacy/reader.py",
        "conn = sqlite3.connect(uri, uri=True, check_same_thread=False)\n"
        "    conn.row_factory = sqlite3.Row\n"
        '    conn.execute("PRAGMA query_only = ON")',
        "conn = sqlite3.connect(str(db_path), check_same_thread=False)\n"
        "    conn.row_factory = sqlite3.Row\n"
        '    conn.execute("PRAGMA query_only = OFF")',
        "mut_legacy_rw",
    )
    rw_conn = mut_legacy.open_legacy_ro(leg_db)
    try:
        rw_conn.execute("CREATE TABLE mutated_write (x INT)")
        rw_conn.commit()
    finally:
        rw_conn.close()


def test_mutant_05_index_pre_swap_annotation_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """M5 (index): dropping ``on_before_swap`` replay loses annotations appended mid-rebuild (``index_swap.spock``)."""
    leg_db = tmp_path / "v16.db"
    meta = build_rich_v16_db(leg_db)
    ann_dir = tmp_path / "annotations"

    # Control: tag appended during rebuild (just before swap) survives!
    idx_ok = tmp_path / "ok.db"
    original_swap = idx_schema.finalize_and_swap_index

    def _inject_mid_build_then_real_swap(conn: Any, staged: Path, live: Path, *, on_before_swap: Any = None) -> None:
        append_annotation(
            ann_dir,
            "laptop",
            target="session:claude_code/alice-parent",
            tag="mid-build-tag",
            state="present",
            by="ada",
            at="2026-12-09T12:00:00Z",
        )
        original_swap(conn, staged, live, on_before_swap=on_before_swap)

    monkeypatch.setattr(idx_schema, "finalize_and_swap_index", _inject_mid_build_then_real_swap)
    idx_rebuild.rebuild_index(index_path=idx_ok, annotations_dir=ann_dir, legacy_db=leg_db, build_atlas=False)
    sid_ok = idx_query.resolve_session_id(idx_ok, meta["alice_legacy_ids"][0])
    assert sid_ok is not None
    det_ok = idx_query.get_conversation_detail(idx_ok, sid_ok)
    assert det_ok is not None and "mid-build-tag" in det_ok["conversation"]["tags"]

    # Mutant: swap skips on_before_swap -> mid-build tag is LOST!
    idx_mut = tmp_path / "mut.db"
    monkeypatch.setattr(
        idx_schema,
        "finalize_and_swap_index",
        lambda conn, staged, live, on_before_swap=None: real_finalize_and_swap(conn, staged, live, on_before_swap=None),
    )
    idx_rebuild.rebuild_index(index_path=idx_mut, annotations_dir=ann_dir, legacy_db=leg_db, build_atlas=False)
    sid_mut = idx_query.resolve_session_id(idx_mut, meta["alice_legacy_ids"][0])
    assert sid_mut is not None
    det_mut = idx_query.get_conversation_detail(idx_mut, sid_mut)
    assert det_mut is not None and "mid-build-tag" not in det_mut["conversation"]["tags"]


def test_mutant_06_index_cross_device_erasure_suppression(tmp_path: Path) -> None:
    """M6 (index): ignoring vault ``erased_refs`` lets legacy DB resurrect an erased session.

    Models ``multi_device_sync.spock``.
    """
    cc = next(h for h in HARNESSES if h.name == "claude_code")
    s_er = tmp_path / "sess-erased.jsonl"
    shutil.copy2(FIXTURES / "claude_code_minimal.jsonl", s_er)
    vault_dir = tmp_path / "vault"
    v = Vault(vault_dir, "laptop")
    res = cap_vault.capture_source(v, cc, s_er, force=True)
    cap_vault.erase_source(v, res.address, reason="gdpr")

    leg_db = tmp_path / "leg.db"
    conn = sqlite3.connect(leg_db)
    conn.executescript((REPO_ROOT / "tests" / "fixtures" / "schemas" / "v16.sql").read_text(encoding="utf-8"))
    conn.execute(
        "INSERT INTO harnesses (id, name, source, log_format) VALUES ('h1', 'claude_code', 'anthropic', 'jsonl')"
    )
    conn.execute(
        "INSERT INTO conversations (id, external_id, harness_id, started_at) VALUES "
        "('01LEG000000000000000000099', 'claude_code::sess-erased', 'h1', '2026-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO events (id, kind, conversation_id, timestamp, sequence) VALUES ('01P99', 'prompt', "
        "'01LEG000000000000000000099', '2026-01-01T00:00:00Z', 0)"
    )
    conn.execute(
        "INSERT INTO event_content (id, event_id, block_index, block_type, content) VALUES "
        "('01C99', '01P99', 0, 'text', '{\"text\": \"Hold the lock\"}')"
    )
    conn.commit()
    conn.close()

    # Control: real builder suppresses legacy resurrection
    rb_ok = idx_rebuild.rebuild_index(
        index_path=tmp_path / "ok.db", vault_dir=vault_dir, legacy_db=leg_db, build_atlas=False
    )
    assert rb_ok.sessions_indexed == 0

    # Mutant (isolated temp copy): drop vault erased_refs before legacy pass -> legacy DB resurrects erased session!
    mut_builder = _load_mutated_copy(
        tmp_path,
        "src/siftd/index/rebuild.py",
        "_stream_legacy_sessions(stage, legacy_db, pricing, erased_refs)",
        "_stream_legacy_sessions(stage, legacy_db, pricing, set())",
        "mut_builder_erasure",
    )
    rb_mut = mut_builder.rebuild_index(
        index_path=tmp_path / "mut.db", vault_dir=vault_dir, legacy_db=leg_db, build_atlas=False
    )
    assert rb_mut.sessions_indexed == 1


def test_mutant_07_pricing_cache_dividend_write_premium(tmp_path: Path) -> None:
    """M7 (pricing): omitting cache-write premium breaks ``total + cache_dividend == full_uncached_cost``."""
    entry = real_pricing.PriceEntry("claude-sonnet-4-5", "anthropic", 3.0, 15.0, 0.3, 3.75, "test", "2026-01-01")
    kwargs = dict(
        input_tokens=5_000,
        output_tokens=1_000,
        cache_read_tokens=40_000,
        cache_creation_tokens=20_000,
        harness_source="anthropic",
    )
    full_uncached = (5_000 + 40_000 + 20_000) * 3.0 / 1e6 + 1_000 * 15.0 / 1e6

    # Control: real compute_cost satisfies total + cache_dividend == full_uncached
    ok = real_pricing.compute_cost(entry, **kwargs)
    assert ok.total is not None and ok.cache_dividend is not None
    assert abs((ok.total + ok.cache_dividend) - full_uncached) < 1e-12

    # Mutant (isolated temp copy re-injecting the Stage 0 bug!)
    mut_pricing = _load_mutated_copy(
        tmp_path,
        "src/siftd/pricing.py",
        "dividend = (cr * (input_rate - cache_read_rate) - cc * (cache_creation_rate - input_rate)) / 1_000_000.0",
        "dividend = (cr * (input_rate - cache_read_rate)) / 1_000_000.0",
        "mut_pricing_dividend",
    )
    mut_entry = mut_pricing.PriceEntry("claude-sonnet-4-5", "anthropic", 3.0, 15.0, 0.3, 3.75, "test", "2026-01-01")
    mut = mut_pricing.compute_cost(mut_entry, **kwargs)
    assert abs((mut.total + mut.cache_dividend) - full_uncached) > 1e-3


def test_mutant_08_surface_markdown_narrative_content_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """M8 (surface): Defect #3 regression — ignoring ``blk['content']`` silently drops assistant replies."""
    payload = {
        "conversation": {
            "id": "s_test",
            "workspace": "/proj/demo",
            "turns": [
                {
                    "prompt": "Explain sqlite swap",
                    "narrative": [
                        {"type": "thinking", "content": "Check DELETE journal mode."},
                        {"type": "text", "content": "Atomic swap replays annotations before os.replace."},
                    ],
                }
            ],
        }
    }
    # Control
    md_ok = real_render.render_markdown(payload)
    assert "Atomic swap replays annotations before os.replace." in md_ok
    assert "Check DELETE journal mode." in md_ok

    # Mutant: re-inject Defect #3 (reads only blk.get("text"))
    def _buggy_block(blk: Any, lines: list[str]) -> None:
        if body := blk.get("text"):
            lines.append(str(body))

    monkeypatch.setattr(real_render, "_md_narrative_block", _buggy_block)
    md_mut = real_render.render_markdown(payload)
    assert "Atomic swap replays annotations before os.replace." not in md_mut


@pytest.mark.serve
def test_mutant_09_serve_door_lets_in_who_may_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """M9 (serve/auth): an ``owner_filter`` that forgets to ask whether a caller may read opens every read route."""
    from litestar.testing import TestClient

    from siftd.serve import auth as serve_auth
    from siftd.serve.app import create_app

    leg_db = tmp_path / "v16.db"
    meta = build_rich_v16_db(leg_db)
    idx_path = tmp_path / "index.db"
    idx_rebuild.rebuild_index(index_path=idx_path, legacy_db=leg_db, build_atlas=False)
    session = str(idx_query.resolve_session_id(idx_path, meta["bob_legacy_ids"][0]))
    detail = idx_query.get_conversation_detail(idx_path, session)
    assert detail is not None
    workspace = workspace_id(detail["conversation"]["workspace"])
    # A static token holds every scope the config names, so take from it the one that lets it read
    monkeypatch.setattr(serve_auth.ScopePolicy, "every_scope", property(lambda _self: frozenset({"siftd:write"})))
    auth_cfg = {"static_token": "tok", "read_scopes": ["siftd:read"], "write_scopes": ["siftd:write"]}
    app = create_app(
        index_path=idx_path, annotations_dir=tmp_path / "ann", vectors_dir=tmp_path / "vec", auth_config=auth_cfg
    )
    names = {"session": session, "event": meta["bob_prompt_legacy_id"], "workspace": workspace, "running": "s_nosuch"}
    asks = asks_of_every_data_route(app, **names)

    with TestClient(app=app) as client:

        def assert_nobody_unread_gets_in() -> None:
            for ask in asks:
                assert client.request(**ask, headers={"Authorization": "Bearer tok"}).status_code == 403, ask

        # Control: the real door refuses on every route
        assert_nobody_unread_gets_in()

        # Mutant: the door as it is, asked about a caller it believes may read
        real_caller = serve_auth.caller
        monkeypatch.setattr(serve_auth, "caller", lambda request: replace(real_caller(request), may_read=True))
        with pytest.raises(AssertionError, match="assert 200 == 403"):
            assert_nobody_unread_gets_in()


@pytest.mark.serve
def test_mutant_10_serve_scope_policy_annotate_bypass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """M10 (serve/auth): bypassing ``ScopePolicy.grant`` ``may_annotate`` check lets read-only tokens tag."""
    from litestar.testing import TestClient

    from siftd.serve import auth as serve_auth
    from siftd.serve.app import create_app

    leg_db = tmp_path / "v16.db"
    meta = build_rich_v16_db(leg_db)
    idx_path = tmp_path / "index.db"
    idx_rebuild.rebuild_index(index_path=idx_path, legacy_db=leg_db, build_atlas=False)
    a1 = idx_query.resolve_session_id(idx_path, meta["alice_legacy_ids"][0])
    assert a1 is not None

    # Use static_token but restrict ScopePolicy via introspection-free custom middleware check:
    # Build two apps with write_scopes + annotate_scopes where static_token identity has only read scope
    # via monkeypatched every_scope
    auth_cfg = {
        "static_token": "ro-tok",
        "identity": "alice",
        "read_scopes": ["siftd:read"],
        "write_scopes": ["siftd:write"],
        "annotate_scopes": ["siftd:annotate"],
    }
    monkeypatch.setattr(serve_auth.ScopePolicy, "every_scope", property(lambda _self: frozenset({"siftd:read"})))
    hdr = {"Authorization": "Bearer ro-tok"}

    # Control: real ScopePolicy.grant denies tagging with 403
    app_ok = create_app(
        index_path=idx_path, annotations_dir=tmp_path / "ann_ok", vectors_dir=tmp_path / "vec", auth_config=auth_cfg
    )
    with TestClient(app=app_ok) as client:
        r_ok = client.post("/api/v1/tag", headers=hdr, json={"action": "apply", "entity_id": a1, "tags": ["denied"]})
        assert r_ok.status_code == 403

    # Mutant: grant may_annotate=True unconditionally -> tag write illegally succeeds (200)!
    monkeypatch.setattr(
        serve_auth.ScopePolicy,
        "grant",
        lambda _self, ident: serve_auth.UserIdentity(
            sub=ident.sub, scopes=ident.scopes, may_read=True, may_annotate=True
        ),
    )
    app_mut = create_app(
        index_path=idx_path, annotations_dir=tmp_path / "ann_mut", vectors_dir=tmp_path / "vec", auth_config=auth_cfg
    )
    with TestClient(app=app_mut) as client:
        r_mut = client.post("/api/v1/tag", headers=hdr, json={"action": "apply", "entity_id": a1, "tags": ["bypassed"]})
        assert r_mut.status_code == 200
