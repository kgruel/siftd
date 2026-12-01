#!/usr/bin/env python3
"""Latency / memory / statement-count harness for siftd's heavy paths.

Companion to the search-quality bench (`bench/README.md`): this measures *cost*,
never ranking. It exists so the complexity audit's numbers
(`docs/dev/perf-audit-2026-11-29.md`) can be re-measured against the shipped code
after every slice instead of living in someone's `/tmp`.

Design
------
* Every scenario runs in a **fresh child process** (`--scenario NAME`), so wall
  time includes a cold import and `ru_maxrss` is that scenario's peak, not a
  high-water mark shared with earlier scenarios.
* Anchors are ordinary XDG data directories under `bench/runs/anchors/`, built
  once and reused:
    - `a`       — a copy of the real `~/.local/share/siftd` DBs (skipped if absent)
    - `b`       — synthetic main DB (built by *really ingesting* a seeded corpus)
                  plus a synthetic embeddings DB grown at `--chunks`/`--dim`
    - `b-power` — the vector anchor for `--chunks`/`--dim` (default 200k x 1536
                  at `--scale power`, else 20k x 384)
* CLI scenarios run the real binary with isolated `XDG_DATA_HOME` /
  `XDG_CONFIG_HOME` and `SIFTD_EMBED_BACKEND=off`, so no user config is read and
  nothing can egress.
* `--count-statements` attaches a trace callback to every connection the
  scenario opens (via a `sqlite3.connect` shim). Statement counts are
  deterministic; wall times are not — do not assert on timings in CI.

Usage
-----
    ./dev perf                     # real DB (if present) + small synthetic anchors
    ./dev perf --list
    ./dev perf --only 'vector.*'
    ./dev perf --scale power --rebuild --json bench/runs/perf-baseline.json
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import resource
import shutil
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
RUNS_DIR = BENCH_DIR / "runs"
ANCHORS_DIR = RUNS_DIR / "anchors"
#: A mutable copy of the power anchor's embeddings DB, for the scenarios that
#: need to write (a growing conversation, its sidecar refresh).
GROWTH_DIR = RUNS_DIR / "scratch" / "vector-growth"
CORPUS_ROOT = RUNS_DIR / "corpora"
CONFIG_DIR = RUNS_DIR / "config"

sys.path.insert(0, str(REPO_ROOT / "src"))


# ---------------------------------------------------------------------------
# Scenario registry
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Scenario:
    name: str
    anchor: str  # "a" | "b" | "b-power"
    doc: str


SCENARIOS: tuple[Scenario, ...] = (
    Scenario("import", "a", "cold import of siftd.cli (the console-script entry)"),
    Scenario("query.list", "a", "list_conversations(n=20)"),
    Scenario("query.list.cli", "a", "`siftd query -n 20` end to end"),
    Scenario("show.detail", "a", "get_conversation() for the newest id"),
    Scenario("show.cli", "a", "`siftd show <id>` end to end"),
    Scenario("stats", "a", "get_stats() sweep"),
    Scenario("search.fts", "a", "search_view(mode=fts, n=10)"),
    Scenario("search.fts.cli", "a", "`siftd search --mode fts` end to end"),
    Scenario("search.hybrid", "a", "search_view(mode=hybrid, stub backend)"),
    Scenario("sql.list", "b", "list_conversations(n=20) on synthetic main DB"),
    Scenario("sql.stats", "b", "get_stats() on synthetic main DB"),
    Scenario("sql.top_tools", "b", "fetch_top_tools() on synthetic main DB"),
    Scenario("ingest.cold", "b", "ingest the seeded corpus into a fresh DB"),
    Scenario("ingest.noop", "b", "re-ingest the seeded corpus (no changes)"),
    Scenario("vector.load", "b-power", "_EmbeddingCache.load() (mmap sidecar)"),
    Scenario("vector.load.stream", "b-power", "_EmbeddingCache.load() (SQLite stream)"),
    Scenario("vector.scan", "b-power", "search_similar(limit=10)"),
    Scenario("vector.scan.pool", "b-power", "search_similar(limit=200)"),
    Scenario("vector.scan.filtered", "b-power", "search_similar(limit=10, 5% of conversations)"),
    Scenario("vector.scan.excluding", "b-power",
             "search_similar(limit=10, all but 1% of conversations: the default scope)"),
    Scenario("vector.bridge", "b-power", "chunks_for_events(300 event ids)"),
    Scenario("vector.sidecar.growth", "b-power",
             "refresh() after one conversation grew (append + tombstones)"),
    Scenario("vector.load.after_growth", "b-power",
             "_EmbeddingCache.load() after that growth (mmap over dead rows)"),
    # The production shape. `server` is a local pull of siftd.gruel.network's
    # database (21k conversations, 1.8M events, 7.8 GB); the anchor is read-only,
    # so every scenario that writes works on a copy. These run the same bodies as
    # their small-anchor twins, at real scale — the sizes where JSON parsing,
    # Python loops and per-push fixed costs stop being invisible.
    Scenario("server.query.list", "server", "list_conversations(n=20) on the production copy"),
    Scenario("server.query.list.cli", "server", "`siftd query -n 20` end to end"),
    Scenario("server.show.detail", "server", "get_conversation() for the newest id"),
    Scenario("server.show.cli", "server", "`siftd show <id>` end to end"),
    Scenario("server.stats", "server", "get_stats() sweep (the audit's sql.stats)"),
    Scenario("server.search.fts", "server", "search_view(mode=fts, n=10)"),
    Scenario("server.search.fts.cli", "server", "`siftd search --mode fts` end to end"),
    Scenario("server.ingest.noop", "server", "ingest a copy with nothing to read"),
    Scenario("server.ingest.one", "server", "ingest one new conversation into a copy"),
    # A push is measured by `bench/server_scale.py push`, not here: this runner
    # repeats one prepared operation, and a second merge of the same slice into
    # the same target is a no-op that measures nothing.
)

#: Production-shape twins of an existing scenario: (body, anchor). `prepare` swaps
#: the anchor's databases in and runs the body unchanged, so the two cannot drift.
SERVER_ALIASES: dict[str, tuple[str, str]] = {
    "server.query.list": ("query.list", "server"),
    "server.query.list.cli": ("query.list.cli", "server"),
    "server.show.detail": ("show.detail", "server"),
    "server.show.cli": ("show.cli", "server"),
    "server.stats": ("stats", "server"),
    "server.search.fts": ("search.fts", "server"),
    "server.search.fts.cli": ("search.fts.cli", "server"),
    "server.ingest.noop": ("ingest.noop", "server"),
}


# ---------------------------------------------------------------------------
# Anchor paths and environment
# ---------------------------------------------------------------------------

def anchor_root(anchor: str) -> Path:
    """The anchor's directory (synthetic anchors only; see `anchor_data_home`)."""
    return ANCHORS_DIR / anchor


def anchor_data_home(anchor: str) -> Path:
    """The anchor's XDG data root. The server copy keeps the production layout.

    Handing this to a child as ``XDG_DATA_HOME`` means *whatever the child writes
    lands in the anchor*. That is how this database got mutated in place: a CLI
    scenario ran a ``search`` whose capture path write-opened, and the upgrade chain
    bootstrapped ``derived_state``, the FTS-dirty triggers and the S7 columns into
    the production pull. So the writer must not be pointed at it at all — see
    ``read_only_env`` for scenarios that only read, and ``assert_anchor_pristine``.
    """
    if anchor == "server":
        return RUNS_DIR / "anchor-server" / "data"
    return anchor_root(anchor)


#: What a pristine server pull looks like, in the terms the upgrade chain would
#: change. Re-recorded by ``bench/anchor_restore.py prove`` after a restore.
ANCHOR_FINGERPRINT = RUNS_DIR / "anchor-server" / "fingerprint.json"


def anchor_schema(path: Path) -> dict:
    """The schema facts an accidental write-open would change; cheap (no table scan)."""
    import sqlite3

    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {
            "user_version": conn.execute("PRAGMA user_version").fetchone()[0],
            "objects": sorted(
                f"{kind}:{name}"
                for kind, name in conn.execute("SELECT type, name FROM sqlite_master")
            ),
            "conversation_stats": [
                row[1] for row in conn.execute("PRAGMA table_info(conversation_stats)")
            ],
            "size": path.stat().st_size,
        }
    finally:
        conn.close()


def assert_anchor_pristine(anchor: str = "server") -> None:
    """Refuse to run anything that could write through the production pull.

    A read-only scenario cannot corrupt it, but the CLI scenarios pass this path as
    ``XDG_DATA_HOME`` and the application decides on its own whether to write. So the
    guard is on the *schema*: if the anchor no longer matches the recorded
    fingerprint, the harness stops instead of quietly measuring a database that has
    already paid for the upgrade it is supposed to be measuring.
    """
    import json

    db = anchor_db(anchor)
    if not db.exists():
        raise SystemExit(f"no anchor at {db} — see docs/dev/perf-campaign-state.md")
    if not ANCHOR_FINGERPRINT.exists():
        raise SystemExit(
            f"{ANCHOR_FINGERPRINT} is missing: record it with `python bench/anchor_restore.py prove`"
        )
    want = json.loads(ANCHOR_FINGERPRINT.read_text())
    have = anchor_schema(db)
    drift = {k: (want.get(k), have.get(k)) for k in want if want.get(k) != have.get(k)}
    if drift:
        changed = sorted(
            set(have["objects"]) ^ set(want["objects"])
        )
        raise SystemExit(
            "refusing to run: the anchor's schema no longer matches its fingerprint, so "
            "it has already paid for an upgrade it is meant to measure.\n"
            f"  drift: {', '.join(drift)}\n"
            + (f"  object changes: {changed[:8]}\n" if changed else "")
            + "  every scenario must run on a copy (see bench/anchor_restore.py --force)."
        )


def anchor_config_home(anchor: str) -> Path:
    if anchor == "server":
        return RUNS_DIR / "anchor-server" / "config"
    return CONFIG_DIR


def anchor_db(anchor: str) -> Path:
    return anchor_data_home(anchor) / "siftd" / "siftd.db"


def anchor_embed_db(anchor: str) -> Path:
    return anchor_data_home(anchor) / "siftd" / "embeddings.db"


def scenario_data_home(anchor: str) -> Path:
    """Where a scenario child may write: never the anchor itself.

    The real binary decides for itself whether to write, so pointing it at the anchor
    is how the production pull got upgraded in place. For the server anchor the child
    gets a copy, refreshed when the anchor's size or mtime moves (one 7.8 GB copy per
    harness invocation, not per scenario).
    """
    if anchor != "server":
        return anchor_data_home(anchor)
    assert_anchor_pristine(anchor)
    src = anchor_data_home(anchor)
    dest = RUNS_DIR / "scratch" / "anchor-server-copy" / "data"
    stamp = RUNS_DIR / "scratch" / "anchor-server-copy" / "stamp"
    db = src / "siftd" / "siftd.db"
    want = f"{db.stat().st_size}:{db.stat().st_mtime_ns}"
    if stamp.exists() and stamp.read_text().strip() == want:
        return dest
    import shutil

    if dest.exists():
        shutil.rmtree(dest)
    (dest / "siftd").mkdir(parents=True)
    for name in ("siftd.db", "embeddings.db"):
        source = src / "siftd" / name
        if source.exists():
            shutil.copy2(source, dest / "siftd" / name)
            (dest / "siftd" / name).chmod(0o644)
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(want + "\n")
    return dest


def isolated_env(anchor: str) -> dict[str, str]:
    """Environment for a child process pinned to one anchor, config-free.

    A scenario child runs the real binary, and the binary decides for itself whether
    to write (a logged search did, and upgraded the production pull in place). So the
    child gets a *copy* of the anchor's data dir unless the anchor is synthetic and
    disposable; there is no environment variable that makes siftd read-only.
    """
    data = scenario_data_home(anchor)
    config = anchor_config_home(anchor)
    config.mkdir(parents=True, exist_ok=True)
    return {
        **os.environ,
        "XDG_DATA_HOME": str(data),
        "XDG_CONFIG_HOME": str(config),
        "SIFTD_EMBED_BACKEND": "off",
        "NO_COLOR": "1",
    }


def child_env() -> dict[str, str]:
    """Environment for in-process scenario children: no user config, no backend."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    return {
        **os.environ,
        "XDG_CONFIG_HOME": str(CONFIG_DIR),
        "SIFTD_EMBED_BACKEND": "off",
    }


def now() -> float:
    return time.perf_counter()


def peak_rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def children_peak_rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024


class StatementCounter:
    """Count every SQL statement any connection opened inside the block executes."""

    def __init__(self) -> None:
        self.count = 0
        self._orig_connect = sqlite3.connect

    def __enter__(self) -> StatementCounter:
        shim = self

        def connect(*args, **kwargs):  # type: ignore[no-untyped-def]
            conn = shim._orig_connect(*args, **kwargs)
            conn.set_trace_callback(shim._tick)
            return conn

        sqlite3.connect = connect  # type: ignore[assignment]
        return self

    def __exit__(self, *exc: object) -> None:
        sqlite3.connect = self._orig_connect  # type: ignore[assignment]

    def _tick(self, _sql: str) -> None:
        self.count += 1


# ---------------------------------------------------------------------------
# Anchor construction
# ---------------------------------------------------------------------------

def real_data_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", "~/.local/share")).expanduser() / "siftd"


def build_anchor_a(*, rebuild: bool) -> bool:
    """Copy the real DBs into an isolated XDG root. False when no real DB."""
    db = anchor_db("a")
    if db.exists() and not rebuild:
        return True
    src = real_data_dir()
    if not (src / "siftd.db").exists():
        return False
    if rebuild and anchor_root("a").exists():
        shutil.rmtree(anchor_root("a"))
    dest = anchor_root("a") / "siftd"
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("siftd.db", "embeddings.db"):
        if (src / name).exists():
            shutil.copy2(src / name, dest / name)
    print(f"  anchor a: copied {src} -> {dest}", file=sys.stderr)
    return True


#: One Claude Code session file, for the server-scale scenarios: an ingest source
#: and the push slice's payload. Deterministic, so a rerun pushes the same bytes.
_ONE_SESSION_ID = "sess-bench-one"


def server_ingest_source(args: argparse.Namespace, session_id: str = "") -> Path:
    """A one-file corpus (a Claude Code *directory*) the server has never ingested.

    Returns the directory, not the file: `discover_files` globs each location, so
    a file path finds nothing and the "ingest one conversation" scenario would
    measure an empty scan.
    """
    session_id = session_id or _ONE_SESSION_ID
    corpus = RUNS_DIR / "scratch" / f"one-session-{session_id}"
    target = corpus / "projects" / "p0"
    path = target / f"{session_id}.jsonl"
    if path.exists():
        return corpus
    target.mkdir(parents=True, exist_ok=True)
    words = "alpha beta gamma delta epsilon zeta eta theta iota kappa".split()
    with path.open("w") as fh:
        for i in range(args.lines // 4 or 10):
            ts = f"2026-02-01T10:{i % 60:02d}:00Z"
            user = {"type": "user", "sessionId": session_id, "cwd": "/proj/bench",
                    "timestamp": ts, "uuid": f"{session_id}-u{i}",
                    "message": {"role": "user",
                                "content": [{"type": "text", "text": " ".join(words)}]}}
            assistant = {"type": "assistant", "sessionId": session_id,
                         "cwd": "/proj/bench", "timestamp": ts,
                         "uuid": f"{session_id}-a{i}",
                         "message": {"role": "assistant",
                                     "model": "claude-3-opus-20240229",
                                     "content": [{"type": "text", "text": " ".join(words)}],
                                     "usage": {"input_tokens": 120, "output_tokens": 60}}}
            fh.write(json.dumps(user) + "\n" + json.dumps(assistant) + "\n")
    return corpus


def push_slice(db: Path, *, replace: bool, tag: str = "0") -> Path:
    """A one-conversation slice database, the shape a push delivers.

    ``replace=False`` pushes a brand-new conversation; ``replace=True`` pushes a
    grown version of one the target already has (same harness and external id, a
    later ``ended_at``), which is what a live session sends on every push. Cached
    per target shape, because building it means a real ingest.
    """
    import sqlite3 as _sqlite3

    label = "replace" if replace else "new"
    dest = RUNS_DIR / "scratch" / "push" / f"{label}-{tag}.db"
    stamp = RUNS_DIR / "scratch" / "push" / f"{label}-{tag}.stamp"
    want = f"{db}:{db.stat().st_size}:{db.stat().st_mtime_ns}"
    if dest.exists() and stamp.exists() and stamp.read_text().strip() == want:
        return dest
    if dest.exists():
        dest.unlink()
    dest.parent.mkdir(parents=True, exist_ok=True)

    class _Args:
        lines = 40

    from siftd.api.ingest import run_ingest

    run_ingest(db_path=dest, adapter_names=["claude_code"],
               scan_paths=[str(server_ingest_source(_Args, f"push-{label}-{tag}"))],
               no_fetch=True)
    if replace:
        conn = _sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            row = conn.execute(
                "SELECT c.harness_id, h.id, h.name, h.source, h.log_format, c.external_id"
                " FROM conversations c JOIN harnesses h ON h.id = c.harness_id"
                " ORDER BY c.ended_at DESC LIMIT 1"
            ).fetchone()
        finally:
            conn.close()
        harness_id, _target_h_id, h_name, h_source, h_format, external_id = row
        conn = _sqlite3.connect(dest)
        try:
            # The slice must be self-consistent: pointing its conversation at the
            # *target's* harness id without that harness row is an FK violation,
            # which the receive preflight rejects before any merge happens.
            conn.execute(
                "INSERT OR IGNORE INTO harnesses (id, name, source, log_format)"
                " VALUES (?, ?, ?, ?)",
                (harness_id, h_name, h_source, h_format),
            )
            conn.execute(
                "UPDATE conversations SET harness_id = ?, external_id = ?, ended_at = ?",
                (harness_id, external_id, "2099-01-01T00:00:00Z"),
            )
            conn.commit()
        finally:
            conn.close()
    stamp.write_text(want + "\n")
    return dest


def corpus_shape(scale: str) -> tuple[int, int]:
    """(small files, large files); every file has `--lines` records, large ones 2000."""
    return (2000, 20) if scale == "power" else (400, 4)


def corpus_dir(scale: str, lines: int) -> Path:
    return CORPUS_ROOT / f"{scale}-{lines}"


def build_corpus(*, scale: str, lines: int, rebuild: bool) -> Path:
    """Deterministic Claude-Code-shaped JSONL corpus (no numpy, no clock).

    Keyed by (scale, lines): an anchor's `ingested_files` rows point at these
    paths, so a different shape must live in a different directory or the
    unchanged-file fast path would never fire again.
    """
    corpus = corpus_dir(scale, lines)
    marker = corpus / ".shape"
    want = f"{scale}:{lines}"
    if marker.exists() and marker.read_text().strip() == want and not rebuild:
        return corpus
    if corpus.exists():
        shutil.rmtree(corpus)
    corpus.mkdir(parents=True, exist_ok=True)
    small, large = corpus_shape(scale)
    words = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi".split()
    state = [7]

    def rand() -> float:
        state[0] = (1103515245 * state[0] + 12345) % (2**31)
        return state[0] / 2**31

    def text(n: int) -> str:
        return " ".join(words[int(rand() * len(words))] for _ in range(n))

    def write_session(path: Path, sid: str, nlines: int, cwd: str) -> None:
        with path.open("w") as fh:
            for i in range(nlines):
                ts = f"2026-01-01T10:{i // 60 % 60:02d}:{i % 60:02d}Z"
                if i % 2 == 0:
                    rec = {
                        "type": "user", "sessionId": sid, "cwd": cwd, "timestamp": ts,
                        "uuid": f"{sid}-u{i}",
                        "message": {"role": "user",
                                    "content": [{"type": "text", "text": text(120)}]},
                    }
                else:
                    rec = {
                        "type": "assistant", "sessionId": sid, "cwd": cwd, "timestamp": ts,
                        "uuid": f"{sid}-a{i}",
                        "message": {
                            "role": "assistant", "model": "claude-3-opus-20240229",
                            "content": [
                                {"type": "text", "text": text(200)},
                                {"type": "tool_use", "id": f"t{i}", "name": "Read",
                                 "input": {"file_path": "/x/README.md"}},
                            ],
                            "usage": {"input_tokens": 100, "output_tokens": 50},
                        },
                    }
                fh.write(json.dumps(rec) + "\n")

    for i in range(small):
        d = corpus / "projects" / f"p{i % 20}"
        d.mkdir(parents=True, exist_ok=True)
        write_session(d / f"sess-small-{i}.jsonl", f"sess-small-{i}", lines, f"/proj/{i % 20}")
    d = corpus / "projects" / "big"
    d.mkdir(parents=True, exist_ok=True)
    for i in range(large):
        write_session(d / f"sess-large-{i}.jsonl", f"sess-large-{i}", 2000, "/proj/big")
    marker.write_text(want + "\n")
    size_mb = sum(p.stat().st_size for p in corpus.rglob("*.jsonl")) / 1e6
    print(f"  corpus: {small + large} files, {size_mb:.0f} MB at {corpus}", file=sys.stderr)
    return corpus


def growth_scratch(emb_db: Path) -> Path:
    """A writable copy of the power anchor's embeddings DB (+ its sidecar files).

    Copied once per anchor shape (stamped by the anchor's size/mtime), because a
    growth scenario mutates it: appending tombstones on every rep would otherwise
    let one run's state decide the next run's measurement.
    """
    dest = GROWTH_DIR / "embeddings.db"
    stamp = GROWTH_DIR / ".source"
    want = f"{emb_db}:{emb_db.stat().st_size}:{emb_db.stat().st_mtime_ns}"
    if dest.exists() and stamp.exists() and stamp.read_text().strip() == want:
        return dest
    if GROWTH_DIR.exists():
        shutil.rmtree(GROWTH_DIR)
    GROWTH_DIR.mkdir(parents=True)
    for suffix in (".db", ".db-wal", ".db-shm"):
        src = emb_db.with_suffix(suffix) if suffix != ".db" else emb_db
        if src.exists():
            shutil.copyfile(src, dest.with_suffix(suffix) if suffix != ".db" else dest)
    from siftd.storage.vector_sidecar import rows_path, sidecar_path

    for src in (sidecar_path(emb_db), rows_path(emb_db)):
        if src.exists():
            shutil.copyfile(src, GROWTH_DIR / src.name)
    stamp.write_text(want + "\n")
    # The copy's pages are dirty; quiesce them now (untimed) so the scenario
    # measures a refresh, not the kernel flushing 1.2 GB of fresh copy.
    os.sync()
    print(f"  growth: copied {emb_db} -> {dest}", file=sys.stderr)
    return dest


def grow_one_conversation(db: Path) -> tuple[str, int]:
    """Apply one incremental-embed write to a copy: replace the newest conversation.

    The shape a live session makes: its chunks are deleted and re-stored, so the
    delete leaves dead rows in the sidecar file and the new chunks append past
    its tail. Uses the real storage calls, so the scenario exercises the code a
    user runs (no model: the vectors are synthetic, which the sidecar does not
    care about).
    """
    import numpy as np

    from siftd.storage import embeddings as estore
    from siftd.storage.vector_sidecar import refresh as refresh_vector_sidecar

    conn = estore.open_embeddings_db(db)
    try:
        conv = conn.execute(
            "SELECT conversation_id FROM chunks ORDER BY rowid DESC LIMIT 1"
        ).fetchone()[0]
        n_removed = estore.delete_indexed_conversations(conn, {conv})
        rng = np.random.default_rng(7)
        dim = conn.execute(
            "SELECT LENGTH(embedding) FROM chunks LIMIT 1"
        ).fetchone()[0] // 4
        for i in range(3):
            estore.store_chunk(
                conn, conv, "exchange", f"grown chunk {i}",
                rng.standard_normal(dim).astype(np.float32).tolist(),
                token_count=40, source_ids=[f"grown-{i}"],
            )
        conn.commit()
        outcome = refresh_vector_sidecar(conn, db)
    finally:
        conn.close()
    return outcome, n_removed


def ensure_anchor_bridge(emb_db: Path) -> None:
    """Bring a bench anchor's derived index up to the current schema, in place.

    Anchors are derived data, and a real database remedies a schema bump the same
    way now: ``siftd embed`` upgrades a described older index in place (the
    ``chunk_events`` bridge is derived from each chunk's ``source_ids``; no model,
    no re-embedding). This calls that same migration so the harness exercises the
    product path rather than a copy of it — it must run without the embedding
    model, which the search scenarios replace with a stub query vector.

    Idempotent: the migration is a no-op on a current index.
    """
    if not emb_db.exists():
        return
    from siftd.embeddings.indexer import SCHEMA_VERSION
    from siftd.storage.embeddings import migrate_schema, open_embeddings_db

    conn = open_embeddings_db(emb_db)
    try:
        upgraded = migrate_schema(conn, current=SCHEMA_VERSION)
        if upgraded:
            print(f"  embeddings: upgraded {emb_db} in place (schema {upgraded})",
                  file=sys.stderr)
    finally:
        conn.close()


def build_synthetic_embeddings(path: Path, *, chunks: int, dim: int, rebuild: bool) -> None:
    """Seeded vectors with realistic text/source_ids sizes: no model, no network."""
    import numpy as np

    from siftd.storage import embeddings as estore

    # Identity is (chunks, dim) as well as presence: `--scale power` must not reuse
    # a small anchor built by an earlier run.
    shape_file = path.with_suffix(".shape")
    want = f"{chunks}x{dim}"
    if path.exists() and shape_file.exists() and shape_file.read_text().strip() == want:
        if not rebuild:
            return
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    rng = np.random.default_rng(0)
    conn = sqlite3.connect(path)
    try:
        estore._create_schema(conn)
        conn.execute("BEGIN")
        step = 5000
        for start in range(0, chunks, step):
            block = rng.standard_normal((min(step, chunks - start), dim), dtype=np.float32)
            rows = [
                (
                    f"{i:08d}", f"c{i // 20:05d}", "exchange",
                    f"chunk {i} " + "lorem ipsum dolor sit amet " * 30,
                    block[j].tobytes(), 40,
                    json.dumps([f"e{i}", f"e{i}:b", f"e{i}:c", f"e{i}:d"]),
                    "2026-01-01T00:00:00Z",
                )
                for j, i in enumerate(range(start, start + len(block)))
            ]
            conn.executemany(
                "INSERT INTO chunks (id, conversation_id, chunk_type, text, embedding,"
                " token_count, source_ids, created_at) VALUES (?,?,?,?,?,?,?,?)",
                rows,
            )
            # The v3 bridge index, so `vector.bridge` measures the real lookup
            # rather than an empty table.
            conn.executemany(
                "INSERT INTO chunk_events (chunk_id, event_id) VALUES (?,?)",
                [(r[0], eid) for r in rows for eid in json.loads(r[6])],
            )
        conn.commit()
        # A built index is a v3 index: stamp it, or the upgrade path (and the
        # schema validators) would treat this file as a version-less v1.
        conn.execute(
            "INSERT OR REPLACE INTO index_meta (key, value) VALUES ('schema_version', ?)",
            (str(__import__("siftd.embeddings.indexer", fromlist=["x"]).SCHEMA_VERSION),),
        )
        conn.commit()
        # The vector sidecar is part of a built index, so the synthetic anchor has
        # one too (SIFTD_VECTOR_SIDECAR=off, or `vector.load.stream`, exercises the
        # SQLite path).
        from siftd.storage.vector_sidecar import refresh as refresh_vector_sidecar

        refresh_vector_sidecar(conn, path)
    finally:
        conn.close()
    shape_file.write_text(want + "\n")
    print(f"  embeddings: {chunks} x {dim} -> {path} ({path.stat().st_size / 1e6:.0f} MB)",
          file=sys.stderr)


def build_anchor_b(*, scale: str, lines: int, chunks: int, dim: int, rebuild: bool) -> None:
    """Real ingest of the seeded corpus into a synthetic main DB."""
    from siftd.api.ingest import run_ingest

    db = anchor_db("b")
    marker = anchor_root("b") / f".build-{scale}-{lines}"
    if db.exists() and marker.exists() and not rebuild:
        return
    if rebuild and anchor_root("b").exists():
        shutil.rmtree(anchor_root("b"))
    db.parent.mkdir(parents=True, exist_ok=True)
    if db.exists():
        db.unlink()
    corpus = build_corpus(scale=scale, lines=lines, rebuild=rebuild)
    t0 = now()
    run_ingest(db_path=db, adapter_names=["claude_code"], scan_paths=[str(corpus)],
               no_fetch=True)
    print(f"  anchor b: ingested in {(now() - t0) * 1000:.0f} ms", file=sys.stderr)
    marker.write_text("ok\n")
    build_synthetic_embeddings(anchor_embed_db("b"), chunks=2000, dim=384, rebuild=rebuild)


def build_anchor_server(*, rebuild: bool) -> bool:
    """The production database, pulled locally. False when absent.

    Never rebuilt and never written: it is the only copy of a 7.8 GB pull, and a
    benchmark that mutates its anchor measures the next run's leftovers. Every
    writing scenario copies it first.
    """
    if not anchor_db("server").exists():
        return False
    if rebuild:
        print("  anchor server: left as-is (a pull of the production database)",
              file=sys.stderr)
    return True


def ensure_anchors(args: argparse.Namespace) -> dict[str, bool]:
    wanted = {s.anchor for s in selected_scenarios(args)}
    ready: dict[str, bool] = {}
    if "a" in wanted:
        ready["a"] = build_anchor_a(rebuild=args.rebuild)
        if ready["a"]:
            ensure_anchor_bridge(anchor_embed_db("a"))
        if not ready["a"]:
            print("  anchor a: skipped (no real DB under ~/.local/share/siftd)",
                  file=sys.stderr)
    if "b" in wanted:
        build_anchor_b(scale=args.scale, lines=args.lines, chunks=args.chunks,
                       dim=args.dim, rebuild=args.rebuild)
        ready["b"] = True
    if "server" in wanted:
        ready["server"] = build_anchor_server(rebuild=args.rebuild)
        if not ready["server"]:
            print("  anchor server: skipped (no bench/runs/anchor-server pull)",
                  file=sys.stderr)
    if "b-power" in wanted:
        build_corpus(scale=args.scale, lines=args.lines, rebuild=args.rebuild)
        build_synthetic_embeddings(anchor_embed_db("b-power"), chunks=args.chunks,
                                   dim=args.dim, rebuild=args.rebuild)
        ready["b-power"] = True
    return ready


# ---------------------------------------------------------------------------
# Scenario support
# ---------------------------------------------------------------------------

def stub_identity(embed_db: Path) -> tuple[str, str, int]:
    """(backend, model, dimension) as recorded by the index, for compat checks."""
    from siftd.storage.embeddings import get_meta

    conn = sqlite3.connect(f"file:{embed_db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        backend = get_meta(conn, "backend") or "fastembed"
        model = get_meta(conn, "model") or "stub-perf"
        dim = int(get_meta(conn, "dimension") or 384)
    finally:
        conn.close()
    return backend, model, dim


def stub_backend(identity: tuple[str, str, int]):
    """Deterministic in-process backend: no model load, no network.

    Impersonates the index's identity so compatibility validation passes, but its
    vectors are seeded from the query text, not produced by the real model. This
    scenario measures the *cost* of a hybrid search (load, scan, MMR, enrichment
    and their statement counts), never ranking quality.
    """
    import hashlib

    import numpy as np

    name, model, dim = identity

    class StubBackend:
        """Protocol-compatible backend; identity borrowed from the index."""

        def _vec(self, text: str) -> list[float]:
            seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big")
            return np.random.default_rng(seed).standard_normal(dim, dtype=np.float32).tolist()

        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return [self._vec(t) for t in texts]

        def embed_query(self, text: str) -> list[float]:
            return self._vec(text)

    StubBackend.name = name  # type: ignore[attr-defined]
    StubBackend.model = model  # type: ignore[attr-defined]
    StubBackend.dimension = dim  # type: ignore[attr-defined]
    return StubBackend()


def newest_conversation_id(db: Path) -> str:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return conn.execute(
            "SELECT id FROM conversations ORDER BY started_at DESC LIMIT 1"
        ).fetchone()[0]
    finally:
        conn.close()


def prepare(name: str, args: argparse.Namespace):
    """Resolve one scenario into (callable, note) with imports already done."""
    from painted import Fidelity

    fidelity = Fidelity()
    db_a, emb_a = anchor_db("a"), anchor_embed_db("a")
    db_b = anchor_db("b")
    emb_power = anchor_embed_db("b-power")

    cli_anchor = "a"  # the anchor the `.cli` bodies run the installed command against
    alias = SERVER_ALIASES.get(name)
    if alias is not None:
        body, cli_anchor = alias
        name = body
        db_a, emb_a = anchor_db(cli_anchor), anchor_embed_db(cli_anchor)
        db_b = anchor_db(cli_anchor)

    if name == "import":
        def op() -> None:
            import siftd.cli  # noqa: F401
        return op, "import only"

    if name in ("query.list", "sql.list"):
        from siftd.api.conversations import list_conversations

        db = db_a if name == "query.list" else db_b

        def op() -> None:
            list_conversations(fidelity=fidelity, db_path=db, n=20)
        return op, ""

    if name == "query.list.cli":
        return _cli_op(["query", "-n", "20"], anchor=cli_anchor), "cli"

    if name == "show.detail":
        from siftd.api.conversations import get_conversation

        cid = newest_conversation_id(db_a)

        def op() -> None:
            get_conversation(cid, fidelity=fidelity, db_path=db_a)
        return op, ""

    if name == "show.cli":
        return _cli_op(["show", newest_conversation_id(db_a)], anchor=cli_anchor), "cli"

    if name in ("stats", "sql.stats"):
        from siftd.api.stats import get_stats

        db = db_a if name == "stats" else db_b

        def op() -> None:
            get_stats(db_path=db)
        return op, ""

    if name == "sql.top_tools":
        from siftd.storage.queries import fetch_top_tools
        from siftd.storage.sqlite import open_database

        def op() -> None:
            conn = open_database(db_b, read_only=True)
            try:
                fetch_top_tools(conn, limit=10)
            finally:
                conn.close()
        return op, ""

    if name == "search.fts":
        from siftd.api.search import search_view

        def op() -> None:
            search_view("error handling", db_path=db_a, embed_db=emb_a, n=10, mode="fts")
        return op, ""

    if name == "search.fts.cli":
        return _cli_op(["search", "--mode", "fts", "-n", "10", "error handling"],
                       anchor=cli_anchor), "cli"

    if name == "search.hybrid":
        from siftd.api.search import search_view

        backend = stub_backend(stub_identity(emb_a))

        def op() -> None:
            search_view("error handling", db_path=db_a, embed_db=emb_a, n=10,
                        mode="hybrid", embed_backend=backend)
        return op, f"stub vectors, D={backend.dimension}"

    if name == "ingest.cold":
        from siftd.api.ingest import run_ingest

        fresh = RUNS_DIR / "ingest-cold.db"
        corpus = corpus_dir(args.scale, args.lines)

        def op() -> None:
            for suffix in ("", "-wal", "-shm"):
                p = Path(str(fresh) + suffix)
                if p.exists():
                    p.unlink()
            run_ingest(db_path=fresh, adapter_names=["claude_code"],
                       scan_paths=[str(corpus)], no_fetch=True)
        return op, str(corpus)

    if name == "ingest.noop":
        from siftd.api.ingest import run_ingest

        # One scratch file per anchor: the server copy is 7.8 GB and must not be
        # confused with (or overwritten by) the synthetic one.
        scratch = RUNS_DIR / f"ingest-noop-{db_b.parent.parent.name}.db"
        corpus = corpus_dir(args.scale, args.lines)
        # Copy outside the timed region: this scenario measures the unchanged-file
        # pass, not the page copy that gives it a pristine DB to run against.
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(scratch) + suffix)
            if p.exists():
                p.unlink()
        shutil.copy2(db_b, scratch)

        def ingest_once() -> None:
            run_ingest(db_path=scratch, adapter_names=["claude_code"],
                       scan_paths=[str(corpus)], no_fetch=True)

        # One untimed pass first, so the measured op is the STEADY-STATE no-op one.
        # A database that has never recorded its derived-tier state (a fresh anchor,
        # or any database before its first ingest under the current code) must
        # rebuild the rollups once on the way through; that one-time cost belongs to
        # the upgrade, and `ingest.cold` already covers building from scratch. Before
        # the delta slice this pass was indistinguishable from the measured one, so
        # the change does not move the pre-slice baseline.
        ingest_once()

        return ingest_once, f"copy of {db_b.parent.parent.name} (steady-state no-op)"

    if name.startswith("server.ingest."):
        from siftd.api.ingest import run_ingest

        scratch = RUNS_DIR / f"server-{name.split('.')[-1]}-scratch.db"
        for suffix in ("", "-wal", "-shm"):
            stale = Path(str(scratch) + suffix)
            if stale.exists():
                stale.unlink()
        # Outside the timed region: the copy is the pristine target, not the work.
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(db_b) + suffix) if suffix else db_b
            if src.exists():
                shutil.copy2(src, Path(str(scratch) + suffix))

        scan: list[str] = []
        if name == "server.ingest.one":
            # One new conversation, shaped like any other ingest source: a real
            # Claude Code session file the corpus builder produces.
            scan = [str(server_ingest_source(args))]

        def ingest_scanned() -> None:
            run_ingest(db_path=scratch, adapter_names=["claude_code"],
                       scan_paths=scan, no_fetch=True)

        # Warm pass first, for the same reason `ingest.noop` takes one: the first
        # run over a database that has never recorded its derived-tier state pays
        # the one-time upgrade, and that belongs to `bench/server_scale.py upgrade`.
        ingest_scanned()
        note = ("copy of the server DB, nothing to read" if name == "server.ingest.noop"
                else "copy of the server DB, one new conversation")
        return ingest_scanned, note

    if name.startswith("vector."):
        return _vector_op(name, emb_power, cold_io=args.cold_io)

    raise SystemExit(f"unknown scenario {name}")  # pragma: no cover


def _cli_op(argv: list[str], *, anchor: str):
    def op() -> None:
        cmd = [sys.executable, str(REPO_ROOT / ".venv" / "bin" / "siftd"), *argv]
        proc = subprocess.run(cmd, capture_output=True, env=isolated_env(anchor))
        if proc.returncode != 0:
            raise SystemExit(f"cli failed ({proc.returncode}): {' '.join(argv)}\n"
                             f"{proc.stderr.decode()[-800:]}")
    return op


def drop_page_cache(path: Path) -> bool:
    """Best-effort POSIX_FADV_DONTNEED on a file, so a load reads from disk."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        return True
    except (AttributeError, OSError):
        return False
    finally:
        os.close(fd)


def _vector_op(name: str, emb_db: Path, *, cold_io: bool = False):
    import numpy as np

    from siftd.storage import embeddings as estore

    if name.startswith("vector.sidecar.growth") or name == "vector.load.after_growth":
        # These measure a *write* path on a scratch copy, so they must not pay the
        # anchor's matrix load first: resident 1.2 GB evicts the scratch DB's pages
        # and turns the next scan into a disk read (measured 3x slower).
        return _growth_op(name, emb_db, cold_io=cold_io)

    conn = estore.open_embeddings_db(emb_db, read_only=True)
    cache = estore._embedding_cache
    if not cache.is_valid(str(emb_db)):
        cache.load(conn, str(emb_db))
    n, dim = len(cache.chunk_ids), cache.embeddings_normalized.shape[1]
    query = np.random.default_rng(1).standard_normal(dim).astype(np.float32).tolist()

    if name == "vector.load":
        # True cold load: free the warmed matrix first so the measurement is one
        # load, not two resident matrices (which is itself a real memory bug).
        def op() -> None:
            cache.invalidate()
            if cold_io:
                drop_page_cache(emb_db)
            cache.load(conn, str(emb_db))
        return op, f"N={n} D={dim}" + (" cold-io" if cold_io else "")

    if name == "vector.load.stream":
        # The SQLite path, i.e. the fallback a read-only medium (or a stale
        # sidecar) takes. The child process owns its environment, so opting out
        # here cannot leak into another scenario.
        import os

        from siftd.storage.vector_sidecar import SIDECAR_ENV

        def op() -> None:
            cache.invalidate()
            os.environ[SIDECAR_ENV] = "off"
            try:
                cache.load(conn, str(emb_db))
            finally:
                os.environ.pop(SIDECAR_ENV, None)
        return op, f"N={n} D={dim} (SQLite stream)"

    if name == "vector.scan":
        def op() -> None:
            estore.search_similar(conn, query, limit=10)
        return op, f"N={n} D={dim}"

    if name == "vector.scan.pool":
        def op() -> None:
            estore.search_similar(conn, query, limit=200)
        return op, f"N={n} D={dim}"

    if name == "vector.scan.filtered":
        convs = list(cache.conv_id_to_indices)[: max(1, len(cache.conv_id_to_indices) // 20)]
        scope = set(convs)

        def op() -> None:
            estore.search_similar(conn, query, limit=10, conversation_ids=scope)
        return op, f"N={n} D={dim} scope={len(scope)} convs"

    if name == "vector.scan.excluding":
        convs = list(cache.conv_id_to_indices)
        scope = set(convs[: max(1, len(convs) - max(1, len(convs) // 100))])

        def op() -> None:
            estore.search_similar(conn, query, limit=10, conversation_ids=scope)
        return op, f"N={n} D={dim} scope={len(scope)}/{len(convs)} convs"

    if name == "vector.bridge":
        # The RRF FTS→vector bridge: ~300 keyword-hit events per search.
        event_ids = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT event_id FROM chunk_events LIMIT 300"
            ).fetchall()
        ]

        def op() -> None:
            estore.chunks_for_events(conn, event_ids)
        return op, f"events={len(event_ids)}"

    raise SystemExit(f"unknown vector scenario {name}")  # pragma: no cover


def _growth_op(name: str, emb_db: Path, *, cold_io: bool = False):
    """The write-path scenarios: a scratch copy, mutated the way an embed run does."""
    from siftd.storage import embeddings as estore

    scratch = growth_scratch(emb_db)
    read = estore.open_embeddings_db(scratch, read_only=True)
    n = read.execute(
        "SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL"
    ).fetchone()[0]
    dim = read.execute(
        "SELECT LENGTH(embedding) FROM chunks WHERE embedding IS NOT NULL LIMIT 1"
    ).fetchone()[0] // 4

    # One untimed pass first: the scratch copy is fresh, so the first scan of its
    # 2.8 GB chunks table reads from disk (~10 s). What a push costs on a server is
    # the steady-state refresh, once the file is in cache — same convention as
    # `ingest.noop`'s warm-up pass.
    grow_one_conversation(scratch)

    def grow() -> None:
        if cold_io:
            # The identity scan is the refresh's O(corpus) read; cold it is the
            # whole difference between 0.7 s and 11 s at 460k. SQLite's own page
            # cache is 2 MB, so evicting the file's pages is what makes it cold.
            drop_page_cache(scratch)
        grow_one_conversation(scratch)

    if name == "vector.sidecar.growth":
        return grow, f"N={n} D={dim} (one conversation grew, {'cold-io' if cold_io else 'warm'})"

    outcome, _removed = grow_one_conversation(scratch)
    cache = estore._embedding_cache
    cache.invalidate()
    cache.load(read, str(scratch))  # untimed warm-up of the mapped matrix

    def op() -> None:
        cache.invalidate()
        if cold_io:
            drop_page_cache(scratch)
        cache.load(read, str(scratch))

    return op, f"N={n} D={dim} sidecar={outcome} ({'cold-io' if cold_io else 'warm'})"


# ---------------------------------------------------------------------------
# Running and reporting
# ---------------------------------------------------------------------------

def selected_scenarios(args: argparse.Namespace) -> list[Scenario]:
    if not args.only:
        return list(SCENARIOS)
    return [
        sc for sc in SCENARIOS
        if any(fnmatch.fnmatch(sc.name, p) or p in sc.name for p in args.only)
    ]


def run_scenario(name: str, args: argparse.Namespace) -> dict[str, object]:
    """Child entrypoint: prepare (untimed), then measure one execution."""
    # Install the counter before prepare() so connections opened while resolving
    # the scenario (e.g. the embeddings DB) are traced too; reset so only the
    # measured operation's statements are reported.
    counter = StatementCounter() if args.count_statements else None
    if counter:
        counter.__enter__()
    try:
        op, note = prepare(name, args)
        if counter:
            counter.count = 0
        t0 = now()
        op()
        wall_ms = (now() - t0) * 1000
    finally:
        if counter:
            counter.__exit__(None, None, None)

    result: dict[str, object] = {
        "scenario": name,
        "wall_ms": round(wall_ms, 1),
        "peak_rss_mb": round(peak_rss_mb(), 1),
        "note": note,
    }
    if counter:
        result["statements"] = counter.count
    if name.endswith(".cli"):
        result["child_peak_rss_mb"] = round(children_peak_rss_mb(), 1)
    return result


def run_child(scenario: str, args: argparse.Namespace) -> dict[str, object]:
    cmd = [sys.executable, str(Path(__file__).resolve()), "--scenario", scenario,
           "--scale", args.scale, "--lines", str(args.lines), "--chunks", str(args.chunks),
           "--dim", str(args.dim)]
    if not args.count_statements:
        cmd.append("--no-statements")
    if args.cold_io:
        cmd.append("--cold-io")
    proc = subprocess.run(cmd, capture_output=True, text=True, env=child_env())
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith("{"):
            return json.loads(line)
    raise SystemExit(f"scenario {scenario} produced no JSON (rc={proc.returncode}):\n"
                     f"{proc.stderr[-1500:]}")


def print_table(rows: list[dict[str, object]]) -> None:
    head = f"{'scenario':<22}{'wall ms':>10}{'peak MB':>10}{'stmts':>8}  note"
    print(head)
    print("-" * (len(head) + 8))
    for r in rows:
        peak = r.get("child_peak_rss_mb", r.get("peak_rss_mb"))
        stmts = r.get("statements")
        print(f"{str(r['scenario']):<22}{float(r['wall_ms']):>10.1f}{float(peak):>10.1f}"
              f"{(stmts if stmts is not None else '-'):>8}  {r.get('note', '')}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", action="store_true", help="list scenarios and exit")
    parser.add_argument("--only", action="append", metavar="PATTERN",
                        help="substring or fnmatch pattern (repeatable)")
    parser.add_argument("--scale", choices=("small", "power"), default="small",
                        help="anchor size (default: small)")
    parser.add_argument("--lines", type=int, default=20,
                        help="records per small corpus file (default 20)")
    parser.add_argument("--chunks", type=int, default=None,
                        help="vector rows (default: 20000 small / 200000 power)")
    parser.add_argument("--dim", type=int, default=None,
                        help="vector dimension (default: 384 small / 1536 power)")
    parser.add_argument("--runs", type=int, default=1, help="repetitions; minimum reported")
    parser.add_argument("--no-statements", dest="count_statements", action="store_false",
                        help="skip the SQL statement counter")
    parser.add_argument("--rebuild", action="store_true", help="discard cached anchors")
    parser.add_argument("--cold-io", action="store_true",
                        help="drop page cache for the embeddings DB before vector.load")
    parser.add_argument("--json", metavar="PATH", help="write results here")
    parser.add_argument("--scenario", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.chunks is None:
        args.chunks = 200_000 if args.scale == "power" else 20_000
    if args.dim is None:
        args.dim = 1536 if args.scale == "power" else 384

    if args.list:
        for sc in SCENARIOS:
            print(f"{sc.name:<22}{sc.anchor:<9}{sc.doc}")
        return 0

    if args.scenario:
        print(json.dumps(run_scenario(args.scenario, args)))
        return 0

    wanted = selected_scenarios(args)
    if not wanted:
        print("no scenarios matched", file=sys.stderr)
        return 2
    ready = ensure_anchors(args)
    runnable = [s for s in wanted if ready.get(s.anchor)]
    for sc in wanted:
        if not ready.get(sc.anchor):
            print(f"  skip {sc.name}: anchor {sc.anchor} unavailable", file=sys.stderr)

    rows: list[dict[str, object]] = []
    for sc in runnable:
        best = min((run_child(sc.name, args) for _ in range(max(1, args.runs))),
                   key=lambda r: float(r["wall_ms"]))
        best["anchor"] = sc.anchor
        rows.append(best)
        print(f"  {sc.name}: {best['wall_ms']} ms", file=sys.stderr)

    print()
    print_table(rows)
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "scale": args.scale,
            "chunks": args.chunks,
            "dim": args.dim,
            "cold_io": args.cold_io,
            "results": rows,
        }, indent=2) + "\n")
        print(f"\nwrote {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
