"""Does a read-side SQLite pragma actually help siftd's query shapes?

Answers one question per pragma: on a real database, cold page cache, does it
change the wall time or peak RSS of the four shapes siftd's read paths use?

    .venv/bin/python bench/reader_pragmas.py --db <path/to/siftd.db> [--term error]
    .venv/bin/python bench/reader_pragmas.py --db ... --check   # plans + row counts

Each combination runs in a fresh child process and drops the page cache before
its statement, so runs do not warm each other. Timings are never asserted
anywhere: the output is an input to a decision, and the decision (with these
numbers) lives next to the code it concerns.

Why this file exists: a first version of this probe joined an integer rowid to a
ULID and silently matched zero rows, which made a full-scan-per-hit look like an
FTS hydration join and "showed" a 13% win for a larger page cache. `--check`
prints the plan and the row count for every workload so that failure mode cannot
happen quietly again.
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

COMBOS = {
    "defaults": (),
    "cache8": ("PRAGMA cache_size=-8000",),
    "cache64": ("PRAGMA cache_size=-64000",),
    "mmap256": ("PRAGMA mmap_size=268435456",),
    "temp_mem": ("PRAGMA temp_store=MEMORY",),
}

# The shapes: an FTS match joined to its content, a small hydration by id, a bulk
# scan, and the conversations->events rollup. {term} is replaced by --term.
WORK = {
    "fts_join": "SELECT count(*), sum(length(e.content)) FROM content_fts f"
    " JOIN event_content e ON f.event_content_id = e.id WHERE content_fts MATCH '{term}'",
    "hydrate": "WITH hit AS (SELECT event_id FROM content_fts WHERE content_fts MATCH '{term}' LIMIT 25)"
    " SELECT count(*) FROM events ev JOIN event_content ec ON ec.event_id = ev.id"
    " WHERE ev.id IN (SELECT event_id FROM hit)",
    "content_scan": "SELECT count(*), sum(length(content)) FROM event_content",
    "rollup_groupby": "SELECT c.id, count(e.id), sum(coalesce(e.sequence, 0)) FROM conversations c"
    " LEFT JOIN events e ON e.conversation_id = c.id GROUP BY c.id",
}


def _work(term: str) -> dict[str, str]:
    return {name: sql.replace("{term}", term) for name, sql in WORK.items()}


def _uri(db: Path, *, immutable: bool = False) -> str:
    return f"{db.absolute().as_uri()}?mode=ro" + ("&immutable=1" if immutable else "")


def _drop_page_cache(db: Path) -> None:
    fd = os.open(db, os.O_RDONLY)
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


def _check(db: Path, term: str) -> None:
    conn = sqlite3.connect(_uri(db), uri=True)
    try:
        for name, sql in _work(term).items():
            rows = conn.execute(sql).fetchone()
            print(f"{name}: {rows}")
            for plan in conn.execute("EXPLAIN QUERY PLAN " + sql):
                print(f"    {plan[3]}")
    finally:
        conn.close()


def _measure(db: Path, term: str, combo: str, work: str) -> dict[str, float]:
    _drop_page_cache(db)
    conn = sqlite3.connect(_uri(db), uri=True)
    try:
        for pragma in COMBOS[combo]:
            conn.execute(pragma)
        started = time.perf_counter()
        rows = conn.execute(_work(term)[work]).fetchone()
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
    finally:
        conn.close()
    if rows is None or not any(v for v in rows):
        raise SystemExit(f"{work!r} returned nothing ({rows}) - the probe is measuring the wrong thing")
    return {"ms": elapsed_ms, "rss": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)}


def _sweep(db: Path, term: str, runs: int) -> None:
    for work in _work(term):
        print(f"== {work}")
        for combo in COMBOS:
            samples = [
                json.loads(
                    subprocess.run(
                        [sys.executable, __file__, "--db", str(db), "--term", term, "--measure", combo, work],
                        capture_output=True,
                        text=True,
                        check=True,
                    ).stdout
                )
                for _ in range(runs)
            ]
            times = " ".join(f"{s['ms']:8.1f}" for s in samples)
            print(f"  {combo:10s} {times}  rss={max(s['rss'] for s in samples):6.1f}MB")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, help="siftd.db to probe")
    parser.add_argument("--term", default="error", help="FTS term that exists in the corpus")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--check", action="store_true", help="print plans and row counts only")
    parser.add_argument("--measure", nargs=2, metavar=("COMBO", "WORK"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.measure:
        combo, work = args.measure
        print(json.dumps(_measure(args.db, args.term, combo, work)))
        return
    if args.db is None:
        parser.error("--db is required (use an anchor under bench/runs/anchors/)")
    if args.check:
        _check(args.db, args.term)
    else:
        _sweep(args.db, args.term, args.runs)


if __name__ == "__main__":
    main()
