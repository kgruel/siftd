"""Embedding availability — is a backend *configured/installed*?

Answers configuration/installation, NOT reachability: a remote backend that is configured
with a resolvable key counts as available even before any request is made; a runtime blip
degrades a single query elsewhere. ``embedding_status()`` is the source of truth;
``embeddings_available()`` is the boolean shim its call sites already use.
"""

from __future__ import annotations

from dataclasses import dataclass

from siftd.errors import DriftError


@dataclass(frozen=True)
class EmbedStatus:
    """Resolved embedding availability. ``backend`` is the resolved name when usable
    (e.g. "remote:voyage", "fastembed"), else None; ``reason`` is human-readable.
    ``model`` is the configured model name when usable (resolved without an ONNX load),
    so callers can compare a built index against the current config cheaply.
    ``disabled`` is True only when ``embed.backend`` is explicitly set to ``"off"``."""

    backend: str | None
    usable: bool
    reason: str
    model: str | None = None
    disabled: bool = False


def _fastembed_importable() -> bool:
    try:
        import fastembed  # noqa: F401

        return True
    except ImportError:
        return False


def embedding_status() -> EmbedStatus:
    """Report whether an embedding backend is configured/installed and usable.

    Cheap by construction: the fastembed case checks import only (no ONNX model load) and
    the remote case validates config without any network call.
    """
    from siftd.embeddings.contract import EmbeddingConfigError, read_backend_settings

    # Config-shape failures (e.g. malformed embed.dimensions) surface as unusable-with-
    # reason, not an exception — status/doctor must never crash on a bad config value.
    try:
        settings = read_backend_settings()
    except EmbeddingConfigError as e:
        return EmbedStatus(None, False, str(e))
    name = settings.backend

    if name == "off":
        return EmbedStatus(
            None, False, 'embeddings disabled (embed.backend = "off")', disabled=True
        )

    if name == "":
        return EmbedStatus(
            None,
            False,
            "no embedding backend configured; set embed.backend "
            "(voyage|openai|ollama|fastembed|...)",
        )

    if name == "fastembed":
        if _fastembed_importable():
            from siftd.embeddings.fastembed_backend import _DEFAULT_MODEL

            return EmbedStatus(
                "fastembed",
                True,
                "local fastembed backend installed",
                model=settings.model or _DEFAULT_MODEL,
            )
        return EmbedStatus(
            None,
            False,
            'embed.backend = "fastembed" but the [embed-local] extra is not installed; '
            "run `siftd install embed-local`",
        )

    # Remote preset / custom — validate config (no network) by attempting construction.
    from siftd.embeddings.remote import build_remote_backend

    try:
        backend = build_remote_backend(settings)
    except EmbeddingConfigError as e:
        return EmbedStatus(None, False, str(e))
    return EmbedStatus(backend.name, True, f"remote backend ({backend.model})", model=backend.model)


def embeddings_available() -> bool:
    """Whether a usable embedding backend is configured/installed.

    A configured remote or fastembed backend counts as available when its
    prerequisites are met; unset config returns False. Thin shim over
    ``embedding_status().usable``.
    """
    return embedding_status().usable


class EmbeddingsNotAvailable(DriftError):
    """Raised when embedding functionality is requested but no backend is available."""

    http_status = 501

    def __init__(self, operation: str = "This operation", reason: str | None = None):
        self.operation = operation
        self.reason = reason or embedding_status().reason
        self.message = (
            f"{operation} requires an embedding backend.\n\n"
            f"  {self.reason}\n\n"
            "Configure an API or local-HTTP backend:\n"
            "  siftd config set embed.backend voyage|openai|ollama|...\n\n"
            "Or install local ONNX embeddings and enable fastembed:\n"
            "  siftd install embed-local\n"
            "  siftd config set embed.backend fastembed\n\n"
            "Or use FTS5 search instead:\n"
            '  siftd search --mode fts "your search"'
        )
        super().__init__(self.message)


def require_embeddings(operation: str = "This operation") -> None:
    """Raise EmbeddingsNotAvailable unless a usable backend is configured/installed."""
    status = embedding_status()
    if not status.usable:
        raise EmbeddingsNotAvailable(operation, reason=status.reason)
