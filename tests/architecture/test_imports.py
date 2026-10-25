"""Test import dependency rules to enforce layered architecture.

Uses a declarative dependency manifest to keep architecture rules explicit
and in sync with the codebase.
"""

import ast
from pathlib import Path

import pytest

from architecture.support import REPO_ROOT, SRC, source_files

# Architecture groups (layered, lowest → highest):
# - domain: pure data models (no internal dependencies)
# - utilities: shared helpers (paths, ids, config, git, plugin discovery, math)
# - serialization: domain → dict transforms (narrative walker, JSON shapes)
# - content: content filters + built-in query templates
# - storage: SQLite access and migrations
# - embeddings: vector index & similarity operations
# - adapters: log parsers for external tools
# - ingestion: ingest/backfill pipeline coordination
# - peek: live session scanning/inspection
# - search: query API over storage + embeddings
# - output: result formatting/printing
# - doctor: diagnostics and validation
# - serve: HTTP team sync server (optional [serve] extra)
# - api: public programmatic API surface
# - cli: command-line interface entrypoints
ALLOWED_DEPS: dict[str, list[str]] = {
    "domain": [],
    "utilities": [],
    "serialization": ["domain", "utilities"],
    "content": [],
    "storage": ["domain", "content", "utilities"],
    "embeddings": ["domain", "storage", "utilities"],
    "adapters": ["domain", "content", "utilities"],
    "fetch": ["domain", "utilities"],
    "ingestion": ["domain", "storage", "adapters", "content", "utilities"],
    "peek": ["domain", "adapters", "utilities"],
    "search": ["domain", "storage", "embeddings", "peek", "utilities"],
    "output": ["domain", "storage", "search", "serialization", "utilities", "content"],
    "doctor": ["domain", "storage", "adapters", "embeddings", "output", "utilities"],
    "serve": [
        "domain",
        "storage",
        "search",
        "serialization",
        "api",
        "output",
        "utilities",
    ],  # output: html_routes uses format_registry + html_fmt for fragment rendering
    "api": [
        "domain",
        "storage",
        "search",
        "serialization",
        "peek",
        "doctor",
        "ingestion",
        "embeddings",
        "content",
        "output",
        "adapters",
        "fetch",
        "utilities",
    ],
    "cli": ["api", "output", "utilities", "serve", "doctor"],
}

# Map top-level siftd modules to architecture groups.
# CLI modules are handled via prefix in group_for_module().
MODULE_GROUPS: dict[str, str] = {
    "domain": "domain",
    "serialization": "serialization",
    "storage": "storage",
    "api": "api",
    "search": "search",
    "embeddings": "embeddings",
    "peek": "peek",
    "doctor": "doctor",
    "ingestion": "ingestion",
    "adapters": "adapters",
    "content": "content",
    "fetch": "fetch",
    "output": "output",
    "serve": "serve",
    "builtin_queries": "content",
    "backfill": "ingestion",
    "config": "utilities",
    "config_sync": "utilities",
    "pricing": "utilities",
    "credentials": "utilities",
    "paths": "utilities",
    "ids": "utilities",
    "math": "utilities",
    "model_names": "utilities",
    "git": "utilities",
    "plugin_discovery": "utilities",
    "skill_gen": "utilities",
    "tool_query": "utilities",
    "dateparse": "utilities",
    "errors": "utilities",
    "safecall": "utilities",
    "__init__": "api",
}

# Known violations pending refactor.
# Format: (relative_path_from_src_siftd, imported_group)
KNOWN_VIOLATIONS = {
    ("cli/peek.py", "peek"),  # CLI entrypoint needs peek error type
}


def get_siftd_imports(file_path: Path) -> list[str]:
    """Extract siftd.* imports from a Python file.

    Returns list of module paths.
    """
    source = file_path.read_text()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    def is_type_checking_test(node: ast.AST) -> bool:
        if isinstance(node, ast.Name) and node.id == "TYPE_CHECKING":
            return True
        if isinstance(node, ast.Attribute) and node.attr == "TYPE_CHECKING":
            return True
        return False

    class SiftdImportCollector(ast.NodeVisitor):
        def __init__(self) -> None:
            self.imports: list[str] = []
            self._type_checking_depth = 0

        def visit_If(self, node: ast.If) -> None:
            if is_type_checking_test(node.test):
                self._type_checking_depth += 1
                for child in node.body:
                    self.visit(child)
                self._type_checking_depth -= 1
                for child in node.orelse:
                    self.visit(child)
                return
            self.generic_visit(node)

        def visit_Import(self, node: ast.Import) -> None:
            if self._type_checking_depth:
                return
            for alias in node.names:
                if alias.name.startswith("siftd."):
                    self.imports.append(alias.name)

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            if self._type_checking_depth:
                return
            if node.module and node.module.startswith("siftd."):
                self.imports.append(node.module)

    collector = SiftdImportCollector()
    collector.visit(tree)
    return collector.imports


def module_name_from_path(file_path: Path, src_dir: Path) -> str:
    """Return full module path (siftd.*) for a source file."""
    rel = file_path.relative_to(src_dir)
    parts = rel.with_suffix("").parts
    return "siftd." + ".".join(parts)


def group_for_module(module_path: str) -> str | None:
    """Return the architecture group for a siftd module path."""
    if not module_path.startswith("siftd"):
        return None

    if module_path == "siftd":
        return "api"

    parts = module_path.split(".")
    if len(parts) < 2:
        return None

    top = parts[1]
    if top == "cli":
        return "cli"

    return MODULE_GROUPS.get(top)


def test_import_rules():
    """Verify that all modules follow import dependency rules."""
    ungrouped_files: list[str] = []
    ungrouped_imports: list[str] = []
    violations: list[str] = []

    for file_path in source_files():
        module_path = module_name_from_path(file_path, SRC)
        source_group = group_for_module(module_path)
        if source_group is None:
            rel_path = file_path.relative_to(SRC)
            ungrouped_files.append(f"{rel_path} ({module_path})")
            continue

        allowed_targets = set(ALLOWED_DEPS.get(source_group, [])) | {source_group}

        for imported_module in get_siftd_imports(file_path):
            target_group = group_for_module(imported_module)
            if target_group is None:
                rel_path = file_path.relative_to(SRC)
                ungrouped_imports.append(f"{rel_path} imports {imported_module}")
                continue

            if target_group in allowed_targets:
                continue

            rel_path = file_path.relative_to(SRC)
            if (str(rel_path), target_group) in KNOWN_VIOLATIONS:
                continue

            violations.append(f"{source_group} ({rel_path}) cannot import {target_group} ({imported_module})")

    if ungrouped_files or ungrouped_imports or violations:
        parts = []
        if ungrouped_files:
            parts.append("Ungrouped modules:\n" + "\n".join(sorted(ungrouped_files)))
        if ungrouped_imports:
            parts.append("Ungrouped imports:\n" + "\n".join(sorted(ungrouped_imports)))
        if violations:
            parts.append("Import violations:\n" + "\n".join(sorted(violations)))
        pytest.fail("\n\n".join(parts))


def test_fetch_and_ingest_boundary_ratchets():
    """Acquisition cannot reach DB; ingestion and adapters cannot reach acquisition/network."""
    violations = []
    for path in source_files():
        rel = path.relative_to(SRC)
        group = group_for_module(module_name_from_path(path, SRC))
        imports = get_siftd_imports(path)
        if group == "fetch":
            for imported in imports:
                target = group_for_module(imported)
                if target not in {"domain", "utilities", "fetch"}:
                    violations.append(f"{rel} imports forbidden {imported}")
        if group in {"adapters", "ingestion"}:
            for imported in imports:
                if (
                    imported == "siftd.fetch"
                    or imported.startswith("siftd.fetch.")
                    or imported == "httpx"
                    or imported.startswith("httpx.")
                    or imported.endswith(".transport")
                ):
                    violations.append(f"{rel} imports acquisition/network {imported}")
    assert not violations, "\\n".join(violations)


def test_known_violations_ratchet():
    """Known violations must not increase. Ratchet down, never up."""
    max_allowed = 1
    actual = len(KNOWN_VIOLATIONS)
    assert actual <= max_allowed, (
        f"KNOWN_VIOLATIONS grew from {max_allowed} to {actual}. "
        f"Fix the new violation instead of adding it to the allowlist."
    )


def find_sqlite3_connect_calls(file_path: Path) -> list[tuple[int, str]]:
    """Find sqlite3.connect() calls in a Python file.

    Returns list of (line_number, call_text) tuples.
    Excludes :memory: connections which don't touch the filesystem.
    """
    source = file_path.read_text()
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    calls = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            # Match sqlite3.connect(...)
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "connect"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "sqlite3"
            ):
                # Allow :memory: connections (no filesystem access)
                if node.args and isinstance(node.args[0], ast.Constant):
                    if node.args[0].value == ":memory:":
                        continue
                calls.append((node.lineno, "sqlite3.connect()"))
    return calls


def test_no_sqlite3_connect_outside_storage():
    """Verify sqlite3.connect() is only used in storage/.

    All DB connections should go through open_database() or open_embeddings_db()
    to ensure consistent read-only handling and avoid WAL/SHM file creation.
    """
    violations = []
    storage_dir = SRC / "storage"

    # adapters/sdk.py provides open_external_db() for reading third-party
    # databases. It stays hand-rolled rather than delegating to
    # storage.connect_read_only: adapters never reach into the storage layer
    # (src/siftd/adapters/README.md), and sdk.py is the authoring surface for
    # drop-in adapters under ~/.config/siftd/adapters/, so routing it through
    # storage would puncture that boundary for every third-party author. The
    # databases it opens belong to other tools, not to siftd.
    adapter_sdk = SRC / "adapters" / "sdk.py"

    for py_file in source_files():
        # Allow sqlite3.connect() inside storage/
        if storage_dir in py_file.parents or py_file.parent == storage_dir:
            continue
        # Allow sqlite3.connect() in adapter SDK (external DB helper)
        if py_file == adapter_sdk:
            continue

        for line_num, call_text in find_sqlite3_connect_calls(py_file):
            rel_path = py_file.relative_to(REPO_ROOT)
            violations.append(f"{rel_path}:{line_num}: {call_text}")

    if violations:
        msg = (
            "sqlite3.connect() found outside storage/. "
            "Use open_database() or open_embeddings_db() instead:\n" + "\n".join(violations)
        )
        pytest.fail(msg)
