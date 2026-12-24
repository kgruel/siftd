"""Live session introspection (bypasses the disposable index).

Uses ONLY the public ``harnesslog`` API (``discover``, ``open_file``,
``assemble``, ``Follower``, ``Cursor``, ``harnesslog.decoders.HARNESSES``).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from harnesslog import AssemblyError, Cursor, DecodeError, Follower, Harness, SideCache, assemble, discover, open_file
from harnesslog.decoders import HARNESSES
from harnesslog.records import PromptRec, Record, ResponseRec, ToolCallRec, ToolResultRec, UsageRec
from harnesslog.tree import ContentBlock, Conversation, Response

from siftd.ids import canonical_sid, parse_session_ref, session_id, session_ref
from siftd.paths import local_tz

RECENT = 7200.0  # seconds since a session went on, up to which it counts as one that runs now
LAST_TURNS = 5  # of a session that are read, where nobody says how many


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
    last_at: str | None = None  # when the last prompt or reply was, as the log says it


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
        self.prefix, self.matches = prefix, matches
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

    def to_turn(self) -> FollowTurn:
        return FollowTurn(
            role="assistant",
            timestamp=self.timestamp,
            text="\n".join(t for t in self.texts if t) or None,
            tool_calls=tuple(self.tool_counts.items()),
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
        )


def _extract_text(blocks: Iterable[ContentBlock]) -> str | None:
    parts = [
        text.strip()
        for blk in blocks
        if blk.block_type == "text"
        and isinstance((text := blk.content.get("text") if isinstance(blk.content, dict) else blk.content), str)
        and text.strip()
    ]
    return "\n".join(parts) if parts else None


def _response_to_turn(resp: Response) -> FollowTurn:
    counts: dict[str, int] = {}
    for tc in resp.tool_calls:
        counts[tc.tool_name] = counts.get(tc.tool_name, 0) + 1
    return FollowTurn(
        role="assistant",
        timestamp=resp.timestamp,
        text=_extract_text(resp.content),
        tool_calls=tuple(counts.items()),
        input_tokens=(resp.usage.input_tokens or 0) if resp.usage else 0,
        output_tokens=(resp.usage.output_tokens or 0) if resp.usage else 0,
    )


def conversation_to_turns(conv: Conversation) -> list[FollowTurn]:
    """Project an assembled :class:`harnesslog.tree.Conversation` into :class:`FollowTurn` items."""
    turns = [_response_to_turn(r) for r in conv.preamble]
    for prompt in conv.prompts:
        turns.append(FollowTurn(role="user", timestamp=prompt.timestamp, text=_extract_text(prompt.content)))
        turns.extend(_response_to_turn(r) for r in prompt.responses)
    return turns


def project_records(records: Iterable[Record]) -> list[FollowTurn]:
    """Project a stream of :mod:`harnesslog.records` into :class:`FollowTurn` items."""
    out: list[FollowTurn] = []
    pending: _PendingAssistant | None = None

    def flush() -> None:
        nonlocal pending
        if pending is not None and (
            pending.texts or pending.tool_counts or pending.input_tokens or pending.output_tokens
        ):
            out.append(pending.to_turn())
        pending = None

    for rec in records:
        if isinstance(rec, PromptRec):
            flush()
            out.append(FollowTurn(role="user", timestamp=rec.at, text=_extract_text(rec.content)))
        elif isinstance(rec, ResponseRec):
            text = _extract_text(rec.content)
            keep = pending is not None and (
                (rec.key is not None and pending.key == rec.key) or (rec.key is None and text is None)
            )
            if not keep:
                flush()
                pending = _PendingAssistant(key=rec.key, timestamp=rec.at)
            assert pending is not None
            pending.timestamp = pending.timestamp or rec.at
            if text:
                pending.texts.append(text)
            if rec.usage is not None:
                if rec.usage.input_tokens is not None:
                    pending.input_tokens = rec.usage.input_tokens
                if rec.usage.output_tokens is not None:
                    pending.output_tokens = rec.usage.output_tokens
        elif isinstance(rec, ToolCallRec):
            pending = pending or _PendingAssistant(key=rec.parent_key, timestamp=rec.at)
            pending.timestamp = pending.timestamp or rec.at
            pending.tool_counts[rec.name] = pending.tool_counts.get(rec.name, 0) + 1
        elif isinstance(rec, UsageRec):
            pending = pending or _PendingAssistant(key=rec.target_key, timestamp=rec.at)
            pending.timestamp = pending.timestamp or rec.at
            pending.input_tokens += rec.usage.input_tokens or 0
            pending.output_tokens += rec.usage.output_tokens or 0
        elif isinstance(rec, ToolResultRec):
            flush()

    flush()
    return out


def decode_file(
    harness: Harness, path: Path, *, cache: SideCache | None = None
) -> list[tuple[LiveSession, Conversation]]:
    """Decode one source whole: every session it holds, with its summary (none when it cannot be read)."""
    try:
        mtime = path.stat().st_mtime
        bundle = open_file(harness, path, tz=local_tz() if harness.local_time else None, cache=cache)
        asm = assemble(bundle)
    except (OSError, ValueError, DecodeError, AssemblyError):
        return []

    out: list[tuple[LiveSession, Conversation]] = []
    single = len(asm.conversations) == 1
    for conv in asm.conversations:
        try:
            sid = canonical_sid(harness.name, conv.external_id, path_key=bundle.key if single else None)
            ref = session_ref(harness.name, sid)
            sid_hash = session_id(ref)
        except ValueError:
            continue
        said_at = [at for p in conv.prompts for at in (p.timestamp, *(r.timestamp for r in p.responses)) if at]
        models = [r.model for r in (*conv.preamble, *(r for p in conv.prompts for r in p.responses)) if r.model]
        out.append(
            (
                LiveSession(
                    session_id=sid_hash,
                    canonical_ref=ref,
                    harness=harness.name,
                    path=path,
                    mtime=mtime,
                    workspace_path=conv.workspace_path,
                    model=models[-1] if models else None,
                    branch=conv.branch,
                    turns=conv.turn_count,
                    last_at=said_at[-1] if said_at else None,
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
        if roots is not None and harness.name not in roots:
            continue
        for path in discover(harness, roots[harness.name] if roots is not None else None):
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if cutoff is None or mtime >= cutoff:
                candidates.append((mtime, harness, path))

    candidates.sort(key=lambda item: (-item[0], str(item[2])))
    ws_needle, br_needle, cache, sessions = (
        workspace.lower() if workspace else None,
        branch.lower() if branch else None,
        SideCache(),
        [],
    )
    for _mtime, harness, path in candidates:
        for sess, _conv in decode_file(harness, path, cache=cache):
            if ws_needle and (not sess.workspace_path or ws_needle not in sess.workspace_path.lower()):
                continue
            if br_needle and (not sess.branch or br_needle not in sess.branch.lower()):
                continue
            sessions.append(sess)
            if len(sessions) >= limit:
                return sessions
    return sessions


def find_live_session(
    prefix: str,
    *,
    harnesses: tuple[Harness, ...] | None = None,
    roots: Mapping[str, Iterable[Path]] | None = None,
    since_seconds: float | None = None,
) -> tuple[Harness, LiveSession] | None:
    """Resolve a session ID, canonical ref, raw sid, or unique prefix on disk; with ``since_seconds``, among the
    sessions that went on since then alone, which is much faster."""
    needle = prefix.strip()
    if not needle:
        return None
    selected = harnesses if harnesses is not None else HARNESSES
    by_name = {h.name: h for h in selected}
    exact, prefixed = [], []
    for sess in list_live_sessions(harnesses=selected, limit=10_000, roots=roots, since_seconds=since_seconds):
        _, raw_sid = parse_session_ref(sess.canonical_ref)
        keys = (sess.session_id, sess.canonical_ref, raw_sid, sess.path.stem)
        if needle in keys:
            exact.append(sess)
        elif any(k.startswith(needle) for k in keys):
            prefixed.append(sess)
    matches = exact or prefixed
    if not matches:
        return None
    if len(matches) > 1:
        raise AmbiguousSessionError(needle, tuple(matches))
    return by_name[matches[0].harness], matches[0]


def read_live_session(
    harness: Harness,
    path: Path,
    *,
    last_n: int | None = None,
    target_session_id: str | None = None,
) -> tuple[LiveSession, list[FollowTurn]]:
    """Read a live session file via ``open_file`` + ``assemble`` and project its turns."""
    decoded = decode_file(harness, Path(path))
    if not decoded:
        raise FileNotFoundError(f"no readable session at {path}")
    chosen = next(
        (item for item in decoded if target_session_id in (item[0].session_id, item[0].canonical_ref)),
        decoded[-1],
    )
    turns = conversation_to_turns(chosen[1])
    return chosen[0], (turns[-last_n:] if last_n is not None and last_n > 0 else turns)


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
    follower = Follower(
        harness, Path(path), from_end=from_end, cursor=cursor, tz=local_tz() if harness.local_time else None
    )
    deadline, step = (time.monotonic() + timeout if timeout is not None else None), max(poll_interval, 0.001)
    try:
        while True:
            items, _reset = follower.poll()
            if follower.deleted:
                return follower.cursor
            for turn in project_records(rec for _, rec, _ in items):
                on_turn(turn)
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return follower.cursor
                time.sleep(min(step, rem))
            else:
                time.sleep(step)
    except KeyboardInterrupt:
        return follower.cursor


__all__ = [
    "LAST_TURNS",
    "RECENT",
    "AmbiguousSessionError",
    "FollowTurn",
    "LiveSession",
    "conversation_to_turns",
    "decode_file",
    "find_live_session",
    "follow_live_session",
    "list_live_sessions",
    "project_records",
    "read_live_session",
]
