"""The progress-event contract — one typed stream every action command emits."""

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

    tally: Mapping[str, int] = field(default_factory=dict)

    # Lifecycle -------------------------------------------------------------
    status: str = "progress"
    """``progress`` | ``done`` | ``error`` | ``skipped``."""

    terminal: bool = False
    """Force a paint past the throttle — a group's start, an error, completion.

    The moments not to drop to the throttle (see ``LiveRegion.update``).
    """

    message: str | None = None
    """The group's *current* phase text — not sticky: an event without one clears it."""


class ByteCount(int):
    pass


# The sink shape every producer accepts. A type alias so producers and the
# consumer share one name (mirrors how ``run_ingest`` types ``on_event``).
ProgressSink = Callable[[ProgressEvent], None]
