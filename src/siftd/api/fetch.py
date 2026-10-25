"""Compose export imports into the raw mirror; no database access."""

from pathlib import Path

from siftd.errors import UserInputError
from siftd.fetch import REGISTRY
from siftd.fetch.mirror import AdapterLock, write_entry


def import_path(path: Path) -> int:
    """Import recognized providers; valid entries survive malformed siblings."""
    matches = []
    failures = []
    for module in REGISTRY.values():
        try:
            if not module.sniff(path):
                continue
            entries = []
            try:
                # Consume explicitly so entries yielded before a malformed member
                # remain eligible for the best-effort write below.
                for entry in module.explode(path):
                    entries.append(entry)
            except Exception as exc:
                failures.append(f"{module.NAME}: {exc}")
            matches.append((module, entries))
        except Exception as exc:
            failures.append(f"{module.NAME}: {exc}")

    if not matches:
        if failures:
            detail = "; ".join(failures)
            raise UserInputError(f"Could not read import {path}: {detail}")
        raise UserInputError(
            f"Unrecognized import {path}; expected a supported conversation export (for example conversations.json or a ZIP containing one)."
        )

    count = 0
    for module, entries in matches:
        with AdapterLock(module.NAME):
            for entry in entries:
                try:
                    count += write_entry(entry, module.KIND)
                except Exception as exc:
                    failures.append(f"{module.NAME} entry {entry.id!r}: {exc}")
    if failures:
        detail = "; ".join(failures)
        raise UserInputError(f"Partially imported {path}; valid entries were kept. {detail}")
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
