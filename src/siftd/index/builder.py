"""Disposable index builder: vault + legacy v16 DB + annotations -> staged DB + atomic swap."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import sqlite3
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import harnesslog
from capvault import Vault, VaultError
from ftsvec import Embedder, VectorStore
from ftsvec import Index as SearchIndex
from harnesslog.decoders import HARNESSES

from siftd.annotations import (
    AnnotationEvent,
    AnnotationState,
    append_annotation,
    effective_tags_by_session,
    fold_annotations,
    read_annotations,
)
from siftd.config import device_name as default_device_name
from siftd.ids import annotation_edge_ref, canonical_sid, session_id, session_ref
from siftd.index._atlas import build_atlas_cache, load_prior_atlas
from siftd.index._db import IndexUnavailableError, resolve_session_row
from siftd.index._rules import normalize_external_id, safe_utc_z
from siftd.index.folds import FoldedSession, fold_conversation
from siftd.index.schema import (
    finalize_and_swap_index,
    index_write_lock,
    open_index_ro,
    open_index_rw,
    open_staging_index,
)
from siftd.pricing import PricingTable, load_pricing_reference


@dataclass(frozen=True)
class RebuildResult:
    """Summary returned by :func:`rebuild_index`."""

    index_path: Path
    sessions_indexed: int
    from_vault: int
    from_legacy: int
    annotations_applied: int
    embedded_chunks: int = 0
    atlas_status: str = "no_index"


def _insert_many(conn: sqlite3.Connection, table: str, rows: Sequence[Mapping[str, Any]], *, or_replace: bool = False) -> None:
    if not rows:
        return
    cols = tuple(rows[0])
    verb = "INSERT OR REPLACE" if or_replace else "INSERT"
    conn.executemany(f"{verb} INTO {table} ({', '.join(cols)}) VALUES ({', '.join(f':{c}' for c in cols)})", rows)


def _vault_device_name() -> str:
    return re.sub(r"[^a-z0-9-]+", "-", default_device_name().lower()).strip("-") or "local"


def _session_rank(folded: FoldedSession) -> tuple[int, str, str, str]:
    c = folded.catalog
    return (len(folded.events), str(c.get("ended_at") or c.get("started_at") or ""), str(c.get("source_device") or ""), str(c.get("source_ref") or ""))


def _load_vault_sessions(vault_dir: Path, pricing: PricingTable) -> dict[str, FoldedSession]:
    """Decode and fold all primary sources from a capvault directory."""
    if not (vault_dir / "vault.json").is_file():
        return {}
    from siftd.capture.vault import list_primary_sources, reconstruct_bundle

    vault = Vault(vault_dir, _vault_device_name())
    by_ref: dict[str, FoldedSession] = {}
    for harness in HARNESSES:
        for addr in sorted(list_primary_sources(vault, harness), key=lambda a: (a.device, a.source, a.generation or 0)):
            try:
                env = reconstruct_bundle(vault, harness, addr, tail=False)
            except VaultError:
                continue
            asm = harnesslog.assemble(env.bundle)
            try:
                ckey: str | None = harnesslog.cache_key(env.bundle)
            except harnesslog.NotCacheable:
                ckey = None
            use_path_key = asm.key if len(asm.conversations) == 1 else None
            for conv in asm.conversations:
                folded = fold_conversation(
                    conv, harness=harness.name, harness_source=harness.info.source, pricing=pricing,
                    path_key=use_path_key, source_kind="vault", source_device=addr.device, source_ref=addr.source,
                    cache_key=ckey, git_remote=env.host_facts.git_remote, fallback_branch=env.host_facts.branch,
                    erased_lines=len(env.erased_lines),
                )
                prev = by_ref.get(folded.canonical_ref)
                if prev is None or _session_rank(folded) > _session_rank(prev):
                    by_ref[folded.canonical_ref] = folded
    return by_ref


@dataclass
class _LegacyInputs:
    sessions: dict[str, FoldedSession]
    aliases: dict[str, str]
    owners: dict[str, set[str]]
    user_tags: list[AnnotationEvent]
    derived_tags: dict[str, set[str]]


def _load_legacy_sessions(legacy_db: Path, pricing: PricingTable, vault_refs: set[str]) -> _LegacyInputs:
    """Read and fold legacy v16 sessions; preserve aliases/owners/tags even when superseded by vault."""
    out = _LegacyInputs(sessions={}, aliases={}, owners={}, user_tags=[], derived_tags={})
    if not legacy_db.is_file():
        return out
    from siftd.legacy.reader import read_legacy_db

    for ls in read_legacy_db(legacy_db):
        sid = canonical_sid(ls.harness, normalize_external_id(ls.harness, ls.conversation.external_id))
        cref = session_ref(ls.harness, sid)
        sess_id = session_id(cref)
        if ls.legacy_id and ls.legacy_id != sess_id:
            out.aliases[ls.legacy_id] = sess_id
        if ls.owners:
            out.owners.setdefault(sess_id, set()).update(ls.owners)
        if ls.derived_tags:
            out.derived_tags.setdefault(sess_id, set()).update(ls.derived_tags)
        for lt in ls.user_tags:
            if tag_name := lt.name.strip():
                ts = safe_utc_z(lt.applied_at) or safe_utc_z(ls.conversation.started_at) or "1970-01-01T00:00:00Z"
                with contextlib.suppress(ValueError):
                    out.user_tags.append(AnnotationEvent(target=cref, tag=tag_name, state="present", at=ts, by="legacy"))
        if cref in vault_refs:
            continue
        folded = fold_conversation(
            ls.conversation, harness=ls.harness, harness_source=ls.harness_source, pricing=pricing,
            source_kind="legacy", source_device=None, source_ref=str(legacy_db),
            git_remote=ls.git_remote, event_legacy_ids=ls.event_legacy_ids,
        )
        prev = out.sessions.get(cref)
        if prev is None or _session_rank(folded) > _session_rank(prev):
            out.sessions[cref] = folded
    return out


def _resolve_lineage(sessions: list[FoldedSession]) -> tuple[dict[str, tuple[str | None, str | None]], list[dict[str, Any]]]:
    by_ext = {(s.catalog["harness"], s.catalog["external_id"]): s.session_id for s in sessions}
    by_sid = {(s.catalog["harness"], s.catalog["sid"]): s.session_id for s in sessions}
    all_links: list[dict[str, Any]] = []
    primary: dict[str, tuple[str | None, str | None]] = {}
    for s in sessions:
        harness = s.catalog["harness"]
        resolved: list[dict[str, Any]] = []
        for link in s.links:
            pext = link["parent_external_id"]
            pid = by_ext.get((harness, pext)) or by_sid.get((harness, pext))
            if pid is None:
                with contextlib.suppress(ValueError):
                    pid = by_sid.get((harness, canonical_sid(harness, normalize_external_id(harness, pext))))
            row = {**link, "parent_session_id": None if pid == s.session_id else pid}
            resolved.append(row)
            all_links.append(row)
        sub = next((ln for ln in resolved if ln["kind"] == "subagent"), None)
        primary[s.session_id] = (sub["parent_session_id"], "subagent") if sub is not None else ((resolved[0]["parent_session_id"], resolved[0]["kind"]) if resolved else (None, None))
    return primary, all_links


def _insert_folded_data(
    conn: sqlite3.Connection, search_idx: SearchIndex, sessions: list[FoldedSession],
    aliases: dict[str, str], owners_by_session: dict[str, set[str]], default_owner: str | None,
) -> None:
    ws_agg: dict[str, dict[str, Any]] = {}
    for s in sessions:
        if (ws := s.workspace) is None:
            continue
        cur = ws_agg.get(ws["id"])
        if cur is None:
            ws_agg[ws["id"]] = dict(ws)
        else:
            cur["first_seen_at"] = min(cur["first_seen_at"], ws["first_seen_at"])
            cur["last_seen_at"] = max(cur["last_seen_at"], ws["last_seen_at"])
            cur["git_remote"] = cur["git_remote"] or ws["git_remote"]

    primary_parents, all_links = _resolve_lineage(sessions)
    sess_rows = [{**s.catalog, "parent_id": primary_parents[s.session_id][0], "parent_kind": primary_parents[s.session_id][1]} for s in sessions]
    valid_ids = {s.session_id for s in sessions}

    for table, rows, replace in (
        ("workspaces", [ws_agg[k] for k in sorted(ws_agg)], False), ("sessions", sess_rows, False),
        ("session_links", all_links, False), ("session_economy", [s.economy for s in sessions], False),
        ("session_model_usage", [r for s in sessions for r in s.model_usage], False),
        ("session_tools", [r for s in sessions for r in s.tools], False),
        ("session_tool_tags", [r for s in sessions for r in s.tool_tags], False),
        ("session_attributes", [r for s in sessions for r in s.attributes], True),
        ("session_files", [r for s in sessions for r in s.files], False),
        ("turn_metrics", [r for s in sessions for r in s.turn_metrics], False),
        ("events", [r for s in sessions for r in s.events], False),
        ("event_content", [r for s in sessions for r in s.event_content], False),
    ):
        _insert_many(conn, table, rows, or_replace=replace)

    if alias_rows := [(a, sid) for a, sid in sorted(aliases.items()) if sid in valid_ids]:
        conn.executemany("INSERT OR IGNORE INTO session_aliases (alias, session_id) VALUES (?, ?)", alias_rows)
    owner_rows = [
        (s.session_id, ow)
        for s in sessions
        for ow in sorted(owners_by_session.get(s.session_id) or ({default_owner} if default_owner else set()))
    ]
    if owner_rows:
        conn.executemany("INSERT OR IGNORE INTO session_owners (session_id, owner) VALUES (?, ?)", owner_rows)
    for s in sessions:
        search_idx.put(s.session_id, s.search_units, s.search_chunks)


def rebuild_index(
    *, index_path: Path, vault_dir: Path | None = None, annotations_dir: Path | None = None,
    legacy_db: Path | None = None, vectors_dir: Path | None = None, embedder: Embedder | None = None,
    default_owner: str | None = None, build_atlas: bool = True,
) -> RebuildResult:
    """Rebuild the disposable SQLite index from durable inputs and swap it atomically."""
    pricing = PricingTable(load_pricing_reference())
    vault_sessions = _load_vault_sessions(vault_dir, pricing) if vault_dir is not None else {}
    legacy_inputs = _load_legacy_sessions(legacy_db, pricing, set(vault_sessions)) if legacy_db is not None else _LegacyInputs({}, {}, {}, [], {})
    ordered = sorted({**legacy_inputs.sessions, **vault_sessions}.values(), key=lambda s: s.session_id)
    ref_to_session = {s.canonical_ref: s for s in ordered}
    built_at = max((str(s.catalog["ended_at"] or s.catalog["started_at"]) for s in ordered), default="1970-01-01T00:00:00Z")
    db_id = hashlib.sha256(str(index_path.resolve()).encode("utf-8")).hexdigest()

    prior_sheet = prior_nb = prior_surveyed_at = None
    if build_atlas and vectors_dir is not None and embedder is not None and index_path.is_file():
        with contextlib.suppress(sqlite3.DatabaseError, OSError):
            ro = open_index_ro(index_path)
            try:
                prior_sheet, prior_nb, prior_surveyed_at = load_prior_atlas(ro)
            finally:
                ro.close()

    staged_path = index_path.with_name(f".{index_path.name}.{os.getpid()}.{threading.get_ident()}.staging")
    staged_conn = open_staging_index(staged_path)
    embedded_chunks, atlas_status, annotations_applied = 0, "no_index", 0
    try:
        search_idx = SearchIndex(staged_conn)
        _insert_folded_data(staged_conn, search_idx, ordered, legacy_inputs.aliases, legacy_inputs.owners, default_owner)
        meta_rows = [("built_at", built_at), ("db_id", db_id), ("from_vault", str(len(vault_sessions))), ("from_legacy", str(len(legacy_inputs.sessions)))]
        if vectors_dir is not None and embedder is not None:
            store = VectorStore(vectors_dir, embedder)
            search_idx.embed_missing(store)
            embedded_chunks = sum(len(r[0]) // 4 for r in staged_conn.execute("SELECT rows FROM searchidx_vrows WHERE space = ?", (store.space,)))
            meta_rows.extend([("vectors_identity", store.identity), ("vectors_space", store.space), ("vectors_built_at", built_at)])
            if build_atlas:
                atlas_status = build_atlas_cache(staged_conn, search_idx, store, built_at=built_at, prior_sheet=prior_sheet, prior_neighbours=prior_nb, prior_surveyed_at=prior_surveyed_at)
        staged_conn.executemany("INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)", meta_rows)

        def _replay_annotations(conn: sqlite3.Connection) -> None:
            nonlocal annotations_applied
            conn.execute("DELETE FROM session_tags")
            events = list(legacy_inputs.user_tags) + (read_annotations(annotations_dir) if annotations_dir is not None else [])
            folded_all = fold_annotations(events)
            user_rows = [
                (ref_to_session[cref].session_id, tag, "user", ev.at, ev.by)
                for cref, tag_map in sorted(effective_tags_by_session(events).items())
                if cref in ref_to_session
                for tag, ev in sorted(tag_map.items())
            ]
            if user_rows:
                conn.executemany("INSERT INTO session_tags (session_id, tag, source, applied_at, applied_by) VALUES (?, ?, ?, ?, ?)", user_rows)
            annotations_applied = len(user_rows)
            derived_rows = [
                (s.session_id, dt, "derived", s.catalog["started_at"], "siftd")
                for s in ordered
                for dt in sorted(set(s.derived_tags) | legacy_inputs.derived_tags.get(s.session_id, set()))
                if not ((ex := folded_all.get((s.canonical_ref, dt))) is not None and ex.state == "absent")
            ]
            if derived_rows:
                conn.executemany("INSERT OR IGNORE INTO session_tags (session_id, tag, source, applied_at, applied_by) VALUES (?, ?, ?, ?, ?)", derived_rows)

        finalize_and_swap_index(staged_conn, staged_path, index_path, on_before_swap=_replay_annotations)
    except BaseException:
        with contextlib.suppress(Exception):
            staged_conn.close()
        for sidecar in (staged_path, Path(f"{staged_path}-wal"), Path(f"{staged_path}-shm"), Path(f"{staged_path}-journal")):
            with contextlib.suppress(FileNotFoundError):
                sidecar.unlink()
        raise

    return RebuildResult(index_path, len(ordered), len(vault_sessions), len(legacy_inputs.sessions), annotations_applied, embedded_chunks, atlas_status)


def _tag_visible_to_owner(conn: sqlite3.Connection, tag: str, owner: str | None) -> bool:
    if owner is None:
        return conn.execute("SELECT 1 FROM session_tags WHERE tag = ? LIMIT 1", (tag,)).fetchone() is not None
    return conn.execute("SELECT 1 FROM session_tags st JOIN session_owners so ON so.session_id = st.session_id WHERE st.tag = ? AND so.owner = ? LIMIT 1", (tag, owner)).fetchone() is not None


def _tag_targets_exclusive(conn: sqlite3.Connection, tag: str, owner: str | None) -> list[tuple[str, str]]:
    rows = conn.execute("SELECT s.id, s.canonical_ref FROM session_tags st JOIN sessions s ON s.id = st.session_id WHERE st.tag = ? ORDER BY s.id", (tag,)).fetchall()
    if not rows:
        return []
    if owner is not None:
        owned = {str(r[0]) for r in conn.execute("SELECT session_id FROM session_owners WHERE owner = ?", (owner,))}
        if any(str(r["id"]) not in owned for r in rows):
            return []
    return [(str(r["id"]), str(r["canonical_ref"])) for r in rows]


def _mutate_entity_tags(
    conn: sqlite3.Connection, annotations_dir: Path, device: str, actor: str, action: str,
    entity_id: str | None, tags: Sequence[str], owner: str | None,
) -> dict[str, object]:
    if not entity_id:
        raise ValueError("entity_id is required")
    if (row := resolve_session_row(conn, entity_id, owner=owner)) is None:
        raise FileNotFoundError("no matching entities found")
    cleaned = [str(t).strip() for t in tags if str(t).strip()]
    if not cleaned:
        raise ValueError("tags must be non-empty")
    sess_id, cref = str(row["id"]), str(row["canonical_ref"])
    results: list[dict[str, object]] = []
    for t in cleaned:
        annotation_edge_ref(cref, t)
        present = conn.execute("SELECT 1 FROM session_tags WHERE session_id = ? AND tag = ?", (sess_id, t)).fetchone() is not None
        if action == "apply":
            ev = append_annotation(annotations_dir, device, target=cref, tag=t, state="present", by=actor)
            conn.execute(
                "INSERT INTO session_tags (session_id, tag, source, applied_at, applied_by) VALUES (?, ?, 'user', ?, ?)"
                " ON CONFLICT(session_id, tag) DO UPDATE SET source='user', applied_at=excluded.applied_at, applied_by=excluded.applied_by",
                (sess_id, t, ev.at, ev.by),
            )
            results.append({"tag": t, "status": "applied", "count": 0 if present else 1})
        elif not _tag_visible_to_owner(conn, t, owner):
            results.append({"tag": t, "status": "not_found", "count": 0})
        elif present:
            append_annotation(annotations_dir, device, target=cref, tag=t, state="absent", by=actor)
            conn.execute("DELETE FROM session_tags WHERE session_id = ? AND tag = ?", (sess_id, t))
            results.append({"tag": t, "status": "removed", "count": 1})
        else:
            results.append({"tag": t, "status": "removed", "count": 0})
    conn.commit()
    return {"action": action, "results": results}


def _mutate_global_tag(
    conn: sqlite3.Connection, annotations_dir: Path, device: str, actor: str, action: str,
    old_name: str | None, new_name: str | None, tag_name: str | None, owner: str | None,
) -> dict[str, object]:
    src = (old_name if action == "rename" else tag_name) or ""
    src = src.strip()
    dst = (new_name or "").strip() if action == "rename" else None
    if not src or (action == "rename" and not dst):
        raise ValueError(f"{action} requires tag name(s)")
    if not (targets := _tag_targets_exclusive(conn, src, owner)):
        raise FileNotFoundError(f"Tag not found: {src}")
    if dst is not None:
        annotation_edge_ref(targets[0][1], dst)
        if src == dst:
            return {"status": "renamed", "old_name": src, "new_name": dst}
        if _tag_visible_to_owner(conn, dst, owner):
            raise ValueError(f"Tag already exists: {dst}")
    for sid_val, cref_val in targets:
        append_annotation(annotations_dir, device, target=cref_val, tag=src, state="absent", by=actor)
        conn.execute("DELETE FROM session_tags WHERE session_id = ? AND tag = ?", (sid_val, src))
        if dst is not None:
            ev_add = append_annotation(annotations_dir, device, target=cref_val, tag=dst, state="present", by=actor)
            conn.execute("INSERT OR REPLACE INTO session_tags (session_id, tag, source, applied_at, applied_by) VALUES (?, ?, 'user', ?, ?)", (sid_val, dst, ev_add.at, ev_add.by))
    conn.commit()
    return {"status": "renamed", "old_name": src, "new_name": dst} if dst is not None else {"status": "deleted", "tag_name": src}


def apply_tag_mutation(
    *, index_path: Path, annotations_dir: Path, device: str, actor: str, action: str,
    tags: Sequence[str] = (), entity_id: str | None = None, old_name: str | None = None,
    new_name: str | None = None, tag_name: str | None = None, owner: str | None = None,
    state: AnnotationState | None = None,
) -> dict[str, object]:
    """Durably append annotation event(s) to ``<device>.jsonl`` and update live index under lock."""
    eff_action = ("apply" if state == "present" else "remove") if state is not None else action
    if eff_action not in ("apply", "remove", "rename", "delete"):
        raise ValueError(f"unsupported tag action: {eff_action!r}")
    if not index_path.is_file():
        raise IndexUnavailableError("index database not found")
    with index_write_lock(index_path):
        conn = open_index_rw(index_path)
        try:
            if eff_action in ("apply", "remove"):
                return _mutate_entity_tags(conn, annotations_dir, device, actor, eff_action, entity_id, tags, owner)
            return _mutate_global_tag(conn, annotations_dir, device, actor, eff_action, old_name, new_name, tag_name, owner)
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
