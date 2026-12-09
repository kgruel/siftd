"""Pure domain rules shared across index folds, builder, and queries."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any

from harnesslog.decoders import HARNESSES

_ISO_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")


def normalize_external_id(harness: str, external_id: str) -> str:
    """Apply idempotent pre-merge sid normalization (Aider space -> ``T``)."""
    return external_id.strip().replace(" ", "T") if harness == "aider" else external_id


def to_utc(value: str) -> datetime:
    """Resolve an ISO-8601 timestamp string to an aware UTC datetime (naive = UTC)."""
    candidate = f"{value[:-1]}Z" if value.endswith("z") else value
    try:
        parsed = datetime.fromisoformat(candidate)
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
        return (date.today() - timedelta(days=1 if kw == "yesterday" else 0)).isoformat()
    if m := re.fullmatch(r"(\d+)([dw])", kw):
        try:
            return (date.today() - timedelta(days=int(m[1]) * (7 if m[2] == "w" else 1))).isoformat()
        except OverflowError as exc:
            raise ValueError(f"invalid date: {raw!r} is out of range") from exc
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError as exc:
            raise ValueError(f"invalid date: {raw!r} is not a real calendar date") from exc
    if re.match(r"\d{4}-\d{2}-\d{2}.\d{2}:\d{2}", raw):
        return to_utc(raw).replace(tzinfo=None).isoformat(timespec="seconds")
    raise ValueError(f"invalid date format: {raw!r}")


_CLAUDE_VAR = "opus|sonnet|haiku|fable"
_GEMINI_VAR = "pro|flash|flash-lite|ultra"
_OPENAI_RE = re.compile(r"^(?:gpt-[A-Za-z0-9][A-Za-z0-9._-]*|o\d+(?:-[a-z0-9]+)*|codex-[A-Za-z0-9][A-Za-z0-9._-]*)$")
_CLAUDE_PATTERNS = (
    (re.compile(rf"^claude-({_CLAUDE_VAR})-(\d+)-(\d+)-(\d{{8}})$"), lambda m: f"claude-{m[1]}-{m[2]}-{m[3]}"),
    (re.compile(rf"^claude-(\d+)-(\d+)-({_CLAUDE_VAR})-(\d{{8}})$"), lambda m: f"claude-{m[1]}-{m[2]}-{m[3]}"),
    (re.compile(rf"^claude-(\d+)-({_CLAUDE_VAR})-(\d{{8}})$"), lambda m: f"claude-{m[1]}-{m[2]}"),
    (re.compile(rf"^claude-({_CLAUDE_VAR})-(\d+)[.-](\d+)$"), lambda m: f"claude-{m[1]}-{m[2]}-{m[3]}"),
    (re.compile(rf"^claude-({_CLAUDE_VAR})-(\d+)$"), lambda m: m.group(0)),
)
_GEMINI_GA_RE = re.compile(rf"^gemini-(\d+(?:\.\d+)?)-({_GEMINI_VAR})(-preview)?$")
_GEMINI_TOOLS_RE = re.compile(rf"^gemini-(\d+(?:\.\d+)?)-({_GEMINI_VAR})-preview-customtools$")


def parse_model_name(raw_name: str | None) -> tuple[str | None, str | None]:
    """Return ``(canonical_name, creator)`` for a raw model identifier."""
    if not raw_name or not (name := raw_name.strip()):
        return None, None
    if name.startswith("claude-"):
        for pat, fmt in _CLAUDE_PATTERNS:
            if m := pat.match(name):
                return fmt(m), "anthropic"
        return name, None
    if name.startswith("gemini-"):
        if m := _GEMINI_GA_RE.match(name):
            return f"gemini-{m[1]}-{m[2]}", "google"
        return (name, "google") if _GEMINI_TOOLS_RE.match(name) else (name, None)
    return (name, "openai") if _OPENAI_RE.match(name) else (name, None)


SHELL_TAG_PREFIX = "shell:"
DERIVATIVE_TAG = "siftd:derivative"
# category -> (first-word commands, regex patterns, pipe commands, substring keywords)
_SHELL_RULES: tuple[tuple[str, frozenset[str], tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...] = (
    ("test", frozenset(), (r"\bcargo\s+test\b", r"\bgo\s+test\b", r"\bnpm\s+test\b"), (), ("pytest", "jest", "vitest", "mocha")),
    ("lint", frozenset(("ruff", "eslint", "mypy", "pylint", "flake8", "black", "isort")), (r"\buv\s+run\s+(?:ty|ruff)\b",), (), ()),
    ("vcs", frozenset(("git", "yadm", "gh")), (), (), ()),
    ("search", frozenset(("grep", "rg", "find", "ag")), (), ("grep", "rg"), ()),
    ("file", frozenset(("ls", "cat", "head", "tail", "mv", "cp", "rm", "mkdir", "tree", "wc", "nl", "touch", "chmod", "chown", "ln", "sed", "awk")), (), ("head", "tail", "wc", "nl", "sed", "awk"), ()),
    ("remote", frozenset(("ssh", "scp", "rsync", "curl", "wget", "ping", "dig", "nc", "netstat")), (), (), ()),
    ("db", frozenset(("sqlite3", "sqlite-utils", "psql", "mysql")), (), ("sqlite3",), ()),
    ("infra", frozenset(("docker", "terraform", "ansible", "kubectl", "k9s", "helm")), (), (), ()),
    ("ai", frozenset(("claude", "gemini", "aider", "codex")), (), (), ()),
    ("python", frozenset(("python", "python3")), (r"\buv\s+run\s+python",), (), ()),
    ("node", frozenset(("npm", "node", "yarn", "pnpm", "npx", "bun")), (), (), ()),
    ("package", frozenset(("pip", "brew", "apt", "cargo")), (r"^uv\s+(?!run)",), (), ()),
    ("shell", frozenset(("echo", "sleep", "source", ".", "date", "which", "pwd", "env", "export", "bash", "zsh", "sh", "tmux", "screen", "open", "pbcopy", "pbpaste", "for", "while", "if", "case", "test", "[")), (), (), ()),
)
SHELL_TAG_NAMES = frozenset(f"{SHELL_TAG_PREFIX}{cat}" for cat, *_ in _SHELL_RULES)
AUTO_TAG_VOCABULARY = SHELL_TAG_NAMES | {DERIVATIVE_TAG}
_SIFTD_MCP_READ_TOOLS = frozenset(p + t for p in ("mcp__siftd__", "siftd_") for t in ("search", "list_conversations", "show"))


def categorize_shell_command(cmd: str) -> str | None:
    if not cmd:
        return None
    parts = re.sub(r"^cd\s+[^&]+&&\s*", "", cmd).strip().split()
    first = parts[0] if parts else ""
    for cat, cmds, pats, pipes, kws in _SHELL_RULES:
        if first in cmds or any(kw in cmd for kw in kws) or any(re.search(p, cmd) for p in pats):
            return cat
        if any(re.search(rf"\|\s*{pc}\b", cmd) for pc in pipes):
            return cat
    return None


def shell_tag_for_call(tool_name: str, input_data: Mapping[str, Any] | None) -> str | None:
    if tool_name != "shell.execute" or not input_data:
        return None
    cmd = input_data.get("command") or input_data.get("cmd") or ""
    if not isinstance(cmd, str) or not cmd:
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


OPENING_WINDOW, OPENING_CHARS = 4000, 240


def _xml_block(tag: str) -> re.Pattern[str]:
    t = re.escape(tag)
    return re.compile(rf"<{t}(?:\s[^>]*)?>([\s\S]*?)(?:</{t}>|\Z)", re.IGNORECASE)


_COMMAND_NAME, _COMMAND_ARGS, _BASH_INPUT = _xml_block("command-name"), _xml_block("command-args"), _xml_block("bash-input")
_INJECTED_BLOCKS = tuple(
    _xml_block(t)
    for t in (
        "system-reminder", "local-command-stdout", "local-command-stderr", "local-command-caveat",
        "bash-stdout", "bash-stderr", "user-prompt-submit-hook", "tools-used-before-summary", "command-message",
    )
)
_IMAGE_TAG = re.compile(r"<image\b[^>]*>(?:\s*</image>)?", re.IGNORECASE)
_WORKFLOW_RE = re.compile(r"^\s*\[Workflow harness\s*[—–-][^\]]*\]\s*", re.IGNORECASE)
_WORKFLOW_HANDOVER_RE = re.compile(r"\b(?:this request wins|task text follows)\s*:\s*", re.IGNORECASE)
_CAVEAT_RE = re.compile(r"Caveat:\s*The messages below were generated by the user[^.…]*[.…]?(?:\s*DO NOT respond to these messages[^.]*(?:\.|\Z))?", re.IGNORECASE)
_BARE_RE = re.compile(r"[\s…]*")


def person_opening(text: str) -> str:
    """Strip harness boilerplate wrapping from prompt text and collapse whitespace."""
    t = text
    if _WORKFLOW_RE.search(t):
        rest = _WORKFLOW_RE.sub("", t, count=1)
        if (handover := _WORKFLOW_HANDOVER_RE.search(rest)) is None:
            return ""
        t = rest[handover.end() :]
    if "<" in t or "caveat" in t.lower():
        if (name := _COMMAND_NAME.search(t)) is not None:
            args = _COMMAND_ARGS.search(t)
            t = _COMMAND_ARGS.sub(" ", _COMMAND_NAME.sub(" ", t))
            cmd = name.group(1).strip()
            typed = "" if not cmd else (cmd if cmd.startswith("/") else f"/{cmd}")
            t = f"{typed} {args.group(1).strip() if args else ''} {t}"
        else:
            t = _COMMAND_ARGS.sub(lambda m: f" {m.group(1)} ", t)
        t = _BASH_INPUT.sub(lambda m: f" !{m.group(1).strip()} ", t)
        for blk in _INJECTED_BLOCKS:
            t = blk.sub(" ", t)
        t = _CAVEAT_RE.sub(" ", _IMAGE_TAG.sub(" ", t))
    t = " ".join(t.split())
    return "" if _BARE_RE.fullmatch(t) else t


def cut_line(text: str, max_chars: int = OPENING_CHARS) -> str:
    return text if len(text) <= max_chars else text[: max_chars - 1].rstrip() + "…"


_TOOL_ALIASES = {h.name: h.tool_aliases for h in HARNESSES}
FILE_TOOLS = {"file.read": "r", "file.edit": "e", "file.write": "w", "read_file": "r", "edit_file": "e", "write_file": "w"}
SHELL_TOOL = "shell.execute"


def canonical_tool_name(harness: str, raw_name: str | None) -> str:
    return _TOOL_ALIASES.get(harness, {}).get(raw_name, raw_name) if raw_name else "unknown"


def extract_file_path(input_data: Mapping[str, Any] | None, *, workspace_path: str | None = None) -> str | None:
    if not isinstance(input_data, Mapping):
        return None
    raw = next((v.strip() for k in ("file_path", "path", "Path") if isinstance(v := input_data.get(k), str) and v.strip()), None)
    if not raw:
        return None
    if not raw.startswith("/"):
        if not (workspace_path and workspace_path.startswith("/")):
            return None
        raw = str(PurePosixPath(workspace_path) / raw)
    cleaned = str(PurePosixPath(raw)).rstrip("/") or "/"
    return cleaned if cleaned.startswith("/") else None


def unrecorded_file_note(harness: str | None, shell: int, unnamed: int) -> str:
    ways = [
        *([f"{shell:,} shell command{'s' if shell != 1 else ''}"] if shell else []),
        *([f"{unnamed:,} file call{'s' if unnamed != 1 else ''} that name{'' if unnamed != 1 else 's'} no path"] if unnamed else []),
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
    return obj["text"] if (obj is not None and isinstance(obj.get("text"), str)) else (raw if isinstance(raw, str) else "")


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
    return next((v for k in ("id", "tool_use_id", "call_id") if isinstance(v := obj.get(k), str) and v), None) if obj else None


def extract_tool_result(raw: Any) -> str:
    if (obj := _as_dict(raw)) is not None:
        for k in ("text", "content", "output", "result"):
            if k not in obj:
                continue
            val = obj[k]
            if isinstance(val, str):
                return val
            if isinstance(val, dict):
                return val["text"] if isinstance(val.get("text"), str) else dump_json(val)
            if isinstance(val, list):
                return "\n".join(x if isinstance(x, str) else (str(x["text"]) if isinstance(x, dict) and "text" in x else dump_json(x)) for x in val)
            return str(val)
    return raw if isinstance(raw, str) else ""
