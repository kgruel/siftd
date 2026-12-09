"""Read-only v16 ``siftd.db`` decoder -> ``harnesslog.tree.Conversation`` models.

Reproduces exact pre-v13 NULL-``sequence`` fallback order (``ORDER BY sequence, timestamp, id``),
preserves retired harnesses (``gemini_cli``), carries ``conversation_owners``, legacy ULIDs,
``conversation_links``, ``conversation_model_usage``, and user tags so the legacy DB remains
a permanent read-only input to the disposable index.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from harnesslog.tree import Conversation


@dataclass(frozen=True)
class LegacyTag:
    """A user-applied tag imported from a legacy v16 database."""

    name: str
    applied_at: str


@dataclass(frozen=True)
class LegacySession:
    """One conversation decoded read-only from a legacy v16 ``siftd.db``."""

    legacy_id: str  # original 26-char ULID (kept in session_aliases)
    harness: str
    harness_source: str | None
    conversation: Conversation
    git_remote: str | None = None
    owners: tuple[str, ...] = ()
    user_tags: tuple[LegacyTag, ...] = ()
    derived_tags: tuple[str, ...] = ()
    event_legacy_ids: dict[tuple[str, int], str] = field(default_factory=dict)


def read_legacy_db(db_path: Path) -> Iterator[LegacySession]:
    """Stream all conversations from a v16 ``siftd.db`` opened strictly read-only (``mode=ro``)."""
    raise NotImplementedError("Stage 1 legacy worker")
