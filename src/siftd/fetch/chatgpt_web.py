"""Import channel for official ChatGPT conversation exports; pull is out of scope."""

from __future__ import annotations

import json
import re
import zipfile
from collections.abc import Iterable
from datetime import UTC
from pathlib import Path

from siftd.fetch.mirror import MirrorEntry

NAME = "chatgpt_web"
KIND = "snapshot"


def sniff(path: Path) -> bool:
    return (
        path.name == "conversations.json"
        or bool(re.fullmatch(r"conversations-\d+\.json", path.name))
        or (path.suffix.lower() == ".zip" and zipfile.is_zipfile(path))
    )


def explode(path: Path) -> Iterable[MirrorEntry]:
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                if Path(name).name == "conversations.json" or re.fullmatch(r"conversations-\d+\.json", Path(name).name):
                    yield from _decode(json.loads(z.read(name)))
    else:
        yield from _decode(json.loads(path.read_text()))


def _decode(rows):
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise ValueError("ChatGPT export must contain a conversation list")
    for row in rows:
        cid = row.get("id")
        if not isinstance(cid, str):
            continue
        updated = row.get("update_time") or row.get("create_time") or 0
        from datetime import datetime

        when = (
            datetime.fromtimestamp(float(updated), UTC).isoformat()
            if isinstance(updated, (int, float))
            else str(updated)
        )
        yield MirrorEntry(NAME, cid, when, "export", row)
