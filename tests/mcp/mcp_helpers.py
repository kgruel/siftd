"""Shared helpers for in-process MCP tool tests."""

import asyncio
from contextlib import closing
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from siftd.domain import Conversation
from siftd.mcp.read import register_reads
from siftd.mcp.search import register_search
from siftd.mcp.tags import register_tags
from siftd.storage.fts import rebuild_fts_index
from siftd.storage.sqlite import create_database, store_conversation
from siftd.storage.usage_rollup import rebuild_rollups


def make_server(db: Path) -> FastMCP:
    """Create an in-process FastMCP server registered against *db*."""
    server = FastMCP("siftd")
    register_search(server, db)
    register_reads(server, db)
    register_tags(server, db)
    return server


def call_tool(server: FastMCP, name: str, **arguments: Any) -> dict[str, Any]:
    """Invoke a registered MCP tool in-process and return its structured dict."""
    result = asyncio.run(server.call_tool(name, arguments))
    if isinstance(result, tuple):
        return result[1]
    assert isinstance(result, dict)
    return result


def seed_db(db: Path, conversations: list[Conversation]) -> list[str]:
    """Populate *db* with *conversations*, rebuild rollups and FTS, and return IDs."""
    db.parent.mkdir(parents=True, exist_ok=True)
    with closing(create_database(db)) as conn:
        ids = [store_conversation(conn, conv) for conv in conversations]
        rebuild_rollups(conn)
        rebuild_fts_index(conn)
        conn.commit()
    return ids
