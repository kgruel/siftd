"""``siftd db import``: what only ``siftd.db`` has, the database of siftd 0.17 and earlier, goes into the vault, once.

Each conversation the index takes from ``siftd.db`` is put in the vault of whoever's it is, as its rows there
(:mod:`siftd.legacy.rows`). From then on it is a source like any other: erased, pushed, pulled and backed up as those
are. Of a conversation whose log siftd holds, what 0.17 called it goes along, so that its old id still finds it. And the
tags of both are written in the tag log, at the time they were set. So the index says the same without ``siftd.db`` as
it did with it.

It is the index that says what is to be imported, for it knows what the logs hold and what was erased: so it has to be
one of the stores as they are now. ``siftd.db`` itself is only read. The conversations go in last and one at a time, so
an import that is cut off has taken in whole ones. The others still come from ``siftd.db``, and the next one takes them.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from faceplate import Remainder
from rawcask import Vault, VaultError, normalize_device

from siftd.annotations import append_annotations, device_log_path, read_device_log
from siftd.ids import OLD_NAMES, OLD_ROWS, imported_source
from siftd.index import require_stores
from siftd.index.fingerprints import reading
from siftd.index.query import OldShare, get_index_state, shares_of_old_database
from siftd.index.rebuild import StoreDirs, store_dirs
from siftd.legacy.rows import OldConversation, OldDatabase, open_old_database
from siftd.paths import list_accounts
from siftd.surface.backup import MARKER, in_backup
from siftd.surface.ops import CallContext, update_index_of

_NO_FILE_NAME = "an id that is too long for the name of a file"


class CannotImport(ValueError):
    """Why nothing is imported, for a person."""


@dataclass(frozen=True)
class OldImport:
    """What an import did, or with ``dry_run`` would do."""

    conversations: int  # that only siftd.db had
    names: int  # of those the vault had, how many can now be found by their old id without siftd.db
    tags: int
    size: int  # bytes put in the vault, before they are packed
    left: Mapping[str, int]  # conversations that still need siftd.db, by why
    empty: int  # conversations that nobody said anything in: the index leaves them out, and so does this
    dry_run: bool
    notes: tuple[Remainder, ...] = ()  # what the index has to say, brought up to date


@dataclass
class _Plan:
    """What goes into one account's store: the ids in ``siftd.db`` of each conversation, by its reference."""

    account: str | None
    dirs: StoreDirs
    share: OldShare
    rows: dict[str, list[str]] = field(default_factory=dict)
    names: dict[str, list[str]] = field(default_factory=dict)


def import_old_database(ctx: CallContext, *, dry_run: bool = False) -> OldImport:
    """Take into the vault what only ``siftd.db`` has, and bring the index up to date. Again, it changes nothing."""
    legacy_db = _old_database(ctx)
    require_stores(
        ctx.index_path,
        vault_dir=ctx.vault_dir,
        annotations_dir=ctx.annotations_dir,
        accounts_dir=ctx.accounts_dir,
        legacy_db=legacy_db,
    )
    shares = None
    if get_index_state(ctx.index_path).standing == "current":
        shares = shares_of_old_database(
            ctx.index_path,
            legacy_db,
            vault_dir=ctx.vault_dir,
            accounts_dir=ctx.accounts_dir,
            device=normalize_device(ctx.device),
        )
    if shares is None:
        raise CannotImport(
            f"the index is not up to date with {legacy_db} and the vault, and it is what says which conversations "
            "only that file has: run `siftd ingest` first"
        )
    left: Counter[str] = Counter()  # those that the index will still take from siftd.db
    unread: Counter[str] = Counter()  # those of accounts that the index has nothing of
    size, notes = 0, ()
    with open_old_database(legacy_db) as old:
        plans = _plans(ctx, old.conversations(), shares, left=left, unread=unread)
        tags = sum(_import_tags(plan, ctx.device, dry_run=dry_run) for plan in plans)
        if not dry_run:
            size = sum(_import_rows(plan, old, normalize_device(ctx.device), left) for plan in plans)
    if not dry_run:
        notes = update_index_of(ctx)
        if (more := get_index_state(ctx.index_path).from_old_database - left.total()) > 0:
            left["something changed meanwhile, so import once more"] += more
    return OldImport(
        conversations=sum(len(plan.rows) for plan in plans),
        names=sum(len(plan.names) for plan in plans),
        tags=tags,
        size=size,
        left={why: count for why, count in (left + unread).items()},
        empty=sum(len(share.empty) for share in shares.values()),
        dry_run=dry_run,
        notes=notes,
    )


def _old_database(ctx: CallContext) -> Path:
    if ctx.legacy_db is None or not ctx.legacy_db.is_file():
        raise CannotImport(f"there is no database of siftd 0.17 at {ctx.legacy_db}, so there is nothing to import")
    if in_backup(ctx.vault_dir):
        raise CannotImport(
            f"{ctx.vault_dir} is in a backup, and nothing is imported into one; in a folder restored from a backup, "
            f"delete {MARKER} first"
        )
    return ctx.legacy_db


def _plans(
    ctx: CallContext,
    found: Iterable[OldConversation],
    shares: Mapping[str | None, OldShare],
    *,
    left: Counter[str],
    unread: Counter[str],
) -> list[_Plan]:
    """What goes where: a conversation in the store of each it is of, on a server with accounts, and otherwise in this
    machine's own."""
    over = ctx.accounts_dir if ctx.accounts_dir is not None and ctx.accounts_dir.is_dir() else None
    own = StoreDirs(ctx.vault_dir, ctx.annotations_dir)
    plans = {
        account: _Plan(account, store_dirs(account, own=own, accounts_dir=over), share)
        for account, share in shares.items()
    }
    cannot_be_read = set(list_accounts(over)[0]) - plans.keys() if over is not None else set()
    for one in found:
        for account in (one.owners if over is not None else ()) or (None,):
            if (plan := plans.get(account)) is None:
                if account in cannot_be_read:
                    unread[f"what is kept of {account} cannot be read"] += 1
                else:
                    left["no folder can have the name of their account"] += 1
            elif one.ref in plan.share.only_there:
                plan.rows.setdefault(one.ref, []).append(one.id)
            elif one.ref in plan.share.unnamed:
                plan.names.setdefault(one.ref, []).append(one.id)
    return list(plans.values())


def _import_tags(plan: _Plan, device: str, *, dry_run: bool) -> int:
    """Write down what ``siftd.db`` says of tags, but for what is written down already; what was said of the same tag
    since is later, and stands."""
    if not plan.share.tags or plan.dirs.annotations is None:
        return 0
    with reading(plan.account, plan.dirs.annotations):
        had = set(read_device_log(device_log_path(plan.dirs.annotations, device)))
        new = [event for event in plan.share.tags if event not in had]
        if new and not dry_run:
            append_annotations(plan.dirs.annotations, device, new)
    return len(new)


def _import_rows(plan: _Plan, old: OldDatabase, device: str, left: Counter[str]) -> int:
    """Put the conversations of ``plan`` in the vault, those it already has first; the bytes that were new to it."""
    if plan.dirs.vault is None or not (plan.rows or plan.names):
        return 0
    size = 0
    with reading(plan.account, plan.dirs.vault):
        vault = Vault(plan.dirs.vault, device)
        for kind, taken in ((OLD_NAMES, plan.names), (OLD_ROWS, plan.rows)):
            for ref, ids in list(taken.items()):
                rows = old.rows_of(ids, owner=plan.account, names_only=kind == OLD_NAMES)
                try:
                    size += vault.put(imported_source(ref, kind), rows).bytes
                except VaultError as exc:
                    if exc.code != "address-invalid":
                        raise
                    del taken[ref]
                    left[_NO_FILE_NAME] += 1
    return size
