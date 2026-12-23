"""The server's end of a push or a pull: the store of whoever signed in, spoken to over HTTP.

Each route is one step of :class:`siftd.capture.exchange.Side`, and the machine that pushes or pulls makes them. A
caller reaches the store of their own account and no other; without sign-in there is one, the machine's own.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from litestar import Request, get, post, put
from litestar.response import Response
from rawcask import normalize_device

from siftd.capture.exchange import ExchangeError, Store
from siftd.capture.wire import (
    PROTOCOL,
    held_from_json,
    held_to_json,
    parcel_from_json,
    parcel_to_json,
    refusal_to_json,
)
from siftd.paths import account_dirs
from siftd.serve.auth import Access, owner_filter, require_write

#: One line of a session's log is never split, and it may hold a picture.
_MAX_BODY = 1 << 29


class Stores:
    """The stores this server keeps: an account's, or without sign-in the machine's own."""

    def __init__(self, *, vault_dir: Path, annotations_dir: Path, accounts_dir: Path, device: str) -> None:
        self._own = vault_dir, annotations_dir
        self._accounts_dir, self._device = accounts_dir, normalize_device(device)

    def of(self, account: str | None) -> Store:
        vault, annotations = self._own if account is None else account_dirs(self._accounts_dir, account)
        return Store(vault, annotations, self._device)

    def refuse_own_name(self, device: str) -> None:
        """What a log under the server's name says, the server said, whom it was signed in as included."""
        if normalize_device(device) == self._device:
            raise ExchangeError(
                f"this server writes under the name {self._device!r} itself: give your machine another ([device] name "
                "in its config.toml)"
            )


def refused(_request: Any, exc: Any) -> Response:
    """A refusal, in a form that the machine at the other end raises again."""
    body = refusal_to_json(exc)
    return Response(content=body, status_code=400 if body["kind"] == "exchange" else 409)


async def _json(request: Request) -> Any:
    try:
        return json.loads(await request.body())
    except ValueError as exc:
        raise ExchangeError("the request is not JSON") from exc


@get("/api/v1/sync/status", opt={"no_auth": True}, sync_to_thread=False)
def sync_status_route() -> dict[str, Any]:
    """Which exchange this server speaks. A client asks before it sends anything, also one of siftd 0.17."""
    return {"protocol_version": PROTOCOL}


@get("/api/v1/sync/devices")
async def sync_devices_route(request: Request, stores: Stores) -> dict[str, Any]:
    store = stores.of(owner_filter(request, Access.SYNC))
    return {"device": store.device, "devices": await asyncio.to_thread(store.devices)}


@get("/api/v1/sync/devices/{name:str}")
async def sync_held_route(request: Request, stores: Stores, name: str) -> dict[str, Any]:
    """What is held of each log of the device called ``name``."""
    store = stores.of(owner_filter(request, Access.SYNC))
    return held_to_json(await asyncio.to_thread(store.held, name))


@post("/api/v1/sync/devices/{name:str}/lacking", status_code=200, request_max_body_size=_MAX_BODY)
async def sync_lacking_route(request: Request, stores: Stores, name: str) -> dict[str, Any]:
    """Of the logs asked for, by what the caller holds of each: what they lack, as much as goes into one parcel."""
    store = stores.of(owner_filter(request, Access.SYNC))
    theirs = held_from_json(await _json(request))

    def first() -> dict[str, Any]:
        for parcel in store.parcels(name, theirs, lambda log: log in theirs):
            return parcel_to_json(parcel)
        return {"tails": []}

    return await asyncio.to_thread(first)


@post("/api/v1/sync/devices/{name:str}", status_code=200, request_max_body_size=_MAX_BODY)
async def sync_receive_route(request: Request, stores: Stores, name: str, pushed: Callable[[], None]) -> dict[str, Any]:
    """Take a parcel in, or name the chunks that have to come first."""
    store = stores.of(owner_filter(request, Access.SYNC))
    require_write(request)
    stores.refuse_own_name(name)
    parcel = parcel_from_json(await _json(request))
    lacking = await asyncio.to_thread(store.receive, name, parcel)
    if not lacking and parcel.tails:
        pushed()
    return {"lacking": list(lacking)}


@get("/api/v1/sync/chunks/{sha256:str}")
async def sync_chunk_route(request: Request, stores: Stores, sha256: str) -> Response:
    store = stores.of(owner_filter(request, Access.SYNC))
    ((_, packed),) = await asyncio.to_thread(lambda: list(store.chunks([sha256])))
    # It is packed already: said here, so that nothing packs it once more on the way out.
    return Response(content=packed, media_type="application/zstd", headers={"Content-Encoding": "identity"})


@put("/api/v1/sync/chunks/{sha256:str}", status_code=204, request_max_body_size=_MAX_BODY)
async def sync_stage_route(request: Request, stores: Stores, sha256: str) -> None:
    store = stores.of(owner_filter(request, Access.SYNC))
    require_write(request)
    await asyncio.to_thread(store.stage, [(sha256, await request.body())])


SYNC_ROUTES = (
    sync_status_route,
    sync_devices_route,
    sync_held_route,
    sync_lacking_route,
    sync_receive_route,
    sync_chunk_route,
    sync_stage_route,
)
