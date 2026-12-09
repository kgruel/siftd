"""MCP stdio server projection over ``faces.mcp``."""

from __future__ import annotations

from pathlib import Path


def run_mcp_stdio(
    *,
    index_path: Path | None = None,
    vault_dir: Path | None = None,
    annotations_dir: Path | None = None,
    vectors_dir: Path | None = None,
) -> None:
    """Boot the stdio MCP server over :func:`siftd.surface.ops.build_faces`."""
    raise NotImplementedError("Stage 1 surface worker")
