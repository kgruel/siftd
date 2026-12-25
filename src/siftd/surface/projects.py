"""Which project things are in, as a person says it and is told: ``siftd project``, and the words for why.

The rule is :mod:`siftd.index.projects`; what is said is kept in the annotation logs (:mod:`siftd.annotations`).
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from faceplate import Answer, BadInput, NotFound, Remainder

from siftd.ids import folder_ref, repository_ref
from siftd.index import tagmut
from siftd.index.projects import BY_A_PERSON, KNOWN
from siftd.index.query import list_projects
from siftd.surface.current import current_session

if TYPE_CHECKING:
    from siftd.surface.ops import CallContext

#: How a person is told by what many conversations are known to be in a project, or are guessed to be.
KNOWN_BY: Mapping[str, str] = {
    "said": "said",
    "place": "by a folder or an address that is in it",
    "agent": "said by an agent, and by no person",
    "repository": "by their repository",
    "sender": "guessed by the conversation that sent them",
    "files": "guessed by the files they worked on",
    "folder": "guessed by their folder, of which no log says that it is a repository",
    "elsewhere": "by what another machine's copy or a server says",
}
_NOT_INDEXED = "it is not all in the index yet; the next 'siftd ingest' brings it there"


def why_there(conversation: Mapping[str, Any]) -> str:
    """Why a conversation is in its project, by what an answer says of it."""
    by, source = conversation.get("project_by"), conversation.get("project_from") or {}
    kind, name = next(iter(source.items()), ("", ""))
    match by:
        case "said":
            return f"said of {name}, which sent it" if kind == "conversation" else "said of it"
        case "place":
            return f"{name} is in it"
        case "agent":
            return f"an agent said it of {name}, which sent it" if kind == "conversation" else "an agent said it"
        case "repository":
            return f"its repository, {name}" if name else "its repository"
        case "sender":
            return f"a guess: {name} sent it"
        case "files":
            return "a guess: most files it worked on are there"
        case "folder":
            return "a guess: its folder, of which no log says that it is a repository"
        case "elsewhere":
            return "by what another machine's copy or a server says"
    return ""


def is_known(conversation: Mapping[str, Any]) -> bool:
    """Whether a server that is sent this project only is sent the conversation, as far as the project decides it."""
    return conversation.get("project_by") in KNOWN


def projects(ctx: CallContext, name: str | None) -> Answer[dict[str, Any]]:
    """The projects, or the one called ``name``."""
    found = list_projects(ctx.index_path, name=name)
    if name is not None and not found["projects"]:
        raise NotFound(f"no project is called {name!r}")
    return Answer(data=found)


def say_project(
    ctx: CallContext,
    project: str | None,
    ids: Sequence[str] = (),
    *,
    folders: Sequence[str] = (),
    repositories: Sequence[str] = (),
) -> Answer[dict[str, Any]]:
    """Say that conversations, folders and repositories are in ``project``; or with None, take back what was said of
    each. The conversation that the command runs in is one of them when ``ctx`` says what it was ``run_from``."""
    own = current_session(ctx.run_from) if ctx.run_from is not None else None
    here = [os.path.abspath(Path(folder).expanduser()) for folder in folders]
    places = [*map(folder_ref, here), *map(repository_ref, repositories)]
    if not (ids or own or places):
        raise BadInput("name what this is about: conversations by ID, --current, --folder PATH or --repo ADDRESS")
    data = tagmut.say_project(
        index_path=ctx.index_path,
        annotations_dir=ctx.annotations_dir,
        accounts_dir=ctx.accounts_dir,
        device=ctx.device,
        actor=ctx.actor,
        project=project,
        conversations=ids,
        own_ref=own,
        places=places,
    )
    about = len(dict.fromkeys(ids)) + bool(own) + len(places)
    told = {**data, "about": about, "folders": len(folders), "repositories": len(repositories)}
    return Answer(data=told, remainder=() if data["indexed"] else (Remainder(kind="not-indexed", note=_NOT_INDEXED),))


def say_project_by_agent(
    ctx: CallContext, conversation: str, project: str | None, *, own: bool = False
) -> Answer[dict[str, Any]]:
    """Say for an agent that one conversation is in ``project``; or with None, take back what agents said of it.
    ``own``: it is named by its whole reference, as one of this machine's that need not be in the index yet.

    It stands wherever the project of the conversation is shown, and is a guess to a server for some projects until a
    person says so too: what an agent has read may have talked it into this. Where a person has put the conversation,
    it stays, and the answer says so. No agent says anything of a folder, a repository or the tags of a project.
    """
    data = tagmut.say_project(
        index_path=ctx.index_path,
        annotations_dir=ctx.annotations_dir,
        accounts_dir=ctx.accounts_dir,
        device=ctx.device,
        actor=ctx.actor,
        project=project,
        conversations=() if own else [conversation],
        own_ref=conversation if own else None,
        by_agent=True,
    )
    notes = [] if data["indexed"] else [Remainder(kind="not-indexed", note=_NOT_INDEXED)]
    for one in data["conversations"]:
        if one["project_by"] in BY_A_PERSON and one["project"] != project:
            note = f"it stays in {one['project']} ({why_there(one)}): a person said so, and only a person changes that"
            notes.append(Remainder(kind="said-by-a-person", note=note))
    return Answer(data={**data, "about": 1, "folders": 0, "repositories": 0}, remainder=tuple(notes))


def tag_project(
    ctx: CallContext, project: str, tags: Sequence[str], action: Literal["apply", "remove"]
) -> Answer[dict[str, Any]]:
    """Tag a project, and with it every conversation in it, now and later; or take a tag off it."""
    data = tagmut.tag_project(
        index_path=ctx.index_path,
        annotations_dir=ctx.annotations_dir,
        accounts_dir=ctx.accounts_dir,
        device=ctx.device,
        actor=ctx.actor,
        project=project,
        tags=tags,
        action=action,
    )
    return Answer(data=data, remainder=() if data["indexed"] else (Remainder(kind="not-indexed", note=_NOT_INDEXED),))


__all__ = ["KNOWN_BY", "is_known", "projects", "say_project", "say_project_by_agent", "tag_project", "why_there"]
