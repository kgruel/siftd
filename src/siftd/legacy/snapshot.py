"""One consistent copy of the old release's database, taken while that release may still be writing to it."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal

from siftd.legacy.reader import open_legacy_ro

#: What became of a copy: it was made, it was current, or there is nothing in the source to make one of.
Copied = Literal["copied", "current", "empty"]


class LegacyCopyError(ValueError):
    """The old database, or the copy of it, could not be read or written. It says which file and why."""


def _last_change(db: Path) -> int:
    """When ``db`` last changed, its write-ahead log counted."""
    files = [db, db.with_name(f"{db.name}-wal")]
    return max(f.stat().st_mtime_ns for f in files if f.exists())


def _is_as_long_as_it_says(copy: Path) -> bool:
    """Whether a database that ``VACUUM`` wrote has the size its first page gives it: one cut short has not."""
    with copy.open("rb") as fh:
        head = fh.read(32)
    page = int.from_bytes(head[16:18], "big")
    pages = int.from_bytes(head[28:32], "big")
    return copy.stat().st_size == pages * (65536 if page == 1 else page) > 0


def copy_legacy(db: Path, target: Path, *, part: Path | None = None, anew: bool = False) -> Copied:
    """Copy ``db`` to ``target``, by way of ``part``, unless that copy is current and as long as it should be; with
    ``anew`` in any case.

    SQLite writes the copy from one read transaction, so it holds what was committed and nothing half done. It
    also leaves out the pages of deleted rows. The copy bears the time of the state it holds. A file in which there
    is no table of conversations, as an empty one, takes the place of no copy.
    """
    changed = _last_change(db)
    if not anew and target.exists() and target.stat().st_mtime_ns == changed and _is_as_long_as_it_says(target):
        return "current"
    target.parent.mkdir(parents=True, exist_ok=True)
    part = part if part is not None else target.with_name(f"{target.name}.part")
    part.unlink(missing_ok=True)
    try:
        with closing(open_legacy_ro(db)) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'conversations'").fetchone() is None:
                return "empty"
            conn.execute("PRAGMA query_only = OFF")  # it bars writing any file; `mode=ro` still bars writing this one
            conn.execute("VACUUM INTO ?", (str(part),))
        part.chmod(0o600)
        os.utime(part, ns=(changed, changed))
        os.sync()
        os.replace(part, target)
    except sqlite3.Error as exc:
        raise LegacyCopyError(f"{db} could not be copied to {target}: {exc}") from exc
    finally:
        part.unlink(missing_ok=True)
    return "copied"
