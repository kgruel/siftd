"""Import channel for official ChatGPT conversation exports; pull is out of scope."""

from __future__ import annotations

import json
import re
import zipfile
from collections.abc import Iterable
from datetime import UTC
from pathlib import Path
from typing import cast

from siftd.fetch.mirror import MirrorEntry

NAME = "chatgpt_web"
KIND = "snapshot"


def _supported_member(name: str) -> bool:
    filename = Path(name).name
    return filename == "conversations.json" or bool(re.fullmatch(r"conversations-\d+\.json", filename))


def _valid_payload(payload: object) -> bool:
    """Recognize the export's collection shape, not merely its filename."""
    if isinstance(payload, dict):
        rows: list[object] = [payload]
    elif isinstance(payload, list):
        rows = payload
    else:
        return False

    for row in rows:
        if not isinstance(row, dict):
            return False
        conversation = cast(dict[str, object], row)
        conversation_id = conversation.get("id")
        if not isinstance(conversation_id, str) or not conversation_id:
            return False
        if not isinstance(conversation.get("mapping"), dict):
            return False
    return True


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
                return any(
                    _supported_member(name)
                    and _read_payload(archive.read(name)) is not None
                    for name in archive.namelist()
                    if not name.endswith("/")
                )
        except (OSError, zipfile.BadZipFile, KeyError):
            return False

    if not _supported_member(path.name) or not path.is_file():
        return False
    try:
        return _read_payload(path.read_text()) is not None
    except (OSError, UnicodeDecodeError):
        return False


def explode(path: Path) -> Iterable[MirrorEntry]:
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if not name.endswith("/") and _supported_member(name):
                    payload = _read_payload(archive.read(name))
                    if payload is not None:
                        yield from _decode(payload)
    else:
        payload = _read_payload(path.read_text())
        if payload is None:
            raise ValueError("ChatGPT export must contain conversation objects with ids and mappings")
        yield from _decode(payload)


def _decode(rows):
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise ValueError("ChatGPT export must contain a conversation list")
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("mapping"), dict):
            raise ValueError("ChatGPT export conversation must contain an id and mapping")
        cid = row.get("id")
        if not isinstance(cid, str) or not cid:
            raise ValueError("ChatGPT export conversation id must be a non-empty string")
        updated = row.get("update_time") or row.get("create_time") or 0
        from datetime import datetime

        when = (
            datetime.fromtimestamp(float(updated), UTC).isoformat()
            if isinstance(updated, (int, float))
            else str(updated)
        )
        yield MirrorEntry(NAME, cid, when, "export", row)
