"""Terminal, Markdown, and JSON renderers built on ``painted>=0.15.0``.

Color discipline (locked ruling):
- Whenever ``siftd`` prints a ``painted`` block, it MUST pass an explicit
  ``no_color=not use_ansi`` to :func:`painted.print_block` (enforced by
  ``tests/architecture/``).
"""

from __future__ import annotations

import sys
from typing import Any, TextIO

from painted import Block, print_block


def resolve_ansi(*, stream: TextIO | None = None, force_color: bool | None = None) -> bool:
    """Resolve ANSI color policy explicitly for ``painted.print_block``."""
    if force_color is not None:
        return force_color
    out = stream if stream is not None else sys.stdout
    return bool(getattr(out, "isatty", lambda: False)())


def print_rendered(block: Block, *, stream: TextIO | None = None, use_ansi: bool | None = None) -> None:
    """Single door for ``painted.print_block``: always passes explicit ``no_color=not use_ansi``."""
    ansi = resolve_ansi(stream=stream) if use_ansi is None else use_ansi
    print_block(block, stream=stream or sys.stdout, no_color=not ansi)


def render_markdown(data: Any) -> str:
    """Render an op answer as Markdown (implemented in Stage 1 ``surface``)."""
    raise NotImplementedError("Stage 1 surface worker")
