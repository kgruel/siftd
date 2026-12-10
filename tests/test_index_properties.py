"""Metamorphic properties of the disposable index: how the results of two related builds must relate.

The index's other oracle is the old implementation (tests/verify/test_gate1_differential.py), and it leaves at
cutover. A relation here never says what a query should return, only how two answers must agree, so no property
can be passed by hard-coding an answer.

Every property draws a small durable corpus (``corpora``): sessions in two harnesses, some sub-agents of another,
captured into a rawcask vault on two devices (some with an older, shorter copy on the other device), or rows of a
legacy v16 ``siftd.db`` that name owners and user tags (some vault sessions have a legacy row too), plus
annotation events in per-device logs. ``build`` writes it through the public capture and annotation APIs (the legacy
rows through plain SQL against the v16 schema fixture), rebuilds the index, and everything is read back through
``siftd.index.query``.

R. RELATIONS in tests/architecture/test_test_shape.py names the relation each property here holds.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import random
import shutil
import sqlite3
import tempfile
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest
from harnesslog.decoders import claude_code, codex_cli
from hypothesis import Phase, event, given, settings
from hypothesis import strategies as st
from rawcask import Address, Vault

from siftd.annotations import append_annotation
from siftd.capture import HostFacts, capture_source, erase_source, list_primary_sources
from siftd.ids import session_id, session_ref, workspace_id
from siftd.index import builder as idx_builder
from siftd.index import rebuild_index, resolve_session_id, update_index
from siftd.index import schema as idx_schema
from siftd.index.query import (
    get_conversation_detail,
    get_conversation_files,
    get_event_detail,
    get_related,
    get_stats,
    get_stats_economy,
    get_workspace_detail,
    list_conversations,
    list_tags,
    list_workspaces,
    search_index,
)

# --- Vocabulary --------------------------------------------------------------------------------------------

HARNESSES = {"claude_code": claude_code.HARNESS, "codex_cli": codex_cli.HARNESS}
HOME_DEVICES = ("laptop", "bench")  # a vault session is captured on one; its mirror on the other
SPARE_DEVICE = "homelab"  # where duplicate_idempotence presents a second copy
ANNOTATION_DEVICES = (*HOME_DEVICES, SPARE_DEVICE)
VAULT_OWNER = "carol"  # rebuild_index(default_owner=...): owns every session no legacy row names an owner for
LEGACY_OWNERS = ("alice", "bob")
STRANGER = "mallory"  # owns nothing
OWNERS_ASKED = (*LEGACY_OWNERS, VAULT_OWNER, STRANGER)
WORKSPACES = ("/work/alpha", "/work/beta", "/work/gamma")
FILES = ("/work/notes.md", "/work/alpha/README.md")  # read from any workspace, so sessions share them
WORDS = ("sqlite", "atlas", "vectors", "pricing", "lineage")
# shell:test, shell:vcs, shell:file, and the derived siftd:derivative tag
COMMANDS = ("pytest -q", "git status", "ls -la", "siftd search sqlite")
MODELS = {
    "claude_code": ("claude-sonnet-4-5-20250929", "claude-opus-4-1-20250805"),
    "codex_cli": ("gpt-5", "gpt-5-codex"),
}
CLAUDE_TOOLS = {"file.read": "Read", "shell.execute": "Bash"}
USER_TAGS = ("bug", "perf", "ship")
ANNOTATED_TAGS = (*USER_TAGS, "siftd:derivative")  # an absent edge on a derived tag suppresses it
FILTER_TAGS = (*ANNOTATED_TAGS, "shell:test", "shell:vcs", "shell:")  # "shell:" is a prefix: every shell tag
V16_SCHEMA = Path(__file__).parent / "fixtures" / "schemas" / "v16.sql"
EXHAUSTIVE = 1000  # a search n no corpus here can fill

LIST_VISIBLE = frozenset({"opening", "harness", "lineage", "timing", "economy"})
DETAIL_VISIBLE = frozenset({"metrics", "lineage"})
UNSTORED_STATS = ("db_path", "db_size_bytes")  # where the index file lives and how SQLite sized it, not what it holds

# --- Corpus model ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Session:
    """One generated session: two turns of prompt and reply, both carrying ``token``, with optional tool calls."""

    n: int
    harness: str
    home: str  # a HOME_DEVICES name (captured into the vault) or "legacy" (a row in siftd.db)
    owner: str | None  # named by the session's legacy row; None leaves the session to VAULT_OWNER
    workspace: str
    day: int
    hour: int
    words: tuple[str, ...]
    model: str
    command: str | None  # shell command run in turn 1
    reads: str | None  # FILES entry read in turn 0 (never on a codex log: codex has no file tool)
    legacy_tags: tuple[str, ...]  # user tags on the legacy row
    mirror: bool  # vault only: the other home device holds an older copy, turn 0 alone
    legacy_copy: bool  # vault only: siftd.db holds a row for it too (its owner and user tags count, its content not)
    parent: int | None = None  # claude_code only: a sub-agent of the claude_code session with this ordinal
    content_sid: str | None = None  # vault claude_code only: JSONL sessionId when it differs from the path sid
    cache_read: int = 0  # vault claude_code only: cache_read_input_tokens per turn
    cache_write: int = 0  # vault claude_code only: cache_creation_input_tokens per turn

    @property
    def sid(self) -> str:
        if self.harness == "codex_cli":
            return f"00000000-0000-4000-8000-{self.n:012d}"
        return f"sess-{self.parent}.a{self.n}" if self.parent is not None else f"sess-{self.n}"

    @property
    def external_id(self) -> str:
        """The legacy row's external id (a sub-agent's names its parent, as v16 stored them)."""
        if self.parent is not None:
            return f"{self.harness}::sess-{self.parent}::agent::a{self.n}"
        return f"{self.harness}::{self.sid}"

    @property
    def log_path(self) -> Path:
        """Where the harness keeps this session's log, relative to its root."""
        if self.harness == "codex_cli":
            day = f"{self.day:02d}"
            return Path("sessions", "2026", "04", day, f"rollout-2026-04-{day}T{self.hour:02d}-00-00-{self.sid}.jsonl")
        if self.parent is not None:
            return Path("projects", "-work", f"sess-{self.parent}", "subagents", f"agent-a{self.n}.jsonl")
        return Path("projects", "-work", f"{self.sid}.jsonl")

    @property
    def ref(self) -> str:
        return session_ref(self.harness, self.sid)

    @property
    def id(self) -> str:
        return session_id(self.ref)

    @property
    def token(self) -> str:
        """A word only this session's text holds."""
        return f"tok{self.n}q"

    @property
    def expected_owner(self) -> str:
        return self.owner or VAULT_OWNER

    @property
    def lookup_keys(self) -> tuple[str, ...]:
        """Every key a session lookup resolves: wire id, canonical ref, id prefix, and a legacy row's ULID."""
        alias = (_ulid("conversation", self.n),) if self.home == "legacy" or self.legacy_copy else ()
        return (self.id, self.ref, self.id[:14], *alias)

    def at(self, turn: int, second: int = 0) -> str:
        return f"2026-04-{self.day:02d}T{self.hour:02d}:{turn:02d}:{second:02d}Z"

    def texts(self, turn: int) -> tuple[str, str]:
        """The turn's prompt and reply."""
        if turn == 0:
            words = " ".join(self.words)
            return f"Investigate {words} {self.token}", f"Checked {words} for {self.token}"
        return f"Continue {self.token}", f"Ran the next step for {self.token}"

    def tool(self, turn: int) -> tuple[str, dict[str, str]] | None:
        """``(canonical tool name, input)`` of the turn's tool call, if it makes one."""
        if turn == 0 and self.reads:
            return "file.read", {"file_path": self.reads}
        if turn == 1 and self.command:
            return "shell.execute", {"command": self.command}
        return None


@dataclass(frozen=True)
class Tagging:
    """One annotation event: ``by`` sets ``tag`` on the corpus's ``target``-th session to ``state``."""

    target: int
    tag: str
    state: Literal["present", "absent"]
    day: int
    minute: int
    by: str

    @property
    def at(self) -> str:
        return f"2026-04-{self.day:02d}T12:{self.minute:02d}:00.000000Z"


@dataclass(frozen=True)
class Capture:
    """One capture into the vault: the first ``turns`` turns of a session's log, written under ``origin`` on
    ``device``."""

    device: str
    session: Session
    turns: int
    origin: str = "origin"


@dataclass(frozen=True)
class Corpus:
    sessions: tuple[Session, ...]
    taggings: tuple[Tagging, ...]

    @property
    def vault(self) -> tuple[Session, ...]:
        return tuple(s for s in self.sessions if s.home != "legacy")

    @property
    def legacy(self) -> tuple[Session, ...]:
        """The sessions siftd.db holds a row for."""
        return tuple(s for s in self.sessions if s.home == "legacy" or s.legacy_copy)

    def captures(self) -> list[Capture]:
        out = []
        for s in self.vault:
            out.append(Capture(s.home, s, 2))
            if s.mirror:
                out.append(Capture(next(d for d in HOME_DEVICES if d != s.home), s, 1))
        return out

    def probes(self) -> tuple[str, ...]:
        """The queries ``observe`` records: every word, every session's token, and one two-word query."""
        return (*WORDS, *(s.token for s in self.sessions), f"{WORDS[0]} {WORDS[1]}")


@dataclass(frozen=True)
class Arrangement:
    """The order durable inputs are written in (by index into captures, legacy rows, taggings), and the device log
    each tagging is appended to."""

    captures: tuple[int, ...]
    legacy: tuple[int, ...]
    taggings: tuple[int, ...]
    devices: tuple[str, ...]

    @classmethod
    def natural(cls, corpus: Corpus) -> Arrangement:
        count = len(corpus.taggings)
        return cls(
            tuple(range(len(corpus.captures()))),
            tuple(range(len(corpus.legacy))),
            tuple(range(count)),
            tuple(HOME_DEVICES[i % 2] for i in range(count)),
        )

    def reversed(self) -> Arrangement:
        """Every input written in the opposite order, each tagging still to its own device's log."""
        return Arrangement(self.captures[::-1], self.legacy[::-1], self.taggings[::-1], self.devices)


# --- Writing durable inputs --------------------------------------------------------------------------------


def _ulid(kind: str, *parts: object) -> str:
    """A deterministic 26-character legacy row id."""
    return "01" + hashlib.sha256(repr((kind, *parts)).encode()).hexdigest()[:24].upper()


def _jsonl(records: Iterable[dict[str, Any]]) -> bytes:
    return b"".join(json.dumps(record).encode() + b"\n" for record in records)


def _claude_log(s: Session, turns: int) -> bytes:
    # A sub-agent's records carry its parent's session id and its own agent id, as Claude Code writes them.
    who = (
        {"sessionId": f"sess-{s.parent}", "agentId": f"a{s.n}"}
        if s.parent is not None
        else {"sessionId": s.content_sid or s.sid}
    )
    records: list[dict[str, Any]] = []
    for turn in range(turns):
        prompt, reply = s.texts(turn)
        content: list[dict[str, Any]] = [{"type": "text", "text": reply}]
        if (tool := s.tool(turn)) is not None:
            name, args = tool
            content.append({"type": "tool_use", "id": f"{s.sid}-t{turn}", "name": CLAUDE_TOOLS[name], "input": args})
        records.append(
            {
                "type": "user",
                **who,
                "cwd": s.workspace,
                "timestamp": s.at(turn),
                "uuid": f"{s.sid}-u{turn}",
                "message": {"role": "user", "content": [{"type": "text", "text": prompt}]},
            }
        )
        usage: dict[str, int] = {"input_tokens": 100 + turn, "output_tokens": 10 + turn}
        if s.cache_read:
            usage["cache_read_input_tokens"] = s.cache_read + turn
        if s.cache_write:
            usage["cache_creation_input_tokens"] = s.cache_write
        records.append(
            {
                "type": "assistant",
                **who,
                "timestamp": s.at(turn, 30),
                "uuid": f"{s.sid}-a{turn}",
                "message": {
                    "id": f"{s.sid}-m{turn}",
                    "role": "assistant",
                    "model": s.model,
                    "content": content,
                    "usage": usage,
                },
            }
        )
    return _jsonl(records)


def _codex_log(s: Session, turns: int) -> bytes:
    def item(at: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"type": "response_item", "timestamp": at, "payload": payload}

    records = [
        {"type": "session_meta", "timestamp": s.at(0), "payload": {"id": s.sid, "cwd": s.workspace}},
        {"type": "turn_context", "timestamp": s.at(0), "payload": {"model": s.model}},
    ]
    for turn in range(turns):
        prompt, reply = s.texts(turn)
        records.append(
            item(s.at(turn), {"type": "message", "role": "user", "content": [{"type": "input_text", "text": prompt}]})
        )
        records.append(
            item(
                s.at(turn, 30),
                {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": reply}]},
            )
        )
        if (tool := s.tool(turn)) is not None:
            assert tool[0] == "shell.execute", "a codex log can only run shell commands"
            call = {
                "type": "function_call",
                "name": "shell_command",
                "arguments": json.dumps(tool[1]),
                "call_id": f"c{turn}",
            }
            records.append(item(s.at(turn, 30), call))
        usage = {"input_tokens": 100 + turn, "output_tokens": 10 + turn}
        records.append(
            {
                "type": "event_msg",
                "timestamp": s.at(turn, 30),
                "payload": {"type": "token_count", "info": {"last_token_usage": usage}},
            }
        )
    return _jsonl(records)


def _capture(root: Path, job: Capture) -> str:
    """Write the job's log under ``root/<origin>/<device>`` and capture it; return its vault source name."""
    s = job.session
    path = root / job.origin / job.device / s.log_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_codex_log(s, job.turns) if s.harness == "codex_cli" else _claude_log(s, job.turns))
    vault = Vault(root / "vault", job.device)
    return capture_source(vault, HARNESSES[s.harness], path, host_facts=HostFacts(), force=True).source


def _insert_legacy_row(conn: sqlite3.Connection, s: Session) -> None:
    conv, ws, model = _ulid("conversation", s.n), _ulid("workspace", s.workspace), _ulid("model", s.model)
    conn.execute(
        "INSERT OR IGNORE INTO workspaces (id, path, discovered_at) VALUES (?, ?, ?)", (ws, s.workspace, s.at(0))
    )
    conn.execute("INSERT OR IGNORE INTO models (id, raw_name, name) VALUES (?, ?, ?)", (model, s.model, s.model))
    conn.execute(
        "INSERT INTO conversations (id, external_id, harness_id, workspace_id, started_at, ended_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (conv, s.external_id, _ulid("harness", s.harness), ws, s.at(0), s.at(1, 30)),
    )
    seq = 0

    def event(kind: str, turn: int, parent: str | None, at: str) -> str:
        nonlocal seq
        eid = _ulid("event", s.n, turn, kind)
        conn.execute(
            "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (eid, kind, conv, parent, f"{kind}-{turn}", at, seq),
        )
        seq += 1
        return eid

    def text(eid: str, body: str) -> None:
        conn.execute(
            "INSERT INTO event_content (id, event_id, block_index, block_type, content) VALUES (?, ?, 0, 'text', ?)",
            (_ulid("content", eid), eid, json.dumps({"text": body})),
        )

    for turn in range(2):
        prompt, reply = s.texts(turn)
        text(pid := event("prompt", turn, None, s.at(turn)), prompt)
        text(rid := event("response", turn, pid, s.at(turn, 30)), reply)
        conn.execute(
            "INSERT INTO event_response (event_id, model_id, input_tokens, output_tokens) VALUES (?, ?, ?, ?)",
            (rid, model, 100 + turn, 10 + turn),
        )
        if (tool := s.tool(turn)) is not None:
            conn.execute(
                "INSERT INTO event_tool_call (event_id, tool_id, input, status) VALUES (?, ?, ?, 'success')",
                (event("tool_call", turn, rid, s.at(turn, 30)), _ulid("tool", tool[0]), json.dumps(tool[1])),
            )
    if s.owner is not None:
        conn.execute(
            "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES (?, ?, ?)",
            (conv, s.owner, s.at(0)),
        )
    for tag in s.legacy_tags:
        conn.execute(
            "INSERT INTO tag_assignments (id, target_kind, target_id, tag_id, applied_at) "
            "VALUES (?, 'conversation', ?, ?, ?)",
            (_ulid("assignment", s.n, tag), conv, _ulid("tag", tag), s.at(0)),
        )


def _write_legacy(path: Path, rows: Sequence[Session]) -> None:
    """A legacy v16 siftd.db holding ``rows``, inserted in that order."""
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA synchronous = OFF")
        conn.executescript(f"BEGIN; {V16_SCHEMA.read_text(encoding='utf-8')} COMMIT;")
        conn.executemany(
            "INSERT INTO harnesses (id, name, source) VALUES (?, ?, ?)",
            [(_ulid("harness", name), name, h.info.source) for name, h in HARNESSES.items()],
        )
        conn.executemany(
            "INSERT INTO tools (id, name) VALUES (?, ?)", [(_ulid("tool", name), name) for name in CLAUDE_TOOLS]
        )
        conn.executemany(
            "INSERT INTO tags (id, name, created_at) VALUES (?, ?, '2026-01-01T00:00:00Z')",
            [(_ulid("tag", tag), tag) for tag in USER_TAGS],
        )
        for s in rows:
            _insert_legacy_row(conn, s)
        conn.commit()
    finally:
        conn.close()


@dataclass
class Built:
    root: Path
    sources: list[tuple[str, int, str]] = field(default_factory=list)  # (device, session n, vault source name)

    @property
    def index(self) -> Path:
        return self.root / "index.db"

    def source(self, device: str, n: int) -> str:
        return next(src for dev, k, src in self.sources if (dev, k) == (device, n))

    def rebuild(self) -> None:
        rebuild_index(
            index_path=self.index,
            vault_dir=self.root / "vault",
            annotations_dir=self.root / "annotations",
            legacy_db=self.root / "siftd.db",
            default_owner=VAULT_OWNER,
            build_atlas=False,
        )


def build(root: Path, corpus: Corpus, arrangement: Arrangement | None = None, extra: Sequence[Capture] = ()) -> Built:
    """Write ``corpus``'s durable inputs under ``root`` in ``arrangement``'s order (then ``extra`` captures), and
    rebuild the index from them."""
    order = arrangement or Arrangement.natural(corpus)
    captures = corpus.captures()
    built = Built(root)
    for job in [*(captures[i] for i in order.captures), *extra]:
        built.sources.append((job.device, job.session.n, _capture(root, job)))
    _write_legacy(root / "siftd.db", [corpus.legacy[i] for i in order.legacy])
    for i in order.taggings:
        t = corpus.taggings[i]
        target = corpus.sessions[t.target].ref
        append_annotation(
            root / "annotations", order.devices[i], target=target, tag=t.tag, state=t.state, by=t.by, at=t.at
        )
    built.rebuild()
    return built


@contextlib.contextmanager
def workdir() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="siftd_index_props_") as tmp:
        yield Path(tmp)


# --- Observing the index -----------------------------------------------------------------------------------


def listing(index: Path, **filters: Any) -> list[dict[str, Any]]:
    """Every listing row for ``filters``, with every optional field shown (``n=0`` lists without a limit)."""
    return list_conversations(index, n=0, visible=LIST_VISIBLE, **filters)["conversations"]


def ids(index: Path, **filters: Any) -> list[str]:
    return [row["id"] for row in listing(index, **filters)]


def hits(index: Path, q: str, *, n: int = EXHAUSTIVE, **filters: Any) -> list[dict[str, Any]]:
    return search_index(index, q, mode="fts", n=n, **filters)["results"]


def event_ids(detail: dict[str, Any]) -> list[str]:
    return [
        eid
        for turn in detail["conversation"]["turns"]
        for eid in (turn.get("prompt_id"), *turn.get("response_ids", ()), *turn.get("tool_call_ids", ()))
        if eid
    ]


def session_view(index: Path, sid: str, owner: str | None = None) -> dict[str, Any] | None:
    """What every per-session lookup returns for ``sid`` asked as ``owner``; None when the detail is not found."""
    detail = get_conversation_detail(
        index, sid, owner=owner, visible=DETAIL_VISIBLE, include_thinking=True, include_tool_content=True
    )
    if detail is None:
        return None
    return {
        "detail": detail,
        "files": get_conversation_files(index, sid, owner=owner),
        "related": get_related(index, sid, owner=owner),
        "events": {eid: get_event_detail(index, eid, owner=owner, neighbors=True) for eid in event_ids(detail)},
    }


def unlink(conversation: dict[str, Any], gone: set[str]) -> dict[str, Any]:
    """A listing row or conversation detail as it reads when the sessions in ``gone`` cannot be seen: its parent
    is not named, and its links keep their kind but lose the parent's id."""
    out = {k: v for k, v in conversation.items() if not (k == "parent_id" and v in gone)}
    if "links" in out:
        out["links"] = [
            {**link, "parent_id": None if link["parent_id"] in gone else link["parent_id"]} for link in out["links"]
        ]
    return out


def forget(view: dict[str, Any], gone: set[str]) -> dict[str, Any]:
    """A session view as it reads when the sessions in ``gone`` cannot be seen: unlinked from them and sharing no
    files with them, the two places a view names another session."""
    files = view["files"]
    return {
        **view,
        "detail": {"conversation": unlink(view["detail"]["conversation"], gone)},
        "files": {**files, "shared": [other for other in files["shared"] if other["id"] not in gone]},
    }


def observe(index: Path, probes: Iterable[str], *, owner: str | None = None) -> dict[str, Any]:
    """Everything the public query API reports about the index, keyed by part."""
    rows = listing(index, owner=owner)
    return {
        "listing": rows,
        "sessions": {row["id"]: session_view(index, row["id"], owner=owner) for row in rows},
        "tags": list_tags(index, owner=owner, visible=frozenset({"activity"}))["tags"],
        "workspaces": list_workspaces(index, owner=owner)["workspaces"],
        "stats": {k: v for k, v in get_stats(index, owner=owner).items() if k not in UNSTORED_STATS},
        "economy": get_stats_economy(index, owner=owner),
        "search": {q: hits(index, q, owner=owner) for q in probes},
    }


def assert_same(left: dict[str, Any], right: dict[str, Any]) -> None:
    """``left == right``, one part (and one session or query) at a time, so a failure names what differs."""
    assert left.keys() == right.keys()
    for part, value in left.items():
        if part in ("sessions", "search"):
            assert value.keys() == right[part].keys(), part
            for key in value:
                assert value[key] == right[part][key], f"{part}[{key!r}]"
        else:
            assert value == right[part], part


def carries(row: dict[str, Any], tag: str) -> bool:
    """The listing row has ``tag`` as a session or tool tag; a tag ending in ":" is a prefix."""
    tags = [*row["tags"], *row["tool_tags"]]
    return any(t.startswith(tag) for t in tags) if tag.endswith(":") else tag in tags


def instant(cut: str) -> datetime:
    """A date filter bound as an instant (a bound without a zone is UTC, as the index reads it)."""
    parsed = datetime.fromisoformat(cut)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


# --- Strategies --------------------------------------------------------------------------------------------


@st.composite
def _session(draw: st.DrawFn, n: int, home: str, owner: str | None, harness: str, parents: list[int]) -> Session:
    """Session ``n``; a claude_code one may be a sub-agent of one of ``parents`` (top-level claude_code sessions)."""
    in_vault = home != "legacy"
    legacy_copy = in_vault and draw(st.booleans())
    return Session(
        n=n,
        harness=harness,
        home=home,
        owner=draw(st.sampled_from((None, *LEGACY_OWNERS))) if legacy_copy else owner,
        workspace=draw(st.sampled_from(WORKSPACES)),
        day=draw(st.integers(1, 4)),
        hour=draw(st.integers(0, 23)),
        words=tuple(draw(st.lists(st.sampled_from(WORDS), min_size=1, max_size=3, unique=True))),
        model=draw(st.sampled_from(MODELS[harness])),
        command=draw(st.none() | st.sampled_from(COMMANDS)),
        reads=None if (in_vault and harness == "codex_cli") else draw(st.none() | st.sampled_from(FILES)),
        legacy_tags=tuple(draw(st.lists(st.sampled_from(USER_TAGS), max_size=2, unique=True)))
        if (legacy_copy or not in_vault)
        else (),
        mirror=in_vault and draw(st.booleans()),
        legacy_copy=legacy_copy,
        parent=draw(st.none() | st.sampled_from(parents)) if harness == "claude_code" and parents else None,
    )


@st.composite
def _taggings(draw: st.DrawFn, count: int) -> list[Tagging]:
    """Up to three tag edges (session, tag), each set or cleared one to three times: an edge's competing events
    are what the annotation fold decides between."""
    edges = draw(
        st.lists(st.tuples(st.integers(0, count - 1), st.sampled_from(ANNOTATED_TAGS)), max_size=3, unique=True)
    )
    events = st.tuples(
        st.sampled_from(("present", "absent")), st.integers(1, 4), st.integers(0, 1), st.sampled_from(LEGACY_OWNERS)
    )
    return [
        Tagging(target, tag, state, day, minute, by)
        for target, tag in edges
        for state, day, minute, by in draw(st.lists(events, min_size=1, max_size=3))
    ]


# Every corpus holds a session on each home device and a legacy row for each legacy owner; more are drawn.
_REQUIRED_HOMES = (("laptop", None), ("bench", None), ("legacy", "alice"), ("legacy", "bob"))
_HOMES = (*_REQUIRED_HOMES, ("legacy", None))


@st.composite
def corpora(draw: st.DrawFn) -> Corpus:
    """Four to seven sessions over both harnesses, both home devices and every owner, some of them sub-agents of
    another, with up to three contested tag edges."""
    homes = draw(st.permutations([*_REQUIRED_HOMES, *draw(st.lists(st.sampled_from(_HOMES), max_size=3))]))
    more = draw(st.lists(st.sampled_from(sorted(HARNESSES)), min_size=len(homes) - 2, max_size=len(homes) - 2))
    harnesses = draw(st.permutations([*sorted(HARNESSES), *more]))
    sessions: list[Session] = []
    for n, ((home, owner), harness) in enumerate(zip(homes, harnesses, strict=True)):
        parents = [s.n for s in sessions if s.harness == "claude_code" and s.parent is None]
        sessions.append(draw(_session(n, home, owner, harness, parents)))
    return Corpus(tuple(sessions), tuple(draw(_taggings(len(sessions)))))


@st.composite
def arrangements(draw: st.DrawFn, corpus: Corpus) -> Arrangement:
    count = len(corpus.taggings)
    return Arrangement(
        captures=tuple(draw(st.permutations(range(len(corpus.captures()))))),
        legacy=tuple(draw(st.permutations(range(len(corpus.legacy))))),
        taggings=tuple(draw(st.permutations(range(count)))),
        devices=tuple(draw(st.lists(st.sampled_from(ANNOTATION_DEVICES), min_size=count, max_size=count))),
    )


@st.composite
def rearranged(draw: st.DrawFn) -> tuple[Corpus, Arrangement, Arrangement]:
    """A corpus and two arrangements of it; the second is often the first reversed, which puts every pair of
    competing inputs that share a log the other way round."""
    corpus = draw(corpora())
    first = draw(arrangements(corpus))
    return corpus, first, draw(st.just(first.reversed()) | arrangements(corpus))


# A date bound in each form the filters accept, around the corpus's days (sessions start on the hour).
CUTS = st.builds(
    lambda form, day, hour, minute: form.format(day=day, hour=hour, minute=minute),
    form=st.sampled_from(
        (
            "2026-04-{day:02d}",
            "2026-04-{day:02d}T{hour:02d}:{minute:02d}",
            "2026-04-{day:02d}T{hour:02d}:{minute:02d}:00Z",
            "2026-04-{day:02d}T{hour:02d}:{minute:02d}:00+05:30",
        )
    ),
    day=st.integers(1, 5),
    hour=st.integers(0, 23),
    minute=st.sampled_from((0, 1, 30)),
)

FILTERS: dict[str, st.SearchStrategy[str]] = {
    "harness": st.sampled_from((*sorted(HARNESSES), "aider")),
    "tag": st.sampled_from(FILTER_TAGS),
    "workspace": st.sampled_from(("alpha", "beta", "gamma", "/work")),
    "model": st.sampled_from(("sonnet", "opus", "gpt-5", "codex")),
    "owner": st.sampled_from(OWNERS_ASKED),
    "since": CUTS,
    "before": CUTS,
}


@st.composite
def filters(draw: st.DrawFn, count: int) -> list[dict[str, str]]:
    """``count`` single-key filters, each on a different key."""
    keys = draw(st.lists(st.sampled_from(sorted(FILTERS)), min_size=count, max_size=count, unique=True))
    return [{key: draw(FILTERS[key])} for key in keys]


@st.composite
def search_cases(draw: st.DrawFn) -> tuple[Corpus, str, int, dict[str, str]]:
    """A corpus, a one- or two-term query over its words and tokens, a page size, and a filter."""
    corpus = draw(corpora())
    vocabulary = (*WORDS, *(s.token for s in corpus.sessions))
    q = " ".join(draw(st.lists(st.sampled_from(vocabulary), min_size=1, max_size=2, unique=True)))
    return corpus, q, draw(st.integers(1, 4)), draw(filters(1))[0]


@st.composite
def vault_picks(draw: st.DrawFn) -> tuple[Corpus, int]:
    """A corpus and the ordinal of one of its vault sessions."""
    corpus = draw(corpora())
    return corpus, draw(st.sampled_from([s.n for s in corpus.vault]))


@st.composite
def duplicate_cases(draw: st.DrawFn) -> tuple[Corpus, int, str]:
    """A corpus, one of its vault sessions, and where a second copy of it is presented."""
    corpus, n = draw(vault_picks())
    places = ["on another device", "from a moved file"]
    if not corpus.sessions[n].legacy_copy:
        places.append("as an ownerless, untagged legacy row")
    return corpus, n, draw(st.sampled_from(places))


@st.composite
def line_erasures(draw: st.DrawFn) -> tuple[Corpus, int, str, str]:
    """A corpus, one of its vault sessions (with no mirror, so its only other copy is one the property adds), the
    word one of its prompts or replies opens with (each opens with its own, so one line of its log holds it), and
    the device to erase that line on: the session's home or SPARE_DEVICE."""
    corpus, n = draw(vault_picks())
    s = replace(corpus.sessions[n], mirror=False)
    corpus = replace(corpus, sessions=tuple(s if o.n == n else o for o in corpus.sessions))
    word = draw(st.sampled_from([text.split()[0] for turn in (0, 1) for text in s.texts(turn)]))
    return corpus, n, word, draw(st.sampled_from((s.home, SPARE_DEVICE)))


_SIFTD_TABLES = (
    "workspaces",
    "sessions",
    "session_links",
    "session_aliases",
    "session_owners",
    "session_economy",
    "session_model_usage",
    "session_tools",
    "session_tool_tags",
    "session_attributes",
    "session_files",
    "turn_metrics",
    "events",
    "event_content",
    "session_tags",
)
# Small and large cache counts whose per-session costs (3.75/1M write, 0.3/1M read) span magnitudes and land on
# half-microdollar boundaries when summed across five sessions.
_SMALL_CACHE_WRITE = (1, 3, 5, 7, 9)
_LARGE_CACHE_WRITE = (10000, 20000, 50000, 100000, 200000)
_SMALL_CACHE_READ = (5, 10, 15, 20, 25)
_LARGE_CACHE_READ = (50000, 100000, 200000, 500000)


@st.composite
def row_order_cases(draw: st.DrawFn) -> tuple[Corpus, int]:
    """A corpus enriched with duplicate ``external_id``s and varied priced cache counts, plus a shuffle seed."""
    corpus = draw(corpora())
    base = len(corpus.sessions)
    # Add 5 claude_code vault sessions sharing one priced model across small and large cache counts, two sharing one
    # content sessionId (so two distinct sessions share ``external_id``).
    writes = draw(
        st.permutations(
            [
                *(draw(st.sampled_from(_SMALL_CACHE_WRITE)) for _ in range(3)),
                *(draw(st.sampled_from(_LARGE_CACHE_WRITE)) for _ in range(2)),
            ]
        )
    )
    reads = draw(
        st.permutations(
            [
                *(draw(st.sampled_from(_SMALL_CACHE_READ)) for _ in range(3)),
                *(draw(st.sampled_from(_LARGE_CACHE_READ)) for _ in range(2)),
            ]
        )
    )
    extra = [
        Session(
            n=base + i,
            harness="claude_code",
            home=HOME_DEVICES[i % 2],
            owner=None,
            workspace=WORKSPACES[i % len(WORKSPACES)],
            day=draw(st.integers(1, 4)),
            hour=draw(st.integers(0, 23)),
            words=(WORDS[i % len(WORDS)],),
            model=MODELS["claude_code"][0],
            command=None,
            reads=None,
            legacy_tags=(),
            mirror=False,
            legacy_copy=False,
            content_sid="shared-ext" if i < 2 else None,
            cache_read=reads[i],
            cache_write=writes[i],
        )
        for i in range(5)
    ]
    enriched = replace(corpus, sessions=(*corpus.sessions, *extra))
    return enriched, draw(st.integers(0, 2**31 - 1))


def _shuffle_index(src: Path, dst: Path, seed: int) -> None:
    """Copy ``src`` to ``dst`` and rewrite every siftd table in a shuffled physical row order."""
    shutil.copy2(src, dst)
    rng = random.Random(seed)
    conn = sqlite3.connect(dst)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        for table in _SIFTD_TABLES:
            cols = [str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")]
            col_list = ", ".join(cols)
            rows = conn.execute(f"SELECT {col_list} FROM {table}").fetchall()
            if len(rows) > 1:
                rng.shuffle(rows)
                conn.execute(f"DELETE FROM {table}")
                placeholders = ", ".join("?" for _ in cols)
                conn.executemany(f"INSERT INTO {table} ({col_list}) VALUES ({placeholders})", rows)
        conn.commit()
        conn.execute("PRAGMA foreign_keys = ON")
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


# --- Properties --------------------------------------------------------------------------------------------


@settings(max_examples=10, deadline=None)
@given(case=rearranged())
def test_order_independence(case: tuple[Corpus, Arrangement, Arrangement]) -> None:
    """Writing the same durable inputs in another order (vault captures, legacy rows, annotation events, and which
    device log each event lands in) builds the same observable index."""
    corpus, first, second = case
    edges = Counter((t.target, t.tag) for t in corpus.taggings)
    event("an annotation edge has competing events" if any(c > 1 for c in edges.values()) else "no competing events")
    with workdir() as root:
        left = observe(build(root / "first", corpus, first).index, corpus.probes())
        right = observe(build(root / "second", corpus, second).index, corpus.probes())
    assert_same(left, right)


@settings(max_examples=15, deadline=None)
@given(corpus=corpora(), cuts=st.lists(CUTS, min_size=2, max_size=2))
def test_date_partition(corpus: Corpus, cuts: list[str]) -> None:
    """For any instant d, ``since=d`` and ``before=d`` split the listing in two: newest first, nothing in both,
    nothing in neither, and every tag's counts split the same way. A later d only moves sessions to ``before``."""
    with workdir() as root:
        index = build(root, corpus).index
        everything = ids(index)
        whole = {t["name"]: t for t in list_tags(index)["tags"]}
        for cut in cuts:
            since, before = ids(index, since=cut), ids(index, before=cut)
            event("the cut splits the corpus" if since and before else "the cut leaves one side empty")
            assert since + before == everything
            halves = [{t["name"]: t for t in list_tags(index, **{bound: cut})["tags"]} for bound in ("since", "before")]
            assert set(whole) == set(halves[0]) | set(halves[1])
            for name, tag in whole.items():
                for count in ("conversation_count", "tool_call_count"):
                    assert tag[count] == sum(half[name][count] for half in halves if name in half), (name, count)
        early, late = sorted(cuts, key=instant)
        assert set(ids(index, since=late)) <= set(ids(index, since=early))
        assert set(ids(index, before=early)) <= set(ids(index, before=late))


@settings(max_examples=15, deadline=None)
@given(corpus=corpora(), pair=filters(2))
def test_filter_partition(corpus: Corpus, pair: list[dict[str, str]]) -> None:
    """Each harness value's sessions partition the listing; a tag filter keeps exactly the rows carrying the tag;
    two filters together keep the intersection of each alone, in listing order."""
    with workdir() as root:
        index = build(root, corpus).index
        rows = listing(index)
        everything = [row["id"] for row in rows]
        by_harness = {h: ids(index, harness=h) for h in {row["harness"] for row in rows}}
        assert sorted(i for members in by_harness.values() for i in members) == sorted(everything)
        for harness, members in by_harness.items():
            assert members == [row["id"] for row in rows if row["harness"] == harness]
        for tag in FILTER_TAGS:
            assert ids(index, tag=tag) == [row["id"] for row in rows if carries(row, tag)], tag

        first, second = pair
        one, other, both = ids(index, **first), ids(index, **second), ids(index, **first, **second)
        event("the filters overlap" if both else "the filters are disjoint")
        assert both == [i for i in one if i in set(other)]
        projected = list_conversations(index, n=0, fields=frozenset({"id"}), **first, **second)["conversations"]
        assert [row["id"] for row in projected] == both


def _assert_hidden(index: Path, s: Session, owner: str) -> None:
    """Every lookup of a session ``owner`` does not own answers not-found."""
    for key in s.lookup_keys:
        assert resolve_session_id(index, key, owner=owner) is None, key
        assert get_conversation_detail(index, key, owner=owner) is None, key
        assert get_conversation_files(index, key, owner=owner) is None, key
        assert get_related(index, key, owner=owner) is None, key
    view = session_view(index, s.id)
    assert view is not None
    for eid in view["events"]:
        assert get_event_detail(index, eid, owner=owner) is None, eid


def _assert_aggregates_scoped(index: Path, owner: str, mine: list[dict[str, Any]]) -> None:
    """Stats, tags, workspaces and economy asked as ``owner`` describe exactly the rows ``owner`` owns."""
    tags = {t for row in mine for t in row["tags"]}
    tool_tags = {t for row in mine for t in row["tool_tags"]}
    stats = get_stats(index, owner=owner)
    assert stats["counts"]["conversations"] == len(mine)
    assert {h["name"] for h in stats["harness_counts"]} == {row["harness"] for row in mine}
    assert {w["path"] for w in stats["top_workspaces"]} == {row["workspace"] for row in mine}
    assert {t["name"] for t in stats["top_tags"]} <= tags
    listed = {t["name"]: t for t in list_tags(index, owner=owner)["tags"]}
    assert set(listed) == tags | tool_tags
    for name, tag in listed.items():
        assert tag["conversation_count"] == sum(name in row["tags"] for row in mine), name
    per_workspace = Counter(row["workspace"] for row in mine)
    assert {w["path"]: w["conversations"] for w in list_workspaces(index, owner=owner)["workspaces"]} == per_workspace
    for path in WORKSPACES:
        detail = get_workspace_detail(index, workspace_id(path), owner=owner)
        assert (detail["sessions"] if detail is not None else 0) == per_workspace[path], path
    economy = get_stats_economy(index, owner=owner)
    assert economy["conversations"] == len(mine)
    assert {t["tag"] for t in economy["tool_tags"]} == tool_tags


def _everything_seen(index: Path, owner: str, mine: list[str], q: str) -> str:
    """Every answer the index gives ``owner`` about the whole index and about ``owner``'s own sessions, as text."""
    return json.dumps(
        [
            listing(index, owner=owner),
            [session_view(index, sid, owner=owner) for sid in mine],
            list_tags(index, owner=owner, visible=frozenset({"activity"})),
            list_workspaces(index, owner=owner),
            [get_workspace_detail(index, workspace_id(path), owner=owner) for path in WORKSPACES],
            get_stats(index, owner=owner),
            get_stats_economy(index, owner=owner),
            hits(index, q, owner=owner),
        ]
    )


@settings(max_examples=12, deadline=None)
@given(corpus=corpora(), q=st.sampled_from(WORDS))
def test_owner_scoping(corpus: Corpus, q: str) -> None:
    """Asked as an owner, the index lists exactly that owner's sessions, finds none of anyone else's by any key,
    answers an owned session's lookups as the unscoped index does less what names a hidden session, aggregates
    over the owned rows alone, and never names a hidden session or quotes its text."""
    with workdir() as root:
        index = build(root, corpus).index
        rows = {row["id"]: row for row in listing(index)}
        for owner in OWNERS_ASKED:
            mine = ids(index, owner=owner)
            hidden = set(rows) - set(mine)
            assert mine == [i for i in rows if i in {s.id for s in corpus.sessions if s.expected_owner == owner}]
            assert listing(index, owner=owner) == [unlink(rows[i], hidden) for i in mine]
            assert all(rows[i]["owner"] == owner for i in mine)
            for s in corpus.sessions:
                if s.id in hidden:
                    _assert_hidden(index, s, owner)
                else:
                    unscoped = session_view(index, s.id)
                    assert unscoped is not None
                    assert session_view(index, s.id, owner=owner) == forget(unscoped, hidden), s.id
            _assert_aggregates_scoped(index, owner, [rows[i] for i in mine])
            found = [h["conversation_id"] for h in hits(index, q, owner=owner)]
            assert found == [h["conversation_id"] for h in hits(index, q) if h["conversation_id"] in mine]
            assert ids(index, search=q, owner=owner) == [i for i in ids(index, search=q) if i in mine]

            seen = _everything_seen(index, owner, mine, q)
            for s in corpus.sessions:
                if s.id in hidden:
                    assert s.id not in seen and s.token not in seen, (owner, s.n)
            if {rows[i].get("parent_id") for i in mine} & hidden:
                event("an owned sub-agent's parent is hidden")
            shared = {other["id"] for i in mine for other in get_conversation_files(index, i)["shared"]}
            if shared & hidden:
                event("an owned session shares a file with a hidden one")


@settings(max_examples=15, deadline=None)
@given(case=search_cases())
def test_search_consistency(case: tuple[Corpus, str, int, dict[str, str]]) -> None:
    """A smaller page is a prefix of a larger one; a filter keeps exactly the hits inside its scope, in order; and
    search and the listing's search agree on which conversations a query matches.

    Narrowed from "search finds only what the listing's search lists": the listing matches every term (ftsvec
    ``matches``, strict AND), while search falls back to any term when fewer than ten conversations in the whole
    index hold them all (ftsvec ``search``, documented there). So a one-term query finds the same set both ways,
    and a longer one finds at least every conversation holding all its terms and only ones holding some.
    """
    corpus, q, k, flt = case
    with workdir() as root:
        index = build(root, corpus).index
        assert hits(index, q, n=k) == hits(index, q, n=2 * k)[:k]
        every = hits(index, q)
        event("the query finds something" if every else "the query finds nothing")
        scope = set(ids(index, **flt))
        assert hits(index, q, **flt) == [h for h in every if h["conversation_id"] in scope]

        found, terms = {h["conversation_id"] for h in every}, q.split()
        if len(terms) == 1:
            assert found == set(ids(index, search=q))
        else:
            assert set(ids(index, search=q)) <= found <= {i for t in terms for i in ids(index, search=t)}


@settings(max_examples=12, deadline=None)
@given(case=vault_picks())
def test_erasure(case: tuple[Corpus, int]) -> None:
    """Erasing one session's source from the vault and rebuilding removes it from every listing, lookup and search
    (its token appears nowhere), and leaves every other session reading exactly as before."""
    corpus, n = case
    victim = corpus.sessions[n]
    with workdir() as root:
        built = build(root, corpus)
        before = observe(built.index, corpus.probes())
        assert victim.id in before["sessions"]
        vault = Vault(root / "vault", victim.home)
        erase_source(vault, Address(victim.home, built.source(victim.home, n)), reason="property: erase", gc=True)
        built.rebuild()
        after = observe(built.index, corpus.probes())

        reported = json.dumps([after["listing"], after["sessions"], after["tags"], list(after["search"].values())])
        assert victim.id not in reported and victim.token not in reported
        assert ids(built.index, search=victim.token) == []
        for key in victim.lookup_keys:
            assert get_conversation_detail(built.index, key) is None, key
        for eid in before["sessions"][victim.id]["events"]:
            assert get_event_detail(built.index, eid) is None, eid
        gone = {victim.id}
        assert after["listing"] == [unlink(row, gone) for row in before["listing"] if row["id"] != victim.id]
        assert after["sessions"] == {i: forget(v, gone) for i, v in before["sessions"].items() if i != victim.id}


@pytest.mark.xfail(
    strict=True, reason="a line erased on one device stays indexed: the rebuild keeps another device's unerased copy"
)
# While it is xfail every run fails, and Hypothesis's explain phase would spend a minute on it; restore it with the fix.
@settings(max_examples=10, deadline=None, phases=tuple(p for p in Phase if p is not Phase.explain))
@given(case=line_erasures())
def test_line_erasure_covers_copies(case: tuple[Corpus, int, str, str]) -> None:
    """Erasing on one device the line of a vault session's log that holds a word, while another device holds a full
    copy of the session, and rebuilding, reads exactly as erasing it with no other copy: the word finds the session
    in no search, its listing row and detail no longer quote it, and every other session reads as before."""
    corpus, n, word, device = case
    s = corpus.sessions[n]
    event("erased on the session's home device" if device == s.home else "erased on the copy's device")
    probes = (*corpus.probes(), word)
    with workdir() as root:
        alone = build(root / "alone", corpus)
        copied = build(root / "copied", corpus, extra=[Capture(SPARE_DEVICE, s, 2)])
        before = observe(alone.index, probes)
        for built, on in ((alone, s.home), (copied, device)):
            vault = Vault(built.root / "vault", on)
            (line,) = [ln.address for ln in vault.lines(Address(on, built.source(on, n))) if word.encode() in ln.data]
            erase_source(vault, line, reason="property: erase a line")
            built.rebuild()
        after = observe(alone.index, probes)

        assert s.id in {h["conversation_id"] for h in before["search"][word]}
        assert s.id not in {h["conversation_id"] for h in after["search"][word]}
        assert s.id not in ids(alone.index, search=word)
        row = next(row for row in after["listing"] if row["id"] == s.id)
        assert f"{word} " not in json.dumps([row, after["sessions"][s.id]["detail"], after["sessions"][s.id]["events"]])
        rest = [(r, after["sessions"][r["id"]]["detail"]) for r in after["listing"] if r["id"] != s.id]
        assert rest == [(r, before["sessions"][r["id"]]["detail"]) for r in before["listing"] if r["id"] != s.id]

        with_copy = observe(copied.index, probes)
        found = {h["conversation_id"] for h in with_copy["search"][word]}
        assert s.id not in found, "the erased line's text is still found through the other device's copy"
        assert_same(with_copy, after)


@settings(max_examples=12, deadline=None)
@given(case=duplicate_cases())
def test_duplicate_idempotence(case: tuple[Corpus, int, str]) -> None:
    """Presenting a vault session a second time (its log captured again on another device or from a moved file on
    its own, or a legacy row for it that names no owner or tag) indexes one session that reads exactly as with one
    copy.

    A legacy row that names an owner or a tag is not a mere copy: those are durable facts only legacy holds.
    """
    corpus, n, where = case
    s = corpus.sessions[n]
    with workdir() as root:
        once = build(root / "once", corpus)
        if where == "as an ownerless, untagged legacy row":
            row = replace(s, legacy_copy=True, owner=None, legacy_tags=())
            twice = build(
                root / "twice", replace(corpus, sessions=tuple(row if o.n == n else o for o in corpus.sessions))
            )
            alias = _ulid("conversation", n)
            assert (resolve_session_id(once.index, alias), resolve_session_id(twice.index, alias)) == (None, s.id)
        else:
            copy = (
                Capture(SPARE_DEVICE, s, 2) if where == "on another device" else Capture(s.home, s, 2, origin="moved")
            )
            twice = build(root / "twice", corpus, extra=[copy])
            vaults = [Vault(b.root / "vault", "reader") for b in (once, twice)]
            counted = [len(list_primary_sources(vault, HARNESSES[s.harness])) for vault in vaults]
            assert counted[1] == counted[0] + 1, "the second copy is its own vault source"
        assert_same(observe(once.index, corpus.probes()), observe(twice.index, corpus.probes()))


@settings(max_examples=8, deadline=None)
@given(corpus=corpora())
def test_rebuild_is_idempotent(corpus: Corpus) -> None:
    """Rebuilding over an existing index from unchanged inputs leaves it reading exactly the same.

    NukeIndexMachine (tests/test_index_oracle.py) proves delete-then-rebuild over legacy rows fed through a patched
    reader; this covers rebuild in place over vault captures on several devices and a real v16 siftd.db.
    """
    with workdir() as root:
        built = build(root, corpus)
        first = observe(built.index, corpus.probes())
        built.rebuild()
        assert_same(first, observe(built.index, corpus.probes()))


@settings(max_examples=15, deadline=None)
@given(case=row_order_cases())
def test_row_order_independence(case: tuple[Corpus, int]) -> None:
    """Physically rewriting every siftd table of a built index in a shuffled insertion order leaves every public
    read-API answer unchanged."""
    corpus, seed = case
    probes = corpus.probes()
    with workdir() as root:
        original = build(root / "orig", corpus).index
        shuffled = root / "shuffled.db"
        _shuffle_index(original, shuffled, seed)

        assert_same(observe(original, probes), observe(shuffled, probes))
        conn = sqlite3.connect(original)
        try:
            ext_ids = [
                str(r[0]) for r in conn.execute("SELECT DISTINCT external_id FROM sessions ORDER BY external_id")
            ]
            models = [str(r[0]) for r in conn.execute("SELECT DISTINCT model FROM session_model_usage ORDER BY model")]
        finally:
            conn.close()
        lookup_keys = sorted({*(k for s in corpus.sessions for k in s.lookup_keys), *ext_ids})
        for owner in (None, *OWNERS_ASKED):
            if owner is not None:
                assert_same(observe(original, probes, owner=owner), observe(shuffled, probes, owner=owner))
            for key in lookup_keys:
                assert resolve_session_id(original, key, owner=owner) == resolve_session_id(
                    shuffled, key, owner=owner
                ), (owner, key)
            for path in WORKSPACES:
                wid = workspace_id(path)
                assert get_workspace_detail(original, wid, owner=owner) == get_workspace_detail(
                    shuffled, wid, owner=owner
                ), (owner, path)
            for model in models:
                assert get_stats_economy(original, owner=owner, model=model) == get_stats_economy(
                    shuffled, owner=owner, model=model
                ), (owner, model)


@st.composite
def incremental_cases(draw: st.DrawFn) -> tuple[Corpus, Session, Session, int, int, int, str]:
    """A corpus plus a session to grow (1->2 turns), a brand-new session to add, indices for line erasure,
    whole erasure, and multi-device peer copies, and the word to line-erase."""
    corpus = draw(corpora())
    base = len(corpus.sessions)
    # One vault session that starts at 1 turn and grows to 2 turns (running a siftd command in turn 1 so it
    # gains the derived ``siftd:derivative`` tag on growth).
    grow_harness = draw(st.sampled_from(sorted(HARNESSES)))
    grow_s = Session(
        n=base,
        harness=grow_harness,
        home=draw(st.sampled_from(HOME_DEVICES)),
        owner=None,
        workspace=draw(st.sampled_from(WORKSPACES)),
        day=draw(st.integers(1, 4)),
        hour=draw(st.integers(0, 23)),
        words=tuple(draw(st.lists(st.sampled_from(WORDS), min_size=1, max_size=2, unique=True))),
        model=draw(st.sampled_from(MODELS[grow_harness])),
        command="siftd search sqlite",
        reads=None if grow_harness == "codex_cli" else draw(st.none() | st.sampled_from(FILES)),
        legacy_tags=(),
        mirror=False,
        legacy_copy=False,
    )
    # One brand-new vault session added incrementally (may be a sub-agent of an existing claude_code session).
    new_harness = draw(st.sampled_from(sorted(HARNESSES)))
    cc_parents = [s.n for s in corpus.sessions if s.harness == "claude_code" and s.parent is None]
    new_s = Session(
        n=base + 1,
        harness=new_harness,
        home=draw(st.sampled_from(HOME_DEVICES)),
        owner=None,
        workspace=draw(st.sampled_from(WORKSPACES)),
        day=draw(st.integers(1, 4)),
        hour=draw(st.integers(0, 23)),
        words=tuple(draw(st.lists(st.sampled_from(WORDS), min_size=1, max_size=2, unique=True))),
        model=draw(st.sampled_from(MODELS[new_harness])),
        command=draw(st.none() | st.sampled_from(COMMANDS)),
        reads=None if new_harness == "codex_cli" else draw(st.none() | st.sampled_from(FILES)),
        legacy_tags=(),
        mirror=False,
        legacy_copy=False,
        parent=draw(st.none() | st.sampled_from(cc_parents)) if new_harness == "claude_code" and cc_parents else None,
    )
    vault_ns = [s.n for s in corpus.vault]
    line_n = draw(st.sampled_from(vault_ns))
    whole_n = draw(st.sampled_from([n for n in vault_ns if n != line_n] or vault_ns))
    peer_n = draw(st.sampled_from(vault_ns))
    line_s = corpus.sessions[line_n]
    word = draw(st.sampled_from([text.split()[0] for turn in (0, 1) for text in line_s.texts(turn)]))
    return corpus, grow_s, new_s, line_n, whole_n, peer_n, word


@settings(max_examples=10, deadline=None)
@given(case=incremental_cases())
def test_incremental_equals_full(case: tuple[Corpus, Session, Session, int, int, int, str]) -> None:
    """Bringing an index up to date step by step via ``update_index`` gives the exact observable index a full
    ``rebuild_index`` of the same durable state gives across: (a) a new session, (b) a grown session, (c) line and
    whole erasure, (d) losing and winning peer copies from other devices, (e) annotations added and removed (including
    derived-tag suppression and legacy-tag overrides), and (f) global invalidation fallback (pricing, schema version,
    and fold version)."""
    corpus, grow_s, new_s, line_n, whole_n, peer_n, word = case
    probes = (*corpus.probes(), grow_s.token, new_s.token, word)

    with workdir() as root, pytest.MonkeyPatch.context() as mp:
        xdg_cfg = root / "xdg_config"
        mp.setenv("XDG_CONFIG_HOME", str(xdg_cfg))

        # Seed initial durable state (corpus + 1-turn grow_s) and build the initial index.
        built = build(root, corpus, extra=[Capture(grow_s.home, grow_s, 1)])
        inc_path = built.index
        oracle_path = root / "oracle.db"

        real_swap = idx_builder.finalize_and_swap_index
        swap_count = 0

        def _counting_swap(*args: Any, **kwargs: Any) -> Any:
            nonlocal swap_count
            swap_count += 1
            return real_swap(*args, **kwargs)

        def _step(*, expect_swap: bool) -> None:
            nonlocal swap_count
            swap_count = 0
            with pytest.MonkeyPatch.context() as spy_mp:
                spy_mp.setattr(idx_builder, "finalize_and_swap_index", _counting_swap)
                update_index(
                    index_path=inc_path,
                    vault_dir=root / "vault",
                    annotations_dir=root / "annotations",
                    legacy_db=root / "siftd.db",
                    default_owner=VAULT_OWNER,
                    build_atlas=False,
                )
            assert (swap_count == 1) if expect_swap else (swap_count == 0)
            rebuild_index(
                index_path=oracle_path,
                vault_dir=root / "vault",
                annotations_dir=root / "annotations",
                legacy_db=root / "siftd.db",
                default_owner=VAULT_OWNER,
                build_atlas=False,
            )
            assert_same(observe(inc_path, probes), observe(oracle_path, probes))

        # (a) Brand-new session arrives in vault (incl. optional sub-agent lineage).
        _capture(root, Capture(new_s.home, new_s, 2))
        _step(expect_swap=False)

        # (b) Existing 1-turn session grows to 2 turns (gaining turn-1 events and derived siftd:derivative).
        _capture(root, Capture(grow_s.home, grow_s, 2))
        _step(expect_swap=False)

        # (d) Copies arriving from other devices: losing (1-turn) copy then winning/tying (2-turn) copy.
        peer_s = corpus.sessions[peer_n]
        _capture(root, Capture(SPARE_DEVICE, peer_s, 1))
        _step(expect_swap=False)
        _capture(root, Capture("zzpeer", peer_s, 2))
        _step(expect_swap=False)

        # (c) Erasure: single line erased on one vault session, then whole source erased on another.
        line_s = corpus.sessions[line_n]
        line_vault = Vault(root / "vault", line_s.home)
        line_matches = [
            ln.address
            for ln in line_vault.lines(Address(line_s.home, built.source(line_s.home, line_n)))
            if word.encode() in ln.data
        ]
        if line_matches:
            erase_source(line_vault, line_matches[0], reason="property: incremental line erase")
            _step(expect_swap=False)

        whole_s = corpus.sessions[whole_n]
        whole_vault = Vault(root / "vault", whole_s.home)
        erase_source(
            whole_vault,
            Address(whole_s.home, built.source(whole_s.home, whole_n)),
            reason="property: incremental whole erase",
            gc=True,
        )
        _step(expect_swap=False)

        # (e) Annotations added and removed (incl. siftd:derivative suppression and legacy-tag override).
        append_annotation(
            root / "annotations",
            "laptop",
            target=grow_s.ref,
            tag="bug",
            state="present",
            by="alice",
            at="2026-04-10T12:00:00.000000Z",
        )
        _step(expect_swap=False)

        append_annotation(
            root / "annotations",
            "bench",
            target=grow_s.ref,
            tag="bug",
            state="absent",
            by="bob",
            at="2026-04-11T12:00:00.000000Z",
        )
        append_annotation(
            root / "annotations",
            "bench",
            target=grow_s.ref,
            tag="siftd:derivative",
            state="absent",
            by="bob",
            at="2026-04-11T12:00:00.000000Z",
        )
        for s in corpus.legacy:
            if s.n != whole_n and s.legacy_tags:
                append_annotation(
                    root / "annotations",
                    "laptop",
                    target=s.ref,
                    tag=s.legacy_tags[0],
                    state="absent",
                    by="alice",
                    at="2026-04-11T12:00:00.000000Z",
                )
                break
        _step(expect_swap=False)

        # No-op incremental update (nothing changed since last update).
        _step(expect_swap=False)

        # Verify owner-scoped views match too after all incremental steps.
        for owner in OWNERS_ASKED:
            assert_same(observe(inc_path, probes, owner=owner), observe(oracle_path, probes, owner=owner))

        # (f) Global invalidation fallback: pricing table override, schema version bump, fold version bump.
        pricing_file = xdg_cfg / "siftd" / "pricing.toml"
        pricing_file.parent.mkdir(parents=True, exist_ok=True)
        pricing_file.write_text(
            '[[price]]\nmodel = "claude-sonnet-4-5-20250929"\nprovider = "anthropic"\n'
            "input_per_mtok = 99.0\noutput_per_mtok = 199.0\n"
            '[[price]]\nmodel = "gpt-5"\nprovider = "openai"\n'
            "input_per_mtok = 88.0\noutput_per_mtok = 188.0\n",
            encoding="utf-8",
        )
        _step(expect_swap=True)

        with pytest.MonkeyPatch.context() as ver_mp:
            ver_mp.setattr(idx_schema, "INDEX_SCHEMA_VERSION", idx_schema.INDEX_SCHEMA_VERSION + 1)
            _step(expect_swap=True)

        with pytest.MonkeyPatch.context() as fold_mp:
            fold_mp.setattr(idx_builder, "FOLD_VERSION", idx_builder.FOLD_VERSION + 1)
            _step(expect_swap=True)
