"""In-process MCP tests for the session `tag` tool."""

from contextlib import closing

import pytest
from conftest import ClaudeSession
from mcp.server.fastmcp.exceptions import ToolError
from mcp_helpers import call_tool, make_server

from siftd.api.ingest import run_ingest
from siftd.api.sessions import register_session
from siftd.paths import session_id_file
from siftd.storage.sqlite import create_database, open_database


def _register_live_session(db, workspace, session_id: str, *, write_file: bool = True) -> None:
    db.parent.mkdir(parents=True, exist_ok=True)
    with closing(create_database(db)) as conn:
        register_session(conn, session_id, "claude_code", str(workspace.resolve()), commit=True)
    if write_file:
        sid_file = session_id_file(str(workspace.resolve()))
        sid_file.parent.mkdir(parents=True, exist_ok=True)
        sid_file.write_text(session_id)


def test_tag_queues_conversation_tags_and_applies_at_ingest(tmp_path, monkeypatch):
    db = tmp_path / "mcp.db"
    workspace = tmp_path / "proj"
    workspace.mkdir()
    logs = tmp_path / "logs"
    logs.mkdir()

    session_key = "claude_code::sess-conv-1"
    _register_live_session(db, workspace, session_key)
    monkeypatch.chdir(workspace)

    server = make_server(db)
    first = call_tool(server, "tag", tags=["decision:auth", "topic:mcp"])
    assert first == {
        "session_id": session_key,
        "entity_type": "conversation",
        "queued": ["decision:auth", "topic:mcp"],
        "already_queued": [],
    }

    second = call_tool(server, "tag", tags=["decision:auth", "new-tag"])
    assert second["queued"] == ["new-tag"]
    assert second["already_queued"] == ["decision:auth"]

    ClaudeSession(logs, session_id="sess-conv-1", cwd=str(workspace)).build()
    run_ingest(db_path=db, adapter_names=["claude_code"], scan_paths=[str(logs)], no_fetch=True)

    with closing(open_database(db, read_only=True)) as conn:
        rows = conn.execute(
            """
            SELECT t.name, ta.target_kind
            FROM tag_assignments ta
            JOIN tags t ON t.id = ta.tag_id
            WHERE ta.target_kind = 'conversation'
            ORDER BY t.name
            """
        ).fetchall()
    assert [(r["name"], r["target_kind"]) for r in rows] == [
        ("decision:auth", "conversation"),
        ("new-tag", "conversation"),
        ("topic:mcp", "conversation"),
    ]


def test_tag_queues_exchange_tag_and_applies_at_ingest(tmp_path, monkeypatch):
    db = tmp_path / "mcp.db"
    workspace = tmp_path / "proj"
    workspace.mkdir()
    logs = tmp_path / "logs"
    logs.mkdir()

    session_key = "claude_code::sess-ex-1"
    _register_live_session(db, workspace, session_key)
    monkeypatch.chdir(workspace)

    server = make_server(db)
    result = call_tool(server, "tag", tags=["key-turn"], exchange=2)
    assert result == {
        "session_id": session_key,
        "entity_type": "exchange",
        "exchange": 2,
        "queued": ["key-turn"],
        "already_queued": [],
    }

    ClaudeSession(logs, exchanges=2, session_id="sess-ex-1", cwd=str(workspace)).build()
    run_ingest(db_path=db, adapter_names=["claude_code"], scan_paths=[str(logs)], no_fetch=True)

    with closing(open_database(db, read_only=True)) as conn:
        rows = conn.execute(
            """
            SELECT t.name, ta.target_kind, ta.target_id
            FROM tag_assignments ta
            JOIN tags t ON t.id = ta.tag_id
            WHERE t.name = 'key-turn'
            """
        ).fetchall()
        prompts = conn.execute(
            "SELECT id FROM events WHERE kind = 'prompt' ORDER BY timestamp ASC"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["target_kind"] == "exchange"
    assert rows[0]["target_id"] == prompts[1]["id"]


@pytest.mark.parametrize(
    "bad_tag",
    ["siftd:derivative", "siftd:custom", "SIFTD:upper", "shell:test", "shell:custom"],
)
def test_tag_refuses_reserved_prefixes(tmp_path, monkeypatch, bad_tag):
    db = tmp_path / "mcp.db"
    workspace = tmp_path / "proj"
    workspace.mkdir()
    _register_live_session(db, workspace, "claude_code::sess-res")
    monkeypatch.chdir(workspace)

    server = make_server(db)
    with pytest.raises(ToolError, match="reserved prefix"):
        call_tool(server, "tag", tags=[bad_tag])

    with closing(open_database(db, read_only=True)) as conn:
        count = conn.execute("SELECT COUNT(*) FROM pending_tags").fetchone()[0]
    assert count == 0


@pytest.mark.parametrize(
    ("bad_tags", "match"),
    [
        ([], "at least 1 item"),
        (["   "], "non-empty"),
    ],
)
def test_tag_rejects_empty_tags(tmp_path, monkeypatch, bad_tags, match):
    db = tmp_path / "mcp.db"
    workspace = tmp_path / "proj"
    workspace.mkdir()
    _register_live_session(db, workspace, "claude_code::sess-empty")
    monkeypatch.chdir(workspace)

    server = make_server(db)
    with pytest.raises(ToolError, match=match):
        call_tool(server, "tag", tags=bad_tags)


def test_tag_unregistered_session_explains_hook_requirement(tmp_path, monkeypatch):
    db = tmp_path / "mcp.db"
    workspace = tmp_path / "unregistered"
    workspace.mkdir()
    monkeypatch.chdir(workspace)

    server = make_server(db)
    with pytest.raises(ToolError, match="session-start hook") as exc_info:
        call_tool(server, "tag", tags=["decision:test"])
    assert "siftd install plugin" in str(exc_info.value)


def test_tag_falls_back_to_active_sessions_table(tmp_path, monkeypatch):
    db = tmp_path / "mcp.db"
    workspace = tmp_path / "proj"
    workspace.mkdir()
    session_key = "claude_code::sess-db-only"
    _register_live_session(db, workspace, session_key, write_file=False)
    monkeypatch.chdir(workspace)

    server = make_server(db)
    result = call_tool(server, "tag", tags=["from-db"])
    assert result["session_id"] == session_key
    assert result["queued"] == ["from-db"]
