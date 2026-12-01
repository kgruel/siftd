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


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class _FakeRenderer:
    """Stand-in for painted's InPlaceRenderer recording the calls it gets."""

    def __init__(self, stream) -> None:
        self.renders: list = []
        self.finalized: object = "<unset>"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def render(self, block) -> None:
        self.renders.append(block)

    def finalize(self, block=None) -> None:
        self.finalized = block


@pytest.fixture
def spy(monkeypatch):
    """Force live regions active and swap in a recording renderer."""
    made: list[_FakeRenderer] = []
    monkeypatch.setattr("siftd.output.terminal.supports_unicode", lambda *_: True)
    monkeypatch.setattr(
        "painted.InPlaceRenderer",
        lambda stream: made.append(_FakeRenderer(stream)) or made[-1],
    )
    return made


def _render(block) -> str:
    from painted import print_block

    sink = io.StringIO()  # not a TTY → print_block auto-strips ANSI
    print_block(block, sink)
    return sink.getvalue()


# --- shape: bars -----------------------------------------------------------


def test_bars_determinate_renders_fraction_and_tally():
    c = ProgressConsumer(shape="bars")
    c.feed(ProgressEvent(group="claude", index=12, total=24, tally={"new": 3, "skip": 2}))
    text = _render(c._block())
    assert "claude" in text
    assert "12/24" in text
    assert "new 3" in text and "skip 2" in text


def test_bars_done_status_shows_ok_glyph():
    c = ProgressConsumer(shape="bars")
    c.feed(ProgressEvent(group="aider", index=8, total=8, status="done"))
    assert "✓" in _render(c._block())


def test_done_renders_a_full_bar_and_ok_glyph_even_after_a_sweep():
    # finding #2: push emits done after a bisection (total stays None). The
    # resolved frame must be a full bar + ✓ — not a spinner stuck on a partial
    # sweep window (the old final-frame deposited into scrollback).
    c = ProgressConsumer(shape="bars", bar_width=20, label_width=8)
    c.feed(ProgressEvent(group="windows", total=None))  # in-flight sweep
    c.feed(ProgressEvent(group="windows", total=None, status="done"))  # resolved
    text = _render(c._block())
    assert "✓" in text
    assert text.count("━") == 20  # a full bar, not a partial sweep window
    assert "⠋" not in text  # no spinner on a resolved frame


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


def test_bars_error_status_shows_error_glyph():
    c = ProgressConsumer(shape="bars")
    c.feed(ProgressEvent(group="x", index=1, total=4, status="error"))
    assert "✗" in _render(c._block())


def test_bars_groups_render_in_first_seen_order():
    c = ProgressConsumer(shape="bars")
    c.feed(ProgressEvent(group="zzz", index=1, total=2))
    c.feed(ProgressEvent(group="aaa", index=1, total=2))
    text = _render(c._block())
    assert text.index("zzz") < text.index("aaa")


def test_bars_align_tally_and_count_widths_across_groups():
    # Multi-group (ingest's per-adapter shape): each tally value right-aligns to
    # the widest value under its key across groups, and the count to the widest
    # count, so the stat columns line up vertically. A single-group caller is
    # unaffected — max-of-one is the value's own width.
    c = ProgressConsumer(shape="bars", bar_width=10, label_width=8)
    c.feed(ProgressEvent(group="a", index=5, total=9, tally={"new": 3}))
    c.feed(ProgressEvent(group="b", index=120, total=400, tally={"new": 1000}))
    text = _render(c._block())
    # "new"'s value 3 pads to width 4 (under 1000); 5/9 pads to width 7 (under 120/400).
    assert "new    3" in text and "new 1000" in text
    assert "    5/9" in text and "120/400" in text


# --- shape: bars, indeterminate (the sweep) --------------------------------


def test_sweep_when_total_is_none_shows_no_percentage():
    c = ProgressConsumer(shape="bars", bar_width=20, label_width=8)
    c.feed(ProgressEvent(group="windows", total=None, tally={"conversations": 30}))
    text = _render(c._block())
    assert "windows" in text
    assert "conversations 30" in text
    assert "%" not in text  # indeterminate ⇒ no fraction/percentage readout
    assert "/" not in text  # nor a "done/total" count


def test_none_total_flips_a_determinate_bar_to_the_sweep():
    # The contract subtlety: total is the group's *current* size each event, so a
    # later total=None must override a known total (push's bisection grows the
    # work mid-flight) — not be ignored as "no update".
    c = ProgressConsumer(shape="bars", bar_width=20, label_width=8)
    c.feed(ProgressEvent(group="windows", index=1, total=3))
    assert "1/3" in _render(c._block())  # determinate
    c.feed(ProgressEvent(group="windows", index=1, total=None))
    text = _render(c._block())
    assert "/3" not in text and "%" not in text  # flipped to the indeterminate sweep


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
    first = _render(c._block())
    clock.t += 6 * TICK
    assert _render(c._block()) != first
    # … and a burst of events with the clock still does not.
    frozen = _render(c._block())
    for _ in range(50):
        c.feed(ProgressEvent(group="windows", total=None))
    assert _render(c._block()) == frozen


def test_spinner_turns_with_wall_time():
    clock = _Clock()
    c = ProgressConsumer(shape="steps", clock=clock, heartbeat=None)
    c.feed(ProgressEvent(group="g", message="merge", status="progress"))
    glyphs = set()
    for _ in range(4):
        glyphs.add(_render(c._block()).strip()[0])
        clock.t += TICK
    assert len(glyphs) == 4  # a different spinner frame each tick


def test_in_flight_bar_shows_phase_message_and_clears_it():
    c = ProgressConsumer(shape="bars", bar_width=10, label_width=8, heartbeat=None)
    c.feed(ProgressEvent(group="windows", index=1, total=3, message="uploading 43%"))
    assert "uploading 43%" in _render(c._block())
    c.feed(ProgressEvent(group="windows", index=2, total=3))
    assert "uploading" not in _render(c._block())


def test_phase_message_is_truncated_to_the_terminal_width(monkeypatch):
    from painted.core._text_width import display_width

    monkeypatch.setattr("siftd.output.terminal.term_width", lambda *a, **k: 70)
    c = ProgressConsumer(shape="bars", bar_width=10, label_width=8, heartbeat=None)
    c.feed(ProgressEvent(group="windows", index=1, total=3, tally={"n": 1}, message="x" * 200))
    line = _render(c._block()).rstrip("\n")
    assert display_width(line) <= 70
    assert "…" in line


def test_heartbeat_repaints_without_events(spy):
    import time

    c = ProgressConsumer(shape="bars", live=LiveRegion(stream=_FakeTTY()), heartbeat=0.01)
    with c:
        c.feed(ProgressEvent(group="g", index=1, total=4, terminal=True))
        before = len(spy[0].renders)
        time.sleep(0.15)
        assert len(spy[0].renders) > before  # beats painted with no new events
    # finalize stopped the beat: no paint lands after the deposited frame.
    after = len(spy[0].renders)
    time.sleep(0.05)
    assert len(spy[0].renders) == after


# --- shape: steps ----------------------------------------------------------


def test_steps_pending_shows_spinner_resolved_shows_glyph():
    c = ProgressConsumer(shape="steps")
    c.feed(ProgressEvent(group="merge", status="progress", message="merge"))
    pending = _render(c._block())
    assert "merge..." in pending  # in-flight spinner line
    c.feed(ProgressEvent(group="merge", status="done", message="merge: 2 merged"))
    done = _render(c._block())
    assert "✓" in done and "merge: 2 merged" in done


def test_steps_error_and_skipped_glyphs():
    c = ProgressConsumer(shape="steps")
    c.feed(ProgressEvent(group="a", status="error", message="a: boom"))
    c.feed(ProgressEvent(group="b", status="skipped", message="b: nothing to do"))
    text = _render(c._block())
    assert "✗" in text and "a: boom" in text
    assert "b: nothing to do" in text


def test_steps_falls_back_to_group_label_without_message():
    c = ProgressConsumer(shape="steps")
    c.feed(ProgressEvent(group="step one", status="progress"))
    assert "step one..." in _render(c._block())


# --- the degrade gate & lifecycle ------------------------------------------


def test_inactive_when_not_a_tty():
    c = ProgressConsumer(live=LiveRegion(stream=io.StringIO()))
    assert c.active is False


def test_inactive_consumer_feed_is_a_noop():
    stream = io.StringIO()
    c = ProgressConsumer(live=LiveRegion(stream=stream))
    with c:
        c.feed(ProgressEvent(group="g", index=1, total=2, terminal=True))
    assert stream.getvalue() == ""  # nothing painted


def test_active_consumer_paints_on_feed(spy):
    c = ProgressConsumer(shape="steps", live=LiveRegion(stream=_FakeTTY(), min_interval=0.0))
    with c:
        c.feed(ProgressEvent(group="g", status="progress", message="g", terminal=True))
    assert len(spy[0].renders) >= 1


def test_terminal_event_forces_a_paint_past_throttle(spy):
    # A long throttle would drop steady events; terminal=True must still paint.
    c = ProgressConsumer(
        shape="bars", live=LiveRegion(stream=_FakeTTY(), min_interval=3600.0), heartbeat=None
    )
    with c:
        c.feed(ProgressEvent(group="g", index=1, total=4))            # first paints
        c.feed(ProgressEvent(group="g", index=2, total=4))            # throttled
        c.feed(ProgressEvent(group="g", index=3, total=4, terminal=True))  # forced
    assert len(spy[0].renders) == 2  # first + forced (the middle one dropped)


def test_finalize_deposits_final_frame_on_clean_exit(spy):
    c = ProgressConsumer(shape="steps", live=LiveRegion(stream=_FakeTTY()))
    with c:
        c.feed(ProgressEvent(group="g", status="done", message="g: ok", terminal=True))
    assert spy[0].finalized is not None and spy[0].finalized != "<unset>"


def test_exception_settles_the_frame_it_had_rather_than_building_a_new_one(spy):
    """On an error / Ctrl+C the consumer builds no fresh frame, but the region
    still *settles* the last one it painted (LiveRegion.__exit__).

    painted's renderer ``__exit__`` only shows the cursor — it does not move it —
    so an abandoned frame left the cursor inside the bars and the next write (the
    error callout, the "Interrupted." line) landed on top of them.
    """
    c = ProgressConsumer(shape="steps", live=LiveRegion(stream=_FakeTTY()))
    with pytest.raises(RuntimeError):
        with c:
            c.feed(ProgressEvent(group="g", status="progress", message="g", terminal=True))
            raise RuntimeError("boom")
    assert spy[0].finalized != "<unset>"  # finalize() ran → cursor below the frame
    assert _render(spy[0].finalized) == _render(spy[0].renders[-1])  # the frame it had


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

    monkeypatch.setattr("siftd.output.terminal.term_width", lambda *a, **k: columns)
    c = ProgressConsumer(shape="bars", heartbeat=None)
    for ev in _shapes()[shape]:
        c.feed(ev)
    for line in _render(c._block()).splitlines():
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
    monkeypatch.setattr("siftd.output.terminal.term_height", lambda *a, **k: rows)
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
        assert "1/3" in _render(block)


def test_zero_total_progress_is_not_a_division_by_zero():
    consumer = ProgressConsumer(heartbeat=None)
    consumer.feed(ProgressEvent(group="empty", index=0, total=0))
    assert "empty" in _render(consumer._block())


def test_elided_groups_are_counted_not_dropped_silently(monkeypatch):
    monkeypatch.setattr("siftd.output.terminal.term_height", lambda *a, **k: 8)
    c = ProgressConsumer(shape="steps", heartbeat=None)
    for i in range(10):
        c.feed(ProgressEvent(group=f"step_{i}", message=f"step {i}"))
    out = _render(c._block())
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
    assert "copied 2.0 KiB" in _render(consumer._block())


def test_plain_steps_print_each_distinct_phase():
    """Step phases are a handful of discrete stages, so none are rate-limited."""
    lines: list[str] = []
    c = ProgressConsumer(shape="steps", plain=lines.append)
    for text in ("connecting", "receiving", "receiving", "merging"):
        c.feed(ProgressEvent(group="pull", message=text))
    assert lines == ["connecting", "receiving", "merging"]


def test_blocking_step_resolves_and_reports_failures(spy):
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
