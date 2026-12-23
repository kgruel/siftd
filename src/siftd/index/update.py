"""Incremental locked in-place index updater (phases 0-2) over shared pure rules."""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from ftsvec import Embedder, VectorStore
from ftsvec import Index as SearchIndex
from ftsvec.keys import chunk_key
from harnesslog import Harness
from rawcask import Address, Generation, Vault

from siftd.annotations import read_annotations
from siftd.ids import session_ref
from siftd.index import rebuild as idx_rebuild
from siftd.index import schema as idx_schema
from siftd.index._atlas import load_prior_atlas
from siftd.index._db import IndexBusyError, is_sqlite_busy
from siftd.index.changes import (
    SessionRank,
    Unsaid,
    count_unsaid,
    decode_source_entry,
    decode_unsaid,
    diff_source_fingerprints,
    effective_owners,
    encode_inc_state,
    encode_source_entry,
    expand_erasures,
    filter_aliases,
    parse_inc_state,
    plan_peer_keys,
    rank_from_catalog,
    select_vault_winners,
    should_replace_existing,
    source_fingerprints_from_state,
    source_key,
    split_source_key,
)
from siftd.index.fingerprints import compute_build_stamp, decode_vault_source, scan_vault_fingerprints
from siftd.index.folds import FoldedSession
from siftd.index.lineage import (
    LinkRow,
    SessionIdentity,
    build_identity_lookup,
    candidate_parent_sids,
    match_unresolved_children,
    resolve_session_links,
)
from siftd.index.rebuild import (
    RebuildResult,
    finalize_meta_and_vectors,
    insert_folded_session,
    load_session_tag_targets,
    name_projects,
)
from siftd.index.stamp import FOLD_VERSION
from siftd.index.tags import (
    TagRow,
    compute_desired_tags,
    count_user_tags,
    diff_session_tags,
    fold_tag_events,
    legacy_tags_to_events,
    person_tagged,
)
from siftd.index.workspaces import (
    RemoteProvider,
    SessionWorkspaceFact,
    aggregate_workspace,
    is_remote_provider_lost,
    refresh_workspace_remote,
)
from siftd.legacy import reader as legacy_reader
from siftd.pricing import PricingTable, load_pricing_reference


@dataclass(frozen=True, slots=True)
class _IncPlan:
    changed_keys: frozenset[str]
    removed_keys: frozenset[str]
    new_sources: dict[str, Any]
    to_delete: tuple[str, ...]
    #: Conversations with nothing in them and no person's tag on them, each with why: not in the index, or no longer.
    to_leave_out: tuple[tuple[str, str], ...]
    to_upsert: tuple[tuple[SessionRank, FoldedSession], ...]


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
        if is_sqlite_busy(exc):
            raise IndexBusyError("index database is busy") from exc
        if idx_schema.is_hot_journal_error(exc, index_path):
            return "hot_journal", None
        return "unavailable", None
    except (sqlite3.DatabaseError, OSError):
        return "unavailable", None


def _read_existing_session_tags(conn: sqlite3.Connection) -> dict[tuple[str, str], TagRow]:
    out: dict[tuple[str, str], TagRow] = {}
    for r in conn.execute("SELECT session_id, tag, source, applied_at, applied_by FROM session_tags"):
        src: Literal["user", "derived"] = "user" if str(r[2]) == "user" else "derived"
        out[(str(r[0]), str(r[1]))] = TagRow(source=src, applied_at=str(r[3]), applied_by=str(r[4]))
    return out


def _compute_desired_tags_from_db(
    conn: sqlite3.Connection,
    *,
    annotations_dir: Path | None,
    legacy_tags_raw: Sequence[Sequence[str]],
    derived: Mapping[str, Sequence[str]],
    legacy_derived: Mapping[str, Sequence[str]],
) -> dict[tuple[str, str], TagRow]:
    events = legacy_tags_to_events(legacy_tags_raw) + (
        read_annotations(annotations_dir) if annotations_dir is not None else []
    )
    if not events and not derived and not legacy_derived:
        return {}
    folded_all, eff = fold_tag_events(events)
    sess_targets = load_session_tag_targets(conn, refs=eff.keys(), sids=derived.keys() | legacy_derived.keys())
    if not sess_targets:
        return {}
    return compute_desired_tags(
        sess_targets,
        derived=derived,
        legacy_derived=legacy_derived,
        folded_all=folded_all,
        effective=eff,
    )


def _reconcile_all_session_tags(
    conn: sqlite3.Connection,
    *,
    annotations_dir: Path | None,
    legacy_tags_raw: Sequence[Sequence[str]],
    derived: Mapping[str, Sequence[str]],
    legacy_derived: Mapping[str, Sequence[str]],
) -> int:
    desired = _compute_desired_tags_from_db(
        conn,
        annotations_dir=annotations_dir,
        legacy_tags_raw=legacy_tags_raw,
        derived=derived,
        legacy_derived=legacy_derived,
    )
    existing = _read_existing_session_tags(conn)
    diff = diff_session_tags(existing, desired)
    if diff.to_delete:
        conn.executemany("DELETE FROM session_tags WHERE session_id = ? AND tag = ?", diff.to_delete)
    if diff.to_upsert:
        conn.executemany(
            "INSERT OR REPLACE INTO session_tags (session_id, tag, source, applied_at, applied_by) "
            "VALUES (?, ?, ?, ?, ?)",
            diff.to_upsert,
        )
    return count_user_tags(desired)


def _fast_noop_result(
    index_path: Path,
    meta: Mapping[str, str],
    inc_state: Mapping[str, Any],
    *,
    annotations_dir: Path | None,
    vectors_dir: Path | None,
    embedder: Embedder | None,
    build_atlas: bool,
    not_indexed: Mapping[str, int],
) -> RebuildResult | None:
    try:
        ro = idx_schema.open_index_ro(index_path)
        try:
            existing_tags = _read_existing_session_tags(ro)
            desired_tags = _compute_desired_tags_from_db(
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
            annotations_applied = count_user_tags(existing_tags)
            chunks_with_vectors, atlas_status = 0, "no_index"
            if vectors_dir is not None and embedder is not None:
                store = VectorStore(vectors_dir, embedder)
                chunks_with_vectors = sum(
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
        chunks_with_vectors,
        atlas_status,
        not_indexed,
    )


def _decode_one_source(
    vault: Vault,
    harness: Harness,
    addr: Address,
    pricing: PricingTable,
    *,
    generation: Generation | None = None,
) -> tuple[Literal["live", "erased", "skip"], tuple[str, ...], list[FoldedSession]]:
    dec = decode_vault_source(vault, harness, addr, pricing, generation=generation)
    if dec.status == "skip":
        return "skip", (), []
    if dec.status == "erased":
        return "erased", dec.erased_refs, []
    folded_list = list(dec.sessions)
    return "live", tuple(f.canonical_ref for f in folded_list), folded_list


def _plan_incremental_vault(
    vault: Vault | None,
    current_addrs: Mapping[str, tuple[Harness, Address, Generation]],
    current_fps: Mapping[str, str],
    prev_sources: Mapping[str, Any],
    pricing: PricingTable,
    *,
    has_legacy: bool,
    unsaid: Mapping[str, Unsaid],
    tagged: AbstractSet[str],
) -> _IncPlan | None:
    prev_info = {k: decode_source_entry(split_source_key(k)[1], v) for k, v in prev_sources.items()}
    added, modified, removed = diff_source_fingerprints(prev_info, current_fps)
    changed_keys = frozenset(added) | frozenset(modified)
    removed_keys = frozenset(removed)
    new_sources: dict[str, Any] = {
        k: v for k, v in prev_sources.items() if k not in changed_keys and k not in removed_keys
    }
    affected_refs: set[str] = set()
    unerased_src_names: set[str] = set()
    newly_erased_src_names: set[str] = set()
    prev_erased_cleared = False
    live_by_key: dict[str, list[FoldedSession]] = {}

    for key in removed_keys:
        prev_entry = prev_info[key]
        affected_refs.update(prev_entry.refs)
        if prev_entry.erased:
            prev_erased_cleared = True
            unerased_src_names.add(split_source_key(key)[1])

    for key in current_addrs:
        if key not in changed_keys or vault is None:
            continue
        harness, addr, gen = current_addrs[key]
        prev_entry = prev_info.get(key)
        prev_erased = prev_entry.erased if prev_entry is not None else False
        if prev_entry is not None:
            affected_refs.update(prev_entry.refs)
        status, refs, folded_list = _decode_one_source(vault, harness, addr, pricing, generation=gen)
        if status == "skip":
            if prev_erased:
                prev_erased_cleared = True
                unerased_src_names.add(addr.source)
            continue
        if status == "erased":
            new_sources[key] = encode_source_entry(addr.source, current_fps[key], refs, erased=True)
            affected_refs.update(refs)
            newly_erased_src_names.add(addr.source)
        else:
            new_sources[key] = encode_source_entry(addr.source, current_fps[key], refs, erased=False)
            affected_refs.update(refs)
            live_by_key[key] = folded_list
            if prev_erased:
                prev_erased_cleared = True
                unerased_src_names.add(addr.source)

    expansion = expand_erasures(new_sources, newly_erased_sources=newly_erased_src_names)
    affected_refs.update(expansion.newly_erased_peer_refs)
    if unerased_src_names:
        for key, info in expansion.decoded.items():
            if not info.erased and split_source_key(key)[1] in unerased_src_names:
                affected_refs.update(info.refs)

    # A conversation with nothing in it comes in when a person's tag is put on it, and goes when the last one is taken
    # off. To go, it need not be read again: nothing else about it changed.
    untagged = {ref for ref, u in unsaid.items() if u.kept and ref not in tagged} - affected_refs
    affected_refs.update(ref for ref, u in unsaid.items() if not u.kept and ref in tagged)

    ordered_keys = list(current_addrs)
    live_affected = affected_refs - expansion.erased_refs
    if vault is not None:
        for key in plan_peer_keys(
            ordered_keys,
            expansion.decoded,
            changed_keys=changed_keys,
            erased_sources=expansion.erased_sources,
            live_affected_refs=live_affected,
        ):
            harness, addr, gen = current_addrs[key]
            status, _p_refs, folded_list = _decode_one_source(vault, harness, addr, pricing, generation=gen)
            if status == "live":
                live_by_key[key] = [f for f in folded_list if f.canonical_ref in live_affected]

    winners = select_vault_winners(
        ordered_keys,
        live_by_key,
        erased_sources=expansion.erased_sources,
        live_affected_refs=live_affected,
    )

    to_delete: list[str] = []
    to_leave_out = [(ref, unsaid[ref].why) for ref in untagged]
    to_upsert: list[tuple[SessionRank, FoldedSession]] = []
    for cref in sorted(affected_refs):
        if cref in expansion.erased_refs or cref not in winners:
            to_delete.append(cref)
        elif (why := winners[cref][1].nothing_in) and cref not in tagged:
            to_leave_out.append((cref, why))
        else:
            to_upsert.append(winners[cref])

    if has_legacy and (prev_erased_cleared or any(cref not in expansion.erased_refs for cref in to_delete)):
        return None
    if any((was := unsaid.get(f.canonical_ref)) and was.legacy and not was.kept for _, f in to_upsert):
        return None  # It comes back with the aliases and owners siftd.db has for it.
    to_upsert.sort(key=lambda item: item[1].session_id)
    return _IncPlan(
        changed_keys, removed_keys, new_sources, tuple(to_delete), tuple(sorted(to_leave_out)), tuple(to_upsert)
    )


def _existing_row_is_stale(row: sqlite3.Row, plan: _IncPlan) -> bool:
    if str(row["source_kind"]) != "vault":
        return False
    existing_key = source_key(str(row["source_device"] or ""), str(row["source_ref"] or ""))
    return existing_key in plan.changed_keys or existing_key in plan.removed_keys


def _pre_embed_chunks(index_path: Path, vectors_dir: Path | None, embedder: Embedder | None, plan: _IncPlan) -> int:
    """Embed the changed sessions' new texts before the lock is taken; returns how many."""
    if vectors_dir is None or embedder is None or not plan.to_upsert:
        return 0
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
                if row is not None:
                    existing_rank = rank_from_catalog(
                        session_id=str(row["id"]),
                        source_kind=str(row["source_kind"]),
                        event_count=int(row["ev_cnt"]),
                        started_at=row["started_at"],
                        ended_at=row["ended_at"],
                        source_device=row["source_device"],
                        source_ref=row["source_ref"],
                    )
                    if not should_replace_existing(
                        rank, existing_rank, existing_stale=_existing_row_is_stale(row, plan)
                    ):
                        continue
                winning_folded.append(folded)
            if not winning_folded:
                return 0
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
    for i in range(0, len(texts), 64):
        batch = texts[i : i + 64]
        store.add(batch, embedder.embed(batch, "document"))
    return len(texts)


def _collect_phase2_ops(
    conn: sqlite3.Connection, plan: _IncPlan
) -> tuple[list[_DeleteOp], list[_UpsertOp], set[str], dict[str, set[str]], dict[str, list[RemoteProvider]]]:
    deletes: list[_DeleteOp] = []
    upserts: list[_UpsertOp] = []
    touched_ws: set[str] = set()
    ws_affected_sids: dict[str, set[str]] = {}
    ws_upserted_remotes: dict[str, list[RemoteProvider]] = {}

    for cref in (*plan.to_delete, *(ref for ref, _ in plan.to_leave_out)):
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
        if row is not None and not _existing_row_is_stale(row, plan):
            ev_cnt = (
                int(conn.execute("SELECT COUNT(*) FROM events WHERE session_id = ?", (row["id"],)).fetchone()[0])
                if str(row["source_kind"]) == "vault"
                else 0
            )
            existing_rank = rank_from_catalog(
                session_id=str(row["id"]),
                source_kind=str(row["source_kind"]),
                event_count=ev_cnt,
                started_at=row["started_at"],
                ended_at=row["ended_at"],
                source_device=row["source_device"],
                source_ref=row["source_ref"],
            )
            if not should_replace_existing(rank, existing_rank):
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
            if ws["git_remote"]:
                ws_upserted_remotes.setdefault(new_wid, []).append(
                    RemoteProvider(session_id=folded.session_id, git_remote=str(ws["git_remote"]))
                )

    return deletes, upserts, touched_ws, ws_affected_sids, ws_upserted_remotes


def _ws_remote_provider_lost(
    conn: sqlite3.Connection,
    ws_remotes: Mapping[str, RemoteProvider],
    touched_ws: set[str],
    deleted_sids: set[str],
    upserted_ws_by_sid: Mapping[str, tuple[str | None, str | None]],
    ws_affected_sids: Mapping[str, set[str]],
    ws_upserted_remotes: Mapping[str, list[RemoteProvider]],
) -> bool:
    for wid in sorted(touched_ws):
        if not is_remote_provider_lost(
            ws_remotes.get(wid),
            workspace_id=wid,
            deleted_sids=deleted_sids,
            upserted_workspace_by_sid=upserted_ws_by_sid,
            upserted_candidates=ws_upserted_remotes.get(wid, ()),
        ):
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


def _unsaid_after(
    conn: sqlite3.Connection, plan: _IncPlan, upserts: Sequence[_UpsertOp], unsaid: Mapping[str, Unsaid]
) -> dict[str, Unsaid]:
    """The conversations with nothing in them once ``plan`` is carried out; read before it is."""
    after = {ref: u for ref, u in unsaid.items() if ref not in plan.to_delete}
    for u in upserts:
        if u.folded.nothing_in:
            after[u.folded.canonical_ref] = Unsaid(u.folded.nothing_in, bool(u.old_aliases), True)
        else:
            after.pop(u.folded.canonical_ref, None)
    for ref, why in plan.to_leave_out:
        # Only siftd.db gives a session an alias.
        aliased = conn.execute(
            "SELECT 1 FROM session_aliases a JOIN sessions s ON s.id = a.session_id WHERE s.canonical_ref = ?", (ref,)
        ).fetchone()
        was = unsaid.get(ref)
        after[ref] = Unsaid(why, aliased is not None or (was is not None and was.legacy), False)
    return after


def _refresh_touched_workspaces(
    conn: sqlite3.Connection,
    touched_ws: set[str],
    ws_remotes: dict[str, RemoteProvider],
    deleted_sids: set[str],
    upserted_sids: set[str],
    ws_upserted_remotes: Mapping[str, list[RemoteProvider]],
) -> None:
    for wid in sorted(touched_ws):
        cur = conn.execute("SELECT id, started_at, ended_at FROM sessions WHERE workspace_id = ?", (wid,))
        try:
            span = aggregate_workspace(
                SessionWorkspaceFact(
                    session_id=str(r[0]),
                    git_remote=None,
                    started_at=str(r[1]),
                    ended_at=str(r[2]) if r[2] is not None else None,
                )
                for r in cur
            )
        finally:
            cur.close()
        if span is None:
            conn.execute("DELETE FROM workspaces WHERE id = ?", (wid,))
            ws_remotes.pop(wid, None)
            continue
        chosen = refresh_workspace_remote(
            ws_remotes.get(wid),
            deleted_sids=deleted_sids,
            upserted_sids=upserted_sids,
            upserted_candidates=ws_upserted_remotes.get(wid, ()),
        )
        if chosen is not None:
            ws_remotes[wid] = chosen
            new_remote: str | None = chosen.git_remote
        else:
            ws_remotes.pop(wid, None)
            new_remote = None
        conn.execute(
            "UPDATE workspaces SET first_seen_at = ?, last_seen_at = ?, git_remote = ? WHERE id = ?",
            (span.first_seen_at, span.last_seen_at, new_remote, wid),
        )
    if touched_ws:
        name_projects(conn)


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
        up_idents = [
            SessionIdentity(
                session_id=u.folded.session_id,
                harness=str(u.folded.catalog["harness"]),
                external_id=str(u.folded.catalog["external_id"]),
                sid=str(u.folded.catalog["sid"]),
            )
            for u in upserts
        ]
        unresolved_rows = (
            (str(r[0]), str(r[1]), str(r[2]))
            for r in conn.execute(
                "SELECT l.session_id, l.parent_external_id, s.harness FROM session_links l "
                "JOIN sessions s ON s.id = l.session_id "
                "WHERE l.parent_session_id IS NULL AND s.harness IN (SELECT value FROM json_each(?))",
                (json.dumps(up_h),),
            )
        )
        affected.update(match_unresolved_children(unresolved_rows, up_idents))

    affected -= deleted_sids
    if not affected:
        return
    raw_links = conn.execute(
        "SELECT l.rowid, l.session_id, l.kind, l.parent_external_id, s.harness "
        "FROM session_links l JOIN sessions s ON s.id = l.session_id "
        "WHERE l.session_id IN (SELECT value FROM json_each(?)) ORDER BY l.session_id, l.rowid",
        (json.dumps(sorted(affected)),),
    ).fetchall()
    if not raw_links:
        return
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
    exts_by_harness: dict[str, set[str]] = {}
    cand_refs: set[str] = set()
    for lr in links:
        exts_by_harness.setdefault(lr.harness, set()).add(lr.parent_external_id)
        for cand_sid in candidate_parent_sids(lr.harness, lr.parent_external_id):
            with contextlib.suppress(ValueError):
                cand_refs.add(session_ref(lr.harness, cand_sid))
    candidates: list[SessionIdentity] = []
    for harness, exts in sorted(exts_by_harness.items()):
        for row in conn.execute(
            "SELECT id, harness, external_id, sid FROM sessions "
            "WHERE harness = ? AND external_id IN (SELECT value FROM json_each(?))",
            (harness, json.dumps(sorted(exts))),
        ):
            candidates.append(
                SessionIdentity(
                    session_id=str(row["id"]),
                    harness=str(row["harness"]),
                    external_id=str(row["external_id"]),
                    sid=str(row["sid"]),
                )
            )
    if cand_refs:
        for row in conn.execute(
            "SELECT id, harness, external_id, sid FROM sessions "
            "WHERE canonical_ref IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(cand_refs)),),
        ):
            candidates.append(
                SessionIdentity(
                    session_id=str(row["id"]),
                    harness=str(row["harness"]),
                    external_id=str(row["external_id"]),
                    sid=str(row["sid"]),
                )
            )
    lookup = build_identity_lookup(candidates)
    res = resolve_session_links(links, lookup, include_null_link_updates=True)
    if res.link_updates:
        conn.executemany("UPDATE session_links SET parent_session_id = ? WHERE rowid = ?", res.link_updates)
    if res.session_updates:
        conn.executemany(
            "UPDATE sessions SET parent_id = ?, parent_kind = ? WHERE id = ?",
            [(u.parent_id, u.parent_kind, u.session_id) for u in res.session_updates],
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
    upserted_sids = {u.folded.session_id for u in upserts}
    upserted_ws_by_sid = {
        u.folded.session_id: (
            (str(u.folded.workspace["id"]), str(u.folded.workspace["git_remote"] or "") or None)
            if u.folded.workspace is not None
            else (None, None)
        )
        for u in upserts
    }
    ws_remotes: dict[str, RemoteProvider] = {
        str(k): RemoteProvider(session_id=str(v[0]), git_remote=str(v[1])) for k, v in inc_state["ws_remotes"].items()
    }
    if _ws_remote_provider_lost(
        conn, ws_remotes, touched_ws, deleted_sids, upserted_ws_by_sid, ws_affected_sids, ws_upserted_remotes
    ):
        return None

    unsaid = _unsaid_after(conn, plan, upserts, decode_unsaid(inc_state["unsaid"]))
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
        insert_folded_session(conn, f)
        if alias_rows := filter_aliases(((a, f.session_id) for a in u.old_aliases), {f.session_id}):
            conn.executemany("INSERT OR IGNORE INTO session_aliases (alias, session_id) VALUES (?, ?)", alias_rows)
        if owner_rows := [(f.session_id, ow) for ow in effective_owners(u.old_owners, default_owner)]:
            conn.executemany("INSERT OR IGNORE INTO session_owners (session_id, owner) VALUES (?, ?)", owner_rows)
        if f.derived_tags:
            derived[f.session_id] = sorted(f.derived_tags)
        else:
            derived.pop(f.session_id, None)
        search_idx.put(f.session_id, f.search_units, f.search_chunks)

    _refresh_touched_workspaces(conn, touched_ws, ws_remotes, deleted_sids, upserted_sids, ws_upserted_remotes)
    _resolve_affected_lineage(conn, deletes, upserts)

    annotations_applied = _reconcile_all_session_tags(
        conn,
        annotations_dir=annotations_dir,
        legacy_tags_raw=inc_state["legacy_tags"],
        derived=derived,
        legacy_derived=inc_state["legacy_derived"],
    )

    inc_json = encode_inc_state(
        sources=plan.new_sources,
        ws_remotes={wid: [prov.session_id, prov.git_remote] for wid, prov in ws_remotes.items()},
        derived=derived,
        legacy_derived=inc_state["legacy_derived"],
        legacy_tags=inc_state["legacy_tags"],
        unsaid=unsaid,
    )
    sessions_changed = bool(deletes or upserts)
    prior_atlas = (
        load_prior_atlas(conn)
        if (build_atlas and sessions_changed and vectors_dir is not None and embedder is not None)
        else None
    )
    sessions_indexed, from_vault, from_legacy, chunks_with_vectors, embedded_now, atlas_status = (
        finalize_meta_and_vectors(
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
    )
    conn.commit()
    return RebuildResult(
        index_path,
        sessions_indexed,
        from_vault,
        from_legacy,
        annotations_applied,
        chunks_with_vectors,
        atlas_status,
        not_indexed=count_unsaid(unsaid),
        vectors_embedded=embedded_now,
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
        except sqlite3.OperationalError as exc:
            if is_sqlite_busy(exc):
                raise IndexBusyError("index database is busy") from exc
            return None
        except (sqlite3.DatabaseError, OSError):
            return None
        if not index_path.is_file():
            return None
        try:
            conn = idx_schema.open_index_rw(index_path, ensure_schema=False)
        except sqlite3.OperationalError as exc:
            if is_sqlite_busy(exc):
                raise IndexBusyError("index database is busy") from exc
            return None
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
        except sqlite3.OperationalError as exc:
            with contextlib.suppress(sqlite3.Error):
                conn.rollback()
            if is_sqlite_busy(exc):
                raise IndexBusyError("index database is busy") from exc
            raise
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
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
    legacy_vectors: Path | None = None,
    vectors_dir: Path | None = None,
    embedder: Embedder | None = None,
    default_owner: str | None = None,
    build_atlas: bool = True,
) -> RebuildResult:
    """Incrementally update ``index_path`` in place, falling back to full rebuild on global invalidation."""

    def _fallback() -> RebuildResult:
        return idx_rebuild.rebuild_index(
            index_path=index_path,
            vault_dir=vault_dir,
            annotations_dir=annotations_dir,
            legacy_db=legacy_db,
            legacy_vectors=legacy_vectors,
            vectors_dir=vectors_dir,
            embedder=embedder,
            default_owner=default_owner,
            build_atlas=build_atlas,
        )

    pricing_entries = load_pricing_reference()
    expected_stamp = compute_build_stamp(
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
            except sqlite3.OperationalError as exc:
                if is_sqlite_busy(exc):
                    raise IndexBusyError("index database is busy") from exc
                status0, loaded = "unavailable", None
            except (sqlite3.DatabaseError, OSError):
                status0, loaded = "unavailable", None
            else:
                status0, loaded = _read_index_meta_ro(index_path)
    if status0 != "ok" or loaded is None:
        return _fallback()
    ver0, meta0 = loaded
    inc_state = parse_inc_state(meta0.get("inc_state"))
    if (
        ver0 != idx_schema.INDEX_SCHEMA_VERSION
        or meta0.get("fold_version") != str(FOLD_VERSION)
        or meta0.get("build_stamp") != expected_stamp
        or inc_state is None
    ):
        return _fallback()

    # Phase 1 (no lock, 0 SQL): scan vault fingerprints, check fast no-op, decode changed sources, pre-embed.
    scanned = scan_vault_fingerprints(vault_dir)
    if scanned is None:
        return _fallback()
    vault, current_addrs, current_fps = scanned
    db_id = hashlib.sha256(str(index_path.resolve()).encode("utf-8")).hexdigest()
    prev_sources: dict[str, Any] = inc_state["sources"]
    unsaid = decode_unsaid(inc_state["unsaid"])
    tagged = person_tagged(
        [
            *legacy_tags_to_events(inc_state["legacy_tags"]),
            *(read_annotations(annotations_dir) if annotations_dir is not None else ()),
        ]
    )
    if (
        current_fps == source_fingerprints_from_state(prev_sources)
        and meta0.get("db_id") == db_id
        and all(u.kept == (ref in tagged) for ref, u in unsaid.items())
    ):
        noop = _fast_noop_result(
            index_path,
            meta0,
            inc_state,
            annotations_dir=annotations_dir,
            vectors_dir=vectors_dir,
            embedder=embedder,
            build_atlas=build_atlas,
            not_indexed=count_unsaid(unsaid),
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
        unsaid=unsaid,
        tagged=tagged,
    )
    if plan is None:
        return _fallback()
    pre_embedded = _pre_embed_chunks(index_path, vectors_dir, embedder, plan)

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
    if result is None:
        result = _fallback()
    return replace(result, vectors_embedded=pre_embedded + result.vectors_embedded)
