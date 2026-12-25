"""Route-table authorization ratchet for rebuilt ``siftd serve``.

Locks the exact ``/api/v1/*`` routes (the Sieve data routes, projects, health, erasing,
push and pull), ``/auth/config``, ``/static/*``, and Sieve ``ui_static`` routes, verifying
every data route calls ``owner_filter`` with the expected ``Access`` class.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from pathlib import Path

from litestar.utils.sync import AsyncCallable

from siftd.serve.app import create_app

READ, ANNOTATE, PROJECT, ERASE, SYNC = "read", "annotate", "project", "erase", "sync"
NO_AUTH, NO_DATA = "no-auth", "no-data"

EXPECTED_ROUTES: dict[tuple[str, str], str] = {
    ("GET", "/auth/config"): NO_AUTH,
    ("GET", "/api/v1/health"): NO_AUTH,
    ("GET", "/api/v1/conversations"): READ,
    ("GET", "/api/v1/conversations/{id:str}"): READ,
    ("GET", "/api/v1/conversations/{id:str}/related"): READ,
    ("GET", "/api/v1/conversations/{id:str}/files"): READ,
    ("GET", "/api/v1/events/{event_id:str}"): READ,
    ("GET", "/api/v1/search"): READ,
    ("GET", "/api/v1/stats"): READ,
    ("GET", "/api/v1/stats/economy"): READ,
    ("GET", "/api/v1/atlas"): READ,
    ("GET", "/api/v1/live"): READ,
    ("GET", "/api/v1/live/{id:str}"): READ,
    ("GET", "/api/v1/tags"): READ,
    ("GET", "/api/v1/workspaces"): READ,
    ("GET", "/api/v1/workspaces/{id:str}"): READ,
    ("POST", "/api/v1/tag"): ANNOTATE,
    ("GET", "/api/v1/projects"): READ,
    # Which project the caller's own conversations are in: nobody says it for another
    ("POST", "/api/v1/projects/conversations"): PROJECT,
    ("POST", "/api/v1/projects/places"): PROJECT,
    ("POST", "/api/v1/projects/tags"): PROJECT,
    # Its owner may, and an admin
    ("GET", "/api/v1/conversations/{id:str}/erase"): ERASE,
    ("POST", "/api/v1/conversations/{id:str}/erase"): ERASE,
    # Who one is here and what one may do, also for who may not read
    ("GET", "/api/v1/me"): SYNC,
    # Push and pull: the caller's own store, and no other
    ("GET", "/api/v1/sync/status"): NO_AUTH,
    ("GET", "/api/v1/sync/devices"): SYNC,
    ("GET", "/api/v1/sync/devices/{name:str}"): SYNC,
    ("POST", "/api/v1/sync/devices/{name:str}"): SYNC,
    ("POST", "/api/v1/sync/devices/{name:str}/lacking"): SYNC,
    ("GET", "/api/v1/sync/chunks/{sha256:str}"): SYNC,
    ("PUT", "/api/v1/sync/chunks/{sha256:str}"): SYNC,
    # Static assets (oidc.js) and prebuilt Sieve UI
    ("GET", "/static/{file_path:path}"): NO_AUTH,
    ("HEAD", "/static/{file_path:path}"): NO_AUTH,
    ("GET", "/"): NO_AUTH,
    ("GET", "/{path:path}"): NO_AUTH,
    # Litestar OpenAPI schema docs (metadata only, no conversation data)
    ("GET", "/schema"): NO_DATA,
    ("GET", "/schema/{path:str}"): NO_DATA,
    ("GET", "/schema/elements"): NO_DATA,
    ("GET", "/schema/oauth2-redirect.html"): NO_DATA,
    ("GET", "/schema/openapi.json"): NO_DATA,
    ("GET", "/schema/openapi.yaml"): NO_DATA,
    ("GET", "/schema/openapi.yml"): NO_DATA,
    ("GET", "/schema/rapidoc"): NO_DATA,
    ("GET", "/schema/redoc"): NO_DATA,
    ("GET", "/schema/swagger"): NO_DATA,
}


def _own_fn(handler):
    return handler.fn.func if isinstance(handler.fn, AsyncCallable) else handler.fn


def _owner_filter_access_classes(fn) -> set[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func_name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
        if func_name != "owner_filter":
            continue
        access = (
            node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords if k.arg == "access"), None)
        )
        if isinstance(access, ast.Attribute):
            found.add(access.attr.lower())
        else:
            found.add("unreadable")
    return found


def test_serve_route_table_and_owner_door(tmp_path: Path) -> None:
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "shell.html").write_text("<!doctype html>")
    app = create_app(index_path=tmp_path / "index.db", ui_dir=ui)

    derived: dict[tuple[str, str], str] = {}
    for route in app.routes:
        for handler in getattr(route, "route_handlers", []):
            fn = _own_fn(handler)
            for method in sorted(handler.http_methods - {"OPTIONS"}):
                key = (method, route.path)
                if route.path.startswith("/static/") or handler.opt.get("no_auth"):
                    cls = NO_AUTH
                elif not fn.__module__.startswith("siftd."):
                    cls = NO_DATA
                else:
                    doors = _owner_filter_access_classes(fn)
                    assert len(doors) == 1, f"{key} must call owner_filter with one Access class, got {doors}"
                    cls = next(iter(doors))
                derived[key] = cls

    missing = sorted(set(derived) - set(EXPECTED_ROUTES))
    stale = sorted(set(EXPECTED_ROUTES) - set(derived))
    wrong = sorted(
        f"{k}: expected {EXPECTED_ROUTES[k]}, got {derived[k]}"
        for k in set(derived) & set(EXPECTED_ROUTES)
        if derived[k] != EXPECTED_ROUTES[k]
    )
    assert not missing, f"unreviewed routes: {missing}"
    assert not stale, f"stale entries in EXPECTED_ROUTES: {stale}"
    assert not wrong, f"route access mismatches: {wrong}"
