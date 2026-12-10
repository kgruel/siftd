"""Detail read queries: conversation detail (with narrative/windowing/metrics), event detail, files."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from ftsvec import Index as SearchIndex
from ftsvec import match_units
from harnesslog.tree import CONTAINMENT_KINDS

from siftd.index._db import owner_sql
from siftd.index._rules import (
    extract_text,
    extract_thinking,
    extract_tool_result,
    extract_tool_use_id,
    unrecorded_file_note,
)

SHARED_MAX, SHARED_PATHS = 50, 5


@dataclass
class _SharedAcc:
    id: str
    last_at: str
    files: int = 0
    paths: list[str] = field(default_factory=list)


def fetch_lineage_dict(
    conn: sqlite3.Connection, session_row: sqlite3.Row, *, owner: str | None = None
) -> dict[str, Any]:
    """Build sparse ``?visible=lineage`` dict with owner-scoped parent resolution."""
    own_c, own_p = owner_sql("s.id", owner)
    vis = {str(r[0]) for r in conn.execute(f"SELECT s.id FROM sessions s WHERE {own_c}", own_p)} if own_c else None
    links, sub_parent = [], None
    for lr in conn.execute(
        (
            "SELECT kind, parent_session_id FROM session_links WHERE session_id = ? ORDER BY (CASE WHEN kind = "
            "'subagent' THEN 0 ELSE 1 END), kind"
        ),
        (session_row["id"],),
    ):
        pid = (
            None
            if (lr["parent_session_id"] is not None and vis is not None and lr["parent_session_id"] not in vis)
            else lr["parent_session_id"]
        )
        links.append({"kind": lr["kind"], "parent_id": pid})
        if lr["kind"] in CONTAINMENT_KINDS and sub_parent is None:
            sub_parent = pid
    return {
        k: v
        for k, v in (
            ("parent_id", sub_parent),
            ("agent_type", session_row["agent_type"]),
            ("agent_description", session_row["agent_description"]),
            ("links", links or None),
        )
        if v is not None
    }


def _continued_from(conn: sqlite3.Connection, sess_id: str, *, owner: str | None) -> str | None:
    if not (
        rows := conn.execute(
            "SELECT kind, parent_session_id, parent_external_id FROM session_links WHERE session_id = ?", (sess_id,)
        ).fetchall()
    ):
        return None
    chosen = next((r for r in rows if r["kind"] not in CONTAINMENT_KINDS), rows[0])
    pid = chosen["parent_session_id"]
    if (
        pid is not None
        and owner is not None
        and conn.execute("SELECT 1 FROM session_owners WHERE session_id = ? AND owner = ?", (pid, owner)).fetchone()
        is None
    ):
        pid = None
    return f"{pid[:12] if pid else chosen['parent_external_id']} ({chosen['kind']})"


def _emit_tool_blocks(
    pending: list[sqlite3.Row], *, include_tool_content: bool, include_tags: bool
) -> list[dict[str, Any]]:
    if not pending:
        return []
    if include_tool_content:
        return [
            {
                "type": "tool_call",
                "name": tc["tool_name"] or "unknown",
                "count": 1,
                "tool_call_id": tc["id"],
                **{
                    k: tc[c]
                    for k, c in (
                        ("status", "tool_status"),
                        ("input", "tool_input"),
                        ("result", "tool_result"),
                        ("event_id", "parent_event_id"),
                    )
                    if tc[c]
                },
                **({"tags": sorted(set(json.loads(tc["tool_tags_json"] or "[]")))} if include_tags else {}),
            }
            for tc in pending
        ]
    runs: list[tuple[str, str, list[sqlite3.Row]]] = []
    for tc in pending:
        name, status = tc["tool_name"] or "unknown", tc["tool_status"] or "unknown"
        if runs and runs[-1][:2] == (name, status):
            runs[-1][2].append(tc)
        else:
            runs.append((name, status, [tc]))
    return [
        {
            "type": "tool_call",
            "name": n,
            "count": len(items),
            "status": st,
            **({"tool_call_id": items[0]["id"]} if len(items) == 1 else {}),
            **({"event_id": items[0]["parent_event_id"]} if items[0]["parent_event_id"] else {}),
            **(
                {"tags": sorted({t for it in items for t in json.loads(it["tool_tags_json"] or "[]")})}
                if include_tags
                else {}
            ),
        }
        for n, st, items in runs
    ]


def _build_turn_narrative(
    resp_rows: list[sqlite3.Row],
    blocks_by_event: dict[str, list[sqlite3.Row]],
    tcs_by_resp: dict[str, list[sqlite3.Row]],
    *,
    include_thinking: bool,
    include_tool_content: bool,
    include_tags: bool,
) -> list[dict[str, Any]]:
    narrative: list[dict[str, Any]] = []
    for resp in resp_rows:
        rid, resp_tcs = str(resp["id"]), tcs_by_resp.get(str(resp["id"]), [])
        tc_by_ext = {str(tc["external_id"]): tc for tc in resp_tcs if tc["external_id"]}
        used_ext, matched_ids, tc_idx, pending = set(), set(), 0, []

        def _flush() -> None:
            if pending:
                narrative.extend(
                    _emit_tool_blocks(pending, include_tool_content=include_tool_content, include_tags=include_tags)
                )
                pending.clear()

        for blk in blocks_by_event.get(rid, []):
            btype, raw = blk["block_type"], blk["content"]
            if (
                btype == "text"
                or (btype == "thinking" and include_thinking)
                or (btype in ("tool_result", "tool_output") and include_tool_content)
            ):
                _flush()
                fn = (
                    extract_text
                    if btype == "text"
                    else (extract_thinking if btype == "thinking" else extract_tool_result)
                )
                if txt := fn(raw).strip():
                    narrative.append({"type": btype, "content": txt, "event_id": rid})
            elif btype == "tool_use":
                tc: sqlite3.Row | None = tc_by_ext.get(tuid) if (tuid := extract_tool_use_id(raw)) else None
                if tc is not None and tuid:
                    used_ext.add(tuid)
                while tc is None and tc_idx < len(resp_tcs):
                    cand, tc_idx = resp_tcs[tc_idx], tc_idx + 1
                    if not ((cext := cand["external_id"]) and cext in used_ext):
                        tc = cand
                        if cext:
                            used_ext.add(cext)
                if tc is not None:
                    matched_ids.add(str(tc["id"]))
                    pending.append(tc)
        pending.extend(tc for tc in resp_tcs if str(tc["id"]) not in matched_ids)
        _flush()
    return narrative


def _resolve_anchor_idx(
    conn: sqlite3.Connection, sess_id: str, turns: list[dict[str, Any]], anchor: str, anchor_value: str | int | None
) -> int:
    if anchor in ("from_start", "from_end"):
        return 0 if anchor == "from_start" else max(0, len(turns) - 1)
    if anchor == "at_turn":
        try:
            idx = int(anchor_value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise ValueError(f"anchor_value must be an integer for anchor=at_turn, got {anchor_value!r}") from exc
        if not 0 <= idx < len(turns):
            raise ValueError(f"at_turn {idx} is out of range (conversation has {len(turns)} turns)")
        return idx
    if anchor == "around":
        if not anchor_value or not (phrase := str(anchor_value).strip()):
            raise ValueError("anchor=around requires a non-empty anchor_value phrase")
        matched = match_units(SearchIndex(conn), sess_id, phrase)
        hit = (
            conn.execute("SELECT turn FROM events WHERE id = ? AND session_id = ?", (matched[0], sess_id)).fetchone()
            if matched
            else None
        )
        if hit is None or int(hit["turn"]) >= len(turns):
            raise ValueError(f"around {phrase!r} not found in conversation")
        return int(hit["turn"])
    raise ValueError(f"unknown anchor: {anchor!r}")


def _tm_row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d.pop("session_id", None)
    d["models"] = json.loads(d.pop("models_json") or "[]")
    d["tool_tags"] = json.loads(d.pop("tool_tags_json") or "{}")
    return d


def build_conversation_detail(
    conn: sqlite3.Connection,
    session_row: sqlite3.Row,
    *,
    owner: str | None = None,
    include_thinking: bool = False,
    include_tool_content: bool = False,
    visible: frozenset[str] = frozenset(),
    anchor: str | None = None,
    anchor_value: str | int | None = None,
    window_start: int | None = None,
    window_end: int | None = None,
) -> dict[str, Any]:
    """Build the ``GET /api/v1/conversations/{id}`` payload."""
    sess_id, show_metrics = str(session_row["id"]), "metrics" in visible
    econ = conn.execute("SELECT * FROM session_economy WHERE session_id = ?", (sess_id,)).fetchone()
    tags = [
        str(r["tag"])
        for r in conn.execute("SELECT tag FROM session_tags WHERE session_id = ? ORDER BY tag", (sess_id,))
    ]
    blocks_by_event: dict[str, list[sqlite3.Row]] = {}
    for cr in conn.execute(
        (
            "SELECT ec.event_id, ec.block_index, ec.block_type, ec.content FROM event_content ec JOIN events e ON "
            "e.id = ec.event_id WHERE e.session_id = ? ORDER BY ec.event_id, ec.block_index"
        ),
        (sess_id,),
    ):
        blocks_by_event.setdefault(str(cr["event_id"]), []).append(cr)

    turns_by_ord, tcs_by_resp = {}, {}
    resp_total = resp_in = resp_out = resp_tok = 0
    for ev in conn.execute("SELECT * FROM events WHERE session_id = ? ORDER BY turn, seq", (sess_id,)):
        b = turns_by_ord.setdefault(int(ev["turn"]), {"prompt": None, "responses": [], "tool_calls": []})
        if ev["kind"] == "prompt":
            b["prompt"] = ev
        elif ev["kind"] == "response":
            b["responses"].append(ev)
            resp_total, resp_in, resp_out, resp_tok = (
                resp_total + 1,
                resp_in + (ev["input_tokens"] is not None),
                resp_out + (ev["output_tokens"] is not None),
                resp_tok + (ev["input_tokens"] is not None or ev["output_tokens"] is not None),
            )
        elif ev["kind"] == "tool_call":
            b["tool_calls"].append(ev)
            if ev["parent_event_id"]:
                tcs_by_resp.setdefault(str(ev["parent_event_id"]), []).append(ev)

    all_turns: list[dict[str, Any]] = []
    for t_ord in sorted(turns_by_ord):
        b = turns_by_ord[t_ord]
        p_row, r_rows, tc_rows = b["prompt"], b["responses"], b["tool_calls"]
        p_text = (
            " ".join(
                extract_text(x["content"])
                for x in blocks_by_event.get(str(p_row["id"]), [])
                if x["block_type"] == "text"
            ).strip()
            or None
            if p_row is not None
            else None
        )
        stamp = (
            p_row["timestamp"]
            if p_row is not None
            else (r_rows[0]["timestamp"] if r_rows else session_row["started_at"])
        )
        td: dict[str, Any] = {
            "timestamp": stamp,
            "prompt": p_text,
            "narrative": _build_turn_narrative(
                r_rows,
                blocks_by_event,
                tcs_by_resp,
                include_thinking=include_thinking,
                include_tool_content=include_tool_content,
                include_tags=show_metrics,
            ),
            "tokens": {
                "input": sum(int(r["input_tokens"] or 0) for r in r_rows),
                "output": sum(int(r["output_tokens"] or 0) for r in r_rows),
            },
            **(
                {"prompt_id": p_row["id"]}
                if p_row is not None
                else {
                    "preamble": True,
                    **({"continued_from": cont} if (cont := _continued_from(conn, sess_id, owner=owner)) else {}),
                }
            ),
            **({"response_ids": [str(r["id"]) for r in r_rows]} if r_rows else {}),
            **({"tool_call_ids": [str(tc["id"]) for tc in tc_rows]} if tc_rows else {}),
        }
        all_turns.append(td)

    shown_turns = all_turns
    if anchor is not None:
        a_idx = _resolve_anchor_idx(conn, sess_id, all_turns, anchor, anchor_value)
        shown_turns = all_turns[
            min(len(all_turns), max(0, a_idx + (window_start or 0))) : max(
                -1, min(len(all_turns) - 1, a_idx + (window_end or 0))
            )
            + 1
        ]

    conv_dict: dict[str, Any] = {
        "id": sess_id,
        "workspace": session_row["workspace_path"],
        "model": session_row["model"],
        "started_at": session_row["started_at"],
        "tags": tags,
        "total_tokens": int(session_row["total_tokens"]),
        "total_input_tokens": int(session_row["input_tokens"]),
        "total_output_tokens": int(session_row["output_tokens"]),
        "cost": econ["cost"] if econ is not None else None,
        "token_coverage": {
            "responses": resp_total,
            "with_input": resp_in,
            "with_output": resp_out,
            "with_tokens": resp_tok,
        },
        "turns": shown_turns,
    }
    if su := conn.execute(
        (
            "SELECT value FROM session_attributes WHERE session_id = ? AND key = 'session_usage_json' AND scope = "
            "'internal'"
        ),
        (sess_id,),
    ).fetchone():
        conv_dict["session_usage"] = json.loads(su["value"])
    if "lineage" in visible:
        conv_dict.update(fetch_lineage_dict(conn, session_row, owner=owner))
    if show_metrics:
        conv_dict["turn_metrics"] = {
            "cost_basis": econ["cost_basis"] if econ is not None else "responses",
            "rows": [
                _tm_row(r)
                for r in conn.execute("SELECT * FROM turn_metrics WHERE session_id = ? ORDER BY turn", (sess_id,))
            ],
        }
    return {"conversation": conv_dict}


def build_event_detail(conn: sqlite3.Connection, event_row: sqlite3.Row, *, neighbors: bool = False) -> dict[str, Any]:
    """Build the ``GET /api/v1/events/{id}`` payload."""
    eid, sess_id, kind = str(event_row["id"]), str(event_row["session_id"]), str(event_row["kind"])
    sess = conn.execute(
        "SELECT id, started_at, workspace_path, model FROM sessions WHERE id = ?", (sess_id,)
    ).fetchone()
    blocks = [
        {"block_type": r["block_type"], "content": r["content"], "block_index": int(r["block_index"])}
        for r in conn.execute(
            "SELECT block_type, content, block_index FROM event_content WHERE event_id = ? ORDER BY block_index", (eid,)
        )
    ]
    out: dict[str, Any] = {
        "id": eid,
        "kind": kind,
        "conversation_id": sess_id,
        "parent_id": event_row["parent_event_id"],
        "external_id": event_row["external_id"],
        "timestamp": event_row["timestamp"],
        "tags": json.loads(event_row["tool_tags_json"] or "[]") if kind == "tool_call" else [],
        **(
            {
                "conversation": {
                    "id": sess["id"],
                    "started_at": sess["started_at"],
                    "workspace": sess["workspace_path"],
                    "model": sess["model"],
                }
            }
            if sess
            else {}
        ),
        **({"content": blocks} if blocks else {}),
    }
    if neighbors:
        seq = int(event_row["seq"])
        pr = conn.execute(
            "SELECT id FROM events WHERE session_id = ? AND kind = ? AND seq < ? ORDER BY seq DESC LIMIT 1",
            (sess_id, kind, seq),
        ).fetchone()
        nr = conn.execute(
            "SELECT id FROM events WHERE session_id = ? AND kind = ? AND seq > ? ORDER BY seq ASC LIMIT 1",
            (sess_id, kind, seq),
        ).fetchone()
        out["neighbors"] = {"prev_event_id": pr["id"] if pr else None, "next_event_id": nr["id"] if nr else None}
    if kind == "response":
        out["response"] = {
            "input_tokens": event_row["input_tokens"],
            "output_tokens": event_row["output_tokens"],
            "model": event_row["model"],
            "provider": event_row["provider"],
        }
        out["tool_calls"] = [
            {
                "id": c["id"],
                "external_id": c["external_id"],
                "timestamp": c["timestamp"],
                "tool_name": c["tool_name"],
                "status": c["tool_status"],
            }
            for c in conn.execute(
                (
                    "SELECT id, external_id, timestamp, tool_name, tool_status FROM events WHERE session_id = ? AND "
                    "parent_event_id = ? AND kind = 'tool_call' ORDER BY seq"
                ),
                (sess_id, eid),
            )
        ]
    elif kind == "tool_call":
        attrs = {
            str(a["key"]): str(a["value"])
            for a in conn.execute(
                "SELECT key, value FROM session_attributes WHERE session_id = ? AND scope = ? ORDER BY key",
                (sess_id, f"event:{eid}"),
            )
        }
        out["tool_call"] = {
            "tool_name": event_row["tool_name"],
            "status": event_row["tool_status"],
            "input": event_row["tool_input"],
            "result": event_row["tool_result"],
            "attributes": attrs,
        }
    return out


def build_conversation_files(
    conn: sqlite3.Connection, session_row: sqlite3.Row, *, owner: str | None = None
) -> dict[str, Any]:
    """Build the ``GET /api/v1/conversations/{id}/files`` payload."""
    sess_id, harness = str(session_row["id"]), session_row["harness"]
    if not bool(session_row["files_recorded"]):
        raw = conn.execute(
            (
                "SELECT value FROM session_attributes WHERE session_id = ? AND key = 'unnamed_file_work' AND scope = "
                "'internal'"
            ),
            (sess_id,),
        ).fetchone()
        parts = str(raw["value"]).split(",") if raw is not None else []
        shell_n, unnamed_n = 0, 0
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            shell_n, unnamed_n = int(parts[0]), int(parts[1])
        return {
            "id": sess_id,
            "files": [],
            "shared": [],
            "shared_status": "ready",
            "coverage": {
                "harness": harness,
                "recorded": False,
                "note": unrecorded_file_note(harness, shell_n, unnamed_n),
                "shell_commands": shell_n,
                "unnamed_file_calls": unnamed_n,
            },
        }
    file_rows = conn.execute(
        (
            "SELECT path, basename, reads, edits, writes, turns_json, first_at, last_at FROM session_files WHERE "
            "session_id = ? ORDER BY path"
        ),
        (sess_id,),
    ).fetchall()
    files = [
        {
            "path": f["path"],
            "basename": f["basename"],
            "ops": {"r": int(f["reads"]), "e": int(f["edits"]), "w": int(f["writes"])},
            "turns": json.loads(f["turns_json"]),
            "first_at": f["first_at"],
            "last_at": f["last_at"],
        }
        for f in file_rows
    ]
    shared: list[dict[str, Any]] = []
    if file_rows:
        own_c, own_p = owner_sql("sf.session_id", owner)
        agg: dict[str, _SharedAcc] = {}
        for row in conn.execute(
            (
                "SELECT sf.session_id, sf.path, sf.last_at FROM session_files sf WHERE sf.path IN (SELECT value FROM "
                f"json_each(?)) AND sf.session_id != ?{f' AND {own_c}' if own_c else ''} ORDER BY sf.session_id, "
                "sf.path"
            ),
            (json.dumps([str(f["path"]) for f in file_rows]), sess_id, *own_p),
        ):
            oid = str(row["session_id"])
            acc = agg.setdefault(oid, _SharedAcc(oid, str(row["last_at"])))
            acc.files += 1
            if len(acc.paths) < SHARED_PATHS:
                acc.paths.append(str(row["path"]))
            acc.last_at = max(acc.last_at, str(row["last_at"]))
        ranked = sorted(agg.values(), key=lambda x: x.id)
        ranked.sort(key=lambda x: x.last_at, reverse=True)
        ranked.sort(key=lambda x: x.files, reverse=True)
        shared = [{"id": x.id, "files": x.files, "paths": x.paths, "last_at": x.last_at} for x in ranked[:SHARED_MAX]]
    return {
        "id": sess_id,
        "files": files,
        "shared": shared,
        "shared_status": "ready",
        "coverage": {"harness": harness, "recorded": True, "note": None},
    }
