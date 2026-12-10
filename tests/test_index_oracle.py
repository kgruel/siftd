"""Hypothesis Nuke-the-Index stateful oracle: delete index.db, rebuild, assert bit-identical state & queries."""

from __future__ import annotations

import hashlib
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
from harnesslog.tree import ContentBlock, Conversation, Prompt, Response, ToolCall, Usage
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, precondition, rule

from siftd.annotations import append_annotation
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
    list_tags,
    list_workspaces,
    search_index,
)
from siftd.index.schema import open_index_ro
from siftd.legacy.reader import LegacySession, LegacyTag

_SIFTD_TABLES = (
    "workspaces",
    "sessions",
    "session_links",
    "session_aliases",
    "session_owners",
    "session_economy",
    "session_model_usage",
    "session_tools",
    "session_tool_tags",
    "session_attributes",
    "session_files",
    "turn_metrics",
    "events",
    "event_content",
    "session_tags",
    "index_meta",
)


class _DeterministicEmbedder:
    dim = 12
    identity = "oracle-embed-v1"

    def embed(self, texts: list[str], purpose: str = "document") -> np.ndarray:
        del purpose
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            for w in re.findall(r"[a-z0-9_]+", text.lower()) or ["empty"]:
                d = hashlib.sha256(w.encode("utf-8")).digest()
                out[i, d[0] % self.dim] += 1.0 if (d[1] & 1) == 0 else -1.0
            norm = float(np.linalg.norm(out[i]))
            if norm > 0:
                out[i] /= norm
            else:
                out[i, 0] = 1.0
        return out


def _dump_tables(index_path: Path, tables: tuple[str, ...]) -> dict[str, list[tuple[Any, ...]]]:
    conn = open_index_ro(index_path)
    try:
        out: dict[str, list[tuple[Any, ...]]] = {}
        for tbl in tables:
            rows = [tuple(r) for r in conn.execute(f"SELECT * FROM {tbl}").fetchall()]
            out[tbl] = sorted(rows, key=lambda r: tuple("" if v is None else str(v) for v in r))
        return out
    finally:
        conn.close()


def _snapshot_queries(index_path: Path, sample_sid: str | None) -> dict[str, Any]:
    vis = frozenset({"opening", "harness", "lineage", "timing", "economy"})
    snap: dict[str, Any] = {
        "list": list_conversations(index_path, n=0, visible=vis),
        "stats": {k: v for k, v in get_stats(index_path).items() if k != "db_size_bytes"},
        "economy": get_stats_economy(index_path),
        "tags": list_tags(index_path, visible=frozenset({"activity"})),
        "workspaces": list_workspaces(index_path),
        "search": search_index(index_path, "topic", mode="fts"),
    }
    if sample_sid is not None:
        snap["detail"] = get_conversation_detail(
            index_path, sample_sid, visible=frozenset({"metrics", "lineage"}), include_tool_content=True
        )
        snap["files"] = get_conversation_files(index_path, sample_sid)
    return snap


def _make_legacy_session(idx: int, ws: str, owner: str, cmd: str, topic: str) -> LegacySession:
    day = 1 + (idx % 20)
    st_at = f"2026-04-{day:02d}T10:{idx % 60:02d}:00Z"
    en_at = f"2026-04-{day:02d}T10:{idx % 60:02d}:30Z"
    ext = f"claude_code::oracle-{idx}"
    conv = Conversation(
        harness="claude_code",
        external_id=ext,
        workspace_path=ws,
        started_at=st_at,
        ended_at=en_at,
        prompts=[
            Prompt(
                external_id=f"p-{idx}",
                timestamp=st_at,
                content=[ContentBlock("text", {"text": f"Investigate topic {topic} session {idx}"})],
                responses=[
                    Response(
                        external_id=f"r-{idx}",
                        timestamp=en_at,
                        model="claude-sonnet-4-5-20250929",
                        provider="anthropic",
                        usage=Usage(input_tokens=400 + idx * 10, output_tokens=100 + idx),
                        attributes={"cache_read_input_tokens": "200"},
                        content=[ContentBlock("text", {"text": f"Resolved topic {topic} for session {idx}"})],
                        tool_calls=[
                            ToolCall(
                                tool_name="file.read",
                                external_id=f"tc-f-{idx}",
                                timestamp=st_at,
                                input={"file_path": f"{ws}/mod.py"},
                                status="success",
                            ),
                            ToolCall(
                                tool_name="shell.execute",
                                external_id=f"tc-s-{idx}",
                                timestamp=en_at,
                                input={"command": cmd},
                                status="success",
                            ),
                        ],
                    )
                ],
            )
        ],
    )
    return LegacySession(
        legacy_id=f"01ORC{idx:021d}",
        harness="claude_code",
        harness_source="anthropic",
        conversation=conv,
        owners=(owner,),
        user_tags=(LegacyTag(name="seed", applied_at=st_at),),
    )


class NukeIndexMachine(RuleBasedStateMachine):
    """Stateful oracle asserting Nuke-the-Index rebuilds reproduce identical DB rows & queries."""

    def __init__(self) -> None:
        super().__init__()
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.index_path = root / "index.db"
        self.ann_dir = root / "annotations"
        self.legacy_db = root / "legacy.db"
        self.legacy_db.write_bytes(b"stub")
        self.sessions: list[LegacySession] = []
        self.sids: list[str] = []
        self.crefs: list[str] = []
        self.next_idx = 0
        self.dirty = True

    def teardown(self) -> None:
        self._tmp.cleanup()

    def _rebuild(self) -> None:
        with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(self.sessions)):
            rebuild_index(
                index_path=self.index_path, annotations_dir=self.ann_dir, legacy_db=self.legacy_db, build_atlas=False
            )
        self.dirty = False

    @initialize()
    def seed_initial(self) -> None:
        for ws, owner, cmd, topic in (
            ("/work/one", "alice", "pytest -q", "sqlite"),
            ("/work/two", "bob", "git status", "atlas"),
        ):
            ls = _make_legacy_session(self.next_idx, ws, owner, cmd, topic)
            self.next_idx += 1
            self.sessions.append(ls)
            cref = session_ref("claude_code", canonical_sid("claude_code", ls.conversation.external_id))
            self.crefs.append(cref)
            self.sids.append(session_id(cref))
        self._rebuild()

    @rule(
        ws=st.sampled_from(["/work/one", "/work/two", "/work/three"]),
        owner=st.sampled_from(["alice", "bob"]),
        cmd=st.sampled_from(["pytest -q", "ruff check src", "git diff"]),
        topic=st.sampled_from(["sqlite", "atlas", "vectors", "pricing"]),
    )
    def add_session_and_rebuild(self, ws: str, owner: str, cmd: str, topic: str) -> None:
        ls = _make_legacy_session(self.next_idx, ws, owner, cmd, topic)
        self.next_idx += 1
        self.sessions.append(ls)
        cref = session_ref("claude_code", canonical_sid("claude_code", ls.conversation.external_id))
        self.crefs.append(cref)
        self.sids.append(session_id(cref))
        self._rebuild()

    @rule(
        target_idx=st.integers(min_value=0, max_value=20),
        tag=st.sampled_from(["bug", "perf", "review", "ship", "seed"]),
        device=st.sampled_from(["dev-a", "dev-b"]),
        action=st.sampled_from(["apply", "remove"]),
    )
    def mutate_live_tag(self, target_idx: int, tag: str, device: str, action: str) -> None:
        sid = self.sids[target_idx % len(self.sids)]
        apply_tag_mutation(
            index_path=self.index_path,
            annotations_dir=self.ann_dir,
            device=device,
            actor=f"user-{device}",
            action=action,
            entity_id=sid,
            tags=[tag],
        )

    @rule(
        target_idx=st.integers(min_value=0, max_value=20),
        tag=st.sampled_from(["remote-a", "remote-b", "bug"]),
        state=st.sampled_from(["present", "absent"]),
    )
    def append_synced_annotation_and_rebuild(self, target_idx: int, tag: str, state: str) -> None:
        cref = self.crefs[target_idx % len(self.crefs)]
        append_annotation(self.ann_dir, "dev-sync", target=cref, tag=tag, state=state, by="sync")  # type: ignore[arg-type]
        self._rebuild()

    @precondition(lambda self: not self.dirty and self.index_path.is_file())
    @rule()
    def nuke_index_and_verify_bit_identical(self) -> None:
        sample = self.sids[0]
        before_tables = _dump_tables(self.index_path, _SIFTD_TABLES)
        before_queries = _snapshot_queries(self.index_path, sample)

        # Nuke index.db completely and rebuild purely from durable inputs
        self.index_path.unlink()
        self._rebuild()

        after_tables = _dump_tables(self.index_path, _SIFTD_TABLES)
        after_queries = _snapshot_queries(self.index_path, sample)
        assert after_tables == before_tables
        assert after_queries == before_queries

    @invariant()
    def live_index_is_always_clean_sqlite(self) -> None:
        if self.index_path.is_file():
            conn = open_index_ro(self.index_path)
            try:
                assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            finally:
                conn.close()


TestNukeIndexOracle = NukeIndexMachine.TestCase
TestNukeIndexOracle.settings = settings(max_examples=10, stateful_step_count=10, deadline=None)


def test_nuke_index_with_vectors_and_atlas_bit_identical(tmp_path: Path) -> None:
    """Nuking index.db with cached vectors reproduces bit-identical atlas_cache + atlas/related payloads."""
    legacy_db = tmp_path / "legacy.db"
    legacy_db.write_bytes(b"stub")
    ann_dir = tmp_path / "annotations"
    vec_dir = tmp_path / "vectors"
    idx = tmp_path / "index.db"
    embedder = _DeterministicEmbedder()
    sessions = [
        _make_legacy_session(i, f"/work/w{i % 3}", "alice", "pytest -q", f"concept_{i} domain_{i % 3}")
        for i in range(6)
    ]

    with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions)):
        rebuild_index(
            index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, vectors_dir=vec_dir, embedder=embedder
        )

    tables = (*_SIFTD_TABLES, "atlas_cache")
    dump1 = _dump_tables(idx, tables)
    atlas1 = get_atlas(idx)
    sid0 = session_id(session_ref("claude_code", canonical_sid("claude_code", sessions[0].conversation.external_id)))
    rel1 = get_related(idx, sid0)

    # Nuke index.db completely and rebuild cold
    idx.unlink()
    with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions)):
        rebuild_index(
            index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, vectors_dir=vec_dir, embedder=embedder
        )

    assert _dump_tables(idx, tables) == dump1
    assert get_atlas(idx) == atlas1
    assert get_related(idx, sid0) == rel1
    assert (
        sqlite3.connect(f"file:{idx}?mode=ro", uri=True).execute("PRAGMA journal_mode").fetchone()[0].lower()
        == "delete"
    )
