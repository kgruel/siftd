"""Backing up what cannot be made again: the vault, the annotations, the old release's database while it is there, and
on a server what each person pushed to it.

The index and the vectors are left out, because ``siftd rebuild`` makes both from these. A backup is a folder that
holds the same four things under fixed names (``vault/``, ``annotations/``, ``siftd.db`` and ``accounts/``), so siftd
reads it in place (``--vault``, ``--annotations``, ``--legacy-db``, ``--accounts``) and restoring it is copying them
back into siftd's data folder and running ``siftd rebuild``; one person's folder under ``accounts/`` can be copied back
by itself. A second backup into the folder adds what is new, and mends what it finds damaged there.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import sys
import tempfile
from collections.abc import Callable, Collection, Container, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from rawcask import Address, Reader, Vault, VaultError

from siftd.annotations import format_utc_instant, read_annotations, whole_lines
from siftd.capture.exchange import source_of
from siftd.capture.vault import (
    RAN_OUT,
    chunks_read,
    classify_vault_source,
    conversation_named,
    has_logs,
    parts_read,
    primary_of,
    received_logs,
    sync_lock,
)
from siftd.ids import account_folder
from siftd.index import require_stores
from siftd.index.fingerprints import UnreadableAccount, reading, scan_vault_fingerprints, with_text
from siftd.index.rebuild import had_logs, kept_out, lost_accounts, meta_by, refs_by_log
from siftd.legacy.rows import open_old_database
from siftd.legacy.snapshot import LegacyCopyError, copy_legacy
from siftd.paths import account_dirs, has_anything, is_there, list_accounts

if sys.version_info >= (3, 14):
    from compression import zstd
else:
    from backports import zstd

#: Says that a folder is a backup, and when it was last whole. It is also the lock of the backup, so it is written in
#: place and never replaced: a lock on a file that was replaced would keep nobody out.
MARKER = "siftd-backup.json"
#: What siftd erases in a backup, by sweeping it or by reading it in place, it logs as a device of its own: in the log
#: of a device of the source, it would be a history that the source does not have.
BACKUP_DEVICE = "siftd-backup"
_OWN = ""  # stands for this machine's own store among the accounts': no account is called that
_INCOMING = ".incoming"  # the folder in a backup where files are written, before they are put in their places
_BATCH = 1 << 28  # bytes that are written before they are put in place: what a backup that is cut off does again


@dataclass(frozen=True)
class NotWhole:
    """A log in the backup of which some text is missing, or is in a damaged file, and was not to be had elsewhere."""

    account: str | None  # whose it is; None for this machine's own
    address: str


@dataclass(frozen=True)
class BackupResult:
    target: Path
    files_written: int
    bytes_written: int
    swept: int  # chunks the backup held that nothing needs any more: their text was erased, or replaced
    mended: int  # chunks that were damaged in the backup, and were copied to it again
    verified: int | None  # chunks in the backup that were read and are whole; None unless every one was to be read
    not_whole: tuple[NotWhole, ...]
    legacy_copied: bool
    legacy_left_out: str | None  # one line of why, where the old database could not be copied
    ahead: tuple[Path, ...]  # what the source has lost and the backup still holds: a log, or the end of one
    #: Folders with nothing in them any more, or that are not there, of which the backup has something: a vault, tags or
    #: the accounts. Their disk may not be mounted, so the backup does not count as whole.
    gone: tuple[Path, ...]
    #: How many conversations the backup has though something was erased from them, as nothing in it says so: only the
    #: index of this machine knows. The vault that said so is gone, or some of it.
    erased: int
    own_left_out: str | None  # one line of why, where this machine's own store was not brought up to date
    accounts: tuple[str, ...]  # whose folders were brought up to date
    accounts_left_out: Mapping[str, str]  # whose were not, each with one line of why
    not_accounts: tuple[Path, ...]  # folders among the accounts' that are nobody's, and were not copied


class _AnotherStore(Exception):
    """A copy that has another history than what is to be laid over it."""


@dataclass
class _Run:
    """One backup into ``target``, and what it has done, over every store it has been through."""

    target: Path
    written: list[int] = field(default_factory=list)
    swept: int = 0
    mended: int = 0
    verified: int = 0
    not_whole: list[NotWhole] = field(default_factory=list)
    ahead: list[Path] = field(default_factory=list)
    gone: list[Path] = field(default_factory=list)

    def write_all(self, files: Iterable[tuple[Path, bytes]]) -> None:
        """Put each file in place whole or not at all, in the order given.

        They are written in a folder of the backup, brought to the disk together (one wait, not one for each), and moved
        to their places; many of them a batch at a time, so that a backup that is cut off keeps what it has done.
        """
        parts: list[tuple[str, Path]] = []
        waiting = 0
        for path, data in files:
            fd, name = tempfile.mkstemp(dir=self.target / _INCOMING)
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
            except OSError as exc:  # It does not say which disk is full
                raise OSError(exc.errno, exc.strerror, str(path)) from exc
            parts.append((name, path))
            waiting += len(data)
            self.written.append(len(data))
            if waiting >= _BATCH:
                self._put_in_place(parts)
                parts, waiting = [], 0
        self._put_in_place(parts)

    def _put_in_place(self, parts: list[tuple[str, Path]]) -> None:
        if parts:
            os.sync()
        for name, path in parts:
            path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(name, path)


@contextlib.contextmanager
def _alone_in(target: Path) -> Iterator[int]:
    """Hold the backup in ``target``, made if it is not there, and hand out its marker, open. Whoever else backs up
    into it is refused, with a ``BlockingIOError``.

    They would do the same work, so there is little to wait for; and where a disk hangs, a timer's backups would pile
    up. The system lets go of what a killed one held, and what it had not put in place yet is thrown away here.
    """
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    marker = os.open(target / MARKER, os.O_RDWR | os.O_CREAT, 0o600)
    incoming = target / _INCOMING
    try:
        try:
            fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BlockingIOError(
                f"another backup into {target} is running: run this again when it has ended, for what is new since"
            ) from None
        if not os.fstat(marker).st_size:
            _mark(marker, {"v": 1})
        if incoming.exists():
            shutil.rmtree(incoming)
        incoming.mkdir(mode=0o700)
        try:
            yield marker
        finally:
            shutil.rmtree(incoming, ignore_errors=True)
    finally:
        os.close(marker)


def _mark(marker: int, what: Mapping[str, object]) -> None:
    data = json.dumps(what).encode()
    os.pwrite(marker, data, 0)
    os.ftruncate(marker, len(data))


def _files(top: Path, suffix: str) -> list[Path]:
    """The files under ``top`` with this ``suffix``, in order. A folder that may not be opened is an error, where a
    glob would pass it over and the backup would lack what is in it without a word."""

    def unless_absent(exc: OSError) -> None:
        if not isinstance(exc, FileNotFoundError):
            raise exc

    walk = os.walk(top, onerror=unless_absent)
    return sorted(Path(at, name) for at, _folders, names in walk for name in names if name.endswith(suffix))


@dataclass
class _Logs:
    """The logs of a store that differ from their copies in the folder ``into``, each by its place there.

    A log only ever grows. So a copy that says something else belongs to another store, and one that says more is all
    that is left of what the source lost: it stays. But one of those ``given`` by a server that is sent some projects
    only stands until somebody else has it, or until that server says that something of it is erased
    (:mod:`siftd.capture.exchange`): then its copy goes too.
    """

    into: Path
    given: Collection[tuple[str, str]] = ()  # by the device and the source, as the copy has it
    grown: dict[Path, bytes] = field(default_factory=dict)
    other: dict[Path, bytes] = field(default_factory=dict)
    ahead: list[Path] = field(default_factory=list)
    seen: set[Path] = field(default_factory=set)
    let_go: list[Path] = field(default_factory=list)

    def _was_given(self, at: Path) -> bool:
        place, _, device, *log = at.parts if len(at.parts) > 4 else ("",) * 3
        return place == "vault" and (device, primary_of(source_of("/".join(log)))) in self.given

    def compare(self, logs: Iterable[Path], source: Path, place: str) -> None:
        for log in logs:
            at, data = Path(place, log.relative_to(source)), whole_lines(log.read_bytes())
            self.seen.add(at)
            path = self.into / at
            kept = path.read_bytes() if path.is_file() else b""
            if log.parent.name == BACKUP_DEVICE:  # from a backup that was restored: this one has added to it since
                had = {*kept.splitlines(keepends=True)}
                data = kept + b"".join(line for line in data.splitlines(keepends=True) if line not in had)
            if data.startswith(kept):
                if data != kept:
                    self.grown[at] = data
            elif self._was_given(at):
                self.let_go.append(at)
                self.grown[at] = data
            elif not kept.startswith(data):
                self.other[at] = data
            else:
                self.ahead.append(log)

    def lost(self, vault_dir: Path, annotations_dir: Path) -> tuple[list[Path], list[Path]]:
        """What the copy holds and its source has lost: the logs of which it has more or all; and the folders in which
        no log is left at all, as when their disk is not there."""
        logs, folders = [*self.ahead], []
        for place, source, among in (
            ("vault", vault_dir, self.into / "vault" / "devices"),
            ("annotations", annotations_dir, self.into / "annotations"),
        ):
            kept = [at.relative_to(self.into / place) for at in _files(among, ".jsonl")]
            missing = [at for at in kept if Path(place, at) not in self.seen and BACKUP_DEVICE not in at.parts[:2]]
            if missing and not any(at.parts[0] == place for at in self.seen):
                folders.append(source)
            else:
                given = [at for at in missing if self._was_given(Path(place, at))]
                self.let_go += [Path(place, at) for at in given]
                logs += [source / at for at in missing if at not in given]
        return logs, folders


def _check(store: str, vault_dir: Path, annotations_dir: Path, logs: _Logs) -> None:
    """Refuse a store that its readers would stop at, before any of it is in the backup: a damaged log there would
    spoil the good copy it is laid over. They read the very bytes that would be written, in a folder made for it, and
    what they say is said of the store's own files."""
    if is_there(vault_dir / "vault.json"):
        Reader(vault_dir)
    with tempfile.TemporaryDirectory(prefix="siftd-backup-") as tmp:
        trial = Path(tmp)
        for at, data in (logs.grown | logs.other).items():
            (trial / at).parent.mkdir(parents=True, exist_ok=True)
            (trial / at).write_bytes(data)
        try:
            with reading(store, trial / "vault"):
                # It goes through every record; there is no chunk to sweep
                Vault(trial / "vault", BACKUP_DEVICE).settle()
                read_annotations(trial / "annotations")
        except UnreadableAccount as exc:
            why = exc.why.replace(str(trial / "vault"), str(vault_dir))
            raise UnreadableAccount(store, why.replace(str(trial / "annotations"), str(annotations_dir))) from exc


def packed(chunk: Path) -> bytes | None:
    """A chunk as it is kept; None where it is not there, cannot be read, or is not what its name says."""
    try:
        kept = chunk.read_bytes()
    except OSError as exc:
        if exc.errno in RAN_OUT:
            raise
        return None
    with contextlib.suppress(zstd.ZstdError):
        if hashlib.sha256(zstd.decompress(kept)).hexdigest() == chunk.stem:
            return kept
    return None


def _size(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return None


def _copy_chunks(run: _Run, vault_dir: Path, copy: Path, *, verify: bool) -> set[str]:
    """Copy each chunk that the backup does not have, or has damaged; and return those that are whole there, by their
    sha256.

    A chunk never changes. So a copy of another size than its source is damaged, or its source is: one that was cut
    short is found without reading it. What is damaged and as long as before, only ``verify`` finds, which reads every
    copy. A chunk that is damaged in the source is not copied, nor does it take the place of any copy.
    """
    whole: set[str] = set()

    def lacking() -> Iterator[tuple[Path, bytes]]:
        for chunk in _files(vault_dir / "chunks", ".zst"):
            kept = copy / chunk.relative_to(vault_dir)
            had = _size(kept)
            if had is None or verify or had != chunk.stat().st_size:
                if had is None or packed(kept) is None:
                    if (found := packed(chunk)) is None:
                        continue
                    yield kept, found
                    run.mended += had is not None
            whole.add(chunk.stem)

    run.write_all(lacking())
    return whole


def _look_for_what_is_missing(run: _Run, store: str, copy: Path, whole: set[str]) -> None:
    """Note which logs in ``copy`` cannot be read to their end but for what was erased. The chunks known to be
    ``whole`` are not read for it; of any other, the source has none to hold it against, and it is read."""
    known = dict.fromkeys(whole, True)

    def is_whole(sha256: str) -> bool:
        if sha256 not in known:
            known[sha256] = packed(copy / "chunks" / sha256[:2] / f"{sha256}.zst") is not None
        return known[sha256]

    logs: dict[str, None] = {}
    needed: set[str] = set()
    for at, sha in parts_read(Reader(copy)):
        if sha is not None:
            needed.add(sha)
        if sha is None or not is_whole(sha):
            found = classify_vault_source(at.source)
            logs[str(Address(at.device, found.parent_source if found else at.source))] = None
    run.not_whole += (NotWhole(None if store == _OWN else store, log) for log in logs)
    run.verified += sum(map(is_whole, needed))


def _back_up_store(
    run: _Run, store: str, vault_dir: Path, annotations_dir: Path, into: Path, *, verify: bool = False
) -> None:
    """Bring the copy of one ``store`` in ``into`` up to date: an account's, or this machine's own.

    The logs that name chunks are read first and written last. So every chunk they name is in the backup by the time
    they are, whatever is captured or pushed meanwhile, if it is anywhere. What a log names and an erasure did away
    with, that erasure explains: it is logged before that log is. So the erasures are read after the other logs and
    written before them.
    """
    copy, devices, logs = into / "vault", vault_dir / "devices", _Logs(into, received_logs(into / "vault"))
    has_vault = is_there(vault_dir / "vault.json") or is_there(devices)
    has_copy = is_there(copy / "vault.json")
    # No erasure may sweep a chunk between its log and its copy; nor may one in the copy, by a siftd that reads the
    # backup in place, between that and the copy of its log.
    with sync_lock(copy) if has_copy else contextlib.nullcontext():
        tag_logs = [log for log in _files(annotations_dir, ".jsonl") if log.parent == annotations_dir]
        logs.compare(tag_logs, annotations_dir, "annotations")
        with sync_lock(vault_dir) if has_vault else contextlib.nullcontext():
            # devices/<device>/ itself has the log of its erasures, and of what came from which server
            for erasures in (False, True):
                found = [log for log in _files(devices, ".jsonl") if (log.parent.parent == devices) is erasures]
                logs.compare(found, vault_dir, "vault")
            _check(store, vault_dir, annotations_dir, logs)
            if logs.other:
                differs = next(iter(logs.other)).name
                raise _AnotherStore(f"{into} is the backup of another store ({differs} differs): use a new folder")
            if has_vault:
                said = (vault_dir / "vault.json").read_bytes()
                if not has_copy or (copy / "vault.json").read_bytes() != said:
                    run.write_all([(copy / "vault.json", said)])  # first: from then on, what is there can be read
            read = chunks_read(Reader(vault_dir)) if has_vault else {}
            whole = _copy_chunks(run, vault_dir, copy, verify=verify)
        lost, gone = logs.lost(vault_dir, annotations_dir)
        for at in logs.let_go:
            (into / at).unlink()
        run.write_all((into / at, data) for at, data in reversed(logs.grown.items()))
    if has_vault or has_copy:
        with reading(store, copy):
            try:
                run.swept += len(Vault(copy, BACKUP_DEVICE).settle(gc=True, sent=read))
            except VaultError as exc:  # It reads the chunks that something was erased from, and one is damaged
                if verify or exc.code != "chunk-altered":
                    raise
                return _back_up_store(run, store, vault_dir, annotations_dir, into, verify=True)
            _look_for_what_is_missing(run, store, copy, whole)
    run.ahead += lost
    run.gone += gone


def _claim(target: Path, sources: list[Path]) -> None:
    """Refuse a folder that is not ours to write, or that holds, or lies in, what is being backed up."""
    target = target.resolve()
    for source in (s.resolve() for s in sources):
        for ours in (target / "vault", target / "annotations", target / "siftd.db", target / "accounts"):
            if ours == source or source in ours.parents or ours in source.parents:
                raise ValueError(f"cannot back up into {target}: it overlaps {source}")
    if target.exists() and not target.is_dir():
        raise ValueError(f"{target} is a file: a backup is a folder")
    if target.is_dir() and any(target.iterdir()) and not (target / MARKER).is_file():
        raise ValueError(f"{target} holds something other than a siftd backup")


def _erased_in(target: Path, index_meta: Mapping[str, str], *, left_out: Container[str]) -> int:
    """How many conversations the backup in ``target`` has a copy of that something was erased from, where the index
    knows it and no vault there says so: an index made of the backup elsewhere would show what was erased. Of the stores
    that are ``left_out`` nothing is said."""
    known = {whose: refs for whose, refs in kept_out(index_meta).items() if refs and whose not in left_out}
    if known and not (has_accounts := is_there(target / "accounts")):  # then all of siftd.db is the machine's own
        known = {_OWN: set[str]().union(*known.values())}
    if not known:
        return 0
    there, noted = {whose: set[str]() for whose in known}, refs_by_log(index_meta)
    if is_there(old := target / "siftd.db"):
        with open_old_database(old) as conversations:
            for one in conversations.conversations():
                for whose in (one.owners if has_accounts else ()) or (_OWN,):
                    there.get(whose, set()).add(one.ref)
    for whose, refs in known.items():
        says = set[str]()
        vault = account_dirs(target / "accounts", whose)[0] if whose else target / "vault"
        with reading(whose, vault):
            logs = with_text(scan_vault_fingerprints(vault, device=BACKUP_DEVICE).logs)
        for key, log in logs.items():
            about = noted.get(whose, {}).get(key) or [conversation_named(log.address.source)]
            (says if log.cut else there[whose]).update(about)
        there[whose] &= refs - says
    return sum(map(len, there.values()))


def _is_empty(has: Callable[[Path], bool], at: Path) -> bool:
    """Whether a store ``has`` nothing. One that nobody can look into may have something: whoever reads it says so."""
    try:
        return not has(at)
    except OSError:
        return False


def in_backup(vault_dir: Path) -> bool:
    """Whether a vault is a backup's copy: of a machine's own, or of an account's."""
    folder = vault_dir.resolve().parent
    return any((top / MARKER).is_file() for top in (folder, folder.parent.parent))


def back_up(
    target: Path,
    *,
    vault_dir: Path,
    annotations_dir: Path,
    legacy_db: Path | None,
    accounts_dir: Path | None,
    index_path: Path | None = None,
    verify: bool = False,
) -> BackupResult:
    """Bring the backup in ``target`` up to date with everything durable, while siftd keeps using it: this machine's
    own store, on a server each account's by itself, and the old database.

    A backup cut short is finished by the next, and every store in it can be read meanwhile. Nothing missing from the
    source is deleted from the backup, except chunks that no log needs: that is how text erased since the last backup
    leaves this one. So the folder of a person who is gone from the server stays.

    A store that cannot be read whole stops none of the others, nor does an account whose copy here is another store's:
    the backup keeps what it held of it, and the result says which it is and why. Where the copy of this machine's own
    store is another's, the whole folder is, and it raises ValueError before anything is written there. Nor does a
    chunk that is missing or damaged stop anything: the result names the logs in the backup that are not whole.

    What is gone here a backup tells by the copy it has. Where it has none, as in a new folder, the index at
    ``index_path`` says so, if that was made from these stores: nothing is written then, and it raises StoresGoneError;
    an account whose vault alone is gone is left out. For without the vault nothing in the backup says what was erased,
    and siftd.db has it still. How many conversations are in the backup like that, the result says.

    That a copied chunk is still what it was, a backup tells by its size. With ``verify`` it reads every chunk that a
    log in the backup needs, those of people who are gone too, and copies the old database again.
    """
    stores = {_OWN: (vault_dir, annotations_dir)}
    unknown: list[Path] = []
    has_accounts = accounts_dir is not None and accounts_dir.is_dir()
    if accounts_dir is not None:
        accounts, unknown = list_accounts(accounts_dir)
        stores |= {name: account_dirs(accounts_dir, name) for name in accounts}
    has_legacy = legacy_db is not None and legacy_db.is_file()
    own = (vault_dir / "vault.json", vault_dir / "devices", annotations_dir)
    if not (any(map(os.path.exists, own)) or has_legacy or len(stores) > 1):
        raise FileNotFoundError(
            f"nothing to back up: no vault at {vault_dir}, no accounts in {accounts_dir} and no database at {legacy_db}"
        )
    given = (legacy_db, accounts_dir, *(folder for dirs in stores.values() for folder in dirs))
    _claim(target, [*(path for path in given if path is not None)])
    index_meta = meta_by(index_path) if index_path is not None else {}
    made_from = None
    with contextlib.suppress(ValueError, AttributeError):  # It is not said.
        made_from = json.loads(index_meta.get("build_stamp", "{}")).get("vault_key")
    has_no_logs = _is_empty(has_logs, vault_dir)
    if made_from != str(vault_dir.resolve()) and not has_no_logs:
        index_path, index_meta = None, {}  # It is of other stores.
    if index_path is not None:
        has_no_tags = _is_empty(has_anything, annotations_dir)
        require_stores(
            index_path,
            vault_dir=vault_dir if has_no_logs and _is_empty(has_logs, target / "vault") else None,
            annotations_dir=annotations_dir if has_no_tags and not is_there(target / "annotations") else None,
            accounts_dir=accounts_dir if not is_there(target / "accounts") else None,
            legacy_db=legacy_db if not is_there(target / "siftd.db") else None,
        )
    left_out = lost_accounts(had_logs(index_meta), accounts_dir)

    run, kept_accounts = _Run(target), target / "accounts"
    with _alone_in(target) as marker:
        for name, (vault, tags) in stores.items():
            if name in left_out:
                continue
            into = target
            if name != _OWN:
                into = kept_accounts / account_folder(name)
                kept_accounts.mkdir(exist_ok=True, mode=0o700)
                into.mkdir(exist_ok=True, mode=0o700)
            try:
                with reading(name, vault):
                    _back_up_store(run, name, vault, tags, into, verify=verify)
            except UnreadableAccount as exc:
                left_out[name] = exc.why
            except _AnotherStore as exc:
                if name == _OWN:
                    raise ValueError(str(exc)) from exc
                left_out[name] = str(exc)
        if has_accounts:  # Also an empty one says something: that conversations of the old database have owners
            kept_accounts.mkdir(exist_ok=True, mode=0o700)
        kept_only = [name for name in list_accounts(kept_accounts)[0] if name not in stores]
        if kept_only and len(stores) == 1 and accounts_dir is not None:
            run.gone.append(accounts_dir)
        for name in kept_only if verify else ():
            copy = account_dirs(kept_accounts, name)[0]
            try:
                with reading(name, copy):
                    if is_there(copy / "vault.json"):
                        _look_for_what_is_missing(run, name, copy, set())
            except UnreadableAccount as exc:
                left_out[name] = exc.why
        copied, legacy_left_out = False, None
        if has_legacy and legacy_db is not None:
            kept = target / "siftd.db"
            try:
                became = copy_legacy(legacy_db, kept, part=target / _INCOMING / "siftd.db", anew=verify)
            except (LegacyCopyError, OSError) as exc:
                legacy_left_out = str(exc)
            else:
                copied = became == "copied"
                if became == "empty" and kept.exists():
                    run.ahead.append(legacy_db)
        still_there = 0
        try:
            still_there = _erased_in(target, index_meta, left_out=left_out)
        except UnreadableAccount as exc:  # The copy that is damaged is of an account that is not here any more.
            left_out[exc.account] = exc.why
        if not (
            left_out or legacy_left_out or still_there or run.not_whole or run.gone
        ):  # the marker says when the backup was last whole
            os.sync()
            _mark(marker, {"v": 1, "at": format_utc_instant()})
    return BackupResult(
        target=target,
        files_written=len(run.written),
        bytes_written=sum(run.written),
        swept=run.swept,
        mended=run.mended,
        verified=run.verified if verify else None,
        not_whole=tuple(run.not_whole),
        legacy_copied=copied,
        legacy_left_out=legacy_left_out,
        erased=still_there,
        ahead=tuple(run.ahead),
        gone=tuple(run.gone),
        own_left_out=left_out.pop(_OWN, None),
        accounts=tuple(name for name in stores if name not in left_out and name != _OWN),
        accounts_left_out=left_out,
        not_accounts=tuple(unknown),
    )
