"""The live board: which sessions on this machine are running, and what each log shows of its turn.

One board a process. It keeps a :class:`harnesslog.Follower` on every log that grew inside the window, so a
look costs what changed since the last one, and it looks at most once a second however many ask at once. A
record is read once, folded into a few fields and dropped; only a session somebody has open keeps its records
(:meth:`LiveBoard.reading`).

**A state says what the log shows, never more.** :data:`STATES` names them. What each harness writes when a turn
ends (measured on real logs, December 22, 2026):

==================  ==========================================================================================
Claude Code         ``message.stop_reason`` on the reply's lines: ``tool_use`` while a call is still to come,
                    anything else once the turn has ended. An interrupt and a local command's output are user
                    lines after which no reply comes; a compaction's summary changes nothing. An agent also ends
                    by handing its result to a tool (``StructuredOutput``, ``SubagentHandback``). A message's lines
                    are never split by another message's (in 138,196 lines, 0 times; by the results of its own
                    calls, 10,514), so once a later reply has ended the turn no call from before it is open.
Codex CLI           ``task_started``, then ``task_complete`` or ``turn_aborted``: one pair a turn.
Antigravity CLI     A model step that declares no call, a cancelled step, or the result of ``finish``. A
                    ``SYSTEM_MESSAGE`` after it wakes the agent again. A backgrounded command's result is interim,
                    so its call stays open past the turn's end: in 433 of 455 such ends the agent went on by itself.
Pi                  ``message.stopReason``: ``toolUse`` while a call is to come.
Copilot, Aider,     Nothing this module trusts. An open call is still an open call; otherwise the board says
OpenCode, VS Code   only when the log last grew (``grew``).
==================  ==========================================================================================

A run with nobody at it (``claude -p``, ``codex exec``) says so itself, on Claude Code's prompts (``entrypoint``) and in
Codex's ``session_meta`` (``source``): its turn's end hands its answer to the program that asked, not to the person.

A call that waits for a permission is recorded like one that runs, so both are ``quiet`` once the log stops
growing. ``quiet`` is not "stuck".

An agent a session sent out is a session of its own here (its own log, its own turn), with ``parent_id``. A
session whose turn ended while one of its agents still runs is not waiting for anybody: it takes its agents'
state (``running`` counts them).
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Any, Literal

from harnesslog import Assembler, AssemblyError, DecodeError, Follower, Harness, Line, SessionKey, SideCache, discover
from harnesslog.records import (
    Ignored,
    LineageRec,
    Meta,
    PatchRec,
    PromptRec,
    Record,
    ResponseRec,
    ToolCallRec,
    ToolResultRec,
    UsageRec,
)
from harnesslog.tree import BACKGROUND_TASK_ID_ATTRIBUTE, CONTAINMENT_KINDS, ContentBlock, Conversation

from siftd.ids import canonical_sid, session_id, session_ref
from siftd.peek import LiveSession, decode_file
from siftd.pricing import uncached_input_tokens

#: A session is live when its log grew this lately, unless the asker says otherwise.
WINDOW_S = 900.0
#: Logs are watched for longer, so an agent deep in one long call still counts as running.
WATCH_S = 3600.0
#: A log that has not grown for this long is no longer said to be working.
WORKING_S = 60.0
#: An agent that owes a reply, with no call open, stops counting as running after this many minutes: agents whose
#: process ended mid-turn leave exactly that (a third of Antigravity's do), and a reply seldom takes longer.
REPLY_MINUTES = 5

#: ``ended``: the last thing in the log is the assistant ending its turn, with no call open.
#: ``asked``: the open call is a question to the person.
#: ``working``: a call is open or a reply is in progress, and the log grew within :data:`WORKING_S`.
#: ``quiet``: the same, and the log has not grown for longer than that.
#: ``grew``: the harness does not record a turn's end, and no call is open: only the growth is known.
STATES = ("ended", "asked", "working", "quiet", "grew")

OPENING_CHARS, OPENING_TEXTS, LINE_CHARS = 4000, 16, 160

# Copilot states its workspace, branch and tokens only when its decoder finishes, which a tail never does.
_WHOLE = frozenset({"copilot_cli"})
# Calls that put a question to the person, by canonical name and by the names harnesslog leaves raw.
_ASKS = frozenset({"ui.ask", "ui.plan", "ask_question", "request_user_input"})
_HANDS_BACK = frozenset({"StructuredOutput", "SubagentHandback", "finish"})
_NO_REPLY_COMES = (
    *("[Request interrupted by user", "<local-command-stdout>", "<local-command-stderr>"),
    "<command-name>/clear</command-name>",
)
_COMPACTED = "This session is being continued from a previous conversation"
# What to say of a call, best first: what it is for, else what it runs, else what it touches.
_TELLS = (
    *("description", "toolSummary", "summary", "command", "CommandLine", "cmd", "file_path", "Path", "path"),
    *("pattern", "query", "question", "questions", "url", "skill", "task_name", "message", "raw", "prompt"),
)
_SENT_BY = re.compile(r"\[Message\] timestamp=\S+ sender=([0-9a-fA-F-]{36})\b.*?\bcontent=", re.DOTALL)


def followed(harness: Harness) -> bool:
    """Whether new lines of this harness's log can be read on their own, with nothing lost by it."""
    return harness.lines and harness.unit_per_line and harness.name not in _WHOLE


@dataclass(frozen=True)
class LiveRow:
    """One session on the board. Equal rows mean there is nothing new to show."""

    session_id: str
    canonical_ref: str
    harness: str
    state: str
    #: Changes whenever the log does: what a reader of the session compares.
    rev: str
    #: Whole minutes since ``since``: how long it has been so.
    minutes: int
    #: When the log last grew, in epoch seconds.
    grew_at: float
    #: When this state began: the turn's end (``ended``, ``asked``), the last growth (``quiet``, ``grew``), and for
    #: ``working`` the turn's start, so that ordering by it does not shuffle sessions that all grow at once.
    since: float
    #: The conversation that sent this one, by its id and its reference.
    parent_id: str | None = None
    parent_ref: str | None = None
    workspace_path: str | None = None
    model: str | None = None
    branch: str | None = None
    attributes: Mapping[str, str] = field(default_factory=dict)
    #: The first :data:`OPENING_TEXTS` texts of its prompts as the log has them, each cut to :data:`OPENING_CHARS`: a
    #: harness often speaks before the person does, and which of them names the session is not for a board to say.
    texts: tuple[str, ...] = ()
    #: The same of the texts its harness did not say anybody typed: a script's prompt, or the harness's own.
    asides: tuple[str, ...] = ()
    started_at: str | None = None
    turns: int = 0
    tokens: int = 0
    #: The oldest open call, by its harness's name for it, and one line of its input.
    tool: str = ""
    tool_input: str = ""
    open_calls: int = 0
    #: The last thing the assistant said, on one line.
    said: str = ""
    #: Agents this session sent out, at any depth, whose own turn has not ended.
    running: int = 0
    #: A program asked for the last turn, by the log's own word: nobody is at it.
    headless: bool = False


@dataclass(frozen=True)
class LiveReading:
    """A whole session as its log stands now, for a caller that folds it."""

    harness: Harness
    key: SessionKey | None
    rev: str
    conversation: Conversation


@dataclass
class _Call:
    name: str
    line: str
    asks: bool
    #: Its result so far is interim: it runs on in the background, past its turn.
    behind: bool = False


def one_line(text: str, limit: int = LINE_CHARS) -> str:
    flat = " ".join(text[: limit * 8].split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def _tell(value: Any, depth: int = 0) -> str:
    """One line of what a call was given: the first of :data:`_TELLS` it has, else its first text."""
    if isinstance(value, str):
        return one_line(value)
    if depth > 3:
        return ""
    if isinstance(value, Mapping):
        named = [value[k] for k in _TELLS if value.get(k)]
        return next((t for v in (*named, *value.values()) if (t := _tell(v, depth + 1))), "")
    if isinstance(value, list | tuple):
        return next((t for v in value if (t := _tell(v, depth + 1))), "")
    return ""


def _texts(blocks: Iterable[ContentBlock], kind: Literal["text", "meta_text"] = "text") -> Iterator[str]:
    """The visible texts among ``blocks``; or those nobody is said to have typed (``meta_text``)."""
    for block in blocks:
        text = block.content.get(kind) if isinstance(block.content, dict) else block.content
        if block.block_type == kind and isinstance(text, str) and text.strip():
            yield text


def _text(blocks: Iterable[ContentBlock]) -> str:
    """The first visible text among ``blocks`` ('' when a harness wrote them all)."""
    return next(_texts(blocks), "")


def _epoch(stamp: str | None) -> float | None:
    if not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        return None


def _object(line: Line | None) -> dict[str, Any]:
    try:
        unit = json.loads(line.data) if line is not None and line.data is not None else None
    except ValueError:
        return {}
    return unit if isinstance(unit, dict) else {}


def _reply_ended(harness: str, rec: ResponseRec, line: Line | None) -> bool | None:
    """Whether a reply's own line says the turn is over; None when the harness does not record it."""
    if harness == "claude_code":
        message = _object(line).get("message")
        reason = message.get("stop_reason") if isinstance(message, dict) else None
        return reason is not None and reason not in ("tool_use", "pause_turn")
    if harness == "pi_agent":
        message = _object(line).get("message")
        return isinstance(message, dict) and message.get("stopReason") != "toolUse"
    if harness == "antigravity_cli":
        return all(b.block_type != "tool_use" for b in rec.content) or _object(line).get("status") == "CANCELED"
    return False if harness == "codex_cli" else None


class _Fold:
    """What one session's records add up to, kept small: a record is read once and dropped."""

    def __init__(self, harness: Harness) -> None:
        self.harness = harness
        self.attributes: dict[str, str] = {}
        self.parent: str | None = None
        self.workspace: str | None = None
        self.branch: str | None = None
        self.models: Counter[str] = Counter()
        self.said = ""
        self.texts: list[str] = []
        self.asides: list[str] = []
        self.replies = 0
        self.first_at: str | None = None
        self.last_at: str | None = None
        self.turn_at: str | None = None
        self.prompts = 0
        self.preamble = False
        self.headless = False
        self.calls: dict[str, _Call] = {}
        #: True and False are what the log records; None is a harness that does not record it.
        self._over: bool | None = True
        self._reply: tuple[ResponseRec, Line | None] | None = None
        self._context_model: str | None = None
        self._last_key: str | None = None
        self._snapshots: dict[str, int] = {}
        self._increments = 0

    @property
    def begun(self) -> bool:
        """Whether anything was asked or answered yet: a session just opened, or cleared, is not running."""
        return self.replies > 0 or (self.prompts > 0 and self.over is not True)

    @property
    def turns(self) -> int:
        return self.prompts + self.preamble

    @property
    def tokens(self) -> int:
        return sum(self._snapshots.values()) + self._increments

    @property
    def over(self) -> bool | None:
        """Whether the last turn has ended. The reply's line is read only when somebody asks, or when its end would
        close a call (:meth:`feed`)."""
        if self._reply is not None:
            over = _reply_ended(self.harness.name, *self._reply)
            self._reply, self._over = None, over
            if over:
                self._drop_calls()
        return self._over

    def _open(self) -> None:
        self._reply, self._over = None, False

    def _end(self) -> None:
        self._reply, self._over = None, True
        self._drop_calls()

    def _drop_calls(self) -> None:
        """Forget calls no result came for; one that runs on in the background is still open."""
        self.calls = {k: c for k, c in self.calls.items() if c.behind}

    def feed(self, rec: Record, line: Line | None) -> None:
        if self.calls and self._reply is not None:
            _ = self.over  # Its end closes the calls before it, whether or not somebody looked in between.
        at = getattr(rec, "at", None)
        if isinstance(at, str):
            self.first_at = self.first_at or at
        match rec:
            case PromptRec():
                self._prompt(rec, line)
            case ResponseRec():
                self._response(rec, line)
            case ToolCallRec():
                name = self.harness.tool_aliases.get(rec.name, rec.name)
                if rec.call_id is not None:
                    self.calls[rec.call_id] = _Call(rec.name, _tell(rec.input), name in _ASKS)
                self._open()
            case ToolResultRec():
                self._result(rec, line)
            case UsageRec():
                self._increments += self._weigh(rec.usage.input_tokens, rec.usage.output_tokens, rec.usage_details)
            case Meta():
                self.workspace = self.workspace or rec.workspace_path
                self.branch = self.branch or rec.branch
                self._context_model = rec.model or self._context_model
                self.attributes.update(rec.attributes)
                if self.harness.name == "codex_cli" and (unit := _object(line)).get("type") == "session_meta":
                    self.headless = (unit.get("payload") or {}).get("source") == "exec"
                return
            case LineageRec():
                if rec.kind in CONTAINMENT_KINDS and self.parent is None:
                    self.parent = rec.parent
                return
            case PatchRec() | Ignored():
                self._aside(rec, line)
                return
            case _:
                return
        self.last_at = at or self.last_at

    def _result(self, rec: ToolResultRec, line: Line | None) -> None:
        call = self.calls.get(rec.call_id)
        if call is not None and not rec.final and BACKGROUND_TASK_ID_ATTRIBUTE in rec.attributes:
            call.behind = True
        else:
            self.calls.pop(rec.call_id, None)
        self._open()
        if (call is not None and call.name in _HANDS_BACK) or (
            not rec.final and _object(line).get("status") == "CANCELED"
        ):
            self._end()

    def _opens(self, blocks: Iterable[ContentBlock]) -> None:
        given = list(blocks)
        for held, texts in ((self.texts, _texts(given)), (self.asides, _texts(given, "meta_text"))):
            held.extend(t[:OPENING_CHARS] for t in islice(texts, OPENING_TEXTS - len(held)))

    def _prompt(self, rec: PromptRec, line: Line | None) -> None:
        text = _text(rec.content)
        self.prompts += 1
        self._opens(rec.content)
        if self.harness.name == "claude_code":
            self.headless = _object(line).get("entrypoint") == "sdk-cli"
        if self.harness.name == "claude_code" and text.startswith(_COMPACTED):
            return
        if text:
            self._drop_calls()
        if self.over is not False or self.turn_at is None:
            self.turn_at = rec.at
        self._open()
        if self.harness.name == "claude_code" and text.lstrip().startswith(_NO_REPLY_COMES):
            self._end()

    def _response(self, rec: ResponseRec, line: Line | None) -> None:
        self.replies += 1
        self.preamble = self.preamble or self.prompts == 0
        fresh, self._last_key = rec.key is None or rec.key != self._last_key, rec.key
        self.turn_at = self.turn_at or rec.at
        self.said = one_line(t) if (t := _text(reversed(rec.content))) else self.said
        if fresh and (model := rec.model or self._context_model):
            self.models[model] += 1
        if rec.usage is not None or rec.usage_details:
            usage = rec.usage
            weight = self._weigh(
                usage.input_tokens if usage else None, usage.output_tokens if usage else None, rec.usage_details
            )
            if rec.key:
                self._snapshots[rec.key] = weight
            else:
                self._increments += weight
        if self.harness.name == "antigravity_cli":  # No result comes once the next model step began.
            self._drop_calls()
        self._reply, self._over = (rec, line), None

    def _aside(self, rec: PatchRec | Ignored, line: Line | None) -> None:
        """What a record that makes no event still says of the turn (Codex), or of who sent the agent (Antigravity)."""
        if self.harness.name == "codex_cli":
            reason = rec.reason if isinstance(rec, Ignored) else "event_msg/task_complete"
            if reason.startswith(("event_msg/task_complete", "event_msg/turn_aborted")):
                self._end()
                self.last_at = rec.at if isinstance(rec, PatchRec) and rec.at else self.last_at
            elif reason == "event_msg/task_started":
                self.turn_at = None if self.over is not False else self.turn_at
                self._open()
        elif self.harness.name == "antigravity_cli" and isinstance(rec, Ignored):
            if not rec.reason.startswith("system-message"):
                return
            if self.turns == 0 and self.parent is None:
                content = str(_object(line).get("content") or "")
                if sent := _SENT_BY.search(content[: OPENING_CHARS * 2]):
                    self.parent = f"{self.harness.name}::{sent.group(1)}"
                    text = content[sent.end() :].removesuffix("</SYSTEM_MESSAGE>").strip()
                    self._opens([ContentBlock("text", {"text": text})])
            self._open()

    def _weigh(self, given: int | None, out: int | None, details: Mapping[str, int]) -> int:
        """A message's tokens as the index counts them: uncached input, cache reads and writes, output."""
        read = details.get("cache_read_input_tokens", details.get("cached_input_tokens", 0))
        written = details.get("cache_creation_input_tokens", 0)
        fresh = uncached_input_tokens(
            given or 0, read, harness_source=self.harness.info.source, harness_name=self.harness.name
        )
        return fresh + read + written + max(0, out or 0)

    @classmethod
    def of(cls, harness: Harness, conv: Conversation) -> _Fold:
        """The same facts read off a session that was decoded whole."""
        fold = cls(harness)
        fold.attributes = {k: v for k, v in conv.attributes.items() if isinstance(v, str)}
        fold.workspace, fold.branch = conv.workspace_path, conv.branch
        fold.first_at, fold.last_at = conv.started_at, conv.ended_at or conv.started_at
        fold.parent = next((ln.parent for ln in conv.lineage if ln.kind in CONTAINMENT_KINDS), None)
        fold.prompts, fold.preamble = len(conv.prompts), bool(conv.preamble)
        fold._opens(b for p in conv.prompts for b in p.content)
        fold.turn_at = conv.prompts[-1].timestamp if conv.prompts else conv.started_at
        for resp in (*conv.preamble, *(r for p in conv.prompts for r in p.responses)):
            fold.replies += 1
            fold.said = one_line(t) if (t := _text(reversed(resp.content))) else fold.said
            if resp.model:
                fold.models[resp.model] += 1
            details = {k: int(v) for k, v in resp.attributes.items() if k.endswith("_tokens") and v.isdigit()}
            if resp.usage is not None:
                fold._increments += fold._weigh(resp.usage.input_tokens, resp.usage.output_tokens, details)
            for i, call in enumerate(resp.tool_calls):
                if call.status == "pending":
                    asks = harness.tool_aliases.get(call.tool_name, call.tool_name) in _ASKS
                    fold.calls[call.external_id or f"?{i}"] = _Call(call.tool_name, _tell(call.input), asks)
        if conv.session_usage:
            fold._increments = sum((u.input_tokens or 0) + (u.output_tokens or 0) for u in conv.session_usage)
        fold._over = None
        return fold

    def row(self, *, sid: str, ref: str, rev: str, grew_at: float, now: float) -> LiveRow:
        over, calls = self.over, list(self.calls.values())
        if over is True and not calls:
            state, since = "ended", _epoch(self.last_at) or grew_at
        elif calls and any(c.asks for c in calls):
            state, since = "asked", _epoch(self.last_at) or grew_at
        elif over is None and not calls:
            state, since = "grew", grew_at
        elif now - grew_at <= WORKING_S:
            state, since = "working", _epoch(self.turn_at) or grew_at
        else:
            state, since = "quiet", grew_at
        shown = next((c for c in calls if c.asks), calls[0] if calls else None)
        name, parent = self.harness.name, self.parent
        parent_ref = session_ref(name, canonical_sid(name, parent)) if parent else None
        return LiveRow(
            session_id=sid,
            canonical_ref=ref,
            harness=name,
            state=state,
            rev=rev,
            minutes=int(max(0.0, now - since) // 60),
            grew_at=grew_at,
            since=since,
            parent_id=session_id(parent_ref) if parent_ref else None,
            parent_ref=parent_ref,
            workspace_path=self.workspace,
            model=self.models.most_common(1)[0][0] if self.models else self._context_model,
            branch=self.branch,
            attributes=dict(self.attributes),
            texts=tuple(self.texts),
            asides=tuple(self.asides),
            started_at=self.first_at,
            turns=self.turns,
            tokens=self.tokens,
            tool=shown.name if shown else "",
            tool_input=shown.line if shown else "",
            open_calls=len(calls),
            said=self.said,
            headless=self.headless,
        )


def _agent_meta(harness: Harness, follower: Follower) -> dict[str, str]:
    """A Claude Code agent's type and task, from the file beside its log (its decoder states them only at the end)."""
    raw = follower.bundle.side.get("meta") if harness.name == "claude_code" else None
    if not isinstance(raw, bytes):
        return {}
    try:
        meta = json.loads(raw)
    except ValueError:
        return {}
    named = (("subagent_type", "agentType"), ("agent_description", "description"))
    return {ours: str(meta[theirs]) for ours, theirs in named if isinstance(meta, dict) and meta.get(theirs)}


def _name(harness: Harness, key: SessionKey) -> tuple[str, str]:
    ref = session_ref(harness.name, canonical_sid(harness.name, key.sid, path_key=key))
    return session_id(ref), ref


def _rev(follower: Follower) -> str:
    at = follower.cursor
    return f"{at.inode or 0:x}.{at.offset:x}"


class _Tail:
    """A log read line by line as it grows."""

    def __init__(self, harness: Harness, path: Path, cache: SideCache) -> None:
        self.harness, self.path = harness, path
        self.key = harness.key(path)
        self.gone = False
        self._follower = Follower(harness, path, cache=cache)
        self._fold = _Fold(harness)

    def pull(self) -> None:
        new, reset = self._follower.poll()
        self.gone = self._follower.deleted
        if reset:
            self._fold = _Fold(self.harness)
        for _at, rec, line in new:
            self._fold.feed(rec, line)
        if new or reset:
            bundle = self._follower.bundle
            session = self.harness.default_session(bundle) if self.harness.default_session else None
            self._fold.workspace = self._fold.workspace or (session.workspace_path if session else None)
            self._fold.attributes.update(_agent_meta(self.harness, self._follower))
            if self.key is not None and self.key.parent and self._fold.parent is None:
                self._fold.parent = f"{self.harness.name}::{self.key.parent}"

    def rows(self, grew_at: float, now: float) -> Iterator[LiveRow]:
        if self.key is not None and self._fold.begun:
            sid, ref = _name(self.harness, self.key)
            yield self._fold.row(sid=sid, ref=ref, rev=_rev(self._follower), grew_at=grew_at, now=now)


class _Whole:
    """A source that has to be decoded whole, and is only when it changed. It may hold many sessions."""

    def __init__(self, harness: Harness, path: Path, cache: SideCache) -> None:
        self.harness, self.path, self._cache = harness, path, cache
        self.gone = False
        self._signature: tuple[int, ...] | None = None
        self._folds: list[tuple[LiveSession, _Fold]] = []

    def pull(self) -> None:
        signature = _signature(self.harness, self.path)
        self.gone = signature is None
        if signature is not None and signature != self._signature:
            decoded = decode_file(self.harness, self.path, cache=self._cache)
            self._signature = signature
            self._folds = [(sess, _Fold.of(self.harness, conv)) for sess, conv in decoded]

    def rows(self, grew_at: float, now: float) -> Iterator[LiveRow]:
        stamps = [(_epoch(fold.last_at) or 0.0, n) for n, (_sess, fold) in enumerate(self._folds)]
        for (sess, fold), stamp in zip(self._folds, stamps, strict=True):
            # Of several sessions in one source, only the latest is known to have grown when the source did.
            last = grew_at if stamp == max(stamps) else min(grew_at, stamp[0])
            if fold.begun:
                rev = f"{fold.last_at}.{fold.turns}.{len(fold.calls)}.{fold.tokens}"
                yield fold.row(sid=sess.session_id, ref=sess.canonical_ref, rev=rev, grew_at=last, now=now)


def _signature(harness: Harness, path: Path) -> tuple[int, ...] | None:
    """What changes when a source is written or replaced: ``(mtime_ns, inode, size, ...)``, None when it is gone.

    A harness whose source is a database (SQLite) commits to a write-ahead log beside it first. An empty one says
    nothing: SQLite makes it for whoever only reads.
    """
    try:
        st = path.stat()
    except OSError:
        return None
    if harness.journal or not harness.lines:
        with contextlib.suppress(OSError):
            if (wal := path.with_name(path.name + "-wal").stat()).st_size:
                return max(st.st_mtime_ns, wal.st_mtime_ns), st.st_ino, st.st_size, wal.st_size
    return st.st_mtime_ns, st.st_ino, st.st_size


@dataclass
class _Watched:
    log: _Tail | _Whole
    grew_at: float
    #: None until it is first read; then the time before which it is not read again (a dear read is not repeated
    #: at once).
    due: float | None = None


class _Reading:
    """One open session, its records kept, so that growth costs the new lines and an assembly, not the whole log."""

    def __init__(self, harness: Harness, path: Path, ref: str, cache: SideCache) -> None:
        self.harness, self.path, self.ref, self._cache = harness, path, ref, cache
        self._follower = Follower(harness, path, cache=cache) if followed(harness) else None
        self._records: list[Record] = []
        self._signature: tuple[int, ...] | None = None
        self._now: LiveReading | None = None

    def read(self) -> LiveReading | None:
        return self._read_whole() if self._follower is None else self._read_tail(self._follower)

    def _read_tail(self, tail: Follower) -> LiveReading | None:
        new, reset = tail.poll()
        if tail.deleted:
            return None
        if reset:
            self._records.clear()
        self._records.extend(rec for _at, rec, _line in new)
        if new or reset:
            session = self.harness.default_session(tail.bundle) if self.harness.default_session else None
            assembler = Assembler(self.harness.info, default_session=session)
            if about := _agent_meta(self.harness, tail):
                assembler.feed(Meta(attributes=about))
            for rec in self._records:
                assembler.feed(rec)
            try:
                found = assembler.finish().conversations
            except AssemblyError:  # Nothing in it is dated yet.
                found = []
            self._now = LiveReading(self.harness, tail.bundle.key, _rev(tail), found[0]) if found else None
        return self._now

    def _read_whole(self) -> LiveReading | None:
        signature = _signature(self.harness, self.path)
        if signature is None:
            return None
        if signature != self._signature:
            decoded = decode_file(self.harness, self.path, cache=self._cache)
            conv = next((c for sess, c in decoded if sess.canonical_ref == self.ref), None)
            key = self.harness.key(self.path) if len(decoded) == 1 else None
            self._signature = signature
            self._now = LiveReading(self.harness, key, ".".join(map(str, signature)), conv) if conv else None
        return self._now


_Place = tuple[Harness, Path, str]


class LiveBoard:
    """The sessions of ``harnesses`` (:func:`siftd.config.harnesses`) whose logs grew lately. Safe to ask from several
    threads; nothing runs when nobody asks."""

    def __init__(
        self,
        harnesses: Iterable[Harness],
        *,
        roots: Mapping[str, Iterable[Path]] | None = None,
        clock: Callable[[], float] = time.time,
        pace: Callable[[], float] = time.monotonic,
        look_every: float = 1.0,
        walk_every: float = 5.0,
        open_readings: int = 3,
    ) -> None:
        self._harnesses, self._clock, self._pace = tuple(harnesses), clock, pace
        self._roots = {k: tuple(v) for k, v in roots.items()} if roots is not None else None
        self._look_every, self._walk_every, self._open_readings = look_every, walk_every, open_readings
        self._cache = SideCache()
        self._looking, self._opening = threading.Lock(), threading.Lock()
        self._watched: dict[Path, _Watched] = {}
        #: The logs of sessions that sent out one on the board: watched for as long as that one is.
        self._awaited: set[Path] = set()
        #: Every source whose path alone names its session, live or not: where a reading finds its log.
        self._named: dict[Path, tuple[str, str] | None] = {}
        self._places: dict[str, _Place] = {}
        self._rows: tuple[LiveRow, ...] = ()
        self._looked = self._walk_due = float("-inf")
        self._readings: dict[str, _Reading] = {}

    def rows(self, window: float = WINDOW_S) -> tuple[LiveRow, ...]:
        """The sessions whose logs grew within ``window`` seconds (at most :data:`WATCH_S`), agents included,
        and the ones those were sent out by: a session that waits for its agent writes nothing meanwhile.

        Two askers at once get one look: the second waits for the first's and takes its answer.
        """
        with self._looking:
            if self._pace() - self._looked >= self._look_every:
                self._look()
                self._looked = self._pace()
            oldest = self._clock() - window
            by_id = {r.session_id: r for r in self._rows}
            shown: set[str] = set()
            for row in self._rows if window > 0 else ():
                if row.grew_at >= oldest:
                    shown.update((row.session_id, *_above(row, by_id)))
            return tuple(r for r in self._rows if r.session_id in shown)

    def _look(self) -> None:
        began = self._pace()
        now = self._clock()
        if began >= self._walk_due:
            self._walk(now - WATCH_S)
            ended = self._pace()
            # Finding new logs is nearly all a look costs (every log on disk is named), so it may take 2% of the time.
            self._walk_due = ended + max(self._walk_every, 50 * (ended - began))
        rows: list[LiveRow] = []
        for path, seen in sorted(self._watched.items(), key=lambda item: -item[1].grew_at):
            started = self._pace()
            if seen.due is None and now - seen.grew_at > WINDOW_S and started - began > self._look_every:
                continue  # This look already took long, and no list shows that log yet: read it in a later one.
            if seen.due is None or started >= seen.due:
                self._pull(path, seen)
                took = self._pace() - started
                seen.due = started + (10 * took if took > 0.1 else 0.0)
            if seen.log.gone or (now - seen.grew_at > WATCH_S and path not in self._awaited):
                del self._watched[path]
                continue
            for row in seen.log.rows(seen.grew_at, now):
                rows.append(row)
                self._places[row.session_id] = (seen.log.harness, path, row.canonical_ref)
        self._rows = with_agents(rows)
        senders = [self._places[r.parent_id] for r in rows if r.parent_id in self._places]
        self._awaited = {path for _harness, path, _ref in senders}
        for harness, path, _ref in senders:
            self._watch(harness, path)  # Read in the next look.

    def _watch(self, harness: Harness, path: Path) -> None:
        if path in self._watched or (signature := _signature(harness, path)) is None:
            return
        with contextlib.suppress(OSError, ValueError, DecodeError):
            log = (_Tail if followed(harness) else _Whole)(harness, path, self._cache)
            self._watched[path] = _Watched(log, signature[0] / 1e9)

    def _pull(self, path: Path, seen: _Watched) -> None:
        if (signature := _signature(seen.log.harness, path)) is not None:
            seen.grew_at = signature[0] / 1e9
        try:
            seen.log.pull()
        except (OSError, ValueError, DecodeError):  # One unreadable log does not take the others' board down.
            seen.log.gone = True

    def _walk(self, oldest: float) -> None:
        """Find logs that began, or grew again, since the last walk. Its cost is the number of logs on disk."""
        places: dict[str, _Place] = {}
        named: dict[Path, tuple[str, str] | None] = {}
        for harness in self._harnesses:
            if self._roots is not None and harness.name not in self._roots:
                continue
            for path in discover(harness, self._roots[harness.name] if self._roots is not None else None):
                if (signature := _signature(harness, path)) is None:
                    continue
                if path not in self._named:
                    key = harness.key(path)
                    self._named[path] = _name(harness, key) if key is not None else None
                if (name := self._named[path]) is not None:
                    places[name[0]] = (harness, path, name[1])
                named[path] = name
                if signature[0] / 1e9 >= oldest:
                    self._watch(harness, path)
        self._places, self._named = places, named

    def reading(self, sid: str) -> LiveReading | None:
        """The whole of one session as its log stands, or None when this machine has no log of it.

        It answers for any log here, in the window or not: a session somebody is reading does not end when it
        goes quiet. The last few opened keep their records in memory; the rest are read again when asked for.
        """
        self.rows()
        with self._looking:
            place = self._places.get(sid)
        if place is None:
            return None
        with self._opening:
            reading = self._readings.pop(sid, None)
            try:
                if reading is None or reading.path != place[1]:
                    reading = _Reading(*place, self._cache)
                now = reading.read()
            except (OSError, ValueError, DecodeError):
                return None
            if now is not None:
                self._readings[sid] = reading
                while len(self._readings) > self._open_readings:
                    del self._readings[next(iter(self._readings))]
            return now


def _above(row: LiveRow, by_id: Mapping[str, LiveRow]) -> list[str]:
    """The sessions ``row`` was sent out by, nearest first, as far as they are on the board."""
    out: list[str] = []
    above = row.parent_id
    while above is not None and above in by_id and above != row.session_id and above not in out:
        out.append(above)
        above = by_id[above].parent_id
    return out


def with_agents(rows: Iterable[LiveRow]) -> tuple[LiveRow, ...]:
    """Each row with its running agents counted, and in their state where its own turn only waits for them."""
    by_id = {r.session_id: r for r in rows}
    running: dict[str, list[LiveRow]] = {}
    for row in by_id.values():
        owes = row.state == "quiet" and row.open_calls == 0
        if row.state in ("ended", "grew") or (owes and row.minutes >= REPLY_MINUTES):
            continue
        for above in _above(row, by_id):
            running.setdefault(above, []).append(row)
    return tuple(_carried(row, running.get(row.session_id, [])) for row in by_id.values())


def _carried(row: LiveRow, agents: list[LiveRow]) -> LiveRow:
    if not agents:
        return row
    row = replace(row, running=len(agents))
    if row.state in ("asked", "working"):
        return row
    if working := [a for a in agents if a.state == "working"]:
        first = min(working, key=lambda a: a.since)
        return replace(row, state="working", since=first.since, minutes=first.minutes)
    latest = max((*agents, row) if row.state == "quiet" else agents, key=lambda a: a.since)
    return replace(row, state="quiet", since=latest.since, minutes=latest.minutes)


__all__ = [
    "STATES",
    "WATCH_S",
    "WINDOW_S",
    "WORKING_S",
    "LiveBoard",
    "LiveReading",
    "LiveRow",
    "followed",
    "one_line",
    "with_agents",
]
