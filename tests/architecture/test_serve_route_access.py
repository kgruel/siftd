"""Every serve route is classed, and every data route asks the one owner door.

A route's class says whose conversations it may touch:

- ``read``: reads conversations; its owner filter comes from
  ``owner_filter(request, Access.READ, ...)``.
- ``annotate``: tags what the caller can read; ``Access.ANNOTATE`` also checks
  the tagging scope.
- ``sync``: push and pull, which move conversations to and from a device and
  are always bound to the caller's own identity (``Access.SYNC``).
- ``no-data``: needs a token but touches no conversation.
- ``no-auth``: served without a token.

The class is derived from the code, not declared beside it: ``/static`` and a
``no_auth`` opt are ``no-auth``; a door call in the handler's own body is its
``Access``; anything else is ``no-data``. ``ROUTES`` is the reviewed statement
of what each route is, and it is exact: a new route fails here until it is
added (so it must say what it is), a removed one until it is dropped.

The door only works if nothing else decides who the caller is, so the second
ratchet is that ``serve/auth.py`` alone reads ``request.user``.
"""

from __future__ import annotations

import ast
import inspect
import textwrap

import pytest

from architecture.support import SRC

pytest.importorskip("litestar")

pytestmark = pytest.mark.serve

READ, ANNOTATE, SYNC, NO_DATA, NO_AUTH = "read", "annotate", "sync", "no-data", "no-auth"

ROUTES: dict[tuple[str, str], str] = {
    # JSON API
    ("GET", "/api/v1"): NO_DATA,
    ("GET", "/api/v1/health"): NO_AUTH,
    ("GET", "/api/v1/sync/status"): NO_AUTH,
    ("GET", "/api/v1/stats"): READ,
    ("GET", "/api/v1/stats/economy"): READ,
    ("GET", "/api/v1/workspaces"): READ,
    ("GET", "/api/v1/workspaces/{id:str}"): READ,
    ("GET", "/api/v1/tags"): READ,
    ("GET", "/api/v1/export"): READ,
    ("GET", "/api/v1/conversations"): READ,
    ("GET", "/api/v1/conversations/{id:str}"): READ,
    ("GET", "/api/v1/conversations/{id:str}/related"): READ,
    ("GET", "/api/v1/conversations/{id:str}/files"): READ,
    ("GET", "/api/v1/atlas"): READ,
    ("GET", "/api/v1/events/{event_id:str}"): READ,
    ("GET", "/api/v1/search"): READ,
    ("POST", "/api/v1/tag"): ANNOTATE,
    ("POST", "/api/v1/sessions/{session_id:str}/tags"): ANNOTATE,
    ("POST", "/api/v1/push"): SYNC,
    ("GET", "/api/v1/pull"): SYNC,
    # The htmx UI, and the prebuilt UI's files (`--ui`)
    ("GET", "/"): NO_AUTH,
    ("GET", "/{path:path}"): NO_AUTH,
    ("GET", "/auth/config"): NO_AUTH,
    ("GET", "/folio"): READ,
    ("GET", "/dashboard"): READ,
    ("GET", "/view/sessions"): READ,
    ("GET", "/view/tags"): READ,
    ("GET", "/view/workspaces"): READ,
    ("GET", "/view/{name:str}"): NO_DATA,
    ("GET", "/workspace"): READ,
    ("GET", "/find"): NO_DATA,
    ("GET", "/meta"): READ,
    ("GET", "/query"): READ,
    ("GET", "/find/context"): READ,
    ("GET", "/tags/suggest"): READ,
    ("GET", "/export"): READ,
    ("GET", "/raw/{kind:str}/{target_id:str}"): READ,
    ("GET", "/follow"): READ,
    ("POST", "/tag"): ANNOTATE,
    ("POST", "/tag/pin"): ANNOTATE,
    ("POST", "/workspace/pin"): ANNOTATE,
    # Static assets, and Litestar's OpenAPI documents (route shapes, no data)
    ("GET", "/static/{file_path:path}"): NO_AUTH,
    ("HEAD", "/static/{file_path:path}"): NO_AUTH,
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

# Routes that read conversation data without the door. Shrink-only; say why.
READS_WITHOUT_THE_DOOR: dict[tuple[str, str], str] = {
    ("GET", "/follow"): "the server host's live session files, which have no owner; "
    "registered only when serve.allow_live_endpoints allows it (finding F7)",
}


def _door_classes(fn) -> set[str]:
    """The `Access` classes the handler's own body passes to `owner_filter`."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    found = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name == "owner_filter" and len(node.args) >= 2 and isinstance(node.args[1], ast.Attribute):
            found.add(node.args[1].attr.lower())
    return found


def _own_fn(handler):
    """The handler's own function: Litestar wraps a sync_to_thread one, keeping it as `.func`."""
    from litestar.utils.sync import AsyncCallable

    return handler.fn.func if isinstance(handler.fn, AsyncCallable) else handler.fn


def _served_routes(tmp_path) -> dict[tuple[str, str], set[str]]:
    from siftd.serve.app import create_app

    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "shell.html").write_text("<!doctype html>")
    derived: dict[tuple[str, str], set[str]] = {}
    for kwargs in ({}, {"ui_dir": ui}):
        app = create_app(db_path=tmp_path / "t.db", allow_live_endpoints=True, **kwargs)
        for route in app.routes:
            for handler in getattr(route, "route_handlers", []):
                fn = _own_fn(handler)
                for method in sorted(handler.http_methods - {"OPTIONS"}):
                    key = (method, route.path)
                    if route.path.startswith("/static/") or handler.opt.get("no_auth"):
                        cls = NO_AUTH
                    elif not fn.__module__.startswith("siftd."):
                        cls = NO_DATA
                    elif key in READS_WITHOUT_THE_DOOR:
                        assert not _door_classes(fn), f"{key} now asks the door; drop its exemption"
                        cls = READ
                    else:
                        classes = _door_classes(fn)
                        assert len(classes) <= 1, f"{key} asks the door as {classes}"
                        cls = classes.pop() if classes else NO_DATA
                    derived.setdefault(key, set()).add(cls)
    return derived


def test_every_route_is_in_the_table_as_its_code_says(tmp_path):
    derived = _served_routes(tmp_path)
    missing = sorted(k for k in derived if k not in ROUTES)
    stale = sorted(k for k in ROUTES if k not in derived)
    wrong = sorted(
        f"{k}: table {ROUTES[k]}, code {sorted(v)}" for k, v in derived.items() if k in ROUTES and v != {ROUTES[k]}
    )
    assert not missing, f"routes with no class in ROUTES (add them, with what they touch): {missing}"
    assert not stale, f"ROUTES entries no route serves (drop them): {stale}"
    assert not wrong, f"routes whose code disagrees with ROUTES: {wrong}"
    assert set(READS_WITHOUT_THE_DOOR) <= set(derived), "a door exemption names a route that is gone"


def test_only_the_auth_module_reads_the_caller():
    offenders = []
    for path in sorted((SRC / "serve").glob("*.py")):
        if path.name == "auth.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            reads_user = isinstance(node, ast.Attribute) and node.attr == "user"
            calls_caller = isinstance(node, ast.Call) and getattr(node.func, "id", None) == "caller"
            if reads_user or calls_caller:
                offenders.append(f"serve/{path.name}:{node.lineno}: {ast.unparse(node)}")
    assert not offenders, (
        "who the caller is, and so whose conversations they reach, is decided in "
        f"serve/auth.py (owner_filter, actor_identity, require_write): {offenders}"
    )
