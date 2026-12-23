"""``siftd db``: copy what siftd keeps to somewhere else."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from pathlib import Path
from typing import TextIO

from rawcask import VaultError

from siftd.surface.backup import BackupResult, back_up
from siftd.surface.ops import CallContext
from siftd.surface.render import render_json


def add_parser(subparsers: argparse._SubParsersAction, shared: argparse.ArgumentParser) -> None:
    parser = subparsers.add_parser("db", help="Back up what siftd keeps", parents=[shared])
    commands = parser.add_subparsers(dest="db_command", metavar="COMMAND", required=True)
    backup = commands.add_parser(
        "backup",
        help="Copy the captured logs, the tags, what others pushed and the old database into a folder",
        description=(
            "Copy the captured logs, the tags and the database of siftd 0.17 and earlier into a folder, while siftd "
            "keeps running; on a server also everything people pushed to it, each account by itself. Run it again with "
            "the same folder to add what is new; text erased since then leaves the backup too. If an account's files "
            "are damaged, the others are still backed up, and the command says which one is not and fails. The search "
            "index and the embeddings are not copied: `siftd rebuild` makes them again. To restore, copy vault/, "
            "annotations/, accounts/ and siftd.db, as many of them as the backup has, back to siftd's data folder and "
            "run `siftd rebuild`. To restore one account, copy its folder back into accounts/ and run `siftd ingest`."
        ),
        parents=[shared],
    )
    backup.add_argument("folder", metavar="FOLDER", help="Where to keep the backup: a new folder, or an earlier backup")


def run(ns: argparse.Namespace, ctx: CallContext, *, stdout: TextIO, stderr: TextIO) -> int:
    try:
        done = back_up(
            Path(ns.folder).expanduser(),
            vault_dir=ctx.vault_dir,
            annotations_dir=ctx.annotations_dir,
            legacy_db=ctx.legacy_db,
            accounts_dir=ctx.accounts_dir,
        )
    except (OSError, ValueError, VaultError) as exc:
        stderr.write(f"error: {exc}\n")
        return 2 if isinstance(exc, ValueError) else 1
    for log in done.ahead:
        stderr.write(f"warning: {log} has lost records that the backup still holds: the backup kept them\n")
    for folder in done.not_accounts:
        stderr.write(f"warning: {folder} is not named as an account's folder is: it was not backed up\n")
    for account, why in done.accounts_left_out.items():
        stderr.write(f"error: {account} was not backed up: {why}. The backup keeps what it had of this account\n")
    if ns.out_json:
        stdout.write(render_json(asdict(done)) + "\n")
    elif not ns.quiet:
        stdout.write(_summary(done) + "\n")
    return 1 if done.accounts_left_out else 0


def _summary(done: BackupResult) -> str:
    size = f"{done.files_written:,} files, {done.bytes_written / 2**20:,.1f} MiB"
    old = ", and the old database" if done.legacy_copied else ""
    if not done.accounts and not done.accounts_left_out:
        return f"Backed up to {done.target}: wrote {size}{old}"
    total = len(done.accounts) + len(done.accounts_left_out)
    whose = f"{len(done.accounts):,} of {total:,} account{'s' if total != 1 else ''}"
    return f"Backed up to {done.target}, with {whose}: wrote {size}{old}"
