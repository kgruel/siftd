"""ChatGPT web tree order, loss accounting, and mirror-to-database decoding."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from siftd.adapters import chatgpt_web
from siftd.adapters.contract import adapt
from siftd.adapters.records import Disposition, Ignored, ResponseRec, Session, Unknown
from siftd.domain import Source

FIXTURES = Path("tests/fixtures/adapters/chatgpt_web")


def _source(path: Path) -> Source:
    return Source(kind="file", location=path)


def _message(role, content_type="text", *, text="fixture", model="model-a", recipient="all", at=1_792_814_401):
    return {
        "author": {"role": role},
        "recipient": recipient,
        "metadata": {"model_slug": model},
        "create_time": at,
        "content": {"content_type": content_type, "parts": [text]},
    }


def _envelope(mapping, current_node, *, gizmo_id=None):
    return {
        "id": "synthetic-chat",
        "conversation": {
            "create_time": 1_792_814_400,
            "update_time": 1_792_814_500,
            "current_node": current_node,
            "gizmo_id": gizmo_id,
            "mapping": mapping,
        },
    }


def _write(path: Path, value: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
    return path


def _fixture_source(case="api"):
    return _source(FIXTURES / case / "input.json")


def test_api_and_synthetic_export_fixtures_name_the_same_conversation():
    api = json.loads((FIXTURES / "api/input.json").read_text())
    export = json.loads((FIXTURES / "synthetic_export/input.json").read_text())
    assert api["origin"] == "api" and export["origin"] == "export"
    assert export["fixture_metadata"]["synthetic"] is True
    assert api["conversation"] == export["conversation"]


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


def test_sanitized_api_fixture_decodes_bounds_thoughts_and_tool_tree():
    assembly = adapt(chatgpt_web).assemble(_fixture_source())
    (conversation,) = assembly.conversations

    assert conversation.external_id == "chatgpt_web::synthetic-chat-1"
    assert conversation.started_at == "2026-10-24T04:00:00+00:00"
    assert conversation.ended_at == "2026-10-24T06:46:40+00:00"
    assert len(conversation.prompts) == 3
    assert all(prompt.timestamp.endswith("+00:00") for prompt in conversation.prompts)
    responses = [response for prompt in conversation.prompts for response in prompt.responses]
    assert responses and all(response.timestamp.endswith("+00:00") for response in responses)
    assert sum(response.model == "gpt-test-model" for response in responses) == 13

    thoughts = [
        block
        for response in responses
        for block in response.content
        if block.block_type == "thinking"
    ]
    assert thoughts
    assert all(block.content["text"] and block.content["summary"] for block in thoughts)

    calls = [call for response in responses for call in response.tool_calls]
    assert len(calls) == 5
    assert {call.tool_name for call in calls} == {"web.run"}
    fixture = json.loads((FIXTURES / "api/input.json").read_text())["conversation"]["mapping"]
    result_parents = {
        node["parent"]
        for node in fixture.values()
        if ((node.get("message") or {}).get("author") or {}).get("role") == "tool"
    }
    assert {call.external_id for call in calls if call.result is not None} == result_parents
    assert sum(call.result is not None for call in calls) == 3
    assert sum(call.result is None for call in calls) == 2
    assert assembly.ledger.count(Disposition.ORPHAN) == 0
    assert assembly.ledger.count(Disposition.UNKNOWN) == 0
    assert assembly.ledger.count(Disposition.IGNORED) == 4  # root and three reasoning recaps
    assert assembly.ledger.disposed == assembly.ledger.records


def test_message_model_and_create_time_are_decoded_per_message():
    source = _source(Path("synthetic.json"))
    decoder = chatgpt_web.decoder(source)
    units = []
    for node_id, model, at in (
        ("answer-a", "model-a", 1_792_814_401),
        ("answer-b", "model-b", 1_792_814_402),
    ):
        units.append(
            {
                "node_id": node_id,
                "node": {"parent": "prompt", "message": _message("assistant", model=model, at=at)},
                "active": True,
                "conversation": {"create_time": 1_792_814_400, "update_time": 1_792_814_500},
                "envelope": {"id": "synthetic-chat"},
            }
        )
    first = decoder.decode(units[0])
    second = decoder.decode(units[1])
    assert isinstance(first[0], Session)
    responses = [record for record in [*first, *second] if isinstance(record, ResponseRec)]
    assert [response.model for response in responses] == ["model-a", "model-b"]
    assert [response.at for response in responses] == [
        "2026-10-24T04:00:01+00:00",
        "2026-10-24T04:00:02+00:00",
    ]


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
    "content_type",
    [
        "image",
        "audio",
        "brand_new_content_type",
        "reasoning_recap",
        "user_editable_context",
        "model_editable_context",
        None,
    ],
)
def test_unsupported_content_types_are_named_ignored_not_unknown(content_type):
    decoder = chatgpt_web.decoder(_source(Path("synthetic.json")))
    content = {"parts": ["fixture"]}
    if content_type is not None:
        content["content_type"] = content_type
    unit = {
        "node_id": "answer",
        "node": {"parent": "prompt", "message": {**_message("assistant"), "content": content}},
        "active": True,
        "conversation": {"create_time": 1_792_814_400, "update_time": 1_792_814_500},
        "envelope": {"id": "synthetic-chat"},
    }
    records = decoder.decode(unit)
    ignored = next(record for record in records if isinstance(record, Ignored))
    assert ignored.reason == f"content:{content_type or 'missing'}"
    assert not any(isinstance(record, Unknown) for record in records)


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ({"content_type": "text"}, "content:parts:missing"),
        ({"content_type": "text", "parts": None}, "content:parts:null"),
        ({"content_type": "thoughts"}, "content:thoughts:missing"),
        ({"content_type": "thoughts", "thoughts": None}, "content:thoughts:null"),
    ],
)
def test_missing_known_content_shapes_have_named_ignored_reasons(content, reason):
    decoder = chatgpt_web.decoder(_source(Path("synthetic.json")))
    message = _message("assistant")
    message["content"] = content
    records = decoder.decode(
        {
            "node_id": "answer",
            "node": {"parent": "prompt", "message": message},
            "active": True,
            "conversation": {"create_time": 1_792_814_400, "update_time": 1_792_814_500},
            "envelope": {"id": "synthetic-chat"},
        }
    )
    assert any(isinstance(record, ResponseRec) for record in records)
    assert next(record for record in records if isinstance(record, Ignored)).reason == reason


def test_unsupported_text_parts_have_a_named_ignored_disposition():
    decoder = chatgpt_web.decoder(_source(Path("synthetic.json")))
    message = _message("assistant")
    message["content"]["parts"] = ["visible text", {"content_type": "image"}]
    records = decoder.decode(
        {
            "node_id": "answer",
            "node": {"parent": "prompt", "message": message},
            "active": True,
            "conversation": {"create_time": 1_792_814_400, "update_time": 1_792_814_500},
            "envelope": {"id": "synthetic-chat"},
        }
    )
    assert any(isinstance(record, ResponseRec) for record in records)
    ignored = next(record for record in records if isinstance(record, Ignored))
    assert ignored.reason == "content:part:image"


def test_aliases_and_peek_opt_out_are_explicit():
    assert chatgpt_web.TOOL_ALIASES == {
        "web.run": "search.web",
        "browser": "search.web",
        "python": "code.execute",
        "canmore.create_textdoc": "document.write",
        "canmore.update_textdoc": "document.write",
        "canmore.comment_textdoc": "document.write",
        "canmore.delete_textdoc": "document.write",
    }
    assert chatgpt_web.SUPPORTS_PEEK is False
    wrapped = adapt(chatgpt_web)
    assert not hasattr(wrapped, "peek_scan")
    assert not hasattr(wrapped, "peek_exchanges")


def test_api_snapshot_replaces_export_ingest_and_keeps_user_tags(tmp_path, monkeypatch):
    from siftd.fetch.mirror import MirrorEntry, write_entry
    from siftd.ingestion import ingest_all
    from siftd.storage.sqlite import create_database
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
                acquired_at=envelope["acquired_at"],
            ),
            "snapshot",
        )

    assert write(export)
    conn = create_database(tmp_path / "ingest.db")
    first = ingest_all(conn, [chatgpt_web])
    assert first.files_ingested == 1 and first.conversations == 1
    aliases = {
        row["raw_name"]: row["name"]
        for row in conn.execute(
            "SELECT a.raw_name, t.name FROM tool_aliases a "
            "JOIN tools t ON t.id=a.tool_id JOIN harnesses h ON h.id=a.harness_id "
            "WHERE h.name=?",
            ("chatgpt_web",),
        )
    }
    assert aliases == chatgpt_web.TOOL_ALIASES
    row = conn.execute(
        "SELECT c.id FROM conversations c JOIN harnesses h ON h.id=c.harness_id "
        "WHERE h.name=? AND c.external_id=?",
        ("chatgpt_web", "chatgpt_web::synthetic-chat-1"),
    ).fetchone()
    assert row is not None
    tag_id = get_or_create_tag(conn, "test:web-ingest-retained")
    apply_tag(conn, "conversation", row["id"], tag_id, commit=True)

    # Same identity, newer snapshot: the incoming API payload replaces the
    # export-origin copy, and the adapter's message/bounds still reach storage.
    api["conversation"]["update_time"] += 60
    api["updated_at"] = datetime.fromtimestamp(api["conversation"]["update_time"], UTC).isoformat()
    assert write(api)
    second = ingest_all(conn, [chatgpt_web])
    assert second.files_replaced == 1 and second.conversations_replaced == 1
    replacement = conn.execute(
        "SELECT c.id FROM conversations c JOIN harnesses h ON h.id=c.harness_id "
        "WHERE h.name=? AND c.external_id=?",
        ("chatgpt_web", "chatgpt_web::synthetic-chat-1"),
    ).fetchone()
    assert replacement is not None
    retained = get_tags_for(conn, "conversation", replacement["id"])
    assert [tag["name"] for tag in retained] == ["test:web-ingest-retained"]
    stored = conn.execute("SELECT ended_at FROM conversations WHERE id=?", (replacement["id"],)).fetchone()
    assert stored["ended_at"] == "2026-10-24T06:47:40+00:00"
    conn.close()
