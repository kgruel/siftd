"""Compose export imports into the raw mirror; no database access."""

from pathlib import Path

from siftd.errors import UserInputError
from siftd.fetch import REGISTRY
from siftd.fetch.mirror import AdapterLock, write_entry


def import_path(path: Path) -> int:
    """Import every provider payload recognized in an explicit file/archive."""
    matches = []
    failures = []
    for module in REGISTRY.values():
        try:
            if module.sniff(path):
                # Materialize before writing so a malformed payload cannot leave a
                # partially imported archive behind.
                matches.append((module, list(module.explode(path))))
        except Exception as exc:
            failures.append(f"{module.NAME}: {exc}")

    if failures:
        detail = "; ".join(failures)
        raise UserInputError(f"Could not read import {path}: {detail}")
    if not matches:
        raise UserInputError(
            f"Unrecognized import {path}; expected a supported conversation export (for example conversations.json or a ZIP containing one)."
        )

    count = 0
    for module, entries in matches:
        with AdapterLock(module.NAME):
            count += sum(write_entry(entry, module.KIND) for entry in entries)
    return count


def acquire(imports=None, no_fetch=False, on_notice=None):
    if no_fetch:
        return
    for path in imports or []:
        try:
            import_path(Path(path))
        except Exception as exc:
            if on_notice:
                on_notice(f"Import {path} failed: {exc}")
