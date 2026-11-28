"""Public JSON encoder for database statistics."""

from __future__ import annotations

import dataclasses
from typing import Any

from siftd.domain.stats import serialize_stats as serialize_stats

# Dollars on the wire are carried to a millionth (the per-conversation economy
# fields use the same precision, so their sums meet these totals).
_DOLLAR_PLACES = 6


def _dollars(value: float | None) -> float | None:
    return None if value is None else round(value, _DOLLAR_PLACES)


def _pct(part: float, whole: float) -> float:
    return round(part / whole * 100, 2) if whole else 0.0


def _priced_usage(p: Any) -> dict[str, Any]:
    return {
        "conversations": p.conversations,
        "input_tokens": p.input_tokens,
        "uncached_input_tokens": p.uncached_input_tokens,
        "cache_read_tokens": p.cache_read_tokens,
        "cache_creation_tokens": p.cache_creation_tokens,
        "output_tokens": p.output_tokens,
        "cost": _dollars(p.cost),
        "cost_uncached_input": _dollars(p.cost_uncached_input),
        "cost_cache_read": _dollars(p.cost_cache_read),
        "cost_cache_write": _dollars(p.cost_cache_write),
        "cost_output": _dollars(p.cost_output),
        "cache_dividend": _dollars(p.cache_dividend),
        "priced_input_tokens": p.priced_input_tokens,
        "priced_output_tokens": p.priced_output_tokens,
        "priced_token_pct": round(p.priced_token_pct, 2),
    }


def serialize_economy_report(report: Any) -> dict[str, Any]:
    """Serialize an ``EconomyReport`` (``siftd.api.stats.get_economy``) to the wire shape.

    Dollars are null when nothing in their scope was priced, never 0. Detail
    token counts (reasoning, the cache-write tiers) are null when nothing in
    scope records them.
    """
    usage = report.usage
    economy = report.input_economy
    priced = report.priced
    details = report.detail_tokens

    def detail(name: str) -> dict[str, int] | None:
        d = details.get(name)
        return None if d is None else {"tokens": d.tokens, "conversations": d.conversations}

    calls = sum(t.calls for t in report.tool_calls)
    errors = sum(t.errors for t in report.tool_calls)
    coverage = report.cost_coverage
    return {
        "scope": {"model": report.model_name, "workspace_id": report.workspace_id},
        "conversations": usage.total_conversations,
        "tokens": {
            "input": economy.input_tokens,
            "uncached_input": economy.uncached_tokens,
            "cache_read": economy.cache_read_tokens,
            "cache_creation": economy.cache_creation_tokens,
            "output": usage.total_output_tokens,
        },
        "cache": {
            "hit_pct": round(economy.cache_hit_pct, 2),
            "has_cache": economy.has_cache,
        },
        "detail_tokens": {
            "reasoning": detail("reasoning"),
            "cache_creation_5m": detail("cache_creation_5m"),
            "cache_creation_1h": detail("cache_creation_1h"),
        },
        "cost": {
            "total": _dollars(report.cost),
            "uncached_input": _dollars(priced.cost_uncached_input),
            "cache_read": _dollars(priced.cost_cache_read),
            "cache_write": _dollars(priced.cost_cache_write),
            "output": _dollars(priced.cost_output),
            "cache_dividend": _dollars(priced.cache_dividend),
            "priced_input_tokens": priced.priced_input_tokens,
            "priced_output_tokens": priced.priced_output_tokens,
            "priced_token_pct": round(priced.priced_token_pct, 2),
        },
        "cost_coverage": dataclasses.asdict(coverage) if coverage is not None else None,
        "by_model": [{"model": p.model, **_priced_usage(p)} for p in report.by_model],
        "tool_calls": {
            "calls": calls,
            "errors": errors,
            "error_pct": _pct(errors, calls),
            "by_tool": [
                {"tool": t.tool, "calls": t.calls, "errors": t.errors, "error_pct": _pct(t.errors, t.calls)}
                for t in report.tool_calls
            ],
        },
        "tool_tags": [{"tag": tag, "calls": n} for tag, n in report.tool_tags],
        "distributions": {
            "by_day": [dataclasses.asdict(b) for b in report.distributions.by_day],
            "by_hour": [dataclasses.asdict(b) for b in report.distributions.by_hour],
            "by_dow": [dataclasses.asdict(b) for b in report.distributions.by_dow],
        },
    }
