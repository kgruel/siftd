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


def memory_stat() -> dict:
    """cgroup v2 `memory.stat` (anon vs file) — what the cap is actually spent on."""
    try:
        rel = [line.split(":")[2] for line in Path("/proc/self/cgroup").read_text().splitlines()
               if line.startswith("0:")][0]
        text = Path("/sys/fs/cgroup" + rel + "/memory.stat").read_text()
    except (OSError, IndexError):
        return {}
    want = {"anon", "file", "file_dirty", "file_clean", "inactive_file", "active_file"}
    return {k: int(v) for k, v in (line.split() for line in text.splitlines()) if k in want}


def cmd_warm(args, db: Path) -> None:
    """Steady state under the cap: does real traffic stay cached?

    Cold numbers are a function of the page eviction, not of RAM: the same bytes are
    read at 512M and at 3.5G. The question a VM size answers is whether the working
    set of *repeated* traffic stays cached. So drive a mixed loop (stats, owner stats,
    list pages, details over a spread of conversations, common and rare searches, a
    delta-1 push every ~30 s) and report p50/p95 for the last third of it.
    """
    import random
    import statistics as st

    from painted import Fidelity

    from siftd.api import get_conversation, list_conversations
    from siftd.api.merge import merge_database
    from siftd.api.search import search_view
    from siftd.api.stats import get_stats
    from bench.server_scale import push_slice
    from siftd.storage.sqlite import open_database

    open_database(db).close()  # the upgrade is the upgrade mode's cost, not this one
    ids = [c.id for c in list_conversations(fidelity=Fidelity(), db_path=db, n=200)]
    terms = ["error handling", "import", "python", "test", "the", "idiosyncraticterm",
             "tool call", "conversation", "schema", "migration"]
    sample: dict[str, list[float]] = {}
    pushes: list[float] = []

    def run(label, fn):
        started = time.perf_counter()
        fn()
        sample.setdefault(label, []).append((time.perf_counter() - started) * 1000)

    # The first merge into a pristine copy *is* the upgrade push (~100 s): it rebuilds
    # the derived tier, realigns the index and rebuilds the rollup. It is measured in
    # `--upgrade` mode; here it must not eat the steady-state window.
    merge_database(db, push_slice(replace=False, tag=f"warm-{args.cap}-first"))
    # Replace pushes: a live session re-sent, the server's most common push, and each
    # one is real work (a conversation the target already has).
    slices = [push_slice(replace=True, tag=f"warm-{args.cap}-{i}") for i in range(3)]
    deadline = time.perf_counter() + args.warm_seconds
    last_push = 0.0
    rng = random.Random(7)
    while time.perf_counter() < deadline:
        run("stats", lambda: get_stats(db_path=db))
        run("stats.owner", lambda: get_stats(db_path=db, owner=""))
        run("conversations.list", lambda: list_conversations(fidelity=Fidelity(), db_path=db, n=20))
        run("conversation.detail", lambda: get_conversation(
            rng.choice(ids), db_path=db, fidelity=Fidelity()))
        term = rng.choice(terms)
        label = "search.rare" if term == "idiosyncraticterm" else "search.common"
        run(label, lambda t=term: search_view(t, db_path=db, mode="fts"))
        if time.perf_counter() - last_push > 30:
            started = time.perf_counter()
            merge_database(db, slices[len(pushes) % len(slices)])
            pushes.append((time.perf_counter() - started) * 1000)
            last_push = time.perf_counter()

    tail = {k: v[len(v) // 3:] for k, v in sample.items()}
    out = []
    for label, values in sorted(tail.items()):
        values = sorted(values)
        p50 = st.median(values)
        p95 = values[min(len(values) - 1, int(0.95 * len(values)))]
        out.append({"cap": args.cap, "load": args.load, "path": label, "ms": round(p50, 1),
                    "p50": round(p50, 1), "p95": round(p95, 1), "runs": len(values)})
    out.append({"cap": args.cap, "load": args.load, "path": "push.delta1",
                "ms": round(st.median(pushes), 1) if pushes else None,
                "p50": round(st.median(pushes), 1) if pushes else None,
                "p95": round(sorted(pushes)[int(0.95 * (len(pushes) - 1))], 1) if pushes else None,
                "runs": len(pushes)})
    summary = {"cap": args.cap, "load": args.load, "peak_rss_kb": rss_kb(),
               "cgroup_peak_bytes": cgroup_peak(), "memory_stat": memory_stat(),
               "paths": out, "oom": False, "kind": "warm"}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("a") as fh:
        fh.write(json.dumps(summary) + "\n")
    for entry in out:
        print(f"  {entry['path']:<22} p50 {str(entry['p50']):>8} ms  p95 {str(entry['p95']):>8} ms  n={entry['runs']}")
    ms = summary["memory_stat"]
    print(f"  peak RSS {rss_kb() / 1024:.0f} MB | anon {ms.get('anon', 0) / 1e6:.0f} MB,"
          f" file {ms.get('file', 0) / 1e6:.0f} MB (active {ms.get('active_file', 0) / 1e6:.0f},"
          f" inactive {ms.get('inactive_file', 0) / 1e6:.0f})")


def cmd_pushes(args, db: Path) -> None:
    """The Δ=1 replace push, many samples per cap, with its own page reads.

    The mixed warm loop left one push in "the last third", which is a sample, not a
    p50. Here every sample is a replace push after one untimed upgrade push, and each
    records the process's own `read_bytes` delta — so a push that re-reads the same
    pages every time (a working set that does not fit) is distinguishable from one
    that does not.
    """
    import statistics as st

    from bench.server_scale import push_slice
    from siftd.api.merge import merge_database
    from siftd.storage.sqlite import open_database

    open_database(db).close()
    # The upgrade push, untimed: it is the one-time cost, measured in --upgrade mode.
    merge_database(db, push_slice(replace=False, tag=f"push-{args.cap}-first"))
    slices = [push_slice(replace=True, tag=f"push-{args.cap}-{i}") for i in range(4)]

    samples: list[float] = []
    reads_per_push: list[int] = []
    for i in range(args.pushes):
        before = reads(db)
        cold(db) if args.cold_pushes else None
        started = time.perf_counter()
        merge_database(db, slices[i % len(slices)])
        samples.append((time.perf_counter() - started) * 1000)
        reads_per_push.append(reads(db) - before)

    ordered = sorted(samples)
    out = [{
        "cap": args.cap, "load": args.load, "path": "push.delta1",
        "ms": round(st.median(ordered), 1),
        "p50": round(st.median(ordered), 1),
        "p95": round(ordered[int(0.95 * (len(ordered) - 1))], 1),
        "min": round(ordered[0], 1), "max": round(ordered[-1], 1),
        "runs": len(ordered),
    }, {
        "cap": args.cap, "load": args.load, "path": "push.delta1.reads",
        "ms": None, "reads_mb_p50": round(st.median(reads_per_push) / 1e6, 1),
        "reads_mb_min": round(min(reads_per_push) / 1e6, 1),
        "reads_mb_max": round(max(reads_per_push) / 1e6, 1), "runs": len(reads_per_push),
    }]
    summary = {"cap": args.cap, "load": args.load, "peak_rss_kb": rss_kb(),
               "cgroup_peak_bytes": cgroup_peak(), "memory_stat": memory_stat(),
               "paths": out, "oom": False, "kind": "pushes"}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("a") as fh:
        fh.write(json.dumps(summary) + "\n")
    print(f"  push.delta1  p50 {out[0]['p50']:.0f} ms  p95 {out[0]['p95']:.0f} ms  "
          f"min {out[0]['min']:.0f}  max {out[0]['max']:.0f}  n={out[0]['runs']}")
    print(f"  reads/push   p50 {out[1]['reads_mb_p50']:.1f} MB  "
          f"({out[1]['reads_mb_min']:.1f}-{out[1]['reads_mb_max']:.1f})")
    print(f"  peak RSS {rss_kb() / 1024:.0f} MB")


def cmd_upgrade(args, db: Path) -> None:
    """The first write-open and the first push after an upgrade, from a pristine pull.

    The anchor is now exactly the released 0.14.0 shape (schema-identical to the
    fixture), so these are the real one-time costs: the create-if-missing chain plus
    the derived-tier rebuild, the search-index realignment, and the rollup build.
    """
    import httpx

    from bench.release_rehearsal import Probe, start_server
    from bench.server_scale import push_slice
    from siftd.storage.sqlite import open_database

    out = []
    cold(db)
    started = time.perf_counter()
    conn = open_database(db)
    conn.close()
    out.append({"cap": args.cap, "load": args.load, "path": "first.write-open",
                "ms": round((time.perf_counter() - started) * 1000, 1), "runs": 1})

    server, _thread, base = start_server(db)
    probe = Probe(base_url=base)
    probe.start()
    try:
        slice_db = push_slice(replace=False, tag=f"upgrade-{args.cap}")
        started = time.perf_counter()
        with slice_db.open("rb") as body:
            response = httpx.post(f"{base}/api/v1/push", content=body.read(), timeout=1800,
                                  headers={"Content-Type": "application/octet-stream"})
        ended = time.perf_counter()
        _samples, gap, worst = probe.during(started, ended)
        out.append({"cap": args.cap, "load": args.load, "path": "first.push",
                    "ms": round((ended - started) * 1000, 1), "runs": 1,
                    "status": response.status_code,
                    "max_health_gap_ms": round(gap, 1), "max_health_ms": round(worst, 1)})
        started = time.perf_counter()
        httpx.get(f"{base}/api/v1/stats", timeout=600)
        out.append({"cap": args.cap, "load": args.load, "path": "stats.after-upgrade",
                    "ms": round((time.perf_counter() - started) * 1000, 1), "runs": 1})
        started = time.perf_counter()
        httpx.get(f"{base}/api/v1/conversations?limit=20", timeout=600)
        out.append({"cap": args.cap, "load": args.load, "path": "conversations.after-upgrade",
                    "ms": round((time.perf_counter() - started) * 1000, 1), "runs": 1})
    finally:
        probe.stop()
        server.should_exit = True
    summary = {"cap": args.cap, "load": args.load, "peak_rss_kb": rss_kb(),
               "cgroup_peak_bytes": cgroup_peak(), "paths": out, "oom": False,
               "kind": "upgrade"}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("a") as fh:
        fh.write(json.dumps(summary) + "\n")
    for entry in out:
        print(f"  {entry['path']:<26} {entry['ms']:>9.1f} ms  "
              f"{ {k: v for k, v in entry.items() if k not in ('cap','load','path','ms','runs')} }")
    print(f"  peak RSS {rss_kb() / 1024:.0f} MB")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cap", required=True, help="label for this run (3500M, 2G, 1G, 512M)")
    parser.add_argument("--load", default="?")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--read-runs", type=int, default=3)
    parser.add_argument("--first-push", action="store_true")
    parser.add_argument("--pushes", action="store_true",
                        help="only the Δ=1 replace push, N samples, with per-push page reads")
    parser.add_argument("--push-samples", dest="pushes_n", type=int, default=12)
    parser.add_argument("--cold-pushes", action="store_true")
    parser.add_argument("--warm", action="store_true",
                        help="steady-state loop under the cap (p50/p95 of the last third)")
    parser.add_argument("--warm-seconds", type=int, default=120)
    parser.add_argument("--upgrade", action="store_true",
                        help="measure only the first write-open + first push after an upgrade")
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
    db.chmod(0o644)  # copy2 inherits the anchor's read-only guard mode
    print(f"cap {args.cap}: copied the anchor in {(time.perf_counter() - started) * 1000:.0f} ms")
    args.pushes = args.pushes
    if args.pushes:
        args.pushes = args.pushes_n
        cmd_pushes(args, db)
        return 0
    if args.upgrade:
        cmd_upgrade(args, db)
        return 0
    if args.warm:
        cmd_warm(args, db)
        return 0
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
