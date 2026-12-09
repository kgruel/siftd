"""Terminal, Markdown, and JSON renderers built on ``painted>=0.15.0`` and ``mistune``.

Color discipline (locked ruling):
- Whenever ``siftd`` prints a ``painted`` block, it MUST pass an explicit
  ``no_color=not use_ansi`` to :func:`painted.print_block` through
  :func:`print_rendered` (enforced by ``tests/architecture/``).
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, is_dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, TextIO

import mistune
from faces import Answer, to_json
from painted import Block, Line, Span, Style, join_vertical, print_block

from siftd.peek import FollowTurn, LiveSession

_HEADING = Style(fg="cyan", bold=True)
_LABEL = Style(fg="yellow", bold=True)
_USER = Style(fg="green", bold=True)
_ASSISTANT = Style(fg="blue", bold=True)
_CODE = Style(fg="magenta")
_DIM = Style(dim=True)
_BOLD = Style(bold=True)
_WARN = Style(fg="yellow")
_PLAIN = Style()


def resolve_ansi(*, stream: TextIO | None = None, force_color: bool | None = None) -> bool:
    """Resolve ANSI color policy explicitly for ``painted.print_block``."""
    if force_color is not None:
        return force_color
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    out = stream if stream is not None else sys.stdout
    return bool(getattr(out, "isatty", lambda: False)())


def print_rendered(block: Block, *, stream: TextIO | None = None, use_ansi: bool | None = None) -> None:
    """Single door for ``painted.print_block``: always passes explicit ``no_color=not use_ansi``."""
    out = stream if stream is not None else sys.stdout
    ansi = resolve_ansi(stream=out) if use_ansi is None else use_ansi
    print_block(block, stream=out, use_ansi=ansi, no_color=not ansi)


def _normalize(data: Any) -> Any:
    if isinstance(data, Answer):
        return to_json(data)
    if is_dataclass(data) and not isinstance(data, type):
        return _normalize(asdict(data))
    if isinstance(data, Path):
        return str(data)
    if isinstance(data, Mapping):
        return {str(k): _normalize(v) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [_normalize(item) for item in data]
    return data


def render_json(data: Any, *, indent: int | None = 2) -> str:
    """Render an op answer or payload as formatted UTF-8 JSON."""
    return json.dumps(_normalize(data), indent=indent, ensure_ascii=False, allow_nan=False)


# --- Mistune Markdown AST -> painted Block -----------------------------------


@lru_cache(maxsize=1)
def _md_parser() -> Any:
    return mistune.create_markdown(renderer=None, plugins=["table", "strikethrough"])


def _line(*parts: tuple[str, Style]) -> Line:
    return Line(tuple(Span(text, style) for text, style in parts if text))


def _lines_to_block(lines: Sequence[Line]) -> Block:
    if not lines:
        return Block.empty(0, 0)
    return join_vertical(*(ln.to_block(ln.width) if ln.width > 0 else Block.empty(0, 1) for ln in lines))


def _merge(base: Style, **kw: Any) -> Style:
    return Style(
        fg=kw.get("fg", base.fg),
        bg=base.bg,
        bold=base.bold or kw.get("bold", False),
        italic=base.italic or kw.get("italic", False),
        underline=base.underline or kw.get("underline", False),
        reverse=base.reverse,
        dim=base.dim or kw.get("dim", False),
    )


_INLINE_MODS: dict[str, dict[str, Any]] = {
    "strong": {"bold": True},
    "emphasis": {"italic": True},
    "strikethrough": {"dim": True},
}


def _inline_spans(tokens: Sequence[dict[str, Any]] | None, style: Style) -> list[tuple[str, Style]]:
    out: list[tuple[str, Style]] = []
    for tok in tokens or ():
        kind = str(tok.get("type") or "")
        children = tok.get("children")
        if kind in _INLINE_MODS:
            out.extend(_inline_spans(children, _merge(style, **_INLINE_MODS[kind])))
        elif kind == "text":
            out.append((str(tok.get("raw", "")), style))
        elif kind == "codespan":
            out.append((str(tok.get("raw", "")), _merge(style, fg="magenta")))
        elif kind == "link":
            out.extend(_inline_spans(children, _merge(style, fg="cyan", underline=True)))
            if url := (tok.get("attrs") or {}).get("url"):
                out.append((f" ({url})", _DIM))
        elif kind in ("softbreak", "linebreak"):
            out.append((" ", style))
        elif tok.get("raw"):
            out.append((str(tok["raw"]), style))
        elif children:
            out.extend(_inline_spans(children, style))
    return out


def _cell_text(cell: Mapping[str, Any]) -> str:
    return "".join(text for text, _ in _inline_spans(cell.get("children"), _PLAIN)).strip()


def _render_md_list(tok: Mapping[str, Any], out: list[Line], indent: str) -> None:
    ordered = bool((tok.get("attrs") or {}).get("ordered", False))
    child_indent = f"{indent}  "
    for idx, item in enumerate(tok.get("children") or (), start=1):
        marker = f"{idx}. " if ordered else "- "
        before = len(out)
        _render_md_tokens(item.get("children") or (), out, indent=child_indent)
        if len(out) <= before:
            continue
        first = out[before]
        parts: list[tuple[str, Style]] = [(indent + marker, _LABEL)]
        for i, sp in enumerate(first.spans):
            txt = sp.text[len(child_indent) :] if i == 0 and sp.text.startswith(child_indent) else sp.text
            parts.append((txt, sp.style))
        out[before] = _line(*parts)


def _render_md_table(tok: Mapping[str, Any], out: list[Line], indent: str) -> None:
    rows: list[list[str]] = []
    for part in tok.get("children") or ():
        ptype = part.get("type")
        if ptype == "table_head":
            rows.append([_cell_text(c) for c in part.get("children") or ()])
        elif ptype == "table_body":
            rows.extend([_cell_text(c) for c in r.get("children") or ()] for r in part.get("children") or ())
    if not rows:
        return
    cols = max(len(r) for r in rows)
    widths = [max((len(r[i]) if i < len(r) else 0) for r in rows) for i in range(cols)]
    for r_idx, row in enumerate(rows):
        cells = " | ".join((row[i] if i < len(row) else "").ljust(widths[i]) for i in range(cols))
        out.append(_line((f"{indent}{cells}", _BOLD if r_idx == 0 else _PLAIN)))
        if r_idx == 0:
            out.append(_line((f"{indent}{'-+-'.join('-' * w for w in widths)}", _DIM)))


def _render_md_heading(tok: Mapping[str, Any], out: list[Line], indent: str) -> None:
    level = int((tok.get("attrs") or {}).get("level", 1))
    out.append(_line((f"{indent}{'#' * level} ", _HEADING), *_inline_spans(tok.get("children"), _HEADING)))


def _render_md_para(tok: Mapping[str, Any], out: list[Line], indent: str) -> None:
    spans = _inline_spans(tok.get("children"), _PLAIN)
    out.append(_line(*([(indent, _PLAIN), *spans] if indent else spans)))


def _render_md_code(tok: Mapping[str, Any], out: list[Line], indent: str) -> None:
    if info := str((tok.get("attrs") or {}).get("info") or "").strip():
        out.append(_line((f"{indent}  [{info}]", _DIM)))
    for ln in str(tok.get("raw") or "").rstrip("\n").splitlines():
        out.append(_line((f"{indent}  {ln}", _CODE)))


def _render_md_quote(tok: Mapping[str, Any], out: list[Line], indent: str) -> None:
    _render_md_tokens(tok.get("children") or (), out, indent=f"{indent}| ")


def _render_md_rule(_tok: Mapping[str, Any], out: list[Line], indent: str) -> None:
    out.append(_line((f"{indent}{'-' * 24}", _DIM)))


_MD_HANDLERS: dict[str, Any] = {
    "heading": _render_md_heading,
    "paragraph": _render_md_para,
    "block_text": _render_md_para,
    "block_code": _render_md_code,
    "block_quote": _render_md_quote,
    "list": _render_md_list,
    "table": _render_md_table,
    "thematic_break": _render_md_rule,
}


def _render_md_tokens(tokens: Sequence[dict[str, Any]], out: list[Line], *, indent: str = "") -> None:
    for tok in tokens:
        kind = str(tok.get("type") or "")
        if kind == "blank_line":
            continue
        handler = _MD_HANDLERS.get(kind)
        if handler is not None:
            handler(tok, out, indent)
        else:
            for ln in str(tok.get("raw") or "").splitlines():
                out.append(_line((f"{indent}{ln}", _PLAIN)))


def markdown_to_block(text: str, *, width: int | None = None, indent: str = "") -> Block:
    """Parse Markdown via ``mistune`` and project it onto a ``painted.Block``."""
    del width
    if not text or not text.strip():
        return Block.empty(0, 0)
    lines: list[Line] = []
    try:
        _render_md_tokens(_md_parser()(text) or (), lines, indent=indent)
    except Exception:
        lines = [_line((f"{indent}{ln}", _PLAIN)) for ln in text.strip().splitlines()]
    return _lines_to_block(lines)


# --- Markdown document output rendering --------------------------------------


def _fmt_cost(cost: Any) -> str:
    if cost is None:
        return "-"
    try:
        return f"${float(cost):.4f}"
    except (TypeError, ValueError):
        return str(cost)


def _fmt_tokens(tokens: Any) -> str:
    if tokens is None:
        return "-"
    try:
        return f"{int(tokens):,}"
    except (TypeError, ValueError):
        return str(tokens)


def _md_narrative_block(block: Mapping[str, Any], lines: list[str]) -> None:
    btype = block.get("type")
    if btype == "text" and block.get("text"):
        lines.extend([str(block["text"]).strip(), ""])
    elif btype == "thinking" and block.get("text"):
        lines.extend(["<details><summary>Thinking</summary>", "", str(block["text"]).strip(), "", "</details>", ""])
    elif btype == "tool_call":
        name = block.get("name") or block.get("tool_name") or "tool"
        suffix = f" ({block['status']})" if block.get("status") else ""
        lines.append(f"- Tool `{name}`{suffix}")


def _md_conversation(conv: Mapping[str, Any]) -> str:
    cid = conv.get("id", "unknown")
    ws = conv.get("workspace") or conv.get("workspace_path") or ""
    lines = [f"# {ws or cid}", ""]
    meta = (
        ("ID", cid),
        ("Harness", conv.get("harness")),
        ("Model", conv.get("model")),
        ("Started", conv.get("started_at")),
        ("Branch", conv.get("branch")),
        ("Tags", ", ".join(str(t) for t in conv.get("tags") or ()) or None),
    )
    lines.extend(f"- **{k}:** {v}" for k, v in meta if v)
    lines.append("")
    for idx, turn in enumerate(conv.get("turns") or (), start=1):
        lines.extend([f"## Turn {idx}", ""])
        if prompt := (turn.get("prompt") or turn.get("prompt_text")):
            lines.extend(["### User", "", str(prompt).strip(), ""])
        narrative = turn.get("narrative")
        if isinstance(narrative, list) and narrative:
            lines.extend(["### Assistant", ""])
            for block in narrative:
                _md_narrative_block(block, lines)
            lines.append("")
        elif resp := (turn.get("response") or turn.get("response_text")):
            lines.extend(["### Assistant", "", str(resp).strip(), ""])
    return "\n".join(lines).rstrip()


def _md_conversation_list(convs: Sequence[Mapping[str, Any]]) -> str:
    if not convs:
        return "_No conversations found._"
    if any("turns" in c for c in convs):
        return "\n\n---\n\n".join(_md_conversation(c) for c in convs)
    lines = ["| ID | Started | Workspace | Model | Turns | Tokens | Cost |", "|---|---|---|---|---:|---:|---:|"]
    for c in convs:
        lines.append(
            f"| `{str(c.get('id', ''))[:12]}` | {str(c.get('started_at') or '')[:19]} | "
            f"{c.get('workspace') or '-'} | {c.get('model') or '-'} | {c.get('prompts', c.get('turns', 0))} | "
            f"{_fmt_tokens(c.get('tokens'))} | {_fmt_cost(c.get('cost'))} |"
        )
    return "\n".join(lines)


def _md_search(payload: Mapping[str, Any]) -> str:
    lines = [f"# Search: {payload.get('q') or payload.get('query') or ''} ({payload.get('mode') or 'auto'})", ""]
    results = payload.get("results") or []
    if not results:
        return "\n".join([*lines, "_No matches._"])
    for idx, hit in enumerate(results, start=1):
        cid = hit.get("conversation_id") or hit.get("id") or ""
        score = hit.get("max_score", hit.get("score"))
        score_s = f" ({float(score):.3f})" if isinstance(score, (int, float)) else ""
        ws_s = f" — {hit['workspace']}" if hit.get("workspace") else ""
        lines.append(f"{idx}. `{cid}`{score_s}{ws_s}")
        excerpt = str(hit.get("best_excerpt") or hit.get("excerpt") or hit.get("text") or "").strip()
        if excerpt:
            lines.append(f"   > {excerpt.replace(chr(10), ' ')}")
    return "\n".join(lines)


def _md_live_sessions(sessions: Sequence[Mapping[str, Any]]) -> str:
    if not sessions:
        return "_No live sessions found._"
    lines = ["| Session | Harness | Workspace | Model | Turns |", "|---|---|---|---|---:|"]
    for s in sessions:
        lines.append(
            f"| `{str(s.get('session_id', ''))[:12]}` | {s.get('harness', '')} | "
            f"{s.get('workspace_path') or '-'} | {s.get('model') or '-'} | {s.get('turns', 0)} |"
        )
    return "\n".join(lines)


def _md_generic(payload: Mapping[str, Any]) -> str:
    lines: list[str] = []
    for k, v in payload.items():
        if k == "remainder":
            continue
        if isinstance(v, Mapping):
            lines.append(f"## {k}")
            lines.extend(f"- **{sk}:** {sv}" for sk, sv in v.items())
        elif isinstance(v, list):
            lines.append(f"## {k}")
            lines.extend(
                [f"- {json.dumps(x, ensure_ascii=False) if isinstance(x, (dict, list)) else x}" for x in v]
                or ["- _(none)_"]
            )
        else:
            lines.append(f"- **{k}:** {v}")
    return "\n".join(lines) if lines else "_Empty._"


def render_markdown(data: Any) -> str:
    """Render an op answer or domain payload as Markdown."""
    payload = _normalize(data)
    if isinstance(payload, list):
        if payload and isinstance(payload[0], Mapping) and "session_id" in payload[0]:
            return _md_live_sessions(payload)
        return "\n".join(f"- {x}" for x in payload) if payload else "_Empty._"
    if not isinstance(payload, Mapping):
        return str(payload)
    if payload.get("format") == "md" and isinstance(payload.get("content"), str):
        body = payload["content"]
    elif isinstance(payload.get("conversation"), Mapping):
        body = _md_conversation(payload["conversation"])
    elif isinstance(payload.get("turns"), list):
        body = _md_conversation(payload)
    elif isinstance(payload.get("conversations"), list):
        body = _md_conversation_list(payload["conversations"])
    elif isinstance(payload.get("results"), list) and ("q" in payload or "mode" in payload):
        body = _md_search(payload)
    elif isinstance(payload.get("sessions"), list):
        body = _md_live_sessions(payload["sessions"])
    else:
        body = _md_generic(payload)

    remainders = payload.get("remainder")
    if isinstance(remainders, list) and remainders:
        notes = [f"> Note ({r.get('kind', 'info')}): {r.get('note', '')}" for r in remainders if isinstance(r, Mapping)]
        if notes:
            body = f"{body}\n\n" + "\n".join(notes)
    return body


# --- Terminal Block rendering via painted ------------------------------------


def render_follow_turn(turn: FollowTurn, *, width: int | None = None) -> Block:
    """Render a single live :class:`siftd.peek.FollowTurn` as a ``painted.Block``."""
    parts: list[tuple[str, Style]] = [(f"[{turn.role}]", _USER if turn.role == "user" else _ASSISTANT)]
    if turn.timestamp:
        parts.append((f" {turn.timestamp}", _DIM))
    if turn.input_tokens or turn.output_tokens:
        parts.append((f" ({turn.input_tokens}in/{turn.output_tokens}out)", _DIM))
    blocks: list[Block] = [_lines_to_block([_line(*parts)])]
    if turn.text:
        blocks.append(markdown_to_block(turn.text, width=width, indent="  "))
    if turn.tool_calls:
        summary = ", ".join(f"{n}x{c}" if c > 1 else n for n, c in turn.tool_calls)
        blocks.append(_lines_to_block([_line((f"  tools: {summary}", _CODE))]))
    return join_vertical(*blocks)


def render_live_sessions_block(sessions: Sequence[LiveSession]) -> Block:
    """Render live discovered sessions as a ``painted.Block``."""
    if not sessions:
        return _lines_to_block([_line(("No live sessions found.", _DIM))])
    lines = [_line(("SESSION      HARNESS          TURNS  MODEL                WORKSPACE", _HEADING))]
    for s in sessions:
        row = f"{s.harness[:16].ljust(16)} {str(s.turns).rjust(5)}  {(s.model or '-')[:20].ljust(20)} {s.workspace_path or '-'}"
        lines.append(_line((f"{s.session_id[:12].ljust(12)} ", _LABEL), (row, _PLAIN)))
    return _lines_to_block(lines)


def _terminal_narrative_item(item: Mapping[str, Any], blocks: list[Block], width: int | None) -> None:
    btype = item.get("type")
    if btype == "text" and item.get("text"):
        blocks.append(markdown_to_block(str(item["text"]), width=width, indent="  "))
    elif btype == "thinking" and item.get("text"):
        blocks.append(_lines_to_block([_line(("  [thinking]", _DIM))]))
        blocks.append(markdown_to_block(str(item["text"]), width=width, indent="    "))
    elif btype == "tool_call":
        name = item.get("name") or item.get("tool_name") or "tool"
        status = f" ({item['status']})" if item.get("status") else ""
        blocks.append(_lines_to_block([_line((f"  tool: {name}{status}", _CODE))]))


def _terminal_conversation(conv: Mapping[str, Any], *, width: int | None = None) -> Block:
    title = str(conv.get("workspace") or conv.get("workspace_path") or conv.get("id", "unknown"))
    header = [_line((title, _HEADING))]
    meta = [f"{k}={conv[k]}" for k in ("id", "harness", "model", "started_at", "branch") if conv.get(k)]
    if conv.get("tags"):
        meta.append("tags=" + ",".join(str(t) for t in conv["tags"]))
    if meta:
        header.append(_line(("  ".join(meta), _DIM)))
    blocks: list[Block] = [_lines_to_block(header)]
    for idx, turn in enumerate(conv.get("turns") or (), start=1):
        blocks.append(_lines_to_block([_line((f"--- Turn {idx} ---", _DIM))]))
        if prompt := (turn.get("prompt") or turn.get("prompt_text")):
            blocks.append(_lines_to_block([_line(("User:", _USER))]))
            blocks.append(markdown_to_block(str(prompt), width=width, indent="  "))
        narrative = turn.get("narrative")
        if isinstance(narrative, list) and narrative:
            blocks.append(_lines_to_block([_line(("Assistant:", _ASSISTANT))]))
            for item in narrative:
                _terminal_narrative_item(item, blocks, width)
        elif resp := (turn.get("response") or turn.get("response_text")):
            blocks.append(_lines_to_block([_line(("Assistant:", _ASSISTANT))]))
            blocks.append(markdown_to_block(str(resp), width=width, indent="  "))
    return join_vertical(*blocks)


def _terminal_conversations(convs: Sequence[Mapping[str, Any]], *, width: int | None = None) -> Block:
    if not convs:
        return _lines_to_block([_line(("No conversations found.", _DIM))])
    if any("turns" in c for c in convs):
        return join_vertical(*(_terminal_conversation(c, width=width) for c in convs))
    lines = [_line(("ID           STARTED              MODEL                TURNS  TOKENS    COST      WORKSPACE", _HEADING))]
    for c in convs:
        row = (
            f"{str(c.get('started_at') or '')[:19].ljust(19)}  {str(c.get('model') or '-')[:20].ljust(20)} "
            f"{str(c.get('prompts', c.get('turns', 0))).rjust(5)}  {_fmt_tokens(c.get('tokens')).rjust(8)}  "
            f"{_fmt_cost(c.get('cost')).rjust(9)}  {c.get('workspace') or '-'}"
        )
        lines.append(_line((f"{str(c.get('id', ''))[:12].ljust(12)} ", _LABEL), (row, _PLAIN)))
    return _lines_to_block(lines)


def _terminal_search(payload: Mapping[str, Any]) -> Block:
    q = payload.get("q") or payload.get("query") or ""
    lines = [_line((f"Search: {q} ", _HEADING), (f"({payload.get('mode') or 'auto'})", _DIM))]
    results = payload.get("results") or []
    if not results:
        lines.append(_line(("No matches.", _DIM)))
        return _lines_to_block(lines)
    for hit in results:
        cid = str(hit.get("conversation_id") or hit.get("id") or "")[:12]
        score = hit.get("max_score", hit.get("score"))
        meta = (f" {float(score):.3f}" if isinstance(score, (int, float)) else "") + (
            f"  {hit['workspace']}" if hit.get("workspace") else ""
        )
        lines.append(_line((cid, _LABEL), (meta, _DIM)))
        excerpt = str(hit.get("best_excerpt") or hit.get("excerpt") or hit.get("text") or "").strip()
        if excerpt:
            lines.append(_line((f"  {excerpt.replace(chr(10), ' ')}", _PLAIN)))
    return _lines_to_block(lines)


def render_terminal(data: Any, *, op_name: str | None = None, width: int | None = None) -> Block:
    """Render an op answer or domain object into a ``painted.Block``."""
    del op_name
    if isinstance(data, FollowTurn):
        return render_follow_turn(data, width=width)
    if isinstance(data, list) and data and all(isinstance(x, LiveSession) for x in data):
        return render_live_sessions_block(data)
    payload = _normalize(data)
    if not isinstance(payload, Mapping):
        return markdown_to_block(str(payload), width=width)

    if isinstance(payload.get("conversation"), Mapping):
        body = _terminal_conversation(payload["conversation"], width=width)
    elif isinstance(payload.get("turns"), list):
        body = _terminal_conversation(payload, width=width)
    elif isinstance(payload.get("conversations"), list):
        body = _terminal_conversations(payload["conversations"], width=width)
    elif isinstance(payload.get("results"), list) and ("q" in payload or "mode" in payload):
        body = _terminal_search(payload)
    else:
        body = markdown_to_block(render_markdown(payload), width=width)

    remainders = payload.get("remainder")
    if isinstance(remainders, list) and remainders:
        rem = [
            _line((f"! [{r.get('kind', 'info')}] {r.get('note', '')}", _WARN))
            for r in remainders
            if isinstance(r, Mapping)
        ]
        if rem:
            return join_vertical(body, _lines_to_block(rem))
    return body


def emit(
    data: Any,
    *,
    fmt: str = "terminal",
    op_name: str | None = None,
    stream: TextIO | None = None,
    use_ansi: bool | None = None,
    width: int | None = None,
) -> None:
    """Emit ``data`` in ``terminal``, ``md``/``markdown``, or ``json`` format."""
    out = stream if stream is not None else sys.stdout
    mode = fmt.lower()
    if mode == "json":
        out.write(render_json(data) + "\n")
        out.flush()
    elif mode in ("md", "markdown"):
        out.write(render_markdown(data) + "\n")
        out.flush()
    elif mode == "terminal":
        print_rendered(render_terminal(data, op_name=op_name, width=width), stream=out, use_ansi=use_ansi)
    else:
        raise ValueError(f"unsupported output format: {fmt!r}")


__all__ = [
    "emit",
    "markdown_to_block",
    "print_rendered",
    "render_follow_turn",
    "render_json",
    "render_live_sessions_block",
    "render_markdown",
    "render_terminal",
    "resolve_ansi",
]
