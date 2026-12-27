"""Which project a conversation is in, the one home of that rule: rebuild, update, a change on the spot, what is running
and what a server is sent all go by :func:`place_all`.

A conversation is in one project at most. What decides it is the first of these that says anything:

1. what is said of the conversation, or else of the one that sent it, the nearest first (``said``);
2. what is said of its folder, of the folder of its repository, or of its repository's address, each with all that is
   below it: the nearest wins, and a folder before an address (``place``);
3. the repository it ran in, by its name, or by its address where the folder is gone (``repository``);
4. where its folder is a place for worktrees, the project that the path of it names (``folder``);
5. for an agent, whatever the conversation that sent it is in (``sender``);
6. the project that most of the files are in that it changed, or, if it changed none, read (``files``);
7. its folder: what another log says of that which is no witness for the first six, such as one from ``siftd.db``; or,
   where no log says so much as that there is no repository, what the folder is called (``folder``).

The first three are known, and the others are guesses. That there is a repository is known from git, which was asked
when the log was captured, from a remote or a branch that a log names, or ``siftd.db`` for this very conversation, as
0.17 had asked git when it took that in; or from the folder above. What git says goes before what a path looks like,
and a folder that is in no repository names no project. A path that is spelled so that it may lead elsewhere, as
``/w/api/../notes`` does, is no known folder: no rule is about it, and it has no name.

What a log says of a folder it says of a folder of the machine that captured it, so only the logs of that machine are
asked about it (:class:`Folders`). What ``siftd.db`` had of a conversation speaks for that one alone, whoever imported
it. So what is known of a conversation no other machine's log of another one changes, and what is a guess it may. A log
that came here from a server that is sent some projects only is no witness: what it says itself decides nothing that
such a server is sent (``elsewhere``), and of folders it says nothing.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any, Literal

from siftd.annotations import AnnotationEvent, fold_annotations
from siftd.ids import folder_ref, parse_target, repository_address, repository_ref
from siftd.index.lineage import SessionIdentity, build_identity_lookup, candidate_parent_refs

By = Literal["said", "place", "repository", "sender", "files", "folder", "elsewhere"]
#: By what a project is known. What is not known by one of these is held back from a server for named projects.
KNOWN: frozenset[str] = frozenset({"said", "place", "repository"})

# The places worktrees are kept: Claude Code's, inside the project; a `.worktrees` folder, a repository's own or one
# beside the projects with a folder for each; subtask's, which spells the project's path with dashes; and Antigravity's.
_INSIDE = re.compile(r"(.*/[^/]+)/\.claude/worktrees/.+")
_SHELF = re.compile(r"(.*)/\.worktrees/(.+)")
_SPELLED = re.compile(r".*/\.subtask/workspaces/([^/]+)--\d+(?:/.*)?")
_LENT = re.compile(r".*/\.gemini/antigravity-cli/worktrees/[^/]+/.+")
_SHELVES = re.compile(r".*/(?:\.worktrees|\.subtask/workspaces|(?:\.claude|antigravity-cli)/worktrees)(?:/.*)?")
# A home folder may be a repository, of dot files. What is in it is not of that one.
_HOME = re.compile(r"/|/root|(?:/var|/System/Volumes/Data)?/(?:home|Users)(?:/[^/]+)?")
_PASSING = re.compile(r"(?:.*/)?(?:tmp|temp)(?:/.*)?|(?:/private)?/var/folders/.*", re.IGNORECASE)
#: What Claude Code writes for the branch where there is no repository, and git for one that is on no branch.
NO_BRANCH = "HEAD"


def remote_name(git_remote: str) -> str:
    """The last segment of a git remote, whichever way it is written: ``siftd`` of ``git@host:me/siftd.git``."""
    return re.split(r"[/:]", git_remote.rstrip("/"))[-1].removesuffix(".git")


def _ref(of: Callable[[str], str], name: str) -> str | None:
    """The reference of a place, None for one that has none: a folder of another system, or one spelled oddly."""
    try:
        return of(name)
    except ValueError:
        return None


def _upwards(path: str, *, itself: bool = True) -> Iterator[str]:
    """``path`` and what it is in, the nearest first: a folder, or the address of a repository."""
    if itself:
        yield path
    while "/" in path.rstrip("/"):
        path = path.rstrip("/").rpartition("/")[0]
        yield path or "/"
    # An address ends with its host, which has no slash before it.


@dataclass(frozen=True, slots=True)
class Facts:
    """What is known of where a conversation ran, from its own log and from ``siftd.db``."""

    ref: str
    harness: str
    external_id: str
    sid: str
    device: str = ""  # that captured the log: its folder is one of that machine's
    folder: str | None = None
    remote: str | None = None  # of its repository
    repository: str | None = None  # the folder of it, as git said when the log was captured
    in_repository: bool | None = None  # whether there is one, as far as anybody said when it ran or was captured
    outside: bool = False  # git said that there is none, and the log does not say that there was
    old: bool = False  # from siftd.db: with a remote, its folder may be another checkout of the repository
    elsewhere: bool = False  # the log came from a server that is sent some projects only
    sent_by: str | None = None  # what the log calls the conversation that sent this one, an agent
    by_log: Facts | None = None  # where siftd.db adds to what the log says: what that says alone


def where_it_ran(
    folder: str | None, *, remote: str | None, branch: str | None, repository: str | None
) -> dict[str, Any]:
    """What is known of the place of a conversation, as :class:`Facts` take it: from the ``branch`` its log names, and
    from what git said of the folder when the log was captured, where ``repository`` is no text for none.

    What is in a home folder that is a repository is not of that one, so neither is that one's remote its own. Of a
    folder that is spelled oddly only git can say where that is."""
    at = _plain(repository)
    if at and folder != at and _HOME.fullmatch(at) and (_plain(folder) is None or at in _upwards(folder or "")):
        remote, at = None, None
    named = branch not in (None, "", NO_BRANCH)
    said_none = branch == NO_BRANCH or repository == ""
    return {
        "folder": _plain(folder),
        "remote": remote,
        "repository": at,
        "in_repository": True if named or at else False if said_none else None,
        "outside": repository == "" and not named and remote is None,
    }


def _plain(folder: str | None) -> str | None:
    """``folder``, if its path says where that is: a whole one, that goes back nowhere."""
    return parse_target(ref)[1] if folder and (ref := _ref(folder_ref, folder)) is not None else None


def places_over(folder: str | None, repository: str | None, remote: str | None) -> Iterator[str]:
    """The references of what a conversation ran in: its folder, that of its repository, the address of that, and all
    that these are in. What is said of any of them may be said of the conversation."""
    for path in (folder, repository):
        yield from (ref for up in _upwards(path) if (ref := _ref(folder_ref, up))) if path else ()
    if address := repository_address(remote):
        yield from map(repository_ref, _upwards(address))


@dataclass(frozen=True, slots=True)
class Placed:
    """The project of a conversation and by what it is known; ``at`` is the reference of what says so: the conversation
    or the place that something was said of, the repository, or the conversation that sent this one. Where it is known
    and there is no ``project``, it is in one that this siftd is not to hear of."""

    project: str | None = None
    by: By | None = None
    at: str | None = None


@dataclass(frozen=True, slots=True)
class Said:
    """What people say of projects, the last word on each thing. None is a project that is not named here."""

    sessions: Mapping[str, str | None] = field(default_factory=dict)  # by the conversation's reference
    folders: Mapping[str, str | None] = field(default_factory=dict)
    repositories: Mapping[str, str | None] = field(default_factory=dict)  # by address
    tags: Mapping[str, Mapping[str, AnnotationEvent]] = field(default_factory=dict)  # by project
    rules: tuple[AnnotationEvent, ...] = ()  # of the folders and the repositories

    @classmethod
    def of(cls, events: Iterable[AnnotationEvent]) -> Said:
        placed: dict[str, dict[str, str | None]] = {"session": {}, "folder": {}, "repository": {}}
        tags: dict[str, dict[str, AnnotationEvent]] = {}
        rules: list[AnnotationEvent] = []
        last = (ev for ev in fold_annotations(events).values() if ev.state == "present")
        for ev in sorted(last, key=lambda ev: (ev.target, ev.tag or "")):
            if ev.tag is not None and ev.target.startswith("session:"):
                continue
            kind, name = parse_target(ev.target)
            if ev.tag is not None:
                tags.setdefault(name, {})[ev.tag] = ev
            else:
                placed[kind][name] = ev.project
                rules += [ev] if kind != "session" else []
        return cls(placed["session"], placed["folder"], placed["repository"], tags, tuple(rules))

    def of_folder(self, folder: str) -> Placed | None:
        """What the nearest rule says of ``folder``."""
        for path in _upwards(folder) if self.folders else ():
            if path in self.folders:
                return Placed(self.folders[path], "place", _ref(folder_ref, path))
        return None

    def of_repository(self, remote: str | None) -> Placed | None:
        """What the nearest rule says of the repository with this git remote."""
        address = repository_address(remote) if self.repositories else None
        for part in _upwards(address) if address else ():
            if part in self.repositories:
                return Placed(self.repositories[part], "place", repository_ref(part))
        return None


@dataclass(frozen=True, slots=True)
class Repository:
    """A repository on one machine: what it is called, its remote if it has one, and the folder it is at."""

    name: str
    remote: str | None
    folder: str


class Folders:
    """What the logs that one machine captured say of its folders: which are in a repository, and in which. What
    ``siftd.db`` says of them may be of another machine's, also where another log says the rest, so that is asked only
    for a guess (``with_old``)."""

    def __init__(self, facts: Iterable[Facts], *, with_old: bool = False) -> None:
        self._at: dict[str, str] = {}  # the folder of the repository, by a folder in it, as git said
        self._homes: dict[str, set[str]] = {}  # the folders that git said a repository is at, by its address
        self._remotes: dict[str, list[str]] = {}  # more than one where a folder was the checkout of several
        self._on_a_branch: set[str] = set()
        self._in_none: set[str] = set()
        self._outside: set[str] = set()  # those that git says so of
        self._spelled: dict[str, set[str]] = {}
        for one in (one if with_old else one.by_log or one for one in facts):
            if one.elsewhere or (one.old and not with_old) or (folder := one.folder or one.repository) is None:
                continue
            if one.outside:
                self._outside.add(folder)
            if one.repository is not None:
                self._at.setdefault(folder, one.repository)
                self._at.setdefault(one.repository, one.repository)
                if (address := repository_address(one.remote)) and _PASSING.fullmatch(one.repository) is None:
                    self._homes.setdefault(address, set()).add(one.repository)
            if one.remote is not None:
                for at in {folder, _root_by_name(folder, remote_name(one.remote)) or folder}:
                    if one.remote not in (known := self._remotes.setdefault(at, [])):
                        known.append(one.remote)
            if one.in_repository is not None:
                (self._on_a_branch if one.in_repository else self._in_none).add(folder)
            while inside := _INSIDE.fullmatch(folder):
                folder = inside[1]
            if not _SPELLED.fullmatch(folder):
                self._spelled.setdefault(folder.replace("/", "-"), set()).add(folder)

    def repository_of(
        self, folder: str, *, remote: str | None = None, at: str | None = None, sure: bool = False, likely: bool = False
    ) -> Repository | None:
        """The repository that ``folder`` is in, None when nothing says that it is in one.

        The log that is asked for may say more: the ``remote``, the folder the repository is ``at``, or for ``sure``
        that there is one. It is called by the first of these that says anything:

        - by what git said: the folder of the repository, also of one that a worktree elsewhere is of;
        - in a worktree place, by the project the worktree is of: the folder it stands in
          (``siftd/.claude/worktrees/x``), the repository whose ``.worktrees`` it is in, or the known folder a dashed
          name spells;
        - by its remote, as the repository is that git said has this address (:meth:`home_of`): what the log says is
          left of a folder that was gone when git was asked, as those of worktrees are;
        - by its remote, where the remote's name is a folder of its path: it is in that repository, or is it;
        - ``code/.worktrees/siftd/x`` is siftd;
        - by its remote's name;
        - by the nearest folder above it that is a repository, but for a home folder;
        - by its own last segment, when a log says that there is a repository.

        A path alone does not say that there is a repository, however much it looks like the place of a worktree. For
        what is ``likely``, that is enough.
        """
        if (at := at or self._at.get(folder)) is not None:
            remote = remote or self._remote_of(folder) or self._remote_of(at)
            return Repository(_called(at, remote), remote, at)
        remote, sure = remote or self._remote_of(folder), sure or folder in self._on_a_branch
        there_is_one = sure or likely or remote is not None
        if folder in self._outside and not there_is_one:
            return None
        if inside := _INSIDE.fullmatch(folder):
            return self.repository_of(inside[1], remote=remote, sure=there_is_one)
        shelf, dashed = _SHELF.fullmatch(folder), _SPELLED.fullmatch(folder)
        if shelf and self._is_known(shelf[1]):
            return self.repository_of(shelf[1], remote=remote)
        if dashed and there_is_one:
            homes = [self.repository_of(home, remote=remote, sure=True) for home in self._spelled.get(dashed[1], ())]
            if len({home.name for home in homes if home is not None}) == 1:
                return min((home for home in homes if home is not None), key=lambda home: home.folder)
        if remote is not None and (home := self.home_of(remote)) is not None:
            return Repository(home[0], remote, home[1] or folder)
        named = remote_name(remote) if remote is not None else None
        if named is not None and (root := _root_by_name(folder, named)) is not None:
            return Repository(named, remote, root)
        if shelf and "/" in shelf[2] and there_is_one:
            project = shelf[2].split("/")[0]
            return Repository(project, remote, f"{shelf[1]}/.worktrees/{project}")
        if named is not None:
            return Repository(named or _called(folder, None), remote, folder)
        if (above := self._above(folder)) is not None:
            return above
        if not sure or shelf or dashed or _LENT.fullmatch(folder):
            return None  # Of a worktree's own name nobody could say what it is a worktree of.
        return Repository(_called(folder, None), None, folder)

    def home_of(self, remote: str) -> tuple[str, str | None] | None:
        """What the repository with this address is called where git found it on this machine, and the folder it is at,
        if that is one. A place where things do not stay is none; and where several are called differently, nobody can
        say as which it goes."""
        homes = self._homes.get(repository_address(remote) or "", set())
        if len({_called(at, remote) for at in homes}) != 1:
            return None
        at = next(iter(homes))
        return _called(at, remote), at if len(homes) == 1 else None

    def remotes_of(self, folder: str) -> Sequence[str]:
        """Those that logs name for ``folder``: several, where it was the checkout of one and then of another."""
        return self._remotes.get(folder, ())

    def _remote_of(self, folder: str) -> str | None:
        return next(iter(self.remotes_of(folder)), None)

    def repositories(self) -> Iterator[Repository]:
        """Every repository that a log says there is."""
        for folder in sorted({*self._at, *self._remotes, *self._on_a_branch}):
            if (found := self.repository_of(folder)) is not None:
                yield found

    def says_none(self, folder: str) -> bool:
        """Whether a log says that ``folder`` is in no repository."""
        return folder in self._in_none

    def _is_known(self, folder: str) -> bool:
        there = folder in self._at or folder in self._remotes or folder in self._on_a_branch
        return there and _HOME.fullmatch(folder) is None

    def _above(self, folder: str) -> Repository | None:
        """The repository that the nearest folder above is, by its remote or by git; else the outermost that a log says
        is in one, as one that stands in a part of a repository says no more of it than that."""
        above = [path for path in _upwards(folder, itself=False) if _HOME.fullmatch(path) is None]
        for path in above:
            if path in self._at or path in self._remotes:
                return self.repository_of(path)
        on_a_branch = [path for path in above if path in self._on_a_branch]
        return self.repository_of(on_a_branch[-1]) if on_a_branch else None


def _root_by_name(folder: str, name: str) -> str | None:
    """The first folder on the way to ``folder`` that is called ``name``, but for a person's home."""
    found = [path for path in _upwards(folder) if path.rpartition("/")[2] == name and _HOME.fullmatch(path) is None]
    return found[-1] if name and found else None


def _called(folder: str, remote: str | None) -> str:
    """What a repository at ``folder`` is called: by its remote, where that is a folder of its path, else by its last
    segment."""
    if remote is not None and _root_by_name(folder, named := remote_name(remote)) is not None:
        return named
    return folder.rstrip("/").rpartition("/")[2].removesuffix(".git") or "/"


#: What a conversation did to files: the paths, each with whether it changed the file.
Touched = Sequence[tuple[str, bool]]


def place_all(
    facts: Mapping[str, Facts],
    said: Said,
    files_of: Callable[[Collection[str]], Mapping[str, Touched]],
    *,
    only: Collection[str] | None = None,
) -> dict[str, Placed]:
    """The project of each conversation of one account, by its id, or of ``only`` some of them by all that is known.
    ``files_of`` is asked once, for those that nothing else places."""
    placed = _Placing(facts, said).all(files_of, facts if only is None else only)
    return placed if only is None else {sid: placed[sid] for sid in only}


class _Placing:
    def __init__(self, facts: Mapping[str, Facts], said: Said) -> None:
        self._facts, self._said = facts, said
        self._of_device: dict[str, list[Facts]] = {}
        # Of a folder that two logs say different things of, the first one says it: by its reference, which is the same
        # in every index, and not by its id, which is another one for each account.
        for one in sorted(facts.values(), key=lambda one: one.ref):
            self._of_device.setdefault(one.device, []).append(one)
        self._folders = {device: Folders(ones) for device, ones in self._of_device.items()}
        self._ran_in: dict[tuple[object, ...], Placed | None] = {}
        self._of_folder: dict[tuple[str, str], str | None] = {}
        self._senders = _senders(facts)
        self._said_above: dict[str, tuple[Placed | None, bool]] = {}

    def all(
        self, files_of: Callable[[Collection[str]], Mapping[str, Touched]], wanted: Iterable[str]
    ) -> dict[str, Placed]:
        """Those ``wanted``, and of what sent each of them up to the first that something is known of."""
        known: dict[str, Placed | None] = {}
        for sid in wanted:
            at: str | None = sid
            while at is not None and at not in known:
                known[at] = self._known(at, self._facts[at])
                at = self._senders[at].sid if known[at] is None else None
        placed = {sid: found for sid, found in known.items() if found is not None}
        left = [sid for sid in known if sid not in placed]
        touched = files_of(left) if left else {}
        for sid in left:
            line = {(at := sid): None}  # from this one up to the first that is placed: each goes with the next
            while (up := self._senders[at].sid) is not None and up not in placed and up not in line:
                line[(at := up)] = None
            for one in reversed(line):
                if one not in placed:
                    placed[one] = self._guessed(one, placed, touched.get(one, ()))
        return placed

    def _known(self, sid: str, one: Facts) -> Placed | None:
        """What is known of a conversation, or None when only a guess is left."""
        if one.ref in self._said.sessions:
            return Placed(self._said.sessions[one.ref], "said", one.ref)
        found, doubtful = self._said_of_senders(sid)
        found = found or self._by_folder(one)
        return replace(found, by="elsewhere") if found is not None and (doubtful or one.elsewhere) else found

    def _said_of_senders(self, sid: str) -> tuple[Placed | None, bool]:
        """What is said of the nearest conversation above this one of which anything is; and whether that is no more
        than another machine's log makes of it. Of a log that came from a server that is sent some projects only,
        nobody knows what it said before, so with one of these on the way it is doubtful too that nothing is said."""
        line, at, found = dict[str, None](), sid, None  # from this one up to the first that is known of
        while found is None and at not in self._said_above and at not in line:
            line[at] = None
            up = self._senders[at]
            if (ref := next((ref for ref in up.refs if ref in self._said.sessions), None)) is not None:
                found = Placed(self._said.sessions[ref], "said", ref), False
            elif up.sid is None:
                found = None, False
            elif (ref := self._facts[up.sid].ref) in self._said.sessions:
                found = Placed(self._said.sessions[ref], "said", ref), up.foreign
            else:
                at = up.sid
        steps = list(line)
        if found is not None:
            self._said_above[steps.pop()] = found
        elif at in line:  # They sent each other, and nothing is said of any.
            ring = steps[steps.index(at) :]
            del steps[-len(ring) :]
            received = any(self._facts[one].elsewhere for one in ring)
            self._said_above |= dict.fromkeys(ring, (None, received))
        for one in reversed(steps):
            up = self._senders[one]
            place, doubtful = self._said_above[str(up.sid)]
            more = up.foreign if place is not None else self._facts[str(up.sid)].elsewhere
            self._said_above[one] = place, doubtful or more
        return self._said_above[sid]

    def _by_folder(self, one: Facts) -> Placed | None:
        key = (one.device, one.folder, one.remote, one.repository, one.in_repository, one.outside, one.old)
        if key not in self._ran_in:
            self._ran_in[key] = self._place_of(one)
        return self._ran_in[key]

    def _place_of(self, one: Facts) -> Placed | None:
        """What is said of where a conversation ran, else the repository it ran in."""
        folder, folders = one.folder or one.repository, self._folders[one.device]
        if one.remote is not None and (one.old or folder is None):
            address = repository_address(one.remote)
            name, home = folders.home_of(one.remote) or (remote_name(one.remote), None)
            at = folder_ref(home) if home else repository_ref(address) if address else None
            rules = (self._said.of_folder(path) for path in (one.folder, home) if path is not None)
            rule = next(filter(None, rules), None) or self._said.of_repository(one.remote)
            return rule or (Placed(name, "repository", at) if name else None)
        if folder is None:
            return None
        if one.outside:
            return self._said.of_folder(folder)
        places: dict[str | None, Placed | None] = {}
        for remote in [one.remote] if one.remote is not None else folders.remotes_of(folder) or [None]:
            found = folders.repository_of(folder, remote=remote, at=one.repository, sure=one.in_repository is True)
            place = self._place(folder, found)
            places.setdefault(place.project if place is not None else None, place)
        return next(iter(places.values())) if len(places) == 1 else None  # Of two repositories nobody knows which.

    def _place(self, folder: str, found: Repository | None) -> Placed | None:
        if (rule := self._said.of_folder(folder)) is not None or found is None:
            return rule
        rule = self._said.of_folder(found.folder) or self._said.of_repository(found.remote)
        return rule or Placed(found.name, "repository", _ref(folder_ref, found.folder))

    def _guessed(self, sid: str, placed: Mapping[str, Placed], touched: Touched) -> Placed:
        one = self._facts[sid]
        if one.folder is not None and _SHELVES.fullmatch(one.folder) and (named := self._by_name(one, self._folders)):
            return named
        if (up := self._senders[sid].sid) is not None and (sender := placed.get(up)) is not None:
            if sender.by is not None:
                return Placed(sender.project, "sender", self._facts[up].ref)
        project = self._by_files(one.device, touched)
        return Placed(project, "files") if project is not None else self._by_name(one, self._all_folders) or Placed()

    def _by_name(self, one: Facts, folders: Mapping[str, Folders]) -> Placed | None:
        """What a folder makes likely that nothing is known of, by what the logs of ``folders`` say."""
        if one.folder is None:
            return None
        likely = not one.outside or _SHELVES.fullmatch(one.folder) is not None
        found = folders[one.device].repository_of(one.folder, sure=one.in_repository is True, likely=likely)
        if found is not None and _HOME.fullmatch(found.folder):
            return None
        if found is None and one.in_repository is None and self._may_name(one.device, one.folder):
            name = _called(one.folder, None)
            if (alike := self._called_like.get(name)) is not None:
                return Placed(alike, "folder", _ref(folder_ref, one.folder))
            found = Repository(name, None, one.folder)
        place = self._place(one.folder, found) if found is not None else None
        return replace(place, by="folder") if place is not None else None

    @cached_property
    def _all_folders(self) -> dict[str, Folders]:
        return {device: Folders(ones, with_old=True) for device, ones in self._of_device.items()}

    @cached_property
    def _repositories(self) -> list[Repository]:
        """Those of all the machines, by whatever log says so."""
        return [found for folders in self._all_folders.values() for found in folders.repositories()]

    @cached_property
    def _called_like(self) -> dict[str, str]:
        """The project of the repositories whose folder has a name, where they are all in one."""
        named: dict[str, set[str | None]] = {}
        for found in self._repositories:
            place = self._place(found.folder, found)
            named.setdefault(_called(found.folder, None), set()).add(place.project if place is not None else None)
        return {name: only for name, projects in named.items() if len(projects) == 1 for only in projects if only}

    @cached_property
    def _full_of_repositories(self) -> set[str]:
        return {above for found in self._repositories for above in _upwards(found.folder, itself=False)}

    def _may_name(self, device: str, folder: str) -> bool:
        """Whether a project may be called after ``folder``: not after a home, a place where things do not stay, one
        that repositories or worktrees are kept in, nor one that is in no repository by what a log says."""
        if _HOME.fullmatch(folder) or _PASSING.fullmatch(folder) or folder in self._full_of_repositories:
            return False
        return not _SHELVES.fullmatch(folder) and not self._all_folders[device].says_none(folder)

    def _by_files(self, device: str, touched: Touched) -> str | None:
        """The project that more than half of the files are in, of those that were changed if any was."""
        changed = [path for path, was_changed in touched if was_changed]
        paths = changed or [path for path, _ in touched]
        projects: Counter[str] = Counter()
        for folder, count in Counter(path.rpartition("/")[0] or "/" for path in paths).items():
            if (key := (device, folder)) not in self._of_folder:
                known = _plain(folder) is not None
                found = self._place(folder, self._folders[device].repository_of(folder, likely=True)) if known else None
                self._of_folder[key] = found.project if found is not None else None
            if (project := self._of_folder[key]) is not None:
                projects[project] += count
        most, count = min(projects.items(), key=lambda item: (-item[1], item[0]), default=(None, 0))
        return most if 2 * count > len(paths) else None


@dataclass(frozen=True, slots=True)
class _Sender:
    """The conversation that sent another."""

    refs: tuple[str, ...] = ()  # what it may be called, by the log of the one it sent
    sid: str | None = None  # which it is, if it is here
    foreign: bool = False  # here only as another machine captured it, or as a server gave it


def _senders(facts: Mapping[str, Facts]) -> dict[str, _Sender]:
    """Who sent each: the conversation of that name that the same machine captured, else anybody's."""
    identities = {
        sid: SessionIdentity(session_id=sid, harness=one.harness, external_id=one.external_id, sid=one.sid)
        for sid, one in facts.items()
    }
    of_device: dict[str, list[SessionIdentity]] = {}
    for sid, one in facts.items():
        if not one.elsewhere:
            of_device.setdefault(one.device, []).append(identities[sid])
    here = {device: build_identity_lookup(ones) for device, ones in of_device.items()}
    anywhere = build_identity_lookup(identities.values())

    def sender(sid: str, one: Facts) -> _Sender:
        if one.sent_by is None:
            return _Sender()
        same = here[one.device](one.harness, one.sent_by) if one.device in here else None
        found = same or anywhere(one.harness, one.sent_by)
        refs = candidate_parent_refs(one.harness, one.sent_by)
        return _Sender(refs, found if found != sid else None, foreign=same is None)

    return {sid: sender(sid, one) for sid, one in facts.items()}
