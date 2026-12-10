"""AST readers behind ``test_test_shape.py``: what a test file binds, reaches into, and proves.

Nothing here imports the tests it reads. A name is resolved through the file's own imports only:
``from siftd.index import builder as b`` makes ``b._x`` reach ``siftd.index.builder._x``.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping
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
