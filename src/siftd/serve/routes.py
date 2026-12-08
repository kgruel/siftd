"""Route handlers for siftd serve."""

from __future__ import annotations

import asyncio
import logging
import shutil
import sqlite3
import tempfile
from collections.abc import Callable
from contextvars import copy_context
from pathlib import Path
from typing import Any

from litestar import Request, get, post
from litestar.background_tasks import BackgroundTask
from litestar.params import Parameter
from litestar.response import File, Response

from siftd.api import remove_database
from siftd.serve.auth import ANONYMOUS, Access, actor_identity, owner_filter, require_write, viewer

log = logging.getLogger(__name__)


def _date_param(value: str | None, name: str) -> str | None:
    """Parse one `since`/`before` query param into a comparable bound.

    argparse is where the CLI does this, via `date_arg`. serve had no
    equivalent, so every date param went into `started_at >= ?` exactly as
    typed — and the filter is a string comparison, so it neither matched nor
    complained. `since=lastweek` simply returned nothing, and `since=2024-01`
    (a value `parse_date` rejects) silently matched the whole of January.

    siftd's own clients always send an already-parsed value, which is why this
    stayed invisible: `date_arg` ran first, and `parse_date` accepts its own
    output. Any other client got the vacuous filter.

    Most callers want `_date_bounds`, which does the pair.
    """
    # `is not None` is not enough: a handler called directly rather than
    # through Litestar's binding — which several tests do — still holds the
    # unbound `Parameter(...)` sentinel here. Only a real query string is a
    # date; anything else passes through as the caller's own business.
    if not isinstance(value, str):
        return value
    from siftd.dateparse import parse_date
    from siftd.errors import UserInputError

    try:
        return parse_date(value)
    except ValueError as e:
        raise UserInputError(f"invalid {name}: {e}") from e


def _date_bounds(
    since: str | None, before: str | None,
) -> tuple[str | None, str | None]:
    """Parse both date params at once, for rebinding at the top of a handler.

    The pair is what a handler actually has, and taking it as a pair is what
    keeps the two from drifting: a per-param call also hand-writes the param's
    own name for the error message, so a transposed pair reports the wrong
    field and nothing catches it. It also means a route that grows a date
    filter has one thing to remember rather than two.
    """
    return _date_param(since, "since"), _date_param(before, "before")


def _client_ip(request: Request) -> str | None:
    """Resolve the real client IP, honoring X-Forwarded-For only from trusted proxies.

    Behind a reverse proxy (Caddy), ``request.client.host`` is the proxy's
    address, so provenance records lose the real client. When the immediate
    peer is in the configured ``serve.trusted_proxies`` list, trust the
    left-most ``X-Forwarded-For`` entry; otherwise fall back to the peer. With
    no configuration, no XFF is trusted (a client could otherwise spoof it).
    See finding F8b.
    """
    peer = getattr(getattr(request, "client", None), "host", None)
    try:
        from siftd.config import get_config

        trusted = get_config("serve.trusted_proxies")
    except Exception:
        trusted = None
    if peer and trusted:
        trusted_set = {p.strip() for p in str(trusted).split(",") if p.strip()}
        if peer in trusted_set:
            xff = request.headers.get("x-forwarded-for")
            if xff:
                return xff.split(",")[0].strip()
    return peer


def _not_found_message(path: str) -> str:
    """Entity-specific 404 message derived from the dispatch path.

    Explicit map rather than singularizing the path segment — the existing
    conversation-detail body (``"conversation not found"``) is contract-pinned
    by tests, so we preserve it exactly and extend per entity.
    """
    if "/workspaces" in path:
        return "workspace not found"
    return "conversation not found"


def _database_busy(exc: Exception) -> bool:
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    # Extended SQLite result codes carry the primary code in the low byte.
    code = getattr(exc, "sqlite_errorcode", None)
    if code is None:
        return str(exc).lower() in {"database is locked", "database table is locked"}
    return code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _database_busy_response() -> Response:
    return Response(
        content={"error": "database is locked", "error_type": "database_locked"},
        status_code=503,
        headers={"Retry-After": "5"},
    )


def _dispatch(
    path: str, method: str, fn: Callable, params: dict[str, Any],
    render_method: str, db: Path,
    render_context: dict | None = None,
    *,
    fidelity: Any | None = None,
    host_sessions: bool = False,
) -> Any:
    """Build an Operation and dispatch it through the format protocol.

    Shared helper for simple routes: extract params → execute → render.
    Uses serve_fmt (serialization layer) so the JSON wire contract is
    owned by serialization/; html_routes deliberately uses output/ for
    fragment rendering.

    ``host_sessions`` lets the caveat producers read the server host's live
    session files (``ProducerContext.host_sessions``); off unless the route
    says the caller may see them.

    Catches exceptions and returns a structured JSON error response
    instead of letting raw tracebacks propagate as 500 errors.
    """
    import logging

    from painted import Fidelity

    from siftd.api import SchemaUpgradeRequiredError
    from siftd.api.conversations import AmbiguousPrefix
    from siftd.api.dispatch import Operation, execute, render
    from siftd.api.op_spec import spec_for_path
    from siftd.errors import SiftdError
    from siftd.serialization import serve_fmt

    try:
        op = Operation(
            path=path, method=method, fn=fn, params=params,
            render_method=render_method, fidelity=fidelity or Fidelity(), db=db,
            render_context=render_context or {},
        )
        result = execute(op)
        # Per-entity detail Operations declare not_found_on_none in their OpSpec
        # (conversations/{id}, workspaces/{id}). A None result means "no such
        # entity" → 404. List/aggregate Operations leave the flag False so an
        # empty result renders as a normal 200.
        spec = spec_for_path(path, method)
        if spec is not None and spec.not_found_on_none and result is None:
            return Response(
                content={"error": _not_found_message(path)}, status_code=404,
            )

        # Run caveat producers (stale-embeddings/truncation/ambiguity warnings)
        # so the serve envelope carries them, like `siftd query/search --json`.
        # Without this the HTTP API silently drops every caveat for agents.
        # Caveats are advisory enrichment: a producer failure must never fail
        # the request, so this is best-effort and logged, not fatal.
        findings: list = []
        try:
            from siftd.api.caveats import ProducerContext, run_producers
            from siftd.paths import db_path as default_db_path

            ctx = ProducerContext(
                db_path=params.get("db_path") or db or default_db_path(), host_sessions=host_sessions,
            )
            try:
                findings = run_producers(op, result, ctx)
            finally:
                ctx.close()
        except Exception:
            logging.getLogger("siftd.serve").exception("caveat producers failed on %s %s", method, path)
            findings = []

        rendered = render(result, op, fmt=serve_fmt)
        if findings and isinstance(rendered, dict) and "caveats" not in rendered:
            rendered["caveats"] = serve_fmt.serialize_caveats(findings)
        return rendered
    except ImportError as e:
        if "siftd.embeddings" in str(e) or "fastembed" in str(e):
            return Response(content={"error": str(e)}, status_code=501)
        logging.getLogger("siftd.serve").exception("dispatch import error on %s %s", method, path)
        return Response(content={"error": f"{path} failed"}, status_code=500)
    except FileNotFoundError:
        # str(e) is "Database not found: <abs path>" — don't leak the path (F8a).
        logging.getLogger("siftd.serve").warning(
            "dispatch file-not-found on %s %s", method, path,
        )
        return Response(content={"error": "resource not found"}, status_code=404)
    except AmbiguousPrefix as e:
        # Must precede the `except SiftdError` backstop below, which would
        # otherwise flatten this to a bare {"error": str(e)}. (Not the
        # ValueError branch — AmbiguousPrefix is a UserInputError, not a
        # ValueError.) The same catch is why app.py's handler cannot simply
        # subsume this one: nothing raised inside _dispatch reaches it.
        return Response(content=e.to_dict(), status_code=e.http_status)
    except (ValueError, KeyError) as e:
        return Response(content={"error": str(e)}, status_code=400)
    except SchemaUpgradeRequiredError:
        # Its message embeds the server's absolute database path (correct for
        # the CLI, whose operator owns the filesystem) — never disclose that on
        # the wire. Mirrors the FileNotFoundError handler above; the full
        # message goes to the server log.
        logging.getLogger("siftd.serve").exception(
            "dispatch schema-upgrade-required on %s %s", method, path,
        )
        return Response(
            content={"error": "server database schema requires upgrade"},
            status_code=503,
        )
    except SiftdError as e:
        # Taxonomy backstop: user-input errors (the AnchorError family,
        # QueryError — AmbiguousPrefix is caught above for its richer
        # structured body) and embeddings/state-drift errors
        # (EmbeddingsNotAvailable → 501, EmbeddingConfigError/
        # IncrementalCompatError/IndexCompatError → 503) carry their wire
        # status on the class, so serve maps them without importing
        # siftd.embeddings (tests/architecture/test_imports.py).
        return Response(content={"error": e.wire_message}, status_code=e.http_status)
    except Exception as exc:
        if _database_busy(exc):
            return _database_busy_response()
        logging.getLogger("siftd.serve").exception("dispatch error on %s %s", method, path)
        return Response(
            content={"error": f"{path} failed"},
            status_code=500,
        )


def _fidelity_from_visible(visible: str | None, *, depth: int = 1):
    """Build a Fidelity from a ``?visible=`` query param (comma-separated tags).

    The general client-facing mechanism for requesting result enrichments: a
    consumer asks for ``?visible=activity,facets`` and the listed tags land in
    ``Fidelity.visible``, which the API fns gate their optional (and possibly
    expensive) enrichment queries on. ``"text"`` is always present so the base
    payload is unaffected; unknown tags are harmless (a fn that doesn't honor a
    tag simply ignores it).
    """
    from painted import Fidelity

    tags = {"text"}
    if visible:
        tags |= {t.strip() for t in visible.split(",") if t.strip()}
    return Fidelity(depth=depth, visible=frozenset(tags))


@get("/api/v1", sync_to_thread=False)
def index() -> dict:
    """API index — list available endpoints."""
    return {
        "service": "siftd",
        "endpoints": [
            {"method": "GET", "path": "/api/v1/health", "description": "Health check and DB status"},
            {"method": "POST", "path": "/api/v1/push", "description": "Push a database slice"},
            {"method": "GET", "path": "/api/v1/pull", "description": "Pull a filtered database slice"},
            {"method": "GET", "path": "/api/v1/conversations", "description": "List conversations"},
            {"method": "GET", "path": "/api/v1/conversations/{id}", "description": "Get conversation detail"},
            {"method": "GET", "path": "/api/v1/search", "description": "Semantic + FTS search"},
            {"method": "GET", "path": "/api/v1/stats", "description": "Database statistics"},
            {"method": "GET", "path": "/api/v1/stats/economy", "description": "Token and cost economy, cache dividend, tool errors"},
            {"method": "GET", "path": "/api/v1/workspaces", "description": "List workspaces"},
            {"method": "GET", "path": "/api/v1/workspaces/{id}", "description": "Workspace detail by ULID"},
            {"method": "GET", "path": "/api/v1/tags", "description": "List tags with counts"},
            {"method": "GET", "path": "/api/v1/export", "description": "Export full conversations"},
            {"method": "POST", "path": "/api/v1/tag", "description": "Apply, remove, rename, or delete tags"},
            {"method": "POST", "path": "/api/v1/sessions/{id}/tags", "description": "Queue a pending tag for a live session"},
            {"method": "GET", "path": "/api/v1/events/{id}", "description": "Get a single event by ID"},
            {"method": "GET", "path": "/api/v1/atlas", "description": "Every conversation on one sheet by meaning, its places named"},
            {"method": "GET", "path": "/api/v1/conversations/{id}/related", "description": "A conversation's nearest neighbours by meaning"},
            {"method": "GET", "path": "/api/v1/conversations/{id}/files", "description": "The files a conversation touched, and who else touched them"},
        ],
    }


@get("/api/v1/health", opt={"no_auth": True}, sync_to_thread=True)
def health(db_path: Path, auth_config: dict | None = None) -> dict:
    """Health check — returns DB status.

    Served without a token, so on a server with auth it leaves out the
    archive's conversation count and size: those describe every owner's
    conversations (the shell's footer drops them under auth for the same
    reason). Without auth the answer is unchanged.
    """
    from siftd.api import get_health_status
    from siftd.serialization import serialize_health_status

    body = serialize_health_status(get_health_status(db_path))
    if auth_config:
        body.pop("conversations", None)
        body.pop("db_size_bytes", None)
    return body


@get("/api/v1/stats", sync_to_thread=True)
def stats_route(request: Request, db_path: Path) -> dict | Response:
    """Return database statistics, read through the process-local per-owner cache."""
    from siftd.api.stats import get_cached_stats

    owner = owner_filter(request, Access.READ)

    def stats_read(owner: str | None = None):
        return get_cached_stats(db_path, owner=owner)

    # ``owner`` rides the params like every other route's, so the caveat
    # channel's owner guard (api/caveats.py run_producers) sees it.
    return _dispatch("/api/v1/stats", "GET", stats_read, {"owner": owner}, "stats", db_path)


@get("/api/v1/stats/economy", sync_to_thread=True)
def stats_economy_route(
    request: Request,
    db_path: Path,
    model: str | None = Parameter(query="model", default=None),
    workspace_id: str | None = Parameter(query="workspace_id", default=None),
) -> dict | Response:
    """The usage economy: tokens and cost by class, cache dividend, tool errors, rhythm.

    ``model`` scopes to one canonical model name (as ``/api/v1/stats`` lists
    them) and ``workspace_id`` to one workspace's ULID; both optional. Owner-scoped
    like every other read, and read through the same per-owner cache as stats.
    """
    from siftd.api.stats import get_cached_economy

    owner = owner_filter(request, Access.READ)
    return _dispatch(
        "/api/v1/stats/economy", "GET", get_cached_economy,
        {"db_path": db_path, "owner": owner,
         "model_name": model if isinstance(model, str) and model else None,
         "workspace_id": workspace_id if isinstance(workspace_id, str) and workspace_id else None},
        "economy", db_path,
    )


@get("/api/v1/workspaces", sync_to_thread=True)
def workspaces_route(
    request: Request,
    db_path: Path,
    n: int = Parameter(query="n", default=10000),
) -> dict | Response:
    """List workspaces with conversation counts."""
    from siftd.api.stats import list_workspaces

    owner = owner_filter(request, Access.READ)
    return _dispatch(
        "/api/v1/workspaces", "GET", list_workspaces,
        {"db_path": db_path, "n": n, "owner": owner, "viewer": viewer(request)},
        "workspaces", db_path,
    )


@get("/api/v1/workspaces/{id:str}", sync_to_thread=True)
def workspace_detail_route(
    request: Request,
    db_path: Path,
    id: str,
) -> dict | Response:
    """Detail for one workspace, addressed by its ULID (workspaces.id).

    Mirrors /api/v1/conversations/{id}: the master list is /api/v1/workspaces,
    this is the per-entity detail (stat grid + by-model mix + recent sessions).
    404 when no workspace has that id. Owner-scoped through the owner filter.

    Routed through ``_dispatch`` (like the sibling detail/list routes) so it
    shares the structured-error envelope and caveat-channel plumbing; the 404
    comes from the OpSpec ``not_found_on_none`` flag.
    """
    from siftd.api.stats import workspace_detail

    owner = owner_filter(request, Access.READ)
    fidelity = _fidelity_from_visible(None, depth=2)
    return _dispatch(
        "/api/v1/workspaces/{id}", "GET", workspace_detail,
        {"workspace_id": id, "fidelity": fidelity, "db_path": db_path,
         "owner": owner},
        "workspace_detail", db_path,
        fidelity=fidelity,
    )


@get("/api/v1/tags", sync_to_thread=True)
def tags_route(
    request: Request,
    db_path: Path,
    since: str | None = Parameter(query="since", default=None),
    before: str | None = Parameter(query="before", default=None),
    visible: str | None = Parameter(query="visible", default=None),
) -> dict | Response:
    """List tags with usage counts.

    ``?visible=activity`` enriches each tag with a per-week activity sparkline
    (see :func:`siftd.api.tags.list_tags`); omitted, the enrichment query is
    skipped.
    """
    since, before = _date_bounds(since, before)
    from siftd.api.tags import list_tags

    owner = owner_filter(request, Access.READ)
    fidelity = _fidelity_from_visible(visible)
    return _dispatch(
        "/api/v1/tags", "GET", list_tags,
        {"db_path": db_path, "since": since, "before": before, "owner": owner,
         "viewer": viewer(request), "fidelity": fidelity},
        "tags", db_path, fidelity=fidelity,
    )


@post("/api/v1/tag", status_code=200)
async def tag_write_route(request: Request, db_path: Path) -> dict | Response:
    """Apply, remove, rename, or delete tags.

    Request body (JSON):
      action: "apply" | "remove" | "rename" | "delete"
      tags: list[str]              — tag names (apply/remove)
      entity_type: str             — "conversation" (default), "workspace", "tool_call"
      entity_id: str               — target entity ID (apply/remove)
      last: int                    — apply/remove to N most recent (alternative to entity_id)
      old_name: str, new_name: str — for rename
      tag_name: str                — for delete
    """
    from litestar.exceptions import PermissionDeniedException

    from siftd.api import record_audit_event
    from siftd.api.tags import apply_tags, delete_tag_safe, rename_tag_safe
    from siftd.serialization.tags import (
        serialize_apply_result,
        serialize_delete_result,
        serialize_rename_result,
    )

    owner = owner_filter(request, Access.ANNOTATE)

    import json as json_mod

    try:
        body = json_mod.loads(await request.body())
    except (json_mod.JSONDecodeError, ValueError):
        return Response(content={"error": "invalid JSON body"}, status_code=400)
    if not isinstance(body, dict):
        return Response(content={"error": "request body must be a JSON object"}, status_code=400)

    action = body.get("action", "apply")
    audit_target: str | None = None
    audit_detail: str | None = None
    try:
        if action == "rename":
            old_name = str(body.get("old_name") or "")
            new_name = str(body.get("new_name") or "")
            result = rename_tag_safe(
                db_path=db_path, old_name=old_name, new_name=new_name, owner=owner,
            )
            payload = serialize_rename_result(result)
            audit_target, audit_detail = old_name, f"-> {new_name}"
        elif action == "delete":
            tag_name = str(body.get("tag_name") or "")
            result = delete_tag_safe(db_path=db_path, tag_name=tag_name, owner=owner)
            payload = serialize_delete_result(result)
            audit_target = tag_name
        else:
            tag_list = [str(t) for t in body.get("tags", [])]
            result = apply_tags(
                db_path=db_path,
                tags=tag_list,
                entity_type=str(body.get("entity_type", "conversation")),
                entity_id=body.get("entity_id"),
                last=body.get("last"),
                owner=owner,
                remove=action == "remove",
            )
            payload = serialize_apply_result(result)
            audit_target = (
                str(body.get("entity_id"))
                if body.get("entity_id") is not None
                else (f"last:{body.get('last')}" if body.get("last") is not None else None)
            )
            audit_detail = ",".join(tag_list) or None
    except PermissionError as e:
        raise PermissionDeniedException(str(e)) from e
    except ValueError as e:
        # Domain validation messages are safe to surface (no internal paths).
        return Response(content={"error": str(e)}, status_code=400)
    except FileNotFoundError as e:
        # apply_tags/rename/delete overload FileNotFoundError for both a missing
        # db file AND safe, contract-pinned domain messages ("no matching
        # entities found", "Tag not found: <name>"). The db-file branch is
        # unreachable once F9 pre-creates the team DB, and the domain messages
        # carry no path — so surface str(e) here rather than genericizing it
        # (which would mask those two legitimate messages). See report note.
        return Response(content={"error": str(e)}, status_code=404)

    record_audit_event(
        db_path=db_path,
        actor=actor_identity(request),
        action=f"tag.{action}",
        target_type=str(body.get("entity_type", "conversation"))
        if action in ("apply", "remove")
        else "tag",
        target=audit_target,
        detail=audit_detail,
        source_ip=_client_ip(request),
    )

    # Drop cached stats so the next read reflects the tag change.
    from siftd.api.stats import invalidate_stats_cache

    invalidate_stats_cache(db_path)
    return payload


@get("/api/v1/events/{event_id:str}", sync_to_thread=True)
def event_detail_route(
    request: Request, event_id: str, db_path: Path,
    neighbors: bool = Parameter(query="neighbors", default=False),
) -> dict | Response:
    """Return a single event by ID."""
    from siftd.api.events import get_event
    from siftd.serialization.events import serialize_event_detail

    # Scope to the authenticated identity like every other read route — the
    # auth middleware only authenticates, it does not scope reads. A
    # cross-owner event resolves to None below and surfaces as 404 (not 403),
    # so existence isn't leaked across tenants.
    owner = owner_filter(request, Access.READ)

    try:
        detail = get_event(
            event_id, db_path=db_path, include_neighbors=neighbors, owner=owner,
        )
    except FileNotFoundError:
        # Don't leak the absolute server path in the error body (F8a).
        log.warning("event detail: database not found at %s", db_path)
        return Response(content={"error": "database not found"}, status_code=404)
    if detail is None:
        return Response(content={"error": "event not found"}, status_code=404)
    return serialize_event_detail(detail)


@post("/api/v1/sessions/{session_id:str}/tags", status_code=200)
async def session_queue_tag_route(
    request: Request, session_id: str, db_path: Path,
) -> dict | Response:
    """Queue a pending tag against a live session.

    Request body (JSON):
      tags: list[str]              — required
      entity_type: str             — "conversation" (default), "exchange",
                                     "prompt", "response", "tool_call"
      exchange_index: int | null   — 1-based; mutually exclusive with last_marker
      last_marker: str | null      — "last_prompt" | "last_response" |
                                     "last_exchange" | "last_tool_call"

    Returns: {"queued": [...], "duplicate": [...]}.
    """
    from litestar.exceptions import PermissionDeniedException

    from siftd.api import open_database, record_audit_event
    from siftd.api.sessions import queue_tag as _queue_tag
    # Write, not annotate. A queued tag names a harness session id, not a
    # conversation the caller can read, and is stored with no owner; the drain
    # (ingest, `siftd doctor fix --pending-tags`) applies it to whichever
    # conversation that session is, anyone's. Until queued tags are bound to
    # the caller this stays with the scope that may push.
    require_write(request)

    import json as json_mod

    try:
        body = json_mod.loads(await request.body())
    except (json_mod.JSONDecodeError, ValueError):
        return Response(content={"error": "invalid JSON body"}, status_code=400)
    if not isinstance(body, dict):
        return Response(content={"error": "request body must be a JSON object"}, status_code=400)

    tag_names = body.get("tags") or []
    if not tag_names or not isinstance(tag_names, list):
        return Response(content={"error": "tags must be a non-empty list"}, status_code=400)

    entity_type = str(body.get("entity_type") or "conversation")
    exchange_index_raw = body.get("exchange_index")
    last_marker = body.get("last_marker")
    last_marker = str(last_marker) if last_marker is not None else None

    try:
        exchange_index = int(exchange_index_raw) if exchange_index_raw is not None else None
    except (TypeError, ValueError):
        return Response(content={"error": "exchange_index must be an integer"}, status_code=400)

    if not db_path.exists():
        # Don't leak the absolute server path in the error body (F8a).
        log.warning("session queue tag: database not found at %s", db_path)
        return Response(content={"error": "database not found"}, status_code=404)
    conn = open_database(db_path)

    try:
        queued: list[str] = []
        duplicate: list[str] = []
        try:
            for name in tag_names:
                result = _queue_tag(
                    conn, session_id, str(name),
                    entity_type=entity_type,
                    exchange_index=exchange_index,
                    last_marker=last_marker,
                    commit=False,
                )
                if result:
                    queued.append(str(name))
                else:
                    duplicate.append(str(name))
        except ValueError as e:
            return Response(content={"error": str(e)}, status_code=400)
        except PermissionError as e:
            raise PermissionDeniedException(str(e)) from e

        conn.commit()
    finally:
        conn.close()

    record_audit_event(
        db_path=db_path,
        actor=actor_identity(request),
        action="session.queue_tag",
        target_type="session",
        target=session_id,
        detail=",".join(str(n) for n in tag_names) or None,
        source_ip=_client_ip(request),
    )

    return {"queued": queued, "duplicate": duplicate}


@get("/api/v1/export", sync_to_thread=True)
def export_route(
    request: Request,
    db_path: Path,
    id: list[str] | None = Parameter(query="id", default=None),
    workspace: str | None = Parameter(query="workspace", default=None),
    since: str | None = Parameter(query="since", default=None),
    before: str | None = Parameter(query="before", default=None),
    search: str | None = Parameter(query="search", default=None),
    tag: list[str] | None = Parameter(query="tag", default=None),
    no_tag: list[str] | None = Parameter(query="no_tag", default=None),
    tag_kind: list[str] | None = Parameter(query="tag_kind", default=None),
    n: int = Parameter(query="n", default=0),
    last: int | None = Parameter(query="last", default=None),
    owner: str | None = Parameter(query="owner", default=None),
    # Format-aware path (added in Phase C of the wire-form dissolution).
    # When `format` is set, dispatch through `export_document` and return
    # the rendered ExportArtifact. When absent, retain legacy behavior
    # (return conversation list — backward compat for any external clients).
    format: str | None = Parameter(query="format", default=None),
    view: str = Parameter(query="view", default="conversations"),
    no_header: bool = Parameter(query="no_header", default=False),
    include_thinking: bool = Parameter(query="include_thinking", default=False),
    include_tool_content: bool = Parameter(query="include_tool_content", default=False),
) -> dict | Response:
    """Export full conversation data.

    Two shapes depending on the ``format`` query param:

    - ``format`` set to ``"md"`` or ``"json"``: route dispatches through
      :func:`siftd.api.export.export_document` and returns the rendered
      ``ExportArtifact`` as ``{content, media_type, filename, count}``.
      This is the path the CLI's ``siftd export`` delegation uses.
    - ``format`` absent: legacy behavior — returns
      ``{"conversations": [...]}`` of full conversation dicts.
    """
    since, before = _date_bounds(since, before)
    from painted import Fidelity

    opener = viewer(request, owner)
    owner = owner_filter(request, Access.READ, owner)

    if format is not None:
        from siftd.api.export import export_document

        if format not in ("md", "json"):
            return Response(
                content={"error": f"format must be 'md' or 'json', got {format!r}"},
                status_code=400,
            )
        visible: set[str] = {"text"}
        if include_thinking:
            visible.add("thinking")
        if include_tool_content:
            visible.add("tools")
        fidelity = Fidelity(depth=3, visible=frozenset(visible))
        return _dispatch(
            "/api/v1/export", "GET", export_document,
            {"format": format, "fidelity": fidelity, "no_header": no_header,
             "id": id, "last": last, "n": n,
             "workspace": workspace, "tag": tag, "no_tag": no_tag,
             "tag_kind": tag_kind, "since": since, "before": before,
             "search": search, "view": view, "db_path": db_path, "owner": owner, "viewer": opener},
            "export-artifact", db_path,
            fidelity=fidelity,
        )

    # Legacy path: return conversation list.
    from siftd.api.export import export_conversations

    fidelity = Fidelity(
        depth=3, visible=frozenset({"text", "thinking", "tools"}),
    )
    return _dispatch(
        "/api/v1/export", "GET", export_conversations,
        {"fidelity": fidelity, "id": id, "workspace": workspace,
         "since": since,
         "before": before, "tag": tag, "no_tag": no_tag, "tag_kind": tag_kind,
         "n": n, "db_path": db_path, "owner": owner, "viewer": opener},
        "export", db_path,
        fidelity=fidelity,
    )


#: Bytes buffered before the push body spool hands a write to a worker thread.
#: Larger is fewer thread hops; it is the memory a slow client can pin.
_SPOOL_FLUSH_BYTES = 4 * 1024 * 1024


def _push_lock(request: Request) -> asyncio.Lock:
    """One merge at a time per app; the rest wait in order.

    A push is a writer, so two concurrent pushes would fight over the same
    write lock and the loser would surface as a 503. Queueing them keeps the
    response contract (`_database_busy` still maps a *different* writer's lock
    contention) while making back-to-back pushes from two machines behave like
    a sequence. Per app instance, so tests with several app objects — and the
    lock's event loop — stay independent.
    """
    state = request.app.state
    lock = state.get("push_lock")
    if lock is None:
        lock = asyncio.Lock()
        state["push_lock"] = lock
    return lock


def _receive_and_log(
    tmp_path: Path, db_path: Path, identity: str, push_id: str,
    size_bytes: int, source_ip: str | None,
) -> dict:
    """The blocking half of a push: merge, attribute it, then drop the upload.

    Runs in a worker thread. It owns the temporary file: a client that
    disconnects mid-merge leaves the route's frame (and its ``finally``) but this
    call is still reading that path, so cleanup has to happen where the merge
    ends, not where the request does.
    """
    try:
        from siftd.api.receive import receive_database

        result = receive_database(
            tmp_path, db_path, user_id=identity, push_id=push_id,
        )
        _record_push_log(
            db_path, identity, result["conversations"], size_bytes,
            push_id=push_id, source_ip=source_ip,
        )
        return result
    finally:
        remove_database(tmp_path)


@post("/api/v1/push")
async def push(request: Request, db_path: Path) -> Response | dict:
    """Receive a pushed slice and merge into team DB.

    The merge, the push-log write and the stats-cache refresh all block for
    seconds to minutes at production scale, and this runs on the event loop: a
    push used to stall every other request (health checks, the UI, the other
    machine's push) for its whole duration. The body is spooled with buffered
    thread writes, the blocking half runs in a worker thread behind a
    per-app lock, and the stats refresh — the one cost that is not part of the
    merge — is scheduled instead of awaited.
    """
    require_write(request)
    # Ownership is recorded here and only here, under the pusher's own
    # identity: the door never widens SYNC, and with auth on it always names
    # the caller (an identity that names nobody is refused). Only without auth
    # does the advisory X-Siftd-Identity header name the pusher, for the log.
    pusher = owner_filter(request, Access.SYNC)
    identity = pusher if pusher is not None else (request.headers.get("x-siftd-identity") or ANONYMOUS)

    tmp_path: Path | None = None
    handed_off = False
    try:
        buffer = bytearray()
        with tempfile.NamedTemporaryFile(
            prefix="siftd-serve-push-", suffix=".db", delete=False,
        ) as tmp:
            tmp_path = Path(tmp.name)
            size_bytes = 0
            async for chunk in request.stream():
                buffer += chunk
                size_bytes += len(chunk)
                if len(buffer) >= _SPOOL_FLUSH_BYTES:
                    await asyncio.to_thread(tmp.write, bytes(buffer))
                    buffer.clear()
            if buffer:
                await asyncio.to_thread(tmp.write, bytes(buffer))

        if size_bytes < 16:
            return Response(content={"error": "empty or invalid slice"}, status_code=400)

        from siftd.ids import ulid

        push_id = ulid()
        source_ip = _client_ip(request)

        try:
            lock = _push_lock(request)
            await lock.acquire()

            def finish_receive(completed: asyncio.Future[dict]) -> None:
                lock.release()
                # Retrieve failures even if the request has stopped awaiting.
                if not completed.cancelled():
                    completed.exception()

            try:
                worker = asyncio.get_running_loop().run_in_executor(
                    None, copy_context().run, _receive_and_log,
                    tmp_path, db_path, identity, push_id, size_bytes, source_ip,
                )
            except BaseException:
                lock.release()
                raise

            # Once submitted, the worker owns the upload and its completion
            # releases the lock. Request cancellation must leave both intact.
            handed_off = True
            worker.add_done_callback(finish_receive)
            result = await asyncio.shield(worker)
        except Exception as exc:
            # Map deterministic, client-fixable failures to structured 4xx/409/
            # 503 with an error_type the client parses — instead of an opaque
            # 500 that hides the cause and makes e.g. a version-mismatched fleet
            # member fail every push unactionably. Mirrors the SSH receive
            # path's JSON envelope (cli/db.py cmd_db_receive). Truly unexpected
            # errors still propagate to a 500.
            from siftd.api.database import PreflightError

            if isinstance(exc, PreflightError):
                return Response(
                    content={"error": str(exc), "error_type": "preflight_failed"},
                    status_code=422,
                )
            if isinstance(exc, ValueError):
                return Response(
                    content={"error": str(exc), "error_type": "invalid_source"},
                    status_code=400,
                )
            if _database_busy(exc):
                return _database_busy_response()
            if isinstance(exc, RuntimeError):
                # Schema-version mismatch / missing runtime schema: same-version
                # slices only. Distinguishable so the client can prompt an upgrade.
                msg = str(exc)
                et = "schema_mismatch" if "version" in msg.lower() else "merge_failed"
                return Response(content={"error": msg, "error_type": et}, status_code=409)
            raise

        # Drop cached stats in memory; the next reader recomputes lazily.
        from siftd.api.stats import invalidate_stats_cache

        invalidate_stats_cache(db_path)

        status_code = 201 if result["status"] == "created" else 200
        content = {
            "status": result["status"],
            "conversations": result["conversations"],
        }
        # receive_database stamps ownership only for authenticated pushes
        # (user_id set); surface the count when it did, omit the key when it
        # didn't — clients render the suffix only when the server supplied it.
        if "owned" in result:
            content["owned"] = result["owned"]
        return Response(content=content, status_code=status_code)
    finally:
        # Once the merge thread has the path it owns the cleanup (see
        # _receive_and_log); deleting here would pull the file out from under a
        # merge that outlived a cancelled request.
        if tmp_path and not handed_off:
            remove_database(tmp_path)


@get("/api/v1/pull", sync_to_thread=True)
def pull(
    request: Request,
    db_path: Path,
    workspace: str | None = Parameter(query="workspace", default=None),
    since: str | None = Parameter(query="since", default=None),
    before: str | None = Parameter(query="before", default=None),
    model: str | None = Parameter(query="model", default=None),
    tag: list[str] | None = Parameter(query="tag", default=None),
    no_tag: list[str] | None = Parameter(query="no_tag", default=None),
    tag_kind: list[str] | None = Parameter(query="tag_kind", default=None),
    owner: str | None = Parameter(query="owner", default=None),
    dry_run: int = Parameter(query="dry_run", default=0),
) -> Response | File:
    """Slice and stream the team DB based on filters."""
    since, before = _date_bounds(since, before)
    from siftd.api.sync import SYNC_HTTP_CHUNK_SIZE

    owner = owner_filter(request, Access.SYNC, owner)

    if dry_run:
        # Count-only path — never creates a slice file.
        from painted import Fidelity

        from siftd.api.conversations import list_conversations

        count_fidelity = Fidelity()
        convs = list_conversations(
            fidelity=count_fidelity,
            db_path=db_path,
            workspace=workspace,
            model=model,
            since=since,
            before=before,
            tag=tag,
            no_tag=no_tag,
            tag_kind=tag_kind,
            n=0,
            owner=owner,
        )
        conversations = len(convs)

        # The file's size, scaled by the share the filters keep of the
        # conversations this owner filter reaches. Never of the whole archive:
        # with the file size (which /api/v1/stats reports) that count would tell
        # an owner-scoped caller how many conversations everyone else has. With
        # other owners in the file the estimate errs high.
        estimated_size = 0
        try:
            db_size = db_path.stat().st_size
            total_count = len(list_conversations(fidelity=count_fidelity, db_path=db_path, n=0, owner=owner))
            if total_count > 0:
                estimated_size = (db_size * conversations) // total_count
        except Exception:
            pass

        return Response(
            content=b"",
            status_code=200,
            media_type="application/octet-stream",
            headers={
                "X-Siftd-Conversations": str(conversations),
                "X-Siftd-Size": "0",
                "X-Siftd-Estimated-Size": str(estimated_size),
                "Content-Length": "0",
            },
        )

    from siftd.api.slice import slice_database

    tmp_dir = tempfile.mkdtemp(prefix="siftd-serve-pull-")
    try:
        slice_path = Path(tmp_dir) / "pull-slice.db"
        result = slice_database(
            source_db=db_path,
            target_path=slice_path,
            workspace=workspace,
            since=since,
            before=before,
            model=model,
            tag=tag,
            no_tag=no_tag,
            tag_kind=tag_kind,
            rebuild_fts=False,
            owner=owner,
        )

        conversations = result["conversations"]
        if conversations == 0:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            return Response(
                content=b"",
                status_code=200,
                media_type="application/octet-stream",
                headers={
                    "X-Siftd-Conversations": "0",
                    "X-Siftd-Size": "0",
                },
            )

        size_bytes = slice_path.stat().st_size

        def _cleanup() -> None:
            try:
                shutil.rmtree(tmp_dir)
            except Exception:
                log.warning("Failed to clean up pull temp dir %s", tmp_dir)

        return File(
            path=slice_path,
            chunk_size=SYNC_HTTP_CHUNK_SIZE,
            media_type="application/octet-stream",
            headers={
                "X-Siftd-Conversations": str(conversations),
                "X-Siftd-Size": str(size_bytes),
            },
            background=BackgroundTask(_cleanup),
        )
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise


@get("/api/v1/sync/status", opt={"no_auth": True}, sync_to_thread=True)
def sync_status_route(db_path: Path, request_max_body_size: int) -> dict:
    """Return sync capabilities and inbox status."""
    from siftd.api.inbox import get_inbox_status
    from siftd.domain.sync import SYNC_CAPABILITIES, SYNC_PROTOCOL_VERSION

    inbox = get_inbox_status(db_path)
    # Redact potentially sensitive error strings on the public status endpoint.
    if isinstance(inbox, dict):
        last = inbox.get("last")
        if isinstance(last, dict):
            last.pop("error", None)
    return {
        "capabilities": sorted(SYNC_CAPABILITIES),
        "inbox": inbox,
        "protocol_version": SYNC_PROTOCOL_VERSION,
        "max_body_size": request_max_body_size,
    }


@get("/api/v1/conversations/{id:str}", sync_to_thread=True)
def conversation_detail(
    request: Request,
    db_path: Path,
    id: str,
    include_thinking: bool = Parameter(query="include_thinking", default=False),
    include_tool_content: bool = Parameter(query="include_tool_content", default=False),
    tool_filter: str | None = Parameter(query="tool_filter", default=None),
    anchor: str | None = Parameter(query="anchor", default=None),
    anchor_value: str | None = Parameter(query="anchor_value", default=None),
    window_start: int | None = Parameter(query="window_start", default=None),
    window_end: int | None = Parameter(query="window_end", default=None),
    # Opt-in enrichment, comma-separated: ``lineage`` adds the parent edges and
    # the sub-agent's type and description, as on the listing row; ``metrics``
    # adds ``turn_metrics`` (every turn's time, tokens, context, cost and calls)
    # and the element ``tags`` of each narrative tool call.
    visible: str | None = Parameter(query="visible", default=None),
) -> dict | Response:
    """Get a single conversation by ID (supports prefix match).

    Anchor + window axes mirror the CLI's `query <id>` flags so the CLI can
    delegate detail reads to a remote serve. `anchor_value` is carried as a
    string on the wire (Litestar query params are scalar); the API layer
    coerces to int for ``anchor='at_turn'``.
    """
    from painted import Fidelity

    from siftd.api.conversations import get_conversation

    visible_tags: set[str] = {"text"}
    if include_thinking:
        visible_tags.add("thinking")
    if include_tool_content:
        visible_tags.add("tools")
    if isinstance(visible, str):
        visible_tags |= {t.strip() for t in visible.split(",")} & {"lineage", "metrics"}
    fidelity = Fidelity(depth=3, visible=frozenset(visible_tags))

    # Coerce anchor_value: int for at_turn, str for around, None otherwise.
    coerced_value: int | str | None = anchor_value
    if anchor == "at_turn" and anchor_value is not None:
        try:
            coerced_value = int(anchor_value)
        except ValueError:
            return Response(
                content={"error": f"anchor_value must be an integer for anchor=at_turn, got {anchor_value!r}"},
                status_code=400,
            )

    owner = owner_filter(request, Access.READ)
    # Pass the detail template path (not the list path) so _dispatch's OpSpec
    # lookup resolves the conversations-detail spec (not_found_on_none=True).
    return _dispatch(
        "/api/v1/conversations/{id}", "GET", get_conversation,
        {"id": id, "fidelity": fidelity, "db_path": db_path,
         "tool_filter": tool_filter, "owner": owner, "viewer": viewer(request),
         "anchor": anchor, "anchor_value": coerced_value,
         "window_start": window_start, "window_end": window_end,
         "record_open": not isinstance(anchor, str)},
        "detail", db_path,
        fidelity=fidelity,
    )


@get("/api/v1/atlas", sync_to_thread=True)
def atlas_route(request: Request, db_path: Path) -> dict | Response:
    """Every conversation the caller may see, set down on one sheet by meaning, its places named.

    Read-only. A missing, empty or old index is a 200 whose ``status`` says so
    (``no_index``, ``empty``, ``needs_rebuild``) with a ``hint``; a large cold
    survey answers ``building`` while it is computed off the request.
    """
    from siftd.api.atlas import get_atlas

    owner = owner_filter(request, Access.READ)
    return _dispatch("/api/v1/atlas", "GET", get_atlas, {"db_path": db_path, "owner": owner}, "atlas", db_path)


@get("/api/v1/conversations/{id:str}/related", sync_to_thread=True)
def conversation_related(
    request: Request,
    db_path: Path,
    id: str,
    n: int = Parameter(query="n", default=12),
    kin: str = Parameter(query="kin", default="flag"),
) -> dict | Response:
    """A conversation's nearest conversations by meaning, on the atlas's vectors.

    ``n`` (1 to 50, default 12); ``kin=flag`` (default) names each neighbour's
    relation (``parent``, ``child``, ``fork``, ``sibling``), ``kin=exclude``
    leaves kin out. 404 for an unknown id; 200 with ``related: []`` and a
    ``status`` when there are no vectors.
    """
    from siftd.api.atlas import related_conversations

    owner = owner_filter(request, Access.READ)
    return _dispatch(
        "/api/v1/conversations/{id}/related", "GET", related_conversations,
        {"id": id, "db_path": db_path, "n": n, "kin": kin, "owner": owner},
        "related", db_path,
    )


@get("/api/v1/conversations/{id:str}/files", sync_to_thread=True)
def conversation_files_route(request: Request, db_path: Path, id: str) -> dict | Response:
    """The files a conversation read, edited and wrote, at which turns, and the conversations that touched them too.

    Its own files answer at once; ``shared`` comes from a path index that a
    large archive builds off the request (``shared_status: "building"``
    meanwhile). ``coverage`` says whether its harness records file calls at all.
    404 for an unknown id.
    """
    from siftd.api.files import conversation_files

    owner = owner_filter(request, Access.READ)
    return _dispatch(
        "/api/v1/conversations/{id}/files", "GET", conversation_files,
        {"id": id, "db_path": db_path, "owner": owner},
        "files", db_path,
    )


@get("/api/v1/conversations", sync_to_thread=True)
def conversation_list(
    request: Request,
    db_path: Path,
    live_enabled: bool = False,
    workspace: str | None = Parameter(query="workspace", default=None),
    since: str | None = Parameter(query="since", default=None),
    before: str | None = Parameter(query="before", default=None),
    model: str | None = Parameter(query="model", default=None),
    tag: list[str] | None = Parameter(query="tag", default=None),
    all_tags: list[str] | None = Parameter(query="all_tags", default=None),
    no_tag: list[str] | None = Parameter(query="no_tag", default=None),
    tag_kind: list[str] | None = Parameter(query="tag_kind", default=None),
    tool: str | None = Parameter(query="tool", default=None),
    tool_tag: str | None = Parameter(query="tool_tag", default=None),
    search: str | None = Parameter(query="search", default=None),
    n: int = Parameter(query="n", default=20),
    oldest: bool = Parameter(query="oldest", default=False),
    owner: str | None = Parameter(query="owner", default=None),
    # Accepted but unused: the CLI's wire form expands Fidelity into these
    # axes, but list rendering doesn't currently surface narrative content
    # so the values are intentionally ignored. Declaring them on the route
    # keeps the wire-form parity contract honest (see
    # docs/dev/delegation-contract.md + tests/test_op_route_parity.py).
    include_thinking: bool = Parameter(query="include_thinking", default=False),
    include_tool_content: bool = Parameter(query="include_tool_content", default=False),
    # Opt-in row enrichments, comma-separated (see _fidelity_from_visible):
    # ``opening`` adds the person's first words, cut to a line; ``harness`` the
    # name of the tool that produced it; ``lineage`` its parent edges and agent
    # type/description; ``timing`` its end, branch and tool-call counts;
    # ``economy`` its tokens and cost by class and its cache dividend. Any mix:
    # ``visible=opening,harness,lineage,timing,economy``.
    visible: str | None = Parameter(query="visible", default=None),
    # ``fields=id`` answers only the ids of the matching conversations, newest
    # first (or oldest, with ``oldest``), as ``{"conversations": [{"id": ...}]}``:
    # for a client that filters by id and reads no row. It ignores ``visible``.
    fields: str | None = Parameter(query="fields", default=None),
    # ``omit=token_coverage`` leaves each row's ``token_coverage`` out and skips
    # the read that counts it (a pass over every response). Without it the rows
    # are unchanged. No other value is accepted.
    omit: str | None = Parameter(query="omit", default=None),
) -> dict | Response:
    """List conversations with filtering."""
    since, before = _date_bounds(since, before)
    from painted import Fidelity

    from siftd.api.conversations import list_conversations

    del include_thinking, include_tool_content  # accepted-but-unused; see signature comment
    # No ``visible`` keeps the Fidelity this route has always built. (A direct
    # call that omits it passes Litestar's Parameter default, not a string.)
    asked = visible if isinstance(visible, str) and visible else None
    fidelity = _fidelity_from_visible(asked, depth=3) if asked else Fidelity(depth=3)
    if isinstance(omit, str) and omit:
        if omit != "token_coverage":
            return Response(content={"error": f"omit must be 'token_coverage', got {omit!r}"}, status_code=400)
        fidelity = Fidelity(depth=fidelity.depth, visible=fidelity.visible | {"no_token_coverage"})
    if isinstance(fields, str) and fields:
        if fields != "id":
            return Response(content={"error": f"fields must be 'id', got {fields!r}"}, status_code=400)
        fidelity = Fidelity(depth=1, visible=frozenset({"text", "ids"}))

    owner = owner_filter(request, Access.READ, owner)
    return _dispatch(
        "/api/v1/conversations", "GET", list_conversations,
        {"fidelity": fidelity, "db_path": db_path, "workspace": workspace, "model": model,
         "since": since, "before": before, "search": search, "tool": tool,
         "tag": tag, "all_tags": all_tags, "no_tag": no_tag,
         "tag_kind": tag_kind, "tool_tag": tool_tag,
         "n": n, "oldest": oldest, "owner": owner},
        "list", db_path,
        fidelity=fidelity,
        # The active-sessions caveat counts the host's live sessions, which
        # belong to nobody: only for a caller the door leaves unfiltered, and
        # only where live endpoints are allowed at all.
        host_sessions=live_enabled and owner is None,
    )


@get("/api/v1/search", sync_to_thread=True)
def search_route(
    request: Request,
    db_path: Path,
    q: str = Parameter(query="q", default=""),
    workspace: str | None = Parameter(query="workspace", default=None),
    since: str | None = Parameter(query="since", default=None),
    before: str | None = Parameter(query="before", default=None),
    model: str | None = Parameter(query="model", default=None),
    n: int = Parameter(query="n", default=10),
    recall: int | None = Parameter(query="recall", default=None),
    exclude_active: bool = Parameter(query="exclude_active", default=True),
    rerank: str = Parameter(query="rerank", default="mmr"),
    lambda_: float = Parameter(query="lambda", default=0.7),
    recency: bool = Parameter(query="recency", default=False),
    recency_half_life: float = Parameter(query="recency_half_life", default=30.0),
    recency_max_boost: float = Parameter(query="recency_max_boost", default=1.15),
    tag: list[str] | None = Parameter(query="tag", default=None),
    all_tags: list[str] | None = Parameter(query="all_tags", default=None),
    no_tag: list[str] | None = Parameter(query="no_tag", default=None),
    tag_kind: list[str] | None = Parameter(query="tag_kind", default=None),
    include_derivative: bool = Parameter(query="include_derivative", default=False),
    owner: str | None = Parameter(query="owner", default=None),
    tool: str | None = Parameter(query="tool", default=None),
    tool_tag: str | None = Parameter(query="tool_tag", default=None),
    raw_fts: bool = Parameter(query="raw_fts", default=False),
    # Engine selector: auto|fts|semantic|hybrid. 'auto' resolves to hybrid when
    # this server has embeddings, else fts (resolve_search_mode is shared with the CLI).
    mode: str = Parameter(query="mode", default="auto"),
    requested_mode: str | None = Parameter(query="requested_mode", default=None),
    # Post-processing recipe controls (Slice 4): the route runs the same
    # search_view recipe the CLI does, so REST/HTML inherit the full view
    # repertoire. Defaults reproduce the prior flat chunks envelope.
    view: str = Parameter(query="view", default="chunks"),
    sort: str = Parameter(query="sort", default="score"),
    select: str = Parameter(query="select", default="all"),
    threshold: float | None = Parameter(query="threshold", default=None),
    full: bool = Parameter(query="full", default=False),
    around: str | None = Parameter(query="around", default=None),
    turns: str | None = Parameter(query="turns", default=None),
    # False runs the search and writes no search-log row (a draft, not a committed search).
    log: bool = Parameter(query="log", default=True),
) -> dict | Response:
    """Semantic + FTS search against team DB."""
    since, before = _date_bounds(since, before)
    try:
        from siftd.api.search import (
            EmbeddingsRequiredError,
            resolve_search_mode,
            search_view,
            semantic_index,
        )
    except ImportError:
        return Response(
            content={"error": "search requires embeddings (configure embed.backend and run 'siftd embed')"},
            status_code=501,
        )

    searcher = viewer(request, owner)
    owner = owner_filter(request, Access.READ, owner)

    # Resolve the engine on the served database's own index and report the
    # concrete value back via the envelope.
    index = semantic_index(db_path)
    if requested_mode is None:
        requested_mode = mode
    try:
        mode = resolve_search_mode(mode, has_embeddings=index.path is not None)
    except EmbeddingsRequiredError as e:
        return Response(
            content={"error": f"mode {e.mode!r} requires embeddings (configure embed.backend and run 'siftd embed')"},
            status_code=400,
        )
    except ValueError as e:
        return Response(content={"error": str(e)}, status_code=400)
    try:
        return _dispatch(
            "/api/v1/search", "GET", search_view,
            {"q": q, "db_path": db_path, "embed_db": index.path, "n": n, "recall": recall,
             "mode": mode, "requested_mode": requested_mode, "workspace": workspace,
             "model": model, "since": since, "before": before,
             "exclude_active": exclude_active,
             "rerank": rerank, "lambda_": lambda_, "recency": recency,
             "recency_half_life": recency_half_life,
             "recency_max_boost": recency_max_boost,
             "tag": tag, "all_tags": all_tags,
             "no_tag": no_tag, "tag_kind": tag_kind,
             "include_derivative": include_derivative,
             "owner": owner, "viewer": searcher, "tool": tool, "tool_tag": tool_tag,
             "raw_fts": raw_fts,
             # Recipe controls — search_view runs the post-processing recipe.
             "view": view, "sort": sort, "select": select,
             "threshold": threshold, "full": full,
             "around": around, "turns": turns,
             "issuer": "web", "log": log is not False},
            "search", db_path,
            render_context={"mode": mode},
        )
    except Exception:
        import logging

        logging.getLogger("siftd.serve").exception("search error")
        return Response(
            content={"error": "search failed"},
            status_code=500,
        )


# ---------------------------------------------------------------------------
# Attribution helpers
# ---------------------------------------------------------------------------


def _record_push_log(
    db_path: Path, identity: str, conversations: int, size_bytes: int,
    *, push_id: str | None = None, source_ip: str | None = None,
) -> None:
    """Record a push event in the push_log table."""
    from siftd.api import record_push_log

    record_push_log(
        db_path=db_path,
        identity=identity,
        conversations=conversations,
        size_bytes=size_bytes,
        source_ip=source_ip,
        push_id=push_id,
    )
