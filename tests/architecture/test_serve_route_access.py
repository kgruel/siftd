"""Every serve route is classed, and every data read it makes goes through the one owner door.

A route's class says whose conversations it may touch:

- ``read``: reads conversations; its owner filter comes from
  ``owner_filter(request, Access.READ, ...)``.
- ``annotate``: tags what the caller can read; ``Access.ANNOTATE`` also checks
  the tagging scope.
- ``sync``: push and pull, which move conversations to and from a device and
  are always bound to the caller's own identity (``Access.SYNC``).
- ``write``: needs the write scope (``require_write``) and reaches no
  conversation through an owner filter (queueing a tag for a live session).
- ``no-data``: needs a token but touches no conversation.
- ``no-auth``: served without a token.

The class is derived from the code, not declared beside it: ``/static`` and a
``no_auth`` opt are ``no-auth``; a door call is its ``Access``; a route with no
door call but ``require_write`` is ``write``; anything else is ``no-data``.
``ROUTES`` is the reviewed statement of what each route is, and it is exact: a
new route fails here until it is added (so it must say what it is), a removed
one until it is dropped.

A class is only as good as the reads behind it, so the scan also follows every
call a handler makes into the data layer (``DATA_MODULES``), through the serve
helpers it calls and the ``Operation``/``_dispatch`` it builds:

- a call that takes an ``owner`` must be given the door's answer (a name bound
  from ``owner_filter``, or the call itself), never a literal, a request
  parameter or nothing, and only after the door has answered;
- a call that takes a ``viewer`` (whose pins, search log and opens) must be
  given ``viewer(request, ...)``, never the owner filter;
- the door's answer may not be dropped or rebound;
- every other data call reaches data no owner filter applies to, and must be
  stated, with why, in ``UNSCOPED`` (per route) or ``NOT_CONVERSATION_DATA``
  (everywhere). Both are exact: an entry nothing calls fails as stale.

What the scan cannot see: data reached through an object (``conn.execute`` on
a connection ``open_database`` returned) rather than a named function, which
is why each ``open_database`` is itself a stated entry; and a door answer
whose value is changed in an expression before it is passed. The behaviour
tests (``tests/test_serve_auth_scopes.py``) hold what the answer must be.

The door only works if nothing else decides who the caller is, so the last
ratchet is that ``serve/auth.py`` alone reads the caller.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import textwrap
from dataclasses import dataclass, field
from types import FunctionType, ModuleType

import pytest

from architecture.support import SRC

pytest.importorskip("litestar")

pytestmark = pytest.mark.serve

READ, ANNOTATE, SYNC, WRITE, NO_DATA, NO_AUTH = "read", "annotate", "sync", "write", "no-data", "no-auth"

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
    ("POST", "/api/v1/sessions/{session_id:str}/tags"): WRITE,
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

# Where serve reaches stored data: the API layer it is built on, and in case
# that boundary ever slips, the layers beneath it.
DATA_MODULES = ("siftd.api", "siftd.storage", "siftd.peek", "siftd.ingestion", "siftd.search", "siftd.embeddings")

# Data-layer calls that reach no stored conversation, wherever a route makes
# them. Exact: an entry no route calls fails as stale.
NOT_CONVERSATION_DATA: dict[str, str] = {
    "siftd.api.dispatch.Operation": "the Operation's fn and params are checked as the call they make",
    "siftd.api.dispatch.execute": "runs an Operation, checked where it is built",
    "siftd.api.dispatch.dispatch": "runs an Operation, checked where it is built",
    "siftd.api.serve_status.record_audit_event": "appends to the audit log, under actor_identity: who did it",
    "siftd.api.search.resolve_search_mode": "which engine to use; reads the index's presence, not its rows",
    "siftd.storage.fts.sanitize_fts5_query": "string rewriting",
    "siftd.api.search.semantic_index": "which embeddings index pairs with the database: a path",
    "siftd.api.stats.invalidate_stats_cache": "drops a cache, reads nothing",
}

# Per route: the data-layer calls that take no owner filter, and why that is
# right. Shrink-only in spirit, exact in fact: a call that is not here fails,
# and so does an entry the route no longer makes.
_HEALTH = (
    "the archive's schema and migration state for a probe with no token; under auth the "
    "conversation count and size are left out (serve/routes.py health)"
)
UNSCOPED: dict[tuple[str, str], dict[str, str]] = {
    ("GET", "/"): {"siftd.api.serve_status.get_health_status": "the shell footer's archive line; "
                   "the counts only when auth is off (html_routes._shell_footer)"},
    ("GET", "/api/v1/health"): {"siftd.api.serve_status.get_health_status": _HEALTH},
    ("GET", "/api/v1/sync/status"): {
        "siftd.api.inbox.get_inbox_status": "the push inbox's counts and last push, for the sync client; "
        "no conversation content (whether a token should be needed is the owner's call)",
    },
    ("GET", "/follow"): {
        "siftd.peek.reader.find_session_file": "the host's live session files, which belong to nobody: "
        "reached only after the door answered None (auth off or a reader of all)",
        "siftd.peek.reader.read_session_detail": "as find_session_file",
    },
    ("GET", "/view/sessions"): {
        "siftd.peek.scanner.list_active_sessions": "the live zone: only when live endpoints are allowed "
        "and the door answered None (auth off or a reader of all)",
    },
    ("GET", "/view/workspaces"): {
        "siftd.api.migrations.workspace_duplicate_count": "archive-wide duplicate counts: only when the "
        "door answered None",
    },
    ("POST", "/workspace/pin"): {
        "siftd.api.migrations.workspace_duplicate_count": "as /view/workspaces, which this re-renders",
    },
    ("POST", "/api/v1/push"): {
        "siftd.api.receive.receive_database": "the merge; it records ownership under user_id, the pusher "
        "the door names for SYNC (the caller's own identity whenever auth is on)",
        "siftd.api.serve_status.record_push_log": "the push log, under the same pusher",
        "siftd.storage.sqlite.remove_database": "deletes the uploaded temporary file",
    },
    ("POST", "/api/v1/sessions/{session_id:str}/tags"): {
        "siftd.api.sessions.queue_tag": "queues a tag for a harness session id, applied when it is next "
        "ingested: write scope only, as no owner filter can apply to it",
        "siftd.api.database.open_database": "the queue's connection, for queue_tag and the audit record",
    },
}


@dataclass
class _Findings:
    doors: set[str] = field(default_factory=set)  # the Access classes the door is asked for
    writes: bool = False  # calls require_write
    unscoped: set[str] = field(default_factory=set)  # data calls that take no owner
    problems: list[str] = field(default_factory=list)

    def absorb(self, other: _Findings) -> None:
        self.doors |= other.doors
        self.writes |= other.writes
        self.unscoped |= other.unscoped
        self.problems += other.problems


def _qualname(obj: object) -> str:
    return f"{getattr(obj, '__module__', '?')}.{getattr(obj, '__qualname__', getattr(obj, '__name__', '?'))}"


def _in(module: str, packages: tuple[str, ...]) -> bool:
    return any(module == p or module.startswith(p + ".") for p in packages)


def _is_data(obj: object) -> bool:
    return callable(obj) and _in(getattr(obj, "__module__", None) or "", DATA_MODULES)


def _is_helper(obj: object) -> bool:
    """A function of serve's own (not the auth module's): scanned as part of the route that calls it."""
    return isinstance(obj, FunctionType) and _in(obj.__module__, ("siftd.serve",)) and obj.__module__ != "siftd.serve.auth"


def _auth():
    from siftd.serve import auth

    return auth


def _signature(obj: object) -> inspect.Signature | None:
    try:
        return inspect.signature(obj)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _bind(sig: inspect.Signature, call: ast.Call) -> dict[str, ast.expr] | None:
    """The call's arguments by parameter name; None when a splat hides some."""
    if any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords):
        return None
    try:
        bound = sig.bind_partial(*call.args, **{k.arg: k.value for k in call.keywords if k.arg})
    except TypeError:
        return None
    return dict(bound.arguments)


class _Scan:
    """One function body: what it asks the door, and what it reads with the answer.

    ``doors`` and ``viewers`` are names known, on entry, to hold the door's
    answer and the caller's own identity (a helper's parameters bound to them
    at its call site).
    """

    def __init__(self, fn: FunctionType, doors: frozenset[str], viewers: frozenset[str], seen: set) -> None:
        self.fn = fn
        self.tree = ast.parse(textwrap.dedent(inspect.getsource(fn))).body[0]
        self.where = fn.__qualname__
        self.doors = set(doors)
        self.door_lines: dict[str, int] = dict.fromkeys(doors, 0)
        self.viewers = set(viewers)
        self.seen = seen
        self.imports: dict[str, tuple[str, str | None]] = {}
        self.local_defs: dict[str, ast.FunctionDef] = {}
        self.out = _Findings()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                for alias in node.names:
                    self.imports[alias.asname or alias.name] = (node.module, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self.imports[alias.asname or alias.name.split(".")[0]] = (
                        alias.name if alias.asname else alias.name.split(".")[0], None,
                    )
            elif isinstance(node, ast.FunctionDef) and node is not self.tree:
                self.local_defs[node.name] = node

    # -- resolution ---------------------------------------------------------

    def resolve(self, expr: ast.expr) -> object:
        if isinstance(expr, ast.Name):
            if expr.id in self.local_defs:
                return self.local_defs[expr.id]
            if expr.id in self.imports:
                module, attr = self.imports[expr.id]
                mod = importlib.import_module(module)
                if attr is None:
                    return mod
                try:
                    return getattr(mod, attr)
                except AttributeError:
                    return importlib.import_module(f"{module}.{attr}")
            return self.fn.__globals__.get(expr.id)
        if isinstance(expr, ast.Attribute):
            base = self.resolve(expr.value)
            if isinstance(base, ModuleType):
                return getattr(base, expr.attr, None)
        return None

    def is_door(self, expr: ast.expr | None) -> bool:
        if isinstance(expr, ast.Name):
            return expr.id in self.doors
        return isinstance(expr, ast.Call) and self.resolve(expr.func) is _auth().owner_filter

    def is_viewer(self, expr: ast.expr | None) -> bool:
        if isinstance(expr, ast.Name):
            return expr.id in self.viewers
        return isinstance(expr, ast.Call) and self.resolve(expr.func) is _auth().viewer

    def problem(self, node: ast.AST, text: str) -> None:
        self.out.problems.append(f"{self.where}:{getattr(node, 'lineno', '?')}: {text}")

    # -- the scan -----------------------------------------------------------

    def run(self) -> _Findings:
        auth = _auth()
        calls = [n for n in ast.walk(self.tree) if isinstance(n, ast.Call)]
        door_calls = [c for c in calls if self.resolve(c.func) is auth.owner_filter]
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Expr) and node.value in door_calls:
                self.problem(node, "drops the door's answer")
            value = getattr(node, "value", None)
            targets = node.targets if isinstance(node, ast.Assign) else (
                [node.target] if isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) else []
            )
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            if value in door_calls and not isinstance(node, ast.AugAssign):
                for name in names:
                    self.doors.add(name)
                    self.door_lines[name] = min(self.door_lines.get(name, node.lineno), node.lineno)
            elif isinstance(value, ast.Call) and self.resolve(value.func) is auth.viewer:
                self.viewers.update(names)
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    if isinstance(t, ast.Name) and t.id in self.doors and node.value not in door_calls:
                        self.problem(node, f"rebinds the door's answer {t.id!r}")
        for call in door_calls:
            access = call.args[1] if len(call.args) > 1 else next(
                (k.value for k in call.keywords if k.arg == "access"), None,
            )
            if isinstance(access, ast.Attribute) and isinstance(self.resolve(access.value), type):
                self.out.doors.add(access.attr.lower())
            else:
                self.problem(call, f"asks the door with an access class the scan cannot read: {ast.unparse(call)}")
        nested = {id(n) for d in self.local_defs.values() for n in ast.walk(d)}
        nested |= {id(n) for lam in ast.walk(self.tree) if isinstance(lam, ast.Lambda) for n in ast.walk(lam)}
        callees = {id(c.func) for c in calls}
        for call in calls:
            target = self.resolve(call.func)
            if target is auth.require_write:
                self.out.writes = True
            elif isinstance(target, FunctionType) and target.__module__ == auth.__name__:
                continue
            elif target is not None and (sig := _signature(target)) is not None and {"fn", "params"} <= set(
                sig.parameters,
            ) and _in(getattr(target, "__module__", ""), ("siftd",)):
                self.dispatched(call, sig, id(call) in nested)
                if _is_data(target):
                    self.data_call(target, call, id(call) in nested)
            elif _is_data(target):
                self.data_call(target, call, id(call) in nested)
            elif _is_helper(target):
                self.helper(target, call)
            for i, arg in enumerate(call.args):
                obj = self.resolve(arg) if isinstance(arg, (ast.Name, ast.Attribute)) else None
                if id(arg) in callees or self.dispatch_fn(call, arg):
                    continue
                if _is_helper(obj):
                    # Handed to a runner (``to_thread(fn, *args)``, ``run_in_executor(None,
                    # fn, *args)``): the arguments after it are its own.
                    self.helper(obj, ast.Call(func=arg, args=call.args[i + 1:], keywords=[]))
                elif _is_data(obj) and inspect.isfunction(obj):
                    self.problem(call, f"hands {_qualname(obj)} to {ast.unparse(call.func)}, which the scan cannot follow")
        return self.out

    def dispatch_fn(self, call: ast.Call, arg: ast.expr) -> bool:
        target = self.resolve(call.func)
        sig = _signature(target) if target is not None else None
        bound = _bind(sig, call) if sig is not None else None
        return bool(bound) and bound.get("fn") is arg

    def data_call(self, target: object, call: ast.Call, nested: bool, given: dict[str, ast.expr] | None = None) -> None:
        name = _qualname(target)
        sig = _signature(target)
        params = set(sig.parameters) if sig is not None else set()
        if given is None:
            given = _bind(sig, call) if sig is not None else None
        if "owner" in params:
            owner = (given or {}).get("owner")
            if given is None:
                self.problem(call, f"{name}: arguments the scan cannot read, so not the door's answer as owner")
            elif not self.is_door(owner):
                shown = "nothing" if owner is None else ast.unparse(owner)
                self.problem(call, f"{name}: owner is {shown}, not the door's answer")
            elif isinstance(owner, ast.Name) and not nested and call.lineno < self.door_lines.get(owner.id, 0):
                self.problem(call, f"{name}: passes {owner.id!r} before the door has answered")
        else:
            self.out.unscoped.add(name)
        if "viewer" in params and given is not None and not self.is_viewer(given.get("viewer")):
            shown = "nothing" if given.get("viewer") is None else ast.unparse(given["viewer"])
            self.problem(call, f"{name}: viewer is {shown}, not viewer(request)")

    def dispatched(self, call: ast.Call, sig: inspect.Signature, nested: bool) -> None:
        """An Operation (or `_dispatch`) built here: its fn called with its params."""
        bound = _bind(sig, call)
        if bound is None or "fn" not in bound or "params" not in bound:
            self.problem(call, f"builds {ast.unparse(call.func)} with arguments the scan cannot read")
            return
        params = bound["params"]
        if isinstance(params, ast.Name):
            assigned = [
                n.value for n in ast.walk(self.tree)
                if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == params.id for t in n.targets)
            ]
            params = assigned[0] if len(assigned) == 1 else params
        if not isinstance(params, ast.Dict) or not all(isinstance(k, ast.Constant) for k in params.keys):
            self.problem(call, f"dispatches params the scan cannot read: {ast.unparse(bound['params'])}")
            return
        given = {k.value: v for k, v in zip(params.keys, params.values, strict=True)}  # type: ignore[union-attr]
        fn = self.resolve(bound["fn"])
        if isinstance(fn, ast.FunctionDef):
            names = {a.arg for a in (*fn.args.args, *fn.args.kwonlyargs)}
            if "owner" in names and not self.is_door(given.get("owner")):
                self.problem(call, f"dispatches {fn.name} without the door's answer as owner")
        elif _is_data(fn):
            self.data_call(fn, call, nested, given=given)
        else:
            self.problem(call, f"dispatches {ast.unparse(bound['fn'])}, which the scan cannot follow")

    def helper(self, target: FunctionType, call: ast.Call) -> None:
        """A serve helper: scanned as part of the route, its parameters carrying what the call gave them."""
        sig = _signature(target)
        given = (_bind(sig, call) if sig is not None else None) or {}
        doors = frozenset(p for p, v in given.items() if self.is_door(v))
        viewers = frozenset(p for p, v in given.items() if self.is_viewer(v))
        key = (target, doors, viewers)
        if key in self.seen:
            return
        self.seen.add(key)
        self.out.absorb(_Scan(target, doors, viewers, self.seen).run())


def _own_fn(handler):
    """The handler's own function: Litestar wraps a sync_to_thread one, keeping it as `.func`."""
    from litestar.utils.sync import AsyncCallable

    return handler.fn.func if isinstance(handler.fn, AsyncCallable) else handler.fn


def _scan(fn: FunctionType) -> _Findings:
    return _Scan(fn, frozenset(), frozenset(), set()).run()


def _class_of(found: _Findings) -> str:
    if len(found.doors) > 1:
        return f"several: {sorted(found.doors)}"
    if found.doors:
        return next(iter(found.doors))
    return WRITE if found.writes else NO_DATA


def _served_routes(tmp_path) -> dict[tuple[str, str], tuple[set[str], _Findings]]:
    from siftd.serve.app import create_app

    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "shell.html").write_text("<!doctype html>")
    derived: dict[tuple[str, str], tuple[set[str], _Findings]] = {}
    for kwargs in ({}, {"ui_dir": ui}):
        app = create_app(db_path=tmp_path / "t.db", allow_live_endpoints=True, **kwargs)
        for route in app.routes:
            for handler in getattr(route, "route_handlers", []):
                fn = _own_fn(handler)
                siftd_code = fn.__module__.startswith("siftd.")
                found = _scan(fn) if siftd_code else _Findings()
                for method in sorted(handler.http_methods - {"OPTIONS"}):
                    key = (method, route.path)
                    if route.path.startswith("/static/") or handler.opt.get("no_auth"):
                        cls = NO_AUTH
                    elif not siftd_code:
                        cls = NO_DATA
                    else:
                        cls = _class_of(found)
                    classes, merged = derived.setdefault(key, (set(), _Findings()))
                    classes.add(cls)
                    merged.absorb(found)
    return derived


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    return _served_routes(tmp_path_factory.mktemp("routes"))


def test_every_route_is_in_the_table_as_its_code_says(served):
    missing = sorted(k for k in served if k not in ROUTES)
    stale = sorted(k for k in ROUTES if k not in served)
    wrong = sorted(
        f"{k}: table {ROUTES[k]}, code {sorted(v)}" for k, (v, _) in served.items() if k in ROUTES and v != {ROUTES[k]}
    )
    assert not missing, f"routes with no class in ROUTES (add them, with what they touch): {missing}"
    assert not stale, f"ROUTES entries no route serves (drop them): {stale}"
    assert not wrong, f"routes whose code disagrees with ROUTES: {wrong}"


def test_every_data_read_takes_the_doors_answer(served):
    problems = sorted({p for _, found in served.values() for p in found.problems})
    assert not problems, "\n".join(["data reads that do not take the door's answer:", *problems])


def test_every_unscoped_data_read_is_stated(served):
    unstated, stale = [], []
    every = set()
    for key, (_, found) in sorted(served.items()):
        stated = UNSCOPED.get(key, {})
        calls = found.unscoped - set(NOT_CONVERSATION_DATA)
        every |= found.unscoped
        unstated += [f"{key}: {c}" for c in sorted(calls - set(stated))]
        stale += [f"{key}: {c}" for c in sorted(set(stated) - calls)]
    stale += [f"NOT_CONVERSATION_DATA: {c}" for c in sorted(set(NOT_CONVERSATION_DATA) - every)]
    stale += [f"UNSCOPED: {k}" for k in sorted(set(UNSCOPED) - set(served))]
    assert not unstated, "data calls no owner filter applies to, not stated in UNSCOPED (say why):\n" + "\n".join(
        unstated,
    )
    assert not stale, "stated unscoped calls nothing makes (drop them):\n" + "\n".join(stale)


def test_only_the_auth_module_reads_the_caller():
    offenders = []
    for path in sorted((SRC / "serve").glob("*.py")):
        if path.name == "auth.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if _reads_the_caller(node):
                offenders.append(f"serve/{path.name}:{node.lineno}: {ast.unparse(node)}")
    assert not offenders, (
        "who the caller is, and so whose conversations they reach, is decided in "
        f"serve/auth.py (owner_filter, viewer, actor_identity, require_write): {offenders}"
    )


def _reads_the_caller(node: ast.AST) -> bool:
    """``x.user``, ``x["user"]``, ``x.get("user")``, ``getattr(x, "user")``, or ``caller(...)``."""
    if isinstance(node, ast.Attribute) and node.attr == "user":
        return True
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value == "user":
        return True
    if not isinstance(node, ast.Call):
        return False
    name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
    if name == "caller":
        return True
    first = node.args[1] if name == "getattr" and len(node.args) > 1 else (
        node.args[0] if name == "get" and node.args else None
    )
    return isinstance(first, ast.Constant) and first.value == "user"


# The scan's own reach, on handler shapes it must see through. Never served or
# run: each is read as source, as a route is.


def _keyword_access(request, db_path):
    from siftd.api import list_conversations
    from siftd.serve.auth import Access, owner_filter

    owner = owner_filter(request, access=Access.READ)
    return list_conversations(db_path=db_path, owner=owner)


def _drops_the_answer(request, db_path, owner=None):
    from siftd.api import list_conversations
    from siftd.serve.auth import Access, owner_filter

    owner_filter(request, Access.READ, owner)
    return list_conversations(db_path=db_path, owner=owner)


def _reads_beside_the_door(request, db_path):
    from siftd.api import list_tags
    from siftd.serve.auth import Access, owner_filter, viewer

    owner = owner_filter(request, Access.READ)
    list_tags(db_path=db_path, owner=owner, viewer=viewer(request))
    return list_tags(db_path=db_path, viewer=viewer(request))


def _reads_before_the_door(request, db_path, owner=None):
    from siftd.api import list_conversations
    from siftd.serve.auth import Access, owner_filter

    rows = list_conversations(db_path=db_path, owner=owner)
    owner = owner_filter(request, Access.READ, owner)
    return rows


def _logs_under_the_filter(request, db_path, q, owner=None):
    from siftd.api.search import search_view
    from siftd.serve.auth import Access, owner_filter

    owner = owner_filter(request, Access.READ, owner)
    return search_view(q, db_path=db_path, owner=owner, viewer=owner)


def _dispatches_without_the_owner(request, db_path):
    from siftd.api import list_tags
    from siftd.serve.auth import Access, owner_filter, viewer
    from siftd.serve.routes import _dispatch

    owner = owner_filter(request, Access.READ)
    return _dispatch("/api/v1/tags", "GET", list_tags, {"db_path": db_path, "viewer": viewer(request)}, "tags", owner)


def _rebinds_the_answer(request, db_path):
    from siftd.api import list_conversations
    from siftd.serve.auth import Access, owner_filter

    owner = owner_filter(request, Access.READ)
    owner = None
    return list_conversations(db_path=db_path, owner=owner)


@pytest.mark.parametrize(
    ("handler", "flagged"),
    [
        (_keyword_access, None),
        (_drops_the_answer, "drops the door's answer"),
        (_reads_beside_the_door, "list_tags: owner is nothing"),
        (_reads_before_the_door, "before the door has answered"),
        (_logs_under_the_filter, "viewer is owner, not viewer(request)"),
        (_dispatches_without_the_owner, "list_tags: owner is nothing"),
        (_rebinds_the_answer, "rebinds the door's answer"),
    ],
)
def test_the_scan_sees_a_read_that_misses_the_door(handler, flagged):
    found = _scan(handler)
    assert found.doors == {READ}
    if flagged is None:
        assert not found.problems
    else:
        assert any(flagged in p for p in found.problems), found.problems


@pytest.mark.parametrize(
    "source",
    ['request.scope["user"]', 'request.scope.get("user")', 'getattr(request, "user")', "auth.caller(request)"],
)
def test_the_caller_check_sees_every_spelling(source):
    assert any(_reads_the_caller(node) for node in ast.walk(ast.parse(source)))
