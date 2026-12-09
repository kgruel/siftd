"""HTTP route contracts for the 13 Sieve data routes, ``/api/v1/health``, and ``/auth/config``.

Every conversation-data route enters through :func:`siftd.serve.auth.owner_filter`
(the single authorization door) and delegates to :mod:`siftd.index.query` or
:mod:`siftd.index.builder` — never touching ``sqlite3`` directly.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from litestar import Request, get, post
from litestar.exceptions import PermissionDeniedException
from litestar.params import Parameter
from litestar.response import Response

from siftd.index import builder as idx_builder
from siftd.index import query as idx_query
from siftd.serve.auth import Access, actor_identity, owner_filter

_VALID_OMIT = frozenset({"token_coverage"})
_VALID_FIELDS = frozenset({"id"})
_VALID_KIN = frozenset({"include", "flag", "exclude"})
_VALID_SEARCH_MODES = frozenset({"auto", "fts", "semantic", "hybrid"})
_VALID_SEARCH_VIEWS = frozenset({"conversations", "chunks"})
_VALID_TAG_ACTIONS = frozenset({"apply", "remove", "rename", "delete"})


def _csv_set(raw: str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def _safe_not_found(exc: Exception, fallback: str = "resource not found") -> str:
    if getattr(exc, "filename", None):
        return fallback
    msg = str(exc).strip()
    if not msg or "/" in msg or "\\" in msg:
        return fallback
    return msg


@get("/auth/config", opt={"no_auth": True}, sync_to_thread=False)
def auth_config_route(auth_config: dict[str, Any] | None) -> dict[str, Any]:
    """Advertise public OIDC params for ``/static/oidc.js`` (Sieve browser SSO)."""
    cfg = auth_config or {}
    issuer = cfg.get("issuer")
    client_id = cfg.get("browser_client_id")
    if not issuer or not client_id:
        return {"enabled": False}
    scopes = cfg.get("browser_scopes") or ["openid", "profile", "email", "offline_access"]
    if isinstance(scopes, str):
        scopes = scopes.split()
    return {
        "enabled": True,
        "issuer": str(issuer).rstrip("/"),
        "client_id": client_id,
        "scope": " ".join(scopes),
    }


@get("/api/v1/health", opt={"no_auth": True}, sync_to_thread=True)
def health_route(index_path: Path, auth_config: dict[str, Any] | None) -> dict[str, Any]:
    """Health probe (no auth; omits archive counts when auth is enabled)."""
    include_counts = not bool(auth_config)
    body = dict(idx_query.get_health(index_path, include_counts=include_counts))
    if not include_counts:
        body.pop("conversations", None)
        body.pop("db_size_bytes", None)
    return body


@get("/api/v1/conversations", sync_to_thread=True)
def conversations_route(
    request: Request,
    index_path: Path,
    n: int = Parameter(query="n", default=50),
    workspace: str | None = Parameter(query="workspace", default=None),
    model: str | None = Parameter(query="model", default=None),
    harness: str | None = Parameter(query="harness", default=None),
    tag: str | None = Parameter(query="tag", default=None),
    since: str | None = Parameter(query="since", default=None),
    before: str | None = Parameter(query="before", default=None),
    search: str | None = Parameter(query="search", default=None),
    visible: str | None = Parameter(query="visible", default=None),
    omit: str | None = Parameter(query="omit", default=None),
    fields: str | None = Parameter(query="fields", default=None),
    requested_owner: str | None = Parameter(query="owner", default=None),
) -> dict[str, Any] | Response:
    owner = owner_filter(request, Access.READ, requested_owner)
    if n < 0:
        return Response(content={"error": f"n must be >= 0, got {n}"}, status_code=400)
    omit_set = _csv_set(omit)
    if omit_set - _VALID_OMIT:
        return Response(content={"error": f"omit must be 'token_coverage', got {omit!r}"}, status_code=400)
    fields_set = _csv_set(fields)
    if fields_set - _VALID_FIELDS:
        return Response(content={"error": f"fields must be 'id', got {fields!r}"}, status_code=400)
    return idx_query.list_conversations(
        index_path,
        owner=owner,
        n=n,
        workspace=workspace,
        model=model,
        harness=harness,
        tag=tag,
        since=since,
        before=before,
        search=search,
        visible=_csv_set(visible),
        omit=omit_set,
        fields=fields_set,
    )


@get("/api/v1/conversations/{id:str}", sync_to_thread=True)
def conversation_detail_route(
    request: Request,
    index_path: Path,
    id: str,
    include_thinking: bool = Parameter(query="include_thinking", default=False),
    include_tool_content: bool = Parameter(query="include_tool_content", default=False),
    visible: str | None = Parameter(query="visible", default=None),
    anchor: str | None = Parameter(query="anchor", default=None),
    anchor_value: str | None = Parameter(query="anchor_value", default=None),
    window_start: int | None = Parameter(query="window_start", default=None),
    window_end: int | None = Parameter(query="window_end", default=None),
) -> dict[str, Any] | Response:
    owner = owner_filter(request, Access.READ)
    if anchor == "at_turn" and anchor_value is not None:
        try:
            int(anchor_value)
        except ValueError:
            return Response(
                content={"error": f"anchor_value must be an integer for anchor=at_turn, got {anchor_value!r}"},
                status_code=400,
            )
    result = idx_query.get_conversation_detail(
        index_path,
        id,
        owner=owner,
        include_thinking=include_thinking,
        include_tool_content=include_tool_content,
        visible=_csv_set(visible),
        anchor=anchor,
        anchor_value=anchor_value,
        window_start=window_start,
        window_end=window_end,
    )
    if result is None:
        return Response(content={"error": "conversation not found"}, status_code=404)
    return result


@get("/api/v1/conversations/{id:str}/related", sync_to_thread=True)
def conversation_related_route(
    request: Request,
    index_path: Path,
    id: str,
    n: int = Parameter(query="n", default=12),
    kin: str = Parameter(query="kin", default="include"),
) -> dict[str, Any] | Response:
    owner = owner_filter(request, Access.READ)
    if kin not in _VALID_KIN:
        return Response(
            content={"error": f"kin must be one of 'include', 'flag', or 'exclude', got {kin!r}"},
            status_code=400,
        )
    normalized_kin = "include" if kin == "flag" else kin
    result = idx_query.get_related(index_path, id, owner=owner, n=min(max(n, 1), 50), kin=normalized_kin)
    if result is None:
        return Response(content={"error": "conversation not found"}, status_code=404)
    return result


@get("/api/v1/conversations/{id:str}/files", sync_to_thread=True)
def conversation_files_route(
    request: Request,
    index_path: Path,
    id: str,
) -> dict[str, Any] | Response:
    owner = owner_filter(request, Access.READ)
    result = idx_query.get_conversation_files(index_path, id, owner=owner)
    if result is None:
        return Response(content={"error": "conversation not found"}, status_code=404)
    return result


@get("/api/v1/events/{event_id:str}", sync_to_thread=True)
def event_detail_route(
    request: Request,
    index_path: Path,
    event_id: str,
    neighbors: bool = Parameter(query="neighbors", default=False),
) -> dict[str, Any] | Response:
    owner = owner_filter(request, Access.READ)
    result = idx_query.get_event_detail(index_path, event_id, owner=owner, neighbors=neighbors)
    if result is None:
        return Response(content={"error": "event not found"}, status_code=404)
    return result


@get("/api/v1/search", sync_to_thread=True)
def search_route(
    request: Request,
    index_path: Path,
    vectors_dir: Path,
    q: str = Parameter(query="q", default=""),
    mode: str = Parameter(query="mode", default="auto"),
    view: str = Parameter(query="view", default="conversations"),
    n: int = Parameter(query="n", default=20),
    workspace: str | None = Parameter(query="workspace", default=None),
    model: str | None = Parameter(query="model", default=None),
    harness: str | None = Parameter(query="harness", default=None),
    tag: str | None = Parameter(query="tag", default=None),
    since: str | None = Parameter(query="since", default=None),
    before: str | None = Parameter(query="before", default=None),
    log: bool = Parameter(query="log", default=True),
    requested_owner: str | None = Parameter(query="owner", default=None),
) -> dict[str, Any] | Response:
    owner = owner_filter(request, Access.READ, requested_owner)
    if mode not in _VALID_SEARCH_MODES:
        return Response(content={"error": f"unsupported search mode: {mode!r}"}, status_code=400)
    if view not in _VALID_SEARCH_VIEWS:
        return Response(content={"error": f"unsupported search view: {view!r}"}, status_code=400)
    if n < 0:
        return Response(content={"error": f"n must be >= 0, got {n}"}, status_code=400)
    return idx_query.search_index(
        index_path,
        q,
        owner=owner,
        vectors_dir=vectors_dir,
        mode=mode,
        view=view,
        n=n,
        workspace=workspace,
        model=model,
        harness=harness,
        tag=tag,
        since=since,
        before=before,
        log=log,
    )


@get("/api/v1/stats", sync_to_thread=True)
def stats_route(request: Request, index_path: Path) -> dict[str, Any]:
    owner = owner_filter(request, Access.READ)
    return idx_query.get_stats(index_path, owner=owner)


@get("/api/v1/stats/economy", sync_to_thread=True)
def stats_economy_route(
    request: Request,
    index_path: Path,
    model: str | None = Parameter(query="model", default=None),
    workspace_id: str | None = Parameter(query="workspace_id", default=None),
) -> dict[str, Any]:
    owner = owner_filter(request, Access.READ)
    return idx_query.get_stats_economy(index_path, owner=owner, model=model or None, workspace_id=workspace_id or None)


@get("/api/v1/atlas", sync_to_thread=True)
def atlas_route(request: Request, index_path: Path) -> dict[str, Any]:
    owner = owner_filter(request, Access.READ)
    return idx_query.get_atlas(index_path, owner=owner)


@get("/api/v1/tags", sync_to_thread=True)
def tags_route(
    request: Request,
    index_path: Path,
    since: str | None = Parameter(query="since", default=None),
    before: str | None = Parameter(query="before", default=None),
    visible: str | None = Parameter(query="visible", default=None),
) -> dict[str, Any]:
    owner = owner_filter(request, Access.READ)
    return idx_query.list_tags(index_path, owner=owner, since=since, before=before, visible=_csv_set(visible))


@get("/api/v1/workspaces", sync_to_thread=True)
def workspaces_route(
    request: Request,
    index_path: Path,
    n: int = Parameter(query="n", default=10000),
) -> dict[str, Any] | Response:
    owner = owner_filter(request, Access.READ)
    if n < 0:
        return Response(content={"error": f"n must be >= 0, got {n}"}, status_code=400)
    return idx_query.list_workspaces(index_path, owner=owner, n=n)


@get("/api/v1/workspaces/{id:str}", sync_to_thread=True)
def workspace_detail_route(request: Request, index_path: Path, id: str) -> dict[str, Any] | Response:
    owner = owner_filter(request, Access.READ)
    result = idx_query.get_workspace_detail(index_path, id, owner=owner)
    if result is None:
        return Response(content={"error": "workspace not found"}, status_code=404)
    return result


@post("/api/v1/tag", status_code=200)
async def tag_write_route(
    request: Request,
    index_path: Path,
    annotations_dir: Path,
    device: str,
) -> dict[str, Any] | Response:
    """Apply, remove, rename, or delete session annotations (writes to annotations.jsonl + live index)."""
    owner = owner_filter(request, Access.ANNOTATE)
    actor = actor_identity(request)
    try:
        body = json.loads(await request.body())
    except (json.JSONDecodeError, ValueError):
        return Response(content={"error": "invalid JSON body"}, status_code=400)
    if not isinstance(body, dict):
        return Response(content={"error": "request body must be a JSON object"}, status_code=400)

    action = str(body.get("action", "apply"))
    if action not in _VALID_TAG_ACTIONS:
        return Response(content={"error": f"unsupported tag action: {action!r}"}, status_code=400)

    raw_tags = body.get("tags")
    if raw_tags is None:
        tags: list[str] = []
    elif isinstance(raw_tags, list):
        tags = [str(t) for t in raw_tags]
    else:
        return Response(content={"error": "tags must be a list of strings"}, status_code=400)

    entity_id = body.get("entity_id")
    old_name = body.get("old_name")
    new_name = body.get("new_name")
    tag_name = body.get("tag_name")

    if action in ("apply", "remove"):
        if not entity_id:
            return Response(content={"error": f"action {action!r} requires entity_id"}, status_code=400)
        if not tags:
            return Response(content={"error": f"action {action!r} requires a non-empty tags list"}, status_code=400)
    elif action == "rename" and (not old_name or not new_name):
        return Response(content={"error": "action 'rename' requires old_name and new_name"}, status_code=400)
    elif action == "delete" and not tag_name:
        return Response(content={"error": "action 'delete' requires tag_name"}, status_code=400)

    try:
        return await asyncio.to_thread(
            idx_builder.apply_tag_mutation,
            index_path=index_path,
            annotations_dir=annotations_dir,
            device=device,
            actor=actor,
            action=action,
            tags=tags,
            entity_id=str(entity_id) if entity_id is not None else None,
            old_name=str(old_name) if old_name is not None else None,
            new_name=str(new_name) if new_name is not None else None,
            tag_name=str(tag_name) if tag_name is not None else None,
            owner=owner,
        )
    except PermissionError as exc:
        raise PermissionDeniedException(str(exc)) from exc
    except ValueError as exc:
        return Response(content={"error": str(exc)}, status_code=400)
    except (FileNotFoundError, LookupError) as exc:
        return Response(content={"error": _safe_not_found(exc)}, status_code=404)
