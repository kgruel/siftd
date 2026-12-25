"""Read-only v16 ``siftd.db`` decoder -> ``harnesslog.tree.Conversation`` models.

Reproduces exact pre-v13 NULL-``sequence`` fallback order (``ORDER BY sequence, timestamp, id``),
preserves retired harnesses (``gemini_cli``), carries ``conversation_owners``, legacy ULIDs,
``conversation_links``, ``conversation_model_usage``, and user tags so the legacy DB is a read-only
input to the disposable index for as long as it has something that ``siftd db import`` has not taken in.

``open_legacy_vectors`` reads the ``embeddings.db`` that release kept its vectors in, so an upgrade need not embed
the archive again (``siftd.index.rebuild`` decides which of them to take).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
from collections.abc import Container, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path
from typing import Any, Literal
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
from siftd.ids import clean_remote

DERIVATIVE_TAG = "siftd:derivative"
_BATCH_SIZE = 200
_ATTR_ORDER = "ORDER BY a.target_id, a.key, (a.scope IS NULL) ASC, COALESCE(a.scope, ''), a.id"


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
class LegacyWatermark:
    """Watermark over hashed metadata tables and rowid spans of event tables consumed by :func:`read_legacy_db`."""

    status: Literal["ok", "non_legacy", "unreadable"]
    schema_version: int = 0
    user_version: int = 0
    has_sequence: bool = False
    tables: tuple[str, ...] = ()
    table_hashes: tuple[tuple[str, str], ...] = ()
    table_spans: tuple[tuple[str, int, int | None, int | None, float], ...] = ()


@dataclass(frozen=True)
class _Lookups:
    harnesses: dict[str, HarnessInfo]
    workspaces: dict[str, tuple[str, str | None]]
    models: dict[str, str]
    providers: dict[str, str]
    tools: dict[str, str]


class Connection(sqlite3.Connection):
    """One on which a damaged file is always a :class:`sqlite3.DatabaseError`. Where the damage is to the table that
    says which tables there are, SQLite quotes what it finds there; and when that is not UTF-8, Python cannot read the
    message, and raises a ``UnicodeDecodeError`` in place of the error."""

    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
        try:
            return super().execute(sql, parameters)
        except UnicodeDecodeError as exc:
            damaged = sqlite3.DatabaseError("malformed database schema")
            damaged.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
            raise damaged from exc


def open_legacy_ro(db_path: Path | None) -> sqlite3.Connection:
    """Single door for legacy v16 SQLite connections: strictly read-only over the file at ``db_path``, or without one
    to an empty database in memory, which is how :mod:`siftd.legacy.rows` reads rows that were taken out of one."""
    at = f"file:{quote(str(db_path.resolve()), safe='/')}?mode=ro" if db_path is not None else ":memory:"
    conn = sqlite3.connect(at, uri=True, check_same_thread=False, factory=Connection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


class LegacyVectorsError(Exception):
    """Why an old ``embeddings.db`` gives no (more) vectors, in words for the person upgrading."""


@contextlib.contextmanager
def _said_as_vectors_error() -> Iterator[None]:
    try:
        yield
    except (sqlite3.Error, OSError) as exc:
        raise LegacyVectorsError(f"it could not be read ({exc})") from exc


@dataclass(frozen=True)
class LegacyVectors:
    """An old ``embeddings.db`` open read-only: which model filled it, and its rows.

    Any failure to read it, at whatever row, is a :class:`LegacyVectorsError`.
    """

    conn: sqlite3.Connection
    identity: str  # "<backend>:<model>", as siftd's embedders spell their ftsvec identity
    dimension: int

    def rowids(self) -> range:
        """The rowids its chunks lie in."""
        with _said_as_vectors_error():
            first, last = self.conn.execute("SELECT MIN(rowid), MAX(rowid) FROM chunks").fetchone()
        return range(0) if first is None else range(first, last + 1)

    def rows(self, rowids: range) -> Iterator[tuple[str, Any]]:
        """``(text, stored vector)`` of the chunks in ``rowids``, in file order, one at a time.

        The vector is as stored: little-endian float32 bytes when whole, anything when not.
        """
        with _said_as_vectors_error():
            yield from self.conn.execute(
                "SELECT CAST(text AS TEXT), embedding FROM chunks "
                "WHERE rowid >= ? AND rowid < ? AND text IS NOT NULL ORDER BY rowid",
                (rowids.start, rowids.stop),
            )


@contextlib.contextmanager
def open_legacy_vectors(db_path: Path) -> Iterator[LegacyVectors]:
    """Open the old release's ``embeddings.db`` strictly read-only, in one snapshot, or raise LegacyVectorsError."""
    if not db_path.is_file():
        raise LegacyVectorsError("it is not there")
    with _said_as_vectors_error():
        conn = open_legacy_ro(db_path)
    try:
        # A text that is not UTF-8 then matches no text of the index, and costs that one row, not the whole file.
        conn.text_factory = lambda raw: raw.decode("utf-8", "replace")
        with _said_as_vectors_error():
            conn.execute("BEGIN")
            meta = {str(key): str(value) for key, value in conn.execute("SELECT key, value FROM index_meta")}
        backend, model, dimension = (meta.get(key, "") for key in ("backend", "model", "dimension"))
        if not (backend and model and dimension.isdecimal() and int(dimension)):
            raise LegacyVectorsError("it does not say which model made its vectors, or how long they are")
        yield LegacyVectors(conn, f"{backend}:{model}", int(dimension))
    finally:
        conn.close()


def _normalize_utc_z(value: str) -> str:
    candidate = f"{value[:-1]}Z" if value.endswith("z") else value
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError:
        return value
    return format_utc_instant(dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt)


def _parse_json_dict(raw: str | None, *, text_key: str | None = None) -> dict[str, Any]:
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


def _inspect_schema(conn: sqlite3.Connection) -> tuple[frozenset[str], bool] | None:
    tables = frozenset(r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'"))
    if not {"conversations", "harnesses", "events"}.issubset(tables):
        return None
    has_seq = "sequence" in {r["name"] for r in conn.execute("PRAGMA table_info(events)")}
    return tables, has_seq


def _load_lookups(conn: sqlite3.Connection, tables: frozenset[str]) -> _Lookups:
    return _Lookups(
        harnesses={
            r["id"]: HarnessInfo(r["name"], r["source"], r["log_format"], r["display_name"])
            for r in conn.execute("SELECT id, name, source, log_format, display_name FROM harnesses")
        },
        workspaces=(
            {
                r["id"]: (r["path"], clean_remote(r["git_remote"]) if isinstance(r["git_remote"], str) else None)
                for r in conn.execute("SELECT id, path, git_remote FROM workspaces")
            }
            if "workspaces" in tables
            else {}
        ),
        models=(
            {r["id"]: r["raw_name"] or r["name"] for r in conn.execute("SELECT id, raw_name, name FROM models")}
            if "models" in tables
            else {}
        ),
        providers={r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM providers")}
        if "providers" in tables
        else {},
        tools={r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM tools")} if "tools" in tables else {},
    )


def _fetch_events(
    conn: sqlite3.Connection, conv_ids: list[str], ph: str, tables: frozenset[str], has_seq: bool
) -> dict[str, list[sqlite3.Row]]:
    has_er, has_etc = "event_response" in tables, "event_tool_call" in tables
    has_blob = has_etc and "content_blobs" in tables
    cols = [
        (
            "e.id, e.kind, e.conversation_id, e.parent_id, e.external_id, e.timestamp, "
            f"{'e.sequence' if has_seq else 'NULL AS sequence'}"
        ),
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
    order = "e.conversation_id, e.sequence, e.timestamp, e.id" if has_seq else "e.conversation_id, e.timestamp, e.id"
    sql = f"SELECT {', '.join(cols)} FROM events e {' '.join(joins)} WHERE e.conversation_id IN ({ph}) ORDER BY {order}"
    by_conv: dict[str, list[sqlite3.Row]] = {}
    for row in conn.execute(sql, conv_ids):
        by_conv.setdefault(row["conversation_id"], []).append(row)
    return by_conv


def _fetch_content(
    conn: sqlite3.Connection, conv_ids: list[str], ph: str, tables: frozenset[str]
) -> dict[str, list[ContentBlock]]:
    if "event_content" not in tables:
        return {}
    by_event: dict[str, list[ContentBlock]] = {}
    for row in conn.execute(
        "SELECT ec.event_id, ec.block_type, ec.content FROM events e "
        "CROSS JOIN event_content ec ON ec.event_id = e.id "
        f"WHERE e.conversation_id IN ({ph}) ORDER BY ec.event_id, ec.block_index",
        conv_ids,
    ):
        btype = row["block_type"]
        tkey = btype if btype in ("text", "thinking") else None
        by_event.setdefault(row["event_id"], []).append(
            ContentBlock(btype, _parse_json_dict(row["content"], text_key=tkey))
        )
    return by_event


def _fetch_attributes(
    conn: sqlite3.Connection, conv_ids: list[str], ph: str, tables: frozenset[str]
) -> tuple[dict[str, dict[str, str]], dict[tuple[str, str], dict[str, str]]]:
    if "attributes" not in tables:
        return {}, {}
    conv_attrs: dict[str, dict[str, str]] = {}
    for row in conn.execute(
        f"SELECT a.target_id, a.key, a.value FROM attributes a "
        f"WHERE a.target_kind = 'conversation' AND a.target_id IN ({ph}) {_ATTR_ORDER}",
        conv_ids,
    ):
        conv_attrs.setdefault(row["target_id"], {})[row["key"]] = row["value"]
    event_attrs: dict[tuple[str, str], dict[str, str]] = {}
    for row in conn.execute(
        "SELECT a.target_kind, a.target_id, a.key, a.value FROM events e "
        "CROSS JOIN attributes a ON a.target_kind = e.kind AND a.target_id = e.id "
        f"WHERE e.conversation_id IN ({ph}) AND e.kind IN ('response', 'tool_call') {_ATTR_ORDER}",
        conv_ids,
    ):
        event_attrs.setdefault((row["target_kind"], row["target_id"]), {})[row["key"]] = row["value"]
    return conv_attrs, event_attrs


def _fetch_conv_metadata(
    conn: sqlite3.Connection, conv_ids: list[str], ph: str, tables: frozenset[str], lookups: _Lookups
) -> tuple[
    dict[str, tuple[str, ...]],
    dict[str, tuple[Lineage, ...]],
    dict[str, list[SessionModelUsage]],
    dict[str, tuple[LegacyTag, ...]],
    dict[str, tuple[str, ...]],
]:
    owners_raw: dict[str, list[str]] = {}
    if "conversation_owners" in tables:
        for r in conn.execute(
            f"SELECT conversation_id, user_id FROM conversation_owners WHERE conversation_id IN ({ph}) "
            "ORDER BY conversation_id, user_id",
            conv_ids,
        ):
            owners_raw.setdefault(r["conversation_id"], []).append(r["user_id"])

    links_raw: dict[str, list[Lineage]] = {}
    if "conversation_links" in tables:
        for r in conn.execute(
            f"SELECT conversation_id, kind, parent_external_id, anchor FROM conversation_links "
            f"WHERE conversation_id IN ({ph}) ORDER BY conversation_id, kind",
            conv_ids,
        ):
            links_raw.setdefault(r["conversation_id"], []).append(
                Lineage(r["kind"], r["parent_external_id"], r["anchor"])
            )

    usage_by_conv: dict[str, list[SessionModelUsage]] = {}
    if {"conversation_model_usage", "models"}.issubset(tables):
        for r in conn.execute(
            "SELECT conversation_id, model_id, input_tokens, output_tokens, cache_read_tokens, cache_creation_tokens "
            f"FROM conversation_model_usage WHERE conversation_id IN ({ph}) ORDER BY conversation_id, model_id",
            conv_ids,
        ):
            model = lookups.models.get(r["model_id"])
            if model and model.strip():
                usage_by_conv.setdefault(r["conversation_id"], []).append(
                    SessionModelUsage(
                        model, r["input_tokens"], r["output_tokens"], r["cache_read_tokens"], r["cache_creation_tokens"]
                    )
                )
        for usages in usage_by_conv.values():
            usages.sort(key=lambda u: u.model)

    user_raw: dict[str, list[LegacyTag]] = {}
    deriv_raw: dict[str, list[str]] = {}
    if {"tags", "tag_assignments"}.issubset(tables):
        for r in conn.execute(
            "SELECT ta.target_id, t.name, ta.applied_at FROM tag_assignments ta "
            "JOIN tags t ON t.id = ta.tag_id "
            f"WHERE ta.target_kind = 'conversation' AND ta.target_id IN ({ph}) "
            "ORDER BY ta.target_id, t.name, ta.applied_at",
            conv_ids,
        ):
            cid, name = r["target_id"], r["name"]
            if name == DERIVATIVE_TAG:
                deriv_raw.setdefault(cid, []).append(name)
            else:
                user_raw.setdefault(cid, []).append(LegacyTag(name, _normalize_utc_z(r["applied_at"])))

    return (
        {cid: tuple(dict.fromkeys(u)) for cid, u in owners_raw.items()},
        {
            cid: tuple(sorted(edges, key=lambda e: (e.kind not in CONTAINMENT_KINDS, e.kind)))
            for cid, edges in links_raw.items()
        },
        usage_by_conv,
        {cid: tuple(tags) for cid, tags in user_raw.items()},
        {cid: tuple(dict.fromkeys(tags)) for cid, tags in deriv_raw.items()},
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
    obj_ids: dict[int, str] = {}

    resp_id_set = {r["id"] for r in response_rows}
    tcs_by_resp: dict[str, list[ToolCall]] = {}
    orphan_tcs: list[ToolCall] = []
    for row in tool_call_rows:
        tid = row["tool_id"]
        raw_res = row["result"]
        tc = ToolCall(
            tool_name=lookups.tools.get(tid, "unknown") if tid is not None else "unknown",
            input=_parse_json_dict(row["input"]),
            result=_parse_json_dict(raw_res) if raw_res is not None else None,
            status=row["status"] or "pending",
            external_id=row["external_id"],
            timestamp=row["timestamp"] or None,
            attributes=event_attrs.get(("tool_call", row["id"]), {}),
            sequence=row["sequence"],
        )
        obj_ids[id(tc)] = row["id"]
        pid = row["parent_id"]
        (tcs_by_resp.setdefault(pid, []) if pid is not None and pid in resp_id_set else orphan_tcs).append(tc)

    prompt_id_set = {r["id"] for r in prompt_rows}
    preamble: list[Response] = []
    resps_by_prompt: dict[str, list[Response]] = {}
    for row in response_rows:
        in_tok, out_tok = row["input_tokens"], row["output_tokens"]
        usage = Usage(in_tok, out_tok) if (in_tok is not None or out_tok is not None) else None
        mid, prov_id = row["model_id"], row["provider_id"]
        resp = Response(
            timestamp=row["timestamp"],
            content=content_by_event.get(row["id"], []),
            tool_calls=tcs_by_resp.get(row["id"], []),
            usage=usage,
            model=lookups.models.get(mid) if mid is not None else None,
            provider=lookups.providers.get(prov_id) if prov_id is not None else None,
            external_id=row["external_id"],
            attributes=event_attrs.get(("response", row["id"]), {}),
            sequence=row["sequence"],
        )
        obj_ids[id(resp)] = row["id"]
        pid = row["parent_id"]
        (resps_by_prompt.setdefault(pid, []) if pid is not None and pid in prompt_id_set else preamble).append(resp)

    if orphan_tcs:
        synth_ts = next((tc.timestamp for tc in orphan_tcs if tc.timestamp), started_at)
        preamble.append(Response(timestamp=synth_ts, tool_calls=orphan_tcs))

    prompts: list[Prompt] = []
    for row in prompt_rows:
        prompt = Prompt(
            timestamp=row["timestamp"],
            content=content_by_event.get(row["id"], []),
            responses=resps_by_prompt.get(row["id"], []),
            external_id=row["external_id"],
            sequence=row["sequence"],
        )
        obj_ids[id(prompt)] = row["id"]
        prompts.append(prompt)

    event_legacy_ids: dict[tuple[str, int], str] = {}
    r_idx = t_idx = 0

    def _record_responses(resps: list[Response]) -> None:
        nonlocal r_idx, t_idx
        for resp in resps:
            if rid := obj_ids.get(id(resp)):
                event_legacy_ids[("response", r_idx)] = rid
            r_idx += 1
            for tc in resp.tool_calls:
                event_legacy_ids[("tool_call", t_idx)] = obj_ids[id(tc)]
                t_idx += 1

    _record_responses(preamble)
    for p_idx, prompt in enumerate(prompts):
        event_legacy_ids[("prompt", p_idx)] = obj_ids[id(prompt)]
        _record_responses(prompt.responses)
    return preamble, prompts, event_legacy_ids


def _resolve_lineage(external_id: str, stored_links: tuple[Lineage, ...]) -> tuple[Lineage, ...]:
    if stored_links:
        return stored_links
    if "::agent::" in external_id:
        parent = external_id.split("::agent::", 1)[0]
        if parent:
            return (Lineage("subagent", parent, None),)
    return ()


_HASHED_TABLE_SPECS: tuple[tuple[str, str, tuple[str, ...], str | None, tuple[str, ...]], ...] = (
    ("harnesses", "harnesses", ("id", "name", "source", "log_format", "display_name"), None, ("id",)),
    (
        "conversations",
        "conversations",
        ("id", "external_id", "harness_id", "workspace_id", "branch", "started_at", "ended_at"),
        None,
        ("id",),
    ),
    ("workspaces", "workspaces", ("id", "path", "git_remote"), None, ("id",)),
    ("models", "models", ("id", "raw_name", "name"), None, ("id",)),
    ("providers", "providers", ("id", "name"), None, ("id",)),
    ("tools", "tools", ("id", "name"), None, ("id",)),
    ("tags", "tags", ("id", "name"), None, ("id",)),
    (
        "tag_assignments",
        "tag_assignments",
        ("target_id", "tag_id", "applied_at"),
        "target_kind = 'conversation'",
        ("target_id", "tag_id", "applied_at"),
    ),
    (
        "conversation_owners",
        "conversation_owners",
        ("conversation_id", "user_id"),
        None,
        ("conversation_id", "user_id"),
    ),
    (
        "conversation_links",
        "conversation_links",
        ("conversation_id", "kind", "parent_external_id", "anchor"),
        None,
        ("conversation_id", "kind", "parent_external_id", "anchor"),
    ),
    (
        "conversation_model_usage",
        "conversation_model_usage",
        ("conversation_id", "model_id", "input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens"),
        None,
        ("conversation_id", "model_id"),
    ),
    (
        "attributes_conv",
        "attributes",
        ("target_id", "key", "value", "scope", "id"),
        "target_kind = 'conversation'",
        ("target_id", "key", "scope", "id"),
    ),
    ("ingested_files", "ingested_files", ("path", "file_hash", "ingested_at"), None, ("path",)),
)

_SPAN_TABLE_SPECS: tuple[tuple[str, str | None], ...] = (
    ("events", None),
    ("event_response", None),
    ("event_tool_call", None),
    ("event_content", None),
    ("content_blobs", None),
    ("attributes", "target_kind IN ('conversation', 'response', 'tool_call')"),
)

_CONSUMED_TABLES: frozenset[str] = frozenset(
    {table for _, table, _, _, _ in _HASHED_TABLE_SPECS} | {table for table, _ in _SPAN_TABLE_SPECS}
)


def _table_columns(conn: sqlite3.Connection, table: str) -> frozenset[str]:
    return frozenset(str(r["name"]) for r in conn.execute(f"PRAGMA table_info({table})"))


def _hash_query_rows(
    conn: sqlite3.Connection,
    table: str,
    cols: tuple[str, ...],
    where_sql: str | None,
    order_cols: tuple[str, ...],
) -> str:
    h = hashlib.sha256()
    h.update(json.dumps(list(cols), separators=(",", ":")).encode("utf-8"))
    h.update(b"\n")
    sql = f"SELECT {', '.join(cols)} FROM {table}"
    if where_sql:
        sql += f" WHERE {where_sql}"
    if order_cols:
        sql += f" ORDER BY {', '.join(order_cols)}"
    cur = conn.execute(sql)
    try:
        for row in cur:
            h.update(json.dumps(list(row), separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
            h.update(b"\n")
    finally:
        cur.close()
    return h.hexdigest()


def read_legacy_watermark(db_path: Path | None) -> LegacyWatermark | None:
    """Read a legacy v16 watermark detecting hashed-table edits and event-table appends/deletes.

    Opens ``db_path`` strictly read-only via :func:`open_legacy_ro` and reads all
    tracked tables inside one ``BEGIN`` ... ``ROLLBACK`` snapshot — never reading
    ``-wal``/``-shm`` sidecars, mtime, or inode, and never touching unread tables
    (``search_events``, ``search_opens``, ``active_sessions``, ``pending_tags``,
    ``content_fts``, ``sync_inbox``, ``pricing``, ``tool_aliases``, ``tag_pins``,
    ``workspace_pins``, ``usage_by_conv_model``, ``conversation_stats``).

    What this watermark detects:
    - **Any change** in the 13 hashed metadata/catalog table specs (SHA-256 over
      exact consumed columns in deterministic order, JSON-encoded per row so
      ``None`` and ``""`` never collide) plus ``PRAGMA schema_version`` and
      ``PRAGMA user_version``.
    - **Appends and deletes** via covering-index ``(COUNT(*), MIN(rowid),
      MAX(rowid), TOTAL(rowid))`` spans in the 6 large event/content tables
      (``events``, ``event_response``, ``event_tool_call``, ``event_content``,
      ``content_blobs``, and non-conversation ``attributes``).

    What this watermark does **not** detect:
    - In-place ``UPDATE``s of existing rows in those 6 event/content span tables
      (or same-rowid delete+insert replacements) when no hashed table changes.
      Full content hashing of multi-million-row event tables is intentionally
      avoided to keep incremental ingest watermark checks fast.
    """
    if db_path is None or not db_path.is_file():
        return None
    conn: sqlite3.Connection | None = None
    try:
        conn = open_legacy_ro(db_path)
        conn.execute("BEGIN")
        schema_version = int(conn.execute("PRAGMA schema_version").fetchone()[0])
        user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        inspected = _inspect_schema(conn)
        if inspected is None:
            return LegacyWatermark(
                status="non_legacy",
                schema_version=schema_version,
                user_version=user_version,
            )
        all_tables, has_seq = inspected
        present_consumed = tuple(sorted(all_tables & _CONSUMED_TABLES))
        cols_cache: dict[str, frozenset[str]] = {}

        def _cols(tbl: str) -> frozenset[str]:
            if tbl not in cols_cache:
                cols_cache[tbl] = _table_columns(conn, tbl)
            return cols_cache[tbl]

        table_hashes: list[tuple[str, str]] = []
        for label, table, wanted_cols, where_sql, order_cols in _HASHED_TABLE_SPECS:
            if table not in all_tables:
                continue
            present_cols = _cols(table)
            if label == "ingested_files" and not {"path", "file_hash", "ingested_at"}.issubset(present_cols):
                continue
            cols = tuple(c for c in wanted_cols if c in present_cols)
            if not cols:
                continue
            eff_where = where_sql if (where_sql and "target_kind" in present_cols) else None
            eff_order = tuple(c for c in order_cols if c in cols) or cols
            table_hashes.append((label, _hash_query_rows(conn, table, cols, eff_where, eff_order)))

        table_spans: list[tuple[str, int, int | None, int | None, float]] = []
        for table, where_sql in _SPAN_TABLE_SPECS:
            if table not in all_tables:
                continue
            eff_where = where_sql if (where_sql and "target_kind" in _cols(table)) else None
            sql = f"SELECT COUNT(*), MIN(rowid), MAX(rowid), TOTAL(rowid) FROM {table}"
            if eff_where:
                sql += f" WHERE {eff_where}"
            row = conn.execute(sql).fetchone()
            table_spans.append(
                (
                    table,
                    int(row[0]),
                    int(row[1]) if row[1] is not None else None,
                    int(row[2]) if row[2] is not None else None,
                    float(row[3]),
                )
            )

        return LegacyWatermark(
            status="ok",
            schema_version=schema_version,
            user_version=user_version,
            has_sequence=has_seq,
            tables=present_consumed,
            table_hashes=tuple(table_hashes),
            table_spans=tuple(table_spans),
        )
    except (sqlite3.DatabaseError, OSError):
        return LegacyWatermark(status="unreadable")
    finally:
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            conn.close()


def read_legacy_accounts(db_path: Path) -> frozenset[str | None]:
    """The accounts a server's old database says its conversations are of, and None when one names nobody."""
    if not db_path.is_file():
        return frozenset()
    with contextlib.closing(open_legacy_ro(db_path)) as conn:
        inspected = _inspect_schema(conn)
        if inspected is None:
            return frozenset()
        if "conversation_owners" not in inspected[0]:
            return frozenset({None})
        named = conn.execute(
            "SELECT DISTINCT o.user_id FROM conversation_owners o JOIN conversations c ON c.id = o.conversation_id "
            "JOIN harnesses h ON h.id = c.harness_id"  # read_legacy_db passes over those of no harness
        ).fetchall()
        unnamed = conn.execute(
            "SELECT 1 FROM conversations c WHERE NOT EXISTS "
            "(SELECT 1 FROM conversation_owners o WHERE o.conversation_id = c.id AND o.user_id != '') LIMIT 1"
        ).fetchone()
        return frozenset({str(r[0]) for r in named if r[0]} | ({None} if unnamed else set()))


def read_legacy_db(db_path: Path, *, only: Container[str] | None = None) -> Iterator[LegacySession]:
    """Stream all conversations from a v16 ``siftd.db`` opened strictly read-only (``mode=ro``), or those that ``only``
    has the id of."""
    if not db_path.is_file():
        return
    conn = open_legacy_ro(db_path)
    try:
        conn.execute("BEGIN")
        yield from read_legacy_conversations(conn, only=only)
    finally:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        conn.close()


def read_legacy_conversations(
    conn: sqlite3.Connection, *, only: Container[str] | None = None
) -> Iterator[LegacySession]:
    """Stream the conversations of an open v16 database, whether it is the file or rows of it in memory: all, or those
    that ``only`` has the id of."""
    inspected = _inspect_schema(conn)
    if inspected is None:
        return
    tables, has_seq = inspected
    lookups = _load_lookups(conn, tables)
    conv_cur = conn.execute(
        "SELECT id, external_id, harness_id, workspace_id, branch, started_at, ended_at "
        "FROM conversations ORDER BY started_at, id"
    )
    wanted = (row for row in conv_cur if only is None or row["id"] in only)
    while conv_rows := [*islice(wanted, _BATCH_SIZE)]:
        conv_ids = [r["id"] for r in conv_rows]
        ph = ",".join("?" * len(conv_ids))
        events_by_conv = _fetch_events(conn, conv_ids, ph, tables, has_seq)
        content_by_event = _fetch_content(conn, conv_ids, ph, tables)
        conv_attrs, event_attrs = _fetch_attributes(conn, conv_ids, ph, tables)
        owners, links, model_usage, user_tags, derived_tags = _fetch_conv_metadata(conn, conv_ids, ph, tables, lookups)
        for row in conv_rows:
            harness_info = lookups.harnesses.get(row["harness_id"])
            if harness_info is None:
                continue
            cid, ws_id = row["id"], row["workspace_id"]
            ws = lookups.workspaces.get(ws_id) if ws_id is not None else None
            preamble, prompts, event_legacy_ids = _assemble_events(
                events_by_conv.get(cid, []),
                started_at=row["started_at"],
                lookups=lookups,
                content_by_event=content_by_event,
                event_attrs=event_attrs,
            )
            conv = Conversation(
                external_id=row["external_id"],
                harness=harness_info,
                started_at=row["started_at"],
                prompts=prompts,
                preamble=preamble,
                session_usage=model_usage.get(cid, []),
                workspace_path=ws[0] if ws else None,
                branch=row["branch"] or None,
                ended_at=row["ended_at"] or None,
                attributes=conv_attrs.get(cid, {}),
                lineage=_resolve_lineage(row["external_id"], links.get(cid, ())),
            )
            yield LegacySession(
                legacy_id=cid,
                harness=harness_info.name,
                harness_source=harness_info.source,
                conversation=conv,
                git_remote=ws[1] if ws else None,
                owners=owners.get(cid, ()),
                user_tags=user_tags.get(cid, ()),
                derived_tags=derived_tags.get(cid, ()),
                event_legacy_ids=event_legacy_ids,
            )
