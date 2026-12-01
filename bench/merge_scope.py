#!/usr/bin/env python3
"""Per-statement cost of `merge_database`, by push size — the S6b yardstick harness.

`bench/server_scale.py` buckets a push into a handful of named groups, which is
what a bottleneck *report* wants. Scoping the merge needs the other view: every
statement, its own milliseconds, and its `EXPLAIN QUERY PLAN`, so the claim "the
work is proportional to the slice" can be checked one statement at a time and
pinned in CI instead of being asserted in prose.

Usage
-----
    # build slices of 1 / 100 / 1000 conversations (tagged, so the tag fan-out runs)
    # `--grow` builds the same conversations as *colliding revisions* of the
    # anchor's own, which is the only shape that takes the replacement path
    ./dev perf-merge slices --sizes 1,100,1000
    # time one push of a 100-conversation slice into a copy of the server anchor
    ./dev perf-merge push --size 100 --cold
    # every statement's plan, on this SQLite
    ./dev perf-merge plans
    # the ingest write path, same conversation, for the comparison
    ./dev perf-merge yardstick --cold

Slices are cached under `bench/runs/scratch/merge-scope/`; the anchor is never
written to (each run copies it, which is the dominant wall time — the copy is
reported separately and excluded from every push number).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
RUNS_DIR = BENCH_DIR / "runs"
SERVER_DB = RUNS_DIR / "anchor-server" / "data" / "siftd" / "siftd.db"
SCRATCH = RUNS_DIR / "scratch" / "merge-scope"

sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(BENCH_DIR))

_WORDS = "alpha beta gamma delta epsilon zeta eta theta iota kappa".split()


# ---------------------------------------------------------------------------
# Corpus + slice construction
# ---------------------------------------------------------------------------

def corpus(size: int, turns: int = 10, variant: int = 0) -> Path:
    """A Claude Code corpus directory holding `size` one-session log files.

    ``variant`` changes the session ids, so each repetition of a "new
    conversations" scenario really is new — re-pushing one slice measures the
    dedup path (0 inserted), which is a different and much cheaper shape.
    """
    root = SCRATCH / f"corpus-{size}-{turns}-v{variant}"
    projects = root / "projects" / "p0"
    projects.mkdir(parents=True, exist_ok=True)
    words = " ".join(_WORDS)
    for n in range(size):
        path = projects / f"sess-merge-v{variant}-{n}.jsonl"
        if path.exists():
            continue
        with path.open("w") as fh:
            for i in range(turns):
                ts = f"2026-03-01T10:{i % 60:02d}:00Z"
                for role, body in (("user", {"type": "text", "text": words}),
                                   ("assistant", {"type": "text", "text": words})):
                    msg: dict = {"role": role, "content": [body]}
                    if role == "assistant":
                        msg["model"] = "claude-3-opus-20240229"
                        msg["usage"] = {"input_tokens": 120, "output_tokens": 60}
                    fh.write(json.dumps({
                        "type": role, "sessionId": f"sess-merge-v{variant}-{n}",
                        "cwd": "/proj/merge-scope", "gitBranch": "main", "timestamp": ts,
                        "uuid": f"sess-merge-v{variant}-{n}-{role}-{i}", "message": msg,
                    }) + "\n")
    return root


def _tag_source(db: Path) -> None:
    """Give every conversation a conversation tag and a few element tags.

    The tag fan-out is the largest target-side statement in the merge, and it only
    runs when the slice carries tag rows — an untagged synthetic corpus would
    measure the merge with its most expensive statement switched off.
    """
    from siftd.ids import ulid

    conn = sqlite3.connect(db)
    try:
        conn.execute("INSERT OR IGNORE INTO tags (id, name, created_at) VALUES (?, 'bench', '2026-03-01T00:00:00Z')",
                     (ulid(),))
        tag_id = conn.execute("SELECT id FROM tags WHERE name = 'bench'").fetchone()[0]
        for (conv_id,) in conn.execute("SELECT id FROM conversations").fetchall():
            conn.execute(
                "INSERT OR IGNORE INTO tag_assignments (id, target_kind, target_id, tag_id, applied_at)"
                " VALUES (?, 'conversation', ?, ?, '2026-03-01T00:00:00Z')",
                (ulid(), conv_id, tag_id),
            )
            # Prompts and tool results are the element kinds: two rows per turn,
            # the shape a real slice carries most of.
            for (event_id,) in conn.execute(
                "SELECT id FROM events WHERE conversation_id = ? AND kind = 'prompt' LIMIT 2",
                (conv_id,),
            ).fetchall():
                conn.execute(
                    "INSERT OR IGNORE INTO tag_assignments (id, target_kind, target_id, tag_id, applied_at)"
                    " VALUES (?, 'prompt', ?, ?, '2026-03-01T00:00:00Z')",
                    (ulid(), event_id, tag_id),
                )
        conn.commit()
    finally:
        conn.close()


def _repoint_at_anchor(build_db: Path, size: int) -> None:
    """Make the built conversations colliding revisions of the anchor's own.

    A grown push is the server's common case — a live session re-sent with one more
    turn — and the merge only takes the replacement path when the slice shares a
    `(harness, external_id)` with the target under a later ULID. Generated ids never
    collide, so without this the `replace` scenario measures nothing (0 replaced).
    """
    conn = sqlite3.connect(f"file:{SERVER_DB}?mode=ro", uri=True)
    try:
        rows = conn.execute("""
            SELECT c.external_id, h.id, h.name, h.source, h.log_format
            FROM conversations c JOIN harnesses h ON h.id = c.harness_id
            ORDER BY c.ended_at DESC LIMIT ?
        """, (size,)).fetchall()
    finally:
        conn.close()
    conn = sqlite3.connect(build_db)
    try:
        built = [r[0] for r in conn.execute("SELECT id FROM conversations ORDER BY id").fetchall()]
        for conv_id, (external_id, harness_id, h_name, h_source, h_format) in zip(built, rows):
            # The generated harness has the same *name* as the anchor's, so the
            # insert below would be IGNOREd by the unique index and the conversation
            # would keep pointing at the slice-local harness. Rename it out of the
            # way first — the fixture only needs one harness per conversation.
            conn.execute(
                "UPDATE harnesses SET name = name || '-generated' WHERE name = ? AND id != ?",
                (h_name, harness_id),
            )
            conn.execute(
                "INSERT OR IGNORE INTO harnesses (id, name, source, log_format) VALUES (?, ?, ?, ?)",
                (harness_id, h_name, h_source, h_format),
            )
            conn.execute(
                "UPDATE conversations SET harness_id = ?, external_id = ?, ended_at = '2099-01-01T00:00:00Z'"
                " WHERE id = ?",
                (harness_id, external_id, conv_id),
            )
        conn.commit()
    finally:
        conn.close()


def build_slice(size: int, *, turns: int = 10, grow: int = 0, variant: int = 0) -> Path:
    """Build (and cache) a `size`-conversation slice database.

    ``grow`` > 0 builds the same conversations with that many extra turns — the
    replacement path a live session's repeated push takes (same harness and
    external id, a later ULID), which is the case the server sees most often. Two
    levels, because a second push of the *same* revision is a no-op: the slice's
    ULID is no longer newer than the target's.
    """
    tag = f"{size}-{turns}-{f'grown{grow}' if grow else 'new'}-v{variant}"
    path = SCRATCH / f"slice-{tag}.db"
    stamp = SCRATCH / f"slice-{tag}.stamp"
    want = f"{turns}:{grow}:{variant}:3"  # bump when the fixture shape changes
    if path.exists() and stamp.exists() and stamp.read_text().strip() == want:
        return path

    from siftd.api.ingest import run_ingest
    from siftd.api.slice import slice_conversation_ids
    from siftd.storage.sqlite import create_empty_database

    build_db = SCRATCH / f"build-{tag}.db"
    for p in (build_db, path):
        if p.exists():
            p.unlink()
    turns_eff = turns + grow
    run_ingest(db_path=build_db, adapter_names=["claude_code"],
               scan_paths=[str(corpus(size, turns_eff, variant))], no_fetch=True)
    _tag_source(build_db)
    if grow:
        _repoint_at_anchor(build_db, size)

    conn = sqlite3.connect(f"file:{build_db}?mode=ro", uri=True)
    conv_ids = [r[0] for r in conn.execute("SELECT id FROM conversations ORDER BY id")]
    conn.close()
    create_empty_database(path)
    slice_conversation_ids(build_db, path, conv_ids, rebuild_fts=False)
    build_db.unlink(missing_ok=True)
    stamp.write_text(want + "\n")
    return path


# ---------------------------------------------------------------------------
# Per-statement trace
# ---------------------------------------------------------------------------

_WS = re.compile(r"\s+")


def _normalise(sql: str) -> str:
    return _WS.sub(" ", sql).strip()


class StatementTrace:
    """Every statement any connection opened in the block issued, summed by text."""

    def __init__(self) -> None:
        self.total: dict[str, float] = {}
        self.count: dict[str, int] = {}
        self.order: list[str] = []
        self.wall_ms = 0.0
        self._connect = sqlite3.connect
        self._pending: tuple[float, str] | None = None

    def __enter__(self) -> StatementTrace:
        outer = self

        def connect(*args, **kwargs):  # type: ignore[no-untyped-def]
            conn = outer._connect(*args, **kwargs)
            conn.set_trace_callback(outer._tick)
            return conn

        sqlite3.connect = connect  # type: ignore[assignment]
        self._start = time.perf_counter()
        self._pending = (self._start, "")
        return self

    def __exit__(self, *exc: object) -> None:
        sqlite3.connect = self._connect  # type: ignore[assignment]
        end = time.perf_counter()
        self._flush(end)
        self.wall_ms = (end - self._start) * 1000

    def _flush(self, now: float) -> None:
        if self._pending is None:
            return
        started, sql = self._pending
        self._pending = None
        key = _normalise(sql)
        if not key:
            return
        if key not in self.total:
            self.order.append(key)
        self.total[key] = self.total.get(key, 0.0) + (now - started) * 1000
        self.count[key] = self.count.get(key, 0) + 1

    def _tick(self, sql: str) -> None:
        now = time.perf_counter()
        self._flush(now)
        self._pending = (now, sql)

    @property
    def statements(self) -> int:
        return sum(self.count.values())

    def report(self, title: str, *, top: int = 14) -> None:
        print(f"\n{title}\n  {self.wall_ms:.1f} ms, {self.statements} statements,"
              f" {len(self.order)} distinct")
        print("  slowest statements:")
        for sql, ms in sorted(self.total.items(), key=lambda kv: -kv[1])[:top]:
            print(f"    {ms:9.1f} ms  x{self.count[sql]:<4d} {sql[:120]}")


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------

def drop_page_cache(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


def _copy_anchor(name: str) -> tuple[Path, float]:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    dest = SCRATCH / f"target-{name}.db"
    started = time.perf_counter()
    for suffix in ("", "-wal", "-shm"):
        target = Path(str(dest) + suffix)
        if target.exists():
            target.unlink()
        src = Path(str(SERVER_DB) + suffix) if suffix else SERVER_DB
        if src.exists():
            shutil.copy2(src, target)
            target.chmod(0o644)
        elif suffix == "-wal":
            Path(str(dest) + suffix).write_bytes(b"")
    return dest, (time.perf_counter() - started) * 1000


def populate_ownership(db: Path, *, user: str = "bench", other: str = "someone-else") -> str:
    """Give the target the ownership shape a live multi-tenant server has.

    The anchor is a *pull*, and `slice_conversation_ids` does not copy
    `conversation_owners` — so a pulled database says "nobody owns anything" and
    every push through it takes the unscoped path. A server's database says
    otherwise: every authenticated push stamps its conversations to the pusher.
    This reproduces that (mostly one owner, some a second, a few unowned) so the
    owner-scoped path can be measured instead of assumed.
    """
    conn = sqlite3.connect(db)
    try:
        ids = [r[0] for r in conn.execute("SELECT id FROM conversations ORDER BY id")]
        conn.execute("DELETE FROM conversation_owners")
        conn.executemany(
            "INSERT OR IGNORE INTO conversation_owners (conversation_id, user_id, assigned_at)"
            " VALUES (?, ?, '2026-01-01T00:00:00Z')",
            [(conv_id, user) for conv_id in ids[: int(len(ids) * 0.94)]],
        )
        conn.executemany(
            "INSERT OR IGNORE INTO conversation_owners (conversation_id, user_id, assigned_at)"
            " VALUES (?, ?, '2026-01-01T00:00:00Z')",
            [(conv_id, other) for conv_id in ids[int(len(ids) * 0.94): int(len(ids) * 0.98)]],
        )
        conn.commit()
        rows = dict(conn.execute("SELECT user_id, COUNT(*) FROM conversation_owners GROUP BY user_id"))
        total = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        return f"owners {rows} unowned={total - sum(rows.values()):,} of {total:,}"
    finally:
        conn.close()


def _conv_count(db: Path) -> int:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
    finally:
        conn.close()


def _slice_stats(db: Path) -> str:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        parts = []
        for table in ("conversations", "events", "event_content", "event_tool_call",
                      "tag_assignments", "attributes"):
            try:
                parts.append(f"{table[:6]}={conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]:,}")
            except sqlite3.Error:
                parts.append(f"{table[:6]}=?")
        return " ".join(parts)
    finally:
        conn.close()


def cmd_slices(args: argparse.Namespace) -> None:
    for size in [int(s) for s in args.sizes.split(",")]:
        for grow in (1, 2) if args.grow else (0,):
            path = build_slice(size, turns=args.turns, grow=grow)
            print(f"slice {size:5d} conversations{'' if not grow else f' (grown+{grow})'}: "
                  f"{path.stat().st_size / 1e6:8.1f} MB  {_slice_stats(path)}")


def cmd_push(args: argparse.Namespace) -> None:
    from siftd.api.merge import merge_database
    from siftd.storage.sqlite import open_database

    db, copy_ms = _copy_anchor(f"push-{args.size}-{args.mode}-{args.owners}")
    open_database(db).close()  # untimed: the steady-state open, not the upgrade
    if args.owners:
        print(populate_ownership(db, user=args.user))
    print(f"anchor copy {copy_ms / 1000:.1f} s (excluded); target {_conv_count(db):,} conversations")
    if args.mode != "replace":
        print(f"slice: {build_slice(args.size, turns=args.turns).stat().st_size / 1e6:.1f} MB")

    for run in range(args.runs):
        # A replacement push needs a *newer* revision each run; the same slice twice
        # is a no-op (its ULID is not newer than the one it already replaced).
        source = build_slice(args.size, turns=args.turns, variant=run,
                             grow=(run % 2 + 1) if args.mode == "replace" else 0)
        if args.cold:
            for path in (db, Path(str(db) + "-wal"), source):
                drop_page_cache(path)
        before = _conv_count(db)
        with StatementTrace() as traced:
            stats = merge_database(db, source, user_id=args.user if args.owners else None)
        after = _conv_count(db)
        label = (
            f"push #{run + 1} ({args.mode}"
            f"{', owned' if args.owners else ''}{', cold' if args.cold else ''}):"
            f" {after - before} new, {stats['replaced_conversations']} replaced,"
            f" {stats['skipped_conversations']} skipped"
        )
        traced.report(label)
        if args.json:
            out = Path(args.json)
            existing = json.loads(out.read_text()) if out.exists() else {}
            existing[f"push-{args.size}-{args.mode}{'-cold' if args.cold else ''}-{run + 1}"] = {
                "wall_ms": traced.wall_ms,
                "statements": traced.statements,
                "distinct": len(traced.order),
                "per_statement": {k: [v, traced.count[k]] for k, v in traced.total.items()},
            }
            out.write_text(json.dumps(existing, indent=2) + "\n")
    if not args.keep:
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)


def cmd_plans(args: argparse.Namespace) -> None:
    """Every statement the merge issues, with its plan, on this SQLite version."""
    from siftd.api.merge import merge_database
    from siftd.storage.sqlite import open_database

    source = build_slice(args.size, turns=args.turns,
                         grow=1 if args.mode == "replace" else 0)
    db, _ = _copy_anchor(f"plans-{args.size}-{args.mode}")
    open_database(db).close()

    collected: list[str] = []
    outer = sqlite3.connect

    def connect(*a, **kw):  # type: ignore[no-untyped-def]
        conn = outer(*a, **kw)
        conn.set_trace_callback(lambda sql: collected.append(_normalise(sql)))
        return conn

    sqlite3.connect = connect  # type: ignore[assignment]
    try:
        merge_database(db, source)
    finally:
        sqlite3.connect = outer  # type: ignore[assignment]

    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.execute(f"ATTACH DATABASE ? AS src", (str(source),))
    seen: set[str] = set()
    for sql in collected:
        if sql in seen:
            continue
        seen.add(sql)
        print(f"\n-- {sql[:200]}")
        try:
            for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}"):
                print(f"   {row[-1]}")
        except sqlite3.Error as exc:
            print(f"   (no plan: {exc})")
    conn.close()
    print(f"\n{len(seen)} distinct statements, {len(collected)} total")
    if not args.keep:
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)


def cmd_yardstick(args: argparse.Namespace) -> None:
    """The same one conversation through the ingest write path (`store_conversation`)."""
    from siftd.api.ingest import run_ingest
    from siftd.storage.sqlite import open_database

    root = corpus(1, args.turns)
    db, copy_ms = _copy_anchor("yardstick")
    open_database(db).close()
    print(f"anchor copy {copy_ms / 1000:.1f} s (excluded); target {_conv_count(db):,} conversations")
    for run in range(args.runs):
        if args.cold:
            drop_page_cache(db)
        with StatementTrace() as traced:
            run_ingest(db_path=db, adapter_names=["claude_code"],
                       scan_paths=[str(root)], no_fetch=True)
        traced.report(f"ingest one conversation #{run + 1}"
                      f"{' (cold)' if args.cold else ''}: {_conv_count(db):,} conversations")
        if args.json:
            out = Path(args.json)
            existing = json.loads(out.read_text()) if out.exists() else {}
            existing[f"yardstick-{run + 1}{'-cold' if args.cold else ''}"] = {
                "wall_ms": traced.wall_ms,
                "statements": traced.statements,
                "distinct": len(traced.order),
                "per_statement": {k: [v, traced.count[k]] for k, v in traced.total.items()},
            }
            out.write_text(json.dumps(existing, indent=2) + "\n")
    if not args.keep:
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--size", type=int, default=1, help="conversations in the slice")
        p.add_argument("--turns", type=int, default=10, help="turns per conversation")
        p.add_argument("--mode", choices=("new", "replace"), default="new")
        p.add_argument("--keep", action="store_true")

    slices = sub.add_parser("slices", help="build slice fixtures")
    slices.add_argument("--sizes", default="1,100,1000")
    slices.add_argument("--turns", type=int, default=10)
    slices.add_argument("--grow", action="store_true", help="also build the grown (re-push) variant")
    slices.set_defaults(func=cmd_slices)

    push = sub.add_parser("push", help="one merge_database, statement by statement")
    common(push)
    push.add_argument("--runs", type=int, default=1)
    push.add_argument("--cold", action="store_true")
    push.add_argument("--owners", action="store_true",
                      help="populate conversation_owners (the multi-tenant server shape)")
    push.add_argument("--user", default="bench", help="pushing identity with --owners")
    push.add_argument("--json", metavar="PATH")
    push.set_defaults(func=cmd_push)

    plans = sub.add_parser("plans", help="EXPLAIN QUERY PLAN every statement of one push")
    common(plans)
    plans.set_defaults(func=cmd_plans)

    yard = sub.add_parser("yardstick", help="the ingest write path, one conversation")
    yard.add_argument("--turns", type=int, default=10)
    yard.add_argument("--runs", type=int, default=1)
    yard.add_argument("--cold", action="store_true")
    yard.add_argument("--json", metavar="PATH")
    yard.add_argument("--keep", action="store_true")
    yard.set_defaults(func=cmd_yardstick)

    args = parser.parse_args(argv)
    if not SERVER_DB.exists():
        raise SystemExit(f"no production pull at {SERVER_DB}")
    SCRATCH.mkdir(parents=True, exist_ok=True)
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
