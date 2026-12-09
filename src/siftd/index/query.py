"""Read-only query boundary over the disposable SQLite index.

Every owner-scoped function takes ``owner: str | None = None`` and enforces
``session_owners`` filtering when ``owner`` is set (matching the single-door
contract enforced by ``serve/auth.py`` and ``tests/architecture/``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


class IndexBusyError(Exception):
    """Raised when SQLite reports busy/locked beyond ``busy_timeout``."""


class IndexUnavailableError(Exception):
    """Raised when the index database does not exist or is unreadable."""


def resolve_session_id(
    index_path: Path,
    ref_or_id: str,
    *,
    owner: str | None = None,
) -> str | None:
    """Resolve a session ID, canonical ref, legacy ULID alias, or unique prefix to ``sessions.id``."""
    raise NotImplementedError("Stage 1 index worker")


def get_health(index_path: Path, *, include_counts: bool = True) -> dict[str, Any]:
    """Health summary for ``GET /api/v1/health``."""
    raise NotImplementedError("Stage 1 index worker")


def list_conversations(
    index_path: Path,
    *,
    owner: str | None = None,
    n: int = 50,
    workspace: str | None = None,
    model: str | None = None,
    harness: str | None = None,
    tag: str | None = None,
    since: str | None = None,
    before: str | None = None,
    search: str | None = None,
    visible: frozenset[str] = frozenset(),
    omit: frozenset[str] = frozenset(),
    fields: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Conversation listing backing ``GET /api/v1/conversations``, CLI ``query``, and MCP."""
    raise NotImplementedError("Stage 1 index worker")


def get_conversation_detail(
    index_path: Path,
    session_id: str,
    *,
    owner: str | None = None,
    include_thinking: bool = False,
    include_tool_content: bool = False,
    visible: frozenset[str] = frozenset(),
    anchor: str | None = None,
    anchor_value: str | None = None,
    window_start: int | None = None,
    window_end: int | None = None,
) -> dict[str, Any] | None:
    """Conversation detail backing ``GET /api/v1/conversations/{id}`` and CLI ``show``."""
    raise NotImplementedError("Stage 1 index worker")


def get_event_detail(
    index_path: Path,
    event_id: str,
    *,
    owner: str | None = None,
    neighbors: bool = False,
) -> dict[str, Any] | None:
    """Single event detail backing ``GET /api/v1/events/{id}``."""
    raise NotImplementedError("Stage 1 index worker")


def search_index(
    index_path: Path,
    q: str,
    *,
    owner: str | None = None,
    vectors_dir: Path | None = None,
    mode: str = "auto",
    view: str = "conversations",
    n: int = 20,
    workspace: str | None = None,
    model: str | None = None,
    harness: str | None = None,
    tag: str | None = None,
    since: str | None = None,
    before: str | None = None,
    log: bool = True,
) -> dict[str, Any]:
    """Hybrid FTS5 + vector search (via ``ftsvec.search``) backing ``GET /api/v1/search``."""
    raise NotImplementedError("Stage 1 index worker")


def get_stats(index_path: Path, *, owner: str | None = None) -> dict[str, Any]:
    """Archive statistics backing ``GET /api/v1/stats`` and CLI ``stats``."""
    raise NotImplementedError("Stage 1 index worker")


def get_stats_economy(
    index_path: Path,
    *,
    owner: str | None = None,
    model: str | None = None,
    workspace_id: str | None = None,
) -> dict[str, Any]:
    """Archive economy breakdown backing ``GET /api/v1/stats/economy``."""
    raise NotImplementedError("Stage 1 index worker")


def get_atlas(index_path: Path, *, owner: str | None = None) -> dict[str, Any]:
    """Atlas survey payload backing ``GET /api/v1/atlas``."""
    raise NotImplementedError("Stage 1 index worker")


def get_related(
    index_path: Path,
    session_id: str,
    *,
    owner: str | None = None,
    n: int = 12,
    kin: str = "include",
) -> dict[str, Any] | None:
    """Semantic neighbours backing ``GET /api/v1/conversations/{id}/related``."""
    raise NotImplementedError("Stage 1 index worker")


def get_conversation_files(
    index_path: Path,
    session_id: str,
    *,
    owner: str | None = None,
) -> dict[str, Any] | None:
    """Touched files and shared sessions backing ``GET /api/v1/conversations/{id}/files``."""
    raise NotImplementedError("Stage 1 index worker")


def list_tags(
    index_path: Path,
    *,
    owner: str | None = None,
    since: str | None = None,
    before: str | None = None,
    visible: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Tag listing & activity backing ``GET /api/v1/tags``."""
    raise NotImplementedError("Stage 1 index worker")


def list_workspaces(
    index_path: Path,
    *,
    owner: str | None = None,
    n: int = 10000,
) -> dict[str, Any]:
    """Workspace listing backing ``GET /api/v1/workspaces``."""
    raise NotImplementedError("Stage 1 index worker")


def get_workspace_detail(
    index_path: Path,
    workspace_id: str,
    *,
    owner: str | None = None,
) -> dict[str, Any] | None:
    """Workspace detail backing ``GET /api/v1/workspaces/{id}``."""
    raise NotImplementedError("Stage 1 index worker")
