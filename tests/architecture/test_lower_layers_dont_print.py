"""Detect direct `print(...)` calls in non-presentation packages."""

import ast

from architecture.support import SRC, source_files

SILENT_PACKAGES = ("embeddings", "storage", "ingestion", "api")


def _print_lines(source: str) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "print"
    ]


def test_lower_layers_emit_events_or_log_but_never_call_print_directly():
    offenders = [
        f"{path.relative_to(SRC)}:{line}"
        for package in SILENT_PACKAGES
        for path in source_files(SRC / package)
        for line in _print_lines(path.read_text())
    ]
    assert not offenders, "Emit progress events or log: " + ", ".join(offenders)


def test_detector_distinguishes_print_calls_from_print_in_text():
    assert _print_lines('log.info("print(x)")\nprint("leak")\n') == [2]
