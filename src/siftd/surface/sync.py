"""Push and pull: what this machine and a siftd server do not have of each other.

A push says first what the server is meant to hold: everything, or the sessions of some projects. A session whose
project is not known is held back and counted, and never sent on a guess.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass

from rawcask import normalize_device

from siftd.capture.exchange import Chosen, LeftOut, Moved, Side, Store, offered, pull, push, source_of
from siftd.capture.vault import classify_vault_source
from siftd.index import require_stores
from siftd.index.query import CapturedLog, Placed, captured_logs
from siftd.keys import EVERYTHING
from siftd.surface.erase import ErasedLog, erased_logs, erasures_known
from siftd.surface.ops import CallContext
from siftd.surface.remote import Remote, RemoteError

#: Harnesses that keep the sessions of every project in one file, a database.
_EVERY_PROJECT_IN_ONE = frozenset({"opencode"})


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
    held_back: int  # logs that hold something the index has not read yet, or that is of no known project
    mixed: int  # logs with sessions of these projects and of others


@dataclass(frozen=True)
class Pushed:
    remote: str
    sessions: int  # whose log grew on the server
    size: int  # bytes; of a dry run, those of the logs without the text they name
    left_out: tuple[LeftOut, ...]
    choice: Choice | None = None
    dry_run: bool = False


@dataclass(frozen=True)
class Pulled:
    remote: str
    sessions: int
    size: int
    left_out: tuple[LeftOut, ...]
    erased: tuple[ErasedLog, ...] = ()  # conversations erased on the server since the last pull, now gone here too


def choose(logs: Iterable[CapturedLog], placed: Mapping[str, Placed], names: Collection[str], *, device: str) -> Choice:
    """The sessions of the projects ``names``, of the logs that ``device``, this machine, has captured.

    A log goes whole or not at all. So it goes only if the index has read all of it, and all that is said in it is of
    a chosen project. One that keeps every project of a person never goes: what it was told to delete is still in it.
    """
    goes: set[tuple[str, str]] = set()
    held_back = mixed = 0
    for log in logs:
        projects = set(log.projects)
        if log.source.partition("/")[0] in _EVERY_PROJECT_IN_ONE:
            mixed += not projects.isdisjoint(names)
        elif not log.current or None in projects:
            held_back += 1
        elif projects and projects <= set(names):
            goes.add((device, log.source))
        else:
            mixed += not projects.isdisjoint(names)

    of: dict[str, list[Placed]] = defaultdict(list)
    for place in placed.values():
        if place.project is not None and place.project in names:
            of[place.project].append(place)
    return Choice(
        chosen=Chosen(
            logs=frozenset(goes),
            refs=frozenset(ref for ref, place in placed.items() if place.project in names),
        ),
        projects=tuple(
            Project(
                name,
                len(places),
                tuple(sorted({place.folder for place in places if place.folder})),
                tuple(sorted({place.remote for place in places if place.remote})),
            )
            for name, places in sorted(of.items())
        ),
        unknown=tuple(name for name in names if name not in of),
        held_back=held_back,
        mixed=mixed,
    )


def _sessions(moved: Moved) -> int:
    logs = {(device, classify_vault_source(source_of(log))) for device, log in moved.logs if log.startswith("sources/")}
    return sum(layout is not None and layout.holds_conversation for _, layout in logs)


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
        logs, placed = captured_logs(ctx.index_path, ctx.vault_dir, ours.device)
        choice = choose(logs, placed, remote.push, device=ours.device)
    chosen = choice.chosen if choice else None
    if dry_run:
        tails = [(device, tail) for device, parcel in offered(ours, side, chosen) for tail in parcel.tails]
        moved = Moved(sum(len(tail.data) for _, tail in tails), logs=frozenset((d, tail.log) for d, tail in tails))
    else:
        moved = push(ours, side, chosen)
    return Pushed(remote.name, _sessions(moved), moved.size, moved.left_out, choice, dry_run)


def pull_from(ctx: CallContext, remote: Remote, side: Side) -> Pulled:
    """Take in what a server holds of whoever is signed in and this machine has not: a way to get a lost one back."""
    require_stores(ctx.index_path, vault_dir=ctx.vault_dir)
    known = erasures_known(ctx.vault_dir, side.device)
    moved = pull(own_store(ctx), side)
    erased = tuple(erased_logs(ctx.vault_dir, side.device, after=known))
    return Pulled(remote.name, _sessions(moved), moved.size, moved.left_out, erased)
