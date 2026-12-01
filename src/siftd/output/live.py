"""Live-render policy over painted's ``InPlaceRenderer``.

Chrome paints on stderr. One lock serializes frames and notices because
relative cursor addressing would otherwise break when a notice scrolls the
viewport. The first-egress disclosure must be interjected, not buffered.
"""

from __future__ import annotations

import logging
import sys
import threading
from contextlib import ExitStack
from contextvars import copy_context
from time import perf_counter
from typing import TYPE_CHECKING

from siftd.output import terminal
from siftd.output.terminal import prefers_ascii, should_use_ansi

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import TextIO

    from painted import Block, InPlaceRenderer, Style

# Animation clock: one frame per TICK seconds of wall time. Shared by the
# heartbeat cadence and the frame counter so each heartbeat advances one frame.
TICK = 0.1


class _BufferHandler(logging.Handler):
    """Captures records instead of emitting them, for later replay."""

    def __init__(self, buffer: list[logging.LogRecord]) -> None:
        super().__init__()
        self._buffer = buffer

    def emit(self, record: logging.LogRecord) -> None:
        self._buffer.append(record)


class _LogQuiesce:
    """Hold the ``siftd`` logger's output while a live region owns the terminal.

    A stray stderr write *during* an ``InPlaceRenderer`` frame scrolls the
    viewport and tears the relative-addressed repaint (the documented fragility
    of the ephemeral tier). While active we buffer the ``siftd`` logger's
    records — adapters and ingest log warnings mid-run — and replay them once the
    region has closed, so they land *below* the deposited final frame instead of
    shredding it. Records are never dropped; only deferred.
    """

    def __init__(self) -> None:
        self._logger = logging.getLogger("siftd")
        self._buffer: list[logging.LogRecord] = []
        self._saved_handlers: list[logging.Handler] | None = None
        self._saved_propagate = True

    def __enter__(self) -> _LogQuiesce:
        self._saved_handlers = self._logger.handlers[:]
        self._saved_propagate = self._logger.propagate
        self._logger.handlers = [_BufferHandler(self._buffer)]
        self._logger.propagate = False  # don't let root handlers emit either
        return self

    def __exit__(self, *exc: object) -> bool:
        if self._saved_handlers is not None:
            self._logger.handlers = self._saved_handlers
            self._logger.propagate = self._saved_propagate
            for record in self._buffer:
                for handler in self._saved_handlers:
                    if record.levelno >= handler.level:
                        handler.handle(record)
            self._buffer.clear()
            self._saved_handlers = None
        return False


# --- the live-region registry behind ``notice`` -----------------------------
#
# A status line can be emitted from anywhere (``status.info`` deep inside a fix
# step), far from whichever region owns the terminal. Rather than thread a sink
# through every layer, regions register themselves while they paint and the one
# ``notice`` funnel finds the innermost one. Nested regions are not a thing
# today, but a stack costs nothing and makes "innermost" well defined.
_registry_lock = threading.Lock()
_active_regions: list[LiveRegion] = []


def _register(region: LiveRegion) -> None:
    with _registry_lock:
        _active_regions.append(region)


def _unregister(region: LiveRegion) -> None:
    with _registry_lock:
        if region in _active_regions:
            _active_regions.remove(region)


def notice(emit: Callable[[], None]) -> bool:
    """Emit a one-off terminal write safely with respect to any live frame.

    ``emit`` writes whatever it wants (a ``status`` callout, a plain line). If a
    live region is painting, the write is interjected through it — frame cleared,
    text written, frame repainted — so the in-place repaint never tears. With no
    region running, ``emit`` simply runs. Returns True iff a region handled it.

    This is the single door every non-logger write during a live region goes
    through (``output.status`` routes all of its callouts here), so nobody has to
    know whether a bar happens to be on screen.
    """
    with _registry_lock:
        region = next((r for r in reversed(_active_regions) if r.painting), None)
    if region is None:
        emit()
        return False
    region.interject(emit)
    return True


def chrome_line(text: str = "") -> None:
    """Write one line of live chrome (not data) — the plain tier of a live region.

    A progress line is chrome whichever tier draws it, so the degraded (non-TTY)
    tier lands on the same stream the in-place frames would have: **stderr**.
    That is what keeps ``siftd ingest > log`` honest — the narration and the
    per-phase lines stay on the terminal, the summary table stays in the file —
    and what makes a ``plain=`` sink interchangeable with the live frames it
    replaces. Routed through ``notice`` so a line emitted while some *other*
    region is painting still can't tear its frame.
    """
    notice(lambda: print(text, file=sys.stderr))


class LiveRegion:
    """Gate, throttle and settle a finite live region in terminal scrollback."""

    def __init__(
        self,
        *,
        stream: TextIO | None = None,
        min_interval: float = 0.08,
        enabled: bool = True,
    ) -> None:
        self._stream = stream if stream is not None else sys.stderr
        self._min_interval = min_interval
        # Forcing Unicode is not permission to send cursor controls to a pipe.
        self._active = enabled and self._stream.isatty() and not prefers_ascii(self._stream)
        self._renderer: InPlaceRenderer | None = None
        self._stack = ExitStack()
        self._last_paint: float | None = None
        self._lock = threading.RLock()  # a frame builder can emit a notice
        self._hb_stop = threading.Event()
        self._hb_thread: threading.Thread | None = None
        self._last_frame: Block | None = None

    @property
    def painting(self) -> bool:
        """True while a renderer owns the terminal (between ``__enter__`` and finalize)."""
        return self._renderer is not None

    @property
    def active(self) -> bool:
        """True iff this region is driving the live renderer (enabled + Unicode TTY)."""
        return self._active

    @property
    def width(self) -> int:
        return terminal.term_width(stream=self._stream)

    @property
    def height(self) -> int:
        return terminal.term_height(stream=self._stream)

    def __enter__(self) -> LiveRegion:
        if self._active:
            from painted import IconSet, InPlaceRenderer, use_icons

            with ExitStack() as stack:
                stack.enter_context(use_icons(IconSet()))
                stack.enter_context(_LogQuiesce())
                self._renderer = stack.enter_context(InPlaceRenderer(self._stream))
                self._last_paint = None
                stack.callback(_unregister, self)
                _register(self)
                self._stack = stack.pop_all()
        return self

    def __exit__(self, *exc: object) -> bool:
        try:
            # Keep the last successful frame as history, even on Ctrl+C.
            self._finish(settle=True)
        finally:
            self._stack.close()
        return False

    def _styled(self, block: Block) -> Block:
        if should_use_ansi(self._stream):
            return block
        # painted renders ANSI in this tier. Remove styles, not cursor controls.
        from painted import Block, Cell, Style

        style = Style()
        return Block(
            [[Cell(cell.char, style) for cell in block.row(y)] for y in range(block.height)],
            block.width,
        )

    def update(self, block: Block | Callable[[], Block], *, force: bool = False) -> None:
        """Repaint in place, throttled to ``min_interval`` unless ``force``.

        ``block`` is a Block or a zero-arg builder; a builder is only called
        when the paint actually happens (under the paint lock), so a throttled
        update costs no block assembly and no paint can race a newer one.

        ``force`` is for terminal moments (an item finishing, an error) that must
        not be dropped by the throttle; the steady event stream rides the
        interval so a thousand skips a second cost a handful of frames.
        """
        with self._lock:
            if self._renderer is None:
                return
            now = perf_counter()
            if (
                not force
                and self._last_paint is not None
                and (now - self._last_paint) < self._min_interval
            ):
                return
            frame = self._styled(block() if callable(block) else block)
            if frame.height:
                self._renderer.render(frame)
                self._last_frame = frame
            elif self._last_frame is not None:
                self._renderer.clear()
                self._last_frame = None
            self._last_paint = now

    def interject(self, emit: Callable[[], None]) -> None:
        """Write ``emit``'s output into scrollback without tearing the live frame.

        Clears the painted frame, lets ``emit`` write (a status callout, a
        warning), then repaints the frame below it — all under the paint lock, so
        neither the producer thread nor the heartbeat can paint into the gap. A
        no-op wrapper when no renderer is running: ``emit`` just runs.
        """
        with self._lock:
            renderer = self._renderer
            if renderer is None:
                emit()
                return
            frame, self._last_frame = self._last_frame, None
            if frame is None:
                emit()
                return
            renderer.clear()
            try:
                emit()
            finally:
                self._stream.flush()
                renderer.render(frame)
                self._last_frame = frame

    def start_heartbeat(self, build: Callable[[], Block], interval: float = TICK) -> None:
        """Repaint ``build()`` every ``interval`` seconds until the region closes.

        For blocks whose content moves with wall time (spinners, sweeps): the
        producer may block for minutes without emitting, and the frame must not
        freeze. A no-op when inactive. ``build`` runs on the heartbeat thread
        under the paint lock, so it must only read state its owner guards.
        """
        if self._renderer is None or self._hb_thread is not None:
            return
        self._hb_stop.clear()

        def _beat() -> None:
            while not self._hb_stop.wait(interval):
                try:
                    self.update(build, force=True)
                except Exception:  # noqa: BLE001 — decoration must not kill the run
                    return

        self._hb_thread = threading.Thread(
            target=copy_context().run, args=(_beat,), name="siftd-live-heartbeat", daemon=True,
        )
        self._hb_thread.start()

    def _stop_heartbeat(self) -> None:
        if self._hb_thread is not None:
            self._hb_stop.set()
            if self._hb_thread.ident is not None and self._hb_thread is not threading.current_thread():
                self._hb_thread.join()
            self._hb_thread = None

    def _finish(
        self, block: Block | Callable[[], Block] | None = None, *,
        clear: bool = False, settle: bool = False,
    ) -> None:
        self._stop_heartbeat()
        with self._lock:
            renderer = self._renderer
            if renderer is None:
                return
            try:
                if clear:
                    renderer.clear()
                if settle:
                    frame = self._last_frame
                else:
                    built = block() if callable(block) else block
                    frame = self._styled(built) if built is not None else None
                if frame is not None and not frame.height:
                    # A zero-height diff emits CSI 0A/0B (one row on real terminals).
                    if self._last_frame is not None:
                        renderer.clear()
                    frame = None
                renderer.finalize(frame)
            finally:
                self._renderer = None
                self._last_frame = None

    def finalize(self, block: Block | Callable[[], Block] | None = None) -> None:
        """Deposit the final frame in scrollback, bypassing the throttle."""
        self._finish(block)

    def dismiss(self) -> None:
        """Erase chrome before its separate answer is printed."""
        self._finish(clear=True)


# --- row builders: thin compositions of painted primitives -----------------


def _blank() -> Block:
    from painted import Block

    return Block.empty(0, 1)


def _sweep_window(frame: int, width: int, win: int) -> set[int]:
    """Column indices of the moving lit window at ``frame`` — toroidal.

    The window is always exactly ``win`` cells wide (clamped to ``width``); its
    left edge advances one column per frame and wraps at the right seam, so it can
    straddle both ends rather than shrinking off an edge. That is what makes the
    sweep read as *motion from the first frame* instead of a nub that grows from
    the left — the entry-phase "looks like a determinate fill" trap a producer
    that emits few frames (push's bisection: one tick per window) otherwise falls
    into. Shared by ``sweep_row`` (the window over an empty track) and ``bar_row``'s
    shimmer (the window riding a determinate fill).
    """
    if width <= 0 or win <= 0:
        return set()
    win = min(win, width)
    start = frame % width
    return {(start + k) % width for k in range(win)}


def _padded_label(label: str, label_width: int) -> str:
    """Left-justify ``label`` to ``label_width`` DISPLAY columns (not ``len()``).

    ``f"{label:<{label_width}}"`` pads by character count, so a wide-char (CJK)
    label — two columns per char — overruns its column and pushes the bar past the
    terminal width (tearing the in-place frame). Padding by display width keeps the
    row within budget. Byte-identical to the f-string for ASCII labels.
    """
    from painted.core._text_width import display_width

    return label + " " * max(0, label_width - display_width(label))


def bar_row(
    label: str,
    fraction: float,
    *,
    label_width: int,
    bar_width: int,
    segments: list[tuple[str, Style | None]] | None = None,
    glyph: str = "",
    glyph_style: Style | None = None,
    label_style: Style | None = None,
    filled_char: str | None = None,
    empty_char: str | None = None,
    frame: int | None = None,
    fill_style: Style | None = None,
    empty_style: Style | None = None,
    shimmer_style: Style | None = None,
    shimmer_window: float = 0.24,
) -> Block:
    """One labelled progress-bar row: ``label  [====----]  <segments>  <glyph>``.

    ``fraction`` is clamped to 0..1; ``fill_style`` / ``empty_style`` colour the
    fill / track (default: the ambient palette's live / muted roles), and apply in
    both the plain and the shimmer modes. ``filled_char`` / ``empty_char`` override
    the IconSet glyphs (default ``█``/``░``) — pass e.g. ``━``/``─`` for a lighter,
    thinner rule. ``segments`` is a list of ``(text, style)`` so trailing stats
    can be individually themed; ``glyph`` is the trailing status mark.

    Pass ``frame`` *and* ``shimmer_style`` to add the dc.html "loading + sweep"
    treatment: a brighter window (``shimmer_style`` — the loud metric tier) slides
    across the determinate fill, recolouring whatever it covers (fill *or* track)
    to the brighter tier with the cell's char preserved. The fill shows progress;
    the band shows live activity. ``fill_style`` / ``empty_style`` set the base
    fill / track colours (default live / muted). Without both ``frame`` and
    ``shimmer_style`` the bar renders exactly as before (painted's ``progress_bar``).
    """
    from painted import Block, Cell, Line, Span, Style, current_icons, current_palette, join_horizontal
    from painted.views import ProgressState, progress_bar

    from siftd.output.theme import live_style

    plain = Style()
    pal = current_palette()

    if shimmer_style is not None and frame is not None:
        # Determinate fill + a brighter sweeping window, built cell-by-cell so the
        # window can recolour the fill or the track (char preserved) — painted's
        # progress_bar gives a single uniform fill colour and cannot overlay this.
        ic = current_icons()
        fill_ch = filled_char or ic.progress_fill
        empty_ch = empty_char or ic.progress_empty
        width = max(1, bar_width)
        fill_count = round(max(0.0, min(1.0, fraction)) * width)
        win = max(1, min(width, round(width * shimmer_window)))
        lit = _sweep_window(frame, width, win)
        base_fill = fill_style or live_style()
        base_empty = empty_style or pal.muted
        cells = [
            Cell(
                fill_ch if i < fill_count else empty_ch,
                shimmer_style if i in lit else (base_fill if i < fill_count else base_empty),
            )
            for i in range(width)
        ]
        bar = Block([cells], width)
    else:
        bar = progress_bar(
            ProgressState().set(fraction), bar_width,
            filled_style=fill_style, empty_style=empty_style,
            filled_char=filled_char, empty_char=empty_char,
        )

    label_line = Line(spans=(Span(f"{_padded_label(label, label_width)}  ", label_style or plain),))
    parts = [label_line.to_block(label_line.width), bar]

    trailing: list[Span] = [Span("  ", plain)]
    for text, style in segments or []:
        trailing.append(Span(text, style or plain))
    if glyph:
        trailing.append(Span("  ", plain))
        trailing.append(Span(glyph, glyph_style or plain))
    trail_line = Line(spans=tuple(trailing))
    parts.append(trail_line.to_block(trail_line.width))

    return join_horizontal(*parts)


def sweep_row(
    label: str,
    frame: int,
    *,
    label_width: int,
    bar_width: int,
    window: float = 0.24,
    segments: list[tuple[str, Style | None]] | None = None,
    glyph: str = "",
    glyph_style: Style | None = None,
    label_style: Style | None = None,
    fill_style: Style | None = None,
    track_style: Style | None = None,
    filled_char: str | None = None,
    empty_char: str | None = None,
) -> Block:
    """An *indeterminate* bar row: a lit window slides across an empty track.

    The companion to ``bar_row`` for work whose total is unknown or growing
    (``ProgressEvent.total is None`` — push's bisection). Where ``bar_row`` fills
    from the left to a fraction, this draws a fixed-width lit window (``window``
    of the bar) whose left edge advances with ``frame`` and wraps — the dc.html
    panel-02 "sweep" treatment, frame-driven in scrollback (the steady event
    stream ticks ``frame``). No percentage is shown; nothing here implies a known
    denominator. Glyphs/segments mirror ``bar_row`` so the two read as siblings.
    """
    from painted import Block, Cell, Line, Span, Style, current_icons, current_palette, join_horizontal

    from siftd.output.theme import live_style

    pal_default = Style()
    pal = current_palette()
    ic = current_icons()
    # Same colour logic as bar_row's live-fill / muted-empty: the lit window
    # rides the ambient palette's LIVE role by default (motion, not meaning); a
    # consumer wanting the metric thread passes ``fill_style=domain_styles().metric``.
    fill = fill_style or live_style()
    track = track_style or pal.muted
    fill_ch = filled_char or ic.progress_fill
    empty_ch = empty_char or ic.progress_empty

    width = max(1, bar_width)
    win = max(1, min(width, round(width * window)))
    # A fixed-width window that wraps at the seam (``_sweep_window``) — always
    # ``win`` cells, never the growing-from-the-left nub that reads as a
    # determinate fill. The lit window is a solid run over an empty track.
    lit = _sweep_window(frame, width, win)
    cells = [
        Cell(fill_ch, fill) if i in lit else Cell(empty_ch, track)
        for i in range(width)
    ]
    bar = Block([cells], width)

    label_line = Line(spans=(Span(f"{_padded_label(label, label_width)}  ", label_style or pal_default),))
    parts = [label_line.to_block(label_line.width), bar]

    trailing: list[Span] = [Span("  ", pal_default)]
    for text, style in segments or []:
        trailing.append(Span(text, style or pal_default))
    if glyph:
        trailing.append(Span("  ", pal_default))
        trailing.append(Span(glyph, glyph_style or pal_default))
    trail_line = Line(spans=tuple(trailing))
    parts.append(trail_line.to_block(trail_line.width))

    return join_horizontal(*parts)


def text_row(segments: list[tuple[str, Style | None]], *, indent: str = "") -> Block:
    """A single row of individually-styled segments → a one-line Block.

    The block-returning convenience over ``output.row.row_line`` (the shared row
    atom): the step-log of ``doctor --fix`` and assorted footers. Empty-text
    segments drop and a ``None`` style is plain (row_line's contract); an empty
    row collapses to a blank line.
    """
    from siftd.output.row import row_line

    line = row_line(segments, indent=indent)
    return line.to_block(line.width) if line.width > 0 else _blank()


def spinner_glyph(frame: int = 0) -> str:
    """The ambient IconSet's spinner frame (``⠋`` family; ASCII ``-\\|/`` degraded).

    ``frame`` selects the animation step; live consumers pass the wall-clock
    frame (``ProgressConsumer`` + the region heartbeat) so the mark turns even
    while the producer blocks. A caller with no clock gets frame 0, a fixed
    "in progress" mark.
    """
    from painted import current_icons

    frames = current_icons().spinner
    return frames[frame % len(frames)]
