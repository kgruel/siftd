"""Tests for the live-render policy (output/live.py).

Covers the siftd POLICY layer — the degrade gate, the throttle, and cursor
safety — over painted's ``InPlaceRenderer``, plus the thin row builders. The
renderer mechanism itself is painted's; here we pin that siftd drives it only on
a Unicode TTY, never drops a forced frame, and always restores the cursor.
"""

from __future__ import annotations

import io

import pytest
from fakes.terminal import FakeTTY, block_text

from siftd.output.live import (
    LiveRegion,
    bar_row,
    chrome_line,
    spinner_glyph,
    sweep_row,
    text_row,
)


@pytest.mark.parametrize(("tty", "encoding", "enabled", "force_unicode", "active"), [
    (False, "utf-8", True, False, False),
    (False, "utf-8", True, True, False),
    (True, "utf-8", False, False, False),
    (True, "ascii", True, False, False),
    (True, "utf-8", True, False, True),
])
def test_region_paints_only_on_an_enabled_unicode_tty(
    monkeypatch, tty, encoding, enabled, force_unicode, active,
):
    monkeypatch.setattr("siftd.output.terminal._ascii_override", False if force_unicode else None)
    stream = FakeTTY(encoding) if tty else io.StringIO()
    frame = text_row([("working", None)])
    with LiveRegion(stream=stream, enabled=enabled) as region:
        assert region.active is active
        region.update(frame, force=True)
        region.finalize(frame)
    out = stream.getvalue()
    if active:
        assert "working" in out
        assert "\x1b[?25l" in out and "\x1b[?25h" in out
    else:
        assert out == ""


def test_no_color_preserves_motion_on_stderr_even_when_stdout_is_piped(
    terminal_streams, capsys, monkeypatch,
):
    from painted import ASCII_ICONS, Block, IconSet, Style, current_icons, use_icons

    terminal_streams(stderr=True)
    monkeypatch.setattr("siftd.output.terminal._ascii_override", None)
    monkeypatch.setattr("siftd.output.terminal._color_override", None)
    monkeypatch.setenv("NO_COLOR", "1")
    with use_icons(ASCII_ICONS):
        with pytest.raises(RuntimeError, match="interrupted"):
            with LiveRegion() as region:
                assert current_icons().ok == IconSet().ok
                region.update(Block.text("working", Style(fg="red")), force=True)
                raise RuntimeError("interrupted")
        assert current_icons() == ASCII_ICONS
    out, err = capsys.readouterr()
    assert out == ""
    assert "working" in err
    assert "\x1b[?25l" in err and "\x1b[?25h" in err  # Also restores on exception.
    assert "\x1b[31m" not in err
    chrome_line("scanning")
    assert capsys.readouterr() == ("", "scanning\n")


def test_empty_frames_never_reach_in_place_renderer(paint_log):
    from painted import Block

    with LiveRegion(stream=FakeTTY()) as region:
        for _ in range(2):
            region.update(Block.empty(0, 0), force=True)
        region.finalize(Block.empty(0, 0))
    assert paint_log[0].renders == []
    assert paint_log[0].finalized is None


@pytest.mark.parametrize("dismiss", [False, True], ids=["settle", "doctor-dismiss"])
def test_throttle_force_and_finalization(paint_log, dismiss):
    frame = text_row([("working", None)])
    forced = text_row([("forced", None)])
    final = text_row([("done", None)])
    region = LiveRegion(stream=FakeTTY(), min_interval=3600.0)
    with region:
        region.update(frame)
        region.update(lambda: pytest.fail("built a throttled frame"))
        region.update(forced, force=True)
        if dismiss:
            region.dismiss()
        else:
            region.finalize(final)
    painter = paint_log[0]
    assert painter.renders == [frame, forced]
    assert painter.clears == int(dismiss)
    assert painter.finalized is (None if dismiss else final)
    assert not region.painting


# --- log quiescing (terminal-tear prevention) ------------------------------


def test_builder_notice_restores_last_painted_frame_without_recursing(paint_log):
    from siftd.output.live import notice

    written = []
    old = text_row([("old", None)])
    new = text_row([("new", None)])

    def build():
        notice(lambda: written.append("notice"))
        return new

    with LiveRegion(stream=FakeTTY()) as region:
        region.update(old, force=True)
        region.update(build, force=True)
    assert written == ["notice"]
    assert paint_log[0].renders == [old, old, new]
    assert paint_log[0].finalized is new


def test_failed_final_builder_releases_region(paint_log):
    import logging

    from siftd.output.live import notice
    from siftd.output.progress_view import ProgressConsumer

    class FailedFinal(ProgressConsumer):
        def _block(self):
            raise RuntimeError("bad final frame")

    log = logging.getLogger("siftd")
    handlers = log.handlers
    region = LiveRegion(stream=FakeTTY())
    try:
        with pytest.raises(RuntimeError, match="bad final frame"):
            with FailedFinal(live=region, heartbeat=None):
                pass
        assert paint_log[0].exited
        assert not region.painting
        assert log.handlers == handlers
        assert notice(lambda: None) is False
    finally:
        # Keep the failed regression from contaminating unrelated tests.
        if region.painting:
            region.__exit__(None, None, None)


def test_heartbeat_inherits_the_run_theme(paint_log):
    import threading

    from painted import current_palette, use_theme

    from siftd.output.theme import resolve_theme

    seen = []
    painted = threading.Event()

    def build():
        seen.append(current_palette())
        painted.set()
        return text_row([("tick", None)])

    with use_theme(resolve_theme("day")):
        expected = current_palette()
        with LiveRegion(stream=FakeTTY()) as region:
            region.start_heartbeat(build, interval=0.001)
            assert painted.wait(2)
    assert seen and all(palette is expected for palette in seen)
    assert region._hb_thread is None


def test_log_quiesce_buffers_during_region_and_replays_after(paint_log):
    import logging

    log = logging.getLogger("siftd")
    saved = (log.handlers[:], log.level, log.propagate)
    seen: list[str] = []

    class _Cap(logging.Handler):
        def emit(self, record):
            seen.append(record.getMessage())

    try:
        log.handlers = [_Cap()]
        log.setLevel(logging.WARNING)
        log.propagate = False
        with LiveRegion(stream=FakeTTY()):
            log.warning("mid-frame")
            assert seen == []  # held off the live frame, not emitted yet
        assert "mid-frame" in seen  # replayed once the region closed
        assert isinstance(log.handlers[0], _Cap)  # original handler restored
    finally:
        log.handlers, log.level, log.propagate = saved


def test_log_quiesce_replays_propagated_records(paint_log, caplog, monkeypatch):
    import logging

    log = logging.getLogger("siftd")
    monkeypatch.setattr(log, "handlers", [])
    monkeypatch.setattr(log, "propagate", True)
    with LiveRegion(stream=FakeTTY()):
        log.warning("deferred-root-record")
        assert "deferred-root-record" not in caplog.messages
    assert "deferred-root-record" in caplog.messages


# --- the row builders ------------------------------------------------------


def test_bar_row_is_one_line_with_fill_and_glyph():
    block = bar_row(
        "claude", 0.5, label_width=8, bar_width=10,
        segments=[("12/24  ", None), ("new ", None), ("3", None)], glyph="OK",
    )
    assert block.height == 1
    text = block_text(block)
    assert "claude" in text and "12/24" in text and "OK" in text


def test_bar_row_clamps_fraction_over_one():
    # value > 1 must not produce a negative empty span / crash
    block = bar_row("x", 5.0, label_width=2, bar_width=6)
    assert block.height == 1


def test_spinner_glyph_uses_ambient_iconset():
    from painted import ASCII_ICONS, use_icons

    assert spinner_glyph() in ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
    with use_icons(ASCII_ICONS):
        assert spinner_glyph() in ("-", "\\", "|", "/")


def test_bar_row_degrades_to_ascii_under_ascii_icons():
    from painted import ASCII_ICONS, use_icons

    with use_icons(ASCII_ICONS):
        block = bar_row("x", 1.0, label_width=2, bar_width=6)
    text = block_text(block)
    assert "█" not in text and "░" not in text  # no Unicode bar glyphs


# --- the sweep row (indeterminate bar) -------------------------------------


def test_sweep_row_is_one_line_with_label_and_glyph():
    block = sweep_row(
        "windows", 3, label_width=8, bar_width=12,
        segments=[("conversations ", None), ("30", None)], glyph="OK",
    )
    assert block.height == 1
    text = block_text(block)
    assert "windows" in text and "conversations" in text and "OK" in text


def test_sweep_row_window_moves_with_frame():
    # The lit window's column position changes between frames — that is the sweep.
    a = block_text(sweep_row("x", 0, label_width=2, bar_width=20))
    b = block_text(sweep_row("x", 6, label_width=2, bar_width=20))
    assert a != b


def test_sweep_row_uses_given_fill_chars():
    block = sweep_row("x", 5, label_width=2, bar_width=20, filled_char="━", empty_char="─")
    text = block_text(block)
    assert "█" not in text and "░" not in text  # honored the thin-rule override
    assert "━" in text  # the lit window is drawn somewhere on the track


def test_sweep_window_is_always_win_wide_and_toroidal():
    # The heart of the finding-#1 fix: the lit window is exactly `win` cells at
    # every frame — never the growing-from-the-left nub that read as a determinate
    # fill. It wraps at the seam (toroidal) rather than shrinking off an edge.
    from siftd.output.live import _sweep_window

    width, win = 20, 5
    for frame in range(2 * width):
        assert len(_sweep_window(frame, width, win)) == win
    near_seam = _sweep_window(width - 2, width, win)  # straddles both ends
    assert 0 in near_seam and width - 1 in near_seam


def test_sweep_row_lit_count_is_constant_across_frames():
    # Row-level guard for finding #1: the count of lit cells never grows as the
    # window enters (the old code lit 1, 2, 3… cells, reading as a fill).
    counts = {
        block_text(
            sweep_row("x", f, label_width=2, bar_width=20, filled_char="━", empty_char="─")
        ).count("━")
        for f in range(12)
    }
    assert len(counts) == 1  # one constant lit-width across every frame


def test_bar_row_shimmer_recolors_the_window_over_the_fill():
    # The dc.html "loading + sweep": a brighter window (metric_strong) rides the
    # determinate fill (metric) over an empty track (muted) — three distinct tiers,
    # the window leading the fill at frame 0.
    from painted import current_palette, use_theme

    from siftd.output.theme import domain_styles, siftd_theme

    with use_theme(siftd_theme):
        ds, pal = domain_styles(), current_palette()
        block = bar_row(
            "ingest", 0.5, label_width=6, bar_width=24, frame=0,
            fill_style=ds.metric, empty_style=pal.muted, shimmer_style=ds.metric_strong,
            filled_char="━", empty_char="─",
        )
        fgs = [
            cell.style.fg
            for cell in block._rows[0]
            if getattr(cell, "char", "") in ("━", "─")
        ]
    assert ds.metric_strong.fg in fgs  # the brighter window
    assert ds.metric.fg in fgs  # the dim fill behind it
    assert pal.muted.fg in fgs  # the empty track
    assert fgs[0] == ds.metric_strong.fg  # the window leads the fill at frame 0


def test_bar_row_plain_honors_fill_and_empty_style():
    # The plain (non-shimmer) determinate bar colours its fill / track from
    # fill_style / empty_style. push/pull/ingest's resolved bars and doctor's
    # progress bar rely on this — before the fix the plain branch passed neither to
    # progress_bar, so the colour (the one thing block_text strips) was silently
    # dropped.
    from painted import current_palette, use_theme

    from siftd.output.theme import domain_styles, siftd_theme

    with use_theme(siftd_theme):
        ds, pal = domain_styles(), current_palette()
        block = bar_row(
            "push", 0.5, label_width=4, bar_width=20,
            fill_style=ds.metric, empty_style=pal.muted,
            filled_char="━", empty_char="─",
        )
        fgs = {
            cell.style.fg
            for cell in block._rows[0]
            if getattr(cell, "char", "") in ("━", "─")
        }
    assert ds.metric.fg in fgs  # the fill carries fill_style
    assert pal.muted.fg in fgs  # the track carries empty_style


def test_bar_row_plain_label_pads_by_display_width():
    # The label column is padded to display columns, not len(): a wide-char (CJK)
    # label and an ASCII label of the SAME display width must lay out identically.
    # len()-based padding would make the 2-char/4-col CJK label overrun its column
    # and push the bar past its budget (tearing the in-place frame).
    cjk = bar_row("日本", 0.5, label_width=10, bar_width=10, filled_char="━", empty_char="─")
    ascii_same = bar_row("ABCD", 0.5, label_width=10, bar_width=10, filled_char="━", empty_char="─")
    assert cjk.width == ascii_same.width  # "日本" and "ABCD" both span 4 columns


def test_bar_row_without_shimmer_is_unchanged():
    # The shimmer is strictly opt-in (needs both frame and shimmer_style); frame
    # alone does not engage the cell-by-cell sweep path — the plain branch renders
    # the same characters (it now also honours fill_style/empty_style, asserted
    # in test_bar_row_plain_honors_fill_and_empty_style).
    plain = block_text(bar_row("x", 0.5, label_width=2, bar_width=10, filled_char="━", empty_char="─"))
    only_frame = block_text(bar_row("x", 0.5, label_width=2, bar_width=10, frame=3, filled_char="━", empty_char="─"))
    assert plain == only_frame  # frame alone (no shimmer_style) changes nothing


@pytest.mark.parametrize("builder", [False, True], ids=["doctor-panel", "lazy-progress"])
def test_status_notice_clears_then_restores_the_frame_synchronously(paint_log, builder):
    from siftd.output import status
    from siftd.output.live import notice

    stderr = io.StringIO()
    frame = text_row([("frame", None)])
    with LiveRegion(stream=FakeTTY()) as region:
        region.update((lambda: frame) if builder else frame, force=True)
        painter = paint_log[0]

        def emit():
            assert painter.clears == 1
            assert painter.renders == [frame]
            stderr.write("content is leaving for remote:openai")

        assert notice(emit) is True
        assert painter.renders == [frame, frame]
        status.info("egress complete", stream=stderr)
        assert painter.clears == 2  # status.* itself must use the funnel.
        assert painter.renders == [frame, frame, frame]
        region.finalize(frame)
        assert notice(lambda: stderr.write("after")) is False

    assert painter.finalized is frame
    assert "content is leaving" in stderr.getvalue()
    assert "egress complete" in stderr.getvalue()
    assert stderr.getvalue().endswith("after")
    assert notice(lambda: stderr.write("outside")) is False
    assert stderr.getvalue().endswith("afteroutside")
