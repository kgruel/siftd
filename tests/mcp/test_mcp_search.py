"""Tests for MCP search tool."""

from contextlib import closing

import pytest
from conftest import make_conversation
from fakes.embedding_corpus import use_backend
from fakes.embeddings import FakeBackend
from mcp.server.fastmcp.exceptions import ToolError

from mcp_helpers import call_tool, make_server, seed_db
from siftd.api.search import build_index, search_view
from siftd.domain import ContentBlock, Prompt
from siftd.paths import db_path, embeddings_db_path
from siftd.storage.sqlite import open_database
from siftd.storage.tags import apply_tag, get_or_create_tag


def _conversation_with_prompts(prompts: list[str], *, workspace: str = "/test/primary", external_id: str = "conv"):
    conv = make_conversation(external_id=external_id, workspace_path=workspace)
    conv.prompts = [
        Prompt(
            external_id=f"{external_id}-p{index}",
            timestamp=f"2024-01-01T10:00:0{index}Z",
            content=[ContentBlock(block_type="text", content={"text": text})],
        )
        for index, text in enumerate(prompts)
    ]
    return conv


def test_search_fts_returns_addressable_hit_filtered_by_workspace(tmp_path):
    db = tmp_path / "mcp.db"
    prompts = ["Prelude", "Before the match", "Semaphore debugging", "After the match"]
    primary = _conversation_with_prompts(prompts, workspace="/test/primary", external_id="primary")
    decoy = _conversation_with_prompts(["Semaphore debugging"], workspace="/test/other", external_id="decoy")
    primary_id, _ = seed_db(db, [primary, decoy])

    result = call_tool(make_server(db), "search", q="semaphore", workspace="/test/primary")
    assert result["mode"] == "fts"
    (hit,) = result["results"]
    assert hit["conversation_id"] == primary_id
    assert hit["turn_index"] == 2
    assert "semaphore" in hit["text"].lower()


def test_search_empty_results_when_query_has_no_matches(tmp_path):
    db = tmp_path / "mcp.db"
    seed_db(db, [_conversation_with_prompts(["Hello world"])])

    result = call_tool(make_server(db), "search", q="nonexistentkeyword")
    assert result["results"] == []


def test_search_thread_view_groups_tiers_without_post_hoc_trim(tmp_path):
    db = tmp_path / "mcp.db"
    c1 = _conversation_with_prompts(["Semaphore debugging"], workspace="/test/primary", external_id="c1")
    c2 = _conversation_with_prompts(["Semaphore debugging"], workspace="/test/other", external_id="c2")
    ids = set(seed_db(db, [c1, c2]))

    thread = call_tool(make_server(db), "search", q="semaphore", view="thread", n=1)
    assert thread["view"] == "thread"
    assert thread["result_count"] == 2
    assert {hit["conversation_id"] for hit in [*thread["tier1"], *thread["tier2"]]} == ids


def test_search_conversations_view_returns_summaries(tmp_path):
    db = tmp_path / "mcp.db"
    (conv_id,) = seed_db(db, [_conversation_with_prompts(["Semaphore debugging"])])

    result = call_tool(make_server(db), "search", q="semaphore", view="conversations")
    assert result["view"] == "conversations"
    assert any(row["conversation_id"] == conv_id for row in result["results"])


def test_search_compacts_oversized_results_to_fit_budget(tmp_path, monkeypatch):
    db = tmp_path / "mcp.db"
    conv = _conversation_with_prompts(
        [f"Semaphore debugging {index} " + ("padding " * 80) for index in range(5)],
        workspace="/test/primary",
        external_id="c1",
    )
    (conv_id,) = seed_db(db, [conv])
    monkeypatch.setattr("siftd.serialization.mcp.MAX_RESULT_BYTES", 3500)

    result = call_tool(make_server(db), "search", q="semaphore", n=5)
    assert result["truncated"] is True
    assert result["results"][0]["conversation_id"] == conv_id
    assert len(result["results"][0]["text"]) <= 200


def test_search_filters_by_tag(tmp_path):
    db = tmp_path / "mcp.db"
    tagged = _conversation_with_prompts(["Semaphore debugging"], external_id="tagged")
    untagged = _conversation_with_prompts(["Semaphore debugging"], external_id="untagged")
    tagged_id, _ = seed_db(db, [tagged, untagged])
    with closing(open_database(db)) as conn:
        tag_id = get_or_create_tag(conn, "topic")
        apply_tag(conn, "conversation", tagged_id, tag_id)
        conn.commit()

    result = call_tool(make_server(db), "search", q="semaphore", tag=["topic"])
    assert [row["conversation_id"] for row in result["results"]] == [tagged_id]


def test_search_requires_non_empty_query(tmp_path):
    db = tmp_path / "mcp.db"
    seed_db(db, [make_conversation()])
    with pytest.raises(ToolError, match="Provide a non-empty search query"):
        call_tool(make_server(db), "search", q="   ")


def test_search_translates_invalid_date_to_tool_error(tmp_path):
    db = tmp_path / "mcp.db"
    seed_db(db, [make_conversation()])
    with pytest.raises(ToolError, match=r"invalid date format.*not-a-date"):
        call_tool(make_server(db), "search", q="hello", since="not-a-date")


def test_search_rejects_unknown_argument_with_accepted_inputs(tmp_path):
    db = tmp_path / "mcp.db"
    seed_db(db, [make_conversation()])
    with pytest.raises(ToolError, match=r"include_derivative.*Accepted arguments:.*q") as exc_info:
        call_tool(make_server(db), "search", q="hello", include_derivative=True)
    assert "view" in str(exc_info.value)


def test_search_on_alternate_db_uses_fts_and_ignores_configured_index(tmp_path, monkeypatch):
    class _CountingBackend(FakeBackend):
        def __init__(self) -> None:
            super().__init__("fastembed", "bge-small")
            self.queries: list[str] = []

        def embed_query(self, text: str) -> list[float]:
            self.queries.append(text)
            return super().embed_query(text)

    backend = _CountingBackend()
    use_backend(monkeypatch, backend)

    configured_db = db_path()
    (main_id,) = seed_db(configured_db, [_conversation_with_prompts(["Semaphore debugging"], external_id="main")])
    build_index(db_path=configured_db, embed_db_path=embeddings_db_path())
    backend.queries.clear()

    alt_db = tmp_path / "alternate.db"
    (alt_id,) = seed_db(alt_db, [_conversation_with_prompts(["Semaphore debugging"], external_id="alt")])

    configured_result = call_tool(make_server(configured_db), "search", q="semaphore")
    assert configured_result["mode"] == "hybrid"
    assert [row["conversation_id"] for row in configured_result["results"]] == [main_id]
    assert backend.queries == ["semaphore"]

    alt_result = call_tool(make_server(alt_db), "search", q="semaphore")
    assert alt_result["mode"] == "fts"
    assert [row["conversation_id"] for row in alt_result["results"]] == [alt_id]
    assert backend.queries == ["semaphore"]


def test_mcp_search_does_not_write_search_log_when_enabled(tmp_path, monkeypatch):
    monkeypatch.setattr("siftd.config.get_search_log_enabled", lambda: True)
    db = tmp_path / "mcp.db"
    seed_db(db, [_conversation_with_prompts(["Semaphore debugging"])])
    server = make_server(db)

    matched = call_tool(server, "search", q="semaphore")
    assert len(matched["results"]) == 1
    empty = call_tool(server, "search", q="nonexistent_token_xyz")
    assert empty["results"] == []

    with closing(open_database(db, read_only=True)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM search_events").fetchone()[0] == 0

    # Control: direct API search_view still records when logging is enabled.
    search_view("semaphore", db_path=db, mode="fts", exclude_active=False)
    with closing(open_database(db, read_only=True)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM search_events").fetchone()[0] == 1
