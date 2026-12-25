"""Scaling-shape performance harness for ``./dev perf``: budgets on how a cost grows, never on wall time.

A seeded synthetic corpus is written as real Claude Code logs into a scratch home at two sizes N1 < N2. Each
scenario's action calls one siftd surface op, as the CLI does, in a fresh child process that counts SQL
statements (a ``sqlite3`` trace callback on every connection), peak Python allocation (``tracemalloc``), and
the files it opens under the scratch corpus (an audit hook, ``sys.addaudithook``).
A budget bounds the growth exponent ``k = log(m2 / m1) / log(N2 / N1)``: 0 is flat, 1 linear, 2 quadratic.
Budgets and their known-failure marks are data, in ``scripts/perf_budgets.toml``. Wall time and RSS are
reported as information only; both include tracemalloc's own overhead.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

BUDGETS = Path(__file__).with_name("perf_budgets.toml")
SIZES, FULL_SIZES = (500, 2000), (2000, 20000)

# --- corpus ------------------------------------------------------------------------------------------------

VOCAB = tuple(
    "sqlite vault index search schema capture rebuild session workspace token model cost query filter atlas vectors "
    "pricing lineage annotation tag device sync decoder harness embedding neighbour cursor follower render route "
    "budget scaling memory statement plan table column migration fixture property".split()
)
WORD_WEIGHTS = tuple(1 / (rank + 1) for rank in range(len(VOCAB)))  # Zipf: a few common words, a long tail
SEARCH_WORD = "atlas"  # mid-frequency: most sessions hold it, so a search ranks many matches
WORKSPACES = tuple(f"/work/{name}" for name in ("alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta"))
MODELS = ("claude-sonnet-4-5", "claude-opus-4-5", "claude-haiku-4-5", "claude-opus-4-6")
COMMANDS = ("pytest -q", "git status", "ls -la", "rg TODO src", "uv run ruff check")
MAX_TURNS, SMALL_TURNS, LARGE_SHARE = 120, 15, 0.03
NEW_SESSION = 10**9  # the one session ingest_one_new adds; outside every corpus, the same at every size
EPOCH = datetime(2025, 1, 1, tzinfo=UTC)


def session_sid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


DETAIL_REF = f"session:claude_code/{session_sid(0)}"  # the largest session: the same in every corpus


def session_turns(rng: random.Random, n: int) -> int:
    if n == 0:
        return MAX_TURNS  # the largest session is in every corpus, so per-session peaks match across sizes
    if n == NEW_SESSION:
        return 6
    if rng.random() < LARGE_SHARE:
        return rng.randint(MAX_TURNS // 4, MAX_TURNS)
    return min(SMALL_TURNS, 1 + int(rng.expovariate(1 / 3)))


def session_log(seed: int, n: int) -> tuple[Path, bytes, float]:
    """Session ``n``'s log: path under the home, bytes, and mtime.

    It depends on ``(seed, n)`` alone, so the smaller corpus is a prefix of the larger one.
    """
    rng = random.Random(f"{seed}:{n}")
    sid, workspace, model = session_sid(n), rng.choice(WORKSPACES), rng.choice(MODELS)
    at = EPOCH + timedelta(days=rng.randrange(365), seconds=rng.randrange(86_400))
    records: list[dict[str, Any]] = []

    def text(lo: int, hi: int) -> str:
        return " ".join(rng.choices(VOCAB, WORD_WEIGHTS, k=rng.randint(lo, hi)))

    def add(kind: str, message: dict[str, Any]) -> None:
        nonlocal at
        at += timedelta(seconds=rng.randint(2, 90))
        parent = records[-1]["uuid"] if records else None
        uid = f"{sid[-8:]}-{len(records):05d}"
        stamp = at.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        common = {"sessionId": sid, "cwd": workspace, "timestamp": stamp, "uuid": uid, "parentUuid": parent}
        records.append({"type": kind, **common, "message": message})

    def reply(content: list[dict[str, Any]], turn: int) -> None:
        usage = {"input_tokens": 200 + 50 * turn, "output_tokens": rng.randint(20, 900)}
        message = {"id": f"msg-{sid[-8:]}-{len(records)}", "role": "assistant", "model": model}
        add("assistant", {**message, "content": content, "usage": usage})

    for turn in range(session_turns(rng, n)):
        add("user", {"role": "user", "content": [{"type": "text", "text": text(5, 25)}]})
        answer = [{"type": "text", "text": text(10, 60)}]
        if rng.random() < 0.5:
            tool_id = f"tool-{sid[-8:]}-{turn}"
            name, args = (
                ("Read", {"file_path": f"{workspace}/src/{rng.choice(VOCAB)}.py"})
                if rng.random() < 0.5
                else ("Bash", {"command": rng.choice(COMMANDS)})
            )
            reply([*answer, {"type": "tool_use", "id": tool_id, "name": name, "input": args}], turn)
            result = {"type": "tool_result", "tool_use_id": tool_id, "content": text(10, 40)}
            add("user", {"role": "user", "content": [result]})
            answer = [{"type": "text", "text": text(5, 30)}]
        reply(answer, turn)
    data = b"".join(json.dumps(r, separators=(",", ":")).encode() + b"\n" for r in records)
    return Path(".claude", "projects", workspace.replace("/", "-"), f"{sid}.jsonl"), data, at.timestamp()


def write_logs(home: Path, seed: int, sessions: range | list[int]) -> None:
    """Write sessions' logs under ``home``, each with its last record's time as mtime (an idle, finished log)."""
    for n in sessions:
        rel, data, mtime = session_log(seed, n)
        path = home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, (mtime, mtime))


def put_old_names(vault_dir: Path, sessions: range) -> None:
    """Put beside each session's log what `siftd db import` puts there: another id, by which siftd.db knew it."""
    from rawcask import Vault

    from siftd.ids import OLD_NAMES, imported_source, session_ref
    from siftd.legacy.rows import read_rows

    vault, events = Vault(vault_dir, "perf"), ("id", "conversation_id", "kind", "timestamp", "external_id", "parent_id")
    harness = {"id": "h", "name": "claude_code", "source": None, "log_format": None, "display_name": None}
    for n in sessions:
        at = EPOCH.strftime("%Y-%m-%dT%H:%M:%SZ")
        said = {"id": f"old-{n}", "external_id": f"claude_code::{session_sid(n)}", "harness_id": "h", "started_at": at}
        said |= {"ended_at": None, "workspace_id": None, "branch": None}
        rows = {"harnesses": harness, "conversations": said, "events": dict.fromkeys(events)}
        tables = {name: {"columns": [*row], "rows": [[*row.values()]]} for name, row in rows.items()}
        tables["events"]["rows"] = []
        data = json.dumps({"v": 1, "user_version": 16, "tables": tables}).encode()
        assert [old.legacy_id for old in read_rows(data)] == [f"old-{n}"], "siftd reads what is put there"
        vault.put(imported_source(session_ref("claude_code", session_sid(n)), OLD_NAMES), data)


# --- child: one action in a fresh process -------------------------------------------------------------------

LITERAL = re.compile(r"'(?:[^']|'')*'|\b\d+(?:\.\d+)?\b")
TABLE_REF = re.compile(r"\b(?:FROM|JOIN)\s+(\w+)(?:\s+(?:AS\s+)?(\w+))?", re.IGNORECASE)


class Tracer:
    """A ``sqlite3`` trace callback: counts statements and keeps one example of each statement shape.

    SQLite marks a statement it runs inside another (an FTS5 shadow-table read, a trigger) with a ``-- `` prefix.
    Those are counted apart as ``nested``: siftd does not issue them, so ``statements`` leaves them out.
    """

    def __init__(self, keep_shapes: bool) -> None:
        self.count, self.nested, self.keep_shapes, self.shapes = 0, 0, keep_shapes, dict[str, str]()

    def __call__(self, sql: str) -> None:
        self.count += 1
        self.nested += sql.startswith("-- ")
        if self.keep_shapes:
            self.shapes.setdefault(" ".join(LITERAL.sub("?", sql).split()), sql)


class FileTracer:
    """An audit hook that counts the files and directories an action opens under the scratch corpus ``root``.

    ``file_opens`` counts ``open`` events: ``open()``, ``os.open`` (so ``tempfile.mkstemp``), and every pathlib
    read and write. Wrapping a descriptor that is already open (``os.fdopen``) raises the event with an int and is
    not counted. ``dir_scans`` counts ``os.scandir`` and ``os.listdir`` events, which ``os.walk``, ``glob`` and
    pathlib's ``iterdir``, ``glob`` and ``rglob`` all raise. It counts listings, not the entries they visit: a walk
    over a fixed set of directories is flat however many files they hold, so it is information, never a budget.

    Not counted, because they raise no audit event: ``os.stat`` (and so ``exists``, ``is_file`` and
    ``DirEntry.stat``), and the files SQLite opens from C (the database, its journal and WAL; ``statements`` covers
    SQLite's work). A fix that replaces opens with stats lowers ``file_opens`` and is invisible here.

    Only paths under ``root`` count: the interpreter, imports (some first made inside the action) and siftd's
    package data are not the corpus, and are the same at every size. ``armed`` brackets the action, so the
    harness's own walks of the work path (``tree_bytes``) do not count.
    """

    def __init__(self, root: Path) -> None:
        self.roots = tuple({str(root), os.path.realpath(root)})
        self.armed, self.opens, self.scans = False, 0, 0

    def under_root(self, path: Any) -> bool:
        if path is None:
            path = "."  # os.scandir() and os.listdir() with no argument list the working directory
        if not isinstance(path, (str, bytes, os.PathLike)):
            return False  # a descriptor: os.fdopen wraps a file already opened (and counted) by path
        full = os.path.abspath(os.fsdecode(path))
        return any(full == root or full.startswith(root + os.sep) for root in self.roots)

    def __call__(self, event: str, args: tuple[Any, ...]) -> None:
        if self.armed and event in ("open", "os.scandir", "os.listdir") and self.under_root(args[0]):
            if event == "open":
                self.opens += 1
            else:
                self.scans += 1


def tree_bytes(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.is_dir() else 0


def base_table_scans(conn: Any, shapes: dict[str, str]) -> list[dict[str, str]]:
    """Plan steps that ``SCAN`` a base table (not a virtual or FTS table), with the statement shape."""
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND sql NOT LIKE 'CREATE VIRTUAL%'"
        )
    }
    scans = []
    for shape, sql in sorted(shapes.items()):
        if not sql.lstrip().upper().startswith(("SELECT", "WITH")):
            continue
        names = {}
        for table, alias in TABLE_REF.findall(sql):
            names[table] = names[alias or table] = table
        for step in conn.execute(f"EXPLAIN QUERY PLAN {sql}"):
            if (scan := re.match(r"SCAN (\w+)", step[3])) and names.get(scan.group(1)) in tables:
                scans.append({"plan": step[3], "sql": shape})
    return scans


def most_memory() -> int:
    """The most this process had, in bytes. On Linux ru_maxrss says at least what the process had that started it."""
    import resource

    with contextlib.suppress(OSError):
        status = Path("/proc/self/status").read_text()
        return int(status.partition("VmHWM:")[2].split()[0]) * 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)


def child(spec: dict[str, Any]) -> dict[str, Any]:
    """Run one surface op and measure it. siftd is imported only after every connection gets the tracer."""
    import sqlite3
    import tracemalloc

    tracer, real_connect = Tracer(spec["explain"]), sqlite3.connect

    def connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn = real_connect(*args, **kwargs)
        conn.set_trace_callback(tracer)
        return conn

    sqlite3.connect = connect
    from faceplate import Caller, call

    from siftd.surface.ops import CallContext, build_faces

    work = Path(spec["work"])
    assert Path("~").expanduser() == work / "home", "harness discovery must stay inside the scratch home"
    ctx = CallContext(
        index_path=work / "index.db",
        vault_dir=work / "vault",
        annotations_dir=work / "annotations",
        vectors_dir=work / "vectors",
        legacy_db=work / "siftd.db",
        device="perf",
    )
    faces = build_faces(ctx)
    op = next(op for op in faces.ops if op.name == spec["op"])
    vault_before = tree_bytes(ctx.vault_dir)
    files = FileTracer(work)
    sys.addaudithook(files)

    tracemalloc.start()
    started = time.perf_counter()
    files.armed = True
    call(faces, op, spec["args"], source="json", caller=Caller("cli", ctx))
    files.armed = False
    wall_s = time.perf_counter() - started
    peak_alloc = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()

    out = {
        "statements": tracer.count - tracer.nested,
        "nested_statements": tracer.nested,
        "file_opens": files.opens,
        "dir_scans": files.scans,
        "peak_alloc": peak_alloc,
        "index_bytes": tree_bytes(ctx.index_path),
        "vault_growth": tree_bytes(ctx.vault_dir) - vault_before,
        "max_rss": most_memory(),
        "wall_s": round(wall_s, 3),
    }
    if spec["explain"]:
        conn = real_connect(f"file:{ctx.index_path}?mode=ro", uri=True)
        out["scans"] = base_table_scans(conn, tracer.shapes)
        conn.close()
    return out


def child_env(work: Path) -> dict[str, str]:
    """The child's environment: home, XDG dirs, device, and zone all inside the scratch work path."""
    home = work / "home"
    xdg = {"CONFIG": ".config", "DATA": ".local/share", "STATE": ".local/state", "CACHE": ".cache"}
    return {
        **os.environ,
        **{f"XDG_{kind}_HOME": str(home / sub) for kind, sub in xdg.items()},
        "HOME": str(home),
        "SIFTD_DEVICE": "perf",
        "TZ": "UTC",
        "PYTHONHASHSEED": "0",
    }


def run_child(work: Path, op: str, args: dict[str, Any], explain: bool = False) -> dict[str, Any]:
    spec = json.dumps({"work": str(work), "op": op, "args": args, "explain": explain})
    cmd = [sys.executable, str(Path(__file__).resolve()), "--child", spec]
    proc = subprocess.run(cmd, cwd=work, env=child_env(work), capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"{op} failed in {work}:\n{proc.stderr}")
    return json.loads(proc.stdout.splitlines()[-1])


# --- scenarios and their setup stages -----------------------------------------------------------------------


@dataclass(frozen=True)
class Scenario:
    name: str
    setup: str  # the stage the action starts from (see STAGES)
    op: str  # the siftd surface op the action calls, with the CLI's defaults
    args: dict[str, Any] = field(default_factory=dict)
    writes: tuple[str, ...] = ()  # durable sizes the action changes, reported with its measurements
    explain: bool = False  # EXPLAIN each statement shape and report base-table scans


SCENARIOS = (
    Scenario("capture", "logs", "capture", writes=("vault_growth",)),
    Scenario("recapture_unchanged", "vault", "capture", writes=("vault_growth",)),
    Scenario("rebuild", "vault", "rebuild", writes=("index_bytes",)),
    Scenario("ingest_one_new", "index_and_new_log", "ingest", writes=("vault_growth", "index_bytes")),
    Scenario("ingest_old_names", "index_and_old_names", "ingest", {"skip_capture": True}, writes=("index_bytes",)),
    Scenario("list", "index", "query", explain=True),
    Scenario("search", "index", "search", {"q": SEARCH_WORD}, explain=True),
    Scenario("detail", "index", "show", {"session_id": DETAIL_REF, "tools": True}, explain=True),
    Scenario("stats", "index", "stats", explain=True),
)
# Each stage is an earlier stage plus one step: a surface op run in a child, or what is written here.
STAGES = {
    "vault": ("logs", "capture"),
    "index": ("vault", "rebuild"),
    "index_and_new_log": ("index", "new log"),
    "index_and_old_names": ("index", "old names"),
}
COUNTS = ("statements", "nested_statements", "file_opens", "dir_scans")
MEASURED = (*COUNTS, "peak_alloc", "max_rss", "wall_s")
Pair = tuple[dict[str, Any], dict[str, Any]]  # one scenario's measurements at N1 and at N2


class Bench:
    """The scratch corpora: each stage is built once and saved, and every action starts from a fresh copy."""

    def __init__(self, root: Path, seed: int) -> None:
        self.root, self.seed = root, seed

    def restore(self, n: int, stage: str) -> Path:
        """Copy a saved stage to the size's one work path, so vault sources stay bound to the same log paths."""
        saved, work = self.saved(n, stage), self.root / str(n) / "work"
        shutil.rmtree(work, ignore_errors=True)
        shutil.copytree(saved, work)
        return work

    def path(self, n: int, stage: str) -> Path:
        return self.root / str(n) / "stages" / stage

    def saved(self, n: int, stage: str) -> Path:
        """The saved stage, built from the stage before it the first time it is asked for."""
        saved = self.path(n, stage)
        if saved.exists():
            return saved
        if stage == "logs":
            write_logs(saved / "home", self.seed, range(n))
            return saved
        before, step = STAGES[stage]
        work = self.restore(n, before)
        if step == "new log":
            write_logs(work / "home", self.seed, [NEW_SESSION])
        elif step == "old names":
            put_old_names(work / "vault", range(n))
        else:
            run_child(work, step, {})
        shutil.copytree(work, saved)
        return saved

    def measure(self, n: int, scenario: Scenario) -> dict[str, Any]:
        work = self.restore(n, scenario.setup)
        result = run_child(work, scenario.op, scenario.args, scenario.explain)
        for stage, step in STAGES.items():  # an action that is a stage's step leaves that stage: keep it
            if step == (scenario.setup, scenario.op) and not scenario.args and not self.path(n, stage).exists():
                shutil.copytree(work, self.path(n, stage))
        return {key: result[key] for key in (*MEASURED, *scenario.writes, "scans") if key in result}


# --- budgets ------------------------------------------------------------------------------------------------

BUDGETABLE = ("statements", "file_opens", "peak_alloc", "index_bytes", "vault_growth")
MET_MARKED = "met: the owner removes the mark"


@dataclass(frozen=True)
class Budget:
    scenario: str
    metric: str
    max_k: float
    known_failure: str | None = None  # a recorded gap: missing the budget is reported, not failed
    max_per_session: float | None = None  # also met when each added session costs at most this much


def load_budgets(path: Path = BUDGETS) -> list[Budget]:
    budgets = [Budget(**row) for row in tomllib.loads(path.read_text(encoding="utf-8"))["budget"]]
    names = {s.name for s in SCENARIOS}
    for b in budgets:
        if b.scenario not in names or b.metric not in BUDGETABLE:
            raise ValueError(f"{path.name}: no measurement {b.scenario}.{b.metric}")
    return budgets


def exponent(m1: float, m2: float, n1: int, n2: int) -> float:
    """The growth exponent k with ``m2 / m1 == (n2 / n1) ** k``; growth from zero is infinite."""
    if m1 == m2:
        return 0.0
    if m1 <= 0 or m2 <= 0:
        return math.inf if m2 > m1 else -math.inf
    return math.log(m2 / m1) / math.log(n2 / n1)


def per_session(m1: float, m2: float, n1: int, n2: int) -> float:
    """What one added session costs: the slope between the two sizes."""
    return (m2 - m1) / (n2 - n1)


def verdict(k: float, slope: float, budget: Budget, review: bool) -> tuple[str, bool]:
    """The verdict on one budget, and whether it fails the run. A budget is met by a small exponent, or, where it
    allows one, by a small cost per added session: bookkeeping of a few hundred bytes a session is linear and fine."""
    if k <= budget.max_k or (budget.max_per_session is not None and slope <= budget.max_per_session):
        return ("pass", False) if budget.known_failure is None else (MET_MARKED, review)
    return ("FAIL", True) if budget.known_failure is None else ("known failure", False)


def measure_row(sizes: tuple[int, int], scenario: str, metric: str, pair: Pair) -> dict[str, Any]:
    m1, m2 = pair[0][metric], pair[1][metric]
    k, slope = exponent(m1, m2, *sizes), per_session(m1, m2, *sizes)
    return {"scenario": scenario, "metric": metric, "values": [m1, m2], "k": k, "per_session": slope}


def evaluate(
    sizes: tuple[int, int], measured: dict[str, Pair], budgets: list[Budget], review: bool
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Budget rows, information rows, and the exit code."""
    rows, failed = [], False
    for b in budgets:
        if b.scenario in measured:  # a scenario left out of this run leaves its budgets unjudged
            row = measure_row(sizes, b.scenario, b.metric, measured[b.scenario])
            label, fails = verdict(row["k"], row["per_session"], b, review)
            limits = {"max_k": b.max_k, "max_per_session": b.max_per_session}
            rows.append({**row, **limits, "verdict": label, "known_failure": b.known_failure})
            failed |= fails
    budgeted = {(b.scenario, b.metric) for b in budgets}
    info = [
        measure_row(sizes, name, metric, pair)
        for name, pair in measured.items()
        for metric in pair[1]
        if metric != "scans" and (name, metric) not in budgeted
    ]
    return rows, info, int(failed)


# --- report -------------------------------------------------------------------------------------------------


def show(metric: str, value: float) -> str:
    if metric == "wall_s":
        return f"{value:.2f}s"
    if metric in COUNTS:
        return f"{int(value):,}"
    for unit in ("B", "K", "M"):
        if abs(value) < 1024:
            return f"{value:.0f}{unit}" if unit == "B" else f"{value:.1f}{unit}"
        value /= 1024
    return f"{value:.2f}G"


def show_k(k: float) -> str:
    return f"{k:.2f}" if math.isfinite(k) else ("inf" if k > 0 else "-inf")


def report(sizes: tuple[int, int], measured: dict[str, Pair], rows: list[dict], info: list[dict]) -> None:
    def cells(row: dict[str, Any]) -> str:
        values = " ".join(f"{show(row['metric'], v):>10}" for v in row["values"])
        return f"{row['scenario']:<20} {row['metric']:<17} {values} {show_k(row['k']):>6}"

    n1, n2 = sizes
    head = f"{'scenario':<20} {'metric':<17} {f'N={n1}':>10} {f'N={n2}':>10} {'k':>6}"
    print(f"growth exponent k = log(m2/m1) / log({n2}/{n1}): 0 flat, 1 linear, 2 quadratic\n")
    print(f"{head} {'budget':>8}  verdict")
    for row in rows:
        why = f" ({row['known_failure']})" if row["known_failure"] and row["verdict"] != "pass" else ""
        slope = row["max_per_session"]
        allowed = (
            ""
            if slope is None
            else (f"  [{show(row['metric'], row['per_session'])} a session, {show(row['metric'], slope)} allowed]")
        )
        print(f"{cells(row)} {'<= ' + str(row['max_k']):>8}  {row['verdict']}{why}{allowed}")
    print(f"\ninformation only, never budgeted\n{head}")
    for row in info:
        print(cells(row))
    print("\nbase-table scans in the read plans (information)")
    for name, pair in measured.items():
        for scan in pair[1].get("scans", []):
            print(f"  {name:<8} {scan['plan']:<44} {scan['sql'][:100]}")


def as_json(sizes: tuple[int, int], seed: int, measured: dict[str, Pair], rows: list, info: list, code: int) -> str:
    def finite(row: dict[str, Any]) -> dict[str, Any]:
        return {**row, "k": round(row["k"], 3) if math.isfinite(row["k"]) else show_k(row["k"])}

    body = {"sizes": sizes, "seed": seed, "budgets": [finite(r) for r in rows], "info": [finite(r) for r in info]}
    return json.dumps({**body, "measured": measured, "exit": code}, indent=2)


# --- selftest and entry point -------------------------------------------------------------------------------


def planted_opens(base: Path, n: int, per_session: bool) -> int:
    """``file_opens`` of a planted action over ``n`` sessions' files: one open each, or one in all.

    Noise the tracer must leave out grows with ``n`` in both: opens in a sibling directory that shares the root's
    name as a prefix, descriptors wrapped with ``os.fdopen``, and the harness's reads once the action is over.
    """
    root, sibling = base / f"n{n}", base / f"n{n}-sibling"
    for directory in (root, sibling):
        directory.mkdir(parents=True)
        for i in range(n):
            (directory / f"{i}.jsonl").write_bytes(b"{}\n")
    files = FileTracer(root)
    sys.addaudithook(files)  # a hook cannot be removed: disarmed, it counts nothing more
    files.armed = True
    for i in range(n if per_session else 1):
        (root / f"{i}.jsonl").read_bytes()
    for i in range(n):
        (sibling / f"{i}.jsonl").read_bytes()
    with open(root / "0.jsonl", "rb") as held:
        for _ in range(n):
            os.fdopen(os.dup(held.fileno()), "rb").close()
    files.armed = False
    for i in range(n):
        (root / f"{i}.jsonl").read_bytes()
    return files.opens


def planted_problems() -> list[str]:
    """A planted open per session misses a flat ``file_opens`` budget; a fixed number of opens meets it."""
    sizes, want = (50, 200), {"flat": "pass", "linear": "FAIL"}
    measured: dict[str, Pair] = {}
    with tempfile.TemporaryDirectory(prefix="siftd-perf-selftest-") as tmp:
        for shape in want:
            m1, m2 = (planted_opens(Path(tmp, shape), n, per_session=shape == "linear") for n in sizes)
            measured[shape] = ({"file_opens": m1}, {"file_opens": m2})
    rows, _, _ = evaluate(sizes, measured, [Budget(shape, "file_opens", 0.1) for shape in want], False)
    return [
        f"planted {row['scenario']} file_opens {row['values']}: {row['verdict']}, expected {want[row['scenario']]}"
        for row in rows
        if row["verdict"] != want[row["scenario"]]
    ]


def selftest() -> int:
    """The evaluator's teeth: synthetic flat, linear, and quadratic measurements against every verdict."""
    sizes, gap = (500, 2000), "a recorded gap"
    shapes = {"flat": (100, 100), "linear": (100, 400), "quadratic": (100, 1600), "zero": (0, 0), "from zero": (0, 5)}
    cases = [  # shape, max_k, known_failure, SIFTD_GATE_REVIEW, expected verdict, expected to fail the run
        ("flat", 0.05, None, False, "pass", False),
        ("zero", 0.05, None, False, "pass", False),
        ("linear", 1.1, None, False, "pass", False),
        ("linear", 0.3, None, False, "FAIL", True),
        ("quadratic", 1.1, None, False, "FAIL", True),
        ("from zero", 0.05, None, False, "FAIL", True),
        ("linear", 0.3, gap, False, "known failure", False),
        ("linear", 0.3, gap, True, "known failure", False),
        ("flat", 0.3, gap, False, MET_MARKED, False),
        ("flat", 0.3, gap, True, MET_MARKED, True),
    ]
    slopes = [  # linear growth of 0.2 a session, allowance per session, known_failure, expected verdict, fails
        (0.2, None, "pass", False),
        (0.1, None, "FAIL", True),
        (None, None, "FAIL", True),
        (0.2, gap, MET_MARKED, False),
        (0.1, gap, "known failure", False),
    ]
    problems = [
        f"exponent({shape}) = {k}, expected {want}"
        for shape, want in (("flat", 0.0), ("linear", 1.0), ("quadratic", 2.0), ("zero", 0.0), ("from zero", math.inf))
        if not math.isclose(k := exponent(*shapes[shape], *sizes), want)
    ]
    for shape, max_k, mark, review, want, want_fail in cases:
        m1, m2 = shapes[shape]
        rows, _, code = evaluate(sizes, {"s": ({"m": m1}, {"m": m2})}, [Budget("s", "m", max_k, mark)], review)
        if (rows[0]["verdict"], code) != (want, int(want_fail)):
            problems.append(f"{shape} k<={max_k} mark={mark!r} review={review}: {rows[0]['verdict']}, exit {code}")
    for allowance, mark, want, want_fail in slopes:
        budget = Budget("s", "m", 0.3, mark, allowance)
        rows, _, code = evaluate(sizes, {"s": ({"m": 100}, {"m": 400})}, [budget], False)
        if (rows[0]["verdict"], code) != (want, int(want_fail)):
            problems.append(f"linear, {allowance} a session allowed, mark={mark!r}: {rows[0]['verdict']}, exit {code}")
    problems += planted_problems()
    budgets = load_budgets()  # the real budgets file parses and names only measured scenarios and metrics
    print(
        "\n".join(problems)
        or f"selftest: {len(cases) + len(slopes)} verdicts, 5 exponents, planted flat and linear file_opens, "
        f"and {len(budgets)} budgets ok"
    )
    return int(bool(problems))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="./dev perf", description="Scaling-shape budgets on a synthetic corpus.")
    parser.add_argument(
        "scenarios", nargs="*", metavar="scenario", help=f"any of: {', '.join(s.name for s in SCENARIOS)}"
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help=f"N = {FULL_SIZES[0]} and {FULL_SIZES[1]} (default {SIZES[0]} and {SIZES[1]})",
    )
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    parser.add_argument("--selftest", action="store_true", help="check the budget evaluator on synthetic shapes")
    parser.add_argument("--keep", action="store_true", help="keep the scratch corpora and print where")
    parser.add_argument("--seed", type=int, default=0, help="corpus seed (default 0)")
    parser.add_argument("--child", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.child:
        print(json.dumps(child(json.loads(args.child))))
        return 0
    if args.selftest:
        return selftest()
    if unknown := set(args.scenarios) - {s.name for s in SCENARIOS}:
        parser.error(f"unknown scenario(s): {', '.join(sorted(unknown))}")

    budgets, sizes = load_budgets(), FULL_SIZES if args.full else SIZES
    chosen = [s for s in SCENARIOS if not args.scenarios or s.name in args.scenarios]
    root, started = Path(tempfile.mkdtemp(prefix="siftd-perf-")), time.perf_counter()
    try:
        bench, by_size = Bench(root, args.seed), {}
        for n in sizes:
            for scenario in chosen:
                print(f"perf: N={n} {scenario.name}", file=sys.stderr)
                by_size[n, scenario.name] = bench.measure(n, scenario)
    finally:
        if args.keep:
            print(f"perf: scratch corpora kept at {root}", file=sys.stderr)
        else:
            shutil.rmtree(root, ignore_errors=True)

    measured = {s.name: (by_size[sizes[0], s.name], by_size[sizes[1], s.name]) for s in chosen}
    rows, info, code = evaluate(sizes, measured, budgets, os.environ.get("SIFTD_GATE_REVIEW") == "1")
    if args.json:
        print(as_json(sizes, args.seed, measured, rows, info, code))
    else:
        report(sizes, measured, rows, info)
        print(f"\nperf: {time.perf_counter() - started:.0f}s, exit {code}")
    return code


if __name__ == "__main__":
    sys.exit(main())
