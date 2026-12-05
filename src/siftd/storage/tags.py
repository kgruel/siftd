"""Tag CRUD operations for siftd storage."""

import json
import os
import re
import shlex
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

from siftd.domain.retrieval import MCP_RETRIEVAL_TOOLS
from siftd.ids import ulid as _ulid
from siftd.safecall import parse_json
from siftd.storage.filters import ALL_TAG_KINDS, EVENT_TAG_KINDS
from siftd.storage.sql_helpers import has_conversation_owners_table, owner_predicate, table_exists
from siftd.storage.turns import PREAMBLE_RESPONSE_SQL

_VALID_TARGET_KINDS = ALL_TAG_KINDS


def get_or_create_tag(
    conn: sqlite3.Connection, name: str, description: str | None = None,
    *, _cache: dict | None = None,
) -> str:
    """Get or create a tag by name, return id (ULID).

    ``_cache`` follows the same rule as the other memos in `store_conversation`: it
    is only good while the transaction that created the row is. A rollback
    invalidates it, and the caller must drop it.
    """
    if _cache is not None and (cached := _cache.get(("tags", name))) is not None:
        return cached
    existing = get_tag_id(conn, name)
    if existing is not None:
        if _cache is not None:
            _cache[("tags", name)] = existing
        return existing

    ulid = _ulid()
    inserted = conn.execute(
        "INSERT INTO tags (id, name, description, created_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(name) DO NOTHING",
        (ulid, name, description, datetime.now(UTC).isoformat())
    )
    if inserted.rowcount:
        if _cache is not None:
            _cache[("tags", name)] = ulid
        return ulid
    existing = get_tag_id(conn, name)
    assert existing is not None
    if _cache is not None:
        _cache[("tags", name)] = existing
    return existing


def get_tag_id(conn: sqlite3.Connection, name: str) -> str | None:
    """Return tag id for name, or None if not found."""
    cur = conn.execute("SELECT id FROM tags WHERE name = ?", (name,))
    row = cur.fetchone()
    return row["id"] if row else None


def apply_tag(
    conn: sqlite3.Connection,
    target_kind: str,
    target_id: str,
    tag_id: str,
    *,
    applied_at: str | None = None,
    commit: bool = False,
) -> str | None:
    """Apply a tag to an entity via tag_assignments. Returns assignment id or None if already applied.

    target_kind: 'conversation' | 'workspace' | 'prompt' | 'response' | 'tool_call' | 'exchange'
    target_id: ULID of the target entity
    tag_id: ULID of the tag (pre-resolved; use get_or_create_tag if needed)
    """
    if target_kind not in _VALID_TARGET_KINDS:
        raise ValueError(f"Unknown target_kind {target_kind!r}. Valid: {sorted(_VALID_TARGET_KINDS)}")
    ulid = _ulid()
    ts = applied_at or datetime.now(UTC).isoformat()
    cur = conn.execute(
        "INSERT OR IGNORE INTO tag_assignments (id, target_kind, target_id, tag_id, applied_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (ulid, target_kind, target_id, tag_id, ts),
    )
    if cur.rowcount == 0:
        return None  # Already applied
    if commit:
        conn.commit()
    return ulid


def remove_tag(
    conn: sqlite3.Connection,
    target_kind: str,
    target_id: str,
    tag_id: str,
    *,
    commit: bool = False,
) -> bool:
    """Remove a tag from an entity. Returns True if a row was deleted, False if not applied.

    target_kind: 'conversation' | 'workspace' | 'prompt' | 'response' | 'tool_call' | 'exchange'
    """
    if target_kind not in _VALID_TARGET_KINDS:
        raise ValueError(f"Unknown target_kind {target_kind!r}. Valid: {sorted(_VALID_TARGET_KINDS)}")
    cur = conn.execute(
        "DELETE FROM tag_assignments WHERE target_kind = ? AND target_id = ? AND tag_id = ?",
        (target_kind, target_id, tag_id),
    )
    if commit:
        conn.commit()
    return cur.rowcount > 0


def get_tags_for(
    conn: sqlite3.Connection,
    target_kind: str,
    target_id: str,
) -> list[sqlite3.Row]:
    """Return tag rows for a given target."""
    return conn.execute(
        "SELECT t.name, t.description, ta.applied_at "
        "FROM tag_assignments ta JOIN tags t ON t.id = ta.tag_id "
        "WHERE ta.target_kind = ? AND ta.target_id = ?",
        (target_kind, target_id),
    ).fetchall()


def get_tag_assignments(
    conn: sqlite3.Connection,
    target_kind: str,
    target_id: str,
) -> list[tuple[str, str]]:
    """Return (tag_id, applied_at) pairs assigned to a target.

    Unlike :func:`get_tags_for` (which resolves names for display), this
    returns the raw assignment identity so a caller can re-point the same
    assignments at a replacement row via :func:`apply_tag`. Used by ingest
    when a changed transcript forces delete-then-insert of a conversation:
    the AFTER DELETE cleanup trigger takes the assignments with it, so they
    must be snapshotted first.
    """
    if target_kind not in _VALID_TARGET_KINDS:
        raise ValueError(f"Unknown target_kind {target_kind!r}. Valid: {sorted(_VALID_TARGET_KINDS)}")
    return [
        (row["tag_id"], row["applied_at"])
        for row in conn.execute(
            "SELECT tag_id, applied_at FROM tag_assignments "
            "WHERE target_kind = ? AND target_id = ?",
            (target_kind, target_id),
        ).fetchall()
    ]


def rename_pending_tag(
    conn: sqlite3.Connection,
    old_name: str,
    new_name: str,
    *,
    commit: bool = False,
) -> int:
    """Rename queued pending tags, collapsing duplicates onto the new name."""
    if old_name == new_name:
        return 0

    removed_duplicates = conn.execute(
        """
        DELETE FROM pending_tags
        WHERE tag_name = ?
          AND EXISTS (
              SELECT 1
              FROM pending_tags existing
              WHERE existing.harness_session_id = pending_tags.harness_session_id
                AND existing.tag_name = ?
                AND existing.entity_type = pending_tags.entity_type
                AND (
                    existing.exchange_index = pending_tags.exchange_index
                    OR (
                        existing.exchange_index IS NULL
                        AND pending_tags.exchange_index IS NULL
                    )
                )
                AND (
                    existing.last_marker = pending_tags.last_marker
                    OR (
                        existing.last_marker IS NULL
                        AND pending_tags.last_marker IS NULL
                    )
                )
          )
        """,
        (old_name, new_name),
    ).rowcount

    renamed = conn.execute(
        "UPDATE pending_tags SET tag_name = ? WHERE tag_name = ?",
        (new_name, old_name),
    ).rowcount

    if commit:
        conn.commit()

    return removed_duplicates + renamed


def delete_pending_tag(
    conn: sqlite3.Connection,
    tag_name: str,
    *,
    commit: bool = False,
) -> int:
    """Delete queued pending tags for a removed tag name."""
    removed = conn.execute(
        "DELETE FROM pending_tags WHERE tag_name = ?",
        (tag_name,),
    ).rowcount

    if commit:
        conn.commit()

    return removed


def rename_tag(conn: sqlite3.Connection, old_name: str, new_name: str, *, commit: bool = False) -> bool:
    """Rename a tag. Returns True if renamed, False if old_name not found.

    Raises ValueError if new_name already exists.
    """
    if get_tag_id(conn, new_name) is not None:
        raise ValueError(f"Tag '{new_name}' already exists")

    if get_tag_id(conn, old_name) is None:
        return False

    cur = conn.execute("UPDATE tags SET name = ? WHERE name = ?", (new_name, old_name))
    rename_pending_tag(conn, old_name, new_name)
    if commit:
        conn.commit()
    return cur.rowcount > 0


def delete_tag(conn: sqlite3.Connection, name: str, *, commit: bool = False) -> int:
    """Delete a tag and all its associations. Returns count of entity associations removed."""
    cur = conn.execute("SELECT id FROM tags WHERE name = ?", (name,))
    row = cur.fetchone()
    if not row:
        return -1  # tag not found

    tag_id = row["id"]

    # Delete all assignments from the polymorphic table
    cur = conn.execute("DELETE FROM tag_assignments WHERE tag_id = ?", (tag_id,))
    removed = cur.rowcount

    # Delete the tag itself
    conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,))
    delete_pending_tag(conn, name)

    if commit:
        conn.commit()
    return removed


def _tag_owner_participation(
    conn: sqlite3.Connection,
    tag_id: str,
    owner: str | None,
    *,
    others: bool,
) -> bool:
    """True when the tag has an assignment on an entity owned by ``owner``
    (``others=False``) or by anyone else (``others=True``).

    One arm per ownership join topology: conversation (direct), event kinds
    (events → conversation), block (event_content → events → conversation),
    workspace (participation — any conversation in the workspace).
    """
    if not owner:
        return False
    if not has_conversation_owners_table(conn):
        return False

    op = "!=" if others else "="
    event_kinds = ",".join(f"'{k}'" for k in sorted(EVENT_TAG_KINDS))
    arms = (
        # conversation-kind: direct ownership join
        "SELECT 1 FROM tag_assignments ta "
        "JOIN conversation_owners co ON co.conversation_id = ta.target_id "
        f"WHERE ta.tag_id = ? AND ta.target_kind = 'conversation' AND co.user_id {op} ? LIMIT 1",
        # event-kind: ownership via event → conversation
        "SELECT 1 FROM tag_assignments ta "
        "JOIN events e ON e.id = ta.target_id "
        "JOIN conversation_owners co ON co.conversation_id = e.conversation_id "
        f"WHERE ta.tag_id = ? AND ta.target_kind IN ({event_kinds}) "
        f"AND co.user_id {op} ? LIMIT 1",
        # block-kind: ownership via event_content → event → conversation
        "SELECT 1 FROM tag_assignments ta "
        "JOIN event_content ec ON ec.id = ta.target_id "
        "JOIN events e ON e.id = ec.event_id "
        "JOIN conversation_owners co ON co.conversation_id = e.conversation_id "
        f"WHERE ta.tag_id = ? AND ta.target_kind = 'block' AND co.user_id {op} ? LIMIT 1",
        # workspace-kind: participation — any conversation in the workspace
        "SELECT 1 FROM tag_assignments ta "
        "JOIN conversations c ON c.workspace_id = ta.target_id "
        "JOIN conversation_owners co ON co.conversation_id = c.id "
        f"WHERE ta.tag_id = ? AND ta.target_kind = 'workspace' AND co.user_id {op} ? LIMIT 1",
    )
    return any(conn.execute(sql, (tag_id, owner)).fetchone() for sql in arms)


def tag_used_by_other_owners(
    conn: sqlite3.Connection,
    tag_id: str,
    owner: str | None,
) -> bool:
    """Return True when a tag is associated with entities owned by other users."""
    return _tag_owner_participation(conn, tag_id, owner, others=True)


def owner_uses_tag(
    conn: sqlite3.Connection,
    tag_id: str,
    owner: str | None,
) -> bool:
    """Return True when this tag is associated with an entity ``owner`` owns.

    The owner-scoped analogue of the existence check in :func:`set_tag_pin`, and
    the positive inverse of :func:`tag_used_by_other_owners` (``co.user_id = ?``
    rather than ``!= ?``). ``list_tags`` is owner-scoped, so the pin write guards
    on the owner actually using the tag — otherwise a crafted request could pin a
    foreign tenant's tag and surface its name (a cross-tenant existence oracle),
    exactly as the workspace-pin participation guard prevents for workspaces.
    """
    return _tag_owner_participation(conn, tag_id, owner, others=False)


def ensure_tag_pins_table(conn: sqlite3.Connection) -> None:
    """Create the per-owner tag-pin table if absent. Idempotent.

    Pins are owner-scoped UI preference state (which tags a user keeps in their
    'pinned' zone). The ``tags`` table is global — it has no owner column — so a
    pin cannot live there without pinning a tag for *every* tenant. This mirrors
    how ``conversation_owners`` is handled: ensured on every write-open (see
    ``open_database``), guarded by :func:`has_tag_pins_table` on reads so a
    read-only open of a DB that has had no write since this shipped degrades to
    'nothing pinned' instead of raising 'no such table'.

    ``owner`` is stored as ``''`` for the unscoped/local (no-auth) case, matching
    the ``if owner`` scoping convention used everywhere else — keeping the column
    NOT NULL so the composite PRIMARY KEY de-dupes correctly (SQLite treats NULLs
    as distinct, which would let the same tag be pinned twice).
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tag_pins (
            owner      TEXT NOT NULL,
            tag_id     TEXT NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
            pinned_at  TEXT NOT NULL,
            PRIMARY KEY (owner, tag_id)
        )
        """
    )


def has_tag_pins_table(conn: sqlite3.Connection) -> bool:
    """Return True if the tag_pins table exists (created lazily on write-open)."""
    return table_exists(conn, "tag_pins")


def pin_tag(
    conn: sqlite3.Connection,
    *,
    owner: str | None,
    tag_id: str,
    pinned_at: str | None = None,
    commit: bool = False,
) -> bool:
    """Pin a tag for an owner. Returns True if newly pinned, False if already pinned."""
    ensure_tag_pins_table(conn)
    ts = pinned_at or datetime.now(UTC).isoformat()
    cur = conn.execute(
        "INSERT OR IGNORE INTO tag_pins (owner, tag_id, pinned_at) VALUES (?, ?, ?)",
        (owner or "", tag_id, ts),
    )
    if commit:
        conn.commit()
    return cur.rowcount > 0


def unpin_tag(
    conn: sqlite3.Connection,
    *,
    owner: str | None,
    tag_id: str,
    commit: bool = False,
) -> bool:
    """Unpin a tag for an owner. Returns True if a pin was removed."""
    if not has_tag_pins_table(conn):
        return False
    cur = conn.execute(
        "DELETE FROM tag_pins WHERE owner = ? AND tag_id = ?",
        (owner or "", tag_id),
    )
    if commit:
        conn.commit()
    return cur.rowcount > 0


# Join-chain shapes for list_tags' per-kind COUNT subqueries: how ta.target_id
# reaches conversations.started_at (for time filtering) / conversation_owners
# (for owner scoping). tool_call/exchange/prompt/response share the events
# anchor (an exchange's target_id is its prompt event's id); block descends
# one hop further via event_content. Kept private to this module — a global
# kind->join-chain map was judged DEFER, no next kind is coming.
_CHAIN_NONE = "none"  # target_id IS the conversation id (conversation kind)
_CHAIN_WORKSPACE = "workspace_reverse"  # target_id is a workspace id
_CHAIN_EVENT = "event"  # target_id is an events.id
_CHAIN_BLOCK = "block"  # target_id is an event_content.id

_CHAIN_JOINS: dict[str, tuple[list[str], str]] = {
    _CHAIN_NONE: (["JOIN conversations c ON c.id = ta.target_id"], "c.id"),
    _CHAIN_WORKSPACE: (["JOIN conversations c ON c.workspace_id = ta.target_id"], "c.id"),
    _CHAIN_EVENT: (
        ["JOIN events e ON e.id = ta.target_id", "JOIN conversations c ON c.id = e.conversation_id"],
        "e.conversation_id",
    ),
    _CHAIN_BLOCK: (
        [
            "JOIN event_content ec ON ec.id = ta.target_id",
            "JOIN events e ON e.id = ec.event_id",
            "JOIN conversations c ON c.id = e.conversation_id",
        ],
        "e.conversation_id",
    ),
}
# Whether since/before filtering means anything for this chain (a workspace
# assignment has no conversation anchor — time-invariant by design), and
# whether an owner predicate alone justifies the join (vs. `conversation`,
# where target_id is already usable directly with no join at all).
_CHAIN_TIME_CAPABLE = {_CHAIN_NONE: True, _CHAIN_WORKSPACE: False, _CHAIN_EVENT: True, _CHAIN_BLOCK: True}
_CHAIN_OWNER_NEEDS_JOIN = {_CHAIN_NONE: False, _CHAIN_WORKSPACE: True, _CHAIN_EVENT: True, _CHAIN_BLOCK: True}

# kind -> join-chain shape. Order determines column order in list_tags' SELECT.
_COUNT_KINDS: dict[str, str] = {
    "conversation": _CHAIN_NONE,
    "workspace": _CHAIN_WORKSPACE,
    "tool_call": _CHAIN_EVENT,
    "exchange": _CHAIN_EVENT,
    "prompt": _CHAIN_EVENT,
    "response": _CHAIN_EVENT,
    "block": _CHAIN_BLOCK,
}


def _tag_count_subquery(
    kind: str,
    chain: str,
    *,
    since: str | None,
    before: str | None,
    owner: str | None,
) -> tuple[str, list[object]]:
    """Build one ``(SELECT COUNT... )`` subquery for a list_tags count column."""
    time_capable = _CHAIN_TIME_CAPABLE[chain]
    needs_join = (bool(since or before) and time_capable) or (owner and _CHAIN_OWNER_NEEDS_JOIN[chain])

    joins: list[str] = []
    owner_col = "ta.target_id"
    select = "COUNT(*)"
    if needs_join:
        joins, owner_col = _CHAIN_JOINS[chain]
        if chain == _CHAIN_WORKSPACE:
            select = "COUNT(DISTINCT ta.target_id)"

    where = ["ta.tag_id = t.id", f"ta.target_kind = '{kind}'"]
    params: list[object] = []
    if owner:
        where.append(owner_predicate(owner_col))
        params.append(owner)
    if time_capable:
        if since:
            where.append("c.started_at >= ?")
            params.append(since)
        if before:
            where.append("c.started_at < ?")
            params.append(before)

    sql = f"SELECT {select} FROM tag_assignments ta {' '.join(joins)} WHERE {' AND '.join(where)}"
    return sql, params


def list_tags(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    before: str | None = None,
    owner: str | None = None,
) -> list[dict]:
    """List all tags with usage counts.

    Args:
        conn: Database connection.
        since: Only count associations where the conversation started after this ISO date.
        before: Only count associations where the conversation started before this ISO date.
        owner: Only count associations owned by this user_id.

    ``workspace_count`` ignores since/before: a workspace assignment has no
    conversation anchor, so a time-filtered workspace count has no coherent
    meaning. Every other count column is time-filtered.
    """
    if owner and not has_conversation_owners_table(conn):
        return []

    count_sqls: dict[str, str] = {}
    all_params: list[object] = []
    for kind, chain in _COUNT_KINDS.items():
        sql, params = _tag_count_subquery(kind, chain, since=since, before=before, owner=owner)
        count_sqls[kind] = sql
        all_params.extend(params)

    # pinned flag (owner-scoped). tag_pins is created lazily on a write-open and
    # may be absent on a read-only open of a DB unwritten since this shipped —
    # guard the join so the read degrades to "nothing pinned" rather than raising.
    if has_tag_pins_table(conn):
        pin_select = "(tp.tag_id IS NOT NULL)"
        pin_join = "LEFT JOIN tag_pins tp ON tp.tag_id = t.id AND tp.owner = ?"
        pin_params: list[object] = [owner or ""]
    else:
        pin_select = "0"
        pin_join = ""
        pin_params = []

    count_columns = ",\n            ".join(
        f"({count_sqls[kind]}) as {kind}_count" for kind in _COUNT_KINDS
    )
    sql = f"""
        SELECT
            t.name,
            t.description,
            t.created_at,
            {count_columns},
            {pin_select} as pinned
        FROM tags t
        {pin_join}
        ORDER BY t.name
    """
    all_params.extend(pin_params)

    cur = conn.execute(sql, all_params)
    count_columns_out = [f"{kind}_count" for kind in _COUNT_KINDS]
    rows = [
        {
            "name": row["name"],
            "description": row["description"],
            "created_at": row["created_at"],
            **{col: row[col] for col in count_columns_out},
            "pinned": bool(row["pinned"]),
        }
        for row in cur.fetchall()
    ]
    if owner:
        # Drop tags this owner doesn't use — but never a pinned one, or the pin
        # would orphan: the tag vanishes from the owner's view yet the tag_pins
        # row persists (untagging doesn't cascade), leaving it impossible to
        # unpin. A pinned-but-unused tag stays, shown with a zero dominant count.
        rows = [r for r in rows if r["pinned"] or any(r[col] for col in count_columns_out)]
    return rows


def tag_activity_series(
    conn: sqlite3.Connection,
    *,
    weeks: int = 12,
    owner: str | None = None,
) -> dict[str, list[int]]:
    """Per-tag activity sparkline: distinct conversations bearing each tag,
    bucketed by conversation ``started_at`` into ``weeks`` week-buckets.

    The window ends at the most recent conversation (data-relative, not
    wall-clock ``now()``) so the series is deterministic and testable. Returns
    ``{tag_name: [oldest, ..., newest]}`` of length ``weeks``; tags with no
    activity in the window are omitted. Owner-scoped when ``owner`` is set.

    A conversation "bears" a tag when the tag is applied to the conversation
    directly (``target_kind='conversation'``), to any of its events
    (tool_call/prompt/response/exchange), or to a content block of one — the
    union of the association paths the flat counts in :func:`list_tags` keep
    separate.
    """
    if owner and not has_conversation_owners_table(conn):
        return {}

    ref_where = f" WHERE {owner_predicate('c.id')}" if owner else ""
    owner_params = [owner] if owner else []
    ref = conn.execute(
        f"SELECT MAX(c.started_at) FROM conversations c{ref_where}",
        owner_params,
    ).fetchone()[0]
    if not ref:
        return {}

    owner_clause = f" AND {owner_predicate('c.id')}" if owner else ""
    rows = conn.execute(
        f"""
        SELECT t.name AS name,
               CAST((julianday(?) - julianday(c.started_at)) / 7 AS INTEGER) AS weeks_ago,
               COUNT(DISTINCT tc.conversation_id) AS n
        FROM (
            SELECT ta.tag_id AS tag_id, ta.target_id AS conversation_id
            FROM tag_assignments ta
            WHERE ta.target_kind = 'conversation'
            UNION
            SELECT ta.tag_id AS tag_id, e.conversation_id AS conversation_id
            FROM tag_assignments ta
            JOIN events e ON e.id = ta.target_id
            WHERE ta.target_kind IN ('tool_call', 'prompt', 'response', 'exchange')
            UNION
            SELECT ta.tag_id AS tag_id, e.conversation_id AS conversation_id
            FROM tag_assignments ta
            JOIN event_content ec ON ec.id = ta.target_id
            JOIN events e ON e.id = ec.event_id
            WHERE ta.target_kind = 'block'
        ) tc
        JOIN tags t ON t.id = tc.tag_id
        JOIN conversations c ON c.id = tc.conversation_id
        WHERE julianday(?) - julianday(c.started_at) < ?{owner_clause}
        GROUP BY t.name, weeks_ago
        """,
        [ref, ref, weeks * 7, *owner_params],
    ).fetchall()

    series: dict[str, list[int]] = {}
    for r in rows:
        wk = r["weeks_ago"]
        if wk is None or wk < 0 or wk >= weeks:
            continue
        series.setdefault(r["name"], [0] * weeks)[weeks - 1 - wk] = r["n"]
    return series


def list_tags_by_workspace(
    conn: sqlite3.Connection,
    *,
    target_kinds: tuple[str, ...] | None = None,
    prefix: str | None = None,
    workspace_filter: str | None = None,
    owner: str | None = None,
    all_tags: tuple[str, ...] | None = None,
    limit: int = 20,
) -> list[dict]:
    """Tag counts grouped by workspace, resolved through events.

    target_kinds filters to specific event kinds (tool_call, prompt, response,
    exchange). Conversation-level tags are excluded — they are not event-backed.
    all_tags restricts the count to events whose target_id carries every
    listed tag (AND filter). Workspaces are ranked by total count descending
    and capped at `limit` (default 20; pass 0 or negative for no cap).
    """
    if owner and not has_conversation_owners_table(conn):
        return []

    where: list[str] = []
    params: list[object] = []

    if prefix:
        where.append("t.name LIKE ?")
        params.append(f"{prefix}%")
    if target_kinds:
        placeholders = ", ".join("?" * len(target_kinds))
        where.append(f"ta.target_kind IN ({placeholders})")
        params.extend(target_kinds)
    if workspace_filter:
        where.append("w.path LIKE ?")
        params.append(f"%{workspace_filter}%")
    if owner:
        where.append(owner_predicate("e.conversation_id"))
        params.append(owner)
    if all_tags:
        placeholders = ", ".join("?" * len(all_tags))
        where.append(
            "ta.target_id IN (SELECT ta2.target_id FROM tag_assignments ta2 "
            f"JOIN tags t2 ON t2.id = ta2.tag_id WHERE t2.name IN ({placeholders}) "
            "GROUP BY ta2.target_id HAVING COUNT(DISTINCT t2.name) = ?)"
        )
        params.extend(all_tags)
        params.append(len(all_tags))

    where_clause = f"WHERE {' AND '.join(where)}" if where else ""

    rows = conn.execute(
        f"""
        SELECT
            COALESCE(w.path, '(no workspace)') as workspace,
            t.name as tag,
            ta.target_kind as target_kind,
            COUNT(ta.id) as count
        FROM tag_assignments ta
        JOIN tags t ON t.id = ta.tag_id
        JOIN events e ON e.id = ta.target_id
        JOIN conversations c ON c.id = e.conversation_id
        LEFT JOIN workspaces w ON w.id = c.workspace_id
        {where_clause}
        GROUP BY w.id, t.id, ta.target_kind
        ORDER BY workspace, count DESC
        """,
        params,
    ).fetchall()

    seen: list[str] = []
    by_workspace: dict[str, list[dict]] = {}
    for row in rows:
        ws = row["workspace"]
        if ws not in by_workspace:
            seen.append(ws)
            by_workspace[ws] = []
        by_workspace[ws].append({
            "name": row["tag"],
            "count": row["count"],
            "target_kind": row["target_kind"],
        })

    result = []
    for ws in seen:
        tags = by_workspace[ws]
        result.append({
            "workspace": ws,
            "total": sum(t["count"] for t in tags),
            "tags": tags,
        })
    result.sort(key=lambda r: r["total"], reverse=True)
    if limit > 0:
        result = result[:limit]
    return result


def tag_shell_command(
    conn: sqlite3.Connection,
    tool_call_id: str,
    tool_name: str,
    input_data: dict | None,
    *,
    _cache: dict | None = None,
) -> str | None:
    """Tag a shell.execute tool call with its category at ingest time.

    Args:
        conn: Database connection
        tool_call_id: The tool_call's event ULID
        tool_name: Canonical tool name (e.g., "shell.execute")
        input_data: The tool call input dict

    Returns:
        The category name if tagged, None otherwise.
    """
    from siftd.domain.shell_categories import (
        SHELL_TAG_PREFIX,
        categorize_shell_command,
    )

    if tool_name != "shell.execute":
        return None

    if not input_data:
        return None

    # Extract command
    cmd = input_data.get("command") or input_data.get("cmd") or ""
    if not cmd:
        return None

    # Categorize
    category = categorize_shell_command(cmd)
    if not category:
        return None

    # Get or create tag and apply
    tag_name = f"{SHELL_TAG_PREFIX}{category}"
    tag_id = get_or_create_tag(conn, tag_name, _cache=_cache)
    apply_tag(conn, "tool_call", tool_call_id, tag_id)

    return category


def is_shell_tag_rederived(tag_name: str, tool_name: str | None, input_json: str | None) -> bool:
    """Whether a re-parse recomputes this tool-call tag, so it is not user data.

    The schema records no origin for a tag assignment, and the tag name alone
    cannot prove one: ``shell:<category>`` is also a name a person may apply by
    hand. So this asks the question the re-parse answers: would
    :func:`tag_shell_command` apply this same name to this same call? It
    re-runs the categorizer on the stored input. True means the replacement
    reproduces the tag and loses nothing; False means the tag is user data
    (or derived from something that has since changed).

    Mirrors :func:`tag_shell_command` exactly, including its canonical-name
    gate (``shell.execute``) and its command lookup (``command`` then ``cmd``).
    """
    from siftd.domain.shell_categories import SHELL_TAG_PREFIX, categorize_shell_command

    if tool_name != "shell.execute" or not tag_name.startswith(SHELL_TAG_PREFIX):
        return False
    try:
        data = json.loads(input_json) if input_json else None
    except json.JSONDecodeError:
        return False
    if not isinstance(data, dict):
        return False
    cmd = data.get("command") or data.get("cmd") or ""
    return categorize_shell_command(cmd) == tag_name[len(SHELL_TAG_PREFIX):]


DERIVATIVE_TAG = "siftd:derivative"
# Codex and Claude Code qualify MCP names with double underscores. OpenCode
# joins the configured server and advertised tool names with one underscore.
_SIFTD_MCP_READ_TOOLS = frozenset(
    prefix + tool
    for prefix in ("mcp__siftd__", "siftd_")
    for tool in MCP_RETRIEVAL_TOOLS
)
DERIVATIVE_TOOL_NAMES = _SIFTD_MCP_READ_TOOLS | {"shell.execute", "skill.invoke", "codemode"}
_CODEMODE_MCP_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(t) for t in sorted(_SIFTD_MCP_READ_TOOLS)) + r")\b"
)
_SIFTD_SHELL_RETRIEVAL_SUBCOMMANDS = frozenset({"ask", "query", "search"})
_SHELL_SEPARATORS = frozenset({"&&", "||", ";", "|", "|&", "&", "\n", "(", ")"})
_SHELL_LEADING_KEYWORDS = frozenset({"!", "then", "do", "else", "elif", "{"})
_SHELL_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_SHELL_REDIR_RE = re.compile(r"^(?:\d*)(?:>>?|<<-?|<<<|<>|>\||<&|>&|&>>?)$")
_PYTHON_BIN_RE = re.compile(r"^python(?:\d+(?:\.\d+)*)?$")
_ENV_VALUE_FLAGS = frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"})
_UV_GLOBAL_VALUE_FLAGS = frozenset({
    "--project", "--directory", "-C", "--config-file", "--cache-dir",
    "--python-preference", "--python-fetch", "--color",
})
_UV_RUN_VALUE_FLAGS = frozenset({
    "--with", "-w", "--with-editable", "--with-requirements", "--python", "-p",
    "--package", "--directory", "-C", "--project", "--group", "--only-group",
    "--no-group", "--extra", "--env-file", "--from", "--index", "--default-index",
    "--index-url", "--extra-index-url", "--module", "-m", "--script", "-s", "--gui-script",
})
_PYTHON_VALUE_FLAGS = frozenset({"-W", "-X", "--check-hash-based-pycs"})


def _tokenize_shell_lines(cmd: str) -> list[list[str]]:
    """Tokenize a shell command into lines of shlex tokens, skipping heredoc bodies."""
    lex = shlex.shlex(cmd, posix=True, punctuation_chars="();<>|&\n")
    lex.whitespace_split = True
    lex.whitespace = " \t\r"
    lex.commenters = ""
    tokens = list(lex)

    lines: list[list[str]] = []
    cur: list[str] = []
    for tok in tokens:
        if tok == "\n":
            lines.append(cur)
            cur = []
        else:
            cur.append(tok)
    if cur:
        lines.append(cur)

    # Filter out heredoc body lines when << DELIM or <<- DELIM appears on a command line.
    filtered: list[list[str]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        filtered.append(line)
        heredoc_delims: list[tuple[str, bool]] = []
        j = 0
        while j < len(line) - 1:
            if line[j] in ("<<", "<<-"):
                heredoc_delims.append((line[j + 1], line[j] == "<<-"))
                j += 2
            else:
                j += 1
        i += 1
        for delim, strip_tabs in heredoc_delims:
            while i < len(lines):
                body = lines[i]
                i += 1
                if len(body) == 1:
                    candidate = body[0].lstrip("\t") if strip_tabs else body[0]
                    if candidate == delim:
                        break
    return filtered


def _split_simple_commands(cmd: str) -> list[list[str]]:
    """Split a shell command string into simple command token lists."""
    try:
        lines = _tokenize_shell_lines(cmd)
    except ValueError:
        return []

    commands: list[list[str]] = []
    for line in lines:
        cur: list[str] = []
        for tok in line:
            if tok in _SHELL_SEPARATORS:
                if cur:
                    commands.append(cur)
                    cur = []
            else:
                cur.append(tok)
        if cur:
            commands.append(cur)
    return commands


def _siftd_subcommand(args: list[str]) -> str | None:
    """Return the subcommand after global flags on ``siftd``, or None."""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in ("-h", "--help", "--version"):
            return None
        if tok in ("--db", "--color"):
            i += 2
            continue
        if tok.startswith("--db=") or tok.startswith("--color="):
            i += 1
            continue
        if tok == "--":
            i += 1
            return args[i] if i < len(args) else None
        if tok.startswith("-"):
            i += 1
            continue
        return tok
    return None


def _python_siftd_subcommand(args: list[str]) -> str | None:
    """Return the subcommand for ``python -m siftd ...``, or None."""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in ("-c", "-"):
            return None
        if tok == "-m":
            if i + 1 >= len(args) or args[i + 1] not in ("siftd", "siftd.cli"):
                return None
            return _siftd_subcommand(args[i + 2 :])
        if tok.startswith("-m"):
            mod = tok[2:]
            if mod not in ("siftd", "siftd.cli"):
                return None
            return _siftd_subcommand(args[i + 1 :])
        if tok in _PYTHON_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return None
    return None


def _uv_run_target(args: list[str]) -> list[str] | None:
    """Extract `[cmd, ...]` invoked by `uv run ...`, or None."""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in _UV_GLOBAL_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        if tok != "run":
            return None
        i += 1
        break
    else:
        return None

    while i < len(args):
        tok = args[i]
        if tok == "--":
            return args[i + 1 :] or None
        if tok in _UV_RUN_VALUE_FLAGS:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return args[i:]
    return None


def _is_siftd_retrieval_invocation(tokens: list[str]) -> bool:
    """Check whether one simple command token list invokes a retrieval command."""
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok in _SHELL_LEADING_KEYWORDS or _SHELL_ENV_ASSIGN_RE.match(tok):
            i += 1
            continue
        if _SHELL_REDIR_RE.match(tok):
            i += 2
            continue
        base = os.path.basename(tok)
        if base == "env":
            i += 1
            while i < n:
                etok = tokens[i]
                if etok == "--":
                    i += 1
                    break
                if etok in _ENV_VALUE_FLAGS:
                    i += 2
                    continue
                if etok.startswith("-") or _SHELL_ENV_ASSIGN_RE.match(etok):
                    i += 1
                    continue
                break
            continue
        if base in ("command", "exec", "nohup", "time"):
            i += 1
            while i < n and tokens[i].startswith("-"):
                if base == "command" and tokens[i] in ("-v", "-V"):
                    return False
                i += 1
            continue
        break

    if i >= n:
        return False

    exe = os.path.basename(tokens[i])
    rest = tokens[i + 1 :]
    if exe == "siftd":
        sub = _siftd_subcommand(rest)
    elif exe == "uv":
        target = _uv_run_target(rest)
        if not target:
            return False
        return _is_siftd_retrieval_invocation(target)
    elif _PYTHON_BIN_RE.match(exe):
        sub = _python_siftd_subcommand(rest)
    else:
        return False

    return sub in _SIFTD_SHELL_RETRIEVAL_SUBCOMMANDS


def _is_siftd_retrieval_shell_command(cmd: str) -> bool:
    """Return True if *cmd* executes a retrieval command."""
    if "siftd" not in cmd:
        return False
    return any(_is_siftd_retrieval_invocation(tokens) for tokens in _split_simple_commands(cmd))


def is_derivative_tool_call(tool_name: str, input_data: dict | None) -> bool:
    """Check if a tool call indicates a derivative exchange.

    Detect siftd's MCP retrieval tools (direct or inside Pi's ``codemode``),
    shell commands invoking ``siftd ask``, ``siftd query``, or ``siftd search``,
    and invocations of the ``siftd`` skill.
    """
    if tool_name in _SIFTD_MCP_READ_TOOLS:
        return True

    if not input_data:
        return False

    if tool_name == "shell.execute":
        cmd = input_data.get("command") or input_data.get("cmd") or ""
        return isinstance(cmd, str) and _is_siftd_retrieval_shell_command(cmd)

    if tool_name == "skill.invoke":
        skill = input_data.get("skill") or ""
        return skill == "siftd"

    if tool_name == "codemode":
        code = input_data.get("code")
        return isinstance(code, str) and bool(_CODEMODE_MCP_RE.search(code))

    return False


def tag_preamble_turn(
    conn: sqlite3.Connection,
    conversation_id: str,
    *,
    tag_id: str | None = None,
    _cache: dict | None = None,
) -> int:
    """Apply ``siftd:derivative`` to every preamble response in *conversation_id*."""
    resolved_tag_id = tag_id or get_or_create_tag(conn, DERIVATIVE_TAG, _cache=_cache)
    rows = conn.execute(
        f"SELECT id FROM events WHERE conversation_id = ? AND ({PREAMBLE_RESPONSE_SQL})",
        (conversation_id,),
    ).fetchall()
    applied = 0
    for row in rows:
        if apply_tag(conn, "response", row["id"], resolved_tag_id) is not None:
            applied += 1
    return applied


def tag_derivative_exchange(
    conn: sqlite3.Connection,
    prompt_id: str | None,
    response_id: str,
    tool_name: str,
    input_data: dict | None,
    *,
    _cache: dict | None = None,
) -> bool:
    """Tag the exchange (or whole preamble turn) as derivative if a tool call matches.

    Called at ingest time for each tool call. Anchors the ``siftd:derivative``
    tag on the exchange's prompt (``target_kind='exchange'``), or on every
    response of the preamble turn (``target_kind='response'``) when the call
    occurs in a prompt-less preamble turn.

    Returns True if any tag was newly applied.
    """
    if not is_derivative_tool_call(tool_name, input_data):
        return False

    tag_id = get_or_create_tag(conn, DERIVATIVE_TAG, _cache=_cache)
    if prompt_id is not None:
        result = apply_tag(conn, "exchange", prompt_id, tag_id)
        return result is not None

    applied = apply_tag(conn, "response", response_id, tag_id) is not None
    row = conn.execute(
        "SELECT conversation_id FROM events WHERE id = ?",
        (response_id,),
    ).fetchone()
    if row is not None:
        if tag_preamble_turn(conn, row["conversation_id"], tag_id=tag_id, _cache=_cache) > 0:
            applied = True
    return applied


def rederived_derivative_targets(
    conn: sqlite3.Connection,
    conversation_id: str,
) -> set[tuple[str, str]]:
    """Return ``(target_kind, target_id)`` pairs re-derived as derivative for *conversation_id*."""
    if not table_exists(conn, "tools"):
        return set()

    placeholders = ",".join("?" for _ in DERIVATIVE_TOOL_NAMES)
    tool_ids = [
        row["id"]
        for row in conn.execute(
            f"SELECT id FROM tools WHERE name IN ({placeholders})",
            sorted(DERIVATIVE_TOOL_NAMES),
        )
    ]
    if not tool_ids:
        return set()

    id_placeholders = ",".join("?" for _ in tool_ids)
    targets: set[tuple[str, str]] = set()
    has_preamble = False
    for row in conn.execute(
        f"""
        SELECT tc.parent_id AS response_id,
               r.parent_id AS prompt_id,
               etc.input,
               t.name AS tool_name
        FROM events tc
        JOIN event_tool_call etc ON etc.event_id = tc.id
        JOIN tools t ON t.id = etc.tool_id
        LEFT JOIN events r ON r.id = tc.parent_id
        WHERE tc.conversation_id = ?
          AND tc.kind = 'tool_call'
          AND etc.tool_id IN ({id_placeholders})
        """,
        (conversation_id, *tool_ids),
    ).fetchall():
        raw_input = row["input"]
        data = parse_json(raw_input) if isinstance(raw_input, str) else raw_input
        if not is_derivative_tool_call(row["tool_name"], data if isinstance(data, dict) else None):
            continue
        if row["prompt_id"] is not None:
            targets.add(("exchange", row["prompt_id"]))
        else:
            has_preamble = True
            if row["response_id"] is not None:
                targets.add(("response", row["response_id"]))

    if has_preamble:
        for prow in conn.execute(
            f"SELECT id FROM events WHERE conversation_id = ? AND ({PREAMBLE_RESPONSE_SQL})",
            (conversation_id,),
        ).fetchall():
            targets.add(("response", prow["id"]))

    return targets


def fetch_derivative_event_ids(
    conn: sqlite3.Connection,
    *,
    conversation_ids: set[str] | frozenset[str] | None = None,
) -> set[str]:
    """Return event IDs belonging to derivative exchanges or directly tagged events.

    When *conversation_ids* is provided and small, drives from ``events`` via
    ``idx_events_conversation_kind`` so scoped queries avoid scanning all
    derivative tags across the corpus.
    """
    if conversation_ids is not None and not conversation_ids:
        return set()
    if not table_exists(conn, "tags") or not table_exists(conn, "tag_assignments"):
        return set()
    tag_id = get_tag_id(conn, DERIVATIVE_TAG)
    if tag_id is None:
        return set()

    if conversation_ids is not None and len(conversation_ids) <= 2000:
        out: set[str] = set()
        ordered = sorted(conversation_ids)
        batch_size = 450
        for i in range(0, len(ordered), batch_size):
            batch = ordered[i : i + batch_size]
            ph = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"""
                SELECT e.id AS event_id
                FROM events e
                CROSS JOIN tag_assignments ta ON ta.target_id = e.id
                WHERE e.conversation_id IN ({ph})
                  AND ta.tag_id = ?
                  AND ta.target_kind IN ('exchange', 'prompt', 'response')
                UNION
                SELECT r.id AS event_id
                FROM events e
                CROSS JOIN tag_assignments ta ON ta.target_id = e.id
                JOIN events r ON r.parent_id = e.id
                WHERE e.conversation_id IN ({ph})
                  AND ta.tag_id = ?
                  AND ta.target_kind = 'exchange'
                  AND r.kind = 'response'
                """,
                (*batch, tag_id, *batch, tag_id),
            ).fetchall()
            out.update(row["event_id"] for row in rows)
        return out

    rows = conn.execute(
        """
        SELECT ta.target_id AS event_id
        FROM tag_assignments ta
        WHERE ta.tag_id = ? AND ta.target_kind IN ('exchange', 'prompt', 'response')
        UNION
        SELECT e.id AS event_id
        FROM tag_assignments ta
        JOIN events e ON e.parent_id = ta.target_id
        WHERE ta.tag_id = ? AND ta.target_kind = 'exchange' AND e.kind = 'response'
        """,
        (tag_id, tag_id),
    ).fetchall()
    return {row["event_id"] for row in rows}


@dataclass(frozen=True)
class DerivativeTagPlan:
    """Re-derivation plan for exchange-level ``siftd:derivative`` tags."""

    missing_targets: tuple[tuple[str, str], ...] = ()
    convertible_conv_ids: tuple[str, ...] = ()
    unconvertible_conv_ids: tuple[str, ...] = ()


def plan_derivative_tags(conn: sqlite3.Connection) -> DerivativeTagPlan:
    """Compare detected derivative exchanges against stored ``siftd:derivative`` tags."""
    if not table_exists(conn, "tools") or not table_exists(conn, "tag_assignments"):
        return DerivativeTagPlan()

    already_tagged: set[tuple[str, str]] = set()
    legacy_convs: set[str] = set()
    tag_id = get_tag_id(conn, DERIVATIVE_TAG) if table_exists(conn, "tags") else None
    if tag_id is not None:
        cur_tags = conn.execute(
            "SELECT target_kind, target_id FROM tag_assignments "
            "WHERE tag_id = ? AND target_kind IN ('exchange', 'response', 'conversation')",
            (tag_id,),
        )
        while batch := cur_tags.fetchmany(500):
            for row in batch:
                kind = row["target_kind"]
                if kind == "conversation":
                    legacy_convs.add(row["target_id"])
                else:
                    already_tagged.add((kind, row["target_id"]))

    placeholders = ",".join("?" for _ in DERIVATIVE_TOOL_NAMES)
    direct_tool_ids: list[str] = []
    inspect_tool_ids: list[str] = []
    for row in conn.execute(
        f"SELECT id, name FROM tools WHERE name IN ({placeholders})",
        sorted(DERIVATIVE_TOOL_NAMES),
    ):
        if row["name"] in _SIFTD_MCP_READ_TOOLS:
            direct_tool_ids.append(row["id"])
        else:
            inspect_tool_ids.append(row["id"])

    detected_targets: set[tuple[str, str]] = set()
    reproducible_convs: set[str] = set()
    derivative_preamble_convs: set[str] = set()

    if direct_tool_ids:
        id_placeholders = ",".join("?" for _ in direct_tool_ids)
        cur_direct = conn.execute(
            f"""
            SELECT tc.conversation_id,
                   tc.parent_id AS response_id,
                   r.parent_id AS prompt_id
            FROM event_tool_call etc
            JOIN events tc ON tc.id = etc.event_id
            LEFT JOIN events r ON r.id = tc.parent_id
            WHERE etc.tool_id IN ({id_placeholders})
              AND tc.kind = 'tool_call'
            """,
            direct_tool_ids,
        )
        while batch := cur_direct.fetchmany(500):
            for row in batch:
                reproducible_convs.add(row["conversation_id"])
                if row["prompt_id"] is not None:
                    detected_targets.add(("exchange", row["prompt_id"]))
                elif row["response_id"] is not None:
                    detected_targets.add(("response", row["response_id"]))
                    derivative_preamble_convs.add(row["conversation_id"])

    if inspect_tool_ids:
        id_placeholders = ",".join("?" for _ in inspect_tool_ids)
        skip_tagged_clause = ""
        params: list[object] = [*inspect_tool_ids]
        if tag_id is not None:
            skip_tagged_clause = """
              AND NOT (
                  r.parent_id IS NOT NULL
                  AND EXISTS (
                      SELECT 1 FROM tag_assignments ta
                      WHERE ta.tag_id = ? AND ta.target_kind = 'exchange' AND ta.target_id = r.parent_id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM tag_assignments ta
                      WHERE ta.tag_id = ? AND ta.target_kind = 'conversation' AND ta.target_id = tc.conversation_id
                  )
              )"""
            params.extend((tag_id, tag_id))
        cur_inspect = conn.execute(
            f"""
            SELECT tc.conversation_id,
                   tc.parent_id AS response_id,
                   r.parent_id AS prompt_id,
                   etc.input,
                   t.name AS tool_name
            FROM event_tool_call etc
            JOIN events tc ON tc.id = etc.event_id
            JOIN tools t ON t.id = etc.tool_id
            LEFT JOIN events r ON r.id = tc.parent_id
            WHERE etc.tool_id IN ({id_placeholders})
              AND tc.kind = 'tool_call'
              AND etc.input LIKE '%siftd%'{skip_tagged_clause}
            """,
            params,
        )
        while batch := cur_inspect.fetchmany(500):
            for row in batch:
                raw_input = row["input"]
                data = parse_json(raw_input) if isinstance(raw_input, str) else raw_input
                if not is_derivative_tool_call(row["tool_name"], data if isinstance(data, dict) else None):
                    continue
                reproducible_convs.add(row["conversation_id"])
                if row["prompt_id"] is not None:
                    detected_targets.add(("exchange", row["prompt_id"]))
                elif row["response_id"] is not None:
                    detected_targets.add(("response", row["response_id"]))
                    derivative_preamble_convs.add(row["conversation_id"])

    if derivative_preamble_convs:
        for conv_id in sorted(derivative_preamble_convs):
            for prow in conn.execute(
                f"SELECT id FROM events WHERE conversation_id = ? AND ({PREAMBLE_RESPONSE_SQL})",
                (conv_id,),
            ).fetchall():
                detected_targets.add(("response", prow["id"]))

    return DerivativeTagPlan(
        missing_targets=tuple(sorted(detected_targets - already_tagged)),
        convertible_conv_ids=tuple(sorted(legacy_convs & reproducible_convs)),
        unconvertible_conv_ids=tuple(sorted(legacy_convs - reproducible_convs)),
    )
