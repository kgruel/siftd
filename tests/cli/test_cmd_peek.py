"""Tests for siftd peek command (cmd_peek)."""

import json
import re
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from siftd.cli import main
from siftd.cli.peek import cmd_peek
from siftd.domain.peek import PeekExchange, PeekNarrativeBlock, PeekToolCall, SessionInfo
from siftd.output.common import fmt_timestamp
from siftd.peek.follow import FollowEvent


def _session(session_id="abc123", **kwargs):
    """Create a SessionInfo with sensible defaults."""
    defaults = {
        "file_path": Path("/tmp/fake-session.jsonl"),
        "workspace_path": "/test/project",
        "workspace_name": "project",
        "model": "claude-3",
        "last_activity": time.time(),
        "exchange_count": 5,
        "adapter_name": "claude_code",
        "parent_session_id": None,
    }
    defaults.update(kwargs)
    return SessionInfo(session_id=session_id, **defaults)


def _peek_args(**kwargs):
    defaults = {
        "session_id": None,
        "workspace": None,
        "branch": None,
        "all": False,
        "limit": 10,
        "exchanges": None,
        "brief": False,
        "full": False,
        "chars": None,
        "thinking": False,
        "tools": False,
        "follow": False,
        "tail": False,
        "tail_lines": 20,
        "json": False,
        "main_only": False,
        "children": None,
        "last_response": False,
        "last_prompt": False,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def _detail(*, include_thinking: bool = False, response_text: str = "Doing it."):
    narrative = [PeekNarrativeBlock(block_type="text", content=response_text)]
    if include_thinking:
        narrative.insert(0, PeekNarrativeBlock(block_type="thinking", content="Plan it."))
    narrative.append(
        PeekNarrativeBlock(
            block_type="tool_calls",
            tool_calls=[PeekToolCall(tool_name="shell.execute", input="git status")],
        )
    )
    return type("Detail", (), {
        "info": _session("abc123"),
        "started_at": "2025-01-20T10:00:00Z",
        "exchanges": [
            PeekExchange(
                timestamp="2025-01-20T10:01:00Z",
                prompt_text="show me",
                narrative=narrative,
                input_tokens=10,
                output_tokens=20,
            )
        ],
    })()


def _follow_event(*, include_thinking: bool = False, response_text: str = "Still working.") -> FollowEvent:
    narrative = [PeekNarrativeBlock(block_type="text", content=response_text)]
    if include_thinking:
        narrative.insert(0, PeekNarrativeBlock(block_type="thinking", content="Check config."))
    narrative.append(
        PeekNarrativeBlock(
            block_type="tool_calls",
            tool_calls=[PeekToolCall(tool_name="file.read", input="src/config.py")],
        )
    )
    return FollowEvent(
        timestamp="2025-01-20T10:02:00Z",
        text=response_text,
        narrative=narrative,
        tool_calls=[("file.read", 1, ["src/config.py"])],
        input_tokens=5,
        output_tokens=6,
        is_user=False,
    )


class TestPeekValidation:
    """Test flag validation without hitting the filesystem."""

    def test_last_response_and_last_prompt_exclusive(self, capsys):
        rc = main(["peek", "--last-response", "--last-prompt"])
        assert rc == 1
        assert "mutually exclusive" in capsys.readouterr().err

    def test_follow_with_tail_exclusive(self, capsys):
        rc = main(["peek", "--follow", "--tail", "abc"])
        assert rc == 1
        assert "mutually exclusive" in capsys.readouterr().err

    def test_follow_with_last_response_exclusive(self, capsys):
        rc = main(["peek", "--follow", "--last-response"])
        assert rc == 1
        assert "mutually exclusive" in capsys.readouterr().err

    def test_follow_with_last_prompt_exclusive(self, capsys):
        rc = main(["peek", "--follow", "--last-prompt"])
        assert rc == 1
        assert "mutually exclusive" in capsys.readouterr().err

    def test_last_response_with_json_exclusive(self, capsys):
        rc = main(["peek", "--last-response", "--json"])
        assert rc == 1
        assert "mutually exclusive" in capsys.readouterr().err

    def test_limit_zero_rejected(self, capsys):
        rc = main(["peek", "-n", "0"])
        assert rc == 1
        assert "--limit must be at least 1" in capsys.readouterr().err

    def test_exchanges_zero_rejected(self, capsys):
        rc = main(["peek", "--exchanges", "0"])
        assert rc == 1
        assert "--exchanges must be at least 1" in capsys.readouterr().err


class TestPeekDetailMode:
    @patch("siftd.api.find_session_file")
    @patch("siftd.api.read_session_detail")
    def test_default_detail_does_not_truncate_text(self, mock_read_detail, mock_find, capsys):
        long_text = "Doing it. " * 30
        mock_find.return_value = Path("/tmp/fake-session.jsonl")
        mock_read_detail.return_value = _detail(response_text=long_text)

        rc = main(["peek", "abc123"])
        assert rc == 0
        out = capsys.readouterr().out

        assert out.count("Doing it.") >= 20
        assert "..." not in out

    @patch("siftd.api.find_session_file")
    @patch("siftd.api.read_session_detail")
    def test_brief_alias_truncates_text(self, mock_read_detail, mock_find, capsys):
        long_text = "Doing it. " * 30
        mock_find.return_value = Path("/tmp/fake-session.jsonl")
        mock_read_detail.return_value = _detail(response_text=long_text)

        rc = main(["peek", "abc123", "-b"])
        assert rc == 0
        out = capsys.readouterr().out

        assert "Doing it." in out
        assert "..." in out

    @patch("siftd.api.find_session_file")
    @patch("siftd.api.read_session_detail")
    def test_tools_renders_painted_detail(self, mock_read_detail, mock_find, capsys):
        mock_find.return_value = Path("/tmp/fake-session.jsonl")
        mock_read_detail.return_value = _detail()

        rc = main(["peek", "abc123", "--tools"])
        assert rc == 0
        out = capsys.readouterr().out
        expected_started = fmt_timestamp("2025-01-20T10:00:00Z")
        expected_turn = fmt_timestamp("2025-01-20T10:01:00Z", time_only=True)

        # The detail header is an aligned definitions() block, so the value sits
        # a padded gutter past the label — match label + value, not a fixed gap.
        assert re.search(r"Session\s+abc123", out)
        assert re.search(rf"Started\s+{re.escape(expected_started)}", out)
        assert f"[user] {expected_turn}" in out
        assert f"[assistant] {expected_turn} (30 tok)" in out
        assert "Doing it." in out
        assert "shell.execute" in out
        assert "$ git status" in out
        assert "thinking" not in out
        mock_read_detail.assert_called_once_with(Path("/tmp/fake-session.jsonl"), last_n=5, include_thinking=False)

    @patch("siftd.api.find_session_file")
    @patch("siftd.api.read_session_detail")
    def test_thinking_renders_inline_when_requested(self, mock_read_detail, mock_find, capsys):
        mock_find.return_value = Path("/tmp/fake-session.jsonl")
        mock_read_detail.side_effect = lambda path, last_n, include_thinking: _detail(include_thinking=include_thinking)

        rc = main(["peek", "abc123", "--thinking"])
        assert rc == 0
        out = capsys.readouterr().out

        assert "thinking" in out and "Plan it." in out
        assert "Doing it." in out
        assert "→ shell.execute" in out
        assert "$ git status" not in out
        mock_read_detail.assert_called_once_with(Path("/tmp/fake-session.jsonl"), last_n=5, include_thinking=True)

    @patch("siftd.api.find_session_file")
    @patch("siftd.api.read_session_detail")
    def test_full_alias_shows_thinking_and_tool_payloads(self, mock_read_detail, mock_find, capsys):
        mock_find.return_value = Path("/tmp/fake-session.jsonl")
        mock_read_detail.side_effect = lambda path, last_n, include_thinking: _detail(include_thinking=include_thinking)

        rc = main(["peek", "abc123", "-F"])
        assert rc == 0
        out = capsys.readouterr().out

        assert "thinking" in out and "Plan it." in out
        assert "$ git status" in out
        mock_read_detail.assert_called_once_with(Path("/tmp/fake-session.jsonl"), last_n=5, include_thinking=True)


class TestPeekFollowMode:
    @patch("siftd.api.find_session_file")
    @patch("siftd.api.peek.read_follow_context")
    @patch("siftd.api.peek.follow_session")
    def test_follow_default_does_not_truncate_text(self, mock_follow, mock_read_detail, mock_find, capsys):
        long_initial = "Doing it. " * 30
        long_live = "Still working. " * 30
        mock_find.return_value = Path("/tmp/fake-session.jsonl")
        mock_read_detail.return_value = _detail(response_text=long_initial), None

        def _emit(path, *, json_mode, render, include_thinking, **kwargs):
            assert not json_mode
            render(_follow_event(response_text=long_live))

        mock_follow.side_effect = _emit

        rc = main(["peek", "abc123", "--follow"])
        assert rc == 0
        out = capsys.readouterr().out

        assert out.count("Doing it.") >= 20
        assert out.count("Still working.") >= 20
        assert "..." not in out

    @patch("siftd.api.find_session_file")
    @patch("siftd.api.peek.read_follow_context")
    @patch("siftd.api.peek.follow_session")
    def test_follow_renders_painted_initial_context_and_live_events(self, mock_follow, mock_read_detail, mock_find, capsys):
        mock_find.return_value = Path("/tmp/fake-session.jsonl")
        mock_read_detail.return_value = _detail(), None

        def _emit(path, *, json_mode, render, include_thinking, **kwargs):
            assert path == Path("/tmp/fake-session.jsonl")
            assert not json_mode
            assert include_thinking is False
            render(_follow_event())

        mock_follow.side_effect = _emit

        rc = main(["peek", "abc123", "--follow"])
        assert rc == 0
        captured = capsys.readouterr()
        out = captured.out
        err = captured.err
        expected_started = fmt_timestamp("2025-01-20T10:00:00Z")
        expected_initial_turn = fmt_timestamp("2025-01-20T10:01:00Z", time_only=True)
        expected_live_turn = fmt_timestamp("2025-01-20T10:02:00Z", time_only=True)

        # The detail header is an aligned definitions() block, so the value sits
        # a padded gutter past the label — match label + value, not a fixed gap.
        assert re.search(r"Session\s+abc123", out)
        assert re.search(rf"Started\s+{re.escape(expected_started)}", out)
        assert f"[user] {expected_initial_turn}" in out
        assert f"[assistant] {expected_initial_turn} (30 tok)" in out
        assert f"[assistant] {expected_live_turn} (11 tok)" in out
        assert "Doing it." in out
        assert "Still working." in out
        assert "→ shell.execute" in out
        assert "→ file.read" in out
        assert "input: git status" not in out
        assert "input: src/config.py" not in out
        assert "--- following ---" in err
        mock_read_detail.assert_called_once_with(Path("/tmp/fake-session.jsonl"), last_n=3, include_thinking=False)

    @patch("siftd.api.find_session_file")
    @patch("siftd.api.peek.read_follow_context")
    @patch("siftd.api.peek.follow_session")
    def test_follow_tools_reveals_tool_payloads(self, mock_follow, mock_read_detail, mock_find, capsys):
        mock_find.return_value = Path("/tmp/fake-session.jsonl")
        mock_read_detail.return_value = _detail(), None

        def _emit(path, *, json_mode, render, include_thinking, **kwargs):
            assert not json_mode
            assert include_thinking is False
            render(_follow_event())

        mock_follow.side_effect = _emit

        rc = main(["peek", "abc123", "--follow", "--tools"])
        assert rc == 0
        out = capsys.readouterr().out

        assert "$ git status" in out
        assert "src/config.py" in out

    @patch("siftd.api.find_session_file")
    @patch("siftd.api.peek.read_follow_context")
    @patch("siftd.api.peek.follow_session")
    def test_follow_thinking_renders_inline_when_requested(self, mock_follow, mock_read_detail, mock_find, capsys):
        mock_find.return_value = Path("/tmp/fake-session.jsonl")
        mock_read_detail.side_effect = lambda path, last_n, include_thinking: (_detail(include_thinking=include_thinking), None)

        def _emit(path, *, json_mode, render, include_thinking, **kwargs):
            assert not json_mode
            assert include_thinking is True
            render(_follow_event(include_thinking=True))

        mock_follow.side_effect = _emit

        rc = main(["peek", "abc123", "--follow", "--thinking"])
        assert rc == 0
        out = capsys.readouterr().out

        assert "thinking" in out and "Plan it." in out
        assert "Check config." in out
        assert "input: git status" not in out
        assert "input: src/config.py" not in out
        mock_read_detail.assert_called_once_with(Path("/tmp/fake-session.jsonl"), last_n=3, include_thinking=True)


class TestPeekListMode:
    """Test list mode with mocked session discovery."""

    @patch("siftd.api.list_active_sessions")
    def test_no_sessions_found(self, mock_list, capsys):
        mock_list.return_value = []
        rc = main(["peek"])
        assert rc == 0
        assert "No active sessions" in capsys.readouterr().err

    @patch("siftd.api.list_active_sessions")
    def test_no_sessions_json(self, mock_list, capsys):
        mock_list.return_value = []
        rc = main(["peek", "--json"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert data == []

    @patch("siftd.api.list_active_sessions")
    def test_list_sessions_text(self, mock_list, capsys):
        mock_list.return_value = [_session("abc123"), _session("def456")]
        rc = main(["peek"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "abc123" in out
        assert "def456" in out

    @patch("siftd.api.list_active_sessions")
    def test_list_sessions_json(self, mock_list, capsys):
        mock_list.return_value = [_session("abc123")]
        rc = main(["peek", "--json"])
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert len(data) == 1
        assert data[0]["session_id"] == "abc123"
        assert "workspace_path" in data[0]
        assert "exchange_count" in data[0]

    @patch("siftd.api.list_active_sessions")
    def test_main_only_filter(self, mock_list, capsys):
        mock_list.return_value = [
            _session("parent1"),
            _session("child1", parent_session_id="parent1"),
        ]
        rc = main(["peek", "--main-only"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "parent1" in out
        assert "child1" not in out

    @patch("siftd.api.list_active_sessions")
    def test_children_filter(self, mock_list, capsys):
        mock_list.return_value = [
            _session("parent1"),
            _session("child1", parent_session_id="parent1"),
            _session("child2", parent_session_id="parent1"),
        ]
        rc = main(["peek", "--children", "parent1"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "child1" in out
        assert "child2" in out
        assert "parent1" not in out or out.count("parent1") <= 2  # Only in child lines

    @patch("siftd.api.list_active_sessions")
    def test_workspace_filter_passed_through(self, mock_list, capsys):
        mock_list.return_value = []
        main(["peek", "-w", "myproj"])
        mock_list.assert_called_once()
        call_kwargs = mock_list.call_args[1]
        assert call_kwargs["workspace"] == "myproj"

    @patch("siftd.api.list_active_sessions")
    def test_limit_passed_through(self, mock_list, capsys):
        mock_list.return_value = []
        main(["peek", "-n", "5"])
        mock_list.assert_called_once()
        call_kwargs = mock_list.call_args[1]
        assert call_kwargs["limit"] == 5

    @patch("siftd.api.list_active_sessions")
    def test_ignored_flags_warning(self, mock_list, capsys):
        mock_list.return_value = []
        main(["peek", "--tail"])
        err = capsys.readouterr().err
        assert "--tail" in err and "ignored" in err


class TestPeekEdgeBranches:
    @patch("siftd.api.find_session_file")
    def test_last_response_ambiguous_and_not_found(self, mock_find, capsys):
        from siftd.peek import AmbiguousSessionError

        mock_find.side_effect = AmbiguousSessionError("abc", [Path("/tmp/a"), Path("/tmp/b")])
        assert main(["peek", "abc", "--last-response"]) == 1

        mock_find.side_effect = None
        mock_find.return_value = None
        assert main(["peek", "abc", "--last-response"]) == 1
        assert "Session not found" in capsys.readouterr().err

    @patch("siftd.api.list_active_sessions")
    def test_last_response_default_session_missing(self, mock_list, capsys):
        mock_list.return_value = []
        assert main(["peek", "--last-response"]) == 1
        err = capsys.readouterr().err
        assert "No active sessions found" in err and "siftd query" in err

    @patch("siftd.api.list_active_sessions")
    @patch("siftd.api.read_session_detail")
    def test_last_response_and_prompt_error_branches(self, mock_read, mock_list, capsys):
        mock_list.return_value = [_session("abc")]
        mock_read.return_value = None
        assert main(["peek", "--last-response"]) == 1

        empty_detail = type("Detail", (), {"exchanges": []})()
        mock_read.return_value = empty_detail
        assert main(["peek", "--last-response"]) == 1

        detail_no_resp = type("Detail", (), {"exchanges": [PeekExchange(timestamp="t", prompt_text="p", narrative=[], input_tokens=0, output_tokens=0)]})()
        mock_read.return_value = detail_no_resp
        assert main(["peek", "--last-response"]) == 1

        detail_no_prompt = type("Detail", (), {"exchanges": [PeekExchange(timestamp="t", prompt_text="", narrative=[PeekNarrativeBlock(block_type="text", content="r")], input_tokens=0, output_tokens=0)]})()
        mock_read.return_value = detail_no_prompt
        assert main(["peek", "--last-prompt"]) == 1

    @patch("siftd.api.list_active_sessions")
    @patch("siftd.api.read_session_detail")
    def test_last_response_and_prompt_success(self, mock_read, mock_list, capsys):
        mock_list.return_value = [_session("abc")]
        ex = SimpleNamespace(prompt_text="ask", response_text="resp")
        mock_read.return_value = type("Detail", (), {"exchanges": [ex]})()
        assert main(["peek", "--last-response"]) == 0
        assert "resp" in capsys.readouterr().out

        assert main(["peek", "--last-prompt"]) == 0
        assert "ask" in capsys.readouterr().out

    @patch("siftd.api.list_active_sessions")
    def test_follow_default_no_sessions(self, mock_list, capsys):
        mock_list.return_value = []
        assert main(["peek", "--follow"]) == 1
        assert "No active sessions found" in capsys.readouterr().err

    @patch("siftd.api.find_session_file")
    def test_follow_id_ambiguous_and_not_found(self, mock_find, capsys):
        from siftd.peek import AmbiguousSessionError

        mock_find.side_effect = AmbiguousSessionError("abc", [Path("/tmp/a"), Path("/tmp/b")])
        assert main(["peek", "abc", "--follow"]) == 1

        mock_find.side_effect = None
        mock_find.return_value = None
        assert main(["peek", "abc", "--follow"]) == 1
        assert "Session not found" in capsys.readouterr().err

    @patch("siftd.api.list_active_sessions")
    @patch("siftd.api.peek.read_follow_context")
    @patch("siftd.api.peek.follow_session")
    def test_follow_default_uses_most_recent_session(self, mock_follow, mock_read, mock_list):
        mock_list.return_value = [_session("abc", file_path=Path("/tmp/default.jsonl"))]
        mock_read.return_value = None, None
        assert main(["peek", "--follow"]) == 0
        mock_follow.assert_called_once()
        assert mock_follow.call_args.args[0] == Path("/tmp/default.jsonl")

    @patch("siftd.api.find_session_file")
    @patch("siftd.api.peek.read_follow_context")
    @patch("siftd.api.peek.follow_session")
    def test_follow_json_mode_ndjson(self, mock_follow, mock_read, mock_find, capsys):
        mock_find.return_value = Path("/tmp/fake-session.jsonl")
        mock_read.return_value = _detail(), None
        mock_read.return_value[0].exchanges[0].cache_inclusive_input_tokens = 150
        assert main(["peek", "abc", "--follow", "--json"]) == 0
        out_lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
        assert len(out_lines) >= 2
        parsed = [json.loads(line) for line in out_lines]
        assert next(p for p in parsed if p["role"] == "assistant")["cache_inclusive_input_tokens"] == 150
        mock_follow.assert_called_once()
        assert mock_follow.call_args.kwargs["json_mode"] is True

    @patch("siftd.api.find_session_file")
    @patch("siftd.api.tail_session")
    def test_detail_tail_text_and_json(self, mock_tail, mock_find, capsys):
        mock_find.return_value = Path("/tmp/fake-session.jsonl")
        mock_tail.return_value = ['{"a":1}', 'not-json']
        assert main(["peek", "abc", "--tail"]) == 0
        out = capsys.readouterr().out
        assert '{"a":1}' in out and "not-json" in out

        assert main(["peek", "abc", "--tail", "--json"]) == 0
        parsed = json.loads(capsys.readouterr().out)
        assert parsed[0]["a"] == 1 and parsed[1] == "not-json"

    @patch("siftd.api.find_session_file")
    @patch("siftd.api.read_session_detail")
    def test_detail_none_and_json_output(self, mock_read, mock_find, capsys):
        from siftd.peek import AmbiguousSessionError

        mock_find.side_effect = AmbiguousSessionError("abc", [Path("/tmp/a"), Path("/tmp/b")])
        assert main(["peek", "abc"]) == 1

        mock_find.side_effect = None
        mock_find.return_value = None
        assert main(["peek", "abc"]) == 1

        mock_find.return_value = Path("/tmp/fake-session.jsonl")
        mock_read.return_value = None
        assert main(["peek", "abc"]) == 1
        capsys.readouterr()

        d = _detail()
        d.info.parent_session_id = "p1"
        mock_read.return_value = d
        assert main(["peek", "abc", "--json"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["parent_session_id"] == "p1"

    @patch("siftd.api.list_active_sessions")
    def test_list_mode_ignored_flags_combo(self, mock_list, capsys):
        mock_list.return_value = []
        assert main(["peek", "--tail-lines", "5", "--exchanges", "2", "--tools"]) == 0
        err = capsys.readouterr().err
        assert "--tail-lines" in err and "--exchanges" in err and "--tools" in err

    def test_follow_id_error_branches_direct(self, monkeypatch, capsys):
        from siftd.peek import AmbiguousSessionError

        monkeypatch.setattr(
            "siftd.api.find_session_file",
            lambda _sid: (_ for _ in ()).throw(AmbiguousSessionError("abc", [Path("/tmp/a"), Path("/tmp/b")])),
        )
        assert cmd_peek(_peek_args(session_id="abc", follow=True)) == 1

        monkeypatch.setattr("siftd.api.find_session_file", lambda _sid: None)
        assert cmd_peek(_peek_args(session_id="abc", follow=True)) == 1
        assert "Session not found" in capsys.readouterr().err


class TestPeekFollowJsonUsageHandoff:
    """The JSON initial context and the live tail share one usage count (#97).

    The initial context is exchange totals, computed from the file as it stood when
    peek read it. A streamed message whose final record arrives after that point must
    charge only what the context did not already show, or the stream double counts.
    """

    def test_final_record_after_initial_context_does_not_recount_it(self, tmp_path, monkeypatch, capsys):
        from conftest import FIXTURES_DIR

        from siftd.peek import follow as follow_module

        records = [
            json.loads(line)
            for line in (FIXTURES_DIR / "adapters" / "claude_code" / "streamed_message" / "input.jsonl")
            .read_text()
            .splitlines()
            if line.strip()
        ]
        # The prompt and the message's first two records are on disk when peek starts;
        # the final record (2/176 tokens) arrives after the initial context is printed.
        path = tmp_path / "session.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in records[:3]), encoding="utf-8")
        late = "".join(json.dumps(r) + "\n" for r in records[3:])

        class _AppendOnFirstPoll:
            """Stands in for follow's time module: the first poll appends the late records."""

            def __init__(self):
                self._pending = late

            def time(self):
                return time.time()

            def sleep(self, seconds):
                if self._pending:
                    with path.open("a", encoding="utf-8") as f:
                        f.write(self._pending)
                    self._pending = ""
                time.sleep(0.01)

        monkeypatch.setattr(follow_module, "time", _AppendOnFirstPoll())
        monkeypatch.setattr("siftd.api.find_session_file", lambda _sid: path)

        rc = main(["peek", "abc123", "--follow", "--json", "--timeout", "1.0"])
        assert rc == 0
        events = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
        assistant = [e for e in events if e["role"] == "assistant"]

        # The late final record must actually be streamed, or the total below proves nothing.
        assert any(e["output_tokens"] > 0 and e.get("message_id") for e in assistant)
        # Streamed-message totals for the whole session: 2 input, 176 output (peek_exchanges).
        assert sum(e["input_tokens"] for e in assistant) == 2
        assert sum(e["output_tokens"] for e in assistant) == 176


def test_follow_keeps_calls_and_usage_appended_after_initial_context(tmp_path, monkeypatch, capsys):
    from conftest import fixture_source

    from siftd.api.peek import read_follow_context

    monkeypatch.setenv("HOME", str(tmp_path))
    path = fixture_source(
        tmp_path, "adapters/claude_code/streamed_message/input.jsonl",
        ".claude/projects/example", "702f7990.jsonl",
    ).as_path
    lines = path.read_bytes().splitlines(keepends=True)
    # The initial context ends inside the first assistant record.
    prefix = lines[0] + lines[1][:20]
    remainder = lines[1][20:] + b"".join(lines[2:])
    path.write_bytes(prefix)

    def append_after_context(session_path, **kwargs):
        context = read_follow_context(session_path, **kwargs)
        with session_path.open("ab") as stream:
            stream.write(remainder)
        return context

    monkeypatch.setattr("siftd.api.peek.read_follow_context", append_after_context)
    assert main(["peek", "702f7990", "--follow", "--json", "--timeout", "1"]) == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [e["text"] for e in events if e["role"] == "user"] == ["Check the claim."]
    assistant = [e for e in events if e["role"] == "assistant"]
    assert sum(e["cache_inclusive_input_tokens"] for e in assistant) == 44_518
    assert sum(e["input_tokens"] for e in assistant) == 2
    assert sum(e["output_tokens"] for e in assistant) == 176
    assert [tool["name"] for e in assistant for tool in e["tool_calls"]] == ["search.web", "search.web"]


def test_follow_antigravity_planner_steps_across_attach(tmp_path, monkeypatch, capsys):
    from conftest import fixture_source

    from siftd.api.peek import read_follow_context

    monkeypatch.setenv("HOME", str(tmp_path))
    path = fixture_source(
        tmp_path, "adapters/antigravity_cli/tokens/input.jsonl",
        ".gemini/antigravity-cli/brain/agy-demo/.system_generated/logs", "transcript_full.jsonl",
    ).as_path
    lines = path.read_bytes().splitlines(keepends=True)
    # Step 3 reaches disk before step 0. Step 5 is incomplete at attachment.
    path.write_bytes(lines[3] + b"".join(lines[:3]) + lines[4] + lines[5][:20])
    suffix = lines[5][20:] + b"".join(lines[6:])
    # A new prompt, followed by an output-only planner step with no visible text.
    prompt = dict(json.loads(lines[0]), step_index=8, content="Continue.")
    planner = {"type": "PLANNER_RESPONSE", "step_index": 9, "output_tokens": 5}
    suffix += "".join(json.dumps(r) + "\n" for r in (prompt, planner)).encode()

    def append_after_context(session_path, **kwargs):
        detail, cursor = read_follow_context(session_path, **kwargs)
        with session_path.open("ab") as stream:
            stream.write(suffix)
        return detail, cursor

    monkeypatch.setattr("siftd.api.peek.read_follow_context", append_after_context)
    assert main(["peek", "agy-demo", "--follow", "--json", "--timeout", "1"]) == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [e["text"] for e in events if e["role"] == "user"] == ["Classify the attached images.", "Continue."]
    assistant = [e for e in events if e["role"] == "assistant"]
    assert [(e["cache_inclusive_input_tokens"], e["output_tokens"]) for e in assistant] == [
        (15_814 + 2_110 + 16_282, 244), (22_630 + 20_381, 222), (2_486 + 20_312, 107), (None, 5),
    ]
    assert [[(t["name"], t["count"]) for t in e["tool_calls"]] for e in assistant] == [
        [("file.read", 2)], [("shell.execute", 1)], [], [],
    ]


def test_antigravity_tool_status_at_declaration_and_after_result(tmp_path, monkeypatch, capsys):
    from conftest import fixture_source

    from siftd.api.peek import read_follow_context

    monkeypatch.setenv("HOME", str(tmp_path))
    path = fixture_source(
        tmp_path, "adapters/antigravity_cli/tokens/input.jsonl",
        ".gemini/antigravity-cli/brain/agy-demo/.system_generated/logs", "transcript_full.jsonl",
    ).as_path
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join(lines[:5]))

    def append_after_context(session_path, **kwargs):
        context = read_follow_context(session_path, **kwargs)
        with session_path.open("ab") as stream:
            stream.writelines(lines[5:])
        return context

    monkeypatch.setattr("siftd.api.peek.read_follow_context", append_after_context)
    assert main(["peek", "agy-demo", "--follow", "--timeout", "1"]) == 0
    rendered = capsys.readouterr().out
    assert "file.read ×2 (success)" in rendered
    assert "shell.execute (pending)" in rendered
    assert main(["peek", "agy-demo"]) == 0
    assert "shell.execute (error)" in capsys.readouterr().out
