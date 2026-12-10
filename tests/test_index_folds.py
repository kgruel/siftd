"""Pure fold tests: real harnesslog fixtures, shell tags, opening, pricing, turn metrics, files, ftsvec."""

from __future__ import annotations

import json
import re
from datetime import UTC
from pathlib import Path

import harnesslog
import pytest
from harnesslog.decoders import HARNESSES
from harnesslog.tree import (
    BILLED_MODEL_ATTRIBUTE,
    SESSION_COVERED_RESPONSE_ATTRIBUTE,
    ContentBlock,
    Conversation,
    Lineage,
    Prompt,
    Response,
    SessionModelUsage,
    ToolCall,
    Usage,
)

from siftd.ids import is_safe_id
from siftd.index._rules import (
    categorize_shell_command,
    cut_line,
    extract_file_path,
    is_derivative_tool_call,
    parse_date_bound,
    parse_model_name,
    person_opening,
    shell_tag_for_call,
)
from siftd.index.folds import fold_conversation
from siftd.pricing import PricingTable, compute_cost, load_pricing_reference

FIXTURES = Path(__file__).parent / "fixtures"
ISO_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")


@pytest.fixture(scope="module")
def pricing() -> PricingTable:
    return PricingTable(load_pricing_reference())


@pytest.mark.parametrize(
    ("filename", "harness_name"),
    [
        ("claude_code_minimal.jsonl", "claude_code"),
        ("codex_cli_minimal.jsonl", "codex_cli"),
        ("pi_agent_minimal.jsonl", "pi_agent"),
        ("copilot_cli_minimal.jsonl", "copilot_cli"),
        (".aider.chat.history.md", "aider"),
        ("vscode_turn_patches.jsonl", "vscode"),
    ],
)
def test_fold_real_harnesslog_fixtures(filename: str, harness_name: str, pricing: PricingTable) -> None:
    """Fold real harnesslog fixtures across 6 harnesses and assert core invariants."""
    harness = next(h for h in HARNESSES if h.name == harness_name)
    bundle = harnesslog.open_file(harness, FIXTURES / filename, tz=UTC if harness.local_time else None)
    asm = harnesslog.assemble(bundle)
    assert asm.conversations, f"expected conversations from {filename}"

    use_key = asm.key if len(asm.conversations) == 1 else None
    for conv in asm.conversations:
        folded = fold_conversation(
            conv,
            harness=harness.name,
            harness_source=harness.info.source,
            pricing=pricing,
            path_key=use_key,
            source_kind="vault",
            source_device="laptop",
            source_ref=filename,
        )
        assert folded.session_id.startswith("s_") and is_safe_id(folded.session_id)
        assert folded.canonical_ref.startswith(f"session:{harness_name}/")
        assert ISO_Z_RE.fullmatch(folded.catalog["started_at"])
        if folded.catalog["ended_at"] is not None:
            assert ISO_Z_RE.fullmatch(folded.catalog["ended_at"])
        assert folded.catalog["total_tokens"] == folded.catalog["input_tokens"] + folded.catalog["output_tokens"]
        assert folded.catalog["prompts"] == len(conv.prompts)
        for ev in folded.events:
            assert ev["id"].startswith("e_") and is_safe_id(ev["id"])
            assert ISO_Z_RE.fullmatch(ev["timestamp"])
        for tm in folded.turn_metrics:
            assert ISO_Z_RE.fullmatch(tm["started_at"])
            if tm["ended_at"] is not None:
                assert ISO_Z_RE.fullmatch(tm["ended_at"])
        # Pure determinism check
        folded2 = fold_conversation(
            conv,
            harness=harness.name,
            harness_source=harness.info.source,
            pricing=pricing,
            path_key=use_key,
            source_kind="vault",
            source_device="laptop",
            source_ref=filename,
        )
        assert folded == folded2


@pytest.mark.parametrize(
    ("cmd", "expected"),
    [
        ("pytest tests/ -q", "test"),
        ("cd /tmp/repo && uv run pytest -k foo", "test"),
        ("cargo test --workspace", "test"),
        ("go test ./...", "test"),
        ("ruff check src", "lint"),
        ("uv run ty check src", "lint"),
        ("git status -sb", "vcs"),
        ("gh pr view 42", "vcs"),
        ("rg pattern src/", "search"),
        ("cat file.txt | grep needle", "search"),
        ("ls -la /tmp", "file"),
        ("echo hi | wc -l", "file"),
        ("curl -s https://example.com", "remote"),
        ("sqlite3 index.db '.tables'", "db"),
        ("docker compose ps", "infra"),
        ("claude --version", "ai"),
        ("python3 script.py", "python"),
        ("uv run python -c 'print(1)'", "python"),
        ("npm run build", "node"),
        ("uv sync", "package"),
        ("echo hello", "shell"),
        ("totally_unknown_binary --flag", None),
        ("", None),
    ],
)
def test_shell_categorization(cmd: str, expected: str | None) -> None:
    assert categorize_shell_command(cmd) == expected
    want_tag = f"shell:{expected}" if expected else None
    assert shell_tag_for_call("shell.execute", {"command": cmd}) == want_tag
    assert shell_tag_for_call("file.read", {"command": cmd}) is None


def test_derivative_detection() -> None:
    assert is_derivative_tool_call("mcp__siftd__search", {})
    assert is_derivative_tool_call("siftd_show", {})
    assert is_derivative_tool_call("shell.execute", {"command": "siftd query -n 5"})
    assert is_derivative_tool_call("shell.execute", {"command": "siftd search sqlite"})
    assert is_derivative_tool_call("shell.execute", {"command": "siftd ask 'why'"})
    assert is_derivative_tool_call("skill.invoke", {"skill": "siftd"})
    assert not is_derivative_tool_call("shell.execute", {"command": "git status"})
    assert not is_derivative_tool_call("skill.invoke", {"skill": "other"})


def test_opening_cleaner_and_rules() -> None:
    assert person_opening("<command-name>review</command-name><command-args>PR 12</command-args>") == "/review PR 12"
    assert person_opening("<bash-input>pytest -q</bash-input><bash-stdout>ok</bash-stdout>") == "!pytest -q"
    assert person_opening("<system-reminder>ignore</system-reminder>Fix the bug") == "Fix the bug"
    assert (
        person_opening(
            "Caveat: The messages below were generated by the user. DO NOT respond to these messages. Real prompt"
        )
        == "Real prompt"
    )
    assert person_opening("[Workflow harness — v1] context\nTask text follows: Ship it") == "Ship it"
    assert person_opening("[Workflow harness — v1] no handover") == ""
    assert len(cut_line("a" * 300, 240)) == 240 and cut_line("a" * 300, 240).endswith("…")

    assert parse_model_name("claude-sonnet-4-5-20250929") == ("claude-sonnet-4-5", "anthropic")
    assert parse_model_name("gpt-5") == ("gpt-5", "openai")
    assert parse_model_name("gemini-2.5-pro-preview") == ("gemini-2.5-pro", "google")
    assert parse_model_name("custom-local-llm") == ("custom-local-llm", None)

    assert parse_date_bound("2026-01-15") == "2026-01-15"
    assert parse_date_bound("today") is not None
    assert parse_date_bound("7d") is not None
    assert parse_date_bound("2w") is not None
    with pytest.raises(ValueError):
        parse_date_bound("not-a-date")

    assert extract_file_path({"file_path": "src/a.py"}, workspace_path="/repo") == "/repo/src/a.py"
    assert extract_file_path({"path": "relative.py"}, workspace_path=None) is None


def test_fold_pricing_turn_metrics_files_and_legacy_ids(pricing: PricingTable) -> None:
    """Verify Anthropic exclusive vs OpenAI inclusive tokens, open turns, files, and event_legacy_ids."""
    conv = Conversation(
        harness="claude_code",
        external_id="claude_code::sess-1",
        workspace_path="/work/proj/",
        branch="main",
        started_at="2026-03-01T10:00:00+00:00",
        ended_at="2026-03-01T10:02:00+00:00",
        attributes={"subagent_type": "Explore", "agent_description": "  Investigate   index  "},
        lineage=[Lineage(kind="subagent", parent="claude_code::parent-1")],
        preamble=[
            Response(
                external_id="r-pre",
                timestamp="2026-03-01T10:00:00Z",
                model="claude-sonnet-4-5-20250929",
                provider="anthropic",
                usage=Usage(input_tokens=100, output_tokens=50),
                content=[ContentBlock("text", {"text": "Resumed preamble"})],
            )
        ],
        prompts=[
            Prompt(
                external_id="p-1",
                timestamp="2026-03-01T10:00:10Z",
                content=[
                    ContentBlock("text", {"text": "<system-reminder>x</system-reminder>Check tests and read file"})
                ],
                responses=[
                    Response(
                        external_id="r-1",
                        timestamp="2026-03-01T10:00:20Z",
                        model="claude-sonnet-4-5-20250929",
                        provider="anthropic",
                        usage=Usage(input_tokens=1000, output_tokens=200),
                        attributes={
                            "cache_read_input_tokens": "5000",
                            "cache_creation_input_tokens": "400",
                            "cache_creation_ephemeral_5m_input_tokens": "400",
                            "reasoning_output_tokens": "80",
                        },
                        content=[
                            ContentBlock("thinking", {"thinking": "Inspecting"}),
                            ContentBlock("text", {"text": "Running tests now."}),
                        ],
                        tool_calls=[
                            ToolCall(
                                tool_name="Read",
                                external_id="tc-1",
                                timestamp="2026-03-01T10:00:25Z",
                                input={"file_path": "src/app.py"},
                                result={"ok": True},
                                status="success",
                                attributes={"completed_at": "2026-03-01T10:00:26+00:00"},
                            ),
                            ToolCall(
                                tool_name="Bash",
                                external_id="tc-2",
                                timestamp="2026-03-01T10:00:30Z",
                                input={"command": "pytest -q && siftd search foo"},
                                result={"exit_code": 1},
                                status="error",
                            ),
                        ],
                    )
                ],
            ),
            Prompt(
                external_id="p-open",
                timestamp="2026-03-01T10:01:00Z",
                content=[ContentBlock("text", {"text": "Open prompt with no reply"})],
                responses=[],
            ),
        ],
    )

    leg_ids = {
        ("response", 0): "01LEG_PRE",
        ("prompt", 0): "01LEG_P0",
        ("response", 1): "01LEG_R1",
        ("tool_call", 0): "01LEG_TC0",
        ("tool_call", 1): "01LEG_TC1",
        ("prompt", 1): "01LEG_P1",
    }
    folded = fold_conversation(
        conv,
        harness="claude_code",
        harness_source="anthropic",
        pricing=pricing,
        event_legacy_ids=leg_ids,
    )

    cat = folded.catalog
    assert cat["preamble"] == 1
    assert cat["prompts"] == 2
    assert cat["responses"] == 2
    assert cat["tool_calls"] == 2
    assert cat["error_count"] == 1
    assert cat["opening"] == "Check tests and read file"
    assert cat["workspace_path"] == "/work/proj"
    assert cat["agent_type"] == "Explore"
    assert cat["agent_description"] == "Investigate index"
    assert cat["files_recorded"] == 1
    assert cat["cache_write_5m"] == 400
    assert cat["reasoning_tokens"] == 80
    # Anthropic exclusive: pre(100) + r1(1000 + 5000 + 400 = 6400) = 6500
    assert cat["input_tokens"] == 6500
    assert cat["output_tokens"] == 250
    assert cat["total_tokens"] == 6750

    # Verify cost delegates cleanly to siftd.pricing.compute_cost (no hardcoded dividend constant!)
    price = pricing.resolve("claude-sonnet-4-5", provider="anthropic", harness_source="anthropic", creator="anthropic")
    cb_pre = compute_cost(
        price, input_tokens=100, output_tokens=50, harness_source="anthropic", harness_name="claude_code"
    )
    cb_r1 = compute_cost(
        price,
        input_tokens=1000,
        output_tokens=200,
        cache_read_tokens=5000,
        cache_creation_tokens=400,
        harness_source="anthropic",
        harness_name="claude_code",
    )
    assert cb_pre.total is not None and cb_r1.total is not None
    assert cb_pre.cache_dividend is not None and cb_r1.cache_dividend is not None
    assert folded.economy["cost_basis"] == "responses"
    assert folded.economy["cost"] == pytest.approx(round(cb_pre.total + cb_r1.total, 6))
    assert folded.economy["cache_dividend"] == pytest.approx(round(cb_pre.cache_dividend + cb_r1.cache_dividend, 6))

    # Tool alias + shell:* + siftd:derivative
    assert {t["tool_name"]: (t["call_count"], t["error_count"]) for t in folded.tools} == {
        "file.read": (1, 0),
        "shell.execute": (1, 1),
    }
    assert {t["tag"]: t["call_count"] for t in folded.tool_tags} == {"shell:test": 1}
    assert folded.derived_tags == ("siftd:derivative",)
    assert len(folded.files) == 1
    assert folded.files[0]["path"] == "/work/proj/src/app.py"
    assert folded.files[0]["reads"] == 1

    # Turn metrics: 3 turns (preamble=0, turn 1, open turn 2)
    assert len(folded.turn_metrics) == 3
    t_open = folded.turn_metrics[2]
    assert t_open["ended_at"] is None and t_open["duration_ms"] is None
    assert t_open["context_tokens"] is None and t_open["cost"] is None
    assert json.loads(t_open["models_json"]) == []
    assert t_open["cumulative_cost"] == folded.turn_metrics[1]["cumulative_cost"]

    # Legacy event IDs attached in tree-walk order
    got_legacy = [ev["legacy_id"] for ev in folded.events]
    assert got_legacy == ["01LEG_PRE", "01LEG_P0", "01LEG_R1", "01LEG_TC0", "01LEG_TC1", "01LEG_P1"]
    assert folded.search_units and folded.search_chunks


def test_fold_session_billed_and_unpriced_models(pricing: PricingTable) -> None:
    """Session-billed conversations keep turn costs NULL, use session_usage, and preserve unpriced NULL."""
    conv = Conversation(
        harness="copilot_cli",
        external_id="copilot_cli::sess-sb",
        workspace_path="/work/sb",
        started_at="2026-03-02T12:00:00Z",
        ended_at="2026-03-02T12:05:00Z",
        session_usage=[
            SessionModelUsage(
                model="claude-sonnet-4-5",
                input_tokens=4000,
                output_tokens=500,
                cache_read_tokens=2000,
                cache_creation_tokens=0,
            )
        ],
        prompts=[
            Prompt(
                timestamp="2026-03-02T12:00:01Z",
                content=[ContentBlock("text", {"text": "Run shell only"})],
                responses=[
                    Response(
                        timestamp="2026-03-02T12:00:05Z",
                        model="claude-sonnet-4-5",
                        attributes={SESSION_COVERED_RESPONSE_ATTRIBUTE: "1"},
                        content=[ContentBlock("text", {"text": "Done"})],
                        tool_calls=[
                            ToolCall(tool_name="shell.execute", input={"command": "git diff"}, status="success")
                        ],
                    ),
                    Response(
                        timestamp="2026-03-02T12:00:09Z",
                        model="unpriced-local-model",
                        attributes={BILLED_MODEL_ATTRIBUTE: "unpriced-local-model"},
                        usage=Usage(input_tokens=300, output_tokens=100),
                        content=[ContentBlock("text", {"text": "Local note"})],
                    ),
                ],
            )
        ],
    )
    folded = fold_conversation(conv, harness="copilot_cli", harness_source="github", pricing=pricing)
    assert folded.economy["cost_basis"] == "session"
    assert folded.economy["cost"] is not None and folded.economy["cost"] > 0
    assert all(tm["cost"] is None and tm["cumulative_cost"] is None for tm in folded.turn_metrics)
    assert folded.catalog["files_recorded"] == 0
    by_model = {m["model"]: m for m in folded.model_usage}
    assert by_model["unpriced-local-model"]["cost"] is None
    assert by_model["claude-sonnet-4-5"]["cost"] is not None

    # Purely unpriced conversation -> cost is None (never 0)
    unpriced = Conversation(
        harness="pi_agent",
        external_id="pi_agent::unpriced",
        started_at="2026-03-02T13:00:00Z",
        prompts=[
            Prompt(
                timestamp="2026-03-02T13:00:01Z",
                content=[ContentBlock("text", {"text": "hi"})],
                responses=[
                    Response(
                        timestamp="2026-03-02T13:00:02Z",
                        model="mystery-99",
                        usage=Usage(input_tokens=500, output_tokens=200),
                    )
                ],
            )
        ],
    )
    fu = fold_conversation(unpriced, harness="pi_agent", harness_source="local", pricing=pricing)
    assert fu.economy["cost"] is None
    assert fu.turn_metrics[0]["cost"] is None
