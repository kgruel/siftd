"""Detail read queries: conversation detail (with narrative/windowing/metrics), event detail, files."""

from __future__ import annotations

import contextlib
import json
import re
import shlex
import sqlite3
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from ftsvec import Index as SearchIndex
from ftsvec import match_units, parse_query
from harnesslog.tree import CONTAINMENT_KINDS

from siftd.index._files import calls_on, files_sql
from siftd.index._rules import (
    cut_line,
    extract_text,
    extract_thinking,
    extract_tool_result,
    extract_tool_use_id,
    injected_line,
    reading_place,
    task_line,
    unrecorded_file_note,
)
from siftd.index.lineage import SPAWNS, SentAgent, SpawnCall, agents_named, agents_started
from siftd.index.placing import project_fields, tags_of_project
from siftd.index.projects import Placed
from siftd.index.schema import open_staging_index

SHARED_MAX, SHARED_PATHS = 50, 5
MOMENT_CHARS = 200_000  # of a tool call's input and result that is searched; one in three thousand is longer
PASSAGE_CHARS = 1000  # an ordinary reply's length, against which a passage is long or short
_MARK, _UNMARK = "\x01", "\x02"  # around a matched word inside `find_moments`; dropped from the text first
_MARKED = re.compile(f"{_MARK}([^{_UNMARK}]*){_UNMARK}")
_TOKENS = re.compile(r"[^\W_]+")


# How each harness reopens a session by its own id, read from its CLI's --help (December 22, 2026): claude 2.1,
# codex, agy, pi, opencode. A harness not here (copilot, gemini, vscode, aider) was not on the machine to ask.
RESUMES = {
    "antigravity_cli": "agy --conversation",
    "claude_code": "claude --resume",
    "codex_cli": "codex resume",
    "opencode": "opencode --session",
    "pi_agent": "pi --session",
}


def resume_command(conn: sqlite3.Connection, session_row: sqlite3.Row) -> str | None:
    """The shell command that reopens a session in its own harness, from its own folder; None when none is known.

    A sub-agent has none: its harness resumes the session that ran it, not the sub-agent.
    """
    verb, folder = RESUMES.get(str(session_row["harness"])), session_row["workspace_path"]
    if verb is None or not folder:
        return None
    kinds = {
        str(r["kind"])
        for r in conn.execute("SELECT kind FROM session_links WHERE session_id = ?", (session_row["id"],))
    }
    if kinds & set(CONTAINMENT_KINDS):
        return None
    return f"cd {shlex.quote(str(folder))} && {verb} {shlex.quote(str(session_row['sid']))}"


@dataclass
class _SharedAcc:
    id: str
    last_at: str
    files: int = 0
    paths: list[str] = field(default_factory=list)


def fetch_lineage_dict(conn: sqlite3.Connection, session_row: sqlite3.Row) -> dict[str, Any]:
    """Build sparse ``?visible=lineage`` dict."""
    links, sub_parent = [], None
    for lr in conn.execute(
        (
            "SELECT kind, parent_session_id FROM session_links WHERE session_id = ? ORDER BY (CASE WHEN kind = "
            "'subagent' THEN 0 ELSE 1 END), kind"
        ),
        (session_row["id"],),
    ):
        links.append({"kind": lr["kind"], "parent_id": lr["parent_session_id"]})
        if lr["kind"] in CONTAINMENT_KINDS and sub_parent is None:
            sub_parent = lr["parent_session_id"]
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


def _spawn_call(event: sqlite3.Row) -> SpawnCall:
    task = ""
    with contextlib.suppress(ValueError):
        given = json.loads(event["tool_input"] or "null")
        task = str(given.get("description") or "") if isinstance(given, dict) else ""
    return SpawnCall(str(event["id"]), event["external_id"], task_line(task), event["tool_result"] or "")


def _agents_of(conn: sqlite3.Connection, sess_id: str, named: Collection[str]) -> list[SentAgent]:
    """The agents the archive links to a session, and those of ``named`` it has."""
    # Not "IN ()" when none is named: with it in the OR, SQLite reads every session there is.
    or_named = f" OR s.id IN ({','.join('?' * len(named))})" if named else ""
    return [
        SentAgent(str(r["id"]), r["anchor"], r["agent_description"] or "")
        for r in conn.execute(
            "SELECT s.id, s.agent_description, l.anchor FROM sessions s LEFT JOIN session_links l ON l.session_id = "
            f"s.id AND l.kind = 'subagent' WHERE s.parent_id = ? AND s.parent_kind = 'subagent'{or_named}",
            (sess_id, *named),
        )
    ]


def _continued_from(conn: sqlite3.Connection, sess_id: str) -> str | None:
    if not (
        rows := conn.execute(
            "SELECT kind, parent_session_id, parent_external_id FROM session_links WHERE session_id = ?", (sess_id,)
        ).fetchall()
    ):
        return None
    chosen = next((r for r in rows if r["kind"] not in CONTAINMENT_KINDS), rows[0])
    pid = chosen["parent_session_id"]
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
) -> tuple[int, str | None]:
    """The turn an anchor names; for ``around``, also the prompt or reply that says it."""
    if anchor in ("from_start", "from_end"):
        return (0 if anchor == "from_start" else max(0, len(turns) - 1)), None
    if anchor == "at_turn":
        try:
            idx = int(anchor_value)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise ValueError(f"anchor_value must be an integer for anchor=at_turn, got {anchor_value!r}") from exc
        if not 0 <= idx < len(turns):
            raise ValueError(f"at_turn {idx} is out of range (the conversation has turns 0 to {len(turns) - 1})")
        return idx, None
    if anchor == "around":
        if not anchor_value or not (phrase := str(anchor_value).strip()):
            raise ValueError("anchor=around requires a non-empty anchor_value phrase")
        matched = match_units(SearchIndex(conn), sess_id, phrase)
        hit = (
            conn.execute("SELECT turn FROM events WHERE id = ? AND session_id = ?", (matched[0], sess_id)).fetchone()
            if matched
            else None
        )
        if hit is not None and int(hit["turn"]) < len(turns):
            return int(hit["turn"]), str(matched[0])
        if (best := best_passages(conn, [sess_id], phrase).get(sess_id)) is not None:  # not in this order, then
            return best[2], best[0]
        raise ValueError(f"around {phrase!r} not found in conversation: no prompt or reply in it has all these words")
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
    include_thinking: bool = False,
    include_tool_content: bool = False,
    visible: frozenset[str] = frozenset(),
    anchor: str | None = None,
    anchor_value: str | int | None = None,
    window_start: int | None = None,
    window_end: int | None = None,
    agents: Callable[[set[str]], Iterable[SentAgent]] | None = None,
) -> dict[str, Any]:
    """Build the ``GET /api/v1/conversations/{id}`` payload.

    With its content, a call that sent an agent out says which, where the log does (``agent_id``). ``agents`` answers
    the ones there are, given the ids the calls name: by default the archive's.
    """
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
        injected = next(
            (
                line
                for x in (blocks_by_event.get(str(p_row["id"]), []) if p_row is not None and p_text is None else [])
                if x["block_type"] == "meta_text" and (line := injected_line(x["content"]))
            ),
            None,
        )
        stamp = (
            p_row["timestamp"]
            if p_row is not None
            else (r_rows[0]["timestamp"] if r_rows else session_row["started_at"])
        )
        td: dict[str, Any] = {
            "turn": len(all_turns),
            "timestamp": stamp,
            "prompt": p_text,
            **({"injected": injected} if injected else {}),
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
                    **({"continued_from": cont} if (cont := _continued_from(conn, sess_id)) else {}),
                }
            ),
            **({"response_ids": [str(r["id"]) for r in r_rows]} if r_rows else {}),
            **({"tool_call_ids": [str(tc["id"]) for tc in tc_rows]} if tc_rows else {}),
        }
        all_turns.append(td)

    shown_turns, a_event = all_turns, None
    if anchor is not None:
        a_idx, a_event = _resolve_anchor_idx(conn, sess_id, all_turns, anchor, anchor_value)
        shown_turns = all_turns[
            min(len(all_turns), max(0, a_idx + (window_start or 0))) : max(
                -1, min(len(all_turns) - 1, a_idx + (window_end or 0))
            )
            + 1
        ]

    calls = (tc for b in turns_by_ord.values() for tc in b["tool_calls"])
    if include_tool_content and (sent := [_spawn_call(tc) for tc in calls if tc["tool_name"] in SPAWNS]):
        whose = {"harness": session_row["harness"], "sid": session_row["sid"], "account": session_row["owner"]}
        named = set().union(*(agents_named(c, **whose) for c in sent))
        found = agents(named) if agents is not None else _agents_of(conn, sess_id, named)
        started = agents_started(sent, found, **whose)
        for block in (b for t in shown_turns for b in t["narrative"]):
            if (agent := started.get(block.get("tool_call_id"))) is not None:
                block["agent_id"] = agent

    conv_dict: dict[str, Any] = {
        "id": sess_id,
        "title": session_row["title"],
        "workspace": session_row["workspace_path"],
        **project_fields(
            Placed(session_row["project"], session_row["project_by"], session_row["project_at"]),
            str(session_row["canonical_ref"]),
            account=session_row["owner"],
        ),
        **({"owner": session_row["owner"]} if session_row["owner"] is not None else {}),
        # Of a copy that nobody but a server for some projects vouches for: that server, and whose it says it is.
        **(
            {"came_from": {"server": session_row["received"], "device": session_row["source_device"]}}
            if session_row["received"] is not None
            else {}
        ),
        "model": session_row["model"],
        "started_at": session_row["started_at"],
        "tags": tags,
        # Those of them that come with the project, also where the conversation has them by itself.
        "project_tags": sorted(tags_of_project(conn, session_row["owner"], session_row["project"]).intersection(tags)),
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
        "turn_count": len(all_turns),
        "turns": shown_turns,
        **({"anchor_event_id": a_event} if a_event is not None else {}),
        **({"resume": command} if (command := resume_command(conn, session_row)) else {}),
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
        conv_dict.update(fetch_lineage_dict(conn, session_row))
    if show_metrics:
        conv_dict["turn_metrics"] = {
            "cost_basis": econ["cost_basis"] if econ is not None else "responses",
            "rows": [
                _tm_row(r)
                for r in conn.execute("SELECT * FROM turn_metrics WHERE session_id = ? ORDER BY turn", (sess_id,))
            ],
        }
    return {"conversation": conv_dict}


class _Moment(NamedTuple):
    """One thing said or done in a conversation, as a search inside that conversation reads it."""

    event_id: str
    turn: int
    place: int
    kind: str  # prompt | response | thinking | tool_call
    text: str


def _leaves(value: Any, sealed: int = 2) -> Iterator[str]:
    """What a tool call was given or gave back, as text: every scalar in its JSON. ``sealed`` is how deep a string may
    itself be JSON: the stored column is, and a tool often returns a string of it."""
    if isinstance(value, str) and sealed and value.lstrip()[:1] in ("{", "[", '"'):
        with contextlib.suppress(ValueError):
            yield from _leaves(json.loads(value), sealed - 1)
            return
    if isinstance(value, dict | list):
        for inner in value.values() if isinstance(value, dict) else value:
            yield from _leaves(inner, sealed)
    elif value is not None:
        yield str(value)


def _spoken(conn: sqlite3.Connection, ids: Collection[str]) -> list[tuple[str, str, str]]:
    """What the archive's keyword index holds of these conversations: ``(session, event, text)`` a prompt or reply."""
    return [
        (str(r["doc"]), str(r["anchor"]), str(r["text"]))
        for r in conn.execute(
            "SELECT d.doc, u.anchor, u.text FROM searchidx_docs d JOIN searchidx_units u ON u.doc = d.ord "
            "WHERE d.doc IN (SELECT value FROM json_each(?)) ORDER BY u.id",
            (json.dumps(sorted(ids)),),
        )
    ]


def _moments(conn: sqlite3.Connection, sess_id: str) -> list[_Moment]:
    """Everything in a conversation that can hold a word, in reading order."""
    spoken = {eid: text for _, eid, text in _spoken(conn, [sess_id])}
    thinking: dict[str, list[str]] = {}
    for r in conn.execute(
        "SELECT ec.event_id, ec.content FROM events e JOIN event_content ec ON ec.event_id = e.id "
        "WHERE e.session_id = ? AND ec.block_type = 'thinking' ORDER BY ec.event_id, ec.block_index",
        (sess_id,),
    ):
        thinking.setdefault(str(r["event_id"]), []).append(extract_thinking(r["content"]))
    out: list[_Moment] = []
    for ev in conn.execute(
        "SELECT id, kind, turn, seq, tool_input, tool_result FROM events WHERE session_id = ? ORDER BY turn, seq",
        (sess_id,),
    ):
        eid, turn, kind, place = str(ev["id"]), int(ev["turn"]), str(ev["kind"]), reading_place(int(ev["seq"]))
        if eid in thinking:
            thought = reading_place(int(ev["seq"]), thinking=True)
            out.append(_Moment(eid, turn, thought, "thinking", "\n".join(thinking[eid])))
        if eid in spoken:
            out.append(_Moment(eid, turn, place, kind, spoken[eid]))
        if kind == "tool_call":
            said = "\n".join([*_leaves(ev["tool_input"]), *_leaves(ev["tool_result"])])
            out.append(_Moment(eid, turn, place, kind, said[:MOMENT_CHARS]))
    return out


@contextlib.contextmanager
def _searchable(conn: sqlite3.Connection, texts: Iterable[str]) -> Iterator[sqlite3.Connection]:
    """``texts`` in a keyword index of their own, in memory: row ``i`` of ``said`` is the ``i``-th.

    The archive's index answers which conversations hold a word. Asked for a few of them it still reads every match in
    the archive first (seconds, for a word most of them hold), so a page of rows and one conversation are read here,
    by the archive's own tokenizer, at a cost that follows what they say.
    """
    declared = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'searchidx_fts'").fetchone()
    tokenizer = re.search(r"tokenize='([^']*)'", str(declared["sql"]) if declared else "")
    mem = open_staging_index(Path(":memory:"))
    try:
        mem.execute(f"CREATE VIRTUAL TABLE said USING fts5(text, tokenize='{tokenizer[1] if tokenizer else 'porter'}')")
        clean = str.maketrans({_MARK: " ", _UNMARK: " "})
        mem.executemany(
            "INSERT INTO said(rowid, text) VALUES (?, ?)", ((i, t.translate(clean)) for i, t in enumerate(texts))
        )
        yield mem
    finally:
        mem.close()


def find_moments(conn: sqlite3.Connection, sess_id: str, q: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Every moment of one conversation that holds all of ``q``'s terms, and the words there that matched them.

    The archive's index holds prompts and replies only; tool calls and thinking are searched here too. The words are
    as they are written (``leases`` for ``lease*``), a phrase's separated by one space.
    """
    if (match := parse_query(q)) is None:
        return [], []
    moments = _moments(conn, sess_id)
    rows, words = [], set()
    with _searchable(conn, (m.text for m in moments)) as mem:
        for r in mem.execute(
            "SELECT rowid, highlight(said, 0, ?, ?) AS marked FROM said WHERE said MATCH ? ORDER BY rowid",
            (_MARK, _UNMARK, match),
        ):
            m = moments[int(r["rowid"])]
            rows.append(
                {
                    "conversation_id": sess_id,
                    "event_id": m.event_id,
                    "turn_index": m.turn,
                    "kind": m.kind,
                    "ordinal": m.place,
                }
            )
            words.update(" ".join(_TOKENS.findall(w)).lower() for w in _MARKED.findall(r["marked"]))
    return rows, sorted(words)


def best_passages(conn: sqlite3.Connection, ids: Collection[str], q: str) -> dict[str, tuple[str, str, int]]:
    """For each of these conversations, the prompt or reply that best holds all of ``q``'s terms: its event id, a
    marked excerpt and its turn. One that holds them nowhere is left out.

    Best is most of the words for its length (BM25's shape), and depends on that conversation alone: the row, the
    page it is asked for on and the reader all name the same passage.
    """
    if (match := parse_query(q)) is None or not ids:
        return {}
    spoken = _spoken(conn, ids)
    best: dict[str, tuple[float, int]] = {}
    with _searchable(conn, (text for _, _, text in spoken)) as mem:
        for r in mem.execute(
            "SELECT rowid, highlight(said, 0, ?, ?) AS marked FROM said WHERE said MATCH ? ORDER BY rowid",
            (_MARK, _UNMARK, match),
        ):
            sess_id, marks = spoken[r["rowid"]][0], r["marked"].count(_MARK)
            score = marks / (marks + 0.3 + 0.9 * len(r["marked"]) / PASSAGE_CHARS)
            if sess_id not in best or score > best[sess_id][0]:
                best[sess_id] = (score, int(r["rowid"]))
        excerpts = {
            int(r["rowid"]): str(r["excerpt"])
            for r in mem.execute(
                "SELECT rowid, snippet(said, 0, '>>>', '<<<', '...', 64) AS excerpt FROM said WHERE said MATCH ? AND "
                "rowid IN (SELECT value FROM json_each(?))",
                (match, json.dumps([at for _, at in best.values()])),
            )
        }
    turns = event_turns(conn, [spoken[at][1] for _, at in best.values()])
    return {s: (spoken[at][1], excerpts[at], turns[spoken[at][1]]) for s, (_, at) in best.items()}


def event_turns(conn: sqlite3.Connection, event_ids: Collection[str]) -> dict[str, int]:
    """The 0-based turn of each event: its place in the conversation's ``turns``, a preamble's being turn 0."""
    return {
        str(r["id"]): int(r["turn"])
        for r in conn.execute(
            "SELECT id, turn FROM events WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(event_ids)),)
        )
    }


def told_of(conn: sqlite3.Connection, event_ids: Collection[str]) -> dict[str, dict[str, str]]:
    """Of each event when it was, ``said_at``, and of a prompt also the last thing that was replied to it, ``reply``,
    on one line."""
    told = {}
    for event in conn.execute(
        "SELECT id, session_id, turn, kind, timestamp FROM events WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(event_ids)),),
    ).fetchall():
        said = {"said_at": str(event["timestamp"])}
        if event["kind"] == "prompt":
            reply = conn.execute(
                "SELECT c.content FROM events e JOIN event_content c ON c.event_id = e.id AND c.block_type = 'text' "
                "WHERE e.session_id = ? AND e.turn = ? AND e.kind = 'response' "
                "ORDER BY e.seq DESC, c.block_index DESC LIMIT 1",
                (event["session_id"], event["turn"]),
            ).fetchone()
            if reply is not None and (line := " ".join(extract_text(reply["content"]).split())):
                said["reply"] = cut_line(line)
        told[str(event["id"])] = said
    return told


def build_event_detail(conn: sqlite3.Connection, event_row: sqlite3.Row, *, neighbors: bool = False) -> dict[str, Any]:
    """Build the ``GET /api/v1/events/{id}`` payload."""
    eid, sess_id, kind = str(event_row["id"]), str(event_row["session_id"]), str(event_row["kind"])
    sess = conn.execute(
        "SELECT id, started_at, workspace_path, project, model FROM sessions WHERE id = ?", (sess_id,)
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
                    "project": sess["project"],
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
    conn: sqlite3.Connection,
    session_row: sqlite3.Row,
    *,
    name: str | None = None,
    wrote: bool = False,
) -> dict[str, Any]:
    """Build the ``GET /api/v1/conversations/{id}/files`` payload.

    With ``name`` it is about the files that means (:func:`siftd.index._files.files_sql`), and each of them carries the
    calls that touched it, for a reader to go to.
    """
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
    named, named_params = files_sql(name, wrote=wrote) if name else ("1", ())
    file_rows = conn.execute(
        (
            "SELECT path, basename, reads, edits, writes, turns_json, first_at, last_at FROM session_files WHERE "
            f"session_id = ? AND {named} ORDER BY path"
        ),
        (sess_id, *named_params),
    ).fetchall()
    paths = [str(f["path"]) for f in file_rows]
    calls = calls_on(conn, session_row, paths, wrote=wrote) if name else {}
    others: Counter[str] = Counter()
    shared: list[dict[str, Any]] = []
    if file_rows:
        agg: dict[str, _SharedAcc] = {}
        for row in conn.execute(
            (
                "SELECT session_id, path, last_at FROM session_files WHERE path IN (SELECT value FROM json_each(?)) "
                "AND session_id != ? ORDER BY session_id, path"
            ),
            (json.dumps(paths), sess_id),
        ):
            oid = str(row["session_id"])
            others[str(row["path"])] += 1
            acc = agg.setdefault(oid, _SharedAcc(oid, str(row["last_at"])))
            acc.files += 1
            if len(acc.paths) < SHARED_PATHS:
                acc.paths.append(str(row["path"]))
            acc.last_at = max(acc.last_at, str(row["last_at"]))
        ranked = sorted(agg.values(), key=lambda x: x.id)
        ranked.sort(key=lambda x: x.last_at, reverse=True)
        ranked.sort(key=lambda x: x.files, reverse=True)
        shared = [{"id": x.id, "files": x.files, "paths": x.paths, "last_at": x.last_at} for x in ranked[:SHARED_MAX]]
    files = [
        {
            "path": f["path"],
            "basename": f["basename"],
            "ops": {"r": int(f["reads"]), "e": int(f["edits"]), "w": int(f["writes"])},
            "turns": json.loads(f["turns_json"]),
            "first_at": f["first_at"],
            "last_at": f["last_at"],
            "others": others[str(f["path"])],
            **({"calls": calls[f["path"]]} if name else {}),
        }
        for f in file_rows
    ]
    return {
        "id": sess_id,
        "files": files,
        "shared": shared,
        "shared_status": "ready",
        "coverage": {"harness": harness, "recorded": True, "note": None},
    }
