"""AST readers behind ``test_test_shape.py``: what a test file binds, reaches into, proves, and marks as failing.

Nothing here imports the tests it reads. A name is resolved through the file's own imports only:
``from siftd.index import builder as b`` makes ``b._x`` reach ``siftd.index.builder._x``.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "tests"
DOTTED = re.compile(r"siftd(\.[A-Za-z_]\w*)+")
ATTR_CALLS = frozenset({"setattr", "getattr", "delattr", "hasattr"})


def read_tests() -> dict[str, ast.Module]:
    """Every ``.py`` under ``tests/``, parsed, keyed by repo-relative POSIX path."""
    paths = sorted(p for p in TESTS.rglob("*.py") if "__pycache__" not in p.parts)
    return {p.relative_to(ROOT).as_posix(): ast.parse(p.read_text(encoding="utf-8"), str(p)) for p in paths}


def private(name: str) -> bool:
    """``_x`` is private; a dunder ``__x__`` is not."""
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def called(func: ast.expr) -> str | None:
    """The bare name of a callee or base class: ``f`` for both ``f`` and ``mod.f``."""
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None


def bindings(tree: ast.Module) -> dict[str, str]:
    """Each local name an import anywhere in the file binds to a siftd object, mapped to its dotted name."""
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "siftd":
                    out[alias.asname or "siftd"] = alias.name if alias.asname else "siftd"
        elif isinstance(node, ast.ImportFrom) and not node.level and (node.module or "").split(".")[0] == "siftd":
            out.update({alias.asname or alias.name: f"{node.module}.{alias.name}" for alias in node.names})
    return out


def resolve(node: ast.AST, binds: Mapping[str, str]) -> str | None:
    """The dotted siftd name a ``name`` or ``name.attr.attr`` expression reaches, or None."""
    if isinstance(node, ast.Name):
        return binds.get(node.id)
    if isinstance(node, ast.Attribute) and (base := resolve(node.value, binds)):
        return f"{base}.{node.attr}"
    return None


def private_reach(tree: ast.Module, modules: frozenset[str]) -> Iterator[tuple[str, int]]:
    """``(target, line)`` for every reach into a private siftd name.

    1. ``import siftd.a._b`` / ``from siftd.a._b import x``; 2. ``from siftd.a import _x``;
    3. ``alias._x`` on a siftd module alias; 4. ``setattr``/``getattr``/``delattr``/``hasattr`` (bare or
    ``monkeypatch.``) with a siftd module alias and a literal private name; 5. a call whose first argument
    is a literal dotted siftd path with a private part (``monkeypatch.setattr("siftd.a._b.f", ...)``, ``patch``).
    """
    binds = bindings(tree)
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "siftd" and any(map(private, alias.name.split("."))):
                    yield alias.name, line
        elif isinstance(node, ast.ImportFrom) and not node.level and (node.module or "").split(".")[0] == "siftd":
            module = node.module or ""
            if any(map(private, module.split("."))):
                yield module, line
            yield from ((f"{module}.{alias.name}", line) for alias in node.names if private(alias.name))
        elif isinstance(node, ast.Attribute) and private(node.attr) and (base := resolve(node.value, binds)) in modules:
            yield f"{base}.{node.attr}", line
        elif isinstance(node, ast.Call) and node.args:
            first, name = node.args[0], node.args[1] if len(node.args) > 1 else None
            text = name.value if isinstance(name, ast.Constant) and isinstance(name.value, str) else ""
            if called(node.func) in ATTR_CALLS and (base := resolve(first, binds)) in modules and private(text):
                yield f"{base}.{text}", line
            elif isinstance(first, ast.Constant) and isinstance(first.value, str) and DOTTED.fullmatch(first.value):
                if any(map(private, first.value.split("."))):
                    yield first.value, line


def machines(tree: ast.Module) -> dict[str, ast.ClassDef]:
    """Module-level ``RuleBasedStateMachine`` subclasses, by class name."""
    return {
        node.name: node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and any(called(base) == "RuleBasedStateMachine" for base in node.bases)
    }


def properties(tree: ast.Module) -> dict[str, ast.AST]:
    """Module-level properties by test name: each ``@given`` function, and each ``Test = Machine.TestCase``
    binding of a stateful machine (mapped to the machine's class)."""
    found: dict[str, ast.AST] = {
        node.name: node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and any(isinstance(d, ast.Call) and called(d.func) == "given" for d in node.decorator_list)
    }
    classes = machines(tree)
    for node in tree.body:
        value = node.value if isinstance(node, ast.Assign) else None
        if isinstance(value, ast.Attribute) and value.attr == "TestCase" and isinstance(value.value, ast.Name):
            if value.value.id in classes:
                found.update({t.id: classes[value.value.id] for t in node.targets if isinstance(t, ast.Name)})
    return found


def touched(node: ast.AST, binds: Mapping[str, str], modules: frozenset[str], reexports: Mapping[str, str]) -> set[str]:
    """The siftd modules ``node`` refers to through imported names; a package re-export counts as its source."""
    out: set[str] = set()
    for sub in ast.walk(node):
        dotted = resolve(sub, binds)
        while dotted and dotted not in modules and dotted not in reexports:
            dotted = dotted.rpartition(".")[0]
        if dotted:
            out.add(dotted if dotted in modules else reexports[dotted])
    return out


@dataclass(frozen=True)
class Mark:
    """One known failure or skip: ``scope`` is the test it marks (``Class::test``), ``""`` at module level."""

    scope: str
    kind: str  # mark.xfail, mark.skip, mark.skipif (decorator, pytestmark, param) or xfail(), skip(), importorskip()
    reason: str
    strict: bool
    line: int


SKIP_MARKS = frozenset({"xfail", "skip", "skipif"})
SKIP_CALLS = frozenset({"xfail", "skip", "importorskip"})


def text(node: ast.expr) -> str:
    """A reason as written: a string's value, an f-string with its ``{fields}``, else the source."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else f"{{{ast.unparse(v.value)}}}" for v in node.values)
    return ast.unparse(node)


def _mark(node: ast.expr) -> str | None:
    """``mark.<kind>`` for ``pytest.mark.<kind>`` or ``mark.<kind>``."""
    if isinstance(node, ast.Attribute) and node.attr in SKIP_MARKS and called(node.value) == "mark":
        return f"mark.{node.attr}"
    return None


def _skip_call(node: ast.Call) -> str | None:
    """``<kind>()`` for a call of ``pytest.xfail``, ``pytest.skip`` or ``pytest.importorskip``."""
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr in SKIP_CALLS and getattr(func.value, "id", None) == "pytest":
        return f"{func.attr}()"
    return None


def _found(kind: str, node: ast.expr, scope: str) -> Mark:
    """The mark ``node`` makes: a call carries its reason (``reason=``, else its first argument) and strictness."""
    keywords = {k.arg: k.value for k in node.keywords} if isinstance(node, ast.Call) else {}
    args = node.args if isinstance(node, ast.Call) else []
    if "reason" in keywords:
        reason = text(keywords["reason"])
    elif not args or kind in ("mark.xfail", "mark.skipif"):  # their first argument is a condition
        reason = ""
    else:
        reason = f"needs {text(args[0])}" if kind == "importorskip()" else text(args[0])
    strict = isinstance(s := keywords.get("strict"), ast.Constant) and s.value is True
    return Mark(scope, kind, reason, strict, node.lineno)


def known_failures(tree: ast.Module) -> Iterator[Mark]:
    """Every xfail, skip and skipif mark and every ``pytest.xfail``/``skip``/``importorskip`` call.

    A mark or call belongs to the test it sits on or in: a decorator to its def, a nested helper's call to the
    outer test, a ``pytestmark`` or module-level call to the file (scope ``""``).
    """

    def walk(node: ast.AST, scope: str, in_def: bool) -> Iterator[Mark]:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) and not in_def:
            scope = f"{scope}::{node.name}" if scope else node.name
            in_def = not isinstance(node, ast.ClassDef)
        children = list(ast.iter_child_nodes(node))
        if isinstance(node, ast.Call) and (kind := _mark(node.func) or _skip_call(node)):
            yield _found(kind, node, scope)
            children.remove(node.func)  # the mark is the call's: its name is not a second, bare mark
        elif isinstance(node, ast.expr) and (kind := _mark(node)):
            yield _found(kind, node, scope)
        for child in children:
            yield from walk(child, scope, in_def)

    yield from walk(tree, "", False)
