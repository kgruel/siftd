"""Terminal, Markdown, and JSON renderers built on ``painted>=0.15.0`` and ``mistune``.

Every ``painted.print_block`` call enters through :func:`print_rendered` with an
explicit ``no_color=not use_ansi`` (enforced by ``tests/architecture/``).
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, is_dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, TextIO

import mistune
from faceplate import Answer, to_json
from painted import Block, Line, Span, Style, join_vertical, print_block

from siftd.peek import FollowTurn, LiveSession
from siftd.surface.projects import KNOWN_BY, is_known, why_there

_HEADING = Style(fg="cyan", bold=True)
_LABEL = Style(fg="yellow", bold=True)
_USER = Style(fg="green", bold=True)
_ASSISTANT = Style(fg="blue", bold=True)
_CODE = Style(fg="magenta")
_DIM = Style(dim=True)
_BOLD = Style(bold=True)
_WARN = Style(fg="yellow")
_PLAIN = Style()
_INLINE_MODS: dict[str, dict[str, Any]] = {
    "strong": {"bold": True},
    "emphasis": {"italic": True},
    "strikethrough": {"dim": True},
}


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
        return [_normalize(x) for x in data]
    return data


def render_json(data: Any, *, indent: int | None = 2) -> str:
    """Render an op answer or payload as formatted UTF-8 JSON."""
    return json.dumps(_normalize(data), indent=indent, ensure_ascii=False, allow_nan=False)


# --- Mistune Markdown AST -> painted Block -----------------------------------


@lru_cache(maxsize=1)
def _md_parser() -> Any:
    return mistune.create_markdown(renderer=None, plugins=["table", "strikethrough"])


def _line(*parts: tuple[str, Style]) -> Line:
    return Line(tuple(Span(t, s) for t, s in parts if t))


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


def _inline_spans(tokens: Sequence[dict[str, Any]] | None, style: Style) -> list[tuple[str, Style]]:
    out: list[tuple[str, Style]] = []
    for tok in tokens or ():
        kind, children = str(tok.get("type") or ""), tok.get("children")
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


def _render_md_list(tok: Mapping[str, Any], out: list[Line], indent: str) -> None:
    ordered = bool((tok.get("attrs") or {}).get("ordered", False))
    sub = f"{indent}  "
    for idx, item in enumerate(tok.get("children") or (), start=1):
        before = len(out)
        _render_md_tokens(item.get("children") or (), out, indent=sub)
        if len(out) <= before:
            continue
        first = out[before]
        marker = f"{idx}. " if ordered else "- "
        parts: list[tuple[str, Style]] = [(indent + marker, _LABEL)]
        parts.extend(
            (sp.text[len(sub) :] if i == 0 and sp.text.startswith(sub) else sp.text, sp.style)
            for i, sp in enumerate(first.spans)
        )
        out[before] = _line(*parts)


def _render_md_table(tok: Mapping[str, Any], out: list[Line], indent: str) -> None:
    def cell_txt(cell: Mapping[str, Any]) -> str:
        return "".join(t for t, _ in _inline_spans(cell.get("children"), _PLAIN)).strip()

    rows: list[list[str]] = []
    for part in tok.get("children") or ():
        if part.get("type") == "table_head":
            rows.append([cell_txt(c) for c in part.get("children") or ()])
        elif part.get("type") == "table_body":
            rows.extend([cell_txt(c) for c in r.get("children") or ()] for r in part.get("children") or ())
    if not rows:
        return
    cols = max(len(r) for r in rows)
    widths = [max((len(r[i]) if i < len(r) else 0) for r in rows) for i in range(cols)]
    for idx, row in enumerate(rows):
        cells = " | ".join((row[i] if i < len(row) else "").ljust(widths[i]) for i in range(cols))
        out.append(_line((f"{indent}{cells}", _BOLD if idx == 0 else _PLAIN)))
        if idx == 0:
            out.append(_line((f"{indent}{'-+-'.join('-' * w for w in widths)}", _DIM)))


def _render_md_block(kind: str, tok: Mapping[str, Any], out: list[Line], indent: str) -> None:
    if kind == "heading":
        lvl = int((tok.get("attrs") or {}).get("level", 1))
        out.append(_line((f"{indent}{'#' * lvl} ", _HEADING), *_inline_spans(tok.get("children"), _HEADING)))
    elif kind in ("paragraph", "block_text"):
        spans = _inline_spans(tok.get("children"), _PLAIN)
        out.append(_line(*([(indent, _PLAIN), *spans] if indent else spans)))
    elif kind == "block_code":
        if info := str((tok.get("attrs") or {}).get("info") or "").strip():
            out.append(_line((f"{indent}  [{info}]", _DIM)))
        out.extend(_line((f"{indent}  {ln}", _CODE)) for ln in str(tok.get("raw") or "").rstrip("\n").splitlines())
    else:
        out.extend(_line((f"{indent}{ln}", _PLAIN)) for ln in str(tok.get("raw") or "").splitlines())


_MD_COMPLEX: dict[str, Any] = {
    "list": _render_md_list,
    "table": _render_md_table,
    "block_quote": lambda tok, out, ind: _render_md_tokens(tok.get("children") or (), out, indent=f"{ind}| "),
    "thematic_break": lambda _tok, out, ind: out.append(_line((f"{ind}{'-' * 24}", _DIM))),
}


def _render_md_tokens(tokens: Sequence[dict[str, Any]], out: list[Line], *, indent: str = "") -> None:
    for tok in tokens:
        kind = str(tok.get("type") or "")
        if kind == "blank_line":
            continue
        if handler := _MD_COMPLEX.get(kind):
            handler(tok, out, indent)
        else:
            _render_md_block(kind, tok, out, indent)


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


def _fmt_num(val: Any, kind: str) -> str:
    if val is None:
        return "-"
    try:
        return f"${float(val):.4f}" if kind == "cost" else f"{int(val):,}"
    except (TypeError, ValueError):
        return str(val)


def _fmt_tool_bullet(blk: Mapping[str, Any]) -> str:
    name = blk.get("name") or blk.get("tool_name") or "tool"
    count = blk.get("count")
    times = f" x{count}" if isinstance(count, int) and count > 1 else ""
    suffix = f" ({blk['status']})" if blk.get("status") else ""
    return f"- Tool `{name}`{times}{suffix}"


def _md_narrative_block(blk: Mapping[str, Any], lines: list[str]) -> None:
    bt = blk.get("type")
    if bt == "tool_call":
        lines.append(_fmt_tool_bullet(blk))
        return
    if bt == "tool_calls" and isinstance(blk.get("tools"), list):
        lines.extend(_fmt_tool_bullet(t) for t in blk["tools"] if isinstance(t, Mapping))
        return
    body = blk.get("content") or blk.get("text")
    if not body:
        return
    txt = str(body).strip()
    if bt == "text":
        lines.extend([txt, ""])
    elif bt == "thinking":
        lines.extend(["<details><summary>Thinking</summary>", "", txt, "", "</details>", ""])
    elif bt in ("tool_result", "tool_output"):
        lines.extend(["```", txt, "```", ""])


def _md_conversation(conv: Mapping[str, Any]) -> str:
    cid = conv.get("id", "unknown")
    title, project, workspace = conv.get("title"), conv.get("project"), conv.get("workspace")
    lines = [f"# {title or project or workspace or cid}", ""]
    meta = [
        ("ID", cid),
        ("Project", _project_and_why(conv)),
        ("Workspace", workspace),
        ("Harness", conv.get("harness")),
        ("Model", conv.get("model")),
        ("Started", conv.get("started_at")),
        ("Branch", conv.get("branch")),
        ("Tags", ", ".join(map(_tag_and_whose(conv), conv.get("tags") or ())) or None),
    ]
    lines.extend(f"- **{k}:** {v}" for k, v in meta if v)
    lines.append("")
    for idx, turn in enumerate(conv.get("turns") or (), start=1):
        lines.extend([f"## Turn {idx}", ""])
        if prompt := (turn.get("prompt") or turn.get("prompt_text")):
            lines.extend(["### User", "", str(prompt).strip(), ""])
        narrative = turn.get("narrative")
        if isinstance(narrative, list) and narrative:
            lines.extend(["### Assistant", ""])
            for blk in narrative:
                if isinstance(blk, Mapping):
                    _md_narrative_block(blk, lines)
            lines.append("")
        elif resp := (turn.get("response") or turn.get("response_text")):
            lines.extend(["### Assistant", "", str(resp).strip(), ""])
    return "\n".join(lines).rstrip()


def _tag_and_whose(conv: Mapping[str, Any]) -> Callable[[object], str]:
    """How a tag of a conversation is written: with a word for one that it has by its project."""
    by_project = frozenset(conv.get("project_tags") or ())
    return lambda tag: f"{tag} (its project's)" if tag in by_project else str(tag)


def _project_and_why(conv: Mapping[str, Any]) -> str | None:
    """The project of a conversation, by what that is known, and what follows for a server that is sent this project
    alone: a guess is not sent. None without one, or where the title says it and nobody knows more."""
    if not (project := conv.get("project")):
        return None
    if not conv.get("project_by"):
        return str(project) if conv.get("title") else None
    held_back = "" if is_known(conv) else "; not sent to a server for this project"
    return f"{project} ({why_there(conv)}{held_back})"


def _md_table(headers: Sequence[str], align: Sequence[str], rows: Sequence[Sequence[str]], empty: str) -> str:
    if not rows:
        return empty
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(align) + "|"]
    out.extend("| " + " | ".join(r) + " |" for r in rows)
    return "\n".join(out)


def _where(row: Mapping[str, Any]) -> str:
    """Where a listed conversation ran: its project, by the one name every surface gives it."""
    conv = row.get("conversation")
    said = conv if isinstance(conv, Mapping) else row
    return str(said.get("project") or said.get("workspace") or "")


def _md_search(payload: Mapping[str, Any]) -> str:
    lines = [f"# Search: {payload.get('q') or payload.get('query') or ''} ({payload.get('mode') or 'auto'})", ""]
    results = payload.get("results") or []
    if not results:
        return "\n".join([*lines, "_No matches._"])
    for idx, hit in enumerate(results, start=1):
        cid = hit.get("conversation_id") or hit.get("id") or ""
        score = hit.get("max_score", hit.get("score"))
        ws = _where(hit)
        meta = (f" ({float(score):.3f})" if isinstance(score, (int, float)) else "") + (f" — {ws}" if ws else "")
        lines.append(f"{idx}. `{cid}`{meta}")
        if ex := str(hit.get("best_excerpt") or hit.get("excerpt") or hit.get("text") or "").strip():
            lines.append(f"   > {ex.replace(chr(10), ' ')}")
    return "\n".join(lines)


def _md_generic(payload: Mapping[str, Any]) -> str:
    lines: list[str] = []
    for k, v in payload.items():
        if k == "remainder":
            continue
        if isinstance(v, Mapping):
            lines.extend([f"## {k}", *(f"- **{sk}:** {sv}" for sk, sv in v.items())])
        elif isinstance(v, list):
            items = [f"- {json.dumps(x, ensure_ascii=False) if isinstance(x, (dict, list)) else x}" for x in v]
            lines.extend([f"## {k}", *(items or ["- _(none)_"])])
        else:
            lines.append(f"- **{k}:** {v}")
    return "\n".join(lines) if lines else "_Empty._"


def _known_by(project: Mapping[str, Any]) -> list[str]:
    """How many conversations are known to be in a project by what, the most first."""
    return [f"{count:,} {KNOWN_BY[by]}" for by, count in project["known"].items()]


def _said_of(project: Mapping[str, Any]) -> list[str]:
    """What people said of a project: its tags, and what is in it."""
    said = [("tag", one["tag"], one.get("owner")) for one in project["tags"]]
    for rule in project["rules"]:
        kind = "folder" if "folder" in rule else "repository"
        said.append((kind, rule[kind], rule.get("owner")))
    return [f"{kind} {name}{f', says {owner}' if owner else ''}" for kind, name, owner in said]


def _in_no_project(payload: Mapping[str, Any]) -> str:
    return f"{_conversations(payload['without'])} {'is' if payload['without'] == 1 else 'are'} in no project"


def _md_projects(payload: Mapping[str, Any]) -> str:
    rows = [
        (
            str(project["name"]),
            f"{project['conversations']:,}",
            str(project["last_activity"] or "-")[:10],
            "<br>".join(_known_by(project)) or "-",
            "<br>".join(_said_of(project)) or "-",
        )
        for project in payload["projects"]
    ]
    headers = ("Project", "Conversations", "Last", "Known by", "What people said")
    table = _md_table(headers, ("---", "---:", "---", "---", "---"), rows, "_No projects._")
    return f"{table}\n\n{_in_no_project(payload)}" if payload["without"] else table


def _is_projects(payload: Mapping[str, Any]) -> bool:
    return "projects" in payload and "without" in payload


def _conversations(count: int) -> str:
    return "1 conversation" if count == 1 else f"{count:,} conversations"


def _about(payload: Mapping[str, Any]) -> str:
    """What a person said something of."""
    counts = (
        (payload["about"] - payload["folders"] - payload["repositories"], "conversation", "conversations"),
        (payload["folders"], "folder", "folders"),
        (payload["repositories"], "repository", "repositories"),
    )
    return " and ".join(f"{count:,} {one if count == 1 else many}" for count, one, many in counts if count)


def _said_lines(payload: Mapping[str, Any]) -> list[str]:
    """The answer to who says which project things are in."""
    project, changed, moved = payload["project"], payload["changed"], payload["moved"]
    if project is None:
        lines = [f"Taken back, for {_about(payload)}" if changed else "Nothing was said of that before"]
    else:
        lines = [f"In {project} now: {_about(payload)}" if changed else f"That was said to be in {project} already"]
    if changed and payload["indexed"]:
        changes = "changes" if moved == 1 else "change"
        lines.append(f"{_conversations(moved) if moved else 'No conversation'} {changes} project by that")
    for one in payload["conversations"]:
        lines.append(f"  {one['id'][:14]}: {_project_and_why(one) or 'in no project'}")
    return lines


def _is_said_of_projects(payload: Mapping[str, Any]) -> bool:
    return "moved" in payload and "changed" in payload


_MOST_KINDS = 20  # of a list in the answer of `siftd doctor`; --json has them all


def _doctor_entries(entries: Sequence[Mapping[str, Any]]) -> list[str]:
    lines = []
    for e in entries[:_MOST_KINDS]:
        count = "1 record" if e["records"] == 1 else f"{e['records']:,} records"
        since = f" since {e['since'][:10]}" if e["since"] else ""
        whose = f" of {e['owner']}" if e.get("owner") else ""
        lines += [
            f"- {e['harness']} `{e['reason']}`: {count} in {_logs(e['logs'])}{since}",
            f"  first at {e['example']}{whose}",
        ]
    more = len(entries) - _MOST_KINDS
    return [*lines, f"- and {more:,} more: --json lists them all"] if more > 0 else lines


def _logs(count: int) -> str:
    return "1 log" if count == 1 else f"{count:,} logs"


def _doctor_unread(answer: Mapping[str, Any]) -> list[str]:
    unread: Sequence[Mapping[str, Any]] = answer["logs_left_out"]
    by_kind: dict[tuple[str, str], list[str]] = {}
    for log in unread:
        whose = f" of {log['owner']}" if log.get("owner") else ""
        by_kind.setdefault((log["kind"], log["why"]), []).append(f"  {log['address']}{whose}")
    lines = []
    for (kind, why), named in sorted(by_kind.items(), key=lambda entry: (-len(entry[1]), entry[0])):
        lines += [f"- {_logs(len(named))} (`{kind}`): {why}", *named[:_MOST_KINDS]]
        if (more := len(named) - _MOST_KINDS) > 0:
            lines.append(f"  and {more:,} more: --json lists them all")
    erase = next((log["erase"] for log in unread if "erase" in log), None)
    return [
        f"{_logs(len(unread))} could not be read. Nothing of what they say is in the index:",
        "",
        *lines,
        "",
        "Each is read again once it changes, or once siftd or harnesslog is another version",
        f"(`{answer['harnesslog']['upgrade']}`), and `siftd rebuild` tries them all.",
        *([f"To do away with one for good: `{erase}`, then `siftd ingest`."] if erase else []),
    ]


def _doctor_unknown(answer: Mapping[str, Any]) -> list[str]:
    harnesslog, unknown = answer["harnesslog"], answer["not_recognized"]
    records = sum(e["records"] for e in unknown)
    what = "the kind of 1 record" if records == 1 else f"the kinds of {records:,} records"
    if answer["index"]["standing"] == "other-harnesslog":
        who, then = f"The harnesslog that read the logs did not know {what}", []
    else:
        who = f"harnesslog {harnesslog['version']} does not know {what}"
        then = [
            "",
            f"A newer harnesslog may know them: `{harnesslog['upgrade']}`, then `siftd ingest`.",
            f"If it does not, tell its author: {harnesslog['issues']}",
        ]
    return [f"{who}. What they say may be missing here:", "", *_doctor_entries(unknown), *then]


def _doctor_lines(answer: Mapping[str, Any]) -> list[str]:
    """The answer of `siftd doctor` in lines, which read the same in a terminal and as Markdown."""
    parts: list[list[str]] = []
    if answer["ok"]:
        version = answer["harnesslog"]["version"]
        parts.append([f"Nothing to report: harnesslog {version} knows every kind of record in the logs of the index."])
    if answer["logs_left_out"]:
        parts.append(_doctor_unread(answer))
    if answer["not_recognized"]:
        parts.append(_doctor_unknown(answer))
    if findings := answer["findings"]:
        parts.append(["Worth knowing:", "", *(f"- {finding['note']}" for finding in findings)])
    if usual := answer["left_out"]:
        why = [
            "Also left out, as in most archives, and no sign of a new format: lines cut off when a harness was",
            "stopped, records whose other half is not in the log, and token counts that a log leaves open.",
        ]
        parts.append([*why, "", *_doctor_entries(usual)])
    return [line for part in parts for line in ("", *part)][1:]


def _is_doctor(payload: Mapping[str, Any]) -> bool:
    return "not_recognized" in payload and "findings" in payload


def _md_live_sessions(sessions: Sequence[Mapping[str, Any]]) -> str:
    rows = [
        (
            f"`{str(s.get('session_id', ''))[:12]}`",
            str(s.get("harness", "")),
            str(s.get("workspace_path") or "-"),
            str(s.get("model") or "-"),
            str(s.get("turns", 0)),
        )
        for s in sessions
    ]
    return _md_table(
        ("Session", "Harness", "Workspace", "Model", "Turns"),
        ("---", "---", "---", "---", "---:"),
        rows,
        "_No live sessions found._",
    )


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
    elif _is_projects(payload):
        body = _md_projects(payload)
    elif _is_said_of_projects(payload):
        body = "\n".join(f"- {line.strip()}" for line in _said_lines(payload))
    elif isinstance(payload.get("conversation"), Mapping):
        body = _md_conversation(payload["conversation"])
    elif isinstance(payload.get("turns"), list):
        body = _md_conversation(payload)
    elif isinstance(payload.get("conversations"), list):
        convs = payload["conversations"]
        if any("turns" in c for c in convs):
            body = "\n\n---\n\n".join(_md_conversation(c) for c in convs)
        else:
            rows = [
                (
                    f"`{str(c.get('id', ''))[:12]}`",
                    str(c.get("started_at") or "")[:19],
                    _where(c) or "-",
                    str(c.get("model") or "-"),
                    str(c.get("prompts", c.get("turns", 0))),
                    _fmt_num(c.get("tokens"), "tok"),
                    _fmt_num(c.get("cost"), "cost"),
                )
                for c in convs
            ]
            body = _md_table(
                ("ID", "Started", "Project", "Model", "Turns", "Tokens", "Cost"),
                ("---", "---", "---", "---", "---:", "---:", "---:"),
                rows,
                "_No conversations found._",
            )
    elif isinstance(payload.get("results"), list) and ("q" in payload or "mode" in payload):
        body = _md_search(payload)
    elif _is_doctor(payload):
        body = "\n".join(_doctor_lines(payload))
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
        harness_col = s.harness[:16].ljust(16)
        turns_col = str(s.turns).rjust(5)
        model_col = (s.model or "-")[:20].ljust(20)
        row = f"{harness_col} {turns_col}  {model_col} {s.workspace_path or '-'}"
        lines.append(_line((f"{s.session_id[:12].ljust(12)} ", _LABEL), (row, _PLAIN)))
    return _lines_to_block(lines)


def _terminal_conversations(convs: Sequence[Mapping[str, Any]], *, width: int | None = None) -> Block:
    if not convs:
        return _lines_to_block([_line(("No conversations found.", _DIM))])
    if any("turns" in c for c in convs):
        return markdown_to_block("\n\n---\n\n".join(_md_conversation(c) for c in convs), width=width)
    lines = [
        _line(("ID           STARTED              MODEL                TURNS  TOKENS    COST      PROJECT", _HEADING))
    ]
    for c in convs:
        row = (
            f"{str(c.get('started_at') or '')[:19].ljust(19)}  {str(c.get('model') or '-')[:20].ljust(20)} "
            f"{str(c.get('prompts', c.get('turns', 0))).rjust(5)}  {_fmt_num(c.get('tokens'), 'tok').rjust(8)}  "
            f"{_fmt_num(c.get('cost'), 'cost').rjust(9)}  {_where(c) or '-'}"
        )
        lines.append(_line((f"{str(c.get('id', ''))[:12].ljust(12)} ", _LABEL), (row, _PLAIN)))
    return _lines_to_block(lines)


def _terminal_projects(payload: Mapping[str, Any]) -> Block:
    if not payload["projects"]:
        return _lines_to_block([_line(("No projects.", _DIM)), _line((_in_no_project(payload), _PLAIN))])
    width = max(len("PROJECT"), *(len(str(project["name"])) for project in payload["projects"]))
    lines = [_line((f"{'PROJECT'.ljust(width)}  CONVERSATIONS  LAST", _HEADING))]
    for project in payload["projects"]:
        row = f"{project['conversations']:>13,}  {str(project['last_activity'] or '-')[:10]}"
        lines.append(_line((f"{str(project['name']).ljust(width)}  ", _LABEL), (row, _PLAIN)))
        lines += [_line((f"  {said}", _PLAIN)) for said in _said_of(project)]
        lines += [_line((f"  {known}", _DIM)) for known in _known_by(project)]
    if payload["without"]:
        lines.append(_line((_in_no_project(payload), _PLAIN)))
    return _lines_to_block(lines)


def _terminal_search(payload: Mapping[str, Any]) -> Block:
    q = payload.get("q") or payload.get("query") or ""
    lines = [_line((f"Search: {q} ", _HEADING), (f"({payload.get('mode') or 'auto'})", _DIM))]
    results = payload.get("results") or []
    if not results:
        return _lines_to_block([*lines, _line(("No matches.", _DIM))])
    for hit in results:
        cid = str(hit.get("conversation_id") or hit.get("id") or "")[:12]
        score = hit.get("max_score", hit.get("score"))
        ws = _where(hit)
        meta = (f" {float(score):.3f}" if isinstance(score, (int, float)) else "") + (f"  {ws}" if ws else "")
        lines.append(_line((cid, _LABEL), (meta, _DIM)))
        if ex := str(hit.get("best_excerpt") or hit.get("excerpt") or hit.get("text") or "").strip():
            lines.append(_line((f"  {ex.replace(chr(10), ' ')}", _PLAIN)))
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

    if _is_projects(payload):
        body = _terminal_projects(payload)
    elif _is_said_of_projects(payload):
        body = _lines_to_block([_line((ln, _PLAIN)) for ln in _said_lines(payload)])
    elif isinstance(payload.get("conversations"), list):
        body = _terminal_conversations(payload["conversations"], width=width)
    elif isinstance(payload.get("results"), list) and ("q" in payload or "mode" in payload):
        body = _terminal_search(payload)
    elif _is_doctor(payload):
        body = _lines_to_block([_line((ln, _PLAIN)) for ln in _doctor_lines(payload)])
    else:
        body = markdown_to_block(render_markdown({k: v for k, v in payload.items() if k != "remainder"}), width=width)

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
