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
        observations = totals.setdefault(model, Counter())
        if isinstance(usage, dict):
            observations.update(_counts(usage))
    return totals


def _model_metrics(data: dict) -> dict[str, Counter[str]]:
    # Model, provider and agent breakdowns overlap. Read one complete model
    # view, grouping providers only when the producer supplies that view alone.
    for metrics in (data.get("accountingSnapshot"), data):
        if not isinstance(metrics, dict):
            continue
        by_model = metrics.get("modelMetrics")
        if isinstance(by_model, dict):
            totals = _sum_metrics(by_model.items())
            if any(totals.values()):
                return totals
        providers = metrics.get("providerModelMetrics")
        if isinstance(providers, list):
            entries = ((p.get("modelId"), p.get("metrics")) for p in providers if isinstance(p, dict))
            totals = _sum_metrics(entries)
            if any(totals.values()):
                return totals
    return {}


@dataclass
class Receipt:
    position: int
    at: str | None
    sequence: SourceSequence | None
    tool_id: str | None
    model: str | None
    counts: Counter[str]


@dataclass
class _Snapshot:
    time: datetime | None
    position: int
    totals: dict[str, Counter[str]]
    watermarks: dict[str, int]
    complete_watermarks: bool
    tool_ids: set[str]

    def covers(self, receipt: Receipt) -> bool:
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
        return receipt.position < self.position


class CopilotAccounting:
    """Keep one root accounting snapshot and the receipts it does not yet cover."""

    def __init__(self):
        self._receipts: list[Receipt] = []
        self._seen: set[SourceSequence | str] = set()
        self._tool_ids: set[str] = set()
        self._snapshot: _Snapshot | None = None

    def observe(self, usage: dict, at: str | None, event_id: object, *, tool_id: str | None = None) -> Receipt | None:
        """Return this receipt, or None for a redelivery."""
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
        receipt = Receipt(len(self._receipts), at, sequence, tool_id,
                          model if isinstance(model, str) and model.strip() else None, observed)
        self._receipts.append(receipt)
        return receipt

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

    def billed_model(self, receipt: Receipt) -> tuple[str | None, bool]:
        """A covered receipt follows its snapshot's model keys when identifiable."""
        snapshot = self._snapshot
        if snapshot is None or not snapshot.covers(receipt):
            return receipt.model, False
        if receipt.model in snapshot.totals:
            return receipt.model, True
        if len(snapshot.totals) == 1:
            return next(iter(snapshot.totals)), True
        return None, True

    def _covered_counts(self) -> tuple[dict[str | None, Counter[str]], Counter[str | None]]:
        totals: dict[str | None, Counter[str]] = {}
        cache_only: Counter[str | None] = Counter()
        for receipt in self._receipts:
            model, covered = self.billed_model(receipt)
            if covered and receipt.counts:
                totals.setdefault(model, Counter()).update(receipt.counts)
                if "inputTokens" not in receipt.counts:
                    cache_only[model] += receipt.counts["cacheReadTokens"] + receipt.counts["cacheWriteTokens"]
        return totals, cache_only

    def unallocated(self) -> Counter[str]:
        """Minimum extra usage proven by receipts that could belong to several snapshot models."""
        snapshot = self._snapshot
        if snapshot is None or len(snapshot.totals) < 2:
            return Counter()
        known, cache_only = self._covered_counts()
        ambiguous = known.pop(None, Counter())
        if cache_only[None]:
            ambiguous["inputTokens"] += cache_only[None]
        for field, observed in ambiguous.items():
            if all(field in counts for counts in snapshot.totals.values()):
                ambiguous[field] = 0
                continue
            # For a partially reported direction an unknown-model receipt can
            # overlap only the part of a reported total not claimed by other,
            # identifiable calls. The excess is unallocated, hence unpriced.
            available = 0
            for model, counts in snapshot.totals.items():
                floor = counts[field]
                if field == "inputTokens" and field not in counts:
                    floor = counts["cacheReadTokens"] + counts["cacheWriteTokens"]
                claimed = known.get(model, Counter())[field]
                if field == "inputTokens":
                    claimed += cache_only[model]
                available += max(0, floor - claimed)
            ambiguous[field] = max(0, observed - available)
        return ambiguous

    def totals(self) -> list[SessionModelUsage]:
        snapshot = self._snapshot
        totals = {m: c.copy() for m, c in snapshot.totals.items()} if snapshot else {}
        # A published zero overrides receipts. Missing directions retain all
        # available receipt evidence, including calls with no assistant message.
        if snapshot:
            known, cache_only = self._covered_counts()
            for model, observations in known.items():
                if model is None:
                    continue
                for field, value in observations.items():
                    if field == "inputTokens" and field not in totals[model]:
                        value = max(value + cache_only[model],
                                    totals[model]["cacheReadTokens"] + totals[model]["cacheWriteTokens"])
                    totals[model].setdefault(field, value)
        # The snapshot and each subsequent call cover disjoint work. Where
        # one of them lacks native input, its cache counts still bound that
        # period's input. Leave native input absent if none ever measured it.
        cache_only_inputs = Counter({model: c["cacheReadTokens"] + c["cacheWriteTokens"]
                                     for model, c in totals.items() if "inputTokens" not in c})
        for receipt in self._receipts:
            if receipt.model and receipt.counts and (snapshot is None or not snapshot.covers(receipt)):
                totals.setdefault(receipt.model, Counter()).update(receipt.counts)
                if "inputTokens" not in receipt.counts:
                    cache_only_inputs[receipt.model] += receipt.counts["cacheReadTokens"] + receipt.counts["cacheWriteTokens"]
        for model, floor in cache_only_inputs.items():
            if "inputTokens" in totals[model]:
                totals[model]["inputTokens"] += floor
        return [SessionModelUsage(model, c.get("inputTokens"), c.get("outputTokens"),
                                  c.get("cacheReadTokens"), c.get("cacheWriteTokens"))
                for model, c in totals.items()]
