"""Read screen state from the VT commands sent to an in-memory terminal."""

import re
import unicodedata
from threading import Condition, current_thread

from fakes.terminal import FakeTTY

_CSI = re.compile(r"\x1b\[([\d;?]*)([@-~])")


def columns(text):
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)


class LiveScreen(FakeTTY):
    """Model line-relative writes without assuming frame batching or diffing."""

    def __init__(self):
        super().__init__()
        self.cursor_visible = True
        self._lines = [""]
        self._row = 0
        self._col = 0
        self._change = Condition()

    @property
    def lines(self):
        with self._change:
            return tuple(line.rstrip() for line in self._lines if line.strip())

    def wait_for_lines(self, predicate):
        with self._change:
            return self._change.wait_for(lambda: predicate(self.lines), timeout=2)

    def write(self, text):
        with self._change:
            for i, part in enumerate(_CSI.split(text)):
                if i % 3 == 1:
                    params = part
                elif i % 3 == 2:
                    if part in ("A", "B"):
                        self._row += (1 if part == "B" else -1) * int(params or "1")
                        self._row = max(self._row, 0)
                    elif part == "K" and self._row < len(self._lines):
                        self._lines[self._row] = "" if params == "2" else self._lines[self._row][:self._col]
                    elif params == "?25" and part in ("h", "l"):
                        self.cursor_visible = part == "h"
                    elif part != "m" and params != "?2026":
                        raise AssertionError(f"Unsupported VT command: {params}{part}")
                else:
                    for char in part:
                        if char == "\n":
                            self._row += 1
                            self._col = 0
                        elif char == "\r":
                            self._col = 0
                        else:
                            while self._row >= len(self._lines):
                                self._lines.append("")
                            line = self._lines[self._row].ljust(self._col)
                            self._lines[self._row] = line[:self._col] + char + line[self._col + 1:]
                            self._col += 1
            result = super().write(text)
            self._change.notify_all()
            return result


class Clock:
    """Manually advanced time; remember which threads read it."""

    def __init__(self):
        self.t = 0.0
        self.readers = set()

    def __call__(self):
        self.readers.add(current_thread())
        return self.t
