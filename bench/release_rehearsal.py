"""What a release actually costs the first time it meets a production database.

Three questions, all about the *first* time:

* which one-time costs a server pays when it opens a database written by the
  previous release (schema convergence, the FTS tripwire, the rollup delta's
  baseline, the planner-statistics marker, the stats cache), and
* whether any of them happens on the event loop — a health check polled
  throughout is what makes that visible, because a stall there *is* a stall in
  every other request, and
* what a v2 vector index costs to migrate in place, and what the sidecar adds to
  disk.

The health poller runs for the whole rehearsal, so each step reports the largest
gap in health answers during it. A step at 3 s with a 3 s gap blocked the loop;
3 s with a 30 ms gap paid its cost in a worker thread.

Usage (needs the serve extra):

    /tmp/siftd-serve-venv/bin/python bench/release_rehearsal.py upgrade [--workdir DIR]

It copies ``bench/runs/anchor-server`` (never the anchor itself) and starts a
real uvicorn on the copy. Everything the run creates lands in the workdir.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
sys.path.insert(0, str(BENCH_DIR))
sys.path.insert(0, str(REPO_ROOT / "src"))

from server_scale import SERVER_DB, push_slice  # noqa: E402 — bench-internal

ANCHOR = SERVER_DB


@dataclass
class Sample:
    t: float
    latency_ms: float


@dataclass
class Probe:
    """Polls /api/v1/health on its own thread for the whole rehearsal."""

    base_url: str = ""
    samples: list[Sample] = field(default_factory=list)
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="probe", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            started = time.perf_counter()
            try:
                httpx.get(f"{self.base_url}/api/v1/health", timeout=600)
            except httpx.HTTPError:
                pass
            self.samples.append(Sample(time.perf_counter(), (time.perf_counter() - started) * 1000))
            self._stop.wait(0.025)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=30)

    def during(self, started: float, ended: float) -> tuple[int, float, float]:
        """(samples, max gap between samples in ms, max latency in ms) in a window."""
        inside = [s for s in self.samples if started <= s.t <= ended]
        if not inside:
            return (0, (ended - started) * 1000, 0.0)
        gaps = [
            (b.t - a.t) * 1000 for a, b in zip(inside, inside[1:], strict=False)
        ]
        return (len(inside), max(gaps, default=0.0), max(s.latency_ms for s in inside))


def start_server(db_path: Path):
    import uvicorn

    from siftd.serve.app import create_app

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    app = create_app(db_path=db_path, auth_config=None)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, name="rehearsal-serve", daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base}/api/v1/health", timeout=2).status_code == 200:
                return server, thread, base
        except httpx.HTTPError:
            time.sleep(0.05)
    raise SystemExit("the rehearsal server never became ready")


def files_on_disk(db: Path) -> dict[str, int]:
    out = {}
    for suffix in ("", "-wal", "-shm"):
        path = Path(f"{db}{suffix}")
        if path.exists():
            out[f"siftd.db{suffix}"] = path.stat().st_size
    for extra in ("embeddings.db", "embeddings.vectors.f32", "embeddings.vectors.rows"):
        path = db.parent / extra
        if path.exists():
            out[extra] = path.stat().st_size
    return out


def db_state(db: Path) -> dict:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        out = {"user_version": conn.execute("PRAGMA user_version").fetchone()[0]}
        for table in ("derived_state", "planner_stats"):
            try:
                out[table] = conn.execute(f"SELECT * FROM {table}").fetchall()
            except sqlite3.OperationalError:
                out[table] = None
        out["stat1_tables"] = conn.execute(
            "SELECT count(DISTINCT tbl) FROM sqlite_stat1"
        ).fetchone()[0] if _has_table(conn, "sqlite_stat1") else 0
        out["conversations"] = conn.execute("SELECT count(*) FROM conversations").fetchone()[0]
        return out
    finally:
        conn.close()


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = ?", (name,)
    ).fetchone() is not None


def build_v2_index(db: Path, *, chunks: int, dim: int) -> Path:
    """A schema-v2 embeddings index beside ``db``: no chunk_events, no sidecar.

    Synthetic vectors (fastembed is not installed here), but a real v2 *shape*:
    the migration reads ``source_ids`` JSON and fills the bridge, so the row
    count and the JSON width are what the cost scales with.
    """
    index = db.parent / "embeddings.db"
    if index.exists():
        index.unlink()
    conn = sqlite3.connect(index)
    try:
        conn.executescript("""
            CREATE TABLE chunks (
                id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL,
                chunk_type TEXT NOT NULL, text TEXT NOT NULL, embedding BLOB,
                token_count INTEGER, source_ids TEXT, created_at TEXT NOT NULL
            );
            CREATE INDEX idx_chunks_conversation ON chunks(conversation_id);
            CREATE INDEX idx_chunks_type ON chunks(chunk_type);
            CREATE TABLE index_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE indexed_state (
                conversation_id TEXT PRIMARY KEY, fingerprint TEXT,
                chunk_count INTEGER, indexed_at TEXT
            );
        """)
        import numpy as np

        rng = np.random.default_rng(7)
        blob = rng.standard_normal(dim).astype(np.float32).tobytes()
        rows = [
            (
                f"chunk-{i}",
                f"conv-{i // 23}",
                "exchange",
                f"chunk {i} text with a little prose in it",
                blob,
                40,
                json.dumps([f"ev-{i}-{j}" for j in range(3)]),
                "2024-06-01T00:00:00Z",
            )
            for i in range(chunks)
        ]
        conn.executemany(
            "INSERT INTO chunks (id, conversation_id, chunk_type, text, embedding,"
            " token_count, source_ids, created_at) VALUES (?,?,?,?,?,?,?,?)",
            rows,
        )
        for key, value in (
            ("schema_version", "2"),
            ("backend", "fastembed"),
            ("model", "BAAI/bge-small-en-v1.5"),
            ("dimension", str(dim)),
        ):
            conn.execute(
                "INSERT INTO index_meta (key, value) VALUES (?, ?)", (key, value)
            )
        conn.commit()
    finally:
        conn.close()
    return index


def row(title: str, **fields) -> None:
    body = "  ".join(f"{k}={v}" for k, v in fields.items())
    print(f"{title:<34} {body}", flush=True)


def _aligned(db) -> str:
    """Whether the rowid claim holds: `aligned`, `unproven`, or `n/a`."""
    import sqlite3

    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            rows = dict(conn.execute("SELECT name, dirty FROM derived_state").fetchall())
        finally:
            conn.close()
    except sqlite3.Error:
        return "n/a"
    if "fts_rowids" not in rows:
        return "unproven"
    return "unproven" if rows.get("fts") or rows["fts_rowids"] else "aligned"


def upgrade(args) -> int:
    workdir = Path(args.workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    data = workdir / "data"
    xdg = workdir / "xdg"
    for path in (data, xdg / "cache"):
        path.mkdir(parents=True, exist_ok=True)
    os.environ["XDG_DATA_HOME"] = str(xdg)
    os.environ["XDG_CONFIG_HOME"] = str(xdg / "config")
    os.environ["XDG_CACHE_HOME"] = str(xdg / "cache")

    db = data / "siftd.db"
    if db.exists():
        # Every step below writes: a workdir left over from a previous run is a
        # database that has already been upgraded, pushed to and analyzed, so
        # "first write" would be measuring the second one. (That is exactly how a
        # stale /tmp copy once produced a plausible, wrong rehearsal.)
        raise SystemExit(
            f"{db} already exists — this rehearsal mutates its copy, so reusing it "
            f"measures a database that is already upgraded.\n  rm -rf {workdir} && rerun"
        )
    started = time.perf_counter()
    shutil.copy2(ANCHOR, db)
    row("copy the server anchor", ms=f"{(time.perf_counter() - started) * 1000:.0f}",
        bytes=f"{db.stat().st_size:,}")

    pristine = db_state(db)
    row("anchor state", **{k: v for k, v in pristine.items() if k != "stat1_tables"},
        stat1_tables=pristine["stat1_tables"])
    before_disk = files_on_disk(db)

    server, _thread, base = start_server(db)
    probe = Probe(base_url=base)
    probe.start()
    try:
        for label, path in (
            ("first /api/v1/health", "/api/v1/health"),
            ("first /api/v1/conversations", "/api/v1/conversations?limit=20"),
            ("first /api/v1/stats", "/api/v1/stats"),
            ("first /dashboard", "/dashboard"),
            ("second /api/v1/stats", "/api/v1/stats"),
        ):
            started = time.perf_counter()
            response = httpx.get(f"{base}{path}", timeout=600, follow_redirects=True)
            ended = time.perf_counter()
            samples, gap, worst = probe.during(started, ended)
            row(label, ms=f"{(ended - started) * 1000:.0f}",
                status=response.status_code, health_samples=samples,
                max_health_gap_ms=f"{gap:.0f}", max_health_ms=f"{worst:.0f}",
                disk=",".join(f"{k}+{v:,}" for k, v in files_on_disk(db).items()
                              if before_disk.get(k) != v))

        # Reads-as-writes, before any push. Each of these reaches a *write* open on
        # the server today (search-log capture, clicked-signal capture, doctor), so
        # a one-time Θ(corpus) migration parked on the open path would land here: in
        # a web search, holding the write lock. They must stay fast; the maintenance
        # path (push/ingest) is where the realignment is allowed to cost seconds.
        from siftd.api import run_checks
        from siftd.api.search import search_view as _search

        started = time.perf_counter()
        _search_probe = None
        try:
            _search_probe = _search("error handling", db_path=db, mode="fts")
            row("first search (write-open path)", ms=f"{(time.perf_counter() - started) * 1000:.0f}",
                results=len(getattr(_search_probe, "results", []) or []),
                aligned=_aligned(db))
        except Exception as exc:  # the route, not this script, is under test
            row("first search (write-open path)", error=type(exc).__name__, aligned=_aligned(db))

        started = time.perf_counter()
        try:
            from painted import Fidelity

            from siftd.api.conversations import get_conversation

            first = _search_probe.results[0]["conversation_id"] if _search_probe and _search_probe.results else None
            if first:
                get_conversation(first, db_path=db, fidelity=Fidelity())
            row("first click-through (write-open path)",
                ms=f"{(time.perf_counter() - started) * 1000:.0f}", aligned=_aligned(db))
        except Exception as exc:
            row("first click-through (write-open path)", error=type(exc).__name__,
                aligned=_aligned(db))

        started = time.perf_counter()
        try:
            run_checks(db_path=db)
            row("first doctor (write-open path)", ms=f"{(time.perf_counter() - started) * 1000:.0f}",
                aligned=_aligned(db))
        except Exception as exc:
            row("first doctor (write-open path)", error=type(exc).__name__, aligned=_aligned(db))

        for i, (label, replace) in enumerate((("first push", False), ("second push", True))):
            slice_db = push_slice(replace=replace, tag=f"rehearsal-{i}")
            started = time.perf_counter()
            with slice_db.open("rb") as body:
                response = httpx.post(
                    f"{base}/api/v1/push", content=body.read(), timeout=1800,
                    headers={"Content-Type": "application/octet-stream"},
                )
            ended = time.perf_counter()
            samples, gap, worst = probe.during(started, ended)
            row(label, ms=f"{(ended - started) * 1000:.0f}", status=response.status_code,
                body=response.text[:120], health_samples=samples,
                max_health_gap_ms=f"{gap:.0f}", max_health_ms=f"{worst:.0f}")

        # Let the scheduled refresh land, then show that reads are cheap again.
        from siftd.api.stats import wait_for_stats_refresh

        started = time.perf_counter()
        drained = wait_for_stats_refresh(timeout=120)
        row("scheduled stats refresh", drained=drained,
            ms=f"{(time.perf_counter() - started) * 1000:.0f}")
        started = time.perf_counter()
        httpx.get(f"{base}/api/v1/stats", timeout=600)
        row("cached /api/v1/stats", ms=f"{(time.perf_counter() - started) * 1000:.1f}")
    finally:
        probe.stop()

    after = db_state(db)
    row("after", user_version=after["user_version"],
        conversations=after["conversations"],
        derived_state=after["derived_state"], planner_stats=after["planner_stats"],
        stat1_tables=after["stat1_tables"])
    after_disk = files_on_disk(db)
    for name in sorted(set(before_disk) | set(after_disk)):
        delta = after_disk.get(name, 0) - before_disk.get(name, 0)
        if delta:
            row(f"disk {name}", delta=f"{delta:,}")

    if args.v2_chunks:
        index = build_v2_index(db, chunks=args.v2_chunks, dim=args.v2_dim)
        row("v2 index built", chunks=args.v2_chunks, dim=args.v2_dim,
            bytes=f"{index.stat().st_size:,}")

        # A search on a v2 index does not migrate it (the read path cannot
        # write): it raises with the remedy. `siftd embed` then upgrades in
        # place — same function, same call, measured here directly because
        # fastembed is not installed in this environment.
        from siftd.embeddings.indexer import SCHEMA_VERSION
        from siftd.storage.embeddings import (
            IndexCompatError,
            _EmbeddingCache,
            migrate_schema,
            open_embeddings_db,
            validate_index_compat,
        )

        conn = open_embeddings_db(index)
        try:
            started = time.perf_counter()
            try:
                validate_index_compat(conn, "fastembed", "BAAI/bge-small-en-v1.5", 384,
                                      SCHEMA_VERSION)
                outcome = "accepted (no upgrade needed)"
            except IndexCompatError as exc:
                outcome = f"IndexCompatError in {(time.perf_counter() - started) * 1000:.0f} ms"
                first_line = str(exc).splitlines()[0]
            row("first search on a v2 index", outcome=outcome, message=locals().get("first_line", ""))

            started = time.perf_counter()
            upgrade = migrate_schema(conn, current=SCHEMA_VERSION)
            row("'siftd embed' in-place upgrade", upgrade=upgrade,
                ms=f"{(time.perf_counter() - started) * 1000:.0f}",
                bridge_rows=conn.execute("SELECT count(*) FROM chunk_events").fetchone()[0])

            started = time.perf_counter()
            validate_index_compat(conn, "fastembed", "BAAI/bge-small-en-v1.5", 384, SCHEMA_VERSION)
            row("search after the upgrade", ms=f"{(time.perf_counter() - started) * 1000:.1f}",
                outcome="accepted")

            started = time.perf_counter()
            _EmbeddingCache().load(conn, str(index))
            row("first vector load (sidecar)", ms=f"{(time.perf_counter() - started) * 1000:.0f}")
        finally:
            conn.close()
        for name in sorted(files_on_disk(db)):
            if name.startswith("embeddings"):
                row(f"disk {name}", bytes=f"{files_on_disk(db)[name]:,}")

    server.should_exit = True
    return 0


def silence_access_logs() -> None:
    """uvicorn + httpx log every request at INFO; a health poll is 40/s."""
    import logging

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.error").setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    up = sub.add_parser("upgrade", help="one-time costs of opening a previous release's database")
    up.add_argument("--workdir", default="/tmp/siftd-release-rehearsal")
    up.add_argument("--v2-chunks", type=int, default=20_000,
                    help="build a v2 vector index of this many chunks and migrate it (0 = skip)")
    up.add_argument("--v2-dim", type=int, default=384)
    args = parser.parse_args(argv)
    silence_access_logs()
    if args.command == "upgrade":
        return upgrade(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
