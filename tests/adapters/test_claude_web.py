"""Claude web mirror decoding, branch selection, and loss accounting."""

import json
from pathlib import Path

import pytest

from siftd.adapters import chatgpt_web, claude_web
from siftd.adapters.contract import adapt
from siftd.adapters.records import Disposition, Ignored, PromptRec, ResponseRec, Session, ToolCallRec, ToolResultRec
from siftd.domain import Source

FIXTURES = Path("tests/fixtures/adapters/claude_web")
ROOT_PARENT = "00000000-0000-0000-0000-000000000000"


def _source(path: Path) -> Source:
    return Source(kind="file", location=path)


def _message(uuid, sender, parent, *, blocks=None, index=0):
    return {
        "uuid": uuid,
        "sender": sender,
        "parent_message_uuid": parent,
        "index": index,
        "created_at": "2026-10-24T00:00:00Z",
        "content": blocks or [],
        "attachments": [],
        "files": [],
    }


def _block(kind, *, at="2026-10-24T00:00:01Z", **fields):
    return {"type": kind, "start_timestamp": at, **fields}


def _envelope(messages, *, origin="api", leaf=None, model="synthetic-model", listing=None):
    conversation = {
        "uuid": "synthetic-conversation",
        "created_at": "2026-10-24T00:00:00Z",
        "updated_at": "2026-10-24T00:01:00Z",
        "chat_messages": messages,
    }
    if leaf is not None:
        conversation["current_leaf_message_uuid"] = leaf
    if model is not None:
        conversation["model"] = model
    return {
        "siftd_mirror": 1,
        "adapter": "claude_web",
        "id": "synthetic-conversation",
        "origin": origin,
        "listing": listing,
        "conversation": conversation,
    }


def _write(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _fixture(case="api"):
    return _source(FIXTURES / case / "input.json")


def test_sanitized_api_and_synthetic_export_fixtures_are_the_same_conversation():
    api = json.loads((FIXTURES / "api/input.json").read_text())
    export = json.loads((FIXTURES / "synthetic_export/input.json").read_text())
    assert api["origin"] == "api" and export["origin"] == "export"
    assert api["fixture_metadata"]["sanitized"] is True
    assert export["fixture_metadata"]["synthetic"] is True
    api_messages = api["conversation"]["chat_messages"]
    export_messages = export["conversation"]["chat_messages"]
    assert [m["uuid"] for m in api_messages] == [m["uuid"] for m in export_messages]
    for messages in (api_messages, export_messages):
        tool_names = [
            block.get("name")
            for message in messages
            for block in message["content"]
            if block.get("type") == "tool_use"
        ]
        assert tool_names.count("ToolSearch") == 2
    assert [[b["type"] for b in m["content"]] for m in api_messages] == [
        [b["type"] for b in m["content"]] for m in export_messages
    ]
    assert "current_leaf_message_uuid" in api["conversation"]
    assert "current_leaf_message_uuid" not in export["conversation"]
    assert "model" in api["conversation"] and "model" not in export["conversation"]


def test_can_handle_claims_by_mirror_envelope_not_directory_name(tmp_path):
    valid = _write(tmp_path / "not-claude-web" / "mirror.json", _envelope([]))
    wrong = _write(tmp_path / "claude_web" / "other.json", {**_envelope([]), "adapter": "other"})
    assert claude_web.can_handle(_source(valid))
    assert not claude_web.can_handle(_source(wrong))
    assert not claude_web.can_handle(Source(kind="file", location=valid.with_suffix(".jsonl")))


def test_default_locations_are_lazy_and_follow_xdg(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert claude_web.default_locations() == [str(tmp_path / "data/siftd/mirror/claude_web")]
    path = _write(Path(claude_web.default_locations()[0]) / "conversation.json", _envelope([]))
    assert [source.as_path for source in claude_web.discover()] == [path]


def test_api_walks_from_current_leaf_and_counts_off_branch_messages(tmp_path):
    messages = [
        _message("human-a", "human", ROOT_PARENT, blocks=[_block("text", text="a")], index=0),
        _message("human-b", "human", "answer-a", blocks=[_block("text", text="b")], index=2),
        _message("answer-b", "assistant", "human-b", blocks=[_block("text", text="active")], index=3),
        _message("answer-a", "assistant", "human-a", blocks=[_block("text", text="a")], index=1),
        _message("inactive", "assistant", "human-a", blocks=[_block("text", text="inactive")], index=4),
    ]
    path = _write(tmp_path / "mirror.json", _envelope(messages, leaf="answer-b"))
    units = list(claude_web.read(_source(path)))
    assert [unit["message"]["uuid"] for unit in units[1:]] == [
        "human-a", "answer-a", "human-b", "answer-b", "inactive"
    ]
    assert [unit["active"] for unit in units[1:]] == [True, True, True, True, False]

    assembly = adapt(claude_web).assemble(_source(path))
    assert len(assembly.conversations) == 1
    conversation = assembly.conversations[0]
    assert [prompt.external_id for prompt in conversation.prompts] == ["human-a", "human-b"]
    assert [response.external_id for prompt in conversation.prompts for response in prompt.responses] == [
        "answer-a", "answer-b"
    ]
    assert assembly.ledger.reasons[(Disposition.IGNORED, "branch:inactive")] == 1
    assert assembly.ledger.count(Disposition.UNKNOWN) == 0
    assert assembly.ledger.disposed == assembly.ledger.records


def test_root_parent_is_matched_by_zero_uuid_prefix(tmp_path):
    messages = [_message("first", "human", "00000000-provider-root", blocks=[_block("text", text="hello")])]
    path = _write(tmp_path / "mirror.json", _envelope(messages, leaf="first"))
    units = list(claude_web.read(_source(path)))
    assert units[1]["active"] is True


def test_export_infers_newest_leaf_and_records_the_selection(tmp_path):
    messages = [
        _message("root", "human", ROOT_PARENT, blocks=[_block("text", text="prompt")], index=0),
        _message("older-leaf", "assistant", "root", blocks=[_block("text", text="old")], index=1),
        _message("newer-leaf", "assistant", "root", blocks=[_block("text", text="new")], index=2),
    ]
    path = _write(tmp_path / "mirror.json", _envelope(messages, origin="export", model=None))
    assembly = adapt(claude_web).assemble(_source(path))
    (conversation,) = assembly.conversations
    assert [response.external_id for prompt in conversation.prompts for response in prompt.responses] == [
        "newer-leaf"
    ]
    assert conversation.attributes["web.branch_selection"] == "inferred-latest-leaf"
    assert [response.model for prompt in conversation.prompts for response in prompt.responses] == [None]
    assert assembly.ledger.reasons[(Disposition.IGNORED, "branch:inactive")] == 1


def test_export_selects_newest_leaf_by_timestamp_when_indexes_are_absent(tmp_path):
    root = _message("root", "human", ROOT_PARENT, blocks=[_block("text", text="prompt")])
    newest = _message("newest", "assistant", "root", blocks=[_block("text", text="new")])
    older = _message("older", "assistant", "root", blocks=[_block("text", text="old")])
    for message in (root, newest, older):
        message.pop("index")
    newest["created_at"] = "2026-10-24T02:00:00Z"
    older["created_at"] = "2026-10-24T01:00:00Z"

    path = _write(tmp_path / "mirror.json", _envelope([root, newest, older], origin="export", model=None))
    units = list(claude_web.read(_source(path)))
    active_messages = [unit["message"]["uuid"] for unit in units[1:] if unit["active"]]
    assert active_messages == ["root", "newest"]

    assembly = adapt(claude_web).assemble(_source(path))
    (conversation,) = assembly.conversations
    assert [response.external_id for prompt in conversation.prompts for response in prompt.responses] == [
        "newest"
    ]
    assert assembly.ledger.reasons[(Disposition.IGNORED, "branch:inactive")] == 1


def test_pre_2026_export_without_parent_pointers_uses_list_order(tmp_path):
    messages = [
        {"uuid": "old-prompt", "sender": "human", "content": [_block("text", text="one")]},
        {"uuid": "old-answer", "sender": "assistant", "content": [_block("text", text="two")]},
    ]
    path = _write(tmp_path / "mirror.json", _envelope(messages, origin="export", model=None))
    units = list(claude_web.read(_source(path)))
    assert [unit["active"] for unit in units[1:]] == [True, True]
    assembly = adapt(claude_web).assemble(_source(path))
    (conversation,) = assembly.conversations
    assert len(conversation.prompts) == 1 and len(conversation.prompts[0].responses) == 1
    assert conversation.attributes["web.branch_selection"] == "inferred-latest-leaf"


@pytest.mark.parametrize(
    ("sender", "blocks", "expected_text"),
    [
        ("human", None, "legacy text"),
        ("human", [], "legacy text"),
        ("human", [_block("text", text="modern block")], "modern block"),
        ("assistant", None, "legacy text"),
        ("assistant", [], "legacy text"),
        ("assistant", [_block("text", text="modern block")], "modern block"),
    ],
    ids=["human-absent", "human-empty", "human-modern", "assistant-absent", "assistant-empty", "assistant-modern"],
)
def test_legacy_top_level_text_is_used_only_without_content_blocks(sender, blocks, expected_text):
    message = _message("message", sender, ROOT_PARENT, blocks=blocks)
    message["text"] = "legacy text"
    if blocks is None:
        message.pop("content")
    records = claude_web.decoder(_source(Path("synthetic.json"))).decode(
        {
            "kind": "message",
            "message": message,
            "active": True,
            "last_response": True,
            "conversation": {},
        }
    )
    event = next(record for record in records if isinstance(record, PromptRec | ResponseRec))
    assert [block.content["text"] for block in event.content] == [expected_text]


def test_api_fixture_decodes_blocks_tools_project_and_last_response_model():
    assembly = adapt(claude_web).assemble(_fixture())
    (conversation,) = assembly.conversations
    assert conversation.external_id == "claude_web::synthetic-claude-chat-1"
    assert len(conversation.prompts) == 7
    responses = [response for prompt in conversation.prompts for response in prompt.responses]
    assert len(responses) == 7
    assert [response.model for response in responses] == [None] * 6 + ["synthetic-model"]
    assert sum(block.block_type == "thinking" for response in responses for block in response.content) > 0
    calls = [call for prompt in conversation.prompts for response in prompt.responses for call in response.tool_calls]
    assert len(calls) == 6
    assert sum(call.tool_name == "ToolSearch" for call in calls) == 2
    assert all(call.result is not None for call in calls)
    assert any(call.tool_name.startswith("mcp__") for call in calls)
    assert all(call.timestamp == "2026-10-24T00:00:00+00:00" for call in calls)
    assert sum(block.block_type == "image" for prompt in conversation.prompts for block in prompt.content) == 2
    assert conversation.attributes["web.project"] == "Synthetic Web Project"
    assert assembly.ledger.count(Disposition.ORPHAN) == 0
    assert assembly.ledger.count(Disposition.UNKNOWN) == 0
    assert assembly.ledger.disposed == assembly.ledger.records


def test_export_has_no_model_and_marks_its_inferred_branch():
    assembly = adapt(claude_web).assemble(_fixture("synthetic_export"))
    (conversation,) = assembly.conversations
    responses = [response for prompt in conversation.prompts for response in prompt.responses]
    assert responses and all(response.model is None for response in responses)
    assert conversation.attributes["web.branch_selection"] == "inferred-latest-leaf"


def test_human_attachments_are_meta_text_and_files_are_reference_only(tmp_path):
    message = _message(
        "prompt",
        "human",
        ROOT_PARENT,
        blocks=[_block("text", text="visible")],
    )
    message["attachments"] = [{"extracted_content": "attached context"}]
    message["files"] = [{"file_uuid": "file-ref", "file_name": "image.png", "bytes": "must-not-copy"}]
    path = _write(tmp_path / "mirror.json", _envelope([message], leaf="prompt"))
    assembly = adapt(claude_web).assemble(_source(path))
    (conversation,) = assembly.conversations
    blocks = conversation.prompts[0].content
    assert [block.block_type for block in blocks] == ["text", "meta_text", "image"]
    assert blocks[1].content == {"meta_text": "attached context"}
    assert blocks[2].content == {"reference_only": True, "file_uuid": "file-ref", "file_name": "image.png"}
    assert "bytes" not in json.dumps(blocks[2].content)


def test_injected_prompt_block_is_named_ignored(tmp_path):
    message = _message(
        "injected",
        "human",
        ROOT_PARENT,
        blocks=[_block("injected_prompt_block", injection_source="synthetic-policy")],
    )
    path = _write(tmp_path / "mirror.json", _envelope([message], leaf="injected"))
    assembly = adapt(claude_web).assemble(_source(path))
    assert assembly.ledger.reasons[(Disposition.IGNORED, "injected:synthetic-policy")] == 1
    assert assembly.ledger.count(Disposition.UNKNOWN) == 0


def test_tool_blocks_share_the_assistant_message_and_use_block_timestamps(tmp_path):
    message = _message(
        "assistant",
        "assistant",
        "prompt",
        blocks=[
            _block("text", at="2026-10-24T00:00:01Z", text="answer"),
            _block("tool_use", at="2026-10-24T00:00:02Z", id="call-1", name="mcp__Mail__search", input={"q": "x"}),
            _block("tool_result", at="2026-10-24T00:00:03Z", tool_use_id="call-1", content=[{"type": "text", "text": "ok"}]),
        ],
    )
    prompt = _message("prompt", "human", ROOT_PARENT, blocks=[_block("text", text="question")])
    path = _write(tmp_path / "mirror.json", _envelope([prompt, message], leaf="assistant"))
    assembly = adapt(claude_web).assemble(_source(path))
    (conversation,) = assembly.conversations
    response = conversation.prompts[0].responses[0]
    assert response.timestamp == "2026-10-24T00:00:01+00:00"
    call = response.tool_calls[0]
    assert call.tool_name == "mcp__Mail__search"
    assert call.timestamp == "2026-10-24T00:00:02+00:00"
    assert call.attributes["completed_at"] == "2026-10-24T00:00:03+00:00"
    assert call.result == {"content": [{"type": "text", "text": "ok"}]}


def test_api_snapshot_replaces_export_ingest_and_keeps_user_tags(tmp_path, monkeypatch):
    from siftd.fetch.mirror import MirrorEntry, write_entry
    from siftd.ingestion import ingest_all
    from siftd.storage.sqlite import create_database
    from siftd.storage.attributes import get_attribute
    from siftd.storage.tags import apply_tag, get_or_create_tag, get_tags_for

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    export = json.loads((FIXTURES / "synthetic_export/input.json").read_text())
    api = json.loads((FIXTURES / "api/input.json").read_text())

    def write(envelope):
        return write_entry(
            MirrorEntry(
                adapter=envelope["adapter"],
                id=envelope["id"],
                updated_at=envelope["updated_at"],
                origin=envelope["origin"],
                conversation=envelope["conversation"],
                listing=envelope["listing"],
                acquired_at=envelope["acquired_at"],
            ),
            "snapshot",
        )

    assert write(export)
    conn = create_database(tmp_path / "ingest.db")
    first = ingest_all(conn, [claude_web])
    assert first.files_ingested == 1 and first.conversations == 1
    tool_search_alias = conn.execute(
        "SELECT t.name FROM tool_aliases a "
        "JOIN tools t ON t.id=a.tool_id JOIN harnesses h ON h.id=a.harness_id "
        "WHERE h.name=? AND a.raw_name=?",
        ("claude_web", "ToolSearch"),
    ).fetchone()
    assert tool_search_alias is not None and tool_search_alias["name"] == "tool.search"
    row = conn.execute(
        "SELECT c.id FROM conversations c JOIN harnesses h ON h.id=c.harness_id "
        "WHERE h.name=? AND c.external_id=?",
        ("claude_web", "claude_web::synthetic-claude-chat-1"),
    ).fetchone()
    assert row is not None
    tag_id = get_or_create_tag(conn, "test:web-ingest-retained")
    apply_tag(conn, "conversation", row["id"], tag_id, commit=True)

    # A timestamp tie resolves to the API's richer snapshot; replacement must
    # retain the user's tag while the listing metadata reaches the new copy.
    assert write(api)
    second = ingest_all(conn, [claude_web])
    assert second.files_replaced == 1 and second.conversations_replaced == 1
    replacement = conn.execute(
        "SELECT c.id FROM conversations c JOIN harnesses h ON h.id=c.harness_id "
        "WHERE h.name=? AND c.external_id=?",
        ("claude_web", "claude_web::synthetic-claude-chat-1"),
    ).fetchone()
    assert replacement is not None
    assert [tag["name"] for tag in get_tags_for(conn, "conversation", replacement["id"])] == [
        "test:web-ingest-retained"
    ]
    assert get_attribute(conn, "conversation", replacement["id"], "web.project") == "Synthetic Web Project"
    conn.close()


def test_shared_tool_aliases_match_chatgpt_where_they_overlap():
    for name in claude_web.TOOL_ALIASES.keys() & chatgpt_web.TOOL_ALIASES.keys():
        assert claude_web.TOOL_ALIASES[name] == chatgpt_web.TOOL_ALIASES[name]
    assert claude_web.TOOL_ALIASES["python"] == "code.execute"
    assert claude_web.TOOL_ALIASES["canmore.create_textdoc"] == "document.write"
    assert claude_web.DEDUP_STRATEGY == "file"
    assert claude_web.SUPPORT_TIER == "contrib"
    assert claude_web.SUPPORTS_PEEK is False
    assert not hasattr(adapt(claude_web), "peek_scan")
