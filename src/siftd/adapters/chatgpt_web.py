"""Decoder for ChatGPT web conversations stored in siftd's acquisition mirror."""

from __future__ import annotations

import json
from collections.abc import Iterable

from siftd.adapters import web_mirror
from siftd.adapters.records import (
    Ignored,
    PromptRec,
    Record,
    ResponseRec,
    Session,
    ToolCallRec,
    ToolResultRec,
    Unknown,
)
from siftd.adapters.web_mirror import object_or_empty as _object
from siftd.adapters.web_tool_aliases import CHATGPT_WEB_TOOL_ALIASES
from siftd.domain import ContentBlock, Source

ADAPTER_INTERFACE_VERSION = 2
SUPPORT_TIER = "contrib"
SUPPORTS_PEEK = False
NAME = "chatgpt_web"
# ``data_dir`` is XDG-sensitive; resolve it in default_locations()/discover(),
# not while the adapter registry imports this module.
DEFAULT_LOCATIONS: list[str] = []
DEDUP_STRATEGY = "file"
HARNESS_SOURCE = "openai"
TOOL_ALIASES = CHATGPT_WEB_TOOL_ALIASES


def default_locations() -> list[str]:
    """Return the mirror root for the current XDG data directory."""
    DEFAULT_LOCATIONS[:] = web_mirror.default_locations(NAME)
    return DEFAULT_LOCATIONS


def discover(locations=None) -> Iterable[Source]:
    return web_mirror.discover(locations or default_locations())


def can_handle(source: Source) -> bool:
    return web_mirror.can_handle(source, NAME)


def read(source: Source):
    return read_envelope(json.loads(source.as_path.read_text(encoding="utf-8")))


def read_envelope(envelope: dict):
    """Yield the active ancestry in event order, then every off-branch node.

    Mirror serialization is not an event-order contract: mapping keys may be
    sorted or otherwise reordered. The parent chain from ``current_node`` is
    the provider's explicit ordering, and inactive nodes follow only so the
    decoder can account for them in the disposition ledger.
    """
    conversation = _object(envelope.get("conversation"))
    mapping = _object(conversation.get("mapping"))

    roots = [key for key, node in mapping.items() if isinstance(node, dict) and node.get("parent") is None]
    if len(roots) > 1:
        raise ValueError("invalid ChatGPT message tree: multiple roots")

    active_reversed: list[str] = []
    seen: set[str] = set()
    node_id = conversation.get("current_node")
    while node_id is not None:
        if not isinstance(node_id, str) or node_id not in mapping or node_id in seen:
            raise ValueError("invalid ChatGPT active branch: dangling or cyclic parent link")
        seen.add(node_id)
        active_reversed.append(node_id)
        node = mapping[node_id]
        if not isinstance(node, dict):
            raise ValueError("invalid ChatGPT active branch node")
        node_id = node.get("parent")

    active_order = list(reversed(active_reversed))
    for current_id in active_order:
        yield {
            "node_id": current_id,
            "node": mapping[current_id],
            "active": True,
            "conversation": conversation,
            "envelope": envelope,
        }

    # Inactive order carries no conversational meaning. Sort it so ledger
    # output is deterministic across serializers.
    for current_id in sorted(set(mapping) - seen):
        yield {
            "node_id": current_id,
            "node": mapping[current_id],
            "active": False,
            "conversation": conversation,
            "envelope": envelope,
        }


def _timestamp(value: object) -> str | None:
    return web_mirror.timestamp(value, epoch=True)


def _text_parts(content: dict) -> tuple[str, list[Ignored]]:
    """Decode string parts and name any text-content part we cannot decode."""
    if "parts" not in content:
        return "", [Ignored(reason="content:parts:missing")]
    parts = content["parts"]
    if parts is None:
        return "", [Ignored(reason="content:parts:null")]
    if not isinstance(parts, list):
        return "", [Ignored(reason="content:parts:invalid")]

    text: list[str] = []
    ignored: list[Ignored] = []
    for part in parts:
        if isinstance(part, str):
            text.append(part)
        elif isinstance(part, (int, float)) and not isinstance(part, bool):
            text.append(str(part))
        else:
            part_type = None
            if isinstance(part, dict):
                part_type = part.get("content_type") or part.get("type")
            suffix = part_type if isinstance(part_type, str) and part_type else "unknown"
            ignored.append(Ignored(reason=f"content:part:{suffix}"))
    return "\n".join(text), ignored


def _thought_blocks(content: dict) -> tuple[list[ContentBlock], list[Ignored]]:
    """Preserve observed ``thoughts[].content`` and ``summary`` as thinking."""
    if "thoughts" not in content:
        return [], [Ignored(reason="content:thoughts:missing")]
    thoughts = content["thoughts"]
    if thoughts is None:
        return [], [Ignored(reason="content:thoughts:null")]
    if not isinstance(thoughts, list):
        return [], [Ignored(reason="content:thoughts:invalid")]

    blocks: list[ContentBlock] = []
    ignored: list[Ignored] = []
    for thought in thoughts:
        if not isinstance(thought, dict):
            ignored.append(Ignored(reason="content:thoughts:item:invalid"))
            continue
        detail = thought.get("content")
        summary = thought.get("summary")
        if detail is not None and not isinstance(detail, str):
            ignored.append(Ignored(reason="content:thoughts:content:invalid"))
            detail = None
        if summary is not None and not isinstance(summary, str):
            ignored.append(Ignored(reason="content:thoughts:summary:invalid"))
            summary = None

        block_content = {"text": detail or summary or ""}
        if summary:
            block_content["summary"] = summary
        chunks = thought.get("chunks")
        if chunks is not None and not isinstance(chunks, list):
            ignored.append(Ignored(reason="content:thoughts:chunks:invalid"))
            chunks = None
        if isinstance(chunks, list) and chunks:
            block_content["chunks"] = chunks
        finished = thought.get("finished")
        if isinstance(finished, bool):
            block_content["finished"] = finished
        if detail or summary or chunks:
            blocks.append(ContentBlock("thinking", block_content))
        else:
            ignored.append(Ignored(reason="content:thoughts:item:empty"))
    return blocks, ignored


class ChatGPTDecoder:
    def __init__(self, source):
        self.source = source
        self.started = False

    def decode(self, unit: dict) -> list[Record]:
        opening: list[Record] = []
        if not self.started:
            self.started = True
            conversation = unit["conversation"]
            envelope = unit["envelope"]
            conversation_id = envelope.get("id") or conversation.get("conversation_id")
            if not isinstance(conversation_id, str) or not conversation_id:
                conversation_id = self.source.as_path.stem
            opening.append(
                Session(
                    external_id=f"{NAME}::{conversation_id}",
                    started_at=_timestamp(conversation.get("create_time")),
                    ended_at=_timestamp(conversation.get("update_time")),
                    attributes=self._attrs(unit),
                )
            )

        node = unit["node"]
        message = node.get("message") if isinstance(node, dict) else None
        if message is None:
            reason = "message:invalid" if unit["active"] and node.get("parent") is not None else "node:root"
            return [*opening, Ignored(reason=reason)]
        if not unit["active"]:
            return [*opening, Ignored(reason="branch:inactive")]
        if not isinstance(message, dict):
            return [*opening, Ignored(reason="message:invalid")]

        author = message.get("author")
        role = author.get("role") if isinstance(author, dict) else None
        metadata = _object(message.get("metadata"))
        content = _object(message.get("content"))
        content_type = content.get("content_type")

        if role == "system":
            return [*opening, Ignored(reason="message:system")]
        if content_type in {
            "reasoning_recap",
            "user_editable_context",
            "model_editable_context",
        }:
            return [*opening, Ignored(reason=f"content:{content_type}")]
        if not isinstance(role, str):
            return [*opening, Unknown(reason="message:role:invalid")]
        if role not in {"user", "assistant", "tool"}:
            return [*opening, Unknown(reason=f"message:role:{role}")]
        model = metadata.get("model_slug")
        if model is not None and not isinstance(model, str):
            opening.append(Ignored(reason="model:invalid"))
            model = None
        timestamp = _timestamp(message.get("create_time"))
        if content_type == "thoughts":
            if role != "assistant" or (message.get("recipient") or "all") != "all":
                return [*opening, Ignored(reason=f"content:thoughts:role:{role}")]
            blocks, ignored = _thought_blocks(content)
            return [
                *opening,
                ResponseRec(
                    at=timestamp,
                    external_id=unit["node_id"],
                    model=model,
                    content=blocks,
                ),
                *ignored,
            ]

        if content_type in {"text", "multimodal_text"}:
            text, ignored = _text_parts(content)
        elif content_type == "code":
            text = content.get("text")
            ignored = []
            if not isinstance(text, str):
                text = ""
                ignored.append(Ignored(reason="content:code:text:invalid"))
        else:
            # Unsupported payloads still carry a role: keep their turn boundary.
            text = ""
            reason = content_type if isinstance(content_type, str) and content_type else "missing"
            ignored = [Ignored(reason=f"content:{reason}")]
        recipient = message.get("recipient") or "all"
        if role == "user":
            record: Record = PromptRec(
                at=timestamp,
                external_id=unit["node_id"],
                content=[ContentBlock("text", {"text": text})] if text else [],
            )
        elif role == "tool":
            parent = node.get("parent")
            if not isinstance(parent, str) or not parent:
                return [*opening, Ignored(reason="tool:result:missing-parent"), *ignored]
            record = ToolResultRec(at=timestamp, call_id=parent, result={"text": text})
        elif recipient != "all":
            if not isinstance(recipient, str):
                return [*opening, Ignored(reason="tool:call:invalid-recipient"), *ignored]
            record = ToolCallRec(
                at=timestamp,
                call_id=unit["node_id"],
                name=recipient,
                input={"text": text},
            )
        else:
            record = ResponseRec(
                at=timestamp,
                external_id=unit["node_id"],
                model=model,
                content=[ContentBlock("text", {"text": text})] if text else [],
            )
        return [*opening, record, *ignored]

    def _attrs(self, unit: dict) -> dict[str, str]:
        gizmo_id = unit["conversation"].get("gizmo_id")
        if not isinstance(gizmo_id, str):
            return {}
        if gizmo_id.startswith("g-p-"):
            return {"web.project": gizmo_id}
        if gizmo_id.startswith("g-"):
            return {"web.gpt": gizmo_id}
        return {}


def decoder(source):
    return ChatGPTDecoder(source)
