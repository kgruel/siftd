"""What ``siftd show`` prints of a conversation so that it does not fill the context of the agent that reads it.

A short conversation is printed whole. Of a longer one the outline is, a line for each prompt and one for the reply to
it; and of the turns that are asked for, all but the middle of a very long one. What is left out is counted where it
is missing, so that nobody takes a part for the whole.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

from painted import Block, join_vertical

from siftd.index._rules import cut_line
from siftd.paths import local_tz
from siftd.surface.render import counted, markdown_to_block, render_markdown, text_to_block, tool_text
from siftd.surface.when import told

SHORT = 8_000  # characters of a conversation that is printed whole: some 2,000 tokens
FEW = 3  # turns, of which an outline would say too little
LONG_TURN = 6_000  # characters a turn may have before its middle is left out
LONG_TEXT = 6_000  # characters of a prompt, or of one reply, that are printed
LONG_CALL = 1_500  # characters of what a tool was given, and of what it gave back
_LINE = 110


def _said(block: Mapping[str, Any]) -> str:
    """What a block of a turn says; ``""`` of a tool call."""
    return str(block.get("content") or block.get("text") or "") if block.get("type") != "tool_call" else ""


def _length(turn: Mapping[str, Any]) -> int:
    return len(turn.get("prompt") or "") + sum(len(_said(block)) for block in turn["narrative"])


def _calls(blocks: Iterable[Mapping[str, Any]]) -> str:
    """How many tool calls are among ``blocks``, in words; ``""`` where there are none."""
    count = failed = 0
    for block in blocks:
        if block.get("type") == "tool_call":
            calls = int(block.get("count") or 1)
            count, failed = count + calls, failed + (calls if block.get("status") == "error" else 0)
    return f"{counted(count, 'tool call')}{f', {failed:,} failed' if failed else ''}" if count else ""


def _line(text: str) -> str:
    return cut_line(" ".join(text.split()), _LINE)


def outline(conversation: Mapping[str, Any]) -> list[str]:
    """Each turn by its number, with the first line of its prompt and of the last thing that was replied."""
    lines = []
    width = len(str(conversation["turns"][-1]["turn"]))
    for turn in conversation["turns"]:
        asked = turn.get("prompt") or f"({turn.get('injected') or 'nobody typed anything'})"
        replies = [said for block in turn["narrative"] if block.get("type") == "text" and (said := _said(block))]
        reply = replies[-1] if replies else f"(no reply; {_calls(turn['narrative']) or 'no tool calls'})"
        lines += [f"{turn['turn']:>{width}}  {_line(asked)}", f"{'':{width}}  > {_line(reply)}"]
    return lines


def _cut(text: str, most: int = LONG_TEXT) -> str:
    return text if len(text) <= most else f"{text[:most]} […{len(text) - most:,} more characters]"


def _cut_call(stored: str) -> str:
    """What a tool was given, or gave back, as the index stores it."""
    text = tool_text(stored)
    return stored if len(text) <= LONG_CALL else json.dumps(_cut(text, LONG_CALL))


def _left_out(blocks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The block that stands for ``blocks``."""
    replies = sum(1 for block in blocks if _said(block))
    parts = filter(None, (counted(replies, "reply", "replies") if replies else "", _calls(blocks)))
    return {"type": "text", "content": f"[…{' and '.join(parts) or counted(len(blocks), 'block')} left out]"}


def _shortened_turn(turn: Mapping[str, Any], found: str | None) -> dict[str, Any]:
    blocks = turn["narrative"]
    said = [at for at, block in enumerate(blocks) if _said(block)]
    keep = set(range(len(blocks)))
    if _length({**turn, "prompt": None}) > LONG_TURN and len(said) > 2:
        here = next((nth for nth, at in enumerate(said) if found and blocks[at].get("event_id") == found), None)
        beside = said[max(0, here - 1) : here + 2] if here is not None else []
        keep = {said[0], *beside, said[-1]}

    def kept() -> Iterator[dict[str, Any]]:
        missing: list[Mapping[str, Any]] = []
        for at, block in enumerate(blocks):
            if at not in keep:
                missing.append(block)
                continue
            if missing:
                yield _left_out(missing)
                missing = []
            if text := _said(block):
                yield {**block, "content": _cut(text)}
            else:
                yield {**block, **{part: _cut_call(block[part]) for part in ("input", "result") if block.get(part)}}
        if missing:
            yield _left_out(missing)

    prompt = turn.get("prompt")
    return {**turn, "prompt": _cut(prompt) if prompt else prompt, "narrative": list(kept())}


def shortened(conversation: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """The conversation with its long turns and texts cut, and whether anything was. Where it was asked for around some
    words, the reply that has them is kept (``anchor_event_id``), with the one before it and the one after."""
    turns = [_shortened_turn(turn, conversation.get("anchor_event_id")) for turn in conversation["turns"]]
    return {**conversation, "turns": turns}, turns != list(conversation["turns"])


def _calls_counted(turn: Mapping[str, Any]) -> dict[str, Any]:
    """The turn without its tool calls, and with how many there were."""
    said = [block for block in turn["narrative"] if block.get("type") != "tool_call"]
    return {**turn, "narrative": said, "calls": _calls(turn["narrative"])}


def render_show(conversation: Mapping[str, Any], *, part: bool, full: bool, tools: bool) -> Block:
    """What ``siftd show`` prints of the answer to it. ``part``: some of the turns were asked for, not all. ``tools``:
    with what each tool was given and gave back."""
    sid, turns = str(conversation["id"])[:12], conversation["turns"]
    length = sum(map(_length, turns))
    shown = {**conversation, "started_at": told(conversation.get("started_at"), local_tz(), zone_too=True)}

    def whole(note: str = "") -> Block:
        body = markdown_to_block(render_markdown({"conversation": shown}))
        return join_vertical(body, text_to_block(["", note])) if note else body

    everything = f"--full prints everything, some {max(1, round(length / 4_000)):,},000 tokens."
    if not (full or part) and length > SHORT and len(turns) > FEW:
        shown["turns"] = []
        note = f"An outline, as it is long. A turn, with those beside it: siftd show {sid} --at-turn N. {everything}"
        return join_vertical(whole(), text_to_block(["", *outline(conversation), "", note]))
    if not tools:
        shown["turns"] = list(map(_calls_counted, turns))
    if full:
        return whole()
    shown, cut = shortened(shown)
    note = f"Left out at […]: siftd show {sid} --around WORDS prints the reply that says them. {everything}"
    return whole(note if cut else "")


__all__ = ["LONG_TEXT", "LONG_TURN", "SHORT", "outline", "render_show", "shortened"]
