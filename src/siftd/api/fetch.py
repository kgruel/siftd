"""Compose explicit and watched export imports into the raw mirror; no database access."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from siftd.config import adapter_enabled, get_adapter_settings
from siftd.errors import UserInputError
from siftd.fetch import REGISTRY
from siftd.fetch.mirror import (
    AdapterLock,
    import_source_identity,
    imported_adapters,
    record_imported_source,
    write_entry,
)

logger = logging.getLogger(__name__)


def _selected_modules(provider_names: set[str] | None = None):
    return [
        module for name, module in REGISTRY.items()
        if provider_names is None or name in provider_names
    ]


def _sniff(path: Path, modules: list) -> tuple[list, list[str]]:
    matches = []
    failures = []
    for module in modules:
        try:
            if module.sniff(path):
                matches.append(module)
        except Exception as exc:
            failures.append(f"{module.NAME}: {exc}")
    return matches, failures


def _write_entries(path: Path, entries_by_module: list, failures: list[str]) -> tuple[int, set[str]]:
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
    return count, {module.NAME for module, _entries in entries_by_module}


def _import_matches(path: Path, matches: list, failures: list[str]) -> tuple[int, set[str]]:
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


def import_path(path: Path, provider_names: set[str] | None = None) -> int:
    """Import recognized providers; valid entries survive malformed siblings."""
    failures = []
    entries_by_module = []
    for module in _selected_modules(provider_names):
        try:
            if not module.sniff(path):
                continue
            entries = []
            try:
                entries.extend(module.explode(path))
            except Exception as exc:
                failures.append(f"{module.NAME}: {exc}")
            entries_by_module.append((module, entries))
        except Exception as exc:
            failures.append(f"{module.NAME}: {exc}")
    count, _imported = _write_entries(path, entries_by_module, failures)
    return count


def _import_once(path: Path, provider_names: set[str], *, require_match: bool) -> int:
    """Import a file once per provider and content hash; directories remain explicit-only."""
    try:
        source, digest = import_source_identity(path)
    except (OSError, ValueError):
        # Explicit directory imports (Gemini Takeout) have no cheap stable file
        # identity. Keep their existing import semantics; watched paths are files.
        if path.is_dir():
            return import_path(path, provider_names)
        raise

    modules = _selected_modules(provider_names)
    already_imported = imported_adapters(source, digest)
    pending = [module for module in modules if module.NAME not in already_imported]
    if not pending:
        return 0

    matches, failures = _sniff(source, pending)
    previously_recognized = bool(already_imported & {module.NAME for module in modules})
    if not matches and not failures and (not require_match or previously_recognized):
        return 0
    count, imported = _import_matches(source, matches, failures)
    _same_source, after_digest = import_source_identity(source)
    if after_digest != digest:
        raise UserInputError(f"Import source changed while it was being read: {source}; it will be retried.")
    record_imported_source(source, digest, imported)
    return count


def _notify(on_notice: Callable[[str], None] | None, message: str) -> None:
    if on_notice is None:
        logger.warning("%s", message)
        return
    try:
        on_notice(message)
    except Exception:
        logger.warning("Acquisition notice callback failed; %s", message, exc_info=True)


def _configured_imports(
    settings: dict[str, dict], on_notice: Callable[[str], None] | None
) -> dict[Path, set[str]]:
    """Configured watch roots mapped to provider names, with paths expanded lazily."""
    roots: dict[Path, set[str]] = {}
    for name in REGISTRY:
        table = settings.get(name, {})
        if not isinstance(table, dict) or not adapter_enabled(table):
            continue
        configured = table.get("imports")
        if configured is None:
            continue
        if not isinstance(configured, list) or not all(isinstance(item, str) for item in configured):
            _notify(on_notice, f"Configured adapters.{name}.imports must be a list of directory paths.")
            continue
        for value in configured:
            if not value.strip():
                _notify(on_notice, f"Configured adapters.{name}.imports contains an empty path.")
                continue
            root = Path(value).expanduser()
            roots.setdefault(root, set()).add(name)
    return roots


def _archive_candidates(root: Path, on_notice: Callable[[str], None] | None):
    if not root.is_dir():
        _notify(on_notice, f"Import watch path is not a directory: {root}")
        return
    try:
        candidates = sorted(root.iterdir())
    except OSError as exc:
        _notify(on_notice, f"Could not scan import directory {root}: {exc}")
        return
    for candidate in candidates:
        try:
            if candidate.is_file() and candidate.suffix.casefold() == ".zip":
                yield candidate
        except OSError as exc:
            _notify(on_notice, f"Could not inspect import candidate {candidate}: {exc}")


def acquire(imports=None, no_fetch=False, on_notice=None):
    """Import explicit files and configured ZIPs before ingest; pull remains inert."""
    settings = get_adapter_settings()
    for name in REGISTRY:
        table = settings.get(name, {})
        if isinstance(table, dict):
            pull_keys = sorted({"pull", "pull_budget", "pull_interval"} & table.keys())
            if pull_keys:
                _notify(
                    on_notice,
                    f"Pull settings for adapters.{name} ({', '.join(pull_keys)}) are accepted "
                    "but inert until web-ingest slices 5–7; no network requests were made.",
                )

    if no_fetch:
        return

    # Explicit imports accept JSON files and Takeout directories as before. A
    # receipt prevents repeated archive decoding while still allowing a changed
    # archive at the same path to be imported as a new snapshot.
    for value in imports or []:
        path = Path(value).expanduser()
        try:
            _import_once(path, set(REGISTRY), require_match=True)
        except Exception as exc:
            _notify(on_notice, f"Import {path} failed: {exc}")

    # Watches intentionally scan only immediate ZIP archives: these directories
    # are drop locations, not arbitrary trees of provider JSON or mirror files.
    for root, provider_names in _configured_imports(settings, on_notice).items():
        for path in _archive_candidates(root, on_notice):
            try:
                _import_once(path, provider_names, require_match=False)
            except Exception as exc:
                _notify(on_notice, f"Import archive {path} failed: {exc}")
