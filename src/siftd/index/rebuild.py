"""Full staged index rebuild driver and shared staging/finalization SQL helpers."""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import os
import sqlite3
import threading
from collections.abc import Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from ftsvec import Chunk, Embedder, Unit, VectorStore
from ftsvec import Index as SearchIndex
from ftsvec.keys import chunk_key
from harnesslog import Harness
from harnesslog.decoders import HARNESSES
from rawcask import Address, Generation, Vault, VaultError

from siftd.annotations import AnnotationEvent, read_annotations
from siftd.capture import vault as cap_vault
from siftd.ids import canonical_sid, session_id, session_ref
from siftd.index import schema as idx_schema
from siftd.index._atlas import PriorAtlas, build_atlas_cache, load_prior_atlas
from siftd.index._db import IndexBusyError, is_sqlite_busy
from siftd.index._rules import safe_utc_z
from siftd.index.changes import (
    SessionRank,
    Unsaid,
    count_unsaid,
    effective_owners,
    encode_inc_state,
    encode_source_entry,
    expand_erasures,
    filter_aliases,
    rank_for_folded,
    should_replace_existing,
    source_key,
)
from siftd.index.fingerprints import (
    collect_side_sources,
    compute_build_stamp,
    compute_source_fingerprint,
    decode_vault_source,
    vault_device_name,
)
from siftd.index.folds import FoldedSession, fold_conversation
from siftd.index.lineage import LinkRow, SessionIdentity, build_identity_lookup, resolve_session_links
from siftd.index.stamp import FOLD_VERSION
from siftd.index.tags import (
    SessionTagTarget,
    compute_desired_tags,
    count_user_tags,
    events_to_legacy_tags,
    fold_tag_events,
    person_tagged,
)
from siftd.index.workspaces import SessionWorkspaceFact, aggregate_workspace, project_names
from siftd.legacy import reader as legacy_reader
from siftd.pricing import PricingTable, load_pricing_reference

if TYPE_CHECKING:
    from siftd.legacy.reader import LegacySession, LegacyVectors

_COMMIT_EVERY = 256
# Texts and vectors taken over from an old embeddings.db at a time: about 20 MB in memory.
TAKE_OVER_BATCH = 4096
# Old vectors embedded afresh, spread over the file, before any is taken; and the cosine each must reach. On the real
# archive a stored vector and today's agree to 0.9999996, the same weights pooled another way to at most 0.96.
_SAMPLE = 64
_SAME_VECTOR = 0.99
# How far a whole vector's length may be from 1. Stored ones are off by 1e-7; a damaged one seldom comes this near.
_UNIT_TOLERANCE = 1e-3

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


@dataclass(frozen=True)
class RebuildResult:
    """Summary returned by :func:`rebuild_index` and :func:`siftd.index.update.update_index`.

    ``chunks_with_vectors`` counts the index's chunks that have a vector, whoever made it and when. The ``vectors_*``
    fields count texts whose vector this run took from the old release, or had the embedder make.
    """

    index_path: Path
    sessions_indexed: int
    from_vault: int
    from_legacy: int
    annotations_applied: int
    chunks_with_vectors: int = 0
    atlas_status: str = "no_index"
    #: Conversations with nothing in them, which are not indexed, by why (`_rules.nothing_said`).
    not_indexed: Mapping[str, int] = field(default_factory=dict)
    vectors_taken_over: int = 0  # from the old release's embeddings.db
    vectors_embedded: int = 0
    old_vectors_note: str | None = None  # why embeddings.db gave none, or not all it holds


def insert_many(
    conn: sqlite3.Connection, table: str, rows: Sequence[Mapping[str, Any]], *, or_replace: bool = False
) -> None:
    """Insert a non-empty sequence of uniform dict rows into ``table``."""
    if rows:
        cols = tuple(rows[0])
        conn.executemany(
            (
                f"{'INSERT OR REPLACE' if or_replace else 'INSERT'} INTO {table} ({', '.join(cols)}) VALUES "
                f"({', '.join(f':{c}' for c in cols)})"
            ),
            rows,
        )


def insert_folded_session(conn: sqlite3.Connection, folded: FoldedSession) -> None:
    """Insert one folded session's catalog row and all child tables."""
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
        insert_many(conn, table, rows, or_replace=rep)


def unlink_sqlite_files(path: Path) -> None:
    """Remove a SQLite database file and any ``-wal``/``-shm``/``-journal`` sidecars."""
    for sidecar in (path, *(Path(f"{path}{ext}") for ext in ("-wal", "-shm", "-journal"))):
        with contextlib.suppress(FileNotFoundError):
            sidecar.unlink()


def name_projects(conn: sqlite3.Connection) -> None:
    """Write what each workspace's project is called. The workspaces are evidence for each other, so all are named anew
    whenever one of them comes, goes or changes its remote."""
    rows = conn.execute("SELECT path, git_remote, name FROM workspaces").fetchall()
    names = project_names({str(r[0]): r[1] for r in rows})
    conn.executemany(
        "UPDATE workspaces SET name = ? WHERE path = ?", [(names[str(r[0])], r[0]) for r in rows if names[r[0]] != r[2]]
    )


def load_session_tag_targets(
    conn: sqlite3.Connection,
    *,
    refs: Iterable[str],
    sids: Iterable[str],
) -> dict[str, SessionTagTarget]:
    """Load ``(canonical_ref, started_at)`` only for sessions referenced by ``refs`` or ``sids``."""
    targets: dict[str, SessionTagTarget] = {}
    if sorted_refs := sorted(set(refs)):
        for r in conn.execute(
            "SELECT id, canonical_ref, started_at FROM sessions "
            "WHERE canonical_ref IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted_refs),),
        ):
            targets[str(r["id"])] = SessionTagTarget(str(r["canonical_ref"]), str(r["started_at"]))
    if sorted_sids := sorted(set(sids)):
        for r in conn.execute(
            "SELECT id, canonical_ref, started_at FROM sessions WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted_sids),),
        ):
            targets[str(r["id"])] = SessionTagTarget(str(r["canonical_ref"]), str(r["started_at"]))
    return targets


class _StagingIndex:
    """Staging DB writer owning attached scratch tables, dedup ranks, and derived tags."""

    def __init__(self, conn: sqlite3.Connection, scratch_path: Path) -> None:
        self.conn = conn
        self.scratch_path = scratch_path
        self.rank_by_ref: dict[str, SessionRank] = {}
        self.derived_by_sid: dict[str, set[str]] = {}
        self.nothing_in: dict[str, str] = {}
        self._pending_writes = 0
        self._scratch_attached = False
        unlink_sqlite_files(scratch_path)
        self.conn.commit()
        self.conn.execute("ATTACH DATABASE ? AS stage_scratch", (str(scratch_path),))
        self._scratch_attached = True
        self.conn.execute("PRAGMA stage_scratch.journal_mode = OFF")
        self.conn.execute("PRAGMA stage_scratch.synchronous = OFF")
        for stmt in _STAGE_TABLES_DDL:
            self.conn.execute(stmt)
        self.conn.commit()

    def delete(self, session_id_val: str) -> None:
        # Relies on ON DELETE CASCADE across every child table of sessions (see schema._DDL).
        self.conn.execute("DELETE FROM sessions WHERE id = ?", (session_id_val,))
        self.conn.execute("DELETE FROM stage_scratch._stage_ws WHERE session_id = ?", (session_id_val,))
        self.conn.execute("DELETE FROM stage_scratch._stage_search WHERE session_id = ?", (session_id_val,))
        self.derived_by_sid.pop(session_id_val, None)

    def drop(self, canonical_ref: str) -> None:
        self.delete(self.rank_by_ref.pop(canonical_ref).session_id)
        self.nothing_in.pop(canonical_ref, None)

    def upsert(self, folded: FoldedSession, *, source_kind: str) -> bool:
        cand = rank_for_folded(folded, source_kind)
        prev = self.rank_by_ref.get(folded.canonical_ref)
        if not should_replace_existing(cand, prev):
            return False
        if prev is not None:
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

        insert_folded_session(self.conn, folded)

        units_json = json.dumps([[u.anchor, u.text] for u in folded.search_units], separators=(",", ":"))
        chunks_json = json.dumps(
            [[ch.text, list(ch.anchors), ch.kind] for ch in folded.search_chunks], separators=(",", ":")
        )
        self.conn.execute(
            "INSERT OR REPLACE INTO stage_scratch._stage_search (session_id, units_json, chunks_json) VALUES (?, ?, ?)",
            (folded.session_id, units_json, chunks_json),
        )
        self.rank_by_ref[folded.canonical_ref] = cand
        if folded.nothing_in:
            self.nothing_in[folded.canonical_ref] = folded.nothing_in
        else:
            self.nothing_in.pop(folded.canonical_ref, None)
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
        unlink_sqlite_files(self.scratch_path)


def _stream_vault_sessions(
    stage: _StagingIndex, vault_dir: Path, pricing: PricingTable
) -> tuple[set[str], dict[str, Any], bool]:
    if not (vault_dir / "vault.json").is_file():
        return set(), {}, True
    vault = Vault(vault_dir, vault_device_name())
    side_by_parent = collect_side_sources(vault)
    sources_map: dict[str, Any] = {}
    inc_state_valid = True

    def _record_erased_source(addr: Address, erefs: Sequence[str], gen: Generation | None) -> None:
        nonlocal inc_state_valid
        side_addrs = side_by_parent.get((addr.device, addr.source), ())
        fp: str | None = None
        if gen is None:
            try:
                gen = vault.generation(addr)
            except VaultError:
                inc_state_valid = False
        if gen is not None:
            fp = compute_source_fingerprint(vault, addr, gen, side_addrs)
            if fp is None:
                inc_state_valid = False
        sources_map[source_key(addr.device, addr.source)] = encode_source_entry(
            addr.source, fp or "", erefs, erased=True
        )

    def _ingest_source(harness: Harness, addr: Address) -> None:
        nonlocal inc_state_valid
        dec = decode_vault_source(vault, harness, addr, pricing)
        if dec.status == "skip":
            return
        if dec.status == "erased":
            _record_erased_source(addr, dec.erased_refs, dec.generation)
            return
        assert dec.generation is not None
        fp = compute_source_fingerprint(vault, addr, dec.generation, side_by_parent.get((addr.device, addr.source), ()))
        if fp is None:
            inc_state_valid = False
        conv_refs: list[str] = []
        for folded in dec.sessions:
            conv_refs.append(folded.canonical_ref)
            stage.upsert(folded, source_kind="vault")
            # Free before folding the next conversation to halve per-session peak memory.
            del folded
        sources_map[source_key(addr.device, addr.source)] = encode_source_entry(
            addr.source, fp or "", conv_refs, erased=False
        )

    for harness in HARNESSES:
        addrs = sorted(
            cap_vault.list_primary_sources(vault, harness),
            key=lambda a: (a.device, a.source, a.generation or 0),
        )
        for addr in addrs:
            _ingest_source(harness, addr)
            stage.maybe_commit()
        del addrs

    expansion = expand_erasures(sources_map)
    if expansion.erased_refs or expansion.erased_sources:
        doomed = [
            cref
            for cref, rank in stage.rank_by_ref.items()
            if cref in expansion.erased_refs or rank.source_ref in expansion.erased_sources
        ]
        for cref in doomed:
            stage.drop(cref)
    stage.commit()
    return set(expansion.erased_refs), sources_map, inc_state_valid


def _stream_legacy_sessions(
    stage: _StagingIndex, legacy_db: Path, pricing: PricingTable, erased_refs: set[str]
) -> tuple[dict[str, str], dict[str, set[str]], list[AnnotationEvent], dict[str, set[str]]]:
    aliases: dict[str, str] = {}
    owners: dict[str, set[str]] = {}
    user_tags: list[AnnotationEvent] = []
    derived_tags: dict[str, set[str]] = {}
    if not legacy_db.is_file():
        return aliases, owners, user_tags, derived_tags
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

    for ls in legacy_reader.read_legacy_db(legacy_db):
        _ingest_one(ls)
        stage.maybe_commit()
    stage.commit()
    return aliases, owners, user_tags, derived_tags


def _leave_out_unsaid(
    stage: _StagingIndex, *, tagged: AbstractSet[str], legacy_sids: AbstractSet[str]
) -> dict[str, Unsaid]:
    """Take the conversations with nothing in them out of the index, but for those a person tagged.

    Only once every source has been read: the vault speaks for a session it holds, also when it says nothing, so that
    what was erased from it does not come back out of an older copy in ``siftd.db``.
    """
    unsaid: dict[str, Unsaid] = {}
    for cref, why in sorted(stage.nothing_in.items()):
        unsaid[cref] = Unsaid(why, stage.rank_by_ref[cref].session_id in legacy_sids, cref in tagged)
        if cref not in tagged:
            stage.drop(cref)
    stage.commit()
    return unsaid


def _finalize_workspaces(conn: sqlite3.Connection) -> dict[str, list[str]]:
    conn.execute(
        "DELETE FROM workspaces WHERE NOT EXISTS (SELECT 1 FROM sessions WHERE sessions.workspace_id = workspaces.id)"
    )
    ws_remotes: dict[str, list[str]] = {}
    updates: list[tuple[str, str, str | None, str]] = []
    cur = conn.execute(
        "SELECT workspace_id, session_id, git_remote, first_seen_at, last_seen_at "
        "FROM stage_scratch._stage_ws ORDER BY workspace_id, session_id"
    )
    try:
        for wid, group in itertools.groupby(cur, key=lambda r: str(r[0])):
            span = aggregate_workspace(
                SessionWorkspaceFact(
                    session_id=str(r[1]),
                    git_remote=str(r[2]) if r[2] is not None else None,
                    started_at=str(r[3]),
                    ended_at=str(r[4]),
                )
                for r in group
            )
            if span is None:
                continue
            remote: str | None = None
            if span.remote_provider is not None:
                remote = span.remote_provider.git_remote
                ws_remotes[wid] = [span.remote_provider.session_id, remote]
            updates.append((span.first_seen_at, span.last_seen_at, remote, wid))
    finally:
        cur.close()
    if updates:
        conn.executemany(
            "UPDATE workspaces SET first_seen_at = ?, last_seen_at = ?, git_remote = ? WHERE id = ?",
            updates,
        )
    name_projects(conn)
    return ws_remotes


def _resolve_lineage(conn: sqlite3.Connection) -> None:
    raw_links = conn.execute(
        "SELECT l.rowid, l.session_id, l.kind, l.parent_external_id, s.harness "
        "FROM session_links l JOIN sessions s ON s.id = l.session_id ORDER BY l.session_id, l.rowid"
    ).fetchall()
    if not raw_links:
        return
    identities = (
        SessionIdentity(
            session_id=str(row["id"]),
            harness=str(row["harness"]),
            external_id=str(row["external_id"]),
            sid=str(row["sid"]),
        )
        for row in conn.execute("SELECT id, harness, external_id, sid FROM sessions ORDER BY id")
    )
    lookup = build_identity_lookup(identities)
    links = [
        LinkRow(
            rowid=int(r["rowid"]),
            session_id=str(r["session_id"]),
            harness=str(r["harness"]),
            kind=str(r["kind"]),
            parent_external_id=str(r["parent_external_id"]),
        )
        for r in raw_links
    ]
    res = resolve_session_links(links, lookup, include_null_link_updates=False)
    if res.link_updates:
        conn.executemany("UPDATE session_links SET parent_session_id = ? WHERE rowid = ?", res.link_updates)
    if res.session_updates:
        conn.executemany(
            "UPDATE sessions SET parent_id = ?, parent_kind = ? WHERE id = ?",
            [(u.parent_id, u.parent_kind, u.session_id) for u in res.session_updates],
        )


def _insert_aliases_and_owners(
    stage: _StagingIndex,
    leg_aliases: dict[str, str],
    leg_owners: dict[str, set[str]],
    default_owner: str | None,
) -> None:
    if leg_aliases or leg_owners:
        valid_ids = {r.session_id for r in stage.rank_by_ref.values()}
        if alias_rows := filter_aliases(leg_aliases.items(), valid_ids):
            stage.conn.executemany(
                "INSERT OR IGNORE INTO session_aliases (alias, session_id) VALUES (?, ?)", alias_rows
            )
        if owner_rows := [
            (sid, ow)
            for sid in sorted(leg_owners)
            if sid in valid_ids
            for ow in effective_owners(leg_owners[sid], default_owner)
        ]:
            stage.conn.executemany("INSERT OR IGNORE INTO session_owners (session_id, owner) VALUES (?, ?)", owner_rows)
    for fallback_owner in effective_owners((), default_owner):
        stage.conn.execute(
            "INSERT OR IGNORE INTO session_owners (session_id, owner) "
            "SELECT s.id, ? FROM sessions s "
            "WHERE NOT EXISTS (SELECT 1 FROM session_owners o WHERE o.session_id = s.id) "
            "ORDER BY s.id",
            (fallback_owner,),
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
) -> dict[str, PriorAtlas]:
    if not (build_atlas and vectors_dir is not None and embedder is not None and index_path.is_file()):
        return {}
    with contextlib.suppress(sqlite3.DatabaseError, OSError):
        ro = idx_schema.open_index_ro(index_path)
        try:
            return load_prior_atlas(ro)
        finally:
            ro.close()
    return {}


def _texts_without_vectors(conn: sqlite3.Connection, store: VectorStore) -> set[bytes]:
    """The keys of the index's chunk texts that ``store`` has no vector for."""
    wanted: set[bytes] = set()
    cur = conn.execute("SELECT text FROM searchidx_chunks")
    while rows := cur.fetchmany(TAKE_OVER_BATCH):
        wanted.update(map(chunk_key, store.missing(str(r[0]) for r in rows)))
    return wanted


def _wanted_vectors(
    old: LegacyVectors, wanted: set[bytes], rowids: range, *, batch: int
) -> Iterator[tuple[list[str], np.ndarray, int]]:
    """The wanted texts in ``rowids`` with their old vectors, ``batch`` rows at a time, and how many rows of the batch
    were left out as damaged: a vector of the wrong size, not finite, or not of unit length."""
    rows = ((text, raw) for text, raw in old.rows(rowids) if chunk_key(text) in wanted)
    for part in itertools.batched(rows, batch):
        sized = [(text, raw) for text, raw in part if isinstance(raw, bytes) and len(raw) == 4 * old.dimension]
        vectors = np.frombuffer(b"".join(raw for _, raw in sized), dtype="<f4").reshape(len(sized), old.dimension)
        with np.errstate(over="ignore", invalid="ignore"):
            whole = np.abs(np.linalg.norm(vectors, axis=1) - 1) <= _UNIT_TOLERANCE  # False for NaN and infinity
        texts = [text for (text, _), ok in zip(sized, whole, strict=True) if ok]
        yield texts, vectors[whole], len(part) - len(texts)


def _check_old_vectors(old: LegacyVectors, wanted: set[bytes], embedder: Embedder) -> tuple[bool, int]:
    """Whether ``old`` has a wanted vector at all, and the damaged ones met looking for it.

    Raises LegacyVectorsError unless its vectors are ``embedder``'s. The file says which model made them; that is
    checked against a sample of wanted texts from all over it, embedded afresh, since other weights or another pooling
    under the same name give vectors of the same length that mean something else.
    """
    if old.identity != embedder.identity:
        raise legacy_reader.LegacyVectorsError(
            f"its vectors are from {old.identity}, and siftd embeds with {embedder.identity}"
        )
    texts: list[str] = []
    vectors: list[np.ndarray] = []
    damaged, rowids = 0, old.rowids()
    cuts = [len(rowids) * i // _SAMPLE for i in range(_SAMPLE + 1)]
    for start, stop in itertools.pairwise(cuts):
        for found, vector, left_out in _wanted_vectors(old, wanted, rowids[start:stop], batch=1):
            damaged += left_out
            if found:
                texts += found
                vectors.append(vector[0])
                break
    if not texts:
        return False, damaged
    fresh = np.asarray(embedder.embed(texts, "document"), dtype=np.float32)
    if fresh.shape[1] != old.dimension:
        raise legacy_reader.LegacyVectorsError(
            f"its vectors have {old.dimension} dimensions, and {embedder.identity} gives {fresh.shape[1]}"
        )
    cosines = (fresh * np.stack(vectors)).sum(axis=1) / np.linalg.norm(fresh, axis=1)
    if other := int((~(cosines >= _SAME_VECTOR)).sum()):
        raise legacy_reader.LegacyVectorsError(
            f"{other} of the {len(texts)} vectors checked are not what {embedder.identity} gives for the same text"
        )
    return True, damaged


def take_over_vectors(conn: sqlite3.Connection, store: VectorStore, old_path: Path) -> tuple[int, str | None]:
    """Copy into ``store`` the vectors the old release's ``embeddings.db`` holds for texts this index needs and the
    store lacks. Returns how many, and what the person should know when the file gave none or not all it holds.

    Only those texts: the old file also holds conversations since erased and tool summaries no index chunks. Whatever
    is not taken is left for ``embed_missing``. Each batch is durable once added, so an interrupted run resumes.
    """
    new_store = not store.dir.exists()
    wanted = _texts_without_vectors(conn, store)
    if not wanted or not (new_store or old_path.is_file()):  # a file deleted after the upgrade is not news
        return 0, None
    taken = damaged = 0
    try:
        with legacy_reader.open_legacy_vectors(old_path) as old:
            found, damaged = _check_old_vectors(old, wanted, store.embedder)
            if found:
                damaged = 0
                for texts, vectors, left_out in _wanted_vectors(old, wanted, old.rowids(), batch=TAKE_OVER_BATCH):
                    damaged += left_out
                    taken += store.add(texts, vectors) if texts else 0
    except legacy_reader.LegacyVectorsError as exc:
        return taken, f"{f'only {taken}' if taken else 'no'} vectors were taken from {old_path}: {exc}"
    if damaged:
        return taken, f"{damaged} damaged vectors in {old_path} were left out"
    return taken, None


def finalize_meta_and_vectors(
    conn: sqlite3.Connection,
    search_idx: SearchIndex,
    *,
    db_id: str,
    build_stamp: str,
    vectors_dir: Path | None,
    embedder: Embedder | None,
    build_atlas: bool,
    prior_atlas: Mapping[str, PriorAtlas],
    update_atlas: bool = True,
    extra_meta: Sequence[tuple[str, str]] = (),
) -> tuple[int, int, int, int, int, str]:
    """Compute index summary counters, embed missing chunks, update atlas cache, and write ``index_meta``.

    Returns ``(sessions, from vault, from legacy, chunks with a vector, texts embedded now, atlas status)``.
    """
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
    chunks_with_vectors, embedded_now, atlas_status = 0, 0, "no_index"
    if vectors_dir is not None and embedder is not None:
        store = VectorStore(vectors_dir, embedder)
        embedded_now = search_idx.embed_missing(store).embedded
        chunks_with_vectors = sum(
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
                    prior=prior_atlas,
                )
            else:
                atlas_status = str(atlas_row[0])
    conn.executemany("INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)", meta_rows)
    return sessions_indexed, from_vault, from_legacy, chunks_with_vectors, embedded_now, atlas_status


def replay_annotations(
    conn: sqlite3.Connection,
    *,
    annotations_dir: Path | None,
    legacy_user_tags: Sequence[AnnotationEvent],
    derived_by_sid: Mapping[str, set[str]],
    legacy_derived: Mapping[str, set[str]],
) -> int:
    """Replay durable user annotations and derived tags into ``session_tags`` using the pure tag rules."""
    conn.execute("DELETE FROM session_tags")
    events = list(legacy_user_tags) + (read_annotations(annotations_dir) if annotations_dir is not None else [])
    if not events and not derived_by_sid and not legacy_derived:
        return 0
    folded_all, eff = fold_tag_events(events)
    sess_targets = load_session_tag_targets(conn, refs=eff.keys(), sids=derived_by_sid.keys() | legacy_derived.keys())
    if not sess_targets:
        return 0
    desired = compute_desired_tags(
        sess_targets,
        derived=derived_by_sid,
        legacy_derived=legacy_derived,
        folded_all=folded_all,
        effective=eff,
    )
    if desired:
        conn.executemany(
            "INSERT INTO session_tags (session_id, tag, source, applied_at, applied_by) VALUES (?, ?, ?, ?, ?)",
            [(sid, tag, row.source, row.applied_at, row.applied_by) for (sid, tag), row in sorted(desired.items())],
        )
    return count_user_tags(desired)


def _write_inc_state(
    conn: sqlite3.Connection,
    *,
    sources_map: Mapping[str, Any],
    ws_remotes: Mapping[str, list[str]],
    derived_by_sid: Mapping[str, set[str]],
    legacy_derived: Mapping[str, set[str]],
    legacy_user_tags: Sequence[AnnotationEvent],
    unsaid: Mapping[str, Unsaid],
) -> None:
    inc_json = encode_inc_state(
        sources=sources_map,
        ws_remotes=ws_remotes,
        derived=derived_by_sid,
        legacy_derived=legacy_derived,
        legacy_tags=events_to_legacy_tags(legacy_user_tags),
        unsaid=unsaid,
    )
    conn.execute("INSERT OR REPLACE INTO index_meta (key, value) VALUES ('inc_state', ?)", (inc_json,))
    del inc_json


def rebuild_index(
    *,
    index_path: Path,
    vault_dir: Path | None = None,
    annotations_dir: Path | None = None,
    legacy_db: Path | None = None,
    legacy_vectors: Path | None = None,
    vectors_dir: Path | None = None,
    embedder: Embedder | None = None,
    default_owner: str | None = None,
    build_atlas: bool = True,
) -> RebuildResult:
    """Rebuild the disposable SQLite index from durable inputs and swap it atomically.

    ``legacy_vectors`` is the old release's ``embeddings.db``: what it holds for this index is taken over, not
    embedded again (:func:`take_over_vectors`).
    """
    pricing_entries = load_pricing_reference()
    pricing = PricingTable(pricing_entries)
    wm_before = legacy_reader.read_legacy_watermark(legacy_db)
    stamp = compute_build_stamp(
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
    staged_conn = idx_schema.open_staging_index(staged_path)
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

        unsaid = _leave_out_unsaid(
            stage,
            tagged=person_tagged([*leg_user_tags, *(read_annotations(annotations_dir) if annotations_dir else ())]),
            legacy_sids=frozenset(leg_aliases.values()),
        )

        # Phase 2: finalize relational tables and drop per-session streaming bookkeeping.
        ws_remotes = _finalize_workspaces(staged_conn)
        if not inc_state_valid:
            ws_remotes.clear()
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

        # Phase 4: take over the old release's vectors, embed the rest, compute atlas cache, and write index_meta.
        taken_over, old_vectors_note = 0, None
        old_release = any(p is not None and p.is_file() for p in (legacy_db, legacy_vectors))
        if old_release and legacy_vectors is not None and vectors_dir is not None and embedder is not None:
            taken_over, old_vectors_note = take_over_vectors(
                staged_conn, VectorStore(vectors_dir, embedder), legacy_vectors
            )
        sessions_indexed, from_vault, from_legacy, chunks_with_vectors, embedded_now, atlas_status = (
            finalize_meta_and_vectors(
                staged_conn,
                search_idx,
                db_id=db_id,
                build_stamp=stamp,
                vectors_dir=vectors_dir,
                embedder=embedder,
                build_atlas=build_atlas,
                prior_atlas=prior_atlas,
            )
        )
        if inc_state_valid:
            _write_inc_state(
                staged_conn,
                sources_map=sources_map,
                ws_remotes=ws_remotes,
                derived_by_sid=stage.derived_by_sid,
                legacy_derived=leg_derived,
                legacy_user_tags=leg_user_tags,
                unsaid=unsaid,
            )
        sources_map.clear()
        ws_remotes.clear()

        # Phase 5: replay live annotations under index_write_lock and atomically swap.
        def _on_before_swap(conn: sqlite3.Connection) -> None:
            nonlocal annotations_applied
            annotations_applied = replay_annotations(
                conn,
                annotations_dir=annotations_dir,
                legacy_user_tags=leg_user_tags,
                derived_by_sid=stage.derived_by_sid,
                legacy_derived=leg_derived,
            )

        try:
            idx_schema.finalize_and_swap_index(staged_conn, staged_path, index_path, on_before_swap=_on_before_swap)
        except sqlite3.OperationalError as exc:
            if is_sqlite_busy(exc):
                raise IndexBusyError("index database is busy") from exc
            raise
    except BaseException:
        with contextlib.suppress(Exception):
            staged_conn.close()
        unlink_sqlite_files(staged_path)
        raise
    finally:
        unlink_sqlite_files(scratch_path)
    return RebuildResult(
        index_path,
        sessions_indexed,
        from_vault,
        from_legacy,
        annotations_applied,
        chunks_with_vectors,
        atlas_status,
        not_indexed=count_unsaid(unsaid),
        vectors_taken_over=taken_over,
        vectors_embedded=embedded_now,
        old_vectors_note=old_vectors_note,
    )
