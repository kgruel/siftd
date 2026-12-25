"""How far work is that takes long, for whoever looks on: the command line shows it to a person at a terminal."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator

#: Told what is being done, how many of them are done, and of how many: 0 of 0 where there is nothing to count, and of 0
#: where nobody knows how many there are.
Step = Callable[[str, int, int], None]


def nobody(what: str, done: int, of: int) -> None:
    """For where nobody looks on."""


def each[T](these: Iterable[T], step: Step, what: str, *, of: int = 0) -> Iterator[T]:
    """``these``, with ``step`` told of each once it is done with."""
    done = 0
    step(what, done, of)
    for one in these:
        yield one
        del one  # whoever took it may have let go of it, and it may be large
        done += 1
        step(what, done, of)
