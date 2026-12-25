"""Pure tag-replay, diffing, and live-mutation planning rules."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Literal, NamedTuple

from siftd.annotations import (
    AnnotationEvent,
    AnnotationState,
    effective_tags_by_session,
    fold_annotations,
)
from siftd.ids import annotation_edge_ref


class TagFilter(NamedTuple):
    """Which conversations somebody asks for by their tags. A name that ends in ":" is every tag that begins so."""

    any_of: tuple[str, ...] = ()  # one of these at least
    all_of: tuple[str, ...] = ()
    none_of: tuple[str, ...] = ()

    def keeps(self, tags: Collection[str]) -> bool:
        """Whether a conversation with these ``tags`` is one of them."""

        def has(name: str) -> bool:
            return any(tag.startswith(name) for tag in tags) if name.endswith(":") else name in tags

        return (
            (not self.any_of or any(map(has, self.any_of)))
            and all(map(has, self.all_of))
            and not any(map(has, self.none_of))
        )


NO_TAGS_ASKED = TagFilter()
_EMPTY_DERIVED: Mapping[str, Iterable[str]] = {}
_NO_PROJECTS: Mapping[str, Mapping[str, AnnotationEvent]] = {}


@dataclass(frozen=True, slots=True)
class TagRow:
    """Desired or stored row attributes for one ``(session_id, tag)`` pair."""

    source: Literal["user", "project", "derived"]  # said of the session, or of its project; or siftd's own
    applied_at: str
    applied_by: str


@dataclass(frozen=True, slots=True)
class SessionTagTarget:
    """Minimal session metadata needed to compute effective tags."""

    canonical_ref: str
    started_at: str


@dataclass(frozen=True, slots=True)
class TagDiff:
    """Exact row deletes and upserts to reconcile ``session_tags`` to desired state."""

    to_delete: tuple[tuple[str, str], ...]
    to_upsert: tuple[tuple[str, str, str, str, str], ...]


@dataclass(frozen=True, slots=True)
class EntityTagOp:
    """One planned per-tag action for :func:`siftd.index.tagmut.apply_tag_mutation`."""

    tag: str
    event_state: AnnotationState | None
    db_op: Literal["upsert", "delete", "none"]
    status: Literal["applied", "removed", "not_found"]
    count: int


@dataclass(frozen=True, slots=True)
class GlobalTagPlan:
    """Validated plan for a global tag rename or delete."""

    src: str
    dst: str | None
    targets: tuple[tuple[str, str], ...]
    apply_writes: bool
    response: dict[str, object]


def legacy_tags_to_events(legacy_tags_raw: Sequence[Sequence[str]]) -> list[AnnotationEvent]:
    """Decode persisted legacy user tags from ``inc_state`` into ``AnnotationEvent`` rows."""
    return [
        AnnotationEvent(target=str(t), tag=str(g), state="present", at=str(a), by=str(b))
        for t, g, a, b in legacy_tags_raw
    ]


def events_to_legacy_tags(events: Sequence[AnnotationEvent]) -> list[list[str]]:
    """Encode legacy user-tag ``AnnotationEvent`` rows canonically for ``inc_state``."""
    return sorted([ev.target, ev.tag, ev.at, ev.by] for ev in events if ev.tag is not None)


def fold_tag_events(
    events: Sequence[AnnotationEvent],
) -> tuple[dict[tuple[str, str | None], AnnotationEvent], dict[str, dict[str, AnnotationEvent]]]:
    """Fold annotation events into ``(folded_all, effective_by_canonical_ref)``."""
    return fold_annotations(events), effective_tags_by_session(events)


def person_tagged(events: Sequence[AnnotationEvent]) -> frozenset[str]:
    """The sessions, by canonical ref, that a person's own tag is on: indexed whatever is in them."""
    return frozenset(effective_tags_by_session(events))


def compute_desired_tags(
    sessions: Mapping[str, SessionTagTarget],
    *,
    events: Sequence[AnnotationEvent] = (),
    derived: Mapping[str, Iterable[str]] = _EMPTY_DERIVED,
    legacy_derived: Mapping[str, Iterable[str]] = _EMPTY_DERIVED,
    of_projects: Mapping[str, Mapping[str, AnnotationEvent]] = _NO_PROJECTS,
    folded_all: Mapping[tuple[str, str | None], AnnotationEvent] | None = None,
    effective: Mapping[str, Mapping[str, AnnotationEvent]] | None = None,
) -> dict[tuple[str, str], TagRow]:
    """Compute the exact desired ``session_tags`` table from LWW user events, the tags that come with each session's
    project (``of_projects``), and derived tags.

    What is said of the session itself comes first, whichever was said later: a ``present`` tag is its own also where
    the project has it, and an ``absent`` one keeps the project's and the derived one off it.
    """
    if folded_all is None or effective is None:
        folded_all, effective = fold_tag_events(events)
    desired: dict[tuple[str, str], TagRow] = {}
    for sid, target in sorted(sessions.items()):
        cref = target.canonical_ref
        for tag, ev in sorted(effective.get(cref, {}).items()):
            desired[(sid, tag)] = TagRow(source="user", applied_at=ev.at, applied_by=ev.by)
        for tag, ev in sorted(of_projects.get(sid, {}).items()):
            if (cref, tag) not in folded_all:
                desired[(sid, tag)] = TagRow(source="project", applied_at=ev.at, applied_by=ev.by)
        for tag in sorted(set(derived.get(sid, ())) | set(legacy_derived.get(sid, ()))):
            if (sid, tag) not in desired and (cref, tag) not in folded_all:
                desired[(sid, tag)] = TagRow(source="derived", applied_at=target.started_at, applied_by="siftd")
    return desired


def diff_session_tags(
    existing: Mapping[tuple[str, str], TagRow],
    desired: Mapping[tuple[str, str], TagRow],
) -> TagDiff:
    """Compute minimal row deletions and upserts to reconcile ``existing`` to ``desired``."""
    to_delete = tuple(sorted(existing.keys() - desired.keys()))
    to_upsert = tuple(
        (sid, tag, row.source, row.applied_at, row.applied_by)
        for (sid, tag), row in sorted(desired.items())
        if existing.get((sid, tag)) != row
    )
    return TagDiff(to_delete=to_delete, to_upsert=to_upsert)


def count_user_tags(tags: Mapping[tuple[str, str], TagRow]) -> int:
    """Count user-sourced rows in a ``session_tags`` mapping."""
    return sum(1 for row in tags.values() if row.source == "user")


def resolve_tag_action(
    action: str, state: AnnotationState | None = None
) -> Literal["apply", "remove", "rename", "delete"]:
    """Normalize and validate an incoming tag mutation action/state pair."""
    eff = ("apply" if state == "present" else "remove") if state is not None else action
    if eff not in ("apply", "remove", "rename", "delete"):
        raise ValueError(f"unsupported tag action: {eff!r}")
    return eff  # type: ignore[return-value]


def plan_entity_tag_mutation(
    action: Literal["apply", "remove"],
    *,
    canonical_ref: str,
    tags: Sequence[str],
    present_tags: AbstractSet[str],
    used_elsewhere: AbstractSet[str] = frozenset(),
) -> tuple[EntityTagOp, ...]:
    """Validate and plan sequential entity-level ``apply`` / ``remove`` tag operations."""
    cleaned = [str(t).strip() for t in tags if str(t).strip()]
    if not cleaned:
        raise ValueError("tags must be non-empty")
    present = set(present_tags)
    used = set(present_tags) | set(used_elsewhere)
    ops: list[EntityTagOp] = []
    for t in cleaned:
        annotation_edge_ref(canonical_ref, t)
        is_present = t in present
        if action == "apply":
            present.add(t)
            ops.append(
                EntityTagOp(
                    tag=t,
                    event_state="present",
                    db_op="upsert",
                    status="applied",
                    count=int(not is_present),
                )
            )
        elif t not in used:
            ops.append(EntityTagOp(tag=t, event_state=None, db_op="none", status="not_found", count=0))
        elif is_present:
            present.discard(t)
            if t not in used_elsewhere:
                used.discard(t)
            ops.append(EntityTagOp(tag=t, event_state="absent", db_op="delete", status="removed", count=1))
        else:
            ops.append(EntityTagOp(tag=t, event_state=None, db_op="none", status="removed", count=0))
    return tuple(ops)


def parse_global_tag_names(
    action: Literal["rename", "delete"],
    *,
    old_name: str | None = None,
    new_name: str | None = None,
    tag_name: str | None = None,
) -> tuple[str, str | None]:
    """Parse and validate source/destination tag names for a global ``rename`` or ``delete``."""
    src = ((old_name if action == "rename" else tag_name) or "").strip()
    dst = (new_name or "").strip() if action == "rename" else None
    if not src or (action == "rename" and not dst):
        raise ValueError(f"{action} requires tag name(s)")
    return src, dst


def plan_global_tag_mutation(
    action: Literal["rename", "delete"],
    *,
    src: str,
    dst: str | None,
    targets: Sequence[tuple[str, str]],
    dst_used: bool,
) -> GlobalTagPlan:
    """Validate targets and collision constraints for a global tag ``rename`` or ``delete``."""
    if not targets:
        raise FileNotFoundError(f"Tag not found: {src}")
    if dst is not None:
        annotation_edge_ref(targets[0][1], dst)
        if src == dst:
            return GlobalTagPlan(
                src=src,
                dst=dst,
                targets=(),
                apply_writes=False,
                response={"status": "renamed", "old_name": src, "new_name": dst},
            )
        if dst_used:
            raise ValueError(f"Tag already exists: {dst}")
        return GlobalTagPlan(
            src=src,
            dst=dst,
            targets=tuple(targets),
            apply_writes=True,
            response={"status": "renamed", "old_name": src, "new_name": dst},
        )
    return GlobalTagPlan(
        src=src,
        dst=None,
        targets=tuple(targets),
        apply_writes=True,
        response={"status": "deleted", "tag_name": src},
    )
