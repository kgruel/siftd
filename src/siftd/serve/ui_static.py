"""Static host for the web page of ``siftd serve``.

The page is the output of the Exact app under ``ui/``. ``./dev ui`` builds it
into the package (:data:`PACKAGED`), and every release has it there; a siftd
installed from a checkout where nobody ran that has none, and says so.
``--ui DIR`` serves another build. It
is served at ``/`` beside the API, by the rule the build
itself states for any static host: the file at the request path; else, for a
path one of ``routes.json``'s routes matches, ``shell.html`` with 200; else
404, with ``shell.html`` as the body for a browser navigation so the client
draws its own not-found page.

The handlers are ``no_auth``: they serve only build
artifacts, never data, so a signed-out browser can still load the page that
signs it in. Everything they read is confined to the page's folder.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

from litestar import Request, get
from litestar.response import Response

#: Where a release has its page, and where ``./dev ui`` puts one.
PACKAGED = Path(__file__).parent / "page"
#: What a siftd without a page says for itself.
NO_PAGE = (
    "This siftd has no web page in it, only its API: it was made from a checkout in which nobody had run ./dev ui. "
    "A released siftd has the page, and --ui DIR serves one that was built elsewhere."
)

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
# its name across builds and must be revalidated. Its ETag is of what is in it,
# and not of its time or size: an installer may give every version's files one
# time, and an upgrade must reach a browser that has the last one.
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


def packaged_page() -> Path | None:
    """The page inside this siftd, None where it was installed without one."""
    return PACKAGED if (PACKAGED / "shell.html").is_file() else None


@get("/", opt={"no_auth": True}, sync_to_thread=False, include_in_schema=False)
def no_page() -> Response:
    """What stands where the page would, for whoever opens the address of a server without one."""
    return Response(content=f"{NO_PAGE}\n", media_type="text/plain", status_code=404)


def create_ui_handlers(ui_dir: Path) -> list[Any]:
    """Build the route handlers that serve ``ui_dir`` at ``/``.

    Raises ``ValueError`` when ``ui_dir`` is not a built UI, so a wrong path
    fails at startup rather than as a blank page.
    """
    root = ui_dir.resolve()
    shell = root / "shell.html"
    if not shell.is_file():
        raise ValueError(f"--ui {ui_dir} is not a built web UI (no shell.html); build it with ./dev ui")

    tags: dict[Path, tuple[tuple[int, int], str]] = {}  # each file's, and the state it was in when it was read for it

    def _tagged(path: Path) -> tuple[str, bytes | None]:
        """The ETag of a file, and what is in it where it had to be read for that."""
        stat = path.stat()  # Before the read: a build that lands between them is read again the next time.
        state = (stat.st_mtime_ns, stat.st_size)
        if (known := tags.get(path)) is not None and known[0] == state:
            return known[1], None
        content = path.read_bytes()
        # Weak: the same file goes out plain or gzipped under one name.
        tag = f'W/"{hashlib.sha256(content).hexdigest()[:32]}"'
        tags[path] = (state, tag)
        return tag, content

    def _file_response(request: Request, path: Path) -> Response:
        media_type = _MEDIA_TYPES.get(path.suffix.lower()) or (
            mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        )
        content: bytes | None = None
        if _FINGERPRINTED.search(path.name):
            headers = {"Cache-Control": "public, max-age=31536000, immutable"}
        else:
            tag, content = _tagged(path)
            headers = {"Cache-Control": "no-cache", "ETag": tag}
            if tag in (held.strip() for held in request.headers.get("if-none-match", "").split(",")):
                return Response(content=None, status_code=304, headers=headers)
        if content is None:
            content = path.read_bytes()
        return Response(content=content, media_type=media_type, headers=headers)

    def _serve(request: Request) -> Response:
        url_path = request.url.path
        rel = url_path.lstrip("/")
        if rel and not any(part.startswith(".") for part in rel.split("/")):
            candidate = (root / rel).resolve()
            # `Path.is_file` raises for a name that is too long for any disk before Python 3.14
            if candidate.is_relative_to(root) and os.path.isfile(candidate):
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
        if old := request.query_params.get("id"):  # the address of a conversation in the page of 0.17
            return Response(content=None, status_code=302, headers={"Location": f"/c/{quote(old, safe='')}"})
        return _serve(request)

    @get("/{path:path}", opt={"no_auth": True}, sync_to_thread=True, include_in_schema=False)
    def ui_static_path(request: Request, path: str) -> Response:
        del path  # the request URL is the authority; this only declares the catch-all
        return _serve(request)

    return [ui_static_root, ui_static_path]
