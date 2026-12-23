"""Litestar application factory for siftd serve."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection
from pathlib import Path
from typing import Any

from litestar import Litestar
from litestar.config.compression import CompressionConfig
from litestar.datastructures import Headers, MutableScopeHeaders
from litestar.di import Provide
from litestar.enums import ScopeType
from litestar.exceptions.responses import create_exception_response
from litestar.middleware import ASGIMiddleware
from litestar.response import Response
from litestar.response.base import ASGIResponse
from litestar.static_files import create_static_files_router

from siftd.api.conversations import AmbiguousPrefix
from siftd.errors import UserInputError
from siftd.serve.html_routes import (
    ui_auth_config,
    ui_dashboard,
    ui_export,
    ui_find,
    ui_find_context,
    ui_folio,
    ui_follow,
    ui_meta,
    ui_query,
    ui_raw_text,
    ui_sessions,
    ui_shell,
    ui_tag,
    ui_tag_pin,
    ui_tags,
    ui_tags_suggest,
    ui_view_stub,
    ui_workspace_detail,
    ui_workspace_pin,
    ui_workspaces,
)
from siftd.serve.origin import refusal
from siftd.serve.routes import (
    _database_busy,
    _database_busy_response,
    atlas_route,
    conversation_detail,
    conversation_files_route,
    conversation_list,
    conversation_related,
    event_detail_route,
    export_route,
    health,
    index,
    pull,
    push,
    search_route,
    session_queue_tag_route,
    stats_economy_route,
    stats_route,
    sync_status_route,
    tag_write_route,
    tags_route,
    workspace_detail_route,
    workspaces_route,
)


def _origin(url: str) -> str | None:
    """Return ``scheme://host[:port]`` for a URL, or None if it has no origin."""
    from urllib.parse import urlparse

    try:
        p = urlparse(url)
    except ValueError:
        return None
    if not p.scheme or not p.netloc:
        return None
    return f"{p.scheme}://{p.netloc}"


def _build_csp(auth_config: dict | None, *, allow_wasm: bool = False) -> str:
    """Build the Content-Security-Policy header value (finding F3).

    All JS (htmx, prism) is vendored under ``/static`` so there is no external
    script origin to compromise. ``script-src`` keeps ``'unsafe-inline'`` for
    the shell's inline blocks + ``onclick`` handlers; removing it (nonces) is a
    tracked follow-up. We deliberately omit ``'unsafe-eval'`` — htmx's
    ``hx-on`` compiles via ``new Function`` which the policy blocks, so those
    were rewritten as listeners (see the shell + the browser CSP smoke).

    ``connect-src`` is the key control: even after a hypothetical script
    injection, a bearer token in sessionStorage could not be exfiltrated to an
    off-origin endpoint. But the browser SSO flow (``oidc.js``) discovers the
    IdP via ``fetch(issuer/.well-known/openid-configuration)`` and exchanges the
    auth code via ``fetch(token_endpoint)`` — both governed by ``connect-src``.
    So when an OIDC issuer is configured we widen ``connect-src`` to that
    origin; otherwise client-side login would silently fail. The authorize
    *redirect* is navigation, not connect-src, so it needs no allowance.
    HSTS is left to the TLS-terminating reverse proxy (Caddy).

    ``allow_wasm`` adds ``'wasm-unsafe-eval'`` to ``script-src``: the prebuilt
    web UI (``ui_dir``) renders Markdown with a same-origin WebAssembly module,
    which the browser refuses to compile without it. The keyword admits
    WebAssembly compilation only; JavaScript ``eval``/``new Function`` stay
    blocked, and the module itself must still come from ``'self'``. It is off
    unless that UI is served, so the built-in UI's policy is unchanged.
    """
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
    """Attach defense-in-depth security headers to every HTTP response (F3).

    This is per-app ASGI middleware rather than an ``after_request`` hook
    because Litestar memoizes route-handler resolution (including the resolved
    ``after_request``) process-wide the first time any app serves a path —
    with a hook, once one app has served ``GET /``, every later
    ``create_app()`` instance's HTTP responses inherit the *first* app's CSP.
    Middleware instances are per-app, so each app's headers stay its own.

    Known parity gap (same as the hook it replaced): responses synthesized
    from middleware-raised exceptions (auth 401s, rate-limit 429s) carry no
    security headers — Litestar converts those to responses outside the user
    middleware stack, so no list position can intercept them. Verified
    empirically; acceptable because those are bare JSON error bodies with no
    scriptable content.

    ``Referrer-Policy`` is ``same-origin``, not ``no-referrer``: under the
    latter Firefox sends ``Origin: null`` with a ``fetch`` whose mode is
    ``same-origin``, which is how the web UI in ``ui/`` tags. Over plain http
    nothing else tells that from a stranger's page (:mod:`siftd.serve.origin`).
    Other sites get no referrer under either.
    """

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
                headers.setdefault("Referrer-Policy", "same-origin")
            await send(message)

        await next_app(scope, receive, send_with_headers)


class _OwnPagesOnlyMiddleware(ASGIMiddleware):
    """In front of every route of a server without sign-in: the rule in :mod:`siftd.serve.origin`.

    It answers a refusal itself, under ``error`` as the routes do, because that
    is the key a released client reads: ``siftd db push`` prints it, where of an
    exception's ``detail`` it would print only the status.
    """

    scopes = (ScopeType.HTTP,)

    def __init__(self, hosts: Collection[str] | None) -> None:
        self.hosts = hosts

    async def handle(self, scope: Any, receive: Any, send: Any, next_app: Any) -> None:
        if why := refusal(scope["method"], Headers.from_scope(scope), self.hosts):
            await ASGIResponse(body=json.dumps({"error": why}), status_code=403)(scope, receive, send)
        else:
            await next_app(scope, receive, send)


def create_app(
    *,
    db_path: Path,
    auth_config: dict | None = None,
    request_max_body_size: int = 500_000_000,  # 500 MB in SI bytes (matches Caddy default)
    rate_limit_per_minute: int | None = 600,
    allow_live_endpoints: bool = True,
    ui_dir: Path | None = None,
    hosts: Collection[str] | None = None,
) -> Litestar:
    """Create the Litestar application.

    Args:
        db_path: Path to the team SQLite database.
        auth_config: Auth config dict (None = no auth).
        request_max_body_size: Max request body in bytes; applies to streaming push.
        rate_limit_per_minute: Per-client request cap (finding F4). ``None``/``0``
            disables it. The limiter keys by the real client IP — honoring
            ``X-Forwarded-For`` from configured trusted proxies — so it is
            effective behind a reverse proxy that would otherwise collapse every
            client to one address. ``/static`` and the health check are exempt.
            The generous default (600/min) does not impede the htmx UI's polling
            but throttles credential brute force.
        allow_live_endpoints: When False, the ``/follow`` live session endpoint
            is not registered and the Sessions view renders its ingested zone
            only (finding F7). Live session data is read from the *server
            host's* filesystem, bypassing DB owner scoping, so it must be off
            on a shared/public deployment.
        ui_dir: A prebuilt web UI (the Exact app under ``ui/``) to serve at
            ``/`` in place of the htmx shell. The htmx fragment routes stay
            registered; only the shell at ``/`` gives way. ``None`` (the
            default) leaves the built-in UI exactly as it was.
        hosts: The names this server is reached by, besides loopback and IP
            addresses. Without auth it answers to no other. Whoever puts the
            app on a socket knows them and gives them; ``None`` (an app that is
            on no socket, as in tests) does not look at the name. With auth
            they are not used.
    """

    async def provide_db_path() -> Path:
        return db_path

    async def provide_request_max_body_size() -> int:
        return request_max_body_size

    async def provide_auth_config() -> dict | None:
        return auth_config

    async def provide_live_enabled() -> bool:
        return allow_live_endpoints

    middleware: list[Any] = [
        _SecurityHeadersMiddleware(csp=_build_csp(auth_config, allow_wasm=ui_dir is not None))
    ]
    if auth_config:
        from siftd.serve.auth import create_auth_middleware, validate_auth_config

        validate_auth_config(auth_config)  # fail loudly at boot, not per-request
        middleware.append(create_auth_middleware(auth_config))
    else:
        middleware.append(_OwnPagesOnlyMiddleware(hosts))

    if rate_limit_per_minute:
        from litestar.middleware.rate_limit import RateLimitConfig

        from siftd.serve.routes import _client_ip

        def _rate_id(request: Any) -> str:
            # Key by the real client IP (trusted-proxy XFF aware) so the limit
            # isn't collapsed to the reverse proxy's single address.
            return _client_ip(request) or "unknown"

        rate_config = RateLimitConfig(
            rate_limit=("minute", rate_limit_per_minute),
            exclude=["^/static", "^/api/v1/health$"],
            identifier_for_request=_rate_id,
        )
        middleware.append(rate_config.middleware)

    static_dir = Path(__file__).parent / "static"
    static_router = create_static_files_router(path="/static", directories=[static_dir])

    route_handlers: list[Any] = [
        index, health, stats_route, stats_economy_route, workspaces_route, workspace_detail_route,
        tag_write_route, session_queue_tag_route, tags_route,
        export_route,
        push, pull, sync_status_route, conversation_detail, conversation_list,
        conversation_related, conversation_files_route, atlas_route,
        event_detail_route, search_route,
        ui_shell, ui_auth_config, ui_folio, ui_dashboard, ui_sessions,
        ui_tags, ui_workspaces, ui_workspace_detail, ui_workspace_pin, ui_view_stub,
        ui_find, ui_meta, ui_query, ui_find_context,
        ui_tag, ui_tag_pin, ui_tags_suggest, ui_export, ui_raw_text,
        static_router,
    ]
    if allow_live_endpoints:
        route_handlers.append(ui_follow)
    if ui_dir is not None:
        from siftd.serve.ui_static import create_ui_handlers

        route_handlers = [h for h in route_handlers if h is not ui_shell]
        route_handlers.extend(create_ui_handlers(ui_dir))

    def _database_error(request, exc) -> Response:
        if _database_busy(exc):
            return _database_busy_response()
        return create_exception_response(request, exc)

    def _user_input_error(_request, exc) -> Response:
        """Honor `UserInputError.http_status` for errors raised outside `_dispatch`.

        Query params are parsed while *building* the arguments to `_dispatch`,
        so a rejected `since`/`before` is raised before that helper's own
        `except SiftdError` can see it, and `/api/v1/pull` never goes through
        Registered for `UserInputError` alone, which is a **scoping decision,
        not a principle**: `errors.py` declares `http_status` across the whole
        taxonomy as a serve contract, so widening this to `SiftdError` and
        dissolving `_dispatch`'s inline `except` into it is the coherent end
        state. That would also re-status errors that currently reach the client
        as 500s — correct per the taxonomy, but a wire change no part of #32
        needs. Tracked separately.
        """
        return Response(content={"error": str(exc)}, status_code=exc.http_status)

    def _ambiguous_prefix_error(_request, exc) -> Response:
        """Give routes that resolve outside `_dispatch` the same structured
        ambiguous-prefix body `_dispatch` returns.

        `event_detail_route` resolves through `api.events.get_event`, which
        raises `AmbiguousPrefix` (#33) without passing through `_dispatch`'s
        inline catch. Without this, it would fall to `_user_input_error` — right
        status, but a bare `{"error": ...}` that an HTTP agent can't use to pick
        a longer prefix.
        """
        return Response(content=exc.to_dict(), status_code=exc.http_status)

    # `exc` stays unannotated in both handlers: Litestar types the mapping's
    # values invariantly, so narrowing the parameter to the class it is keyed
    # by is a type error, not documentation.
    return Litestar(
        route_handlers=route_handlers,
        exception_handlers={
            sqlite3.OperationalError: _database_error,
            UserInputError: _user_input_error,
            AmbiguousPrefix: _ambiguous_prefix_error,
        },
        dependencies={
            "db_path": Provide(provide_db_path),
            "request_max_body_size": Provide(provide_request_max_body_size),
            "auth_config": Provide(provide_auth_config),
            "live_enabled": Provide(provide_live_enabled),
        },
        middleware=middleware,
        request_max_body_size=request_max_body_size,
        compression_config=CompressionConfig(backend="gzip", gzip_compress_level=1),
    )
