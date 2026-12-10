"""Configured embedder resolution and lazy local ``fastembed`` adapter for ``ftsvec``."""

from __future__ import annotations

import threading
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ftsvec import Embedder, EmbedderUnavailable, Role

from siftd.config import load_config
from siftd.paths import fastembed_cache_dir

if TYPE_CHECKING:
    import numpy as np

DEFAULT_FASTEMBED_MODEL = "BAAI/bge-small-en-v1.5"

_EXTRA_MISSING_MSG = (
    "embed.backend 'fastembed' requires the 'embed-local' extra; "
    "install with 'uv sync --extra embed-local' or 'pip install siftd[embed-local]'"
)


class EmbedderConfigError(ValueError):
    """Invalid or incomplete ``[embed]`` configuration."""


class EmbedderExtraMissingError(EmbedderConfigError):
    """Configured embedder backend requires optional ``[embed-local]`` dependencies."""


@dataclass(frozen=True)
class EmbedderSettings:
    """Normalized ``[embed]`` settings loaded from ``config.toml``."""

    backend: str = ""
    model: str = ""


def _silence_fastembed_logging() -> None:
    try:
        from loguru import logger as loguru_logger
    except Exception:
        return
    try:
        loguru_logger.disable("fastembed")
    except Exception:
        pass


def _import_text_embedding() -> Any:
    try:
        from fastembed import TextEmbedding
    except ImportError as exc:
        raise EmbedderExtraMissingError(_EXTRA_MISSING_MSG) from exc
    return TextEmbedding


class FastEmbedder:
    """Lazy ``fastembed`` ONNX adapter implementing :class:`ftsvec.Embedder`."""

    identity: str

    def __init__(
        self,
        model: str = DEFAULT_FASTEMBED_MODEL,
        *,
        cache_dir: Path | None = None,
        allow_download: bool = False,
    ) -> None:
        self.model = model.strip() or DEFAULT_FASTEMBED_MODEL
        self.cache_dir = Path(cache_dir).expanduser() if cache_dir is not None else fastembed_cache_dir()
        self.allow_download = allow_download
        self.identity = f"fastembed:{self.model}"
        self._client: Any | None = None
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings: EmbedderSettings, allow_download: bool = False) -> FastEmbedder:
        """Construct a :class:`FastEmbedder` after verifying ``fastembed`` can be imported."""
        _silence_fastembed_logging()
        _import_text_embedding()
        return cls(model=settings.model or DEFAULT_FASTEMBED_MODEL, allow_download=allow_download)

    def _load(self) -> Any:
        if self._client is not None:
            return self._client
        _silence_fastembed_logging()
        text_embedding_cls = _import_text_embedding()
        with self._lock:
            if self._client is not None:
                return self._client
            try:
                if self.allow_download:
                    self.cache_dir.mkdir(parents=True, exist_ok=True)
                client = text_embedding_cls(
                    model_name=self.model,
                    cache_dir=str(self.cache_dir),
                    local_files_only=not self.allow_download,
                )
            except (EmbedderUnavailable, EmbedderExtraMissingError):
                raise
            except Exception as exc:
                if not self.allow_download:
                    raise EmbedderUnavailable(
                        "embedding model is unavailable; local weights may not be cached, run 'siftd rebuild'"
                    ) from exc
                raise EmbedderUnavailable("failed to load or download embedding model") from exc
            self._client = client
            return client

    def embed(self, texts: Sequence[str], role: Role = "document") -> np.ndarray:
        """Embed ``texts`` as a contiguous 2-D float32 array for ``role`` (``document`` or ``query``)."""
        if role not in ("document", "query"):
            raise ValueError(f"unsupported embed role: {role!r}; expected 'document' or 'query'")
        items = list(texts)
        if not items:
            import numpy as np

            return np.empty((0, 0), dtype=np.float32)

        client = self._load()
        import numpy as np

        raw_rows = list(client.query_embed(items) if role == "query" else client.passage_embed(items))
        if not raw_rows:
            return np.empty((0, 0), dtype=np.float32)
        rows = [np.asarray(row, dtype=np.float32) for row in raw_rows]
        return np.ascontiguousarray(np.stack(rows, axis=0), dtype=np.float32)


EMBEDDER_BACKENDS: dict[str, Callable[[EmbedderSettings, bool], Embedder]] = {
    "fastembed": FastEmbedder.from_settings,
}


def _read_optional_str(table: dict[str, Any], key: str) -> str:
    val = table.get(key)
    if val is None:
        return ""
    if not isinstance(val, str):
        raise EmbedderConfigError(f"invalid embed.{key} configuration: expected string, got {type(val).__name__}")
    return val.strip()


def _read_embedder_settings(config_path: Path | None = None) -> EmbedderSettings:
    try:
        doc = load_config(config_path)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise EmbedderConfigError("invalid configuration file: could not parse TOML") from exc
    except OSError as exc:
        raise EmbedderConfigError("could not read configuration file") from exc

    raw_embed = doc.get("embed")
    if raw_embed is None:
        return EmbedderSettings()
    if not isinstance(raw_embed, dict):
        raise EmbedderConfigError("invalid [embed] configuration: expected a table")

    return EmbedderSettings(
        backend=_read_optional_str(raw_embed, "backend").lower(),
        model=_read_optional_str(raw_embed, "model"),
    )


def _resolve_from_settings(settings: EmbedderSettings, *, allow_download: bool) -> Embedder | None:
    if settings.backend in ("", "off"):
        return None
    factory = EMBEDDER_BACKENDS.get(settings.backend)
    if factory is None:
        valid = ", ".join(sorted((*EMBEDDER_BACKENDS, "off")))
        raise EmbedderConfigError(f"unknown embed.backend {settings.backend!r}; expected one of: {valid}")
    return factory(settings, allow_download)


def _unconfigured_embedder_message(mode: str, *, disabled: bool = False) -> str:
    prefix = (
        f"mode {mode!r} is unavailable because embeddings are disabled (embed.backend = 'off')"
        if disabled
        else f"mode {mode!r} requires configured embeddings"
    )
    return (
        f"{prefix}; install 'uv sync --extra embed-local' (or 'pip install siftd[embed-local]'), "
        "run 'siftd config embed.backend --value fastembed', then run 'siftd rebuild'"
    )


def _select_for_mode(
    mode: str,
    *,
    embedder: Embedder | None,
    backend: str,
    error: EmbedderConfigError | None,
) -> tuple[Embedder | None, str | None]:
    if mode == "auto":
        if error is not None:
            return None, str(error)
        return embedder, None
    if mode in ("semantic", "hybrid"):
        if error is not None:
            raise type(error)(str(error))
        if embedder is None:
            raise EmbedderConfigError(_unconfigured_embedder_message(mode, disabled=backend == "off"))
        return embedder, None
    return None, None


class SearchEmbedder:
    """Lazy, thread-safe per-owner holder for a query-time :class:`ftsvec.Embedder`.

    Resolves ``[embed]`` from ``config_path`` at most once on the first non-FTS search
    (with ``allow_download=False``) and memoizes either the resolved embedder or the
    configuration error. Long-lived processes (``siftd serve``, ``siftd mcp``) hold one
    instance and must restart to pick up ``[embed]`` changes.
    """

    def __init__(self, config_path: Path | None = None) -> None:
        self.config_path = config_path
        self._lock = threading.Lock()
        self._state: tuple[Embedder | None, str, EmbedderConfigError | None] | None = None

    def _resolve(self) -> tuple[Embedder | None, str, EmbedderConfigError | None]:
        state = self._state
        if state is not None:
            return state
        with self._lock:
            state = self._state
            if state is not None:
                return state
            embedder: Embedder | None = None
            backend = ""
            error: EmbedderConfigError | None = None
            try:
                settings = _read_embedder_settings(self.config_path)
                backend = settings.backend
                embedder = _resolve_from_settings(settings, allow_download=False)
            except EmbedderConfigError as exc:
                error = exc
            state = (embedder, backend, error)
            self._state = state
            return state

    def for_mode(self, mode: str) -> tuple[Embedder | None, str | None]:
        """Return ``(embedder, note)`` for ``mode`` or raise :class:`EmbedderConfigError`."""
        if mode not in ("auto", "semantic", "hybrid"):
            return None, None
        embedder, backend, error = self._resolve()
        return _select_for_mode(mode, embedder=embedder, backend=backend, error=error)


def resolve_embedder(config_path: Path | None = None, *, allow_download: bool = False) -> Embedder | None:
    """Resolve the configured :class:`ftsvec.Embedder`, or ``None`` when unset/disabled."""
    return _resolve_from_settings(_read_embedder_settings(config_path), allow_download=allow_download)


def resolve_search_embedder(mode: str, config_path: Path | None = None) -> tuple[Embedder | None, str | None]:
    """Resolve the query-time embedder for ``mode`` plus an optional degradation note.

    - ``"fts"`` returns ``(None, None)`` without reading configuration.
    - ``"auto"`` degrades :class:`EmbedderConfigError` to ``(None, note)`` so FTS keeps working.
    - ``"semantic"`` and ``"hybrid"`` require an available configured embedder and raise
      :class:`EmbedderConfigError` with actionable setup guidance otherwise.
    """
    return SearchEmbedder(config_path).for_mode(mode)


__all__ = [
    "DEFAULT_FASTEMBED_MODEL",
    "EMBEDDER_BACKENDS",
    "EmbedderConfigError",
    "EmbedderExtraMissingError",
    "EmbedderSettings",
    "FastEmbedder",
    "SearchEmbedder",
    "resolve_embedder",
    "resolve_search_embedder",
]
