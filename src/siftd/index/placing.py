"""What people say of projects, put into the index: the project of every conversation, and what is in effect of folders,
repositories and projects themselves.

The rule is :mod:`siftd.index.projects`. All it goes by is in the index, but for what people say, so an account's
conversations are placed anew in one pass over their rows, and no log is read again.
"""

from __future__ import annotations

import functools
import json
import sqlite3
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import replace
from typing import Any

from rawcask import normalize_device

from siftd.annotations import AnnotationEvent
from siftd.ids import parse_target, project_ref, repository_address, session_id
from siftd.index.changes import OldPlace
from siftd.index.projects import Facts, Placed, Said, Touched, place_all, places_over, where_it_ran

_OLD_KINDS = ("legacy", "imported")
_Line = tuple[str, str | None, str | None, str, str]  # the target, the tag or the project, when, and by whom


def _where(row: Mapping[str, Any] | sqlite3.Row, old: OldPlace) -> dict[str, Any]:
    """What is known of where a conversation ran: by the copy whose row this is, and by what siftd.db had of it."""
    return where_it_ran(
        row["workspace_path"],
        # Of a row that was imported from siftd.db, what that said last.
        remote=(old.remote if row["source_kind"] in _OLD_KINDS else None) or row["git_remote"] or old.remote,
        branch=row["said_branch"] or old.branch,
        repository=row["repository"],
    )


def _old_place(row: Mapping[str, Any] | sqlite3.Row) -> OldPlace:
    return OldPlace(row["old_remote"], row["old_branch"])


def ran_in(row: Mapping[str, Any] | sqlite3.Row) -> dict[str, str | None]:
    """Where the conversation of a row ran, as something can be said of that place: the folder, and the address of its
    repository. It is what this conversation's own log says; another one may have run there in another repository."""
    where = _where(row, _old_place(row))
    return {"folder": where["folder"] or where["repository"], "repository": repository_address(where["remote"])}


def facts_by(row: Mapping[str, Any] | sqlite3.Row, old: OldPlace, *, device: str) -> Facts:
    """The facts of a conversation that an index has, or would have: only here are they made. Each is told by one of
    two. ``row`` is what one copy says, the one that is read. ``old`` is what siftd.db had of where it ran, by all the
    sources together that there are of that. So a siftd that has other copies, or fewer such sources, goes by other
    facts, and :class:`siftd.index.query.Copies` makes those out of the same two."""
    by_log = Facts(
        ref=str(row["canonical_ref"]),
        harness=str(row["harness"]),
        external_id=str(row["external_id"]),
        sid=str(row["sid"]),
        device=str(row["source_device"] or normalize_device(device)),
        **_where(row, OldPlace()),
        old=row["source_kind"] in _OLD_KINDS,
        elsewhere=row["received"] is not None,
        sent_by=row["sent_by"],
    )
    with_old = replace(by_log, **_where(row, old)) if any(old) else by_log
    return replace(with_old, by_log=by_log) if with_old != by_log else by_log


def rows_of_facts(conn: sqlite3.Connection, account: str | None) -> Iterable[sqlite3.Row]:
    """What the index has of each of ``account``'s conversations that :func:`facts_by` goes by."""
    return conn.execute(
        "SELECT s.id, s.canonical_ref, s.harness, s.external_id, s.sid, s.source_kind, s.source_device, s.source_ref, "
        "s.received, s.workspace_path, s.git_remote, s.old_remote, s.repository, s.said_branch, s.old_branch, s.title, "
        "l.parent_external_id AS sent_by FROM sessions s "
        "LEFT JOIN session_links l ON l.session_id = s.id AND l.kind = 'subagent' WHERE s.owner IS ?",
        (account,),
    )


def facts_in(rows: Iterable[sqlite3.Row], *, device: str) -> dict[str, Facts]:
    """Where the conversations of ``rows`` ran, by their ids. What is read from ``siftd.db`` itself is of ``device``,
    this machine, as it is once that is imported."""
    return {str(row["id"]): facts_by(row, _old_place(row), device=device) for row in rows}


def facts_of(conn: sqlite3.Connection, account: str | None, *, device: str) -> dict[str, Facts]:
    """Where each of ``account``'s conversations ran, by its id."""
    return facts_in(rows_of_facts(conn, account), device=device)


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


def places_of(conn: sqlite3.Connection, account: str | None, said: Said, *, device: str) -> dict[str, Placed]:
    """The project of each of ``account``'s conversations by the rule, whatever the index has of it."""

    def files_of(sids: Collection[str]) -> Mapping[str, Touched]:
        return touched_by_each(conn, sids)

    return place_all(facts_of(conn, account, device=device), said, files_of)


def _lines(events: Iterable[AnnotationEvent]) -> set[_Line]:
    return {(ev.target, ev.tag, ev.project, ev.at, ev.by) for ev in events}


def _in_effect(said: Said) -> set[_Line]:
    return _lines([*said.rules, *(ev for tags in said.tags.values() for ev in tags.values())])


def _held(conn: sqlite3.Connection, account: str | None) -> set[_Line]:
    rows = conn.execute("SELECT target, tag, project, at, by FROM project_lines WHERE owner IS ?", (account,))
    return {(row[0], row[1], row[2], row[3], row[4]) for row in rows}


def _moved(conn: sqlite3.Connection, account: str | None, places: Mapping[str, Placed]) -> dict[str, str | None]:
    """The conversations that the index has in another project than ``places`` do, or by something else; each with the
    project that it has them in."""
    rows = conn.execute("SELECT id, project, project_by, project_at FROM sessions WHERE owner IS ?", (account,))
    return {str(row[0]): row[1] for row in rows if places[str(row[0])] != Placed(row[1], row[2], row[3])}


def would_place(
    conn: sqlite3.Connection, account: str | None, said: Said, place: str, *, device: str
) -> tuple[Counter[str | None], int]:
    """What :func:`place_sessions` would do with what is ``said``, and nothing is done: how many would be in another
    project, by the one each is in now; and how many of ``account``'s ran in ``place``, a folder or a repository's
    address. Not all of those need go, for more may be said of one, and others may go with them."""
    facts = facts_of(conn, account, device=device)
    places = place_all(facts, said, lambda sids: touched_by_each(conn, sids))
    now = conn.execute("SELECT id, project FROM sessions WHERE owner IS ?", (account,))
    moved = Counter(project for sid, project in now if places[str(sid)].project != project)
    over = functools.cache(lambda *at: place in places_over(*at))
    ran = sum(places[sid].at == place or over(one.folder, one.repository, one.remote) for sid, one in facts.items())
    return moved, ran


def places_stand(conn: sqlite3.Connection, account: str | None, said: Said, *, device: str) -> bool:
    """Whether the index has all that is ``said`` of projects, and every conversation where it is by that."""
    if _held(conn, account) != _in_effect(said):
        return False
    return not _moved(conn, account, places_of(conn, account, said, device=device))


def place_sessions(conn: sqlite3.Connection, account: str | None, said: Said, *, device: str) -> dict[str, str | None]:
    """Put each of ``account``'s conversations where it is by the rule; which of them were elsewhere, or there by
    something else, each with the project it was in."""
    if _held(conn, account) != (lines := _in_effect(said)):
        conn.execute("DELETE FROM project_lines WHERE owner IS ?", (account,))
        conn.executemany(
            "INSERT INTO project_lines (owner, target, tag, project, at, by) VALUES (?, ?, ?, ?, ?, ?)",
            [(account, *line) for line in sorted(lines, key=repr)],
        )
    places = places_of(conn, account, said, device=device)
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


def came_from(row: Mapping[str, Any] | sqlite3.Row) -> dict[str, Any]:
    """Of a row of a copy that nobody but a server for some projects vouches for: that server, and whose it says the
    copy is, as every answer with the conversation has it. Nothing of any other."""
    if row["received"] is None:
        return {}
    return {"came_from": {"server": row["received"], "device": row["source_device"]}}


def project_fields(place: Placed, ref: str, *, account: str | None) -> dict[str, Any]:
    """The project of the conversation ``ref`` as an answer has it: which, by what that is known, and from where, when
    that is not the conversation itself: a folder, a repository's address, or the conversation that sent this one."""
    told: dict[str, Any] = {"project": place.project, "project_by": place.by}
    if place.at is not None and place.at != ref:
        kind, name = parse_target(place.at)
        name = session_id(place.at, account=account) if kind == "session" else name
        told["project_from"] = {"conversation" if kind == "session" else kind: name}
    return told
