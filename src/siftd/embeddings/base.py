"""Embedding backend protocol, exception taxonomy, and deterministic resolution.

Resolution is config-driven and deterministic — no probe-in-order chain. ``embed.backend``
names exactly one backend; a *configuration* failure (unknown preset, unresolvable key
ref, a preset that needs a model with none set) is an error, never a silent fallthrough.
Semantic search is strictly opt-in via ``embed.backend`` (unset or ``"off"`` resolves to
``None``).
"""

from __future__ import annotations

import logging

from siftd.embeddings.contract import BackendSettings, read_backend_settings
from siftd.embeddings.contract import EmbeddingBackend as EmbeddingBackend
from siftd.embeddings.contract import EmbeddingConfigError as EmbeddingConfigError
from siftd.embeddings.contract import EmbeddingError as EmbeddingError
from siftd.embeddings.contract import EmbeddingTransientError as EmbeddingTransientError

# Process-level cache keyed on (settings, allow_download), cleared by
# invalidate_backend_cache() after a runtime failure.
_backend_cache: dict[tuple[BackendSettings, bool], EmbeddingBackend | None] = {}

_logger = logging.getLogger(__name__)


def resolve_backend(*, allow_download: bool = False) -> EmbeddingBackend | None:
    """Resolve the configured embedding backend, or None when none is active.

    None ⇒ ``embed.backend`` is unset (``""``) or ``"off"``.
    Raises EmbeddingConfigError when config is present but unusable.
    """
    settings = read_backend_settings()
    key = (settings, allow_download)
    if key in _backend_cache:
        return _backend_cache[key]
    backend = _resolve_uncached(settings, allow_download=allow_download)
    _backend_cache[key] = backend
    return backend


def _resolve_uncached(
    settings: BackendSettings, *, allow_download: bool = False
) -> EmbeddingBackend | None:
    name = settings.backend
    if name in ("", "off"):
        return None
    if name == "fastembed":
        try:
            from siftd.embeddings.fastembed_backend import _DEFAULT_MODEL, FastEmbedBackend
        except ImportError:
            raise EmbeddingConfigError(
                'embed.backend = "fastembed" but the [embed-local] extra is not installed; '
                "run `siftd install embed-local` or set embed.backend to a remote preset"
            ) from None
        try:
            return FastEmbedBackend(
                model=settings.model or _DEFAULT_MODEL,
                model_path=settings.model_path or None,
                allow_download=allow_download,
            )
        except ImportError:
            raise EmbeddingConfigError(
                'embed.backend = "fastembed" but the [embed-local] extra is not installed; '
                "run `siftd install embed-local` or set embed.backend to a remote preset"
            ) from None
    from siftd.embeddings.remote import build_remote_backend

    return build_remote_backend(settings)


def get_backend(verbose: bool = False, *, allow_download: bool = False) -> EmbeddingBackend:
    """Return the configured embedding backend, or raise if none can be constructed.

    Config-driven only (``resolve_backend`` over ``[embed]``). There is no per-call
    backend override — the backend is chosen by ``embed.backend`` and switching it is a
    config change (then ``siftd embed --rebuild``), never a flag on search or embed.
    """
    if allow_download:
        try:
            backend = resolve_backend(allow_download=True)
        except TypeError:
            backend = resolve_backend()
    else:
        backend = resolve_backend()
    if backend is None:
        from siftd.embeddings.availability import require_embeddings

        require_embeddings("Semantic search")  # status-aware message; raises
        raise EmbeddingConfigError("no embedding backend is configured")
    if verbose:
        _logger.info("Using embedding backend: %s (%s)", backend.name, backend.model)
    return backend


def invalidate_backend_cache() -> None:
    """Clear the resolved-backend cache so the next resolution rebuilds.

    Called after a cached backend fails at runtime (e.g. a long-lived process whose remote
    endpoint became unreachable).
    """
    _backend_cache.clear()
