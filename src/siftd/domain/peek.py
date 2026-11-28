"""Shared peek types used by adapters and the peek module."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from siftd.domain.models import SessionModelUsage


def cache_inclusive_input_tokens(
    source: str | None, native: int | None, attributes: Mapping[str, str | int],
) -> int | None:
    """Known input for a live response, using storage.sql_helpers.true_input_sql's convention."""
    def cache_count(key: str) -> int:
        try:
            return int(attributes.get(key) or 0)
        except (ValueError, TypeError):
            return 0

    reads = cache_count("cache_read_input_tokens")
    writes = cache_count("cache_creation_input_tokens")
    if native is None and not (reads or writes):
        return None
    inputs = native or 0
    if source == "anthropic" or inputs < reads:
        inputs += reads
    return inputs + writes


@dataclass
class PeekToolCall:
    """Tool call detail for peek narrative rendering.

    external_id (when surfaced by the adapter) is the tool_use id from the
    harness JSONL — useful for matching live tool calls before ingest. The
    internal events.id ULID does not exist for live sessions.
    """

    tool_name: str
    count: int = 1
    input: str | None = None
    result: str | None = None
    status: str = "success"
    external_id: str | None = None


@dataclass
class PeekNarrativeBlock:
    """A single block in a peek assistant narrative."""

    block_type: str
    content: str | None = None
    tool_calls: list[PeekToolCall] = field(default_factory=list)


@dataclass
class PeekScanResult:
    """Lightweight metadata from scanning a session file.

    attributes is the polymorphic enrichment channel (mirrors the domain
    attributes convention): adapter-specific metadata such as subagent
    identity (agent_name/agent_type/spawn_depth) rides here rather than
    growing dedicated fields.
    """

    session_id: str
    workspace_path: str | None = None
    model: str | None = None
    exchange_count: int = 0
    started_at: str | None = None
    last_activity_at: str | None = None
    parent_session_id: str | None = None
    attributes: dict[str, str] = field(default_factory=dict)
    session_usage: list[SessionModelUsage] = field(default_factory=list, kw_only=True)


@dataclass
class PeekExchange:
    """A single user→assistant exchange for detail view.

    External IDs (prompt_external_id, response_external_ids, tool_use_ids)
    are the harness-level identifiers from the live session log. Internal
    ULIDs do not exist pre-ingest; consumers needing internal ids must
    wait until the session is ingested and use Phase 4's get_event API.
    """

    timestamp: str | None = None
    prompt_text: str | None = None
    response_text: str | None = None
    tool_calls: list[tuple[str, int]] = field(default_factory=list)
    narrative: list[PeekNarrativeBlock] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    prompt_external_id: str | None = None
    response_external_ids: list[str] = field(default_factory=list)
    tool_use_ids: list[str] = field(default_factory=list)
    # The exchange of responses that precede the first prompt: no prompt, and,
    # when the session continues another, what it continues, spelled
    # ``<parent external id> (<kind>)`` (peek never reads the database, so an
    # unresolved parent is the only spelling it has).
    preamble: bool = False
    continued_from: str | None = None
    cache_inclusive_input_tokens: int | None = None


@dataclass
class SessionInfo:
    """Session metadata for list display.

    started_at is the scan's in-file first timestamp (ISO string) — already
    extracted by every peek_scan into PeekScanResult; carried here so list
    consumers can show session age without a second file read.
    """

    session_id: str
    file_path: Path
    workspace_path: str | None = None
    workspace_name: str | None = None
    branch: str | None = None
    model: str | None = None
    last_activity: float = 0.0
    exchange_count: int = 0
    preview_available: bool = True
    adapter_name: str | None = None
    parent_session_id: str | None = None
    started_at: str | None = None
    attributes: dict[str, str] = field(default_factory=dict)
    session_usage: list[SessionModelUsage] = field(default_factory=list, kw_only=True)


@dataclass
class SessionDetail:
    """Full session detail for detail view."""

    info: SessionInfo
    started_at: str | None = None
    exchanges: list[PeekExchange] = field(default_factory=list)
