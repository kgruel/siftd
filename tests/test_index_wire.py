"""Wire-contract, builder, atlas/related, search, owner-scoping, and tag mutation tests."""

from __future__ import annotations

import hashlib
import re
import subprocess
import sys
import threading
import time
import types
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import harnesslog
import numpy as np
import pytest
from ftsvec import EmbedderUnavailable
from harnesslog.decoders import HARNESSES
from harnesslog.tree import ContentBlock, Conversation, Lineage, Prompt, Response, ToolCall, Usage
from rawcask import Address, Generation, Vault, VaultError

from siftd.annotations import append_annotation
from siftd.capture.vault import DecodedEnvelope, HostFacts
from siftd.ids import canonical_sid, session_id, session_ref, workspace_id
from siftd.index.builder import apply_tag_mutation, rebuild_index
from siftd.index.embedder import (
    DEFAULT_FASTEMBED_MODEL,
    EMBEDDER_BACKENDS,
    EmbedderConfigError,
    EmbedderExtraMissingError,
    EmbedderSettings,
    FastEmbedder,
    resolve_embedder,
    resolve_search_embedder,
)
from siftd.index.query import (
    AmbiguousPrefixError,
    IndexUnavailableError,
    get_atlas,
    get_conversation_detail,
    get_conversation_files,
    get_event_detail,
    get_health,
    get_related,
    get_stats,
    get_stats_economy,
    get_workspace_detail,
    list_conversations,
    list_tags,
    list_workspaces,
    resolve_session_id,
    search_index,
)
from siftd.legacy.reader import LegacySession, LegacyTag

ISO_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
FIXTURES = Path(__file__).parent / "fixtures"


class _StubEmbedder:
    """Deterministic unit-norm bag-of-words + hash embedder (satisfies ftsvec.Embedder)."""

    def __init__(self, dim: int = 16, identity: str = "stub-embed-v1") -> None:
        self.dim = dim
        self.identity = identity

    def embed(self, texts: list[str], purpose: str = "document") -> np.ndarray:
        del purpose
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            words = re.findall(r"[a-z0-9_]+", text.lower()) or ["empty"]
            for w in words:
                digest = hashlib.sha256(w.encode("utf-8")).digest()
                idx = digest[0] % self.dim
                sign = 1.0 if (digest[1] & 1) == 0 else -1.0
                out[i, idx] += sign * (1.0 + (digest[2] / 255.0))
            norm = float(np.linalg.norm(out[i]))
            if norm > 0:
                out[i] /= norm
            else:
                out[i, 0] = 1.0
        return out


def _make_conv(
    ext_id: str,
    *,
    started_at: str,
    ended_at: str,
    workspace: str = "/work/alpha",
    model: str = "claude-sonnet-4-5-20250929",
    topic: str = "sqlite index architecture",
    files: tuple[str, ...] = ("/work/alpha/src/db.py",),
    shell_cmd: str | None = "pytest tests/",
    parent_ext: str | None = None,
    link_kind: str = "subagent",
    open_tail: bool = False,
    with_preamble: bool = False,
    empty_text: bool = False,
) -> Conversation:
    tcs: list[ToolCall] = []
    for idx, fpath in enumerate(files):
        tcs.append(
            ToolCall(
                tool_name="file.read" if idx == 0 else "file.edit",
                external_id=f"{ext_id}-f{idx}",
                timestamp=started_at,
                input={"file_path": fpath},
                result={"ok": True},
                status="success",
                attributes={"completed_at": ended_at},
            )
        )
    if shell_cmd is not None:
        tcs.append(
            ToolCall(
                tool_name="shell.execute",
                external_id=f"{ext_id}-sh",
                timestamp=started_at,
                input={"command": shell_cmd},
                result={"exit_code": 0},
                status="success",
            )
        )
    prompts = []
    if not empty_text:
        prompts.append(
            Prompt(
                external_id=f"{ext_id}-p0",
                timestamp=started_at,
                content=[ContentBlock("text", {"text": f"Working on {topic} in {workspace}"})],
                responses=[
                    Response(
                        external_id=f"{ext_id}-r0",
                        timestamp=ended_at,
                        model=model,
                        provider="anthropic" if model.startswith("claude") else "openai",
                        usage=Usage(input_tokens=1200, output_tokens=300),
                        attributes={
                            "cache_read_input_tokens": "600",
                            "cache_creation_input_tokens": "200",
                            "cache_creation_ephemeral_5m_input_tokens": "200",
                        },
                        content=[
                            ContentBlock("thinking", {"thinking": f"Thinking about {topic}"}),
                            ContentBlock("text", {"text": f"Completed work on {topic} with tests."}),
                            *[ContentBlock("tool_use", {"id": tc.external_id, "name": tc.tool_name}) for tc in tcs],
                        ],
                        tool_calls=tcs,
                    )
                ],
            )
        )
        prompts.append(
            Prompt(
                external_id=f"{ext_id}-p1",
                timestamp=ended_at,
                content=[ContentBlock("text", {"text": f"Follow up on {topic} verification"})],
                responses=[]
                if open_tail
                else [
                    Response(
                        external_id=f"{ext_id}-r1",
                        timestamp=ended_at,
                        model=model,
                        provider="anthropic" if model.startswith("claude") else "openai",
                        usage=Usage(input_tokens=1500, output_tokens=200),
                        content=[ContentBlock("text", {"text": f"Verified {topic} cleanly."})],
                    )
                ],
            )
        )
    preamble = (
        [
            Response(
                external_id=f"{ext_id}-pre",
                timestamp=started_at,
                model=model,
                usage=Usage(input_tokens=100, output_tokens=20),
                content=[ContentBlock("text", {"text": "Preamble context"})],
            )
        ]
        if with_preamble
        else []
    )
    return Conversation(
        harness="claude_code",
        external_id=ext_id,
        workspace_path=workspace,
        branch="main",
        started_at=started_at,
        ended_at=ended_at,
        lineage=[Lineage(kind=link_kind, parent=parent_ext)] if parent_ext else [],
        preamble=preamble,
        prompts=prompts,
    )


def _assert_iso_z(val: Any) -> None:
    assert isinstance(val, str) and ISO_Z_RE.fullmatch(val), f"expected UTC-Z ISO string, got {val!r}"


def _build_rich_corpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, embed: bool = True) -> dict[str, Any]:
    """Build an index combining vault + legacy sessions, owners, kin, files, tags, and embeddings."""
    vault_dir = tmp_path / "vault"
    Vault(vault_dir, "laptop")
    ann_dir = tmp_path / "annotations"
    vec_dir = tmp_path / "vectors"
    legacy_db = tmp_path / "legacy_siftd.db"
    legacy_db.write_bytes(b"placeholder")
    index_path = tmp_path / "index.db"

    # Vault fixture (real claude_code_minimal.jsonl + erased lines=False blob that raises VaultError)
    cc_harness = next(h for h in HARNESSES if h.name == "claude_code")
    cc_src = tmp_path / "test-session-1.jsonl"
    cc_src.write_bytes((FIXTURES / "claude_code_minimal.jsonl").read_bytes())
    cc_bundle = harnesslog.open_file(cc_harness, cc_src)
    cc_conv = harnesslog.assemble(cc_bundle).conversations[0]
    cc_cref = session_ref(
        "claude_code", canonical_sid("claude_code", cc_conv.external_id, path_key=harnesslog.assemble(cc_bundle).key)
    )
    cc_sid = session_id(cc_cref)

    def _fake_list(_vault: Vault, harness: Any) -> list[Address]:
        if harness.name == "claude_code":
            return [Address("laptop", "claude/minimal.jsonl", 1)]
        if harness.name == "opencode":
            return [Address("laptop", "opencode/erased.db", 1)]
        return []

    def _fake_reconstruct(_vault: Vault, harness: Any, addr: Address, *, tail: bool = False) -> DecodedEnvelope:
        if harness.name == "opencode":
            raise VaultError("erased")
        gen = Generation(
            address=addr,
            shape="lines",
            chunks=(),
            erased=(),
            through_line=1,
            through_byte=1,
            current=True,
            input_key="k",
            path=None,
        )
        return DecodedEnvelope(
            bundle=cc_bundle,
            generation=gen,
            host_facts=HostFacts(git_remote="git@github.com:org/alpha.git", branch="feat/vault"),
            erased_lines=(),
        )

    monkeypatch.setattr("siftd.capture.vault.list_primary_sources", _fake_list)
    monkeypatch.setattr("siftd.capture.vault.reconstruct_bundle", _fake_reconstruct)

    # Legacy sessions: includes duplicate of vault session (to test vault-wins + legacy alias/owner/tag preservation!),
    # 10 diverse sessions across 2 owners (alice & bob), parent+child+sibling+fork kin, duplicate text, empty session,
    # unrecorded-files session.
    topics = [
        (
            "claude_code::s01",
            "2026-03-01T10:00:00Z",
            "2026-03-01T10:05:00Z",
            "/work/alpha",
            "claude-sonnet-4-5-20250929",
            "sqlite fts5 fulltext indexing search query",
            ("/work/alpha/src/db.py", "/work/alpha/src/query.py"),
            "pytest tests/",
            None,
            "subagent",
            True,
            True,
            False,
        ),
        (
            "claude_code::s02",
            "2026-03-02T11:00:00Z",
            "2026-03-02T11:04:00Z",
            "/work/alpha",
            "claude-sonnet-4-5-20250929",
            "sqlite fts5 subagent indexing helper",
            ("/work/alpha/src/db.py",),
            "ruff check src",
            "claude_code::s01",
            "subagent",
            False,
            False,
            False,
        ),
        (
            "claude_code::s03",
            "2026-03-02T11:10:00Z",
            "2026-03-02T11:14:00Z",
            "/work/alpha",
            "claude-sonnet-4-5-20250929",
            "sqlite fts5 sibling indexing helper",
            ("/work/alpha/src/db.py",),
            "git status",
            "claude_code::s01",
            "subagent",
            False,
            False,
            False,
        ),
        (
            "claude_code::s04",
            "2026-03-03T12:00:00Z",
            "2026-03-03T12:06:00Z",
            "/work/alpha",
            "claude-opus-4-5",
            "kubernetes helm deployment ingress cluster pods",
            ("/work/alpha/deploy/helm.yaml",),
            "kubectl get pods",
            "claude_code::s01",
            "fork",
            False,
            False,
            False,
        ),
        (
            "claude_code::s05",
            "2026-03-04T13:00:00Z",
            "2026-03-04T13:05:00Z",
            "/work/beta",
            "gpt-5",
            "react typescript frontend css canvas animation",
            (),
            "npm test",
            None,
            "subagent",
            False,
            False,
            False,
        ),
        (
            "claude_code::s06",
            "2026-03-05T14:00:00Z",
            "2026-03-05T14:04:00Z",
            "/work/beta",
            "gpt-5",
            "react typescript frontend css canvas animation",
            ("/work/beta/ui/app.ts",),
            "npm run build",
            None,
            "subagent",
            False,
            False,
            False,
        ),
        (
            "claude_code::s07",
            "2026-03-06T15:00:00Z",
            "2026-03-06T15:04:00Z",
            "/work/gamma",
            "claude-sonnet-4-5-20250929",
            "postgres migration vacuum btree planner tuning",
            ("/work/gamma/sql/mig.sql",),
            "psql -c 'SELECT 1'",
            None,
            "subagent",
            False,
            False,
            False,
        ),
        (
            "claude_code::s08",
            "2026-03-07T16:00:00Z",
            "2026-03-07T16:04:00Z",
            "/work/gamma",
            "claude-sonnet-4-5-20250929",
            "rust cargo borrow checker async tokio runtime",
            ("/work/gamma/src/main.rs",),
            "cargo test",
            None,
            "subagent",
            False,
            False,
            False,
        ),
        (
            "claude_code::s09",
            "2026-03-08T17:00:00Z",
            "2026-03-08T17:04:00Z",
            "/work/delta",
            "claude-sonnet-4-5-20250929",
            "python hypothesis property testing stateful oracle",
            ("/work/delta/tests/test_prop.py",),
            "pytest -q",
            None,
            "subagent",
            False,
            False,
            False,
        ),
        (
            "claude_code::s10",
            "2026-03-09T18:00:00Z",
            "2026-03-09T18:01:00Z",
            "/work/delta",
            "claude-sonnet-4-5-20250929",
            "empty",
            (),
            None,
            None,
            "subagent",
            False,
            False,
            True,
        ),
    ]

    legacy_list: list[LegacySession] = [
        # Duplicate of vault session with legacy ULID + owner + tag -> vault body wins, legacy metadata kept!
        LegacySession(
            legacy_id="01LEGACYVAULTDUP0000000000",
            harness="claude_code",
            harness_source="anthropic",
            conversation=cc_conv,
            git_remote="git@github.com:org/alpha.git",
            owners=("alice",),
            user_tags=(LegacyTag(name="from-legacy", applied_at="2026-03-01T00:00:00Z"),),
        )
    ]

    sid_map: dict[str, str] = {"vault_cc": cc_sid}
    for idx, (ext, st, en, ws, mod, topic, files, sh, par, lkind, open_t, pre, empty_t) in enumerate(topics, start=1):
        owner = "alice" if idx <= 7 else "bob"
        conv = _make_conv(
            ext,
            started_at=st,
            ended_at=en,
            workspace=ws,
            model=mod,
            topic=topic,
            files=files,
            shell_cmd=sh,
            parent_ext=par,
            link_kind=lkind,
            open_tail=open_t,
            with_preamble=pre,
            empty_text=empty_t,
        )
        cref = session_ref("claude_code", canonical_sid("claude_code", ext))
        sid_map[f"s{idx:02d}"] = session_id(cref)
        legacy_list.append(
            LegacySession(
                legacy_id=f"01LEG{idx:02d}0000000000000000000",
                harness="claude_code",
                harness_source="anthropic" if mod.startswith("claude") else "openai",
                conversation=conv,
                git_remote=f"git@github.com:org/{ws.rsplit('/', 1)[-1]}.git",
                owners=(owner,),
                user_tags=(LegacyTag(name=f"topic:group{1 if idx <= 4 else 2}", applied_at=st),),
                event_legacy_ids={
                    ("prompt", 0): f"01EV_P0_{idx:02d}",
                    ("response", 0): f"01EV_R0_{idx:02d}",
                    ("tool_call", 0): f"01EV_TC0_{idx:02d}",
                },
            )
        )

    monkeypatch.setattr("siftd.legacy.reader.read_legacy_db", lambda _p: iter(legacy_list))
    append_annotation(ann_dir, "laptop", target=cc_cref, tag="starred", state="present", by="alice")

    embedder = _StubEmbedder() if embed else None
    res = rebuild_index(
        index_path=index_path,
        vault_dir=vault_dir,
        annotations_dir=ann_dir,
        legacy_db=legacy_db,
        vectors_dir=vec_dir if embed else None,
        embedder=embedder,
        default_owner="alice",
        build_atlas=True,
    )
    return {
        "index_path": index_path,
        "vault_dir": vault_dir,
        "ann_dir": ann_dir,
        "vec_dir": vec_dir,
        "legacy_db": legacy_db,
        "embedder": embedder,
        "res": res,
        "sids": sid_map,
        "legacy_list": legacy_list,
    }


def test_wire_list_detail_events_files_stats_tags_workspaces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exhaustive Sieve wire-contract checks (matching ui/tools/check-wire.ts + @verifier #7)."""
    env = _build_rich_corpus(tmp_path, monkeypatch, embed=True)
    idx, sids = env["index_path"], env["sids"]
    res = env["res"]
    assert res.from_vault == 1
    assert res.from_legacy == 10
    assert res.sessions_indexed == 11
    assert res.atlas_status == "ready"

    # ---- /api/v1/health
    h_full = get_health(idx, include_counts=True)
    assert h_full["service"] == "siftd" and h_full["status"] == "ok" and h_full["conversations"] == 11
    assert not h_full["migration_pending"] and h_full["db_size_bytes"] > 0
    h_min = get_health(idx, include_counts=False)
    assert "conversations" not in h_min and "db_size_bytes" not in h_min

    # ---- resolve_session_id (exact, canonical_ref, legacy ULID, unique prefix, ambiguous prefix, owner scoping)
    assert resolve_session_id(idx, "01LEGACYVAULTDUP0000000000") == sids["vault_cc"]
    assert resolve_session_id(idx, "01LEG010000000000000000000") == sids["s01"]
    assert resolve_session_id(idx, sids["s01"][:10]) == sids["s01"]
    assert resolve_session_id(idx, sids["s08"], owner="alice") is None
    assert resolve_session_id(idx, sids["s08"], owner="bob") == sids["s08"]
    with pytest.raises(AmbiguousPrefixError) as exc_info:
        resolve_session_id(idx, "s_")
    assert exc_info.value.to_dict()["kind"] == "ambiguous_prefix"

    # ---- /api/v1/conversations (filters, visible, omit, fields, FTS5 prefix syntax, economy totals parity)
    all_vis = frozenset({"opening", "harness", "lineage", "timing", "economy"})
    listing = list_conversations(idx, n=0, visible=all_vis)["conversations"]
    assert len(listing) == 11
    by_id = {c["id"]: c for c in listing}
    for c in listing:
        _assert_iso_z(c["started_at"])
        if "ended_at" in c:
            _assert_iso_z(c["ended_at"])
        assert "cache_creation_tokens" in c and "cache_creation_5m_tokens" in c and "cache_creation_1h_tokens" in c
        if c["id"] == sids["s01"]:
            assert c.get("preamble") is True
        elif c["id"] == sids["s02"]:
            assert "preamble" not in c
            assert c["parent_id"] == sids["s01"]
            assert c["links"] == [{"kind": "subagent", "parent_id": sids["s01"]}]

    # Vault won over legacy AND kept legacy tags + annotations
    assert set(by_id[sids["vault_cc"]]["tags"]) >= {"from-legacy", "starred"}
    assert by_id[sids["vault_cc"]]["branch"] == "feat/vault"

    # Owner scoping
    alice_list = list_conversations(idx, owner="alice", n=0)["conversations"]
    bob_list = list_conversations(idx, owner="bob", n=0)["conversations"]
    assert len(alice_list) == 8 and len(bob_list) == 3
    assert set(c["id"] for c in alice_list).isdisjoint({c["id"] for c in bob_list})

    # Sieve FTS5 prefix syntax `"sqlite"* "fts5"*` + fields=id + omit=token_coverage + tag prefix `topic:` / `shell:`
    id_only = list_conversations(idx, search='"sqlite"* "fts5"*', fields=frozenset({"id"}))["conversations"]
    assert id_only and all(set(r) == {"id"} for r in id_only)
    assert sids["s01"] in {r["id"] for r in id_only}
    no_cov = list_conversations(idx, omit=frozenset({"token_coverage"}), tag="topic:", n=50)["conversations"]
    assert no_cov and all("token_coverage" not in r for r in no_cov)
    shell_filtered = list_conversations(idx, tag="shell:test", n=50)["conversations"]
    assert sids["s01"] in {r["id"] for r in shell_filtered}
    assert list_conversations(idx, workspace="github.com:org/beta", n=50)["conversations"]

    # Economy totals match list(?visible=economy) sums exactly
    econ = get_stats_economy(idx)
    assert econ["conversations"] == 11
    assert econ["tokens"]["input"] == sum(c["input_tokens"] for c in listing)
    assert econ["tokens"]["output"] == sum(c["output_tokens"] for c in listing)
    assert econ["tokens"]["cache_creation"] == sum(c["cache_creation_tokens"] for c in listing)
    list_cost = round(sum(c["cost"] for c in listing if c["cost"] is not None), 6)
    assert econ["cost"]["total"] == pytest.approx(list_cost)
    assert get_stats_economy(idx, model="gpt-5")["conversations"] == 2

    # ---- /api/v1/conversations/{id} + visible=metrics + windowing + around + tool_content
    plain = get_conversation_detail(idx, sids["s01"])
    assert plain is not None and "turn_metrics" not in plain and "turn_metrics" not in plain["conversation"]
    for t in plain["conversation"]["turns"]:
        for blk in t["narrative"]:
            if blk["type"] == "tool_call":
                assert "tags" not in blk

    with_m = get_conversation_detail(
        idx, sids["s01"], visible=frozenset({"metrics", "lineage"}), include_thinking=True, include_tool_content=True
    )
    assert with_m is not None
    conv = with_m["conversation"]
    tm = conv["turn_metrics"]
    assert tm["cost_basis"] == "responses" and len(tm["rows"]) == len(conv["turns"]) == 3
    # Open final turn invariants (check-wire.ts:218-233)
    open_row = tm["rows"][-1]
    assert open_row["ended_at"] is None and open_row["duration_ms"] is None
    assert (
        open_row["responses"] == 0
        and open_row["context_tokens"] is None
        and open_row["cost"] is None
        and open_row["models"] == []
    )
    # Every tool_call block carries tags + tool_call_id + event_id
    tcs = [b for t in conv["turns"] for b in t["narrative"] if b["type"] == "tool_call"]
    assert tcs and all(isinstance(b["tags"], list) and b["tool_call_id"] and b["event_id"] for b in tcs)
    assert any("shell:test" in b["tags"] for b in tcs)

    # Windowed fetch still carries ALL turn_metrics rows!
    win = get_conversation_detail(
        idx,
        sids["s01"],
        visible=frozenset({"metrics"}),
        anchor="at_turn",
        anchor_value="1",
        window_start=0,
        window_end=0,
    )
    assert win is not None and len(win["conversation"]["turns"]) == 1
    assert len(win["conversation"]["turn_metrics"]["rows"]) == 3

    # anchor=around uses ftsvec.match_units
    around = get_conversation_detail(
        idx, sids["s01"], anchor="around", anchor_value="fulltext", window_start=0, window_end=0
    )
    assert around is not None and len(around["conversation"]["turns"]) == 1
    with pytest.raises(ValueError):
        get_conversation_detail(idx, sids["s01"], anchor="bogus")

    # Cross-owner detail -> None
    assert get_conversation_detail(idx, sids["s08"], owner="alice") is None

    # ---- /api/v1/events/{id} (incl. legacy event ULID + neighbors + tool_call_id from detail)
    ev_tc = get_event_detail(idx, tcs[0]["tool_call_id"], neighbors=True)
    assert ev_tc is not None and ev_tc["kind"] == "tool_call" and "completed_at" in ev_tc["tool_call"]["attributes"]
    _assert_iso_z(ev_tc["tool_call"]["attributes"]["completed_at"])
    ev_leg_pre = get_event_detail(idx, "01EV_R0_01", neighbors=True)
    assert (
        ev_leg_pre is not None
        and ev_leg_pre["kind"] == "response"
        and ev_leg_pre["neighbors"]["next_event_id"] is not None
    )
    ev_leg_tc = get_event_detail(idx, "01EV_R0_02", neighbors=True)
    assert ev_leg_tc is not None and ev_leg_tc["kind"] == "response" and ev_leg_tc["tool_calls"]
    assert get_event_detail(idx, "01EV_R0_08", owner="alice") is None

    # ---- /api/v1/conversations/{id}/files (recorded, shared, unrecorded)
    f_s01 = get_conversation_files(idx, sids["s01"])
    assert f_s01 is not None and f_s01["coverage"]["recorded"] is True and f_s01["coverage"]["note"] is None
    assert len(f_s01["files"]) == 2
    for f in f_s01["files"]:
        assert f["path"].startswith("/") and f["basename"] == f["path"].rsplit("/", 1)[-1]
        _assert_iso_z(f["first_at"])
        _assert_iso_z(f["last_at"])
        assert f["first_at"] <= f["last_at"]
    assert {s["id"] for s in f_s01["shared"]} == {sids["s02"], sids["s03"]}
    f_unrec = get_conversation_files(idx, sids["s05"])
    assert f_unrec is not None and f_unrec["coverage"]["recorded"] is False
    assert f_unrec["files"] == [] and isinstance(f_unrec["coverage"]["note"], str) and f_unrec["coverage"]["note"]
    assert get_conversation_files(idx, "NOSUCHID") is None

    # ---- /api/v1/stats, /api/v1/tags?visible=activity, /api/v1/workspaces/{id}
    st = get_stats(idx)
    assert st["counts"]["conversations"] == 11 and st["token_coverage"]["responses"] > 0
    tags_act = list_tags(idx, visible=frozenset({"activity"}))["tags"]
    assert any(t["name"] == "shell:test" and t["auto"] is True and t["tool_call_count"] >= 1 for t in tags_act)
    assert any(
        t["name"] == "topic:group1" and isinstance(t["activity"], list) and len(t["activity"]) == 12 for t in tags_act
    )

    ws_list = list_workspaces(idx, owner="alice")["workspaces"]
    alpha_id = workspace_id("/work/alpha")
    delta_id = workspace_id("/work/delta")
    assert any(w["id"] == alpha_id for w in ws_list)
    assert not any(w["id"] == delta_id for w in ws_list)
    ws_detail = get_workspace_detail(idx, alpha_id, owner="alice")
    assert ws_detail is not None and ws_detail["sessions"] >= 4 and ws_detail["recent"]
    assert get_workspace_detail(idx, delta_id, owner="alice") is None  # IDOR safe!


def test_wire_atlas_related_incremental_place_and_search(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify check-wire.ts atlas/related invariants, owner-scoped atlas, incremental place(), and search modes."""
    env = _build_rich_corpus(tmp_path, monkeypatch, embed=True)
    idx, sids = env["index_path"], env["sids"]

    # ---- /api/v1/atlas (check-wire.ts lines 57-122)
    atlas = get_atlas(idx)
    assert atlas["status"] == "ready"
    index_info, L, P, C = atlas["index"], atlas["layout"], atlas["points"], atlas["clusters"]
    _assert_iso_z(index_info["built_at"])
    _assert_iso_z(L["surveyed_at"])
    assert index_info["conversations_indexed"] + index_info["conversations_empty"] <= index_info["conversations_total"]
    assert 0 <= index_info["conversations_empty"] <= atlas["unplaced"]["count"]
    assert sids["s10"] in atlas["unplaced"]["ids"]
    assert abs(L["neighbours_kept"] * 100 - round(L["neighbours_kept"] * 100)) < 1e-9

    n = len(P["ids"])
    assert n == 10 and len(P["x"]) == len(P["y"]) == len(P["cluster"]) == n and len(P["nn"]) == 3 * n
    mx, my = max(abs(v) for v in P["x"]), max(abs(v) for v in P["y"])
    assert mx <= 1.0 and my <= 1.0 and max(mx, my) >= 0.9999 and mx >= my
    assert all(abs(v * 1e4 - round(v * 1e4)) < 1e-6 for v in [*P["x"], *P["y"]])
    # nn never self, never dup, never kin
    kin_pairs = {
        (sids["s01"], sids["s02"]),
        (sids["s01"], sids["s03"]),
        (sids["s02"], sids["s03"]),
        (sids["s01"], sids["s04"]),
    }
    for i in range(n):
        trio = [j for j in P["nn"][3 * i : 3 * i + 3] if j >= 0]
        assert i not in trio and len(set(trio)) == len(trio)
        for j in trio:
            assert (P["ids"][i], P["ids"][j]) not in kin_pairs and (P["ids"][j], P["ids"][i]) not in kin_pairs
    # Clusters: centre on real member, exemplars 1..3 in ids
    atlas_set = set(P["ids"])
    for c in C:
        assert c["size"] == sum(1 for cl in P["cluster"] if cl == c["id"])
        assert any(
            P["cluster"][i] == c["id"] and P["x"][i] == c["centre"][0] and P["y"][i] == c["centre"][1] for i in range(n)
        )
        assert 1 <= len(c["exemplars"]) <= 3 and all(ex in atlas_set for ex in c["exemplars"])
        assert 0 < c["workspace"]["share"] <= 1 and 0 < c["harness"]["share"] <= 1

    # Owner-scoped private atlas sees ONLY owner's sessions
    alice_atlas = get_atlas(idx, owner="alice")
    assert alice_atlas["status"] == "ready"
    assert sids["s08"] not in alice_atlas["points"]["ids"] and sids["s08"] not in alice_atlas["unplaced"]["ids"]

    # ---- /api/v1/conversations/{id}/related (include / flag / exclude / duplicate collapse / not_indexed)
    rel_flag = get_related(idx, sids["s01"], kin="flag", n=12)
    assert rel_flag is not None and rel_flag["status"] == "ready"
    assert any(r["kin"] in ("child", "fork") for r in rel_flag["related"])
    scores = [r["score"] for r in rel_flag["related"]]
    assert scores == sorted(scores, reverse=True)

    rel_excl = get_related(idx, sids["s01"], kin="exclude", n=12)
    assert rel_excl is not None and all(r["kin"] is None for r in rel_excl["related"])

    # s05 and s06 have identical text -> duplicate collapse drops one when querying from another session or between them
    rel_dup = get_related(idx, sids["s07"], kin="include", n=12)
    assert rel_dup is not None and rel_dup["dropped"]["duplicate"] >= 1

    # Empty session is not_indexed
    rel_empty = get_related(idx, sids["s10"])
    assert rel_empty is not None and rel_empty["status"] == "not_indexed" and rel_empty["related"] == []
    assert get_related(idx, "NOSUCHID") is None
    with pytest.raises(ValueError):
        get_related(idx, sids["s01"], kin="invalid")
    with pytest.raises(ValueError):
        get_related(idx, sids["s01"], n=51)

    # ---- Incremental platmap.place() on second rebuild (+1 session < 25% growth)
    extra_conv = _make_conv(
        "claude_code::s11",
        started_at="2026-03-10T10:00:00Z",
        ended_at="2026-03-10T10:02:00Z",
        workspace="/work/alpha",
        topic="sqlite query planner optimization",
    )
    env["legacy_list"].append(
        LegacySession(
            legacy_id="01LEG110000000000000000000",
            harness="claude_code",
            harness_source="anthropic",
            conversation=extra_conv,
            owners=("alice",),
        )
    )
    res2 = rebuild_index(
        index_path=idx,
        vault_dir=env["vault_dir"],
        annotations_dir=env["ann_dir"],
        legacy_db=env["legacy_db"],
        vectors_dir=env["vec_dir"],
        embedder=env["embedder"],
    )
    assert res2.sessions_indexed == 12
    atlas2 = get_atlas(idx)
    assert (
        atlas2["status"] == "ready"
        and atlas2["layout"]["survey"] == L["survey"]
        and atlas2["layout"]["placed_later"] == 1
    )

    # ---- /api/v1/search (fts, auto, hybrid, semantic, chunks, >>>marks<<<, owner scoping)
    s_fts = search_index(idx, "kubernetes", mode="fts", log=False)
    assert s_fts["mode"] == "fts" and s_fts["result_count"] >= 1
    assert ">>>" in s_fts["results"][0]["best_excerpt"] and "<<<" in s_fts["results"][0]["best_excerpt"]

    s_hyb = search_index(
        idx, "kubernetes pods", mode="hybrid", view="chunks", vectors_dir=env["vec_dir"], embedder=env["embedder"]
    )
    assert s_hyb["mode"] == "hybrid" and s_hyb["view"] == "chunks" and s_hyb["result_count"] >= 1
    assert s_hyb["results"][0]["conversation_id"] == sids["s04"] and s_hyb["results"][0]["turn_index"] in (0, 1)

    s_bob = search_index(idx, "kubernetes", mode="fts", owner="bob")
    assert s_bob["result_count"] == 0 and s_bob["empty_reason"] == "no matches"
    assert search_index(idx, "   ", mode="fts")["empty_reason"] == "empty query"

    with pytest.raises(ValueError):
        search_index(idx, "foo", mode="hybrid")  # missing embeddings
    with pytest.raises(ValueError):
        search_index(idx, "foo", mode="bogus")
    with pytest.raises(ValueError):
        search_index(idx, "foo", view="bogus")


def test_no_index_atlas_and_tag_mutations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify no_index atlas without embeddings and full tag mutation lifecycle (apply/remove/rename/delete)."""
    env = _build_rich_corpus(tmp_path, monkeypatch, embed=False)
    idx, ann_dir, sids = env["index_path"], env["ann_dir"], env["sids"]

    assert get_atlas(idx)["status"] == "no_index"
    assert get_related(idx, sids["s01"])["status"] == "no_index"  # type: ignore[index]

    # apply + idempotent re-apply
    r1 = apply_tag_mutation(
        index_path=idx,
        annotations_dir=ann_dir,
        device="laptop",
        actor="alice",
        action="apply",
        entity_id=sids["s01"],
        tags=["urgent", "db"],
    )
    assert r1 == {
        "action": "apply",
        "results": [{"tag": "urgent", "status": "applied", "count": 1}, {"tag": "db", "status": "applied", "count": 1}],
    }
    r2 = apply_tag_mutation(
        index_path=idx,
        annotations_dir=ann_dir,
        device="laptop",
        actor="alice",
        action="apply",
        entity_id=sids["s01"],
        tags=["urgent"],
    )
    assert r2["results"] == [{"tag": "urgent", "status": "applied", "count": 0}]

    # remove existing, absent-on-entity, unknown tag
    r3 = apply_tag_mutation(
        index_path=idx,
        annotations_dir=ann_dir,
        device="laptop",
        actor="alice",
        action="remove",
        entity_id=sids["s01"],
        tags=["db", "no-such-tag"],
    )
    assert r3["results"] == [
        {"tag": "db", "status": "removed", "count": 1},
        {"tag": "no-such-tag", "status": "not_found", "count": 0},
    ]

    # state override kwarg
    r_state = apply_tag_mutation(
        index_path=idx,
        annotations_dir=ann_dir,
        device="laptop",
        actor="alice",
        action="apply",
        state="absent",
        entity_id=sids["s01"],
        tags=["urgent"],
    )
    assert r_state["action"] == "remove" and r_state["results"] == [{"tag": "urgent", "status": "removed", "count": 1}]

    # rename + duplicate rejection + cross-owner rejection
    apply_tag_mutation(
        index_path=idx,
        annotations_dir=ann_dir,
        device="laptop",
        actor="alice",
        action="apply",
        entity_id=sids["s01"],
        tags=["alpha-tag", "existing-tag"],
        owner="alice",
    )
    ren = apply_tag_mutation(
        index_path=idx,
        annotations_dir=ann_dir,
        device="laptop",
        actor="alice",
        action="rename",
        old_name="alpha-tag",
        new_name="beta-tag",
        owner="alice",
    )
    assert ren == {"status": "renamed", "old_name": "alpha-tag", "new_name": "beta-tag"}
    with pytest.raises(ValueError):
        apply_tag_mutation(
            index_path=idx,
            annotations_dir=ann_dir,
            device="laptop",
            actor="alice",
            action="rename",
            old_name="beta-tag",
            new_name="existing-tag",
            owner="alice",
        )
    with pytest.raises(FileNotFoundError):
        apply_tag_mutation(
            index_path=idx,
            annotations_dir=ann_dir,
            device="laptop",
            actor="bob",
            action="rename",
            old_name="beta-tag",
            new_name="stolen",
            owner="bob",
        )

    # delete + rebuild persistence
    dele = apply_tag_mutation(
        index_path=idx,
        annotations_dir=ann_dir,
        device="laptop",
        actor="alice",
        action="delete",
        tag_name="existing-tag",
        owner="alice",
    )
    assert dele == {"status": "deleted", "tag_name": "existing-tag"}
    rebuild_index(index_path=idx, vault_dir=env["vault_dir"], annotations_dir=ann_dir, legacy_db=env["legacy_db"])
    det = get_conversation_detail(idx, sids["s01"])
    assert (
        det is not None
        and "beta-tag" in det["conversation"]["tags"]
        and "existing-tag" not in det["conversation"]["tags"]
    )

    # Missing index -> IndexUnavailableError
    with pytest.raises(IndexUnavailableError):
        list_conversations(tmp_path / "missing.db")


def test_embedder_lazy_imports_without_fastembed() -> None:
    """Importing siftd.index and siftd.index.embedder never loads fastembed, onnxruntime, or loguru."""
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, siftd.index, siftd.index.embedder; "
                "assert 'fastembed' not in sys.modules; "
                "assert 'onnxruntime' not in sys.modules; "
                "assert 'loguru' not in sys.modules"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(
    ("raw_toml", "expected_identity", "resolve_err", "auto_note_substr", "semantic_err", "semantic_substr"),
    [
        # Unset / missing file
        (None, None, None, None, EmbedderConfigError, "siftd config embed.backend --value fastembed"),
        # Explicitly disabled
        ('[embed]\nbackend = " OFF "\n', None, None, None, EmbedderConfigError, "off"),
        # Configured fastembed with [embed-local] absent
        (
            '[embed]\nbackend = "fastembed"\n',
            None,
            EmbedderExtraMissingError,
            "embed-local",
            EmbedderExtraMissingError,
            "embed-local",
        ),
        # Unknown backend
        ('[embed]\nbackend = "voyage"\n', None, EmbedderConfigError, "voyage", EmbedderConfigError, "voyage"),
        # Malformed TOML and malformed [embed] shapes
        ("[embed\nbackend = ", None, EmbedderConfigError, "TOML", EmbedderConfigError, "TOML"),
        ('embed = "not-a-table"\n', None, EmbedderConfigError, "table", EmbedderConfigError, "table"),
        ("[embed]\nbackend = false\n", None, EmbedderConfigError, "bool", EmbedderConfigError, "bool"),
        ('[embed]\nbackend = "fastembed"\nmodel = 42\n', None, EmbedderConfigError, "int", EmbedderConfigError, "int"),
        # Directory instead of file -> OSError wrapped without leaking path
        ("DIR", None, EmbedderConfigError, "read", EmbedderConfigError, "read"),
        # Registered stub backend via public EMBEDDER_BACKENDS seam
        ('[embed]\nbackend = "STUB"\nmodel = "mini-v1"\n', "stub:mini-v1", None, None, None, None),
    ],
    ids=[
        "missing",
        "off",
        "fastembed_no_extra",
        "unknown_backend",
        "malformed_toml",
        "non_table_embed",
        "bool_backend",
        "int_model",
        "dir_config_path",
        "registered_stub",
    ],
)
def test_embedder_resolution_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    raw_toml: str | None,
    expected_identity: str | None,
    resolve_err: type[Exception] | None,
    auto_note_substr: str | None,
    semantic_err: type[Exception] | None,
    semantic_substr: str | None,
) -> None:
    """Table-driven matrix over config states x search modes, asserting zero leaked host paths."""
    monkeypatch.setitem(sys.modules, "fastembed", None)
    seen_calls: list[tuple[EmbedderSettings, bool]] = []

    def _stub_factory(settings: EmbedderSettings, allow_download: bool) -> Any:
        seen_calls.append((settings, allow_download))
        return _StubEmbedder(identity=f"stub:{settings.model or 'default'}")

    monkeypatch.setitem(EMBEDDER_BACKENDS, "stub", _stub_factory)

    if raw_toml == "DIR":
        cfg = tmp_path
    else:
        cfg = tmp_path / "config.toml"
        if raw_toml is not None:
            cfg.write_text(raw_toml, encoding="utf-8")

    # fts and unknown modes never fail on config state
    assert resolve_search_embedder("fts", cfg) == (None, None)
    assert resolve_search_embedder("unknown-mode", cfg) == (None, None)

    # resolve_embedder (rebuild path, allow_download=True)
    if resolve_err is not None:
        with pytest.raises(resolve_err) as exc_rb:
            resolve_embedder(cfg, allow_download=True)
        assert str(tmp_path) not in str(exc_rb.value)
    else:
        emb = resolve_embedder(cfg, allow_download=True)
        assert (emb.identity if emb is not None else None) == expected_identity

    # auto mode: returns embedder when ready, else degrades to (None, note) without raising
    auto_emb, auto_note = resolve_search_embedder("auto", cfg)
    assert (auto_emb.identity if auto_emb is not None else None) == expected_identity
    if auto_note_substr is None:
        assert auto_note is None
    else:
        assert auto_note is not None and auto_note_substr in auto_note and str(tmp_path) not in auto_note

    # semantic & hybrid modes: require a working embedder, else raise with actionable path-free message
    for mode in ("semantic", "hybrid"):
        if semantic_err is not None:
            with pytest.raises(semantic_err) as exc_s:
                resolve_search_embedder(mode, cfg)
            msg = str(exc_s.value)
            assert semantic_substr is not None and semantic_substr in msg
            assert str(tmp_path) not in msg
        else:
            emb_s, note_s = resolve_search_embedder(mode, cfg)
            assert emb_s is not None and emb_s.identity == expected_identity and note_s is None

    if expected_identity is not None:
        assert seen_calls[0] == (EmbedderSettings(backend="stub", model="mini-v1"), True)
        assert all(dl is False for _, dl in seen_calls[1:])


def test_fastembedder_contract_and_error_wrapping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify FastEmbedder lazy load, roles, instance caching, thread safety, and EmbedderUnavailable wrapping."""
    # Construction, empty input, and bad role never import fastembed or create cache_dir
    monkeypatch.setitem(sys.modules, "fastembed", None)
    cache_dir = tmp_path / "fe-cache"
    emb = FastEmbedder(cache_dir=cache_dir, allow_download=False)
    assert emb.identity == f"fastembed:{DEFAULT_FASTEMBED_MODEL}"
    empty = emb.embed([], "document")
    assert empty.shape == (0, 0) and empty.dtype == np.float32 and not cache_dir.exists()
    with pytest.raises(ValueError, match="unsupported embed role"):
        emb.embed(["hello"], "passage")  # type: ignore[arg-type]
    with pytest.raises(EmbedderExtraMissingError) as exc_missing:
        emb.embed(["hello"], "query")
    assert "embed-local" in str(exc_missing.value) and str(tmp_path) not in str(exc_missing.value)

    # Fake fastembed module with recording TextEmbedding
    events: list[tuple[str, Any]] = []
    state: dict[str, Any] = {"inits": 0, "init_delay": 0.0, "init_err": None, "infer_mode": "ok"}

    class _FakeTextEmbedding:
        def __init__(self, **kwargs: Any) -> None:
            if state["init_delay"] > 0:
                time.sleep(state["init_delay"])
            if state["init_err"] is not None:
                raise state["init_err"]
            state["inits"] += 1
            events.append(("init", kwargs))

        def passage_embed(self, texts: Sequence[str]) -> Any:
            events.append(("passage", list(texts)))
            return self._emit(texts, offset=1.0)

        def query_embed(self, texts: Sequence[str]) -> Any:
            events.append(("query", list(texts)))
            return self._emit(texts, offset=2.0)

        def _emit(self, texts: Sequence[str], *, offset: float) -> Any:
            mode = state["infer_mode"]
            if mode == "boom":
                raise RuntimeError(f"onnx failure at {tmp_path}/model.onnx")
            if mode == "short":
                return iter([np.array([1.0, 0.0], dtype=np.float32)] * max(0, len(texts) - 1))
            if mode == "ragged":
                return iter([np.array([1.0, 0.0]), np.array([1.0, 0.0, 0.0])])
            if mode == "zero_dim":
                return iter([np.array([], dtype=np.float32) for _ in texts])
            return (np.array([offset + i, 1.0, 0.5, -0.5], dtype=np.float64) for i, _ in enumerate(texts))

    fake_mod = types.ModuleType("fastembed")
    fake_mod.TextEmbedding = _FakeTextEmbedding  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fastembed", fake_mod)

    # allow_download=False does not create cache_dir, passes local_files_only=True, caches on instance
    ro_cache = tmp_path / "ro-cache"
    ro_emb = FastEmbedder("BAAI/bge-small-en-v1.5", cache_dir=ro_cache, allow_download=False)
    q_vecs = ro_emb.embed(["search query"], "query")
    assert q_vecs.shape == (1, 4) and q_vecs.dtype == np.float32 and q_vecs.flags["C_CONTIGUOUS"]
    assert not ro_cache.exists()
    assert events[0] == (
        "init",
        {"model_name": "BAAI/bge-small-en-v1.5", "cache_dir": str(ro_cache), "local_files_only": True},
    )
    assert events[1] == ("query", ["search query"])

    d_vecs = ro_emb.embed(["doc one", "doc two"], "document")
    assert d_vecs.shape == (2, 4) and d_vecs.dtype == np.float32 and d_vecs.flags["C_CONTIGUOUS"]
    assert state["inits"] == 1 and events[-1] == ("passage", ["doc one", "doc two"])

    # Separate instance loads independently (no process-wide cache); allow_download=True creates cache_dir
    dl_cache = tmp_path / "dl-cache"
    dl_emb = FastEmbedder("BAAI/bge-small-en-v1.5", cache_dir=dl_cache, allow_download=True)
    assert dl_emb.embed(["hello"], "document").shape == (1, 4)
    assert dl_cache.is_dir() and state["inits"] == 2
    assert events[-2] == (
        "init",
        {"model_name": "BAAI/bge-small-en-v1.5", "cache_dir": str(dl_cache), "local_files_only": False},
    )

    # Thread-safe single load per instance under concurrency
    conc_emb = FastEmbedder("BAAI/bge-small-en-v1.5", cache_dir=ro_cache, allow_download=False)
    state["inits"] = 0
    state["init_delay"] = 0.03
    barrier = threading.Barrier(6)
    thread_errors: list[BaseException] = []

    def _worker() -> None:
        try:
            barrier.wait(timeout=5)
            assert conc_emb.embed(["concurrent"], "query").shape == (1, 4)
        except BaseException as exc:  # pragma: no cover
            thread_errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not thread_errors and state["inits"] == 1
    state["init_delay"] = 0.0

    # Failed loads raise EmbedderUnavailable without host paths or slashes and are NOT cached
    retry_ro = FastEmbedder("BAAI/bge-small-en-v1.5", cache_dir=ro_cache, allow_download=False)
    retry_dl = FastEmbedder("BAAI/bge-small-en-v1.5", cache_dir=dl_cache, allow_download=True)
    state["init_err"] = RuntimeError(f"missing {tmp_path}/weights.onnx")
    with pytest.raises(EmbedderUnavailable) as exc_ro_fail:
        retry_ro.embed(["q"], "query")
    ro_msg = str(exc_ro_fail.value)
    assert "siftd rebuild" in ro_msg and str(tmp_path) not in ro_msg and "/" not in ro_msg and "\\" not in ro_msg

    with pytest.raises(EmbedderUnavailable) as exc_dl_fail:
        retry_dl.embed(["d"], "document")
    dl_msg = str(exc_dl_fail.value)
    assert str(tmp_path) not in dl_msg and "/" not in dl_msg and "\\" not in dl_msg

    state["init_err"] = None
    assert retry_ro.embed(["recovered"], "query").shape == (1, 4)

    # Inference and malformed-output failures wrap in EmbedderUnavailable with zero leaked paths
    for infer_mode, texts in (("boom", ["a"]), ("short", ["a", "b"]), ("ragged", ["a", "b"]), ("zero_dim", ["a"])):
        state["infer_mode"] = infer_mode
        with pytest.raises(EmbedderUnavailable) as exc_inf:
            ro_emb.embed(texts, "document")
        assert str(tmp_path) not in str(exc_inf.value)
        assert "/" not in str(exc_inf.value) and "\\" not in str(exc_inf.value)
    state["infer_mode"] = "ok"


def test_search_index_semantic_errors_and_atlas_hint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify search_index error paths for missing vectors, unavailable embedder, empty archive, and ATLAS_HINT."""
    env = _build_rich_corpus(tmp_path, monkeypatch, embed=False)
    idx, vec_dir = env["index_path"], env["vec_dir"]

    atlas = get_atlas(idx)
    assert atlas["status"] == "no_index"
    assert atlas["hint"] == "siftd config embed.backend --value fastembed && siftd rebuild"

    # Direct callers without embedder or vectors_dir get actionable ValueErrors
    with pytest.raises(ValueError, match="siftd config embed.backend --value fastembed"):
        search_index(idx, "sqlite", mode="semantic")
    with pytest.raises(ValueError, match="vectors directory"):
        search_index(idx, "sqlite", mode="hybrid", embedder=_StubEmbedder(), vectors_dir=None)

    # Chunks exist, vectors never built: semantic/hybrid raise ValueError mentioning rebuild; auto degrades to FTS
    for mode in ("semantic", "hybrid"):
        with pytest.raises(ValueError, match="siftd rebuild"):
            search_index(idx, "sqlite", mode=mode, vectors_dir=vec_dir, embedder=_StubEmbedder())
    auto_fallback = search_index(idx, "sqlite", mode="auto", vectors_dir=vec_dir, embedder=_StubEmbedder())
    assert auto_fallback["mode"] == "fts" and auto_fallback["result_count"] >= 1

    # Vectors built, embedder fails with EmbedderUnavailable at query time:
    # semantic/hybrid -> IndexUnavailableError (slash-free), auto -> degrades to FTS
    env_emb = _build_rich_corpus(tmp_path / "with_emb", monkeypatch, embed=True)

    class _UnavailableEmbedder:
        identity = env_emb["embedder"].identity

        def embed(self, texts: Sequence[str], role: str = "document") -> np.ndarray:
            del texts, role
            raise EmbedderUnavailable("local weights missing")

    for mode in ("semantic", "hybrid"):
        with pytest.raises(IndexUnavailableError) as exc_unavail:
            search_index(
                env_emb["index_path"],
                "kubernetes",
                mode=mode,
                vectors_dir=env_emb["vec_dir"],
                embedder=_UnavailableEmbedder(),
            )
        msg = str(exc_unavail.value)
        assert "siftd rebuild" in msg and "/" not in msg and "\\" not in msg
    auto_unavail = search_index(
        env_emb["index_path"],
        "kubernetes",
        mode="auto",
        vectors_dir=env_emb["vec_dir"],
        embedder=_UnavailableEmbedder(),
    )
    assert auto_unavail["mode"] == "fts" and auto_unavail["result_count"] >= 1

    # Empty index (0 chunks) with semantic mode returns empty result cleanly instead of raising
    empty_idx = tmp_path / "empty.db"
    rebuild_index(index_path=empty_idx)
    empty_res = search_index(
        empty_idx, "anything", mode="semantic", vectors_dir=tmp_path / "empty_vecs", embedder=_StubEmbedder()
    )
    assert empty_res["result_count"] == 0 and empty_res["results"] == []
