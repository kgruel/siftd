"""Stage 0 core contract tests (IDs, annotations, pricing, disposable index schema & swap)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from ftsvec import Index as SearchIndex
from harnesslog import SessionKey
from hypothesis import given, settings
from hypothesis import strategies as st

from siftd.annotations import (
    AnnotationEvent,
    append_annotation,
    effective_tags_by_session,
    fold_annotations,
    format_utc_instant,
    read_annotations,
)
from siftd.ids import (
    annotation_edge_ref,
    canonical_sid,
    capture_address_ref,
    event_id,
    is_safe_id,
    parse_session_ref,
    session_id,
    session_ref,
    workspace_id,
)
from siftd.index.schema import (
    INDEX_SCHEMA_VERSION,
    finalize_and_swap_index,
    open_index_ro,
    open_index_rw,
    open_staging_index,
    read_schema_version,
)
from siftd.pricing import PriceEntry, PricingTable, compute_cost, load_pricing_reference

_HARNESS_ST = st.sampled_from(
    [
        "claude_code",
        "codex_cli",
        "pi_agent",
        "antigravity_cli",
        "aider",
        "opencode",
        "vscode",
        "copilot_cli",
        "gemini_cli",
    ]
)
_SID_ST = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_.", min_size=1, max_size=40)
_TAG_ST = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_:", min_size=1, max_size=24)
_ACTOR_ST = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_", min_size=1, max_size=16)


@given(harness=_HARNESS_ST, sid=_SID_ST)
@settings(max_examples=100)
def test_session_id_is_deterministic_url_safe_and_slash_free(harness: str, sid: str) -> None:
    ref = session_ref(harness, sid)
    assert parse_session_ref(ref) == (harness, sid)
    sid_val = session_id(ref)
    assert sid_val == session_id(ref)
    assert sid_val.startswith("s_") and len(sid_val) == 26
    assert "/" not in sid_val and "%" not in sid_val and is_safe_id(sid_val)


def test_canonical_sid_aligns_claude_subagent_vault_and_legacy() -> None:
    path_key = SessionKey("claude_code", "sess-1.agent-a", "sess-1")
    from_vault = canonical_sid("claude_code", "claude_code::other::agent::x", path_key=path_key)
    from_legacy = canonical_sid("claude_code", "claude_code::sess-1::agent::agent-a")
    assert from_vault == from_legacy == "sess-1.agent-a"
    assert session_id(session_ref("claude_code", from_vault)) == session_id(session_ref("claude_code", from_legacy))


def test_canonical_sid_normalizes_aider_and_whitespace() -> None:
    aider_sid = canonical_sid("aider", "aider::f8e74e127577::2025-07-15 14:32:01")
    assert aider_sid == "f8e74e127577::2025-07-15T14:32:01"
    assert canonical_sid("aider", f"aider::{aider_sid}") == aider_sid
    assert session_ref("aider", aider_sid) == "session:aider/f8e74e127577::2025-07-15T14:32:01"

    other_sid = canonical_sid("vscode", "  vscode::my chat\t1  ")
    assert other_sid == "my%20chat%091"
    assert session_id(session_ref("vscode", other_sid)).startswith("s_")

    for bad in ("", "   ", "aider::", "aider::   "):
        with pytest.raises(ValueError):
            canonical_sid("aider", bad)


def test_event_workspace_and_sln_refs() -> None:
    ref = session_ref("codex_cli", "abc-123")
    e1 = event_id(ref, "prompt", "line:1:0")
    e2 = event_id(ref, "response", "line:1:0")
    assert e1 != e2 and e1.startswith("e_") and is_safe_id(e1)
    assert workspace_id("/home/me/proj/") == workspace_id("/home/me/proj")
    assert workspace_id("/home/me/proj").startswith("w_")
    assert annotation_edge_ref(ref, "work:review") == "edge:tagged:session:codex_cli/abc-123:work:review"
    assert capture_address_ref("laptop", "claude_code/s1", 1, 42) == "cap:laptop/claude_code/s1@1:42"


@st.composite
def _annotation_events(draw) -> list[AnnotationEvent]:
    base = datetime(2026, 12, 9, 12, 0, 0, tzinfo=UTC)
    target = session_ref(draw(_HARNESS_ST), draw(_SID_ST))
    n = draw(st.integers(min_value=0, max_value=12))
    out: list[AnnotationEvent] = []
    for _ in range(n):
        ts = format_utc_instant(base + timedelta(seconds=draw(st.integers(0, 5))))
        out.append(
            AnnotationEvent(
                target=target,
                tag=draw(_TAG_ST),
                state=draw(st.sampled_from(["present", "absent"])),
                at=ts,
                by=draw(_ACTOR_ST),
            )
        )
    return out


@given(events=_annotation_events(), perm=st.randoms())
@settings(max_examples=80)
def test_annotation_fold_is_commutative_and_idempotent(events: list[AnnotationEvent], perm) -> None:
    shuffled = list(events)
    perm.shuffle(shuffled)
    duplicated = shuffled + events
    assert fold_annotations(events) == fold_annotations(shuffled) == fold_annotations(duplicated)
    assert effective_tags_by_session(events) == effective_tags_by_session(shuffled)


def test_annotation_tie_break_add_wins_and_per_device_roundtrip(tmp_path: Path) -> None:
    target = session_ref("claude_code", "s1")
    ts = "2026-12-09T12:00:00.000000Z"
    ev_rm = append_annotation(tmp_path, "laptop", target=target, tag="pin", state="absent", by="zoe", at=ts)
    ev_add = append_annotation(tmp_path, "bench", target=target, tag="pin", state="present", by="ada", at=ts)
    assert ev_rm.edge == ev_add.edge == f"edge:tagged:{target}:pin"
    loaded = read_annotations(tmp_path)
    assert len(loaded) == 2
    effective = effective_tags_by_session(loaded)
    # On exact timestamp tie, 'present' beats 'absent' regardless of actor order
    assert effective[target]["pin"] == ev_add


def test_pricing_reference_and_resolution_rules() -> None:
    entries = load_pricing_reference()
    assert len(entries) > 0
    table = PricingTable(
        [
            PriceEntry("claude-sonnet-4-5", "anthropic", 3.0, 15.0, None, None, "ref", "2026-01-01"),
            PriceEntry("claude-sonnet-4-5", "openrouter", 3.5, 16.0, 0.35, 4.0, "ref", "2026-01-01"),
            PriceEntry("claude-sonnet-4-5", "incomplete", 3.0, None, None, None, "ref", "2026-01-01"),
        ]
    )
    # Serving provider beats maker when complete
    assert table.resolve("claude-sonnet-4-5", provider="openrouter", creator="anthropic").provider == "openrouter"  # type: ignore[union-attr]
    # Incomplete serving provider does NOT shadow maker price
    assert table.resolve("claude-sonnet-4-5", provider="incomplete", creator="anthropic").provider == "anthropic"  # type: ignore[union-attr]
    # Unknown model stays None (unpriced != $0)
    assert table.resolve("local-llama", provider="ollama", creator=None) is None
    assert compute_cost(None, input_tokens=1000, output_tokens=500).total is None

    # Cache-aware 4-component cost: Anthropic exclusive input vs OpenAI inclusive input
    anth = table.resolve("claude-sonnet-4-5", provider="anthropic", creator="anthropic")
    c_anth = compute_cost(
        anth,
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
        cache_creation_tokens=1_000_000,
        harness_source="anthropic",
    )
    assert c_anth.total == pytest.approx(3.0 + 0.3 + 3.75 + 15.0)
    assert c_anth.cache_dividend == pytest.approx(1.95)
    assert c_anth.total + c_anth.cache_dividend == pytest.approx(3 * 3.0 + 15.0)


def test_disposable_index_schema_ftsvec_and_atomic_swap(tmp_path: Path) -> None:
    live = tmp_path / "index.db"
    staged = tmp_path / "index.db.staging"

    # Initial live index (v1)
    conn_live = open_index_rw(live)
    assert read_schema_version(conn_live) == INDEX_SCHEMA_VERSION
    assert SearchIndex(conn_live).present
    conn_live.execute(
        "INSERT INTO sessions (id, canonical_ref, harness, sid, external_id, source_kind, started_at) "
        "VALUES ('s_old', 'session:claude_code/old', 'claude_code', 'old', 'claude_code::old', 'vault', "
        "'2026-12-09T00:00:00Z')"
    )
    conn_live.commit()
    conn_live.close()
    assert not Path(f"{live}-wal").exists() and not Path(f"{live}-shm").exists()

    # Hold an active read-only connection on the old inode while rebuilding & swapping
    ro_old = open_index_ro(live)
    with pytest.raises(sqlite3.OperationalError):
        ro_old.execute("DELETE FROM sessions")

    # Build fresh staging index and swap atomically with pre-swap annotation replay
    staged_conn = open_staging_index(staged)
    staged_conn.execute(
        "INSERT INTO sessions (id, canonical_ref, harness, sid, external_id, source_kind, started_at) "
        "VALUES ('s_new', 'session:claude_code/new', 'claude_code', 'new', 'claude_code::new', 'vault', "
        "'2026-12-09T01:00:00Z')"
    )

    def replay_tags(c: sqlite3.Connection) -> None:
        c.execute(
            "INSERT INTO session_tags (session_id, tag, source, applied_at, applied_by) "
            "VALUES ('s_new', 'kept', 'user', '2026-12-09T01:05:00Z', 'ada')"
        )

    finalize_and_swap_index(staged_conn, staged, live, on_before_swap=replay_tags)

    # Zero persistent WAL/SHM sidecars after swap
    assert not Path(f"{live}-wal").exists() and not Path(f"{live}-shm").exists()
    # Old reader still reads its pinned snapshot cleanly without error
    assert [r["id"] for r in ro_old.execute("SELECT id FROM sessions")] == ["s_old"]
    ro_old.close()

    # Fresh reader immediately sees the swapped index + replayed tag
    ro_new = open_index_ro(live)
    assert [r["id"] for r in ro_new.execute("SELECT id FROM sessions")] == ["s_new"]
    assert [r["tag"] for r in ro_new.execute("SELECT tag FROM session_tags")] == ["kept"]
    ro_new.close()
