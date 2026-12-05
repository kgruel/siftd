"""Tests for derivative exchange detection, tagging, search exclusion, backfill, and doctor."""

import json
from contextlib import closing
from dataclasses import dataclass

import pytest
from conftest import conversation_id, tag_names
from fakes.embedding_corpus import use_backend
from painted import Fidelity

from siftd.adapters import codex_cli, pi_agent
from siftd.api import get_conversation
from siftd.api.compat import LEGACY_DERIVATIVE_CONVERSATION_TAG_REMOVAL
from siftd.api.doctor import run_checks
from siftd.api.search import build_index, search_view
from siftd.backfill import DerivativeBackfillResult, backfill_derivative_tags
from siftd.cli import main
from siftd.domain import ContentBlock, Conversation, Harness, Prompt, Response, ToolCall
from siftd.ingestion import ingest_all
from siftd.paths import embeddings_db_path
from siftd.storage.embeddings import open_embeddings_db
from siftd.storage.queries import fetch_conversation_fingerprints
from siftd.storage.sqlite import (
    create_database,
    get_or_create_harness,
    get_or_create_model,
    get_or_create_tool,
    get_or_create_workspace,
    insert_conversation,
    insert_prompt,
    insert_prompt_content,
    insert_response,
    insert_tool_call,
    open_database,
    store_conversation,
)
from siftd.storage.tags import (
    DERIVATIVE_TAG,
    apply_tag,
    get_or_create_tag,
    is_derivative_tool_call,
    remove_tag,
    tag_derivative_exchange,
)


# ---------------------------------------------------------------------------
# Deterministic keyword-axis fake embedding backend
# ---------------------------------------------------------------------------


@dataclass
class KeywordAxisBackend:
    """Maps distinctive tokens to orthogonal unit axes for deterministic vector tests."""

    tokens: tuple[str, ...] = (
        "alpha_origin_token",
        "beta_echo_token",
        "gamma_followup_token",
    )
    name: str = "fastembed"
    model: str = "fake-keyword-axis"

    @property
    def dimension(self) -> int:
        return len(self.tokens) + 1

    def embed_documents(self, texts):
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        vec = [1.0 if tok in text else 0.0 for tok in self.tokens]
        vec.append(0.01 if not any(vec) else 0.0)
        return vec


# ---------------------------------------------------------------------------
# is_derivative_tool_call — pure detection logic
# ---------------------------------------------------------------------------


class TestIsDerivativeToolCall:
    """Unit tests for is_derivative_tool_call()."""

    def test_shell_siftd_ask(self):
        assert is_derivative_tool_call("shell.execute", {"command": "siftd ask 'some query'"})

    def test_shell_siftd_query(self):
        assert is_derivative_tool_call("shell.execute", {"command": "siftd query abc123"})

    def test_shell_siftd_search(self):
        assert is_derivative_tool_call("shell.execute", {"command": "siftd search 'some query'"})

    def test_shell_siftd_ask_with_flags(self):
        assert is_derivative_tool_call("shell.execute", {"command": "siftd ask -w myproject 'query'"})

    def test_shell_cmd_key(self):
        """Some adapters use 'cmd' instead of 'command'."""
        assert is_derivative_tool_call("shell.execute", {"cmd": "siftd ask 'test'"})

    def test_shell_non_matching_command(self):
        assert not is_derivative_tool_call("shell.execute", {"command": "pytest tests/"})

    def test_shell_siftd_other_subcommand(self):
        """siftd ingest, siftd tag, etc. are NOT derivative."""
        assert not is_derivative_tool_call("shell.execute", {"command": "siftd ingest"})
        assert not is_derivative_tool_call("shell.execute", {"command": "siftd tag abc123 foo"})

    @pytest.mark.parametrize(
        "cmd",
        [
            "siftd --db /tmp/past.db search needle",
            "siftd --db=/tmp/past.db --color never query",
            "/usr/local/bin/siftd ask 'prior decision'",
            "./.venv/bin/siftd search needle",
            "cd /repo && FOO=1 siftd search needle | head -n 5",
            "env FOO=1 -u BAR siftd query --limit 5",
            "uv run siftd --db /tmp/past.db search needle",
            "uv run --project /repo siftd query",
            "python -m siftd search needle",
            "python3 -m siftd --db /tmp/past.db ask needle",
            "uv run python3 -m siftd search needle",
            "cd /repo\nsiftd search needle",
        ],
    )
    def test_shell_siftd_parsed_invocations(self, cmd):
        assert is_derivative_tool_call("shell.execute", {"command": cmd})

    @pytest.mark.parametrize(
        "cmd",
        [
            'printf "%s" "siftd search"',
            "echo 'siftd query' | grep siftd",
            'git commit -m "fix siftd search"',
            "siftd --db /tmp/past.db ingest",
            "siftd --version",
            "siftd -h",
            'python -c "print(\'siftd search\')"',
            "cat <<'EOF'\nsiftd search needle\nEOF",
            'echo "siftd search',
            "command -v siftd search",
        ],
    )
    def test_shell_quoted_or_non_retrieval_does_not_match(self, cmd):
        assert not is_derivative_tool_call("shell.execute", {"command": cmd})

    def test_skill_invoke_siftd(self):
        assert is_derivative_tool_call("skill.invoke", {"skill": "siftd"})

    def test_skill_invoke_other(self):
        assert not is_derivative_tool_call("skill.invoke", {"skill": "commit"})

    def test_none_input(self):
        assert not is_derivative_tool_call("shell.execute", None)

    def test_empty_input(self):
        assert not is_derivative_tool_call("shell.execute", {})

    def test_empty_command(self):
        assert not is_derivative_tool_call("shell.execute", {"command": ""})

    def test_unrelated_tool(self):
        assert not is_derivative_tool_call("file.read", {"path": "/tmp/siftd ask"})

    def test_skill_invoke_none_input(self):
        assert not is_derivative_tool_call("skill.invoke", None)

    @pytest.mark.parametrize("tool", ["search", "list_conversations", "show"])
    def test_mcp_retrieval_prefixes(self, tool):
        assert is_derivative_tool_call(f"mcp__siftd__{tool}", {})
        assert is_derivative_tool_call(f"siftd_{tool}", {})
        assert not is_derivative_tool_call(f"other_{tool}", {})
        assert not is_derivative_tool_call(tool, {})

    @pytest.mark.parametrize("tool", ["search", "list_conversations", "show"])
    def test_pi_codemode_siftd_mcp(self, tool):
        code = f"const res = await tools.mcp__siftd__{tool}({{ q: 'auth' }}); return res;"
        assert is_derivative_tool_call("codemode", {"code": code})

    def test_pi_codemode_non_siftd_or_write(self):
        assert not is_derivative_tool_call(
            "codemode",
            {"code": "return await tools.mcp__streams__search_archive({ q: 'auth' });"},
        )
        assert not is_derivative_tool_call(
            "codemode",
            {"code": "return await tools.mcp__siftd__tag({ tags: ['keep'] });"},
        )
        assert not is_derivative_tool_call("codemode", {"code": 123})
        assert not is_derivative_tool_call("codemode", {})


# ---------------------------------------------------------------------------
# tag_derivative_exchange — applies exchange/response tag via DB
# ---------------------------------------------------------------------------


class TestTagDerivativeExchange:
    """Integration tests for tag_derivative_exchange()."""

    @pytest.fixture
    def conn(self, tmp_path):
        db_path = tmp_path / "test.db"
        conn = create_database(db_path)
        harness_id = get_or_create_harness(conn, "test", source="test", log_format="jsonl")
        ws_id = get_or_create_workspace(conn, "/test", "2024-01-01T00:00:00Z")
        model_id = get_or_create_model(conn, "test-model")
        conv_id = insert_conversation(
            conn, external_id="c1", harness_id=harness_id,
            workspace_id=ws_id, started_at="2024-01-01T00:00:00Z",
        )
        self._preamble_r = insert_response(
            conn, conv_id, None, model_id, None, "r0", "2024-01-01T00:00:00Z",
        )
        self._prompt_id = insert_prompt(conn, conv_id, "p1", "2024-01-01T00:00:01Z")
        self._response_id = insert_response(
            conn, conv_id, self._prompt_id, model_id, None, "r1", "2024-01-01T00:00:02Z",
        )
        conn.commit()
        yield conn
        conn.close()

    def test_tags_matching_exchange(self, conn):
        result = tag_derivative_exchange(
            conn, self._prompt_id, self._response_id,
            "shell.execute", {"command": "siftd ask 'test'"},
        )
        assert result is True
        assert DERIVATIVE_TAG in tag_names(conn, "exchange", self._prompt_id)
        assert tag_names(conn, "response", self._response_id) == set()

    def test_tags_preamble_response_when_no_prompt(self, conn):
        result = tag_derivative_exchange(
            conn, None, self._preamble_r,
            "mcp__siftd__search", {"q": "test"},
        )
        assert result is True
        assert DERIVATIVE_TAG in tag_names(conn, "response", self._preamble_r)

    def test_returns_false_for_non_matching(self, conn):
        result = tag_derivative_exchange(
            conn, self._prompt_id, self._response_id,
            "shell.execute", {"command": "git status"},
        )
        assert result is False
        assert tag_names(conn, "exchange", self._prompt_id) == set()

    def test_idempotent(self, conn):
        assert tag_derivative_exchange(
            conn, self._prompt_id, self._response_id,
            "shell.execute", {"command": "siftd ask 'q1'"},
        ) is True
        assert tag_derivative_exchange(
            conn, self._prompt_id, self._response_id,
            "shell.execute", {"command": "siftd ask 'q2'"},
        ) is False

        count = conn.execute(
            "SELECT COUNT(*) as cnt FROM tag_assignments WHERE target_kind='exchange' AND target_id = ?",
            (self._prompt_id,),
        ).fetchone()["cnt"]
        assert count == 1


# ---------------------------------------------------------------------------
# backfill_derivative_tags — retroactive exchange tagging & legacy conversion
# ---------------------------------------------------------------------------


class TestBackfillDerivativeTags:
    """Integration tests for backfill_derivative_tags()."""

    @pytest.fixture
    def db_with_tool_calls(self, tmp_path):
        db_path = tmp_path / "backfill.db"
        conn = create_database(db_path)

        harness_id = get_or_create_harness(conn, "test", source="test", log_format="jsonl")
        ws_id = get_or_create_workspace(conn, "/test", "2024-01-01T00:00:00Z")
        model_id = get_or_create_model(conn, "test-model")
        shell_tool_id = get_or_create_tool(conn, "shell.execute")

        # Conv 1: exchange 1 normal, exchange 2 derivative (siftd ask)
        conv1 = insert_conversation(
            conn, external_id="c1", harness_id=harness_id,
            workspace_id=ws_id, started_at="2024-01-01T00:00:00Z",
        )
        p1_orig = insert_prompt(conn, conv1, "p1a", "2024-01-01T00:00:00Z")
        insert_prompt_content(conn, p1_orig, 0, "text", '{"text": "original"}')
        r1_orig = insert_response(conn, conv1, p1_orig, model_id, None, "r1a", "2024-01-01T00:00:01Z")
        insert_tool_call(conn, r1_orig, conv1, shell_tool_id, "tc1a",
                         json.dumps({"command": "pytest"}), '{"output": "ok"}', "success", "2024-01-01T00:00:01Z")

        p1_deriv = insert_prompt(conn, conv1, "p1b", "2024-01-01T00:01:00Z")
        insert_prompt_content(conn, p1_deriv, 0, "text", '{"text": "search"}')
        r1_deriv = insert_response(conn, conv1, p1_deriv, model_id, None, "r1b", "2024-01-01T00:01:01Z")
        insert_tool_call(conn, r1_deriv, conv1, shell_tool_id, "tc1b",
                         json.dumps({"command": "siftd ask 'some query'"}),
                         '{"output": "results"}', "success", "2024-01-01T00:01:01Z")

        # Conv 2: derivative (siftd query)
        conv2 = insert_conversation(
            conn, external_id="c2", harness_id=harness_id,
            workspace_id=ws_id, started_at="2024-01-02T00:00:00Z",
        )
        p2 = insert_prompt(conn, conv2, "p2", "2024-01-02T00:00:00Z")
        insert_prompt_content(conn, p2, 0, "text", '{"text": "query"}')
        r2 = insert_response(conn, conv2, p2, model_id, None, "r2", "2024-01-02T00:00:01Z")
        insert_tool_call(conn, r2, conv2, shell_tool_id, "tc2",
                         json.dumps({"command": "siftd query abc123"}),
                         '{"output": "details"}', "success", "2024-01-02T00:00:01Z")

        # Conv 3: normal (pytest), no retrieval
        conv3 = insert_conversation(
            conn, external_id="c3", harness_id=harness_id,
            workspace_id=ws_id, started_at="2024-01-03T00:00:00Z",
        )
        p3 = insert_prompt(conn, conv3, "p3", "2024-01-03T00:00:00Z")
        insert_prompt_content(conn, p3, 0, "text", '{"text": "run tests"}')
        r3 = insert_response(conn, conv3, p3, model_id, None, "r3", "2024-01-03T00:00:01Z")
        insert_tool_call(conn, r3, conv3, shell_tool_id, "tc3",
                         json.dumps({"command": "pytest tests/"}),
                         '{"output": "OK"}', "success", "2024-01-03T00:00:01Z")

        conn.commit()
        ids = {
            "conv1": conv1, "p1_orig": p1_orig, "p1_deriv": p1_deriv,
            "conv2": conv2, "p2": p2,
            "conv3": conv3, "p3": p3,
        }
        conn.close()
        return db_path, ids

    def test_backfill_tags_derivative_exchanges_only(self, db_with_tool_calls):
        db_path, ids = db_with_tool_calls
        conn = open_database(db_path)
        assert backfill_derivative_tags(conn) == DerivativeBackfillResult(exchanges_tagged=2, legacy_tags_removed=0)

        assert DERIVATIVE_TAG in tag_names(conn, "exchange", ids["p1_deriv"])
        assert DERIVATIVE_TAG in tag_names(conn, "exchange", ids["p2"])
        assert tag_names(conn, "exchange", ids["p1_orig"]) == set()
        assert tag_names(conn, "exchange", ids["p3"]) == set()
        assert tag_names(conn, "conversation", ids["conv1"]) == set()
        conn.close()

    def test_backfill_is_idempotent(self, db_with_tool_calls):
        db_path, _ = db_with_tool_calls
        conn = open_database(db_path)
        assert backfill_derivative_tags(conn) == DerivativeBackfillResult(2, 0)
        assert backfill_derivative_tags(conn) == DerivativeBackfillResult(0, 0)
        conn.close()

    def test_backfill_converts_reproducible_legacy_and_keeps_unconvertible(self, db_with_tool_calls):
        db_path, ids = db_with_tool_calls
        conn = open_database(db_path)
        tag_id = get_or_create_tag(conn, DERIVATIVE_TAG)
        # Conv1 has a reproducible retrieval call; Conv3 does NOT (unconvertible legacy tag).
        apply_tag(conn, "conversation", ids["conv1"], tag_id)
        apply_tag(conn, "conversation", ids["conv3"], tag_id)
        conn.commit()

        # First run converts conv1 (1 legacy tag removed) and tags both exchanges (2).
        assert backfill_derivative_tags(conn) == DerivativeBackfillResult(exchanges_tagged=2, legacy_tags_removed=1)
        assert DERIVATIVE_TAG in tag_names(conn, "exchange", ids["p1_deriv"])
        assert DERIVATIVE_TAG not in tag_names(conn, "conversation", ids["conv1"])
        assert DERIVATIVE_TAG in tag_names(conn, "conversation", ids["conv3"])
        assert tag_names(conn, "exchange", ids["p3"]) == set()

        # Second run is a no-op; unconvertible tag stays put.
        assert backfill_derivative_tags(conn) == DerivativeBackfillResult(0, 0)
        assert DERIVATIVE_TAG in tag_names(conn, "conversation", ids["conv3"])
        conn.close()

    def test_backfill_reports_legacy_removal_when_exchanges_already_tagged(self, db_with_tool_calls, capsys):
        db_path, ids = db_with_tool_calls
        conn = open_database(db_path)
        tag_id = get_or_create_tag(conn, DERIVATIVE_TAG)
        apply_tag(conn, "exchange", ids["p1_deriv"], tag_id)
        apply_tag(conn, "exchange", ids["p2"], tag_id)
        apply_tag(conn, "conversation", ids["conv1"], tag_id)
        conn.commit()
        conn.close()

        assert main(["--db", str(db_path), "backfill", "--derivative-tags"]) == 0
        out = capsys.readouterr().out
        assert "Removed 1 legacy conversation tag(s)" in out

        with closing(open_database(db_path, read_only=True)) as check_conn:
            assert tag_names(check_conn, "conversation", ids["conv1"]) == set()

    def test_backfill_returns_zero_when_no_tools(self, tmp_path):
        db_path = tmp_path / "empty.db"
        conn = create_database(db_path)
        conn.commit()
        assert backfill_derivative_tags(conn) == DerivativeBackfillResult(0, 0)
        conn.close()


@pytest.mark.parametrize("backfill", [False, True], ids=["ingest", "backfill"])
def test_codex_mcp_calls_mark_derivative_exchanges(tmp_path, monkeypatch, backfill):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(codex_cli, "DEFAULT_LOCATIONS", [str(sessions)])
    calls = [
        ("mcp__siftd__search", {"q": "index drift"}, True),
        ("mcp__siftd__list_conversations", {}, True),
        ("mcp__siftd__show", {"id": "example"}, True),
        ("mcp__other__search", {"q": "index drift"}, False),
        ("mcp__siftd__search_status", {}, False),
    ]
    timestamp = "2026-11-25T18:00:00Z"
    for index, (tool, arguments, _) in enumerate(calls):
        records = [
            ("session_meta", {"id": f"session-{index}", "cwd": "/test/project"}),
            ("response_item", {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "Review past work"}],
            }),
            ("response_item", {
                "type": "function_call",
                "name": tool,
                "call_id": "call-1",
                "arguments": json.dumps(arguments),
            }),
            ("response_item", {
                "type": "function_call_output",
                "call_id": "call-1",
                "output": '{"results": []}',
            }),
        ]
        (sessions / f"rollout-{index}.jsonl").write_text(
            "".join(
                json.dumps({"timestamp": timestamp, "type": kind, "payload": payload}) + "\n"
                for kind, payload in records
            ),
            encoding="utf-8",
        )

    with closing(create_database(tmp_path / "mcp.db")) as conn:
        stats = ingest_all(conn, [codex_cli], filter_binary=False)
        assert stats.conversations == stats.tool_calls == len(calls)
        ids = [
            conversation_id(conn, f"{codex_cli.NAME}::session-{index}")
            for index in range(len(calls))
        ]
        assert all(ids)

        prompt_ids = [
            conn.execute(
                "SELECT id FROM events WHERE conversation_id = ? AND kind = 'prompt'",
                (cid,),
            ).fetchone()["id"]
            for cid in ids
        ]

        if backfill:
            tag_id = get_or_create_tag(conn, DERIVATIVE_TAG)
            for pid in prompt_ids:
                remove_tag(conn, "exchange", pid, tag_id)
            assert backfill_derivative_tags(conn) == DerivativeBackfillResult(3, 0)
            assert backfill_derivative_tags(conn) == DerivativeBackfillResult(0, 0)

        for cid, pid, (tool, _, derivative) in zip(ids, prompt_ids, calls, strict=True):
            assert tag_names(conn, "conversation", cid) == set(), tool
            assert (DERIVATIVE_TAG in tag_names(conn, "exchange", pid)) == derivative, tool


@pytest.mark.parametrize("backfill", [False, True], ids=["ingest", "backfill"])
def test_pi_codemode_mcp_calls_mark_derivative_exchanges(tmp_path, monkeypatch, backfill):
    sessions = tmp_path / ".pi" / "agent" / "sessions"
    sessions.mkdir(parents=True)
    monkeypatch.setattr(pi_agent, "DEFAULT_LOCATIONS", [str(sessions)])

    lines = [
        {"type": "session", "id": "pi-codemode-1", "timestamp": "2026-12-01T10:00:00Z", "cwd": "/test/proj"},
        # Exchange 1: codemode calling non-siftd MCP server -> NOT derivative
        {"type": "message", "timestamp": "2026-12-01T10:00:01Z", "message": {"role": "user", "content": "Check streams"}},
        {
            "type": "message",
            "timestamp": "2026-12-01T10:00:02Z",
            "message": {
                "role": "assistant",
                "content": [{
                    "type": "toolCall",
                    "id": "call-1",
                    "name": "codemode",
                    "arguments": {"code": "return await tools.mcp__streams__search_archive({ q: 'x' });"},
                }],
            },
        },
        {"type": "message", "timestamp": "2026-12-01T10:00:03Z", "message": {"role": "toolResult", "toolCallId": "call-1", "content": [{"type": "text", "text": "ok"}]}},
        # Exchange 2: codemode calling mcp__siftd__search -> derivative
        {"type": "message", "timestamp": "2026-12-01T10:01:01Z", "message": {"role": "user", "content": "Search past work"}},
        {
            "type": "message",
            "timestamp": "2026-12-01T10:01:02Z",
            "message": {
                "role": "assistant",
                "content": [{
                    "type": "toolCall",
                    "id": "call-2",
                    "name": "codemode",
                    "arguments": {"code": "return await tools.mcp__siftd__search({ q: 'auth' });"},
                }],
            },
        },
        {"type": "message", "timestamp": "2026-12-01T10:01:03Z", "message": {"role": "toolResult", "toolCallId": "call-2", "content": [{"type": "text", "text": "ok"}]}},
    ]
    (sessions / "codemode.jsonl").write_text(
        "".join(json.dumps(line) + "\n" for line in lines),
        encoding="utf-8",
    )

    with closing(create_database(tmp_path / "pi.db")) as conn:
        stats = ingest_all(conn, [pi_agent], filter_binary=False)
        assert stats.conversations == 1
        cid = conversation_id(conn, f"{pi_agent.NAME}::pi-codemode-1")
        assert cid is not None
        prompts = [
            row["id"]
            for row in conn.execute(
                "SELECT id FROM events WHERE conversation_id = ? AND kind = 'prompt' ORDER BY sequence",
                (cid,),
            ).fetchall()
        ]
        assert len(prompts) == 2

        if backfill:
            tag_id = get_or_create_tag(conn, DERIVATIVE_TAG)
            remove_tag(conn, "exchange", prompts[1], tag_id)
            assert backfill_derivative_tags(conn) == DerivativeBackfillResult(1, 0)
            assert backfill_derivative_tags(conn) == DerivativeBackfillResult(0, 0)

        assert tag_names(conn, "conversation", cid) == set()
        assert tag_names(conn, "exchange", prompts[0]) == set()
        assert DERIVATIVE_TAG in tag_names(conn, "exchange", prompts[1])


# ---------------------------------------------------------------------------
# End-to-end search exclusion: FTS, semantic, hybrid (narrow & RRF), compat
# ---------------------------------------------------------------------------


def _write_three_exchange_session(sessions_dir, *, pad_tokens: bool = False):
    """Write a Codex session with original, retrieval-echo, and later-original exchanges."""
    filler = (" paddingword" * 280) if pad_tokens else ""
    records = [
        ("session_meta", {"id": "mixed-session", "cwd": "/test/project"}),
        # Exchange 1: original work (with a clean tool call so a tool_summary chunk is built)
        ("response_item", {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": f"Investigate alpha_origin_token.{filler}"}],
        }),
        ("response_item", {
            "type": "function_call",
            "name": "exec_command",
            "call_id": "call-clean",
            "arguments": json.dumps({"cmd": "ls helper.py"}),
        }),
        ("response_item", {
            "type": "function_call_output",
            "call_id": "call-clean",
            "output": "helper.py",
        }),
        ("response_item", {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": f"Fixed alpha_origin_token in module A.{filler}"}],
        }),
        # Exchange 2: retrieval call + echo of retrieved token
        ("response_item", {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": f"Look up prior notes.{filler}"}],
        }),
        ("response_item", {
            "type": "function_call",
            "name": "mcp__siftd__search",
            "call_id": "call-retrieve",
            "arguments": json.dumps({"q": "beta_echo_token"}),
        }),
        ("response_item", {
            "type": "function_call_output",
            "call_id": "call-retrieve",
            "output": '{"results": [{"text": "beta_echo_token"}]}',
        }),
        ("response_item", {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": f"Prior session mentioned beta_echo_token.{filler}"}],
        }),
        # Exchange 3: later original work
        ("response_item", {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": f"Now design gamma_followup_token.{filler}"}],
        }),
        ("response_item", {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": f"Implemented gamma_followup_token cleanly.{filler}"}],
        }),
    ]
    (sessions_dir / "rollout-mixed.jsonl").write_text(
        "".join(
            json.dumps({"timestamp": "2026-12-01T12:00:00Z", "type": kind, "payload": payload}) + "\n"
            for kind, payload in records
        ),
        encoding="utf-8",
    )


class TestDerivativeExchangeSearchExclusion:
    """Observable contract: derivative exchanges are excluded; original turns stay findable."""

    def test_fts_search_and_show_contract(self, tmp_path, monkeypatch):
        sessions = tmp_path / "sessions"
        sessions.mkdir()
        monkeypatch.setattr(codex_cli, "DEFAULT_LOCATIONS", [str(sessions)])
        _write_three_exchange_session(sessions, pad_tokens=False)

        db_path = tmp_path / "siftd.db"
        with closing(create_database(db_path)) as conn:
            ingest_all(conn, [codex_cli], filter_binary=False)
            cid = conversation_id(conn, f"{codex_cli.NAME}::mixed-session")
            assert cid is not None

        # Original exchanges 1 & 3 are findable; echo token in exchange 2 is excluded.
        sv_alpha = search_view("alpha_origin_token", db_path=db_path, mode="fts", exclude_active=False)
        sv_gamma = search_view("gamma_followup_token", db_path=db_path, mode="fts", exclude_active=False)
        sv_beta = search_view("beta_echo_token", db_path=db_path, mode="fts", exclude_active=False)
        assert sv_alpha.results and {r["conversation_id"] for r in sv_alpha.results} == {cid}
        assert sv_gamma.results and {r["conversation_id"] for r in sv_gamma.results} == {cid}
        assert sv_beta.results == []

        # include_derivative=True surfaces the echoed token.
        sv_beta_inc = search_view(
            "beta_echo_token", db_path=db_path, mode="fts",
            exclude_active=False, include_derivative=True,
        )
        assert sv_beta_inc.results and {r["conversation_id"] for r in sv_beta_inc.results} == {cid}

        # Context reads (get_conversation / show) are unaffected and return all 3 exchanges.
        detail = get_conversation(cid, db_path=db_path, fidelity=Fidelity(depth=3))
        assert detail is not None
        assert len(detail.turns) == 3

    @pytest.mark.parametrize("mode,strategy", [
        ("semantic", None),
        ("hybrid", "narrow"),
        ("hybrid", "rrf"),
    ])
    def test_semantic_and_hybrid_exclude_derivative_exchanges(self, tmp_path, monkeypatch, mode, strategy):
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        monkeypatch.setenv("SIFTD_SERVE_DELEGATE", "0")
        if strategy is not None:
            monkeypatch.setenv("SIFTD_HYBRID_STRATEGY", strategy)

        sessions = tmp_path / "sessions"
        sessions.mkdir()
        monkeypatch.setattr(codex_cli, "DEFAULT_LOCATIONS", [str(sessions)])
        _write_three_exchange_session(sessions, pad_tokens=True)

        db_path = tmp_path / "data" / "siftd" / "siftd.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(create_database(db_path)) as conn:
            ingest_all(conn, [codex_cli], filter_binary=False)
            cid = conversation_id(conn, f"{codex_cli.NAME}::mixed-session")
            assert cid is not None

        backend = KeywordAxisBackend()
        use_backend(monkeypatch, backend)
        embed_db = embeddings_db_path()
        build_index(db_path=db_path, embed_db_path=embed_db)

        sv_alpha = search_view(
            "alpha_origin_token", db_path=db_path, embed_db=embed_db,
            mode=mode, threshold=0.5, exclude_active=False, embed_backend=backend,
        )
        sv_gamma = search_view(
            "gamma_followup_token", db_path=db_path, embed_db=embed_db,
            mode=mode, threshold=0.5, exclude_active=False, embed_backend=backend,
        )
        sv_beta = search_view(
            "beta_echo_token", db_path=db_path, embed_db=embed_db,
            mode=mode, threshold=0.5, exclude_active=False, embed_backend=backend,
        )
        assert sv_alpha.results and {r["conversation_id"] for r in sv_alpha.results} == {cid}
        assert sv_gamma.results and {r["conversation_id"] for r in sv_gamma.results} == {cid}
        assert sv_beta.results == []
        assert not any("beta_echo_token" in r["text"] for r in sv_alpha.results + sv_gamma.results)

        sv_beta_inc = search_view(
            "beta_echo_token", db_path=db_path, embed_db=embed_db,
            mode=mode, threshold=0.5, exclude_active=False,
            include_derivative=True, embed_backend=backend,
        )
        assert sv_beta_inc.results and {r["conversation_id"] for r in sv_beta_inc.results} == {cid}

    def test_multi_exchange_window_spanning_derivative_is_excluded(self, tmp_path, monkeypatch):
        """An exchange-window chunk overlapping a derivative exchange is excluded as a whole."""
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        monkeypatch.setenv("SIFTD_SERVE_DELEGATE", "0")

        sessions = tmp_path / "sessions"
        sessions.mkdir()
        monkeypatch.setattr(codex_cli, "DEFAULT_LOCATIONS", [str(sessions)])
        # Short exchanges -> chunker packs all 3 into one multi-exchange window chunk.
        _write_three_exchange_session(sessions, pad_tokens=False)

        db_path = tmp_path / "data" / "siftd" / "siftd.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(create_database(db_path)) as conn:
            ingest_all(conn, [codex_cli], filter_binary=False)
            cid = conversation_id(conn, f"{codex_cli.NAME}::mixed-session")
            assert cid is not None
            ex1_prompt = conn.execute(
                "SELECT id FROM events WHERE conversation_id = ? AND kind = 'prompt' ORDER BY sequence LIMIT 1",
                (cid,),
            ).fetchone()[0]
            ex1_event_ids = {ex1_prompt} | {
                r[0]
                for r in conn.execute(
                    "SELECT id FROM events WHERE parent_id = ?",
                    (ex1_prompt,),
                ).fetchall()
            }

        backend = KeywordAxisBackend()
        use_backend(monkeypatch, backend)
        embed_db = embeddings_db_path()
        build_index(db_path=db_path, embed_db_path=embed_db)

        with closing(open_embeddings_db(embed_db, read_only=True)) as econn:
            summary_count = econn.execute(
                "SELECT COUNT(*) FROM chunks WHERE conversation_id = ? AND chunk_type = 'tool_summary'",
                (cid,),
            ).fetchone()[0]
            assert summary_count == 1

        # In semantic mode, the combined chunk touches a derivative exchange, so it is excluded.
        sv_sem = search_view(
            "alpha_origin_token", db_path=db_path, embed_db=embed_db,
            mode="semantic", threshold=0.5, exclude_active=False, embed_backend=backend,
        )
        assert sv_sem.results == []

        # include_derivative=True returns the combined chunk.
        sv_sem_inc = search_view(
            "alpha_origin_token", db_path=db_path, embed_db=embed_db,
            mode="semantic", threshold=0.5, exclude_active=False,
            include_derivative=True, embed_backend=backend,
        )
        assert sv_sem_inc.results and {r["conversation_id"] for r in sv_sem_inc.results} == {cid}
        assert any("beta_echo_token" in r["text"] for r in sv_sem_inc.results)

        # In both narrow and RRF hybrid modes, an FTS hit on the innocent exchange 1
        # must NOT resurrect the tainted multi-exchange chunk (which holds beta_echo_token)
        # and must NOT be displaced by the unaddressable tool_summary chunk.
        for strategy in ("narrow", "rrf"):
            monkeypatch.setenv("SIFTD_HYBRID_STRATEGY", strategy)
            sv_hyb = search_view(
                "alpha_origin_token", db_path=db_path, embed_db=embed_db,
                mode="hybrid", exclude_active=False, embed_backend=backend,
            )
            assert [r["conversation_id"] for r in sv_hyb.results] == [cid], strategy
            hit = sv_hyb.results[0]
            assert hit["chunk_type"] != "tool_summary", strategy
            assert "alpha_origin_token" in hit["text"], strategy
            assert "beta_echo_token" not in hit["text"], strategy
            assert hit["event_id"] in ex1_event_ids, strategy
            assert hit["turn_index"] == 0, strategy

    def test_rrf_tool_summary_cannot_outrank_masked_window_fts_entrant(self, tmp_path, monkeypatch):
        """Even when tool_summary has a higher vector rank than keyword rank, clean FTS entrant wins."""
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        monkeypatch.setenv("SIFTD_SERVE_DELEGATE", "0")
        monkeypatch.setenv("SIFTD_HYBRID_STRATEGY", "rrf")

        db_path = tmp_path / "data" / "siftd" / "siftd.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        harness = Harness(name="test", source="test", log_format="jsonl")

        # Conv 1 (mixed short session): has clean tool_summary matching alpha_origin_token via filename,
        # plus masked window spanning exchange 1 + derivative exchange 2.
        mixed = Conversation(
            external_id="mixed-non-tie",
            harness=harness,
            started_at="2026-12-01T00:00:00Z",
            prompts=[
                Prompt(
                    external_id="p1",
                    timestamp="2026-12-01T00:00:00Z",
                    content=[ContentBlock(block_type="text", content={"text": "Note about alpha_origin_token"})],
                    responses=[
                        Response(
                            external_id="r1",
                            timestamp="2026-12-01T00:00:01Z",
                            model="test-model",
                            tool_calls=[
                                ToolCall(
                                    external_id="tc1",
                                    tool_name="file.read",
                                    input={"file_path": "/repo/alpha_origin_token.py"},
                                    status="success",
                                )
                            ],
                            content=[ContentBlock(block_type="text", content={"text": "Checked file"})],
                        )
                    ],
                ),
                Prompt(
                    external_id="p2",
                    timestamp="2026-12-01T00:01:00Z",
                    content=[ContentBlock(block_type="text", content={"text": "Retrieve"})],
                    responses=[
                        Response(
                            external_id="r2",
                            timestamp="2026-12-01T00:01:01Z",
                            model="test-model",
                            tool_calls=[
                                ToolCall(
                                    external_id="tc2",
                                    tool_name="mcp__siftd__search",
                                    input={"q": "beta_echo_token"},
                                    status="success",
                                )
                            ],
                            content=[ContentBlock(block_type="text", content={"text": "Echoed beta_echo_token"})],
                        )
                    ],
                ),
            ],
        )
        # Conv 2: stronger BM25 match (repeats alpha_origin_token) so mixed's FTS hit has keyword_rank >= 2,
        # while mixed's tool_summary gets vector_rank = 1 (or 2) ahead of mixed's FTS rank.
        stronger_fts = Conversation(
            external_id="stronger-fts",
            harness=harness,
            started_at="2026-12-01T00:02:00Z",
            prompts=[
                Prompt(
                    external_id="p-strong",
                    timestamp="2026-12-01T00:02:00Z",
                    content=[ContentBlock(block_type="text", content={"text": "alpha_origin_token alpha_origin_token alpha_origin_token"})],
                    responses=[
                        Response(
                            external_id="r-strong",
                            timestamp="2026-12-01T00:02:01Z",
                            model="test-model",
                            content=[ContentBlock(block_type="text", content={"text": "alpha_origin_token repeated"})],
                        )
                    ],
                )
            ],
        )
        with closing(create_database(db_path)) as conn:
            mixed_id = store_conversation(conn, mixed, commit=False)
            strong_id = store_conversation(conn, stronger_fts, commit=True)

        backend = KeywordAxisBackend(tokens=("alpha_origin_token", "beta_echo_token"))
        use_backend(monkeypatch, backend)
        embed_db = embeddings_db_path()
        build_index(db_path=db_path, embed_db_path=embed_db)

        sv = search_view(
            "alpha_origin_token", db_path=db_path, embed_db=embed_db,
            mode="hybrid", n=10, exclude_active=False, embed_backend=backend,
        )
        by_conv = {r["conversation_id"]: r for r in sv.results}
        assert set(by_conv) == {mixed_id, strong_id}
        mixed_hit = by_conv[mixed_id]
        assert mixed_hit["chunk_type"] != "tool_summary"
        assert "alpha_origin_token" in mixed_hit["text"]
        assert mixed_hit["event_id"] is not None
        assert mixed_hit["turn_index"] == 0

    def test_unconvertible_legacy_conversation_tag_still_excludes(self, tmp_path, monkeypatch):
        """Legacy conversation-level siftd:derivative tags stay excluded until LEGACY_DERIVATIVE_CONVERSATION_TAG_REMOVAL."""
        assert LEGACY_DERIVATIVE_CONVERSATION_TAG_REMOVAL == "1.0.0"

        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        monkeypatch.setenv("SIFTD_SERVE_DELEGATE", "0")

        db_path = tmp_path / "data" / "siftd" / "siftd.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = create_database(db_path)
        hid = get_or_create_harness(conn, "test", source="test", log_format="jsonl")
        wid = get_or_create_workspace(conn, "/proj", "2026-12-01T00:00:00Z")
        mid = get_or_create_model(conn, "test-model")
        cid = insert_conversation(
            conn, external_id="legacy-conv", harness_id=hid,
            workspace_id=wid, started_at="2026-12-01T00:00:00Z",
        )
        pid = insert_prompt(conn, cid, "p1", "2026-12-01T00:00:00Z")
        insert_prompt_content(conn, pid, 0, "text", '{"text": "alpha_origin_token question"}')
        rid = insert_response(conn, cid, pid, mid, None, "r1", "2026-12-01T00:00:01Z")
        from siftd.storage.fts import index_conversations
        from siftd.storage.sqlite import insert_response_content
        insert_response_content(conn, rid, 0, "text", '{"text": "alpha_origin_token answer"}')
        apply_tag(conn, "conversation", cid, get_or_create_tag(conn, DERIVATIVE_TAG))
        index_conversations(conn, [cid])
        conn.commit()

        # Backfill leaves the unconvertible legacy tag untouched.
        assert backfill_derivative_tags(conn) == DerivativeBackfillResult(0, 0)
        assert DERIVATIVE_TAG in tag_names(conn, "conversation", cid)
        conn.close()

        backend = KeywordAxisBackend()
        use_backend(monkeypatch, backend)
        embed_db = embeddings_db_path()
        build_index(db_path=db_path, embed_db_path=embed_db)

        for mode in ("fts", "semantic"):
            sv_excl = search_view(
                "alpha_origin_token", db_path=db_path, embed_db=embed_db,
                mode=mode, exclude_active=False, embed_backend=backend,
            )
            assert sv_excl.results == []

            sv_inc = search_view(
                "alpha_origin_token", db_path=db_path, embed_db=embed_db,
                mode=mode, exclude_active=False, include_derivative=True, embed_backend=backend,
            )
            assert sv_inc.results and {r["conversation_id"] for r in sv_inc.results} == {cid}


def test_codex_exec_command_shell_detection_end_to_end(tmp_path, monkeypatch):
    """Ingested Codex exec_command tags `siftd --db ... search` and leaves `printf` clean."""
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(codex_cli, "DEFAULT_LOCATIONS", [str(sessions)])

    records = [
        ("session_meta", {"id": "shell-detect", "cwd": "/test/project"}),
        ("response_item", {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "Print command string"}],
        }),
        ("response_item", {
            "type": "function_call",
            "name": "exec_command",
            "call_id": "call-printf",
            "arguments": json.dumps({"cmd": 'printf "%s" "siftd search"'}),
        }),
        ("response_item", {
            "type": "function_call_output",
            "call_id": "call-printf",
            "output": "siftd search",
        }),
        ("response_item", {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "Printed quoted_clean_token"}],
        }),
        ("response_item", {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "Run real siftd search"}],
        }),
        ("response_item", {
            "type": "function_call",
            "name": "exec_command",
            "call_id": "call-siftd",
            "arguments": json.dumps({"cmd": "siftd --db /tmp/past.db search needle"}),
        }),
        ("response_item", {
            "type": "function_call_output",
            "call_id": "call-siftd",
            "output": "hit",
        }),
        ("response_item", {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "Echoed real_shell_echo_token"}],
        }),
    ]
    (sessions / "rollout-shell.jsonl").write_text(
        "".join(
            json.dumps({"timestamp": "2026-12-01T12:00:00Z", "type": kind, "payload": payload}) + "\n"
            for kind, payload in records
        ),
        encoding="utf-8",
    )

    db_path = tmp_path / "siftd.db"
    with closing(create_database(db_path)) as conn:
        ingest_all(conn, [codex_cli], filter_binary=False)
        cid = conversation_id(conn, f"{codex_cli.NAME}::shell-detect")
        assert cid is not None
        prompts = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM events WHERE conversation_id = ? AND kind = 'prompt' ORDER BY sequence",
                (cid,),
            ).fetchall()
        ]
        assert len(prompts) == 2
        assert tag_names(conn, "exchange", prompts[0]) == set()
        assert DERIVATIVE_TAG in tag_names(conn, "exchange", prompts[1])

    sv_clean = search_view("quoted_clean_token", db_path=db_path, mode="fts", exclude_active=False)
    assert [r["conversation_id"] for r in sv_clean.results] == [cid]

    sv_echo = search_view("real_shell_echo_token", db_path=db_path, mode="fts", exclude_active=False)
    assert sv_echo.results == []


def test_preamble_turn_marks_all_responses_and_excludes_same_turn_echoes(tmp_path, monkeypatch):
    """A derivative call in a promptless preamble turn marks the whole folded turn."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("SIFTD_SERVE_DELEGATE", "0")

    db_path = tmp_path / "data" / "siftd" / "siftd.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conv = Conversation(
        external_id="preamble-echo",
        harness=Harness(name="test", source="test", log_format="jsonl"),
        started_at="2026-12-01T00:00:00Z",
        preamble=[
            Response(
                external_id="r0",
                timestamp="2026-12-01T00:00:00Z",
                model="test-model",
                tool_calls=[
                    ToolCall(
                        external_id="tc0",
                        tool_name="mcp__siftd__search",
                        input={"q": "x"},
                        status="success",
                    )
                ],
                content=[ContentBlock(block_type="text", content={"text": "Searching prior notes."})],
            ),
            Response(
                external_id="r1",
                timestamp="2026-12-01T00:00:01Z",
                model="test-model",
                content=[ContentBlock(block_type="text", content={"text": "Echoed preamble_echo_token"})],
            ),
        ],
    )
    with closing(create_database(db_path)) as conn:
        cid = store_conversation(conn, conv, commit=True)
        resp_ids = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM events WHERE conversation_id = ? AND kind = 'response' ORDER BY sequence",
                (cid,),
            ).fetchall()
        ]
        assert len(resp_ids) == 2
        for rid in resp_ids:
            assert DERIVATIVE_TAG in tag_names(conn, "response", rid)

        # Remove tag on the second preamble response; backfill restores the whole folded turn.
        tag_id = get_or_create_tag(conn, DERIVATIVE_TAG)
        remove_tag(conn, "response", resp_ids[1], tag_id)
        conn.commit()
        assert backfill_derivative_tags(conn) == DerivativeBackfillResult(1, 0)
        assert DERIVATIVE_TAG in tag_names(conn, "response", resp_ids[1])

    backend = KeywordAxisBackend(tokens=("preamble_echo_token",))
    use_backend(monkeypatch, backend)
    embed_db = embeddings_db_path()
    build_index(db_path=db_path, embed_db_path=embed_db)

    for mode, strategy in [("fts", None), ("semantic", None), ("hybrid", "narrow"), ("hybrid", "rrf")]:
        if strategy is not None:
            monkeypatch.setenv("SIFTD_HYBRID_STRATEGY", strategy)
        sv = search_view(
            "preamble_echo_token", db_path=db_path, embed_db=embed_db,
            mode=mode, exclude_active=False, embed_backend=backend,
        )
        assert sv.results == [], f"leaked in mode={mode} strategy={strategy}"

        sv_inc = search_view(
            "preamble_echo_token", db_path=db_path, embed_db=embed_db,
            mode=mode, exclude_active=False, include_derivative=True, embed_backend=backend,
        )
        assert [r["conversation_id"] for r in sv_inc.results] == [cid]


def test_tool_summary_excludes_derivative_tool_calls_and_invalidates_on_tag_change(tmp_path, monkeypatch):
    """tool_summary omits derivative shell descriptions and rebuilds when derivative tags change."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("SIFTD_SERVE_DELEGATE", "0")

    db_path = tmp_path / "data" / "siftd" / "siftd.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    harness = Harness(name="test", source="test", log_format="jsonl")

    mixed = Conversation(
        external_id="mixed-summary",
        harness=harness,
        started_at="2026-12-01T00:00:00Z",
        prompts=[
            Prompt(
                external_id="p1",
                timestamp="2026-12-01T00:00:00Z",
                content=[ContentBlock(block_type="text", content={"text": "Inspect clean_file_token"})],
                responses=[
                    Response(
                        external_id="r1",
                        timestamp="2026-12-01T00:00:01Z",
                        model="test-model",
                        tool_calls=[
                            ToolCall(
                                external_id="tc-clean",
                                tool_name="file.read",
                                input={"file_path": "/repo/clean_notes.py"},
                                status="success",
                            )
                        ],
                        content=[ContentBlock(block_type="text", content={"text": "Read clean_notes.py."})],
                    )
                ],
            ),
            Prompt(
                external_id="p2",
                timestamp="2026-12-01T00:01:00Z",
                content=[ContentBlock(block_type="text", content={"text": "Search old notes"})],
                responses=[
                    Response(
                        external_id="r2",
                        timestamp="2026-12-01T00:01:01Z",
                        model="test-model",
                        tool_calls=[
                            ToolCall(
                                external_id="tc-deriv",
                                tool_name="shell.execute",
                                input={"command": "siftd search prior", "description": "Find echo_desc_token"},
                                status="success",
                            )
                        ],
                        content=[ContentBlock(block_type="text", content={"text": "Echoed echo_desc_token."})],
                    )
                ],
            ),
        ],
    )
    clean_other = Conversation(
        external_id="unrelated-clean",
        harness=harness,
        started_at="2026-12-01T00:02:00Z",
        prompts=[
            Prompt(
                external_id="p-other",
                timestamp="2026-12-01T00:02:00Z",
                content=[ContentBlock(block_type="text", content={"text": "Unrelated work"})],
                responses=[
                    Response(
                        external_id="r-other",
                        timestamp="2026-12-01T00:02:01Z",
                        model="test-model",
                        content=[ContentBlock(block_type="text", content={"text": "Done"})],
                    )
                ],
            )
        ],
    )

    with closing(create_database(db_path)) as conn:
        mixed_id = store_conversation(conn, mixed, commit=False)
        other_id = store_conversation(conn, clean_other, commit=True)
        p2_id = conn.execute(
            "SELECT id FROM events WHERE conversation_id = ? AND external_id = 'p2'",
            (mixed_id,),
        ).fetchone()[0]
        fps_before = fetch_conversation_fingerprints(conn)

    backend = KeywordAxisBackend(tokens=("echo_desc_token", "clean_notes.py"))
    use_backend(monkeypatch, backend)
    embed_db = embeddings_db_path()
    build_index(db_path=db_path, embed_db_path=embed_db)

    with closing(open_embeddings_db(embed_db, read_only=True)) as econn:
        summaries = [
            r[0]
            for r in econn.execute(
                "SELECT text FROM chunks WHERE conversation_id = ? AND chunk_type = 'tool_summary'",
                (mixed_id,),
            ).fetchall()
        ]
    assert len(summaries) == 1
    assert "clean_notes.py" in summaries[0]
    assert "echo_desc_token" not in summaries[0]

    sv_echo = search_view(
        "echo_desc_token", db_path=db_path, embed_db=embed_db,
        mode="semantic", threshold=0.5, exclude_active=False, embed_backend=backend,
    )
    assert sv_echo.results == []

    # Removing the derivative tag invalidates ONLY mixed_id's fingerprint and updates its summary.
    with closing(open_database(db_path)) as conn:
        tag_id = get_or_create_tag(conn, DERIVATIVE_TAG)
        remove_tag(conn, "exchange", p2_id, tag_id)
        conn.commit()
        fps_after = fetch_conversation_fingerprints(conn)

    assert fps_after[mixed_id] != fps_before[mixed_id]
    assert fps_after[other_id] == fps_before[other_id]

    stats = build_index(db_path=db_path, embed_db_path=embed_db)
    assert stats["conversations_indexed"] == 1
    with closing(open_embeddings_db(embed_db, read_only=True)) as econn:
        summaries_after = [
            r[0]
            for r in econn.execute(
                "SELECT text FROM chunks WHERE conversation_id = ? AND chunk_type = 'tool_summary'",
                (mixed_id,),
            ).fetchall()
        ]
    assert summaries_after and "echo_desc_token" in summaries_after[0]


# ---------------------------------------------------------------------------
# Doctor check & fix integration
# ---------------------------------------------------------------------------


def test_doctor_derivative_tags_check_and_fix(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    db_path = tmp_path / "doc.db"
    conn = create_database(db_path)
    hid = get_or_create_harness(conn, "test", source="test", log_format="jsonl")
    wid = get_or_create_workspace(conn, "/proj", "2026-12-01T00:00:00Z")
    mid = get_or_create_model(conn, "test-model")
    shell_id = get_or_create_tool(conn, "shell.execute")

    # Conv 1: convertible legacy tag
    c1 = insert_conversation(conn, external_id="c1", harness_id=hid, workspace_id=wid, started_at="2026-12-01T00:00:00Z")
    p1 = insert_prompt(conn, c1, "p1", "2026-12-01T00:00:00Z")
    r1 = insert_response(conn, c1, p1, mid, None, "r1", "2026-12-01T00:00:01Z")
    insert_tool_call(conn, r1, c1, shell_id, "tc1", json.dumps({"command": "siftd search x"}), "{}", "success", "2026-12-01T00:00:01Z")

    # Conv 2: unconvertible legacy tag
    c2 = insert_conversation(conn, external_id="c2", harness_id=hid, workspace_id=wid, started_at="2026-12-01T00:01:00Z")
    p2 = insert_prompt(conn, c2, "p2", "2026-12-01T00:01:00Z")
    insert_response(conn, c2, p2, mid, None, "r2", "2026-12-01T00:01:01Z")

    tag_id = get_or_create_tag(conn, DERIVATIVE_TAG)
    apply_tag(conn, "conversation", c1, tag_id)
    apply_tag(conn, "conversation", c2, tag_id)
    conn.commit()
    conn.close()

    findings = run_checks(db_path=db_path, checks=["derivative-tags"])
    warnings = [f for f in findings if f.severity == "warning"]
    infos = [f for f in findings if f.severity == "info"]
    assert len(warnings) == 1
    assert warnings[0].fix_command == "siftd backfill --derivative-tags"
    assert len(infos) == 1
    assert infos[0].fix_available is False

    # Run `siftd doctor` (caches fixable findings) then `siftd doctor fix`.
    main(["--db", str(db_path), "doctor"])
    capsys.readouterr()
    assert main(["--db", str(db_path), "doctor", "fix"]) == 0
    fix_cap = capsys.readouterr()
    assert "Tagged 1 derivative exchange(s) and removed 1 legacy conversation tag(s)" in (fix_cap.out + fix_cap.err)

    # After fix: no warnings remain; unconvertible info remains; c1 converted, c2 kept.
    after = run_checks(db_path=db_path, checks=["derivative-tags"])
    assert [f for f in after if f.severity == "warning"] == []
    assert len([f for f in after if f.severity == "info"]) == 1

    with closing(open_database(db_path, read_only=True)) as check_conn:
        assert DERIVATIVE_TAG in tag_names(check_conn, "exchange", p1)
        assert tag_names(check_conn, "conversation", c1) == set()
        assert DERIVATIVE_TAG in tag_names(check_conn, "conversation", c2)


# ---------------------------------------------------------------------------
# Ingest --reparse replacement policy for derivative tags
# ---------------------------------------------------------------------------


def test_ingest_reparse_allows_rederived_derivative_tags_and_drops_obsolete_ones(tmp_path, monkeypatch):
    """Unchanged Codex reparse succeeds; changed retrieval call drops obsolete automatic tag."""
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(codex_cli, "DEFAULT_LOCATIONS", [str(sessions)])
    _write_three_exchange_session(sessions, pad_tokens=False)

    db_path = tmp_path / "reparse.db"
    with closing(create_database(db_path)) as conn:
        s1 = ingest_all(conn, [codex_cli], filter_binary=False)
        assert s1.conversations == 1

        # Unchanged reparse of synthetic-prompt Codex fixture is not blocked by automatic derivative tags.
        s2 = ingest_all(conn, [codex_cli], filter_binary=False, reparse=True)
        assert s2.reparsed == 1
        assert s2.conversations == 1
        assert s2.skipped_for_tags == []

        cid = conversation_id(conn, f"{codex_cli.NAME}::mixed-session")
        assert cid is not None
        prompts = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM events WHERE conversation_id = ? AND kind = 'prompt' ORDER BY sequence",
                (cid,),
            ).fetchall()
        ]
        assert DERIVATIVE_TAG in tag_names(conn, "exchange", prompts[1])

    # Stable prompt ID: when the retrieval call changes to non-derivative (or disappears),
    # reparse replaces cleanly and does NOT carry forward the obsolete derivative tag.
    from siftd.domain import Harness as _Harness
    from siftd.domain.source import Source

    src_file = tmp_path / "stable.jsonl"
    src_file.write_text("v1", encoding="utf-8")

    class _MutablePromptAdapter:
        NAME = "test_mutable"
        DEDUP_STRATEGY = "file"
        HARNESS_SOURCE = "test"
        HARNESS_LOG_FORMAT = "jsonl"

        def __init__(self, command: str | None) -> None:
            self.command = command

        def discover(self, locations=None):
            return [Source(kind="file", location=src_file)]

        def can_handle(self, source):
            return source.location == src_file

        def parse(self, source):
            tcs = (
                [
                    ToolCall(
                        external_id="tc1",
                        tool_name="shell.execute",
                        input={"command": self.command},
                        status="success",
                    )
                ]
                if self.command is not None
                else []
            )
            return [
                Conversation(
                    external_id="stable-conv-1",
                    harness=_Harness(name=self.NAME, source="test", log_format="jsonl"),
                    started_at="2026-12-01T10:00:00Z",
                    prompts=[
                        Prompt(
                            external_id="p1",
                            timestamp="2026-12-01T10:00:01Z",
                            content=[ContentBlock(block_type="text", content={"text": "Check notes"})],
                            responses=[
                                Response(
                                    external_id="r1",
                                    timestamp="2026-12-01T10:00:02Z",
                                    model="claude-sonnet-4",
                                    tool_calls=tcs,
                                    content=[ContentBlock(block_type="text", content={"text": "Done"})],
                                )
                            ],
                        )
                    ],
                )
            ]

    stable_db = tmp_path / "stable_reparse.db"
    adapter = _MutablePromptAdapter("siftd search needle")
    with closing(create_database(stable_db)) as conn:
        ingest_all(conn, [adapter], filter_binary=False)
        cid_before = conversation_id(conn, "stable-conv-1")
        assert cid_before is not None
        p1_before = conn.execute(
            "SELECT id FROM events WHERE conversation_id = ? AND kind = 'prompt' AND external_id = 'p1'",
            (cid_before,),
        ).fetchone()[0]
        assert DERIVATIVE_TAG in tag_names(conn, "exchange", p1_before)

        # Replace retrieval command with a non-derivative command under the same stable prompt ID.
        adapter.command = 'printf "%s" "siftd search"'
        s_changed = ingest_all(conn, [adapter], filter_binary=False, reparse=True)
        assert s_changed.conversations == 1
        assert s_changed.skipped_for_tags == []

        cid_after = conversation_id(conn, "stable-conv-1")
        assert cid_after is not None
        p1_after = conn.execute(
            "SELECT id FROM events WHERE conversation_id = ? AND kind = 'prompt' AND external_id = 'p1'",
            (cid_after,),
        ).fetchone()[0]
        assert tag_names(conn, "exchange", p1_after) == set()

        # Re-add retrieval, then remove the tool call completely on reparse: still no stale tag.
        adapter.command = "siftd search needle"
        ingest_all(conn, [adapter], filter_binary=False, reparse=True)
        cid_mid = conversation_id(conn, "stable-conv-1")
        p1_mid = conn.execute(
            "SELECT id FROM events WHERE conversation_id = ? AND kind = 'prompt' AND external_id = 'p1'",
            (cid_mid,),
        ).fetchone()[0]
        assert DERIVATIVE_TAG in tag_names(conn, "exchange", p1_mid)

        adapter.command = None
        s_removed = ingest_all(conn, [adapter], filter_binary=False, reparse=True)
        assert s_removed.conversations == 1
        assert s_removed.skipped_for_tags == []
        cid_final = conversation_id(conn, "stable-conv-1")
        p1_final = conn.execute(
            "SELECT id FROM events WHERE conversation_id = ? AND kind = 'prompt' AND external_id = 'p1'",
            (cid_final,),
        ).fetchone()[0]
        assert tag_names(conn, "exchange", p1_final) == set()


def test_ingest_reparse_preserves_unreproducible_legacy_derivative_tag(tmp_path, monkeypatch):
    """Legacy conversation-level siftd:derivative tags remain preserved and block empty reparse."""
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(codex_cli, "DEFAULT_LOCATIONS", [str(sessions)])
    session_file = sessions / "rollout-legacy.jsonl"

    def _write_clean_codex(*, empty: bool = False) -> None:
        records = [("session_meta", {"id": "legacy-reparse", "cwd": "/test/project"})]
        if not empty:
            records.extend([
                ("response_item", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hello"}]}),
                ("response_item", {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "World"}]}),
            ])
        session_file.write_text(
            "".join(json.dumps({"timestamp": "2026-12-01T12:00:00Z", "type": k, "payload": p}) + "\n" for k, p in records),
            encoding="utf-8",
        )

    _write_clean_codex(empty=False)
    db_path = tmp_path / "legacy_reparse.db"
    with closing(create_database(db_path)) as conn:
        ingest_all(conn, [codex_cli], filter_binary=False)
        cid = conversation_id(conn, f"{codex_cli.NAME}::legacy-reparse")
        assert cid is not None
        apply_tag(conn, "conversation", cid, get_or_create_tag(conn, DERIVATIVE_TAG))
        conn.commit()

        # Re-parse carries forward the unreproducible legacy conversation tag.
        stats = ingest_all(conn, [codex_cli], filter_binary=False, reparse=True)
        assert stats.conversations == 1
        assert stats.skipped_for_tags == []
        new_cid = conversation_id(conn, f"{codex_cli.NAME}::legacy-reparse")
        assert new_cid is not None
        assert DERIVATIVE_TAG in tag_names(conn, "conversation", new_cid)

        # Empty reparse declines rather than silently dropping the legacy tag.
        _write_clean_codex(empty=True)
        stats_empty = ingest_all(conn, [codex_cli], filter_binary=False, reparse=True)
        assert stats_empty.conversations == 0
        assert len(stats_empty.skipped_for_tags) == 1
        assert stats_empty.skipped_for_tags[0].lost == 1


def test_scoped_derivative_lookup_and_warm_vector_snapshot_visibility(tmp_path, monkeypatch):
    """Scoped derivative lookup avoids corpus-wide scans and tag edits stay live on warm snapshots."""
    from siftd.storage.embeddings import _embedding_cache, search_similar
    from siftd.storage.tags import fetch_derivative_event_ids

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("SIFTD_SERVE_DELEGATE", "0")

    db_path = tmp_path / "data" / "siftd" / "siftd.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    harness = Harness(name="test", source="test", log_format="jsonl")

    deriv = Conversation(
        external_id="deriv-conv",
        harness=harness,
        started_at="2026-12-01T00:00:00Z",
        prompts=[
            Prompt(
                external_id="dp1",
                timestamp="2026-12-01T00:00:00Z",
                content=[ContentBlock(block_type="text", content={"text": "Lookup"})],
                responses=[
                    Response(
                        external_id="dr1",
                        timestamp="2026-12-01T00:00:01Z",
                        model="test-model",
                        tool_calls=[ToolCall(external_id="dtc1", tool_name="mcp__siftd__search", input={"q": "x"}, status="success")],
                        content=[ContentBlock(block_type="text", content={"text": "beta_echo_token"})],
                    )
                ],
            )
        ],
    )
    clean = Conversation(
        external_id="clean-conv",
        harness=harness,
        started_at="2026-12-01T00:01:00Z",
        prompts=[
            Prompt(
                external_id="cp1",
                timestamp="2026-12-01T00:01:00Z",
                content=[ContentBlock(block_type="text", content={"text": "alpha_origin_token"})],
                responses=[
                    Response(
                        external_id="cr1",
                        timestamp="2026-12-01T00:01:01Z",
                        model="test-model",
                        content=[ContentBlock(block_type="text", content={"text": "alpha_origin_token reply"})],
                    )
                ],
            )
        ],
    )
    with closing(create_database(db_path)) as conn:
        deriv_id = store_conversation(conn, deriv, commit=False)
        clean_id = store_conversation(conn, clean, commit=True)
        dp1_id, dr1_id = conn.execute(
            "SELECT id, (SELECT id FROM events r WHERE r.parent_id = events.id) "
            "FROM events WHERE conversation_id = ? AND external_id = 'dp1'",
            (deriv_id,),
        ).fetchone()
        tag_id = get_or_create_tag(conn, DERIVATIVE_TAG)

        assert fetch_derivative_event_ids(conn, conversation_ids=set()) == set()
        assert fetch_derivative_event_ids(conn, conversation_ids={clean_id}) == set()
        assert fetch_derivative_event_ids(conn, conversation_ids={deriv_id}) == {dp1_id, dr1_id}

        plan_rows = conn.execute(
            """
            EXPLAIN QUERY PLAN
            SELECT e.id AS event_id
            FROM events e
            CROSS JOIN tag_assignments ta ON ta.target_id = e.id
            WHERE e.conversation_id IN (?)
              AND ta.tag_id = ?
              AND ta.target_kind IN ('exchange', 'prompt', 'response')
            """,
            (clean_id, tag_id),
        ).fetchall()
        plan_text = " ".join(r[-1] for r in plan_rows)
        assert "SEARCH e USING INDEX idx_events_conversation_" in plan_text

    backend = KeywordAxisBackend()
    use_backend(monkeypatch, backend)
    embed_db = embeddings_db_path()
    build_index(db_path=db_path, embed_db_path=embed_db)

    _embedding_cache.invalidate()
    with closing(open_embeddings_db(embed_db, read_only=True)) as econn:
        # Warm snapshot
        qvec = backend.embed_query("beta_echo_token")
        assert search_similar(econn, qvec, limit=5, conversation_ids={deriv_id}, exclude_event_ids={dp1_id, dr1_id}) == []
        # Scoped search_similar with large exclude_event_ids (including unrelated synthetic IDs)
        clean_hits = search_similar(
            econn,
            backend.embed_query("alpha_origin_token"),
            limit=5,
            conversation_ids={clean_id},
            exclude_event_ids={dp1_id, dr1_id} | {f"fake-{i}" for i in range(1500)},
        )
        assert [h["conversation_id"] for h in clean_hits] == [clean_id]
        snap_before = _embedding_cache._snapshot
        assert snap_before is not None

    # Tag removal + reapplication in main DB is visible without rebuilding the warm vector snapshot.
    sv0 = search_view(
        "beta_echo_token", db_path=db_path, embed_db=embed_db,
        mode="semantic", threshold=0.5, exclude_active=False, embed_backend=backend,
    )
    assert sv0.results == []
    assert _embedding_cache._snapshot is snap_before

    with closing(open_database(db_path)) as conn:
        remove_tag(conn, "exchange", dp1_id, get_or_create_tag(conn, DERIVATIVE_TAG))
        conn.commit()
    sv1 = search_view(
        "beta_echo_token", db_path=db_path, embed_db=embed_db,
        mode="semantic", threshold=0.5, exclude_active=False, embed_backend=backend,
    )
    assert [r["conversation_id"] for r in sv1.results] == [deriv_id]
    assert _embedding_cache._snapshot is snap_before

    with closing(open_database(db_path)) as conn:
        apply_tag(conn, "exchange", dp1_id, get_or_create_tag(conn, DERIVATIVE_TAG))
        conn.commit()
    sv2 = search_view(
        "beta_echo_token", db_path=db_path, embed_db=embed_db,
        mode="semantic", threshold=0.5, exclude_active=False, embed_backend=backend,
    )
    assert sv2.results == []
    assert _embedding_cache._snapshot is snap_before


def test_plan_derivative_tags_uses_tool_index_and_handles_null_input_and_slow_lane(tmp_path):
    """plan_derivative_tags seeks idx_event_tool_call_tool, skips input on exact MCP matches, and check is slow."""
    from siftd.doctor.checks.derivative_tags import DerivativeTagsCheck
    from siftd.storage.tags import plan_derivative_tags

    assert DerivativeTagsCheck.cost == "slow"

    db_path = tmp_path / "plan.db"
    conn = create_database(db_path)
    hid = get_or_create_harness(conn, "test", source="test", log_format="jsonl")
    wid = get_or_create_workspace(conn, "/proj", "2026-12-01T00:00:00Z")
    mid = get_or_create_model(conn, "test-model")
    mcp_tool_id = get_or_create_tool(conn, "mcp__siftd__search")
    shell_tool_id = get_or_create_tool(conn, "shell.execute")

    # Conv 1: exact MCP tool call with NULL input (must still be detected without reading input)
    c1 = insert_conversation(conn, external_id="c1", harness_id=hid, workspace_id=wid, started_at="2026-12-01T00:00:00Z")
    p1 = insert_prompt(conn, c1, "p1", "2026-12-01T00:00:00Z")
    r1 = insert_response(conn, c1, p1, mid, None, "r1", "2026-12-01T00:00:01Z")
    insert_tool_call(conn, r1, c1, mcp_tool_id, "tc1", None, None, "success", "2026-12-01T00:00:01Z")

    # Conv 2: already exchange-tagged shell call PLUS a legacy conversation tag -> still convertible
    c2 = insert_conversation(conn, external_id="c2", harness_id=hid, workspace_id=wid, started_at="2026-12-01T00:01:00Z")
    p2 = insert_prompt(conn, c2, "p2", "2026-12-01T00:01:00Z")
    r2 = insert_response(conn, c2, p2, mid, None, "r2", "2026-12-01T00:01:01Z")
    insert_tool_call(conn, r2, c2, shell_tool_id, "tc2", json.dumps({"command": "siftd search x"}), "{}", "success", "2026-12-01T00:01:01Z")
    tag_id = get_or_create_tag(conn, DERIVATIVE_TAG)
    apply_tag(conn, "exchange", p2, tag_id)
    apply_tag(conn, "conversation", c2, tag_id)
    conn.commit()

    eqp = " ".join(
        r[-1]
        for r in conn.execute(
            """
            EXPLAIN QUERY PLAN
            SELECT tc.conversation_id, tc.parent_id AS response_id, r.parent_id AS prompt_id
            FROM event_tool_call etc
            JOIN events tc ON tc.id = etc.event_id
            LEFT JOIN events r ON r.id = tc.parent_id
            WHERE etc.tool_id IN (?) AND tc.kind = 'tool_call'
            """,
            (mcp_tool_id,),
        ).fetchall()
    )
    assert "idx_event_tool_call_tool" in eqp

    plan = plan_derivative_tags(conn)
    assert plan.missing_targets == (("exchange", p1),)
    assert plan.convertible_conv_ids == (c2,)
    assert plan.unconvertible_conv_ids == ()
    conn.close()

    # Check is skipped in fast lane, included when targeted or default slow lane runs
    fast_findings = run_checks(db_path=db_path, fast=True)
    assert all(f.check != "derivative-tags" for f in fast_findings)
    assert any(f.check == "derivative-tags" for f in run_checks(db_path=db_path, checks=["derivative-tags"]))
