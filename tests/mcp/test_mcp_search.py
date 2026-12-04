"""Tests for MCP search tool."""

from contextlib import closing

import pytest
from conftest import make_conversation
from mcp.server.fastmcp.exceptions import ToolError

from mcp_helpers import call_tool, make_server, seed_db
from siftd.domain import ContentBlock, Prompt
from siftd.paths import embeddings_db_path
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


def test_search_around_context_truncates_oversized_exchanges(tmp_path):
    db = tmp_path / "mcp.db"
    prompts = ["Prelude", "Before", "Semaphore debugging", "After", "Follow-up " * 8000]
    (conv_id,) = seed_db(db, [_conversation_with_prompts(prompts, workspace="/test/primary")])
    server = make_server(db)

    hit = call_tool(server, "search", q="semaphore", workspace="/test/primary")["results"][0]
    large = call_tool(
        server,
        "search",
        q="semaphore",
        workspace="/test/primary",
        around="semaphore",
        turns="0:+2",
    )
    assert large["truncated"] is True
    assert large["results"][0]["conversation_id"] == conv_id
    assert large["results"][0]["event_id"] == hit["event_id"]


def test_search_tag_enumeration_without_query(tmp_path):
    db = tmp_path / "mcp.db"
    (conv_id,) = seed_db(db, [_conversation_with_prompts(["Tagged content"])])
    with closing(open_database(db)) as conn:
        tag_id = get_or_create_tag(conn, "topic")
        apply_tag(conn, "conversation", conv_id, tag_id)
        conn.commit()

    result = call_tool(make_server(db), "search", tag=["topic"])
    assert result["mode"] == "tags"
    assert any(row["conversation_id"] == conv_id for row in result["results"])


def test_search_requires_query_or_tag_filter(tmp_path):
    db = tmp_path / "mcp.db"
    seed_db(db, [make_conversation()])
    with pytest.raises(ToolError, match="Provide a search query or a tag filter"):
        call_tool(make_server(db), "search", q="   ")


def test_search_rejects_ranked_options_on_tag_enumeration(tmp_path):
    db = tmp_path / "mcp.db"
    seed_db(db, [make_conversation()])
    with pytest.raises(ToolError, match="Tag enumeration accepts"):
        call_tool(make_server(db), "search", tag=["topic"], no_tag=["topic"])


def test_search_rejects_around_without_chunks_view(tmp_path):
    db = tmp_path / "mcp.db"
    seed_db(db, [make_conversation()])
    with pytest.raises(ToolError, match="Phrase context requires"):
        call_tool(make_server(db), "search", q="hello", view="conversations", around="hello")


def test_search_semantic_on_alternate_db_does_not_open_configured_index(tmp_path):
    db = tmp_path / "alternate.db"
    seed_db(db, [_conversation_with_prompts(["Semaphore debugging"])])

    # Write a corrupt index at the configured path; alternate DB must never touch it.
    index = embeddings_db_path()
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_bytes(b"unrelated index")

    with pytest.raises(ToolError, match="db\\.path"):
        call_tool(make_server(db), "search", q="semaphore", mode="semantic")
