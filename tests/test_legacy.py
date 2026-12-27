"""Comprehensive unit and differential tests for the read-only v16 legacy decoder."""

from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import json
import os
import random
import sqlite3
import stat
import subprocess
import sys
import tempfile
import tracemalloc
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest
from ftsvec import EmbedderUnavailable, VectorStore, doc_vectors
from ftsvec import Index as SearchIndex
from harnesslog import Bundle, SessionKey, assemble
from harnesslog.decoders import aider as aider_h
from harnesslog.decoders import claude_code as claude_h
from harnesslog.decoders import codex_cli as codex_h
from harnesslog.decoders import copilot_cli as copilot_h
from harnesslog.decoders import pi_agent as pi_h
from harnesslog.tree import (
    ContentBlock,
    HarnessInfo,
    Lineage,
    SessionModelUsage,
    Usage,
)
from hypothesis import event, example, given, settings
from hypothesis import strategies as st
from verify.helpers import EmbeddingServer, build_rich_v16_db

from siftd.annotations import parse_utc_instant
from siftd.ids import canonical_sid, session_id, session_ref
from siftd.index import RebuildResult, open_index_ro, rebuild_index, update_index
from siftd.index.embedder import EmbedderSettings, FastEmbedder, Making, RemoteEmbedder
from siftd.index.query import get_index_state
from siftd.legacy import LegacySession, LegacyTag, LegacyWatermark, read_legacy_db, read_legacy_watermark
from siftd.legacy import reader as legacy_reader
from siftd.legacy.reader import DERIVATIVE_TAG, open_legacy_ro
from siftd.legacy.rows import RowsError, join_names, open_old_database, read_rows
from siftd.legacy.snapshot import LegacyCopyError, copy_legacy

FIXTURES = Path(__file__).parent / "fixtures"
V16_SCHEMA = FIXTURES / "schemas" / "v16.sql"
LEGACY_ORACLE_SRC = Path("/home/kaygee/code/siftd/src")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _create_v16_db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode = DELETE")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(V16_SCHEMA.read_text(encoding="utf-8"))
    conn.commit()
    return conn


def _insert_blob(conn: sqlite3.Connection, content: str, created_at: str = "2025-01-01T00:00:00Z") -> str:
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    conn.execute(
        "INSERT OR IGNORE INTO content_blobs (hash, content, ref_count, created_at) VALUES (?, ?, 1, ?)",
        (digest, content, created_at),
    )
    return digest


def _seed_basic_v16(path: Path) -> Path:
    conn = _create_v16_db(path)
    try:
        conn.execute(
            "INSERT INTO harnesses (id, name, version, display_name, source, log_format) "
            "VALUES ('01H00000000000000000000001', 'claude_code', '2.0', 'Claude Code', 'anthropic', 'jsonl')"
        )
        conn.execute(
            "INSERT INTO workspaces (id, path, git_remote, discovered_at) "
            "VALUES ('01W00000000000000000000001', '/home/dev/proj', 'git@github.com:org/proj.git', "
            "'2025-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO models (id, raw_name, name, creator) "
            "VALUES ('01M00000000000000000000001', 'claude-sonnet-4-5-20250929', 'claude-sonnet-4-5', 'anthropic')"
        )
        conn.execute(
            "INSERT INTO providers (id, name, display_name) "
            "VALUES ('01P00000000000000000000001', 'anthropic', 'Anthropic')"
        )
        conn.execute(
            "INSERT INTO tools (id, name, category) VALUES ('01T00000000000000000000001', 'shell.execute', 'shell')"
        )
        conn.execute(
            "INSERT INTO conversations (id, external_id, harness_id, workspace_id, branch, started_at, ended_at) "
            "VALUES ('01C00000000000000000000001', 'claude_code::sess-1', '01H00000000000000000000001', "
            "'01W00000000000000000000001', 'main', '2025-01-01T10:00:00Z', '2025-01-01T10:05:00Z')"
        )
        conn.execute(
            "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
            "VALUES ('01E00000000000000000000001', 'prompt', '01C00000000000000000000001', NULL, 'p-1', "
            "'2025-01-01T10:00:00Z', 0)"
        )
        conn.execute(
            "INSERT INTO event_content (id, event_id, block_index, block_type, content) "
            "VALUES ('01B00000000000000000000001', '01E00000000000000000000001', 0, 'text', ?)",
            (json.dumps({"text": "run git status"}),),
        )
        conn.execute(
            "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
            "VALUES ('01E00000000000000000000002', 'response', '01C00000000000000000000001', "
            "'01E00000000000000000000001', 'r-1', '2025-01-01T10:00:02Z', 1)"
        )
        conn.execute(
            "INSERT INTO event_response (event_id, model_id, provider_id, input_tokens, output_tokens) "
            "VALUES ('01E00000000000000000000002', '01M00000000000000000000001', '01P00000000000000000000001', 120, 45)"
        )
        conn.execute(
            "INSERT INTO event_content (id, event_id, block_index, block_type, content) "
            "VALUES ('01B00000000000000000000002', '01E00000000000000000000002', 0, 'text', ?)",
            (json.dumps({"text": "Checking git status."}),),
        )
        blob = _insert_blob(conn, json.dumps({"stdout": "On branch main"}))
        conn.execute(
            "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
            "VALUES ('01E00000000000000000000003', 'tool_call', '01C00000000000000000000001', "
            "'01E00000000000000000000002', 'tc-1', '2025-01-01T10:00:03Z', 2)"
        )
        conn.execute(
            "INSERT INTO event_tool_call (event_id, tool_id, input, result_hash, status) "
            "VALUES ('01E00000000000000000000003', '01T00000000000000000000001', ?, ?, 'success')",
            (json.dumps({"command": "git status"}), blob),
        )
        conn.commit()
    finally:
        conn.close()
    return path


class TestReadOnlyEnforcement:
    def test_open_legacy_ro_rejects_all_mutations(self, tmp_path: Path) -> None:
        db = _seed_basic_v16(tmp_path / "siftd.db")
        conn = open_legacy_ro(db)
        try:
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("DELETE FROM conversations")
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE should_fail (x INT)")
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("UPDATE conversations SET branch = 'hacked'")
        finally:
            conn.close()

    def test_read_legacy_db_never_mutates_file_or_creates_wal_shm(self, tmp_path: Path) -> None:
        db = _seed_basic_v16(tmp_path / "siftd.db")
        before_hash = _sha256(db)
        before_mtime = db.stat().st_mtime_ns
        before_files = sorted(p.name for p in tmp_path.iterdir())

        sessions = list(read_legacy_db(db))
        assert len(sessions) == 1
        assert _sha256(db) == before_hash
        assert db.stat().st_mtime_ns == before_mtime
        assert sorted(p.name for p in tmp_path.iterdir()) == before_files
        assert not Path(f"{db}-wal").exists()
        assert not Path(f"{db}-shm").exists()
        assert not Path(f"{db}-journal").exists()

    def test_read_legacy_db_succeeds_on_readonly_file_and_directory(self, tmp_path: Path) -> None:
        ro_dir = tmp_path / "ro_archive"
        ro_dir.mkdir()
        db = _seed_basic_v16(ro_dir / "siftd.db")
        db.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        ro_dir.chmod(stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP)
        try:
            sessions = list(read_legacy_db(db))
            assert len(sessions) == 1
            assert sessions[0].legacy_id == "01C00000000000000000000001"
            wm = read_legacy_watermark(db)
            assert wm is not None and wm.status == "ok" and wm.has_sequence is True
        finally:
            ro_dir.chmod(stat.S_IRWXU)
            db.chmod(stat.S_IRUSR | stat.S_IWUSR)

    def test_read_legacy_db_handles_special_uri_characters_in_path(self, tmp_path: Path) -> None:
        weird_dir = tmp_path / "dir #1?20% space"
        weird_dir.mkdir()
        db = _seed_basic_v16(weird_dir / "siftd#v16?ro.db")
        sessions = list(read_legacy_db(db))
        assert len(sessions) == 1
        assert sessions[0].harness == "claude_code"

        link = tmp_path / "symlink_siftd.db"
        link.symlink_to(db)
        assert [s.legacy_id for s in read_legacy_db(link)] == ["01C00000000000000000000001"]


class TestMissingAndEmptyDBs:
    def test_missing_file_and_directory_yield_nothing(self, tmp_path: Path) -> None:
        assert list(read_legacy_db(tmp_path / "does_not_exist.db")) == []
        assert list(read_legacy_db(tmp_path)) == []
        assert read_legacy_watermark(None) is None
        assert read_legacy_watermark(tmp_path / "does_not_exist.db") is None
        assert read_legacy_watermark(tmp_path) is None

    def test_zero_byte_and_unrelated_sqlite_db_yield_nothing(self, tmp_path: Path) -> None:
        empty_file = tmp_path / "empty.db"
        empty_file.touch()
        assert list(read_legacy_db(empty_file)) == []
        assert read_legacy_watermark(empty_file) == LegacyWatermark(status="non_legacy")

        stub = tmp_path / "stub.db"
        stub.write_bytes(b"stub")
        assert read_legacy_watermark(stub) == LegacyWatermark(status="unreadable")

        unrelated = tmp_path / "other.db"
        conn = sqlite3.connect(str(unrelated))
        conn.execute("CREATE TABLE notes (id INT, body TEXT)")
        conn.commit()
        conn.close()
        assert list(read_legacy_db(unrelated)) == []
        wm_other = read_legacy_watermark(unrelated)
        assert wm_other is not None and wm_other.status == "non_legacy" and wm_other.schema_version > 0

    def test_empty_v16_schema_yields_nothing(self, tmp_path: Path) -> None:
        db = tmp_path / "empty_v16.db"
        _create_v16_db(db).close()
        assert list(read_legacy_db(db)) == []

    def test_minimal_pre_v13_schema_without_optional_tables_or_sequence_column(self, tmp_path: Path) -> None:
        db = tmp_path / "minimal_pre_v13.db"
        conn = sqlite3.connect(str(db))
        conn.executescript(
            """
            CREATE TABLE harnesses (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, source TEXT, log_format TEXT, display_name TEXT
            );
            CREATE TABLE conversations (
                id TEXT PRIMARY KEY, external_id TEXT NOT NULL, harness_id TEXT NOT NULL,
                workspace_id TEXT, branch TEXT, started_at TEXT NOT NULL, ended_at TEXT
            );
            CREATE TABLE events (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, conversation_id TEXT NOT NULL,
                parent_id TEXT, external_id TEXT, timestamp TEXT NOT NULL
            );
            INSERT INTO harnesses VALUES ('h1', 'legacy_tool', 'other', NULL, NULL);
            INSERT INTO conversations VALUES ('01C1', 'legacy::1', 'h1', NULL, NULL, '2024-01-01T00:00:00Z', NULL);
            INSERT INTO events VALUES
                ('01P2', 'prompt', '01C1', NULL, 'p2', '2024-01-01T00:00:02Z'),
                ('01P1', 'prompt', '01C1', NULL, 'p1', '2024-01-01T00:00:01Z'),
                ('01R1', 'response', '01C1', '01P1', 'r1', '2024-01-01T00:00:01Z');
            """
        )
        conn.commit()
        conn.close()

        [session] = list(read_legacy_db(db))
        assert [p.external_id for p in session.conversation.prompts] == ["p1", "p2"]
        assert [p.sequence for p in session.conversation.prompts] == [None, None]
        assert session.conversation.prompts[0].responses[0].external_id == "r1"
        assert session.event_legacy_ids == {("prompt", 0): "01P1", ("response", 0): "01R1", ("prompt", 1): "01P2"}


class TestEventOrdering:
    def test_pre_v13_null_sequence_falls_back_to_timestamp_then_id(self, tmp_path: Path) -> None:
        db = tmp_path / "pre_v13_null_seq.db"
        conn = _create_v16_db(db)
        try:
            conn.execute("INSERT INTO harnesses (id, name, source) VALUES ('h1', 'aider', 'multi')")
            conn.execute("INSERT INTO tools (id, name) VALUES ('t1', 'shell.execute')")
            conn.execute(
                "INSERT INTO conversations (id, external_id, harness_id, started_at) "
                "VALUES ('01C1', 'aider::chat-1', 'h1', '2024-03-01T10:00:00Z')"
            )
            # Insert out of order intentionally; all sequences NULL.
            # Prompts: p_late (10:00:02), p_tie_b (10:00:01, id=01P_B), p_tie_a (10:00:01, id=01P_A)
            conn.executemany(
                "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
                "VALUES (?, ?, '01C1', ?, ?, ?, NULL)",
                [
                    ("01P_LATE", "prompt", None, "p_late", "2024-03-01T10:00:02Z"),
                    ("01P_B", "prompt", None, "p_tie_b", "2024-03-01T10:00:01Z"),
                    ("01P_A", "prompt", None, "p_tie_a", "2024-03-01T10:00:01Z"),
                    # Preamble responses with tied timestamp -> id order (01PRE_1 before 01PRE_2)
                    ("01PRE_2", "response", None, "pre_2", "2024-03-01T09:59:00Z"),
                    ("01PRE_1", "response", None, "pre_1", "2024-03-01T09:59:00Z"),
                    # Responses under 01P_A: tied timestamp -> id order (01R_1 before 01R_2)
                    ("01R_2", "response", "01P_A", "r_2", "2024-03-01T10:00:01Z"),
                    ("01R_1", "response", "01P_A", "r_1", "2024-03-01T10:00:01Z"),
                    # Response under 01P_B with earlier timestamp than 01P_A's responses — parent_id decides turn!
                    ("01R_B", "response", "01P_B", "r_b", "2024-03-01T10:00:00Z"),
                    # Tool calls under 01R_1 with tied timestamp -> id order (01TC_1 before 01TC_2)
                    ("01TC_2", "tool_call", "01R_1", "tc_2", "2024-03-01T10:00:01Z"),
                    ("01TC_1", "tool_call", "01R_1", "tc_1", "2024-03-01T10:00:01Z"),
                ],
            )
            for rid in ("01PRE_1", "01PRE_2", "01R_1", "01R_2", "01R_B"):
                conn.execute("INSERT INTO event_response (event_id) VALUES (?)", (rid,))
            for tid in ("01TC_1", "01TC_2"):
                conn.execute(
                    "INSERT INTO event_tool_call (event_id, tool_id, input, status) VALUES (?, 't1', '{}', 'success')",
                    (tid,),
                )
            conn.commit()
        finally:
            conn.close()

        [session] = list(read_legacy_db(db))
        conv = session.conversation
        assert [r.external_id for r in conv.preamble] == ["pre_1", "pre_2"]
        assert [p.external_id for p in conv.prompts] == ["p_tie_a", "p_tie_b", "p_late"]
        assert [r.external_id for r in conv.prompts[0].responses] == ["r_1", "r_2"]
        assert [tc.external_id for tc in conv.prompts[0].responses[0].tool_calls] == ["tc_1", "tc_2"]
        assert [r.external_id for r in conv.prompts[1].responses] == ["r_b"]
        assert conv.prompts[2].responses == []
        assert all(p.sequence is None for p in conv.prompts)

    def test_sequence_overrides_timestamp_and_mixed_conversations(self, tmp_path: Path) -> None:
        db = tmp_path / "sequenced.db"
        conn = _create_v16_db(db)
        try:
            conn.execute("INSERT INTO harnesses (id, name, source) VALUES ('h1', 'claude_code', 'anthropic')")
            conn.execute(
                "INSERT INTO conversations (id, external_id, harness_id, started_at) VALUES "
                "('01C_SEQ', 'claude_code::seq', 'h1', '2025-01-01T00:00:00Z'), "
                "('01C_NULL', 'claude_code::null', 'h1', '2025-01-02T00:00:00Z')"
            )
            # Reversed sequence vs timestamp/id: sequence MUST win
            conn.executemany(
                "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
                "VALUES (?, 'prompt', '01C_SEQ', NULL, ?, ?, ?)",
                [
                    ("01PA", "p_first_ts", "2025-01-01T00:00:01Z", 30),
                    ("01PB", "p_mid_ts", "2025-01-01T00:00:02Z", 10),
                    ("01PC", "p_last_ts", "2025-01-01T00:00:03Z", 20),
                ],
            )
            # Mixed NULL + int sequence within one conversation: NULL sorts first (SQLite ORDER BY sequence)
            conn.executemany(
                "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
                "VALUES (?, 'prompt', '01C_NULL', NULL, ?, ?, ?)",
                [
                    ("01P_NUM", "p_num", "2025-01-02T00:00:01Z", 0),
                    ("01P_NULL", "p_null", "2025-01-02T00:00:09Z", None),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        sessions = {s.legacy_id: s for s in read_legacy_db(db)}
        assert [p.external_id for p in sessions["01C_SEQ"].conversation.prompts] == [
            "p_mid_ts",
            "p_last_ts",
            "p_first_ts",
        ]
        assert [p.sequence for p in sessions["01C_SEQ"].conversation.prompts] == [10, 20, 30]
        assert [p.external_id for p in sessions["01C_NULL"].conversation.prompts] == ["p_null", "p_num"]

    def test_promptless_and_orphan_tool_calls_preserved_in_preamble(self, tmp_path: Path) -> None:
        db = tmp_path / "preamble.db"
        conn = _create_v16_db(db)
        try:
            conn.execute("INSERT INTO harnesses (id, name, source) VALUES ('h1', 'claude_code', 'anthropic')")
            conn.execute("INSERT INTO tools (id, name) VALUES ('t1', 'file.read')")
            conn.execute(
                "INSERT INTO conversations (id, external_id, harness_id, started_at) VALUES "
                "('01C_PRE', 'claude_code::promptless', 'h1', '2025-01-01T00:00:00Z'), "
                "('01C_ORPHAN', 'claude_code::orphan-tc', 'h1', '2025-01-02T00:00:00Z')"
            )
            conn.executemany(
                "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    ("01R1", "response", "01C_PRE", None, "r-pre-1", "2025-01-01T00:00:01Z", 0),
                    ("01R2", "response", "01C_PRE", None, "r-pre-2", "2025-01-01T00:00:02Z", 1),
                    ("01TC_ORPHAN", "tool_call", "01C_ORPHAN", None, "tc-orphan", "2025-01-02T00:00:05Z", 0),
                ],
            )
            conn.execute("INSERT INTO event_response (event_id) VALUES ('01R1'), ('01R2')")
            conn.execute(
                "INSERT INTO event_tool_call (event_id, tool_id, input, status) "
                "VALUES ('01TC_ORPHAN', 't1', '{\"path\": \"a.py\"}', 'success')"
            )
            conn.commit()
        finally:
            conn.close()

        sessions = {s.legacy_id: s for s in read_legacy_db(db)}
        pre = sessions["01C_PRE"]
        assert pre.conversation.prompts == []
        assert [r.external_id for r in pre.conversation.preamble] == ["r-pre-1", "r-pre-2"]
        assert pre.conversation.turn_count == 1
        assert pre.event_legacy_ids == {("response", 0): "01R1", ("response", 1): "01R2"}

        orphan = sessions["01C_ORPHAN"]
        assert orphan.conversation.prompts == []
        assert len(orphan.conversation.preamble) == 1
        assert orphan.conversation.preamble[0].tool_calls[0].tool_name == "file.read"
        # Synthesized container response has no legacy_id, but the real orphan tool_call does
        assert orphan.event_legacy_ids == {("tool_call", 0): "01TC_ORPHAN"}


class TestRetiredAndWebHarnesses:
    def test_gemini_cli_fixture_decoded_with_thoughts_and_tools(self, tmp_path: Path) -> None:
        fixture = json.loads((FIXTURES / "gemini_cli_minimal.json").read_text(encoding="utf-8"))
        user_msg, model_msg = fixture["messages"]
        tc = model_msg["toolCalls"][0]
        thought = model_msg["thoughts"][0]

        db = tmp_path / "gemini.db"
        conn = _create_v16_db(db)
        try:
            conn.execute(
                "INSERT INTO harnesses (id, name, version, display_name, source, log_format) "
                "VALUES ('h_gem', 'gemini_cli', '0.1', 'Gemini CLI', 'google', 'json')"
            )
            conn.execute(
                "INSERT INTO models (id, raw_name, name, creator) VALUES ('m_gem', ?, ?, 'google')",
                (model_msg["model"], model_msg["model"]),
            )
            conn.execute("INSERT INTO providers (id, name) VALUES ('p_google', 'google')")
            conn.execute("INSERT INTO tools (id, name) VALUES ('t_list', ?)", (tc["name"],))
            conn.execute(
                "INSERT INTO conversations (id, external_id, harness_id, started_at, ended_at) "
                "VALUES ('01CGEMINI00000000000000001', ?, 'h_gem', ?, ?)",
                (f"gemini_cli::{fixture['sessionId']}", fixture["startTime"], fixture["lastUpdated"]),
            )
            conn.execute(
                "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
                "VALUES ('01EGEM00000000000000000001', 'prompt', '01CGEMINI00000000000000001', NULL, ?, ?, 0)",
                (user_msg["id"], user_msg["timestamp"]),
            )
            conn.execute(
                "INSERT INTO event_content (id, event_id, block_index, block_type, content) "
                "VALUES ('01BG1', '01EGEM00000000000000000001', 0, 'text', ?)",
                (json.dumps({"text": user_msg["content"]}),),
            )
            conn.execute(
                "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
                "VALUES ('01EGEM00000000000000000002', 'response', '01CGEMINI00000000000000001', "
                "'01EGEM00000000000000000001', ?, ?, 1)",
                (model_msg["id"], model_msg["timestamp"]),
            )
            conn.execute(
                "INSERT INTO event_response (event_id, model_id, provider_id, input_tokens, output_tokens) "
                "VALUES ('01EGEM00000000000000000002', 'm_gem', 'p_google', ?, ?)",
                (model_msg["tokens"]["input"], model_msg["tokens"]["output"]),
            )
            conn.execute(
                "INSERT INTO event_content (id, event_id, block_index, block_type, content) VALUES "
                "('01BG2', '01EGEM00000000000000000002', 0, 'thinking', ?), "
                "('01BG3', '01EGEM00000000000000000002', 1, 'text', ?)",
                (json.dumps(thought), json.dumps({"text": model_msg["content"]})),
            )
            blob = _insert_blob(conn, json.dumps({"response": tc["result"]}))
            conn.execute(
                "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
                "VALUES ('01EGEM00000000000000000003', 'tool_call', '01CGEMINI00000000000000001', "
                "'01EGEM00000000000000000002', ?, ?, 2)",
                (tc["id"], tc["timestamp"]),
            )
            conn.execute(
                "INSERT INTO event_tool_call (event_id, tool_id, input, result_hash, status) "
                "VALUES ('01EGEM00000000000000000003', 't_list', ?, ?, ?)",
                (json.dumps(tc["args"]), blob, tc["status"]),
            )
            conn.commit()
        finally:
            conn.close()

        [session] = list(read_legacy_db(db))
        assert session.harness == "gemini_cli"
        assert session.harness_source == "google"
        conv = session.conversation
        assert conv.harness == HarnessInfo("gemini_cli", "google", "json", "Gemini CLI")
        assert conv.external_id == "gemini_cli::gemini-session-1"
        assert conv.started_at == "2024-01-15T10:00:00Z"
        assert conv.ended_at == "2024-01-15T10:00:05Z"
        assert len(conv.prompts) == 1
        resp = conv.prompts[0].responses[0]
        assert resp.model == "gemini-2.0-flash"
        assert resp.provider == "google"
        assert resp.usage == Usage(50, 30)
        assert resp.content == [
            ContentBlock("thinking", thought),
            ContentBlock("text", {"text": "I'll list the files for you."}),
        ]
        assert len(resp.tool_calls) == 1
        assert resp.tool_calls[0].tool_name == "list_files"
        assert resp.tool_calls[0].input == {"path": "."}
        assert resp.tool_calls[0].result == {"response": tc["result"]}
        assert resp.tool_calls[0].status == "success"

    def test_web_harness_with_null_optional_fields(self, tmp_path: Path) -> None:
        db = tmp_path / "web.db"
        conn = _create_v16_db(db)
        try:
            conn.execute(
                "INSERT INTO harnesses (id, name, source, log_format, display_name) "
                "VALUES ('h_web', 'chatgpt_web', 'openai', NULL, NULL)"
            )
            conn.execute(
                "INSERT INTO conversations (id, external_id, harness_id, started_at) "
                "VALUES ('01CWEB1', 'chatgpt_web::conv-9', 'h_web', '2024-06-01T00:00:00Z')"
            )
            conn.commit()
        finally:
            conn.close()

        [session] = list(read_legacy_db(db))
        assert session.conversation.harness == HarnessInfo("chatgpt_web", "openai", None, None)


class TestLegacyMetadata:
    def test_owners_links_model_usage_attributes_and_malformed_json(self, tmp_path: Path) -> None:
        db = tmp_path / "metadata.db"
        conn = _create_v16_db(db)
        try:
            conn.execute(
                "INSERT INTO harnesses (id, name, source, log_format, display_name) "
                "VALUES ('h1', 'claude_code', 'anthropic', 'jsonl', 'Claude Code')"
            )
            conn.execute(
                "INSERT INTO workspaces (id, path, git_remote, discovered_at) "
                "VALUES ('w1', '/work/repo', 'https://github.com/org/repo', '2025-01-01T00:00:00Z')"
            )
            conn.execute(
                "INSERT INTO models (id, raw_name, name, creator) VALUES "
                "('m1', 'claude-opus-4-5-20251101', 'claude-opus-4-5', 'anthropic'), "
                "('m2', 'claude-haiku-4-5-20251001', 'claude-haiku-4-5', 'anthropic')"
            )
            conn.execute(
                "INSERT INTO conversations (id, external_id, harness_id, workspace_id, branch, started_at, "
                "ended_at) VALUES "
                "('01C_PARENT', 'claude_code::root-1', 'h1', 'w1', '', '2025-01-01T00:00:00Z', NULL), "
                "('01C_CHILD', 'claude_code::root-1::agent::a1', 'h1', 'w1', 'feat/x', '2025-01-01T00:01:00Z', "
                "'2025-01-01T00:02:00Z'), "
                "('01C_FALLBACK', 'claude_code::root-1::agent::a2', 'h1', NULL, NULL, '2025-01-01T00:03:00Z', NULL), "
                "('01C_FORKONLY', 'claude_code::root-1::agent::a3', 'h1', NULL, NULL, '2025-01-01T00:04:00Z', NULL)"
            )
            conn.execute(
                "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES "
                "('01C_PARENT', 'alice', '2025-01-01T00:00:00Z'), "
                "('01C_CHILD', 'bob', '2025-01-01T00:01:00Z')"
            )
            # Forked subagent: insert fork before subagent to prove containment sorts first
            conn.execute(
                "INSERT INTO conversation_links (conversation_id, kind, parent_external_id, anchor) VALUES "
                "('01C_CHILD', 'fork', 'claude_code::dangling-origin', 'rec-9'), "
                "('01C_CHILD', 'subagent', 'claude_code::root-1', NULL), "
                "('01C_FORKONLY', 'fork', 'claude_code::other-root', 'rec-1')"
            )
            # Session-level model usage with mixed None and 0 values
            conn.execute(
                "INSERT INTO conversation_model_usage VALUES "
                "('01C_PARENT', 'm1', NULL, 0, 120000, NULL), "
                "('01C_PARENT', 'm2', 500, 250, 100, 50)"
            )
            # Conversation attributes including scope precedence (NULL user scope beats analyzer)
            conn.execute(
                "INSERT INTO attributes (id, target_kind, target_id, key, value, scope) VALUES "
                "('a1', 'conversation', '01C_CHILD', 'subagent_type', 'Explore', 'analyzer'), "
                "('a2', 'conversation', '01C_CHILD', 'agent_description', 'Scan repo', 'analyzer'), "
                "('a3', 'conversation', '01C_CHILD', 'title', 'Derived title', 'analyzer'), "
                "('a4', 'conversation', '01C_CHILD', 'title', 'User title', NULL)"
            )
            # Response + tool_call attributes and resilient JSON parsing on malformed/non-object content
            conn.execute(
                "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) VALUES "
                "('01P1', 'prompt', '01C_CHILD', NULL, 'p1', '2025-01-01T00:01:00Z', 0), "
                "('01R1', 'response', '01C_CHILD', '01P1', 'r1', '2025-01-01T00:01:01Z', 1), "
                "('01TC1', 'tool_call', '01C_CHILD', '01R1', 'tc1', '', 2)"
            )
            conn.execute(
                "INSERT INTO event_response (event_id, model_id, input_tokens, output_tokens) "
                "VALUES ('01R1', 'm1', 0, NULL)"
            )
            conn.execute(
                "INSERT INTO event_content (id, event_id, block_index, block_type, content) VALUES "
                "('b1', '01P1', 0, 'text', 'not-json plain text'), "
                "('b2', '01R1', 0, 'thinking', '\"bare json string\"'), "
                "('b3', '01R1', 1, 'custom', '[1, 2, 3]')"
            )
            blob = _insert_blob(conn, "plain blob result")
            conn.execute(
                "INSERT INTO event_tool_call (event_id, tool_id, input, result_hash, status) "
                "VALUES ('01TC1', NULL, 'bad-json', ?, NULL)",
                (blob,),
            )
            conn.execute(
                "INSERT INTO attributes (id, target_kind, target_id, key, value, scope) VALUES "
                "('ar1', 'response', '01R1', 'cache_read_input_tokens', '4096', 'provider'), "
                "('ar2', 'response', '01R1', 'cache_creation_ephemeral_5m_input_tokens', '512', 'provider'), "
                "('ar3', 'response', '01R1', 'usage.billed_model', 'claude-haiku-4-5-20251001', 'provider'), "
                "('at1', 'tool_call', '01TC1', 'completed_at', '2025-01-01T00:01:02Z', NULL), "
                "('at2', 'tool_call', '01TC1', 'call_occurrence', '2', NULL)"
            )
            conn.commit()
        finally:
            conn.close()

        by_id = {s.legacy_id: s for s in read_legacy_db(db)}

        parent = by_id["01C_PARENT"]
        assert parent.owners == ("alice",)
        assert parent.git_remote == "https://github.com/org/repo"
        assert parent.conversation.branch is None  # empty string normalized to None
        assert parent.conversation.session_usage == [
            SessionModelUsage("claude-haiku-4-5-20251001", 500, 250, 100, 50),
            SessionModelUsage("claude-opus-4-5-20251101", None, 0, 120000, None),
        ]

        child = by_id["01C_CHILD"]
        assert child.owners == ("bob",)
        assert child.conversation.branch == "feat/x"
        assert child.conversation.lineage == (
            Lineage("subagent", "claude_code::root-1", None),
            Lineage("fork", "claude_code::dangling-origin", "rec-9"),
        )
        assert child.conversation.attributes == {
            "subagent_type": "Explore",
            "agent_description": "Scan repo",
            "title": "User title",
        }
        prompt = child.conversation.prompts[0]
        assert prompt.content == [ContentBlock("text", {"text": "not-json plain text"})]
        resp = prompt.responses[0]
        assert resp.usage == Usage(0, None)
        assert resp.content == [
            ContentBlock("thinking", {"thinking": "bare json string"}),
            ContentBlock("custom", {"value": [1, 2, 3]}),
        ]
        assert resp.attributes == {
            "cache_read_input_tokens": "4096",
            "cache_creation_ephemeral_5m_input_tokens": "512",
            "usage.billed_model": "claude-haiku-4-5-20251001",
        }
        tc = resp.tool_calls[0]
        assert tc.tool_name == "unknown"
        assert tc.status == "pending"
        assert tc.timestamp is None
        assert tc.input == {"raw": "bad-json"}
        assert tc.result == {"raw": "plain blob result"}
        assert tc.attributes == {"completed_at": "2025-01-01T00:01:02Z", "call_occurrence": "2"}

        # Fallback ::agent:: only applies when conversation has NO conversation_links rows
        fallback = by_id["01C_FALLBACK"]
        assert fallback.owners == ()
        assert fallback.conversation.lineage == (Lineage("subagent", "claude_code::root-1", None),)

        # Authoritative conversation_links row suppresses ::agent:: fallback (exact subagent_parent_sql rule)
        fork_only = by_id["01C_FORKONLY"]
        assert fork_only.conversation.lineage == (Lineage("fork", "claude_code::other-root", "rec-1"),)

    def test_multi_owner_dedup_and_out_of_order_block_index(self, tmp_path: Path) -> None:
        db = tmp_path / "multi_owner_blocks.db"
        conn = _create_v16_db(db)
        try:
            conn.execute("DROP TABLE conversation_owners")
            conn.execute("CREATE TABLE conversation_owners (conversation_id TEXT NOT NULL, user_id TEXT NOT NULL)")
            conn.execute("INSERT INTO harnesses (id, name, source) VALUES ('h1', 'claude_code', 'anthropic')")
            conn.execute(
                "INSERT INTO conversations (id, external_id, harness_id, started_at) "
                "VALUES ('01C1', 'claude_code::m1', 'h1', '2025-01-01T00:00:00Z')"
            )
            conn.executemany(
                "INSERT INTO conversation_owners VALUES ('01C1', ?)",
                [("zoe",), ("ada",), ("ada",)],
            )
            conn.execute(
                "INSERT INTO events (id, kind, conversation_id, external_id, timestamp, sequence) "
                "VALUES ('01P1', 'prompt', '01C1', 'p1', '2025-01-01T00:00:00Z', 0)"
            )
            # Insert block_index out of order (2, 0, 1)
            conn.executemany(
                (
                    "INSERT INTO event_content (id, event_id, block_index, block_type, content) VALUES (?, '01P1', ?, "
                    "'text', ?)"
                ),
                [
                    ("b2", 2, json.dumps({"text": "third"})),
                    ("b0", 0, json.dumps({"text": "first"})),
                    ("b1", 1, json.dumps({"text": "second"})),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        [session] = list(read_legacy_db(db))
        assert session.owners == ("ada", "zoe")
        assert [b.content["text"] for b in session.conversation.prompts[0].content] == ["first", "second", "third"]


class TestTagsAndLegacyIds:
    def test_user_vs_derived_tags_utc_z_and_non_conv_tags_excluded(self, tmp_path: Path) -> None:
        db = _seed_basic_v16(tmp_path / "tags.db")
        conn = sqlite3.connect(str(db))
        try:
            conn.executemany(
                "INSERT INTO tags (id, name, created_at) VALUES (?, ?, '2025-01-01T00:00:00Z')",
                [
                    ("t_deriv", DERIVATIVE_TAG),
                    ("t_work", "work"),
                    ("t_review", "review:high"),
                    ("t_shell", "shell:vcs"),
                    ("t_ws", "repo:core"),
                ],
            )
            conn.executemany(
                "INSERT INTO tag_assignments (id, target_kind, target_id, tag_id, applied_at) VALUES (?, ?, ?, ?, ?)",
                [
                    ("ta1", "conversation", "01C00000000000000000000001", "t_deriv", "2025-01-01T10:05:00+00:00"),
                    ("ta2", "conversation", "01C00000000000000000000001", "t_work", "2025-01-01T05:00:00-05:00"),
                    (
                        "ta3",
                        "conversation",
                        "01C00000000000000000000001",
                        "t_review",
                        "2025-01-01T10:06:00.250000+00:00",
                    ),
                    # Non-conversation tags must NOT leak into session user_tags or derived_tags
                    ("ta4", "tool_call", "01E00000000000000000000003", "t_shell", "2025-01-01T10:00:03+00:00"),
                    ("ta5", "workspace", "01W00000000000000000000001", "t_ws", "2025-01-01T10:00:00+00:00"),
                    ("ta6", "prompt", "01E00000000000000000000001", "t_work", "2025-01-01T10:00:00+00:00"),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        [session] = list(read_legacy_db(db))
        assert session.derived_tags == (DERIVATIVE_TAG,)
        assert session.user_tags == (
            LegacyTag("review:high", "2025-01-01T10:06:00.250000Z"),
            LegacyTag("work", "2025-01-01T10:00:00.000000Z"),
        )
        for tag in session.user_tags:
            assert tag.applied_at.endswith("Z")
            parse_utc_instant(tag.applied_at)

    def test_applied_at_normalization_edge_cases(self, tmp_path: Path) -> None:
        db = _seed_basic_v16(tmp_path / "tag_ts.db")
        conn = sqlite3.connect(str(db))
        try:
            conn.executemany(
                "INSERT INTO tags (id, name, created_at) VALUES (?, ?, '2025-01-01T00:00:00Z')",
                [("t1", "naive"), ("t2", "lowerz"), ("t3", "rawbad")],
            )
            conn.executemany(
                (
                    "INSERT INTO tag_assignments (id, target_kind, target_id, tag_id, applied_at) VALUES (?, "
                    "'conversation', '01C00000000000000000000001', ?, ?)"
                ),
                [
                    ("a1", "t1", "2025-01-01T10:00:00"),
                    ("a2", "t2", "2025-01-01T10:00:01z"),
                    ("a3", "t3", "not-a-timestamp"),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        [session] = list(read_legacy_db(db))
        by_name = {t.name: t.applied_at for t in session.user_tags}
        assert by_name == {
            "lowerz": "2025-01-01T10:00:01.000000Z",
            "naive": "2025-01-01T10:00:00.000000Z",
            "rawbad": "not-a-timestamp",
        }

    def test_tree_walk_event_legacy_ids_and_claude_subagent_canonical_sid(self, tmp_path: Path) -> None:
        db = tmp_path / "ulids.db"
        conn = _create_v16_db(db)
        try:
            conn.execute("INSERT INTO harnesses (id, name, source) VALUES ('h1', 'claude_code', 'anthropic')")
            conn.execute("INSERT INTO tools (id, name) VALUES ('t1', 'file.read')")
            conn.execute(
                "INSERT INTO conversations (id, external_id, harness_id, started_at) VALUES "
                "('01HZXLEGACYCONV00000000001', 'claude_code::sess-9::agent::agent-a', 'h1', '2025-02-01T00:00:00Z')"
            )
            conn.executemany(
                "INSERT INTO events (id, kind, conversation_id, parent_id, external_id, timestamp, sequence) "
                "VALUES (?, ?, '01HZXLEGACYCONV00000000001', ?, ?, ?, ?)",
                [
                    ("01EV_PRE_R0", "response", None, "pre-r0", "2025-02-01T00:00:00Z", 0),
                    ("01EV_PRE_TC0", "tool_call", "01EV_PRE_R0", "pre-tc0", "2025-02-01T00:00:01Z", 1),
                    ("01EV_P0", "prompt", None, "p0", "2025-02-01T00:00:02Z", 2),
                    ("01EV_R1", "response", "01EV_P0", "r1", "2025-02-01T00:00:03Z", 3),
                    ("01EV_TC1", "tool_call", "01EV_R1", "tc1", "2025-02-01T00:00:04Z", 4),
                    ("01EV_P1", "prompt", None, "p1", "2025-02-01T00:00:05Z", 5),
                    # Interleaved sequence: R2 belongs to P0 even though sequence > P1
                    ("01EV_R2", "response", "01EV_P0", "r2", "2025-02-01T00:00:06Z", 6),
                    ("01EV_R3", "response", "01EV_P1", "r3", "2025-02-01T00:00:07Z", 7),
                    ("01EV_TC2", "tool_call", "01EV_R3", "tc2", "2025-02-01T00:00:08Z", 8),
                ],
            )
            for rid in ("01EV_PRE_R0", "01EV_R1", "01EV_R2", "01EV_R3"):
                conn.execute("INSERT INTO event_response (event_id) VALUES (?)", (rid,))
            for tid in ("01EV_PRE_TC0", "01EV_TC1", "01EV_TC2"):
                conn.execute(
                    "INSERT INTO event_tool_call (event_id, tool_id, input, status) VALUES (?, 't1', '{}', 'success')",
                    (tid,),
                )
            conn.commit()
        finally:
            conn.close()

        [session] = list(read_legacy_db(db))
        assert session.legacy_id == "01HZXLEGACYCONV00000000001"
        assert session.event_legacy_ids == {
            ("response", 0): "01EV_PRE_R0",
            ("tool_call", 0): "01EV_PRE_TC0",
            ("prompt", 0): "01EV_P0",
            ("response", 1): "01EV_R1",
            ("tool_call", 1): "01EV_TC1",
            ("response", 2): "01EV_R2",
            ("prompt", 1): "01EV_P1",
            ("response", 3): "01EV_R3",
            ("tool_call", 2): "01EV_TC2",
        }
        # Canonical sid alignment with harnesslog SessionKey
        sid_legacy = canonical_sid(session.harness, session.conversation.external_id)
        sid_vault = canonical_sid(
            "claude_code", "ignored", path_key=SessionKey("claude_code", "sess-9.agent-a", "sess-9")
        )
        assert sid_legacy == sid_vault == "sess-9.agent-a"
        assert session_id(session_ref("claude_code", sid_legacy)) == session_id(session_ref("claude_code", sid_vault))

    def test_streaming_across_multiple_batches(self, tmp_path: Path) -> None:
        db = tmp_path / "batched.db"
        conn = _create_v16_db(db)
        total = 215  # > _BATCH_SIZE (200)
        try:
            conn.execute("INSERT INTO harnesses (id, name, source) VALUES ('h1', 'codex_cli', 'openai')")
            for i in range(total):
                cid = f"01CBATCH{i:018d}"
                ts = f"2025-01-01T{i // 60:02d}:{i % 60:02d}:00Z"
                conn.execute(
                    "INSERT INTO conversations (id, external_id, harness_id, started_at) VALUES (?, ?, 'h1', ?)",
                    (cid, f"codex_cli::s-{i}", ts),
                )
                pid = f"01PBATCH{i:018d}"
                conn.execute(
                    "INSERT INTO events (id, kind, conversation_id, external_id, timestamp, sequence) "
                    "VALUES (?, 'prompt', ?, ?, ?, 0)",
                    (pid, cid, f"p-{i}", ts),
                )
            conn.commit()
        finally:
            conn.close()

        sessions = list(read_legacy_db(db))
        assert len(sessions) == total
        assert [s.legacy_id for s in sessions] == [f"01CBATCH{i:018d}" for i in range(total)]
        assert all(
            len(s.conversation.prompts) == 1 and s.event_legacy_ids[("prompt", 0)] == f"01PBATCH{i:018d}"
            for i, s in enumerate(sessions)
        )


_ORACLE_SCRIPT = r"""
import json, sqlite3, sys
from pathlib import Path
from siftd.domain.models import (
    ContentBlock, Conversation, Harness, Lineage, Prompt, Response,
    SessionModelUsage, ToolCall, Usage,
)
from siftd.storage.sqlite import (
    create_database, ensure_tool_aliases, get_harness_id_by_name,
    get_or_create_harness, store_conversation,
)
from siftd.storage.events import get_event_tree
from siftd.storage.links import get_conversation_links
from siftd.storage.queries import fetch_conversation_tags, fetch_session_model_usage
from siftd.storage.tags import apply_tag, get_or_create_tag
from siftd.storage.turns import load_turns

db_path = Path(sys.argv[1])
conn = create_database(db_path)
conn.execute("PRAGMA journal_mode = DELETE")

h_claude = get_or_create_harness(
    conn, "claude_code", source="anthropic", log_format="jsonl", display_name="Claude Code"
)
ensure_tool_aliases(conn, h_claude, {"Bash": "shell.execute", "Read": "file.read"})

# 1. Rich Claude conversation with preamble, tool calls (auto shell:vcs + siftd:derivative), attrs, user tags, owner
c1 = Conversation(
    external_id="claude_code::root-sess",
    harness=Harness("claude_code", source="anthropic", log_format="jsonl", display_name="Claude Code"),
    started_at="2025-03-01T10:00:00Z",
    ended_at="2025-03-01T10:05:00Z",
    workspace_path="/workspace/alpha",
    branch="main",
    attributes={"title": "Refactor legacy reader"},
    preamble=[
        Response(
            timestamp="2025-03-01T09:59:59Z",
            external_id="pre-1",
            model="claude-sonnet-4-5-20250929",
            usage=Usage(10, 5),
            content=[ContentBlock("text", {"text": "Inherited preamble"})],
        )
    ],
    prompts=[
        Prompt(
            timestamp="2025-03-01T10:00:00Z",
            external_id="p-1",
            content=[ContentBlock("text", {"text": "Search history and check git status"})],
            responses=[
                Response(
                    timestamp="2025-03-01T10:00:05Z",
                    external_id="r-1",
                    model="claude-sonnet-4-5-20250929",
                    usage=Usage(100, 40),
                    attributes={"cache_read_input_tokens": "5000", "cache_creation_input_tokens": "200"},
                    content=[
                        ContentBlock("thinking", {"thinking": "Let me inspect git and siftd"}),
                        ContentBlock("text", {"text": "Running commands now."}),
                    ],
                    tool_calls=[
                        ToolCall(
                            tool_name="Bash",
                            input={"command": "git status"},
                            result={"output": "clean"},
                            status="success",
                            external_id="tc-git",
                            timestamp="2025-03-01T10:00:06Z",
                            attributes={"completed_at": "2025-03-01T10:00:07Z"},
                        ),
                        ToolCall(
                            tool_name="Bash",
                            input={"command": "siftd search legacy"},
                            result={"output": "3 hits"},
                            status="success",
                            external_id="tc-siftd",
                            timestamp="2025-03-01T10:00:08Z",
                        ),
                    ],
                )
            ],
        ),
    ],
)
cid1 = store_conversation(conn, c1)
t_review = get_or_create_tag(conn, "review")
apply_tag(conn, "conversation", cid1, t_review, applied_at="2025-03-01T10:10:00+00:00")
conn.execute(
    (
        "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES (?, 'alice', "
        "'2025-03-01T10:00:00Z')"
    ),
    (cid1,),
)

# 2. Forked subagent with BOTH subagent + fork links and session_usage
c2 = Conversation(
    external_id="claude_code::root-sess::agent::sub1",
    harness=Harness("claude_code", source="anthropic", log_format="jsonl", display_name="Claude Code"),
    started_at="2025-03-01T10:01:00Z",
    ended_at="2025-03-01T10:02:00Z",
    attributes={"subagent_type": "Explore", "agent_description": "Inspect legacy schema"},
    lineage=(Lineage("fork", "claude_code::origin-sess", anchor="r-1"), Lineage("subagent", "claude_code::root-sess")),
    session_usage=[
        SessionModelUsage("claude-sonnet-4-5-20250929", 1000, 400, 500, None),
        SessionModelUsage("claude-haiku-4-5-20251001", None, 0, 200, 50),
    ],
    prompts=[
        Prompt(
            timestamp="2025-03-01T10:01:00Z",
            external_id="sp-1",
            content=[ContentBlock("text", {"text": "Check schema"})],
            responses=[
                Response(timestamp="2025-03-01T10:01:10Z", external_id="sr-1", model="claude-haiku-4-5-20251001")
            ],
        )
    ],
)
cid2 = store_conversation(conn, c2)

# 3. Pre-v13 NULL-sequence conversation with reversed insertion vs timestamp + tied timestamps
c3 = Conversation(
    external_id="aider::legacy-pre-v13",
    harness=Harness("aider", source="multi", log_format="markdown", display_name="Aider"),
    started_at="2024-06-01T08:00:00Z",
    prompts=[
        Prompt(
            timestamp="2024-06-01T08:00:02Z",
            external_id="ap-late",
            content=[ContentBlock("text", {"text": "Later prompt"})],
            responses=[Response(timestamp="2024-06-01T08:00:02Z", external_id="ar-late")],
        ),
        Prompt(
            timestamp="2024-06-01T08:00:01Z",
            external_id="ap-early-1",
            content=[ContentBlock("text", {"text": "Early tied 1"})],
            responses=[Response(timestamp="2024-06-01T08:00:01Z", external_id="ar-early-1")],
        ),
        Prompt(
            timestamp="2024-06-01T08:00:01Z",
            external_id="ap-early-2",
            content=[ContentBlock("text", {"text": "Early tied 2"})],
            responses=[Response(timestamp="2024-06-01T08:00:01Z", external_id="ar-early-2")],
        ),
    ],
)
cid3 = store_conversation(conn, c3)
conn.execute("UPDATE events SET sequence = NULL WHERE conversation_id = ?", (cid3,))

# 4. Retired gemini_cli conversation
c4 = Conversation(
    external_id="gemini_cli::gem-1",
    harness=Harness("gemini_cli", source="google", log_format="json", display_name="Gemini CLI"),
    started_at="2024-08-01T12:00:00Z",
    prompts=[
        Prompt(
            timestamp="2024-08-01T12:00:00Z",
            external_id="gp-1",
            content=[ContentBlock("text", {"text": "List files"})],
            responses=[
                Response(
                    timestamp="2024-08-01T12:00:02Z",
                    external_id="gr-1",
                    model="gemini-2.0-flash",
                    usage=Usage(50, 30),
                    content=[
                        ContentBlock("thinking", {"subject": "Plan", "description": "Use list_files"}),
                        ContentBlock("text", {"text": "Listing now."}),
                    ],
                    tool_calls=[
                        ToolCall(
                            "list_files",
                            {"path": "."},
                            {"files": ["README.md"]},
                            "success",
                            "gtc-1",
                            "2024-08-01T12:00:03Z",
                        ),
                    ],
                )
            ],
        )
    ],
)
cid4 = store_conversation(conn, c4)
conn.commit()

# Extract oracle ground truth using ~/code/siftd's own readers
out = {}
for cid in (cid1, cid2, cid3, cid4):
    tree = get_event_tree(conn, cid)
    turns = load_turns(conn, cid)
    links = get_conversation_links(conn, [cid]).get(cid, [])
    usage = fetch_session_model_usage(conn, cid)
    tags = fetch_conversation_tags(conn, cid)
    out[cid] = {
        "preamble_ids": [r["id"] for r in tree["preamble"]],
        "prompt_ids": [p["id"] for p in tree["prompts"]],
        "prompt_response_ids": [[r["id"] for r in p["responses"]] for p in tree["prompts"]],
        "prompt_tc_ids": [[[tc["id"] for tc in r["tool_calls"]] for r in p["responses"]] for p in tree["prompts"]],
        "turn_count": len(turns),
        "links": [[e.kind, e.parent_external_id, e.anchor] for e in links],
        "session_usage": [
            [u.model, u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_creation_tokens]
            for u in usage
        ],
        "conv_tags": tags,
    }
conn.close()
print(json.dumps(out))
"""


@pytest.mark.skipif(not LEGACY_ORACLE_SRC.is_dir(), reason="~/code/siftd read-only oracle not present")
def test_differential_parity_against_legacy_siftd_oracle(tmp_path: Path) -> None:
    """Create a real v16 DB with ~/code/siftd and assert 100% parity with its own storage readers."""
    db_path = tmp_path / "oracle_v16.db"
    env = {
        **os.environ,
        "PYTHONPATH": str(LEGACY_ORACLE_SRC),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    proc = subprocess.run(
        [sys.executable, "-c", _ORACLE_SCRIPT, str(db_path)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    oracle: dict[str, dict] = json.loads(proc.stdout)
    before_hash = _sha256(db_path)

    decoded: dict[str, LegacySession] = {s.legacy_id: s for s in read_legacy_db(db_path)}
    assert _sha256(db_path) == before_hash
    assert set(decoded.keys()) == set(oracle.keys())

    for cid, truth in oracle.items():
        session = decoded[cid]
        conv = session.conversation
        assert conv.turn_count == truth["turn_count"]

        # Verify preamble, prompts, responses, and tool calls match exact oracle ULID order
        pre_ids = [session.event_legacy_ids[("response", i)] for i in range(len(conv.preamble))]
        assert pre_ids == truth["preamble_ids"]

        p_ids = [session.event_legacy_ids[("prompt", i)] for i in range(len(conv.prompts))]
        assert p_ids == truth["prompt_ids"]

        r_idx = len(conv.preamble)
        t_idx = sum(len(r.tool_calls) for r in conv.preamble)
        got_resp_ids: list[list[str]] = []
        got_tc_ids: list[list[list[str]]] = []
        for prompt in conv.prompts:
            p_resps: list[str] = []
            p_tcs: list[list[str]] = []
            for resp in prompt.responses:
                p_resps.append(session.event_legacy_ids[("response", r_idx)])
                r_idx += 1
                r_tcs: list[str] = []
                for _tc in resp.tool_calls:
                    r_tcs.append(session.event_legacy_ids[("tool_call", t_idx)])
                    t_idx += 1
                p_tcs.append(r_tcs)
            got_resp_ids.append(p_resps)
            got_tc_ids.append(p_tcs)
        assert got_resp_ids == truth["prompt_response_ids"]
        assert got_tc_ids == truth["prompt_tc_ids"]

        # Lineage matches containment-first order verbatim
        assert [[e.kind, e.parent, e.anchor] for e in conv.lineage] == truth["links"]

        # Whole-session model usage matches verbatim (including None vs 0)
        assert [
            [u.model, u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_creation_tokens]
            for u in conv.session_usage
        ] == truth["session_usage"]

        # Conversation tags partition cleanly into derived_tags + user_tags (zero tool_call shell:* leakage)
        got_all_conv_tags = sorted([*session.derived_tags, *(t.name for t in session.user_tags)])
        assert got_all_conv_tags == sorted(truth["conv_tags"])

    # Spot-check rich decoded semantics across all 4 oracle conversations
    by_ext = {s.conversation.external_id: s for s in decoded.values()}

    root = by_ext["claude_code::root-sess"]
    assert root.owners == ("alice",)
    assert root.derived_tags == (DERIVATIVE_TAG,)
    assert [t.name for t in root.user_tags] == ["review"]
    assert root.user_tags[0].applied_at == "2025-03-01T10:10:00.000000Z"
    assert root.conversation.attributes == {"title": "Refactor legacy reader"}
    assert [tc.tool_name for tc in root.conversation.prompts[0].responses[0].tool_calls] == [
        "shell.execute",
        "shell.execute",
    ]
    assert root.conversation.prompts[0].responses[0].attributes == {
        "cache_read_input_tokens": "5000",
        "cache_creation_input_tokens": "200",
    }

    sub = by_ext["claude_code::root-sess::agent::sub1"]
    assert sub.conversation.attributes == {
        "subagent_type": "Explore",
        "agent_description": "Inspect legacy schema",
    }

    aider = by_ext["aider::legacy-pre-v13"]
    assert all(p.sequence is None for p in aider.conversation.prompts)
    assert aider.conversation.prompts[-1].external_id == "ap-late"

    gem = by_ext["gemini_cli::gem-1"]
    assert gem.harness == "gemini_cli"
    assert gem.harness_source == "google"
    assert gem.conversation.prompts[0].responses[0].tool_calls[0].result == {"files": ["README.md"]}


_FIXTURE_STORE_SCRIPT = r"""
import json, sys
from pathlib import Path
from siftd.domain.models import (
    ContentBlock, Conversation, Harness, Lineage, Prompt, Response,
    SessionModelUsage, ToolCall, Usage,
)
from siftd.storage.sqlite import create_database, ensure_tool_aliases, get_or_create_harness, store_conversation

db_path = Path(sys.argv[1])
payload = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
conn = create_database(db_path)
conn.execute("PRAGMA journal_mode = DELETE")

def _make_resp(r):
    u = Usage(r["usage"][0], r["usage"][1]) if r["usage"] is not None else None
    return Response(
        timestamp=r["timestamp"],
        content=[ContentBlock(b["type"], b["content"]) for b in r["content"]],
        tool_calls=[
            ToolCall(
                tool_name=tc["tool_name"], input=tc["input"], result=tc["result"],
                status=tc["status"], external_id=tc["external_id"], timestamp=tc["timestamp"],
                attributes=tc["attributes"], sequence=tc["sequence"],
            )
            for tc in r["tool_calls"]
        ],
        usage=u, model=r["model"], provider=r["provider"], external_id=r["external_id"],
        attributes=r["attributes"], sequence=r["sequence"],
    )

for item in payload:
    h = item["harness"]
    hid = get_or_create_harness(
        conn, h["name"], source=h["source"], log_format=h["log_format"], display_name=h["display_name"]
    )
    if item["tool_aliases"]:
        ensure_tool_aliases(conn, hid, item["tool_aliases"])
    conv = Conversation(
        external_id=item["external_id"],
        harness=Harness(h["name"], h["source"], h["log_format"], h["display_name"]),
        started_at=item["started_at"],
        ended_at=item["ended_at"],
        workspace_path=item["workspace_path"],
        branch=item["branch"],
        attributes=item["attributes"],
        lineage=tuple(Lineage(e[0], e[1], e[2]) for e in item["lineage"]),
        session_usage=[SessionModelUsage(*u) for u in item["session_usage"]],
        preamble=[_make_resp(r) for r in item["preamble"]],
        prompts=[
            Prompt(
                timestamp=p["timestamp"],
                content=[ContentBlock(b["type"], b["content"]) for b in p["content"]],
                responses=[_make_resp(r) for r in p["responses"]],
                external_id=p["external_id"],
                sequence=p["sequence"],
            )
            for p in item["prompts"]
        ],
    )
    store_conversation(conn, conv)
conn.commit()
conn.close()
"""


@pytest.mark.skipif(not LEGACY_ORACLE_SRC.is_dir(), reason="~/code/siftd read-only oracle not present")
def test_differential_harnesslog_fixtures_roundtrip_via_legacy_v16_db(tmp_path: Path) -> None:
    """Decode shipped fixtures with harnesslog -> store via ~/code/siftd -> read back via read_legacy_db."""
    from datetime import UTC

    fixture_specs = [
        (claude_h.HARNESS, FIXTURES / "claude_code_minimal.jsonl", False),
        (codex_h.HARNESS, FIXTURES / "codex_cli_minimal.jsonl", False),
        (pi_h.HARNESS, FIXTURES / "pi_agent_minimal.jsonl", False),
        (copilot_h.HARNESS, FIXTURES / "copilot_cli_minimal.jsonl", False),
        (aider_h.HARNESS, FIXTURES / ".aider.chat.history.md", True),
    ]

    expected_by_key: dict[tuple[str, str], tuple[object, dict[str, str]]] = {}
    serialized: list[dict] = []

    def _ser_resp(r) -> dict:
        return {
            "timestamp": r.timestamp,
            "content": [{"type": b.block_type, "content": b.content} for b in r.content],
            "tool_calls": [
                {
                    "tool_name": tc.tool_name,
                    "input": tc.input,
                    "result": tc.result,
                    "status": tc.status,
                    "external_id": tc.external_id,
                    "timestamp": tc.timestamp,
                    "attributes": dict(tc.attributes),
                    "sequence": tc.sequence,
                }
                for tc in r.tool_calls
            ],
            "usage": [r.usage.input_tokens, r.usage.output_tokens] if r.usage is not None else None,
            "model": r.model,
            "provider": r.provider,
            "external_id": r.external_id,
            "attributes": dict(r.attributes),
            "sequence": r.sequence,
        }

    for harness, path, needs_tz in fixture_specs:
        bundle = Bundle.of(
            harness,
            path,
            path.read_bytes(),
            tz=UTC if needs_tz else None,
            identity_path=str(path) if needs_tz else None,
        )
        asm = assemble(bundle)
        assert asm.conversations, f"expected conversations from {path.name}"
        aliases = dict(harness.tool_aliases)
        for conv in asm.conversations:
            expected_by_key[(harness.name, conv.external_id)] = (conv, aliases)
            serialized.append(
                {
                    "external_id": conv.external_id,
                    "harness": {
                        "name": conv.harness.name,
                        "source": conv.harness.source,
                        "log_format": conv.harness.log_format,
                        "display_name": conv.harness.display_name,
                    },
                    "tool_aliases": aliases,
                    "started_at": conv.started_at,
                    "ended_at": conv.ended_at,
                    "workspace_path": conv.workspace_path,
                    "branch": conv.branch,
                    "attributes": dict(conv.attributes),
                    "lineage": [[e.kind, e.parent, e.anchor] for e in conv.lineage],
                    "session_usage": [
                        [u.model, u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_creation_tokens]
                        for u in conv.session_usage
                    ],
                    "preamble": [_ser_resp(r) for r in conv.preamble],
                    "prompts": [
                        {
                            "timestamp": p.timestamp,
                            "content": [{"type": b.block_type, "content": b.content} for b in p.content],
                            "responses": [_ser_resp(r) for r in p.responses],
                            "external_id": p.external_id,
                            "sequence": p.sequence,
                        }
                        for p in conv.prompts
                    ],
                }
            )

    payload_file = tmp_path / "payload.json"
    payload_file.write_text(json.dumps(serialized), encoding="utf-8")
    db_path = tmp_path / "fixtures_v16.db"
    subprocess.run(
        [sys.executable, "-c", _FIXTURE_STORE_SCRIPT, str(db_path), str(payload_file)],
        env={**os.environ, "PYTHONPATH": str(LEGACY_ORACLE_SRC), "PYTHONDONTWRITEBYTECODE": "1"},
        check=True,
    )

    decoded = {(s.harness, s.conversation.external_id): s for s in read_legacy_db(db_path)}
    assert set(decoded.keys()) == set(expected_by_key.keys())

    for key, (orig, aliases) in expected_by_key.items():
        got = decoded[key].conversation
        assert got.started_at == orig.started_at  # type: ignore[attr-defined]
        assert got.ended_at == orig.ended_at  # type: ignore[attr-defined]
        assert got.turn_count == orig.turn_count  # type: ignore[attr-defined]
        assert len(got.preamble) == len(orig.preamble)  # type: ignore[attr-defined]
        assert len(got.prompts) == len(orig.prompts)  # type: ignore[attr-defined]
        for gp, op in zip(got.prompts, orig.prompts, strict=True):  # type: ignore[attr-defined]
            assert gp.content == op.content
            assert len(gp.responses) == len(op.responses)
            for gr, or_ in zip(gp.responses, op.responses, strict=True):
                assert gr.model == or_.model
                assert gr.content == or_.content
                assert gr.attributes == or_.attributes
                assert [tc.tool_name for tc in gr.tool_calls] == [
                    aliases.get(tc.tool_name, tc.tool_name) for tc in or_.tool_calls
                ]
                assert [tc.input for tc in gr.tool_calls] == [tc.input for tc in or_.tool_calls]


@pytest.fixture(scope="module")
def _hyp_order_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db = tmp_path_factory.mktemp("hyp") / "order.db"
    conn = _create_v16_db(db)
    try:
        conn.execute("INSERT INTO harnesses (id, name, source) VALUES ('h1', 'claude_code', 'anthropic')")
        conn.execute(
            "INSERT INTO conversations (id, external_id, harness_id, started_at) "
            "VALUES ('01C1', 'claude_code::hyp', 'h1', '2024-01-01T00:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()
    return db


@given(
    items=st.lists(
        st.tuples(
            st.sampled_from(["2024-01-01T00:00:00Z", "2024-01-01T00:00:01Z", "2024-01-01T00:00:02Z"]),
            st.one_of(st.none(), st.integers(min_value=0, max_value=20)),
        ),
        min_size=1,
        max_size=10,
    ),
    shuffle_rng=st.randoms(),
)
@settings(max_examples=50, deadline=None)
def test_hypothesis_event_order_and_legacy_id_bijection(
    _hyp_order_db: Path,
    items: list[tuple[str, int | None]],
    shuffle_rng,
) -> None:
    """Property test: read_legacy_db matches SQLite (sequence NULLS FIRST, timestamp, id) and bijects legacy IDs."""
    rows: list[tuple[str, str, int | None]] = [(f"01P{i:023d}", ts, seq) for i, (ts, seq) in enumerate(items)]
    shuffled = list(rows)
    shuffle_rng.shuffle(shuffled)
    conn = sqlite3.connect(str(_hyp_order_db))
    try:
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("DELETE FROM events")
        conn.executemany(
            "INSERT INTO events (id, kind, conversation_id, external_id, timestamp, sequence) "
            "VALUES (?, 'prompt', '01C1', ?, ?, ?)",
            [(eid, eid, ts, seq) for eid, ts, seq in shuffled],
        )
        conn.commit()
    finally:
        conn.close()

    expected_ids = [
        eid
        for eid, _ts, _seq in sorted(
            rows,
            key=lambda r: (0 if r[2] is None else 1, -1 if r[2] is None else r[2], r[1], r[0]),
        )
    ]
    [session] = list(read_legacy_db(_hyp_order_db))
    assert [p.external_id for p in session.conversation.prompts] == expected_ids
    assert [session.event_legacy_ids[("prompt", i)] for i in range(len(expected_ids))] == expected_ids


# --- Rows taken out of the old database ----------------------------------------------------------------------
#
# What `siftd db import` keeps of a conversation is its rows. They have to say all that the file did, value for value,
# and be read as the file is: also from a file of an earlier siftd, and with values in it that no siftd meant to write.

Cell = Any  # as sqlite3 gives it, but for text that is not UTF-8: that is a _BadText
OldTables = dict[str, tuple[tuple[str, ...], list[tuple[Cell, ...]]]]  # columns with their types, and rows


class _BadText(bytes):
    """Text in a file that is not UTF-8."""


_OF_ONE = (
    *("conversations", "conversation_owners", "conversation_links", "conversation_model_usage", "ingested_files"),
    *("events", "event_response", "event_tool_call", "event_content", "attributes", "tag_assignments"),
)
_SHARED = ("harnesses", "workspaces", "models", "providers", "tools", "tags", "content_blobs")
_WHICH = ("id", "hash", "external_id", "target_kind", "kind")  # and what ends in _id: which row it is, or another


@functools.cache
def _rich_tables() -> OldTables:
    with tempfile.TemporaryDirectory(prefix="siftd_old_rows_") as tmp:
        build_rich_v16_db(Path(tmp) / "siftd.db")
        with contextlib.closing(sqlite3.connect(Path(tmp) / "siftd.db")) as conn:
            tables: OldTables = {}
            for table in (*_OF_ONE, *_SHARED):
                about = conn.execute(f"SELECT name, type FROM pragma_table_info('{table}')")
                columns = tuple(f"{name} {kind}" for name, kind in about)
                tables[table] = columns, conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
    conv, day = tables["conversations"][1][0][0], "2026-06-01T10:00:00Z"
    columns, places = tables["workspaces"]
    at = columns.index("git_remote TEXT")
    tables["workspaces"] = columns, [(*p[:at], "https://ada:hunter2@host/org/x", *p[at + 1 :]) for p in places]
    tables["conversation_owners"][1].append((conv, "bob", None, day))
    tables["ingested_files"][1].append(("if_1", "/logs/a.jsonl", "00", "h_cc", conv, day, None, 1.5, 7))
    tables["attributes"][1].append(("at_1", "conversation", conv, "title", "Vector search", None))
    return tables


_CELLS = (
    st.none()
    | st.integers(-(2**63), 2**63 - 1)
    | st.floats(allow_nan=False)
    | st.text(st.characters(codec="utf-8"), max_size=6)
    | st.sampled_from(["", "2025-01-01 10:00:00", "2025-01-01T12:00:00+02:00", '{"text": 1}', "[]", "a\0b"])
    | st.binary(max_size=4)
    | st.just(_BadText(b"caf\xe9"))
)


@st.composite
def _old_tables(draw: st.DrawFn) -> OldTables:
    """The rich database with some values changed to anything SQLite holds, and without some of its columns or
    tables, as it would be from an earlier siftd."""
    tables = {name: (columns, list(rows)) for name, (columns, rows) in _rich_tables().items()}
    for _ in range(draw(st.integers(0, 4))):
        name = draw(st.sampled_from(sorted(tables)))
        columns, rows = tables[name]
        free = [i for i, c in enumerate(columns) if not c.split()[0].endswith("_id") and c.split()[0] not in _WHICH]
        if rows and free:
            row, at, cell = draw(st.integers(0, len(rows) - 1)), draw(st.sampled_from(free)), draw(_CELLS)
            rows[row] = (*rows[row][:at], cell, *rows[row][at + 1 :])
    for name in draw(st.lists(st.sampled_from([*_OF_ONE, *_SHARED]), max_size=1)):
        if draw(st.booleans()) and name not in ("conversations", "harnesses", "events"):
            del tables[name]
        else:
            columns, rows = tables[name]
            gone = draw(st.integers(1, len(columns) - 1))
            tables[name] = columns[:gone] + columns[gone + 1 :], [row[:gone] + row[gone + 1 :] for row in rows]
    return tables


def _without_tags(applied_at: Cell) -> OldTables:
    """The rich database without its tags, of which it still says when each was given."""
    tables = {name: held for name, held in _rich_tables().items() if name != "tags"}
    columns, rows = tables["tag_assignments"]
    assert columns[-1].startswith("applied_at ")
    return {**tables, "tag_assignments": (columns, [(*row[:-1], applied_at) for row in rows])}


def _write_old(path: Path, tables: OldTables, order: Any) -> Path:
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA user_version = 16")
        for name, (columns, rows) in tables.items():
            conn.execute(f"CREATE TABLE {name} ({', '.join(columns)})")
            for row in order.sample(rows, len(rows)):
                marks = ", ".join("CAST(? AS TEXT)" if isinstance(cell, _BadText) else "?" for cell in row)
                conn.execute(f"INSERT INTO {name} VALUES ({marks})", row)
        conn.commit()
    return path


def _cells(path: Path, table: str) -> tuple[list[str], set[tuple[Any, ...]]]:
    """Every value of a table by its column's name, with the type SQLite says it has and its very bytes."""
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.text_factory = bytes
        columns = sorted(name.decode() for (name,) in conn.execute(f"SELECT name FROM pragma_table_info('{table}')"))
        each = ", ".join(f"typeof({c}), {c}" for c in columns)
        rows = conn.execute(f"SELECT {each} FROM {table}") if columns else []
        return columns, {tuple(v.decode() if i % 2 == 0 else v for i, v in enumerate(row)) for row in rows}


def _kept_cells(data: bytes) -> dict[str, tuple[list[str], set[tuple[Any, ...]]]]:
    """The same of rows that were taken out, read by nothing of siftd's."""

    def typed(cell: Any) -> tuple[str, Any]:
        match cell:
            case None:
                return "null", None
            case {"blob": value}:
                return "blob", base64.b64decode(value)
            case {"text": value}:
                return "text", base64.b64decode(value)
            case {"real": value}:
                return "real", float(value)
        return {int: "integer", float: "real", str: "text"}[type(cell)], cell.encode() if type(cell) is str else cell

    return {
        name: (table["columns"], {tuple(v for cell in row for v in typed(cell)) for row in table["rows"]})
        for name, table in json.loads(data)["tables"].items()
    }


def _told(data: bytes) -> dict[str, list[dict[str, Any]]]:
    """Of each row that was taken out, the cells that hold something. That something was tagged says nothing in a file
    that has no tags."""
    tables = json.loads(data)["tables"]
    return {
        name: [{c: v for c, v in zip(table["columns"], row, strict=True) if v is not None} for row in table["rows"]]
        for name, table in tables.items()
        if name != "tag_assignments" or "tags" in tables
    }


def _which(row: dict[str, Any]) -> list[Any]:
    return [row.get(column) for column in ("id", "conversation_id", "user_id")]


@settings(max_examples=80, deadline=None)
@given(tables=_old_tables(), order=st.randoms(use_true_random=False))
@example(tables=_without_tags(_BadText(b"caf\xe9")), order=random.Random(0))
@example(tables=_without_tags(5), order=random.Random(0))
def test_rows_taken_out_say_what_the_old_database_does(tables: OldTables, order: Any) -> None:
    """Rows of a conversation are read as the file is, and hold every value that is about it, with the type it has
    there: whatever the values are, and whichever columns and tables an older file lacks. The same conversation gives
    the same bytes, wherever its rows stand in the file. What only says its names says nothing of what is in it. Some
    of the file's conversations read by themselves are as they are among all. What a conversation was called at two
    times is joined to the ids and tags of both, and to the project of the later one, or of the earlier where that says
    none. Only a password in a git remote is not read and not taken out."""
    with tempfile.TemporaryDirectory(prefix="siftd_old_rows_") as tmp:
        path, other = (_write_old(Path(tmp) / f"{n}.db", tables, order) for n in "ab")
        try:
            whole = {old.legacy_id: old for old in read_legacy_db(path)}
            refs = {
                i: session_ref(s.harness, canonical_sid(s.harness, s.conversation.external_id))
                for i, s in whole.items()
            }
        except (sqlite3.Error, ValueError, TypeError, AttributeError) as exc:
            event(f"no siftd reads the file: {type(exc).__name__}")
            return
        event("a file that is read")
        some = {i for i in whole if order.random() < 0.5}
        assert [*read_legacy_db(path, only=some)] == [old for i, old in whole.items() if i in some]
        with open_old_database(path) as old, open_old_database(other) as same:
            found = {one.id: one for one in old.conversations()}
            assert {i: one.ref for i, one in found.items()} == refs
            kept = {i: old.rows_of([i]) for i in found}
            assert kept == {i: same.rows_of([i]) for i in found}
            names = {i: old.rows_of([i], names_only=True) for i in found}
            together = old.rows_of(sorted(found))
            hers = {i: old.rows_of([i], owner="alice") for i, one in found.items() if "alice" in one.owners}
            a, b = ({i for i in found if order.random() < 0.6} for _ in "ab")
            parts = old.rows_of(sorted(a), names_only=True), old.rows_of(sorted(b), names_only=True)
            with open_old_database(_write_old(Path(tmp) / "c.db", _rich_tables(), order)) as later:
                now, before = (one.rows_of(sorted(found), names_only=True) for one in (later, old))
        assert "hunter2" not in repr(whole) and b"hunter2" not in b"".join([*kept.values(), *names.values(), together])
        assert {i: read_rows(rows) for i, rows in kept.items()} == {i: [s] for i, s in whole.items()}
        assert {s.legacy_id: s for s in read_rows(together)} == whole

        for i, rows in names.items():
            [said] = read_rows(rows)
            assert (said.legacy_id, said.owners) == (i, whole[i].owners)
            assert (said.user_tags, said.derived_tags) == (whole[i].user_tags, whole[i].derived_tags)
            assert (said.conversation.workspace_path, said.git_remote) == (
                whole[i].conversation.workspace_path,
                whole[i].git_remote,
            )
            assert (said.conversation.prompts, said.conversation.preamble) == ([], [])
            assert {table for table, (_, cells) in _kept_cells(rows).items() if cells} <= {
                *("conversations", "harnesses", "workspaces", "conversation_owners", "tag_assignments", "tags")
            }

        # Two files that say different things of the same rows, and may not have the same columns; and two parts of one
        for first, second in ((before, now), (now, before), parts):
            texts = (first, second, join_names(first, second))
            one, two, both = ({said.legacy_id: said for said in read_rows(rows)} for rows in texts)
            assert both.keys() == one.keys() | two.keys()
            were, are, last = ({i: s.git_remote for i, s in said.items() if s.git_remote} for said in (one, two, both))
            assert last == are if are else {*last.values()} == {*were.values()}
            earlier, later, rows_of = (_told(rows) for rows in texts)
            for table, rows in rows_of.items():
                assert all(any(row.items() <= one.items() for one in rows) for row in later.get(table, []))
                for row in earlier.get(table, []):
                    kept_of_it = {c: v for c, v in row.items() if not are or c not in ("workspace_id", "git_remote")}
                    same = [one for one in later.get(table, []) if _which(one) == _which(row)]
                    assert {**kept_of_it, **(same[0] if same else {})} in rows

        for i, rows in hers.items():
            assert read_rows(rows) == [replace(whole[i], owners=("alice",))]
            assert {t: c for t, c in _kept_cells(rows).items() if t != "conversation_owners"} == {
                t: c for t, c in _kept_cells(kept[i]).items() if t != "conversation_owners"
            }
            assert "bob" not in str(_kept_cells(rows)["conversation_owners"])

        every = [_kept_cells(rows) for rows in kept.values()]
        for table in tables:
            columns, cells = _cells(path, table)
            taken = set().union(*(part[table][1] for part in every if table in part))
            assert all(part[table][0] == columns for part in every if table in part)
            if "git_remote" in columns:
                at = 2 * columns.index("git_remote")
                taken, cells = ({(*row[:at], *row[at + 2 :]) for row in rows} for rows in (taken, cells))
            assert taken <= cells
            whose = {"id"} if table == "conversations" else {"conversation_id", "event_id", "target_id"}
            if table not in _SHARED and not whose.isdisjoint(columns):  # each row there is about one of them
                assert taken == cells, table


_ANY_JSON = st.recursive(
    st.none() | st.booleans() | st.integers(-2, 2**70) | st.floats() | st.text(max_size=4),
    lambda inner: st.lists(inner, max_size=3)
    | st.dictionaries(
        st.sampled_from(["v", "tables", "columns", "rows", "blob", "text", "real", "x"]), inner, max_size=3
    ),
    max_leaves=6,
)


@settings(max_examples=200, deadline=None)
@given(data=st.data())
def test_rows_that_nobody_took_out_of_an_old_database_are_refused(data: st.DataObject) -> None:
    """Rows come in from other machines too. With anything changed in them they are read, or refused in words that say
    nothing of what is in them, and nothing else happens."""
    with tempfile.TemporaryDirectory(prefix="siftd_old_rows_") as tmp:
        path = _write_old(Path(tmp) / "a.db", _rich_tables(), data.draw(st.randoms(use_true_random=False)))
        with open_old_database(path) as old:
            ids = [one.id for one in old.conversations()]
            whole = {"doc": json.loads(old.rows_of([data.draw(st.sampled_from(ids))]))}
    at: Any = whole
    key: Any = "doc"
    for _ in range(data.draw(st.integers(0, 6))):
        if not isinstance(at[key], (dict, list)) or not at[key]:
            break
        at = at[key]
        key = data.draw(st.sampled_from(sorted(at) if isinstance(at, dict) else range(len(at))))
    at[key] = data.draw(_ANY_JSON | st.just("SECRET"))
    changed = json.dumps(whole["doc"]).encode()[: data.draw(st.sampled_from([None, None, None, -1, 40]))]
    try:
        assert all(isinstance(old, LegacySession) for old in read_rows(changed))
        event("read")
    except RowsError as exc:
        event(str(exc))
        assert "SECRET" not in str(exc) and "\n" not in str(exc)


# --- The old release's vectors -----------------------------------------------------------------------------
#
# A rebuild takes from embeddings.db the vectors of texts its index needs and its store lacks, and embeds the rest.
# The old vectors here stand a little off what the embedder gives (cosine 0.9998), so a stored vector tells which of
# the two it came from.

OLD_MODEL = {"backend": "fastembed", "model": "BAAI/bge-small-en-v1.5", "dimension": "16", "schema_version": "3"}
EMBEDDINGS_SCHEMA = """
    CREATE TABLE chunks (
        id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, chunk_type TEXT NOT NULL, text TEXT NOT NULL,
        embedding BLOB, token_count INTEGER, source_ids TEXT, created_at TEXT NOT NULL
    );
    CREATE INDEX idx_chunks_conversation ON chunks(conversation_id);
    CREATE INDEX idx_chunks_type ON chunks(chunk_type);
    CREATE TABLE index_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE INDEX idx_chunks_identity ON chunks(id, conversation_id, chunk_type) WHERE embedding IS NOT NULL;
"""


def _unit(vector: np.ndarray) -> np.ndarray:
    return (vector / np.linalg.norm(vector)).astype("<f4")


def _fresh(text: str, dim: int = 16) -> np.ndarray:
    """What the embedder gives for ``text``: a direction drawn from its hash."""
    seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big")
    return _unit(np.random.default_rng(seed).normal(size=dim))


def _kept(text: str) -> np.ndarray:
    """What the old release stored for ``text``."""
    return _unit(_fresh(text) + 0.02 * _fresh(f"drift of {text}"))


class _TextEmbedder:
    """Named as siftd's own local embedder is, it keeps the texts it is given, and fails from call ``fails_at`` on."""

    def __init__(self, *, dim: int = 16, fails_at: int | None = None) -> None:
        self.identity = FastEmbedder().identity
        self.dim, self.fails_at = dim, fails_at
        self.calls: list[list[str]] = []

    def embed(self, texts: Sequence[str], role: str = "document") -> np.ndarray:
        assert role == "document"
        self.calls.append(list(texts))
        if self.fails_at is not None and len(self.calls) >= self.fails_at:
            raise EmbedderUnavailable("the machine went to sleep")
        return np.stack([_fresh(text, self.dim) for text in texts])


def _write_old_vectors(path: Path, rows: Iterable[tuple[str, Any]], meta: dict[str, str] | None = None) -> Path:
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("PRAGMA synchronous = OFF")
        conn.executescript(EMBEDDINGS_SCHEMA)
        conn.executemany("INSERT INTO index_meta VALUES (?, ?)", (OLD_MODEL if meta is None else meta).items())
        conn.executemany(
            "INSERT INTO chunks VALUES (?, 'c', 'exchange', ?, ?, 1, NULL, '2026-11-30T00:00:00Z')",
            ((f"{i:026d}", text, raw) for i, (text, raw) in enumerate(rows)),
        )
    return path


@dataclass(frozen=True)
class _Archive:
    """An old siftd.db of one-exchange conversations, and the one text the index embeds for each."""

    db: Path
    texts: tuple[str, ...]

    def rebuild(self, root: Path, embedder: _TextEmbedder, old: Path | None = None, **kw: Any) -> RebuildResult:
        return rebuild_index(
            index_path=root / "index.db",
            legacy_db=self.db,
            legacy_vectors=old,
            vectors_dir=root / "vectors",
            embedder=embedder,
            build_atlas=False,
            **kw,
        )


def _stored(root: Path) -> dict[str, np.ndarray]:
    """The vector the store under ``root`` holds for each text of the index there."""
    with contextlib.closing(open_index_ro(root / "index.db")) as conn:
        by_doc = doc_vectors(SearchIndex(conn), VectorStore(root / "vectors", _TextEmbedder()))
        texts = dict(
            conn.execute(
                "SELECT d.doc, c.text FROM searchidx_docs d JOIN searchidx_chunks c ON c.doc = d.ord"
            ).fetchall()
        )
    return {texts[doc]: vector for doc, vector in zip(by_doc.ids, by_doc.vectors, strict=True)}


def _assert_stored(root: Path, archive: _Archive, kept: Iterable[str]) -> None:
    """Each text of the index has one vector: the old release's for ``kept``, the embedder's for the others."""
    stored, kept = _stored(root), set(kept)
    assert set(stored) == set(archive.texts)
    for text, vector in stored.items():
        np.testing.assert_allclose(vector, _kept(text) if text in kept else _fresh(text), atol=1e-6)


@pytest.fixture(scope="module")
def archive(tmp_path_factory: pytest.TempPathFactory) -> _Archive:
    root = tmp_path_factory.mktemp("old_release")
    with contextlib.closing(_create_v16_db(root / "siftd.db")) as conn, conn:
        conn.execute("INSERT INTO harnesses (id, name, source) VALUES ('h1', 'claude_code', 'anthropic')")
        for i in range(10):
            conn.execute(
                "INSERT INTO conversations (id, external_id, harness_id, started_at) VALUES (?, ?, 'h1', ?)",
                (f"01C{i}", f"claude_code::s{i}", f"2026-01-{i + 1:02d}T00:00:00Z"),
            )
            conn.execute(
                "INSERT INTO events (id, kind, conversation_id, external_id, timestamp, sequence) "
                "VALUES (?, 'prompt', ?, ?, ?, 0)",
                (f"01E{i}", f"01C{i}", f"p{i}", f"2026-01-{i + 1:02d}T00:00:00Z"),
            )
            conn.execute(
                "INSERT INTO event_content (id, event_id, block_index, block_type, content) "
                "VALUES (?, ?, 0, 'text', ?)",
                (f"01B{i}", f"01E{i}", json.dumps({"text": f"Why does lantern {i} go out at dusk?"})),
            )
    bare = _Archive(root / "siftd.db", ())
    result = bare.rebuild(root, _TextEmbedder())
    with contextlib.closing(open_index_ro(root / "index.db")) as conn:
        texts = tuple(r[0] for r in conn.execute("SELECT text FROM searchidx_chunks ORDER BY doc"))
    assert len(set(texts)) == len(texts) == 10 and result.vectors_embedded == 10
    assert (result.vectors_taken_over, result.old_vectors_note) == (0, None)
    return _Archive(bare.db, texts)


# What the old file holds for a text: its rows, in order.
_FATES: dict[str, Callable[[str], list[Any]]] = {
    "whole": lambda t: [_kept(t).tobytes()],
    "absent": lambda t: [],
    "never embedded": lambda t: [None],
    "cut short": lambda t: [_kept(t).tobytes()[:-4]],
    "too long": lambda t: [_kept(t).tobytes() + b"\0\0\0\0"],
    "not a number": lambda t: [np.where(np.arange(16) == 3, np.nan, _kept(t)).astype("<f4").tobytes()],
    "infinite": lambda t: [np.where(np.arange(16) == 3, np.inf, _kept(t)).astype("<f4").tobytes()],
    "overflowing": lambda t: [np.full(16, 3e38, dtype="<f4").tobytes()],
    "zero": lambda t: [bytes(64)],
    "stretched": lambda t: [(_kept(t) * np.float32(1.01)).tobytes()],
    "text, not bytes": lambda t: ["x" * 64],
    "damaged, then whole": lambda t: [bytes(64), _kept(t).tobytes()],
    "twice": lambda t: [_kept(t).tobytes(), _kept(t).tobytes()],
}
_GIVES_A_VECTOR = {"whole", "damaged, then whole", "twice"}


@settings(max_examples=60, deadline=None)
@given(
    fates=st.lists(st.sampled_from(["whole", *_FATES]), min_size=10, max_size=10),
    held=st.sets(st.integers(0, 9), max_size=4),
    foreign=st.none() | st.none() | st.integers(0, 9),
    order=st.randoms(use_true_random=False),
    batch=st.integers(1, 5),
)
def test_a_rebuild_takes_only_whole_old_vectors_the_index_needs(
    archive: _Archive, fates: list[str], held: set[int], foreign: int | None, order: Any, batch: int
) -> None:
    """Whatever an old embeddings.db holds, every text ends with one vector that means what the embedder's does. A
    text the store lacks gets the old one when that is whole, and is embedded when it is not; the counts say so. If
    any needed vector is another model's, none is taken. Nothing the index has no use for is stored or embedded, and
    the old file keeps its bytes."""
    needed = [t for i, t in enumerate(archive.texts) if i not in held]
    erased = ["what an erased conversation said", "a tool summary the index does not chunk"]
    rows = [(t, raw) for t, fate in zip(archive.texts, fates, strict=True) for raw in _FATES[fate](t)]
    if foreign is not None:
        other = archive.texts[foreign]
        rows = [r for r in rows if r[0] != other] + [(other, _fresh(f"another model reads {other}").tobytes())]
    rows += [(t, _kept(t).tobytes()) for t in erased] + [(b"\xff\xfe not text", bytes(64)), (7, bytes(64))]
    order.shuffle(rows)

    refused = foreign is not None and foreign not in held
    taken = {t for i, t in enumerate(archive.texts) if i not in held and fates[i] in _GIVES_A_VECTOR} - (
        {archive.texts[foreign]} if foreign is not None else set()
    )
    with tempfile.TemporaryDirectory(prefix="siftd_old_vectors_") as tmp:
        root, embedder = Path(tmp), _TextEmbedder()
        old = _write_old_vectors(root / "embeddings.db", rows)
        store = VectorStore(root / "vectors", embedder)
        if held:
            already = [archive.texts[i] for i in sorted(held)]
            store.add(already, np.stack([_fresh(t) for t in already]))
        before = _sha256(old)
        with patch("siftd.index.rebuild.TAKE_OVER_BATCH", batch):
            result = archive.rebuild(root, embedder, old)

        kept = set() if refused else taken
        assert (result.vectors_taken_over, result.vectors_embedded) == (len(kept), len(needed) - len(kept))
        _assert_stored(root, archive, kept)
        assert store.missing([*erased, *archive.texts]) == erased
        assert not {t for call in embedder.calls for t in call} & set(erased)
        assert _sha256(old) == before
        assert {p.name for p in root.iterdir()} - {"index.db.lock"} == {"embeddings.db", "index.db", "vectors"}

        whole = all(fates[i] in {"whole", "twice", "absent"} for i in range(10) if i not in held and i != foreign)
        note = result.old_vectors_note
        if refused:
            assert note is not None and note.startswith(f"no vectors were taken from {old}: 1 of the ")
        elif whole:
            assert note is None
        else:
            assert note is not None and note.endswith(f"damaged vectors in {old} were left out")
        event("another model's vector" if refused else "damaged vectors" if not whole else "a whole file")

        embedder.calls.clear()
        again = archive.rebuild(root, embedder, old)
        assert (again.vectors_taken_over, again.vectors_embedded, again.old_vectors_note) == (0, 0, None)
        assert embedder.calls == []


def _all_kept(archive: _Archive) -> list[tuple[str, bytes]]:
    return [(t, _kept(t).tobytes()) for t in archive.texts]


def _made_by(**meta: str | None) -> Callable[[Path, _Archive], None]:
    merged = {k: v for k, v in {**OLD_MODEL, **meta}.items() if v is not None}
    return lambda path, archive: _write_old_vectors(path, _all_kept(archive), merged) and None


def _v1_file(path: Path, archive: _Archive) -> None:
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE chunks (id TEXT, conversation_id TEXT, text TEXT, embedding BLOB)")
        conn.executemany("INSERT INTO chunks VALUES ('i', 'c', ?, ?)", _all_kept(archive))


def _no_chunks(path: Path, archive: _Archive) -> None:
    _write_old_vectors(path, _all_kept(archive))
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("DROP TABLE chunks")


def _torn(path: Path, archive: _Archive) -> None:
    _write_old_vectors(path, _all_kept(archive))
    path.write_bytes(path.read_bytes()[:6000])


@pytest.mark.parametrize(
    ("write", "reason"),
    [
        (lambda path, archive: None, "it is not there"),
        (lambda path, archive: path.mkdir(), "it is not there"),
        (lambda path, archive: path.touch(), "it could not be read (no such table: index_meta)"),
        (
            lambda path, archive: path.write_bytes(b"not a database" * 99),
            "it could not be read (file is not a database)",
        ),
        (_torn, "it could not be read ("),
        (_v1_file, "it could not be read (no such table: index_meta)"),
        (_no_chunks, "it could not be read (no such table: chunks)"),
        (_made_by(model=None), "it does not say which model made its vectors"),
        (_made_by(dimension=None), "it does not say which model made its vectors"),
        (_made_by(dimension="many"), "it does not say which model made its vectors"),
        (_made_by(model="BAAI/bge-base-en-v1.5"), "its vectors are from fastembed:BAAI/bge-base-en-v1.5, and siftd"),
        (_made_by(backend="remote:ollama"), "its vectors are from remote:ollama:BAAI/bge-small-en-v1.5, and siftd"),
    ],
    ids=[
        *("missing", "a directory", "empty", "garbage", "torn", "v1", "no chunks", "no model", "no dimension"),
        *("odd dimension", "another model", "another backend"),
    ],
)
def test_an_old_vector_file_of_no_use_means_embed_as_before(
    archive: _Archive, tmp_path: Path, write: Callable[[Path, _Archive], None], reason: str
) -> None:
    old, embedder = tmp_path / "embeddings.db", _TextEmbedder()
    write(old, archive)
    before = _sha256(old) if old.is_file() else None
    result = archive.rebuild(tmp_path, embedder, old)
    assert (result.vectors_taken_over, result.vectors_embedded) == (0, 10)
    assert result.old_vectors_note is not None
    assert result.old_vectors_note.startswith(f"no vectors were taken from {old}: {reason}")
    _assert_stored(tmp_path, archive, kept=())
    assert (_sha256(old) if old.is_file() else None) == before


def test_old_vectors_of_another_length_than_the_embedders_are_refused(archive: _Archive, tmp_path: Path) -> None:
    old = _write_old_vectors(tmp_path / "embeddings.db", _all_kept(archive))
    result = archive.rebuild(tmp_path, _TextEmbedder(dim=24), old)
    assert (result.vectors_taken_over, result.vectors_embedded) == (0, 10)
    assert "its vectors have 16 dimensions, and fastembed:BAAI/bge-small-en-v1.5 gives 24" in str(
        result.old_vectors_note
    )


def test_a_run_of_another_models_vectors_anywhere_in_the_file_refuses_it(archive: _Archive, tmp_path: Path) -> None:
    """The sample is spread over the file: vectors made after a change of weights stand together, late in it."""
    rows = _all_kept(archive) * 40
    rows[300:320] = [(t, _fresh(f"another model reads {t}").tobytes()) for t, _ in rows[300:320]]
    result = archive.rebuild(tmp_path, _TextEmbedder(), _write_old_vectors(tmp_path / "embeddings.db", rows))
    assert (result.vectors_taken_over, result.vectors_embedded) == (0, 10)
    assert "of the 64 vectors checked are not what" in str(result.old_vectors_note)


def test_a_locked_old_vector_file_means_embed_as_before(archive: _Archive, tmp_path: Path) -> None:
    old = _write_old_vectors(tmp_path / "embeddings.db", _all_kept(archive))
    open_ro = legacy_reader.open_legacy_ro

    def impatient(path: Path) -> sqlite3.Connection:
        conn = open_ro(path)
        conn.execute("PRAGMA busy_timeout = 0")
        return conn

    with contextlib.closing(sqlite3.connect(old, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        with patch("siftd.legacy.reader.open_legacy_ro", impatient):
            result = archive.rebuild(tmp_path, _TextEmbedder(), old)
    assert (result.vectors_taken_over, result.vectors_embedded) == (0, 10)
    assert "it could not be read (database is locked)" in str(result.old_vectors_note)


def test_old_vectors_still_in_a_running_releases_wal_are_taken(archive: _Archive, tmp_path: Path) -> None:
    old = _write_old_vectors(tmp_path / "embeddings.db", _all_kept(archive)[:4])
    with contextlib.closing(sqlite3.connect(old)) as running:
        running.execute("PRAGMA journal_mode = WAL")
        running.executemany(
            "INSERT INTO chunks VALUES (?, 'c', 'exchange', ?, ?, 1, NULL, '')",
            [(f"late {t}", t, raw) for t, raw in _all_kept(archive)[4:]],
        )
        running.commit()
        wal = Path(f"{old}-wal")
        before = _sha256(old), _sha256(wal)
        result = archive.rebuild(tmp_path, _TextEmbedder(), old)
        assert (_sha256(old), _sha256(wal)) == before
    assert (result.vectors_taken_over, result.vectors_embedded, result.old_vectors_note) == (10, 0, None)
    _assert_stored(tmp_path, archive, kept=archive.texts)


def test_a_file_that_breaks_off_gives_what_was_read_before_it(archive: _Archive, tmp_path: Path) -> None:
    """A page damaged where the sample does not look: what was taken before it stays, the rest is embedded."""
    filler = "a conversation since erased. " * 100  # a row to a page
    whole = _all_kept(archive)
    # The first of each ten is the same text, which is all that the sample looks at.
    rows = [whole[0] if i % 10 == 0 else (f"{i} {filler}", bytes(64)) for i in range(640)]
    rows[1:4], rows[634:] = whole[1:4], whole[4:]
    old = _write_old_vectors(tmp_path / "embeddings.db", rows)
    raw = bytearray(old.read_bytes())
    page = raw.index(f"46 {filler}".encode()) // 4096 * 4096
    raw[page : page + 4096] = b"\xff" * 4096
    old.write_bytes(raw)
    with patch("siftd.index.rebuild.TAKE_OVER_BATCH", 2):
        result = archive.rebuild(tmp_path, _TextEmbedder(), old)
    assert (result.vectors_taken_over, result.vectors_embedded) == (4, 6)
    assert str(result.old_vectors_note).startswith(f"only 4 vectors were taken from {old}: it could not be read (")
    _assert_stored(tmp_path, archive, kept=archive.texts[:4])


def test_an_interrupted_take_over_is_finished_by_the_next_rebuild(archive: _Archive, tmp_path: Path) -> None:
    """Stopped after every durable step in turn: what was taken is not taken or embedded again, and the end is that of
    an uninterrupted run."""
    # Side by side at the head of a long file, so that one of them is in the sample, which is taken first.
    erased = [(f"{i} of a conversation since erased", bytes(64)) for i in range(633)]
    old = _write_old_vectors(tmp_path / "embeddings.db", [*_all_kept(archive)[:7], *erased])
    add = VectorStore.add
    for stop_after, taken in enumerate([1, 2, 4, 6, 7], start=1):  # the sample, then four batches of two
        root = tmp_path / f"stopped after {stop_after}"
        root.mkdir()
        added = []

        def stopping(self: VectorStore, texts: Sequence[str], vectors: np.ndarray) -> int:
            if len(added) == stop_after:
                raise KeyboardInterrupt
            added.append(list(texts))
            return add(self, texts, vectors)

        with patch("siftd.index.rebuild.TAKE_OVER_BATCH", 2):
            with patch.object(VectorStore, "add", stopping), pytest.raises(KeyboardInterrupt):
                archive.rebuild(root, _TextEmbedder(), old)
            assert not (root / "index.db").exists()
            result = archive.rebuild(root, _TextEmbedder(), old)
        assert len({text for texts in added for text in texts}) == taken
        assert (result.vectors_taken_over, result.vectors_embedded) == (7 - taken, 3)
        _assert_stored(root, archive, kept=archive.texts[:7])


def test_an_embedder_that_fails_after_the_take_over_loses_none_of_it(archive: _Archive, tmp_path: Path) -> None:
    old = _write_old_vectors(tmp_path / "embeddings.db", _all_kept(archive)[:7])
    # Call 1 embeds the sample, call 2 the texts the old file lacks.
    result = archive.rebuild(tmp_path, _TextEmbedder(fails_at=2), old)
    assert (result.vectors_taken_over, result.vectors_embedded, result.without_vectors) == (7, 0, 3)
    assert result.vectors_stopped == "the machine went to sleep"
    old.unlink()
    embedder = _TextEmbedder()
    result = archive.rebuild(tmp_path, embedder, old)
    assert (result.vectors_taken_over, result.vectors_embedded, result.old_vectors_note) == (0, 3, None)
    assert sorted(t for call in embedder.calls for t in call) == sorted(archive.texts[7:])


def test_a_first_ingest_takes_old_vectors_over_and_later_ones_leave_the_file_alone(
    archive: _Archive, tmp_path: Path
) -> None:
    old = _write_old_vectors(tmp_path / "embeddings.db", _all_kept(archive)[:7])
    (tmp_path / "vault").mkdir()
    ingest = lambda: update_index(  # noqa: E731
        index_path=tmp_path / "index.db",
        vault_dir=tmp_path / "vault",
        legacy_db=archive.db,
        legacy_vectors=old,
        vectors_dir=tmp_path / "vectors",
        embedder=_TextEmbedder(),
        build_atlas=False,
    )
    first = ingest()
    assert (first.vectors_taken_over, first.vectors_embedded) == (7, 3)
    with patch("siftd.legacy.reader.open_legacy_vectors", side_effect=AssertionError("opened again")):
        again = ingest()
    assert (again.vectors_taken_over, again.vectors_embedded, again.old_vectors_note) == (0, 0, None)


@pytest.mark.parametrize("embeds_first", [True, False])
def test_old_vectors_are_there_as_soon_as_the_new_ones_are_made(
    archive: _Archive, tmp_path: Path, embeds_first: bool
) -> None:
    """They are taken over before what takes long, once, by the run that makes the index or the first that embeds."""
    old = _write_old_vectors(tmp_path / "embeddings.db", _all_kept(archive)[:7])
    (tmp_path / "vault").mkdir()
    idx, shown, embedder = tmp_path / "index.db", [], _TextEmbedder()
    embedder.batch = 1

    def step(what: str, _done: int, _of: int) -> None:
        if what == "making vectors":
            shown.append(get_index_state(idx).without_vectors if idx.exists() else None)

    where = {"index_path": idx, "vault_dir": tmp_path / "vault", "legacy_db": archive.db, "legacy_vectors": old}
    where |= {"vectors_dir": tmp_path / "vectors", "embedder": embedder}
    if not embeds_first:
        update_index(**where, embed_new=False)
    with patch.multiple(Making, LONG=0.0, PORTION=0.0):
        with patch("siftd.legacy.reader.open_legacy_vectors", side_effect=legacy_reader.open_legacy_vectors) as opened:
            done = update_index(**where, step=step)
    assert (done.vectors_taken_over, done.vectors_embedded, opened.call_count) == (7, 3, 1)
    assert shown == [None if embeds_first else 10, 2, 1]


@pytest.mark.parametrize("held", [7, 0])
def test_what_runs_that_embed_nothing_leave_one_that_embeds_makes_up_for(
    archive: _Archive, tmp_path: Path, held: int
) -> None:
    """They send no text anywhere, whether they make the index or bring it up to date. The first run that embeds takes
    over what the old file has, as a first ingest does, and makes the rest. What it made is kept."""
    old = tmp_path / "embeddings.db"
    if held:
        _write_old_vectors(old, _all_kept(archive)[:held])
    embedder = _TextEmbedder()

    def ran(run: Callable[..., RebuildResult], embed_new: bool) -> tuple[int, int, int, int]:
        done = run(
            index_path=tmp_path / "index.db",
            vault_dir=tmp_path / "vault",
            legacy_db=archive.db,
            legacy_vectors=old,
            vectors_dir=tmp_path / "vectors",
            embedder=embedder,
            embed_new=embed_new,
            build_atlas=False,
        )
        embedded = sum(map(len, embedder.calls))
        embedder.calls.clear()
        return done.chunks_with_vectors, done.vectors_taken_over, done.vectors_embedded, embedded

    (tmp_path / "vault").mkdir()
    assert [ran(update_index, False), ran(update_index, False), ran(rebuild_index, False)] == [(0, 0, 0, 0)] * 3
    checked = held  # of the old file's, all are embedded once to see that they are what this embedder makes
    assert ran(update_index, True) == (10, held, 10 - held, checked + 10 - held)
    _assert_stored(tmp_path, archive, kept=archive.texts[:held])
    assert [ran(update_index, True), ran(rebuild_index, False)] == [(10, 0, 0, 0)] * 2


@pytest.mark.parametrize(
    ("backend", "now", "why_not"),
    [
        ("voyage", {}, None),
        ("ollama", {}, None),
        ("ollama", {"query_prefix": "query: ", "api_key": "another"}, None),
        ("ollama", {"document_prefix": "passage: "}, "10 of the 10 vectors checked are not what remote:ollama:m gives"),
        ("ollama", {"model": "n"}, "its vectors are from remote:ollama:m, and siftd embeds with remote:ollama:n"),
        ("custom", {"dimensions": 8}, "its vectors have 16 dimensions, and remote:custom:m gives 8"),
    ],
)
def test_vectors_that_a_provider_made_for_the_old_release_are_not_paid_for_again(
    archive: _Archive, tmp_path: Path, backend: str, now: dict[str, Any], why_not: str | None
) -> None:
    """The old file says who made its vectors and with which model. What it does not say, where that was and with which
    prefix, shows in a sample. While nobody answers who could tell, the index is made without vectors, and none is
    made instead of those that the next run may take."""
    meta = {"backend": f"remote:{backend}", "model": "m", "dimension": "16"}
    old = _write_old_vectors(tmp_path / "embeddings.db", _all_kept(archive), meta)
    with EmbeddingServer(dimension=now.get("dimensions", 16)) as server, patch("siftd.index.embedder.WAITS", (0, 0)):
        said = {"model": "m", "base_url": server.url, "api_key": "k", **now}

        def run(make: Callable[..., RebuildResult]) -> RebuildResult:
            return make(
                index_path=tmp_path / "index.db",
                legacy_db=archive.db,
                legacy_vectors=old,
                vectors_dir=tmp_path / "vectors",
                embedder=RemoteEmbedder.from_settings(EmbedderSettings(backend=backend, **said)),
                build_atlas=False,
            )

        for make, status in ((rebuild_index, 503), (update_index, 401)):
            server.asked.clear()  # it turns down only the first who comes, and that ends the run
            server.answers = lambda nr, _asked, status=status: (status, {}, b"") if status == 503 or nr == 1 else None
            down = run(make)
            assert server.paid == {}
            assert (down.sessions_indexed, down.vectors_embedded, down.vectors_taken_over) == (10, 0, 0)
            assert down.without_vectors == 10 and f"(HTTP {status})" in str(down.vectors_stopped)
        server.answers = lambda _nr, _asked: None
        up = run(update_index)
        assert (up.vectors_stopped, up.without_vectors, up.chunks_with_vectors) == (None, 0, 10)
        if why_not is None:
            assert (up.vectors_taken_over, up.vectors_embedded, up.old_vectors_note) == (10, 0, None)
        else:
            assert (up.vectors_taken_over, up.vectors_embedded) == (0, 10)
            assert str(up.old_vectors_note).startswith(f"no vectors were taken from {old}: {why_not}")
        assert len(server.paid) == 10 and {*server.paid.values()} == {1}  # the sample, or all: here that is the same


def test_the_take_over_holds_a_batch_of_the_old_file_not_the_file(archive: _Archive, tmp_path: Path) -> None:
    """Peak memory does not follow the size of the old file (here 0.6 and 12 MB of conversations since erased)."""
    peaks = []
    for extra in (100, 2000):
        root = tmp_path / str(extra)
        root.mkdir()
        rows = [(f"{i} " + "erased " * 800, bytes(64)) for i in range(extra)]
        old = _write_old_vectors(root / "embeddings.db", [*rows, *_all_kept(archive)])
        del rows
        tracemalloc.start()
        try:
            assert archive.rebuild(root, _TextEmbedder(), old).vectors_taken_over == 10
            peaks.append(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()
    assert peaks[1] - peaks[0] < 1_000_000, peaks


def test_copy_legacy_holds_what_is_committed_and_copies_again_only_when_it_has_to(tmp_path: Path) -> None:
    """The old release may still be writing: rows only in its write-ahead log are copied, and open ones are not. A copy
    that was cut short is made again, and an empty or damaged database takes the place of none."""
    db, target = tmp_path / "siftd.db", tmp_path / "backup" / "siftd.db"
    _seed_basic_v16(db)
    with contextlib.closing(sqlite3.connect(db, isolation_level=None)) as writer:
        writer.execute("PRAGMA journal_mode = WAL")
        writer.execute("CREATE TABLE late (x)")
        writer.execute("INSERT INTO late VALUES ('committed')")
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("INSERT INTO late VALUES ('open')")
        assert copy_legacy(db, target) == "copied"
        with contextlib.closing(open_legacy_ro(target)) as copy:
            assert [tuple(row) for row in copy.execute("SELECT x FROM late")] == [("committed",)]
        assert [s.legacy_id for s in read_legacy_db(target)] == [s.legacy_id for s in read_legacy_db(db)]
        assert copy_legacy(db, target) == "current"
        assert copy_legacy(db, target, anew=True) == "copied"
        writer.execute("COMMIT")
        assert copy_legacy(db, target) == "copied"
        with contextlib.closing(open_legacy_ro(target)) as copy:
            assert copy.execute("SELECT count(*) FROM late").fetchone()[0] == 2
    whole, times = target.read_bytes(), target.stat()
    for cut in (b"", whole[:50], whole[: len(whole) // 2]):
        target.write_bytes(cut)
        os.utime(target, ns=(times.st_atime_ns, times.st_mtime_ns))
        assert copy_legacy(db, target) == "copied" and target.read_bytes() == whole
    db.write_bytes(b"")
    assert copy_legacy(db, target) == "empty"
    db.write_bytes(b"no database " * 100)
    with pytest.raises(LegacyCopyError, match=str(db)):
        copy_legacy(db, target)
    assert target.read_bytes() == whole and [p.name for p in target.parent.iterdir()] == ["siftd.db"]
