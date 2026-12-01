"""Per-turn instruments for a conversation: time, tokens, context, cost and tool calls of every turn.

The conversation detail's ``?visible=metrics`` (the Reader's X-Ray reads it).
Each row is one turn of the fold (:mod:`siftd.storage.turns`), ordinal for
ordinal, whatever window of the transcript the caller asked for.

What each number is, and what it is not:

- ``context_tokens`` is the true input (uncached + cache read + cache write) of
  the turn's last response that recorded any input: the size of what the model
  was sent at that point. It is never a hand sum of the turn's inputs.
- ``cost`` is the sum of the turn's response costs, priced by the rollup's one
  rule, and null when any response of the turn is unpriced (never 0).
  ``cumulative_cost`` runs over every priced response so far, so the last row's
  equals the conversation's cost; it is null until something was priced.
- A conversation whose harness reports its usage for the whole session
  (``conversation_model_usage``) is billed by session: the rollup's cost is not
  a sum of its responses, so ``cost_basis`` is ``"session"`` and every cost is null.
- ``started_at`` is the turn's earliest recorded time (its prompt), ``ended_at``
  its latest (a response, a call, or a call's result), compared as instants, not
  strings, and sent UTC with ``Z`` whatever form the log stored them in. A turn
  that recorded nothing after its prompt (a prompt with no response) has no end
  and no duration, no tokens, models, context or cost, and carries the running
  cost; its prompt may be stamped after the next turn's (recorded order is the
  order).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from siftd.dateparse import to_utc
from siftd.storage.turn_metrics import fetch_response_ledger, fetch_tool_call_times
from siftd.storage.turns import TurnSpan


@dataclass
class TurnMetricsRow:
    """One turn's measured facts (see the module docstring for each)."""

    turn: int
    started_at: str | None
    ended_at: str | None
    duration_ms: int | None
    responses: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_creation_tokens: int
    context_tokens: int | None
    cost: float | None
    cumulative_cost: float | None
    cumulative_tokens: int
    models: list[str] = field(default_factory=list)
    tool_calls: int = 0
    tool_errors: int = 0
    tool_tags: dict[str, int] = field(default_factory=dict)


@dataclass
class TurnMetrics:
    """Every turn's row, and what the costs are a sum of (``responses`` or ``session``)."""

    cost_basis: str
    rows: list[TurnMetricsRow] = field(default_factory=list)


def _instant(stamp: str | None) -> datetime | None:
    """A stored timestamp as an aware instant (naive ones are UTC), None if unreadable."""
    if not stamp:
        return None
    try:
        return to_utc(stamp)
    except ValueError:
        return None


def _wire(instant: datetime, stamp: str) -> str:
    """``stamp`` in the wire's form, UTC with ``Z``: a call's ``completed_at`` may be stored as ``…638000+00:00``."""
    if stamp.endswith("Z"):
        return stamp
    utc = instant.astimezone(UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%S") + (f".{utc.microsecond // 1000:03d}" if utc.microsecond else "") + "Z"


def _span(start: str | None, later: Iterable[str | None]) -> tuple[str | None, str | None, int | None]:
    """``(started_at, ended_at, duration_ms)`` from the prompt's stamp and every later one."""
    stamps = [(m, s) for s in later if (m := _instant(s)) is not None]
    first = _instant(start)
    if first is None and stamps:
        first, start = min(stamps)
    if first is None or start is None:
        return None, None, None
    if not stamps:
        return _wire(first, start), None, None
    last, end = max(stamps)
    return _wire(first, start), _wire(last, end), max(0, round((last - first).total_seconds() * 1000))


def build_turn_metrics(
    conn: sqlite3.Connection,
    conversation_id: str,
    spans: Sequence[TurnSpan],
    *,
    prompt_stamps: Mapping[str, str | None],
    call_status: Mapping[str, str | None],
    event_tags: Mapping[str, list[tuple[str, str]]],
    session_billed: bool,
) -> TurnMetrics:
    """One row per span of ``spans`` (the whole fold, in ordinal order).

    The caller already holds the fold, the prompts' stamps, each call's status
    and the element tags; this reads the per-response ledger and the calls'
    times, one query each.
    """
    ledger = {row["id"]: row for row in fetch_response_ledger(conn, conversation_id)}
    call_times = fetch_tool_call_times(conn, conversation_id)
    priced_so_far: float | None = None
    tokens_so_far = 0
    rows: list[TurnMetricsRow] = []
    for ordinal, span in enumerate(spans):
        responses = [ledger[rid] for rid in span.response_ids if rid in ledger]
        later = [r["timestamp"] for r in responses]
        for cid in span.tool_call_ids:
            later.extend(call_times.get(cid, (None, None)))
        first = prompt_stamps.get(span.prompt_id) if span.prompt_id else None
        started, ended, duration = _span(first, later)

        input_tokens = sum(r["input_tokens"] or 0 for r in responses)
        output_tokens = sum(r["output_tokens"] or 0 for r in responses)
        tokens_so_far += input_tokens + output_tokens
        measured = [r for r in responses if r["has_input"]]
        context = measured[-1]["input_tokens"] if measured else None

        cost: float | None = None
        if not session_billed:
            costs = [r["cost"] for r in responses]
            if costs and all(c is not None for c in costs):
                cost = round(sum(costs), 6)
            for c in costs:
                if c is not None:
                    priced_so_far = (priced_so_far or 0.0) + c

        models: list[str] = []
        for r in responses:
            if r["model"] and r["model"] not in models:
                models.append(r["model"])
        tags: dict[str, int] = {}
        for cid in span.tool_call_ids:
            for name, kind in event_tags.get(cid, ()):
                if kind == "tool_call":
                    tags[name] = tags.get(name, 0) + 1

        rows.append(TurnMetricsRow(
            turn=ordinal,
            started_at=started,
            ended_at=ended,
            duration_ms=duration,
            responses=len(responses),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=sum(r["cache_read"] or 0 for r in responses),
            cache_creation_tokens=sum(r["cache_creation"] or 0 for r in responses),
            context_tokens=context,
            cost=cost,
            cumulative_cost=None if priced_so_far is None else round(priced_so_far, 6),
            cumulative_tokens=tokens_so_far,
            models=models,
            tool_calls=len(span.tool_call_ids),
            tool_errors=sum(1 for cid in span.tool_call_ids if call_status.get(cid) == "error"),
            tool_tags=dict(sorted(tags.items(), key=lambda kv: (-kv[1], kv[0]))),
        ))
    return TurnMetrics(cost_basis="session" if session_billed else "responses", rows=rows)
