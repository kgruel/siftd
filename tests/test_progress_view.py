"""What progress events leave on interactive terminals and plain streams."""

from __future__ import annotations

import io
import re
from contextlib import contextmanager
from threading import current_thread

import pytest
from fakes.live_screen import Clock, LiveScreen, columns
from painted import Style, use_theme

from siftd.domain.progress import ByteCount, ProgressEvent
from siftd.output.live import LiveRegion
from siftd.output.progress_view import ProgressConsumer, blocking_step
from siftd.output.theme import siftd_theme


@pytest.fixture(autouse=True)
def _terminal(terminal_streams, monkeypatch):
    from siftd.output import terminal

    terminal.set_ascii_override(None)
    terminal.set_color_override(None)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("COLUMNS", "100")
    monkeypatch.setenv("LINES", "24")
    with use_theme(siftd_theme):
        yield


@contextmanager
def live_progress(*, min_interval=0, heartbeat=None, **options):
    screen = LiveScreen()
    with ProgressConsumer(live=LiveRegion(stream=screen, min_interval=min_interval),
                          heartbeat=heartbeat, **options) as progress:
        yield progress.feed, screen


def test_determinate_in_flight_carries_the_shimmer_tier(truecolor):
    # Translate the expected palette roles into true-color terminal escapes.
    def sgr(style: Style):
        rgb = bytes.fromhex(str(style.fg).removeprefix("#"))
        return "\x1b[38;2;" + ";".join(map(str, rgb)) + "m"

    palette = siftd_theme.palette

    with live_progress(bar_width=24, label_width=8, clock=Clock()) as (feed, screen):
        feed(ProgressEvent(group="claude", index=12, total=24))
        raw = screen.getvalue()
        assert sgr(palette.text) + "━" in raw
        assert sgr(palette.live) + "━" in raw
        assert sgr(palette.kept) + "━" not in raw


def test_bar_tallies_and_counts_align_in_first_seen_order():
    with live_progress(bar_width=10, label_width=8) as (feed, screen):
        feed(ProgressEvent(group="zzz", index=5, total=9, tally={"new": 3, "skip": 2}))
        feed(ProgressEvent(group="aaa", index=120, total=400, tally={"new": 1000}, status="error"))
        first, second = screen.lines
    assert first.startswith("zzz") and second.startswith("aaa")
    assert "5/9" in first and "120/400" in second
    assert first.index("5/9") + len("5/9") == second.index("120/400") + len("120/400")
    assert "new    3" in first and "new 1000" in second
    assert "skip 2" in first and second.endswith("✗")


def test_push_bisection_changes_a_known_total_into_a_sweep_then_a_full_bar():
    with live_progress(bar_width=20, label_width=8, clock=Clock()) as (feed, screen):
        feed(ProgressEvent(group="windows", index=1, total=3, message="uploading 43%"))
        assert "1/3" in screen.lines[0]
        feed(ProgressEvent(group="windows", index=1, tally={"conversations": 30}))
        sweeping, = screen.lines
        assert "conversations 30" in sweeping
        assert sweeping.count("━") == 5 and sweeping.count("─") == 15
        assert "/" not in sweeping and "%" not in sweeping
        feed(ProgressEvent(group="windows", status="done"))
    settled, = screen.lines
    assert settled.endswith("✓") and settled.count("━") == 20
    assert "⠋" not in settled


def test_sweep_window_advances_with_wall_time_not_events():
    clock = Clock()
    with live_progress(bar_width=20, label_width=8, clock=clock) as (feed, screen):
        event = ProgressEvent(group="windows")
        feed(event)
        first, = screen.lines
        clock.t = 0.625
        feed(event)
        frozen, = screen.lines
        assert re.search(r"[━─]{20}", first)[0] != re.search(r"[━─]{20}", frozen)[0]
        for _ in range(50):
            feed(event)
        assert screen.lines == (frozen,)


def test_spinner_turns_with_wall_time():
    clock = Clock()
    with live_progress(shape="steps", clock=clock) as (feed, screen):
        for time, glyph in [(0, "⠋"), (0.125, "⠙"), (0.25, "⠹"), (0.375, "⠸")]:
            clock.t = time
            feed(ProgressEvent(group="g", message="merge"))
            assert screen.lines == (f"  {glyph} merge...",)


def test_in_flight_bar_shows_phase_message_and_clears_it():
    with live_progress(bar_width=10, label_width=8) as (feed, screen):
        feed(ProgressEvent(group="windows", index=1, total=3, message="uploading 43%"))
        assert "uploading 43%" in screen.lines[0]
        feed(ProgressEvent(group="windows", index=2, total=3))
        assert "2/3" in screen.lines[0] and "uploading" not in screen.lines[0]


def test_phase_message_is_truncated_to_the_terminal_width(monkeypatch):
    monkeypatch.setenv("COLUMNS", "70")
    with live_progress(bar_width=10, label_width=8) as (feed, screen):
        feed(ProgressEvent(group="windows", index=1, total=3, tally={"n": 1}, message="uploading " * 30))
    line, = screen.lines
    assert columns(line) < 70
    assert "1/3" in line and "n 1" in line and "uploading" in line and line.endswith("…")


def test_heartbeat_repaints_without_producer_events_and_joins_on_exit():
    clock = Clock()
    with live_progress(shape="steps", clock=clock, heartbeat=0.01) as (feed, screen):
        feed(ProgressEvent(group="g", message="waiting", terminal=True))
        assert screen.lines == ("  ⠋ waiting...",)
        clock.t = 0.125
        assert screen.wait_for_lines(lambda lines: lines == ("  ⠙ waiting...",))
        assert not screen.cursor_visible
    workers = clock.readers - {current_thread()}
    assert all(not worker.is_alive() for worker in workers)
    assert screen.cursor_visible
    assert screen.lines == ("  ⠙ waiting...",)


@pytest.mark.parametrize(("status", "message", "display"), [
    ("progress", None, "⠋ step..."),
    ("progress", "merge", "⠋ merge..."),
    ("done", "merge: 2 merged", "✓ merge: 2 merged"),
    ("error", "a: boom", "✗ a: boom"),
    ("skipped", "b: nothing to do", "· b: nothing to do"),
])
def test_step_status_renders_message_or_falls_back_to_group(status, message, display):
    with live_progress(shape="steps", clock=Clock()) as (feed, screen):
        feed(ProgressEvent(group="step", status=status, message=message))
    assert screen.lines == (f"  {display}",)


def test_pipe_never_receives_live_frames():
    stream = io.StringIO()
    with ProgressConsumer(live=LiveRegion(stream=stream)) as progress:
        progress.feed(ProgressEvent(group="g", index=1, total=2, terminal=True))
    assert stream.getvalue() == ""


def test_terminal_event_forces_paint_past_throttle_and_clean_exit_deposits_it():
    with live_progress(min_interval=3600, clock=Clock()) as (feed, screen):
        feed(ProgressEvent(group="g", index=1, total=4))
        assert "1/4" in screen.lines[0]
        feed(ProgressEvent(group="g", index=2, total=4))
        assert "1/4" in screen.lines[0]
        feed(ProgressEvent(group="g", index=3, total=4, terminal=True))
        assert "3/4" in screen.lines[0]
        feed(ProgressEvent(group="g", index=4, total=4, status="done"))
        assert "3/4" in screen.lines[0]
    assert len(screen.lines) == 1 and screen.lines[0].endswith("4/4    ✓")
    assert screen.cursor_visible


def test_exception_settles_the_frame_it_had_rather_than_building_a_new_one():
    with pytest.raises(RuntimeError):
        with live_progress(shape="steps", min_interval=3600, clock=Clock()) as (feed, screen):
            feed(ProgressEvent(group="g", message="working"))
            feed(ProgressEvent(group="g", message="not yet shown"))
            raise RuntimeError
    assert screen.lines == ("  ⠋ working...",)
    assert screen.cursor_visible


def test_unknown_shape_rejected():
    with pytest.raises(ValueError, match="unknown progress shape"):
        ProgressConsumer(shape="pie")


def _bar_inputs(shape):
    if shape == "push":
        return [ProgressEvent(group="windows", index=7, total=19, message="uploading 43%",
                              tally={"conversations": 8211, "bytes": ByteCount(1216548864)})]
    if shape == "pull":
        return [ProgressEvent(group="pull", tally={"conversations": 4, "bytes": ByteCount(9_000_000)})]
    return [ProgressEvent(group=name, index=i * 37, total=900 + i,
                          tally={"new": 12 * i, "upd": 3, "skip": 4000 + i, "err": i},
                          status="done" if i == 0 else "progress")
            for i, name in enumerate(["claude_code", "codex_cli", "vscode_chat", "antigravity_cli"])]


@pytest.mark.parametrize("width", [8, 20, 40, 60, 80, 120])
@pytest.mark.parametrize("shape", ["push", "ingest", "pull"])
def test_bars_frame_never_exceeds_terminal_width(monkeypatch, width, shape):
    monkeypatch.setenv("COLUMNS", str(width))
    events = _bar_inputs(shape)
    with live_progress() as (feed, screen):
        for event in events:
            feed(event)
    assert len(screen.lines) == len(events)
    for event, line in zip(events, screen.lines, strict=True):
        assert columns(line) < width
        assert line.startswith(event.group[0])


@pytest.mark.parametrize("rows", [1, 2, 6, 10, 24])
@pytest.mark.parametrize("shape", ["bars", "steps"])
def test_frame_never_exceeds_terminal_height(monkeypatch, rows, shape):
    monkeypatch.setenv("LINES", str(rows))
    with live_progress(shape=shape) as (feed, screen):
        for i in range(20):
            feed(ProgressEvent(group=f"adapter_{i}", index=i, total=40, message=f"scanning {i}"))
    assert len(screen.lines) < rows
    if rows == 1:
        assert screen.lines == ()
    elif rows == 24:
        assert len(screen.lines) == 20
        assert all("more" not in line for line in screen.lines)
    else:
        visible = len(screen.lines) - 1
        assert screen.lines[-1].endswith(f" +{20 - visible} more")


@pytest.mark.parametrize("shape", ["bars", "steps"])
def test_long_wide_labels_and_messages_fit(monkeypatch, shape):
    monkeypatch.setenv("COLUMNS", "40")
    with live_progress(shape=shape) as (feed, screen):
        feed(ProgressEvent(group="日本" * 30, message="処理中" * 30, index=1, total=3))
    line, = screen.lines
    assert columns(line) < 40
    assert "…" in line and ("日本" in line and "1/3" in line if shape == "bars" else "処理中" in line)


def test_zero_total_shows_an_indeterminate_bar_not_a_fraction():
    with live_progress(bar_width=20, clock=Clock()) as (feed, screen):
        feed(ProgressEvent(group="empty", index=0, total=0))
    line, = screen.lines
    assert line.startswith("empty") and "0/0" not in line
    assert line.count("━") == 5 and line.count("─") == 15


def test_elided_groups_are_counted_not_dropped_silently(monkeypatch):
    monkeypatch.setenv("LINES", "8")
    with live_progress(shape="steps", clock=Clock()) as (feed, screen):
        for i in range(10):
            feed(ProgressEvent(group=f"step_{i}", message=f"step {i}"))
            if i == 2:
                assert screen.lines == tuple(f"  ⠋ step {j}..." for j in range(3))
    assert screen.lines == ("  ⠋ step 0...", "  ⠋ step 1...", "  ⠋ step 2...", "  … +7 more")


def test_plain_sink_prints_resolutions_and_throttles_progress():
    lines = []
    clock = Clock()
    with ProgressConsumer(live=LiveRegion(stream=io.StringIO()), plain=lines.append, clock=clock) as consumer:
        consumer.feed(ProgressEvent(group="embed", index=64, total=640, message="embedding"))
        clock.t = 1.9
        consumer.feed(ProgressEvent(group="embed", index=128, total=640, message="embedding"))
        clock.t = 2.0
        consumer.feed(ProgressEvent(group="embed", index=192, total=640, message="embedding"))
        consumer.feed(ProgressEvent(group="embed", index=640, total=640, status="done"))
    assert lines == ["embed · embedding · 64/640", "embed · embedding · 192/640", "embed · 640/640"]


def test_bytes_are_formatted_on_both_progress_tiers():
    event = ProgressEvent(group="copy", tally={"copied": ByteCount(2048), "files": 2})
    lines = []
    with ProgressConsumer(live=LiveRegion(stream=io.StringIO()), plain=lines.append) as plain:
        plain.feed(event)
    with live_progress() as (feed, screen):
        feed(event)
    assert lines == ["copy · copied 2.0 KiB · files 2"]
    assert "copied 2.0 KiB  files 2" in screen.lines[0]


def test_plain_steps_print_each_distinct_phase():
    lines = []
    with ProgressConsumer(shape="steps", live=LiveRegion(stream=io.StringIO()), plain=lines.append) as c:
        for text in ("connecting", "receiving", "receiving", "merging"):
            c.feed(ProgressEvent(group="pull", message=text))
    assert lines == ["connecting", "receiving", "merging"]


def test_blocking_step_resolves_and_reports_failures():
    lines = []
    with blocking_step("vacuum", stream=io.StringIO(), plain=lines.append) as step:
        step.phase("compacting 1.0 GiB")
        step.finish("compacted")
    assert lines == ["compacting 1.0 GiB", "compacted"]

    failures = []
    with pytest.raises(RuntimeError):
        with blocking_step("backup", stream=io.StringIO(), plain=failures.append) as step:
            step.phase("copying 40%")
            raise RuntimeError
    assert failures == ["copying 40%", "backup: failed (error)"]
