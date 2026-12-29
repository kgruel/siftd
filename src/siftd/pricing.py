"""Pricing reference — the source of truth for model prices.

A price is reference data (a fact about ``(model, provider)``, identical on every
machine, sourced externally), not per-machine user data. The shipped reference
``siftd/data/pricing.toml`` is the canonical list; ``~/.config/siftd/pricing.toml``
overrides it per ``(model, provider)`` for corrections/additions without a code change.

The ``pricing`` SQLite table is a *projection* of ``load_pricing_reference()``,
UPSERT-applied on every DB open by ``storage.sqlite.ensure_pricing_table`` — so
correcting a value here (or in the override) fixes the table on the next open, and
nothing is ever frozen. See ``siftd/data/pricing.toml`` for the file format.

A price is filed per ``(model, provider)`` but read by the cost rule, not by this
module: a response gets the price filed for the provider that served it, else the
one filed for the model's maker (``models.creator``) — see
``storage.sql_helpers.price_provider_id_sql``.
"""

import importlib.resources
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from typing import NamedTuple

from siftd.paths import pricing_override_file

DEFAULT_CACHE_READ_MULTIPLIER = 0.1
DEFAULT_CACHE_CREATION_MULTIPLIER = 1.25


class PriceEntry(NamedTuple):
    """One model price, with provenance. Cache rates are optional overrides."""

    model: str  # canonical model name (matches models.name)
    provider: str
    input_per_mtok: float | None
    output_per_mtok: float | None
    cache_read_per_mtok: float | None
    cache_creation_per_mtok: float | None
    source: str | None
    as_of: str | None

    @property
    def is_complete(self) -> bool:
        """True iff both base rates exist (an incomplete row prices nothing)."""
        return self.input_per_mtok is not None and self.output_per_mtok is not None

    def effective_rates(self) -> tuple[float, float, float, float] | None:
        """Return ``(input, cache_read, cache_creation, output)`` $/Mtok, or None if incomplete."""
        if self.input_per_mtok is None or self.output_per_mtok is None:
            return None
        cache_read = (
            self.cache_read_per_mtok
            if self.cache_read_per_mtok is not None
            else self.input_per_mtok * DEFAULT_CACHE_READ_MULTIPLIER
        )
        cache_creation = (
            self.cache_creation_per_mtok
            if self.cache_creation_per_mtok is not None
            else self.input_per_mtok * DEFAULT_CACHE_CREATION_MULTIPLIER
        )
        return (self.input_per_mtok, cache_read, cache_creation, self.output_per_mtok)


@dataclass(frozen=True)
class CostBreakdown:
    """Four-component cache-aware USD cost breakdown (None cost = unpriced, never $0)."""

    total: float | None
    uncached_input: float | None = None
    cache_read: float | None = None
    cache_creation: float | None = None
    output: float | None = None
    cache_dividend: float | None = None


class PricingTable:
    """Indexed view of effective pricing rules: ``(model, serving) -> (model, creator) -> None``."""

    def __init__(self, entries: Iterable[PriceEntry]) -> None:
        self._by_key: dict[tuple[str, str], PriceEntry] = {}
        for entry in entries:
            self._by_key[(entry.model, entry.provider)] = entry

    def resolve(
        self,
        model: str | None,
        *,
        provider: str | None = None,
        harness_source: str | None = None,
        creator: str | None = None,
    ) -> PriceEntry | None:
        """Resolve the complete PriceEntry for a response, or None when unpriced.

        Exact precedence (matching ``siftd`` v0.17 ``price_provider_id_sql``):
        1. ``(model, serving_provider)`` where ``serving_provider = provider or harness_source``, if complete
        2. ``(model, creator)`` (maker list price), if complete
        3. ``None`` (unpriced — stays NULL, never $0)
        """
        if not model:
            return None
        serving = provider or harness_source
        if serving:
            direct = self._by_key.get((model, serving))
            if direct is not None and direct.is_complete:
                return direct
        if creator:
            maker = self._by_key.get((model, creator))
            if maker is not None and maker.is_complete:
                return maker
        return None


def uncached_input_tokens(
    input_tokens: int,
    cache_read_tokens: int,
    *,
    harness_source: str | None = None,
    harness_name: str | None = None,
    inclusive_input: bool = False,
    cache_creation_tokens: int = 0,
) -> int:
    """Normalize provider input-token conventions to uncached input tokens.

    Anthropic and OpenCode report ``input_tokens`` EXCLUSIVE of cache; OpenAI
    and default providers report ``input_tokens`` INCLUSIVE of ``cache_read``.
    When ``inclusive_input=True`` (whole-session model usage), both cache read
    and cache creation are stripped from ``input_tokens``.
    """
    it = max(0, input_tokens)
    cr = max(0, cache_read_tokens)
    cc = max(0, cache_creation_tokens)
    if inclusive_input:
        return max(0, it - cr - cc)
    if harness_source == "anthropic" or harness_name == "opencode":
        return it
    if it < cr:
        return it
    return it - cr


def compute_cost(
    price: PriceEntry | None,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
    harness_source: str | None = None,
    harness_name: str | None = None,
    inclusive_input: bool = False,
) -> CostBreakdown:
    """Compute cache-aware 4-component cost in USD (``None`` when unpriced)."""
    if price is None:
        return CostBreakdown(total=None)
    rates = price.effective_rates()
    if rates is None:
        return CostBreakdown(total=None)
    input_rate, cache_read_rate, cache_creation_rate, output_rate = rates
    uncached = uncached_input_tokens(
        input_tokens,
        cache_read_tokens,
        harness_source=harness_source,
        harness_name=harness_name,
        inclusive_input=inclusive_input,
        cache_creation_tokens=cache_creation_tokens,
    )
    cr = max(0, cache_read_tokens)
    cc = max(0, cache_creation_tokens)
    out = max(0, output_tokens)
    c_in = uncached * input_rate / 1_000_000.0
    c_cr = cr * cache_read_rate / 1_000_000.0
    c_cc = cc * cache_creation_rate / 1_000_000.0
    c_out = out * output_rate / 1_000_000.0
    # Cache dividend = net savings vs paying uncached input rate on all input tokens (total + dividend == full)
    dividend = (cr * (input_rate - cache_read_rate) - cc * (cache_creation_rate - input_rate)) / 1_000_000.0
    return CostBreakdown(
        total=c_in + c_cr + c_cc + c_out,
        uncached_input=c_in,
        cache_read=c_cr,
        cache_creation=c_cc,
        output=c_out,
        cache_dividend=dividend,
    )


def _entry_from_row(row: dict) -> PriceEntry:
    return PriceEntry(
        model=row["model"],
        provider=row["provider"],
        input_per_mtok=row.get("input_per_mtok"),
        output_per_mtok=row.get("output_per_mtok"),
        cache_read_per_mtok=row.get("cache_read_per_mtok"),
        cache_creation_per_mtok=row.get("cache_creation_per_mtok"),
        source=row.get("source"),
        as_of=row.get("as_of"),
    )


def _parse_toml(text: str) -> dict[tuple[str, str], PriceEntry]:
    """Parse pricing TOML into a {(model, provider): entry} map.

    Skips entries missing the ``model``/``provider`` key (keyed by both).
    """
    doc = tomllib.loads(text)
    out: dict[tuple[str, str], PriceEntry] = {}
    for row in doc.get("price", []):
        if "model" not in row or "provider" not in row:
            continue
        entry = _entry_from_row(row)
        out[(entry.model, entry.provider)] = entry
    return out


def _load_shipped() -> dict[tuple[str, str], PriceEntry]:
    ref = importlib.resources.files("siftd").joinpath("data/pricing.toml")
    return _parse_toml(ref.read_text(encoding="utf-8"))


def _load_override() -> dict[tuple[str, str], PriceEntry]:
    path = pricing_override_file()
    if not path.exists():
        return {}
    return _parse_toml(path.read_text(encoding="utf-8"))


def prices_as_of() -> str | None:
    """The newest day a price that comes with siftd was taken on: how old the shipped list is."""
    return max((entry.as_of for entry in _load_shipped().values() if entry.as_of), default=None)


def load_pricing_reference() -> list[PriceEntry]:
    """Return the effective price list: shipped reference, overridden per
    ``(model, provider)`` by the user file. The user override wins.
    """
    merged = _load_shipped()
    merged.update(_load_override())
    return list(merged.values())
