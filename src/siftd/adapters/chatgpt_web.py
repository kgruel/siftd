"""Decoder for ChatGPT web conversations stored in siftd's acquisition mirror."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

from siftd.adapters.records import Ignored, PromptRec, Record, ResponseRec, Session, ToolCallRec, ToolResultRec, Unknown
from siftd.domain import ContentBlock, Source
from siftd.paths import data_dir

ADAPTER_INTERFACE_VERSION = 2
SUPPORT_TIER = "contrib"
NAME = "chatgpt_web"
DEFAULT_LOCATIONS = [str(data_dir() / "mirror" / NAME)]
DEDUP_STRATEGY = "file"
HARNESS_SOURCE = "openai"
TOOL_ALIASES = {
    "web.run": "search.web",
    "browser": "search.web",
    "python": "code.execute",
    "canmore.create_textdoc": "document.write",
    "canmore.update_textdoc": "document.write",
}


def default_locations() -> list[str]:
    """Refresh the interface list from the current XDG data directory."""
    DEFAULT_LOCATIONS[:] = [str(data_dir() / "mirror" / NAME)]
    return DEFAULT_LOCATIONS


def discover(locations=None) -> Iterable[Source]:
    for root in locations or default_locations():
        for path in Path(root).expanduser().glob("*.json"):
            yield Source("file", path)


def can_handle(source: Source) -> bool:
    return source.kind == "file" and source.as_path.suffix == ".json" and source.as_path.parent.name == NAME


def read(source: Source):
    data = json.loads(source.as_path.read_text())
    convo = data.get("conversation", {})
    mapping = convo.get("mapping", {})
    current = convo.get("current_node")
    active = set()
    while current and current in mapping and current not in active:
        active.add(current)
        current = mapping[current].get("parent")
    for node_id, node in mapping.items():
        yield {"node_id": node_id, "node": node, "active": node_id in active, "conversation": convo, "envelope": data}


class ChatGPTDecoder:
    def __init__(self, source):
        self.source = source
        self.started = False

    def decode(self, unit: dict) -> list[Record]:
        opening = []
        if not self.started:
            self.started = True
            opening.append(Session(external_id=f"{NAME}::{unit['envelope'].get('id')}", attributes=self._attrs(unit)))
        node = unit["node"]
        if not unit["active"]:
            return [*opening, Ignored(reason="branch:inactive")]
        msg = node.get("message")
        if not msg:
            return [*opening, Ignored(reason="node:root")]
        author = msg.get("author") or {}
        role = author.get("role")
        meta = msg.get("metadata") or {}
        content = msg.get("content") or {}
        kind = content.get("content_type")
        if kind in {"reasoning_recap", "user_editable_context", "model_editable_context"} or role == "system":
            return [*opening, Ignored(reason=f"content:{kind}" if kind else "message:system")]
        recipient = msg.get("recipient") or "all"
        parts = content.get("parts") or []
        text = "\n".join(str(x) for x in parts if isinstance(x, (str, int, float)))
        if role == "user":
            return [
                *opening,
                PromptRec(
                    at=None, external_id=unit["node_id"], content=[ContentBlock("text", {"text": text})] if text else []
                ),
            ]
        if role == "assistant" and recipient != "all":
            return [*opening, ToolCallRec(at=None, call_id=unit["node_id"], name=recipient, input={"text": text})]
        if role == "tool":
            return [*opening, ToolResultRec(at=None, call_id=str(node.get("parent") or ""), result={"text": text})]
        if role == "assistant":
            blocks = [ContentBlock("thinking" if kind == "thoughts" else "text", {"text": text})] if text else []
            return [
                *opening,
                ResponseRec(at=None, external_id=unit["node_id"], model=meta.get("model_slug"), content=blocks),
            ]
        return [*opening, Unknown(reason=f"message:role:{role}")]

    def _attrs(self, unit):
        c = unit["conversation"]
        attrs = {}
        gid = c.get("gizmo_id")
        if gid:
            attrs["web.project"] = "web.project" if gid.startswith("g-p-") else "web.gpt"
        return attrs

    def finish(self):
        return []


def decoder(source):
    return ChatGPTDecoder(source)
