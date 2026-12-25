"""Push and pull: what this machine and a siftd server do not have of each other.

A push says first what the server is meant to hold: everything, or the conversations of some projects. Which project
one is in goes by what people say and by the repository it ran in. Where that is a guess, the conversation is held
back and counted. Its tags have no say in it, and neither has the server.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field

from rawcask import normalize_device

from siftd.capture.exchange import Chosen, LeftOut, Moved, Side, Store, offered, pull, push, source_of
from siftd.capture.vault import classify_vault_source, received_logs
from siftd.ids import session_id
from siftd.index import require_stores
from siftd.index.projects import KNOWN
from siftd.index.query import CapturedLog, OwnConversation, captured_logs
from siftd.surface.erase import ErasedLog, erased_logs
from siftd.surface.ops import CallContext
from siftd.surface.remote import EVERYTHING, Remote, RemoteError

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
class Guess:
    """A conversation that looks like one of a project a server is sent. Its log is not sent on that."""

    id: str
    title: str
    project: str
    project_by: str
    folder: str | None


@dataclass(frozen=True)
class Choice:
    """The sessions of some projects, and what the choice leaves out for want of knowing."""

    chosen: Chosen
    projects: tuple[Project, ...]
    unknown: tuple[str, ...]  # names that no project here goes by
    unread: int  # logs that hold something the index has not read
    mixed: int  # logs with sessions of these projects and of others
    guesses: tuple[Guess, ...]  # those that are kept from going by nothing else
    in_none: int  # logs of a conversation that is in no project


@dataclass(frozen=True)
class Pushed:
    remote: str
    sessions: int  # whose log grew on the server
    size: int  # bytes; of a dry run, those of the logs without the text they name
    left_out: tuple[LeftOut, ...]
    choice: Choice | None = None
    dry_run: bool = False
    not_own: Mapping[str, int] = field(default_factory=dict)  # by the server that alone says they are this machine's


@dataclass(frozen=True)
class Pulled:
    remote: str
    sessions: int
    size: int
    left_out: tuple[LeftOut, ...]
    erased: tuple[ErasedLog, ...] = ()  # conversations that were here, and went as they were erased elsewhere
    # What was not taken in from a server that is sent some projects. It has no say in the first, does not speak for
    # this machine, and adds nothing to what is here from elsewhere (siftd.capture.exchange).
    not_heard: int = 0  # how often it says which project something is in
    in_our_name: int = 0  # tags in this machine's name that this machine did not give
    not_theirs: int = 0  # sessions that it has more of
    # Nor does it erase what it was not sent; and no server erases what this machine has yet to capture.
    not_erased: int = 0


def choose(
    logs: Iterable[CapturedLog],
    conversations: Mapping[str, OwnConversation],
    names: Collection[str],
    *,
    device: str,
    server: str,
) -> Choice:
    """The sessions of the projects ``names``, of the logs that ``device``, this machine, has captured, for a server
    that is called ``server`` here.

    A log goes whole or not at all. So it goes only if the index has read all of it, and all that is said in it is
    known to be of a chosen project. One that keeps every project of a person never goes: what it was told to delete is
    still in it. The tags of a conversation go also where all that is here of it came from.
    """
    goes: set[tuple[str, str]] = set()
    guesses: list[Guess] = []
    unread = mixed = in_none = 0
    for log in logs:
        projects = {place.project for place in log.places}
        if log.source.partition("/")[0] in _EVERY_PROJECT_IN_ONE:
            mixed += not projects.isdisjoint(names)
        elif not log.current:
            unread += 1
        elif projects.isdisjoint(names):
            in_none += None in projects
        elif not projects <= set(names):
            mixed += 1
        elif guessed := [(ref, place) for ref, place in zip(log.refs, log.places) if place.by not in KNOWN]:
            for ref, place in guessed:
                one = conversations[ref]
                guesses.append(Guess(session_id(ref), one.title, place.project or "", place.by or "", one.folder))
        else:
            goes.add((device, log.source))

    of: dict[str, list[OwnConversation]] = defaultdict(list)
    refs = {ref for ref, one in conversations.items() if server in one.given_by}
    for ref, one in conversations.items():
        if one.place.project in names and one.place.by in KNOWN:
            of[one.place.project].append(one)
            refs.add(ref)
    return Choice(
        chosen=Chosen(
            logs=frozenset(goes),
            refs=frozenset(refs),
            projects=frozenset(names),
            places=frozenset(ref for ones in of.values() for one in ones for ref in one.ran_in),
        ),
        projects=tuple(
            Project(
                name,
                len(ones),
                tuple(sorted({one.folder for one in ones if one.folder})),
                tuple(sorted({one.remote for one in ones if one.remote})),
            )
            for name, ones in sorted(of.items())
        ),
        unknown=tuple(name for name in names if all(one.place.project != name for one in conversations.values())),
        unread=unread,
        mixed=mixed,
        guesses=tuple(guesses),
        in_none=in_none,
    )


def _holds_conversation(log: str) -> bool:
    layout = classify_vault_source(source_of(log)) if log.startswith("sources/") else None
    return layout is not None and layout.holds_conversation


def _sessions(moved: Moved) -> int:
    return sum(_holds_conversation(log) for _, log in moved.logs)


def _not_own(ours: Store) -> dict[str, int]:
    """How many conversations are here in this machine's name because a server says so that is sent some projects, by
    that server. Nobody is sent these (:func:`siftd.capture.exchange.offered`)."""
    here = ours.logs_of(ours.device) if (received := received_logs(ours.vault)) else {}
    noted = (
        received.get((ours.device, source)) for source, logs in here.items() for log in logs if _holds_conversation(log)
    )
    return dict(sorted(Counter(server for server in noted if server).items()))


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
        logs, conversations = captured_logs(ctx.index_path, ctx.vault_dir, ctx.annotations_dir, ours.device)
        choice = choose(logs, conversations, remote.push, device=ours.device, server=remote.name)
    chosen = choice.chosen if choice else None
    if dry_run:
        tails = [(device, tail) for device, parcel in offered(ours, side, chosen) for tail in parcel.tails]
        moved = Moved(sum(len(tail.data) for _, tail in tails), logs=frozenset((d, tail.log) for d, tail in tails))
    else:
        moved = push(ours, side, chosen)
    not_own = _not_own(ours) if remote.push == EVERYTHING else {}
    return Pushed(remote.name, _sessions(moved), moved.size, moved.left_out, choice, dry_run, not_own)


def pull_from(ctx: CallContext, remote: Remote, side: Side) -> Pulled:
    """Take in what a server holds of whoever is signed in and this machine has not: a way to get a lost one back."""
    require_stores(ctx.index_path, vault_dir=ctx.vault_dir)
    moved = pull(own_store(ctx), side, sent_some=None if remote.push == EVERYTHING else remote.name)
    erased = tuple(erased_logs(ctx.vault_dir, moved.erased))
    refused = moved.not_heard, moved.in_our_name, moved.not_theirs, moved.not_erased
    return Pulled(remote.name, _sessions(moved), moved.size, moved.left_out, erased, *refused)
