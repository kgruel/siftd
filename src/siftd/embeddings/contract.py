"""Backend protocol, validated selection settings and shared embedding failures."""

from __future__ import annotations

from typing import NamedTuple, Protocol

from siftd.errors import DriftError


class EmbeddingBackend(Protocol):
    """Protocol for embedding backends. Intent is chosen at the call site (indexer →
    documents, search → query); the backend maps it to the provider-native mechanism."""

    name: str  # "remote:voyage", "remote:ollama", "fastembed"
    model: str
    dimension: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


class EmbeddingError(Exception):
    """Domain grouping base for embedding backend failures — deliberately plain
    (not a taxonomy member). ``EmbeddingTransientError`` subclasses it and must
    stay outside ``SiftdError`` (degrade-to-fts control flow); if this class
    joined ``DriftError`` directly, the transient subclass would inherit that
    membership transitively. ``EmbeddingConfigError`` carries both bases
    instead, so existing ``except EmbeddingError`` catches keep working."""


class EmbeddingConfigError(DriftError, EmbeddingError):
    """[embed] config is present but unusable — bad backend name, unresolvable key ref,
    or a preset missing a required model/base_url. Never retried, never degraded."""


class EmbeddingTransientError(RuntimeError, EmbeddingError):
    """A temporary backend failure that permits search to fall back to full text.

    RuntimeError keeps the exception compatible with the search retry handlers
    and CLI error boundary. Configuration errors bypass those retry handlers.
    """


# The [embed] keys that determine which backend gets built. Used both to resolve and as
# the process cache key, so a config change in a long-lived process rebuilds naturally.
class BackendSettings(NamedTuple):
    backend: str  # normalized; "" when unset
    api_key: str
    model: str
    dimensions: int | None
    base_url: str
    query_prefix: str
    document_prefix: str


def read_backend_settings() -> BackendSettings:
    """Read and normalize the settings that determine a backend cache entry."""
    from siftd.config import get_config

    def s(key: str) -> str:
        return (get_config(f"embed.{key}") or "").strip()

    dims_raw = get_config("embed.dimensions")
    dimensions: int | None = None
    if dims_raw is not None and str(dims_raw).strip():
        # A malformed dimensions value is a config failure, raised like its siblings —
        # never silently coerced to the preset default (that would hide the mistake).
        try:
            dimensions = int(dims_raw)
        except ValueError:
            raise EmbeddingConfigError(
                f"embed.dimensions must be a positive integer, got {dims_raw!r}"
            ) from None
        if dimensions <= 0:
            raise EmbeddingConfigError(
                f"embed.dimensions must be a positive integer, got {dims_raw!r}"
            )
    return BackendSettings(
        backend=s("backend").lower(),
        api_key=get_config("embed.api_key") or "",
        model=s("model"),
        dimensions=dimensions,
        base_url=s("base_url"),
        query_prefix=get_config("embed.query_prefix") or "",
        document_prefix=get_config("embed.document_prefix") or "",
    )
