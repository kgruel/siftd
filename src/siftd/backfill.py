"""Backfill operations for siftd.

These are maintenance operations that re-derive data from existing records.
They use storage primitives but are not storage primitives themselves.
"""

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from siftd.domain.shell_categories import (
    SHELL_TAG_PREFIX,
    categorize_shell_command,
)
from siftd.safecall import parse_json
from siftd.storage.attributes import set_attribute
from siftd.storage.sqlite import get_or_create_provider
from siftd.storage.tags import (
    DERIVATIVE_TAG,
    apply_tag,
    get_or_create_tag,
    plan_derivative_tags,
    remove_tag,
)


def backfill_models(conn: sqlite3.Connection, *, commit: bool = True) -> int:
    """Re-parse ``raw_name`` → canonical fields for model rows the parser fell back on.

    Thin wrapper over the storage primitive :func:`recanonicalize_model_names`
    (the logic lives in storage so a schema migration can reuse it without an
    ingestion-layer import). Returns the count of rows updated.
    """
    from siftd.storage.sqlite import recanonicalize_model_names

    return recanonicalize_model_names(conn, commit=commit)


def backfill_providers(conn: sqlite3.Connection) -> int:
    """Backfill provider_id on responses where it's NULL.

    Derives provider from the conversation's harness source field.
    Returns count of rows updated.
    """
    # Get harness name → source mapping
    cur = conn.execute("SELECT id, name, source FROM harnesses WHERE source IS NOT NULL")
    harness_rows = cur.fetchall()
    if not harness_rows:
        return 0

    updated = 0
    for harness_row in harness_rows:
        harness_id = harness_row["id"]
        source = harness_row["source"]
        provider_id = get_or_create_provider(conn, source)

        # Update event_response rows that belong to conversations from this harness
        cur = conn.execute("""
            UPDATE event_response SET provider_id = ?
            WHERE provider_id IS NULL
              AND event_id IN (
                  SELECT e.id FROM events e
                  JOIN conversations c ON c.id = e.conversation_id
                  WHERE c.harness_id = ?
              )
        """, (provider_id, harness_id))
        updated += cur.rowcount

    conn.commit()
    return updated


def backfill_shell_tags(conn: sqlite3.Connection) -> dict[str, int]:
    """Backfill shell command tags for all shell.execute tool calls.

    Categorizes each shell.execute call and applies the appropriate shell:* tag.
    Skips tool calls that already have a shell:* tag.

    Returns dict of category -> count of newly tagged calls.
    """
    # Get shell.execute tool id
    cur = conn.execute("SELECT id FROM tools WHERE name = 'shell.execute'")
    row = cur.fetchone()
    if not row:
        return {}
    shell_tool_id = row["id"]

    # Find all shell.execute calls that don't already have a shell:* tag
    cur = conn.execute("""
        SELECT e.id, etc.input
        FROM events e
        JOIN event_tool_call etc ON etc.event_id = e.id
        WHERE e.kind = 'tool_call'
        AND etc.tool_id = ?
        AND e.id NOT IN (
            SELECT ta.target_id
            FROM tag_assignments ta
            JOIN tags t ON t.id = ta.tag_id
            WHERE ta.target_kind = 'tool_call' AND t.name LIKE 'shell:%'
        )
    """, (shell_tool_id,))

    # Cache for tag IDs
    tag_cache: dict[str, str] = {}
    counts: dict[str, int] = {}

    for row in cur.fetchall():
        tool_call_id = row["id"]
        raw_input = row["input"]

        # Extract command from JSON input
        data = parse_json(raw_input)
        if isinstance(data, dict):
            cmd = data.get("command") or data.get("cmd") or ""
        else:
            cmd = raw_input or ""

        # Categorize
        category = categorize_shell_command(cmd)
        if not category:
            continue

        # Get or create tag
        tag_name = f"{SHELL_TAG_PREFIX}{category}"
        if tag_name not in tag_cache:
            tag_cache[tag_name] = get_or_create_tag(conn, tag_name)

        # Apply tag
        result = apply_tag(conn, "tool_call", tool_call_id, tag_cache[tag_name])
        if result:
            counts[category] = counts.get(category, 0) + 1

    conn.commit()
    return counts


def _usage_carrier_indices(records: Sequence[dict]) -> frozenset[int]:
    """Indices of the response records whose message.usage is counted.

    Claude Code writes one record per content block of an API message, and each
    record repeats that message's full usage; the final record holds the final
    counts (issue #97). So per message.id only the last response record carries
    usage. Records without a message.id each carry their own. Responses are
    classified by ``effective_role``, as the adapter's decoder does.
    """
    from siftd.adapters.claude_code import effective_role, message_id_of

    carriers: set[int] = set()
    last_index: dict[str, int] = {}
    for index, record in enumerate(records):
        if effective_role(record) != "assistant":
            continue
        message_id = message_id_of(record)
        if message_id is None:
            carriers.add(index)
        else:
            last_index[message_id] = index
    carriers.update(last_index.values())
    return frozenset(carriers)


def backfill_response_attributes(conn: sqlite3.Connection) -> int:
    """Backfill cache token attributes by re-reading raw JSONL files.

    For each ingested claude_code file, re-parses the JSONL and extracts
    cache_creation_input_tokens / cache_read_input_tokens from message.usage,
    then stores them as polymorphic attributes (target_kind='response').
    Only usage carriers are read (see ``_usage_carrier_indices``): a streamed
    message's usage lives on its final record alone. That is the shape of a
    database ingested before streamed chunks merged into one response, where
    each record is its own response; a message ingested since keeps its first
    chunk's id, so its final record matches no response and is skipped (ingest
    already stored its attributes).

    Returns count of attributes inserted.
    """
    from siftd.adapters._jsonl import load_jsonl

    # Find all ingested claude_code files
    harness_row = conn.execute(
        "SELECT id FROM harnesses WHERE name = ?", ("claude_code",)
    ).fetchone()
    if not harness_row:
        return 0
    harness_id = harness_row["id"]

    files = conn.execute(
        "SELECT path, conversation_id FROM ingested_files WHERE harness_id = ?",
        (harness_id,)
    ).fetchall()

    inserted = 0
    for file_row in files:
        file_path = Path(file_row["path"])
        conversation_id = file_row["conversation_id"]
        if not file_path.exists():
            continue

        # Re-read the raw JSONL to extract cache tokens
        records = load_jsonl(file_path)
        usage_carriers = _usage_carrier_indices(records)

        # Match responses by external_id
        for index, record in enumerate(records):
            if index not in usage_carriers:
                continue
            message_data = record.get("message") or {}
            usage_data = message_data.get("usage") or {}
            external_msg_id = record.get("uuid")
            if not external_msg_id:
                continue

            cache_creation = usage_data.get("cache_creation_input_tokens")
            cache_read = usage_data.get("cache_read_input_tokens")
            if not cache_creation and not cache_read:
                continue

            # Find the response in DB
            response_external_id = f"claude_code::{external_msg_id}"
            row = conn.execute(
                "SELECT id FROM events WHERE kind = 'response' AND conversation_id = ? AND external_id = ?",
                (conversation_id, response_external_id)
            ).fetchone()
            if not row:
                continue
            response_id = row["id"]

            if cache_creation:
                set_attribute(conn, "response", response_id, "cache_creation_input_tokens",
                              str(cache_creation), scope="provider")
                inserted += 1
            if cache_read:
                set_attribute(conn, "response", response_id, "cache_read_input_tokens",
                              str(cache_read), scope="provider")
                inserted += 1

    if inserted:
        # Persist recovered usage and both projections in the same transaction.
        from siftd.storage.usage_rollup import rebuild_rollups

        rebuild_rollups(conn)
    conn.commit()
    return inserted


@dataclass(frozen=True)
class DerivativeBackfillResult:
    """Separate counts for newly tagged exchanges and removed legacy tags."""

    exchanges_tagged: int = 0
    legacy_tags_removed: int = 0


def backfill_derivative_tags(conn: sqlite3.Connection) -> DerivativeBackfillResult:
    """Backfill exchange-level siftd:derivative tags and convert legacy conversation tags.

    Re-derives exchange-level tags from retrieval tool calls. Where a legacy
    conversation-level ``siftd:derivative`` tag is reproduced by re-derivation,
    exchange tags are added and the legacy conversation tag is removed. Legacy
    conversation tags that cannot be reproduced are left intact.

    Idempotent. Returns :class:`DerivativeBackfillResult` with separate counts
    for newly tagged exchanges/responses and removed legacy conversation tags.
    """
    plan = plan_derivative_tags(conn)
    if not plan.missing_targets and not plan.convertible_conv_ids:
        return DerivativeBackfillResult()

    tag_id = get_or_create_tag(conn, DERIVATIVE_TAG)
    applied = 0
    for target_kind, target_id in plan.missing_targets:
        if apply_tag(conn, target_kind, target_id, tag_id) is not None:
            applied += 1

    converted = 0
    for conv_id in plan.convertible_conv_ids:
        if remove_tag(conn, "conversation", conv_id, tag_id):
            converted += 1

    conn.commit()
    return DerivativeBackfillResult(exchanges_tagged=applied, legacy_tags_removed=converted)


def backfill_filter_binary(conn: sqlite3.Connection, *, dry_run: bool = False) -> dict[str, int]:
    """Filter binary content from existing content_blobs.

    Scans content_blobs for binary content (images, base64 data) and replaces
    with filtered versions. Since content_blobs uses content-addressable storage,
    this creates new filtered blobs and updates event_tool_call.result_hash to point
    to them.

    Args:
        conn: Database connection
        dry_run: If True, only report what would be filtered without making changes

    Returns:
        Dict with counts: filtered, skipped, errors
    """
    from siftd.content.filters import filter_tool_result_binary
    from siftd.storage.blobs import compute_content_hash

    stats = {"filtered": 0, "skipped": 0, "errors": 0}

    # Find all content_blobs that might contain binary data
    cur = conn.execute("""
        SELECT hash, content FROM content_blobs
        WHERE content LIKE '%"type": "base64"%'
           OR content LIKE '%"type":"base64"%'
           OR content LIKE '%iVBORw0KGgo%'
           OR content LIKE '%JVBERi0%'
           OR content LIKE '%/9j/%'
    """)

    rows = cur.fetchall()
    hash_mapping: dict[str, str] = {}  # old_hash -> new_hash

    for row in rows:
        old_hash = row["hash"]
        content = row["content"]

        data = parse_json(content)
        if not isinstance(data, dict):
            stats["errors"] += 1
            continue

        filtered_data = filter_tool_result_binary(data)

        # Check if anything changed
        if filtered_data is data:
            stats["skipped"] += 1
            continue

        filtered_json = json.dumps(filtered_data)
        new_hash = compute_content_hash(filtered_json)

        if new_hash == old_hash:
            stats["skipped"] += 1
            continue

        if not dry_run:
            # Insert blob with ref_count=0; the AFTER UPDATE trigger on
            # event_tool_call.result_hash handles all ref_count bookkeeping.
            from datetime import UTC, datetime

            conn.execute(
                "INSERT INTO content_blobs (hash, content, ref_count, created_at) "
                "VALUES (?, ?, 0, ?) "
                "ON CONFLICT(hash) DO NOTHING",
                (new_hash, filtered_json, datetime.now(UTC).isoformat()),
            )
            hash_mapping[old_hash] = new_hash

        stats["filtered"] += 1

    # Update event_tool_call to point to new hashes — the AFTER UPDATE trigger
    # decrements old blob ref_count and increments new blob ref_count for
    # each row, then garbage-collects blobs that reach ref_count <= 0.
    if not dry_run and hash_mapping:
        for old_hash, new_hash in hash_mapping.items():
            conn.execute(
                "UPDATE event_tool_call SET result_hash = ? WHERE result_hash = ?",
                (new_hash, old_hash),
            )

        conn.commit()

    return stats
