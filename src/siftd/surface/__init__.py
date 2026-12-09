"""Typed CLI, HTTP, and MCP surface built on ``faces`` and ``painted>=0.15.0``."""

from __future__ import annotations

from siftd.surface.ops import build_faces
from siftd.surface.render import print_rendered

__all__ = [
    "build_faces",
    "print_rendered",
]
