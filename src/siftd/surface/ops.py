"""``faces.Op`` and ``faces.Faces`` declarations for siftd's shared command/query surface.

Every shared operation (``query``, ``show``, ``search``, ``stats``, ``tag``,
``export``, ``capture``, ``erase``, ``rebuild``, ``config``) is declared once
here and projected onto CLI, HTTP, and MCP without duplicating parameter tables.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from faces import Faces, Failure, Unavailable

from siftd.index import IndexBusyError, IndexUnavailableError


@dataclass(frozen=True)
class CallContext:
    """Host context injected via :class:`faces.Caller` (never exposed on any wire)."""

    index_path: Path
    vault_dir: Path
    annotations_dir: Path
    vectors_dir: Path
    legacy_db: Path | None = None
    owner: str | None = None
    actor: str = "local"
    device: str = "local"


def translate_error(exc: Exception) -> Failure | None:
    """Translate domain exceptions into :class:`faces.Failure`."""
    if isinstance(exc, IndexBusyError):
        return Unavailable("index is busy; retry shortly", retry_after=1)
    if isinstance(exc, IndexUnavailableError):
        return Unavailable(str(exc))
    return None


def build_faces() -> Faces:
    """Construct the siftd :class:`faces.Faces` catalog (populated in Stage 1 ``surface``)."""
    return Faces(name="siftd", ops=(), translate=translate_error)
