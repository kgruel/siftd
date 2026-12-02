"""Ratchet: the layers below the CLI never decide what a terminal looks like."""

from __future__ import annotations

import ast

from architecture.support import SRC, source_files

SILENT_PACKAGES = ("embeddings", "storage", "ingestion", "api")

ALLOWED: dict[str, str] = {}


def _print_lines(path) -> list[int]:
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
    stale = [
        rel
        for rel in ALLOWED
        if not (SRC / rel).exists() or not _print_lines(SRC / rel)
    ]
    assert not stale, f"allowlisted files that no longer print: {stale}"
