"""Push and pull over HTTP: each route is one step of an exchange with the store of whoever signed in
(:mod:`siftd.surface.sync_desk`)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

from litestar import Request, get, post, put
from litestar.response import Response

from siftd.serve.auth import Access, owner_filter, require_write
from siftd.surface.sync_desk import PROTOCOL, ExchangeError, SyncDesk, refusal_to_json

#: One line of a session's log is never split, and it may hold a picture.
_MAX_BODY = 1 << 29


def refused(_request: Any, exc: Any) -> Response:
    """A refusal, in a form that the machine at the other end raises again."""
    body = refusal_to_json(exc)
    return Response(content=body, status_code=400 if body["kind"] == "exchange" else 409)


async def _json(request: Request) -> Any:
    """The body, read on another thread: a parcel is megabytes, and everybody else would wait."""
    try:
        return await asyncio.to_thread(json.loads, await request.body())
    except (ValueError, RecursionError) as exc:
        raise ExchangeError("the request is not JSON") from exc


@get("/api/v1/sync/status", opt={"no_auth": True}, sync_to_thread=False)
def sync_status_route() -> dict[str, Any]:
    """Which exchange this server speaks. A client asks before it sends anything, also one of siftd 0.17."""
    return {"protocol_version": PROTOCOL}


@get("/api/v1/sync/devices")
async def sync_devices_route(request: Request, sync_desk: SyncDesk) -> dict[str, Any]:
    return await asyncio.to_thread(sync_desk.devices, owner_filter(request, Access.SYNC))


@get("/api/v1/sync/devices/{name:str}")
async def sync_held_route(request: Request, sync_desk: SyncDesk, name: str) -> dict[str, Any]:
    return await asyncio.to_thread(sync_desk.held, owner_filter(request, Access.SYNC), name)


@post("/api/v1/sync/devices/{name:str}/lacking", status_code=200, request_max_body_size=_MAX_BODY)
async def sync_lacking_route(request: Request, sync_desk: SyncDesk, name: str) -> dict[str, Any]:
    account = owner_filter(request, Access.SYNC)
    return await asyncio.to_thread(sync_desk.lacking, account, name, await _json(request))


@post("/api/v1/sync/devices/{name:str}", status_code=200, request_max_body_size=_MAX_BODY)
async def sync_receive_route(
    request: Request, sync_desk: SyncDesk, name: str, pushed: Callable[[], None]
) -> dict[str, Any]:
    account = owner_filter(request, Access.SYNC)
    require_write(request)
    answer, came_in = await asyncio.to_thread(sync_desk.receive, account, name, await _json(request))
    if came_in:
        pushed()
    return answer


@get("/api/v1/sync/chunks/{sha256:str}")
async def sync_chunk_route(request: Request, sync_desk: SyncDesk, sha256: str) -> Response:
    packed = await asyncio.to_thread(sync_desk.chunk, owner_filter(request, Access.SYNC), sha256)
    # It is packed already: said here, so that nothing packs it once more on the way out.
    return Response(content=packed, media_type="application/zstd", headers={"Content-Encoding": "identity"})


@put("/api/v1/sync/chunks/{sha256:str}", status_code=204, request_max_body_size=_MAX_BODY)
async def sync_stage_route(request: Request, sync_desk: SyncDesk, sha256: str) -> None:
    account = owner_filter(request, Access.SYNC)
    require_write(request)
    await asyncio.to_thread(sync_desk.stage, account, sha256, await request.body())


SYNC_ROUTES = (
    sync_status_route,
    sync_devices_route,
    sync_held_route,
    sync_lacking_route,
    sync_receive_route,
    sync_chunk_route,
    sync_stage_route,
)
