"""Backing up what cannot be made again: the vault, the annotations, and the old release's database.

The index and the vectors are left out, because ``siftd rebuild`` makes both from these. A backup is a folder that
holds the same three things under fixed names, so siftd reads it in place (``--vault``, ``--annotations``,
``--legacy-db``) and restoring it is copying them back. A second backup into the folder adds what is new.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from rawcask import Vault

from siftd.annotations import format_utc_instant
from siftd.capture.vault import sync_lock
from siftd.legacy.snapshot import copy_legacy

MARKER = "siftd-backup.json"
_DEVICE = "siftd-backup"  # what the sweep of a backup writes, it writes as a device of its own


@dataclass(frozen=True)
class BackupResult:
    target: Path
    files_written: int
    bytes_written: int
    swept: int  # chunks the backup held that nothing needs any more: their text was erased, or replaced
    legacy_copied: bool
    ahead: tuple[Path, ...]  # logs the backup holds more of than the source does: the source has lost records


def _write_all(files: Iterable[tuple[Path, bytes]]) -> list[int]:
    """Put each file in place whole or not at all, and return their sizes.

    They are written beside their places, brought to the disk together (one wait, not one for each), and renamed.
    """
    parts: list[tuple[str, Path]] = []
    sizes = []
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
        while parts:
            os.replace(*parts[-1])
            parts.pop()
    finally:
        for name, _ in parts:
            with contextlib.suppress(OSError):
                os.unlink(name)
    return sizes


def _whole_lines(path: Path) -> bytes:
    """A log as far as its last whole line: its writer may be in the middle of the next one."""
    data = path.read_bytes()
    return data[: data.rfind(b"\n") + 1]


def _grown_logs(source: Path, target: Path, pattern: str) -> tuple[dict[Path, bytes], list[Path]]:
    """The logs under ``source`` that have grown since ``target``'s copies were made, and those that have shrunk.

    A log only ever grows. So a copy that says something else belongs to another store, and one that says more
    is all that is left of what the source lost: it stays.
    """
    grown, ahead = {}, []
    for log in sorted(source.glob(pattern)):
        path, data = target / log.relative_to(source), _whole_lines(log)
        kept = path.read_bytes() if path.is_file() else b""
        if data.startswith(kept):
            if data != kept:
                grown[path] = data
        elif not kept.startswith(data):
            raise ValueError(f"{target.parent} is the backup of another store ({path.name} differs): use a new folder")
        elif path.parent.name != _DEVICE:
            ahead.append(log)
    return grown, ahead


def _claim(target: Path, sources: list[Path]) -> None:
    """Refuse a folder that is not ours to write, or that holds, or lies in, what is being backed up."""
    target = target.resolve()
    for source in (s.resolve() for s in sources):
        for ours in (target / "vault", target / "annotations", target / "siftd.db"):
            if ours == source or source in ours.parents or ours in source.parents:
                raise ValueError(f"cannot back up into {target}: it overlaps {source}")
    if target.exists() and not target.is_dir():
        raise ValueError(f"{target} is a file: a backup is a folder")
    if target.is_dir() and any(target.iterdir()) and not (target / MARKER).is_file():
        raise ValueError(f"{target} holds something other than a siftd backup")


def back_up(target: Path, *, vault_dir: Path, annotations_dir: Path, legacy_db: Path | None) -> BackupResult:
    """Bring the backup in ``target`` up to date with the three durable stores, while siftd keeps using them.

    The logs that name chunks are read first and written last. So every chunk they name is in the backup by the
    time they are, whatever is captured meanwhile, and a backup cut short still reads as the one before it.
    Nothing missing from the source is deleted from the backup, except chunks that no log needs: that is how text
    erased since the last backup leaves this one.
    """
    has_vault, has_legacy = (vault_dir / "vault.json").is_file(), legacy_db is not None and legacy_db.is_file()
    if not (has_vault or has_legacy or annotations_dir.is_dir()):
        raise FileNotFoundError(f"nothing to back up: no vault at {vault_dir} and no database at {legacy_db}")
    _claim(target, [vault_dir, annotations_dir, *([legacy_db] if legacy_db else [])])
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    written = _write_all([(target / MARKER, b'{"v": 1}')]) if not (target / MARKER).exists() else []

    swept, ahead = (), []
    if has_vault:
        copy = target / "vault"
        with sync_lock(vault_dir):  # no erasure may sweep a chunk between its log and its copy
            logs, ahead = _grown_logs(vault_dir, copy, "devices/**/*.jsonl")
            chunks = ((copy / c.relative_to(vault_dir), c) for c in sorted(vault_dir.glob("chunks/*/*.zst")))
            written += _write_all((kept, chunk.read_bytes()) for kept, chunk in chunks if not kept.exists())
        if not (copy / "vault.json").exists():
            logs[copy / "vault.json"] = (vault_dir / "vault.json").read_bytes()
        written += _write_all(logs.items())
        swept = Vault(copy, _DEVICE).settle(gc=True)
    tags, tags_ahead = _grown_logs(annotations_dir, target / "annotations", "*.jsonl")
    written += _write_all(tags.items())
    copied = has_legacy and legacy_db is not None and copy_legacy(legacy_db, target / "siftd.db")
    written += _write_all([(target / MARKER, json.dumps({"v": 1, "at": format_utc_instant()}).encode())])
    return BackupResult(target, len(written), sum(written), len(swept), copied, (*ahead, *tags_ahead))
