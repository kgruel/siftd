"""Pure workspace rules: the time span of a folder, and its deterministic git-remote provider."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RemoteProvider:
    """Session providing a workspace's deterministic ``git_remote`` (minimum ``session_id``)."""

    session_id: str
    git_remote: str


@dataclass(frozen=True, slots=True)
class SessionWorkspaceFact:
    """Per-session contribution to its workspace's span and git remote."""

    session_id: str
    git_remote: str | None
    started_at: str
    ended_at: str | None


@dataclass(frozen=True, slots=True)
class WorkspaceSpan:
    """Aggregated workspace bounds and chosen remote provider."""

    first_seen_at: str
    last_seen_at: str
    remote_provider: RemoteProvider | None


def session_time_bounds(started_at: str, ended_at: str | None) -> tuple[str, str]:
    """Return ``(first_seen_at, last_seen_at)`` for one session, falling back to ``started_at`` when open."""
    return started_at, (ended_at or started_at)


def select_remote_provider(candidates: Iterable[RemoteProvider]) -> RemoteProvider | None:
    """Stream over candidates in O(1) memory and pick the non-empty remote with the minimum ``session_id``.

    On equal ``session_id`` values, the first candidate seen wins (``<``).
    """
    best: RemoteProvider | None = None
    for cand in candidates:
        if not cand.git_remote:
            continue
        if best is None or cand.session_id < best.session_id:
            best = cand
    return best


def aggregate_workspace(facts: Iterable[SessionWorkspaceFact]) -> WorkspaceSpan | None:
    """Stream over one workspace's session facts in O(1) memory to compute first/last seen and remote provider."""
    first_seen: str | None = None
    last_seen = ""
    best_remote: RemoteProvider | None = None
    for fact in facts:
        first_at, last_at = session_time_bounds(fact.started_at, fact.ended_at)
        if first_seen is None:
            first_seen = first_at
            last_seen = last_at
        else:
            if first_at < first_seen:
                first_seen = first_at
            if last_at > last_seen:
                last_seen = last_at
        if fact.git_remote:
            cand = RemoteProvider(session_id=fact.session_id, git_remote=fact.git_remote)
            best_remote = select_remote_provider((cand,) if best_remote is None else (best_remote, cand))
    if first_seen is None:
        return None
    return WorkspaceSpan(first_seen_at=first_seen, last_seen_at=last_seen, remote_provider=best_remote)


def is_remote_provider_lost(
    old_provider: RemoteProvider | None,
    *,
    workspace_id: str,
    deleted_sids: AbstractSet[str],
    upserted_workspace_by_sid: Mapping[str, tuple[str | None, str | None]],
    upserted_candidates: Iterable[RemoteProvider],
) -> bool:
    """Return True when ``old_provider`` is lost and no strictly-smaller upserted session replaces it."""
    if old_provider is None:
        return False
    old_psid = old_provider.session_id
    lost = old_psid in deleted_sids
    if not lost and old_psid in upserted_workspace_by_sid:
        new_wid, new_remote = upserted_workspace_by_sid[old_psid]
        lost = new_wid != workspace_id or not new_remote
    if not lost:
        return False
    return not any(cand.git_remote and cand.session_id < old_psid for cand in upserted_candidates)


def refresh_workspace_remote(
    old_provider: RemoteProvider | None,
    *,
    deleted_sids: AbstractSet[str],
    upserted_sids: AbstractSet[str],
    upserted_candidates: Iterable[RemoteProvider],
) -> RemoteProvider | None:
    """Choose the updated remote provider from surviving ``old_provider`` and ``upserted_candidates``."""
    cands = [c for c in upserted_candidates if c.git_remote]
    if (
        old_provider is not None
        and old_provider.git_remote
        and old_provider.session_id not in deleted_sids
        and old_provider.session_id not in upserted_sids
    ):
        cands.append(old_provider)
    return select_remote_provider(cands)
