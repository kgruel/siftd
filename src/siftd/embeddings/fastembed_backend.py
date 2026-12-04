"""FastEmbed backend — local ONNX embeddings, no network required at query time.

Requires the [embed-local] extra: ``siftd install embed-local``. Defaults to
``BAAI/bge-small-en-v1.5``, while dispatching document and query calls through
``passage_embed()`` and ``query_embed()`` so asymmetric models (e.g. Jina v3,
E5, Nomic) select their retrieval tasks automatically.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from siftd.embeddings.contract import EmbeddingTransientError
from siftd.paths import fastembed_cache_dir

_DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"


def _silence_fastembed_logs() -> None:
    try:
        from loguru import logger as _loguru_logger

        _loguru_logger.disable("fastembed")
    except ImportError:
        pass


def _import_text_embedding():
    _silence_fastembed_logs()
    try:
        from fastembed import TextEmbedding
    except ImportError:
        raise ImportError(
            "fastembed not installed. Install with: siftd install embed-local"
        ) from None
    _silence_fastembed_logs()
    return TextEmbedding


def _onnxruntime_errors() -> tuple[type[BaseException], ...]:
    try:
        from onnxruntime.capi import onnxruntime_pybind11_state as ort_state
    except ImportError:
        return ()
    return tuple(
        v
        for v in vars(ort_state).values()
        if isinstance(v, type) and issubclass(v, Exception)
    )


class FastEmbedBackend:
    """Embedding backend using fastembed (local ONNX inference)."""

    name = "fastembed"

    def __init__(
        self,
        model: str = _DEFAULT_MODEL,
        *,
        cache_dir: str | Path | None = None,
        model_path: str | None = None,
        allow_download: bool = False,
    ) -> None:
        TextEmbedding = _import_text_embedding()

        self.model = model
        self._cache_dir = str(cache_dir or fastembed_cache_dir())
        self._model_path = model_path or None
        self._allow_download = allow_download
        self._embedder: Any = None
        self.dimension: int = self._lookup_dimension(TextEmbedding, model)

    @staticmethod
    def _lookup_dimension(text_embedding_cls: Any, model: str) -> int | None:
        try:
            return int(text_embedding_cls.get_embedding_size(model))
        except (ValueError, AttributeError, TypeError):
            return 384 if model == _DEFAULT_MODEL else None

    def _ensure_embedder(self) -> Any:
        if self._embedder is not None:
            return self._embedder

        TextEmbedding = _import_text_embedding()
        kwargs: dict[str, Any] = {
            "model_name": self.model,
            "cache_dir": self._cache_dir,
            "local_files_only": not self._allow_download,
        }
        if self._model_path:
            kwargs["specific_model_path"] = self._model_path

        try:
            self._embedder = TextEmbedding(**kwargs)
        except (ValueError, OSError, RuntimeError, *_onnxruntime_errors()) as exc:
            if not self._allow_download:
                raise EmbeddingTransientError(
                    f"local model weights for {self.model!r} are not cached in "
                    f"{self._cache_dir}; run 'siftd embed' or 'siftd install embed-local' "
                    "to download, set embed.model_path / HF_ENDPOINT, or set "
                    "embed.backend = 'off'"
                ) from exc
            raise EmbeddingTransientError(
                f"downloading/loading {self.model!r} failed ({exc}); if HuggingFace is "
                "blocked, set HF_ENDPOINT, embed.model_path, use an API/Ollama backend, "
                "or set embed.backend = 'off'"
            ) from exc
        return self._embedder

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed a batch of documents via fastembed's ``passage_embed``."""
        if not texts:
            return []
        embedder = self._ensure_embedder()
        try:
            out = [e.tolist() for e in embedder.passage_embed(texts)]
        except (ValueError, OSError, RuntimeError, *_onnxruntime_errors()) as exc:
            raise EmbeddingTransientError(
                f"fastembed inference failed for {self.model!r}: {exc}"
            ) from exc
        if self.dimension is None and out:
            self.dimension = len(out[0])
        return out

    def embed_query(self, text: str) -> list[float]:
        """Embed a single query via fastembed's ``query_embed``."""
        embedder = self._ensure_embedder()
        try:
            out = [e.tolist() for e in embedder.query_embed(text)]
        except (ValueError, OSError, RuntimeError, *_onnxruntime_errors()) as exc:
            raise EmbeddingTransientError(
                f"fastembed inference failed for {self.model!r}: {exc}"
            ) from exc
        if self.dimension is None and out:
            self.dimension = len(out[0])
        return out[0]


def warm_fastembed_model(
    model: str = _DEFAULT_MODEL,
    cache_dir: Path | None = None,
) -> Path:
    """Download/warm ``model`` into ``cache_dir`` (default :func:`fastembed_cache_dir`)."""
    target = Path(cache_dir) if cache_dir is not None else fastembed_cache_dir()
    target.mkdir(parents=True, exist_ok=True)
    backend = FastEmbedBackend(model=model, cache_dir=target, allow_download=True)
    backend._ensure_embedder()
    return target
