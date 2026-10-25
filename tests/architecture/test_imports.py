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


def module_name_from_path(file_path: Path, src_dir: Path) -> str:
    """Return full module path (siftd.*) for a source file."""
    rel = file_path.relative_to(src_dir)
    parts = rel.with_suffix("").parts
    return "siftd." + ".".join(parts)


def _package_for_module(module_path: str) -> list[str]:
    """Return the package parts containing ``module_path``."""
    return module_path.split(".")[:-1]


def _relative_module(module_path: str, level: int, module: str | None) -> str | None:
    """Resolve an ImportFrom relative to its containing package."""
    package = _package_for_module(module_path)
    ascend = level - 1
    if ascend >= len(package):
        return None
    base = package[: len(package) - ascend]
    if module:
        base.extend(module.split("."))
    return ".".join(base)


def _is_siftd_module(module_path: str) -> bool:
    """Whether a qualified siftd name denotes a module, not a root export."""
    if module_path == "siftd":
        return True
    if not module_path.startswith("siftd."):
        return False
    path = SRC.joinpath(*module_path.split(".")[1:])
    return path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()


def imports_from_source(source: str, module_path: str) -> list[str]:
    """Collect imported module paths, including externals and relative imports.

    ``from siftd import x`` is treated as ``siftd.x``. For an ordinary
    ``from package import name``, both the package and possible submodule are
    retained: that catches package-level imports and imported sibling modules
    without requiring runtime imports of the package under analysis.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    def is_type_checking_test(node: ast.AST) -> bool:
        if isinstance(node, ast.Name) and node.id == "TYPE_CHECKING":
            return True
        return isinstance(node, ast.Attribute) and node.attr == "TYPE_CHECKING"

    class ImportCollector(ast.NodeVisitor):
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
            if not self._type_checking_depth:
                self.imports.extend(alias.name for alias in node.names)

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            if self._type_checking_depth:
                return
            base = (
                _relative_module(module_path, node.level, node.module)
                if node.level
                else node.module
            )
            if base is None:
                return
            if (base == "siftd" and node.module is None) or (
                not node.level and node.module == "siftd"
            ):
                if not node.names:
                    self.imports.append(base)
                else:
                    for alias in node.names:
                        candidate = f"{base}.{alias.name}"
                        # Root exports such as ``get_stats`` are not modules.
                        # Treating them as guessed submodules creates an
                        # ungrouped import and a false boundary violation.
                        self.imports.append(
                            candidate if alias.name != "*" and _is_siftd_module(candidate) else base
                        )
                return
            self.imports.append(base)
            self.imports.extend(
                f"{base}.{alias.name}" for alias in node.names if alias.name != "*"
            )

    collector = ImportCollector()
    collector.visit(tree)
    return collector.imports


def get_siftd_imports(file_path: Path) -> list[str]:
    """Extract resolved siftd.* imports from a Python file."""
    module_path = module_name_from_path(file_path, SRC)
    return [
        imported
        for imported in imports_from_source(file_path.read_text(), module_path)
        if imported == "siftd" or imported.startswith("siftd.")
    ]


def fetch_import_violations(source: str, module_path: str) -> list[str]:
    """Find fetch imports outside its package, domain and utility layers."""
    violations = []
    allowed = {"domain", "utilities", "fetch"}
    for imported in imports_from_source(source, module_path):
        if imported != "siftd" and not imported.startswith("siftd."):
            continue
        target = group_for_module(imported)
        if target not in allowed:
            violations.append(imported)
    return violations


def network_import_violations(source: str, module_path: str) -> list[str]:
    """Find acquisition, httpx or transport-module imports in ingest layers."""
    forbidden = []
    for imported in imports_from_source(source, module_path):
        parts = imported.split(".")
        if (
            imported == "siftd.fetch"
            or imported.startswith("siftd.fetch.")
            or parts[0] == "httpx"
            or "transport" in parts
        ):
            forbidden.append(imported)
    return forbidden


def fetch_registry_violations(fetch_registry, adapters, mirror_root: Path) -> list[str]:
    """Check fetch names resolve to adapters with the exact lazy mirror location."""
    adapters_by_name = {getattr(adapter, "NAME", None): adapter for adapter in adapters}
    violations = []
    for registry_name, fetch_module in fetch_registry.items():
        name = getattr(fetch_module, "NAME", None)
        if not isinstance(name, str) or not name:
            violations.append(f"{registry_name}: fetch module has no NAME")
            continue
        if registry_name != name:
            violations.append(f"{registry_name}: registry key differs from NAME {name}")
        adapter = adapters_by_name.get(name)
        if adapter is None:
            violations.append(f"{name}: no adapter")
            continue
        resolver = getattr(adapter, "default_locations", None)
        if not callable(resolver):
            violations.append(f"{name}: no lazy default_locations resolver")
            continue
        try:
            resolved = resolver()
        except Exception as exc:
            violations.append(f"{name}: default_locations failed: {exc}")
            continue
        expected = [str(mirror_root / name)]
        actual = getattr(adapter, "DEFAULT_LOCATIONS", None)
        if resolved != expected or actual != expected:
            violations.append(f"{name}: DEFAULT_LOCATIONS {actual!r} != {expected!r}")
    return violations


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
        module_path = module_name_from_path(path, SRC)
        group = group_for_module(module_path)
        source = path.read_text()
        if group == "fetch":
            violations.extend(
                f"{rel} imports forbidden {imported}"
                for imported in fetch_import_violations(source, module_path)
            )
        if group in {"adapters", "ingestion"}:
            violations.extend(
                f"{rel} imports acquisition/network {imported}"
                for imported in network_import_violations(source, module_path)
            )
    assert not violations, "\\n".join(violations)


def test_fetch_boundary_checker_rejects_root_and_relative_imports():
    """Mutation witnesses: root-package and relative imports cannot reach storage."""
    assert fetch_import_violations("from siftd import storage", "siftd.fetch.synthetic")
    assert fetch_import_violations("from ..storage import sqlite", "siftd.fetch.synthetic")


def test_fetch_boundary_checker_allows_root_relative_imports():
    """Allowed root-relative imports resolve like their absolute equivalents."""
    assert not fetch_import_violations("from .. import domain", "siftd.fetch.synthetic")
    assert not fetch_import_violations("from ..domain import Conversation", "siftd.fetch.synthetic")
    assert not fetch_import_violations("from . import mirror", "siftd.fetch.synthetic")


def test_root_relative_package_exports_are_not_guessed_as_submodules():
    """A root re-export is grouped as the root package, not a fictitious module."""
    imports = imports_from_source("from .. import get_stats", "siftd.api.synthetic")
    assert imports == ["siftd"]
    assert group_for_module(imports[0]) == "api"


def test_network_boundary_checker_rejects_external_and_transport_imports():
    """Mutation witnesses: external HTTP clients and relative transports are caught."""
    assert network_import_violations("import httpx", "siftd.adapters.synthetic")
    assert network_import_violations("from ..fetch import transport", "siftd.ingestion.synthetic")


def test_fetch_registry_adapters_share_exact_mirror_locations(tmp_path, monkeypatch):
    """Each fetch NAME has a built-in adapter reading exactly its mirror directory."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    from siftd.adapters.registry import load_builtin_adapters
    from siftd.fetch import REGISTRY
    from siftd.paths import data_dir

    adapters = [plugin.module for plugin in load_builtin_adapters()]
    for adapter in adapters:
        module = getattr(adapter, "_module", adapter)
        if getattr(module, "NAME", None) in REGISTRY:
            monkeypatch.setattr(module, "DEFAULT_LOCATIONS", list(module.DEFAULT_LOCATIONS))
    mirror_root = data_dir() / "mirror"
    assert not fetch_registry_violations(REGISTRY, adapters, mirror_root)


def test_fetch_registry_checker_rejects_a_non_exact_mirror_location():
    """Mutation witness: a matching suffix is not an adapter mirror root."""
    from types import SimpleNamespace

    mirror_root = Path("/tmp/mirror")
    adapter = SimpleNamespace(
        NAME="chatgpt_web",
        DEFAULT_LOCATIONS=[str(mirror_root / "nested" / "chatgpt_web")],
        default_locations=lambda: [str(mirror_root / "nested" / "chatgpt_web")],
    )
    fetch_module = SimpleNamespace(NAME="chatgpt_web")
    assert fetch_registry_violations(
        {"chatgpt_web": fetch_module}, [adapter], mirror_root
    )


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
