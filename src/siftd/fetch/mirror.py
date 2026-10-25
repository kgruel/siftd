"""Local mirror envelopes and deterministic write rules for acquired conversations."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path
from typing import Any

from siftd.paths import data_dir, state_dir


@dataclass(frozen=True)
class MirrorEntry:
    adapter: str
    id: str
    updated_at: str
    origin: str
    conversation: dict[str, Any]
    listing: dict[str, Any] | None = None
    account: str | None = None
    acquired_at: str | None = None

    def envelope(self) -> dict[str, Any]:
        from datetime import datetime

        return {
            "siftd_mirror": 1,
            "adapter": self.adapter,
            "id": self.id,
            "updated_at": self.updated_at,
            "origin": self.origin,
            "acquired_at": self.acquired_at or datetime.now(UTC).isoformat(),
            "account": self.account,
            "listing": self.listing,
            "conversation": self.conversation,
        }


def should_replace(incoming: dict, stored: dict) -> bool:
    ranks = {"export": 0, "takeout": 0, "api": 1}
    return incoming["updated_at"] > stored["updated_at"] or (
        incoming["updated_at"] == stored["updated_at"]
        and ranks.get(incoming["origin"], -1) > ranks.get(stored["origin"], -1)
    )


def write_snapshot(entry: MirrorEntry, root: Path | None = None) -> bool:
    root = root or data_dir() / "mirror"
    path = root / entry.adapter / f"{entry.id}.json"
    value = entry.envelope()
    if path.exists():
        old = json.loads(path.read_text())
        if not should_replace(value, old):
            return False
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(value, f, ensure_ascii=False, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return True


class AdapterLock:
    """Exclusive per-adapter acquisition lock in siftd's state directory."""

    def __init__(self, adapter: str):
        self.path = state_dir() / "fetch" / f"{adapter}.lock"
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open("a")
        fcntl.flock(self.file, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.file, fcntl.LOCK_UN)
        self.file.close()
