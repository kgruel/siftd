"""This machine's running sessions, in the archive's own shapes (``GET /api/v1/live`` and what is under it).

Joins the live board (:mod:`siftd.peek.board`, which reads logs and knows no index) to the index's folds
(:mod:`siftd.index.single`, which knows no logs).
"""

from __future__ import annotations

import threading
from collections.abc import Collection
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from rawcask import normalize_device

from siftd.capture.host import Git
from siftd.ids import normalize_workspace_path, parse_session_ref
from siftd.index._rules import (
    conversation_title,
    format_utc_z,
    opening_of,
    parse_model_name,
    safe_utc_z,
    task_line,
)
from siftd.index.lineage import SentAgent
from siftd.index.projects import Facts, where_it_ran
from siftd.index.query import places_of_running
from siftd.index.single import SessionIndex
from siftd.peek.board import WATCH_S, WINDOW_S, LiveBoard, LiveReading, LiveRow
from siftd.pricing import PricingTable, load_pricing_reference


def _instant(epoch: float) -> str | None:
    return format_utc_z(datetime.fromtimestamp(int(epoch), UTC))


class Archive(NamedTuple):
    """Where a running session's project is asked for."""

    index_path: Path
    annotations_dir: Path
    vault_dir: Path | None
    device: str
    git: Git = Git(keep_s=60)  # which says of the folder of a running conversation what will be captured with its log

    def places(self, running: Collection[Facts]) -> dict[str, dict[str, Any]]:
        return places_of_running(
            self.index_path,
            running,
            annotations_dir=self.annotations_dir,
            vault_dir=self.vault_dir,
            device=self.device,
        )

    def facts(
        self, ref: str, *, folder: str | None, branch: str | None, sent_by: str | None, remote: str | None = None
    ) -> Facts:
        """What is known of where a running session runs, as the archive will know it."""
        harness, sid = parse_session_ref(ref)
        folder = normalize_workspace_path(folder) if folder and folder.strip() else None
        here = self.git.of(Path(folder) if folder is not None else None)
        return Facts(
            ref=ref,
            harness=harness,
            external_id=sid,
            sid=sid,
            device=normalize_device(self.device),
            sent_by=sent_by,
            **where_it_ran(folder, remote=remote or here.git_remote, branch=branch, repository=here.repository),
        )


def _wire(row: LiveRow) -> dict[str, Any]:
    model, _maker = parse_model_name(row.model)
    task = row.attributes.get("agent_description")
    optional = {
        "parent_id": row.parent_id,
        "branch": row.branch,
        "agent_type": row.attributes.get("subagent_type"),
        "agent_description": task,
        "tool": {"name": row.tool, "input": row.tool_input} if row.tool else None,
        "headless": True if row.headless else None,
    }
    return {
        "id": row.session_id,
        "title": conversation_title(row.attributes, opening_of(row.texts, row.asides)),
        "harness": row.harness,
        "workspace": row.workspace_path,
        "model": model,
        "state": row.state,
        "minutes": row.minutes,
        "since": _instant(row.since),
        "grew_at": _instant(row.grew_at),
        "started_at": safe_utc_z(row.started_at),
        "rev": row.rev,
        "turns": row.turns,
        "tokens": row.tokens,
        "open_calls": row.open_calls,
        "running": row.running,
        "said": row.said,
        **{k: v for k, v in optional.items() if v is not None},
    }


class LiveDesk:
    """One per server: the board, and the last few sessions somebody opened, folded once each time they grew."""

    def __init__(self, board: LiveBoard | None = None, *, pricing: PricingTable | None = None, keep: int = 3) -> None:
        self.board = board if board is not None else LiveBoard(open_readings=keep)
        self._pricing, self._keep = pricing, keep
        self._lock = threading.Lock()
        self._folded: dict[str, tuple[LiveReading, SessionIndex]] = {}

    def sessions(self, minutes: float = WINDOW_S / 60, *, archive: Archive | None = None) -> dict[str, Any]:
        """The payload of ``GET /api/v1/live``: every session whose log grew in the last ``minutes``, each with its
        project, by all that the ``archive`` knows."""
        if not 0 < minutes <= WATCH_S / 60:
            raise ValueError(f"minutes must be between 1 and {WATCH_S / 60:.0f}, got {minutes:g}")
        rows = sorted(self.board.rows(minutes * 60), key=lambda r: (-r.since, r.session_id))
        told = [_wire(r) for r in rows]
        if archive is not None:
            running = [
                archive.facts(
                    r.canonical_ref,
                    folder=r.workspace_path,
                    branch=r.branch,
                    sent_by=parse_session_ref(r.parent_ref)[1] if r.parent_ref else None,
                )
                for r in rows
            ]
            places = archive.places(running)
            for one, r in zip(told, rows, strict=True):
                one |= {key: places[r.canonical_ref][key] for key in ("project", "git_remote")}
        return {"live": True, "window_minutes": minutes, "sessions": told}

    def conversation(self, session_id: str, *, archive: Archive | None = None, **asked: Any) -> dict[str, Any] | None:
        """The payload of ``GET /api/v1/conversations/{id}`` for a session as its log stands, or None. Its project, and
        the tags that people gave it or that, are the ``archive``'s to know."""
        with self._lock:
            reading = self.board.reading(session_id)
            if reading is None:
                self._drop(session_id)
                return None
            held = self._folded.pop(session_id, None)
            if held is not None and held[0] is not reading:
                held[1].close()
                held = None
            if held is None:
                if self._pricing is None:
                    self._pricing = PricingTable(load_pricing_reference())
                index = SessionIndex(
                    reading.conversation, harness=reading.harness, pricing=self._pricing, path_key=reading.key
                )
                held = (reading, index)
            self._folded[session_id] = held
            while len(self._folded) > self._keep:
                self._drop(next(iter(self._folded)))
            told = held[1].conversation(**asked, agents=lambda named: self._agents(session_id, named))
            ran = held[1].ran_in()
        if archive is not None:
            here = archive.facts(**ran)
            place = archive.places([here])[here.ref]
            conversation = told["conversation"]
            conversation |= {key: value for key, value in place.items() if key != "said_tags"}
            off = {tag for tag, state in place["said_tags"].items() if state == "absent"}
            conversation["project_tags"] = [tag for tag in place["project_tags"] if tag not in off]
            conversation["tags"] = sorted({*conversation["tags"], *place["said_tags"], *place["project_tags"]} - off)
        return told

    def _agents(self, session_id: str, named: set[str]) -> list[SentAgent]:
        """The agents a session sent out, as far as the logs being written say; and any its calls name, which may
        have ended long since and be in the archive alone, or in none."""
        rows = [r for r in self.board.rows(WATCH_S) if r.parent_id == session_id]
        on_board = [SentAgent(r.session_id, task=task_line(r.attributes.get("agent_description", ""))) for r in rows]
        return on_board + [SentAgent(n) for n in named.difference(r.session_id for r in rows)]

    def event(self, event_id: str, *, neighbors: bool = False) -> dict[str, Any] | None:
        """The payload of ``GET /api/v1/events/{id}`` for an event of a session somebody has open, or None."""
        with self._lock:
            found = (index.event(event_id, neighbors=neighbors) for _reading, index in self._folded.values())
            return next((e for e in found if e is not None), None)

    def _drop(self, session_id: str) -> None:
        if (held := self._folded.pop(session_id, None)) is not None:
            held[1].close()


__all__ = ["Archive", "LiveDesk"]
