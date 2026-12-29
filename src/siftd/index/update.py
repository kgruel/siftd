"""Incremental locked in-place index updater (phases 0-2) over shared pure rules.

An index over accounts is updated an account at a time (:class:`_AccountUpdate`), all of them in one transaction. An
account that is new is one whose sources are all new. One whose folder is gone, or cannot be read whole
(:mod:`siftd.index.rebuild`), leaves with every row it has, and is new once it can be read again. None of that asks for
a rebuild. What does ask for one (an old copy that may come back, an account that is new here and that ``siftd.db``
knows) is judged in the account it happens in.

Whether a conversation with nothing in it is listed goes by the tags as they were first read: one whose tag comes or
goes while an update or a rebuild is at work is put right by the next ingest.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import itertools
import json
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from ftsvec import Embedder, VectorStore
from ftsvec import Index as SearchIndex
from rawcask import VaultError, normalize_device

from siftd.annotations import AnnotationEvent
from siftd.capture.vault import has_logs, last_kept
from siftd.config import device_name
from siftd.ids import OLD_MORE, imported_ref, session_id, session_ref
from siftd.index import rebuild as idx_rebuild
from siftd.index import schema as idx_schema
from siftd.index._atlas import ATLAS_PROJECTS, drawn_of_all, load_prior_atlas, make_due_survey, projects_digest
from siftd.index._db import (
    IndexBusyError,
    IndexUnavailableError,
    StoresGoneError,
    is_sqlite_busy,
    newer_index,
    ran_out,
    read_index_meta,
    ro_connection,
)
from siftd.index._query_stats import unread_logs
from siftd.index.changes import (
    ErasureExpansion,
    OldNames,
    OldPlace,
    SessionRank,
    SourceEntry,
    Unsaid,
    beside_a_log,
    count_unsaid,
    decode_source_entry,
    decode_unsaid,
    diff_source_fingerprints,
    encode_inc_state,
    expand_erasures,
    filter_aliases,
    inc_state_key,
    join_old_names,
    no_inc_state,
    old_names_erased,
    parse_inc_state,
    parse_inc_states,
    plan_peer_keys,
    rank_from_catalog,
    raw_inc_states,
    refs_of_peers,
    select_vault_winners,
    should_replace_existing,
    source_fingerprints_from_state,
    source_key,
    split_source_key,
    with_retries_due,
)
from siftd.index.embedder import Making
from siftd.index.fingerprints import (
    ErasedFrom,
    Log,
    UnreadableAccount,
    VaultScan,
    compute_build_stamp,
    cut_in,
    cut_of,
    scan_account,
    scan_vault_fingerprints,
    something_erased,
    was_received,
)
from siftd.index.folds import FoldedSession
from siftd.index.lineage import (
    LinkRow,
    SessionIdentity,
    build_identity_lookup,
    candidate_parent_sids,
    match_unresolved_children,
    resolve_session_links,
)
from siftd.index.placing import place_sessions, places_stand
from siftd.index.projects import Said
from siftd.index.reading import LogReader
from siftd.index.rebuild import (
    RebuildResult,
    StoreDirs,
    count_not_recognized,
    desired_tags,
    docs_without_vectors,
    erased_up_to,
    finalize_meta_and_vectors,
    had_logs,
    is_left_out,
    kept_out,
    lost_accounts,
    meta_of,
    refused_texts,
    some_wait,
    store_dirs,
    tag_events,
    take_over_vectors,
    to_remember,
    told_of_vectors,
    without_unreadable_accounts,
)
from siftd.index.schema import insert_folded_session, insert_many, insert_workspace, refresh_workspaces
from siftd.index.stamp import FOLD_VERSION, WholeReason, made_otherwise
from siftd.index.tags import (
    TagRow,
    count_user_tags,
    diff_session_tags,
    legacy_tags_to_events,
    person_tagged,
)
from siftd.legacy import reader as legacy_reader
from siftd.paths import has_anything, is_there, list_accounts
from siftd.pricing import PricingTable, load_pricing_reference
from siftd.progress import Step, each, nobody

#: An update holds all it reads until it writes, about 0.2 MB of a conversation of 130 KB: of the logs that changed, and
#: of those that say something of the same conversations. Where that is more than so many logs, or so many bytes, a
#: rebuild makes the index, which holds one conversation at a time: after the first pull of an archive, say. What
#: ``siftd db import`` puts beside a log is a few names, and counts as nothing.
MOST_IN_PLACE = 2000
MOST_HELD = 1 << 28
#: Times that an update begins, where others change the index before it can write what it planned.
_TRIES = 3


@dataclass(frozen=True, slots=True)
class _IncPlan:
    changed_keys: frozenset[str]
    removed_keys: frozenset[str]
    new_sources: dict[str, Any]
    to_delete: tuple[str, ...]
    #: Conversations with nothing in them and no person's tag on them, each with why: not in the index, or no longer.
    to_leave_out: tuple[tuple[str, str], ...]
    to_upsert: tuple[tuple[SessionRank, FoldedSession], ...]
    to_name: tuple[str, ...]  # conversations that stay as they are, and siftd.db called them something
    ledger: tuple[Mapping[str, Any], ...]  # the rows of source_ledger of the changed sources
    read_again: frozenset[str]  # the conversations of which all was read that siftd.db called them
    old_names: Mapping[str, OldNames]  # what the vault has of siftd.db's, of those
    own_old_names: Mapping[str, OldNames]  # the same without what a server gave that is sent some projects
    renamed: frozenset[str]  # those for which that may have changed
    named_before: frozenset[str]  # and those of which the vault had something of siftd.db's before
    erased: ErasedFrom  # by the vault as it is now


@dataclass
class _AccountUpdate:
    """One account in an update (or, without a ``name``, this machine's own store): what its record in the index says,
    what its folder holds now, and what is to be done about the difference."""

    name: str | None
    dirs: StoreDirs
    state: Mapping[str, Any]  # its inc_state; an empty one when it is new
    new: bool  # the index holds nothing of it, and no record
    has_legacy: bool  # siftd.db holds conversations of it, which only a rebuild reads
    server: str
    logs: dict[str, Log] = field(default_factory=dict)
    fps: dict[str, str] = field(default_factory=dict)
    kept_out: AbstractSet[str] = frozenset()  # what something was erased from, by the index
    plan: _IncPlan | None = None
    record: str = ""  # its inc_state once the plan is carried out

    def __post_init__(self) -> None:
        self.unsaid = decode_unsaid(self.state["unsaid"])
        self.derived: Mapping[str, Sequence[str]] = self.state["derived"]
        self.tagged = person_tagged(self.events())

    def scan(self) -> None:
        """Take the fingerprints of what its vault holds now."""
        self.logs, self.fps = (
            scan_vault_fingerprints(self.dirs.vault, device=self.server)
            if self.name is None
            else scan_account(self.name, *self.dirs, device=self.server)
        )

    def make_plan(self, reader: LogReader, pricing: PricingTable, *, today: str) -> bool:
        """Read what changed; whether that is enough to say what is to be done. If not, only a full rebuild can."""
        self.plan = _plan_incremental_vault(self, reader, pricing, today=today)
        return self.plan is not None

    def to_read(self) -> list[str]:
        """The sources that are not as the record says."""
        noted = source_fingerprints_from_state(self.state["sources"])
        return [key for key, fingerprint in self.fps.items() if noted.get(key) != fingerprint]

    def stands(self) -> bool:
        """Whether every source, and which conversations with nothing in them are tagged, is as the record says."""
        return self.fps == source_fingerprints_from_state(self.state["sources"]) and all(
            u.kept == (ref in self.tagged) for ref, u in self.unsaid.items()
        )

    def events(self) -> list[AnnotationEvent]:
        old = legacy_tags_to_events(self.state["legacy_tags"])
        return tag_events(self.name, self.dirs.annotations, old, server=self.server)

    def place(self, conn: sqlite3.Connection, events: Sequence[AnnotationEvent]) -> None:
        """Put its conversations in the projects they are in by what is said now."""
        place_sessions(conn, self.name, Said.of(events), device=self.server)

    def is_placed(self, conn: sqlite3.Connection, events: Sequence[AnnotationEvent]) -> bool:
        return places_stand(conn, self.name, Said.of(events), device=self.server)

    def desired_tags(
        self, conn: sqlite3.Connection, events: Sequence[AnnotationEvent]
    ) -> dict[tuple[str, str], TagRow]:
        return desired_tags(
            conn,
            self.name,
            events,
            Said.of(events),
            derived=self.derived,
            legacy_derived=self.state["legacy_derived"],
        )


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
    old_ids: tuple[str, ...]  # those it had in siftd.db


def _raise_unless_of_the_index(exc: sqlite3.DatabaseError | OSError) -> None:
    """Raise what a new index would not help against: that somebody is writing to it, or that the machine ran out of
    something."""
    if is_sqlite_busy(exc):
        raise IndexBusyError("index database is busy") from exc
    if ran_out(exc):
        raise exc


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
            meta = read_index_meta(ro)
            return "ok", (ver, meta)
        finally:
            ro.close()
    except (sqlite3.DatabaseError, OSError) as exc:
        _raise_unless_of_the_index(exc)
        if idx_schema.is_hot_journal_error(exc, index_path):
            return "hot_journal", None
        return "unavailable", None


def require_stores(
    index_path: Path,
    *,
    vault_dir: Path | None = None,
    annotations_dir: Path | None = None,
    accounts_dir: Path | None = None,
    legacy_db: Path | None = None,
    same_place: bool = False,
) -> None:
    """Raise :class:`StoresGoneError` when what the index was made from is not where it is to be now, or that place is
    empty.

    That is a disk that is not mounted yet, or a wrong path, and nobody's wish: what is erased leaves its record in
    the store, and a person who leaves a server does not take the others along. To take it for an empty store would
    empty the index, and to write there would begin another store under the disk that is to be mounted. ``siftd
    rebuild``, which a person types, goes by what it finds. Of a store that is not given nothing is asked, and with
    ``same_place`` neither of one that the index was made from elsewhere: whoever only captures may begin another.
    """
    if not index_path.is_file():
        return
    try:
        with ro_connection(index_path, any_version=True) as conn:
            meta = read_index_meta(conn)
            tagged = conn.execute(
                "SELECT s.canonical_ref, t.tag, t.applied_at, t.applied_by FROM session_tags t "
                "JOIN sessions s ON s.id = t.session_id WHERE t.source = 'user' AND s.owner IS NULL"
            ).fetchall()
            of_projects = conn.execute(
                "SELECT (SELECT COUNT(*) FROM project_lines WHERE owner IS NULL) + "
                "(SELECT COUNT(*) FROM sessions WHERE owner IS NULL AND project_by = 'said' "
                "AND project_at = canonical_ref)"
            ).fetchone()[0]
        made_from = json.loads(meta["build_stamp"])
        states = {key.partition(":")[2]: parse_inc_state(raw) for key, raw in raw_inc_states(meta).items()}
        logs = {name: len(state["sources"]) for name, state in states.items() if state is not None}
        old = int(meta["from_legacy"])
    except (IndexUnavailableError, sqlite3.DatabaseError, LookupError, ValueError):
        return  # It does not say where it is from. The update makes such an index anew.
    own = logs.pop("", 0)
    noted = states.get("")
    in_old = {tuple(row) for row in noted["legacy_tags"]} if noted else {tuple(r) for r in tagged if r[3] == "legacy"}
    tags = sum(tuple(row) not in in_old for row in tagged)
    accounts = sum(map(bool, logs.values()))  # An old database names some that never had a folder.
    gone = [
        f"{count:,} {what}{'' if count == 1 else 's'} from {was or place}, and there is nothing at {place}"
        for count, what, was, place, is_there in (
            (own, "log", made_from.get("vault_key"), vault_dir, has_logs),
            (tags, "tag", None, annotations_dir, has_anything),
            (of_projects, "project line", None, annotations_dir, has_anything),
            (accounts, "account", made_from.get("accounts_key"), accounts_dir, has_anything),
            (old, "conversation", None, legacy_db, is_there),
        )
        if count and place is not None and not is_there(place)
        if not (same_place and was and was != str(place.resolve()))
    ]
    if gone:
        raise StoresGoneError(
            f"the index has {'; '.join(gone)}. Is a disk not mounted, or a path wrong? The index was left as it is. If "
            "that is gone for good, `siftd rebuild` makes the index of what is left"
        )


def _read_existing_session_tags(conn: sqlite3.Connection) -> dict[tuple[str, str], TagRow]:
    out: dict[tuple[str, str], TagRow] = {}
    for r in conn.execute("SELECT session_id, tag, source, applied_at, applied_by FROM session_tags"):
        out[(str(r[0]), str(r[1]))] = TagRow(source=r[2], applied_at=str(r[3]), applied_by=str(r[4]))
    return out


def _reconcile_projects_and_tags(conn: sqlite3.Connection, accounts: Iterable[_AccountUpdate]) -> int:
    desired: dict[tuple[str, str], TagRow] = {}
    for account in accounts:
        events = account.events()
        account.place(conn, events)
        desired |= account.desired_tags(conn, events)
    diff = diff_session_tags(_read_existing_session_tags(conn), desired)
    if diff.to_delete:
        conn.executemany("DELETE FROM session_tags WHERE session_id = ? AND tag = ?", diff.to_delete)
    if diff.to_upsert:
        conn.executemany(
            "INSERT OR REPLACE INTO session_tags (session_id, tag, source, applied_at, applied_by) "
            "VALUES (?, ?, ?, ?, ?)",
            diff.to_upsert,
        )
    return count_user_tags(desired)


def _not_indexed(accounts: Iterable[_AccountUpdate]) -> dict[str, int]:
    return count_unsaid(u for account in accounts for u in account.unsaid.values())


def _fast_noop_result(
    index_path: Path,
    accounts: Sequence[_AccountUpdate],
    left_out: Mapping[str, str],
    *,
    vectors_dir: Path | None,
    embedder: Embedder | None,
    making: Making | None,
    build_atlas: bool,
) -> RebuildResult | None:
    try:
        ro = idx_schema.open_index_ro(index_path)
        try:
            ro.execute("BEGIN")  # Another run may finish meanwhile, and the counts are of one moment.
            meta = {str(r["key"]): str(r["value"]) for r in ro.execute("SELECT key, value FROM index_meta")}
            states = (parse_inc_states(meta) or {}).values()
            not_indexed = count_unsaid(u for state in states for u in decode_unsaid(state["unsaid"]).values())
            existing_tags, desired = _read_existing_session_tags(ro), {}
            for account in accounts:
                events = account.events()
                if not account.is_placed(ro, events):
                    return None
                desired |= account.desired_tags(ro, events)
            if existing_tags != desired:
                return None
            sessions_indexed = int(ro.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])
            from_vault = int(meta.get("from_vault", "0"))
            from_legacy = int(meta.get("from_legacy", "0"))
            annotations_applied = count_user_tags(existing_tags)
            not_recognized, unread = count_not_recognized(ro), unread_logs(ro)
            chunks_with_vectors, atlas_status = 0, "no_index"
            if vectors_dir is not None and embedder is not None:
                store = VectorStore(vectors_dir, embedder)
                chunks_with_vectors = sum(
                    len(r[0]) // 4
                    for r in ro.execute("SELECT rows FROM searchidx_vrows WHERE space = ?", (store.space,))
                )
                if build_atlas:
                    if meta.get(ATLAS_PROJECTS) != projects_digest(ro):
                        return None
                    row = ro.execute("SELECT status FROM atlas_cache WHERE key = 'default'").fetchone()
                    if row is None or not (some_wait(ro, making) or drawn_of_all(ro, store.space)):
                        return None  # an index without its atlas lacks that, or without some that have vectors now
                    atlas_status = str(row[0])
            of_vectors = told_of_vectors(making, ro)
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
        not_indexed=not_indexed,
        **of_vectors,
        accounts_left_out=left_out,
        not_recognized=not_recognized,
        unread=unread,
    )


class _TooMuch(Exception):
    """An update would hold more than it may."""


def _require_few(sources: Iterable[str]) -> None:
    if sum(not beside_a_log(split_source_key(key)[1]) for key in sources) > MOST_IN_PLACE:
        raise _TooMuch


def _plan_incremental_vault(
    account: _AccountUpdate, reader: LogReader, pricing: PricingTable, *, today: str
) -> _IncPlan | None:
    """What an account's changed sources come to, or None when only a full rebuild can tell; :class:`_TooMuch` where
    that is more than an update may hold."""
    logs, current_fps = account.logs, account.fps
    prev_sources: Mapping[str, Any] = account.state["sources"]
    unsaid, tagged = account.unsaid, account.tagged
    prev_info = {k: decode_source_entry(split_source_key(k)[1], v) for k, v in prev_sources.items()}
    added, modified, removed = diff_source_fingerprints(prev_info, current_fps)
    changed_keys = frozenset(added) | frozenset(modified)
    removed_keys = frozenset(removed)
    new_sources: dict[str, Any] = {
        k: v for k, v in prev_sources.items() if k not in changed_keys and k not in removed_keys
    }
    affected_refs: set[str] = set()
    named: set[str] = set()  # those that something new says only a name of
    unerased_src_names: set[str] = set()
    unerased_refs: set[str] = set()
    newly_erased_src_names: set[str] = set()
    prev_erased_cleared = False
    live_by_key: dict[str, list[FoldedSession]] = {}
    ledger: list[Mapping[str, Any]] = []
    old_names: list[OldNames] = []

    for key in removed_keys:
        prev_entry = prev_info[key]
        affected_refs.update(prev_entry.refs)
        if prev_entry.erased:
            prev_erased_cleared = True
            unerased_src_names.add(split_source_key(key)[1])
            unerased_refs.update(prev_entry.refs)

    changed = [key for key in logs if key in changed_keys]
    reads = reader.read((logs[key] for key in changed), pricing, account=account.name, of=len(changed))
    for key, read in zip(changed, reads, strict=True):
        source = logs[key].address.source
        prev_entry = prev_info.get(key)
        prev_erased = prev_entry.erased if prev_entry is not None else False
        if prev_entry is not None:
            affected_refs.update(prev_entry.refs)
        sessions = list(read.sessions)
        if reader.given > MOST_HELD:
            raise _TooMuch
        ledger.extend(read.ledger)
        old_names.extend(read.old_names)
        refs = read.refs_of(sessions)
        new_sources[key] = read.entry(source, current_fps[key], refs, today=today)
        if read.status == "erased":
            affected_refs.update(read.erased_refs)
            newly_erased_src_names.add(source)
            continue
        if prev_entry is not None and prev_erased:
            prev_erased_cleared = True
            unerased_src_names.add(source)
            unerased_refs.update(prev_entry.refs)
        if read.status == "live":
            (named if prev_entry is None and beside_a_log(source) else affected_refs).update(refs)
            live_by_key[key] = sessions

    now = VaultScan(logs, current_fps)
    expansion = expand_erasures(
        new_sources, newly_erased_sources=newly_erased_src_names, went_on=now.went_on(), cut_of=now.cut_of()
    )
    affected_refs.update(expansion.newly_erased_peer_refs, *(cut_of(current_fps[key]).refs for key in changed))
    affected_refs.update(refs_of_peers(expansion.decoded, unerased_src_names, unerased_refs))

    # What siftd.db called a conversation is put to what the index has of it, and nothing it says is read again. Not
    # where the index has nothing of it, or where the names hold only if another log does not, as those of a server that
    # is sent some projects do.
    said = (imported_ref(log.address.source) for log in logs.values() if log.received is not None)
    received = {ref for ref in said if ref is not None}
    affected_refs.update(named & (expansion.silent_refs | unsaid.keys() | received))
    named -= affected_refs

    # A conversation with nothing in it comes in when a person's tag is put on it, and goes when the last one is taken
    # off. To go, it need not be read again: nothing else about it changed.
    untagged = {ref for ref, u in unsaid.items() if u.kept and ref not in tagged} - affected_refs
    affected_refs.update(ref for ref, u in unsaid.items() if not u.kept and ref in tagged)

    ordered_keys = list(logs)
    live_affected = affected_refs - expansion.silent_refs
    peers = plan_peer_keys(
        ordered_keys,
        expansion.decoded,
        changed_keys=changed_keys,
        erased_sources=expansion.erased_sources,
        live_affected_refs=live_affected,
        named_refs=named,
    )
    _require_few((*changed, *peers))
    reads = reader.read((logs[key] for key in peers), pricing, account=account.name, of=len(peers))
    for key, read in zip(peers, reads, strict=True):
        if read.status != "live":
            return None  # It was read before, and is as it was: whatever ails it now is not of this update.
        old_names.extend(read.old_names)
        live_by_key[key] = [f for f in read.sessions if f.canonical_ref in live_affected]
        if reader.given > MOST_HELD:
            raise _TooMuch

    winners = select_vault_winners(
        ordered_keys,
        {key: [f for f in found if expansion.speaks(key, f.canonical_ref)] for key, found in live_by_key.items()},
        erased_sources=expansion.erased_sources,
        live_affected_refs=live_affected,
    )

    erased = something_erased(expansion)
    is_kept_out = functools.partial(is_left_out, known=account.kept_out, erased=erased)
    winners = {ref: (rank, copy) for ref, (rank, copy) in winners.items() if not is_kept_out(ref, rank.source_ref)}

    to_delete: list[str] = []
    to_leave_out = [(ref, unsaid[ref].why) for ref in untagged]
    to_upsert: list[tuple[SessionRank, FoldedSession]] = []
    for cref in sorted(affected_refs):
        if cref not in winners:
            to_delete.append(cref)
        elif (why := winners[cref][1].nothing_in) and cref not in tagged:
            to_leave_out.append((cref, why))
        else:
            to_upsert.append(winners[cref])

    renamed = {ref for key in changed_keys | removed_keys if (ref := imported_ref(split_source_key(key)[1]))}
    if account.has_legacy:
        # siftd.db may have a copy to put in the place of one that went. And which ids are siftd.db's own is not noted:
        # what a source in the vault no longer says may still stand there.
        lost = {
            ref
            for key in (*modified, *removed)
            if (ref := imported_ref(split_source_key(key)[1])) and not _says_nothing_still(key, prev_info, expansion)
        }
        if account.new or prev_erased_cleared or not expansion.erased_refs.issuperset({*to_delete, *lost}):
            return None
        left = {ref for ref, (rank, _) in winners.items() if rank.received}
        gone = (prev_info[key] for key in (*modified, *removed) if prev_info[key].fingerprint)
        if any(not was_received(was.fingerprint) and not left.isdisjoint(was.refs) for was in gone):
            return None  # Of what only such a server vouches for now, a copy in siftd.db goes before it.
        spoke = [(was, split_source_key(key)[1]) for key, was in prev_info.items() if not received.isdisjoint(was.refs)]
        for ref in (ref for ref in received & winners.keys() if not winners[ref][0].received):
            before = [was_received(was.fingerprint) for was, src in spoke if ref in was.refs and not beside_a_log(src)]
            if before and all(before):
                return None  # What such a server alone called it holds no more, and nobody noted which ids these are.
        if _staying_there(account, expansion.decoded) != _staying_there(account, prev_info):
            return None
        spoken_of = affected_refs | named
        if any(imported_ref(log.address.source) in spoken_of for log in logs.values() if log.generation is None):
            return None  # Whether it is erased is told by how its conversation goes.
        if any((was := unsaid.get(f.canonical_ref)) and was.legacy and not was.kept for _, f in to_upsert):
            return None  # It comes back with the ids siftd.db has for it.
    to_upsert.sort(key=lambda item: item[1].session_id)
    return _IncPlan(
        changed_keys,
        removed_keys,
        new_sources,
        tuple(to_delete),
        tuple(sorted(to_leave_out)),
        tuple(to_upsert),
        tuple(sorted(named)),
        tuple(ledger),
        frozenset(affected_refs | named),
        join_old_names(old_names, {ref for ref, (rank, _) in winners.items() if rank.received}),
        join_old_names(old_names),
        frozenset(renamed),
        frozenset(ref for key in prev_info if (ref := imported_ref(split_source_key(key)[1]))),
        erased,
    )


def _staying_there(account: _AccountUpdate, entries: Mapping[str, SourceEntry]) -> tuple[set[str], set[str], object]:
    """The conversations whose names, and those whose texts, stay in ``siftd.db`` by what ``entries`` say is erased; and
    the files of which any may be."""
    found, device = VaultScan(account.logs, account.fps), normalize_device(account.server)
    names = old_names_erased(entries, device=device, untold=found.untold(), went_on=found.went_on())
    in_place_of = {
        key: entry
        for key, entry in entries.items()
        if was_received(entry.fingerprint) or split_source_key(key)[1].startswith(f"{OLD_MORE}/")
    }
    cut = cut_in(in_place_of)
    return names, {*cut.sure, *cut.seen}, cut_in(entries).files


def _says_nothing_still(key: str, before: Mapping[str, SourceEntry], now: ErasureExpansion) -> bool:
    """Whether a source gave nothing to the index and still does not, and is erased if it was."""
    was, entry = before[key], now.decoded.get(key)
    return entry is not None and not was.refs and not entry.refs and was.erased == entry.erased


def _existing_row_is_stale(row: sqlite3.Row, ref: str, plan: _IncPlan) -> bool:
    if str(row["source_kind"]) == "legacy":
        return False  # Whatever comes from a vault goes before it by itself, or not at all.
    if ref in plan.renamed:
        return True
    existing_key = source_key(str(row["source_device"] or ""), str(row["source_ref"] or ""))
    return existing_key in plan.changed_keys or existing_key in plan.removed_keys


def _make_for_plan(index_path: Path, making: Making, plan: _IncPlan) -> None:
    """Have vectors made for the texts of the changed sessions, before the lock is taken."""
    winning_folded: list[FoldedSession] = [folded for _, folded in plan.to_upsert]
    if not winning_folded:
        return
    with contextlib.suppress(sqlite3.DatabaseError, OSError):
        ro = idx_schema.open_index_ro(index_path)
        try:
            up_sids = [folded.session_id for _, folded in plan.to_upsert]
            existing_rows = {
                str(r["id"]): r
                for r in ro.execute(
                    "SELECT s.id, s.source_kind, s.source_device, s.source_ref, s.received, s.started_at, s.ended_at, "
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
                        received=row["received"],
                    )
                    if not should_replace_existing(
                        rank, existing_rank, existing_stale=_existing_row_is_stale(row, folded.canonical_ref, plan)
                    ):
                        continue
                winning_folded.append(folded)
        finally:
            ro.close()
    texts = [ch.text for folded in winning_folded for ch in folded.search_chunks]
    making.expect([texts])
    making.make(texts)


def _make_what_waits(index_path: Path, making: Making, old_vectors: Path | None) -> bool:
    """Have vectors made for what the index has none of, until ``making`` is over; those that ``old_vectors``, the
    ``embeddings.db`` of siftd 0.17, holds are taken from there. Whether there is something now for the index to take
    in: also what an earlier run had made, before it was cut off. None is made where the index may still have something
    that was told to be erased: the next update takes that out."""
    gained, refused = False, making.newly_refused
    making.read_anew()
    with contextlib.closing(idx_schema.open_index_ro(index_path)) as ro:
        if erased_up_to(read_index_meta(ro)) != making.as_of:
            making.stood = making.made, making.as_of, None
            return False
        docs = docs_without_vectors(ro, making.store.space, making.refused)
        making.stood = making.made, making.as_of, docs
        if docs and old_vectors is not None and old_vectors.is_file():
            take_over_vectors(ro, making, old_vectors)

        def texts_of(some: Sequence[int]) -> list[tuple[int, str]]:
            """Read whole, so that nobody waits for this to write."""
            ids = (json.dumps(some),)
            rows = "SELECT doc, text FROM searchidx_chunks WHERE doc IN (SELECT value FROM json_each(?))"
            return [(doc, text) for doc, text in ro.execute(rows, ids).fetchall()]

        making.expect((text for _, text in texts_of(some)) for some in itertools.batched(docs, 64))
        for some in itertools.batched(docs, 64):
            said = texts_of(some)
            making.make(text for _, text in said)
            lacks = set(making.store.missing(text for _, text in said))
            gained |= not {doc for doc, _ in said} <= {doc for doc, text in said if text in lacks}
            if making.over:
                break
    return gained or making.newly_refused > refused  # which the index notes


def _old_ids_of(conn: sqlite3.Connection, account: _AccountUpdate, plan: _IncPlan, ref: str) -> tuple[str, ...]:
    """The ids a session had in ``siftd.db``. The index has them, but where a source that said one is not there any
    more they are what the vault says now; with ``siftd.db`` itself beside it, the plan has seen to it that none went.
    The other alias there is, the id a session has on its account's own machines, comes with its fold."""
    said = set(plan.old_names[ref].ids) if ref in plan.old_names else set()
    if account.has_legacy or ref not in plan.read_again:
        rows = conn.execute(
            "SELECT alias FROM session_aliases WHERE session_id = ?", (session_id(ref, account=account.name),)
        )
        said.update(alias for (alias,) in rows if alias != session_id(ref))
    return tuple(sorted(said))


def _old_places(conn: sqlite3.Connection, account: _AccountUpdate, plan: _IncPlan) -> dict[str, OldPlace] | None:
    """The git remote and the branch that each conversation of the plan had in ``siftd.db``, or None when only a full
    rebuild can say. The index has them, but does not say whether they are from ``siftd.db`` itself, which has the
    first word, or from what was imported."""
    places: dict[str, OldPlace] = {}
    here = normalize_device(account.server)
    for ref in (*(folded.canonical_ref for _, folded in plan.to_upsert), *plan.to_name):
        at = (session_id(ref, account=account.name),)
        row = conn.execute("SELECT old_remote, old_branch FROM sessions WHERE id = ?", at).fetchone()
        had = OldPlace(*row) if row is not None else OldPlace()
        now = plan.old_names[ref].place(here) if ref in plan.old_names else OldPlace()
        if row is None and account.has_legacy and ref in plan.named_before:
            return None  # It was hidden, as something of it was erased, and siftd.db may have known more of it.
        if row is None or not account.has_legacy:
            places[ref] = now
        elif ref not in plan.renamed:
            places[ref] = had
        elif ref in plan.named_before and had.or_else(now) != now:
            return None
        else:
            places[ref] = had.or_else(now)
    return places


def _collect_phase2_ops(
    conn: sqlite3.Connection, account: _AccountUpdate, plan: _IncPlan
) -> tuple[list[_DeleteOp], list[_UpsertOp], list[str], set[str]]:
    """What goes, what comes, the conversations that stay as they are, as the index has a better copy that no server for
    some projects gave, and the folders that those which go or come were or are in."""
    deletes: list[_DeleteOp] = []
    upserts: list[_UpsertOp] = []
    stay: list[str] = []
    touched_ws: set[str] = set()

    for cref in (*plan.to_delete, *(ref for ref, _ in plan.to_leave_out)):
        row = conn.execute(
            "SELECT id, workspace_id, harness, external_id, sid FROM sessions WHERE id = ?",
            (session_id(cref, account=account.name),),
        ).fetchone()
        if row is None:
            continue
        sid = str(row["id"])
        wid = str(row["workspace_id"]) if row["workspace_id"] is not None else None
        deletes.append(_DeleteOp(sid, wid, str(row["harness"]), str(row["external_id"]), str(row["sid"])))
        if wid is not None:
            touched_ws.add(wid)

    for rank, folded in plan.to_upsert:
        row = conn.execute(
            "SELECT id, source_kind, source_device, source_ref, received, workspace_id, harness, external_id, sid, "
            "started_at, ended_at FROM sessions WHERE id = ?",
            (folded.session_id,),
        ).fetchone()
        if row is not None and not _existing_row_is_stale(row, folded.canonical_ref, plan):
            ev_cnt = (
                int(conn.execute("SELECT COUNT(*) FROM events WHERE session_id = ?", (row["id"],)).fetchone()[0])
                if str(row["source_kind"]) != "legacy"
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
                received=row["received"],
            )
            if not should_replace_existing(rank, existing_rank):
                stay += [folded.canonical_ref] if row["received"] is None else []
                continue
        old_ws_id = str(row["workspace_id"]) if (row is not None and row["workspace_id"] is not None) else None
        upserts.append(
            _UpsertOp(
                folded=folded,
                existed=row is not None,
                old_ws_id=old_ws_id,
                old_harness=str(row["harness"]) if row is not None else None,
                old_ext=str(row["external_id"]) if row is not None else None,
                old_sid_val=str(row["sid"]) if row is not None else None,
                old_ids=_old_ids_of(conn, account, plan, folded.canonical_ref),
            )
        )
        if old_ws_id is not None:
            touched_ws.add(old_ws_id)
        if (ws := folded.workspace) is not None:
            touched_ws.add(str(ws["id"]))

    return deletes, upserts, stay, touched_ws


def _unsaid_after(
    conn: sqlite3.Connection, account: _AccountUpdate, plan: _IncPlan, upserts: Sequence[_UpsertOp]
) -> dict[str, Unsaid]:
    """An account's conversations with nothing in them once ``plan`` is carried out; read before it is."""
    after = {ref: u for ref, u in account.unsaid.items() if ref not in plan.to_delete}
    for u in upserts:
        if u.folded.nothing_in:
            after[u.folded.canonical_ref] = Unsaid(u.folded.nothing_in, bool(u.old_ids), True)
        else:
            after.pop(u.folded.canonical_ref, None)
    for ref, why in plan.to_leave_out:
        was = account.unsaid.get(ref)
        still = was is not None and was.legacy and (account.has_legacy or ref not in plan.read_again)
        after[ref] = Unsaid(why, bool(_old_ids_of(conn, account, plan, ref)) or still, False)
    return after


def _resolve_affected_lineage(
    conn: sqlite3.Connection, account: str | None, deletes: Sequence[_DeleteOp], upserts: Sequence[_UpsertOp]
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
    # CROSS JOIN: from the account's own sessions to their links. By itself SQLite would begin at the links without a
    # parent, which are everybody's.
    unresolved: list[tuple[str, str, str]] = []
    for sid, parent_external_id, harness, found in conn.execute(
        "SELECT l.session_id, l.parent_external_id, s.harness, l.parent_session_id FROM sessions s "
        "CROSS JOIN session_links l ON l.session_id = s.id "
        "WHERE s.owner IS ? AND s.harness IN (SELECT value FROM json_each(?)) "
        "AND (l.parent_session_id IS NULL OR l.parent_external_id IN (SELECT value FROM json_each(?)))",
        (account, json.dumps(sorted(touched_harnesses)), json.dumps(sorted(touched_ext_and_sid))),
    ):
        if parent_external_id in touched_ext_and_sid:
            affected.add(str(sid))
        elif found is None:
            unresolved.append((str(sid), str(parent_external_id), str(harness)))
    affected |= match_unresolved_children(
        unresolved,
        [
            SessionIdentity(
                session_id=u.folded.session_id,
                harness=str(u.folded.catalog["harness"]),
                external_id=str(u.folded.catalog["external_id"]),
                sid=str(u.folded.catalog["sid"]),
            )
            for u in upserts
        ],
    )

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
            "WHERE owner IS ? AND harness = ? AND external_id IN (SELECT value FROM json_each(?))",
            (account, harness, json.dumps(sorted(exts))),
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
            "WHERE owner IS ? AND canonical_ref IN (SELECT value FROM json_each(?))",
            (account, json.dumps(sorted(cand_refs))),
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


def _apply_account(
    conn: sqlite3.Connection, search_idx: SearchIndex, account: _AccountUpdate, step: Step
) -> bool | None:
    """Carry out an account's plan, all but its projects and tags; whether a session changed. None when only a full
    rebuild can say what git remote or branch ``siftd.db`` had for one."""
    plan = account.plan
    assert plan is not None
    deletes, upserts, stay, touched_ws = _collect_phase2_ops(conn, account, plan)
    others = {ref: said for ref, said in plan.old_names.items() if ref not in stay}
    plan = replace(plan, old_names=others | {ref: plan.own_old_names[ref] for ref in stay if ref in plan.own_old_names})
    if (old_places := _old_places(conn, account, plan)) is None:
        return None

    conn.executemany(
        "DELETE FROM source_ledger WHERE owner IS ? AND device = ? AND source = ?",
        [(account.name, *split_source_key(key)) for key in sorted(plan.changed_keys | plan.removed_keys)],
    )
    insert_many(conn, "source_ledger", plan.ledger)

    unsaid = _unsaid_after(conn, account, plan, upserts)
    derived: dict[str, list[str]] = {str(k): [str(t) for t in v] for k, v in account.state["derived"].items()}

    def call(ref: str, sid: str, *, ids: Iterable[str], own_tags: Iterable[str]) -> None:
        """Have a conversation go by what ``siftd.db`` knew it by."""
        if any(old_places[ref]):
            conn.execute("UPDATE sessions SET old_remote = ?, old_branch = ? WHERE id = ?", (*old_places[ref], sid))
        if alias_rows := filter_aliases(((alias, sid) for alias in ids), {sid}):
            conn.executemany("INSERT OR IGNORE INTO session_aliases (alias, session_id) VALUES (?, ?)", alias_rows)
        old = plan.old_names.get(ref)
        if tags := {*own_tags, *(old.tags if old is not None else ())}:
            derived[sid] = sorted(tags)
        else:
            derived.pop(sid, None)

    for d in deletes:
        conn.execute("DELETE FROM sessions WHERE id = ?", (d.sid,))
        search_idx.delete(d.sid)
        derived.pop(d.sid, None)

    for u in each(upserts, step, "writing the index", of=len(upserts)):
        f = u.folded
        if (ws := f.workspace) is not None:
            insert_workspace(conn, ws)
        if u.existed:
            conn.execute("DELETE FROM sessions WHERE id = ?", (f.session_id,))
        insert_folded_session(conn, f)
        call(f.canonical_ref, f.session_id, ids=u.old_ids, own_tags=f.derived_tags)
        search_idx.put(f.session_id, f.search_units, f.search_chunks)

    for ref in (*plan.to_name, *stay):  # also of one that stays, siftd.db may have said something more
        sid = session_id(ref, account=account.name)
        if conn.execute("SELECT 1 FROM sessions WHERE id = ?", (sid,)).fetchone() is not None:
            call(ref, sid, ids=_old_ids_of(conn, account, plan, ref), own_tags=derived.get(sid, ()))

    refresh_workspaces(conn, account.name, touched_ws)
    _resolve_affected_lineage(conn, account.name, deletes, upserts)

    account.unsaid, account.derived = unsaid, derived
    account.record = encode_inc_state(
        sources=plan.new_sources,
        derived=derived,
        legacy_derived=account.state["legacy_derived"],
        legacy_tags=account.state["legacy_tags"],
        unsaid=unsaid,
    )
    return bool(deletes or upserts)


def _take_out(conn: sqlite3.Connection, search_idx: SearchIndex, account: str) -> bool:
    """Take every row of ``account`` out, all but its record; whether it had a session."""
    sids = [str(sid) for (sid,) in conn.execute("SELECT id FROM sessions WHERE owner = ?", (account,))]
    for sid in sids:
        search_idx.delete(sid)
    conn.execute("DELETE FROM sessions WHERE owner = ?", (account,))
    conn.execute("DELETE FROM workspaces WHERE owner = ?", (account,))
    conn.execute("DELETE FROM source_ledger WHERE owner = ?", (account,))
    conn.execute("DELETE FROM project_lines WHERE owner = ?", (account,))
    return bool(sids)


def _apply_phase2_incremental(
    conn: sqlite3.Connection,
    *,
    accounts: Sequence[_AccountUpdate],
    leaving: Sequence[str],
    left_out: Mapping[str, str],
    raw_states: Mapping[str, str],
    index_path: Path,
    vectors_dir: Path | None,
    embedder: Embedder | None,
    making: Making | None,
    build_atlas: bool,
    db_id: str,
    expected_stamp: str,
    vault_as_of: int,
    step: Step,
) -> RebuildResult | None:
    search_idx = SearchIndex(conn)
    sessions_changed = False
    for name in leaving:
        sessions_changed |= _take_out(conn, search_idx, name)
    for account in accounts:
        changed = _apply_account(conn, search_idx, account, step)
        if changed is None:
            return None
        sessions_changed |= changed
    annotations_applied = _reconcile_projects_and_tags(conn, accounts)

    records = {inc_state_key(account.name): account.record for account in accounts}
    logs = {a.name or "": (len(a.plan.new_sources), a.plan.erased) for a in accounts if a.plan and a.plan.new_sources}
    conn.executemany("DELETE FROM index_meta WHERE key = ?", [(key,) for key in raw_states.keys() - records.keys()])
    store = VectorStore(vectors_dir, embedder) if vectors_dir is not None and embedder is not None else None
    if store is not None:  # which gives each text the vector it has for it, and has none made: that was done before
        search_idx.embed_missing(store, max_texts=0)
    redraw = sessions_changed
    if build_atlas and store is not None and not redraw:
        drawn_by = conn.execute("SELECT value FROM index_meta WHERE key = ?", (ATLAS_PROJECTS,)).fetchone()
        redraw = drawn_by is None or drawn_by[0] != projects_digest(conn)
        redraw |= not (some_wait(conn, making) or drawn_of_all(conn, store.space))
    prior_atlas = load_prior_atlas(conn) if build_atlas and redraw and store is not None else None
    sessions_indexed, from_vault, from_legacy, chunks_with_vectors, atlas_status = finalize_meta_and_vectors(
        conn,
        search_idx,
        db_id=db_id,
        build_stamp=expected_stamp,
        vectors_dir=vectors_dir,
        embedder=embedder,
        build_atlas=build_atlas,
        prior_atlas=prior_atlas,
        survey=False,  # everybody's index is held for this: `update_index` makes one that is due afterwards
        vault_as_of=vault_as_of,
        update_atlas=redraw,
        extra_meta=[
            *to_remember(read_index_meta(conn), logs, left_out),
            *((key, record) for key, record in records.items() if raw_states.get(key) != record),
            *meta_of(making),
        ],
    )
    if sessions_changed and not build_atlas:
        conn.execute("DELETE FROM atlas_cache")  # not of what there is now, and may draw on what was erased
        conn.execute("DELETE FROM index_meta WHERE key = ?", (ATLAS_PROJECTS,))
    conn.commit()
    return RebuildResult(
        index_path,
        sessions_indexed,
        from_vault,
        from_legacy,
        annotations_applied,
        chunks_with_vectors,
        atlas_status,
        not_indexed=_not_indexed(accounts),
        **told_of_vectors(making, conn),
        accounts_left_out=left_out,
        not_recognized=count_not_recognized(conn),
        unread=unread_logs(conn),
    )


class _MovedOn(Exception):
    """Another run has changed the index since this one planned what to change in it."""


def _begun_anew_where_it_moved_on[Update: Callable[..., RebuildResult]](update: Update) -> Update:
    """Have ``update`` look again when another run was faster: that one leaves it little to do."""

    @functools.wraps(update)
    def until_it_stands(**inputs: Any) -> RebuildResult:
        for _ in range(_TRIES - 1):
            with contextlib.suppress(_MovedOn):
                return update(**inputs, may_begin_anew=True)
        return update(**inputs)

    return cast("Update", until_it_stands)


def _commit_phase2_under_lock(
    *,
    index_path: Path,
    accounts: Sequence[_AccountUpdate],
    leaving: Sequence[str],
    left_out: Mapping[str, str],
    raw_states: Mapping[str, str],
    vectors_dir: Path | None,
    embedder: Embedder | None,
    making: Making | None,
    build_atlas: bool,
    db_id: str,
    expected_stamp: str,
    vault_as_of: int,
    step: Step,
) -> RebuildResult | None:
    with idx_schema.index_write_lock(index_path):
        try:
            idx_schema.recover_hot_journal(index_path)
            if not index_path.is_file():
                return None
            conn = idx_schema.open_index_rw(index_path, ensure_schema=False)
        except (sqlite3.DatabaseError, OSError) as exc:
            _raise_unless_of_the_index(exc)
            return None
        try:
            ver_now = idx_schema.read_schema_version(conn)
            if ver_now != idx_schema.INDEX_SCHEMA_VERSION:
                return None
            meta_now = read_index_meta(conn)
            if meta_now.get("fold_version") != str(FOLD_VERSION) or meta_now.get("build_stamp") != expected_stamp:
                return None
            if raw_inc_states(meta_now) != raw_states:
                raise _MovedOn
            result = _apply_phase2_incremental(
                conn,
                accounts=accounts,
                leaving=leaving,
                left_out=left_out,
                raw_states=raw_states,
                index_path=index_path,
                vectors_dir=vectors_dir,
                embedder=embedder,
                making=making,
                build_atlas=build_atlas,
                db_id=db_id,
                expected_stamp=expected_stamp,
                vault_as_of=vault_as_of,
                step=step,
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


def _open_accounts(
    states: Mapping[str | None, Mapping[str, Any]],
    left_out: dict[str, str],
    *,
    own: StoreDirs,
    accounts_dir: Path | None,
    legacy_db: Path | None,
    server: str,
    before: Mapping[str, AbstractSet[str]],
) -> list[_AccountUpdate]:
    """This machine's own store, the accounts with a folder, and those only ``siftd.db`` names, each looked over. One
    that cannot be read is put with those ``left_out``."""
    folders = set(list_accounts(accounts_dir)[0]) if accounts_dir is not None else set()
    if legacy_db is None or not legacy_db.is_file():
        in_legacy: frozenset[str | None] = frozenset()
    elif accounts_dir is None:
        in_legacy = frozenset({None})
    else:
        in_legacy = legacy_reader.read_legacy_accounts(legacy_db)
    named = sorted(name for name in folders | in_legacy if name is not None and name not in left_out)
    accounts: list[_AccountUpdate] = []
    for name in (None, *named):
        try:
            account = _AccountUpdate(
                name=name,
                dirs=store_dirs(name, own=own, accounts_dir=accounts_dir),
                state=states.get(name) or no_inc_state(),
                new=name not in states,
                has_legacy=name in in_legacy,
                server=server,
                kept_out=before.get(name or "", frozenset()),
            )
            account.scan()
        except UnreadableAccount as exc:
            left_out[exc.account] = exc.why
        else:
            accounts.append(account)
    return accounts


def go_on(result: RebuildResult, making: Making | None, **inputs: Any) -> RebuildResult:
    """Do what a run, whose ``result`` and ``inputs`` these are, has left for when its index stands: have the vectors
    made that it lacks, a portion at a time, and then a new survey of the atlas where one is due.

    An update gives the index each portion, and takes in what is new meanwhile. When this is cut off the next run goes
    on from there; so it does after trouble, which ends this one. An index that is busy just then gets this portion with
    the one after it. Where only a whole index made anew would do, this ends too: the run has had its own by now, so so
    much came in since that somebody else is at it, or the next run will be. Two at once would take twice the disk.
    """
    inputs.pop("over_newer", None)
    while making is not None and making.why is None and result.without_vectors:
        made, stood, logs_read = making.made, making.stood, result.logs_read
        try:
            result = _with_a_portion(making=making, **inputs)
        except IndexBusyError:
            if making.made == made or making.why is not None:
                raise
            continue
        except idx_rebuild.Overtaken:
            return result
        result = replace(result, logs_read=logs_read + result.logs_read)
        if making.stood == stood:
            break  # the portion before this one got nowhere, and nobody says why
    if inputs.get("vectors_dir") is None or inputs.get("embedder") is None or not inputs.get("build_atlas", True):
        return result
    inputs.get("step", nobody)("drawing the atlas", 0, 0)
    return replace(result, atlas_status=make_due_survey(inputs["index_path"]) or result.atlas_status)


def _with_a_portion(*, making: Making, **inputs: Any) -> RebuildResult:
    """Have a portion of the vectors made that the index lacks, and the index brought up to date with that. Only the
    vectors say how far they are: the update between two portions is short."""
    making.begin(making.PORTION, in_turn=True)
    gives = _make_what_waits(inputs["index_path"], making, inputs.get("legacy_vectors"))
    inputs |= {"step": nobody, "on_whole": None, "anew": idx_rebuild.overtaken}
    return update_index(**inputs, survey=False, making=making, gives=gives)


@idx_rebuild.then_what_takes_long
@idx_rebuild.forgets_what_was_erased
@without_unreadable_accounts
@_begun_anew_where_it_moved_on
def update_index(
    *,
    index_path: Path,
    vault_dir: Path | None = None,
    annotations_dir: Path | None = None,
    legacy_db: Path | None = None,
    legacy_vectors: Path | None = None,
    vectors_dir: Path | None = None,
    embedder: Embedder | None = None,
    embed_new: bool = True,
    accounts_dir: Path | None = None,
    device: str | None = None,
    leave_out: Mapping[str, str] | None = None,
    build_atlas: bool = True,
    survey: bool = True,
    on_whole: Callable[[WholeReason], None] | None = None,
    stands_at: Path | None = None,
    anew: Callable[..., RebuildResult] | None = None,
    making: Making | None = None,
    gives: bool = False,
    may_begin_anew: bool = False,
    step: Step = nobody,
) -> RebuildResult:
    """Incrementally update ``index_path`` in place, falling back to full rebuild on global invalidation.

    It takes what :func:`siftd.index.rebuild.rebuild_index` takes, and what it leaves equals what that would make.
    Where a store is gone that the index was made from, it changes nothing: see :func:`require_stores`. Nor does it
    where a newer siftd made the index in its own form: :class:`NewerIndexError`.

    What is new is there to list and to search by words when others can read the index again, and by meaning, unless it
    is so much that its vectors take long. ``survey``: go on after that with what takes long (:func:`go_on`): these
    vectors, hours for a whole archive, and a new survey of the atlas where one is due, over a minute at 20,000
    conversations; or leave them to the next update that does, and the survey also to :func:`make_due_survey`.

    Without ``embed_new`` no text is embedded: what is new is found by its words alone, until a run embeds what waits.
    So it is where vectors cannot be had, and ``vectors_stopped`` says why. The index is nobody's while they are made.
    ``making`` makes them and counts them, for all that belongs to one run; with ``gives`` the store has some now that
    the index lacks. Neither is the caller's to say.

    ``on_whole``: told, before a rebuild begins, why there is one where only this can say (:data:`WholeReason`).

    A rebuild brings the index it has staged up to date with it: ``stands_at`` is where that is to stand, and ``anew``
    is what makes the whole index instead of :func:`siftd.index.rebuild.rebuild_index`.

    Several may run at once, and none waits for another. One that finds the index changed when it is to write begins
    anew (``may_begin_anew``, which is not the caller's to say), and makes the whole index only when others are faster
    each time.

    ``step``: told how far it is.
    """

    def _fallback() -> RebuildResult:
        return (anew or idx_rebuild.rebuild_index)(
            index_path=index_path,
            vault_dir=vault_dir,
            annotations_dir=annotations_dir,
            legacy_db=legacy_db,
            legacy_vectors=legacy_vectors,
            vectors_dir=vectors_dir,
            embedder=embedder,
            embed_new=embed_new,
            accounts_dir=accounts_dir,
            device=device,
            leave_out=left_out,
            build_atlas=build_atlas,
            survey=False,
            still_there=still_there,
            making=making,
            step=step,
        )

    def still_there() -> None:
        require_stores(
            stands_at or index_path,  # what a rebuild has staged may be from one that was put away since
            vault_dir=vault_dir,
            annotations_dir=annotations_dir,
            accounts_dir=accounts_as_named,
            legacy_db=legacy_db,
        )

    left_out = dict(leave_out or {})
    accounts_as_named = accounts_dir
    if accounts_dir is not None and not is_there(accounts_dir):
        accounts_dir = None
    pricing_entries = load_pricing_reference()
    expected_stamp = compute_build_stamp(
        pricing_entries=pricing_entries,
        legacy_watermark=legacy_reader.read_legacy_watermark(legacy_db),
        vault_dir=vault_dir,
        accounts_dir=accounts_dir,
        vectors_dir=vectors_dir,
        embedder=embedder,
    )

    # Phase 0 (no lock): check schema, fold version, build stamp, and inc_state.
    # On hot rollback journal, recover under index_write_lock and re-read before releasing so we
    # continue incrementally when the recovered index is valid instead of falling back to full rebuild.
    status0, loaded = _read_index_meta_ro(index_path)
    if status0 == "hot_journal":
        with idx_schema.index_write_lock(index_path):
            try:
                idx_schema.recover_hot_journal(index_path)
            except (sqlite3.DatabaseError, OSError) as exc:
                _raise_unless_of_the_index(exc)
                status0, loaded = "unavailable", None
            else:
                status0, loaded = _read_index_meta_ro(index_path)
    still_there()
    if status0 != "ok" or loaded is None:
        return _fallback()
    ver0, meta0 = loaded
    states, today = parse_inc_states(meta0), datetime.now(UTC).date().isoformat()
    if (
        ver0 != idx_schema.INDEX_SCHEMA_VERSION
        or meta0.get("fold_version") != str(FOLD_VERSION)
        or meta0.get("build_stamp") != expected_stamp
        or states is None
    ):
        if newer := newer_index(meta0, expected_stamp):
            raise newer
        if on_whole and ver0 == idx_schema.INDEX_SCHEMA_VERSION and meta0.get("fold_version") == str(FOLD_VERSION):
            with contextlib.suppress(ValueError, AttributeError):  # a stamp that cannot be read says nothing
                if why := made_otherwise(meta0.get("build_stamp", ""), expected_stamp):
                    on_whole(why)
        return _fallback()
    left_out = lost_accounts(had_logs(meta0), accounts_dir) | left_out
    for state in states.values():
        state["sources"] = with_retries_due(state["sources"], today)

    # Phase 1 (no lock, no SQL on the index): scan every vault's fingerprints, check fast no-op, decode changed
    # sources, embed what they say where that is soon done.
    vault_as_of = last_kept(vault_dir)
    if making is not None:
        making.read_anew()
    try:
        accounts = _open_accounts(
            states,
            left_out,
            own=StoreDirs(vault_dir, annotations_dir),
            accounts_dir=accounts_dir,
            legacy_db=legacy_db,
            server=device if device is not None else device_name(),
            before=kept_out(meta0),
        )
    except VaultError:
        return _fallback()  # this machine's own vault: a rebuild says what is wrong with it
    still_there()
    db_id = hashlib.sha256(str((stands_at or index_path).resolve()).encode("utf-8")).hexdigest()
    leaving = sorted(name for name in states.keys() - {account.name for account in accounts} if name is not None)
    if making is not None:
        making.refused |= refused_texts(meta0)
    stands = (
        meta0.get("db_id") == db_id
        and not leaving
        and all(account.stands() and not account.new for account in accounts)
    )
    if stands and not gives:
        noop = _fast_noop_result(
            index_path,
            accounts,
            left_out,
            vectors_dir=vectors_dir,
            embedder=embedder,
            making=making,
            build_atlas=build_atlas,
        )
        if noop is not None:
            return noop

    to_read = [key for account in accounts for key in account.to_read()]
    pricing = PricingTable(pricing_entries)
    del pricing_entries
    try:
        _require_few(to_read)
        with idx_schema.run_folder(index_path) as folder, LogReader(folder, step) as reader:
            in_place = all(account.make_plan(reader, pricing, today=today) for account in accounts)
    except _TooMuch:
        in_place = False
        if on_whole:
            on_whole("many-logs")
    if not in_place:
        for account in accounts:
            account.plan = None  # A rebuild is not to hold what was read as well.
        return _fallback()
    if making is not None:
        making.begin(making.LONG)
        for account in accounts:
            assert account.plan is not None
            _make_for_plan(index_path, making, account.plan)

    # Phase 2 (under index_write_lock): re-verify, apply in-place RW transaction, or fall back outside lock.
    try:
        result = _commit_phase2_under_lock(
            index_path=index_path,
            accounts=accounts,
            leaving=leaving,
            left_out=left_out,
            raw_states=raw_inc_states(meta0),
            vectors_dir=vectors_dir,
            embedder=embedder,
            making=making,
            build_atlas=build_atlas,
            db_id=db_id,
            expected_stamp=expected_stamp,
            vault_as_of=vault_as_of,
            step=step,
        )
    except _MovedOn:
        if may_begin_anew:
            raise
        result = None
    if result is None:
        return _fallback()
    return replace(result, logs_read=len(to_read))
