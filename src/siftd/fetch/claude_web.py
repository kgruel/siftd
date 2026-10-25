"""Import channel for official Claude conversation exports; pull is out of scope."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import cast

from siftd.dateparse import to_utc
from siftd.fetch.export_files import iter_payloads, supported_member
from siftd.fetch.mirror import MirrorEntry, validate_component

NAME = "claude_web"
KIND = "snapshot"


def _conversation_shape(value: object) -> bool:
    """Match Claude's UUID/chat_messages shape, not ChatGPT's id/mapping tree."""
    if not isinstance(value, dict):
        return False
    conversation = cast(dict[str, object], value)
    identity = conversation.get("uuid")
    messages = conversation.get("chat_messages")
    if not isinstance(identity, str) or not identity or not isinstance(messages, list):
        return False
    for raw_message in cast(list[object], messages):
        if not isinstance(raw_message, dict):
            continue
        message = cast(dict[str, object], raw_message)
        sender = message.get("sender")
        if isinstance(sender, str) and sender in {"human", "assistant"}:
            return True
    return False


def _rows(payload: object) -> list[object]:
    if isinstance(payload, dict):
        return [cast(dict[str, object], payload)]
    if isinstance(payload, list):
        return cast(list[object], payload)
    return []


def _valid_payload(payload: object) -> bool:
    return any(_conversation_shape(row) for row in _rows(payload))


def sniff(path: Path) -> bool:
    """Claim a named Claude export only when its provider payload matches."""
    if path.suffix.lower() != ".zip" and not supported_member(path.name):
        return False
    return any(error is None and _valid_payload(payload) for _, payload, error in iter_payloads(path))


def _normalize_timestamp(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("updated_at or created_at must be an ISO 8601 timestamp")
    return to_utc(value).isoformat()


def _decode(payload: object, *, source: str) -> tuple[list[MirrorEntry], list[str]]:
    rows = _rows(payload)
    if not rows:
        raise ValueError("Claude export must contain conversation objects")

    entries: list[MirrorEntry] = []
    failures: list[str] = []
    for index, row in enumerate(rows):
        try:
            if not _conversation_shape(row):
                raise ValueError("conversation must contain uuid and Claude chat_messages")
            conversation = cast(dict[str, object], row)
            identity = conversation["uuid"]
            assert isinstance(identity, str)
            validate_component(identity, label="conversation id")
            updated = conversation.get("updated_at") or conversation.get("created_at")
            entries.append(
                MirrorEntry(
                    NAME,
                    identity,
                    _normalize_timestamp(updated),
                    "export",
                    conversation,
                )
            )
        except (OSError, OverflowError, TypeError, ValueError) as exc:
            failures.append(f"{source}: conversation {index}: {exc}")
    return entries, failures


def explode(path: Path) -> Iterable[MirrorEntry]:
    """Decode valid conversations and report failures by source member name."""
    malformed: list[str] = []
    for name, payload, error in iter_payloads(path):
        if error is not None:
            malformed.append(f"{name}: {error}")
        elif not _valid_payload(payload):
            malformed.append(f"{name}: invalid Claude conversation payload")
        else:
            entries, failures = _decode(payload, source=name)
            yield from entries
            malformed.extend(failures)
    if malformed:
        raise ValueError("Malformed Claude export entry(s): " + "; ".join(malformed))
