"""Read-only v16 ``siftd.db`` decoder -> ``harnesslog.tree.Conversation`` models.

Reproduces exact pre-v13 NULL-``sequence`` fallback order (``ORDER BY sequence, timestamp, id``),
preserves retired harnesses (``gemini_cli``), carries ``conversation_owners``, legacy ULIDs,
``conversation_links``, ``conversation_model_usage``, and user tags so the legacy DB remains
a permanent read-only input to the disposable index.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from harnesslog.tree import (
    CONTAINMENT_KINDS,
    ContentBlock,
    Conversation,
    HarnessInfo,
    Lineage,
    Prompt,
    Response,
    SessionModelUsage,
    ToolCall,
    Usage,
)

from siftd.annotations import format_utc_instant

DERIVATIVE_TAG = "siftd:derivative"
_BATCH_SIZE = 200


@dataclass(frozen=True)
class LegacyTag:
    """A user-applied tag imported from a legacy v16 database."""

    name: str
    applied_at: str


@dataclass(frozen=True)
class LegacySession:
    """One conversation decoded read-only from a legacy v16 ``siftd.db``."""

    legacy_id: str  # original 26-char ULID (kept in session_aliases)
    harness: str
    harness_source: str | None
    conversation: Conversation
    git_remote: str | None = None
    owners: tuple[str, ...] = ()
    user_tags: tuple[LegacyTag, ...] = ()
    derived_tags: tuple[str, ...] = ()
    event_legacy_ids: dict[tuple[str, int], str] = field(default_factory=dict)


@dataclass(frozen=True)
class _Schema:
    tables: frozenset[str]
    has_sequence: bool

    def has(self, *names: str) -> bool:
        return all(name in self.tables for name in names)


@dataclass(frozen=True)
class _Lookups:
    harnesses: dict[str, HarnessInfo]
    workspaces: dict[str, tuple[str, str | None]]
    models: dict[str, str]
    providers: dict[str, str]
    tools: dict[str, str]


@dataclass(frozen=True)
class _BatchData:
    events: dict[str, list[sqlite3.Row]]
    content: dict[str, list[ContentBlock]]
    conv_attrs: dict[str, dict[str, str]]
    event_attrs: dict[tuple[str, str], dict[str, str]]
    owners: dict[str, tuple[str, ...]]
    links: dict[str, tuple[Lineage, ...]]
    model_usage: dict[str, list[SessionModelUsage]]
    user_tags: dict[str, tuple[LegacyTag, ...]]
    derived_tags: dict[str, tuple[str, ...]]


def _sqlite_ro_uri(path: Path) -> str:
    return f"file:{quote(str(path.resolve()), safe='/')}?mode=ro"


def open_legacy_ro(db_path: Path) -> sqlite3.Connection:
    """Single door for strictly read-only legacy v16 SQLite connections."""
    conn = sqlite3.connect(_sqlite_ro_uri(db_path), uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _normalize_utc_z(value: str) -> str:
    """Normalize an ISO-8601 timestamp to canonical UTC ``Z`` when parseable."""
    candidate = f"{value[:-1]}Z" if value.endswith("z") else value
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError:
        return value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return format_utc_instant(dt)


def _parse_json_dict(raw: str | None, *, text_key: str | None = None) -> dict[str, Any]:
    """Decode a stored JSON object into a dict without failing on malformed legacy payloads."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {text_key or "raw": raw}
    if isinstance(parsed, dict):
        return parsed
    if isinstance(parsed, str) and text_key:
        return {text_key: parsed}
    return {"value": parsed}


def _inspect_schema(conn: sqlite3.Connection) -> _Schema | None:
    tables = frozenset(
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    )
    if not {"conversations", "harnesses", "events"}.issubset(tables):
        return None
    event_cols = {row["name"] for row in conn.execute("PRAGMA table_info(events)").fetchall()}
    return _Schema(tables=tables, has_sequence="sequence" in event_cols)


def _load_lookups(conn: sqlite3.Connection, schema: _Schema) -> _Lookups:
    harnesses = {
        r["id"]: HarnessInfo(r["name"], r["source"], r["log_format"], r["display_name"])
        for r in conn.execute("SELECT id, name, source, log_format, display_name FROM harnesses")
    }
    workspaces = (
        {r["id"]: (r["path"], r["git_remote"] or None) for r in conn.execute("SELECT id, path, git_remote FROM workspaces")}
        if schema.has("workspaces")
        else {}
    )
    models = (
        {r["id"]: r["raw_name"] or r["name"] for r in conn.execute("SELECT id, raw_name, name FROM models")}
        if schema.has("models")
        else {}
    )
    providers = (
        {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM providers")}
        if schema.has("providers")
        else {}
    )
    tools = (
        {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM tools")}
        if schema.has("tools")
        else {}
    )
    return _Lookups(harnesses=harnesses, workspaces=workspaces, models=models, providers=providers, tools=tools)


def _fetch_events(conn: sqlite3.Connection, conv_ids: list[str], schema: _Schema) -> dict[str, list[sqlite3.Row]]:
    ph = ",".join("?" * len(conv_ids))
    has_er = schema.has("event_response")
    has_etc = schema.has("event_tool_call")
    has_blob = has_etc and schema.has("content_blobs")

    seq_col = "e.sequence" if schema.has_sequence else "NULL AS sequence"
    order = (
        "e.conversation_id, e.sequence, e.timestamp, e.id"
        if schema.has_sequence
        else "e.conversation_id, e.timestamp, e.id"
    )
    cols = [
        f"e.id, e.kind, e.conversation_id, e.parent_id, e.external_id, e.timestamp, {seq_col}",
        "er.model_id, er.provider_id, er.input_tokens, er.output_tokens"
        if has_er
        else "NULL AS model_id, NULL AS provider_id, NULL AS input_tokens, NULL AS output_tokens",
        "etc.tool_id, etc.input, etc.status" if has_etc else "NULL AS tool_id, NULL AS input, NULL AS status",
        "cb.content AS result" if has_blob else "NULL AS result",
    ]
    joins = [
        *(["LEFT JOIN event_response er ON er.event_id = e.id"] if has_er else []),
        *(["LEFT JOIN event_tool_call etc ON etc.event_id = e.id"] if has_etc else []),
        *(["LEFT JOIN content_blobs cb ON cb.hash = etc.result_hash"] if has_blob else []),
    ]
    sql = (
        f"SELECT {', '.join(cols)} FROM events e {' '.join(joins)} "
        f"WHERE e.conversation_id IN ({ph}) ORDER BY {order}"
    )
    by_conv: dict[str, list[sqlite3.Row]] = {}
    for row in conn.execute(sql, conv_ids):
        by_conv.setdefault(row["conversation_id"], []).append(row)
    return by_conv


def _fetch_content(conn: sqlite3.Connection, conv_ids: list[str], schema: _Schema) -> dict[str, list[ContentBlock]]:
    if not schema.has("event_content"):
        return {}
    ph = ",".join("?" * len(conv_ids))
    rows = conn.execute(
        "SELECT ec.event_id, ec.block_type, ec.content "
        "FROM events e CROSS JOIN event_content ec ON ec.event_id = e.id "
        f"WHERE e.conversation_id IN ({ph}) ORDER BY ec.event_id, ec.block_index",
        conv_ids,
    )
    by_event: dict[str, list[ContentBlock]] = {}
    for row in rows:
        btype = row["block_type"]
        tkey = btype if btype in ("text", "thinking") else None
        by_event.setdefault(row["event_id"], []).append(
            ContentBlock(block_type=btype, content=_parse_json_dict(row["content"], text_key=tkey))
        )
    return by_event


def _fetch_attributes(
    conn: sqlite3.Connection,
    conv_ids: list[str],
    schema: _Schema,
) -> tuple[dict[str, dict[str, str]], dict[tuple[str, str], dict[str, str]]]:
    if not schema.has("attributes"):
        return {}, {}
    ph = ",".join("?" * len(conv_ids))
    attr_order = "ORDER BY a.target_id, a.key, (a.scope IS NULL) ASC, COALESCE(a.scope, ''), a.id"
    conv_attrs: dict[str, dict[str, str]] = {}
    for row in conn.execute(
        f"SELECT a.target_id, a.key, a.value FROM attributes a "
        f"WHERE a.target_kind = 'conversation' AND a.target_id IN ({ph}) {attr_order}",
        conv_ids,
    ):
        conv_attrs.setdefault(row["target_id"], {})[row["key"]] = row["value"]

    event_attrs: dict[tuple[str, str], dict[str, str]] = {}
    for row in conn.execute(
        "SELECT a.target_kind, a.target_id, a.key, a.value "
        "FROM events e CROSS JOIN attributes a ON a.target_kind = e.kind AND a.target_id = e.id "
        f"WHERE e.conversation_id IN ({ph}) AND e.kind IN ('response', 'tool_call') {attr_order}",
        conv_ids,
    ):
        event_attrs.setdefault((row["target_kind"], row["target_id"]), {})[row["key"]] = row["value"]
    return conv_attrs, event_attrs


def _fetch_owners(conn: sqlite3.Connection, conv_ids: list[str], schema: _Schema) -> dict[str, tuple[str, ...]]:
    if not schema.has("conversation_owners"):
        return {}
    ph = ",".join("?" * len(conv_ids))
    grouped: dict[str, list[str]] = {}
    for row in conn.execute(
        f"SELECT conversation_id, user_id FROM conversation_owners "
        f"WHERE conversation_id IN ({ph}) ORDER BY conversation_id, user_id",
        conv_ids,
    ):
        grouped.setdefault(row["conversation_id"], []).append(row["user_id"])
    return {cid: tuple(dict.fromkeys(users)) for cid, users in grouped.items()}


def _fetch_links(conn: sqlite3.Connection, conv_ids: list[str], schema: _Schema) -> dict[str, tuple[Lineage, ...]]:
    if not schema.has("conversation_links"):
        return {}
    ph = ",".join("?" * len(conv_ids))
    grouped: dict[str, list[Lineage]] = {}
    for row in conn.execute(
        f"SELECT conversation_id, kind, parent_external_id, anchor FROM conversation_links "
        f"WHERE conversation_id IN ({ph}) ORDER BY conversation_id, kind",
        conv_ids,
    ):
        grouped.setdefault(row["conversation_id"], []).append(
            Lineage(kind=row["kind"], parent=row["parent_external_id"], anchor=row["anchor"])
        )
    return {
        cid: tuple(sorted(edges, key=lambda edge: (edge.kind not in CONTAINMENT_KINDS, edge.kind)))
        for cid, edges in grouped.items()
    }


def _fetch_model_usage(
    conn: sqlite3.Connection,
    conv_ids: list[str],
    schema: _Schema,
    lookups: _Lookups,
) -> dict[str, list[SessionModelUsage]]:
    if not schema.has("conversation_model_usage", "models"):
        return {}
    ph = ",".join("?" * len(conv_ids))
    grouped: dict[str, list[SessionModelUsage]] = {}
    for row in conn.execute(
        "SELECT conversation_id, model_id, input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens "
        f"FROM conversation_model_usage WHERE conversation_id IN ({ph})",
        conv_ids,
    ):
        model_name = lookups.models.get(row["model_id"])
        if not model_name or not model_name.strip():
            continue
        grouped.setdefault(row["conversation_id"], []).append(
            SessionModelUsage(
                model=model_name,
                input_tokens=row["input_tokens"],
                output_tokens=row["output_tokens"],
                cache_read_tokens=row["cache_read_tokens"],
                cache_creation_tokens=row["cache_creation_tokens"],
            )
        )
    for usages in grouped.values():
        usages.sort(key=lambda u: u.model)
    return grouped


def _fetch_tags(
    conn: sqlite3.Connection,
    conv_ids: list[str],
    schema: _Schema,
) -> tuple[dict[str, tuple[LegacyTag, ...]], dict[str, tuple[str, ...]]]:
    if not schema.has("tags", "tag_assignments"):
        return {}, {}
    ph = ",".join("?" * len(conv_ids))
    user_grouped: dict[str, list[LegacyTag]] = {}
    derived_grouped: dict[str, list[str]] = {}
    for row in conn.execute(
        "SELECT ta.target_id, t.name, ta.applied_at FROM tag_assignments ta "
        "JOIN tags t ON t.id = ta.tag_id "
        f"WHERE ta.target_kind = 'conversation' AND ta.target_id IN ({ph}) "
        "ORDER BY ta.target_id, t.name, ta.applied_at",
        conv_ids,
    ):
        cid, name = row["target_id"], row["name"]
        if name == DERIVATIVE_TAG:
            derived_grouped.setdefault(cid, []).append(name)
        else:
            user_grouped.setdefault(cid, []).append(
                LegacyTag(name=name, applied_at=_normalize_utc_z(row["applied_at"]))
            )
    return (
        {cid: tuple(tags) for cid, tags in user_grouped.items()},
        {cid: tuple(dict.fromkeys(tags)) for cid, tags in derived_grouped.items()},
    )


def _load_batch(conn: sqlite3.Connection, conv_ids: list[str], schema: _Schema, lookups: _Lookups) -> _BatchData:
    conv_attrs, event_attrs = _fetch_attributes(conn, conv_ids, schema)
    user_tags, derived_tags = _fetch_tags(conn, conv_ids, schema)
    return _BatchData(
        events=_fetch_events(conn, conv_ids, schema),
        content=_fetch_content(conn, conv_ids, schema),
        conv_attrs=conv_attrs,
        event_attrs=event_attrs,
        owners=_fetch_owners(conn, conv_ids, schema),
        links=_fetch_links(conn, conv_ids, schema),
        model_usage=_fetch_model_usage(conn, conv_ids, schema, lookups),
        user_tags=user_tags,
        derived_tags=derived_tags,
    )


def _row_to_tool_call(
    row: sqlite3.Row,
    lookups: _Lookups,
    event_attrs: dict[tuple[str, str], dict[str, str]],
) -> ToolCall:
    tool_id = row["tool_id"]
    tool_name = lookups.tools.get(tool_id, "unknown") if tool_id is not None else "unknown"
    raw_result = row["result"]
    return ToolCall(
        tool_name=tool_name,
        input=_parse_json_dict(row["input"]),
        result=_parse_json_dict(raw_result) if raw_result is not None else None,
        status=row["status"] or "pending",
        external_id=row["external_id"],
        timestamp=row["timestamp"] or None,
        attributes=event_attrs.get(("tool_call", row["id"]), {}),
        sequence=row["sequence"],
    )


def _row_to_response(
    row: sqlite3.Row,
    lookups: _Lookups,
    content_by_event: dict[str, list[ContentBlock]],
    event_attrs: dict[tuple[str, str], dict[str, str]],
    tool_calls: list[ToolCall],
) -> Response:
    in_tok, out_tok = row["input_tokens"], row["output_tokens"]
    has_usage = in_tok is not None or out_tok is not None
    usage = Usage(input_tokens=in_tok, output_tokens=out_tok) if has_usage else None
    model_id, provider_id = row["model_id"], row["provider_id"]
    return Response(
        timestamp=row["timestamp"],
        content=content_by_event.get(row["id"], []),
        tool_calls=tool_calls,
        usage=usage,
        model=lookups.models.get(model_id) if model_id is not None else None,
        provider=lookups.providers.get(provider_id) if provider_id is not None else None,
        external_id=row["external_id"],
        attributes=event_attrs.get(("response", row["id"]), {}),
        sequence=row["sequence"],
    )


def _assemble_events(
    rows: list[sqlite3.Row],
    *,
    started_at: str,
    lookups: _Lookups,
    content_by_event: dict[str, list[ContentBlock]],
    event_attrs: dict[tuple[str, str], dict[str, str]],
) -> tuple[list[Response], list[Prompt], dict[tuple[str, int], str]]:
    prompt_rows = [r for r in rows if r["kind"] == "prompt"]
    response_rows = [r for r in rows if r["kind"] == "response"]
    tool_call_rows = [r for r in rows if r["kind"] == "tool_call"]

    response_id_set = {r["id"] for r in response_rows}
    tcs_by_resp: dict[str, list[tuple[str, ToolCall]]] = {}
    orphan_tcs: list[tuple[str, ToolCall]] = []
    for row in tool_call_rows:
        tc = _row_to_tool_call(row, lookups, event_attrs)
        pid = row["parent_id"]
        if pid is not None and pid in response_id_set:
            tcs_by_resp.setdefault(pid, []).append((row["id"], tc))
        else:
            orphan_tcs.append((row["id"], tc))

    prompt_id_set = {r["id"] for r in prompt_rows}
    preamble_entries: list[tuple[str | None, Response, list[str]]] = []
    resps_by_prompt: dict[str, list[tuple[str, Response, list[str]]]] = {}
    for row in response_rows:
        tc_pairs = tcs_by_resp.get(row["id"], [])
        resp = _row_to_response(row, lookups, content_by_event, event_attrs, [tc for _, tc in tc_pairs])
        tc_ids = [tc_id for tc_id, _ in tc_pairs]
        pid = row["parent_id"]
        if pid is not None and pid in prompt_id_set:
            resps_by_prompt.setdefault(pid, []).append((row["id"], resp, tc_ids))
        else:
            preamble_entries.append((row["id"], resp, tc_ids))

    if orphan_tcs:
        synth_ts = next((tc.timestamp for _, tc in orphan_tcs if tc.timestamp), started_at)
        synth_resp = Response(timestamp=synth_ts, tool_calls=[tc for _, tc in orphan_tcs])
        preamble_entries.append((None, synth_resp, [tc_id for tc_id, _ in orphan_tcs]))

    event_legacy_ids: dict[tuple[str, int], str] = {}
    p_idx = r_idx = t_idx = 0

    def _collect_responses(entries: Sequence[tuple[str | None, Response, list[str]]]) -> list[Response]:
        nonlocal r_idx, t_idx
        out: list[Response] = []
        for resp_id, resp, tc_ids in entries:
            if resp_id is not None:
                event_legacy_ids[("response", r_idx)] = resp_id
            r_idx += 1
            for tc_id in tc_ids:
                event_legacy_ids[("tool_call", t_idx)] = tc_id
                t_idx += 1
            out.append(resp)
        return out

    preamble = _collect_responses(preamble_entries)
    prompts: list[Prompt] = []
    for row in prompt_rows:
        pid = row["id"]
        event_legacy_ids[("prompt", p_idx)] = pid
        p_idx += 1
        prompts.append(
            Prompt(
                timestamp=row["timestamp"],
                content=content_by_event.get(pid, []),
                responses=_collect_responses(resps_by_prompt.get(pid, [])),
                external_id=row["external_id"],
                sequence=row["sequence"],
            )
        )
    return preamble, prompts, event_legacy_ids


def _resolve_lineage(external_id: str, stored_links: tuple[Lineage, ...]) -> tuple[Lineage, ...]:
    """Return stored lineage edges, or fall back to legacy ``<parent>::agent::<id>`` when none exist."""
    if stored_links:
        return stored_links
    if "::agent::" in external_id:
        parent = external_id.split("::agent::", 1)[0]
        if parent:
            return (Lineage(kind="subagent", parent=parent, anchor=None),)
    return ()


def _build_session(conv_row: sqlite3.Row, lookups: _Lookups, batch: _BatchData) -> LegacySession | None:
    harness_info = lookups.harnesses.get(conv_row["harness_id"])
    if harness_info is None:
        return None
    cid = conv_row["id"]
    ws_id = conv_row["workspace_id"]
    ws = lookups.workspaces.get(ws_id) if ws_id is not None else None
    preamble, prompts, event_legacy_ids = _assemble_events(
        batch.events.get(cid, []),
        started_at=conv_row["started_at"],
        lookups=lookups,
        content_by_event=batch.content,
        event_attrs=batch.event_attrs,
    )
    conversation = Conversation(
        external_id=conv_row["external_id"],
        harness=harness_info,
        started_at=conv_row["started_at"],
        prompts=prompts,
        preamble=preamble,
        session_usage=batch.model_usage.get(cid, []),
        workspace_path=ws[0] if ws else None,
        branch=conv_row["branch"] or None,
        ended_at=conv_row["ended_at"] or None,
        attributes=batch.conv_attrs.get(cid, {}),
        lineage=_resolve_lineage(conv_row["external_id"], batch.links.get(cid, ())),
    )
    return LegacySession(
        legacy_id=cid,
        harness=harness_info.name,
        harness_source=harness_info.source,
        conversation=conversation,
        git_remote=ws[1] if ws else None,
        owners=batch.owners.get(cid, ()),
        user_tags=batch.user_tags.get(cid, ()),
        derived_tags=batch.derived_tags.get(cid, ()),
        event_legacy_ids=event_legacy_ids,
    )


def read_legacy_db(db_path: Path) -> Iterator[LegacySession]:
    """Stream all conversations from a v16 ``siftd.db`` opened strictly read-only (``mode=ro``)."""
    if not db_path.is_file():
        return
    conn = open_legacy_ro(db_path)
    try:
        schema = _inspect_schema(conn)
        if schema is None:
            return
        lookups = _load_lookups(conn, schema)
        conv_cur = conn.execute(
            "SELECT id, external_id, harness_id, workspace_id, branch, started_at, ended_at "
            "FROM conversations ORDER BY started_at, id"
        )
        while conv_rows := conv_cur.fetchmany(_BATCH_SIZE):
            conv_ids = [row["id"] for row in conv_rows]
            batch = _load_batch(conn, conv_ids, schema, lookups)
            for conv_row in conv_rows:
                session = _build_session(conv_row, lookups, batch)
                if session is not None:
                    yield session
    finally:
        conn.close()
