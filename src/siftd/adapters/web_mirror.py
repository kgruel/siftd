"""Shared discovery and value helpers for mirror-backed web adapters."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path

from siftd.adapters.sdk import discover_files
from siftd.dateparse import to_utc
from siftd.domain import Source
from siftd.paths import data_dir


def default_locations(name: str) -> list[str]:
    """Resolve the mirror location when called, respecting XDG overrides."""
    return [str(data_dir() / "mirror" / name)]


def discover(locations: Iterable[str | Path]) -> Iterator[Source]:
    return discover_files(locations, [], ["*.json"])


def can_handle(source: Source, name: str) -> bool:
    """Claim the envelope's adapter identity, independent of its directory."""
    if source.kind != "file" or source.as_path.suffix != ".json":
        return False
    try:
        envelope = json.loads(source.as_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(envelope, dict) and "siftd_mirror" in envelope and envelope.get("adapter") == name


def object_or_empty(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def timestamp(value: object, *, epoch: bool = False) -> str | None:
    """Normalize ISO timestamps, optionally accepting epoch seconds."""
    if epoch and isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            value = datetime.fromtimestamp(value, UTC).isoformat()
        except (OSError, OverflowError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    try:
        return to_utc(value).isoformat()
    except ValueError:
        return None
