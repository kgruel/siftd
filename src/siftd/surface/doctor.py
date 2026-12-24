"""``siftd doctor``: what a person should know of their archive and would not hear otherwise.

First of all the records that harnesslog did not recognize, for a harness changes its format without a word. Then what
an ingest says once and is gone with its output, and whether the index is one this siftd can answer from.

It looks and does nothing else: it writes no file, not even a lock, and opens no connection. So it leaves out what only
making an index can tell, such as why the vectors of 0.17 were not taken over.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import harnesslog
from faceplate import Remainder
from rawcask import Address, Reader

from siftd.capture.vault import NotCaptured, find_erased_copies
from siftd.index import StoresGoneError, require_stores
from siftd.index.fingerprints import UnreadableAccount, reading
from siftd.index.query import IndexState, get_index_state
from siftd.index.rebuild import StoreDirs, look_over, store_dirs
from siftd.paths import list_accounts

HARNESSLOG_ISSUES = "https://github.com/kgruel/harnesslog/issues"
_EXAMPLES = 5  # logs that a line of an ingest names
_OWN = "this machine"  # its own store, where a finding needs a name for it

_INDEX_NOTES = {
    "missing": "there is no index at {path} yet: `siftd ingest` makes it",
    "unreadable": "the index at {path} cannot be read: `siftd ingest` mends it, or makes it anew",
    "other-siftd": "the index at {path} was made by another version of siftd, and this one answers nothing from it: "
    "`siftd ingest` makes it anew",
    "other-harnesslog": "the index was made with another harnesslog than the one installed now, {version}, which reads "
    "some logs differently: `siftd ingest` reads them all again",
}


def left_out(account: str, why: str) -> Remainder:
    return Remainder(kind="account-unreadable", note=f"nothing of {account} is in the index: {why}")


def unsure_copy(account: str | None, at: Address) -> Remainder:
    note = f"{f'{account}: ' if account else ''}{at} may still hold text that was erased in another copy"
    return Remainder(kind="erasure-unsure", note=note)


def no_account(folder: Path) -> Remainder:
    return Remainder(kind="not-an-account", note=f"{folder} is not named as an account's folder is, and is not read")


def not_recognized(records: int) -> Remainder:
    """The line of an ingest: what it is about stands in the answer of ``siftd doctor``."""
    what = "1 record is of a kind" if records == 1 else f"{records:,} records are of kinds"
    note = f"{what} that harnesslog {harnesslog.__version__} does not know: `siftd doctor` says which"
    return Remainder(kind="not-recognized", note=note, count=records)


def _named(what: Sequence[str]) -> str:
    more = f" and {len(what) - _EXAMPLES:,} more" if len(what) > _EXAMPLES else ""
    return ", ".join(what[:_EXAMPLES]) + more


def not_captured(logs: Sequence[NotCaptured]) -> Remainder:
    which = _named([f"{log.path} ({log.kind})" for log in logs])
    what = "1 log" if len(logs) == 1 else f"{len(logs):,} logs"
    return Remainder(kind="log-not-captured", note=f"{what} could not be captured: {which}", count=len(logs))


def _only_in_old_database(count: int, legacy_db: Path | None) -> Remainder:
    what, them = ("1 conversation is", "it") if count == 1 else (f"{count:,} conversations are", "them")
    note = f"{what} only in {legacy_db}, the database of siftd 0.17: `siftd db import` takes {them} into the vault"
    return Remainder(kind="old-database", note=note)


def how_to_upgrade() -> str:
    """The command that brings a newer harnesslog in where this siftd is installed."""
    where = Path(sys.prefix).as_posix()
    if "/uv/tools/" in where:
        return "uv tool upgrade siftd"
    return f"{'pipx runpip siftd' if '/pipx/venvs/' in where else 'pip'} install --upgrade harnesslog"


def examine(
    *,
    index_path: Path,
    vault_dir: Path,
    annotations_dir: Path,
    accounts_dir: Path | None,
    legacy_db: Path | None,
    device: str,
) -> dict[str, Any]:
    """What ``siftd doctor`` answers. ``ok`` is that there is nothing in ``not_recognized`` and ``findings``;
    ``left_out`` counts what else harnesslog could not take in, which every archive has some of."""
    index = get_index_state(index_path)
    findings = []
    if index.standing in _INDEX_NOTES:
        note = _INDEX_NOTES[index.standing].format(path=index_path, version=harnesslog.__version__)
        findings.append(Remainder(kind=f"index-{index.standing}", note=note))
    try:
        require_stores(
            index_path,
            vault_dir=vault_dir,
            annotations_dir=annotations_dir,
            accounts_dir=accounts_dir,
            legacy_db=legacy_db,
        )
    except StoresGoneError as exc:
        findings.append(Remainder(kind="stores-gone", note=str(exc)))
    else:
        if index.from_old_database:
            findings.append(_only_in_old_database(index.from_old_database, legacy_db))
    findings += _stores(index, StoreDirs(vault_dir, annotations_dir), accounts_dir, server=device)
    unknown = [entry for entry in index.ledger if entry["news"]]
    usual = [entry for entry in index.ledger if not entry["news"]]
    return {
        "ok": not unknown and not findings,
        "index": {"path": str(index_path), "standing": index.standing},
        "harnesslog": {"version": harnesslog.__version__, "upgrade": how_to_upgrade(), "issues": HARNESSLOG_ISSUES},
        "not_recognized": [{key: said for key, said in entry.items() if key != "news"} for entry in unknown],
        "left_out": [{key: said for key, said in entry.items() if key != "news"} for entry in usual],
        "findings": [{"kind": finding.kind, "note": finding.note} for finding in findings],
    }


def _stores(index: IndexState, own: StoreDirs, accounts_dir: Path | None, *, server: str) -> Iterator[Remainder]:
    """What is to be said of this machine's own store, of each account's by itself, and of folders that are none's."""
    accounts, unknown = list_accounts(accounts_dir) if accounts_dir is not None else ([], [])
    for account in (None, *accounts):
        dirs = store_dirs(account, own=own, accounts_dir=accounts_dir)
        try:
            look_over(account or _OWN, dirs, server=server)
            copies = list(_erased_copies(account, dirs.vault))
        except UnreadableAccount as exc:
            yield _unreadable(account, exc.why, still_there=account in (index.accounts or ()))
            continue
        yield from copies
        if account is not None and index.accounts is not None and account not in index.accounts:
            note = f"nothing of {account} is in the index: `siftd ingest` takes it in, or says where a log is damaged"
            yield Remainder(kind="account-not-indexed", note=note)
    yield from map(no_account, unknown)


def _unreadable(account: str | None, why: str, *, still_there: bool) -> Remainder:
    if account is None:
        note = f"what this machine keeps cannot be read whole, and `siftd ingest` stops at it: {why}"
        return Remainder(kind="store-unreadable", note=note)
    if still_there:
        note = f"the next `siftd ingest` takes everything of {account} out of the index, until this is mended: {why}"
        return Remainder(kind="account-unreadable", note=note)
    return left_out(account, why)


def _erased_copies(account: str | None, vault_dir: Path | None) -> Iterator[Remainder]:
    if vault_dir is None or not (vault_dir / "vault.json").is_file():
        return
    with reading(account or _OWN, vault_dir):
        found, unsure = find_erased_copies(Reader(vault_dir))
    for at in dict.fromkeys(Address(s.at.device, s.at.source, s.at.generation) for s in found):
        note = f"{f'{account}: ' if account else ''}{at} still holds text that was erased in another copy"
        yield Remainder(kind="erasure-waits", note=f"{note}: `siftd ingest` erases it there too")
    for at in unsure:
        yield unsure_copy(account, at)
