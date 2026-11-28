"""Compose explicit export imports into the raw mirror; no database access."""

from __future__ import annotations

import logging
from collections.abc import Callable
from itertools import chain
from pathlib import Path

from siftd.adapters import chatgpt_web, claude_web
from siftd.adapters.assembly import AssemblyError
from siftd.adapters.contract import DecodingAdapter
from siftd.domain import Source
from siftd.errors import UserInputError
from siftd.fetch import REGISTRY
from siftd.fetch.export_files import MalformedExport
from siftd.fetch.mirror import AdapterLock, write_entry

logger = logging.getLogger(__name__)


_SNAPSHOT_ADAPTERS = {module.NAME: DecodingAdapter(module) for module in (chatgpt_web, claude_web)}


def _snapshot_message_text(envelope: dict) -> dict[str, bool]:
    """Validate the active transcript and identify which messages carry authored text."""
    adapter = _SNAPSHOT_ADAPTERS[envelope["adapter"]]
    source = Source(kind="file", location=f"{envelope['id']}.json")
    try:
        result = adapter.assemble(source, units=adapter.read_envelope(envelope))
    except (AssemblyError, OverflowError, TypeError, ValueError) as exc:
        raise ValueError(f"snapshot could not be decoded: {exc}") from exc
    if not result.conversations:
        raise ValueError("snapshot decodes to no conversation")
    # Unsupported but well-formed content (such as image pointers) can still
    # have a usable turn. Malformed fields can turn that same turn into an
    # empty placeholder, even when assembly produced a conversation.
    for _, reason in result.ledger.reasons:
        if reason.endswith((":invalid", ":null", ":missing")) or reason == "content:part:unknown":
            raise ValueError(f"snapshot contains a malformed record ({reason})")

    conversation, = result.conversations
    messages = chain(conversation.preamble, conversation.prompts, *(p.responses for p in conversation.prompts))
    return {
        msg.external_id: any(block.block_type == "text" and block.content.get("text") for block in msg.content)
        for msg in messages if msg.external_id is not None
    }


def _validate_snapshot(envelope: dict, previous: dict | None) -> None:
    """Keep a text-bearing message from being overwritten by an empty placeholder."""
    incoming = _snapshot_message_text(envelope)
    blank_ids = [identity for identity, has_text in incoming.items() if not has_text]
    if previous is None or not blank_ids:
        return
    try:
        prior = _snapshot_message_text(previous)
    except ValueError:
        return  # A valid export can repair a mirror saved by an older importer.
    for identity in blank_ids:
        if prior.get(identity):
            raise ValueError(f"snapshot message {identity!r} lost its text")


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


def _import_matches(path: Path, matches: list, failures: list[str]) -> int:
    if not matches:
        if failures:
            raise UserInputError(f"Could not read import {path}: {'; '.join(failures)}")
        raise UserInputError(
            f"Unrecognized import {path}; expected a supported conversation export "
            "(for example conversations.json or a ZIP containing one)."
        )

    count = 0
    for module in matches:
        try:
            with AdapterLock(module.NAME):
                for entry in module.explode(path):
                    try:
                        count += write_entry(entry, module.KIND, validate_snapshot=_validate_snapshot)
                    except Exception as exc:
                        failures.append(f"{module.NAME} entry {entry.id!r}: {exc}")
        except MalformedExport as exc:
            failures.extend(exc.issues)
        except Exception as exc:
            failures.append(f"{module.NAME}: {exc}")
    if failures:
        detail = "; ".join(dict.fromkeys(failures))
        raise UserInputError(f"Partially imported {path}; valid entries were kept. {detail}")
    return count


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
