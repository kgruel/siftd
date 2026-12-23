"""Who the caller is and what they may do, and erasing a conversation for good."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from litestar import Request, get, post
from litestar.exceptions import PermissionDeniedException
from litestar.response import Response

from siftd.index.query import AmbiguousPrefixError
from siftd.serve.auth import Access, erased_by, owner_filter, permissions
from siftd.surface.erase import CannotErase, erase_conversation


@get("/api/v1/me", sync_to_thread=False)
def me_route(request: Request) -> dict[str, Any]:
    """The caller's name, as ``owner`` has it on their conversations, and what they may do here."""
    return {"name": owner_filter(request, Access.SYNC), "may": permissions(request)}


@post("/api/v1/conversations/{id:str}/erase", status_code=200)
async def erase_route(
    request: Request,
    index_path: Path,
    vault_dir: Path,
    accounts_dir: Path,
    device: str,
    updated: Callable[[], Awaitable[bool]],
    id: str,
) -> Response:
    """Erase a conversation from its owner's store. It answers once the index has followed, or has failed to."""
    only_of = owner_filter(request, Access.ERASE)
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError:
        body = None
    agents, reason = (body.get("agents"), body.get("reason", "")) if isinstance(body, dict) else (None, None)
    if not isinstance(reason, str) or not (agents is None or isinstance(agents, bool)):
        return Response(content={"error": 'the body is {"agents"?: true or false, "reason"?: text}'}, status_code=400)
    try:
        erased = await asyncio.to_thread(
            erase_conversation,
            id,
            index_path=index_path,
            vault_dir=vault_dir,
            accounts_dir=accounts_dir,
            device=device,
            agents=agents,
            by=erased_by(request),
            reason=reason,
            only_of=only_of,
        )
    except CannotErase as exc:
        return Response(content=exc.to_dict(), status_code=409)
    except AmbiguousPrefixError:
        raise
    except FileNotFoundError as exc:
        return Response(content={"error": str(exc)}, status_code=404)
    except PermissionError as exc:
        raise PermissionDeniedException(str(exc)) from exc
    return Response(
        content={
            "erased": list(erased.ids),
            "in_old_database": list(erased.in_old_database),
            "indexed": await updated(),
        }
    )
