# API Reference

_Auto-generated from source code._

## Overview

The `siftd.api` module provides programmatic access to siftd functionality.
CLI commands are thin wrappers over these functions.

```python
from siftd import api
```

## Adapters

### Data Types

### AdapterInfo

Extended adapter information for display/reporting.

| Field | Type | Description |
|-------|------|-------------|
| `name` | `str` |  |
| `origin` | `str` |  |
| `locations` | `list[str]` |  |
| `source_path` | `Union[str, None]` |  |
| `entrypoint` | `Union[str, None]` |  |
| `tier` | `str` |  |
| `mirror_present` | `Union[bool, None]` |  |
| `mirror_files` | `Union[int, None]` |  |

### Functions

### list_adapters

List all discovered adapters from all sources.

```python
def list_adapters(*, dropin_path: Union[Path, None] = ...) -> list[AdapterInfo]
```

**Returns:** List of AdapterInfo for all discovered adapters.

### list_builtin_adapters

Return names of built-in adapters (for copy command).

```python
def list_builtin_adapters() -> list[str]
```

**Returns:** List of adapter names that can be copied.

## Doctor

### Data Types

### CheckInfo

Metadata about an available check.

| Field | Type | Description |
|-------|------|-------------|
| `name` | `str` |  |
| `description` | `str` |  |
| `has_fix` | `bool` |  |
| `requires_db` | `bool` |  |
| `requires_embed_db` | `bool` |  |
| `cost` | `Literal[fast, slow, deep]` |  |

### Finding

A single issue detected by a check.

| Field | Type | Description |
|-------|------|-------------|
| `check` | `str` | Check name that produced this finding (e.g., "ingest-pending"). |
| `severity` | `Literal[info, warning, error, hint]` | One of "info", "warning", "error", or "hint". |
| `message` | `str` | Human-readable description of the issue. |
| `fix_available` | `bool` | Whether a fix suggestion exists. |
| `fix_command` | `Union[str, None]` | CLI command to fix the issue (advisory only, not executed automatically). User must run this command manually. |
| `hint` | `Union[str, None]` | Remediation prose for an issue with no single command to run — shown the way ``fix_command`` is, never folded into ``message``. |
| `context` | `Union[dict, None]` | Optional structured data for programmatic consumers. |
| `target` | `Union[str, None]` | Optional row-scope identifier — when set, the finding refers to a specific entity (e.g., a conversation id) rather than the whole result set or DB. Used by the caveats producer registry to thread row-level annotations through dispatch into renderers. |
| `channel` | `Literal[text, json, both]` | Controls output-format visibility. "text" findings are excluded from --json output; "json" findings are excluded from text/TTY output; "both" (default) appears everywhere. |

### Functions

### list_checks

Return metadata about all available checks.

```python
def list_checks() -> list[CheckInfo]
```

### run_checks

Run health checks and return findings.

```python
def run_checks(*, checks: Union[list[str], None] = ..., db_path: Union[Path, None] = ..., embed_db_path: Union[Path, None] = ..., deep: bool = ..., fast: bool = ..., on_check_done: Union[object, None] = ...) -> list[Finding]
```

**Parameters:**

- `checks`: Specific check names to run, or None for all.
- `db_path`: Main database path. Uses default if not specified.
- `embed_db_path`: Embeddings database path. Uses default if not specified.
- `deep`: Include checks with cost="deep". Default False.

**Returns:** List of Finding objects from all checks.

**Raises:**

- `FileNotFoundError`: If the main database doesn't exist.
- `ValueError`: If a specified check name doesn't exist.

## Peek

### Data Types

### PeekExchange

A single user→assistant exchange for detail view.

| Field | Type | Description |
|-------|------|-------------|
| `timestamp` | `Union[str, None]` |  |
| `prompt_text` | `Union[str, None]` |  |
| `response_text` | `Union[str, None]` |  |
| `tool_calls` | `list[tuple[str, int]]` |  |
| `narrative` | `list[PeekNarrativeBlock]` |  |
| `input_tokens` | `int` |  |
| `output_tokens` | `int` |  |
| `prompt_external_id` | `Union[str, None]` |  |
| `response_external_ids` | `list[str]` |  |
| `tool_use_ids` | `list[str]` |  |
| `preamble` | `bool` |  |
| `continued_from` | `Union[str, None]` |  |
| `cache_inclusive_input_tokens` | `Union[int, None]` |  |

### SessionDetail

Full session detail for detail view.

| Field | Type | Description |
|-------|------|-------------|
| `info` | `SessionInfo` |  |
| `started_at` | `Union[str, None]` |  |
| `exchanges` | `list[PeekExchange]` |  |

### SessionInfo

Session metadata for list display.

| Field | Type | Description |
|-------|------|-------------|
| `session_id` | `str` |  |
| `file_path` | `Path` |  |
| `workspace_path` | `Union[str, None]` |  |
| `workspace_name` | `Union[str, None]` |  |
| `branch` | `Union[str, None]` |  |
| `model` | `Union[str, None]` |  |
| `last_activity` | `float` |  |
| `exchange_count` | `int` |  |
| `preview_available` | `bool` |  |
| `adapter_name` | `Union[str, None]` |  |
| `parent_session_id` | `Union[str, None]` |  |
| `started_at` | `Union[str, None]` |  |
| `attributes` | `dict[str, str]` |  |
| `session_usage` | `list[SessionModelUsage]` |  |

### Functions

### find_session_file

Find a session file by ID prefix match.

```python
def find_session_file(session_id_prefix: str) -> Union[Path, None]
```

**Returns:** Path to the matching file, or None if not found.

**Raises:**

- `AmbiguousSessionError`: If multiple files match the prefix.

### list_active_sessions

Discover active session files and extract lightweight metadata.

```python
def list_active_sessions(*, workspace: Union[str, None] = ..., branch: Union[str, None] = ..., threshold_seconds: int = ..., include_inactive: bool = ..., limit: Union[int, None] = ...) -> list[SessionInfo]
```

**Parameters:**

- `workspace`: Filter by workspace name substring.
- `branch`: Filter by worktree branch substring.
- `threshold_seconds`: Only include files modified within this many seconds. Default is 7200 (2 hours).
- `include_inactive`: If True, include all sessions regardless of mtime.

**Returns:** List of SessionInfo sorted by last_activity (most recent first).

### read_session_detail

Read session detail from a session file.

```python
def read_session_detail(path: Path, *, last_n: int = ..., include_thinking: bool = ...) -> Union[SessionDetail, None]
```

**Parameters:**

- `path`: Path to the session file.
- `last_n`: Number of most recent exchanges to include (minimum 1).

**Returns:** SessionDetail or None if the file can't be read.

### tail_session

Read and format the last N records of a session file.

```python
def tail_session(path: Path, *, lines: int = ..., raw: bool = ...) -> list[str]
```

**Parameters:**

- `path`: Path to the session file.
- `lines`: Number of records to return.

**Returns:** List of formatted strings — one per record.

## Conversations

### Data Types

### ConversationSummary

Summary row for conversation listing.

| Field | Type | Description |
|-------|------|-------------|
| `id` | `str` |  |
| `workspace_path` | `Union[str, None]` |  |
| `model` | `Union[str, None]` |  |
| `started_at` | `Union[str, None]` |  |
| `prompt_count` | `int` |  |
| `response_count` | `int` |  |
| `total_tokens` | `int` |  |
| `cost` | `Union[float, None]` |  |
| `tags` | `list[str]` |  |
| `owner` | `Union[str, None]` |  |
| `has_preamble` | `bool` |  |
| `external_id` | `Union[str, None]` |  |
| `parent_external_id` | `Union[str, None]` |  |
| `parent_id` | `Union[str, None]` |  |
| `agent_type` | `Union[str, None]` |  |
| `token_coverage` | `Union[ConversationTokenCoverage, None]` |  |
| `opening` | `Union[str, None]` |  |
| `harness` | `Union[str, None]` |  |
| `lineage` | `Union[ConversationLineage, None]` |  |
| `timing` | `Union[ConversationTiming, None]` |  |
| `economy` | `Union[ConversationEconomy, None]` |  |

### ConversationDetail

Full conversation with timeline.

| Field | Type | Description |
|-------|------|-------------|
| `id` | `str` |  |
| `workspace_path` | `Union[str, None]` |  |
| `model` | `Union[str, None]` |  |
| `started_at` | `Union[str, None]` |  |
| `total_input_tokens` | `int` |  |
| `total_output_tokens` | `int` |  |
| `turns` | `list[Turn]` |  |
| `tags` | `list[str]` |  |
| `cost` | `Union[float, None]` |  |
| `event_tags` | `dict[str, list[tuple[str, str]]]` |  |
| `block_tags` | `dict[str, list[tuple[str, str]]]` |  |
| `token_coverage` | `Union[ConversationTokenCoverage, None]` |  |
| `session_usage` | `list[SessionModelUsage]` |  |
| `turn_window` | `Union[tuple[int, int], None]` |  |
| `lineage` | `Union[ConversationLineage, None]` |  |
| `turn_metrics` | `Union[TurnMetrics, None]` |  |

### Exchange

One turn as a prompt-response pair (``prompt_text`` is None for the preamble turn).

| Field | Type | Description |
|-------|------|-------------|
| `timestamp` | `Union[str, None]` |  |
| `prompt_text` | `Union[str, None]` |  |
| `response_text` | `Union[str, None]` |  |
| `input_tokens` | `int` |  |
| `output_tokens` | `int` |  |
| `tool_calls` | `list[ToolCallSummary]` |  |

### NarrativeBlock

A single block in the response narrative.

| Field | Type | Description |
|-------|------|-------------|
| `block_type` | `str` |  |
| `content` | `Union[str, None]` |  |
| `tool_calls` | `list[ToolCallDetail]` |  |
| `event_id` | `Union[str, None]` |  |
| `block_id` | `Union[str, None]` |  |

### ToolCallDetail

Tool call with optional input/result for --tools mode.

| Field | Type | Description |
|-------|------|-------------|
| `tool_name` | `str` |  |
| `status` | `str` |  |
| `count` | `int` |  |
| `input` | `Union[str, None]` |  |
| `result` | `Union[str, None]` |  |
| `tool_call_id` | `Union[str, None]` |  |
| `member_ids` | `list[str]` |  |

### ToolCallSummary

Collapsed tool call for timeline display.

| Field | Type | Description |
|-------|------|-------------|
| `tool_name` | `str` |  |
| `status` | `str` |  |
| `count` | `int` |  |

### Turn

One turn: an optional prompt and the full response narrative that followed it.

| Field | Type | Description |
|-------|------|-------------|
| `timestamp` | `Union[str, None]` |  |
| `prompt_text` | `Union[str, None]` |  |
| `total_input_tokens` | `int` |  |
| `total_output_tokens` | `int` |  |
| `narrative` | `list[NarrativeBlock]` |  |
| `_tool_call_summaries` | `list[ToolCallSummary]` |  |
| `prompt_id` | `Union[str, None]` |  |
| `response_ids` | `list[str]` |  |
| `tool_call_ids` | `list[str]` |  |
| `preamble` | `bool` |  |
| `continued_from` | `Union[str, None]` |  |

### Exceptions

#### AmbiguousPrefix

Prefix matches multiple targets — caller must use a longer prefix or full ID.

### Functions

### get_recent_conversation_ids

Get IDs of the most recent conversations.

```python
def get_recent_conversation_ids(conn: Connection, limit: int, *, owner: Union[str, None] = ...) -> list[str]
```

**Parameters:**

- `conn`: Database connection.

**Returns:** List of conversation IDs, most recent first.

### list_conversations

List conversations with optional filtering.

```python
def list_conversations(*, fidelity: Fidelity, db_path: Union[Path, None] = ..., workspace: Union[str, None] = ..., workspace_id: Union[str, None] = ..., model: Union[str, None] = ..., since: Union[str, None] = ..., before: Union[str, None] = ..., search: Union[str, None] = ..., tool: Union[str, None] = ..., tag: Union[str, list[str], None] = ..., all_tags: Union[list[str], None] = ..., no_tag: Union[list[str], None] = ..., tag_kind: Union[list[str], None] = ..., tool_tag: Union[str, None] = ..., n: int = ..., oldest: bool = ..., owner: Union[str, None] = ..., group_subagents: bool = ...) -> list[ConversationSummary]
```

**Parameters:**

- `fidelity`: Cross-stage rendering contract carried through to the renderer, which emits the cost column at ``depth >= 3``. Cost itself is no longer recomputed here: the fast path reads the precomputed ``conversation_stats.cost`` (the rollup's single canonical definition), and the no-stats fallback emits NULL cost rather than re-deriving it (see ``_list_conversations_impl``).
- `db_path`: Path to database. Uses default if not specified.
- `workspace`: Filter by workspace path substring.
- `workspace_id`: Filter by exact workspace ULID (workspaces.id); distinct from ``workspace`` path/remote substring.
- `model`: Filter by model name substring.
- `since`: Filter conversations started after this date (ISO format).
- `before`: Filter conversations started before this date.
- `search`: FTS5 full-text search query.
- `tool`: Filter by canonical tool name (e.g., 'shell.execute').
- `tag`: OR filter — conversations with any of these tags. Also accepts a single string for backward compat.
- `all_tags`: AND filter — conversations with all of these tags.
- `no_tag`: NOT filter — exclude conversations with any of these tags.
- `tag_kind`: Scope tag/all_tags/no_tag matching to specific target_kinds (e.g., ['conversation'], ['response', 'tool_call']). Defaults to all conversation-bearing kinds when None.
- `tool_tag`: Filter by tool call tag (e.g., 'shell:test').
- `n`: Maximum results to return (0 = unlimited).
- `oldest`: Sort by oldest first instead of newest.
- `owner`: Filter to conversations owned by this user_id.

**Returns:** List of ConversationSummary objects.

**Raises:**

- `FileNotFoundError`: If database does not exist.

### get_conversation

Get full conversation detail by ID.

```python
def get_conversation(id: str, *, fidelity: Fidelity, db_path: Union[Path, None] = ..., tool_filter: Union[str, None] = ..., owner: Union[str, None] = ..., anchor: Union[str, None] = ..., anchor_value: Union[int, str, None] = ..., window_start: Union[int, None] = ..., window_end: Union[int, None] = ..., search_event_id: Union[str, None] = ..., record_open: bool = ..., viewer: Union[str, None] = ...) -> Union[ConversationDetail, None]
```

**Parameters:**

- `id`: Full or prefix of conversation ULID.
- `fidelity`: Cross-stage rendering contract. ``fidelity.shows("thinking")`` decides whether thinking blocks appear in turns; ``fidelity.shows("tools")`` decides whether tool inputs/results are fetched and inlined.
- `db_path`: Path to database. Uses default if not specified.
- `tool_filter`: Filter tool calls — 'errors' for failed only, or a tool name prefix (e.g. 'shell', 'file.read').
- `anchor`: Anchor axis — one of 'from_start', 'from_end', 'at_turn', 'around'. None means no anchor (whole conversation returned).
- `anchor_value`: Value for the anchor: int for 'at_turn', str for 'around'. Ignored for 'from_start' and 'from_end'.
- `window_start`: Turn offset from anchor (inclusive). None = anchor only.
- `window_end`: Turn offset from anchor (inclusive). None = anchor only.
- `search_event_id`: When this open followed a specific search result click, the originating search_events.id — precise 'web-click' open-signal linkage. Omitted (the CLI path) falls back to the session/window heuristic (see docs/dev/search-log-design-2026-07-07.md). Best-effort; never affects the return value.

**Returns:** ConversationDetail with timeline, or None if not found.

**Raises:**

- `FileNotFoundError`: If database does not exist.
- `AmbiguousPrefix`: If ``id`` is a prefix matching more than one conversation. Programmatic callers should catch this; CLI callers print the matched IDs and exit 2.
- `AnchorOutOfRange`: If ``anchor='at_turn'`` and N >= turn count.
- `AnchorNotFound`: If ``anchor='around'`` and phrase has no match.
- `AnchorPhraseInvalid`: If ``anchor='around'`` phrase cannot be parsed by FTS5.

### get_conversation_metadata

Fetch workspace and started_at for a fully-resolved conversation ID.

```python
def get_conversation_metadata(conn: Connection, conversation_id: str) -> Union[dict, None]
```

**Returns:** Dict with keys 'id', 'workspace', 'started_at', or None if not found.

### resolve_entity_id

Resolve an entity ID, supporting prefix match for conversations.

```python
def resolve_entity_id(conn: Connection, entity_type: str, entity_id: str, *, owner: Union[str, None] = ...) -> Union[str, None]
```

**Parameters:**

- `conn`: Database connection.
- `entity_type`: One of 'conversation', 'workspace', 'tool_call', 'prompt', 'response', 'exchange', or 'block'.

**Returns:** Resolved full ID, or None if not found.

**Raises:**

- `AmbiguousPrefix`: If entity_type is 'conversation' and the prefix matches more than one row.

### list_query_files

List available SQL reports — packaged builtins plus user overrides.

```python
def list_query_files() -> list[QueryFile]
```

**Returns:** List of QueryFile (sorted by name) with name, path, and required vars. ``path`` is None for a builtin, or the user file's path for an override.

### run_query_file

Run a user-defined SQL query file.

```python
def run_query_file(name: str, variables: Union[dict[str, str], None] = ..., *, db_path: Union[Path, None] = ...) -> QueryResult
```

**Parameters:**

- `name`: Query file name (without .sql extension).
- `variables`: Dict of variable values. Same dict serves both syntaxes.

**Returns:** QueryResult with columns and rows.

**Raises:**

- `FileNotFoundError`: If database or query file doesn't exist.

## Query Files

### Data Types

### QueryFile

Metadata about an available SQL report (builtin or user-defined).

| Field | Type | Description |
|-------|------|-------------|
| `name` | `str` | Query file stem (without .sql extension). |
| `path` | `Union[Path, None]` | Path to the .sql file, or None for a packaged builtin. |
| `template_vars` | `list[str]` | Variables using $var syntax (text substitution). |
| `param_vars` | `list[str]` | Variables using :var syntax (parameterized, safe). |

### QueryResult

Result of running a SQL query file.

| Field | Type | Description |
|-------|------|-------------|
| `columns` | `list[str]` |  |
| `rows` | `list[list]` |  |

### Exceptions

#### QueryError

Error running a SQL query file.

## File Refs

### Data Types

### FileRef

A file operation reference from a tool call.

| Field | Type | Description |
|-------|------|-------------|
| `path` | `str` |  |
| `basename` | `str` |  |
| `op` | `str` |  |
| `content` | `Union[str, None]` |  |

### Functions

### fetch_file_refs

Batch query: prompt_ids → file references from the tool calls of each prompt's turn.

```python
def fetch_file_refs(conn: Connection, source_ids: list[str]) -> dict[str, list[FileRef]]
```

**Parameters:**

- `conn`: Database connection with row_factory set.

**Returns:** Dict mapping prompt_id to list of FileRef for file.read/write/edit calls.

## Resources

### Exceptions

#### CopyError

Error copying a resource.

### Functions

### copy_adapter

Copy a built-in adapter to the config directory for customization.

```python
def copy_adapter(name: str, *, dest_dir: Union[Path, None] = ..., force: bool = ...) -> Path
```

**Parameters:**

- `name`: Adapter name (e.g., "claude_code").
- `dest_dir`: Destination directory. Uses default adapters_dir if not specified.

**Returns:** Path to the copied file.

**Raises:**

- `CopyError`: If adapter not found, file exists (without force), or copy fails.

### copy_formatter

Copy a built-in formatter to the config directory for customization.

```python
def copy_formatter(name: str, *, dest_dir: Union[Path, None] = ..., force: bool = ...) -> Path
```

**Parameters:**

- `name`: Formatter name (e.g., "terminal", "markdown", "json").
- `dest_dir`: Destination directory. Uses default formatters_dir if not specified.

**Returns:** Path to the copied file.

**Raises:**

- `CopyError`: If formatter not found, file exists (without force), or copy fails.

### copy_query

Copy a built-in query to the config directory for customization.

```python
def copy_query(name: str, *, dest_dir: Union[Path, None] = ..., force: bool = ...) -> Path
```

**Parameters:**

- `name`: Query name without .sql extension (e.g., "cost").
- `dest_dir`: Destination directory. Uses default queries_dir if not specified.

**Returns:** Path to the copied file.

**Raises:**

- `CopyError`: If query not found, file exists (without force), or copy fails.

### list_builtin_formatters

Return names of built-in formatters (for copy command).

```python
def list_builtin_formatters() -> list[str]
```

### list_builtin_queries

Return names of built-in queries (for copy command).

```python
def list_builtin_queries() -> list[str]
```

**Returns:** List of query names that can be copied.

## Search

### Data Types

### SearchChunk

Canonical mutable search chunk result.

| Field | Type | Description |
|-------|------|-------------|
| `conversation_id` | `str` |  |
| `score` | `float` |  |
| `text` | `str` |  |
| `chunk_type` | `str` |  |
| `workspace_path` | `Union[str, None]` |  |
| `started_at` | `Union[str, None]` |  |
| `chunk_id` | `Union[str, None]` |  |
| `source_ids` | `list[str]` |  |
| `breakdown` | `Union[ScoreBreakdown, None]` |  |
| `file_refs` | `Union[list[Any], None]` |  |
| `exchanges` | `Union[list[tuple[Union[str, None], str, str]], None]` |  |
| `context_window` | `Union[list[tuple[Union[str, None], str, str, bool]], None]` |  |
| `turn_index` | `Union[int, None]` |  |
| `event_id` | `Union[str, None]` |  |
| `match_event_id` | `Union[str, None]` |  |
| `tags` | `list[str]` |  |

### SearchResult

Canonical mutable search chunk result.

| Field | Type | Description |
|-------|------|-------------|
| `conversation_id` | `str` |  |
| `score` | `float` |  |
| `text` | `str` |  |
| `chunk_type` | `str` |  |
| `workspace_path` | `Union[str, None]` |  |
| `started_at` | `Union[str, None]` |  |
| `chunk_id` | `Union[str, None]` |  |
| `source_ids` | `list[str]` |  |
| `breakdown` | `Union[ScoreBreakdown, None]` |  |
| `file_refs` | `Union[list[Any], None]` |  |
| `exchanges` | `Union[list[tuple[Union[str, None], str, str]], None]` |  |
| `context_window` | `Union[list[tuple[Union[str, None], str, str, bool]], None]` |  |
| `turn_index` | `Union[int, None]` |  |
| `event_id` | `Union[str, None]` |  |
| `match_event_id` | `Union[str, None]` |  |
| `tags` | `list[str]` |  |

### SearchView

Post-processed, render-ready search output — the recipe's single product.

| Field | Type | Description |
|-------|------|-------------|
| `results` | `list[dict[str, Any]]` |  |
| `view` | `str` |  |
| `tier1` | `Union[list[dict[str, Any]], None]` |  |
| `tier2` | `Union[list[dict[str, Any]], None]` |  |
| `n_skipped` | `int` |  |
| `empty_reason` | `Union[str, None]` |  |
| `executed_mode` | `Union[str, None]` |  |
| `search_event_id` | `Union[str, None]` |  |
| `degraded_reason` | `Union[str, None]` |  |
| `degraded_hint` | `Union[str, None]` |  |

### ScoreBreakdown

Detailed score components for explainability.

| Field | Type | Description |
|-------|------|-------------|
| `embedding_sim` | `float` |  |
| `recency_boost` | `float` |  |
| `pre_mmr_score` | `Union[float, None]` |  |
| `mmr_penalty` | `Union[float, None]` |  |
| `mmr_rank` | `Union[int, None]` |  |
| `final_score` | `Union[float, None]` |  |
| `fts5_matched` | `bool` |  |
| `fts5_mode` | `Union[str, None]` |  |
| `vector_rank` | `Union[int, None]` |  |
| `keyword_rank` | `Union[int, None]` |  |
| `fused_score` | `Union[float, None]` |  |

### ConversationSearchSummary

Conversation-level aggregate derived from chunk results.

| Field | Type | Description |
|-------|------|-------------|
| `conversation_id` | `str` |  |
| `max_score` | `float` |  |
| `mean_score` | `float` |  |
| `chunk_count` | `int` |  |
| `best_excerpt` | `str` |  |
| `workspace_path` | `Union[str, None]` |  |
| `started_at` | `Union[str, None]` |  |
| `file_refs` | `Union[list[Any], None]` |  |

### ConversationScore

Conversation-level aggregate derived from chunk results.

| Field | Type | Description |
|-------|------|-------------|
| `conversation_id` | `str` |  |
| `max_score` | `float` |  |
| `mean_score` | `float` |  |
| `chunk_count` | `int` |  |
| `best_excerpt` | `str` |  |
| `workspace_path` | `Union[str, None]` |  |
| `started_at` | `Union[str, None]` |  |
| `file_refs` | `Union[list[Any], None]` |  |

### Functions

### recent_search_history

Recent captured searches (the `siftd search --history` read path).

```python
def recent_search_history(db_path: Path, *, owner: Union[str, None] = ..., limit: int = ...) -> list[dict]
```

### search_chunks

Canonical entry point for retrieving search chunks.

### search_view

The whole search Operation: engine retrieval + the post-processing recipe.

### parse_turns_range

Parse a turns-range string like ``-2:+2`` or ``5:10`` into (start, end).

```python
def parse_turns_range(s: str) -> tuple[int, int]
```

### hybrid_search

Unified search pipeline — FTS5, semantic, or hybrid.

**Parameters:**

- `q`: Search query string.
- `db_path`: Path to main database.
- `embed_db`: Path to embeddings database. Defaults to the one paired with ``db_path``; an alternate database has none, so hybrid/semantic raise :class:`EmbeddingsRequiredError` there unless one is given.
- `n`: Desired result count after all processing.
- `mode`: "hybrid" (FTS5 recall narrows candidates, embeddings rerank), "fts" (keyword only), "semantic" (vector only).
- `rerank`: "mmr" for diversity reranking of the vector list, "relevance" for pure cosine order.

**Returns:** List of SearchChunk results. In hybrid/semantic mode ``score`` is the cosine (or MMR-adjusted) score; in fts mode it is the bounded normalized bm25 score.

**Raises:**

- `FileNotFoundError`: If database doesn't exist.
- `EmbeddingTransientError`: If the query embedding fails at runtime (the reachability class :func:`search_view` catches to degrade to fts).
- `EmbeddingConfigError`: If the [embed] config is unusable (never degraded).

### process_search_view

Run the shared search post-processing recipe over engine chunks.

```python
def process_search_view(chunks: list[SearchChunk], conn: Connection, *, view: str = ..., sort: str = ..., select: str = ..., threshold: Union[float, None] = ..., limit: int = ..., full: bool = ..., around: Union[str, None] = ..., turns_range: Union[tuple[int, int], None] = ..., db_path: Union[Path, None] = ...) -> SearchView
```

### aggregate_by_conversation

Aggregate chunk results to conversation-level scores.

```python
def aggregate_by_conversation(results: Union[list[SearchChunk], list[dict[str, Any]]], *, limit: int = ...) -> list[ConversationSearchSummary]
```

**Parameters:**

- `results`: List of SearchResult from hybrid_search.

**Returns:** List of ConversationScore, sorted by max_score descending.

### compute_thread_tiers

Split chunks into tier1 (expanded) and tier2 (compact) for thread mode.

```python
def compute_thread_tiers(results: Union[list[SearchChunk], list[dict[str, Any]]]) -> tuple[list[SearchChunk], list[SearchChunk]]
```

### filter_by_threshold

Filter chunk results by *cosine* threshold (keyword-only entrants exempt).

```python
def filter_by_threshold(results: Union[list[SearchChunk], list[dict[str, Any]]], *, threshold: Union[float, None]) -> list[SearchChunk]
```

### sort_chunks_by_time

Sort chunks newest-first by date then chunk_id.

```python
def sort_chunks_by_time(results: Union[list[SearchChunk], list[dict[str, Any]]]) -> list[SearchChunk]
```

### enrich_search_metadata

Enrich chunks with workspace and started_at metadata in-place.

```python
def enrich_search_metadata(conn: Connection, results: list[SearchChunk]) -> None
```

### enrich_file_refs

Attach file references to each chunk in-place: those of every turn it covers.

```python
def enrich_file_refs(conn: Connection, results: list[SearchChunk]) -> None
```

### enrich_exchanges

Attach the full exchange of every turn a chunk covers, in-place.

```python
def enrich_exchanges(conn: Connection, results: list[SearchChunk]) -> None
```

### enrich_context_window

Attach +/-N context exchanges around each chunk's source turns.

```python
def enrich_context_window(conn: Connection, results: list[SearchChunk], n: int) -> None
```

### enrich_around_window

Enrich search chunks with context window anchored on FTS5 phrase match.

```python
def enrich_around_window(conn: Connection, chunks: list, phrase: str, window_start: int, window_end: int) -> tuple[list, int]
```

### embedding_status

Return the resolved embedding availability status.

```python
def embedding_status()
```

### embeddings_available

Return whether optional embedding dependencies are installed.

```python
def embeddings_available() -> bool
```

### first_mention

Find chronologically earliest result above relevance threshold.

```python
def first_mention(results: Union[list[SearchChunk], list[dict[str, Any]]], *, threshold: float = ..., db_path: Union[Path, None] = ...) -> Union[SearchChunk, dict[str, Any], None]
```

**Parameters:**

- `results`: List of SearchChunk or raw dicts from search. Dicts must have 'score', 'conversation_id', and 'source_ids'.
- `threshold`: Minimum score to consider relevant.

**Returns:** Earliest result above threshold (same type as input), or None if none qualify.

### build_index

Build or incrementally update the embeddings index.

```python
def build_index(*, db_path: Union[Path, None] = ..., embed_db_path: Union[Path, None] = ..., rebuild: bool = ..., verbose: bool = ..., on_progress: Union[Callable[ProgressEvent, None], None] = ..., allow_download: bool = ...) -> dict
```

**Parameters:**

- `db_path`: Path to main database. Uses default if not specified.
- `embed_db_path`: Path to embeddings database. Uses default if not specified.
- `rebuild`: If True, clear and rebuild from scratch.
- `verbose`: Log the backend identity and per-stage notes.
- `on_progress`: Optional ``ProgressEvent`` sink for the caller to render.

**Returns:** Dict with add/remove counts and backend identity.

**Raises:**

- `FileNotFoundError`: If main database doesn't exist.
- `IncrementalCompatError`: If an incremental build can't proceed.
- `RuntimeError`: If no embedding backend is available.
- `EmbeddingsNotAvailable`: If no embedding backend is configured/installed.

### clear_index

Remove the embeddings database, WAL/SHM files, and vector sidecar.

```python
def clear_index(*, embed_db_path: Union[Path, None] = ..., db_path: Union[Path, None] = ...) -> dict
```

### embed_status

Return an :class:`EmbedIndexStatus` for ``siftd embed --status``.

```python
def embed_status(*, db_path: Union[Path, None] = ..., embed_db_path: Union[Path, None] = ...)
```

## Stats

### Data Types

### CostCoverage

Cost coverage across conversations with token data.

| Field | Type | Description |
|-------|------|-------------|
| `total_with_tokens` | `int` |  |
| `with_positive_cost` | `int` |  |
| `with_null_cost` | `int` |  |
| `pct_covered` | `float` |  |

### DatabaseStats

Complete database statistics.

| Field | Type | Description |
|-------|------|-------------|
| `db_path` | `Path` |  |
| `db_size_bytes` | `int` |  |
| `counts` | `TableCounts` |  |
| `harnesses` | `list[HarnessInfo]` |  |
| `harness_counts` | `list[HarnessCount]` |  |
| `top_workspaces` | `list[WorkspaceStats]` |  |
| `models` | `list[str]` |  |
| `top_tools` | `list[ToolStats]` |  |
| `top_tags` | `list[TagStats]` |  |
| `token_coverage` | `TokenCoverage` |  |
| `activity_window` | `tuple[Union[str, None], Union[str, None]]` |  |
| `last_ingest_at` | `Union[str, None]` |  |

### GroupUsage

Token/cost breakdown for a single group (model or workspace).

| Field | Type | Description |
|-------|------|-------------|
| `name` | `str` |  |
| `conversations` | `int` |  |
| `input_tokens` | `int` |  |
| `output_tokens` | `int` |  |
| `cost` | `Union[float, None]` |  |

### TableCounts

Row counts for core tables.

| Field | Type | Description |
|-------|------|-------------|
| `conversations` | `int` |  |
| `prompts` | `int` |  |
| `responses` | `int` |  |
| `tool_calls` | `int` |  |
| `harnesses` | `int` |  |
| `workspaces` | `int` |  |
| `tools` | `int` |  |
| `models` | `int` |  |
| `ingested_files` | `int` |  |

### HarnessInfo

Harness metadata.

| Field | Type | Description |
|-------|------|-------------|
| `name` | `str` |  |
| `source` | `Union[str, None]` |  |
| `log_format` | `Union[str, None]` |  |

### UsageSummary

Aggregated token/cost stats.

| Field | Type | Description |
|-------|------|-------------|
| `total_conversations` | `int` |  |
| `total_input_tokens` | `int` |  |
| `total_output_tokens` | `int` |  |
| `total_cost` | `float` |  |
| `total_cache_read_tokens` | `int` |  |
| `total_cache_creation_tokens` | `int` |  |

### WorkspaceStats

Workspace with conversation count.

| Field | Type | Description |
|-------|------|-------------|
| `path` | `str` |  |
| `conversation_count` | `int` |  |
| `last_activity` | `Union[str, None]` |  |

### ToolStats

Tool with usage count.

| Field | Type | Description |
|-------|------|-------------|
| `name` | `str` |  |
| `usage_count` | `int` |  |

### UsageDistributions

Activity over time: the daily series + hour-of-day and day-of-week rhythms.

| Field | Type | Description |
|-------|------|-------------|
| `by_day` | `list[Bucket]` |  |
| `by_hour` | `list[Bucket]` |  |
| `by_dow` | `list[Bucket]` |  |

### InputEconomy

The input token economy — how the (true-total) input splits into freshly paid (uncached), cheaply re-served (cache reads), and one-time written (cache creation) tokens. ``input_tokens`` is the rollup's TRUE TOTAL, so ``uncached = input - cache_read - cache_creation``. Owner- and model- scopable, so the reckoning can show it for the whole corpus or one brushed model.

| Field | Type | Description |
|-------|------|-------------|
| `input_tokens` | `int` |  |
| `cache_read_tokens` | `int` |  |
| `cache_creation_tokens` | `int` |  |

### WorkspaceDetail

Per-workspace detail, keyed by the workspace ULID.

| Field | Type | Description |
|-------|------|-------------|
| `id` | `str` |  |
| `path` | `str` |  |
| `git_remote` | `Union[str, None]` |  |
| `sessions` | `int` |  |
| `input_tokens` | `int` |  |
| `output_tokens` | `int` |  |
| `cost` | `Union[float, None]` |  |
| `model_mix` | `list[GroupUsage]` |  |
| `recent` | `list` |  |
| `cadence` | `list[Bucket]` |  |
| `tags` | `list[tuple[str, int]]` |  |

### Functions

### get_cost_coverage

Get cost coverage statistics from conversation_stats.

```python
def get_cost_coverage(conn: Union[Connection, None] = ..., *, db_path: Union[Path, None] = ..., owner: Union[str, None] = ..., workspace_id: Union[str, None] = ..., model_name: Union[str, None] = ...) -> Union[CostCoverage, None]
```

### get_stats

Get comprehensive database statistics.

```python
def get_stats(*, db_path: Union[Path, None] = ..., owner: Union[str, None] = ...) -> DatabaseStats
```

**Returns:** DatabaseStats with counts, harnesses, workspaces, models, tools.

**Raises:**

- `FileNotFoundError`: If database does not exist.

### get_usage_by_model

Get token/cost breakdown grouped by model.

```python
def get_usage_by_model(*, db_path: Union[Path, None] = ..., owner: Union[str, None] = ...) -> list[GroupUsage]
```

### get_usage_by_workspace

Get token/cost breakdown grouped by workspace.

```python
def get_usage_by_workspace(*, db_path: Union[Path, None] = ..., owner: Union[str, None] = ...) -> list[GroupUsage]
```

### get_usage_distributions

Daily / hourly / weekday token+cost distributions over the rollup.

```python
def get_usage_distributions(*, db_path: Union[Path, None] = ..., owner: Union[str, None] = ..., workspace_id: Union[str, None] = ..., model_name: Union[str, None] = ...) -> UsageDistributions
```

### get_input_economy

Input-token economy over the rollup (the reckoning's cache lever).

```python
def get_input_economy(*, db_path: Union[Path, None] = ..., owner: Union[str, None] = ..., model_name: Union[str, None] = ..., workspace_id: Union[str, None] = ...) -> InputEconomy
```

### get_usage_summary

Get aggregate token/cost totals across all conversations.

```python
def get_usage_summary(*, db_path: Union[Path, None] = ..., owner: Union[str, None] = ..., workspace_id: Union[str, None] = ..., model_name: Union[str, None] = ...) -> UsageSummary
```

### dict_to_stats

Deserialize a JSON dict back to DatabaseStats.

```python
def dict_to_stats(data: dict) -> DatabaseStats
```

### list_models

List canonical model names, optionally scoped to an owner.

```python
def list_models(conn: Union[Connection, None] = ..., *, db_path: Union[Path, None] = ..., owner: Union[str, None] = ...) -> list[str]
```

**Parameters:**

- `conn`: Database connection. Opened from db_path if not provided.
- `db_path`: Path to database. Ignored if conn provided.

**Returns:** Sorted, deduped canonical model names.

### list_workspaces

List workspaces with conversation counts.

```python
def list_workspaces(conn: Union[Connection, None] = ..., n: int = ..., *, db_path: Union[Path, None] = ..., owner: Union[str, None] = ..., viewer: Union[str, None] = ..., with_usage: bool = ..., sort: str = ...) -> list[Row]
```

**Parameters:**

- `conn`: Database connection. Opened from db_path if not provided.
- `n`: Maximum workspaces to return.
- `db_path`: Path to database. Ignored if conn provided.
- `owner`: Only workspaces this owner has conversations in.
- `viewer`: Whose pins the ``pinned`` column reads; defaults to ``owner``.
- `with_usage`: Also return ``inp``/``out``/``cost`` columns from the rollup (cost ``None`` when the workspace has no priced usage). Off by default so the name-only callers stay on the lean query; the Workspaces view opts in.

**Returns:** Rows with 'id' (workspace ULID), 'path', 'git_remote', 'convs', 'last_activity', and 'pinned' (0/1, owner-scoped) keys (plus 'inp'/'out'/'cost' when ``with_usage``). The ULID 'id' is the workspace's stable identity (workspaces.id) — the read API addresses workspaces by it, not by the slash-containing path.

### workspace_detail

Detail for one workspace, addressed by its stable ULID (workspaces.id).

```python
def workspace_detail(workspace_id: str, *, fidelity, db_path: Union[Path, None] = ..., owner: Union[str, None] = ..., recent_n: int = ...) -> Union[WorkspaceDetail, None]
```

### get_cached_stats

Return process-cached stats for ``(db_path, owner)``, recomputing on write.

```python
def get_cached_stats(db_path: Path, *, owner: Union[str, None] = ...) -> DatabaseStats
```

### invalidate_stats_cache

Drop in-memory stats and economy cache entries for ``db_path`` (or all databases).

```python
def invalidate_stats_cache(db_path: Union[Path, None] = ...) -> None
```

## Export

### Data Types

### ExportArtifact

A complete, serialized export document ready to serve or write.

| Field | Type | Description |
|-------|------|-------------|
| `content` | `str` |  |
| `media_type` | `str` |  |
| `filename` | `str` |  |
| `count` | `int` |  |

### ExportedConversation

A conversation prepared for export.

| Field | Type | Description |
|-------|------|-------------|
| `id` | `str` |  |
| `workspace_path` | `Union[str, None]` |  |
| `workspace_name` | `Union[str, None]` |  |
| `model` | `Union[str, None]` |  |
| `started_at` | `Union[str, None]` |  |
| `turns` | `list[Turn]` |  |
| `tags` | `list[str]` |  |
| `total_tokens` | `int` |  |

### Functions

### export_conversations

Export conversations matching the specified criteria.

```python
def export_conversations(*, fidelity: Fidelity, id: Union[list[str], None] = ..., last: Union[int, None] = ..., n: int = ..., workspace: Union[str, None] = ..., tag: Union[list[str], None] = ..., no_tag: Union[list[str], None] = ..., tag_kind: Union[list[str], None] = ..., since: Union[str, None] = ..., before: Union[str, None] = ..., search: Union[str, None] = ..., db_path: Union[Path, None] = ..., owner: Union[str, None] = ..., viewer: Union[str, None] = ...) -> list[ExportedConversation]
```

### export_document

Export conversations as a complete document.

```python
def export_document(*, fidelity: Fidelity, format: str = ..., no_header: bool = ..., id: Union[list[str], None] = ..., last: Union[int, None] = ..., n: int = ..., workspace: Union[str, None] = ..., tag: Union[list[str], None] = ..., no_tag: Union[list[str], None] = ..., tag_kind: Union[list[str], None] = ..., since: Union[str, None] = ..., before: Union[str, None] = ..., search: Union[str, None] = ..., view: str = ..., db_path: Union[Path, None] = ..., owner: Union[str, None] = ..., viewer: Union[str, None] = ...) -> ExportArtifact
```

**Parameters:**

- `fidelity`: Cross-stage rendering contract. Drives both fetch (via ``shows("tools")``) and render (placeholder vs. expanded thinking/tool blocks). Thinking blocks are always fetched so placeholders can render — see ``export_conversations``.
- `format`: Output format — "md" (markdown) or "json".
- `no_header`: Omit per-conversation metadata headers.
- `last`: Export N most recent conversations (takes precedence over n).

**Returns:** ExportArtifact with serialized content, media_type, and filename.

## Other

### Data Types

### BackfillRunResult

Result metadata for a backfill API run.

| Field | Type | Description |
|-------|------|-------------|
| `db_path` | `Path` |  |
| `operation` | `Literal[response_attributes, shell_tags, derivative_tags, filter_binary, models, pricing]` |  |
| `dry_run` | `bool` |  |
| `inserted_attributes` | `int` |  |
| `tagged_conversations` | `int` |  |
| `shell_tag_counts` | `dict[str, int]` |  |
| `filtered` | `int` |  |
| `skipped` | `int` |  |
| `errors` | `int` |  |
| `updated_models` | `int` |  |
| `repriced_rows` | `int` |  |
| `elapsed_ms` | `int` |  |

### ApplyResult

Batch apply/remove result with enough context for CLI messaging.

| Field | Type | Description |
|-------|------|-------------|
| `action` | `Literal[apply, remove]` |  |
| `results` | `list[ApplyTagOutcome]` |  |
| `target_count` | `int` |  |
| `entity_type` | `str` |  |
| `resolved_entity_id` | `Union[str, None]` |  |

### DeleteResult

Safe delete result payload.

| Field | Type | Description |
|-------|------|-------------|
| `status` | `str` |  |
| `tag_name` | `str` |  |

### RenameResult

Safe rename result payload.

| Field | Type | Description |
|-------|------|-------------|
| `status` | `str` |  |
| `old_name` | `str` |  |
| `new_name` | `str` |  |

### TagInfo

Tag with usage counts.

| Field | Type | Description |
|-------|------|-------------|
| `name` | `str` |  |
| `description` | `Union[str, None]` |  |
| `created_at` | `str` |  |
| `conversation_count` | `int` |  |
| `workspace_count` | `int` |  |
| `tool_call_count` | `int` |  |
| `exchange_count` | `int` |  |
| `prompt_count` | `int` |  |
| `response_count` | `int` |  |
| `block_count` | `int` |  |
| `pinned` | `bool` |  |
| `auto` | `bool` |  |
| `activity` | `Union[list[int], None]` |  |

### EventDetail

A single event with content, tags, and kind-specific data.

| Field | Type | Description |
|-------|------|-------------|
| `id` | `str` |  |
| `kind` | `str` |  |
| `conversation_id` | `str` |  |
| `parent_id` | `Union[str, None]` |  |
| `external_id` | `Union[str, None]` |  |
| `timestamp` | `Union[str, None]` |  |
| `tags` | `list[str]` |  |
| `content_blocks` | `list[dict[str, Any]]` |  |
| `kind_specific` | `dict[str, Any]` |  |
| `conversation` | `Union[dict[str, Any], None]` |  |
| `neighbors` | `Union[dict[str, Union[str, None]], None]` |  |

### AutoIndexReport

Outcome of the post-ingest auto-index hook, surfaced by the ingest renderer.

| Field | Type | Description |
|-------|------|-------------|
| `ran` | `bool` |  |
| `chunks_added` | `int` |  |
| `conversations_indexed` | `int` |  |
| `awaiting` | `int` |  |
| `skipped_reason` | `Union[str, None]` |  |
| `notice` | `Union[str, None]` |  |
| `error` | `Union[str, None]` |  |
| `hint` | `Union[str, None]` |  |

### IngestRunResult

Result metadata for an ingest API run.

| Field | Type | Description |
|-------|------|-------------|
| `db_path` | `Path` |  |
| `db_created` | `bool` |  |
| `mode` | `Literal[ingest, rebuild_fts, rebuild_rollups]` |  |
| `adapters` | `list[str]` |  |
| `scan_paths` | `list[str]` |  |
| `stats` | `Union[IngestStats, None]` |  |
| `elapsed_ms` | `int` |  |
| `dropin_failures` | `list[tuple[Path, str]]` |  |
| `auto_index` | `Union[AutoIndexReport, None]` |  |
| `adapter_tiers` | `dict[str, str]` |  |
| `disabled_adapters` | `list[str]` |  |
| `custom_adapters` | `list[str]` |  |
| `skipped_locked` | `bool` |  |

### EmbedIndexStatus

Snapshot for ``siftd embed --status`` — configured backend + built-index stats.

| Field | Type | Description |
|-------|------|-------------|
| `configured_backend` | `Union[str, None]` |  |
| `configured_usable` | `bool` |  |
| `configured_reason` | `str` |  |
| `index_exists` | `bool` |  |
| `needs_rebuild` | `bool` |  |
| `stored_backend` | `Union[str, None]` |  |
| `stored_model` | `Union[str, None]` |  |
| `stored_dimension` | `Union[int, None]` |  |
| `schema_version` | `Union[int, None]` |  |
| `strategy` | `Union[str, None]` |  |
| `built_at` | `Union[str, None]` |  |
| `total_chunks` | `int` |  |
| `backend_mismatch` | `bool` |  |
| `stored_backend_config` | `Union[str, None]` |  |
| `compat` | `list[IndexCompatIssue]` |  |
| `chunk_counts` | `dict[str, int]` |  |
| `conversations_indexed` | `int` |  |
| `conversations_total` | `int` |  |
| `conversations_stale` | `int` |  |
| `db_size_bytes` | `int` |  |

### HealthStatus

Serve health payload.

| Field | Type | Description |
|-------|------|-------------|
| `service` | `str` |  |
| `status` | `str` |  |
| `db_id` | `str` |  |
| `db_size_bytes` | `int` |  |
| `conversations` | `int` |  |
| `migration_pending` | `bool` |  |

### PushResult

Result of a push operation.

| Field | Type | Description |
|-------|------|-------------|
| `conversations` | `int` |  |
| `size_bytes` | `int` |  |
| `remote_name` | `str` |  |
| `remote_existed` | `bool` |  |
| `dry_run` | `bool` |  |
| `last_push_updated` | `bool` |  |
| `windows` | `int` |  |
| `owned` | `Union[int, None]` |  |

### SyncRemote

A registered sync remote.

| Field | Type | Description |
|-------|------|-------------|
| `name` | `str` |  |
| `host` | `Union[str, None]` |  |
| `path` | `str` |  |
| `last_push` | `Union[str, None]` |  |
| `last_pull` | `Union[str, None]` |  |
| `last_sent` | `Union[str, None]` |  |
| `last_push_filters` | `str` |  |
| `last_pull_filters` | `str` |  |
| `last_sent_filters` | `str` |  |
| `strategy` | `str` |  |
| `filters` | `Union[SyncFilters, None]` |  |

### Exceptions

#### PreflightError

Raised when a source database fails integrity pre-flight checks.

#### SchemaUpgradeRequiredError

Raised on read-only open of a stale-schema DB that cannot be auto-upgraded.

#### AdapterSelectionError

Raised when requested adapter names match no discovered adapters.

#### EmbeddingConfigError

[embed] config is present but unusable — bad backend name, unresolvable key ref, or a preset missing a required model/base_url. Never retried, never degraded.

#### IndexCompatError

Raised when index metadata is incompatible with current backend configuration.

#### IncrementalCompatError

Raised when an incremental build cannot proceed against the existing index.

#### SyncError

Raised when a sync operation fails.

### Functions

### BackfillOperation

```python
def BackfillOperation(args, kwargs)
```

### run_backfill

Run a backfill operation with API-owned DB lifecycle.

```python
def run_backfill(*, db_path: Path, operation: Literal[response_attributes, shell_tags, derivative_tags, filter_binary, models, pricing] = ..., dry_run: bool = ...) -> BackfillRunResult
```

### audit_db_integrity

Run structural integrity checks on a database file.

```python
def audit_db_integrity(path: Path) -> list
```

**Raises:**

- `FileNotFoundError`: If ``path`` does not exist. Propagated from the doctor runner, which requires the DB for the structural checks. Creates ``-wal``/``-shm`` beside ``path`` when it is a WAL database, and cannot remove them: doctor's read connections do change detection, and a read-only connection has no way to clean up on close. This function must not do it either — it cannot know whether a writer is active, and unlinking a live ``-shm`` costs the locking coherence SQLite shares through it. A caller destroying an ephemeral payload calls ``remove_database`` instead, which owns the file and takes all three.
- `Note`: embed_db_path defaults to the user's local embed DB, which is irrelevant for source preflight. Any future deep check that reads embed_db_path would need to be excluded from _PREFLIGHT_CHECKS or receive an alternate embed path here.

### backup_database

Create a consistent online backup using sqlite3.Connection.backup().

```python
def backup_database(source_path: Path, target_path: Path, *, on_pages: Union[Callable[int, int, None], None] = ...) -> None
```

**Parameters:**

- `source_path`: Path to the source database.
- `target_path`: Path to write the backup. Parent directory is created if needed.

**Raises:**

- `FileNotFoundError`: If source database does not exist.
- `DriftError`: If the source sits on read-only media beside a `-wal` or hot `-journal` holding transactions no read-only connection can replay, which a backup would otherwise omit without saying so.

### create_database

Create or open a database, running migrations.

```python
def create_database(db_path: Union[Path, None] = ...) -> Connection
```

**Returns:** An open sqlite3.Connection with schema initialized.

### open_database

Open a database connection.

```python
def open_database(db_path: Union[Path, None] = ..., *, read_only: bool = ..., auto_upgrade: bool = ...) -> Connection
```

**Parameters:**

- `db_path`: Path to the database file. If None, uses the default path.
- `read_only`: If True, open in read-only mode.

**Returns:** An open sqlite3.Connection with row_factory set.

**Raises:**

- `FileNotFoundError`: If read_only=True and database doesn't exist.
- `SchemaUpgradeRequiredError`: If read_only=True, schema is stale, and the file is not writable for an auto-upgrade.

### remove_database

Delete a database file and its SQLite sidecars.

```python
def remove_database(db_path: Path) -> None
```

### run_preflight

Audit a database and raise PreflightError on error-severity findings.

```python
def run_preflight(path: Path, label: str = ...) -> None
```

### schema_version

The schema version recorded in a database: its ``user_version``.

```python
def schema_version(conn: Connection, schema: str = ...) -> int
```

### apply_tags

Apply or remove tags with shared orchestration.

```python
def apply_tags(*, db_path: Path, tags: list[str], entity_type: str = ..., entity_id: Union[str, None] = ..., last: Union[int, None] = ..., owner: Union[str, None] = ..., remove: bool = ...) -> ApplyResult
```

### apply_tag

Apply a tag to an entity.

```python
def apply_tag(conn: Connection, entity_type: str, entity_id: str, tag_id: str, *, commit: bool = ...) -> Union[str, None]
```

**Parameters:**

- `conn`: Database connection.
- `entity_type`: One of 'conversation', 'workspace', 'prompt', 'response', 'tool_call', 'exchange'.
- `entity_id`: The entity's ULID.
- `tag_id`: The tag's ULID.

**Returns:** Assignment ID if newly applied, None if already applied.

### delete_tag_safe

Delete a tag with owner-scope protections.

```python
def delete_tag_safe(*, db_path: Path, tag_name: str, owner: Union[str, None] = ...) -> DeleteResult
```

### delete_tag

Delete a tag and all its associations.

```python
def delete_tag(conn: Connection, name: str, *, commit: bool = ...) -> int
```

**Parameters:**

- `conn`: Database connection.
- `name`: Tag name to delete.

**Returns:** Count of entity associations removed, or -1 if tag not found.

### get_tag_id

Return tag id for name, or None if not found.

```python
def get_tag_id(conn: Connection, name: str) -> Union[str, None]
```

### get_or_create_tag

Get or create a tag by name.

```python
def get_or_create_tag(conn: Connection, name: str, description: Union[str, None] = ...) -> str
```

**Parameters:**

- `conn`: Database connection.
- `name`: Tag name.

**Returns:** Tag ID (ULID).

### list_tags

List all tags with usage counts.

```python
def list_tags(db_path: Union[Path, None] = ..., conn: Union[Connection, None] = ..., *, since: Union[str, None] = ..., before: Union[str, None] = ..., owner: Union[str, None] = ..., viewer: Union[str, None] = ..., fidelity: Union[Fidelity, None] = ...) -> list[TagInfo]
```

**Parameters:**

- `db_path`: Path to database. Ignored if conn provided.
- `conn`: Existing connection to use.
- `since`: Only count associations where conversation started after this ISO date.
- `before`: Only count associations where conversation started before this ISO date.
- `owner`: Only count associations on this owner's conversations.
- `viewer`: Whose pins ``pinned`` reports; defaults to ``owner``.

**Returns:** List of TagInfo objects sorted by name.

### rename_tag_safe

Rename a tag with owner-scope protections.

```python
def rename_tag_safe(*, db_path: Path, old_name: str, new_name: str, owner: Union[str, None] = ...) -> RenameResult
```

### remove_tag

Remove a tag from an entity.

```python
def remove_tag(conn: Connection, entity_type: str, entity_id: str, tag_id: str, *, commit: bool = ...) -> bool
```

**Parameters:**

- `conn`: Database connection.
- `entity_type`: One of 'conversation', 'workspace', 'tool_call'.
- `entity_id`: The entity's ULID.
- `tag_id`: The tag's ULID.

**Returns:** True if removed, False if not applied.

### rename_tag

Rename a tag.

```python
def rename_tag(old_name: str = ..., new_name: str = ..., *, conn: Union[Connection, None] = ..., db_path: Union[Path, None] = ..., commit: bool = ...) -> bool
```

**Parameters:**

- `old_name`: Current tag name.
- `new_name`: New tag name.
- `conn`: Database connection. Opened from db_path if not provided.
- `db_path`: Path to database. Ignored if conn provided.

**Returns:** True if renamed, False if old_name not found.

**Raises:**

- `ValueError`: If new_name already exists.

### get_event

Get a single event by ID (full or prefix).

```python
def get_event(id: str, *, db_path: Union[Path, None] = ..., conn: Union[Connection, None] = ..., include_content: bool = ..., include_neighbors: bool = ..., owner: Union[str, None] = ...) -> Union[EventDetail, None]
```

**Parameters:**

- `id`: Event ULID, or a prefix of one.
- `db_path`: Path to database. Uses default if not specified.
- `conn`: Optional existing read-only connection. Caller retains ownership; if provided, db_path is ignored. Useful to avoid a second open after a smart-route probe.
- `include_content`: Include `content_blocks`. Default True.
- `include_neighbors`: Include `neighbors` (opt-in for cost). Default False.

**Returns:** EventDetail or None if no event matches.

**Raises:**

- `FileNotFoundError`: If the database does not exist.
- `AmbiguousPrefix`: If ``id`` is a prefix naming more than one event. A ``UserInputError`` — CLI exit 2, serve HTTP 400.

### sanitize_fts5_query

Tokenize and quote a user query for safe FTS5 MATCH use.

```python
def sanitize_fts5_query(query: str, *, raw: bool = ..., operator: Literal[and, or] = ...) -> SanitizedFts5Query
```

### egress_notice_pending

The one-time remote first-egress disclosure if it hasn't been shown yet, else None.

```python
def egress_notice_pending(embed_db_path: Union[Path, None] = ..., *, rebuild: bool = ...) -> Union[str, None]
```

### mark_egress_notified

Persist the first-egress shown-once flag (call only after the notice was surfaced).

```python
def mark_egress_notified(embed_db_path: Union[Path, None] = ...) -> None
```

### run_ingest

Run ingestion from discovered adapters.

```python
def run_ingest(*, db_path: Path, adapter_names: Union[list[str], None] = ..., scan_paths: Union[list[str], None] = ..., filter_binary: Union[bool, None] = ..., on_event: Union[Callable[IngestEvent, None], None] = ..., on_notice: Union[Callable[str, None], None] = ..., on_progress: Union[Callable[ProgressEvent, None], None] = ..., reparse: bool = ..., force: bool = ..., imports: Union[list[str], None] = ..., no_fetch: bool = ..., no_embed: bool = ...) -> IngestRunResult
```

### run_rebuild_fts

Rebuild FTS index only (no ingestion).

```python
def run_rebuild_fts(*, db_path: Path) -> IngestRunResult
```

### run_rebuild_rollups

Rebuild the usage rollups only (no ingestion).

```python
def run_rebuild_rollups(*, db_path: Path) -> IngestRunResult
```

### get_health_status

Return database-backed health status for serve.

```python
def get_health_status(db_path: Path) -> HealthStatus
```

### record_push_log

Record a push event in the push_log table.

```python
def record_push_log(*, db_path: Path, identity: str, conversations: int, size_bytes: int, source_ip: Union[str, None], push_id: Union[str, None] = ...) -> None
```

### record_audit_event

Record a state-changing operation in the audit_log table.

```python
def record_audit_event(*, db_path: Path, actor: str, action: str, target_type: Union[str, None] = ..., target: Union[str, None] = ..., detail: Union[str, None] = ..., source_ip: Union[str, None] = ...) -> None
```

### merge_database

Merge a source database (slice) into the target database.

```python
def merge_database(target_db: Path, source_path: Path, *, dry_run: bool = ..., replace: bool = ..., before_commit: Union[Callable[Connection, dict, None], None] = ..., preflight: bool = ..., user_id: Union[str, None] = ...) -> dict
```

**Parameters:**

- `target_db`: Path to the main siftd database.
- `source_path`: Path to the source database to merge in.
- `dry_run`: If True, compute counts but roll back all changes.
- `replace`: If True (default), replace stale conversations with newer versions from the source. If False, keep existing versions.
- `before_commit`: Optional callback(conn, stats) invoked after merge but before commit.  Runs in the same transaction as the merge, so any writes are atomic with the merge itself.
- `preflight`: If True (default), run structural integrity checks on the source before merging. Pass False when the caller has already run preflight (e.g. receive_database calls merge_database after its own preflight check).

**Returns:** Dict with counts of merged entities.

**Raises:**

- `FileNotFoundError`: If either database does not exist.
- `PreflightError`: If preflight=True and source fails integrity checks.

### receive_database

Create or merge a source database into the target.

```python
def receive_database(source_path: Path, target_db: Path, *, user_id: Union[str, None] = ..., push_id: Union[str, None] = ..., preflight: bool = ...) -> dict
```

**Parameters:**

- `source_path`: Path to the incoming database (e.g. a slice).
- `target_db`: Path to the target siftd database.
- `user_id`: Authenticated user identity to stamp as conversation owner.
- `push_id`: Push log ID for provenance linking.

**Returns:** Dict with ``status`` ("created" or "merged") and merge stats.

**Raises:**

- `ValueError`: If source is not a valid SQLite database.
- `FileNotFoundError`: If source does not exist.
- `PreflightError`: If preflight=True and source fails integrity checks.

### slice_database

Export filtered conversations into a standalone SQLite database.

```python
def slice_database(source_db: Path, target_path: Path, *, workspace: Union[str, None] = ..., model: Union[str, None] = ..., since: Union[str, None] = ..., before: Union[str, None] = ..., tag: Union[list[str], None] = ..., all_tags: Union[list[str], None] = ..., no_tag: Union[list[str], None] = ..., tag_kind: Union[list[str], None] = ..., tool: Union[str, None] = ..., tool_tag: Union[str, None] = ..., search: Union[str, None] = ..., rebuild_fts: bool = ..., owner: Union[str, None] = ...) -> dict
```

**Parameters:**

- `source_db`: Path to the source siftd database.
- `target_path`: Path to write the sliced database. workspace..search: Standard filter kwargs (same as list_conversations).

**Returns:** Dict with 'conversations' count and 'size_bytes'.

**Raises:**

- `FileNotFoundError`: If source database does not exist.

### sync_push

Push conversations to a remote database.

**Parameters:**

- `db_path`: Path to the local siftd database.
- `remote`: The remote to push to.
- `since`: Only push conversations started after this date.
- `push_all`: Resend all matching conversations. workspace..owner: Filter kwargs (override remote config filters).
- `dry_run`: If True, slice and report but don't transfer.

**Returns:** PushResult with stats.

**Raises:**

- `SyncError`: On transport or merge failure.
- `FileNotFoundError`: If local database doesn't exist.
