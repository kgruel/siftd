"""``siftd doctor``: what a person should know of their archive and would not hear otherwise.

First of all the logs that could not be read, and the records that harnesslog did not recognize, for a harness changes
its format without a word. Then what an ingest says once and is gone with its output, and whether the index is one this
siftd can answer from.

It looks and does nothing else: it writes no file, not even a lock, and opens no connection. So it leaves out what only
making an index can tell, such as why the vectors of 0.17 were not taken over.
"""

from __future__ import annotations

import contextlib
import shlex
from collections.abc import Container, Iterable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import Any

import harnesslog
from faceplate import Remainder
from rawcask import Address, Reader, Vault, VaultError, normalize_device
from rawcask.address import disk_name

from siftd.annotations import lines_of_other_kinds
from siftd.capture.exchange import erasures_left_out
from siftd.capture.opencode import CannotLeaveOut
from siftd.capture.vault import NotCaptured, cannot_leave_out, find_erased_copies, log_of_part, taken_in_again
from siftd.config import WEB_CHATS, embeds_new, harness_settings, harnesses, load_config, not_read
from siftd.index import IndexBusyError, NotAnIndexError, StoresGoneError, refuse_early, require_stores
from siftd.index.changes import SourceEntry, split_source_key
from siftd.index.fingerprints import UnreadableAccount, cut_in, lacking_a_part, reading
from siftd.index.query import IndexState, UnreadLog, get_index_state
from siftd.index.rebuild import (
    StoreDirs,
    as_they_are,
    had_logs,
    in_doubt,
    kept_out,
    look_over,
    lost_accounts,
    lost_vault,
    may_be_left,
    noted_logs,
    store_dirs,
    told_to_erase,
)
from siftd.index.stamp import WholeReason
from siftd.keys import misread
from siftd.legacy.rows import RowsError, open_old_database
from siftd.paths import account_dirs, config_file, is_there, list_accounts, pricing_override_file
from siftd.pricing import prices_as_of
from siftd.surface.journal import last_runs
from siftd.surface.render import counted
from siftd.surface.skill import skill_file, skill_folders, skill_state

HARNESSLOG_ISSUES = "https://github.com/kgruel/harnesslog/issues"
_EXAMPLES = 5  # logs that a line of an ingest names
_OWN = "this machine"  # its own store, where a finding needs a name for it

_INDEX_NOTES = {
    "missing": "there is no index at {path} yet: `siftd ingest` makes it",
    "unreadable": "the index at {path} cannot be read: `siftd ingest` mends it, or makes it anew",
    "newer": "the index at {path} was made with {newer}, and this one leaves it as it is: `siftd upgrade` upgrades "
    "this one, and `siftd rebuild` would make the index anew in the older form",
    "other-siftd": "the index at {path} was made by another version of siftd, and this one answers nothing from it: "
    "`siftd ingest` makes it anew",
    "other-harnesslog": "the index was made with another harnesslog than the one installed now, {version}, which reads "
    "some logs differently: `siftd ingest` reads them all again",
}

# Why the next ingest or rebuild makes the whole index, by its standing, and what that comes to. Where it is not named
# here, only what changed is read, or nobody can tell beforehand what will be done.
_WHOLE = {
    "missing": ("No index yet", "making one from {logs}{old}"),
    "other-siftd": ("The index was made by another version of siftd", "making it anew"),
    "other-harnesslog": (
        "The index was made with another harnesslog than the installed {version}",
        "reading every log again",
    ),
}


_HOW_LONG = "With thousands of conversations this takes many minutes."

# Why an update in place gives up and the whole index is made (`update_index` says which).
_OTHERWISE: Mapping[WholeReason, str] = {
    "moved": "The vault or the folder of accounts is another than the index was made from: making the index anew.",
    "prices": "Prices have changed: working out the costs anew.",
    "embeddings": "Search by meaning is not set up as it was when the index was made: making the index anew.",
    "old-database": "siftd.db, the database of siftd 0.17, is not as it was: making the index anew.",
    "many-logs": "Too many logs are new or have changed to take them in one by one: making the index anew.",
}


def _announced(why: str, legacy_db: Path | None) -> str:
    """``why``, how long it takes, and, where siftd.db is read for it, that the file stays as it is."""
    note = f"{why} {_HOW_LONG}"
    return f"{note}\n{legacy_db}, the database of siftd 0.17, is only read and stays as it is." if legacy_db else note


def why_the_whole_index(reason: WholeReason, *, legacy_db: Path | None) -> str:
    """What a person is told when an ingest finds, after it began, that it makes the whole index."""
    return _announced(_OTHERWISE[reason], legacy_db)


def before_the_whole_index(
    index_path: Path, *, legacy_db: Path | None, captures: bool, over_newer: bool = False
) -> str | None:
    """What a person is told before an ingest, or a rebuild (which captures nothing), makes the whole index, and why;
    None where it does not. ``legacy_db``: the siftd.db it reads, if it reads one. ``over_newer``: whether it makes one
    in the place of an index that a newer siftd made."""
    try:
        index = get_index_state(index_path)
    except IndexBusyError:
        return None  # the work itself says so
    if index.newer is not None and over_newer:
        why, what = f"The index was made with {index.newer.made_with}", "making it anew in the older form"
    elif index.standing in _WHOLE:
        why, what = _WHOLE[index.standing]
    else:
        return None
    what = what.format(logs="them" if captures else "the captured logs", old=" and from siftd.db" if legacy_db else "")
    first = "capturing the logs, then " if captures else ""
    return _announced(f"{why.format(version=harnesslog.__version__)}: {first}{what}.", legacy_db)


def left_out(account: str, why: str) -> Remainder:
    return Remainder(kind="account-unreadable", note=f"nothing of {account} is in the index: {why}")


def unsure_copies(account: str | None, unsure: Iterable[Address], vault_dir: Path) -> Iterator[Remainder]:
    for at in dict.fromkeys(Address(at.device, at.source) for at in unsure):
        note = f"{f'{account}: ' if account else ''}{at} may still hold text that was erased in another copy"
        command = _erase_command(at, vault_dir if account else None)
        yield Remainder(kind="erasure-unsure", note=f"{note}: `{command}` erases all of this one too")


def _erase_command(at: Address | str, vault_dir: Path | None) -> str:
    """What does away with a log, in ``vault_dir`` if that is not this machine's own."""
    return shlex.join(["siftd", "erase", str(at), *(["--vault", str(vault_dir)] if vault_dir is not None else [])])


def no_account(folder: Path) -> Remainder:
    return Remainder(kind="not-an-account", note=f"{folder} is not named as an account's folder is, and is not read")


def not_recognized(records: int) -> Remainder:
    """The line of an ingest: what it is about stands in the answer of ``siftd doctor``."""
    what = f"{counted(records, 'record')} {'is of a kind' if records == 1 else 'are of kinds'}"
    note = f"{what} that harnesslog {harnesslog.__version__} does not know: `siftd doctor` says which"
    return Remainder(kind="not-recognized", note=note, count=records)


def _named(what: Sequence[str], at_most: int = _EXAMPLES) -> str:
    more = f" and {len(what) - at_most:,} more" if len(what) > at_most else ""
    return ", ".join(what[:at_most]) + more


def unread(logs: Sequence[UnreadLog]) -> Remainder:
    """The line of an ingest: what may be done about them stands in the answer of ``siftd doctor``."""
    named = tuple(f"{log.at}{f' of {log.owner}' if log.owner else ''} ({log.kind})" for log in logs)
    what = f"{counted(len(logs), 'log')} cannot be read and {'is' if len(logs) == 1 else 'are'}"
    note = f"{what} left out of the index: {_named(named)}. `siftd doctor` says what may help"
    return Remainder(kind="log-unread", note=note, count=len(logs), ids=named)


def not_captured(logs: Sequence[NotCaptured]) -> Remainder:
    named = tuple(f"{log.path} ({log.kind})" for log in logs)
    note = f"{counted(len(logs), 'log')} could not be captured: {_named(named)}"
    if any(log.kind == CannotLeaveOut.__name__ for log in logs):
        note += (
            ". Of a database that something was erased from, siftd takes in all the rest, and here it cannot: OpenCode "
            "may be newer than this siftd knows it. A newer siftd may do it"
        )
    return Remainder(kind="log-not-captured", note=note, count=len(logs), ids=named)


def no_such_keys(config_path: Path | None) -> Iterator[Remainder]:
    """The line of an ingest where the config sets what siftd does not have: what to do instead stands in the answer of
    ``siftd doctor``."""
    if keys := list(not_read(config_path)):
        what = f"{config_path or config_file()} sets {counted(len(keys), 'key')} that siftd does not have"
        note = f"{what}: {_named(keys)}. `siftd doctor` says what to do instead"
        yield Remainder(kind="config-keys", note=note, count=len(keys))


def _only_in_old_database(count: int, legacy_db: Path | None) -> Remainder:
    are, them = ("is", "it") if count == 1 else ("are", "them")
    only = f"{counted(count, 'conversation')} {are} only in {legacy_db}, the database of siftd 0.17"
    note = f"{only}: `siftd db import` takes {them} into the vault"
    return Remainder(kind="old-database", note=note)


def no_vault_there(lost: str, legacy_db: Path | None) -> Remainder:
    """What to say, once an index was made without it, of a vault that ``lost`` says is not there. ``legacy_db`` is
    siftd.db, if the index has conversations that nothing else has."""
    then = f", and only then `siftd db import`, for what only {legacy_db} has" if legacy_db else ""
    note = (
        f"{lost}. Is a disk not mounted, or a path wrong? Once that is back, `siftd ingest` takes them in again. If it "
        f"is gone for good, run `siftd db pull NAME` if a server has them, then `siftd ingest`{then}"
    )
    return Remainder(kind="stores-gone", note=note)


def after_the_first_index(count: int, legacy_db: Path, *, captured: bool) -> Remainder:
    """What to do next, at the end of the run that made the first index here with a siftd.db to read; ``count`` are the
    conversations it took from that file alone."""
    if captured and count:
        return _only_in_old_database(count, legacy_db)
    first = "" if captured else "run `siftd ingest`, which captures the logs, then "
    note = f"{first}`siftd db import`, once: it takes into the vault what only {legacy_db} has"
    return Remainder(kind="old-database", note=note)


def _older_skills() -> Iterator[Remainder]:
    """The skill that another siftd wrote, where siftd was upgraded without `siftd upgrade`."""
    for path in (skill_file(folder) for folder in skill_folders() if skill_state(folder) == "older"):
        note = f"{path} tells agents how to use another version of siftd: `siftd install skill` brings it up to date"
        yield Remainder(kind="skill-older", note=note)


def _harness_settings(config_path: Path | None) -> tuple[list[str], list[Remainder]]:
    """The harnesses that config.toml turns off, and what it says of any and does not come to what was meant."""
    kind, where = "harness-settings", config_path or config_file()
    try:
        settings = harness_settings(config_path)
    except ValueError as exc:
        return [], [Remainder(kind=kind, note=f"{exc}. Until that is mended no log is taken in")]
    said = []
    for name, setting in settings.items():
        for folder in setting.folders if setting.enabled else ():
            if not folder.exists():
                note = f"{folder} is not there: adapters.{name}.locations in {where} names it"
                said.append(Remainder(kind=kind, note=note))
    for name in sorted(WEB_CHATS & load_config(config_path).get("adapters", {}).keys()):
        note = f"adapters.{name} in {where} is read by nothing: siftd does not take in what is said on web pages yet"
        said.append(Remainder(kind=kind, note=note))
    return sorted(name for name, setting in settings.items() if not setting.enabled), said


def _makes_vectors(config_path: Path | None) -> bool:
    try:
        return embeds_new(config_path)
    except ValueError:  # which is a finding of its own
        return True


def examine(
    *,
    index_path: Path,
    vault_dir: Path,
    annotations_dir: Path,
    accounts_dir: Path | None,
    legacy_db: Path | None,
    device: str,
    config_path: Path | None = None,
) -> dict[str, Any]:
    """What ``siftd doctor`` answers. ``ok`` is that there is nothing in ``logs_left_out``, ``not_recognized`` and
    ``findings``; ``left_out`` counts what else harnesslog could not take in, which every archive has some of,
    ``turned_off`` names the harnesses that config.toml says to leave alone, ``unknown_keys`` what it sets and siftd
    does not have, most of it of siftd 0.17, and ``unpriced`` the models that have tokens and no price: none of these is
    a fault. ``last_runs`` is what the log of what siftd did says of each command, and empty where there is no log."""
    index = get_index_state(index_path)
    findings = []
    try:
        refuse_early(index_path)
    except NotAnIndexError as exc:
        findings.append(Remainder(kind="not-an-index", note=str(exc)))
    else:
        if index.standing in _INDEX_NOTES:
            newer = index.newer.made_with if index.newer else ""
            note = _INDEX_NOTES[index.standing].format(path=index_path, version=harnesslog.__version__, newer=newer)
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
        if (lost := lost_vault(had_logs(index.meta), vault_dir)) is not None:
            findings.append(no_vault_there(lost, legacy_db if index.from_old_database else None))
        elif index.from_old_database:
            findings.append(_only_in_old_database(index.from_old_database, legacy_db))
    own = StoreDirs(vault_dir, annotations_dir)
    findings += _stores(index, own, accounts_dir, index_path, legacy_db, server=device)
    if (waiting := index.without_vectors) and _makes_vectors(config_path):
        note = f"{counted(waiting, 'conversation')} cannot be found by meaning yet, only by words"
        note += ": `siftd ingest --embed` has the vectors made, or says what is in the way"
        findings.append(Remainder(kind="no-vectors", note=note))
    if (may_hold := _erased_in_index(index, vault_dir, accounts_dir)) is not None:
        findings.append(Remainder(kind="erased-in-index", note=may_hold))
    findings += _older_skills()
    turned_off, said = _harness_settings(config_path)
    findings += said
    with contextlib.suppress(VaultError, OSError, ValueError):  # that is a finding of its own
        if is_there(vault_dir / "vault.json") and (
            failed := cannot_leave_out(Vault(vault_dir, normalize_device(device)), harnesses(config_path))
        ):
            findings.append(not_captured(failed))
    config, where = load_config(config_path), config_path or config_file()
    findings += [Remainder(kind="config-value", note=f"{key} in {where}: {no}") for key, no in misread(config).items()]
    unknown = [entry for entry in index.ledger if entry["news"]]
    usual = [entry for entry in index.ledger if not entry["news"]]
    return {
        "ok": not index.unread and not unknown and not findings,
        "index": {"path": str(index_path), "standing": index.standing},
        "harnesslog": {"version": harnesslog.__version__, "upgrade": "siftd upgrade", "issues": HARNESSLOG_ISSUES},
        "logs_left_out": [_unread_log(log, vault_dir, accounts_dir) for log in index.unread],
        "not_recognized": [{key: said for key, said in entry.items() if key != "news"} for entry in unknown],
        "left_out": [{key: said for key, said in entry.items() if key != "news"} for entry in usual],
        "turned_off": turned_off,
        "unknown_keys": {
            "config": str(where),
            "keys": [{"key": key, "note": note} for key, note in not_read(config_path).items()],
        },
        "findings": [{"kind": finding.kind, "note": finding.note} for finding in findings],
        "last_runs": last_runs(index_path),
        "unpriced": {
            "models": list(index.unpriced),
            "prices_as_of": prices_as_of(),
            "own_prices": str(pricing_override_file()),
        },
    }


#: What became of the reading of a log, for a person. Any other name is one that harnesslog or siftd gave up with.
_UNREAD = {
    "out-of-time": "to read it took too long, so it was stopped; it is tried once a day",
    "died": "the process that read it crashed or was killed; it is tried once a day",
    "not-tried": "it waits for tomorrow, as the other logs of the same account took too long together today",
    "repeats": "it says again what other logs do, or one thing over and over, and together they come to far more than "
    "is kept of them; it is read once there are fewer",
    "no-room": "there is not the room on the disk to lay it out; it is tried once a day",
    "MemoryError": "it takes more memory to read than half of what this machine has",
    "LogTooLarge": "it holds more than siftd reads of one log",
    "unknown-harness": "this siftd does not know its harness, and a newer one may",
    "shape-mismatch": "it is not kept as the logs of its harness are, and a newer siftd may know why",
    "chunk-missing": "a part of it is not in the vault; a backup may have it, or the next push or pull brings it from "
    "where it is",
    "chunk-altered": "a part of it is damaged in the vault; a backup may have it whole, or the next push or pull "
    "brings it from where it is",
    "format-unknown": "what the vault has noted of it is damaged, or was written by a newer siftd: "
    "{}, or a file in the folder of the same name. Until that is mended or taken away, the text of what is erased "
    "stays on the disk, though siftd shows it nowhere",
}


def _unread_log(log: UnreadLog, vault_dir: Path, accounts_dir: Path | None) -> dict[str, Any]:
    """An entry of ``logs_left_out``, with the command that does away with the log. Where the vault cannot tell what
    the log is, it cannot erase it either; then the entry names the file that is damaged."""
    if log.kind.startswith("E") and log.kind.isupper():  # as `errno` has it
        why = "a file of it cannot be opened in the vault"
    else:
        why = _UNREAD.get(log.kind, "harnesslog and siftd can make no sense of it")
    entry = {"address": str(log.at), "harness": log.harness, "kind": log.kind}
    of_account = None
    if log.owner is not None and accounts_dir is not None:
        entry["owner"], vault_dir = log.owner, (of_account := account_dirs(accounts_dir, log.owner)[0])
    manifest = vault_dir / "devices" / log.at.device / "sources" / f"{disk_name(log.at.source)}.jsonl"
    entry["why"] = why.format(manifest)
    return entry if why != entry["why"] else {**entry, "erase": _erase_command(log.at, of_account)}


def _stores(
    index: IndexState,
    own: StoreDirs,
    accounts_dir: Path | None,
    index_path: Path,
    legacy_db: Path | None,
    *,
    server: str,
) -> Iterator[Remainder]:
    """What is to be said of this machine's own store, of each account's by itself, and of folders that are none's."""
    accounts, unknown = list_accounts(accounts_dir) if accounts_dir is not None else ([], [])
    lost, kept = lost_accounts(had_logs(index.meta), accounts_dir), kept_out(index.meta)
    in_old: Mapping[str, set[str]] = {}
    with contextlib.suppress(RowsError):  # Who reads the file says what is wrong with it.
        if legacy_db is not None and legacy_db.is_file():
            with open_old_database(legacy_db) as old:
                in_old = old.refs_by_owner(over_accounts=accounts_dir is not None and is_there(accounts_dir))
    for account, why in lost.items():
        yield _unreadable(account, why, still_there=account in (index.accounts or ()))
    for account in (None, *(account for account in accounts if account not in lost)):
        dirs = store_dirs(account, own=own, accounts_dir=accounts_dir)
        try:
            now = look_over(account or _OWN, dirs, server=server).fingerprints
            found = [*_missing_parts(account, dirs.vault, index), *_erased_copies(account, dirs.vault)]
            found += _taken_in_again(account, dirs.vault)
            newer = lines_of_other_kinds(dirs.annotations) if dirs.annotations is not None else {}
        except UnreadableAccount as exc:
            yield _unreadable(account, exc.why, still_there=account in (index.accounts or ()))
            continue
        yield from found
        known, noted = kept.get(account or "", set()), noted_logs(index.meta, account or "")
        if known and (again := in_doubt(known, noted, now).logs):
            yield _left_out_again(account, [str(Address(*split_source_key(key))) for key in again], dirs, index_path)
        yield from _unsure(account, in_old.get(account or "", set()), known, as_they_are(noted, now), legacy_db)
        if newer:
            yield _of_a_newer_siftd(account, newer)
        if account is not None and index.accounts is not None and account not in index.accounts:
            note = f"nothing of {account} is in the index: `siftd ingest` takes it in, or says where a log is damaged"
            yield Remainder(kind="account-not-indexed", note=note)
    yield from map(no_account, unknown)


def _left_out_again(account: str | None, logs: Sequence[str], dirs: StoreDirs, index_path: Path) -> Remainder:
    note = (
        f"{f'{account}: ' if account else ''}left out of the index: {counted(len(logs), 'log')}, "
        f"{erased_before(logs, dirs.vault if account else None)}. To have in the index what they say all the same, "
        f"delete {index_path} and run `siftd rebuild`"
    )
    return Remainder(kind="erased-before", note=note, count=len(logs), ids=tuple(logs))


def _unsure(
    account: str | None,
    in_old: AbstractSet[str],
    known: Container[str],
    logs: Mapping[str, SourceEntry],
    legacy_db: Path | None,
) -> Iterator[Remainder]:
    """What only ``siftd.db`` has and nobody can say of whether something was erased from it."""
    erased, shown = cut_in(logs), {ref for entry in logs.values() if not entry.erased for ref in entry.refs}
    unsure = {ref for ref in in_old - erased.sure - shown if ref in erased or ref in known}
    if unsure:
        are, them = ("is", "it") if len(unsure) == 1 else ("are", "them")
        where = f" from {_named(sorted(erased.files))}" if erased.files else ""
        whose = f"{account}: " if account else ""
        note = (
            f"{whose}{counted(len(unsure), 'conversation')} that only {legacy_db} has {are} left out of the index: "
            f"something was erased{where} that may have been of {them}, and the vault does not say of which "
            f"conversation it was. If of another, `siftd db import --unsure` takes {them} in"
        )
        yield Remainder(kind="unsure", note=note, count=len(unsure))


def _taken_in_again(account: str | None, vault_dir: Path | None) -> Iterator[Remainder]:
    """What nobody could leave out of a file of OpenCode's, though it was erased."""
    with reading(account or _OWN, vault_dir):
        again = (
            taken_in_again(Reader(vault_dir)) if vault_dir is not None and is_there(vault_dir / "vault.json") else []
        )
    for at in again:
        note = (
            f"{f'{account}: ' if account else ''}something was erased from a file of OpenCode's and the vault does not "
            "say of which conversation it was, so all that OpenCode still has was taken in again. "
            f"`{_erase_command(at, vault_dir if account else None)}` erases that, and siftd takes in nothing more of it"
        )
        yield Remainder(kind="taken-in-again", note=note)


def erased_before(logs: Sequence[str], vault_dir: Path | None = None, *, at_most: int = _EXAMPLES) -> str:
    """Why ``logs``, by their addresses, are kept back, which a vault has again since something was erased from them,
    and what a person can do, with ``at_most`` so many commands. ``vault_dir`` is that of an account."""
    it = "it" if len(logs) == 1 else "them"
    return (
        f"as something was erased from {it} and the vault does not say so: some of the vault was lost, or an older "
        f"backup of it was put back. Put back the one that says so, or erase {it} again: "
        f"{_named([f'`{_erase_command(log, vault_dir)}`' for log in logs], at_most)}"
    )


def _erased_in_index(index: IndexState, vault_dir: Path, accounts_dir: Path | None) -> str | None:
    """That the index may hold what was erased, but for the accounts that it has nothing of: they are named already."""
    if index.erased_up_to is None:
        return None
    holds = "the index or its vectors may still hold text that was erased"
    try:
        accounts = {*list_accounts(accounts_dir)[0]} if accounts_dir is not None else set()
        told = told_to_erase(vault_dir, accounts_dir, accounts - (index.accounts or accounts))
    except OSError as exc:
        return f"{holds}, and nobody can say, as what was erased cannot be read: {exc.filename}: {exc.strerror}"
    return f"{holds}: `siftd ingest` does away with it" if may_be_left(index.erased_up_to, told) else None


def _unreadable(account: str | None, why: str, *, still_there: bool) -> Remainder:
    if account is None:
        note = f"what this machine keeps cannot be read whole, and `siftd ingest` stops at it: {why}"
        return Remainder(kind="store-unreadable", note=note)
    if still_there:
        note = f"the next `siftd ingest` takes everything of {account} out of the index, until this is mended: {why}"
        return Remainder(kind="account-unreadable", note=note)
    return left_out(account, why)


def _missing_parts(account: str | None, vault_dir: Path | None, index: IndexState) -> Iterator[Remainder]:
    """What the next index will be without, and what the answer does not name as left out of this one already."""
    said = {(log.owner, log.at) for log in index.unread}
    with reading(account or _OWN, vault_dir):
        logs = [str(at) for at in lacking_a_part(vault_dir) if (account, at) not in said]
    if logs and vault_dir is not None:
        whose, what = f"{account}: " if account else "", f"a part of {counted(len(logs), 'log')}"
        still = " Until the index is made anew, it has what is lost." if index.standing == "current" else ""
        note = (
            f"{whose}{what} is not in the vault any more: {_named(logs)}.{still} The next push or pull brings it from "
            f"where it is, or copy what is missing in {vault_dir / 'chunks'} from a backup, where the files have the "
            "same names"
        )
        yield Remainder(kind="chunk-missing", note=note, count=len(logs))


def _of_a_newer_siftd(account: str | None, kinds: Mapping[str, int]) -> Remainder:
    lines = sum(kinds.values())
    what, they = ("1 line was", "it says") if lines == 1 else (f"{lines:,} lines were", "they say")
    note = (
        f"{f'{account}: ' if account else ''}{what} written among the tags by a newer siftd, of a kind that this one "
        f"does not know ({', '.join(sorted(kinds))}): kept and passed on, but {they} nothing here"
    )
    return Remainder(kind="newer-siftd", note=note, count=lines)


def _erased_copies(account: str | None, vault_dir: Path | None) -> Iterator[Remainder]:
    if vault_dir is None:
        return
    with reading(account or _OWN, vault_dir):
        if not is_there(vault_dir / "vault.json"):
            return
        found, unsure = find_erased_copies(Reader(vault_dir))
        refused = [one.why for one in erasures_left_out(vault_dir)]
    for at in dict.fromkeys(log_of_part(span.at) for span in found):
        note = f"{f'{account}: ' if account else ''}{at} still holds text that was erased in another copy"
        yield Remainder(kind="erasure-waits", note=f"{note}: `siftd ingest` erases it there too")
    yield from unsure_copies(account, unsure, vault_dir)
    for why in refused:
        yield Remainder(kind="erasure-refused", note=f"{f'{account}: ' if account else ''}{why}: left out")
