"""The progress-event contract — one typed stream every action command emits.

Ingest adapts its richer IngestEvent at the CLI boundary; other producers use
this stream directly. Domain marks units, while output decides display format.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ProgressEvent:
    """One unit of progress through looping work, for the live renderer.

    Producers expose ``on_progress: ProgressSink | None`` mirroring
    ``run_ingest(on_event=…)`` and emit one of these per work unit (and one
    ``terminal=True`` event at each group's start / error / completion).
    """

    # Identity --------------------------------------------------------------
    group: str
    """The bar/step a unit belongs to.

    ingest → adapter name; push → ``"windows"``; migrate → step label
    (``"merge workspaces"``). The renderer keys block state by this.
    """

    # Magnitude -------------------------------------------------------------
    index: int | None = None
    """Work units done within the group (the bar's numerator)."""

    total: int | None = None
    """Group size, or ``None`` when unknown/growing (e.g. push bisection)."""

    tally: Mapping[str, int] = field(default_factory=dict)
    """Running counts, with ByteCount marking quantities measured in bytes."""

    # Lifecycle -------------------------------------------------------------
    status: str = "progress"
    """``progress`` | ``done`` | ``error`` | ``skipped``."""

    terminal: bool = False
    """Force a paint past the throttle — a group's start, an error, completion.

    The moments not to drop to the throttle (see ``LiveRegion.update``).
    """

    message: str | None = None
    """The group's current phase / step text.

    Live: a ``steps`` row shows it as the step line; an in-flight ``bars`` row
    shows it after the spinner (push's ``uploading 43%``). It is *current*
    state, not sticky — an event without a message clears it. Also the text a
    plain / verbose (non-TTY) sink prints.
    """


class ByteCount(int):
    """A numeric progress tally measured in bytes."""


# The sink shape every producer accepts. A type alias so producers and the
# consumer share one name (mirrors how ``run_ingest`` types ``on_event``).
ProgressSink = Callable[[ProgressEvent], None]
