"""Deterministic, config-driven backend resolution (base lane — no fastembed).

Resolution reads [embed] config: an explicit backend is constructed exactly (config errors
raise, never fall through); unset falls back to fastembed-if-installed-else-none.
"""

import sys
import types

import pytest

from siftd.embeddings import base
from siftd.embeddings.fastembed_backend import FastEmbedBackend
from siftd.embeddings.remote import RemoteBackend


def _cfg(monkeypatch, **values):
    """Point base's config reads at an in-memory dict and clear the resolver cache."""
    import siftd.config as config

    embed_table = {k.removeprefix("embed."): v for k, v in values.items() if k.startswith("embed.")}
    monkeypatch.setattr(config, "get_config_table", lambda prefix: dict(embed_table) if prefix == "embed" else None)
    base.invalidate_backend_cache()


def test_unset_resolves_to_none_even_when_fastembed_present(monkeypatch):
    _cfg(monkeypatch)
    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=object))
    assert base.resolve_backend() is None


def test_unset_is_none_without_fastembed(monkeypatch):
    _cfg(monkeypatch)
    assert base.resolve_backend() is None


def test_explicit_fastembed_missing_raises(monkeypatch):
    _cfg(monkeypatch, **{"embed.backend": "fastembed"})
    monkeypatch.delitem(sys.modules, "fastembed", raising=False)
    orig_import = __import__
    def fake_import(name, *a, **k):
        if name == "fastembed":
            raise ImportError("missing")
        return orig_import(name, *a, **k)
    monkeypatch.setattr("builtins.__import__", fake_import)
    with pytest.raises(base.EmbeddingConfigError, match="embed-local"):
        base.resolve_backend()


def test_explicit_fastembed_passes_model_model_path_and_allow_download(monkeypatch):
    class FakeTE:
        @staticmethod
        def get_embedding_size(m):
            return 384
        def __init__(self, **kw):
            self.kw = kw

    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=FakeTE))
    _cfg(monkeypatch, **{
        "embed.backend": "fastembed",
        "embed.model": "custom/m",
        "embed.model_path": "/opt/models/bge",
    })
    b = base.resolve_backend()
    assert isinstance(b, FastEmbedBackend)
    assert b.name == "fastembed"
    assert b.model == "custom/m"
    assert b._model_path == "/opt/models/bge"
    assert b._allow_download is False

    b_dl = base.resolve_backend(allow_download=True)
    assert isinstance(b_dl, FastEmbedBackend)
    assert b_dl is not b
    assert b_dl._allow_download is True


def test_cloud_preset_missing_api_key_raises(monkeypatch):
    _cfg(monkeypatch, **{"embed.backend": "voyage"})
    with pytest.raises(base.EmbeddingConfigError, match=r"requires embed\.api_key"):
        base.resolve_backend()


def test_remote_preset_builds_from_defaults(monkeypatch):
    _cfg(monkeypatch, **{"embed.backend": "voyage", "embed.api_key": "sk-literal"})
    b = base.resolve_backend()
    assert b is not None
    assert b.name == "remote:voyage"
    assert b.model == "voyage-4-lite"
    assert b.dimension == 1024


def test_config_dimensions_override_preset(monkeypatch):
    _cfg(monkeypatch, **{"embed.backend": "voyage", "embed.api_key": "k", "embed.dimensions": "512"})
    b = base.resolve_backend()
    assert isinstance(b, RemoteBackend)
    assert b.dimension == 512
    assert b._dimensions_param == 512


def test_overridden_model_no_dimensions_learns_from_response(monkeypatch):
    # openai's default model is text-embedding-3-small (1536 dims). Overriding the model
    # without embed.dimensions must NOT inherit the preset default (the returned width may
    # differ, e.g. text-embedding-3-large's 3072) — learn it from the first response (F4).
    _cfg(monkeypatch, **{
        "embed.backend": "openai",
        "embed.api_key": "k",
        "embed.model": "text-embedding-3-large",
    })
    b = base.resolve_backend()
    assert b is not None
    assert b.model == "text-embedding-3-large"
    assert b.dimension is None


def test_default_model_no_dimensions_uses_preset_default(monkeypatch):
    # The default model keeps the preset's default dimension.
    _cfg(monkeypatch, **{"embed.backend": "openai", "embed.api_key": "k"})
    b = base.resolve_backend()
    assert b is not None
    assert b.model == "text-embedding-3-small"
    assert b.dimension == 1536


def test_overridden_model_explicit_dimensions_wins(monkeypatch):
    # An explicit embed.dimensions always wins, even for an overridden model.
    _cfg(monkeypatch, **{
        "embed.backend": "openai",
        "embed.api_key": "k",
        "embed.model": "text-embedding-3-large",
        "embed.dimensions": "256",
    })
    b = base.resolve_backend()
    assert b is not None
    assert b.dimension == 256


def test_preset_dimensions_param_name_resolved(monkeypatch):
    _cfg(monkeypatch, **{"embed.backend": "voyage", "embed.api_key": "k"})
    b_voyage = base.resolve_backend()
    assert isinstance(b_voyage, RemoteBackend)
    assert b_voyage._dimensions_param_name == "output_dimension"
    _cfg(monkeypatch, **{"embed.backend": "openai", "embed.api_key": "k"})
    b_openai = base.resolve_backend()
    assert isinstance(b_openai, RemoteBackend)
    assert b_openai._dimensions_param_name == "dimensions"


def test_malformed_dimensions_raises(monkeypatch):
    _cfg(monkeypatch, **{"embed.backend": "voyage", "embed.api_key": "k", "embed.dimensions": "abc"})
    with pytest.raises(base.EmbeddingConfigError, match="positive integer"):
        base.resolve_backend()


def test_nonpositive_dimensions_raises(monkeypatch):
    _cfg(monkeypatch, **{"embed.backend": "voyage", "embed.api_key": "k", "embed.dimensions": "0"})
    with pytest.raises(base.EmbeddingConfigError, match="positive integer"):
        base.resolve_backend()


def test_unknown_backend_raises_config_error(monkeypatch):
    _cfg(monkeypatch, **{"embed.backend": "nope"})
    with pytest.raises(base.EmbeddingConfigError, match="not a known backend"):
        base.resolve_backend()


def test_ollama_requires_model(monkeypatch):
    _cfg(monkeypatch, **{"embed.backend": "ollama"})
    with pytest.raises(base.EmbeddingConfigError, match=r"requires embed\.model"):
        base.resolve_backend()


def test_custom_requires_base_url(monkeypatch):
    _cfg(monkeypatch, **{"embed.backend": "custom", "embed.model": "m"})
    with pytest.raises(base.EmbeddingConfigError, match=r"requires embed\.base_url"):
        base.resolve_backend()


def test_unresolvable_key_ref_raises(monkeypatch):
    monkeypatch.delenv("SIFTD_NOPE_KEY", raising=False)
    _cfg(monkeypatch, **{"embed.backend": "openai", "embed.api_key": "env:SIFTD_NOPE_KEY"})
    with pytest.raises(base.EmbeddingConfigError, match="unresolvable"):
        base.resolve_backend()


def test_resolution_is_cached_until_invalidated(monkeypatch):
    _cfg(monkeypatch, **{"embed.backend": "voyage", "embed.api_key": "k"})
    b1 = base.resolve_backend()
    b2 = base.resolve_backend()
    assert b1 is b2
    base.invalidate_backend_cache()
    assert base.resolve_backend() is not b1


def test_cache_keys_on_config(monkeypatch):
    """A config change resolves a different backend without an explicit invalidate."""
    import siftd.config as config

    table = {"backend": "voyage", "api_key": "k"}
    monkeypatch.setattr(config, "get_config_table", lambda prefix: dict(table) if prefix == "embed" else None)
    base.invalidate_backend_cache()
    voyage = base.resolve_backend()
    table["backend"] = "openai"
    openai = base.resolve_backend()
    assert voyage is not None and openai is not None
    assert voyage.name == "remote:voyage" and openai.name == "remote:openai"


def test_get_backend_is_config_driven(monkeypatch):
    _cfg(monkeypatch, **{"embed.backend": "openai", "embed.api_key": "k"})
    # Resolution reads config exactly — there is no override argument.
    b = base.get_backend()
    assert b.name == "remote:openai"


def test_get_backend_unknown_config_raises(monkeypatch):
    _cfg(monkeypatch, **{"embed.backend": "nonexistent_backend"})
    with pytest.raises(base.EmbeddingConfigError, match="not a known backend"):
        base.get_backend()


def test_get_backend_none_raises_not_available(monkeypatch):
    from siftd.embeddings.availability import EmbeddingsNotAvailable

    _cfg(monkeypatch, **{"embed.backend": "off"})
    with pytest.raises(EmbeddingsNotAvailable):
        base.get_backend()
