"""Pure change-detection, winner-ranking, erasure-expansion, and alias rules.

Each is asked of one account at a time: what it is given of sources, refs and records is that account's alone.
"""

from __future__ import annotations

import contextlib
import json
from collections import Counter
from collections.abc import Callable, Container, Hashable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any, NamedTuple
from urllib.parse import unquote

from siftd.capture.vault import called_by_path
from siftd.ids import OLD_MORE, OLD_NAMES, canonical_sid, imported_ref, session_ref, session_with_agents
from siftd.index.folds import FoldedSession
from siftd.index.stamp import canonical_json

INC_STATE_KEYS = ("derived", "legacy_derived", "legacy_tags", "sources", "unsaid")

#: Where a session comes from, the best last: ``siftd.db``, its rows in a vault (`siftd db import`), or a log.
_SOURCE_KINDS = ("legacy", "imported", "vault")


@dataclass(frozen=True, slots=True)
class SessionRank:
    """Deterministic precedence rank for one candidate session of a canonical ref."""

    session_id: str
    source_kind: str
    event_count: int
    activity_at: str
    source_device: str
    source_ref: str
    received: bool = False


@dataclass(frozen=True, slots=True)
class SourceEntry:
    """Decoded per-source record stored inside ``index_meta.inc_state``."""

    fingerprint: str
    refs: tuple[str, ...]
    erased: bool


@dataclass(frozen=True, slots=True)
class ErasureExpansion:
    """Expanded cross-device erasure sets computed from encoded source entries."""

    decoded: dict[str, SourceEntry]
    erased_sources: frozenset[str]
    erased_refs: frozenset[str]
    newly_erased_peer_refs: frozenset[str]
    #: Of the conversations in ``erased_refs``, those that were erased with what was imported of them, or with a file of
    #: several, and went on since, each with the logs that say how: these were erased then too, so they alone say
    #: nothing that was.
    gone_on: Mapping[str, frozenset[str]]

    @property
    def silent_refs(self) -> frozenset[str]:
        """The conversations that no source in the vault says anything of any more."""
        return self.erased_refs - self.gone_on.keys()

    def speaks(self, key: str, ref: str) -> bool:
        """Whether what the source ``key`` says of the conversation ``ref`` may be shown."""
        return ref not in self.erased_refs or key in self.gone_on.get(ref, ())


@dataclass(frozen=True, slots=True)
class Unsaid:
    """A conversation with nothing in it, as ``inc_state`` keeps it by canonical ref for the next ingest."""

    why: str  # _rules.nothing_said
    legacy: bool  # it has an old id, which comes back with it; where siftd.db gave it, only a rebuild reads that
    kept: bool  # a person's tag was on it, so it is indexed


class OldPlace(NamedTuple):
    """What ``siftd.db`` had for where a conversation ran."""

    remote: str | None = None
    branch: str | None = None

    def or_else(self, other: OldPlace) -> OldPlace:
        """This, and of what it does not say what the ``other`` does."""
        return OldPlace(self.remote or other.remote, self.branch or other.branch)


@dataclass(frozen=True, slots=True)
class OldNames:
    """What ``siftd.db`` knew a conversation by: the ids it had there, the tags that 0.17 put on by itself, and the git
    remotes of its folder and the branches. They stand whichever copy of the conversation is indexed."""

    ref: str
    ids: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    #: Each with what says it: the kind of source, by how much its word is worth, and the device that imported it.
    remotes: tuple[tuple[int, str, str], ...] = ()
    branches: tuple[tuple[int, str, str], ...] = ()
    received: bool = False  # from a server that is sent some projects only

    def place(self, device: str) -> OldPlace:
        """The remote and the branch that ``siftd.db`` said last, as far as was imported: names are kept up where a
        conversation's rows go in once. Of those that several machines imported, what ``device``, this one, did comes
        first."""

        def last(what: tuple[tuple[int, str, str], ...]) -> str | None:
            return min(((kind, by != device, by, said) for kind, by, said in what), default=(None,))[-1]

        return OldPlace(last(self.remotes), last(self.branches))


def join_old_names(names: Iterable[OldNames], received: Container[str] = ()) -> dict[str, OldNames]:
    """All that several sources say of each conversation's old names, by its reference. What such a server gave holds
    for a conversation that is itself ``received``: of another one it could say that it ran in another repository."""
    joined: dict[str, OldNames] = {}
    for said in names:
        if said.received and said.ref not in received:
            continue
        had = joined.get(said.ref, OldNames(said.ref))
        joined[said.ref] = OldNames(
            said.ref,
            tuple(sorted({*had.ids, *said.ids})),
            tuple(sorted({*had.tags, *said.tags})),
            tuple(sorted({*had.remotes, *said.remotes})),
            tuple(sorted({*had.branches, *said.branches})),
        )
    return joined


def decode_unsaid(raw: Mapping[str, Sequence[Any]]) -> dict[str, Unsaid]:
    """Decode the ``unsaid`` record of ``inc_state``."""
    return {str(ref): Unsaid(str(why), bool(legacy), bool(kept)) for ref, (why, legacy, kept) in raw.items()}


def count_unsaid(unsaid: Iterable[Unsaid]) -> dict[str, int]:
    """How many conversations are not indexed, by why."""
    return dict(sorted(Counter(u.why for u in unsaid if not u.kept).items()))


def _rank_tuple(rank: SessionRank) -> tuple[bool, int, int, str, str, str]:
    return (
        not rank.received,
        _SOURCE_KINDS.index(rank.source_kind),
        rank.event_count,
        rank.activity_at,
        rank.source_device,
        rank.source_ref,
    )


def rank_for_folded(folded: FoldedSession) -> SessionRank:
    """Build a :class:`SessionRank` from a freshly folded session."""
    return SessionRank(
        session_id=folded.session_id,
        source_kind=str(folded.catalog["source_kind"]),
        event_count=len(folded.events),
        activity_at=str(folded.catalog.get("ended_at") or folded.catalog.get("started_at") or ""),
        source_device=str(folded.catalog.get("source_device") or ""),
        source_ref=str(folded.catalog.get("source_ref") or ""),
        received=folded.catalog.get("received") is not None,
    )


def rank_from_catalog(
    *,
    session_id: str,
    source_kind: str,
    event_count: int,
    started_at: str | None,
    ended_at: str | None,
    source_device: str | None,
    source_ref: str | None,
    received: str | None = None,
) -> SessionRank:
    """Build a :class:`SessionRank` from stored catalog columns and event count."""
    return SessionRank(
        session_id=session_id,
        source_kind=source_kind,
        event_count=event_count,
        activity_at=str(ended_at or started_at or ""),
        source_device=str(source_device or ""),
        source_ref=str(source_ref or ""),
        received=received is not None,
    )


def candidate_beats(candidate: SessionRank, existing: SessionRank) -> bool:
    """Return True iff ``candidate`` strictly outranks ``existing``: a log always beats the rows of ``siftd.db``, and
    those in a vault the ones in the file. But a copy ``received`` from a server that is sent some projects only beats
    no other: however much it says, that is what the server says."""
    return _rank_tuple(candidate) > _rank_tuple(existing)


def should_replace_existing(
    candidate: SessionRank,
    existing: SessionRank | None,
    *,
    existing_stale: bool = False,
) -> bool:
    """Return True iff ``candidate`` should replace ``existing`` (or insert when absent/stale)."""
    return existing is None or existing_stale or candidate_beats(candidate, existing)


def say_too_much(
    said: Mapping[str, Mapping[str, int]],
    session_of: Callable[[str], Hashable],
    *,
    ours: AbstractSet[str],
    kept: Callable[[str], int | None],
    times: int,
    besides: int,
) -> set[str]:
    """The logs of an account to leave out, because all of them together say far more than is kept of them: a chunk
    costs what is in it each time that a log names it, and who sent it nothing.

    ``said`` is what each log says, by its key and by the chunk that it is in, and ``kept`` the size of a chunk, None
    for one that is not there: a log that names it is not read at all. A log pays for so many ``times`` what is kept of
    the chunks that no log before it named, and all of them together may say so much ``besides``. So a log that nobody
    else says anything of is judged by itself, and a fork is too: its first line is its own, and so is the chunk that
    this is in. ``ours`` come first, so no log from somewhere else can push one of them out; then those who say the
    least beyond what they pay for.

    ``session_of`` says which session a log is of, if its path does: of the copies of one the index holds the best, so
    they count as one, and none of them is there when they are too many.
    """
    if sum(size for chunks in said.values() for size in chunks.values()) <= besides:
        return set()
    sessions: dict[Hashable, list[str]] = {}
    for key in sorted(said, key=lambda key: (key not in ours, key)):
        sessions.setdefault(session_of(key), []).append(key)
    named: set[str] = set()
    beyond: list[tuple[bool, int, list[str]]] = []
    for keys in sessions.values():
        most: Counter[str] = Counter()
        for key in keys:
            most |= Counter(said[key])
        pays = {sha: size for sha in most if (size := kept(sha)) is not None}
        says = sum(most[sha] for sha in pays) - times * sum(pays[sha] for sha in pays.keys() - named)
        beyond.append((ours.isdisjoint(keys), max(0, says), keys))
        named.update(pays)  # with `|=`, what a dict has for keys is joined to a copy of all there is
    room, too_many = besides, set[str]()
    for _others, says, keys in sorted(beyond, key=lambda session: session[:2]):
        if says > room:
            too_many.update(keys)
        else:
            room -= says
    return too_many


def source_key(device: str, source: str) -> str:
    """Encode ``(device, source)`` as a unique string key."""
    return f"{device}\0{source}"


def split_source_key(key: str) -> tuple[str, str]:
    """Split a :func:`source_key` back into ``(device, source)``."""
    dev, _, src = key.partition("\0")
    return dev, src


def encode_source_entry(source: str, fp: str, refs: Sequence[str], *, erased: bool) -> str | list[Any]:
    """Compactly encode one vault source entry for ``inc_state``."""
    sorted_refs = sorted(set(refs))
    if erased:
        return [fp, sorted_refs, 1]
    if sorted_refs == [f"session:{source}"]:
        return fp
    return [fp, sorted_refs]


def encode_unread_entry(
    fp: str, again: str, today: str, refs: Sequence[str] = (), *, erased: bool = False
) -> list[Any]:
    """Encode a source that could not be read: it says nothing of any conversation, or keeps ``refs`` out as one that
    is ``erased`` does. Its fingerprint is noted if it is enough to be tried again when that is another; with the day,
    if it is tried again on another ``today``; and not at all if it is tried at every ingest."""
    entry: list[Any] = ["" if again == "always" else fp, sorted(set(refs)), int(erased)]
    return [*entry, today] if again == "daily" else entry


def with_retries_due(sources: Mapping[str, Any], today: str) -> dict[str, Any]:
    """``sources``, where one that was given up on another day than ``today`` is noted as changed."""
    return {
        key: ["", *entry[1:3]] if isinstance(entry, list) and len(entry) > 3 and entry[3] != today else entry
        for key, entry in sources.items()
    }


def decode_source_entry(source: str, entry: Any) -> SourceEntry:
    """Decode one vault source entry from ``inc_state``."""
    if isinstance(entry, str):
        return SourceEntry(fingerprint=entry, refs=(f"session:{source}",), erased=False)
    return SourceEntry(
        fingerprint=str(entry[0]),
        refs=tuple(str(r) for r in entry[1]),
        erased=len(entry) >= 3 and bool(entry[2]),
    )


def source_fingerprints_from_state(sources: Mapping[str, Any]) -> dict[str, str]:
    """Extract ``source_key -> fingerprint`` without decoding ref lists."""
    return {k: (v if isinstance(v, str) else str(v[0])) for k, v in sources.items()}


def encode_inc_state(
    *,
    sources: Mapping[str, Any],
    derived: Mapping[str, Iterable[str]],
    legacy_derived: Mapping[str, Iterable[str]],
    legacy_tags: Sequence[Sequence[str]],
    unsaid: Mapping[str, Unsaid],
) -> str:
    """Serialize incremental bookkeeping deterministically for ``index_meta.inc_state``."""
    return canonical_json(
        {
            "derived": {str(sid): sorted(set(tags)) for sid, tags in derived.items() if tags},
            "legacy_derived": {str(sid): sorted(set(tags)) for sid, tags in legacy_derived.items() if tags},
            "legacy_tags": sorted([str(x) for x in row] for row in legacy_tags),
            "sources": dict(sources),
            "unsaid": {ref: [u.why, int(u.legacy), int(u.kept)] for ref, u in unsaid.items()},
        }
    )


def inc_state_key(account: str | None) -> str:
    """The ``index_meta`` key of an account's record; the store without a name has the plain ``inc_state``."""
    return "inc_state" if account is None else f"inc_state:{account}"


def raw_inc_states(meta: Mapping[str, str]) -> dict[str, str]:
    """The records in ``index_meta``, unread, by key."""
    return {key: raw for key, raw in meta.items() if key == "inc_state" or key.startswith("inc_state:")}


def parse_inc_states(meta: Mapping[str, str]) -> dict[str | None, dict[str, Any]] | None:
    """Every account's record. None when one is malformed, or when the store without a name has none: a build that
    could not note what it read notes nothing, and the next one is in full."""
    raws = raw_inc_states(meta)
    states = {(key.partition(":")[2] or None): parse_inc_state(raw) for key, raw in raws.items()}
    if None not in states or any(state is None for state in states.values()):
        return None
    return {account: state for account, state in states.items() if state is not None}


def no_inc_state() -> dict[str, Any]:
    """The record of an account that is new: nothing of it was read yet."""
    return {key: [] if key == "legacy_tags" else {} for key in INC_STATE_KEYS}


def parse_inc_state(raw: str | None) -> dict[str, Any] | None:
    """Validate and parse ``index_meta.inc_state``, returning None if missing or malformed."""
    if not raw:
        return None
    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(obj, dict) or not all(k in obj for k in INC_STATE_KEYS):
        return None
    if not isinstance(obj["sources"], dict):
        return None
    if not isinstance(obj["derived"], dict) or not isinstance(obj["legacy_derived"], dict):
        return None
    if not isinstance(obj["legacy_tags"], list) or not isinstance(obj["unsaid"], dict):
        return None
    return obj


def is_byte_whole_erased(through_byte: int, erased: Sequence[tuple[int, int]]) -> bool:
    """Return True when erased byte spans cover the entire sealed generation."""
    return through_byte > 0 and sum(length for _, length in erased) >= through_byte


def is_whole_erased(
    through_byte: int,
    erased: Sequence[tuple[int, int]],
    erased_lines: Sequence[int],
    has_conversations: bool,
) -> bool:
    """Return True when a source is wholly erased by byte range or has only erased lines and no live sessions."""
    if is_byte_whole_erased(through_byte, erased):
        return True
    return bool(erased_lines) and not has_conversations


def erased_ref_from_source(harness_name: str, source: str) -> str | None:
    """Derive the canonical session ref implied by a vault primary source name, if valid."""
    prefix = f"{harness_name}/"
    raw_sid = unquote(source[len(prefix) :] if source.startswith(prefix) else source)
    with contextlib.suppress(ValueError):
        return session_ref(harness_name, canonical_sid(harness_name, raw_sid))
    return None


def beside_a_log(source: str) -> bool:
    """Whether a source is what ``siftd.db`` had of a conversation that is read from its log: the index takes from it
    what that was called, and no more. It goes when the conversation is erased, and its own erasure is not the
    conversation's: one that goes on after that is listed again."""
    return source.startswith((f"{OLD_NAMES}/", f"{OLD_MORE}/"))


def erased_refs_for(harness_name: str, source: str, key_sid: str | None = None) -> tuple[str, ...]:
    """Return all canonical session refs suppressed by erasing ``(harness_name, source)``."""
    if (imported := imported_ref(source)) is not None:
        return () if beside_a_log(source) else (imported,)
    refs: set[str] = set()
    if key_sid:
        with contextlib.suppress(ValueError):
            refs.add(session_ref(harness_name, key_sid))
    if (derived := erased_ref_from_source(harness_name, source)) is not None:
        refs.add(derived)
    return tuple(sorted(refs))


def expand_erasures(
    sources: Mapping[str, Any],
    *,
    newly_erased_sources: AbstractSet[str] = frozenset(),
    went_on: AbstractSet[str] = frozenset(),
    cut_of: AbstractSet[str] = frozenset(),
) -> ErasureExpansion:
    """Decode ``sources`` and propagate whole-source erasures to the peers of each (:func:`refs_of_peers`). ``went_on``
    are the logs that were erased altogether and say something again. And ``cut_of`` are the conversations that
    something was erased from in a log of several: what such a log still says of them may be shown, but not what was
    imported of them."""
    decoded: dict[str, SourceEntry] = {}
    erased_sources: set[str] = set()
    erased_refs: set[str] = set()
    for key, entry in sources.items():
        _, src = split_source_key(key)
        info = decode_source_entry(src, entry)
        decoded[key] = info
        if info.erased and not beside_a_log(src):
            erased_refs.update(info.refs)
            if not called_by_path(src):  # another copy of such a file may have others in it
                erased_sources.add(src)
    newly = erased_sources & newly_erased_sources
    logs = {source for source in erased_sources if imported_ref(source) is None}
    by_logs = _refs_of_erased(decoded, logs)
    peers = refs_of_peers(decoded, erased_sources, by_logs)
    by_logs |= refs_of_peers(decoded, logs, by_logs)
    erased_refs |= cut_of
    gone_on: dict[str, set[str]] = {}
    for key, info in decoded.items():
        for ref in () if info.erased else erased_refs.intersection(info.refs) - by_logs:
            if key in went_on or (ref in cut_of and imported_ref(split_source_key(key)[1]) is None):
                gone_on.setdefault(ref, set()).add(key)
    return ErasureExpansion(
        decoded=decoded,
        erased_sources=frozenset(erased_sources),
        erased_refs=frozenset(erased_refs | peers),
        newly_erased_peer_refs=frozenset(refs_of_peers(decoded, newly, _refs_of_erased(decoded, newly))),
        gone_on={ref: frozenset(keys) for ref, keys in gone_on.items()},
    )


def _refs_of_erased(decoded: Mapping[str, SourceEntry], sources: AbstractSet[str]) -> set[str]:
    return {
        ref for key, info in decoded.items() if info.erased and split_source_key(key)[1] in sources for ref in info.refs
    }


def refs_of_peers(decoded: Mapping[str, SourceEntry], sources: AbstractSet[str], refs: AbstractSet[str]) -> set[str]:
    """The conversations that others say something of which are kept out with ``sources``, erased ones that were of
    ``refs``: those of a source with the same name; and where a log is of a session with its agents, which its name
    does not tell, all of the session, whatever the other log is called."""
    if not sources:
        return set()
    sessions = {session for ref in refs if (session := session_with_agents(ref)) is not None}
    return {
        ref
        for key, info in decoded.items()
        if not info.erased
        and (split_source_key(key)[1] in sources or not sessions.isdisjoint(map(session_with_agents, info.refs)))
        for ref in info.refs
    }


def old_names_erased(
    decoded: Mapping[str, SourceEntry], *, device: str, untold: AbstractSet[str], went_on: AbstractSet[str]
) -> set[str]:
    """The conversations whose names in ``siftd.db`` stay there: all that ``device`` imported of them was erased since.

    Of the sources in ``untold`` not even their own files say whether they are. Such a one does not speak against it,
    and it was to be erased with its conversation, so it counts as erased if a log of that did and ``went_on``.
    """
    erased, there = set(), set()
    begun_anew = {ref for key in went_on & decoded.keys() for ref in decoded[key].refs}
    for key, info in decoded.items():
        by, source = split_source_key(key)
        if by != device or (ref := imported_ref(source)) is None:
            continue
        if info.erased or (key in untold and ref in begun_anew):
            erased.add(ref)
        elif key not in untold:
            there.add(ref)
    return erased - there


def diff_source_fingerprints(
    prev: Mapping[str, SourceEntry],
    curr_fps: Mapping[str, str],
) -> tuple[list[str], list[str], list[str]]:
    """Diff previous source entries against current fingerprints -> ``(added, modified, removed)``."""
    added = sorted(k for k in curr_fps if k not in prev)
    modified = sorted(k for k, fp in curr_fps.items() if k in prev and prev[k].fingerprint != fp)
    removed = sorted(k for k in prev if k not in curr_fps)
    return added, modified, removed


def plan_peer_keys(
    ordered_keys: Sequence[str],
    decoded_new: Mapping[str, SourceEntry],
    *,
    changed_keys: AbstractSet[str],
    erased_sources: AbstractSet[str],
    live_affected_refs: AbstractSet[str],
    named_refs: AbstractSet[str] = frozenset(),
) -> list[str]:
    """Select unchanged, unerased peer source keys that must be re-decoded for ``live_affected_refs``; and for the
    ``named_refs`` those that have what ``siftd.db`` called them, and no log."""
    if not (live_affected_refs or named_refs):
        return []
    peers: list[str] = []
    for key in ordered_keys:
        if key in changed_keys or key not in decoded_new:
            continue
        info = decoded_new[key]
        _, src = split_source_key(key)
        wanted = live_affected_refs if imported_ref(src) is None else live_affected_refs | named_refs
        if info.erased or src in erased_sources or wanted.isdisjoint(info.refs):
            continue
        peers.append(key)
    return peers


def select_vault_winners(
    ordered_keys: Sequence[str],
    live_by_key: Mapping[str, Sequence[FoldedSession]],
    *,
    erased_sources: AbstractSet[str],
    live_affected_refs: AbstractSet[str],
) -> dict[str, tuple[SessionRank, FoldedSession]]:
    """Pick the winning vault session per affected canonical ref using :func:`should_replace_existing`."""
    winners: dict[str, tuple[SessionRank, FoldedSession]] = {}
    for key in ordered_keys:
        if key not in live_by_key or split_source_key(key)[1] in erased_sources:
            continue
        for folded in live_by_key[key]:
            cref = folded.canonical_ref
            if cref not in live_affected_refs:
                continue
            rank = rank_for_folded(folded)
            prev = winners.get(cref)
            if should_replace_existing(rank, prev[0] if prev is not None else None):
                winners[cref] = (rank, folded)
    return winners


def filter_aliases(aliases: Iterable[tuple[str, str]], valid_ids: AbstractSet[str]) -> list[tuple[str, str]]:
    """Return sorted unique ``(alias, session_id)`` pairs whose ``session_id`` exists in ``valid_ids``."""
    return sorted({(str(alias), str(sid)) for alias, sid in aliases if sid in valid_ids})
