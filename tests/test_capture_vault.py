"""Comprehensive capture envelope tests: 9/9 harness headless parity, erasure, tails, sync_lock."""

from __future__ import annotations

import contextlib
import datetime
import fcntl
import functools
import gc
import hashlib
import inspect
import itertools
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tracemalloc
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import ANY
from zoneinfo import ZoneInfo

import pytest
import rawcask._zstd as rawcask_zstd
from harnesslog import (
    Bundle,
    Harness,
    Line,
    NotCacheable,
    SideCache,
    assemble,
    cache_key,
    open_file,
    records,
)
from harnesslog.decoders import (
    HARNESSES,
    aider,
    antigravity_cli,
    claude_code,
    copilot_cli,
    opencode,
    pi_roam,
    vscode,
)
from rawcask import Address, Erased, Reader, Span, Vault, VaultError
from verify.helpers import RoamSession, stopped_at

from siftd.annotations import AnnotationEvent, append_annotation, append_annotations, read_annotations
from siftd.capture import (
    ENVELOPE_VERSION,
    HostFacts,
    ScannedSource,
    capture_all,
    capture_source,
    collect_host_facts,
    encode_segment,
    erase_source,
    erase_sources,
    primary_source_name,
    reconstruct_bundle,
    scan_vault_sources,
    source_id_for,
    spread_erasures,
    sync_lock,
)
from siftd.capture.exchange import (
    ANNOTATIONS,
    ERASURES,
    Chosen,
    Diverged,
    ExchangeError,
    Held,
    Moved,
    Parcel,
    Store,
    Tail,
    TooLarge,
    Unexplained,
    log_of,
    pull,
    push,
    words_of,
)
from siftd.capture.host import Git
from siftd.capture.opencode import TABLES
from siftd.capture.vault import (
    Cut,
    LogTooLarge,
    NotCaptured,
    Owing,
    UnknownFormat,
    cut_sources,
    find_erased_copies,
    naming,
    note_received,
    received_logs,
)
from siftd.capture.wire import parcel_to_json
from siftd.ids import OLD_KINDS, imported_source, session_ref
from siftd.index.fingerprints import scan_vault_fingerprints
from siftd.index.schema import open_index_ro
from siftd.surface.ops import CallContext, update_index_of
from siftd.surface.sync_desk import SyncDesk

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _jsonl_bytes(objs: list[dict]) -> bytes:
    return b"".join(json.dumps(o, separators=(",", ":")).encode("utf-8") + b"\n" for o in objs)


def _encode_varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _encode_ld(field_no: int, payload: bytes) -> bytes:
    return _encode_varint((field_no << 3) | 2) + _encode_varint(len(payload)) + payload


def _make_gen_metadata_protobuf(model_display_name: str) -> bytes:
    return _encode_ld(1, _encode_ld(21, model_display_name.encode("utf-8")))


def _copy_vault_headless(src_vault_root: Path, dst_vault_root: Path, *, delete_source_dir: Path) -> Vault:
    """Copy vault chunks-first under sync_lock, delete origin dir, open as a different device."""
    dst_vault_root.mkdir(parents=True, exist_ok=True)
    with sync_lock(src_vault_root):
        shutil.copy2(src_vault_root / "vault.json", dst_vault_root / "vault.json")
        if (src_vault_root / "chunks").exists():
            shutil.copytree(src_vault_root / "chunks", dst_vault_root / "chunks")
        if (src_vault_root / "devices").exists():
            shutil.copytree(src_vault_root / "devices", dst_vault_root / "devices")
    shutil.rmtree(delete_source_dir)
    assert not delete_source_dir.exists()
    return Vault(dst_vault_root, device="analyzer")


def _snapshot_direct(direct_bundle: Bundle) -> tuple[object, list, str | None, Bundle]:
    """Evaluate a direct bundle BEFORE deleting origin files (required for lines=False harnesses)."""
    a_direct = assemble(direct_bundle)
    r_direct = list(records(direct_bundle))
    if direct_bundle.harness.lines:
        k_direct: str | None = cache_key(direct_bundle)
    else:
        with pytest.raises(NotCacheable):
            cache_key(direct_bundle)
        k_direct = None
    return a_direct, r_direct, k_direct, direct_bundle


def _assert_exact_parity(direct_snap: tuple[object, list, str | None, Bundle], vault_bundle: Bundle) -> None:
    a_direct, r_direct, k_direct, direct_bundle = direct_snap
    a_vault = assemble(vault_bundle)
    assert a_vault.conversations == a_direct.conversations  # type: ignore[attr-defined]
    assert a_vault.ledger == a_direct.ledger  # type: ignore[attr-defined]
    assert a_vault.key == a_direct.key  # type: ignore[attr-defined]
    assert a_vault.key_disagreements == a_direct.key_disagreements  # type: ignore[attr-defined]
    assert list(records(vault_bundle)) == r_direct
    assert vault_bundle.lines == direct_bundle.lines
    assert vault_bundle.held == direct_bundle.held
    if direct_bundle.harness.lines:
        assert cache_key(vault_bundle) == k_direct
    else:
        with pytest.raises(NotCacheable):
            cache_key(vault_bundle)


def _make_opencode_v1_db(db_path: Path, *, wal_uncheckpointed: bool = False) -> sqlite3.Connection | None:
    conn = sqlite3.connect(db_path)
    if wal_uncheckpointed:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.executescript(
        """
        CREATE TABLE session (
            id TEXT PRIMARY KEY, directory TEXT, parent_id TEXT, time_created INTEGER, time_updated INTEGER
        );
        CREATE TABLE message (
            id TEXT PRIMARY KEY, session_id TEXT, data TEXT, time_created INTEGER, time_updated INTEGER
        );
        CREATE TABLE part (
            id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, data TEXT, time_created INTEGER, time_updated INTEGER
        );
        """
    )
    conn.execute("INSERT INTO session VALUES ('oc-s1', '/work/oc', NULL, 1700000000000, 1700000010000)")
    conn.execute(
        "INSERT INTO message VALUES ('m1', 'oc-s1', ?, 1700000001000, 1700000001000)",
        (json.dumps({"role": "user"}),),
    )
    conn.execute(
        "INSERT INTO part VALUES ('p1', 'm1', 'oc-s1', ?, 1700000001000, 1700000001000)",
        (json.dumps({"type": "text", "text": "Inspect open WAL rows"}),),
    )
    conn.commit()
    if wal_uncheckpointed:
        # Add assistant turn after initial checkpoint so it lives ONLY in -wal!
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute(
            "INSERT INTO message VALUES ('m2', 'oc-s1', ?, 1700000005000, 1700000005000)",
            (json.dumps({"role": "assistant", "modelID": "claude-sonnet-4-5", "tokens": {"input": 50, "output": 20}}),),
        )
        conn.execute(
            "INSERT INTO part VALUES ('p2', 'm2', 'oc-s1', ?, 1700000005000, 1700000005000)",
            (json.dumps({"type": "text", "text": "WAL-only answer visible headlessly"}),),
        )
        conn.commit()
        return conn
    conn.close()
    return None


def _make_opencode_v2_db(db_path: Path, name: str = "oc-v2") -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE session_v2 (
            id TEXT PRIMARY KEY, directory TEXT, parent_id TEXT, fork_session_id TEXT,
            time_created INTEGER, time_updated INTEGER
        );
        CREATE TABLE session_message (
            id TEXT PRIMARY KEY, session_id TEXT, type TEXT, seq INTEGER,
            time_created INTEGER, time_updated INTEGER, data TEXT
        );
        CREATE TABLE session_part (
            message_id TEXT, session_id TEXT, ordinal INTEGER, type TEXT, call_id TEXT,
            time_created INTEGER, time_updated INTEGER, data TEXT
        );
        """
    )
    conn.execute("INSERT INTO session_v2 VALUES (?, '/work/oc2', NULL, NULL, 1700000100000, 1700000110000)", (name,))
    conn.execute(
        "INSERT INTO session_message VALUES ('u1', ?, 'user', 1, 1700000101000, 1700000101000, ?)",
        (
            name,
            json.dumps({"text": "Hello v2"}),
        ),
    )
    conn.execute(
        "INSERT INTO session_message VALUES ('a1', ?, 'assistant', 2, 1700000105000, 1700000105000, ?)",
        (
            name,
            json.dumps({"model": {"id": "gpt-5"}, "tokens": {"input": 30, "output": 12}}),
        ),
    )
    conn.execute(
        "INSERT INTO session_part VALUES ('a1', ?, 0, 'text', NULL, 1700000105000, 1700000105000, ?)",
        (
            name,
            json.dumps({"type": "text", "text": "Reply from v2"}),
        ),
    )
    conn.commit()
    conn.close()


#: The folder under that of :func:`log_of_each_harness` in which each harness is to look for its log.
LOG_FOLDERS = {
    "claude_code": "claude",
    "codex_cli": "codex",
    "pi_agent": "pi",
    "antigravity_cli": "antigravity",
    "aider": "aider_proj",
    "opencode": "opencode",
    "vscode": "vscode/workspaceStorage",
    "copilot_cli": "copilot",
    "pi_roam": "roam",
}


def log_of_each_harness(src_root: Path) -> dict[str, tuple[Path, dict]]:
    """Create realistic source files for all 9 harnesses in ``harnesslog.decoders.HARNESSES``."""
    entries: dict[str, tuple[Path, dict]] = {}

    # 1. claude_code (subagent with meta.json sidecar)
    cc_sid = "11111111-2222-3333-4444-555555555555"
    cc_sub_dir = src_root / "claude" / "projects" / "-home-dev-app" / cc_sid / "subagents"
    cc_sub_dir.mkdir(parents=True)
    cc_sub = cc_sub_dir / "agent-abc123.jsonl"
    cc_sub.write_bytes(
        _jsonl_bytes(
            [
                {
                    "type": "user",
                    "uuid": "su-1",
                    "sessionId": cc_sid,
                    "agentId": "abc123",
                    "cwd": "/home/dev/app",
                    "gitBranch": "main",
                    "timestamp": "2026-12-08T10:00:00Z",
                    "message": {"role": "user", "content": "Check auth"},
                },
                {
                    "type": "assistant",
                    "uuid": "sa-1",
                    "sessionId": cc_sid,
                    "agentId": "abc123",
                    "timestamp": "2026-12-08T10:00:05Z",
                    "message": {
                        "id": "m1",
                        "role": "assistant",
                        "model": "claude-haiku-4-5",
                        "content": [{"type": "text", "text": "JWT checks look solid."}],
                        "usage": {"input_tokens": 80, "output_tokens": 20},
                    },
                },
            ]
        )
    )
    (cc_sub_dir / "agent-abc123.meta.json").write_text(
        json.dumps({"agentType": "Explore", "description": "Audit JWT", "model": "claude-haiku-4-5"}),
        encoding="utf-8",
    )
    entries["claude_code"] = (cc_sub, {})

    # 2. codex_cli
    cx_dir = src_root / "codex" / "sessions" / "2026" / "12"
    cx_dir.mkdir(parents=True)
    cx_file = cx_dir / "rollout-2026-12-08-22222222-3333-4444-5555-666666666666.jsonl"
    shutil.copy2(FIXTURES / "codex_cli_minimal.jsonl", cx_file)
    entries["codex_cli"] = (cx_file, {})

    # 3. pi_agent
    pi_dir = src_root / "pi" / ".pi" / "agent" / "sessions" / "-work-app"
    pi_dir.mkdir(parents=True)
    pi_file = pi_dir / "2026-12-08T10-00-00Z_33333333-4444-5555-6666-777777777777.jsonl"
    shutil.copy2(FIXTURES / "pi_agent_minimal.jsonl", pi_file)
    entries["pi_agent"] = (pi_file, {})

    # 4. antigravity_cli (tasks/ dir + history.jsonl + conversations/<cid>.db protobuf)
    ag_root = src_root / "antigravity"
    cid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    ag_logs = ag_root / "brain" / cid / ".system_generated" / "logs"
    ag_tasks = ag_root / "brain" / cid / ".system_generated" / "tasks"
    ag_dbs = ag_root / "conversations"
    ag_logs.mkdir(parents=True)
    ag_tasks.mkdir(parents=True)
    ag_dbs.mkdir(parents=True)
    task_log = ag_tasks / "task-1.log"
    task_log.write_text("UNTRUNCATED TASK LOG\nALL GREEN\n", encoding="utf-8")
    ag_file = ag_logs / "transcript_full.jsonl"
    ag_file.write_bytes(
        _jsonl_bytes(
            [
                {
                    "step_index": 1,
                    "type": "USER_INPUT",
                    "created_at": "2026-12-08T11:00:00Z",
                    "content": "<USER_REQUEST>\nRun tests\n</USER_REQUEST>",
                },
                {
                    "step_index": 2,
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-08T11:00:02Z",
                    "content": "Launching background test run.",
                    "tool_calls": [{"name": "run_command", "args": {"CommandLine": '"pytest"'}}],
                    "input_tokens": 100,
                    "cache_read_tokens": 200,
                    "output_tokens": 30,
                },
                {
                    "step_index": 3,
                    "type": "RUN_COMMAND",
                    "created_at": "2026-12-08T11:00:03Z",
                    "status": "RUNNING",
                    "content": f"Tool is running as a background task with task id: {cid}/task-1",
                },
                {
                    "step_index": 4,
                    "type": "SYSTEM_MESSAGE",
                    "created_at": "2026-12-08T11:00:09Z",
                    "content": f'Task id "{cid}/task-1" finished with result:\nTRUNCATED\nLog: file://{task_log}\n</SYSTEM_MESSAGE>',
                },
            ]
        )
    )
    (ag_root / "history.jsonl").write_bytes(_jsonl_bytes([{"conversationId": cid, "workspace": "/work/ag-repo"}]))
    ag_conn = sqlite3.connect(ag_dbs / f"{cid}.db")
    ag_conn.execute("CREATE TABLE gen_metadata (id INTEGER PRIMARY KEY, data BLOB)")
    ag_conn.execute("INSERT INTO gen_metadata (data) VALUES (?)", (_make_gen_metadata_protobuf("Gemini 3.5 Pro"),))
    ag_conn.commit()
    ag_conn.close()
    entries["antigravity_cli"] = (ag_file, {})

    # 5. aider (local_time=True)
    aider_dir = src_root / "aider_proj"
    aider_dir.mkdir(parents=True)
    aider_file = aider_dir / ".aider.chat.history.md"
    shutil.copy2(FIXTURES / ".aider.chat.history.md", aider_file)
    entries["aider"] = (aider_file, {"tz": ZoneInfo("America/New_York")})

    # 6. opencode (lines=False, SQLite)
    oc_dir = src_root / "opencode"
    oc_dir.mkdir(parents=True)
    oc_file = oc_dir / "opencode.db"
    _make_opencode_v2_db(oc_file)
    entries["opencode"] = (oc_file, {})

    # 7. vscode (lines=False, JSONL patches + workspace.json)
    vs_hash = src_root / "vscode" / "workspaceStorage" / "deadbeef"
    vs_chat = vs_hash / "chatSessions"
    vs_chat.mkdir(parents=True)
    (vs_hash / "workspace.json").write_text(json.dumps({"folder": "file:///work/vs-proj"}), encoding="utf-8")
    vs_file = vs_chat / "vscode-turn-patches.jsonl"
    shutil.copy2(FIXTURES / "vscode_turn_patches.jsonl", vs_file)
    entries["vscode"] = (vs_file, {})

    # 8. copilot_cli
    cp_dir = src_root / "copilot" / ".copilot" / "session-state" / "cp-sess-1"
    cp_dir.mkdir(parents=True)
    cp_file = cp_dir / "events.jsonl"
    shutil.copy2(FIXTURES / "copilot_cli_minimal.jsonl", cp_file)
    entries["copilot_cli"] = (cp_file, {})

    # 9. pi_roam (a database, captured as a journal)
    roam = RoamSession(src_root / "roam" / "default" / "workers", "99999999-0000-4000-8000-000000000001")
    roam.ask(1, "Count the trays")
    agent = roam.send_agent(1)
    roam.ask(agent, "Count them again")
    roam.answer(agent, "Twelve")
    roam.answer(1, "Twelve trays")
    entries["pi_roam"] = (roam.path, {})

    return entries


# ---------------------------------------------------------------------------
# 1. 9/9 Harness Headless Decode Parity (Origin Deleted!)
# ---------------------------------------------------------------------------


def test_all_nine_harnesses_headless_decode_parity_after_deleting_origin(tmp_path: Path) -> None:
    """Every harness in HARNESSES decodes bit-identically headlessly AFTER deleting all origin files."""
    src_root = tmp_path / "origins"
    corpus = log_of_each_harness(src_root)
    assert set(corpus) == {h.name for h in HARNESSES}, "test must cover every harness in HARNESSES"

    vault_a = Vault(tmp_path / "vault_a", device="laptop")
    cache = SideCache()
    direct_snaps: dict[str, tuple[object, list, str | None, Bundle]] = {}
    captured_addrs: dict[str, Address] = {}

    for harness in HARNESSES:
        path, opts = corpus[harness.name]
        tz = opts.get("tz")
        direct_snaps[harness.name] = _snapshot_direct(open_file(harness, path, tz=tz, cache=cache))
        hf = HostFacts(git_remote="git@example.com:org/repo.git", branch="main", tz=tz or ZoneInfo("UTC"))
        res = capture_source(vault_a, harness, path, host_facts=hf, cache=cache, force=True)
        captured_addrs[harness.name] = res.address

        # Repeat capture is strictly idempotent
        res2 = capture_source(vault_a, harness, path, host_facts=hf, cache=cache, force=True)
        assert res2.primary.reason == "unchanged"
        assert res2.facts_pass.reason == "unchanged"

    # Copy vault under sync_lock, DELETE ALL origin files, open as different device
    vault_b = _copy_vault_headless(tmp_path / "vault_a", tmp_path / "vault_b", delete_source_dir=src_root)

    for harness in HARNESSES:
        primaries = [found.address for found in scan_vault_sources(vault_b, harnesses=(harness,))]
        assert primaries == [Address("laptop", captured_addrs[harness.name].source)]
        env = reconstruct_bundle(vault_b, harness, captured_addrs[harness.name])
        _assert_exact_parity(direct_snaps[harness.name], env.bundle)

        # Host facts round-trip cleanly without leaking tz onto non-local-time harnesses
        assert env.host_facts.git_remote == "git@example.com:org/repo.git"
        assert env.host_facts.branch == "main"
        if harness.local_time:
            assert env.bundle.tz == ZoneInfo("America/New_York")
        else:
            assert env.bundle.tz is None

    # Spot-check sidecar & facts preservation after origin deletion
    env_cc = reconstruct_bundle(vault_b, claude_code.HARNESS, captured_addrs["claude_code"])
    assert assemble(env_cc.bundle).conversations[0].attributes["subagent_type"] == "Explore"
    env_ag = reconstruct_bundle(vault_b, antigravity_cli.HARNESS, captured_addrs["antigravity_cli"])
    ag_conv = assemble(env_ag.bundle).conversations[0]
    assert ag_conv.workspace_path == "/work/ag-repo"
    assert ag_conv.prompts[0].responses[0].model == "Gemini 3.5 Pro"
    assert ag_conv.prompts[0].responses[0].tool_calls[0].result == {"output": "UNTRUNCATED TASK LOG\nALL GREEN\n"}
    env_vs = reconstruct_bundle(vault_b, vscode.HARNESS, captured_addrs["vscode"])
    assert assemble(env_vs.bundle).conversations[0].workspace_path == "/work/vs-proj"


# ---------------------------------------------------------------------------
# 2. lines=False Snapshot Handling (OpenCode WAL, VS Code JSON/JSONL, Cleanup)
# ---------------------------------------------------------------------------


def test_opencode_uncheckpointed_wal_and_checkpoint_transition(tmp_path: Path) -> None:
    src_root = tmp_path / "oc_src"
    src_root.mkdir()
    db_path = src_root / "opencode.db"
    live_conn = _make_opencode_v1_db(db_path, wal_uncheckpointed=True)
    assert live_conn is not None
    assert db_path.with_name("opencode.db-wal").stat().st_size > 0

    try:
        direct_wal = open_file(opencode.HARNESS, db_path)
        a_direct_wal = assemble(direct_wal)
        assert len(a_direct_wal.conversations[0].prompts[0].responses) == 1

        vault_a = Vault(tmp_path / "vault_a", device="laptop")
        res1 = capture_source(vault_a, opencode.HARNESS, db_path)
        assert "wal" in res1.side_passes

        # Now checkpoint and remove WAL; capture again -> side_manifest marks wal absent
        live_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        live_conn.execute("PRAGMA journal_mode=DELETE")
        live_conn.close()
        live_conn = None
        assert not db_path.with_name("opencode.db-wal").exists()

        direct_post = open_file(opencode.HARNESS, db_path)
        a_direct_post = assemble(direct_post)
        res2 = capture_source(vault_a, opencode.HARNESS, db_path)
        assert "wal" not in res2.side_passes
    finally:
        if live_conn is not None:
            live_conn.close()

    vault_b = _copy_vault_headless(tmp_path / "vault_a", tmp_path / "vault_b", delete_source_dir=src_root)
    env = reconstruct_bundle(vault_b, opencode.HARNESS, res2.address)
    assert assemble(env.bundle).conversations == a_direct_post.conversations == a_direct_wal.conversations
    # Stale WAL was NOT resurrected into the staging directory
    staged = Path(env.bundle.path)
    assert not staged.with_name(staged.name + "-wal").exists()

    # Verify weakref finalizer cleans up the staging temp directory
    stage_root = staged.parent.parent.parent
    assert stage_root.is_dir()
    del env
    gc.collect()
    assert not stage_root.exists()


def test_opencode_wal_only_rows_survive_origin_deletion(tmp_path: Path) -> None:
    src_root = tmp_path / "oc_wal_src"
    src_root.mkdir()
    db_path = src_root / "opencode.db"
    live_conn = _make_opencode_v1_db(db_path, wal_uncheckpointed=True)
    assert live_conn is not None
    try:
        direct = open_file(opencode.HARNESS, db_path)
        direct_a = assemble(direct)
        vault_a = Vault(tmp_path / "vault_a", device="laptop")
        res = capture_source(vault_a, opencode.HARNESS, db_path)
    finally:
        live_conn.close()

    vault_b = _copy_vault_headless(tmp_path / "vault_a", tmp_path / "vault_b", delete_source_dir=src_root)
    env = reconstruct_bundle(vault_b, opencode.HARNESS, res.address)
    vault_a_res = assemble(env.bundle)
    assert vault_a_res.conversations == direct_a.conversations
    assert (
        vault_a_res.conversations[0].prompts[0].responses[0].content[0].content["text"]
        == "WAL-only answer visible headlessly"
    )


def test_vscode_empty_window_json_and_erased_workspace_side(tmp_path: Path) -> None:
    src_root = tmp_path / "vs_src"
    empty_win = src_root / "globalStorage" / "emptyWindowChatSessions"
    empty_win.mkdir(parents=True)
    json_path = empty_win / "empty-win-1.json"
    json_path.write_text(
        json.dumps(
            {
                "version": 3,
                "sessionId": "empty-win-1",
                "creationDate": 1700000000000,
                "requests": [
                    {
                        "requestId": "r1",
                        "responseId": "rsp1",
                        "timestamp": 1700000000000,
                        "message": {"text": "Quick question"},
                        "response": [{"value": "Quick answer"}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    direct_snap = _snapshot_direct(open_file(vscode.HARNESS, json_path))
    vault_a = Vault(tmp_path / "vault_a", device="laptop")
    res = capture_source(vault_a, vscode.HARNESS, json_path)
    assert "workspace" not in res.side_passes

    vault_b = _copy_vault_headless(tmp_path / "vault_a", tmp_path / "vault_b", delete_source_dir=src_root)
    env = reconstruct_bundle(vault_b, vscode.HARNESS, res.address)
    _assert_exact_parity(direct_snap, env.bundle)
    assert assemble(env.bundle).conversations[0].workspace_path is None

    # Now test workspace.json present -> erased -> degrades cleanly to workspace_path=None
    ws_dir = tmp_path / "vs_ws" / "workspaceStorage" / "h1"
    (ws_dir / "chatSessions").mkdir(parents=True)
    (ws_dir / "workspace.json").write_text(json.dumps({"folder": "file:///secret/proj"}), encoding="utf-8")
    p2 = ws_dir / "chatSessions" / "s2.jsonl"
    shutil.copy2(FIXTURES / "vscode_turn_patches.jsonl", p2)
    res2 = capture_source(vault_a, vscode.HARNESS, p2)
    erase_source(vault_a, Address("laptop", f"{res2.source}/side/workspace"), reason="redact workspace")
    env_tomb = reconstruct_bundle(vault_a, vscode.HARNESS, res2.address, erased_policy="tombstone")
    assert env_tomb.erased_side_roles == ("workspace",)
    assert assemble(env_tomb.bundle).conversations[0].workspace_path is None
    with pytest.raises(VaultError) as exc_info:
        reconstruct_bundle(vault_a, vscode.HARNESS, res2.address, erased_policy="error")
    assert exc_info.value.code == "erased"


# ---------------------------------------------------------------------------
# 3. gen.terminated Held-Tail Peeling
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("case_name", "tail_bytes"),
    [
        ("truncated_json", b'{"type":"user","uuid":"u-2","message":{"role":"us'),
        (
            "valid_json_no_newline",
            b'{"type":"user","uuid":"u-2","sessionId":"s-tail","timestamp":"2026-12-08T13:00:05Z",'
            b'"message":{"role":"user","content":"no nl"}}',
        ),
        ("only_partial", b'{"type":"user","partial":true'),
    ],
)
def test_gen_terminated_held_tail_peeling(tmp_path: Path, case_name: str, tail_bytes: bytes) -> None:
    base = _jsonl_bytes(
        [
            {
                "type": "user",
                "uuid": "u-1",
                "sessionId": "s-tail",
                "timestamp": "2026-12-08T13:00:00Z",
                "message": {"role": "user", "content": "hi"},
            },
            {
                "type": "assistant",
                "uuid": "a-1",
                "sessionId": "s-tail",
                "timestamp": "2026-12-08T13:00:01Z",
                "message": {"id": "m1", "role": "assistant", "content": [{"type": "text", "text": "yo"}]},
            },
        ]
    )
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    p = src_dir / f"{case_name}.jsonl"
    p.write_bytes(tail_bytes if case_name == "only_partial" else base + tail_bytes)

    direct_snap = _snapshot_direct(open_file(claude_code.HARNESS, p))
    vault_a = Vault(tmp_path / "vault_a", device="laptop")
    cap = capture_source(vault_a, claude_code.HARNESS, p, force=True)

    vault_b = _copy_vault_headless(tmp_path / "vault_a", tmp_path / "vault_b", delete_source_dir=src_dir)
    assert vault_b.generation(cap.address).terminated is False

    env_peeled = reconstruct_bundle(vault_b, claude_code.HARNESS, cap.address, peel_unterminated=True)
    env_naive = reconstruct_bundle(vault_b, claude_code.HARNESS, cap.address, peel_unterminated=False)

    _assert_exact_parity(direct_snap, env_peeled.bundle)
    assert env_peeled.peeled_held is True
    assert env_naive.peeled_held is False
    assert cache_key(env_naive.bundle) != direct_snap[2]


def test_growth_after_forced_partial_seal_and_erased_unterminated_tail(tmp_path: Path) -> None:
    base = _jsonl_bytes(
        [
            {
                "type": "user",
                "uuid": "u-1",
                "sessionId": "s-grow",
                "timestamp": "2026-12-08T13:00:00Z",
                "message": {"role": "user", "content": "hi"},
            },
            {
                "type": "assistant",
                "uuid": "a-1",
                "sessionId": "s-grow",
                "timestamp": "2026-12-08T13:00:01Z",
                "message": {"id": "m1", "role": "assistant", "content": [{"type": "text", "text": "yo"}]},
            },
        ]
    )
    p = tmp_path / "growing.jsonl"
    p.write_bytes(base + b'{"type":"user","part')

    vault = Vault(tmp_path / "vault", device="laptop")
    c1 = capture_source(vault, claude_code.HARNESS, p, force=True)
    assert c1.address.generation == 1
    assert vault.generation(c1.address).terminated is False

    # Completing the line forks generation 2 with terminated=True
    p.write_bytes(
        base + b'{"type":"user","uuid":"u-2","sessionId":"s-grow","timestamp":"2026-12-08T13:00:05Z",'
        b'"message":{"role":"user","content":"done"}}\n'
    )
    c2 = capture_source(vault, claude_code.HARNESS, p, force=True)
    assert c2.address.generation == 2
    assert vault.generation(c2.address).terminated is True

    # Erasing line 3 (unterminated partial tail) in gen 1
    erase_source(vault, Address("laptop", c1.source, 1, 3), reason="secret in partial tail")
    env_tomb = reconstruct_bundle(vault, claude_code.HARNESS, Address("laptop", c1.source, 1), peel_unterminated=True)
    assert env_tomb.generation.terminated is False
    assert env_tomb.peeled_held is True
    assert env_tomb.erased_lines == (3,)
    assert len(env_tomb.bundle.lines) == 2

    with pytest.raises(VaultError) as exc_info:
        reconstruct_bundle(vault, claude_code.HARNESS, Address("laptop", c1.source, 1), erased_policy="error")
    assert exc_info.value.code == "erased"

    # Gen 2 is completely untouched
    env_g2 = reconstruct_bundle(vault, claude_code.HARNESS, c2.address)
    assert len(env_g2.bundle.lines) == 3
    assert env_g2.erased_lines == ()


# ---------------------------------------------------------------------------
# 4. Erase Tombstones, Chunk Purging, Whole-Source Erase, Side-Dir Edge Cases
# ---------------------------------------------------------------------------


def test_mid_session_line_erase_tombstones_offsets_and_cache_keys(tmp_path: Path) -> None:
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    p = src_dir / "sess-erase.jsonl"
    raw_lines = [
        json.dumps(obj, separators=(",", ":")).encode("utf-8") + b"\n"
        for obj in [
            {
                "type": "user",
                "uuid": "u-1",
                "sessionId": "sess-erase",
                "cwd": "/repo",
                "timestamp": "2026-12-08T14:00:00Z",
                "message": {"role": "user", "content": "Read .env"},
            },
            {
                "type": "assistant",
                "uuid": "a-1",
                "sessionId": "sess-erase",
                "timestamp": "2026-12-08T14:00:01Z",
                "message": {
                    "id": "m1",
                    "role": "assistant",
                    "model": "claude-sonnet-4-5",
                    "content": [{"type": "tool_use", "id": "call_1", "name": "Read", "input": {"file_path": ".env"}}],
                },
            },
            {
                "type": "user",
                "uuid": "u-2",
                "sessionId": "sess-erase",
                "timestamp": "2026-12-08T14:00:02Z",
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "call_1", "content": "API_KEY=sk-ant-SECRET999"}
                    ],
                },
            },
            {
                "type": "assistant",
                "uuid": "a-2",
                "sessionId": "sess-erase",
                "timestamp": "2026-12-08T14:00:03Z",
                "message": {
                    "id": "m2",
                    "role": "assistant",
                    "model": "claude-sonnet-4-5",
                    "content": [{"type": "text", "text": "Done."}],
                },
            },
        ]
    ]
    p.write_bytes(b"".join(raw_lines))

    orig_bundle = open_file(claude_code.HARNESS, p)
    shorter_bundle = Bundle.of(claude_code.HARNESS, p, b"".join(raw_lines[:2] + raw_lines[3:]), side={"meta": None})
    blank_bundle = Bundle.of(
        claude_code.HARNESS, p, b"".join(raw_lines[:2] + [b"\n"] + raw_lines[3:]), side={"meta": None}
    )

    vault_a = Vault(tmp_path / "vault_a", device="laptop")
    cap = capture_source(vault_a, claude_code.HARNESS, p, force=True)
    erased = erase_source(vault_a, Address("laptop", cap.source, 1, 3), reason="secret in tool_result")
    assert len(erased.removed) == 1

    # Secret bytes are physically absent from every .zst chunk on disk
    for zst in (tmp_path / "vault_a" / "chunks").glob("*/*.zst"):
        assert b"SECRET999" not in rawcask_zstd.decompress(zst.read_bytes())

    vault_b = _copy_vault_headless(tmp_path / "vault_a", tmp_path / "vault_b", delete_source_dir=src_dir)
    env = reconstruct_bundle(vault_b, claude_code.HARNESS, cap.address, erased_policy="tombstone")
    assert env.erased_lines == (3,)
    assert env.bundle.lines[2] == Line(3, None, None)
    assert env.bundle.lines[3].n == 4
    assert env.bundle.lines[3].offset == sum(len(x) for x in raw_lines[:3])

    a_erased = assemble(env.bundle)
    assert a_erased.ledger.lines == {"unit": 3, "erased": 1}
    assert a_erased.conversations[0].prompts[0].responses[0].tool_calls[0].status == "pending"
    assert len({cache_key(orig_bundle), cache_key(env.bundle), cache_key(shorter_bundle), cache_key(blank_bundle)}) == 4

    with pytest.raises(VaultError) as exc_info:
        reconstruct_bundle(vault_b, claude_code.HARNESS, cap.address, erased_policy="error")
    assert exc_info.value.code == "erased"

    with pytest.raises(ValueError, match="unknown erased_policy"):
        reconstruct_bundle(vault_b, claude_code.HARNESS, cap.address, erased_policy="invalid")  # type: ignore[arg-type]


def test_whole_source_erase_sweeps_envelope_children_and_blobs(tmp_path: Path) -> None:
    src_root = tmp_path / "origins"
    corpus = log_of_each_harness(src_root)
    vault = Vault(tmp_path / "vault", device="laptop")

    ag_path = corpus["antigravity_cli"][0]
    cap_ag = capture_source(vault, antigravity_cli.HARNESS, ag_path, force=True)
    erased_ag = erase_source(vault, Address("laptop", cap_ag.source), reason="full redact", gc=True)
    assert len(erased_ag.removed) >= 3  # primary + task log + facts.json
    assert erased_ag.held_by == ()
    for zst in (tmp_path / "vault" / "chunks").glob("*/*.zst"):
        raw = rawcask_zstd.decompress(zst.read_bytes())
        assert b"UNTRUNCATED TASK LOG" not in raw
        assert b"Gemini 3.5 Pro" not in raw

    # Headless tombstone decode yields zero conversations and records erased side role
    env_ag = reconstruct_bundle(vault, antigravity_cli.HARNESS, Address("laptop", cap_ag.source))
    assert assemble(env_ag.bundle).conversations == []
    assert env_ag.erased_side_roles == ("tasks/task-1.log",)

    # Whole-source erase on a lines=False blob (OpenCode) raises VaultError("erased") on reconstruct
    oc_path = corpus["opencode"][0]
    cap_oc = capture_source(vault, opencode.HARNESS, oc_path)
    erase_source(vault, Address("laptop", cap_oc.source), reason="wipe db", gc=True)
    with pytest.raises(VaultError) as exc_info:
        reconstruct_bundle(vault, opencode.HARNESS, Address("laptop", cap_oc.source))
    assert exc_info.value.code == "erased"


def test_antigravity_empty_tasks_dir_deleted_side_file_and_erased_task_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ag_root = tmp_path / "ag_root"
    cid = "bbbbbbbb-1111-2222-3333-444444444444"
    logs_dir = ag_root / "brain" / cid / ".system_generated" / "logs"
    tasks_dir = ag_root / "brain" / cid / ".system_generated" / "tasks"
    logs_dir.mkdir(parents=True)
    tasks_dir.mkdir(parents=True)  # exists, empty!
    tpath = logs_dir / "transcript_full.jsonl"
    tpath.write_bytes(
        _jsonl_bytes([{"step_index": 1, "type": "USER_INPUT", "created_at": "2026-12-08T12:00:00Z", "content": "hi"}])
    )

    vault = Vault(tmp_path / "vault", device="laptop")
    cap = capture_source(vault, antigravity_cli.HARNESS, tpath, force=True)
    direct_empty = open_file(antigravity_cli.HARNESS, tpath)
    env_empty = reconstruct_bundle(vault, antigravity_cli.HARNESS, cap.address)
    assert env_empty.bundle.side == {"tasks": {}}
    assert cache_key(env_empty.bundle) == cache_key(direct_empty)

    # Create ephemeral task file -> capture -> delete -> re-capture -> must NOT be resurrected
    ephemeral = tasks_dir / "ephemeral.log"
    ephemeral.write_text("temp secret", encoding="utf-8")
    capture_source(vault, antigravity_cli.HARNESS, tpath, force=True)
    ephemeral.unlink()
    capture_source(vault, antigravity_cli.HARNESS, tpath, force=True)
    env_after_del = reconstruct_bundle(vault, antigravity_cli.HARNESS, cap.address)
    assert env_after_del.bundle.side == {"tasks": {}}
    assert cache_key(env_after_del.bundle) == cache_key(open_file(antigravity_cli.HARNESS, tpath))

    # Prefix-scan fallback when facts.json itself is erased
    erase_source(vault, Address("laptop", f"{cap.source}/facts.json"), reason="drop facts")
    env_fallback = reconstruct_bundle(vault, antigravity_cli.HARNESS, cap.address, erased_policy="tombstone")
    assert "ephemeral.log" in (env_fallback.bundle.side.get("tasks") or {})
    with pytest.raises(VaultError) as exc_info:
        reconstruct_bundle(vault, antigravity_cli.HARNESS, cap.address, erased_policy="error")
    assert exc_info.value.code == "erased"

    # The index has seen what stands beside each log, and does not go through the whole vault for each again
    (log,) = scan_vault_fingerprints(vault.root, device="laptop").logs.values()
    monkeypatch.setattr(Reader, "sources", lambda *_, **__: pytest.fail("the whole vault for one log"))
    env_known = reconstruct_bundle(vault, antigravity_cli.HARNESS, cap.address, beside=log.beside)
    assert env_known.bundle.side == env_fallback.bundle.side


# ---------------------------------------------------------------------------
# 5. sync_lock, Open Tail, capture_all, collect_host_facts, Helpers
# ---------------------------------------------------------------------------


def test_sync_lock_blocks_exclusive_lock_and_allows_shared(tmp_path: Path) -> None:
    vault_root = tmp_path / "vault"
    vault = Vault(vault_root, device="homelab")
    manifest = vault_root / "vault.json"

    with sync_lock(vault_root):
        # Another shared lock succeeds
        fd_sh = os.open(manifest, os.O_RDONLY)
        try:
            fcntl.flock(fd_sh, fcntl.LOCK_SH | fcntl.LOCK_NB)
            fcntl.flock(fd_sh, fcntl.LOCK_UN)
        finally:
            os.close(fd_sh)

        # Exclusive lock (like erase/settle) is blocked while sync_lock is held
        fd_ex = os.open(manifest, os.O_RDONLY)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd_ex, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd_ex)

    # Once sync_lock exits, exclusive lock and settle() proceed cleanly
    fd_ex2 = os.open(manifest, os.O_RDONLY)
    try:
        fcntl.flock(fd_ex2, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd_ex2, fcntl.LOCK_UN)
    finally:
        os.close(fd_ex2)
    assert vault.settle() == ()


def test_unsealed_open_tail_live_vs_headless(tmp_path: Path) -> None:
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    p = src_dir / "live.jsonl"
    p.write_bytes(
        _jsonl_bytes(
            [
                {
                    "type": "user",
                    "uuid": "u-1",
                    "sessionId": "live-1",
                    "timestamp": "2026-12-08T15:00:00Z",
                    "message": {"role": "user", "content": "live turn"},
                }
            ]
        )
    )
    direct_snap = _snapshot_direct(open_file(claude_code.HARNESS, p))
    vault_a = Vault(tmp_path / "vault_a", device="laptop")
    cap = capture_source(vault_a, claude_code.HARNESS, p, force=False, idle_after=900.0)
    assert cap.primary.lines == 0 and cap.primary.held == p.stat().st_size

    # Origin device with tail=True matches open_file
    env_live = reconstruct_bundle(vault_a, claude_code.HARNESS, cap.address, tail=True)
    _assert_exact_parity(direct_snap, env_live.bundle)

    # Copied headless vault sees 0 sealed lines
    vault_b = _copy_vault_headless(tmp_path / "vault_a", tmp_path / "vault_b", delete_source_dir=src_dir)
    env_headless = reconstruct_bundle(vault_b, claude_code.HARNESS, cap.address, tail=True)
    assert env_headless.bundle.lines == ()


def test_capture_all_discovers_all_nine_harnesses_and_respects_empty_roots(tmp_path: Path) -> None:
    src_root = tmp_path / "origins"
    log_of_each_harness(src_root)
    roots = {name: [src_root / folder] for name, folder in LOG_FOLDERS.items()}
    vault = Vault(tmp_path / "vault", device="laptop")
    results = capture_all(vault, harnesses=HARNESSES, roots=roots, tz=ZoneInfo("UTC"), force=True)
    assert len(results) == len(HARNESSES) == 9

    # Passing an explicit empty root list skips the harness instead of scanning default user home
    empty_res = capture_all(vault, harnesses=[claude_code.HARNESS], roots={"claude_code": []}, force=True)
    assert empty_res == []

    # Verify facts.json envelope version and scan_vault_sources device filter
    for res in results:
        doc = json.loads(vault.read(Address("laptop", f"{res.source}/facts.json")).decode("utf-8"))
        assert doc["v"] == ENVELOPE_VERSION
    assert not [*scan_vault_sources(vault, harnesses=(claude_code.HARNESS,), device="other-box")]
    assert len([*scan_vault_sources(vault, harnesses=(claude_code.HARNESS,), device="laptop")]) == 1


def _git(folder: Path, *args: str) -> None:
    who = [flag for name in ("name=Test", "email=t@example.com") for flag in ("-c", f"user.{name}")]
    subprocess.run(["git", *who, "-C", str(folder), *args], check=True, capture_output=True)


def _repository(folder: Path, remote: str | None = None, branch: str = "main") -> Path:
    """A git repository with one commit."""
    folder.mkdir(parents=True)
    _git(folder, "init", "-b", branch)
    if remote is not None:
        _git(folder, "remote", "add", "origin", remote)
    _git(folder, "commit", "--allow-empty", "-m", "init")
    return folder


def test_git_says_which_repository_a_folder_is_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The main folder of it, wherever a worktree of it stands. That there is none is something to know too, and is not
    said where git cannot tell: the folder is gone."""
    remote = "https://example.com/org/repo.git"
    repo = _repository(tmp_path / "repo", remote, "feat/envelope")
    (repo / "docs").mkdir()
    _git(repo, "worktree", "add", str(tmp_path / "else" / "fix"))
    _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(_repository(tmp_path / "part")), "part")
    _git(tmp_path, "clone", "--bare", str(repo), str(tmp_path / "bare.git"))
    _git(tmp_path, "clone", "--bare", str(repo), str(tmp_path / "flat" / ".bare"))
    for bare, work in ((tmp_path / "bare.git", tmp_path / "of-bare"), (tmp_path / "flat/.bare", tmp_path / "flat/fix")):
        _git(bare, "worktree", "add", "-b", "other", str(work))
    (tmp_path / "plain").mkdir()
    places = (
        ("repo", "repo"),
        ("repo/docs", "repo"),
        ("else/fix", "repo"),
        ("repo/part", "repo/part"),
        ("bare.git", "bare.git"),
        ("of-bare", "bare.git"),
        ("flat/fix", "flat"),
        ("plain", ""),
        ("gone", None),
    )
    for of_the_caller in (None, str(tmp_path / "part" / ".git")):  # as a hook of that repository would have it
        with monkeypatch.context() as patched:
            patched.setenv("GIT_DIR", of_the_caller) if of_the_caller else None
            told = {folder: collect_host_facts(tmp_path / folder).repository for folder, _ in places}
        assert told == {folder: str(tmp_path / at) if at else at for folder, at in places}
    with monkeypatch.context() as patched:
        # Git says nothing of another person's repository, unless told to trust it: not that there is none.
        patched.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
        for config in ("GIT_CONFIG_SYSTEM", "GIT_CONFIG_GLOBAL"):  # as on GitHub's machines, for every folder
            patched.setenv(config, os.devnull)
        assert collect_host_facts(repo) == HostFacts()
    zone = ZoneInfo("UTC")
    assert collect_host_facts(tmp_path / "plain", tz=zone) == HostFacts(tz=zone, repository="")
    assert collect_host_facts(None) == collect_host_facts(tmp_path / "gone") == HostFacts()
    assert collect_host_facts(repo, tz=zone) == HostFacts(remote, None, zone, str(repo))


def test_the_branch_is_the_one_that_was_checked_out_when_a_log_was_last_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of a log that names none, however long ago that was: git notes when it goes from one to another, and before its
    first note, or on no branch, none is known. What was known of a log stays, until that goes on. The zone of its
    times is the one that it was written in too."""
    repo = tmp_path / "repo"
    repo.mkdir()
    for when, does in (
        (1000, ["init", "-b", "main"]),
        (1000, ["commit", "--allow-empty", "-m", "init"]),
        (2000, ["switch", "-c", "fix/a"]),
        (3000, ["commit", "--allow-empty", "-m", "checkout: moving from main to docs"]),
        (4000, ["checkout", "--detach"]),
        (5000, ["switch", "main"]),
    ):
        monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{when} +0000")
        _git(repo, *does)
    log = repo / ".aider.chat.history.md"
    shutil.copy2(FIXTURES / log.name, log)

    def captured(device: str, written: int) -> HostFacts:
        os.utime(log, (written, written))
        vault = Vault(tmp_path / "vault", device=device)
        return reconstruct_bundle(
            vault, aider.HARNESS, capture_source(vault, aider.HARNESS, log, source_id="x", force=True).address
        ).host_facts

    monkeypatch.setattr("siftd.capture.vault.local_tz", lambda: ZoneInfo("Europe/Berlin"))
    for written, branch in (
        (900, None),
        (1000, "main"),
        (2500, "fix/a"),
        (3500, "fix/a"),
        (4500, None),
        (9999, "main"),
    ):
        assert captured(f"d{written}", written).branch == branch, written
    monkeypatch.setattr("siftd.capture.vault.local_tz", lambda: ZoneInfo("Asia/Tokyo"))
    for goes_on, branch, zone in ((False, "fix/a", "Europe/Berlin"), (True, "main", "Asia/Tokyo")):
        with log.open("a") as more:
            more.write("\n#### and more\n" if goes_on else "")
        assert (facts := captured("d2500", 9999)).branch == branch and str(facts.tz) == zone


def test_a_drive_that_gives_no_answer_keeps_nobody_waiting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A git that comes to no end, and cannot be killed either, stands for one that asks about a network drive that is
    gone. The folders there are not asked about one by one, others are, and the drive is again when it had time to come
    back."""
    drive, here, asked = tmp_path / "net" / "drive", tmp_path / "here", tmp_path / "asked"
    fake = tmp_path / "bin" / "git"
    fake.parent.mkdir()
    gone = f'[ -e "{tmp_path}/back" ] || case "$2/" in "{drive}/"*) exec sleep 60;; esac'
    fake.write_text(f'#!/bin/sh\necho "$2" >> "{asked}"\n{gone}\nexec {shutil.which("git")} "$@"\n')
    fake.chmod(0o755)
    code = [drive / "code" / str(n) for n in range(3)]
    for folder in (here, *code):
        folder.mkdir(parents=True)
        _git(folder, "init", "-q")
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")
    stuck: list[subprocess.Popen[str]] = []
    git = Git()
    with monkeypatch.context() as patched:
        patched.setattr(subprocess.Popen, "kill", lambda git: stuck.append(git))
        assert [git.of(folder).repository for folder in code] == [None] * 3
        assert git.of(here).repository == str(here)
        patched.setattr("siftd.capture.host.SILENT_S", 0.0)
        assert git.of(code[0]).repository is None
    on_the_drive = [folder for folder in asked.read_text().splitlines() if folder.startswith(str(drive))]
    assert on_the_drive == [str(code[0]), str(drive)] and len(stuck) == 2

    (tmp_path / "back").touch()
    for one in stuck:
        one.kill()
        one.wait()
    assert git.of(code[0]).repository is None
    monkeypatch.setattr("siftd.capture.host.SILENT_S", 0.0)
    assert [git.of(folder).repository for folder in code] == [str(folder) for folder in code]


def _every_byte(vault_dir: Path) -> bytes:
    """All that a vault has, also what it keeps compressed."""
    vault = Reader(vault_dir)
    kept = [
        vault.read(replace(at, generation=n + 1))
        for at in vault.sources()
        for n in range(vault.generation(at).address.generation)
    ]
    return b"\n".join([*kept, *(path.read_bytes() for path in vault_dir.rglob("*") if path.is_file())])


def test_where_a_conversation_ran_is_asked_when_its_log_is_captured_and_kept(tmp_path: Path) -> None:
    """Of every harness whose logs say a folder, whichever way they do. It stays known when the folder is gone, and for
    the lines that come after. The address of the remote is kept without the token that stands in it: that is in no
    file of the vault, of the index, or of a server that is sent all of it."""
    token = "ghp_" + "Zx81Qw" * 6
    remote = "https://example.com/org/siftd.git"
    repo = _repository(tmp_path / "code" / "siftd", remote.replace("//", f"//ada:{token}@"))
    ran_in = tmp_path / "else" / "fix"
    _git(repo, "worktree", "add", str(ran_in))
    logs = tmp_path / "logs"
    corpus = {name: path for name, (path, _) in log_of_each_harness(logs).items()}
    stated = ("/home/dev/app", "/test/workspace", "/work/ag-repo", "/work/vs-proj")
    for path in [*logs.rglob("*.json*")]:
        path.write_text(functools.reduce(lambda text, at: text.replace(at, str(ran_in)), stated, path.read_text()))
    corpus["aider"] = Path(shutil.move(corpus["aider"], ran_in))
    corpus["aider"].touch()
    for name, machine in (("pi_roam", "This device"), ("elsewhere", "shed")):
        roam = RoamSession(tmp_path / name, name, folder=str(ran_in), machine=machine)
        roam.ask(1, "Count the trays")
        roam.answer(1, "Twelve")
        corpus[name] = roam.path

    vault = Vault(tmp_path / "vault", device="laptop")
    harnesses = {harness.name: harness for harness in HARNESSES}

    def captured() -> dict[str, HostFacts]:
        told = {}
        for name, path in corpus.items():
            harness = harnesses["pi_roam" if name == "elsewhere" else name]
            done = capture_source(vault, harness, path, force=True)
            told[name] = replace(reconstruct_bundle(vault, harness, done.address).host_facts, tz=None)
        return told

    first = captured()
    none = {"opencode": HostFacts(), "elsewhere": HostFacts()}  # Which of its folders, and on which machine.
    branch = {name: "fix" for name in ("aider", "antigravity_cli", "vscode")}  # The other logs say it, or nobody did.
    assert first == {name: HostFacts(remote, branch.get(name), None, str(repo)) for name in corpus} | none
    before = _every_byte(vault.root)
    assert captured() == first and _every_byte(vault.root) == before

    kept = shutil.move(corpus["aider"], logs)
    _git(repo, "worktree", "remove", "--force", str(ran_in))
    corpus.pop("aider"), first.pop("aider"), shutil.rmtree(repo)
    with corpus["claude_code"].open("ab") as log:
        log.write(corpus["claude_code"].read_bytes().splitlines()[-1].replace(b'"sa-1"', b'"sa-2"') + b"\n")
    assert Path(kept).is_file() and captured() == first

    server = Store(tmp_path / "server" / "vault", tmp_path / "server" / "tags", "server")
    push(Store(vault.root, tmp_path / "tags", "laptop"), server)
    assert b"example.com/org/siftd" in _every_byte(server.vault)
    for vault_dir in (vault.root, server.vault):
        assert token.encode() not in _every_byte(vault_dir)


def test_a_log_that_a_server_gave_back_is_as_good_as_captured_once_it_is_captured(tmp_path: Path) -> None:
    """Where its file is still there, and the vault has nothing of it that the file does not say: a server that is sent
    some projects only may have changed it, and said of it that it ran in another repository."""
    repo, vault = _repository(tmp_path / "repo", "git@example.com:org/one.git"), Vault(tmp_path / "vault", "laptop")
    said = [
        {"type": "user", "uuid": f"u{n}", "cwd": str(repo), "message": {"role": "user", "content": f"line {n}"}}
        for n in range(3)
    ]
    forged = HostFacts("git@example.com:org/other.git", repository="/elsewhere")
    for name, given, noted in (
        ("alike", said, None),
        ("begun", said[:2], None),
        ("changed", [said[0] | {"message": {"role": "user", "content": "LINE 0"}}, *said[1:]], "work"),
    ):
        path = tmp_path / f"{name}.jsonl"
        path.write_bytes(_jsonl_bytes(given))
        capture_source(vault, claude_code.HARNESS, path, host_facts=forged, force=True)
        note_received(vault.root, "laptop", {("laptop", f"claude_code/{name}"): "work"})
        path.write_bytes(_jsonl_bytes(said))
        done = capture_source(vault, claude_code.HARNESS, path, force=True)
        facts = reconstruct_bundle(vault, claude_code.HARNESS, done.address).host_facts
        assert (facts.git_remote, facts.repository) == ("git@example.com:org/one.git", str(repo))
        assert received_logs(vault.root).get(("laptop", f"claude_code/{name}")) == noted, name


def test_git_is_asked_once_and_again_of_a_log_that_goes_on(tmp_path: Path) -> None:
    """What was so when a conversation ran is not what is so today, so an idle log keeps what was said, and nothing
    that was known is lost to an answer that says less. Of a log that was erased git is not asked, until that goes on;
    of one that a siftd captured which did not ask, it is."""
    repo, path = _repository(tmp_path / "repo", "git@example.com:org/one.git"), tmp_path / "s.jsonl"
    vault = Vault(tmp_path / "vault", device="laptop")

    def said(*, goes_on: bool = False) -> tuple[str | None, str | None]:
        if goes_on:
            line = {"type": "user", "uuid": f"u{path.exists() and path.stat().st_size}", "sessionId": "s"}
            line |= {"cwd": str(repo), "message": {"role": "user", "content": "go on"}}
            with path.open("ab") as log:
                log.write(_jsonl_bytes([line | {"timestamp": "2026-12-09T10:00:00Z"}]))
        done = capture_source(vault, claude_code.HARNESS, path, force=True)
        facts = reconstruct_bundle(vault, claude_code.HARNESS, done.address).host_facts
        return facts.git_remote, facts.repository

    one, two = (("git@example.com:org/one.git", str(repo)), ("git@example.com:org/two.git", str(repo)))
    assert said(goes_on=True) == one
    _git(repo, "remote", "set-url", "origin", two[0])
    assert (said(), said(goes_on=True)) == (one, two)
    shutil.rmtree(repo / ".git")
    assert (said(goes_on=True), said()) == (two, two)

    facts = Address("laptop", "claude_code/s/facts.json")
    doc = json.loads(vault.read(facts))
    doc["host_facts"] = {"git_remote": "https://ada:hunter2@example.com/org/old.git", "branch": None, "tz": None}
    vault.put(facts.source, json.dumps(doc).encode())
    assert said() == ("https://example.com/org/old.git", "")
    assert b"hunter2" not in vault.read(facts)

    _git(repo, "init")
    erase_source(vault, Address("laptop", "claude_code/s"), reason="test")
    assert (said(), said(goes_on=True)) == ((None, None), (None, str(repo)))
    path, log = repo / ".aider.chat.history.md", Address("laptop", "aider/x")  # which says by where it is where it ran
    shutil.copy2(FIXTURES / path.name, path)
    for at in (str(repo), None):
        done = capture_source(vault, aider.HARNESS, path, source_id="x", force=True)
        assert reconstruct_bundle(vault, aider.HARNESS, done.address).host_facts.repository == at
        erase_source(vault, log, reason="test")


def test_missing_file_and_naming_helpers(tmp_path: Path) -> None:
    vault = Vault(tmp_path / "vault", device="laptop")
    missing = tmp_path / "does-not-exist.jsonl"
    res = capture_source(vault, claude_code.HARNESS, missing, force=True)
    assert res.primary.reason == "missing"
    assert res.facts_pass.reason == "missing"
    assert list(vault.sources()) == []

    # Default local timezone kicks in automatically for local_time harnesses when host_facts=None
    aider_file = tmp_path / ".aider.chat.history.md"
    shutil.copy2(FIXTURES / ".aider.chat.history.md", aider_file)
    res_aider = capture_source(vault, aider.HARNESS, aider_file, force=True)
    env_aider = reconstruct_bundle(vault, aider.HARNESS, res_aider.address)
    assert env_aider.bundle.tz is not None
    assert len(assemble(env_aider.bundle).conversations) >= 1

    # Naming helpers
    with pytest.raises(ValueError):
        encode_segment("")
    with pytest.raises(ValueError):
        encode_segment(".")
    with pytest.raises(ValueError):
        encode_segment("..")
    assert encode_segment("a/b c%20") == "a%2Fb%20c%2520"
    assert source_id_for(aider.HARNESS, "/proj/.aider.chat.history.md").startswith("path-")
    assert source_id_for(copilot_cli.HARNESS, "../events.jsonl").startswith("path-")
    assert primary_source_name(claude_code.HARNESS, "/x/y.jsonl", source_id="custom/id") == "claude_code/custom%2Fid"


def test_cross_device_erasure_sync_and_shape_mismatches(tmp_path: Path) -> None:
    """Spoke A captures, Spoke B erases A's source, homelab merges under sync_lock and honors erasure."""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    p = src_dir / "cross-dev.jsonl"
    p.write_bytes(
        _jsonl_bytes(
            [
                {
                    "type": "user",
                    "uuid": "u-1",
                    "sessionId": "cross-dev",
                    "timestamp": "2026-12-09T10:00:00Z",
                    "message": {"role": "user", "content": "keep me"},
                },
                {
                    "type": "assistant",
                    "uuid": "a-1",
                    "sessionId": "cross-dev",
                    "timestamp": "2026-12-09T10:00:01Z",
                    "message": {
                        "id": "m1",
                        "role": "assistant",
                        "content": [{"type": "text", "text": "TOP_SECRET_CROSS"}],
                    },
                },
            ]
        )
    )
    laptop_root = tmp_path / "laptop_vault"
    homelab_root = tmp_path / "homelab_vault"
    laptop = Vault(laptop_root, device="laptop")
    cap = capture_source(laptop, claude_code.HARNESS, p, force=True)

    # Sync laptop -> homelab chunks-first under sync_lock
    homelab = Vault(homelab_root, device="homelab")
    with sync_lock(homelab_root):
        shutil.copytree(laptop_root / "chunks", homelab_root / "chunks", dirs_exist_ok=True)
        shutil.copytree(laptop_root / "devices" / "laptop", homelab_root / "devices" / "laptop", dirs_exist_ok=True)

    # A second device ("bench") records an erasure against laptop's source in its own erasure log
    bench = Vault(homelab_root, device="bench")
    erase_source(bench, Address("laptop", cap.source, 1, 2), reason="cross-device redact", settle=True)

    # Homelab reconstructs headlessly and sees line 2 tombstoned & secret physically gone
    shutil.rmtree(src_dir)
    for zst in (homelab_root / "chunks").glob("*/*.zst"):
        assert b"TOP_SECRET_CROSS" not in rawcask_zstd.decompress(zst.read_bytes())
    env = reconstruct_bundle(homelab, claude_code.HARNESS, Address("laptop", cap.source))
    assert env.erased_lines == (2,)
    assert env.bundle.lines[1] == Line(2, None, None)

    # Shape mismatches raise ValueError loudly
    with pytest.raises(ValueError, match="expected 'blob'"):
        reconstruct_bundle(homelab, opencode.HARNESS, Address("laptop", cap.source))
    with pytest.raises(ValueError, match="expected 'lines'"):
        reconstruct_bundle(homelab, claude_code.HARNESS, Address("laptop", f"{cap.source}/facts.json"))


def test_an_erasure_follows_a_log_to_its_copies_and_no_further(tmp_path: Path) -> None:
    """A union vault that receives an erasure and another device's copy erases the copy too, whichever is longer;
    a log that only shares the session id is left alone; and once every copy agrees nothing is written. Damage to what
    the vault has noted of another log keeps the text on the disk, as nobody can tell who needs it, and not in sight."""

    def turn(n: int, text: str, sid: str) -> dict:
        at = f"2026-12-08T13:00:{n:02d}Z"
        return {"type": "user", "uuid": f"{sid}-{n}", "sessionId": sid, "timestamp": at, "message": {"content": text}}

    texts = ["first", "TOP_SECRET_COPY", "third", "fourth"]
    logs = {
        "laptop": {"s-copy": texts[:3], "s-other": ["one", "TOP_SECRET_ELSE", "two"]},
        "bench": {"s-copy": texts, "s-other": ["uno", "something else.", "due"]},
    }
    union = tmp_path / "union"
    homelab = Vault(union, device="homelab")
    for device, sessions in logs.items():
        vault = Vault(tmp_path / device / "vault", device=device)
        for sid, said in sessions.items():
            path = tmp_path / device / f"{sid}.jsonl"
            path.write_bytes(_jsonl_bytes([turn(n, text, sid) for n, text in enumerate(said, 1)]))
            source = capture_source(vault, claude_code.HARNESS, path, force=True).source
            if device == "laptop":
                erase_source(vault, Address(device, source, 1, 2), reason="secret")
        with sync_lock(union):
            for folder in ("chunks", "devices"):
                shutil.copytree(tmp_path / device / "vault" / folder, union / folder, dirs_exist_ok=True)

    def erased_lines(device: str, sid: str) -> list[int | None]:
        at = Address(device, f"claude_code/{sid}")
        return [line.address.line for line in homelab.lines(at) if line.data is None]

    assert erased_lines("bench", "s-copy") == []
    damaged = union / "devices" / "bench" / "sources" / "claude_code" / "damaged.jsonl"
    damaged.write_text("not a record\n")
    assert spread_erasures(homelab) == Erased((), (Address("bench", "claude_code/s-copy", 1),))
    assert erased_lines("bench", "s-copy") == erased_lines("laptop", "s-copy") == [2]
    assert (erased_lines("laptop", "s-other"), erased_lines("bench", "s-other")) == ([2], [])
    homelab.put("claude_code/alone", b"TOP_SECRET_TOO")
    alone = Address("homelab", "claude_code/alone", 1)
    assert erase_source(homelab, alone) == Erased((), (alone,))
    no_line = Address("bench", "claude_code/s-copy", 1, 99)
    for ails, asked in (
        ("format-unknown", {"address": Address("bench", "claude_code/damaged")}),
        ("format-unknown", {"address": alone, "gc": True}),
        ("line-unknown", {"address": no_line}),
    ):
        with pytest.raises(VaultError, match=ails):
            erase_source(homelab, **asked)
    damaged.unlink()
    assert len(erase_source(homelab, alone).removed) == 2  # and the text that was left behind before
    for zst in (union / "chunks").glob("*/*.zst"):
        assert b"TOP_SECRET" not in rawcask_zstd.decompress(zst.read_bytes())

    log = union / "devices" / "homelab" / "erasures.jsonl"
    written = log.read_bytes()
    assert spread_erasures(homelab) == Erased((), ())
    assert log.read_bytes() == written

    # What a device noted of its own capture is no copy, even where two devices noted the same
    shared = tmp_path / "bench" / "s-copy.jsonl"
    source = [capture_source(Vault(union, d), claude_code.HARNESS, shared, force=True).source for d in ("a", "b")][0]
    facts = f"{source}/facts.json"
    assert homelab.read(Address("a", facts)) == homelab.read(Address("b", facts))
    erase_source(homelab, Address("a", facts), reason="facts")
    assert homelab.read(Address("b", facts))


def test_siftd_knows_every_table_that_harnesslog_reads_of_opencode() -> None:
    """A copy without what was erased would lack the conversations that are in any other."""
    read = set(re.findall(r"FROM (\w+)", inspect.getsource(opencode)))
    assert read - {"sqlite_schema"} == TABLES.keys()


def test_opencodes_database_goes_in_without_what_was_erased_from_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever else changes in it, and wherever the text stands there. Until something is erased, siftd keeps the file
    as it is, and so it does with a database that has nothing of what was."""
    db, vault = tmp_path / "opencode.db", Vault(tmp_path / "vault", "laptop")
    live = _make_opencode_v1_db(db, wal_uncheckpointed=True)
    assert live is not None
    _make_opencode_v2_db(db)
    capture = functools.partial(capture_source, vault, opencode.HARNESS, host_facts=HostFacts(), force=True)

    def read(at: Address) -> list[Any]:
        return assemble(reconstruct_bundle(vault, opencode.HARNESS, at).bundle).conversations

    first = capture(db)
    assert vault.read(first.address) == db.read_bytes()
    assert vault.read(Address("laptop", f"{first.source}/side/wal")) == Path(f"{db}-wal").read_bytes()
    erase_source(vault, replace(first.address, generation=None))
    live.executescript(
        """
        CREATE TABLE event (data);
        INSERT INTO event SELECT data FROM part;
        INSERT INTO session_v2 SELECT 'oc-new', '/work', 'oc-v2', NULL, 1, 1 FROM session_v2;
        INSERT INTO session_message VALUES ('u2', 'oc-new', 'user', 1, 1, 1, '{"text": "New"}');
        """
    )
    second = capture(db)
    assert not re.search(rb"open WAL|WAL-only|Hello|Reply", vault.read(second.address)) and not second.side_passes
    now = assemble(open_file(opencode.HARNESS, db)).conversations
    assert len(now) == 3 and read(second.address) == [one for one in now if "oc-new" in one.external_id]
    assert capture(db).primary.reason == "unchanged"

    other, same = tmp_path / "other" / "opencode.db", tmp_path / "from another machine" / "opencode.db"
    for path, name in ((other, "oc-else"), (same, "oc-v2")):
        path.parent.mkdir()
        _make_opencode_v2_db(path, name)
    assert vault.read(capture(other).address) == other.read_bytes()
    vault.put(rows := imported_source(session_ref("opencode", "oc-else")), b"as siftd.db had it")
    erase_source(vault, Address("laptop", rows))
    assert not read(capture(other).address)
    assert not read(capture(same).address)

    gone = ("session", "message", "part", "session_v2 WHERE id = 'oc-v2'")
    live.executescript("".join(f"DELETE FROM {those};" for those in gone))  # The file still has them
    live.execute("INSERT INTO session_message VALUES ('u3', 'oc-new', 'user', 2, 2, 2, '{}')")
    live.commit()
    third = capture(db)
    assert b"open WAL" in db.read_bytes() + Path(f"{db}-wal").read_bytes() and third.primary.reason == "changed"
    assert b"open WAL" not in vault.read(third.address)
    live.execute("DELETE FROM session_message WHERE id = 'u3'")
    live.commit()
    old = {table: column for table, column in TABLES.items() if table in ("session", "message", "part")}
    monkeypatch.setattr("siftd.capture.opencode.TABLES", old)  # of a siftd that does not know the others
    failed: list[NotCaptured] = []
    assert capture_all(vault, harnesses=[opencode.HARNESS], roots={"opencode": [tmp_path]}, failed=failed) == []
    assert [one.kind for one in failed] == ["CannotLeaveOut"]
    assert vault.generation(replace(third.address, generation=None)).address == third.address


@pytest.mark.parametrize(
    ("name", "beside", "role"),
    [("claude_code", "**/*.meta.json", "meta"), ("antigravity_cli", "**/tasks/task-1.log", "tasks/task-1.log")],
)
def test_what_stood_beside_an_erased_log_is_not_taken_in_again(
    tmp_path: Path, name: str, beside: str, role: str
) -> None:
    """It is written anew as a whole, so what was erased would be back with whatever comes to it."""
    path, _ = log_of_each_harness(tmp_path / "logs")[name]
    (file,), vault = (tmp_path / "logs").glob(beside), Vault(tmp_path / "vault", "laptop")
    harness = next(h for h in HARNESSES if h.name == name)
    source = capture_source(vault, harness, path, force=True).source
    at = Address("laptop", f"{source}/side/{role}")
    assert vault.read(at) == file.read_bytes()
    erase_source(vault, Address("laptop", source))
    with path.open("ab") as log:
        log.write(b'{"type": "system"}\n')
    file.write_bytes(file.read_bytes() + b"\n")
    file.with_name("task-2.log").write_text("New")
    done = capture_source(vault, harness, path, force=True)
    assert vault.generation(at).address.generation == 1 and [*vault.lines(done.address)][-1].data
    assert [*done.side_passes.values()] == ([{"task-2.log": ANY}] if role.startswith("tasks") else [])
    assert reconstruct_bundle(vault, harness, done.address).erased_side_roles == (role,)


def _aider_file(folder: Path, sessions: int) -> tuple[Path, list[str]]:
    """A file of so many of them, each of four lines, and what each is called."""
    log = folder / ".aider.chat.history.md"
    folder.mkdir(exist_ok=True)
    begun = [
        f"2025-07-{15 + n // 3600 // 24} {n // 3600 % 24:02}:{n // 60 % 60:02}:{n % 60:02}" for n in range(sessions)
    ]
    log.write_text("".join(f"# aider chat started at {at}\n\n#### Ask {n}\n\n" for n, at in enumerate(begun)))
    digest = hashlib.sha256(str(log.resolve()).encode()).hexdigest()[:12]
    return log, [session_ref("aider", f"{digest}::{at.replace(' ', 'T')}") for at in begun]


_A, _B = (f"session:aider/0123456789ab::2025-07-15T{hour}:00:00" for hour in (10, 11))


@pytest.mark.parametrize(
    ("reasons", "cut"),
    [
        ([naming([_A], "why")], Cut(frozenset({_A}))),
        ([naming([], "of no conversation")], Cut()),
        ([naming([_A], "why"), "why"], Cut(frozenset({_A}))),  # one record twice, which a server had without the names
        ([naming([_A], "why"), naming([_B], "why")], Cut(frozenset({_A, _B}))),  # two in one second
        *(
            ([reason], Cut(untold=True))
            for reason in ("why", None, 5, "erased in another copy", 'of ["', "of [" * 9**5)
        ),
        *(
            ([f"of {json.dumps(names)} why"], Cut(untold=True))
            for names in (
                [_A, "session:claude_code/x"],
                ["session:aider/a b"],
                [1, None],
                [{"a": 1}],
                ["session:aider/\ud800"],
            )
        ),
    ],
    ids=lambda what: str(what)[:40],
)
def test_the_conversations_that_an_erasure_names_count_where_they_make_sense(
    tmp_path: Path, reasons: list[object], cut: Cut
) -> None:
    """A record of another machine may say anything. What makes no sense is as if it named none: then nobody knows from
    which it was, and an index is made all the same."""
    vault = Vault(tmp_path / "vault", "laptop")
    facts = HostFacts(tz=ZoneInfo("UTC"))
    source = capture_source(
        vault, aider.HARNESS, _aider_file(tmp_path / "p", 2)[0], host_facts=facts, force=True
    ).source
    record = {"v": 1, "when": "2026-12-22T10:00:00Z", "erase": f"cap:laptop/{source}@1:3", "lines": 1}
    record |= {"first_byte": 45, "bytes": 11}
    log = vault.root / "devices" / "desk" / "erasures.jsonl"
    log.parent.mkdir()
    lines = (json.dumps(record | ({"reason": reason} if reason is not None else {})) for reason in reasons)
    log.write_text("".join(line + "\n" for line in lines))
    assert cut_sources(vault) == {("laptop", source): cut}
    ctx = CallContext(tmp_path / "index.db", vault.root, tmp_path / "tags", None, None, device="laptop")
    update_index_of(ctx)
    assert len(scan_vault_fingerprints(vault.root, device="laptop").logs) == 1 and ctx.index_path.exists()


def test_what_is_captured_while_a_file_is_erased_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The erasure names the conversations that were read, and takes these and no other. A line is of the conversation
    that it stands in, also where it says nothing by itself."""
    vault, (log, refs) = Vault(tmp_path / "vault", "laptop"), _aider_file(tmp_path / "p", 3)
    text = log.read_text()

    def capture(sessions: int) -> str:
        log.write_text("".join(text.splitlines(keepends=True)[: 4 * sessions]))
        return capture_source(vault, aider.HARNESS, log, host_facts=HostFacts(tz=ZoneInfo("UTC")), force=True).source

    def reads(bundle: Bundle) -> Iterator[Any]:
        capture(3)
        return records(bundle)

    source = capture(2)
    for line, nth in ((1, 0), (4, 0), (5, 1)):
        erase_source(vault, Address("laptop", source, 1, line))
        assert cut_sources(vault)["laptop", source] == Cut(frozenset(refs[: nth + 1]))
    monkeypatch.setattr("siftd.capture.vault.records", reads)
    erase_source(vault, Address("laptop", source))
    left = [line.data for line in vault.lines(Address("laptop", source))]
    assert left[:8] == [None] * 8 and b"Ask 2" in b"".join(line or b"" for line in left)
    assert cut_sources(vault)["laptop", source] == Cut(frozenset(refs[:2]))


def test_an_erasure_of_several_captures_is_done_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Also where it is cut off right after that. And the record of each says which conversations it was."""
    db, vault = tmp_path / "opencode.db", Vault(tmp_path / "vault", "laptop")
    _make_opencode_v2_db(db)
    first = capture_source(vault, opencode.HARNESS, db, host_facts=HostFacts()).address
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE session_v2 SET time_updated = 1700000120000")
    last = capture_source(vault, opencode.HARNESS, db, host_facts=HostFacts()).address
    erase_many = Vault.erase_many

    def killed(self: Vault, spans: Iterable[Span], *, reason: str) -> Erased:
        erase_many(self, spans, reason=reason)
        raise KeyboardInterrupt

    monkeypatch.setattr(Vault, "erase_many", killed)
    with pytest.raises(KeyboardInterrupt):
        erase_source(vault, replace(first, generation=None))
    assert (first.generation, last.generation) == (1, 2)
    assert vault.generation(first).erased and vault.generation(last).erased
    assert cut_sources(vault) == {("laptop", first.source): Cut(frozenset({"session:opencode/oc-v2"}))}


@pytest.mark.parametrize("goes", [True, False], ids=["and no more", "with one more"])
def test_a_copy_of_a_file_keeps_the_conversations_that_were_not_erased(tmp_path: Path, goes: bool) -> None:
    """Another machine had more of the file. That goes too, where it is of the conversations that were erased. If there
    is one more in it, what is the same goes, and that one stays and is listed."""
    root, (log, refs) = tmp_path / "vault", _aider_file(tmp_path / "p", 3)
    text, hours = log.read_text(), itertools.count(1765180800, 3600)
    two = "".join(text.splitlines(keepends=True)[:8])

    def capture(device: str) -> Address:
        vault = Vault(root, device, now=lambda: next(hours))
        return capture_source(vault, aider.HARNESS, log, host_facts=HostFacts(tz=ZoneInfo("UTC")), force=True).address

    log.write_text(two)
    mine = capture("laptop")
    log.write_text(f"{two}#### And more\n" if goes else text)
    other, vault = capture("bench"), Vault(root, "laptop", now=lambda: next(hours))
    erase_source(vault, replace(mine, generation=None))
    spread_erasures(vault)
    left = [line.address.line for line in vault.lines(other) if line.data is not None]
    assert left == ([] if goes else [9, 10, 11, 12]) and find_erased_copies(vault) == ([], [])
    ctx = CallContext(tmp_path / "index.db", root, tmp_path / "tags", None, None, device="laptop")
    update_index_of(ctx)
    with contextlib.closing(open_index_ro(ctx.index_path)) as conn:
        listed = [ref for (ref,) in conn.execute("SELECT canonical_ref FROM sessions")]
    assert listed == ([] if goes else refs[2:])


@pytest.mark.parametrize(
    ("harness", "captured", "turns", "erased", "goes"),
    [
        ("claude_code", ["10:00"], 2, "whole", True),
        ("claude_code", ["10:00"], 7, "whole", True),
        ("vscode", ["10:00"], 2, "whole", True),
        ("claude_code", ["10:00", "13:00"], 2, "whole", False),  # some was captured since, and may have been said since
        ("vscode", ["10:00", "13:00"], 2, "whole", False),
        ("claude_code", ["10:00"], 2, "all but a line", False),  # the conversation is still there
        ("claude_code", ["10:00"], 2, "by siftd", False),  # as a person did in another copy, some time before
        ("claude_code", ["10:00"], 2, "by a clock ahead", False),  # by which all is older that is ever captured
    ],
)
def test_an_older_copy_goes_with_a_conversation_that_is_erased_whole(
    tmp_path: Path, harness: str, captured: list[str], turns: int, erased: str, goes: bool
) -> None:
    """Whether it ends sooner, so that nothing proves its lines to be among those that were erased, or later. What
    stands beside it goes too, and what is captured of it after that is new."""
    claude, chat = harness == "claude_code", tmp_path / "chatSessions" / "s.json"

    def capture(device: str, count: int, at: str) -> Address:
        now = datetime.datetime.fromisoformat(f"2025-12-08T{at}:00Z").timestamp()
        texts, path = [f"SECRET {n}" for n in range(count)], tmp_path / "s.jsonl" if claude else chat
        path.parent.mkdir(exist_ok=True)
        if claude:
            asks = [{"type": "user", "uuid": text, "message": {"content": text}} for text in texts]
            path.write_bytes(_jsonl_bytes([{**ask, "timestamp": "2025-12-08T09:00:00Z"} for ask in asks]))
        else:
            asks = [{"requestId": text, "timestamp": 1, "message": {"text": text}} for text in texts]
            path.write_text(json.dumps({"version": 3, "sessionId": "s", "creationDate": 1, "requests": asks}))
        source = claude_code.HARNESS if claude else vscode.HARNESS
        return capture_source(Vault(tmp_path / "vault", device, now=lambda: now), source, path, force=True).address

    gone = replace(capture("laptop", 5, "11:00"), generation=None)
    twelve = datetime.datetime.fromisoformat(
        "9999-12-08T12:00:00Z" if erased == "by a clock ahead" else "2025-12-08T12:00:00Z"
    ).timestamp()
    noon = Vault(tmp_path / "vault", "laptop", now=lambda: twelve)
    reason = "erased in another copy" if erased == "by siftd" else "whole"
    lines = [replace(gone, generation=1, line=n) for n in range(1, 5)] if erased == "all but a line" else [gone]
    erase_sources(noon, lines, reason=reason)
    for more, at in enumerate(captured):  # which comes from there later
        copy = replace(capture("bench", turns + more, at), generation=None)

    unsure = {replace(at, generation=None) for at in spread_erasures(noon).held_by}
    left = [
        zst for zst in (tmp_path / "vault").rglob("*.zst") if b"SECRET" in rawcask_zstd.decompress(zst.read_bytes())
    ]
    assert (unsure, bool(left)) == (set() if goes else {copy}, not goes)
    beside = Address("bench", f"{copy.source}/facts.json")
    assert (noon.generation(beside).erased != ()) is goes
    if goes:
        assert find_erased_copies(noon) == ([], [])
    if goes and claude:
        capture("bench", turns + 2, "14:00")
        assert find_erased_copies(noon) == ([], [])
        assert [line.data is None for line in noon.lines(copy)] == [True] * turns + [False] * 2


def test_a_journal_loses_what_was_said_and_never_what_names_it(tmp_path: Path) -> None:
    """By the lines that name what was captured, a later capture knows what not to bring back. In another machine's
    journal, what goes is what says the same, wherever it stands."""
    roam = RoamSession(tmp_path / "workers", "roam")
    vault, bench = (Vault(tmp_path / "vault", device=device) for device in ("laptop", "bench"))
    other = capture_source(bench, pi_roam.HARNESS, roam.path, force=True).address
    roam.ask(1, "TOP_SECRET")
    capture_source(bench, pi_roam.HARNESS, roam.path, force=True)
    at = capture_source(vault, pi_roam.HARNESS, roam.path, force=True).address
    refused = 0
    for line in list(vault.lines(at)):
        try:
            erase_source(vault, line.address, reason="line by line")
        except ValueError as exc:
            assert "only names what was captured" in str(exc) and b"TOP_SECRET" not in (line.data or b"")
            refused += 1
    assert refused == 2  # the conversation, and what was captured
    assert not any(b"TOP_SECRET" in (line.data or b"") for line in bench.lines(other))
    assert sum(line.data is None for line in bench.lines(other)) == sum(line.data is None for line in vault.lines(at))
    erase_source(vault, at, reason="whole")
    assert capture_source(vault, pi_roam.HARNESS, roam.path, force=True).primary.reason == "unchanged"
    assert vault.generation(at).address == at


def test_sources_of_every_kind_are_erased_at_once_and_a_journal_by_conversation(tmp_path: Path) -> None:
    roam = RoamSession(tmp_path / "workers", "roam")
    roam.ask(1, "TOP_SECRET of main")
    agent = roam.send_agent(1)
    roam.ask(agent, "TOP_SECRET of the agent")
    log = tmp_path / "s1.jsonl"
    log.write_bytes(b'{"type":"user","message":{"content":"TOP_SECRET of a log"}}\n')
    vault, ref = Vault(tmp_path / "vault", device="laptop"), f"session:pi_roam/roam.{agent}"
    journal = capture_source(vault, pi_roam.HARNESS, roam.path, force=True).address
    lines = capture_source(vault, claude_code.HARNESS, log, force=True).address
    vault.put(imported_source(ref), b"TOP_SECRET of siftd.db")
    whole = [Address("laptop", at) for at in (journal.source, lines.source, imported_source(ref))]

    def secrets() -> list[bytes]:
        texts = b"".join(rawcask_zstd.decompress(p.read_bytes()) for p in (tmp_path / "vault").rglob("*.zst"))
        return re.findall(rb"TOP_SECRET of (main|the agent|a log|siftd.db)", texts)

    assert len(secrets()) == 4
    with pytest.raises(VaultError):
        erase_sources(vault, [*whole, Address("laptop", "claude_code/not-there")], refs={ref})
    assert len(secrets()) == 4
    erase_sources(vault, whole, refs={ref})
    assert secrets() == [b"main"]
    assert spread_erasures(vault).removed == ()


@pytest.mark.parametrize("ails", ["a chunk is gone", "it is too large"])
def test_erasing_a_journal_where_one_of_its_copies_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ails: str
) -> None:
    """The one that can be read loses the conversation, and the other is named. Of a journal that itself cannot be read
    nobody can tell the lines, so a conversation of it stays; it goes as a whole, and what is said from then on is kept,
    and nothing of before, also not where the database is found in another place."""
    roam = RoamSession(tmp_path / "workers", "roam")
    agent = roam.send_agent(1)
    roam.ask(agent, "TOP_SECRET")
    laptop, bench = (Vault(tmp_path / "vault", device=device) for device in ("laptop", "bench"))
    here = capture_source(laptop, pi_roam.HARNESS, roam.path, force=True).address
    roam.ask(1, "more")
    there = capture_source(bench, pi_roam.HARNESS, roam.path, force=True).address
    if ails == "it is too large":
        monkeypatch.setattr("siftd.capture.vault.MAX_LINES", laptop.generation(here).through_line)
    else:
        [chunk] = bench.generation(there).chunks
        (tmp_path / "vault" / "chunks" / chunk.sha256[:2] / f"{chunk.sha256}.zst").unlink()
    refs = {f"session:pi_roam/roam.{agent}"}

    assert there in erase_sources(laptop, [here], refs=refs).held_by
    assert not any(b"TOP_SECRET" in (line.data or b"") for line in laptop.lines(here))
    records = [tmp_path / "vault" / "devices" / device / "erasures.jsonl" for device in ("laptop", "bench")]
    before = records[0].read_bytes()
    with pytest.raises((VaultError, LogTooLarge)):
        erase_sources(bench, [there], refs=refs)
    assert records[0].read_bytes() == before and not records[1].exists()

    erase_source(bench, Address("bench", there.source), reason="nobody can read it")
    gen = bench.generation(there)
    assert sum(size for _, size in gen.erased) == gen.through_byte
    assert here in spread_erasures(laptop).held_by  # what bench's named, nobody knows
    copy = Path(shutil.copytree(tmp_path / "workers", tmp_path / "other" / "workers"), "roam", roam.path.name)
    monkeypatch.undo()
    monkeypatch.setattr("siftd.capture.vault.discover", lambda *_: [roam.path, copy])
    for says in ("", "said since"):
        if says:
            roam.ask(agent, says)
        assert len(capture_all(bench, harnesses=[pi_roam.HARNESS], force=True)) == 2
        spread_erasures(bench)
        journals = [at for at in bench.sources(device="bench") if at.source.count("/") == 1]
        shown = repr([assemble(reconstruct_bundle(bench, pi_roam.HARNESS, at).bundle) for at in journals])
        assert len(journals) == 2 and says in shown and "TOP_SECRET" not in shown and "more" not in shown


def test_a_journal_waits_for_a_session_that_is_being_written(tmp_path: Path) -> None:
    roam = RoamSession(tmp_path / "workers", "roam")
    vault = Vault(tmp_path / "vault", device="laptop")

    def capture(**how: Any) -> str:
        return capture_source(vault, pi_roam.HARNESS, roam.path, **how).primary.reason

    assert capture() == "held" and not list(vault.sources())
    assert capture(target=100) == "new"
    roam.ask(1, "more")
    assert capture() == "held"
    assert capture(idle_after=0) == "appended"
    roam.ask(1, "and more")
    os.utime(roam.path, (1796637600, 1796637600))
    assert not opencode.HARNESS.claims(roam.path) and roam.path.with_name("store.sqlite-wal").stat().st_size == 0
    assert capture() == "appended", "who only reads it with SQLite leaves an empty log beside it"
    with contextlib.closing(sqlite3.connect(roam.path)) as reader:  # so that what follows stays in the log beside it
        reader.execute("SELECT count(*) FROM chord_tables").fetchone()
        roam.ask(1, "just now")
        os.utime(roam.path, (1796637600, 1796637600))
        assert capture() == "held"


def test_a_journal_that_lost_other_text_at_the_same_place_is_searched_all_the_same(tmp_path: Path) -> None:
    """What ``bench`` erased took as many bytes, at the same place, as what ``laptop`` erases later."""
    roam = RoamSession(tmp_path / "workers", "roam")
    laptop, bench, hub = (Store(tmp_path / n / "vault", tmp_path / n / "tags", n) for n in ("laptop", "bench", "hub"))
    row = roam.ask(1, "TOP_SECRET")

    def capture(store: Store, says: str) -> None:
        roam.ask(1, says, int(row.partition("/")[2]))
        capture_source(Vault(store.vault, store.device), pi_roam.HARNESS, roam.path, force=True)
        push(store, hub)

    def erase(store: Store) -> None:
        erase_source(Vault(store.vault, store.device), Address(store.device, "pi_roam/roam"), reason="all of it")
        push(store, hub)

    def secret() -> bool:
        return any(b"TOP_SECRET" in rawcask_zstd.decompress(p.read_bytes()) for p in hub.vault.rglob("*.zst"))

    capture(laptop, "TOP_SECRET")
    capture(bench, "no secret.")
    erase(bench)
    capture(bench, "TOP_SECRET")
    erase(laptop)
    assert secret()
    spread_erasures(Vault(hub.vault, "hub"))
    assert not secret()


@pytest.mark.parametrize(
    ("erased", "gone", "unsure"),
    [
        (["log"], ["log", "more", "names", "rows"], []),
        (["line"], ["line"], ["more", "rows"]),
        (["log", "goes on"], ["log"], ["more", "rows"]),
        (["rows"], ["more", "names", "rows"], ["log"]),
        (["more"], ["more", "names", "rows"], ["log"]),
        (["rows", "line"], ["line", "more", "names", "rows"], ["log"]),
        (["rows", "log", "goes on"], ["log", "more", "names", "rows"], []),
        (["rows", "log", "goes on", "line of after"], ["line of after", "log", "more", "names", "rows"], []),
        (["rows", "line at the start"], ["line at the start", "more", "names", "rows"], ["log"]),
        (["names"], ["names"], []),
        (["names of before"], ["names"], []),
        (["names of now"], ["names"], []),
        (["agent's log"], ["agent's log"], []),
    ],
    ids=" and ".join,
)
def test_what_was_imported_goes_with_the_whole_conversation_only(
    tmp_path: Path, erased: list[str], gone: list[str], unsure: list[str]
) -> None:
    """Rows of siftd.db are not the lines of a log, so nobody can say which of them hold a line that was erased. Where
    a conversation is erased whole, what another machine imported of it goes too. Where it is not, or went on since,
    that stays and is told of; and so is a log of one whose rows were erased, unless it was erased with them. What it
    was called goes as one, for each time it went in with all of before. All of it is in one second, as a copy that is
    older than the erasure goes too."""
    vault, bench = (
        Vault(tmp_path / "vault", device=device, now=lambda: 1_750_000_000.0) for device in ("laptop", "bench")
    )
    ref, log = "session:claude_code/s1", tmp_path / "s1.jsonl"
    lines = {"line at the start": 1, "line": 2, "line of after": 4}
    log.write_bytes(b"".join(b'{"type":"user","message":{"content":"line %d"}}\n' % n for n in range(3)))
    at = {"log": Address("laptop", capture_source(vault, claude_code.HARNESS, log, force=True).source)}
    at |= {name: Address("laptop", at["log"].source, 1, n) for name, n in lines.items()}
    at["agent's log"] = Address("laptop", "claude_code/s1.a1")
    vault.capture(at["agent's log"].source, log, force=True)
    for name, kind in zip(("rows", "names", "more"), OLD_KINDS, strict=True):
        at[name] = Address("bench", imported_source(ref, kind))
        bench.put(at[name].source, name.encode())
    bench.put(at["names"].source, b"names, and more of them")
    names = {"names of before": replace(at["names"], generation=1), "names of now": replace(at["names"], generation=2)}
    at |= names
    for name in erased:
        if name in at:
            vault.erase(at[name], reason="here alone")
        else:
            log.write_bytes(log.read_bytes() + b'{"type":"user","message":{"content":"a new day"}}\n')
            capture_source(vault, claude_code.HARNESS, log, force=True)

    told = spread_erasures(Vault(vault.root, device="homelab")).held_by
    assert {name for name, one in at.items() if vault.generation(one).erased and name not in lines} == {
        "log" if name in lines else name for name in [*gone, *(names if "names" in gone else ())]
    }
    assert [(one.device, one.source) for one in told] == [(at[name].device, at[name].source) for name in unsure]


def test_a_moved_log_is_a_copy_and_a_session_with_nearly_the_same_uuid_is_none(tmp_path: Path) -> None:
    """The last group of a UUID reads like the suffix a second file of one name is captured under."""
    uuid = "00000000-0000-4000-8000-00000000000"
    vault = Vault(tmp_path / "vault", device="laptop")
    said = b"".join(b'{"type":"user","message":{"content":"line %d"}}\n' % n for n in range(3))
    sources = {}
    for name in ("here/1", "moved/1", "here/2"):
        path = tmp_path / f"{name.replace('/', '/' + uuid)}.jsonl"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(said)
        sources[name] = capture_source(vault, claude_code.HARNESS, path, force=True).source
    assert sources["moved/1"].startswith(f"{sources['here/1']}-")

    erase_source(vault, Address("laptop", sources["here/1"], 1, 2), reason="secret")
    spread_erasures(vault)
    gone = {
        name: [n for n, line in enumerate(vault.lines(Address("laptop", source)), 1) if line.data is None]
        for name, source in sources.items()
    }
    assert gone == {"here/1": [2], "moved/1": [2], "here/2": []}


def test_a_line_is_a_copy_only_if_it_says_the_same(tmp_path: Path) -> None:
    """Two devices' logs part exactly at the erased line, so only the text tells a copy from another line, and it is
    gone. The checksums that stay decide; where they cannot, the copy is left alone and named."""

    def log(*texts: str) -> bytes:
        return _jsonl_bytes([{"type": "user", "uuid": f"u{n}", "message": {"content": t}} for n, t in enumerate(texts)])

    path, first = tmp_path / "s-fork.jsonl", ["one", "two", "three", "four"]
    cases: list[tuple[str, list[str], list[list[int]], list[int], bool]] = [
        # the other device's log, what is erased of the first call by call, what the other loses, whether it is unsure
        ("the same", ["one", "two", "three", "four"], [[2]], [2], False),
        ("same length", ["one", "TWO", "three", "four"], [[2]], [], False),
        ("shorter", ["one", "2", "more"], [[2]], [], False),
        ("cut short after it", ["one", "two"], [[2]], [2], False),
        ("another log from there on", ["one", "two", "3", "4"], [[2]], [2], False),
        ("another log before it", ["ONE", "2", "three", "four"], [[2]], [], False),
        ("two lines, both the same", ["one", "two", "three", "four"], [[2, 3]], [2, 3], False),
        ("two lines, the later first", ["one", "two"], [[3], [2]], [2], False),
        ("two lines, one of them the same", ["one", "two", "3", "4"], [[2, 3]], [], True),
        ("all of it", ["one", "two", "three", "four"], [[1, 2, 3, 4]], [1, 2, 3, 4], False),
    ]
    for name, texts, calls, lost, unsure in cases:
        root = tmp_path / name.replace(" ", "-")
        laptop, bench = Vault(root, device="laptop"), Vault(root, device="bench")
        path.write_bytes(log(*first))
        source = capture_source(laptop, claude_code.HARNESS, path, force=True).source
        for lines in calls:
            laptop.erase_many([Span(Address("laptop", source, 1, n)) for n in lines], reason="before the copy came")
        path.write_bytes(log(*texts))
        copy = capture_source(bench, claude_code.HARNESS, path, force=True).address
        result = spread_erasures(bench)
        assert [line.address.line for line in bench.lines(copy) if line.data is None] == lost, name
        assert (result.held_by == (copy,)) is unsure, name

        # Erased where the text can still be read, there is no doubt
        again = Vault(tmp_path / f"{root.name}-seen", device="laptop")
        path.write_bytes(log(*first))
        capture_source(again, claude_code.HARNESS, path, force=True)
        path.write_bytes(log(*texts))
        capture_source(Vault(again.root, device="bench"), claude_code.HARNESS, path, force=True)
        for n in sorted({n for lines in calls for n in lines}):
            erase_source(again, Address("laptop", source, 1, n), reason="seen")
            held = {line.address.line: line.data for line in again.lines(copy)}
            assert (held.get(n, b"") is None) is (texts[n - 1 : n] == first[n - 1 : n]), name


def _exchange_store(root: Path, device: str, *lines: bytes) -> Store:
    store = Store(root / device / "vault", root / device / "tags", device)
    if lines:
        log = root / device / "s.jsonl"
        log.parent.mkdir(parents=True)
        log.write_bytes(b"".join(lines))
        Vault(store.vault, device).capture("claude_code/s", log, force=True)
    return store


def _packed(store: Store) -> dict[str, bytes]:
    """Every chunk in its vault or on its way there, packed."""
    return {path.stem: path.read_bytes() for path in store.vault.parent.rglob("*.zst")}


def _files(store: Store) -> dict[str, bytes]:
    root = store.vault.parent
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_exchange_restores_a_lost_machine_and_never_joins_two_histories(tmp_path: Path) -> None:
    hub = _exchange_store(tmp_path, "hub")
    laptop = _exchange_store(tmp_path, "laptop", b"one\n", b"two\n")
    append_annotation(
        laptop.annotations, "LapTop", target="session:claude_code/s", tag="keep", state="present", by="me"
    )
    assert push(laptop, hub).size > 0 and push(laptop, hub) == Moved()
    assert hub.held("laptop") == laptop.held("laptop") and hub.devices() == ["laptop"]

    # A new disk: pulled back, the machine goes on where it was
    restored = _exchange_store(tmp_path / "new-disk", "laptop")
    assert pull(restored, hub).size > 0 and pull(restored, hub) == Moved()
    log = tmp_path / "laptop" / "s.jsonl"
    log.write_bytes(b"one\ntwo\nthree\n")
    vault = Vault(restored.vault, "laptop")
    assert vault.capture("claude_code/s", log, force=True).address == Address("laptop", "claude_code/s", 1)
    push(restored, hub)
    assert Reader(hub.vault).read(Address("laptop", "claude_code/s", 1)) == b"one\ntwo\nthree\n"

    # The old disk is behind now. A machine that started again under the name says something else, or less
    for other in (laptop, _exchange_store(tmp_path / "again", "laptop", b"1\n"), _exchange_store(tmp_path, "x")):
        store = Store(other.vault, other.annotations, "laptop")
        before = _files(hub), _files(store)
        with pytest.raises(Diverged):
            push(store, hub)
        assert (_files(hub), _files(store)) == before
    again = Store(tmp_path / "again" / "laptop" / "vault", tmp_path / "again" / "laptop" / "tags", "laptop")
    with pytest.raises(Diverged):
        pull(again, hub)


def test_a_log_that_says_something_else_on_the_server_holds_no_other_back(tmp_path: Path) -> None:
    """It stays there as it is, also when it is erased here: the lines that are erased are others there. What else is
    new goes, erasures and tags too, and each time it is said which log did not."""
    hub, ref = _exchange_store(tmp_path, "hub"), "session:claude_code/s"
    push(_exchange_store(tmp_path / "before", "laptop", b"something else\n"), hub)
    laptop, log = _exchange_store(tmp_path, "laptop", b"one\n"), tmp_path / "laptop" / "s.jsonl"
    log.write_bytes(b"one\ntwo\nthree\n")
    vault = Vault(laptop.vault, "laptop")
    vault.capture("claude_code/s", log, force=True)
    vault.capture("claude_code/t", log, force=True)
    vault.put("claude_code/s/facts.json", b"{}")
    append_annotation(laptop.annotations, "laptop", target=ref, tag="keep", state="present", by="me")
    was = hub.held("laptop")
    for again in (False, True):
        erase_source(vault, Address("laptop", "claude_code/s", 1, 2 if again else 1), reason="mine")
        erase_source(vault, Address("laptop", "claude_code/t", 1, 2 if again else 1), reason="mine")
        moved = push(laptop, hub)
        assert [(left.device, left.log, type(left.why)) for left in moved.left_out] == [
            ("laptop", log_of("claude_code/s"), Diverged)
        ]
        assert moved.sessions == (not again) and hub.said("laptop", ANNOTATIONS) == laptop.said("laptop", ANNOTATIONS)
        there = Reader(hub.vault)
        assert [line.data for line in there.lines(Address("laptop", "claude_code/s"))] == [b"something else\n"]
        assert [line.data for line in there.lines(Address("laptop", "claude_code/t"))] == [
            None,
            None if again else b"two\n",
            b"three\n",
        ]
    assert {log: held for log, held in hub.held("laptop").items() if "/s" in log} == was
    assert push(laptop, hub).size == 0


@pytest.mark.parametrize("instead", [None, b"no zstd", rawcask_zstd.compress(b"another text\n")])
def test_exchange_leaves_out_only_the_log_whose_text_is_nowhere(tmp_path: Path, instead: bytes | None) -> None:
    """Whether its file is gone or damaged, and it is taken in once that is mended."""
    hub, laptop = _exchange_store(tmp_path, "hub"), _exchange_store(tmp_path, "laptop", b"one\n", b"two\n")
    log = tmp_path / "laptop" / "t.jsonl"
    log.write_bytes(b"three\n")
    Vault(laptop.vault, "laptop").capture("claude_code/t", log, force=True)
    lost = next(p for p in laptop.vault.glob("chunks/*/*.zst") if b"three" in rawcask_zstd.decompress(p.read_bytes()))
    kept = lost.read_bytes()
    lost.unlink() if instead is None else lost.write_bytes(instead)
    for _ in range(2):
        (left,) = push(laptop, hub).left_out
        assert left[:2] == ("laptop", "sources/claude_code/t.jsonl") and isinstance(left.why, Unexplained)
        assert "laptop: " in str(left.why) and "sources/claude_code/t.jsonl" in str(left.why)
        assert list(hub.held("laptop")) == ["sources/claude_code/s.jsonl"]
    lost.write_bytes(kept)
    assert push(laptop, hub).left_out == () and hub.held("laptop") == laptop.held("laptop")


def test_exchange_reads_no_chunk_twice_and_holds_none_whole(tmp_path: Path) -> None:
    """A chunk of 32 MB that packs to 1 kB, named once by each of three logs: each may be read, and is read a piece at
    a time. Together they say too much for one parcel, so the sender hands them over one by one. A log that names the
    chunk over and over is left out, by a server and by a machine that pulls alike, and so is one that is said to be
    read from as much where it had two lines; what else there is goes over."""
    text = bytes(32 << 20)
    sha, packed = hashlib.sha256(text).hexdigest(), rawcask_zstd.compress(text)
    evil, laptop = _exchange_store(tmp_path, "evil", b"one\n"), _exchange_store(tmp_path, "laptop", b"two\n")
    (evil.vault / "chunks" / sha[:2]).mkdir(parents=True, exist_ok=True)
    (evil.vault / "chunks" / sha[:2] / f"{sha}.zst").write_bytes(packed)

    def say(name: str, times: int) -> None:
        chunks = [{"sha256": sha, "first_byte": n * len(text), "bytes": len(text)} for n in range(times)]
        record = {"v": 1, "generation": 1, "shape": "blob", "chunks": chunks, "through_byte": times * len(text)}
        log = evil.vault / "devices" / "evil" / "sources" / "opencode" / f"{name}.jsonl"
        log.parent.mkdir(exist_ok=True)
        log.write_text(json.dumps(record) + "\n")

    for name in ("a", "b", "c"):
        say(name, 3)
    say("bomb", 1000)
    (first, *_), hub = evil.parcels("evil", {}), _exchange_store(tmp_path, "hub")
    Vault(hub.vault, "hub")
    hub.stage(evil.chunks(first.chunks))
    with pytest.raises(TooLarge, match="over and over"):
        hub.receive("evil", replace(first, tails=tuple(t for t in first.tails if "bomb" not in t.log)))

    (path := tmp_path / "cut.jsonl").write_bytes(b"one\ntwo\n")
    cut = Vault(evil.vault, "evil").capture("claude_code/cut", path, force=True).address
    erase_source(Vault(evil.vault, "evil"), replace(cut, line=1))
    stand_in = b"\n" + text + b"\n"
    sha = hashlib.sha256(stand_in).hexdigest()
    (evil.vault / "chunks" / sha[:2]).mkdir(parents=True, exist_ok=True)
    (evil.vault / "chunks" / sha[:2] / f"{sha}.zst").write_bytes(rawcask_zstd.compress(stand_in))
    chosen = {"v": 1, "when": "2026-12-22T10:00:00Z", "at": f"{cut}:1", "sha256": sha, "bytes": len(stand_in)}
    with (evil.vault / "stand-ins.jsonl").open("a") as fh:
        fh.write(json.dumps(chosen) + "\n")
    del stand_in
    tracemalloc.start()
    try:
        moved = push(evil, hub), pull(laptop, evil)
        most = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert most < len(text) / 4
    for store, by in zip((hub, laptop), moved, strict=True):
        left = {log: why for _, log, why in by.left_out}
        bomb = left["sources/opencode/bomb.jsonl"]
        assert isinstance(bomb, TooLarge) and "31.2 GB" in str(bomb)
        assert isinstance(left["sources/claude_code/cut.jsonl"], Unexplained)
        assert set(evil.held("evil")) - set(store.held("evil")) == set(left) and len(left) == 2


def test_a_log_that_needs_more_than_may_wait_is_left_out_by_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The oldest go when too many chunks wait, so those that others sent and no log came for keep nobody out."""
    monkeypatch.setattr("siftd.capture.exchange.MAX_STAGED", 20 << 16)
    laptop, hub = _exchange_store(tmp_path, "laptop", b"one\n"), _exchange_store(tmp_path, "hub")
    vault, log = Vault(laptop.vault, "laptop"), tmp_path / "noise.jsonl"
    for name, lines in (("before", 10), ("much", 40), ("then", 10)):
        log.write_bytes(b"".join(os.urandom(500).hex().encode() + b"\n" for _ in range(lines)))
        vault.capture(f"claude_code/{name}", log, target=1000, force=True)
        log.unlink()
    noise = [os.urandom(3000) for _ in range(30)]
    hub.stage((hashlib.sha256(text).hexdigest(), rawcask_zstd.compress(text)) for text in noise)

    moved = push(laptop, hub)
    assert [left.log for left in moved.left_out] == ["sources/claude_code/much.jsonl"]
    assert isinstance(moved.left_out[0].why, TooLarge)
    assert set(laptop.held("laptop")) - set(hub.held("laptop")) == {"sources/claude_code/much.jsonl"}
    monkeypatch.setattr("siftd.capture.exchange.MAX_STAGED", 1 << 23)
    assert push(laptop, hub).left_out == () and hub.held("laptop") == laptop.held("laptop")


@pytest.mark.parametrize("what", ["a log in the way", "a log that was faster", "an erasure", "a step that was stopped"])
def test_what_others_do_clears_away_no_chunk_that_waits_but_an_erased_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    """Or one machine could have another send its chunks again for ever. What is refused is owed nothing."""
    hub, waiting = _exchange_store(tmp_path, "hub", b"own\n"), tmp_path / "hub" / "vault-incoming"
    laptop, bench = _exchange_store(tmp_path, "laptop", b"one\n"), _exchange_store(tmp_path, "bench", b"SECRET\n")
    secret = Address("bench", "claude_code/s")
    if what != "a log that was faster":
        push(bench, hub)
    hub.stage((_packed(laptop) | _packed(bench)).items())
    erased = _packed(bench).keys()
    if what in ("a log in the way", "a log that was faster"):
        erased, again = set(), _exchange_store(tmp_path / "again", "bench")  # rawcask would not have both in one vault
        log = tmp_path / "below.jsonl"
        log.write_bytes(b"two\n")
        Vault(again.vault, "bench").capture(f"{secret.source}.jsonl/below", log, force=True)
        (parcel,) = again.parcels("bench", {})
        hub.stage(again.chunks(parcel.chunks))
        note = Owing.note

        def noted(owing: Owing, sent: Mapping[Address, str]) -> None:
            assert what == "a log that was faster"
            note(owing, sent)
            monkeypatch.undo()
            push(bench, hub)

        monkeypatch.setattr(Owing, "note", noted)
        with pytest.raises(ExchangeError, match="cannot be kept"):
            hub.receive("bench", parcel)
        assert not set(parcel.chunks) & {path.stem for path in (hub.vault / "chunks").rglob("*.zst")}
    elif what == "an erasure":
        erase_source(Vault(bench.vault, "bench"), secret)
        push(bench, hub)
    else:
        erase_source(Vault(hub.vault, "hub"), secret)
        (waiting / "left.owed").touch()
        hub.tidy()
    assert not list(waiting.glob("*.owed")) and _packed(laptop).keys() <= {path.stem for path in waiting.iterdir()}
    assert not erased & _packed(hub).keys()


def test_a_chunk_is_kept_before_the_next_is_asked_for(tmp_path: Path) -> None:
    """Together they may be more than fits in memory: whoever is at the other end says how large they are."""
    laptop, hub = _exchange_store(tmp_path, "laptop"), _exchange_store(tmp_path, "hub")
    log = tmp_path / "s.jsonl"
    log.write_bytes(b"".join(os.urandom(500).hex().encode() + b"\n" for _ in range(20)))
    Vault(laptop.vault, "laptop").capture("claude_code/s", log, target=1000, force=True)
    given = list[str]()

    class Watched(Store):
        def chunks(self, sha256s: Iterable[str]) -> Iterator[tuple[str, bytes]]:
            for sha in sha256s:
                assert {path.stem for path in tmp_path.glob("hub/vault-incoming/*")} == set(given)
                yield from super().chunks([sha])
                given.append(sha)

    assert push(Watched(laptop.vault, laptop.annotations, "laptop"), hub).logs and len(given) == 20


@pytest.mark.parametrize("over", [0, 1])
def test_no_more_is_laid_out_or_held_of_a_log_than_siftd_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, over: int
) -> None:
    """Also of one that came in before there was a bound, or that this machine captured itself: what it is read from
    is counted as it is read. Just as much as the bound is read."""
    agent = tmp_path / "projects" / "-r" / "s" / "subagents" / "agent-a1.jsonl"
    agent.parent.mkdir(parents=True)
    agent.write_bytes(b'{"type":"user"}\n' * 3)
    agent.with_suffix(".meta.json").write_bytes(b"{%s}" % (b" " * 98))
    chat = tmp_path / "ws" / "chatSessions" / "c.json"
    chat.parent.mkdir(parents=True)
    chat.write_bytes(b"{%s}" % (b" " * 498))
    vault = Vault(tmp_path / "vault", device="laptop")
    lines, blob = (
        capture_source(vault, harness, path, force=True).address
        for harness, path in ((claude_code.HARNESS, agent), (vscode.HARNESS, chat))
    )
    for harness, at, bound, size in (
        (claude_code.HARNESS, lines, "MAX_LINES", 3),
        (claude_code.HARNESS, lines, "MAX_LOG", 48),
        (claude_code.HARNESS, lines, "MAX_BESIDE", 100),
        (vscode.HARNESS, blob, "MAX_LOG", 500),
        (vscode.HARNESS, blob, "MAX_FACTS", len(vault.read(Address("laptop", f"{blob.source}/facts.json")))),
    ):
        with monkeypatch.context() as patched:
            patched.setattr(f"siftd.capture.vault.{bound}", size - over)
            with pytest.raises(LogTooLarge, match=at.source) if over else contextlib.nullcontext():
                reconstruct_bundle(vault, harness, at)


def test_exchange_meets_an_erasure_made_on_the_other_side(tmp_path: Path) -> None:
    hub, laptop = _exchange_store(tmp_path, "hub"), _exchange_store(tmp_path, "laptop", b"one\n", b"SECRET\n")
    (parcel,) = laptop.parcels("laptop", {})
    push(laptop, hub)
    line, source = Address("laptop", "claude_code/s", 1, 2), Address("laptop", "claude_code/s", 1)

    # The hub erases a line for the first time when the pull has asked for its devices already
    class ErasesMeanwhile(Store):
        def parcels(self, device: str, theirs: Mapping[str, Held]) -> Iterator[Parcel]:
            if not any(hub.vault.glob(f"devices/hub/{ERASURES}")):
                erase_source(Vault(hub.vault, "hub"), line, reason="meanwhile")
            return super().parcels(device, theirs)

    bench = _exchange_store(tmp_path, "bench")
    assert pull(bench, ErasesMeanwhile(hub.vault, hub.annotations, "hub")).left_out == ()
    assert [got.data for got in Reader(bench.vault).lines(source)] == [b"one\n", None]

    # The laptop does not know of it yet, and sends the chunk once more: the text does not stay
    (sha,) = parcel.chunks
    assert hub.receive("laptop", parcel) == (sha,)
    hub.stage(laptop.chunks([sha]))
    assert hub.receive("laptop", parcel) == ()
    assert [got.data for got in Reader(hub.vault).lines(source)] == [b"one\n", None]
    for zst in hub.vault.parent.rglob("*.zst"):
        assert b"SECRET" not in rawcask_zstd.decompress(zst.read_bytes())

    # A line that a power cut left half written on the hub is replaced by the whole one
    with (hub.vault / "devices" / "laptop" / "sources" / "claude_code" / "s.jsonl").open("ab") as fh:
        fh.write(b'{"v":1,"cut o')
    log = tmp_path / "laptop" / "s.jsonl"
    log.write_bytes(b"one\nSECRET\nthree\n")
    Vault(laptop.vault, "laptop").capture("claude_code/s", log, force=True)
    push(laptop, hub)
    assert hub.held("laptop") == laptop.held("laptop")
    assert [got.data for got in Reader(hub.vault).lines(source)] == [b"one\n", None, b"three\n"]


@pytest.mark.parametrize("backup", ["an older one", "none"])
def test_a_server_that_is_put_back_hears_again_of_what_it_erased_itself(tmp_path: Path, backup: str) -> None:
    """The machines have the server's erasures from it, and say them under their own names, as nobody may write under
    the server's. Once is enough, and what no machine erased stays."""
    hub, laptop = _exchange_store(tmp_path, "hub"), _exchange_store(tmp_path, "laptop", b"one\n", b"SECRET\n")
    push(laptop, hub)
    if backup == "an older one":
        shutil.copytree(hub.vault, tmp_path / "backup")
    source = Address("laptop", "claude_code/s", 1)
    erase_source(Vault(hub.vault, "hub"), replace(source, line=2), reason='by "ada"')
    pull(laptop, hub)
    shutil.rmtree(hub.vault)
    if backup == "an older one":
        shutil.copytree(tmp_path / "backup", hub.vault)

    assert push(laptop, hub).left_out == ()
    assert [got.data for got in Reader(hub.vault).lines(source)] == [b"one\n", None]
    assert not any(b"SECRET" in rawcask_zstd.decompress(packed) for packed in _packed(hub).values())
    assert not (hub.vault / "devices" / "hub").exists()
    pull(laptop, hub)
    assert push(laptop, hub) == pull(laptop, hub) == Moved()


def test_exchange_refuses_what_is_damaged_or_misnamed_and_takes_nothing_in(tmp_path: Path) -> None:
    hub, laptop = _exchange_store(tmp_path, "hub"), _exchange_store(tmp_path, "laptop", b"one\n", b"two\n")
    Vault(hub.vault, "hub")
    (good,) = laptop.parcels("laptop", {})
    (sha,) = good.chunks
    ((_, packed),), untouched = laptop.chunks([sha]), _files(hub)
    (tail,) = good.tails
    for name, data in (
        (sha, packed[:-3]),
        (sha, packed + b"x"),
        (sha, rawcask_zstd.compress(b"one\nTWO\n")),
        (sha, b"not zstd"),
        ("0" * 64, packed),
        ("../../../etc/passwd", packed),
        (sha.upper(), packed),
    ):
        with pytest.raises(ExchangeError):
            hub.stage([(name, data)])
    record = json.loads(tail.data)
    bad: list[tuple[str, str, bytes]] = [
        ("laptop", "sources/../../../../x.jsonl", tail.data),
        ("laptop", "/etc/x.jsonl", tail.data),
        ("laptop", "sources/claude_code/s.txt", tail.data),
        ("laptop", "vault.json", tail.data),
        ("laptop", "sources/claude_code/Upper.jsonl", tail.data),
        ("../hub", tail.log, tail.data),
        ("", tail.log, tail.data),
        ("laptop", tail.log, tail.data[:-1]),
        ("laptop", tail.log, b"[]\n"),
        ("laptop", tail.log, b"not json\n"),
        ("laptop", tail.log, b'{"v":' + b"[" * 100_000 + b"\n"),
        ("laptop", tail.log, json.dumps({**record, "chunks": "none"}).encode() + b"\n"),
        ("laptop", tail.log, json.dumps({**record, "v": 2}).encode() + b"\n"),
        ("laptop", tail.log, json.dumps({**record, "chunks": [{"sha256": "../x"}]}).encode() + b"\n"),
        ("laptop", ERASURES, b'{"v":1,"erase":"cap:nowhere"}\n'),
        ("laptop", ERASURES, b'{"v":1}\n'),
        ("laptop", ANNOTATIONS, b'{"target":"session:claude_code/s","tag":"a"}\n'),
    ]
    for device, log, data in bad:
        with pytest.raises(ExchangeError):
            hub.receive(device, Parcel((Tail(log, Held.of(b""), data),)))
    assert _files(hub) == untouched

    # A chunk whose log never comes is dropped, and the same parcel twice is taken in once
    hub.stage([(sha, packed)])
    (staged,) = (p for p in hub.vault.parent.rglob("*.zst"))
    os.utime(staged, (0, 0))
    hub.tidy()
    assert not staged.exists()
    assert hub.receive("laptop", good) == (sha,)
    hub.stage([(sha, packed)])
    assert hub.receive("laptop", good) == hub.receive("laptop", good) == ()
    assert hub.held("laptop") == laptop.held("laptop") and not list(staged.parent.iterdir())


def test_exchange_takes_pushes_of_one_machine_that_overlap_in_either_order(tmp_path: Path) -> None:
    """A timer and a person push at once: each saw the server before the other's logs were in."""
    laptop = _exchange_store(tmp_path, "laptop", b"one\n")
    early = [*laptop.parcels("laptop", {})]
    log = tmp_path / "laptop" / "s.jsonl"
    log.write_bytes(b"one\ntwo\n")
    Vault(laptop.vault, "laptop").capture("claude_code/s", log, force=True)
    late = [*laptop.parcels("laptop", {})]
    assert late[0].tails[0].data.startswith(early[0].tails[0].data)
    for order in ([*early, *late], [*late, *early]):
        hub = _exchange_store(tmp_path / str(order is early), "hub")
        for parcel in order:
            hub.stage(laptop.chunks(hub.receive("laptop", parcel)))
            assert hub.receive("laptop", parcel) == ()
        assert hub.held("laptop") == laptop.held("laptop")


def test_exchange_joins_the_tags_of_a_machine_that_is_spelled_two_ways(tmp_path: Path) -> None:
    """Tags go under the machine's name as it is spelled, captures under its plain form, and what is pulled too."""
    name, plain = "Kays-MacBook-Pro.local", "kays-macbook-pro-local"
    mac, hub = _exchange_store(tmp_path, plain, b"one\n"), _exchange_store(tmp_path, "hub")

    def tag(store: Store, tag: str) -> None:
        append_annotation(store.annotations, name, target="session:claude_code/s", tag=tag, state="present", by="me")

    tag(mac, "a")
    assert push(mac, hub).logs and hub.devices() == [plain]
    new = _exchange_store(tmp_path / "again", plain)
    pull(new, hub)
    tag(new, "b")
    assert len(list(new.annotations.iterdir())) == 2
    push(new, hub)
    pull(mac, hub)
    for store in (mac, hub, new):
        assert {event.tag for event in read_annotations(store.annotations)} == {"a", "b"}
    assert pull(new, hub) == pull(mac, hub) == push(mac, hub) == Moved()


def test_a_log_comes_after_the_erasure_that_says_what_is_gone_from_it(tmp_path: Path) -> None:
    """What stands in for an erased text is named by one machine, and the erasure may be another's, which comes last.
    Taken in before that, nothing would need it, and the next sweep would take it away."""
    laptop, hub = _exchange_store(tmp_path, "laptop", b"one\n", b"SECRET\n", b"two\n"), _exchange_store(tmp_path, "hub")
    push(laptop, hub)
    vaults = {name: Vault(hub.vault, name) for name in ("bench", "mac", "zoe")}
    other = tmp_path / "other.jsonl"
    other.write_bytes(b"of the bench\n")
    vaults["bench"].capture("claude_code/other", other, force=True)
    vaults["zoe"].erase(Address("laptop", "claude_code/s", 1, 2), reason="")
    vaults["mac"].erase(Address("bench", "claude_code/other", 1, 1), reason="")
    erased, stands_in = hub.said("zoe", ERASURES)
    (hub.vault / "devices" / "zoe" / ERASURES).write_bytes(erased)
    (hub.vault / "devices" / "laptop" / ERASURES).write_bytes(stands_in)
    new = _exchange_store(tmp_path / "new", "new")
    assert pull(new, hub).left_out == () and new.held("laptop") == hub.held("laptop")
    lines = Reader(new.vault).lines(Address("laptop", "claude_code/s"))
    assert [line.data for line in lines] == [b"one\n", None, b"two\n"]


_ALL_OF_IT = {"lines": 99, "first_byte": 0, "bytes": 99}
_YET_TO_COME = [  # of a log with two lines, and of one that is not there
    {"v": 1, "when": "2026-12-22T10:00:00Z", "erase": f"cap:laptop/claude_code/{at}", **lines, "reason": ""}
    for at, lines in (
        ("s@2:1", _ALL_OF_IT),
        ("s@1:1", _ALL_OF_IT),
        ("s@1", {}),
        ("t@1:1", _ALL_OF_IT),
        ("t@1", {}),
    )
]


@pytest.mark.parametrize("pushed", [True, False])
def test_what_is_yet_to_come_no_server_and_no_machine_erases(tmp_path: Path, pushed: bool) -> None:
    """Such an erasure takes what there is. What a machine captures later passes over all the numbers that it names, be
    it pulled from a server or pushed to one that captures too."""
    laptop, hub = _exchange_store(tmp_path, "laptop", b"one\n", b"two\n"), _exchange_store(tmp_path, "hub")
    push(laptop, hub)
    lies = b"".join(json.dumps(record).encode() + b"\n" for record in _YET_TO_COME)
    if pushed:
        where = {"vault_dir": laptop.vault, "annotations_dir": laptop.annotations, "accounts_dir": tmp_path}
        parcel = parcel_to_json(Parcel((Tail(ERASURES, Held.of(b""), lies),)))
        SyncDesk(**where, device="laptop").receive(None, "bench", parcel)
    else:
        (hub.vault / "devices" / "hub").mkdir()
        (hub.vault / "devices" / "hub" / ERASURES).write_bytes(lies)
        assert pull(laptop, hub).not_erased == 0
    log, vault = tmp_path / "laptop" / "s.jsonl", Vault(laptop.vault, "laptop")
    log.write_bytes(b"one\ntwo\nthree\n")
    for source, reads in (
        ("claude_code/s", [None, None, b"three\n"]),
        ("claude_code/t", [b"one\n", b"two\n", b"three\n"]),
    ):
        vault.capture(source, log, force=True)
        assert [line.data for line in vault.lines(Address("laptop", source))] == reads
        push(laptop, hub)
        assert [line.data for line in Reader(hub.vault).lines(Address("laptop", source))] == reads
        erase_source(vault, Address("laptop", source), reason="and what came is erased as ever")
        assert not any(line.data for line in vault.lines(Address("laptop", source)))
        assert spread_erasures(vault).held_by == ()


def test_a_new_disk_pushes_though_what_it_erased_fills_more_than_a_parcel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """That something of its logs was erased on a server for some projects says why this machine has none of it, and is
    in whichever parcel."""
    monkeypatch.setattr("siftd.capture.exchange.PARCEL_LOG_BYTES", 100)
    work, laptop = _exchange_store(tmp_path, "work"), _exchange_store(tmp_path, "laptop")
    log, vault = tmp_path / "s.jsonl", Vault(laptop.vault, "laptop")
    log.write_bytes(b"one\n")
    sources = [f"claude_code/{name}" for name in ("a", "b", "c")]
    for source in sources:
        vault.capture(source, log, force=True)
    everything = Chosen({("laptop", source) for source in sources}, ())
    push(laptop, work, everything)
    for source in sources:
        erase_source(vault, Address("laptop", source), reason="gone")
    push(laptop, work, everything)
    shutil.rmtree(tmp_path / "laptop")
    assert pull(laptop, work, sent_some="work").left_out == push(laptop, work, everything).left_out == ()


def test_a_server_for_some_projects_erases_nothing_that_it_was_not_sent(tmp_path: Path) -> None:
    """Nor does it say what else a log said: that is what stands in for a text that is erased."""
    laptop, hub = _exchange_store(tmp_path, "laptop", b"one\n", b"two\n"), _exchange_store(tmp_path, "hub")
    work, log = _exchange_store(tmp_path, "work"), tmp_path / "laptop" / "s.jsonl"

    def read(source: str) -> list[bytes | None]:
        return [line.data for line in Reader(laptop.vault).lines(Address("laptop", source))]

    push(laptop, hub)
    push(laptop, work, Chosen(frozenset({("laptop", "claude_code/s")}), frozenset(), frozenset(), frozenset()))
    (work.vault / "devices" / "work").mkdir()
    lies = b"".join(json.dumps(record).encode() + b"\n" for record in _YET_TO_COME)
    (work.vault / "devices" / "work" / ERASURES).write_bytes(lies)
    took = pull(laptop, work, sent_some="work")
    assert (took.not_erased, took.erased) == (3, ())  # what it says of no log that is here is left
    log.write_bytes(b"one\ntwo\nthree\n")
    vault = Vault(laptop.vault, "laptop")
    vault.capture("claude_code/s", log, force=True)
    vault.capture("claude_code/t", log, force=True)
    assert read("claude_code/s") == read("claude_code/t") == [b"one\n", b"two\n", b"three\n"]

    records, forged = work.vault / "devices" / "work" / ERASURES, tmp_path / "forged"
    records.unlink()
    erase_source(Vault(work.vault, "work"), Address("laptop", "claude_code/s", 1, 1), reason="mine", settle=False)
    forged.write_bytes(b"\nFORGED\n")
    Vault(work.vault, "bench").capture("claude_code/forged", forged, force=True)  # so the laptop has that text too
    *others, stands_in = map(json.loads, records.read_bytes().splitlines())
    stands_in |= {"replacement": hashlib.sha256(forged.read_bytes()).hexdigest()}
    records.write_text("".join(json.dumps(record) + "\n" for record in [*others, stands_in]))
    assert [json.loads(line)["reason"] for _, line in pull(laptop, work, sent_some="work").erased] == ["mine"]
    assert read("claude_code/s") == [None, b"two\n", b"three\n"] and "replace" in stands_in
    # Said once more, by another server, nothing more goes by it
    (hub.vault / "devices" / "hub").mkdir()
    (hub.vault / "devices" / "hub" / ERASURES).write_bytes(records.read_bytes().splitlines(keepends=True)[0])
    assert pull(laptop, hub).erased == ()
    log.write_bytes(b"four\n")
    assert Vault(laptop.vault, "laptop").capture("claude_code/s", log, force=True).address.generation == 2
    assert read("claude_code/s") == [b"four\n"]


@pytest.mark.parametrize("called", ["work", "desk", "hub"])
def test_what_a_server_for_some_projects_says_in_the_name_of_another_machine_is_its_own_word(
    tmp_path: Path, called: str
) -> None:
    """It may erase what it was sent, and tag it. But nobody else is to take that for what the other machine said, the
    server least that gets everything, also where it calls itself by the name of one. What that machine itself says
    there comes beside it."""
    laptop, hub = _exchange_store(tmp_path, "laptop", b"one\n", b"two\n"), _exchange_store(tmp_path, "hub")
    work, ref = replace(_exchange_store(tmp_path, "work"), device=called), "session:claude_code/s"
    words = words_of("work")
    push(laptop, work, chosen := Chosen({("laptop", "claude_code/s")}, {ref}))
    erase_source(Vault(work.vault, "desk"), Address("laptop", "claude_code/s", 1, 1), reason="mine", settle=False)
    seen = AnnotationEvent(ref, "seen", "present", "2026-12-22T10:00:00Z", "ada")
    append_annotations(work.annotations, "desk", [seen])
    told = {log: work.said("desk", log)[:1] for log in (ERASURES, ANNOTATIONS)}
    assert [device for device, _ in pull(laptop, work, sent_some="work").erased] == [words]
    assert {log: laptop.said(words, log)[:1] for log in told} == told and not laptop.held("desk")
    assert pull(laptop, work, sent_some="work") == Moved()
    push(laptop, work, chosen)
    assert not {*told[ERASURES], *laptop.said(words, ERASURES)}.intersection(work.said("laptop", ERASURES))
    push(laptop, hub)
    assert hub.said(words, ERASURES) == laptop.said(words, ERASURES)
    assert told[ERASURES][0] not in [
        line for by in ("laptop", "desk", "hub", "work") for line in hub.said(by, ERASURES)
    ]

    (hub.vault / "devices" / "desk").mkdir()
    (hub.vault / "devices" / "desk" / ERASURES).write_bytes(told[ERASURES][0])
    assert pull(laptop, hub).erased == () and laptop.said("desk", ERASURES) == told[ERASURES]

    # In the name of this machine it says nothing, but on a new disk; and what it gave back then is no lie later.
    append_annotations(work.annotations, "laptop", [replace(seen, tag="mine")])
    assert pull(laptop, work, sent_some="work").in_our_name == 1
    shutil.rmtree(tmp_path / "laptop")
    new = _exchange_store(tmp_path / "new", "laptop")
    assert pull(new, work, sent_some="work").in_our_name == 0 and len(new.said(words, ANNOTATIONS)) == 2
    log = tmp_path / "t.jsonl"
    log.write_bytes(b"three\n")
    Vault(new.vault, "laptop").capture("claude_code/t", log, force=True)
    assert pull(new, work, sent_some="work") == Moved() and not new.said("laptop", ANNOTATIONS)


@pytest.mark.parametrize("killed", [True, False])
@pytest.mark.parametrize("what", ["a log", "a log once more", "a log that is cut", "an erasure", "erasing it here"])
def test_what_a_step_that_was_stopped_owes_is_done_by_the_next_to_come_by(
    tmp_path: Path, what: str, killed: bool
) -> None:
    """A server is killed, or fails, at every single thing that it does with a file: while it takes in a log, one with a
    line that was erased there or here meanwhile, or an erasure, or erases something itself. The next that comes, be it
    the same parcel again, a push, an exchange that begins or an index brought up to date, comes to a store that nobody
    has cleared up. It leaves nothing there of a text that is erased, or that no log says; and what is left of a log is
    read as its sender does, whatever else is said to stand in for it."""
    start, source, texts = tmp_path / "start", "claude_code/s", [b"SECRET\n", b"one\n", b"SECOND\n", b"two\n"]
    hub, laptop = _exchange_store(start, "hub"), _exchange_store(start, "laptop")
    (log := tmp_path / "s.jsonl").write_bytes(b"".join(texts))
    vault = Vault(laptop.vault, "laptop")
    vault.capture(source, log, target=10, force=True)
    Vault(hub.vault, "hub")
    secret = Address("laptop", source, 1, 1)
    first, second = vault.generation(replace(secret, line=None)).chunks

    def sent(theirs: Mapping[str, Held]) -> tuple[Parcel, dict[str, bytes]]:
        (parcel,) = laptop.parcels("laptop", theirs)
        return parcel, dict(laptop.chunks(parcel.chunks))

    def erase(laptop: Store = laptop) -> None:
        """What another device says of it comes first: that the rest of the log stands in for this part of it."""
        lie = {"v": 1, "when": "2026-12-22T10:00:00Z", "replace": str(secret), "original": first.sha256}
        with (laptop.vault / "devices" / "laptop" / ERASURES).open("a") as fh:
            fh.write(json.dumps({**lie, "replacement": second.sha256}) + "\n")
        erase_source(Vault(laptop.vault, "laptop"), secret)

    (parcel, chunks), was = sent({}), _packed(laptop)
    if what in ("a log once more", "an erasure", "erasing it here"):
        push(laptop, hub)
    if what == "a log once more":
        erase_source(Vault(hub.vault, "hub"), secret)
    elif what in ("an erasure", "a log that is cut"):
        erase()
        parcel, chunks = sent(hub.held("laptop"))
    if what == "an erasure":
        hub.stage(was.items())  # as an exchange does that is still going on
    came_to = Counter[str]()
    for step in itertools.count(1):
        root = tmp_path / str(step)
        shutil.copytree(start, root)
        hub, laptop = (Store(root / name / "vault", root / name / "tags", name) for name in ("hub", "laptop"))

        def step_of_it(hub: Store = hub) -> None:
            if what == "erasing it here":
                erase_source(Vault(hub.vault, "hub"), secret)
                return
            while lacking := hub.receive("laptop", parcel):
                hub.stage((sha, chunks[sha]) for sha in lacking)

        if not stopped_at(step, hub.vault.parent, step_of_it, killed=killed):
            break
        if what == "a log":
            erase(laptop)
        then = ["the same", "a push", "an exchange", "the index"][step % 4]
        came_to[then] += 1
        hub = Store(hub.vault, hub.annotations, "hub")
        folders = {"vault_dir": hub.vault, "annotations_dir": hub.annotations, "device": "hub"}
        if then != "the same":
            for path in hub.vault.with_name("vault-incoming").glob("*"):
                os.utime(path, (0, 0))  # an hour later: until then it is not known whether a log still comes
        if then == "the same":
            step_of_it(hub)
        elif then != "the index":
            SyncDesk(**folders, accounts_dir=root / "none").devices(None)
            assert then == "an exchange" or push(laptop, hub).left_out == ()
        else:
            others = {"index_path": root / "index.db", "vectors_dir": root / "vectors", "config_path": root / "none"}
            update_index_of(CallContext(**folders, **others))

        reader = Reader(hub.vault)
        lines = [line.data for at in reader.sources() for line in reader.lines(at)]
        assert lines in ([], texts, [None, *texts[1:]])
        if then == "the same" or (then == "a push" and what != "erasing it here"):
            assert lines and (lines[0] is None) == (what != "a log" or then != "the same"), (step, then)
        there = any(b"SECRET" in rawcask_zstd.decompress(packed) for packed in _packed(hub).values())
        assert there == (b"SECRET\n" in lines), (step, then)
        if then != "the same":
            assert not list(hub.vault.with_name("vault-incoming").glob("*")), (step, then)
    assert min(came_to.values()) > 3 and len(came_to) == 4


def test_what_is_owed_where_a_log_is_damaged_is_tried_once_an_exchange(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """To see that it still cannot be done takes a look at every log. It is done once that one is mended."""
    laptop, hub = _exchange_store(tmp_path, "laptop", b"one\n", b"SECRET\n"), _exchange_store(tmp_path, "hub")
    bench = _exchange_store(tmp_path, "bench", b"two\n")
    push(laptop, hub)
    push(bench, hub)
    (log,) = (hub.vault / "devices" / "bench" / "sources").rglob("s.jsonl")
    whole = log.read_bytes()
    log.write_bytes(b"{}\n")
    erase_source(Vault(hub.vault, "hub"), Address("laptop", "claude_code/s", 1, 2))

    tries = list[Path]()
    settle = Vault.settle

    def counted(vault: Vault, **asked: Any) -> tuple[str, ...]:
        tries.extend([vault.root] if vault.root == hub.vault else [])
        return settle(vault, **asked)

    monkeypatch.setattr(Vault, "settle", counted)

    def tried(work: Callable[[], object]) -> int:
        tries.clear()
        work()
        return len(tries)

    def send() -> None:
        path = tmp_path / "more.jsonl"
        path.write_bytes(os.urandom(8).hex().encode() + b"\n")
        Vault(laptop.vault, "laptop").capture(f"claude_code/{path.read_text().strip()}", path, force=True)
        assert push(laptop, hub).left_out == ()

    def is_there() -> bool:
        return any(b"SECRET" in rawcask_zstd.decompress(packed) for packed in _packed(hub).values())

    assert [tried(work) for work in (send, send, hub.tidy, send, hub.tidy, send)] == [1, 0, 1, 0, 1, 0]
    assert is_there()
    log.write_bytes(whole)
    assert tried(hub.tidy) == 1 and not is_there() and tried(hub.tidy) == 0


def test_exchange_sends_no_erased_text_that_another_log_still_holds(tmp_path: Path) -> None:
    """A fork's log begins as the first one's does, so both name one chunk. Erased in one, it stays for the other."""
    hub, laptop = _exchange_store(tmp_path, "hub"), _exchange_store(tmp_path, "laptop", b"one\n", b"SECRET\n")
    vault = Vault(laptop.vault, "laptop")
    vault.capture("claude_code/Fork", tmp_path / "laptop" / "s.jsonl", force=True)
    vault.erase(Address("laptop", "claude_code/s", 1, 2), reason="only here")
    sent: list[bytes] = []

    class Watched(Store):
        def stage(self, chunks: Iterable[tuple[str, bytes]]) -> None:
            chunks = list(chunks)
            sent.extend(rawcask_zstd.decompress(packed) for _, packed in chunks)
            super().stage(chunks)

    watched = Watched(hub.vault, hub.annotations, "hub")
    assert push(laptop, watched, Chosen(logs={("laptop", "claude_code/s")}, refs=())).left_out == ()
    assert [line.data for line in Reader(hub.vault).lines(Address("laptop", "claude_code/s", 1))] == [b"one\n", None]
    assert sent and not any(b"SECRET" in data for data in sent)
    vault.erase(Address("laptop", "claude_code/s", 1), reason="all of it")
    push(laptop, _exchange_store(tmp_path / "other", "other"), Chosen(logs={("laptop", "claude_code/s")}, refs=()))
    assert not list((tmp_path / "other").rglob("*.zst"))


def test_capture_all_collects_git_host_facts_and_aider_identity_path_override(tmp_path: Path) -> None:
    repo = _repository(tmp_path / "git_proj", "git@example.com:team/proj.git")
    aider_file = repo / ".aider.chat.history.md"
    shutil.copyfile(FIXTURES / ".aider.chat.history.md", aider_file)

    # VS Code session pointing at the same git repo via workspace.json
    vs_root = tmp_path / "vs" / "workspaceStorage"
    vs_chat = vs_root / "h1" / "chatSessions"
    vs_chat.mkdir(parents=True)
    (vs_root / "h1" / "workspace.json").write_text(json.dumps({"folder": f"file://{repo}"}), encoding="utf-8")
    shutil.copyfile(FIXTURES / "vscode_turn_patches.jsonl", vs_chat / "s1.jsonl")

    vault = Vault(tmp_path / "vault", device="laptop")
    tz = ZoneInfo("America/Chicago")
    res = capture_all(
        vault,
        harnesses=[aider.HARNESS, vscode.HARNESS],
        roots={"aider": [repo], "vscode": [vs_root]},
        tz=tz,
        force=True,
    )
    assert len(res) == 2
    for item in res:
        h = aider.HARNESS if item.source.startswith("aider/") else vscode.HARNESS
        env = reconstruct_bundle(vault, h, item.address)
        assert env.host_facts == HostFacts("git@example.com:team/proj.git", "main", tz, str(repo))

    # Explicit identity_path override round-trips identically to open_file
    custom_id_path = "/canonical/team/proj/.aider.chat.history.md"
    direct_custom = open_file(aider.HARNESS, aider_file, tz=tz, identity_path=custom_id_path)
    cap_custom = capture_source(
        vault,
        aider.HARNESS,
        aider_file,
        source_id="custom-aider",
        host_facts=HostFacts(tz=tz),
        identity_path=custom_id_path,
        force=True,
    )
    env_custom = reconstruct_bundle(vault, aider.HARNESS, cap_custom.address)
    assert env_custom.bundle.identity_path == custom_id_path
    assert cache_key(env_custom.bundle) == cache_key(direct_custom)


def test_erase_source_gc_flag_controls_orphan_chunk_sweep(tmp_path: Path) -> None:
    p = tmp_path / "s.jsonl"
    p.write_bytes(
        _jsonl_bytes(
            [
                {
                    "type": "user",
                    "uuid": "u-1",
                    "sessionId": "gc-1",
                    "timestamp": "2026-12-09T10:00:00Z",
                    "message": {"role": "user", "content": "one"},
                },
                {
                    "type": "user",
                    "uuid": "u-2",
                    "sessionId": "gc-1",
                    "timestamp": "2026-12-09T10:00:01Z",
                    "message": {"role": "user", "content": "two"},
                },
            ]
        )
    )
    vault_root = tmp_path / "vault"
    vault = Vault(vault_root, device="laptop")
    cap = capture_source(vault, claude_code.HARNESS, p, force=True)

    # Plant an orphaned chunk + temp file under chunks/
    orphan_dir = vault_root / "chunks" / "00"
    orphan_dir.mkdir(parents=True, exist_ok=True)
    orphan_chunk = orphan_dir / ("0" * 64 + ".zst")
    orphan_tmp = orphan_dir / ".tmp-stale"
    orphan_chunk.write_bytes(b"stale")
    orphan_tmp.write_bytes(b"stale")

    # settle=False leaves orphan chunk and temp file alone
    erase_source(vault, Address("laptop", cap.source, 1, 1), reason="line 1", settle=False, gc=False)
    assert orphan_chunk.exists() and orphan_tmp.exists()

    # settle=True, gc=True sweeps both orphan chunk and stale temp file
    erased = erase_source(vault, Address("laptop", cap.source, 1, 2), reason="line 2", settle=True, gc=True)
    assert ("0" * 64) in erased.removed
    assert not orphan_chunk.exists()
    assert not orphan_tmp.exists()


def test_capture_all_disambiguates_colliding_live_paths_and_stays_idempotent(tmp_path: Path) -> None:
    """Reproduce multiple live Claude Code workflow journal.jsonl files sharing SessionKey('claude_code', 'journal')."""
    claude_root = tmp_path / "claude" / "projects" / "-home-dev-app"
    unique_sid = "99999999-aaaa-bbbb-cccc-dddddddddddd"
    wf_paths: list[Path] = []
    for wf_id in ("wf_01", "wf_02", "wf_03"):
        wf_dir = claude_root / unique_sid / "subagents" / "workflows" / wf_id
        wf_dir.mkdir(parents=True)
        jp = wf_dir / "journal.jsonl"
        jp.write_bytes(
            _jsonl_bytes(
                [
                    {
                        "type": "user",
                        "uuid": f"u-{wf_id}",
                        "sessionId": f"sess-{wf_id}",
                        "timestamp": "2026-12-09T12:00:00Z",
                        "message": {"role": "user", "content": f"run {wf_id}"},
                    }
                ]
            )
        )
        wf_paths.append(jp)

    # Include a normal unique session alongside the colliding workflow journals
    unique_path = claude_root / f"{unique_sid}.jsonl"
    unique_path.write_bytes(
        _jsonl_bytes(
            [
                {
                    "type": "user",
                    "uuid": "u-main",
                    "sessionId": unique_sid,
                    "timestamp": "2026-12-09T12:00:00Z",
                    "message": {"role": "user", "content": "main session"},
                }
            ]
        )
    )

    vault = Vault(tmp_path / "vault", device="laptop")
    pass1 = capture_all(vault, harnesses=[claude_code.HARNESS], roots={"claude_code": [claude_root]}, force=True)
    assert len(pass1) == 4
    sources_p1 = [r.source for r in pass1]
    assert len(set(sources_p1)) == 4
    assert f"claude_code/{unique_sid}" in sources_p1
    journal_sources = sorted(s for s in sources_p1 if s.startswith("claude_code/journal-"))
    assert len(journal_sources) == 3

    # Second capture_all pass is strictly idempotent
    pass2 = capture_all(vault, harnesses=[claude_code.HARNESS], roots={"claude_code": [claude_root]}, force=True)
    assert [r.source for r in pass2] == sources_p1
    assert all(r.primary.reason == "unchanged" and r.facts_pass.reason == "unchanged" for r in pass2)

    # Deleting 2 of the 3 journals leaves the 3rd pinned to its existing hashed source (no duplicate!)
    wf_paths[0].unlink()
    wf_paths[1].unlink()
    pass3 = capture_all(vault, harnesses=[claude_code.HARNESS], roots={"claude_code": [claude_root]}, force=True)
    assert len(pass3) == 2
    assert all(r.primary.reason == "unchanged" for r in pass3)
    assert len([*scan_vault_sources(vault, harnesses=(claude_code.HARNESS,))]) == 4

    # Direct capture_source on the remaining journal also resolves to its existing hashed source
    direct_res = capture_source(vault, claude_code.HARNESS, wf_paths[2], force=True)
    assert direct_res.source in journal_sources
    assert direct_res.primary.reason == "unchanged"


def test_capture_source_disambiguates_sequential_and_blob_path_collisions(tmp_path: Path) -> None:
    """Day-1 unique file keeps unsuffixed source_id; Day-2 colliding path disambiguates cleanly."""
    vault = Vault(tmp_path / "vault", device="laptop")

    # Day 1: single journal.jsonl gets clean unsuffixed claude_code/journal
    d1 = tmp_path / "wf_a" / "journal.jsonl"
    d1.parent.mkdir()
    d1.write_bytes(
        _jsonl_bytes(
            [
                {
                    "type": "user",
                    "uuid": "u1",
                    "sessionId": "sa",
                    "timestamp": "2026-12-09T12:00:00Z",
                    "message": {"role": "user", "content": "A"},
                }
            ]
        )
    )
    r1 = capture_source(vault, claude_code.HARNESS, d1, force=True)
    assert r1.source == "claude_code/journal"

    # Day 2: second live journal.jsonl at another path disambiguates without path-conflict
    d2 = tmp_path / "wf_b" / "journal.jsonl"
    d2.parent.mkdir()
    d2.write_bytes(
        _jsonl_bytes(
            [
                {
                    "type": "user",
                    "uuid": "u2",
                    "sessionId": "sb",
                    "timestamp": "2026-12-09T12:01:00Z",
                    "message": {"role": "user", "content": "B"},
                }
            ]
        )
    )
    r2 = capture_source(vault, claude_code.HARNESS, d2, force=True)
    assert r2.source.startswith("claude_code/journal-") and r2.source != r1.source

    # Re-capturing both stays pinned to their respective sources (even after d1 is deleted!)
    assert capture_source(vault, claude_code.HARNESS, d1, force=True).primary.reason == "unchanged"
    d1.unlink()
    r2_again = capture_source(vault, claude_code.HARNESS, d2, force=True)
    assert r2_again.source == r2.source and r2_again.primary.reason == "unchanged"

    # Colliding lines=False VS Code stems in separate workspaceStorage hashes stay distinct
    vs_root = tmp_path / "vs" / "workspaceStorage"
    for hdir, ws_name in (("h1", "/proj/one"), ("h2", "/proj/two")):
        cdir = vs_root / hdir / "chatSessions"
        cdir.mkdir(parents=True)
        (vs_root / hdir / "workspace.json").write_text(json.dumps({"folder": f"file://{ws_name}"}), encoding="utf-8")
        shutil.copy2(FIXTURES / "vscode_turn_patches.jsonl", cdir / "same-id.jsonl")

    vs_res = capture_all(vault, harnesses=[vscode.HARNESS], roots={"vscode": [vs_root]})
    assert len(vs_res) == 2 and len({r.source for r in vs_res}) == 2
    shutil.rmtree(vs_root)
    workspaces = {
        assemble(reconstruct_bundle(vault, vscode.HARNESS, r.address).bundle).conversations[0].workspace_path
        for r in vs_res
    }
    assert workspaces == {"/proj/one", "/proj/two"}


@pytest.mark.parametrize("ails", ["manifest", *(["locked"] if os.geteuid() else [])])
def test_a_log_that_cannot_be_captured_keeps_no_other_from_it(tmp_path: Path, ails: str) -> None:
    """What the vault has noted of it is damaged, or nobody may open its file. Where the vault itself cannot be written
    in, no log can be captured, and that is no log's fault."""
    roots = {"claude_code": [tmp_path / "projects"]}
    logs = [tmp_path / "projects" / "-w" / f"{name}.jsonl" for name in ("a", "b", "c")]
    logs[0].parent.mkdir(parents=True)

    def say(what: str) -> None:
        for log in logs:
            log.write_bytes(_jsonl_bytes([{"type": "user", "uuid": what, "timestamp": "2026-12-09T12:00:00Z"}]))

    def capture(failed: list[NotCaptured] | None) -> list[str]:
        done = capture_all(vault, harnesses=[claude_code.HARNESS], roots=roots, force=True, failed=failed)
        return [result.source for result in done]

    vault = Vault(tmp_path / "vault", "laptop")
    say("one")
    assert len(capture(None)) == 3
    say("two")
    if ails == "manifest":
        with (tmp_path / "vault/devices/laptop/sources/claude_code/b.jsonl").open("ab") as manifest:
            manifest.write(b"no record\n")
    else:
        logs[1].chmod(0)
    failed: list[NotCaptured] = []
    assert capture(failed) == ["claude_code/a", "claude_code/c"]
    assert failed == [NotCaptured("claude_code", logs[1], "format-unknown" if ails == "manifest" else "EACCES")]
    with pytest.raises((VaultError, OSError)):
        capture(None)

    if os.geteuid():
        logs[1].chmod(0o600)
        say("three")
        chunks = tmp_path / "vault" / "chunks"
        for folder in (*chunks.iterdir(), chunks):
            folder.chmod(0o500)
        with pytest.raises(PermissionError):
            capture([])
        for folder in (chunks, *chunks.iterdir()):
            folder.chmod(0o700)


def test_scan_vault_sources_matches_sources_and_generation(tmp_path: Path) -> None:
    """``scan_vault_sources`` agrees field-for-field with ``vault.sources`` + ``vault.generation`` across lines, blobs,
    side sources, missing facts, erasures, and multiple devices. What it cannot tell how to read, a source of the wrong
    shape or of a harness nobody here knows, comes with that said. What a log costs to read is the capture machine's to
    check."""
    src_root = tmp_path / "origins"
    corpus = log_of_each_harness(src_root)
    vault_laptop = Vault(tmp_path / "vault", device="laptop")
    vault_bench = Vault(tmp_path / "vault", device="bench")

    # Capture all 9 harnesses on laptop + a peer claude_code copy on bench.
    captured: dict[str, Address] = {}
    for harness in HARNESSES:
        path, opts = corpus[harness.name]
        hf = HostFacts(git_remote="git@example.com:org/repo.git", branch="main", tz=opts.get("tz") or ZoneInfo("UTC"))
        captured[harness.name] = capture_source(vault_laptop, harness, path, host_facts=hf, force=True).address
    capture_source(vault_bench, claude_code.HARNESS, corpus["claude_code"][0], force=True)

    # Add a primary source with NO facts.json (raw put) and a wrong-shape primary under a lines harness.
    raw_lines = tmp_path / "no-facts.jsonl"
    raw_lines.write_bytes(
        _jsonl_bytes(
            [
                {
                    "type": "user",
                    "uuid": "nf-1",
                    "sessionId": "nf-1",
                    "timestamp": "2026-12-09T12:00:00Z",
                    "message": {"role": "user", "content": "raw without facts"},
                }
            ]
        )
    )
    vault_bench.capture("claude_code/no-facts", raw_lines, force=True)
    vault_bench.put("claude_code/wrong-shape", b"blob-under-lines-harness")
    vault_bench.put("unrecognized_harness/ignored", b"not-a-harness")

    # Apply line erasure on claude_code, facts erasure on codex_cli, and whole-source erasure on antigravity_cli.
    erase_source(vault_laptop, Address("laptop", captured["claude_code"].source, 1, 1), reason="line redact")
    erase_source(vault_laptop, Address("laptop", f"{captured['codex_cli'].source}/facts.json"), reason="drop facts")
    erase_source(vault_laptop, Address("laptop", captured["antigravity_cli"].source), reason="wipe ag", gc=True)

    analyzer = Vault(tmp_path / "vault", device="analyzer")

    # Build reference expectation from vault.sources + vault.generation.
    def _expected(dev: str | None) -> list[ScannedSource]:
        all_sources = list(analyzer.sources(device=dev))
        expected: list[ScannedSource] = []
        for harness in HARNESSES:
            primaries = [at for at in all_sources if re.fullmatch(rf"{harness.name}/[^/]+", at.source)]
            for at in primaries:
                gen = analyzer.generation(at)
                facts_src = f"{at.source}/facts.json"
                facts_gen = (
                    analyzer.generation(Address(at.device, facts_src))
                    if any(s.device == at.device and s.source == facts_src for s in all_sources)
                    else None
                )
                side_prefix = f"{at.source}/side/"
                side_gens = tuple(
                    (s.source[len(side_prefix) :], analyzer.generation(s))
                    for s in sorted(
                        (s for s in all_sources if s.device == at.device and s.source.startswith(side_prefix)),
                        key=lambda s: s.source[len(side_prefix) :],
                    )
                )
                cut = any(there.erased for there in (gen, *(side for _, side in side_gens)))  # and not for its facts
                expected.append(ScannedSource(harness, at, gen, facts_gen, side_gens, cut=cut))
        return expected

    for dev in (None, "laptop", "bench", "missing-dev"):
        got = [*scan_vault_sources(analyzer, harnesses=HARNESSES, device=dev)]
        assert [replace(s, damage=None, said={}) for s in got] == _expected(dev)

    # Verify missing facts.json yields facts_generation=None, and what is said of the wrong shape and unknown harness.
    all_got = [*scan_vault_sources(analyzer)]
    no_facts_item = next(s for s in all_got if s.address.source == "claude_code/no-facts")
    assert no_facts_item.facts_generation is None
    (wrong,) = [s for s in all_got if s.damage is not None]
    assert (wrong.address.source, getattr(wrong.damage, "code", None)) == ("claude_code/wrong-shape", "shape-mismatch")
    *known, unknown = scan_vault_sources(analyzer, also_unknown=True)
    assert [s.address for s in known] == [s.address for s in all_got]
    assert unknown.address.source == "unrecognized_harness/ignored"
    assert unknown.harness == UnknownFormat("unrecognized_harness")

    # Verify reconstruct_bundle(..., generation=item.generation) matches default reconstruct_bundle bit-for-bit.
    for item in all_got:
        if item.address.source in (captured["antigravity_cli"].source, wrong.address.source):
            continue
        assert isinstance(item.harness, Harness)
        env_default = reconstruct_bundle(analyzer, item.harness, item.address)
        env_reused = reconstruct_bundle(analyzer, item.harness, item.address, generation=item.generation)
        assert env_reused.generation == env_default.generation
        assert env_reused.host_facts == env_default.host_facts
        assert env_reused.erased_lines == env_default.erased_lines
        assert env_reused.erased_side_roles == env_default.erased_side_roles
        assert assemble(env_reused.bundle).conversations == assemble(env_default.bundle).conversations

    # Mismatched generation address raises ValueError cleanly.
    with pytest.raises(ValueError, match="does not match"):
        reconstruct_bundle(
            analyzer,
            claude_code.HARNESS,
            no_facts_item.address,
            generation=all_got[0].generation,
        )
