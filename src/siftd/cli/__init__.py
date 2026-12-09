"""CLI entrypoint (``siftd = "siftd.cli:main"``)."""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    """Dispatch CLI commands (``capture``, ``erase``, ``ingest``/``rebuild``, ``search``,
    ``query``, ``show``, ``tag``/``annotate``, ``export``, ``stats``, ``peek``,
    ``serve``, ``mcp``, ``config``).
    """
    _ = argv if argv is not None else sys.argv[1:]
    raise NotImplementedError("Stage 1 surface worker")
