"""The words of ``siftd tag``, as siftd 0.17 had them, and what they ask of the operation of that name."""

from __future__ import annotations

import argparse
from typing import Any

_WORDS = {"list": 0, "remove": None, "rename": 2, "delete": 1}  # and how many names follow


def add_args(parser: argparse.ArgumentParser) -> None:
    parser.usage = (
        "siftd tag [ID TAG ... | --project NAME TAG ... | list | remove ID TAG ... | rename OLD NEW | delete TAG] "
        "[options]"
    )
    parser.add_argument(
        "words", nargs="*", metavar="ID TAG", help="A conversation and the tags to put on it, or one of the words above"
    )
    parser.add_argument(
        "--current",
        action="store_true",
        help="In place of an ID: the conversation this command runs in, by what Claude Code, Codex, Pi, Antigravity or "
        "Copilot CLI says in the environment; for an agent another one sent out, that other one's",
    )
    parser.add_argument(
        "--project",
        dest="tagged_project",
        metavar="NAME",
        help="In place of an ID: a project, and with it every conversation in it, now and later; one that you take a "
        "tag off by itself goes without it",
    )
    parser.add_argument("--force", action="store_true", help="Delete a tag also where conversations have it")


def asked(words: list[str], *, current: bool, project: str | None, force: bool) -> dict[str, Any]:
    """What the words ask. ValueError where they are not as the usage has them."""
    named = "--current" if current else "--project" if project is not None else None  # in place of an ID
    word, *names = words or ["" if named else "list"]
    if word in _WORDS and _WORDS[word] not in (None, len(names)):
        raise ValueError(f"`siftd tag {word}` takes {_WORDS[word] or 'no'} name{'s' * (_WORDS[word] != 1)}")
    if word in _WORDS and word != "remove" and named:
        of = "one conversation" if current else "one project"
        raise ValueError(f"{named} is for the tags of {of}, and `siftd tag {word}` is about all of them")
    match word:
        case "list":
            return {}
        case "rename":
            return {"action": word, "old_name": names[0], "new_name": names[1]}
        case "delete":
            return {"action": word, "tag_name": names[0], "force": force}
        case "remove":
            action = {"action": word}
        case _:
            action, names = {}, words
    if project is not None and not names:
        raise ValueError(f"say which tag: `siftd tag --project {project} review`")
    if len(names) < (1 if named else 2):
        raise ValueError(
            "say which conversation, and which tag: `siftd tag ID review`, or `siftd tag --current review` for this one"
        )
    return action | ({"tags": names} if named else {"entity_id": names[0], "tags": names[1:]})
