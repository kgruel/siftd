"""Import channel for official ChatGPT conversation exports; pull is out of scope."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC
from pathlib import Path
from typing import cast

from siftd.dateparse import to_utc
from siftd.fetch.export_files import iter_payloads, supported_member
from siftd.fetch.mirror import MirrorEntry, validate_component

NAME = "chatgpt_web"
KIND = "snapshot"


def _valid_payload(payload: object) -> bool:
    """Recognize a non-empty export collection, not merely its filename."""
    if isinstance(payload, dict):
        rows: list[object] = [payload]
    elif isinstance(payload, list) and payload:
        rows = payload
    else:
        return False

    for row in rows:
        if not isinstance(row, dict):
            continue
        conversation = cast(dict[str, object], row)
        conversation_id = conversation.get("id")
        if (
            isinstance(conversation_id, str)
            and conversation_id
            and isinstance(conversation.get("mapping"), dict)
        ):
            return True
    return False


def sniff(path: Path) -> bool:
    """Claim a named ChatGPT export only when its provider payload matches."""
    if path.suffix.lower() != ".zip" and not supported_member(path.name):
        return False
    return any(error is None and _valid_payload(payload) for _, payload, error in iter_payloads(path))


def explode(path: Path) -> Iterable[MirrorEntry]:
    """Decode valid conversations and report failures by source member name."""
    malformed: list[str] = []
    for name, payload, error in iter_payloads(path):
        if error is not None:
            malformed.append(f"{name}: {error}")
        elif not _valid_payload(payload):
            malformed.append(f"{name}: invalid ChatGPT conversation payload")
        else:
            entries, failures = _decode(payload, source=name)
            yield from entries
            malformed.extend(failures)
    if malformed:
        raise ValueError("Malformed ChatGPT export entry(s): " + "; ".join(malformed))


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


def _decode(rows: object, *, source: str) -> tuple[list[MirrorEntry], list[str]]:
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise ValueError("ChatGPT export must contain a conversation list")

    entries: list[MirrorEntry] = []
    failures: list[str] = []
    for index, row in enumerate(rows):
        try:
            if not isinstance(row, dict):
                raise ValueError("conversation must contain an id and mapping")
            conversation = cast(dict[str, object], row)
            if not isinstance(conversation.get("mapping"), dict):
                raise ValueError("conversation must contain an id and mapping")
            cid = conversation.get("id")
            if not isinstance(cid, str) or not cid:
                raise ValueError("conversation id must be a non-empty string")
            validate_component(cid, label="conversation id")
            updated = conversation.get("update_time")
            if updated is None:
                updated = conversation.get("create_time")
            if updated is None:
                updated = 0
            when = _normalize_timestamp(updated)
            entries.append(MirrorEntry(NAME, cid, when, "export", conversation))
        except (OSError, OverflowError, TypeError, ValueError) as exc:
            failures.append(f"{source}: conversation {index}: {exc}")
    return entries, failures
