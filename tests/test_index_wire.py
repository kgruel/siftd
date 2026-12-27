"""Wire-contract, builder, atlas/related, search, and tag mutation tests."""

from __future__ import annotations

import contextlib
import email.utils
import gzip
import hashlib
import itertools
import json
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import types
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import harnesslog
import numpy as np
import pytest
from ftsvec import Chunk, EmbedderUnavailable, Unit, VectorStore, doc_vectors
from ftsvec import Index as SearchIndex
from ftsvec.keys import chunk_key
from harnesslog.decoders import HARNESSES, claude_code
from harnesslog.tree import ContentBlock, Conversation, Lineage, Prompt, Response, ToolCall, Usage
from hypothesis import HealthCheck, event, example, given, settings
from hypothesis import strategies as st
from rawcask import Address, Vault
from test_index_oracle import assert_indexes_equal
from verify.helpers import ConceptStubEmbedder, EmbeddingServer, build_rich_v16_db, free_port

from siftd.annotations import AnnotationEvent, append_annotation, append_annotations, read_annotations
from siftd.capture import capture_source, erase_source
from siftd.capture.vault import HostFacts
from siftd.ids import (
    OLD_NAMES,
    canonical_sid,
    folder_ref,
    imported_source,
    project_ref,
    repository_ref,
    session_id,
    session_ref,
    workspace_id,
)
from siftd.index.embedder import (
    DEFAULT_FASTEMBED_MODEL,
    EMBEDDER_BACKENDS,
    EmbedderConfigError,
    EmbedderExtraMissingError,
    EmbedderSettings,
    FastEmbedder,
    Making,
    RemoteEmbedder,
    SearchEmbedder,
    presets,
    resolve_embedder,
    resolve_search_embedder,
    sent_to,
)
from siftd.index.projects import Facts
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
    list_projects,
    list_tags,
    list_workspaces,
    places_of_running,
    resolve_session_id,
    search_index,
)
from siftd.index.reading import LogReader
from siftd.index.rebuild import RebuildResult, rebuild_index
from siftd.index.schema import open_index_rw
from siftd.index.tagmut import apply_tag_mutation, if_said_of, say_project, tag_project
from siftd.index.tags import TagFilter
from siftd.index.update import update_index
from siftd.legacy.reader import LegacySession, LegacyTag, read_legacy_db, read_legacy_watermark
from siftd.legacy.rows import open_old_database
from siftd.paths import account_dirs

ISO_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
FIXTURES = Path(__file__).parent / "fixtures"


class _StubEmbedder:
    """Deterministic unit-norm bag-of-words + hash embedder (satisfies ftsvec.Embedder)."""

    def __init__(self, dim: int = 16, identity: str = "stub-embed-v1") -> None:
        self.dim = dim
        self.identity = identity
        self.embedded_texts: list[str] = []

    def embed(self, texts: list[str], purpose: str = "document") -> np.ndarray:
        if purpose == "document":
            self.embedded_texts.extend(texts)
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
    """Build an index combining vault + legacy sessions, kin, files, tags, and embeddings."""
    vault_dir = tmp_path / "vault"
    vault = Vault(vault_dir, "laptop")
    ann_dir = tmp_path / "annotations"
    vec_dir = tmp_path / "vectors"
    legacy_db = tmp_path / "legacy_siftd.db"
    legacy_db.write_bytes(b"placeholder")
    index_path = tmp_path / "index.db"

    # Vault fixture (real claude_code_minimal.jsonl + an erased blob)
    cc_harness = next(h for h in HARNESSES if h.name == "claude_code")
    cc_src = tmp_path / "test-session-1.jsonl"
    cc_src.write_bytes((FIXTURES / "claude_code_minimal.jsonl").read_bytes())
    host = HostFacts(git_remote="git@github.com:org/alpha.git", branch="feat/vault")
    capture_source(vault, cc_harness, cc_src, host_facts=host, force=True)
    vault.put("opencode/erased.db", b"what it said")
    vault.erase(Address("laptop", "opencode/erased.db"), reason="gone")
    cc_asm = harnesslog.assemble(harnesslog.open_file(cc_harness, cc_src))
    cc_cref = session_ref(
        "claude_code", canonical_sid("claude_code", cc_asm.conversations[0].external_id, path_key=cc_asm.key)
    )
    cc_sid = session_id(cc_cref)

    # Legacy sessions: includes duplicate of vault session (to test vault-wins + legacy alias/tag preservation!),
    # 10 diverse sessions, parent+child+sibling+fork kin, duplicate text, empty session,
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
            "/work/alpha/.claude/worktrees/agent-1",  # a worktree of the first one's folder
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
        # Duplicate of vault session with legacy ULID + tag -> vault body wins, legacy metadata kept!
        LegacySession(
            legacy_id="01LEGACYVAULTDUP0000000000",
            harness="claude_code",
            harness_source="anthropic",
            conversation=cc_asm.conversations[0],
            git_remote="git@github.com:org/alpha.git",
            user_tags=(LegacyTag(name="from-legacy", applied_at="2026-03-01T00:00:00Z"),),
        )
    ]

    sid_map: dict[str, str] = {"vault_cc": cc_sid}
    for idx, (ext, at, en, ws, mod, topic, files, sh, par, lkind, open_t, pre, empty_t) in enumerate(topics, start=1):
        conv = _make_conv(
            ext,
            started_at=at,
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
                owners=("alice",),
                user_tags=(LegacyTag(name=f"topic:group{1 if idx <= 4 else 2}", applied_at=at),),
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

    # ---- how to resume it: from its own folder, by the harness's own id; a sub-agent has no way back in
    def resume(who: str) -> list[str] | None:
        found = get_conversation_detail(idx, sids[who])
        assert found is not None
        said = found["conversation"].get("resume")
        return None if said is None else shlex.split(said)

    assert resume("s01") == ["cd", "/work/alpha", "&&", "claude", "--resume", "s01"]
    assert resume("s02") is None
    odd = "/work/it's a $HOME; folder"
    for path, was in ((odd, "/work/delta"), ("/work/delta", odd)):
        with contextlib.closing(sqlite3.connect(idx)) as conn, conn:
            conn.execute("UPDATE sessions SET workspace_path = ? WHERE workspace_path = ?", (path, was))
        assert (resume("s09") or [])[1:3] == [path, "&&"]

    # ---- resolve_session_id (exact, canonical_ref, legacy ULID, unique prefix, ambiguous prefix)
    assert resolve_session_id(idx, "01LEGACYVAULTDUP0000000000") == sids["vault_cc"]
    assert resolve_session_id(idx, "01LEG010000000000000000000") == sids["s01"]
    assert resolve_session_id(idx, sids["s01"][:10]) == sids["s01"]
    with pytest.raises(AmbiguousPrefixError) as exc_info:
        resolve_session_id(idx, "s_")
    assert exc_info.value.to_dict()["kind"] == "ambiguous_prefix"

    # ---- /api/v1/conversations (filters, visible, omit, fields, FTS5 prefix syntax, economy totals parity)
    all_vis = frozenset({"opening", "harness", "remote", "lineage", "timing", "economy"})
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

    # A conversation opened goes by the title the listing gave it, which takes nothing from how it opens
    with contextlib.closing(sqlite3.connect(idx)) as conn, conn:
        conn.execute("UPDATE sessions SET title = 'A plan', opening = '# A plan ## Why' WHERE id = ?", (sids["s01"],))
    listing = list_conversations(idx, n=0, visible=all_vis)["conversations"]
    row = next(c for c in listing if c["id"] == sids["s01"])
    assert (row["title"], row["opening"]) == ("A plan", "# A plan ## Why")
    for c in listing:
        opened = get_conversation_detail(idx, c["id"])
        assert opened is not None and opened["conversation"]["title"] == c["title"]

    # Whose they are is a server's to say: without accounts the owners siftd.db names are not read
    assert not any("owner" in c for c in listing) and not list_conversations(idx, owner="alice", n=0)["conversations"]

    # Sieve FTS5 prefix syntax `"sqlite"* "fts5"*` + fields=id + omit=token_coverage + tag prefix `topic:` / `shell:`
    id_only = list_conversations(idx, search='"sqlite"* "fts5"*', fields=frozenset({"id"}))["conversations"]
    assert id_only and all(set(r) == {"id"} for r in id_only)
    assert sids["s01"] in {r["id"] for r in id_only}
    no_cov = list_conversations(idx, omit=frozenset({"token_coverage"}), tags=TagFilter(("topic:",)), n=50)[
        "conversations"
    ]
    assert no_cov and all("token_coverage" not in r for r in no_cov)
    shell_filtered = list_conversations(idx, tags=TagFilter(("shell:test",)), n=50)["conversations"]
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
    recorded = {i: get_conversation_files(idx, i) for i in sids.values()}
    unnamed = list_conversations(idx, n=0, fields=frozenset({"id"}), files_recorded=False)["conversations"]
    assert {c["id"] for c in unnamed} == {i for i, f in recorded.items() if f and not f["coverage"]["recorded"]}
    for name in ("src*/db.py", "*/", "/", "."):
        with pytest.raises(ValueError, match="file name"):
            list_conversations(idx, file=name)
    with pytest.raises(ValueError, match="'touched'"):
        list_conversations(idx, fields=frozenset({"id", "touched"}))

    # ---- /api/v1/stats, /api/v1/tags?visible=activity, /api/v1/workspaces/{id}
    st = get_stats(idx)
    assert st["counts"]["conversations"] == 11 and st["token_coverage"]["responses"] > 0
    tags_act = list_tags(idx, visible=frozenset({"activity"}))["tags"]
    assert any(t["name"] == "shell:test" and t["auto"] is True and t["tool_call_count"] >= 1 for t in tags_act)
    assert any(
        t["name"] == "topic:group1" and isinstance(t["activity"], list) and len(t["activity"]) == 12 for t in tags_act
    )

    ws_list = list_workspaces(idx)["workspaces"]
    alpha_id = workspace_id("/work/alpha")
    assert {alpha_id, workspace_id("/work/delta")} <= {w["id"] for w in ws_list}
    ws_detail = get_workspace_detail(idx, alpha_id)
    assert ws_detail is not None and ws_detail["recent"]
    assert (ws_detail["projects"], ws_detail["sessions"]) == (["alpha"], 3)  # the fourth ran in its worktree
    assert get_workspace_detail(idx, "w_nosuchworkspace") is None


def test_wire_atlas_related_incremental_place_and_search(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify check-wire.ts atlas/related invariants, incremental place(), and search modes."""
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
    assert max(mx, my) == 1.0  # a new survey fills the box one way or the other; platmap does not say which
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
    # The dial: the same conversations and places at other pulls, in the same order; where they are only for who asks
    turned = get_atlas(idx, dial=True)
    dial = turned["dial"]
    said = [{name: stop[name] for name in ("pull", "neighbours_kept")} for stop in dial["stops"]]
    assert atlas == {**turned, "dial": {"at": 2.2, "stops": said}} and [s["pull"] for s in said] == [0.4, 1.0, 8.0]
    for stop in dial["stops"]:
        assert set(stop) == {"pull", "neighbours_kept", "x", "y", "centres"} and 0 <= stop["neighbours_kept"] <= 1
        assert len(stop["x"]) == len(stop["y"]) == n and len(stop["centres"]) == len(C)
        assert max(abs(v) for v in [*stop["x"], *stop["y"]]) == 1.0 and (stop["x"], stop["y"]) != (P["x"], P["y"])
        spots = list(zip(P["cluster"], stop["x"], stop["y"], strict=True))
        assert all((c["id"], *centre) in spots for c, centre in zip(C, stop["centres"], strict=True))
    # Clusters: centre on real member, exemplars 1..3 in ids
    atlas_set = set(P["ids"])
    where = {r["id"]: (r["project"], r["workspace"]) for r in list_conversations(idx, n=0)["conversations"]}
    for c in C:
        assert c["size"] == sum(1 for cl in P["cluster"] if cl == c["id"])
        assert any(
            P["cluster"][i] == c["id"] and P["x"][i] == c["centre"][0] and P["y"][i] == c["centre"][1] for i in range(n)
        )
        assert 1 <= len(c["exemplars"]) <= 3 and all(ex in atlas_set for ex in c["exemplars"])
        assert 0 < c["workspace"]["share"] <= 1 and 0 < c["harness"]["share"] <= 1
        # A place is in the project most of it is of, whichever of its folders each conversation ran in.
        mine = [where[i] for i, cl in zip(P["ids"], P["cluster"], strict=True) if cl == c["id"]]
        most = Counter(project for project, _ in mine)
        assert most[c["workspace"]["name"]] == max(most.values())
        assert c["workspace"]["share"] == round(max(most.values()) / len(mine), 2)
        assert (c["workspace"]["name"], c["workspace"]["path"]) in mine
    assert sum(path.endswith("agent-1") for _, path in where.values()) == 1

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
    dial2 = get_atlas(idx, dial=True)["dial"]
    assert [len(stop["x"]) for stop in dial2["stops"]] == [11, 11, 11]

    # ---- A dial is of one survey, or there is none: that is no reason to survey again, only the next one brings it
    def without_a_dial(statement: str) -> dict[str, Any]:
        with contextlib.closing(sqlite3.connect(idx)) as conn, conn:
            assert conn.execute(statement).rowcount == 1
        assert get_atlas(idx, dial=True) == {**atlas2, "dial": None}
        with monkeypatch.context() as m:
            m.delattr("platmap.surveys")
            rebuild_index(
                index_path=idx,
                vault_dir=env["vault_dir"],
                annotations_dir=env["ann_dir"],
                legacy_db=env["legacy_db"],
                vectors_dir=env["vec_dir"],
                embedder=env["embedder"],
            )
        return get_atlas(idx, dial=True)

    before = idx.read_bytes()
    for spoiled in (
        "UPDATE atlas_cache SET meta_json = json_set(meta_json, '$.of', 'another') WHERE key = 'stop:1'",
        "DELETE FROM atlas_cache WHERE key = 'stop:8'",
    ):
        assert without_a_dial(spoiled) == {**atlas2, "dial": None}
        idx.write_bytes(before)

    # ---- /api/v1/search (fts, auto, hybrid, semantic, chunks, >>>marks<<<)
    s_fts = search_index(idx, "kubernetes", mode="fts", log=False)
    assert s_fts["mode"] == "fts" and s_fts["result_count"] >= 1
    assert ">>>" in s_fts["results"][0]["best_excerpt"] and "<<<" in s_fts["results"][0]["best_excerpt"]

    s_hyb = search_index(
        idx, "kubernetes pods", mode="hybrid", view="chunks", vectors_dir=env["vec_dir"], embedder=env["embedder"]
    )
    assert s_hyb["mode"] == "hybrid" and s_hyb["view"] == "chunks" and s_hyb["result_count"] >= 1
    assert s_hyb["results"][0]["conversation_id"] == sids["s04"] and s_hyb["results"][0]["turn_index"] in (0, 1)

    s_none = search_index(idx, "kubernetes", mode="fts", harness="codex_cli")
    assert s_none["result_count"] == 0 and s_none["empty_reason"] == "no matches"
    assert search_index(idx, "   ", mode="fts")["empty_reason"] == "empty query"

    with pytest.raises(ValueError):
        search_index(idx, "foo", mode="hybrid")  # missing embeddings
    with pytest.raises(ValueError):
        search_index(idx, "foo", mode="bogus")
    with pytest.raises(ValueError):
        search_index(idx, "foo", view="bogus")

    # Inside one conversation: a word only a tool call or the thinking holds, with its turn counted from the preamble's.
    def moments(q: str) -> tuple[list[tuple[int, str]], list[str]]:
        found = search_index(idx, q, view="hits", ids=[sids["s01"]])
        return [(m["turn_index"], m["kind"]) for m in found["results"]], found["words"]

    detail = get_conversation_detail(idx, sids["s01"], include_thinking=True, include_tool_content=True)
    assert detail is not None
    turns = detail["conversation"]["turns"]
    called = [i for i, t in enumerate(turns) if "pytest tests/" in json.dumps(t)]
    assert called and called[0] > 0, "the call is after the preamble"
    assert moments("pytest") == ([(i, "tool_call") for i in called], ["pytest"])
    assert "thinking" in {kind for _, kind in moments('"think"*')[0]}
    passage = search_index(idx, "pytest", view="passages", ids=[sids["s01"]])
    assert passage["results"] == [], "a row's passage is a prompt or a reply"
    for view, named in (("hits", None), ("hits", list(sids.values())), ("conversations", [sids["s01"]])):
        with pytest.raises(ValueError, match="ids"):
            search_index(idx, "foo", view=view, ids=named)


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

    # rename + duplicate rejection
    apply_tag_mutation(
        index_path=idx,
        annotations_dir=ann_dir,
        device="laptop",
        actor="alice",
        action="apply",
        entity_id=sids["s01"],
        tags=["alpha-tag", "existing-tag"],
    )
    ren = apply_tag_mutation(
        index_path=idx,
        annotations_dir=ann_dir,
        device="laptop",
        actor="alice",
        action="rename",
        old_name="alpha-tag",
        new_name="beta-tag",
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
        )

    # delete + rebuild persistence
    dele = apply_tag_mutation(
        index_path=idx,
        annotations_dir=ann_dir,
        device="laptop",
        actor="alice",
        action="delete",
        tag_name="existing-tag",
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
    ("raw_toml", "expected_identity", "resolve_err", "snippet"),
    [
        pytest.param(None, None, None, "siftd config set embed.backend fastembed", id="missing"),
        pytest.param('[embed]\nbackend = " OFF "\n', None, None, "off", id="off"),
        pytest.param('[embed]\nbackend = "fastembed"\n', None, EmbedderExtraMissingError, "embed-local", id="no_extra"),
        pytest.param('[embed]\nbackend = "voyage"\n', None, EmbedderConfigError, "voyage", id="unknown_backend"),
        pytest.param("[embed\nbackend = ", None, EmbedderConfigError, "TOML", id="malformed_toml"),
        pytest.param('embed = "not-a-table"\n', None, EmbedderConfigError, "table", id="non_table_embed"),
        pytest.param("[embed]\nbackend = false\n", None, EmbedderConfigError, "bool", id="bool_backend"),
        pytest.param('[embed]\nbackend = "fastembed"\nmodel = 42\n', None, EmbedderConfigError, "int", id="int_model"),
        pytest.param("DIR", None, EmbedderConfigError, "read", id="dir_config_path"),
        pytest.param(
            '[embed]\nbackend = "STUB"\nmodel = "mini-v1"\n', "stub:mini-v1", None, None, id="registered_stub"
        ),
    ],
)
def test_embedder_resolution_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    raw_toml: str | None,
    expected_identity: str | None,
    resolve_err: type[Exception] | None,
    snippet: str | None,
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

    # fts and unknown modes never resolve or fail on config state
    holder = SearchEmbedder(cfg)
    assert holder.for_mode("fts") == (None, None)
    assert holder.for_mode("unknown-mode") == (None, None)
    assert not seen_calls

    # resolve_embedder (rebuild path, allow_download=True)
    if resolve_err is not None:
        with pytest.raises(resolve_err) as exc_rb:
            resolve_embedder(cfg, allow_download=True)
        assert str(tmp_path) not in str(exc_rb.value)
    else:
        emb = resolve_embedder(cfg, allow_download=True)
        assert (emb.identity if emb is not None else None) == expected_identity

    # auto mode: returns embedder when ready, else degrades to (None, note) without raising
    auto_emb, auto_note = holder.for_mode("auto")
    assert (auto_emb.identity if auto_emb is not None else None) == expected_identity
    if resolve_err is None:
        assert auto_note is None
    else:
        assert auto_note is not None and snippet is not None and snippet in auto_note and str(tmp_path) not in auto_note

    # semantic & hybrid modes on the same SearchEmbedder reuse the memoized resolution/error
    semantic_err = resolve_err or (EmbedderConfigError if expected_identity is None else None)
    for mode in ("semantic", "hybrid"):
        if semantic_err is not None:
            with pytest.raises(semantic_err) as exc_s:
                holder.for_mode(mode)
            msg = str(exc_s.value)
            assert snippet is not None and snippet in msg and str(tmp_path) not in msg
        else:
            emb_s, note_s = holder.for_mode(mode)
            assert emb_s is not None and emb_s.identity == expected_identity and note_s is None

    if expected_identity is not None:
        assert seen_calls == [
            (EmbedderSettings(backend="stub", model="mini-v1"), True),
            (EmbedderSettings(backend="stub", model="mini-v1"), False),
        ]
        wrapped, wrapped_note = resolve_search_embedder("auto", cfg)
        assert wrapped is not None and wrapped.identity == expected_identity and wrapped_note is None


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
    state: dict[str, Any] = {"inits": 0, "init_delay": 0.0, "init_err": None, "infer_err": None}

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
            if state["infer_err"] is not None:
                raise state["infer_err"]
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

    # Files that are there already are used, fetch nothing, and are the same model's; a folder that is none is said
    (files := tmp_path / "files").mkdir()
    own = FastEmbedder(cache_dir=tmp_path / "unused", model_path=files, allow_download=True)
    assert own.embed(["hello"], "document").shape == (1, 4) and not (tmp_path / "unused").exists()
    assert events[-2][1]["specific_model_path"] == str(files) and own.identity == emb.identity
    with pytest.raises(EmbedderConfigError, match="embed.model_path is no folder") as exc_none:
        FastEmbedder(cache_dir=ro_cache, model_path=tmp_path / "none").embed(["hello"], "document")
    assert str(tmp_path) not in str(exc_none.value)

    # Thread-safe single load per instance under concurrency
    conc_emb = FastEmbedder("BAAI/bge-small-en-v1.5", cache_dir=ro_cache, allow_download=False)
    state["inits"], state["init_delay"] = 0, 0.03
    barrier = threading.Barrier(6)
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [
            pool.submit(lambda: (barrier.wait(timeout=5), conc_emb.embed(["concurrent"], "query"))) for _ in range(6)
        ]
        assert all(f.result()[1].shape == (1, 4) for f in futs)
    assert state["inits"] == 1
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

    # Inference bugs propagate directly rather than silently degrading as EmbedderUnavailable
    state["infer_err"] = RuntimeError("onnx runtime bug")
    with pytest.raises(RuntimeError, match="onnx runtime bug"):
        ro_emb.embed(["a"], "document")
    state["infer_err"] = None


def test_search_index_semantic_errors_and_atlas_hint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify search_index error paths for missing vectors, unavailable embedder, empty archive, and ATLAS_HINT."""
    env = _build_rich_corpus(tmp_path, monkeypatch, embed=False)
    idx, vec_dir = env["index_path"], env["vec_dir"]

    atlas = get_atlas(idx)
    assert atlas["status"] == "no_index"
    assert "embed.backend to fastembed, ollama or a provider" in atlas["hint"] and "siftd rebuild" in atlas["hint"]

    # Direct callers without embedder or vectors_dir get actionable ValueErrors
    with pytest.raises(ValueError, match="siftd config set embed.backend fastembed"):
        search_index(idx, "sqlite", mode="semantic")
    with pytest.raises(ValueError, match="vectors directory"):
        search_index(idx, "sqlite", mode="hybrid", embedder=_StubEmbedder(), vectors_dir=None)

    # Chunks exist, vectors never built: semantic/hybrid raise ValueError saying what makes them; auto degrades to FTS
    for mode in ("semantic", "hybrid"):
        with pytest.raises(ValueError, match="siftd ingest --embed"):
            search_index(idx, "sqlite", mode=mode, vectors_dir=vec_dir, embedder=_StubEmbedder())
    auto_fallback = search_index(idx, "sqlite", mode="auto", vectors_dir=vec_dir, embedder=_StubEmbedder())
    assert auto_fallback["mode"] == "fts" and auto_fallback["result_count"] >= 1
    assert "siftd ingest --embed" in auto_fallback["by_words_as"]

    # Vectors built, embedder fails with EmbedderUnavailable at query time:
    # semantic/hybrid -> IndexUnavailableError (slash-free), auto -> degrades to FTS
    env_emb = _build_rich_corpus(tmp_path / "with_emb", monkeypatch, embed=True)
    failing_emb = ConceptStubEmbedder(env_emb["embedder"].identity, fail=True)
    for mode in ("semantic", "hybrid"):
        with pytest.raises(IndexUnavailableError) as exc_unavail:
            search_index(
                env_emb["index_path"],
                "kubernetes",
                mode=mode,
                vectors_dir=env_emb["vec_dir"],
                embedder=failing_emb,
            )
        msg = str(exc_unavail.value)
        assert "local weights missing" in msg and "/" not in msg and "\\" not in msg
    auto_unavail = search_index(
        env_emb["index_path"], "kubernetes", mode="auto", vectors_dir=env_emb["vec_dir"], embedder=failing_emb
    )
    assert auto_unavail["mode"] == "fts" and auto_unavail["result_count"] >= 1
    assert auto_unavail["by_words_as"] == "local weights missing"

    # Empty index (0 chunks) with semantic mode returns empty result cleanly instead of raising
    empty_idx = tmp_path / "empty.db"
    rebuild_index(index_path=empty_idx)
    empty_res = search_index(
        empty_idx, "anything", mode="semantic", vectors_dir=tmp_path / "empty_vecs", embedder=_StubEmbedder()
    )
    assert empty_res["result_count"] == 0 and empty_res["results"] == []


def _write_vault_cc_log(path: Path, sid: str, *, workspace: str, topic: str, ts: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    records = [
        {
            "type": "user",
            "sessionId": sid,
            "cwd": workspace,
            "timestamp": ts,
            "uuid": f"{sid}-u0",
            "message": {"role": "user", "content": [{"type": "text", "text": f"Investigate {topic} in {workspace}"}]},
        },
        {
            "type": "assistant",
            "sessionId": sid,
            "cwd": workspace,
            "timestamp": ts,
            "uuid": f"{sid}-a0",
            "message": {
                "id": f"{sid}-m0",
                "role": "assistant",
                "model": "claude-sonnet-4-5-20250929",
                "content": [{"type": "text", "text": f"Completed analysis of {topic} successfully."}],
                "usage": {"input_tokens": 300, "output_tokens": 90},
            },
        },
    ]
    path.write_bytes(b"".join(json.dumps(r).encode("utf-8") + b"\n" for r in records))
    return path


def test_a_place_on_the_atlas_is_named_after_the_project_there_as_it_is_now(tmp_path: Path) -> None:
    """After none where no conversation has one. Once somebody says which they are in, the next ingest draws it anew,
    though no log has changed."""
    vault = Vault(tmp_path / "vault", "laptop")
    for k, topic in enumerate(("sqlite fts5 search", "sqlite btree vacuum", "kubernetes pod", "kubernetes probe") * 2):
        path = tmp_path / "logs" / f"loose-{k}.jsonl"
        log = _write_vault_cc_log(path, f"loose-{k}", workspace="/tmp", topic=topic, ts=f"2026-04-0{k + 1}T10:00:00Z")
        capture_source(vault, claude_code.HARNESS, log, force=True)
    stores: dict[str, Any] = {"index_path": tmp_path / "index.db", "vault_dir": tmp_path / "vault"}
    stores["annotations_dir"] = tmp_path / "annotations"

    def places(ingest: Callable[..., object]) -> list[dict[str, Any]]:
        ingest(**stores, device="laptop", vectors_dir=tmp_path / "vectors", embedder=_StubEmbedder(), build_atlas=True)
        return get_atlas(tmp_path / "index.db")["clusters"]

    before = places(rebuild_index)
    assert before and all(place["workspace"] is None and place["name"] for place in before)
    said_in = {"index_path": stores["index_path"], "annotations_dir": stores["annotations_dir"], "device": "laptop"}
    say_project(**said_in, actor="me", project="loose", places=[folder_ref("/tmp")])
    assert {place["workspace"]["name"] for place in places(update_index)} == {"loose"}


def test_incremental_embedder_atlas_and_pre_embed_skip(tmp_path: Path) -> None:
    """Verify incremental ``update_index`` with stub embedder + ``platmap.place()`` and pre-embedding skip on
    losing mirrors and already-cached chunks."""
    vault_dir = tmp_path / "vault"
    ann_dir = tmp_path / "annotations"
    vec_dir = tmp_path / "vectors"
    logs_dir = tmp_path / "logs"
    idx = tmp_path / "index.db"
    vault = Vault(vault_dir, "laptop")
    embedder = _StubEmbedder()

    # 1. Seed 8 real vault sessions and build with atlas.
    specs = [
        (
            "edge-a",
            "/work/shared",
            "sqlite fts5 fulltext indexing search query btree",
            "2026-04-01T10:00:00Z",
            "git@example:org/first.git",
        ),
        (
            "edge-b",
            "/work/shared",
            "sqlite fts5 vacuum checkpoint journal schema",
            "2026-04-02T10:00:00Z",
            "git@example:org/second.git",
        ),
        (
            "edge-c",
            "/work/beta",
            "sqlite fts5 planner pragma transaction table",
            "2026-04-03T10:00:00Z",
            "git@example:org/beta.git",
        ),
        (
            "edge-d",
            "/work/beta",
            "sqlite fts5 query index trigger cursor",
            "2026-04-04T10:00:00Z",
            "git@example:org/beta.git",
        ),
        (
            "edge-e",
            "/work/gamma",
            "kubernetes helm deployment ingress cluster pods",
            "2026-04-05T10:00:00Z",
            "git@example:org/gamma.git",
        ),
        (
            "edge-f",
            "/work/gamma",
            "kubernetes container rollout service namespace",
            "2026-04-06T10:00:00Z",
            "git@example:org/gamma.git",
        ),
        (
            "edge-g",
            "/work/gamma",
            "kubernetes statefulset configmap secret probe",
            "2026-04-07T10:00:00Z",
            "git@example:org/gamma.git",
        ),
        (
            "edge-h",
            "/work/delta",
            "kubernetes daemonset replicaset autoscaler node",
            "2026-04-08T10:00:00Z",
            "git@example:org/delta.git",
        ),
    ]
    for raw_sid, ws, topic, ts, remote in specs:
        log = _write_vault_cc_log(logs_dir / f"{raw_sid}.jsonl", raw_sid, workspace=ws, topic=topic, ts=ts)
        capture_source(vault, claude_code.HARNESS, log, host_facts=HostFacts(git_remote=remote), force=True)

    res0 = rebuild_index(
        index_path=idx,
        vault_dir=vault_dir,
        annotations_dir=ann_dir,
        vectors_dir=vec_dir,
        embedder=embedder,
        build_atlas=True,
    )
    assert res0.sessions_indexed == 8 and res0.atlas_status == "ready"
    atlas0 = get_atlas(idx)
    assert atlas0["status"] == "ready" and atlas0["layout"]["placed_later"] == 0

    # 2. Incremental update with 1 new vault session + stub embedder + platmap.place().
    new_log = _write_vault_cc_log(
        logs_dir / "edge-i.jsonl",
        "edge-i",
        workspace="/work/beta",
        topic="sqlite query planner optimization",
        ts="2026-04-09T10:00:00Z",
    )
    capture_source(
        vault, claude_code.HARNESS, new_log, host_facts=HostFacts(git_remote="git@example:org/beta.git"), force=True
    )
    embedder.embedded_texts.clear()
    res_inc = update_index(
        index_path=idx,
        vault_dir=vault_dir,
        annotations_dir=ann_dir,
        vectors_dir=vec_dir,
        embedder=embedder,
        build_atlas=True,
    )
    assert res_inc.sessions_indexed == 9 and res_inc.atlas_status == "ready"
    assert res_inc.chunks_with_vectors > res0.chunks_with_vectors
    assert res_inc.vectors_embedded == len(embedder.embedded_texts) > 0
    atlas1 = get_atlas(idx)
    assert atlas1["layout"]["survey"] == atlas0["layout"]["survey"] and atlas1["layout"]["placed_later"] == 1
    new_sid = session_id(session_ref("claude_code", "edge-i"))
    hyb = search_index(idx, "planner optimization", mode="hybrid", vectors_dir=vec_dir, embedder=embedder)
    assert new_sid in {r["conversation_id"] for r in hyb["results"]}

    # 3. Pre-embedding skips losing mirror copies AND already-cached chunks on winning updates.
    mirror_vault = Vault(vault_dir, "aaa")
    capture_source(
        mirror_vault,
        claude_code.HARNESS,
        new_log,
        host_facts=HostFacts(git_remote="git@example:org/beta.git"),
        force=True,
    )
    embedder.embedded_texts.clear()
    res_mirror = update_index(
        index_path=idx,
        vault_dir=vault_dir,
        annotations_dir=ann_dir,
        vectors_dir=vec_dir,
        embedder=embedder,
        build_atlas=True,
    )
    assert res_mirror.sessions_indexed == 9
    assert res_mirror.chunks_with_vectors == res_inc.chunks_with_vectors
    assert res_mirror.vectors_embedded == 0
    assert embedder.embedded_texts == []

    capture_source(
        vault,
        claude_code.HARNESS,
        new_log,
        host_facts=HostFacts(git_remote="git@example:org/beta.git", branch="feat/cached-chunks"),
        force=True,
    )
    embedder.embedded_texts.clear()
    res_meta = update_index(
        index_path=idx,
        vault_dir=vault_dir,
        annotations_dir=ann_dir,
        vectors_dir=vec_dir,
        embedder=embedder,
        build_atlas=True,
    )
    assert res_meta.sessions_indexed == 9
    assert res_meta.chunks_with_vectors == res_inc.chunks_with_vectors
    assert embedder.embedded_texts == []
    rows_meta = {r["id"]: r for r in list_conversations(idx, n=0, visible=frozenset({"timing"}))["conversations"]}
    assert rows_meta[new_sid]["branch"] == "feat/cached-chunks"


def test_legacy_watermark_ignores_unread_wal_and_tracks_hashed_tables_and_event_appends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Legacy watermark ignores unread WAL writes/checkpoints/close and detects hashed-table edits and event appends."""
    legacy_wal = tmp_path / "legacy_wal.db"
    wal_idx = tmp_path / "wal_index.db"

    def _open_rw() -> sqlite3.Connection:
        c = sqlite3.connect(str(legacy_wal))
        c.execute("PRAGMA journal_mode = WAL")
        c.execute("PRAGMA wal_autocheckpoint = 0")
        return c

    def _say(event: str) -> None:
        wal_conn.execute(
            "INSERT INTO event_content (id, event_id, block_index, block_type, content) VALUES (?, ?, 0, 'text', ?)",
            (f"c-{event}", event, json.dumps({"text": "Hold the lock"})),
        )

    wal_conn = _open_rw()
    try:
        wal_conn.executescript((FIXTURES / "schemas" / "v16.sql").read_text(encoding="utf-8"))
        wal_conn.execute("INSERT INTO harnesses (id, name, source) VALUES ('h1', 'claude_code', 'anthropic')")
        wal_conn.execute(
            "INSERT INTO conversations (id, external_id, harness_id, started_at, ended_at) "
            "VALUES ('01WAL010000000000000000000', 'claude_code::wal-1', 'h1', "
            "'2026-04-01T10:00:00Z', '2026-04-01T10:01:00Z')"
        )
        wal_conn.execute(
            "INSERT INTO events (id, kind, conversation_id, external_id, timestamp, sequence) "
            "VALUES ('01WEV01', 'prompt', '01WAL010000000000000000000', 'p1', '2026-04-01T10:00:00Z', 0)"
        )
        _say("01WEV01")
        wal_conn.commit()

        res0 = rebuild_index(index_path=wal_idx, legacy_db=legacy_wal, build_atlas=False)
        assert res0.sessions_indexed == 1
        wm0 = read_legacy_watermark(legacy_wal)
        assert wm0 is not None and wm0.status == "ok"

        res_noop = update_index(index_path=wal_idx, legacy_db=legacy_wal, build_atlas=False)
        assert res_noop.sessions_indexed == 1
        assert read_legacy_watermark(legacy_wal) == wm0

        # Unread-table writes (search_events, active_sessions) + PASSIVE/TRUNCATE checkpoints leave watermark identical.
        wal_conn.execute(
            "INSERT INTO search_events (id, query, issued_at, issuer, owner, fp_strategy, fp_mode, executed_mode, "
            "result_ids, result_count) VALUES ('se1', 'sqlite', '2026-04-01T11:00:00Z', 'cli', '', 'v1', 'fts', "
            "'fts', '[]', 0)"
        )
        wal_conn.execute(
            "INSERT INTO active_sessions (harness_session_id, adapter_name, workspace_path, started_at, last_seen_at) "
            "VALUES ('act-1', 'claude_code', '/work/live', '2026-04-01T11:00:00Z', '2026-04-01T11:01:00Z')"
        )
        wal_conn.commit()
        assert read_legacy_watermark(legacy_wal) == wm0
        assert update_index(index_path=wal_idx, legacy_db=legacy_wal, build_atlas=False).sessions_indexed == 1

        wal_conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        assert read_legacy_watermark(legacy_wal) == wm0
        assert update_index(index_path=wal_idx, legacy_db=legacy_wal, build_atlas=False).sessions_indexed == 1

        wal_conn.execute(
            "UPDATE active_sessions SET last_seen_at = '2026-04-01T11:05:00Z' WHERE harness_session_id = 'act-1'"
        )
        wal_conn.commit()
        wal_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        assert read_legacy_watermark(legacy_wal) == wm0
        assert update_index(index_path=wal_idx, legacy_db=legacy_wal, build_atlas=False).sessions_indexed == 1

        # Closing the owning connection removes -wal/-shm sidecars; watermark still stays identical.
        wal_conn.close()
        assert not Path(f"{legacy_wal}-wal").exists()
        assert not Path(f"{legacy_wal}-shm").exists()
        assert read_legacy_watermark(legacy_wal) == wm0
        assert update_index(index_path=wal_idx, legacy_db=legacy_wal, build_atlas=False).sessions_indexed == 1
        assert len(list_conversations(wal_idx, n=20)["conversations"]) == 1

        # Re-open RW connection and mutate consumed tables: each mutation changes the watermark and updates index.
        wal_conn = _open_rw()

        # 1. New conversation + event
        wal_conn.execute(
            "INSERT INTO conversations (id, external_id, harness_id, started_at, ended_at) "
            "VALUES ('01WAL020000000000000000000', 'claude_code::wal-2', 'h1', "
            "'2026-04-02T10:00:00Z', '2026-04-02T10:01:00Z')"
        )
        wal_conn.execute(
            "INSERT INTO events (id, kind, conversation_id, external_id, timestamp, sequence) "
            "VALUES ('01WEV02', 'prompt', '01WAL020000000000000000000', 'p2', '2026-04-02T10:00:00Z', 0)"
        )
        _say("01WEV02")
        wal_conn.commit()
        wm1 = read_legacy_watermark(legacy_wal)
        assert wm1 is not None and wm1 != wm0
        assert update_index(index_path=wal_idx, legacy_db=legacy_wal, build_atlas=False).sessions_indexed == 2
        assert resolve_session_id(wal_idx, "01WAL020000000000000000000") is not None
        assert len(list_conversations(wal_idx, n=20)["conversations"]) == 2

        # 2. Tag + conversation tag assignment
        wal_conn.execute("INSERT INTO tags (id, name, created_at) VALUES ('t_wal', 'wal-tag', '2026-04-02T10:05:00Z')")
        wal_conn.execute(
            "INSERT INTO tag_assignments (id, target_kind, target_id, tag_id, applied_at) "
            "VALUES ('ta_wal', 'conversation', '01WAL020000000000000000000', 't_wal', '2026-04-02T10:05:00Z')"
        )
        wal_conn.commit()
        wm2 = read_legacy_watermark(legacy_wal)
        assert wm2 is not None and wm2 != wm1
        update_index(index_path=wal_idx, legacy_db=legacy_wal, build_atlas=False)
        assert "wal-tag" in {t["name"] for t in list_tags(wal_idx)["tags"]}

        # 3. Conversation owner
        wal_conn.execute(
            "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) "
            "VALUES ('01WAL020000000000000000000', 'bob', '2026-04-02T10:06:00Z')"
        )
        wal_conn.commit()
        wm3 = read_legacy_watermark(legacy_wal)
        assert wm3 is not None and wm3 != wm2
        (accounts := tmp_path / "accounts").mkdir()
        update_index(index_path=wal_idx, legacy_db=legacy_wal, accounts_dir=accounts, build_atlas=False)
        moved = resolve_session_id(wal_idx, "01WAL020000000000000000000")
        whose = {row["id"]: row.get("owner") for row in list_conversations(wal_idx, n=0)["conversations"]}
        assert moved is not None and whose[moved] == "bob"

        # 4. Mid-read movement during rebuild_index: a commit landing while read_legacy_db streams causes
        #    wm_after != wm_before (omitting inc_state), so the next update_index picks up the new row.
        real_read_legacy = read_legacy_db
        mutated_mid_read = False

        def _mutating_read_legacy(path: Path):
            nonlocal mutated_mid_read
            for item in real_read_legacy(path):
                yield item
                if not mutated_mid_read:
                    mutated_mid_read = True
                    wal_conn.execute(
                        "INSERT INTO conversations (id, external_id, harness_id, started_at, ended_at) "
                        "VALUES ('01WAL030000000000000000000', 'claude_code::wal-3', 'h1', "
                        "'2026-04-03T10:00:00Z', '2026-04-03T10:01:00Z')"
                    )
                    wal_conn.execute(
                        "INSERT INTO events (id, kind, conversation_id, external_id, timestamp, sequence) "
                        "VALUES ('01WEV03', 'prompt', '01WAL030000000000000000000', 'p3', '2026-04-03T10:00:00Z', 0)"
                    )
                    _say("01WEV03")
                    wal_conn.commit()

        with monkeypatch.context() as mp:
            mp.setattr("siftd.legacy.reader.read_legacy_db", _mutating_read_legacy)
            res_mid = rebuild_index(index_path=wal_idx, legacy_db=legacy_wal, build_atlas=False)
        assert mutated_mid_read and res_mid.sessions_indexed == 2
        assert resolve_session_id(wal_idx, "01WAL030000000000000000000") is None

        res_after = update_index(index_path=wal_idx, legacy_db=legacy_wal, build_atlas=False)
        assert res_after.sessions_indexed == 3
        assert resolve_session_id(wal_idx, "01WAL030000000000000000000") is not None
    finally:
        wal_conn.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "legacy watermark tracks rowid spans on event tables, "
        "so in-place UPDATEs to event_content keep update_index incremental"
    ),
)
def test_legacy_watermark_detects_in_place_event_content_update(tmp_path: Path) -> None:
    """Pin the narrowed watermark boundary: in-place ``UPDATE event_content`` is not yet detected."""
    legacy_wal = tmp_path / "legacy_update_gap.db"
    live_idx = tmp_path / "live.db"
    oracle_idx = tmp_path / "oracle.db"

    conn1 = sqlite3.connect(str(legacy_wal))
    try:
        conn1.execute("PRAGMA journal_mode = WAL")
        conn1.execute("PRAGMA wal_autocheckpoint = 0")
        conn1.executescript((FIXTURES / "schemas" / "v16.sql").read_text(encoding="utf-8"))
        conn1.execute("INSERT INTO harnesses (id, name, source) VALUES ('h1', 'claude_code', 'anthropic')")
        conn1.execute(
            "INSERT INTO conversations (id, external_id, harness_id, started_at, ended_at) "
            "VALUES ('01UPD010000000000000000000', 'claude_code::upd-1', 'h1', "
            "'2026-04-01T10:00:00Z', '2026-04-01T10:01:00Z')"
        )
        conn1.execute(
            "INSERT INTO events (id, kind, conversation_id, external_id, timestamp, sequence) "
            "VALUES ('01UEV01', 'prompt', '01UPD010000000000000000000', 'p1', '2026-04-01T10:00:00Z', 0)"
        )
        conn1.execute(
            "INSERT INTO event_content (id, event_id, block_index, block_type, content) "
            "VALUES ('01UEC01', '01UEV01', 0, 'text', ?)",
            (json.dumps({"text": "original text"}),),
        )
        conn1.commit()
    finally:
        conn1.close()

    rebuild_index(index_path=live_idx, legacy_db=legacy_wal, build_atlas=False)

    conn2 = sqlite3.connect(str(legacy_wal))
    try:
        conn2.execute(
            "UPDATE event_content SET content = ? WHERE id = '01UEC01'", (json.dumps({"text": "edited text"}),)
        )
        conn2.commit()
    finally:
        conn2.close()

    update_index(index_path=live_idx, legacy_db=legacy_wal, build_atlas=False)
    rebuild_index(index_path=oracle_idx, legacy_db=legacy_wal, build_atlas=False)

    sid = session_id(session_ref("claude_code", "upd-1"))
    assert get_conversation_detail(live_idx, sid) == get_conversation_detail(oracle_idx, sid)


class _Looked(str):
    """An id that counts how often a set, a dict or a comparison looks at it."""

    looks = 0

    def __hash__(self) -> int:
        _Looked.looks += 1
        return str.__hash__(self)

    def __eq__(self, other: object) -> bool:
        _Looked.looks += 1
        return str.__eq__(self, other)


def _looked(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _looked(v) for k, v in value.items()}
    return [_looked(v) for v in value] if isinstance(value, list) else _Looked(value) if type(value) is str else value


def _work(monkeypatch: pytest.MonkeyPatch, ask: Callable[[], Any]) -> tuple[int, int]:
    """What one ask costs, clock aside: SQLite's steps (in hundreds) and how often an id was looked at."""
    steps, connect, loads = [0], sqlite3.connect, json.loads

    def step() -> None:
        steps[0] += 1

    def counted(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn = connect(*args, **kwargs)
        conn.set_progress_handler(step, 100)
        conn.text_factory = lambda raw: _Looked(raw.decode())
        return conn

    with monkeypatch.context() as m:
        m.setattr(sqlite3, "connect", counted)
        m.setattr(json, "loads", lambda *a, **k: _looked(loads(*a, **k)))
        _Looked.looks = 0
        ask()
    return steps[0], _Looked.looks


def _pairs(a: dict[str, Any], b: dict[str, Any]) -> list[tuple[str, tuple[Any, Any]]]:
    return [(name, (a[name], b[name])) for name in a]


def test_an_ask_costs_what_its_answer_depends_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ten times the archive makes a whole-archive answer cost ten times as much, never a hundred. It adds nothing to
    finding one session or event, or to finding that there is no such one, whatever it is asked for by."""
    small, large = 30, 300
    legacy_db = tmp_path / "legacy.db"
    legacy_db.write_bytes(b"stub")

    def session(i: int) -> LegacySession:
        at = f"2026-05-{1 + i % 27:02d}T{i % 24:02d}"
        conv = _make_conv(
            f"claude_code::cost-{i}",
            started_at=f"{at}:00:00Z",
            ended_at=f"{at}:30:00Z",
            workspace=f"/work/cost-{i}",
            topic=f"topic{i} sqlite",
        )
        tags = (LegacyTag(name=f"tag-{i % 4}", applied_at=f"{at}:00:00Z"),)
        return LegacySession(f"01COST{i:020d}", "claude_code", "anthropic", conv, user_tags=tags)

    def build(n: int) -> Path:
        monkeypatch.setattr("siftd.legacy.reader.read_legacy_db", lambda _p: iter([session(i) for i in range(n)]))
        idx = tmp_path / f"index-{n}.db"
        rebuild_index(
            index_path=idx, legacy_db=legacy_db, vectors_dir=tmp_path / f"vectors-{n}", embedder=_StubEmbedder()
        )
        return idx

    def sid(i: int) -> str:
        return session_id(session_ref("claude_code", canonical_sid("claude_code", f"claude_code::cost-{i}")))

    def asks(idx: Path) -> dict[str, tuple[int, int]]:
        activity = frozenset({"activity"})
        get_related(idx, sid(7))  # the first ask of an index decodes its vectors
        return {
            "atlas": _work(monkeypatch, lambda: get_atlas(idx)),
            "related": _work(monkeypatch, lambda: get_related(idx, sid(7))),
            "stats": _work(monkeypatch, lambda: get_stats(idx)),
            "economy": _work(monkeypatch, lambda: get_stats_economy(idx)),
            "tags": _work(monkeypatch, lambda: list_tags(idx, visible=activity)),
            "workspaces": _work(monkeypatch, lambda: list_workspaces(idx)),
        }

    def one(idx: Path) -> dict[str, tuple[int, int]]:
        eid = get_conversation_detail(idx, sid(7))["conversation"]["turns"][0]["prompt_id"]  # type: ignore[index]
        return {
            "session": _work(monkeypatch, lambda: resolve_session_id(idx, sid(7))),
            **{
                f"no session {name}": _work(monkeypatch, lambda name=name: resolve_session_id(idx, name))
                for name in ("s_nosuchsession", "01NOSUCHULID", "session:claude_code/no-such", "claude_code::no-such")
            },
            "event": _work(monkeypatch, lambda: get_event_detail(idx, eid)),
            "no event": _work(monkeypatch, lambda: get_event_detail(idx, "e_nosuchevent")),
        }

    lesser, greater = build(small), build(large)
    for name, (a, b) in _pairs(asks(lesser), asks(greater)):
        assert b[0] <= 14 * a[0] + 5 and b[1] <= 14 * a[1] + 5, f"{name}: {a} grew to {b}"
    for name, (a, b) in _pairs(one(lesser), one(greater)):
        assert b[0] <= a[0] + 1 and b[1] <= a[1] + 5, f"one {name}: {a} grew to {b}"


def test_an_account_costs_what_is_in_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """However much somebody has, their newest few cost the same, and so does one conversation that sent out an agent
    and does not say which. An ingest that has something of each of four times the accounts costs four times as much,
    though each has conversations whose parent never came, which are looked at when a new one comes."""
    legacy_db = tmp_path / "legacy.db"
    legacy_db.write_bytes(b"stub")

    def reads(count: int) -> dict[str, tuple[int, int]]:
        def session(i: int) -> LegacySession:
            at = f"2026-05-{1 + i % 27:02d}T{i % 24:02d}:{i % 60:02d}:00Z"
            conv = _make_conv(f"claude_code::o{i}", started_at=at, ended_at=at)
            sent = ToolCall("task.spawn", {"description": "Look"}, {"error": "timed out"}, "error", f"spawn-{i}", at)
            conv.prompts[0].responses[0].tool_calls.append(sent)
            return LegacySession(f"01{i}", "claude_code", "anthropic", conv, owners=("ada",))

        monkeypatch.setattr("siftd.legacy.reader.read_legacy_db", lambda _p: map(session, range(count)))
        (accounts := tmp_path / f"reads-{count}").mkdir()
        idx = tmp_path / f"reads-{count}.db"
        rebuild_index(index_path=idx, accounts_dir=accounts, legacy_db=legacy_db, build_atlas=False)
        one = session_id(session_ref("claude_code", "o7"), account="ada")
        return {
            "newest": _work(monkeypatch, lambda: list_conversations(idx, owner="ada", n=5)),
            "sender": _work(monkeypatch, lambda: get_conversation_detail(idx, one, include_tool_content=True)),
        }

    for name, (a, b) in _pairs(reads(30), reads(300)):
        assert b[0] <= a[0] + 1 and b[1] <= a[1] + 5, f"{name}: {a} grew to {b}"

    def ingest(people: int) -> int:
        accounts, idx = tmp_path / f"of-{people}", tmp_path / f"of-{people}.db"
        names = [f"person{p}" for p in range(people)]

        def capture(said: str) -> None:
            path = tmp_path / f"{said}.jsonl"
            log = _write_vault_cc_log(path, said, workspace="/w", topic=said, ts="2026-06-01T10:00:00Z")
            for name in names:
                capture_source(Vault(account_dirs(accounts, name)[0], "laptop"), claude_code.HARNESS, log, force=True)

        capture("first")
        rebuild_index(index_path=idx, accounts_dir=accounts, build_atlas=False)
        orphans = [(f"s_{name}-{i}", name, f"claude_code::gone-{i}") for name in names for i in range(200)]
        with contextlib.closing(open_index_rw(idx, ensure_schema=False)) as conn:
            conn.executemany(
                "INSERT INTO sessions (id, owner, canonical_ref, harness, sid, external_id, source_kind, started_at) "
                "VALUES (?1, ?2, ?1, 'claude_code', ?1, ?1, 'vault', '2026-05-01T10:00:00Z')",
                [(sid, name) for sid, name, _ in orphans],
            )
            conn.executemany(
                "INSERT INTO session_links (session_id, kind, parent_external_id) VALUES (?, 'subagent', ?)",
                [(sid, parent) for sid, _, parent in orphans],
            )
            conn.commit()
        capture("second")
        stood = idx.stat().st_ino
        steps, _looks = _work(
            monkeypatch, lambda: update_index(index_path=idx, accounts_dir=accounts, build_atlas=False)
        )
        assert idx.stat().st_ino == stood, "in place"
        return steps

    few, many = ingest(3), ingest(12)
    assert many <= 5 * few, f"{few} grew to {many}"


def test_an_update_that_would_hold_too_much_makes_the_index_anew(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What an update reads it holds until it writes. How much that is counts over all the accounts together."""
    monkeypatch.setattr("siftd.index.update.MOST_IN_PLACE", 2)
    where: dict[str, Any] = {"index_path": tmp_path / "index.db", "accounts_dir": tmp_path / "accounts"}
    changed = [("ada", "one"), ("ada", "two"), ("bob", "one")]

    def capture(turn: int, count: int) -> None:
        for name, sid in changed[:count]:
            log = tmp_path / name / f"{sid}.jsonl"
            log.parent.mkdir(exist_ok=True)
            _write_vault_cc_log(log, sid, workspace="/w", topic=f"turn {turn}", ts="2026-06-01T10:00:00Z")
            capture_source(
                Vault(account_dirs(where["accounts_dir"], name)[0], "d"), claude_code.HARNESS, log, force=True
            )

    capture(0, 3)
    rebuild_index(**where, build_atlas=False)
    for count, stays in ((2, True), (3, False)):
        stood, told = where["index_path"].stat().st_ino, []
        capture(count, count)
        assert update_index(**where, build_atlas=False, on_whole=told.append).sessions_indexed == 3
        assert told == ([] if stays else ["many-logs"])
        assert (where["index_path"].stat().st_ino == stood) is stays
        assert len(search_index(where["index_path"], f"turn {count}", mode="fts")["results"]) >= count


def test_what_an_old_database_called_conversations_is_put_to_them_and_no_log_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As ``siftd db import`` puts it beside the log of each, however many they are. Where it says something else than
    before, only the log tells which tags are its own: so many logs are read again, and that may be too many. The
    branch that it had there is that of a conversation where neither the log nor git says one."""
    vault, index, whole = Vault(tmp_path / "vault", "d"), tmp_path / "index.db", tmp_path / "whole.db"
    where: dict[str, Any] = {"vault_dir": vault.root, "build_atlas": False}
    refs = {sid: session_ref("claude_code", sid) for sid in ("a", "b", "c", "d")}
    for sid in refs:
        log = _write_vault_cc_log(tmp_path / f"{sid}.jsonl", sid, workspace="/w", topic=sid, ts="2026-06-01T10:00:00Z")
        host = HostFacts(branch="main") if sid == "a" else HostFacts()
        capture_source(vault, claude_code.HARNESS, log, host_facts=host, force=True)
    names = {imported_source(ref, OLD_NAMES) for ref in refs.values()}
    rebuild_index(index_path=index, **where)
    build_rich_v16_db(old_db := tmp_path / "siftd.db")
    asked, read = list[str](), LogReader.read

    def told_of(self: LogReader, logs: Iterable[Any], *given: Any, **named: Any) -> Any:
        these = list(logs)
        asked.extend(log.address.source for log in these)
        return read(self, these, *given, **named)

    monkeypatch.setattr(LogReader, "read", told_of)
    for turn, limits in enumerate(({"MOST_IN_PLACE": 3, "MOST_HELD": 1}, {"MOST_IN_PLACE": 3}, {"MOST_HELD": 1})):
        called = {sid: f"old-{turn}-{sid}" for sid in refs}
        with contextlib.closing(sqlite3.connect(old_db)) as conn, conn:
            conn.executemany(
                "INSERT INTO conversations (id, external_id, harness_id, started_at, branch) "
                "VALUES (?1, ?1, 'h_cc', ?2, 'fix')",
                [(old_id, "2026-06-01T10:00:00Z") for old_id in called.values()],
            )
        with open_old_database(old_db) as old:
            for sid, old_id in called.items():
                vault.put(imported_source(refs[sid], OLD_NAMES), old.rows_of([old_id], names_only=True))
        asked.clear()
        stood, why = index.stat().st_ino, []
        with monkeypatch.context() as small:
            for name, value in limits.items():
                small.setattr(f"siftd.index.update.{name}", value)
            update_index(index_path=index, **where, on_whole=why.append)
        if turn == 0:
            assert (set(asked), len(asked), why, index.stat().st_ino) == (names, 4, [], stood)
        else:
            assert why == ["many-logs"] and index.stat().st_ino != stood
        rebuild_index(index_path=whole, **where)
        assert_indexes_equal(index, whole)
        assert {resolve_session_id(index, called[sid]) for sid in refs} == {session_id(ref) for ref in refs.values()}
        rows = list_conversations(index, visible=frozenset({"timing"}))["conversations"]
        branches = {row["id"]: row["branch"] for row in rows}
        assert branches == {session_id(ref): "main" if sid == "a" else "fix" for sid, ref in refs.items()}


def test_two_people_s_copies_of_one_session_are_two_conversations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a server: whose each is, how it is found by every name it has, and where a tag on it is kept."""
    index, legacy_db, accounts, own = (tmp_path / name for name in ("index.db", "siftd.db", "accounts", "own"))
    legacy_db.write_bytes(b"stub")
    at = "2026-04-02T10:00:00Z"
    said = {"type": "user", "timestamp": at, "cwd": "/workspaces/api", "message": {"role": "user", "content": "Hold"}}
    (log := tmp_path / "s1.jsonl").write_text(json.dumps(said) + "\n")
    for account, remote in (("Ada L", "git.example/ada/api"), ("bob", "git.example/bob/fork")):
        vault = Vault(account_dirs(accounts, account)[0], "laptop")
        capture_source(vault, claude_code.HARNESS, log, host_facts=HostFacts(git_remote=remote), force=True)
    old = LegacySession(
        "01OLD0000000000000000000000",
        "claude_code",
        "anthropic",
        _make_conv("claude_code::old", started_at=at, ended_at=at, workspace="/w", topic="lease"),
        owners=("bob", "carol", ""),
        event_legacy_ids={("prompt", 0): "01EVENT"},
    )
    monkeypatch.setattr("siftd.legacy.reader.read_legacy_db", lambda _p: iter([old]))
    where: dict[str, Any] = {"index_path": index, "annotations_dir": own, "accounts_dir": accounts, "device": "hub"}
    ref = session_ref("claude_code", "s1")
    append_annotation(account_dirs(accounts, "bob")[1], "laptop", target=ref, tag="mine", state="present", by="cli")
    rebuild_index(**where, legacy_db=legacy_db, build_atlas=False)

    copies = {name: session_id(ref, account=name) for name in ("Ada L", "bob")}
    olds = {name: session_id(session_ref("claude_code", "old"), account=name) for name in ("bob", "carol")}
    rows = {r["id"]: r for r in list_conversations(index, visible=frozenset({"remote"}))["conversations"]}
    assert {i: r["owner"] for i, r in rows.items()} == {i: name for held in (copies, olds) for name, i in held.items()}
    placed = {(r["owner"], r["project"], r["git_remote"]) for r in rows.values() if r["workspace"] == "/workspaces/api"}
    assert placed == {("Ada L", "api", "git.example/ada/api"), ("bob", "fork", "git.example/bob/fork")}
    listed = {(w["owner"], w["path"], w["git_remote"]) for w in list_workspaces(index)["workspaces"]}
    assert listed >= {(owner, "/workspaces/api", remote) for owner, _, remote in placed}

    def said_by(tag: str) -> set[tuple[str, str]]:
        with contextlib.closing(sqlite3.connect(index)) as conn:
            return set(conn.execute("SELECT session_id, applied_by FROM session_tags WHERE tag = ?", (tag,)))

    # What his own machine calls "cli" is him.
    assert said_by("mine") == {(copies["bob"], "bob")}

    # Its own id names one; what the two share names both, and says so.
    assert all(resolve_session_id(index, i) == i for i in rows)
    for name in (ref, session_id(ref), session_id(ref)[:9], "claude_code::s1"):
        with pytest.raises(AmbiguousPrefixError) as both:
            resolve_session_id(index, name)
        assert (both.value.matched_ids, both.value.total) == (sorted(copies.values()), 2), name
        assert all(i in str(both.value) for i in copies.values())
    with pytest.raises(AmbiguousPrefixError):
        resolve_session_id(index, old.legacy_id)
    with pytest.raises(AmbiguousPrefixError) as events:
        get_event_detail(index, "01EVENT")
    for eid in events.value.matched_ids:
        detail = get_event_detail(index, eid)
        assert detail is not None and detail["conversation_id"] in olds.values()
    shutil.rmtree(accounts / "bob")
    rebuild_index(**where, legacy_db=legacy_db, build_atlas=False)
    assert resolve_session_id(index, session_id(ref)) == copies["Ada L"], "an id from her own machine finds hers"
    opened = get_conversation_detail(index, session_id(ref))
    assert opened is not None and opened["conversation"]["owner"] == "Ada L"

    # A tag set here is kept with whose conversation it is, though she has no folder yet, and says who set it.
    tag = {"index_path": index, "annotations_dir": own, "device": "hub", "actor": "dora", "entity_id": olds["carol"]}
    with pytest.raises(ValueError, match="accounts"):
        apply_tag_mutation(**tag, action="apply", tags=["seen"])
    apply_tag_mutation(**tag, action="apply", tags=["seen"], accounts_dir=accounts)
    (kept,) = read_annotations(account_dirs(accounts, "carol")[1], account="carol", server="hub")
    assert (kept.by, kept.tag, own.exists()) == ("dora", "seen", False)
    assert said_by("seen") == {(olds["carol"], "dora")}
    rebuild_index(**where, legacy_db=legacy_db, build_atlas=False)
    assert said_by("seen") == {(olds["carol"], "dora")}


def test_a_tag_change_that_is_refused_is_written_nowhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whoever's conversations it reaches first: one account has no folder there could be, or a log that cannot be
    read, or nobody said where the accounts are."""
    index, legacy_db, accounts, own = (tmp_path / name for name in ("index.db", "siftd.db", "accounts", "own"))
    legacy_db.write_bytes(b"stub")
    accounts.mkdir()
    at = "2026-04-02T10:00:00Z"

    def of(owner: str | None, i: int, tag: str) -> LegacySession:
        conv = _make_conv(f"claude_code::{tag}-{i}", started_at=at, ended_at=at)
        owners = (owner,) if owner else ()
        return LegacySession(f"01{tag}{i}", "claude_code", "", conv, owners=owners, user_tags=(LegacyTag(tag, at),))

    old = [
        *(of(owner, i, "nowhere") for owner in ("ada", "no\nfolder") for i in range(4)),
        *(of(owner, i, "damaged") for owner in ("ada", "bob") for i in range(4)),
        *(of(owner, i, "unsaid") for owner in (None, "ada") for i in range(4)),
    ]
    monkeypatch.setattr("siftd.legacy.reader.read_legacy_db", lambda _p: iter(old))
    rebuild_index(index_path=index, accounts_dir=accounts, legacy_db=legacy_db, device="hub", build_atlas=False)
    log = account_dirs(accounts, "bob")[1] / "laptop.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text("no record\n")

    def everything() -> tuple[set[Path], list[Any]]:
        with contextlib.closing(sqlite3.connect(index)) as conn:
            tags = conn.execute("SELECT * FROM session_tags ORDER BY session_id, tag").fetchall()
        return {path for folder in (accounts, own) for path in folder.rglob("*.jsonl")}, tags

    before = everything()
    for tag, there in (("nowhere", accounts), ("damaged", accounts), ("unsaid", None)):
        who: dict[str, Any] = {"index_path": index, "annotations_dir": own, "device": "hub", "actor": "dora"}
        owner = {"nowhere": "no\nfolder", "damaged": "bob", "unsaid": "ada"}[tag]
        one = session_id(session_ref("claude_code", f"{tag}-0"), account=owner)
        for change in (
            {"action": "rename", "old_name": tag, "new_name": "new"},
            {"action": "delete", "tag_name": tag},
            {"action": "apply", "entity_id": one, "tags": ["new", "newer"]},
            {"action": "remove", "entity_id": one, "tags": [tag]},
        ):
            with pytest.raises(ValueError):
                apply_tag_mutation(**who, **change, accounts_dir=there)
            assert everything() == before, (tag, change["action"])


def test_a_tag_change_is_heard_after_any_clock_and_says_where_it_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A machine may date a tag years ahead. Nothing comes after the last instant there is, so somebody who dates one so
    keeps it, on their own conversations; everybody else's change, and the answer says that one is left."""
    index, legacy_db, accounts = tmp_path / "index.db", tmp_path / "siftd.db", tmp_path / "accounts"
    legacy_db.write_bytes(b"stub")
    at, last = "2026-04-02T10:00:00Z", "9999-12-31T23:59:59.999999Z"
    convs = {who: _make_conv(f"claude_code::{who}-1", started_at=at, ended_at=at) for who in ("ada", "bob", "eve")}
    old = [LegacySession(f"01{who}", "claude_code", "", conv, owners=(who,)) for who, conv in convs.items()]
    monkeypatch.setattr("siftd.legacy.reader.read_legacy_db", lambda _p: iter(old))
    refs = {who: session_ref("claude_code", f"{who}-1") for who in convs}
    for who, ref in refs.items():
        said = [AnnotationEvent(ref, "draft", "present", last if who == "eve" else "2099-01-01T00:00:00Z", who)]
        said += [AnnotationEvent.placing(ref, "secret", at=last, by=who)] if who == "eve" else []
        append_annotations(account_dirs(accounts, who)[1], "laptop", said)
    rebuild_index(index_path=index, accounts_dir=accounts, legacy_db=legacy_db, device="hub", build_atlas=False)
    to: dict[str, Any] = {"index_path": index, "annotations_dir": tmp_path / "own", "accounts_dir": accounts}
    to |= {"device": "hub", "actor": "dora"}
    ids = {who: session_id(ref, account=who) for who, ref in refs.items()}

    def tags() -> dict[str, list[str]]:
        rows = {row["id"]: row["tags"] for row in list_conversations(index, n=0)["conversations"]}
        return {who: rows[one] for who, one in ids.items()}

    apply_tag_mutation(**to, action="remove", entity_id=ids["ada"], tags=["draft"])
    assert tags() == {"ada": [], "bob": ["draft"], "eve": ["draft"]}
    answer = apply_tag_mutation(**to, action="rename", old_name="draft", new_name="sketch")
    assert answer == {"status": "partly", "old_name": "draft", "new_name": "sketch", "left": 1}
    assert tags() == {"ada": [], "bob": ["sketch"], "eve": ["draft"]}
    assert apply_tag_mutation(**to, action="delete", tag_name="draft")["left"] == 1
    for refused in (
        lambda: apply_tag_mutation(**to, action="remove", entity_id=ids["eve"], tags=["draft"]),
        lambda: say_project(**to, project="open", conversations=[ids["bob"], ids["eve"]]),
    ):
        with pytest.raises(ValueError, match="nothing comes after that"):
            refused()
    assert tags() == {"ada": [], "bob": ["sketch"], "eve": ["draft"]}
    assert not any("open" in path.read_text() for path in tmp_path.rglob("hub.jsonl"))


def test_a_conversation_says_which_project_it_is_in_and_why(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """By what it is known, and from where, so that a page can name the rule and take it back; and which of its tags
    come with the project. An agent goes with the conversation that sent it."""
    index, legacy_db, said_in = tmp_path / "index.db", tmp_path / "siftd.db", tmp_path / "tags"
    legacy_db.write_bytes(b"stub")
    at = "2026-04-02T10:00:00Z"

    def old(name: str, workspace: str | None, remote: str | None = None, sender: str | None = None) -> LegacySession:
        whose = {"workspace": workspace, "parent_ext": f"claude_code::{sender}" if sender else None, "files": ()}
        conv = _make_conv(f"claude_code::{name}", started_at=at, ended_at=at, **whose)
        return LegacySession(f"01{name}", "claude_code", "anthropic", conv, git_remote=remote)

    kept = [old("boss", "/w/api", "github.com/org/api"), old("agent", None, sender="boss"), old("lone", "/notes/x")]
    monkeypatch.setattr("siftd.legacy.reader.read_legacy_db", lambda _p: iter(kept))
    refs = {name: session_ref("claude_code", name) for name in ("boss", "agent", "lone")}

    def told(*lines: AnnotationEvent) -> dict[str, tuple[Any, ...]]:
        append_annotations(said_in, "laptop", lines)
        update_index(index_path=index, annotations_dir=said_in, legacy_db=legacy_db, build_atlas=False)
        of = {name: get_conversation_detail(index, session_id(ref)) for name, ref in refs.items()}
        keys = ("project", "project_by", "project_from", "tags", "project_tags")
        return {name: tuple((one or {})["conversation"].get(key) for key in keys) for name, one in of.items()}

    def line(target: str, project: str | None, second: int) -> AnnotationEvent:
        return AnnotationEvent.placing(target, project, at=f"2026-05-01T10:00:{second:02d}Z", by="ada")

    told()
    where = {
        name: (get_conversation_detail(index, session_id(ref)) or {})["conversation"] for name, ref in refs.items()
    }
    assert {name: tuple(conversation["ran_in"].values()) for name, conversation in where.items()} == {
        "boss": ("/w/api", "github.com/org/api"),
        "agent": (None, None),
        "lone": ("/notes/x", None),
    }
    api = {"repository": "github.com/org/api"}
    boss = {"conversation": session_id(refs["boss"])}
    assert told() == {
        "boss": ("api", "repository", api, [], []),
        "agent": ("api", "sender", boss, [], []),
        "lone": ("x", "repository", {"folder": "/notes/x"}, [], []),  # its log names a branch
    }
    team, diary = project_ref("one team"), project_ref("diary")
    tags = [(team, "ours", "present"), (team, "spring", "present"), (diary, "private", "present")]
    tags += [(refs["agent"], "ours", "absent"), (refs["boss"], "spring", "present"), (refs["boss"], "own", "present")]
    lines = [AnnotationEvent(target, tag, state, "2026-04-20T10:00:00Z", "ada") for target, tag, state in tags]
    lines += [line(refs["boss"], "one team", 1), line(folder_ref("/notes"), "diary", 1)]
    assert told(*lines) == {
        "boss": ("one team", "said", None, ["ours", "own", "spring"], ["ours", "spring"]),
        "agent": ("one team", "said", boss, ["spring"], ["spring"]),
        "lone": ("diary", "place", {"folder": "/notes"}, ["private"], ["private"]),
    }
    listed = list_conversations(index, tags=TagFilter(("spring",)))["conversations"]
    assert {(row["id"], row["project"], *row["tags"]) for row in listed} == {
        (session_id(refs["boss"]), "one team", "ours", "own", "spring"),
        (session_id(refs["agent"]), "one team", "spring"),
    }
    assert get_stats(index)["counts"]["projects"] == 2
    taken_back = [line(refs["boss"], None, 2), line(folder_ref("/notes"), None, 2)]
    assert told(*taken_back, line(repository_ref("github.com/org"), "org", 2)) == {
        "boss": ("org", "place", {"repository": "github.com/org"}, ["own", "spring"], []),
        "agent": ("org", "sender", boss, [], []),
        "lone": ("x", "repository", {"folder": "/notes/x"}, [], []),  # its log names a branch
    }
    # A server for some projects hears that something is in another, and not in which.
    unnamed = [line(refs["boss"], "secret", 3), line(folder_ref("/notes"), "secret", 3)]
    assert told(*map(AnnotationEvent.without_the_name, unnamed)) == {
        "boss": (None, "said", None, ["own", "spring"], []),
        "agent": (None, "said", boss, [], []),
        "lone": (None, "place", {"folder": "/notes"}, [], []),
    }
    found = list_projects(index)
    assert ({one["name"] for one in found["projects"]}, found["without"]) == ({"diary", "one team", "org"}, 3)


def test_one_folder_of_two_repositories_and_what_would_go_with_a_rule(tmp_path: Path) -> None:
    """A folder that was the checkout of one repository, and then of another. Each conversation says which it ran in,
    and not which another one did; and what would move by a rule for that is told before, and moves."""
    index, vault, said_in = tmp_path / "index.db", Vault(tmp_path / "vault", "laptop"), tmp_path / "tags"
    remotes = {"first": "one", "second": "two", "third": "two", "beside": None, "apart": "two", "inner": "three"}
    remotes["silent"] = None  # its own log names no repository, and another's says which that folder is of
    folders = {"apart": "/elsewhere/two", "inner": "/w/api/sub", "beside": "/w/api-notes", "silent": "/elsewhere/two"}
    for hour, (name, remote) in enumerate(remotes.items()):
        log = tmp_path / f"{name}.jsonl"
        line = {"type": "user", "uuid": name, "cwd": folders.get(name, "/w/api"), "message": {"content": f"Ask {name}"}}
        log.write_text(json.dumps(line | {"timestamp": f"2026-04-02T1{hour}:00:00Z"}) + "\n")
        host = HostFacts(git_remote=f"git@git.test:me/{remote}.git") if remote else HostFacts()
        capture_source(vault, claude_code.HARNESS, log, host_facts=host, force=True)
    update_index(index_path=index, vault_dir=tmp_path / "vault", annotations_dir=said_in, build_atlas=False)
    ids = {name: session_id(session_ref("claude_code", name)) for name in remotes}
    to: dict[str, Any] = {"index_path": index, "annotations_dir": said_in, "device": "laptop", "actor": "me"}

    def ran_in(name: str) -> dict[str, str | None]:
        return (get_conversation_detail(index, ids[name]) or {})["conversation"]["ran_in"]

    def projects() -> dict[str, str | None]:
        rows = {row["id"]: row["project"] for row in list_conversations(index, n=0)["conversations"]}
        return {name: rows[one] for name, one in ids.items()}

    one, two = ({"folder": "/w/api", "repository": f"git.test/me/{name}"} for name in ("one", "two"))
    assert {name: ran_in(name) for name in remotes} == {
        "first": one,
        "second": two,
        "third": two,
        "beside": {"folder": "/w/api-notes", "repository": None},
        "apart": two | {"folder": "/elsewhere/two"},
        "inner": {"folder": "/w/api/sub", "repository": "git.test/me/three"},
        "silent": {"folder": "/elsewhere/two", "repository": None},
    }
    say_project(**to, project="mine", conversations=[ids["third"]])
    places = {
        repository_ref("git.test/me/two"): (4, {"second", "apart", "silent"}),
        folder_ref("/w/api"): (4, {"first", "second", "inner"}),
    }
    for place, (ran, go) in places.items():
        before, lines = projects(), read_annotations(said_in)
        told = if_said_of(place, **to, project="team")
        assert (told["changed"], told["moved"], told["ran"]) == (1, len(go), ran)
        assert {row["project"]: row["conversations"] for row in told["from"]} == Counter(before[name] for name in go)
        assert projects() == before and read_annotations(said_in) == lines
        assert say_project(**to, project="team", places=[place])["moved"] == len(go)
        after = projects()
        assert {name for name in ids if after[name] != before[name]} == go and {after[name] for name in go} == {"team"}
        again = if_said_of(place, **to, project="team")
        assert (again["changed"], again["moved"], again["ran"]) == (0, 0, ran)
        back = if_said_of(place, **to, project=None)
        assert (back["changed"], back["moved"]) == (1, len(go))
        assert say_project(**to, project=None, places=[place])["moved"] == len(go) and projects() == before


@pytest.mark.parametrize("action", ["rename", "delete"])
def test_a_tag_change_that_was_cut_off_is_finished_by_the_same_change(tmp_path: Path, action: str) -> None:
    """After any line, or in the middle of one, on this machine or on another that heard of it by then, and whether or
    not the index has read of it since. Until then each has the old name or the new one, but for one that the old name
    was taken off: it has neither, whatever its project is tagged."""
    vault, tags, index = Vault(tmp_path / "vault", "laptop"), tmp_path / "tags", tmp_path / "index.db"
    names = ("api-1", "api-2", "api-let-off", "web-1", "web-2")
    ids = {name: session_id(session_ref("claude_code", name)) for name in names}
    for name in ids:
        asked = {"type": "user", "timestamp": "2026-04-02T10:00:00Z", "cwd": f"/w/{name[:3]}", "gitBranch": "x"}
        log = tmp_path / f"{name}.jsonl"
        log.write_text(json.dumps(asked | {"message": {"role": "user", "content": "Hold the lock"}}) + "\n")
        capture_source(vault, claude_code.HARNESS, log, force=True)
    where: dict[str, Any] = {"index_path": index, "vault_dir": vault.root, "annotations_dir": tags}
    who: dict[str, Any] = {"index_path": index, "annotations_dir": tags, "actor": "me"}
    rebuild_index(**where, build_atlas=False)
    for name in ("web-1", "web-2"):
        apply_tag_mutation(**who, device="laptop", action="apply", entity_id=ids[name], tags=["old"])
    apply_tag_mutation(**who, device="laptop", action="apply", entity_id=ids["api-2"], tags=["new"])
    apply_tag_mutation(**who, device="laptop", action="remove", entity_id=ids["api-2"], tags=["new"])
    tag_project(**who, device="laptop", project="api", tags=["old"])
    apply_tag_mutation(**who, device="laptop", action="remove", entity_id=ids["api-let-off"], tags=["old"])
    log, before, before_said = tags / "laptop.jsonl", index.read_bytes(), (tags / "laptop.jsonl").read_bytes()
    change: dict[str, Any] = {"action": "delete", "tag_name": "old"}
    if action == "rename":
        change = {"action": "rename", "old_name": "old", "new_name": "new"}

    def named() -> dict[str, set[str]]:
        rows = list_conversations(index, n=0)["conversations"]
        return {row["id"]: {"old", "new"} & set(row["tags"]) for row in rows}

    apply_tag_mutation(**who, device="laptop", **change)
    done = named()
    assert done == {
        one: {"new"} if action == "rename" and name != "api-let-off" else set() for name, one in ids.items()
    }
    after = log.read_bytes()
    ends = [n + 1 for n in range(len(before_said) - 1, len(after)) if after[n : n + 1] == b"\n"]
    # The project has one line, and each of the others; and a rename one for each that said something of either name
    assert len(ends) == (6 if action == "rename" else 4)
    for cut, device, was_read in itertools.product(
        {*ends, *(end + 30 for end in ends[:-1])}, ("laptop", "bench"), (0, 1)
    ):
        index.write_bytes(before)
        (tags / "bench.jsonl").unlink(missing_ok=True)
        log.write_bytes(after[:cut])
        if was_read:
            update_index(**where, build_atlas=False)
            assert action == "delete" or {one: len(has) for one, has in named().items()} == {
                one: len(has) for one, has in done.items()
            }
        if was_read and cut == ends[-1]:
            with pytest.raises(FileNotFoundError):  # nothing is left to do
                apply_tag_mutation(**who, device=device, **change)
        else:
            apply_tag_mutation(**who, device=device, **change)
        assert named() == done
        rebuild_index(**where, build_atlas=False)
        assert named() == done

    # It is let off for good, wherever it is
    for project in ("web", None):
        say_project(**who, device="laptop", project=project, conversations=[ids["api-let-off"]])
        assert named() == done

    # What came in since with the old name goes the same way. A tag that somebody set by itself is another.
    apply_tag_mutation(**who, device="laptop", action="apply", entity_id=ids["web-1"], tags=["old", "other"])
    apply_tag_mutation(**who, device="laptop", **change)
    assert named() == done
    if action == "rename":
        with pytest.raises(ValueError, match="Tag already exists: other"):
            apply_tag_mutation(**who, device="laptop", action="rename", old_name="new", new_name="other")


def test_the_tags_of_a_project_come_and_go_with_its_conversations_at_once(tmp_path: Path) -> None:
    """Said on an index that stands: a conversation that moves takes on those of its new project and leaves the old
    one's. Said twice, it is written once. One that is renamed or deleted is so on the project, and nothing of it is
    left on a conversation, nor does the one that siftd itself gave come back."""
    vault, warm = Vault(tmp_path / "vault", "laptop"), "siftd:warmup"
    for name, said in {"plan": "Hold the lock", "warm": "Warmup", "note": "Write it down"}.items():
        log = tmp_path / f"{name}.jsonl"
        asked = {"type": "user", "timestamp": "2026-04-02T10:00:00Z", "cwd": "/w/notes" if name == "note" else "/w/api"}
        log.write_text(json.dumps(asked | {"gitBranch": "x", "message": {"role": "user", "content": said}}) + "\n")
        capture_source(vault, claude_code.HARNESS, log, force=True)
    where: dict[str, Any] = {"index_path": tmp_path / "index.db", "vault_dir": vault.root}
    where["annotations_dir"] = tmp_path / "tags"
    who = {key: where[key] for key in ("index_path", "annotations_dir")} | {"device": "laptop", "actor": "me"}
    rebuild_index(**where, build_atlas=False)
    ids = {name: session_id(session_ref("claude_code", name)) for name in ("plan", "warm", "note")}

    def lines() -> int:
        return len(read_annotations(tmp_path / "tags"))

    def tags() -> dict[str, list[str]]:
        def there() -> dict[str, list[str]]:
            of = {name: get_conversation_detail(where["index_path"], one) for name, one in ids.items()}
            return {name: (one or {})["conversation"]["tags"] for name, one in of.items()}

        at_once = there()
        rebuild_index(**where, build_atlas=False)
        assert there() == at_once
        return at_once

    alone = ["siftd:unanswered"]
    assert tags() == {"plan": alone, "warm": [warm], "note": alone}
    told = tag_project(**who, project="api", tags=["team", warm])
    assert [(one["tag"], one["count"]) for one in told["results"]] == [("team", 2), (warm, 1)] and lines() == 2
    assert tag_project(**who, project="api", tags=["team"])["results"][0]["count"] == 0 and lines() == 2
    assert tags() == {"plan": sorted([*alone, warm, "team"]), "warm": sorted([warm, "team"]), "note": alone}
    say_project(**who, project="api", conversations=[ids["note"]])
    assert tags()["note"] == sorted([*alone, warm, "team"])
    apply_tag_mutation(**who, action="rename", old_name=warm, new_name="cold")
    apply_tag_mutation(**who, action="rename", old_name="team", new_name="crew")
    every = sorted([*alone, "cold", "crew"])
    assert tags() == {"plan": every, "warm": ["cold", "crew"], "note": every}
    say_project(**who, project=None, conversations=[ids["note"]])
    apply_tag_mutation(**who, action="delete", tag_name="crew")
    tag_project(**who, project="api", tags=["cold"], action="remove")
    assert tags() == {"plan": alone, "warm": [], "note": alone}
    tag_project(**who, project="api", tags=["crew"])
    assert tags() == {"plan": ["crew", *alone], "warm": ["crew"], "note": alone}


def test_a_worktree_is_in_its_project_once_the_archive_knows_the_project(tmp_path: Path) -> None:
    """In place: the folder that explains a worktree's dashed name may come after it, and go before it."""
    index, vault = tmp_path / "index.db", Vault(tmp_path / "vault", "laptop")
    where: dict[str, Any] = {"index_path": index, "vault_dir": vault.root, "build_atlas": False}
    place, project = "/h/.subtask/workspaces/-w-mcp-comms--4", "/w/mcp/comms"

    def capture(name: str, cwd: str, remote: str | None = None) -> str:
        log = tmp_path / f"{name}.jsonl"
        said = {"role": "user", "content": "Hold the lock"}
        asked = {"type": "user", "timestamp": "2026-04-02T10:00:00Z", "cwd": cwd, "message": said, "gitBranch": "x"}
        log.write_text(json.dumps(asked) + "\n")
        facts = HostFacts(git_remote=remote)
        return capture_source(vault, claude_code.HARNESS, log, host_facts=facts, force=True).source

    def projects() -> dict[str, list[str]]:
        update_index(**where)
        named = {w["path"]: w["projects"] for w in list_workspaces(index)["workspaces"]}
        rows = list_conversations(index)["conversations"]
        assert {r["workspace"]: [r["project"]] if r["project"] else [] for r in rows} == named
        return named

    capture("a", place)
    rebuild_index(**where)
    assert projects() == {place: []}
    source = capture("b", project)
    assert projects() == {place: ["comms"], project: ["comms"]}
    stats = get_stats(index)
    assert (stats["counts"]["workspaces"], stats["counts"]["projects"]) == (2, 1)
    assert [(p["name"], p["conversation_count"]) for p in stats["top_projects"]] == [("comms", 2)]
    erase_source(vault, Address("laptop", source), reason="test")
    assert projects() == {place: []}

    # The remote is the folder's own, in the list, and only where it is asked for.
    capture("c", "/w/pile", "github.com/org/bpile")
    projects()
    remotes = {w["path"]: w["git_remote"] for w in list_workspaces(index)["workspaces"]}
    assert remotes == {place: None, "/w/pile": "github.com/org/bpile"}
    rows = list_conversations(index, visible=frozenset({"remote"}))["conversations"]
    assert {r["workspace"]: r.get("git_remote") for r in rows} == remotes
    assert not any("git_remote" in r for r in list_conversations(index)["conversations"])

    # What git said of the folder when the log was captured, by a siftd that kept the address with its credentials.
    facts = Address("laptop", f"{capture('d', '/else/spike')}/facts.json")
    doc = json.loads(vault.read(facts))
    doc["host_facts"] |= {"repository": "/w/pile", "git_remote": "https://ada:hunter2@github.com/org/bpile"}
    vault.put(facts.source, json.dumps(doc).encode())
    assert projects() == {place: [], "/w/pile": ["pile"], "/else/spike": ["pile"]}
    remotes = {w["path"]: w["git_remote"] for w in list_workspaces(index)["workspaces"]}
    assert remotes["/else/spike"] == "https://github.com/org/bpile"
    assert b"hunter2" not in index.read_bytes()

    # A running session is where it will be once it is in the index: by what that knows of the folders, or as it has it.
    said = {"ref": session_ref("claude_code", "new"), "harness": "claude_code", "external_id": "new", "sid": "new"}
    new = Facts(**said, device="laptop", folder="/w/pile/src")
    old = Facts(**said | {"ref": session_ref("claude_code", "c"), "external_id": "c", "sid": "c"}, device="laptop")
    where = {"annotations_dir": tmp_path / "tags", "device": "laptop"}
    told = places_of_running(index, [new, old], **where)
    assert [(told[one.ref]["project"], told[one.ref]["project_by"]) for one in (new, old)] == [
        ("pile", "repository")
    ] * 2
    assert told[old.ref]["git_remote"] == "github.com/org/bpile"
    guess = places_of_running(tmp_path / "none.db", [new], **where)[new.ref]
    assert (guess["project"], guess["project_by"]) == ("src", "folder")


# --- Whoever makes the vectors over HTTP ---------------------------------------------------------------------

TEXTS = tuple(f"lantern {nr} goes out at dusk" for nr in range(9))


@pytest.fixture(scope="module")
def server() -> Iterator[EmbeddingServer]:
    with EmbeddingServer() as running:
        yield running


@pytest.fixture(autouse=True)
def at_once() -> Iterator[None]:
    """No waiting between tries, but as many."""
    with patch("siftd.index.embedder.WAITS", (0.0, 0.0, 0.0)):
        yield


def _fresh(server: EmbeddingServer, answers: Callable[[int, dict[str, Any]], Any] = lambda _nr, _asked: None) -> None:
    server.asked.clear()
    server.paid.clear()
    server.answers, server.dimension = answers, 8


def _remote(server: EmbeddingServer, backend: str = "custom", **said: Any) -> RemoteEmbedder:
    said = {"model": "m", "base_url": server.url, "api_key": "hush", **said}
    return RemoteEmbedder.from_settings(EmbedderSettings(backend=backend, **said))


_SETTINGS = {
    "backend": st.sampled_from(sorted(presets())),
    "base_url": st.sampled_from(["http://127.0.0.1:{}/v1", "http://127.0.0.1:{}/v1/", "HTTP://127.0.0.1:{}/v2"]),
    "model": st.sampled_from(["m", "voyage-4-lite", "text-embedding-3-small", 'm", "dimensions": "5']),
    "dimensions": st.sampled_from([None, 5, 6, 1024, 1536]),
    "document_prefix": st.sampled_from(["", "passage: ", "passage:"]),
    "query_prefix": st.sampled_from(["", "query: "]),
    "api_key": st.sampled_from(["one", "two"]),
}
_USUAL = {
    **{"backend": "voyage", "base_url": "http://127.0.0.1:{}/v1", "model": "voyage-4-lite", "dimensions": None},
    **{"document_prefix": "", "query_prefix": "", "api_key": "one"},
}


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    one=st.fixed_dictionaries(_SETTINGS),
    other=st.one_of(
        *(st.fixed_dictionaries({name: values}) for name, values in _SETTINGS.items()),
        st.fixed_dictionaries({}, optional=_SETTINGS),
    ),
)
@example(one=_USUAL, other={"dimensions": 1024})
@example(one=_USUAL, other={"backend": "openai"})
@example(one={**_USUAL, "backend": "ollama"}, other={"backend": "custom"})
def test_vectors_are_used_again_where_the_same_would_be_made_and_nowhere_else(
    server: EmbeddingServer, one: dict[str, Any], other: dict[str, Any]
) -> None:
    """Two settings have one identity just when both ask one address the same for a text of a conversation. So another
    key, another query prefix, or the usual length said aloud costs nobody the vectors there are."""
    _fresh(server)
    made = []
    for said in (one, {**one, **other}):
        said = {**said, "base_url": said["base_url"].format(server.port)}
        preset = presets()[said["backend"]]
        server.dimension = said["dimensions"] or (preset.dimensions if said["model"] == preset.model else None) or 8
        embedder = RemoteEmbedder.from_settings(EmbedderSettings(**said))
        assert embedder.embed(["what was said"]).shape == (1, server.dimension)
        path, headers, body = server.asked[-1]
        assert headers["Authorization"] == f"Bearer {said['api_key']}" and "encoding_format" not in body
        made.append((embedder.identity, (path, body)))
    event("the same" if made[0][1] == made[1][1] else "another")
    assert (made[0][0] == made[1][0]) == (made[0][1] == made[1][1])


@pytest.mark.parametrize(
    ("backend", "asks_document", "asks_query", "length"),
    [
        ("voyage", {"input_type": "document"}, {"input_type": "query"}, "output_dimension"),
        ("jina", {"task": "retrieval.passage"}, {"task": "retrieval.query"}, "dimensions"),
        ("openai", {}, {}, "dimensions"),
        ("gemini", {}, {}, "dimensions"),
        ("mistral", {}, {}, "output_dimension"),
        ("ollama", {"input": ["d: x"]}, {"input": ["q: x"]}, "dimensions"),
        ("custom", {"input": ["d: x"]}, {"input": ["q: x"]}, "dimensions"),
    ],
)
def test_each_is_asked_as_it_takes_it(
    server: EmbeddingServer, backend: str, asks_document: dict[str, Any], asks_query: dict[str, Any], length: str
) -> None:
    """The names that siftd 0.17 found to work with the real services."""
    _fresh(server)
    embedder = _remote(server, backend, dimensions=8, document_prefix="d: ", query_prefix="q: ")
    embedder.embed(["x"], "document")
    embedder.embed(["x"], "query")
    common = {"model": "m", "input": ["x"], length: 8}
    assert [body for _, _, body in server.asked] == [{**common, **asks_document}, {**common, **asks_query}]
    assert {path for path, _, _ in server.asked} == {"/v1/embeddings"}
    preset = presets()[backend]
    server.dimension = preset.dimensions or 8
    _remote(server, backend, model=preset.model or "m").embed(["x"])
    assert length not in server.asked[-1][2]  # not every model knows of it


def test_who_is_sent_texts_and_where_each_usually_is() -> None:
    hosts = {}
    for name, preset in presets().items():
        given = {"model": "m", "api_key": "k", "base_url": preset.base_url or "https://box.lan"}
        hosts[name] = RemoteEmbedder.from_settings(EmbedderSettings(backend=name, **given)).sends_to
    assert hosts == {
        "voyage": "api.voyageai.com",
        "openai": "api.openai.com",
        "gemini": "generativelanguage.googleapis.com",
        "jina": "api.jina.ai",
        "mistral": "api.mistral.ai",
        "ollama": None,
        "custom": "box.lan",
    }
    for here in ("http://localhost:1/v1", "http://127.9.0.1/v1", "http://[::1]:80/v1", "http://gpu.localhost"):
        assert _of_custom(here).sends_to is None
    for there in (
        "http://0.0.0.0/v1",
        "http://192.168.1.4/v1",
        "https://localhost.example.com",
        "http://127.0.0.1.nip.io",
    ):
        assert _of_custom(there).sends_to == urlsplit(there).hostname


def _of_custom(base_url: str) -> RemoteEmbedder:
    return RemoteEmbedder.from_settings(EmbedderSettings(backend="custom", model="m", base_url=base_url))


@pytest.mark.parametrize(
    ("toml", "names"),
    [
        ('backend = "voyage"', "embed.api_key"),
        ('backend = "ollama"', "embed.model"),
        ('backend = "custom"\nmodel = "m"', "embed.base_url"),
        ('backend = "custom"\nmodel = "m"\nbase_url = "box.lan:11434"', "embed.base_url"),
        ('backend = "custom"\nmodel = "m"\nbase_url = "https://ada:HUSH@box.lan/v1"', "embed.base_url"),
        ('backend = "custom"\nmodel = "m"\nbase_url = "https://box.lan/v1?key=HUSH"', "embed.base_url"),
        ('backend = "custom"\nmodel = "m"\nbase_url = "https://box.lan:x/v1"', "embed.base_url"),
        ('backend = "custom"\nmodel = "m"\nbase_url = "http://example.com/v1"\napi_key = "HUSH"', "embed.base_url"),
        ('backend = "ollama"\nmodel = "m"\ndimensions = "many"', "embed.dimensions"),
        ('backend = "ollama"\nmodel = "m"\ndimensions = true', "embed.dimensions"),
        ('backend = "ollama"\nmodel = "m"\ndimensions = 0', "embed.dimensions"),
    ],
)
def test_what_is_wrong_in_the_config_is_said_by_its_key(tmp_path: Path, toml: str, names: str) -> None:
    (config := tmp_path / "config.toml").write_text(f"[embed]\n{toml}\n")
    with pytest.raises(EmbedderConfigError, match=re.escape(names)) as said:
        resolve_embedder(config)
    assert "HUSH" not in str(said.value)


@pytest.mark.parametrize("length", ["512", '"512"', '" 512 "'])
def test_a_length_that_the_old_release_wrote_as_text_is_read(tmp_path: Path, length: str) -> None:
    config = tmp_path / "config.toml"
    config.write_text(f'[embed]\nbackend = "ollama"\nmodel = "m"\ndimensions = {length}\nquery_prefix = "q: "\n')
    embedder = resolve_embedder(config)
    assert embedder is not None and embedder.identity.endswith('/v1 {"dimensions": 512, "model": "m"}')


def test_a_key_is_looked_up_when_it_is_needed_and_anew_when_it_was_turned_down(
    server: EmbeddingServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fresh(server)
    (tmp_path / "key").write_text("from-a-file\n")
    monkeypatch.setenv("SOME_KEY", "from-the-environment")
    for said, shown in (
        ({"api_key": f"file:{tmp_path}/key"}, "from-a-file"),
        ({"api_key": "env:SOME_KEY"}, "from-the-environment"),
        ({"api_key_command": f"echo asked >> {tmp_path}/ran; echo from-a-command"}, "from-a-command"),
    ):
        embedder = _remote(server, "openai", **{"api_key": "", **said})
        assert not (tmp_path / "ran").exists()
        embedder.embed(["x"])
        embedder.embed(["x"])
        assert server.asked[-1][1]["Authorization"] == f"Bearer {shown}"
    assert (tmp_path / "ran").read_text() == "asked\n"

    server.answers = lambda _nr, _asked: (401, {}, b"")
    with pytest.raises(EmbedderConfigError, match="embed.api_key"):
        embedder.embed(["x"])
    server.answers = lambda _nr, _asked: None
    embedder.embed(["x"])
    assert (tmp_path / "ran").read_text() == "asked\nasked\n"

    for said, why in (
        ({"api_key": "env:NO_SUCH"}, "NO_SUCH is not set"),
        ({"api_key": f"file:{tmp_path}/none"}, "No such file"),
        ({"api_key_command": "echo HUSH >&2; exit 3"}, "embed.api_key_command failed"),
        ({"api_key": "HU SH"}, "embed.api_key has a space"),
    ):
        with pytest.raises(EmbedderConfigError, match=why) as wrong:
            _remote(server, **{"api_key": "", **said}).embed(["x"])
        assert "HU" not in str(wrong.value)


# What a server may answer with that is no good answer; most of it quotes what it was sent.
_SECRET = "s3cret-k3y"
_PRIVATE = "what ada said of bob"


def _rows(asked: dict[str, Any], rows: list[Any], **more: Any) -> bytes:
    return json.dumps({"data": [{"index": nr, "embedding": row} for nr, row in enumerate(rows)], **more}).encode()


_ANSWERS: dict[str, Callable[[EmbeddingServer, dict[str, Any]], tuple[int, dict[str, str], bytes]]] = {
    **{f"HTTP {code}": lambda s, a, code=code: (code, {}, _ECHO) for code in (301, 400, 401, 403, 404, 413, 422, 500)},
    **{f"HTTP {code}": lambda s, a, code=code: (code, {}, _ECHO) for code in (402, 429, 502, 503, 504)},
    "hangs up": lambda s, a: (0, {}, b""),
    "a page": lambda s, a: (200, {}, _ECHO),
    "no rows": lambda s, a: (200, {}, b'{"data": []}'),
    "a list": lambda s, a: (200, {}, b"[1, 2]"),
    "nested": lambda s, a: (200, {}, b"[" * 60_000),
    "text for vectors": lambda s, a: (200, {}, _rows(a, [_PRIVATE for _ in a["input"]])),
    "one too few": lambda s, a: (200, {}, _rows(a, [s.vector(t) for t in a["input"]][1:])),
    "one too many": lambda s, a: (200, {}, _rows(a, [s.vector(t) for t in [*a["input"], "more"]])),
    "one twice": lambda s, a: (200, {}, s.good(a).replace(b'"index": 0', b'"index": 1')),
    "another length": lambda s, a: (200, {}, _rows(a, [s.vector(t)[:5] for t in a["input"]])),
    "uneven": lambda s, a: (200, {}, _rows(a, [s.vector(t)[: 8 - (nr == 0)] for nr, t in enumerate(a["input"])])),
    "empty vectors": lambda s, a: (200, {}, _rows(a, [[] for _ in a["input"]])),
    "zeros": lambda s, a: (200, {}, _rows(a, [[0.0] * 8 for _ in a["input"]])),
    "no numbers": lambda s, a: (200, {}, _rows(a, [[float("nan")] * 8 for _ in a["input"]])),
    "too large": lambda s, a: (200, {}, _rows(a, [[1e39] * 8 for _ in a["input"]])),
    "endless": lambda s, a: (200, {}, _rows(a, [s.vector(t) for t in a["input"]], pad="x" * 3_000_000)),
    "packed": lambda s, a: (200, {"Content-Encoding": "gzip"}, gzip.compress(s.good(a))),
}
_ECHO = f"Incorrect API key {_SECRET}: cannot embed '{_PRIVATE}'".encode()


@settings(max_examples=120, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    after=st.integers(0, 3),
    then=st.lists(st.sampled_from(sorted(_ANSWERS)), min_size=1, max_size=4),
    batch=st.integers(1, 4),
)
def test_whatever_is_answered_only_what_is_right_is_kept_and_no_message_quotes_anything(
    server: EmbeddingServer, after: int, then: list[str], batch: int
) -> None:
    """The store has for a text what the server gave for that text, or nothing; and no message, nor the exception that
    is behind it, has a text, the key, or a word of the answer. Where it goes well again, so do the vectors."""
    private = [f"{_PRIVATE} on day {nr}" for nr in range(5)]
    bad = iter(then)

    def answers(nr: int, asked: dict[str, Any]) -> tuple[int, dict[str, str], bytes] | None:
        if nr <= after or (how := next(bad, None)) is None:
            return None
        return _ANSWERS[how](server, asked)

    _fresh(server, answers)
    with tempfile.TemporaryDirectory(prefix="siftd_answers_") as tmp:
        embedder = _remote(server, api_key=_SECRET, dimensions=8)
        store = VectorStore(Path(tmp) / "vectors", embedder)
        embedder.batch = batch
        (making := Making(store)).make(private)
        for word in (_SECRET, "s3cret", _PRIVATE, "ada", "Incorrect"):
            assert word not in f"{making.why} {making.old_vectors_note}"
        lacks = store.missing(private)
        assert making.made == len(private) - len(lacks) and (making.why or making.refused or not lacks)
        _assert_as_given(store, [text for text in private if text not in lacks], server)
        event(str(making.why).split(" 127.0.0.1 ")[-1])

        _fresh(server)
        again = Making(VectorStore(Path(tmp) / "vectors", _remote(server, api_key=_SECRET, dimensions=8)))
        again.make(private)
        assert again.why is None and server.paid == Counter(lacks)
        _assert_as_given(store, private, server)


def _assert_as_given(store: VectorStore, texts: Sequence[str], server: EmbeddingServer) -> None:
    index = SearchIndex.ensure_schema(sqlite3.connect(":memory:"))
    for text in texts:
        index.put(text, [Unit("u", text)], [Chunk(text, ("u",))])
    index.embed_missing(store, max_texts=0)
    held = doc_vectors(index, store)
    assert held.ids == sorted(texts)
    for text, vector in zip(held.ids, held.vectors, strict=True):
        np.testing.assert_allclose(vector, server.vector(text), atol=1e-6)


@pytest.mark.parametrize(
    ("how", "kind", "says", "requests"),
    [
        ("HTTP 401", EmbedderConfigError, "m at 127.0.0.1 does not take the key: see embed.api_key (HTTP 401)", 1),
        ("HTTP 404", EmbedderConfigError, "m at 127.0.0.1 refuses what siftd asks (HTTP 404): see embed.model", 2),
        ("HTTP 429", EmbedderUnavailable, "m at 127.0.0.1 wants to be paid, or asked less (HTTP 429)", 4),
        ("HTTP 503", EmbedderUnavailable, "m at 127.0.0.1 fails (HTTP 503)", 4),
        ("HTTP 500", EmbedderUnavailable, "m at 127.0.0.1 has an error of its own (HTTP 500)", 4),
        ("hangs up", EmbedderUnavailable, "m at 127.0.0.1 does not answer (RemoteProtocolError)", 4),
        ("one too few", EmbedderUnavailable, "m at 127.0.0.1 answers with 1 vectors for 2 texts", 1),
        ("another length", EmbedderConfigError, "gives vectors of 5 numbers and not of 8: see embed.dimensions", 1),
        ("zeros", EmbedderUnavailable, "m at 127.0.0.1 gives empty vectors", 2),
        ("endless", EmbedderUnavailable, "m at 127.0.0.1 answers with far more than the vectors it was asked for", 1),
    ],
)
def test_what_goes_wrong_is_tried_a_little_and_said_in_words_of_siftd_s_own(
    server: EmbeddingServer, how: str, kind: type[Exception], says: str, requests: int
) -> None:
    _fresh(server, lambda _nr, asked: _ANSWERS[how](server, asked))
    embedder = _remote(server, dimensions=8)
    with pytest.raises(kind, match=re.escape(says)):
        embedder.embed(["one", "two"])
    assert len(server.asked) == requests
    if kind is EmbedderUnavailable:  # and no search in the next seconds waits for the same
        with pytest.raises(EmbedderUnavailable, match=re.escape(says)):
            embedder.embed(["three"], "query")
        assert len(server.asked) == requests


def test_no_proxy_stands_between_siftd_and_this_machine(
    server: EmbeddingServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fresh(server)
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{free_port()}")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    assert _remote(server).embed(["x"]).shape == (1, 8)
    with pytest.raises(EmbedderUnavailable):
        _remote(server, base_url=f"http://0.0.0.0:{server.port}/v1").embed(["x"])


@pytest.mark.parametrize(
    ("host", "near"),
    [
        *((host, True) for host in ("localhost", "127.0.0.1", "[::1]", "10.0.0.4", "192.168.1.4", "172.16.0.1")),
        *((host, True) for host in ("100.101.102.103", "[fd00::4]", "gpu", "box.lan", "gpu.local", "gpu.home.arpa")),
        *((host, False) for host in ("34.120.0.7", "[2600::7]", "172.32.0.1", "example.com", "box.lan.example.com")),
    ],
)
def test_no_key_goes_over_the_internet_in_clear(host: str, near: bool) -> None:
    """Whoever asks for no key, as an Ollama on another machine does, goes on being asked, and it is said that what is
    sent can be read on the way."""
    for keyed in ({"api_key": "HUSH"}, {"api_key_command": "echo HUSH"}):
        there = {"backend": "custom", "model": "m", **keyed}
        safe = RemoteEmbedder.from_settings(EmbedderSettings(base_url=f"https://{host}", **there))
        assert "http://" not in str(sent_to(safe))
        try:
            RemoteEmbedder.from_settings(EmbedderSettings(base_url=f"http://{host}/v1", **there))
        except EmbedderConfigError as exc:
            assert not near and "HUSH" not in str(exc) and "embed.api_key" in str(exc)
        else:
            assert near
    embedder = _of_custom(f"http://{host}")
    assert embedder.sends_to is None or "over http://, where everybody on the way" in str(sent_to(embedder))


@pytest.mark.parametrize("thing", ["{},", "[],", '{"a":1},', '"a",', "0.5,", "1,", "[[]],"])
@pytest.mark.parametrize("many", ["as fit", "as there are numbers"])
def test_an_answer_takes_no_more_memory_than_the_vectors_would(server: EmbeddingServer, thing: str, many: str) -> None:
    """The bytes say little of it: an empty object is three, and takes over twenty times that."""
    texts = [f"text {nr}" for nr in range(16)]
    numbers = len(texts) * 8192  # of a model that nobody knows the length of
    times = (numbers * 48) // len(thing) if many == "as fit" else numbers
    full = b'{"data": [' + (thing * times)[:-1].encode() + b"]}"
    _fresh(server, lambda _nr, _asked: (200, {}, full))
    embedder = _remote(server)
    tracemalloc.start()
    try:
        with pytest.raises(EmbedderUnavailable, match="answers with"):
            embedder.embed(texts)
        assert tracemalloc.get_traced_memory()[1] < 3 * len(full) + 100 * numbers
    finally:
        tracemalloc.stop()


def test_a_full_answer_is_read_however_it_is_written(server: EmbeddingServer) -> None:
    """With a line for each number, as Google writes them, and more said of each row than anybody needs."""

    def wordy(_nr: int, asked: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        said = json.loads(server.good(asked))
        said["data"] = [{"object": "embedding", "meta": {"tokens": [1, 2]}, **row} for row in said["data"]]
        return 200, {}, json.dumps({**said, "usage": {"total_tokens": 5}}, indent=2).encode()

    _fresh(server, wordy)
    server.dimension = 3072
    texts = [f"text {nr}" for nr in range(64)]
    vectors = _remote(server, "gemini", model="gemini-embedding-001").embed(texts)
    np.testing.assert_allclose(vectors[7], server.vector(texts[7]), rtol=1e-6)


def test_nobody_answers_where_nothing_runs() -> None:
    with pytest.raises(EmbedderUnavailable, match=re.escape("m at 127.0.0.1 does not answer (ConnectError)")):
        _of_custom(f"http://127.0.0.1:{free_port()}/v1").embed(["x"])


def test_siftd_waits_as_long_as_it_is_told_to_but_not_all_day(server: EmbeddingServer) -> None:
    slept: list[float] = []
    soon = email.utils.format_datetime(datetime.now(UTC) + timedelta(seconds=30), usegmt=True)
    for after, role, waits in (("7", "document", True), (soon, "document", True), ("3600", "document", False)):
        _fresh(server, lambda nr, _asked, after=after: (429, {"Retry-After": after}, b"") if nr == 1 else None)
        slept.clear()
        with patch("siftd.index.embedder.time.sleep", slept.append):
            if waits:
                assert _remote(server).embed(["x"], role).shape == (1, 8)
                assert len(slept) == 1 and 0 < slept[0] <= 30
            else:
                with pytest.raises(EmbedderUnavailable, match="HTTP 429"):
                    _remote(server).embed(["x"], role)
                assert slept == []


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    lengths=st.lists(st.integers(1, 4000), min_size=1, max_size=12),
    poison=st.sets(st.integers(0, 11), max_size=2),
    takes=st.integers(200, 3000),
    status=st.sampled_from([400, 413, 500]),
)
def test_a_text_that_is_too_long_or_refused_costs_no_other_its_vector(
    server: EmbeddingServer, lengths: list[int], poison: set[int], takes: int, status: int
) -> None:
    """A model takes so many characters in a request, and says no more than that this was too many. Every text has a
    vector in the end, a long one that of its beginning, but one that is refused at any length: that is said once."""
    texts = [f"{'poison' if nr in poison else 'text'} {nr} ".ljust(length, ".") for nr, length in enumerate(lengths)]

    def answers(_nr: int, asked: dict[str, Any]) -> tuple[int, dict[str, str], bytes] | None:
        no = sum(map(len, asked["input"])) > takes or any(text.startswith("poison") for text in asked["input"])
        return (status, {}, _ECHO) if no else None

    _fresh(server, answers)
    with tempfile.TemporaryDirectory(prefix="siftd_long_") as tmp:
        store = VectorStore(Path(tmp), _remote(server))
        (making := Making(store)).make(texts)
        refused = {text for text in texts if text.startswith("poison")}
        assert making.why is None and set(store.missing(texts)) == refused
        assert making.refused == {chunk_key(text) for text in refused} and making.newly_refused == len(refused)
        whole = [text for text in texts if len(text) <= takes and text not in refused]
        assert all(server.paid[text] == 1 for text in whole)
        _assert_as_given(store, whole, server)

        _fresh(server, answers)
        Making(store, refused=making.refused).make(texts)
        assert server.asked == []


def _conversations(root: Path, server: EmbeddingServer, count: int = 7) -> Callable[..., RebuildResult]:
    """An archive of ``count`` conversations with a text each, and what makes or updates its index."""
    vault = Vault(root / "vault", "bench")
    for nr in range(count):
        at, ts = root / "logs" / f"{nr}.jsonl", f"2026-02-0{nr + 1}T10:00:00Z"
        log = _write_vault_cc_log(at, f"s-{nr}", workspace="/work/a", topic=f"lantern {nr}", ts=ts)
        capture_source(vault, claude_code.HARNESS, log, force=True)

    def run(make: Callable[..., RebuildResult] = update_index, **more: Any) -> RebuildResult:
        embedder = _remote(server)
        embedder.batch = 2
        return make(
            **{
                "index_path": root / "index.db",
                "vault_dir": root / "vault",
                "vectors_dir": root / "vectors",
                "embedder": embedder,
                "device": "bench",
                **more,
            }
        )

    return run


def _made(server: EmbeddingServer) -> dict[str, int]:
    """How often each text of a conversation was paid for."""
    return {text: times for text, times in server.paid.items() if "Investigate" in text}


@pytest.mark.parametrize("stop", ["HTTP 503", "HTTP 401", "hangs up", "one too few"])
@pytest.mark.parametrize("good", range(5))  # seven texts, two at a time: four answers
@pytest.mark.parametrize("long", [False, True])
def test_a_run_that_a_server_leaves_halfway_is_finished_by_the_next_and_no_text_is_paid_for_twice(
    server: EmbeddingServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, good: int, stop: str, long: bool
) -> None:
    """The index is made with the vectors there are, search goes by words and says why, and each run after that asks for
    the rest and nothing else; once, also where that takes so ``long`` that the index gets them a portion at a time."""
    if long:
        monkeypatch.setattr(Making, "LONG", 0.0)
        monkeypatch.setattr(Making, "PORTION", 0.0)
    run = _conversations(tmp_path, server)
    _fresh(server, lambda nr, asked: _ANSWERS[stop](server, asked) if nr > good else None)

    def search() -> dict[str, Any]:
        where = {"vectors_dir": tmp_path / "vectors", "embedder": _remote(server)}
        return search_index(tmp_path / "index.db", "lantern", **where)

    made, tries = min(2 * good, 7), 4 if stop in ("HTTP 503", "hangs up") else 1  # where waiting may help
    first = run()
    assert len(server.asked) == min(good + tries, 4 if made == 7 else 8)
    assert (first.sessions_indexed, first.vectors_embedded, first.without_vectors) == (7, made, 7 - made)
    assert (first.vectors_stopped is None) == (made == 7)
    if good:
        found = search()
        assert (found["mode"], found["result_count"]) == ("fts", 7) and "m at 127.0.0.1 " in found["by_words_as"]
    asked, stood = len(server.asked), (tmp_path / "index.db").read_bytes()
    again = run()  # as a server's own ingest does every five minutes
    assert (again.vectors_embedded, again.vectors_stopped) == (0, first.vectors_stopped)
    assert len(server.asked) - asked == (tries if made < 7 else 0) and (tmp_path / "index.db").read_bytes() == stood

    server.answers = lambda _nr, _asked: None
    last = run()
    assert (last.vectors_embedded, last.vectors_stopped, last.without_vectors) == (7 - made, None, 0)
    assert (last.atlas_status, last.chunks_with_vectors) == ("ready", 7)
    assert len(_made(server)) == 7 and {*_made(server).values()} == {1}
    assert (found := search())["mode"] == "hybrid" and "by_words_as" not in found


@pytest.mark.parametrize("good", range(1, 5))
def test_a_run_that_is_ended_itself_loses_nothing_that_was_answered(
    server: EmbeddingServer, tmp_path: Path, good: int
) -> None:
    run, add, added = _conversations(tmp_path, server), VectorStore.add, []
    _fresh(server)

    def ending(self: VectorStore, texts: Sequence[str], vectors: Any) -> int:
        added.append(add(self, texts, vectors))
        if len(added) == good:
            raise KeyboardInterrupt
        return added[-1]

    with patch.object(VectorStore, "add", ending), pytest.raises(KeyboardInterrupt):
        run()
    assert not (tmp_path / "index.db").exists()
    last = run()
    assert (last.vectors_embedded, last.vectors_stopped, last.without_vectors) == (7 - sum(added), None, 0)
    assert len(_made(server)) == 7 and {*_made(server).values()} == {1}


def test_two_runs_at_once_share_the_work(server: EmbeddingServer, tmp_path: Path) -> None:
    _fresh(server, lambda _nr, _asked: time.sleep(0.01))
    makings = []
    for _ in range(3):
        embedder = _remote(server)
        embedder.batch = 2
        makings.append(Making(VectorStore(tmp_path / "vectors", embedder)))
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(lambda making: making.make(TEXTS), makings))
    assert server.paid == Counter(TEXTS) and sum(making.made for making in makings) == len(TEXTS)


def test_a_server_that_makes_vectors_beside_its_updates_pays_for_no_text_twice(
    server: EmbeddingServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One run makes all that waits, and beside it updates come and go, each with a new conversation of its own: both
    see what lacks a vector, and one of them asks for it."""
    monkeypatch.setattr(Making, "LONG", 0.0)
    monkeypatch.setattr(Making, "PORTION", 0.0)
    _fresh(server, lambda _nr, _asked: time.sleep(0.02))
    run, vault = _conversations(tmp_path, server, count=9), Vault(tmp_path / "vault", "bench")
    run(embed_new=False)
    with ThreadPoolExecutor(1) as other:
        rest = other.submit(run)
        for nr in range(6):
            log = tmp_path / "logs" / f"later-{nr}.jsonl"
            ts = f"2026-03-0{nr + 1}T10:00:00Z"
            _write_vault_cc_log(log, f"later-{nr}", workspace="/work/b", topic=f"later {nr}", ts=ts)
            capture_source(vault, claude_code.HARNESS, log, force=True)
            assert run(survey=False).sessions_indexed == 10 + nr
        assert rest.result(timeout=60).vectors_stopped is None
    last = run()
    assert (last.sessions_indexed, last.without_vectors, last.chunks_with_vectors) == (15, 0, 15)
    assert len(_made(server)) == 15 and {*_made(server).values()} == {1}


def test_who_makes_what_waits_leaves_a_whole_index_to_others(
    server: EmbeddingServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """So much comes in meanwhile that the index has to be made anew: on a server its update does that, and a second one
    beside it would take as much of the disk again. This one ends, and says that some wait for the next."""
    monkeypatch.setattr(Making, "LONG", 0.0)
    monkeypatch.setattr(Making, "PORTION", 0.0)
    monkeypatch.setattr("siftd.index.update.MOST_IN_PLACE", 2)
    run, vault = _conversations(tmp_path, server, count=4), Vault(tmp_path / "vault", "bench")
    monkeypatch.setattr("siftd.index.rebuild.rebuild_index", whole := Mock(side_effect=rebuild_index))
    run(embed_new=False)

    def push(nr: int, _asked: dict[str, Any]) -> None:
        for late in range(3) if nr == 1 else ():
            log, ts = tmp_path / "logs" / f"late-{late}.jsonl", f"2026-03-0{late + 1}T10:00:00Z"
            _write_vault_cc_log(log, f"late-{late}", workspace="/work/b", topic=f"late {late}", ts=ts)
            capture_source(vault, claude_code.HARNESS, log, force=True)

    _fresh(server, push)
    whole.reset_mock()
    left = run()
    assert (left.sessions_indexed, left.without_vectors, left.vectors_stopped, whole.call_count) == (4, 4, None, 0)
    last = run()
    assert (last.sessions_indexed, last.without_vectors, last.atlas_status, whole.call_count) == (7, 0, "ready", 1)
    assert len(_made(server)) == 7 and {*_made(server).values()} == {1}


def test_new_text_is_paid_for_and_what_was_said_before_is_not(server: EmbeddingServer, tmp_path: Path) -> None:
    """An update asks for the new conversation alone, and so does a rebuild, for which nothing is new. A text that got
    no vector is asked for once, until the index is made anew."""
    _fresh(server, lambda _nr, asked: (400, {}, _ECHO) if any("poison" in text for text in asked["input"]) else None)
    run = _conversations(tmp_path, server, count=3)
    assert run().vectors_embedded == 3
    for topic, made, refused in (("novelty", 1, 0), ("poison", 0, 1)):
        log, ts = tmp_path / "logs" / f"{topic}.jsonl", f"2026-03-0{made + 1}T10:00:00Z"
        _write_vault_cc_log(log, topic, workspace="/work/b", topic=topic, ts=ts)
        capture_source(Vault(tmp_path / "vault", "bench"), claude_code.HARNESS, log, force=True)
        done = run()
        assert (done.vectors_embedded, done.texts_refused, done.without_vectors) == (made, refused, 0)
        assert done.vectors_stopped is None
        asked = len(server.asked)
        assert run().texts_refused == 0 and len(server.asked) == asked
    done = run(rebuild_index)
    assert (done.vectors_embedded, done.texts_refused) == (0, 1)
    assert len(_made(server)) == 4 and {*_made(server).values()} == {1}
