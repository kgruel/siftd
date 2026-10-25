"""Compose explicit export imports into the raw mirror; no database access."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from siftd.errors import UserInputError
from siftd.fetch import REGISTRY
from siftd.fetch.mirror import AdapterLock, write_entry

logger = logging.getLogger(__name__)


def _sniff(path: Path) -> tuple[list, list[str]]:
    matches = []
    failures = []
    for module in REGISTRY.values():
        try:
            if module.sniff(path):
                matches.append(module)
        except Exception as exc:
            failures.append(f"{module.NAME}: {exc}")
    return matches, failures


def _write_entries(path: Path, entries_by_module: list, failures: list[str]) -> int:
    if not entries_by_module:
        if failures:
            raise UserInputError(f"Could not read import {path}: {'; '.join(failures)}")
        raise UserInputError(
            f"Unrecognized import {path}; expected a supported conversation export "
            "(for example conversations.json or a ZIP containing one)."
        )

    count = 0
    for module, entries in entries_by_module:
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


def _import_matches(path: Path, matches: list, failures: list[str]) -> int:
    entries_by_module = []
    for module in matches:
        entries = []
        try:
            # Consume explicitly so entries yielded before a malformed member
            # remain eligible for the best-effort write below.
            entries.extend(module.explode(path))
        except Exception as exc:
            failures.append(f"{module.NAME}: {exc}")
        entries_by_module.append((module, entries))
    return _write_entries(path, entries_by_module, failures)


def import_path(path: Path, *, on_notice: Callable[[str], None] | None = None) -> int:
    """Import a file or recursively import recognized JSON/ZIP files from a folder."""
    directory = path.is_dir()
    candidates = (
        sorted(p for p in path.rglob("*") if p.is_file() and p.suffix.casefold() in {".json", ".zip"})
        if directory else [path]
    )
    count = imported = skipped = 0
    failures = []
    for candidate in candidates:
        matches, sniff_failures = _sniff(candidate)
        if directory and not matches and not sniff_failures:
            skipped += 1
            continue
        try:
            count += _import_matches(candidate, matches, sniff_failures)
        except UserInputError as exc:
            if not directory:
                raise
            failures.append(str(exc))
        else:
            imported += 1
    if directory:
        _notify(on_notice, f"Import {path}: imported {imported}, skipped {skipped} unrecognised files")
    if failures:
        raise UserInputError("; ".join(failures))
    return count


def _notify(on_notice: Callable[[str], None] | None, message: str) -> None:
    if on_notice is None:
        logger.warning("%s", message)
        return
    try:
        on_notice(message)
    except Exception:
        logger.warning("Acquisition notice callback failed; %s", message, exc_info=True)


def acquire(imports=None, no_fetch=False, on_notice=None):
    """Import explicit exports before ingest; failures are best-effort notices."""
    if no_fetch:
        return
    for value in imports or []:
        path = Path(value).expanduser()
        try:
            import_path(path, on_notice=on_notice)
        except Exception as exc:
            _notify(on_notice, f"Import {path} failed: {exc}")
