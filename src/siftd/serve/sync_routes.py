"""Push and pull over HTTP: each route is one step of an exchange with the store of whoever signed in
(:mod:`siftd.surface.sync_desk`)."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any, BinaryIO

from litestar import Request, get, post, put
from litestar.response import Response, Stream

from siftd.serve.auth import Access, owner_filter, require_write
from siftd.surface import journal
from siftd.surface.sync_desk import (
    MAX_PACKED,
    MAX_PARCEL,
    MAX_QUESTION,
    PROTOCOL,
    ExchangeError,
    Moved,
    SyncDesk,
    device_named,
    refusal_to_json,
)

SENT_WITHIN, AT_LEAST = 300.0, 1 << 16  # seconds, and bytes a second that a large chunk may take longer for


class Turns:
    """Who may take a step of an exchange now. A step may unpack 256 MB, or read JSON that takes twenty times its size
    in memory, and holds a thread meanwhile. So each account takes two at a time, however many it asks for, and nobody
    waits for another account's."""

    def __init__(self) -> None:
        self._of: dict[str | None, asyncio.Semaphore] = {}

    def of(self, account: str | None) -> asyncio.Semaphore:
        return self._of.setdefault(account, asyncio.Semaphore(2))


class Incoming:
    """What comes in of each push, for the log of what siftd did. A push is one request after the other, and nobody
    says which is the last: it is over once nothing has come for ``quiet`` seconds."""

    def __init__(self, index_path: Path, *, quiet: float = 15.0) -> None:
        self._index_path, self._quiet = index_path, quiet
        self._of: dict[str, tuple[journal.Run, Moved, asyncio.TimerHandle]] = {}
        self._staged: dict[str | None, int] = {}  # of each account, since the last of its logs came that name chunks

    def staged(self, account: str | None, size: int) -> None:
        """A chunk came. It does not say of which machine it is: the logs do, which come after it."""
        self._staged[account] = self._staged.get(account, 0) + size

    def came(self, account: str | None, device: str, moved: Moved) -> None:
        """To be called on the server's event loop."""
        what = f"receive from {device_named(device)}{journal.whose(account)}"
        run, before, timer = self._of.get(what) or (journal.Run(what, self._index_path), Moved(), None)
        if timer is not None:
            timer.cancel()
        moved += before + Moved(size=self._staged.pop(account, 0))
        run.did({"sessions": moved.sessions, "erasures": moved.erasures, "size": moved.size})
        self._of[what] = run, moved, asyncio.get_running_loop().call_later(self._quiet, self._over, what)

    def refused(self, account: str | None, device: str, why: ExchangeError) -> None:
        what = f"receive from {device_named(device)}{journal.whose(account)}"
        journal.not_begun(what, journal.why(why), self._index_path)

    def _over(self, what: str) -> None:
        run, _, timer = self._of.pop(what)
        timer.cancel()
        run.write()

    @contextlib.asynccontextmanager
    async def running(self, _app: Any) -> AsyncIterator[None]:
        """While the server runs: what has come by its end is said then."""
        try:
            yield
        finally:
            for what in list(self._of):
                self._over(what)


def refused(_request: Any, exc: Any) -> Response:
    """A refusal, in a form that the machine at the other end raises again."""
    body = refusal_to_json(exc)
    return Response(content=body, status_code=400 if body["kind"] == "exchange" else 409)


async def _json(request: Request) -> Any:
    """The body, read on another thread: a parcel is megabytes, and everybody else would wait. A machine that falls
    asleep while it sends one keeps its turn no longer than it would wait itself."""
    try:
        async with asyncio.timeout(SENT_WITHIN):
            body = await request.body()
    except TimeoutError as exc:
        raise ExchangeError(f"the request did not arrive in {SENT_WITHIN:.0f} s") from exc
    try:
        return await asyncio.to_thread(json.loads, body)
    except (ValueError, RecursionError) as exc:
        raise ExchangeError("the request is not JSON") from exc


@get("/api/v1/sync/status", opt={"no_auth": True}, sync_to_thread=False)
def sync_status_route() -> dict[str, Any]:
    """Which exchange this server speaks. A client asks before it sends anything, also one of siftd 0.17."""
    return {"protocol_version": PROTOCOL}


@get("/api/v1/sync/devices")
async def sync_devices_route(request: Request, sync_desk: SyncDesk, turns: Turns) -> dict[str, Any]:
    account = owner_filter(request, Access.SYNC)
    async with turns.of(account):
        return await asyncio.to_thread(sync_desk.devices, account)


@get("/api/v1/sync/devices/{name:str}")
async def sync_held_route(request: Request, sync_desk: SyncDesk, turns: Turns, name: str) -> dict[str, Any]:
    account = owner_filter(request, Access.SYNC)
    async with turns.of(account):
        return await asyncio.to_thread(sync_desk.held, account, name)


@post("/api/v1/sync/devices/{name:str}/lacking", status_code=200, request_max_body_size=MAX_QUESTION)
async def sync_lacking_route(request: Request, sync_desk: SyncDesk, turns: Turns, name: str) -> dict[str, Any]:
    account = owner_filter(request, Access.SYNC)
    async with turns.of(account):
        return await asyncio.to_thread(sync_desk.lacking, account, name, await _json(request))


@post("/api/v1/sync/devices/{name:str}", status_code=200, request_max_body_size=MAX_PARCEL)
async def sync_receive_route(
    request: Request, sync_desk: SyncDesk, turns: Turns, name: str, pushed: Callable[[], None], incoming: Incoming
) -> dict[str, Any]:
    account = owner_filter(request, Access.SYNC)
    require_write(request)
    async with turns.of(account):
        try:
            answer, came_in = await asyncio.to_thread(sync_desk.receive, account, name, await _json(request))
        except ExchangeError as exc:
            incoming.refused(account, name, exc)
            raise
    if came_in:
        pushed()
        incoming.came(account, name, came_in)
    return answer


@get("/api/v1/sync/chunks/{sha256:str}")
async def sync_chunk_route(request: Request, sync_desk: SyncDesk, sha256: str) -> Response:
    packed = await asyncio.to_thread(sync_desk.open_chunk, owner_filter(request, Access.SYNC), sha256)
    # It is packed already: said here, so that nothing packs it once more on the way out.
    return Stream(_pieces(packed), media_type="application/zstd", headers={"Content-Encoding": "identity"})


def _pieces(file: BinaryIO) -> Iterator[bytes]:
    with file:
        while piece := file.read(1 << 20):
            yield piece


@put("/api/v1/sync/chunks/{sha256:str}", status_code=204, request_max_body_size=MAX_PACKED)
async def sync_stage_route(
    request: Request, sync_desk: SyncDesk, turns: Turns, incoming: Incoming, sha256: str
) -> None:
    """A chunk that a log will name. It has no turn to wait for, and takes nobody else's; one that is left half sent
    takes room from the others of its account, and for so long only."""
    account = owner_filter(request, Access.SYNC)
    require_write(request)
    arriving, size = await asyncio.to_thread(sync_desk.arriving, account, sha256), 0
    try:
        async with asyncio.timeout(SENT_WITHIN) as sent_by:
            async for piece in request.stream():
                await asyncio.to_thread(arriving.write, piece)
                sent_by.reschedule((sent_by.when() or 0) + len(piece) / AT_LEAST)
                size += len(piece)
        async with turns.of(account):
            await asyncio.to_thread(arriving.keep)
        incoming.staged(account, size)
    except TimeoutError as exc:
        raise ExchangeError("the chunk did not arrive in time") from exc
    finally:
        arriving.discard()


SYNC_ROUTES = (
    sync_status_route,
    sync_devices_route,
    sync_held_route,
    sync_lacking_route,
    sync_receive_route,
    sync_chunk_route,
    sync_stage_route,
)
