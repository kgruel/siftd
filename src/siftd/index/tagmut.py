"""Locked in-place live tag mutations backed by durable per-device annotations logs."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from siftd.annotations import AnnotationState, append_annotation
from siftd.index import schema as idx_schema
from siftd.index._db import IndexBusyError, IndexUnavailableError, is_sqlite_busy, resolve_session_row
from siftd.index.tags import (
    parse_global_tag_names,
    plan_entity_tag_mutation,
    plan_global_tag_mutation,
    resolve_tag_action,
)


def _tag_visible(conn: sqlite3.Connection, tag: str, owner: str | None) -> bool:
    sql, args = (
        ("SELECT 1 FROM session_tags WHERE tag = ? LIMIT 1", (tag,))
        if owner is None
        else (
            (
                "SELECT 1 FROM session_tags st JOIN session_owners so ON so.session_id = st.session_id WHERE st.tag = "
                "? AND so.owner = ? LIMIT 1"
            ),
            (tag, owner),
        )
    )
    return conn.execute(sql, args).fetchone() is not None


def _tags_visible_elsewhere(
    conn: sqlite3.Connection, tags: Sequence[str], *, exclude_session_id: str, owner: str | None
) -> set[str]:
    unique_tags = sorted({str(t).strip() for t in tags if str(t).strip()})
    if not unique_tags:
        return set()
    if owner is None:
        rows = conn.execute(
            "SELECT DISTINCT tag FROM session_tags WHERE session_id != ? AND tag IN (SELECT value FROM json_each(?))",
            (exclude_session_id, json.dumps(unique_tags)),
        )
    else:
        rows = conn.execute(
            "SELECT DISTINCT st.tag FROM session_tags st "
            "JOIN session_owners so ON so.session_id = st.session_id "
            "WHERE st.session_id != ? AND so.owner = ? AND st.tag IN (SELECT value FROM json_each(?))",
            (exclude_session_id, owner, json.dumps(unique_tags)),
        )
    return {str(r[0]) for r in rows}


def _tag_targets_exclusive(conn: sqlite3.Connection, tag: str, owner: str | None) -> list[tuple[str, str]]:
    rows = conn.execute(
        (
            "SELECT s.id, s.canonical_ref FROM session_tags st JOIN sessions s ON s.id = st.session_id WHERE st.tag = "
            "? ORDER BY s.id"
        ),
        (tag,),
    ).fetchall()
    if not rows:
        return []
    if owner is not None:
        owned = {str(r[0]) for r in conn.execute("SELECT session_id FROM session_owners WHERE owner = ?", (owner,))}
        if any(str(r["id"]) not in owned for r in rows):
            return []
    return [(str(r["id"]), str(r["canonical_ref"])) for r in rows]


def _mutate_entity_tags(
    conn: sqlite3.Connection,
    annotations_dir: Path,
    device: str,
    actor: str,
    action: Literal["apply", "remove"],
    entity_id: str | None,
    tags: Sequence[str],
    owner: str | None,
) -> dict[str, object]:
    if not entity_id:
        raise ValueError("entity_id is required")
    if (row := resolve_session_row(conn, entity_id, owner=owner)) is None:
        raise FileNotFoundError("no matching entities found")
    sess_id, cref = str(row["id"]), str(row["canonical_ref"])
    present_tags = {str(r[0]) for r in conn.execute("SELECT tag FROM session_tags WHERE session_id = ?", (sess_id,))}
    visible_elsewhere = (
        _tags_visible_elsewhere(conn, tags, exclude_session_id=sess_id, owner=owner)
        if action == "remove"
        else frozenset()
    )
    ops = plan_entity_tag_mutation(
        action,
        canonical_ref=cref,
        tags=tags,
        present_tags=present_tags,
        visible_elsewhere=visible_elsewhere,
    )
    results: list[dict[str, object]] = []
    for op in ops:
        if op.event_state == "present":
            ev = append_annotation(annotations_dir, device, target=cref, tag=op.tag, state="present", by=actor)
            conn.execute(
                (
                    "INSERT INTO session_tags (session_id, tag, source, applied_at, applied_by) VALUES (?, ?, 'user', "
                    "?, ?) ON CONFLICT(session_id, tag) DO UPDATE SET source='user', applied_at=excluded.applied_at, "
                    "applied_by=excluded.applied_by"
                ),
                (sess_id, op.tag, ev.at, ev.by),
            )
        elif op.event_state == "absent":
            append_annotation(annotations_dir, device, target=cref, tag=op.tag, state="absent", by=actor)
            conn.execute("DELETE FROM session_tags WHERE session_id = ? AND tag = ?", (sess_id, op.tag))
        results.append({"tag": op.tag, "status": op.status, "count": op.count})
    return {"action": action, "results": results}


def _mutate_global_tag(
    conn: sqlite3.Connection,
    annotations_dir: Path,
    device: str,
    actor: str,
    action: Literal["rename", "delete"],
    old_name: str | None,
    new_name: str | None,
    tag_name: str | None,
    owner: str | None,
) -> dict[str, object]:
    src, dst = parse_global_tag_names(action, old_name=old_name, new_name=new_name, tag_name=tag_name)
    targets = _tag_targets_exclusive(conn, src, owner)
    dst_visible = _tag_visible(conn, dst, owner) if (dst is not None and dst != src and targets) else False
    plan = plan_global_tag_mutation(action, src=src, dst=dst, targets=targets, dst_visible=dst_visible)
    if plan.apply_writes:
        for sid_val, cref_val in plan.targets:
            append_annotation(annotations_dir, device, target=cref_val, tag=plan.src, state="absent", by=actor)
            conn.execute("DELETE FROM session_tags WHERE session_id = ? AND tag = ?", (sid_val, plan.src))
            if plan.dst is not None:
                ev_add = append_annotation(
                    annotations_dir, device, target=cref_val, tag=plan.dst, state="present", by=actor
                )
                conn.execute(
                    (
                        "INSERT OR REPLACE INTO session_tags (session_id, tag, source, applied_at, applied_by) "
                        "VALUES (?, ?, 'user', ?, ?)"
                    ),
                    (sid_val, plan.dst, ev_add.at, ev_add.by),
                )
    return dict(plan.response)


def apply_tag_mutation(
    *,
    index_path: Path,
    annotations_dir: Path,
    device: str,
    actor: str,
    action: str,
    tags: Sequence[str] = (),
    entity_id: str | None = None,
    old_name: str | None = None,
    new_name: str | None = None,
    tag_name: str | None = None,
    owner: str | None = None,
    state: AnnotationState | None = None,
) -> dict[str, object]:
    """Durably append annotation event(s) to ``<device>.jsonl`` and update live index under lock."""
    eff_action = resolve_tag_action(action, state)
    if not index_path.is_file():
        raise IndexUnavailableError("index database not found")
    with idx_schema.index_write_lock(index_path):
        conn: sqlite3.Connection | None = None
        try:
            idx_schema.recover_hot_journal(index_path)
            if not index_path.is_file():
                raise IndexUnavailableError(f"index not found: {index_path}")
            conn = idx_schema.open_index_rw(index_path, ensure_schema=False)
            if idx_schema.read_schema_version(conn) is None:
                raise IndexUnavailableError("index database is uninitialized")
            if eff_action in ("apply", "remove"):
                result = _mutate_entity_tags(conn, annotations_dir, device, actor, eff_action, entity_id, tags, owner)
            else:
                result = _mutate_global_tag(
                    conn, annotations_dir, device, actor, eff_action, old_name, new_name, tag_name, owner
                )
            conn.commit()
            return result
        except sqlite3.OperationalError as exc:
            if conn is not None:
                with contextlib.suppress(sqlite3.Error):
                    conn.rollback()
            if is_sqlite_busy(exc):
                raise IndexBusyError("index database is busy") from exc
            raise IndexUnavailableError("index database is unreadable") from exc
        except sqlite3.DatabaseError as exc:
            if conn is not None:
                with contextlib.suppress(sqlite3.Error):
                    conn.rollback()
            raise IndexUnavailableError("index database is unreadable") from exc
        except BaseException:
            if conn is not None:
                with contextlib.suppress(sqlite3.Error):
                    conn.rollback()
            raise
        finally:
            if conn is not None:
                conn.close()
