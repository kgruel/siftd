"""Import channel for official ChatGPT conversation exports; pull is out of scope."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC
from pathlib import Path

from siftd.dateparse import to_utc
from siftd.fetch.export_files import export_entries, sniff_conversations
from siftd.fetch.mirror import MirrorEntry, validate_component

NAME = "chatgpt_web"
KIND = "snapshot"


def sniff(path: Path) -> bool:
    return sniff_conversations(path, NAME)


def explode(path: Path) -> Iterable[MirrorEntry]:
    return export_entries(path, NAME, _decode)


def _normalize_timestamp(value: object) -> str:
    """Validate and normalize a ChatGPT epoch or ISO timestamp to UTC."""
    from datetime import datetime

    if isinstance(value, bool):
        raise ValueError("update_time must be epoch seconds or an ISO 8601 timestamp")
    if isinstance(value, (int, float)):
        value = datetime.fromtimestamp(value, UTC).isoformat()
    if not isinstance(value, str):
        raise ValueError("update_time must be epoch seconds or an ISO 8601 timestamp")
    return to_utc(value).isoformat()


def _decode(conversation: dict) -> MirrorEntry:
    identity = validate_component(conversation["id"], label="conversation id")
    updated = conversation.get("update_time")
    if updated is None:
        updated = conversation.get("create_time")
    when = _normalize_timestamp(0 if updated is None else updated)
    return MirrorEntry(NAME, identity, when, "export", conversation)
