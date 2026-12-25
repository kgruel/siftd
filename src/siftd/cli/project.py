"""``siftd project``: list the projects, and say which one conversations, folders and repositories are in."""

from __future__ import annotations

import argparse
import re
from typing import Any

from faceplate import Answer, BadInput

from siftd.surface import journal
from siftd.surface.ops import CallContext
from siftd.surface.projects import projects, say_project

_AN_ID = re.compile(r"s_[a-z2-7]{24}")
_DESCRIPTION = (
    "With nothing named, list the projects, or with a NAME alone that one: how many conversations each has, by what "
    "they are known to be in it, its tags, and the folders and repositories that are in it. With conversations, "
    "folders or repositories, say that these are in the project NAME; it need not be there yet. A conversation is in "
    "one project at most. What you say of it counts first, then the nearest folder over where it ran that you say "
    "something of, then the address of its repository. Where you say nothing, its project is the one an agent said "
    "over MCP, else its repository, and else a guess: the list says which. `siftd tag --project NAME TAG` tags a "
    "project, and with it every conversation in it, also those that come later."
)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.description = _DESCRIPTION
    parser.add_argument(
        "words",
        nargs="*",
        metavar="NAME ID",
        help="The project, and the conversations that are in it; with --forget the conversations alone",
    )
    parser.add_argument(
        "--current",
        action="store_true",
        help="The conversation this command runs in, as `siftd tag --current` finds it",
    )
    parser.add_argument(
        "--folder",
        action="append",
        default=[],
        metavar="PATH",
        help="Every conversation that runs in this folder or below it, now and later; may be given again",
    )
    parser.add_argument(
        "--repo",
        action="append",
        default=[],
        metavar="ADDRESS",
        help="Every conversation in this repository, as in github.com/acme/api, or in all of github.com/acme; may be "
        "given again",
    )
    parser.add_argument(
        "--forget",
        action="store_true",
        help="Take back what was said of these: each is then in the project that it would be in without that",
    )


def answer(ns: argparse.Namespace, ctx: CallContext) -> Answer[dict[str, Any]]:
    named = bool(ns.current or ns.folder or ns.repo)
    if ns.forget:
        return _say(ctx, None, ns.words, ns)
    if len(ns.words) < 2 and not named:
        return projects(ctx, ns.words[0] if ns.words else None)
    if not ns.words:
        raise BadInput("say which project these are in: siftd project NAME, or --forget to take back what was said")
    if _AN_ID.fullmatch(ns.words[0]):
        raise BadInput(f"{ns.words[0]} is a conversation: the name of the project comes first, siftd project NAME ID")
    return _say(ctx, ns.words[0], ns.words[1:], ns)


def _say(ctx: CallContext, project: str | None, ids: list[str], ns: argparse.Namespace) -> Answer[dict[str, Any]]:
    with journal.run("project" if project is None else f"project {project}", ctx.index_path) as run:
        said = say_project(ctx, project, ids, folders=ns.folder, repositories=ns.repo)
        run.did({"said_of": said.data["changed"], "moved": said.data["moved"]}, said.remainder)
    return said


__all__ = ["add_arguments", "answer"]
