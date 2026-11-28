"""Iterate JSON payloads in conversation export files and ZIP members."""

from __future__ import annotations

import json
import re
import zipfile
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import cast

from siftd.errors import UserInputError
from siftd.fetch.mirror import MirrorEntry


class MalformedExport(UserInputError):
    """Individual row or member diagnostics collected while yielding valid siblings."""

    def __init__(self, issues: list[str]):
        self.issues = issues
        super().__init__("; ".join(issues))


def supported_member(name: str) -> bool:
    filename = Path(name).name
    return filename == "conversations.json" or bool(re.fullmatch(r"conversations-\d+\.json", filename))


def iter_payloads(path: Path) -> Iterator[tuple[str, object, str | None]]:
    """Yield (member name, payload, error), keeping later members after a failure.

    Provider shape checks and conversation decoding belong to the caller.
    """
    if path.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(path) as archive:
                for member in archive.infolist():
                    name = member.filename
                    if member.is_dir() or not supported_member(name):
                        continue
                    try:
                        payload = json.loads(archive.read(member))
                    except (
                        OSError, RuntimeError, ValueError, zipfile.BadZipFile, KeyError, zlib.error,
                    ) as exc:
                        yield name, None, str(exc)
                    else:
                        yield name, payload, None
        except (OSError, zipfile.BadZipFile) as exc:
            yield path.name, None, str(exc)
    else:
        try:
            payload = json.loads(path.read_bytes())
        except (OSError, ValueError) as exc:
            yield path.name, None, str(exc)
        else:
            yield path.name, payload, None


def _provider(value: object) -> str | None:
    if not isinstance(value, dict):
        return None
    row = cast(dict[str, object], value)
    if isinstance(row.get("id"), str) and row["id"] and isinstance(row.get("mapping"), dict):
        return "chatgpt_web"
    messages = row.get("chat_messages")
    if isinstance(row.get("uuid"), str) and row["uuid"] and isinstance(messages, list):
        if any(isinstance(m, dict) and m.get("sender") in ("human", "assistant") for m in cast(list, messages)):
            return "claude_web"
    return None


def _rows(payload: object) -> list:
    return payload if isinstance(payload, list) else [payload]


def sniff_conversations(path: Path, provider: str) -> bool:
    if path.suffix.lower() != ".zip" and not supported_member(path.name):
        return False
    return any(
        _provider(row) == provider
        for _, payload, error in iter_payloads(path) if error is None
        for row in _rows(payload)
    )


def export_entries(path: Path, provider: str, decode: Callable[[dict], MirrorEntry]) -> Iterator[MirrorEntry]:
    """Route each conversation to its owner and report malformed siblings with provenance."""
    failures = []
    for name, payload, error in iter_payloads(path):
        if error is not None:
            failures.append(f"{name}: {error}")
            continue
        rows = _rows(payload)
        owners = [_provider(row) for row in rows]
        if provider not in owners and any(owners):
            continue  # Another provider handles this member, including its malformed rows.
        reports_unclaimed = next((owner for owner in owners if owner is not None), provider) == provider
        if not rows:
            failures.append(f"{name}: empty conversation collection")
        for index, (row, owner) in enumerate(zip(rows, owners, strict=True)):
            if owner is None and reports_unclaimed:
                failures.append(f"{name}: conversation {index}: unrecognized conversation shape")
            elif owner == provider:
                try:
                    yield decode(row)
                except (OSError, OverflowError, TypeError, ValueError) as exc:
                    failures.append(f"{provider}: {name}: conversation {index}: {exc}")
    if failures:
        raise MalformedExport(failures)
