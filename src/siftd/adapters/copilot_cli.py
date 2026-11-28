"""Copilot CLI adapter for siftd.

Pure parser: reads JSONL event files and yields Conversation domain objects.
No storage coupling. The adapter only decodes: :class:`CopilotDecoder` turns
each event line into canonical records, and the shared assembler
(:mod:`siftd.adapters.assembly`) decides where they attach.
"""

import json
import os
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from siftd.adapters._copilot_accounting import CopilotAccounting, Receipt
from siftd.adapters.assembly import read_jsonl
from siftd.adapters.records import (
    Ignored,
    Meta,
    PatchRec,
    PromptRec,
    Record,
    ResponseRec,
    Session,
    SessionUsageRec,
    ToolCallRec,
    ToolResultRec,
    Unknown,
    UsageRec,
)
from siftd.adapters.sdk import discover_files
from siftd.domain import ContentBlock, Source, Usage
from siftd.domain.models import (
    BILLED_MODEL_ATTRIBUTE,
    SESSION_COVERED_RESPONSE_ATTRIBUTE,
    UNALLOCATED_SESSION_USAGE_ATTRIBUTE,
)
from siftd.safecall import parse_json_args

# Adapter self-description
ADAPTER_INTERFACE_VERSION = 2
SUPPORT_TIER = "core"
NAME = "copilot_cli"
DEDUP_STRATEGY = "file"  # one conversation per events.jsonl

# Current CLI installs migrate the old platform-specific session directory.
if copilot_home := os.environ.get("COPILOT_HOME"):
    DEFAULT_LOCATIONS = [str(Path(copilot_home) / "session-state")]
else:
    legacy = "~/AppData/Local/.copilot" if sys.platform == "win32" else "~/.local/state/.copilot"
    DEFAULT_LOCATIONS = ["~/.copilot/session-state", f"{legacy}/session-state"]
PEEK_GLOB_PATTERNS = ["**/events.jsonl"]

# Harness metadata
HARNESS_SOURCE = "multi"
HARNESS_LOG_FORMAT = "jsonl"
HARNESS_DISPLAY_NAME = "Copilot CLI"

# Built-in tool names and operations from the CLI's model tool definitions.
# Unrecognized names, including extension tools, keep their original spelling.
TOOL_ALIASES: dict[str, str] = {
    "bash": "shell.execute",
    "read_bash": "shell.output",
    "stop_bash": "task.kill",
    "view": "file.read",
    "create": "file.write",
    "edit": "file.edit",
    "grep": "search.grep",
    "glob": "file.glob",
    "task": "task.spawn",
    "read_agent": "task.output",
    "write_agent": "task.message",
    "skill": "skill.invoke",
    "run_dynamic_workflow": "workflow.run",
    "ask_user": "ui.ask",
}

# Event types that are not conversation content. Each is Ignored by name; the
# docstring of CopilotDecoder says why, and tests/adapters/test_copilot_cli.py
# keeps that table and this set equal.
_IGNORED_TYPES = frozenset({
    "session.info",
    "assistant.turn_start",
    "assistant.turn_end",
    "tool.execution_start",
    "subagent.started",
    "subagent.completed",
})


def discover(locations=None) -> Iterable[Source]:
    """Yield Source objects for all Copilot CLI event files."""
    yield from discover_files(locations, DEFAULT_LOCATIONS, ["**/events.jsonl"])


def can_handle(source: Source) -> bool:
    """Return True if this adapter can parse the given source."""
    if source.kind != "file":
        return False
    path = Path(source.location)
    if path.name != "events.jsonl":
        return False
    path_str = str(path)
    for loc in DEFAULT_LOCATIONS:
        loc_expanded = str(Path(loc).expanduser())
        if loc_expanded in path_str:
            return True
    # Accept paths with .copilot/session-state component (for tests/mock paths)
    if ".copilot" in path.parts and "session-state" in path.parts:
        return True
    return False


class CopilotDecoder:
    """Turns each Copilot CLI event line into canonical records.

    Every event `type` in the corpus is classified here; a type this table does
    not name is ``Unknown``. The last session header names the conversation.

    | Record | Becomes | Why |
    |---|---|---|
    | `session.start` | Meta (`at`) | Opens the session's clock. Its `cwd` and `branch` are the conversation's workspace and branch, stated by `finish()`. |
    | `session.model_change` | Meta (`model`) | The model from this event on. Responses after it carry it; a later change replaces it. |
    | `user.message` | PromptRec | A human turn. Its `content` is the text; `transformedContent` (harness-injected datetime and reminders) and `attachments` are not stored. |
    | `assistant.message` | ResponseRec, then one ToolCallRec per `toolRequests` entry | One model message, keyed by `messageId`. `reasoningText` is a thinking block. A message with `parentToolCallId` is a sub-agent's turn: its response carries `parent_tool_call_id` naming the spawning call. |
    | `tool.execution_complete` | ToolResultRec | Pairs to its call by `toolCallId`. `success` gives the status; `result` is kept whole; `toolTelemetry` is not stored. |
    | `session.usage_record` | UsageRec joined by API call ID at end of stream | One billed model call, which may occur before its assistant message. |
    | `session.shutdown` | SessionUsageRec at end of stream | Cumulative root usage by model, including measured tool operations. |
    | `session.usage_checkpoint` | SessionUsageRec at end of stream | Cumulative root accounting when supplied. Cache or credit metadata alone gives no token counts. |
    | `session.info` | Ignored | Notices: MCP connection, sign-in, model change. Not conversation content. |
    | `assistant.turn_start` | Ignored | Starts a new call-correlation window for this agent. |
    | `assistant.turn_end` | Ignored | Turn boundary. |
    | `tool.execution_start` | Ignored | Announces a call that its `assistant.message` already requested; the request is the call. |
    | `subagent.started` | Ignored | Sub-agent lifecycle. Its `agentName` and description are not stored today; its turns are the messages with `parentToolCallId`. |
    | `subagent.completed` | Ignored | Sub-agent lifecycle. |

    Identity. The conversation is ``copilot_cli::<sessionId>``, or
    ``copilot_cli::<directory name>`` when no header states a session id. It is
    stated once, by ``finish()``.

    Time. Every event's timestamp is evidence. Prompts, responses and results
    carry their own; an event whose records are all Ignored or Unknown (a
    notice, a turn marker) is stated as a Meta at its time, so the span runs
    from the earliest event to the latest, as it did before the port.

    Usage. Recent CLIs persist one billed receipt per API call, independently
    of the assistant chunks it produced. Join by call ID in either order. Old
    transcripts can have no receipts. A shutdown summary overlaps the receipts.
    The context-sized outputTokens field on a message is not a billing event.
    """

    def __init__(self, source: Source):
        self._path = source.as_path
        self._session_id: str | None = None
        # A resumed run can reuse a provider ID. Agent-specific turn boundaries
        # distinguish those calls, even when the CLI restarts its own turnId at 0.
        self._turns: Counter[str | None] = Counter()
        self._messages_for_call: dict[str, dict[tuple[str | None, int], tuple[str, str | None]]] = {}
        self._receipts: list[tuple[tuple[str | None, int, str], Usage, dict[str, int], Receipt]] = []
        self._accounting = CopilotAccounting()
        self._cwd: str | None = None
        self._branch: str | None = None

    def decode(self, unit: dict) -> list[Record]:
        at = unit.get("timestamp") or None
        records = self._decode(unit, at)
        if at is not None and all(isinstance(r, (Ignored, Unknown)) for r in records):
            return [Meta(at=at), *records]
        return records

    def _decode(self, unit: dict, at: str | None) -> list[Record]:
        kind = unit.get("type")
        if not isinstance(kind, str):
            return [Unknown(reason="no type")]
        data = unit.get("data")
        if not isinstance(data, dict):
            data = {}
        agent = unit.get("agentId")
        agent = agent if isinstance(agent, str) else None
        if kind == "assistant.turn_start":
            self._turns[agent] += 1
        if kind == "user.message":
            return [self._user(data, at)]
        if kind == "assistant.message":
            return self._assistant(data, at, agent)
        if kind == "session.usage_record":
            return [self._usage_receipt(data, at, agent, unit.get("id"))]
        if kind == "tool.execution_complete":
            tool_usage = data.get("toolUsage")
            if isinstance(tool_usage, dict):
                tool_id = tool_usage.get("requestId")
                self._accounting.observe(tool_usage, at, unit.get("id"),
                                         tool_id=tool_id if isinstance(tool_id, str) else None)
            return [self._tool_result(data, at)]
        if kind in ("session.shutdown", "session.usage_checkpoint"):
            if agent is None:
                self._accounting.checkpoint(data, at)
            return [Meta(at=at)]
        if kind == "session.start":
            return [self._session_start(data, at)]
        if kind == "session.model_change":
            model = data.get("newModel")
            return [Meta(at=at, model=str(model) if model else None)]
        if kind in _IGNORED_TYPES:
            return [Ignored(reason=kind)]
        return [Unknown(reason=f"type:{kind}")]

    def finish(self) -> list[Record]:
        """The conversation's name and workspace: the file's last header, stated once."""
        records: list[Record] = []
        for (agent, turn, call_id), usage, details, receipt in self._receipts:
            if target := self._receipt_target(agent, turn, call_id):
                key, selected_model = target
                records.append(UsageRec(at=None, usage=usage, usage_details=details, target_key=key))
                billed_model, covered = self._accounting.billed_model(receipt)
                if covered and billed_model is None:
                    records.append(Unknown(reason="usage_record:ambiguous-snapshot-model"))
                    records.append(PatchRec(at=None, target_key=key, attributes={SESSION_COVERED_RESPONSE_ATTRIBUTE: "true"}))
                elif billed_model and billed_model != selected_model:
                    records.append(PatchRec(at=None, target_key=key, attributes={BILLED_MODEL_ATTRIBUTE: billed_model}))
            else:
                records.append(Unknown(reason="usage_record:no-matching-message"))
        if totals := self._accounting.totals():
            records.append(SessionUsageRec(totals=totals))
        attributes = {}
        if residual := self._accounting.unallocated():
            attributes[UNALLOCATED_SESSION_USAGE_ATTRIBUTE] = json.dumps(residual)
        records.append(Session(external_id=self._external_id(), workspace_path=self._cwd or None,
                               branch=self._branch or None, attributes=attributes))
        return records

    # -- events --

    def _session_start(self, data: dict, at: str | None) -> Record:
        # Last header wins, None included: the name and workspace have always
        # come from the last session.start in the file.
        self._session_id = data.get("sessionId")
        context = data.get("context")
        context = context if isinstance(context, dict) else {}
        self._cwd = context.get("cwd")
        self._branch = context.get("branch")
        return Meta(at=at)

    def _user(self, data: dict, at: str | None) -> PromptRec:
        content = data.get("content")
        blocks = [ContentBlock(block_type="text", content={"text": content})] if content else []
        return PromptRec(at=at, content=blocks)

    def _receipt_target(self, agent: str | None, turn: int, call_id: str) -> tuple[str, str | None] | None:
        windows = self._messages_for_call.get(call_id, {})
        if key := windows.get((agent, turn)):
            return key
        # A delayed receipt can cross a turn boundary. Use an unambiguous
        # match within its agent, or across agents if the envelope omitted it.
        candidates = {key for (owner, _), key in windows.items() if owner == agent}
        if not candidates and agent is None:
            candidates = set(windows.values())
        return next(iter(candidates)) if len(candidates) == 1 else None

    def _usage_receipt(self, data: dict, at: str | None, agent: str | None, event_id: object) -> Record:
        raw = data.get("usage")
        if not isinstance(raw, dict):
            return Unknown(reason="usage_record:no-usage")
        call_id = raw.get("apiCallId") or data.get("apiCallId")
        accounting = raw.get("accounting")
        if not call_id and data.get("apiCallIdFromUsageId") is True and isinstance(accounting, dict):
            call_id = accounting.get("usageId")
        receipt = self._accounting.observe(raw, at, event_id)
        if receipt is None:
            return Ignored(reason="usage_record:replayed")
        if not isinstance(call_id, str) or not call_id:
            return Unknown(reason="usage_record:no-api-call-id")
        observed = receipt.counts
        inputs = observed.get("inputTokens")
        output = observed.get("outputTokens")
        reads = observed.get("cacheReadTokens")
        writes = observed.get("cacheWriteTokens")
        details = {}
        if reads is not None:
            details["cache_read_input_tokens"] = reads
        if writes is not None:
            details["cache_creation_input_tokens"] = writes
        # Copilot includes both reads and writes in input. Storage's multi-source
        # convention includes reads in the column and adds writes from attributes.
        stored_input = inputs - (writes or 0) if inputs is not None else None
        key = (agent, self._turns[agent], call_id)
        self._receipts.append((key, Usage(input_tokens=stored_input, output_tokens=output), details, receipt))
        return Meta(at=at)

    def _assistant(self, data: dict, at: str | None, agent: str | None) -> list[Record]:
        message_id = data.get("messageId") or None
        call_id = data.get("apiCallId")
        if isinstance(call_id, str) and call_id and isinstance(message_id, str) and message_id:
            windows = self._messages_for_call.setdefault(call_id, {})
            selected = data.get("model")
            windows.setdefault((agent, self._turns[agent]), (message_id, selected if isinstance(selected, str) else None))
        requests = data.get("toolRequests") or []
        extras: list[Record] = []
        if not isinstance(requests, list):
            extras.append(Unknown(reason="assistant.message:toolRequests-not-a-list"))
            requests = []

        blocks: list[ContentBlock] = []
        if text := data.get("content"):
            blocks.append(ContentBlock(block_type="text", content={"text": text}))
        if reasoning := data.get("reasoningText"):
            blocks.append(ContentBlock(block_type="thinking", content={"text": reasoning}))

        calls: list[Record] = []
        for request in requests:
            if not isinstance(request, dict):
                extras.append(Unknown(reason="toolRequest:not-an-object"))
                continue
            call_id = request.get("toolCallId") or None
            name = request.get("name") or "unknown"
            arguments = parse_json_args(request.get("arguments", "{}"))
            blocks.append(ContentBlock(
                block_type="tool_use",
                content={"id": call_id, "name": name, "input": arguments},
            ))
            calls.append(ToolCallRec(at=at, name=name, input=arguments, call_id=call_id, parent_key=message_id))

        attributes: dict[str, str] = {}
        if parent := data.get("parentToolCallId"):
            attributes["parent_tool_call_id"] = str(parent)
        response = ResponseRec(at=at, content=blocks, key=message_id, attributes=attributes, model=data.get("model") or None)
        return [response, *calls, *extras]

    def _tool_result(self, data: dict, at: str | None) -> Record:
        call_id = data.get("toolCallId")
        if not call_id:
            return Unknown(reason="tool.execution_complete:no-toolCallId")
        result = data.get("result")
        if not isinstance(result, dict):
            # Storage keeps an empty result as none, so an empty one is {}.
            result = {"content": result} if result else {}
        return ToolResultRec(
            at=at,
            call_id=str(call_id),
            result=result,
            status="success" if data.get("success", False) else "error",
        )

    def _external_id(self) -> str:
        return f"{NAME}::{self._session_id or self._path.parent.name}"


read = read_jsonl
decoder = CopilotDecoder


def default_session(source: Source) -> Session:
    """The conversation of a file whose header names no session: its directory."""
    return Session(external_id=f"{NAME}::{source.as_path.parent.name}")
