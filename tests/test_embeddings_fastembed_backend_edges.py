import sys
import types

import pytest

from siftd.embeddings.fastembed_backend import FastEmbedBackend


def test_constructor_importerror_message(monkeypatch):
    monkeypatch.delitem(sys.modules, "fastembed", raising=False)
    orig_import = __import__

    def fake_import(name, *a, **k):
        if name == "fastembed":
            raise ImportError("missing")
        return orig_import(name, *a, **k)

    monkeypatch.setattr("builtins.__import__", fake_import)
    with pytest.raises(ImportError, match="siftd install embed-local"):
        FastEmbedBackend()


def test_lazy_load_dimension_lookup_and_embed(monkeypatch):
    init_calls = []
    method_calls = []

    class _TextEmbedding:
        @staticmethod
        def get_embedding_size(model_name):
            if model_name == "unknown/model":
                raise ValueError("unknown")
            return 384

        def __init__(self, **kwargs):
            init_calls.append(kwargs)

        def passage_embed(self, texts):
            method_calls.append(("passage", list(texts)))
            return (types.SimpleNamespace(tolist=lambda t=t: [float(len(t)), 1.0]) for t in texts)

        def query_embed(self, query):
            method_calls.append(("query", query))
            return iter([types.SimpleNamespace(tolist=lambda: [float(len(query)), 2.0])])

    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=_TextEmbedding))

    b = FastEmbedBackend(model="demo/model")
    assert b.name == "fastembed"
    assert b.model == "demo/model"
    assert b.dimension == 384
    assert b._embedder is None
    assert init_calls == []

    assert b.embed_documents(["a", "abcd"]) == [[1.0, 1.0], [4.0, 1.0]]
    assert len(init_calls) == 1
    assert init_calls[0]["local_files_only"] is True

    assert b.embed_query("xyz") == [3.0, 2.0]
    assert len(init_calls) == 1  # reuses cached _embedder
    assert method_calls == [("passage", ["a", "abcd"]), ("query", "xyz")]


def test_unknown_model_learns_dimension_on_first_embed(monkeypatch):
    class _TextEmbedding:
        @staticmethod
        def get_embedding_size(model_name):
            raise ValueError("unknown")

        def __init__(self, **kwargs):
            pass

        def passage_embed(self, texts):
            return [types.SimpleNamespace(tolist=lambda: [1.0, 2.0])]

        def query_embed(self, query):
            return [types.SimpleNamespace(tolist=lambda: [3.0, 4.0, 5.0])]

    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=_TextEmbedding))
    b = FastEmbedBackend(model="unknown/model")
    assert b.dimension is None
    assert b._embedder is None
    assert b.embed_documents(["hi"]) == [[1.0, 2.0]]
    assert b.dimension == 2

    bq = FastEmbedBackend(model="unknown/model")
    assert bq.dimension is None
    assert bq.embed_query("hi") == [3.0, 4.0, 5.0]
    assert bq.dimension == 3


def test_cache_dir_model_path_and_allow_download(monkeypatch, tmp_path):
    init_calls = []

    class _TextEmbedding:
        @staticmethod
        def get_embedding_size(model_name):
            return 384

        def __init__(self, **kwargs):
            init_calls.append(kwargs)

        def passage_embed(self, texts):
            return [types.SimpleNamespace(tolist=lambda: [1.0])]

        def query_embed(self, query):
            return [types.SimpleNamespace(tolist=lambda: [1.0])]

    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=_TextEmbedding))
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path / "fe_cache"))

    b = FastEmbedBackend(model_path="/airgap/bge", allow_download=True)
    assert b._cache_dir == str(tmp_path / "fe_cache")
    assert b.embed_documents(["x"]) == [[1.0]]
    assert init_calls[0]["cache_dir"] == str(tmp_path / "fe_cache")
    assert init_calls[0]["local_files_only"] is False
    assert init_calls[0]["specific_model_path"] == "/airgap/bge"


def test_load_errors_wrapped_in_embedding_transient_error(monkeypatch):
    from siftd.embeddings.contract import EmbeddingTransientError

    class _TextEmbeddingMissing:
        @staticmethod
        def get_embedding_size(model_name):
            return 384

        def __init__(self, **kwargs):
            raise ValueError("missing")

    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=_TextEmbeddingMissing))

    b = FastEmbedBackend()
    with pytest.raises(EmbeddingTransientError, match="siftd embed"):
        b.embed_documents(["x"])

    class _TextEmbeddingOSError:
        @staticmethod
        def get_embedding_size(model_name):
            return 384

        def __init__(self, **kwargs):
            raise OSError("blocked")

    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=_TextEmbeddingOSError))

    b_dl = FastEmbedBackend(allow_download=True)
    with pytest.raises(EmbeddingTransientError, match="HF_ENDPOINT"):
        b_dl.embed_documents(["x"])
