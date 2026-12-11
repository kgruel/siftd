"""Pure session-lineage parent resolution and primary-parent selection rules."""

from __future__ import annotations

import contextlib
import itertools
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from siftd.ids import canonical_sid


@dataclass(frozen=True, slots=True)
class SessionIdentity:
    """Identifying keys of one indexed session used to resolve incoming lineage links."""

    session_id: str
    harness: str
    external_id: str
    sid: str


@dataclass(frozen=True, slots=True)
class LinkRow:
    """One raw ``session_links`` row to resolve against parent identities."""

    rowid: int
    session_id: str
    harness: str
    kind: str
    parent_external_id: str


@dataclass(frozen=True, slots=True)
class SessionLineageUpdate:
    """Resolved primary parent summary for one session row."""

    session_id: str
    parent_id: str | None
    parent_kind: str


@dataclass(frozen=True, slots=True)
class LineageResolution:
    """Resolved link updates and primary session-parent updates."""

    link_updates: tuple[tuple[str | None, int], ...]
    session_updates: tuple[SessionLineageUpdate, ...]


def candidate_parent_sids(harness: str, parent_external_id: str) -> tuple[str, ...]:
    """Return ordered candidate ``sid`` values for resolving ``parent_external_id`` in ``harness``."""
    out = [parent_external_id]
    with contextlib.suppress(ValueError):
        canon = canonical_sid(harness, parent_external_id)
        if canon != parent_external_id:
            out.append(canon)
    return tuple(out)


def build_identity_maps(
    identities: Iterable[SessionIdentity],
) -> tuple[dict[tuple[str, str], str], dict[tuple[str, str], str]]:
    """Build ``(by_external_id, by_sid)`` maps with deterministic highest-``session_id`` tie-breaking."""
    by_ext: dict[tuple[str, str], str] = {}
    by_sid: dict[tuple[str, str], str] = {}
    for ident in identities:
        ext_key = (ident.harness, ident.external_id)
        if (prev := by_ext.get(ext_key)) is None or ident.session_id > prev:
            by_ext[ext_key] = ident.session_id
        sid_key = (ident.harness, ident.sid)
        if (prev_sid := by_sid.get(sid_key)) is None or ident.session_id > prev_sid:
            by_sid[sid_key] = ident.session_id
    return by_ext, by_sid


def build_identity_lookup(identities: Iterable[SessionIdentity]) -> Callable[[str, str], str | None]:
    """Build a pure ``(harness, parent_external_id) -> parent_session_id | None`` lookup function."""
    by_ext, by_sid = build_identity_maps(identities)

    def _lookup(harness: str, parent_external_id: str) -> str | None:
        if (pid := by_ext.get((harness, parent_external_id))) is not None:
            return pid
        for cand_sid in candidate_parent_sids(harness, parent_external_id):
            if (pid := by_sid.get((harness, cand_sid))) is not None:
                return pid
        return None

    return _lookup


def resolve_parent_id(
    session_id: str,
    harness: str,
    parent_external_id: str,
    lookup_parent: Callable[[str, str], str | None],
) -> str | None:
    """Resolve one parent link, rejecting self-links."""
    pid = lookup_parent(harness, parent_external_id)
    return None if pid == session_id else pid


def select_primary_parent(resolved: Sequence[tuple[str | None, str]]) -> tuple[str | None, str]:
    """Select the session's primary ``(parent_id, parent_kind)``, preferring ``subagent`` over other kinds."""
    if not resolved:
        raise ValueError("resolved links must be non-empty")
    sub = next((ln for ln in resolved if ln[1] == "subagent"), None)
    return (sub[0], "subagent") if sub is not None else resolved[0]


def resolve_session_links(
    links: Sequence[LinkRow],
    lookup_parent: Callable[[str, str], str | None],
    *,
    include_null_link_updates: bool = True,
) -> LineageResolution:
    """Resolve a set of link rows into link-level and session-level lineage updates."""
    ordered = sorted(links, key=lambda r: (r.session_id, r.rowid))
    link_updates: list[tuple[str | None, int]] = []
    session_updates: list[SessionLineageUpdate] = []
    for sid, group in itertools.groupby(ordered, key=lambda r: r.session_id):
        resolved: list[tuple[str | None, str]] = []
        for lr in group:
            pid = resolve_parent_id(sid, lr.harness, lr.parent_external_id, lookup_parent)
            if pid is not None or include_null_link_updates:
                link_updates.append((pid, lr.rowid))
            resolved.append((pid, lr.kind))
        parent_id, parent_kind = select_primary_parent(resolved)
        session_updates.append(SessionLineageUpdate(session_id=sid, parent_id=parent_id, parent_kind=parent_kind))
    return LineageResolution(link_updates=tuple(link_updates), session_updates=tuple(session_updates))


def match_unresolved_children(
    unresolved_links: Iterable[tuple[str, str, str]],
    upserted: Iterable[SessionIdentity],
) -> set[str]:
    """Find ``child_session_id`` values whose unresolved ``(parent_external_id, harness)`` matches ``upserted``."""
    up_ext: set[tuple[str, str]] = set()
    up_sid: set[tuple[str, str]] = set()
    for ident in upserted:
        up_ext.add((ident.harness, ident.external_id))
        up_sid.add((ident.harness, ident.sid))
    matched: set[str] = set()
    for child_sid, parent_external_id, harness in unresolved_links:
        if (harness, parent_external_id) in up_ext or any(
            (harness, cand_sid) in up_sid for cand_sid in candidate_parent_sids(harness, parent_external_id)
        ):
            matched.add(child_sid)
    return matched
