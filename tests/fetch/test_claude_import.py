"""Claude export recognition, mirror writes, and CLI-to-database replacement."""

from __future__ import annotations

import copy
import json
import sqlite3
import zipfile
from pathlib import Path

from siftd.api.fetch import import_path
from siftd.fetch import chatgpt_web, claude_web
from siftd.fetch.mirror import MirrorEntry, write_entry


def _conversation() -> dict:
    """A small, fully synthetic Claude export row with two branch leaves."""
    return {
        "uuid": "synthetic-claude-import",
        "created_at": "2026-10-24T00:00:00Z",
        "updated_at": "2026-10-24T00:01:00Z",
        "chat_messages": [
            {
                "uuid": "synthetic-prompt",
                "sender": "human",
                "parent_message_uuid": "00000000-0000-0000-0000-000000000000",
                "created_at": "2026-10-24T00:00:00Z",
                "content": [{"type": "text", "text": "Synthetic prompt."}],
            },
            {
                "uuid": "synthetic-api-leaf",
                "sender": "assistant",
                "parent_message_uuid": "synthetic-prompt",
                "created_at": "2026-10-24T00:00:01Z",
                "content": [{"type": "text", "text": "Synthetic API branch."}],
            },
            {
                "uuid": "synthetic-inferred-leaf",
                "sender": "assistant",
                "parent_message_uuid": "synthetic-prompt",
                "created_at": "2026-10-24T00:00:02Z",
                "content": [{"type": "text", "text": "Synthetic later branch."}],
            },
        ],
    }


def test_sniff_requires_claude_member_name_and_conversation_shape(tmp_path):
    row = _conversation()
    named = tmp_path / "conversations.json"
    named.write_text(json.dumps([row]))
    assert claude_web.sniff(named)

    wrong_name = tmp_path / "export.json"
    wrong_name.write_text(json.dumps([row]))
    assert not claude_web.sniff(wrong_name)

    chatgpt = tmp_path / "chatgpt.json"
    chatgpt.write_text(json.dumps([{"id": "synthetic-chatgpt", "mapping": {}}]))
    assert not claude_web.sniff(chatgpt)
    assert not chatgpt_web.sniff(named)


def test_claude_zip_requires_supported_member_and_matching_payload(tmp_path):
    archive_path = tmp_path / "conversations-000.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("readme.txt", "synthetic archive note")
        archive.writestr("nested/conversations.json", json.dumps([_conversation()]))

    assert claude_web.sniff(archive_path)
    (entry,) = list(claude_web.explode(archive_path))
    assert entry.adapter == "claude_web"
    assert entry.id == "synthetic-claude-import"
    assert entry.origin == "export"
    assert entry.listing is None

    wrong_member = tmp_path / "wrong-member.zip"
    with zipfile.ZipFile(wrong_member, "w") as archive:
        archive.writestr("export.json", json.dumps([_conversation()]))
    assert not claude_web.sniff(wrong_member)

    chatgpt_archive = tmp_path / "chatgpt.zip"
    with zipfile.ZipFile(chatgpt_archive, "w") as archive:
        archive.writestr("conversations.json", json.dumps([{"id": "synthetic", "mapping": {}}]))
    assert not claude_web.sniff(chatgpt_archive)
    assert chatgpt_web.sniff(chatgpt_archive)


def test_import_registry_routes_both_provider_shapes_without_cross_claims(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    claude_path = tmp_path / "claude" / "conversations.json"
    claude_path.parent.mkdir()
    claude_path.write_text(json.dumps([_conversation()]))
    assert import_path(claude_path) == 1

    chatgpt_path = tmp_path / "chatgpt" / "conversations.json"
    chatgpt_path.parent.mkdir()
    chatgpt_path.write_text(
        json.dumps(
            [
                {
                    "id": "synthetic-chatgpt-import",
                    "create_time": 1_798_200_000,
                    "mapping": {},
                }
            ]
        )
    )
    assert import_path(chatgpt_path) == 1

    mirror = tmp_path / "data/siftd/mirror"
    assert (mirror / "claude_web/synthetic-claude-import.json").is_file()
    assert not (mirror / "chatgpt_web/synthetic-claude-import.json").exists()
    assert (mirror / "chatgpt_web/synthetic-chatgpt-import.json").is_file()
    assert not (mirror / "claude_web/synthetic-chatgpt-import.json").exists()


def test_cli_import_stores_and_indexes_legacy_top_level_message_text(tmp_path, monkeypatch):
    from siftd.cli import main
    from siftd.storage.fts import search_content

    data_home = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    # Synthetic pre-2026 export shape: top-level text, no content blocks or parent pointers.
    legacy = {
        "uuid": "synthetic-legacy-claude-import",
        "created_at": "2025-12-01T00:00:00Z",
        "updated_at": "2025-12-01T00:01:00Z",
        "chat_messages": [
            {
                "uuid": "synthetic-legacy-prompt",
                "sender": "human",
                "text": "Synthetic legacy prompt prompttoken.",
            },
            {
                "uuid": "synthetic-legacy-response",
                "sender": "assistant",
                "text": "Synthetic legacy response uniqueterm.",
            },
        ],
    }
    export_path = tmp_path / "legacy" / "conversations.json"
    export_path.parent.mkdir()
    export_path.write_text(json.dumps([legacy]))
    assert main(["ingest", "--import", str(export_path), "-a", "claude_web", "-v"]) == 0

    conn = sqlite3.connect(data_home / "siftd/siftd.db")
    conn.row_factory = sqlite3.Row
    conversation = conn.execute(
        "SELECT c.id FROM conversations c JOIN harnesses h ON h.id=c.harness_id "
        "WHERE h.name='claude_web' AND c.external_id=?",
        ("claude_web::synthetic-legacy-claude-import",),
    ).fetchone()
    assert conversation is not None
    stored = conn.execute(
        "SELECT e.kind, ec.content FROM events e "
        "JOIN event_content ec ON ec.event_id=e.id "
        "WHERE e.conversation_id=? ORDER BY e.sequence, ec.block_index",
        (conversation["id"],),
    ).fetchall()
    assert [(row["kind"], json.loads(row["content"])) for row in stored] == [
        ("prompt", {"text": "Synthetic legacy prompt prompttoken."}),
        ("response", {"text": "Synthetic legacy response uniqueterm."}),
    ]
    hits = search_content(conn, "response uniqueterm")
    assert any(hit["conversation_id"] == conversation["id"] and hit["kind"] == "response" for hit in hits)
    conn.close()


def test_cli_import_is_idempotent_and_api_replacement_keeps_tags_and_true_leaf(
    tmp_path, monkeypatch
):
    from siftd.cli import main
    from siftd.storage.attributes import get_attribute
    from siftd.storage.tags import apply_tag, get_or_create_tag, get_tags_for

    data_home = tmp_path / "data"
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    conversation = _conversation()
    export_path = tmp_path / "conversations.json"
    export_path.write_text(json.dumps([conversation]))
    args = ["ingest", "--import", str(export_path), "-a", "claude_web", "-v"]
    assert main(args) == 0

    mirror_path = data_home / "siftd/mirror/claude_web/synthetic-claude-import.json"
    envelope = json.loads(mirror_path.read_text())
    assert envelope["origin"] == "export"
    assert envelope["listing"] is None
    db_path = data_home / "siftd/siftd.db"

    def inspect():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT c.id FROM conversations c JOIN harnesses h ON h.id=c.harness_id "
            "WHERE h.name='claude_web' AND c.external_id=?",
            ("claude_web::synthetic-claude-import",),
        ).fetchone()
        assert row is not None
        conversation_id = row["id"]
        responses = conn.execute(
            "SELECT external_id FROM events WHERE conversation_id=? AND kind='response'",
            (conversation_id,),
        ).fetchall()
        selection = get_attribute(conn, "conversation", conversation_id, "web.branch_selection")
        tags = [tag["name"] for tag in get_tags_for(conn, "conversation", conversation_id)]
        conn.close()
        return conversation_id, [response["external_id"] for response in responses], selection, tags

    original_id, response_ids, selection, tags = inspect()
    assert response_ids == ["synthetic-inferred-leaf"]
    assert selection == "inferred-latest-leaf"
    assert tags == []

    # Same export has no new payload or ordering rank: mirror and ingest rows do not churn.
    original_bytes = mirror_path.read_bytes()
    conn = sqlite3.connect(db_path)
    prior_ingested_file = conn.execute(
        "SELECT file_hash, ingested_at FROM ingested_files WHERE path=?", (str(mirror_path),)
    ).fetchone()
    tag_id = get_or_create_tag(conn, "test:claude-web-import-retained")
    apply_tag(conn, "conversation", original_id, tag_id, commit=True)
    conn.close()
    assert main(args) == 0
    assert inspect() == (original_id, response_ids, selection, ["test:claude-web-import-retained"])
    assert mirror_path.read_bytes() == original_bytes
    conn = sqlite3.connect(db_path)
    assert conn.execute(
        "SELECT file_hash, ingested_at FROM ingested_files WHERE path=?", (str(mirror_path),)
    ).fetchone() == prior_ingested_file
    conn.close()

    # A same-time API snapshot outranks the export and selects its explicit, older leaf.
    api_conversation = copy.deepcopy(conversation)
    api_conversation["model"] = "synthetic-api-model"
    api_conversation["current_leaf_message_uuid"] = "synthetic-api-leaf"
    assert write_entry(
        MirrorEntry(
            adapter="claude_web",
            id="synthetic-claude-import",
            updated_at="2026-10-24T00:01:00+00:00",
            origin="api",
            conversation=api_conversation,
            listing={"project": {"name": "Synthetic project"}},
            acquired_at="synthetic-fixed-time",
        ),
        "snapshot",
    )
    assert main(["ingest", "--no-fetch", "-a", "claude_web", "-v"]) == 0

    replacement_id, response_ids, selection, tags = inspect()
    assert replacement_id != original_id
    assert response_ids == ["synthetic-api-leaf"]
    assert selection is None
    assert tags == ["test:claude-web-import-retained"]

    # Re-importing the lower-ranked export cannot overwrite or re-ingest the API copy.
    api_bytes = mirror_path.read_bytes()
    conn = sqlite3.connect(db_path)
    api_ingested_file = conn.execute(
        "SELECT file_hash, ingested_at FROM ingested_files WHERE path=?", (str(mirror_path),)
    ).fetchone()
    conn.close()
    assert main(args) == 0
    assert mirror_path.read_bytes() == api_bytes
    assert inspect() == (replacement_id, response_ids, selection, tags)
    conn = sqlite3.connect(db_path)
    assert conn.execute(
        "SELECT file_hash, ingested_at FROM ingested_files WHERE path=?", (str(mirror_path),)
    ).fetchone() == api_ingested_file
    conn.close()
