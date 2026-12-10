"""Tests for ``siftd.peek`` live discovery and ``harnesslog.Follower`` tailing."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path

import pytest
from harnesslog import Cursor
from harnesslog.decoders import HARNESSES
from harnesslog.records import PromptRec, ResponseRec, ToolCallRec, ToolResultRec, UsageRec
from harnesslog.tree import ContentBlock, Usage

from siftd.ids import is_safe_id, parse_session_ref
from siftd.peek import (
    AmbiguousSessionError,
    FollowTurn,
    find_live_session,
    follow_live_session,
    list_live_sessions,
    project_records,
    read_live_session,
)

FIXTURES = Path(__file__).parent / "fixtures"
HARNESS_BY_NAME = {h.name: h for h in HARNESSES}


def _seed_harness_roots(tmp_path: Path) -> dict[str, list[Path]]:
    """Copy repo fixtures into realistic per-harness discovery directory layouts."""
    claude_root = tmp_path / ".claude" / "projects"
    codex_root = tmp_path / ".codex" / "sessions"
    pi_root = tmp_path / ".pi" / "agent" / "sessions"
    copilot_root = tmp_path / ".copilot" / "session-state"
    aider_root = tmp_path / ".aider"

    files = [
        (claude_root / "proj-a" / "sess-claude-1.jsonl", FIXTURES / "claude_code_minimal.jsonl", 100.0),
        (
            codex_root / "2024" / "01" / "rollout-2024-01-15-00000001-0000-0000-0000-000000000001.jsonl",
            FIXTURES / "codex_cli_minimal.jsonl",
            200.0,
        ),
        (
            pi_root / "proj-a" / "2024-03-10_00000002-0000-0000-0000-000000000002.jsonl",
            FIXTURES / "pi_agent_minimal.jsonl",
            300.0,
        ),
        (copilot_root / "cop-sess-1" / "events.jsonl", FIXTURES / "copilot_cli_minimal.jsonl", 400.0),
        (aider_root / "proj-aider" / ".aider.chat.history.md", FIXTURES / ".aider.chat.history.md", 500.0),
    ]
    now = time.time()
    for dst, src, age_offset in files:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        mtime = now - age_offset
        os.utime(dst, (mtime, mtime))

    return {
        "claude_code": [claude_root],
        "codex_cli": [codex_root],
        "pi_agent": [pi_root],
        "copilot_cli": [copilot_root],
        "aider": [aider_root],
    }


def test_list_live_sessions_discovers_real_harnesses_and_filters(tmp_path: Path) -> None:
    roots = _seed_harness_roots(tmp_path)
    sessions = list_live_sessions(roots=roots, limit=20)
    names = [s.harness for s in sessions]
    assert "claude_code" in names
    assert "codex_cli" in names
    assert "pi_agent" in names
    assert "copilot_cli" in names
    assert "aider" in names

    # Sorted newest mtime first
    mtimes = [s.mtime for s in sessions]
    assert mtimes == sorted(mtimes, reverse=True)

    for sess in sessions:
        assert sess.session_id.startswith("s_") and is_safe_id(sess.session_id)
        h_name, sid = parse_session_ref(sess.canonical_ref)
        assert h_name == sess.harness and sid
        assert sess.turns >= 1

    # Limit works
    assert len(list_live_sessions(roots=roots, limit=2)) == 2
    assert list_live_sessions(roots=roots, limit=0) == []

    # Workspace & branch filters work
    ws_filtered = list_live_sessions(roots=roots, workspace="/test/workspace")
    assert all(s.workspace_path and "/test/workspace" in s.workspace_path for s in ws_filtered)
    br_filtered = list_live_sessions(roots=roots, branch="main")
    assert len(br_filtered) >= 1 and all(s.branch == "main" for s in br_filtered)

    # Time window filter excludes older files
    recent_only = list_live_sessions(roots=roots, since_seconds=250.0)
    assert all(s.harness in ("claude_code", "codex_cli") for s in recent_only)


def test_find_live_session_exact_prefix_missing_and_ambiguous(tmp_path: Path) -> None:
    claude_root = tmp_path / ".claude" / "projects" / "p"
    claude_root.mkdir(parents=True)
    f1 = claude_root / "alpha-111.jsonl"
    f2 = claude_root / "alpha-222.jsonl"
    shutil.copyfile(FIXTURES / "claude_code_minimal.jsonl", f1)
    shutil.copyfile(FIXTURES / "claude_code_minimal.jsonl", f2)
    roots = {"claude_code": [tmp_path / ".claude" / "projects"]}
    harnesses = (HARNESS_BY_NAME["claude_code"],)

    sessions = list_live_sessions(harnesses=harnesses, roots=roots)
    assert len(sessions) == 2

    # Exact match by session_id and canonical_ref
    found = find_live_session(sessions[0].session_id, harnesses=harnesses, roots=roots)
    assert found is not None and found[1].session_id == sessions[0].session_id
    found_ref = find_live_session(sessions[1].canonical_ref, harnesses=harnesses, roots=roots)
    assert found_ref is not None and found_ref[1].session_id == sessions[1].session_id

    # Unique prefix by stem
    found_stem = find_live_session("alpha-111", harnesses=harnesses, roots=roots)
    assert found_stem is not None and found_stem[1].path == f1

    # Ambiguous prefix raises AmbiguousSessionError
    with pytest.raises(AmbiguousSessionError) as exc_info:
        find_live_session("alpha-", harnesses=harnesses, roots=roots)
    assert exc_info.value.prefix == "alpha-"
    assert len(exc_info.value.matches) == 2

    # Missing or empty returns None
    assert find_live_session("does-not-exist", harnesses=harnesses, roots=roots) is None
    assert find_live_session("   ", harnesses=harnesses, roots=roots) is None


def test_read_live_session_and_last_n(tmp_path: Path) -> None:
    dst = tmp_path / "sess.jsonl"
    shutil.copyfile(FIXTURES / "claude_code_minimal.jsonl", dst)
    harness = HARNESS_BY_NAME["claude_code"]

    sess, all_turns = read_live_session(harness, dst)
    assert sess.harness == "claude_code"
    assert sess.model == "claude-3-opus-20240229"
    assert len(all_turns) == 3  # 1 user + 2 assistant responses
    assert all_turns[0].role == "user" and "README" in (all_turns[0].text or "")
    assert all_turns[1].role == "assistant" and all_turns[1].tool_calls == (("Read", 1),)
    assert all_turns[1].input_tokens == 100 and all_turns[1].output_tokens == 50

    _, tail = read_live_session(harness, dst, last_n=1)
    assert len(tail) == 1
    assert tail[0].role == "assistant" and "simple test project" in (tail[0].text or "")

    # Local-time harness (aider) decodes cleanly
    aider_dst = tmp_path / ".aider.chat.history.md"
    shutil.copyfile(FIXTURES / ".aider.chat.history.md", aider_dst)
    aider_sess, aider_turns = read_live_session(HARNESS_BY_NAME["aider"], aider_dst)
    assert aider_sess.harness == "aider" and len(aider_turns) >= 1


def test_follow_live_session_initial_from_end_and_cursor_handoff(tmp_path: Path) -> None:
    harness = HARNESS_BY_NAME["claude_code"]
    log = tmp_path / "live.jsonl"
    shutil.copyfile(FIXTURES / "claude_code_minimal.jsonl", log)

    # 1. Full replay from start with timeout=0 does a single poll and returns cursor
    replayed: list[FollowTurn] = []
    cursor1 = follow_live_session(harness, log, on_turn=replayed.append, from_end=False, timeout=0.0)
    assert isinstance(cursor1, Cursor)
    assert cursor1.next_line == 5
    assert [t.role for t in replayed] == ["user", "assistant", "assistant"]

    # 2. Append a new user prompt and assistant reply; resume from cursor1
    new_user = json.dumps(
        {
            "type": "user",
            "uuid": "msg-005",
            "timestamp": "2024-01-15T10:01:00Z",
            "sessionId": "test-session-1",
            "cwd": "/test/workspace",
            "message": {"role": "user", "content": "Follow-up question"},
        }
    )
    new_asst = json.dumps(
        {
            "type": "assistant",
            "uuid": "msg-006",
            "timestamp": "2024-01-15T10:01:01Z",
            "sessionId": "test-session-1",
            "message": {
                "role": "assistant",
                "model": "claude-3-opus-20240229",
                "content": [{"type": "text", "text": "Follow-up answer"}],
                "usage": {"input_tokens": 200, "output_tokens": 30},
            },
        }
    )
    with log.open("a", encoding="utf-8") as f:
        f.write(new_user + "\n")
        f.write(new_asst + "\n")

    resumed: list[FollowTurn] = []
    cursor2 = follow_live_session(harness, log, on_turn=resumed.append, cursor=cursor1, timeout=0.0)
    assert cursor2.next_line == 7
    assert [t.role for t in resumed] == ["user", "assistant"]
    assert resumed[0].text == "Follow-up question"
    assert resumed[1].text == "Follow-up answer"
    assert resumed[1].input_tokens == 200 and resumed[1].output_tokens == 30

    # 3. from_end=True ignores existing lines and emits only lines appended while tailing
    from_end_turns: list[FollowTurn] = []

    def append_later() -> None:
        time.sleep(0.05)
        tail_msg = json.dumps(
            {
                "type": "user",
                "uuid": "msg-007",
                "timestamp": "2024-01-15T10:02:00Z",
                "sessionId": "test-session-1",
                "message": {"role": "user", "content": "Arrived live"},
            }
        )
        with log.open("a", encoding="utf-8") as f:
            # Write partial line first, then complete it
            f.write(tail_msg[:20])
            f.flush()
            time.sleep(0.03)
            f.write(tail_msg[20:] + "\n")
            f.flush()

    writer = threading.Thread(target=append_later, daemon=True)
    writer.start()
    cursor3 = follow_live_session(
        harness,
        log,
        on_turn=from_end_turns.append,
        from_end=True,
        poll_interval=0.02,
        timeout=0.4,
    )
    writer.join(timeout=1.0)
    assert cursor3.next_line == 8
    assert len(from_end_turns) == 1
    assert from_end_turns[0].text == "Arrived live"


def test_follow_live_session_stops_cleanly_on_deletion(tmp_path: Path) -> None:
    harness = HARNESS_BY_NAME["claude_code"]
    log = tmp_path / "ephemeral.jsonl"
    shutil.copyfile(FIXTURES / "claude_code_minimal.jsonl", log)

    def delete_soon() -> None:
        time.sleep(0.05)
        log.unlink(missing_ok=True)

    deleter = threading.Thread(target=delete_soon, daemon=True)
    deleter.start()
    started = time.monotonic()
    turns: list[FollowTurn] = []
    cursor = follow_live_session(
        harness,
        log,
        on_turn=turns.append,
        from_end=True,
        poll_interval=0.02,
        timeout=5.0,
    )
    elapsed = time.monotonic() - started
    deleter.join(timeout=1.0)

    assert isinstance(cursor, Cursor)
    assert elapsed < 2.0  # stopped early on deletion rather than waiting 5s timeout
    assert turns == []


def test_follow_live_session_rejects_non_line_harness(tmp_path: Path) -> None:
    aider_log = tmp_path / ".aider.chat.history.md"
    shutil.copyfile(FIXTURES / ".aider.chat.history.md", aider_log)
    with pytest.raises(ValueError, match="cannot be followed"):
        follow_live_session(HARNESS_BY_NAME["aider"], aider_log, on_turn=lambda _t: None, timeout=0.0)


def test_project_records_merges_chunks_tools_and_usage() -> None:
    records = [
        PromptRec(at="2026-01-01T00:00:00Z", content=[ContentBlock("text", {"text": "Hi"})]),
        ResponseRec(
            at="2026-01-01T00:00:01Z",
            key="m1",
            content=[ContentBlock("text", {"text": "Checking"})],
            usage=Usage(input_tokens=10, output_tokens=5),
        ),
        ResponseRec(
            at="2026-01-01T00:00:02Z",
            key="m1",
            content=[ContentBlock("text", {"text": "files"})],
            usage=Usage(input_tokens=12, output_tokens=8),
        ),
        ToolCallRec(at="2026-01-01T00:00:02Z", name="Read", input={}, call_id="c1", parent_key="m1"),
        ToolCallRec(at="2026-01-01T00:00:02Z", name="Read", input={}, call_id="c2", parent_key="m1"),
        UsageRec(at="2026-01-01T00:00:02Z", usage=Usage(input_tokens=5, output_tokens=2), target_key="m1"),
        ToolResultRec(at="2026-01-01T00:00:03Z", call_id="c1", result={"output": "ok"}),
        ResponseRec(at="2026-01-01T00:00:04Z", key="m2", content=[ContentBlock("text", {"text": "Done"})]),
    ]
    turns = project_records(records)
    assert len(turns) == 3
    assert turns[0] == FollowTurn(role="user", timestamp="2026-01-01T00:00:00Z", text="Hi")
    assert turns[1] == FollowTurn(
        role="assistant",
        timestamp="2026-01-01T00:00:01Z",
        text="Checking\nfiles",
        tool_calls=(("Read", 2),),
        input_tokens=17,
        output_tokens=10,
    )
    assert turns[2] == FollowTurn(role="assistant", timestamp="2026-01-01T00:00:04Z", text="Done")
