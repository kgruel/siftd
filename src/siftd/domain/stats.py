"""Statistics values and their portable JSON representation."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class TableCounts:
    """Row counts for core tables."""

    conversations: int
    prompts: int
    responses: int
    tool_calls: int
    harnesses: int
    workspaces: int
    tools: int
    models: int
    ingested_files: int


@dataclass
class HarnessInfo:
    """Harness metadata."""

    name: str
    source: str | None
    log_format: str | None


@dataclass
class WorkspaceStats:
    """Workspace with conversation count."""

    path: str
    conversation_count: int
    last_activity: str | None


@dataclass
class ToolStats:
    """Tool with usage count."""

    name: str
    usage_count: int


@dataclass
class HarnessCount:
    """Conversation count by harness."""

    name: str
    conversation_count: int


@dataclass
class TagStats:
    """Tag usage count."""

    name: str
    count: int


@dataclass(frozen=True)
class ConversationTokenCoverage:
    """Response counts for provider-reported input, output, and either direction."""
    responses: int = 0
    with_input: int = 0
    with_output: int = 0
    with_tokens: int = 0


@dataclass
class TokenCoverageByHarness:
    """Token coverage summary for a harness."""

    name: str
    responses: int
    with_tokens: int
    pct_with_tokens: float


@dataclass
class TokenCoverage:
    """Overall token coverage summary."""

    responses: int
    with_tokens: int
    pct_with_tokens: float
    by_harness: list[TokenCoverageByHarness]


@dataclass
class DatabaseStats:
    """Complete database statistics."""

    db_path: Path
    db_size_bytes: int
    counts: TableCounts
    harnesses: list[HarnessInfo]
    harness_counts: list[HarnessCount]
    top_workspaces: list[WorkspaceStats]
    models: list[str]
    top_tools: list[ToolStats]
    top_tags: list[TagStats]
    token_coverage: TokenCoverage
    activity_window: tuple[str | None, str | None]
    last_ingest_at: str | None


def serialize_stats(stats: DatabaseStats) -> dict[str, Any]:
    """Serialize DatabaseStats to a JSON-safe dict."""
    return {
        "db_path": str(stats.db_path),
        "db_size_bytes": stats.db_size_bytes,
        "counts": {
            "conversations": stats.counts.conversations,
            "prompts": stats.counts.prompts,
            "responses": stats.counts.responses,
            "tool_calls": stats.counts.tool_calls,
            "harnesses": stats.counts.harnesses,
            "workspaces": stats.counts.workspaces,
            "tools": stats.counts.tools,
            "models": stats.counts.models,
            "ingested_files": stats.counts.ingested_files,
        },
        "harnesses": [
            {"name": h.name, "source": h.source, "log_format": h.log_format}
            for h in stats.harnesses
        ],
        "harness_counts": [
            {"name": hc.name, "conversation_count": hc.conversation_count}
            for hc in stats.harness_counts
        ],
        "top_workspaces": [
            {
                "path": w.path,
                "conversation_count": w.conversation_count,
                "last_activity": w.last_activity,
            }
            for w in stats.top_workspaces
        ],
        "models": stats.models,
        "top_tools": [
            {"name": t.name, "usage_count": t.usage_count}
            for t in stats.top_tools
        ],
        "top_tags": [
            {"name": t.name, "count": t.count} for t in stats.top_tags
        ],
        "token_coverage": {
            "responses": stats.token_coverage.responses,
            "with_tokens": stats.token_coverage.with_tokens,
            "pct_with_tokens": stats.token_coverage.pct_with_tokens,
            "by_harness": [
                {
                    "name": h.name,
                    "responses": h.responses,
                    "with_tokens": h.with_tokens,
                    "pct_with_tokens": h.pct_with_tokens,
                }
                for h in stats.token_coverage.by_harness
            ],
        },
        "activity_window": list(stats.activity_window),
        "last_ingest_at": stats.last_ingest_at,
    }
