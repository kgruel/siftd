"""Where the time goes on the production database: first upgrade, a no-op run, one push.

`bench/latency.py` answers "how long does X take"; this answers "*why*" for the
three operations `siftd.gruel.network` performs every day, on a copy of its own
database (`bench/runs/anchor-server`, 21k conversations / 1.8M events / 7.8 GB):

* ``upgrade`` — what the first write-open under S2a–S3c costs: the
  ``derived_state`` table and its generation column, the FTS drift reconcile, the
  first full rollup rebuild, and (when the anchor has an embeddings index) the
  identity covering index.
* ``noop`` — an ingest run that finds nothing, which is most runs. Every number
  here is paid per run forever, so it is the floor a delta design has to keep.
* ``push`` — one ``merge_database`` of a single conversation, bucketed the way
  the audit's finding #5 did: ``foreign_key_check``, the ``_eligible_convs``
  owner-scoping statements, the FTS delete/rebuild, the write-opens, the blob
  copy, the rollup rebuild, everything else. Also ``push --replace``, where the
  conversation already exists and must be replaced.
* ``servepush`` — what the *serve* push route makes the server do per push:
  ``receive_database`` (the merge, then planner statistics), the push_log write,
  and the stats-cache refresh. S6a moved the last two around; this reports the
  blocking half and the refresh separately, so the response time and the work
  scheduled behind it are both visible.
* ``stats`` — the ``get_stats`` sweep statement by statement, and what a
  read-through cache hit costs instead (it is the most expensive read route).

Method: every statement executed by any connection opened inside the block is
timestamped by a trace callback, so each statement's cost is the gap to the next
one (the last one ends at the outer stopwatch). A statement that runs in C for
milliseconds (``foreign_key_check``, a corpus-sized ``INSERT … SELECT``) shows up
as one long gap; thousands of tiny ones show up as the bucket they belong to.
The callback fires before execution, which is also why the *classification* uses
the statement text.

Usage:

    ./dev perf ...                       # first: build/refresh the anchors
    .venv/bin/python bench/server_scale.py upgrade [--keep]
    .venv/bin/python bench/server_scale.py noop --runs 3
    .venv/bin/python bench/server_scale.py push --runs 3 [--replace]
    .venv/bin/python bench/server_scale.py servepush --runs 3 [--replace]
    .venv/bin/python bench/server_scale.py stats

Writes only to copies under `bench/runs/server-scale/`. The anchor itself is
opened read-only or not at all.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
RUNS_DIR = BENCH_DIR / "runs"
SERVER_DB = RUNS_DIR / "anchor-server" / "data" / "siftd" / "siftd.db"
SERVER_EMBED_DB = RUNS_DIR / "anchor-server" / "data" / "siftd" / "embeddings.db"
SCRATCH = RUNS_DIR / "server-scale"
#: An existing, empty directory to scan: "a run that finds nothing". Never the
#: adapters' default locations — `run_ingest` with an empty `scan_paths` falls
#: back to them, which means the machine's real conversation logs.
EMPTY_CORPUS = SCRATCH / "empty-corpus"

sys.path.insert(0, str(REPO_ROOT / "src"))

#: Buckets, most specific first. A statement lands in the first bucket whose
#: pattern matches, so `rollups` must precede a generic `INSERT`.
_BUCKETS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("foreign_key_check", re.compile(r"PRAGMA\s+foreign_key_check", re.I)),
    ("eligible_convs", re.compile(r"_eligible_convs|eligible_conversations", re.I)),
    ("fts", re.compile(r"content_fts", re.I)),
    ("write_open", re.compile(
        r"PRAGMA\s+(user_version|journal_mode|synchronous|foreign_keys|cache_size|"
        r"mmap_size|temp_store|busy_timeout)", re.I)),
    ("rollup", re.compile(r"usage_by_conv_model|conversation_stats|conversation_model_usage", re.I)),
    ("blob_copy", re.compile(r"content_blobs", re.I)),
    ("insert", re.compile(r"^\s*(INSERT|REPLACE)\b", re.I)),
)


def bucket_of(sql: str) -> str:
    for name, pattern in _BUCKETS:
        if pattern.search(sql):
            return name
    return "other"


@dataclass
class Breakdown:
    """Per-bucket time and statement counts for one traced call."""

    wall_ms: float = 0.0
    statements: int = 0
    ms: dict[str, float] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    slowest: list[tuple[float, str]] = field(default_factory=list)

    def add(self, bucket: str, ms: float) -> None:
        self.ms[bucket] = self.ms.get(bucket, 0.0) + ms
        self.counts[bucket] = self.counts.get(bucket, 0) + 1

    def report(self, title: str) -> None:
        print(f"\n{title}: {self.wall_ms:.1f} ms, {self.statements} statements")
        width = max(len(b) for b in self.ms) if self.ms else 10
        for bucket, ms in sorted(self.ms.items(), key=lambda kv: -kv[1]):
            share = 100.0 * ms / self.wall_ms if self.wall_ms else 0.0
            print(f"  {bucket:<{width}}  {ms:8.1f} ms  {share:5.1f}%  {self.counts[bucket]:6d} stmts")
        if self.slowest:
            print("  slowest statements:")
            for ms, sql in self.slowest[:6]:
                print(f"    {ms:7.1f} ms  {' '.join(sql.split())[:110]}")


class TracedCall:
    """Trace every statement of any connection opened inside the block, with timing."""

    def __init__(self) -> None:
        self.result = Breakdown()
        self._orig_connect = sqlite3.connect
        self._start = 0.0
        self._pending: tuple[float, str] | None = None

    def __enter__(self) -> TracedCall:
        shim = self

        def connect(*args, **kwargs):  # type: ignore[no-untyped-def]
            conn = shim._orig_connect(*args, **kwargs)
            conn.set_trace_callback(shim._tick)
            return conn

        sqlite3.connect = connect  # type: ignore[assignment]
        self._start = time.perf_counter()
        self._pending = (self._start, "")
        return self

    def __exit__(self, *exc: object) -> None:
        sqlite3.connect = self._orig_connect  # type: ignore[assignment]
        end = time.perf_counter()
        self._flush(end)
        self.result.wall_ms = (end - self._start) * 1000
        # The first gap (before any statement) belongs to no statement.
        if "" in self.result.ms:
            self.result.wall_ms -= self.result.ms.pop("")

    def _flush(self, now: float) -> None:
        if self._pending is None:
            return
        started, sql = self._pending
        if sql:
            ms = (now - started) * 1000
            self.result.add(bucket_of(sql), ms)
            self.result.statements += 1
            self.result.slowest.append((ms, sql))
            self.result.slowest.sort(key=lambda pair: -pair[0])
            del self.result.slowest[8:]

    def _tick(self, sql: str) -> None:
        now = time.perf_counter()
        self._flush(now)
        self._pending = (now, sql)


# ---------------------------------------------------------------------------
# Copies
# ---------------------------------------------------------------------------

def scratch_copy(name: str) -> Path:
    """A fresh copy of the anchor database (with its WAL), for a writing scenario."""
    SCRATCH.mkdir(parents=True, exist_ok=True)
    dest = SCRATCH / f"{name}.db"
    for suffix in ("", "-wal", "-shm"):
        target = Path(str(dest) + suffix)
        if target.exists():
            target.unlink()
        src = Path(str(SERVER_DB) + suffix) if suffix else SERVER_DB
        if src.exists():
            shutil.copy2(src, target)
    return dest


def drop_page_cache(path: Path) -> None:
    """Evict a file from the page cache without root (POSIX_FADV_DONTNEED).

    The same helper `bench/quant_spike.py` uses for its cold lane: a *copy* keeps
    its own pages, so evicting the anchor does not make the copy cold.
    """
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


def anchor_check() -> None:
    EMPTY_CORPUS.mkdir(parents=True, exist_ok=True)
    if not SERVER_DB.exists():
        raise SystemExit(
            f"no production pull at {SERVER_DB}\n"
            "  the anchor is a full copy of siftd.gruel.network's data dir;\n"
            "  see docs/dev/perf-campaign-state.md"
        )


def push_slice(replace: bool, tag: str) -> Path:
    """A one-conversation slice, built by `bench/latency.py` (shared, cached)."""
    from latency import push_slice as build  # noqa: PLC0415 — bench-internal import

    return build(SERVER_DB, replace=replace, tag=tag)


# ---------------------------------------------------------------------------
# upgrade
# ---------------------------------------------------------------------------

def cmd_upgrade(args: argparse.Namespace) -> None:
    """The first write-open and first run under the current code, measured once.

    Measured on a copy that is a pristine pull: `derived_state` exists with only
    the FTS row (S2a), so the first open adds the generation column, the rollups
    row and the identity index, and the first ingest run rebuilds both rollup
    tables. This is what an operator pays one time, so it is reported as a
    one-time cost, not compared against a steady state.
    """
    from siftd.api.ingest import run_ingest
    from siftd.storage.sqlite import open_database

    db = scratch_copy("upgrade")
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    state = {
        "conversations": conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0],
        "events": conn.execute("SELECT COUNT(*) FROM events").fetchone()[0],
        "content": conn.execute("SELECT COUNT(*) FROM event_content").fetchone()[0],
        "derived_state": [tuple(r) for r in conn.execute("SELECT name, dirty, generation FROM derived_state")],
    }
    conn.close()
    print(f"anchor: {SERVER_DB} ({db.stat().st_size / 1e9:.1f} GB)")
    print(f"  conversations {state['conversations']:,}  events {state['events']:,}  content {state['content']:,}")
    print(f"  derived_state before: {state['derived_state']}")

    with TracedCall() as traced:
        conn = open_database(db)
        conn.close()
    traced.result.report("first write-open (derived_state, generation column, pricing, rollups flag)")

    # The FTS reconcile only runs when the flag is dirty; report which way it went.
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    print(f"  derived_state after open: {[tuple(r) for r in conn.execute('SELECT name, dirty, generation FROM derived_state')]}")
    conn.close()

    with TracedCall() as traced:
        run_ingest(db_path=db, adapter_names=["claude_code"],
                   scan_paths=[str(EMPTY_CORPUS)], no_fetch=True)
    traced.result.report("first ingest run (flag dirty at entry ⇒ full rollup rebuild)")

    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    print(f"  usage_by_conv_model {conn.execute('SELECT COUNT(*) FROM usage_by_conv_model').fetchone()[0]:,}"
          f"  conversation_stats {conn.execute('SELECT COUNT(*) FROM conversation_stats').fetchone()[0]:,}"
          f"  derived_state {[tuple(r) for r in conn.execute('SELECT name, dirty, generation FROM derived_state')]}")
    conn.close()

    with TracedCall() as traced:
        run_ingest(db_path=db, adapter_names=["claude_code"],
                   scan_paths=[str(EMPTY_CORPUS)], no_fetch=True)
    traced.result.report("second run (steady state: the cost of every later run)")

    if not args.keep:
        shutil.rmtree(SCRATCH, ignore_errors=True)


# ---------------------------------------------------------------------------
# noop
# ---------------------------------------------------------------------------

def cmd_noop(args: argparse.Namespace) -> None:
    from siftd.api.ingest import run_ingest
    from siftd.storage.sqlite import open_database

    db = scratch_copy("noop")
    # One untimed pass first: the pristine pull has never recorded its derived
    # tier under the current code, and that one-time cost is `upgrade`'s.
    open_database(db).close()
    run_ingest(db_path=db, adapter_names=["claude_code"],
               scan_paths=[str(EMPTY_CORPUS)], no_fetch=True)

    for run in range(args.runs):
        if args.cold:
            drop_page_cache(db)
        with TracedCall() as traced:
            run_ingest(db_path=db, adapter_names=["claude_code"],
                       scan_paths=[str(EMPTY_CORPUS)], no_fetch=True)
        traced.result.report(f"no-op ingest run {run + 1}{' (cold)' if args.cold else ''}")


# ---------------------------------------------------------------------------
# push
# ---------------------------------------------------------------------------

def cmd_push(args: argparse.Namespace) -> None:
    from siftd.api.merge import merge_database
    from siftd.storage.sqlite import open_database

    label = "replace" if args.replace else "new"
    # One shared, warm target across the runs: the first push into a fresh copy is
    # the cold number (what a restart pays), the later ones the steady-state one.
    # Each run pushes a *different* conversation, so every run does real work.
    db = scratch_copy(f"push-{label}")
    open_database(db).close()  # untimed: the steady-state open, not the upgrade
    for run in range(args.runs):
        source = push_slice(args.replace, str(run))
        conn = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
        payload = (
            conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM events").fetchone()[0],
        )
        conn.close()
        with TracedCall() as traced:
            merge_database(db, source)
        cold = " (cold target)" if run == 0 else ""
        traced.result.report(
            f"one push ({label}{cold}): slice {payload[0]} conv / {payload[1]} events "
            f"into {state_size(db)} conversations"
        )


# ---------------------------------------------------------------------------
# servepush — the blocking half of the serve route
# ---------------------------------------------------------------------------

def cmd_servepush(args: argparse.Namespace) -> None:
    """What the HTTP push costs before it can answer, then what it scheduled.

    The route now spools the body, runs this in a worker thread and answers; the
    stats-cache refresh happens after the response. The two are measured apart so
    "how long is the client waiting" and "what does the server still owe" are
    not confused — the second one used to be inside the first.
    """
    from siftd.api.receive import receive_database
    from siftd.api.serve_status import record_push_log
    from siftd.api.stats import schedule_stats_refresh, wait_for_stats_refresh
    from siftd.ids import ulid
    from siftd.storage.sqlite import open_database

    label = "replace" if args.replace else "new"
    db = scratch_copy(f"servepush-{label}")
    open_database(db).close()  # untimed: the steady-state open, not the upgrade
    for run in range(args.runs):
        source = push_slice(args.replace, str(run))
        size_bytes = source.stat().st_size
        push_id = ulid()
        if args.cold:
            drop_page_cache(db)
        with TracedCall() as traced:
            result = receive_database(source, db, user_id="bench", push_id=push_id)
            record_push_log(
                db_path=db, identity="bench", conversations=result["conversations"],
                size_bytes=size_bytes, source_ip="127.0.0.1", push_id=push_id,
            )
            if args.inline_stats:
                # The pre-S6a shape: the sweep inside the response, on the loop.
                from siftd.api.stats import warm_stats_cache

                warm_stats_cache(db)
        cold = " (cold target)" if run == 0 else ""
        if args.cold:
            cold = " (cold io)"
        traced.result.report(
            f"serve push response ({label}{cold}): {result['conversations']} conv / "
            f"{size_bytes / 1e3:.0f} kB into {state_size(db)} conversations"
        )
        with TracedCall() as traced:
            schedule_stats_refresh(db)
            drained = wait_for_stats_refresh(timeout=600)
        traced.result.report(
            "stats refresh scheduled behind it"
            f"{' (already paid inline above)' if args.inline_stats else ''} (drained={drained})"
        )


# ---------------------------------------------------------------------------
# stats — the sweep behind /api/v1/stats and the dashboard
# ---------------------------------------------------------------------------

def cmd_stats(args: argparse.Namespace) -> None:  # noqa: ARG001
    from siftd.api.stats import get_stats, read_stats_cache, refresh_stats_cache

    db = scratch_copy("stats")
    refresh_stats_cache(db)  # warm pass, untimed
    for run in range(2):
        with TracedCall() as traced:
            get_stats(db_path=db)
        traced.result.report(f"get_stats sweep {run + 1} (the uncached read)")

    with TracedCall() as traced:
        refresh_stats_cache(db)
    traced.result.report("refresh_stats_cache (what warm_stats_cache costs a push)")

    with TracedCall() as traced:
        cached = read_stats_cache(db_path=db, require_fresh=True)
    traced.result.report("read_stats_cache(require_fresh=True) — the read-through hit")
    print(f"  served from cache: {cached is not None}")


def state_size(db: Path) -> str:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return f"{conn.execute('SELECT COUNT(*) FROM conversations').fetchone()[0]:,}"
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    up = sub.add_parser("upgrade", help="first write-open + first run on a pristine copy")
    up.add_argument("--keep", action="store_true", help="keep the scratch copy")
    up.set_defaults(func=cmd_upgrade)

    noop = sub.add_parser("noop", help="an ingest run with nothing to read")
    noop.add_argument("--runs", type=int, default=2)
    noop.add_argument("--cold", action="store_true", help="evict the copy's pages before each run")
    noop.set_defaults(func=cmd_noop)

    push = sub.add_parser("push", help="one merge_database push, bucketed")
    push.add_argument("--runs", type=int, default=1)
    push.add_argument("--replace", action="store_true")
    push.set_defaults(func=cmd_push)

    servepush = sub.add_parser("servepush", help="the whole blocking half of an HTTP push")
    servepush.add_argument("--runs", type=int, default=1)
    servepush.add_argument("--replace", action="store_true")
    servepush.add_argument("--cold", action="store_true", help="evict the copy's pages before each run")
    servepush.add_argument(
        "--inline-stats", action="store_true",
        help="also pay the stats sweep inside the response (the pre-S6a shape)",
    )
    servepush.set_defaults(func=cmd_servepush)

    stats = sub.add_parser("stats", help="the get_stats sweep, statement by statement")
    stats.set_defaults(func=cmd_stats)

    args = parser.parse_args(argv)
    anchor_check()
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
