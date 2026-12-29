"""Pure folds over decoded ``harnesslog.tree.Conversation`` trees."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ftsvec import Chunk, Unit, window
from harnesslog import SessionKey
from harnesslog.tree import (
    BILLED_MODEL_ATTRIBUTE,
    CONTAINMENT_KINDS,
    GIT_REMOTE_ATTRIBUTE,
    SESSION_COVERED_RESPONSE_ATTRIBUTE,
    UNALLOCATED_MODEL_USAGE_ATTRIBUTE,
    UNALLOCATED_SESSION_USAGE_ATTRIBUTE,
    ContentBlock,
    Conversation,
    Prompt,
    Response,
    SessionModelUsage,
    ToolCall,
)

from siftd.ids import (
    canonical_sid,
    clean_remote,
    event_id,
    normalize_workspace_path,
    session_id,
    session_ref,
    workspace_id,
)
from siftd.index._rules import (
    DERIVATIVE_TAG,
    FILE_TOOLS,
    NO_MODEL,
    SHELL_TOOLS,
    Saying,
    Voice,
    aside_tag,
    canonical_tool_name,
    conversation_title,
    dump_json,
    extract_text,
    format_utc_z,
    heard,
    injected_text,
    is_derivative_tool_call,
    nothing_said,
    opening_of,
    parse_model_name,
    safe_instant,
    safe_utc_z,
    shell_tag_for_call,
    task_line,
    touched_files,
)
from siftd.pricing import CostBreakdown, PricingTable, compute_cost, uncached_input_tokens

_UNDATED = "1970-01-01T00:00:00Z"
_EVENT_DEFAULTS: dict[str, Any] = {
    "parent_event_id": None,
    "external_id": None,
    "model": None,
    "provider": None,
    "input_tokens": None,
    "output_tokens": None,
    "cache_read": None,
    "cache_creation": None,
    "tool_name": None,
    "raw_tool_name": None,
    "tool_status": None,
    "tool_input": None,
    "tool_result": None,
    "tool_tags_json": "[]",
    "legacy_id": None,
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
    #: Why nothing is in it (`_rules.nothing_said`), or '': such a one is indexed only while a person's tag is on it.
    nothing_in: str = ""
    #: The other ids it is found by: of an account's copy, the one it has on that person's own machine.
    aliases: tuple[dict[str, Any], ...] = ()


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

    def add(self, cb: CostBreakdown, *, true_in: int, out: int, cache_read: int, cache_write: int) -> None:
        self.input_tokens += true_in
        self.output_tokens += out
        self.cache_read_tokens += cache_read
        self.cache_write_tokens += cache_write
        _add_cost(self.cost_acc, cb)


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


def _mint_event_id(
    canon_ref: str, kind: str, node: Prompt | Response | ToolCall, idx: int, seen: Counter[str], account: str | None
) -> str:
    """The id of an event goes by the id its harness gave it, or else by its time: a link to it is to hold when a later
    harnesslog finds one more event before it, or a line before it is erased. Only one with neither goes by its place.
    """
    at = safe_utc_z(node.timestamp)
    key = f"native:{node.external_id}" if node.external_id else f"at:{at}" if at else f"seq:{idx}"
    seen[key] += 1
    if (again := seen[key] - 1) > 0:
        key = f"again:{again}:{key}"
    return event_id(canon_ref, kind, key, account=account)


#: The columns of a cost, in the order in which :func:`_add_cost` sums its parts up.
COST_COLUMNS = ("cost", "cost_uncached_input", "cost_cache_read", "cost_cache_write", "cost_output", "cache_dividend")


def _add_cost(acc: list[float | None], cb: CostBreakdown) -> None:
    if cb.total is not None:
        for i, v in enumerate(
            (cb.total, cb.uncached_input, cb.cache_read, cb.cache_creation, cb.output, cb.cache_dividend)
        ):
            if v is not None:
                acc[i] = (acc[i] or 0.0) + v


def _dollars(acc: list[float | None]) -> dict[str, float | None]:
    """What :func:`_add_cost` summed up, to the micro-dollar, under the names of the columns."""
    return dict(zip(COST_COLUMNS, map(_rd, acc), strict=True))


def _rd(val: float | None) -> float | None:
    return None if val is None else round(val, 6)


def _span_times(start_ts: str | None, later: list[str | None]) -> tuple[str, str | None, int | None]:
    stamps: list[tuple[datetime, str]] = [
        (inst, format_utc_z(inst) or raw) for raw in later if raw and (inst := safe_instant(raw)) is not None
    ]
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
        return first_wire, first_wire, 0
    return first_wire, last_wire, max(0, round((last - first).total_seconds() * 1000))


def _fold_lineage(
    conv: Conversation, *, sess_id: str, harness: str, path_key: SessionKey | None
) -> tuple[dict[str, Any], ...]:
    by_kind: dict[str, dict[str, Any]] = {}
    for ln in sorted(conv.lineage, key=lambda x: (0 if x.kind in CONTAINMENT_KINDS else 1, x.kind)):
        by_kind.setdefault(
            ln.kind,
            {
                "session_id": sess_id,
                "kind": ln.kind,
                "parent_external_id": ln.parent,
                "parent_session_id": None,
                "anchor": ln.anchor,
            },
        )
    if "subagent" not in by_kind:
        pext = (
            conv.external_id.split("::agent::", 1)[0]
            if (harness == "claude_code" and "::agent::" in conv.external_id)
            else (f"{harness}::{path_key.parent}" if (path_key and path_key.parent) else None)
        )
        if pext:
            by_kind["subagent"] = {
                "session_id": sess_id,
                "kind": "subagent",
                "parent_external_id": pext,
                "parent_session_id": None,
                "anchor": None,
            }
    return tuple(by_kind[k] for k in sorted(by_kind, key=lambda k: (0 if k in CONTAINMENT_KINDS else 1, k)))


def _record_file_touch(
    files_map: dict[str, _FileAcc], sess_id: str, fpath: str, op: str, turn_ord: int, tc_ts: str
) -> None:
    fe = files_map.setdefault(
        fpath, _FileAcc(sess_id, fpath, fpath.rstrip("/").rsplit("/", 1)[-1] or "/", tc_ts, tc_ts)
    )
    fe.reads, fe.edits, fe.writes = fe.reads + (op == "r"), fe.edits + (op == "e"), fe.writes + (op == "w")
    fe.turns.add(turn_ord)
    if (t_dt := safe_instant(tc_ts)) is not None:
        if (f_dt := safe_instant(fe.first_at)) is not None and t_dt < f_dt:
            fe.first_at = tc_ts
        if (l_dt := safe_instant(fe.last_at)) is not None and t_dt > l_dt:
            fe.last_at = tc_ts


type _ByModel = dict[tuple[str, str | None], _ModelAcc]  # and by who served it


def _apply_session_usage(
    session_usage: list[SessionModelUsage],
    resp_models: _ByModel,
    *,
    sess_id: str,
    harness_source: str | None,
    pricing: PricingTable,
) -> tuple[_ByModel, list[float | None]]:
    final_cost: list[float | None] = [None] * 6
    sess_models: _ByModel = {}
    responses: Counter[str] = Counter()
    for acc in resp_models.values():
        responses[acc.model] += acc.responses
    for su in session_usage:
        sm_model, sm_creator = parse_model_name(su.model)
        mkey = sm_model or "unknown"
        counts = (su.input_tokens, su.output_tokens, su.cache_read_tokens, su.cache_creation_tokens)
        su_in, su_out, su_cr, su_cc = (n or 0 for n in counts)
        price = pricing.resolve(sm_model, provider=None, harness_source=harness_source, creator=sm_creator)
        cb = compute_cost(
            price if any(n is not None for n in counts) else None,
            input_tokens=su_in,
            output_tokens=su_out,
            cache_read_tokens=su_cr,
            cache_creation_tokens=su_cc,
            inclusive_input=True,
        )
        _add_cost(final_cost, cb)
        whole = _ModelAcc(sess_id, mkey, harness_source, responses=responses[mkey])
        cur = sess_models.setdefault((mkey, harness_source), whole)
        cur.add(cb, true_in=max(su_in, su_cr + su_cc), out=su_out, cache_read=su_cr, cache_write=su_cc)
    told = {model for model, _ in sess_models} | {"unknown"}
    for by, acc in resp_models.items():
        if acc.model not in told:
            sess_models[by] = acc
            for i, val in enumerate(acc.cost_acc):
                if val is not None:
                    final_cost[i] = (final_cost[i] or 0.0) + val
    return sess_models, final_cost


def _replied(resp: Response) -> bool:
    """Whether a model said anything in a response, or thought it."""
    return resp.model != NO_MODEL and any(
        b.block_type != "text" or extract_text(b.content).strip() for b in resp.content
    )


def _prompt_texts(conv: Conversation, block_type: str, read: Callable[[Any], str]) -> Iterator[str]:
    return (read(b.content) for p in conv.prompts for b in p.content if b.block_type == block_type)


def _without_calls(conv: Conversation, *, replied: bool, erased: bool) -> tuple[str | None, str]:
    """For a conversation without a tool call: the tag that sets it aside, and why nothing is in it, if so."""
    spoken: list[tuple[Voice, str]] = [
        heard(t)
        for texts in (_prompt_texts(conv, "text", extract_text), _prompt_texts(conv, "meta_text", injected_text))
        for t in texts
    ]
    words = [said for voice, said in spoken if voice == "words"]
    # A picture says something too, and so does the name a person gave the conversation.
    words += [f"[{b.block_type}]" for p in conv.prompts for b in p.content if b.block_type not in ("text", "meta_text")]
    if words or replied or conv.attributes.get("custom_title"):
        return aside_tag(words, replied=replied), ""
    return None, nothing_said((voice for voice, _ in spoken), erased=erased)


def _collect_content(eid: str, blocks: list[ContentBlock], content_out: list[dict[str, Any]]) -> str:
    texts = []
    for bidx, blk in enumerate(blocks):
        content_out.append(
            {"event_id": eid, "block_index": bidx, "block_type": blk.block_type, "content": dump_json(blk.content)}
        )
        if blk.block_type == "text" and (txt := extract_text(blk.content)):
            texts.append(txt)
    return "\n".join(texts).strip()


def said_in(conv: Conversation) -> Iterator[Saying]:
    """All that is said in a conversation, as the index keeps it."""
    for prompt, responses in ((None, conv.preamble), *((prompt, prompt.responses) for prompt in conv.prompts)):
        began = safe_utc_z(conv.started_at) or _UNDATED
        if prompt is not None:
            began = safe_utc_z(prompt.timestamp) or began
            yield Saying(prompt.external_id, began, True, tuple(dump_json(block.content) for block in prompt.content))
        for response in responses:
            at = safe_utc_z(response.timestamp) or began
            yield Saying(response.external_id, at, False, tuple(dump_json(block.content) for block in response.content))
            for call in response.tool_calls:
                told = tuple(dump_json(told) for told in (call.input, call.result) if told is not None)
                yield Saying(call.external_id, safe_utc_z(call.timestamp) or at, False, told)


def _record_tc_attrs(attrs_out: list[dict[str, Any]], sess_id: str, tc_eid: str, tc_attrs: dict[str, str]) -> None:
    scope = f"event:{tc_eid}"
    for ak, av in sorted(tc_attrs.items()):
        if isinstance(av, str):
            val = (format_utc_z(av) or av) if (ak == "completed_at" and safe_utc_z(av)) else av
            attrs_out.append({"session_id": sess_id, "key": ak, "value": val, "scope": scope})


def fold_conversation(
    conv: Conversation,
    *,
    harness: str,
    harness_source: str | None,
    pricing: PricingTable,
    path_key: SessionKey | None = None,
    source_kind: str = "vault",
    source_device: str | None = None,
    source_ref: str | None = None,
    received: str | None = None,
    cache_key: str | None = None,
    git_remote: str | None = None,
    repository: str | None = None,
    fallback_branch: str | None = None,
    erased_lines: int = 0,
    event_legacy_ids: dict[tuple[str, int], str] | None = None,
    account: str | None = None,
) -> FoldedSession:
    """Fold one decoded :class:`Conversation` into all index tables + ftsvec inputs.

    ``account`` is whose copy it is, on a server that several people push to: a part of every id, and the ``owner``.
    ``received`` is the server that copy came from, if that is sent some projects only.
    """
    sid = canonical_sid(harness, conv.external_id, path_key=path_key)
    canon_ref = session_ref(harness, sid)
    sess_id = session_id(canon_ref, account=account)

    # What the harness wrote as it ran, before what git said when siftd looked. Neither may hold a credential.
    git_remote = clean_remote(conv.attributes.get(GIT_REMOTE_ATTRIBUTE)) or clean_remote(git_remote)
    raw_ws = (conv.workspace_path or "").strip()
    ws_path = normalize_workspace_path(raw_ws) if raw_ws else None
    ws_id = workspace_id(ws_path, account=account) if ws_path else None
    started_at, ended_at = safe_utc_z(conv.started_at) or _UNDATED, safe_utc_z(conv.ended_at)
    start_dt, end_dt = safe_instant(started_at), safe_instant(ended_at)
    duration_ms = None
    if start_dt is not None and end_dt is not None:
        duration_ms = max(0, round((end_dt - start_dt).total_seconds() * 1000))
    ws_row = (
        {
            "id": ws_id,
            "owner": account,
            "path": ws_path,
            "git_remote": git_remote,
            "first_seen_at": started_at,
            "last_seen_at": ended_at or started_at,
        }
        if (ws_id and ws_path)
        else None
    )

    session_billed = bool(conv.session_usage) or (UNALLOCATED_SESSION_USAGE_ATTRIBUTE in conv.attributes)
    leg_ids = event_legacy_ids or {}
    seen_keys: defaultdict[str, Counter[str]] = defaultdict(Counter)  # by kind
    events_out, content_out, attrs_out, turn_metrics_out, search_units, exchanges = [], [], [], [], [], []
    selected_models: Counter[str | None] = Counter()
    tool_tag_counts: Counter[str] = Counter()
    tool_counts: dict[str, list[int]] = {}
    files_map: dict[str, _FileAcc] = {}
    model_acc: _ByModel = {}
    derived_tags_set, detail_present, resp_cost_acc = set(), set(), [None] * 6
    detail_sums = {"cache_write_5m": 0, "cache_write_1h": 0, "reasoning": 0}
    seq = prompt_idx = resp_idx = tc_idx = total_tool_errors = shell_commands = unnamed_file_calls = tokens_so_far = 0
    priced_so_far: float | None = None
    replied = False

    def add_attr(key: str, val: str, scope: str = "") -> None:
        attrs_out.append({"session_id": sess_id, "key": key, "value": val, "scope": scope})

    def add_event(kind: str, eid: str, turn: int, ts: str, **extra: Any) -> None:
        nonlocal seq
        events_out.append(
            {
                **_EVENT_DEFAULTS,
                "id": eid,
                "session_id": sess_id,
                "kind": kind,
                "turn": turn,
                "seq": seq,
                "timestamp": ts,
                **extra,
            }
        )
        seq += 1

    turns_in: list[tuple[Prompt | None, list[Response]]] = ([(None, list(conv.preamble))] if conv.preamble else []) + [
        (p, list(p.responses)) for p in conv.prompts
    ]
    for turn_ord, (prompt, responses) in enumerate(turns_in):
        prompt_eid, prompt_ts, joined_prompt = None, None, ""
        if prompt is not None:
            p_leg = leg_ids.get(("prompt", prompt_idx))
            prompt_eid = _mint_event_id(canon_ref, "prompt", prompt, prompt_idx, seen_keys["prompt"], account)
            prompt_idx += 1
            prompt_ts = safe_utc_z(prompt.timestamp) or started_at
            add_event(
                "prompt",
                prompt_eid,
                turn_ord,
                prompt_ts,
                external_id=prompt.external_id,
                legacy_id=p_leg,
            )
            if joined_prompt := _collect_content(prompt_eid, prompt.content, content_out):
                search_units.append(Unit(anchor=prompt_eid, text=joined_prompt))

        turn_later, turn_costs, turn_models, turn_resp_eids, turn_resp_texts = [], [], [], [], []
        turn_in = turn_out = turn_cr = turn_cc = turn_tc = turn_err = 0
        turn_ctx: int | None = None
        turn_shell_tags: Counter[str] = Counter()

        for resp in responses:
            r_leg = leg_ids.get(("response", resp_idx))
            resp_eid = _mint_event_id(canon_ref, "response", resp, resp_idx, seen_keys["response"], account)
            resp_idx += 1
            turn_resp_eids.append(resp_eid)
            replied = replied or _replied(resp)
            resp_ts = safe_utc_z(resp.timestamp) or prompt_ts or started_at
            turn_later.append(resp_ts)

            sel_model, _ = parse_model_name(resp.model)
            if resp.model != NO_MODEL:
                selected_models[sel_model] += 1
            if sel_model and sel_model not in turn_models:
                turn_models.append(sel_model)

            skip_bill = (
                UNALLOCATED_MODEL_USAGE_ATTRIBUTE in resp.attributes
                or SESSION_COVERED_RESPONSE_ATTRIBUTE in resp.attributes
            )
            billed_model, billed_creator = parse_model_name(
                None if skip_bill else (resp.attributes.get(BILLED_MODEL_ATTRIBUTE) or resp.model)
            )
            raw_in = resp.usage.input_tokens if resp.usage is not None else None
            raw_out = resp.usage.output_tokens if resp.usage is not None else None
            cr = _attr_int(resp.attributes, "cache_read_input_tokens")
            cr = _attr_int(resp.attributes, "cached_input_tokens") if cr is None else cr
            cr_val, cc_val = cr or 0, _attr_int(resp.attributes, "cache_creation_input_tokens") or 0
            for ak, dk in _DETAIL_KEYS:
                if (dv := _attr_int(resp.attributes, ak)) is not None:
                    detail_present.add(dk)
                    detail_sums[dk] += dv

            true_in = (
                uncached_input_tokens(raw_in or 0, cr_val, harness_source=harness_source, harness_name=harness)
                + cr_val
                + cc_val
            )
            has_in, out_val = (raw_in is not None or true_in > 0), (max(0, raw_out) if raw_out is not None else 0)
            has_cc = "cache_creation_input_tokens" in resp.attributes
            # What states no counts at all has a cost that nobody knows, and not one of $0.
            counted = has_in or raw_out is not None or cr is not None or has_cc
            price = pricing.resolve(
                billed_model, provider=resp.provider, harness_source=harness_source, creator=billed_creator
            )
            cb = compute_cost(
                price if counted else None,
                input_tokens=raw_in or 0,
                output_tokens=out_val,
                cache_read_tokens=cr_val,
                cache_creation_tokens=cc_val,
                harness_source=harness_source,
                harness_name=harness,
            )

            turn_in, turn_out, turn_cr, turn_cc = (
                turn_in + true_in,
                turn_out + out_val,
                turn_cr + cr_val,
                turn_cc + cc_val,
            )
            turn_ctx = true_in if has_in else turn_ctx
            if counted:
                turn_costs.append(cb.total)
            if not session_billed:
                _add_cost(resp_cost_acc, cb)
            by = billed_model or "unknown", resp.provider or harness_source
            mu = model_acc.setdefault(by, _ModelAcc(sess_id, *by))
            mu.responses += 1
            mu.add(cb, true_in=true_in, out=out_val, cache_read=cr_val, cache_write=cc_val)

            add_event(
                "response",
                resp_eid,
                turn_ord,
                resp_ts,
                parent_event_id=prompt_eid,
                external_id=resp.external_id,
                model=sel_model,
                provider=resp.provider,
                input_tokens=true_in if has_in else None,
                output_tokens=raw_out,
                cache_read=cr_val if cr is not None else None,
                cache_creation=cc_val if has_cc else None,
                legacy_id=r_leg,
            )
            if joined_r := _collect_content(resp_eid, resp.content, content_out):
                search_units.append(Unit(anchor=resp_eid, text=joined_r))
                turn_resp_texts.append(joined_r)

            for tc in resp.tool_calls:
                tc_leg = leg_ids.get(("tool_call", tc_idx))
                tc_eid = _mint_event_id(canon_ref, "tool_call", tc, tc_idx, seen_keys["tool_call"], account)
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
                    cnt[1], turn_err, total_tool_errors = cnt[1] + 1, turn_err + 1, total_tool_errors + 1
                if stag := shell_tag_for_call(canon_tname, tc.input):
                    tool_tag_counts[stag] += 1
                    turn_shell_tags[stag] += 1
                if is_derivative_tool_call(canon_tname, tc.input):
                    derived_tags_set.add(DERIVATIVE_TAG)
                touched = touched_files(canon_tname, tc.input, workspace_path=ws_path)
                for fpath, op in touched.items():
                    _record_file_touch(files_map, sess_id, fpath, op, turn_ord, tc_ts)
                if not touched:
                    unnamed_file_calls += canon_tname in FILE_TOOLS
                    shell_commands += canon_tname in SHELL_TOOLS
                _record_tc_attrs(attrs_out, sess_id, tc_eid, tc.attributes)
                tc_in = dump_json(tc.input) if tc.input is not None else None
                tc_res = dump_json(tc.result) if tc.result is not None else None
                add_event(
                    "tool_call",
                    tc_eid,
                    turn_ord,
                    tc_ts,
                    parent_event_id=resp_eid,
                    external_id=tc.external_id,
                    tool_name=canon_tname,
                    raw_tool_name=tc.tool_name,
                    tool_status=tc_status,
                    tool_input=tc_in,
                    tool_result=tc_res,
                    tool_tags_json=dump_json([stag] if stag else []),
                    legacy_id=tc_leg,
                )

        tokens_so_far += turn_in + turn_out
        turn_cost: float | None = None
        if not session_billed and turn_costs:
            priced = [c for c in turn_costs if c is not None]
            turn_cost = round(sum(priced), 6) if len(priced) == len(turn_costs) else None
            if priced:
                priced_so_far = (priced_so_far or 0.0) + sum(priced)
        t_start, t_end, t_dur = _span_times(prompt_ts, turn_later)
        turn_metrics_out.append(
            {
                "session_id": sess_id,
                "turn": turn_ord,
                "started_at": t_start,
                "ended_at": t_end,
                "duration_ms": t_dur,
                "responses": len(responses),
                "input_tokens": turn_in,
                "output_tokens": turn_out,
                "cache_read_tokens": turn_cr,
                "cache_creation_tokens": turn_cc,
                "context_tokens": turn_ctx,
                "cost": turn_cost,
                "cumulative_cost": None if (session_billed or priced_so_far is None) else round(priced_so_far, 6),
                "cumulative_tokens": tokens_so_far,
                "models_json": dump_json(turn_models),
                "tool_calls": turn_tc,
                "tool_errors": turn_err,
                "tool_tags_json": dump_json(dict(sorted(turn_shell_tags.items(), key=lambda kv: (-kv[1], kv[0])))),
            }
        )
        if ex_parts := [p for p in (joined_prompt, "\n\n".join(turn_resp_texts).strip()) if p]:
            exchanges.append(
                (
                    f"turn:{turn_ord}",
                    tuple([*([prompt_eid] if prompt_eid else []), *turn_resp_eids]),
                    "\n\n".join(ex_parts),
                )
            )

    final_cost_acc = list(resp_cost_acc)
    if session_billed:
        model_acc, final_cost_acc = _apply_session_usage(
            conv.session_usage, model_acc, sess_id=sess_id, harness_source=harness_source, pricing=pricing
        )
        if conv.session_usage:
            add_attr(
                "session_usage_json",
                dump_json(
                    [
                        {
                            "model": s.model,
                            "input_tokens": s.input_tokens,
                            "output_tokens": s.output_tokens,
                            "cache_read_tokens": s.cache_read_tokens,
                            "cache_creation_tokens": s.cache_creation_tokens,
                        }
                        for s in conv.session_usage
                    ]
                ),
                "internal",
            )

    primary_model = (
        sorted(selected_models.items(), key=lambda kv: (-kv[1], kv[0] is None, kv[0] or ""))[0][0]
        if selected_models
        else None
    )
    if primary_model is None and conv.session_usage:
        primary_model, _ = parse_model_name(
            sorted(conv.session_usage, key=lambda s: (-((s.input_tokens or 0) + (s.output_tokens or 0)), s.model))[
                0
            ].model
        )

    sum_in, sum_out, sum_cr, sum_cc = (
        sum(getattr(m, k) for m in model_acc.values())
        for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
    )
    files_recorded = int(bool(files_map) or not (shell_commands or unnamed_file_calls))
    if not files_recorded:
        add_attr("unnamed_file_work", f"{shell_commands},{unnamed_file_calls}", "internal")
    if detail_present:
        add_attr("detail_tokens_present", ",".join(sorted(detail_present)), "internal")
    attrs_out.extend(
        {"session_id": sess_id, "key": ak, "value": av, "scope": ""}
        for ak, av in sorted(conv.attributes.items())
        if isinstance(av, str)
    )

    opening = opening_of(
        (t for t in _prompt_texts(conv, "text", extract_text) if t.strip()),
        _prompt_texts(conv, "meta_text", injected_text),
    )
    nothing_in = ""
    if not tc_idx:  # A model that was paid for output replied, whether or not the log kept what it said.
        aside, nothing_in = _without_calls(conv, replied=replied or sum_out > 0, erased=erased_lines > 0)
        derived_tags_set.update({aside} if aside else ())
    raw_desc = conv.attributes.get("agent_description") or ""
    links = _fold_lineage(conv, sess_id=sess_id, harness=harness, path_key=path_key)
    anchor_map = {k: anc for k, anc, _ in exchanges}
    chunks = (
        tuple(
            Chunk(
                text=ch.text,
                anchors=tuple(dict.fromkeys(a for tk in ch.anchors for a in anchor_map.get(tk, ()))),
                kind="exchange",
            )
            for ch in window([Unit(anchor=k, text=t) for k, _, t in exchanges], target=256, max=384, overlap=25)
        )
        if exchanges
        else ()
    )

    catalog = {
        "id": sess_id,
        "owner": account,
        "canonical_ref": canon_ref,
        "harness": harness,
        "harness_source": harness_source,
        "sid": sid,
        "external_id": conv.external_id,
        "source_kind": source_kind,
        "source_device": source_device,
        "source_ref": source_ref,
        "received": received,
        "cache_key": cache_key,
        "workspace_id": ws_id,
        "workspace_path": ws_path,
        "git_remote": git_remote,
        "old_remote": None,
        "repository": repository,
        "said_branch": (conv.branch or fallback_branch or "").strip() or None,
        "old_branch": None,
        "model": primary_model,
        "started_at": started_at,
        "ended_at": ended_at,
        "duration_ms": duration_ms,
        "title": conversation_title(conv.attributes, opening),
        "opening": opening.line,
        "preamble": int(bool(conv.preamble)),
        "prompts": len(conv.prompts),
        "responses": resp_idx,
        "tool_calls": tc_idx,
        "error_count": total_tool_errors,
        "input_tokens": sum_in,
        "output_tokens": sum_out,
        "cache_read_tokens": sum_cr,
        "cache_write_tokens": sum_cc,
        "cache_write_5m": detail_sums["cache_write_5m"],
        "cache_write_1h": detail_sums["cache_write_1h"],
        "reasoning_tokens": detail_sums["reasoning"],
        "total_tokens": sum_in + sum_out,
        "parent_id": None,
        "parent_kind": links[0]["kind"] if links else None,
        "agent_type": conv.attributes.get("subagent_type"),
        "agent_description": task_line(raw_desc) or None,
        "files_recorded": files_recorded,
        "erased_lines": erased_lines,
    }
    economy = {
        "session_id": sess_id,
        "cost_basis": "session" if session_billed else "responses",
        **_dollars(final_cost_acc),
    }
    return FoldedSession(
        sess_id,
        canon_ref,
        catalog,
        economy,
        tuple(
            {
                "session_id": m.session_id,
                "model": m.model,
                "provider": m.provider,
                "responses": m.responses,
                "input_tokens": m.input_tokens,
                "output_tokens": m.output_tokens,
                "cache_read_tokens": m.cache_read_tokens,
                "cache_write_tokens": m.cache_write_tokens,
                **_dollars(m.cost_acc),
            }
            for m in sorted(model_acc.values(), key=lambda m: (m.model, m.provider or ""))
        ),
        tuple(
            {"session_id": sess_id, "tool_name": k, "call_count": v[0], "error_count": v[1]}
            for k, v in sorted(tool_counts.items())
        ),
        tuple({"session_id": sess_id, "tag": t, "call_count": n} for t, n in sorted(tool_tag_counts.items())),
        tuple(
            {
                "session_id": f.session_id,
                "path": f.path,
                "basename": f.basename,
                "reads": f.reads,
                "edits": f.edits,
                "writes": f.writes,
                "turns_json": dump_json(sorted(f.turns)),
                "first_at": f.first_at,
                "last_at": f.last_at,
            }
            for f in sorted(files_map.values(), key=lambda x: x.path)
        ),
        tuple(turn_metrics_out),
        tuple(events_out),
        tuple(content_out),
        links,
        tuple(sorted(derived_tags_set)),
        tuple(search_units),
        chunks,
        tuple(attrs_out),
        ws_row,
        nothing_in,
        ({"alias": session_id(canon_ref), "session_id": sess_id},) if account is not None else (),
    )
