"""Locked in-place live tag mutations backed by durable per-device annotations logs.

What is said about a conversation is kept with the account whose conversation it is, whoever says it: a server writes
a tag into that account's folder, in a log under its own device name, and ``by`` is whom it was signed in as.

A conversation of this machine's own can be tagged by its reference before the index, or siftd, has seen it: the log is
all that keeps a tag, and it stands on the conversation as soon as that is indexed.

One change may be for several accounts. The index takes back what it did when one of them refuses it, a log does not:
so every log is found and read, and every record made, before the first is written.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from siftd.annotations import (
    AnnotationEvent,
    AnnotationState,
    append_annotations,
    device_log_path,
    effective_tags_by_session,
    format_utc_instant,
)
from siftd.index import schema as idx_schema
from siftd.index._db import IndexBusyError, IndexUnavailableError, is_sqlite_busy, require_index, resolve_session_row
from siftd.index.changes import inc_state_key, parse_inc_state
from siftd.index.rebuild import tag_events
from siftd.index.tags import (
    EntityTagOp,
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
from siftd.paths import account_dirs

_Said = tuple[str | None, str, str, AnnotationState]  # of whose conversation, its ref, the tag, and what of it


@dataclass(frozen=True)
class _Logs:
    """Where tags are written, and by whom: ``annotations`` is this machine's own folder, and each account's lies
    under ``accounts``."""

    annotations: Path
    accounts: Path | None
    device: str
    actor: str

    def folder(self, account: str | None) -> Path:
        if account is None:
            return self.annotations
        if self.accounts is None:
            raise ValueError(f"the index is over accounts, and the folder that keeps {account!r}'s was not named")
        _vault, annotations = account_dirs(self.accounts, account)
        return annotations

    def append(self, said: Iterable[_Said]) -> None:
        """Write each in its account's log, or refuse before any is written."""
        records: dict[str | None, list[AnnotationEvent]] = {}
        for account, target, tag, state in said:
            event = AnnotationEvent(target=target, tag=tag, state=state, at=format_utc_instant(), by=self.actor)
            records.setdefault(account, []).append(event)
        folders = {account: self.folder(account) for account in records}
        for account, folder in folders.items():
            device_log_path(folder, self.device)
            tag_events(account, folder, (), server=self.device)
        for account, folder in folders.items():
            append_annotations(folder, self.device, records[account])


def _tag_used(conn: sqlite3.Connection, tag: str) -> bool:
    return conn.execute("SELECT 1 FROM session_tags WHERE tag = ? LIMIT 1", (tag,)).fetchone() is not None


def _tags_used_elsewhere(conn: sqlite3.Connection, tags: Sequence[str], *, exclude_session_id: str) -> set[str]:
    unique_tags = sorted({str(t).strip() for t in tags if str(t).strip()})
    if not unique_tags:
        return set()
    rows = conn.execute(
        "SELECT DISTINCT tag FROM session_tags WHERE session_id != ? AND tag IN (SELECT value FROM json_each(?))",
        (exclude_session_id, json.dumps(unique_tags)),
    )
    return {str(r[0]) for r in rows}


def _tagged_sessions(conn: sqlite3.Connection, tag: str) -> list[sqlite3.Row]:
    """Every conversation that has ``tag``, whoever's it is."""
    return conn.execute(
        "SELECT s.id, s.owner, s.canonical_ref, s.started_at FROM session_tags st JOIN sessions s "
        "ON s.id = st.session_id WHERE st.tag = ? ORDER BY s.id",
        (tag,),
    ).fetchall()


def _reconcile(conn: sqlite3.Connection, logs: _Logs, touched: Sequence[sqlite3.Row]) -> None:
    """Make the tags of ``touched`` sessions what is now said of each in its account."""
    by_account: dict[str | None, dict[str, SessionTagTarget]] = {}
    for row in touched:
        target = SessionTagTarget(str(row["canonical_ref"]), str(row["started_at"]))
        by_account.setdefault(row["owner"], {})[str(row["id"])] = target
    for account, targets in by_account.items():
        _reconcile_session_tags(conn, logs, account, targets)


def _reconcile_session_tags(
    conn: sqlite3.Connection, logs: _Logs, account: str | None, targets: Mapping[str, SessionTagTarget]
) -> None:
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

    meta_row = conn.execute("SELECT value FROM index_meta WHERE key = ?", (inc_state_key(account),)).fetchone()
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

    events = tag_events(account, logs.folder(account), legacy_events, server=logs.device)
    desired = compute_desired_tags(
        targets,
        events=[ev for ev in events if ev.target in touched_crefs],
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
    logs: _Logs,
    action: Literal["apply", "remove"],
    entity_id: str | None,
    tags: Sequence[str],
) -> dict[str, object]:
    if not entity_id:
        raise ValueError("entity_id is required")
    if (row := resolve_session_row(conn, entity_id)) is None:
        raise FileNotFoundError("no matching entities found")
    ops = _plan_for(conn, row, action, tags)
    said: list[_Said] = [
        (row["owner"], str(row["canonical_ref"]), op.tag, op.event_state) for op in ops if op.event_state is not None
    ]
    if said:
        logs.append(said)
        _reconcile(conn, logs, [row])
    return {"action": action, "results": _results(ops)}


def _plan_for(
    conn: sqlite3.Connection, row: sqlite3.Row, action: Literal["apply", "remove"], tags: Sequence[str]
) -> tuple[EntityTagOp, ...]:
    sess_id = str(row["id"])
    return plan_entity_tag_mutation(
        action,
        canonical_ref=str(row["canonical_ref"]),
        tags=tags,
        present_tags={str(r[0]) for r in conn.execute("SELECT tag FROM session_tags WHERE session_id = ?", (sess_id,))},
        used_elsewhere=_tags_used_elsewhere(conn, tags, exclude_session_id=sess_id) if action == "remove" else set(),
    )


def _results(ops: Iterable[EntityTagOp]) -> list[dict[str, object]]:
    return [{"tag": op.tag, "status": op.status, "count": op.count} for op in ops]


def _mutate_own_tags(
    conn: sqlite3.Connection | None, logs: _Logs, action: Literal["apply", "remove"], ref: str, tags: Sequence[str]
) -> dict[str, object]:
    """Tag this machine's own conversation ``ref``, whether or not it is in the index.

    A tag taken off is written down also where nothing shows it: the index may be about to put it on, as one of
    siftd's own or from another machine's log, and it stays off all the same.
    """
    row = None
    if conn is not None:
        row = conn.execute("SELECT * FROM sessions WHERE canonical_ref = ? AND owner IS NULL", (ref,)).fetchone()
    if conn is not None and row is not None:
        ops = _plan_for(conn, row, action, tags)
    else:
        logged = tag_events(None, logs.annotations, (), server=logs.device)
        present = effective_tags_by_session(logged).get(ref, {}).keys()
        ops = plan_entity_tag_mutation(
            action, canonical_ref=ref, tags=tags, present_tags=present, used_elsewhere=set(tags)
        )
    logs.append((None, ref, op.tag, "present" if action == "apply" else "absent") for op in ops)
    if conn is not None and row is not None:
        _reconcile(conn, logs, [row])
    return {"action": action, "conversation": ref, "indexed": row is not None, "results": _results(ops)}


def _mutate_global_tag(
    conn: sqlite3.Connection,
    logs: _Logs,
    action: Literal["rename", "delete"],
    old_name: str | None,
    new_name: str | None,
    tag_name: str | None,
) -> dict[str, object]:
    src, dst = parse_global_tag_names(action, old_name=old_name, new_name=new_name, tag_name=tag_name)
    tagged = {str(row["id"]): row for row in _tagged_sessions(conn, src)}
    targets = [(sid, str(row["canonical_ref"])) for sid, row in tagged.items()]
    dst_used = _tag_used(conn, dst) if (dst is not None and dst != src and targets) else False
    plan = plan_global_tag_mutation(action, src=src, dst=dst, targets=targets, dst_used=dst_used)
    if plan.apply_writes:
        now: list[tuple[str, AnnotationState]] = [(plan.src, "absent")]
        if plan.dst is not None:
            now.append((plan.dst, "present"))
        logs.append((tagged[sid]["owner"], cref, tag, state) for sid, cref in plan.targets for tag, state in now)
        _reconcile(conn, logs, [tagged[sid] for sid, _ in plan.targets])
    return dict(plan.response)


@contextlib.contextmanager
def _index_to_change(index_path: Path, *, may_lack: bool) -> Iterator[sqlite3.Connection | None]:
    """The index, locked: committed at the end, and as it was when anything is refused. ``may_lack``: None where there
    is none that this siftd can read, which the next ingest makes anew from the logs."""
    with idx_schema.index_write_lock(index_path):
        conn: sqlite3.Connection | None = None
        try:
            idx_schema.recover_hot_journal(index_path)
            if index_path.is_file():
                conn = idx_schema.open_index_rw(index_path, ensure_schema=False)
                try:
                    require_index(conn)
                except IndexUnavailableError:
                    if not may_lack:
                        raise
                    conn.close()
                    conn = None
            elif not may_lack:
                raise IndexUnavailableError(f"index not found: {index_path}")
            yield conn
            if conn is not None:
                conn.commit()
        except sqlite3.DatabaseError as exc:
            if is_sqlite_busy(exc):
                raise IndexBusyError("index database is busy") from exc
            raise IndexUnavailableError("index database is unreadable") from exc
        finally:
            if conn is not None:
                with contextlib.suppress(sqlite3.Error):
                    conn.rollback()
                conn.close()


def apply_tag_mutation(
    *,
    index_path: Path,
    annotations_dir: Path,
    device: str,
    actor: str,
    action: str,
    tags: Sequence[str] = (),
    entity_id: str | None = None,
    own_ref: str | None = None,
    old_name: str | None = None,
    new_name: str | None = None,
    tag_name: str | None = None,
    state: AnnotationState | None = None,
    accounts_dir: Path | None = None,
) -> dict[str, object]:
    """Durably append annotation event(s) to ``<device>.jsonl`` and update live index under lock.

    The log is in the folder of the account whose conversation it is, under ``accounts_dir``; for a conversation of
    nobody's, in ``annotations_dir``. A tag that is renamed or deleted is so for everybody's conversations, each in
    its own account's folder.

    A conversation is found in the index by ``entity_id``. ``own_ref`` is the whole reference of one of this machine's
    own instead, and it need not be in the index, nor the index be there: what is said of it is the same either way.
    """
    eff_action = resolve_tag_action(action, state)
    logs = _Logs(annotations_dir, accounts_dir, device, actor)
    if own_ref is None and not index_path.is_file():
        raise IndexUnavailableError("index database not found")
    with _index_to_change(index_path, may_lack=own_ref is not None) as conn:
        if own_ref is not None:
            if entity_id is not None or eff_action not in ("apply", "remove"):
                raise ValueError("own_ref names one conversation, to put tags on or take them off")
            return _mutate_own_tags(conn, logs, eff_action, own_ref, tags)
        assert conn is not None
        if eff_action in ("apply", "remove"):
            return _mutate_entity_tags(conn, logs, eff_action, entity_id, tags)
        return _mutate_global_tag(conn, logs, eff_action, old_name, new_name, tag_name)
