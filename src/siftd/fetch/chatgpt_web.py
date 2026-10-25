"""Import channel for official ChatGPT conversation exports; pull is out of scope."""

from __future__ import annotations

import json
import re
import zipfile
import zlib
from collections.abc import Iterable
from datetime import UTC
from pathlib import Path
from typing import cast

from siftd.dateparse import to_utc
from siftd.fetch.mirror import MirrorEntry, validate_component

NAME = "chatgpt_web"
KIND = "snapshot"


def _supported_member(name: str) -> bool:
    filename = Path(name).name
    return filename == "conversations.json" or bool(re.fullmatch(r"conversations-\d+\.json", filename))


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


def _read_payload(raw: bytes | str) -> object | None:
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError):
        return None
    return payload if _valid_payload(payload) else None


def sniff(path: Path) -> bool:
    if path.suffix.lower() == ".zip":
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
                        # One damaged member must not hide a later valid split part.
                        continue
        except (OSError, zipfile.BadZipFile):
            return False
        return False

    if not _supported_member(path.name) or not path.is_file():
        return False
    try:
        return _read_payload(path.read_text()) is not None
    except (OSError, UnicodeDecodeError):
        return False


def explode(path: Path) -> Iterable[MirrorEntry]:
    """Decode valid parts and report malformed supported members by archive name."""
    if path.suffix.lower() == ".zip":
        entries: list[MirrorEntry] = []
        malformed: list[str] = []
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name.endswith("/") or not _supported_member(name):
                    continue
                try:
                    payload = _read_payload(archive.read(name))
                    if payload is None:
                        malformed.append(f"{name}: invalid ChatGPT conversation payload")
                        continue
                    decoded, entry_failures = _decode(payload, source=name)
                    entries.extend(decoded)
                    malformed.extend(entry_failures)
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
            raise ValueError("Malformed supported ChatGPT export member(s): " + "; ".join(malformed))
        return

    try:
        payload = _read_payload(path.read_text())
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Could not read ChatGPT export {path.name}: {exc}") from exc
    if payload is None:
        raise ValueError("ChatGPT export must contain conversation objects with ids and mappings")
    entries, failures = _decode(payload, source=path.name)
    yield from entries
    if failures:
        raise ValueError("Malformed ChatGPT export entry(s): " + "; ".join(failures))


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
