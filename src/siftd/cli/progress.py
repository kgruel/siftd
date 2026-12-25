"""The line at a terminal that says how far a command is. It is written over as the work goes on, and gone before
anything else is printed. Where no terminal is, as in a pipe or for a timer, nothing is said."""

from __future__ import annotations

import time
from types import TracebackType
from typing import TextIO

_EVERY = 0.1  # seconds, so that writing it costs nothing beside the work


class Line:
    """To be used as a context manager: at its end the line is gone."""

    def __init__(self, out: TextIO) -> None:
        self._out, self._shown, self._what, self._at = out, "", "", 0.0

    def __enter__(self) -> Line:
        return self

    def __exit__(self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
        self._show("")

    def step(self, what: str, done: int, of: int) -> None:
        """What :data:`siftd.progress.Step` says."""
        now = time.monotonic()
        if what == self._what and now - self._at < _EVERY:
            return
        self._what, self._at = what, now
        count = f"{done:,} of {of:,}" if of else f"{done:,}" if done else ""
        self._show(f"{what}: {count}" if count else what)

    def tell(self, line: str) -> None:
        """Print a line that stays."""
        self._show("")
        print(line, file=self._out, flush=True)

    def _show(self, text: str) -> None:
        if text != self._shown:
            self._out.write("\r" + text.ljust(len(self._shown)) + ("" if text else "\r"))
            self._out.flush()
            self._shown = text


def looks_on(out: TextIO) -> bool:
    """Whether a person sits where ``out`` goes."""
    return bool(getattr(out, "isatty", lambda: False)())
