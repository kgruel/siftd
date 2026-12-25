"""How much of a conversation, or of a list of them, one answer to an agent has room for.

An answer fills the context of whoever reads it, and a client cuts one that is too long wherever it happens to be. So
each has a limit (:data:`MOST`); what does not fit is left out whole, a row, a turn or the middle of a long one, and
named with what asks for it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from faceplate import Remainder

from siftd.index._rules import cut_line
from siftd.paths import local_tz
from siftd.surface.outline import LONG_CALL, calls_counted, cut, outline, shortened
from siftd.surface.render import tool_text
from siftd.surface.when import told

#: Characters an answer has room for of what was asked for. With what stands around that it stays under 40,000, some
#: 10,000 tokens, which is where the first clients cut what a tool says.
MOST = 36_000
_ONE_CALL = 160  # characters of a tool call where each has one line


def size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False))


def without_nothing(row: Mapping[str, Any]) -> dict[str, Any]:
    """A row without what it has nothing to say of."""
    return {key: value for key, value in row.items() if value not in (None, "", [], ())}


def that_fit(rows: Sequence[dict[str, Any]], *, most: int = MOST) -> list[dict[str, Any]]:
    """The first of ``rows``, as many as an answer has room for, and one at least."""
    kept: list[dict[str, Any]] = []
    for row in rows:
        most -= size(row)
        if kept and most < 0:
            break
        kept.append(row)
    return kept


def _call_said(block: Mapping[str, Any], *, full: bool) -> str | dict[str, Any]:
    """A tool call: in one line, or with what it was given and gave back."""
    given = tool_text(str(block["input"])) if block.get("input") else ""
    failed = "" if block.get("status") != "error" else " (failed)"
    agent = block.get("agent_id")  # what a call sent out has a conversation of its own
    if not full:
        line = f"[{block.get('name')}{failed}] {cut_line(' '.join(given.split()), _ONE_CALL)}".rstrip()
        return f"{line} -> {agent}" if agent else line
    gave = tool_text(str(block["result"])) if block.get("result") else ""
    return without_nothing(
        {
            "tool": f"{block.get('name')}{failed}",
            "agent": agent,
            "given": cut(given, LONG_CALL),
            "gave": cut(gave, LONG_CALL),
        }
    )


def _turn(turn: Mapping[str, Any], *, full: bool) -> dict[str, Any]:
    said = [
        _call_said(block, full=full) if block.get("type") == "tool_call" else str(block.get("content") or "")
        for block in turn["narrative"]
    ]
    return without_nothing(
        {
            "turn": turn["turn"],
            "at": told(turn.get("timestamp"), local_tz()),
            "prompt": turn.get("prompt"),
            "not_typed": None if turn.get("prompt") else turn.get("injected"),
            "said": _middle_out(said),
            "tool_calls": turn.get("calls"),
        }
    )


def _middle_out(said: list[Any], *, most: int = MOST // 2) -> list[Any]:
    """What was said in a turn; of one that would fill an answer by itself, its beginning and its end."""
    if size(said) <= most:
        return said
    first = that_fit(said, most=most // 2)
    last = that_fit(said[: len(first) - 1 : -1], most=most // 2)[::-1]
    missing = len(said) - len(first) - len(last)
    return [*first, f"[…{missing:,} more left out here]", *last] if missing > 0 else said


def _from(turns: Sequence[Mapping[str, Any]]) -> str:
    return f"{turns[0]['turn']}:{turns[-1]['turn']}"


def _as_many_as_fit(turns: list[dict[str, Any]], at: int) -> tuple[list[dict[str, Any]], tuple[Remainder, ...]]:
    """The turns around ``at`` that an answer has room for, and which are left out."""
    nearest = sorted(turns, key=lambda turn: abs(turn["turn"] - at))
    kept = sorted(that_fit(nearest), key=lambda turn: turn["turn"])
    before = [turn for turn in turns if turn["turn"] < kept[0]["turn"]]
    after = [turn for turn in turns if turn["turn"] > kept[-1]["turn"]]
    left = " and ".join(f'turns="{_from(part)}"' for part in (before, after) if part)
    return kept, (Remainder("more", f"there was no room for all: ask for {left} too"),) if left else ()


def turns_that_fit(
    conversation: Mapping[str, Any], *, tools: str, at: int, around: str
) -> tuple[list[dict[str, Any]], tuple[Remainder, ...]]:
    """The turns of ``conversation``, those next to turn ``at`` first where there is not room for all; or next to the
    one that was found by the words it was asked for ``around``."""
    turns = conversation["turns"]
    found = conversation.get("anchor_event_id")
    for turn in turns if found else ():
        if found in (turn.get("prompt_id"), *(block.get("event_id") for block in turn["narrative"])):
            at = turn["turn"]
    if tools == "count":
        turns = list(map(calls_counted, turns))
    short, _ = shortened({**conversation, "turns": turns}, around=around)
    kept, notes = _as_many_as_fit([_turn(turn, full=tools == "full") for turn in short["turns"]], at)
    if "[…" in json.dumps(kept, ensure_ascii=False):
        notes += (Remainder("cut", "left out where it says […]: around=WORDS reads the part that says them"),)
    return kept, notes


def outline_that_fits(conversation: Mapping[str, Any]) -> tuple[str, tuple[Remainder, ...]]:
    """A line for each prompt and one for the reply to it: of a very long conversation, those of its beginning and more
    of its end, which is where one goes on."""
    lines = outline(conversation)
    note = "an outline, as it is long: at_turn=N reads a turn and those beside it, around=WORDS the one that says them"
    first, room, last = lines[:20], MOST - sum(map(size, lines[:20])), len(lines)
    while last > len(first) and (room := room - size(lines[last - 1])) > 0:
        last -= 1
    last += last % 2  # a prompt and the reply to it stay together
    missing = lines[len(first) : last]
    if missing:
        begins = conversation["turns"][len(first) // 2]["turn"]
        note += f"; turns {begins} to {begins + len(missing) // 2 - 1} are not in it"
    return "\n".join([*first, *(["…"] if missing else []), *lines[last:]]), (Remainder("outline", note),)


__all__ = ["MOST", "outline_that_fits", "size", "that_fit", "turns_that_fit", "without_nothing"]
