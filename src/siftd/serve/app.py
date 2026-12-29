"""Litestar application factory for rebuilt ``siftd serve`` (JSON API + Sieve ``ui/`` + OIDC)."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Collection
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ftsvec import EmbedderUnavailable
from litestar import Litestar
from litestar.config.compression import CompressionConfig
from litestar.connection import ASGIConnection
from litestar.datastructures import Headers, MutableScopeHeaders
from litestar.di import Provide
from litestar.enums import ScopeType
from litestar.exceptions import HTTPException, NotFoundException, PermissionDeniedException
from litestar.handlers import BaseRouteHandler, HTTPRouteHandler
from litestar.middleware import ASGIMiddleware, DefineMiddleware
from litestar.middleware.compression import CompressionMiddleware
from litestar.response import Response
from litestar.static_files import create_static_files_router

from siftd.config import device_name, harnesses
from siftd.index import IndexBusyError, IndexUnavailableError, NewerIndexError, SearchEmbedder
from siftd.index.query import AmbiguousPrefixError
from siftd.paths import accounts_dir as default_accounts_dir
from siftd.paths import annotations_dir as default_annotations_dir
from siftd.paths import vault_dir as default_vault_dir
from siftd.paths import vectors_dir as default_vectors_dir
from siftd.serve.auth import create_auth_middleware, validate_auth_config
from siftd.serve.erase_routes import erase_route, erasure_route, me_route
from siftd.serve.origin import refusal
from siftd.serve.project_routes import PROJECT_ROUTES
from siftd.serve.refresh import Refresher, Replaced
from siftd.serve.routes import (
    KeptColumns,
    atlas_route,
    auth_config_route,
    conversation_detail_route,
    conversation_files_route,
    conversation_related_route,
    conversations_route,
    event_detail_route,
    health_route,
    live_detail_route,
    live_route,
    search_route,
    stats_economy_route,
    stats_route,
    tag_write_route,
    tags_route,
    workspace_detail_route,
    workspaces_route,
)
from siftd.serve.sync_routes import SYNC_ROUTES, Incoming, Turns, refused
from siftd.serve.ui_static import create_ui_handlers, no_page
from siftd.surface.live import Archive, LiveDesk
from siftd.surface.sync_desk import ExchangeError, SyncDesk

log = logging.getLogger("siftd.serve")

_MAX_BODY = 1 << 16  # of a request that says a tag or an erasure; those of push and pull say how much they need
_OURS = (b"/api/", b"/auth/", b"/static/", b"/schema/")  # what is not a page of the UI
_NEEDS_NO_ESCAPE = re.compile(rb"%(?:2F|2D|2E|3[0-9]|4[1-9A-F]|5[0-9A]|5F|6[1-9A-F]|7[0-9A])", re.IGNORECASE)

_ROUTES = (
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
    live_route,
    live_detail_route,
    *PROJECT_ROUTES,
    *SYNC_ROUTES,
    me_route,
    erasure_route,
    erase_route,
)


def _safe_wire_message(exc: Exception, fallback: str) -> str:
    if getattr(exc, "filename", None):
        return fallback
    msg = str(exc).strip()
    return fallback if (not msg or "/" in msg or "\\" in msg) else msg


def _const(value: Any) -> Callable[[], Any]:
    async def _provide() -> Any:
        return value

    return _provide


async def _not_updated() -> bool:
    """Of a server that leaves its index to somebody else."""
    return False


def _build_csp(auth_config: dict[str, Any] | None, *, allow_wasm: bool = False) -> str:
    connect = "'self'"
    if issuer := (auth_config or {}).get("issuer"):
        try:
            p = urlparse(str(issuer))
            if p.scheme and p.netloc:
                connect = f"'self' {p.scheme}://{p.netloc}"
        except ValueError:
            pass
    wasm = " 'wasm-unsafe-eval'" if allow_wasm else ""
    return (
        f"default-src 'self'; script-src 'self' 'unsafe-inline'{wasm}; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; "
        f"connect-src {connect}; frame-ancestors 'none'; base-uri 'self'; object-src 'none'"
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
                # Not "no-referrer": under that Firefox sends "Origin: null" from siftd's own page, as from a stranger's
                headers.setdefault("Referrer-Policy", "same-origin")
            await send(message)

        await next_app(scope, receive, send_with_headers)


class _OnePathOnly(ASGIMiddleware):
    """In front of every route: each is reached by one spelling of its path. The router drops empty parts, also the one
    after a last slash, and undoes every escape, so that ``//api/v1/tag``, ``/api/v1/tag/`` and ``/api/v1/%74ag`` would
    be ``/api/v1/tag`` here, and something else to a proxy that lets people through by the path. A page of the UI may
    have its slash: nothing but the page is behind it."""

    scopes = (ScopeType.HTTP,)

    async def handle(self, scope: Any, receive: Any, send: Any, next_app: Any) -> None:
        path = scope["raw_path"].partition(b"?")[0]
        if b"//" in path or _NEEDS_NO_ESCAPE.search(path) or (path.endswith(b"/") and path.startswith(_OURS)):
            raise HTTPException("no address of siftd is spelled like this", status_code=404)
        await next_app(scope, receive, send)


class _OwnPagesOnly(ASGIMiddleware):
    """In front of every route of a server without sign-in (:mod:`siftd.serve.origin`)."""

    scopes = (ScopeType.HTTP,)

    def __init__(self, names: Collection[str] | None) -> None:
        self.names = names

    async def handle(self, scope: Any, receive: Any, send: Any, next_app: Any) -> None:
        if why := refusal(scope["method"], Headers.from_scope(scope), self.names):
            raise PermissionDeniedException(why)
        await next_app(scope, receive, send)


class _KnownParametersOnly:
    """Of every route of siftd's own: a parameter that it does not know, or a second one where it takes one, is refused
    by name. Passed over, a filter that is spelled wrong, or that some version of siftd does not have, would answer
    with everything it was to leave out. What a route knows is what its function takes. A page of the UI reads its own
    address, so those take any."""

    def __init__(self) -> None:
        self._known: dict[BaseRouteHandler, tuple[frozenset[str], frozenset[str]]] = {}

    def __call__(self, connection: ASGIConnection, handler: BaseRouteHandler) -> None:
        asked = connection.query_params
        if not asked or connection.scope["type"] != ScopeType.HTTP or not isinstance(handler, HTTPRouteHandler):
            return
        if not connection.scope["path"].startswith("/api/") or "OPTIONS" in handler.http_methods:
            return
        if handler not in self._known:
            takes = handler.create_kwargs_model(connection.path_params)
            names = frozenset(parameter.field_alias for parameter in takes.expected_query_params)
            self._known[handler] = names, frozenset(takes.sequence_query_parameter_names)
        known, several = self._known[handler]
        if unknown := sorted(set(asked) - known):
            takes = f"it takes {', '.join(sorted(known))}" if known else "it takes none"
            raise ValueError(f"no parameter {' or '.join(map(repr, unknown))} here: {takes}")
        if twice := sorted(name for name in set(asked) - several if len(asked.getall(name)) > 1):
            raise ValueError(f"one {' and one '.join(map(repr, twice))} at a time")


class _CompressOnce(CompressionMiddleware):
    """Gzip what goes out plain. An answer that comes with a coding of its own (``KeptColumns``) passes as it is.

    Installed as middleware of the app's own: ``Litestar(compression_config=...)`` ignores ``middleware_class``.
    """

    def create_compression_send_wrapper(self, send: Any, compression_encoding: Any, scope: Any) -> Any:
        compress = super().create_compression_send_wrapper(send, compression_encoding, scope)
        coded = False

        async def send_wrapper(message: Any) -> None:
            nonlocal coded
            if message["type"] == "http.response.start":
                coded = "content-encoding" in MutableScopeHeaders.from_message(message)
            await (send if coded else compress)(message)

        return send_wrapper


def create_app(
    *,
    index_path: Path,
    vault_dir: Path | None = None,
    annotations_dir: Path | None = None,
    accounts_dir: Path | None = None,
    vectors_dir: Path | None = None,
    legacy_db: Path | None = None,
    device: str | None = None,
    auth_config: dict[str, Any] | None = None,
    ui_dir: Path | None = None,
    config_path: Path | None = None,
    live: LiveDesk | None = None,
    refresher: Refresher | None = None,
    replaced: Replaced | None = None,
    names: Collection[str] | None = None,
) -> Litestar:
    """Create the Litestar ASGI application serving the Sieve JSON routes, push and pull, OIDC, and optional Sieve UI.

    Search resolves the configured embedder lazily once per app instance; ``[embed]`` changes require a restart.
    ``live`` reads this machine's session logs; without one the live routes say there is nothing live. A tag is
    written to ``accounts_dir``, for a conversation that is an account's, or else to ``annotations_dir``.
    ``legacy_db`` is the ``siftd.db`` whose conversations are in the index too, to say whose text is still in there.
    ``refresher`` brings the index up to date after a push; without one, that is somebody else's to do.
    ``replaced`` ends the server when another siftd is installed, for whoever then starts it again.
    ``names`` are those a server without sign-in is reached by, besides loopback and addresses: whoever puts the
    application on a socket gives them, and it answers to no other.
    """
    resolved_vault = vault_dir if vault_dir is not None else default_vault_dir(config_path)
    resolved_annotations = annotations_dir if annotations_dir is not None else default_annotations_dir(config_path)
    resolved_accounts = accounts_dir if accounts_dir is not None else default_accounts_dir(config_path)
    resolved_vectors = vectors_dir if vectors_dir is not None else default_vectors_dir(config_path)
    resolved_device = device if device is not None else device_name(path=config_path)
    search_embedder = SearchEmbedder(config_path)

    middleware: list[Any] = [
        _SecurityHeadersMiddleware(csp=_build_csp(auth_config, allow_wasm=ui_dir is not None)),
        _OnePathOnly(),
        DefineMiddleware(_CompressOnce, config=CompressionConfig(backend="gzip", gzip_compress_level=1)),
    ]
    if auth_config:
        validate_auth_config(auth_config)
        middleware.append(create_auth_middleware(auth_config))
    else:
        middleware.append(_OwnPagesOnly(names))

    static_router = create_static_files_router(path="/static", directories=[Path(__file__).parent / "static"])
    route_handlers: list[Any] = [
        *_ROUTES,
        static_router,
        *(create_ui_handlers(ui_dir) if ui_dir is not None else (no_page,)),
    ]

    def _err_handler(
        status: int, fallback: str, *, scrub: bool = True, headers: dict[str, str] | None = None
    ) -> Callable[[Any, Any], Response]:
        def _handle(_request: Any, exc: Any) -> Response:
            if status in (404, 503):
                log.warning("%s: %s", fallback, exc)
            msg = _safe_wire_message(exc, fallback) if scrub else (str(exc) or fallback)
            return Response(content={"error": msg}, status_code=status, headers=headers)

        return _handle

    incoming = Incoming(index_path)
    told: set[str] = set()

    def _of_a_newer_siftd(_request: Any, exc: Any) -> Response:
        """Every request meets it until somebody does something about it, so the log has it once."""
        again = "if that does not help, upgrade the siftd that runs it"
        why = f"the index was made with {exc.made_with}: restart siftd serve; {again}"
        if why not in told:
            log.error(why)
        told.add(why)
        return Response(content={"error": why, "kind": "newer_index"}, status_code=503)

    def _no_index(request: Any, exc: Any) -> Response:
        """There is no index to read, and what this server does about it: whoever asks may wait for one."""
        if refresher is not None and refresher.begins:
            why = "siftd is making the index, which takes minutes where there is much to read: ask again then"
            if why not in told:
                log.warning(why)
            told.add(why)
            return Response(content={"error": why, "kind": "making_index"}, status_code=503)
        answer = _err_handler(503, "index unavailable")(request, exc)
        if refresher is not None and refresher.failed:
            answer.content["kind"] = "index_not_made"
        return answer

    return Litestar(
        route_handlers=route_handlers,
        guards=[_KnownParametersOnly()],
        lifespan=[runs.running for runs in (refresher, replaced, incoming) if runs is not None],
        exception_handlers={
            IndexBusyError: _err_handler(503, "index is busy", headers={"Retry-After": "1"}),
            NewerIndexError: _of_a_newer_siftd,
            IndexUnavailableError: _no_index,
            EmbedderUnavailable: _err_handler(503, "embedder unavailable"),
            AmbiguousPrefixError: lambda _request, exc: Response(content=exc.to_dict(), status_code=400),
            ExchangeError: refused,
            NotFoundException: lambda _request, _exc: Response({"error": "there is no such address"}, status_code=404),
            ValueError: _err_handler(400, "invalid request", scrub=False),
            FileNotFoundError: _err_handler(404, "resource not found"),
            LookupError: _err_handler(404, "resource not found"),
            PermissionError: _err_handler(403, "permission denied"),
        },
        dependencies={
            "index_path": Provide(_const(index_path)),
            "vault_dir": Provide(_const(resolved_vault)),
            "annotations_dir": Provide(_const(resolved_annotations)),
            "accounts_dir": Provide(_const(resolved_accounts)),
            "vectors_dir": Provide(_const(resolved_vectors)),
            "legacy_db": Provide(_const(legacy_db)),
            "device": Provide(_const(resolved_device)),
            "stores": Provide(  # what a route needs that says something: the index, and where that is written
                _const(
                    {
                        "index_path": index_path,
                        "annotations_dir": resolved_annotations,
                        "accounts_dir": resolved_accounts,
                        "device": resolved_device,
                    }
                )
            ),
            "auth_config": Provide(_const(auth_config)),
            "search_embedder": Provide(_const(search_embedder)),
            "live": Provide(_const(live)),
            "archive": Provide(_const(Archive(index_path, resolved_annotations, resolved_device))),
            "kept_columns": Provide(_const(KeptColumns())),
            "sync_desk": Provide(
                _const(
                    SyncDesk(
                        vault_dir=resolved_vault,
                        annotations_dir=resolved_annotations,
                        accounts_dir=resolved_accounts,
                        device=resolved_device,
                        index_path=index_path,
                    )
                )
            ),
            "turns": Provide(_const(Turns())),
            "incoming": Provide(_const(incoming)),
            "pushed": Provide(_const(refresher.pushed if refresher is not None else lambda: None)),
            "own_harnesses": Provide(_const(partial(harnesses, config_path))),
            "updated": Provide(_const(refresher.updated if refresher is not None else _not_updated)),
            "update_failed": Provide(_const(lambda: refresher is not None and refresher.failed)),
        },
        middleware=middleware,
        request_max_body_size=_MAX_BODY,
    )
