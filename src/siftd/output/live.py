"""Live-render policy over painted's ``InPlaceRenderer``.

painted owns the ephemeral-live MECHANISM: ``InPlaceRenderer`` re-paints Block
frames in place in the scrollback (row-diffed, DEC-2026 synchronized atomic
writes) and ``finalize()`` deposits the final frame as static history. Per
painted's two-tier contract (``docs/LIVE_DELIVERY_DESIGN.md``) this is the tier
for "spinners, progress bars, short-lived status — anything where the final
state belonging to terminal history is the point, and nobody scrolls mid-run":
exactly a finite ``ingest`` / ``doctor --fix`` run, where the terminal is ours
alone for the duration and the final summary belongs in scrollback.

This module owns the siftd POLICY painted has no concept of:

  - **the stream** — live chrome is not the answer, so a region paints on
    **stderr** by default (the ``status`` notice rule, one stream policy for
    everything that is not data). ``siftd ingest | tee log`` keeps its bars on
    the terminal and its summary in the file; ``siftd db push x > out`` was
    already written this way. A caller passes ``stream=`` only to redirect a
    region somewhere else (tests).
  - **the degrade gate** — drive the renderer only on a Unicode-capable TTY
    (``not prefers_ascii(stream)``, the same gate doctor and status use), asked
    of *the stream being painted*, never of stdout. A pipe / ``--json`` /
    non-UTF-8 locale leaves ``active`` False and the caller renders its existing
    plain path; the live region never fires. The glyph set follows the same
    stream: ``cli.main`` installs ASCII icons globally when **stdout** can't
    render them, which is right for the tables and rails that print there and
    wrong for a bar on a Unicode stderr — so an active region scopes the
    Unicode IconSet back on for its own frames.
  - **throttling** — a fast event source (``ingest`` emits far faster than the
    eye can track; skips dominate) repaints at most every ``min_interval``
    seconds. Terminal moments (an adapter finishing, an error) pass
    ``force=True`` and always paint.
  - **cursor safety** — the cursor is restored even if the body raises.
  - **notice interjection** — ``_LogQuiesce`` holds back the *logger*, but a
    status line written straight to the stream mid-frame still tears it (the
    ``doctor fix`` ingest notice, the embedding first-egress disclosure).
    ``notice(emit)`` routes any such write through the owning region: the frame
    is cleared, the text is written into plain scrollback, and the frame is
    repainted below it — all under the paint lock. Interjecting rather than
    *deferring* is deliberate: the one notice that must not move is the remote
    first-egress disclosure, contracted to precede the egress it describes
    (``api.ingest._maybe_auto_index``); replaying it after the final frame would
    make the disclosure retrospective. Either way the invariant is the same —
    no write ever lands inside a painted frame.
  - **the heartbeat** — painted has no timer, so a region that only repaints on
    events freezes whenever the producer blocks (push spends minutes inside one
    window). ``start_heartbeat(build)`` runs a daemon thread that re-builds and
    repaints every ``interval`` seconds, so time-driven motion (spinner, sweep,
    shimmer) keeps going between events. All painting is serialized by one
    lock, and the block is *built under that lock*, so a heartbeat can never
    paint a snapshot older than one an event already painted.

The one consumer over this policy is the generic ``ProgressConsumer``
(``output.progress_view``); its two block **shapes** cover every caller —
``"bars"`` (``ingest``'s per-adapter progress, push/pull's transfer) and
``"steps"`` (``doctor --fix``'s spinner step-log, migrate's). The shared
substance is the InPlaceRenderer-driving policy, not the block shapes — so the
row builders here (``bar_row`` for a determinate fraction, ``sweep_row`` for an
indeterminate sweep, ``text_row`` for a step line) are thin compositions of
painted primitives (``progress_bar`` / ``Line`` / ``Cell``) the consumer fills
in. The bars and glyphs inherit the ambient palette + IconSet, so colour and
ASCII degradation come for free.
"""

from __future__ import annotations

import logging
import sys
import threading
from time import perf_counter
from typing import TYPE_CHECKING

from siftd.output.terminal import prefers_ascii

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from typing import TextIO

    from painted import Block, Style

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
    """siftd's gate + throttle + lifecycle over painted's ``InPlaceRenderer``.

    Usage::

        live = LiveRegion(enabled=not quiet)
        if live.active:
            with live:
                for ev in events:
                    ...update state...
                    live.update(build_block())          # throttled
                live.finalize(build_block(done=True))    # deposit final frame
        else:
            ...caller's existing plain path...

    ``active`` folds the whole gate (enabled + Unicode TTY) into one question so
    the caller branches once. Entering the context is safe either way: when
    inactive, ``__enter__`` / ``update`` / ``finalize`` are no-ops.
    """

    def __init__(
        self,
        *,
        stream: TextIO | None = None,
        min_interval: float = 0.08,
        enabled: bool = True,
    ) -> None:
        # Resolve sys.stdout at call time, not at def time — a default-arg
        # binding would capture a stale (possibly closed/redirected) handle.
        self._stream = stream if stream is not None else sys.stderr
        self._min_interval = min_interval
        self._active = bool(enabled) and not prefers_ascii(self._stream)
        self._renderer: object | None = None
        self._quiesce: _LogQuiesce | None = None
        self._last_paint: float | None = None  # None → the first update always paints
        # Serializes every renderer call (event thread vs heartbeat thread).
        self._lock = threading.RLock()
        # Scoped IconSet override, if any (see _scoped_icons).
        self._icons: AbstractContextManager[None] | None = None
        self._hb_stop: threading.Event | None = None
        self._hb_thread: threading.Thread | None = None
        # The last frame painted (a Block or a builder), so an interjected notice
        # can restore it — doctor's panel paints Blocks, consumers paint builders.
        self._last_frame: Block | Callable[[], Block] | None = None

    @property
    def painting(self) -> bool:
        """True while a renderer owns the terminal (between ``__enter__`` and finalize)."""
        return self._renderer is not None

    @property
    def active(self) -> bool:
        """True iff this region is driving the live renderer (enabled + Unicode TTY)."""
        return self._active

    def __enter__(self) -> LiveRegion:
        if self._active:
            from painted import InPlaceRenderer

            self._icons = self._scoped_icons()  # Unicode frames on a capable stream
            self._quiesce = _LogQuiesce().__enter__()  # hold logs off the frame
            renderer = InPlaceRenderer(self._stream)
            renderer.__enter__()
            self._renderer = renderer
            _register(self)
        return self

    def __exit__(self, *exc: object) -> bool:
        self._stop_heartbeat()
        _unregister(self)
        # Restore the cursor even on an exception that skipped finalize() — and
        # settle the frame first. painted's ``__exit__`` only *shows* the cursor;
        # it does not move it, so after an in-place repaint the cursor still sits
        # inside the frame and the next write (a SiftdError callout, the
        # "interrupted" line after Ctrl+C) would land on top of the bars.
        # Finalizing with the last painted frame deposits what the run actually
        # reached and leaves the cursor below it. ``finalize(None)`` — nothing
        # was ever painted — is the old behaviour.
        with self._lock:
            if self._renderer is not None:
                frame = self._last_frame
                self._renderer.finalize(frame() if callable(frame) else frame)  # type: ignore[attr-defined]
                self._renderer.__exit__(*exc)  # type: ignore[attr-defined]
                self._renderer = None
                self._last_frame = None
        # … then replay buffered logs, now below the final (deposited) frame.
        if self._quiesce is not None:
            self._quiesce.__exit__(*exc)
            self._quiesce = None
        if self._icons is not None:
            self._icons.__exit__(None, None, None)  # restores the ambient IconSet
            self._icons = None
        return False

    def _scoped_icons(self) -> AbstractContextManager[None] | None:
        """Restore the Unicode IconSet for this region when stdout forced ASCII.

        ``cli.main`` picks the ambient glyph set from **stdout** — correct for the
        tables and rails printed there. A region is active only when *its* stream
        is a Unicode TTY, so when the two disagree (``siftd db push x > out``:
        stdout a file, stderr the terminal) the ambient ASCII set would draw an
        ``#``-filled bar on a terminal that can render ``█``. Scope the Unicode
        set over the region's lifetime and drop it again on exit.
        """
        from painted import IconSet, use_icons

        from siftd.output.terminal import prefers_ascii as _prefers_ascii

        if self._stream is sys.stdout or not _prefers_ascii(sys.stdout):
            return None
        scope = use_icons(IconSet())
        scope.__enter__()
        return scope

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
            self._last_paint = now
            self._last_frame = block
            self._renderer.render(block() if callable(block) else block)  # type: ignore[attr-defined]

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
            renderer.clear()  # type: ignore[attr-defined]
            self._stream.flush()
            try:
                emit()
            finally:
                self._stream.flush()
                frame = self._last_frame
                if frame is not None:
                    renderer.render(frame() if callable(frame) else frame)  # type: ignore[attr-defined]

    def start_heartbeat(self, build: Callable[[], Block], interval: float = TICK) -> None:
        """Repaint ``build()`` every ``interval`` seconds until the region closes.

        For blocks whose content moves with wall time (spinners, sweeps): the
        producer may block for minutes without emitting, and the frame must not
        freeze. A no-op when inactive. ``build`` runs on the heartbeat thread
        under the paint lock, so it must only read state its owner guards.
        """
        if self._renderer is None or self._hb_thread is not None:
            return
        stop = threading.Event()

        def _beat() -> None:
            while not stop.wait(interval):
                try:
                    self.update(build, force=True)
                except Exception:  # noqa: BLE001 — decoration must never kill the run
                    return

        self._hb_stop = stop
        self._hb_thread = threading.Thread(target=_beat, name="siftd-live-heartbeat", daemon=True)
        self._hb_thread.start()

    def _stop_heartbeat(self) -> None:
        if self._hb_thread is None:
            return
        assert self._hb_stop is not None
        self._hb_stop.set()
        # A paint in flight finishes under the lock; never join from the beat itself.
        if self._hb_thread is not threading.current_thread():
            self._hb_thread.join(timeout=1.0)
        self._hb_thread = None
        self._hb_stop = None

    def finalize(self, block: Block | Callable[[], Block] | None = None) -> None:
        """Lock ``block`` into scrollback as static history and restore the cursor.

        Always renders ``block`` (it bypasses the throttle), so the final frame
        is never the one the throttle happened to drop. Stops the heartbeat
        first so no beat can repaint over the deposited frame. A no-op when
        inactive.
        """
        self._stop_heartbeat()
        with self._lock:
            if self._renderer is not None:
                self._renderer.finalize(block() if callable(block) else block)  # type: ignore[attr-defined]
                self._renderer = None
                self._last_frame = None
        _unregister(self)

    def dismiss(self) -> None:
        """Erase the live frame and close the region, leaving nothing in scrollback.

        ``finalize`` deposits a frame because the frame is worth keeping (the
        resolved bars of an ingest). A region whose frame was only *chrome* for
        an answer printed afterwards — doctor's progress panel ahead of its
        findings report — wants the opposite: wipe the panel, print the answer
        where it started. A no-op when inactive.
        """
        self._stop_heartbeat()
        with self._lock:
            if self._renderer is not None:
                self._renderer.clear()  # type: ignore[attr-defined]
                self._renderer.finalize(None)  # type: ignore[attr-defined]
                self._renderer = None
                self._last_frame = None
        _unregister(self)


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
