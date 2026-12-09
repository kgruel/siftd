"""Litestar application factory for rebuilt ``siftd serve`` (JSON API + Sieve ``ui/`` + OIDC)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from litestar import Litestar
from litestar.config.compression import CompressionConfig
from litestar.datastructures import MutableScopeHeaders
from litestar.di import Provide
from litestar.enums import ScopeType
from litestar.middleware import ASGIMiddleware
from litestar.response import Response
from litestar.static_files import create_static_files_router

from siftd.config import device_name
from siftd.index import IndexBusyError, IndexUnavailableError
from siftd.paths import annotations_dir as default_annotations_dir
from siftd.paths import vectors_dir as default_vectors_dir
from siftd.serve.auth import create_auth_middleware, validate_auth_config
from siftd.serve.routes import (
    atlas_route,
    auth_config_route,
    conversation_detail_route,
    conversation_files_route,
    conversation_related_route,
    conversations_route,
    event_detail_route,
    health_route,
    search_route,
    stats_economy_route,
    stats_route,
    tag_write_route,
    tags_route,
    workspace_detail_route,
    workspaces_route,
)
from siftd.serve.ui_static import create_ui_handlers

log = logging.getLogger("siftd.serve")


def _safe_wire_message(exc: Exception, fallback: str) -> str:
    """Return a client-safe error message without exposing host filesystem paths."""
    if getattr(exc, "filename", None):
        return fallback
    msg = str(exc).strip()
    if not msg or "/" in msg or "\\" in msg:
        return fallback
    return msg


def _origin(url: str) -> str | None:
    try:
        p = urlparse(url)
    except ValueError:
        return None
    if not p.scheme or not p.netloc:
        return None
    return f"{p.scheme}://{p.netloc}"


def _build_csp(auth_config: dict[str, Any] | None, *, allow_wasm: bool = False) -> str:
    connect = "'self'"
    issuer = (auth_config or {}).get("issuer") if auth_config else None
    if issuer:
        origin = _origin(str(issuer))
        if origin:
            connect = f"'self' {origin}"
    wasm = " 'wasm-unsafe-eval'" if allow_wasm else ""
    return (
        "default-src 'self'; "
        f"script-src 'self' 'unsafe-inline'{wasm}; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data:; "
        f"connect-src {connect}; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "object-src 'none'"
    )


class _SecurityHeadersMiddleware(ASGIMiddleware):
    scopes = (ScopeType.HTTP,)

    def __init__(self, csp: str) -> None:
        self.csp = csp

    async def handle(self, scope: Any, receive: Any, send: Any, next_app: Any) -> None:
        async def send_with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                headers = MutableScopeHeaders.from_message(message)
                headers.setdefault("Content-Security-Policy", self.csp)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Referrer-Policy", "no-referrer")
            await send(message)

        await next_app(scope, receive, send_with_headers)


def create_app(
    *,
    index_path: Path,
    annotations_dir: Path | None = None,
    vectors_dir: Path | None = None,
    device: str | None = None,
    auth_config: dict[str, Any] | None = None,
    ui_dir: Path | None = None,
) -> Litestar:
    """Create the Litestar ASGI application serving the 13 Sieve JSON routes, OIDC, and optional Sieve UI."""
    resolved_annotations = annotations_dir if annotations_dir is not None else default_annotations_dir()
    resolved_vectors = vectors_dir if vectors_dir is not None else default_vectors_dir()
    resolved_device = device if device is not None else device_name()

    async def provide_index_path() -> Path:
        return index_path

    async def provide_annotations_dir() -> Path:
        return resolved_annotations

    async def provide_vectors_dir() -> Path:
        return resolved_vectors

    async def provide_device() -> str:
        return resolved_device

    async def provide_auth_config() -> dict[str, Any] | None:
        return auth_config

    middleware: list[Any] = [
        _SecurityHeadersMiddleware(csp=_build_csp(auth_config, allow_wasm=ui_dir is not None)),
    ]
    if auth_config:
        validate_auth_config(auth_config)
        middleware.append(create_auth_middleware(auth_config))

    static_dir = Path(__file__).parent / "static"
    static_router = create_static_files_router(path="/static", directories=[static_dir])

    route_handlers: list[Any] = [
        auth_config_route,
        health_route,
        conversations_route,
        conversation_detail_route,
        conversation_related_route,
        conversation_files_route,
        event_detail_route,
        search_route,
        stats_route,
        stats_economy_route,
        atlas_route,
        tags_route,
        workspaces_route,
        workspace_detail_route,
        tag_write_route,
        static_router,
    ]
    if ui_dir is not None:
        route_handlers.extend(create_ui_handlers(ui_dir))

    def _index_busy(_request: Any, exc: Any) -> Response:
        return Response(
            content={"error": _safe_wire_message(exc, "index is busy")},
            status_code=503,
            headers={"Retry-After": "1"},
        )

    def _index_unavailable(_request: Any, exc: Any) -> Response:
        log.warning("index unavailable: %s", exc)
        return Response(
            content={"error": _safe_wire_message(exc, "index unavailable")},
            status_code=503,
        )

    def _bad_input(_request: Any, exc: Any) -> Response:
        return Response(content={"error": str(exc) or "invalid request"}, status_code=400)

    def _not_found(_request: Any, exc: Any) -> Response:
        log.warning("resource not found: %s", exc)
        return Response(content={"error": _safe_wire_message(exc, "resource not found")}, status_code=404)

    def _forbidden(_request: Any, exc: Any) -> Response:
        return Response(content={"error": _safe_wire_message(exc, "permission denied")}, status_code=403)

    return Litestar(
        route_handlers=route_handlers,
        exception_handlers={
            IndexBusyError: _index_busy,
            IndexUnavailableError: _index_unavailable,
            ValueError: _bad_input,
            FileNotFoundError: _not_found,
            LookupError: _not_found,
            PermissionError: _forbidden,
        },
        dependencies={
            "index_path": Provide(provide_index_path),
            "annotations_dir": Provide(provide_annotations_dir),
            "vectors_dir": Provide(provide_vectors_dir),
            "device": Provide(provide_device),
            "auth_config": Provide(provide_auth_config),
        },
        middleware=middleware,
        compression_config=CompressionConfig(backend="gzip", gzip_compress_level=1),
    )
