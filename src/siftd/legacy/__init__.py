"""Legacy v16 ``siftd.db`` read-only decoder contract."""

from __future__ import annotations

from siftd.legacy.reader import LegacySession, LegacyTag, read_legacy_db

__all__ = [
    "LegacySession",
    "LegacyTag",
    "read_legacy_db",
]
