"""``siftd db``: copy what siftd keeps to somewhere else."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from pathlib import Path
from typing import TextIO

from siftd.surface.backup import back_up
from siftd.surface.ops import CallContext
from siftd.surface.render import render_json


def add_parser(subparsers: argparse._SubParsersAction, shared: argparse.ArgumentParser) -> None:
    parser = subparsers.add_parser("db", help="Back up what siftd keeps", parents=[shared])
    commands = parser.add_subparsers(dest="db_command", metavar="COMMAND", required=True)
    backup = commands.add_parser(
        "backup",
        help="Copy the captured logs, the tags and the old database into a folder",
        description=(
            "Copy the captured logs, the tags and the database of siftd 0.17 and earlier into a folder, while siftd "
            "keeps running. Run it again with the same folder to add what is new; text erased since then leaves the "
            "backup too. The search index and the embeddings are not copied: `siftd rebuild` makes them again. To "
            "restore, copy vault/, annotations/ and siftd.db back to siftd's data folder and run `siftd rebuild`."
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
        )
    except (OSError, ValueError) as exc:
        stderr.write(f"error: {exc}\n")
        return 2 if isinstance(exc, ValueError) else 1
    for log in done.ahead:
        stderr.write(f"warning: {log} has lost records that the backup still holds: the backup kept them\n")
    if ns.out_json:
        stdout.write(render_json(asdict(done)) + "\n")
    elif not ns.quiet:
        old = ", and the old database" if done.legacy_copied else ""
        size = f"{done.files_written:,} files, {done.bytes_written / 2**20:,.1f} MiB"
        stdout.write(f"Backed up to {done.target}: wrote {size}{old}\n")
    return 0
