"""One consistent copy of the old release's database, taken while that release may still be writing to it."""

from __future__ import annotations

import os
from contextlib import closing
from pathlib import Path

from siftd.legacy.reader import open_legacy_ro


def _last_change(db: Path) -> int:
    """When ``db`` last changed, its write-ahead log counted."""
    files = [db, db.with_name(f"{db.name}-wal")]
    return max(f.stat().st_mtime_ns for f in files if f.exists())


def copy_legacy(db: Path, target: Path) -> bool:
    """Copy ``db`` to ``target`` unless that copy is current; whether it copied.

    SQLite writes the copy from one read transaction, so it holds what was committed and nothing half done. It
    also leaves out the pages of deleted rows. The copy bears the time of the state it holds.
    """
    changed = _last_change(db)
    if target.exists() and target.stat().st_mtime_ns == changed:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(f"{target.name}.part")
    part.unlink(missing_ok=True)
    try:
        with closing(open_legacy_ro(db)) as conn:
            conn.execute("PRAGMA query_only = OFF")  # it bars writing any file; `mode=ro` still bars writing this one
            conn.execute("VACUUM INTO ?", (str(part),))
        part.chmod(0o600)
        os.utime(part, ns=(changed, changed))
        os.sync()
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)
    return True
