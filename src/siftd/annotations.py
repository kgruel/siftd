"""What people say of their conversations: append-only logs, one a device (``annotations/<device>.jsonl``).

Durable state, never stored only in the disposable index: which tags a conversation has, and which project it is in.
Each device appends only to its own ``<device>.jsonl`` file, so copying the files replicates it without conflicts.

Each line is compact canonical JSON, and says one of two things. That something has a tag, or not:
    {"at": "2026-12-09T12:00:00.000000Z", "by": "<actor>", "edge": "edge:tagged:<target>:<tag>",
     "state": "present" | "absent", "tag": "<tag>", "target": "session:<h>/<sid>" | "project:<name>"}
One that was given another name has ``"was": "<the old one>"`` too: that is off since then, and the new one on. It is
one line, so whatever cuts a rename off, each thing has the one tag or the other.
Or which one project it is in:
    {"at": ..., "by": ..., "edge": "edge:placed:<target>", "project": "<name>", "state": "present",
     "target": "session:<h>/<sid>" | "folder:/home/ada/work" | "repository:github.com/acme"}
Where an agent says that of a session, over MCP, the edge is ``edge:placed-by-agent:<target>``. A text that it read may
have talked it into that, so it is never taken for a person's word (:mod:`siftd.index.projects`).
What takes that back is ``"absent"`` with ``"project": null``: it names no project, so that it can be told to a server
that is to hear of some projects only (:mod:`siftd.capture.exchange`).

What is said of a folder or a repository holds for all that is below it, and what is said of a project for every
conversation in it (:mod:`siftd.index.projects`).

Folding the union of all devices' logs uses a commutative, associative, idempotent LWW-element-set ordered by
``(utc_instant, state, by, project)`` per ``(target, tag)`` (add-wins on exact timestamp tie). Of the project of a
target there is one, so there the ``tag`` is None.

A line whose edge is of a kind that this siftd has not heard of was written by a newer one. It is kept and passed on,
and says nothing here (:func:`of_another_kind`). Any other line that is no such record stops the reader.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from siftd.ids import annotation_edge_ref, is_project_name, placement_edge_ref

AnnotationState = Literal["present", "absent"]
_VALID_STATES = ("present", "absent")
_EDGE_KIND = re.compile(r"edge:([a-z][a-z0-9_-]{0,31}):[^\s]+\Z")
_OUR_KINDS = frozenset({"tagged", "placed", "placed-by-agent"})


class AnnotationLogError(ValueError):
    """A line of an annotation log that is no record of one. ``where`` names the line, and nothing of what it says."""

    def __init__(self, path: Path, lineno: int, what: object) -> None:
        self.where = f"{path}:{lineno}"
        super().__init__(f"{self.where}: {what}")


@dataclass(frozen=True)
class AnnotationEvent:
    """One line of a log: that ``target`` has a ``tag`` or not, or, with no ``tag``, which ``project`` it is in. None is
    what takes that back."""

    target: str  # canonical ref: session:<harness>/<sid>, folder:..., repository:... or project:...
    tag: str | None
    state: AnnotationState
    at: str  # UTC ISO-8601 instant ending in 'Z'
    by: str
    project: str | None = None
    by_agent: bool = False  # an agent said so, and no person
    was: str | None = None  # the tag that this one took the place of

    def __post_init__(self) -> None:
        if self.by_agent and self.tag is not None:
            raise ValueError("a line that says a tag does not tell whether an agent said so")
        _ = self.edge
        if self.was is not None:
            annotation_edge_ref(self.target, self.was)
            if self.tag in (None, self.was) or self.state != "present":
                raise ValueError(f"a line says what the tag that is on now was: {self.was!r:.200}")
        if self.state not in _VALID_STATES:
            raise ValueError(f"invalid annotation state: {self.state!r}")
        if self.project is not None and (self.tag is not None or not is_project_name(self.project)):
            raise ValueError(f"invalid project: {self.project!r:.200}")
        if self.tag is None and (self.project is None) != (self.state == "absent"):
            raise ValueError(f"a line says which project, or takes one back and names none: {self.state!r}")
        parse_utc_instant(self.at)
        if not self.by or not self.by.isprintable():
            raise ValueError(f"invalid annotation actor 'by': {self.by!r}")

    @classmethod
    def placing(cls, target: str, project: str | None, *, at: str, by: str, by_agent: bool = False) -> AnnotationEvent:
        """That ``target`` is in ``project``, or with None in none by what was said of it."""
        return cls(target, None, "absent" if project is None else "present", at, by, project, by_agent)

    def each(self) -> tuple[AnnotationEvent, ...]:
        """What it says, of a tag at a time."""
        if self.was is None:
            return (self,)
        return self, AnnotationEvent(self.target, self.was, "absent", self.at, self.by)

    @property
    def edge(self) -> str:
        """Canonical sln edge ref ``edge:tagged:<target>:<tag>``, or ``edge:placed:<target>`` as a person or an agent
        said it."""
        if self.tag is None:
            return placement_edge_ref(self.target, by_agent=self.by_agent)
        return annotation_edge_ref(self.target, self.tag)

    def to_dict(self) -> dict[str, str | None]:
        return {
            "edge": self.edge,
            "target": self.target,
            **({"project": self.project} if self.tag is None else {"tag": self.tag}),
            **({"was": self.was} if self.was is not None else {}),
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
        target, state, at, by = (raw.get(key) for key in ("target", "state", "at", "by"))
        what = raw.get("project" if "project" in raw else "tag")
        if not (isinstance(target, str) and isinstance(state, str) and isinstance(at, str) and isinstance(by, str)):
            raise ValueError(f"malformed annotation record: {raw!r}")
        if ("project" in raw) == ("tag" in raw) or not (isinstance(what, str) or (what is None and "project" in raw)):
            raise ValueError(f"malformed annotation record: {raw!r}")
        was = raw.get("was")
        if "was" in raw and not isinstance(was, str):
            raise ValueError(f"malformed annotation record: {raw!r}")
        if state == "present":
            lit_state: AnnotationState = "present"
        elif state == "absent":
            lit_state = "absent"
        else:
            raise ValueError(f"invalid annotation state: {state!r}")
        tag, project = (None, what) if "project" in raw else (what, None)
        edge = raw.get("edge")
        if edge is None and tag is None:
            raise ValueError("a line that says a project has an edge, which tells a person's word from an agent's")
        was = was if isinstance(was, str) else None
        ev = cls(target, tag, lit_state, at, by, project, by_agent=is_said_by_agent(raw), was=was)
        if edge is not None and edge != ev.edge:
            raise ValueError(f"annotation edge {edge!r} does not match {ev.edge!r}")
        return ev


def is_said_by_agent(raw: Mapping[str, object]) -> bool:
    """Whether a line says for an agent which project something is in."""
    return isinstance(edge := raw.get("edge"), str) and edge.startswith("edge:placed-by-agent:")


def of_another_kind(raw: Mapping[str, object]) -> str | None:
    """The kind of a line that a newer siftd wrote, by the name in its edge; None for one that this siftd knows, or that
    is no whole line: every one says of what, when and by whom."""
    kind = _EDGE_KIND.match(edge) if isinstance(edge := raw.get("edge"), str) else None
    at, by, target = raw.get("at"), raw.get("by"), raw.get("target")
    if kind is None or kind[1] in _OUR_KINDS or not (isinstance(target, str) and isinstance(by, str)):
        return None
    try:
        parse_utc_instant(at if isinstance(at, str) else "")
    except ValueError:
        return None
    return kind[1] if target and by and by.isprintable() else None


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
    """Append several with one wait for the disk. Cut off, it leaves the first of them, each whole."""
    annotations_dir.mkdir(parents=True, exist_ok=True)
    with device_log_path(annotations_dir, device).open("a+b") as log:
        fcntl.flock(log, fcntl.LOCK_EX)
        if size := log.seek(0, os.SEEK_END):
            log.seek(size - 1)
            if log.read(1) != b"\n":
                log.seek(0)
                log.truncate(len(whole_lines(log.read())))
        log.write(b"".join(event.to_json_line() for event in events))
        log.flush()
        os.fsync(log.fileno())


def _records(path: Path) -> Iterator[tuple[int, dict[str, object]]]:
    if not path.is_file():
        return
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
        yield lineno, obj


def read_device_log(path: Path) -> list[AnnotationEvent]:
    """Read all annotation events from one JSONL log file, as far as its last whole line."""
    events: list[AnnotationEvent] = []
    for lineno, record in _records(path):
        if of_another_kind(record) is not None:
            continue
        try:
            events.append(AnnotationEvent.from_dict(record))
        except ValueError as exc:
            raise AnnotationLogError(path, lineno, exc) from exc
    return events


def lines_of_other_kinds(annotations_dir: Path) -> Counter[str]:
    """How many lines a newer siftd wrote that say nothing here, by their kind."""
    logs = sorted(annotations_dir.glob("*.jsonl")) if annotations_dir.is_dir() else []
    return Counter(kind for log in logs for _, record in _records(log) if (kind := of_another_kind(record)))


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


def _event_rank(ev: AnnotationEvent) -> tuple[datetime, int, str, str]:
    """Total order for LWW fold: later instant wins, then 'present' > 'absent', then actor, then the name of the project
    or of the tag that it was."""
    return (parse_utc_instant(ev.at), 1 if ev.state == "present" else 0, ev.by, ev.project or ev.was or "")


def fold_annotations(
    events: Iterable[AnnotationEvent], *, by_agents: bool = False
) -> dict[tuple[str, str | None], AnnotationEvent]:
    """Pure, order-independent LWW-element-set fold of annotation events.

    Returns the winning :class:`AnnotationEvent` for each ``(target, tag)``, and for each target that a person said a
    project of, under ``(target, None)``. ``by_agents``: instead the last that an agent said of each.
    """
    winners: dict[tuple[str, str | None], AnnotationEvent] = {}
    for ev in (said for line in events for said in line.each()):
        if ev.by_agent is not by_agents:
            continue
        key = (ev.target, ev.tag)
        prev = winners.get(key)
        if prev is None or _event_rank(ev) > _event_rank(prev):
            winners[key] = ev
    return winners


def effective_tags_by_session(events: Iterable[AnnotationEvent]) -> dict[str, dict[str, AnnotationEvent]]:
    """Return ``{target_session_ref: {tag: winning_present_event}}`` for active tags only, of those said of the session
    itself: its project's are :attr:`siftd.index.projects.Said.tags`."""
    said = (ev for ev in fold_annotations(events).values() if ev.tag is not None and ev.target.startswith("session:"))
    by_session: dict[str, dict[str, AnnotationEvent]] = {}
    for ev in sorted(said, key=lambda ev: (ev.target, ev.tag or "")):
        if ev.state == "present":
            by_session.setdefault(ev.target, {})[ev.tag or ""] = ev
    return by_session
