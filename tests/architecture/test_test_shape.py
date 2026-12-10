"""Test-shape ratchets: the suite grows by kind, never by accretion. Every list here may only shrink.

A. ROSTER         the files under tests/ are exactly these.
B. PURE / SHELL   every siftd module is classified; every PURE module names its Hypothesis property
                  (PROPERTY_FOR) or owes one (NO_PROPERTY_YET).
C. STATEFUL       each durable subsystem has one RuleBasedStateMachine, and every machine is one of them.
D. PRIVATE_REACH  tests use siftd's public names; today's exceptions are pinned.
R. RELATIONS      each metamorphic relation of the index is one named property, or is wanted (RELATIONS_WANTED).

None of these counts tests or lines. Each holds an enumerable property against an exact list: growing a
list is a reviewed edit with a reason, and an entry that no longer matches anything fails until deleted.
"""

from __future__ import annotations

import ast
import textwrap
from pathlib import Path

import pytest
from _shape import ROOT, bindings, machines, private_reach, properties, read_tests, touched
from archpin import Allow, Exempt, Tree

TREE = Tree.load(ROOT / "src" / "siftd", repo=ROOT)
FILES = read_tests()
# `from siftd.index import fold_conversation` proves siftd.index.folds, the module that defines it.
REEXPORTS = {f"{e.module}.{e.name}": e.target for e in TREE.edges() if e.name and e.target.split(".")[0] == "siftd"}
# Every property in tests/ (`@given` function or collected stateful machine) -> the siftd modules it reaches.
PROOFS = {
    f"{rel}::{name}": touched(node, bindings(tree), TREE.modules, REEXPORTS)
    for rel, tree in FILES.items()
    for name, node in properties(tree).items()
}

# --- A. Roster ---------------------------------------------------------------------------------------------

ROSTER = frozenset(
    {
        "tests/architecture/_shape.py",
        "tests/architecture/test_architecture.py",
        "tests/architecture/test_serve_routes.py",
        "tests/architecture/test_test_shape.py",
        "tests/test_capture_stateful.py",
        "tests/test_capture_vault.py",
        "tests/test_contracts.py",
        "tests/test_index_concurrency.py",
        "tests/test_index_erasure.py",
        "tests/test_index_folds.py",
        "tests/test_index_lanes.py",
        "tests/test_index_oracle.py",
        "tests/test_index_properties.py",
        "tests/test_index_wire.py",
        "tests/test_legacy.py",
        "tests/test_peek.py",
        "tests/test_serve.py",
        "tests/test_surface.py",
        "tests/verify/__init__.py",
        "tests/verify/helpers.py",
        "tests/verify/test_gate1_differential.py",
        "tests/verify/test_gate2_serve_e2e.py",
        "tests/verify/test_gate3_sln_positioning.py",
        "tests/verify/test_gate4_mutations.py",
    }
)


def test_roster() -> None:
    """A. The .py files under tests/ are exactly ROSTER."""
    on_disk = set(FILES)
    assert on_disk == ROSTER, (
        f"not in ROSTER: {sorted(on_disk - ROSTER)}; in ROSTER but gone: {sorted(ROSTER - on_disk)}. "
        "Put the test in an existing file of the right kind (property, stateful model, wire, edge, gate); "
        "a genuinely new file is added to ROSTER in a reviewed change, and a deleted file leaves it."
    )


# --- B. Classification and properties ----------------------------------------------------------------------

# Deterministic logic: owes a Hypothesis property.
PURE = frozenset({"siftd.annotations", "siftd.ids", "siftd.index._rules", "siftd.index.folds", "siftd.pricing"})
# I/O, wiring, rendering: covered by the stateful models, wire tests, and verify gates instead.
SHELL = frozenset(
    {
        "siftd",
        "siftd.capture",
        "siftd.capture.vault",
        "siftd.cli",
        "siftd.config",
        "siftd.index",
        "siftd.index._atlas",
        "siftd.index._db",
        "siftd.index._query_detail",
        "siftd.index._query_stats",
        "siftd.index.builder",
        "siftd.index.query",
        "siftd.index.schema",
        "siftd.legacy",
        "siftd.legacy.reader",
        "siftd.paths",
        "siftd.peek",
        "siftd.serve",
        "siftd.serve.app",
        "siftd.serve.auth",
        "siftd.serve.routes",
        "siftd.serve.ui_static",
        "siftd.surface",
        "siftd.surface.mcp_server",
        "siftd.surface.ops",
        "siftd.surface.render",
    }
)

PROPERTY_FOR: dict[str, tuple[str, ...]] = {
    "siftd.annotations": ("tests/test_contracts.py::test_annotation_fold_is_commutative_and_idempotent",),
    "siftd.ids": ("tests/test_contracts.py::test_session_id_is_deterministic_url_safe_and_slash_free",),
}

# PURE modules that owe a property: the next job's to-do list. Each why names the property wanted.
NO_PROPERTY_YET = Allow(
    pin=3,
    entries={
        "siftd.index._rules": Exempt(
            "wanted: format_utc_z and parse_model_name are idempotent on their own output; cut_line never "
            "exceeds max_chars"
        ),
        "siftd.index.folds": Exempt(
            "wanted: fold_conversation is deterministic, and every event id it mints is safe and distinct"
        ),
        "siftd.pricing": Exempt(
            "wanted: compute_cost's components sum to total, total + cache_dividend prices all input at the "
            "uncached rate, and an unpriced model stays None, never $0"
        ),
    },
)


def test_every_module_is_classified() -> None:
    """B. Every siftd module is PURE or SHELL, exactly one."""
    assert not PURE & SHELL, f"both PURE and SHELL: {sorted(PURE & SHELL)}"
    assert not TREE.modules - PURE - SHELL, (
        f"unclassified: {sorted(TREE.modules - PURE - SHELL)}. Add it to PURE (deterministic logic: it owes a "
        "Hypothesis property) or SHELL (I/O, wiring, rendering: covered by a stateful model, wire test, or gate)."
    )
    assert not (PURE | SHELL) - TREE.modules, f"classified but gone: {sorted((PURE | SHELL) - TREE.modules)}"


def test_property_for_names_real_properties() -> None:
    """B. Each PROPERTY_FOR test exists, is a property (`@given`, or a machine's TestCase), and reaches its module."""
    problems = []
    for module, tests in PROPERTY_FOR.items():
        for test in tests:
            if test not in PROOFS:
                problems.append(f"{module}: {test} is not a module-level @given test or a machine's TestCase")
            elif module not in PROOFS[test]:
                problems.append(f"{module}: {test} never refers to a name imported from {module}")
    assert not problems, "\n".join(problems)


def test_every_pure_module_has_a_property_or_owes_one() -> None:
    """B. A PURE module is in PROPERTY_FOR or NO_PROPERTY_YET, never both, and the ledger's pin is exact.

    A debt is paid only by naming a property in PROPERTY_FOR. A property that merely touches the module
    (a folds property that builds a PricingTable) pays nothing: incidental reach must not push anyone to
    name a test that is not about the module.
    """
    owed, named = set(NO_PROPERTY_YET.entries), set(PROPERTY_FOR)
    assert not owed & named, f"in both PROPERTY_FOR and NO_PROPERTY_YET: {sorted(owed & named)}"
    missing = {m: sorted(t for t, reached in PROOFS.items() if m in reached) for m in sorted(PURE - owed - named)}
    assert not missing, f"PURE modules in neither list (module: properties that reach it): {missing}"
    assert not (owed | named) - PURE, f"not PURE: {sorted((owed | named) - PURE)}"
    unproven = {m: 1 for m in PURE - named}
    NO_PROPERTY_YET.check(
        unproven,
        rule="pure modules without a property",
        fix="write a Hypothesis property for it in the test file of its kind and name it in PROPERTY_FOR",
    ).check()


# --- C. Stateful models ------------------------------------------------------------------------------------

STATEFUL = {
    "capture": "tests/test_capture_stateful.py::CaptureEraseHeadlessMachine",
    "index": "tests/test_index_oracle.py::NukeIndexMachine",
}


def test_each_durable_subsystem_has_one_stateful_model() -> None:
    """C. Each STATEFUL entry is a collected RuleBasedStateMachine, and every machine in tests/ is one of them."""
    found = {f"{rel}::{name}" for rel, tree in FILES.items() for name in machines(tree)}
    collected = {
        f"{rel}::{node.name}"
        for rel, tree in FILES.items()
        for node in properties(tree).values()
        if isinstance(node, ast.ClassDef)
    }
    declared = set(STATEFUL.values())
    assert declared <= found, f"not a module-level RuleBasedStateMachine subclass: {sorted(declared - found)}"
    assert found <= declared, (
        f"machines no subsystem owns: {sorted(found - declared)}. Add rules to the subsystem's one model, or "
        "add a new durable subsystem to STATEFUL in a reviewed change."
    )
    assert found <= collected, f"never run (no `TestX = Machine.TestCase`): {sorted(found - collected)}"


# --- D. No private reach -----------------------------------------------------------------------------------

PRIVATE_REACH = Allow(
    pin=6,
    entries={
        "tests/test_index_concurrency.py -> siftd.index._db.open_index_ro": Exempt(
            "simulates SQLITE_BUSY at the read-only open the query layer calls; no public seam injects a busy index"
        ),
        "tests/test_index_folds.py -> siftd.index._rules": Exempt(
            "example tests of shell tags, openings, model names and date bounds call the index's private rules"
        ),
        "tests/verify/test_gate4_mutations.py -> siftd.capture.vault._resolve_source_name": Exempt(
            "mutation gate M1 plants its mutant at this private seam"
        ),
        "tests/verify/test_gate4_mutations.py -> siftd.index.builder._load_vault_sessions": Exempt(
            "mutation gate M6 wraps the real loader and drops its erased refs", count=2
        ),
        "tests/verify/test_gate4_mutations.py -> siftd.surface.render._md_narrative_block": Exempt(
            "mutation gate M8 re-injects defect #3 at this private seam"
        ),
    },
)


def _reach(files: dict[str, ast.Module]) -> tuple[dict[str, int], dict[str, str]]:
    found: dict[str, int] = {}
    where: dict[str, str] = {}
    for rel, tree in files.items():
        for target, line in private_reach(tree, TREE.modules):
            key = f"{rel} -> {target}"
            found[key] = found.get(key, 0) + 1
            where.setdefault(key, f"{rel}:{line}")
    return found, where


def _check_reach(files: dict[str, ast.Module]) -> None:
    found, where = _reach(files)
    PRIVATE_REACH.check(
        found,
        rule="tests use siftd's public names",
        fix="test through the module's public API (or its package re-export), not a private module or name",
        where=where,
    ).check()


def test_tests_reach_siftd_through_public_names() -> None:
    """D. No test imports or patches a private siftd module or name beyond the pinned PRIVATE_REACH."""
    _check_reach(FILES)


def test_private_reach_detector_has_teeth(tmp_path: Path) -> None:
    """D. The detector sees every form of reach, and ignores public names and dunders."""
    probe = tmp_path / "test_probe.py"
    probe.write_text(
        textwrap.dedent(
            """
            import siftd.index._db
            from siftd.index._rules import cut_line
            from siftd.index import _atlas, builder as b
            b._load_vault_sessions
            monkeypatch.setattr(b, "_swap", None)
            getattr(b, "_tag")
            setattr(b, "_x", 1)
            monkeypatch.setattr("siftd.index._db.open_index_ro", None)
            b.__name__, b.rebuild_index, getattr(b, "rebuild_index"), patch("siftd.index.query.list_tags")
            """
        )
    )
    tree = ast.parse(probe.read_text())
    assert sorted(target for target, _ in private_reach(tree, TREE.modules)) == [
        "siftd.index._atlas",  # 2. private name
        "siftd.index._db",  # 1. private module, imported
        "siftd.index._db.open_index_ro",  # 5. dotted string target
        "siftd.index._rules",  # 1. private module, imported from
        "siftd.index.builder._load_vault_sessions",  # 3. attribute on a module alias
        "siftd.index.builder._swap",  # 4. monkeypatch.setattr
        "siftd.index.builder._tag",  # 4. getattr
        "siftd.index.builder._x",  # 4. setattr
    ]
    with pytest.raises(AssertionError, match="NEW"):
        _check_reach({**FILES, "tests/test_probe.py": tree})


# --- R. Index relations ------------------------------------------------------------------------------------

# Metamorphic relations of the disposable index: how the results of two related builds must relate, whatever the
# right answer is. Each is one module-level `@given` function in RELATIONS_FILE, named test_<relation>.
RELATIONS_FILE = "tests/test_index_properties.py"
RELATIONS = {
    "order_independence": f"{RELATIONS_FILE}::test_order_independence",
    "date_partition": f"{RELATIONS_FILE}::test_date_partition",
    "filter_partition": f"{RELATIONS_FILE}::test_filter_partition",
    "owner_scoping": f"{RELATIONS_FILE}::test_owner_scoping",
    "search_consistency": f"{RELATIONS_FILE}::test_search_consistency",
    "erasure": f"{RELATIONS_FILE}::test_erasure",
    "duplicate_idempotence": f"{RELATIONS_FILE}::test_duplicate_idempotence",
    "rebuild_is_idempotent": f"{RELATIONS_FILE}::test_rebuild_is_idempotent",
}

# Relations no property can hold yet: the next job's to-do list. Each why states the relation and what it waits on.
RELATIONS_WANTED = Allow(
    pin=2,
    entries={
        "line_erasure_covers_copies": Exempt(
            "erasing a line on one device hides its text from the index even when another device holds a copy of "
            "the session; today the unerased copy wins and the text stays searchable (confirmed by probe)"
        ),
        "incremental_equals_full": Exempt(
            "ingesting A then B gives the same index as rebuilding A and B together; wanted once rebuild reuses "
            "unchanged sessions via cache_key"
        ),
    },
)


def _givens(tree: ast.Module) -> set[str]:
    """The module-level `@given` functions of RELATIONS_FILE's syntax tree, as test ids."""
    return {f"{RELATIONS_FILE}::{name}" for name, node in properties(tree).items() if isinstance(node, ast.FunctionDef)}


def _relation_problems(tree: ast.Module) -> list[str]:
    """What breaks R when RELATIONS_FILE parses to ``tree``."""
    givens = _givens(tree)
    problems = [
        f"{r}: both in RELATIONS and RELATIONS_WANTED" for r in sorted(set(RELATIONS) & set(RELATIONS_WANTED.entries))
    ]
    problems += [
        f"{relation}: {test} is not {RELATIONS_FILE}::test_{relation}, a module-level @given function"
        for relation, test in sorted(RELATIONS.items())
        if test != f"{RELATIONS_FILE}::test_{relation}" or test not in givens
    ]
    problems += [
        f"{test}: names no relation. Fold the check into the property of the relation it holds, or name a new "
        "relation in RELATIONS in a reviewed change."
        for test in sorted(givens - set(RELATIONS.values()))
    ]
    return problems


def test_index_relations_are_named_properties() -> None:
    """R. Each relation in RELATIONS is its module-level `@given` test, every `@given` test in RELATIONS_FILE holds
    a relation in RELATIONS, a relation is named or wanted (never both), and the wanted ledger's pin is exact."""
    problems = _relation_problems(FILES[RELATIONS_FILE])
    assert not problems, "\n".join(problems)
    givens = _givens(FILES[RELATIONS_FILE])
    unwritten = {r: 1 for r in RELATIONS_WANTED.entries if f"{RELATIONS_FILE}::test_{r}" not in givens}
    RELATIONS_WANTED.check(
        unwritten,
        rule="index relations without a property",
        fix=f"write test_<relation> in {RELATIONS_FILE}, name it in RELATIONS, and delete its RELATIONS_WANTED entry",
    ).check()


def test_relation_check_has_teeth() -> None:
    """R. The check names a relation whose test is not a `@given` function and a property that holds no relation."""
    probe = ast.parse(
        textwrap.dedent(
            """
            @given(corpus=corpora())
            def test_order_independence(corpus): ...

            def test_date_partition(): ...

            @given(corpus=corpora())
            def test_some_unnamed_relation(corpus): ...
            """
        )
    )
    problems = "\n".join(_relation_problems(probe))
    assert "date_partition: " in problems
    assert f"{RELATIONS_FILE}::test_some_unnamed_relation: names no relation" in problems
    assert "order_independence: " not in problems
