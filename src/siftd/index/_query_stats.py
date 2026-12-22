"""Aggregate read queries: stats, economy, tags, workspaces, and workspace detail."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from harnesslog.decoders import HARNESSES

from siftd.index._db import owner_sql, owns_sql
from siftd.index._rules import AUTO_TAG_VOCABULARY, parse_date_bound, parse_model_name
from siftd.pricing import PricingTable, compute_cost, load_pricing_reference

_DOW_LABELS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_HARNESS_META = {h.name: h.info for h in HARNESSES}


# The session columns the economy totals, in the order it names them.
_TOKEN_COLUMNS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
_COST_COLUMNS = (
    "cost",
    "cost_uncached_input",
    "cost_cache_read",
    "cost_cache_write",
    "cost_output",
    "cache_dividend",
)
# Token splits only some harnesses report, and the name each goes by in ``detail_tokens_present``.
_DETAIL_FLAGS = {
    "reasoning_tokens": "reasoning",
    "cache_write_5m": "cache_write_5m",
    "cache_write_1h": "cache_write_1h",
}


def _pct(part: float, whole: float) -> float:
    return round(part / whole * 100.0, 2) if whole else 0.0


def _dollars(val: float | None) -> float | None:
    return None if val is None else round(val, 6)


def _sum_opt(values: list[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return _dollars(sum(present)) if present else None


@dataclass
class _ModelStats:
    model: str
    sessions: int = 0
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    output_tokens: int = 0
    priced_input_tokens: int = 0
    priced_output_tokens: int = 0
    costs: list[float | None] = field(default_factory=lambda: [None] * 6)

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "conversations": self.sessions,
            "input_tokens": self.input_tokens,
            "uncached_input_tokens": max(0, self.input_tokens - self.cache_read_tokens - self.cache_creation_tokens),
            "cache_read_tokens": self.cache_read_tokens,
            "cache_creation_tokens": self.cache_creation_tokens,
            "output_tokens": self.output_tokens,
            "cost": _dollars(self.costs[0]),
            "cost_uncached_input": _dollars(self.costs[1]),
            "cost_cache_read": _dollars(self.costs[2]),
            "cost_cache_write": _dollars(self.costs[3]),
            "cost_output": _dollars(self.costs[4]),
            "cache_dividend": _dollars(self.costs[5]),
            "priced_input_tokens": self.priced_input_tokens,
            "priced_output_tokens": self.priced_output_tokens,
            "priced_token_pct": _pct(
                self.priced_input_tokens + self.priced_output_tokens, self.input_tokens + self.output_tokens
            ),
        }


def _scope_clauses(
    owner: str | None, workspace_id: str | None, model: str | None, *, exists_model: bool = False
) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    # A workspace's sessions are few, so each is asked whose it is.
    if (own := (owns_sql if workspace_id else owner_sql)("s.id", owner))[0]:
        clauses.append(own[0])
        params.extend(own[1])
    if workspace_id:
        clauses.append("s.workspace_id = ?")
        params.append(workspace_id)
    if model is not None:
        clauses.append(
            "EXISTS (SELECT 1 FROM session_model_usage m WHERE m.session_id = s.id AND m.model = ?)"
            if exists_model
            else "m.model = ?"
        )
        params.append(model)
    return clauses, params


def _in_scope(
    session_col: str, owner: str | None, workspace_id: str | None, model: str | None
) -> tuple[str, tuple[Any, ...]]:
    """``_scope_clauses`` as one `` WHERE`` over a table that only names its session."""
    if workspace_id is None and model is None:
        clause, params = owner_sql(session_col, owner)
        return (f" WHERE {clause}" if clause else ""), params
    clauses, listed = _scope_clauses(owner, workspace_id, model, exists_model=True)
    return f" WHERE {session_col} IN (SELECT s.id FROM sessions s WHERE {' AND '.join(clauses)})", tuple(listed)


@dataclass
class _Spend:
    tokens: int = 0
    cost: float | None = None

    def add(self, tokens: int, cost: float | None) -> None:
        self.tokens += tokens
        if cost is not None:
            self.cost = (self.cost or 0.0) + cost

    def under(self, label: str) -> dict[str, Any]:
        return {"label": label, "tokens": self.tokens, "cost": _dollars(self.cost)}


def _usage_distributions(
    conn: sqlite3.Connection, *, owner: str | None = None, workspace_id: str | None = None, model: str | None = None
) -> dict[str, list[dict[str, Any]]]:
    """Tokens and cost by day, hour of day and day of week, all three from one reading by the hour."""
    clauses, params = _scope_clauses(owner, workspace_id, model)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    days: dict[date, _Spend] = {}
    hours, dows = [_Spend() for _ in range(24)], [_Spend() for _ in range(7)]
    for started, tokens, cost in conn.execute(
        (
            "SELECT substr(s.started_at, 1, 13), SUM(m.input_tokens + m.output_tokens), SUM(m.cost) FROM "
            f"session_model_usage m JOIN sessions s ON s.id = m.session_id{where} GROUP BY 1"
        ),
        params,
    ):
        day = date.fromisoformat(started[:10])
        for spend in (days.setdefault(day, _Spend()), hours[int(started[11:13])], dows[day.weekday()]):
            spend.add(int(tokens), cost)
    span = [min(days) + timedelta(days=i) for i in range((max(days) - min(days)).days + 1)] if days else []
    return {
        "by_day": [days.get(day, _Spend()).under(day.isoformat()) for day in span],
        "by_hour": [spend.under(f"{hour:02d}") for hour, spend in enumerate(hours)],
        "by_dow": [spend.under(label) for label, spend in zip(_DOW_LABELS, dows, strict=True)],
    }


def build_stats(conn: sqlite3.Connection, index_path: Path, *, owner: str | None = None) -> dict[str, Any]:
    """Build ``GET /api/v1/stats`` payload."""
    own_c, own_p = owner_sql("s.id", owner)
    own_e, own_ep = owner_sql("session_id", owner)
    where_s, where_sid = (f" WHERE {own_c}" if own_c else ""), (f" WHERE {own_e}" if own_e else "")
    agg = conn.execute(
        (
            "SELECT COUNT(*) AS convs, COALESCE(SUM(s.prompts), 0) AS prompts, COALESCE(SUM(s.responses), 0) AS "
            "responses, COALESCE(SUM(s.tool_calls), 0) AS tool_calls, COUNT(DISTINCT s.harness) AS harnesses, "
            "COUNT(DISTINCT s.workspace_id) AS workspaces, COUNT(DISTINCT w.name) AS projects, "
            "COUNT(DISTINCT s.source_ref) AS sources, MIN(s.started_at) AS min_at, MAX(s.started_at) AS max_at "
            f"FROM sessions s LEFT JOIN workspaces w ON w.id = s.workspace_id{where_s}"
        ),
        own_p,
    ).fetchone()
    models = [
        str(r["model"])
        for r in conn.execute(f"SELECT DISTINCT model FROM session_model_usage{where_sid} ORDER BY model", own_ep)
        if r["model"] and r["model"] != "unknown"
    ]
    h_rows = conn.execute(
        (
            "SELECT s.harness AS name, MAX(s.harness_source) AS source, COUNT(*) AS convs, SUM(s.responses) AS "
            f"responses FROM sessions s{where_s} GROUP BY s.harness ORDER BY convs DESC, s.harness"
        ),
        own_p,
    ).fetchall()
    # Nearly every response has token counts, so count the few that have none: idx_events_untokened holds just those.
    untokened = {
        r["harness"]: int(r["n"])
        for r in conn.execute(
            (
                "SELECT s.harness, SUM(u.n) AS n FROM (SELECT session_id, COUNT(*) AS n FROM events WHERE kind = "
                "'response' AND input_tokens IS NULL AND output_tokens IS NULL GROUP BY session_id) u JOIN sessions s "
                f"ON s.id = u.session_id{where_s} GROUP BY s.harness"
            ),
            own_p,
        )
    }
    coverage = sorted(
        ((r["name"], n, n - untokened.get(r["name"], 0)) for r in h_rows if (n := int(r["responses"]))),
        key=lambda c: (-c[1], c[0]),
    )
    tot_resp, tot_wtok = sum(c[1] for c in coverage), sum(c[2] for c in coverage)
    meta_built = conn.execute("SELECT value FROM index_meta WHERE key = 'built_at'").fetchone()
    return {
        "db_path": str(index_path),
        "db_size_bytes": index_path.stat().st_size if index_path.is_file() else 0,
        "counts": {
            "conversations": int(agg["convs"]),
            "prompts": int(agg["prompts"]),
            "responses": int(agg["responses"]),
            "tool_calls": int(agg["tool_calls"]),
            "harnesses": int(agg["harnesses"]),
            "workspaces": int(agg["workspaces"]),
            # Folders and worktrees of one project count once; a conversation whose log names no folder is in none.
            "projects": int(agg["projects"]),
            "tools": int(
                conn.execute(f"SELECT COUNT(DISTINCT tool_name) FROM session_tools{where_sid}", own_ep).fetchone()[0]
            ),
            "models": len(models),
            "ingested_files": int(agg["sources"]),
        },
        "harnesses": [
            {
                "name": r["name"],
                "source": r["source"],
                "log_format": _HARNESS_META[r["name"]].log_format if r["name"] in _HARNESS_META else None,
            }
            for r in h_rows
        ],
        "harness_counts": [{"name": r["name"], "conversation_count": int(r["convs"])} for r in h_rows],
        "top_workspaces": [
            {"path": r["path"], "conversation_count": int(r["convs"]), "last_activity": r["last_activity"]}
            for r in conn.execute(
                (
                    "SELECT s.workspace_path AS path, COUNT(*) AS convs, MAX(s.started_at) AS last_activity FROM "
                    f"sessions s WHERE s.workspace_path IS NOT NULL{f' AND {own_c}' if own_c else ''} GROUP BY "
                    "s.workspace_path ORDER BY convs DESC, last_activity DESC, path LIMIT 10"
                ),
                own_p,
            )
        ],
        "top_projects": [
            {"name": r["name"], "conversation_count": int(r["convs"]), "last_activity": r["last_activity"]}
            for r in conn.execute(
                (
                    "SELECT w.name, COUNT(*) AS convs, MAX(s.started_at) AS last_activity FROM sessions s JOIN "
                    f"workspaces w ON w.id = s.workspace_id{where_s} GROUP BY w.name ORDER BY convs DESC, "
                    "last_activity DESC, w.name LIMIT 10"
                ),
                own_p,
            )
        ],
        "models": models,
        "top_tools": [
            {"name": r["name"], "usage_count": int(r["uses"])}
            for r in conn.execute(
                (
                    f"SELECT tool_name AS name, SUM(call_count) AS uses FROM session_tools{where_sid} GROUP BY "
                    "tool_name ORDER BY uses DESC, tool_name LIMIT 10"
                ),
                own_ep,
            )
        ],
        "top_tags": [
            {"name": r["name"], "count": int(r["cnt"])}
            for r in conn.execute(
                (
                    f"SELECT tag AS name, COUNT(DISTINCT session_id) AS cnt FROM session_tags{where_sid} GROUP BY tag "
                    "ORDER BY cnt DESC, tag LIMIT 5"
                ),
                own_ep,
            )
        ],
        "token_coverage": {
            "responses": tot_resp,
            "with_tokens": tot_wtok,
            "pct_with_tokens": _pct(tot_wtok, tot_resp),
            "by_harness": [
                {"name": name, "responses": n, "with_tokens": told, "pct_with_tokens": _pct(told, n)}
                for name, n, told in coverage
            ],
        },
        "activity_window": [agg["min_at"], agg["max_at"]],
        "last_ingest_at": str(meta_built["value"]) if (meta_built is not None and agg["convs"]) else agg["max_at"],
    }


def build_stats_economy(
    conn: sqlite3.Connection, *, owner: str | None = None, model: str | None = None, workspace_id: str | None = None
) -> dict[str, Any]:
    """Build ``GET /api/v1/stats/economy`` payload."""
    clauses, params = _scope_clauses(owner, workspace_id, model, exists_model=True)
    where_s = f" WHERE {' AND '.join(clauses)}" if clauses else ""

    def detail(col: str) -> str:
        """A split some harnesses report: its tokens, over the sessions that have any or whose log names it."""
        counted = f"s.{col} > 0 OR instr(',' || d.value || ',', ',{_DETAIL_FLAGS[col]},') > 0"
        return f"SUM(s.{col}) FILTER (WHERE {counted}) AS {col}, COUNT(*) FILTER (WHERE {counted}) AS {col}_sessions"

    totals = conn.execute(
        (
            "SELECT COUNT(*) AS conversations, "
            + ", ".join(f"COALESCE(SUM(s.{c}), 0) AS {c}" for c in _TOKEN_COLUMNS)
            + ", "
            + ", ".join(f"SUM(e.{c}) AS {c}" for c in _COST_COLUMNS)
            + ", COUNT(*) FILTER (WHERE s.total_tokens > 0) AS with_tokens, COUNT(*) FILTER (WHERE e.cost > 0) AS "
            "with_cost, COUNT(*) FILTER (WHERE s.total_tokens > 0 AND e.cost IS NULL) AS without_cost, "
            + ", ".join(detail(c) for c in _DETAIL_FLAGS)
            + " FROM sessions s LEFT JOIN session_economy e ON e.session_id = s.id LEFT JOIN session_attributes d ON "
            f"d.session_id = s.id AND d.key = 'detail_tokens_present' AND d.scope = 'internal'{where_s}"
        ),
        params,
    ).fetchone()

    # A row's input holds its cache tokens, so a cost is linear in the counts and rows that share a price are priced as
    # one: whole tokens are summed, not thousands of rounded dollars.
    pricing = PricingTable(load_pricing_reference())
    mu_clauses, mu_params = ([*clauses, "m.model = ?"], [*params, model]) if model is not None else (clauses, params)
    mu_where = f" WHERE {' AND '.join(mu_clauses)}" if mu_clauses else ""
    by_model_acc: dict[str, _ModelStats] = {}
    for mr in conn.execute(
        (
            "SELECT m.model, m.provider, s.harness_source, m.cost IS NOT NULL AS priced, COUNT(*) AS sessions, "
            "SUM(m.input_tokens) AS input_tokens, SUM(m.output_tokens) AS output_tokens, SUM(m.cache_read_tokens) AS "
            "cache_read_tokens, SUM(m.cache_write_tokens) AS cache_write_tokens, SUM(m.cost) AS cost FROM "
            f"session_model_usage m JOIN sessions s ON s.id = m.session_id{mu_where} GROUP BY 1, 2, 3, 4 ORDER BY 1, "
            "2, 3, 4"
        ),
        mu_params,
    ):
        st = by_model_acc.setdefault(mname := str(mr["model"]), _ModelStats(mname))
        m_in, m_out, m_cr, m_cc = (
            int(mr[c]) for c in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
        )
        st.sessions += int(mr["sessions"])
        st.input_tokens += m_in
        st.output_tokens += m_out
        st.cache_read_tokens += m_cr
        st.cache_creation_tokens += m_cc
        if mr["priced"]:
            st.priced_input_tokens += m_in
            st.priced_output_tokens += m_out
            canon, creator = parse_model_name(mname)
            cb = compute_cost(
                pricing.resolve(canon, provider=mr["provider"], harness_source=mr["harness_source"], creator=creator),
                input_tokens=m_in,
                output_tokens=m_out,
                cache_read_tokens=m_cr,
                cache_creation_tokens=m_cc,
                inclusive_input=True,
            )
            for idx, val in enumerate(
                (float(mr["cost"]), cb.uncached_input, cb.cache_read, cb.cache_creation, cb.output, cb.cache_dividend)
            ):
                if val is not None:
                    st.costs[idx] = (st.costs[idx] or 0.0) + val

    sorted_models = sorted(by_model_acc.values(), key=lambda x: (-(x.input_tokens + x.output_tokens), x.model))
    if model is None:
        tot_in, tot_out, tot_cr, tot_cc = (int(totals[c]) for c in _TOKEN_COLUMNS)
        tot_costs = [_dollars(totals[c]) for c in _COST_COLUMNS]
    else:
        tot_in, tot_out, tot_cr, tot_cc = (
            sum(getattr(m, k) for m in sorted_models)
            for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens")
        )
        tot_costs = [_sum_opt([m.costs[i] for m in sorted_models]) for i in range(6)]
    priced_in, priced_out = (
        sum(m.priced_input_tokens for m in sorted_models),
        sum(m.priced_output_tokens for m in sorted_models),
    )
    in_scope, scoped = _in_scope("session_id", owner, workspace_id, model)
    by_tool = [
        {
            "tool": r["tool"],
            "calls": int(r["calls"]),
            "errors": int(r["errors"]),
            "error_pct": _pct(int(r["errors"]), int(r["calls"])),
        }
        for r in conn.execute(
            (
                "SELECT tool_name AS tool, SUM(call_count) AS calls, SUM(error_count) AS errors FROM "
                f"session_tools{in_scope} GROUP BY tool_name ORDER BY calls DESC, tool_name"
            ),
            scoped,
        )
    ]
    tool_tags_out = [
        {"tag": r["tag"], "calls": int(r["calls"])}
        for r in conn.execute(
            (
                f"SELECT tag, SUM(call_count) AS calls FROM session_tool_tags{in_scope} GROUP BY tag ORDER BY calls "
                "DESC, tag"
            ),
            scoped,
        )
    ]
    total_calls, total_errors = sum(int(t["calls"]) for t in by_tool), sum(int(t["errors"]) for t in by_tool)
    return {
        "scope": {"model": model, "workspace_id": workspace_id},
        "conversations": int(totals["conversations"]),
        "tokens": {
            "input": tot_in,
            "uncached_input": max(0, tot_in - tot_cr - tot_cc),
            "cache_read": tot_cr,
            "cache_creation": tot_cc,
            "output": tot_out,
        },
        "cache": {"hit_pct": _pct(tot_cr, tot_in), "has_cache": tot_in > 0 and (tot_cr + tot_cc) > 0},
        "detail_tokens": {
            name: {"tokens": int(totals[col]), "conversations": int(totals[f"{col}_sessions"])}
            if totals[f"{col}_sessions"]
            else None
            for name, col in (
                ("reasoning", "reasoning_tokens"),
                ("cache_creation_5m", "cache_write_5m"),
                ("cache_creation_1h", "cache_write_1h"),
            )
        },
        "cost": {
            "total": tot_costs[0],
            "uncached_input": tot_costs[1],
            "cache_read": tot_costs[2],
            "cache_write": tot_costs[3],
            "output": tot_costs[4],
            "cache_dividend": tot_costs[5],
            "priced_input_tokens": priced_in,
            "priced_output_tokens": priced_out,
            "priced_token_pct": _pct(priced_in + priced_out, tot_in + tot_out),
        },
        "cost_coverage": {
            "total_with_tokens": int(totals["with_tokens"]),
            "with_positive_cost": int(totals["with_cost"]),
            "with_null_cost": int(totals["without_cost"]),
            "pct_covered": _pct(int(totals["with_cost"]), int(totals["with_tokens"])),
        },
        "by_model": [m.to_dict() for m in sorted_models],
        "tool_calls": {
            "calls": total_calls,
            "errors": total_errors,
            "error_pct": _pct(total_errors, total_calls),
            "by_tool": by_tool,
        },
        "tool_tags": tool_tags_out,
        "distributions": _usage_distributions(conn, owner=owner, workspace_id=workspace_id, model=model),
    }


def _tag_row(name: str, created_at: str, convs: int = 0) -> dict[str, Any]:
    return {
        "name": name,
        "description": None,
        "created_at": created_at,
        "conversation_count": convs,
        "workspace_count": 0,
        "tool_call_count": 0,
        "exchange_count": 0,
        "prompt_count": 0,
        "response_count": 0,
        "block_count": 0,
        "pinned": False,
        "auto": name in AUTO_TAG_VOCABULARY,
        "activity": None,
    }


def build_tags_list(
    conn: sqlite3.Connection,
    *,
    owner: str | None = None,
    since: str | None = None,
    before: str | None = None,
    visible: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Build ``GET /api/v1/tags`` payload (supporting ``?visible=activity``)."""
    clauses, params = [], []
    own_c, own_p = owner_sql("s.id", owner)
    if own_c:
        clauses.append(own_c)
        params.extend(own_p)
    for op, bound in ((">=", parse_date_bound(since)), ("<", parse_date_bound(before))):
        if bound:
            clauses.append(f"s.started_at {op} ?")
            params.append(bound)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    tags_map = {
        str(r["name"]): _tag_row(str(r["name"]), str(r["created_at"]), int(r["convs"]))
        for r in conn.execute(
            (
                "SELECT st.tag AS name, COUNT(DISTINCT st.session_id) AS convs, MIN(st.applied_at) AS created_at "
                f"FROM session_tags st JOIN sessions s ON s.id = st.session_id{where} GROUP BY st.tag"
            ),
            params,
        )
    }
    for r in conn.execute(
        (
            "SELECT stt.tag AS name, SUM(stt.call_count) AS calls, MIN(s.started_at) AS created_at FROM "
            f"session_tool_tags stt JOIN sessions s ON s.id = stt.session_id{where} GROUP BY stt.tag"
        ),
        params,
    ):
        tags_map.setdefault(str(r["name"]), _tag_row(str(r["name"]), str(r["created_at"])))["tool_call_count"] = int(
            r["calls"]
        )
    if "activity" in visible and tags_map:
        has_c, has_p = owns_sql("s.id", owner)
        if ref := conn.execute(
            f"SELECT MAX(s.started_at) FROM sessions s{f' WHERE {has_c}' if has_c else ''}", has_p
        ).fetchone()[0]:
            series: dict[str, list[int]] = {}
            # From the sessions of those twelve weeks (everyone's, each asked whose it is) to their tags, not from every
            # tag to its session.
            for ar in conn.execute(
                (
                    "WITH recent AS (SELECT s.id, CAST((julianday(?) - julianday(s.started_at)) / 7 AS INTEGER) AS "
                    "weeks_ago FROM sessions s WHERE s.started_at >= date(?, '-85 days') AND julianday(?) - "
                    f"julianday(s.started_at) < 84{f' AND {has_c}' if has_c else ''}) SELECT name, weeks_ago, COUNT(*) "
                    "AS n FROM (SELECT t.tag AS name, r.id, r.weeks_ago FROM recent r CROSS JOIN session_tool_tags t "
                    "ON t.session_id = r.id UNION SELECT t.tag, r.id, r.weeks_ago FROM recent r CROSS JOIN "
                    "session_tags t ON t.session_id = r.id) GROUP BY name, weeks_ago"
                ),
                (ref, ref, ref, *has_p),
            ):
                if 0 <= int(ar["weeks_ago"]) < 12:
                    series.setdefault(str(ar["name"]), [0] * 12)[11 - int(ar["weeks_ago"])] = int(ar["n"])
            for name, entry in tags_map.items():
                entry["activity"] = series.get(name)
    return {"tags": [tags_map[k] for k in sorted(tags_map)]}


def build_workspaces_list(conn: sqlite3.Connection, *, owner: str | None = None, n: int = 10000) -> dict[str, Any]:
    own_c, own_p = owner_sql("s.id", owner)
    join_sql = (
        f"JOIN sessions s ON s.workspace_id = w.id WHERE {own_c}"
        if own_c
        else "LEFT JOIN sessions s ON s.workspace_id = w.id"
    )
    return {
        "workspaces": [
            {
                "id": r["id"],
                "path": r["path"],
                "project": r["name"],
                "git_remote": r["git_remote"],
                "conversations": int(r["convs"]),
                "last_activity": r["last_activity"],
            }
            for r in conn.execute(
                (
                    "SELECT w.id, w.path, w.name, w.git_remote, COUNT(s.id) AS convs, MAX(s.started_at) AS "
                    f"last_activity FROM workspaces w {join_sql} GROUP BY w.id ORDER BY convs DESC, last_activity "
                    f"DESC, w.path{f' LIMIT {int(n)}' if n > 0 else ''}"
                ),
                own_p,
            )
        ]
    }


def build_workspace_detail(
    conn: sqlite3.Connection,
    workspace_id: str,
    *,
    owner: str | None = None,
    recent_loader: Callable[[sqlite3.Connection, str, str | None], list[dict[str, Any]]],
) -> dict[str, Any] | None:
    if (
        ws := conn.execute("SELECT id, path, name, git_remote FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
    ) is None:
        return None
    own_c, own_p = owns_sql("s.id", owner)
    own_and = f" AND {own_c}" if own_c else ""
    sessions_count = int(
        conn.execute(
            f"SELECT COUNT(*) FROM sessions s WHERE s.workspace_id = ?{own_and}", (workspace_id, *own_p)
        ).fetchone()[0]
    )
    if owner is not None and sessions_count == 0:
        return None
    m_rows = conn.execute(
        (
            "SELECT m.model AS name, COUNT(DISTINCT m.session_id) AS convs, COALESCE(SUM(m.input_tokens), 0) AS inp, "
            "COALESCE(SUM(m.output_tokens), 0) AS out, SUM(m.cost) AS cost FROM session_model_usage m JOIN sessions "
            f"s ON s.id = m.session_id WHERE s.workspace_id = ?{own_and} GROUP BY m.model ORDER BY (inp + out) DESC, "
            "m.model"
        ),
        (workspace_id, *own_p),
    ).fetchall()
    return {
        "id": ws["id"],
        "path": ws["path"],
        "project": ws["name"],
        "git_remote": ws["git_remote"],
        "sessions": sessions_count,
        "input_tokens": sum(int(r["inp"]) for r in m_rows),
        "output_tokens": sum(int(r["out"]) for r in m_rows),
        "cost": _sum_opt([float(r["cost"]) if r["cost"] is not None else None for r in m_rows]),
        "model_mix": [
            {
                "name": r["name"],
                "conversations": int(r["convs"]),
                "input_tokens": int(r["inp"]),
                "output_tokens": int(r["out"]),
                "cost": _dollars(r["cost"]),
            }
            for r in m_rows
        ],
        "recent": recent_loader(conn, workspace_id, owner),
        "cadence": _usage_distributions(conn, owner=owner, workspace_id=workspace_id)["by_day"],
        "tags": [
            {"name": r["name"], "count": int(r["cnt"])}
            for r in conn.execute(
                (
                    "SELECT st.tag AS name, COUNT(DISTINCT st.session_id) AS cnt FROM session_tags st JOIN sessions "
                    f"s ON s.id = st.session_id WHERE s.workspace_id = ?{own_and} GROUP BY st.tag ORDER BY cnt DESC, "
                    "st.tag LIMIT 12"
                ),
                (workspace_id, *own_p),
            )
        ],
    }
