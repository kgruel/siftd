"""Why the first conversation list after an upgrade push takes 6-15 s.

The list query is 46 ms cold on an already-upgraded database, so the time is spent
somewhere the push leaves behind. This measures it statement by statement, with each
statement's own page reads (`/proc/self/io` `read_bytes` delta), and prints the
query plans after the push so a statistics change can be ruled in or out.

Usage: python bench/wrapup_list_trace.py [--cap 2G]
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

from bench.wrapup_sweep import ANCHOR, RUNS, cold, reads  # noqa: E402


def wal_size(db: Path) -> int:
    wal = Path(str(db) + "-wal")
    return wal.stat().st_size if wal.exists() else 0


def trace_list(db: Path, label: str) -> list[tuple[str, float, int]]:
    from painted import Fidelity

    from siftd.api import list_conversations
    from siftd.storage.sqlite import open_database

    # One warm of the *code path* only (imports, config), not of the data: the first
    # list on this process is what the server's first request pays.
    rows: list[tuple[str, float, int]] = []
    current = {"sql": "", "start": 0.0, "reads": 0}

    original_connect = sqlite3.connect

    def connect(*a, **k):
        conn = original_connect(*a, **k)
        if Path(str(a[0])).name == db.name or "siftd.db" in str(a[0]):
            def hook(sql: str) -> None:
                now = time.perf_counter()
                if current["sql"]:
                    rows.append((current["sql"], (now - current["start"]) * 1000,
                                 reads(db) - current["reads"]))
                current.update(sql=sql, start=now, reads=reads(db))
            conn.set_trace_callback(hook)
        return conn

    sqlite3.connect = connect  # type: ignore[assignment]
    cold(db)
    before = reads(db)
    started = time.perf_counter()
    try:
        listed = list_conversations(fidelity=Fidelity(), db_path=db, n=20)
    finally:
        sqlite3.connect = original_connect  # type: ignore[assignment]
        if current["sql"]:
            now = time.perf_counter()
            rows.append((current["sql"], (now - current["start"]) * 1000, reads(db) - current["reads"]))
    elapsed = (time.perf_counter() - started) * 1000
    total_reads = reads(db) - before
    print(f"\n{label}: {elapsed:.0f} ms, {len(listed)} rows, {total_reads / 1e6:.1f} MB read,"
          f" wal {wal_size(db) / 1e6:.0f} MB")
    for sql, ms, nbytes in sorted(rows, key=lambda r: -r[1])[:8]:
        print(f"  {ms:8.1f} ms  {nbytes / 1e6:7.1f} MB  {' '.join(sql.split())[:110]}")
    return rows


def plans(db: Path) -> None:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        print("\n  query plans after the push:")
        for sql in (
            "SELECT c.id FROM conversations c ORDER BY c.ended_at DESC LIMIT 20",
            "SELECT COUNT(*) FROM conversations",
        ):
            for row in conn.execute("EXPLAIN QUERY PLAN " + sql):
                print(f"    {sql[:40]:<42} {row[3]}")
        print(f"    sqlite_stat1 rows: {conn.execute('SELECT COUNT(*) FROM sqlite_stat1').fetchone()[0]}")
    finally:
        conn.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cap", default="2G")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args(argv)
    work = RUNS / f"list-trace-{args.cap}"
    work.mkdir(parents=True, exist_ok=True)

    # Before: an already-upgraded copy (the 46 ms case), for the same trace.
    before = work / "before.db"
    for suffix in ("", "-wal", "-shm"):
        Path(str(before) + suffix).unlink(missing_ok=True)
    shutil.copy2(ANCHOR, before)
    before.chmod(0o644)
    from siftd.storage.sqlite import open_database

    open_database(before).close()
    trace_list(before, "list on an upgraded copy (no push)")

    # After: the same copy, upgrade push, then immediately.
    after = work / "after.db"
    for suffix in ("", "-wal", "-shm"):
        Path(str(after) + suffix).unlink(missing_ok=True)
    shutil.copy2(ANCHOR, after)
    after.chmod(0o644)
    open_database(after).close()
    from bench.server_scale import push_slice
    from siftd.api.merge import merge_database

    started = time.perf_counter()
    merge_database(after, push_slice(replace=False, tag=f"trace-{args.cap}"))
    print(f"\nupgrade push: {(time.perf_counter() - started):.1f} s,"
          f" wal after {wal_size(after) / 1e6:.0f} MB")
    trace_list(after, "list immediately after the upgrade push")
    plans(after)
    trace_list(after, "list a second time (cache now warm)")
    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
