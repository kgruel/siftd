"""Decoder for Claude web conversations stored in siftd's acquisition mirror."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import cast

from siftd.adapters import web_mirror
from siftd.adapters.records import Ignored, PromptRec, Record, ResponseRec, Session, ToolCallRec, ToolResultRec, Unknown
from siftd.adapters.web_mirror import object_or_empty as _object
from siftd.adapters.web_mirror import timestamp as _timestamp
from siftd.adapters.web_tool_aliases import CLAUDE_WEB_TOOL_ALIASES
from siftd.dateparse import to_utc
from siftd.domain import ContentBlock, Source

ADAPTER_INTERFACE_VERSION = 2
SUPPORT_TIER = "contrib"
SUPPORTS_PEEK = False
NAME = "claude_web"
# Resolve the data directory lazily so XDG overrides in tests and callers work.
DEFAULT_LOCATIONS: list[str] = []
DEDUP_STRATEGY = "file"
HARNESS_SOURCE = "anthropic"

# Keep cross-provider tool names on the same canonical vocabulary. MCP names
# are intentionally absent: the mcp__<server>__<tool> spelling is meaningful.
TOOL_ALIASES = CLAUDE_WEB_TOOL_ALIASES

_ROOT_PARENT_PREFIX = "00000000"


def default_locations() -> list[str]:
    """Return the mirror root for the current XDG data directory."""
    DEFAULT_LOCATIONS[:] = web_mirror.default_locations(NAME)
    return DEFAULT_LOCATIONS


def discover(locations=None) -> Iterable[Source]:
    return web_mirror.discover(locations or default_locations())


def can_handle(source: Source) -> bool:
    return web_mirror.can_handle(source, NAME)


def _messages(conversation: dict) -> list:
    value = conversation.get("chat_messages")
    return value if isinstance(value, list) else []


def _is_root_parent(parent: object) -> bool:
    return isinstance(parent, str) and parent.startswith(_ROOT_PARENT_PREFIX)


def _message_id(message: dict) -> str | None:
    value = message.get("uuid")
    return value if isinstance(value, str) and value else None


def _order_key(message: dict, position: int) -> tuple[int, int]:
    index = message.get("index")
    return (index, position) if isinstance(index, int) and not isinstance(index, bool) else (position, position)


def _export_leaf_key(message: dict, position: int) -> tuple[bool, datetime, int, int]:
    """Rank export leaves by normalized creation time, with stable fallbacks."""
    created_at = message.get("created_at")
    try:
        timestamp = to_utc(created_at) if isinstance(created_at, str) else None
    except ValueError:
        timestamp = None
    fallback_index, fallback_position = _order_key(message, position)
    return (
        timestamp is not None,
        timestamp if timestamp is not None else datetime.min.replace(tzinfo=UTC),
        fallback_index,
        fallback_position,
    )


def _active_order(envelope: dict, conversation: dict, messages: list) -> tuple[list[int], str | None]:
    """Return the selected ancestry in provider order and its selection note."""
    if not messages:
        return [], "inferred-latest-leaf" if envelope.get("origin") == "export" else None

    # Older exports omit parent pointers throughout and preserve message order.
    linked = [message for message in messages if isinstance(message, dict) and "parent_message_uuid" in message]
    if not linked:
        note = "inferred-latest-leaf" if envelope.get("origin") == "export" else None
        return list(range(len(messages))), note
    if len(linked) != len(messages):
        raise ValueError("invalid Claude message tree: partially missing parent pointers")
    # Multiple branches may share Claude's explicit virtual root. A null
    # pointer alongside another root makes the ancestry ambiguous.
    parents = [m["parent_message_uuid"] for m in linked]
    roots = [parent for parent in parents if parent is None or _is_root_parent(parent)]
    if len(roots) > 1 and None in roots:
        raise ValueError("invalid Claude message tree: disconnected roots")

    by_id: dict[str, int] = {}
    for position, raw in enumerate(messages):
        message = _object(raw)
        message_id = _message_id(message)
        if not message_id or message_id in by_id:
            raise ValueError("invalid Claude message tree: missing or duplicate message UUID")
        by_id[message_id] = position

    branch_selection = "inferred-latest-leaf" if envelope.get("origin") == "export" else None
    if envelope.get("origin") == "export":
        parents = {
            message.get("parent_message_uuid")
            for message in messages
            if isinstance(message, dict)
            and isinstance(message.get("parent_message_uuid"), str)
            and not _is_root_parent(message.get("parent_message_uuid"))
        }
        leaves = [
            position
            for position, raw in enumerate(messages)
            if (message_id := _message_id(_object(raw))) and message_id not in parents
        ]
        leaf_position = max(leaves, key=lambda i: _export_leaf_key(_object(messages[i]), i), default=len(messages) - 1)
        leaf_id = _message_id(_object(messages[leaf_position]))
    else:
        leaf_id = conversation.get("current_leaf_message_uuid")
        if not isinstance(leaf_id, str) or not leaf_id:
            return list(range(len(messages))), None

    ancestry_reversed: list[int] = []
    seen: set[int] = set()
    position = by_id.get(leaf_id) if isinstance(leaf_id, str) else None
    while True:
        if position is None or position in seen:
            raise ValueError("invalid Claude active branch: dangling or cyclic parent link")
        seen.add(position)
        ancestry_reversed.append(position)
        parent = _object(messages[position]).get("parent_message_uuid")
        if _is_root_parent(parent) or parent is None:
            break
        position = by_id.get(parent) if isinstance(parent, str) else None
    return list(reversed(ancestry_reversed)), branch_selection


def read(source: Source):
    return read_envelope(_object(json.loads(source.as_path.read_text(encoding="utf-8"))))


def read_envelope(envelope: dict):
    """Yield one session unit, active ancestry, then inactive messages for accounting."""
    conversation = _object(envelope.get("conversation"))
    messages = _messages(conversation)
    active_order, branch_selection = _active_order(envelope, conversation, messages)
    active = set(active_order)

    yield {
        "kind": "session",
        "conversation": conversation,
        "envelope": envelope,
        "branch_selection": branch_selection,
    }
    active_responses = [
        position
        for position in active_order
        if isinstance(messages[position], dict) and messages[position].get("sender") == "assistant"
    ]
    last_response = active_responses[-1] if active_responses else None
    ordered_positions = [*active_order, *(position for position in range(len(messages)) if position not in active)]
    for position in ordered_positions:
        yield {
            "kind": "message",
            "message": messages[position],
            "active": position in active,
            "last_response": position == last_response,
            "conversation": conversation,
            "envelope": envelope,
        }


def _first_block_time(message: dict) -> str | None:
    content = message.get("content")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and (stamp := _timestamp(block.get("start_timestamp"))):
                return stamp
    return _timestamp(message.get("created_at"))


def _block_time(block: dict, message: dict) -> str | None:
    return _timestamp(block.get("start_timestamp")) or _timestamp(message.get("created_at"))


def _response_content(block: dict) -> ContentBlock:
    fields = {
        key: value
        for key, value in block.items()
        if key not in {"type", "start_timestamp", "stop_timestamp"}
    }
    return ContentBlock(block_type=block["type"], content=fields)


def _legacy_text_block(message: dict) -> ContentBlock | None:
    text = message.get("text")
    if isinstance(text, str) and text:
        return ContentBlock("text", {"text": text})
    return None


def _session_attrs(unit: dict) -> dict[str, str]:
    attrs: dict[str, str] = {}
    listing = _object(unit["envelope"].get("listing"))
    project = _object(listing.get("project"))
    name = project.get("name")
    if isinstance(name, str) and name:
        attrs["web.project"] = name
    branch_selection = unit.get("branch_selection")
    if isinstance(branch_selection, str):
        attrs["web.branch_selection"] = branch_selection
    return attrs


def _file_references(files: object) -> tuple[list[ContentBlock], list[Ignored]]:
    content: list[ContentBlock] = []
    ignored: list[Ignored] = []
    if isinstance(files, list):
        for raw_file in files:
            if not isinstance(raw_file, dict):
                ignored.append(Ignored(reason="file:reference:invalid"))
                continue
            file = cast(dict[str, object], raw_file)
            reference = {"reference_only": True}
            for key in ("file_uuid", "uuid", "file_name"):
                value = file.get(key)
                if isinstance(value, str) and value:
                    reference[key] = value
            content.append(ContentBlock("image", reference))
    elif files is not None:
        ignored.append(Ignored(reason="files:invalid"))
    return content, ignored


def _prompt_content(message: dict) -> tuple[list[ContentBlock], list[Ignored]]:
    content: list[ContentBlock] = []
    ignored: list[Ignored] = []
    blocks = message.get("content")
    if blocks is None or (isinstance(blocks, list) and not blocks):
        if legacy_text := _legacy_text_block(message):
            content.append(legacy_text)
    elif isinstance(blocks, list):
        for block in blocks:
            if not isinstance(block, dict):
                ignored.append(Ignored(reason="content:block:invalid"))
                continue
            kind = block.get("type")
            if kind == "text":
                text = block.get("text")
                if isinstance(text, str):
                    content.append(ContentBlock("text", {"text": text}))
                else:
                    ignored.append(Ignored(reason="content:text:invalid"))
            elif kind == "injected_prompt_block":
                source = block.get("injection_source")
                ignored.append(Ignored(reason=f"injected:{source if isinstance(source, str) else 'unknown'}"))
            else:
                ignored.append(Ignored(reason=f"content:{kind if isinstance(kind, str) else 'unknown'}:sender:human"))
    else:
        ignored.append(Ignored(reason="content:blocks:invalid"))

    attachments = message.get("attachments")
    if isinstance(attachments, list):
        for attachment in attachments:
            if not isinstance(attachment, dict) or "extracted_content" not in attachment:
                continue
            text = attachment.get("extracted_content")
            if isinstance(text, str):
                content.append(ContentBlock("meta_text", {"meta_text": text}))
            else:
                ignored.append(Ignored(reason="attachment:extracted_content:invalid"))

    references, reference_ignored = _file_references(message.get("files"))
    content.extend(references)
    ignored.extend(reference_ignored)
    return content, ignored


class ClaudeWebDecoder:
    def __init__(self, source: Source):
        self.source = source

    def decode(self, unit: dict) -> list[Record]:
        if unit.get("kind") == "session":
            conversation = _object(unit.get("conversation"))
            envelope = _object(unit.get("envelope"))
            identity = envelope.get("id") or conversation.get("uuid")
            if not isinstance(identity, str) or not identity:
                identity = self.source.as_path.stem
            return [
                Session(
                    external_id=f"{NAME}::{identity}",
                    started_at=_timestamp(conversation.get("created_at")),
                    ended_at=_timestamp(conversation.get("updated_at")),
                    attributes=_session_attrs(unit),
                )
            ]

        if unit.get("kind") != "message":
            return [Unknown(reason="unit:kind:unknown")]
        if not unit.get("active"):
            return [Ignored(reason="branch:inactive")]

        message = unit.get("message")
        if not isinstance(message, dict):
            return [Unknown(reason="message:invalid")]
        sender = message.get("sender")
        blocks = message.get("content")
        legacy = message.get("text")
        if (blocks is None or blocks == []) and legacy is not None and not isinstance(legacy, str):
            return [Unknown(reason="content:text:invalid")]
        if sender == "human":
            content, ignored = _prompt_content(message)
            return [
                PromptRec(
                    at=_first_block_time(message),
                    external_id=_message_id(message),
                    content=content,
                ),
                *ignored,
            ]
        if sender != "assistant":
            return [Unknown(reason=f"message:sender:{sender}")]

        if blocks is None:
            blocks = []
        if not isinstance(blocks, list):
            return [Unknown(reason="content:blocks:invalid")]

        response_content: list[ContentBlock] = []
        if not blocks and (legacy_text := _legacy_text_block(message)):
            response_content.append(legacy_text)
        decoded_blocks: list[Record] = []
        ignored: list[Ignored] = []
        for block in blocks:
            if not isinstance(block, dict):
                ignored.append(Ignored(reason="content:block:invalid"))
                continue
            kind = block.get("type")
            at = _block_time(block, message)
            if kind in {"text", "thinking"}:
                if isinstance(block.get(kind), str):
                    response_content.append(_response_content(block))
                else:
                    ignored.append(Ignored(reason=f"content:{kind}:invalid"))
            elif kind == "tool_use":
                call_id = block.get("id")
                name = block.get("name")
                tool_input = block.get("input")
                if not isinstance(call_id, str) or not call_id:
                    ignored.append(Ignored(reason="tool:call:missing-id"))
                elif not isinstance(name, str) or not name:
                    ignored.append(Ignored(reason="tool:call:missing-name"))
                elif not isinstance(tool_input, dict):
                    ignored.append(Ignored(reason="tool:call:input:invalid"))
                else:
                    decoded_blocks.append(ToolCallRec(at=at, call_id=call_id, name=name, input=tool_input))
            elif kind == "tool_result":
                call_id = block.get("tool_use_id")
                if not isinstance(call_id, str) or not call_id:
                    ignored.append(Ignored(reason="tool:result:missing-tool_use_id"))
                    continue
                result = {key: block[key] for key in ("content", "structured_content", "meta") if key in block}
                decoded_blocks.append(
                    ToolResultRec(
                        at=at,
                        call_id=call_id,
                        result=result,
                        status="error" if block.get("is_error") else "success",
                    )
                )
            elif kind == "injected_prompt_block":
                source = block.get("injection_source")
                ignored.append(Ignored(reason=f"injected:{source if isinstance(source, str) else 'unknown'}"))
            else:
                ignored.append(Ignored(reason=f"content:{kind if isinstance(kind, str) else 'unknown'}"))

        references, reference_ignored = _file_references(message.get("files"))
        response_content.extend(references)
        ignored.extend(reference_ignored)
        response_at = _first_block_time(message)
        model = _object(unit.get("conversation")).get("model") if unit.get("last_response") else None
        response = ResponseRec(
            at=response_at,
            external_id=_message_id(message),
            model=model if isinstance(model, str) else None,
            content=response_content,
        )
        return [response, *decoded_blocks, *ignored]


def decoder(source: Source) -> ClaudeWebDecoder:
    return ClaudeWebDecoder(source)
