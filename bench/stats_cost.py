#!/usr/bin/env python3
"""Per-statement cost of the `/api/v1/stats` sweep, plus the variants it could use.

The sweep is 26 statements and ~1 s on the production anchor, and it runs inside
`siftd ingest` (each client's) as well as behind the server's dashboard, so its
cost is paid far more often than a dashboard refresh. `bench/server_scale.py
stats` reports the total; this reports every statement, which is what decides
*which* one to change — and measures the candidate rewrites side by side on the
same cold page cache instead of in isolation.

Usage
-----
    ./dev perf-stats trace              # every statement of get_stats, cold + warm
    ./dev perf-stats top-tools          # the join vs. the no-join vs. the index scan
    ./dev perf-stats kind-counts        # three COUNT(*) vs. one GROUP BY vs. an index
    ./dev perf-stats index              # build the candidate indexes, cold, + disk

Cold is the primary unit: the server's 7.8 GB database never stays cached.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
RUNS_DIR = BENCH_DIR / "runs"
SERVER_DB = RUNS_DIR / "anchor-server" / "data" / "siftd" / "siftd.db"
SCRATCH = RUNS_DIR / "scratch" / "stats-cost"

sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(BENCH_DIR))

from merge_scope import StatementTrace, drop_page_cache  # noqa: E402


def scratch_copy(name: str) -> tuple[Path, float]:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    dest = SCRATCH / f"{name}.db"
    started = time.perf_counter()
    for suffix in ("", "-wal", "-shm"):
        target = Path(str(dest) + suffix)
        if target.exists():
            target.unlink()
        src = Path(str(SERVER_DB) + suffix) if suffix else SERVER_DB
        if src.exists():
            shutil.copy2(src, target)
            target.chmod(0o644)
    return dest, (time.perf_counter() - started) * 1000


def _drop_all(db: Path) -> None:
    for suffix in ("", "-wal"):
        path = Path(str(db) + suffix)
        if path.exists():
            drop_page_cache(path)


def _timed(label: str, db: Path, fn, *, cold: bool, runs: int = 1) -> float:
    """Run `fn` `runs` times, reporting each; returns the last wall time in ms."""
    last = 0.0
    for run in range(runs):
        if cold:
            _drop_all(db)
        with StatementTrace() as traced:
            fn()
        last = traced.wall_ms
        traced.report(f"{label} #{run + 1}{' (cold)' if cold else ''}", top=8)
    return last


def cmd_trace(args: argparse.Namespace) -> None:
    from siftd.api.stats import get_stats

    db, copy_ms = scratch_copy("trace")
    print(f"anchor copy {copy_ms / 1000:.1f} s (excluded)")
    # One warm pass first: the sweep must be measured on a database that has
    # already been read once by the analyser's own statements, or every cold run
    # would include the planner reading schema.
    get_stats(db_path=db)
    for cold in (True, False):
        _timed("get_stats (whole sweep)", db, lambda: get_stats(db_path=db), cold=cold)
    if not args.keep:
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)


def _top_tools_sql(db: Path, variant: str) -> tuple[str, list]:
    if variant == "join":
        return ("""
            SELECT t.name, counts.uses
            FROM (
                SELECT etc.tool_id, COUNT(*) as uses
                FROM events e JOIN event_tool_call etc ON etc.event_id = e.id
                WHERE e.kind = 'tool_call' AND etc.tool_id IS NOT NULL
                GROUP BY etc.tool_id
                ORDER BY uses DESC
                LIMIT ?
            ) counts
            JOIN tools t ON t.id = counts.tool_id
            ORDER BY counts.uses DESC
        """, [10])
    if variant == "nojoin":
        # Every event_tool_call row belongs to a kind='tool_call' event, so the
        # join can only ever drop rows that the child table does not have.
        return ("""
            SELECT t.name, counts.uses
            FROM (
                SELECT etc.tool_id, COUNT(*) as uses
                FROM event_tool_call etc
                WHERE etc.tool_id IS NOT NULL
                GROUP BY etc.tool_id
                ORDER BY uses DESC
                LIMIT ?
            ) counts
            JOIN tools t ON t.id = counts.tool_id
            ORDER BY counts.uses DESC
        """, [10])
    raise SystemExit(f"unknown variant {variant}")


def _kind_counts_sql(variant: str) -> tuple[str, list]:
    if variant == "three":
        return ("""
            SELECT
                (SELECT COUNT(*) FROM events WHERE kind = 'prompt'),
                (SELECT COUNT(*) FROM events WHERE kind = 'response'),
                (SELECT COUNT(*) FROM events WHERE kind = 'tool_call')
        """, [])
    if variant == "groupby":
        return ("SELECT kind, COUNT(*) FROM events GROUP BY kind", [])
    raise SystemExit(f"unknown variant {variant}")


def cmd_sweep(args: argparse.Namespace) -> None:
    """The sweep as it now reads: derived tier built first (the upgrade cost), then stats."""
    from siftd.api.stats import get_stats
    from siftd.storage.sqlite import open_database
    from siftd.storage.usage_rollup import rebuild_rollups

    db, copy_ms = scratch_copy("sweep")
    print(f"anchor copy {copy_ms / 1000:.1f} s (excluded)")
    if args.owners:
        from merge_scope import populate_ownership

        print(populate_ownership(db))
    conn = open_database(db)  # untimed; the shape migration (ALTER/build flag) is next
    conn.close()

    # The one-time cost an upgraded database pays: the tier gains a table and a
    # column, which flags it for a rebuild. That rebuild is the whole tier.
    _drop_all(db)
    with StatementTrace() as traced:
        conn = open_database(db)
        rebuild_rollups(conn)
        conn.commit()
        conn.close()
    traced.report("first write-open + full derived-tier rebuild (one-time, cold)", top=6)

    get_stats(db_path=db, owner=args.user if args.owners else None)  # untimed shape warm-up
    for cold in (True, False):
        _timed(
            f"get_stats{'' if not args.owners else f' scoped to {args.user}'}",
            db,
            lambda: get_stats(db_path=db, owner=args.user if args.owners else None),
            cold=cold,
        )
    if not args.keep:
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)


def cmd_ingest(args: argparse.Namespace) -> None:
    """The client yardstick: one conversation through `run_ingest` (it warms stats inline)."""
    from siftd.api.ingest import run_ingest
    from siftd.storage.sqlite import open_database
    from siftd.storage.usage_rollup import rebuild_rollups

    sys.path.insert(0, str(BENCH_DIR))
    from merge_scope import corpus

    db, copy_ms = scratch_copy("ingest")
    print(f"anchor copy {copy_ms / 1000:.1f} s (excluded)")
    conn = open_database(db)  # untimed: the shape migration flags the tier
    rebuild_rollups(conn)  # untimed: the one-time upgrade rebuild (see `sweep`)
    conn.commit()
    conn.close()
    root = corpus(1, 10)
    for cold in (True, False):
        _drop_all(db)
        with StatementTrace() as traced:
            run_ingest(db_path=db, adapter_names=["claude_code"],
                       scan_paths=[str(root)], no_fetch=True)
        traced.report(f"ingest one conversation{' (cold)' if cold else ''}", top=10)
    if not args.keep:
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)


def cmd_top_tools(args: argparse.Namespace) -> None:
    db, copy_ms = scratch_copy("toptools")
    print(f"anchor copy {copy_ms / 1000:.1f} s (excluded)")
    conn = sqlite3.connect(str(db))
    try:
        for variant in ("join", "nojoin"):
            sql, params = _top_tools_sql(db, variant)
            for cold in (True, False):
                if cold:
                    _drop_all(db)
                started = time.perf_counter()
                rows = conn.execute(sql, params).fetchall()
                ms = (time.perf_counter() - started) * 1000
                print(f"  top_tools/{variant}{' (cold)' if cold else ''}: {ms:8.1f} ms  "
                      f"{[(r[0], r[1]) for r in rows[:4]]}")
        # Do they agree? The no-join variant is only valid if they do.
        sql_a, params_a = _top_tools_sql(db, "join")
        sql_b, params_b = _top_tools_sql(db, "nojoin")
        a = conn.execute(sql_a, params_a).fetchall()
        b = conn.execute(sql_b, params_b).fetchall()
        print(f"  identical: {[tuple(r) for r in a] == [tuple(r) for r in b]}")
    finally:
        conn.close()
    if not args.keep:
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)


def cmd_kind_counts(args: argparse.Namespace) -> None:
    db, copy_ms = scratch_copy("kindcounts")
    print(f"anchor copy {copy_ms / 1000:.1f} s (excluded)")
    conn = sqlite3.connect(str(db))
    try:
        for variant in ("three", "groupby"):
            sql, params = _kind_counts_sql(variant)
            for cold in (True, False):
                if cold:
                    _drop_all(db)
                started = time.perf_counter()
                rows = conn.execute(sql, params).fetchall()
                ms = (time.perf_counter() - started) * 1000
                print(f"  kind_counts/{variant}{' (cold)' if cold else ''}: {ms:8.1f} ms  {rows}")
    finally:
        conn.close()
    if not args.keep:
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)


def cmd_index(args: argparse.Namespace) -> None:
    """Option (a): what the candidate indexes cost to build cold, weigh, and buy."""
    from siftd.api.stats import get_stats

    db, copy_ms = scratch_copy("index")
    print(f"anchor copy {copy_ms / 1000:.1f} s (excluded)")
    before = db.stat().st_size
    conn = sqlite3.connect(str(db))
    try:
        for name, ddl in (
            ("idx_event_tool_call_tool",
             "CREATE INDEX idx_event_tool_call_tool ON event_tool_call(tool_id)"),
            ("idx_events_kind", "CREATE INDEX idx_events_kind ON events(kind)"),
        ):
            _drop_all(db)
            started = time.perf_counter()
            conn.execute(ddl)
            conn.commit()
            ms = (time.perf_counter() - started) * 1000
            print(f"  {name}: {ms / 1000:6.1f} s cold, db {db.stat().st_size / 1e9:.2f} GB "
                  f"(+{(db.stat().st_size - before) / 1e6:.0f} MB)")
            before = db.stat().st_size
        # What the indexes buy: the same sweep, then the same queries.
        for variant, sql, params in (
            ("top_tools/join", *_top_tools_sql(db, "join")),
            ("top_tools/nojoin", *_top_tools_sql(db, "nojoin")),
            ("kind_counts/three", *_kind_counts_sql("three")),
            ("kind_counts/groupby", *_kind_counts_sql("groupby")),
        ):
            for cold in (True, False):
                if cold:
                    _drop_all(db)
                started = time.perf_counter()
                conn.execute(sql, params).fetchall()
                ms = (time.perf_counter() - started) * 1000
                print(f"  {variant}{' (cold)' if cold else ''} with indexes: {ms:8.1f} ms")
    finally:
        conn.close()

    print()
    get_stats(db_path=db)  # untimed: planner schema read
    for cold in (True, False):
        _timed("get_stats with both indexes", db, lambda: get_stats(db_path=db), cold=cold)
    if not args.keep:
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)


def cmd_json(args: argparse.Namespace) -> None:  # noqa: ARG001
    print(json.dumps({"anchor": str(SERVER_DB), "exists": SERVER_DB.exists()}, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, fn, help_text in (
        ("trace", cmd_trace, "every statement of get_stats, cold and warm"),
        ("sweep", cmd_sweep, "the tier rebuild (one-time) then the sweep, cold and warm"),
        ("ingest", cmd_ingest, "one conversation through run_ingest (the client yardstick)"),
        ("top-tools", cmd_top_tools, "the top-tools query, three ways"),
        ("kind-counts", cmd_kind_counts, "event kind counts, two ways"),
        ("index", cmd_index, "build the candidate indexes cold, report disk"),
        ("json", cmd_json, "print the anchor path (sanity)"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--keep", action="store_true")
        p.add_argument("--owners", action="store_true", help="populate ownership (scoped sweep)")
        p.add_argument("--user", default="bench")
        p.set_defaults(func=fn)
    args = parser.parse_args(argv)
    if not SERVER_DB.exists():
        raise SystemExit(f"no production pull at {SERVER_DB}")
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
