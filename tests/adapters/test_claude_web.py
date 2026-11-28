"""Claude web mirror decoding, branch selection, and loss accounting."""

import json
from pathlib import Path

import pytest

from siftd.adapters import claude_web
from siftd.adapters.contract import adapt
from siftd.adapters.records import Disposition, PromptRec, ResponseRec
from siftd.domain import Source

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


def _envelope(messages, *, origin="api", leaf=None, model="synthetic-model"):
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
        "conversation": conversation,
    }


def _write(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_api_walks_from_current_leaf_and_counts_off_branch_messages(tmp_path):
    messages = [
        _message("human-a", "human", "00000000-provider-root", blocks=[_block("text", text="a")], index=0),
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


@pytest.mark.parametrize("indexed", [True, False], ids=["index-tiebreak", "timestamp"])
def test_export_infers_newest_leaf_and_records_the_selection(tmp_path, indexed):
    messages = [
        _message("root", "human", ROOT_PARENT, blocks=[_block("text", text="prompt")], index=0),
        _message("older-leaf", "assistant", "root", blocks=[_block("text", text="old")], index=1),
        _message("newer-leaf", "assistant", "root", blocks=[_block("text", text="new")], index=2),
    ]
    if not indexed:
        for message in messages:
            message.pop("index")
        messages[1]["created_at"] = "2026-10-24T01:00:00Z"
        messages[2]["created_at"] = "2026-10-24T02:00:00Z"
    messages.reverse()  # Selection follows time/index, not the last array position.
    path = _write(tmp_path / "mirror.json", _envelope(messages, origin="export", model=None))
    assembly = adapt(claude_web).assemble(_source(path))
    (conversation,) = assembly.conversations
    assert [response.external_id for prompt in conversation.prompts for response in prompt.responses] == [
        "newer-leaf"
    ]
    assert conversation.attributes["web.branch_selection"] == "inferred-latest-leaf"
    assert [response.model for prompt in conversation.prompts for response in prompt.responses] == [None]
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
