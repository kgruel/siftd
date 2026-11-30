"""The push route end to end, with the health check a second machine is polling.

`bench/server_scale.py servepush` measures the blocking half of a push in
process. This measures the thing S6a is about: the *server* — a real uvicorn on
localhost over a copy of the production database — answering other requests while
a push is in flight. Before S6a the merge ran inside an ``async def`` handler, so
every health check issued during a push waited for that push (measured: the
health p100 equals the push's duration).

Two numbers per push:

* ``push wall`` — how long the pushing client waited.
* ``health p50/p95/p100 during push`` — what a second client saw while it did.

Usage:

    .venv/bin/python bench/serve_push.py [--runs 2] [--replace] [--base-url URL]

Without ``--base-url`` it starts one server on a scratch copy of
``bench/runs/anchor-server`` (never the anchor itself) and stops it. Each run
pushes a *different* conversation, so runs after the first are replacements of an
already-present corpus rather than cold-target merges.
"""

from __future__ import annotations

import argparse
import socket
import statistics
import sys
import threading
import time
from pathlib import Path

import httpx

BENCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = BENCH_DIR.parent
sys.path.insert(0, str(BENCH_DIR))
sys.path.insert(0, str(REPO_ROOT / "src"))

from server_scale import (  # noqa: E402 — bench-internal, after the path setup
    SCRATCH,
    SERVER_DB,
    SERVER_EMBED_DB,
    push_slice,
    scratch_copy,
)


def start_server(db_path: Path):
    """uvicorn on a loopback port, serving ``db_path``; returns (server, base_url)."""
    import uvicorn

    from siftd.serve.app import create_app

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    app = create_app(db_path=db_path, auth_config=None)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, name="bench-serve", daemon=True)
    thread.start()

    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base}/api/v1/health", timeout=2).status_code == 200:
                return server, thread, base
        except httpx.HTTPError:
            time.sleep(0.05)
    raise SystemExit("the bench server never became ready")


def poll_health(base: str, stop: threading.Event, latencies: list[float]) -> None:
    while not stop.is_set():
        started = time.perf_counter()
        try:
            httpx.get(f"{base}/api/v1/health", timeout=600)
        except httpx.HTTPError:
            pass
        latencies.append((time.perf_counter() - started) * 1000)
        stop.wait(0.02)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--replace", action="store_true", help="push a conversation that already exists")
    parser.add_argument("--base-url", default=None, help="use an already-running server")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args(argv)

    if args.base_url:
        server = thread = None
        base = args.base_url
    else:
        if not SERVER_DB.exists():
            raise SystemExit(f"no production pull at {SERVER_DB}")
        if SERVER_EMBED_DB.exists():
            print(f"note: {SERVER_EMBED_DB.name} exists; only the main database is served here")
        db = scratch_copy("serve-push")
        server, thread, base = start_server(db)
        print(f"serving {db} ({db.stat().st_size / 1e9:.1f} GB) at {base}")

    try:
        for run in range(args.runs):
            source = push_slice(args.replace, f"serve{run}")
            payload = source.read_bytes()
            latencies: list[float] = []
            stop = threading.Event()
            poller = threading.Thread(target=poll_health, args=(base, stop, latencies), daemon=True)
            poller.start()
            time.sleep(0.2)  # a couple of pre-push samples in the same list

            started = time.perf_counter()
            response = httpx.post(
                f"{base}/api/v1/push", content=payload,
                headers={"Content-Type": "application/octet-stream"}, timeout=1800,
            )
            push_ms = (time.perf_counter() - started) * 1000
            stop.set()
            poller.join(30)

            health = [ms for ms in latencies[: len(latencies) - 1]]
            band = (
                f"p50 {statistics.median(health):6.1f}  p95 {sorted(health)[int(len(health) * 0.95)]:6.1f}"
                f"  max {max(health):6.1f}"
                if health else "no samples"
            )
            print(
                f"\npush {run + 1} ({len(payload) / 1e3:.0f} kB): {response.status_code} "
                f"{response.json()} in {push_ms / 1000:.1f} s"
            )
            print(f"  health checks during it: {len(health)}  {band}  (ms)")

        # The stats refresh the route scheduled is what the next dashboard read
        # finds; report the read it replaces.
        started = time.perf_counter()
        stats = httpx.get(f"{base}/api/v1/stats", timeout=600)
        print(
            f"\n/api/v1/stats after the pushes: {stats.status_code} in "
            f"{(time.perf_counter() - started) * 1000:.0f} ms"
        )
    finally:
        if server is not None:
            server.should_exit = True
            thread.join(60)
        if not args.keep and not args.base_url:
            import shutil

            shutil.rmtree(SCRATCH / "serve-push.db", ignore_errors=True)
            for suffix in ("", "-wal", "-shm"):
                Path(str(SCRATCH / "serve-push.db") + suffix).unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
