"""Pure folds over decoded ``harnesslog.tree.Conversation`` trees."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ftsvec import Chunk, Unit, window
from harnesslog import SessionKey
from harnesslog.tree import (
    BILLED_MODEL_ATTRIBUTE,
    CONTAINMENT_KINDS,
    SESSION_COVERED_RESPONSE_ATTRIBUTE,
    UNALLOCATED_MODEL_USAGE_ATTRIBUTE,
    UNALLOCATED_SESSION_USAGE_ATTRIBUTE,
    ContentBlock,
    Conversation,
    Prompt,
    Response,
    SessionModelUsage,
)

from siftd.ids import canonical_sid, event_id, normalize_workspace_path, session_id, session_ref, workspace_id
from siftd.index._rules import (
    DERIVATIVE_TAG,
    FILE_TOOLS,
    OPENING_CHARS,
    OPENING_WINDOW,
    SHELL_TOOL,
    canonical_tool_name,
    cut_line,
    dump_json,
    extract_file_path,
    extract_text,
    format_utc_z,
    is_derivative_tool_call,
    normalize_external_id,
    parse_model_name,
    person_opening,
    safe_instant,
    safe_utc_z,
    shell_tag_for_call,
)
from siftd.pricing import CostBreakdown, PricingTable, compute_cost, uncached_input_tokens

_EVENT_DEFAULTS: dict[str, Any] = {
    "parent_event_id": None, "external_id": None, "capture_ref": None, "model": None, "provider": None,
    "input_tokens": None, "output_tokens": None, "cache_read": None, "cache_creation": None,
    "tool_name": None, "raw_tool_name": None, "tool_status": None, "tool_input": None, "tool_result": None,
    "tool_tags_json": "[]", "legacy_id": None,
}
_DETAIL_KEYS = (
    ("cache_creation_ephemeral_5m_input_tokens", "cache_write_5m"),
    ("cache_creation_ephemeral_1h_input_tokens", "cache_write_1h"),
    ("reasoning_output_tokens", "reasoning"),
)


@dataclass(frozen=True)
class FoldedSession:
    """Pure, deterministic derived projection of one conversation ready for index insertion."""

    session_id: str
    canonical_ref: str
    catalog: dict[str, Any]
    economy: dict[str, Any]
    model_usage: tuple[dict[str, Any], ...]
    tools: tuple[dict[str, Any], ...]
    tool_tags: tuple[dict[str, Any], ...]
    files: tuple[dict[str, Any], ...]
    turn_metrics: tuple[dict[str, Any], ...]
    events: tuple[dict[str, Any], ...]
    event_content: tuple[dict[str, Any], ...]
    links: tuple[dict[str, Any], ...]
    derived_tags: tuple[str, ...]
    search_units: tuple[Unit, ...]
    search_chunks: tuple[Chunk, ...]
    attributes: tuple[dict[str, Any], ...] = ()
    workspace: dict[str, Any] | None = None


@dataclass
class _ModelAcc:
    session_id: str
    model: str
    provider: str | None
    responses: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_acc: list[float | None] = field(default_factory=lambda: [None] * 6)


@dataclass
class _FileAcc:
    session_id: str
    path: str
    basename: str
    first_at: str
    last_at: str
    reads: int = 0
    edits: int = 0
    writes: int = 0
    turns: set[int] = field(default_factory=set)


def _attr_int(attrs: dict[str, str], key: str) -> int | None:
    try:
        return max(0, int(attrs[key])) if key in attrs else None
    except (ValueError, TypeError):
        return None


def _mint_event_id(canon_ref: str, kind: str, ext_id: str | None, cap_ref: str | None, idx: int, seen: set[tuple[str, str]]) -> str:
    key = (f"native:{ext_id}#{idx}" if (kind, f"native:{ext_id}") in seen else f"native:{ext_id}") if ext_id else (f"cap:{cap_ref}#{idx}" if cap_ref else f"seq:{idx}")
    seen.add((kind, key))
    return event_id(canon_ref, kind, key)


def _event_row(eid: str, sess_id: str, kind: str, turn: int, seq: int, ts: str, **extra: Any) -> dict[str, Any]:
    return {**_EVENT_DEFAULTS, "id": eid, "session_id": sess_id, "kind": kind, "turn": turn, "seq": seq, "timestamp": ts, **extra}


def _add_cost(acc: list[float | None], cb: CostBreakdown) -> None:
    if cb.total is None:
        return
    for i, val in enumerate((cb.total, cb.uncached_input, cb.cache_read, cb.cache_creation, cb.output, cb.cache_dividend)):
        if val is not None:
            acc[i] = (acc[i] or 0.0) + val


def _round_dollars(val: float | None) -> float | None:
    return None if val is None else round(val, 6)


def _span_times(start_ts: str | None, later: list[str | None]) -> tuple[str, str | None, int | None]:
    stamps: list[tuple[datetime, str]] = [(inst, format_utc_z(inst) or raw) for raw in later if raw and (inst := safe_instant(raw)) is not None]
    first = safe_instant(start_ts)
    first_wire = format_utc_z(first) if first is not None else None
    if first is None and stamps:
        first, first_wire = min(stamps, key=lambda p: p[0])
    if first is None or first_wire is None:
        return "1970-01-01T00:00:00Z", None, None
    if not stamps:
        return first_wire, None, None
    last, last_wire = max(stamps, key=lambda p: p[0])
    if last < first:
        last, last_wire = first, first_wire
    return first_wire, last_wire, max(0, round((last - first).total_seconds() * 1000))


def _record_tc_attrs(attrs_out: list[dict[str, Any]], sess_id: str, tc_eid: str, tc_attrs: dict[str, str]) -> None:
    scope = f"event:{tc_eid}"
    for ak, av in sorted(tc_attrs.items()):
        if isinstance(av, str):
            val = (format_utc_z(av) or av) if (ak == "completed_at" and safe_utc_z(av)) else av
            attrs_out.append({"session_id": sess_id, "key": ak, "value": val, "scope": scope})


def _compute_opening(prompts: list[Prompt]) -> str:
    for prompt in prompts:
        for block in prompt.content:
            if block.block_type == "text" and (raw := extract_text(block.content)) and raw.strip():
                cleaned = person_opening(raw[:OPENING_WINDOW])
                return cut_line(cleaned, OPENING_CHARS) if cleaned else ""
    return ""


def _fold_lineage(conv: Conversation, *, sess_id: str, harness: str, path_key: SessionKey | None) -> tuple[dict[str, Any], ...]:
    by_kind: dict[str, dict[str, Any]] = {}
    for ln in sorted(conv.lineage, key=lambda x: (0 if x.kind in CONTAINMENT_KINDS else 1, x.kind)):
        by_kind.setdefault(ln.kind, {"session_id": sess_id, "kind": ln.kind, "parent_external_id": ln.parent, "parent_session_id": None, "anchor": ln.anchor})
    if "subagent" not in by_kind:
        parent_ext = conv.external_id.split("::agent::", 1)[0] if (harness == "claude_code" and "::agent::" in conv.external_id) else (f"{harness}::{path_key.parent}" if (path_key and path_key.parent) else None)
        if parent_ext:
            by_kind["subagent"] = {"session_id": sess_id, "kind": "subagent", "parent_external_id": parent_ext, "parent_session_id": None, "anchor": None}
    return tuple(by_kind[k] for k in sorted(by_kind, key=lambda k: (0 if k in CONTAINMENT_KINDS else 1, k)))


def _record_file_touch(files_map: dict[str, _FileAcc], sess_id: str, fpath: str, op: str, turn_ord: int, tc_ts: str) -> None:
    fe = files_map.setdefault(fpath, _FileAcc(sess_id, fpath, fpath.rstrip("/").rsplit("/", 1)[-1] or "/", tc_ts, tc_ts))
    fe.reads, fe.edits, fe.writes = fe.reads + (op == "r"), fe.edits + (op == "e"), fe.writes + (op == "w")
    fe.turns.add(turn_ord)
    if (t_dt := safe_instant(tc_ts)) is not None:
        if (f_dt := safe_instant(fe.first_at)) is not None and t_dt < f_dt:
            fe.first_at = tc_ts
        if (l_dt := safe_instant(fe.last_at)) is not None and t_dt > l_dt:
            fe.last_at = tc_ts


def _apply_session_usage(
    session_usage: list[SessionModelUsage], resp_models: dict[str, _ModelAcc], *, sess_id: str, harness_source: str | None, pricing: PricingTable
) -> tuple[dict[str, _ModelAcc], list[float | None]]:
    final_cost: list[float | None] = [None] * 6
    sess_models: dict[str, _ModelAcc] = {}
    resp_counts = {m: acc.responses for m, acc in resp_models.items()}
    for su in session_usage:
        sm_model, sm_creator = parse_model_name(su.model)
        mkey = sm_model or "unknown"
        su_in, su_out, su_cr, su_cc = su.input_tokens or 0, su.output_tokens or 0, su.cache_read_tokens or 0, su.cache_creation_tokens or 0
        price = pricing.resolve(sm_model, provider=None, harness_source=harness_source, creator=sm_creator)
        cb = compute_cost(price, input_tokens=su_in, output_tokens=su_out, cache_read_tokens=su_cr, cache_creation_tokens=su_cc, inclusive_input=True)
        _add_cost(final_cost, cb)
        cur = sess_models.setdefault(mkey, _ModelAcc(sess_id, mkey, harness_source, responses=resp_counts.get(mkey, 0)))
        cur.input_tokens += max(su_in, su_cr + su_cc)
        cur.output_tokens += su_out
        cur.cache_read_tokens += su_cr
        cur.cache_write_tokens += su_cc
        _add_cost(cur.cost_acc, cb)
    for mkey, acc in resp_models.items():
        if mkey not in sess_models and mkey != "unknown":
            sess_models[mkey] = acc
            for i, val in enumerate(acc.cost_acc):
                if val is not None:
                    final_cost[i] = (final_cost[i] or 0.0) + val
    return sess_models, final_cost


def _build_chunks(exchanges: list[tuple[str, tuple[str, ...], str]]) -> tuple[Chunk, ...]:
    if not exchanges:
        return ()
    anchor_map = {k: anchors for k, anchors, _ in exchanges}
    units = [Unit(anchor=k, text=text) for k, _, text in exchanges]
    return tuple(
        Chunk(text=ch.text, anchors=tuple(dict.fromkeys(a for tk in ch.anchors for a in anchor_map.get(tk, ()))), kind="exchange")
        for ch in window(units, target=256, max=384, overlap=25)
    )


def _collect_content(eid: str, blocks: list[ContentBlock], content_out: list[dict[str, Any]]) -> str:
    texts: list[str] = []
    for bidx, blk in enumerate(blocks):
        content_out.append({"event_id": eid, "block_index": bidx, "block_type": blk.block_type, "content": dump_json(blk.content)})
        if blk.block_type == "text" and (txt := extract_text(blk.content)):
            texts.append(txt)
    return "\n".join(texts).strip()


def fold_conversation(
    conv: Conversation, *, harness: str, harness_source: str | None, pricing: PricingTable,
    path_key: SessionKey | None = None, source_kind: str = "vault", source_device: str | None = None,
    source_ref: str | None = None, cache_key: str | None = None, git_remote: str | None = None,
    fallback_branch: str | None = None, erased_lines: int = 0,
    capture_refs: dict[tuple[str, int], str] | None = None, event_legacy_ids: dict[tuple[str, int], str] | None = None,
) -> FoldedSession:
    """Fold one decoded :class:`Conversation` into all index tables + ftsvec inputs."""
    sid = canonical_sid(harness, normalize_external_id(harness, conv.external_id), path_key=path_key)
    canon_ref = session_ref(harness, sid)
    sess_id = session_id(canon_ref)

    raw_ws = (conv.workspace_path or "").strip()
    ws_path = normalize_workspace_path(raw_ws) if raw_ws else None
    ws_id = workspace_id(ws_path) if ws_path else None
    branch = (conv.branch or fallback_branch or "").strip() or None
    started_at, ended_at = safe_utc_z(conv.started_at) or "1970-01-01T00:00:00Z", safe_utc_z(conv.ended_at)
    start_dt, end_dt = safe_instant(started_at), safe_instant(ended_at)
    duration_ms = None
    if start_dt is not None and end_dt is not None:
        duration_ms = max(0, round((end_dt - start_dt).total_seconds() * 1000))
    ws_row = {"id": ws_id, "path": ws_path, "name": ws_path.rstrip("/").rsplit("/", 1)[-1] or "/", "git_remote": git_remote, "first_seen_at": started_at, "last_seen_at": ended_at or started_at} if (ws_id and ws_path) else None

    session_billed = bool(conv.session_usage) or (UNALLOCATED_SESSION_USAGE_ATTRIBUTE in conv.attributes)
    cap_refs, leg_ids = capture_refs or {}, event_legacy_ids or {}
    seen_keys: set[tuple[str, str]] = set()
    events_out, content_out, attrs_out, turn_metrics_out = [], [], [], []
    search_units: list[Unit] = []
    exchanges: list[tuple[str, tuple[str, ...], str]] = []
    selected_models: Counter[str | None] = Counter()
    tool_counts: dict[str, list[int]] = {}
    tool_tag_counts: Counter[str] = Counter()
    derived_tags_set, detail_present = set(), set()
    files_map: dict[str, _FileAcc] = {}
    model_acc: dict[str, _ModelAcc] = {}
    resp_cost_acc: list[float | None] = [None] * 6
    detail_sums = {"cache_write_5m": 0, "cache_write_1h": 0, "reasoning": 0}
    seq = prompt_idx = resp_idx = tc_idx = total_tool_errors = shell_commands = unnamed_file_calls = tokens_so_far = 0
    priced_so_far: float | None = None

    def add_attr(key: str, val: str, scope: str = "") -> None:
        attrs_out.append({"session_id": sess_id, "key": key, "value": val, "scope": scope})

    turns_in: list[tuple[Prompt | None, list[Response]]] = ([(None, list(conv.preamble))] if conv.preamble else []) + [(p, list(p.responses)) for p in conv.prompts]
    for turn_ord, (prompt, responses) in enumerate(turns_in):
        prompt_eid: str | None = None
        prompt_ts: str | None = None
        joined_prompt = ""
        if prompt is not None:
            p_cap, p_leg = cap_refs.get(("prompt", prompt_idx)), leg_ids.get(("prompt", prompt_idx))
            prompt_eid = _mint_event_id(canon_ref, "prompt", prompt.external_id, p_cap, prompt_idx, seen_keys)
            prompt_idx += 1
            prompt_ts = safe_utc_z(prompt.timestamp) or started_at
            events_out.append(_event_row(prompt_eid, sess_id, "prompt", turn_ord, seq, prompt_ts, external_id=prompt.external_id, capture_ref=p_cap, legacy_id=p_leg))
            seq += 1
            if joined_prompt := _collect_content(prompt_eid, prompt.content, content_out):
                search_units.append(Unit(anchor=prompt_eid, text=joined_prompt))

        turn_later: list[str | None] = []
        turn_in = turn_out = turn_cr = turn_cc = turn_tc = turn_err = 0
        turn_ctx: int | None = None
        turn_costs: list[float | None] = []
        turn_models, turn_resp_eids, turn_resp_texts = [], [], []
        turn_shell_tags: Counter[str] = Counter()

        for resp in responses:
            r_cap, r_leg = cap_refs.get(("response", resp_idx)), leg_ids.get(("response", resp_idx))
            resp_eid = _mint_event_id(canon_ref, "response", resp.external_id, r_cap, resp_idx, seen_keys)
            resp_idx += 1
            turn_resp_eids.append(resp_eid)
            resp_ts = safe_utc_z(resp.timestamp) or prompt_ts or started_at
            turn_later.append(resp_ts)

            sel_model, _ = parse_model_name(resp.model)
            selected_models[sel_model] += 1
            if sel_model and sel_model not in turn_models:
                turn_models.append(sel_model)

            skip_bill = UNALLOCATED_MODEL_USAGE_ATTRIBUTE in resp.attributes or SESSION_COVERED_RESPONSE_ATTRIBUTE in resp.attributes
            raw_billed = None if skip_bill else (resp.attributes.get(BILLED_MODEL_ATTRIBUTE) or resp.model)
            billed_model, billed_creator = parse_model_name(raw_billed)
            raw_in = resp.usage.input_tokens if resp.usage is not None else None
            raw_out = resp.usage.output_tokens if resp.usage is not None else None
            cr = _attr_int(resp.attributes, "cache_read_input_tokens")
            if cr is None:
                cr = _attr_int(resp.attributes, "cached_input_tokens")
            cr_val, cc_val = cr or 0, _attr_int(resp.attributes, "cache_creation_input_tokens") or 0
            for ak, dk in _DETAIL_KEYS:
                if (dv := _attr_int(resp.attributes, ak)) is not None:
                    detail_present.add(dk)
                    detail_sums[dk] += dv

            true_in = uncached_input_tokens(raw_in or 0, cr_val, harness_source=harness_source, harness_name=harness) + cr_val + cc_val
            has_in = raw_in is not None or true_in > 0
            out_val = max(0, raw_out) if raw_out is not None else 0
            price = pricing.resolve(billed_model, provider=resp.provider, harness_source=harness_source, creator=billed_creator)
            cb = compute_cost(price, input_tokens=raw_in or 0, output_tokens=out_val, cache_read_tokens=cr_val, cache_creation_tokens=cc_val, harness_source=harness_source, harness_name=harness)

            turn_in, turn_out, turn_cr, turn_cc = turn_in + true_in, turn_out + out_val, turn_cr + cr_val, turn_cc + cc_val
            if has_in:
                turn_ctx = true_in
            turn_costs.append(cb.total)
            if not session_billed:
                _add_cost(resp_cost_acc, cb)
            mu = model_acc.setdefault(billed_model or "unknown", _ModelAcc(sess_id, billed_model or "unknown", resp.provider or harness_source))
            mu.responses, mu.input_tokens, mu.output_tokens, mu.cache_read_tokens, mu.cache_write_tokens = mu.responses + 1, mu.input_tokens + true_in, mu.output_tokens + out_val, mu.cache_read_tokens + cr_val, mu.cache_write_tokens + cc_val
            _add_cost(mu.cost_acc, cb)

            events_out.append(_event_row(
                resp_eid, sess_id, "response", turn_ord, seq, resp_ts,
                parent_event_id=prompt_eid, external_id=resp.external_id, capture_ref=r_cap, legacy_id=r_leg,
                model=sel_model, provider=resp.provider, input_tokens=true_in if has_in else None, output_tokens=raw_out,
                cache_read=cr_val if cr is not None else None,
                cache_creation=cc_val if "cache_creation_input_tokens" in resp.attributes else None,
            ))
            seq += 1
            if joined_r := _collect_content(resp_eid, resp.content, content_out):
                search_units.append(Unit(anchor=resp_eid, text=joined_r))
                turn_resp_texts.append(joined_r)

            for tc in resp.tool_calls:
                tc_cap, tc_leg = cap_refs.get(("tool_call", tc_idx)), leg_ids.get(("tool_call", tc_idx))
                tc_eid = _mint_event_id(canon_ref, "tool_call", tc.external_id, tc_cap, tc_idx, seen_keys)
                tc_idx += 1
                tc_ts = safe_utc_z(tc.timestamp) or resp_ts
                turn_later.append(tc_ts)
                if comp := safe_utc_z(tc.attributes.get("completed_at")):
                    turn_later.append(comp)
                canon_tname, tc_status = canonical_tool_name(harness, tc.tool_name), tc.status or "pending"
                cnt = tool_counts.setdefault(canon_tname, [0, 0])
                cnt[0] += 1
                turn_tc += 1
                if tc_status == "error":
                    cnt[1] += 1
                    turn_err += 1
                    total_tool_errors += 1
                if stag := shell_tag_for_call(canon_tname, tc.input):
                    tool_tag_counts[stag] += 1
                    turn_shell_tags[stag] += 1
                if is_derivative_tool_call(canon_tname, tc.input):
                    derived_tags_set.add(DERIVATIVE_TAG)
                if canon_tname in FILE_TOOLS:
                    fpath = extract_file_path(tc.input, workspace_path=ws_path)
                    unnamed_file_calls += 0 if fpath else 1
                    if fpath:
                        _record_file_touch(files_map, sess_id, fpath, FILE_TOOLS[canon_tname], turn_ord, tc_ts)
                elif canon_tname == SHELL_TOOL:
                    shell_commands += 1
                _record_tc_attrs(attrs_out, sess_id, tc_eid, tc.attributes)
                events_out.append(_event_row(
                    tc_eid, sess_id, "tool_call", turn_ord, seq, tc_ts, parent_event_id=resp_eid,
                    external_id=tc.external_id, capture_ref=tc_cap, legacy_id=tc_leg, tool_name=canon_tname,
                    raw_tool_name=tc.tool_name, tool_status=tc_status,
                    tool_input=dump_json(tc.input) if tc.input is not None else None,
                    tool_result=dump_json(tc.result) if tc.result is not None else None,
                    tool_tags_json=dump_json([stag] if stag else []),
                ))
                seq += 1

        tokens_so_far += turn_in + turn_out
        turn_cost: float | None = None
        if not session_billed and turn_costs:
            priced = [c for c in turn_costs if c is not None]
            if len(priced) == len(turn_costs):
                turn_cost = round(sum(priced), 6)
            if priced:
                priced_so_far = (priced_so_far or 0.0) + sum(priced)
        t_start, t_end, t_dur = _span_times(prompt_ts, turn_later)
        turn_metrics_out.append({
            "session_id": sess_id, "turn": turn_ord, "started_at": t_start, "ended_at": t_end, "duration_ms": t_dur,
            "responses": len(responses), "input_tokens": turn_in, "output_tokens": turn_out,
            "cache_read_tokens": turn_cr, "cache_creation_tokens": turn_cc, "context_tokens": turn_ctx,
            "cost": turn_cost, "cumulative_cost": None if (session_billed or priced_so_far is None) else round(priced_so_far, 6),
            "cumulative_tokens": tokens_so_far, "models_json": dump_json(turn_models),
            "tool_calls": turn_tc, "tool_errors": turn_err,
            "tool_tags_json": dump_json(dict(sorted(turn_shell_tags.items(), key=lambda kv: (-kv[1], kv[0])))),
        })
        if ex_parts := [p for p in (joined_prompt, "\n\n".join(turn_resp_texts).strip()) if p]:
            exchanges.append((f"turn:{turn_ord}", tuple([*([prompt_eid] if prompt_eid else []), *turn_resp_eids]), "\n\n".join(ex_parts)))

    final_cost_acc = list(resp_cost_acc)
    if session_billed:
        model_acc, final_cost_acc = _apply_session_usage(conv.session_usage, model_acc, sess_id=sess_id, harness_source=harness_source, pricing=pricing)
        if conv.session_usage:
            add_attr("session_usage_json", dump_json([{"model": s.model, "input_tokens": s.input_tokens, "output_tokens": s.output_tokens, "cache_read_tokens": s.cache_read_tokens, "cache_creation_tokens": s.cache_creation_tokens} for s in conv.session_usage]), "internal")

    primary_model = sorted(selected_models.items(), key=lambda kv: (-kv[1], kv[0] is None, kv[0] or ""))[0][0] if selected_models else None
    if primary_model is None and conv.session_usage:
        primary_model, _ = parse_model_name(sorted(conv.session_usage, key=lambda s: (-((s.input_tokens or 0) + (s.output_tokens or 0)), s.model))[0].model)

    sum_in, sum_out, sum_cr, sum_cc = (sum(getattr(m, k) for m in model_acc.values()) for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"))
    files_recorded = 1 if (files_map or not (shell_commands or unnamed_file_calls)) else 0
    if not files_recorded:
        add_attr("unnamed_file_work", f"{shell_commands},{unnamed_file_calls}", "internal")
    if detail_present:
        add_attr("detail_tokens_present", ",".join(sorted(detail_present)), "internal")
    for ak, av in sorted(conv.attributes.items()):
        if isinstance(av, str):
            add_attr(ak, av)

    raw_desc = (conv.attributes.get("agent_description") or "").strip()
    agent_desc = cut_line(" ".join(raw_desc.split()), 200) if raw_desc else None
    links = _fold_lineage(conv, sess_id=sess_id, harness=harness, path_key=path_key)
    catalog = {
        "id": sess_id, "canonical_ref": canon_ref, "harness": harness, "harness_source": harness_source,
        "sid": sid, "external_id": conv.external_id, "source_kind": source_kind, "source_device": source_device,
        "source_ref": source_ref, "cache_key": cache_key, "workspace_id": ws_id, "workspace_path": ws_path,
        "branch": branch, "model": primary_model, "started_at": started_at, "ended_at": ended_at,
        "duration_ms": duration_ms, "opening": _compute_opening(conv.prompts), "preamble": 1 if conv.preamble else 0,
        "prompts": len(conv.prompts), "responses": resp_idx, "tool_calls": tc_idx, "error_count": total_tool_errors,
        "input_tokens": sum_in, "output_tokens": sum_out, "cache_read_tokens": sum_cr, "cache_write_tokens": sum_cc,
        "cache_write_5m": detail_sums["cache_write_5m"], "cache_write_1h": detail_sums["cache_write_1h"],
        "reasoning_tokens": detail_sums["reasoning"], "total_tokens": sum_in + sum_out,
        "parent_id": None, "parent_kind": links[0]["kind"] if links else None,
        "agent_type": conv.attributes.get("subagent_type"), "agent_description": agent_desc,
        "files_recorded": files_recorded, "erased_lines": erased_lines,
    }
    economy = {
        "session_id": sess_id, "cost_basis": "session" if session_billed else "responses",
        "cost": _round_dollars(final_cost_acc[0]), "cost_uncached_input": _round_dollars(final_cost_acc[1]),
        "cost_cache_read": _round_dollars(final_cost_acc[2]), "cost_cache_write": _round_dollars(final_cost_acc[3]),
        "cost_output": _round_dollars(final_cost_acc[4]), "cache_dividend": _round_dollars(final_cost_acc[5]),
    }
    return FoldedSession(
        session_id=sess_id, canonical_ref=canon_ref, catalog=catalog, economy=economy,
        model_usage=tuple({"session_id": m.session_id, "model": m.model, "provider": m.provider, "responses": m.responses, "input_tokens": m.input_tokens, "output_tokens": m.output_tokens, "cache_read_tokens": m.cache_read_tokens, "cache_write_tokens": m.cache_write_tokens, "cost": _round_dollars(m.cost_acc[0])} for _, m in sorted(model_acc.items())),
        tools=tuple({"session_id": sess_id, "tool_name": k, "call_count": v[0], "error_count": v[1]} for k, v in sorted(tool_counts.items())),
        tool_tags=tuple({"session_id": sess_id, "tag": t, "call_count": n} for t, n in sorted(tool_tag_counts.items())),
        files=tuple({"session_id": f.session_id, "path": f.path, "basename": f.basename, "reads": f.reads, "edits": f.edits, "writes": f.writes, "turns_json": dump_json(sorted(f.turns)), "first_at": f.first_at, "last_at": f.last_at} for f in sorted(files_map.values(), key=lambda x: x.path)),
        turn_metrics=tuple(turn_metrics_out), events=tuple(events_out), event_content=tuple(content_out),
        links=links, derived_tags=tuple(sorted(derived_tags_set)), search_units=tuple(search_units),
        search_chunks=_build_chunks(exchanges), attributes=tuple(attrs_out), workspace=ws_row,
    )
