"""Pure domain rules shared across index folds, rebuild, update, and queries."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from itertools import islice
from pathlib import PurePosixPath
from typing import Any, Literal

from harnesslog.decoders import HARNESSES

_ISO_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")


def to_utc(value: str) -> datetime:
    """Resolve an ISO-8601 timestamp string to an aware UTC datetime (naive = UTC)."""
    try:
        parsed = datetime.fromisoformat(f"{value[:-1]}Z" if value.endswith("z") else value)
    except ValueError as exc:
        raise ValueError(f"invalid timestamp: {value!r}") from exc
    return (parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed).astimezone(UTC)


def format_utc_z(value: str | datetime | None) -> str | None:
    """Format a timestamp string or datetime as canonical UTC ISO-8601 ending in ``Z``."""
    if value is None:
        return None
    if isinstance(value, str):
        if not (s := value.strip()):
            return None
        if _ISO_Z_RE.fullmatch(s):
            return s
        dt = to_utc(s)
    else:
        dt = (value.replace(tzinfo=UTC) if value.tzinfo is None else value).astimezone(UTC)
    base = dt.strftime("%Y-%m-%dT%H:%M:%S")
    return f"{base}.{f'{dt.microsecond:06d}'.rstrip('0')}Z" if dt.microsecond else f"{base}Z"


def safe_utc_z(value: str | None) -> str | None:
    try:
        return format_utc_z(value) if value else None
    except ValueError:
        return None


def safe_instant(value: str | None) -> datetime | None:
    try:
        return to_utc(value) if value else None
    except ValueError:
        return None


def parse_date_bound(value: str | None) -> str | None:
    """Parse a ``since``/``before`` filter bound into a comparable UTC ISO prefix."""
    if not value or not (raw := value.strip()):
        return None
    kw = raw.lower()
    if kw in ("today", "yesterday"):
        return (date.today() - timedelta(days=int(kw == "yesterday"))).isoformat()
    if m := re.fullmatch(r"(\d+)([dw])", kw):
        try:
            return (date.today() - timedelta(days=int(m[1]) * (7 if m[2] == "w" else 1))).isoformat()
        except OverflowError as exc:
            raise ValueError(f"invalid date: {raw!r} is out of range") from exc
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return date.fromisoformat(raw).isoformat()
    if re.match(r"\d{4}-\d{2}-\d{2}.\d{2}:\d{2}", raw):
        return to_utc(raw).replace(tzinfo=None).isoformat(timespec="seconds")
    raise ValueError(f"invalid date format: {raw!r}")


_OPENAI_RE = re.compile(r"^(?:gpt-[A-Za-z0-9][A-Za-z0-9._-]*|o\d+(?:-[a-z0-9]+)*|codex-[A-Za-z0-9][A-Za-z0-9._-]*)$")
_CLAUDE_PATTERNS = (
    (re.compile(r"^claude-(opus|sonnet|haiku|fable)-(\d+)-(\d+)-(\d{8})$"), lambda m: f"claude-{m[1]}-{m[2]}-{m[3]}"),
    (re.compile(r"^claude-(\d+)-(\d+)-(opus|sonnet|haiku|fable)-(\d{8})$"), lambda m: f"claude-{m[1]}-{m[2]}-{m[3]}"),
    (re.compile(r"^claude-(\d+)-(opus|sonnet|haiku|fable)-(\d{8})$"), lambda m: f"claude-{m[1]}-{m[2]}"),
    (re.compile(r"^claude-(opus|sonnet|haiku|fable)-(\d+)[.-](\d+)$"), lambda m: f"claude-{m[1]}-{m[2]}-{m[3]}"),
    (re.compile(r"^claude-(opus|sonnet|haiku|fable)-(\d+)$"), lambda m: m.group(0)),
)
_GEMINI_GA_RE = re.compile(r"^gemini-(\d+(?:\.\d+)?)-(pro|flash|flash-lite|ultra)(-preview)?$")
_GEMINI_TOOLS_RE = re.compile(r"^gemini-(\d+(?:\.\d+)?)-(pro|flash|flash-lite|ultra)-preview-customtools$")


def parse_model_name(raw_name: str | None) -> tuple[str | None, str | None]:
    """Return ``(canonical_name, creator)`` for a raw model identifier."""
    if not raw_name or not (name := raw_name.strip()):
        return None, None
    if name.startswith("claude-"):
        return next(((fmt(m), "anthropic") for pat, fmt in _CLAUDE_PATTERNS if (m := pat.match(name))), (name, None))
    if name.startswith("gemini-"):
        if m := _GEMINI_GA_RE.match(name):
            return f"gemini-{m[1]}-{m[2]}", "google"
        return (name, "google") if _GEMINI_TOOLS_RE.match(name) else (name, None)
    return (name, "openai") if _OPENAI_RE.match(name) else (name, None)


SHELL_TAG_PREFIX, DERIVATIVE_TAG = "shell:", "siftd:derivative"
# Conversations a page sets aside: a harness's own calls, to warm up and to guess the next prompt, and a prompt no
# model answered. A conversation has one of them at most (`aside_tag`).
WARMUP_TAG, SUGGESTION_TAG, UNANSWERED_TAG = "siftd:warmup", "siftd:suggestion", "siftd:unanswered"
# (category, first-word commands, regex patterns, pipe commands, substring keywords)
_SHELL_RULES: tuple[tuple[str, frozenset[str], tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "test",
        frozenset(),
        (r"\bcargo\s+test\b", r"\bgo\s+test\b", r"\bnpm\s+test\b"),
        (),
        ("pytest", "jest", "vitest", "mocha"),
    ),
    ("lint", frozenset("ruff eslint mypy pylint flake8 black isort".split()), (r"\buv\s+run\s+(?:ty|ruff)\b",), (), ()),
    ("vcs", frozenset("git yadm gh".split()), (), (), ()),
    ("search", frozenset("grep rg find ag".split()), (), ("grep", "rg"), ()),
    (
        "file",
        frozenset("ls cat head tail mv cp rm mkdir tree wc nl touch chmod chown ln sed awk".split()),
        (),
        ("head", "tail", "wc", "nl", "sed", "awk"),
        (),
    ),
    ("remote", frozenset("ssh scp rsync curl wget ping dig nc netstat".split()), (), (), ()),
    ("db", frozenset("sqlite3 sqlite-utils psql mysql".split()), (), ("sqlite3",), ()),
    ("infra", frozenset("docker terraform ansible kubectl k9s helm".split()), (), (), ()),
    ("ai", frozenset("claude gemini aider codex".split()), (), (), ()),
    ("python", frozenset(("python", "python3")), (r"\buv\s+run\s+python",), (), ()),
    ("node", frozenset("npm node yarn pnpm npx bun".split()), (), (), ()),
    ("package", frozenset("pip brew apt cargo".split()), (r"^uv\s+(?!run)",), (), ()),
    (
        "shell",
        frozenset(
            (
                "echo sleep source . date which pwd env export bash zsh sh tmux screen open pbcopy pbpaste "
                "for while if case test ["
            ).split()
        ),
        (),
        (),
        (),
    ),
)
AUTO_TAG_VOCABULARY = frozenset(f"{SHELL_TAG_PREFIX}{c}" for c, *_ in _SHELL_RULES) | {
    DERIVATIVE_TAG,
    WARMUP_TAG,
    SUGGESTION_TAG,
    UNANSWERED_TAG,
}
_SIFTD_MCP_READ_TOOLS = frozenset(
    p + t for p in ("mcp__siftd__", "siftd_") for t in ("search", "list_conversations", "show")
)


def categorize_shell_command(cmd: str) -> str | None:
    if not cmd:
        return None
    parts = re.sub(r"^cd\s+[^&]+&&\s*", "", cmd).strip().split()
    first = parts[0] if parts else ""
    for cat, cmds, pats, pipes, kws in _SHELL_RULES:
        if first in cmds or any(kw in cmd for kw in kws):
            return cat
        if any(re.search(p, cmd) for p in pats) or any(re.search(rf"\|\s*{pc}\b", cmd) for pc in pipes):
            return cat
    return None


def shell_tag_for_call(tool_name: str, input_data: Mapping[str, Any] | None) -> str | None:
    if (
        tool_name != "shell.execute"
        or not input_data
        or not isinstance(cmd := input_data.get("command") or input_data.get("cmd"), str)
    ):
        return None
    return f"{SHELL_TAG_PREFIX}{cat}" if (cat := categorize_shell_command(cmd)) else None


def is_derivative_tool_call(tool_name: str, input_data: Mapping[str, Any] | None) -> bool:
    if tool_name in _SIFTD_MCP_READ_TOOLS:
        return True
    if not input_data:
        return False
    if tool_name == "shell.execute":
        cmd = input_data.get("command") or input_data.get("cmd") or ""
        return isinstance(cmd, str) and any(s in cmd for s in ("siftd ask", "siftd query", "siftd search"))
    return tool_name == "skill.invoke" and input_data.get("skill") == "siftd"


OPENING_WINDOW, OPENING_CHARS, OPENING_TEXTS = 4000, 240, 16


def _xml_block(tag: str) -> re.Pattern[str]:
    return re.compile(rf"<{re.escape(tag)}(?:\s[^>]*)?>([\s\S]*?)(?:</{re.escape(tag)}>|\Z)", re.IGNORECASE)


_CMD_NAME, _CMD_ARGS, _BASH_IN = _xml_block("command-name"), _xml_block("command-args"), _xml_block("bash-input")
_INJECTED = tuple(
    _xml_block(t)
    for t in (
        "system-reminder",
        "local-command-stdout",
        "local-command-stderr",
        "local-command-caveat",
        "bash-stdout",
        "bash-stderr",
        "user-prompt-submit-hook",
        "tools-used-before-summary",
        "task-notification",
        "ide_opened_file",
        "ide_selection",
        "command-message",
    )
)
_IMAGE_TAG = re.compile(r"<image\b[^>]*>(?:\s*</image>)?", re.IGNORECASE)
_WORKFLOW_RE = re.compile(r"^\s*\[Workflow harness\s*[—–-][^\]]*\]\s*", re.IGNORECASE)
_WORKFLOW_HANDOVER_RE = re.compile(r"\b(?:this request wins|task text follows)\s*:\s*", re.IGNORECASE)
_CAVEAT_RE = re.compile(
    (
        r"Caveat:\s*The messages below were generated by the user[^.…]*[.…]?(?:\s*DO NOT respond to these "
        r"messages[^.]*(?:\.|\Z))?"
    ),
    re.IGNORECASE,
)


def person_opening(text: str) -> str:
    """Strip harness boilerplate wrapping from prompt text and collapse whitespace."""
    t = text
    if _WORKFLOW_RE.search(t):
        rest = _WORKFLOW_RE.sub("", t, count=1)
        if (handover := _WORKFLOW_HANDOVER_RE.search(rest)) is None:
            return ""
        t = rest[handover.end() :]
    if "<" in t or "caveat" in t.lower():
        if (name := _CMD_NAME.search(t)) is not None:
            args = _CMD_ARGS.search(t)
            t = _CMD_ARGS.sub(" ", _CMD_NAME.sub(" ", t))
            cmd = name.group(1).strip()
            cmd_prefix = "" if not cmd else (cmd if cmd.startswith("/") else f"/{cmd}")
            args_text = args.group(1).strip() if args else ""
            t = f"{cmd_prefix} {args_text} {t}"
        else:
            t = _CMD_ARGS.sub(lambda m: f" {m.group(1)} ", t)
        t = _BASH_IN.sub(lambda m: f" !{m.group(1).strip()} ", t)
        for blk in _INJECTED:
            t = blk.sub(" ", t)
        t = _CAVEAT_RE.sub(" ", _IMAGE_TAG.sub(" ", t))
    t = " ".join(t.split())
    return "" if re.fullmatch(r"[\s…]*", t) else t


def cut_line(text: str, max_chars: int = OPENING_CHARS) -> str:
    return text if len(text) <= max_chars else text[: max_chars - 1].rstrip() + "…"


TITLE_CHARS = 160
_PLAN_RE = re.compile(r"^Implement the following plan:?\s*#*\s*")
_TEAMMATE_RE = re.compile(r'^<teammate-message\b[^>]*?\bsummary="([^"]+)"')
# A command of the harness's own, whatever follows it.
_OWN_COMMAND = r"/(?:clear|compact|config|context|effort|exit|fast|login|logout|model|plugin|resume|status)\s"
# A prompt a harness wrote, or a command typed at one: neither says what the conversation is about.
_NAMELESS_RE = re.compile(
    r"\{|Warmup$|\[SUGGESTION MODE|\[Request interrupted|\[Image: source|This session is being continued|# AGENTS\.md"
    r"|# Eval Context|Base directory for this skill:"
    r"|<(?:command-name|environment_context|recommended_plugins|teammate-message|turn_aborted|user_action)\b"
    rf"|/\S*$|{_OWN_COMMAND}"
)
_COMMAND_RE = re.compile(rf"/[\w:-]*$|{_OWN_COMMAND}")  # `/clear`, and not a path somebody pasted
# What a harness sets down where a prompt would be, end to end, in text cleaned by `person_opening`. Narrower than
# `_NAMELESS_RE`: a summary or a JSON brief names nothing, but somebody's words are in it.
_HARNESS_WROTE_RE = re.compile(
    r"# AGENTS\.md instructions[^<]*<INSTRUCTIONS>.*?(?:</INSTRUCTIONS>|\Z)"
    r"|<(environment_context|recommended_plugins|turn_aborted)\b.*?(?:</\1>|\Z)"
    r"|\[Request interrupted by user[^\]]*\]"
)
# What a harness asks a model for its own ends, from the first word to the last. A wording not known here is somebody's
# words: it is not set aside for being a harness's.
_OWN_CALLS = (
    (WARMUP_TAG, re.compile(r"Warmup")),
    (
        SUGGESTION_TAG,
        re.compile(r"\[SUGGESTION MODE\b.*\bONLY the suggestion, (?:no quotes or explanation|or nothing)\."),
    ),
)


def told(said: str) -> str:
    """What a prompt cleaned by :func:`person_opening` says a conversation is about; ``''`` when it says nothing of it.

    The one home of that rule: every surface shows what comes of it, and none keeps harness phrases of its own.
    """
    if said.startswith("<teammate-message") and (summary := _TEAMMATE_RE.match(said)) is not None:
        said = summary[1]
    elif said.startswith("Implement the following plan"):
        said = _PLAN_RE.sub("", said)
    return "" if _NAMELESS_RE.match(said) else said


def opening_of(texts: Iterable[str], asides: Iterable[str] = ()) -> str:
    """How a conversation opens: the first of its prompts' ``texts`` that says what it is about, on one line.

    A harness often speaks first (its context, a ``/clear``), so the person's words may be the third text or the
    fifth. ``''`` when none of the first :data:`OPENING_TEXTS` says anything. ``asides`` are the texts its harness did
    not say anybody typed: a script's prompt is one, and opens a conversation in which nobody typed a word.
    """
    typed = list(islice(texts, OPENING_TEXTS))
    if not (opening := _first_told(typed)) and all(heard(text)[0] != "words" for text in typed):
        return _first_told(islice(asides, OPENING_TEXTS))
    return opening


def _first_told(texts: Iterable[str]) -> str:
    lines = (told(person_opening(text[:OPENING_WINDOW])) for text in texts)
    return next((cut_line(line) for line in lines if line), "")


Voice = Literal["words", "command", "harness", ""]


def heard(text: str) -> tuple[Voice, str]:
    """Who speaks in one text of a prompt, and what they say once the harness's wrapping is off it.

    ``words`` is a person's or a script's own; ``command`` is a bare command to the harness (``/clear``); ``harness`` is
    what a harness wrote by itself; ``""`` is an empty text.
    """
    said = " ".join(_HARNESS_WROTE_RE.sub(" ", person_opening(text)).split())
    if said:
        return ("command" if _COMMAND_RE.match(said) else "words"), said
    return ("harness" if text.strip() else ""), ""


def aside_tag(words: Sequence[str], *, replied: bool) -> str | None:
    """The tag that sets a conversation without a tool call aside, by the ``words`` its prompts were :func:`heard` to
    say and whether a model ``replied``; None for one that stands."""
    if not words:
        return None
    own = (tag for tag, asks in _OWN_CALLS if all(asks.fullmatch(said) for said in words))
    return next(own, None if replied else UNANSWERED_TAG)


def nothing_said(voices: Iterable[Voice], *, erased: bool) -> str:
    """Why a conversation with no words, no reply and no tool call has nothing in it: what it is counted under."""
    seen = set(voices)
    if erased:
        return "erased"
    return "commands" if "command" in seen else "harness" if "harness" in seen else "empty"


def conversation_title(custom: str | None, harness_title: str | None, opening: str, task: str | None) -> str:
    """What a person would call a conversation, on one line; ``''`` when nothing here says.

    The name they gave it, else the harness's own, else its opening (:func:`opening_of`), else the task its parent
    gave it.
    """
    lines = (" ".join(given.split()) for given in (custom, harness_title, opening, task) if given)
    return cut_line(next((line for line in lines if line), ""), TITLE_CHARS)


_TOOL_ALIASES = {h.name: h.tool_aliases for h in HARNESSES}
FILE_TOOLS = {
    "file.read": "r",
    "file.edit": "e",
    "file.write": "w",
    "read_file": "r",
    "edit_file": "e",
    "write_file": "w",
}
SHELL_TOOL = "shell.execute"


def canonical_tool_name(harness: str, raw_name: str | None) -> str:
    return _TOOL_ALIASES.get(harness, {}).get(raw_name, raw_name) if raw_name else "unknown"


def extract_file_path(input_data: Mapping[str, Any] | None, *, workspace_path: str | None = None) -> str | None:
    if not isinstance(input_data, Mapping) or not (
        raw := next(
            (v.strip() for k in ("file_path", "path", "Path") if isinstance(v := input_data.get(k), str) and v.strip()),
            None,
        )
    ):
        return None
    if not raw.startswith("/"):
        if not (workspace_path and workspace_path.startswith("/")):
            return None
        raw = str(PurePosixPath(workspace_path) / raw)
    cleaned = str(PurePosixPath(raw)).rstrip("/") or "/"
    return cleaned if cleaned.startswith("/") else None


def reading_place(seq: int, *, thinking: bool = False) -> int:
    """Where an event stands in its conversation, on one scale for everything a reader can be taken to: a reply's
    thinking comes right before the reply, whose event it shares."""
    return 2 * seq + (0 if thinking else 1)


def unrecorded_file_note(harness: str | None, shell: int, unnamed: int) -> str:
    ways = [
        *([f"{shell:,} shell command{'s' if shell != 1 else ''}"] if shell else []),
        *(
            [f"{unnamed:,} file call{'s' if unnamed != 1 else ''} that name{'' if unnamed != 1 else 's'} no path"]
            if unnamed
            else []
        ),
    ]
    return f"which files it touched is not recorded: {harness or 'its harness'} worked through {' and '.join(ways)}"


def dump_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _as_dict(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            obj = json.loads(raw)
        except ValueError:
            return None
        return obj if isinstance(obj, dict) else None
    return None


def extract_text(raw: Any) -> str:
    obj = _as_dict(raw)
    return (
        obj["text"] if (obj is not None and isinstance(obj.get("text"), str)) else (raw if isinstance(raw, str) else "")
    )


def injected_text(raw: Any) -> str:
    """What a ``meta_text`` block holds: text its harness did not say a person typed. A script's prompt is one too."""
    return str((_as_dict(raw) or {}).get("meta_text") or "")


_SUMMARY = _xml_block("summary")
_LEADING_TAG = re.compile(r"\s*<([a-z][\w-]*)[^>]*>", re.IGNORECASE)


def injected_line(raw: Any) -> str:
    """One line of what a harness wrote where a person's prompt would be (a ``meta_text`` block): a task notice's own
    summary, else what its wrapping calls it (``system reminder``), else its first line; '' when it is empty."""
    text = injected_text(raw).strip()
    if (tag := _LEADING_TAG.match(text)) is not None:
        told = " ".join(said[1].split()) if (said := _SUMMARY.search(text)) is not None else ""
        return cut_line(told or re.sub(r"[-_]+", " ", tag[1]), TITLE_CHARS)
    if text.startswith("# AGENTS.md"):
        return "AGENTS.md"
    return cut_line(" ".join(text.partition("\n")[0].split()), TITLE_CHARS)


def extract_thinking(raw: Any) -> str:
    if (obj := _as_dict(raw)) is not None:
        for k in ("thinking", "text"):
            if isinstance(obj.get(k), str):
                return obj[k]
        if "description" in obj or "subject" in obj:
            s, d = obj.get("subject"), obj.get("description")
            return f"{s}: {d}" if (s and d) else str(d or s or "")
    return raw if isinstance(raw, str) else ""


def extract_tool_use_id(raw: Any) -> str | None:
    obj = _as_dict(raw)
    return (
        next((v for k in ("id", "tool_use_id", "call_id") if isinstance(v := obj.get(k), str) and v), None)
        if obj
        else None
    )


def extract_tool_result(raw: Any) -> str:
    if (obj := _as_dict(raw)) is not None:
        for k in ("text", "content", "output", "result"):
            if k in obj:
                val = obj[k]
                if isinstance(val, str):
                    return val
                if isinstance(val, dict):
                    return val["text"] if isinstance(val.get("text"), str) else dump_json(val)
                if isinstance(val, list):
                    return "\n".join(
                        x
                        if isinstance(x, str)
                        else (str(x["text"]) if isinstance(x, dict) and "text" in x else dump_json(x))
                        for x in val
                    )
                return str(val)
    return raw if isinstance(raw, str) else ""
