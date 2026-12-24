"""What people say of projects, put into the index: the project of every conversation, and what is in effect of folders,
repositories and projects themselves.

The rule is :mod:`siftd.index.projects`. All it goes by is in the index, but for what people say, so an account's
conversations are placed anew in one pass over their rows, and no log is read again.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Iterable, Mapping
from pathlib import Path
from typing import Any

from rawcask import normalize_device

from siftd.annotations import AnnotationEvent
from siftd.capture.vault import returned_logs
from siftd.ids import parse_target, project_ref, session_id
from siftd.index.projects import NO_BRANCH, Facts, Placed, Said, Touched, place_all

_OLD_KINDS = ("legacy", "imported")
_Line = tuple[str, str | None, str | None, str, str]  # the target, the tag or the project, when, and by whom


def in_repository(branch: str | None, repository: str | None = None) -> bool | None:
    """Whether a conversation ran in a repository: by the branch its log names, or by what git said of its folder when
    the log was captured, which is no text where there is none. None when neither says."""
    if branch and branch != NO_BRANCH:
        return True
    return False if branch or repository == "" else None if repository is None else True


def facts_of(conn: sqlite3.Connection, account: str | None, *, device: str, vault_dir: Path | None) -> dict[str, Facts]:
    """Where each of ``account``'s conversations ran, by its id. What is read from ``siftd.db`` itself is of ``device``,
    this machine, as it is once that is imported."""
    came_back = returned_logs(vault_dir)
    rows = conn.execute(
        "SELECT s.id, s.canonical_ref, s.harness, s.external_id, s.sid, s.source_kind, s.source_device, s.source_ref, "
        "s.workspace_path, s.git_remote, s.old_remote, s.repository, s.branch, "
        "l.parent_external_id AS sent_by FROM sessions s "
        "LEFT JOIN session_links l ON l.session_id = s.id AND l.kind = 'subagent' WHERE s.owner IS ? ORDER BY s.id",
        (account,),
    )
    here = normalize_device(device)
    return {
        str(row["id"]): Facts(
            ref=str(row["canonical_ref"]),
            harness=str(row["harness"]),
            external_id=str(row["external_id"]),
            sid=str(row["sid"]),
            device=str(row["source_device"] or here),
            folder=row["workspace_path"],
            # Of a row that was imported from siftd.db, what that said last.
            remote=(row["old_remote"] if row["source_kind"] in _OLD_KINDS else None)
            or row["git_remote"]
            or row["old_remote"],
            repository=row["repository"] or None,
            in_repository=in_repository(row["branch"], row["repository"]),
            old=row["source_kind"] in _OLD_KINDS,
            elsewhere=(row["source_device"], row["source_ref"]) in came_back,
            sent_by=row["sent_by"],
        )
        for row in rows
    }


def touched_by_each(conn: sqlite3.Connection, sids: Collection[str]) -> dict[str, list[tuple[str, bool]]]:
    """The files that each of ``sids`` read or changed, and which."""
    touched: dict[str, list[tuple[str, bool]]] = {}
    for sid, path, changed in conn.execute(
        "SELECT session_id, path, edits + writes > 0 FROM session_files "
        "WHERE session_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(sids)),),
    ):
        touched.setdefault(str(sid), []).append((str(path), bool(changed)))
    return touched


def places_of(
    conn: sqlite3.Connection, account: str | None, said: Said, *, device: str, vault_dir: Path | None
) -> dict[str, Placed]:
    """The project of each of ``account``'s conversations by the rule, whatever the index has of it."""

    def files_of(sids: Collection[str]) -> Mapping[str, Touched]:
        return touched_by_each(conn, sids)

    return place_all(facts_of(conn, account, device=device, vault_dir=vault_dir), said, files_of)


def _lines(events: Iterable[AnnotationEvent]) -> set[_Line]:
    return {(ev.target, ev.tag, ev.project, ev.at, ev.by) for ev in events}


def _in_effect(said: Said) -> set[_Line]:
    return _lines([*said.rules, *(ev for tags in said.tags.values() for ev in tags.values())])


def _held(conn: sqlite3.Connection, account: str | None) -> set[_Line]:
    rows = conn.execute("SELECT target, tag, project, at, by FROM project_lines WHERE owner IS ?", (account,))
    return {(row[0], row[1], row[2], row[3], row[4]) for row in rows}


def _moved(conn: sqlite3.Connection, account: str | None, places: Mapping[str, Placed]) -> list[str]:
    """The conversations that the index has in another project than ``places`` do, or by something else."""
    rows = conn.execute("SELECT id, project, project_by, project_at FROM sessions WHERE owner IS ?", (account,))
    return [str(row[0]) for row in rows if places[str(row[0])] != Placed(row[1], row[2], row[3])]


def places_stand(
    conn: sqlite3.Connection, account: str | None, said: Said, *, device: str, vault_dir: Path | None
) -> bool:
    """Whether the index has all that is ``said`` of projects, and every conversation where it is by that."""
    if _held(conn, account) != _in_effect(said):
        return False
    return not _moved(conn, account, places_of(conn, account, said, device=device, vault_dir=vault_dir))


def place_sessions(
    conn: sqlite3.Connection, account: str | None, said: Said, *, device: str, vault_dir: Path | None
) -> list[str]:
    """Put each of ``account``'s conversations where it is by the rule; which of them were elsewhere."""
    if _held(conn, account) != (lines := _in_effect(said)):
        conn.execute("DELETE FROM project_lines WHERE owner IS ?", (account,))
        conn.executemany(
            "INSERT INTO project_lines (owner, target, tag, project, at, by) VALUES (?, ?, ?, ?, ?, ?)",
            [(account, *line) for line in sorted(lines, key=repr)],
        )
    places = places_of(conn, account, said, device=device, vault_dir=vault_dir)
    moved = _moved(conn, account, places)
    conn.executemany(
        "UPDATE sessions SET project = ?, project_by = ?, project_at = ? WHERE id = ?",
        [(place.project, place.by, place.at, sid) for sid in moved for place in (places[sid],)],
    )
    return moved


def tags_of_projects(
    conn: sqlite3.Connection, account: str | None, said: Said, *, sids: Collection[str] | None = None
) -> dict[str, Mapping[str, AnnotationEvent]]:
    """What the project of each conversation is tagged, where it has a tag: of all of ``account``'s, or of ``sids``."""
    if not said.tags:
        return {}
    only = "" if sids is None else " AND id IN (SELECT value FROM json_each(?))"
    rows = conn.execute(
        f"SELECT id, project FROM sessions WHERE owner IS ? AND project IN (SELECT value FROM json_each(?)){only}",
        (account, json.dumps(sorted(said.tags)), *(() if sids is None else (json.dumps(sorted(sids)),))),
    )
    return {str(sid): said.tags[project] for sid, project in rows}


def tags_of_project(conn: sqlite3.Connection, account: str | None, project: str | None) -> set[str]:
    """What ``project`` is tagged."""
    try:
        target = project_ref(project or "")
    except ValueError:  # a folder's name that no project can be given
        return set()
    rows = conn.execute(
        "SELECT tag FROM project_lines WHERE owner IS ? AND target = ? AND tag IS NOT NULL", (account, target)
    )
    return {str(tag) for (tag,) in rows}


def told_of(place: Placed, ref: str, *, account: str | None) -> dict[str, Any]:
    """The project of the conversation ``ref`` as an answer has it: which, by what that is known, and from where, when
    that is not the conversation itself: a folder, a repository's address, or the conversation that sent this one."""
    told: dict[str, Any] = {"project": place.project, "project_by": place.by}
    if place.at is not None and place.at != ref:
        kind, name = parse_target(place.at)
        name = session_id(place.at, account=account) if kind == "session" else name
        told["project_from"] = {"conversation" if kind == "session" else kind: name}
    return told
