"""Static host for a prebuilt web UI (``siftd serve --ui DIR``).

DIR is the output of the Exact app under ``ui/`` (``./dev ui`` builds it). It
is served at ``/`` in place of the built-in htmx shell, by the rule the build
itself states for any static host: the file at the request path; else, for a
path one of ``routes.json``'s routes matches, ``shell.html`` with 200; else
404, with ``shell.html`` as the body for a browser navigation so the client
draws its own not-found page.

The handlers are ``no_auth`` like the htmx shell: they serve only build
artifacts, never data, so a signed-out browser can still load the page that
signs it in. Everything they read is confined to DIR.
"""

from __future__ import annotations

import json
import mimetypes
import re
from pathlib import Path
from typing import Any

from litestar import Request, get
from litestar.response import Response

# Types `mimetypes` gets wrong or lacks on a minimal system. A module script
# served as text/plain is refused by the browser, so these are load-bearing.
_MEDIA_TYPES = {
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".css": "text/css",
    ".html": "text/html",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".woff2": "font/woff2",
    ".plan": "application/octet-stream",
    ".wasm": "application/wasm",
}

# The build fingerprints its chunks (``fragment-CCJ2nEXq.js``); those names
# never change content. Everything else (app.js, style.css, shell.html) keeps
# its name across builds and must be revalidated: its ETag is the file's own
# state, so a reload of an unchanged build reads nothing and the browser keeps
# what it compiled.
_FINGERPRINTED = re.compile(r"-[A-Za-z0-9_-]{8}\.[a-z0-9]+$")


def _route_matchers(routes_file: Path) -> list[re.Pattern[str]]:
    """Compile ``routes.json``'s patterns (``/c/:id``) to anchored regexes.

    Read per navigation rather than once at startup: the file is tiny, and a
    rebuild of the UI while the server runs must not leave stale routes.
    """
    try:
        routes = json.loads(routes_file.read_text())["routes"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    matchers = []
    for route in routes:
        pattern = route.get("pattern") if isinstance(route, dict) else None
        if not pattern or route.get("notfound"):
            continue
        parts = ["[^/]+" if part.startswith(":") else re.escape(part) for part in pattern.strip("/").split("/")]
        matchers.append(re.compile("^/" + "/".join(parts) + "/?$" if parts != [""] else "^/$"))
    return matchers


def _wants_html(request: Request) -> bool:
    return "text/html" in request.headers.get("accept", "")


def create_ui_handlers(ui_dir: Path) -> list[Any]:
    """Build the route handlers that serve ``ui_dir`` at ``/``.

    Raises ``ValueError`` when ``ui_dir`` is not a built UI, so a wrong path
    fails at startup rather than as a blank page.
    """
    root = ui_dir.resolve()
    shell = root / "shell.html"
    if not shell.is_file():
        raise ValueError(f"--ui {ui_dir} is not a built web UI (no shell.html); build it with ./dev ui")

    def _file_response(request: Request, path: Path) -> Response:
        media_type = _MEDIA_TYPES.get(path.suffix.lower()) or (
            mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        )
        if _FINGERPRINTED.search(path.name):
            headers = {"Cache-Control": "public, max-age=31536000, immutable"}
        else:
            state = path.stat()  # Before the read: a build that lands between them is named by the older state.
            # Weak: the same file goes out plain or gzipped under one name.
            tag = f'W/"{state.st_mtime_ns:x}-{state.st_size:x}"'
            headers = {"Cache-Control": "no-cache", "ETag": tag}
            if tag in (held.strip() for held in request.headers.get("if-none-match", "").split(",")):
                return Response(content=None, status_code=304, headers=headers)
        return Response(content=path.read_bytes(), media_type=media_type, headers=headers)

    def _serve(request: Request) -> Response:
        url_path = request.url.path
        rel = url_path.lstrip("/")
        if rel and not any(part.startswith(".") for part in rel.split("/")):
            candidate = (root / rel).resolve()
            if candidate.is_relative_to(root) and candidate.is_file():
                return _file_response(request, candidate)

        if any(m.match(url_path) for m in _route_matchers(root / "routes.json")):
            return _file_response(request, shell)

        if _wants_html(request) and not url_path.startswith("/api/"):
            return Response(
                content=shell.read_bytes(),
                media_type="text/html",
                status_code=404,
                headers={"Cache-Control": "no-cache"},
            )
        return Response(content={"error": "not found"}, status_code=404)

    @get("/", opt={"no_auth": True}, sync_to_thread=True, include_in_schema=False)
    def ui_static_root(request: Request) -> Response:
        return _serve(request)

    @get("/{path:path}", opt={"no_auth": True}, sync_to_thread=True, include_in_schema=False)
    def ui_static_path(request: Request, path: str) -> Response:
        del path  # the request URL is the authority; this only declares the catch-all
        return _serve(request)

    return [ui_static_root, ui_static_path]
