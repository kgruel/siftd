"""Tests for ``siftd.peek`` live discovery and ``harnesslog.Follower`` tailing."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
from collections.abc import Iterable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from harnesslog import Bundle, Cursor, Harness
from harnesslog.decoders import HARNESSES
from harnesslog.records import PromptRec, ResponseRec, ToolCallRec, ToolResultRec, UsageRec
from harnesslog.tree import ContentBlock, Usage
from hypothesis import example, given, settings
from hypothesis import strategies as st
from verify.helpers import RoamSession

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
from siftd.peek.board import WINDOW_S, WORKING_S, LiveBoard, LiveRow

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
    sessions = list_live_sessions(HARNESSES, roots=roots, limit=20)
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
    assert len(list_live_sessions(HARNESSES, roots=roots, limit=2)) == 2
    assert list_live_sessions(HARNESSES, roots=roots, limit=0) == []

    # Workspace & branch filters work
    ws_filtered = list_live_sessions(HARNESSES, roots=roots, workspace="/test/workspace")
    assert all(s.workspace_path and "/test/workspace" in s.workspace_path for s in ws_filtered)
    br_filtered = list_live_sessions(HARNESSES, roots=roots, branch="main")
    assert len(br_filtered) >= 1 and all(s.branch == "main" for s in br_filtered)

    # Time window filter excludes older files
    recent_only = list_live_sessions(HARNESSES, roots=roots, since_seconds=250.0)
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

    sessions = list_live_sessions(harnesses, roots=roots)
    assert len(sessions) == 2

    # Exact match by session_id and canonical_ref
    found = find_live_session(sessions[0].session_id, harnesses, roots=roots)
    assert found is not None and found[1].session_id == sessions[0].session_id
    found_ref = find_live_session(sessions[1].canonical_ref, harnesses, roots=roots)
    assert found_ref is not None and found_ref[1].session_id == sessions[1].session_id

    # Unique prefix by stem
    found_stem = find_live_session("alpha-111", harnesses, roots=roots)
    assert found_stem is not None and found_stem[1].path == f1

    # Ambiguous prefix raises AmbiguousSessionError
    with pytest.raises(AmbiguousSessionError) as exc_info:
        find_live_session("alpha-", harnesses, roots=roots)
    assert exc_info.value.prefix == "alpha-"
    assert len(exc_info.value.matches) == 2

    # Missing or empty returns None
    assert find_live_session("does-not-exist", harnesses, roots=roots) is None
    assert find_live_session("   ", harnesses, roots=roots) is None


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


# --- the live board --------------------------------------------------------------------------------------------

CLAUDE = HARNESS_BY_NAME["claude_code"]
T0 = 1_700_000_000.0


class _Clock:
    """The board's two clocks, moved by hand: the wall's, and the one that paces its looks."""

    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        return self.now


def _board(roots: dict[str, list[Path]], clock: _Clock) -> LiveBoard:
    """A board that looks whenever it is asked, and walks for new logs each time."""
    return LiveBoard(HARNESSES, roots=roots, clock=clock, pace=clock, look_every=0.0, walk_every=0.0)


def _write(path: Path, lines: Iterable[object], clock: _Clock, *, mode: str = "a", tail: str = "") -> None:
    """Add whole lines (and an unfinished ``tail``) to a log that grows at the clock's time."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open(mode, encoding="utf-8") as f:
        f.write("".join(json.dumps(line) + "\n" for line in lines) + tail)
    os.utime(path, (clock.now, clock.now))


def _only(board: LiveBoard) -> LiveRow:
    (row,) = board.rows()
    return row


_CLAUDE_STAMP = {"timestamp": "2023-11-14T22:13:20Z", "sessionId": "s1", "cwd": "/w/app"}


def _asks(text: str, **more: Any) -> dict[str, Any]:
    return {"type": "user", **_CLAUDE_STAMP, "message": {"role": "user", "content": text}, **more}


def _says(text: str, *, stop: str | None, mid: str = "m1") -> dict[str, Any]:
    content = [{"type": "text", "text": text}]
    usage = {"input_tokens": 10, "output_tokens": 5}
    message = {"role": "assistant", "id": mid, "model": "claude-opus-4-5", "stop_reason": stop, "usage": usage}
    return {"type": "assistant", **_CLAUDE_STAMP, "message": {**message, "content": content}}


def _calls(name: str, args: dict[str, Any], *, cid: str = "t1", mid: str = "m1") -> dict[str, Any]:
    block = {"type": "tool_use", "id": cid, "name": name, "input": args}
    message = {"role": "assistant", "id": mid, "model": "claude-opus-4-5", "stop_reason": "tool_use"}
    return {"type": "assistant", **_CLAUDE_STAMP, "message": {**message, "content": [block]}}


def _returns(cid: str = "t1") -> dict[str, Any]:
    block = {"type": "tool_result", "tool_use_id": cid, "content": "ok"}
    return {"type": "user", **_CLAUDE_STAMP, "message": {"role": "user", "content": [block]}}


def _codex(kind: str, **payload: Any) -> dict[str, Any]:
    return {"type": kind, "timestamp": "2023-11-14T22:13:20Z", "payload": payload}


def _pi(role: str, content: object, **more: Any) -> dict[str, Any]:
    message = {"role": role, "content": content, **more}
    return {"type": "message", "id": "p1", "timestamp": "2023-11-14T22:13:20Z", "message": message}


def _step(n: int, kind: str, **more: Any) -> dict[str, Any]:
    return {"step_index": n, "type": kind, "created_at": "2023-11-14T22:13:20Z", "status": "DONE", **more}


_CODEX_ID = "01a29bfb-3454-7892-b48e-167eef5c703b"
_RUNS = {"name": "run_command", "args": {"CommandLine": '"make test"'}}
_BEHIND = "Running as a background task with task id: conv-1/task-2 now"
_DONE = '<SYSTEM_MESSAGE>\nTask id "conv-1/task-2" finished with result:\nok\n</SYSTEM_MESSAGE>'

# Per harness: its log's place, and lines with what the board says once they are written: (state, the tool it is in).
SCRIPTS: dict[str, tuple[str, list[tuple[list[dict[str, Any]], str, str]]]] = {
    "claude_code": (
        "p/s1.jsonl",
        [
            ([_asks("fix it")], "working", ""),
            ([_says("Looking.", stop="tool_use")], "working", ""),
            ([_calls("Bash", {"command": "make test"})], "working", "Bash"),
            ([_returns()], "working", ""),
            ([_says("Fixed.", stop="end_turn", mid="m2")], "ended", ""),
            ([{"type": "last-prompt", "lastPrompt": "fix it", "sessionId": "s1"}], "ended", ""),
            ([_asks("<command-name>/model</command-name>")], "working", ""),
            ([_asks("<local-command-stdout>Set model</local-command-stdout>")], "ended", ""),
            ([_asks("which one?")], "working", ""),
            (
                [_calls("AskUserQuestion", {"questions": [{"question": "A or B?"}]}, cid="t2")],
                "asked",
                "AskUserQuestion",
            ),
            ([_returns("t2"), _asks("[Request interrupted by user]")], "ended", ""),
            # A reply that ends the turn closes a call no result came for; no line after it opens the call again.
            ([_calls("Bash", {}, cid="t3", mid="m3"), _says("Fixed.", stop="end_turn", mid="m4")], "ended", ""),
            (
                [
                    _calls("Bash", {}, cid="t4", mid="m5"),
                    _says("Fixed.", stop="end_turn", mid="m6"),
                    _says("Fixed.", stop="tool_use", mid="m5"),
                ],
                "working",
                "",
            ),
        ],
    ),
    "codex_cli": (
        f"sessions/2023/11/14/rollout-2023-11-14T22-13-20-{_CODEX_ID}.jsonl",
        [
            ([_codex("session_meta", id=_CODEX_ID, cwd="/w/app"), _codex("event_msg", type="task_started")], "", ""),
            ([_codex("response_item", type="message", role="user", content="fix it")], "working", ""),
            (
                [_codex("response_item", type="function_call", name="exec", call_id="c1", arguments='{"cmd":"ls"}')],
                "working",
                "exec",
            ),
            ([_codex("response_item", type="function_call_output", call_id="c1", output="a")], "working", ""),
            ([_codex("response_item", type="message", role="assistant", content="Fixed.")], "working", ""),
            ([_codex("event_msg", type="task_complete", duration_ms=5)], "ended", ""),
            ([_codex("event_msg", type="task_started")], "working", ""),
            ([_codex("event_msg", type="turn_aborted")], "ended", ""),
        ],
    ),
    "antigravity_cli": (
        "brain/conv-1/.system_generated/logs/transcript_full.jsonl",
        [
            ([_step(0, "USER_INPUT", content="fix it")], "working", ""),
            ([_step(1, "PLANNER_RESPONSE", tool_calls=[_RUNS])], "working", "run_command"),
            ([_step(2, "GENERIC", status="RUNNING", content=_BEHIND)], "working", "run_command"),
            ([_step(3, "PLANNER_RESPONSE", content="Waiting for the tests.")], "working", "run_command"),
            ([_step(4, "SYSTEM_MESSAGE", content=_DONE)], "working", ""),
            ([_step(5, "PLANNER_RESPONSE", content="They pass.")], "ended", ""),
        ],
    ),
    "pi_agent": (
        ".pi/agent/sessions/p/2023-11-14_00000002-0000-0000-0000-000000000002.jsonl",
        [
            ([{"type": "session", "id": "p", "cwd": "/w/app"}, _pi("user", "fix it")], "working", ""),
            (
                [
                    _pi(
                        "assistant",
                        [{"type": "toolCall", "id": "c1", "name": "bash", "arguments": {"command": "ls"}}],
                        stopReason="toolUse",
                    )
                ],
                "working",
                "bash",
            ),
            ([_pi("toolResult", "a", toolCallId="c1")], "working", ""),
            ([_pi("assistant", [{"type": "text", "text": "Fixed."}], stopReason="stop")], "ended", ""),
        ],
    ),
}


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_board_says_what_each_harness_records_of_a_turn(tmp_path: Path, name: str) -> None:
    """Each state on its own evidence, and an unended turn turns quiet with time alone, never into anything else."""
    where, script = SCRIPTS[name]
    clock = _Clock()
    board = _board({name: [tmp_path]}, clock)
    for lines, state, tool in script:
        _write(tmp_path / where, lines, clock)
        rows = board.rows()
        assert [(r.state, r.tool) for r in rows] == ([(state, tool)] if state else []), lines
        clock.now += WORKING_S + 1
        assert [r.state for r in board.rows()] == ([{"working": "quiet"}.get(state, state)] if state else []), lines
    assert _only(board).said in ("Fixed.", "They pass.")


@pytest.mark.parametrize("name", ["claude_code", "codex_cli"])
def test_board_says_who_asked_a_person_or_a_program(tmp_path: Path, name: str) -> None:
    """A run nobody is at ends like any other; only the log's own word tells it from one that waits for a person."""

    def lines(by_program: bool) -> list[dict[str, Any]]:
        if name == "claude_code":
            return [
                _asks("fix it", entrypoint="sdk-cli" if by_program else "cli"),
                _says("Fixed.", stop="end_turn", mid=f"m{by_program}"),
            ]
        return [
            _codex("session_meta", id=_CODEX_ID, cwd="/w/app", source="exec" if by_program else "cli"),
            _codex("response_item", type="message", role="user", content="fix it"),
            _codex("response_item", type="message", role="assistant", content="Fixed."),
            _codex("event_msg", type="task_complete", duration_ms=5),
        ]

    clock = _Clock()
    for by_program in (True, False):
        _write(tmp_path / f"{by_program}" / SCRIPTS[name][0], lines(by_program), clock)
        row = _only(_board({name: [tmp_path / f"{by_program}"]}, clock))
        assert (row.state, row.headless) == ("ended", by_program)
    if name == "claude_code":  # Taken up again at a terminal, it waits for the person like any other.
        _write(tmp_path / "True" / SCRIPTS[name][0], lines(False), clock)
        assert not _only(_board({name: [tmp_path / "True"]}, clock)).headless


def test_board_shows_only_growth_where_a_harness_does_not_record_a_turns_end(tmp_path: Path) -> None:
    """Aider writes a reply and nothing about the turn, so the board never says whose turn it is."""
    clock = _Clock()
    log = tmp_path / "proj" / ".aider.chat.history.md"
    log.parent.mkdir()
    shutil.copyfile(FIXTURES / ".aider.chat.history.md", log)
    os.utime(log, (clock.now, clock.now))
    board = _board({"aider": [tmp_path]}, clock)
    assert {r.state for r in board.rows()} == {"grew"}
    clock.now += 7 * 60
    assert {(r.state, r.minutes) for r in board.rows()} == {("grew", 7)}


def test_board_sees_what_a_database_holds_only_in_the_log_beside_it(tmp_path: Path) -> None:
    clock = _Clock()
    roam = RoamSession(tmp_path / "default" / "workers", "roam")
    os.utime(roam.path, (clock.now, clock.now))
    board = _board({"pi_roam": [tmp_path]}, clock)
    with contextlib.closing(sqlite3.connect(roam.path)) as reader:  # while it is open, the database keeps its log
        reader.execute("SELECT count(*) FROM chord_tables").fetchone()
        for said in ("Twelve.", "Thirteen."):
            roam.ask(1, "How many trays?")
            roam.answer(1, said)
            clock.now += 2
            os.utime(roam.path.with_name("store.sqlite-wal"), (clock.now, clock.now))
            assert (_only(board).said, _only(board).state) == (said, "grew")
    os.utime(roam.path, (clock.now, clock.now))
    clock.now += 7 * 60
    (log := roam.path.with_name("store.sqlite-wal")).write_bytes(b"")  # as SQLite leaves it for one who only reads
    os.utime(log, (clock.now, clock.now))
    assert _only(board).minutes == 7


def test_board_counts_a_running_agent_as_its_parents_open_work(tmp_path: Path) -> None:
    """A session that ended its turn while its agent works is not waiting for the person; when the agent ends, it is."""
    clock = _Clock()
    agent = tmp_path / "p" / "s1" / "subagents" / "agent-a1.jsonl"
    _write(tmp_path / "p" / "s1.jsonl", [_asks("fix it"), _says("Sent one.", stop="end_turn")], clock)
    _write(agent, [_asks("look", agentId="a1"), _calls("Bash", {"command": "make"})], clock)
    agent.with_suffix(".meta.json").write_text(json.dumps({"agentType": "Explore", "description": "Look around"}))
    board = _board({"claude_code": [tmp_path]}, clock)

    def seen() -> dict[bool, tuple[str, int, int]]:
        return {r.parent_id is None: (r.state, r.running, r.minutes) for r in board.rows()}

    assert seen() == {True: ("working", 1, 0), False: ("working", 0, 0)}
    child, parent = sorted(board.rows(), key=lambda r: r.parent_id is None)
    assert child.parent_id == parent.session_id
    assert child.attributes == {"subagent_type": "Explore", "agent_description": "Look around"}

    clock.now += 7 * 60
    assert seen() == {True: ("quiet", 1, 7), False: ("quiet", 0, 7)}

    clock.now += 2 * 60 * 60  # The session has written nothing for hours: it waits for its agent.
    _write(agent, [_returns(), _calls("Bash", {"command": "make"}, cid="t2")], clock)
    for _ in range(2):  # A log this old is found by the agent's, and read in the next look.
        board.rows()
    assert seen()[True][:2] == ("working", 1)
    _write(agent, [_returns("t2"), _says("Seen.", stop="end_turn", mid="m2")], clock)
    assert seen()[True][:2] == ("ended", 0)


def _counting(read: list[int]) -> Harness:
    """Claude Code's harness, noting how many lines each decode was handed."""

    def noted(bundle: Bundle) -> Iterable[Any]:
        read.append(len(bundle.lines))
        return CLAUDE.read(bundle)

    return replace(CLAUDE, read=noted)


def test_board_look_reads_only_what_changed_and_at_most_once_a_second(tmp_path: Path) -> None:
    clock, read = _Clock(), []
    for n in range(4):
        _write(tmp_path / "p" / f"s{n}.jsonl", [_asks("fix it")] * 50, clock)
    board = LiveBoard((_counting(read),), roots={"claude_code": [tmp_path]}, clock=clock, pace=clock)
    assert len(board.rows()) == 4 and read == [50] * 4

    clock.now += 1
    before = board.rows()
    assert read == [50] * 4  # Nothing grew: nothing is read, and there is nothing new to show.

    _write(tmp_path / "p" / "s2.jsonl", [_says("Done.", stop="end_turn")], clock)
    assert board.rows() == before and read == [50] * 4  # Asked again within the second: the same look.
    clock.now += 1
    after = board.rows()
    assert read == [50] * 4 + [1]
    assert [a.session_id for a, b in zip(after, before, strict=True) if a != b] == [
        next(r.session_id for r in after if r.said == "Done.")
    ]


def test_board_gives_two_askers_at_once_one_look(tmp_path: Path) -> None:
    clock, read = _Clock(), []
    _write(tmp_path / "p" / "s1.jsonl", [_asks("fix it")] * 3, clock)
    inside, go_on = threading.Event(), threading.Event()
    counted = _counting(read)

    def slow(bundle: Bundle) -> Iterator[Any]:
        inside.set()
        assert go_on.wait(5)
        yield from counted.read(bundle)

    board = LiveBoard((replace(counted, read=slow),), roots={"claude_code": [tmp_path]}, clock=clock)
    answers: list[tuple[LiveRow, ...]] = []
    askers = [threading.Thread(target=lambda: answers.append(board.rows())) for _ in range(2)]
    askers[0].start()
    assert inside.wait(5)
    askers[1].start()
    askers[1].join(0.2)  # It asks while the first look is still reading, and waits for that one's answer.
    assert askers[1].is_alive() and answers == []
    go_on.set()
    for asker in askers:
        asker.join(5)
    assert read == [3] and len(answers) == 2 and answers[0] == answers[1] and len(answers[0]) == 1


_LINES = st.sampled_from(
    [
        _asks("fix it"),
        _asks("review it", promptSource="sdk"),
        _says("Working on it.", stop="tool_use"),
        _calls("Bash", {"command": "make"}),
        _returns(),
        _says("Done.", stop="end_turn", mid="m2"),
        {"type": "custom-title", "customTitle": "The one", "sessionId": "s1"},
    ]
)
_CHANGES = st.lists(
    st.one_of(
        st.tuples(st.just("grow"), st.lists(_LINES, min_size=1, max_size=4)),
        st.tuples(st.just("half"), st.lists(_LINES, min_size=1, max_size=2)),  # The last line is still being written.
        st.tuples(st.just("rest"), st.just([])),  # ... and now it is whole.
        st.tuples(st.just("cut"), st.integers(0, 3)),  # Truncated in place to its first lines.
        st.tuples(st.just("swap"), st.lists(_LINES, max_size=6)),  # Another file under the same name.
        st.tuples(st.just("gone"), st.just([])),
    ),
    min_size=1,
    max_size=8,
)


@settings(max_examples=40, deadline=None)
@given(_CHANGES)
@example([("grow", [_asks("fix it"), _calls("Bash", {"command": "make"})]), ("cut", 1)])
@example([("grow", [_asks("fix it")]), ("half", [_says("Done.", stop="end_turn")]), ("rest", [])])
@example([("grow", [_asks("fix it")]), ("gone", []), ("grow", [_says("Done.", stop="end_turn")])])
@example(
    [
        ("grow", [_calls("Bash", {"command": "make"}), _says("Done.", stop="end_turn", mid="m2")]),
        ("grow", [_says("Working on it.", stop="tool_use")]),
    ]
)
def test_board_that_followed_a_log_says_what_one_that_just_opened_it_says(changes: list[tuple[str, Any]]) -> None:
    """However a log grew, was cut short, replaced or deleted, looks along the way leave no trace in the answer.

    A log cut and written past its old end between two looks is out of reach of any tail (the same file, longer).
    """
    with tempfile.TemporaryDirectory() as tmp:
        clock, log = _Clock(), Path(tmp) / "p" / "s1.jsonl"
        followed, held = _board({"claude_code": [Path(tmp)]}, clock), ""
        for kind, lines in changes:
            clock.now += 1
            whole = "".join(json.dumps(line) + "\n" for line in lines) if kind != "cut" else ""
            if kind == "gone":
                log.unlink(missing_ok=True)
                held = ""
            elif kind == "cut":
                kept = log.read_text().splitlines(keepends=True)[:lines] if log.exists() else []
                _write(log, [], clock, mode="w", tail="".join(line for line in kept if line.endswith("\n")))
                held = ""
            elif kind == "swap":
                other = log.with_name("s1.tmp")
                _write(other, lines, clock, mode="w")
                os.replace(other, log)
                held = ""
            elif kind == "half":
                _write(log, [], clock, tail=held + whole[:-9])
                held = whole[-9:]
            else:
                _write(log, [], clock, tail=held + whole)
                held = ""
            assert followed.rows() == _board({"claude_code": [Path(tmp)]}, clock).rows()
        clock.now += WINDOW_S + 1
        assert followed.rows() == ()
