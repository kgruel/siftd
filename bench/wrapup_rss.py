"""What allocates the ~1 GB during the first push after an upgrade.

Peak RSS was ~1 GB on a pristine pull. `tracemalloc` would not see it: the memory is
inside SQLite (page cache we own, statement/sorter arenas) and inside the Python rows a
`fetchall` materializes. So sample `/proc/self/status` VmRSS every 100 ms while tracing
statements, and report the peak with the SQL that was executing around it — that names
the phase rather than guessing.

Usage: python bench/wrapup_rss.py [--db /tmp/rss.db] [--keep]
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

from bench.wrapup_sweep import ANCHOR, RUNS  # noqa: E402

BUCKETS = (
    ("refresh_rollups", "usage_by_conv_model"),
    ("tool_usage", "tool_usage_by_conv"),
    ("fts_insert", "content_fts"),
    ("fts_rebuild", "INSERT INTO content_fts"),
    ("analyze", "ANALYZE"),
    ("stat1", "sqlite_stat1"),
    ("conv_stats", "conversation_stats"),
    ("pricing", "pricing"),
    ("select", "SELECT"),
)


def rss_mb() -> float:
    text = Path("/proc/self/status").read_text()
    return int(text.split("VmRSS:")[1].split()[0]) / 1024


def bucket_of(sql: str) -> str:
    flat = " ".join(sql.split())
    for name, needle in BUCKETS:
        if needle.lower() in flat.lower():
            return name
    return flat.split(" ")[0].lower()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=str(Path("/tmp/siftd-rss.db")))
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args(argv)
    db = Path(args.db)
    for suffix in ("", "-wal", "-shm"):
        Path(str(db) + suffix).unlink(missing_ok=True)
    print(f"copying the anchor ({ANCHOR.stat().st_size:,} B)")
    shutil.copy2(ANCHOR, db)
    db.chmod(0o644)

    from bench.server_scale import push_slice
    from siftd.api.merge import merge_database
    from siftd.storage.sqlite import open_database

    baseline = rss_mb()
    open_database(db)  # the write-open is measured separately (upgrade mode)
    after_open = rss_mb()

    peaks: list[tuple[float, str]] = []
    current = {"sql": "", "bucket": "idle"}
    stop = threading.Event()

    def sample() -> None:
        while not stop.is_set():
            peaks.append((rss_mb(), current["bucket"]))
            time.sleep(0.1)

    original_connect = sqlite3.connect

    def connect(*a, **k):
        conn = original_connect(*a, **k)
        conn.set_trace_callback(lambda sql: current.update(sql=sql, bucket=bucket_of(sql)))
        return conn

    sqlite3.connect = connect  # type: ignore[assignment]
    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    started = time.perf_counter()
    try:
        merge_database(db, push_slice(replace=False, tag="rss"))
    finally:
        stop.set()
        sqlite3.connect = original_connect  # type: ignore[assignment]
    elapsed = time.perf_counter() - started

    peak, bucket = max(peaks) if peaks else (0.0, "?")
    by_bucket: dict[str, float] = {}
    for value, label in peaks:
        by_bucket[label] = max(by_bucket.get(label, 0.0), value)
    print(f"\nbaseline RSS {baseline:.0f} MB, after write-open {after_open:.0f} MB")
    print(f"push wall {elapsed:.1f} s, peak RSS {peak:.0f} MB during '{bucket}'")
    print("  peak RSS per phase (the statement running when that phase's max was seen):")
    for label, value in sorted(by_bucket.items(), key=lambda kv: -kv[1])[:8]:
        print(f"    {label:<16} {value:7.0f} MB")
    if not args.keep:
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
