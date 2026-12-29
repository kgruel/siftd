"""Push and pull: what this machine and a siftd server do not have of each other.

A push says first what the server is meant to hold: everything, or the conversations of some projects. Which project
one is in goes by what people say and by the repository it ran in. Where that is a guess, the conversation is held
back and counted. Its tags have no say in it, and neither has the server.

The server finds out by itself which project a conversation is in, by the same rule. What that goes by may be what the
log of another one says of a folder, or another copy of this one, and that may not go. So a conversation is held back
too where the server would not know that it is in the project that it is known to be in here (:class:`Going`).
"""

from __future__ import annotations

import socket
from collections import defaultdict
from collections.abc import Callable, Collection, Container, Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import cache, cached_property, partial

from faceplate import Remainder
from rawcask import Address, normalize_device

from siftd.capture.exchange import (
    Chosen,
    LeftOut,
    Moved,
    Offer,
    Side,
    Store,
    holds_conversation,
    log_of,
    pull,
    source_of,
)
from siftd.capture.vault import conversation_named, primary_of, received_logs
from siftd.config import device_name
from siftd.ids import imported_ref, session_id
from siftd.index import require_stores
from siftd.index.changes import split_source_key
from siftd.index.fingerprints import scan_vault_fingerprints
from siftd.index.projects import KNOWN, Placed, Said
from siftd.index.query import (
    CapturedLog,
    OwnConversation,
    captured_logs,
    conversations_in,
    damaged_logs,
)
from siftd.index.rebuild import in_doubt, kept_out, meta_by, noted_logs
from siftd.keys import EVERYTHING
from siftd.paths import is_there
from siftd.surface.erase import ErasedLog, erased_logs
from siftd.surface.ops import CallContext, update_index_of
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
class Guess:
    """A conversation that looks like one of a project a server is sent. Its log is not sent on that."""

    id: str
    title: str
    project: str
    project_by: str
    folder: str | None


@dataclass(frozen=True)
class Astray:
    """A conversation that is in one project here, and by all that a server has in another, or only guessed to be in
    that one. Or it may be so there, and nobody here can know (not ``is_known``), as the server has logs that are not
    here."""

    id: str
    title: str
    project: str | None
    project_by: str | None
    folder: str | None
    there: str | None
    there_by: str | None = None  # where that is one of siftd.index.projects.KNOWN, it is no guess there
    is_known: bool = True
    by_old_database: bool = False  # whether siftd.db says where it is here, and `siftd db import` was not run since


@dataclass(frozen=True)
class Choice:
    """The sessions of some projects, and what the choice leaves out for want of knowing."""

    chosen: Chosen
    projects: tuple[Project, ...]
    unknown: tuple[str, ...]  # names that no project here goes by
    unread: int  # logs that hold something the index has not read
    mixed: int  # logs with sessions of these projects and of others
    guesses: tuple[Guess, ...]  # those that are kept from going by nothing else
    in_none: int  # conversations that are in no project
    would_stray: tuple[Astray, ...] = ()  # known to be in one of these projects, and kept from going as they would
    stray: tuple[Astray, ...] = ()  # those that the server has, and does not know to be where they are here


@dataclass(frozen=True)
class ErasedBefore:
    """A log of this machine that is not sent, whatever the server is to get: something was erased of what it says, as
    the index knows, and the vault does not say so. It was captured anew, or came from an older backup."""

    log: str  # its address
    is_there: bool  # whether the server has it already


@dataclass(frozen=True)
class Pushed:
    remote: str
    sessions: int  # of which there is more on the server
    size: int  # bytes; of a dry run, those of the logs without the text they name
    left_out: tuple[LeftOut, ...]
    choice: Choice | None = None
    dry_run: bool = False
    erasures: int = 0  # that the server heard of
    not_own: Mapping[str, int] = field(default_factory=dict)  # by the server that alone says they are this machine's
    other_names: Mapping[str, int] = field(default_factory=dict)  # by the name that this machine had, and they go under
    erased_before: tuple[ErasedBefore, ...] = ()


@dataclass(frozen=True)
class Pulled:
    remote: str
    sessions: int  # of which there is more here
    size: int
    left_out: tuple[LeftOut, ...]
    erased: tuple[ErasedLog, ...] = ()  # conversations that were here, and went as they were erased elsewhere
    # What was not taken in from a server that is sent some projects. It has no say in the first, does not speak for
    # this machine, and adds nothing to what is here from elsewhere (siftd.capture.exchange).
    not_heard: int = 0  # how often it says which project something is in
    in_our_name: int = 0  # tags in this machine's name that this machine did not give
    not_theirs: int = 0  # sessions that it has more of
    # Nor does it erase what it was not sent.
    not_erased: int = 0
    notes: tuple[Remainder, ...] = ()  # what there is to say of the index, which has it all now


def choose(
    logs: Collection[CapturedLog],
    conversations: Mapping[str, OwnConversation],
    names: Collection[str],
    *,
    device: str,
    server: str,
    astray: frozenset[str] = frozenset(),
) -> Choice:
    """The sessions of the projects ``names``, of the logs that ``device``, this machine, has captured, for a server
    that is called ``server`` here; but for those that would be ``astray`` there, by reference.

    A log goes whole or not at all. So it goes only if the index has read all of it, and all that is said in it is
    known to be of a chosen project. One that keeps every project of a person never goes: what it was told to delete is
    still in it. The tags of a conversation go also where all that is here of it came from.
    """
    goes: set[tuple[str, str]] = set()
    going: set[str] = set()
    guesses: dict[str, Guess] = {}  # each once, though what was imported from siftd.db is another log of it
    in_none: set[str] = set()
    unread = mixed = 0
    for log in logs:
        projects = {place.project for place in log.places}
        if log.source.partition("/")[0] in _EVERY_PROJECT_IN_ONE:
            mixed += not projects.isdisjoint(names)
        elif not log.current:
            unread += 1
        elif projects.isdisjoint(names):
            in_none |= {ref for ref, place in zip(log.refs, log.places) if place.project is None}
        elif not projects <= set(names):
            mixed += 1
        elif guessed := [(ref, place) for ref, place in zip(log.refs, log.places) if place.by not in KNOWN]:
            for ref, place in guessed:
                one = conversations[ref]
                guess = Guess(session_id(ref), one.title, place.project or "", place.by or "", one.facts.folder)
                guesses.setdefault(ref, guess)
        elif astray.isdisjoint(log.refs):
            goes.add((device, log.source))
            going |= set(log.refs)

    of: dict[str, list[OwnConversation]] = defaultdict(list)
    refs = {ref for ref, one in conversations.items() if server in one.given_by}

    def decide(of: Iterable[str]) -> frozenset[str]:
        """What the project of these goes by: what is said of them, of where they ran and of what sent them."""
        ones = [conversations[ref] for ref in of if ref in conversations]
        return frozenset(of).union(*(one.ran_in | one.sent_by for one in ones))

    for ref, one in conversations.items():
        if one.place.project in names and one.place.by in KNOWN and ref not in astray:
            of[one.place.project].append(one)
            refs.add(ref)
    return Choice(
        chosen=Chosen(
            logs=frozenset(goes),
            refs=frozenset(refs),
            projects=frozenset(names),
            places=frozenset(ref for ones in of.values() for one in ones for ref in one.ran_in),
            about={(device, log.source): decide(log.refs) for log in logs},
        ),
        projects=tuple(
            Project(
                name,
                len(ones),
                tuple(sorted({one.facts.folder for one in ones if one.facts.folder})),
                tuple(sorted({one.facts.remote for one in ones if one.facts.remote})),
            )
            for name, ones in sorted(of.items())
        ),
        unknown=tuple(name for name in names if all(one.place.project != name for one in conversations.values())),
        unread=unread,
        mixed=mixed,
        guesses=tuple(guess for ref, guess in guesses.items() if ref not in going),
        in_none=len(in_none),
    )


@dataclass(frozen=True)
class Going:
    """What there is here, and a ``server`` that is sent the projects ``names``: which conversations it is to get."""

    offer: Offer
    logs: Collection[CapturedLog]
    conversations: Mapping[str, OwnConversation]
    names: Collection[str]
    device: str
    server: str
    places_by: Callable[..., Mapping[str, Placed]]  # by some of the copies here: Copies.places

    def choice(self) -> Choice:
        """What :func:`choose` does, less the conversations of which the server would not know the project that they are
        in here; with those, and with the ones that it has so already.

        What a person says goes with the conversation. What the log of another one says of its folder may not: that one
        may be in another project, or its log may never go. Nor may what another copy of the conversation says of it,
        or siftd.db. So the rule itself is asked, with all that the server will have, and again when that is less for
        what is held back, until all that goes is right. What the server has already counts, wherever that is by now.
        Whatever it may say that it has, no more goes than by :func:`choose`.
        """
        held_back: dict[str, Astray] = {}
        while True:
            choice = choose(
                self.logs,
                self.conversations,
                self.names,
                device=self.device,
                server=self.server,
                astray=frozenset(held_back),
            )
            astray = self._astray(choice.chosen)
            going = [log for log in self.logs if (self.device, log.source) in choice.chosen.logs]
            wrong = {ref for log in going for ref in log.refs if ref in astray}
            if not wrong:
                return self._with_stray(replace(choice, would_stray=tuple(held_back.values())), astray)
            # What is there already may be wrong for one that is not, and without that one may go on as before
            new = {ref for log in going if (self.device, log.source) not in self.offer.there for ref in log.refs}
            held_back |= {ref: astray[ref] for ref in (wrong & new or wrong)}

    def without(self, choice: Choice, left_out: Iterable[LeftOut]) -> Choice:
        """``choice``, after a push that could not send all of it: others may have gone by what was ``left_out``."""
        out = {(left.device, primary_of(source_of(left.log))) for left in left_out}
        if out.isdisjoint(choice.chosen.logs):
            return choice
        return self._with_stray(choice, self._astray(replace(choice.chosen, logs=choice.chosen.logs - out), told=out))

    @staticmethod
    def _with_stray(choice: Choice, astray: Mapping[str, Astray]) -> Choice:
        told = {one.id for one in (*choice.guesses, *choice.would_stray)}
        return replace(choice, stray=tuple(one for one in astray.values() if one.id not in told))

    def _astray(self, chosen: Chosen, *, told: Collection[tuple[str, str]] = ()) -> dict[str, Astray]:
        """Of the conversations of which the server has this machine's own log, those that it does not know to be where
        they are known to be here, once it has what is ``chosen``. For one that is here in a project that the server is
        not to hear of, it is right that it knows no more than that.

        That it would guess right is not enough: a guess goes by the logs of all machines, and the next one that comes
        may turn it. What it knows no log of another conversation turns, unless of one that sent it, but what is said
        of the place does, on whichever machine. So all that it says it has heard counts as well, but lets nothing go
        that would not without.

        Of a log of which there is something there that is not here, nobody knows here what it says. The conversation
        that it is about may be anywhere there, and so may one that this one sent (:meth:`_anywhere`). And what goes
        has to be right whether such a log says what is here, or the other copies of its conversation count, or none
        does; and so where something was erased there. A push leaves out each such log of this machine's own that is
        ``chosen``, and says so, so that is ``told`` already."""
        then = self.offer.then_there(chosen)
        said, heard, found = Said.of(then.said), Said.of(then.heard), dict[str, Astray]()
        anywhere = self._anywhere(then.otherwise, said.sessions.keys() & heard.sessions.keys())
        unsure_of = then.otherwise | then.erased

        def places_by(words: Said) -> list[Mapping[str, Placed]]:
            ask = partial(self.places_by, said=words, device=self.offer.name, before=then.before, of=self.device)
            if not unsure_of:
                return [ask(then.logs)]
            return [ask(then.logs), ask(then.logs - unsure_of), ask(then.logs, without=self._refs_of(unsure_of))]

        there = places_by(heard)
        by_ours = places_by(said) if said != heard else []
        for log in self.logs:
            at = (self.device, log.source)
            is_told = at in then.otherwise and (at in chosen.logs or at in told)
            for ref in log.refs if self._is_own(at) and at in then.logs and not is_told else ():
                sure, unsure = self._wrong_in(ref, there)
                if at in chosen.logs and by_ours and not sure:
                    sure, more = self._wrong_in(ref, by_ours)
                    unsure = unsure or more
                if ref in anywhere:
                    sure, unsure = None, True
                if sure or unsure:
                    found[ref] = self._named(ref, sure)
        return found

    def _anywhere(self, logs: Iterable[tuple[str, str]], said: Collection[str]) -> set[str]:
        """The conversations that ``logs`` are about, and those that these sent, but for what is ``said`` of itself."""
        found = self._refs_of(logs).difference(said)
        more = found
        while more:
            sent = {ref for ref, one in self.conversations.items() if not one.sent_by.isdisjoint(more)}
            found |= (more := sent.difference(found, said))
        return found

    def _wrong_in(self, ref: str, ways: Iterable[Mapping[str, Placed]]) -> tuple[Placed | None, bool]:
        """Where a server has a conversation, if that is not as it is here in any of these ways that it may be; and
        whether it is so in one."""
        places = [places[ref] for places in ways if ref in places]
        wrong = [at for at in places if not self._is_as_here(self.conversations[ref].place, at)]
        return wrong[0] if wrong and len(wrong) == len(places) else None, bool(wrong)

    def _named(self, ref: str, there: Placed | None) -> Astray:
        one = self.conversations[ref]
        return Astray(
            id=session_id(ref),
            title=one.title,
            project=one.place.project,
            project_by=one.place.by,
            folder=one.facts.folder,
            there=there.project if there is not None else None,
            there_by=there.by if there is not None else None,
            is_known=there is not None,
            by_old_database=one.facts.by_log is not None
            and one.place.by != "said"
            and not any(imported_ref(source) for _, source in one.logs),
        )

    def _is_as_here(self, here: Placed, there: Placed) -> bool:
        """Whether the server has a conversation where it is ``here``, and knows it where that is known here."""
        is_there = there.project == here.project or (there.project is None and here.project not in self.names)
        return is_there and (there.by in KNOWN or here.by not in KNOWN)

    def _is_own(self, at: tuple[str, str]) -> bool:
        return at[0] == self.device and self.offer.may_go(at[1])

    def _refs_of(self, logs: Iterable[tuple[str, str]]) -> set[str]:
        """The conversations that these logs are about, also where they are not here."""
        return {ref for at in logs for ref in (*self._about.get(at, ()), conversation_named(at[1]))}

    @cached_property
    def _about(self) -> dict[tuple[str, str], list[str]]:
        about: dict[tuple[str, str], list[str]] = defaultdict(list)
        for ref, one in self.conversations.items():
            for at in one.logs:
                about[at].append(ref)
        return about


def _not_own(ctx: CallContext, ours: Store) -> dict[str, int]:
    """How many conversations are here in this machine's name because a server says so that is sent some projects, by
    that server. Nobody is sent these (:class:`siftd.capture.exchange.Offer`)."""
    here = ours.logs_of(ours.device) if (received := received_logs(ours.vault)) else {}
    given: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for source, logs in here.items():
        if (server := received.get((ours.device, source))) and any(map(holds_conversation, logs)):
            given[server].add((ours.device, source))
    return {server: len(conversations_in(ctx.index_path, logs)) for server, logs in sorted(given.items())}


def _logs_in_doubt(ctx: CallContext) -> dict[tuple[str, str], set[str]]:
    """The logs in the vault, by device and source, of conversations that something was erased from as the index knows,
    and the vault does not say. Where there is no index, or it knows of nothing that was erased, there is nothing to
    look for; where there is one and nobody can read it, nothing is sent."""
    if not (meta := meta_by(ctx.index_path)) and ctx.index_path.is_file():
        raise RemoteError(
            f"nothing was sent, as the index at {ctx.index_path} cannot be read: it may know of something erased that "
            "the vault has again. `siftd ingest` makes the index anew, or says what is in the way"
        )
    has_accounts = ctx.accounts_dir is not None and is_there(ctx.accounts_dir)
    if not (known := kept_out(meta, over_accounts=has_accounts).get("")):
        return {}
    now = scan_vault_fingerprints(ctx.vault_dir, device=ctx.device).fingerprints
    return {split_source_key(key): refs for key, refs in in_doubt(known, noted_logs(meta, ""), now).logs.items()}


def _under_other_names(
    ctx: CallContext, ours: Store, remote: Remote, side: Side, choice: Choice | None, stays: Container[tuple[str, str]]
) -> dict[str, int]:
    """How many conversations this server lacks that a push would send if this machine still had the name that they are
    here under, by that name.

    What is here of another machine came from a server that gets everything, and which has it. So where there is another
    such server than this one, a name may be such a machine's, unless it is the host name of this one: that is what a
    machine is called until somebody gives it a name."""
    now = {ours.device, normalize_device(device_name(path=ctx.config_path))}  # the second where --device gave the first
    before = [name for name in ours.devices() if name not in now and ours.logs_of(name)]
    if remote.beside_one_of_all:
        before = [name for name in before if name == normalize_device(socket.gethostname())]
    if not before:
        return {}
    known, received = set(side.devices()), received_logs(ours.vault)
    own = conversations_in(ctx.index_path, {(ours.device, source) for source in ours.logs_of(ours.device)})
    found = {}
    for name in before:
        there = side.held(name) if name in known else {}
        logs = {
            (name, source)
            for source, its in ours.logs_of(name).items()
            if log_of(source) not in there
            and (name, source) not in received
            and any(map(holds_conversation, its))
            and (name, source) not in stays
        }
        lacking = conversations_in(ctx.index_path, logs) - own
        if count := sum(choice is None or ref in choice.chosen.refs for ref in lacking):
            found[name] = count
    return found


def own_store(ctx: CallContext) -> Store:
    damaged = partial(damaged_logs, ctx.index_path, None)
    return Store(ctx.vault_dir, ctx.annotations_dir, normalize_device(ctx.device), damaged)


def push_to(ctx: CallContext, remote: Remote, side: Side, *, dry_run: bool = False) -> Pushed:
    """Send a server what it is meant to have and has not. Refuses while config.toml does not say what that is."""
    if remote.push is None:
        raise RemoteError(
            f"config.toml does not say what {remote.name} is to get, so nothing was sent. Under "
            f"[sync.remotes.{remote.name}] write\n"
            f'  push = "{EVERYTHING}"         to send every session on this machine, or\n'
            '  push = ["siftd", "notes"]   to send the sessions of the projects you name'
        )
    ours, doubted = own_store(ctx), cache(partial(_logs_in_doubt, ctx))
    offer, going, choice = Offer(ours, side, doubted), None, None
    if remote.push != EVERYTHING:
        logs, conversations, copies = captured_logs(ctx.index_path, ctx.vault_dir, ctx.annotations_dir, ours.device)
        logs = [log for log in logs if (ours.device, log.source) not in offer.staying]
        going = Going(offer, logs, conversations, remote.push, ours.device, remote.name, copies.places)
        choice = going.choice()
    chosen = choice.chosen if choice else None
    others = _under_other_names(ctx, ours, remote, side, choice, offer.staying)
    if dry_run:
        moved = Moved()
        for one in offer.parcels(chosen):
            if isinstance(one, LeftOut):
                moved += Moved(left_out=(one,))
            else:
                device, parcel = one
                moved += Moved.of(device, parcel, sum(len(tail.data) for tail in parcel.tails))
    else:
        moved = offer.push(chosen)
        choice = going.without(choice, moved.left_out) if going and choice else None
    not_own = _not_own(ctx, ours) if remote.push == EVERYTHING else {}
    sessions = len(conversations_in(ctx.index_path, moved.said_in))
    stay = [at for at in sorted(doubted()) if at[0] == ours.device]
    return Pushed(
        remote.name,
        sessions,
        moved.size,
        moved.left_out,
        choice,
        dry_run,
        moved.erasures,
        not_own,
        others,
        tuple(ErasedBefore(str(Address(*at)), at in offer.there) for at in stay),
    )


def pull_from(ctx: CallContext, remote: Remote, side: Side) -> Pulled:
    """Take in what a server holds of whoever is signed in and this machine has not: a way to get a lost one back. The
    index has it then, and also what an earlier pull brought and the index had missed."""
    require_stores(ctx.index_path, vault_dir=ctx.vault_dir)
    moved = pull(own_store(ctx), side, sent_some=None if remote.push == EVERYTHING else remote.name)
    erased = tuple(erased_logs(ctx.vault_dir, moved.erased))
    refused = moved.not_heard, moved.in_our_name, moved.not_theirs, moved.not_erased
    notes = update_index_of(ctx)
    sessions = len(conversations_in(ctx.index_path, moved.said_in))
    return Pulled(remote.name, sessions, moved.size, moved.left_out, erased, *refused, notes)
