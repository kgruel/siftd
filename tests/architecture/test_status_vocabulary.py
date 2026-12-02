"""Ratchet: nobody hand-writes a status line that ``output.status`` already owns."""

from __future__ import annotations

import ast

from architecture.support import SRC, source_files

STATUS_PREFIXES = ("Error", "Warning", "Warn", "Usage", "Tip", "Note", "note:", "Hint")

ALLOWED: dict[str, str] = {
    "cli/data.py:_print_doctor_findings": (
        "doctor's plain-text report body: the 'Hint:' continuation under a finding is "
        "the sibling of its 'Fix:' line, not a status line (owner: cli/data.py)"
    ),
}


def _leading_literal(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr) and node.values:
        first = node.values[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value
    return None


def _enclosing_functions(tree: ast.AST) -> dict[int, str]:
    owner: dict[int, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for line in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                owner[line] = node.name
    return owner


def _status_prefixed_prints(path) -> list[tuple[int, str, str]]:
    tree = ast.parse(path.read_text())
    owner = _enclosing_functions(tree)
    found = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "print"
            and node.args
        ):
            continue
        text = _leading_literal(node.args[0])
        if text and text.lstrip().startswith(STATUS_PREFIXES):
            found.append((node.lineno, owner.get(node.lineno, "<module>"), text[:60]))
    return found


def test_status_lines_go_through_the_status_vocabulary():
    offenders: list[str] = []
    for path in source_files(SRC):
        rel = path.relative_to(SRC).as_posix()
        for lineno, func, text in _status_prefixed_prints(path):
            if f"{rel}:{func}" in ALLOWED:
                continue
            offenders.append(f"{rel}:{lineno} ({func}): print({text!r}…)")
    assert not offenders, (
        "status lines must use output.status / cli._common.usage_error:\n  "
        + "\n  ".join(offenders)
        + "\n(see the module docstring; add to ALLOWED only with a reason and an owner)"
    )


def test_the_allowlist_has_no_stale_entries():
    stale = []
    for entry in ALLOWED:
        rel, _, func = entry.partition(":")
        path = SRC / rel
        if not path.exists() or not any(
            f == func for _, f, _ in _status_prefixed_prints(path)
        ):
            stale.append(entry)
    assert not stale, f"allowlisted sites that no longer print a status line: {stale}"


def test_the_detector_sees_a_planted_offender(tmp_path):
    planted = tmp_path / "offender.py"
    planted.write_text(
        'import sys\n'
        'def f(x):\n'
        '    print("Error: boom", file=sys.stderr)\n'
        '    print(f"Warning: {x} is odd")\n'
        '    print("all good")\n'
    )
    found = _status_prefixed_prints(planted)
    assert [(lineno, func) for lineno, func, _ in found] == [(3, "f"), (4, "f")]
