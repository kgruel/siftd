"""Live session introspection (bypasses the disposable index).

Uses ONLY the public ``harnesslog`` API (``discover``, ``open_file``,
``assemble``, ``Follower``, ``Cursor``, ``harnesslog.decoders.HARNESSES``) —
zero internal decoder imports (enforced by ``tests/architecture/``).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, tzinfo
from pathlib import Path

from harnesslog import (
    AssemblyError,
    Cursor,
    DecodeError,
    Follower,
    Harness,
    SideCache,
    assemble,
    discover,
    open_file,
)
from harnesslog.decoders import HARNESSES
from harnesslog.records import (
    PromptRec,
    Record,
    ResponseRec,
    ToolCallRec,
    ToolResultRec,
    UsageRec,
)
from harnesslog.tree import ContentBlock, Conversation, Response

from siftd.ids import canonical_sid, parse_session_ref, session_id, session_ref


@dataclass(frozen=True)
class LiveSession:
    """Summary of one live/recent session file discovered on disk."""

    session_id: str
    canonical_ref: str
    harness: str
    path: Path
    mtime: float
    workspace_path: str | None = None
    model: str | None = None
    branch: str | None = None
    turns: int = 0


@dataclass(frozen=True)
class FollowTurn:
    """One live turn projected from :class:`harnesslog.Follower` records."""

    role: str  # 'user' | 'assistant'
    timestamp: str | None
    text: str | None
    tool_calls: tuple[tuple[str, int], ...] = ()
    input_tokens: int = 0
    output_tokens: int = 0


class AmbiguousSessionError(ValueError):
    """Raised when a session prefix matches more than one live session."""

    def __init__(self, prefix: str, matches: tuple[LiveSession, ...]) -> None:
        self.prefix = prefix
        self.matches = matches
        names = ", ".join(m.session_id for m in matches[:5])
        super().__init__(f"ambiguous session prefix {prefix!r}: matches {len(matches)} sessions ({names})")


@dataclass
class _PendingAssistant:
    key: str | None = None
    timestamp: str | None = None
    texts: list[str] = field(default_factory=list)
    tool_counts: dict[str, int] = field(default_factory=dict)
    input_tokens: int = 0
    output_tokens: int = 0

    def has_content(self) -> bool:
        return bool(self.texts or self.tool_counts or self.input_tokens or self.output_tokens)

    def to_turn(self) -> FollowTurn:
        text = "\n".join(t for t in self.texts if t) or None
        return FollowTurn(
            role="assistant",
            timestamp=self.timestamp,
            text=text,
            tool_calls=tuple(self.tool_counts.items()),
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
        )


def _local_tz() -> tzinfo:
    return datetime.now().astimezone().tzinfo or UTC


def _extract_text(blocks: Iterable[ContentBlock]) -> str | None:
    parts: list[str] = []
    for block in blocks:
        if block.block_type != "text":
            continue
        raw = block.content
        text = raw.get("text") if isinstance(raw, dict) else (raw if isinstance(raw, str) else None)
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
    return "\n".join(parts) if parts else None


def _conversation_model(conv: Conversation) -> str | None:
    model: str | None = None
    for resp in conv.preamble:
        if resp.model:
            model = resp.model
    for prompt in conv.prompts:
        for resp in prompt.responses:
            if resp.model:
                model = resp.model
    return model


def _response_to_turn(resp: Response) -> FollowTurn:
    counts: dict[str, int] = {}
    for tc in resp.tool_calls:
        counts[tc.tool_name] = counts.get(tc.tool_name, 0) + 1
    in_tok = resp.usage.input_tokens or 0 if resp.usage is not None else 0
    out_tok = resp.usage.output_tokens or 0 if resp.usage is not None else 0
    return FollowTurn(
        role="assistant",
        timestamp=resp.timestamp,
        text=_extract_text(resp.content),
        tool_calls=tuple(counts.items()),
        input_tokens=in_tok,
        output_tokens=out_tok,
    )


def conversation_to_turns(conv: Conversation) -> list[FollowTurn]:
    """Project an assembled :class:`harnesslog.tree.Conversation` into :class:`FollowTurn` items."""
    turns: list[FollowTurn] = []
    for resp in conv.preamble:
        turns.append(_response_to_turn(resp))
    for prompt in conv.prompts:
        turns.append(
            FollowTurn(
                role="user",
                timestamp=prompt.timestamp,
                text=_extract_text(prompt.content),
            )
        )
        for resp in prompt.responses:
            turns.append(_response_to_turn(resp))
    return turns


def project_records(records: Iterable[Record]) -> list[FollowTurn]:
    """Project a stream of :mod:`harnesslog.records` into :class:`FollowTurn` items."""
    out: list[FollowTurn] = []
    pending: _PendingAssistant | None = None

    def flush() -> None:
        nonlocal pending
        if pending is not None and pending.has_content():
            out.append(pending.to_turn())
        pending = None

    for rec in records:
        if isinstance(rec, PromptRec):
            flush()
            out.append(
                FollowTurn(
                    role="user",
                    timestamp=rec.at,
                    text=_extract_text(rec.content),
                )
            )
        elif isinstance(rec, ResponseRec):
            text = _extract_text(rec.content)
            same_key = pending is not None and rec.key is not None and pending.key == rec.key
            append_tool_only = pending is not None and rec.key is None and text is None
            if not same_key and not append_tool_only:
                flush()
                pending = _PendingAssistant(key=rec.key, timestamp=rec.at)
            assert pending is not None
            if pending.timestamp is None and rec.at is not None:
                pending.timestamp = rec.at
            if text:
                pending.texts.append(text)
            if rec.usage is not None:
                if rec.usage.input_tokens is not None:
                    pending.input_tokens = rec.usage.input_tokens
                if rec.usage.output_tokens is not None:
                    pending.output_tokens = rec.usage.output_tokens
        elif isinstance(rec, ToolCallRec):
            if pending is None:
                pending = _PendingAssistant(key=rec.parent_key, timestamp=rec.at)
            if pending.timestamp is None and rec.at is not None:
                pending.timestamp = rec.at
            pending.tool_counts[rec.name] = pending.tool_counts.get(rec.name, 0) + 1
        elif isinstance(rec, UsageRec):
            if pending is None:
                pending = _PendingAssistant(key=rec.target_key, timestamp=rec.at)
            if pending.timestamp is None and rec.at is not None:
                pending.timestamp = rec.at
            pending.input_tokens += rec.usage.input_tokens or 0
            pending.output_tokens += rec.usage.output_tokens or 0
        elif isinstance(rec, ToolResultRec):
            flush()

    flush()
    return out


def _decode_file(
    harness: Harness,
    path: Path,
    *,
    cache: SideCache | None = None,
) -> list[tuple[LiveSession, Conversation]]:
    try:
        mtime = path.stat().st_mtime
        tz = _local_tz() if harness.local_time else None
        bundle = open_file(harness, path, tz=tz, cache=cache)
        asm = assemble(bundle)
    except (OSError, ValueError, DecodeError, AssemblyError):
        return []

    out: list[tuple[LiveSession, Conversation]] = []
    single = len(asm.conversations) == 1
    for conv in asm.conversations:
        try:
            ext_id = conv.external_id.replace(" ", "T") if harness.name == "aider" else conv.external_id
            sid = canonical_sid(harness.name, ext_id, path_key=bundle.key if single else None)
            ref = session_ref(harness.name, sid)
            sid_hash = session_id(ref)
        except ValueError:
            continue
        out.append(
            (
                LiveSession(
                    session_id=sid_hash,
                    canonical_ref=ref,
                    harness=harness.name,
                    path=path,
                    mtime=mtime,
                    workspace_path=conv.workspace_path,
                    model=_conversation_model(conv),
                    branch=conv.branch,
                    turns=conv.turn_count,
                ),
                conv,
            )
        )
    return out


def list_live_sessions(
    *,
    harnesses: tuple[Harness, ...] | None = None,
    limit: int = 20,
    roots: Mapping[str, Iterable[Path]] | None = None,
    workspace: str | None = None,
    branch: str | None = None,
    since_seconds: float | None = None,
) -> list[LiveSession]:
    """Discover and summarize active/recent session files directly from harness roots."""
    if limit <= 0:
        return []
    selected = harnesses if harnesses is not None else HARNESSES
    cutoff = time.time() - since_seconds if since_seconds is not None else None

    candidates: list[tuple[float, Harness, Path]] = []
    for harness in selected:
        harness_roots = roots.get(harness.name) if roots is not None else None
        if roots is not None and harness_roots is None:
            continue
        for path in discover(harness, harness_roots):
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if cutoff is not None and mtime < cutoff:
                continue
            candidates.append((mtime, harness, path))

    candidates.sort(key=lambda item: (-item[0], str(item[2])))
    ws_needle = workspace.lower() if workspace else None
    br_needle = branch.lower() if branch else None

    cache = SideCache()
    sessions: list[LiveSession] = []
    for _mtime, harness, path in candidates:
        for session, _conv in _decode_file(harness, path, cache=cache):
            if ws_needle and (not session.workspace_path or ws_needle not in session.workspace_path.lower()):
                continue
            if br_needle and (not session.branch or br_needle not in session.branch.lower()):
                continue
            sessions.append(session)
            if len(sessions) >= limit:
                return sessions
    return sessions


def find_live_session(
    prefix: str,
    *,
    harnesses: tuple[Harness, ...] | None = None,
    roots: Mapping[str, Iterable[Path]] | None = None,
) -> tuple[Harness, LiveSession] | None:
    """Resolve a session ID, canonical ref, raw sid, or unique prefix on disk."""
    needle = prefix.strip()
    if not needle:
        return None
    selected = harnesses if harnesses is not None else HARNESSES
    by_name = {h.name: h for h in selected}
    sessions = list_live_sessions(harnesses=selected, limit=10_000, roots=roots)

    exact: list[LiveSession] = []
    prefixed: list[LiveSession] = []
    for sess in sessions:
        _, raw_sid = parse_session_ref(sess.canonical_ref)
        keys = (sess.session_id, sess.canonical_ref, raw_sid, sess.path.stem)
        if needle in keys:
            exact.append(sess)
        elif any(k.startswith(needle) for k in keys):
            prefixed.append(sess)

    matches = exact if exact else prefixed
    if not matches:
        return None
    if len(matches) > 1:
        raise AmbiguousSessionError(needle, tuple(matches))
    chosen = matches[0]
    return by_name[chosen.harness], chosen


def read_live_session(
    harness: Harness,
    path: Path,
    *,
    last_n: int | None = None,
    target_session_id: str | None = None,
) -> tuple[LiveSession, list[FollowTurn]]:
    """Read a live session file via ``open_file`` + ``assemble`` and project its turns."""
    decoded = _decode_file(harness, Path(path))
    if not decoded:
        raise FileNotFoundError(f"no readable session at {path}")
    chosen = decoded[-1]
    if target_session_id:
        for item in decoded:
            if item[0].session_id == target_session_id or item[0].canonical_ref == target_session_id:
                chosen = item
                break
    session, conv = chosen
    turns = conversation_to_turns(conv)
    if last_n is not None and last_n > 0:
        turns = turns[-last_n:]
    return session, turns


def follow_live_session(
    harness: Harness,
    path: Path,
    *,
    on_turn: Callable[[FollowTurn], None],
    from_end: bool = False,
    cursor: Cursor | None = None,
    poll_interval: float = 0.5,
    timeout: float | None = None,
) -> Cursor:
    """Tail ``path`` using :class:`harnesslog.Follower`, stopping cleanly on deletion or timeout."""
    tz = _local_tz() if harness.local_time else None
    follower = Follower(harness, Path(path), from_end=from_end, cursor=cursor, tz=tz)
    deadline = time.monotonic() + timeout if timeout is not None else None
    step = max(poll_interval, 0.001)

    try:
        while True:
            items, _reset = follower.poll()
            if follower.deleted:
                return follower.cursor
            if items:
                for turn in project_records(rec for _, rec, _ in items):
                    on_turn(turn)
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return follower.cursor
                time.sleep(min(step, remaining))
            else:
                time.sleep(step)
    except KeyboardInterrupt:
        return follower.cursor


__all__ = [
    "AmbiguousSessionError",
    "FollowTurn",
    "LiveSession",
    "conversation_to_turns",
    "find_live_session",
    "follow_live_session",
    "list_live_sessions",
    "project_records",
    "read_live_session",
]
