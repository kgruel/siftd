"""Remote first-egress disclosure — text + shown-once persistence.

Lives in ``embeddings`` (not ``api``) because it is a fact about embeddings-database
state, not an API-layer concern — the doctor module (which cannot depend on ``api``)
needs to read the same pending-notice state that the ingest auto-index hook and
``siftd embed`` surface.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

# index_meta key recording the remote first-egress target that has been disclosed.
_EGRESS_NOTICE_META_KEY = "auto_index_egress_notified"

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _is_loopback_url(url: str) -> bool:
    """Return True when ``url`` targets a local loopback host."""
    if not url:
        return False
    return urlparse(url).hostname in _LOOPBACK_HOSTS


def _effective_base_url(provider: str) -> str:
    """Resolve the effective base URL for ``provider`` from config or preset defaults."""
    from siftd.embeddings.contract import EmbeddingConfigError, read_backend_settings
    from siftd.embeddings.presets import get_preset

    try:
        settings = read_backend_settings()
    except EmbeddingConfigError:
        settings = None
    if settings is not None and settings.base_url and settings.backend in ("", provider):
        return settings.base_url
    preset = get_preset(provider)
    return preset.base_url if preset is not None else ""


def _target_token(configured_backend: str, base_url: str) -> str:
    hostname = urlparse(base_url).hostname or ""
    return f"{configured_backend}:{hostname}"


def pending_egress_notice(
    configured_backend: str | None,
    embed_db: Path,
    *,
    rebuild: bool = False,
) -> str | None:
    """Text for the one-time remote first-egress disclosure, or None if N/A or already shown.

    Read-only: it does NOT persist the shown flag — the caller persists via
    :func:`mark_egress_notified` only once the notice has actually been surfaced, so a
    disclosure is never burned unshown. Local backends (fastembed) and loopback URLs
    (localhost, 127.0.0.1, ::1) send nothing off-machine.
    A missing embeddings DB counts as pending: the explicit first build is often the very
    first egress.
    """
    if not configured_backend or not configured_backend.startswith("remote:"):
        return None

    from siftd.storage.embeddings import config_backend_name

    provider = config_backend_name(configured_backend)
    base_url = _effective_base_url(provider)
    if _is_loopback_url(base_url):
        return None

    target_token = _target_token(configured_backend, base_url)
    if not rebuild and embed_db.exists():
        from siftd.storage.embeddings import get_meta, open_embeddings_db

        conn = open_embeddings_db(embed_db, read_only=True)
        try:
            if get_meta(conn, _EGRESS_NOTICE_META_KEY) == target_token:
                return None
        finally:
            conn.close()

    return (
        f"semantic indexing sends conversation content to {provider}; auto-indexing on "
        "ingest can be disabled with 'siftd config set embed.auto_index false'"
    )


def mark_egress_notified(
    embed_db: Path,
    configured_backend: str | None = None,
) -> None:
    """Persist the remote first-egress shown-once target (called only after the notice fired)."""
    if not embed_db.exists():
        return
    if configured_backend is None:
        from siftd.embeddings.availability import embedding_status

        configured_backend = embedding_status().backend

    if configured_backend and configured_backend.startswith("remote:"):
        from siftd.storage.embeddings import config_backend_name

        provider = config_backend_name(configured_backend)
        token = _target_token(configured_backend, _effective_base_url(provider))
    else:
        token = configured_backend or "1"

    from siftd.storage.embeddings import open_embeddings_db, set_meta

    conn = open_embeddings_db(embed_db)
    try:
        set_meta(conn, _EGRESS_NOTICE_META_KEY, token)
    finally:
        conn.close()


def egress_notice_pending(
    embed_db_path: Path | None = None,
    *,
    rebuild: bool = False,
) -> str | None:
    """The one-time remote first-egress disclosure if it hasn't been shown yet, else None.

    Public entry point for surfaces that trigger embedding egress directly — the explicit
    ``siftd embed`` build is often the FIRST egress (initial backlog), so it must disclose
    too. Read-only; pair with :func:`mark_egress_notified_default` once the notice has
    actually been surfaced.
    """
    from siftd.embeddings.availability import embedding_status
    from siftd.paths import embeddings_db_path

    st = embedding_status()
    if not st.usable:
        return None
    return pending_egress_notice(
        st.backend, embed_db_path or embeddings_db_path(), rebuild=rebuild
    )


def mark_egress_notified_default(
    embed_db_path: Path | None = None,
    configured_backend: str | None = None,
) -> None:
    """Persist the first-egress shown-once flag (call only after the notice was surfaced)."""
    from siftd.paths import embeddings_db_path

    mark_egress_notified(
        embed_db_path or embeddings_db_path(),
        configured_backend=configured_backend,
    )
