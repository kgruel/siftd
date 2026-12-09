"""Architecture ratchets for rebuilt siftd (powered by ``ratchets``)."""

from __future__ import annotations

import ast
from pathlib import Path

from ratchets import Allow, Door, Matcher, Tree, call_to, imports, layers, sites

ROOT = Path(__file__).resolve().parents[2]
TREE = Tree.load(ROOT / "src" / "siftd", repo=ROOT)

# Shrink-only ceilings (target: 5-6k code lines total across src/siftd).
MAX_FILE_CODE_LINES = 650
MAX_TOTAL_CODE_LINES = 6500


def _reads_request_user(node: ast.AST, _scope) -> str | None:
    """Flag direct reads of Litestar's request.user or auth.caller outside serve/auth.py."""
    if isinstance(node, ast.Attribute) and node.attr == "user":
        return "user-attr"
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value == "user":
        return "user-subscript"
    if isinstance(node, ast.Call):
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name == "caller":
            return "caller-call"
        first = (
            node.args[1]
            if name == "getattr" and len(node.args) > 1
            else (node.args[0] if name == "get" and node.args else None)
        )
        if isinstance(first, ast.Constant) and first.value == "user":
            return "user-lookup"
    return None


def test_layers() -> None:
    """Every module belongs to one layer in an acyclic dependency DAG."""
    layers(
        TREE,
        rule="siftd package layers",
        groups={
            "core": ["siftd", "siftd.ids", "siftd.paths", "siftd.config", "siftd.pricing", "siftd.annotations"],
            "capture": ["siftd.capture.*"],
            "legacy": ["siftd.legacy.*"],
            "index": ["siftd.index.*"],
            "peek": ["siftd.peek.*"],
            "surface": ["siftd.surface.*"],
            "serve": ["siftd.serve.*"],
            "cli": ["siftd.cli.*"],
        },
        may_import={
            "core": [],
            "capture": ["core"],
            "legacy": ["core"],
            "index": ["core", "capture", "legacy"],
            "peek": ["core"],
            "surface": ["core", "capture", "legacy", "index", "peek"],
            "serve": ["core", "index", "surface"],
            "cli": ["core", "capture", "index", "peek", "surface", "serve"],
        },
    ).check()


def test_single_door_sqlite_connect() -> None:
    """SQLite connections open only through schema doors (never ad-hoc in queries/cli/serve)."""
    sites(
        TREE,
        call_to("connect"),
        rule="single-door sqlite3.connect",
        doors={
            "siftd.index.schema::open_index_ro[connect]": Door(),
            "siftd.index.schema::open_index_rw[connect]": Door(),
            "siftd.index.schema::open_staging_index[connect]": Door(),
            "siftd.legacy.reader::open_legacy_ro[connect]": Door(),
        },
        fix="open connections via siftd.index.schema (or declare a read-only legacy door)",
    ).check()


def test_upper_layers_never_import_sqlite3() -> None:
    """CLI, serve, surface, peek, and capture never touch sqlite3 directly."""
    imports(
        TREE,
        rule="no sqlite3 outside index/legacy",
        within=["siftd.cli.*", "siftd.serve.*", "siftd.surface.*", "siftd.peek.*", "siftd.capture.*"],
        forbid=["sqlite3"],
        fix="call siftd.index instead of importing sqlite3 directly",
    ).check()


def test_only_serve_auth_reads_the_caller() -> None:
    """Single authorization door: only siftd.serve.auth reads request.user or caller()."""
    sites(
        TREE,
        Matcher(_reads_request_user, descend=True),
        rule="only serve.auth reads caller identity",
        within=["siftd.serve.*"],
        exclude=["siftd.serve.auth"],
        allow=Allow(pin=0),
        fix="use owner_filter(), viewer(), actor_identity(), or require_write() from siftd.serve.auth",
    ).check()


def test_peek_has_zero_internal_decoder_imports() -> None:
    """peek uses only public harnesslog APIs (Follower, Cursor, discover, open_file, assemble)."""
    imports(
        TREE,
        rule="peek uses public harnesslog API only",
        within=["siftd.peek.*"],
        forbid=[
            "harnesslog._lift",
            "harnesslog.decoders.aider",
            "harnesslog.decoders.antigravity_cli",
            "harnesslog.decoders.claude_code",
            "harnesslog.decoders.codex_cli",
            "harnesslog.decoders.copilot_cli",
            "harnesslog.decoders.opencode",
            "harnesslog.decoders.pi_agent",
            "harnesslog.decoders.vscode",
        ],
        fix="use harnesslog.Follower, Cursor, and harnesslog.decoders.HARNESSES instead of decoder internals",
    ).check()


def test_painted_print_block_single_door() -> None:
    """Every painted.print_block call goes through surface.render.print_rendered with explicit no_color."""
    sites(
        TREE,
        call_to("print_block"),
        rule="painted>=0.15.0 explicit no_color door",
        doors={"siftd.surface.render::print_rendered[print_block]": Door()},
        fix="call siftd.surface.render.print_rendered() so no_color=not use_ansi is always explicit",
    ).check()


def test_dropped_legacy_deps_never_return() -> None:
    """Dropped legacy dependencies stay out of the rebuilt package."""
    imports(
        TREE,
        rule="no dropped legacy dependencies",
        within=["siftd", "siftd.*"],
        forbid=["asyncssh", "siftd.serve.html_routes", "siftd.api.dispatch"],
        fix="do not reintroduce dropped legacy modules or dependencies",
    ).check()


def test_code_size_ceilings() -> None:
    """Hold per-file and total source code-line ceilings."""
    per_file = TREE.lines(code=True)
    oversized = {path: n for path, n in sorted(per_file.items()) if n > MAX_FILE_CODE_LINES}
    assert not oversized, f"files exceeding {MAX_FILE_CODE_LINES} code lines: {oversized}"
    total = sum(per_file.values())
    assert total <= MAX_TOTAL_CODE_LINES, f"total src/siftd code lines {total} exceeds ceiling {MAX_TOTAL_CODE_LINES}"
