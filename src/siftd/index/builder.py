"""Disposable index builder: vault + legacy v16 DB + annotations -> staged DB + atomic swap."""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import os
import re
import sqlite3
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

import harnesslog
from ftsvec import Chunk, Embedder, Unit, VectorStore
from ftsvec import Index as SearchIndex
from harnesslog import Harness
from harnesslog.decoders import HARNESSES
from rawcask import Address, Generation, Vault, VaultError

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
from siftd.index._rules import safe_utc_z
from siftd.index.folds import FoldedSession, fold_conversation
from siftd.index.schema import (
    finalize_and_swap_index,
    index_write_lock,
    open_index_ro,
    open_index_rw,
    open_staging_index,
)
from siftd.pricing import PricingTable, load_pricing_reference

if TYPE_CHECKING:
    from siftd.legacy.reader import LegacySession

_COMMIT_EVERY = 256

_STAGE_TABLES_DDL = (
    """
    CREATE TABLE stage_scratch._stage_search (
        session_id  TEXT PRIMARY KEY,
        units_json  TEXT NOT NULL,
        chunks_json TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE stage_scratch._stage_ws (
        session_id    TEXT PRIMARY KEY,
        workspace_id  TEXT NOT NULL,
        git_remote    TEXT,
        first_seen_at TEXT NOT NULL,
        last_seen_at  TEXT NOT NULL
    )
    """,
    "CREATE INDEX stage_scratch.idx_stage_ws_wid ON _stage_ws(workspace_id, session_id)",
)


@dataclass(frozen=True, slots=True)
class _SessionRank:
    session_id: str
    source_kind: str
    event_count: int
    rank_ts: str
    source_device: str
    source_ref: str

    def rank_key(self) -> tuple[int, str, str, str]:
        return (self.event_count, self.rank_ts, self.source_device, self.source_ref)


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


def _unlink_sqlite_files(path: Path) -> None:
    for sidecar in (path, *(Path(f"{path}{ext}") for ext in ("-wal", "-shm", "-journal"))):
        with contextlib.suppress(FileNotFoundError):
            sidecar.unlink()


def _insert_many(
    conn: sqlite3.Connection, table: str, rows: Sequence[Mapping[str, Any]], *, or_replace: bool = False
) -> None:
    if rows:
        cols = tuple(rows[0])
        conn.executemany(
            (
                f"{'INSERT OR REPLACE' if or_replace else 'INSERT'} INTO {table} ({', '.join(cols)}) VALUES "
                f"({', '.join(f':{c}' for c in cols)})"
            ),
            rows,
        )


def _is_whole_erased(gen: Generation, erased_lines: tuple[int, ...], convs: Sequence[Any]) -> bool:
    if gen.through_byte > 0 and sum(length for _, length in gen.erased) >= gen.through_byte:
        return True
    return bool(erased_lines) and not convs


def _erased_ref_from_source(harness_name: str, source: str) -> str | None:
    prefix = f"{harness_name}/"
    raw_sid = unquote(source[len(prefix) :] if source.startswith(prefix) else source)
    with contextlib.suppress(ValueError):
        return session_ref(harness_name, canonical_sid(harness_name, raw_sid))
    return None


class _StagingIndex:
    """Staging DB writer owning attached scratch tables, dedup ranks, and derived tags."""

    def __init__(self, conn: sqlite3.Connection, scratch_path: Path) -> None:
        self.conn = conn
        self.scratch_path = scratch_path
        self.rank_by_ref: dict[str, _SessionRank] = {}
        self.derived_by_sid: dict[str, set[str]] = {}
        self._pending_writes = 0
        self._scratch_attached = False
        _unlink_sqlite_files(scratch_path)
        self.conn.commit()
        self.conn.execute("ATTACH DATABASE ? AS stage_scratch", (str(scratch_path),))
        self._scratch_attached = True
        self.conn.execute("PRAGMA stage_scratch.journal_mode = OFF")
        self.conn.execute("PRAGMA stage_scratch.synchronous = OFF")
        for stmt in _STAGE_TABLES_DDL:
            self.conn.execute(stmt)
        self.conn.commit()

    def delete(self, session_id: str) -> None:
        # Relies on ON DELETE CASCADE across every child table of sessions (see schema._DDL).
        self.conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        self.conn.execute("DELETE FROM stage_scratch._stage_ws WHERE session_id = ?", (session_id,))
        self.conn.execute("DELETE FROM stage_scratch._stage_search WHERE session_id = ?", (session_id,))
        self.derived_by_sid.pop(session_id, None)

    def upsert(self, folded: FoldedSession, *, source_kind: str) -> bool:
        cand = _SessionRank(
            session_id=folded.session_id,
            source_kind=source_kind,
            event_count=len(folded.events),
            rank_ts=str(folded.catalog.get("ended_at") or folded.catalog.get("started_at") or ""),
            source_device=str(folded.catalog.get("source_device") or ""),
            source_ref=str(folded.catalog.get("source_ref") or ""),
        )
        prev = self.rank_by_ref.get(folded.canonical_ref)
        if prev is not None:
            if not (cand.rank_key() > prev.rank_key()):
                return False
            self.delete(prev.session_id)

        if (ws := folded.workspace) is not None:
            self.conn.execute(
                "INSERT OR IGNORE INTO workspaces (id, path, name, git_remote, first_seen_at, last_seen_at) "
                "VALUES (:id, :path, :name, :git_remote, :first_seen_at, :last_seen_at)",
                ws,
            )
            self.conn.execute(
                "INSERT OR REPLACE INTO stage_scratch._stage_ws "
                "(session_id, workspace_id, git_remote, first_seen_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
                (folded.session_id, ws["id"], ws["git_remote"], ws["first_seen_at"], ws["last_seen_at"]),
            )

        for table, rows, rep in (
            ("sessions", (folded.catalog,), False),
            ("session_links", folded.links, False),
            ("session_economy", (folded.economy,), False),
            ("session_model_usage", folded.model_usage, False),
            ("session_tools", folded.tools, False),
            ("session_tool_tags", folded.tool_tags, False),
            ("session_attributes", folded.attributes, True),
            ("session_files", folded.files, False),
            ("turn_metrics", folded.turn_metrics, False),
            ("events", folded.events, False),
            ("event_content", folded.event_content, False),
        ):
            _insert_many(self.conn, table, rows, or_replace=rep)

        units_json = json.dumps([[u.anchor, u.text] for u in folded.search_units], separators=(",", ":"))
        chunks_json = json.dumps(
            [[ch.text, list(ch.anchors), ch.kind] for ch in folded.search_chunks], separators=(",", ":")
        )
        self.conn.execute(
            "INSERT OR REPLACE INTO stage_scratch._stage_search (session_id, units_json, chunks_json) VALUES (?, ?, ?)",
            (folded.session_id, units_json, chunks_json),
        )
        self.rank_by_ref[folded.canonical_ref] = cand
        if folded.derived_tags:
            self.derived_by_sid[folded.session_id] = set(folded.derived_tags)
        self._pending_writes += 1
        return True

    def maybe_commit(self) -> None:
        if self._pending_writes >= _COMMIT_EVERY:
            self.conn.commit()
            self._pending_writes = 0

    def commit(self) -> None:
        self.conn.commit()
        self._pending_writes = 0

    def clear_bookkeeping(self) -> None:
        self.rank_by_ref.clear()

    def detach_scratch(self) -> None:
        if self._scratch_attached:
            self.conn.commit()
            self.conn.execute("DETACH DATABASE stage_scratch")
            self._scratch_attached = False
        _unlink_sqlite_files(self.scratch_path)


def _stream_vault_sessions(stage: _StagingIndex, vault_dir: Path, pricing: PricingTable) -> set[str]:
    if not (vault_dir / "vault.json").is_file():
        return set()
    from siftd.capture.vault import list_primary_sources, reconstruct_bundle

    vault = Vault(vault_dir, re.sub(r"[^a-z0-9-]+", "-", default_device_name().lower()).strip("-") or "local")
    refs_by_source: dict[str, set[str]] = {}
    erased_sources: set[tuple[str, str]] = set()
    erased_refs: set[str] = set()

    def _ingest_source(harness: Harness, addr: Address) -> None:
        try:
            env = reconstruct_bundle(vault, harness, addr, tail=False)
        except VaultError as exc:
            if exc.code == "erased":
                erased_sources.add((harness.name, addr.source))
            return
        asm = harnesslog.assemble(env.bundle)
        if _is_whole_erased(env.generation, env.erased_lines, asm.conversations):
            erased_sources.add((harness.name, addr.source))
            if asm.key is not None and asm.key.sid:
                with contextlib.suppress(ValueError):
                    erased_refs.add(session_ref(harness.name, asm.key.sid))
            return
        ckey: str | None = None
        with contextlib.suppress(harnesslog.NotCacheable):
            ckey = harnesslog.cache_key(env.bundle)
        use_key = asm.key if len(asm.conversations) == 1 else None
        for conv in asm.conversations:
            folded = fold_conversation(
                conv,
                harness=harness.name,
                harness_source=harness.info.source,
                pricing=pricing,
                path_key=use_key,
                source_kind="vault",
                source_device=addr.device,
                source_ref=addr.source,
                cache_key=ckey,
                git_remote=env.host_facts.git_remote,
                fallback_branch=env.host_facts.branch,
                erased_lines=len(env.erased_lines),
            )
            refs_by_source.setdefault(addr.source, set()).add(folded.canonical_ref)
            stage.upsert(folded, source_kind="vault")
            # Free before folding the next conversation to halve per-session peak memory.
            del folded

    for harness in HARNESSES:
        addrs = sorted(list_primary_sources(vault, harness), key=lambda a: (a.device, a.source, a.generation or 0))
        for addr in addrs:
            _ingest_source(harness, addr)
            stage.maybe_commit()
        del addrs

    erased_src_names = {src for _, src in erased_sources}
    for hname, src in erased_sources:
        erased_refs.update(refs_by_source.get(src, ()))
        if (derived := _erased_ref_from_source(hname, src)) is not None:
            erased_refs.add(derived)
    refs_by_source.clear()
    if erased_refs or erased_src_names:
        doomed = [
            cref
            for cref, rank in stage.rank_by_ref.items()
            if cref in erased_refs or rank.source_ref in erased_src_names
        ]
        for cref in doomed:
            stage.delete(stage.rank_by_ref.pop(cref).session_id)
    stage.commit()
    return erased_refs


def _stream_legacy_sessions(
    stage: _StagingIndex, legacy_db: Path, pricing: PricingTable, erased_refs: set[str]
) -> tuple[dict[str, str], dict[str, set[str]], list[AnnotationEvent], dict[str, set[str]]]:
    aliases: dict[str, str] = {}
    owners: dict[str, set[str]] = {}
    user_tags: list[AnnotationEvent] = []
    derived_tags: dict[str, set[str]] = {}
    if not legacy_db.is_file():
        return aliases, owners, user_tags, derived_tags
    from siftd.legacy.reader import read_legacy_db

    legacy_db_str = str(legacy_db)

    def _ingest_one(ls: LegacySession) -> None:
        cref = session_ref(ls.harness, canonical_sid(ls.harness, ls.conversation.external_id))
        sess_id = session_id(cref)
        if ls.legacy_id and ls.legacy_id != sess_id:
            aliases[ls.legacy_id] = sess_id
        if ls.owners:
            owners.setdefault(sess_id, set()).update(ls.owners)
        if ls.derived_tags:
            derived_tags.setdefault(sess_id, set()).update(ls.derived_tags)
        for lt in ls.user_tags:
            if tag_name := lt.name.strip():
                ts = safe_utc_z(lt.applied_at) or safe_utc_z(ls.conversation.started_at) or "1970-01-01T00:00:00Z"
                with contextlib.suppress(ValueError):
                    user_tags.append(AnnotationEvent(target=cref, tag=tag_name, state="present", at=ts, by="legacy"))
        existing = stage.rank_by_ref.get(cref)
        if cref in erased_refs or (existing is not None and existing.source_kind == "vault"):
            return
        folded = fold_conversation(
            ls.conversation,
            harness=ls.harness,
            harness_source=ls.harness_source,
            pricing=pricing,
            source_kind="legacy",
            source_device=None,
            source_ref=legacy_db_str,
            git_remote=ls.git_remote,
            event_legacy_ids=ls.event_legacy_ids,
        )
        stage.upsert(folded, source_kind="legacy")

    for ls in read_legacy_db(legacy_db):
        _ingest_one(ls)
        stage.maybe_commit()
    stage.commit()
    return aliases, owners, user_tags, derived_tags


def _finalize_workspaces(conn: sqlite3.Connection) -> None:
    conn.execute(
        "DELETE FROM workspaces WHERE NOT EXISTS (SELECT 1 FROM sessions WHERE sessions.workspace_id = workspaces.id)"
    )
    conn.execute(
        "UPDATE workspaces SET "
        "first_seen_at = ("
        "    SELECT MIN(sw.first_seen_at) FROM stage_scratch._stage_ws sw WHERE sw.workspace_id = workspaces.id"
        "), "
        "last_seen_at = ("
        "    SELECT MAX(sw.last_seen_at) FROM stage_scratch._stage_ws sw WHERE sw.workspace_id = workspaces.id"
        "), "
        "git_remote = ("
        "    SELECT sw.git_remote FROM stage_scratch._stage_ws sw "
        "    WHERE sw.workspace_id = workspaces.id AND sw.git_remote IS NOT NULL "
        "    ORDER BY sw.session_id ASC LIMIT 1"
        ")"
    )


def _resolve_lineage(conn: sqlite3.Connection) -> None:
    link_rows = conn.execute(
        "SELECT rowid, session_id, kind, parent_external_id FROM session_links ORDER BY session_id, rowid"
    ).fetchall()
    if not link_rows:
        return
    by_ext: dict[tuple[str, str], str] = {}
    by_sid: dict[tuple[str, str], str] = {}
    harness_by_id: dict[str, str] = {}
    # Ascending id so duplicate (harness, external_id) keeps the last id, matching base's dict comprehension.
    for row in conn.execute("SELECT harness, external_id, sid, id FROM sessions ORDER BY id"):
        h, ext, s_val, sid = str(row["harness"]), str(row["external_id"]), str(row["sid"]), str(row["id"])
        by_ext[(h, ext)] = sid
        by_sid[(h, s_val)] = sid
        harness_by_id[sid] = h

    link_updates: list[tuple[str, int]] = []
    sess_updates: list[tuple[str | None, str | None, str]] = []
    for sid, group in itertools.groupby(link_rows, key=lambda r: str(r["session_id"])):
        harness = harness_by_id[sid]
        resolved: list[tuple[str | None, str]] = []
        for lr in group:
            pext = str(lr["parent_external_id"])
            pid = by_ext.get((harness, pext)) or by_sid.get((harness, pext))
            if pid is None:
                with contextlib.suppress(ValueError):
                    pid = by_sid.get((harness, canonical_sid(harness, pext)))
            pid = None if pid == sid else pid
            if pid is not None:
                link_updates.append((pid, int(lr["rowid"])))
            resolved.append((pid, str(lr["kind"])))
        sub = next((ln for ln in resolved if ln[1] == "subagent"), None)
        parent_id, parent_kind = (sub[0], "subagent") if sub is not None else resolved[0]
        sess_updates.append((parent_id, parent_kind, sid))

    if link_updates:
        conn.executemany("UPDATE session_links SET parent_session_id = ? WHERE rowid = ?", link_updates)
    if sess_updates:
        conn.executemany("UPDATE sessions SET parent_id = ?, parent_kind = ? WHERE id = ?", sess_updates)


def _insert_aliases_and_owners(
    stage: _StagingIndex,
    leg_aliases: dict[str, str],
    leg_owners: dict[str, set[str]],
    default_owner: str | None,
) -> None:
    if leg_aliases or leg_owners:
        valid_ids = {r.session_id for r in stage.rank_by_ref.values()}
        if alias_rows := [(a, sid) for a, sid in sorted(leg_aliases.items()) if sid in valid_ids]:
            stage.conn.executemany(
                "INSERT OR IGNORE INTO session_aliases (alias, session_id) VALUES (?, ?)", alias_rows
            )
        if owner_rows := [
            (sid, ow) for sid in sorted(leg_owners) if sid in valid_ids for ow in sorted(leg_owners[sid])
        ]:
            stage.conn.executemany("INSERT OR IGNORE INTO session_owners (session_id, owner) VALUES (?, ?)", owner_rows)
    if default_owner:
        stage.conn.execute(
            "INSERT OR IGNORE INTO session_owners (session_id, owner) "
            "SELECT s.id, ? FROM sessions s "
            "WHERE NOT EXISTS (SELECT 1 FROM session_owners o WHERE o.session_id = s.id) "
            "ORDER BY s.id",
            (default_owner,),
        )


def _populate_search_index(conn: sqlite3.Connection, search_idx: SearchIndex) -> None:
    cur = conn.execute(
        "SELECT session_id, units_json, chunks_json FROM stage_scratch._stage_search ORDER BY session_id"
    )
    try:
        while (row := cur.fetchone()) is not None:
            sid, units_raw, chunks_raw = str(row[0]), str(row[1]), str(row[2])
            units = [Unit(anchor=a, text=t) for a, t in json.loads(units_raw)]
            chunks = [Chunk(text=t, anchors=tuple(ancs), kind=k) for t, ancs, k in json.loads(chunks_raw)]
            search_idx.put(sid, units, chunks)
    finally:
        cur.close()
    conn.commit()


def _load_prior_atlas_if_needed(
    index_path: Path, *, build_atlas: bool, vectors_dir: Path | None, embedder: Embedder | None
) -> tuple[Any, Any, str | None]:
    if not (build_atlas and vectors_dir is not None and embedder is not None and index_path.is_file()):
        return None, None, None
    with contextlib.suppress(sqlite3.DatabaseError, OSError):
        ro = open_index_ro(index_path)
        try:
            return load_prior_atlas(ro)
        finally:
            ro.close()
    return None, None, None


def _finalize_meta_and_vectors(
    conn: sqlite3.Connection,
    search_idx: SearchIndex,
    *,
    db_id: str,
    vectors_dir: Path | None,
    embedder: Embedder | None,
    build_atlas: bool,
    prior_atlas: tuple[Any, Any, str | None],
) -> tuple[int, int, int, int, str]:
    summary = conn.execute(
        "SELECT COUNT(*), "
        "COALESCE(SUM(CASE WHEN source_kind = 'vault' THEN 1 ELSE 0 END), 0), "
        "COALESCE(SUM(CASE WHEN source_kind = 'legacy' THEN 1 ELSE 0 END), 0), "
        "COALESCE(MAX(COALESCE(NULLIF(ended_at, ''), started_at)), '1970-01-01T00:00:00Z') "
        "FROM sessions"
    ).fetchone()
    sessions_indexed, from_vault, from_legacy, built_at = (
        int(summary[0]),
        int(summary[1]),
        int(summary[2]),
        str(summary[3]),
    )
    meta_rows = [
        ("built_at", built_at),
        ("db_id", db_id),
        ("from_vault", str(from_vault)),
        ("from_legacy", str(from_legacy)),
    ]
    embedded_chunks, atlas_status = 0, "no_index"
    if vectors_dir is not None and embedder is not None:
        prior_sheet, prior_nb, prior_surveyed_at = prior_atlas
        store = VectorStore(vectors_dir, embedder)
        search_idx.embed_missing(store)
        embedded_chunks = sum(
            len(r[0]) // 4 for r in conn.execute("SELECT rows FROM searchidx_vrows WHERE space = ?", (store.space,))
        )
        meta_rows.extend(
            [("vectors_identity", store.identity), ("vectors_space", store.space), ("vectors_built_at", built_at)]
        )
        if build_atlas:
            atlas_status = build_atlas_cache(
                conn,
                search_idx,
                store,
                built_at=built_at,
                prior_sheet=prior_sheet,
                prior_neighbours=prior_nb,
                prior_surveyed_at=prior_surveyed_at,
            )
    conn.executemany("INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)", meta_rows)
    return sessions_indexed, from_vault, from_legacy, embedded_chunks, atlas_status


def _replay_annotations(
    conn: sqlite3.Connection,
    *,
    annotations_dir: Path | None,
    legacy_user_tags: Sequence[AnnotationEvent],
    derived_by_sid: Mapping[str, set[str]],
    legacy_derived: Mapping[str, set[str]],
) -> int:
    conn.execute("DELETE FROM session_tags")
    events = list(legacy_user_tags) + (read_annotations(annotations_dir) if annotations_dir is not None else [])
    folded_all = fold_annotations(events)
    eff = effective_tags_by_session(events)
    user_rows: list[tuple[str, str, str, str, str]] = []
    if eff:
        ref_to_sid = {
            str(r["canonical_ref"]): str(r["id"])
            for r in conn.execute(
                "SELECT canonical_ref, id FROM sessions WHERE canonical_ref IN (SELECT value FROM json_each(?))",
                (json.dumps(sorted(eff)),),
            )
        }
        for cref, tag_map in sorted(eff.items()):
            if (sid := ref_to_sid.get(cref)) is not None:
                user_rows.extend((sid, tag, "user", ev.at, ev.by) for tag, ev in sorted(tag_map.items()))
    if user_rows:
        conn.executemany(
            "INSERT INTO session_tags (session_id, tag, source, applied_at, applied_by) VALUES (?, ?, ?, ?, ?)",
            user_rows,
        )

    if derived_sids := sorted(derived_by_sid.keys() | legacy_derived.keys()):
        sess_info = {
            str(r["id"]): (str(r["canonical_ref"]), str(r["started_at"]))
            for r in conn.execute(
                "SELECT id, canonical_ref, started_at FROM sessions WHERE id IN (SELECT value FROM json_each(?))",
                (json.dumps(derived_sids),),
            )
        }
        derived_rows: list[tuple[str, str, str, str, str]] = []
        for sid in derived_sids:
            if (info := sess_info.get(sid)) is None:
                continue
            cref, started_at = info
            for tag in sorted(derived_by_sid.get(sid, set()) | legacy_derived.get(sid, set())):
                if (existing := folded_all.get((cref, tag))) is None or existing.state != "absent":
                    derived_rows.append((sid, tag, "derived", started_at, "siftd"))
        if derived_rows:
            conn.executemany(
                "INSERT OR IGNORE INTO session_tags (session_id, tag, source, applied_at, applied_by) "
                "VALUES (?, ?, ?, ?, ?)",
                derived_rows,
            )
    return len(user_rows)


def rebuild_index(
    *,
    index_path: Path,
    vault_dir: Path | None = None,
    annotations_dir: Path | None = None,
    legacy_db: Path | None = None,
    vectors_dir: Path | None = None,
    embedder: Embedder | None = None,
    default_owner: str | None = None,
    build_atlas: bool = True,
) -> RebuildResult:
    """Rebuild the disposable SQLite index from durable inputs and swap it atomically."""
    pricing = PricingTable(load_pricing_reference())
    db_id = hashlib.sha256(str(index_path.resolve()).encode("utf-8")).hexdigest()
    prior_atlas = _load_prior_atlas_if_needed(
        index_path, build_atlas=build_atlas, vectors_dir=vectors_dir, embedder=embedder
    )

    tag = f".{index_path.name}.{os.getpid()}.{threading.get_ident()}"
    staged_path, scratch_path = index_path.with_name(f"{tag}.staging"), index_path.with_name(f"{tag}.scratch")
    staged_conn = open_staging_index(staged_path)
    annotations_applied = 0
    try:
        stage = _StagingIndex(staged_conn, scratch_path)

        # Phase 1: stream vault then legacy sessions into staging.
        erased_refs = _stream_vault_sessions(stage, vault_dir, pricing) if vault_dir is not None else set()
        leg_aliases, leg_owners, leg_user_tags, leg_derived = (
            _stream_legacy_sessions(stage, legacy_db, pricing, erased_refs)
            if legacy_db is not None
            else ({}, {}, [], {})
        )

        # Phase 2: finalize relational tables and drop per-session streaming bookkeeping.
        _finalize_workspaces(staged_conn)
        _resolve_lineage(staged_conn)
        _insert_aliases_and_owners(stage, leg_aliases, leg_owners, default_owner)
        stage.clear_bookkeeping()
        erased_refs.clear()
        leg_aliases.clear()
        leg_owners.clear()

        # Phase 3: build FTS search index from scratch, then detach and unlink the scratch DB.
        search_idx = SearchIndex(staged_conn)
        _populate_search_index(staged_conn, search_idx)
        stage.detach_scratch()

        # Phase 4: embed missing vectors, compute atlas cache, and write index_meta.
        sessions_indexed, from_vault, from_legacy, embedded_chunks, atlas_status = _finalize_meta_and_vectors(
            staged_conn,
            search_idx,
            db_id=db_id,
            vectors_dir=vectors_dir,
            embedder=embedder,
            build_atlas=build_atlas,
            prior_atlas=prior_atlas,
        )

        # Phase 5: replay live annotations under index_write_lock and atomically swap.
        def _on_before_swap(conn: sqlite3.Connection) -> None:
            nonlocal annotations_applied
            annotations_applied = _replay_annotations(
                conn,
                annotations_dir=annotations_dir,
                legacy_user_tags=leg_user_tags,
                derived_by_sid=stage.derived_by_sid,
                legacy_derived=leg_derived,
            )

        finalize_and_swap_index(staged_conn, staged_path, index_path, on_before_swap=_on_before_swap)
    except BaseException:
        with contextlib.suppress(Exception):
            staged_conn.close()
        _unlink_sqlite_files(staged_path)
        raise
    finally:
        _unlink_sqlite_files(scratch_path)
    return RebuildResult(
        index_path,
        sessions_indexed,
        from_vault,
        from_legacy,
        annotations_applied,
        embedded_chunks,
        atlas_status,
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
    action: str,
    entity_id: str | None,
    tags: Sequence[str],
    owner: str | None,
) -> dict[str, object]:
    if not entity_id:
        raise ValueError("entity_id is required")
    if (row := resolve_session_row(conn, entity_id, owner=owner)) is None:
        raise FileNotFoundError("no matching entities found")
    if not (cleaned := [str(t).strip() for t in tags if str(t).strip()]):
        raise ValueError("tags must be non-empty")
    sess_id, cref, results = str(row["id"]), str(row["canonical_ref"]), []
    for t in cleaned:
        annotation_edge_ref(cref, t)
        present = (
            conn.execute("SELECT 1 FROM session_tags WHERE session_id = ? AND tag = ?", (sess_id, t)).fetchone()
            is not None
        )
        if action == "apply":
            ev = append_annotation(annotations_dir, device, target=cref, tag=t, state="present", by=actor)
            conn.execute(
                (
                    "INSERT INTO session_tags (session_id, tag, source, applied_at, applied_by) VALUES (?, ?, 'user', "
                    "?, ?) ON CONFLICT(session_id, tag) DO UPDATE SET source='user', applied_at=excluded.applied_at, "
                    "applied_by=excluded.applied_by"
                ),
                (sess_id, t, ev.at, ev.by),
            )
            results.append({"tag": t, "status": "applied", "count": int(not present)})
        elif not _tag_visible(conn, t, owner):
            results.append({"tag": t, "status": "not_found", "count": 0})
        else:
            if present:
                append_annotation(annotations_dir, device, target=cref, tag=t, state="absent", by=actor)
                conn.execute("DELETE FROM session_tags WHERE session_id = ? AND tag = ?", (sess_id, t))
            results.append({"tag": t, "status": "removed", "count": int(present)})
    conn.commit()
    return {"action": action, "results": results}


def _mutate_global_tag(
    conn: sqlite3.Connection,
    annotations_dir: Path,
    device: str,
    actor: str,
    action: str,
    old_name: str | None,
    new_name: str | None,
    tag_name: str | None,
    owner: str | None,
) -> dict[str, object]:
    src = ((old_name if action == "rename" else tag_name) or "").strip()
    dst = (new_name or "").strip() if action == "rename" else None
    if not src or (action == "rename" and not dst):
        raise ValueError(f"{action} requires tag name(s)")
    if not (targets := _tag_targets_exclusive(conn, src, owner)):
        raise FileNotFoundError(f"Tag not found: {src}")
    if dst is not None:
        annotation_edge_ref(targets[0][1], dst)
        if src == dst:
            return {"status": "renamed", "old_name": src, "new_name": dst}
        if _tag_visible(conn, dst, owner):
            raise ValueError(f"Tag already exists: {dst}")
    for sid_val, cref_val in targets:
        append_annotation(annotations_dir, device, target=cref_val, tag=src, state="absent", by=actor)
        conn.execute("DELETE FROM session_tags WHERE session_id = ? AND tag = ?", (sid_val, src))
        if dst is not None:
            ev_add = append_annotation(annotations_dir, device, target=cref_val, tag=dst, state="present", by=actor)
            conn.execute(
                (
                    "INSERT OR REPLACE INTO session_tags (session_id, tag, source, applied_at, applied_by) VALUES (?, "
                    "?, 'user', ?, ?)"
                ),
                (sid_val, dst, ev_add.at, ev_add.by),
            )
    conn.commit()
    return (
        {"status": "renamed", "old_name": src, "new_name": dst}
        if dst is not None
        else {"status": "deleted", "tag_name": src}
    )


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
            return _mutate_global_tag(
                conn, annotations_dir, device, actor, eff_action, old_name, new_name, tag_name, owner
            )
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()
