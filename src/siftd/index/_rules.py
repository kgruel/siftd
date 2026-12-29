"""Pure domain rules shared across index folds, rebuild, update, and queries."""

from __future__ import annotations

import contextlib
import functools
import json
import operator
import re
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from itertools import chain, islice
from pathlib import PurePosixPath
from typing import Any, Literal, NamedTuple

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


# The model Claude Code names where it answers itself: an API error, an expired login. No model wrote that.
NO_MODEL = "<synthetic>"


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
ASIDE_TAGS = WARMUP_TAG, SUGGESTION_TAG, UNANSWERED_TAG = "siftd:warmup", "siftd:suggestion", "siftd:unanswered"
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
    *ASIDE_TAGS,
}
_SIFTD_MCP = ("mcp__siftd__", "siftd_")  # before the name of a tool, as one harness and another write it
_SIFTD_IN_SHELL = re.compile(
    r"\bsiftd(?:\s+-[^\s;|&]+(?:\s+[^-\s;|&][^\s;|&]*)??)*?"  # and any flags before the command
    r"\s+(ask|doctor|export|ingest|peek|query|search|show|skill|stats|tag)\b"
)
_SIFTD_SEARCHES: frozenset[str] = frozenset(("ask", "search"))  # `ask` was siftd's search until 0.4
_SIFTD_READS = _SIFTD_SEARCHES | {"export", "list_conversations", "peek", "query", "show"}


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


def _of_siftd(tool_name: str, input_data: Mapping[str, Any] | None) -> set[str]:
    """What of siftd a tool call runs, by the names of its commands and MCP tools; its skill is "skill"."""
    for prefix in _SIFTD_MCP:
        if tool_name.startswith(prefix):
            return {tool_name.removeprefix(prefix)}
    given = input_data or {}
    if tool_name == "shell.execute":
        cmd = given.get("command") or given.get("cmd")
        return set(_SIFTD_IN_SHELL.findall(cmd)) if isinstance(cmd, str) else set()
    return {"skill"} if tool_name == "skill.invoke" and given.get("skill") == "siftd" else set()


def is_derivative_tool_call(tool_name: str, input_data: Mapping[str, Any] | None) -> bool:
    """Whether a tool call reads other conversations through siftd: searches, lists or shows them. One such call and
    a conversation is `siftd:derivative`, as what it says may come from another."""
    return not _SIFTD_READS.isdisjoint(_of_siftd(tool_name, input_data))


def is_search_of_siftd(calls: Sequence[tuple[str, Mapping[str, Any] | None]]) -> bool:
    """Whether a turn with these tool calls was spent on a search of siftd: it searched, and half of its calls or more
    were of siftd. An agent says there again what it searched for and what it found, so it answers to the same words
    as what it found. A turn that searched and then went to work is about the work, and one that only read a
    conversation, to go on with it, searched for nothing."""
    of_siftd = [run for name, given in calls if (run := _of_siftd(name, given))]
    return 2 * len(of_siftd) >= len(calls) and any(not _SIFTD_SEARCHES.isdisjoint(run) for run in of_siftd)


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
# A harness's tags round a picture, the text between them kept. Codex writes the two in texts of their own, so a closing
# tag with nothing else on its line is the harness's too; one among words, with none opened before it, is somebody's.
_IMAGE_TAGS = re.compile(r"<image\b[^>]*>(?:((?:(?!<image\b).)*?)</image>)?", re.IGNORECASE | re.DOTALL)
_IMAGE_END = re.compile(r"^[^\S\n]*(?:</image>[^\S\n]*)+$", re.IGNORECASE | re.MULTILINE)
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
    return " ".join(_unwrapped(text).split())


def _unwrapped(text: str) -> str:
    """Prompt text without its harness's wrapping, on the lines it was written on; ``''`` when nothing else is left."""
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
        t = _CAVEAT_RE.sub(" ", _IMAGE_END.sub(" ", _IMAGE_TAGS.sub(r" \1 ", t)))
    return "" if re.fullmatch(r"[\s…]*", t) else t


def cut_line(text: str, max_chars: int = OPENING_CHARS) -> str:
    """``text`` in ``max_chars`` at most, cut between two words unless that would take half of it (a long path)."""
    if len(text) <= max_chars:
        return text
    cut = text[: max_chars - 1]
    if not text[max_chars - 1].isspace() and (word := cut.rfind(" ")) > max_chars // 2:
        cut = cut[:word]
    return cut.rstrip() + "…"


TITLE_CHARS = 160
_PLAN_RE = re.compile(r"^Implement the following plan:?\s*")
_TEAMMATE_RE = re.compile(r'^<teammate-message\b[^>]*?\bsummary="([^"]+)"')
_TEAMMATE_TAG_RE = re.compile(r"^<teammate-message\b[^>]*>\s*(?=\{)")  # A teammate's own signal, sent as JSON.
_REVIEWED_RE = re.compile(r"^<user_action>.*?<results>\s*", re.DOTALL)  # Codex hands a review on: what it found.
# A command of the harness's own, whatever follows it.
_OWN_COMMAND = r"/(?:clear|compact|config|context|effort|exit|fast|login|logout|model|plugin|resume|status)\s"
# A prompt a harness wrote, or a command typed at one: neither says what the conversation is about.
_NAMELESS_RE = re.compile(
    r"Warmup$|\[SUGGESTION MODE|\[Request interrupted|\[Image: source|This session is being continued|# AGENTS\.md"
    r"|Base directory for this skill:"
    r"|<(?:command-name|environment_context|recommended_plugins|teammate-message|turn_aborted|user_action)\b"
    rf"|/\S*$|{_OWN_COMMAND}"
)
_COMMAND_RE = re.compile(rf"/[\w:-]*$|{_OWN_COMMAND}")  # `/clear`, and not a path somebody pasted
# What names a brief a script wrote as JSON: the first of these it holds.
_JSON_NAME_RE = re.compile(r'"(?:title|subject|file_name|name|reason)"\s*:\s*("(?:[^"\\\n]|\\.)+")')
_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(\S.*)", re.MULTILINE)
_FENCED_RE = re.compile(r"^[ \t]*```.*?(?:^[ \t]*```|\Z)", re.DOTALL | re.MULTILINE)
# A heading over what comes before the work ("Shared context"): the next one of its rank names it.
_BEFORE_WORK_RE = re.compile(r"(?:[\w-]+ )?context\b|(?:phase \d+ )?ground rules\b", re.IGNORECASE)
# subtask's brief: its facts line by line, the title among them.
_TASK_TITLE_RE = re.compile(r"# Task[ \t]*\n(?:\w+:.*\n)*?Title:[ \t]*(\S.*)")
# A wrapper round what follows: a tag with a line to itself. One within a line is somebody's words.
_WRAPPER_RE = re.compile(r"<([a-z][\w-]*)(?:\s[^>\n]*)?>[ \t]*(?:\n|\Z)", re.IGNORECASE)
_ELEMENT_RE = re.compile(r"<([a-z][\w-]*)(?:\s[^>\n]*)?>([^<\n]*\S[^<\n]*)</\1>[ \t]*(?:\n|\Z)", re.IGNORECASE)
_SKILL_RE = re.compile(r"(?:Base directory for this skill:|<skill\b)")
# Markdown's marks round words. A glob's stars (`src/**/*.py`) touch a slash and stay.
_MARKS = (
    (re.compile(r"(?<![\w/*])(\*\*)(?=[^\s*])(.+?)(?<=[^\s*])\1(?![\w/*])"), r"\2"),
    (re.compile(r"!?\[([^\]]+)\]\([^)\s]*\)"), r"\1"),
    (re.compile(r"`{3,}\w*"), ""),
    (re.compile(r"(`+)([^`]+)\1"), r"\2"),
    (re.compile(r"^(?:(?:>|[-*+]|#{1,6})\s+)+"), ""),
)
# What a harness sets down where a prompt would be, end to end, in text cleaned by `person_opening`. Narrower than
# `_NAMELESS_RE`: a summary of what went before names nothing, but somebody's words are in it.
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


class Opening(NamedTuple):
    """How a conversation opens, and what a person would call it by that: each on one line, ``''`` when nothing says.

    The ``name`` is whole: :func:`conversation_title` cuts whichever name it takes.
    """

    name: str
    line: str


def told(text: str) -> Opening | None:
    """How a prompt opens a conversation; None when it says nothing of what that is about.

    The one home of that rule: every surface shows what comes of it, and none keeps harness phrases of its own.
    """
    said = _unwrapped(text).strip()
    if (summary := _TEAMMATE_RE.match(said)) is not None:
        return _opened(cut_line(" ".join(summary[1].split())))
    said = _TEAMMATE_TAG_RE.sub("", _PLAN_RE.sub("", said))
    if said.startswith("{"):  # A script's facts: they open nothing, but one of them may be a name.
        return _opened(cut_line(_json_name(said), TITLE_CHARS))
    said = _REVIEWED_RE.sub("", said)
    line = " ".join(said.split())
    if not line or _NAMELESS_RE.match(line):
        return None
    return Opening(_called(said) or line, cut_line(line))


def _opened(line: str) -> Opening | None:
    """An opening a person would call by the words it opens with; None when there are none."""
    return Opening(line, line) if line else None


def _json_name(brief: str) -> str:
    for found in _JSON_NAME_RE.finditer(brief):
        with contextlib.suppress(ValueError):  # An escape JSON does not have.
            if name := " ".join(json.loads(found[1]).split()):
                return name
    return ""


def _called(said: str) -> str:
    """What a person would call a prompt, in its own words: its heading if it opens with one, else how it begins."""
    if (skill := _SKILL_RE.match(said)) is not None:
        said = said[heading.start(2) :].partition("\n")[0] if (heading := _HEADING_RE.search(said, skill.end())) else ""
    while (wrapper := _WRAPPER_RE.match(said)) is not None:
        inside, _, after = said[wrapper.end() :].partition(f"</{wrapper[1]}>")
        said = inside.strip() or after.strip()
    if (element := _ELEMENT_RE.match(said)) is not None:
        said = element[2]
    elif (titled := _TASK_TITLE_RE.match(said)) is not None:
        said = titled[1]
    elif (heading := _HEADING_RE.match(said)) is not None:
        after, said = said[heading.end() :], heading[2]
        if _BEFORE_WORK_RE.match(said):
            ranked = _HEADING_RE.finditer(_FENCED_RE.sub("", after))
            said = next((h[2] for h in ranked if len(h[1]) <= len(heading[1])), said)
    name = " ".join(said.split())
    for marks, words in _MARKS:
        name = marks.sub(words, name)
    return " ".join(name.split())


def opening_of(texts: Iterable[str], asides: Iterable[str] = ()) -> Opening:
    """How a conversation opens: the first of its prompts' ``texts`` that says what it is about, as :func:`told`.

    A harness often speaks first (its context, a ``/clear``), so the person's words may be the third text or the
    fifth. ``asides`` are the texts its harness did not say anybody typed: a script's prompt is one, and opens a
    conversation in which nobody typed a word. Where none of the first :data:`OPENING_TEXTS` says anything, a skill or
    a warm-up that was run is what there was; both are ``''`` where there was not even that.
    """
    typed = [text[:OPENING_WINDOW] for text in islice(texts, OPENING_TEXTS)]
    opening = next(filter(None, map(told, typed)), None)
    if opening is None and all(heard(text)[0] != "words" for text in typed):
        opening = next(filter(None, (told(text[:OPENING_WINDOW]) for text in islice(asides, OPENING_TEXTS))), None)
    return opening or next(filter(None, map(_ran, typed)), None) or Opening("", "")


def _ran(text: str) -> Opening | None:
    """What a harness ran where a prompt would be, by its own name for it."""
    said = _unwrapped(text).strip()
    if _SKILL_RE.match(said):
        return _opened(cut_line(_called(said), TITLE_CHARS))
    return _opened(said) if said == "Warmup" else None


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


def conversation_title(attributes: Mapping[str, Any], opening: Opening) -> str:
    """What a person would call a conversation, on one line; ``''`` when nothing here says.

    The name they gave it, else the harness's own, else the task its parent gave it (its log's ``attributes`` hold all
    three), else what its ``opening`` is called. An agent's opening is a brief, or its parent's own prompt handed on:
    many agents share one, and its task is what tells them apart.
    """
    given = (*(attributes.get(key) for key in ("custom_title", "title", "agent_description")), opening.name)
    lines = (" ".join(name.split()) for name in given if isinstance(name, str))
    return cut_line(next((line for line in lines if line), ""), TITLE_CHARS)


def task_line(given: str) -> str:
    """An agent's task as it is kept, on one line: the call that gave it, its log and the archive then compare."""
    return cut_line(" ".join(given.split()), TITLE_CHARS)


_TOOL_ALIASES = {h.name: h.tool_aliases for h in HARNESSES}
FILE_TOOLS = {
    "file.read": "r",
    "file.edit": "e",
    "file.write": "w",
    "read_file": "r",
    "edit_file": "e",
    "write_file": "w",
    "apply_patch": "e",
}
SHELL_TOOL = "shell.execute"
SHELL_TOOLS = (SHELL_TOOL, "shell")  # as Codex called it at first, whose logs name it so
PATCH_BEGINS = "*** Begin Patch"
_PATH_KEYS = ("file_path", "path", "Path", "filePath", "AbsolutePath", "TargetFile")
_PATCH_KEYS = ("raw", "patchText", "patch", "input")
_COMMAND_KEYS = ("command", "cmd", "raw")
_APPLIES = re.compile(r"\bapply_?patch\b")
_GOES_TO = re.compile(r"""(?:^|[;&|(\n])\s*cd\s+("[^"\n]+"|'[^'\n]+'|[^\s;&|)]+)""")
_PATCH_LINE = re.compile(r"^\*\*\* (?:(Add|Update|Delete) File|Move to): (.*\S)", re.MULTILINE)


def canonical_tool_name(harness: str, raw_name: str | None) -> str:
    return _TOOL_ALIASES.get(harness, {}).get(raw_name, raw_name) if raw_name else "unknown"


def _absolute(path: str, folder: str | None) -> str | None:
    """``path``, which may start from ``folder``; None where nobody can say from where it does."""
    if not path.startswith("/"):
        if not (folder and folder.startswith("/")):
            return None
        path = str(PurePosixPath(folder) / path)
    cleaned = str(PurePosixPath(path)).rstrip("/") or "/"
    return cleaned if cleaned.startswith("/") else None


def _said(given: Mapping[str, Any], keys: Sequence[str]) -> str:
    """The first of ``keys`` that says something."""
    return next((said.strip() for said in map(given.get, keys) if isinstance(said, str) and said.strip()), "")


def _patched(patch: str) -> dict[str, str]:
    """The files that a patch in the form of ``apply_patch`` changes, as it names them, and how. Each has a header, and
    no line of a file can look like one: those begin with a space, a plus or a minus."""
    _, begins, body = patch.partition(PATCH_BEGINS)
    if begins and body.lstrip(" ").startswith("\\n"):  # a string in a script that makes the call
        body = body.replace("\\n", "\n")
    ops = {"Add": "w", "Update": "e", "Delete": "e", "": "w"}  # one that is moved is written where it goes
    return {path: ops[how] for how, path in _PATCH_LINE.findall(body)}


def touched_files(tool: str, given: Mapping[str, Any] | None, *, workspace_path: str | None = None) -> dict[str, str]:
    """The files that a tool call names, by their whole paths, and whether it reads (``r``), edits (``e``) or writes
    (``w``) each. ``tool`` is its :func:`canonical_tool_name`, and ``given`` what it was called with.

    A tool for files names one, or has a patch that names several. A shell command names those of the patch that it
    gives to ``apply_patch``, and of any other command nobody can say what it does to which.
    """
    if not isinstance(given, Mapping):
        return {}
    folder = workspace_path
    if tool in SHELL_TOOLS:
        words = given.get("command")  # the last of which may be a script, `bash -lc` before it
        command = "\n".join(map(str, words)) if isinstance(words, list) else _said(given, _COMMAND_KEYS)
        before, begins, _ = command.partition(PATCH_BEGINS)
        if not begins or not _APPLIES.search(before):
            return {}
        for typed in filter(None, (_said(given, ("workdir",)), *_GOES_TO.findall(before))):
            goes_to = typed.strip("\"'")
            only_the_shell_knows = goes_to.startswith(("~", "-")) or "$" in goes_to
            folder = None if only_the_shell_knows else _absolute(goes_to, folder)
        named = _patched(command)
    elif tool not in FILE_TOOLS:
        return {}
    elif path := _said(given, _PATH_KEYS):
        named = {path: FILE_TOOLS[tool]}
    else:
        named = _patched(_said(given, _PATCH_KEYS))
    return {whole: op for path, op in named.items() if (whole := _absolute(path, folder))}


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


#: What siftd 0.17 left out of a tool's result, and the keys it wrote in its place.
_LEFT_OUT = ("binary_content", "base64_content")
_STAND_IN = frozenset({"content", "filtered_reason", "media_type", "original_size", "original_type", "type"})


def texts_of(said: Iterable[str]) -> Counter[str]:
    """The texts and numbers in ``said``, each the JSON of what was said at once, and how often each is there.

    What 0.17 wrote in place of a picture or a binary file is none: it says only that something was there.
    """
    texts: Counter[str] = Counter()
    inside = [json.loads(one) for one in said]
    while inside:
        value = inside.pop()
        if isinstance(value, dict):
            stands_in = value.get("filtered_reason") in _LEFT_OUT
            inside.extend(held for key, held in value.items() if not (stands_in and key in _STAND_IN))
        elif isinstance(value, list):
            inside.extend(value)
        elif value is not None and not isinstance(value, bool) and (text := str(value).strip()):
            texts[text] += 1
    return texts


class Saying(NamedTuple):
    """What a message or a tool call says in one copy of a conversation."""

    name: str | None  # its id in the log
    at: str
    opens: bool  # a prompt, with which a turn begins
    told: tuple[str, ...]  # the JSON of each block of it, or of what the tool was asked and answered


def said_only_in(one: Sequence[Saying], other: Sequence[Saying], *more: Sequence[Saying]) -> Counter[str]:
    """The texts (:func:`texts_of`) that ``one`` says and no other copy of the same conversation, neither ``other`` nor
    ``more``: they would be lost with it. Whoever says "go on" twice has said two things, so it is not enough that a
    copy has the words as often: it has to say them in the same message or tool call.

    That is known by its name, or by the time of it. A harness writes an answer in parts, and one copy may have as one
    message, with the name and the time of its beginning, what another has as several; so words that are left over are
    also looked for before and after in the same turn, as long as both copies have the message that began first.

    A copy may lack turns, the beginning of the first it has, and the end of any, as where a log was cut or went on.
    Then nothing counts as said there that is not. Where names and times say too little, words that another copy does
    have may count as said in ``one`` alone.
    """
    lacking = zip(*(_not_in(one, copy) for copy in (other, *more)), strict=True)
    return sum((functools.reduce(operator.and_, each) for each in lacking), Counter())


#: Where words were said: the message, the moment or the turn, and what puts those of one turn in order.
type _Place = tuple[Hashable, float] | None
type _Known = Sequence[tuple[str | None, datetime | None]]  # the name and the time of each


def _not_in(one: Sequence[Saying], other: Sequence[Saying]) -> list[Counter[str]]:
    """For each message and tool call of ``one``, the texts it says that are not said there in ``other``."""
    mine, its = ([(saying.name, safe_instant(saying.at)) for saying in copy] for copy in (one, other))
    in_both: set[object] = ({*chain(*mine)} & {*chain(*its)}) - {None}
    turns = sorted({at for saying in (*one, *other) if saying.opens and (at := safe_instant(saying.at))})

    def by_name(said: _Known) -> list[_Place]:
        return [(name, 0) if name else None for name, _at in said]

    def by_time(said: _Known) -> list[_Place]:
        return [(at, 0) if at else None for _name, at in said]

    def by_turn(said: _Known, way: int, *, only: bool = False) -> list[_Place]:
        """In the order of time or, with ``way`` -1, against it; ``only`` what is in both copies."""
        return [
            (bisect_right(turns, at), way * at.timestamp()) if at and (not only or {name, at} & in_both) else None
            for name, at in said
        ]

    ours, theirs = ([Counter(saying.told) for saying in copy] for copy in (one, other))
    for texts in (False, True):  # two copies agree in nearly all, so only what they do not is looked into
        if texts:
            ours, theirs = ([texts_of(left.elements()) for left in copy] for copy in (ours, theirs))
        _pair(ours, theirs, by_name(mine), by_name(its))
        _pair(ours, theirs, by_time(mine), by_time(its))
        _pair(ours, theirs, by_turn(mine, 1), by_turn(its, 1, only=True))
        _pair(ours, theirs, by_turn(mine, -1, only=True), by_turn(its, -1))
    return [+left for left in ours]


def _pair(
    ours: Sequence[Counter[str]], theirs: Sequence[Counter[str]], where: Sequence[_Place], its_where: Sequence[_Place]
) -> None:
    """Take out of both what they say in one place, but for what they say there after us."""
    there: defaultdict[tuple[Hashable, str], list[tuple[float, int]]] = defaultdict(list)
    for place, j in sorted(((at, j) for j, at in enumerate(its_where) if at), key=lambda one: one[0][1], reverse=True):
        for words in theirs[j].elements():
            there[place[0], words].append((place[1], j))
    for place, i in sorted(((at, i) for i, at in enumerate(where) if at), key=lambda one: one[0][1]):
        for words in [*ours[i].elements()]:
            found = there.get((place[0], words))
            if found and found[-1][0] <= place[1]:
                theirs[found.pop()[1]][words] -= 1
                ours[i][words] -= 1


def as_dict(raw: Any) -> dict[str, Any] | None:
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
    obj = as_dict(raw)
    return (
        obj["text"] if (obj is not None and isinstance(obj.get("text"), str)) else (raw if isinstance(raw, str) else "")
    )


def injected_text(raw: Any) -> str:
    """What a ``meta_text`` block holds: text its harness did not say a person typed. A script's prompt is one too."""
    return str((as_dict(raw) or {}).get("meta_text") or "")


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
    if (obj := as_dict(raw)) is not None:
        for k in ("thinking", "text"):
            if isinstance(obj.get(k), str):
                return obj[k]
        if "description" in obj or "subject" in obj:
            s, d = obj.get("subject"), obj.get("description")
            return f"{s}: {d}" if (s and d) else str(d or s or "")
    return raw if isinstance(raw, str) else ""


def extract_tool_use_id(raw: Any) -> str | None:
    obj = as_dict(raw)
    return (
        next((v for k in ("id", "tool_use_id", "call_id") if isinstance(v := obj.get(k), str) and v), None)
        if obj
        else None
    )


def extract_tool_result(raw: Any) -> str:
    if (obj := as_dict(raw)) is not None:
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
