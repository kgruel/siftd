"""The gate's two lanes, used by every check in ``tests/architecture/`` in place of ``Report.check()``.

What a worker can fix without touching the gate blocks in every lane. What only an owner edit of the gate can
settle (a paid debt's stale entry, a new module to classify, a new known failure to accept) is pending: a
warning in the default lane, a failure in the review lane (``SIFTD_GATE_REVIEW=1``, the merge gate). Either way
it reads ``PENDING OWNER EDIT: LEDGER: what: the edit``, one line per item, which ``./dev review`` lists.
"""

from __future__ import annotations

import os
import warnings
from collections.abc import Mapping

from archpin import Finding, Report

PREFIX = "PENDING OWNER EDIT: "
PAID = frozenset({"VANISHED", "COUNT_DOWN"})  # a debt was paid: only deleting or lowering its entry settles it
GROWTH = frozenset({"NEW", "COUNT_UP"})  # new debt: blocks, unless the ledger is one the owner accepts into


def review_lane() -> bool:
    return os.environ.get("SIFTD_GATE_REVIEW") == "1"


def pending(*items: str, review: bool | None = None) -> None:
    """Report each item as pending: warn in the default lane, fail with all of them in the review lane."""
    __tracebackhide__ = True
    if not items:
        return
    if review_lane() if review is None else review:
        raise AssertionError("\n".join(PREFIX + item for item in items))
    for item in items:
        # A plain UserWarning: pytest-xdist re-imports a warning's category in its controller, which cannot
        # import this module, so a category of our own would crash the run.
        warnings.warn(PREFIX + item, UserWarning, stacklevel=2)


def blocking(report: Report, waits: frozenset[str] = PAID) -> list[Finding]:
    """The findings a worker must fix: every kind not in ``waits``."""
    return [f for f in report.findings if f.kind not in waits]


def pending_items(
    report: Report, ledger: str | None = None, waits: frozenset[str] = PAID, notes: Mapping[str, str] | None = None
) -> list[str]:
    """``report``'s pending items, one line each; fails with the whole report when any finding blocks."""
    __tracebackhide__ = True
    if blocking(report, waits):
        raise AssertionError(report.render())
    notes = notes or {}
    return [
        f"{ledger or report.rule}: {f.kind} {f.key}: {f.fix}" + (f" [{notes[f.key]}]" if f.key in notes else "")
        for f in report.findings
    ]


def hold(report: Report, ledger: str | None = None, *, review: bool | None = None) -> None:
    """``Report.check()`` for two lanes: blocking findings fail; paid debt is pending."""
    __tracebackhide__ = True
    pending(*pending_items(report, ledger), review=review)
