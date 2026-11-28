"""Reconcile Copilot CLI's cumulative session metrics with its durable per-call receipts."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from siftd.adapters.sdk import json_integer
from siftd.dateparse import to_utc
from siftd.domain import SessionModelUsage

COUNTERS = ("inputTokens", "outputTokens", "cacheReadTokens", "cacheWriteTokens")
type SourceSequence = tuple[str, int]


def _counts(usage: dict) -> Counter[str]:
    return Counter({
        field: count for field in COUNTERS
        if (count := json_integer(usage.get(field))) is not None and count >= 0
    })


def _time(at: str | None) -> datetime | None:
    if isinstance(at, str):
        try:
            return to_utc(at)
        except ValueError:
            return None
    return None


def _source_sequence(usage: dict) -> SourceSequence | None:
    accounting = usage.get("accounting")
    if isinstance(accounting, dict):
        source = accounting.get("sourceSessionId")
        sequence = json_integer(accounting.get("sequence"))
        if isinstance(source, str) and source and sequence is not None:
            return source, sequence
    return None


def _sum_metrics(entries: Iterable[tuple[object, Any]]) -> dict[str, Counter[str]]:
    totals: dict[str, Counter[str]] = {}
    for model, metric in entries:
        if not isinstance(model, str) or not model.strip() or not isinstance(metric, dict):
            continue
        usage = metric.get("usage")
        if isinstance(usage, dict) and (observed := _counts(usage)):
            totals.setdefault(model, Counter()).update(observed)
    return totals


def _model_metrics(data: dict) -> dict[str, Counter[str]]:
    # Model, provider and agent breakdowns overlap. Read one complete model
    # view, grouping providers only when the producer supplies that view alone.
    for metrics in (data.get("accountingSnapshot"), data):
        if not isinstance(metrics, dict):
            continue
        by_model = metrics.get("modelMetrics")
        if isinstance(by_model, dict) and (totals := _sum_metrics(by_model.items())):
            return totals
        providers = metrics.get("providerModelMetrics")
        if isinstance(providers, list):
            entries = ((p.get("modelId"), p.get("metrics")) for p in providers if isinstance(p, dict))
            if totals := _sum_metrics(entries):
                return totals
    return {}


@dataclass
class _Receipt:
    at: str | None
    sequence: SourceSequence | None
    tool_id: str | None
    model: str
    counts: Counter[str]


@dataclass
class _Snapshot:
    time: datetime | None
    position: int
    totals: dict[str, Counter[str]]
    watermarks: dict[str, int]
    complete_watermarks: bool
    tool_ids: set[str]

    def covers(self, receipt: _Receipt, position: int) -> bool:
        if receipt.tool_id is not None and receipt.tool_id in self.tool_ids:
            return True
        if receipt.sequence is not None:
            source, number = receipt.sequence
            if number <= self.watermarks.get(source, 0):
                return True
            if self.complete_watermarks:
                return False
        # Legacy records have no sequence watermark. Copilot stamps the event
        # when it records it in this session. Equal timestamps retain file order.
        stamp = _time(receipt.at)
        if self.time is not None and stamp is not None and stamp != self.time:
            return stamp < self.time
        return position < self.position


class CopilotAccounting:
    """Keep one root accounting snapshot and the receipts it does not yet cover."""

    def __init__(self):
        self._receipts: list[_Receipt] = []
        self._seen: set[SourceSequence | str] = set()
        self._tool_ids: set[str] = set()
        self._snapshot: _Snapshot | None = None

    def observe(self, usage: dict, at: str | None, event_id: object, *, tool_id: str | None = None) -> Counter[str] | None:
        """Return this event's observed counts, or None for a redelivery."""
        sequence = _source_sequence(usage)
        identity = sequence or (event_id if isinstance(event_id, str) and event_id else None)
        # A metered tool operation can be resent under a newer accounting sequence.
        repeated = identity in self._seen or tool_id in self._tool_ids
        if identity is not None:
            self._seen.add(identity)
        if tool_id is not None:
            self._tool_ids.add(tool_id)
        if repeated:
            return None
        observed = _counts(usage)
        model = usage.get("model")
        if isinstance(model, str) and model.strip() and observed:
            self._receipts.append(_Receipt(at, sequence, tool_id, model, observed))
        return observed

    def checkpoint(self, data: dict, at: str | None) -> None:
        totals = _model_metrics(data)
        if not totals:
            return  # A cache/credit-only checkpoint carries no token snapshot.
        raw_marks = data.get("usageAccountingWatermarks")
        marks = ({k: v for k, v in raw_marks.items() if json_integer(v) is not None and v >= 0}
                 if isinstance(raw_marks, dict) else None)
        stamp = _time(at)
        prior = self._snapshot
        if prior:
            if marks is not None and any(marks.get(k, 0) < n for k, n in prior.watermarks.items()):
                return
            # Only two complete watermark vectors establish an advance on their
            # own. A later unmarked snapshot may already include larger sequences.
            advances = marks is not None and prior.complete_watermarks and marks != prior.watermarks
            if not advances and stamp is not None and prior.time is not None and stamp < prior.time:
                return
        ids = data.get("toolUsageRequestIds")
        tool_ids = {key for key in ids if isinstance(key, str)} if isinstance(ids, list) else set()
        # A later legacy snapshot may omit identities. It still includes the
        # cumulative charges already proven by an earlier checkpoint.
        if prior:
            tool_ids.update(prior.tool_ids)
        floors = marks if marks is not None else (prior.watermarks if prior else {})
        self._snapshot = _Snapshot(stamp, len(self._receipts), totals, floors, marks is not None, tool_ids)

    def totals(self) -> list[SessionModelUsage]:
        snapshot = self._snapshot
        totals = {m: c.copy() for m, c in snapshot.totals.items()} if snapshot else {}
        for i, receipt in enumerate(self._receipts):
            if snapshot is None or not snapshot.covers(receipt, i):
                totals.setdefault(receipt.model, Counter()).update(receipt.counts)
        return [SessionModelUsage(model, c.get("inputTokens"), c.get("outputTokens"),
                                  c.get("cacheReadTokens"), c.get("cacheWriteTokens"))
                for model, c in totals.items()]
