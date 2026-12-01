"""Tests for the peek module."""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from siftd.adapters.contract import adapt
from siftd.peek import (
    AmbiguousSessionError,
    SessionDetail,
    find_session_file,
    list_active_sessions,
    read_session_detail,
    tail_session,
)
from siftd.plugin_discovery import PluginInfo


def _make_fake_plugin(name: str, locations: list[str], *, with_peek: bool = True) -> PluginInfo:
    """Create a fake PluginInfo for testing."""
    fake_module = SimpleNamespace(
        NAME=name,
        DEFAULT_LOCATIONS=locations,
        ADAPTER_INTERFACE_VERSION=1,
        HARNESS_LOG_FORMAT="jsonl",
    )

    if with_peek:
        # Add peek hooks that delegate to claude_code adapter
        from siftd.adapters import claude_code
        fake_module.peek_scan = adapt(claude_code).peek_scan
        fake_module.peek_exchanges = adapt(claude_code).peek_exchanges
        fake_module.peek_tail = adapt(claude_code).peek_tail

    return PluginInfo(name=name, origin="builtin", module=fake_module)


def _write_session(path: Path, records: list[dict]) -> None:
    """Write a list of records as JSONL."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        for record in records:
            f.write(json.dumps(record) + "\n")


def _make_user_record(text: str, *, cwd: str = "/test/project", session_id: str = "test-session", timestamp: str = "2025-01-20T10:00:00Z", agent_id: str | None = None) -> dict:
    """Create a user record.

    For subagent records, set agent_id. The session_id in subagent records
    is the parent's session ID (that's how Claude Code works).
    """
    record = {
        "type": "user",
        "sessionId": session_id,
        "cwd": cwd,
        "timestamp": timestamp,
        "message": {
            "role": "user",
            "content": [{"type": "text", "text": text}],
        },
    }
    if agent_id is not None:
        record["agentId"] = agent_id
    return record


def _make_assistant_record(text: str, *, model: str = "claude-opus-4-5-20251101", timestamp: str = "2025-01-20T10:01:00Z", input_tokens: int = 100, output_tokens: int = 50, tool_uses: list[dict] | None = None) -> dict:
    content = [{"type": "text", "text": text}]
    if tool_uses:
        content.extend(tool_uses)
    return {
        "type": "assistant",
        "timestamp": timestamp,
        "message": {
            "role": "assistant",
            "model": model,
            "content": content,
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
            },
        },
    }


def _make_tool_result_record(tool_use_id: str, content: str = "ok", *, timestamp: str = "2025-01-20T10:01:30Z") -> dict:
    return {
        "type": "user",
        "timestamp": timestamp,
        "message": {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": tool_use_id, "content": content},
            ],
        },
    }


@pytest.fixture
def session_dir(tmp_path):
    """Create a temporary directory mimicking Claude Code project structure."""
    project_dir = tmp_path / "projects" / "-test-project"
    project_dir.mkdir(parents=True)
    return project_dir


@pytest.fixture
def sample_session(session_dir):
    """Create a sample session file with multiple exchanges."""
    session_file = session_dir / "abc12345-6789-4def-abcd-ef0123456789.jsonl"
    records = [
        _make_user_record("Hello", timestamp="2025-01-20T10:00:00Z"),
        _make_assistant_record("Hi there!", timestamp="2025-01-20T10:00:05Z"),
        _make_user_record("Add a feature", timestamp="2025-01-20T10:01:00Z", cwd="/test/project"),
        _make_assistant_record(
            "I'll add that feature.",
            timestamp="2025-01-20T10:01:10Z",
            input_tokens=500,
            output_tokens=200,
            tool_uses=[
                {"type": "tool_use", "id": "tu1", "name": "Read", "input": {"path": "/test/file.py"}},
                {"type": "tool_use", "id": "tu2", "name": "Write", "input": {"path": "/test/file.py"}},
            ],
        ),
        _make_tool_result_record("tu1", timestamp="2025-01-20T10:01:20Z"),
        _make_tool_result_record("tu2", timestamp="2025-01-20T10:01:25Z"),
        _make_user_record("Run tests", timestamp="2025-01-20T10:02:00Z"),
        _make_assistant_record(
            "Running tests...",
            timestamp="2025-01-20T10:02:10Z",
            input_tokens=300,
            output_tokens=100,
            tool_uses=[
                {"type": "tool_use", "id": "tu3", "name": "Bash", "input": {"command": "pytest"}},
            ],
        ),
        _make_tool_result_record("tu3", "All tests passed", timestamp="2025-01-20T10:02:30Z"),
    ]
    _write_session(session_file, records)
    return session_file


class TestPeekScan:
    """Tests for adapter peek_scan hooks."""

    def test_claude_code_peek_scan(self, sample_session):
        """Claude Code adapter peek_scan extracts metadata."""
        from siftd.adapters import claude_code as _claude_code
        peek_scan = adapt(_claude_code).peek_scan

        result = peek_scan(sample_session)
        assert result is not None
        assert result.session_id == "test-session"
        assert result.workspace_path == "/test/project"
        assert result.model == "claude-opus-4-5-20251101"
        assert result.exchange_count == 3

    def test_peek_scan_empty_file_returns_none(self, session_dir):
        from siftd.adapters import claude_code as _claude_code
        peek_scan = adapt(_claude_code).peek_scan

        empty = session_dir / "empty.jsonl"
        empty.write_text("")
        assert peek_scan(empty) is None

    def test_peek_scan_assistant_only_session_is_one_promptless_exchange(self, session_dir):
        """The record fold hid a session with no user record from the scan while the exchange list showed it;
        the scan now agrees with the list (and with ingest, which keeps those responses in the preamble)."""
        from siftd.adapters import claude_code as _claude_code
        peek_exchanges = adapt(_claude_code).peek_exchanges
        peek_scan = adapt(_claude_code).peek_scan

        path = session_dir / "no-users.jsonl"
        records = [_make_assistant_record("Solo response")]
        _write_session(path, records)
        result = peek_scan(path)
        assert result is not None and result.exchange_count == 1
        (exchange,) = peek_exchanges(path, 5)
        assert exchange.prompt_text is None and exchange.response_text == "Solo response"

    def test_peek_scan_handles_malformed_json(self, session_dir):
        from siftd.adapters import claude_code as _claude_code
        peek_scan = adapt(_claude_code).peek_scan

        path = session_dir / "bad.jsonl"
        path.write_text(
            '{"type":"user","cwd":"/test","sessionId":"s1","timestamp":"2025-01-20T10:00:00Z",'
            '"message":{"role":"user","content":"hi"}}\n{broken json\n'
        )
        result = peek_scan(path)
        assert result is not None
        assert result.exchange_count == 1

    def test_peek_scan_session_id_from_filename_when_no_record_id(self, session_dir):
        from siftd.adapters import claude_code as _claude_code
        peek_scan = adapt(_claude_code).peek_scan

        path = session_dir / "file-uuid-1234.jsonl"
        record = {
            "type": "user",
            "cwd": "/test",
            "timestamp": "2025-01-20T10:00:00Z",
            "message": {"role": "user", "content": "hi"},
        }
        _write_session(path, [record])
        result = peek_scan(path)
        assert result is not None
        assert result.session_id == "file-uuid-1234"

    def test_peek_scan_detects_subagent_via_agent_id(self, session_dir):
        """peek_scan detects subagents via agentId field.

        For subagents:
        - sessionId in the file is the PARENT's ID
        - agentId identifies this specific subagent
        - session_id is synthesized as "{sessionId}:{agentId}"
        - parent_session_id is the sessionId from records
        """
        from siftd.adapters import claude_code as _claude_code
        peek_scan = adapt(_claude_code).peek_scan

        path = session_dir / "subagent-session.jsonl"
        records = [
            _make_user_record("Hello", session_id="parent-session-123", agent_id="agent-abc"),
            _make_assistant_record("Hi there!"),
        ]
        _write_session(path, records)
        result = peek_scan(path)
        assert result is not None
        # Session ID should be synthesized from sessionId:agentId
        assert result.session_id == "parent-session-123:agent-abc"
        # Parent session ID should be the sessionId from records
        assert result.parent_session_id == "parent-session-123"

    def test_peek_scan_parent_session_id_none_for_main_session(self, sample_session):
        """Main sessions have parent_session_id = None."""
        from siftd.adapters import claude_code as _claude_code
        peek_scan = adapt(_claude_code).peek_scan

        result = peek_scan(sample_session)
        assert result is not None
        assert result.parent_session_id is None
        assert result.attributes == {}

    def test_peek_scan_reads_subagent_meta_json(self, session_dir):
        """A sibling .meta.json enriches a subagent scan with identity attributes."""
        from siftd.adapters import claude_code as _claude_code
        peek_scan = adapt(_claude_code).peek_scan

        sub_dir = session_dir / "parent-session-123" / "subagents"
        path = sub_dir / "agent-reviewer-abc123.jsonl"
        records = [
            _make_user_record("Hello", session_id="parent-session-123", agent_id="agent-abc"),
            _make_assistant_record("Hi there!"),
        ]
        _write_session(path, records)
        meta = {
            "agentType": "reviewer",
            "name": "reviewer",
            "spawnDepth": 1,
            "model": "claude-opus-4-8",
            "teamName": "session-parent",
        }
        (sub_dir / "agent-reviewer-abc123.meta.json").write_text(json.dumps(meta))

        result = peek_scan(path)
        assert result is not None
        assert result.attributes["agent_name"] == "reviewer"
        assert result.attributes["agent_type"] == "reviewer"
        assert result.attributes["spawn_depth"] == "1"
        assert result.attributes["agent_model"] == "claude-opus-4-8"

    def test_peek_scan_meta_model_fills_missing_model_only(self, session_dir):
        """meta.json model never overrides an in-log model."""
        from siftd.adapters import claude_code as _claude_code
        peek_scan = adapt(_claude_code).peek_scan

        sub_dir = session_dir / "parent-session-123" / "subagents"
        path = sub_dir / "agent-x-1.jsonl"
        records = [
            _make_user_record("Hello", session_id="parent-session-123", agent_id="a1"),
            _make_assistant_record("Hi!", model="claude-sonnet-4-5"),
        ]
        _write_session(path, records)
        (sub_dir / "agent-x-1.meta.json").write_text(json.dumps({"model": "claude-opus-4-8"}))

        result = peek_scan(path)
        assert result is not None
        assert result.model == "claude-sonnet-4-5"
        assert result.attributes["agent_model"] == "claude-opus-4-8"

    def test_peek_scan_subagent_without_meta_json(self, session_dir):
        """Missing or malformed .meta.json degrades to a plain subagent scan."""
        from siftd.adapters import claude_code as _claude_code
        peek_scan = adapt(_claude_code).peek_scan

        sub_dir = session_dir / "parent-session-123" / "subagents"
        path = sub_dir / "agent-y-2.jsonl"
        records = [
            _make_user_record("Hello", session_id="parent-session-123", agent_id="a2"),
            _make_assistant_record("Hi!"),
        ]
        _write_session(path, records)

        result = peek_scan(path)
        assert result is not None
        assert result.parent_session_id == "parent-session-123"
        assert not {"agent_name", "agent_type", "agent_model", "spawn_depth"} & set(result.attributes)

        # Malformed meta: same outcome
        (sub_dir / "agent-y-2.meta.json").write_text("{not json")
        result = peek_scan(path)
        assert result is not None
        assert not {"agent_name", "agent_type", "agent_model", "spawn_depth"} & set(result.attributes)


class TestReadSessionDetail:
    """Tests for read_session_detail."""

    def test_returns_detail_with_exchanges(self, sample_session, monkeypatch):
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        detail = read_session_detail(sample_session, last_n=10)
        assert detail is not None
        assert isinstance(detail, SessionDetail)
        assert len(detail.exchanges) == 3
        assert detail.started_at == "2025-01-20T10:00:00Z"

    def test_last_n_limits_exchanges(self, sample_session, monkeypatch):
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        detail = read_session_detail(sample_session, last_n=2)
        assert detail is not None
        assert len(detail.exchanges) == 2
        # Should be the last 2 exchanges
        assert detail.exchanges[0].prompt_text == "Add a feature"
        assert detail.exchanges[1].prompt_text == "Run tests"

    def test_exchange_has_prompt_and_response(self, sample_session, monkeypatch):
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        detail = read_session_detail(sample_session, last_n=10)
        first = detail.exchanges[0]
        assert first.prompt_text == "Hello"
        assert first.response_text == "Hi there!"

    def test_exchange_tracks_tokens(self, sample_session, monkeypatch):
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        detail = read_session_detail(sample_session, last_n=10)
        second = detail.exchanges[1]
        assert second.input_tokens == 500
        assert second.output_tokens == 200

    def test_exchange_tracks_tool_calls_with_canonical_names(self, sample_session, monkeypatch):
        """Tool calls are tracked with canonical names from TOOL_ALIASES."""
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        detail = read_session_detail(sample_session, last_n=10)
        second = detail.exchanges[1]
        # Should have canonical names: file.read, file.write
        tool_names = {name for name, _ in second.tool_calls}
        assert "file.read" in tool_names
        assert "file.write" in tool_names

    def test_tool_result_not_counted_as_exchange(self, sample_session, monkeypatch):
        """Tool result messages should not create new exchanges."""
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        detail = read_session_detail(sample_session, last_n=10)
        # 3 user prompts, not 6 (3 prompts + 3 tool results)
        assert len(detail.exchanges) == 3

    def test_multi_turn_accumulates_tools(self, session_dir, monkeypatch):
        """Multiple assistant turns in one exchange accumulate tool calls."""
        path = session_dir / "multi-turn.jsonl"
        records = [
            _make_user_record("Do something complex", timestamp="2025-01-20T10:00:00Z"),
            _make_assistant_record(
                "First I'll read the file.",
                timestamp="2025-01-20T10:00:05Z",
                input_tokens=100,
                output_tokens=50,
                tool_uses=[
                    {"type": "tool_use", "id": "tu1", "name": "Read", "input": {"file_path": "/a.py"}},
                ],
            ),
            _make_tool_result_record("tu1", "file contents", timestamp="2025-01-20T10:00:10Z"),
            _make_assistant_record(
                "Now I'll edit it.",
                timestamp="2025-01-20T10:00:15Z",
                input_tokens=200,
                output_tokens=100,
                tool_uses=[
                    {"type": "tool_use", "id": "tu2", "name": "Edit", "input": {"file_path": "/a.py"}},
                    {"type": "tool_use", "id": "tu3", "name": "Bash", "input": {"command": "pytest"}},
                ],
            ),
            _make_tool_result_record("tu2", "ok", timestamp="2025-01-20T10:00:20Z"),
            _make_tool_result_record("tu3", "passed", timestamp="2025-01-20T10:00:25Z"),
        ]
        _write_session(path, records)

        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        detail = read_session_detail(path, last_n=10)
        assert detail is not None
        assert len(detail.exchanges) == 1

        ex = detail.exchanges[0]
        # Should keep first non-empty response_text (includes tool placeholders)
        assert ex.response_text is not None
        assert ex.response_text.startswith("First I'll read the file.")
        # Should accumulate tokens across turns
        assert ex.input_tokens == 300
        assert ex.output_tokens == 150
        # Should accumulate all tool calls from both assistant turns
        tool_names = {name for name, _ in ex.tool_calls}
        assert "file.read" in tool_names
        assert "file.edit" in tool_names
        assert "shell.execute" in tool_names
        assert sum(c for _, c in ex.tool_calls) == 3

    def test_assistant_first_exchange(self, session_dir, monkeypatch):
        """Assistant-first sessions still produce exchanges."""
        path = session_dir / "assistant-first.jsonl"
        records = [
            _make_assistant_record("System preface", timestamp="2025-01-20T10:00:00Z"),
            _make_user_record("Hello", timestamp="2025-01-20T10:01:00Z"),
            _make_assistant_record("Hi there", timestamp="2025-01-20T10:01:05Z"),
        ]
        _write_session(path, records)

        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        detail = read_session_detail(path, last_n=10)
        assert detail is not None
        assert len(detail.exchanges) == 2
        assert detail.exchanges[0].prompt_text is None
        assert detail.exchanges[0].response_text == "System preface"
        assert detail.exchanges[1].prompt_text == "Hello"
        assert detail.info.exchange_count == 2

    def test_tool_only_first_turn_skips_placeholder_response(self, session_dir, monkeypatch):
        """Tool-only first assistant turns shouldn't latch onto placeholders."""
        path = session_dir / "tool-only-first.jsonl"
        records = [
            _make_user_record("Do the thing", timestamp="2025-01-20T10:00:00Z"),
            _make_assistant_record(
                "",
                timestamp="2025-01-20T10:00:05Z",
                tool_uses=[
                    {"type": "tool_use", "id": "tu1", "name": "Read", "input": {"file_path": "/a.py"}},
                ],
            ),
            _make_tool_result_record("tu1", "ok", timestamp="2025-01-20T10:00:10Z"),
            _make_assistant_record(
                "Done",
                timestamp="2025-01-20T10:00:15Z",
            ),
        ]
        _write_session(path, records)

        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        detail = read_session_detail(path, last_n=10)
        assert detail is not None
        assert len(detail.exchanges) == 1
        ex = detail.exchanges[0]
        assert ex.response_text == "Done"
        tool_names = {name for name, _ in ex.tool_calls}
        assert "file.read" in tool_names

    def test_nonexistent_file_returns_none(self, session_dir, monkeypatch):
        """Non-existent file returns None (not an exception)."""
        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        path = session_dir / "nonexistent.jsonl"
        result = read_session_detail(path)
        assert result is None

    def test_info_populated(self, sample_session, monkeypatch):
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        detail = read_session_detail(sample_session, last_n=10)
        assert detail.info.session_id == "test-session"
        assert detail.info.workspace_name == "project"
        assert detail.info.exchange_count == 3

    def test_last_n_enforces_minimum_of_1(self, sample_session, monkeypatch):
        """--last 0 or negative values are treated as 1."""
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        detail = read_session_detail(sample_session, last_n=0)
        assert detail is not None
        assert len(detail.exchanges) == 1


class TestTailSession:
    """Tests for tail_session."""

    def test_returns_formatted_lines(self, sample_session, monkeypatch):
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        lines = tail_session(sample_session, lines=3)
        assert len(lines) == 3
        # Each line should be valid JSON (compact format in raw mode)
        for line in lines:
            json.loads(line)

    def test_limits_to_requested_count(self, sample_session, monkeypatch):
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        lines = tail_session(sample_session, lines=2)
        assert len(lines) == 2

    def test_all_lines_when_file_small(self, session_dir, monkeypatch):
        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        path = session_dir / "small.jsonl"
        _write_session(path, [_make_user_record("Hello")])
        lines = tail_session(path, lines=100)
        assert len(lines) == 1

    def test_handles_empty_file(self, session_dir, monkeypatch):
        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        path = session_dir / "empty.jsonl"
        path.write_text("")
        lines = tail_session(path, lines=5)
        assert lines == []

    def test_raw_mode_produces_single_line_json(self, sample_session, monkeypatch):
        """raw=True produces one JSON per line (no newlines in output)."""
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.reader.load_all_adapters",
            lambda: [plugin],
        )
        lines = tail_session(sample_session, lines=3, raw=True)
        for line in lines:
            # Should not contain newlines (compact JSON)
            assert "\n" not in line
            # Should be valid JSON
            json.loads(line)


class TestFindSessionFile:
    """Tests for find_session_file."""

    def test_finds_by_prefix(self, sample_session, monkeypatch):
        """find_session_file locates a file by session ID prefix."""
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )
        result = find_session_file("abc12345")
        assert result is not None
        assert result.name == sample_session.name

    def test_returns_none_for_no_match(self, session_dir, monkeypatch):
        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )
        result = find_session_file("zzzznotfound")
        assert result is None

    def test_raises_for_ambiguous_prefix(self, session_dir, monkeypatch):
        """Ambiguous prefix raises AmbiguousSessionError."""
        # Create two sessions with similar prefixes
        path1 = session_dir / "abc12345-one.jsonl"
        path2 = session_dir / "abc12345-two.jsonl"
        _write_session(path1, [_make_user_record("one")])
        _write_session(path2, [_make_user_record("two")])

        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )

        with pytest.raises(AmbiguousSessionError) as exc_info:
            find_session_file("abc12345")

        assert len(exc_info.value.matches) == 2

    def test_prefers_parent_over_subagents(self, session_dir, monkeypatch):
        """When parent and subagents match, returns parent (not ambiguous)."""
        # Create parent session
        parent_id = "abc12345-parent-session"
        parent_path = session_dir / f"{parent_id}.jsonl"
        _write_session(parent_path, [
            _make_user_record("parent prompt", session_id=parent_id),
            _make_assistant_record("response"),
        ])

        # Create subagent files (sessionId = parent's ID, agentId = unique)
        subagent_dir = session_dir / parent_id / "subagents"
        subagent_dir.mkdir(parents=True)
        for i, agent_id in enumerate(["agent1", "agent2", "agent3"]):
            sub_path = subagent_dir / f"agent-{agent_id}.jsonl"
            _write_session(sub_path, [
                _make_user_record(
                    f"subagent {i} prompt",
                    session_id=parent_id,  # Claude Code sets sessionId to parent's ID
                    agent_id=agent_id,
                ),
                _make_assistant_record("response"),
            ])

        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )

        # Should return parent, not raise AmbiguousSessionError
        result = find_session_file("abc12345")
        assert result is not None
        assert result == parent_path


class TestListActiveSessions:
    """Tests for list_active_sessions."""

    def test_lists_recent_sessions(self, sample_session, monkeypatch):
        """list_active_sessions finds recently modified session files."""
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )
        sessions = list_active_sessions()
        assert len(sessions) == 1
        assert sessions[0].session_id == "test-session"

    def test_filters_by_workspace(self, sample_session, monkeypatch):
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )
        # Should match
        sessions = list_active_sessions(workspace="project")
        assert len(sessions) == 1

        # Should not match
        sessions = list_active_sessions(workspace="nonexistent")
        assert len(sessions) == 0

    def test_filters_by_branch(self, session_dir, monkeypatch):
        """branch filter matches worktree branches by substring."""
        path1 = session_dir / "session1.jsonl"
        path2 = session_dir / "session2.jsonl"
        _write_session(path1, [_make_user_record("one", cwd="/repo/wt-one")])
        _write_session(path2, [_make_user_record("two", cwd="/repo/wt-two")])

        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )

        def fake_get_worktree_branch(path):
            if path and "wt-one" in path:
                return "feature/one"
            if path and "wt-two" in path:
                return "bugfix/two"
            return None

        monkeypatch.setattr(
            "siftd.peek.scanner.get_worktree_branch",
            fake_get_worktree_branch,
        )

        sessions = list_active_sessions(branch="feature")
        assert len(sessions) == 1
        assert sessions[0].branch == "feature/one"

    def test_excludes_old_by_default(self, session_dir, monkeypatch):
        """Sessions older than threshold are excluded by default."""
        import os

        path = session_dir / "old-session.jsonl"
        _write_session(path, [_make_user_record("old")])
        # Set mtime to 3 hours ago
        old_time = time.time() - 10800
        os.utime(path, (old_time, old_time))

        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )
        sessions = list_active_sessions()
        assert len(sessions) == 0

    def test_paths_only_projection_never_parses(self, session_dir, monkeypatch):
        """list_active_session_paths returns file identity without assembling.

        Search's active-session exclusion keys off ingested_files.path; asking
        the scanner for SessionInfo records would parse every live file (a full
        JSONL decode) to project metadata that call site throws away.
        """
        path = session_dir / "live.jsonl"
        _write_session(path, [_make_user_record("live")])
        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )

        def boom(*_args, **_kwargs):
            raise AssertionError("path discovery must not parse session files")

        monkeypatch.setattr("siftd.peek.scanner._scan_session_file", boom)
        from siftd.peek.scanner import list_active_session_paths

        assert list_active_session_paths() == [path]

    def test_paths_only_excludes_old(self, session_dir, monkeypatch):
        """The path projection honours the same mtime threshold as the full scan."""
        import os

        from siftd.peek.scanner import list_active_session_paths

        path = session_dir / "old.jsonl"
        _write_session(path, [_make_user_record("old")])
        old_time = time.time() - 10800
        os.utime(path, (old_time, old_time))
        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )
        assert list_active_session_paths() == []

    def test_include_inactive_shows_old(self, session_dir, monkeypatch):
        """--all flag includes old sessions."""
        import os

        path = session_dir / "old-session.jsonl"
        _write_session(path, [_make_user_record("old")])
        old_time = time.time() - 10800
        os.utime(path, (old_time, old_time))

        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )
        sessions = list_active_sessions(include_inactive=True)
        assert len(sessions) == 1

    def test_sorted_by_most_recent(self, session_dir, monkeypatch):
        """Sessions are sorted most-recent first."""
        import os

        path1 = session_dir / "older.jsonl"
        path2 = session_dir / "newer.jsonl"
        _write_session(path1, [_make_user_record("older", timestamp="2025-01-20T09:00:00Z")])
        _write_session(path2, [_make_user_record("newer", timestamp="2025-01-20T10:00:00Z")])

        now = time.time()
        os.utime(path1, (now - 600, now - 600))  # 10 min ago
        os.utime(path2, (now - 60, now - 60))  # 1 min ago

        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )
        sessions = list_active_sessions()
        assert len(sessions) == 2
        assert sessions[0].file_path.name == "newer.jsonl"
        assert sessions[1].file_path.name == "older.jsonl"

    def test_limit_parameter(self, session_dir, monkeypatch):
        """limit parameter restricts number of sessions returned."""
        path1 = session_dir / "session1.jsonl"
        path2 = session_dir / "session2.jsonl"
        path3 = session_dir / "session3.jsonl"
        _write_session(path1, [_make_user_record("one")])
        _write_session(path2, [_make_user_record("two")])
        _write_session(path3, [_make_user_record("three")])

        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )
        sessions = list_active_sessions(limit=2)
        assert len(sessions) == 2

    def test_only_loads_adapters_with_peek_hooks(self, sample_session, monkeypatch):
        """Only adapters with peek_scan are processed."""
        plugin_with_peek = _make_fake_plugin("with_peek", [str(sample_session.parent.parent)], with_peek=True)
        plugin_without_peek = _make_fake_plugin("without_peek", [str(sample_session.parent.parent)], with_peek=False)

        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin_without_peek, plugin_with_peek],
        )
        sessions = list_active_sessions()
        # Should find session from adapter with peek hooks
        assert len(sessions) == 1
        assert sessions[0].adapter_name == "with_peek"

    def test_workspace_name_disambiguation(self, session_dir, monkeypatch):
        """Workspaces with same basename but different paths are disambiguated."""
        # Create two projects with same name but different parents
        project1 = session_dir / "work" / "api"
        project2 = session_dir / "oss" / "api"
        project1.mkdir(parents=True)
        project2.mkdir(parents=True)

        path1 = session_dir / "session1.jsonl"
        path2 = session_dir / "session2.jsonl"
        _write_session(path1, [_make_user_record("one", cwd=str(project1))])
        _write_session(path2, [_make_user_record("two", cwd=str(project2))])

        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )
        sessions = list_active_sessions()
        assert len(sessions) == 2

        # Workspace names should be disambiguated
        workspace_names = {s.workspace_name for s in sessions}
        assert len(workspace_names) == 2  # Should be unique
        # Both should contain "api" but be different
        for name in workspace_names:
            assert "api" in name


class TestSessionInfoFields:
    """Tests for SessionInfo dataclass fields."""

    def test_preview_available_true_for_adapter_with_hooks(self, sample_session, monkeypatch):
        plugin = _make_fake_plugin("test", [str(sample_session.parent.parent)], with_peek=True)
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )
        sessions = list_active_sessions()
        assert len(sessions) == 1
        assert sessions[0].preview_available is True

    def test_adapter_name_populated(self, sample_session, monkeypatch):
        plugin = _make_fake_plugin("my_adapter", [str(sample_session.parent.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )
        sessions = list_active_sessions()
        assert len(sessions) == 1
        assert sessions[0].adapter_name == "my_adapter"

    def test_parent_session_id_propagated_to_session_info(self, session_dir, monkeypatch):
        """parent_session_id is propagated from PeekScanResult to SessionInfo.

        For Claude Code subagents:
        - agentId field marks it as a subagent
        - sessionId in the record is the parent's ID
        - synthesized session_id is "{sessionId}:{agentId}"
        """
        # Create parent and child sessions
        parent_path = session_dir / "parent.jsonl"
        child_path = session_dir / "child.jsonl"
        _write_session(parent_path, [
            _make_user_record("Main task", session_id="parent-123"),
            _make_assistant_record("Working on it"),
        ])
        # Subagent file: sessionId is parent's ID, agentId identifies the subagent
        _write_session(child_path, [
            _make_user_record("Subtask", session_id="parent-123", agent_id="agent-xyz"),
            _make_assistant_record("Done"),
        ])

        plugin = _make_fake_plugin("test", [str(session_dir.parent)])
        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )
        sessions = list_active_sessions()
        assert len(sessions) == 2

        # Find parent and child by their session IDs
        parent = next((s for s in sessions if s.session_id == "parent-123"), None)
        child = next((s for s in sessions if s.session_id == "parent-123:agent-xyz"), None)
        assert parent is not None
        assert child is not None

        assert parent.parent_session_id is None
        assert child.parent_session_id == "parent-123"


class TestSubagentFiltering:
    """Tests for --main-only and --children filtering."""

    def test_main_only_excludes_subagents(self, session_dir, monkeypatch, capsys):
        """--main-only flag filters out sessions with parent_session_id."""
        from types import SimpleNamespace

        from siftd.cli.peek import cmd_peek

        # Create parent and child sessions
        parent_path = session_dir / "parent.jsonl"
        child_path = session_dir / "child.jsonl"
        _write_session(parent_path, [
            _make_user_record("Main task", session_id="parent-123"),
            _make_assistant_record("Working on it"),
        ])
        _write_session(child_path, [
            _make_user_record("Subtask", session_id="parent-123", agent_id="agent-xyz"),
            _make_assistant_record("Done"),
        ])

        from siftd.adapters import claude_code
        from siftd.plugin_discovery import PluginInfo
        fake_module = SimpleNamespace(
            NAME="test",
            DEFAULT_LOCATIONS=[str(session_dir.parent)],
            ADAPTER_INTERFACE_VERSION=1,
            HARNESS_LOG_FORMAT="jsonl",
            peek_scan=adapt(claude_code).peek_scan,
            peek_exchanges=adapt(claude_code).peek_exchanges,
            peek_tail=adapt(claude_code).peek_tail,
        )
        plugin = PluginInfo(name="test", origin="builtin", module=fake_module)

        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )

        # Run with --main-only --json
        args = SimpleNamespace(
            session_id=None,
            workspace=None,
            all=True,
            limit=None,
            last=None,
            full=False,
            chars=None,
            tail=False,
            tail_lines=20,
            json=True,
            main_only=True,
            children=None,
        )
        result = cmd_peek(args)
        assert result == 0

        import json
        captured = capsys.readouterr()
        sessions = json.loads(captured.out)

        # Should only have parent, not child
        assert len(sessions) == 1
        assert sessions[0]["session_id"] == "parent-123"
        assert sessions[0]["parent_session_id"] is None

    def test_children_filter_shows_only_children(self, session_dir, monkeypatch, capsys):
        """--children flag filters to show only children of specified parent."""
        from types import SimpleNamespace

        from siftd.cli.peek import cmd_peek

        # Create parent and two children
        parent_path = session_dir / "parent.jsonl"
        child1_path = session_dir / "child1.jsonl"
        child2_path = session_dir / "child2.jsonl"
        _write_session(parent_path, [
            _make_user_record("Main task", session_id="parent-123"),
            _make_assistant_record("Working on it"),
        ])
        _write_session(child1_path, [
            _make_user_record("Subtask 1", session_id="parent-123", agent_id="agent-a"),
            _make_assistant_record("Done 1"),
        ])
        _write_session(child2_path, [
            _make_user_record("Subtask 2", session_id="parent-123", agent_id="agent-b"),
            _make_assistant_record("Done 2"),
        ])

        from siftd.adapters import claude_code
        from siftd.plugin_discovery import PluginInfo
        fake_module = SimpleNamespace(
            NAME="test",
            DEFAULT_LOCATIONS=[str(session_dir.parent)],
            ADAPTER_INTERFACE_VERSION=1,
            HARNESS_LOG_FORMAT="jsonl",
            peek_scan=adapt(claude_code).peek_scan,
            peek_exchanges=adapt(claude_code).peek_exchanges,
            peek_tail=adapt(claude_code).peek_tail,
        )
        plugin = PluginInfo(name="test", origin="builtin", module=fake_module)

        monkeypatch.setattr(
            "siftd.peek.scanner.load_all_adapters",
            lambda: [plugin],
        )

        # Run with --children parent-123 --json
        args = SimpleNamespace(
            session_id=None,
            workspace=None,
            all=True,
            limit=None,
            last=None,
            full=False,
            chars=None,
            tail=False,
            tail_lines=20,
            json=True,
            main_only=False,
            children="parent-123",
        )
        result = cmd_peek(args)
        assert result == 0

        import json
        captured = capsys.readouterr()
        sessions = json.loads(captured.out)

        # Should only have children, not parent
        assert len(sessions) == 2
        session_ids = {s["session_id"] for s in sessions}
        assert "parent-123:agent-a" in session_ids
        assert "parent-123:agent-b" in session_ids
        # All should have parent-123 as parent
        for s in sessions:
            assert s["parent_session_id"] == "parent-123"


class TestFindAiderSessionByListedId:
    """Review round 2, finding 4: an id peek lists must be an id a lookup finds.

    Aider's id is a digest of the file's path, so the id never appears in the
    path. ``find_session_file`` skips a file whose path lacks the prefix, which
    made every listed aider session "not found".
    """

    def test_listed_id_and_its_digest_prefix_find_the_file(self, tmp_path, monkeypatch):
        from siftd.adapters import aider

        history = tmp_path / "scan" / "proj" / ".aider.chat.history.md"
        history.parent.mkdir(parents=True)
        history.write_text(
            "# aider chat started at 2025-07-15 14:32:01\n\n"
            "#### write a hello world script\n\nHere it is.\n"
        )
        monkeypatch.setattr(aider, "DEFAULT_LOCATIONS", [str(tmp_path / "scan")])
        plugin = PluginInfo(name="aider", origin="builtin", module=adapt(aider))
        monkeypatch.setattr("siftd.peek.scanner.load_all_adapters", lambda: [plugin])

        listed = adapt(aider).peek_scan(history).session_id
        assert listed.endswith("::2025-07-15 14:32:01")
        assert find_session_file(listed) == history
        digest_prefix = listed.split("::", 1)[0]
        assert find_session_file(digest_prefix) == history
