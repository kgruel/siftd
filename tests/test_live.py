"""Terminal motion, cursor safety, and notices as seen on an in-memory screen."""

from __future__ import annotations

import io
import logging

import pytest
from fakes.live_screen import Clock, LiveScreen
from fakes.terminal import FakeTTY, block_text

from siftd.output.live import (
    LiveRegion,
    bar_row,
    chrome_line,
    spinner_glyph,
    sweep_row,
    text_row,
)


@pytest.fixture(autouse=True)
def _terminal_defaults(terminal_streams):
    from siftd.output import terminal

    terminal.set_ascii_override(None)
    terminal.set_color_override(None)


@pytest.mark.parametrize(("tty", "encoding", "enabled", "force_unicode", "active"), [
    (False, "utf-8", True, False, False),
    (False, "utf-8", True, True, False),
    (True, "utf-8", False, False, False),
    (True, "ascii", True, False, False),
    (True, "utf-8", True, False, True),
])
def test_region_paints_only_on_an_enabled_unicode_tty(tty, encoding, enabled, force_unicode, active):
    from siftd.output.terminal import set_ascii_override

    if force_unicode:
        set_ascii_override(False)
    stream = (LiveScreen() if encoding == "utf-8" else FakeTTY(encoding)) if tty else io.StringIO()
    frame = text_row([("working", None)])
    with LiveRegion(stream=stream, enabled=enabled) as region:
        assert region.active is active
        region.update(frame, force=True)
        if active:
            assert stream.lines == ("working",)
            assert not stream.cursor_visible
        region.finalize(frame)
    if active:
        assert stream.lines == ("working",)
        assert stream.cursor_visible
    else:
        assert stream.getvalue() == ""


def test_no_color_preserves_motion_on_stderr_even_when_stdout_is_piped(
    terminal_streams, capsys, monkeypatch,
):
    from painted import ASCII_ICONS, Block, Style, use_icons

    terminal_streams(stderr=True)
    monkeypatch.setenv("NO_COLOR", "1")
    with use_icons(ASCII_ICONS):
        with pytest.raises(RuntimeError):
            with LiveRegion() as region:
                region.update(Block.text(f"{spinner_glyph()} working", Style(fg="red")), force=True)
                raise RuntimeError
        assert spinner_glyph() == "-"
    out, err = capsys.readouterr()
    assert out == ""
    assert "⠋ working" in err
    assert err.index("\x1b[?25l") < err.index("working") < err.rindex("\x1b[?25h")
    assert "\x1b[31m" not in err
    chrome_line("scanning")
    assert capsys.readouterr() == ("", "scanning\n")


def test_empty_frames_leave_no_ghost_row():
    from painted import Block

    screen = LiveScreen()
    with LiveRegion(stream=screen) as region:
        region.update(Block.empty(0, 0), force=True)
        assert screen.lines == ()
        region.update(text_row([("transient", None)]), force=True)
        assert screen.lines == ("transient",)
        region.finalize(Block.empty(0, 0))
    assert screen.lines == ()
    assert screen.cursor_visible


@pytest.mark.parametrize("dismiss", [False, True], ids=["settle", "doctor-dismiss"])
def test_throttle_force_and_finalization(dismiss):
    screen = LiveScreen()
    with LiveRegion(stream=screen, min_interval=3600.0) as region:
        region.update(text_row([("working", None)]))
        assert screen.lines == ("working",)
        region.update(text_row([("throttled", None)]))
        assert screen.lines == ("working",)
        region.update(text_row([("forced", None)]), force=True)
        assert screen.lines == ("forced",)
        if dismiss:
            region.dismiss()
        else:
            region.finalize(text_row([("done", None)]))
    assert screen.lines == (() if dismiss else ("done",))
    assert screen.cursor_visible


def test_builder_notice_restores_last_painted_frame_without_recursing():
    from siftd.output.live import notice

    screen = LiveScreen()

    def build():
        notice(lambda: screen.write("notice\n"))
        assert screen.lines == ("notice", "old")
        return text_row([("new", None)])

    with LiveRegion(stream=screen) as region:
        region.update(text_row([("old", None)]), force=True)
        region.update(build, force=True)
    assert screen.lines == ("notice", "new")
    assert screen.cursor_visible


def test_failed_final_builder_releases_region():
    from siftd.output.live import notice

    def fail():
        raise RuntimeError

    screen = LiveScreen()
    with pytest.raises(RuntimeError):
        with LiveRegion(stream=screen) as region:
            region.update(text_row([("working", None)]))
            region.finalize(fail)
    assert screen.cursor_visible
    notice(lambda: screen.write("after failure\n"))
    assert screen.lines == ("working", "after failure")
    with LiveRegion(stream=screen) as region:
        region.update(text_row([("recovered", None)]))
    assert screen.lines == ("working", "after failure", "recovered")


@pytest.mark.parametrize(("theme", "fg"), [("day", "#4a6718"), ("night", "#9edcae")])
def test_heartbeat_inherits_the_run_theme(truecolor, theme, fg, monkeypatch):
    from painted import use_theme

    from siftd.output.progress_view import ProgressConsumer
    from siftd.output.theme import resolve_theme

    monkeypatch.delenv("NO_COLOR", raising=False)
    screen = LiveScreen()
    clock = Clock()
    with use_theme(resolve_theme(theme)), ProgressConsumer(
        shape="steps", live=LiveRegion(stream=screen), clock=clock, heartbeat=0.01,
    ) as progress:
        from siftd.domain.progress import ProgressEvent

        progress.feed(ProgressEvent(group="merge"))
        before = len(screen.getvalue())
        clock.t = 0.125
        assert screen.wait_for_lines(lambda lines: lines == ("  ⠙ merge...",))
        color = ";".join(map(str, bytes.fromhex(fg[1:])))
        assert f"\x1b[38;2;{color}m  ⠙" in screen.getvalue()[before:]


def test_log_quiesce_buffers_during_region_and_replays_after(monkeypatch):
    log = logging.getLogger("siftd")
    screen = LiveScreen()
    handler = logging.StreamHandler(screen)
    monkeypatch.setattr(log, "handlers", [handler])
    monkeypatch.setattr(log, "level", logging.WARNING)
    monkeypatch.setattr(log, "propagate", False)
    with LiveRegion(stream=screen) as region:
        region.update(text_row([("working", None)]))
        log.warning("mid-frame")
        assert screen.lines == ("working",)
        region.finalize(text_row([("finished", None)]))
    log.warning("after region")
    assert screen.lines == ("finished", "mid-frame", "after region")
    assert screen.cursor_visible


def test_log_quiesce_replays_propagated_records(caplog, monkeypatch):
    log = logging.getLogger("siftd")
    monkeypatch.setattr(log, "handlers", [])
    monkeypatch.setattr(log, "propagate", True)
    with LiveRegion(stream=LiveScreen()):
        log.warning("deferred-root-record")
        assert not caplog.messages
    log.warning("later-root-record")
    assert caplog.messages == ["deferred-root-record", "later-root-record"]


# --- the row builders ------------------------------------------------------


def test_bar_row_is_one_line_with_fill_and_glyph():
    block = bar_row(
        "claude", 0.5, label_width=8, bar_width=10,
        segments=[("12/24  ", None), ("new ", None), ("3", None)], glyph="OK",
    )
    assert block_text(block).rstrip() == "claude    █████░░░░░  12/24  new 3  OK"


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
    assert block_text(block).rstrip() == "x   ######"


# --- the sweep row (indeterminate bar) -------------------------------------


def test_sweep_row_is_one_line_with_label_and_glyph():
    block = sweep_row(
        "windows", 3, label_width=8, bar_width=12,
        segments=[("conversations ", None), ("30", None)], glyph="OK",
    )
    assert block_text(block).rstrip() == "windows   ░░░███░░░░░░  conversations 30  OK"


def test_sweep_row_uses_given_fill_chars():
    block = sweep_row("x", 5, label_width=2, bar_width=20, filled_char="━", empty_char="─")
    assert block_text(block).strip() == "x   ─────━━━━━──────────"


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


def test_sweep_window_is_full_width_even_when_wrapping():
    for frame in range(40):
        row = block_text(sweep_row("x", frame, label_width=2, bar_width=20))
        track = "".join(c for c in row if c in "█░")
        assert len(track) == 20 and track.count("█") == 5
        assert {i for i, cell in enumerate(track) if cell == "█"} == {(frame + j) % 20 for j in range(5)}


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


def test_bar_row_plain_honors_fill_and_empty_style(truecolor):
    from painted import Style

    screen = LiveScreen()
    block = bar_row(
        "push", 0.5, label_width=4, bar_width=20,
        fill_style=Style(fg="#010203"), empty_style=Style(fg="#040506"),
        filled_char="━", empty_char="─",
    )
    with LiveRegion(stream=screen) as region:
        region.update(block)
    assert screen.lines == ("push  ━━━━━━━━━━──────────",)
    assert "\x1b[38;2;1;2;3m━━━━━━━━━━" in screen.getvalue()
    assert "\x1b[38;2;4;5;6m──────────" in screen.getvalue()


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
    assert plain.rstrip() == only_frame.rstrip() == "x   ━━━━━─────"


@pytest.mark.parametrize("builder", [False, True], ids=["doctor-panel", "lazy-progress"])
def test_status_notice_clears_then_restores_the_frame_synchronously(builder):
    from siftd.output import status
    from siftd.output.live import notice

    screen = LiveScreen()
    frame = text_row([("frame", None)])
    with LiveRegion(stream=screen) as region:
        region.update((lambda: frame) if builder else frame, force=True)

        def emit():
            assert screen.lines == ()
            screen.write("content is leaving for remote:openai\n")

        assert notice(emit) is True
        assert screen.lines == ("content is leaving for remote:openai", "frame")
        status.info("egress complete", stream=screen)
        assert screen.lines == ("content is leaving for remote:openai", "ℹ egress complete", "frame")
        region.finalize(frame)
        assert notice(lambda: screen.write("after\n")) is False
    assert screen.lines == ("content is leaving for remote:openai", "ℹ egress complete", "frame", "after")
    assert screen.cursor_visible
