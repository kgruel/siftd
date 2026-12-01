"""Ingest store cost: statements and wall time, by shape (S5).

The audit (T1-4) measured 390,974 `execute` calls and a 4.62 s store for a
2,020-file, 80k-event export, and attributed ~7 statements per event to
`store_conversation`. S6b-S8c changed the store path (scoped FTS insert, delta
rollups, the tool-usage tier), so this re-takes the baseline before anything is
built, and prints the same table afterwards.

Three shapes, because they answer different questions:

* ``one`` — one conversation into a fresh database, warm. The per-conversation
  cost, which is what a live-session replace pays on the server.
* ``hundred`` — 100 transcripts into a fresh database, cold (page cache dropped).
  The audit's shape, scaled down to a corpus that reproduces from a fixture.
* ``anchor`` — 100 transcripts into a *copy of the server anchor*, cold. The
  server's ingest shape: a large database, an existing corpus, and the derived
  tier that has to be maintained.

Statements are counted by tracing every statement of every connection
(`TracedCall`), so a batch's `executemany` count is one statement per call, not
per row — the honest number for "how many round trips".

Usage:
    python bench/ingest_batch.py all [--runs 3]
    python bench/ingest_batch.py one|hundred|anchor [--runs N] [--keep]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
import time
import uuid
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).parent.parent))
from bench.merge_scope import drop_page_cache  # noqa: E402
from bench.server_scale import TracedCall  # noqa: E402

FIXTURE_CORPUS = Path(__file__).parent.parent / "tests/fixtures/v014/corpus"
ANCHOR = Path(__file__).parent / "runs/anchor-server/data/siftd/siftd.db"
SCRATCH = Path(tempfile.gettempdir()) / "siftd-ingest-batch"


def build_corpus(root: Path, files: int) -> Path:
    """`files` transcripts under a claude_code-shaped tree, from the v0.14 corpus.

    Each copy gets fresh session and message ids: ingest skips a file it has already
    recorded by path *and* a conversation it already has by external id, so reusing
    ids would measure a no-op.
    """
    sources = sorted(FIXTURE_CORPUS.rglob("*.jsonl"))
    corpus = root / "projects"
    if corpus.exists():
        return corpus
    for i in range(files):
        src = sources[i % len(sources)]
        tag = uuid.uuid4().hex[:12]
        target = corpus / f"p{i % 5}" / f"sess-{tag}.jsonl"
        target.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        for line in src.read_text().splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            record["sessionId"] = f"sess-{tag}"
            if "uuid" in record:
                record["uuid"] = f"{tag}-{record['uuid']}"
            if record.get("type") == "user" and isinstance(record.get("message"), dict):
                record["message"]["content"] = "work"
            lines.append(json.dumps(record))
        target.write_text("\n".join(lines) + "\n")
    return corpus


def fresh_db(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)
    return path


def ingest(db: Path, corpus: Path, *, adapters=("claude_code",)):
    from siftd.api.ingest import run_ingest

    return run_ingest(db_path=db, adapter_names=list(adapters),
                      scan_paths=[str(corpus)], no_fetch=True)


def cmd_one(args) -> None:
    root = SCRATCH / "one"
    corpus = build_corpus(root, 1)
    for run in range(args.runs):
        db = fresh_db(root / f"one-{run}.db")
        with TracedCall() as traced:
            ingest(db, corpus)
        traced.result.report(f"one conversation, fresh database (run {run + 1})")


def cmd_hundred(args) -> None:
    root = SCRATCH / "hundred"
    corpus = build_corpus(root, 100)
    for run in range(args.runs):
        db = fresh_db(root / f"hundred-{run}.db")
        if args.cold:
            drop_page_cache(db)
        started = time.perf_counter()
        with TracedCall() as traced:
            ingest(db, corpus)
        wall = (time.perf_counter() - started) * 1000
        traced.result.report(f"100 transcripts, fresh database (run {run + 1})")
        print(f"  end to end: {wall:.0f} ms, db {db.stat().st_size:,} B")


def cmd_anchor(args) -> None:
    root = SCRATCH / "anchor"
    corpus = build_corpus(root, 100)
    for run in range(args.runs):
        db = root / f"anchor-{run}.db"
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)
        shutil.copy2(ANCHOR, db)
        # Untimed: the one-time upgrade work (derived tier, rowid claim) is S7/S8's
        # cost, not this slice's, and it would land in the first run's numbers.
        from siftd.storage.sqlite import open_database

        open_database(db).close()
        # One untimed pass, so the measured run is the repeated shape a server sees
        # (its corpus is already ingested; every run after the first re-reads files
        # it has recorded and stores nothing).
        ingest(db, corpus)
        if args.cold:
            drop_page_cache(db)
        started = time.perf_counter()
        with TracedCall() as traced:
            ingest(db, corpus)
        wall = (time.perf_counter() - started) * 1000
        traced.result.report(f"100 transcripts into the server anchor copy (run {run + 1})")
        print(f"  end to end: {wall:.0f} ms, db grew "
              f"{db.stat().st_size - ANCHOR.stat().st_size:,} B")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shape", choices=("one", "hundred", "anchor", "all"))
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--cold", action="store_true", default=True)
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args(argv)
    SCRATCH.mkdir(parents=True, exist_ok=True)
    if os.environ.get("XDG_DATA_HOME") is None:
        print("warning: XDG_DATA_HOME unset — the harness sets its own paths")
    shapes = {"one": cmd_one, "hundred": cmd_hundred, "anchor": cmd_anchor}
    for name in (["one", "hundred", "anchor"] if args.shape == "all" else [args.shape]):
        shapes[name](args)
    if not args.keep:
        shutil.rmtree(SCRATCH / "ingest-tmp", ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
