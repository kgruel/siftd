"""Typed CLI, HTTP, and MCP surface built on ``faceplate`` and ``painted>=0.15.0``."""

from __future__ import annotations

from siftd.surface.mcp_server import build_mcp_server, run_mcp_stdio
from siftd.surface.ops import CallContext, build_faces, default_call_context, translate_error
from siftd.surface.render import (
    emit,
    markdown_to_block,
    print_rendered,
    render_json,
    render_markdown,
    render_terminal,
    resolve_ansi,
)

__all__ = [
    "CallContext",
    "build_faces",
    "build_mcp_server",
    "default_call_context",
    "emit",
    "markdown_to_block",
    "print_rendered",
    "render_json",
    "render_markdown",
    "render_terminal",
    "resolve_ansi",
    "run_mcp_stdio",
    "translate_error",
]
