"""Metamorphic properties of the disposable index: how the results of two related builds must relate.

The index's other oracle is the old implementation (tests/verify/test_gate1_differential.py), and it leaves at
cutover. A relation here never says what a query should return, only how two answers must agree, so no property
can be passed by hard-coding an answer.

Every property draws a small durable corpus (``corpora``): sessions in two harnesses, some sub-agents of another,
captured into a rawcask vault on two devices (some with an older, shorter copy on the other device), or rows of a
legacy v16 ``siftd.db`` that name owners and user tags (some vault sessions have a legacy row too), plus
annotation events in per-device logs. Or it draws a server's (``pools``): what several people pushed, who hold copies
of the same few sessions under the same device names and folders, and an old database that says whose each row is.
``build`` writes a corpus through the public capture and annotation APIs (the legacy rows through plain SQL against
the v16 schema fixture), rebuilds the index, and everything is read back through ``siftd.index.query``.

R. RELATIONS in tests/architecture/test_test_shape.py names the relation each property here holds.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import random
import re
import shutil
import sqlite3
import tempfile
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from unittest.mock import patch

import numpy as np
import pytest
from harnesslog.decoders import claude_code, codex_cli, pi_agent
from hypothesis import event, example, given, settings, target
from hypothesis import strategies as st
from rawcask import Address, Reader, Vault
from rawcask.address import disk_name
from verify.helpers import (
    DAMAGES,
    LOG_DAMAGES,
    SAID,
    DeterministicHashEmbedder,
    damage_account,
    damage_store,
    vault_clock,
)

from siftd.annotations import AnnotationEvent, append_annotation, append_annotations, read_annotations
from siftd.capture import HostFacts, capture_source, erase_source, scan_vault_sources, spread_erasures
from siftd.capture.exchange import ANNOTATIONS, ERASURES, Chosen, Store, log_of, pull, push, source_of
from siftd.capture.vault import conversation_named, primary_of
from siftd.ids import (
    OLD_KINDS,
    OLD_MORE,
    OLD_NAMES,
    OLD_ROWS,
    account_folder,
    folder_ref,
    imported_source,
    project_ref,
    repository_ref,
    session_id,
    session_ref,
    workspace_id,
)
from siftd.index import RebuildResult, rebuild_index, resolve_session_id, update_index
from siftd.index.projects import KNOWN, Placed, Said
from siftd.index.query import (
    AmbiguousPrefixError,
    UnreadLog,
    captured_logs,
    get_conversation_detail,
    get_conversation_files,
    get_event_detail,
    get_index_state,
    get_related,
    get_stats,
    get_stats_economy,
    get_workspace_detail,
    list_conversations,
    list_tags,
    list_workspaces,
    search_index,
)
from siftd.index.tagmut import apply_tag_mutation
from siftd.index.tags import TagFilter
from siftd.legacy.rows import open_old_database
from siftd.paths import account_dirs, pricing_override_file
from siftd.surface.backup import BackupResult, back_up
from siftd.surface.importing import OldImport, import_old_database
from siftd.surface.ops import CallContext, update_index_of
from siftd.surface.remote import Remote
from siftd.surface.sync import Astray, choose, own_store, push_to

# --- Vocabulary --------------------------------------------------------------------------------------------

HARNESSES = {"claude_code": claude_code.HARNESS, "codex_cli": codex_cli.HARNESS}
HOME_DEVICES = ("laptop", "bench")  # a vault session is captured on one; its mirror on the other
SPARE_DEVICE = "homelab"  # where duplicate_idempotence presents a second copy
ANNOTATION_DEVICES = (*HOME_DEVICES, SPARE_DEVICE)
PEOPLE = ("alice", "Bob B")  # who have an account on a server
OLD_PERSON = "zoë"  # whom only the old database knows
SERVER = "hub"  # the device name a server writes under
STRANGER = "mallory"  # owns nothing
# The last is a worktree of the first: two folders, one project.
WORKSPACES = ("/work/alpha", "/work/beta", "/work/gamma", "/work/alpha/.claude/worktrees/w1")
# Read and edited from any workspace, so sessions share them; one stands on two machines, one's name ends another's.
FILES = ("/work/alpha/notes.md", "/Users/ada/Alpha/notes.md", "/work/alpha/old_notes.md", "/work/beta/notes.md.bak")
# What a person writes for a file: names, folders before them, whole paths, folders, stars, and near misses.
FILE_NAMES = (
    *("notes.md", "NOTES.md", "alpha/notes.md", "/work/alpha/notes.md", "work/alpha/old_notes.md"),
    *("alpha/", "work/", "/Users/", "pha/", "notes/", "*.md", "alpha/*notes.md", "work/*.md", "*"),
    *("otes.md", "pha/notes.md", "old-notes.md", "no_es.md", "%", "work/notes.md", "alpha"),
)
WORDS = ("sqlite", "atlas", "vectors", "pricing", "lineage")
# shell:test, shell:vcs, shell:file, and the derived siftd:derivative tag
ODD = ("odd-state", "odd-turn")  # types of records that no release of harnesslog knows
COMMANDS = ("pytest -q", "git status", "ls -la", "siftd search sqlite")
MODELS = {
    "claude_code": ("claude-sonnet-4-5-20250929", "claude-opus-4-1-20250805"),
    "codex_cli": ("gpt-5", "gpt-5-codex"),
}
CLAUDE_TOOLS = {"file.read": "Read", "file.edit": "Edit", "shell.execute": "Bash"}
USER_TAGS = ("bug", "perf", "ship")
OLD_TAGS = (*USER_TAGS, "siftd:derivative")  # the last one 0.17 put on by itself
# An absent edge on a derived tag suppresses it; a person may name a tag as a command's tag is named.
ANNOTATED_TAGS = (*USER_TAGS, "siftd:derivative", "shell:test")
FILTER_TAGS = (*ANNOTATED_TAGS, "shell:vcs", "shell:")  # "shell:" is a prefix: every shell tag
V16_SCHEMA = Path(__file__).parent / "fixtures" / "schemas" / "v16.sql"
# Of the ways to damage a store: what a backup takes in as it is, for it does not read what a log says. Of a log that
# lacks a chunk it takes in the rest, and says so.
WITHOUT_A_CHUNK = ("chunk", "altered chunk")
TAKEN_AS_IT_IS = ("facts", "log", "no time", "old rows", "wrong shape", "strange harness", *WITHOUT_A_CHUNK)
REFUSED_BY_A_BACKUP = tuple(how for how in DAMAGES if how not in (*TAKEN_AS_IT_IS, "chunks"))  # It has those by now.
EXHAUSTIVE = 1000  # a search n no corpus here can fill

LIST_VISIBLE = frozenset({"opening", "harness", "remote", "lineage", "timing", "economy"})
DETAIL_VISIBLE = frozenset({"metrics", "lineage"})
UNSTORED_STATS = ("db_path", "db_size_bytes")  # where the index file lives and how SQLite sized it, not what it holds

# --- Corpus model ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Session:
    """One generated session: two turns of prompt and reply, both carrying ``token``, with optional tool calls."""

    n: int
    harness: str
    home: str  # a HOME_DEVICES name (captured into the vault) or "legacy" (a row in siftd.db)
    owners: tuple[str, ...]  # named by the session's legacy row; only a server with accounts reads them
    workspace: str
    day: int
    hour: int
    words: tuple[str, ...]
    model: str
    command: str | None  # shell command run in turn 1
    reads: str | None  # FILES entry read in turn 0 (never on a codex log: codex reads files through the shell)
    edits: str | None  # FILES entry edited in turn 1, when it runs no command there (by a patch on a codex log)
    legacy_tags: tuple[str, ...]  # user tags on the legacy row
    mirror: bool  # vault only: the other home device holds an older copy, turn 0 alone
    legacy_copy: bool  # vault only: siftd.db holds a row for it too (its user tags count, its content does not)
    parent: int | None = None  # claude_code only: a sub-agent of the claude_code session with this ordinal
    content_sid: str | None = None  # vault claude_code only: JSONL sessionId when it differs from the path sid
    cache_read: int = 0  # vault claude_code only: cache_read_input_tokens per turn
    cache_write: int = 0  # vault claude_code only: cache_creation_input_tokens per turn
    counted: bool = True  # False: the log gives no token counts for turn 0's reply
    remote: str | None = None  # vault only: the git remote of its folder, on the machine that captured it
    odd: tuple[str, ...] = ()  # vault only: the types of the records at its end that harnesslog does not know
    forked: int | None = None  # vault codex_cli only: it says it is a fork of the codex_cli session with this ordinal

    @property
    def sid(self) -> str:
        if self.harness == "codex_cli":
            return _codex_sid(self.n)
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
        if turn == 1 and self.edits:
            return "file.edit", {"file_path": self.edits, "old_string": "a", "new_string": "b"}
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


def _codex_sid(n: int) -> str:
    """No two alike in all but the last group, as Codex makes them: capture may read that one as a moved file's mark."""
    return f"{n:08d}-0000-4000-8000-{n:012d}"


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
        told = {"usage": usage} if s.counted or turn else {}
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
                    **told,
                },
            }
        )
    return _jsonl(records)


def _codex_log(s: Session, turns: int) -> bytes:
    def item(at: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"type": "response_item", "timestamp": at, "payload": payload}

    fork = {"forked_from_id": _codex_sid(s.forked)} if s.forked is not None else {}
    records = [
        {"type": "session_meta", "timestamp": s.at(0), "payload": {"id": s.sid, "cwd": s.workspace, **fork}},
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
            name, given = tool
            assert name in ("shell.execute", "file.edit"), "a codex log can only run commands and apply patches"
            call = {"type": "function_call", "name": "shell_command", "arguments": json.dumps(given)}
            if name == "file.edit":  # by the tool of its own, or through the shell
                patch = f"*** Begin Patch\n*** Update File: {given['file_path']}\n@@\n-a\n+b\n*** End Patch"
                typed = json.dumps({"command": f"apply_patch <<'EOF'\n{patch}\nEOF"})
                own = {"type": "custom_tool_call", "name": "apply_patch", "input": patch}
                call = own if s.n % 2 else {**call, "arguments": typed}
            records.append(item(s.at(turn, 30), {**call, "call_id": f"c{turn}"}))
        if not (s.counted or turn):
            continue
        usage = {"input_tokens": 100 + turn, "output_tokens": 10 + turn}
        records.append(
            {
                "type": "event_msg",
                "timestamp": s.at(turn, 30),
                "payload": {"type": "token_count", "info": {"last_token_usage": usage}},
            }
        )
    return _jsonl(records)


def _capture(root: Path, job: Capture, vault_dir: Path | None = None) -> str:
    """Write the job's log under ``root/<origin>/<device>`` and capture it into ``vault_dir`` (``root/vault``); return
    its vault source name."""
    s = job.session
    path = root / job.origin / job.device / s.log_path
    path.parent.mkdir(parents=True, exist_ok=True)
    log = _codex_log(s, job.turns) if s.harness == "codex_cli" else _claude_log(s, job.turns)
    path.write_bytes(log + _jsonl({"type": kind, "payload": {}} for kind in s.odd))
    vault, facts = Vault(vault_dir or root / "vault", job.device), HostFacts(git_remote=s.remote)
    return capture_source(vault, HARNESSES[s.harness], path, host_facts=facts, force=True).source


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
            (rid, model, *((100 + turn, 10 + turn) if s.counted or turn else (None, None))),
        )
        if (tool := s.tool(turn)) is not None:
            conn.execute(
                "INSERT INTO event_tool_call (event_id, tool_id, input, status) VALUES (?, ?, ?, 'success')",
                (event("tool_call", turn, rid, s.at(turn, 30)), _ulid("tool", tool[0]), json.dumps(tool[1])),
            )
    conn.executemany(
        "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES (?, ?, ?)",
        [(conv, owner, s.at(0)) for owner in s.owners],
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
        # The last v16 has one owner a conversation; what the reader takes, and an index over accounts, is any number.
        conn.execute("DROP TABLE conversation_owners")
        conn.execute("CREATE TABLE conversation_owners (conversation_id TEXT, user_id TEXT, assigned_at TEXT)")
        conn.executemany(
            "INSERT INTO harnesses (id, name, source) VALUES (?, ?, ?)",
            [(_ulid("harness", name), name, h.info.source) for name, h in HARNESSES.items()],
        )
        conn.executemany(
            "INSERT INTO tools (id, name) VALUES (?, ?)", [(_ulid("tool", name), name) for name in CLAUDE_TOOLS]
        )
        conn.executemany(
            "INSERT INTO tags (id, name, created_at) VALUES (?, ?, '2026-01-01T00:00:00Z')",
            [(_ulid("tag", tag), tag) for tag in OLD_TAGS],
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

    def rebuild(self, *, atlas: bool = False) -> None:
        rebuild_index(
            index_path=self.index,
            vault_dir=self.root / "vault",
            annotations_dir=self.root / "annotations",
            legacy_db=self.root / "siftd.db",
            vectors_dir=self.root / "vectors" if atlas else None,
            embedder=DeterministicHashEmbedder() if atlas else None,
            build_atlas=atlas,
        )

    def hold(self, sessions: Sequence[Session]) -> Path:
        """Make siftd.db hold exactly ``sessions`` and rebuild the index and its atlas over the one that stands."""
        (self.root / "siftd.db").unlink(missing_ok=True)
        _write_legacy(self.root / "siftd.db", sessions)
        self.rebuild(atlas=True)
        return self.index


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


def write_pool(root: Path, pool: Pool) -> None:
    """Write what each store of ``pool`` keeps under ``root``: the server's own there, an account's in its folder."""
    for name, holding in pool.holdings.items():
        vault, annotations = account_dirs(root / "accounts", name) if name else (root / "vault", root / "annotations")
        sources = [(job.device, _capture(root / "logs" / str(name), job, vault)) for job in holding.captures]
        for device, source in (sources[i] for i in holding.erased):
            erase_source(Vault(vault, device), Address(device, source), reason="property: erase", gc=True)
        for said in holding.tagged:
            t, ref = said.event, CAST_REFS[said.event.target]
            append_annotation(annotations, said.device, target=ref, tag=t.tag, state=t.state, by=t.by, at=t.at)


def index_pool(root: Path, pool: Pool) -> Path:
    """Index all of it."""
    return try_pool(root, pool).index_path


def try_pool(root: Path, pool: Pool) -> RebuildResult:
    """Index all of it, and what that says."""
    return _index_stores(root, "whole", own=root, accounts=root / "accounts", old=pool.old)


def index_alone(root: Path, pool: Pool, name: str | None) -> Path:
    """Index one account as if it were the only one there is; the server's own store as a machine without accounts."""
    if name is None:
        nobodys = [s for s in pool.old if not s.owners] if pool.old is not None else None
        return _index_stores(root, "own", own=root, accounts=None, old=nobodys).index_path
    (alone := root / f"alone-{account_folder(name)}").mkdir()
    if name in pool.holdings:
        (alone / account_folder(name)).symlink_to(root / "accounts" / account_folder(name))
    old = [replace(s, owners=(name,)) for s in pool.old if name in s.owners] if pool.old is not None else None
    return _index_stores(root, alone.name, own=root / "nothing", accounts=alone, old=old).index_path


def back_up_pool(root: Path) -> BackupResult:
    """Back up what every store under ``root`` keeps, where :func:`index_pool` made the index."""
    return back_up(
        root / "backup",
        vault_dir=root / "vault",
        annotations_dir=root / "annotations",
        legacy_db=root / "siftd.db",
        accounts_dir=root / "accounts",
        index_path=root / "whole.db",
    )


def index_backup(root: Path, pool: Pool) -> RebuildResult:
    """Index the backup in place, over the same old database: a row of it names the file it is from."""
    return _index_stores(root, "kept", own=root / "backup", accounts=root / "backup" / "accounts", old=pool.old)


def ingest_backup(root: Path) -> Path:
    """``siftd ingest`` over the backup of a machine's own store, in place, on the device that made it."""
    index, backup = root / "in-place.db", root / "backup"
    update_index_of(
        CallContext(
            index_path=index,
            vault_dir=backup / "vault",
            annotations_dir=backup / "annotations",
            vectors_dir=root / "vectors",
            legacy_db=root / "siftd.db",
            accounts_dir=backup / "accounts",
            device=SPARE_DEVICE,
            config_path=root / "no-config.toml",
        )
    )
    return index


def import_pool(root: Path) -> OldImport:
    """``siftd db import`` on the server under ``root``, whose index stands."""
    return import_old_database(
        CallContext(
            index_path=root / "whole.db",
            vault_dir=root / "vault",
            annotations_dir=root / "annotations",
            vectors_dir=root / "vectors",
            legacy_db=root / "siftd.db",
            accounts_dir=root / "accounts",
            device=SERVER,
            config_path=root / "no-config.toml",
        )
    )


def _index_stores(
    root: Path, called: str, *, own: Path, accounts: Path | None, old: Sequence[Session] | None
) -> RebuildResult:
    # Always the one path: a legacy row names the file it is from.
    (root / "siftd.db").unlink(missing_ok=True)
    if old is not None:
        _write_legacy(root / "siftd.db", old)
    return rebuild_index(
        index_path=root / f"{called}.db",
        vault_dir=own / "vault",
        annotations_dir=own / "annotations",
        legacy_db=root / "siftd.db",
        accounts_dir=accounts,
        device=SERVER,
        build_atlas=False,
    )


@contextlib.contextmanager
def workdir() -> Iterator[Path]:
    """A folder, and vaults whose clock goes on by a second each time that they look."""
    seconds = itertools.count(1_750_000_000)
    with tempfile.TemporaryDirectory(prefix="siftd_index_props_") as tmp, vault_clock(lambda: float(next(seconds))):
        yield Path(tmp)


# --- Observing the index -----------------------------------------------------------------------------------


def listing(index: Path, **filters: Any) -> list[dict[str, Any]]:
    """Every listing row for ``filters``, with every optional field shown (``n=0`` lists without a limit)."""
    return list_conversations(index, n=0, visible=LIST_VISIBLE, **filters)["conversations"]


def ids(index: Path, **filters: Any) -> list[str]:
    return [row["id"] for row in listing(index, **filters)]


def hits(index: Path, q: str, *, n: int = EXHAUSTIVE, **filters: Any) -> list[dict[str, Any]]:
    return search_index(index, q, mode="fts", n=n, **filters)["results"]


def found_by(index: Path, name: str) -> tuple[int, set[str]]:
    """The sessions a name fits: how many, and the first few of them."""
    try:
        found = resolve_session_id(index, name)
    except AmbiguousPrefixError as several:
        return several.total, set(several.matched_ids)
    return (0, set()) if found is None else (1, {found})


def event_ids(detail: dict[str, Any]) -> list[str]:
    return [
        eid
        for turn in detail["conversation"]["turns"]
        for eid in (turn.get("prompt_id"), *turn.get("response_ids", ()), *turn.get("tool_call_ids", ()))
        if eid
    ]


def session_view(index: Path, sid: str) -> dict[str, Any] | None:
    """What every per-session lookup returns for ``sid``; None when the detail is not found."""
    detail = get_conversation_detail(
        index, sid, visible=DETAIL_VISIBLE, include_thinking=True, include_tool_content=True
    )
    if detail is None:
        return None
    return {
        "detail": detail,
        "files": get_conversation_files(index, sid),
        "related": get_related(index, sid),
        "events": {eid: get_event_detail(index, eid, neighbors=True) for eid in event_ids(detail)},
    }


def unlink(conversation: dict[str, Any], gone: set[str]) -> dict[str, Any]:
    """A listing row or conversation detail as it reads once the sessions in ``gone`` are gone: its parent
    is not named, and its links keep their kind but lose the parent's id."""
    out = {k: v for k, v in conversation.items() if not (k == "parent_id" and v in gone)}
    if "links" in out:
        out["links"] = [
            {**link, "parent_id": None if link["parent_id"] in gone else link["parent_id"]} for link in out["links"]
        ]
    return out


#: By what a project is known, the best first.
BY = ("said", "place", "repository", "sender", "files", "folder", "elsewhere", None)


def placeless(told: Any) -> Any:
    """An answer without which project anything is in."""
    if isinstance(told, dict):
        return {k: placeless(v) for k, v in told.items() if k not in ("project", "project_by", "project_from")}
    return [placeless(one) for one in told] if isinstance(told, list) else told


def forget(view: dict[str, Any], gone: set[str]) -> dict[str, Any]:
    """A session view as it reads once the sessions in ``gone`` are gone: unlinked from them and sharing no
    files with them, the two places a view names another session."""
    shared = [other for other in view["files"]["shared"] if other["id"] not in gone]
    files = [{**f, "others": sum(f["path"] in other["paths"] for other in shared)} for f in view["files"]["files"]]
    return {
        **view,
        "detail": {"conversation": unlink(view["detail"]["conversation"], gone)},
        "files": {**view["files"], "files": files, "shared": shared},
    }


def observe(index: Path, probes: Iterable[str]) -> dict[str, Any]:
    """Everything the public query API reports about the index, keyed by part."""
    rows = listing(index)
    return {
        "listing": rows,
        "sessions": {row["id"]: session_view(index, row["id"]) for row in rows},
        "tags": list_tags(index, visible=frozenset({"activity"}))["tags"],
        "workspaces": list_workspaces(index)["workspaces"],
        "stats": {k: v for k, v in get_stats(index).items() if k not in UNSTORED_STATS},
        "economy": get_stats_economy(index),
        "search": {q: hits(index, q) for q in probes},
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


def means(name: str, path: str) -> bool:
    """The file name a person wrote means this path: it ends the path in whole segments, whatever the case; a
    trailing "/" is a folder it lies under, and "*" any run of characters of its last segment."""
    said, have = [part for part in name.lower().split("/") if part], path.lower().split("/")[1:]
    if name.endswith("/"):
        return any(have[i : i + len(said)] == said for i in range(len(have) - len(said)))
    *folders, last = said
    before = have[:-1][len(have) - len(said) :] if len(have) >= len(said) else None
    return before == folders and re.fullmatch(".*".join(map(re.escape, last.split("*"))), have[-1]) is not None


def papers(index: Path, sessions: Iterable[str]) -> dict[str, dict[str, dict[str, int]]]:
    """Per session: what its FILES paper says it did, by path."""
    told = {i: get_conversation_files(index, i) for i in sessions}
    return {i: {f["path"]: f["ops"] for f in paper["files"]} for i, paper in told.items() if paper is not None}


def instant(cut: str) -> datetime:
    """A date filter bound as an instant (a bound without a zone is UTC, as the index reads it)."""
    parsed = datetime.fromisoformat(cut)
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


# --- Strategies --------------------------------------------------------------------------------------------


@st.composite
def _session(draw: st.DrawFn, n: int, home: str, harness: str, parents: list[int]) -> Session:
    """Session ``n``; a claude_code one may be a sub-agent of one of ``parents`` (top-level claude_code sessions)."""
    in_vault = home != "legacy"
    legacy_copy = in_vault and draw(st.booleans())
    files = st.none() | st.sampled_from(FILES)
    return Session(
        n=n,
        harness=harness,
        home=home,
        owners=draw(st.sampled_from(((), PEOPLE[:1], PEOPLE))) if (legacy_copy or not in_vault) else (),
        workspace=draw(st.sampled_from(WORKSPACES)),
        day=draw(st.sampled_from((1, 2, 3, 4, 19))),
        hour=draw(st.integers(0, 23)),
        words=tuple(draw(st.lists(st.sampled_from(WORDS), min_size=1, max_size=3, unique=True))),
        model=draw(st.sampled_from(MODELS[harness])),
        command=draw(st.none() | st.sampled_from(COMMANDS)),
        reads=draw(files) if not (in_vault and harness == "codex_cli") else None,
        edits=draw(files),
        legacy_tags=tuple(draw(st.lists(st.sampled_from(USER_TAGS), max_size=2, unique=True)))
        if (legacy_copy or not in_vault)
        else (),
        mirror=in_vault and draw(st.booleans()),
        legacy_copy=legacy_copy,
        parent=draw(st.none() | st.sampled_from(parents)) if harness == "claude_code" and parents else None,
        cache_read=draw(st.sampled_from((0, 40))) if in_vault else 0,
        cache_write=draw(st.sampled_from((0, 20))) if in_vault else 0,
        counted=draw(st.booleans()),
        odd=tuple(draw(st.lists(st.sampled_from(ODD), max_size=2))) if in_vault else (),
    )


@st.composite
def _taggings(draw: st.DrawFn, count: int) -> list[Tagging]:
    """Up to three tag edges (session, tag), each set or cleared one to three times: an edge's competing events
    are what the annotation fold decides between."""
    edges = draw(
        st.lists(st.tuples(st.integers(0, count - 1), st.sampled_from(ANNOTATED_TAGS)), max_size=3, unique=True)
    )
    events = st.tuples(
        st.sampled_from(("present", "absent")), st.integers(1, 4), st.integers(0, 1), st.sampled_from(("ada", "cli"))
    )
    return [
        Tagging(target, tag, state, day, minute, by)
        for target, tag in edges
        for state, day, minute, by in draw(st.lists(events, min_size=1, max_size=3))
    ]


# Every corpus holds a session on each home device and two legacy rows; more are drawn.
_REQUIRED_HOMES = (*HOME_DEVICES, "legacy", "legacy")


@st.composite
def corpora(draw: st.DrawFn) -> Corpus:
    """Four to seven sessions over both harnesses and both home devices, some of them sub-agents of another, with up
    to three contested tag edges."""
    homes = draw(st.permutations([*_REQUIRED_HOMES, *draw(st.lists(st.sampled_from(_REQUIRED_HOMES), max_size=3))]))
    more = draw(st.lists(st.sampled_from(sorted(HARNESSES)), min_size=len(homes) - 2, max_size=len(homes) - 2))
    harnesses = draw(st.permutations([*sorted(HARNESSES), *more]))
    sessions: list[Session] = []
    for n, (home, harness) in enumerate(zip(homes, harnesses, strict=True)):
        parents = [s.n for s in sessions if s.harness == "claude_code" and s.parent is None]
        sessions.append(draw(_session(n, home, harness, parents)))
    return Corpus(tuple(sessions), tuple(draw(_taggings(len(sessions)))))


# The sessions that everybody on a server holds copies of, or an old row of: whose is whose parent, and which share an
# external id (3 is a fork whose log goes on under 0's session id), is the same for all.
CAST: tuple[dict[str, Any], ...] = (
    {"harness": "claude_code"},
    {"harness": "codex_cli"},
    {"harness": "claude_code", "parent": 0},
    {"harness": "claude_code", "content_sid": "sess-0"},
    {"harness": "codex_cli", "forked": 1},
)
CAST_REFS = tuple(
    session_ref(who["harness"], sid)
    for who, sid in zip(CAST, ("sess-0", _codex_sid(1), "sess-0.a2", "sess-3", _codex_sid(4)), strict=True)
)
# A folder is called by what its owner's other folders and its own remote say of it: the last by the first.
POOL_WORKSPACES = ("/work/alpha", "/work/beta", "/h/.subtask/workspaces/-work-alpha--1")
POOL_REMOTES = (None, "git.example/me/alpha.git", "git.example/me/fork.git")


@dataclass(frozen=True)
class Tagged:
    """A tag event in one of a store's logs: about the cast's ``target``-th session, held there or not."""

    device: str
    event: Tagging


@dataclass(frozen=True)
class Holding:
    """What one store on a server keeps: its captures, which of them were erased since, and what was said in it."""

    captures: tuple[Capture, ...] = ()
    erased: tuple[int, ...] = ()
    tagged: tuple[Tagged, ...] = ()


@dataclass(frozen=True)
class Pool:
    """A server: the store of each account, its own (None), and an old database of everybody's rows, or none."""

    holdings: dict[str | None, Holding]
    old: tuple[Session, ...] | None

    def whose(self) -> dict[str, str | None]:
        """Every conversation there is, by id, and the account it is of."""
        out: dict[str, str | None] = {}
        for name in (None, *PEOPLE, OLD_PERSON):
            held = self.holdings.get(name, Holding())
            erased = {held.captures[i].session.ref for i in held.erased}
            old = [s for s in self.old or () if name in (s.owners or (None,))]
            for s in (*(c.session for c in held.captures), *old):
                if s.ref not in erased:
                    out[session_id(s.ref, account=name)] = name
        return out


@st.composite
def _copy(draw: st.DrawFn, n: int) -> Session:
    """Somebody's own copy of the cast's ``n``-th session: when, where and what of it is theirs."""
    s = draw(_session(n, "laptop", CAST[n]["harness"], []))
    place = {"workspace": draw(st.sampled_from(POOL_WORKSPACES)), "remote": draw(st.sampled_from(POOL_REMOTES))}
    return replace(s, **CAST[n], **place, legacy_copy=False, legacy_tags=(), owners=())


@st.composite
def _holdings(draw: st.DrawFn) -> Holding:
    """Two to four of the cast, each captured whole on one device and often in part on the other; a capture or none
    erased; and some tags, set on the machines and on the server."""
    held = draw(st.lists(st.sampled_from(range(len(CAST))), min_size=2, max_size=4, unique=True))
    captures: list[Capture] = []
    for n in held:
        s, (home, other) = draw(_copy(n)), draw(st.permutations(HOME_DEVICES))
        captures += [Capture(home, s, 2), *([Capture(other, s, 1)] if s.mirror else [])]
    event = _taggings(len(CAST)).filter(bool).map(lambda taggings: taggings[0])
    said = st.lists(st.builds(Tagged, st.sampled_from((*HOME_DEVICES, SERVER)), event), max_size=3)
    return Holding(
        tuple(captures),
        tuple(draw(st.lists(st.sampled_from(range(len(captures))), max_size=1))),
        tuple(draw(said)),
    )


@st.composite
def pools(draw: st.DrawFn) -> Pool:
    """Two accounts and the server's own store, over the one cast, and old rows of nobody, one or several people."""
    holdings = {name: draw(_holdings()) for name in (None, *PEOPLE)}
    old = []
    for n in draw(st.lists(st.sampled_from(range(len(CAST))), max_size=4, unique=True)):
        logs = [c.session for held in holdings.values() for c in held.captures if c.session.n == n]
        s = draw(st.sampled_from(logs) | _copy(n) if logs else _copy(n))  # what a log says, and may count more; or else
        s = replace(s, content_sid=None, remote=None, forked=None, counted=s.counted or draw(st.booleans()))
        owners = draw(st.lists(st.sampled_from((*PEOPLE, OLD_PERSON)), max_size=3, unique=True))
        tags = draw(st.lists(st.sampled_from(OLD_TAGS), max_size=2, unique=True))
        old.append(replace(s, owners=tuple(owners), legacy_tags=tuple(tags)))
    return Pool(holdings, tuple(old))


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

FILTERS: dict[str, st.SearchStrategy[Any]] = {
    "harness": st.sampled_from((*sorted(HARNESSES), "aider")),
    "tags": st.builds(TagFilter, *[st.lists(st.sampled_from(FILTER_TAGS), max_size=2).map(tuple)] * 3),
    "workspace": st.sampled_from(("alpha", "beta", "gamma", "/work")),
    "model": st.sampled_from(("sonnet", "opus", "gpt-5", "codex")),
    "file": st.sampled_from(FILE_NAMES),
    "wrote": st.sampled_from(FILE_NAMES),
    "since": CUTS,
    "before": CUTS,
}


@st.composite
def filters(draw: st.DrawFn, count: int) -> list[dict[str, Any]]:
    """``count`` single-key filters, each on a different key."""
    keys = draw(st.lists(st.sampled_from(sorted(FILTERS)), min_size=count, max_size=count, unique=True))
    return [{key: draw(FILTERS[key])} for key in keys]


@st.composite
def search_cases(draw: st.DrawFn) -> tuple[Corpus, str, int, dict[str, Any]]:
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
        places.append("as an untagged legacy row")
    return corpus, n, draw(st.sampled_from(places))


@st.composite
def line_erasures(draw: st.DrawFn) -> tuple[Corpus, int, str, str, bool]:
    """A corpus, one of its vault sessions (with no mirror, so its only other copy is one the property adds), the
    word one of its prompts or replies opens with (each opens with its own, so one line of its log holds it), the
    device to erase that line on (the session's home or SPARE_DEVICE), and whether the copy arrives only after."""
    corpus, n = draw(vault_picks())
    s = replace(corpus.sessions[n], mirror=False)
    corpus = replace(corpus, sessions=tuple(s if o.n == n else o for o in corpus.sessions))
    word = draw(st.sampled_from([text.split()[0] for turn in (0, 1) for text in s.texts(turn)]))
    device, late = draw(st.sampled_from([(s.home, False), (s.home, True), (SPARE_DEVICE, False)]))
    return corpus, n, word, device, late


_SIFTD_TABLES = (
    "workspaces",
    "sessions",
    "session_links",
    "session_aliases",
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
    "source_ledger",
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
            owners=(),
            workspace=WORKSPACES[i % len(WORKSPACES)],
            day=draw(st.integers(1, 4)),
            hour=draw(st.integers(0, 23)),
            words=(WORDS[i % len(WORDS)],),
            model=MODELS["claude_code"][0],
            command=None,
            reads=None,
            edits=None,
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


_OF_SESSION = "session_id IN (SELECT id FROM sessions WHERE owner IS ?)"
_OF_DOC = (
    "FROM searchidx_docs d JOIN searchidx_{0} x ON x.doc = d.ord JOIN sessions s ON s.id = d.doc WHERE s.owner IS ?"
)
#: Every row that is an account's, by table: its own, those of its sessions, and what is searched of them.
_ROWS_OF = {
    **{table: f"SELECT * FROM {table} WHERE {_OF_SESSION}" for table in _SIFTD_TABLES},
    **{table: f"SELECT * FROM {table} WHERE owner IS ?" for table in ("workspaces", "sessions", "source_ledger")},
    "event_content": f"SELECT * FROM event_content WHERE event_id IN (SELECT id FROM events WHERE {_OF_SESSION})",
    "searchidx_units": f"SELECT d.doc, x.anchor, x.text {_OF_DOC.format('units')}",
    "searchidx_chunks": f"SELECT d.doc, x.ord, x.kind, x.sha, x.anchors, x.text {_OF_DOC.format('chunks')}",
}


def rows_of(index: Path, account: str | None) -> dict[str, list[tuple[Any, ...]]]:
    """An account's rows, table by table, and what the next ingest knows of it."""
    with contextlib.closing(sqlite3.connect(index)) as conn:
        found = {table: sorted(conn.execute(sql, (account,)), key=repr) for table, sql in _ROWS_OF.items()}
        key = "inc_state" if account is None else f"inc_state:{account}"
        return {**found, "inc_state": conn.execute("SELECT value FROM index_meta WHERE key = ?", (key,)).fetchall()}


def rows_without(root: Path, pool: Pool, log: UnreadLog) -> dict[str, list[tuple[Any, ...]]]:
    """The rows of whoever's ``log`` is, over a store that never had it."""
    owner = log.owner or ""
    vault = account_dirs(root / "accounts", owner)[0]
    manifest = vault / "devices" / log.at.device / "sources" / f"{disk_name(log.at.source)}.jsonl"
    aside = root / "aside"
    aside.mkdir(exist_ok=True)
    put_back = [
        (here.rename(aside / here.name), here) for here in (manifest, manifest.with_suffix("")) if here.exists()
    ]
    shutil.rmtree(root / f"alone-{account_folder(owner)}")
    found = rows_of(index_alone(root, pool, owner), owner)
    for there, here in put_back:
        there.rename(here)
    return found


def without_unread(rows: dict[str, list[tuple[Any, ...]]]) -> dict[str, list[tuple[Any, ...]]]:
    """``rows`` but for what they say of logs that are left out, and what the next ingest knows of each log."""
    kept = {table: found for table, found in rows.items() if table != "inc_state"}
    return {**kept, "source_ledger": [row for row in rows["source_ledger"] if "unread" not in row]}


def sum_told(ledger: Iterable[dict[str, Any]]) -> dict[tuple[str, str], tuple[Any, ...]]:
    """What several ledgers say together of each kind of record: how many, in how many logs, since when and where."""
    out: dict[tuple[str, str], tuple[Any, ...]] = {}
    for e in ledger:
        records, logs, *first = out.get((e["harness"], e["reason"]), (0, 0))
        at = min([(e["since"], e.get("owner") or "", e["example"]), *first])
        out[e["harness"], e["reason"]] = (records + e["records"], logs + e["logs"], at)
    return out


def said_of(index: Path, account: str | None) -> dict[str, list[tuple[Any, ...]]]:
    """An account's rows but for where each conversation comes from, and what the next ingest knows of that."""
    said = rows_of(index, account)
    del said["inc_state"]
    with contextlib.closing(sqlite3.connect(index)) as conn:
        columns = [name for (name,) in conn.execute("SELECT name FROM pragma_table_info('sessions')")]
    whence = [columns.index(name) for name in ("source_kind", "source_device", "source_ref")]
    said["sessions"] = [tuple(v for i, v in enumerate(row) if i not in whence) for row in said["sessions"]]
    return said


def count_rows(index: Path) -> dict[str, int]:
    with contextlib.closing(sqlite3.connect(index)) as conn:
        return {
            **{t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in _ROWS_OF},
            "inc_state": conn.execute("SELECT COUNT(*) FROM index_meta WHERE key LIKE 'inc_state%'").fetchone()[0],
        }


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
@given(corpus=corpora(), pair=filters(2), asked=FILTERS["tags"])
def test_filter_partition(corpus: Corpus, pair: list[dict[str, Any]], asked: TagFilter) -> None:
    """Each harness value's sessions partition the listing; a tag filter keeps exactly the rows carrying one of its
    tags, all of them, or none, and a file filter those whose FILES paper names a file it means (``wrote``, one they
    changed), and says of each what that paper says; two filters together keep the intersection of each alone, in
    listing order."""
    with workdir() as root:
        index = build(root, corpus).index
        rows = listing(index)
        everything = [row["id"] for row in rows]
        by_harness = {h: ids(index, harness=h) for h in {row["harness"] for row in rows}}
        assert sorted(i for members in by_harness.values() for i in members) == sorted(everything)
        for harness, members in by_harness.items():
            assert members == [row["id"] for row in rows if row["harness"] == harness]
        for tag in FILTER_TAGS:
            assert ids(index, tags=TagFilter((tag,))) == [row["id"] for row in rows if carries(row, tag)], tag
        some, every, none = asked
        kept = [
            row
            for row in rows
            if (not some or any(carries(row, tag) for tag in some))
            and all(carries(row, tag) for tag in every)
            and not any(carries(row, tag) for tag in none)
        ]
        assert ids(index, tags=asked) == [row["id"] for row in kept]
        assert kept == [row for row in rows if asked.keeps([*row["tags"], *row["tool_tags"]])]
        touched = papers(index, everything)
        for s in corpus.sessions:
            called = [call for turn in (0, 1) if (call := s.tool(turn))]
            edited = {given["file_path"] for name, given in called if name == "file.edit"}
            assert {path for path, ops in touched[s.id].items() if ops["e"]} == edited
        for name in FILE_NAMES:
            for how in ("file", "wrote"):
                done = {
                    i: [(p, ops) for p, ops in files.items() if means(name, p) and (how == "file" or ops["e"])]
                    for i, files in touched.items()
                }
                told = list_conversations(index, n=0, fields=frozenset({"id", "touched"}), **{how: name})
                assert [row["id"] for row in told["conversations"]] == [i for i in everything if done[i]], (how, name)
                for row in told["conversations"]:
                    mine = done[row["id"]]
                    ops = {op: sum(o[op] for _, o in mine) for op in ("r", "e", "w")}
                    where = {"path": mine[0][0]} if len(mine) == 1 else {}
                    assert row["touched"] == {**ops, "files": len(mine), **where}, (how, name)
        if any(o["e"] for files in touched.values() for o in files.values()):
            event("a session changed a file")

        first, second = pair
        one, other, both = ids(index, **first), ids(index, **second), ids(index, **first, **second)
        event("the filters overlap" if both else "the filters are disjoint")
        assert both == [i for i in one if i in set(other)]
        projected = list_conversations(index, n=0, fields=frozenset({"id"}), **first, **second)["conversations"]
        assert [row["id"] for row in projected] == both


def _assert_aggregates_are_their_rows(index: Path, rows: list[dict[str, Any]]) -> None:
    """Stats, tags, workspaces and economy describe exactly the rows of the listing."""
    tags = {t for row in rows for t in row["tags"]}
    tool_tags = {t for row in rows for t in row["tool_tags"]}
    stats = get_stats(index)
    assert stats["counts"]["conversations"] == len(rows)
    assert {h["name"] for h in stats["harness_counts"]} == {row["harness"] for row in rows}
    top = {(w.get("owner"), w["path"]): w["conversation_count"] for w in stats["top_workspaces"]}
    assert sorted(top.values()) == sorted(Counter((r.get("owner"), r["workspace"]) for r in rows).values())[-10:]
    assert {t["name"] for t in stats["top_tags"]} <= tags
    listed = {t["name"]: t for t in list_tags(index)["tags"]}
    assert set(listed) == tags | tool_tags
    for name, tag in listed.items():
        assert tag["conversation_count"] == sum(name in row["tags"] for row in rows), name
    per_workspace = Counter((row.get("owner"), row["workspace"]) for row in rows)
    folders = list_workspaces(index)["workspaces"]
    assert {(w.get("owner"), w["path"]): w["conversations"] for w in folders} == per_workspace
    for owner in {row.get("owner") for row in rows}:
        for path in POOL_WORKSPACES:
            detail = get_workspace_detail(index, workspace_id(path, account=owner))
            assert (detail["sessions"] if detail is not None else 0) == per_workspace[owner, path], (owner, path)
    projects = Counter(row["project"] for row in rows if row["project"] is not None)
    assert (stats["counts"]["projects"], stats["counts"]["workspaces"]) == (len(projects), len(per_workspace))
    assert {p["name"]: p["conversation_count"] for p in stats["top_projects"]} == projects
    called = {(row.get("owner"), row["workspace"], row.get("git_remote")) for row in rows}
    assert {(w.get("owner"), w["path"], w["git_remote"]) for w in folders} == called
    for folder in folders:
        mine = [r for r in rows if (r.get("owner"), r["workspace"]) == (folder.get("owner"), folder["path"])]
        assert Counter(folder["projects"]) == Counter({r["project"] for r in mine} - {None})
    if len(per_workspace) > len(projects):
        event("two folders of one project")
    economy = get_stats_economy(index)
    assert economy["conversations"] == len(rows)
    assert {t["tag"] for t in economy["tool_tags"]} == tool_tags


def _assert_sums_are_their_rows(index: Path, rows: list[dict[str, Any]]) -> None:
    """Every sum over the archive is the sum of its listing rows, taken here in the plainest way: token coverage by
    harness, the economy's totals and models, its days, hours and weekdays, and each tag's last twelve weeks."""

    def total(key: str, among: Iterable[dict[str, Any]] = rows) -> Any:
        said = [row[key] or 0 for row in among]
        return pytest.approx(sum(said), abs=0.51e-6 * (len(said) + 1))  # a row's dollars are to the nearest micro

    coverage = get_stats(index)["token_coverage"]
    for told in (coverage, *coverage["by_harness"]):
        covered = [row["token_coverage"] for row in rows if told.get("name") in (None, row["harness"])]
        for count in ("responses", "with_tokens"):
            assert told[count] == sum(c[count] for c in covered), (told.get("name"), count)
    assert {h["name"] for h in coverage["by_harness"]} == {row["harness"] for row in rows}

    economy = get_stats_economy(index)
    for part, prefix, key in (("tokens", "", "_tokens"), ("cost", "cost_", "")):
        for name in ("uncached_input", "cache_read", "cache_creation" if part == "tokens" else "cache_write", "output"):
            if part == "cost" or name != "uncached_input":
                assert (economy[part][name] or 0) == total(f"{prefix}{name}{key}"), (part, name)
    assert {m["model"] for m in economy["by_model"]} == {row["model"] for row in rows}
    for m in economy["by_model"]:
        same = [row for row in rows if row["model"] == m["model"]]
        assert m["conversations"] == len(same)
        for key in ("input_tokens", "output_tokens", "cost", "cost_uncached_input", "cost_cache_read", "cost_output"):
            assert (m[key] or 0) == total(key, same), (m["model"], key)

    started = {row["id"]: datetime.fromisoformat(row["started_at"]) for row in rows}
    labels = {"by_day": "%Y-%m-%d", "by_hour": "%H", "by_dow": "%a"}
    for name, form in labels.items():
        for bar in economy["distributions"][name]:
            within = [row for row in rows if started[row["id"]].strftime(form) == bar["label"]]
            assert bar["tokens"] == total("tokens", within), (name, bar["label"])
            assert (bar["cost"] or 0) == total("cost", within), (name, bar["label"])

    newest = max(started.values(), default=None)
    for tag in list_tags(index, visible=frozenset({"activity"}))["tags"]:
        weeks = [0] * 12
        for row in rows:
            ago = (newest - started[row["id"]]).days // 7
            if ago < 12 and (tag["name"] in row["tags"] or tag["name"] in row["tool_tags"]):
                weeks[11 - ago] += 1
                if tag["name"] in row["tags"] and tag["name"] in row["tool_tags"]:
                    event("a person's tag is named as one of the session's commands")
        assert tag["activity"] == weeks, tag["name"]
    if any(row["token_coverage"]["with_tokens"] < row["responses"] for row in rows):
        event("a reply without token counts")


_RATES = {("alpha", "one"): (2.0, 8.0), ("alpha", "two"): (10.0, 40.0), ("beta", "one"): (0.5, 1.5)}
_REPLIES = st.lists(
    st.tuples(
        st.sampled_from(["alpha", "alpha", "beta"]),
        st.sampled_from(["one", "two"]),
        st.tuples(*[st.sampled_from([0, 7, 1_000_000]) | st.integers(0, 5_000)] * 4),
    ),
    min_size=1,
    max_size=4,
)


@settings(max_examples=25, deadline=None)
@given(said=st.lists(_REPLIES, min_size=1, max_size=3))
@example(said=[[("alpha", "one", (1_000_000, 0, 0, 0)), ("alpha", "two", (1_000_000, 0, 0, 0))]])
def test_what_a_model_cost_is_what_each_provider_asked_for_it(
    said: list[list[tuple[str, str, tuple[int, int, int, int]]]],
) -> None:
    """One conversation may have a model from two providers at two prices, or from one that has none. The parts of a
    cost are priced as the whole is, so they add up to it, and only the tokens that have a price count as priced."""
    with workdir() as root, pytest.MonkeyPatch.context() as env:
        env.setenv("XDG_CONFIG_HOME", str(root / "config"))
        (prices := pricing_override_file()).parent.mkdir(parents=True)
        prices.write_text(
            "".join(
                f'[[price]]\nmodel = "{model}"\nprovider = "{provider}"\ninput_per_mtok = {rate}\n'
                f"output_per_mtok = {out_rate}\ncache_read_per_mtok = {rate / 10}\ncache_creation_per_mtok = {rate}\n"
                for (model, provider), (rate, out_rate) in _RATES.items()
            )
        )
        vault = Vault(root / "vault", HOME_DEVICES[0])
        for n, replies in enumerate(said):
            at = {"timestamp": f"2026-04-0{n + 1}T10:00:00Z"}
            records: list[dict[str, Any]] = [{"type": "session", "version": 3, "id": f"pi-{n}", "cwd": "/work", **at}]
            for i, (model, provider, tokens) in enumerate(replies):
                usage = dict(zip(("input", "output", "cacheRead", "cacheWrite"), tokens, strict=True))
                reply = {"role": "assistant", "content": [{"type": "text", "text": "Done"}], "usage": usage}
                message = {**reply, "model": model, "provider": provider}
                records.append({"type": "message", "id": f"r{i}", **at, "message": message})
            (log := root / f"pi-{n}.jsonl").write_bytes(_jsonl(records))
            capture_source(vault, pi_agent.HARNESS, log, force=True)
        rebuild_index(index_path=root / "index.db", vault_dir=vault.root, build_atlas=False)

        def is_told_right(cost: dict[str, Any], whole: str, prefix: str, replies: list[Any]) -> None:
            parts, asked = [0.0] * 4, [reply for reply in replies if reply[:2] in _RATES]
            for model, provider, tokens in asked:
                rate, out_rate = _RATES[model, provider]
                for k, price in enumerate((rate, out_rate, rate / 10, rate)):
                    parts[k] += tokens[k] * price / 1e6
            near = {"abs": 1e-6 * len(said)}  # a conversation's dollars are kept to the nearest micro
            names = [f"{prefix}{part}" for part in ("uncached_input", "output", "cache_read", "cache_write")]
            assert [cost[name] or 0 for name in names] == pytest.approx(parts, **near)
            assert (cost[whole] is None) == (not asked) and (cost[whole] or 0) == pytest.approx(sum(parts), **near)
            priced = sum(sum(tokens) for *_, tokens in asked)
            assert cost["priced_input_tokens"] + cost["priced_output_tokens"] == priced

        every = [reply for replies in said for reply in replies]
        economy = get_stats_economy(root / "index.db")
        is_told_right(economy["cost"], "total", "", every)
        assert {row["model"] for row in economy["by_model"]} == {model for model, *_ in every}
        for row in economy["by_model"]:
            replies = [reply for reply in every if reply[0] == row["model"]]
            assert row["input_tokens"] + row["output_tokens"] == sum(sum(tokens) for *_, tokens in replies)
            is_told_right(row, "cost", "cost_", replies)
            is_told_right(get_stats_economy(root / "index.db", model=row["model"])["cost"], "total", "", replies)
        without = Counter[tuple[str, str]]()
        for model, provider, tokens in every:
            without[model, provider] += 0 if (model, provider) in _RATES else sum(tokens)
        named = get_index_state(root / "index.db").unpriced
        assert {(m["model"], m["provider"]): m["tokens"] for m in named} == +without


class _ByAngle:
    """An embedder that knows how far a text is from every question: as many degrees as it says."""

    identity, dim = "stub:angle", 2

    def embed(self, texts: Sequence[str], role: str = "document") -> np.ndarray:
        far = [0 if role == "query" else int(re.search(r"(\d+) degrees", text)[1]) for text in texts]  # ty: ignore
        return np.array([[np.cos(a), np.sin(a)] for a in np.radians(far)], dtype=np.float32)


@settings(max_examples=15, deadline=None)
@given(
    said=st.lists(st.tuples(st.booleans(), st.integers(0, 90)), min_size=1, max_size=8, unique_by=lambda one: one[1]),
    n=st.integers(1, 10),
)
@example(said=[(False, 0), *((True, far) for far in range(30, 90))], n=2)
def test_a_search_by_meaning_alone_does_not_go_by_the_words(said: list[tuple[bool, int]], n: int) -> None:
    """ftsvec has no such search of its own: siftd asks it for no word, and it looks at the vectors of everything. What
    is nearest comes first, however many others have every word of the question, and what is not near is there too as
    long as there is room. An ftsvec that does otherwise is caught here."""
    with workdir() as root:
        vault, near = Vault(root / "vault", HOME_DEVICES[0]), {}
        for at, (has_the_words, far) in enumerate(said):
            sid, words = f"s-{at}", "the harbour at night" if has_the_words else "a jetty after dusk"
            line = {"type": "user", "sessionId": sid, "uuid": "u", "timestamp": "2026-04-01T10:00:00Z"}
            message = {"role": "user", "content": f"{words}, {far} degrees"}
            (log := root / f"{sid}.jsonl").write_bytes(_jsonl([{**line, "message": message}]))
            capture_source(vault, claude_code.HARNESS, log, force=True)
            near[session_id(session_ref("claude_code", sid))] = far
        where: dict[str, Any] = {"vectors_dir": root / "vectors", "embedder": _ByAngle()}
        rebuild_index(index_path=root / "index.db", vault_dir=vault.root, build_atlas=False, **where)

        def found(mode: str, **asked: Any) -> list[int]:
            answer = search_index(root / "index.db", "harbour night", mode=mode, n=n, **where, **asked)
            assert not answer["results"] or answer["mode"] == {"auto": "hybrid"}.get(mode, mode)
            return [near[hit["conversation_id"]] for hit in answer["results"]]

        by_meaning = found("semantic")
        assert by_meaning[0] == min(near.values()) and len({*by_meaning}) == min(n, len(near))
        assert found("semantic", view="chunks")[0] == min(near.values())
        assert found("semantic", workspace="/nowhere") == []
        with_the_words = {far for has_the_words, far in said if has_the_words}
        if with_the_words:
            assert {*found("auto")} <= with_the_words, "but that finds by the words, and only orders by the meaning"


def _assert_files_are_their_papers(index: Path, everything: list[str]) -> None:
    """The file names worth offering are those the sessions' FILES papers hold, with the sessions that touched each,
    and a file's ``others`` are the other sessions whose paper has it."""
    touched = papers(index, everything)
    for how in ("file", "wrote"):
        by_name: dict[str, set[str]] = {}
        for i, files in touched.items():
            for path, ops in files.items():
                if how == "file" or ops["e"]:
                    by_name.setdefault(path.rsplit("/", 1)[-1], set()).add(i)
        offered = search_index(index, "o", mode="fts", view={"file": "files"}.get(how, how), n=EXHAUSTIVE)
        assert {row["name"]: set(row["ids"]) for row in offered["results"]} == by_name
    for i in everything:
        paper = get_conversation_files(index, i)
        assert paper is not None
        for f in paper["files"]:
            assert f["others"] == sum(f["path"] in files for j, files in touched.items() if j != i), f["path"]


_STORES = {"vault", "annotations", "accounts"}


def _is_lost_with_the_old_database(root: Path, name: str | None, old: Session) -> bool:
    """Whether something is said or counted in a row of the old database that no source in the vault of ``name`` holds,
    going by the very words. Imported rows have every count; a log has them where it has the reply, or not at all."""
    vault = Reader(account_dirs(root / "accounts", name)[0] if name is not None else root / "vault")
    whole = {at: b"".join(vault.blocks(at)) for at in vault.sources() if not vault.generation(at).erased}
    kept = b"".join(whole.values())
    if old.counted and not any(
        imported_source(old.ref, kind) == at.source for kind in (OLD_ROWS, OLD_MORE) for at in whole
    ):
        reply, count = old.texts(0)[1].encode(), b'"output_tokens": 10'
        if not any(reply in held and count in held for held in whole.values()):
            return True
    told = [text for turn in range(2) for text in old.texts(turn)]
    told += [json.dumps(value)[1:-1] for turn in range(2) for value in (old.tool(turn) or ("", {}))[1].values()]
    return any(text.encode() not in kept for text in told)


def _assert_an_import_changes_nothing(root: Path, pool: Pool, whole: Path) -> None:
    """On a copy of the server under ``root``, ``siftd db import`` leaves in everybody's part of the index what was
    there; and so it stays without the old database, in a backup too, each still what an index over that account alone
    would have. It writes in place what a rebuild makes, and nothing the second time."""
    moved = root / "moved"
    shutil.copytree(root, moved, ignore=lambda top, names: {*names} - _STORES if Path(top) == root else ())
    everybody = (None, *PEOPLE, OLD_PERSON)
    for vault in (moved / "vault", *(account_dirs(moved / "accounts", name)[0] for name in PEOPLE)):
        if (vault / "vault.json").is_file():
            spread_erasures(Vault(vault, SERVER))  # as `siftd ingest` does first, and an import too
    index = index_pool(moved, pool)
    said = {name: said_of(index, name) for name in everybody}
    for name in everybody:  # What went then nobody was shown before, but which of its records nobody could read.
        assert said_of(whole, name) | {"source_ledger": []} == said[name] | {"source_ledger": []}

    done, again = import_pool(moved), import_pool(moved)
    assert not done.left
    assert (again.conversations, again.fuller, again.names, again.tags, again.size) == (0, 0, 0, 0, 0)
    erased = {(name, h.captures[i].session.ref) for name, h in pool.holdings.items() for i in h.erased}
    old = {(name, s.ref): s for s in pool.old or () for name in s.owners or (None,)}
    alone = {whose for whose, s in old.items() if _is_lost_with_the_old_database(moved, whose[0], s)}
    assert alone <= erased
    assert len(alone) <= done.erased == again.erased <= len(erased & old.keys())
    for what, count in (("says more", done.fuller), ("says no more", done.names), ("has erased text", len(alone))):
        if count:
            event(f"the old database {what} of a session somebody has the log of")
    if done.conversations:
        event("an import of conversations")
    assert {name: said_of(index, name) for name in everybody} == said
    in_place = {name: rows_of(index, name) for name in everybody}
    assert {name: rows_of(index_pool(moved, pool), name) for name in everybody} == in_place

    pool = Pool({**pool.holdings, OLD_PERSON: Holding()}, None)
    index = index_pool(moved, pool)
    assert {name: said_of(index, name) for name in everybody} == said
    parts = {name: rows_of(index, name) for name in everybody}
    assert {name: rows_of(index_alone(moved, pool, name), name) for name in everybody} == parts
    assert not back_up_pool(moved).legacy_copied
    kept = index_backup(moved, pool).index_path
    assert {name: rows_of(kept, name) for name in everybody} == parts


@settings(max_examples=12, deadline=None)
@given(
    pool=pools(),
    damaged=st.dictionaries(st.sampled_from(PEOPLE), st.sampled_from(DAMAGES), min_size=1),
    own_damage=st.sampled_from(REFUSED_BY_A_BACKUP),
)
def test_accounts_are_a_disjoint_union(pool: Pool, damaged: dict[str, str], own_damage: str) -> None:
    """An index over several accounts holds, of each, the rows of an index over that account alone, table by table,
    and no others; and says of each what that one says. The server's own store is an account without a name: what is
    its own is what a machine that never heard of accounts would have. A name everybody shares finds everybody's.
    Of an account whose folder cannot be read it holds nothing, whatever an old database has of it, and says so. Where
    only a log of it cannot be read, it holds what it would if that log were not there, and says which it is. The
    others' rows are as they were, and so are its own once all is mended. An index over a backup of it all is the same
    index, and stays that when an account breaks or goes, or the server's own store does, for the backup keeps what it
    had of it. All of that is as true of what was imported out of the old database."""
    held = {name: {c.session.ref for c in h.captures} for name, h in pool.holdings.items()}
    if len(held["alice"] & held["Bob B"]) > 1:
        event("two people hold the same sessions")
    if any(CAST_REFS[t.event.target] not in held[name] for name, h in pool.holdings.items() for t in h.tagged):
        event("a tag about a session only others hold")
    with workdir() as root:
        write_pool(root, pool)
        whole = index_pool(root, pool)
        alone = {name: index_alone(root, pool, name) for name in (None, *PEOPLE, OLD_PERSON)}
        parts = {name: rows_of(whole, name) for name in alone}
        for name, index in alone.items():
            for table, rows in rows_of(index, name).items():
                assert parts[name][table] == rows, (name, table)
        assert count_rows(whole) == {t: sum(len(part[t]) for part in parts.values()) for t in parts[None]}

        told = {name: get_index_state(index).ledger for name, index in {**alone, "whole": whole}.items()}
        assert sum_told(told.pop("whole")) == sum_told(entry for ledger in told.values() for entry in ledger)

        everything = listing(whole)
        assert {row["id"]: row.get("owner") for row in everything} == pool.whose()
        for name, index in alone.items():
            mine = listing(index)
            assert [row for row in everything if row.get("owner") == name] == mine
            assert name is None or listing(whole, owner=name) == mine
            places = [[w for w in list_workspaces(i)["workspaces"] if w.get("owner") == name] for i in (whole, index)]
            assert places[0] == places[1]
            for i in (row["id"] for row in mine):
                there, here = session_view(whole, i), session_view(index, i)
                assert there is not None and here is not None
                assert (there["detail"], there["events"]) == (here["detail"], here["events"])
                assert there["detail"]["conversation"].get("owner") == name
                papers = [[{**f, "others": 0} for f in view["files"]["files"]] for view in (there, here)]
                assert papers[0] == papers[1]

        old = pool.old or ()
        names = {*CAST_REFS, *(s.external_id for s in old), *(_ulid("conversation", s.n) for s in old)}
        for key in (*names, "claude_code::sess-0", *(ref[:-1] for ref in CAST_REFS)):
            each = [found_by(index, key) for index in alone.values()]
            assert found_by(whole, key)[0] == sum(count for count, _ in each), key
            assert found_by(whole, key)[1] <= {i for _, found in each for i in found}, key
        for ref in CAST_REFS:  # The id it has on a machine of one's own: the server's own row, else everybody's.
            own = found_by(alone[None], session_id(ref))
            shared = {i for i, row in ((session_id(ref, account=n), n) for n in alone) if i in pool.whose()}
            assert found_by(whole, session_id(ref)) == (own if own[0] else (len(shared), shared)), ref

        def kept() -> dict[str | None, Any]:
            index = index_backup(root, pool).index_path
            return {name: rows_of(index, name) for name in parts}

        assert not back_up_pool(root).accounts_left_out
        assert kept() == parts
        _assert_an_import_changes_nothing(root, pool, whole)

        mends = [damage_account(root / "accounts", name, how) for name, how in damaged.items()]
        rest = try_pool(root, pool)
        one_log = {name: LOG_DAMAGES[how] for name, how in damaged.items() if how in LOG_DAMAGES}
        assert rest.accounts_left_out.keys() == damaged.keys() - one_log.keys()
        assert not any(SAID in why or "\n" in why for why in rest.accounts_left_out.values())
        assert {log.owner: log.kind for log in rest.unread} == one_log and len(rest.unread) == len(one_log)
        now = {name: rows_of(rest.index_path, name) for name in parts if name not in rest.accounts_left_out}
        left = {name: part for name, part in now.items() if name not in one_log}
        assert left == {name: part for name, part in parts.items() if name not in damaged}
        for log in rest.unread:
            assert without_unread(now[log.owner or ""]) == without_unread(rows_without(root, pool, log)), log
        assert count_rows(rest.index_path) == {t: sum(len(part[t]) for part in now.values()) for t in parts[None]}
        # A backup takes in whatever its logs keep whole, also what no decoder can make sense of: that is what was said.
        taken = {name for name, how in damaged.items() if how in TAKEN_AS_IT_IS}
        done = back_up_pool(root)
        assert done.accounts_left_out.keys() == {n for n, how in damaged.items() if how in REFUSED_BY_A_BACKUP}
        assert not any(SAID in why or "\n" in why for why in done.accounts_left_out.values())
        assert {log.account for log in done.not_whole} == {n for n, how in damaged.items() if how in WITHOUT_A_CHUNK}
        in_backup = index_backup(root, pool)
        assert not in_backup.accounts_left_out and {log.owner for log in in_backup.unread} == taken
        sound = {name: part for name, part in parts.items() if name not in taken}
        assert {name: part for name, part in kept().items() if name in sound} == sound

        for mend in mends:
            mend()
        mend = damage_store(root / "vault", root / "annotations", own_damage)
        (root / "backup" / "siftd.db").unlink()
        done = back_up_pool(root)
        assert done.own_left_out and SAID not in done.own_left_out and "\n" not in done.own_left_out
        assert set(done.accounts) == set(PEOPLE) and done.legacy_copied
        assert {name: part for name, part in kept().items() if name in sound} == sound
        mend()
        done = back_up_pool(root)
        assert not done.accounts_left_out and done.own_left_out is None
        assert {name: part for name, part in kept().items() if name in sound} == sound
        again = try_pool(root, pool)
        assert not again.accounts_left_out and not again.unread
        assert {name: rows_of(again.index_path, name) for name in parts} == parts

        for name in PEOPLE:
            shutil.rmtree(root / "accounts" / account_folder(name))
        assert not back_up_pool(root).accounts
        assert {name: part for name, part in kept().items() if name in sound} == sound


@settings(max_examples=12, deadline=None)
@given(pool=pools(), flt=filters(1), q=st.sampled_from(WORDS))
def test_owner_scoping(pool: Pool, flt: list[dict[str, Any]], q: str) -> None:
    """``owner=`` is a filter and no wall. It keeps exactly that owner's rows, each as it stands in the whole list; it
    composes with any other filter and with search; an owner nobody has gives none. A conversation nobody is recorded
    for is in the whole list alone, and every sum over the archive is of everybody's rows."""
    (other,) = flt
    with workdir() as root:
        write_pool(root, pool)
        index = index_pool(root, pool)
        rows = listing(index)
        whose = pool.whose()
        assert {row["id"]: row.get("owner") for row in rows} == whose
        within, holding = set(ids(index, **other)), set(ids(index, search=q))
        found = {view: hits(index, q, view=view) for view in ("conversations", "chunks")}
        for owner in (*PEOPLE, OLD_PERSON, STRANGER):
            mine = [row for row in rows if whose[row["id"]] == owner]
            assert listing(index, owner=owner) == mine
            assert owner != STRANGER or mine == []
            assert listing(index, owner=owner, **other) == [row for row in mine if row["id"] in within]
            assert listing(index, owner=owner, search=q) == [row for row in mine if row["id"] in holding]
            for view, every in found.items():
                kept = [h for h in every if whose[h["conversation_id"]] == owner]
                assert hits(index, q, view=view, owner=owner) == kept, view
        _assert_aggregates_are_their_rows(index, rows)
        _assert_sums_are_their_rows(index, rows)
        _assert_files_are_their_papers(index, [row["id"] for row in rows])


@settings(max_examples=15, deadline=None)
@given(case=search_cases())
def test_search_consistency(case: tuple[Corpus, str, int, dict[str, Any]]) -> None:
    """A smaller page is a prefix of a larger one; a filter keeps exactly the hits inside its scope, in order;
    search and the listing's search agree on which conversations a query matches; every place a match is said to be
    (a hit, a row's passage, a moment inside one conversation, a call that touched a file) is in the turn of the detail
    it names; and a file's calls are as many of each kind as its paper counts.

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

        called = {row["id"]: (row["workspace"], row["project"]) for row in listing(index)}
        for h in [*every, *(c["conversation"] | c for c in hits(index, q, view="chunks"))]:
            assert (h["workspace"], h["project"]) == called[h["conversation_id"]]
        for i, (_, project) in called.items():
            detail = get_conversation_detail(index, i)
            assert detail is not None and detail["conversation"]["project"] == project
            told_by = next(b["event_id"] for b in detail["conversation"]["turns"][0]["narrative"] if b.get("event_id"))
            event_told = get_event_detail(index, told_by)
            assert event_told is not None and event_told["conversation"]["project"] == project

        listed = ids(index, search=q)
        passages = hits(index, q, view="passages", ids=ids(index))
        assert {p["conversation_id"] for p in passages} == set(listed)
        inside = {i: hits(index, q, view="hits", ids=[i]) for i in listed}
        for p in passages:
            assert p["event_id"] in {m["event_id"] for m in inside[p["conversation_id"]]}
        told = [(h["conversation_id"], h["event_id"], h["turn"]) for h in [*every, *passages]]
        told += [(i, m["event_id"], m["turn_index"]) for i, ms in inside.items() for m in ms]
        for i in ids(index, file="*"):
            for how, ops in (("file", "rew"), ("wrote", "ew")):
                paper = get_conversation_files(index, i, **{how: "*"})
                assert paper is not None
                for f in paper["files"]:
                    assert Counter(c["op"] for c in f["calls"]) == +Counter({op: f["ops"][op] for op in ops}), f["path"]
                    told += [(i, c["event_id"], c["turn"]) for c in f["calls"]]
        event("a match past the first turn" if any(t for *_, t in told) else "every match in the first turn")
        for i in {i for i, *_ in told}:
            detail = get_conversation_detail(index, i, include_thinking=True, include_tool_content=True)
            assert detail is not None
            holds = [json.dumps(turn) for turn in detail["conversation"]["turns"]]
            for conversation, eid, turn in told:
                assert conversation != i or eid in holds[turn], (i, eid, turn)


@settings(max_examples=12, deadline=None)
@given(case=vault_picks())
def test_erasure(case: tuple[Corpus, int]) -> None:
    """Erasing one session's source from the vault and rebuilding removes it from every listing, lookup and search
    (its token appears nowhere), and leaves every other session reading exactly as before, but that its log may have
    been what said that a folder is in a repository, or in none: then nobody is known to be in a project by that any
    more, and may be guessed to be in one by the name of the folder."""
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
        rest = [unlink(row, gone) for row in before["listing"] if row["id"] != victim.id]
        assert list(map(placeless, after["listing"])) == list(map(placeless, rest))
        for i, was in ((i, forget(v, gone)) for i, v in before["sessions"].items() if i != victim.id):
            now = after["sessions"][i]
            assert placeless(now) == placeless(was)
            how = [BY.index(view["detail"]["conversation"]["project_by"]) for view in (was, now)]
            assert how == sorted(how) or how[1] == BY.index("folder"), "known better than before"
            if how[0] == how[1] and victim.id not in json.dumps(before["sessions"][i]["detail"]):
                assert now == was


@settings(max_examples=10, deadline=None)
@given(case=line_erasures())
def test_line_erasure_covers_copies(case: tuple[Corpus, int, str, str, bool]) -> None:
    """Erasing on one device the line of a vault session's log that holds a word, while another device holds a full
    copy of the session, and rebuilding, reads exactly as erasing it with no other copy: the word finds the session
    in no search, its listing row and detail no longer quote it, and every other session reads as before. So does
    ingesting a backup that was made before the erasure reached the copy; and the next backup goes on from it."""
    corpus, n, word, device, late = case
    s, copy = corpus.sessions[n], Capture(SPARE_DEVICE, corpus.sessions[n], 2)
    event("erased on the session's home device" if device == s.home else "erased on the copy's device")
    event("the copy arrives after the erasure" if late else "the copy is there")
    probes = (*corpus.probes(), word)
    with workdir() as root:
        alone = build(root / "alone", corpus)
        copied = build(root / "copied", corpus, extra=[] if late else [copy])
        before = observe(alone.index, probes)
        for built, on in ((alone, s.home), (copied, device)):
            vault = Vault(built.root / "vault", on)
            (line,) = [ln.address for ln in vault.lines(Address(on, built.source(on, n))) if word.encode() in ln.data]
            erase_source(vault, line, reason="property: erase a line")
            if late and built is copied:
                _capture(built.root, copy)
                assert not back_up_pool(built.root).own_left_out
                in_place = ingest_backup(built.root)
                spread_erasures(Vault(built.root / "vault", SPARE_DEVICE))
                assert not back_up_pool(built.root).ahead
            built.rebuild()
        after = observe(alone.index, probes)
        if late:
            assert_same(observe(in_place, probes), after)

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
    its own, or a legacy row for it that names no tag) indexes one session that reads exactly as with one copy.

    A legacy row that names a tag is not a mere copy: that is a durable fact only legacy holds. Whom it names as its
    owner says nothing without accounts.
    """
    corpus, n, where = case
    s = corpus.sessions[n]
    with workdir() as root:
        once = build(root / "once", corpus)
        if where == "as an untagged legacy row":
            row = replace(s, legacy_copy=True, owners=PEOPLE, legacy_tags=())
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
            counted = [len([*scan_vault_sources(vault, harnesses=(HARNESSES[s.harness],))]) for vault in vaults]
            assert counted[1] == counted[0] + 1, "the second copy is its own vault source"
        assert_same(observe(once.index, corpus.probes()), observe(twice.index, corpus.probes()))


@settings(max_examples=12, deadline=None)
@given(
    corpus=corpora(),
    said=st.lists(
        st.tuples(st.integers(0, 3), st.sampled_from(["apply", "remove"]), st.sampled_from(ANNOTATED_TAGS)),
        min_size=1,
        max_size=6,
    ),
)
def test_tagged_before_it_is_indexed(corpus: Corpus, said: list[tuple[int, str, str]]) -> None:
    """Conversations tagged by their references while there is no index, no captured log and no folder read, once they
    are indexed, exactly as when they are tagged after that: with the tags put on, and without those taken off, also
    where siftd or another machine puts them on."""
    with workdir() as root:

        def say(where: Path) -> set[bool]:
            clock = (f"2026-12-01T00:00:{second:02d}.000000Z" for second in range(60))
            with patch("siftd.index.tagmut.format_utc_instant", side_effect=clock):
                answers = [
                    apply_tag_mutation(
                        index_path=where / "index.db",
                        annotations_dir=where / "annotations",
                        device=SPARE_DEVICE,
                        actor="cli",
                        action=action,
                        tags=[tag],
                        own_ref=corpus.sessions[n].ref,
                    )
                    for n, action, tag in said
                ]
            return {bool(answer["indexed"]) for answer in answers}

        assert say(root / "before") == {False}
        assert not (root / "before" / "index.db").exists(), "a tag makes no index"
        before = build(root / "before", corpus)
        after = build(root / "after", corpus)
        assert say(root / "after") == {True}
        assert_same(observe(before.index, corpus.probes()), observe(after.index, corpus.probes()))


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
        for key in lookup_keys:
            assert found_by(original, key) == found_by(shuffled, key), key
        for path in WORKSPACES:
            wid = workspace_id(path)
            assert get_workspace_detail(original, wid) == get_workspace_detail(shuffled, wid), path
        for model in models:
            assert get_stats_economy(original, model=model) == get_stats_economy(shuffled, model=model), model


# --- What a server for some projects is sent ----------------------------------------------------------------


@dataclass(frozen=True)
class Ran:
    """A conversation of Claude Code, where it ran, and what git said of that when it was captured. One with a
    ``parent`` is an agent that another sent."""

    n: int
    folder: str
    parent: int | None
    branch: str | None
    remote: str | None
    repository: str | None
    changed: str | None = None  # a file

    @property
    def ref(self) -> str:
        return session_ref("claude_code", f"s{self.n}" if self.parent is None else f"s{self.parent}.a{self.n}")

    def lines(self, turns: Iterable[int]) -> Iterator[dict[str, Any]]:
        line = {"type": "user", "cwd": self.folder, "gitBranch": self.branch, "timestamp": "2026-04-01T10:00:00Z"}
        who = {"sessionId": f"s{self.n}"}
        if self.parent is not None:
            who = {"sessionId": f"s{self.parent}", "agentId": f"a{self.n}"}
        for t in turns:
            message = {"role": "user", "content": f"Hold {self.n}"}
            yield {**line, **who, "uuid": f"u{self.n}-{t}", "message": message}
            if self.changed is not None:
                call = {
                    "type": "tool_use",
                    "id": f"t{self.n}-{t}",
                    "name": "Edit",
                    "input": {"file_path": self.changed},
                }
                message = {"id": f"m{self.n}-{t}", "role": "assistant", "model": "claude-opus-5", "content": [call]}
                yield {**line, **who, "type": "assistant", "uuid": f"a{self.n}-{t}", "message": message}

    def capture(
        self, root: Path, vault_dir: Path, device: str, turns: int = 1, first: Sequence[dict[str, Any]] = ()
    ) -> tuple[str, str]:
        """Captured by ``device``, which has its log under ``root``. The log's device and source."""
        name = f"s{self.n}.jsonl" if self.parent is None else f"s{self.parent}/subagents/agent-a{self.n}.jsonl"
        log = root / device / "projects" / "-w" / name
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_bytes(_jsonl([*first, *self.lines(range(turns))]))
        facts = HostFacts(self.remote, repository=self.repository)
        harness = HARNESSES["claude_code"]
        return device, capture_source(Vault(vault_dir, device), harness, log, host_facts=facts, force=True).source


#: What logs say over and over, and how much of that a store may.
_ECHO, _ROOM = {"type": "summary", "summary": "echo " * 40_000}, 100_000


def _ran(n: int, **known: str) -> Ran:
    return Ran(n, "/w/api", None, **{"branch": None, "remote": None, "repository": None} | known)


_RAN_ST = st.builds(
    Ran,
    n=st.integers(0, 4),
    folder=st.sampled_from(["/w/api", "/w/api/docs", "/w/diary", "/w/diary/api", "/w/loose", "/tmp/x"]),
    parent=st.sampled_from([None, None, None, 0, 1, 2]),
    branch=st.sampled_from([None, "main"]),
    remote=st.sampled_from([None, None, "git@host:me/api.git", "git@host:me/diary.git"]),
    repository=st.sampled_from([None, None, "/w/api", "/w/diary"]),
).filter(lambda ran: ran.n != ran.parent)
_SAYS_ST = st.lists(
    st.builds(
        AnnotationEvent.placing,
        st.integers(0, 4).map(lambda n: session_ref("claude_code", f"s{n}"))
        | st.sampled_from(["/w", "/w/api", "/w/diary", "/w/loose"]).map(folder_ref)
        | st.sampled_from(["host/me", "host/me/diary"]).map(repository_ref),
        st.sampled_from(["api", "diary", None]),
        at=st.integers(10, 59).map(lambda s: f"2026-04-02T12:00:{s}Z"),
        by=st.just("ada"),
    ),
    max_size=4,
)


@given(
    own=st.lists(_RAN_ST, min_size=1, max_size=5, unique_by=lambda ran: ran.n),
    says=_SAYS_ST,
    knows=st.booleans(),
    forged=st.lists(st.tuples(_RAN_ST, st.sampled_from(["laptop", "bench"]), st.booleans()), min_size=1, max_size=4),
    forged_says=_SAYS_ST,
)
@example(  # One log says that the folder of the other is in another repository, until the server goes on in it.
    own=[_ran(0, repository="/w/diary"), _ran(1, branch="main")],
    says=[],
    knows=True,
    forged=[(_ran(0), "laptop", False)],
    forged_says=[],
)
@example(  # And one says which address that folder has, until a copy that says more stands in its place.
    own=[_ran(0, remote="git@host:me/api.git"), _ran(1, repository="/w/api")],
    says=[AnnotationEvent.placing(repository_ref("host/me"), "diary", at="2026-04-02T12:00:10Z", by="ada")],
    knows=True,
    forged=[(_ran(0), "bench", False)],
    forged_says=[],
)
@example(  # And copies that say so much, all together, that no more can be read of them.
    own=[_ran(0), _ran(1)],
    says=[],
    knows=False,
    forged=[(_ran(n), "bench", True) for n in (4, 3, 0, 1)],
    forged_says=[],
)
@settings(max_examples=25, deadline=None)
def test_a_server_never_widens_what_it_is_sent(
    own: list[Ran],
    says: list[AnnotationEvent],
    knows: bool,
    forged: list[tuple[Ran, str, bool]],
    forged_says: list[AnnotationEvent],
) -> None:
    """Whatever it makes up and gives this machine, in the name of any: conversations, also as more of a log that it
    has or as an agent's of one that it was not sent; where they ran; and lines of who said what is in which project.
    Then it is sent no log, told of no conversation and of no folder that it would not have been before, but for tags
    of the conversations that are here from nowhere else; and what this machine captured reads as it did.

    Nor is another such server, once the disk is lost and a new one has taken back what that server had, and what the
    one that gets everything had. What it made up is not passed on to that one as this machine's own either."""
    with workdir() as root, patch("siftd.index.fingerprints.BESIDES", _ROOM):
        store = Store(root / "vault", root / "annotations", "laptop")
        work = Store(root / "work" / "vault", root / "work" / "annotations", "work")
        hub = Store(root / "hub" / "vault", root / "hub" / "annotations", "hub")
        for server in (work, hub):
            Vault(server.vault, server.device)
        kept = {ran.capture(root / "logs", store.vault, "laptop") for ran in own}
        refs = {ran.ref for ran in own}
        append_annotations(store.annotations, "laptop", says)

        def told(at: Store, server: str) -> tuple[Chosen, list[Any]]:
            """What a server for "api" would be sent, and what the index has of the conversations captured here."""
            where = {"index_path": at.vault.with_name("index.db"), "vault_dir": at.vault}
            where["annotations_dir"] = at.annotations
            update_index(**where, build_atlas=False)
            logs, conversations, _ = captured_logs(**where, device="laptop")
            with contextlib.closing(sqlite3.connect(where["index_path"])) as conn:
                rows = conn.execute(
                    "SELECT canonical_ref, source_device, source_ref, received, prompts, opening FROM sessions "
                    "WHERE canonical_ref IN (SELECT value FROM json_each(?)) ORDER BY 1",
                    (json.dumps(sorted(refs)),),
                ).fetchall()
            return choose(logs, conversations, ["api"], device="laptop", server=server).chosen, rows

        def no_wider(now: Chosen, *, more: frozenset[str] = frozenset()) -> None:
            assert now.logs & kept <= before.logs and now.places <= before.places
            assert now.refs & refs <= before.refs | more

        before, read = told(store, "work")
        event(f"sent {len(before.logs)} of {len(kept)}, and it knows all names: {knows}")
        # At worst it has every byte that this machine has, and so can go on where any log ends.
        push(store, work, Chosen(kept, ()) if knows else before)
        push(store, hub)
        own_word = hub.held("laptop")
        for ran, device, echoes in forged:
            ran.capture(root / "logs", work.vault, device, turns=2, first=[_ECHO] if echoes else ())
        for device in ("laptop", "bench", "work"):
            append_annotations(work.annotations, device, forged_says)
        pull(store, work, sent_some="work")
        after, still = told(store, "work")
        no_wider(after)
        assert still == read

        for number in range(3):
            disk = Store(root / f"disk-{number}" / "vault", root / f"disk-{number}" / "annotations", "laptop")
            Vault(disk.vault, "laptop")
            if number < 2:  # the last one has only what the hub was given of the ones before
                pull(disk, work, sent_some="work")
            if number > 0:
                pull(disk, hub)
                assert told(disk, "other")[1] == read
                push(disk, hub)
            no_wider(told(disk, "other")[0])
            assert hub.held("laptop") == own_word and not any((root / "hub").rglob("received.jsonl"))


_CHANGED_ST = st.sampled_from([None, None, "/w/api/x.md", "/w/diary/x.md"])
#: Conversations of which one is placed by what the log of another says, as often as not.
_LEANS_ST = st.builds(
    Ran,
    n=st.integers(0, 4),
    folder=st.sampled_from(["/w/api", "/w/api", "/w/api/docs", "/w/api/docs", "/w/loose", "/w/diary"]),
    parent=st.sampled_from([None, None, None, 0, 1]),
    branch=st.sampled_from([None, "main", "main"]),
    remote=st.sampled_from([None, None, "git@host:me/diary.git"]),
    repository=st.sampled_from([None, None, None, "/w/api", "/w/diary"]),
    changed=_CHANGED_ST,
).filter(lambda ran: ran.n != ran.parent)


@dataclass(frozen=True)
class Also:
    """Something more that says of a conversation where it ran, and ``ran`` is where: its log, as another machine
    captured it, or as this one did when that went on or was written anew; what a machine imported of its siftd.db; or
    the siftd.db of this machine, before it is imported."""

    of: int  # which conversation, by its place among them
    what: str
    device: str
    where: str  # which stores have it of another machine
    ran: Ran
    turns: int
    late: bool

    def comes(self, root: Path, here: Path, there: Path, before: Ran) -> None:
        """Into the vaults ``here`` and ``there``. This machine's own log said ``before`` where it ran."""
        its = (
            [here] if self.device == "laptop" else {"here": [here], "both": [here, there], "there": [there]}[self.where]
        )
        first = [*before.lines([0])] if self.device == "laptop" and self.turns > 1 else []
        for vault in its:
            if self.what == "log":
                self.ran.capture(root / "logs", vault, self.device, turns=2 if first else self.turns, first=first)
            elif self.what in OLD_KINDS:
                rows = _old_rows(root, self.ran, names_only=self.what == OLD_NAMES)
                Vault(vault, self.device).put(imported_source(self.ran.ref, self.what), rows)


def _write_old_database(path: Path, rans: Iterable[Ran]) -> None:
    """A siftd.db with these conversations, each under its reference. All that ran in a folder have one remote."""
    at = "2026-04-01T10:00:00Z"
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(V16_SCHEMA.read_text(encoding="utf-8"))
        conn.execute("INSERT INTO harnesses (id, name, source) VALUES ('h', 'claude_code', 'anthropic')")
        for ran in rans:
            ref, folder, said = ran.ref, ran.folder, json.dumps({"text": f"Hold {ran.n}"})
            for sql, row in (
                ("INSERT OR IGNORE INTO workspaces VALUES (?, ?, ?, ?)", (folder, folder, ran.remote, at)),
                (
                    "INSERT INTO conversations (id, external_id, harness_id, workspace_id, branch, started_at) "
                    "VALUES (?, ?, 'h', ?, ?, ?)",
                    (ref, ref.replace("session:claude_code/", "claude_code::"), folder, ran.branch, at),
                ),
                (
                    "INSERT INTO events (id, kind, conversation_id, external_id, timestamp, sequence) "
                    "VALUES (?, 'prompt', ?, ?, ?, 0)",
                    (ref, ref, f"u{ran.n}-0", at),
                ),
                ("INSERT INTO event_content VALUES (?, ?, 0, 'text', ?)", (ref, ref, said)),
            ):
                conn.execute(sql, row)


def _old_rows(root: Path, ran: Ran, *, names_only: bool) -> bytes:
    """What `siftd db import` takes of ``ran`` out of a siftd.db."""
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        _write_old_database(Path(tmp, "siftd.db"), [ran])
        with open_old_database(Path(tmp, "siftd.db")) as old:
            return old.rows_of([ran.ref], names_only=names_only)


def _lose(there: Store, here: Store, ran: Ran, how: str, root: Path) -> None:
    """What a server had of a log from ``here`` it has no more: somebody erased it on its page; or it lost the text; or
    all of it, and has something else in its place, as from another disk, while the log goes on here."""
    log, name = Address(here.device, ran.ref.removeprefix("session:")), here.device
    if log not in [replace(at, generation=None) for at in Reader(there.vault).sources()]:
        return
    if how == "erased":
        erase_source(Vault(there.vault, there.device), log, reason="gone")
    elif how == "its text":
        for chunk in Reader(there.vault).generation(log).chunks:
            (there.vault / "chunks" / chunk.sha256[:2] / f"{chunk.sha256}.zst").unlink(missing_ok=True)
    else:
        there.forget(name, there.logs_of(name)[log.source])
        replace(ran, folder="/w/diary", branch="main").capture(root / "other", there.vault, name)
        kept, turns = log_of(log.source), itertools.count(2)
        while here.held(name)[kept].size <= there.held(name)[kept].size:
            ran.capture(root / "logs", here.vault, name, turns=next(turns))


def _index_of_a_part(whole: CallContext, folder: Path, part: Collection[int]) -> tuple[set[tuple[str, str]], dict]:
    """What another machine makes of some of the logs of ``whole`` and all that is said there: these logs, each by its
    device and its source, and where its index has each conversation, by reference."""
    shutil.copytree(whole.vault_dir, folder)
    for noted in folder.glob("devices/*/received.jsonl"):
        noted.unlink()
    sources = sorted((at.device, at.source) for at in Reader(folder).sources())
    logs = [(device, source) for device, source in sources if primary_of(source) == source]
    has = {at for n, at in enumerate(logs) if n in part}
    for device, source in {*logs} - has:
        (folder / "devices" / device / "sources" / f"{disk_name(source)}.jsonl").unlink()
    index = folder / "index.db"
    update_index_of(replace(whole, index_path=index, vault_dir=folder, device="work", legacy_db=folder / "none.db"))
    with contextlib.closing(sqlite3.connect(index)) as conn:
        found = conn.execute("SELECT canonical_ref, project, project_by, project_at FROM sessions").fetchall()
    return has, {ref: Placed(*place) for ref, *place in found}


_API, _DIARY = "git@host:me/api.git", "git@host:me/diary.git"
_ALSO_ST = st.builds(
    Also,
    of=st.sampled_from([0, 0, 0, 1, 2]),  # so that several are often of one
    what=st.sampled_from(["log", "log", *OLD_KINDS, "a siftd.db"]),
    device=st.sampled_from(["laptop", "bench"]),
    where=st.sampled_from(["here", "both", "there"]),
    ran=st.builds(
        Ran,
        n=st.just(0),
        folder=st.sampled_from(["/w/api", "/w/api/docs", "/w/loose", "/w/loose", "/w/diary"]),
        parent=st.none(),
        branch=st.sampled_from([None, "main"]),
        remote=st.sampled_from([None, _API, _API, _DIARY]),
        repository=st.sampled_from([None, None, "/w/api", "/w/diary"]),
        changed=_CHANGED_ST,
    ),
    turns=st.integers(1, 2),
    late=st.booleans(),
)
#: What ran on another machine, in folders with the same path or the same name, and what is said there of these; each
#: with when it comes to a server: before the first push from here, between two, or after them.
_BESIDE_ST = st.tuples(
    st.integers(0, 2),
    st.builds(
        Ran,
        n=st.integers(10, 13),
        folder=st.sampled_from(["/w/api", "/w/loose", "/w/diary", "/x/api", "/x/api", "/x/diary/api", "/x/docs"]),
        parent=st.none(),
        branch=st.sampled_from([None, "main", "main"]),
        remote=st.sampled_from([None, None, _API, _DIARY]),
        repository=st.sampled_from([None, None, "/w/api", "/x"]),
        changed=_CHANGED_ST,
    ),
)
_SAID_BESIDE_ST = st.tuples(
    st.integers(0, 2),
    st.builds(
        AnnotationEvent.placing,
        st.sampled_from(["/x", "/x", "/x/api", "/w", "/w/api"]).map(folder_ref)
        | st.just(repository_ref("host/me/api")),
        st.sampled_from(["api", "diary", "diary", None]),
        at=st.integers(10, 59).map(lambda s: f"2026-04-02T12:00:{s}Z"),
        by=st.just("ada"),
    ),
)
_ONE_SAYS = AnnotationEvent.placing(session_ref("claude_code", "s0"), "diary", at="2026-04-02T12:00:10Z", by="ada")
_ALONE = {"first": (0, 0), "also": [], "lost": frozenset(), "imports": False, "pulls": False, "parts": []}
_ALONE |= {"beside": [], "said_beside": [], "loses": None}


@given(
    logs=st.lists(_LEANS_ST, min_size=2, max_size=5, unique_by=lambda ran: ran.n),
    says=_SAYS_ST,
    first=st.tuples(st.integers(0, 5), st.integers(0, 4)),
    also=st.just([]) | st.lists(_ALSO_ST, min_size=1, max_size=4),
    lost=st.just(frozenset()) | st.frozensets(st.integers(0, 4), min_size=1, max_size=2),
    imports=st.booleans(),
    pulls=st.booleans(),
    parts=st.lists(st.frozensets(st.integers(0, 11), min_size=2), min_size=2, max_size=2),
    beside=st.just([]) | st.lists(_BESIDE_ST, min_size=1, max_size=3, unique_by=lambda one: one[1].n),
    said_beside=st.just([]) | st.lists(_SAID_BESIDE_ST, min_size=1, max_size=2),
    loses=st.none()
    | st.tuples(st.integers(1, 2), st.integers(0, 4), st.sampled_from(["erased", "its text", "all of it"])),
)
@example(  # That /w/api is a repository, the log of the other one says, and that one is in another project.
    **_ALONE,
    logs=[_ran(0, branch="main"), replace(_ran(1, branch="main"), folder="/w/api/docs")],
    says=[_ONE_SAYS],
)
@example(  # Or where the repository with this address was. What is said of that folder is told, and does not help.
    **_ALONE,
    logs=[_ran(0, remote=_DIARY, repository="/w/api"), replace(_ran(1, remote=_DIARY), folder="/w/loose")],
    says=[_ONE_SAYS, AnnotationEvent.placing(folder_ref("/w/api"), "api", at="2026-04-02T12:00:11Z", by="ada")],
)
@example(  # Or what another machine imported of its siftd.db says it, of this very conversation.
    **_ALONE | {"also": [Also(0, OLD_NAMES, "bench", "here", _ran(0, remote=_API), 1, late=False)]},
    logs=[replace(_ran(0), folder="/w/loose")],
    says=[],
)
@example(  # What the server has of s0 and s2 from another machine nobody knows here; s1 is where the log of s0 puts it.
    **_ALONE
    | {
        "also": [
            Also(0, "log", "bench", "there", _ran(0), 2, late=False),
            Also(2, "log", "bench", "there", replace(_ran(0, branch="main"), folder="/w/loose"), 2, late=False),
        ]
    },
    logs=[
        _ran(0, branch="main"),
        replace(_ran(1, branch="main"), folder="/w/api/docs"),
        _ran(2, branch="main"),
    ],
    says=[replace(_ONE_SAYS, project="api")],
)
@example(  # A log that goes on, and goes, is no reason to hold back another one that goes by it.
    **_ALONE | {"also": [Also(0, "log", "laptop", "here", _ran(0, branch="main"), 2, late=True)], "first": (1, 0)},
    logs=[_ran(0, branch="main"), replace(_ran(1, branch="main"), folder="/w/api/docs")],
    says=[],
)
@example(  # One that goes on in another project does not go any more, and there it is where it was.
    **_ALONE
    | {"also": [Also(0, "log", "laptop", "here", replace(_ran(0, remote=_DIARY), folder="/w/loose"), 2, late=True)]}
    | {"first": (1, 0)},
    logs=[replace(_ran(0, remote=_API), folder="/w/loose")],
    says=[],
)
@example(  # What is only a guess there another machine's log turns: api is what both checkouts are called.
    **_ALONE
    | {"also": [Also(0, OLD_NAMES, "bench", "here", _ran(0, remote=_API), 1, late=False)]}
    | {"beside": [(2, replace(_ran(10, branch="main"), folder="/x/api"))]}
    | {"said_beside": [(2, AnnotationEvent.placing(folder_ref("/x"), "diary", at="2026-04-02T12:00:11Z", by="ada"))]},
    logs=[_ran(0)],
    says=[],
)
@example(  # That somebody said there on another machine what would make it known lets nothing go.
    **_ALONE
    | {"also": [Also(0, OLD_NAMES, "bench", "here", _ran(0, remote=_API), 1, late=False)]}
    | {"said_beside": [(0, AnnotationEvent.placing(folder_ref("/w"), "api", at="2026-04-02T12:00:11Z", by="ada"))]},
    logs=[_ran(0)],
    says=[],
)
@example(  # Nor is one known there that goes by another machine's log of it: what else that sends decides then.
    **_ALONE
    | {"also": [Also(0, "log", "bench", "there", _ran(0, branch="main"), 2, late=False)], "pulls": True}
    | {"beside": [(2, _ran(10, remote=_API))]}
    | {
        "said_beside": [
            (0, AnnotationEvent.placing(repository_ref("host/me/api"), "diary", at="2026-04-02T12:00:11Z", by="ada"))
        ]
    },
    logs=[_ran(0, branch="main")],
    says=[],
)
@example(  # Or it has less than is here of that, so that it goes by the log that comes second here.
    **_ALONE
    | {"also": [Also(0, "log", "bench", at, _ran(0), turns, late=False) for at, turns in (("here", 2), ("there", 1))]},
    logs=[
        replace(_ran(0, remote=_DIARY), folder="/w/api/docs"),
        replace(_ran(1, branch="main"), folder="/w/api/docs"),
        _ran(2, branch="main"),
    ],
    says=[replace(_ONE_SAYS, project="api")],
)
@example(  # What a server for some projects gave comes last here, and there only where it says less.
    **_ALONE
    | {"also": [Also(n, "log", "bench", "there", _ran(0, branch="main"), 2 - n, late=False) for n in (0, 1)]}
    | {"pulls": True, "parts": [frozenset(range(4))]},
    logs=[replace(_ran(n), folder=f"/w/loose/{n}") for n in (0, 1)],
    says=[],
)
@example(  # What this machine imported comes first here, and for others the name of the machine decides.
    **_ALONE
    | {
        "also": [
            Also(0, OLD_NAMES, "laptop", "here", _ran(0, remote=_API), 1, late=False),
            Also(0, OLD_NAMES, "bench", "here", _ran(0, remote=_DIARY), 1, late=False),
            Also(1, OLD_NAMES, "bench", "there", _ran(0, remote=_DIARY), 1, late=False),
            Also(2, OLD_ROWS, "laptop", "here", _ran(0, remote=_API), 1, late=False),
            Also(2, OLD_NAMES, "bench", "here", _ran(0, remote=_DIARY), 1, late=False),
            Also(3, OLD_NAMES, "bench", "here", _ran(0, remote=_API), 1, late=False),
        ]
    }
    | {"lost": frozenset({2}), "pulls": True, "parts": [frozenset(range(12))]},
    logs=[replace(_ran(n, **{"remote": _DIARY} if n == 3 else {}), folder=f"/w/loose/{n}") for n in range(4)],
    says=[],
)
@example(  # The files that it changed are those of the copy that is there.
    **_ALONE
    | {"also": [Also(0, "log", "bench", "here", replace(_ran(0), changed="/w/diary/x.md"), 2, late=False)]}
    | {"parts": [frozenset({1, 2, 3})]},
    logs=[
        replace(_ran(0), folder="/w/loose", changed="/w/api/x.md"),
        _ran(1, branch="main"),
        replace(_ran(2, branch="main"), folder="/w/diary"),
    ],
    says=[],
)
@example(  # The siftd.db here alone says it: an import has it go.
    **_ALONE | {"also": [Also(0, "a siftd.db", "laptop", "here", _ran(0, remote=_API), 1, late=False)]},
    logs=[_ran(0)],
    says=[],
)
@settings(max_examples=60, deadline=None)
def test_a_server_has_what_it_is_sent_where_it_is_here(
    logs: list[Ran],
    says: list[AnnotationEvent],
    first: tuple[int, int],
    also: list[Also],
    lost: frozenset[int],
    imports: bool,
    pulls: bool,
    parts: list[frozenset[int]],
    beside: list[tuple[int, Ran]],
    said_beside: list[tuple[int, AnnotationEvent]],
    loses: tuple[int, int, str] | None,
) -> None:
    """By the index of each: the project of all that the server has from this machine, in an account, and what that
    project is tagged. Some logs and words may come after a first push. Of a conversation there may be more here than
    this machine's log, or no such log, and less there: each copy says something else of where it ran. What a push
    names is right as well, once somebody says which project it is in here; but for one that the server has something
    else in place of, and is told nothing about. So it is where only the siftd.db here says that, once it is imported.
    It holds nothing back that would be.

    So it knows of any part of the copies which projects an index of these has the conversations in."""
    with workdir() as root:
        own = {"vectors_dir": root / "vectors", "config_path": root / "config.toml", "legacy_db": root / "siftd.db"}
        here = CallContext(root / "index.db", root / "vault", root / "annotations", device="laptop", **own)
        server = {"accounts_dir": root / "accounts", "device": "work", "vectors_dir": root / "work-vectors"}
        server["legacy_db"] = root / "none.db"
        there = CallContext(root / "work.db", root / "work", root / "work-annotations", **(own | server))
        work, laptop = Store(*account_dirs(root / "accounts", "ada"), "work"), own_store(here)
        remote = Remote("work", "https://work.example", ("api",), {}, "[auth]")
        of = [logs[one.of % len(logs)] for one in also]
        also = [
            replace(one, ran=replace(one.ran, n=ran.n, parent=ran.parent)) for one, ran in zip(also, of, strict=True)
        ]

        def read(ctx: CallContext) -> dict[str, tuple[str | None, bool, bool]]:
            """Each conversation of an index, by its reference: the project, whether it has the tag of ``api``, and
            whether that it is in this one is more than a guess."""
            update_index_of(ctx)
            with contextlib.closing(sqlite3.connect(ctx.index_path)) as conn:
                rows = conn.execute(
                    "SELECT canonical_ref, project, EXISTS (SELECT 1 FROM session_tags t WHERE t.session_id = s.id "
                    "AND t.tag = 'flag'), project_by FROM sessions s"
                ).fetchall()
            return {ref: (project, bool(flagged), by in KNOWN) for ref, project, flagged, by in rows}

        def not_here(device: str) -> set[str]:
            """The conversations of which the server has something of ``device`` that is not here."""
            logs = (log for log, at in work.held(device).items() if "/" in log and not laptop.holds(device, log, at))
            return {session_id(conversation_named(source_of(log))) for log in logs}

        def is_right(ref: str, theirs: dict[str, Any], mine: dict[str, Any]) -> bool:
            (project, _, is_known), (own, _, known_here) = theirs[ref], mine[ref]
            return (project == own or (project is None and own != "api")) and (is_known or not known_here)

        def if_all_went() -> dict[str, tuple[str | None, bool, bool]]:
            """What the server would have, had it been sent all that is known to be in its project here."""
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                for folder in ("vault", "annotations", "accounts"):
                    shutil.copytree(root / folder, Path(tmp, folder))
                logs, conversations, _ = captured_logs(
                    root / "index.db", root / "vault", root / "annotations", "laptop"
                )
                every = choose(logs, conversations, remote.push, device="laptop", server="work").chosen
                sent_to = Store(*account_dirs(Path(tmp, "accounts"), "ada"), "work")
                push(Store(Path(tmp, "vault"), Path(tmp, "annotations"), "laptop"), sent_to, every)
                return read(replace(there, index_path=Path(tmp, "work.db"), accounts_dir=Path(tmp, "accounts")))

        def pushed() -> list[Astray]:
            """What a push names. All else that the server has then, it has as it is here, and knows so. Nothing goes
            only by what it says that other machines said."""
            mine, may_go = read(here), None
            unheard = Store(work.vault, root / f"unheard-{len(list(root.glob('unheard-*')))}", "work")
            if work.said("bench", ANNOTATIONS):
                shutil.copytree(work.annotations, unheard.annotations, ignore=shutil.ignore_patterns("bench.jsonl"))
                may_go = push_to(here, remote, unheard, dry_run=True).choice
            done = push_to(here, remote, work)
            assert (choice := done.choice) is not None
            assert may_go is None or choice.chosen.logs <= may_go.chosen.logs
            theirs, stray = read(there), {one.id: one for one in choice.stray}
            held_back = {one.id for one in (*choice.would_stray, *choice.guesses)}
            left_out = {session_id(conversation_named(source_of(one.log))) for one in done.left_out}
            assert left_out.isdisjoint(stray.keys() | held_back), "a push says one thing of each"
            gone = {line for on in work.erased_by() for line in work.said(on, ERASURES)}
            gone -= {line for on in laptop.erased_by() for line in laptop.said(on, ERASURES)}
            lacks = [log for log, at in work.held("laptop").items() if at.whole is not None]
            unsure = bool(not_here("laptop") or not_here("bench") or gone or lacks)
            assert unsure or all(one.is_known for one in (*choice.would_stray, *choice.stray))
            of_bench = {session_id(conversation_named(at.source)) for at in Reader(work.vault).sources(device="bench")}
            if choice.would_stray and not (unsure or work.said("bench", ANNOTATIONS)):
                would, refs = if_all_went(), {session_id(ref): ref for ref in mine}
                assert any(one.id in of_bench or not is_right(refs[one.id], would, mine) for one in choice.would_stray)
            assert all(flagged == (project == "api") for project, flagged, _ in theirs.values())
            from_here = {conversation_named(at.source): at for at in Reader(work.vault).sources(device="laptop")}
            settled.clear()
            for ref in from_here.keys() & theirs.keys() & mine.keys():
                sid, right = session_id(ref), is_right(ref, theirs, mine)
                settled.update({sid} - stray.keys() - held_back - left_out)
                assert right or sid in stray.keys() | held_back | left_out
                assert not right or sid not in stray or unsure or sid in of_bench
            assert stray.keys() <= {*map(session_id, from_here)}
            return [*choice.would_stray, *choice.stray]

        flag = AnnotationEvent(project_ref("api"), "flag", "present", "2026-04-02T11:00:00Z", "ada")
        append_annotations(here.annotations_dir, "laptop", [flag])
        if in_old := {one.ran.ref: one.ran for one in also if one.what == "a siftd.db"}:
            _write_old_database(root / "siftd.db", in_old.values())

        settled = set[str]()  # those the server has where they are, and knows it

        def others_come(when: int) -> None:
            """What ran on another machine moves nothing that the server knew of what is from here."""
            if ran_there := [ran for at, ran in beside if at == when]:
                known = {ref: at for ref, at in read(there).items() if at[2] and session_id(ref) in settled}
                for ran in ran_there:
                    ran.capture(root / "logs", work.vault, "bench")
                now = read(there)
                assert {ref: now[ref] for ref in known} == known
            append_annotations(work.annotations, "bench", [line for at, line in said_beside if at == when])
            if loses is not None and loses[0] == when:
                _lose(work, laptop, logs[loses[1] % len(logs)], loses[2], root)

        named: list[Astray] = []
        for late, some, words in (
            (False, logs[: first[0]], says[: first[1]]),
            (True, logs[first[0] :], says[first[1] :]),
        ):
            others_come(int(late))
            for ran in (ran for ran in some if ran.n not in lost):
                ran.capture(root / "logs", here.vault_dir, "laptop")
            for one, ran in ((one, ran) for one, ran in zip(also, of, strict=True) if one.late == late):
                one.comes(root, here.vault_dir, work.vault, ran)
            append_annotations(here.annotations_dir, "laptop", words)
            if late and pulls:
                pull(laptop, work, sent_some="work")
            if late and imports and in_old:
                update_index_of(here)
                import_old_database(here)
            named = pushed()
        others_come(2)
        named = pushed()
        by_old = {one.id for one in named if one.by_old_database and one.is_known}
        if by_old and not said_beside:  # which the server may go by: then a person says it, also after an import
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                for folder in ("vault", "annotations", "accounts"):
                    shutil.copytree(root / folder, Path(tmp, folder))
                stores = {"vault_dir": Path(tmp, "vault"), "annotations_dir": Path(tmp, "annotations")}
                after = replace(here, index_path=Path(tmp, "index.db"), **stores)
                update_index_of(after)
                import_old_database(after)
                update_index_of(after)
                done = push_to(after, remote, Store(*account_dirs(Path(tmp, "accounts"), "ada"), "work")).choice
                assert done is not None and by_old.isdisjoint(one.id for one in (*done.would_stray, *done.stray))
        event(f"names {len(named)}")
        event(f"names one that nobody here can know of: {any(not one.is_known for one in named)}")
        target(float(min(len(named), 3)), label="conversations that a push names")
        refs = {session_id(ran.ref): ran.ref for ran in logs}
        for minute in range(len(logs)):  # What goes then may say something of the folder of another one.
            lines = [
                AnnotationEvent.placing(refs[one.id], one.project, at=f"2026-04-03T12:{minute:02d}:00Z", by="ada")
                for one in named
                if one.project is not None
            ]
            append_annotations(here.annotations_dir, "laptop", lines)
            named = pushed() if lines else named
        assert all(one.project is None or one.id in not_here("laptop") for one in named)

        for number, part in enumerate(parts if here.vault_dir.is_dir() else ()):
            update_index_of(here)
            _, ours, copies = captured_logs(here.index_path, here.vault_dir, here.annotations_dir, "laptop")
            has, places = _index_of_a_part(here, root / f"part-{number}", part)
            places = {ref: at for ref, at in places.items() if ref in ours}  # not one that was erased
            assert copies.places(has, Said.of(read_annotations(here.annotations_dir)), device="work") == places
