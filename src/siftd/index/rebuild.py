"""Full staged index rebuild driver and shared staging/finalization SQL helpers.

An index is over one store of durable files, this machine's own; or, on a server that several people push to, over
that and every account's. Each account is read, judged and written by itself (:class:`AccountBuild`): which of two
copies of a session wins, what an erasure reaches, which tag event is last, what a folder's project is called and who
a session's parent is are asked among that account's files and rows alone. Two accounts meet in the search tables, the
vectors and the atlas, and nowhere else.

A log that cannot be read is left out by itself (:mod:`siftd.index.reading`), and a row of ``source_ledger`` says so.
If something was erased from it, no other copy of its conversation stands in for it, nor what ``siftd.db`` has.
What an account says of all its logs is another matter: its tags, what it erased, which logs there are. If that cannot
be read, the account is left out whole, also what ``siftd.db`` holds of it: what it erased could come back, and half of
it would look like all there is. Everybody else's rows are as if its folder were not there, and :class:`RebuildResult`
says which were left out and why. It is back at the first ingest after its folder is mended. This machine's own store
has nobody beside it to spare, and raises.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import itertools
import json
import sqlite3
from collections.abc import Callable, Collection, Container, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, cast

import numpy as np
from ftsvec import Chunk, Embedder, EmbedderUnavailable, Role, SchemaMismatch, Unit, VectorStore
from ftsvec import Index as SearchIndex
from ftsvec.keys import chunk_key
from rawcask import normalize_device

from siftd.annotations import AnnotationEvent, read_annotations
from siftd.capture.vault import conversation_named, erasures_told, has_logs, last_kept
from siftd.config import device_name
from siftd.ids import canonical_sid, imported_ref, session_id, session_ref, session_with_agents, tag_from_old
from siftd.index import schema as idx_schema
from siftd.index._atlas import PriorAtlas, build_atlas_cache, load_prior_atlas
from siftd.index._db import (
    MADE_BY,
    IndexBusyError,
    IndexUnavailableError,
    file_identity,
    is_sqlite_busy,
    leave_a_newer,
    read_index_meta,
    ro_connection,
)
from siftd.index._query_stats import UnreadLog, unread_logs
from siftd.index._rules import safe_utc_z
from siftd.index.changes import (
    OldNames,
    OldPlace,
    SessionRank,
    SourceEntry,
    Unsaid,
    count_unsaid,
    decode_source_entry,
    encode_inc_state,
    expand_erasures,
    filter_aliases,
    inc_state_key,
    join_old_names,
    old_names_erased,
    parse_inc_state,
    rank_for_folded,
    raw_inc_states,
    should_replace_existing,
    split_source_key,
)
from siftd.index.embedder import EmbedderConfigError, ErasedMeanwhile, Making
from siftd.index.fingerprints import (
    ErasedFrom,
    UnreadableAccount,
    VaultScan,
    compute_build_stamp,
    cut_in,
    fold_old_conversation,
    reading,
    scan_account,
    scan_vault_fingerprints,
    something_erased,
    with_text,
)
from siftd.index.folds import FoldedSession
from siftd.index.ledger import is_news
from siftd.index.lineage import LinkRow, SessionIdentity, build_identity_lookup, resolve_session_links
from siftd.index.placing import place_sessions, tags_of_projects
from siftd.index.projects import Said
from siftd.index.reading import LogReader
from siftd.index.schema import insert_folded_session, insert_many, insert_workspace, refresh_workspaces
from siftd.index.stamp import FOLD_VERSION, canonical_json
from siftd.index.tags import (
    SessionTagTarget,
    TagRow,
    compute_desired_tags,
    count_user_tags,
    events_to_legacy_tags,
    fold_tag_events,
    person_tagged,
)
from siftd.legacy import reader as legacy_reader
from siftd.paths import account_dirs, is_there, list_accounts
from siftd.pricing import PricingTable, load_pricing_reference
from siftd.progress import Step, each, nobody

if TYPE_CHECKING:
    from siftd.legacy.reader import LegacySession, LegacyVectors

_COMMIT_EVERY = 256
_TIMES_ANEW = 3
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
)


@dataclass(frozen=True)
class RebuildResult:
    """Summary returned by :func:`rebuild_index` and :func:`siftd.index.update.update_index`.

    ``chunks_with_vectors`` counts the index's chunks that have a vector, whoever made it and when. The ``vectors_*``
    fields count texts whose vector this run took from the old release, or had the embedder make.
    """

    index_path: Path
    sessions_indexed: int
    from_vault: int  # from a harness's log, or rows of siftd.db that `siftd db import` put there
    from_legacy: int  # from siftd.db itself
    annotations_applied: int
    chunks_with_vectors: int = 0
    atlas_status: str = "no_index"
    #: Conversations with nothing in them, which are not indexed, by why (`_rules.nothing_said`).
    not_indexed: Mapping[str, int] = field(default_factory=dict)
    vectors_taken_over: int = 0  # from the old release's embeddings.db
    vectors_embedded: int = 0
    old_vectors_note: str | None = None  # why embeddings.db gave none, or not all it holds
    vectors_stopped: str | None = None  # why this run could not have all vectors made that the index lacks
    texts_refused: int = 0  # and got no vector, as they are; each is counted once
    without_vectors: int = 0  # the conversations that search by meaning does not find, where this run makes vectors
    #: The accounts that could not be read whole, each with one line of why. Nothing of theirs is in the index.
    accounts_left_out: Mapping[str, str] = field(default_factory=dict)
    #: Records in the index's logs that are of a kind harnesslog does not know (:func:`siftd.index.ledger.is_news`).
    not_recognized: int = 0
    #: The logs that could not be read. Nothing of theirs is in the index.
    unread: tuple[UnreadLog, ...] = ()
    #: The logs that were read for it: those that are new or have changed, or all for a whole index.
    logs_read: int = 0


def without_unreadable_accounts[Make: Callable[..., RebuildResult]](make: Make) -> Make:
    """Have ``make``, which takes a ``leave_out``, begin again without an account that turns out unreadable on the way.

    Nearly all damage shows when an account is looked over, before anything of it is read. The rest, in a file that
    changed meanwhile, is rare, and beginning again leaves nothing behind of what was read of the account.
    """

    @functools.wraps(make)
    def whole(*, leave_out: Mapping[str, str] | None = None, **inputs: Any) -> RebuildResult:
        left_out = dict(leave_out or {})
        while True:
            try:
                return make(**inputs, leave_out=left_out)
            except UnreadableAccount as exc:
                if exc.account in left_out:
                    raise
                left_out[exc.account] = exc.why

    return cast("Make", whole)


class Overtaken(Exception):
    """While an index was made, somebody finished another that knows what this one does not, and an update cannot tell
    it: this one may not take its place."""


def overtaken(**_inputs: Any) -> RebuildResult:
    """For an update that is not to make the whole index where it cannot do its own part in place."""
    raise Overtaken


def anew_when_overtaken[Make: Callable[..., RebuildResult]](make: Make) -> Make:
    """Have ``make`` begin again when it was :class:`Overtaken`. That takes long and seldom happens, so it ends after a
    few times: the index that stands is a whole one and newer, or nobody would have been overtaken."""

    @functools.wraps(make)
    def whole(**inputs: Any) -> RebuildResult:
        for _ in range(_TIMES_ANEW):
            with contextlib.suppress(Overtaken):
                return make(**inputs)
        raise IndexBusyError("the index was changed each time it had been made anew, and stands as it was left")

    return cast("Make", whole)


def then_what_takes_long[Make: Callable[..., RebuildResult]](make: Make) -> Make:
    """Have ``make`` followed, where the caller says ``survey``, by what takes long and what nobody is to wait for who
    only wants to list, read or search by words (:func:`siftd.index.update.go_on`). One :class:`Making` counts all
    that is made for it. Who hands one on, as a rebuild does that an update falls back on, goes on itself."""

    @functools.wraps(make)
    def whole(*, survey: bool = True, making: Making | None = None, **inputs: Any) -> RebuildResult:
        vectors_dir, embedder = inputs.get("vectors_dir"), inputs.get("embedder")
        if making is None and inputs.get("embed_new", True) and vectors_dir is not None and embedder is not None:
            vaults = inputs.get("vault_dir"), inputs.get("accounts_dir"), inputs.get("leave_out")
            making = Making(
                VectorStore(vectors_dir, embedder),
                told=functools.partial(told_to_erase, *vaults),
                held=functools.partial(idx_schema.index_write_lock, inputs["index_path"]),
                step=inputs.get("step", nobody),
            )
        result = make(**inputs, making=making)
        if not survey:
            return result
        from siftd.index.update import go_on  # It falls back on this module.

        return go_on(result, making, **inputs)

    return cast("Make", whole)


#: The key of ``index_meta`` that says, as :func:`told_to_erase` does, of what is erased nothing is left.
ERASED_UP_TO = "erased_up_to_by_vault"


def told_to_erase(
    vault_dir: Path | None, accounts_dir: Path | None, leave_out: Container[str] | None = None
) -> dict[str, int]:
    """How many bytes each vault has of what was erased, by whose it is: this machine's own is that of "". One that is
    not there is not named, as nobody can say what was erased from it, and nor are the accounts to ``leave_out``.
    Raises ``OSError`` where one cannot be looked into."""
    vaults = {"": vault_dir} if vault_dir is not None else {}
    if accounts_dir is not None:
        accounts = (account for account in list_accounts(accounts_dir)[0] if account not in (leave_out or ()))
        vaults |= {account: account_dirs(accounts_dir, account)[0] for account in accounts}
    return {whose: told for whose, vault in vaults.items() if (told := erasures_told(vault)) is not None}


def may_be_left(noted: Mapping[str, int], told: Mapping[str, int]) -> bool:
    """Whether something is ``told`` to be erased that an index has not ``noted`` as gone."""
    return any(size != noted.get(whose, 0) for whose, size in told.items())


#: The keys of ``index_meta`` that have what :func:`kept_out` and :func:`had_logs` say.
KEPT_OUT, HAD_LOGS = "kept_out", "had_logs"


def kept_out(meta: Mapping[str, str], *, over_accounts: bool = True) -> dict[str, set[str]]:
    """The conversations that something was erased from, by all that the index with this ``index_meta`` and those before
    it knew, by whose they are (as in :func:`told_to_erase`); not ``over_accounts``, all are the machine's own, as what
    siftd.db has is then. Where a vault does not say so any more, as one that is not there, no copy of such a one is
    taken in: not siftd.db's, nor what the vault has of it, for that may be captured anew."""
    if (noted := meta.get(KEPT_OUT)) is not None:
        known = {whose: {*refs} for whose, refs in json.loads(noted).items()}
    else:
        said = {whose: something_erased(expand_erasures(sources)) for whose, sources in _logs_of(meta).items()}
        known = {whose: {*erased.sure, *erased.seen} for whose, erased in said.items()}
    return known if over_accounts else {"": set[str]().union(*known.values())}


def had_logs(meta: Mapping[str, str]) -> dict[str, int]:
    """How many logs the index has, or had until they were lost (:func:`lost_accounts`, :func:`lost_vault`), of each
    who has any, by whose they are."""
    noted = json.loads(meta.get(HAD_LOGS, "{}"))
    noted = noted if isinstance(noted, dict) else dict.fromkeys(noted, 0)  # 0.18.0rc1 named accounts, and no more
    return noted | {whose: len(logs) for whose, logs in _logs_of(meta).items()}


def to_remember(
    before: Mapping[str, str],
    logs: Mapping[str, tuple[int, ErasedFrom]],
    left_out: Container[str],
) -> list[tuple[str, str]]:
    """What an index says for :func:`kept_out` and :func:`had_logs`: what the ``index_meta`` ``before`` did; and of each
    who has ``logs`` now, by whose they are, how many and what is erased by that vault. An account that has none any
    more is forgotten, but for those ``left_out``."""
    known = kept_out(before)
    had = {whose: count for whose, count in had_logs(before).items() if not whose or whose in left_out}
    for whose, (count, erased) in logs.items():
        known[whose], had[whose] = known.get(whose, set()) | erased.sure | erased.seen, count
    return [
        (KEPT_OUT, json.dumps({whose: sorted(known[whose]) for whose in sorted(known) if known[whose]})),
        (HAD_LOGS, json.dumps(had, sort_keys=True)),
    ]


def is_left_out(ref: str, source: str, *, known: Container[str], erased: Container[str]) -> bool:
    """Whether a copy of a conversation in a vault is none to show, as that is ``known`` to be :func:`kept_out`, and the
    vault says that something was erased neither of it nor of a log that is called what this ``source`` is."""
    return ref in known and ref not in erased and conversation_named(source) not in erased


class InDoubt(NamedTuple):
    """What an index keeps out though the vault does not say that something of it was erased."""

    refs: set[str]  # the conversations, also those that the vault has nothing of
    logs: dict[str, set[str]]  # the logs that it has of any of them, by the key of their source, each with these


def as_they_are(noted: Mapping[str, SourceEntry], fingerprints: Mapping[str, str]) -> dict[str, SourceEntry]:
    """What an index has ``noted`` of the logs of a vault, each with what its ``fingerprints`` are now."""
    return {
        key: SourceEntry(now, noted[key].refs if key in noted else (), erased=False)
        for key, now in with_text(fingerprints).items()
    }


def in_doubt(known: AbstractSet[str], noted: Mapping[str, SourceEntry], fingerprints: Mapping[str, str]) -> InDoubt:
    """Of the conversations ``known`` to be :func:`kept_out`, those that a vault says no such thing of, by the
    ``fingerprints`` of all its logs as they are now. An index has ``noted`` what is in most of these; one that it has
    not read is about the conversation that it is named after, and a journal about any of that session's. Whoever sends,
    copies or shows what the vault has asks here."""
    logs = as_they_are(noted, fingerprints)
    said, doubted, together = cut_in(logs), dict[str, set[str]](), dict[str | None, list[str]]()
    for ref in known:  # and the names of logs that no conversation is called by
        together.setdefault(session_with_agents(ref) if ref.startswith("session:") else None, []).append(ref)
    for key, entry in logs.items():
        named = conversation_named(source := split_source_key(key)[1])
        about = {named, *(entry.refs or together.get(named, ()))}
        if refs := {ref for ref in about if is_left_out(ref, source, known=known, erased=said)}:
            doubted[key] = refs
    return InDoubt({ref for ref in known if ref not in said}, doubted)


def noted_logs(meta: Mapping[str, str], whose: str) -> dict[str, SourceEntry]:
    """What the index with this ``index_meta`` has of each log of ``whose``, by the key of its source."""
    state = parse_inc_state(meta.get(inc_state_key(whose or None)))
    entries = state["sources"].items() if state is not None else ()
    return {key: decode_source_entry(split_source_key(key)[1], entry) for key, entry in entries}


def _logs_of(meta: Mapping[str, str]) -> dict[str, Mapping[str, Any]]:
    """What ``inc_state`` has of the logs of each who has any, by whose they are."""
    states = {key.partition(":")[2]: parse_inc_state(raw) for key, raw in raw_inc_states(meta).items()}
    return {whose: state["sources"] for whose, state in states.items() if state is not None and state["sources"]}


def with_sense(meta: dict[str, str]) -> dict[str, str]:
    """``meta``, an ``index_meta``. It raises where what that says of logs, and of what was erased, has none."""
    kept_out(meta), had_logs(meta)
    for whose in _logs_of(meta):
        noted_logs(meta, whose)
    return meta


def meta_by(index_path: Path) -> dict[str, str]:
    """What the index that stands says of itself, also one of another version, or one that somebody was killed over who
    wrote to it; nothing where there is none, or it cannot be read. Who writes to it now is not waited for."""
    for was_killed in (False, True):
        with contextlib.suppress(
            IndexUnavailableError, sqlite3.DatabaseError, LookupError, ValueError, TypeError, AttributeError
        ):
            if was_killed and Path(f"{index_path}-journal").exists():
                with idx_schema.index_write_lock(index_path):
                    idx_schema.recover_hot_journal(index_path)
            with ro_connection(index_path, any_version=True) as conn:
                return with_sense(read_index_meta(conn))
    return {}


def lost_vault(had_logs: Mapping[str, int], vault_dir: Path | None) -> str | None:
    """What to say where this machine's own vault :func:`had_logs` and has none now: ``siftd rebuild`` goes by what it
    finds, but whoever runs it need not know that a disk is not mounted."""
    count = had_logs.get("", 0)
    with contextlib.suppress(OSError):  # Who reads what is there says what cannot be read.
        if count and vault_dir is not None and not has_logs(vault_dir):
            logs = f"{count:,} log{'' if count == 1 else 's'}"
            return f"the index had {logs} from {vault_dir}, and there is nothing there now"
    return None


def lost_accounts(had_logs: Mapping[str, int], accounts_dir: Path | None) -> dict[str, str]:
    """The accounts that :func:`had_logs` and have a folder without any now, each with what to say of it. A disk may not
    be mounted there; a person who left has no folder."""
    if accounts_dir is None:
        return {}
    lost, there = dict[str, str](), list_accounts(accounts_dir)[0]
    for account in sorted(had_logs.keys() & {*there}):
        vault, _tags = account_dirs(accounts_dir, account)
        with contextlib.suppress(OSError):  # Who reads what is there says what cannot be read.
            if not has_logs(vault):
                lost[account] = f"there are no logs at {vault}, and the index had some from there"
    return lost


@dataclass(frozen=True)
class _Named:
    """Stands for whoever made the vectors of a space, of which the store wants to know nothing but the name."""

    identity: str

    def embed(self, texts: Sequence[str], role: Role) -> np.ndarray:
        raise NotImplementedError


def forgets_what_was_erased[Make: Callable[..., RebuildResult]](make: Make) -> Make:
    """Have nothing left, once ``make`` is done, of the texts that were erased before it began: not among the words
    that the search tables strike out and keep, and no vector made of such a text, whoever made it. Nor does one come
    after that: whoever makes vectors looks at what was erased, and stores them with the index held (:class:`Making`).

    The vectors are one store for this index and those before it, so what no text in this one has goes. Where that
    cannot be had now, the next update sees to it, and until then ``siftd doctor`` says so. Where nobody can say what
    was erased, all of this is done, and is not noted as done: the next update does it again.
    """

    @functools.wraps(make)
    def whole(*, stands_at: Path | None = None, **inputs: Any) -> RebuildResult:
        if stands_at is not None:  # A rebuild has it brought up to date, and comes by here itself.
            return make(stands_at=stands_at, **inputs)
        told = None
        with contextlib.suppress(OSError):
            told = told_to_erase(inputs.get("vault_dir"), inputs.get("accounts_dir"), inputs.get("leave_out"))
        result = make(**inputs)
        with contextlib.suppress(sqlite3.Error, OSError, ValueError, IndexBusyError, IndexUnavailableError):
            _forget_what_was_erased(inputs["index_path"], inputs.get("vectors_dir"), told)
        return result

    return cast("Make", whole)


def erased_up_to(meta: Mapping[str, str]) -> dict[str, int]:
    """Of what is told to be erased (:func:`told_to_erase`), that of which nothing is left in the index of ``meta``."""
    return json.loads(meta.get(ERASED_UP_TO, "{}"))


def _forget_what_was_erased(index_path: Path, vectors_dir: Path | None, told: dict[str, int] | None) -> None:
    with ro_connection(index_path) as conn:
        noted = erased_up_to(read_index_meta(conn))
    if noted == told:
        return
    with (
        idx_schema.index_write_lock(index_path),
        contextlib.closing(idx_schema.open_index_rw(index_path, ensure_schema=False)) as conn,
    ):
        if told is None or may_be_left(noted, told):
            _forget_in(conn, vectors_dir)
        if told is not None:
            conn.execute(
                "INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)", (ERASED_UP_TO, json.dumps(told))
            )
        conn.commit()


def _forget_in(conn: sqlite3.Connection, vectors_dir: Path | None) -> None:
    """Do away, in every space of vectors, with those that no text of the index ``conn`` has, and with the words that
    the search tables keep of what they no longer have."""
    index, vectors_space = SearchIndex(conn), read_index_meta(conn).get("vectors_space")
    folders = sorted(vectors_dir.iterdir()) if vectors_dir is not None and is_there(vectors_dir) else []
    for space in (path for folder in folders if is_there(path := folder / "space.sqlite")):
        with contextlib.closing(idx_schema.open_index_ro(space)) as named:
            (identity,) = named.execute("SELECT value FROM meta WHERE key = 'identity'").fetchone()
        store = VectorStore(space.parent.parent, _Named(identity))
        for gone in store.holders() - {index.holder}:  # an index that was made anew since
            store.forget(gone)
        if store.compact(index) and store.space == vectors_space:
            index.embed_missing(store, max_texts=0)  # says anew which are whose, and has none made
    conn.execute("INSERT INTO searchidx_fts (searchidx_fts) VALUES ('optimize')")


def count_not_recognized(conn: sqlite3.Connection) -> int:
    """How many records the index's logs hold that are of a kind harnesslog does not know."""
    counts = conn.execute("SELECT disposition, reason, SUM(records) FROM source_ledger GROUP BY disposition, reason")
    return sum(int(records) for disposition, reason, records in counts if is_news(disposition, reason))


def unlink_sqlite_files(path: Path) -> None:
    """Remove a SQLite database file and any ``-wal``/``-shm``/``-journal`` sidecars."""
    for sidecar in (path, *(Path(f"{path}{ext}") for ext in ("-wal", "-shm", "-journal"))):
        with contextlib.suppress(FileNotFoundError):
            sidecar.unlink()


class StoreDirs(NamedTuple):
    """Where one store of durable files lies: this machine's own, or an account's on a server."""

    vault: Path | None
    annotations: Path | None


def store_dirs(account: str | None, *, own: StoreDirs, accounts_dir: Path | None) -> StoreDirs:
    """Where the files of ``account`` lie; without one, this machine's ``own``. An account that only an old
    ``siftd.db`` names may be called what no folder can be: it has no files."""
    if account is None:
        return own
    assert accounts_dir is not None, "only an index over accounts knows one"
    with contextlib.suppress(ValueError):
        return StoreDirs(*account_dirs(accounts_dir, account))
    return StoreDirs(None, None)


def tag_events(
    account: str | None, annotations_dir: Path | None, legacy_tags: Iterable[AnnotationEvent], *, server: str
) -> list[AnnotationEvent]:
    """Everything said about ``account``'s conversations: what ``siftd.db`` holds, and the logs in its folder."""
    if annotations_dir is None:
        return list(legacy_tags)
    with reading(account, annotations_dir):
        return [*legacy_tags, *read_annotations(annotations_dir, account=account, server=server)]


def look_over(account: str | None, dirs: StoreDirs, *, server: str) -> VaultScan:
    """Read all that ``account`` keeps but what its logs say; UnreadableAccount when that cannot be read whole. A
    damaged log is among what is found, and says so."""
    tag_events(account, dirs.annotations, (), server=server)
    if account is None:
        return scan_vault_fingerprints(dirs.vault, device=server)
    return scan_account(account, *dirs, device=server)


def load_session_tag_targets(
    conn: sqlite3.Connection,
    account: str | None,
    *,
    refs: Iterable[str],
    sids: Iterable[str],
) -> dict[str, SessionTagTarget]:
    """Load ``(canonical_ref, started_at)`` only for ``account``'s sessions referenced by ``refs`` or ``sids``."""
    targets: dict[str, SessionTagTarget] = {}
    if sorted_refs := sorted(set(refs)):
        for r in conn.execute(
            "SELECT id, canonical_ref, started_at FROM sessions "
            "WHERE canonical_ref IN (SELECT value FROM json_each(?)) AND owner IS ?",
            (json.dumps(sorted_refs), account),
        ):
            targets[str(r["id"])] = SessionTagTarget(str(r["canonical_ref"]), str(r["started_at"]))
    if sorted_sids := sorted(set(sids)):
        for r in conn.execute(
            "SELECT id, canonical_ref, started_at FROM sessions WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted_sids),),
        ):
            targets[str(r["id"])] = SessionTagTarget(str(r["canonical_ref"]), str(r["started_at"]))
    return targets


def desired_tags(
    conn: sqlite3.Connection,
    account: str | None,
    events: Sequence[AnnotationEvent],
    said: Said,
    *,
    derived: Mapping[str, Iterable[str]],
    legacy_derived: Mapping[str, Iterable[str]],
) -> dict[tuple[str, str], TagRow]:
    """The rows ``session_tags`` should hold for ``account``'s sessions, by the pure tag rules. Each is in its project
    already, by what is ``said`` in the ``events``."""
    if not events and not derived and not legacy_derived:
        return {}
    folded_all, effective = fold_tag_events(events)
    of_projects = tags_of_projects(conn, account, said)
    targets = load_session_tag_targets(
        conn, account, refs=effective.keys(), sids=derived.keys() | legacy_derived.keys() | of_projects.keys()
    )
    if not targets:
        return {}
    return compute_desired_tags(
        targets,
        derived=derived,
        legacy_derived=legacy_derived,
        of_projects=of_projects,
        folded_all=folded_all,
        effective=effective,
    )


@dataclass
class AccountBuild:
    """One account as a rebuild reads it; without a ``name``, this machine's own store."""

    name: str | None
    dirs: StoreDirs
    sources: dict[str, Any] = field(default_factory=dict)  # each vault source, as inc_state keeps it
    kept_out: AbstractSet[str] = frozenset()  # what something was erased from, by the index before (:func:`kept_out`)
    erased: ErasedFrom = ErasedFrom()  # and by its vault
    ranks: dict[str, SessionRank] = field(default_factory=dict)  # of the copy indexed, by canonical ref
    nothing_in: dict[str, str] = field(default_factory=dict)  # why nothing is in one, by canonical ref
    unsaid: dict[str, Unsaid] = field(default_factory=dict)
    derived: dict[str, set[str]] = field(default_factory=dict)  # tags, by session id
    legacy_derived: dict[str, set[str]] = field(default_factory=dict)
    legacy_tags: list[AnnotationEvent] = field(default_factory=list)
    legacy_aliases: dict[str, str] = field(default_factory=dict)
    old_places: dict[str, OldPlace] = field(default_factory=dict)  # that siftd.db had, by canonical ref
    old_names: list[OldNames] = field(default_factory=list)  # what its vault has of siftd.db's
    old_names_erased: set[str] = field(default_factory=set)  # those this machine imported, by canonical ref

    def events(self, *, server: str) -> list[AnnotationEvent]:
        return tag_events(self.name, self.dirs.annotations, self.legacy_tags, server=server)

    def place(self, conn: sqlite3.Connection, *, server: str) -> tuple[list[AnnotationEvent], Said]:
        """Put its conversations in the projects they are in by what is said now, and give that back."""
        events = self.events(server=server)
        said = Said.of(events)
        place_sessions(conn, self.name, said, device=server)
        return events, said

    def let_go(self) -> None:
        """Drop what only the reading of its sources needed."""
        for held in (self.ranks, self.nothing_in, self.legacy_aliases, self.old_names):
            held.clear()
        self.old_places.clear()


class _StagingIndex:
    """Staging DB writer owning attached scratch tables; whose rows it writes is the caller's to say."""

    def __init__(self, conn: sqlite3.Connection, scratch_path: Path) -> None:
        self.conn = conn
        self.scratch_path = scratch_path
        self._pending_writes = 0
        self._scratch_attached = False
        self.conn.commit()
        self.conn.execute("ATTACH DATABASE ? AS stage_scratch", (str(scratch_path),))
        self._scratch_attached = True
        self.conn.execute("PRAGMA stage_scratch.journal_mode = OFF")
        self.conn.execute("PRAGMA stage_scratch.synchronous = OFF")
        for stmt in _STAGE_TABLES_DDL:
            self.conn.execute(stmt)
        self.conn.commit()

    def _delete(self, account: AccountBuild, session_id_val: str) -> None:
        # Relies on ON DELETE CASCADE across every child table of sessions (see schema._DDL).
        self.conn.execute("DELETE FROM sessions WHERE id = ?", (session_id_val,))
        self.conn.execute("DELETE FROM stage_scratch._stage_search WHERE session_id = ?", (session_id_val,))
        account.derived.pop(session_id_val, None)

    def drop(self, account: AccountBuild, canonical_ref: str) -> None:
        self._delete(account, account.ranks.pop(canonical_ref).session_id)
        account.nothing_in.pop(canonical_ref, None)

    def upsert(self, account: AccountBuild, folded: FoldedSession) -> bool:
        cand = rank_for_folded(folded)
        prev = account.ranks.get(folded.canonical_ref)
        if not should_replace_existing(cand, prev):
            return False
        if prev is not None:
            self._delete(account, prev.session_id)

        if (ws := folded.workspace) is not None:
            insert_workspace(self.conn, ws)

        insert_folded_session(self.conn, folded)

        units_json = json.dumps([[u.anchor, u.text] for u in folded.search_units], separators=(",", ":"))
        chunks_json = json.dumps(
            [[ch.text, list(ch.anchors), ch.kind] for ch in folded.search_chunks], separators=(",", ":")
        )
        self.conn.execute(
            "INSERT OR REPLACE INTO stage_scratch._stage_search (session_id, units_json, chunks_json) VALUES (?, ?, ?)",
            (folded.session_id, units_json, chunks_json),
        )
        account.ranks[folded.canonical_ref] = cand
        if folded.nothing_in:
            account.nothing_in[folded.canonical_ref] = folded.nothing_in
        else:
            account.nothing_in.pop(folded.canonical_ref, None)
        if folded.derived_tags:
            account.derived[folded.session_id] = set(folded.derived_tags)
        self._pending_writes += 1
        return True

    def maybe_commit(self) -> None:
        if self._pending_writes >= _COMMIT_EVERY:
            self.conn.commit()
            self._pending_writes = 0

    def commit(self) -> None:
        self.conn.commit()
        self._pending_writes = 0

    def detach_scratch(self) -> None:
        if self._scratch_attached:
            self.conn.commit()
            self.conn.execute("DETACH DATABASE stage_scratch")
            self._scratch_attached = False
        unlink_sqlite_files(self.scratch_path)


def _read_vault(
    stage: _StagingIndex,
    account: AccountBuild,
    scan: VaultScan,
    reader: LogReader,
    pricing: PricingTable,
    *,
    server: str,
    today: str,
) -> None:
    """Stream an account's captured sessions into staging, all but those of logs that cannot be read."""
    # What was imported comes first: where that is erased, only a log that was erased with it and went on is taken in.
    keys = sorted(scan.logs, key=lambda key: imported_ref(split_source_key(key)[1]) is None)
    untold, went_on, cut_of = scan.untold(), scan.went_on(), scan.cut_of()
    erased_as_imported: set[str] = set()
    # What is known of a log goes once it is read: of all of them together it is more than what is kept.
    reads = reader.read((scan.logs.pop(key) for key in keys), pricing, account=account.name, of=len(keys))
    for key, read in zip(keys, reads, strict=True):
        refs = [said.ref for said in read.old_names]
        account.old_names += read.old_names
        if read.status == "erased" and imported_ref(split_source_key(key)[1]) is not None:
            erased_as_imported.update(read.erased_refs)
        for folded in read.sessions:
            refs.append(folded.canonical_ref)
            if folded.canonical_ref not in erased_as_imported - cut_of or key in went_on:
                stage.upsert(account, folded)
            # Free before the next conversation comes in to halve per-session peak memory.
            del folded
        account.sources[key] = read.entry(split_source_key(key)[1], scan.fingerprints.pop(key), refs, today=today)
        insert_many(stage.conn, "source_ledger", read.ledger)
        stage.maybe_commit()

    expansion = expand_erasures(account.sources, went_on=went_on, cut_of=cut_of)
    if (silent := expansion.silent_refs) or expansion.erased_sources:
        doomed = [
            cref
            for cref, rank in account.ranks.items()
            if cref in silent or rank.source_ref in expansion.erased_sources
        ]
        for cref in doomed:
            stage.drop(account, cref)
    account.erased = something_erased(expansion)
    for cref in account.kept_out & account.ranks.keys():
        if is_left_out(cref, account.ranks[cref].source_ref, known=account.kept_out, erased=account.erased):
            stage.drop(account, cref)
    stage.commit()
    device = normalize_device(server)
    account.old_names_erased = old_names_erased(expansion.decoded, device=device, untold=untold, went_on=went_on)


def _read_legacy_session(
    stage: _StagingIndex, account: AccountBuild, ls: LegacySession, pricing: PricingTable, *, legacy_db: Path
) -> None:
    """Take what the old database holds of one conversation for ``account``: itself unless the account's vault holds a
    copy, a log of it or these very rows, or says that something of it was erased, or did so once; what it was called
    there, with itself or unless that was imported and erased; and the tags people gave it always. A copy that a server
    for some projects gave is none."""
    cref = session_ref(ls.harness, canonical_sid(ls.harness, ls.conversation.external_id))
    sess_id = session_id(cref, account=account.name)
    existing = account.ranks.get(cref)
    is_erased = cref in account.erased or cref in account.kept_out
    is_taken = not is_erased and (existing is None or existing.source_kind == "legacy" or existing.received)
    if is_taken or cref not in account.old_names_erased:
        if ls.legacy_id and ls.legacy_id != sess_id:
            account.legacy_aliases[ls.legacy_id] = sess_id
        if any(there := OldPlace(ls.git_remote, ls.conversation.branch)):
            had = account.old_places.get(cref, OldPlace())
            both = (min(filter(None, said), default=None) for said in zip(there, had, strict=True))
            account.old_places[cref] = OldPlace(*both)
        if ls.derived_tags:
            account.legacy_derived.setdefault(sess_id, set()).update(ls.derived_tags)
    for tag in ls.user_tags:
        at = safe_utc_z(tag.applied_at) or safe_utc_z(ls.conversation.started_at) or "1970-01-01T00:00:00Z"
        account.legacy_tags.append(AnnotationEvent(cref, tag_from_old(tag.name), "present", at, "legacy"))
    if is_taken:
        at = (None, str(legacy_db))
        stage.upsert(account, fold_old_conversation(ls, pricing, ref=cref, kind="legacy", at=at, account=account.name))


def _leave_out_unsaid(stage: _StagingIndex, account: AccountBuild, *, server: str) -> None:
    """Take an account's conversations with nothing in them out of the index, but for those a person tagged.

    Only once every source has been read: the vault speaks for a session it holds, also when it says nothing, so that
    what was erased from it does not come back out of an older copy in ``siftd.db``.
    """
    tagged = person_tagged(account.events(server=server))
    received = {ref for ref, rank in account.ranks.items() if rank.received}
    account.old_names = list(join_old_names(account.old_names, received).values())
    legacy_sids, named = frozenset(account.legacy_aliases.values()), {said.ref for said in account.old_names}
    for cref, why in sorted(account.nothing_in.items()):
        has_old_id = account.ranks[cref].session_id in legacy_sids or cref in named
        account.unsaid[cref] = Unsaid(why, has_old_id, cref in tagged)
        if cref not in tagged:
            stage.drop(account, cref)
    stage.commit()


def _resolve_lineage(conn: sqlite3.Connection, account: AccountBuild) -> None:
    raw_links = conn.execute(
        "SELECT l.rowid, l.session_id, l.kind, l.parent_external_id, s.harness "
        "FROM session_links l JOIN sessions s ON s.id = l.session_id WHERE s.owner IS ? "
        "ORDER BY l.session_id, l.rowid",
        (account.name,),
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
        for row in conn.execute(
            "SELECT id, harness, external_id, sid FROM sessions WHERE owner IS ? ORDER BY id", (account.name,)
        )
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


def _put_old_names(conn: sqlite3.Connection, account: AccountBuild, *, device: str) -> None:
    """Have each conversation found by the ids it had in ``siftd.db``, tagged as 0.17 tagged it by itself, and known by
    the git remote and the branch that were noted there."""
    aliases, places = list(account.legacy_aliases.items()), account.old_places
    for ref, said in join_old_names(account.old_names).items():
        if (rank := account.ranks.get(ref)) is not None:
            aliases += [(alias, rank.session_id) for alias in said.ids]
            places[ref] = places.get(ref, OldPlace()).or_else(said.place(device))
            if said.tags:
                account.derived.setdefault(rank.session_id, set()).update(said.tags)
    conn.executemany(
        "INSERT OR IGNORE INTO session_aliases (alias, session_id) VALUES (?, ?)",
        filter_aliases(aliases, {rank.session_id for rank in account.ranks.values()}),
    )
    conn.executemany(
        "UPDATE sessions SET old_remote = ?, old_branch = ? WHERE id = ?",
        [(*places[ref], account.ranks[ref].session_id) for ref in sorted(places.keys() & account.ranks.keys())],
    )


def _populate_search_index(conn: sqlite3.Connection, search_idx: SearchIndex, step: Step) -> None:
    (count,) = conn.execute("SELECT COUNT(*) FROM stage_scratch._stage_search").fetchone()
    cur = conn.execute(
        "SELECT session_id, units_json, chunks_json FROM stage_scratch._stage_search ORDER BY session_id"
    )
    try:
        for row in each(cur, step, "making the search index", of=count):
            sid, units_raw, chunks_raw = str(row[0]), str(row[1]), str(row[2])
            units = [Unit(anchor=a, text=t) for a, t in json.loads(units_raw)]
            chunks = [Chunk(text=t, anchors=tuple(ancs), kind=k) for t, ancs, k in json.loads(chunks_raw)]
            search_idx.put(sid, units, chunks)
    finally:
        cur.close()
    conn.commit()


def _load_prior_atlas_if_needed(
    index_path: Path, *, build_atlas: bool, vectors_dir: Path | None, embedder: Embedder | None
) -> PriorAtlas | None:
    if not (build_atlas and vectors_dir is not None and embedder is not None and index_path.is_file()):
        return None
    with contextlib.suppress(sqlite3.DatabaseError, OSError):
        ro = idx_schema.open_index_ro(index_path)
        try:
            return load_prior_atlas(ro)
        finally:
            ro.close()
    return None


def _texts_of(conn: sqlite3.Connection) -> Iterator[list[str]]:
    """The index's chunk texts, some at a time."""
    cur = conn.execute("SELECT text FROM searchidx_chunks")
    while rows := cur.fetchmany(TAKE_OVER_BATCH):
        yield [str(text) for (text,) in rows]


def docs_without_vectors(conn: sqlite3.Connection, space: str, refused: Collection[bytes] = ()) -> list[int]:
    """What the index has text of and no vectors in ``space``, a store's: as a run leaves it that is told to make none,
    or could not. Not what has a text that was ``refused``: a conversation has all of its vectors, or none."""
    rows = conn.execute(
        "SELECT d.ord FROM searchidx_docs d LEFT JOIN searchidx_vrows v ON v.doc = d.ord AND v.space = ? "
        "WHERE v.doc IS NULL AND EXISTS (SELECT 1 FROM searchidx_chunks c WHERE c.doc = d.ord) AND NOT EXISTS "
        "(SELECT 1 FROM searchidx_chunks c WHERE c.doc = d.ord AND hex(c.sha) IN (SELECT value FROM json_each(?)))",
        (space, json.dumps([key.hex().upper() for key in refused])),
    )
    return [int(doc) for (doc,) in rows]


def some_wait(conn: sqlite3.Connection, making: Making | None) -> bool:
    """Whether the index in ``conn`` has text that is still to have its vectors made, by this run or the next: not where
    none are made, or there was trouble."""
    if making is None or making.why is not None:
        return False
    return bool(docs_without_vectors(conn, making.store.space, making.refused))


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


def _check_old_vectors(old: LegacyVectors, wanted: set[bytes], making: Making) -> tuple[bool, int]:
    """Whether ``old`` has a wanted vector at all, and the damaged ones met looking for it.

    Raises LegacyVectorsError unless its vectors are those of what makes them now. The file says which model made them,
    and not where or how (:attr:`RemoteEmbedder.in_0_17`); that is checked against a sample of wanted texts from all
    over it, embedded afresh, since other weights, another pooling or another prefix under the same name give vectors
    of the same length that mean something else. The sample is stored, as the old file has it or as it was made now, so
    that nobody pays for it again.
    """
    embedder = making.store.embedder
    called = getattr(embedder, "in_0_17", embedder.identity)
    if old.identity != called:
        raise legacy_reader.LegacyVectorsError(f"its vectors are from {old.identity}, and siftd embeds with {called}")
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
    held = list(zip(texts, vectors, strict=True))
    fresh: list[tuple[list[str], np.ndarray]] = []
    try:
        for got, rows in making.in_pieces(list(dict.fromkeys(texts))):
            fresh.append((got, np.asarray(rows, dtype=np.float32)))
        _require_the_same(old, held, fresh, called)
    except BaseException:
        with contextlib.suppress(ErasedMeanwhile):
            for got, rows in fresh:
                making.keep(got, rows)
        raise
    making.taken += making.add(texts, np.stack(vectors))
    return True, damaged


def _require_the_same(
    old: LegacyVectors,
    held: Sequence[tuple[str, np.ndarray]],
    fresh: Sequence[tuple[list[str], np.ndarray]],
    called: str,
) -> None:
    now = {text: row for texts, rows in fresh for text, row in zip(texts, rows, strict=True)}
    if any(len(row) != old.dimension for row in now.values()):
        gives = next(len(row) for row in now.values() if len(row) != old.dimension)
        raise legacy_reader.LegacyVectorsError(
            f"its vectors have {old.dimension} dimensions, and {called} gives {gives}"
        )
    if not now:
        raise legacy_reader.LegacyVectorsError(f"{called} takes none of the texts that would be checked")
    cosines = np.array([row @ was / np.linalg.norm(row) for text, was in held if (row := now.get(text)) is not None])
    if other := int((~(cosines >= _SAME_VECTOR)).sum()):
        raise legacy_reader.LegacyVectorsError(
            f"{other} of the {len(cosines)} vectors checked are not what {called} gives for the same text"
        )


def take_over_vectors(conn: sqlite3.Connection, making: Making, old_path: Path) -> None:
    """Copy into the store the vectors the old release's ``embeddings.db`` holds for texts this index needs and the
    store lacks. ``making`` counts them, and has what the person should know when the file gave none or not all it
    holds.

    Only those texts: the old file also holds conversations since erased and tool summaries no index chunks. Whatever
    is not taken is left to be made. Each batch is durable once added, so an interrupted run resumes. Where nobody
    answers who could say whether the vectors are still good, none is taken and none is made: a later run asks again.
    Where something is erased meanwhile, the rest is taken once the texts were read anew.
    """
    if making.looked_at_old:
        return
    making.looked_at_old, store, before = True, making.store, making.taken
    new_store = not store.dir.exists()
    wanted = {chunk_key(text) for texts in _texts_of(conn) for text in making.lacking(texts)}
    if not wanted or not (new_store or old_path.is_file()):  # a file deleted after the upgrade is not news
        return
    damaged = 0
    try:
        with legacy_reader.open_legacy_vectors(old_path) as old:
            found, damaged = _check_old_vectors(old, wanted, making)
            if found:
                damaged = 0
                for texts, vectors, left_out in _wanted_vectors(old, wanted, old.rowids(), batch=TAKE_OVER_BATCH):
                    damaged += left_out
                    making.taken += making.add(texts, vectors) if texts else 0
    except legacy_reader.LegacyVectorsError as exc:
        taken = making.taken - before
        making.old_vectors_note = f"{f'only {taken}' if taken else 'no'} vectors were taken from {old_path}: {exc}"
    except ErasedMeanwhile:
        making.looked_at_old = False
    except (EmbedderUnavailable, EmbedderConfigError) as exc:
        making.why = str(exc)
    else:
        if damaged:
            making.old_vectors_note = f"{damaged} damaged vectors in {old_path} were left out"


def finalize_meta_and_vectors(
    conn: sqlite3.Connection,
    search_idx: SearchIndex,
    *,
    db_id: str,
    build_stamp: str,
    vectors_dir: Path | None,
    embedder: Embedder | None,
    build_atlas: bool,
    prior_atlas: PriorAtlas | None,
    survey: bool,
    vault_as_of: int,
    update_atlas: bool = True,
    extra_meta: Sequence[tuple[str, str]] = (),
) -> tuple[int, int, int, int, str]:
    """Compute index summary counters, update atlas cache, and write ``index_meta``.

    ``vault_as_of`` is when this machine's vault was last told of anything before it was read, by which
    :func:`siftd.index.query.logs_not_in` sees that the index has all of it. Its own file says nothing of that: a tag
    is written there too.

    Returns ``(sessions, from vault, from legacy, chunks with a vector, atlas status)``.
    """
    summary = conn.execute(
        "SELECT COUNT(*), "
        "COALESCE(SUM(CASE WHEN source_kind != 'legacy' THEN 1 ELSE 0 END), 0), "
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
        ("made_by", canonical_json(MADE_BY)),
        ("vault_as_of", str(vault_as_of)),
        *extra_meta,
    ]
    chunks_with_vectors, atlas_status = 0, "no_index"
    if vectors_dir is not None and embedder is not None:
        store = VectorStore(vectors_dir, embedder)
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
                    survey=survey,
                )
            else:
                atlas_status = str(atlas_row[0])
    conn.executemany("INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)", meta_rows)
    return sessions_indexed, from_vault, from_legacy, chunks_with_vectors, atlas_status


def refused_texts(meta: Mapping[str, str]) -> set[bytes]:
    """The keys of the texts that got no vector when they were asked for, as the index notes them."""
    return {bytes.fromhex(key) for key in json.loads(meta.get("vectors_refused", "[]"))}


def meta_of(making: Making | None) -> list[tuple[str, str]]:
    return [("vectors_refused", json.dumps(sorted(map(bytes.hex, making.refused))))] if making is not None else []


def told_of_vectors(making: Making | None, conn: sqlite3.Connection) -> dict[str, Any]:
    """What a :class:`RebuildResult` says of the vectors that ``making`` made for the index in ``conn``."""
    if making is None:
        return {}
    return {
        "vectors_taken_over": making.taken,
        "vectors_embedded": making.made,
        "old_vectors_note": making.old_vectors_note,
        "vectors_stopped": making.why,
        "texts_refused": making.newly_refused,
        "without_vectors": len(docs_without_vectors(conn, making.store.space, making.refused)),
    }


def _replay_annotations(conn: sqlite3.Connection, accounts: Iterable[AccountBuild], *, server: str) -> int:
    """Put every conversation in its project, and replay durable user annotations and derived tags into
    ``session_tags``; how many rows are a person's."""
    conn.execute("DELETE FROM session_tags")
    applied = 0
    for account in accounts:
        events, said = account.place(conn, server=server)
        desired = desired_tags(
            conn,
            account.name,
            events,
            said,
            derived=account.derived,
            legacy_derived=account.legacy_derived,
        )
        conn.executemany(
            "INSERT INTO session_tags (session_id, tag, source, applied_at, applied_by) VALUES (?, ?, ?, ?, ?)",
            [(sid, tag, row.source, row.applied_at, row.applied_by) for (sid, tag), row in sorted(desired.items())],
        )
        applied += count_user_tags(desired)
    return applied


def _write_inc_state(conn: sqlite3.Connection, account: AccountBuild) -> None:
    record = encode_inc_state(
        sources=account.sources,
        derived=account.derived,
        legacy_derived=account.legacy_derived,
        legacy_tags=events_to_legacy_tags(account.legacy_tags),
        unsaid=account.unsaid,
    )
    conn.execute("INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)", (inc_state_key(account.name), record))


def _what_it_knows(index_path: Path) -> object:
    """Which index stands there and what of the stores it knows. Another answer than before means that one was put in
    its place, or that it was brought up to date, also when what came in is gone again. A tag or a survey of the atlas
    changes nothing of it; only where the file does not say, any change does."""
    with contextlib.suppress(IndexBusyError, IndexUnavailableError, sqlite3.DatabaseError, SchemaMismatch):
        with ro_connection(index_path, any_version=True) as conn:
            index = SearchIndex(conn)
            if index.holder is not None:
                read = conn.execute("SELECT key, value FROM index_meta WHERE key LIKE 'inc_state%' ORDER BY key")
                return index.holder, index.generation, hashlib.sha256(repr(list(map(tuple, read))).encode()).digest()
    return file_identity(index_path)


def _swap_once_told(
    staged_conn: sqlite3.Connection,
    staged_path: Path,
    index_path: Path,
    update: Callable[[bool], RebuildResult],
    look: Callable[[], None],
) -> RebuildResult:
    """Put a staged index in the place of one that others changed while it was made: once an ``update`` of it, which
    reads the stores as they are now, has told it what they know. They go on beside that, so a second may follow; the
    last one holds the index, as long as an update of theirs would, and is told so. ``Overtaken`` where an update cannot
    tell. Each time before it takes that place, ``look`` may raise that it is not to."""
    staged_conn.commit()
    staged_conn.execute("PRAGMA journal_mode = DELETE")  # as an update finds every index
    told: list[RebuildResult] = []
    for held in (False, False, True):  # A tag counts here too: it is an update that puts it on the staged one.
        stood = file_identity(index_path)
        if not held:
            told.append(update(held))

        def last_look(_conn: sqlite3.Connection, held: bool = held, stood: object = stood) -> None:
            look()
            if held:
                told.append(update(held))
            elif file_identity(index_path) != stood:
                raise Overtaken

        try:
            idx_schema.finalize_and_swap_index(staged_conn, staged_path, index_path, on_before_swap=last_look)
            break
        except Overtaken:
            if held:
                raise
    return replace(told[-1], index_path=index_path)


@then_what_takes_long
@forgets_what_was_erased
@anew_when_overtaken
@without_unreadable_accounts
def rebuild_index(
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
    over_newer: bool = False,
    still_there: Callable[[], None] | None = None,
    making: Making | None = None,
    step: Step = nobody,
) -> RebuildResult:
    """Rebuild the disposable SQLite index from durable inputs and swap it atomically. Every log is read anew, also one
    that could not be before.

    ``legacy_vectors`` is the old release's ``embeddings.db``: what it holds for this index is taken over, not
    embedded again (:func:`take_over_vectors`). The rest is made afterwards, unless that is soon done, while the index
    stands without (:func:`then_what_takes_long`, which ``survey`` and ``making`` are for). Where a vector cannot be
    had, the next update has it made. Without ``embed_new`` no text is embedded, not even the few that this
    goes by: each has the vector that ``vectors_dir`` holds for it, or none until a run that embeds.

    When ``accounts_dir`` is there, the index is over the accounts with a folder in it and those ``legacy_db`` says a
    conversation is of; ``vault_dir`` and ``annotations_dir`` are then one store more, without a name. ``device`` is
    this machine's name, which the server's own annotation logs go by (:func:`siftd.annotations.read_annotations`).
    ``leave_out`` are accounts the caller found unreadable, each with why: they are left out as those found here are.

    It takes minutes, and nobody waits for it: updates and tags go on, and somebody may be told that what this has read
    is erased. So where the index that stands at the end knows more than the one at the beginning, this one is brought
    up to date before it takes its place (:func:`_swap_once_told`).

    An index that a newer siftd made stays as it is, and :class:`NewerIndexError` is raised, also when that was made
    meanwhile; unless a person asked for this one, ``over_newer``. ``step`` is told how far it is.

    It goes by the stores that it finds, but where the vault goes away on the way it ends. An update that hands on to
    this has it ask ``still_there`` too, which raises where a store is gone that the index was made from. What was
    erased, as far as the index that stands knows, is left out also where the vault is not there to say so
    (:func:`kept_out`).
    """
    knew = meta_by(index_path)
    known, vault_as_of = _what_it_knows(index_path), last_kept(vault_dir)  # before anything is read
    if making is not None:
        making.read_anew()
        making.refused = set()  # all is asked for anew
    pricing_entries = load_pricing_reference()
    pricing = PricingTable(pricing_entries)
    wm_before = legacy_reader.read_legacy_watermark(legacy_db)
    server = device if device is not None else device_name()
    accounts_as_named = accounts_dir
    if accounts_dir is not None and not is_there(accounts_dir):
        accounts_dir = None
    stamp = compute_build_stamp(
        pricing_entries=pricing_entries,
        legacy_watermark=wm_before,
        vault_dir=vault_dir,
        accounts_dir=accounts_dir,
        vectors_dir=vectors_dir,
        embedder=embedder,
    )
    del pricing_entries

    def look() -> None:
        if still_there is not None:
            still_there()
        if vault_as_of and vault_dir is not None:
            (vault_dir / "vault.json").stat()
        if not over_newer:
            leave_a_newer(index_path, stamp)

    look()
    db_id = hashlib.sha256(str(index_path.resolve()).encode("utf-8")).hexdigest()
    today = datetime.now(UTC).date().isoformat()
    prior_atlas = _load_prior_atlas_if_needed(
        index_path, build_atlas=build_atlas, vectors_dir=vectors_dir, embedder=embedder
    )

    before = kept_out(knew, over_accounts=accounts_dir is not None)
    left_out = lost_accounts(had_logs(knew), accounts_dir) | dict(leave_out or {})
    own = StoreDirs(vault_dir, annotations_dir)
    accounts: dict[str | None, AccountBuild] = {}
    annotations_applied = 0

    def account_of(name: str | None) -> AccountBuild:
        if name not in accounts:
            accounts[name] = AccountBuild(
                name,
                store_dirs(name, own=own, accounts_dir=accounts_dir),
                kept_out=before.get(name or "", set()),
            )
        return accounts[name]

    with (
        idx_schema.run_folder(index_path) as folder,
        contextlib.closing(idx_schema.open_staging_index(staged_path := folder / "index.db")) as staged_conn,
    ):
        stage = _StagingIndex(staged_conn, folder / "scratch.db")

        # Phase 1: stream every vault, then the legacy sessions, into staging.
        folders = list_accounts(accounts_dir)[0] if accounts_dir is not None else []
        with LogReader(folder, step) as reader:
            for name in (None, *(name for name in folders if name not in left_out)):
                try:
                    scan = look_over(name, store_dirs(name, own=own, accounts_dir=accounts_dir), server=server)
                except UnreadableAccount as exc:
                    left_out[exc.account] = exc.why
                else:
                    _read_vault(stage, account_of(name), scan, reader, pricing, server=server, today=today)
        inc_state_valid = True
        if legacy_db is not None and legacy_db.is_file():
            for ls in each(legacy_reader.read_legacy_db(legacy_db), step, "reading siftd.db"):
                # Whose a conversation is matters only to a server with accounts; one of nobody's is the server's own.
                whose = sorted({owner for owner in ls.owners if owner}) if accounts_dir is not None else []
                for name in (name for name in whose or [None] if name not in left_out):
                    _read_legacy_session(stage, account_of(name), ls, pricing, legacy_db=legacy_db)
                stage.maybe_commit()
            stage.commit()
        if legacy_db is not None and legacy_db.is_file():
            wm_after = legacy_reader.read_legacy_watermark(legacy_db)
            if wm_after != wm_before or (wm_before is not None and wm_before.status == "unreadable"):
                inc_state_valid = False
        elif wm_before is not None:
            inc_state_valid = False

        look()  # before a text of it is sent

        # Phase 2: finalize relational tables, an account at a time, and drop what only the streaming needed.
        for account in accounts.values():
            _leave_out_unsaid(stage, account, server=server)
            refresh_workspaces(staged_conn, account.name)
            _resolve_lineage(staged_conn, account)
            _put_old_names(staged_conn, account, device=normalize_device(server))
            account.place(staged_conn, server=server)  # The atlas names what it draws by the projects.
            account.let_go()

        # Phase 3: build FTS search index from scratch, then detach and unlink the scratch DB.
        search_idx = SearchIndex(staged_conn)
        _populate_search_index(staged_conn, search_idx, step)
        stage.detach_scratch()

        # Phase 4: take over the old release's vectors, embed the rest where that is soon done, compute atlas cache, and
        # write index_meta.
        if making is not None:
            old_release = any(p is not None and p.is_file() for p in (legacy_db, legacy_vectors))
            if old_release and legacy_vectors is not None:
                take_over_vectors(staged_conn, making, legacy_vectors)
            making.expect(_texts_of(staged_conn))
            making.begin(making.LONG)
            for texts in _texts_of(staged_conn):
                making.make(texts)
                if making.over:
                    break
        if vectors_dir is not None and embedder is not None:
            search_idx.embed_missing(VectorStore(vectors_dir, embedder), max_texts=0)
        if build_atlas and embedder is not None:
            step("drawing the atlas", 0, 0)
        sessions_indexed, from_vault, from_legacy, chunks_with_vectors, atlas_status = finalize_meta_and_vectors(
            staged_conn,
            search_idx,
            db_id=db_id,
            build_stamp=stamp,
            vectors_dir=vectors_dir,
            embedder=embedder,
            build_atlas=build_atlas,
            prior_atlas=prior_atlas,
            survey=not some_wait(staged_conn, making),  # this index is nobody's yet
            vault_as_of=vault_as_of,
            extra_meta=[
                *meta_of(making),
                *to_remember(
                    knew,
                    {name or "": (len(a.sources), a.erased) for name, a in accounts.items() if a.sources},
                    left_out,
                ),
            ],
        )
        not_recognized, unread = count_not_recognized(staged_conn), unread_logs(staged_conn)
        of_vectors = told_of_vectors(making, staged_conn)
        logs_read = sum(len(account.sources) for account in accounts.values())
        for account in accounts.values():
            if inc_state_valid:
                _write_inc_state(staged_conn, account)
            account.sources.clear()

        # Phase 5: under index_write_lock, replay live annotations and atomically swap, unless the index knows more now.
        def _on_before_swap(conn: sqlite3.Connection) -> None:
            nonlocal annotations_applied
            look()
            if _what_it_knows(index_path) != known:
                raise Overtaken
            annotations_applied = _replay_annotations(conn, accounts.values(), server=server)

        def _update_staged(held: bool) -> RebuildResult:
            from siftd.index.update import update_index  # It falls back on this module.

            with making.at_rest() if making is not None and held else contextlib.nullcontext():
                return update_index(
                    index_path=staged_path,
                    stands_at=index_path,
                    vault_dir=vault_dir,
                    annotations_dir=annotations_dir,
                    legacy_db=legacy_db,
                    legacy_vectors=legacy_vectors,
                    vectors_dir=vectors_dir,
                    embedder=embedder,
                    embed_new=embed_new,
                    accounts_dir=accounts_as_named,
                    device=device,
                    leave_out=leave_out,
                    build_atlas=build_atlas,
                    survey=False,
                    anew=overtaken,
                    making=making,
                )

        told: RebuildResult | None = None
        try:
            try:
                idx_schema.finalize_and_swap_index(staged_conn, staged_path, index_path, on_before_swap=_on_before_swap)
            except Overtaken:
                accounts.clear()
                told = _swap_once_told(staged_conn, staged_path, index_path, _update_staged, look)
        except sqlite3.OperationalError as exc:
            if is_sqlite_busy(exc):
                raise IndexBusyError("index database is busy") from exc
            raise
    if told is not None:
        return replace(told, logs_read=logs_read)
    return RebuildResult(
        index_path,
        sessions_indexed,
        from_vault,
        from_legacy,
        annotations_applied,
        chunks_with_vectors,
        atlas_status,
        not_indexed=count_unsaid(u for account in accounts.values() for u in account.unsaid.values()),
        **of_vectors,
        accounts_left_out=left_out,
        not_recognized=not_recognized,
        unread=unread,
        logs_read=logs_read,
    )
