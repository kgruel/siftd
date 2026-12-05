"""Token-aware text chunking for embeddings.

Provides:
- chunk_text(): splits a single text into token-bounded chunks with overlap
- extract_exchange_window_chunks(): groups prompt+response exchanges into
  token-bounded windows, the primary chunking strategy for `siftd embed` (S0)
- extract_typed_exchange_chunks(): splits each exchange into separate `prompt`
  and `response` chunks, windowed independently (S1, bench stage 2)

Token accounting uses a cheap character-based estimator, not the fastembed ONNX
tokenizer — indexing must not force a model load (a remote backend has no local
tokenizer at all). The indexer sets tighter margins for fastembed (bge's hard 512
ceiling vs the estimator's error on token-dense content) than for remote backends.
"""

from __future__ import annotations

import sqlite3

from siftd.storage.queries import fetch_conversation_exchanges, fetch_exchanges
from siftd.storage.sql_helpers import event_order

# Characters per token — the standard English heuristic (~4 chars/token). Deliberately
# an estimate: the real tokenizer lives in the backend, and every backend's true count
# differs, so the safety margins (target vs max) absorb the estimator's error.
_CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    """Estimate a text's token count from its length (ceil of chars / 4)."""
    n = len(text)
    if n == 0:
        return 0
    return (n + _CHARS_PER_TOKEN - 1) // _CHARS_PER_TOKEN


# --- Low-level: split a single text into token-bounded chunks ---


def chunk_text(
    text: str,
    *,
    target_tokens: int = 256,
    max_tokens: int = 512,
    overlap_tokens: int = 25,
) -> list[str]:
    """Split text into estimator-token-bounded chunks with overlap.

    - If text fits within target_tokens, returns it as-is.
    - Otherwise splits at sentence/word boundaries aiming for target_tokens,
      never exceeding max_tokens, with overlap_tokens of context between chunks.
    """
    text = text.strip()
    if not text:
        return []

    if estimate_tokens(text) <= target_tokens:
        return [text]

    return _split_with_overlap(text, target_tokens, max_tokens, overlap_tokens)


def _split_with_overlap(
    text: str,
    target_tokens: int,
    max_tokens: int,
    overlap_tokens: int,
) -> list[str]:
    """Split text into overlapping chunks at sentence/word boundaries."""
    # Split into sentences first, fall back to words
    sentences = _split_sentences(text)

    chunks: list[str] = []
    current_parts: list[str] = []
    current_tokens = 0

    for sentence in sentences:
        sent_tokens = estimate_tokens(sentence)

        # If a single sentence exceeds max, split it by words
        if sent_tokens > max_tokens:
            # Flush current buffer
            if current_parts:
                chunks.append(" ".join(current_parts))
                current_parts = []
                current_tokens = 0
            # Split long sentence by words
            word_chunks = _split_words(sentence, target_tokens, max_tokens, overlap_tokens)
            chunks.extend(word_chunks)
            continue

        # Would adding this sentence exceed target?
        if current_tokens + sent_tokens > target_tokens and current_parts:
            chunk_text_str = " ".join(current_parts)
            chunks.append(chunk_text_str)

            # Overlap: keep trailing sentences that fit within overlap_tokens
            overlap_parts: list[str] = []
            overlap_count = 0
            for part in reversed(current_parts):
                part_tokens = estimate_tokens(part)
                if overlap_count + part_tokens > overlap_tokens:
                    break
                overlap_parts.insert(0, part)
                overlap_count += part_tokens

            current_parts = overlap_parts + [sentence]
            current_tokens = overlap_count + sent_tokens
        else:
            current_parts.append(sentence)
            current_tokens += sent_tokens

    if current_parts:
        chunks.append(" ".join(current_parts))

    return chunks


def _split_words(
    text: str,
    target_tokens: int,
    max_tokens: int,
    overlap_tokens: int,
) -> list[str]:
    """Split text by words into estimator-token-bounded chunks."""
    words = text.split()
    chunks: list[str] = []
    current_words: list[str] = []
    current_tokens = 0

    for word in words:
        word_tokens = estimate_tokens(word)
        if current_tokens + word_tokens > target_tokens and current_words:
            chunks.append(" ".join(current_words))

            # Overlap
            overlap_words: list[str] = []
            overlap_count = 0
            for w in reversed(current_words):
                wt = estimate_tokens(w)
                if overlap_count + wt > overlap_tokens:
                    break
                overlap_words.insert(0, w)
                overlap_count += wt

            current_words = overlap_words + [word]
            current_tokens = overlap_count + word_tokens
        else:
            current_words.append(word)
            current_tokens += word_tokens

    if current_words:
        chunks.append(" ".join(current_words))

    return chunks


def _split_sentences(text: str) -> list[str]:
    """Naive sentence splitting on period/newline boundaries."""
    import re
    # Split on sentence-ending punctuation followed by space, or newlines
    parts = re.split(r'(?<=[.!?])\s+|\n+', text)
    return [p.strip() for p in parts if p.strip()]


# --- High-level: exchange-window chunking from main DB ---

def extract_exchange_window_chunks(
    main_conn: sqlite3.Connection,
    *,
    target_tokens: int = 256,
    max_tokens: int = 512,
    overlap_tokens: int = 25,
    exclude_conversation_ids: set[str] | None = None,
    conversation_id: str | None = None,
) -> list[dict]:
    """Extract exchange-window chunks from the main DB.

    Groups prompt+response into exchanges per conversation, accumulates
    into token-bounded windows, and splits oversized exchanges. Token bounds
    are estimator tokens (see :func:`estimate_tokens`).

    Returns list of dicts with keys: conversation_id, chunk_type, text,
    token_count, source_ids. ``source_ids`` carries every constituent event id
    (prompt id first, then response ids) — the bridge the hybrid engine uses.
    """
    exchanges = _load_exchanges(main_conn, exclude_conversation_ids, conversation_id)

    chunks: list[dict] = []
    for conv_id, conv_exchanges in exchanges.items():
        conv_chunks = _window_exchanges(
            conv_exchanges, target_tokens, max_tokens, overlap_tokens
        )
        for text, token_count, event_ids in conv_chunks:
            chunks.append({
                "conversation_id": conv_id,
                "chunk_type": "exchange",
                "text": text,
                "token_count": token_count,
                "source_ids": event_ids,
            })

    return chunks


def extract_typed_exchange_chunks(
    main_conn: sqlite3.Connection,
    *,
    target_tokens: int = 256,
    max_tokens: int = 512,
    overlap_tokens: int = 25,
    exclude_conversation_ids: set[str] | None = None,
    conversation_id: str | None = None,
) -> list[dict]:
    """Extract per-exchange typed chunks (S1: prompt/response split).

    Where :func:`extract_exchange_window_chunks` (S0) blends prompt+response text
    and accumulates several exchanges into one ``exchange`` window, this emits
    each side of each exchange as its own chunk, windowed independently:

    - a ``prompt`` chunk carrying ``source_ids=[prompt_id]``
    - a ``response`` chunk carrying ``source_ids=response_ids``

    Long text is split via :func:`chunk_text`; short text stays one chunk. An
    empty side yields no chunk. This raises chunk count (one exchange -> up to two
    chunks, each possibly windowed) and so leans on the conversation-rollup stage
    to control flooding — see bench-stage2-chunking-design-2026-07-06.

    Token bounds are estimator tokens (see :func:`estimate_tokens`). The caller
    still emits ``tool_summary`` chunks separately; those are unaffected here.

    Returns list of dicts with keys: conversation_id, chunk_type, text,
    token_count, source_ids.
    """
    exchanges = fetch_exchanges(
        main_conn,
        conversation_id=conversation_id,
        exclude_conversation_ids=exclude_conversation_ids,
    )

    chunks: list[dict] = []
    for ex in exchanges:
        anchor = [ex.prompt_id] if ex.prompt_id else []  # a preamble turn has no prompt
        sides = (
            (ex.prompt_text, "prompt", anchor),
            # response id anchors the FTS->chunk bridge; fall back to the turn
            # anchor if a response somehow carries text but no ids.
            (ex.response_text, "response", ex.response_ids or anchor),
        )
        for text, chunk_type, source_ids in sides:
            for piece in chunk_text(
                text,
                target_tokens=target_tokens,
                max_tokens=max_tokens,
                overlap_tokens=overlap_tokens,
            ):
                chunks.append({
                    "conversation_id": ex.conversation_id,
                    "chunk_type": chunk_type,
                    "text": piece,
                    "token_count": estimate_tokens(piece),
                    "source_ids": list(source_ids),
                })

    return chunks


def _load_exchanges(
    conn: sqlite3.Connection,
    exclude_ids: set[str] | None,
    conversation_id: str | None,
) -> dict[str, list[dict]]:
    """Load turn text grouped by conversation, in recorded order.

    Each exchange is: {"text": str, "prompt_id": str | None, "event_ids": list[str]}
    ``prompt_id`` is None for a conversation's preamble turn.
    """
    return fetch_conversation_exchanges(
        conn,
        conversation_id=conversation_id,
        exclude_conversation_ids=exclude_ids,
    )


def _window_exchanges(
    exchanges: list[dict],
    target_tokens: int,
    max_tokens: int,
    overlap_tokens: int,
) -> list[tuple[str, int, list[str]]]:
    """Accumulate exchanges into estimator-token-bounded windows.

    Returns list of (text, token_count, event_ids) tuples, where event_ids are
    all constituent event ids (each exchange's prompt id followed by its response
    ids), prompt-first so the turn anchor stays source_ids[0].
    """
    windows: list[tuple[str, int, list[str]]] = []
    current_parts: list[str] = []
    current_ids: list[str] = []
    current_tokens = 0

    for exchange in exchanges:
        text = exchange["text"]
        # Prompt id first (turn anchor), response ids follow; older callers that
        # only carried prompt_id degrade to a one-element list.
        event_ids = exchange.get("event_ids") or ([exchange["prompt_id"]] if exchange["prompt_id"] else [])
        token_count = estimate_tokens(text)

        # If single exchange exceeds max, split it
        if token_count > max_tokens:
            # Flush current window
            if current_parts:
                window_text = "\n\n".join(current_parts)
                windows.append((window_text, estimate_tokens(window_text), current_ids))
                current_parts = []
                current_ids = []
                current_tokens = 0

            # Split the oversized exchange — all sub-chunks reference the same events
            sub_chunks = chunk_text(
                text,
                target_tokens=target_tokens,
                max_tokens=max_tokens,
                overlap_tokens=overlap_tokens,
            )
            for sc in sub_chunks:
                windows.append((sc, estimate_tokens(sc), list(event_ids)))
            continue

        # Would adding this exchange exceed target?
        if current_tokens + token_count > target_tokens and current_parts:
            window_text = "\n\n".join(current_parts)
            windows.append((window_text, estimate_tokens(window_text), current_ids))
            current_parts = []
            current_ids = []
            current_tokens = 0

        current_parts.append(text)
        current_ids.extend(event_ids)
        current_tokens += token_count

    # Flush remaining
    if current_parts:
        window_text = "\n\n".join(current_parts)
        windows.append((window_text, estimate_tokens(window_text), current_ids))

    return windows


# --- Tool category matching helpers ---

_FILE_NAMES = frozenset({"file.read", "file.edit", "file.write", "file.glob"})
_SHELL_NAMES = frozenset({"shell.execute"})
_SEARCH_NAMES = frozenset({"search.grep"})


def _is_file_tool(tool_name: str, category: str) -> bool:
    return tool_name in _FILE_NAMES or category == "file"


def _is_shell_tool(tool_name: str, category: str) -> bool:
    return tool_name in _SHELL_NAMES or category == "shell"


def _is_search_tool(tool_name: str, category: str) -> bool:
    return tool_name in _SEARCH_NAMES or category == "search"


def extract_tool_summary_chunks(
    main_conn: sqlite3.Connection,
    *,
    conversation_ids: set[str] | None = None,
) -> list[dict]:
    """Extract one tool-summary chunk per conversation.

    Each chunk summarizes the tools used, key file paths, and commands
    in plain text suitable for semantic embedding. This improves findability
    for tool-usage queries like "conversations where pyproject.toml was read".

    Returns list of dicts with keys: conversation_id, chunk_type, text,
    token_count (0), source_ids ([]).
    """
    import json as _json
    import os
    from collections import defaultdict

    from siftd.storage.tags import fetch_derivative_event_ids

    derivative_event_ids = fetch_derivative_event_ids(main_conn, conversation_ids=conversation_ids)

    params: tuple = ()
    conv_filter = ""
    if conversation_ids:
        ph = ",".join("?" * len(conversation_ids))
        conv_filter = f" AND e.conversation_id IN ({ph})"
        params = tuple(conversation_ids)

    rows = main_conn.execute(
        f"""SELECT e.conversation_id, e.id AS event_id, e.parent_id,
                   t.name AS tool_name, t.category,
                   etc.input, etc.status
            FROM events e
            JOIN event_tool_call etc ON etc.event_id = e.id
            LEFT JOIN tools t ON t.id = etc.tool_id
            WHERE e.kind = 'tool_call'{conv_filter}
            ORDER BY e.conversation_id, {event_order("e")}""",
        params,
    ).fetchall()

    # Each entry: (tool_name, category, raw_input, status)
    conv_tool_calls: dict[str, list[tuple[str, str, str, str]]] = defaultdict(list)
    for row in rows:
        if derivative_event_ids and (
            row[1] in derivative_event_ids or (row[2] and row[2] in derivative_event_ids)
        ):
            continue
        conv_tool_calls[row[0]].append(
            (row[3] or "unknown", row[4] or "", row[5] or "", row[6] or "")
        )

    chunks: list[dict] = []
    for conv_id, calls in conv_tool_calls.items():
        lines: list[str] = ["Tools used in this conversation:"]

        tool_counts: dict[str, int] = {}
        for tool_name, _, _, _ in calls:
            tool_counts[tool_name] = tool_counts.get(tool_name, 0) + 1
        for tool_name, count in sorted(tool_counts.items(), key=lambda x: -x[1]):
            lines.append(f"- {tool_name}: {count} calls")

        file_paths: list[str] = []
        seen_paths: set[str] = set()
        for tool_name, category, raw_input, _ in calls:
            if _is_file_tool(tool_name, category):
                try:
                    inp = _json.loads(raw_input)
                    path = inp.get("file_path") or inp.get("pattern") or ""
                    if path and path not in seen_paths:
                        seen_paths.add(path)
                        file_paths.append(os.path.basename(path))
                        if len(file_paths) >= 20:
                            break
                except (ValueError, TypeError):
                    pass
        if file_paths:
            lines.append(f"Files accessed: {', '.join(file_paths)}")

        commands: list[str] = []
        seen_cmds: set[str] = set()
        cmd_descriptions: list[str] = []
        seen_descs: set[str] = set()
        grep_patterns: list[str] = []
        seen_patterns: set[str] = set()
        for tool_name, category, raw_input, _ in calls:
            if _is_shell_tool(tool_name, category):
                try:
                    inp = _json.loads(raw_input)
                    cmd = inp.get("command", "").strip()
                    desc = inp.get("description", "").strip()
                    if cmd:
                        first = cmd.split()[0] if cmd.split() else cmd
                        if first not in seen_cmds:
                            seen_cmds.add(first)
                            commands.append(first)
                    if desc and desc not in seen_descs:
                        seen_descs.add(desc)
                        cmd_descriptions.append(desc)
                except (ValueError, TypeError):
                    pass
            elif _is_search_tool(tool_name, category):
                try:
                    inp = _json.loads(raw_input)
                    pat = inp.get("pattern", "") or inp.get("query", "")
                    if pat and pat not in seen_patterns:
                        seen_patterns.add(pat)
                        grep_patterns.append(pat)
                except (ValueError, TypeError):
                    pass

        if commands:
            lines.append(f"Shell commands: {', '.join(commands[:10])}")
        if cmd_descriptions:
            lines.append(f"Shell descriptions: {'; '.join(cmd_descriptions[:8])}")
        if grep_patterns:
            lines.append(f"Grep patterns: {', '.join(grep_patterns[:10])}")

        error_count = sum(1 for _, _, _, status in calls if status == "error")
        if error_count:
            lines.append(f"Tool errors: {error_count}")

        chunks.append({
            "conversation_id": conv_id,
            "chunk_type": "tool_summary",
            "text": "\n".join(lines),
            "token_count": 0,
            "source_ids": [],
        })

    return chunks
