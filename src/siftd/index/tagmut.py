"""Locked in-place live tag mutations backed by durable per-device annotations logs."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal

from siftd.annotations import AnnotationEvent, AnnotationState, append_annotation, read_annotations
from siftd.index import schema as idx_schema
from siftd.index._db import IndexBusyError, IndexUnavailableError, is_sqlite_busy, resolve_session_row
from siftd.index.changes import parse_inc_state
from siftd.index.rebuild import load_session_tag_targets
from siftd.index.tags import (
    SessionTagTarget,
    TagRow,
    compute_desired_tags,
    diff_session_tags,
    legacy_tags_to_events,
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


def _reconcile_session_tags(
    conn: sqlite3.Connection,
    targets: Mapping[str, SessionTagTarget],
    *,
    annotations_dir: Path,
) -> None:
    if not targets:
        return
    sids = sorted(targets)
    touched_crefs = {t.canonical_ref for t in targets.values()}
    existing: dict[tuple[str, str], TagRow] = {}
    for r in conn.execute(
        "SELECT session_id, tag, source, applied_at, applied_by FROM session_tags "
        "WHERE session_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sids),),
    ):
        src: Literal["user", "derived"] = "user" if str(r["source"]) == "user" else "derived"
        existing[(str(r["session_id"]), str(r["tag"]))] = TagRow(
            source=src,
            applied_at=str(r["applied_at"]),
            applied_by=str(r["applied_by"]),
        )

    meta_row = conn.execute("SELECT value FROM index_meta WHERE key = 'inc_state'").fetchone()
    inc_state = parse_inc_state(str(meta_row[0]) if meta_row is not None else None)
    if inc_state is not None:
        legacy_events = legacy_tags_to_events(
            [row for row in inc_state["legacy_tags"] if len(row) >= 4 and str(row[0]) in touched_crefs]
        )
        derived: Mapping[str, Sequence[str]] = {
            sid: inc_state["derived"][sid] for sid in sids if sid in inc_state["derived"]
        }
        legacy_derived: Mapping[str, Sequence[str]] = {
            sid: inc_state["legacy_derived"][sid] for sid in sids if sid in inc_state["legacy_derived"]
        }
    else:
        legacy_events = [
            AnnotationEvent(
                target=targets[sid].canonical_ref,
                tag=tag,
                state="present",
                at=row.applied_at,
                by=row.applied_by,
            )
            for (sid, tag), row in existing.items()
            if row.source == "user" and row.applied_by == "legacy"
        ]
        derived_map: dict[str, list[str]] = {}
        for (sid, tag), row in existing.items():
            if row.source == "derived":
                derived_map.setdefault(sid, []).append(tag)
        derived = derived_map
        legacy_derived = {}

    ann_events = [ev for ev in read_annotations(annotations_dir) if ev.target in touched_crefs]
    desired = compute_desired_tags(
        targets,
        events=[*legacy_events, *ann_events],
        derived=derived,
        legacy_derived=legacy_derived,
    )
    diff = diff_session_tags(existing, desired)
    if diff.to_delete:
        conn.executemany("DELETE FROM session_tags WHERE session_id = ? AND tag = ?", diff.to_delete)
    if diff.to_upsert:
        conn.executemany(
            "INSERT OR REPLACE INTO session_tags (session_id, tag, source, applied_at, applied_by) "
            "VALUES (?, ?, ?, ?, ?)",
            diff.to_upsert,
        )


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
    mutated = False
    results: list[dict[str, object]] = []
    for op in ops:
        if op.event_state is not None:
            append_annotation(annotations_dir, device, target=cref, tag=op.tag, state=op.event_state, by=actor)
            mutated = True
        results.append({"tag": op.tag, "status": op.status, "count": op.count})
    if mutated:
        _reconcile_session_tags(
            conn,
            {sess_id: SessionTagTarget(cref, str(row["started_at"]))},
            annotations_dir=annotations_dir,
        )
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
        for _sid_val, cref_val in plan.targets:
            append_annotation(annotations_dir, device, target=cref_val, tag=plan.src, state="absent", by=actor)
            if plan.dst is not None:
                append_annotation(annotations_dir, device, target=cref_val, tag=plan.dst, state="present", by=actor)
        targets_map = load_session_tag_targets(conn, refs=(), sids=[sid for sid, _ in plan.targets])
        _reconcile_session_tags(conn, targets_map, annotations_dir=annotations_dir)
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
