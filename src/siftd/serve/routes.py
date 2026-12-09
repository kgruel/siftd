"""HTTP route contracts for the 13 Sieve data routes, ``/api/v1/health``, and ``/auth/config``.

Every conversation-data route enters through :func:`siftd.serve.auth.owner_filter`
(the single authorization door) and delegates to :mod:`siftd.index.query` or
:mod:`siftd.index.builder` — never touching ``sqlite3`` directly.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from litestar import Request, get, post
from litestar.params import Parameter
from litestar.response import Response

from siftd.index import builder as idx_builder
from siftd.index import query as idx_query
from siftd.serve.auth import Access, actor_identity, owner_filter


def _csv_set(raw: str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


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
    return idx_query.get_health(index_path, include_counts=not bool(auth_config))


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
) -> dict[str, Any]:
    owner = owner_filter(request, Access.READ, requested_owner)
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
        omit=_csv_set(omit),
        fields=_csv_set(fields),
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
    result = idx_query.get_related(index_path, id, owner=owner, n=min(max(n, 1), 50), kin=kin)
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
) -> dict[str, Any]:
    owner = owner_filter(request, Access.READ)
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
) -> dict[str, Any]:
    owner = owner_filter(request, Access.READ)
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
    raw_tags = body.get("tags") or []
    tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
    return idx_builder.apply_tag_mutation(
        index_path=index_path,
        annotations_dir=annotations_dir,
        device=device,
        actor=actor,
        action=action,
        tags=tags,
        entity_id=body.get("entity_id"),
        old_name=body.get("old_name"),
        new_name=body.get("new_name"),
        tag_name=body.get("tag_name"),
        owner=owner,
    )
