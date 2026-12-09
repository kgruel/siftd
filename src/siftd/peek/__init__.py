"""Live session introspection (bypasses the disposable index).

Uses ONLY the public ``harnesslog`` API (``discover``, ``open_file``,
``assemble``, ``Follower``, ``Cursor``, ``harnesslog.decoders.HARNESSES``) —
zero internal decoder imports (enforced by ``tests/architecture/``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from harnesslog import Cursor, Harness


@dataclass(frozen=True)
class LiveSession:
    """Summary of one live/recent session file discovered on disk."""

    session_id: str
    canonical_ref: str
    harness: str
    path: Path
    mtime: float
    workspace_path: str | None = None
    model: str | None = None
    branch: str | None = None
    turns: int = 0


@dataclass(frozen=True)
class FollowTurn:
    """One live turn projected from :class:`harnesslog.Follower` records."""

    role: str  # 'user' | 'assistant'
    timestamp: str | None
    text: str | None
    tool_calls: tuple[tuple[str, int], ...] = ()
    input_tokens: int = 0
    output_tokens: int = 0


def list_live_sessions(
    *,
    harnesses: tuple[Harness, ...] | None = None,
    limit: int = 20,
) -> list[LiveSession]:
    """Discover and summarize active/recent session files directly from harness roots."""
    raise NotImplementedError("Stage 1 surface worker")


def follow_live_session(
    harness: Harness,
    path: Path,
    *,
    on_turn: Callable[[FollowTurn], None],
    from_end: bool = False,
    cursor: Cursor | None = None,
    poll_interval: float = 0.5,
    timeout: float | None = None,
) -> Cursor:
    """Tail ``path`` using :class:`harnesslog.Follower`, stopping cleanly on deletion or timeout."""
    raise NotImplementedError("Stage 1 surface worker")
