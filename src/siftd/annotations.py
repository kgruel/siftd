"""Per-device append-only session annotations (``annotations/<device>.jsonl``).

Durable state for user tags — never stored exclusively inside the disposable
index. Each device appends only to its own ``<device>.jsonl`` file, so
multi-device replication is conflict-free file copy.

Each line is compact canonical JSON:
    {"edge": "edge:tagged:session:<h>/<sid>:<tag>",
     "target": "session:<h>/<sid>",
     "tag": "<tag>",
     "state": "present" | "absent",
     "at": "2026-12-09T12:00:00.000000Z",
     "by": "<actor>"}

Folding the union of all devices' logs uses a commutative, associative,
idempotent LWW-element-set ordered by ``(utc_instant, state, by)`` per
``(target, tag)`` (add-wins on exact timestamp tie).
"""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from siftd.ids import annotation_edge_ref, parse_session_ref

AnnotationState = Literal["present", "absent"]
_VALID_STATES = ("present", "absent")


class AnnotationLogError(ValueError):
    """A line of a tag log that is no record of a tag. ``where`` names the line, and nothing of what stands in it."""

    def __init__(self, path: Path, lineno: int, what: object) -> None:
        self.where = f"{path}:{lineno}"
        super().__init__(f"{self.where}: {what}")


@dataclass(frozen=True)
class AnnotationEvent:
    """One append-only annotation edge event."""

    target: str  # canonical session ref: session:<harness>/<sid>
    tag: str
    state: AnnotationState
    at: str  # UTC ISO-8601 instant ending in 'Z'
    by: str

    def __post_init__(self) -> None:
        parse_session_ref(self.target)
        annotation_edge_ref(self.target, self.tag)
        if self.state not in _VALID_STATES:
            raise ValueError(f"invalid annotation state: {self.state!r}")
        parse_utc_instant(self.at)
        if not self.by or not self.by.isprintable():
            raise ValueError(f"invalid annotation actor 'by': {self.by!r}")

    @property
    def edge(self) -> str:
        """Canonical sln edge ref ``edge:tagged:<target>:<tag>``."""
        return annotation_edge_ref(self.target, self.tag)

    def to_dict(self) -> dict[str, str]:
        return {
            "edge": self.edge,
            "target": self.target,
            "tag": self.tag,
            "state": self.state,
            "at": self.at,
            "by": self.by,
        }

    def to_json_line(self) -> bytes:
        return (
            json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            + b"\n"
        )

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> AnnotationEvent:
        target = raw.get("target")
        tag = raw.get("tag")
        state = raw.get("state")
        at = raw.get("at")
        by = raw.get("by")
        if not (
            isinstance(target, str)
            and isinstance(tag, str)
            and isinstance(state, str)
            and isinstance(at, str)
            and isinstance(by, str)
        ):
            raise ValueError(f"malformed annotation record: {raw!r}")
        if state == "present":
            lit_state: AnnotationState = "present"
        elif state == "absent":
            lit_state = "absent"
        else:
            raise ValueError(f"invalid annotation state: {state!r}")
        ev = cls(target=target, tag=tag, state=lit_state, at=at, by=by)
        edge = raw.get("edge")
        if edge is not None and edge != ev.edge:
            raise ValueError(f"annotation edge {edge!r} does not match {ev.edge!r}")
        return ev


def format_utc_instant(dt: datetime | None = None) -> str:
    """Format a timezone-aware datetime (or current UTC time) as ISO-8601 ``Z``."""
    now = datetime.now(UTC) if dt is None else dt
    if now.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_utc_instant(ts: str) -> datetime:
    """Parse a canonical UTC ISO-8601 ``Z`` timestamp into an aware UTC datetime."""
    if not isinstance(ts, str) or not ts.endswith("Z"):
        raise ValueError(f"timestamp must be UTC ISO-8601 ending in 'Z', got {ts!r}")
    dt = datetime.fromisoformat(ts[:-1] + "+00:00")
    return dt.astimezone(UTC)


def device_log_path(annotations_dir: Path, device: str) -> Path:
    """Return ``<annotations_dir>/<device>.jsonl``."""
    if not device or "/" in device or device in (".", "..") or any(ch.isspace() for ch in device):
        raise ValueError(f"invalid device name: {device!r}")
    return annotations_dir / f"{device}.jsonl"


def append_annotation(
    annotations_dir: Path,
    device: str,
    *,
    target: str,
    tag: str,
    state: AnnotationState,
    by: str,
    at: str | None = None,
) -> AnnotationEvent:
    """Append one annotation event to ``<annotations_dir>/<device>.jsonl`` under flock."""
    ev = AnnotationEvent(
        target=target,
        tag=tag,
        state=state,
        at=at if at is not None else format_utc_instant(),
        by=by,
    )
    append_annotations(annotations_dir, device, [ev])
    return ev


def whole_lines(data: bytes) -> bytes:
    """A log as far as its last whole line. What comes after that was cut off as it was written, or is being written
    just now. So it is not said yet, and whoever writes the next line does away with it. Whoever reads a log, for
    whatever purpose, reads it so."""
    return data[: data.rfind(b"\n") + 1]


def append_annotations(annotations_dir: Path, device: str, events: Iterable[AnnotationEvent]) -> None:
    """Append several, a line at a time and with one wait for the disk. Cut off, it leaves the first of them."""
    annotations_dir.mkdir(parents=True, exist_ok=True)
    with device_log_path(annotations_dir, device).open("a+b") as log:
        fcntl.flock(log, fcntl.LOCK_EX)
        if size := log.seek(0, os.SEEK_END):
            log.seek(size - 1)
            if log.read(1) != b"\n":
                log.seek(0)
                log.truncate(len(whole_lines(log.read())))
        for event in events:
            log.write(event.to_json_line())
            log.flush()
        os.fsync(log.fileno())


def read_device_log(path: Path) -> list[AnnotationEvent]:
    """Read all annotation events from one JSONL log file, as far as its last whole line."""
    if not path.is_file():
        return []
    events: list[AnnotationEvent] = []
    for lineno, raw in enumerate(whole_lines(path.read_bytes()).split(b"\n"), start=1):
        stripped = raw.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped.decode("utf-8"))
        except (ValueError, RecursionError) as exc:
            raise AnnotationLogError(path, lineno, "invalid JSON annotation line") from exc
        if not isinstance(obj, dict):
            raise AnnotationLogError(path, lineno, "expected JSON object")
        try:
            events.append(AnnotationEvent.from_dict(obj))
        except ValueError as exc:
            raise AnnotationLogError(path, lineno, exc) from exc
    return events


def read_annotations(
    annotations_dir: Path, *, account: str | None = None, server: str | None = None
) -> list[AnnotationEvent]:
    """Read all per-device ``*.jsonl`` annotation logs in deterministic file order.

    On a server, ``annotations_dir`` may be an ``account``'s. Its own machines say ``by`` in their own words there (a
    user name, ``cli``), and whoever wrote on them is the account. Only the log of the ``server``, a device too, says
    whom it was signed in as, and keeps what it says; without one named, no log is a server's.
    """
    if not annotations_dir.is_dir():
        return []
    out: list[AnnotationEvent] = []
    for path in sorted(annotations_dir.glob("*.jsonl")):
        if path.is_file():
            events = read_device_log(path)
            if account is not None and (server is None or path.name != f"{server}.jsonl"):
                events = [replace(ev, by=account) for ev in events]
            out.extend(events)
    return out


def _event_rank(ev: AnnotationEvent) -> tuple[datetime, int, str]:
    """Total order for LWW fold: later instant wins, then 'present' > 'absent', then actor."""
    return (parse_utc_instant(ev.at), 1 if ev.state == "present" else 0, ev.by)


def fold_annotations(events: Iterable[AnnotationEvent]) -> dict[tuple[str, str], AnnotationEvent]:
    """Pure, order-independent LWW-element-set fold of annotation events.

    Returns the winning :class:`AnnotationEvent` for each ``(target, tag)``.
    """
    winners: dict[tuple[str, str], AnnotationEvent] = {}
    for ev in events:
        key = (ev.target, ev.tag)
        prev = winners.get(key)
        if prev is None or _event_rank(ev) > _event_rank(prev):
            winners[key] = ev
    return winners


def effective_tags_by_session(events: Iterable[AnnotationEvent]) -> dict[str, dict[str, AnnotationEvent]]:
    """Return ``{target_session_ref: {tag: winning_present_event}}`` for active tags only."""
    folded = fold_annotations(events)
    by_session: dict[str, dict[str, AnnotationEvent]] = {}
    for (target, tag), ev in sorted(folded.items()):
        if ev.state == "present":
            by_session.setdefault(target, {})[tag] = ev
    return by_session
