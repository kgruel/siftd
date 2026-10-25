"""Compose export imports into the raw mirror; no database access."""
from pathlib import Path

from siftd.fetch import REGISTRY
from siftd.fetch.mirror import write_snapshot


def import_path(path: Path) -> int:
    count = 0
    for module in REGISTRY.values():
        if module.sniff(path):
            with __import__('siftd.fetch.mirror', fromlist=['AdapterLock']).AdapterLock(module.NAME):
                count += sum(write_snapshot(entry) for entry in module.explode(path))
            return count
    raise ValueError(f"No import adapter recognized {path}")

def acquire(imports=None, no_fetch=False, on_notice=None):
    if no_fetch: return
    for path in imports or []:
        try: import_path(Path(path))
        except Exception as exc:
            if on_notice: on_notice(f"Import {path} failed: {exc}")
