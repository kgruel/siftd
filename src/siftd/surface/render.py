"""Terminal, Markdown, and JSON renderers built on ``painted>=0.15.0`` and ``mistune``.

Every ``painted.print_block`` call enters through :func:`print_rendered` with an
explicit ``no_color=not use_ansi`` (enforced by ``tests/architecture/``).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, is_dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, TextIO

import mistune
from faceplate import Answer, to_json
from painted import Block, Line, Span, Style, join_vertical, print_block

from siftd.index._rules import OPENING_CHARS, cut_line, safe_instant, safe_utc_z
from siftd.paths import local_tz, log_file
from siftd.peek import FollowTurn, LiveSession
from siftd.surface.projects import KNOWN_BY, is_known, why_there
from siftd.surface.when import ago, lately, told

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


def on_one_line(text: str, most: int) -> str:
    """At most so much of what somebody wrote, elsewhere too, as it can stand in a line on a terminal."""
    line = " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())
    return line if len(line) <= most else f"{line[: most - 1]}…"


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


def text_to_block(lines: Sequence[str]) -> Block:
    """``lines`` as they are."""
    return _lines_to_block([_line((ln, _PLAIN)) for ln in lines])


# --- Markdown document output rendering --------------------------------------


def counted(count: int, one: str, many: str | None = None) -> str:
    """``count`` of something in words: "1 log", "3,560 conversations"."""
    return f"{count:,} {one if count == 1 else many or f'{one}s'}"


def sized(size: int) -> str:
    """A number of bytes, in MiB or, under a tenth of one, in KiB."""
    return f"{size / 2**20:,.1f} MiB" if size >= 2**20 // 10 else f"{size / 2**10:,.1f} KiB"


def _fmt_tool_bullet(blk: Mapping[str, Any]) -> str:
    name = blk.get("name") or blk.get("tool_name") or "tool"
    count = blk.get("count")
    times = f" x{count}" if isinstance(count, int) and count > 1 else ""
    suffix = f" ({blk['status']})" if blk.get("status") else ""
    return f"- Tool `{name}`{times}{suffix}"


def tool_text(stored: str) -> str:
    """What a tool was given, or gave back, as the index stores it (JSON): the command, the text, or else the JSON."""
    try:
        value = json.loads(stored)
    except ValueError:
        return stored
    if isinstance(value, dict):
        if isinstance(command := value.get("command") or value.get("cmd"), str):
            return command
        if value.keys() in ({"content"}, {"output"}):  # what a tool gave back, by one harness and by another
            (value,) = value.values()
    if isinstance(value, list) and value and None not in (parts := [_said_in(part) for part in value]):
        return "\n".join(map(str, parts))
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _said_in(part: Any) -> str | None:
    """A part of what a tool gave back, where it is a text or a picture."""
    if not isinstance(part, dict):
        return None
    text = part.get("text")
    return text if isinstance(text, str) else "[picture]" if part.get("type") in ("image", "input_image") else None


def _fenced(text: str) -> list[str]:
    fence = "`" * max(3, 1 + max(map(len, re.findall("`+", text)), default=0))
    return ["", fence, text.strip("\n"), fence, ""]


def _md_narrative_block(blk: Mapping[str, Any], lines: list[str]) -> None:
    bt = blk.get("type")
    if bt == "tool_call":
        lines.append(_fmt_tool_bullet(blk))
        for part in ("input", "result"):
            if stored := blk.get(part):
                lines.extend(_fenced(tool_text(str(stored))))
        return
    if bt == "tool_calls" and isinstance(blk.get("tools"), list):
        lines.extend(_fmt_tool_bullet(t) for t in blk["tools"] if isinstance(t, Mapping))
        return
    body = blk.get("content") or blk.get("text")
    if not body:
        return
    if lines and lines[-1].startswith("- Tool "):
        lines.append("")  # else what follows is read as part of the list
    txt = str(body).strip()
    if bt == "text":
        lines.extend([txt, ""])
    elif bt == "thinking":
        lines.extend(["<details><summary>Thinking</summary>", "", txt, "", "</details>", ""])
    elif bt in ("tool_result", "tool_output"):
        lines.extend(["```", txt, "```", ""])


def _turns_said(conv: Mapping[str, Any]) -> str | None:
    """Which of its turns are there, by the numbers `siftd show` takes."""
    turns, count = conv.get("turns") or (), conv.get("turn_count")
    if count is None:
        return None
    if not turns or len(turns) == count:
        return f"{count}, counted from 0"
    first, last = turns[0]["turn"], turns[-1]["turn"]
    return f"{first if first == last else f'{first} to {last}'}, of 0 to {count - 1}"


def _md_conversation(conv: Mapping[str, Any]) -> str:
    cid = conv.get("id", "unknown")
    title, project, workspace = conv.get("title"), conv.get("project"), conv.get("workspace")
    lines = [f"# {title or project or workspace or cid}", ""]
    meta = [
        ("ID", cid),
        ("Project", _project_and_why(conv)),
        ("Came from", _came_from(conv)),
        ("Workspace", workspace),
        ("Harness", conv.get("harness")),
        ("Model", conv.get("model")),
        ("Started", conv.get("started_at")),
        ("Branch", conv.get("branch")),
        ("Tags", ", ".join(map(_tag_and_whose(conv), conv.get("tags") or ())) or None),
        ("Turns", _turns_said(conv)),
    ]
    lines.extend(f"- **{k}:** {v}" for k, v in meta if v)
    lines.append("")
    for idx, turn in enumerate(conv.get("turns") or ()):
        lines.extend([f"## Turn {turn.get('turn', idx)}", ""])
        if prompt := (turn.get("prompt") or turn.get("prompt_text")):
            lines.extend(["### User", "", str(prompt).strip(), ""])
        narrative = turn.get("narrative")
        if isinstance(narrative, list) and narrative:
            lines.extend(["### Assistant", ""])
            if calls := turn.get("calls"):  # counted, by who left the calls themselves out
                lines.extend([f"[{calls}]", ""])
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


def _came_from(conv: Mapping[str, Any]) -> str | None:
    """Who alone vouches for what a conversation says, if that is a server that is sent some projects only."""
    came = conv.get("came_from")
    return f"{came['server']}, which says it is {came['device']}'s" if isinstance(came, Mapping) else None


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


def _from(row: Mapping[str, Any]) -> str:
    """The server that alone vouches for what a listed conversation says, if that is one for some projects."""
    came = (row.get("conversation") or row).get("came_from")
    return f"from {came['server']}" if isinstance(came, Mapping) else ""


def _nothing_found(payload: Mapping[str, Any], *, words: bool = False) -> str:
    """What an answer with nothing in it says: first whether anything is still to be taken in. ``words``: it was
    searched for some."""
    elsewhere = " Only what was asked and said is searched, not what tools printed: other words may find it."
    other = elsewhere if words else ""
    if (state := payload.get("not_taken_in")) is None:
        return f"Nothing found.{other}"
    if made_with := state.get("made_with"):
        return (
            f"Nothing found, but the index was made with {made_with}, and nothing new comes into it: `siftd upgrade`, "
            "or `siftd rebuild`, which makes it anew with this one and takes many minutes with thousands of "
            "conversations."
        )
    waiting, behind = state["logs"], state["not_indexed"]
    more = f"{counted(waiting, 'log')} on this machine {'says' if waiting == 1 else 'say'} more than siftd has taken in"
    kept = f"{counted(behind, 'log')} {'is' if behind == 1 else 'are'} captured and not in the index"
    if lacks := " and ".join(said for count, said in ((waiting, more), (behind, kept)) if count):
        return f"Nothing found, but {lacks}: `siftd ingest`, then ask again."
    left = {"still being written (`siftd peek`)": "still_written", "that cannot be read (`siftd doctor`)": "unreadable"}
    but = " and ".join(f"{state[name]:,} {which}" for which, name in left.items() if state[name])
    return f"Nothing found. Every log on this machine is taken in{f' but {but}' if but else ''}.{other}"


_WHOLE_HITS = 3  # the first ones, which are read; of the others a line tells which to turn to


def _hits(payload: Mapping[str, Any]) -> list[tuple[str, str, list[tuple[str, bool]], str]]:
    """Of each hit the ID, where and when it was said, the passage, in pieces, each with whether it was searched, and
    what was replied to it."""
    hits = []
    for nth, hit in enumerate(payload["results"]):
        when = hit.get("said_at") or (hit.get("conversation") or hit).get("started_at")
        turn = hit.get("turn", hit.get("turn_index"))
        about = (
            told(when, local_tz())[:10],
            _where(hit),
            _from(hit),
            "" if turn is None else f"turn {turn}",
            "searched siftd" if hit.get("searched_siftd") else "",
            "not all of the words" if hit.get("all_words") is False else "",
        )
        passage = " ".join(str(hit.get("best_excerpt") or hit.get("text") or "").split())
        if nth >= _WHOLE_HITS:
            passage = _around_the_first(passage)
        pieces = [(piece, at % 2 == 1) for at, piece in enumerate(_MARKED.split(passage)) if piece]
        reply = str(hit.get("reply") or "")
        hits.append((str(hit["conversation_id"])[:12], "  ".join(filter(None, about)), pieces, reply))
    return hits


def _around_the_first(passage: str) -> str:
    """As much of ``passage`` as goes on a line, with the first word that was found."""
    if len(passage) <= OPENING_CHARS:
        return passage
    found = _MARKED.search(passage)
    start = max(0, found.start() - OPENING_CHARS // 3) if found else 0
    if start:
        start = passage.find(" ", start) + 1
    kept = cut_line(passage[start:])
    if kept.count(">>>") > kept.count("<<<"):  # cut within a mark
        kept = kept[: kept.rindex(">>>")].rstrip() + "…"
    return f"{'…' if start else ''}{kept}"


_MARKED = re.compile(r">>>(.+?)<<<")  # as `search_index` marks the words it found


def _read_on(payload: Mapping[str, Any]) -> str:
    """The command that reads the first hit."""
    first = payload["results"][0]
    turn = first.get("turn", first.get("turn_index"))
    return f"siftd show {first['conversation_id'][:12]}{'' if turn is None else f' --at-turn {turn}'}"


def _md_search(payload: Mapping[str, Any]) -> str:
    if not payload["results"]:
        return _nothing_found(payload, words=True)
    lines = []
    for idx, (sid, about, passage, reply) in enumerate(_hits(payload), start=1):
        said = "".join(f"**{piece}**" if found else piece for piece, found in passage)
        lines += [f"{idx}. `{sid}` {about}", f"   > {said}", *([f"   > Reply: {reply}"] if reply else [])]
    return "\n".join([*lines, "", f"Read on: `{_read_on(payload)}`"])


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
    return counted(count, "conversation")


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
        count = counted(e["records"], "record")
        since = f" since {e['since'][:10]}" if e["since"] else ""
        whose = f" of {e['owner']}" if e.get("owner") else ""
        lines += [
            f"- {e['harness']} `{e['reason']}`: {count} in {counted(e['logs'], 'log')}{since}",
            f"  first at {e['example']}{whose}",
        ]
    more = len(entries) - _MOST_KINDS
    return [*lines, f"- and {more:,} more: --json lists them all"] if more > 0 else lines


def _doctor_unread(answer: Mapping[str, Any]) -> list[str]:
    unread: Sequence[Mapping[str, Any]] = answer["logs_left_out"]
    by_kind: dict[tuple[str, str], list[str]] = {}
    for log in unread:
        whose = f" of {log['owner']}" if log.get("owner") else ""
        by_kind.setdefault((log["kind"], log["why"]), []).append(f"  {log['address']}{whose}")
    lines = []
    for (kind, why), named in sorted(by_kind.items(), key=lambda entry: (-len(entry[1]), entry[0])):
        lines += [f"- {counted(len(named), 'log')} (`{kind}`): {why}", *named[:_MOST_KINDS]]
        if (more := len(named) - _MOST_KINDS) > 0:
            lines.append(f"  and {more:,} more: --json lists them all")
    erase = next((log["erase"] for log in unread if "erase" in log), None)
    return [
        f"{counted(len(unread), 'log')} could not be read. Nothing of what they say is in the index:",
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


def _doctor_last_runs(runs: Sequence[Mapping[str, Any]]) -> list[str]:
    lines, zone = [], local_tz()
    for run in runs:
        how = {"ok": "went well", "partly": "not whole"}.get(run["ended"], run["ended"])
        if run["ended"] != "ok":
            how += f": {run['said']}"
            if run["went_well_at"]:
                how += f". It last went well {lately(run['went_well_at'], zone)}"
        lines.append(f"- {run['what']}: {lately(run['at'], zone)}, {how}")
    return [f"What siftd did last, by {log_file()}:", "", *lines]


_MOST_UNPRICED = 5


def _doctor_unpriced(unpriced: Mapping[str, Any]) -> list[str]:
    models: Sequence[Mapping[str, Any]] = unpriced["models"]
    lines = []
    for m in models[:_MOST_UNPRICED]:
        served = f", served by {m['provider']}" if m["provider"] else ""
        count = f"{counted(m['conversations'], 'conversation')}, {counted(m['tokens'], 'token')}"
        lines.append(f"- {m['model']}{served}: {count}")
    if (more := len(models) - _MOST_UNPRICED) > 0:
        lines.append(f"- and {more:,} more: --json lists them all")
    return [
        "No price is known for these, so no cost that siftd shows counts their tokens:",
        "",
        *lines,
        "",
        f"The newest price that comes with siftd is from {unpriced['prices_as_of']}. Prices of your own go in",
        f"{unpriced['own_prices']}, and the next ingest makes the index anew with them.",
    ]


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
    if names := answer["turned_off"]:
        parts.append([f"Turned off in config.toml: {_and(names)}. What siftd has of their logs stays."])
    if (unknown := answer["unknown_keys"])["keys"]:
        by_note: dict[str, list[str]] = {}
        for entry in unknown["keys"]:
            by_note.setdefault(entry["note"], []).append(f"`{entry['key']}`")
        lines = [f"- {_and(keys)}: {note}" for note, keys in by_note.items()]
        parts.append([f"{unknown['config']} sets what siftd does not have, or not any more:", "", *lines])
    if usual := answer["left_out"]:
        why = [
            "Also left out, as in most archives, and no sign of a new format: lines cut off when a harness was",
            "stopped, records whose other half is not in the log, and token counts that a log leaves open.",
        ]
        parts.append([*why, "", *_doctor_entries(usual)])
    if answer["unpriced"]["models"]:
        parts.append(_doctor_unpriced(answer["unpriced"]))
    if answer["last_runs"]:
        parts.append(_doctor_last_runs(answer["last_runs"]))
    return [line for part in parts for line in ("", *part)][1:]


def _is_doctor(payload: Mapping[str, Any]) -> bool:
    return "not_recognized" in payload and "findings" in payload


# --- What a command that changes or reports something says, to a person -------

_MOST_NAMED = 10  # of a list in such an answer; --json has them all


def _and(names: Sequence[str]) -> str:
    """ "a", "a and b", "a, b and c"."""
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))


def _some(names: Sequence[str]) -> str:
    more = len(names) - _MOST_NAMED
    return f"{', '.join(names[:_MOST_NAMED])} and {more:,} more" if more > 0 else _and(names)


def _logs_read(capture: Mapping[str, Any]) -> tuple[int, int]:
    """How many of the logs a capture names had something new for the vault, and how many are still being written."""
    results = capture.get("results") or ()
    return sum(r["bytes"] > 0 for r in results), sum(r["held"] > 0 for r in results)


def _still_written(held: int, *, of_logs: bool = False) -> str:
    if not held:
        return ""
    what = counted(held, "log") if of_logs else f"{held:,}"
    return f"; {what} {'is' if held == 1 else 'are'} still being written and {'comes' if held == 1 else 'come'} later"


def _said_of_logs(capture: Mapping[str, Any]) -> str:
    total, (new, held) = capture["captured"], _logs_read(capture)
    if not total:
        return "No logs found."
    if not new:
        return f"Nothing new in {counted(total, 'log')}{_still_written(held)}."
    were = "was" if new == 1 else "were"
    return f"{counted(new, 'log')} {were} new or had grown, of {total:,}{_still_written(held)}."


def _said_capture(payload: Mapping[str, Any]) -> list[str]:
    results = payload["results"]
    if payload["captured"] != 1 or len(results) != 1:
        return [_said_of_logs(payload)]
    log = results[0]  # one log, by its name
    name = log["source"]
    if log["bytes"]:
        got = counted(log["lines"], "line") if log["lines"] else sized(log["bytes"])
        rest = "; the rest is still being written and comes later" if log["held"] else ""
        return [f"Captured {name}: {got}{rest}."]
    if log["held"]:
        return [f"{name} is still being written: --force takes it now."]
    return [f"{name} is no longer there." if log["reason"] == "missing" else f"Nothing new in {name}."]


def _said_not_listed(index: Mapping[str, Any]) -> list[str]:
    if not (count := index["not_indexed"]):
        return []
    in_them, are = ("it", "is") if count == 1 else ("them", "are")
    return [f"{counted(count, 'conversation')} with nothing said in {in_them} {are} not listed."]


def _said_searchable(index: Mapping[str, Any]) -> list[str]:
    """What was made ready for search by meaning in this run, if anything was."""
    taken, made = index["vectors_taken_over"], index["vectors_embedded"]
    if not taken + made:
        return []
    old = f", {f'{taken:,} of them ' if made else ''}taken over from siftd 0.17" if taken else ""
    return [f"{counted(taken + made, 'text')} made ready for search by meaning{old}."]


def _said_ingest(payload: Mapping[str, Any]) -> list[str]:
    capture, index = payload["capture"], payload["index"]
    there = f"{counted(index['sessions_indexed'], 'conversation')} in the index"
    first = index.get("first_index", False)
    if capture is None:
        lines = [f"{there}."]
    elif first or not capture["captured"] or _logs_read(capture)[0]:
        lines = [_said_of_logs(capture), f"{there}."]
    else:
        lines = [f"Nothing new: {there}{_still_written(_logs_read(capture)[1], of_logs=True)}."]
    return [*lines, *(_said_not_listed(index) if first else []), *_said_searchable(index)]


def _said_rebuild(payload: Mapping[str, Any]) -> list[str]:
    lines = [f"Made the index: {counted(payload['sessions_indexed'], 'conversation')}."]
    if old := payload["from_legacy"]:
        lines.append(f"{old:,} of them {'is' if old == 1 else 'are'} only in siftd.db.")
    return [*lines, *_said_not_listed(payload), *_said_searchable(payload)]


def _said_project_tag(project: str, result: Mapping[str, Any]) -> str:
    tag, on = result["tag"], _conversations(result["count"]) if result["count"] else "no conversation"
    if result["status"] == "not_found":
        return f"The project {project} did not have the tag {tag}."
    if result["status"] == "applied":
        return f"The project {project} has the tag {tag} now, which came on {on}."
    return f"Took the tag {tag} off the project {project}, and off {on}."


def _said_tag(payload: Mapping[str, Any]) -> list[str]:
    if project := payload.get("project"):
        return [_said_project_tag(project, result) for result in payload["results"]]
    if "tags" in payload:
        own = [tag for tag in payload["tags"] if not tag["name"].startswith(("siftd:", "shell:"))]
        return [f"{tag['name']}  {tag['conversation_count']:,}" for tag in own] or [
            "No conversation in the index has a tag."
        ]
    if payload.get("status") == "partly":
        old, new = payload.get("tag_name", payload.get("old_name")), payload.get("new_name")
        why = "what is said there is dated 9999-12-31, and nothing can be said after that"
        return [f"{payload['left']:,} kept the tag {old}: {why}. The others {f'have {new} now' if new else 'lost it'}."]
    if payload.get("status") == "renamed":
        return [f"Renamed the tag {payload['old_name']} to {payload['new_name']}."]
    if payload.get("status") == "deleted":
        return [f"Deleted the tag {payload['tag_name']}."]
    if named := payload.get("named"):
        what = str(named)[:12] if str(named).startswith("s_") else str(named)  # an ID, as `siftd query` shows it
    else:
        what = str(payload.get("conversation", "it")).removeprefix("session:")
    subject = "It" if what == "it" else what
    by_outcome: dict[tuple[bool, bool], list[str]] = {}
    for result in payload["results"]:
        outcome = (result["status"] == "applied", result["count"] > 0)
        by_outcome.setdefault(outcome, []).append(result["tag"])
    lines = []
    for (applied, changed), tags in by_outcome.items():
        named_tags = f"the tag{'' if len(tags) == 1 else 's'} {_and(tags)}"
        if applied:
            lines.append(f"Tagged {what} {_and(tags)}." if changed else f"{subject} had {named_tags} already.")
        else:
            lines.append(f"Took {named_tags} off {what}." if changed else f"{subject} did not have {named_tags}.")
    return lines


def _said_erase(payload: Mapping[str, Any]) -> list[str]:
    if "erased" in payload:
        ids = [str(one)[:12] for one in payload["erased"]]
        if len(ids) == 1:
            return [f"Erased {ids[0]} for good."]
        return [f"Erased {counted(len(ids), 'conversation')} for good: {_some(ids)}."]
    if not (held := payload["held_by"]):
        return [f"Erased {payload['address']} for good."]
    them = "that" if len(held) == 1 else "those"
    return [
        f"Erased {payload['address']}.",
        f"Some of the same text is still in {_some(held)}: erase {them} too to be rid of it.",
    ]


def _said_stats(payload: Mapping[str, Any]) -> list[str]:
    counts = payload["counts"]
    if not counts["conversations"]:
        return ["No conversations in the index."]
    since, until = (str(at or "")[:10] for at in payload["activity_window"])
    when = f", {since} to {until}" if since != until else f", on {since}"
    said = [
        counted(counts["prompts"], "prompt"),
        counted(counts["responses"], "reply", "replies"),
        counted(counts["tool_calls"], "tool call"),
    ]
    head = f"{counted(counts['conversations'], 'conversation')} in {counted(counts['projects'], 'project')}{when}"
    projects = [f"{p['name']} {p['conversation_count']:,}" for p in payload["top_projects"]]
    harnesses = [f"{h['name']} {h['conversation_count']:,}" for h in payload["harness_counts"]]
    return [
        f"{head}: {', '.join(said)}.",
        f"Harnesses: {', '.join(harnesses)}.",
        *([f"Models: {_some(payload['models'])}."] if payload["models"] else []),
        *([f"Most used projects: {', '.join(projects)}."] if projects else []),
        f"Index: {sized(payload['db_size_bytes'])}.",
    ]


def _dollars_said(cost: float | None) -> str:
    if cost is None:
        return "no price"
    return "under $0.01" if 0 < cost < 0.005 else f"${cost:,.2f}"


def _said_economy(payload: Mapping[str, Any]) -> list[str]:
    scope, tokens, cost = payload["scope"], payload["tokens"], payload["cost"]
    of = f" with {scope['model']}" if scope["model"] else ""
    of += f" in workspace {scope['workspace_id']}" if scope["workspace_id"] else ""
    if not payload["conversations"]:
        return [f"No conversations{of} in the index."]
    cached = int(payload["cache"]["hit_pct"])
    lines = [
        f"{counted(payload['conversations'], 'conversation')}{of}: "
        f"{counted(tokens['input'], 'token')} in ({cached}% from cache), {tokens['output']:,} out."
    ]
    priced, used = cost["priced_input_tokens"] + cost["priced_output_tokens"], tokens["input"] + tokens["output"]
    if cost["total"] is None or not priced:
        return [*lines, "Nothing here has a price."]
    share = 100 if priced >= used else int(priced / used * 100)  # never 100% where some have none
    return [*lines, f"{_dollars_said(cost['total'])} at list price; {share}% of tokens priced."]


def _by_model(payload: Mapping[str, Any]) -> str:
    """The table under what `siftd stats --economy` says, as Markdown."""
    if not payload.get("by_model"):
        return ""
    rows = [
        (
            m["model"],
            f"{m['conversations']:,}",
            f"{m['input_tokens']:,}",
            f"{m['output_tokens']:,}",
            _dollars_said(m["cost"]),
        )
        for m in payload["by_model"]
    ]
    return _md_table(
        ("Model", "Conversations", "Tokens in", "Tokens out", "Cost"),
        ("---", "---:", "---:", "---:", "---:"),
        rows,
        "",
    )


_SAID: Mapping[str, Callable[[Mapping[str, Any]], list[str]]] = {
    "capture": _said_capture,
    "ingest": _said_ingest,
    "rebuild": _said_rebuild,
    "tag": _said_tag,
    "erase": _said_erase,
    "stats": lambda payload: _said_economy(payload) if "by_model" in payload else _said_stats(payload),
}


_LISTED = ("Started", "Turns", "Cost", "Project", "Title")
_TITLE = 80


def _began(conv: Mapping[str, Any]) -> str:
    """When a conversation began, and the day it ended where that is another."""
    began, ended = (told(conv.get(end), local_tz()) for end in ("started_at", "ended_at"))
    return f"{began} to {ended[5:10]}" if ended[:10] > began[:10] else began


def _listed(conv: Mapping[str, Any]) -> tuple[str, ...]:
    """A conversation in a list: its ID, then what `_LISTED` names."""
    title, server = str(conv.get("title") or "-").replace("|", "/"), _from(conv)
    return (
        str(conv.get("id", ""))[:12],
        _began(conv),
        str(conv.get("prompts", 0)),
        "-" if conv.get("cost") is None else _dollars_said(conv["cost"]),
        f"{_where(conv) or '-'}{f' ({server})' if server else ''}",
        title if len(title) <= _TITLE else f"{title[:_TITLE].rsplit(' ', 1)[0]}…",
    )


def _last_went_on(session: Mapping[str, Any]) -> str:
    """How long ago the last message of a live session was; where it says no time, when its log was written to."""
    said = safe_instant(session.get("last_at"))
    return ago(time.time() - (session["mtime"] if said is None else said.timestamp()))


def _md_live_session(payload: Mapping[str, Any]) -> str:
    """One live session with its last turns, as `siftd peek ID` has it."""
    lines = [_md_live_sessions([payload["session"]])]
    for turn in payload["turns"]:
        tools = ", ".join(f"{name} x{count}" if count > 1 else name for name, count in turn["tool_calls"])
        lines += [
            f"### {turn['role']} {told(safe_utc_z(turn['timestamp']), local_tz())}".rstrip(),
            turn["text"] or "",
            f"Tools: {tools}" if tools else "",
        ]
    return "\n\n".join(filter(None, lines))


def _is_live_session(payload: Mapping[str, Any]) -> bool:
    return "session" in payload and "turns" in payload


def _md_live_sessions(sessions: Sequence[Mapping[str, Any]]) -> str:
    rows = [
        (
            f"`{str(s.get('session_id', ''))[:12]}`",
            str(s.get("harness", "")),
            str(s.get("workspace_path") or "-"),
            str(s.get("model") or "-"),
            str(s.get("turns", 0)),
            _last_went_on(s),
        )
        for s in sessions
    ]
    return _md_table(
        ("Session", "Harness", "Workspace", "Model", "Turns", "Last went on"),
        ("---", "---", "---", "---", "---:", "---"),
        rows,
        "_No live sessions found._",
    )


def render_markdown(data: Any, *, op_name: str | None = None) -> str:
    """Render an op answer or domain payload as Markdown. ``op_name`` names the command that answered, for those
    that say what they did in words."""
    payload = _normalize(data)
    if isinstance(payload, list):
        if payload and isinstance(payload[0], Mapping) and "session_id" in payload[0]:
            return _md_live_sessions(payload)
        return "\n".join(f"- {x}" for x in payload) if payload else "_Empty._"
    if not isinstance(payload, Mapping):
        return str(payload)
    if op_name in _SAID:
        body = "\n\n".join(filter(None, ("\n".join(_SAID[op_name](payload)), _by_model(payload))))
    elif payload.get("format") == "md" and isinstance(payload.get("content"), str):
        body = payload["content"]
    elif _is_projects(payload):
        body = _md_projects(payload)
    elif _is_said_of_projects(payload):
        body = "\n".join(f"- {line.strip()}" for line in _said_lines(payload))
    elif isinstance(payload.get("conversation"), Mapping):
        body = _md_conversation(payload["conversation"])
    elif _is_live_session(payload):
        body = _md_live_session(payload)
    elif isinstance(payload.get("turns"), list):
        body = _md_conversation(payload)
    elif isinstance(payload.get("conversations"), list):
        convs = payload["conversations"]
        if any("turns" in c for c in convs):
            body = "\n\n---\n\n".join(_md_conversation(c) for c in convs)
        else:
            rows = [(f"`{sid}`", *said) for sid, *said in map(_listed, convs)]
            align = ("---", "---", "---:", "---:", "---", "---")
            body = _md_table(("ID", *_LISTED), align, rows, _nothing_found(payload))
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
        parts.append((f" {told(safe_utc_z(turn.timestamp), local_tz())}", _DIM))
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
        none = "No session has gone on in the last two hours. `siftd peek --all` lists the ones before that."
        return _lines_to_block([_line((none, _DIM))])
    lines = [_line(("SESSION      HARNESS          TURNS  LAST WENT ON  MODEL                WORKSPACE", _HEADING))]
    for s in sessions:
        harness_col = s.harness[:16].ljust(16)
        turns_col = str(s.turns).rjust(5)
        model_col = (s.model or "-")[:20].ljust(20)
        last_col = _last_went_on(asdict(s)).ljust(12)
        row = f"{harness_col} {turns_col}  {last_col}  {model_col} {s.workspace_path or '-'}"
        lines.append(_line((f"{s.session_id[:12].ljust(12)} ", _LABEL), (row, _PLAIN)))
    return _lines_to_block(lines)


def _terminal_conversations(payload: Mapping[str, Any], *, width: int | None = None) -> Block:
    convs: Sequence[Mapping[str, Any]] = payload["conversations"]
    if not convs:
        return text_to_block([_nothing_found(payload)])
    if any("turns" in c for c in convs):
        return markdown_to_block("\n\n---\n\n".join(_md_conversation(c) for c in convs), width=width)
    rows = [("ID", *_LISTED), *(_listed(c) for c in convs)]
    wide = [max(len(row[col]) for row in rows) for col in range(len(rows[0]) - 1)]
    lines = []
    for nth, (sid, *said, title) in enumerate(rows):
        cells = [
            cell.rjust(w) if col in ("Turns", "Cost") else cell.ljust(w)
            for col, cell, w in zip(_LISTED, said, wide[1:])
        ]
        style = _HEADING if nth == 0 else _PLAIN
        lines.append(
            _line((f"{sid.ljust(wide[0])}  ", _HEADING if nth == 0 else _LABEL), ("  ".join([*cells, title]), style))
        )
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
    if not payload["results"]:
        return text_to_block([_nothing_found(payload, words=True)])
    lines = []
    for sid, about, passage, reply in _hits(payload):
        lines.append(_line((sid, _LABEL), (f"  {about}", _DIM)))
        lines.append(_line(("  ", _PLAIN), *((piece, _BOLD if found else _PLAIN) for piece, found in passage)))
        if reply:
            lines.append(_line((f"  > {reply}", _PLAIN)))
    return _lines_to_block([*lines, _line(("", _PLAIN)), _line((f"Read on: {_read_on(payload)}", _DIM))])


def render_terminal(data: Any, *, op_name: str | None = None, width: int | None = None) -> Block:
    """Render an op answer or domain object into a ``painted.Block``."""
    if isinstance(data, FollowTurn):
        return render_follow_turn(data, width=width)
    if isinstance(data, list) and all(isinstance(x, LiveSession) for x in data):
        return render_live_sessions_block(data)
    payload = _normalize(data)
    if not isinstance(payload, Mapping):
        return markdown_to_block(str(payload), width=width)

    if _is_projects(payload):
        body = _terminal_projects(payload)
    elif _is_said_of_projects(payload):
        body = text_to_block(_said_lines(payload))
    elif op_name in _SAID:
        body = text_to_block(_SAID[op_name](payload))
        if table := _by_model(payload):
            body = join_vertical(body, markdown_to_block(table, width=width))
    elif isinstance(payload.get("conversations"), list):
        body = _terminal_conversations(payload, width=width)
    elif isinstance(payload.get("results"), list) and ("q" in payload or "mode" in payload):
        body = _terminal_search(payload)
    elif _is_live_session(payload):
        live, turns = payload["session"], payload["turns"]
        head = render_live_sessions_block([LiveSession(**live)])
        body = join_vertical(head, *(render_follow_turn(FollowTurn(**turn), width=width) for turn in turns))
    elif _is_doctor(payload):
        body = text_to_block(_doctor_lines(payload))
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
        out.write(render_markdown(data, op_name=op_name) + "\n")
        out.flush()
    elif mode == "terminal":
        print_rendered(render_terminal(data, op_name=op_name, width=width), stream=out, use_ansi=use_ansi)
    else:
        raise ValueError(f"unsupported output format: {fmt!r}")


__all__ = [
    "counted",
    "emit",
    "markdown_to_block",
    "print_rendered",
    "render_follow_turn",
    "render_json",
    "render_live_sessions_block",
    "render_markdown",
    "render_terminal",
    "resolve_ansi",
    "sized",
    "text_to_block",
    "tool_text",
]
