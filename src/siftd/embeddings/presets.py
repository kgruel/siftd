"""Embedding provider presets — reference data for the remote backend.

A preset is reference data (a fact about a provider's OpenAI-compatible embeddings
endpoint, identical on every machine, sourced from provider docs), not per-machine user
data. The shipped ``siftd/data/embed_presets.toml`` is the canonical list; code dispatches
only on the ``intent_style`` enum, so adding a provider is a data edit — see that file for
the format. Mirrors ``siftd/pricing.py``'s shipped-reference loader.
"""

from __future__ import annotations

import functools
import importlib.resources
import tomllib
from typing import NamedTuple

# Query/document asymmetry handling. The RemoteBackend maps intent (document|query) to a
# provider-native mechanism based on this enum.
INTENT_STYLES = frozenset({"none", "param:input_type", "param:task", "prefix"})


class EmbedPreset(NamedTuple):
    """One provider preset: the defaults the remote client needs to reach it."""

    name: str
    base_url: str  # "" for `custom` — requires embed.base_url
    default_model: str | None  # None for ollama/custom — requires embed.model
    default_dimensions: int | None  # None ⇒ learn from first response
    intent_style: str
    max_batch: int
    dimensions_param: str  # wire field for truncation (OpenAI `dimensions`, Voyage/Mistral `output_dimension`)
    strength: str  # "strong" | "weak" — selects the shipped hybrid default (see hybrid_defaults_for_backend)
    requires_api_key: bool = False


# Hybrid-search defaults selected by an embedder's `strength`. Data-derived from the
# 0.11.0 bench (docs/dev/bench-stage2-chunking-design-2026-07-06.md): strong = RRF
# cleared every no-worse promote gate on that arm (voyage validated, +0.0129 composite)
# → dedup-on-RRF; weak = it didn't (bge: narrow beat every RRF config; gemini: won
# composite but FAILED the tool no-worse gate) → narrow-then-rank. Picking a provider
# picks the behavior — no user knob.
STRENGTHS = frozenset({"strong", "weak"})

# Narrow-path FTS candidate width (unused under rrf). Global, not per-strength: 40 is
# the measured optimum on every arm that runs narrow by default (gemini + local are
# monotone 40 > 80 > 160 > 320 — weaker embedders want less FTS dilution before the
# rerank). The one measured 80-preference is voyage (+0.010 at 80), which ships on RRF
# and only hits this value under an explicit narrow override; power users can widen via
# the per-call `recall` parameter (wider = more semantic reach for a strong embedder,
# more dilution for a weak one).
NARROW_RECALL_DEFAULT = 40


class HybridDefaults(NamedTuple):
    strategy: str  # "rrf" | "narrow"
    recall: int  # narrow-path FTS candidate width (unused under rrf)


_STRONG_DEFAULTS = HybridDefaults(strategy="rrf", recall=NARROW_RECALL_DEFAULT)
_WEAK_DEFAULTS = HybridDefaults(strategy="narrow", recall=NARROW_RECALL_DEFAULT)


def hybrid_defaults_for_backend(backend_name: str) -> HybridDefaults:
    """Map a resolved backend to its shipped hybrid defaults (strategy + narrow recall).

    ``backend_name`` is the :class:`~siftd.embeddings.contract.EmbeddingBackend` ``name``:
    ``"fastembed"`` (the local model — always weak) or ``"remote:<preset>"``. A remote
    preset's ``strength`` field selects the strategy; anything unknown or local falls to
    the weak defaults (narrow-then-rank), the conservative incumbent."""
    if backend_name and backend_name.startswith("remote:"):
        preset = get_preset(backend_name.split(":", 1)[1])
        if preset is not None and preset.strength == "strong":
            return _STRONG_DEFAULTS
    return _WEAK_DEFAULTS


def _preset_from_row(row: dict) -> EmbedPreset:
    intent_style = str(row.get("intent_style") or "none")
    if intent_style not in INTENT_STYLES:
        raise ValueError(
            f"embed preset {row.get('name')!r}: unknown intent_style {intent_style!r} "
            f"(valid: {', '.join(sorted(INTENT_STYLES))})"
        )
    return EmbedPreset(
        name=str(row["name"]),
        base_url=str(row.get("base_url") or ""),
        default_model=(str(row["default_model"]) if row.get("default_model") else None),
        default_dimensions=(
            int(row["default_dimensions"]) if row.get("default_dimensions") is not None else None
        ),
        intent_style=intent_style,
        max_batch=int(row.get("max_batch") or 64),
        dimensions_param=str(row.get("dimensions_param") or "dimensions"),
        strength=_strength(row),
        requires_api_key=bool(row.get("requires_api_key", False)),
    )


def _strength(row: dict) -> str:
    value = str(row.get("strength") or "weak")
    if value not in STRENGTHS:
        raise ValueError(
            f"embed preset {row.get('name')!r}: unknown strength {value!r} "
            f"(valid: {', '.join(sorted(STRENGTHS))})"
        )
    return value


def _parse_toml(text: str) -> dict[str, EmbedPreset]:
    """Parse presets TOML into a {name: preset} map. Skips entries missing ``name``."""
    doc = tomllib.loads(text)
    out: dict[str, EmbedPreset] = {}
    for row in doc.get("preset", []):
        if "name" not in row:
            continue
        preset = _preset_from_row(row)
        out[preset.name] = preset
    return out


@functools.cache
def _shipped_presets() -> dict[str, EmbedPreset]:
    ref = importlib.resources.files("siftd").joinpath("data/embed_presets.toml")
    return _parse_toml(ref.read_text(encoding="utf-8"))


def load_presets() -> dict[str, EmbedPreset]:
    """Return the shipped preset map, keyed by preset name.

    Cached, because a single search resolves the same file two or three times
    (mode selection, dimension check, provider client) and each resolution was a
    resource lookup plus a TOML parse. The cache is private: callers get a copy,
    so a mutation cannot silently become the process-wide shipped preset set.
    """
    return dict(_shipped_presets())


def get_preset(name: str) -> EmbedPreset | None:
    """Return the preset named ``name``, or None if it is not a known preset."""
    return load_presets().get(name)


def preset_names() -> list[str]:
    """Return the sorted list of known preset names (for error messages/validation)."""
    return sorted(load_presets())
