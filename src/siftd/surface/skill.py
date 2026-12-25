"""The skill that tells an agent how to use siftd (``data/SKILL.md``), and where the harnesses look for it.

A file is siftd's to replace only while it says, byte for byte, what some release of siftd wrote there. Any other is
somebody's own by now, and stays. So nothing is noted down about what was written where, and the text, which costs
every agent that loads it, says nothing of its version.
"""

from __future__ import annotations

import hashlib
import importlib.resources
import os
from pathlib import Path
from typing import Literal

# The SHA-256 of every text the skill has had. One that has been in a release stays here for good; it is how a later
# siftd knows the file for its own.
WRITTEN = frozenset(
    {
        "3e3a6552ab3564a3c8d98938d115ffa8471bc0a64bc45fd819ad04ea62d47c17",  # up to 0.9.1
        "cd48745a5b280e0390e9180b3928a5f5cbdac4f2d60c05d9ec4f6a95b4018e04",  # 0.10.0
        "5a686e73f8114959ea3e0034cb514e536f34b3f3f7f91efe34b11ac7aeb3eebf",  # up to 0.12.4
        "0a5f419f44a90153b146605085c8bc1002fc078b98bb8235c45201ea6d9b43dc",  # up to 0.17.2
        "c7aa64dc2c21c9fd3474e407fa9620517e2b5eebbfda7693c50a97ec04868cf1",  # 0.18.0
    }
)
State = Literal["missing", "current", "older", "changed"]


def skill_text() -> str:
    return importlib.resources.files("siftd").joinpath("data/SKILL.md").read_text(encoding="utf-8")


def skill_folders() -> tuple[Path, ...]:
    """The folders of skills to put it in. Codex, Pi, OpenCode, Copilot CLI, Gemini CLI and Antigravity all read the
    first; Claude Code reads its own alone, which is there where Claude Code is."""
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser()
    return (Path("~/.agents/skills").expanduser(), *((claude / "skills",) if claude.is_dir() else ()))


def skill_file(folder: Path) -> Path:
    return folder / "siftd" / "SKILL.md"


def skill_state(folder: Path) -> State:
    """What stands in ``folder``: this siftd's text, one that another siftd wrote, or one that somebody changed."""
    try:
        there = skill_file(folder).read_bytes()
    except FileNotFoundError:
        return "missing"
    if there == skill_text().encode():
        return "current"
    return "older" if hashlib.sha256(there).hexdigest() in WRITTEN else "changed"


def put_skill(folder: Path) -> State:
    """Write the skill into ``folder``, unless somebody changed what stands there. Answers with what stood there."""
    if (before := skill_state(folder)) in ("missing", "older"):
        path = skill_file(folder)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(skill_text(), encoding="utf-8")
    return before


__all__ = ["WRITTEN", "State", "put_skill", "skill_file", "skill_folders", "skill_state", "skill_text"]
