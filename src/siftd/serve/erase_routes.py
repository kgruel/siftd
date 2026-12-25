"""Who the caller is and what they may do, and erasing a conversation for good."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from harnesslog import Harness
from litestar import Request, get, post
from litestar.exceptions import PermissionDeniedException
from litestar.response import Response

from siftd.serve.auth import Access, erased_by, owner_filter, permissions
from siftd.surface import journal
from siftd.surface.erase import CannotErase, Erasure, erase_conversation, plan_erasure


@get("/api/v1/me", sync_to_thread=False)
def me_route(request: Request) -> dict[str, Any]:
    """The caller's name, as ``owner`` has it on their conversations, and what they may do here."""
    return {"name": owner_filter(request, Access.SYNC), "may": permissions(request)}


def _not_erased(exc: Exception) -> Response:
    """The answer to a caller whose conversation it is not, or who asks for one that is not there."""
    if isinstance(exc, PermissionError):
        raise PermissionDeniedException(str(exc)) from exc
    return Response(content={"error": str(exc)}, status_code=404)


@get("/api/v1/conversations/{id:str}/erase")
async def erasure_route(
    request: Request, index_path: Path, legacy_db: Path | None, id: str, agents: bool | None = None
) -> Response:
    """What the POST would meet, for whoever may send it: nobody can take an erasure back, so a page says first who
    else keeps the conversation and whether it can be erased."""
    only_of = owner_filter(request, Access.ERASE)
    try:
        plan = await asyncio.to_thread(
            plan_erasure, id, index_path=index_path, legacy_db=legacy_db, agents=agents, only_of=only_of
        )
    except (PermissionError, FileNotFoundError) as exc:
        return _not_erased(exc)
    return Response(
        content={
            "agents": plan.agents,
            "also_kept_by": list(plan.also_kept_by),
            "refused": plan.refused.to_dict() if plan.refused else None,
        }
    )


@post("/api/v1/conversations/{id:str}/erase", status_code=200)
async def erase_route(
    request: Request,
    index_path: Path,
    vault_dir: Path,
    accounts_dir: Path,
    legacy_db: Path | None,
    device: str,
    own_harnesses: Callable[[], tuple[Harness, ...]],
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

    def erase() -> Erasure:
        with journal.run("erase", index_path) as run:
            done = erase_conversation(
                id,
                index_path=index_path,
                vault_dir=vault_dir,
                accounts_dir=accounts_dir,
                legacy_db=legacy_db,
                device=device,
                agents=agents,
                by=erased_by(request),
                reason=reason,
                only_of=only_of,
                own_harnesses=own_harnesses,
            )
            run.did({"erased": done.ids})
        return done

    try:
        erased = await asyncio.to_thread(erase)
    except CannotErase as exc:
        return Response(content=exc.to_dict(), status_code=409)
    except (PermissionError, FileNotFoundError) as exc:
        return _not_erased(exc)
    return Response(
        content={
            "erased": list(erased.ids),
            "in_old_database": list(erased.in_old_database),
            "also_kept_by": list(erased.also_kept_by),
            "not_captured": [*([device] if erased.not_read else []), *erased.elsewhere],
            "indexed": await updated(),
        }
    )
