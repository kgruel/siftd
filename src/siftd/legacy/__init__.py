"""Legacy v16 ``siftd.db`` read-only decoder contract."""

from __future__ import annotations

from siftd.legacy.reader import LegacySession, LegacyTag, LegacyWatermark, read_legacy_db, read_legacy_watermark

__all__ = [
    "LegacySession",
    "LegacyTag",
    "LegacyWatermark",
    "read_legacy_db",
    "read_legacy_watermark",
]
