"""Test import dependency rules to enforce layered architecture.

Uses a declarative dependency manifest to keep architecture rules explicit
and in sync with the codebase.
"""

import ast
from graphlib import TopologicalSorter
from pathlib import Path

import pytest

from architecture.import_graph import dependency_graph, imported_modules
from architecture.support import REPO_ROOT, SRC, parsed_sources, source_files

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
    "output": ["domain", "serialization", "utilities", "content"],
    "doctor": ["domain", "storage", "adapters", "embeddings", "output", "utilities"],
    "mcp": ["api", "domain", "serialization", "utilities"],
    "serve": ["domain", "serialization", "api", "output", "utilities"],  # output: html_routes uses format_registry + html_fmt for fragment rendering
    "api": [
        "domain",
        "storage",
        "search",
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
    "cli": ["api", "output", "utilities", "serve", "mcp", "doctor"],
}

# Map top-level siftd modules to architecture groups.
# CLI modules are handled via prefix in group_for_module().
MODULE_GROUPS: dict[str, str] = {
    "mcp": "mcp",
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
    "fetch": "fetch",
    "content": "content",
    "output": "output",
    "serve": "serve",
    "builtin_queries": "content",
    "backfill": "ingestion",
    "config": "utilities",
    "config_document": "utilities",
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
}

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

    for module_path, targets in dependency_graph().items():
        source_group = group_for_module(module_path)
        if source_group is None:
            ungrouped_files.append(module_path)
            continue

        allowed_targets = set(ALLOWED_DEPS.get(source_group, [])) | {source_group}

        for imported_module in targets:
            target_group = group_for_module(imported_module)
            if target_group is None:
                ungrouped_imports.append(f"{module_path} imports {imported_module}")
                continue

            if target_group in allowed_targets:
                continue

            violations.append(
                f"{source_group} ({module_path}) cannot import {target_group} ({imported_module})"
            )

    if ungrouped_files or ungrouped_imports or violations:
        parts = []
        if ungrouped_files:
            parts.append("Ungrouped modules:\n" + "\n".join(sorted(ungrouped_files)))
        if ungrouped_imports:
            parts.append(
                "Ungrouped imports:\n" + "\n".join(sorted(ungrouped_imports))
            )
        if violations:
            parts.append("Import violations:\n" + "\n".join(sorted(violations)))
        pytest.fail("\n\n".join(parts))


def test_adapters_and_ingestion_do_not_import_httpx():
    violations = []
    for relative_path, tree, _ in parsed_sources():
        path = Path(relative_path)
        if path.parts[0] in {"adapters", "ingestion"}:
            package = ".".join(("siftd", *path.parent.parts))
            if any(imported_modules(tree, package=package, modules=set(), eager=False, root="httpx")):
                violations.append(relative_path)
    assert not violations, violations


def test_fetch_registry_adapters_share_exact_mirror_locations(tmp_path, monkeypatch):
    """Each fetch NAME has a built-in adapter reading exactly its lazy mirror directory."""
    from siftd.adapters.registry import load_builtin_adapters
    from siftd.fetch import REGISTRY
    from siftd.paths import data_dir

    adapters = {plugin.name: plugin.module for plugin in load_builtin_adapters()}
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    for name, provider in REGISTRY.items():
        assert provider.NAME == name
        adapter = adapters[name]
        module = adapter._module
        monkeypatch.setattr(module, "DEFAULT_LOCATIONS", list(module.DEFAULT_LOCATIONS))
        expected = [str(data_dir() / "mirror" / name)]
        assert adapter.default_locations() == expected
        assert adapter.DEFAULT_LOCATIONS == expected


def test_runtime_modules_and_allowed_layers_are_acyclic():
    """Check eager and function-local runtime imports together. CycleError reports the path."""
    for graph in (dependency_graph(), ALLOWED_DEPS):
        tuple(TopologicalSorter(graph).static_order())


def test_import_resolution_includes_relative_and_root_imports():
    tree = ast.parse(
        "from .. import storage as db\n"
        "from siftd import peek, __version__\n"
        "if TYPE_CHECKING:\n    import siftd.search\n"
        "else:\n    from . import query\n"
        "def local():\n    from ..peek import follow_session"
    )
    modules = {"siftd.storage", "siftd.peek", "siftd.cli.query"}
    expected = modules | {"siftd"}
    assert set(imported_modules(tree, package="siftd.cli", modules=modules, eager=True)) == expected
    lazy = ast.parse("async def local():\n    import siftd.search")
    assert set(imported_modules(lazy, package="siftd.cli", modules=modules, eager=False)) == {"siftd.search"}
    assert not set(imported_modules(lazy, package="siftd.cli", modules=modules, eager=True))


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
            "Use open_database() or open_embeddings_db() instead:\n"
            + "\n".join(violations)
        )
        pytest.fail(msg)
