"""Tests for MCP read tools: list_conversations and show."""

import json
from contextlib import closing

import pytest
from conftest import COLLIDING_IDS, insert_colliding_events, make_conversation
from mcp.server.fastmcp.exceptions import ToolError

from mcp_helpers import call_tool, make_server, seed_db
from siftd.api.search import search_view
from siftd.domain import ContentBlock, Prompt, Response, ToolCall
from siftd.storage.sqlite import open_database
from siftd.storage.tags import apply_tag, get_or_create_tag


def _multi_turn_conversation(prompts: list[str], *, workspace: str = "/test/primary"):
    conv = make_conversation(workspace_path=workspace)
    conv.prompts = [
        Prompt(
            external_id=f"p{index}",
            timestamp=f"2024-01-01T10:00:0{index}Z",
            content=[ContentBlock(block_type="text", content={"text": text})],
            responses=[
                Response(
                    external_id=f"r{index}",
                    timestamp=f"2024-01-01T10:00:0{index}Z",
                    model="claude-sonnet-4-20250514",
                    content=[ContentBlock(block_type="text", content={"text": f"reply {index}"})],
                )
            ],
        )
        for index, text in enumerate(prompts)
    ]
    return conv


# ---------------------------------------------------------------------------
# list_conversations
# ---------------------------------------------------------------------------


def test_list_conversations_returns_all_ids(tmp_path):
    db = tmp_path / "mcp.db"
    c1 = make_conversation(external_id="c1", workspace_path="/test/one", started_at="2024-01-01T10:00:00Z")
    c2 = make_conversation(external_id="c2", workspace_path="/test/two", started_at="2024-01-02T10:00:00Z")
    ids = seed_db(db, [c1, c2])

    listed = call_tool(make_server(db), "list_conversations")
    assert {row["id"] for row in listed["conversations"]} == set(ids)


def test_list_conversations_respects_n_newest_first(tmp_path):
    db = tmp_path / "mcp.db"
    c_old = make_conversation(external_id="old", started_at="2024-01-01T10:00:00Z")
    c_new = make_conversation(external_id="new", started_at="2024-01-03T10:00:00Z")
    _, new_id = seed_db(db, [c_old, c_new])

    newest = call_tool(make_server(db), "list_conversations", n=1)
    assert [row["id"] for row in newest["conversations"]] == [new_id]


def test_list_conversations_filters_by_workspace_and_tags(tmp_path):
    db = tmp_path / "mcp.db"
    c1 = make_conversation(external_id="c1", workspace_path="/test/alpha")
    c2 = make_conversation(external_id="c2", workspace_path="/test/beta")
    c1_id, c2_id = seed_db(db, [c1, c2])

    with closing(open_database(db)) as conn:
        tag_id = get_or_create_tag(conn, "pinned")
        apply_tag(conn, "conversation", c1_id, tag_id)
        conn.commit()

    server = make_server(db)
    by_ws = call_tool(server, "list_conversations", workspace="beta")
    assert [row["id"] for row in by_ws["conversations"]] == [c2_id]

    by_tag = call_tool(server, "list_conversations", tag=["pinned"])
    assert [row["id"] for row in by_tag["conversations"]] == [c1_id]


@pytest.mark.parametrize(
    ("bad_n", "match"),
    [
        (0, "greater than or equal to 1"),
        (101, "less than or equal to 100"),
    ],
)
def test_list_conversations_rejects_out_of_range_n(tmp_path, bad_n, match):
    db = tmp_path / "mcp.db"
    seed_db(db, [make_conversation()])
    with pytest.raises(ToolError, match=match):
        call_tool(make_server(db), "list_conversations", n=bad_n)


# ---------------------------------------------------------------------------
# show: conversations
# ---------------------------------------------------------------------------


def test_show_conversation_at_turn_window(tmp_path):
    db = tmp_path / "mcp.db"
    prompts = ["Prelude", "Before the match", "Semaphore debugging", "After the match", "Closing"]
    (conv_id,) = seed_db(db, [_multi_turn_conversation(prompts)])

    detail = call_tool(make_server(db), "show", id=conv_id, at_turn=2, turns="-1:+1")
    assert detail["id"] == conv_id
    assert [turn["prompt"] for turn in detail["turns"]] == prompts[1:4]
    assert detail["window"] == {"start": 1, "end": 3, "total_turns": 5}


def test_show_conversation_by_unambiguous_prefix(tmp_path):
    db = tmp_path / "mcp.db"
    (conv_id,) = seed_db(db, [make_conversation()])

    detail = call_tool(make_server(db), "show", id=conv_id[:10])
    assert detail["id"] == conv_id


def test_show_conversation_from_end_and_around_anchors(tmp_path):
    db = tmp_path / "mcp.db"
    prompts = ["First", "Middle needle", "Third", "Fourth"]
    (conv_id,) = seed_db(db, [_multi_turn_conversation(prompts)])
    server = make_server(db)

    tail = call_tool(server, "show", id=conv_id, from_end=True, turns="-1:0")
    assert [turn["prompt"] for turn in tail["turns"]] == ["Third", "Fourth"]

    around = call_tool(server, "show", id=conv_id, around="needle", turns="0:+1")
    assert [turn["prompt"] for turn in around["turns"]] == ["Middle needle", "Third"]


def test_show_conversation_expands_tools_when_requested(tmp_path):
    db = tmp_path / "mcp.db"
    conv = make_conversation(
        tool_calls=[
            ToolCall(
                tool_name="read",
                external_id="tc1",
                input={"path": "/tmp/a.py"},
                result={"text": "file contents"},
                status="success",
            )
        ]
    )
    (conv_id,) = seed_db(db, [conv])
    server = make_server(db)

    without_tools = call_tool(server, "show", id=conv_id)
    assert not any(block.get("type") == "tool_call" for block in without_tools["turns"][0]["narrative"])

    with_tools = call_tool(server, "show", id=conv_id, tools=True)
    assert any(block.get("type") == "tool_call" for block in with_tools["turns"][0]["narrative"])


def test_show_previews_long_text_and_marks_truncated(tmp_path):
    db = tmp_path / "mcp.db"
    long_prompt = "word " * 200
    (conv_id,) = seed_db(db, [_multi_turn_conversation([long_prompt])])

    detail = call_tool(make_server(db), "show", id=conv_id, chars=40)
    assert detail["truncated"] is True
    assert len(detail["turns"][0]["prompt"]) == 40
    assert detail["turns"][0]["prompt"].endswith("…")


# ---------------------------------------------------------------------------
# show: events
# ---------------------------------------------------------------------------


def test_show_event_by_id_returns_prompt_detail(tmp_path):
    db = tmp_path / "mcp.db"
    (conv_id,) = seed_db(db, [_multi_turn_conversation(["Hello", "World"])])
    server = make_server(db)

    detail = call_tool(server, "show", id=conv_id, at_turn=1, turns="0:0")
    event_id = detail["turns"][0]["prompt_id"]

    event = call_tool(server, "show", id=event_id)
    assert event["kind"] == "prompt"
    assert event["conversation_id"] == conv_id


def test_show_event_previews_long_content_and_marks_truncated(tmp_path):
    db = tmp_path / "mcp.db"
    (conv_id,) = seed_db(db, [_multi_turn_conversation(["word " * 100])])
    server = make_server(db)

    event_id = call_tool(server, "show", id=conv_id)["turns"][0]["prompt_id"]
    event = call_tool(server, "show", id=event_id, chars=30)
    assert event["truncated"] is True
    assert len(event["content"][0]["content"]) == 30
    assert event["content"][0]["content"].endswith("…")


# ---------------------------------------------------------------------------
# show: error contracts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"id": "   "}, "conversation or event ID"),
        ({"id": "01ZZZZZZZZZZZZZZZZZZZZZZZZ"}, "No conversation or event matches"),
        ({"id": "abc", "chars": 0}, "greater than or equal to 1"),
        ({"id": "abc", "chars": 10001}, "less than or equal to 10000"),
    ],
)
def test_show_rejects_invalid_inputs(tmp_path, kwargs, match):
    db = tmp_path / "mcp.db"
    seed_db(db, [make_conversation()])
    with pytest.raises(ToolError, match=match):
        call_tool(make_server(db), "show", **kwargs)


def test_show_rejects_multiple_anchors(tmp_path):
    db = tmp_path / "mcp.db"
    (conv_id,) = seed_db(db, [_multi_turn_conversation(["a", "b"])])
    with pytest.raises(ToolError, match="at most one"):
        call_tool(make_server(db), "show", id=conv_id, at_turn=0, from_end=True)


def test_show_rejects_turn_window_over_20_turns(tmp_path):
    db = tmp_path / "mcp.db"
    (conv_id,) = seed_db(db, [_multi_turn_conversation(["a", "b"])])
    with pytest.raises(ToolError, match="at most 20 turns"):
        call_tool(make_server(db), "show", id=conv_id, turns="0:25")


def test_show_rejects_out_of_bounds_at_turn(tmp_path):
    db = tmp_path / "mcp.db"
    (conv_id,) = seed_db(db, [_multi_turn_conversation(["a", "b"])])
    with pytest.raises(ToolError, match="out of range"):
        call_tool(make_server(db), "show", id=conv_id, at_turn=99, turns="-1:+1")


def test_show_rejects_turn_window_options_on_event_id(tmp_path):
    db = tmp_path / "mcp.db"
    (conv_id,) = seed_db(db, [_multi_turn_conversation(["a", "b"])])
    server = make_server(db)
    event_id = call_tool(server, "show", id=conv_id)["turns"][0]["prompt_id"]

    with pytest.raises(ToolError, match="conversation ID"):
        call_tool(server, "show", id=event_id, at_turn=0)
    with pytest.raises(ToolError, match="conversation ID"):
        call_tool(server, "show", id=event_id, turns="-1:+1")


def test_show_reports_ambiguous_prefix(tmp_path):
    db = tmp_path / "mcp.db"
    (conv_id,) = seed_db(db, [make_conversation()])
    with closing(open_database(db)) as conn:
        insert_colliding_events(conn, conv_id)
        conn.commit()

    with pytest.raises(ToolError) as exc_info:
        call_tool(make_server(db), "show", id=COLLIDING_IDS[0][:8])

    payload = json.loads(str(exc_info.value).split("Error executing tool show: ", 1)[-1])
    assert payload["kind"] == "ambiguous_prefix"
    assert len(payload["matched_ids"]) == 2


def test_mcp_show_does_not_write_search_opens_when_enabled(tmp_path, monkeypatch):
    monkeypatch.setattr("siftd.config.get_search_log_enabled", lambda: True)
    db = tmp_path / "mcp.db"
    (conv_id,) = seed_db(db, [_multi_turn_conversation(["Semaphore debugging"])])
    search_view("semaphore", db_path=db, mode="fts", exclude_active=False)

    call_tool(make_server(db), "show", id=conv_id)

    with closing(open_database(db, read_only=True)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM search_events").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM search_opens").fetchone()[0] == 0
