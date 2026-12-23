"""Push and pull: what this machine and a siftd server do not have of each other.

A push says first what the server is meant to hold: everything, or the sessions of some projects. A session whose
project is not known is held back and counted, and never sent on a guess.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from rawcask import normalize_device

from siftd.capture.exchange import Chosen, Moved, Side, Store, offered, pull, push
from siftd.capture.vault import classify_vault_source
from siftd.index.query import captures_of
from siftd.surface.erase import ErasedLog, erased_logs
from siftd.surface.ops import CallContext
from siftd.surface.remote import EVERYTHING, Remote, RemoteError


@dataclass(frozen=True)
class Project:
    """A project a server is sent: how many sessions, and the folders and git remotes that go by its name."""

    name: str
    sessions: int
    folders: tuple[str, ...]
    remotes: tuple[str, ...]


@dataclass(frozen=True)
class Choice:
    """The sessions of some projects, and what the choice leaves out for want of knowing."""

    chosen: Chosen
    projects: tuple[Project, ...]
    unknown: tuple[str, ...]  # names that no project here goes by
    held_back: int  # logs of this machine that hold a session of no known project


@dataclass(frozen=True)
class Pushed:
    remote: str
    sessions: int  # whose log grew on the server
    size: int  # bytes; of a dry run, those of the logs without the text they name
    left_out: tuple[tuple[str, str], ...]
    choice: Choice | None = None
    dry_run: bool = False


@dataclass(frozen=True)
class Pulled:
    remote: str
    sessions: int
    size: int
    left_out: tuple[tuple[str, str], ...]
    erased: tuple[ErasedLog, ...] = ()  # conversations erased on the server since the last pull, now gone here too


def choose(
    captures: Iterable[Mapping[str, Any]], names: Collection[str], *, device: str, logs: Collection[str]
) -> Choice:
    """The sessions of the projects ``names``, of what the index says this machine has captured.

    ``logs`` are the sources ``device``, this machine, has in its vault. A log goes only if every session in it is
    known to be of a chosen project. The index lists one copy of a session: another machine's copy of a log of this
    one speaks for it, where the log is named by the session's own id and not by its place on a disk.
    """
    captures = list(captures)
    projects_in: dict[tuple[str, str], list[str | None]] = defaultdict(list)
    in_copies: dict[str, list[str | None]] = defaultdict(list)
    for row in captures:
        projects_in[row["device"], row["source"]].append(row["project"])
        in_copies[row["source"]].append(row["project"])
    for source in logs:
        if (device, source) not in projects_in and source in in_copies and "/path-" not in source:
            projects_in[device, source] = in_copies[source]

    of: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in captures:
        if row["project"] in names:
            of[row["project"]].append(row)
    return Choice(
        chosen=Chosen(
            logs=frozenset(at for at, projects in projects_in.items() if all(project in names for project in projects)),
            captured={row["ref"]: (row["device"], row["source"]) for row in captures},
        ),
        projects=tuple(
            Project(
                name,
                len(rows),
                tuple(sorted({row["folder"] for row in rows})),
                tuple(sorted({row["remote"] for row in rows if row["remote"]})),
            )
            for name, rows in sorted(of.items())
        ),
        unknown=tuple(name for name in names if name not in of),
        held_back=sum(None in projects_in.get((device, source), [None]) for source in logs),
    )


def _session_logs(logs: Iterable[str]) -> set[str]:
    """The sources that are a session's own log, not a file beside one, of the ``logs`` of a device."""
    named = (log.removeprefix("sources/").removesuffix(".jsonl") for log in logs)
    return {source for source in named if (at := classify_vault_source(source)) and at.kind == "primary"}


def _sessions(moved: Moved) -> int:
    return len({(device, source) for device, log in moved.logs for source in _session_logs([log])})


def own_store(ctx: CallContext) -> Store:
    return Store(ctx.vault_dir, ctx.annotations_dir, normalize_device(ctx.device))


def push_to(ctx: CallContext, remote: Remote, side: Side, *, dry_run: bool = False) -> Pushed:
    """Send a server what it is meant to have and has not. Refuses while config.toml does not say what that is."""
    if remote.push is None:
        raise RemoteError(
            f"config.toml does not say what {remote.name} is to get, so nothing was sent. Under "
            f"[sync.remotes.{remote.name}] write\n"
            f'  push = "{EVERYTHING}"         to send every session on this machine, or\n'
            '  push = ["siftd", "notes"]   to send the sessions of the projects you name'
        )
    ours, choice = own_store(ctx), None
    if remote.push != EVERYTHING:
        logs = _session_logs(ours.held(ours.device))
        choice = choose(captures_of(ctx.index_path), remote.push, device=ours.device, logs=logs)
    chosen = choice.chosen if choice else None
    if dry_run:
        tails = [(device, tail) for device, parcel in offered(ours, side, chosen) for tail in parcel.tails]
        moved = Moved(sum(len(tail.data) for _, tail in tails), logs=frozenset((d, tail.log) for d, tail in tails))
    else:
        moved = push(ours, side, chosen)
    return Pushed(remote.name, _sessions(moved), moved.size, moved.left_out, choice, dry_run)


def pull_from(ctx: CallContext, remote: Remote, side: Side) -> Pulled:
    """Take in what a server holds of whoever is signed in and this machine has not: a way to get a lost one back."""
    known = set(erased_logs(ctx.vault_dir, side.device))
    moved = pull(own_store(ctx), side)
    erased = tuple(log for log in erased_logs(ctx.vault_dir, side.device) if log not in known)
    return Pulled(remote.name, _sessions(moved), moved.size, moved.left_out, erased)
