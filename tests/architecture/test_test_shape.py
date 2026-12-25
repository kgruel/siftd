"""Test-shape ratchets: the suite grows by kind, never by accretion. Every list here may only shrink.

A. ROSTER          the files under tests/ are exactly these.
B. PURE / SHELL    every siftd module is classified; every PURE module names its Hypothesis property
                   (PROPERTY_FOR) or owes one (NO_PROPERTY_YET).
C. STATEFUL        each durable subsystem has one RuleBasedStateMachine, and every machine is one of them.
D. PRIVATE_REACH   tests use siftd's public names; today's exceptions are pinned.
R. RELATIONS       each metamorphic relation of the index is one named property, or is wanted (RELATIONS_WANTED).
E. KNOWN_FAILURES  each found defect is a strict xfail, pinned with its reason; SKIPS pins every skip the same way.

None of these counts tests or lines. Each holds an enumerable property against an exact list: growing a
list is a reviewed edit with a reason, and an entry that no longer matches anything is pending until deleted.
Two lanes (``_review.py``): what a worker can fix fails in every lane; what only the owner's edit here settles
(a paid debt, a new module, a new known failure) is a warning by default and fails in the review lane.
"""

from __future__ import annotations

import ast
import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest
from _review import GROWTH, PAID, PREFIX, hold, pending, pending_items
from _shape import ROOT, Mark, bindings, known_failures, machines, private_reach, properties, read_tests, touched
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
        "tests/architecture/_review.py",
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
PURE = frozenset(
    {
        "siftd.annotations",
        "siftd.capture.wire",
        "siftd.ids",
        "siftd.index._rules",
        "siftd.index.changes",
        "siftd.index.folds",
        "siftd.index.ledger",
        "siftd.index.lineage",
        "siftd.index.stamp",
        "siftd.index.tags",
        "siftd.index.workspaces",
        "siftd.keys",
        "siftd.pricing",
        "siftd.serve.origin",
        "siftd.surface.current",
        "siftd.surface.outline",
        "siftd.surface.room",
        "siftd.surface.when",
    }
)
# I/O, wiring, rendering: covered by the stateful models, wire tests, and verify gates instead.
SHELL = frozenset(
    {
        "siftd",
        "siftd.capture",
        "siftd.capture.exchange",
        "siftd.capture.journal",
        "siftd.capture.vault",
        "siftd.cli",
        "siftd.cli.auth",
        "siftd.cli.config",
        "siftd.cli.db",
        "siftd.cli.install",
        "siftd.cli.tag",
        "siftd.config",
        "siftd.index",
        "siftd.index._atlas",
        "siftd.index._db",
        "siftd.index._files",
        "siftd.index._query_detail",
        "siftd.index._query_stats",
        "siftd.index.columns",
        "siftd.index.embedder",
        "siftd.index.fingerprints",
        "siftd.index.query",
        "siftd.index.reading",
        "siftd.index.rebuild",
        "siftd.index.schema",
        "siftd.index.single",
        "siftd.index.tagmut",
        "siftd.index.update",
        "siftd.legacy",
        "siftd.legacy.reader",
        "siftd.legacy.rows",
        "siftd.legacy.snapshot",
        "siftd.paths",
        "siftd.peek",
        "siftd.peek.board",
        "siftd.serve",
        "siftd.serve.app",
        "siftd.serve.auth",
        "siftd.serve.erase_routes",
        "siftd.serve.refresh",
        "siftd.serve.routes",
        "siftd.serve.sync_routes",
        "siftd.serve.ui_static",
        "siftd.surface",
        "siftd.surface.backup",
        "siftd.surface.credentials",
        "siftd.surface.doctor",
        "siftd.surface.erase",
        "siftd.surface.importing",
        "siftd.surface.install",
        "siftd.surface.journal",
        "siftd.surface.live",
        "siftd.surface.mcp_server",
        "siftd.surface.ops",
        "siftd.surface.remote",
        "siftd.surface.render",
        "siftd.surface.skill",
        "siftd.surface.sync",
        "siftd.surface.sync_desk",
    }
)

PROPERTY_FOR: dict[str, tuple[str, ...]] = {
    "siftd.annotations": ("tests/test_contracts.py::test_annotation_fold_is_commutative_and_idempotent",),
    "siftd.capture.wire": (
        "tests/test_capture_stateful.py::test_an_exchange_crosses_the_wire_as_it_was",
        "tests/test_capture_stateful.py::test_what_is_no_exchange_is_refused_as_one",
    ),
    "siftd.ids": ("tests/test_contracts.py::test_session_id_is_deterministic_url_safe_and_slash_free",),
    "siftd.index._rules": (
        "tests/test_index_folds.py::test_utc_formatting_round_trips_and_is_idempotent",
        "tests/test_index_folds.py::test_cut_line_fits_and_keeps_a_prefix",
    ),
    "siftd.index.changes": (
        "tests/test_index_folds.py::test_diff_source_fingerprints_partitions_keys",
        "tests/test_index_folds.py::test_filter_aliases_laws",
        "tests/test_index_folds.py::test_erasure_predicates_match_byte_and_line_coverage",
        "tests/test_index_folds.py::test_session_rank_is_a_strict_preorder_where_vault_beats_legacy",
        "tests/test_index_folds.py::test_source_key_and_entry_codecs_round_trip",
    ),
    "siftd.index.folds": (
        "tests/test_index_folds.py::test_fold_is_deterministic_and_blind_to_dict_order",
        "tests/test_index_folds.py::test_fold_emits_one_safe_distinct_event_per_node_in_document_order",
    ),
    "siftd.index.ledger": (
        "tests/test_index_folds.py::test_a_log_s_ledger_says_how_many_since_when_and_where",
        "tests/test_index_folds.py::test_a_reason_is_told_whole_and_only_when_it_is_a_name",
        "tests/test_index_folds.py::test_no_ledger_tells_what_a_record_says",
    ),
    "siftd.index.lineage": (
        "tests/test_index_folds.py::test_lineage_lookup_and_resolution_are_order_independent_and_reject_self_links",
    ),
    "siftd.index.stamp": (
        "tests/test_index_folds.py::test_build_stamp_is_order_independent_and_sensitive",
        "tests/test_index_folds.py::test_legacy_watermark_digest_is_order_independent_and_sensitive",
        "tests/test_index_folds.py::test_pricing_digest_is_order_independent_and_sensitive",
        "tests/test_index_folds.py::test_source_fingerprint_is_order_independent_and_sensitive",
    ),
    "siftd.index.tags": (
        "tests/test_index_folds.py::test_compute_desired_tags_satisfies_lww_and_derived_suppression",
        "tests/test_index_folds.py::test_diff_session_tags_reconciles_minimally_and_is_idempotent",
        "tests/test_index_folds.py::test_plan_entity_tag_mutation_tracks_sequential_state",
    ),
    "siftd.index.workspaces": (
        "tests/test_index_folds.py::test_aggregate_workspace_is_order_independent_for_unique_sessions",
        "tests/test_index_folds.py::test_refresh_workspace_remote_matches_full_aggregation_unless_provider_lost",
        "tests/test_index_folds.py::test_select_remote_provider_picks_minimum_session_id_first_on_ties",
    ),
    "siftd.keys": ("tests/test_surface.py::test_config_writes_what_siftd_reads_and_nothing_else",),
    "siftd.pricing": ("tests/test_contracts.py::test_compute_cost_components_sum_to_total_and_unpriced_stays_none",),
    "siftd.serve.origin": ("tests/test_serve.py::test_a_page_of_another_site_neither_reads_nor_changes_anything",),
    "siftd.surface.current": (
        "tests/test_surface.py::test_the_current_conversation_is_the_inner_harness_s_or_nobody_s",
    ),
    "siftd.surface.outline": ("tests/test_surface.py::test_what_is_left_out_of_a_conversation_is_counted",),
    "siftd.surface.room": ("tests/test_surface.py::test_no_answer_over_mcp_is_longer_than_a_client_takes",),
    "siftd.surface.when": ("tests/test_surface.py::test_a_day_is_that_day_where_this_machine_is",),
}

# PURE modules that owe a property: each why names the property wanted. Empty today; a new PURE module may start here.
NO_PROPERTY_YET = Allow(pin=0, entries={})


def _check_classified(modules: frozenset[str], *, review: bool | None = None) -> None:
    """B. ``modules`` against PURE and SHELL: a module in both fails; a new one, or a gone one, waits for the owner."""
    assert not PURE & SHELL, f"both PURE and SHELL: {sorted(PURE & SHELL)}"
    new = [
        f"PURE/SHELL: {m} is unclassified (properties that reach it: "
        f"{', '.join(sorted(t for t, reached in PROOFS.items() if m in reached)) or 'none'}): add it to PURE "
        "(deterministic logic: it owes a Hypothesis property) or SHELL (I/O, wiring, rendering)"
        for m in sorted(modules - PURE - SHELL)
    ]
    gone = [
        f"{'PURE' if m in PURE else 'SHELL'}: {m} is classified but gone: delete it"
        for m in sorted((PURE | SHELL) - modules)
    ]
    pending(*new, *gone, review=review)


def test_every_module_is_classified() -> None:
    """B. Every siftd module is PURE or SHELL, exactly one."""
    _check_classified(TREE.modules)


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
    report = NO_PROPERTY_YET.check(
        unproven,
        rule="pure modules without a property",
        fix="write a Hypothesis property for it in the test file of its kind and name it in PROPERTY_FOR",
    )
    hold(report, "NO_PROPERTY_YET")


# --- C. Stateful models ------------------------------------------------------------------------------------

STATEFUL = {
    "capture": "tests/test_capture_stateful.py::CaptureEraseHeadlessMachine",
    "exchange": "tests/test_capture_stateful.py::ExchangeMachine",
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
    pin=4,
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


def _check_reach(files: dict[str, ast.Module], *, review: bool | None = None) -> None:
    found, where = _reach(files)
    report = PRIVATE_REACH.check(
        found,
        rule="tests use siftd's public names",
        fix="test through the module's public API (or its package re-export), not a private module or name",
        where=where,
    )
    hold(report, "PRIVATE_REACH", review=review)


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
            from siftd.index import _atlas, rebuild as b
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
        "siftd.index.rebuild._load_vault_sessions",  # 3. attribute on a module alias
        "siftd.index.rebuild._swap",  # 4. monkeypatch.setattr
        "siftd.index.rebuild._tag",  # 4. getattr
        "siftd.index.rebuild._x",  # 4. setattr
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
    "accounts_are_a_disjoint_union": f"{RELATIONS_FILE}::test_accounts_are_a_disjoint_union",
    "search_consistency": f"{RELATIONS_FILE}::test_search_consistency",
    "erasure": f"{RELATIONS_FILE}::test_erasure",
    "duplicate_idempotence": f"{RELATIONS_FILE}::test_duplicate_idempotence",
    "rebuild_is_idempotent": f"{RELATIONS_FILE}::test_rebuild_is_idempotent",
    "line_erasure_covers_copies": f"{RELATIONS_FILE}::test_line_erasure_covers_copies",
    "row_order_independence": f"{RELATIONS_FILE}::test_row_order_independence",
    "tagged_before_it_is_indexed": f"{RELATIONS_FILE}::test_tagged_before_it_is_indexed",
    "a_search_by_meaning_alone_does_not_go_by_the_words": (
        f"{RELATIONS_FILE}::test_a_search_by_meaning_alone_does_not_go_by_the_words"
    ),
    "what_a_model_cost_is_what_each_provider_asked_for_it": (
        f"{RELATIONS_FILE}::test_what_a_model_cost_is_what_each_provider_asked_for_it"
    ),
}

# Relations no property can hold yet: the next job's to-do list. Each why states the relation and what it waits on.
RELATIONS_WANTED = Allow(pin=0, entries={})

# Relations over a history of ingests, which only a stateful model draws: each is an `@invariant` method of a
# STATEFUL machine instead of a `@given` function.
MACHINE_RELATIONS = {
    # After any history of captures, erasures, tag writes and ingests, the index equals a full rebuild.
    "incremental_equals_full": f"{STATEFUL['index']}.incremental_index_equals_full_rebuild",
}


def _givens(tree: ast.Module) -> set[str]:
    """The module-level `@given` functions of RELATIONS_FILE's syntax tree, as test ids."""
    return {f"{RELATIONS_FILE}::{name}" for name, node in properties(tree).items() if isinstance(node, ast.FunctionDef)}


def _relation_problems(tree: ast.Module, wanted: frozenset[str] | None = None) -> tuple[list[str], list[str]]:
    """What R finds when RELATIONS_FILE parses to ``tree``: what blocks, and what waits for the owner. ``wanted``
    stands in for the RELATIONS_WANTED ledger's names."""
    givens = _givens(tree)
    wanted = frozenset(RELATIONS_WANTED.entries) if wanted is None else wanted
    named = [*RELATIONS, *MACHINE_RELATIONS, *wanted]
    problems = [
        f"{r}: named more than once across RELATIONS, MACHINE_RELATIONS and RELATIONS_WANTED"
        for r in sorted(set(named))
        if named.count(r) > 1
    ]
    problems += [
        f"{relation}: {test} is not {RELATIONS_FILE}::test_{relation}, a module-level @given function"
        for relation, test in sorted(RELATIONS.items())
        if test != f"{RELATIONS_FILE}::test_{relation}" or test not in givens
    ]
    waiting = []
    for test in sorted(givens - set(RELATIONS.values())):
        relation = test.removeprefix(f"{RELATIONS_FILE}::test_")
        if relation in wanted:
            waiting.append(f"RELATIONS: wanted relation {relation} now has a property ({test}): move it to RELATIONS")
        else:
            waiting.append(
                f"RELATIONS: {test} names no relation: name it in RELATIONS or fold it into an existing relation's "
                "property"
            )
    return problems, waiting


def _check_relations(tree: ast.Module, *, review: bool | None = None) -> None:
    problems, waiting = _relation_problems(tree)
    assert not problems, "\n".join(problems)
    givens = _givens(tree)
    unwritten = {r: 1 for r in RELATIONS_WANTED.entries if f"{RELATIONS_FILE}::test_{r}" not in givens}
    report = RELATIONS_WANTED.check(
        unwritten,
        rule="index relations without a property",
        fix=f"write test_<relation> in {RELATIONS_FILE}, name it in RELATIONS, and delete its RELATIONS_WANTED entry",
    )
    pending(*waiting, *pending_items(report, "RELATIONS_WANTED"), review=review)


def test_index_relations_are_named_properties() -> None:
    """R. Each relation in RELATIONS is its module-level `@given` test, every `@given` test in RELATIONS_FILE holds
    a relation in RELATIONS, a relation is named or wanted (never both), and the wanted ledger's pin is exact."""
    _check_relations(FILES[RELATIONS_FILE])


def test_relation_check_has_teeth() -> None:
    """R. The check fails a relation whose test is not a `@given` function, and a property that holds no relation, or
    a wanted one, waits to be named."""
    probe = ast.parse(
        textwrap.dedent(
            """
            @given(corpus=corpora())
            def test_order_independence(corpus): ...

            def test_date_partition(): ...

            @given(corpus=corpora())
            def test_some_unnamed_relation(corpus): ...

            @given(corpus=corpora())
            def test_some_wanted_relation(corpus): ...
            """
        )
    )
    problems, waiting = map("\n".join, _relation_problems(probe, wanted=frozenset({"some_wanted_relation"})))
    failed = {line.split(": ", 1)[0] for line in problems.splitlines()}
    assert "date_partition" in failed
    assert "order_independence" not in failed
    assert f"{RELATIONS_FILE}::test_some_unnamed_relation names no relation" in waiting
    assert "wanted relation some_wanted_relation now has a property" in waiting


def _machine_relation_problems(files: dict[str, ast.Module]) -> list[str]:
    """Each MACHINE_RELATIONS target that is not an `@invariant` method of a STATEFUL machine in ``files``."""
    problems = []
    for relation, target in sorted(MACHINE_RELATIONS.items()):
        machine, _, method = target.rpartition(".")
        rel, _, cls = machine.partition("::")
        node = machines(files[rel]).get(cls) if rel in files and machine in STATEFUL.values() else None
        held = node is not None and any(
            isinstance(item, ast.FunctionDef)
            and item.name == method
            and any(
                isinstance(d, ast.Call) and isinstance(d.func, ast.Name) and d.func.id == "invariant"
                for d in item.decorator_list
            )
            for item in node.body
        )
        if not held:
            problems.append(f"{relation}: {target} is not an @invariant method of a STATEFUL machine")
    return problems


def test_machine_relations_are_invariants() -> None:
    """R. Each relation in MACHINE_RELATIONS is an `@invariant` method of its STATEFUL machine."""
    assert not _machine_relation_problems(FILES), "\n".join(_machine_relation_problems(FILES))


def test_machine_relation_check_has_teeth() -> None:
    """R. The check fails once the machine's method is no longer an `@invariant`, and passes while it is."""
    rel, _, cls = STATEFUL["index"].partition("::")
    body = "class {cls}(RuleBasedStateMachine):\n    {mark}\n    def incremental_index_equals_full_rebuild(self): ...\n"
    held = ast.parse(body.format(cls=cls, mark="@invariant()"))
    lost = ast.parse(body.format(cls=cls, mark="@rule()"))
    assert not _machine_relation_problems({rel: held})
    assert "incremental_equals_full: " in "\n".join(_machine_relation_problems({rel: lost}))


# --- E. Known failures and skips ---------------------------------------------------------------------------

# Each defect a test has found and the code still has: a strict xfail on that test, keyed by test id, its why the
# mark's reason. The fix makes the test XPASS, which fails the run until the mark (and its entry) goes.
KNOWN_FAILURES = Allow(
    pin=10,
    entries={
        "tests/test_index_wire.py::test_legacy_watermark_detects_in_place_event_content_update": Exempt(
            "legacy watermark tracks rowid spans on event tables, so in-place UPDATEs to event_content keep "
            "update_index incremental"
        ),
        "tests/test_contracts.py::test_annotation_fold_is_order_independent_across_spellings_of_one_instant": Exempt(
            "two accepted spellings of one instant tie, and the fold keeps whichever came first"
        ),
        "tests/test_contracts.py::test_canonical_sid_is_idempotent": Exempt(
            "canonical_sid strips one '<harness>::' and rewrites one '::agent::'"
        ),
        "tests/test_contracts.py::test_normalize_workspace_path_is_idempotent": Exempt(
            "normalize_workspace_path trims whitespace before it strips the trailing slash"
        ),
        "tests/test_index_folds.py::test_a_leading_cd_does_not_change_the_shell_category": Exempt(
            "the `cd <dir> &&` prefix is dropped for the first word only, not for ^-anchored rules"
        ),
        "tests/test_index_folds.py::test_a_tool_result_reads_the_same_decoded_or_stored": Exempt(
            "a list item's non-string text is rendered by str(): key order and repr leak in"
        ),
        "tests/test_index_folds.py::test_fold_catalog_model_is_the_most_used_named_model": Exempt(
            "model-less responses are counted as a model, so they can outvote named ones"
        ),
        "tests/test_index_folds.py::test_fold_event_ids_are_distinct_whatever_the_external_ids": Exempt(
            "a repeat is keyed native:<id>#<n>, which can be another event's own key"
        ),
        "tests/test_index_folds.py::test_parse_model_name_keeps_the_maker_of_its_own_names": Exempt(
            "a dated Claude 3 name maps to a name that no longer says its maker"
        ),
        "tests/test_index_folds.py::test_safe_utc_z_gives_the_one_spelling_of_a_real_instant": Exempt(
            "format_utc_z returns any Z-shaped string unchecked, canonical or not, real or not"
        ),
    },
)

# Each test (or file, for a module-level skip) a missing dependency or host resource skips; its why is the skips'
# reasons, in order, joined by "; ".
SKIPS = Allow(
    pin=15,
    entries={
        "tests/architecture/test_serve_routes.py": Exempt("needs litestar"),
        "tests/test_index_lanes.py::test_embeddings_fastembed_real_model_rebuild_search_and_atlas": Exempt(
            "needs fastembed"
        ),
        "tests/test_legacy.py::test_differential_harnesslog_fixtures_roundtrip_via_legacy_v16_db": Exempt(
            "~/code/siftd read-only oracle not present"
        ),
        "tests/test_legacy.py::test_differential_parity_against_legacy_siftd_oracle": Exempt(
            "~/code/siftd read-only oracle not present"
        ),
        "tests/test_serve.py": Exempt("needs litestar; needs jwt", count=2),
        "tests/test_surface.py::test_mcp_server_registration_and_tool_execution": Exempt("needs mcp"),
        "tests/verify/test_gate1_differential.py::test_gate1a_live_raw_logs_differential_vs_legacy": Exempt(
            "legacy oracle venv missing at {LEGACY_PY}; no local raw harness logs available on host", count=2
        ),
        "tests/verify/test_gate1_differential.py::test_gate1b_live_v16_db_differential_vs_legacy": Exempt(
            "SIFTD_READ_MY_ARCHIVE=1 is not set, or host legacy DB or legacy oracle venv unavailable"
        ),
        "tests/verify/test_gate2_serve_e2e.py::test_gate2_booted_serve_ui_and_check_wire": Exempt(
            "optional 'serve' extra not installed in current environment; bun executable not found for "
            "ui/tools/check-wire.ts; prebuilt Sieve UI missing at {UI_DIST_DIR} (run ./dev ui)",
            count=3,
        ),
        "tests/verify/test_gate2_serve_e2e.py::test_gate2_mcp_stdio_e2e": Exempt(
            "optional 'mcp' extra not installed in current environment"
        ),
        "tests/verify/test_gate3_sln_positioning.py::test_gate3_sln_deterministic_id_and_loops_check": Exempt(
            "loops CLI not installed on host"
        ),
    },
)

# Each ledger of marks, and the fix its growth asks of a worker before the owner accepts it.
MARK_LEDGERS = {
    "KNOWN_FAILURES": (KNOWN_FAILURES, "fix the defect the test found"),
    "SKIPS": (SKIPS, "skip only for a missing dependency or host resource"),
}
XFAILS = frozenset({"mark.xfail", "xfail()"})


def _check_known_failures(files: dict[str, ast.Module], *, review: bool | None = None) -> None:
    """E. A loose xfail or a mark without a reason fails; a new, gone, or reworded mark waits for the owner."""
    loose: list[str] = []
    marks: dict[str, dict[str, list[Mark]]] = {name: {} for name in MARK_LEDGERS}
    for rel, tree in files.items():
        for mark in known_failures(tree):
            if mark.kind in XFAILS and not mark.strict:
                loose.append(
                    f"{rel}:{mark.line}: {mark.kind} is not strict: record a known failure as "
                    "@pytest.mark.xfail(strict=True, reason=...), so its fix shows as an XPASS"
                )
            if not mark.reason:
                loose.append(f"{rel}:{mark.line}: {mark.kind} gives no reason: pass reason=... (its entry's why)")
            test = f"{rel}::{mark.scope}" if mark.scope else rel
            marks["KNOWN_FAILURES" if mark.kind in XFAILS else "SKIPS"].setdefault(test, []).append(mark)
    assert not loose, "\n".join(loose)
    items: list[str] = []
    for name, (allow, fix) in MARK_LEDGERS.items():
        why = {test: "; ".join(m.reason for m in found) for test, found in marks[name].items()}
        report = allow.check(
            {test: len(found) for test, found in marks[name].items()},
            rule=name.lower().replace("_", " "),
            fix=fix,
            where={test: f"{test.partition('::')[0]}:{found[0].line}" for test, found in marks[name].items()},
        )
        items += pending_items(report, name, PAID | GROWTH, notes={test: f"why: {w}" for test, w in why.items()})
        items += [
            f"{name}: {test}: its reason now reads {why[test]!r}: make that the why"
            for test, entry in sorted(allow.entries.items())
            if test in why and len(marks[name][test]) == entry.count and why[test] != entry.why
        ]
    pending(*items, review=review)


def test_known_failures_and_skips_are_pinned() -> None:
    """E. Every xfail is strict, every mark gives its reason, and each is in its ledger with that reason as its why."""
    _check_known_failures(FILES)


def test_known_failure_detector_has_teeth() -> None:
    """E. The detector sees every mark and call on the test it marks; a loose xfail fails, a new mark waits."""
    probe = textwrap.dedent(
        """
        import pytest
        from pytest import mark

        pytestmark = [pytest.mark.skipif(not POSIX, reason="posix only")]
        pytest.importorskip("litestar")

        @pytest.mark.xfail(strict=True, reason="a found defect")
        def test_a(): ...

        @mark.skip("not yet")
        def test_b():
            def helper():
                pytest.skip(f"no {thing} here")

        class TestC:
            @pytest.mark.parametrize("x", [pytest.param(1, marks=pytest.mark.xfail(strict=True, reason="one"))])
            def test_d(self, x):
                pytest.skip.Exception, "pytest.mark.xfail"
                pytest.xfail("imperative")

        @pytest.mark.xfail(reason="loose")
        def test_e(): ...
        """
    )
    assert [(m.scope, m.kind, m.reason, m.strict) for m in known_failures(ast.parse(probe))] == [
        ("", "mark.skipif", "posix only", False),
        ("", "importorskip()", "needs litestar", False),
        ("test_a", "mark.xfail", "a found defect", True),
        ("test_b", "skip()", "no {thing} here", False),
        ("test_b", "mark.skip", "not yet", False),
        ("TestC::test_d", "xfail()", "imperative", False),
        ("TestC::test_d", "mark.xfail", "one", True),
        ("test_e", "mark.xfail", "loose", False),
    ]
    with pytest.raises(AssertionError, match=r"(?s):20: xfail\(\) is not strict.*:22: mark\.xfail is not strict"):
        _check_known_failures({**FILES, "tests/test_probe.py": ast.parse(probe)}, review=False)
    strict = {**FILES, "tests/test_probe.py": ast.parse(probe.split("class TestC")[0])}
    with pytest.warns(UserWarning) as caught:
        _check_known_failures(strict, review=False)
    assert any("KNOWN_FAILURES: NEW tests/test_probe.py::test_a: " in str(w.message) for w in caught)
    with pytest.raises(AssertionError, match=f"{PREFIX}SKIPS: NEW tests/test_probe.py::test_b: .*no {{thing}} here"):
        _check_known_failures(strict, review=True)


# --- Lanes -------------------------------------------------------------------------------------------------


def _waits(check: Callable[[], None], review: bool) -> None:
    """``check`` reports what waits for the owner: a warning in the default lane, a failure in the review lane."""
    if review:
        with pytest.raises(AssertionError, match=PREFIX):
            check()
    else:
        with pytest.warns(UserWarning, match=PREFIX):
            check()


@pytest.mark.parametrize("review", [False, True], ids=["default", "review"])
def test_paid_debt_waits_for_the_owner_and_new_debt_blocks(review: bool) -> None:
    """Lanes. A paid PRIVATE_REACH entry (its file reaches nothing private now), a gone module, and a new one wait
    for the owner; a new private reach and a relation whose property is gone fail in both lanes."""
    ledgered = {key.partition(" -> ")[0] for key in PRIVATE_REACH.entries} - {"tests/test_index_concurrency.py"}
    _waits(lambda: _check_reach({rel: FILES[rel] for rel in ledgered}, review=review), review)
    _waits(lambda: _check_classified(TREE.modules - {"siftd.config"}, review=review), review)
    _waits(lambda: _check_classified(TREE.modules | {"siftd.index.planted"}, review=review), review)
    reach = ast.parse("from siftd.index._db import open_index_rw\n")
    with pytest.raises(AssertionError, match="NEW"):
        _check_reach({**FILES, "tests/test_probe.py": reach}, review=review)
    with pytest.raises(AssertionError, match="order_independence: "):
        _check_relations(ast.parse("def test_order_independence(corpus): ...\n"), review=review)
