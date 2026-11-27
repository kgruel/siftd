"""Follow mode: tail a live session file and render turns as they arrive.

This module handles parsing and the poll loop. Rendering is done by
callbacks provided by the CLI layer (which can import ``output``).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from siftd.adapters.claude_code import effective_role, message_id_of
from siftd.adapters.sdk import canonicalize_tool_name, extract_tool_hint
from siftd.domain.peek import PeekExchange, PeekNarrativeBlock, PeekToolCall, cache_inclusive_input_tokens

if TYPE_CHECKING:
    from siftd.peek.types import SessionDetail


@dataclass
class FollowEvent:
    """Parsed data from a single JSONL record (user or assistant turn).

    Module-local to decouple parse from render.  Not a domain type.

    ``input_tokens``/``output_tokens`` are this event's share of its message's usage:
    parse_record() fills in the record's own usage, and follow_session() replaces it
    with the change from the message's prior charge (charge_usage), so summing the
    events of a stream yields each message's final counts (#97).
    """

    timestamp: str | None = None
    text: str | None = None
    tool_calls: list[tuple[str, int, list[str]]] = field(default_factory=list)
    """List of (canonical_name, count, hints)."""
    narrative: list[PeekNarrativeBlock] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    is_user: bool = False
    message_id: str | None = None
    """API message.id; records sharing one id are one streamed message."""
    cache_inclusive_input_tokens: int | None = None

    @property
    def shows_output(self) -> bool:
        """True when a text rendering has something to show; False for usage-only events."""
        return bool(self.is_user or self.text or self.narrative or self.tool_calls)

    @classmethod
    def assistant_exchange(cls, exchange: PeekExchange) -> FollowEvent:
        """Project a snapshot or a newly decoded planner turn into the follow wire format."""
        return cls(
            timestamp=exchange.timestamp, text=exchange.response_text,
            tool_calls=[(name, count, []) for name, count in exchange.tool_calls],
            narrative=exchange.narrative, input_tokens=exchange.input_tokens,
            output_tokens=exchange.output_tokens, cache_inclusive_input_tokens=getattr(exchange, "cache_inclusive_input_tokens", None),
        )


def parse_record(
    record: dict,
    *,
    tool_aliases: dict[str, str] | None = None,
    hint_keys: dict[str, list[str]] | None = None,
    include_thinking: bool = False,
) -> FollowEvent | None:
    """Parse a single JSONL record into a FollowEvent.

    Returns None for tool_result records and non-message records.
    """
    role = effective_role(record)
    if role not in ("user", "assistant"):
        return None

    msg = record.get("message") or {}
    content = msg.get("content")
    if content is None:
        content = []
    elif isinstance(content, str):
        content = [{"type": "text", "text": content}]
    elif not isinstance(content, list):
        content = []

    timestamp = record.get("timestamp")

    if role == "user":
        # Skip tool_result records
        if any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in content
        ):
            return None

        # Extract user text
        text_parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                text_parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                t = block.get("text", "")
                if t:
                    text_parts.append(t)

        return FollowEvent(
            timestamp=timestamp,
            text="\n".join(text_parts) if text_parts else None,
            is_user=True,
        )

    # Assistant record

    # Extract text (without [tool: X] placeholders — redundant with hint lines)
    text_parts = []
    narrative: list[PeekNarrativeBlock] = []
    pending_tools: list[PeekToolCall] = []
    for block in content:
        if isinstance(block, str):
            text_parts.append(block)
            narrative.append(PeekNarrativeBlock(block_type="text", content=block))
        elif isinstance(block, dict) and block.get("type") == "text":
            t = block.get("text", "")
            if t:
                text_parts.append(t)
                narrative.append(PeekNarrativeBlock(block_type="text", content=t))
        elif (
            include_thinking
            and isinstance(block, dict)
            and block.get("type") == "thinking"
        ):
            t = block.get("thinking") or block.get("text", "")
            if isinstance(t, str) and t.strip():
                text_parts.append(f"[thinking] {t}")
                narrative.append(PeekNarrativeBlock(block_type="thinking", content=t))
        elif isinstance(block, dict) and block.get("type") == "tool_use":
            raw_name = block.get("name", "unknown")
            canonical = raw_name
            if tool_aliases:
                canonical = canonicalize_tool_name(raw_name, tool_aliases)
            hint = None
            if hint_keys:
                raw_input = block.get("input")
                input_dict = raw_input if isinstance(raw_input, dict) else {}
                hint = extract_tool_hint(canonical, input_dict, hint_keys)
            pending_tools.append(PeekToolCall(tool_name=canonical, input=hint))

    # Derive tool_counter and tool_hints from pending_tools (already has
    # canonical names and hint strings from the first pass above).
    tool_counter: Counter[str] = Counter()
    tool_hints: dict[str, list[str]] = {}
    for tc in pending_tools:
        tool_counter[tc.tool_name] += 1
        if tc.input:
            tool_hints.setdefault(tc.tool_name, []).append(tc.input)

    tool_calls = [
        (name, count, tool_hints.get(name, []))
        for name, count in tool_counter.most_common()
    ]
    if pending_tools:
        narrative.append(PeekNarrativeBlock(block_type="tool_calls", tool_calls=pending_tools))

    text = "\n".join(text_parts) if text_parts else None
    if not text and not narrative and not tool_calls:
        return None

    return replace(
        _assistant_usage(record),
        timestamp=timestamp,
        text=text,
        tool_calls=tool_calls,
        narrative=narrative,
    )


def account_record(
    record: dict,
    *,
    charged: dict[str, tuple[int, int, int]],
    tool_aliases: dict[str, str] | None = None,
    hint_keys: dict[str, list[str]] | None = None,
    include_thinking: bool = False,
) -> FollowEvent | None:
    """parse_record plus usage accounting: the charged event for a record, or None.

    A record can carry usage its text does not show: a thinking-only or server-tool-only
    record, often a streamed message's final one. Its usage still becomes an event with
    no output (``FollowEvent.shows_output`` is False), because a charge that rides on no
    event would be missing from the stream's totals (#97).
    """
    event = parse_record(
        record,
        tool_aliases=tool_aliases,
        hint_keys=hint_keys,
        include_thinking=include_thinking,
    )
    if effective_role(record) != "assistant" or not (record.get("message") or {}).get("usage"):
        return event  # Content without a snapshot does not supersede the prior charge.
    return charge_usage(event or _assistant_usage(record), charged)


def _assistant_usage(record: dict) -> FollowEvent:
    """Read a Claude usage snapshot, including one on a record with no visible output."""
    usage = (record.get("message") or {}).get("usage") or {}
    return FollowEvent(
        input_tokens=usage.get("input_tokens") or 0,
        output_tokens=usage.get("output_tokens") or 0,
        cache_inclusive_input_tokens=cache_inclusive_input_tokens("anthropic", usage.get("input_tokens"), usage),
        message_id=message_id_of(record),
    )


def charge_usage(event: FollowEvent, charged: dict[str, tuple[int, int, int]]) -> FollowEvent:
    """Return the event with its usage as the change from its message's prior charge.

    Claude Code repeats a streamed message's growing usage on every record sharing its
    message.id, so counting each record overstates the message (#97). ``charged`` maps
    message_id to the usage already counted for it; each record is charged only the
    difference, so the stream's total per message is its final record's counts, the
    same total peek_exchanges gives. Records without a message_id are charged as-is.
    ``charged`` is the caller's per-stream state.
    """
    if event.is_user or event.message_id is None:
        return event
    prior_input, prior_output, prior_inclusive = charged.get(event.message_id, (0, 0, 0))
    inclusive = event.cache_inclusive_input_tokens
    charged[event.message_id] = (event.input_tokens, event.output_tokens, inclusive or 0)
    inclusive_delta = None
    if inclusive is not None or prior_inclusive:
        inclusive_delta = (inclusive or 0) - prior_inclusive
    return replace(
        event,
        input_tokens=event.input_tokens - prior_input,
        output_tokens=event.output_tokens - prior_output,
        cache_inclusive_input_tokens=inclusive_delta,
    )


def render_tool_line(name: str, count: int, hints: list[str]) -> str:
    """Render a single tool call line with hints.

    Rules:
    - Single call: → file.read: src/config.py
    - Multiple same tool: → file.read ×5: config.py, settings.py, main.py ... +2 more
    - No hint: → task.spawn
    - Max 3 hints shown, then elide
    """
    max_shown = 3

    if count == 1:
        if hints:
            return f"  \u2192 {name}: {hints[0]}"
        return f"  \u2192 {name}"

    # Multiple calls
    prefix = f"  \u2192 {name} \u00d7{count}"
    if not hints:
        return prefix

    shown = hints[:max_shown]
    remainder = len(hints) - max_shown
    hint_str = ", ".join(shown)
    if remainder > 0:
        hint_str += f" ... +{remainder} more"
    return f"{prefix}: {hint_str}"


def event_to_json(event: FollowEvent) -> dict:
    """Convert a FollowEvent to a JSON-serializable dict."""
    d: dict = {
        "role": "user" if event.is_user else "assistant",
        "timestamp": event.timestamp,
        "text": event.text,
    }
    if not event.is_user:
        d["input_tokens"] = event.input_tokens
        d["output_tokens"] = event.output_tokens
        d["cache_inclusive_input_tokens"] = event.cache_inclusive_input_tokens
        if event.message_id is not None:
            d["message_id"] = event.message_id
        d["tool_calls"] = [
            {"name": name, "count": count, "hints": hints}
            for name, count, hints in event.tool_calls
        ]
        if event.narrative:
            d["narrative"] = [
                {
                    "block_type": b.block_type,
                    **({"content": b.content} if b.content else {}),
                    **({"tool_calls": [
                        {"tool_name": tc.tool_name, "count": tc.count,
                         **({"input": tc.input} if tc.input else {})}
                        for tc in b.tool_calls
                    ]} if b.tool_calls else {}),
                }
                for b in event.narrative
            ]
    return d


@dataclass(frozen=True)
class FollowCursor:
    """Byte boundary and file identity used for the initial context."""
    device: int
    inode: int
    offset: int


def _prefix_lines(stream: BinaryIO, length: int) -> Iterator[bytes]:
    while length > 0:
        line = stream.readline(length)
        if not line:
            break
        length -= len(line)
        yield line


def read_follow_context(
    path: Path, *, last_n: int, include_thinking: bool,
) -> tuple[SessionDetail | None, FollowCursor | None]:
    """Assemble the initial JSONL context and capture its exact tail position."""
    from siftd.adapters import antigravity_cli, claude_code
    from siftd.adapters.assembly import AssemblyError, jsonl_units
    from siftd.adapters.peek_projection import peek_exchanges_from_assembly, peek_scan_from_assembly
    from siftd.domain import Source
    from siftd.peek.reader import _find_adapter_for_file, read_session_detail
    from siftd.peek.scanner import DiscoveredFile, session_info_from_scan
    from siftd.peek.types import SessionDetail

    adapter = _find_adapter_for_file(path)
    assemble = getattr(adapter, "assemble", None)
    decoder = getattr(adapter, "decoder", None)
    if assemble is None or decoder not in (claude_code.ClaudeDecoder, antigravity_cli.AntigravityDecoder):
        return read_session_detail(path, last_n=last_n, include_thinking=include_thinking), None

    try:
        with path.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            units = jsonl_units(_prefix_lines(stream, stat.st_size))
            if decoder is antigravity_cli.AntigravityDecoder:
                units = antigravity_cli.in_step_order(units)
            assembly = assemble(Source(kind="file", location=path), units=units)
            cursor = FollowCursor(stat.st_dev, stat.st_ino, stream.tell())
    except (OSError, AssemblyError):
        return None, None

    scan = peek_scan_from_assembly(assembly)
    if scan is None:
        return None, cursor
    file_info = DiscoveredFile(path, stat.st_mtime, adapter, getattr(adapter, "NAME"))
    enrich = getattr(adapter, "peek_enrich", None)
    info = session_info_from_scan(file_info, enrich(path, scan) if enrich else scan)
    exchanges = peek_exchanges_from_assembly(
        assembly, last_n, include_thinking=include_thinking, tool_aliases=getattr(adapter, "TOOL_ALIASES", None),
    )
    return SessionDetail(info, exchanges[0].timestamp if exchanges else None, exchanges), cursor


def follow_session(
    path: Path,
    *,
    json_mode: bool = False,
    poll_interval: float = 0.5,
    render: Callable[[FollowEvent], None] | None = None,
    on_turn: Callable[[FollowEvent], None] | None = None,
    include_thinking: bool = False,
    timeout: float | None = None,
    ready_event: threading.Event | None = None,
    cursor: FollowCursor | None = None,
) -> None:
    """Follow a live session file, emitting events as they arrive.

    Args:
        path: Path to the session JSONL file.
        json_mode: If True, output NDJSON to stdout.
        poll_interval: Seconds between polls for new data.
        render: Callback to render an event (text mode).  If None, events
                are silently consumed (useful with on_turn for testing).
        on_turn: Optional callback for testing (receives each FollowEvent).
        include_thinking: If True, include thinking blocks in output.
        timeout: If set, exit after this many seconds of wall-clock time.
    """
    from siftd.peek.reader import _find_adapter_for_file

    adapter = _find_adapter_for_file(path)
    account = _record_accountant(path, adapter, include_thinking)
    f = None
    start_time = time.time() if timeout is not None else None
    try:
        try:
            f = path.open("rb")
            stat = os.fstat(f.fileno())
            last_inode = stat.st_ino
            last_dev = stat.st_dev
            last_size = stat.st_size if cursor is None else cursor.offset
            if cursor and ((cursor.device, cursor.inode) != (last_dev, last_inode) or last_size > stat.st_size):
                last_size = 0  # New incarnation since the initial context.
            buf = _seed_charges(f, last_size, account)
        except OSError:
            return
        finally:
            if ready_event is not None:
                ready_event.set()

        while True:
            if timeout is not None and start_time is not None:
                elapsed = time.time() - start_time
                if elapsed >= timeout:
                    break

            try:
                time.sleep(poll_interval)
            except KeyboardInterrupt:
                break

            try:
                stat = path.stat()
                current_size = stat.st_size
            except OSError:
                break

            if stat.st_ino != last_inode or stat.st_dev != last_dev:
                if f:
                    f.close()
                try:
                    f = path.open("rb")
                except OSError:
                    break
                last_inode = stat.st_ino
                last_dev = stat.st_dev
                last_size = 0
                buf = b""
                account = _record_accountant(path, adapter, include_thinking)
                f.seek(0)

            # Handle file truncation
            if current_size < last_size:
                f.seek(0)
                last_size = 0
                buf = b""
                account = _record_accountant(path, adapter, include_thinking)

            if current_size == last_size:
                continue

            last_size = current_size
            chunk = f.read()
            if not chunk:
                continue

            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                event = _account_line(line, account)
                if event is None:
                    continue

                if on_turn:
                    on_turn(event)

                if json_mode:
                    print(json.dumps(event_to_json(event), separators=(",", ":")))
                    sys.stdout.flush()
                elif render and event.shows_output:
                    render(event)

    except KeyboardInterrupt:
        pass
    finally:
        if f:
            f.close()

    if not json_mode:
        print("\n(follow stopped)", file=sys.stderr)


def _account_line(line: bytes, account: Callable[[dict], FollowEvent | None]) -> FollowEvent | None:
    """The charged event for one JSONL line, or None for a blank, invalid or non-turn line."""
    line = line.strip()
    if not line:
        return None
    try:
        record = json.loads(line)
    except ValueError:
        return None
    if not isinstance(record, dict):
        return None
    return account(record)


def _seed_charges(f: BinaryIO, length: int, account: Callable[[dict], FollowEvent | None]) -> bytes:
    """Charge complete records in the rendered prefix without emitting them.

    Runs the live accounting over the file's existing lines, so a message's charge
    after attach equals what the initial context showed for it. Leaves ``f`` at the end of
    that prefix and returns the trailing partial line (empty after a newline),
    which the live tail completes.

    A last line that is already a complete record, merely unterminated, is the
    initial context's too (peek parsed it), so it is seeded and consumed here: the
    newline that later terminates it then arrives as a blank line the tail skips.
    """
    f.seek(0)
    for raw in _prefix_lines(f, length):
        if not raw.endswith(b"\n"):
            try:
                json.loads(raw)
            except ValueError:
                return raw
        _account_line(raw, account)
    return b""


def _record_accountant(path: Path, adapter: object | None, include_thinking: bool) -> Callable[[dict], FollowEvent | None]:
    """Start fresh per-stream accounting when attaching or switching files."""
    from siftd.adapters import antigravity_cli

    if getattr(adapter, "decoder", None) is antigravity_cli.AntigravityDecoder:
        return _antigravity_turn_reader(path, include_thinking)
    return partial(
        account_record, charged={}, tool_aliases=getattr(adapter, "TOOL_ALIASES", None),
        hint_keys=getattr(adapter, "TOOL_HINT_KEYS", None), include_thinking=include_thinking,
    )


def _antigravity_turn_reader(path: Path, include_thinking: bool) -> Callable[[dict], FollowEvent | None]:
    """Each Antigravity planner step declares a whole response and all its calls."""
    from siftd.adapters import antigravity_cli
    from siftd.adapters.peek_projection import peek_exchange_from_turn
    from siftd.adapters.records import PromptRec, ResponseRec, ToolCallRec
    from siftd.domain import Source

    decoder = antigravity_cli.decoder(Source(kind="file", location=path))

    def read_turn(unit: dict) -> FollowEvent | None:
        records = decoder.decode_turn(unit)
        if not records or not isinstance(turn := records[0], (PromptRec, ResponseRec)):
            return None
        # Results can arrive out of order. Only the planner declaration charges a call.
        exchange = peek_exchange_from_turn(
            turn, (r for r in records[1:] if isinstance(r, ToolCallRec)), source=antigravity_cli.HARNESS_SOURCE,
            include_thinking=include_thinking, tool_aliases=antigravity_cli.TOOL_ALIASES,
        )
        if isinstance(turn, PromptRec):
            return FollowEvent(timestamp=exchange.timestamp, text=exchange.prompt_text, is_user=True)
        return FollowEvent.assistant_exchange(exchange)

    return read_turn
