"""Tests for the generic ProgressEvent consumer (output/progress_view.py).

Covers both block shapes, the indeterminate sweep, tally cells, and the
degrade gate — the consumer is the single ``LiveRegion``-driven reader every
action command will share. The renderer mechanism itself is painted's; here we
pin that the consumer folds the event stream into the right block and respects
the gate.
"""

from __future__ import annotations

import io

import pytest
from fakes.terminal import FakeTTY, block_text

from siftd.domain.progress import ProgressEvent
from siftd.output.live import TICK, LiveRegion
from siftd.output.progress_view import ProgressConsumer


@pytest.fixture(autouse=True)
def _themed():
    """The consumer reaches into domain_styles(); run under the siftd theme."""
    from painted import use_theme

    from siftd.output.theme import siftd_theme

    with use_theme(siftd_theme):
        yield


def test_determinate_in_flight_carries_the_shimmer_tier():
    # The dc.html loading + sweep: an in-flight determinate bar is the LIVE role's
    # fill with the body tone sweeping across it. A progress bar is chrome in
    # motion, so it takes the live role and never the kept glow (the theme is
    # applied by the autouse fixture).
    from siftd.output.theme import body_style, kept_style, live_style

    c = ProgressConsumer(shape="bars", bar_width=24, label_width=8)
    c.feed(ProgressEvent(group="claude", index=12, total=24))
    fgs = {cell.style.fg for row in c._block()._rows for cell in row}
    assert body_style().fg in fgs   # the shimmer window is present
    assert live_style().fg in fgs   # riding the live fill
    assert kept_style().fg not in fgs  # chrome never glows


def test_bar_tallies_and_counts_align_in_first_seen_order():
    progress = ProgressConsumer(shape="bars", bar_width=10, label_width=8)
    progress.feed(ProgressEvent(group="zzz", index=5, total=9, tally={"new": 3, "skip": 2}))
    progress.feed(ProgressEvent(group="aaa", index=120, total=400, tally={"new": 1000}, status="error"))
    first, second = block_text(progress._block()).splitlines()
    assert "zzz" in first and "aaa" in second
    assert "    5/9" in first and "120/400" in second
    assert "new    3" in first and "new 1000" in second
    assert "skip 2" in first and "✗" in second


def test_push_bisection_changes_a_known_total_into_a_sweep_then_a_full_bar():
    progress = ProgressConsumer(shape="bars", bar_width=20, label_width=8, heartbeat=None)
    progress.feed(ProgressEvent(group="windows", index=1, total=3, message="uploading 43%"))
    assert "1/3" in block_text(progress._block())
    progress.feed(ProgressEvent(group="windows", index=1, total=None, tally={"conversations": 30}))
    sweeping = block_text(progress._block())
    assert "windows" in sweeping and "conversations 30" in sweeping
    assert "/" not in sweeping and "%" not in sweeping  # No fraction or stale phase.
    progress.feed(ProgressEvent(group="windows", total=None, status="done"))
    settled = block_text(progress._block())
    assert "✓" in settled and settled.count("━") == 20
    assert "⠋" not in settled


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_sweep_window_advances_with_wall_time_not_events():
    # The frame is wall-clock driven: with no further events, advancing the
    # clock moves the lit window (a blocked producer must not freeze it) …
    clock = _Clock()
    c = ProgressConsumer(shape="bars", bar_width=20, label_width=8, clock=clock, heartbeat=None)
    c.feed(ProgressEvent(group="windows", total=None))
    first = block_text(c._block())
    clock.t += 6 * TICK
    assert block_text(c._block()) != first
    # … and a burst of events with the clock still does not.
    frozen = block_text(c._block())
    for _ in range(50):
        c.feed(ProgressEvent(group="windows", total=None))
    assert block_text(c._block()) == frozen


def test_spinner_turns_with_wall_time():
    clock = _Clock()
    c = ProgressConsumer(shape="steps", clock=clock, heartbeat=None)
    c.feed(ProgressEvent(group="g", message="merge", status="progress"))
    glyphs = set()
    for _ in range(4):
        glyphs.add(block_text(c._block()).strip()[0])
        clock.t += TICK
    assert len(glyphs) == 4  # a different spinner frame each tick


def test_in_flight_bar_shows_phase_message_and_clears_it():
    c = ProgressConsumer(shape="bars", bar_width=10, label_width=8, heartbeat=None)
    c.feed(ProgressEvent(group="windows", index=1, total=3, message="uploading 43%"))
    assert "uploading 43%" in block_text(c._block())
    c.feed(ProgressEvent(group="windows", index=2, total=3))
    assert "uploading" not in block_text(c._block())


def test_phase_message_is_truncated_to_the_terminal_width(monkeypatch):
    from painted.core._text_width import display_width

    monkeypatch.setenv("COLUMNS", "70")
    c = ProgressConsumer(shape="bars", bar_width=10, label_width=8, heartbeat=None)
    c.feed(ProgressEvent(group="windows", index=1, total=3, tally={"n": 1}, message="x" * 200))
    line = block_text(c._block()).rstrip("\n")
    assert display_width(line) <= 70
    assert "…" in line


def test_heartbeat_repaints_without_producer_events_and_joins_on_exit(paint_log):
    region = LiveRegion(stream=FakeTTY())
    with ProgressConsumer(shape="bars", live=region, heartbeat=0.01) as progress:
        progress.feed(ProgressEvent(group="g", index=1, total=4, terminal=True))
        renderer = paint_log[0]
        renderer.painted.clear()
        assert renderer.painted.wait(2), "no heartbeat repaint without a producer event"
        worker = region._hb_thread
        assert worker is not None and worker.is_alive()
    assert region._hb_thread is None and not worker.is_alive()
    assert renderer.finalized is not None and "1/4" in block_text(renderer.finalized)


@pytest.mark.parametrize(("status", "message", "display"), [
    ("progress", None, "step..."),
    ("progress", "merge", "merge..."),
    ("done", "merge: 2 merged", "✓ merge: 2 merged"),
    ("error", "a: boom", "✗ a: boom"),
    ("skipped", "b: nothing to do", "b: nothing to do"),
])
def test_step_status_renders_message_or_falls_back_to_group(status, message, display):
    progress = ProgressConsumer(shape="steps")
    progress.feed(ProgressEvent(group="step", status=status, message=message))
    assert display in block_text(progress._block())


def test_pipe_never_receives_live_frames():
    stream = io.StringIO()
    progress = ProgressConsumer(live=LiveRegion(stream=stream))
    with progress:
        assert not progress.active
        progress.feed(ProgressEvent(group="g", index=1, total=2, terminal=True))
    assert stream.getvalue() == ""


def test_terminal_event_forces_paint_past_throttle_and_clean_exit_deposits_it(paint_log):
    progress = ProgressConsumer(
        shape="bars", live=LiveRegion(stream=FakeTTY(), min_interval=3600), heartbeat=None,
    )
    with progress:
        for index in (1, 2, 3):
            progress.feed(ProgressEvent(group="g", index=index, total=4, terminal=index == 3))
    renderer = paint_log[0]
    first, last = map(block_text, renderer.renders)
    assert "1/4" in first and "3/4" in last
    assert block_text(renderer.finalized) == last


def test_exception_settles_the_frame_it_had_rather_than_building_a_new_one(paint_log):
    """On an error / Ctrl+C the consumer builds no fresh frame, but the region
    still *settles* the last one it painted (LiveRegion.__exit__).

    painted's renderer ``__exit__`` only shows the cursor — it does not move it —
    so an abandoned frame left the cursor inside the bars and the next write (the
    error callout, the "Interrupted." line) landed on top of them.
    """
    c = ProgressConsumer(shape="steps", live=LiveRegion(stream=FakeTTY()))
    with pytest.raises(RuntimeError):
        with c:
            c.feed(ProgressEvent(group="g", status="progress", message="g", terminal=True))
            raise RuntimeError("boom")
    assert paint_log[0].finalized != "<unset>"  # finalize() ran → cursor below the frame
    assert block_text(paint_log[0].finalized) == block_text(paint_log[0].renders[-1])  # the frame it had


def test_unknown_shape_rejected():
    with pytest.raises(ValueError, match="unknown progress shape"):
        ProgressConsumer(shape="pie")


# --- width ratchet: a live frame never exceeds the terminal ------------------


def _shapes():
    """Representative producer frames: push (in flight + phase), ingest's 4 adapters."""
    from siftd.domain.progress import ByteCount

    push = [ProgressEvent(
        group="windows", index=7, total=19, message="uploading 43%",
        tally={"conversations": 8211, "bytes": ByteCount(1216548864)},
    )]
    ingest = [
        ProgressEvent(group=name, index=i * 37, total=900 + i,
                      tally={"new": 12 * i, "upd": 3, "skip": 4000 + i, "err": i},
                      status="done" if i == 0 else "progress")
        for i, name in enumerate(["claude_code", "codex_cli", "vscode_chat", "antigravity_cli"])
    ]
    pull = [ProgressEvent(group="pull", total=None, tally={"conversations": 4, "bytes": ByteCount(9_000_000)})]
    return {"push": push, "ingest": ingest, "pull": pull}


@pytest.mark.parametrize("columns", [8, 20, 40, 60, 80, 120])
@pytest.mark.parametrize("shape", ["push", "ingest", "pull"])
def test_bars_frame_never_exceeds_terminal_width(monkeypatch, columns, shape):
    from painted.core._text_width import display_width

    monkeypatch.setenv("COLUMNS", str(columns))
    c = ProgressConsumer(shape="bars", heartbeat=None)
    for ev in _shapes()[shape]:
        c.feed(ev)
    for line in block_text(c._block()).splitlines():
        assert display_width(line.rstrip()) < columns, (shape, columns, line)


# --- height ratchet: a live frame never exceeds the terminal rows ------------


@pytest.mark.parametrize("rows", [1, 2, 6, 10, 24])
@pytest.mark.parametrize("shape", ["bars", "steps"])
def test_frame_never_exceeds_terminal_height(monkeypatch, rows, shape):
    """The companion of the width ratchet, for the other axis.

    A frame taller than the viewport scrolls its own top rows away, and the
    in-place renderer addresses rows relatively — so every later repaint lands
    off by the overflow. Twenty discovered adapters on a short terminal is the
    realistic case, so the block elides the remainder instead.
    """
    monkeypatch.setenv("LINES", str(rows))
    c = ProgressConsumer(shape=shape, heartbeat=None)
    for i in range(20):
        c.feed(ProgressEvent(group=f"adapter_{i}", index=i, total=40, message="scanning"))
    assert c._block().height < rows, f"{shape} frame overflowed a {rows}-row terminal"


@pytest.mark.parametrize("shape", ["bars", "steps"])
def test_long_wide_labels_and_messages_fit(monkeypatch, shape):
    monkeypatch.setenv("COLUMNS", "40")
    consumer = ProgressConsumer(shape=shape, heartbeat=None)
    consumer.feed(ProgressEvent(group="日本" * 30, message="処理中" * 30, index=1, total=3))
    block = consumer._block()
    assert block.width < 40
    if shape == "bars":
        assert "1/3" in block_text(block)


def test_zero_total_progress_is_not_a_division_by_zero():
    consumer = ProgressConsumer(heartbeat=None)
    consumer.feed(ProgressEvent(group="empty", index=0, total=0))
    assert "empty" in block_text(consumer._block())


def test_elided_groups_are_counted_not_dropped_silently(monkeypatch):
    monkeypatch.setenv("LINES", "8")
    c = ProgressConsumer(shape="steps", heartbeat=None)
    for i in range(10):
        c.feed(ProgressEvent(group=f"step_{i}", message=f"step {i}"))
    out = block_text(c._block())
    assert "+" in out and "more" in out, out


# --- the plain (non-TTY) path -----------------------------------------------


def test_plain_sink_prints_resolutions_and_throttles_progress():
    """Degraded does not mean silent: a pipe still gets the story, bounded."""
    lines: list[str] = []
    clock = _Clock()
    c = ProgressConsumer(shape="bars", plain=lines.append, clock=clock, plain_interval=2.0)
    assert not c.active
    c.feed(ProgressEvent(group="embed", index=64, total=640, message="embedding"))
    for i in range(2, 10):  # a burst inside the interval is dropped
        c.feed(ProgressEvent(group="embed", index=64 * i, total=640, message="embedding"))
    assert len(lines) == 1
    clock.t += 5.0
    c.feed(ProgressEvent(group="embed", index=640, total=640, status="done"))
    assert len(lines) == 2
    assert "embed" in lines[0] and "64/640" in lines[0]


def test_bytes_are_formatted_on_both_progress_tiers():
    from siftd.domain.progress import ByteCount

    lines = []
    consumer = ProgressConsumer(heartbeat=None, plain=lines.append)
    size = ByteCount(2048)
    consumer.feed(ProgressEvent(group="copy", tally={"copied": size, "files": 2}))
    assert str(size) == "2048"  # domain values retain ordinary numeric behavior
    assert "copied 2.0 KiB" in lines[0]
    assert "copied 2.0 KiB" in block_text(consumer._block())


def test_plain_steps_print_each_distinct_phase():
    """Step phases are a handful of discrete stages, so none are rate-limited."""
    lines: list[str] = []
    c = ProgressConsumer(shape="steps", plain=lines.append)
    for text in ("connecting", "receiving", "receiving", "merging"):
        c.feed(ProgressEvent(group="pull", message=text))
    assert lines == ["connecting", "receiving", "merging"]


def test_blocking_step_resolves_and_reports_failures():
    """The one-step helper behind vacuum/backup/slice/merge and the rebuilds."""
    from siftd.output.progress_view import blocking_step

    lines: list[str] = []
    with blocking_step("vacuum", plain=lines.append) as step:
        step.phase("compacting 1.0 GiB")
        step.finish("compacted")
    assert lines == ["compacting 1.0 GiB", "compacted"]

    failures: list[str] = []
    with pytest.raises(RuntimeError):
        with blocking_step("backup", plain=failures.append) as step:
            step.phase("copying 40%")
            raise RuntimeError("disk full")
    assert failures[-1].startswith("backup: failed")
