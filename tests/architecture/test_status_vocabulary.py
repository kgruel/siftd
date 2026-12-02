"""Detect direct print calls whose leading literal spells a status prefix."""

import ast
import re
from collections import Counter

from architecture.support import SRC, source_files

# Doctor's indented Hint line is part of a finding body, not a status line.
# Allow exactly one such line, wherever that report is assembled in the module.
ALLOWED = Counter({("cli/data.py", "    Hint: "): 1})
PREFIX = re.compile(r"^(?:Error|Warning|Warn|Usage|Tip|Note|Hint):", re.IGNORECASE)


def _status_literals(source):
    for node in ast.walk(ast.parse(source)):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "print"
            and node.args
        ):
            continue
        first = node.args[0]
        if isinstance(first, ast.JoinedStr) and first.values:
            first = first.values[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            if PREFIX.match(first.value.lstrip()):
                yield first.value


def test_no_unapproved_literal_status_prefixes_in_print_calls():
    found = Counter(
        (path.relative_to(SRC).as_posix(), literal)
        for path in source_files(SRC)
        for literal in _status_literals(path.read_text())
    )
    assert not found - ALLOWED, f"Use output.status for: {found - ALLOWED}"
    assert not ALLOWED - found, f"Stale exceptions: {ALLOWED - found}"


def test_detector_distinguishes_literal_prefixes_from_prose():
    source = '''
print("Error: unavailable", file=sys.stderr)
print(f"Warning: {detail}")
print("Note-taking is enabled")
print("The word Error: appears here")
'''
    assert list(_status_literals(source)) == ["Error: unavailable", "Warning: "]
