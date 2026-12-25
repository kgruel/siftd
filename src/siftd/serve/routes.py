"""HTTP route contracts for the 15 Sieve data routes, ``/api/v1/health``, and ``/auth/config``.

Every conversation-data route enters through :func:`siftd.serve.auth.owner_filter`
(the one door: it lets in whoever may read, or tag) and delegates to :mod:`siftd.index.query`,
:mod:`siftd.index.tagmut` or :mod:`siftd.surface.live` — never touching ``sqlite3`` directly.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import struct
import zlib
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

from litestar import Request, get, post
from litestar.exceptions import PermissionDeniedException
from litestar.params import Parameter
from litestar.response import Response
from litestar.serialization import encode_json

from siftd import __version__
from siftd.index import SearchEmbedder
from siftd.index import query as idx_query
from siftd.index import tagmut as idx_tagmut
from siftd.index._db import Kept, file_identity
from siftd.index.columns import COLUMNS_VERSION, encode_columns
from siftd.index.tags import TagFilter
from siftd.serve.auth import Access, actor_identity, owner_filter
from siftd.surface import journal
from siftd.surface.live import LiveDesk
from siftd.surface.render import render_markdown

_log = logging.getLogger("siftd.serve")

_VALID_OMIT = frozenset({"token_coverage"})
_VALID_FIELDS = frozenset({"id", "touched"})
_VALID_SHAPES = frozenset({"rows", "columns"})
_VALID_FORMATS = frozenset({"json", "md"})
_EVERY_VISIBLE = frozenset({"opening", "harness", "remote", "lineage", "timing", "economy"})
_VALID_KIN = frozenset({"include", "flag", "exclude"})
_VALID_SEARCH_MODES = frozenset({"auto", "fts", "semantic", "hybrid"})
_VALID_TAG_ACTIONS = frozenset({"apply", "remove", "rename", "delete"})
_NOT_IN_A_FILE_NAME = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]+')


def _csv_set(raw: str | None) -> frozenset[str]:
    return frozenset(p.strip() for p in raw.split(",") if p.strip()) if raw else frozenset()


def _tag_filter(*asked: list[str] | None) -> TagFilter:
    """The filter of ``tag``, ``all_tags`` and ``no_tag``, each of which may be given several times."""
    return TagFilter(*(tuple(name for name in names or () if name) for names in asked))


def _err(message: str, status: int = 400) -> Response:
    return Response(content={"error": message}, status_code=status)


def _safe_not_found(exc: Exception, fallback: str = "resource not found") -> str:
    if getattr(exc, "filename", None):
        return fallback
    msg = str(exc).strip()
    return fallback if (not msg or "/" in msg or "\\" in msg) else msg


@get("/auth/config", opt={"no_auth": True}, sync_to_thread=False)
def auth_config_route(auth_config: dict[str, Any] | None) -> dict[str, Any]:
    """Advertise public OIDC params for ``/static/oidc.js`` (Sieve browser SSO)."""
    cfg = auth_config or {}
    issuer, client_id = cfg.get("issuer"), cfg.get("browser_client_id")
    if not issuer or not client_id:
        return {"enabled": False}
    scopes = cfg.get("browser_scopes") or ["openid", "profile", "email", "offline_access"]
    scopes = scopes.split() if isinstance(scopes, str) else scopes
    return {"enabled": True, "issuer": str(issuer).rstrip("/"), "client_id": client_id, "scope": " ".join(scopes)}


@get("/api/v1/health", opt={"no_auth": True}, sync_to_thread=True)
def health_route(
    index_path: Path, auth_config: dict[str, Any] | None, update_failed: Callable[[], bool]
) -> dict[str, Any]:
    """Health probe (no auth; omits archive counts when auth is enabled). ``update_failed`` is there, and true, while
    the index could not be brought up to date: it still answers, from what it had. Why is in the server's own log.
    ``logs_left_out`` is there while it lacks logs that could not be read: `siftd doctor` on the server names them.
    ``restart`` is there, and says so, while the index is one that a newer siftd made."""
    include_counts = not bool(auth_config)
    body = dict(idx_query.get_health(index_path, include_counts=include_counts))
    if body.pop("made_with", None):
        body["restart"] = "restart siftd serve: a newer siftd made the index"
    if update_failed():
        body["update_failed"] = True
    if not include_counts:
        body.pop("conversations", None)
        body.pop("db_size_bytes", None)
    return body


def _gzip(body: bytes, ids: int) -> bytes:
    """``body`` gzipped, its first ``ids`` bytes only coded and not searched for repeats.

    Ids are random letters, a quarter of the answer. The search finds chance repeats in them, which cost more than
    they save (17 kB of 1.2 MB, and a sixth of the time).
    """
    head = zlib.compressobj(5, zlib.DEFLATED, -zlib.MAX_WBITS, strategy=zlib.Z_HUFFMAN_ONLY)
    rest = zlib.compressobj(5, zlib.DEFLATED, -zlib.MAX_WBITS)
    return b"".join(
        [
            b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff",
            head.compress(body[:ids]),
            head.flush(zlib.Z_SYNC_FLUSH),
            rest.compress(body[ids:]),
            rest.flush(),
            struct.pack("<LL", zlib.crc32(body), len(body) & 0xFFFFFFFF),
        ]
    )


class KeptColumns:
    """The last ``shape=columns`` answer for each query, encoded and gzipped, while the index stands as it did.

    A page asks for the whole archive when it opens and every few seconds after. An answer's tag names everything it
    is made of (the index file's state, the query, the encoding), so an ask that carries the tag back is answered 304
    from the file's ``stat`` alone, and any other ask for the same thing gets the same bytes, whoever asks.
    """

    def __init__(self, size: int = 8) -> None:
        self._answers: Kept[bytes] = Kept(size)

    def answer(self, request: Request, index_path: Path, query: dict[str, Any]) -> Response:
        gzipped = "gzip" in request.headers.get("accept-encoding", "")
        name = json.dumps([query, gzipped], sort_keys=True)
        # A relative `since` ("7d") is another query tomorrow.
        today = date.today().isoformat() if query["since"] or query["before"] else ""
        made_of = [file_identity(index_path), name, today, COLUMNS_VERSION, __version__]
        tag = f'"{hashlib.sha256(json.dumps(made_of).encode()).hexdigest()[:32]}"'
        # `private, no-cache`: a browser may keep it and must ask before each use. Whoever may read gets the same bytes
        # under the same tag; `Vary`, because the same address refuses a caller who may not.
        headers = {"ETag": tag, "Cache-Control": "private, no-cache", "Vary": "Authorization, Accept-Encoding"}
        held = (t.strip().removeprefix("W/") for t in request.headers.get("if-none-match", "").split(","))
        if tag in held:
            return Response(content=None, status_code=304, headers=headers)

        def make() -> bytes:
            rows = idx_query.list_conversations(
                index_path, visible=_EVERY_VISIBLE, omit=frozenset({"token_coverage"}), **query
            )["conversations"]
            body = encode_json(encode_columns(rows))
            return _gzip(body, body.find(b',"title":')) if gzipped else body

        if gzipped:
            headers["Content-Encoding"] = "gzip"
        return Response(content=self._answers.ask(name, tag, make), headers=headers, media_type="application/json")


@get("/api/v1/conversations", sync_to_thread=True)
def conversations_route(
    request: Request,
    index_path: Path,
    kept_columns: KeptColumns,
    n: int = Parameter(query="n", default=50),
    workspace: str | None = Parameter(query="workspace", default=None),
    model: str | None = Parameter(query="model", default=None),
    harness: str | None = Parameter(query="harness", default=None),
    tag: list[str] | None = Parameter(query="tag", default=None),
    all_tags: list[str] | None = Parameter(query="all_tags", default=None),
    no_tag: list[str] | None = Parameter(query="no_tag", default=None),
    since: str | None = Parameter(query="since", default=None),
    before: str | None = Parameter(query="before", default=None),
    file: str | None = Parameter(query="file", default=None),
    wrote: str | None = Parameter(query="wrote", default=None),
    files_recorded: bool | None = Parameter(query="files_recorded", default=None),
    search: str | None = Parameter(query="search", default=None),
    visible: str | None = Parameter(query="visible", default=None),
    omit: str | None = Parameter(query="omit", default=None),
    fields: str | None = Parameter(query="fields", default=None),
    shape: str = Parameter(query="shape", default="rows"),
    requested_owner: str | None = Parameter(query="owner", default=None),
) -> dict[str, Any] | Response:
    owner = owner_filter(request, Access.READ, requested_owner)
    if n < 0:
        return _err(f"n must be >= 0, got {n}")
    omit_set, fields_set = _csv_set(omit), _csv_set(fields)
    if omit_set - _VALID_OMIT:
        return _err(f"omit must be 'token_coverage', got {omit!r}")
    if fields_set - _VALID_FIELDS:
        return _err(f"fields must be 'id' or 'id,touched', got {fields!r}")
    if shape not in _VALID_SHAPES:
        return _err(f"shape must be 'rows' or 'columns', got {shape!r}")
    query: dict[str, Any] = {
        "owner": owner,
        "n": n,
        "workspace": workspace,
        "model": model,
        "harness": harness,
        "tags": _tag_filter(tag, all_tags, no_tag),
        "since": since,
        "before": before,
        "file": file,
        "wrote": wrote,
        "files_recorded": files_recorded,
        "search": search,
    }
    if shape == "columns":
        if visible or omit or fields:
            return _err("shape=columns answers every column: it takes no visible, omit or fields")
        return kept_columns.answer(request, index_path, query)
    return idx_query.list_conversations(
        index_path, visible=_csv_set(visible), omit=omit_set, fields=fields_set, **query
    )


def _markdown_file(conversation: dict[str, Any]) -> Response:
    """What ``siftd export`` writes of a conversation, as a file named by its day and what it is called."""
    called = str(conversation.get("title") or conversation.get("project") or conversation["id"])
    words = " ".join(_NOT_IN_A_FILE_NAME.sub(" ", f"{str(conversation.get('started_at') or '')[:10]} {called}").split())
    name = f"{words[:100].rstrip(' .')}.md"
    return Response(
        content=render_markdown({"conversation": conversation}) + "\n",
        media_type="text/markdown",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}"},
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
    format: str = Parameter(query="format", default="json"),
) -> dict[str, Any] | Response:
    owner_filter(request, Access.READ)
    if format not in _VALID_FORMATS:
        return _err(f"format must be 'json' or 'md', got {format!r}")
    if anchor == "at_turn" and anchor_value is not None:
        try:
            int(anchor_value)
        except ValueError:
            return _err(f"anchor_value must be an integer for anchor=at_turn, got {anchor_value!r}")
    result = idx_query.get_conversation_detail(
        index_path,
        id,
        include_thinking=include_thinking,
        include_tool_content=include_tool_content,
        visible=_csv_set(visible),
        anchor=anchor,
        anchor_value=anchor_value,
        window_start=window_start,
        window_end=window_end,
    )
    if result is None:
        return _err("conversation not found", 404)
    return _markdown_file(result["conversation"]) if format == "md" else result


@get("/api/v1/conversations/{id:str}/related", sync_to_thread=True)
def conversation_related_route(
    request: Request,
    index_path: Path,
    id: str,
    n: int = Parameter(query="n", default=12),
    kin: str = Parameter(query="kin", default="include"),
) -> dict[str, Any] | Response:
    owner_filter(request, Access.READ)
    if kin not in _VALID_KIN:
        return _err(f"kin must be one of 'include', 'flag', or 'exclude', got {kin!r}")
    result = idx_query.get_related(index_path, id, n=min(max(n, 1), 50), kin="include" if kin == "flag" else kin)
    return _err("conversation not found", 404) if result is None else result


@get("/api/v1/conversations/{id:str}/files", sync_to_thread=True)
def conversation_files_route(
    request: Request,
    index_path: Path,
    id: str,
    file: str | None = Parameter(query="file", default=None),
    wrote: str | None = Parameter(query="wrote", default=None),
) -> dict[str, Any] | Response:
    owner_filter(request, Access.READ)
    result = idx_query.get_conversation_files(index_path, id, file=file, wrote=wrote)
    return _err("conversation not found", 404) if result is None else result


@get("/api/v1/events/{event_id:str}", sync_to_thread=True)
def event_detail_route(
    request: Request,
    index_path: Path,
    event_id: str,
    live: LiveDesk | None,
    neighbors: bool = Parameter(query="neighbors", default=False),
) -> dict[str, Any] | Response:
    owner_filter(request, Access.READ)
    result = idx_query.get_event_detail(index_path, event_id, neighbors=neighbors)
    if result is None and live is not None:  # A call of a running session somebody has open.
        result = live.event(event_id, neighbors=neighbors)
    return _err("event not found", 404) if result is None else result


def _with_projects(index_path: Path, sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Running ``sessions``, each with the name of its project as the archive has it, or would, and its git remote."""
    places = idx_query.projects_of(index_path, {s["workspace"] for s in sessions if s["workspace"]})
    return [{**s, **places.get(s["workspace"], {"project": None, "git_remote": None})} for s in sessions]


# The live routes show the sessions running on the server's own machine, all of them, to whoever may read; a log does
# not say whose it is. With sign-in on, the server reads those logs only when its admin says so (``serve.live = true``,
# see ``siftd.cli.serves_live``); a caller who may not read gets the 403 of every other route, not a "nothing live".
@get("/api/v1/live", sync_to_thread=True)
def live_route(
    request: Request,
    index_path: Path,
    live: LiveDesk | None,
    minutes: float = Parameter(query="minutes", default=15.0),
) -> dict[str, Any] | Response:
    """This machine's running sessions, or ``{"live": false}`` where the server does not read its logs."""
    owner_filter(request, Access.READ)
    if live is None:
        return {"live": False}
    found = live.sessions(minutes)
    return {**found, "sessions": _with_projects(index_path, found["sessions"])}


@get("/api/v1/live/{id:str}", sync_to_thread=True)
def live_detail_route(
    request: Request,
    index_path: Path,
    id: str,
    live: LiveDesk | None,
    include_thinking: bool = Parameter(query="include_thinking", default=False),
    include_tool_content: bool = Parameter(query="include_tool_content", default=False),
    visible: str | None = Parameter(query="visible", default=None),
    anchor: str | None = Parameter(query="anchor", default=None),
    anchor_value: str | None = Parameter(query="anchor_value", default=None),
    window_start: int | None = Parameter(query="window_start", default=None),
    window_end: int | None = Parameter(query="window_end", default=None),
) -> dict[str, Any] | Response:
    """One session as its log stands now, in the shape of ``/api/v1/conversations/{id}``."""
    owner_filter(request, Access.READ)
    result = (
        live.conversation(
            id,
            include_thinking=include_thinking,
            include_tool_content=include_tool_content,
            visible=_csv_set(visible),
            anchor=anchor,
            anchor_value=anchor_value,
            window_start=window_start,
            window_end=window_end,
        )
        if live is not None
        else None
    )
    if result is None:
        return _err("no log of that session on this machine", 404)
    return {**result, "conversation": _with_projects(index_path, [result["conversation"]])[0]}


@get("/api/v1/search", sync_to_thread=True)
def search_route(
    request: Request,
    index_path: Path,
    vectors_dir: Path,
    search_embedder: SearchEmbedder,
    q: str = Parameter(query="q", default=""),
    mode: str = Parameter(query="mode", default="auto"),
    view: str = Parameter(query="view", default="conversations"),
    n: int = Parameter(query="n", default=20),
    workspace: str | None = Parameter(query="workspace", default=None),
    model: str | None = Parameter(query="model", default=None),
    harness: str | None = Parameter(query="harness", default=None),
    tag: list[str] | None = Parameter(query="tag", default=None),
    all_tags: list[str] | None = Parameter(query="all_tags", default=None),
    no_tag: list[str] | None = Parameter(query="no_tag", default=None),
    since: str | None = Parameter(query="since", default=None),
    before: str | None = Parameter(query="before", default=None),
    file: str | None = Parameter(query="file", default=None),
    wrote: str | None = Parameter(query="wrote", default=None),
    log: bool = Parameter(query="log", default=True),
    ids: str | None = Parameter(query="ids", default=None),
    requested_owner: str | None = Parameter(query="owner", default=None),
) -> dict[str, Any] | Response:
    owner = owner_filter(request, Access.READ, requested_owner)
    if mode not in _VALID_SEARCH_MODES:
        return _err(f"unsupported search mode: {mode!r}")
    if view not in idx_query.SEARCH_VIEWS:
        return _err(f"unsupported search view: {view!r}")
    if n < 0:
        return _err(f"n must be >= 0, got {n}")
    embedder, note = search_embedder.for_mode(mode)
    if note is not None:
        _log.warning("search embedder unavailable in mode=%s: %s", mode, note)
    found = idx_query.search_index(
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
        tags=_tag_filter(tag, all_tags, no_tag),
        since=since,
        before=before,
        file=file,
        wrote=wrote,
        log=log,
        embedder=embedder,
        ids=_csv_set(ids) if ids is not None else None,
    )
    if why := found.get("by_words_as"):
        _log.warning("search went by words in mode=%s: %s", mode, why)
    return found


@get("/api/v1/stats", sync_to_thread=True)
def stats_route(request: Request, index_path: Path) -> dict[str, Any]:
    owner_filter(request, Access.READ)
    return idx_query.get_stats(index_path)


@get("/api/v1/stats/economy", sync_to_thread=True)
def stats_economy_route(
    request: Request,
    index_path: Path,
    model: str | None = Parameter(query="model", default=None),
    workspace_id: str | None = Parameter(query="workspace_id", default=None),
) -> dict[str, Any]:
    owner_filter(request, Access.READ)
    return idx_query.get_stats_economy(index_path, model=model or None, workspace_id=workspace_id or None)


@get("/api/v1/atlas", sync_to_thread=True)
def atlas_route(
    request: Request, index_path: Path, dial: bool = Parameter(query="dial", default=False)
) -> dict[str, Any]:
    owner_filter(request, Access.READ)
    return idx_query.get_atlas(index_path, dial=dial)


@get("/api/v1/tags", sync_to_thread=True)
def tags_route(
    request: Request,
    index_path: Path,
    since: str | None = Parameter(query="since", default=None),
    before: str | None = Parameter(query="before", default=None),
    visible: str | None = Parameter(query="visible", default=None),
) -> dict[str, Any]:
    owner_filter(request, Access.READ)
    return idx_query.list_tags(index_path, since=since, before=before, visible=_csv_set(visible))


@get("/api/v1/workspaces", sync_to_thread=True)
def workspaces_route(
    request: Request, index_path: Path, n: int = Parameter(query="n", default=10000)
) -> dict[str, Any] | Response:
    owner_filter(request, Access.READ)
    return _err(f"n must be >= 0, got {n}") if n < 0 else idx_query.list_workspaces(index_path, n=n)


@get("/api/v1/workspaces/{id:str}", sync_to_thread=True)
def workspace_detail_route(request: Request, index_path: Path, id: str) -> dict[str, Any] | Response:
    owner_filter(request, Access.READ)
    result = idx_query.get_workspace_detail(index_path, id)
    return _err("workspace not found", 404) if result is None else result


@post("/api/v1/tag", status_code=200)
async def tag_write_route(
    request: Request, index_path: Path, annotations_dir: Path, accounts_dir: Path, device: str
) -> dict[str, Any] | Response:
    """Apply, remove, rename, or delete session annotations (writes to annotations.jsonl + live index)."""
    owner_filter(request, Access.ANNOTATE)
    actor = actor_identity(request)
    try:
        body = json.loads(await request.body())
    except (json.JSONDecodeError, ValueError):
        return _err("invalid JSON body")
    if not isinstance(body, dict):
        return _err("request body must be a JSON object")

    action = str(body.get("action", "apply"))
    if action not in _VALID_TAG_ACTIONS:
        return _err(f"unsupported tag action: {action!r}")

    raw_tags = body.get("tags")
    if raw_tags is not None and not isinstance(raw_tags, list):
        return _err("tags must be a list of strings")
    tags = [str(t) for t in raw_tags] if isinstance(raw_tags, list) else []
    entity_id, old_name, new_name, tag_name = (
        body.get("entity_id"),
        body.get("old_name"),
        body.get("new_name"),
        body.get("tag_name"),
    )

    if action in ("apply", "remove") and (not entity_id or not tags):
        return _err(f"action {action!r} requires entity_id and a non-empty tags list")
    if action == "rename" and (not old_name or not new_name):
        return _err("action 'rename' requires old_name and new_name")
    if action == "delete" and not tag_name:
        return _err("action 'delete' requires tag_name")

    def change() -> dict[str, Any]:
        with journal.run("tag", index_path) as run:
            changed = idx_tagmut.apply_tag_mutation(
                index_path=index_path,
                annotations_dir=annotations_dir,
                accounts_dir=accounts_dir,
                device=device,
                actor=actor,
                action=action,
                tags=tags,
                entity_id=str(entity_id) if entity_id is not None else None,
                old_name=str(old_name) if old_name is not None else None,
                new_name=str(new_name) if new_name is not None else None,
                tag_name=str(tag_name) if tag_name is not None else None,
            )
            run.did(changed)
        return changed

    try:
        return await asyncio.to_thread(change)
    except PermissionError as exc:
        raise PermissionDeniedException(str(exc)) from exc
    except idx_query.AmbiguousPrefixError:  # Answered by the app, with what the name fits.
        raise
    except ValueError as exc:
        return _err(str(exc))
    except (FileNotFoundError, LookupError) as exc:
        return _err(_safe_not_found(exc), 404)
