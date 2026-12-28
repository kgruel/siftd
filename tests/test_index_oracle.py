"""Hypothesis Nuke-the-Index & Incremental-Equals-Full stateful oracle.

Drives real durable subsystems (rawcask Vault across multiple devices, per-device
annotations logs with normal/equal/skewed timestamps, a real v16 SQLite ``siftd.db``,
and isolated ``pricing.toml`` overrides) through arbitrary sequences of mutations,
live tag edits, incremental ``update_index`` calls, and full nuke-and-rebuild steps,
on a machine of one's own and on a server whose accounts come and go, break and are mended.
Asserts that every synced live index matches a cold ``rebuild_index`` row-for-row
across all catalog, FTS, and metadata tables as well as the public read API.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal
from unittest.mock import patch
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from harnesslog.decoders import aider, claude_code, codex_cli, pi_roam
from harnesslog.tree import ContentBlock, Conversation, Prompt, Response, ToolCall, Usage
from hypothesis import event, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, precondition, rule
from rawcask import Address, Reader, Vault, VaultError
from rawcask.address import disk_name
from verify.helpers import (
    LOG_DAMAGES,
    STORE_DAMAGES,
    HeldBuild,
    RoamSession,
    damage_account,
    damage_store,
    seed_topic_vault,
    vault_clock,
)

from siftd.annotations import AnnotationEvent, append_annotation, append_annotations, read_device_log
from siftd.capture import HostFacts, capture_source, erase_source, erase_sources
from siftd.capture.exchange import Store, log_of, pull
from siftd.capture.vault import erasure_logs, note_received, received_logs, spread_erasures
from siftd.ids import (
    OLD_ROWS,
    canonical_sid,
    folder_ref,
    imported_ref,
    imported_source,
    project_ref,
    repository_ref,
    session_id,
    session_ref,
    session_with_agents,
)
from siftd.index import StoresGoneError
from siftd.index.changes import erased_refs_for, parse_inc_state, source_fingerprints_from_state, source_key
from siftd.index.fingerprints import scan_vault_fingerprints
from siftd.index.ledger import UNNAMED
from siftd.index.query import (
    get_atlas,
    get_conversation_detail,
    get_conversation_files,
    get_index_state,
    get_related,
    get_stats,
    get_stats_economy,
    list_conversations,
    list_tags,
    list_workspaces,
    logs_not_in,
    search_index,
)
from siftd.index.rebuild import ERASED_UP_TO, HAD_LOGS, KEPT_OUT, kept_out, meta_by, rebuild_index, told_to_erase
from siftd.index.schema import open_index_ro, open_index_rw
from siftd.index.tagmut import apply_tag_mutation, if_said_of, say_project, tag_project
from siftd.index.update import update_index
from siftd.legacy.reader import LegacySession, LegacyTag
from siftd.paths import account_dirs, list_accounts
from siftd.surface.backup import back_up
from siftd.surface.importing import OldImport, import_old_database
from siftd.surface.ops import CallContext

V16_SCHEMA = Path(__file__).parent / "fixtures" / "schemas" / "v16.sql"
PEOPLE = ("ada@example.org", "Bob B")  # who may have an account; the old database knows zoë too
SERVER = "hub"  # the device name the server writes its own tags under
DEVICES = ("laptop", "bench", "homelab")
ANN_DEVICES = ("laptop", "bench", "homelab", "phone")
# The last four are worktrees: each is called by what the others, or its remote, say of it.
WORKSPACES = (
    *("/work/alpha", "/work/beta", "/work/gamma", "/work/alpha/.claude/worktrees/w1", "/work/gamma/.worktrees/w2"),
    *("/home/ada/.subtask/workspaces/-work-beta--1", "/home/ada/.subtask/workspaces/-work-delta--2"),
)
REMOTES = (
    "git@example:org/alpha-a.git",
    "git@example:org/alpha-b.git",
    "git@example:org/beta.git",
    "git@example:org/gamma.git",
    None,
)
BRANCHES = ("main", "feat/inc", "fix/peer", None)
PROJECTS = ("alpha", "beta", "delta", "one work", None)  # two that folders give by themselves; None takes one back
# What lines about projects are about, besides conversations: folders and addresses, some inside others.
PLACES = (
    *map(folder_ref, ("/work", "/work/alpha", "/work/alpha/.claude", "/work/gamma/.worktrees/w2", "/home/ada", "/")),
    *map(repository_ref, ("example", "example/org", "example/org/alpha-a", "example/org/beta")),
)
TAGS = (
    "bug",
    "perf",
    "ship",
    "legacy-seed",
    "siftd:derivative",
    "siftd:warmup",
    "siftd:suggestion",
    "siftd:unanswered",
)
# What a session opens with before its first full turn: a command alone says nothing, the others are set aside.
OPENS = (
    "<command-name>/clear</command-name>",
    "Warmup",
    "Which lock does the ingest hold",
    "[SUGGESTION MODE: Suggest what the user might type.] Reply with ONLY the suggestion, no quotes or explanation.",
)
# Types no release of harnesslog knows. The last is not formed as a name is, and might be something somebody said.
ODD = ("odd-state", "odd-turn", "an odd thing to say")
# The ways a log is one that nobody can read which bring a log of their own, and what that is captured as.
NEW_LOG_DAMAGES = {
    "log": "claude_code/half",
    "no time": "claude_code/timeless",
    "chunk": "claude_code/chunk",
    "altered chunk": "claude_code/chunk",
    "wrong shape": "claude_code/blob",
    "strange harness": "harness-of-tomorrow/log",
    "old rows": imported_source("session:claude_code/half"),
}
# A text that logs say one like the other, and so much beyond what is kept of them that an account may have two of them.
ECHO, ROOM = "echo " * 40_000, 450_000
LIST_VISIBLE = frozenset({"opening", "harness", "remote", "lineage", "timing", "economy"})

_SIFTD_DATA_TABLES = (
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
    "project_lines",
)
_SIFTD_TABLES = (*_SIFTD_DATA_TABLES, "index_meta")


class _DeterministicEmbedder:
    dim = 12
    identity = "oracle-embed-v1"

    def embed(self, texts: list[str], purpose: str = "document") -> np.ndarray:
        del purpose
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i, text in enumerate(texts):
            for w in re.findall(r"[a-z0-9_]+", text.lower()) or ["empty"]:
                d = hashlib.sha256(w.encode("utf-8")).digest()
                out[i, d[0] % self.dim] += 1.0 if (d[1] & 1) == 0 else -1.0
            norm = float(np.linalg.norm(out[i]))
            if norm > 0:
                out[i] /= norm
            else:
                out[i, 0] = 1.0
        return out


def _sort_key(row: tuple[Any, ...]) -> tuple[str, ...]:
    return tuple("" if v is None else (v.hex() if isinstance(v, bytes) else str(v)) for v in row)


def _dump_tables(index_path: Path, tables: tuple[str, ...]) -> dict[str, list[tuple[Any, ...]]]:
    conn = open_index_ro(index_path)
    try:
        out: dict[str, list[tuple[Any, ...]]] = {}
        for tbl in tables:
            rows = [tuple(r) for r in conn.execute(f"SELECT * FROM {tbl}").fetchall()]
            out[tbl] = sorted(rows, key=_sort_key)
        return out
    finally:
        conn.close()


def dump_normalized_index(index_path: Path, *, ignore_inc_state: bool = False) -> dict[str, list[tuple[Any, ...]]]:
    """Dump all siftd tables, ``searchidx_*`` (incl. vrows/FTS), and ``atlas_cache`` normalized. An ingest that finds
    nothing to change does not note that it looked, as a rebuild does (``vault_as_of``), and one that began before
    something was erased leaves it to the next to see that nothing is left of that. What an index knows from the one
    before it, one made elsewhere does not (``KEPT_OUT``, ``HAD_LOGS``)."""
    conn = open_index_ro(index_path)
    try:
        out: dict[str, list[tuple[Any, ...]]] = {}
        for tbl in _SIFTD_DATA_TABLES:
            rows = [tuple(r) for r in conn.execute(f"SELECT * FROM {tbl}").fetchall()]
            out[tbl] = sorted(rows, key=_sort_key)
        out["index_meta"] = [
            (str(key), str(value))
            for key, value in conn.execute("SELECT key, value FROM index_meta ORDER BY key")
            if key not in ("db_id", "vault_as_of", ERASED_UP_TO, KEPT_OUT, HAD_LOGS)
            and not (ignore_inc_state and key.startswith("inc_state"))
        ]
        out["searchidx_docs"] = [(str(r[0]),) for r in conn.execute("SELECT doc FROM searchidx_docs ORDER BY doc")]
        out["searchidx_units"] = [
            (str(r[0]), str(r[1]), str(r[2]))
            for r in conn.execute(
                "SELECT d.doc, u.anchor, u.text FROM searchidx_units u "
                "JOIN searchidx_docs d ON d.ord = u.doc ORDER BY d.doc, u.anchor, u.text"
            )
        ]
        out["searchidx_chunks"] = [
            (str(r[0]), int(r[1]), str(r[2]), bytes(r[3]), str(r[4]), str(r[5]))
            for r in conn.execute(
                "SELECT d.doc, c.ord, c.kind, c.sha, c.anchors, c.text FROM searchidx_chunks c "
                "JOIN searchidx_docs d ON d.ord = c.doc ORDER BY d.doc, c.ord"
            )
        ]
        out["searchidx_vrows"] = [
            (str(r[0]), str(r[1]), int(r[2]), bytes(r[3]))
            for r in conn.execute(
                "SELECT d.doc, v.space, v.epoch, v.rows FROM searchidx_vrows v "
                "JOIN searchidx_docs d ON d.ord = v.doc ORDER BY d.doc, v.space"
            )
        ]
        out["searchidx_meta"] = [
            (str(r[0]), str(r[1]))
            for r in conn.execute(
                "SELECT key, value FROM searchidx_meta WHERE key NOT IN ('generation', 'holder') ORDER BY key"
            )
        ]
        out["searchidx_fts"] = [
            (str(r[0]), str(r[1]), str(r[2]))
            for r in conn.execute(
                "SELECT d.doc, u.anchor, f.text FROM searchidx_units u "
                "JOIN searchidx_docs d ON d.ord = u.doc "
                "JOIN searchidx_fts f ON f.rowid = u.id ORDER BY d.doc, u.anchor, f.text"
            )
        ]
        out["atlas_cache"] = [
            tuple(r)
            for r in conn.execute(
                "SELECT key, status, model, dimension, built_at, surveyed_at, sheet_digest, sheet_blob, "
                "neighbours_digest, neighbours_blob, meta_json FROM atlas_cache ORDER BY key"
            )
        ]
        return out
    finally:
        conn.close()


def _all_that_is_kept(vault_dir: Path) -> bytes:
    """What every source of a vault holds now that can be read, one after the other, and nothing of what was erased."""
    if not (vault_dir / "vault.json").is_file():
        return b""
    kept, vault = [], Reader(vault_dir)
    for at in vault.sources():
        with contextlib.suppress(VaultError):
            if vault.generation(at).shape != "blob":
                kept += [line.data or b"" for line in vault.lines(at)]
            elif not vault.generation(at).erased:
                kept.append(vault.read(at))
    return b"".join(kept)


def said_of_everything(index_path: Path) -> dict[str, Any]:
    """All that an index says but for where each conversation comes from, and in how many files that is."""
    said: dict[str, Any] = {**dump_normalized_index(index_path), **_snapshot_read_api(index_path)}
    del said["index_meta"]
    counts = {what: count for what, count in said["stats"]["counts"].items() if what != "ingested_files"}
    said["stats"] = {**said["stats"], "counts": counts}
    with contextlib.closing(open_index_ro(index_path)) as conn:
        columns = [name for (name,) in conn.execute("SELECT name FROM pragma_table_info('sessions')")]
    whence = [columns.index(name) for name in ("source_kind", "source_device", "source_ref")]
    said["sessions"] = [tuple(cell for i, cell in enumerate(row) if i not in whence) for row in said["sessions"]]
    return said


def assert_still_says(index_path: Path, said: dict[str, Any]) -> None:
    now = said_of_everything(index_path)
    assert [key for key in said if now[key] != said[key]] == []


class _CutOff(BaseException):
    """What a test stops an import with."""


@contextlib.contextmanager
def _cut_off(after: int) -> Iterator[None]:
    """Whatever is put in a vault after so many comes to nothing, as when the import is killed there."""
    put, left = Vault.put, iter(range(after))

    def until(self: Vault, *args: Any, **kw: Any) -> Any:
        if next(left, None) is None:
            raise _CutOff
        return put(self, *args, **kw)

    with patch.object(Vault, "put", until), contextlib.suppress(_CutOff):
        yield


@contextlib.contextmanager
def _cut_off_lines(after: int, device: str) -> Iterator[None]:
    """Whoever writes down more than so many lines of what people say is killed there. They are ``device``'s, which may
    be another machine, that this one hears of."""
    left = iter(range(after))

    def until(folder: Path, _device: str, events: Iterable[AnnotationEvent]) -> None:
        for one in events:
            if next(left, None) is None:
                raise _CutOff
            append_annotations(folder, device, [one])

    with patch("siftd.index.tagmut.append_annotations", until), contextlib.suppress(_CutOff):
        yield


def _snapshot_read_api(index_path: Path) -> dict[str, Any]:
    rows = list_conversations(index_path, n=0, visible=LIST_VISIBLE)["conversations"]
    sample_sid = rows[0]["id"] if rows else None
    snap: dict[str, Any] = {
        "list": rows,
        "list_ada": list_conversations(index_path, n=0, owner=PEOPLE[0], visible=LIST_VISIBLE),
        "stats": {k: v for k, v in get_stats(index_path).items() if k not in ("db_size_bytes", "db_path")},
        "economy": get_stats_economy(index_path),
        "tags": list_tags(index_path, visible=frozenset({"activity"})),
        "workspaces": list_workspaces(index_path),
        "search": search_index(index_path, "sqlite", mode="fts"),
    }
    if sample_sid is not None:
        snap["detail"] = get_conversation_detail(
            index_path, sample_sid, visible=frozenset({"metrics", "lineage"}), include_tool_content=True
        )
        snap["files"] = get_conversation_files(index_path, sample_sid)
    return snap


def assert_indexes_equal(
    live_path: Path,
    oracle_path: Path,
    *,
    check_read_api: bool = True,
    ignore_inc_state: bool = False,
) -> None:
    """Assert ``live_path`` is clean DELETE-mode SQLite matching ``oracle_path`` table-for-table (and read API)."""
    for suffix in ("-journal", "-wal", "-shm"):
        assert not Path(f"{live_path}{suffix}").exists(), f"stale sidecar left: {live_path}{suffix}"
    conn = open_index_ro(live_path)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
    finally:
        conn.close()
    live_tables = dump_normalized_index(live_path, ignore_inc_state=ignore_inc_state)
    oracle_tables = dump_normalized_index(oracle_path, ignore_inc_state=ignore_inc_state)
    assert live_tables.keys() == oracle_tables.keys()
    for tbl in live_tables:
        assert live_tables[tbl] == oracle_tables[tbl], f"table mismatch: {tbl}"
    if check_read_api:
        live_api = _snapshot_read_api(live_path)
        oracle_api = _snapshot_read_api(oracle_path)
        for key in live_api:
            assert live_api[key] == oracle_api[key], f"read API mismatch: {key}"


def _ulid(kind: str, *parts: object) -> str:
    return "01" + hashlib.sha256(repr((kind, *parts)).encode()).hexdigest()[:24].upper()


def _jsonl(records: list[dict[str, Any]]) -> bytes:
    return b"".join(json.dumps(r, separators=(",", ":")).encode("utf-8") + b"\n" for r in records)


def _claude_log_bytes(
    *,
    sid: str,
    workspace: str,
    day: int,
    hour: int,
    turns: int,
    derivative: bool = False,
    parent_sid: str | None = None,
    agent_id: str | None = None,
    content_sid: str | None = None,
    extra_read_turn0: bool = False,
    turn0_end_sec: int = 30,
    branch: str | None = None,
    opens: str | None = None,
    odd: tuple[str, ...] = (),
    unreadable: bool = False,
) -> bytes:
    who: dict[str, str] = (
        {"sessionId": content_sid or parent_sid, "agentId": agent_id}
        if (parent_sid and agent_id)
        else {"sessionId": content_sid or sid}
    )
    records: list[dict[str, Any]] = []
    if opens is not None:
        records.append(
            {
                "type": "user",
                **who,
                "cwd": workspace,
                "timestamp": f"2026-04-{day:02d}T{hour:02d}:00:00Z",
                "uuid": f"{sid}-opens",
                "message": {"role": "user", "content": opens},
            }
        )
    for t in range(turns):
        t_min = t % 60
        st_at = f"2026-04-{day:02d}T{hour:02d}:{t_min:02d}:00Z"
        en_sec = turn0_end_sec if t == 0 else 30
        en_at = f"2026-04-{day:02d}T{hour:02d}:{t_min:02d}:{en_sec:02d}Z"
        reply_content: list[dict[str, Any]] = [
            {"type": "text", "text": f"Resolved sqlite atlas turn {t} for {sid}"},
        ]
        if t == 0 and extra_read_turn0:
            reply_content.append(
                {
                    "type": "tool_use",
                    "id": f"{sid}-read-{t}",
                    "name": "Read",
                    "input": {"file_path": f"{workspace}/mod.py"},
                }
            )
        if derivative and t == turns - 1:
            reply_content.append(
                {
                    "type": "tool_use",
                    "id": f"{sid}-sh-{t}",
                    "name": "Bash",
                    "input": {"command": "siftd search sqlite"},
                }
            )
        user_rec: dict[str, Any] = {
            "type": "user",
            **who,
            "cwd": workspace,
            "timestamp": st_at,
            "uuid": f"{sid}-u{t}",
            "message": {"role": "user", "content": [{"type": "text", "text": f"Investigate sqlite {sid} turn {t}"}]},
        }
        if branch is not None:
            user_rec["gitBranch"] = branch
        records.append(user_rec)
        records.append(
            {
                "type": "assistant",
                **who,
                "cwd": workspace,
                "timestamp": en_at,
                "uuid": f"{sid}-a{t}",
                "message": {
                    "id": f"{sid}-m{t}",
                    "role": "assistant",
                    "model": "claude-sonnet-4-5-20250929",
                    "content": reply_content,
                    "usage": {"input_tokens": 120 + t * 10, "output_tokens": 25 + t},
                },
            }
        )
    records.extend({"type": kind, **who} for kind in odd)
    if unreadable:  # Half of a surrogate pair is JSON, and nothing that a table can hold.
        said = {"message": {"role": "user", "content": "half \ud800"}, "uuid": f"{sid}-half"}
        records.append({"type": "user", **who, "cwd": workspace, "timestamp": "2026-04-30T00:00:00Z", **said})
    return _jsonl(records)


def _codex_log_bytes(
    *,
    sid: str,
    workspace: str,
    day: int,
    hour: int,
    turns: int,
    derivative: bool = False,
) -> bytes:
    def _item(at: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {"type": "response_item", "timestamp": at, "payload": payload}

    records: list[dict[str, Any]] = [
        {
            "type": "session_meta",
            "timestamp": f"2026-04-{day:02d}T{hour:02d}:00:00Z",
            "payload": {"id": sid, "cwd": workspace},
        },
        {"type": "turn_context", "timestamp": f"2026-04-{day:02d}T{hour:02d}:00:00Z", "payload": {"model": "gpt-5"}},
    ]
    for t in range(turns):
        t_min = t % 60
        st_at = f"2026-04-{day:02d}T{hour:02d}:{t_min:02d}:00Z"
        en_at = f"2026-04-{day:02d}T{hour:02d}:{t_min:02d}:30Z"
        records.append(
            _item(
                st_at,
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": f"Codex sqlite {sid} turn {t}"}],
                },
            )
        )
        records.append(
            _item(
                en_at,
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": f"Codex atlas done {sid} turn {t}"}],
                },
            )
        )
        if derivative and t == turns - 1:
            records.append(
                _item(
                    en_at,
                    {
                        "type": "function_call",
                        "name": "shell_command",
                        "arguments": json.dumps({"command": "siftd search codex"}),
                        "call_id": f"call-{t}",
                    },
                )
            )
        records.append(
            {
                "type": "event_msg",
                "timestamp": en_at,
                "payload": {
                    "type": "token_count",
                    "info": {"last_token_usage": {"input_tokens": 100 + t, "output_tokens": 20 + t}},
                },
            }
        )
    return _jsonl(records)


_AIDER_LINES = 8  # that each session has of it, the second of which begins it


def _aider_text(num_sessions: int, *, base_day: int = 15, topic: str = "aider sqlite") -> str:
    blocks: list[str] = []
    for idx in range(num_sessions):
        hour = 14 + idx
        blocks.append(
            f"\n# aider chat started at 2025-07-{base_day:02d} {hour:02d}:32:01\n\n"
            f"#### investigate {topic} part {idx}\n\n"
            f"Resolved {topic} session {idx} cleanly.\n\n"
            f"> Tokens: {1 + idx}.0k sent, 200 received. Cost: $0.0{1 + idx}\n"
        )
    return "".join(blocks)


@dataclass
class _VaultCopy:
    device: str
    origin: str
    source: str
    path: Path
    turns: int
    git_remote: str | None
    branch: str | None
    extra_read_turn0: bool = False
    turn0_end_sec: int = 30
    erased_whole: bool = False


@dataclass
class _VaultSession:
    sid: str
    harness: Literal["claude_code", "codex_cli"]
    workspace: str
    day: int
    hour: int
    derivative: bool = False
    parent_sid: str | None = None
    agent_id: str | None = None
    content_sid: str | None = None
    opens: str | None = None
    odd: tuple[str, ...] = ()  # the types of records at its end that harnesslog does not know
    unreadable: bool = False  # whether its last record is one that nobody can read
    copies: dict[tuple[str, str], _VaultCopy] = field(default_factory=dict)

    @property
    def canonical_ref(self) -> str:
        return session_ref(self.harness, self.sid)

    @property
    def legacy_external_id(self) -> str:
        if self.parent_sid and self.agent_id:
            return f"{self.harness}::{self.parent_sid}::agent::{self.agent_id}"
        return f"{self.harness}::{self.sid}"

    @property
    def first_turn(self) -> tuple[str, str]:
        """What its log says of its first full turn, if it has one."""
        if self.harness == "codex_cli":
            return f"Codex sqlite {self.sid} turn 0", f"Codex atlas done {self.sid} turn 0"
        return f"Investigate sqlite {self.sid} turn 0", f"Resolved sqlite atlas turn 0 for {self.sid}"

    def rel_log_path(self) -> Path:
        if self.harness == "codex_cli":
            return Path(
                "sessions",
                "2026",
                "04",
                f"{self.day:02d}",
                f"rollout-2026-04-{self.day:02d}T{self.hour:02d}-00-00-{self.sid}.jsonl",
            )
        if self.parent_sid and self.agent_id:
            return Path("projects", "-work", self.parent_sid, "subagents", f"agent-{self.agent_id}.jsonl")
        return Path("projects", "-work", f"{self.sid}.jsonl")


@dataclass
class _AiderCopy:
    device: str
    source: str
    path: Path
    num_sessions: int
    erased_whole: bool = False
    erased_indexed: bool = False


@dataclass
class _Store:
    """One store of durable files, and what the model knows is in it: this machine's own, or an account's."""

    name: str | None
    vault_dir: Path
    ann_dir: Path
    vault_sessions: dict[str, _VaultSession] = field(default_factory=dict)
    aider_copies: list[_AiderCopy] = field(default_factory=list)
    shared_aider_by_dev: dict[str, _AiderCopy] = field(default_factory=dict)
    v_parent_added: bool = False
    #: One more log each that nobody can read, by what ails it: the device that has it, and what takes it away.
    damaged: dict[str, tuple[str, Callable[[], None]]] = field(default_factory=dict)
    damaged_and_erased: set[str] = field(default_factory=set)


def in_a_store(**strategies: Any) -> Callable[[Callable[..., None]], Any]:
    """A rule that acts in a drawn store: an account's when it is there, else this machine's own. The rules with a
    precondition about what is held act where the last of these did."""

    def acting(act: Callable[..., None]) -> Any:
        def act_there(self: NukeIndexMachine, whose: str | None, **drawn: Any) -> None:
            self.here = self.stores.get(whose, self.stores[None])
            act(self, **drawn)

        act_there.__name__ = act.__name__
        return rule(whose=st.sampled_from((None, *PEOPLE)), **strategies)(act_there)

    return acting


class NukeIndexMachine(RuleBasedStateMachine):
    """Stateful oracle asserting incremental ``update_index`` and nuke-and-rebuild equal cold ``rebuild_index``."""

    here: _Store

    def __init__(self) -> None:
        super().__init__()
        self._tmp = tempfile.TemporaryDirectory(prefix="siftd_oracle_")
        self.root = Path(self._tmp.name)
        self._prev_xdg_config = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(self.root / "xdg_config")

        self.accounts_dir = self.root / "accounts"  # not there on a machine of one's own
        self.here = _Store(None, self.root / "vault", self.root / "annotations")
        self.stores: dict[str | None, _Store] = {None: self.here}
        self.broken: dict[str, tuple[_Store, Callable[[], None]]] = {}  # accounts nobody can read, and what mends each
        self.legacy_db: Path | None = None
        self.index_path = self.root / "index.db"
        self.oracle_path = self.root / "oracle.db"
        self.pricing_path = self.root / "xdg_config" / "siftd" / "pricing.toml"
        self.shared_aider_path = self.root / "shared_aider" / "proj" / ".aider.chat.history.md"

        self.roam = RoamSession(self.root / "pis" / "default" / "workers", "roam", folder="/work/alpha")
        self.roam_agents = [1]

        self.synced = False
        self._inc_state_dropped = False
        self._oracle_checked = False
        self.other_build: HeldBuild | None = None
        self.other_ends_after = 0
        self.legacy_conv_ids: list[str] = []
        self.legacy_ext_ids: set[str] = set()
        self.known_refs: list[str] = []
        self.sid_of: dict[str, str] = {}  # of every log there ever was, by its name in a vault
        self.next_seq = 1
        self._room = patch("siftd.index.fingerprints.BESIDES", ROOM)
        self._room.start()
        self.now = 1_750_000_000.0  # and a second later after every step
        self._clock = vault_clock(lambda: self.now)
        self._clock.start()

    def teardown(self) -> None:
        if self.other_build is not None:
            with contextlib.suppress(StoresGoneError):
                self.other_build.go_on()
        self._room.stop()
        self._clock.stop()
        for _store, mend in self.broken.values():
            mend()
        if self._prev_xdg_config is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self._prev_xdg_config
        self._tmp.cleanup()

    def _bump_seq(self) -> int:
        val = self.next_seq
        self.next_seq += 1
        return val

    def _init_legacy_db(self) -> None:
        assert self.legacy_db is not None
        conn = sqlite3.connect(self.legacy_db)
        try:
            conn.execute("PRAGMA synchronous = OFF")
            conn.executescript(f"BEGIN; {V16_SCHEMA.read_text(encoding='utf-8')} COMMIT;")
            conn.executemany(
                "INSERT INTO harnesses (id, name, source) VALUES (?, ?, ?)",
                [
                    (_ulid("harness", "claude_code"), "claude_code", "anthropic"),
                    (_ulid("harness", "codex_cli"), "codex_cli", "openai"),
                    (_ulid("harness", "aider"), "aider", "multi"),
                ],
            )
            conn.executemany(
                "INSERT INTO tools (id, name) VALUES (?, ?)",
                [(_ulid("tool", "file.read"), "file.read"), (_ulid("tool", "shell.execute"), "shell.execute")],
            )
            conn.executemany(
                "INSERT INTO models (id, raw_name, name) VALUES (?, ?, ?)",
                [
                    (
                        _ulid("model", "claude-sonnet-4-5-20250929"),
                        "claude-sonnet-4-5-20250929",
                        "claude-sonnet-4-5-20250929",
                    ),
                    (_ulid("model", "gpt-5"), "gpt-5", "gpt-5"),
                ],
            )
            conn.executemany(
                "INSERT INTO tags (id, name, created_at) VALUES (?, ?, '2025-01-01T00:00:00Z')",
                [(_ulid("tag", t), t) for t in ("legacy-seed", "bug", "perf", "ship")],
            )
            conn.commit()
        finally:
            conn.close()

    def _insert_legacy_conv(
        self,
        conn: sqlite3.Connection,
        *,
        harness: str,
        external_id: str,
        workspace: str,
        day: int,
        hour: int,
        owner: str | None,
        tag: str | None,
        branch: str | None = "main",
        said: tuple[str, str] | None = None,
    ) -> str:
        """``said`` is a prompt and its reply that the log has too, as siftd 0.17 took them from there; without it, what
        is said is in no log, and is in no other text either: one id may begin with another."""
        seq = self._bump_seq()
        prompt, reply = said or (f"Legacy sqlite prompt {external_id}.", f"Legacy atlas answer {external_id}.")
        names: tuple[str | None, str | None] = (f"old-{seq}.p", f"old-{seq}.r")
        if said is not None:
            sid = canonical_sid(harness, external_id)
            names = (f"claude_code::{sid}-u0", f"claude_code::{sid}-a0") if harness == "claude_code" else (None, None)
        cid = _ulid("conv", external_id, seq)
        wid = _ulid("ws", workspace)
        model = "claude-sonnet-4-5-20250929" if harness == "claude_code" else "gpt-5"
        mid = _ulid("model", model)
        st_at = f"2026-04-{day:02d}T{hour:02d}:00:00Z"
        en_at = f"2026-04-{day:02d}T{hour:02d}:{'00' if said is not None else '01'}:30Z"
        conn.execute(
            "INSERT OR IGNORE INTO workspaces (id, path, discovered_at) VALUES (?, ?, ?)",
            (wid, workspace, st_at),
        )
        conn.execute(
            "INSERT INTO conversations (id, external_id, harness_id, workspace_id, branch, started_at, ended_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cid, external_id, _ulid("harness", harness), wid, branch, st_at, en_at),
        )
        pid = _ulid("ev", cid, "p0")
        rid = _ulid("ev", cid, "r0")
        conn.execute(
            "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
            "VALUES (?, 'prompt', ?, NULL, ?, ?, 0)",
            (pid, cid, names[0], st_at),
        )
        conn.execute(
            "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
            "VALUES (?, 'response', ?, ?, ?, ?, 1)",
            (rid, cid, pid, names[1], en_at),
        )
        conn.execute(
            "INSERT INTO event_content (id, event_id, block_index, block_type, content) VALUES (?, ?, 0, 'text', ?)",
            (_ulid("ec", pid), pid, json.dumps({"text": prompt})),
        )
        conn.execute(
            "INSERT INTO event_content (id, event_id, block_index, block_type, content) VALUES (?, ?, 0, 'text', ?)",
            (_ulid("ec", rid), rid, json.dumps({"text": reply})),
        )
        conn.execute(
            "INSERT INTO event_response (event_id, model_id, input_tokens, output_tokens) VALUES (?, ?, 110, 30)",
            (rid, mid),
        )
        if owner is not None:
            conn.execute(
                "INSERT OR REPLACE INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES (?, ?, ?)",
                (cid, owner, st_at),
            )
        if tag is not None:
            tid = _ulid("tag", tag)
            conn.execute(
                "INSERT OR IGNORE INTO tags (id, name, created_at) VALUES (?, ?, '2025-01-01T00:00:00Z')",
                (tid, tag),
            )
            conn.execute(
                "INSERT OR REPLACE INTO tag_assignments (id, target_kind, target_id, tag_id, applied_at) "
                "VALUES (?, 'conversation', ?, ?, ?)",
                (_ulid("ta", cid, tag), cid, tid, st_at),
            )
        self.legacy_conv_ids.append(cid)
        self.legacy_ext_ids.add(external_id)
        cref = session_ref(harness, canonical_sid(harness, external_id))
        if cref not in self.known_refs:
            self.known_refs.append(cref)
        return cid

    def _write_and_capture_copy(
        self,
        sess: _VaultSession,
        *,
        device: str,
        origin: str,
        turns: int,
        git_remote: str | None,
        branch: str | None,
        extra_read_turn0: bool = False,
        turn0_end_sec: int = 30,
    ) -> _VaultCopy:
        path = self.root / "logs" / (self.here.name or "own") / origin / device / sess.rel_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        if sess.harness == "codex_cli":
            raw = _codex_log_bytes(
                sid=sess.sid,
                workspace=sess.workspace,
                day=sess.day,
                hour=sess.hour,
                turns=turns,
                derivative=sess.derivative,
            )
            harness_obj = codex_cli.HARNESS
        else:
            raw = _claude_log_bytes(
                sid=sess.sid,
                workspace=sess.workspace,
                day=sess.day,
                hour=sess.hour,
                turns=turns,
                derivative=sess.derivative,
                parent_sid=sess.parent_sid,
                agent_id=sess.agent_id,
                content_sid=sess.content_sid,
                extra_read_turn0=extra_read_turn0,
                turn0_end_sec=turn0_end_sec,
                branch=branch,
                opens=sess.opens,
                odd=sess.odd,
                unreadable=sess.unreadable,
            )
            harness_obj = claude_code.HARNESS
        path.write_bytes(raw)
        vault = Vault(self.here.vault_dir, device)
        cap = capture_source(
            vault,
            harness_obj,
            path,
            host_facts=HostFacts(git_remote=git_remote, branch=branch),
            force=True,
        )
        copy = _VaultCopy(
            device=device,
            origin=origin,
            source=cap.source,
            path=path,
            turns=turns,
            git_remote=git_remote,
            branch=branch,
            extra_read_turn0=extra_read_turn0,
            turn0_end_sec=turn0_end_sec,
            erased_whole=False,
        )
        sess.copies[(device, origin)] = copy
        self.sid_of[cap.source] = sess.sid
        if sess.canonical_ref not in self.known_refs:
            self.known_refs.append(sess.canonical_ref)
        return copy

    def _capture_shared_aider(
        self,
        device: str,
        num_sessions: int,
        *,
        topic: str = "aider sqlite",
        branch: str | None = None,
    ) -> _AiderCopy:
        self.shared_aider_path.parent.mkdir(parents=True, exist_ok=True)
        self.shared_aider_path.write_text(_aider_text(num_sessions, topic=topic), encoding="utf-8")
        vault = Vault(self.here.vault_dir, device)
        cap = capture_source(
            vault,
            aider.HARNESS,
            self.shared_aider_path,
            host_facts=HostFacts(branch=branch, tz=ZoneInfo("UTC")),
            force=True,
        )
        copy = _AiderCopy(device=device, source=cap.source, path=self.shared_aider_path, num_sessions=num_sessions)
        prev = self.here.shared_aider_by_dev.get(device)
        self.here.shared_aider_by_dev[device] = copy
        if prev is not None and prev in self.here.aider_copies:
            self.here.aider_copies[self.here.aider_copies.index(prev)] = copy
        else:
            self.here.aider_copies.append(copy)
        return copy

    def _shared_aider_id(self, nth: int) -> str:
        """What siftd.db calls one session of the file that several machines have at the same path."""
        digest = hashlib.sha256(str(self.shared_aider_path.resolve()).encode()).hexdigest()[:12]
        return f"aider::{digest}::2025-07-15 {14 + nth:02d}:32:01"

    def _rebuild_into(self, path: Path) -> None:
        rebuild_index(
            index_path=path,
            vault_dir=self.stores[None].vault_dir,
            annotations_dir=self.stores[None].ann_dir,
            accounts_dir=self.accounts_dir,
            device=SERVER,
            legacy_db=self.legacy_db,
            build_atlas=False,
        )

    def _make_the_oracle(self) -> None:
        """An index made anew elsewhere, which knows of what is gone from the vaults what the one that stands does."""
        rebuild_index(index_path=self.oracle_path, build_atlas=False)
        knows = {key: value for key, value in meta_by(self.index_path).items() if key in (KEPT_OUT, HAD_LOGS)}
        with contextlib.closing(open_index_rw(self.oracle_path)) as conn, conn:
            conn.executemany("INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)", knows.items())
        self._rebuild_into(self.oracle_path)
        assert meta_by(self.oracle_path)[KEPT_OUT] == knows[KEPT_OUT]

    @initialize(
        mode=st.sampled_from(["vault_only", "vault_and_legacy", "imported", "imported_and_put_away"]),
        server=st.booleans(),
        cut_after=st.sampled_from([None, 1, 2]),
        a_line_gone=st.booleans(),
    )
    def seed_initial(self, mode: str, server: bool, cut_after: int | None, a_line_gone: bool) -> None:
        if server:
            self.accounts_dir.mkdir()
        if mode != "vault_only":
            self.legacy_db = self.root / "siftd.db"
            self._init_legacy_db()
        else:
            self.legacy_db = None

        self._seed_store()
        if self.legacy_db is not None:
            self._seed_legacy()
        if a_line_gone:  # of a session that siftd.db has more of: nobody can tell from what it lacks what was erased
            [copy] = self.here.vault_sessions["v_shadow"].copies.values()
            line = Address(copy.device, copy.source, 1, 1)
            erase_source(Vault(self.here.vault_dir, copy.device), line, reason="oracle: erase the first line")
        self._rebuild_into(self.index_path)
        self.synced = True
        self._inc_state_dropped = False
        self._oracle_checked = True
        if server:
            self._push_first(PEOPLE[0], "git@example:org/alpha-b.git", sync_now=True)
        if mode.startswith("imported"):
            self._import_and_compare(cut_after, ingest_then=False, put_away=mode == "imported_and_put_away")

    @rule(whose=st.sampled_from(PEOPLE), remote=st.sampled_from(REMOTES), sync_now=st.sampled_from([True, True, False]))
    def account_appears(self, whose: str, remote: str | None, sync_now: bool) -> None:
        if whose not in self.stores and whose not in self.broken:
            self._push_first(whose, remote, sync_now=sync_now)

    def _push_first(self, whose: str, remote: str | None, *, sync_now: bool) -> None:
        """Somebody's first push: copies of sessions this server holds of its own, under the same device names and
        folders. The first account makes a server of the machine, which is another index; no later one does."""
        a_server_already = self.accounts_dir.is_dir()
        self.here = self.stores[whose] = _Store(whose, *account_dirs(self.accounts_dir, whose))
        for sid, turns in (("v_shadow", 2), ("v_shadow.ac1", 1), ("v_parent.ac0", 1), ("v_quiet_free", 0)):
            parent, _, agent = sid.partition(".")
            sess = _VaultSession(
                sid=sid,
                harness="claude_code",
                workspace="/work/alpha",
                day=3,
                hour=turns,
                parent_sid=parent if agent else None,
                agent_id=agent or None,
                opens=None if turns else OPENS[0],
                odd=ODD[:2] if sid == "v_shadow" else (),
            )
            self.here.vault_sessions[sid] = sess
            self._write_and_capture_copy(
                sess, device="laptop", origin="origin", turns=turns, git_remote=remote, branch="main"
            )
        self._capture_shared_aider("laptop", 1)
        self._finish_durable_change(sync_now, only_new=a_server_already)

    @precondition(lambda self: len(self.stores) + len(self.broken) > 1)
    @rule(pick=st.integers(0, 30), sync_now=st.sampled_from([True, True, False]))
    def account_vanishes(self, pick: int, sync_now: bool) -> None:
        there = [name for name in (*self.stores, *self.broken) if name is not None]
        gone = there[pick % len(there)]
        if gone in self.broken:
            self.broken.pop(gone)[1]()
        self.stores.pop(gone, None)
        vault, _annotations = account_dirs(self.accounts_dir, gone)
        shutil.rmtree(vault.parent)
        self.here = self.stores[None]
        self._finish_durable_change(sync_now)

    @precondition(lambda self: len(self.stores) > 1)
    @rule(pick=st.integers(0, 30), how=st.sampled_from(STORE_DAMAGES), sync_now=st.sampled_from([True, True, False]))
    def account_breaks(self, pick: int, how: str, sync_now: bool) -> None:
        """Its rows leave the index that stands, and nobody else's are read again."""
        name = [name for name in self.stores if name is not None][pick % (len(self.stores) - 1)]
        self.broken[name] = self.stores.pop(name), damage_account(self.accounts_dir, name, how)
        self.here = self.stores[None]
        self._finish_durable_change(sync_now, only_new=True)

    @precondition(lambda self: self.broken)
    @rule(pick=st.integers(0, 30), sync_now=st.sampled_from([True, True, False]))
    def account_is_mended(self, pick: int, sync_now: bool) -> None:
        """It comes back as a new account does: in place, but for what an old database has of it."""
        name = list(self.broken)[pick % len(self.broken)]
        self.stores[name], mend = self.broken.pop(name)
        mend()
        self._finish_durable_change(sync_now, only_new=self.legacy_db is None)

    def _seed_store(self) -> None:
        # 1. Claude Code session in /work/alpha (shadowed in siftd.db when use_legacy=True; carries derived tag).
        v_shadow = _VaultSession(
            sid="v_shadow", harness="claude_code", workspace="/work/alpha", day=2, hour=10, derivative=True
        )
        self.here.vault_sessions[v_shadow.sid] = v_shadow
        self._write_and_capture_copy(
            v_shadow,
            device="laptop",
            origin="origin",
            turns=1,
            git_remote="git@example:org/alpha-a.git",
            branch="main",
        )

        # 2. Mirrored claude_code session: laptop (2 turns, 4 events) wins over bench (1 turn + Read, 3 events).
        #    Shrinking laptop to 1 turn (2 events) makes unchanged bench strictly win (primes M3).
        v_mirror = _VaultSession(
            sid="v_mirror", harness="claude_code", workspace="/work/beta", day=2, hour=11, odd=ODD[:1]
        )
        self.here.vault_sessions[v_mirror.sid] = v_mirror
        self._write_and_capture_copy(
            v_mirror,
            device="laptop",
            origin="origin",
            turns=2,
            git_remote="git@example:org/beta.git",
            branch="main",
            extra_read_turn0=False,
            turn0_end_sec=30,
        )
        self._write_and_capture_copy(
            v_mirror,
            device="bench",
            origin="origin",
            turns=1,
            git_remote="git@example:org/beta.git",
            branch="main",
            extra_read_turn0=True,
            turn0_end_sec=45,
        )

        # 3. Sub-agent claude_code session referencing not-yet-arrived parent v_parent (primes M1).
        v_child = _VaultSession(
            sid="v_parent.ac0",
            harness="claude_code",
            workspace="/work/alpha",
            day=2,
            hour=12,
            parent_sid="v_parent",
            agent_id="ac0",
        )
        self.here.vault_sessions[v_child.sid] = v_child
        self._write_and_capture_copy(
            v_child,
            device="laptop",
            origin="origin",
            turns=1,
            git_remote="git@example:org/alpha-a.git",
            branch="main",
        )

        # 4. Shared-path aider file: bench has 2 sessions (S1+S2), laptop has 1 session (S1) at the EXACT same path,
        #    yielding the identical aider/path-<hash> source name (primes M4).
        c_bench = self._capture_shared_aider("bench", 2)
        c_laptop = self._capture_shared_aider("laptop", 1)
        assert c_bench.source == c_laptop.source

        # 5. Codex session sharing /work/alpha with a distinct git_remote (primes M2 + remote provider fallback).
        v_codex = _VaultSession(
            sid="00000000-0000-4000-8000-000000000005",
            harness="codex_cli",
            workspace="/work/alpha",
            day=3,
            hour=14,
        )
        self.here.vault_sessions[v_codex.sid] = v_codex
        self._write_and_capture_copy(
            v_codex,
            device="bench",
            origin="origin",
            turns=2,
            git_remote="git@example:org/alpha-b.git",
            branch=None,
        )

        # 6. Three sessions with nothing in them: one free, one a person tagged, one siftd.db has a fuller copy of.
        for name in ("free", "kept", "older"):
            quiet = _VaultSession(
                sid=f"v_quiet_{name}", harness="claude_code", workspace="/work/beta", day=4, hour=9, opens=OPENS[0]
            )
            self.here.vault_sessions[quiet.sid] = quiet
            self._write_and_capture_copy(
                quiet, device="laptop", origin="origin", turns=0, git_remote="git@example:org/beta.git", branch="main"
            )
        self._tag_quiet("v_quiet_kept", "present")

    def _seed_legacy(self) -> None:
        """Shadow v_shadow in siftd.db + 2 legacy-only sessions, a fuller copy of one with nothing in it, one that says
        no more than the log, and fuller ones of both sessions in a file of Aider's."""
        assert self.legacy_db is not None
        shadow, older, mirror = (self.here.vault_sessions[sid] for sid in ("v_shadow", "v_quiet_older", "v_mirror"))
        conn = sqlite3.connect(self.legacy_db)
        try:
            for external_id, workspace, day, hour, owner, tag, said in (
                (shadow.legacy_external_id, "/work/alpha", 2, 10, PEOPLE[0], "siftd:derivative", None),
                ("claude_code::legacy-only-0", "/work/gamma", 2, 9, PEOPLE[1], "legacy-seed", None),
                ("claude_code::legacy-only-1", "/work/alpha", 3, 9, None, "bug", None),
                (older.legacy_external_id, "/work/beta", 4, 9, None, None, None),
                (mirror.legacy_external_id, "/work/beta", 2, 11, None, "perf", mirror.first_turn),
                (self._shared_aider_id(0), "/work/beta", 2, 14, None, "bug", None),
                (self._shared_aider_id(1), "/work/beta", 2, 15, PEOPLE[0], None, None),
            ):
                self._insert_legacy_conv(
                    conn,
                    harness=external_id.partition("::")[0],
                    external_id=external_id,
                    workspace=workspace,
                    day=day,
                    hour=hour,
                    owner=owner,
                    tag=tag,
                    said=said,
                )
            conn.commit()
        finally:
            conn.close()

    def _indexes_accounts(self) -> bool:
        """Whether logs of accounts are in it, and not only what an old database has of them."""
        if not self.index_path.is_file():
            return False
        with contextlib.closing(sqlite3.connect(self.index_path)) as conn:
            records = conn.execute("SELECT value FROM index_meta WHERE key LIKE 'inc_state:%'").fetchall()
        return any(json.loads(record)["sources"] for (record,) in records)

    def _ingest(self) -> None:
        update = functools.partial(
            update_index,
            index_path=self.index_path,
            vault_dir=self.stores[None].vault_dir,
            annotations_dir=self.stores[None].ann_dir,
            accounts_dir=self.accounts_dir,
            device=SERVER,
            legacy_db=self.legacy_db,
            build_atlas=False,
        )
        if self._indexes_accounts() and not any(self.accounts_dir.iterdir()):
            # The last one went. That looks as a disk does that is not mounted, so only a rebuild takes it for true.
            stood = self.index_path.read_bytes()
            with pytest.raises(StoresGoneError, match=re.escape(str(self.accounts_dir))):
                update()
            assert self.index_path.read_bytes() == stood
            self._rebuild_into(self.index_path)
        made = update()
        assert made.accounts_left_out.keys() == self.broken.keys()
        with contextlib.closing(open_index_ro(self.index_path)) as conn:
            noted = conn.execute("SELECT value FROM index_meta WHERE key = ?", (ERASED_UP_TO,)).fetchone()
        with contextlib.suppress(OSError):  # of an account that nobody can look into: then nothing is noted
            told = told_to_erase(self.stores[None].vault_dir, self.accounts_dir)
            assert noted is not None and json.loads(noted[0]) == told
        for ac in (ac for store in self.stores.values() for ac in store.aider_copies):
            if ac.erased_whole:
                ac.erased_indexed = True
        self.synced = True
        self._inc_state_dropped = False
        self._oracle_checked = False

    def _finish_durable_change(self, sync_now: bool, *, only_new: bool = False) -> None:
        """``only_new``: what was written is new, or an account went, which never asks for the whole index anew."""
        in_place = only_new and self.synced and not self._inc_state_dropped and self.index_path.is_file()
        stood = self.index_path.stat().st_ino if in_place else None
        self.synced = False
        if sync_now:
            self._ingest()
            assert stood in (None, self.index_path.stat().st_ino), "rebuilt in full for what an update can do"
            if self.other_build is not None:
                self.other_ends_after -= 1
                if not self.other_ends_after:
                    self._another_rebuild_ends()

    def _tag_quiet(self, sid: str, state: Literal["present", "absent"]) -> None:
        append_annotation(
            self.here.ann_dir,
            "phone",
            target=self.here.vault_sessions[sid].canonical_ref,
            tag="quiet",
            state=state,
            by="u-phone",
            at=f"2025-07-01T{self._bump_seq() % 24:02d}:{self.next_seq % 60:02d}:00.000000Z",
        )

    @in_a_store(
        name=st.sampled_from(["free", "kept", "older"]),
        how=st.sampled_from(["tag", "untag", "answer", "silence", "erase"]),
        sync_now=st.sampled_from([True, True, True, False]),
    )
    def turn_quiet_session(self, name: str, how: str, sync_now: bool) -> None:
        """What moves a session with nothing in it into the index and out: a person's tag, an answer, and their loss."""
        sess = self.here.vault_sessions.get(f"v_quiet_{name}") or self.here.vault_sessions["v_quiet_free"]
        copy = sess.copies[("laptop", "origin")]
        if how in ("tag", "untag"):
            self._tag_quiet(sess.sid, "present" if how == "tag" else "absent")
        elif how == "erase":
            vault = Vault(self.here.vault_dir, copy.device)
            lines = [ln.address for ln in vault.lines(Address(copy.device, copy.source)) if ln.data is not None]
            for line in lines[1:]:
                erase_source(vault, line, reason="oracle: erase what was said")
        else:
            self._write_and_capture_copy(
                sess,
                device=copy.device,
                origin=copy.origin,
                turns=copy.turns + 1 if how == "answer" else 0,
                git_remote=copy.git_remote,
                branch=copy.branch,
            )
        self._finish_durable_change(sync_now)

    def _erased_sources(self) -> list[tuple[Literal["session", "aider"], Any]]:
        out: list[tuple[Literal["session", "aider"], Any]] = [
            ("session", (sess, copy))
            for sess in self.here.vault_sessions.values()
            for copy in sess.copies.values()
            if copy.erased_whole
        ]
        out.extend(("aider", ac) for ac in self.here.aider_copies if ac.erased_whole)
        return out

    @in_a_store(
        kind=st.sampled_from(["add_waiting_parent", "new_session"]),
        harness_choice=st.sampled_from(["claude_code", "claude_code", "codex_cli", "aider"]),
        device=st.sampled_from(DEVICES),
        ws=st.sampled_from(WORKSPACES),
        remote=st.sampled_from(REMOTES),
        day=st.integers(1, 5),
        hour=st.integers(0, 23),
        turns=st.integers(1, 2),
        derivative=st.booleans(),
        content_sid_mode=st.sampled_from(["match", "fresh_alias", "share_existing"]),
        peer_pick=st.integers(0, 30),
        sync_now=st.sampled_from([True, False]),
    )
    def add_vault_session(
        self,
        kind: str,
        harness_choice: str,
        device: str,
        ws: str,
        remote: str | None,
        day: int,
        hour: int,
        turns: int,
        derivative: bool,
        content_sid_mode: str,
        peer_pick: int,
        sync_now: bool,
    ) -> None:
        seq = self._bump_seq()
        cc_roots = [s for s in self.here.vault_sessions.values() if s.harness == "claude_code" and s.parent_sid is None]
        if content_sid_mode == "fresh_alias":
            content_sid: str | None = f"ext-{seq}"
        elif content_sid_mode == "share_existing" and cc_roots:
            other = cc_roots[peer_pick % len(cc_roots)]
            content_sid = other.content_sid or other.sid
        else:
            content_sid = None

        if kind == "add_waiting_parent" and not self.here.v_parent_added:
            sess = _VaultSession(
                sid="v_parent",
                harness="claude_code",
                workspace=ws,
                day=day,
                hour=hour,
                derivative=derivative,
                content_sid=content_sid,
            )
            self.here.vault_sessions[sess.sid] = sess
            self._write_and_capture_copy(
                sess,
                device=device,
                origin="origin",
                turns=turns,
                git_remote=remote,
                branch="main",
            )
            self.here.v_parent_added = True
            self._finish_durable_change(sync_now, only_new=True)
            return

        if harness_choice == "aider":
            p = self.root / "aider_extra" / f"p{seq}" / ".aider.chat.history.md"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(_aider_text(turns, base_day=10 + (day % 10), topic=f"aider extra {seq}"), encoding="utf-8")
            vault = Vault(self.here.vault_dir, device)
            cap = capture_source(vault, aider.HARNESS, p, host_facts=HostFacts(tz=ZoneInfo("UTC")), force=True)
            self.here.aider_copies.append(_AiderCopy(device=device, source=cap.source, path=p, num_sessions=turns))
            self._finish_durable_change(sync_now, only_new=True)
            return

        if harness_choice == "codex_cli":
            sid = f"00000000-0000-4000-8000-{100 + seq:012d}"
            sess = _VaultSession(
                sid=sid,
                harness="codex_cli",
                workspace=ws,
                day=day,
                hour=hour,
                derivative=derivative,
            )
        else:
            sess = _VaultSession(
                sid=f"cc-{seq}",
                harness="claude_code",
                workspace=ws,
                day=day,
                hour=hour,
                derivative=derivative,
                content_sid=content_sid,
            )
        self.here.vault_sessions[sess.sid] = sess
        self._write_and_capture_copy(
            sess,
            device=device,
            origin="origin",
            turns=turns,
            git_remote=remote,
            branch="main",
        )
        self._finish_durable_change(sync_now, only_new=True)

    @in_a_store(
        device=st.sampled_from(DEVICES),
        ws=st.sampled_from(WORKSPACES),
        remote=st.sampled_from(REMOTES),
        day=st.integers(1, 5),
        hour=st.integers(0, 23),
        turns=st.integers(1, 2),
        derivative=st.booleans(),
        base_pick=st.integers(0, 30),
        sync_now=st.sampled_from([True, False]),
    )
    def fork_claude_session(
        self,
        device: str,
        ws: str,
        remote: str | None,
        day: int,
        hour: int,
        turns: int,
        derivative: bool,
        base_pick: int,
        sync_now: bool,
    ) -> None:
        """Model Claude Code ``--resume`` / ``--fork-session``: a new file sharing an existing ``sessionId``."""
        roots = self.here.vault_sessions.values()
        cc_roots = [s for s in roots if s.harness == "claude_code" and s.parent_sid is None]
        if not cc_roots:
            return
        base = cc_roots[base_pick % len(cc_roots)]
        seq = self._bump_seq()
        sess = _VaultSession(
            sid=f"cc-fork-{seq}",
            harness="claude_code",
            workspace=ws,
            day=day,
            hour=hour,
            derivative=derivative,
            content_sid=base.content_sid or base.sid,
        )
        self.here.vault_sessions[sess.sid] = sess
        self._write_and_capture_copy(
            sess,
            device=device,
            origin="origin",
            turns=turns,
            git_remote=remote,
            branch="main",
        )
        self._finish_durable_change(sync_now)

    @in_a_store(
        device=st.sampled_from(DEVICES),
        ws=st.sampled_from(WORKSPACES),
        remote=st.sampled_from(REMOTES),
        day=st.integers(1, 5),
        hour=st.integers(0, 23),
        turns=st.integers(1, 2),
        derivative=st.booleans(),
        parent_kind=st.sampled_from(["aliased", "any"]),
        parent_pick=st.integers(0, 30),
        ref_by_content_sid=st.booleans(),
        sync_now=st.sampled_from([True, False]),
    )
    def add_subagent(
        self,
        device: str,
        ws: str,
        remote: str | None,
        day: int,
        hour: int,
        turns: int,
        derivative: bool,
        parent_kind: str,
        parent_pick: int,
        ref_by_content_sid: bool,
        sync_now: bool,
    ) -> None:
        seq = self._bump_seq()
        parents = [s for s in self.here.vault_sessions.values() if s.harness == "claude_code" and s.parent_sid is None]
        if parents:
            aliased = [s for s in parents if s.content_sid is not None]
            pool = list(reversed(aliased)) if (parent_kind == "aliased" and aliased) else list(reversed(parents))
            parent = pool[parent_pick % len(pool)]
            parent_sid = parent.sid
            sub_content_sid = (
                parent.content_sid if (ref_by_content_sid and parent.content_sid is not None) else parent.sid
            )
        else:
            parent_sid = "v_parent"
            sub_content_sid = None
        agent_id = f"ag{seq}"
        sess = _VaultSession(
            sid=f"{parent_sid}.{agent_id}",
            harness="claude_code",
            workspace=ws,
            day=day,
            hour=hour,
            derivative=derivative,
            parent_sid=parent_sid,
            agent_id=agent_id,
            content_sid=sub_content_sid,
        )
        self.here.vault_sessions[sess.sid] = sess
        self._write_and_capture_copy(
            sess,
            device=device,
            origin="origin",
            turns=turns,
            git_remote=remote,
            branch="main",
        )
        self._finish_durable_change(sync_now)

    @in_a_store(
        device=st.sampled_from(DEVICES),
        ws=st.sampled_from(WORKSPACES),
        remote=st.sampled_from(REMOTES),
        opens=st.sampled_from(OPENS),
        agent=st.booleans(),
        tag=st.sampled_from([None, None, "bug"]),
        shadow=st.booleans(),
        sync_now=st.sampled_from([True, True, False]),
    )
    def add_quiet_session(
        self,
        device: str,
        ws: str,
        remote: str | None,
        opens: str,
        agent: bool,
        tag: str | None,
        shadow: bool,
        sync_now: bool,
    ) -> None:
        """A session nobody has answered: a command alone, a warm-up, or a question. ``grow_vault_session`` answers it.

        It may be a sub-agent of a session that stands, carry a person's tag, or have a fuller copy in siftd.db.
        """
        seq = self._bump_seq()
        parent = "v_shadow" if agent else None
        sess = _VaultSession(
            sid=f"v_shadow.q{seq}" if agent else f"quiet-{seq}",
            harness="claude_code",
            workspace=ws,
            day=1 + seq % 5,
            hour=seq % 24,
            parent_sid=parent,
            agent_id=f"q{seq}" if agent else None,
            opens=opens,
        )
        self.here.vault_sessions[sess.sid] = sess
        self._write_and_capture_copy(sess, device=device, origin="origin", turns=0, git_remote=remote, branch="main")
        if tag is not None:
            append_annotation(
                self.here.ann_dir,
                device,
                target=sess.canonical_ref,
                tag=tag,
                state="present",
                by=f"u-{device}",
                at=f"2025-06-{(1 + seq % 25):02d}T12:00:00.000000Z",
            )
        if shadow and self.legacy_db is not None:
            conn = sqlite3.connect(self.legacy_db)
            try:
                self._insert_legacy_conv(
                    conn,
                    harness="claude_code",
                    external_id=sess.legacy_external_id,
                    workspace=ws,
                    day=sess.day,
                    hour=sess.hour,
                    owner=self.here.name,
                    tag=None,
                )
                conn.commit()
            finally:
                conn.close()
        self._finish_durable_change(sync_now)

    @in_a_store(
        which=st.sampled_from(["v_shadow", "any"]),
        pick=st.integers(0, 30),
        toggle_derivative=st.booleans(),
        advance_day=st.booleans(),
        sync_now=st.booleans(),
    )
    def grow_vault_session(
        self, which: str, pick: int, toggle_derivative: bool, advance_day: bool, sync_now: bool
    ) -> None:
        live_sessions = [
            s for s in self.here.vault_sessions.values() if any(not c.erased_whole for c in s.copies.values())
        ]
        if not live_sessions:
            return
        if which == "v_shadow" and "v_shadow" in self.here.vault_sessions:
            cand = self.here.vault_sessions["v_shadow"]
            sess = (
                cand
                if any(not c.erased_whole for c in cand.copies.values())
                else live_sessions[pick % len(live_sessions)]
            )
        else:
            sess = live_sessions[pick % len(live_sessions)]
        live_copies = [c for c in sess.copies.values() if not c.erased_whole]
        copy = max(live_copies, key=lambda c: (c.turns, c.device, c.origin))
        if toggle_derivative:
            sess.derivative = not sess.derivative
        if advance_day and sess.day < 9:
            sess.day += 1
        self._write_and_capture_copy(
            sess,
            device=copy.device,
            origin=copy.origin,
            turns=min(copy.turns + 1, 5),
            git_remote=copy.git_remote,
            branch=copy.branch,
            extra_read_turn0=copy.extra_read_turn0,
            turn0_end_sec=copy.turn0_end_sec,
        )
        self._finish_durable_change(sync_now)

    @in_a_store(pick=st.integers(0, 30), sync_now=st.sampled_from([True, True, False]))
    def log_goes_from_the_vault(self, pick: int, sync_now: bool) -> None:
        """One capture of a session is not there any more, as after an older backup was put back."""
        there = [(s, key) for s in self.here.vault_sessions.values() for key in s.copies if s.odd]
        if not there:
            return
        sess, key = there[pick % len(there)]
        copy = sess.copies.pop(key)
        manifest = self.here.vault_dir / "devices" / copy.device / "sources" / f"{copy.source}.jsonl"
        manifest.unlink()
        shutil.rmtree(manifest.with_suffix(""))
        if not sess.copies:
            del self.here.vault_sessions[sess.sid]
        self._finish_durable_change(sync_now)

    @in_a_store(
        pick=st.integers(0, 30),
        odd=st.lists(st.sampled_from(ODD), max_size=4),
        unreadable=st.sampled_from([False, False, True]),
        sync_now=st.sampled_from([True, True, False]),
    )
    def harness_changes_its_format(self, pick: int, odd: list[str], unreadable: bool, sync_now: bool) -> None:
        """A copy is captured again with records of types nobody has heard of at its end, others than before or none; or
        with one that leaves nobody able to read the log, though the index has had it."""
        live = [(s, c) for s in self.here.vault_sessions.values() for c in s.copies.values() if not c.erased_whole]
        live = [(s, c) for s, c in live if s.harness == "claude_code" and not s.sid.startswith("v_quiet")]
        if not live:
            return
        sess, copy = live[pick % len(live)]
        sess.odd, sess.unreadable = tuple(odd), unreadable
        self._write_and_capture_copy(
            sess,
            device=copy.device,
            origin=copy.origin,
            turns=copy.turns,
            git_remote=copy.git_remote,
            branch=copy.branch,
            extra_read_turn0=copy.extra_read_turn0,
            turn0_end_sec=copy.turn0_end_sec,
        )
        self._finish_durable_change(sync_now)

    @in_a_store(how=st.sampled_from([*NEW_LOG_DAMAGES]), sync_now=st.sampled_from([True, True, False]))
    def log_that_nobody_can_read_comes_in(self, how: str, sync_now: bool) -> None:
        """Nobody else's log is read again for it, and nothing is made anew."""
        if NEW_LOG_DAMAGES[how] not in {
            NEW_LOG_DAMAGES[had] for had in {*self.here.damaged, *self.here.damaged_and_erased}
        }:
            device = min(self.here.vault_dir.glob("devices/*")).name
            self.here.damaged[how] = device, damage_store(self.here.vault_dir, self.here.ann_dir, how)
            self._finish_durable_change(sync_now, only_new=True)

    @in_a_store(
        pick=st.integers(0, 30),
        what=st.sampled_from(["goes", "is erased by its address"]),
        sync_now=st.sampled_from([True, True, False]),
    )
    def log_that_nobody_can_read_is_done_with(self, pick: int, what: str, sync_now: bool) -> None:
        if not self.here.damaged:
            return
        how = list(self.here.damaged)[pick % len(self.here.damaged)]
        device, mend = self.here.damaged.pop(how)
        if what == "goes":
            mend()
        else:
            at = Address(device, NEW_LOG_DAMAGES[how])
            erase_source(Vault(self.here.vault_dir, "homelab"), at, reason="oracle: nobody can read it", gc=True)
            self.here.damaged_and_erased.add(how)
        self._finish_durable_change(sync_now)

    @in_a_store(
        come=st.lists(st.sets(st.sampled_from([SERVER, *DEVICES]), min_size=1, max_size=2), max_size=4),
        go=st.lists(st.tuples(st.integers(0, 30), st.booleans()), max_size=2),
        sync_now=st.sampled_from([True, True, False]),
    )
    def echo(self, come: list[set[str]], go: list[tuple[int, bool]], sync_now: bool) -> None:
        """Logs that say what others do come in, each from a machine or two; and copies of some are erased, or gone."""
        for devices in come:
            sid = f"echo-{self._bump_seq()}"
            path = self.root / "logs" / f"{sid}.jsonl"
            said = _claude_log_bytes(sid=sid, workspace="/work/alpha", day=3, hour=4, turns=1, branch="main")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(said.replace(sid.encode(), b"echo").replace(b"turn 0", ECHO.encode(), 1))
            for device in devices:
                capture_source(Vault(self.here.vault_dir, device), claude_code.HARNESS, path, force=True)
            self.known_refs.append(session_ref("claude_code", sid))
        vault = Vault(self.here.vault_dir, "homelab")
        for pick, erased in go:
            there = [at for at in vault.sources() if re.fullmatch(r"claude_code/echo-\d+", at.source)]
            if there and erased:
                erase_source(vault, there[pick % len(there)], reason="oracle: echo", gc=True)
            elif there:
                at = there[pick % len(there)]
                for path in (self.here.vault_dir / "devices" / at.device / "sources").glob(f"{disk_name(at.source)}*"):
                    shutil.rmtree(path) if path.is_dir() else path.unlink()
        self._finish_durable_change(sync_now)

    def _echoes_but_two_are_out(self, repeats: set[tuple[Any, ...]]) -> bool:
        """Whether the index has two echoes of each store, this machine's own before any other, and names all that are
        left. Copies of one count as one."""
        for name, store in self.stores.items():
            vault, noted = Reader(store.vault_dir), received_logs(store.vault_dir)
            by_sid: dict[tuple[bool, str], set[tuple[Any, ...]]] = {}  # with whether a server for some projects gave it
            for at in vault.sources(prefix="claude_code/echo-"):
                if at.source.count("/") == 1 and not vault.generation(at).erased:
                    one = (at.device, at.source) in noted, at.source
                    by_sid.setdefault(one, set()).add((name, at.device, at.source, "repeats"))
            own = [
                there for (doubtful, _), there in by_sid.items() if not doubtful and SERVER in {d for _, d, *_ in there}
            ]
            for some in (own, by_sid.values()):
                if sum(copies <= repeats for copies in some) != max(0, len(some) - 2):
                    return False
            repeats = repeats.difference(*(copies for copies in by_sid.values() if copies <= repeats))
        return not repeats

    @in_a_store(
        pick=st.integers(0, 30),
        what=st.sampled_from(["text", "note"]),
        of=st.sampled_from(["all", "what was imported", "what was erased from"]),
    )
    def log_cannot_be_read_for_a_while(self, pick: int, what: str, of: str) -> None:
        """The text of one is missing for a while, or the vault's note of it is damaged. Meanwhile nothing is shown of a
        conversation that something was erased from there: siftd.db, or what was imported of it, may still say that. An
        import goes on, and does not say that siftd.db is not needed for what it cannot see. After that all is as it
        was."""
        for store in self.stores.values():
            if (store.vault_dir / "vault.json").is_file():
                spread_erasures(Vault(store.vault_dir, SERVER))
        self._ingest()
        vault, erased_from = Reader(self.here.vault_dir), set()
        for log in self.here.vault_dir.glob("devices/*/erasures.jsonl"):
            records = [json.loads(line) for line in log.read_text().splitlines()]
            erased_from |= {Address.parse(record["erase"]) for record in records if "erase" in record}
        cut = {(at.device, "/".join(at.source.split("/")[:2])) for at in erased_from if "facts.json" not in at.source}
        there = [
            at for at in vault.sources() if at.source.count("/") == 1 and at.source not in NEW_LOG_DAMAGES.values()
        ]
        there = [
            at for at in there if sum(n for _, n in vault.generation(at).erased) < vault.generation(at).through_byte
        ]
        if of == "what was imported":
            there = [at for at in there if imported_ref(at.source)]
        elif of == "what was erased from":
            there = [at for at in there if (at.device, at.source) in cut]
        if not there:
            return
        said = said_of_everything(self.index_path)
        at = there[pick % len(there)]
        if what == "text" or (at.device, at.source) in cut:
            texts = self._texts_of(vault, at)
        else:
            texts = [self.here.vault_dir / "devices" / at.device / "sources" / f"{disk_name(at.source)}.jsonl"]
        aside = [path.rename(path.with_name(f"{path.name}.aside")) for path in texts]
        if texts[0].suffix == ".jsonl":
            texts[0].write_bytes(b"no record\n")

        def as_made_anew() -> None:
            self._ingest()
            self._make_the_oracle()
            assert_indexes_equal(self.index_path, self.oracle_path)

        if texts[0].suffix != ".jsonl":  # Nobody hears of that who has read the log before.
            self._rebuild_into(self.index_path)
        as_made_anew()
        stood = self.index_path.stat().st_ino
        as_made_anew()
        assert self.index_path.stat().st_ino == stood, "made anew at each ingest for as long as a log cannot be read"
        with contextlib.closing(open_index_ro(self.index_path)) as conn:
            listed = {
                ref for (ref,) in conn.execute("SELECT canonical_ref FROM sessions WHERE owner IS ?", (self.here.name,))
            }
        if (at.device, at.source) in cut:
            gone = erased_refs_for(at.source.partition("/")[0], at.source)
            assert not {ref for ref in listed if ref in gone or session_with_agents(ref) in gone}
        if self.legacy_db is not None:
            meanwhile = said_of_everything(self.index_path)
            done = self._import()
            assert_still_says(self.index_path, meanwhile)
            ref, left_out = imported_ref(at.source), kept_out(meta_by(self.index_path)).get(self.here.name or "", ())
            if at.device == SERVER and ref in self._in_the_old_database(self.here.name) and ref not in left_out:
                assert done.left
            as_made_anew()
        for path, whole in zip(texts, aside, strict=True):
            whole.replace(path)
        as_made_anew()
        assert_still_says(self.index_path, said)
        self.synced, self._inc_state_dropped, self._oracle_checked = True, False, False

    def _texts_of(self, vault: Reader, at: Address) -> list[Path]:
        """The files of the chunks that ``at`` is read from, or of those that stand in for them."""
        gen = vault.generation(at)
        named = {chunk.sha256 for chunk in gen.chunks}
        for log in self.here.vault_dir.glob("devices/*/erasures.jsonl"):
            for record in map(json.loads, log.read_text().splitlines()):
                if record.get("replace", "").startswith(f"{gen.address}:"):
                    named.add(record["replacement"])
        if sum(size for _, size in gen.erased) >= gen.through_byte:
            return []
        files = [self.here.vault_dir / "chunks" / sha[:2] / f"{sha}.zst" for sha in sorted(named)]
        return [path for path in files if path.is_file()]

    @in_a_store(
        target_kind=st.sampled_from(["session", "shared_aider"]),
        pick=st.integers(0, 30),
        device=st.sampled_from(DEVICES),
        moved=st.booleans(),
        turns=st.sampled_from([1, 2]),
        sync_now=st.sampled_from([True, False]),
    )
    def add_peer_copy(self, target_kind: str, pick: int, device: str, moved: bool, turns: int, sync_now: bool) -> None:
        if target_kind == "shared_aider":
            prev = self.here.shared_aider_by_dev.get(device)
            target_dev = device
            if prev is not None and not prev.erased_whole:
                erased_devs = [d for d, c in self.here.shared_aider_by_dev.items() if c.erased_whole]
                if not erased_devs:
                    return
                target_dev = erased_devs[pick % len(erased_devs)]
            seq = self._bump_seq()
            self._capture_shared_aider(target_dev, turns, topic=f"aider sqlite {seq}", branch=f"aider-{seq}")
            self._finish_durable_change(sync_now)
            return
        sessions = list(self.here.vault_sessions.values())
        if not sessions:
            return
        sess = sessions[pick % len(sessions)]
        origin = "moved" if moved else "origin"
        existing = sess.copies.get((device, origin))
        first_copy = next(iter(sess.copies.values()))
        branch = first_copy.branch
        turn0_end_sec = 30
        if existing is not None and existing.erased_whole:
            seq = self._bump_seq()
            branch = f"recap-{seq}"
            turn0_end_sec = 10 + (seq % 45)
        self._write_and_capture_copy(
            sess,
            device=device,
            origin=origin,
            turns=turns,
            git_remote=first_copy.git_remote,
            branch=branch,
            turn0_end_sec=turn0_end_sec,
        )
        self._finish_durable_change(sync_now)

    @in_a_store(
        mode=st.sampled_from(["move_workspace", "change_remote", "change_branch", "git_says_where", "erase_facts"]),
        pick=st.integers(0, 30),
        new_ws=st.sampled_from(WORKSPACES),
        new_remote=st.sampled_from(REMOTES),
        new_repository=st.sampled_from([*WORKSPACES, "/work", "/home/ada", ""]),
        new_branch=st.sampled_from(BRANCHES),
        sync_now=st.sampled_from([True, False, False]),
    )
    def modify_vault_metadata(
        self,
        mode: str,
        pick: int,
        new_ws: str,
        new_remote: str | None,
        new_repository: str,
        new_branch: str | None,
        sync_now: bool,
    ) -> None:
        live_pairs = [
            (s, c) for s in self.here.vault_sessions.values() for c in s.copies.values() if not c.erased_whole
        ]
        if not live_pairs:
            return
        sess, copy = live_pairs[pick % len(live_pairs)]

        if mode == "move_workspace":
            sess.workspace = new_ws
            self._write_and_capture_copy(
                sess,
                device=copy.device,
                origin=copy.origin,
                turns=copy.turns,
                git_remote=copy.git_remote,
                branch=copy.branch,
                extra_read_turn0=copy.extra_read_turn0,
                turn0_end_sec=copy.turn0_end_sec,
            )
        elif mode == "change_remote":
            self._write_and_capture_copy(
                sess,
                device=copy.device,
                origin=copy.origin,
                turns=copy.turns,
                git_remote=new_remote,
                branch=copy.branch,
                extra_read_turn0=copy.extra_read_turn0,
                turn0_end_sec=copy.turn0_end_sec,
            )
        elif mode == "change_branch":
            self._write_and_capture_copy(
                sess,
                device=copy.device,
                origin=copy.origin,
                turns=copy.turns,
                git_remote=copy.git_remote,
                branch=new_branch,
                extra_read_turn0=copy.extra_read_turn0,
                turn0_end_sec=copy.turn0_end_sec,
            )
        elif mode == "git_says_where":
            vault, facts = Vault(self.here.vault_dir, copy.device), f"{copy.source}/facts.json"
            with contextlib.suppress(VaultError):  # unless its facts are erased
                doc = json.loads(vault.read(Address(copy.device, facts)))
                doc["host_facts"]["repository"] = new_repository
                vault.put(facts, json.dumps(doc).encode())
        else:
            vault = Vault(self.here.vault_dir, copy.device)
            erase_source(vault, Address(copy.device, f"{copy.source}/facts.json"), reason="oracle: erase facts")
        self._finish_durable_change(sync_now)

    def _shrink_candidates(self) -> list[tuple[_VaultSession, _VaultCopy]]:
        candidates: list[tuple[_VaultSession, _VaultCopy]] = []
        for sess in self.here.vault_sessions.values():
            live = [c for c in sess.copies.values() if not c.erased_whole]
            if len(live) >= 2:
                winner = max(live, key=lambda c: (c.turns, c.extra_read_turn0, c.device, c.origin))
                if winner.turns >= 2:
                    candidates.append((sess, winner))
        return candidates

    @precondition(lambda self: bool(self._shrink_candidates()))
    @rule(pick=st.integers(0, 30), sync_now=st.booleans())
    def shrink_peer_winner(self, pick: int, sync_now: bool) -> None:
        """Shrink a winning 2+ turn copy whose peer is untouched so the unchanged peer copy wins."""
        candidates = self._shrink_candidates()
        sess, winner = candidates[0] if candidates[0][0].sid == "v_mirror" else candidates[pick % len(candidates)]
        self._write_and_capture_copy(
            sess,
            device=winner.device,
            origin=winner.origin,
            turns=1,
            git_remote=winner.git_remote,
            branch=winner.branch,
            extra_read_turn0=False,
            turn0_end_sec=10,
        )
        self._finish_durable_change(sync_now)

    @in_a_store(pick=st.integers(0, 30), line_pick=st.integers(0, 10), sync_now=st.sampled_from([True, False, False]))
    def erase_vault_line(self, pick: int, line_pick: int, sync_now: bool) -> None:
        logs: list[_VaultCopy | _AiderCopy] = [c for s in self.here.vault_sessions.values() for c in s.copies.values()]
        live_copies = [c for c in (*logs, *self.here.aider_copies) if not c.erased_whole]
        if not live_copies:
            return
        copy = live_copies[-1 - pick % len(live_copies)]
        vault = Vault(self.here.vault_dir, copy.device)
        live_lines = [ln.address for ln in vault.lines(Address(copy.device, copy.source)) if ln.data is not None]
        if not live_lines:
            return
        erase_source(vault, live_lines[line_pick % len(live_lines)], reason="oracle: erase line")
        self._finish_durable_change(sync_now)

    @precondition(
        lambda self: "phone" not in self.here.shared_aider_by_dev
        and (bench := self.here.shared_aider_by_dev.get("bench")) is not None
        and not bench.erased_whole
        and not any(c.erased_whole for c in self.here.shared_aider_by_dev.values())
    )
    @rule(sync_now=st.sampled_from([True, True, False]))
    def sync_erased_peer_copy(self, sync_now: bool) -> None:
        """Simulate a synced peer device whose shared-path aider copy was captured and erased before indexing."""
        peer_copy = self._capture_shared_aider("phone", 1)
        vault = Vault(self.here.vault_dir, "phone")
        erase_source(vault, Address("phone", peer_copy.source), reason="oracle: erase peer aider", gc=True)
        peer_copy.erased_whole = True
        self._finish_durable_change(sync_now)

    @in_a_store(
        target_kind=st.sampled_from(["shared_aider_laptop", "vault_copy"]),
        pick=st.integers(0, 30),
        sync_now=st.sampled_from([True, True, False]),
    )
    def erase_vault_whole(self, target_kind: str, pick: int, sync_now: bool) -> None:
        if target_kind == "shared_aider_laptop":
            lap = self.here.shared_aider_by_dev.get("laptop")
            if lap is not None and not lap.erased_whole:
                vault = Vault(self.here.vault_dir, "laptop")
                erase_source(vault, Address("laptop", lap.source), reason="oracle: erase laptop aider", gc=True)
                lap.erased_whole = True
                self._finish_durable_change(sync_now)
                return

        live_copies: list[tuple[str, str, Any]] = [
            (c.device, c.source, c)
            for s in self.here.vault_sessions.values()
            for c in s.copies.values()
            if not c.erased_whole
        ]
        live_copies.extend((c.device, c.source, c) for c in self.here.aider_copies if not c.erased_whole)
        if not live_copies:
            return
        dev, src, obj = live_copies[pick % len(live_copies)]
        vault = Vault(self.here.vault_dir, dev)
        erase_source(vault, Address(dev, src), reason="oracle: whole erase", gc=True)
        obj.erased_whole = True
        self._finish_durable_change(sync_now)

    @in_a_store(
        how=st.sampled_from(["ask", "answer", "change", "send an agent"]),
        pick=st.integers(0, 9),
        device=st.sampled_from(DEVICES),
        moved=st.booleans(),
        sync_now=st.sampled_from([True, True, False]),
    )
    def roam_goes_on(self, how: str, pick: int, device: str, moved: bool, sync_now: bool) -> None:
        """Pi Roam's one file of many conversations is captured on a device as it is by now; other devices lag. A copy
        of it that lies in another place is captured under another name where the first one was before."""
        agent, text = self.roam_agents[pick % len(self.roam_agents)], f"roam sqlite {self._bump_seq()}"
        if how == "send an agent":
            self.roam_agents.append(agent := self.roam.send_agent(agent))
        if how == "answer":
            self.roam.answer(agent, text)
        else:
            row = self.roam.ask(agent, text)
            if how == "change":
                self.roam.ask(agent, f"{text} said better", int(row.partition("/")[2]))
        path = self.roam.path
        if moved:
            path = self.root / "pis" / "other" / "workers" / "roam" / path.name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.roam.path, path)
        capture_source(Vault(self.here.vault_dir, device), pi_roam.HARNESS, path, force=True)
        self.known_refs = list(dict.fromkeys([*self.known_refs, *map(self._roam_ref, self.roam_agents)]))
        self._finish_durable_change(sync_now)

    def _roam_ref(self, agent: int) -> str:
        return session_ref("pi_roam", canonical_sid("pi_roam", "roam" if agent == 1 else f"roam::agent::{agent}"))

    @in_a_store(
        pick=st.none() | st.integers(0, 9),
        device=st.sampled_from(DEVICES),
        sync_now=st.sampled_from([True, True, False]),
    )
    def erase_from_roam(self, pick: int | None, device: str, sync_now: bool) -> None:
        """One conversation of it, or all of them."""
        vault = Vault(self.here.vault_dir, device)
        there = [at for at in vault.sources(device=device, prefix="pi_roam/") if at.source.count("/") == 1]
        if not there:
            return
        at = there[len(self.roam_agents) % len(there)]
        if pick is None:
            erase_source(vault, at, reason="oracle: erase roam")
        else:
            refs = {self._roam_ref(self.roam_agents[pick % len(self.roam_agents)])}
            erase_sources(vault, [at], refs=refs, reason="oracle: erase one of roam")
        self._finish_durable_change(sync_now)

    @precondition(lambda self: bool(self._erased_sources()))
    @rule(
        target_kind=st.sampled_from(["shared_aider", "vault_copy"]),
        pick=st.integers(0, 30),
        turns=st.sampled_from([1, 1, 2]),
        sync_now=st.sampled_from([True, True, False]),
    )
    def recapture_erased_source(self, target_kind: str, pick: int, turns: int, sync_now: bool) -> None:
        erased = self._erased_sources()
        if target_kind == "shared_aider":
            indexed_shared = [
                item
                for item in erased
                if item[0] == "aider" and item[1].path == self.shared_aider_path and item[1].erased_indexed
            ]
            all_shared = [item for item in erased if item[0] == "aider" and item[1].path == self.shared_aider_path]
            pool = indexed_shared or all_shared or erased
        else:
            vault_only = [
                item for item in erased if not (item[0] == "aider" and item[1].path == self.shared_aider_path)
            ]
            pool = vault_only or erased
        kind, payload = pool[pick % len(pool)]
        seq = self._bump_seq()
        if kind == "aider":
            ac: _AiderCopy = payload
            if ac.path == self.shared_aider_path:
                self._capture_shared_aider(ac.device, turns, topic=f"aider sqlite {seq}", branch=f"aider-{seq}")
            else:
                ac.path.write_text(_aider_text(turns, topic=f"aider recap {seq}"), encoding="utf-8")
                vault = Vault(self.here.vault_dir, ac.device)
                capture_source(
                    vault,
                    aider.HARNESS,
                    ac.path,
                    host_facts=HostFacts(branch=f"aider-{seq}", tz=ZoneInfo("UTC")),
                    force=True,
                )
                ac.num_sessions = turns
                ac.erased_whole = False
                ac.erased_indexed = False
        else:
            sess, copy = payload
            self._write_and_capture_copy(
                sess,
                device=copy.device,
                origin=copy.origin,
                turns=turns,
                git_remote=copy.git_remote,
                branch=f"recap-{seq}",
                turn0_end_sec=10 + (seq % 45),
            )
        self._finish_durable_change(sync_now)

    @precondition(lambda self: self.legacy_db is not None)
    @rule(
        op=st.sampled_from(
            [
                "add_legacy_session",
                "shadow_vault_session",
                "update_branch",
                "update_tag",
                "update_owner",
                "update_remote",
                "read_log_anew",
                "say_it_again",
                "write_unread",
            ]
        ),
        pick=st.integers(0, 30),
        owner=st.sampled_from([*PEOPLE, "zoë", None]),
        tag=st.sampled_from(["legacy-seed", "bug", "perf", "ship", "siftd:derivative"]),
        branch=st.sampled_from(["main", "legacy/branch", "hotfix"]),
        ws=st.sampled_from(WORKSPACES),
        alike=st.booleans(),
        sync_now=st.booleans(),
    )
    def mutate_legacy_db(
        self, op: str, pick: int, owner: str | None, tag: str, branch: str, ws: str, alike: bool, sync_now: bool
    ) -> None:
        assert self.legacy_db is not None
        conn = sqlite3.connect(self.legacy_db)
        mutated_consumed = False
        try:
            if op == "add_legacy_session":
                seq = self._bump_seq()
                self._insert_legacy_conv(
                    conn,
                    harness="claude_code",
                    external_id=f"claude_code::legacy-dyn-{seq}",
                    workspace=ws,
                    day=1 + (seq % 5),
                    hour=seq % 24,
                    owner=owner,
                    tag=tag,
                    branch=branch,
                )
                mutated_consumed = True
            elif op == "shadow_vault_session":
                unshadowed = [
                    s for s in self.here.vault_sessions.values() if s.legacy_external_id not in self.legacy_ext_ids
                ]
                if not unshadowed:
                    return
                sess = unshadowed[pick % len(unshadowed)]
                self._insert_legacy_conv(
                    conn,
                    harness=sess.harness,
                    external_id=sess.legacy_external_id,
                    workspace=sess.workspace,
                    day=sess.day,
                    hour=sess.hour,
                    owner=owner,
                    tag=tag,
                    branch=branch,
                    said=sess.first_turn if alike else None,
                )
                mutated_consumed = True
            elif op == "update_branch" and self.legacy_conv_ids:
                cid = self.legacy_conv_ids[pick % len(self.legacy_conv_ids)]
                conn.execute("UPDATE conversations SET branch = ? WHERE id = ?", (branch, cid))
                mutated_consumed = True
            elif op == "update_tag" and self.legacy_conv_ids:
                cid = self.legacy_conv_ids[pick % len(self.legacy_conv_ids)]
                tid = _ulid("tag", tag)
                conn.execute(
                    "INSERT OR IGNORE INTO tags (id, name, created_at) VALUES (?, ?, '2025-01-01T00:00:00Z')",
                    (tid, tag),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO tag_assignments (id, target_kind, target_id, tag_id, applied_at) "
                    "VALUES (?, 'conversation', ?, ?, ?)",
                    (_ulid("ta", cid, tag, self._bump_seq()), cid, tid, "2026-04-05T12:00:00Z"),
                )
                mutated_consumed = True
            elif op == "update_owner" and self.legacy_conv_ids:
                cid = self.legacy_conv_ids[pick % len(self.legacy_conv_ids)]
                conn.execute("DELETE FROM conversation_owners WHERE conversation_id = ?", (cid,))
                if owner is not None:
                    conn.execute(
                        "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES (?, ?, ?)",
                        (cid, owner, "2026-04-05T12:00:00Z"),
                    )
                mutated_consumed = True
            elif op == "update_remote" and self.legacy_conv_ids:
                cid = self.legacy_conv_ids[pick % len(self.legacy_conv_ids)]
                its = "(SELECT workspace_id FROM conversations WHERE id = ?)"
                remote = f"git@example:old/{branch}.git"
                conn.execute(f"UPDATE workspaces SET git_remote = ? WHERE id = {its}", (remote, cid))
                mutated_consumed = True
            elif op == "read_log_anew" and self.legacy_conv_ids:  # siftd 0.17 gives it another id then
                was = self.legacy_conv_ids.pop(pick % len(self.legacy_conv_ids))
                now = _ulid("conv", was, self._bump_seq())
                self.legacy_conv_ids.append(now)
                for table, column in (
                    ("conversations", "id"),
                    ("conversation_owners", "conversation_id"),
                    ("events", "conversation_id"),
                    ("tag_assignments", "target_id"),
                ):
                    conn.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (now, was))
                mutated_consumed = True
            elif op == "say_it_again" and self.legacy_conv_ids:  # another prompt, in the words of the first
                cid, seq = self.legacy_conv_ids[pick % len(self.legacy_conv_ids)], self._bump_seq()
                conn.execute(
                    "INSERT INTO events (id, kind, conversation_id, external_id, timestamp, sequence) "
                    "SELECT ?, 'prompt', ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', max(timestamp), '+1 minute'), "
                    "max(sequence) + 1 FROM events WHERE conversation_id = ?",
                    (_ulid("ev", cid, seq), cid, f"again-{seq}.", cid),
                )
                conn.execute(
                    "INSERT INTO event_content (id, event_id, block_index, block_type, content) "
                    "SELECT ?, ?, 0, 'text', x.content FROM event_content x JOIN events e ON e.id = x.event_id "
                    "WHERE e.conversation_id = ? AND e.kind = 'prompt' AND e.sequence = 0",
                    (_ulid("ec", cid, seq), _ulid("ev", cid, seq), cid),
                )
                mutated_consumed = True
            elif op == "write_unread":
                seq = self._bump_seq()
                conn.execute(
                    "INSERT INTO search_events (id, query, issued_at, issuer, owner, fp_strategy, fp_mode, "
                    "executed_mode, result_ids, result_count) VALUES (?, 'sqlite', '2026-04-06T00:00:00Z', "
                    "'cli', '', 'v1', 'fts', 'fts', '[]', 0)",
                    (f"se-{seq}",),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO active_sessions "
                    "(harness_session_id, adapter_name, workspace_path, started_at, last_seen_at) "
                    "VALUES (?, 'claude_code', '/work/live', '2026-04-06T00:00:00Z', '2026-04-06T00:01:00Z')",
                    (f"act-{seq % 3}",),
                )
                if self.synced:
                    self._oracle_checked = False
            conn.commit()
        finally:
            conn.close()
        if mutated_consumed:
            self._finish_durable_change(sync_now)

    @in_a_store(
        target_idx=st.integers(0, 30),
        device=st.sampled_from(ANN_DEVICES),
        tag=st.sampled_from(TAGS),
        state=st.sampled_from(["present", "absent"]),
        stamp_kind=st.sampled_from(["normal", "equal", "skewed_future"]),
        sync_now=st.sampled_from([True, False, False]),
    )
    def append_external_annotation(
        self,
        target_idx: int,
        device: str,
        tag: str,
        state: Literal["present", "absent"],
        stamp_kind: str,
        sync_now: bool,
    ) -> None:
        if not self.known_refs:
            return
        cref = self.known_refs[target_idx % len(self.known_refs)]
        seq = self._bump_seq()
        if stamp_kind == "skewed_future":
            at = "2099-01-01T00:00:00.000000Z"
        elif stamp_kind == "equal":
            at = "2025-06-15T12:00:00.000000Z"
        else:
            at = f"2025-06-{(1 + seq % 25):02d}T12:{(seq % 60):02d}:00.000000Z"
        append_annotation(self.here.ann_dir, device, target=cref, tag=tag, state=state, by=f"u-{device}", at=at)
        self._finish_durable_change(sync_now)

    @in_a_store(
        lines=st.lists(
            st.tuples(
                st.integers(0, 30) | st.sampled_from(PLACES) | st.sampled_from(PROJECTS[:-1]).map(project_ref),
                st.sampled_from(PROJECTS),
                st.sampled_from([*TAGS, "team"]),
                st.sampled_from(ANN_DEVICES),
                st.sampled_from(["normal", "normal", "equal", "skewed_future"]),
            ),
            min_size=1,
            max_size=3,
        ),
        sync_now=st.sampled_from([True, True, False]),
    )
    def people_speak_of_projects(
        self, lines: list[tuple[int | str, str | None, str, str, str]], sync_now: bool
    ) -> None:
        """That a conversation, a folder or an address is in a project, or a project is tagged; or not any more. On any
        device, whose clock may be years ahead or stand still. Nothing is read again for it, and nothing made anew."""
        for about, project, tag, device, clock in lines:
            seq = self._bump_seq()
            at = {"skewed_future": "2099-01-01T00:00:00.000000Z", "equal": "2025-06-15T12:00:00.000000Z"}.get(
                clock, f"2025-06-{(1 + seq % 25):02d}T12:{(seq % 60):02d}:00.000000Z"
            )
            target = about if isinstance(about, str) else self.known_refs[about % len(self.known_refs)]
            if target.startswith("project:"):
                state: Literal["present", "absent"] = "absent" if project is None else "present"
                line = AnnotationEvent(target, tag, state, at, f"u-{device}")
            else:
                line = AnnotationEvent.placing(target, project, at=at, by=f"u-{device}")
            append_annotations(self.here.ann_dir, device, [line])
        self._finish_durable_change(sync_now, only_new=True)

    @in_a_store(
        pick=st.integers(0, 30),
        server=st.sampled_from(["work", "other", None]),
        sync_now=st.sampled_from([True, True, False]),
    )
    def log_came_from_a_server_for_some_projects(self, pick: int, server: str | None, sync_now: bool) -> None:
        """A log is noted to have come from a server that is sent some projects only: it is no witness any more, and
        comes after every other copy. Or a server that gets everything holds it too, and it is as good as captured."""
        there = [(c.device, c.source) for s in self.here.vault_sessions.values() for c in s.copies.values()]
        if there:
            note_received(self.here.vault_dir, "laptop", {there[pick % len(there)]: server})
            self._finish_durable_change(sync_now, only_new=self.legacy_db is None or server is None)

    @precondition(lambda self: self.index_path.is_file())
    @rule(
        action=st.sampled_from(["apply", "remove", "rename", "delete"]),
        target_idx=st.integers(0, 30),
        device=st.sampled_from(ANN_DEVICES),
        tag=st.sampled_from(TAGS),
        cut=st.sampled_from([None, 0, 1, 2, 3]),
    )
    def mutate_live_tag(
        self,
        action: str,
        target_idx: int,
        device: str,
        tag: str,
        *,
        cut: int | None = None,
        prefer_tagged: bool = False,
    ) -> None:
        rows = list_conversations(self.index_path, n=0)["conversations"]
        if not rows:
            return
        if action in ("apply", "remove"):
            pool = ([r for r in rows if r["tags"]] or rows) if (prefer_tagged or self._inc_state_dropped) else rows
            pool = ([r for r in rows if tag in r["tags"]] or pool) if action == "remove" else pool
            row = pool[target_idx % len(pool)]
            sid = str(row["id"])
            self._live_tag(device, action, entity_id=sid, tags=[tag])
            return

        if listed := [t["name"] for t in list_tags(self.index_path)["tags"] if not t["auto"]]:
            self._change_a_tag_everywhere(cut, device, action, listed[target_idx % len(listed)], tag)

    def _change_a_tag_everywhere(self, cut: int | None, device: str, action: str, old: str, new: str) -> None:
        """Rename ``old`` to ``new``, or to one that nothing has where something has that, or delete it. Those have the
        new name in the end that had the old one, and nobody else. With ``cut``, kill it after so many lines, on any
        machine, sync, and do it again here: nothing is without a name in between."""
        what = {"tag_name": old}
        if action == "rename":
            with contextlib.closing(open_index_ro(self.index_path)) as conn:
                in_use = conn.execute("SELECT tag FROM session_tags UNION SELECT tag FROM project_lines").fetchall()
            new = f"ren-{self._bump_seq()}" if new in {name for (name,) in in_use} else new
            what = {"old_name": old, "new_name": new}
        if not self.synced:
            self._live_tag(device, action, **what)
            return

        def named() -> dict[str, set[str]]:
            rows = list_conversations(self.index_path, n=0, visible=LIST_VISIBLE)["conversations"]
            return {row["id"]: {old, new} & set(row["tags"]) for row in rows}

        def who(names: dict[str, set[str]]) -> set[str]:
            return {sid for sid, tags in names.items() if tags - ({new} if action == "delete" else set())}

        had = who(named())
        if cut is not None:
            with _cut_off_lines(cut, device):
                self._live_tag(device, action, **what)
            self._finish_durable_change(True)
            assert action == "delete" or who(between := named()) == had & between.keys()
        if cut is None or any(old in tags for tags in named().values()):
            self._live_tag(device, action, **what)
        done = named()
        assert who(done) == (had & done.keys() if action == "rename" else set())
        assert not any(old in tags for tags in done.values())

    @precondition(lambda self: self.index_path.is_file() and self.here.name not in self.broken)
    @in_a_store(
        pick=st.integers(0, 30),
        tag=st.sampled_from(TAGS),
        action=st.sampled_from(["rename", "rename", "delete"]),
        new=st.sampled_from(TAGS),
        cut=st.sampled_from([None, 0, 1, 2, 3]),
        device=st.sampled_from(ANN_DEVICES),
    )
    def one_is_let_off_a_projects_tag_that_is_changed(
        self, pick: int, tag: str, action: str, new: str, cut: int | None, device: str
    ) -> None:
        """It goes without the tag, whatever that is called next."""
        rows = [row for row in list_conversations(self.index_path, n=0)["conversations"] if row["project"]]
        if rows := [row for row in rows if row.get("owner") == self.here.name]:
            row = rows[pick % len(rows)]
            tag_project(**self._of_theirs(), project=row["project"], tags=[tag], action="apply")
            self._after_live_tag("apply")
            self._live_tag(device, "remove", entity_id=row["id"], tags=[tag])
            self._change_a_tag_everywhere(cut, device, action, tag, new)

    def _of_theirs(self) -> dict[str, Any]:
        """Where whoever has the store at hand says something of a project, and as whom."""
        return {
            "index_path": self.index_path,
            "annotations_dir": self.stores[None].ann_dir,
            "accounts_dir": self.accounts_dir,
            "device": SERVER,
            "actor": "u-hub",
            "only_of": self.here.name,
        }

    def _import(self, *, dry_run: bool = False) -> OldImport:
        assert self.legacy_db is not None
        return import_old_database(
            CallContext(
                index_path=self.index_path,
                vault_dir=self.stores[None].vault_dir,
                annotations_dir=self.stores[None].ann_dir,
                vectors_dir=self.root / "vectors",
                legacy_db=self.legacy_db,
                accounts_dir=self.accounts_dir,
                device=SERVER,
                config_path=self.root / "no-config.toml",
            ),
            dry_run=dry_run,
        )

    def _only_in_the_old_database(self) -> set[tuple[str | None, str]]:
        """The conversations that siftd.db says something of that is in no source of their owner's vault, erased or
        not: by owner and sid. It looks for the very words, whatever they are in, and for the name of the message that
        says them, which no other has, where the vault can be read."""
        with contextlib.closing(sqlite3.connect(self.legacy_db or "")) as conn:
            rows = conn.execute(
                "SELECT o.user_id, h.name, c.external_id, x.content, e.external_id FROM conversations c "
                "JOIN harnesses h ON h.id = c.harness_id JOIN events e ON e.conversation_id = c.id "
                "JOIN event_content x ON x.event_id = e.id LEFT JOIN conversation_owners o ON o.conversation_id = c.id"
            ).fetchall()
        owners = {owner for owner, *_ in rows} - self.broken.keys()
        kept = {owner: _all_that_is_kept(self._vault_of(owner)) for owner in owners}
        return {
            (owner, canonical_sid(harness, external_id))
            for owner, harness, external_id, content, name in rows
            if owner not in self.broken
            and any(
                part.encode() not in kept[owner]
                for part in (json.loads(content)["text"], (name or "").removeprefix("claude_code::"))
            )
        }

    def _in_the_old_database(self, owner: str | None) -> set[str]:
        """The conversations that are ``owner``'s by siftd.db; without accounts all are this machine's own."""
        with contextlib.closing(sqlite3.connect(self.legacy_db or "")) as conn:
            rows = conn.execute(
                "SELECT o.user_id, h.name, c.external_id FROM conversations c JOIN harnesses h ON h.id = c.harness_id "
                "LEFT JOIN conversation_owners o ON o.conversation_id = c.id"
            ).fetchall()
        mine = [row for row in rows if row[0] == owner or not self.accounts_dir.is_dir()]
        return {session_ref(harness, canonical_sid(harness, external_id)) for _, harness, external_id in mine}

    def _vault_of(self, owner: str | None) -> Path:
        if owner is None or not self.accounts_dir.is_dir():
            return self.stores[None].vault_dir
        return account_dirs(self.accounts_dir, owner)[0]

    def _was_erased_from(self, owner: str | None, sid: str) -> bool:
        """Whether something was erased from a log of a conversation, or from what was imported of it. An erasure from
        a log that is not in the vault any more is of nothing there. In a file of several sessions the lines tell which
        it was; a line between two is of the first."""
        vault = Reader(self._vault_of(owner))
        records = [json.loads(line) for log in erasure_logs(vault.root) for line in log.read_text().splitlines()]
        for record in (record for record in records if "erase" in record):
            at = Address.parse(record["erase"])
            if not (vault.root / "devices" / at.device / f"sources/{disk_name(at.source)}.jsonl").is_file():
                continue
            named = {self.sid_of.get(at.source) or (imported_ref(at.source) or "").partition("/")[2]}
            if at.source in self._shared_aider_names() and at.line is not None:
                lines = range(max(at.line, 2), at.line + record["lines"])
                nths = {(line - 2) // _AIDER_LINES for line in lines}
                named = {canonical_sid("aider", self._shared_aider_id(nth)) for nth in nths}
            if sid in named:
                return True
        return False

    def _shared_aider_names(self) -> set[str]:
        return {copy.source for store in self.stores.values() for copy in store.shared_aider_by_dev.values()}

    @precondition(lambda self: self.legacy_db is not None)
    @rule(cut_after=st.sampled_from([None, None, 0, 1, 3]), ingest_then=st.booleans(), put_away=st.booleans())
    def import_the_old_database(self, cut_after: int | None, ingest_then: bool, put_away: bool) -> None:
        """``siftd db import``. The index says after it what it said before, also once siftd.db is put away, and one
        that is cut off changes nothing the index says either: the next one finishes it. Of an account that nobody can
        read it leaves everything, and says so. And once it says that siftd.db is not needed, nothing that was said is
        there alone, but of conversations that something was erased from: it says how many."""
        self._import_and_compare(cut_after, ingest_then=ingest_then, put_away=put_away)

    def _import_and_compare(self, cut_after: int | None, *, ingest_then: bool, put_away: bool) -> None:
        assert self.legacy_db is not None
        for store in self.stores.values():  # as `siftd ingest` does first, and an import too
            if (store.vault_dir / "vault.json").is_file():
                spread_erasures(Vault(store.vault_dir, SERVER))
        self._ingest()
        said = said_of_everything(self.index_path)
        alone_before = self._only_in_the_old_database()
        with contextlib.closing(open_index_ro(self.index_path)) as conn:
            taken = conn.execute("SELECT owner, canonical_ref FROM sessions WHERE source_kind = 'legacy'").fetchall()
        taken_sids = {(owner, ref.partition("/")[2]) for owner, ref in taken}  # as nothing the vault has stands for it
        accounts = self.accounts_dir.is_dir()  # without them all is this machine's own, whoever siftd.db names
        shown = {one for one in alone_before if (one[0] if accounts else None, one[1]) in taken_sids}
        if cut_after is not None:
            with _cut_off(cut_after):
                self._import()
            if ingest_then:
                self._ingest()
            assert_still_says(self.index_path, said)
        planned = self._import(dry_run=True)
        done = self._import()
        assert planned == replace(done, size=0, notes=(), dry_run=True)
        for what, count in (("says more than a log", done.fuller), ("says no more", done.names)):
            if count:
                event(f"an import of what {what}")
        with contextlib.closing(sqlite3.connect(self.legacy_db)) as conn:
            owners = {owner for (owner,) in conn.execute("SELECT DISTINCT user_id FROM conversation_owners")}
        alone = {one for one in self._only_in_the_old_database() if not self._was_erased_from(*one)}
        knew = kept_out(meta_by(self.index_path), over_accounts=accounts)  # also of a log that is gone from the vault
        unsure = {
            (owner, sid)
            for owner, sid in alone
            if sid in {ref.partition("/")[2] for ref in knew.get((owner if accounts else None) or "", ())}
        }
        assert done.left.get("it says more there than in what was imported before", 0) == len(alone - unsure)
        assert sum(count for why, count in done.left.items() if "--unsure" in why) == len(unsure)
        assert bool(done.left) == bool(alone or owners & self.broken.keys())
        if alone:
            event("an import that leaves what siftd 0.17 took in since the last one")
        assert_still_says(self.index_path, said)
        again = self._import()
        assert (again.conversations, again.fuller, again.names, again.tags, again.size) == (0, 0, 0, 0, 0)
        assert (again.left, again.erased) == (done.left, done.erased)
        if not done.left:
            alone = self._only_in_the_old_database()
            assert len(alone) <= done.erased
            assert alone == {one for one in alone_before - shown if self._was_erased_from(*one)}
        self._oracle_checked = False
        if put_away and not done.left:
            self.legacy_db.unlink()
            self._ingest()
            assert_still_says(self.index_path, said)
            self.legacy_db = None

    def _imported(self) -> list[tuple[str, str]]:
        """The device and the source of all that was imported into the store at hand and is still there."""
        vault = Reader(self.here.vault_dir)
        found = [at for at in vault.sources() if imported_ref(at.source) and at.source not in NEW_LOG_DAMAGES.values()]
        return [(at.device, at.source) for at in found if not vault.generation(at).erased]

    @in_a_store(pick=st.integers(0, 30), sync_now=st.sampled_from([True, True, False]))
    def erase_what_was_imported(self, pick: int, sync_now: bool) -> None:
        """It is gone as any other conversation, and does not come out of siftd.db again."""
        if not (there := self._imported()):
            return
        device, source = there[pick % len(there)]
        vault = Vault(self.here.vault_dir, device)
        erase_source(vault, Address(device, source), reason="oracle: erase what was imported", gc=True)
        self._finish_durable_change(sync_now)
        if sync_now and source.startswith(f"{OLD_ROWS}/"):
            with contextlib.closing(open_index_ro(self.index_path)) as conn:
                listed = conn.execute(
                    "SELECT 1 FROM sessions WHERE canonical_ref = ? AND owner IS ?",
                    (imported_ref(source), self.here.name),
                ).fetchone()
            assert listed is None

    @in_a_store(pick=st.integers(0, 30), sync_now=st.sampled_from([True, True, False]))
    def what_was_imported_goes_from_the_vault(self, pick: int, sync_now: bool) -> None:
        """As after an older backup was put back: siftd.db has it still, or nothing has."""
        if there := self._imported():
            device, source = there[pick % len(there)]
            (self.here.vault_dir / "devices" / device / "sources" / f"{disk_name(source)}.jsonl").unlink()
            self._finish_durable_change(sync_now)

    @in_a_store(
        pick=st.integers(0, 30),
        device=st.sampled_from(DEVICES),
        ws=st.sampled_from(WORKSPACES),
        turns=st.integers(0, 2),
        sync_now=st.sampled_from([True, True, False]),
    )
    def log_of_an_imported_conversation_turns_up(
        self, pick: int, device: str, ws: str, turns: int, sync_now: bool
    ) -> None:
        """Captured after all, or pushed from another machine: the log is what counts from then on."""
        refs = [ref for _, source in self._imported() if (ref := imported_ref(source)) and "claude_code/legacy" in ref]
        if not refs:
            return
        sid = refs[pick % len(refs)].partition("/")[2]
        sess = self.here.vault_sessions.setdefault(
            sid, _VaultSession(sid=sid, harness="claude_code", workspace=ws, day=2, hour=9, opens=OPENS[0])
        )
        self._write_and_capture_copy(sess, device=device, origin="origin", turns=turns, git_remote=None, branch="main")
        self._finish_durable_change(sync_now)

    @in_a_store(
        pick=st.integers(0, 30),
        then=st.sampled_from(["is erased again", "another machine has it", "another machine has it otherwise"]),
        seen_erased=st.booleans(),
    )
    def imported_conversation_is_erased_and_goes_on(self, pick: int, then: str, seen_erased: bool) -> None:
        """Erased as `siftd erase` does it, its log with what was imported of it. What it says after that is listed, and
        that alone. What was erased comes from nowhere: not from the rows, not out of siftd.db, and not from another
        machine's copy of the log that turns up after all, also when nobody knows that for a copy."""
        vault = Vault(self.here.vault_dir, SERVER)
        rows = [at for at in vault.sources() if at.source.startswith(f"{OLD_ROWS}/claude_code%2Flegacy")]
        if not rows:
            return
        ref = imported_ref(rows[pick % len(rows)].source) or ""
        rows = [at for at in rows if imported_ref(at.source) == ref]
        sid = ref.partition("/")[2]
        if sid in self.here.vault_sessions:
            return
        sess = self.here.vault_sessions[sid] = _VaultSession(
            sid=sid, harness="claude_code", workspace=WORKSPACES[0], day=2, hour=9, opens=OPENS[0]
        )

        def capture(device: str, branch: str) -> _VaultCopy:
            copy = dict(device=device, origin="origin", branch=branch)
            return self._write_and_capture_copy(sess, **copy, turns=2, git_remote=None)

        def goes_on() -> str:
            said = f"sqlite after all {self._bump_seq()}"
            record = json.loads(copy.path.read_bytes().splitlines()[1])
            record |= {"uuid": said, "message": {"role": "user", "content": said}}
            copy.path.write_bytes(copy.path.read_bytes() + _jsonl([record]))
            capture_source(Vault(self.here.vault_dir, copy.device), claude_code.HARNESS, copy.path, force=True)
            return said

        def said_now() -> set[str]:
            self._ingest()
            with contextlib.closing(open_index_ro(self.index_path)) as conn:
                texts = conn.execute(
                    "SELECT c.content FROM event_content c JOIN events e ON e.id = c.event_id "
                    "JOIN sessions s ON s.id = e.session_id WHERE s.canonical_ref = ? AND s.owner IS ?",
                    (ref, self.here.name),
                )
                return {json.loads(content)["text"] for (content,) in texts}

        copy = capture("laptop", "main")
        logs = [Address(copy.device, copy.source), *rows]
        for _ in range(2 if then == "is erased again" else 1):
            erase_sources(vault, logs, refs={ref}, reason="oracle: erase the conversation")
            if seen_erased:
                assert not said_now()
            said = {goes_on(), goes_on()}
            assert said_now() == said
        if then != "is erased again":
            capture("homelab", "main" if then == "another machine has it" else "other")
            assert said_now() == said
        event(f"a conversation that was imported and erased goes on, and {then}")

    def _live_tag(self, device: str, action: str, **what: Any) -> dict[str, Any]:
        """Tag as whoever asks, on the machine that has the index, under its one name. It is refused over an account
        whose tags cannot be read and that no ingest has left out yet, and then nobody's log has a word of it."""
        before = self._logs()
        try:
            answer = apply_tag_mutation(
                index_path=self.index_path,
                annotations_dir=self.stores[None].ann_dir,
                accounts_dir=self.accounts_dir,
                device=SERVER,
                actor=f"u-{device}",
                action=action,
                **what,
            )
        except ValueError:
            assert self.broken and not self.synced
            assert self._logs() == before
            return {}
        self._after_live_tag(action)
        return answer

    @rule(
        action=st.sampled_from(["apply", "remove"]),
        target_idx=st.integers(0, 30),
        device=st.sampled_from(ANN_DEVICES),
        tag=st.sampled_from(TAGS),
        sync_now=st.booleans(),
    )
    def tag_by_reference(self, action: str, target_idx: int, device: str, tag: str, sync_now: bool) -> None:
        """Tag one of this machine's own conversations by its reference, which the index may not have (yet, or any
        more)."""
        refs = sorted({sess.canonical_ref for sess in self.stores[None].vault_sessions.values()})
        if not self._live_tag(device, action, own_ref=refs[target_idx % len(refs)], tags=[tag]).get("indexed"):
            self._finish_durable_change(sync_now)

    @precondition(lambda self: self.index_path.is_file() and self.here.name not in self.broken)
    @in_a_store(
        picks=st.lists(st.integers(0, 30), max_size=3),
        places=st.lists(st.sampled_from(PLACES), max_size=2),
        project=st.sampled_from(PROJECTS),
        tags=st.lists(st.sampled_from([*TAGS, "team"]), max_size=2),
        off=st.booleans(),
    )
    def somebody_says_which_project(
        self, picks: list[int], places: list[str], project: str | None, tags: list[str], off: bool
    ) -> None:
        """Of conversations and places of theirs, or what a project is tagged: the index has it at once, whole."""
        rows = [row for row in list_conversations(self.index_path, n=0)["conversations"]]
        rows = [row for row in rows if row.get("owner") == self.here.name]
        who = self._of_theirs()
        if tags and project is not None:
            told = tag_project(**who, project=project, tags=tags, action="remove" if off else "apply")
            assert [one["tag"] for one in told["results"]] == list(dict.fromkeys(tags)) and told["indexed"]
        ids = [rows[pick % len(rows)]["id"] for pick in picks if rows]
        # What would come of it is what comes of it, to the last conversation.
        where = {row["id"]: row["project"] for row in rows}
        ahead = if_said_of(places[0], **who, project=project) if len(places) == 1 and not ids and not tags else None
        if ids or places:
            told = say_project(**who, project=project, conversations=ids, places=places)
            assert {one["id"] for one in told["conversations"]} == set(ids) and told["indexed"]
            if told["changed"]:
                lines = read_device_log(self.here.ann_dir / f"{SERVER}.jsonl")[-told["changed"] :]
                assert {(line.project, line.state) for line in lines} == {(project, "present" if project else "absent")}
            if project is not None:
                assert {(one["project"], one["project_by"]) for one in told["conversations"]} <= {(project, "said")}
            if ahead is not None:
                now = {row["id"]: row for row in list_conversations(self.index_path, n=0)["conversations"]}
                moved = Counter(was for sid, was in where.items() if now[sid]["project"] != was)
                assert {one["project"]: one["conversations"] for one in ahead["from"]} == moved
                assert (ahead["changed"], ahead["moved"]) == (told["changed"], told["moved"])
            again = say_project(**who, project=project, conversations=ids, places=places)
            assert (again["changed"], again["moved"]) == (0, 0)
        self._after_live_tag("apply")

    def _logs(self) -> dict[Path, bytes]:
        folders = [self.stores[None].ann_dir, *self.accounts_dir.glob("*/annotations")]
        return {log: log.read_bytes() for folder in folders for log in folder.glob("*.jsonl")}

    def _after_live_tag(self, action: str) -> None:
        """A live tag stands in the index at once, but for what the last tag taken off an empty conversation means:
        that it goes, which it does at the next ingest."""
        if not self.synced:
            return
        self._oracle_checked = False
        conn = open_index_ro(self.index_path)
        try:
            records = conn.execute("SELECT key, value FROM index_meta WHERE key LIKE 'inc_state%'").fetchall()
            held = {
                (key.partition(":")[2] or None, ref)
                for key, record in records
                for ref, (_, _, kept) in json.loads(record)["unsaid"].items()
                if kept
            }
            tagged = {
                tuple(r)
                for r in conn.execute(
                    "SELECT s.owner, s.canonical_ref FROM session_tags t JOIN sessions s ON s.id = t.session_id "
                    "WHERE t.source = 'user'"
                )
            }
        finally:
            conn.close()
        if held - tagged or (not records and action != "apply"):
            self._ingest()

    @precondition(lambda self: self.index_path.is_file())
    @rule(
        target_idx=st.integers(0, 30),
        device=st.sampled_from(ANN_DEVICES),
        tag=st.sampled_from(("bug", "perf", "ship")),
    )
    def mutate_live_tag_without_inc_state(self, target_idx: int, device: str, tag: str) -> None:
        """Drop ``index_meta.inc_state`` before a live tag write to exercise the pre-upgrade fallback."""
        if not self.synced:
            self._ingest()
        conn = open_index_rw(self.index_path, ensure_schema=False)
        try:
            conn.execute("DELETE FROM index_meta WHERE key LIKE 'inc_state%'")
            conn.commit()
        finally:
            conn.close()
        self._inc_state_dropped = True
        self.mutate_live_tag("apply", target_idx, device, tag, prefer_tagged=True)

    @rule(mode=st.sampled_from(["override_high", "override_low", "delete"]), sync_now=st.booleans())
    def change_pricing(self, mode: str, sync_now: bool) -> None:
        if mode == "delete":
            if self.pricing_path.exists():
                self.pricing_path.unlink()
        else:
            scale = 99.0 if mode == "override_high" else 1.5
            self.pricing_path.parent.mkdir(parents=True, exist_ok=True)
            self.pricing_path.write_text(
                f'[[price]]\nmodel = "claude-sonnet-4-5-20250929"\nprovider = "anthropic"\n'
                f"input_per_mtok = {scale}\noutput_per_mtok = {scale * 2}\n"
                f'[[price]]\nmodel = "gpt-5"\nprovider = "openai"\n'
                f"input_per_mtok = {scale}\noutput_per_mtok = {scale * 2}\n",
                encoding="utf-8",
            )
        self._finish_durable_change(sync_now)

    @rule()
    def ingest(self) -> None:
        self._finish_durable_change(True, only_new=True)

    @rule()
    def nuke_and_rebuild(self) -> None:
        was_synced = self.synced and self.index_path.is_file()
        ignore_inc = self._inc_state_dropped
        before_tables = dump_normalized_index(self.index_path, ignore_inc_state=ignore_inc) if was_synced else None
        before_api = _snapshot_read_api(self.index_path) if was_synced else None
        knew = kept_out(meta_by(self.index_path))
        if self.index_path.exists():
            self.index_path.unlink()
        self._rebuild_into(self.index_path)
        with contextlib.closing(open_index_ro(self.index_path)) as conn:
            listed = {(whose or "", ref) for whose, ref in conn.execute("SELECT owner, canonical_ref FROM sessions")}
        knows = kept_out(meta_by(self.index_path))
        gone = {(whose, ref) for whose, refs in knew.items() for ref in refs - knows.get(whose, set())}
        if was_synced and listed.isdisjoint(gone):  # That something was erased the index alone may have known.
            assert dump_normalized_index(self.index_path, ignore_inc_state=ignore_inc) == before_tables
            assert _snapshot_read_api(self.index_path) == before_api
        self.synced = True
        self._inc_state_dropped = False
        self._oracle_checked = True

    def _made_of(self, vault: Path, tags: Path, **others: Any) -> dict[str, Any]:
        """All that an index says that is made of these and nothing else. Of a log with a part that is damaged it says
        no more than of one with a part that is gone: a backup does not copy the part."""
        self.oracle_path.unlink(missing_ok=True)
        given = {"vault_dir": vault, "annotations_dir": tags, **others}
        rebuild_index(index_path=self.oracle_path, device=SERVER, build_atlas=False, **given)
        said = said_of_everything(self.oracle_path)
        self.oracle_path.unlink()
        damaged = {"chunk-altered": "chunk-missing"}
        said["source_ledger"] = [tuple(damaged.get(cell, cell) for cell in row) for row in said["source_ledger"]]
        return said

    @precondition(lambda self: not self.broken)
    @rule()
    def begin_again_from_a_backup(self) -> None:
        """The backup that was made here before is brought up to date, and an index made of it in place says what one
        made of the stores says. One that holds more than there is any more, or a log that was begun anew since, is
        right to say so, and gives way to a new one."""
        target, own = self.root / "backup", self.stores[None]
        stores = {"vault_dir": own.vault_dir, "annotations_dir": own.ann_dir, "accounts_dir": self.accounts_dir}
        for is_new in (not target.exists(), True):
            with patch("os.sync"), contextlib.nullcontext() if is_new else contextlib.suppress(ValueError):
                done = back_up(target, **stores, legacy_db=self.legacy_db)
                holds_more = done.ahead or done.gone or len(list_accounts(target / "accounts")[0]) > len(done.accounts)
                if not (holds_more or done.accounts_left_out):
                    break
            assert not is_new
            shutil.rmtree(target)
        assert (done.own_left_out, done.legacy_left_out) == (None, None)
        old = target / "siftd.db" if self.legacy_db is not None else None
        kept = self._made_of(target / "vault", target / "annotations", accounts_dir=target / "accounts", legacy_db=old)
        here = self._made_of(own.vault_dir, own.ann_dir, accounts_dir=self.accounts_dir, legacy_db=self.legacy_db)
        assert [what for what in here if kept[what] != here[what]] == []

    @in_a_store()
    def begin_again_on_a_new_machine(self) -> None:
        """It pulls what a server has in this store, and says what an index of the store alone says, but for a log that
        cannot be read there and was left out. No server has a log only by the word of another: what it has, whoever
        gets everything from it takes for sure."""
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            new, there = Path(tmp), Store(self.here.vault_dir, self.here.ann_dir, SERVER)
            left_out = {left.log for left in pull(Store(new / "vault", new / "tags", "new"), there).left_out}
            pulled = self._made_of(new / "vault", new / "tags")
            for noted in (server := shutil.copytree(self.here.vault_dir, new / "server")).rglob("received.jsonl"):
                noted.unlink()
            here = self._made_of(server, self.here.ann_dir)
        here["source_ledger"] = [row for row in here["source_ledger"] if log_of(row[2]) not in left_out]
        assert [what for what in here if pulled[what] != here[what]] == []

    @precondition(lambda self: self.other_build is None)
    @rule(ends_after=st.integers(1, 3))
    def another_rebuild_reads_everything(self, ends_after: int) -> None:
        """Somebody else makes the whole index too, which takes long: what it has read by now it puts in place once so
        many ingests have ended."""
        self.other_build = HeldBuild(functools.partial(self._rebuild_into, self.index_path))
        self.other_ends_after = ends_after

    def _another_rebuild_ends(self) -> None:
        """What the index said by the last ingest it says still, whatever the other had read. The other leaves it as it
        is where a store has gone that it has read, as an ingest does."""
        assert self.other_build is not None
        build, self.other_build = self.other_build, None
        try:
            build.go_on()
        except StoresGoneError:
            assert not self.accounts_dir.is_dir() or not any(self.accounts_dir.iterdir())
        self._oracle_checked = False

    def _odd_in_the_vaults(self) -> set[tuple[str | None, str, str, str, int, int]]:
        """What there is to say of the logs as they stand, counted by their lines and without harnesslog."""
        there = set()
        for store in self.stores.values():
            vault = Reader(store.vault_dir)
            for at in vault.sources(prefix="claude_code/"):
                if at.source.count("/") > 1 or vault.generation(at).shape != "lines":
                    continue
                if at.source in NEW_LOG_DAMAGES.values() or self._cannot_be_read(vault, at):
                    continue
                lines = list(vault.lines(at))
                kinds = {n: json.loads(line.data)["type"] for n, line in enumerate(lines, 1) if line.data is not None}
                if len(kinds) < len(lines) and not {"user", "assistant"} & set(kinds.values()):
                    continue  # Erased but for what nobody can read: the index takes it for erased.
                for odd in set(kinds.values()) - {"user", "assistant"}:
                    here = [n for n, kind in kinds.items() if kind == odd]
                    name = UNNAMED if " " in odd else f"type:{odd}"
                    there.add((store.name, at.device, at.source, name, len(here), here[0]))
        return there

    def _cannot_be_read(self, vault: Reader, at: Address) -> bool:
        return any(b"half \\ud800" in line.data for line in vault.lines(at) if line.data is not None)

    def _unread_in_the_vaults(self) -> set[tuple[str | None, str, str, str]]:
        """Which logs nobody can read, as they stand, and what is to be called of it."""
        there = set()
        for store in self.stores.values():
            vault = Reader(store.vault_dir)
            there |= {
                (store.name, device, NEW_LOG_DAMAGES[how], LOG_DAMAGES[how])
                for how, (device, _mend) in store.damaged.items()
            }
            for at in vault.sources(prefix="claude_code/"):
                if at.source.count("/") > 1 or at.source in NEW_LOG_DAMAGES.values():
                    continue
                if self._cannot_be_read(vault, at):
                    there.add((store.name, at.device, at.source, "UnicodeEncodeError"))
        return there

    def _unread_in_the_index(self) -> set[tuple[Any, ...]]:
        unread = get_index_state(self.index_path).unread
        told = [(log.owner, log.at.device, log.at.source, log.kind) for log in unread]
        with contextlib.closing(open_index_ro(self.index_path)) as conn:
            given = conn.execute("SELECT owner, source_device, source_ref FROM sessions").fetchall()
            assert not {(owner, device, source) for owner, device, source, _ in told} & {tuple(row) for row in given}
        assert len(told) == len(set(told))
        return set(told)

    def _odd_in_the_index(self) -> set[tuple[Any, ...]]:
        conn = open_index_ro(self.index_path)
        try:
            told = conn.execute(
                "SELECT owner, device, source, reason, records, line FROM source_ledger WHERE disposition = 'unknown'"
            )
            return {tuple(row) for row in told}
        finally:
            conn.close()

    @invariant()
    def a_second_passes(self) -> None:
        self.now += 1

    @invariant()
    def incremental_index_equals_full_rebuild(self) -> None:
        if self.index_path.is_file():
            for ext in ("-journal", "-wal", "-shm"):
                assert not Path(f"{self.index_path}{ext}").exists(), f"stray sidecar {ext}"
            conn = open_index_ro(self.index_path)
            try:
                assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
                for row in conn.execute(
                    "SELECT l.session_id, l.parent_session_id, MAX(p.id) "
                    "FROM session_links l "
                    "JOIN sessions c ON c.id = l.session_id "
                    "JOIN sessions p ON p.harness = c.harness AND p.external_id = l.parent_external_id "
                    "AND p.owner IS c.owner "
                    "GROUP BY l.rowid"
                ):
                    expected = None if str(row[2]) == str(row[0]) else str(row[2])
                    assert row[1] == expected, f"lineage tie-break mismatch for {row[0]}: {row[1]} != {expected}"
            finally:
                conn.close()
        if self.synced and not self._oracle_checked and self.index_path.is_file():
            self._make_the_oracle()
            assert_indexes_equal(self.index_path, self.oracle_path, ignore_inc_state=self._inc_state_dropped)
            assert self._odd_in_the_index() == self._odd_in_the_vaults()
            unread = self._unread_in_the_index()
            repeats = {(owner, device, source, kind) for owner, device, source, kind in unread if kind == "repeats"}
            assert unread - repeats == self._unread_in_the_vaults() and self._echoes_but_two_are_out(repeats)
            self._oracle_checked = True

    @invariant()
    def nobody_is_told_that_the_index_has_what_it_lacks(self) -> None:
        """Whoever finds nothing is told how many logs the index does not have as they are, whatever was written into
        it since: a tag, or another rebuild. That goes by the times of files where it can, and comes to the same."""
        if not self.index_path.is_file() or self._inc_state_dropped:
            return
        with contextlib.closing(open_index_ro(self.index_path)) as conn:
            record = conn.execute("SELECT value FROM index_meta WHERE key = 'inc_state'").fetchone()
        state, vault_dir = parse_inc_state(record[0]), self.stores[None].vault_dir
        assert state is not None
        noted = source_fingerprints_from_state(state["sources"])
        unread = {source_key(device, source) for whose, device, source, _ in self._unread_in_the_index() if not whose}
        there = scan_vault_fingerprints(vault_dir, device=SERVER).fingerprints
        behind = {key for key in there.keys() - unread if noted.get(key) != there[key]}
        assert logs_not_in(self.index_path, vault_dir, SERVER) == (len(behind), len(unread))
        assert not (self.synced and behind)


TestNukeIndexOracle = NukeIndexMachine.TestCase
TestNukeIndexOracle.settings = settings(max_examples=30, stateful_step_count=17, deadline=None)


def _make_legacy_session(idx: int, ws: str, owner: str, cmd: str, topic: str) -> LegacySession:
    day = 1 + (idx % 20)
    st_at = f"2026-04-{day:02d}T10:{idx % 60:02d}:00Z"
    en_at = f"2026-04-{day:02d}T10:{idx % 60:02d}:30Z"
    ext = f"claude_code::oracle-{idx}"
    conv = Conversation(
        harness="claude_code",
        external_id=ext,
        workspace_path=ws,
        started_at=st_at,
        ended_at=en_at,
        prompts=[
            Prompt(
                external_id=f"p-{idx}",
                timestamp=st_at,
                content=[ContentBlock("text", {"text": f"Investigate topic {topic} session {idx}"})],
                responses=[
                    Response(
                        external_id=f"r-{idx}",
                        timestamp=en_at,
                        model="claude-sonnet-4-5-20250929",
                        provider="anthropic",
                        usage=Usage(input_tokens=400 + idx * 10, output_tokens=100 + idx),
                        attributes={"cache_read_input_tokens": "200"},
                        content=[ContentBlock("text", {"text": f"Resolved topic {topic} for session {idx}"})],
                        tool_calls=[
                            ToolCall(
                                tool_name="file.read",
                                external_id=f"tc-f-{idx}",
                                timestamp=st_at,
                                input={"file_path": f"{ws}/mod.py"},
                                status="success",
                            ),
                            ToolCall(
                                tool_name="shell.execute",
                                external_id=f"tc-s-{idx}",
                                timestamp=en_at,
                                input={"command": cmd},
                                status="success",
                            ),
                        ],
                    )
                ],
            )
        ],
    )
    return LegacySession(
        legacy_id=f"01ORC{idx:021d}",
        harness="claude_code",
        harness_source="anthropic",
        conversation=conv,
        owners=(owner,),
        user_tags=(LegacyTag(name="seed", applied_at=st_at),),
    )


def test_nuke_index_with_vectors_and_atlas_bit_identical(tmp_path: Path) -> None:
    """Nuking index.db with cached vectors reproduces bit-identical atlas_cache + atlas/related payloads."""
    legacy_db = tmp_path / "legacy.db"
    legacy_db.write_bytes(b"stub")
    ann_dir = tmp_path / "annotations"
    vec_dir = tmp_path / "vectors"
    idx = tmp_path / "index.db"
    embedder = _DeterministicEmbedder()
    sessions = [
        _make_legacy_session(i, f"/work/w{i % 3}", "alice", "pytest -q", f"concept_{i} domain_{i % 3}")
        for i in range(6)
    ]

    with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions)):
        rebuild_index(
            index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, vectors_dir=vec_dir, embedder=embedder
        )

    tables = (*_SIFTD_TABLES, "atlas_cache")
    dump1 = _dump_tables(idx, tables)
    atlas1 = get_atlas(idx)
    sid0 = session_id(session_ref("claude_code", canonical_sid("claude_code", sessions[0].conversation.external_id)))
    rel1 = get_related(idx, sid0)

    # Nuke index.db completely and rebuild cold
    idx.unlink()
    with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions)):
        rebuild_index(
            index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, vectors_dir=vec_dir, embedder=embedder
        )

    assert _dump_tables(idx, tables) == dump1
    assert get_atlas(idx) == atlas1
    assert get_related(idx, sid0) == rel1
    assert (
        sqlite3.connect(f"file:{idx}?mode=ro", uri=True).execute("PRAGMA journal_mode").fetchone()[0].lower()
        == "delete"
    )


def test_an_atlas_is_left_out_and_added_without_a_log_read_again(tmp_path: Path) -> None:
    """An index without its atlas lacks only the atlas, and stays in place: whether it is asked for or not."""
    seed_topic_vault(tmp_path / "vault", tmp_path / "logs", prefix="at")
    idx, oracle = tmp_path / "index.db", tmp_path / "oracle.db"
    given: dict[str, Any] = {"vault_dir": tmp_path / "vault", "annotations_dir": tmp_path / "annotations"}
    given |= {"vectors_dir": tmp_path / "vectors", "embedder": _DeterministicEmbedder()}

    def follows(*, build_atlas: bool) -> str:
        stood = idx.stat().st_ino
        status = update_index(index_path=idx, **given, build_atlas=build_atlas).atlas_status
        assert idx.stat().st_ino == stood, "in place"
        return status

    rebuild_index(index_path=idx, **given, build_atlas=False)
    rebuild_index(index_path=oracle, **given)
    assert follows(build_atlas=True) == "ready"
    assert_indexes_equal(idx, oracle)  # added where it was left out

    follows(build_atlas=False)
    assert_indexes_equal(idx, oracle)  # nothing changed: it is still that of these conversations

    log = tmp_path / "logs" / "at-new.jsonl"
    said = {"type": "user", "sessionId": "at-new", "uuid": "u", "timestamp": "2026-07-09T10:00:00Z"}
    log.write_text(json.dumps({**said, "message": {"role": "user", "content": "Descale the kettle"}}) + "\n")
    capture_source(Vault(tmp_path / "vault", "dev-embed"), claude_code.HARNESS, log, force=True)
    follows(build_atlas=False)
    rebuild_index(index_path=oracle, **given, build_atlas=False)
    assert_indexes_equal(idx, oracle)  # what is not of what there is now goes
