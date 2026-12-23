"""MCP stdio server projection over ``faceplate.mcp``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from faceplate import Faces

from siftd.surface.ops import build_faces, default_call_context

_INSTRUCTIONS = (
    "Inspect, search, annotate, capture, and manage past LLM coding sessions. "
    "Start with query or search, then follow a hit with show."
)


def build_mcp_server(
    *,
    index_path: Path | None = None,
    vault_dir: Path | None = None,
    annotations_dir: Path | None = None,
    accounts_dir: Path | None = None,
    vectors_dir: Path | None = None,
    legacy_db: Path | None = None,
    actor: str = "mcp",
    device: str | None = None,
    config_path: Path | None = None,
    read_only: bool = False,
) -> Any:
    """Build a :class:`mcp.server.fastmcp.FastMCP` server with siftd's ``faceplate`` tools registered.

    Search resolves its configured embedder lazily once per server; ``[embed]`` changes require a restart.
    """
    try:
        from faceplate.mcp import register
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError("MCP server requires optional MCP dependencies; install with 'uv sync --extra mcp'") from exc

    ctx = default_call_context(
        index_path=index_path,
        vault_dir=vault_dir,
        annotations_dir=annotations_dir,
        accounts_dir=accounts_dir,
        vectors_dir=vectors_dir,
        legacy_db=legacy_db,
        actor=actor,
        device=device,
        config_path=config_path,
    )
    catalog = build_faces(default_context=ctx)
    if read_only:
        catalog = Faces(
            name=catalog.name, ops=tuple(op for op in catalog.ops if op.kind == "query"), translate=catalog.translate
        )
    server = FastMCP("siftd", instructions=_INSTRUCTIONS)
    register(catalog, server)
    return server


def run_mcp_stdio(
    *,
    index_path: Path | None = None,
    vault_dir: Path | None = None,
    annotations_dir: Path | None = None,
    accounts_dir: Path | None = None,
    vectors_dir: Path | None = None,
    legacy_db: Path | None = None,
    device: str | None = None,
    config_path: Path | None = None,
    read_only: bool = False,
) -> None:
    """Boot the stdio MCP server over :func:`siftd.surface.ops.build_faces`."""
    build_mcp_server(
        index_path=index_path,
        vault_dir=vault_dir,
        annotations_dir=annotations_dir,
        accounts_dir=accounts_dir,
        vectors_dir=vectors_dir,
        legacy_db=legacy_db,
        device=device,
        config_path=config_path,
        read_only=read_only,
    ).run(transport="stdio")


__all__ = ["build_mcp_server", "run_mcp_stdio"]
