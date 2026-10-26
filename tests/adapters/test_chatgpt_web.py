"""Web adapter contracts, ChatGPT tree order, and named loss accounting."""

import json
from pathlib import Path

import pytest

from siftd.adapters import chatgpt_web, claude_web
from siftd.adapters.contract import adapt
from siftd.adapters.records import Disposition, Ignored, Session, Unknown
from siftd.domain import Source


def _source(path: Path) -> Source:
    return Source(kind="file", location=path)


def _message(role):
    return {
        "author": {"role": role},
        "recipient": "all",
        "metadata": {"model_slug": "model-a"},
        "create_time": 1_792_814_401,
        "content": {"content_type": "text", "parts": ["fixture"]},
    }


def _envelope(mapping, current_node):
    return {
        "id": "synthetic-chat",
        "conversation": {
            "create_time": 1_792_814_400,
            "update_time": 1_792_814_500,
            "current_node": current_node,
            "mapping": mapping,
        },
    }


def _write(path: Path, value: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
    return path


def test_read_follows_parent_ancestry_not_mapping_or_lexical_order(tmp_path):
    mapping = {
        "z-root": {"parent": None, "message": None},
        "m-prompt": {"parent": "z-root", "message": _message("user")},
        "a-answer": {"parent": "m-prompt", "message": _message("assistant")},
        "b-inactive": {"parent": "m-prompt", "message": _message("assistant")},
    }
    # The JSON object is lexically ordered with the answer before its prompt.
    path = _write(tmp_path / "mirror/chatgpt_web/order.json", _envelope(mapping, "a-answer"))
    source = _source(path)

    units = list(chatgpt_web.read(source))
    assert [(unit["node_id"], unit["active"]) for unit in units] == [
        ("z-root", True),
        ("m-prompt", True),
        ("a-answer", True),
        ("b-inactive", False),
    ]

    assembly = adapt(chatgpt_web).assemble(source)
    assert len(assembly.conversations) == 1
    conversation = assembly.conversations[0]
    assert len(conversation.prompts) == 1
    assert len(conversation.prompts[0].responses) == 1
    assert conversation.preamble == []
    assert assembly.ledger.count(Disposition.IGNORED) == 2  # null root and inactive branch
    assert assembly.ledger.reasons[(Disposition.IGNORED, "node:root")] == 1
    assert assembly.ledger.reasons[(Disposition.IGNORED, "branch:inactive")] == 1
    assert assembly.ledger.count(Disposition.UNKNOWN) == 0


@pytest.mark.parametrize(
    ("gizmo_id", "expected"),
    [("g-p-project-1", {"web.project": "g-p-project-1"}), ("g-custom-1", {"web.gpt": "g-custom-1"})],
)
def test_gizmo_identity_is_stored_under_the_matching_attribute(gizmo_id, expected):
    decoder = chatgpt_web.decoder(_source(Path("synthetic.json")))
    unit = {
        "node_id": "root",
        "node": {"parent": None, "message": None},
        "active": True,
        "conversation": {"gizmo_id": gizmo_id, "create_time": 1_792_814_400, "update_time": 1_792_814_500},
        "envelope": {"id": "synthetic-chat"},
    }
    records = decoder.decode(unit)
    session = next(record for record in records if isinstance(record, Session))
    assert session.attributes == expected


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ({"content_type": kind}, f"content:{kind}")
        for kind in ("image", "reasoning_recap", "user_editable_context", "model_editable_context")
    ] + [
        ({}, "content:missing"),
        ({"content_type": "code"}, "content:code:text:invalid"),
        ({"content_type": "multimodal_text", "parts": [{"content_type": "image_asset_pointer"}]},
         "content:part:image_asset_pointer"),
        ({"content_type": "text"}, "content:parts:missing"),
        ({"content_type": "text", "parts": None}, "content:parts:null"),
        ({"content_type": "thoughts"}, "content:thoughts:missing"),
        ({"content_type": "thoughts", "thoughts": None}, "content:thoughts:null"),
        ({"content_type": "text", "parts": ["visible", {"content_type": "image"}]}, "content:part:image"),
    ],
)
def test_unsupported_content_has_a_named_ignored_disposition(content, reason):
    decoder = chatgpt_web.decoder(_source(Path("synthetic.json")))
    records = decoder.decode(
        {
            "node_id": "answer",
            "node": {"parent": "prompt", "message": {**_message("assistant"), "content": content}},
            "active": True,
            "conversation": {"create_time": 1_792_814_400, "update_time": 1_792_814_500},
            "envelope": {"id": "synthetic-chat"},
        }
    )
    assert [record.reason for record in records if isinstance(record, Ignored)] == [reason]
    assert not any(isinstance(record, Unknown) for record in records)


@pytest.mark.parametrize("adapter", [chatgpt_web, claude_web], ids=lambda adapter: adapter.NAME)
def test_web_adapter_contract(tmp_path, adapter):
    from siftd.storage.sqlite import CANONICAL_TOOLS

    valid = _write(tmp_path / "arbitrary-directory/mirror.json", {"siftd_mirror": 1, "adapter": adapter.NAME})
    wrong = _write(tmp_path / adapter.NAME / "other.json", {"siftd_mirror": 1, "adapter": "other"})
    assert adapter.can_handle(_source(valid))
    assert not adapter.can_handle(_source(wrong))
    assert not adapter.can_handle(_source(valid.with_suffix(".jsonl")))
    assert adapter.DEDUP_STRATEGY == "file"
    assert adapter.SUPPORT_TIER == "contrib"
    assert adapter.SUPPORTS_PEEK is False
    assert not hasattr(adapt(adapter), "peek_scan")
    assert not hasattr(adapt(adapter), "peek_exchanges")
    expected = {
        "python": "code.execute",
        "canmore.create_textdoc": "document.write",
        "canmore.update_textdoc": "document.write",
        "canmore.comment_textdoc": "document.write",
        "canmore.delete_textdoc": "document.write",
    }
    expected.update(
        {"web.run": "search.web", "browser": "search.web"}
        if adapter is chatgpt_web else {"ToolSearch": "tool.search"}
    )
    assert adapter.TOOL_ALIASES == expected
    assert set(expected.values()) <= {tool["name"] for tool in CANONICAL_TOOLS}
