"""Which project things are in: the list, and a route for each thing a person says of it. They say it of their own
conversations, and of the folders and repositories that these ran in; nobody says it for another, not even an admin."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from litestar import Request, get, post
from litestar.exceptions import PermissionDeniedException
from litestar.params import Parameter
from litestar.response import Response

from siftd.ids import folder_ref, repository_ref
from siftd.index.query import AmbiguousPrefixError, list_projects
from siftd.index.tagmut import if_said_of, say_project, tag_project
from siftd.serve.auth import Access, actor_identity, owner_filter
from siftd.surface import journal


@get("/api/v1/projects", sync_to_thread=True)
def projects_route(
    request: Request,
    index_path: Path,
    requested_owner: str | None = Parameter(query="owner", default=None),
) -> dict[str, Any]:
    """Every project: how many conversations it has, by what these are known to be in it, and what is said of it."""
    return list_projects(index_path, owner=owner_filter(request, Access.READ, requested_owner))


async def _body(request: Request) -> dict[str, Any]:
    try:
        body = json.loads(await request.body())
    except ValueError as exc:
        raise ValueError("the body is not JSON") from exc
    if not isinstance(body, dict):
        raise ValueError("the body must be a JSON object")
    return body


def _project(body: dict[str, Any]) -> str | None:
    """The project that a body names, None where it says null: then what was said is taken back."""
    if "project" not in body or not (body["project"] is None or isinstance(body["project"], str)):
        raise ValueError("project must be a name, or null to take back what was said")
    return body["project"]


def _texts(body: dict[str, Any], key: str) -> list[str]:
    said = body.get(key)
    if not isinstance(said, list) or not said or not all(isinstance(one, str) and one for one in said):
        raise ValueError(f"{key} must be a list of texts, and not empty")
    return said


async def _said(
    say: partial[dict[str, Any]], pushed: Callable[[], None], *, of_tags: bool = False
) -> dict[str, Any] | Response:
    """Do it, and have the rest of the index follow in its own time: the atlas goes by projects too. A project's name is
    no secret in the log of what siftd did, and what it is tagged is."""
    project = say.keywords["project"]

    def logged() -> dict[str, Any]:
        what = "tag" if of_tags else "project" if project is None else f"project {project}"
        with journal.run(what, say.keywords["index_path"]) as run:
            told = say()
            run.did(told if of_tags else {"said_of": told["changed"], "moved": told["moved"]})
        return told

    try:
        told = await asyncio.to_thread(logged)
    except PermissionError as exc:
        raise PermissionDeniedException(str(exc)) from exc
    except AmbiguousPrefixError:  # Answered by the app, with what the name fits.
        raise
    except FileNotFoundError as exc:
        return Response(content={"error": str(exc)}, status_code=404)
    pushed()
    return told


@post("/api/v1/projects/conversations", status_code=200)
async def project_conversations_route(
    request: Request, stores: dict[str, Any], pushed: Callable[[], None]
) -> dict[str, Any] | Response:
    """``{"conversations": [ID, ...], "project": NAME or null}``: said of all of them, or of none when one is not there
    or is somebody else's."""
    only_of = owner_filter(request, Access.PROJECT)
    body = await _body(request)
    say = partial(
        say_project,
        **stores,
        actor=actor_identity(request),
        project=_project(body),
        conversations=_texts(body, "conversations"),
        only_of=only_of,
    )
    return await _said(say, pushed)


@post("/api/v1/projects/places", status_code=200)
async def project_places_route(
    request: Request, stores: dict[str, Any], pushed: Callable[[], None]
) -> dict[str, Any] | Response:
    """``{"folder": PATH, "project": NAME or null}``, or with ``"repository": ADDRESS``: said of every conversation of
    theirs that ran there or below it, now and later. With ``"dry_run": true`` nothing is said, and the answer is how
    many would move, from which projects, and how many ran there."""
    only_of = owner_filter(request, Access.PROJECT)
    body = await _body(request)
    folder, repository = body.get("folder"), body.get("repository")
    if isinstance(folder, str) == isinstance(repository, str):
        raise ValueError("name a folder or a repository, one of them")
    if not isinstance(dry_run := body.get("dry_run", False), bool):
        raise ValueError("dry_run must be true or false")
    place = folder_ref(folder) if isinstance(folder, str) else repository_ref(str(repository))
    said: dict[str, Any] = {**stores, "actor": actor_identity(request), "project": _project(body), "only_of": only_of}
    if dry_run:
        return await asyncio.to_thread(if_said_of, place, **said)
    return await _said(partial(say_project, **said, places=[place]), pushed)


@post("/api/v1/projects/tags", status_code=200)
async def project_tags_route(
    request: Request, stores: dict[str, Any], pushed: Callable[[], None]
) -> dict[str, Any] | Response:
    """``{"project": NAME, "tags": [TAG, ...], "action"?: "apply" or "remove"}``: on every conversation of theirs that
    is in the project, now and later."""
    only_of = owner_filter(request, Access.PROJECT)
    body = await _body(request)
    project, action = _project(body), body.get("action", "apply")
    if project is None or action not in ("apply", "remove"):
        raise ValueError('name a project, and the action "apply" or "remove"')
    say = partial(
        tag_project,
        **stores,
        actor=actor_identity(request),
        project=project,
        tags=_texts(body, "tags"),
        action=action,
        only_of=only_of,
    )
    return await _said(say, pushed, of_tags=True)


PROJECT_ROUTES = (projects_route, project_conversations_route, project_places_route, project_tags_route)
