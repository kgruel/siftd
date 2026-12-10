"""Disposable index builder: full staged rebuild + swap, incremental locked in-place updates, and tag mutations.

Full rebuilds (:func:`rebuild_index`) stream vault + legacy v16 DB + annotations
into a staging database and atomically publish it via :func:`finalize_and_swap_index`
(recovering any hot rollback journal into its owning inode before ``os.replace``).
Incremental updates (:func:`update_index`) and live tag mutations
(:func:`apply_tag_mutation`) serialize on ``index_write_lock``, recover any hot
rollback journal into its owning inode first, and apply a single ``DELETE``-mode
transaction (falling back to full rebuild on global invalidation or concurrent
``inc_state`` movement).
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import os
import re
import sqlite3
import threading
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import unquote

import harnesslog
from ftsvec import Chunk, Embedder, Unit, VectorStore
from ftsvec import Index as SearchIndex
from ftsvec.keys import chunk_key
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
from siftd.index import schema as idx_schema
from siftd.index._atlas import build_atlas_cache, load_prior_atlas
from siftd.index._db import IndexBusyError, IndexUnavailableError, is_sqlite_busy, resolve_session_row
from siftd.index._rules import safe_utc_z
from siftd.index.folds import FoldedSession, fold_conversation
from siftd.index.schema import finalize_and_swap_index, open_staging_index
from siftd.legacy import reader as legacy_reader
from siftd.pricing import PriceEntry, PricingTable, load_pricing_reference

if TYPE_CHECKING:
    from siftd.capture.vault import DecodedEnvelope
    from siftd.legacy.reader import LegacySession, LegacyWatermark

FOLD_VERSION = 1
_COMMIT_EVERY = 256
_INC_STATE_KEYS = ("derived", "legacy_derived", "legacy_tags", "sources", "ws_remotes")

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


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _vault_device_name() -> str:
    return re.sub(r"[^a-z0-9-]+", "-", default_device_name().lower()).strip("-") or "local"


def _pricing_digest(entries: Sequence[PriceEntry]) -> str:
    rows = sorted((e.model, e.provider, e.effective_rates()) for e in entries)
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode("utf-8")).hexdigest()


def _legacy_watermark_digest(watermark: LegacyWatermark | None) -> str | None:
    if watermark is None:
        return None
    payload = {
        "status": watermark.status,
        "schema_version": watermark.schema_version,
        "user_version": watermark.user_version,
        "has_sequence": watermark.has_sequence,
        "tables": list(watermark.tables),
        "table_hashes": [list(pair) for pair in watermark.table_hashes],
        "table_spans": [list(span) for span in watermark.table_spans],
    }
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()[:32]


def _build_stamp(
    *,
    pricing_entries: Sequence[PriceEntry],
    default_owner: str | None,
    legacy_watermark: LegacyWatermark | None,
    vault_dir: Path | None,
    vectors_dir: Path | None,
    embedder: Embedder | None,
    build_atlas: bool,
) -> str:
    vectors_cfg: list[Any] | None = None
    if vectors_dir is not None and embedder is not None:
        store = VectorStore(vectors_dir, embedder)
        vectors_cfg = [store.identity, store.space, str(vectors_dir.resolve()), bool(build_atlas)]
    return _canonical_json(
        {
            "schema_version": idx_schema.INDEX_SCHEMA_VERSION,
            "fold_version": FOLD_VERSION,
            "pricing_digest": _pricing_digest(pricing_entries),
            "harness_versions": {
                "ir": harnesslog.IR_VERSION,
                "harnesses": {h.name: h.version for h in HARNESSES},
            },
            "default_owner": default_owner,
            "legacy_watermark": _legacy_watermark_digest(legacy_watermark),
            "vault_key": str(vault_dir.resolve()) if vault_dir is not None else None,
            "vectors_cfg": vectors_cfg,
        }
    )


def _source_key(device: str, source: str) -> str:
    return f"{device}\0{source}"


def _split_source_key(key: str) -> tuple[str, str]:
    dev, _, src = key.partition("\0")
    return dev, src


def _encode_source_entry(source: str, fp: str, refs: Sequence[str], *, erased: bool) -> str | list[Any]:
    sorted_refs = sorted(set(refs))
    if erased:
        return [fp, sorted_refs, 1]
    if sorted_refs == [f"session:{source}"]:
        return fp
    return [fp, sorted_refs]


def _decode_source_entry(source: str, entry: Any) -> tuple[str, tuple[str, ...], bool]:
    if isinstance(entry, str):
        return entry, (f"session:{source}",), False
    return str(entry[0]), tuple(str(r) for r in entry[1]), len(entry) >= 3 and bool(entry[2])


def _parse_inc_state(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(obj, dict) or not all(k in obj for k in _INC_STATE_KEYS):
        return None
    if not isinstance(obj["sources"], dict) or not isinstance(obj["ws_remotes"], dict):
        return None
    if not isinstance(obj["derived"], dict) or not isinstance(obj["legacy_derived"], dict):
        return None
    if not isinstance(obj["legacy_tags"], list):
        return None
    return obj


def _collect_side_sources(vault: Vault) -> dict[tuple[str, str], list[Address]]:
    by_parent: dict[tuple[str, str], list[Address]] = {}
    for at in vault.sources():
        idx = at.source.find("/side/")
        if idx != -1:
            by_parent.setdefault((at.device, at.source[:idx]), []).append(at)
    return by_parent


def _source_fingerprint(
    vault: Vault, addr: Address, primary_gen: Generation, side_addrs: Sequence[Address]
) -> str | None:
    try:
        facts_ik: str | None = vault.generation(Address(addr.device, f"{addr.source}/facts.json")).input_key
    except VaultError as exc:
        if exc.code == "source-unknown":
            facts_ik = None
        else:
            return None
    side_iks: list[tuple[str, str]] = []
    for sat in side_addrs:
        try:
            side_iks.append((sat.source, vault.generation(sat).input_key))
        except VaultError as exc:
            if exc.code != "source-unknown":
                return None
    side_iks.sort()
    payload = [
        primary_gen.input_key,
        primary_gen.path,
        primary_gen.terminated,
        primary_gen.address.generation,
        facts_ik,
        side_iks,
    ]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode("utf-8")).hexdigest()[:32]


def _rank_for_folded(folded: FoldedSession, source_kind: str) -> _SessionRank:
    return _SessionRank(
        session_id=folded.session_id,
        source_kind=source_kind,
        event_count=len(folded.events),
        rank_ts=str(folded.catalog.get("ended_at") or folded.catalog.get("started_at") or ""),
        source_device=str(folded.catalog.get("source_device") or ""),
        source_ref=str(folded.catalog.get("source_ref") or ""),
    )


def _insert_folded_session(conn: sqlite3.Connection, folded: FoldedSession) -> None:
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
        _insert_many(conn, table, rows, or_replace=rep)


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


def _is_byte_whole_erased(gen: Generation) -> bool:
    return gen.through_byte > 0 and sum(length for _, length in gen.erased) >= gen.through_byte


def _is_whole_erased(gen: Generation, erased_lines: tuple[int, ...], convs: Sequence[Any]) -> bool:
    if _is_byte_whole_erased(gen):
        return True
    return bool(erased_lines) and not convs


def _erased_ref_from_source(harness_name: str, source: str) -> str | None:
    prefix = f"{harness_name}/"
    raw_sid = unquote(source[len(prefix) :] if source.startswith(prefix) else source)
    with contextlib.suppress(ValueError):
        return session_ref(harness_name, canonical_sid(harness_name, raw_sid))
    return None


def _erased_refs_for(harness_name: str, source: str, asm_key: Any) -> list[str]:
    refs: set[str] = set()
    if asm_key is not None and asm_key.sid:
        with contextlib.suppress(ValueError):
            refs.add(session_ref(harness_name, asm_key.sid))
    if (derived := _erased_ref_from_source(harness_name, source)) is not None:
        refs.add(derived)
    return sorted(refs)


def _fold_conversations(
    env: DecodedEnvelope, harness: Harness, addr: Address, pricing: PricingTable, asm: Any
) -> Iterator[FoldedSession]:
    ckey: str | None = None
    with contextlib.suppress(harnesslog.NotCacheable):
        ckey = harnesslog.cache_key(env.bundle)
    use_key = asm.key if len(asm.conversations) == 1 else None
    for conv in asm.conversations:
        yield fold_conversation(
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
        cand = _rank_for_folded(folded, source_kind)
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

        _insert_folded_session(self.conn, folded)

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


def _stream_vault_sessions(
    stage: _StagingIndex, vault_dir: Path, pricing: PricingTable
) -> tuple[set[str], dict[str, Any], bool]:
    if not (vault_dir / "vault.json").is_file():
        return set(), {}, True
    from siftd.capture.vault import list_primary_sources, reconstruct_bundle

    vault = Vault(vault_dir, _vault_device_name())
    side_by_parent = _collect_side_sources(vault)
    sources_map: dict[str, Any] = {}
    erased_sources: set[tuple[str, str]] = set()
    erased_refs: set[str] = set()
    inc_state_valid = True

    def _record_erased_source(harness: Harness, addr: Address, asm_key: Any, gen: Generation | None) -> None:
        nonlocal inc_state_valid
        erased_sources.add((harness.name, addr.source))
        erefs = _erased_refs_for(harness.name, addr.source, asm_key)
        erased_refs.update(erefs)
        side_addrs = side_by_parent.get((addr.device, addr.source), ())
        fp: str | None = None
        if gen is None:
            try:
                gen = vault.generation(addr)
            except VaultError:
                inc_state_valid = False
        if gen is not None:
            fp = _source_fingerprint(vault, addr, gen, side_addrs)
            if fp is None:
                inc_state_valid = False
        sources_map[_source_key(addr.device, addr.source)] = _encode_source_entry(
            addr.source, fp or "", erefs, erased=True
        )

    def _ingest_source(harness: Harness, addr: Address) -> None:
        nonlocal inc_state_valid
        try:
            env = reconstruct_bundle(vault, harness, addr, tail=False)
        except VaultError as exc:
            if exc.code == "erased":
                _record_erased_source(harness, addr, None, None)
            return
        if _is_byte_whole_erased(env.generation):
            _record_erased_source(harness, addr, harness.key(env.bundle.path), env.generation)
            return
        asm = harnesslog.assemble(env.bundle)
        if _is_whole_erased(env.generation, env.erased_lines, asm.conversations):
            _record_erased_source(harness, addr, asm.key, env.generation)
            return
        fp = _source_fingerprint(vault, addr, env.generation, side_by_parent.get((addr.device, addr.source), ()))
        if fp is None:
            inc_state_valid = False
        conv_refs: list[str] = []
        for folded in _fold_conversations(env, harness, addr, pricing, asm):
            conv_refs.append(folded.canonical_ref)
            stage.upsert(folded, source_kind="vault")
            # Free before folding the next conversation to halve per-session peak memory.
            del folded
        sources_map[_source_key(addr.device, addr.source)] = _encode_source_entry(
            addr.source, fp or "", conv_refs, erased=False
        )

    for harness in HARNESSES:
        addrs = sorted(list_primary_sources(vault, harness), key=lambda a: (a.device, a.source, a.generation or 0))
        for addr in addrs:
            _ingest_source(harness, addr)
            stage.maybe_commit()
        del addrs

    erased_src_names = {src for _, src in erased_sources}
    if erased_src_names:
        for skey, entry in sources_map.items():
            _, src = _split_source_key(skey)
            if src in erased_src_names:
                _, refs, _ = _decode_source_entry(src, entry)
                erased_refs.update(refs)
    if erased_refs or erased_src_names:
        doomed = [
            cref
            for cref, rank in stage.rank_by_ref.items()
            if cref in erased_refs or rank.source_ref in erased_src_names
        ]
        for cref in doomed:
            stage.delete(stage.rank_by_ref.pop(cref).session_id)
    stage.commit()
    return erased_refs, sources_map, inc_state_valid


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
        ro = idx_schema.open_index_ro(index_path)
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
    build_stamp: str,
    vectors_dir: Path | None,
    embedder: Embedder | None,
    build_atlas: bool,
    prior_atlas: tuple[Any, Any, str | None],
    update_atlas: bool = True,
    extra_meta: Sequence[tuple[str, str]] = (),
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
        ("fold_version", str(FOLD_VERSION)),
        ("build_stamp", build_stamp),
        *extra_meta,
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
            atlas_row = (
                None
                if update_atlas
                else conn.execute("SELECT status FROM atlas_cache WHERE key = 'default'").fetchone()
            )
            if update_atlas or atlas_row is None:
                atlas_status = build_atlas_cache(
                    conn,
                    search_idx,
                    store,
                    built_at=built_at,
                    prior_sheet=prior_sheet,
                    prior_neighbours=prior_nb,
                    prior_surveyed_at=prior_surveyed_at,
                )
            else:
                atlas_status = str(atlas_row[0])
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


def _read_stage_ws_remotes(conn: sqlite3.Connection) -> dict[str, list[str]]:
    return {
        str(r[0]): [str(r[1]), str(r[2])]
        for r in conn.execute(
            "SELECT workspace_id, MIN(session_id), git_remote FROM stage_scratch._stage_ws "
            "WHERE git_remote IS NOT NULL GROUP BY workspace_id ORDER BY workspace_id"
        )
    }


def _write_inc_state(
    conn: sqlite3.Connection,
    *,
    sources_map: Mapping[str, Any],
    ws_remotes: Mapping[str, list[str]],
    derived_by_sid: Mapping[str, set[str]],
    legacy_derived: Mapping[str, set[str]],
    legacy_user_tags: Sequence[AnnotationEvent],
) -> None:
    inc_json = _canonical_json(
        {
            "derived": {sid: sorted(tags) for sid, tags in derived_by_sid.items() if tags},
            "legacy_derived": {sid: sorted(tags) for sid, tags in legacy_derived.items() if tags},
            "legacy_tags": sorted([ev.target, ev.tag, ev.at, ev.by] for ev in legacy_user_tags),
            "sources": sources_map,
            "ws_remotes": ws_remotes,
        }
    )
    conn.execute("INSERT OR REPLACE INTO index_meta (key, value) VALUES ('inc_state', ?)", (inc_json,))
    del inc_json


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
    incremental: bool = False,
) -> RebuildResult:
    """Rebuild the disposable SQLite index from durable inputs and swap it atomically."""
    if incremental:
        return update_index(
            index_path=index_path,
            vault_dir=vault_dir,
            annotations_dir=annotations_dir,
            legacy_db=legacy_db,
            vectors_dir=vectors_dir,
            embedder=embedder,
            default_owner=default_owner,
            build_atlas=build_atlas,
        )
    pricing_entries = load_pricing_reference()
    pricing = PricingTable(pricing_entries)
    wm_before = legacy_reader.read_legacy_watermark(legacy_db)
    stamp = _build_stamp(
        pricing_entries=pricing_entries,
        default_owner=default_owner,
        legacy_watermark=wm_before,
        vault_dir=vault_dir,
        vectors_dir=vectors_dir,
        embedder=embedder,
        build_atlas=build_atlas,
    )
    del pricing_entries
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
        erased_refs, sources_map, inc_state_valid = (
            _stream_vault_sessions(stage, vault_dir, pricing) if vault_dir is not None else (set(), {}, True)
        )
        leg_aliases, leg_owners, leg_user_tags, leg_derived = (
            _stream_legacy_sessions(stage, legacy_db, pricing, erased_refs)
            if legacy_db is not None
            else ({}, {}, [], {})
        )
        if legacy_db is not None and legacy_db.is_file():
            wm_after = legacy_reader.read_legacy_watermark(legacy_db)
            if wm_after != wm_before or (wm_before is not None and wm_before.status == "unreadable"):
                inc_state_valid = False
        elif wm_before is not None:
            inc_state_valid = False

        # Phase 2: finalize relational tables and drop per-session streaming bookkeeping.
        _finalize_workspaces(staged_conn)
        ws_remotes = _read_stage_ws_remotes(staged_conn) if inc_state_valid else {}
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
            build_stamp=stamp,
            vectors_dir=vectors_dir,
            embedder=embedder,
            build_atlas=build_atlas,
            prior_atlas=prior_atlas,
        )
        if inc_state_valid:
            _write_inc_state(
                staged_conn,
                sources_map=sources_map,
                ws_remotes=ws_remotes,
                derived_by_sid=stage.derived_by_sid,
                legacy_derived=leg_derived,
                legacy_user_tags=leg_user_tags,
            )
        sources_map.clear()
        ws_remotes.clear()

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


# --- Incremental index updater -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _IncPlan:
    changed_keys: frozenset[str]
    removed_keys: frozenset[str]
    new_sources: dict[str, Any]
    to_delete: tuple[str, ...]
    to_upsert: tuple[tuple[_SessionRank, FoldedSession], ...]


@dataclass(frozen=True, slots=True)
class _DeleteOp:
    sid: str
    workspace_id: str | None
    harness: str
    external_id: str
    sid_val: str


@dataclass(frozen=True, slots=True)
class _UpsertOp:
    folded: FoldedSession
    existed: bool
    old_ws_id: str | None
    old_harness: str | None
    old_ext: str | None
    old_sid_val: str | None
    old_aliases: tuple[str, ...]
    old_owners: tuple[str, ...]


def _read_index_meta_ro(
    index_path: Path,
) -> tuple[Literal["ok", "hot_journal", "unavailable"], tuple[int, dict[str, str]] | None]:
    if not index_path.is_file():
        return "unavailable", None
    try:
        ro = idx_schema.open_index_ro(index_path)
        try:
            ver = idx_schema.read_schema_version(ro)
            if ver is None:
                return "unavailable", None
            meta = {str(r["key"]): str(r["value"]) for r in ro.execute("SELECT key, value FROM index_meta")}
            return "ok", (ver, meta)
        finally:
            ro.close()
    except sqlite3.OperationalError as exc:
        if idx_schema.is_hot_journal_error(exc, index_path):
            return "hot_journal", None
        return "unavailable", None
    except (sqlite3.DatabaseError, OSError):
        return "unavailable", None


def _fast_noop_result(
    index_path: Path,
    meta: Mapping[str, str],
    inc_state: Mapping[str, Any],
    *,
    annotations_dir: Path | None,
    vectors_dir: Path | None,
    embedder: Embedder | None,
    build_atlas: bool,
) -> RebuildResult | None:
    try:
        ro = idx_schema.open_index_ro(index_path)
        try:
            existing_tags = _read_existing_session_tags(ro)
            desired_tags = _compute_desired_tags(
                ro,
                annotations_dir=annotations_dir,
                legacy_tags_raw=inc_state["legacy_tags"],
                derived=inc_state["derived"],
                legacy_derived=inc_state["legacy_derived"],
            )
            if existing_tags != desired_tags:
                return None
            sessions_indexed = int(ro.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])
            from_vault = int(meta.get("from_vault", "0"))
            from_legacy = int(meta.get("from_legacy", "0"))
            annotations_applied = sum(1 for src, _, _ in existing_tags.values() if src == "user")
            embedded_chunks, atlas_status = 0, "no_index"
            if vectors_dir is not None and embedder is not None:
                store = VectorStore(vectors_dir, embedder)
                embedded_chunks = sum(
                    len(r[0]) // 4
                    for r in ro.execute("SELECT rows FROM searchidx_vrows WHERE space = ?", (store.space,))
                )
                if build_atlas:
                    row = ro.execute("SELECT status FROM atlas_cache WHERE key = 'default'").fetchone()
                    atlas_status = str(row[0]) if row is not None else "no_index"
        finally:
            ro.close()
    except (sqlite3.DatabaseError, OSError, ValueError):
        return None
    return RebuildResult(
        index_path,
        sessions_indexed,
        from_vault,
        from_legacy,
        annotations_applied,
        embedded_chunks,
        atlas_status,
    )


def _scan_vault_sources(
    vault_dir: Path | None,
) -> tuple[Vault | None, dict[str, tuple[Harness, Address]], dict[str, str]] | None:
    if vault_dir is None or not (vault_dir / "vault.json").is_file():
        return None, {}, {}
    from siftd.capture.vault import list_primary_sources

    vault = Vault(vault_dir, _vault_device_name())
    side_by_parent = _collect_side_sources(vault)
    current_addrs: dict[str, tuple[Harness, Address]] = {}
    current_fps: dict[str, str] = {}
    for harness in HARNESSES:
        addrs = sorted(list_primary_sources(vault, harness), key=lambda a: (a.device, a.source, a.generation or 0))
        for addr in addrs:
            try:
                gen = vault.generation(addr)
            except VaultError:
                return None
            fp = _source_fingerprint(vault, addr, gen, side_by_parent.get((addr.device, addr.source), ()))
            if fp is None:
                return None
            key = _source_key(addr.device, addr.source)
            current_addrs[key] = (harness, addr)
            current_fps[key] = fp
    return vault, current_addrs, current_fps


def _decode_one_source(
    vault: Vault, harness: Harness, addr: Address, pricing: PricingTable
) -> tuple[str, list[str], list[FoldedSession]]:
    from siftd.capture.vault import reconstruct_bundle

    try:
        env = reconstruct_bundle(vault, harness, addr, tail=False)
    except VaultError as exc:
        if exc.code == "erased":
            return "erased", _erased_refs_for(harness.name, addr.source, None), []
        return "skip", [], []
    if _is_byte_whole_erased(env.generation):
        return "erased", _erased_refs_for(harness.name, addr.source, harness.key(env.bundle.path)), []
    asm = harnesslog.assemble(env.bundle)
    if _is_whole_erased(env.generation, env.erased_lines, asm.conversations):
        return "erased", _erased_refs_for(harness.name, addr.source, asm.key), []
    folded_list = list(_fold_conversations(env, harness, addr, pricing, asm))
    return "live", [f.canonical_ref for f in folded_list], folded_list


def _collect_erased_sets(
    new_sources: Mapping[str, Any], newly_erased_src_names: set[str]
) -> tuple[dict[str, tuple[str, tuple[str, ...], bool]], set[str], set[str], set[str]]:
    decoded_new: dict[str, tuple[str, tuple[str, ...], bool]] = {}
    all_erased_src: set[str] = set()
    all_erased_refs: set[str] = set()
    for key, entry in new_sources.items():
        _, src = _split_source_key(key)
        info = _decode_source_entry(src, entry)
        decoded_new[key] = info
        if info[2]:
            all_erased_src.add(src)
            all_erased_refs.update(info[1])
    extra_affected: set[str] = set()
    if all_erased_src:
        for key, (_, refs, is_erased) in decoded_new.items():
            if not is_erased and _split_source_key(key)[1] in all_erased_src:
                all_erased_refs.update(refs)
                if _split_source_key(key)[1] in newly_erased_src_names:
                    extra_affected.update(refs)
    return decoded_new, all_erased_src, all_erased_refs, extra_affected


def _plan_incremental_vault(
    vault: Vault | None,
    current_addrs: Mapping[str, tuple[Harness, Address]],
    current_fps: Mapping[str, str],
    prev_sources: Mapping[str, Any],
    pricing: PricingTable,
    *,
    has_legacy: bool,
) -> _IncPlan | None:
    prev_info = {k: _decode_source_entry(_split_source_key(k)[1], v) for k, v in prev_sources.items()}
    changed_keys = frozenset(k for k, fp in current_fps.items() if k not in prev_info or prev_info[k][0] != fp)
    removed_keys = frozenset(set(prev_info) - set(current_fps))
    new_sources: dict[str, Any] = {
        k: v for k, v in prev_sources.items() if k not in changed_keys and k not in removed_keys
    }
    affected_refs: set[str] = set()
    unerased_src_names: set[str] = set()
    newly_erased_src_names: set[str] = set()
    prev_erased_cleared = False
    live_by_key: dict[str, list[FoldedSession]] = {}

    for key in removed_keys:
        _, prev_refs, prev_erased = prev_info[key]
        affected_refs.update(prev_refs)
        if prev_erased:
            prev_erased_cleared = True
            unerased_src_names.add(_split_source_key(key)[1])

    for key in current_addrs:
        if key not in changed_keys or vault is None:
            continue
        harness, addr = current_addrs[key]
        prev_entry = prev_info.get(key)
        prev_erased = prev_entry[2] if prev_entry is not None else False
        if prev_entry is not None:
            affected_refs.update(prev_entry[1])
        status, refs, folded_list = _decode_one_source(vault, harness, addr, pricing)
        if status == "skip":
            if prev_erased:
                prev_erased_cleared = True
                unerased_src_names.add(addr.source)
            continue
        if status == "erased":
            new_sources[key] = _encode_source_entry(addr.source, current_fps[key], refs, erased=True)
            affected_refs.update(refs)
            newly_erased_src_names.add(addr.source)
        else:
            new_sources[key] = _encode_source_entry(addr.source, current_fps[key], refs, erased=False)
            affected_refs.update(refs)
            live_by_key[key] = folded_list
            if prev_erased:
                prev_erased_cleared = True
                unerased_src_names.add(addr.source)

    decoded_new, all_erased_src, all_erased_refs, extra_affected = _collect_erased_sets(
        new_sources, newly_erased_src_names
    )
    affected_refs.update(extra_affected)
    if unerased_src_names:
        for key, (_, refs, is_erased) in decoded_new.items():
            if not is_erased and _split_source_key(key)[1] in unerased_src_names:
                affected_refs.update(refs)

    live_affected = affected_refs - all_erased_refs
    if vault is not None and live_affected:
        for key, (harness, addr) in current_addrs.items():
            if key in changed_keys or key not in decoded_new:
                continue
            _, refs, is_erased = decoded_new[key]
            if is_erased or addr.source in all_erased_src or not any(r in live_affected for r in refs):
                continue
            status, _p_refs, folded_list = _decode_one_source(vault, harness, addr, pricing)
            if status == "live":
                live_by_key[key] = [f for f in folded_list if f.canonical_ref in live_affected]

    winners: dict[str, tuple[_SessionRank, FoldedSession]] = {}
    for key in current_addrs:
        if key not in live_by_key or _split_source_key(key)[1] in all_erased_src:
            continue
        for folded in live_by_key[key]:
            cref = folded.canonical_ref
            if cref not in live_affected:
                continue
            rank = _rank_for_folded(folded, "vault")
            prev_win = winners.get(cref)
            if prev_win is None or rank.rank_key() > prev_win[0].rank_key():
                winners[cref] = (rank, folded)

    to_delete: list[str] = []
    to_upsert: list[tuple[_SessionRank, FoldedSession]] = []
    for cref in sorted(affected_refs):
        if cref in all_erased_refs or cref not in winners:
            to_delete.append(cref)
        else:
            to_upsert.append(winners[cref])

    if has_legacy and (prev_erased_cleared or any(cref not in all_erased_refs for cref in to_delete)):
        return None
    to_upsert.sort(key=lambda item: item[1].session_id)
    return _IncPlan(changed_keys, removed_keys, new_sources, tuple(to_delete), tuple(to_upsert))


def _pre_embed_chunks(index_path: Path, vectors_dir: Path | None, embedder: Embedder | None, plan: _IncPlan) -> None:
    if vectors_dir is None or embedder is None or not plan.to_upsert:
        return
    store = VectorStore(vectors_dir, embedder)
    winning_folded: list[FoldedSession] = [folded for _, folded in plan.to_upsert]
    cached_shas: set[bytes] = set()
    with contextlib.suppress(sqlite3.DatabaseError, OSError):
        ro = idx_schema.open_index_ro(index_path)
        try:
            up_sids = [folded.session_id for _, folded in plan.to_upsert]
            existing_rows = {
                str(r["id"]): r
                for r in ro.execute(
                    "SELECT s.id, s.source_kind, s.source_device, s.source_ref, s.started_at, s.ended_at, "
                    "(SELECT COUNT(*) FROM events e WHERE e.session_id = s.id) AS ev_cnt "
                    "FROM sessions s WHERE s.id IN (SELECT value FROM json_each(?))",
                    (json.dumps(up_sids),),
                )
            }
            winning_folded = []
            for rank, folded in plan.to_upsert:
                row = existing_rows.get(folded.session_id)
                if row is not None and str(row["source_kind"]) == "vault":
                    existing_key = _source_key(str(row["source_device"] or ""), str(row["source_ref"] or ""))
                    if existing_key not in plan.changed_keys and existing_key not in plan.removed_keys:
                        existing_rank = (
                            int(row["ev_cnt"]),
                            str(row["ended_at"] or row["started_at"] or ""),
                            str(row["source_device"] or ""),
                            str(row["source_ref"] or ""),
                        )
                        if rank.rank_key() <= existing_rank:
                            continue
                winning_folded.append(folded)
            if not winning_folded:
                return
            win_sids = [f.session_id for f in winning_folded]
            cached_shas = {
                bytes(r[0])
                for r in ro.execute(
                    "SELECT DISTINCT c.sha FROM searchidx_docs d "
                    "JOIN searchidx_vrows v ON v.doc = d.ord AND v.space = ? "
                    "JOIN searchidx_chunks c ON c.doc = d.ord "
                    "WHERE d.doc IN (SELECT value FROM json_each(?))",
                    (store.space, json.dumps(win_sids)),
                )
            }
        finally:
            ro.close()
    texts = list(
        dict.fromkeys(
            ch.text for folded in winning_folded for ch in folded.search_chunks if chunk_key(ch.text) not in cached_shas
        )
    )
    if not texts:
        return
    for i in range(0, len(texts), 64):
        batch = texts[i : i + 64]
        store.add(batch, embedder.embed(batch, "document"))


def _collect_phase2_ops(
    conn: sqlite3.Connection, plan: _IncPlan
) -> tuple[list[_DeleteOp], list[_UpsertOp], set[str], dict[str, set[str]], dict[str, list[tuple[str, str | None]]]]:
    deletes: list[_DeleteOp] = []
    upserts: list[_UpsertOp] = []
    touched_ws: set[str] = set()
    ws_affected_sids: dict[str, set[str]] = {}
    ws_upserted_remotes: dict[str, list[tuple[str, str | None]]] = {}

    for cref in plan.to_delete:
        row = conn.execute(
            "SELECT id, workspace_id, harness, external_id, sid FROM sessions WHERE canonical_ref = ?", (cref,)
        ).fetchone()
        if row is None:
            continue
        sid = str(row["id"])
        wid = str(row["workspace_id"]) if row["workspace_id"] is not None else None
        deletes.append(_DeleteOp(sid, wid, str(row["harness"]), str(row["external_id"]), str(row["sid"])))
        if wid is not None:
            touched_ws.add(wid)
            ws_affected_sids.setdefault(wid, set()).add(sid)

    for rank, folded in plan.to_upsert:
        row = conn.execute(
            "SELECT id, source_kind, source_device, source_ref, workspace_id, harness, external_id, sid, "
            "started_at, ended_at FROM sessions WHERE canonical_ref = ?",
            (folded.canonical_ref,),
        ).fetchone()
        if row is not None and str(row["source_kind"]) == "vault":
            existing_key = _source_key(str(row["source_device"] or ""), str(row["source_ref"] or ""))
            if existing_key not in plan.changed_keys and existing_key not in plan.removed_keys:
                ev_cnt = int(
                    conn.execute("SELECT COUNT(*) FROM events WHERE session_id = ?", (row["id"],)).fetchone()[0]
                )
                existing_rank = (
                    ev_cnt,
                    str(row["ended_at"] or row["started_at"] or ""),
                    str(row["source_device"] or ""),
                    str(row["source_ref"] or ""),
                )
                if rank.rank_key() <= existing_rank:
                    continue
        old_ws_id = str(row["workspace_id"]) if (row is not None and row["workspace_id"] is not None) else None
        old_aliases = (
            tuple(
                str(r[0])
                for r in conn.execute("SELECT alias FROM session_aliases WHERE session_id = ?", (folded.session_id,))
            )
            if row is not None
            else ()
        )
        old_owners = (
            tuple(
                str(r[0])
                for r in conn.execute("SELECT owner FROM session_owners WHERE session_id = ?", (folded.session_id,))
            )
            if row is not None
            else ()
        )
        upserts.append(
            _UpsertOp(
                folded=folded,
                existed=row is not None,
                old_ws_id=old_ws_id,
                old_harness=str(row["harness"]) if row is not None else None,
                old_ext=str(row["external_id"]) if row is not None else None,
                old_sid_val=str(row["sid"]) if row is not None else None,
                old_aliases=old_aliases,
                old_owners=old_owners,
            )
        )
        if old_ws_id is not None:
            touched_ws.add(old_ws_id)
            ws_affected_sids.setdefault(old_ws_id, set()).add(folded.session_id)
        if (ws := folded.workspace) is not None:
            new_wid = str(ws["id"])
            touched_ws.add(new_wid)
            ws_upserted_remotes.setdefault(new_wid, []).append((folded.session_id, ws["git_remote"]))

    return deletes, upserts, touched_ws, ws_affected_sids, ws_upserted_remotes


def _ws_remote_provider_lost(
    conn: sqlite3.Connection,
    ws_remotes: Mapping[str, list[str]],
    touched_ws: set[str],
    deleted_sids: set[str],
    upserted_by_sid: Mapping[str, FoldedSession],
    ws_affected_sids: Mapping[str, set[str]],
    ws_upserted_remotes: Mapping[str, list[tuple[str, str | None]]],
) -> bool:
    for wid in sorted(touched_ws):
        if wid not in ws_remotes:
            continue
        old_psid = ws_remotes[wid][0]
        lost = old_psid in deleted_sids
        if not lost and old_psid in upserted_by_sid:
            uf = upserted_by_sid[old_psid]
            lost = uf.workspace is None or str(uf.workspace["id"]) != wid or not uf.workspace["git_remote"]
        if not lost:
            continue
        if any(rem and sid < old_psid for sid, rem in ws_upserted_remotes.get(wid, ())):
            continue
        aff = sorted(ws_affected_sids.get(wid, set()))
        rem_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM sessions WHERE workspace_id = ? AND id NOT IN (SELECT value FROM json_each(?))",
                (wid, json.dumps(aff)),
            ).fetchone()[0]
        )
        if rem_count > 0:
            return True
    return False


def _refresh_touched_workspaces(
    conn: sqlite3.Connection,
    touched_ws: set[str],
    ws_remotes: dict[str, list[str]],
    deleted_sids: set[str],
    upserted_by_sid: Mapping[str, FoldedSession],
    ws_upserted_remotes: Mapping[str, list[tuple[str, str | None]]],
) -> None:
    for wid in sorted(touched_ws):
        agg = conn.execute(
            "SELECT COUNT(*), MIN(started_at), MAX(COALESCE(NULLIF(ended_at, ''), started_at)) "
            "FROM sessions WHERE workspace_id = ?",
            (wid,),
        ).fetchone()
        if int(agg[0]) == 0:
            conn.execute("DELETE FROM workspaces WHERE id = ?", (wid,))
            ws_remotes.pop(wid, None)
            continue
        cands: list[tuple[str, str]] = [(sid, rem) for sid, rem in ws_upserted_remotes.get(wid, ()) if rem]
        if wid in ws_remotes:
            old_psid, old_rem = ws_remotes[wid]
            if old_psid not in deleted_sids and old_psid not in upserted_by_sid:
                cands.append((old_psid, old_rem))
        if cands:
            best_sid, best_rem = min(cands, key=lambda x: x[0])
            ws_remotes[wid] = [best_sid, best_rem]
            new_remote: str | None = best_rem
        else:
            ws_remotes.pop(wid, None)
            new_remote = None
        conn.execute(
            "UPDATE workspaces SET first_seen_at = ?, last_seen_at = ?, git_remote = ? WHERE id = ?",
            (str(agg[1]), str(agg[2]), new_remote, wid),
        )


def _lookup_parent_id(
    conn: sqlite3.Connection, harness: str, pext: str, cache: dict[tuple[str, str], str | None]
) -> str | None:
    key = (harness, pext)
    if key in cache:
        return cache[key]
    row = conn.execute(
        "SELECT id FROM sessions WHERE harness = ? AND external_id = ? ORDER BY id DESC LIMIT 1", key
    ).fetchone()
    pid = str(row[0]) if row is not None else None
    if pid is None:
        with contextlib.suppress(ValueError):
            row = conn.execute(
                "SELECT id FROM sessions WHERE canonical_ref = ?", (session_ref(harness, pext),)
            ).fetchone()
            pid = str(row[0]) if row is not None else None
    if pid is None:
        with contextlib.suppress(ValueError):
            row = conn.execute(
                "SELECT id FROM sessions WHERE canonical_ref = ?",
                (session_ref(harness, canonical_sid(harness, pext)),),
            ).fetchone()
            pid = str(row[0]) if row is not None else None
    cache[key] = pid
    return pid


def _resolve_affected_lineage(
    conn: sqlite3.Connection, deletes: Sequence[_DeleteOp], upserts: Sequence[_UpsertOp]
) -> None:
    if not deletes and not upserts:
        return
    deleted_sids = {d.sid for d in deletes}
    touched_sids = deleted_sids | {u.folded.session_id for u in upserts}
    touched_harnesses = (
        {d.harness for d in deletes}
        | {str(u.folded.catalog["harness"]) for u in upserts}
        | {u.old_harness for u in upserts if u.old_harness is not None}
    )
    touched_ext_and_sid = (
        {v for d in deletes for v in (d.external_id, d.sid_val)}
        | {v for u in upserts for v in (str(u.folded.catalog["external_id"]), str(u.folded.catalog["sid"]))}
        | {v for u in upserts for v in (u.old_ext, u.old_sid_val) if v is not None}
    )

    affected: set[str] = {u.folded.session_id for u in upserts if u.folded.links}
    for row in conn.execute(
        "SELECT DISTINCT session_id FROM session_links WHERE parent_session_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(touched_sids)),),
    ):
        affected.add(str(row[0]))
    for row in conn.execute(
        "SELECT DISTINCT l.session_id FROM session_links l JOIN sessions s ON s.id = l.session_id "
        "WHERE s.harness IN (SELECT value FROM json_each(?)) "
        "AND l.parent_external_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(touched_harnesses)), json.dumps(sorted(touched_ext_and_sid))),
    ):
        affected.add(str(row[0]))
    if upserts:
        up_h = sorted({str(u.folded.catalog["harness"]) for u in upserts})
        up_ext = {(str(u.folded.catalog["harness"]), str(u.folded.catalog["external_id"])) for u in upserts}
        up_sid = {(str(u.folded.catalog["harness"]), str(u.folded.catalog["sid"])) for u in upserts}
        for row in conn.execute(
            "SELECT l.session_id, l.parent_external_id, s.harness FROM session_links l "
            "JOIN sessions s ON s.id = l.session_id "
            "WHERE l.parent_session_id IS NULL AND s.harness IN (SELECT value FROM json_each(?))",
            (json.dumps(up_h),),
        ):
            child_sid, pext, h = str(row[0]), str(row[1]), str(row[2])
            if (h, pext) in up_ext or (h, pext) in up_sid:
                affected.add(child_sid)
                continue
            with contextlib.suppress(ValueError):
                if (h, canonical_sid(h, pext)) in up_sid:
                    affected.add(child_sid)

    affected -= deleted_sids
    if not affected:
        return
    link_rows = conn.execute(
        "SELECT l.rowid, l.session_id, l.kind, l.parent_external_id, s.harness "
        "FROM session_links l JOIN sessions s ON s.id = l.session_id "
        "WHERE l.session_id IN (SELECT value FROM json_each(?)) ORDER BY l.session_id, l.rowid",
        (json.dumps(sorted(affected)),),
    ).fetchall()
    cache: dict[tuple[str, str], str | None] = {}
    link_updates: list[tuple[str | None, int]] = []
    sess_updates: list[tuple[str | None, str | None, str]] = []
    for sid, group in itertools.groupby(link_rows, key=lambda r: str(r["session_id"])):
        resolved: list[tuple[str | None, str]] = []
        for lr in group:
            pid = _lookup_parent_id(conn, str(lr["harness"]), str(lr["parent_external_id"]), cache)
            pid = None if pid == sid else pid
            link_updates.append((pid, int(lr["rowid"])))
            resolved.append((pid, str(lr["kind"])))
        sub = next((ln for ln in resolved if ln[1] == "subagent"), None)
        parent_id, parent_kind = (sub[0], "subagent") if sub is not None else resolved[0]
        sess_updates.append((parent_id, parent_kind, sid))
    if link_updates:
        conn.executemany("UPDATE session_links SET parent_session_id = ? WHERE rowid = ?", link_updates)
    if sess_updates:
        conn.executemany("UPDATE sessions SET parent_id = ?, parent_kind = ? WHERE id = ?", sess_updates)


def _build_desired_tags(
    sess_info: Mapping[str, tuple[str, str]],
    folded_all: Mapping[tuple[str, str], AnnotationEvent],
    eff: Mapping[str, Mapping[str, AnnotationEvent]],
    derived: Mapping[str, Sequence[str]],
    legacy_derived: Mapping[str, Sequence[str]],
) -> dict[tuple[str, str], tuple[str, str, str]]:
    desired: dict[tuple[str, str], tuple[str, str, str]] = {}
    for sid, (cref, started_at) in sorted(sess_info.items()):
        for tag, ev in sorted(eff.get(cref, {}).items()):
            desired[(sid, tag)] = ("user", ev.at, ev.by)
        for tag in sorted(set(derived.get(sid, ())) | set(legacy_derived.get(sid, ()))):
            if (sid, tag) in desired:
                continue
            if (existing := folded_all.get((cref, tag))) is None or existing.state != "absent":
                desired[(sid, tag)] = ("derived", started_at, "siftd")
    return desired


def _read_existing_session_tags(conn: sqlite3.Connection) -> dict[tuple[str, str], tuple[str, str, str]]:
    return {
        (str(r[0]), str(r[1])): (str(r[2]), str(r[3]), str(r[4]))
        for r in conn.execute("SELECT session_id, tag, source, applied_at, applied_by FROM session_tags")
    }


def _compute_desired_tags(
    conn: sqlite3.Connection,
    *,
    annotations_dir: Path | None,
    legacy_tags_raw: Sequence[Sequence[str]],
    derived: Mapping[str, Sequence[str]],
    legacy_derived: Mapping[str, Sequence[str]],
) -> dict[tuple[str, str], tuple[str, str, str]]:
    legacy_events = [AnnotationEvent(target=t, tag=g, state="present", at=a, by=b) for t, g, a, b in legacy_tags_raw]
    events = legacy_events + (read_annotations(annotations_dir) if annotations_dir is not None else [])
    if not events and not derived and not legacy_derived:
        return {}
    folded_all = fold_annotations(events)
    eff = effective_tags_by_session(events)
    sess_info: dict[str, tuple[str, str]] = {}
    if eff:
        for r in conn.execute(
            "SELECT id, canonical_ref, started_at FROM sessions "
            "WHERE canonical_ref IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(eff)),),
        ):
            sess_info[str(r["id"])] = (str(r["canonical_ref"]), str(r["started_at"]))
    if derived_sids := sorted(derived.keys() | legacy_derived.keys()):
        for r in conn.execute(
            "SELECT id, canonical_ref, started_at FROM sessions WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(derived_sids),),
        ):
            sess_info[str(r["id"])] = (str(r["canonical_ref"]), str(r["started_at"]))
    if not sess_info:
        return {}
    return _build_desired_tags(sess_info, folded_all, eff, derived, legacy_derived)


def _reconcile_all_session_tags(
    conn: sqlite3.Connection,
    *,
    annotations_dir: Path | None,
    legacy_tags_raw: Sequence[Sequence[str]],
    derived: Mapping[str, Sequence[str]],
    legacy_derived: Mapping[str, Sequence[str]],
) -> None:
    desired = _compute_desired_tags(
        conn,
        annotations_dir=annotations_dir,
        legacy_tags_raw=legacy_tags_raw,
        derived=derived,
        legacy_derived=legacy_derived,
    )
    existing = _read_existing_session_tags(conn)
    if to_remove := sorted(existing.keys() - desired.keys()):
        conn.executemany("DELETE FROM session_tags WHERE session_id = ? AND tag = ?", to_remove)
    if to_put := [(sid, tag, *val) for (sid, tag), val in sorted(desired.items()) if existing.get((sid, tag)) != val]:
        conn.executemany(
            "INSERT OR REPLACE INTO session_tags (session_id, tag, source, applied_at, applied_by) "
            "VALUES (?, ?, ?, ?, ?)",
            to_put,
        )


def _apply_phase2_incremental(
    conn: sqlite3.Connection,
    *,
    plan: _IncPlan,
    inc_state: Mapping[str, Any],
    index_path: Path,
    annotations_dir: Path | None,
    vectors_dir: Path | None,
    embedder: Embedder | None,
    default_owner: str | None,
    build_atlas: bool,
    db_id: str,
    expected_stamp: str,
) -> RebuildResult | None:
    deletes, upserts, touched_ws, ws_affected_sids, ws_upserted_remotes = _collect_phase2_ops(conn, plan)
    deleted_sids = {d.sid for d in deletes}
    upserted_by_sid = {u.folded.session_id: u.folded for u in upserts}
    ws_remotes: dict[str, list[str]] = {str(k): [str(v[0]), str(v[1])] for k, v in inc_state["ws_remotes"].items()}
    if _ws_remote_provider_lost(
        conn, ws_remotes, touched_ws, deleted_sids, upserted_by_sid, ws_affected_sids, ws_upserted_remotes
    ):
        return None

    search_idx = SearchIndex(conn)
    derived: dict[str, list[str]] = {str(k): [str(t) for t in v] for k, v in inc_state["derived"].items()}
    for d in deletes:
        conn.execute("DELETE FROM sessions WHERE id = ?", (d.sid,))
        search_idx.delete(d.sid)
        derived.pop(d.sid, None)

    for u in upserts:
        f = u.folded
        if (ws := f.workspace) is not None:
            conn.execute(
                "INSERT OR IGNORE INTO workspaces (id, path, name, git_remote, first_seen_at, last_seen_at) "
                "VALUES (:id, :path, :name, :git_remote, :first_seen_at, :last_seen_at)",
                ws,
            )
        if u.existed:
            conn.execute("DELETE FROM sessions WHERE id = ?", (f.session_id,))
        _insert_folded_session(conn, f)
        if u.old_aliases:
            conn.executemany(
                "INSERT OR IGNORE INTO session_aliases (alias, session_id) VALUES (?, ?)",
                [(a, f.session_id) for a in u.old_aliases],
            )
        if u.old_owners:
            conn.executemany(
                "INSERT OR IGNORE INTO session_owners (session_id, owner) VALUES (?, ?)",
                [(f.session_id, ow) for ow in u.old_owners],
            )
        elif default_owner:
            conn.execute(
                "INSERT OR IGNORE INTO session_owners (session_id, owner) VALUES (?, ?)",
                (f.session_id, default_owner),
            )
        if f.derived_tags:
            derived[f.session_id] = sorted(f.derived_tags)
        else:
            derived.pop(f.session_id, None)
        search_idx.put(f.session_id, f.search_units, f.search_chunks)

    _refresh_touched_workspaces(conn, touched_ws, ws_remotes, deleted_sids, upserted_by_sid, ws_upserted_remotes)
    _resolve_affected_lineage(conn, deletes, upserts)

    _reconcile_all_session_tags(
        conn,
        annotations_dir=annotations_dir,
        legacy_tags_raw=inc_state["legacy_tags"],
        derived=derived,
        legacy_derived=inc_state["legacy_derived"],
    )

    annotations_applied = int(conn.execute("SELECT COUNT(*) FROM session_tags WHERE source = 'user'").fetchone()[0])
    inc_json = _canonical_json(
        {
            "derived": derived,
            "legacy_derived": inc_state["legacy_derived"],
            "legacy_tags": inc_state["legacy_tags"],
            "sources": plan.new_sources,
            "ws_remotes": ws_remotes,
        }
    )
    sessions_changed = bool(deletes or upserts)
    prior_atlas = (
        load_prior_atlas(conn)
        if (build_atlas and sessions_changed and vectors_dir is not None and embedder is not None)
        else (None, None, None)
    )
    sessions_indexed, from_vault, from_legacy, embedded_chunks, atlas_status = _finalize_meta_and_vectors(
        conn,
        search_idx,
        db_id=db_id,
        build_stamp=expected_stamp,
        vectors_dir=vectors_dir,
        embedder=embedder,
        build_atlas=build_atlas,
        prior_atlas=prior_atlas,
        update_atlas=sessions_changed,
        extra_meta=(("inc_state", inc_json),),
    )
    conn.commit()
    return RebuildResult(
        index_path,
        sessions_indexed,
        from_vault,
        from_legacy,
        annotations_applied,
        embedded_chunks,
        atlas_status,
    )


def _commit_phase2_under_lock(
    *,
    index_path: Path,
    plan: _IncPlan,
    inc_state: Mapping[str, Any],
    meta0: Mapping[str, str],
    annotations_dir: Path | None,
    vectors_dir: Path | None,
    embedder: Embedder | None,
    default_owner: str | None,
    build_atlas: bool,
    db_id: str,
    expected_stamp: str,
) -> RebuildResult | None:
    with idx_schema.index_write_lock(index_path):
        try:
            idx_schema.recover_hot_journal(index_path)
        except (sqlite3.DatabaseError, OSError):
            return None
        if not index_path.is_file():
            return None
        try:
            conn = idx_schema.open_index_rw(index_path, ensure_schema=False)
        except (sqlite3.DatabaseError, OSError):
            return None
        try:
            ver_now = idx_schema.read_schema_version(conn)
            if ver_now != idx_schema.INDEX_SCHEMA_VERSION:
                return None
            meta_now = {str(r["key"]): str(r["value"]) for r in conn.execute("SELECT key, value FROM index_meta")}
            if (
                meta_now.get("fold_version") != str(FOLD_VERSION)
                or meta_now.get("build_stamp") != expected_stamp
                or meta_now.get("inc_state") != meta0.get("inc_state")
            ):
                return None
            result = _apply_phase2_incremental(
                conn,
                plan=plan,
                inc_state=inc_state,
                index_path=index_path,
                annotations_dir=annotations_dir,
                vectors_dir=vectors_dir,
                embedder=embedder,
                default_owner=default_owner,
                build_atlas=build_atlas,
                db_id=db_id,
                expected_stamp=expected_stamp,
            )
            if result is None:
                conn.rollback()
            return result
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()


def update_index(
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
    """Incrementally update ``index_path`` in place, falling back to full rebuild on global invalidation."""

    def _fallback() -> RebuildResult:
        return rebuild_index(
            index_path=index_path,
            vault_dir=vault_dir,
            annotations_dir=annotations_dir,
            legacy_db=legacy_db,
            vectors_dir=vectors_dir,
            embedder=embedder,
            default_owner=default_owner,
            build_atlas=build_atlas,
            incremental=False,
        )

    pricing_entries = load_pricing_reference()
    expected_stamp = _build_stamp(
        pricing_entries=pricing_entries,
        default_owner=default_owner,
        legacy_watermark=legacy_reader.read_legacy_watermark(legacy_db),
        vault_dir=vault_dir,
        vectors_dir=vectors_dir,
        embedder=embedder,
        build_atlas=build_atlas,
    )

    # Phase 0 (no lock): check schema, fold version, build stamp, and inc_state.
    # On hot rollback journal, recover under index_write_lock and re-read before releasing so we
    # continue incrementally when the recovered index is valid instead of falling back to full rebuild.
    status0, loaded = _read_index_meta_ro(index_path)
    if status0 == "hot_journal":
        with idx_schema.index_write_lock(index_path):
            try:
                idx_schema.recover_hot_journal(index_path)
            except (sqlite3.DatabaseError, OSError):
                status0, loaded = "unavailable", None
            else:
                status0, loaded = _read_index_meta_ro(index_path)
    if status0 != "ok" or loaded is None:
        return _fallback()
    ver0, meta0 = loaded
    inc_state = _parse_inc_state(meta0.get("inc_state"))
    if (
        ver0 != idx_schema.INDEX_SCHEMA_VERSION
        or meta0.get("fold_version") != str(FOLD_VERSION)
        or meta0.get("build_stamp") != expected_stamp
        or inc_state is None
    ):
        return _fallback()

    # Phase 1 (no lock, 0 SQL): scan vault fingerprints, check fast no-op, decode changed sources, pre-embed.
    scanned = _scan_vault_sources(vault_dir)
    if scanned is None:
        return _fallback()
    vault, current_addrs, current_fps = scanned
    db_id = hashlib.sha256(str(index_path.resolve()).encode("utf-8")).hexdigest()
    prev_sources: dict[str, Any] = inc_state["sources"]
    prev_fps = {k: (v if isinstance(v, str) else str(v[0])) for k, v in prev_sources.items()}
    if current_fps == prev_fps and meta0.get("db_id") == db_id:
        noop = _fast_noop_result(
            index_path,
            meta0,
            inc_state,
            annotations_dir=annotations_dir,
            vectors_dir=vectors_dir,
            embedder=embedder,
            build_atlas=build_atlas,
        )
        if noop is not None:
            return noop

    pricing = PricingTable(pricing_entries)
    del pricing_entries
    plan = _plan_incremental_vault(
        vault,
        current_addrs,
        current_fps,
        prev_sources,
        pricing,
        has_legacy=legacy_db is not None and legacy_db.is_file(),
    )
    if plan is None:
        return _fallback()
    _pre_embed_chunks(index_path, vectors_dir, embedder, plan)

    # Phase 2 (under index_write_lock): re-verify, apply in-place RW transaction, or fall back outside lock.
    result = _commit_phase2_under_lock(
        index_path=index_path,
        plan=plan,
        inc_state=inc_state,
        meta0=meta0,
        annotations_dir=annotations_dir,
        vectors_dir=vectors_dir,
        embedder=embedder,
        default_owner=default_owner,
        build_atlas=build_atlas,
        db_id=db_id,
        expected_stamp=expected_stamp,
    )
    return result if result is not None else _fallback()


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
