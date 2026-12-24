"""Backing up what cannot be made again: the vault, the annotations, the old release's database while it is there, and
on a server what each person pushed to it.

The index and the vectors are left out, because ``siftd rebuild`` makes both from these. A backup is a folder that
holds the same four things under fixed names (``vault/``, ``annotations/``, ``siftd.db`` and ``accounts/``), so siftd
reads it in place (``--vault``, ``--annotations``, ``--legacy-db``, ``--accounts``) and restoring it is copying them
back into siftd's data folder and running ``siftd rebuild``; one person's folder under ``accounts/`` can be copied back
by itself. A second backup into the folder adds what is new.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from rawcask import Reader, Vault

from siftd.annotations import format_utc_instant, read_annotations
from siftd.capture.vault import chunks_read, sync_lock
from siftd.ids import account_folder
from siftd.index.fingerprints import UnreadableAccount, reading
from siftd.legacy.snapshot import copy_legacy
from siftd.paths import account_dirs, list_accounts

if sys.version_info >= (3, 14):
    from compression import zstd
else:
    from backports import zstd

MARKER = "siftd-backup.json"
#: What siftd erases in a backup, by sweeping it or by reading it in place, it logs as a device of its own: in the log
#: of a device of the source, it would be a history that the source does not have.
BACKUP_DEVICE = "siftd-backup"
_OWN = ""  # stands for this machine's own store among the accounts': no account is called that


@dataclass(frozen=True)
class BackupResult:
    target: Path
    files_written: int
    bytes_written: int
    swept: int  # chunks the backup held that nothing needs any more: their text was erased, or replaced
    legacy_copied: bool
    ahead: tuple[Path, ...]  # logs the backup holds more of than the source does: the source has lost records
    own_left_out: str | None  # one line of why, where this machine's own store was not brought up to date
    accounts: tuple[str, ...]  # whose folders were brought up to date
    accounts_left_out: Mapping[str, str]  # whose were not, each with one line of why
    not_accounts: tuple[Path, ...]  # folders among the accounts' that are nobody's, and were not copied


class _AnotherStore(Exception):
    """A copy that has another history than what is to be laid over it."""


@dataclass
class _Tally:
    """What a run has done, over every store it has been through."""

    written: list[int] = field(default_factory=list)
    swept: int = 0
    ahead: list[Path] = field(default_factory=list)


def _write_all(files: Iterable[tuple[Path, bytes]]) -> list[int]:
    """Put each file in place whole or not at all, in the order given, and return their sizes.

    They are written beside their places, brought to the disk together (one wait, not one for each), and renamed.
    """
    parts: list[tuple[str, Path]] = []
    sizes = []
    placed = 0
    try:
        for path, data in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")  # rawcask sweeps strays of this name
            parts.append((name, path))
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            sizes.append(len(data))
        if parts:
            os.sync()
        for name, path in parts:
            os.replace(name, path)
            placed += 1
    finally:
        for name, _ in parts[placed:]:
            with contextlib.suppress(OSError):
                os.unlink(name)
    return sizes


def _whole_lines(path: Path) -> bytes:
    """A log as far as its last whole line: its writer may be in the middle of the next one."""
    data = path.read_bytes()
    return data[: data.rfind(b"\n") + 1]


def _there(path: Path) -> bool:
    """Whether ``path`` exists. Where nobody may look, that is not known, and an error."""
    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True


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
    that is left of what the source lost: it stays.
    """

    into: Path
    grown: dict[Path, bytes] = field(default_factory=dict)
    other: dict[Path, bytes] = field(default_factory=dict)
    ahead: list[Path] = field(default_factory=list)

    def compare(self, logs: Iterable[Path], source: Path, place: str) -> None:
        for log in logs:
            at, data = Path(place, log.relative_to(source)), _whole_lines(log)
            path = self.into / at
            kept = path.read_bytes() if path.is_file() else b""
            if log.parent.name == BACKUP_DEVICE:  # from a backup that was restored: this one has added to it since
                had = {*kept.splitlines(keepends=True)}
                data = kept + b"".join(line for line in data.splitlines(keepends=True) if line not in had)
            if data.startswith(kept):
                if data != kept:
                    self.grown[at] = data
            elif not kept.startswith(data):
                self.other[at] = data
            else:
                self.ahead.append(log)


def _check(store: str, vault_dir: Path, annotations_dir: Path, logs: _Logs) -> None:
    """Refuse a store that its readers would stop at, before any of it is in the backup: a damaged log there would
    spoil the good copy it is laid over. They read the very bytes that would be written, in a folder made for it, and
    what they say is said of the store's own files."""
    if _there(vault_dir / "vault.json"):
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


def _read_chunk(store: str, chunk: Path) -> bytes:
    """A chunk as it is kept, if it is what its name says: the backup copies a chunk once, so a damaged one would stay
    in it after the source is mended, and stop every later sweep there."""
    packed = chunk.read_bytes()
    with contextlib.suppress(zstd.ZstdError):
        if hashlib.sha256(zstd.decompress(packed)).hexdigest() == chunk.stem:
            return packed
    raise UnreadableAccount(store, f"{chunk} is damaged")


def _back_up_store(store: str, vault_dir: Path, annotations_dir: Path, into: Path, tally: _Tally) -> None:
    """Bring the copy of one ``store`` in ``into`` up to date: an account's, or this machine's own.

    The logs that name chunks are read first and written last. So every chunk they name is in the backup by the time
    they are, whatever is captured or pushed meanwhile. What a log names and nobody has any more was erased, and the
    erasure is logged before that log is. So the erasures are read after the other logs and written before them.
    """
    copy, devices, logs = into / "vault", vault_dir / "devices", _Logs(into)
    tag_logs = [log for log in _files(annotations_dir, ".jsonl") if log.parent == annotations_dir]
    logs.compare(tag_logs, annotations_dir, "annotations")
    has_vault = _there(vault_dir / "vault.json") or _there(devices)
    # no erasure may sweep a chunk between its log and its copy
    with sync_lock(vault_dir) if has_vault else contextlib.nullcontext():
        for erasures in (False, True):  # devices/<device>/ holds the log of its erasures, and folders with the others
            found = [log for log in _files(devices, ".jsonl") if (log.parent.parent == devices) is erasures]
            logs.compare(found, vault_dir, "vault")
        _check(store, vault_dir, annotations_dir, logs)
        if logs.other:
            differs = next(iter(logs.other)).name
            raise _AnotherStore(f"{into} is the backup of another store ({differs} differs): use a new folder")
        read = chunks_read(Reader(vault_dir)) if _there(vault_dir / "vault.json") else {}
        chunks = ((copy / chunk.relative_to(vault_dir), chunk) for chunk in _files(vault_dir / "chunks", ".zst"))
        tally.written += _write_all((kept, _read_chunk(store, chunk)) for kept, chunk in chunks if not kept.exists())
    writes = [(into / at, data) for at, data in reversed(logs.grown.items())]
    if has_vault and not (copy / "vault.json").exists():
        writes.append((copy / "vault.json", (vault_dir / "vault.json").read_bytes()))
    tally.written += _write_all(writes)
    tally.ahead += logs.ahead
    if has_vault:
        with reading(store, copy):
            tally.swept += len(Vault(copy, BACKUP_DEVICE).settle(gc=True, sent=read))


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


def in_backup(vault_dir: Path) -> bool:
    """Whether a vault is a backup's copy: of a machine's own, or of an account's."""
    folder = vault_dir.resolve().parent
    return any((top / MARKER).is_file() for top in (folder, folder.parent.parent))


def back_up(
    target: Path, *, vault_dir: Path, annotations_dir: Path, legacy_db: Path | None, accounts_dir: Path | None
) -> BackupResult:
    """Bring the backup in ``target`` up to date with everything durable, while siftd keeps using it: this machine's
    own store, on a server each account's by itself, and the old database.

    A backup cut short is finished by the next, and every store in it can be read meanwhile. Nothing missing from the
    source is deleted from the backup, except chunks that no log needs: that is how text erased since the last backup
    leaves this one. So the folder of a person who is gone from the server stays.

    A store that cannot be read whole stops none of the others, nor does an account whose copy here is another store's:
    the backup keeps what it held of it, and the result says which it is and why. Where the copy of this machine's own
    store is another's, the whole folder is, and it raises ValueError before anything is written there.
    """
    stores = {_OWN: (vault_dir, annotations_dir)}
    unknown: list[Path] = []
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
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    tally, left_out = _Tally(), {}
    if not (target / MARKER).exists():
        tally.written += _write_all([(target / MARKER, b'{"v": 1}')])

    for name, (vault, tags) in stores.items():
        into = target if name == _OWN else target / "accounts" / account_folder(name)
        try:
            with reading(name, vault):
                _back_up_store(name, vault, tags, into, tally)
        except UnreadableAccount as exc:
            left_out[name] = exc.why
        except _AnotherStore as exc:
            if name == _OWN:
                raise ValueError(str(exc)) from exc
            left_out[name] = str(exc)
    copied = has_legacy and legacy_db is not None and copy_legacy(legacy_db, target / "siftd.db")
    if not left_out:  # the marker says when the backup was last whole
        tally.written += _write_all([(target / MARKER, json.dumps({"v": 1, "at": format_utc_instant()}).encode())])
    return BackupResult(
        target=target,
        files_written=len(tally.written),
        bytes_written=sum(tally.written),
        swept=tally.swept,
        legacy_copied=copied,
        ahead=tuple(tally.ahead),
        own_left_out=left_out.pop(_OWN, None),
        accounts=tuple(name for name in stores if name not in left_out and name != _OWN),
        accounts_left_out=left_out,
        not_accounts=tuple(unknown),
    )
