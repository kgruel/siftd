"""Embedding preset reference data — loading, per-provider fields, validation."""

import pytest

from siftd.embeddings import presets


def test_shipped_presets_carry_expected_fields():
    loaded = presets.load_presets()
    voyage = loaded["voyage"]
    assert voyage.base_url == "https://api.voyageai.com/v1"
    assert voyage.default_model == "voyage-4-lite"
    assert voyage.default_dimensions == 1024
    assert voyage.intent_style == "param:input_type"
    assert voyage.max_batch == 128


def test_truncation_param_name_per_provider():
    loaded = presets.load_presets()
    # Voyage and Mistral spell the matryoshka-truncation field `output_dimension`.
    assert loaded["voyage"].dimensions_param == "output_dimension"
    assert loaded["mistral"].dimensions_param == "output_dimension"
    # Everyone else defaults to OpenAI's `dimensions`.
    assert loaded["openai"].dimensions_param == "dimensions"
    assert loaded["jina"].dimensions_param == "dimensions"
    assert loaded["ollama"].dimensions_param == "dimensions"


def test_ollama_and_custom_have_no_required_defaults():
    loaded = presets.load_presets()
    assert loaded["ollama"].default_model is None
    assert loaded["custom"].base_url == ""
    assert loaded["custom"].default_dimensions is None


def test_unknown_intent_style_rejected():
    bad = """
    [[preset]]
    name = "broken"
    base_url = "https://x/v1"
    intent_style = "magic"
    """
    with pytest.raises(ValueError, match="unknown intent_style 'magic'"):
        presets._parse_toml(bad)


def test_dimensions_param_defaults_when_omitted():
    row = """
    [[preset]]
    name = "plain"
    base_url = "https://x/v1"
    intent_style = "none"
    """
    parsed = presets._parse_toml(row)
    assert parsed["plain"].dimensions_param == "dimensions"


def test_strength_classification_and_hybrid_defaults():
    loaded = presets.load_presets()
    # strength = "did RRF clear the promote gates on this arm", not raw model quality:
    # voyage measured-pass; openai extrapolated voyage-class; gemini measured-FAIL (tool
    # gate) despite a composite win; local/self-hosted weak.
    assert loaded["voyage"].strength == "strong"
    assert loaded["openai"].strength == "strong"
    assert loaded["gemini"].strength == "weak"
    assert loaded["ollama"].strength == "weak"
    assert loaded["custom"].strength == "weak"


def test_strength_defaults_weak_when_omitted():
    parsed = presets._parse_toml(
        '[[preset]]\nname = "plain"\nbase_url = "https://x/v1"\nintent_style = "none"\n'
    )
    assert parsed["plain"].strength == "weak"


def test_requires_api_key_classification():
    loaded = presets.load_presets()
    for name in ("voyage", "openai", "gemini", "jina", "mistral"):
        assert loaded[name].requires_api_key is True
    for name in ("ollama", "custom"):
        assert loaded[name].requires_api_key is False


def test_requires_api_key_defaults_false_when_omitted():
    parsed = presets._parse_toml('[[preset]]\nname = "plain"\nbase_url = "https://x/v1"\nintent_style = "none"\n')
    assert parsed["plain"].requires_api_key is False



def test_unknown_strength_rejected():
    bad = '[[preset]]\nname = "b"\nbase_url = "https://x/v1"\nintent_style = "none"\nstrength = "mighty"\n'
    with pytest.raises(ValueError, match="unknown strength 'mighty'"):
        presets._parse_toml(bad)


def test_hybrid_defaults_for_backend():
    strong = presets.hybrid_defaults_for_backend("remote:voyage")
    # recall is global (NARROW_RECALL_DEFAULT), not per-strength: RRF never reads it,
    # and 40 is the measured optimum on every arm that runs narrow by default.
    assert (strong.strategy, strong.recall) == ("rrf", 40)
    # Local fastembed, gemini (failed the tool promote gate), and unknown/self-hosted
    # presets fall to the weak defaults.
    for name in ("fastembed", "remote:gemini", "remote:ollama", "remote:nonesuch", ""):
        weak = presets.hybrid_defaults_for_backend(name)
        assert (weak.strategy, weak.recall) == ("narrow", 40)


def test_load_presets_parses_the_shipped_file_once(monkeypatch):
    """One process resolves presets 2-3x per search; the parse is cached.

    Parsing is not the point - a search that resolves mode, dimension and
    provider should not read and TOML-parse the same package resource three
    times. Counted rather than timed: the count is the invariant, the parse cost
    is a timing.
    """
    calls = []
    real = presets._parse_toml
    presets._shipped_presets.cache_clear()
    monkeypatch.setattr(presets, "_parse_toml", lambda text: calls.append(1) or real(text))
    try:
        first = presets.load_presets()
        second = presets.load_presets()
        assert len(calls) == 1
        assert first == second
        first.clear()  # a caller mutating its copy must not poison the cache
        assert presets.load_presets(), "cached preset set was mutated through a returned dict"
    finally:
        presets._shipped_presets.cache_clear()
