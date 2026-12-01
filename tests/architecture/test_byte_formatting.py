"""Ratchet literal binary-unit divisions that could bypass fmt_bytes."""

import ast

from architecture.support import SRC, source_files


def _is_binary_scale(value: object) -> bool:
    if not isinstance(value, int) or value < 1024:
        return False
    while value % 1024 == 0:
        value //= 1024
    return value == 1


def test_no_bare_1024_division_in_cli_or_doctor():
    offenders = []
    for root in (SRC / "cli", SRC / "doctor"):
        for path in source_files(root):
            for node in ast.walk(ast.parse(path.read_text())):
                if (
                    isinstance(node, ast.BinOp)
                    and isinstance(node.op, (ast.Div, ast.FloorDiv))
                    and isinstance(node.right, ast.Constant)
                    and _is_binary_scale(node.right.value)
                ):
                    offenders.append(f"{path.relative_to(SRC)}:{node.lineno}")

    assert not offenders, f"Check literal binary-unit divisions; for display use fmt_bytes: {offenders}"
