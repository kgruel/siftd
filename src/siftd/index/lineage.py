"""Pure session-lineage parent resolution and primary-parent selection rules."""

from __future__ import annotations

import contextlib
import itertools
import re
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from siftd.ids import canonical_sid, session_id, session_ref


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


def candidate_parent_refs(harness: str, parent_external_id: str) -> tuple[str, ...]:
    """The references that ``parent_external_id`` may be of, for a parent that is not in the index."""
    refs = []
    for sid in reversed(candidate_parent_sids(harness, parent_external_id)):
        with contextlib.suppress(ValueError):
            refs.append(session_ref(harness, sid))
    return tuple(refs)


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


#: The calls that send an agent out: the index's name for them, and Codex's and Antigravity's own.
SPAWNS = frozenset({"task.spawn", "spawn_agent", "invoke_subagent"})
#: How a harness names the agent, in what such a call gave back: Claude Code, Codex and Antigravity. The text is JSON
#: as it is stored, so what stands before a name may be an escaped line break.
_NAMED = re.compile(r"(?:\b|(?<=\\[nrt]))(?:agentId|agent_id|conversationId)\W{1,8}([A-Za-z0-9][\w-]*)")


@dataclass(frozen=True, slots=True)
class SpawnCall:
    """A call that sent an agent out: its event, the harness's id for it, the task it gave, what it gave back."""

    event_id: str
    external_id: str | None
    task: str
    gave: str


@dataclass(frozen=True, slots=True)
class SentAgent:
    """A session that was sent out: what its link to its parent is anchored at, if anything, and its task."""

    session_id: str
    anchor: str | None = None
    task: str = ""


def agents_named(call: SpawnCall, *, harness: str, sid: str, account: str | None = None) -> set[str]:
    """The sessions a call of session ``sid`` names in what it gave back, whether or not any of them is in the
    archive: of ``account``, whose the session is. Claude Code keeps an agent's log with the session at the top,
    whoever sent the agent out."""
    top = f"{sid.split('.', 1)[0]}." if harness == "claude_code" else ""
    return {session_id(session_ref(harness, top + name), account=account) for name in _NAMED.findall(call.gave)}


def agents_started(
    calls: Sequence[SpawnCall], agents: Iterable[SentAgent], *, harness: str, sid: str, account: str | None = None
) -> dict[str, str]:
    """The agent each call started, by the call's event, where the log says which: the one whose link is anchored at
    the call; else the one the call names in what it gave back; else, of the calls and agents left over, the only
    one with the task of the only call that gave it. A call it cannot tell the agent of is left out."""
    known = {a.session_id: a for a in agents}
    anchored = {a.anchor: a.session_id for a in known.values() if a.anchor}
    started: dict[str, str] = {}
    for call in calls:
        named = agents_named(call, harness=harness, sid=sid, account=account) & known.keys()
        if (agent := anchored.get(call.external_id) or (named.pop() if len(named) == 1 else None)) is not None:
            started[call.event_id] = agent
    taken = set(started.values())
    left = [c for c in calls if c.event_id not in started and c.task]
    free = [a for a in known.values() if a.session_id not in taken]
    once = Counter(c.task for c in left), Counter(a.task for a in free)
    by_task = {a.task: a.session_id for a in free}
    started.update((c.event_id, by_task[c.task]) for c in left if once[0][c.task] == once[1][c.task] == 1)
    return started
