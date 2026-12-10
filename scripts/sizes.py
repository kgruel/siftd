"""Advisory size report for ``./dev hygiene``: code lines per layer and the largest files.

Sizes are information, never a gate: a line limit that blocks gets met by packing lines.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from archpin import Tree

ROOT = Path(__file__).resolve().parents[1]
LARGEST = 8


def _layer(path: str) -> str:
    parts = Path(path).relative_to("src/siftd").parts
    return parts[0] if len(parts) > 1 else "core"


def main() -> None:
    src = Tree.load(ROOT / "src" / "siftd", repo=ROOT).lines(code=True)
    by_layer: Counter[str] = Counter()
    for path, n in src.items():
        by_layer[_layer(path)] += n
    tests = sum(len(p.read_text(encoding="utf-8").splitlines()) for p in (ROOT / "tests").rglob("*.py"))

    print(f"src/siftd code lines: {sum(src.values())}")
    for layer, n in by_layer.most_common():
        print(f"  {layer:<10} {n:>6}")
    print(f"largest files (top {LARGEST}):")
    for path, n in sorted(src.items(), key=lambda kv: -kv[1])[:LARGEST]:
        print(f"  {n:>6}  {path}")
    print(f"tests lines: {tests}  (tests/src ratio {tests / max(1, sum(src.values())):.2f})")


if __name__ == "__main__":
    main()
