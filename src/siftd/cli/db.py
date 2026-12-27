"""``siftd db``: back up what siftd keeps, push it to a server or pull it from one, and take in the old database."""

from __future__ import annotations

import argparse
import itertools
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TextIO

from faceplate import Remainder
from rawcask import VaultError

from siftd.capture.exchange import Diverged, source_of
from siftd.cli.progress import Line
from siftd.config import lacks_a_name
from siftd.index import IndexBusyError, IndexUnavailableError
from siftd.index.projects import KNOWN
from siftd.surface import journal
from siftd.surface.backup import BackupResult, back_up
from siftd.surface.doctor import erased_before
from siftd.surface.importing import CannotImport, OldImport, import_old_database
from siftd.surface.ops import CallContext
from siftd.surface.projects import KNOWN_BY
from siftd.surface.remote import HttpSide, Remote, RemoteError
from siftd.surface.render import counted, on_one_line, render_json, sized
from siftd.surface.sync import Astray, Choice, Guess, Pulled, Pushed, pull_from, push_to

COMMANDS = ("backup", "import", "pull", "push")
_OWN = "what this machine itself captured and tagged"
_MOST_NAMED, _MOST_OF_A_TITLE = 20, 80  # at a time, of logs and conversations; and characters of each title


def add_parser(subparsers: argparse._SubParsersAction, shared: argparse.ArgumentParser) -> None:
    parser = subparsers.add_parser("db", help="Back up, push and pull what siftd keeps", parents=[shared])
    commands = parser.add_subparsers(dest="db_command", metavar="COMMAND", required=True)
    backup = commands.add_parser(
        "backup",
        help="Copy the captured logs, the tags, what others pushed and the old database into a folder",
        description=(
            "Copy the captured logs, the tags and the database of siftd 0.17 and earlier into a folder, while siftd "
            "keeps running; on a server also everything people pushed to it, each account by itself. Run it again with"
            " the same folder to add what is new; text erased since then leaves the backup too. One that was cut off "
            "is finished by the next, and a second one into the same folder at the same time is refused. If the logs "
            "or tags of this machine's own, or of an account, are damaged, none of that store is copied and the backup"
            " keeps what it had of it. If a piece of text is missing or damaged in the vault and in the backup, "
            "everything else is copied. Either way the command names what is not whole, and fails. What was copied "
            "before is held against the vault by its size, and what was cut short is copied again; --verify reads all "
            "of it. If the vault, the tags or the accounts are gone altogether, as when a disk is not mounted, the "
            "backup keeps them and the command fails; into a new folder nothing is copied then. "
            "The search index and the vectors for search by meaning are not "
            "copied: `siftd rebuild` makes them again, also from the backup as it lies there (--vault FOLDER/vault, "
            "and so on). To make all vectors again can take an hour or more on this machine, or costs what a provider "
            "asks for: to spare that, copy vectors/ from siftd's data folder too, while no siftd runs. Not copied "
            "either are config.toml, pricing.toml and what you are signed in to: keep a copy of your own of these two "
            "files, and sign in again. To restore, copy vault/, annotations/, accounts/ and siftd.db, as many of them "
            "as the backup has, back to siftd's data folder and run `siftd rebuild`. If siftd has been used on that "
            "machine since, move away what it has there first: a copy laid over it would take the place of newer logs "
            "and tags. If the machine pushes to a server, run `siftd db pull NAME` next, before `siftd ingest` or "
            "`siftd serve` takes in logs: what it captures anew, the server has as something else. To restore one "
            "account, copy its folder back into accounts/ and run `siftd ingest`."
        ),
        parents=[shared],
    )
    backup.add_argument("folder", metavar="FOLDER", help="Where to keep the backup: a new folder, or an earlier backup")
    backup.add_argument(
        "--verify",
        action="store_true",
        help="Also read every piece of text in the backup and copy again what is damaged, and the old database anyway",
    )
    push = commands.add_parser(
        "push",
        help="Send a siftd server what it is to get and does not have",
        description=(
            "Send a siftd server what this machine has captured, tagged and erased and the server does not have. What "
            'the server is to get stands in config.toml, under [sync.remotes.NAME]: push = "everything", or a list of '
            "projects by name. A server with a list is not sent a conversation whose project is a guess, nor told the "
            "name of any other project. What was erased here is erased there too."
        ),
        parents=[shared],
    )
    push.add_argument("remote", metavar="NAME", help="The server, as [sync.remotes.NAME] in config.toml calls it")
    push.add_argument("--dry-run", action="store_true", help="Say what would be sent, and send nothing")
    pull = commands.add_parser(
        "pull",
        help="Bring back from a siftd server what this machine does not have",
        description=(
            "Bring back what a siftd server holds of yours and this machine does not have: the sessions of all your "
            "machines, their tags, and what was erased. It is erased here too."
        ),
        parents=[shared],
    )
    pull.add_argument("remote", metavar="NAME", help="The server, as [sync.remotes.NAME] in config.toml calls it")
    old = commands.add_parser(
        "import",
        help="Take in what only siftd.db has, the database of siftd 0.17, so that it can be put away",
        description=(
            "Take into the vault what only siftd.db has, the database of siftd 0.17 and earlier: the conversations "
            "whose logs are gone, the ids by which it knew the others, and the tags. siftd shows those conversations "
            "already, but reads them from that file every time, and cannot erase, push or pull them; from then on they "
            "are as any other. It needs an index that is up to date, so run `siftd ingest` first. siftd.db is only "
            "read. What was imported already is not imported again: where an import was cut off, run `siftd ingest` "
            "and then import again. When the command says that siftd no longer needs siftd.db, delete the file or put "
            "it away; until you do, it still holds the text of conversations you erase. What siftd has no use for any "
            "more stays in there: which searches were run, pins, tags on folders and single exchanges, and the ids "
            "that 0.17 gave to single messages."
        ),
        parents=[shared],
    )
    old.add_argument("--dry-run", action="store_true", help="Say what would be imported, and import nothing")


@dataclass(frozen=True)
class _Done:
    """What a command did, and how it says so: ``said`` to a person, ``as_json`` to a program."""

    answer: object
    as_json: Mapping[str, Any]
    said: Sequence[str]
    warnings: Sequence[Remainder] = ()
    errors: Sequence[Remainder] = ()
    whole: bool = True


def run(ns: argparse.Namespace, ctx: CallContext, line: Line, *, stdout: TextIO, stderr: TextIO) -> int:
    command, what = {
        "backup": (_back_up, lambda: f"backup to {Path(ns.folder).expanduser().absolute()}"),
        "import": (_import, lambda: "import"),
        "pull": (_pull, lambda: f"pull from {ns.remote}"),
        "push": (_push, lambda: f"push to {ns.remote}"),
    }[ns.db_command]
    try:
        if getattr(ns, "dry_run", False):
            with line:
                done = command(ns, ctx)
        else:
            with line, journal.run(what(), ctx.index_path) as this:
                done = command(ns, ctx)
                this.did(done.answer, (*done.warnings, *done.errors), whole=done.whole)
    except (RemoteError, VaultError, IndexUnavailableError, IndexBusyError, OSError, ValueError) as exc:
        stderr.write(f"error: {exc}\n")
        if isinstance(exc, Diverged):
            stderr.write(_how_to_go_on(ns, ctx) + "\n")
        return 2 if ns.db_command == "backup" and isinstance(exc, ValueError) else 1
    for kind, notes in (("warning", done.warnings), ("error", done.errors)):
        for note in notes:
            stderr.write(f"{kind}: {note.note}\n")
    if ns.out_json:
        stdout.write(render_json(done.as_json) + "\n")
    elif not ns.quiet:
        stdout.write("\n".join(done.said) + "\n")
    return 0 if done.whole else 1


def _how_to_go_on(ns: argparse.Namespace, ctx: CallContext) -> str:
    """What a person can do whose machine and server do not have one history of it."""
    if ns.db_command == "push":
        return f"Nothing was sent. `siftd db pull {ns.remote}` brings what is missing here, or says why it cannot."
    has = f"{ns.remote} has other logs under the name of this machine than there are here."
    return f"{has} {_not_one_history(ns.remote, ctx)}"


def _not_one_history(remote: str, ctx: CallContext) -> str:
    return (
        "If another machine has the name of this one too, give one of them another: `name` under [device] in "
        "config.toml. If this one was set up again, or put back from a backup, and took in logs before it pulled, "
        f"move {ctx.vault_dir} away and run `siftd rebuild`, `siftd db pull {remote}` and `siftd ingest`. "
        "Keep what you moved until you see that nothing is missing."
    )


def _import(ns: argparse.Namespace, ctx: CallContext) -> _Done:
    if unnamed := lacks_a_name(ns.device, path=ctx.config_path):
        raise CannotImport(unnamed)
    done = import_old_database(ctx, dry_run=ns.dry_run)
    stay = [
        Remainder(
            "only-in-old-database",
            f"{_conversations(count)} stay{'s' * (count == 1)} in siftd.db alone: {why}",
            count,
        )
        for why, count in done.left.items()
    ]
    return _Done(done, asdict(done), _said_of_import(done, ctx), (*done.notes, *stay), whole=not done.left)


def _conversations(count: int) -> str:
    return counted(count, "conversation")


def _said_of_import(done: OldImport, ctx: CallContext) -> list[str]:
    verb = "Would import" if done.dry_run else "Imported"
    lines = []
    if done.conversations:
        lines.append(f"{verb} {_conversations(done.conversations)} that nothing but siftd.db had")
    if done.fuller:
        lines.append(f"{verb} {_conversations(done.fuller)} that siftd.db says more of than the log")
    if lines and done.size:
        lines[-1] += f", {sized(done.size)}"
    if done.names:
        project = "project" if done.names == 1 else "projects"
        lines.append(f"{verb} the old ids and {project} of {_conversations(done.names)} that siftd has already")
    if done.tags:
        lines.append(f"{verb} {counted(done.tags, 'tag')}")
    not_needed = not done.left and not (done.dry_run and lines)
    if not lines:
        lines.append("Nothing to import")
    if done.empty:
        lines.append(f"Left out {_conversations(done.empty)} in which nobody said anything, as siftd does everywhere")
    if done.erased:
        lines.append(
            f"Left out what siftd.db still says of {_conversations(done.erased)} that something was erased from"
        )
    if not_needed:
        lines.append(f"siftd does not need {ctx.legacy_db} any more: you can delete it, or put it away")
    return lines


def _push(ns: argparse.Namespace, ctx: CallContext) -> _Done:
    remote = Remote.configured(ns.remote, ctx.config_path)
    with HttpSide(remote, step=ctx.step) as side:
        side.check()
        done = push_to(ctx, remote, side, dry_run=ns.dry_run)
    choice, warnings = done.choice, [*_apart(done, ctx), *_warnings(done, done.choice)]
    if done.erased_before and not done.dry_run:
        warnings.append(Remainder("erased-before", f"not sent: {_kept_back(done)}", len(done.erased_before)))
    if done.unchecked:
        note = (
            f"the index at {ctx.index_path} cannot be read, so nobody can say whether the vault has a log again that "
            "something was erased from, and which would not have been sent: `siftd ingest` makes the index anew"
        )
        warnings.append(Remainder("not-checked", note))
    return _Done(done, _as_json(done, choice), _said(done, choice), warnings)


def _kept_back(done: Pushed) -> str:
    """Why some logs are never sent, and what a person can do."""
    count, there = len(done.erased_before), sum(one.is_there for one in done.erased_before)
    logs, at_most = [one.log for one in done.erased_before], _MOST_NAMED if done.dry_run else _NAMED
    why = f"{counted(count, 'log')}, {erased_before(logs, at_most=at_most)}"
    if not there:
        return why
    has = _it(there) if there == count else f"{there:,} of them"
    return f"{why}. {done.remote} has {has} from before"


def _pull(ns: argparse.Namespace, ctx: CallContext) -> _Done:
    remote = Remote.configured(ns.remote, ctx.config_path)
    with HttpSide(remote, step=ctx.step) as side:
        side.check()
        done = pull_from(ctx, remote, side)
    return _Done(done, _as_json(done, None), _said(done, None), (*done.notes, *_warnings(done, None)))


_NAMED = 5  # logs in a line, of those that all have the same said of them


def _apart(done: Pushed, ctx: CallContext) -> list[Remainder]:
    """That logs were not sent of which the server has something else, and what a person can do."""
    if not (names := [source_of(left.log) for left in done.left_out if isinstance(left.why, Diverged)]):
        return []
    those, more = ", ".join(names[:_NAMED]), f" and {len(names) - _NAMED:,} more" if len(names) > _NAMED else ""
    note = (
        f"{counted(len(names), 'log')} not sent, as {done.remote} has something else of {_it(len(names))} than this "
        f"machine: {those}{more}. Neither copy changes, and what was erased of {_it(len(names))} here is still there. "
        f"{_not_one_history(done.remote, ctx)}"
    )
    return [Remainder("log-left-out", note, len(names))]


def _warnings(done: Pushed | Pulled, choice: Choice | None) -> list[Remainder]:
    left_out = (left for left in done.left_out if not isinstance(left.why, Diverged))
    said = [Remainder("log-left-out", f"{left.why}: left out") for left in left_out]
    for server, count in done.not_own.items() if isinstance(done, Pushed) else ():
        note = (
            f"{_conversations(count)} not sent, as only {server} says that {_it(count)} came from this machine: "
            "capture the log again where there still is one, or pull from a server that gets everything"
        )
        said.append(Remainder("not-sent", note, count))
    for name, count in done.other_names.items() if isinstance(done, Pushed) else ():
        note = (
            f"{_conversations(count)} not sent, as {'it is' if count == 1 else 'they are'} here under the name {name}, "
            f"which this machine does not have now: `siftd --device {name} db push {done.remote}` sends {_it(count)}"
        )
        said.append(Remainder("not-sent", note, count))
    if choice and choice.unknown:
        names = " or ".join(map(repr, choice.unknown))
        said.append(Remainder("unknown-project", f"no project here is called {names}", len(choice.unknown)))
    if choice and choice.unread:
        note = (
            f"{counted(choice.unread, 'log')} not sent, as the index has not read all of {_it(choice.unread)}: "
            "`siftd ingest` reads what is new"
        )
        said.append(Remainder("not-sent", note, choice.unread))
    if choice and choice.mixed:
        note = (
            f"{counted(choice.mixed, 'log')} not sent, with conversations of these projects and of others, or room "
            "for them (OpenCode keeps all of a person's in one file): siftd sends a log whole"
        )
        said.append(Remainder("not-sent", note, choice.mixed))
    if choice and choice.guesses and isinstance(done, Pushed) and not done.dry_run:
        count = len(choice.guesses)
        note = (
            f"{_conversations(count)} not sent, as the project of {_it(count)} is a guess: "
            f"`siftd db push {done.remote} --dry-run` says which"
        )
        said.append(Remainder("not-sent", note, count))
    astray = _astray(done, choice) if choice and isinstance(done, Pushed) and not done.dry_run else ()
    for is_there, what, to_do, those in astray:
        note = f"{what}. `siftd db push {done.remote} --dry-run` says which, and {to_do}"
        said.append(Remainder("not-known-there" if is_there else "not-sent", note, len(those)))
    return said


#: What there is to say of conversations that a server does not know to be where they are here, or would not: by whether
#: it has them, and whether that is sure or only may be so.
_ASTRAY = {
    (False, True): "{not_sent}, as {remote} would not know which project {it_is} in here: what says so does not go "
    "there, or {remote} has heard otherwise",
    (False, False): "{not_sent}, as {remote} may not know which project {it_is} in here: it has logs that are not here "
    "as they are there, and `siftd db pull {remote}` gets those of other machines",
    (True, True): "on {remote} already, and it does not know which project {it_is} in here: what says so does not go "
    "there, or {remote} has heard otherwise",
    (True, False): "on {remote} already, and it may not know which project {it_is} in here: it has logs that are not "
    "here as they are there, and `siftd db pull {remote}` gets those of other machines",
}


def _astray(done: Pushed, choice: Choice) -> Iterator[tuple[bool, str, str, list[Astray]]]:
    """Those, by whether the server has them, with what there is to say of them, and with what a person can do."""
    not_sent = "not to be sent" if done.dry_run else "not sent"
    for (is_there, is_known), what in _ASTRAY.items():
        alike = [one for one in (choice.stray if is_there else choice.would_stray) if one.is_known == is_known]
        for by_old in (False, True):
            if not (those := [one for one in alike if one.by_old_database == by_old]):
                continue
            it_is, them = ("it is", "it") if len(those) == 1 else ("they are", "them")
            said = what.format(not_sent=not_sent, remote=done.remote, it_is=it_is)
            to_do = f"`siftd project NAME ID` {'tells it' if is_there else f'sends {them}'}"
            if by_old:
                said += f". Here only siftd.db says it, of which {done.remote} hears nothing"
                to_do = "`siftd db import` takes that in, and the next push after it "
                to_do += "tells it" if is_there else f"sends {them}"
            yield is_there, f"{_conversations(len(those))} {said}", to_do, those


def _it(count: int) -> str:
    return "it" if count == 1 else "them"


def _as_json(done: Pushed | Pulled, choice: Choice | None) -> dict[str, object]:
    out: dict[str, object] = {
        "remote": done.remote,
        "sessions": done.sessions,
        "bytes": done.size,
        "left_out": [f"{left.device}/{left.log}" for left in done.left_out],
    }
    if isinstance(done, Pushed):
        out |= {"dry_run": done.dry_run, "not_own": done.not_own, "other_names": done.other_names}
        out["erased_before"] = [asdict(one) for one in done.erased_before]
    else:
        out["erased"] = [asdict(log) for log in done.erased]
        out |= {"not_heard": done.not_heard, "in_our_name": done.in_our_name}
        out |= {"not_theirs": done.not_theirs, "not_erased": done.not_erased}
    if choice:
        out["projects"] = [asdict(project) for project in choice.projects]
        out["unknown_projects"] = choice.unknown
        out["held_back"] = {
            "unread": choice.unread,
            "mixed": choice.mixed,
            "in_no_project": choice.in_none,
            "guessed": [asdict(guess) for guess in choice.guesses],
            "not_known_there": [asdict(one) for one in choice.would_stray],
        }
        out["not_known_there"] = [asdict(one) for one in choice.stray]
    return out


def _said(done: Pushed | Pulled, choice: Choice | None) -> list[str]:
    what = _conversations(done.sessions) if done.sessions else "tags or erasures"
    size = sized(done.size)
    if isinstance(done, Pulled):
        lines = [f"Pulled {what} from {done.remote}, {size}" if done.size else f"Nothing new on {done.remote}"]
        lines += _said_of_erased(done)
        if done.not_heard:
            times = "once" if done.not_heard == 1 else f"{done.not_heard:,} times"
            lines.append(
                f"  Not taken in: {times} it says which project something is in. That decides what is sent to a server "
                "for some projects, so only one that gets everything may say it"
            )
        if done.in_our_name:
            tags = "a tag" if done.in_our_name == 1 else f"{done.in_our_name:,} tags"
            lines.append(
                f"  Not taken in: {tags} in the name of this machine, which did not give {_it(done.in_our_name)}"
            )
        if done.not_theirs:
            are = "It is" if done.not_theirs == 1 else "They are"
            lines.append(
                f"  Not taken in: what {done.remote} has more of {_conversations(done.not_theirs)} than this machine. "
                f"{are} in the name of this machine, or here from another server"
            )
        if done.not_erased:
            lines.append(f"  Not taken in: {counted(done.not_erased, 'erasure')} of what {done.remote} was not sent")
    elif done.dry_run:
        lines = [f"Would send {what} to {done.remote}" if done.size else f"Nothing to send to {done.remote}"]
        if done.erased_before:
            lines.append(f"Not to be sent: {_kept_back(done)}")
    elif done.size or not done.erased_before:
        lines = [f"Pushed {what} to {done.remote}, {size}" if done.size else f"Nothing new for {done.remote}"]
    else:
        lines = [f"Nothing sent to {done.remote}, and {counted(len(done.erased_before), 'log')} held back"]
    if choice and isinstance(done, Pushed) and done.dry_run:
        lines.append("It is to get the conversations of these projects:")
        for project in choice.projects:
            lines.append(f"  {project.name}: {project.sessions:,} here")
            lines += [f"    {place}" for place in (*project.remotes, *project.folders)]
        lines += _said_of_each(done, choice)
        if choice.in_none:
            are = "is" if choice.in_none == 1 else "are"
            lines.append(f"{_conversations(choice.in_none)} here {are} in no project")
    return lines


def _said_of_erased(done: Pulled) -> list[str]:
    """Which conversations went from this machine, by their logs: what they said is gone, and is not said here."""
    if not done.erased:
        return []
    lines = [f"{_conversations(len(done.erased))} erased elsewhere, and now here too:"]
    for log in done.erased:
        what = f"some of {log.source}" if log.part else log.source
        where = f"by {log.by} on {log.on}" if log.by else f"on {log.on}"
        of = " and ".join(log.devices)
        lines.append(f"  {what} of {of}, erased {where}{f': {log.reason}' if log.reason else ''}")
    return lines


def _said_of_each(done: Pushed, choice: Choice) -> list[str]:
    """Those that a person can say yes to, or which project they are in, each by its title."""
    lines = _listed(
        "Not to be sent, as it is a guess that they are of these projects:",
        [(one.project, KNOWN_BY[one.project_by], one) for one in choice.guesses],
    )
    by_old = list[str]()
    for _, what, to_do, those in _astray(done, choice):
        named = [_there(one) for one in those]
        if those[0].by_old_database:
            by_old += _listed(f"{what}: {to_do}:", named)
        else:
            lines += _listed(f"{what}:", named)
    if lines:
        lines.append(
            "`siftd project NAME ID` says it of those that you name. With `--folder PATH` it is said of all in a folder"
        )
    return lines + by_old


def _there(one: Astray) -> tuple[str, str, Astray]:
    there = f"there in {one.there or 'none'}" if one.is_known else "there maybe in another"
    if one.there_by is not None and one.there_by not in KNOWN:
        there += f", {KNOWN_BY[one.there_by]}"
    return one.project or "in no project here", there, one


def _listed(what: str, found: list[tuple[str, str, Guess]] | list[tuple[str, str, Astray]]) -> list[str]:
    """Conversations by their project here and by what there is to say of them, then by their folder."""
    if not found:
        return []
    together: dict[tuple[str, str], list[Guess | Astray]] = {}
    for project, why, one in found:
        together.setdefault((project, why), []).append(one)
    lines = [what]
    for (project, why), those in sorted(together.items()):
        lines.append(f"  {project}: {_conversations(len(those))}, {why}")
        for folder, there in itertools.groupby(sorted(those, key=_folder_and_title), key=lambda one: one.folder):
            named = [f"      {one.id}  {on_one_line(one.title, _MOST_OF_A_TITLE)}" for one in there]
            lines += [f"    {folder or 'in no folder'}", *named[:_MOST_NAMED]]
            if (more := len(named) - _MOST_NAMED) > 0:
                lines.append(f"      and {more:,} more: --json names them all")
    return lines


def _folder_and_title(one: Guess | Astray) -> tuple[str, str]:
    return one.folder or "", one.title


def _back_up(ns: argparse.Namespace, ctx: CallContext) -> _Done:
    done = back_up(
        Path(ns.folder).expanduser(),
        vault_dir=ctx.vault_dir,
        annotations_dir=ctx.annotations_dir,
        legacy_db=ctx.legacy_db,
        accounts_dir=ctx.accounts_dir,
        index_path=ctx.index_path,
        verify=ns.verify,
    )
    kept = "has lost records that the backup still holds: the backup kept them"
    warnings = [Remainder("log-shorter", f"{log} {kept}") for log in done.ahead[:_MOST_NAMED]]
    if (more := len(done.ahead) - _MOST_NAMED) > 0:
        others = "has 1 other" if more == 1 else f"have {more:,} others"
        warnings.append(Remainder("log-shorter", f"and so {others} (--json names all)", more))
    if done.mended:
        note = f"{counted(done.mended, 'file')} in the backup had been damaged: copied again"
        warnings.append(Remainder("damaged", note, done.mended))
    for folder in done.not_accounts:
        note = f"{folder} is not named as an account's folder is: it was not backed up"
        warnings.append(Remainder("not-an-account", note))
    lost = (
        "is not there or has nothing in it, and the backup has: it keeps that. Is its disk mounted? If you did away "
        "with it, begin a new backup in another folder"
    )
    errors = [Remainder("gone", f"{gone} {lost}") for gone in done.gone]
    if done.own_left_out:
        note = f"{_OWN} was not backed up: {done.own_left_out}. The backup keeps what it had of it"
        errors.append(Remainder("not-backed-up", note))
    for account, why in done.accounts_left_out.items():
        note = f"{account} was not backed up: {why}. The backup keeps what it had of this account"
        errors.append(Remainder("not-backed-up", note))
    if done.legacy_left_out:
        note = f"{done.legacy_left_out}. The backup keeps the copy it had, if it had one"
        errors.append(Remainder("not-backed-up", note, ids=(str(ctx.legacy_db),)))  # `why` may quote sqlite
    if done.erased:
        still = "still has" if done.erased == 1 else "still have"
        note = (
            f"{_conversations(done.erased)} in the backup {still} what was erased, as the vault does not say any more "
            "that it was. Only the index here knows: one made of the backup on another machine shows it. Is a disk not "
            "mounted? If what the vault said is gone for good, `siftd doctor` names the logs to erase again, and "
            "`siftd db import` takes in the rest of siftd.db: delete that file then, and begin a new backup in another "
            "folder"
        )
        errors.append(Remainder("erased-in-backup", note, done.erased))
    if done.not_whole:
        logs = "1 log is" if len(done.not_whole) == 1 else f"{len(done.not_whole):,} logs are"
        which = tuple(f"{log.address}{f' of {log.account}' if log.account else ''}" for log in done.not_whole)
        lines = [f"{logs} not whole in the backup, as some of the text is missing or damaged here too:"]
        lines += [f"  {log}" for log in which[:_MOST_NAMED]]
        if (more := len(which) - _MOST_NAMED) > 0:
            lines.append(f"  and {more:,} more (--json names them all)")
        errors.append(Remainder("log-not-whole", "\n".join(lines), len(which), which))
    return _Done(done, asdict(done), [_summary(done)], warnings, errors, whole=not errors)


def _summary(done: BackupResult) -> str:
    wrote = [f"wrote {counted(done.files_written, 'file')}, {sized(done.bytes_written)}"] if done.files_written else []
    old = ["copied the old database"] if done.legacy_copied else []
    news = ", and ".join(wrote + old) or "nothing new"
    but = f", but not {_OWN}" if done.own_left_out else ""
    total = len(done.accounts) + len(done.accounts_left_out)
    whose = f", with {len(done.accounts):,} of {counted(total, 'account')}" if total else ""
    read = ""
    if done.verified is not None:
        read = f"; {counted(done.verified, 'piece')} of text in it read and found whole"
        if done.own_left_out or done.accounts_left_out or done.not_whole:
            read += ", but not all"
    return f"Backed up to {done.target}{but}{whose}: {news}{read}"
