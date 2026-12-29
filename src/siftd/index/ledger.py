"""What harnesslog could not take in of a log, as the index keeps it: pure rules over ``Assembly.ledger``.

A harness changes the format of its logs without telling anyone. harnesslog counts every record it does not know
(``UNKNOWN``) and every one it knows and finds no place for (``ORPHAN``), each with a reason. The index keeps those
counts by log (``source_ledger``), and `siftd ingest` and `siftd doctor` say them.

A reason is a name and never what a record says. harnesslog makes many of them of a value in the log, as in
``type:<type>``, and a log may hold anything there, a whole message too: :func:`reason_name` lets through what is
formed as the name of a kind is, and nothing of anything else.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass

from harnesslog import At, Ledger, Line
from harnesslog.records import Disposition, Record, Unknown

from siftd.index._rules import safe_utc_z

#: Stands for every reason that is not formed as a name.
UNNAMED = "(not shown: no name)"
#: The disposition of a log that is left out whole, which is siftd's to say (:mod:`siftd.index.reading`): its reason is
#: what became of the reading. It counts no records.
UNREAD = "unread"

# harnesslog's own reasons in words. Another in words, of a later release, is UNNAMED until it is added here.
_IN_WORDS = frozenset(
    {
        "no type",
        "nothing to attach to",
        "target key never appeared",
        "parent key never appeared",
        "its call was never placed",
        "tool result with no call",
    }
)
_LONGEST_NAME = 80
# `response_item/message:role:critic`, `patch:kind-9`, `part:toolInvocationSerialized`: at most six words to a part, no
# space, no path, and too few digits together for an id, a date or a key.
_WORD = r"(?:[A-Za-z]{1,40}[0-9]{0,3}|[0-9]{1,2})"
_PART = rf"_?{_WORD}(?:[-_.]{_WORD}){{0,5}}"
_NAME = re.compile(rf"{_PART}(?:/{_PART})?(?::{_PART})*")

# Unknown to harnesslog, and no sign of a new format. A harness that is stopped while it writes leaves half a line. The
# others say of a record that was taken in that the log leaves its tokens open, which no newer harnesslog can settle.
_USUAL = frozenset(
    {
        "malformed",
        "message:tokens.reasoning-ambiguous",
        "usage_record:ambiguous-snapshot-model",
        "usage_record:no-matching-message",
    }
)


@dataclass(frozen=True, slots=True, order=True)
class LedgerEntry:
    """How many records of one log were not taken in for one reason, and where to look at the first.

    ``line`` is None for an orphan, which only the end of the log shows to be one, and in a log that is not read by
    lines. ``first_at`` is when that record was written, by the nearest record before it that says when, else the
    nearest after; for an orphan it is when the log begins.
    """

    disposition: str
    reason: str
    records: int
    first_at: str | None
    line: int | None


def reason_name(reason: str) -> str:
    """``reason`` when it is harnesslog's own words or formed as a name is, and else UNNAMED: not even a part of it."""
    if reason in _IN_WORDS or (len(reason) <= _LONGEST_NAME and _NAME.fullmatch(reason)):
        return reason
    return UNNAMED


def is_news(disposition: str, reason: str) -> bool:
    """Whether an entry tells of a format harnesslog does not know, so that somebody should hear of it unasked."""
    return disposition == Disposition.UNKNOWN and reason not in _USUAL


def ledger_entries(
    ledger: Ledger, read_again: Callable[[], Iterable[tuple[At, Record, Line | None]]], *, whole: bool
) -> tuple[LedgerEntry, ...]:
    """The entries of one log, in order. ``read_again`` gives its records once more, for where and when: the ledger only
    counts, and a log with nothing to tell is not read twice.

    In a log that is not ``whole``, because lines of it were erased, a result whose call was erased is no news to
    whoever erased it: its orphans are left out.
    """
    counts: Counter[tuple[Disposition, str]] = Counter()
    for (disposition, reason), records in ledger.reasons.items():
        if disposition is Disposition.UNKNOWN or (whole and disposition is Disposition.ORPHAN):
            counts[disposition, reason_name(reason)] += records
    if not counts:
        return ()
    unknown = {reason for disposition, reason in counts if disposition is Disposition.UNKNOWN}
    begins, places = _first_places(read_again(), unknown)
    return tuple(
        sorted(
            LedgerEntry(disposition.value, reason, records, *places[reason])
            if disposition is Disposition.UNKNOWN
            else LedgerEntry(disposition.value, reason, records, begins, None)
            for (disposition, reason), records in counts.items()
        )
    )


def _first_places(
    records: Iterable[tuple[At, Record, Line | None]], wanted: Collection[str]
) -> tuple[str | None, dict[str, tuple[str | None, int | None]]]:
    """When a log begins, and of each reason in ``wanted`` when and in which line it first comes. Reads no further than
    it has to."""
    begins = now = None
    first: dict[str, tuple[str | None, int | None]] = {}
    for at, record, _raw in records:
        now = _written_at(record) or now
        if begins is None and now is not None:
            begins = now
            first = {reason: (now, line) for reason, (_, line) in first.items()}
        if isinstance(record, Unknown) and (reason := reason_name(record.reason)) in wanted:
            first.setdefault(reason, (now, at.line))
        if begins is not None and len(first) == len(wanted):
            break
    return begins, first


def _written_at(record: Record) -> str | None:
    """When ``record`` says it was written, as an instant and nothing else that may stand in its place."""
    said = getattr(record, "at", None) or getattr(record, "started_at", None)
    try:
        return safe_utc_z(said) if isinstance(said, str) else None
    except OverflowError:  # the year 9999 west of UTC
        return None
