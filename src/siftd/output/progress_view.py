"""The generic ``ProgressEvent`` consumer — one renderer for every action bar.

The companion to ``domain.progress``: where that defines the contract every
long-running command emits, this reads the stream and paints it. It is the
single ``LiveRegion``-driven consumer the dissolution promised — new commands
stop inventing a progress shape and a bespoke plain branch; they emit
``ProgressEvent``\\s and hand ``feed`` to their producer.

A consumer is a switch over the two proven block **shapes** (no new painted
primitives — it composes ``output.live``'s row builders):

  - ``"bars"`` — stacked, one ``bar_row`` per ``group`` (ingest's shape). A
    group with a known ``total`` draws a determinate fraction; ``total is None``
    draws the indeterminate **sweep** (``sweep_row``), its frame advancing with
    the event stream.
  - ``"steps"`` — a ``text_row`` step-log (doctor-fix's shape): each resolved
    group is a ``✓``/``✗`` line; the in-flight group shows a spinner.

Usage mirrors ``LiveRegion`` (the CLI branches once on ``active``)::

    consumer = ProgressConsumer(shape="steps")
    with consumer:
        if consumer.active:
            run_work(on_progress=consumer.feed)   # live bars
        else:
            run_work(on_progress=plain_print)      # caller's plain path

``tally`` cells render as the ``metric`` thread (the dc.html ``kept 37``);
the degrade gate, throttle, ASCII degradation and NO_COLOR stripping all come
from ``LiveRegion`` / the ambient theme, unchanged.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from time import perf_counter
from typing import TYPE_CHECKING

from siftd.domain.progress import ProgressEvent, ProgressSink
from siftd.output.live import TICK, LiveRegion, bar_row, spinner_glyph, sweep_row, text_row

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import TextIO

    from painted import Block, Style

# The narrowest bar still worth drawing; below this, tally cells drop instead.
_MIN_BAR = 6
# Rows left to the surrounding command output (its preamble, the shell prompt)
# when deriving the frame's height budget from the terminal.
_HEIGHT_RESERVE = 4
# Columns the bar gives up so an in-flight phase message stays readable.
_PHASE_RESERVE = 16

# Re-exported so a CLI consumer (which may import ``output`` but not ``domain``
# per the layering) gets the consumer and the event it feeds from one module.
__all__ = [
    "ProgressConsumer",
    "ProgressEvent",
    "ProgressSink",
    "blocking_step",
    "progress_phrase",
]


def _fit_height(items: list[_GroupState]) -> tuple[list[_GroupState], int]:
    """Clip the group list to the terminal's height budget; return ``(shown, hidden)``.

    The ephemeral tier addresses its rows relatively, so a frame taller than the
    viewport scrolls its own top away and every later repaint lands off by the
    overflow — the same tear an over-wide row causes. Twenty discovered ingest
    adapters on a 12-row terminal is not hypothetical, so the block keeps what
    fits and says how many it elided. Nothing is lost: the per-group detail the
    command reports after the region closes is unaffected.
    """
    from siftd.output.terminal import term_height

    budget = max(1, term_height() - _HEIGHT_RESERVE)
    if len(items) <= budget:
        return items, 0
    # One row goes to the "+k more" line itself.
    keep = max(1, budget - 1)
    return items[:keep], len(items) - keep


def _plain_line(g: _GroupState, shape: str) -> str:
    """One-line text form of a group's state, for the non-TTY path.

    The same information the row carries, in the order a reader scans it, so a
    log file and a terminal tell the same story. A ``steps`` group is just its
    phase text (the label is the row's identity on screen, not news in a log),
    and a step with nothing to say yields "" — the caller prints nothing.
    """
    if shape == "steps":
        if not g.message:
            return ""
        return f"{g.message} ({g.status})" if g.status in ("error", "skipped") else g.message
    parts = [g.label]
    if g.message:
        parts.append(g.message)
    if g.total:
        parts.append(f"{g.index or 0}/{g.total}")
    elif g.index:
        parts.append(str(g.index))
    parts.extend(f"{k} {v}" for k, v in g.tally.items())
    if g.status in ("error", "skipped"):
        parts.append(f"({g.status})")
    return " · ".join(parts)


class _Step:
    """Handle a blocking command holds while :func:`blocking_step` runs.

    ``phase`` updates the spinner's text as the work moves through stages;
    ``finish`` sets the text the resolved ✓ row carries. Both are best-effort
    no-ops when nothing is rendering.
    """

    def __init__(self, consumer: ProgressConsumer, group: str) -> None:
        self._consumer = consumer
        self._group = group
        self._final: str | None = None

    def _feed(self, message: str | None, status: str) -> None:
        self._consumer.feed(ProgressEvent(
            group=self._group, message=message, status=status, terminal=True,
        ))

    def phase(self, text: str) -> None:
        """Report the stage now running (``compacting``, ``copying pages 40%``)."""
        self._feed(text, "progress")

    def sink(self, prefix: str | None = None) -> ProgressSink:
        """A ``ProgressSink`` that folds an inner producer's stream into this step.

        Lets a step that calls a producer (``doctor fix`` running ``build_index``)
        surface the inner progress as its own phase text, so there is still one
        consumer and one block rather than a nested region.
        """
        def _sink(event: ProgressEvent) -> None:
            if event.status != "progress":
                return
            detail = progress_phrase(event)
            if detail:
                self.phase(f"{prefix} {detail}" if prefix else detail)
        return _sink

    def finish(self, text: str) -> None:
        """Set the text the resolved row carries (defaults to the step's label)."""
        self._final = text


def progress_phrase(event: ProgressEvent) -> str:
    """The short human phrase for one event: ``embedding 1,204/9,880``."""
    from siftd.output.common import fmt_count

    parts = []
    if event.message:
        parts.append(event.message)
    if event.total:
        parts.append(f"{fmt_count(event.index or 0)}/{fmt_count(event.total)}")
    return " ".join(parts)


@contextmanager
def blocking_step(
    label: str,
    *,
    stream: TextIO | None = None,
    enabled: bool = True,
    plain: Callable[[str], None] | None = None,
) -> Iterator[_Step]:
    """Run one blocking operation under a single live step row.

    The shape every "prints nothing, then blocks for a minute" command wanted:
    ``db vacuum``, ``backup``, ``restore``, ``slice``, ``merge``, the FTS and
    rollup rebuilds. The row shows a spinner (kept turning by the region's
    heartbeat, since these calls never yield) plus the current phase, and
    resolves to ✓ / ✗ when the body returns or raises. It is the same
    ``ProgressConsumer(shape="steps")`` ``doctor fix`` uses — one consumer, no
    bespoke spinner — just sized to a single step.

    Off-TTY the consumer is inactive: ``plain`` (if given) receives the same
    lines, otherwise the command's existing plain output stands alone.
    """
    consumer = ProgressConsumer(
        shape="steps", live=LiveRegion(stream=stream, enabled=enabled), plain=plain,
    )
    step = _Step(consumer, label)
    with consumer:
        # Enter with no phase text: the live row shows the label beside its
        # spinner, and the plain path stays silent until there is something to
        # say (a bare label line is noise in a log).
        step._feed(None, "progress")
        try:
            yield step
        except BaseException:
            step._feed(f"{label}: failed", "error")
            raise
        # ``None`` when the caller set no closing text: the live row resolves to
        # ✓ beside the label, and the plain path prints nothing extra.
        step._feed(step._final, "done")


@dataclass
class _GroupState:
    """Folded state for one ``group`` (a bar / a step)."""

    label: str
    index: int | None = None
    total: int | None = None
    tally: dict[str, int] = field(default_factory=dict)
    status: str = "progress"
    message: str | None = None


class ProgressConsumer:
    """Folds a ``ProgressEvent`` stream into a re-painting live block.

    Holds per-``group`` state in first-seen order and repaints through a
    ``LiveRegion`` on each ``feed``. Terminal events (a group's start / error /
    completion) force a paint past the throttle.

    Animation (spinner, sweep, shimmer) runs on **wall time**, not event count:
    the frame is ``elapsed / TICK``, and the region's heartbeat repaints every
    ``heartbeat`` seconds, so motion continues while the producer blocks (a
    push window can take minutes) and stays smooth under a burst of events
    (ingest's thousands of skips no longer jitter the sweep). ``heartbeat=None``
    disables the thread (event-driven repaint only); ``clock`` is injectable
    for tests.
    """

    def __init__(
        self,
        *,
        shape: str = "bars",
        live: LiveRegion | None = None,
        label_width: int | None = None,
        bar_width: int | None = None,
        heartbeat: float | None = TICK,
        clock: Callable[[], float] = perf_counter,
        plain: Callable[[str], None] | None = None,
        plain_interval: float = 2.0,
    ) -> None:
        if shape not in ("bars", "steps"):
            raise ValueError(f"unknown progress shape: {shape!r}")
        self.shape = shape
        self._live = live if live is not None else LiveRegion()
        self._label_width = label_width
        self._bar_width = bar_width
        self._groups: dict[str, _GroupState] = {}
        self._heartbeat = heartbeat
        self._clock = clock
        self._plain = plain
        self._plain_interval = plain_interval
        self._plain_last: float | None = None
        self._plain_prev: str | None = None
        self._t0 = clock()
        # Guards _groups: feed() runs on the producer thread, _block() also
        # runs on the heartbeat thread.
        self._state_lock = threading.Lock()

    @property
    def active(self) -> bool:
        """True iff the live region is driving the renderer (enabled + Unicode TTY)."""
        return self._live.active

    def __enter__(self) -> ProgressConsumer:
        self._live.__enter__()
        self._t0 = self._clock()
        if self._heartbeat is not None:
            self._live.start_heartbeat(self._block, self._heartbeat)
        return self

    def __exit__(self, *exc: object) -> bool:
        # Deposit the final frame before the region restores the cursor, so the
        # resolved bars/steps land in scrollback (skipped on an exception path,
        # where there is no clean final frame to deposit).
        if self._live.active and exc == (None, None, None):
            self._live.finalize(self._block)
        self._live.__exit__(*exc)
        return False

    def feed(self, event: ProgressEvent) -> None:
        """Fold one event into group state and repaint (throttled unless terminal)."""
        with self._state_lock:
            g = self._groups.get(event.group)
            if g is None:
                g = _GroupState(label=event.group)
                self._groups[event.group] = g
            if event.index is not None:
                g.index = event.index
            # ``total`` is the group's *current* size, reflected exactly each
            # event — including None, which flips a previously-determinate bar to
            # the sweep (push's bisection grows the work mid-flight). A producer
            # that knows the total re-sends it every event (push does); one that
            # never knows it (migrate steps) simply never carries it.
            g.total = event.total
            if event.tally:
                g.tally = dict(event.tally)
            g.status = event.status
            # ``message`` is the group's *current* phase: an event without one
            # clears it, so a stale "uploading 40%" never outlives its phase.
            g.message = event.message
        if self._live.active:
            # Pass the builder, not a block: the region builds it under its paint
            # lock (only if the throttle lets it through).
            self._live.update(self._block, force=event.terminal)
        elif self._plain is not None:
            self._feed_plain(event)

    # --- the plain (non-TTY) path ------------------------------------------

    def _feed_plain(self, event: ProgressEvent) -> None:
        """One line per resolved group, plus a slow heartbeat line while working.

        The degraded tier is not "no feedback": a piped ``siftd embed`` or a cron
        ``ingest`` still wants to see that something is happening and what it
        finished with. Resolutions (done / error / skipped) always print; in-flight
        events print at most every ``plain_interval`` seconds, so a producer that
        emits per batch does not flood a log file.
        """
        assert self._plain is not None
        # ``steps`` phases are discrete stages a few per operation, so each new
        # one prints; ``bars`` events arrive per batch, so in-flight ones are
        # rate-limited. Either way a repeat of the last line is dropped.
        if event.status == "progress" and self.shape != "steps":
            now = self._clock()
            if self._plain_last is not None and (now - self._plain_last) < self._plain_interval:
                return
            self._plain_last = now
        with self._state_lock:
            g = self._groups[event.group]
            line = _plain_line(g, self.shape)
        if line and line != self._plain_prev:
            self._plain_prev = line
            self._plain(line)

    def _frame(self) -> int:
        """The wall-clock animation frame (one per ``TICK`` since entry)."""
        return int((self._clock() - self._t0) / TICK)

    # --- block assembly ----------------------------------------------------

    def _block(self) -> Block:
        from painted import Block

        with self._state_lock:
            items = [_GroupState(**vars(g)) for g in self._groups.values()]
        if not items:
            return Block.empty(0, 0)
        items, hidden = _fit_height(items)
        block = self._steps_block(items) if self.shape == "steps" else self._bars_block(items)
        if hidden:
            from painted import current_palette, join_vertical

            more = text_row([(f"  \u2026 +{hidden} more", current_palette().muted)])
            block = join_vertical(block, more)
        return block

    def _steps_block(self, items: list[_GroupState]) -> Block:
        from painted import current_icons, current_palette, join_vertical

        from siftd.output.theme import live_style

        pal = current_palette()
        ic = current_icons()
        rows = []
        frame = self._frame()
        for g in items:
            text = g.message or g.label
            if g.status == "progress":
                rows.append(text_row([(f"  {spinner_glyph(frame)} ", live_style()), (f"{text}...", pal.muted)]))
            elif g.status == "error":
                rows.append(text_row([(f"  {ic.error} ", pal.error), (text, None)]))
            elif g.status == "skipped":
                rows.append(text_row([(f"  {ic.rank_tail} ", pal.muted), (text, pal.muted)]))
            else:  # done
                rows.append(text_row([(f"  {ic.ok} ", pal.success), (text, None)]))
        return join_vertical(*rows)

    def _bars_block(self, items: list[_GroupState]) -> Block:
        from painted import current_icons, current_palette, join_vertical

        from siftd.output.terminal import term_width
        from siftd.output.theme import body_style, domain_styles, live_style

        pal = current_palette()
        ic = current_icons()
        ds = domain_styles()

        from painted.core._text_width import display_width

        label_width = self._label_width or max(12, max(display_width(g.label) for g in items))
        width = term_width()
        frame = self._frame()

        # Shared column widths so a multi-group block (ingest's per-adapter rows)
        # aligns vertically: each tally key's value right-aligns to the widest
        # value under that key across all groups, and the done/total count to the
        # widest count. A single-group caller (push) is unaffected — max-of-one is
        # the value's own width.
        tally_w: dict[str, int] = {}
        for g in items:
            for key, value in g.tally.items():
                tally_w[key] = max(tally_w.get(key, 0), len(str(value)))
        count_w = max((len(f"{g.index or 0}/{g.total}") for g in items if g.total), default=0)

        # Width budget from the real trailing cells, not a fixed guess: a row
        # wider than the terminal soft-wraps and every relative-addressed repaint
        # then lands a row off (the tear). Keep the last column spare (autowrap),
        # give the bar what is left (capped at 28), and if even a minimum bar
        # does not fit, drop tally cells from the end — the leftmost cells are
        # the producer's most important.
        budget = width - 1
        keys = list(tally_w)

        def _trail(g: _GroupState, shown: list[str], phase: bool) -> int:
            count = (count_w + 2) if g.total else 0
            cells = sum(
                (2 if i else 0) + display_width(k) + 1 + tally_w[k]
                for i, k in enumerate(shown) if k in g.tally
            )
            # An in-flight phase ("uploading 43%") outranks extra bar length.
            msg = 1 + min(_PHASE_RESERVE, display_width(g.message)) if phase and g.message and g.status == "progress" else 0
            return 2 + count + cells + 3 + msg  # lead gap + count + tally + "  <glyph>" + phase

        def _max_trail(shown: list[str], phase: bool) -> int:
            return max(_trail(g, shown, phase) for g in items)

        fixed = label_width + 2
        # Tally cells drop only for lack of room for themselves (a phase is
        # truncated, never the reason a count disappears) …
        while keys and fixed + _MIN_BAR + _max_trail(keys, phase=False) > budget:
            keys.pop()
        # … but the bar yields length to the phase before the phase is cut.
        bar_width = self._bar_width or max(_MIN_BAR, min(28, budget - fixed - _max_trail(keys, phase=True)))
        shown = set(keys)

        rows = []
        for g in items:
            # Trailing tally cells: the metric thread (the dc.html "kept 37"),
            # each value right-aligned to its column's shared width. A free
            # mapping — every cell is formatted; nobody branches on keys.
            segments: list[tuple[str, Style | None]] = []
            visible = [(k, v) for k, v in g.tally.items() if k in shown]
            for i, (key, value) in enumerate(visible):
                prefix = "  " if i else ""
                segments.append((f"{prefix}{key} ", None))
                segments.append((f"{value!s:>{tally_w[key]}}", ds.metric))

            # The done/total count rides ahead of the tally on a determinate bar,
            # right-aligned to the widest count; an indeterminate (total is None)
            # group has no honest denominator.
            if g.total:
                count_text = f"{g.index or 0}/{g.total}"
                lead = [(f"{count_text:>{count_w}}", pal.muted), ("  ", None)]
            else:
                lead = []

            if g.status in ("done", "skipped"):
                # A clean resolved frame for scrollback: a full bar with ✓, no
                # shimmer and no sweep. push now emits done (it used to leave a
                # spinner stuck at 100%); pull already did.
                rows.append(bar_row(
                    g.label, 1.0, label_width=label_width, bar_width=bar_width,
                    segments=[*lead, *segments], glyph=ic.ok, glyph_style=pal.success,
                    label_style=pal.muted, fill_style=live_style(),
                    filled_char="━", empty_char="─",
                ))
            elif g.total is None:
                # Indeterminate: a solid window sweeping an empty track. An error
                # freezes it with ✗; otherwise it animates with the spinner mark.
                if g.status == "error":
                    tail, glyph, gstyle = segments, ic.error, pal.error
                else:
                    tail, glyph, gstyle = self._in_flight_tail(
                        g, segments, frame, label_width + 2 + bar_width, width,
                    ), "", None
                rows.append(sweep_row(
                    g.label, frame, label_width=label_width, bar_width=bar_width,
                    segments=tail, glyph=glyph, glyph_style=gstyle,
                    label_style=pal.muted, fill_style=live_style(),
                    filled_char="━", empty_char="─",  # match the determinate thin rule
                ))
            elif g.status == "error":
                # Determinate but failed: freeze the bare fill (no shimmer) with ✗.
                rows.append(bar_row(
                    g.label, (g.index or 0) / g.total, label_width=label_width, bar_width=bar_width,
                    segments=[*lead, *segments], glyph=ic.error, glyph_style=pal.error,
                    label_style=pal.muted, fill_style=live_style(),
                    filled_char="━", empty_char="─",
                ))
            else:
                # Determinate, in flight: the fill shows progress and the brighter
                # shimmer window rides across it (the dc.html loading + sweep).
                rows.append(bar_row(
                    g.label, (g.index or 0) / g.total, label_width=label_width, bar_width=bar_width,
                    segments=self._in_flight_tail(
                        g, [*lead, *segments], frame, label_width + 2 + bar_width, width,
                    ),
                    label_style=pal.muted, frame=frame, fill_style=live_style(),
                    empty_style=pal.muted, shimmer_style=body_style(),
                    filled_char="━", empty_char="─",  # a thin rule, not a full block
                ))
        return join_vertical(*rows)


    @staticmethod
    def _in_flight_tail(
        g: _GroupState,
        segments: list[tuple[str, Style | None]],
        frame: int,
        used: int,
        width: int,
    ) -> list[tuple[str, Style | None]]:
        """Trailing cells for an in-flight bar: ``<segments>  <spinner> <phase>``.

        The group's ``message`` is its current phase (push: ``uploading 43%`` /
        ``remote merging``) and rides after the spinner, muted, truncated to the
        terminal width — an over-wide row wraps and tears the in-place frame.
        """
        from painted import current_palette
        from painted.core._text_width import display_width

        pal = current_palette()
        from siftd.output.theme import live_style

        tail: list[tuple[str, Style | None]] = [*segments, ("  ", None), (spinner_glyph(frame), live_style())]
        if g.message:
            # bar_row adds a leading "  " before the segments; keep one column spare.
            room = width - used - 2 - sum(display_width(t) for t, _ in tail) - 2
            if room >= 4:
                msg = g.message if display_width(g.message) <= room else g.message[: room - 1] + "…"
                tail.append((f" {msg}", pal.muted))
        return tail
