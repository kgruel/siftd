"""Progress events from push and pull, including real HTTP request bodies sent to a fake peer."""

from __future__ import annotations

import sys
from itertools import accumulate
from types import SimpleNamespace

import httpx
import pytest
from conftest import make_db
from fakes.push_receiver import PushReceiver

from siftd.api.sync import (
    SyncError,
    _PushProgress,
    sync_pull,
    sync_push,
)
from siftd.domain.progress import ByteCount, ProgressEvent
from siftd.domain.sync import SyncRemote
from siftd.storage.sqlite import open_database


def _remote(path="http://srv", name="t", host=None, **kw):
    return SyncRemote(name=name, path=path, host=host, **kw)


def _db(tmp_path, name="l.db"):
    p = tmp_path / name
    open_database(p).close()
    return p


# --- _PushProgress (the accumulator) ---------------------------------------


class TestPushProgressAccumulator:
    def test_start_paints_the_empty_bar(self):
        seen: list[ProgressEvent] = []
        p = _PushProgress(seen.append, windows_total=3)
        p.start()
        assert len(seen) == 1
        assert seen[0].group == "windows"
        assert seen[0].index == 0 and seen[0].total == 3
        assert seen[0].terminal is True

    def test_window_done_advances_index_and_tally(self):
        seen: list[ProgressEvent] = []
        p = _PushProgress(seen.append, windows_total=2)
        p.window_done(5, 100)
        p.window_done(3, 50)
        assert [e.index for e in seen] == [1, 2]
        assert seen[-1].total == 2
        assert seen[-1].tally == {"conversations": 8, "bytes": 150}

    def test_bisecting_flips_total_to_none_for_the_rest(self):
        seen: list[ProgressEvent] = []
        p = _PushProgress(seen.append, windows_total=4)
        p.window_done(2, 20)
        assert seen[-1].total == 4  # determinate before bisection
        p.bisecting()
        assert seen[-1].total is None  # the sweep flip
        p.window_done(1, 10)
        assert seen[-1].total is None  # stays indeterminate after a split
        assert seen[-1].tally == {"conversations": 3, "bytes": 30}

    def test_none_sink_is_a_noop(self):
        p = _PushProgress(None, windows_total=1)
        p.start()
        p.window_done(1, 1)  # must not raise

    def test_faulty_sink_never_propagates(self):
        def boom(_ev):
            raise RuntimeError("render exploded")

        p = _PushProgress(boom, windows_total=1)
        p.start()          # swallows, disables the sink
        p.window_done(1, 1)  # no further calls, no raise

    def test_done_emits_a_terminal_done_matching_the_final_window(self):
        # finding #2: push must emit a resolved (done) frame so the bar deposited
        # into scrollback shows ✓, not a spinner. The fields match the last
        # window_done so the renderer only swaps the glyph.
        seen: list[ProgressEvent] = []
        p = _PushProgress(seen.append, windows_total=2)
        p.window_done(5, 100)
        p.window_done(3, 50)
        p.done()
        assert seen[-1].status == "done"
        assert seen[-1].terminal is True
        assert seen[-1].index == 2  # the last window's index
        assert seen[-1].tally == {"conversations": 8, "bytes": 150}

    def test_done_after_bisection_stays_indeterminate(self):
        seen: list[ProgressEvent] = []
        p = _PushProgress(seen.append, windows_total=3)
        p.bisecting()
        p.done()
        assert seen[-1].status == "done" and seen[-1].total is None


# --- sync_push loop-level emission -----------------------------------------


class TestSyncPushEmitsProgress:
    def test_single_window_emits_start_and_window_done(self, tmp_path, monkeypatch):
        seen: list[ProgressEvent] = []
        monkeypatch.setattr("siftd.api.sync._preflight_http", lambda *a: None)
        monkeypatch.setattr(
            "siftd.api.sync._post_window_with_bisect",
            lambda *a, **kw: (True, 7, 140, None),
        )
        monkeypatch.setattr("siftd.config_sync.get_sync_remote", lambda n: {})
        monkeypatch.setattr("siftd.config_sync.get_sync_timeouts", lambda n, k: (5, 30))
        monkeypatch.setattr("siftd.config_sync.update_last_push", lambda *a, **k: None)
        from siftd.api.auth import AuthError
        monkeypatch.setattr(
            "siftd.api.auth.acquire_token",
            lambda *a: (_ for _ in ()).throw(AuthError("no-auth")),
        )
        _patch_httpx(monkeypatch)

        db = make_db(tmp_path / "push.db", conversations=[{"external_id": "one"}])
        result = sync_push(db, _remote(), on_progress=seen.append)
        assert result.conversations == 7
        # start (index 0) → window completing (index 1) → done (the resolved ✓).
        assert seen[0].index == 0
        assert seen[-1].status == "done"  # finding #2: push resolves the bar
        assert seen[-1].index == 1
        assert seen[-1].tally == {"conversations": 7, "bytes": 140}
        assert all(e.total == 1 for e in seen)  # no bisection → determinate


@pytest.mark.parametrize("split", [False, True], ids=["accepted", "bisected"])
def test_push_reports_upload_phases_and_settles_with_delivered_tally(tmp_path, monkeypatch, split):
    events: list[ProgressEvent] = []
    phases_at_receiver = []

    def respond(upload):
        # The body is already at the receiver, but no response has been sent.
        phases_at_receiver.append([event.message for event in events if event.message])
        return httpx.Response(413 if split and len(upload.ids) == 2 else 200, json={"status": "ok"})

    receiver = PushReceiver(monkeypatch, tmp_path, respond)
    db = make_db(tmp_path / "push.db", conversations=[
        {"external_id": "a", "prompt_text": "x" * (2_500_000)},
        {"external_id": "b"},
    ])
    result = sync_push(db, _remote(path=receiver.url), on_progress=events.append)
    ids = [upload.ids for upload in receiver.uploads]
    assert ids[0] == {"a", "b"}
    if split:
        assert len(ids) == 3 and set(ids[1:]) == {frozenset({"a"}), frozenset({"b"})}
        accepted = receiver.uploads[1:]
    else:
        assert len(ids) == 1
        accepted = receiver.uploads
    assert all(upload.size == upload.declared_size for upload in receiver.uploads)

    previous = 0
    for upload, snapshot in zip(receiver.uploads, phases_at_receiver, strict=True):
        phases = snapshot[previous:]
        previous = len(snapshot)
        # The total may flip to indeterminate while still showing the prior phase.
        slicing, *updates, merging = phases[phases.index("slicing"):]
        assert (slicing, merging) == ("slicing", "remote merging")
        assert updates == [
            f"uploading {100 * sent // upload.size}%" for sent in accumulate(upload.chunk_sizes)
        ]
    assert len(receiver.uploads[0].chunk_sizes) > 1

    total_bytes = sum(upload.size for upload in accepted)
    assert result.conversations == 2 and result.size_bytes == total_bytes
    assert events[0].index == 0 and events[0].total == 1 and events[0].terminal
    if split:
        first_indeterminate = next(i for i, event in enumerate(events) if event.total is None)
        assert all(event.total is None for event in events[first_indeterminate:])
    else:
        assert all(event.total == 1 for event in events)
    assert events[-2] == ProgressEvent(group="windows", index=1, total=None if split else 1,
                                      tally={"conversations": 2, "bytes": total_bytes}, terminal=True)
    assert events[-1] == ProgressEvent(group="windows", index=1, total=None if split else 1, status="done",
                                      tally={"conversations": 2, "bytes": total_bytes}, terminal=True)
    assert isinstance(events[-1].tally["bytes"], ByteCount)


# --- sync_pull single sweep bracket ----------------------------------------


class TestSyncPullEmitsProgress:
    def test_emits_progress_then_done(self, tmp_path, monkeypatch):
        seen: list[ProgressEvent] = []
        monkeypatch.setattr(
            "siftd.api.sync._pull_http", lambda *a, **k: (4, 200)
        )
        monkeypatch.setattr("siftd.config_sync.update_last_pull", lambda *a, **k: None)
        result = sync_pull(_db(tmp_path), _remote(), on_progress=seen.append)
        assert result.conversations == 4
        assert seen[0].status == "progress" and seen[0].total is None  # always a sweep
        assert seen[-1].status == "done"
        assert seen[-1].tally == {"conversations": 4, "bytes": 200}

    def test_error_emits_error_event_and_reraises(self, tmp_path, monkeypatch):
        seen: list[ProgressEvent] = []
        monkeypatch.setattr(
            "siftd.api.sync._pull_http",
            lambda *a, **k: (_ for _ in ()).throw(SyncError("boom")),
        )
        with pytest.raises(SyncError):
            sync_pull(_db(tmp_path), _remote(), on_progress=seen.append)
        assert seen[-1].status == "error"


# --- httpx mock harness (mirrors test_sync.py) -----------------------------


class _HTTPStatusError(Exception):
    def __init__(self, response):
        self.response = response


class _ConnectError(Exception):
    pass


class _Client:
    """Context-manager stand-in — push tests mock the window poster, so the
    client's own methods are never reached; it only needs to enter/exit."""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class _Timeout:
    def __init__(self, connect=None, read=None, write=None, pool=None):
        pass


def _patch_httpx(monkeypatch):
    fake = SimpleNamespace(
        Client=lambda **kw: _Client(),
        Timeout=_Timeout,
        HTTPStatusError=_HTTPStatusError,
        ConnectError=_ConnectError,
    )
    monkeypatch.setitem(sys.modules, "httpx", fake)
