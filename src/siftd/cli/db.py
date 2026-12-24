"""``siftd db``: back up what siftd keeps, push it to a server or pull it from one, and take in the old database."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path
from typing import TextIO

from rawcask import VaultError

from siftd.capture.exchange import ExchangeError
from siftd.index import IndexBusyError, IndexUnavailableError
from siftd.surface.backup import BackupResult, back_up
from siftd.surface.importing import OldImport, import_old_database
from siftd.surface.ops import CallContext, update_index_of
from siftd.surface.projects import KNOWN_BY
from siftd.surface.remote import HttpSide, Remote, RemoteError
from siftd.surface.render import render_json
from siftd.surface.sync import Choice, Guess, Pulled, Pushed, pull_from, push_to

_OWN = "what this machine itself captured and tagged"


def add_parser(subparsers: argparse._SubParsersAction, shared: argparse.ArgumentParser) -> None:
    parser = subparsers.add_parser("db", help="Back up, push and pull what siftd keeps", parents=[shared])
    commands = parser.add_subparsers(dest="db_command", metavar="COMMAND", required=True)
    backup = commands.add_parser(
        "backup",
        help="Copy the captured logs, the tags, what others pushed and the old database into a folder",
        description=(
            "Copy the captured logs, the tags and the database of siftd 0.17 and earlier into a folder, while siftd "
            "keeps running; on a server also everything people pushed to it, each account by itself. Run it again with "
            "the same folder to add what is new; text erased since then leaves the backup too. If files of this "
            "machine's own, or of an account, are damaged, none of that store is copied and the backup keeps what it "
            "had of it; the rest is still backed up, and the command says what is damaged and fails. The search index "
            "and the embeddings are not copied: `siftd rebuild` makes them again, also from the backup as it lies "
            "there (--vault FOLDER/vault, and so on). To restore, copy vault/, annotations/, accounts/ and siftd.db, "
            "as many of them as the backup has, back to siftd's data folder and run `siftd rebuild`. To restore one "
            "account, copy its folder back into accounts/ and run `siftd ingest`."
        ),
        parents=[shared],
    )
    backup.add_argument("folder", metavar="FOLDER", help="Where to keep the backup: a new folder, or an earlier backup")
    push = commands.add_parser(
        "push",
        help="Send a siftd server what it is to get and does not have",
        description=(
            "Send a siftd server what this machine has captured, tagged and erased since the last push. What the "
            'server is to get stands in config.toml, under [sync.remotes.NAME]: push = "everything", or a list of '
            "projects by name. Such a server is not sent a conversation whose project is a guess, nor told the name of "
            "any other project. What was erased here is erased there too."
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
            "read. What was imported already is not imported again, so an import that was cut off is finished by the "
            "next. When the command says that siftd no longer needs siftd.db, delete the file or put it away; until "
            "you do, it still holds the text of conversations you erase. What siftd has no use for any more stays in "
            "there: which searches were run, pins, and tags on folders and single exchanges."
        ),
        parents=[shared],
    )
    old.add_argument("--dry-run", action="store_true", help="Say what would be imported, and import nothing")


def run(ns: argparse.Namespace, ctx: CallContext, *, stdout: TextIO, stderr: TextIO) -> int:
    command = {"backup": _back_up, "import": _import}.get(ns.db_command, _exchange)
    return command(ns, ctx, stdout=stdout, stderr=stderr)


def _import(ns: argparse.Namespace, ctx: CallContext, *, stdout: TextIO, stderr: TextIO) -> int:
    try:
        done = import_old_database(ctx, dry_run=ns.dry_run)
    except (ValueError, VaultError, IndexUnavailableError, IndexBusyError, OSError) as exc:
        stderr.write(f"error: {exc}\n")
        return 1
    for remainder in done.notes:
        stderr.write(f"warning: {remainder.note}\n")
    for why, count in done.left.items():
        stderr.write(f"warning: {_conversations(count)} stay{'s' * (count == 1)} in siftd.db alone: {why}\n")
    if ns.out_json:
        stdout.write(render_json(asdict(done)) + "\n")
    elif not ns.quiet:
        stdout.write("\n".join(_said_of_import(done, ctx)) + "\n")
    return 1 if done.left else 0


def _size(count: int) -> str:
    return f"{count / 2**20:,.1f} MiB" if count >= 2**20 // 10 else f"{count / 2**10:,.1f} KiB"


def _conversations(count: int) -> str:
    return f"{count:,} conversation{'' if count == 1 else 's'}"


def _said_of_import(done: OldImport, ctx: CallContext) -> list[str]:
    verb = "Would import" if done.dry_run else "Imported"
    lines = []
    if done.conversations:
        lines.append(f"{verb} {_conversations(done.conversations)} that nothing but siftd.db had")
    if done.fuller:
        lines.append(f"{verb} {_conversations(done.fuller)} that siftd.db says more of than the log")
    if lines and done.size:
        lines[-1] += f", {_size(done.size)}"
    if done.names:
        project = "project" if done.names == 1 else "projects"
        lines.append(f"{verb} the old ids and {project} of {_conversations(done.names)} that siftd has already")
    if done.tags:
        lines.append(f"{verb} {done.tags:,} tag{'' if done.tags == 1 else 's'}")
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


def _exchange(ns: argparse.Namespace, ctx: CallContext, *, stdout: TextIO, stderr: TextIO) -> int:
    notes: tuple[str, ...] = ()
    try:
        remote = Remote.configured(ns.remote, ctx.config_path)
        with HttpSide(remote) as side:
            side.check()
            if ns.db_command == "push":
                done: Pushed | Pulled = push_to(ctx, remote, side, dry_run=ns.dry_run)
            else:
                done = pull_from(ctx, remote, side)
        if isinstance(done, Pulled):  # also with nothing new: the index may have missed what an earlier pull brought
            notes = tuple(remainder.note for remainder in update_index_of(ctx))
    except (RemoteError, ExchangeError, IndexUnavailableError, IndexBusyError, OSError) as exc:
        stderr.write(f"error: {exc}\n")
        return 1
    choice = done.choice if isinstance(done, Pushed) else None
    for note in (*notes, *_warnings(done, choice)):
        stderr.write(f"warning: {note}\n")
    if ns.out_json:
        stdout.write(render_json(_as_json(done, choice)) + "\n")
    elif not ns.quiet:
        stdout.write("\n".join(_said(done, choice)) + "\n")
    return 0


def _warnings(done: Pushed | Pulled, choice: Choice | None) -> list[str]:
    said = [f"{left.why}: it was left out" for left in done.left_out]
    if choice and choice.unknown:
        said.append(f"no project here is called {' or '.join(map(repr, choice.unknown))}")
    if choice and choice.unread:
        said.append(
            f"{_logs(choice.unread)} not sent, as the index has not read all of {_it(choice.unread)}: `siftd ingest` "
            "reads what is new"
        )
    if choice and choice.mixed:
        said.append(
            f"{_logs(choice.mixed)} not sent, with sessions of these projects and of others, or room for them "
            "(OpenCode keeps all of a person's in one file): siftd sends a log whole"
        )
    if choice and choice.guesses and isinstance(done, Pushed) and not done.dry_run:
        said.append(
            f"{_conversations(len(choice.guesses))} not sent, as the project of {_it(len(choice.guesses))} is a guess: "
            f"`siftd db push {done.remote} --dry-run` says which"
        )
    return said


def _logs(count: int) -> str:
    return f"{count:,} log{'' if count == 1 else 's'}"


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
        out["dry_run"] = done.dry_run
    else:
        out["erased"] = [asdict(log) for log in done.erased]
        out |= {"not_heard": done.not_heard, "in_our_name": done.in_our_name, "not_theirs": done.not_theirs}
    if choice:
        out["projects"] = [asdict(project) for project in choice.projects]
        out["unknown_projects"] = choice.unknown
        out["held_back"] = {
            "unread": choice.unread,
            "mixed": choice.mixed,
            "in_no_project": choice.in_none,
            "guessed": [asdict(guess) for guess in choice.guesses],
        }
    return out


def _said(done: Pushed | Pulled, choice: Choice | None) -> list[str]:
    what = f"{done.sessions:,} session{'' if done.sessions == 1 else 's'}" if done.sessions else "tags or erasures"
    size = _size(done.size)
    if isinstance(done, Pulled):
        lines = [f"Pulled {what} from {done.remote}, {size}" if done.size else f"Nothing new on {done.remote}"]
        for log in done.erased:
            why = f": {log.reason}" if log.reason else ""
            what = f"some of {log.source}" if log.part else log.source
            lines.append(f"  {log.by} erased {what} on {done.remote}, and it is gone here too{why}")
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
            what, are = (
                ("1 session", "It is") if done.not_theirs == 1 else (f"{done.not_theirs:,} sessions", "They are")
            )
            lines.append(
                f"  Not taken in: what {done.remote} has more of {what} than this machine. {are} in the name of this "
                "machine, or here from another server"
            )
    elif done.dry_run:
        lines = [f"Would send {what} to {done.remote}" if done.size else f"Nothing to send to {done.remote}"]
    else:
        lines = [f"Pushed {what} to {done.remote}, {size}" if done.size else f"Nothing new for {done.remote}"]
    if choice and isinstance(done, Pushed) and done.dry_run:
        lines.append("It is to get the sessions of these projects:")
        for project in choice.projects:
            lines.append(f"  {project.name}: {project.sessions:,} here")
            lines += [f"    {place}" for place in (*project.remotes, *project.folders)]
        lines += _said_of_guesses(choice)
        if choice.in_none:
            lines.append(f"{_logs(choice.in_none)} here {'is' if choice.in_none == 1 else 'are'} in no project")
    return lines


def _said_of_guesses(choice: Choice) -> list[str]:
    if not choice.guesses:
        return []
    lines = ["Not to be sent, as it is a guess that they are of these projects:"]
    for (project, by), found in sorted(_together(choice.guesses).items()):
        lines.append(f"  {project}: {_conversations(len(found))}, {KNOWN_BY[by]}")
        folders = Counter(guess.folder for guess in found if guess.folder)
        lines += [f"    {count:,} in {folder}" for folder, count in sorted(folders.items())]
    lines.append("`siftd project NAME --folder PATH` says it of all in a folder, and `siftd project NAME ID` of one")
    return lines


def _together(guesses: Iterable[Guess]) -> dict[tuple[str, str], list[Guess]]:
    found: dict[tuple[str, str], list[Guess]] = {}
    for guess in guesses:
        found.setdefault((guess.project, guess.project_by), []).append(guess)
    return found


def _back_up(ns: argparse.Namespace, ctx: CallContext, *, stdout: TextIO, stderr: TextIO) -> int:
    try:
        done = back_up(
            Path(ns.folder).expanduser(),
            vault_dir=ctx.vault_dir,
            annotations_dir=ctx.annotations_dir,
            legacy_db=ctx.legacy_db,
            accounts_dir=ctx.accounts_dir,
        )
    except (OSError, ValueError) as exc:
        stderr.write(f"error: {exc}\n")
        return 2 if isinstance(exc, ValueError) else 1
    for log in done.ahead:
        stderr.write(f"warning: {log} has lost records that the backup still holds: the backup kept them\n")
    for folder in done.not_accounts:
        stderr.write(f"warning: {folder} is not named as an account's folder is: it was not backed up\n")
    if done.own_left_out:
        stderr.write(f"error: {_OWN} was not backed up: {done.own_left_out}. The backup keeps what it had of it\n")
    for account, why in done.accounts_left_out.items():
        stderr.write(f"error: {account} was not backed up: {why}. The backup keeps what it had of this account\n")
    if ns.out_json:
        stdout.write(render_json(asdict(done)) + "\n")
    elif not ns.quiet:
        stdout.write(_summary(done) + "\n")
    return 1 if done.own_left_out or done.accounts_left_out else 0


def _summary(done: BackupResult) -> str:
    size = f"{done.files_written:,} files, {done.bytes_written / 2**20:,.1f} MiB"
    old = ", and the old database" if done.legacy_copied else ""
    but = f", but not {_OWN}" if done.own_left_out else ""
    total = len(done.accounts) + len(done.accounts_left_out)
    whose = f", with {len(done.accounts):,} of {total:,} account{'s' if total != 1 else ''}" if total else ""
    return f"Backed up to {done.target}{but}{whose}: wrote {size}{old}"
