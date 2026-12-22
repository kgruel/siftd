"""Read-only query boundary over the disposable SQLite index."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any, Literal

from ftsvec import Embedder, VectorStore, matches, parse_query, search
from ftsvec import Index as SearchIndex
from harnesslog.tree import CONTAINMENT_KINDS

from siftd.index._atlas import read_atlas, read_related
from siftd.index._db import (
    AmbiguousPrefixError,
    IndexBusyError,
    IndexUnavailableError,
    Kept,
    file_identity,
    owner_sql,
    resolve_event_row,
    resolve_session_row,
    ro_connection,
)
from siftd.index._files import files_sql, names_like, touched_by
from siftd.index._query_detail import (
    best_passages,
    build_conversation_detail,
    build_conversation_files,
    build_event_detail,
    event_turns,
    find_moments,
)
from siftd.index._query_stats import (
    build_stats,
    build_stats_economy,
    build_tags_list,
    build_workspace_detail,
    build_workspaces_list,
)
from siftd.index._rules import parse_date_bound
from siftd.index.schema import INDEX_SCHEMA_VERSION, read_schema_version
from siftd.paths import pricing_override_file

__all__ = [
    "AmbiguousPrefixError",
    "IndexBusyError",
    "IndexUnavailableError",
    "get_atlas",
    "get_conversation_detail",
    "get_conversation_files",
    "get_event_detail",
    "get_health",
    "get_related",
    "get_stats",
    "get_stats_economy",
    "get_workspace_detail",
    "list_conversations",
    "list_tags",
    "list_workspaces",
    "resolve_session_id",
    "search_index",
]


def resolve_session_id(index_path: Path, ref_or_id: str, *, owner: str | None = None) -> str | None:
    with ro_connection(index_path) as conn:
        row = resolve_session_row(conn, ref_or_id, owner=owner)
        return str(row["id"]) if row is not None else None


def get_health(index_path: Path, *, include_counts: bool = True) -> dict[str, Any]:
    db_id = hashlib.sha256(str(index_path.resolve()).encode("utf-8")).hexdigest()
    size_bytes, conversations, migration_pending = 0, 0, False
    if index_path.is_file():
        size_bytes = index_path.stat().st_size
        with ro_connection(index_path) as conn:
            ver = read_schema_version(conn)
            migration_pending = ver is None or ver < INDEX_SCHEMA_VERSION
            row = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()
            conversations = int(row[0]) if row is not None else 0
    return {
        "service": "siftd",
        "status": "ok",
        "db_id": db_id,
        "migration_pending": migration_pending,
        **({"db_size_bytes": size_bytes, "conversations": conversations} if include_counts else {}),
    }


def _build_session_filters(
    *,
    owner: str | None = None,
    workspace: str | None = None,
    workspace_id: str | None = None,
    model: str | None = None,
    harness: str | None = None,
    tag: str | None = None,
    since: str | None = None,
    before: str | None = None,
    file: str | None = None,
    wrote: str | None = None,
    files_recorded: bool | None = None,
) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if (own := owner_sql("s.id", owner))[0]:
        clauses.append(own[0])
        params.extend(own[1])
    if workspace:
        clauses.append(
            "(s.workspace_path LIKE ? OR EXISTS (SELECT 1 FROM workspaces w WHERE w.id = s.workspace_id AND "
            "w.git_remote LIKE ?))"
        )
        params.extend((f"%{workspace}%", f"%{workspace}%"))
    if model:
        clauses.append(
            "(s.model LIKE ? OR EXISTS (SELECT 1 FROM session_model_usage m WHERE m.session_id = s.id AND m.model "
            "LIKE ?))"
        )
        params.extend((f"%{model}%", f"%{model}%"))
    for sql, val in (
        ("s.workspace_id = ?", workspace_id),
        ("s.harness = ?", harness),
        ("s.started_at >= ?", parse_date_bound(since)),
        ("s.started_at < ?", parse_date_bound(before)),
    ):
        if val:
            clauses.append(sql)
            params.append(val)
    if tag:
        t_op, t_val = ("LIKE ?", f"{tag}%") if tag.endswith(":") else ("= ?", tag)
        clauses.append(
            f"(EXISTS (SELECT 1 FROM session_tags st WHERE st.session_id = s.id AND st.tag {t_op}) OR EXISTS "
            f"(SELECT 1 FROM session_tool_tags stt WHERE stt.session_id = s.id AND stt.tag {t_op}))"
        )
        params.extend((t_val, t_val))
    for name, changed in ((file, False), (wrote, True)):
        if name:
            means, m_params = files_sql(name, wrote=changed)
            clauses.append(f"s.id IN (SELECT session_id FROM session_files WHERE {means})")
            params.extend(m_params)
    if files_recorded is not None:
        clauses.append("s.files_recorded = ?")
        params.append(int(files_recorded))
    return clauses, params


def _list_conversations_conn(
    conn: sqlite3.Connection,
    *,
    owner: str | None = None,
    n: int = 50,
    workspace: str | None = None,
    workspace_id: str | None = None,
    model: str | None = None,
    harness: str | None = None,
    tag: str | None = None,
    since: str | None = None,
    before: str | None = None,
    file: str | None = None,
    wrote: str | None = None,
    files_recorded: bool | None = None,
    search_q: str | None = None,
    visible: frozenset[str] = frozenset(),
    omit: frozenset[str] = frozenset(),
    fields: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    if omit and not (omit <= {"token_coverage"}):
        raise ValueError(f"omit must be 'token_coverage', got {sorted(omit)!r}")
    if fields and not ("id" in fields <= {"id", "touched"}):
        raise ValueError(f"fields must be 'id' or 'id,touched', got {sorted(fields)!r}")
    if "touched" in fields and not (file or wrote):
        raise ValueError("fields 'touched' says what was done to a file: name it in 'file' or 'wrote'")
    clauses, params = _build_session_filters(
        owner=owner,
        workspace=workspace,
        workspace_id=workspace_id,
        model=model,
        harness=harness,
        tag=tag,
        since=since,
        before=before,
        file=file,
        wrote=wrote,
        files_recorded=files_recorded,
    )
    if search_q is not None and search_q.strip():
        if parse_query(search_q) is None or not (matched := matches(SearchIndex(conn), search_q)):
            return []
        clauses.append("s.id IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(sorted(matched)))

    where, limit_sql = (f" WHERE {' AND '.join(clauses)}" if clauses else ""), (f" LIMIT {int(n)}" if n > 0 else "")
    if "id" in fields:
        ids = [
            str(r["id"])
            for r in conn.execute(
                f"SELECT s.id FROM sessions s{where} ORDER BY s.started_at DESC, s.id ASC{limit_sql}", params
            )
        ]
        if "touched" not in fields:
            return [{"id": sid} for sid in ids]
        touched = touched_by(conn, ids, str(wrote or file), wrote=bool(wrote))
        return [{"id": sid, "touched": touched[sid]} for sid in ids]
    rows = conn.execute(
        (
            "SELECT s.*, e.cost, e.cost_uncached_input, e.cost_cache_read, e.cost_cache_write, e.cost_output, "
            f"e.cache_dividend FROM sessions s LEFT JOIN session_economy e ON e.session_id = s.id{where} ORDER BY "
            f"s.started_at DESC, s.id ASC{limit_sql}"
        ),
        params,
    ).fetchall()
    if not rows:
        return []

    ids_json = json.dumps([str(r["id"]) for r in rows])
    tags_by_sid: dict[str, list[str]] = {}
    for tr in conn.execute(
        (
            "SELECT session_id, tag FROM session_tags WHERE session_id IN (SELECT value FROM json_each(?)) ORDER BY "
            "session_id, tag"
        ),
        (ids_json,),
    ):
        tags_by_sid.setdefault(str(tr["session_id"]), []).append(str(tr["tag"]))
    owner_by_sid = {
        str(r["session_id"]): str(r["owner"])
        for r in conn.execute(
            (
                "SELECT session_id, MIN(owner) AS owner FROM session_owners WHERE session_id IN (SELECT value FROM "
                "json_each(?)) GROUP BY session_id"
            ),
            (ids_json,),
        )
    }
    cov_by_sid = (
        {
            str(r["session_id"]): {
                "responses": int(r["responses"]),
                "with_input": int(r["with_input"]),
                "with_output": int(r["with_output"]),
                "with_tokens": int(r["with_tokens"]),
            }
            for r in conn.execute(
                (
                    "SELECT session_id, COUNT(*) AS responses, COUNT(input_tokens) AS with_input, "
                    "COUNT(output_tokens) AS with_output, COUNT(COALESCE(input_tokens, output_tokens)) AS with_tokens "
                    "FROM events WHERE kind = 'response' AND session_id IN (SELECT value FROM json_each(?)) GROUP BY "
                    "session_id"
                ),
                (ids_json,),
            )
        }
        if "token_coverage" not in omit
        else {}
    )

    links_by_sid: dict[str, list[dict[str, Any]]] = {}
    sub_parent: dict[str, str | None] = {}
    if "lineage" in visible:
        vis_set = (
            {str(r[0]) for r in conn.execute("SELECT session_id FROM session_owners WHERE owner = ?", (owner,))}
            if owner is not None
            else None
        )
        for lr in conn.execute(
            (
                "SELECT session_id, kind, parent_session_id FROM session_links WHERE session_id IN (SELECT value FROM "
                "json_each(?)) ORDER BY session_id, (CASE WHEN kind = 'subagent' THEN 0 ELSE 1 END), kind"
            ),
            (ids_json,),
        ):
            sid, pid = str(lr["session_id"]), lr["parent_session_id"]
            pid = None if (pid is not None and vis_set is not None and pid not in vis_set) else pid
            links_by_sid.setdefault(sid, []).append({"kind": lr["kind"], "parent_id": pid})
            if lr["kind"] in CONTAINMENT_KINDS and sid not in sub_parent:
                sub_parent[sid] = pid

    tools_by_sid, errors_by_sid, tool_tags_by_sid = {}, {}, {}
    if "timing" in visible:
        for tr in conn.execute(
            (
                "SELECT session_id, tool_name, call_count, error_count FROM session_tools WHERE session_id IN (SELECT "
                "value FROM json_each(?)) ORDER BY session_id, call_count DESC, tool_name"
            ),
            (ids_json,),
        ):
            sid = str(tr["session_id"])
            tools_by_sid.setdefault(sid, {})[str(tr["tool_name"])] = int(tr["call_count"])
            if int(tr["error_count"]) > 0:
                errors_by_sid.setdefault(sid, {})[str(tr["tool_name"])] = int(tr["error_count"])
        for ttr in conn.execute(
            (
                "SELECT session_id, tag, call_count FROM session_tool_tags WHERE session_id IN (SELECT value FROM "
                "json_each(?)) ORDER BY session_id, call_count DESC, tag"
            ),
            (ids_json,),
        ):
            tool_tags_by_sid.setdefault(str(ttr["session_id"]), {})[str(ttr["tag"])] = int(ttr["call_count"])

    detail_present = (
        {
            str(r["session_id"]): set(str(r["value"]).split(","))
            for r in conn.execute(
                (
                    "SELECT session_id, value FROM session_attributes WHERE key = 'detail_tokens_present' AND scope = "
                    "'internal' AND session_id IN (SELECT value FROM json_each(?))"
                ),
                (ids_json,),
            )
        }
        if "economy" in visible
        else {}
    )
    out: list[dict[str, Any]] = []
    for r in rows:
        sid = str(r["id"])
        item: dict[str, Any] = {
            "id": sid,
            "workspace": r["workspace_path"],
            "model": r["model"],
            "started_at": r["started_at"],
            "prompts": int(r["prompts"]),
            "responses": int(r["responses"]),
            "tokens": int(r["total_tokens"]),
            "cost": r["cost"],
            "tags": tags_by_sid.get(sid, []),
            **(
                {
                    "token_coverage": cov_by_sid.get(
                        sid, {"responses": 0, "with_input": 0, "with_output": 0, "with_tokens": 0}
                    )
                }
                if "token_coverage" not in omit
                else {}
            ),
            **({"owner": owner_by_sid[sid]} if sid in owner_by_sid else {}),
            **({"preamble": True} if r["preamble"] else {}),
            **({"opening": r["opening"]} if ("opening" in visible and r["opening"]) else {}),
            **({"harness": r["harness"]} if ("harness" in visible and r["harness"]) else {}),
        }
        if "lineage" in visible:
            item.update(
                {
                    k: v
                    for k, v in (
                        ("parent_id", sub_parent.get(sid)),
                        ("agent_type", r["agent_type"]),
                        ("agent_description", r["agent_description"]),
                        ("links", links_by_sid.get(sid)),
                    )
                    if v is not None
                }
            )
        if "timing" in visible:
            item.update(
                {
                    **{k: r[k] for k in ("ended_at", "branch") if r[k] is not None},
                    "error_count": int(r["error_count"]),
                    "tool_calls": tools_by_sid.get(sid, {}),
                    "tool_errors": dict(sorted(errors_by_sid.get(sid, {}).items())),
                    "tool_tags": tool_tags_by_sid.get(sid, {}),
                }
            )
        if "economy" in visible:
            pres = detail_present.get(sid, set())
            c5, c1, reas = int(r["cache_write_5m"]), int(r["cache_write_1h"]), int(r["reasoning_tokens"])
            item.update(
                {
                    "input_tokens": int(r["input_tokens"]),
                    "cache_read_tokens": int(r["cache_read_tokens"]),
                    "cache_creation_tokens": int(r["cache_write_tokens"]),
                    "cache_creation_5m_tokens": c5 if (c5 > 0 or "cache_write_5m" in pres) else None,
                    "cache_creation_1h_tokens": c1 if (c1 > 0 or "cache_write_1h" in pres) else None,
                    "output_tokens": int(r["output_tokens"]),
                    "reasoning_tokens": reas if (reas > 0 or "reasoning" in pres) else None,
                    "cost_uncached_input": r["cost_uncached_input"],
                    "cost_cache_read": r["cost_cache_read"],
                    "cost_cache_write": r["cost_cache_write"],
                    "cost_output": r["cost_output"],
                    "cache_dividend": r["cache_dividend"],
                }
            )
        out.append(item)
    return out


def list_conversations(
    index_path: Path,
    *,
    owner: str | None = None,
    n: int = 50,
    workspace: str | None = None,
    workspace_id: str | None = None,
    model: str | None = None,
    harness: str | None = None,
    tag: str | None = None,
    since: str | None = None,
    before: str | None = None,
    file: str | None = None,
    wrote: str | None = None,
    files_recorded: bool | None = None,
    search: str | None = None,
    visible: frozenset[str] = frozenset(),
    omit: frozenset[str] = frozenset(),
    fields: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    with ro_connection(index_path) as conn:
        return {
            "conversations": _list_conversations_conn(
                conn,
                owner=owner,
                n=n,
                workspace=workspace,
                workspace_id=workspace_id,
                model=model,
                harness=harness,
                tag=tag,
                since=since,
                before=before,
                file=file,
                wrote=wrote,
                files_recorded=files_recorded,
                search_q=search,
                visible=visible,
                omit=omit,
                fields=fields,
            )
        }


def get_conversation_detail(
    index_path: Path,
    session_id: str,
    *,
    owner: str | None = None,
    include_thinking: bool = False,
    include_tool_content: bool = False,
    visible: frozenset[str] = frozenset(),
    anchor: str | None = None,
    anchor_value: str | None = None,
    window_start: int | None = None,
    window_end: int | None = None,
) -> dict[str, Any] | None:
    with ro_connection(index_path) as conn:
        row = resolve_session_row(conn, session_id, owner=owner)
        return (
            build_conversation_detail(
                conn,
                row,
                owner=owner,
                include_thinking=include_thinking,
                include_tool_content=include_tool_content,
                visible=visible,
                anchor=anchor,
                anchor_value=anchor_value,
                window_start=window_start,
                window_end=window_end,
            )
            if row is not None
            else None
        )


def get_event_detail(
    index_path: Path, event_id: str, *, owner: str | None = None, neighbors: bool = False
) -> dict[str, Any] | None:
    with ro_connection(index_path) as conn:
        row = resolve_event_row(conn, event_id, owner=owner)
        return build_event_detail(conn, row, neighbors=neighbors) if row is not None else None


def _apply_marks(text: str, marks: tuple[tuple[int, int], ...]) -> str:
    if not marks:
        return text
    parts, pos = [], 0
    for start, end in marks:
        if start >= pos:
            parts.extend((text[pos:start], ">>>", text[start:end], "<<<"))
            pos = end
    return "".join([*parts, text[pos:]])


SEARCH_VIEWS = frozenset({"conversations", "chunks", "passages", "hits", "files", "wrote"})


def _search_names(index_path: Path, part: str, *, owner: str | None, view: str, n: int) -> dict[str, Any]:
    """File names that hold ``part`` (``lib/corp``), the most touched first, each with the conversations that touched
    it; with view ``wrote``, that changed it."""

    def build(conn: sqlite3.Connection) -> dict[str, Any]:
        found = names_like(conn, part, wrote=view == "wrote", owner=owner, n=n)
        return {
            "mode": "fts",
            "view": view,
            "n_skipped": 0,
            "empty_reason": None if found else "no matches",
            "result_count": len(found),
            "results": found,
        }

    if not part.strip():  # everybody's first question, and a sum of the whole table
        return _summed(index_path, ("names", owner, view, n), build)
    with ro_connection(index_path) as conn:
        return build(conn)


def _search_named(index_path: Path, q: str, *, owner: str | None, view: str, ids: Collection[str]) -> dict[str, Any]:
    """Look inside the conversations ``ids`` names (whole session ids), at a cost that follows them, not the archive.

    ``passages`` gives each its best passage, for a list whose rows are already chosen: every row that holds all the
    words has one, where a search of the archive ranks only its first ``n`` and falls back to any of the words.
    ``hits`` gives every moment of one conversation that holds them, in reading order, tool calls and thinking
    included, and under ``words`` the words as they are written there.
    """
    if view == "hits" and len(ids) != 1:
        raise ValueError("view 'hits' looks inside one conversation: name it, and only it, in ids")
    with ro_connection(index_path) as conn:
        clauses, params = _build_session_filters(owner=owner)
        where = " AND ".join(["s.id IN (SELECT value FROM json_each(?))", *clauses])
        seen = [
            str(r["id"])
            for r in conn.execute(f"SELECT s.id FROM sessions s WHERE {where}", (json.dumps(sorted(ids)), *params))
        ]
        words: list[str] = []
        found: list[dict[str, Any]] = []
        if view == "hits":
            for sess_id in seen:
                found, words = find_moments(conn, sess_id, q)
        else:
            found = [
                {"conversation_id": sess_id, "best_excerpt": excerpt, "event_id": event_id, "turn": turn}
                for sess_id, (event_id, excerpt, turn) in best_passages(conn, seen, q).items()
            ]
    return {
        "mode": "fts",
        "view": view,
        "n_skipped": 0,
        "empty_reason": None if found else "no matches",
        "result_count": len(found),
        "results": found,
        **({"words": words} if view == "hits" else {}),
    }


def search_index(
    index_path: Path,
    q: str,
    *,
    owner: str | None = None,
    vectors_dir: Path | None = None,
    mode: str = "auto",
    view: str = "conversations",
    n: int = 20,
    workspace: str | None = None,
    model: str | None = None,
    harness: str | None = None,
    tag: str | None = None,
    since: str | None = None,
    before: str | None = None,
    file: str | None = None,
    wrote: str | None = None,
    log: bool = True,
    embedder: Embedder | None = None,
    ids: Collection[str] | None = None,
) -> dict[str, Any]:
    """Search the archive: its best ``n`` conversations (or chunks); with ``view`` ``passages`` or ``hits``, inside the
    conversations ``ids`` names (see :func:`_search_named`); with ``files`` or ``wrote``, the names of the files it
    touched (see :func:`_search_names`)."""
    del log
    if mode not in ("auto", "fts", "hybrid", "semantic") or view not in SEARCH_VIEWS or n < 1:
        raise ValueError(f"invalid search params: mode={mode!r}, view={view!r}, n={n}")
    if (ids is not None) != (view in ("passages", "hits")):
        raise ValueError("ids goes with view 'passages' or 'hits', and each of them needs it")
    if ids is not None:
        return _search_named(index_path, q, owner=owner, view=view, ids=ids)
    if view in ("files", "wrote"):
        return _search_names(index_path, q, owner=owner, view=view, n=n)
    store: VectorStore | None = None
    fusion: Literal["narrow", "rrf"] = "narrow"
    if mode != "fts":
        if vectors_dir is not None and embedder is not None:
            store, fusion = VectorStore(vectors_dir, embedder), ("rrf" if mode == "hybrid" else "narrow")
        elif mode in ("hybrid", "semantic"):
            if embedder is None:
                raise ValueError(
                    f"mode {mode!r} requires configured embeddings; install 'uv sync --extra embed-local' "
                    "(or 'pip install siftd[embed-local]'), run 'siftd config embed.backend --value fastembed', "
                    "then run 'siftd rebuild'"
                )
            raise ValueError(f"mode {mode!r} requires a vectors directory")

    with ro_connection(index_path) as conn:
        clauses, params = _build_session_filters(
            owner=owner,
            workspace=workspace,
            model=model,
            harness=harness,
            tag=tag,
            since=since,
            before=before,
            file=file,
            wrote=wrote,
        )
        scope = (
            {str(r[0]) for r in conn.execute(f"SELECT s.id FROM sessions s WHERE {' AND '.join(clauses)}", params)}
            if clauses
            else None
        )
        if not q or not q.strip():
            return {
                "mode": "hybrid" if store is not None else "fts",
                "view": view,
                "n_skipped": 0,
                "empty_reason": "empty query",
                "result_count": 0,
                "results": [],
            }
        search_idx = SearchIndex(conn)
        hits, rem = search(search_idx, q, n=n, scope=scope, store=store, fusion=fusion)
        if mode in ("semantic", "hybrid") and rem.engine != "hybrid":
            if rem.reason == "embedder-unavailable":
                raise IndexUnavailableError(
                    "embedding model is unavailable; local weights may not be cached, run 'siftd rebuild'"
                )
            if rem.reason == "no-vectors":
                has_chunks = (
                    search_idx.present and conn.execute("SELECT 1 FROM searchidx_chunks LIMIT 1").fetchone() is not None
                )
                if has_chunks:
                    raise ValueError(
                        f"mode {mode!r} requires built embeddings for the configured model; run 'siftd rebuild'"
                    )
        executed = "hybrid" if rem.engine == "hybrid" else "fts"
        if not hits:
            return {
                "mode": executed,
                "view": view,
                "n_skipped": 0,
                "empty_reason": "no matches",
                "result_count": 0,
                "results": [],
            }
        sess_meta = {
            str(r["id"]): (r["started_at"], r["workspace_path"])
            for r in conn.execute(
                "SELECT id, started_at, workspace_path FROM sessions WHERE id IN (SELECT value FROM json_each(?))",
                (json.dumps(sorted({h.doc for h in hits})),),
            )
        }
        turns = event_turns(conn, {h.anchor for h in hits})
        if view == "conversations":
            rows_out = [
                {
                    "conversation_id": h.doc,
                    "max_score": round(float(h.score), 4),
                    "mean_score": round(float(h.score), 4),
                    "chunk_count": max(1, len(h.anchors)),
                    "started_at": sess_meta.get(h.doc, (None, None))[0],
                    "workspace": sess_meta.get(h.doc, (None, None))[1],
                    "best_excerpt": _apply_marks(h.text, h.marks),
                    "event_id": h.anchor or None,
                    "turn": turns.get(h.anchor),
                }
                for h in hits
            ]
        else:
            rows_out = [
                {
                    "conversation_id": h.doc,
                    "score": round(float(h.score), 4),
                    "chunk_type": h.kind or "exchange",
                    "text": _apply_marks(h.text, h.marks),
                    "conversation": {
                        "started_at": sess_meta.get(h.doc, (None, None))[0],
                        "workspace": sess_meta.get(h.doc, (None, None))[1],
                    },
                    "chunk_id": f"{h.doc}:{h.anchor}",
                    "source_ids": list(h.anchors),
                    "turn_index": turns.get(h.anchor),
                    "display_label": "",
                    **({"event_id": h.anchor} if h.anchor else {}),
                }
                for h in hits
            ]
        return {
            "mode": executed,
            "view": view,
            "n_skipped": 0,
            "empty_reason": None,
            "result_count": len(rows_out),
            "results": rows_out,
        }


# Answers that sum the whole archive (up to 0.1 MB each): made once for each state of the index, reader and question.
_SUMS: Kept[dict[str, Any]] = Kept(16)


def _summed(
    index_path: Path, question: tuple[Any, ...], build: Callable[[sqlite3.Connection], dict[str, Any]]
) -> dict[str, Any]:
    def make() -> dict[str, Any]:
        with ro_connection(index_path) as conn:
            return build(conn)

    made_from = (file_identity(index_path), file_identity(pricing_override_file()))
    return _SUMS.ask((str(index_path), *question), made_from, make)


def get_stats(index_path: Path, *, owner: str | None = None) -> dict[str, Any]:
    return _summed(index_path, ("stats", owner), lambda conn: build_stats(conn, index_path, owner=owner))


def get_stats_economy(
    index_path: Path, *, owner: str | None = None, model: str | None = None, workspace_id: str | None = None
) -> dict[str, Any]:
    return _summed(
        index_path,
        ("economy", owner, model, workspace_id),
        lambda conn: build_stats_economy(conn, owner=owner, model=model, workspace_id=workspace_id),
    )


def get_atlas(index_path: Path, *, owner: str | None = None) -> dict[str, Any]:
    with ro_connection(index_path) as conn:
        return read_atlas(conn, owner=owner)


def get_related(
    index_path: Path, session_id: str, *, owner: str | None = None, n: int = 12, kin: str = "include"
) -> dict[str, Any] | None:
    with ro_connection(index_path) as conn:
        row = resolve_session_row(conn, session_id, owner=owner)
        return read_related(conn, str(row["id"]), owner=owner, n=n, kin=kin) if row is not None else None


def get_conversation_files(
    index_path: Path, session_id: str, *, owner: str | None = None, file: str | None = None, wrote: str | None = None
) -> dict[str, Any] | None:
    with ro_connection(index_path) as conn:
        row = resolve_session_row(conn, session_id, owner=owner)
        if row is None:
            return None
        return build_conversation_files(conn, row, owner=owner, name=wrote or file, wrote=bool(wrote))


def list_tags(
    index_path: Path,
    *,
    owner: str | None = None,
    since: str | None = None,
    before: str | None = None,
    visible: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    def build(conn: sqlite3.Connection) -> dict[str, Any]:
        return build_tags_list(conn, owner=owner, since=since, before=before, visible=visible)

    if since or before:  # a bound such as "7d" is another question tomorrow
        with ro_connection(index_path) as conn:
            return build(conn)
    return _summed(index_path, ("tags", owner, visible), build)


def list_workspaces(index_path: Path, *, owner: str | None = None, n: int = 10000) -> dict[str, Any]:
    return _summed(index_path, ("workspaces", owner, n), lambda conn: build_workspaces_list(conn, owner=owner, n=n))


def get_workspace_detail(index_path: Path, workspace_id: str, *, owner: str | None = None) -> dict[str, Any] | None:
    with ro_connection(index_path) as conn:
        return build_workspace_detail(
            conn,
            workspace_id,
            owner=owner,
            recent_loader=lambda c, wid, ow: _list_conversations_conn(c, owner=ow, workspace_id=wid, n=10),
        )
