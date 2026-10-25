"""Decoder for ChatGPT web conversations stored in siftd's acquisition mirror."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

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
from siftd.dateparse import to_utc
from siftd.domain import ContentBlock, Source
from siftd.paths import data_dir

ADAPTER_INTERFACE_VERSION = 2
SUPPORT_TIER = "contrib"
SUPPORTS_PEEK = False
NAME = "chatgpt_web"
# ``data_dir`` is XDG-sensitive; resolve it in default_locations()/discover(),
# not while the adapter registry imports this module.
DEFAULT_LOCATIONS: list[str] = []
DEDUP_STRATEGY = "file"
HARNESS_SOURCE = "openai"
TOOL_ALIASES = {
    "web.run": "search.web",
    "browser": "search.web",
    "python": "code.execute",
    "canmore.create_textdoc": "document.write",
    "canmore.update_textdoc": "document.write",
    "canmore.comment_textdoc": "document.write",
    "canmore.delete_textdoc": "document.write",
}


def default_locations() -> list[str]:
    """Return the mirror root for the current XDG data directory."""
    DEFAULT_LOCATIONS[:] = [str(data_dir() / "mirror" / NAME)]
    return DEFAULT_LOCATIONS


def discover(locations=None) -> Iterable[Source]:
    for root in locations or default_locations():
        for path in Path(root).expanduser().glob("*.json"):
            yield Source("file", path)


def can_handle(source: Source) -> bool:
    """Claim a file by its mirror envelope, not by its directory name.

    ``[adapters.chatgpt_web].locations`` may point at any directory, so the
    envelope's own ``adapter`` field is the identity.
    """
    if source.kind != "file" or source.as_path.suffix != ".json":
        return False
    try:
        envelope = json.loads(source.as_path.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(envelope, dict) and "siftd_mirror" in envelope and envelope.get("adapter") == NAME


def _mapping(conversation: dict) -> dict:
    mapping = conversation.get("mapping")
    return mapping if isinstance(mapping, dict) else {}


def read(source: Source):
    """Yield the active ancestry in event order, then every off-branch node.

    Mirror serialization is not an event-order contract: mapping keys may be
    sorted or otherwise reordered. The parent chain from ``current_node`` is
    the provider's explicit ordering, and inactive nodes follow only so the
    decoder can account for them in the disposition ledger.
    """
    envelope = json.loads(source.as_path.read_text())
    conversation = envelope.get("conversation", {})
    conversation = conversation if isinstance(conversation, dict) else {}
    mapping = _mapping(conversation)

    active_reversed: list[str] = []
    seen: set[str] = set()
    node_id = conversation.get("current_node")
    while isinstance(node_id, str) and node_id in mapping and node_id not in seen:
        seen.add(node_id)
        active_reversed.append(node_id)
        node = mapping[node_id]
        parent = node.get("parent") if isinstance(node, dict) else None
        node_id = parent if isinstance(parent, str) else None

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
    # output and fixture expectations are deterministic across serializers.
    for current_id in sorted(set(mapping) - seen):
        yield {
            "node_id": current_id,
            "node": mapping[current_id],
            "active": False,
            "conversation": conversation,
            "envelope": envelope,
        }


def _timestamp(value: object) -> str | None:
    """Normalize ChatGPT's epoch or ISO timestamps through shared dateparse."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            value = datetime.fromtimestamp(value, UTC).isoformat()
        except (OSError, OverflowError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    try:
        return to_utc(value).isoformat()
    except ValueError:
        return None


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
            return [*opening, Ignored(reason="node:root")]
        if not unit["active"]:
            return [*opening, Ignored(reason="branch:inactive")]
        if not isinstance(message, dict):
            return [*opening, Ignored(reason="message:invalid")]

        author = message.get("author")
        role = author.get("role") if isinstance(author, dict) else None
        metadata = message.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        content = message.get("content")
        content = content if isinstance(content, dict) else {}
        content_type = content.get("content_type")

        if role == "system":
            return [*opening, Ignored(reason="message:system")]
        if content_type in {
            "reasoning_recap",
            "user_editable_context",
            "model_editable_context",
        }:
            return [*opening, Ignored(reason=f"content:{content_type}")]
        if role not in {"user", "assistant", "tool"}:
            return [*opening, Unknown(reason=f"message:role:{role}")]
        if content_type not in {"text", "thoughts"}:
            reason = content_type if isinstance(content_type, str) and content_type else "missing"
            return [*opening, Ignored(reason=f"content:{reason}")]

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
                    model=metadata.get("model_slug"),
                    content=blocks,
                ),
                *ignored,
            ]

        text, ignored = _text_parts(content)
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
                model=metadata.get("model_slug"),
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

    def finish(self):
        return []


def decoder(source):
    return ChatGPTDecoder(source)
