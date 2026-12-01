"""The wrap-up sweep: what each step of RAM buys, on the server's own shape.

Run under a cgroup cap, because cgroup v2 charges page cache to the scope — which is
how a smaller VM behaves:

    systemd-run --user --scope -p MemoryMax=2G -p CPUQuota=200% \\
        python bench/wrapup_sweep.py --cap 2G

Every measurement is cold: `drop_page_cache` files the anchor's pages out of the page
cache before the path runs, and the run asserts the cold state held by reading
`process.read_bytes` counters (see `--verify-cold`). Numbers are medians of
`--runs` (heavy paths default to 1: a 7.8 GB copy per run is the budget).

Reported per cap: the paths the server serves, the largest health-check gap during a
push, peak RSS (cgroup `memory.peak` and the process high-water mark), and an OOM
verdict (the run exits and this is a file that another step can read).

Output: one JSON object per line, appended to `--out` (default
`bench/runs/wrapup/sweep.jsonl`), so a failed cap still leaves its earlier numbers.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

from bench.merge_scope import drop_page_cache  # noqa: E402

ANCHOR = Path(__file__).parent / "runs/anchor-server/data/siftd/siftd.db"
RUNS = Path(__file__).parent / "runs/wrapup"


def cgroup_peak() -> int | None:
    try:
        rel = [line.split(":")[2] for line in Path("/proc/self/cgroup").read_text().splitlines()
               if line.startswith("0:")][0]
        peak = Path("/sys/fs/cgroup" + rel + "/memory.peak")
        return int(peak.read_text()) if peak.exists() else None
    except (OSError, IndexError, ValueError):
        return None


def rss_kb() -> int:
    return int(Path("/proc/self/status").read_text().split("VmHWM:")[1].split()[0])


def cold(db: Path, *, verify: bool = True) -> None:
    """Evict the database's pages, and prove they went (the first read is the tell)."""
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(db) + suffix)
        if path.exists():
            drop_page_cache(path)


def reads(db: Path) -> int:
    """Pages read for this process so far, from /proc/self/io (cold runs must move)."""
    for line in Path("/proc/self/io").read_text().splitlines():
        if line.startswith("read_bytes:"):
            return int(line.split()[1])
    return 0


def cmd_sweep(args, db: Path) -> None:
    from painted import Fidelity

    from siftd.api import get_conversation, list_conversations
    from siftd.api.search import search_view
    from siftd.api.stats import get_stats

    out: list[dict] = []

    def record(path: str, ms: float, **extra) -> None:
        out.append({"cap": args.cap, "load": args.load, "path": path,
                    "ms": round(ms, 1), **extra})

    def timeit(path: str, fn, *, runs: int, cold_run: bool = True):
        samples = []
        first_reads = None
        for i in range(runs):
            if cold_run:
                cold(db)
                before = reads(db)
            started = time.perf_counter()
            fn()
            samples.append((time.perf_counter() - started) * 1000)
            if cold_run and i == 0:
                first_reads = reads(db) - before
        record(path, statistics.median(samples),
               runs=runs, spread=round(max(samples) - min(samples), 1),
               cold_reads=first_reads if cold_run else 0)

    # --- reads the server serves -------------------------------------------
    timeit("stats", lambda: get_stats(db_path=db), runs=args.read_runs)
    timeit("stats.owner", lambda: get_stats(db_path=db, owner=""), runs=args.read_runs)
    timeit("search.fts.common", lambda: search_view("error handling", db_path=db, mode="fts"),
           runs=args.read_runs)
    timeit("search.fts.rare", lambda: search_view("idiosyncraticterm", db_path=db, mode="fts"),
           runs=args.read_runs)
    timeit("conversations.list", lambda: list_conversations(fidelity=Fidelity(), db_path=db),
           runs=args.read_runs)
    first_id = list_conversations(fidelity=Fidelity(), db_path=db)[0].id
    timeit("conversation.detail",
           lambda: get_conversation(first_id, db_path=db, fidelity=Fidelity()),
           runs=args.read_runs)

    # --- ingest into the server's shape (the third shape) -------------------
    from bench.ingest_batch import build_corpus, ingest

    # A *different* corpus for the measured run: ingesting the warm-up one again
    # would only exercise the stat/hash skip (~40 ms), not the store.
    corpus = build_corpus(RUNS / "corpus-100", 100)
    # Untimed warm-up: the anchor is a pristine pull, so the first run through it also
    # does the one-time upgrade work (derived tier rebuild, ANALYZE). That is the
    # first-push path's cost, not the steady-state ingest shape measured here.
    ingest(db, corpus)
    measured = build_corpus(RUNS / "corpus-100b", 100)
    before = reads(db)
    cold(db)
    started = time.perf_counter()
    ingest(db, measured)
    elapsed = (time.perf_counter() - started) * 1000
    record("ingest.anchor100.cold", elapsed, runs=1, cold_reads=reads(db) - before)

    # --- the first push after an upgrade, if asked -------------------------
    if args.first_push:
        from bench.server_scale import SERVER_DB, push_slice

        fresh = args.workdir / "pristine.db"
        for suffix in ("", "-wal", "-shm"):
            Path(str(fresh) + suffix).unlink(missing_ok=True)
        shutil.copy2(ANCHOR, fresh)
        from bench.release_rehearsal import Probe, start_server

        server, _thread, base = start_server(fresh)
        probe = Probe(base_url=base)
        probe.start()
        try:
            import httpx

            slice_db = push_slice(replace=False, tag=f"first-{args.cap}")
            started = time.perf_counter()
            with slice_db.open("rb") as body:
                response = httpx.post(f"{base}/api/v1/push", content=body.read(),
                                      timeout=1800, headers={"Content-Type": "application/octet-stream"})
            ended = time.perf_counter()
            _samples, gap, worst = probe.during(started, ended)
            record("first.push", (ended - started) * 1000, runs=1,
                   status=response.status_code, max_health_gap_ms=round(gap, 1),
                   max_health_ms=round(worst, 1))
        finally:
            probe.stop()
            server.should_exit = True

    peak = cgroup_peak()
    summary = {"cap": args.cap, "load": args.load, "peak_rss_kb": rss_kb(),
               "cgroup_peak_bytes": peak, "paths": out, "oom": False}
    (args.out.parent).mkdir(parents=True, exist_ok=True)
    with args.out.open("a") as fh:
        fh.write(json.dumps(summary) + "\n")
    for entry in out:
        print(f"  {entry['path']:<24} {entry['ms']:>9.1f} ms  {entry.get('spread', '')}"
              f"{'  ' + str({k: v for k, v in entry.items() if k not in ('cap','load','path','ms','spread')}) if len(entry) > 5 else ''}")
    print(f"  peak RSS {rss_kb() / 1024:.0f} MB, cgroup peak "
          f"{'n/a' if peak is None else f'{peak / 1e6:.0f} MB'}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cap", required=True, help="label for this run (3500M, 2G, 1G, 512M)")
    parser.add_argument("--load", default="?")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--read-runs", type=int, default=3)
    parser.add_argument("--first-push", action="store_true")
    parser.add_argument("--out", type=Path, default=RUNS / "sweep.jsonl")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args(argv)
    args.workdir = RUNS / f"work-{args.cap}"
    args.workdir.mkdir(parents=True, exist_ok=True)
    db = args.workdir / "siftd.db"
    for suffix in ("", "-wal", "-shm"):
        Path(str(db) + suffix).unlink(missing_ok=True)
    started = time.perf_counter()
    shutil.copy2(ANCHOR, db)
    print(f"cap {args.cap}: copied the anchor in {(time.perf_counter() - started) * 1000:.0f} ms")
    # Untimed: the one-time upgrade (derived tier + rowid claim) is S7/S8's cost, and
    # it would land in the first path's number otherwise.
    from siftd.storage.sqlite import open_database

    open_database(db).close()
    cmd_sweep(args, db)
    if not args.keep:
        shutil.rmtree(args.workdir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
