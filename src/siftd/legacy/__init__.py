"""Read-only contract of the old release's files: the v16 ``siftd.db`` and its ``embeddings.db``, and the rows of the
former that ``siftd db import`` keeps (:mod:`siftd.legacy.rows`)."""

from __future__ import annotations

from siftd.legacy.reader import (
    LegacySession,
    LegacyTag,
    LegacyVectors,
    LegacyVectorsError,
    LegacyWatermark,
    open_legacy_vectors,
    read_legacy_db,
    read_legacy_watermark,
)

__all__ = [
    "LegacySession",
    "LegacyTag",
    "LegacyVectors",
    "LegacyVectorsError",
    "LegacyWatermark",
    "open_legacy_vectors",
    "read_legacy_db",
    "read_legacy_watermark",
]
