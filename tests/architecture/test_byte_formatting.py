"""Detect literal power-of-1024 divisors in CLI and doctor code."""

import ast

from architecture.support import SRC, source_files


def _is_binary_scale(value: object) -> bool:
    if not isinstance(value, int) or value < 1024:
        return False
    while value % 1024 == 0:
        value //= 1024
    return value == 1


def _literal_binary_divisors(source: str):
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, (ast.Div, ast.FloorDiv))
            and isinstance(node.right, ast.Constant)
            and _is_binary_scale(node.right.value)
        ):
            yield node.lineno


def test_no_literal_binary_unit_division_in_cli_or_doctor():
    offenders = [
        f"{path.relative_to(SRC)}:{line}"
        for package in ("cli", "doctor")
        for path in source_files(SRC / package)
        for line in _literal_binary_divisors(path.read_text())
    ]
    assert not offenders, f"Check literal binary-unit divisions; for display use fmt_bytes: {offenders}"


def test_detector_matches_only_literal_binary_unit_divisors():
    for exponent in range(1, 7):
        scale = 1024**exponent
        source = f"n / {scale}\nn // {scale}\nn / {scale - 1}\nn * {scale}\n{scale} / n\n"
        assert list(_literal_binary_divisors(source)) == [1, 2]
