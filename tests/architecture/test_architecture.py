"""Architecture pins for rebuilt siftd (powered by ``archpin``).

Each rule is ``rule_<name>(tree) -> Report``. ``test_<name>`` holds the real tree to it, and ``PLANTED[<name>]``
shows it fails on a skeleton siftd carrying one planted violation. ``test_every_rule_has_teeth`` fails a rule
without a planted violation, and any test here that is not one of these. A new violation fails in every lane;
a paid debt (an exemption nothing matches) waits for the owner's edit (``_review.hold``).
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path

import pytest
from _review import blocking, hold
from archpin import Allow, Door, Exempt, Matcher, Report, Tree, call_to, imports, layers, sites

ROOT = Path(__file__).resolve().parents[2]
TREE = Tree.load(ROOT / "src" / "siftd", repo=ROOT)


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


def rule_layers(tree: Tree) -> Report:
    """Every module belongs to one layer in an acyclic dependency DAG."""
    return layers(
        tree,
        rule="siftd package layers",
        groups={
            "core": [
                "siftd",
                "siftd.annotations",
                "siftd.config",
                "siftd.ids",
                "siftd.keys",
                "siftd.paths",
                "siftd.pricing",
                "siftd.progress",
            ],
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
    )


def test_layers() -> None:
    hold(rule_layers(TREE))


def rule_single_door_sqlite_connect(tree: Tree) -> Report:
    """SQLite connections open only through schema doors (never ad-hoc in queries/cli/serve)."""
    return sites(
        tree,
        call_to("connect"),
        rule="single-door sqlite3.connect",
        doors={
            "siftd.index.schema::open_index_ro[connect]": Door("read-only index connection door"),
            "siftd.index.schema::open_index_rw[connect]": Door("read-write index connection door"),
            "siftd.index.schema::open_staging_index[connect]": Door("staging index connection door"),
            "siftd.legacy.reader::open_legacy_ro[connect]": Door("read-only legacy SQLite connection door"),
            "siftd.capture.opencode::_connect[connect]": Door("a copy of OpenCode's database, without what was erased"),
        },
        fix="open connections via siftd.index.schema (or declare a read-only legacy door)",
    )


def test_single_door_sqlite_connect() -> None:
    hold(rule_single_door_sqlite_connect(TREE))


def rule_upper_layers_never_import_sqlite3(tree: Tree) -> Report:
    """CLI, serve, surface, peek, and capture never touch sqlite3 directly. The one that does leaves out of OpenCode's
    database what was erased, until harnesslog makes a journal of it."""
    return imports(
        tree,
        rule="no sqlite3 outside index/legacy",
        within=["siftd.cli.*", "siftd.serve.*", "siftd.surface.*", "siftd.peek.*", "siftd.capture.*"],
        forbid=["sqlite3"],
        allow=Allow(
            pin=1,
            entries={"siftd.capture.opencode -> sqlite3": Exempt("no other door writes a database that is no index")},
        ),
        fix="call siftd.index instead of importing sqlite3 directly",
    )


def test_upper_layers_never_import_sqlite3() -> None:
    hold(rule_upper_layers_never_import_sqlite3(TREE))


def rule_only_serve_auth_reads_the_caller(tree: Tree) -> Report:
    """Single authorization door: only siftd.serve.auth reads request.user or caller()."""
    return sites(
        tree,
        Matcher(_reads_request_user, descend=True),
        rule="only serve.auth reads caller identity",
        within=["siftd.serve.*"],
        exclude=["siftd.serve.auth"],
        allow=Allow(pin=0),
        fix="use owner_filter(), viewer(), actor_identity(), or require_write() from siftd.serve.auth",
    )


def test_only_serve_auth_reads_the_caller() -> None:
    hold(rule_only_serve_auth_reads_the_caller(TREE))


def rule_peek_has_zero_internal_decoder_imports(tree: Tree) -> Report:
    """peek uses only public harnesslog APIs (Follower, Cursor, discover, open_file, assemble)."""
    return imports(
        tree,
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
            "harnesslog.decoders.pi_roam",
            "harnesslog.decoders.vscode",
        ],
        fix="use harnesslog.Follower, Cursor, and harnesslog.decoders.HARNESSES instead of decoder internals",
    )


def test_peek_has_zero_internal_decoder_imports() -> None:
    hold(rule_peek_has_zero_internal_decoder_imports(TREE))


def rule_painted_print_block_single_door(tree: Tree) -> Report:
    """Every painted.print_block call goes through surface.render.print_rendered with explicit no_color."""
    return sites(
        tree,
        call_to("print_block"),
        rule="painted>=0.15.0 explicit no_color door",
        doors={"siftd.surface.render::print_rendered[print_block]": Door("explicit no_color rendering door")},
        fix="call siftd.surface.render.print_rendered() so no_color=not use_ansi is always explicit",
    )


def test_painted_print_block_single_door() -> None:
    hold(rule_painted_print_block_single_door(TREE))


def rule_dropped_legacy_deps_never_return(tree: Tree) -> Report:
    """Dropped legacy dependencies stay out of the rebuilt package."""
    return imports(
        tree,
        rule="no dropped legacy dependencies",
        within=["siftd", "siftd.*"],
        forbid=["asyncssh", "siftd.serve.html_routes", "siftd.api.dispatch"],
        fix="do not reintroduce dropped legacy modules or dependencies",
    )


def test_dropped_legacy_deps_never_return() -> None:
    hold(rule_dropped_legacy_deps_never_return(TREE))


_INDEX_ENTRIES = call_to("rebuild_index", "update_index", "search_index")


def _without_embedder(node: ast.AST, scope) -> str | None:
    """A call of rebuild_index, update_index or search_index with no ``embedder=`` keyword (or a rename that hides
    its calls)."""
    if isinstance(node, ast.Call) and any(k.arg == "embedder" for k in node.keywords):
        return None
    return _INDEX_ENTRIES(node, scope)


def rule_index_callers_pass_an_embedder(tree: Tree) -> Report:
    """Outside siftd.index, every rebuild_index(...), update_index(...) and search_index(...) passes embedder=:
    without one, a rebuild or ingest writes no vectors and a semantic or hybrid search has no query vector."""
    return sites(
        tree,
        Matcher(_without_embedder, descend=True),
        rule="index callers pass an embedder",
        exclude=["siftd.index.*"],
        allow=Allow(pin=0),
        fix="resolve the embedder siftd is configured with and pass it as embedder=",
    )


def test_index_callers_pass_an_embedder() -> None:
    hold(rule_index_callers_pass_an_embedder(TREE))


# --- Teeth -------------------------------------------------------------------------------------------------


def _rules() -> dict[str, Callable[[Tree], Report]]:
    """Every rule_<name> in this module, wherever it is defined."""
    return {name.removeprefix("rule_"): rule for name, rule in globals().items() if name.startswith("rule_")}


# The smallest siftd every rule passes: a module for each layer and selection pattern, and each declared door.
SKELETON = {
    "siftd/__init__.py": "",
    "siftd/ids.py": "",
    "siftd/keys.py": "",
    "siftd/paths.py": "",
    "siftd/config.py": "",
    "siftd/pricing.py": "",
    "siftd/progress.py": "",
    "siftd/annotations.py": "",
    "siftd/capture/__init__.py": "",
    "siftd/capture/opencode.py": "import sqlite3\n\n\ndef _connect(p):\n    return sqlite3.connect(p)\n",
    "siftd/legacy/__init__.py": "",
    "siftd/legacy/reader.py": "import sqlite3\n\n\ndef open_legacy_ro(p):\n    return sqlite3.connect(p)\n",
    "siftd/index/__init__.py": "",
    "siftd/index/schema.py": "import sqlite3\n"
    + "".join(
        f"\n\ndef {opener}(p):\n    return sqlite3.connect(p)\n"
        for opener in ("open_index_ro", "open_index_rw", "open_staging_index")
    ),
    "siftd/peek/__init__.py": "",
    "siftd/surface/__init__.py": "",
    "siftd/surface/render.py": "from painted import print_block\n\n\n"
    "def print_rendered(block):\n    print_block(block, no_color=True)\n",
    "siftd/serve/__init__.py": "",
    "siftd/serve/auth.py": "def caller(request):\n    return request.user\n",
    "siftd/cli/__init__.py": "",
}

# One violation per rule: the files planted over SKELETON, and the finding the rule must report.
PLANTED: dict[str, tuple[dict[str, str], str]] = {
    "layers": ({"siftd/ids.py": "import siftd.index\n"}, "siftd.ids -> siftd.index"),
    "single_door_sqlite_connect": (
        {"siftd/index/query.py": "import sqlite3\n\n\ndef peek(p):\n    return sqlite3.connect(p)\n"},
        "siftd.index.query::peek[connect]",
    ),
    "upper_layers_never_import_sqlite3": ({"siftd/peek/__init__.py": "import sqlite3\n"}, "siftd.peek -> sqlite3"),
    "only_serve_auth_reads_the_caller": (
        {"siftd/serve/routes.py": "def handler(request):\n    return request.user\n"},
        "siftd.serve.routes::handler[user-attr]",
    ),
    "peek_has_zero_internal_decoder_imports": (
        {"siftd/peek/__init__.py": "from harnesslog.decoders import claude_code\n"},
        "siftd.peek -> harnesslog.decoders.claude_code",
    ),
    "painted_print_block_single_door": (
        {"siftd/cli/__init__.py": "from painted import print_block\n\nprint_block('x')\n"},
        "siftd.cli::<module>[print_block]",
    ),
    "dropped_legacy_deps_never_return": ({"siftd/serve/app.py": "import asyncssh\n"}, "siftd.serve.app -> asyncssh"),
    "index_callers_pass_an_embedder": (
        {"siftd/cli/__init__.py": "from siftd.index import rebuild_index\n\nrebuild_index('index.db')\n"},
        "siftd.cli::<module>[rebuild_index]",
    ),
}


def _skeleton(root: Path, planted: dict[str, str] | None = None) -> Tree:
    for rel, text in {**SKELETON, **(planted or {})}.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return Tree.load(root / "siftd", repo=root)


def test_skeleton_passes_every_rule(tmp_path: Path) -> None:
    """A planted tree differs from a clean one by its violation alone, so a failing rule failed on that. (The
    skeleton has none of the real tree's debt: a rule's exemptions find nothing there, which is not a failure.)"""
    tree = _skeleton(tmp_path)
    for rule in _rules().values():
        report = rule(tree)
        assert not blocking(report), report.render()


@pytest.mark.parametrize("name", sorted(PLANTED))
def test_rule_has_teeth(name: str, tmp_path: Path) -> None:
    """Each rule fails on the skeleton with its one planted violation, in every lane, and names it."""
    files, key = PLANTED[name]
    report = _rules()[name](_skeleton(tmp_path, files))
    with pytest.raises(AssertionError):
        hold(report, review=False)
    assert key in {f.key for f in blocking(report)}, report.render()


def test_every_rule_has_teeth() -> None:
    """Every rule_<name> has test_<name> and a PLANTED violation; every test here is one of those or this."""
    rules = set(_rules())
    assert set(PLANTED) == rules, f"rules without a PLANTED violation: {sorted(rules - set(PLANTED))}"
    tests = {name for name in globals() if name.startswith("test_")}
    meta = {"test_skeleton_passes_every_rule", "test_rule_has_teeth", "test_every_rule_has_teeth"}
    assert tests == {f"test_{name}" for name in rules} | meta, (
        "write a new rule as rule_<name>(tree) -> Report, test_<name> on the real tree, and a PLANTED violation"
    )
