"""Import channel for official Claude conversation exports; pull is out of scope."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from siftd.dateparse import to_utc
from siftd.fetch.export_files import export_entries, sniff_conversations
from siftd.fetch.mirror import MirrorEntry, validate_component

NAME = "claude_web"
KIND = "snapshot"


def sniff(path: Path) -> bool:
    return sniff_conversations(path, NAME)


def explode(path: Path) -> Iterable[MirrorEntry]:
    return export_entries(path, NAME, _decode)


def _normalize_timestamp(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("updated_at or created_at must be an ISO 8601 timestamp")
    return to_utc(value).isoformat()


def _decode(conversation: dict) -> MirrorEntry:
    identity = validate_component(conversation["uuid"], label="conversation id")
    updated = conversation.get("updated_at") or conversation.get("created_at")
    return MirrorEntry(NAME, identity, _normalize_timestamp(updated), "export", conversation)
