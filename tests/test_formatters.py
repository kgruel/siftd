"""Tests for output formatters and format registry."""

import argparse
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from painted import Fidelity

from siftd.domain.search_types import SearchView
from siftd.output.validation import validate_formatter


# Render-input builders over the api primitives. The recipe that used to sequence
# these inline in cli/search.py now lives in api.process_search_view; these two
# helpers reproduce the render-dict shapes the formatter tests feed in (the old
# cli.search._aggregate_conversations / _compute_thread_tiers wrappers), built
# straight from the public primitives + to_render_dict.
def _aggregate_conversations(results, *, limit=10):
    from siftd.api.search import aggregate_by_conversation

    return [c.to_render_dict() for c in aggregate_by_conversation(results, limit=limit)]


def _compute_thread_tiers(results):
    from siftd.api.search import compute_thread_tiers

    tier1, tier2 = compute_thread_tiers(results)
    return [c.to_render_dict() for c in tier1], [c.to_render_dict() for c in tier2]


@pytest.fixture
def formatter_db(tmp_path):
    """Create a real database with full schema and sample data for formatters.

    Returns (conn, conv_id) so sample_results can reference the real ID.
    """
    from siftd.storage.sqlite import (
        create_database,
        get_or_create_harness,
        get_or_create_workspace,
        insert_conversation,
    )

    db_path = tmp_path / "formatter_test.db"
    conn = create_database(db_path)

    harness_id = get_or_create_harness(conn, "test", source="test", log_format="jsonl")
    workspace_id = get_or_create_workspace(conn, "/test/project", "2024-01-15T10:00:00Z")
    conv_id = insert_conversation(
        conn,
        external_id="conv123",
        harness_id=harness_id,
        workspace_id=workspace_id,
        started_at="2024-01-15T10:00:00Z",
    )
    conn.commit()
    yield conn, conv_id
    conn.close()


@pytest.fixture
def mock_conn(formatter_db):
    """Database connection for formatter tests."""
    conn, _ = formatter_db
    return conn


@pytest.fixture
def sample_results(formatter_db):
    """Sample search results with conversation_id matching the real DB."""
    _, conv_id = formatter_db
    return [
        {
            "chunk_id": "chunk1",
            "conversation_id": conv_id,
            "score": 0.85,
            "chunk_type": "prompt",
            "display_label": "USER",
            "text": "How do I implement caching?",
            "source_ids": ["src1"],
        },
        {
            "chunk_id": "chunk2",
            "conversation_id": conv_id,
            "score": 0.72,
            "chunk_type": "response",
            "display_label": "ASSISTANT",
            "text": "You can use Redis or in-memory caching...",
            "source_ids": ["src1"],
        },
    ]


@pytest.fixture
def enriched_results(formatter_db):
    """Sample search results pre-enriched with metadata (as cli_search now does)."""
    _, conv_id = formatter_db
    return [
        {
            "chunk_id": "chunk1",
            "conversation_id": conv_id,
            "score": 0.85,
            "chunk_type": "prompt",
            "display_label": "USER",
            "text": "How do I implement caching?",
            "source_ids": ["src1"],
            "_workspace": "project",
            "_started_at": "2024-01-15",
        },
        {
            "chunk_id": "chunk2",
            "conversation_id": conv_id,
            "score": 0.72,
            "chunk_type": "response",
            "display_label": "ASSISTANT",
            "text": "You can use Redis or in-memory caching...",
            "source_ids": ["src1"],
            "_workspace": "project",
            "_started_at": "2024-01-15",
        },
    ]


class TestHtmlRenderSearchEmpty:
    """html_fmt.render_search empty-state messaging (3b-3)."""

    def test_threshold_empty_is_distinct(self):
        from siftd.output import html_fmt

        # A threshold that filtered every hit gets a distinct message so the user
        # lowers the bar rather than rewording the query.
        thr = html_fmt.render_search(
            SearchView(results=[], view="chunks", empty_reason="threshold"),
            Fidelity(), query="caching",
        )
        assert "No matches above the score threshold." in thr

        # A genuine no-match keeps the plain message.
        plain = html_fmt.render_search(
            SearchView(results=[], view="chunks"), Fidelity(), query="caching",
        )
        assert "No matches." in plain and "score threshold" not in plain


class TestJsonRenderSearch:
    """Tests for json_fmt.render_search."""

    def test_formats_chunk_results(self, enriched_results):
        from siftd.output import json_fmt

        result = json_fmt.render_search(
            enriched_results, Fidelity(), query="caching", view="chunks"
        )

        assert isinstance(result, dict)
        assert result["query"] == "caching"
        assert result["view"] == "chunks"
        assert result["result_count"] == 2
        assert len(result["results"]) == 2

    def test_includes_chunk_fields(self, enriched_results):
        from siftd.output import json_fmt

        result = json_fmt.render_search(
            enriched_results, Fidelity(), query="caching", view="chunks"
        )

        chunk = result["results"][0]
        # Phase 2: chunk_id and source_ids are now default-on
        assert "chunk_id" in chunk
        assert "source_ids" in chunk
        assert "conversation_id" in chunk
        assert "score" in chunk
        assert "chunk_type" in chunk
        assert "text" in chunk
        assert "conversation" in chunk

    def test_formats_conversation_mode(self, enriched_results):
        from siftd.output import json_fmt

        conv_results = _aggregate_conversations(enriched_results, limit=10)
        result = json_fmt.render_search(
            conv_results, Fidelity(), query="caching", view="conversations"
        )

        assert result["view"] == "conversations"
        assert len(result["results"]) == 1  # Both chunks same conversation

        conv = result["results"][0]
        assert "conversation_id" in conv
        assert "max_score" in conv
        assert "mean_score" in conv
        assert "chunk_count" in conv

    def test_includes_timestamp(self, enriched_results):
        from siftd.output import json_fmt

        result = json_fmt.render_search(
            enriched_results, Fidelity(), query="test", view="chunks"
        )

        assert "timestamp" in result
        assert result["timestamp"].endswith("Z")

    def test_thread_mode(self, enriched_results):
        from siftd.output import json_fmt

        result = json_fmt.render_search(
            SearchView(results=enriched_results, view="thread", tier1=enriched_results[:1], tier2=enriched_results[1:]),
            Fidelity(),
            query="caching",
        )

        assert result["view"] == "thread"
        assert "tier1" in result
        assert "tier2" in result

    def test_empty_results(self):
        from siftd.output import json_fmt

        result = json_fmt.render_search(
            [], Fidelity(), query="nothing", view="chunks"
        )

        assert result["query"] == "nothing"
        assert result["result_count"] == 0
        assert result["results"] == []


def _search_text(output):
    """Render a painted Block search result to plain text for assertions."""
    if isinstance(output, str):
        return output
    import io

    from painted import print_block

    buf = io.StringIO()
    print_block(output, buf, use_ansi=False)
    return buf.getvalue()


class TestTerminalRenderSearch:
    """Tests for terminal_fmt.render_search (painted Block output)."""

    def test_chunks_mode_output(self, enriched_results):
        from siftd.output import terminal_fmt

        output = _search_text(
            terminal_fmt.render_search(enriched_results, Fidelity(), query="caching", mode="hybrid")
        )

        assert "Results for: caching" in output
        assert "[hybrid]" in output  # the resolved engine tag rides the title line
        # Score (now a 2dp quiet metric)
        assert "0.85" in output
        # Role labels (lowercased; assistant abbreviates to asst)
        assert "[user]" in output
        assert "[asst]" in output
        # Workspace
        assert "project" in output

    def test_engine_tag_reflects_executed_engine(self):
        """The terminal — the primary human surface — must surface the engine that
        actually RAN, not the requested one (mirrors the serve_fmt executed-mode test).

        The CLI resolves executed_mode → the ``mode`` context key before calling here,
        so a hybrid search degraded to fts must read ``[fts]``, never ``[hybrid]``."""
        from siftd.output import terminal_fmt

        output = _search_text(
            terminal_fmt.render_search(
                SearchView(results=[], view="chunks"), Fidelity(), query="q", mode="fts"
            )
        )
        assert "Results for: q" in output
        assert "[fts]" in output and "[hybrid]" not in output

    def test_verbose_fidelity_shows_full_text(self, enriched_results):
        """With high depth fidelity, full text is shown."""
        from siftd.output import terminal_fmt

        fidelity = Fidelity(depth=3, chars=0)  # --full equivalent
        output = _search_text(
            terminal_fmt.render_search(enriched_results, fidelity, query="caching", mode="hybrid")
        )

        assert "How do I implement caching?" in output
        assert "You can use Redis or in-memory caching..." in output

    def test_tail_results_collapse_and_truncate(self):
        """Tail hits (beyond the top tier) collapse to a single truncated line.

        The top tier shows full snippets now, so only the tail truncates.
        """
        from siftd.output import terminal_fmt

        long_text = "x" * 500
        results = [
            {
                "conversation_id": f"01CONV{i}0000000000000000000",
                "score": 5.0 - i,
                "chunk_type": "prompt",
                "display_label": "USER",
                "text": long_text if i == 4 else f"hit {i}",
                "_workspace": "w",
                "_started_at": "2024-01-15",
            }
            for i in range(5)
        ]

        output = _search_text(
            terminal_fmt.render_search(results, Fidelity(), query="x", mode="hybrid")
        )

        # The tail's long snippet is clipped to its one-line form; never shown whole.
        assert long_text not in output

    def test_conversations_mode(self, enriched_results):
        from siftd.output import terminal_fmt

        conv_results = _aggregate_conversations(enriched_results, limit=10)
        output = _search_text(
            terminal_fmt.render_search(conv_results, Fidelity(), query="caching", view="conversations")
        )

        assert "Conversations for: caching" in output
        assert "(2 chunks)" in output
        assert "0.85" in output  # max score

    def test_thread_mode(self, enriched_results):
        from siftd.output import terminal_fmt

        tier1, tier2 = _compute_thread_tiers(enriched_results)
        output = _search_text(
            terminal_fmt.render_search(
                SearchView(results=enriched_results, view="thread", tier1=tier1, tier2=tier2),
                Fidelity(), query="caching",
            )
        )

        assert "Results for: caching" in output
        # Should have tier structure
        assert "project" in output

    def test_thread_mode_two_tiers(self):
        """Thread mode with clearly separated tiers."""
        from siftd.output import terminal_fmt

        results = [
            {"conversation_id": "conv-high", "score": 0.95, "chunk_type": "prompt",
             "display_label": "USER",
             "text": "High relevance", "_workspace": "high", "_started_at": "2024-01-15"},
            {"conversation_id": "conv-low", "score": 0.45, "chunk_type": "prompt",
             "display_label": "USER",
             "text": "Low relevance", "_workspace": "low", "_started_at": "2024-01-16"},
        ]
        tier1, tier2 = _compute_thread_tiers(results)
        output = _search_text(
            terminal_fmt.render_search(
                SearchView(results=results, view="thread", tier1=tier1, tier2=tier2),
                Fidelity(), query="caching",
            )
        )

        assert "More results:" in output

    def test_single_result_in_thread_tier2(self, enriched_results):
        """Single result at mean score goes to tier2."""
        from siftd.output import terminal_fmt

        single = enriched_results[:1]
        tier1, tier2 = _compute_thread_tiers(single)
        output = _search_text(
            terminal_fmt.render_search(
                SearchView(results=single, view="thread", tier1=tier1, tier2=tier2),
                Fidelity(), query="caching",
            )
        )

        # Single result at mean goes to tier2
        assert "More results:" in output

    def test_empty_results(self):
        from siftd.output import terminal_fmt

        output = _search_text(
            terminal_fmt.render_search([], Fidelity(), query="nothing", mode="hybrid")
        )

        assert "Results for: nothing" in output

    def test_multiline_text_full_fidelity(self):
        """Full fidelity preserves multiline text."""
        from siftd.output import terminal_fmt

        multiline_text = "Line one\nLine two\nLine three"
        results = [{
            "conversation_id": "abc123",
            "score": 0.8,
            "chunk_type": "prompt",
            "display_label": "USER",
            "text": multiline_text,
            "_workspace": "project",
            "_started_at": "2024-01-15",
        }]

        fidelity = Fidelity(depth=3, chars=0)
        output = _search_text(
            terminal_fmt.render_search(results, fidelity, query="test", mode="hybrid")
        )

        assert "Line one" in output
        assert "Line two" in output
        assert "Line three" in output

    def test_missing_workspace(self):
        """Results with no workspace don't crash."""
        from siftd.output import terminal_fmt

        results = [{
            "conversation_id": "abc123",
            "score": 0.8,
            "chunk_type": "prompt",
            "display_label": "USER",
            "text": "No workspace",
            "_workspace": "",
            "_started_at": "2024-01-15",
        }]

        output = _search_text(
            terminal_fmt.render_search(results, Fidelity(), query="test", mode="hybrid")
        )

        assert "No workspace" in output

    def test_exchanges_displayed(self):
        """Pre-enriched exchanges are shown in full mode."""
        from siftd.output import terminal_fmt

        results = [{
            "conversation_id": "abc123",
            "score": 0.8,
            "chunk_type": "prompt",
            "display_label": "USER",
            "text": "original chunk",
            "_workspace": "project",
            "_started_at": "2024-01-15",
            "_exchanges": [
                ("pid1", "What is caching?", "Caching stores data."),
            ],
        }]

        output = _search_text(
            terminal_fmt.render_search(
                results, Fidelity(depth=3, chars=0), query="test", mode="hybrid"
            )
        )

        assert "> What is caching?" in output
        assert "Caching stores data." in output

    def test_context_displayed(self):
        """Pre-enriched context exchanges mark the matched turn (caret, not >>>)."""
        from siftd.output import terminal_fmt
        from siftd.output.common import prefers_ascii

        results = [{
            "conversation_id": "abc123",
            "score": 0.8,
            "chunk_type": "prompt",
            "display_label": "USER",
            "text": "original chunk",
            "_workspace": "project",
            "_started_at": "2024-01-15",
            "_context": [
                ("pid0", "before prompt", "before response", False),
                ("pid1", "match prompt", "match response", True),
                ("pid2", "after prompt", "after response", False),
            ],
        }]

        output = _search_text(
            terminal_fmt.render_search(results, Fidelity(), query="test", mode="hybrid")
        )

        # Matched-turn caret (▸ on a Unicode TTY, * degraded on this non-TTY
        # capture) — the same prefers_ascii() gate the renderer uses.
        caret = "*" if prefers_ascii() else "▸"
        assert caret in output
        assert ">>>" not in output
        assert "match prompt" in output


class TestMarkdownRenderSearch:
    """Tests for markdown_fmt.render_search."""

    def test_chunks_mode(self, enriched_results):
        from siftd.output import markdown_fmt

        output = markdown_fmt.render_search(
            enriched_results, Fidelity(), query="caching", view="chunks"
        )

        assert isinstance(output, str)
        assert "## Results for: caching" in output
        assert "####" in output

    def test_conversations_mode_table(self, enriched_results):
        from siftd.output import markdown_fmt

        conv_results = _aggregate_conversations(enriched_results, limit=10)
        output = markdown_fmt.render_search(
            conv_results, Fidelity(), query="caching", view="conversations"
        )

        assert "## Conversations for: caching" in output
        # Should have markdown table
        assert "| ID |" in output
        assert "| --- |" in output

    def test_thread_mode(self):
        from siftd.output import markdown_fmt

        results = [
            {"conversation_id": "conv-high", "score": 0.95, "chunk_type": "prompt",
             "display_label": "USER",
             "text": "High relevance", "_workspace": "high", "_started_at": "2024-01-15"},
            {"conversation_id": "conv-low", "score": 0.45, "chunk_type": "prompt",
             "display_label": "USER",
             "text": "Low relevance", "_workspace": "low", "_started_at": "2024-01-16"},
        ]
        tier1, tier2 = _compute_thread_tiers(results)
        output = markdown_fmt.render_search(
            SearchView(results=results, view="thread", tier1=tier1, tier2=tier2),
            Fidelity(),
            query="caching",
        )

        assert "## Results for: caching" in output
        # tier1 has separator
        assert "---" in output
        # tier2 has more results section
        assert "### More results" in output


class TestSelectFormat:
    """Tests for the unified select_format system used by search."""

    def test_json_mode(self):
        from siftd.output.format_registry import select_format

        fmt = select_format(json_mode=True, is_tty=False)
        assert fmt.name == "json"

    def test_tty_gets_terminal(self):
        from siftd.output.format_registry import select_format

        fmt = select_format(json_mode=False, is_tty=True)
        assert fmt.name == "terminal"

    def test_non_tty_gets_markdown(self):
        from siftd.output.format_registry import select_format

        fmt = select_format(json_mode=False, is_tty=False)
        assert fmt.name == "markdown"

    def test_explicit_name(self):
        from siftd.output.format_registry import select_format

        fmt = select_format(name="json", is_tty=True)
        assert fmt.name == "json"

    def test_unknown_name_raises(self):
        from siftd.output.format_registry import select_format

        with pytest.raises(ValueError, match="Unknown format"):
            select_format(name="nonexistent")

    def test_all_formats_have_render_search(self):
        """All built-in formats implement render_search."""
        from siftd.output.format_registry import select_format

        for name in ("terminal", "markdown", "json"):
            fmt = select_format(name=name)
            assert hasattr(fmt, "render_search"), f"{name} missing render_search"


class TestDropinFormatters:
    def test_load_valid_dropin(self, tmp_path):
        from siftd.output.format_registry import load_all_formats

        # Create a valid drop-in formatter (new interface)
        formatter_code = '''
FORMATTER_INTERFACE_VERSION = 1
name = "custom"
media_type = "text/plain"

def render_detail(turns, fidelity, **context):
    return "custom output"
'''
        (tmp_path / "custom.py").write_text(formatter_code)

        plugins = load_all_formats(dropin_path=tmp_path)

        # Should include the 3 builtins + 1 dropin
        names = [p.name for p in plugins]
        assert "custom" in names

    @pytest.mark.parametrize("declaration", ["", 'name = "json"\n'])
    def test_invalid_json_dropin_warns_without_replacing_builtin(self, test_db, declaration):
        import json
        import subprocess
        import sys

        from siftd.output.format_registry import load_all_formats
        from siftd.paths import formatters_dir

        dropins = formatters_dir()
        dropins.mkdir(parents=True)
        broken = dropins / "broken_json.py"
        broken.write_text(declaration)
        assert not any(info.source_path == broken for info in load_all_formats(dropins))

        result = subprocess.run(
            [sys.executable, "-c", "from siftd.cli import main; raise SystemExit(main())",
             "--db", str(test_db), "query", "--json"],
            capture_output=True, text=True, timeout=15,
        )
        assert result.returncode == 0
        rows = json.loads(result.stdout)["result"]
        assert [(row["workspace"], row["tokens"]) for row in rows] == [
            ("/test/project", 350), ("/test/project", 150),
        ]
        assert result.stderr.count("broken_json.py") == 1

    def test_skip_underscore_files(self, tmp_path):
        from siftd.output.format_registry import load_all_formats

        # Files starting with _ should be skipped
        (tmp_path / "_helper.py").write_text("name = 'helper'")

        plugins = load_all_formats(dropin_path=tmp_path)

        names = [p.name for p in plugins]
        assert "helper" not in names

    def test_dropin_overrides_builtin(self, tmp_path):
        from siftd.output.format_registry import load_all_formats

        # Create a drop-in that overrides 'json' (new interface)
        formatter_code = '''
FORMATTER_INTERFACE_VERSION = 1
name = "json"
media_type = "application/json"

def render_detail(turns, fidelity, **context):
    return "overridden"
'''
        (tmp_path / "json_override.py").write_text(formatter_code)

        plugins = load_all_formats(dropin_path=tmp_path)

        # Find the json plugin
        json_plugins = [p for p in plugins if p.name == "json"]
        assert len(json_plugins) == 1
        # Should be the dropin, not the builtin
        assert json_plugins[0].origin != "builtin"


class TestValidateFormatter:
    def test_valid_module(self):
        module = MagicMock()
        module.FORMATTER_INTERFACE_VERSION = 1
        module.name = "test"
        module.media_type = "text/plain"
        module.render_detail = lambda turns, fidelity, **ctx: ""

        error = validate_formatter(module, "test")

        assert error is None

    def test_missing_name(self):
        module = MagicMock(spec=[])  # No attributes

        error = validate_formatter(module, "test")

        assert error is not None
        assert "name" in error

    def test_wrong_name_type(self):
        module = MagicMock()
        module.FORMATTER_INTERFACE_VERSION = 1
        module.name = 123  # Should be str
        module.media_type = "text/plain"
        module.render_detail = lambda turns, fidelity, **ctx: ""

        error = validate_formatter(module, "test")

        assert error is not None
        assert "str" in error and "int" in error  # type mismatch

    def test_missing_render_detail(self):
        module = MagicMock()
        module.FORMATTER_INTERFACE_VERSION = 1
        module.name = "test"
        module.media_type = "text/plain"
        del module.render_detail  # Remove the callable

        error = validate_formatter(module, "test")

        assert error is not None
        assert "render_detail" in error

    def test_wrong_interface_version(self):
        module = MagicMock()
        module.FORMATTER_INTERFACE_VERSION = 99
        module.name = "test"
        module.media_type = "text/plain"
        module.render_detail = lambda turns, fidelity, **ctx: ""

        error = validate_formatter(module, "test")

        assert error is not None
        assert "incompatible" in error


class TestSearchHelpers:
    """Tests for cli_search helper functions used by the new formatter flow."""

    def test_aggregate_conversations(self, enriched_results):

        conv_results = _aggregate_conversations(enriched_results, limit=10)

        assert len(conv_results) == 1
        r = conv_results[0]
        assert r["max_score"] == 0.85
        assert r["chunk_count"] == 2
        assert r["_workspace"] == "project"

    def test_aggregate_conversations_respects_limit(self):

        results = [
            {"conversation_id": f"conv{i}", "score": 0.9 - i * 0.1,
             "chunk_type": "prompt", "text": f"Result {i}",
             "_workspace": "", "_started_at": ""}
            for i in range(5)
        ]

        conv_results = _aggregate_conversations(results, limit=2)
        assert len(conv_results) == 2

    def test_compute_thread_tiers(self):

        results = [
            {"conversation_id": "high", "score": 0.95, "chunk_type": "prompt",
             "display_label": "USER",
             "text": "high", "_workspace": "ws", "_started_at": "2024-01-15"},
            {"conversation_id": "low", "score": 0.45, "chunk_type": "prompt",
             "display_label": "USER",
             "text": "low", "_workspace": "ws", "_started_at": "2024-01-16"},
        ]

        tier1, tier2 = _compute_thread_tiers(results)

        assert len(tier1) == 1
        assert tier1[0]["conversation_id"] == "high"
        assert len(tier2) == 1
        assert tier2[0]["conversation_id"] == "low"

    def test_compute_thread_tiers_single(self):
        """Single result at mean goes to tier2."""

        results = [
            {"conversation_id": "only", "score": 0.8, "chunk_type": "prompt",
             "display_label": "USER",
             "text": "only result", "_workspace": "ws", "_started_at": "2024-01-15"},
        ]

        tier1, tier2 = _compute_thread_tiers(results)

        assert len(tier1) == 0
        assert len(tier2) == 1

    def test_fetch_search_metadata(self, mock_conn, sample_results):
        from siftd.api.search import enrich_search_metadata
        from siftd.domain.search_types import SearchChunk

        chunks = [SearchChunk.from_mapping(r) for r in sample_results]
        enrich_search_metadata(mock_conn, chunks)

        for c in chunks:
            # SearchChunk exposes the render keys via its Mapping interface.
            assert c["_workspace"] == "project"
            assert c["_started_at"] == "2024-01-15"
