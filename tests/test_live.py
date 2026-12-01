"""Tests for the live-render policy (output/live.py).

Covers the siftd POLICY layer — the degrade gate, the throttle, and cursor
safety — over painted's ``InPlaceRenderer``, plus the thin row builders. The
renderer mechanism itself is painted's; here we pin that siftd drives it only on
a Unicode TTY, never drops a forced frame, and always restores the cursor.
"""

from __future__ import annotations

import io

import pytest

from siftd.output.live import (
    LiveRegion,
    bar_row,
    chrome_line,
    spinner_glyph,
    sweep_row,
    text_row,
)


class _FakeTTY(io.StringIO):
    """A StringIO that claims to be a terminal."""

    def isatty(self) -> bool:
        return True


class _FakeRenderer:
    """Stand-in for painted's InPlaceRenderer recording the calls it gets."""

    def __init__(self, stream) -> None:
        self.stream = stream
        self.renders: list = []
        self.finalized: object = "<unset>"
        self.entered = False
        self.exited = False

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, *exc):
        self.exited = True
        return False

    def render(self, block) -> None:
        self.renders.append(block)

    def clear(self) -> None:
        self.cleared = True

    def finalize(self, block=None) -> None:
        self.finalized = block


@pytest.fixture
def spy(monkeypatch):
    """Force the region active and swap in a recording renderer."""
    made: list[_FakeRenderer] = []
    monkeypatch.setattr("siftd.output.terminal.supports_unicode", lambda *_: True)
    monkeypatch.setattr(
        "painted.InPlaceRenderer", lambda stream: made.append(_FakeRenderer(stream)) or made[-1]
    )
    return made


# --- the degrade gate ------------------------------------------------------


def test_inactive_when_not_a_tty():
    region = LiveRegion(stream=io.StringIO())  # StringIO.isatty() is False
    assert region.active is False


def test_inactive_when_disabled(monkeypatch):
    monkeypatch.setattr("siftd.output.terminal.supports_unicode", lambda *_: True)
    region = LiveRegion(stream=_FakeTTY(), enabled=False)
    assert region.active is False


def test_inactive_without_unicode(monkeypatch):
    monkeypatch.setattr("siftd.output.terminal.supports_unicode", lambda *_: False)
    region = LiveRegion(stream=_FakeTTY())
    assert region.active is False


def test_inactive_region_is_all_noops():
    stream = io.StringIO()
    region = LiveRegion(stream=stream)
    with region:
        region.update(text_row([("hi", None)]), force=True)
        region.finalize(text_row([("done", None)]))
    assert stream.getvalue() == ""  # nothing painted, no cursor codes


def test_unicode_override_does_not_enable_in_place_on_a_pipe(monkeypatch):
    monkeypatch.setattr("siftd.output.terminal._ascii_override", False)
    assert LiveRegion(stream=io.StringIO()).active is False


def test_live_respects_no_color_without_disabling_motion(spy, monkeypatch):
    from painted import Block, Style

    # Use the actual painted renderer, not the fixture's recorder.
    from painted.inplace import InPlaceRenderer as Renderer

    monkeypatch.setattr("painted.InPlaceRenderer", Renderer)
    monkeypatch.setenv("NO_COLOR", "1")
    stream = _FakeTTY()
    with LiveRegion(stream=stream) as region:
        region.update(Block.text("working", Style(fg="red")), force=True)
    assert "\x1b[?25l" in stream.getvalue()
    assert "working" in stream.getvalue()
    assert "\x1b[31m" not in stream.getvalue()


def test_empty_frames_never_reach_in_place_renderer(spy):
    from painted import Block

    with LiveRegion(stream=_FakeTTY()) as region:
        for _ in range(2):
            region.update(Block.empty(0, 0), force=True)
        region.finalize(Block.empty(0, 0))
    assert spy[0].renders == []
    assert spy[0].finalized is None


def test_active_on_unicode_tty(spy):
    region = LiveRegion(stream=_FakeTTY())
    assert region.active is True


# --- the stream rule: live chrome on stderr, answers on stdout --------------


def test_default_stream_is_stderr(monkeypatch):
    """A region paints chrome, and chrome is never the answer."""
    chrome, answer = _FakeTTY(), _FakeTTY()
    monkeypatch.setattr("sys.stderr", chrome)
    monkeypatch.setattr("sys.stdout", answer)
    assert LiveRegion()._stream is chrome


def test_gate_follows_the_painted_stream_not_stdout(spy, monkeypatch):
    """``siftd db push x > out``: stdout is a file, the bar still draws on stderr."""
    monkeypatch.setattr("sys.stdout", io.StringIO())  # redirected answer
    monkeypatch.setattr("sys.stderr", _FakeTTY())
    assert LiveRegion().active is True


def test_unicode_frames_on_a_capable_stream_despite_an_ascii_stdout(spy, monkeypatch):
    """The glyph set follows the painted stream too, not the ambient stdout choice.

    ``cli.main`` installs ASCII icons when *stdout* can't render them (right for
    the tables printed there); a region on a Unicode stderr must not inherit that.
    """
    from painted import ASCII_ICONS, IconSet, current_icons, use_icons

    monkeypatch.setattr("sys.stdout", io.StringIO())  # a pipe → prefers_ascii
    unicode_ok = IconSet().ok
    with use_icons(ASCII_ICONS):
        assert current_icons().ok != unicode_ok
        region = LiveRegion(stream=_FakeTTY())
        with region:
            assert current_icons().ok == unicode_ok  # restored for the frames
        assert current_icons().ok != unicode_ok  # and dropped again on exit


def test_chrome_line_writes_to_stderr(monkeypatch):
    chrome, answer = io.StringIO(), io.StringIO()
    monkeypatch.setattr("sys.stderr", chrome)
    monkeypatch.setattr("sys.stdout", answer)
    chrome_line("scanning")
    assert chrome.getvalue() == "scanning\n"
    assert answer.getvalue() == ""


def test_dismiss_wipes_the_frame_instead_of_depositing_it(spy):
    """doctor's panel is chrome for an answer printed afterwards — it leaves no trace."""
    region = LiveRegion(stream=_FakeTTY())
    with region:
        region.update(text_row([("checking", None)]), force=True)
        region.dismiss()
    assert spy[0].cleared is True
    assert spy[0].finalized is None
    assert region.painting is False


# --- the throttle ----------------------------------------------------------


def test_throttle_collapses_rapid_updates(spy):
    region = LiveRegion(stream=_FakeTTY(), min_interval=3600.0)  # never elapses in a test
    block = text_row([("x", None)])
    with region:
        region.update(block)  # first update always paints
        region.update(block)  # within the interval → dropped
        region.update(block)  # still within → dropped
    assert len(spy[0].renders) == 1


def test_force_bypasses_the_throttle(spy):
    region = LiveRegion(stream=_FakeTTY(), min_interval=3600.0)
    block = text_row([("x", None)])
    with region:
        region.update(block)  # paints (first)
        region.update(block, force=True)  # paints (forced)
        region.update(block, force=True)  # paints (forced)
    assert len(spy[0].renders) == 3


def test_finalize_always_deposits(spy):
    region = LiveRegion(stream=_FakeTTY(), min_interval=3600.0)
    final = text_row([("final", None)])
    with region:
        region.update(text_row([("x", None)]))
        region.finalize(final)  # bypasses the throttle
    assert spy[0].finalized is final


# --- cursor safety ---------------------------------------------------------


def test_cursor_restored_on_exception(spy):
    region = LiveRegion(stream=_FakeTTY())
    with pytest.raises(RuntimeError):
        with region:
            region.update(text_row([("x", None)]), force=True)
            raise RuntimeError("boom")
    assert spy[0].exited is True  # __exit__ ran → cursor shown


# --- log quiescing (terminal-tear prevention) ------------------------------


def test_builder_notice_restores_last_painted_frame_without_recursing(clearing_spy):
    from siftd.output.live import notice

    written = []
    old = text_row([("old", None)])
    new = text_row([("new", None)])

    def build():
        notice(lambda: written.append("notice"))
        return new

    with LiveRegion(stream=_FakeTTY()) as region:
        region.update(old, force=True)
        region.update(build, force=True)
    assert written == ["notice"]
    assert clearing_spy[0].renders == [old, old, new]
    assert clearing_spy[0].finalized is new


def test_failed_final_builder_releases_region(spy):
    import logging

    from siftd.output.live import notice
    from siftd.output.progress_view import ProgressConsumer

    class FailedFinal(ProgressConsumer):
        def _block(self):
            raise RuntimeError("bad final frame")

    log = logging.getLogger("siftd")
    handlers = log.handlers
    region = LiveRegion(stream=_FakeTTY())
    try:
        with pytest.raises(RuntimeError, match="bad final frame"):
            with FailedFinal(live=region, heartbeat=None):
                pass
        assert spy[0].exited
        assert not region.painting
        assert log.handlers == handlers
        assert notice(lambda: None) is False
    finally:
        # Keep the failed regression from contaminating unrelated tests.
        if region.painting:
            region.__exit__(None, None, None)


def test_heartbeat_inherits_the_run_theme(spy):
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
        with LiveRegion(stream=_FakeTTY()) as region:
            region.start_heartbeat(build, interval=0.001)
            assert painted.wait(2)
    assert seen and all(palette is expected for palette in seen)
    assert region._hb_thread is None


def test_log_quiesce_buffers_during_region_and_replays_after(spy):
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
        with LiveRegion(stream=_FakeTTY()):
            log.warning("mid-frame")
            assert seen == []  # held off the live frame, not emitted yet
        assert "mid-frame" in seen  # replayed once the region closed
        assert isinstance(log.handlers[0], _Cap)  # original handler restored
    finally:
        log.handlers, log.level, log.propagate = saved


def test_log_quiesce_replays_propagated_records(spy, caplog, monkeypatch):
    import logging

    log = logging.getLogger("siftd")
    monkeypatch.setattr(log, "handlers", [])
    monkeypatch.setattr(log, "propagate", True)
    with LiveRegion(stream=_FakeTTY()):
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
    text = _render_plain(block)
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
    text = _render_plain(block)
    assert "█" not in text and "░" not in text  # no Unicode bar glyphs


# --- the sweep row (indeterminate bar) -------------------------------------


def test_sweep_row_is_one_line_with_label_and_glyph():
    block = sweep_row(
        "windows", 3, label_width=8, bar_width=12,
        segments=[("conversations ", None), ("30", None)], glyph="OK",
    )
    assert block.height == 1
    text = _render_plain(block)
    assert "windows" in text and "conversations" in text and "OK" in text


def test_sweep_row_window_moves_with_frame():
    # The lit window's column position changes between frames — that is the sweep.
    a = _render_plain(sweep_row("x", 0, label_width=2, bar_width=20))
    b = _render_plain(sweep_row("x", 6, label_width=2, bar_width=20))
    assert a != b


def test_sweep_row_uses_given_fill_chars():
    block = sweep_row("x", 5, label_width=2, bar_width=20, filled_char="━", empty_char="─")
    text = _render_plain(block)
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
        _render_plain(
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
    # progress_bar, so the colour (the one thing _render_plain strips) was silently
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
    plain = _render_plain(bar_row("x", 0.5, label_width=2, bar_width=10, filled_char="━", empty_char="─"))
    only_frame = _render_plain(bar_row("x", 0.5, label_width=2, bar_width=10, frame=3, filled_char="━", empty_char="─"))
    assert plain == only_frame  # frame alone (no shimmer_style) changes nothing


# --- helpers ---------------------------------------------------------------


def _render_plain(block) -> str:
    """The block's text content — a non-TTY sink makes print_block emit plain."""
    from painted import print_block

    sink = io.StringIO()  # not a TTY → print_block auto-strips ANSI
    print_block(block, sink)
    return sink.getvalue()


# --- the notice funnel: no write ever lands inside a painted frame ----------


class _ClearingRenderer(_FakeRenderer):
    """Records clear() alongside render(), as painted's InPlaceRenderer has it."""

    def __init__(self, stream) -> None:
        super().__init__(stream)
        self.clears = 0

    def clear(self) -> None:
        self.clears += 1


@pytest.fixture
def clearing_spy(monkeypatch):
    made: list[_ClearingRenderer] = []
    monkeypatch.setattr("siftd.output.terminal.supports_unicode", lambda *_: True)
    monkeypatch.setattr(
        "painted.InPlaceRenderer",
        lambda stream: made.append(_ClearingRenderer(stream)) or made[-1],
    )
    return made


def test_notice_without_a_live_region_just_writes():
    from siftd.output.live import notice

    written: list[str] = []
    assert notice(lambda: written.append("hello")) is False
    assert written == ["hello"]


def test_notice_during_a_region_clears_the_frame_and_repaints(clearing_spy):
    """A status line emitted mid-frame must not land inside the frame.

    Interjection — clear, write, repaint — rather than queueing: the one notice
    that cannot move is the remote first-egress disclosure, which is contracted
    to precede the egress it describes. Either way the invariant the tear came
    from holds: nothing is written between the frame's rows.
    """
    from siftd.output.live import notice

    order: list[str] = []
    region = LiveRegion(stream=_FakeTTY())
    with region:
        region.update(lambda: text_row([("frame", None)]), force=True)
        renderer = clearing_spy[0]
        painted_before = len(renderer.renders)
        notice(lambda: order.append("notice"))
        assert renderer.clears == 1, "the frame was not cleared before the write"
        assert order == ["notice"]
        assert len(renderer.renders) == painted_before + 1, "the frame was not repainted"
        region.finalize(lambda: text_row([("final", None)]))

    assert renderer.finalized is not None


def test_notice_restores_a_block_frame_too(clearing_spy):
    """doctor's live panel paints Blocks, not builders — a notice must restore those too."""
    from siftd.output.live import notice

    region = LiveRegion(stream=_FakeTTY())
    with region:
        frame = text_row([("panel", None)])
        region.update(frame, force=True)
        renderer = clearing_spy[0]
        notice(lambda: None)
        assert renderer.renders[-1] is frame
        region.finalize(frame)


def test_notice_after_finalize_is_a_plain_write(clearing_spy):
    """Once the final frame is deposited there is nothing to protect."""
    from siftd.output.live import notice

    region = LiveRegion(stream=_FakeTTY())
    with region:
        region.update(lambda: text_row([("frame", None)]), force=True)
        region.finalize(lambda: text_row([("final", None)]))
        written: list[str] = []
        assert notice(lambda: written.append("after")) is False
        assert written == ["after"]


def test_status_lines_route_through_the_funnel(clearing_spy):
    """status.* is the one vocabulary; it must not bypass the live region.

    ``_fix_ingest`` passes ``status.info`` as its notice callback from inside the
    doctor-fix step-log, and the embedding backend/egress notices fire mid-build.
    """
    from siftd.output import status

    stderr = io.StringIO()
    region = LiveRegion(stream=_FakeTTY())
    with region:
        region.update(lambda: text_row([("frame", None)]), force=True)
        status.info("content is leaving for remote:openai", stream=stderr)
        assert clearing_spy[0].clears == 1
    assert "content is leaving" in stderr.getvalue()
