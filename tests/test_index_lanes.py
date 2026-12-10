"""Marked embeddings and slow stress-test lanes for ``./dev test-embed`` and ``./dev test-slow``."""

from __future__ import annotations

import hashlib
import io
import json
import re
import threading
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from ftsvec import VectorStore
from harnesslog.tree import ContentBlock, Conversation, Lineage, Prompt, Response, ToolCall, Usage

from siftd.annotations import read_annotations
from siftd.cli import main as cli_main
from siftd.ids import canonical_sid, session_id, session_ref
from siftd.index.builder import apply_tag_mutation, rebuild_index
from siftd.index.query import (
    get_atlas,
    get_conversation_detail,
    get_conversation_files,
    get_related,
    get_stats,
    get_stats_economy,
    list_conversations,
    search_index,
)
from siftd.index.schema import open_index_ro
from siftd.legacy.reader import LegacySession, LegacyTag

_CLUSTER_VOCAB = {
    "db": ("sqlite", "fts5", "wal", "btree", "schema", "migration", "vacuum", "index", "sql"),
    "ui": ("canvas", "css", "typescript", "react", "layout", "render", "viewport", "dom", "sieve"),
    "ops": ("docker", "kubernetes", "helm", "ingress", "pod", "terraform", "deploy", "cluster", "mesh"),
}


class _SemanticEmbedder:
    """Deterministic unit-norm embedder projecting domain clusters onto distinct subspaces."""

    dim = 24
    identity = "lane-embed-v1"

    def __init__(self) -> None:
        self.embed_calls = 0

    def embed(self, texts: list[str], purpose: str = "document") -> np.ndarray:
        del purpose
        self.embed_calls += 1
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            words = re.findall(r"[a-z0-9_]+", text.lower()) or ["empty"]
            for w in words:
                if w in _CLUSTER_VOCAB["db"]:
                    out[i, 0:4] += 3.0
                elif w in _CLUSTER_VOCAB["ui"]:
                    out[i, 4:8] += 3.0
                elif w in _CLUSTER_VOCAB["ops"]:
                    out[i, 8:12] += 3.0
                digest = hashlib.sha256(w.encode("utf-8")).digest()
                idx = 12 + (digest[0] % 12)
                out[i, idx] += 1.0 if (digest[1] & 1) == 0 else -1.0
            norm = float(np.linalg.norm(out[i]))
            if norm > 0:
                out[i] /= norm
            else:
                out[i, 0] = 1.0
        return out


def _make_domain_session(idx: int, domain: str, owner: str, *, parent_ext: str | None = None) -> LegacySession:
    day = 1 + (idx % 20)
    st_at = f"2026-06-{day:02d}T09:{idx % 60:02d}:00Z"
    en_at = f"2026-06-{day:02d}T09:{idx % 60:02d}:45Z"
    vocab = _CLUSTER_VOCAB[domain]
    w1, w2, w3 = vocab[idx % len(vocab)], vocab[(idx + 2) % len(vocab)], vocab[(idx + 4) % len(vocab)]
    ws = f"/work/{domain}"
    ext = f"claude_code::{domain}-{idx}"
    conv = Conversation(
        harness="claude_code",
        external_id=ext,
        workspace_path=ws,
        started_at=st_at,
        ended_at=en_at,
        lineage=[Lineage(kind="subagent", parent=parent_ext)] if parent_ext else [],
        prompts=[
            Prompt(
                external_id=f"p-{idx}",
                timestamp=st_at,
                content=[ContentBlock("text", {"text": f"Design {w1} and {w2} for {domain} pipeline #{idx}"})],
                responses=[
                    Response(
                        external_id=f"r-{idx}",
                        timestamp=en_at,
                        model="claude-sonnet-4-5-20250929",
                        provider="anthropic",
                        usage=Usage(input_tokens=800 + idx * 5, output_tokens=200 + idx),
                        attributes={"cache_read_input_tokens": "300", "cache_creation_input_tokens": "100"},
                        content=[ContentBlock("text", {"text": f"Implemented {w2} with {w3} verification."})],
                        tool_calls=[
                            ToolCall(
                                tool_name="file.read",
                                external_id=f"tc-r-{idx}",
                                timestamp=st_at,
                                input={"file_path": f"{ws}/core.py"},
                                status="success",
                            ),
                            ToolCall(
                                tool_name="shell.execute",
                                external_id=f"tc-s-{idx}",
                                timestamp=en_at,
                                input={"command": "pytest -q"},
                                status="success",
                            ),
                        ],
                    )
                ],
            )
        ],
    )
    return LegacySession(
        legacy_id=f"01EMB{idx:021d}",
        harness="claude_code",
        harness_source="anthropic",
        conversation=conv,
        owners=(owner,),
        user_tags=(LegacyTag(name=f"domain:{domain}", applied_at=st_at),),
    )


@pytest.mark.embeddings
def test_embeddings_vector_store_hybrid_search_and_platmap_atlas(tmp_path: Path) -> None:
    """Exercise real ftsvec.VectorStore CAS reuse, hybrid/semantic search, and platmap atlas/related."""
    idx = tmp_path / "index.db"
    vec_dir = tmp_path / "vectors"
    ann_dir = tmp_path / "annotations"
    legacy_db = tmp_path / "legacy.db"
    legacy_db.write_bytes(b"stub")

    sessions: list[LegacySession] = []
    domains = ("db", "ui", "ops")
    for i in range(15):
        dom = domains[i % 3]
        owner = "alice" if i < 12 else "bob"
        parent = f"claude_code::{dom}-{i - 3}" if (i in (3, 4, 5)) else None
        sessions.append(_make_domain_session(i, dom, owner, parent_ext=parent))

    embedder = _SemanticEmbedder()
    with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions)):
        res1 = rebuild_index(
            index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, vectors_dir=vec_dir, embedder=embedder
        )

    assert res1.sessions_indexed == 15
    assert res1.embedded_chunks >= 15
    assert res1.atlas_status == "ready"
    assert embedder.embed_calls >= 1

    # CAS vector store persisted on disk and reuses existing vectors on cold rebuild after nuking index.db
    store = VectorStore(vec_dir, embedder)
    assert store.identity == embedder.identity and store.space
    calls_after_first = embedder.embed_calls
    idx.unlink()
    with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions)):
        res2 = rebuild_index(
            index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, vectors_dir=vec_dir, embedder=embedder
        )
    assert res2.embedded_chunks == res1.embedded_chunks
    assert embedder.embed_calls == calls_after_first  # 100% CAS hit, zero re-embedding!

    # Atlas geometry + kin-free neighbours + owner-scoped private atlas
    atlas = get_atlas(idx)
    assert atlas["status"] == "ready"
    pts = atlas["points"]
    assert len(pts["ids"]) == 15 and len(pts["nn"]) == 45
    assert max(abs(v) for v in pts["x"]) <= 1.0 and max(abs(v) for v in pts["y"]) <= 1.0
    bob_atlas = get_atlas(idx, owner="bob")
    assert bob_atlas["status"] == "ready" and len(bob_atlas["points"]["ids"]) == 3

    # Incremental placement when adding 1 new session (< 25% growth)
    sessions.append(_make_domain_session(15, "db", "alice"))
    with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions)):
        rebuild_index(
            index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, vectors_dir=vec_dir, embedder=embedder
        )
    atlas_placed = get_atlas(idx)
    assert atlas_placed["layout"]["survey"] == atlas["layout"]["survey"]
    assert atlas_placed["layout"]["placed_later"] == 1

    # Hybrid + semantic + auto search modes (conversations & chunks)
    for mode in ("auto", "hybrid", "semantic"):
        res_s = search_index(
            idx, "sqlite btree schema", mode=mode, view="conversations", vectors_dir=vec_dir, embedder=embedder, n=5
        )
        assert res_s["mode"] == "hybrid" and res_s["result_count"] >= 1
        top_det = get_conversation_detail(idx, res_s["results"][0]["conversation_id"])
        assert top_det is not None and top_det["conversation"]["workspace"] == "/work/db"

    chunks_s = search_index(
        idx,
        "kubernetes helm pod",
        mode="hybrid",
        view="chunks",
        vectors_dir=vec_dir,
        embedder=embedder,
        owner="alice",
        n=5,
    )
    assert chunks_s["mode"] == "hybrid" and chunks_s["view"] == "chunks" and chunks_s["result_count"] >= 1

    # Related with kin=flag vs kin=exclude
    child_sid = session_id(
        session_ref("claude_code", canonical_sid("claude_code", sessions[3].conversation.external_id))
    )
    rel_ex = get_related(idx, child_sid, kin="exclude", n=8)
    assert rel_ex is not None and rel_ex["status"] == "ready" and all(r["kin"] is None for r in rel_ex["related"])


@pytest.mark.embeddings
def test_embeddings_fastembed_real_model_rebuild_search_and_atlas(tmp_path: Path) -> None:
    """Real fastembed ONNX model E2E through CLI rebuild, semantic/hybrid search, and ready atlas."""
    pytest.importorskip("fastembed")

    vault_dir = tmp_path / "vault"
    ann_dir = tmp_path / "annotations"
    vec_dir = tmp_path / "vectors"
    idx_path = tmp_path / "index.db"
    cfg_path = tmp_path / "config.toml"
    absent_legacy = tmp_path / "no-legacy.db"
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()

    cfg_path.write_text('[embed]\nbackend = "fastembed"\n', encoding="utf-8")
    common = [
        "--vault",
        str(vault_dir),
        "--annotations",
        str(ann_dir),
        "--vectors",
        str(vec_dir),
        "--index",
        str(idx_path),
        "--legacy-db",
        str(absent_legacy),
        "--config",
        str(cfg_path),
        "--device",
        "embed-real",
    ]
    samples = [
        (
            "real-k8s",
            "/work/ops",
            "Deploy kubernetes pods with helm ingress",
            "Cluster deployment verified.",
            "2026-08-01T10:00:00Z",
        ),
        (
            "real-db",
            "/work/db",
            "Optimize sqlite btree query plan and wal",
            "Database index latency improved.",
            "2026-08-02T10:00:00Z",
        ),
        (
            "real-ui",
            "/work/ui",
            "Refine react css grid layout and viewport",
            "Browser styling looks crisp.",
            "2026-08-03T10:00:00Z",
        ),
        (
            "real-rs",
            "/work/rs",
            "Resolve rust async borrow checker error",
            "Cargo test suite passes.",
            "2026-08-04T10:00:00Z",
        ),
    ]
    for sid, ws, prompt, reply, ts in samples:
        log_file = logs_dir / f"{sid}.jsonl"
        log_file.write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "type": "user",
                            "sessionId": sid,
                            "cwd": ws,
                            "timestamp": ts,
                            "uuid": f"{sid}-u1",
                            "message": {"role": "user", "content": [{"type": "text", "text": prompt}]},
                        }
                    ),
                    json.dumps(
                        {
                            "type": "assistant",
                            "sessionId": sid,
                            "timestamp": ts,
                            "uuid": f"{sid}-a1",
                            "message": {
                                "role": "assistant",
                                "model": "claude-sonnet-4-5-20250929",
                                "content": [{"type": "text", "text": reply}],
                                "usage": {"input_tokens": 100, "output_tokens": 30},
                            },
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        out, err = io.StringIO(), io.StringIO()
        assert (
            cli_main(
                ["capture", "--harness", "claude_code", "--path", str(log_file), "--force", "--json", *common],
                stdout=out,
                stderr=err,
            )
            == 0
        ), err.getvalue()

    out, err = io.StringIO(), io.StringIO()
    assert cli_main(["rebuild", "--no-include-legacy", "--json", *common], stdout=out, stderr=err) == 0, err.getvalue()
    reb = json.loads(out.getvalue())
    assert reb["sessions_indexed"] == 4 and reb["embedded_chunks"] >= 4 and reb["atlas_status"] == "ready"

    for mode, query_text in (("semantic", "container orchestration cluster"), ("hybrid", "sqlite database index")):
        out, err = io.StringIO(), io.StringIO()
        assert cli_main(["search", query_text, "--mode", mode, "--json", *common], stdout=out, stderr=err) == 0, (
            err.getvalue()
        )
        payload = json.loads(out.getvalue())
        assert payload["mode"] == "hybrid" and payload["result_count"] >= 1

    atlas = get_atlas(idx_path)
    assert atlas["status"] == "ready" and atlas["index"]["model"].startswith("fastembed:")


@pytest.mark.slow
def test_slow_scaled_nuke_and_concurrent_swap_stress(tmp_path: Path) -> None:
    """Scaled stress test: 36 sessions, concurrent readers/swaps/tag-writers, then full Nuke-the-Index parity."""
    idx = tmp_path / "index.db"
    vec_dir = tmp_path / "vectors"
    ann_dir = tmp_path / "annotations"
    legacy_db = tmp_path / "legacy.db"
    legacy_db.write_bytes(b"stub")

    domains = ("db", "ui", "ops")
    sessions = [_make_domain_session(i, domains[i % 3], "alice" if i < 24 else "bob") for i in range(36)]
    embedder = _SemanticEmbedder()
    sids = [
        session_id(session_ref("claude_code", canonical_sid("claude_code", s.conversation.external_id)))
        for s in sessions
    ]

    with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions)):
        rebuild_index(
            index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, vectors_dir=vec_dir, embedder=embedder
        )

    stop = threading.Event()
    errors: list[BaseException] = []
    read_ops = [0]

    def _reader(tid: int) -> None:
        try:
            while not stop.is_set():
                assert len(list_conversations(idx, n=0)["conversations"]) == 36
                det = get_conversation_detail(idx, sids[tid % len(sids)], visible=frozenset({"metrics"}))
                assert det is not None and len(det["conversation"]["turn_metrics"]["rows"]) == 1
                assert get_stats(idx)["counts"]["conversations"] == 36
                assert get_stats_economy(idx)["conversations"] == 36
                assert get_conversation_files(idx, sids[0]) is not None
                assert get_atlas(idx)["status"] == "ready"
                assert search_index(idx, "pipeline", mode="fts")["result_count"] >= 1
                read_ops[0] += 1
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    def _writer(device: str, start_idx: int) -> None:
        try:
            for k in range(15):
                target = sids[(start_idx + k) % len(sids)]
                res = apply_tag_mutation(
                    index_path=idx,
                    annotations_dir=ann_dir,
                    device=device,
                    actor=f"actor-{device}",
                    action="apply",
                    entity_id=target,
                    tags=[f"stress-{device}-{k}"],
                )
                assert res["action"] == "apply"
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    def _rebuilder() -> None:
        try:
            for _ in range(6):
                rebuild_index(
                    index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, vectors_dir=vec_dir, embedder=embedder
                )
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions)):
        readers = [threading.Thread(target=_reader, args=(i,)) for i in range(4)]
        writers = [
            threading.Thread(target=_writer, args=(dev, i * 5)) for i, dev in enumerate(("dev-a", "dev-b", "dev-c"))
        ]
        rebuilder = threading.Thread(target=_rebuilder)
        for t in [*readers, *writers, rebuilder]:
            t.start()
        for t in [*writers, rebuilder]:
            t.join(timeout=60)
        stop.set()
        for t in readers:
            t.join(timeout=20)

    assert not errors, f"stress errors: {errors!r}"
    assert read_ops[0] > 0
    for suffix in ("-wal", "-shm", "-journal"):
        assert not Path(f"{idx}{suffix}").exists()

    expected_tags = {f"stress-{dev}-{k}" for dev in ("dev-a", "dev-b", "dev-c") for k in range(15)}
    assert expected_tags <= {ev.tag for ev in read_annotations(ann_dir) if ev.state == "present"}

    # Verify every committed tag is live and survives a full Nuke-the-Index cold rebuild bit-identically
    conn = open_index_ro(idx)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        live_tags = {str(r[0]) for r in conn.execute("SELECT tag FROM session_tags")}
        assert expected_tags <= live_tags
    finally:
        conn.close()

    econ_before = get_stats_economy(idx)
    list_before = list_conversations(
        idx, n=0, visible=frozenset({"opening", "harness", "lineage", "timing", "economy"})
    )
    idx.unlink()
    with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions)):
        rebuild_index(
            index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, vectors_dir=vec_dir, embedder=embedder
        )
    assert get_stats_economy(idx) == econ_before
    assert (
        list_conversations(idx, n=0, visible=frozenset({"opening", "harness", "lineage", "timing", "economy"}))
        == list_before
    )
