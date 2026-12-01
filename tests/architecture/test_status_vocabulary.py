"""Ratchet: nobody hand-writes a status line that ``output.status`` already owns.

The sibling of ``test_lower_layers_dont_print``. That ratchet asks *who* may
print; this one asks *what* a print may say. The enumerable property is narrow
on purpose:

    No ``print(...)`` anywhere in ``src/siftd`` may pass a string whose first
    literal characters are a status prefix — ``Error``, ``Warning``, ``Usage``,
    ``Tip``, ``Note``, ``note:``, ``Hint``, ``Warn``.

Counting *every* ``print`` in ``cli/`` and freezing the number would be the
wrong property: printing the answer IS what a CLI handler does, so the count is
a proxy that fails on good changes (a new command) and passes on bad ones (a
hand-rolled warning replacing a status call in a file that already prints). The
prefix is the actual defect: a line that *claims a severity* while bypassing the
vocabulary that owns severities. Such a line has no glyph, no palette role, no
ASCII degradation, it ignores the stdout/stderr policy (``Error:`` on stdout
corrupts a ``--json`` payload and any pipeline reading it), and it does not go
through ``output.live.notice``, so emitting it during a progress frame shears
every later relative-addressed repaint.

The replacements are all one call: ``status.error`` / ``status.warning`` /
``status.info`` (with ``hint=`` for the remedy), ``cli._common.usage_error`` for
a malformed invocation, ``output.listing`` for a listing under it.

Shrink-only allowlist below; every entry says why it still exists and who will
remove it.
"""

from __future__ import annotations

import ast

from architecture.support import SRC, source_files

# A literal that claims a severity. Matched case-sensitively against the start
# of the first positional argument when that argument's leading text is literal
# (a plain string, or an f-string whose first piece is text).
STATUS_PREFIXES = ("Error", "Warning", "Warn", "Usage", "Tip", "Note", "note:", "Hint")

# "path:function" (relative to src/siftd) -> why this hand-written status line
# survives. Shrink-only: an entry leaves when the line is converted, and a new
# one needs a reason that survives review.
ALLOWED: dict[str, str] = {
    # The config sub-commands print their own one-line usage + example pair.
    # Owned by the term/config-help slice, which rewrites them through the help
    # grammar together with the rest of `config`'s help surface.
    "cli/meta.py:cmd_config": "config get|set|append|remove usage lines — term/config-help",
}


def _leading_literal(node: ast.expr) -> str | None:
    """The literal text a printed expression starts with, if it starts literally."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr) and node.values:
        first = node.values[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value
    return None


def _enclosing_functions(tree: ast.AST) -> dict[int, str]:
    """line number -> name of the innermost function that contains it."""
    owner: dict[int, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for line in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                owner[line] = node.name  # inner defs overwrite outer ones later
    return owner


def _status_prefixed_prints(path) -> list[tuple[int, str, str]]:
    """``(lineno, function, text)`` for prints of a status-prefixed literal."""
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
    """An allowlist naming sites that no longer offend would never tighten."""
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
    """The ratchet must fail when it should — a detector that matches nothing passes."""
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
