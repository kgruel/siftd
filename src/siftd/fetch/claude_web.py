"""Import channel for official Claude conversation exports; pull is out of scope."""

from __future__ import annotations

import json
import re
import zipfile
import zlib
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import cast

from siftd.dateparse import to_utc
from siftd.fetch.mirror import MirrorEntry, validate_component

NAME = "claude_web"
KIND = "snapshot"


def _supported_member(name: str) -> bool:
    filename = PurePosixPath(name).name
    return filename == "conversations.json" or bool(
        re.fullmatch(r"conversations-\d+\.json", filename)
    )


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


def _read_payload(raw: bytes | str) -> object | None:
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
        return None
    return payload if _valid_payload(payload) else None


def _zip_has_export(path: Path) -> bool:
    if not zipfile.is_zipfile(path):
        return False
    try:
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name.endswith("/") or not _supported_member(name):
                    continue
                try:
                    if _read_payload(archive.read(name)) is not None:
                        return True
                except (OSError, RuntimeError, zipfile.BadZipFile, KeyError, zlib.error):
                    # A broken split member must not hide a later valid export member.
                    continue
    except (OSError, zipfile.BadZipFile):
        return False
    return False


def sniff(path: Path) -> bool:
    """Claim a named Claude export only when its provider payload also matches."""
    if path.suffix.lower() == ".zip":
        return _zip_has_export(path)
    if not _supported_member(path.name) or not path.is_file():
        return False
    try:
        return _read_payload(path.read_text(encoding="utf-8")) is not None
    except (OSError, UnicodeDecodeError):
        return False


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


def _decode_member(raw: bytes, *, name: str) -> tuple[list[MirrorEntry], list[str]]:
    payload = _read_payload(raw)
    if payload is None:
        return [], [f"{name}: invalid Claude conversation payload"]
    return _decode(payload, source=name)


def explode(path: Path) -> Iterable[MirrorEntry]:
    """Decode valid conversations; report malformed entries with source provenance."""
    if path.suffix.lower() == ".zip":
        entries: list[MirrorEntry] = []
        malformed: list[str] = []
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name.endswith("/") or not _supported_member(name):
                    continue
                try:
                    decoded, failures = _decode_member(archive.read(name), name=name)
                    entries.extend(decoded)
                    malformed.extend(failures)
                except (
                    OSError,
                    RuntimeError,
                    TypeError,
                    ValueError,
                    OverflowError,
                    zipfile.BadZipFile,
                    KeyError,
                    zlib.error,
                ) as exc:
                    malformed.append(f"{name}: {exc}")
        yield from entries
        if malformed:
            raise ValueError("Malformed supported Claude export member(s): " + "; ".join(malformed))
        return

    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Could not read Claude export {path.name}: {exc}") from exc
    payload = _read_payload(raw)
    if payload is None:
        raise ValueError("Claude export must contain conversation objects with uuid and chat_messages")
    entries, failures = _decode(payload, source=path.name)
    yield from entries
    if failures:
        raise ValueError("Malformed Claude export entry(s): " + "; ".join(failures))
