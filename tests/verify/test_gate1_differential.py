"""Gate 1: 3-part live differential oracle vs ``~/code/siftd`` (``main`` @ ``a0d4bb3c``).

1a. Raw-source capture/headless-decode parity (fixture + live frozen local logs, incl. colliding ``journal.jsonl``)
1b. Legacy v16 DB parity (synthetic pre-v13/gemini_cli/owners + live frozen copy of ``~/.local/share/siftd/siftd.db``)
1c. Nuke-the-Index rebuild idempotency + cross-device erasure & vault-vs-legacy resurrection suppression
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import time
from collections import Counter
from pathlib import Path

import pytest
from harnesslog import assemble, discover, open_file
from harnesslog.decoders import HARNESSES
from rawcask import Vault

from siftd.annotations import append_annotation
from siftd.capture.vault import capture_all, capture_source, erase_source, reconstruct_bundle, scan_vault_sources
from siftd.index import query as idx_query
from siftd.index.rebuild import rebuild_index
from siftd.legacy.reader import read_legacy_db
from verify.helpers import (
    LEGACY_PY,
    LOCAL_V16_DB,
    REPO_ROOT,
    DeterministicHashEmbedder,
    build_rich_v16_db,
    file_sha256,
)

FIXTURES = REPO_ROOT / "tests" / "fixtures"


_SYNTHETIC = "<synthetic>"  # Claude Code answering itself: the old release's word for the model of what no model wrote.


def _conv_sig(c: dict) -> tuple:
    model = c.get("model")
    return (
        c.get("harness") or "",
        "" if model in (None, _SYNTHETIC) else model,
        c.get("prompts") or 0,
        c.get("responses") or 0,
        c.get("tokens") or 0,
        c.get("input_tokens") or 0,
        c.get("output_tokens") or 0,
        c.get("cache_read_tokens") or 0,
        c.get("cache_creation_tokens") or 0,
        c.get("error_count") or 0,
    )


def _no_model_spoke(c: dict) -> bool:
    """Whether a conversation of the old release's list holds no model's words: what the rebuild may leave out."""
    return not c.get("tokens") and (not c.get("responses") or c.get("model") == _SYNTHETIC)


# How a prompt starts that a harness wrote, or that is a command to it. Anything else may be somebody's words.
_NOT_WORDS = ("/", "<", "[Request interrupted", "# AGENTS.md instructions", "Caveat: ")


def _prompt_texts(db: Path, conversation_id: str) -> list[str]:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT c.content FROM events e JOIN event_content c ON c.event_id = e.id "
            "WHERE e.conversation_id = ? AND e.kind = 'prompt' AND c.block_type = 'text'",
            (conversation_id,),
        ).fetchall()
    finally:
        conn.close()
    return [str(json.loads(raw).get("text") or "").strip() for (raw,) in rows]


def test_gate1a_fixture_headless_parity_and_colliding_journals(tmp_path: Path) -> None:
    """Gate 1a (deterministic): colliding live journal.jsonl + real fixtures survive origin deletion."""
    cc = next(h for h in HARNESSES if h.name == "claude_code")
    root = tmp_path / "projects"
    # Two colliding workflow journal.jsonl files in distinct dirs + one real session fixture
    for i in range(2):
        jpath = root / "proj" / f"sess-{i}" / "subagents" / "workflows" / f"wf_{i}" / "journal.jsonl"
        jpath.parent.mkdir(parents=True, exist_ok=True)
        jpath.write_text(f'{{"type":"workflow","run":{i}}}\n', encoding="utf-8")
    sess_path = root / "proj" / "real-sess-1.jsonl"
    shutil.copy2(FIXTURES / "claude_code_minimal.jsonl", sess_path)

    direct = assemble(open_file(cc, sess_path))
    vault = Vault(tmp_path / "vault", "verify-host")
    res1 = capture_all(vault, harnesses=[cc], roots={"claude_code": [root]}, force=True)
    assert len(res1) == 3
    # Second pass must be idempotent and never hit path-conflict
    res2 = capture_all(vault, harnesses=[cc], roots={"claude_code": [root]}, force=True)
    assert len(res2) == 3
    assert all(r.primary.reason == "unchanged" for r in res2)

    # Delete ALL origin files; headless reconstruction + rebuild_index must still match direct decode
    shutil.rmtree(root)
    decoded = [
        assemble(reconstruct_bundle(vault, cc, source.address, tail=False).bundle)
        for source in scan_vault_sources(vault, harnesses=(cc,))
    ]
    vault_convs = [c for a in decoded for c in a.conversations]
    assert len(vault_convs) == len(direct.conversations) == 1
    assert vault_convs[0].external_id == direct.conversations[0].external_id
    assert len(vault_convs[0].prompts) == len(direct.conversations[0].prompts)

    idx = tmp_path / "index.db"
    rb = rebuild_index(index_path=idx, vault_dir=tmp_path / "vault", build_atlas=False)
    assert rb.sessions_indexed == 1 and rb.from_vault == 1


@pytest.mark.slow
def test_gate1a_live_raw_logs_differential_vs_legacy(tmp_path: Path) -> None:
    """Gate 1a (live oracle): frozen real local logs (4 harnesses + colliding journals) vs ~/code/siftd."""
    if not LEGACY_PY.is_file():
        pytest.skip(f"legacy oracle venv missing at {LEGACY_PY}")

    home = Path.home()
    raw_dir = tmp_path / "raw"
    picks: list[tuple[str, Path]] = []
    roots: dict[str, list[Path]] = {}

    for h in HARNESSES:
        found = [p for p in sorted(discover(h)) if p.is_file()]
        if not found or h.name == "pi_roam":  # which siftd 0.17 does not know
            continue
        chosen: list[Path] = []
        # Include 2 real colliding journal.jsonl files for claude_code (Defect #1 regression on live data!)
        if h.name == "claude_code":
            chosen.extend([p for p in found if p.name == "journal.jsonl"][:2])
        now = time.time()
        sized = sorted(
            (st.st_size, p)
            for p in found
            if p.name != "journal.jsonl" and 500 < (st := p.stat()).st_size < 150_000 and (now - st.st_mtime) >= 60.0
        )
        if sized:
            for idx_i in (0, len(sized) // 2, len(sized) - 1):
                cand = sized[idx_i][1]
                if cand not in chosen:
                    chosen.append(cand)
        if not chosen:
            continue
        harness_roots: list[Path] = []
        for src in chosen:
            rel = src.relative_to(home)
            frozen = raw_dir / rel
            frozen.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, frozen)
            for _role, sp in h.side_inputs(src).items():
                sp_path = Path(sp)
                if sp_path.is_file() and sp_path.is_relative_to(home):
                    dst_sp = raw_dir / sp_path.relative_to(home)
                    dst_sp.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(sp_path, dst_sp)
            for raw_root in h.roots:
                default_root = Path(raw_root).expanduser()
                if src.is_relative_to(default_root) and default_root.is_relative_to(home):
                    mapped = raw_dir / default_root.relative_to(home)
                    if mapped not in harness_roots:
                        harness_roots.append(mapped)
                    break
            if src.name != "journal.jsonl":
                picks.append((h.name, frozen))
        if harness_roots:
            roots[h.name] = harness_roots

    if not picks:
        pytest.skip("no local raw harness logs available on host")

    # Capture via capture_all (exercising colliding journal.jsonl disambiguation end-to-end!)
    vault_dir = tmp_path / "vault"
    v = Vault(vault_dir, "verify-raw")
    active = [h for h in HARNESSES if h.name in roots]
    cap_res = capture_all(v, harnesses=active, roots=roots, force=True)
    assert len(cap_res) >= len(picks)

    # Run ~/code/siftd (main @ a0d4bb3c) ingest on the EXACT same frozen non-journal raw files
    leg_script = """
import json, sys
from pathlib import Path
from painted import Fidelity
from siftd.storage.sqlite import open_database
from siftd.ingestion.orchestration import ingest_all
from siftd.adapters.registry import load_builtin_adapters
from siftd.domain.source import Source
from siftd.api.conversations import list_conversations
from siftd.serialization.conversations import serialize_conversation_list

db = Path(sys.argv[1])
picks = json.loads(sys.argv[2])
adapters = {p.name: p.module for p in load_builtin_adapters()}
by_h = {}
for hname, fpath in picks:
    by_h.setdefault(hname, []).append(Path(fpath))

class _SingleAdapter:
    def __init__(self, inner, paths):
        self._inner = inner
        self._paths = paths
        for attr in dir(inner):
            if attr.isupper():
                setattr(self, attr, getattr(inner, attr))
    def discover(self, locations=None):
        return [Source(kind='file', location=p) for p in self._paths]
    def can_handle(self, source):
        return self._inner.can_handle(source)
    def parse(self, source):
        return self._inner.parse(source)
    def __getattr__(self, k):
        return getattr(self._inner, k)

conn = open_database(db)
ingest_all(conn, [_SingleAdapter(adapters[h], ps) for h, ps in by_h.items()])
conn.commit()
conn.close()
fid = Fidelity(depth=3, visible=frozenset({'text', 'opening', 'harness', 'lineage', 'timing', 'economy'}))
print(json.dumps(serialize_conversation_list(list_conversations(fidelity=fid, db_path=db, n=0))))
"""
    leg_db = tmp_path / "legacy_ingested.db"
    res = subprocess.run(
        [str(LEGACY_PY), "-c", leg_script, str(leg_db), json.dumps([[h, str(p)] for h, p in picks])],
        capture_output=True,
        text=True,
        check=True,
    )
    leg_convs = json.loads(res.stdout)

    # DELETE all frozen origin files before rebuilding the disposable index!
    shutil.rmtree(raw_dir)
    idx = tmp_path / "rebuilt_index.db"
    rb = rebuild_index(index_path=idx, vault_dir=vault_dir, build_atlas=False)
    new_convs = idx_query.list_conversations(
        idx, n=0, visible=frozenset({"opening", "harness", "lineage", "timing", "economy"})
    )["conversations"]

    # Every conversation is there as the old release has it, but for those with nothing in them, which are counted
    left_out = Counter(map(_conv_sig, leg_convs)) - Counter(map(_conv_sig, new_convs))
    assert not Counter(map(_conv_sig, new_convs)) - Counter(map(_conv_sig, leg_convs))
    assert left_out.total() == sum(rb.not_indexed.values())
    assert all(_no_model_spoke(c) for c in leg_convs if _conv_sig(c) in left_out)
    assert len(new_convs) >= 4


def test_gate1b_synthetic_v16_pre_v13_and_gemini_ro(tmp_path: Path) -> None:
    """Gate 1b (deterministic): pre-v13 NULL sequence, gemini_cli, owners, session usage, strict RO."""
    leg_db = tmp_path / "synthetic_v16.db"
    meta = build_rich_v16_db(leg_db)
    before_sha = file_sha256(leg_db)

    sessions = list(read_legacy_db(leg_db))
    assert len(sessions) == 7
    # Strict RO invariant: zero bytes changed, zero WAL/SHM created
    assert file_sha256(leg_db) == before_sha
    assert not Path(f"{leg_db}-wal").exists() and not Path(f"{leg_db}-shm").exists()

    # Pre-v13 NULL-sequence ordering on gemini_cli session
    gm = next(s for s in sessions if s.legacy_id == meta["pre_v13_legacy_id"])
    assert gm.harness == "gemini_cli"
    assert [p.content[0].content["text"] for p in gm.conversation.prompts] == [
        "First pre-v13 prompt about vector embeddings",
        "Second pre-v13 prompt same timestamp tiebreak",
    ]
    assert len(gm.conversation.session_usage) == 1

    # Rebuild index and verify session-billed + unpriced + owners + tags
    idx = tmp_path / "index.db"
    rb = rebuild_index(index_path=idx, legacy_db=leg_db, build_atlas=False)
    assert rb.sessions_indexed == 7 and rb.from_legacy == 7

    gm_id = idx_query.resolve_session_id(idx, meta["pre_v13_legacy_id"])
    assert gm_id is not None
    gm_det = idx_query.get_conversation_detail(idx, gm_id, visible=frozenset({"metrics"}))
    assert gm_det is not None
    assert gm_det["conversation"]["turn_metrics"]["cost_basis"] == "session"
    assert all(r["cost"] is None for r in gm_det["conversation"]["turn_metrics"]["rows"])

    unp_id = idx_query.resolve_session_id(idx, meta["unpriced_legacy_id"])
    assert unp_id is not None
    unp_det = idx_query.get_conversation_detail(idx, unp_id, visible=frozenset({"metrics"}))
    assert unp_det is not None
    assert unp_det["conversation"]["cost"] is None
    assert "siftd:derivative" in unp_det["conversation"]["tags"]


@pytest.mark.slow
def test_gate1b_live_v16_db_differential_vs_legacy(tmp_path: Path) -> None:
    """Gate 1b (live oracle): frozen slice of real ~/.local/share/siftd/siftd.db vs ~/code/siftd.

    It reads somebody's real archive and leaves a copy in pytest's folder, so it runs only when they say
    so, with ``SIFTD_READ_MY_ARCHIVE=1``.
    """
    if not (os.environ.get("SIFTD_READ_MY_ARCHIVE") and LEGACY_PY.is_file() and LOCAL_V16_DB.is_file()):
        pytest.skip("SIFTD_READ_MY_ARCHIVE=1 is not set, or host legacy DB or legacy oracle venv unavailable")

    frozen_db = tmp_path / "frozen_v16.db"
    oracle_script = """
import json, sys
from pathlib import Path
from painted import Fidelity
from siftd.api.conversations import list_conversations, get_conversation
from siftd.api.stats import get_stats, get_economy
from siftd.api.files import conversation_files
from siftd.api.slice import slice_database
from siftd.serialization.conversations import serialize_conversation_list, serialize_conversation_detail
from siftd.serialization.stats import serialize_stats, serialize_economy_report
from siftd.serialization.files import serialize_conversation_files

src_db, slice_db = Path(sys.argv[1]), Path(sys.argv[2])
slice_database(source_db=src_db, target_path=slice_db, since='2026-12-03', rebuild_fts=True)
fid = Fidelity(depth=3, visible=frozenset({'text', 'opening', 'harness', 'lineage', 'timing', 'economy'}))
convs = list_conversations(fidelity=fid, db_path=slice_db, n=0)
details, files = {}, {}
det_fid = Fidelity(depth=3, visible=frozenset({'text', 'thinking', 'tools', 'metrics', 'lineage'}))
for c in convs[:30]:
    conv = get_conversation(c.id, fidelity=det_fid, db_path=slice_db)
    details[c.id] = serialize_conversation_detail(conv, fidelity=det_fid)
    files[c.id] = serialize_conversation_files(conversation_files(c.id, db_path=slice_db))
print(json.dumps({
    'conversations': serialize_conversation_list(convs),
    'stats': serialize_stats(get_stats(db_path=slice_db)),
    'economy': serialize_economy_report(get_economy(db_path=slice_db)),
    'details': details,
    'files': files,
}))
"""
    res = subprocess.run(
        [str(LEGACY_PY), "-c", oracle_script, str(LOCAL_V16_DB), str(frozen_db)],
        capture_output=True,
        text=True,
        check=True,
    )
    leg = json.loads(res.stdout)
    assert len(leg["conversations"]) > 0

    # Legacy slice_database leaves a WAL sidecar; quiesce frozen_db to DELETE mode
    # BEFORE rebuild_index so we prove open_legacy_ro creates zero WAL/SHM and alters zero bytes.
    q_conn = sqlite3.connect(frozen_db)
    try:
        q_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        q_conn.execute("PRAGMA journal_mode = DELETE")
        q_conn.commit()
    finally:
        q_conn.close()
    assert not Path(f"{frozen_db}-wal").exists() and not Path(f"{frozen_db}-shm").exists()

    before_sha = file_sha256(frozen_db)
    idx = tmp_path / "index.db"
    rb = rebuild_index(index_path=idx, legacy_db=frozen_db, build_atlas=False)
    # What the rebuild leaves out has nothing in it (no words, no reply), and is counted
    left_out = [c for c in leg["conversations"] if idx_query.resolve_session_id(idx, c["id"]) is None]
    assert len(left_out) == sum(rb.not_indexed.values())
    assert all(_no_model_spoke(c) for c in left_out)
    assert [t for c in left_out for t in _prompt_texts(frozen_db, c["id"]) if t and not t.startswith(_NOT_WORDS)] == []
    kept = [c for c in leg["conversations"] if c not in left_out]
    assert rb.from_legacy == len(kept)
    assert file_sha256(frozen_db) == before_sha
    assert not Path(f"{frozen_db}-wal").exists() and not Path(f"{frozen_db}-shm").exists()

    new_stats = idx_query.get_stats(idx)
    new_econ = idx_query.get_stats_economy(idx)
    gone = {
        "conversations": len(left_out),
        "prompts": sum(c["prompts"] for c in left_out),
        "responses": sum(c["responses"] for c in left_out),
        "workspaces": len({c["workspace"] for c in left_out} - {c["workspace"] for c in kept}),
    }
    for k in ("conversations", "prompts", "responses", "tool_calls", "harnesses", "workspaces", "models"):
        assert new_stats["counts"][k] == leg["stats"]["counts"][k] - gone.get(k, 0), k

    # Single-token parity across the entire corpus + cost & cache_dividend parity!
    assert new_econ["tokens"] == leg["economy"]["tokens"]
    assert new_econ["detail_tokens"] == leg["economy"]["detail_tokens"]
    assert new_econ["cost"]["priced_input_tokens"] == leg["economy"]["cost"]["priced_input_tokens"]
    assert new_econ["cost"]["priced_output_tokens"] == leg["economy"]["cost"]["priced_output_tokens"]
    for ck in ("total", "uncached_input", "cache_read", "cache_write", "output", "cache_dividend"):
        lv, nv = leg["economy"]["cost"][ck], new_econ["cost"][ck]
        if lv is None:
            assert nv is None, ck
        else:
            assert nv is not None and abs(nv - lv) < 1e-2, f"{ck}: legacy={lv}, new={nv}"

    new_by_id = {
        c["id"]: c
        for c in idx_query.list_conversations(
            idx, n=0, visible=frozenset({"opening", "harness", "lineage", "timing", "economy"})
        )["conversations"]
    }
    for lc in kept:
        nid = idx_query.resolve_session_id(idx, lc["id"])
        assert nid is not None and nid in new_by_id
        nc = new_by_id[nid]
        # Where the old release named no model, a model that did reply may be named now.
        named = {**lc, "model": nc.get("model")} if lc.get("model") == _SYNTHETIC else lc
        assert nc.get("model") != _SYNTHETIC
        assert _conv_sig(nc) == _conv_sig(named), (lc["id"], _conv_sig(lc), _conv_sig(nc))
        for ck in ("cost", "cache_dividend"):
            lv, nv = lc.get(ck), nc.get(ck)
            assert (lv is None) == (nv is None), (lc["id"], ck, lv, nv)
            if lv is not None:
                assert abs(nv - lv) < 1e-3, (lc["id"], ck, lv, nv)
        if lc["id"] in leg["details"]:
            ndet = idx_query.get_conversation_detail(
                idx, nid, include_thinking=True, include_tool_content=True, visible=frozenset({"metrics", "lineage"})
            )
            assert ndet is not None
            assert len(ndet["conversation"]["turns"]) == len(leg["details"][lc["id"]]["turns"])
            assert len(ndet["conversation"]["turn_metrics"]["rows"]) == len(
                leg["details"][lc["id"]]["turn_metrics"]["rows"]
            )
            nf = idx_query.get_conversation_files(idx, nid)
            lf = leg["files"][lc["id"]]
            assert nf is not None
            assert len(nf["files"]) == len(lf["files"])
            assert nf["coverage"]["recorded"] == lf["coverage"]["recorded"]


def test_gate1c_nuke_the_index_and_cross_device_erasure(tmp_path: Path) -> None:
    """Gate 1c: Nuke-the-Index bit-identical rebuild + cross-device & vault-vs-legacy erasure."""
    cc = next(h for h in HARNESSES if h.name == "claude_code")
    s1 = tmp_path / "sess-keep.jsonl"
    s2 = tmp_path / "sess-erased.jsonl"
    shutil.copy2(FIXTURES / "claude_code_minimal.jsonl", s1)
    shutil.copy2(FIXTURES / "claude_code_minimal.jsonl", s2)

    vault_dir = tmp_path / "vault"
    ann_dir = tmp_path / "annotations"
    vec_dir = tmp_path / "vectors"
    v_laptop, v_bench = Vault(vault_dir, "laptop"), Vault(vault_dir, "bench")

    capture_source(v_laptop, cc, s1, force=True)
    r_er_l = capture_source(v_laptop, cc, s2, force=True)
    capture_source(v_bench, cc, s2, force=True)
    # Laptop erases sess-erased; bench still holds a copy!
    erase_source(v_laptop, r_er_l.address, reason="gdpr")

    # Legacy DB ALSO contains sess-erased (must NOT resurrect it!)
    leg_db = tmp_path / "legacy.db"
    conn = sqlite3.connect(leg_db)
    conn.executescript((REPO_ROOT / "tests" / "fixtures" / "schemas" / "v16.sql").read_text(encoding="utf-8"))
    conn.execute(
        "INSERT INTO harnesses (id, name, source, log_format) VALUES ('h1', 'claude_code', 'anthropic', 'jsonl')"
    )
    conn.execute(
        "INSERT INTO conversations (id, external_id, harness_id, started_at) "
        "VALUES ('01LEG000000000000000000001', 'claude_code::sess-erased', 'h1', '2026-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO events (id, kind, conversation_id, timestamp, sequence) "
        "VALUES ('01P1', 'prompt', '01LEG000000000000000000001', '2026-01-01T00:00:00Z', 0)"
    )
    conn.commit()
    conn.close()

    # Multi-device annotations on kept session
    append_annotation(
        ann_dir,
        "laptop",
        target="session:claude_code/sess-keep",
        tag="t:keep",
        state="present",
        by="ada",
        at="2026-12-09T12:00:00Z",
    )
    append_annotation(
        ann_dir,
        "bench",
        target="session:claude_code/sess-keep",
        tag="t:bench",
        state="present",
        by="bob",
        at="2026-12-09T12:01:00Z",
    )

    embedder = DeterministicHashEmbedder()
    idx = tmp_path / "index.db"
    rb1 = rebuild_index(
        index_path=idx,
        vault_dir=vault_dir,
        annotations_dir=ann_dir,
        legacy_db=leg_db,
        vectors_dir=vec_dir,
        embedder=embedder,
        build_atlas=True,
    )
    assert rb1.sessions_indexed == 1  # sess-erased suppressed across BOTH bench and legacy_db!

    def _snapshot() -> dict:
        convs = idx_query.list_conversations(
            idx, n=0, visible=frozenset({"opening", "harness", "lineage", "timing", "economy"})
        )
        sid = convs["conversations"][0]["id"]
        return {
            "list": convs,
            "detail": idx_query.get_conversation_detail(
                idx, sid, include_thinking=True, include_tool_content=True, visible=frozenset({"metrics", "lineage"})
            ),
            "files": idx_query.get_conversation_files(idx, sid),
            "stats": {k: v for k, v in idx_query.get_stats(idx).items() if k != "db_size_bytes"},
            "economy": idx_query.get_stats_economy(idx),
            "tags": idx_query.list_tags(idx, visible=frozenset({"activity"})),
            "atlas": idx_query.get_atlas(idx),
            "search": idx_query.search_index(idx, "README", vectors_dir=vec_dir, embedder=embedder, mode="hybrid"),
        }

    snap1 = _snapshot()
    assert snap1["list"]["conversations"][0]["tags"] == ["t:bench", "t:keep"]

    # NUKE index.db completely and rebuild from durable inputs alone!
    idx.unlink()
    assert not idx.exists()
    rb2 = rebuild_index(
        index_path=idx,
        vault_dir=vault_dir,
        annotations_dir=ann_dir,
        legacy_db=leg_db,
        vectors_dir=vec_dir,
        embedder=embedder,
        build_atlas=True,
    )
    assert rb2.sessions_indexed == 1
    assert _snapshot() == snap1
