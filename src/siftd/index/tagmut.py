"""What people say of conversations and projects, written down for good and put in the index at once.

What is said about a conversation is kept with the account whose conversation it is, whoever says it: a server writes
it into that account's folder, in a log under its own device name, and ``by`` is whom it was signed in as. So is what
somebody says of a folder, a repository's address or a project: it holds for their own conversations, and nobody else's.

A conversation of this machine's own can be spoken of by its reference before the index, or siftd, has seen it: the log
is all that keeps what is said, and it stands on the conversation as soon as that is indexed.

One change may be for several accounts. The index takes back what it did when one of them refuses it, a log does not:
so every log is found and read, and every record made, before the first is written. A record is later than whatever was
said of the same thing before, also where that was said on a machine whose clock is ahead: who speaks last, is heard.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, NamedTuple

from siftd.annotations import (
    AnnotationEvent,
    AnnotationState,
    append_annotations,
    device_log_path,
    effective_tags_by_session,
    fold_annotations,
    format_utc_instant,
    parse_utc_instant,
)
from siftd.ids import parse_target, project_ref
from siftd.index._db import IndexUnavailableError, index_to_change, resolve_session_row, ro_connection
from siftd.index._rules import to_utc
from siftd.index.changes import inc_state_key, parse_inc_state
from siftd.index.placing import place_sessions, project_fields, tags_of_projects, would_place
from siftd.index.projects import Placed, Said
from siftd.index.rebuild import tag_events
from siftd.index.tags import (
    NO_TAGS_ASKED,
    EntityTagOp,
    SessionTagTarget,
    TagFilter,
    TagRow,
    compute_desired_tags,
    diff_session_tags,
    legacy_tags_to_events,
    parse_global_tag_names,
    plan_entity_tag_mutation,
    plan_global_tag_mutation,
    resolve_tag_action,
)
from siftd.paths import account_dirs

_LAST = format_utc_instant(datetime.max.replace(tzinfo=UTC))
_Heard = Mapping[str | None, Sequence[AnnotationEvent]]  # all that is said in each account


class _Word(NamedTuple):
    """What is to be said of one thing, all of it at one instant: of tags, each with whether it is there, and which one
    it ``was`` before that is not; or of the projects that it is in and, by None, that it is in no more."""

    account: str | None
    target: str
    tags: tuple[tuple[str, AnnotationState], ...] = ()
    projects: tuple[str | None, ...] = ()
    was: str | None = None

    def events(self, *, at: str, by: str) -> list[AnnotationEvent]:
        return [
            *(AnnotationEvent(self.target, tag, state, at, by, was=self.was) for tag, state in self.tags),
            *(AnnotationEvent.placing(self.target, project, at=at, by=by) for project in self.projects),
        ]


@dataclass(frozen=True)
class _Logs:
    """Where it is written, and by whom: ``own`` is this machine's own store, and each account's lies under
    ``accounts``."""

    own: Path
    accounts: Path | None
    device: str
    actor: str

    def _folder(self, account: str | None) -> Path:
        if account is None:
            return self.own
        if self.accounts is None:
            raise ValueError(f"the index is over accounts, and the folder that keeps {account!r}'s was not named")
        return account_dirs(self.accounts, account)[1]

    def heard(self, accounts: Iterable[str | None]) -> _Heard:
        """What is said in each account by now."""
        folders = {account: self._folder(account) for account in accounts}
        for folder in folders.values():
            device_log_path(folder, self.device)
        return {account: tag_events(account, folder, (), server=self.device) for account, folder in folders.items()}

    def write(self, words: Iterable[_Word], *, what_can_be: bool = False, dry_run: bool = False) -> _Heard:
        """Write each in its account's log, or refuse before any is written; what is said in those accounts then. For a
        ``dry_run`` nothing is written: that is what would be said.

        Nothing is heard after what somebody dated with the last instant there is. To say something of that is refused
        as well, or with ``what_can_be`` left out."""
        words = list(words)
        heard, now = self.heard(dict.fromkeys(word.account for word in words)), datetime.now(UTC)
        last = {account: fold_annotations(events) for account, events in heard.items()}
        new: dict[str | None, list[AnnotationEvent]] = {account: [] for account in heard}
        for word in words:
            about = {(ev.target, ev.tag) for line in word.events(at=_LAST, by=self.actor) for ev in line.each()}
            said = last[word.account]
            before = [said[key].at for key in about & said.keys()]
            try:
                at = max([now, *(parse_utc_instant(at) + timedelta(microseconds=1) for at in before)])
            except OverflowError:
                if what_can_be:
                    continue
                raise ValueError(f"what is said of {word.target} is dated {_LAST}: nothing comes after that") from None
            new[word.account] += word.events(at=format_utc_instant(at), by=self.actor)
        for account, events in new.items() if not dry_run else ():
            append_annotations(self._folder(account), self.device, events)
        return {account: [*heard[account], *events] for account, events in new.items()}


def _is_another_tag(conn: sqlite3.Connection, logs: _Logs, tag: str, was: str) -> bool:
    """Whether some account has ``tag`` by itself, and not only since it ``was`` renamed: a rename that was cut off, or
    after which more came in with the old name, goes on."""
    has_it = "SELECT s.owner FROM session_tags t JOIN sessions s ON s.id = t.session_id WHERE t.tag = ? "
    owners = conn.execute(f"{has_it}UNION SELECT owner FROM project_lines WHERE tag = ?", (tag, tag)).fetchall()
    said = [fold_annotations(events).values() for events in logs.heard(row[0] for row in owners).values()]
    return any(not any(ev.tag == tag and ev.was == was for ev in lines) for lines in said)


def _tags_used_elsewhere(conn: sqlite3.Connection, tags: Sequence[str], *, exclude_session_id: str) -> set[str]:
    unique_tags = sorted({str(t).strip() for t in tags if str(t).strip()})
    if not unique_tags:
        return set()
    rows = conn.execute(
        "SELECT DISTINCT tag FROM session_tags WHERE session_id != ? AND tag IN (SELECT value FROM json_each(?))",
        (exclude_session_id, json.dumps(unique_tags)),
    )
    return {str(r[0]) for r in rows}


_ROWS = "SELECT s.id, s.owner, s.canonical_ref, s.started_at, s.project FROM sessions s "


def _reconcile(conn: sqlite3.Connection, touched: Iterable[sqlite3.Row], heard: _Heard) -> None:
    """Make the tags of ``touched`` sessions what is now said of each, and of its project, in its account."""
    by_account: dict[str | None, dict[str, SessionTagTarget]] = {}
    for row in touched:
        target = SessionTagTarget(str(row["canonical_ref"]), str(row["started_at"]))
        by_account.setdefault(row["owner"], {})[str(row["id"])] = target
    for account, targets in by_account.items():
        _reconcile_session_tags(conn, account, targets, heard[account])


def _reconcile_session_tags(
    conn: sqlite3.Connection,
    account: str | None,
    targets: Mapping[str, SessionTagTarget],
    events: Sequence[AnnotationEvent],
) -> None:
    sids = sorted(targets)
    existing = {
        (str(r["session_id"]), str(r["tag"])): TagRow(
            source=r["source"], applied_at=str(r["applied_at"]), applied_by=str(r["applied_by"])
        )
        for r in conn.execute(
            "SELECT session_id, tag, source, applied_at, applied_by FROM session_tags "
            "WHERE session_id IN (SELECT value FROM json_each(?))",
            (json.dumps(sids),),
        )
    }
    touched_crefs = {t.canonical_ref for t in targets.values()}
    legacy_events, derived = _by_itself(conn, account, targets, existing)
    desired = compute_desired_tags(
        targets,
        events=[ev for ev in (*legacy_events, *events) if ev.target in touched_crefs],
        derived=derived,
        of_projects=tags_of_projects(conn, account, Said.of(events), sids=sids),
    )
    diff = diff_session_tags(existing, desired)
    if diff.to_delete:
        conn.executemany("DELETE FROM session_tags WHERE session_id = ? AND tag = ?", diff.to_delete)
    if diff.to_upsert:
        conn.executemany(
            "INSERT OR REPLACE INTO session_tags (session_id, tag, source, applied_at, applied_by) "
            "VALUES (?, ?, ?, ?, ?)",
            diff.to_upsert,
        )


def _by_itself(
    conn: sqlite3.Connection,
    account: str | None,
    targets: Mapping[str, SessionTagTarget],
    existing: Mapping[tuple[str, str], TagRow],
) -> tuple[list[AnnotationEvent], dict[str, set[str]]]:
    """The tags that each of ``targets`` has without anybody saying so here: those people gave it in ``siftd.db``, and
    siftd's own. Without a record of them, by the rows that ``existing`` has of them."""
    meta_row = conn.execute("SELECT value FROM index_meta WHERE key = ?", (inc_state_key(account),)).fetchone()
    inc_state = parse_inc_state(str(meta_row[0]) if meta_row is not None else None)
    derived: dict[str, set[str]] = {}
    if inc_state is not None:
        for tags_of in (inc_state["derived"], inc_state["legacy_derived"]):
            for sid in targets.keys() & tags_of.keys():
                derived.setdefault(sid, set()).update(tags_of[sid])
        crefs = {target.canonical_ref for target in targets.values()}
        rows = [row for row in inc_state["legacy_tags"] if len(row) >= 4 and str(row[0]) in crefs]
        return legacy_tags_to_events(rows), derived
    legacy_events = []
    for (sid, tag), row in existing.items():
        if row.source == "derived":
            derived.setdefault(sid, set()).add(tag)
        elif row.source == "user" and row.applied_by == "legacy":
            ref = targets[sid].canonical_ref
            legacy_events.append(AnnotationEvent(ref, tag, "present", row.applied_at, row.applied_by))
    return legacy_events, derived


def _mutate_entity_tags(
    conn: sqlite3.Connection,
    logs: _Logs,
    action: Literal["apply", "remove"],
    entity_id: str | None,
    tags: Sequence[str],
) -> dict[str, object]:
    if not entity_id:
        raise ValueError("entity_id is required")
    if (row := resolve_session_row(conn, entity_id)) is None:
        raise FileNotFoundError("no matching entities found")
    ops = _plan_for(conn, row, action, tags)
    if said := tuple((op.tag, op.event_state) for op in ops if op.event_state is not None):
        _reconcile(conn, [row], logs.write([_Word(row["owner"], str(row["canonical_ref"]), said)]))
    return {"action": action, "results": _results(ops)}


def _plan_for(
    conn: sqlite3.Connection, row: sqlite3.Row, action: Literal["apply", "remove"], tags: Sequence[str]
) -> tuple[EntityTagOp, ...]:
    sess_id = str(row["id"])
    return plan_entity_tag_mutation(
        action,
        canonical_ref=str(row["canonical_ref"]),
        tags=tags,
        present_tags={str(r[0]) for r in conn.execute("SELECT tag FROM session_tags WHERE session_id = ?", (sess_id,))},
        used_elsewhere=_tags_used_elsewhere(conn, tags, exclude_session_id=sess_id) if action == "remove" else set(),
    )


def _results(ops: Iterable[EntityTagOp]) -> list[dict[str, object]]:
    return [{"tag": op.tag, "status": op.status, "count": op.count} for op in ops]


def _mutate_own_tags(
    conn: sqlite3.Connection | None, logs: _Logs, action: Literal["apply", "remove"], ref: str, tags: Sequence[str]
) -> dict[str, object]:
    """Tag this machine's own conversation ``ref``, whether or not it is in the index.

    A tag taken off is written down also where nothing shows it: the index may be about to put it on, as one of
    siftd's own or from another machine's log, and it stays off all the same.
    """
    row = None
    if conn is not None:
        row = conn.execute("SELECT * FROM sessions WHERE canonical_ref = ? AND owner IS NULL", (ref,)).fetchone()
    if conn is not None and row is not None:
        ops = _plan_for(conn, row, action, tags)
    else:
        present = effective_tags_by_session(logs.heard([None])[None]).get(ref, {}).keys()
        ops = plan_entity_tag_mutation(
            action, canonical_ref=ref, tags=tags, present_tags=present, used_elsewhere=set(tags)
        )
    state: AnnotationState = "present" if action == "apply" else "absent"
    heard = logs.write([_Word(None, ref, tuple((op.tag, state) for op in ops))])
    if conn is not None and row is not None:
        _reconcile(conn, [row], heard)
    return {"action": action, "conversation": ref, "indexed": row is not None, "results": _results(ops)}


def _mutate_global_tag(
    conn: sqlite3.Connection,
    logs: _Logs,
    action: Literal["rename", "delete"],
    old_name: str | None,
    new_name: str | None,
    tag_name: str | None,
) -> dict[str, object]:
    """A tag that comes with a project is changed there, once, and not on each conversation in it. Where the project's
    hid one that siftd itself gives, that has to go too.

    Cut off, each has the one name or the other, and doing it again does the rest. The answer goes by what is so then:
    it is ``partly`` done where somebody's line cannot be answered (:meth:`_Logs.write`)."""
    src, dst = parse_global_tag_names(action, old_name=old_name, new_name=new_name, tag_name=tag_name)
    projects = conn.execute("SELECT owner, target FROM project_lines WHERE tag = ? ORDER BY owner, target", (src,))
    of_projects = [(row["owner"], str(row["target"])) for row in projects]
    tagged = conn.execute(
        "SELECT s.id, s.owner, s.canonical_ref, s.started_at, st.source FROM session_tags st JOIN sessions s "
        "ON s.id = st.session_id WHERE st.tag = ? ORDER BY s.id",
        (src,),
    ).fetchall()
    targets = [(str(row["id"]), str(row["canonical_ref"])) for row in tagged] + [("", ref) for _, ref in of_projects]
    dst_used = _is_another_tag(conn, logs, dst, src) if (dst is not None and dst != src and targets) else False
    plan = plan_global_tag_mutation(action, src=src, dst=dst, targets=targets, dst_used=dst_used)
    if not plan.apply_writes:
        return dict(plan.response)

    def off(owner: str | None, ref: str) -> _Word:
        return _Word(owner, ref, ((src, "absent"),))

    def changed(owner: str | None, ref: str) -> _Word:
        return off(owner, ref) if dst is None else _Word(owner, ref, ((dst, "present"),), was=src)

    from_project = [row for row in tagged if row["source"] == "project"]
    hidden = _hidden_by_projects(conn, from_project, src)
    words = _exceptions(conn, logs, src, dst, {owner for owner, _ in of_projects}, from_project) if dst else []
    words += [changed(owner, ref) for owner, ref in of_projects]
    for row in tagged:
        if row["source"] != "project" or row["id"] in hidden:
            words.append((off if row["source"] == "project" else changed)(row["owner"], str(row["canonical_ref"])))
    heard = logs.write(words, what_can_be=True)
    _keep_lines(conn, logs, heard)
    _reconcile(conn, [*tagged, *_in_projects(conn, of_projects)], heard)
    now = {account: fold_annotations(events) for account, events in heard.items()}
    left = sum((ev := now[w.account].get((w.target, src))) is None or ev.state == "present" for w in words)
    return {**plan.response, "status": "partly", "left": left} if left else dict(plan.response)


def _exceptions(
    conn: sqlite3.Connection,
    logs: _Logs,
    src: str,
    dst: str,
    accounts: Collection[str | None],
    from_project: Iterable[sqlite3.Row],
) -> list[_Word]:
    """What is to be said before a project's ``src`` is renamed to ``dst``, so that those have the new name that had
    the old one, and nobody else: what was said of a conversation itself goes before what its project is tagged. One
    that the old name was taken off goes without the new one too, and one that the new name was once taken off gets it
    by itself."""
    words: list[_Word] = []
    rows = conn.execute(
        "SELECT s.owner, s.canonical_ref FROM session_tags t JOIN sessions s ON s.id = t.session_id WHERE t.tag = ?",
        (dst,),
    )
    have_it = {(owner, str(ref)) for owner, ref in rows}
    for account, events in logs.heard(accounts).items():
        said = fold_annotations(events)
        words += [
            _Word(account, ref, ((dst, "absent"),))
            for (ref, tag), last in said.items()
            if tag == src and last.state == "absent" and ref.startswith("session:")
            if (ref, dst) not in said and (account, ref) not in have_it
        ]
        words += [
            _Word(account, ref, ((dst, "present"),), was=src)
            for row in from_project
            if row["owner"] == account and (ref := str(row["canonical_ref"]), dst) in said
        ]
    return words


def tagged_and_not_indexed(
    index_path: Path, annotations_dir: Path, device: str, *, tags: TagFilter = NO_TAGS_ASKED, since: datetime
) -> int:
    """How many conversations were tagged after ``since``, those that ``tags`` keeps, that the index does not have.
    ``since`` keeps out those that never come: a tag stays in its log when the conversation is erased."""
    tagged = effective_tags_by_session(tag_events(None, annotations_dir, (), server=device))
    waiting = {
        ref
        for ref, by_name in tagged.items()
        if tags.keeps(by_name.keys()) and any(to_utc(said.at) >= since for said in by_name.values())
    }
    if not waiting:
        return 0
    with ro_connection(index_path) as conn:
        there = conn.execute(
            "SELECT canonical_ref FROM sessions WHERE canonical_ref IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(waiting)),),
        )
        return len(waiting - {str(r[0]) for r in there})


def _hidden_by_projects(conn: sqlite3.Connection, rows: Sequence[sqlite3.Row], tag: str) -> set[str]:
    """Those of ``rows``, where ``tag`` comes with the project, that would have it from siftd itself without that."""
    hidden: set[str] = set()
    for account in {row["owner"] for row in rows}:
        targets = {
            str(row["id"]): SessionTagTarget(str(row["canonical_ref"]), str(row["started_at"]))
            for row in rows
            if row["owner"] == account
        }
        _, derived = _by_itself(conn, account, targets, {})
        hidden |= {sid for sid, tags in derived.items() if tag in tags}
    return hidden


def _in_projects(conn: sqlite3.Connection, projects: Iterable[tuple[str | None, str]]) -> Iterator[sqlite3.Row]:
    """The conversations in each project, by its account and reference."""
    for account, ref in projects:
        yield from conn.execute(f"{_ROWS}WHERE s.owner IS ? AND s.project = ?", (account, parse_target(ref)[1]))


def _keep_lines(conn: sqlite3.Connection, logs: _Logs, heard: _Heard) -> dict[str | None, dict[str, str | None]]:
    """Have the index say what is now said of projects, and put each conversation where it is by that; which of each
    account were elsewhere, or there by something else, each with the project it was in."""
    return {
        account: place_sessions(conn, account, Said.of(events), device=logs.device) for account, events in heard.items()
    }


def _follow(conn: sqlite3.Connection, logs: _Logs, heard: _Heard, projects: Collection[str] = ()) -> int:
    """Put in the index what was just said of projects, with the tags of the conversations that moved, and of all that
    are in ``projects``, by reference; how many are in another project than before."""
    was = {sid: project for of in _keep_lines(conn, logs, heard).values() for sid, project in of.items()}
    rows = conn.execute(f"{_ROWS}WHERE s.id IN (SELECT value FROM json_each(?))", (json.dumps([*was]),)).fetchall()
    _reconcile(conn, [*rows, *_in_projects(conn, ((account, ref) for account in heard for ref in projects))], heard)
    return sum(row["project"] != was[str(row["id"])] for row in rows)


def apply_tag_mutation(
    *,
    index_path: Path,
    annotations_dir: Path,
    device: str,
    actor: str,
    action: str,
    tags: Sequence[str] = (),
    entity_id: str | None = None,
    own_ref: str | None = None,
    old_name: str | None = None,
    new_name: str | None = None,
    tag_name: str | None = None,
    state: AnnotationState | None = None,
    accounts_dir: Path | None = None,
) -> dict[str, object]:
    """Durably append annotation event(s) to ``<device>.jsonl`` and update live index under lock.

    The log is in the folder of the account whose conversation it is, under ``accounts_dir``; for a conversation of
    nobody's, in ``annotations_dir``. A tag that is
    renamed or deleted is so for everybody's conversations, each in its own account's folder.

    A conversation is found in the index by ``entity_id``. ``own_ref`` is the whole reference of one of this machine's
    own instead, and it need not be in the index, nor the index be there: what is said of it is the same either way.
    """
    eff_action = resolve_tag_action(action, state)
    logs = _Logs(annotations_dir, accounts_dir, device, actor)
    if own_ref is None and not index_path.is_file():
        raise IndexUnavailableError("there is no index yet; run 'siftd ingest' to make it")
    with index_to_change(index_path, may_lack=own_ref is not None) as conn:
        if own_ref is not None:
            if entity_id is not None or eff_action not in ("apply", "remove"):
                raise ValueError("own_ref names one conversation, to put tags on or take them off")
            return _mutate_own_tags(conn, logs, eff_action, own_ref, tags)
        assert conn is not None
        if eff_action in ("apply", "remove"):
            return _mutate_entity_tags(conn, logs, eff_action, entity_id, tags)
        return _mutate_global_tag(conn, logs, eff_action, old_name, new_name, tag_name)


def _said_directly(heard: _Heard, account: str | None, target: str) -> str | None:
    """The project that is said of ``target`` itself."""
    last = fold_annotations(event for event in heard[account] if event.target == target).get((target, None))
    return last.project if last is not None else None


def _placing(heard: _Heard, account: str | None, target: str, project: str | None) -> _Word | None:
    """What is to be said so that ``target`` is in ``project``, or with None in none by a word of its own; None when
    that is said already. Whatever was said before is taken back at the same instant, also by a machine that has not
    heard of it: a server that is not to hear of this project still hears that another is over
    (:mod:`siftd.capture.exchange`)."""
    if _said_directly(heard, account, target) == project:
        return None
    return _Word(account, target, projects=(None,) if project is None else (None, project))


def _found(conn: sqlite3.Connection, ids: Iterable[str], only_of: str | None) -> list[sqlite3.Row]:
    """The conversations that ``ids`` name, each once, or a refusal of them all."""
    rows: dict[str, sqlite3.Row] = {}
    for one in ids:
        if (row := resolve_session_row(conn, one)) is None:
            raise FileNotFoundError(f"no conversation is called {one!r:.80}, so nothing was said of any")
        if only_of is not None and row["owner"] != only_of:
            raise PermissionError("only its owner may say which project a conversation is in: nothing was said of any")
        rows[str(row["id"])] = row
    return list(rows.values())


def say_project(
    *,
    index_path: Path,
    annotations_dir: Path,
    device: str,
    actor: str,
    project: str | None,
    conversations: Sequence[str] = (),
    own_ref: str | None = None,
    places: Sequence[str] = (),
    accounts_dir: Path | None = None,
    only_of: str | None = None,
) -> dict[str, Any]:
    """Say that ``conversations`` and ``places`` are in ``project``, all of them or none; with None, that what was said
    of each before holds no more, and it is where it is without that.

    A conversation is found in the index by its id; ``own_ref`` is the whole reference of one of this machine's own
    instead, which need not be in there. A place is the reference of a folder or of a repository's address, with all
    that is below it. It is one of the conversations of ``only_of``, who may say nothing of anybody else's; without
    that, of this machine's own.

    The answer: how many of them something was ``changed`` of, where each conversation is now, how many conversations
    ``moved`` to another project in all, and whether the index has it (``indexed``): it lacks one that it has not read
    yet, and one that this siftd cannot read has nothing until the next ingest.
    """
    if project is not None:
        project_ref(project)
    if not (conversations or own_ref or places):
        raise ValueError("name the conversations, the folder or the repository that this is about")
    logs = _Logs(annotations_dir, accounts_dir, device, actor)
    with index_to_change(index_path, may_lack=not conversations) as conn:
        rows = _found(conn, conversations, only_of) if conn is not None else []
        about = [(row["owner"], str(row["canonical_ref"])) for row in rows]
        about += [(only_of, ref) for ref in (*([own_ref] if own_ref else ()), *places)]
        heard = logs.heard(dict.fromkeys(account for account, _ in about))
        words = [word for account, ref in about if (word := _placing(heard, account, ref, project)) is not None]
        moved = 0
        if words:
            heard = logs.write(words)
            moved = _follow(conn, logs, heard) if conn is not None else 0
        told = [
            {
                "id": str(row["id"]),
                **project_fields(Placed(row["project"], row["project_by"], row["project_at"]), ref, account=account),
            }
            for account, ref in about
            if conn is not None and ref not in places
            for row in conn.execute("SELECT * FROM sessions WHERE canonical_ref = ? AND owner IS ?", (ref, account))
        ]
    indexed = conn is not None and len(told) == len(about) - len(places)
    return {"project": project, "changed": len(words), "moved": moved, "conversations": told, "indexed": indexed}


def if_said_of(
    place: str,
    *,
    index_path: Path,
    annotations_dir: Path,
    device: str,
    actor: str,
    project: str | None,
    accounts_dir: Path | None = None,
    only_of: str | None = None,
) -> dict[str, Any]:
    """What :func:`say_project` would do of one ``place``, by the rule it goes by, and nothing is said.

    The answer has its ``changed`` and ``moved``, ``from`` which projects these would come, and how many of theirs
    ``ran`` in the place or below it."""
    if project is not None:
        project_ref(project)
    logs = _Logs(annotations_dir, accounts_dir, device, actor)
    with ro_connection(index_path) as conn:
        heard = logs.heard([only_of])
        word = _placing(heard, only_of, place, project)
        if word is not None:
            heard = logs.write([word], dry_run=True)
        moved, ran = would_place(conn, only_of, Said.of(heard[only_of]), place, device=device)
    return {
        "project": project,
        "changed": int(word is not None),
        "moved": moved.total(),
        "from": [{"project": was, "conversations": count} for was, count in moved.most_common()],
        "ran": ran,
        "dry_run": True,
    }


def tag_project(
    *,
    index_path: Path,
    annotations_dir: Path,
    device: str,
    actor: str,
    project: str,
    tags: Sequence[str],
    action: Literal["apply", "remove"] = "apply",
    accounts_dir: Path | None = None,
    only_of: str | None = None,
) -> dict[str, Any]:
    """Put tags on a project, or take them off: they are on every conversation in it, also on those that come later,
    but for one that says itself that a tag is not on it. The conversations are those of ``only_of``, or without that
    this machine's own. ``count`` says on how many a tag came, or from how many it went."""
    target, cleaned = project_ref(project), list(dict.fromkeys(str(tag).strip() for tag in tags if str(tag).strip()))
    if not cleaned:
        raise ValueError("tags must be non-empty")
    if action not in ("apply", "remove"):
        raise ValueError(f"unsupported tag action: {action!r}")
    logs = _Logs(annotations_dir, accounts_dir, device, actor)

    def with_tags(conn: sqlite3.Connection | None) -> dict[str, int]:
        rows = (
            conn.execute(
                "SELECT tag, COUNT(*) FROM session_tags WHERE tag IN (SELECT value FROM json_each(?)) GROUP BY tag",
                (json.dumps(cleaned),),
            )
            if conn is not None
            else ()
        )
        return {str(tag): int(count) for tag, count in rows}

    with index_to_change(index_path, may_lack=True) as conn:
        heard = logs.heard([only_of])
        last = fold_annotations(event for event in heard[only_of] if event.target == target)
        on = {tag for (_, tag), event in last.items() if event.state == "present"}
        state: AnnotationState = "present" if action == "apply" else "absent"
        new = tuple((tag, state) for tag in cleaned if (tag in on) is (action == "remove"))
        before = with_tags(conn)
        if new:
            heard = logs.write([_Word(only_of, target, new)])
            if conn is not None:
                _follow(conn, logs, heard, [target])
        after = with_tags(conn)
    status = {"apply": "applied", "remove": "removed"}[action]
    results = [
        {
            "tag": tag,
            "status": status if action == "apply" or tag in on else "not_found",
            "count": abs(after.get(tag, 0) - before.get(tag, 0)),
        }
        for tag in cleaned
    ]
    return {"project": project, "action": action, "results": results, "indexed": conn is not None}
