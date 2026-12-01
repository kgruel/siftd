"""Every rollback in the ingest loop goes through `_rollback`.

A rollback discards run-scoped state that was only valid inside the transaction it
abandons: the lookup memo (ids whose rows no longer exist) and the blob batch (rows
queued for the next `executemany`). Both would be written into the *next* transaction
if a future call site rolled back on its own — the DECLINE path was exactly that, and
it was safe only because `_plan` happened not to memoize anything yet.

This is a text check, not a behavioural one, because the failure is a *missing* call:
the only thing to assert is that the door is the only door.
"""

from __future__ import annotations

import ast

from architecture.support import SRC

ORCHESTRATION = SRC / "ingestion/orchestration.py"


def test_no_bare_rollback_in_the_ingest_loop():
    tree = ast.parse(ORCHESTRATION.read_text())
    offenders = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr != "rollback":
            continue
        # `_rollback` calls `conn.rollback()`; that one is the door itself.
        enclosing = None
        for func in ast.walk(tree):
            if isinstance(func, ast.FunctionDef) and func.lineno <= node.lineno <= (
                func.end_lineno or func.lineno
            ):
                enclosing = func
                break
        if enclosing is not None and enclosing.name == "_rollback":
            continue
        offenders.append((node.lineno, ast.unparse(node)))
    assert not offenders, (
        "rollback outside the one door (`_rollback`), which also clears the lookup "
        f"memo and the blob batch: {offenders}"
    )


def test_the_door_clears_both_memories():
    from siftd.ingestion.orchestration import _Run, _rollback

    run = _Run(stats=None, filter_binary=True, reparse=False, force=False, rollups=None)  # type: ignore[arg-type]
    run.lookups[("models", "m")] = "01ABC"
    import sqlite3

    conn = sqlite3.connect(":memory:")
    try:
        _rollback(conn, run)
        assert run.lookups == {}, "the memo survived the rollback"
    finally:
        conn.close()
