"""Embedding backend protocol, exception taxonomy, and deterministic resolution.

Resolution is config-driven and deterministic — no probe-in-order chain. ``embed.backend``
names exactly one backend; a *configuration* failure (unknown preset, unresolvable key
ref, a preset that needs a model with none set) is an error, never a silent fallthrough.
Remote backends are only ever active by explicit config — configuring one is the
data-egress opt-in. Unset ⇒ the local ``fastembed`` backend if the [embed] extra is
installed, else no backend.
"""

from __future__ import annotations

import logging

from siftd.embeddings.contract import BackendSettings, read_backend_settings
from siftd.embeddings.contract import EmbeddingBackend as EmbeddingBackend
from siftd.embeddings.contract import EmbeddingConfigError as EmbeddingConfigError
from siftd.embeddings.contract import EmbeddingError as EmbeddingError
from siftd.embeddings.contract import EmbeddingTransientError as EmbeddingTransientError

# Process-level cache keyed on the resolved config, cleared by invalidate_backend_cache()
# after a runtime failure. A bare fastembed model load is expensive; remote construction
# is cheap but harmless to cache.
_backend_cache: dict[BackendSettings, EmbeddingBackend | None] = {}

_logger = logging.getLogger(__name__)


def resolve_backend() -> EmbeddingBackend | None:
    """Resolve the configured embedding backend, or None when none is active.

    None ⇒ ``embed.backend = "off"``, or unset with the [embed] extra not installed.
    Raises EmbeddingConfigError when config is present but unusable.
    """
    settings = read_backend_settings()
    if settings in _backend_cache:
        return _backend_cache[settings]
    backend = _resolve_uncached(settings)
    _backend_cache[settings] = backend
    return backend


def _resolve_uncached(settings: BackendSettings) -> EmbeddingBackend | None:
    name = settings.backend
    if name == "off":
        return None
    if name in ("", "fastembed"):
        backend = _try_fastembed()
        if backend is None and name == "fastembed":
            raise EmbeddingConfigError(
                "embed.backend = \"fastembed\" but the [embed] extra is not installed; "
                "run `siftd install embed` or set embed.backend to a remote preset"
            )
        return backend
    from siftd.embeddings.remote import build_remote_backend

    return build_remote_backend(settings)


def _try_fastembed() -> EmbeddingBackend | None:
    try:
        from siftd.embeddings.fastembed_backend import FastEmbedBackend

        return FastEmbedBackend()
    except ImportError:
        return None


def get_backend(verbose: bool = False) -> EmbeddingBackend:
    """Return the configured embedding backend, or raise if none can be constructed.

    Config-driven only (``resolve_backend`` over ``[embed]``). There is no per-call
    backend override — the backend is chosen by ``embed.backend`` and switching it is a
    config change (then ``siftd embed --rebuild``), never a flag on search or embed.
    """
    backend = resolve_backend()
    if backend is None:
        from siftd.embeddings.availability import require_embeddings

        require_embeddings("Semantic search")  # status-aware message; raises
        raise EmbeddingConfigError("no embedding backend is configured")
    if verbose:
        # Logged, never printed: a bare stderr write during a live progress frame
        # scrolls the viewport and shears the in-place repaint, whereas the
        # ``siftd`` logger is quiesced for the duration of a region and replayed
        # below the final frame (``output.live._LogQuiesce``).
        _logger.info("Using embedding backend: %s (%s)", backend.name, backend.model)
    return backend


def invalidate_backend_cache() -> None:
    """Clear the resolved-backend cache so the next resolution rebuilds.

    Called after a cached backend fails at runtime (e.g. a long-lived process whose remote
    endpoint became unreachable).
    """
    _backend_cache.clear()
