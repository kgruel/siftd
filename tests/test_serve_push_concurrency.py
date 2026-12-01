"""A push must not own the server's event loop, and must not queue behind itself.

At production scale the merge, the push-log write and the stats-cache refresh take
seconds to minutes. All three used to run synchronously inside an ``async def``
handler, so a push stalled every other request for its duration — health checks,
the dashboard, and the other machine's push. These tests make a push slow on
purpose (a patched ``receive_database`` that blocks on an event) rather than
relying on a corpus big enough to be slow, and then ask the server for something
else while it is in there.

The health-check and parallel-push tests run against a real server on localhost.
The cancellation test uses an in-process ASGI transport so it can cancel the
request task directly.
"""

import asyncio
import socket
import sqlite3
import threading
import time
from contextlib import closing

import httpx
import pytest

pytest.importorskip("litestar")

pytestmark = pytest.mark.serve

from litestar.testing import AsyncTestClient

from siftd.serve.app import create_app

SLICE_BYTES = b"x" * 64
HEADERS = {"Content-Type": "application/octet-stream"}


def _make_team_db(path):
    from siftd.storage.sqlite import create_database

    create_database(path).close()
    return path


class _BlockingReceive:
    """Stand-in for ``receive_database``: records overlap, blocks on demand."""

    def __init__(self, *, hold: float = 0.0) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.hold = hold
        self.entered: list[float] = []
        self.left: list[float] = []
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()

    def __call__(self, source, target, **kwargs):  # noqa: ANN001, ARG002
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.entered.append(time.monotonic())
        self.started.set()
        try:
            if self.hold:
                time.sleep(self.hold)
            else:
                self.release.wait(10)
            with self._lock:
                self.left.append(time.monotonic())
            return {"status": "merged", "conversations": 1}
        finally:
            with self._lock:
                self.active -= 1


@pytest.fixture
def patch_push(monkeypatch):
    """Install a blocking receive_database; returns a factory."""

    def install(**kwargs):
        fake = _BlockingReceive(**kwargs)
        monkeypatch.setattr("siftd.api.receive.receive_database", fake)
        monkeypatch.setattr("siftd.serve.routes._record_push_log", lambda *a, **k: None)
        monkeypatch.setattr("siftd.serve.auth.require_write", lambda _request: None)
        return fake

    return install


@pytest.fixture
def live_server(tmp_path, monkeypatch):
    """A real uvicorn server on localhost, so requests can actually overlap."""
    uvicorn = pytest.importorskip("uvicorn")
    monkeypatch.setattr("siftd.serve.auth.require_write", lambda _request: None)

    db = _make_team_db(tmp_path / "team.db")
    app = create_app(db_path=db, auth_config=None)

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, name="siftd-serve-test", daemon=True)
    thread.start()

    base = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 30
    while True:
        try:
            if httpx.get(f"{base}/api/v1/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            raise AssertionError("the test server never became ready")
        time.sleep(0.02)

    try:
        yield base
    finally:
        server.should_exit = True
        thread.join(15)


def test_a_health_check_answers_while_a_push_merges(live_server, patch_push):
    fake = patch_push()
    outcome = {}

    def push():
        outcome["response"] = httpx.post(
            f"{live_server}/api/v1/push", content=SLICE_BYTES, headers=HEADERS, timeout=30,
        )

    pusher = threading.Thread(target=push, daemon=True)
    pusher.start()
    assert fake.started.wait(10), "the merge never started"

    started = time.monotonic()
    health = httpx.get(f"{live_server}/api/v1/health", timeout=10)
    health_ms = (time.monotonic() - started) * 1000
    listing = httpx.get(f"{live_server}/api/v1/conversations", timeout=10)
    stats = httpx.get(f"{live_server}/api/v1/stats", timeout=10)

    assert health.status_code == 200
    assert listing.status_code == 200
    assert stats.status_code == 200
    assert pusher.is_alive(), "the merge should still be in flight"
    # A push that owned the loop would hold these until it finished. The bound is
    # generous (a remote health check is single-digit ms) but far below the merge.
    assert health_ms < 300, f"health took {health_ms:.0f} ms behind a push"

    fake.release.set()
    pusher.join(30)
    assert outcome["response"].status_code == 200
    assert outcome["response"].json()["status"] == "merged"


def test_two_pushes_are_serialized_and_both_succeed(live_server, patch_push):
    fake = patch_push(hold=0.2)
    results = {}

    def push(i):
        results[i] = httpx.post(
            f"{live_server}/api/v1/push", content=SLICE_BYTES, headers=HEADERS, timeout=30,
        )

    pushers = [threading.Thread(target=push, args=(i,), daemon=True) for i in range(2)]
    for t in pushers:
        t.start()
    for t in pushers:
        t.join(30)

    assert [results[i].status_code for i in range(2)] == [200, 200]
    assert all(results[i].json()["status"] == "merged" for i in range(2))
    # Serialized: one merge at a time, so neither push ever saw the other holding
    # the target database (which would have surfaced through _database_busy as 503).
    assert fake.max_active == 1
    assert fake.entered == sorted(fake.entered)
    assert fake.left == sorted(fake.left)
    assert fake.entered[1] >= fake.left[0]


def test_cancelled_push_holds_merge_lock_until_upload_cleanup(tmp_path, monkeypatch):
    from siftd.serve import routes

    async def scenario():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        second_arrived = asyncio.Event()
        release = threading.Event()
        sources = []

        class ObservedLock(asyncio.Lock):
            async def acquire(self):
                if sources:
                    self.locked_when_second_arrived = self.locked()
                    second_arrived.set()
                return await super().acquire()

        def receive(source, target, **kwargs):
            sources.append(source)
            if len(sources) == 1:
                loop.call_soon_threadsafe(started.set)
                assert release.wait(15), "the test never released the first merge"
                assert source.read_bytes() == SLICE_BYTES
            else:
                assert not sources[0].exists(), "the first upload still belongs to its worker"
            return {"status": "merged", "conversations": 1}

        monkeypatch.setattr(routes.tempfile, "tempdir", str(tmp_path))
        monkeypatch.setattr(routes, "_record_push_log", lambda *a, **k: None)
        monkeypatch.setattr("siftd.api.receive.receive_database", receive)
        monkeypatch.setattr("siftd.api.stats.invalidate_stats_cache", lambda _: None)

        app = create_app(db_path=tmp_path / "team.db", rate_limit_per_minute=None)
        lock = ObservedLock()
        app.state["push_lock"] = lock
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            def push():
                return client.post("/api/v1/push", content=SLICE_BYTES, headers=HEADERS)

            first = asyncio.create_task(push())
            second = None
            try:
                await asyncio.wait_for(started.wait(), 5)
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(first, 5)
                assert sources[0].is_file(), "the request removed the active worker's upload"

                second = asyncio.create_task(push())
                await asyncio.wait_for(second_arrived.wait(), 5)
                assert lock.locked_when_second_arrived
            finally:
                release.set()
                first.cancel()
                await asyncio.gather(first, return_exceptions=True)
                if second is not None:
                    await asyncio.wait_for(second, 5)

            assert second.result().status_code == 200
            assert len(sources) == 2
            assert not list(tmp_path.glob("siftd-serve-push-*"))

    asyncio.run(scenario())


def test_the_push_invalidates_stats_cache_without_sweeping(tmp_path, monkeypatch):
    """A push drops cached stats in memory instead of sweeping stats inline."""
    from siftd.api.stats import get_cached_stats, invalidate_stats_cache

    db = _make_team_db(tmp_path / "team.db")
    invalidate_stats_cache(db)
    get_cached_stats(db)  # populate cache before push

    sweeps = []

    def fail_if_swept(*_args, **_kwargs):
        sweeps.append(1)
        raise AssertionError("push must not sweep stats")

    monkeypatch.setattr("siftd.api.stats.get_stats", fail_if_swept)
    monkeypatch.setattr("siftd.serve.auth.require_write", lambda _request: None)
    monkeypatch.setattr("siftd.serve.routes._record_push_log", lambda *a, **k: None)
    monkeypatch.setattr(
        "siftd.api.receive.receive_database",
        lambda *_a, **_k: {"status": "merged", "conversations": 1},
    )

    async def scenario():
        app = create_app(db_path=db, auth_config=None)
        async with AsyncTestClient(app) as client:
            return await client.post("/api/v1/push", content=SLICE_BYTES, headers=HEADERS)

    response = asyncio.run(scenario())
    assert response.status_code == 200
    assert sweeps == []

    # The cache entry was dropped, so the next read recomputes.
    with pytest.raises(AssertionError, match="push must not sweep stats"):
        get_cached_stats(db)
    invalidate_stats_cache(db)


def test_the_stats_route_reads_through_the_cache(tmp_path, monkeypatch):
    """Repeat /api/v1/stats requests hit the process-local cache without resweeping."""
    from siftd.api.stats import get_cached_stats, invalidate_stats_cache

    db = _make_team_db(tmp_path / "team.db")
    invalidate_stats_cache(db)
    get_cached_stats(db)

    def boom(*_args, **_kwargs):
        raise AssertionError("/api/v1/stats swept instead of reading the cache")

    monkeypatch.setattr("siftd.api.stats.get_stats", boom)

    async def scenario():
        app = create_app(db_path=db, auth_config=None)
        async with AsyncTestClient(app) as client:
            return await client.get("/api/v1/stats")

    response = asyncio.run(scenario())
    assert response.status_code == 200
    assert response.json()["counts"]["conversations"] == 0
    invalidate_stats_cache(db)


def test_a_stale_cache_is_recomputed_not_served(tmp_path, monkeypatch):
    """Read-through never widens the freshness contract: a write invalidates."""
    from siftd.api.stats import get_cached_stats, invalidate_stats_cache

    db = _make_team_db(tmp_path / "team.db")
    invalidate_stats_cache(db)
    get_cached_stats(db)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA user_version = 16")
        conn.commit()
    # Touch the file so its mtime no longer matches the cached stamp.
    time.sleep(0.01)
    db.touch()

    from siftd.api import stats as stats_module

    real_get_stats = stats_module.get_stats
    seen = []

    def recording(*args, **kwargs):
        seen.append(1)
        return real_get_stats(*args, **kwargs)

    monkeypatch.setattr("siftd.api.stats.get_stats", recording)

    async def scenario():
        app = create_app(db_path=db, auth_config=None)
        async with AsyncTestClient(app) as client:
            return await client.get("/api/v1/stats")

    assert asyncio.run(scenario()).status_code == 200
    assert seen, "a pushed-to database must not be served from the old cache"
    invalidate_stats_cache(db)
