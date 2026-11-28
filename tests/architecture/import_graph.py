"""Static siftd module dependencies used by the layer and import-cycle tests.

Run PYTHONPATH=tests python -m architecture.import_graph [--eager] to emit DOT.
Edges are explicit runtime import statements, including function-local imports
unless --eager is selected. Entry points, dynamic imports, and interpreter
loading of parent packages are outside this graph.
"""

import argparse
import ast
from collections.abc import Iterable, Iterator
from importlib.util import resolve_name

from architecture.support import SRC, parsed_sources


def imported_modules(
    node: ast.AST, *, package: str, modules: set[str], eager: bool, root: str = "siftd"
) -> Iterator[str]:
    """Resolve imports relative to the containing package, including local aliases."""
    if isinstance(node, ast.Import):
        yield from (a.name for a in node.names if a.name.split(".")[0] == root)
        return
    if isinstance(node, ast.ImportFrom):
        base = resolve_name("." * node.level + (node.module or ""), package)
        if base.split(".")[0] == root:
            for alias in node.names:
                child = f"{base}.{alias.name}"
                yield child if child in modules else base
        return

    children: Iterable[ast.AST] = ast.iter_child_nodes(node)
    if isinstance(node, ast.If) and (
        isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING"
        or isinstance(node.test, ast.Attribute) and node.test.attr == "TYPE_CHECKING"
    ):
        children = node.orelse
    elif eager and isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return
    for child in children:
        yield from imported_modules(child, package=package, modules=modules, eager=eager, root=root)


def dependency_graph(*, eager: bool = False) -> dict[str, set[str]]:
    sources = {}
    for relative_path, tree, _ in parsed_sources():
        path = SRC / relative_path
        parts = path.relative_to(SRC.parent).with_suffix("").parts
        is_package = parts[-1] == "__init__"
        module = ".".join(parts[:-1] if is_package else parts)
        package = module if is_package else module.rpartition(".")[0]
        sources[module] = (package, tree)

    modules = set(sources)
    return {
        module: set(imported_modules(tree, package=package, modules=modules, eager=eager)) - {module}
        for module, (package, tree) in sources.items()
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--eager", action="store_true", help="omit function-local imports")
    graph = dependency_graph(eager=parser.parse_args().eager)
    print("digraph siftd {")
    for source, targets in sorted(graph.items()):
        print(f'  "{source}"')
        for target in sorted(targets):
            print(f'  "{source}" -> "{target}"')
    print("}")
