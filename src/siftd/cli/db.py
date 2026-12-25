"""``siftd db``: back up what siftd keeps, push it to a server or pull it from one, and take in the old database."""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, TextIO

from faceplate import Remainder
from rawcask import VaultError

from siftd.capture.exchange import Diverged
from siftd.index import IndexBusyError, IndexUnavailableError
from siftd.surface import journal
from siftd.surface.backup import BackupResult, back_up
from siftd.surface.importing import OldImport, import_old_database
from siftd.surface.ops import CallContext, update_index_of
from siftd.surface.remote import HttpSide, Remote, RemoteError
from siftd.surface.render import counted, render_json, sized
from siftd.surface.sync import Choice, Pulled, Pushed, pull_from, push_to

COMMANDS = ("backup", "import", "pull", "push")
_OWN = "what this machine itself captured and tagged"
_MOST_NAMED = 20  # in a warning or an error


def add_parser(subparsers: argparse._SubParsersAction, shared: argparse.ArgumentParser) -> None:
    parser = subparsers.add_parser("db", help="Back up, push and pull what siftd keeps", parents=[shared])
    commands = parser.add_subparsers(dest="db_command", metavar="COMMAND", required=True)
    backup = commands.add_parser(
        "backup",
        help="Copy the captured logs, the tags, what others pushed and the old database into a folder",
        description=(
            "Copy the captured logs, the tags and the database of siftd 0.17 and earlier into a folder, while siftd "
            "keeps running; on a server also everything people pushed to it, each account by itself. Run it again with "
            "the same folder to add what is new; text erased since then leaves the backup too. One that was cut off is "
            "finished by the next, and a second one into the same folder at the same time is refused. If the logs or "
            "tags of this machine's own, or of an account, are damaged, none of that store is copied and the backup "
            "keeps what it had of it. If a piece of text is missing or damaged in the vault and in the backup, "
            "everything else is copied. Either way the command names what is not whole, and fails. What was copied "
            "before is held against the vault by its size, and what was cut short is copied again; --verify reads all "
            "of it. If the vault, the tags or the accounts are gone altogether, as when a disk is not mounted, the "
            "backup keeps them and the command fails. The search index and the embeddings are not copied: `siftd "
            "rebuild` makes them again, also from the backup as it lies there (--vault FOLDER/vault, and so on). Nor "
            "are config.toml, pricing.toml and what you are signed in to: keep a copy of your own of these two files, "
            "and sign in again. To restore, copy vault/, annotations/, accounts/ and siftd.db, as many of them as the "
            "backup has, back to siftd's data folder and run `siftd rebuild`. If siftd has been used on that machine "
            "since, move away what it has there first: a copy laid over it would take the place of newer logs and "
            "tags. If the machine pushes to a server, run `siftd db pull NAME` next, before `siftd ingest` or `siftd "
            "serve` takes in logs: what it captures anew, the server has as something else. To restore one account, "
            "copy its folder back into accounts/ and run `siftd ingest`."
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
            "Send a siftd server what this machine has captured, tagged and erased since the last push. What the "
            'server is to get stands in config.toml, under [sync.remotes.NAME]: push = "everything", or a list of '
            "projects by name. What was erased here is erased there too."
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
            "more stays in there: which searches were run, pins, and tags on folders and single exchanges."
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


def run(ns: argparse.Namespace, ctx: CallContext, *, stdout: TextIO, stderr: TextIO) -> int:
    command, what = {
        "backup": (_back_up, lambda: f"backup to {Path(ns.folder).expanduser().absolute()}"),
        "import": (_import, lambda: "import"),
        "pull": (_pull, lambda: f"pull from {ns.remote}"),
        "push": (_push, lambda: f"push to {ns.remote}"),
    }[ns.db_command]
    try:
        if getattr(ns, "dry_run", False):
            done = command(ns, ctx)
        else:
            with journal.run(what(), ctx.index_path) as this:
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
    return (
        f"{ns.remote} has other logs under the name of this machine than there are here. If another machine has that "
        "name too, give one of them another: `name` under [device] in config.toml. If this one was set up again, or "
        "put back from a backup, and took in logs before it pulled, "
        f"move {ctx.vault_dir} away and run `siftd rebuild`, `siftd db pull {ns.remote}` and `siftd ingest`. "
        "Keep what you moved until you see that nothing is missing."
    )


def _import(ns: argparse.Namespace, ctx: CallContext) -> _Done:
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
    with HttpSide(remote) as side:
        side.check()
        done = push_to(ctx, remote, side, dry_run=ns.dry_run)
    choice = done.choice
    return _Done(done, _as_json(done, choice), _said(done, choice), _warnings(done, choice))


def _pull(ns: argparse.Namespace, ctx: CallContext) -> _Done:
    remote = Remote.configured(ns.remote, ctx.config_path)
    with HttpSide(remote) as side:
        side.check()
        done = pull_from(ctx, remote, side)
    notes = update_index_of(ctx)  # also with nothing new: the index may have missed what an earlier pull brought
    return _Done(done, _as_json(done, None), _said(done, None), (*notes, *_warnings(done, None)))


def _warnings(done: Pushed | Pulled, choice: Choice | None) -> list[Remainder]:
    said = [Remainder("log-left-out", f"{left.why}: it was left out") for left in done.left_out]
    if choice and choice.unknown:
        names = " or ".join(map(repr, choice.unknown))
        said.append(Remainder("unknown-project", f"no project here is called {names}", len(choice.unknown)))
    if choice and choice.held_back:
        note = (
            f"{counted(choice.held_back, 'log')} not sent, as the index does not say of which project all of it is: "
            "`siftd ingest` reads what is new"
        )
        said.append(Remainder("not-sent", note, choice.held_back))
    if choice and choice.mixed:
        note = (
            f"{counted(choice.mixed, 'log')} not sent, with conversations of these projects and of others, or room "
            "for them (OpenCode keeps all of a person's in one file): siftd sends a log whole"
        )
        said.append(Remainder("not-sent", note, choice.mixed))
    return said


def _as_json(done: Pushed | Pulled, choice: Choice | None) -> dict[str, object]:
    out: dict[str, object] = {
        "remote": done.remote,
        "sessions": done.sessions,
        "bytes": done.size,
        "left_out": [f"{left.device}/{left.log}" for left in done.left_out],
    }
    if isinstance(done, Pushed):
        out["dry_run"] = done.dry_run
    else:
        out["erased"] = [asdict(log) for log in done.erased]
    if choice:
        out["projects"] = [asdict(project) for project in choice.projects]
        out["unknown_projects"], out["held_back"], out["mixed"] = choice.unknown, choice.held_back, choice.mixed
    return out


def _said(done: Pushed | Pulled, choice: Choice | None) -> list[str]:
    what = counted(done.sessions, "conversation") if done.sessions else "tags or erasures"
    size = sized(done.size)
    if isinstance(done, Pulled):
        lines = [f"Pulled {what} from {done.remote}, {size}" if done.size else f"Nothing new on {done.remote}"]
        for log in done.erased:
            why = f": {log.reason}" if log.reason else ""
            what = f"some of {log.source}" if log.part else log.source
            lines.append(f"  {log.by} erased {what} on {done.remote}, and it is gone here too{why}")
    elif done.dry_run:
        lines = [f"Would send {what} to {done.remote}" if done.size else f"Nothing to send to {done.remote}"]
    else:
        lines = [f"Pushed {what} to {done.remote}, {size}" if done.size else f"Nothing new for {done.remote}"]
    if choice and isinstance(done, Pushed) and done.dry_run:
        lines.append("It is to get the conversations of these projects:")
        for project in choice.projects:
            lines.append(f"  {project.name}: {project.sessions:,} here")
            lines += [f"    {place}" for place in (*project.remotes, *project.folders)]
    return lines


def _back_up(ns: argparse.Namespace, ctx: CallContext) -> _Done:
    done = back_up(
        Path(ns.folder).expanduser(),
        vault_dir=ctx.vault_dir,
        annotations_dir=ctx.annotations_dir,
        legacy_db=ctx.legacy_db,
        accounts_dir=ctx.accounts_dir,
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
