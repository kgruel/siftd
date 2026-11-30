"""Main-database reads the atlas survey needs: who may see what, where each conversation ran, its kin, the tool vocabulary."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence

from siftd.domain.models import CONTAINMENT_KINDS
from siftd.storage.links import get_conversation_children, get_conversation_links
from siftd.storage.sql_helpers import batched_in_query, has_conversation_owners_table, owner_predicate, table_exists


def conversations_fingerprint(conn: sqlite3.Connection) -> tuple:
    """Changes whenever a conversation, an owner or a lineage edge is added or removed."""
    head = tuple(conn.execute("SELECT COUNT(*), MAX(rowid) FROM conversations").fetchone())
    owners = (
        tuple(conn.execute("SELECT COUNT(*), MAX(rowid) FROM conversation_owners").fetchone())
        if has_conversation_owners_table(conn) else ()
    )
    links = (
        tuple(conn.execute("SELECT COUNT(*), MAX(rowid) FROM conversation_links").fetchone())
        if table_exists(conn, "conversation_links") else ()
    )
    return (*head, *owners, *links)


def visible_conversation_ids(conn: sqlite3.Connection, *, owner: str | None = None) -> list[str]:
    """Every conversation ``owner`` may see (all of them with no owner), sorted by id.

    An owner on a database with no ownership table sees nothing, as every
    other owner-scoped read answers.
    """
    if owner is None:
        rows = conn.execute("SELECT id FROM conversations ORDER BY id")
    elif not has_conversation_owners_table(conn):
        return []
    else:
        rows = conn.execute(f"SELECT id FROM conversations WHERE {owner_predicate('id')} ORDER BY id", (owner,))
    return [row[0] for row in rows]


def conversation_grounds(conn: sqlite3.Connection, conversation_ids: Sequence[str]) -> dict[str, tuple[str | None, str | None]]:
    """``id -> (workspace path, harness name)`` for each conversation; either is None when unknown."""
    rows = batched_in_query(
        conn,
        "SELECT c.id, w.path, h.name FROM conversations c"
        " LEFT JOIN workspaces w ON w.id = c.workspace_id"
        " LEFT JOIN harnesses h ON h.id = c.harness_id"
        " WHERE c.id IN ({placeholders})",
        list(conversation_ids),
    )
    return {row[0]: (row[1], row[2]) for row in rows}


def workspace_paths(conn: sqlite3.Connection) -> list[str]:
    """Every workspace path recorded."""
    return [row[0] for row in conn.execute("SELECT path FROM workspaces WHERE path IS NOT NULL")]


def tool_names(conn: sqlite3.Connection) -> list[str]:
    """Every tool name the archive has recorded a call to."""
    return [row[0] for row in conn.execute("SELECT name FROM tools WHERE name IS NOT NULL")]


def harness_names(conn: sqlite3.Connection) -> list[str]:
    """Every harness name."""
    return [row[0] for row in conn.execute("SELECT name FROM harnesses WHERE name IS NOT NULL")]


def kin_edges(
    conn: sqlite3.Connection, conversation_ids: Sequence[str], *, owner: str | None = None,
) -> list[tuple[str, str, str]]:
    """Every stored lineage edge among ``conversation_ids``: ``(child, kind, parent)`` with both visible.

    ``kind`` is ``subagent`` (the child ran inside the parent) or what it
    continues (``fork``, ``resume``, ``branch``). A dangling edge (a parent never
    stored, or not visible to ``owner``) is left out.
    """
    wanted = set(conversation_ids)
    out = []
    for child, edges in get_conversation_links(conn, list(conversation_ids), owner=owner).items():
        for edge in edges:
            if edge.parent_id and edge.parent_id in wanted and edge.parent_id != child:
                out.append((child, "subagent" if edge.kind in CONTAINMENT_KINDS else edge.kind, edge.parent_id))
    return out


_KIN_RANK = {"parent": 0, "child": 1, "fork": 2, "sibling": 3}


def kin_of(conn: sqlite3.Connection, conversation_id: str, *, owner: str | None = None) -> dict[str, str]:
    """Each visible conversation of ``conversation_id``'s kin, by relation.

    ``parent`` (the conversation it ran inside), ``child`` (one that ran inside
    it), ``fork`` (either continues the other: fork, resume or branch) and
    ``sibling`` (another sub-agent of its parent). Where two relations hold, the
    first of that list wins.
    """
    out: dict[str, str] = {}

    def note(other: str | None, relation: str) -> None:
        if other and other != conversation_id and _KIN_RANK[relation] < _KIN_RANK.get(out.get(other, ""), 9):
            out[other] = relation

    parents = []
    for edge in get_conversation_links(conn, [conversation_id], owner=owner).get(conversation_id, []):
        if edge.kind in CONTAINMENT_KINDS:
            note(edge.parent_id, "parent")
            if edge.parent_id:
                parents.append(edge.parent_id)
        else:
            note(edge.parent_id, "fork")
    for child in get_conversation_children(conn, [conversation_id], owner=owner):
        note(child.conversation_id, "child" if child.kind in CONTAINMENT_KINDS else "fork")
    if parents:
        for sibling in get_conversation_children(conn, parents, kind="subagent", owner=owner):
            note(sibling.conversation_id, "sibling")
    return out
