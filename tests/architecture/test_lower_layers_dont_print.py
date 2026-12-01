"""Ratchet: the layers below the CLI never decide what a terminal looks like.

``print()`` in ``embeddings/``, ``storage/``, ``ingestion/`` or ``api/`` is a
lower layer owning the terminal, and it fails in four ways at once: it is
invisible to ``--json`` (which it corrupts), it ignores the live tier (a bare
write during an in-place frame scrolls the viewport and shears every later
relative-addressed repaint), it cannot degrade, and it duplicates whatever
completion line the command prints afterwards. The embeddings build was the
worst case — ``Embedding N new chunks...`` plus a ``i/N`` line per batch on
stdout, under a CLI that then printed its own summary.

The dissolution is the ``ProgressEvent`` stream (``domain/progress.py``): a
producer emits events and the ``siftd`` logger carries anything that is a note
rather than progress (``output.live._LogQuiesce`` holds the logger for the
duration of a live region and replays it below the final frame). Rendering is
the caller's — exactly one ``ProgressConsumer``.

This is a ratchet, not a style rule: the allowlist below only ever shrinks, and
every entry states why it is not a terminal decision.
"""

from __future__ import annotations

import ast

from architecture.support import SRC, source_files

# The layers that must stay silent. ``cli/``, ``output/``, ``doctor/``,
# ``serve/`` and ``peek/`` are deliberately absent: presenting IS their job.
SILENT_PACKAGES = ("embeddings", "storage", "ingestion", "api")

# path (relative to src/siftd) -> why this print is not a terminal decision.
# Shrink-only, and currently EMPTY: every site these packages had was converted
# (the embeddings build and the vector sidecar to events + logs). A new entry
# needs a reason that survives review — "it was easier" is not one.
ALLOWED: dict[str, str] = {}


def _print_lines(path) -> list[int]:
    """Line numbers of ``print(...)`` calls in ``path``."""
    tree = ast.parse(path.read_text())
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "print"
    ]


def test_lower_layers_emit_events_or_log_but_never_print():
    offenders: list[str] = []
    for package in SILENT_PACKAGES:
        for path in source_files(SRC / package):
            rel = path.relative_to(SRC).as_posix()
            if rel in ALLOWED:
                continue
            for line in _print_lines(path):
                offenders.append(f"{rel}:{line}")
    assert not offenders, (
        "lower layers must emit ProgressEvents or log, never print:\n  "
        + "\n  ".join(offenders)
        + "\n(see the module docstring; add to ALLOWED only with a reason)"
    )


def test_the_allowlist_has_no_stale_entries():
    """A ratchet that names files which no longer print would never tighten."""
    stale = [
        rel
        for rel in ALLOWED
        if not (SRC / rel).exists() or not _print_lines(SRC / rel)
    ]
    assert not stale, f"allowlisted files that no longer print: {stale}"
