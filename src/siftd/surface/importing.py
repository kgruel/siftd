"""``siftd db import``: what only ``siftd.db`` has, the database of siftd 0.17 and earlier, goes into the vault, once.

Each conversation the index takes from ``siftd.db`` is put in the vault of whoever's it is, as its rows there
(:mod:`siftd.legacy.rows`). From then on it is a source like any other: erased, pushed, pulled and backed up as those
are. Of a conversation whose log siftd holds, what 0.17 called it goes along, so that its old id still finds it. And the
tags of both are written in the tag log, at the time they were set. So the index says the same without ``siftd.db`` as
it did with it.

A log may say less than ``siftd.db`` does: a harness cuts some, or writes them anew. So the two are compared, message by
message, by what each says (:func:`siftd.index._rules.said_only_in`) and what it used, and where something is in
``siftd.db`` alone, all its rows go in beside the log. The index still goes by the log, but nothing is lost with the
file, except what :mod:`siftd.legacy.rows` says it leaves there, and what was erased: where something was erased from a
conversation, nobody can tell whether that is what the log lacks, and it is not to come back.

siftd 0.17 may go on after an import, and call a conversation by another id, give it a tag of its own, or learn the git
remote of its folder. The next import takes that in too, together with what the first one did.

It is the index that says what is to be imported, for it knows what the logs hold and what was erased: so it has to be
one of the stores as they are now. ``siftd.db`` itself is only read. The conversations go in last and one at a time, so
an import that is cut off has taken in whole ones. The others still come from ``siftd.db``, and the next one takes them.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from faceplate import Remainder
from rawcask import Address, Reader, Vault, VaultError, normalize_device

from siftd.annotations import append_annotations, device_log_path, read_device_log
from siftd.ids import OLD_KINDS, OLD_MORE, OLD_NAMES, OLD_ROWS, imported_source
from siftd.index import require_stores
from siftd.index.fingerprints import lacking_a_part, reading
from siftd.index.query import (
    OldShare,
    get_index_state,
    only_in_old_database,
    require_none_newer,
    shares_of_old_database,
)
from siftd.index.rebuild import StoreDirs, had_logs, lost_vault, meta_by, store_dirs
from siftd.legacy.reader import LegacySession, read_legacy_db
from siftd.legacy.rows import OldConversation, OldDatabase, join_names, open_old_database, read_rows
from siftd.paths import is_there, list_accounts
from siftd.progress import Step, each
from siftd.surface.backup import MARKER, in_backup, packed
from siftd.surface.doctor import no_vault_there
from siftd.surface.ops import CallContext, begin_accounts, update_index_of

_NO_FILE_NAME = "an id that is too long for the name of a file"
_SAYS_MORE = "it says more there than in what was imported before"
_DAMAGED = (
    "what the vault has of its log is damaged, or a part of it is gone: `siftd db backup` says which log that is, and "
    "the next push or pull brings the part from where it is whole"
)
_UNSURE = (
    "something was erased that may have been of it, and the vault does not say of which conversation it was. If of "
    "another, `siftd db import --unsure` takes this in too"
)
_UNREAD = "what was imported of it before cannot be read any more, and `siftd doctor` says why"


class CannotImport(ValueError):
    """Why nothing is imported, for a person."""


@dataclass(frozen=True)
class OldImport:
    """What an import did, or with ``dry_run`` would do."""

    conversations: int  # that only siftd.db had
    fuller: int  # that siftd has a log of, which says less
    names: int  # of the others the vault had, how many can now be found by their old id without siftd.db
    tags: int
    size: int  # bytes put in the vault, before they are packed
    left: Mapping[str, int]  # conversations that still need siftd.db, by why
    erased: int  # conversations that something was erased from, and siftd.db still says it
    empty: int  # conversations that nobody said anything in: the index leaves them out, and so does this
    dry_run: bool
    notes: tuple[Remainder, ...] = ()  # what the index has to say, brought up to date


@dataclass
class _Plan:
    """What goes into one account's store: the ids in ``siftd.db`` of each conversation, by its reference."""

    account: str | None
    dirs: StoreDirs
    share: OldShare
    with_unsure: bool = False  # whether those go in too that something may have been erased from
    rows: dict[str, list[str]] = field(default_factory=dict)
    fuller: dict[str, list[str]] = field(default_factory=dict)
    names: dict[str, list[str]] = field(default_factory=dict)
    erased: set[str] = field(default_factory=set)


def import_old_database(ctx: CallContext, *, unsure: bool = False, dry_run: bool = False) -> OldImport:
    """Take into the vault what only ``siftd.db`` has, and bring the index up to date. Again, it changes nothing. What
    something may have been erased from stays there, unless ``unsure``: then a person says that it was not."""
    legacy_db = _old_database(ctx)
    require_stores(
        ctx.index_path,
        vault_dir=ctx.vault_dir,
        annotations_dir=ctx.annotations_dir,
        accounts_dir=ctx.accounts_dir,
        legacy_db=legacy_db,
    )
    lost = lost_vault(had_logs(meta_by(ctx.index_path)), ctx.vault_dir)
    if lost is not None and not is_there(ctx.vault_dir / "vault.json"):
        why = no_vault_there(lost, legacy_db).note
        raise CannotImport(f"nothing was imported, as that would begin a new vault: {why}")
    begin_accounts(ctx)
    require_none_newer(ctx.index_path)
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
            "only that file has, also where an import was cut off: run `siftd ingest` first"
        )
    left: Counter[str] = Counter()  # those that the index will still take from siftd.db
    unseen: Counter[str] = Counter()  # those it takes from elsewhere, or cannot take
    size, notes = 0, ()
    with open_old_database(legacy_db) as old:
        plans = _plans(ctx, old.conversations(), shares, left=left, unseen=unseen, with_unsure=unsure)
        for plan in plans:
            _compare(plan, ctx, legacy_db, old, unseen)
        tags = sum(_import_tags(plan, ctx.device, dry_run=dry_run) for plan in plans)
        if not dry_run:
            if ctx.tell is not None and any(plan.rows or plan.fuller or plan.names for plan in plans):
                ctx.tell("Putting what only siftd.db has in the vault, then bringing the index up to date with it.")
            device = normalize_device(ctx.device)
            size = sum(_import_rows(plan, old, device, left, unseen, ctx.step) for plan in plans)
    if not dry_run:
        notes = update_index_of(ctx)
        if (more := get_index_state(ctx.index_path).from_old_database - left.total()) > 0:
            left["something changed meanwhile, so import once more"] += more
    return OldImport(
        conversations=sum(len(plan.rows) for plan in plans),
        fuller=sum(len(plan.fuller) for plan in plans),
        names=sum(len(plan.names) for plan in plans),
        tags=tags,
        size=size,
        left={why: count for why, count in (left + unseen).items()},
        erased=sum(len(plan.erased) for plan in plans),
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
    unseen: Counter[str],
    with_unsure: bool,
) -> list[_Plan]:
    """What goes where: a conversation in the store of each it is of, on a server with accounts, and otherwise in this
    machine's own. Of those that the vault has too, for now only what they were called."""
    over = ctx.accounts_dir if ctx.accounts_dir is not None and is_there(ctx.accounts_dir) else None
    own = StoreDirs(ctx.vault_dir, ctx.annotations_dir)
    plans = {
        account: _Plan(account, store_dirs(account, own=own, accounts_dir=over), share, with_unsure)
        for account, share in shares.items()
    }
    damaged = {plan.account: set(_damaged(plan, ctx.step)) for plan in plans.values()}
    cannot_be_read = set(list_accounts(over)[0]) - plans.keys() if over is not None else set()
    for one in found:
        for account in (one.owners if over is not None else ()) or (None,):
            if (plan := plans.get(account)) is None:
                if account in cannot_be_read:
                    unseen[f"what is kept of {account} cannot be read"] += 1
                else:
                    left["no folder can have the name of their account"] += 1
            elif one.ref in plan.share.unread & (plan.share.only_there | plan.share.in_vault):
                (left if one.ref in plan.share.only_there else unseen)[_UNREAD] += 1
            elif one.ref in plan.share.only_there:
                plan.rows.setdefault(one.ref, []).append(one.id)
            elif one.ref in damaged[account]:
                unseen[_DAMAGED] += 1
            elif one.ref in plan.share.in_vault:
                plan.names.setdefault(one.ref, []).append(one.id)
            elif one.ref in plan.share.erased:
                plan.erased.add(one.ref)
            elif one.ref in plan.share.unsure and with_unsure:
                plan.rows.setdefault(one.ref, []).append(one.id)
            elif one.ref in plan.share.unsure:
                unseen[_UNSURE] += 1
    return list(plans.values())


def _damaged(plan: _Plan, step: Step) -> Iterator[str]:
    """The conversations of ``plan`` of which a log is not whole in the vault. The index does not know, for it read them
    when they were; and without ``siftd.db`` nothing else might say what they said. So every one is read once more."""
    read: dict[str, bool] = {}

    def is_whole(vault: Reader, sha256: str) -> bool | None:
        if sha256 not in read:
            read[sha256] = packed(vault.root / "chunks" / sha256[:2] / f"{sha256}.zst") is not None
            step("reading what the vault has", len(read), 0)
        return read[sha256] or None

    with reading(plan.account, plan.dirs.vault or Path()):
        for at in lacking_a_part(plan.dirs.vault, is_whole):
            yield from plan.share.logs.get((at.device, at.source), ())


def _compare(plan: _Plan, ctx: CallContext, legacy_db: Path, old: OldDatabase, unseen: Counter[str]) -> None:
    """Settle what goes in of each conversation of ``plan`` that the vault has too: all that ``siftd.db`` has of it,
    where it says something that siftd keeps nowhere else, and only what it was called where it does not, unless that
    was imported before."""
    if not plan.names or plan.dirs.vault is None:
        return
    vault, imported = Vault(plan.dirs.vault, normalize_device(ctx.device)), plan.share.imported
    old_ids = {old_id for ids in plan.names.values() for old_id in ids}
    copies = each(
        read_legacy_db(legacy_db, only=old_ids), ctx.step, "comparing siftd.db with the logs", of=len(old_ids)
    )
    still_more: set[str] = set()

    def before(ref: str) -> list[Address]:
        """Where all its rows are, if they were imported before."""
        sources = (imported_source(ref, kind) for kind in (OLD_ROWS, OLD_MORE))
        return [Address(vault.device, source) for source in sources if source in imported]

    def had_before(ref: str) -> list[LegacySession]:
        if ref in plan.share.erased:
            return []
        with reading(plan.account, vault.root):
            return [row for at in before(ref) for row in read_rows(vault.read(at))]

    for ref in only_in_old_database(ctx.index_path, copies, account=plan.account, besides=had_before):
        if ref in plan.share.erased:
            plan.erased.add(ref)
        elif before(ref):
            still_more.add(ref)
        elif ref in plan.share.unsure and not plan.with_unsure:
            unseen[_UNSURE] += 1
        else:
            plan.fuller[ref] = plan.names[ref]
    if still_more:
        unseen[_SAYS_MORE] += len(still_more)
    with reading(plan.account, plan.dirs.vault):
        plan.names = {ref: ids for ref, ids in plan.names.items() if _has_other_names(plan, ref, vault, old)}


def _has_other_names(plan: _Plan, ref: str, vault: Vault, old: OldDatabase) -> bool:
    """Whether the names of a conversation are to go in: where nothing imported of it says what ``siftd.db`` calls it.
    Names that are in have the last word, so they are kept up beside all its rows too. What was erased of anything
    imported does not go in again."""
    sources = {kind: source for kind in OLD_KINDS if (source := imported_source(ref, kind)) in plan.share.imported}
    imported = {kind: vault.generation(Address(vault.device, source)) for kind, source in sources.items()}
    if any(one.erased for one in imported.values()) or (ref in plan.fuller and OLD_NAMES not in imported):
        return False
    if not imported:
        return True
    held = vault.read(imported[OLD_NAMES if OLD_NAMES in imported else next(iter(imported))].address)
    now = old.rows_of(plan.names[ref], owner=plan.account, names_only=True)
    return now != held and not _called(now) <= _called(held)


def _called(rows: bytes) -> set[tuple[str, ...]]:
    """What a conversation was called: its ids in ``siftd.db``, the tags that siftd 0.17 gave it by itself, the git
    remote of its folder, which is what its project goes by, and the branch."""
    names: set[tuple[str, ...]] = set()
    for said in read_rows(rows):
        names |= {("id", said.legacy_id), *(("tag", tag) for tag in said.derived_tags)}
        where = {"remote": said.git_remote, "branch": said.conversation.branch}
        names |= {(said.legacy_id, what, name) for what, name in where.items() if name}
    return names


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


def _import_rows(
    plan: _Plan, old: OldDatabase, device: str, left: Counter[str], unseen: Counter[str], step: Step
) -> int:
    """Put the conversations of ``plan`` in the vault, those it already has first; the bytes that were new to it."""
    if plan.dirs.vault is None or not (plan.rows or plan.fuller or plan.names):
        return 0
    size = 0
    with reading(plan.account, plan.dirs.vault):
        vault = Vault(plan.dirs.vault, device)
        for kind, taken, kept_back in (
            (OLD_NAMES, plan.names, unseen),
            (OLD_MORE, plan.fuller, unseen),
            (OLD_ROWS, plan.rows, left),
        ):
            for ref, ids in each(list(taken.items()), step, "importing from siftd.db", of=len(taken)):
                source, names_only = imported_source(ref, kind), kind == OLD_NAMES
                rows = old.rows_of(ids, owner=plan.account, names_only=names_only)
                if names_only and source in plan.share.imported:
                    rows = join_names(vault.read(Address(vault.device, source)), rows)
                try:
                    size += vault.put(source, rows).bytes
                except VaultError as exc:
                    if exc.code != "address-invalid":
                        raise
                    del taken[ref]
                    kept_back[_NO_FILE_NAME] += 1
    return size
