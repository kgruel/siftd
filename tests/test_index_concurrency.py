"""Concurrent read vs atomic swap vs tag mutation tests matching specs/index_swap.spock."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from harnesslog.decoders import claude_code
from harnesslog.tree import ContentBlock, Conversation, Prompt, Response, Usage
from rawcask import Vault

from siftd.annotations import append_annotation, read_annotations
from siftd.capture import HostFacts, capture_source
from siftd.ids import canonical_sid, session_id, session_ref
from siftd.index.builder import apply_tag_mutation, rebuild_index, update_index
from siftd.index.query import (
    IndexBusyError,
    IndexUnavailableError,
    get_conversation_detail,
    get_health,
    get_stats,
    list_conversations,
    search_index,
)
from siftd.index.schema import finalize_and_swap_index, open_index_ro
from siftd.legacy.reader import LegacySession


def _make_sessions(count: int) -> list[LegacySession]:
    out: list[LegacySession] = []
    for i in range(count):
        ts = f"2026-05-0{1 + (i % 8)}T12:00:0{i % 10}Z"
        conv = Conversation(
            harness="claude_code",
            external_id=f"claude_code::conc-{i}",
            workspace_path="/work/conc",
            started_at=ts,
            ended_at=ts,
            prompts=[
                Prompt(
                    external_id=f"p-{i}",
                    timestamp=ts,
                    content=[ContentBlock("text", {"text": f"Concurrent swap verification session {i}"})],
                    responses=[
                        Response(
                            external_id=f"r-{i}",
                            timestamp=ts,
                            model="claude-sonnet-4-5-20250929",
                            provider="anthropic",
                            usage=Usage(input_tokens=200, output_tokens=80),
                            content=[ContentBlock("text", {"text": f"Ack concurrent session {i}"})],
                        )
                    ],
                )
            ],
        )
        out.append(
            LegacySession(
                legacy_id=f"01CNC{i:021d}",
                harness="claude_code",
                harness_source="anthropic",
                conversation=conv,
                owners=("alice",),
            )
        )
    return out


def test_concurrent_readers_swaps_and_tag_mutations(tmp_path: Path) -> None:
    """Readers, atomic rebuild swaps, and multi-device tag writes satisfy specs/index_swap.spock."""
    idx = tmp_path / "index.db"
    ann_dir = tmp_path / "annotations"
    legacy_db = tmp_path / "legacy.db"
    legacy_db.write_bytes(b"stub")
    sessions = _make_sessions(6)
    target_sid = session_id(
        session_ref("claude_code", canonical_sid("claude_code", sessions[0].conversation.external_id))
    )

    with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions)):
        rebuild_index(index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, build_atlas=False)

    stop = threading.Event()
    errors: list[BaseException] = []
    reads_done = [0]

    def _reader() -> None:
        try:
            while not stop.is_set():
                rows = list_conversations(idx, n=20)["conversations"]
                assert len(rows) == 6
                det = get_conversation_detail(idx, target_sid)
                assert det is not None and det["conversation"]["id"] == target_sid
                st = get_stats(idx)
                assert st["counts"]["conversations"] == 6
                sr = search_index(idx, "Concurrent", mode="fts")
                assert sr["result_count"] >= 1
                assert get_health(idx)["status"] == "ok"
                reads_done[0] += 1
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    def _tag_writer(device: str, prefix: str, n_tags: int) -> None:
        try:
            for k in range(n_tags):
                res = apply_tag_mutation(
                    index_path=idx,
                    annotations_dir=ann_dir,
                    device=device,
                    actor=f"actor-{device}",
                    action="apply",
                    entity_id=target_sid,
                    tags=[f"{prefix}-{k}"],
                )
                assert res["action"] == "apply"
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    def _rebuilder() -> None:
        try:
            for _ in range(5):
                rebuild_index(index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, build_atlas=False)
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions)):
        readers = [threading.Thread(target=_reader) for _ in range(3)]
        writers = [
            threading.Thread(target=_tag_writer, args=("dev-a", "ta", 10)),
            threading.Thread(target=_tag_writer, args=("dev-b", "tb", 10)),
        ]
        rebuilder = threading.Thread(target=_rebuilder)

        for t in [*readers, *writers, rebuilder]:
            t.start()
        for t in [*writers, rebuilder]:
            t.join(timeout=30)
        stop.set()
        for t in readers:
            t.join(timeout=15)

    assert not errors, f"concurrent errors: {errors!r}"
    assert reads_done[0] > 0

    # Zero sidecars left beside index.db (delete_mode_no_sidecars)
    for suffix in ("-wal", "-shm", "-journal"):
        assert not Path(f"{idx}{suffix}").exists()
    assert not list(tmp_path.glob(f".{idx.name}.*.staging"))

    # Every committed tag is durable AND present in live index (no_committed_tag_lost)
    expected_tags = {f"ta-{k}" for k in range(10)} | {f"tb-{k}" for k in range(10)}
    durable_tags = {ev.tag for ev in read_annotations(ann_dir) if ev.state == "present"}
    assert expected_tags <= durable_tags

    live_det = get_conversation_detail(idx, target_sid)
    assert live_det is not None
    assert expected_tags <= set(live_det["conversation"]["tags"])

    conn = open_index_ro(idx)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def test_pre_swap_replay_preserves_mid_rebuild_tag(tmp_path: Path) -> None:
    """A tag appended after staging starts and before swap lock is replayed before os.replace."""
    idx = tmp_path / "index.db"
    ann_dir = tmp_path / "annotations"
    legacy_db = tmp_path / "legacy.db"
    legacy_db.write_bytes(b"stub")
    sessions = _make_sessions(2)
    cref = session_ref("claude_code", canonical_sid("claude_code", sessions[0].conversation.external_id))
    sid = session_id(cref)

    with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions)):
        rebuild_index(index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, build_atlas=False)

    def _injecting_swap(staged_conn, staged_path, target_path, *, on_before_swap=None):
        # Simulate a concurrent writer committing a tag while staging was being built,
        # right before finalize_and_swap_index acquires index_write_lock and calls on_before_swap.
        append_annotation(ann_dir, "laptop", target=cref, tag="mid-rebuild-tag", state="present", by="alice")
        finalize_and_swap_index(staged_conn, staged_path, target_path, on_before_swap=on_before_swap)

    with (
        patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions)),
        patch("siftd.index.builder.finalize_and_swap_index", side_effect=_injecting_swap),
    ):
        res = rebuild_index(index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, build_atlas=False)

    assert res.annotations_applied == 1
    det = get_conversation_detail(idx, sid)
    assert det is not None and "mid-rebuild-tag" in det["conversation"]["tags"]


def test_error_mapping_unavailable_and_busy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing, corrupt, uninitialized, and busy SQLite states map to IndexUnavailableError / IndexBusyError."""
    missing = tmp_path / "nope.db"
    with pytest.raises(IndexUnavailableError):
        list_conversations(missing)
    with pytest.raises(IndexUnavailableError):
        apply_tag_mutation(
            index_path=missing,
            annotations_dir=tmp_path / "ann",
            device="d",
            actor="a",
            action="apply",
            entity_id="s_1",
            tags=["t"],
        )

    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"not a sqlite database at all")
    with pytest.raises(IndexUnavailableError):
        list_conversations(corrupt)

    empty_db = tmp_path / "empty.db"
    conn = sqlite3.connect(empty_db)
    conn.close()
    with pytest.raises(IndexUnavailableError):
        list_conversations(empty_db)

    # Simulate SQLITE_BUSY from schema.open_index_ro
    def _raise_busy(_path: Path):
        exc = sqlite3.OperationalError("database is locked")
        exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise exc

    monkeypatch.setattr("siftd.index._db.open_index_ro", _raise_busy)
    with pytest.raises(IndexBusyError):
        list_conversations(empty_db)


def _write_cc_session(path: Path, sid: str, text: str, ts: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    records = [
        {
            "type": "user",
            "sessionId": sid,
            "cwd": "/work/conc",
            "timestamp": ts,
            "uuid": f"{sid}-u0",
            "message": {"role": "user", "content": [{"type": "text", "text": text}]},
        },
        {
            "type": "assistant",
            "sessionId": sid,
            "cwd": "/work/conc",
            "timestamp": ts,
            "uuid": f"{sid}-a0",
            "message": {
                "id": f"{sid}-m0",
                "role": "assistant",
                "model": "claude-sonnet-4-5-20250929",
                "content": [{"type": "text", "text": f"Reply for {text}"}],
                "usage": {"input_tokens": 120, "output_tokens": 40},
            },
        },
    ]
    path.write_bytes(b"".join(json.dumps(r).encode("utf-8") + b"\n" for r in records))
    return path


def test_concurrent_readers_tag_mutations_and_incremental_updates(tmp_path: Path) -> None:
    """Concurrent readers, ``apply_tag_mutation``, and ``update_index`` leave DELETE mode, zero sidecars,
    zero lost tags, and intact SQLite."""
    idx = tmp_path / "index.db"
    vault_dir = tmp_path / "vault"
    ann_dir = tmp_path / "annotations"
    logs_dir = tmp_path / "logs"

    seed_vault = Vault(vault_dir, "laptop")
    for i in range(4):
        sid_raw = f"conc-seed-{i}"
        log = _write_cc_session(
            logs_dir / f"{sid_raw}.jsonl", sid_raw, f"Incremental seed session {i}", f"2026-05-0{i + 1}T10:00:00Z"
        )
        capture_source(seed_vault, claude_code.HARNESS, log, host_facts=HostFacts(), force=True)

    rebuild_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
    target_sid = session_id(session_ref("claude_code", "conc-seed-0"))

    stop = threading.Event()
    errors: list[BaseException] = []
    reads_done = [0]

    def _reader() -> None:
        try:
            while not stop.is_set():
                rows = list_conversations(idx, n=50)["conversations"]
                assert len(rows) >= 4
                det = get_conversation_detail(idx, target_sid)
                assert det is not None and det["conversation"]["id"] == target_sid
                assert get_stats(idx)["counts"]["conversations"] >= 4
                assert search_index(idx, "Incremental", mode="fts")["result_count"] >= 1
                assert get_health(idx)["status"] == "ok"
                reads_done[0] += 1
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    def _tag_writer(device: str, prefix: str, n_tags: int) -> None:
        try:
            for k in range(n_tags):
                res = apply_tag_mutation(
                    index_path=idx,
                    annotations_dir=ann_dir,
                    device=device,
                    actor=f"actor-{device}",
                    action="apply",
                    entity_id=target_sid,
                    tags=[f"{prefix}-{k}"],
                )
                assert res["action"] == "apply"
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    def _updater() -> None:
        try:
            v = Vault(vault_dir, "laptop")
            for k in range(6):
                sid_raw = f"conc-inc-{k}"
                log = _write_cc_session(
                    logs_dir / f"{sid_raw}.jsonl",
                    sid_raw,
                    f"Incremental added session {k}",
                    f"2026-05-1{k}T12:00:00Z",
                )
                capture_source(v, claude_code.HARNESS, log, host_facts=HostFacts(), force=True)
                update_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    readers = [threading.Thread(target=_reader) for _ in range(3)]
    writers = [
        threading.Thread(target=_tag_writer, args=("dev-a", "ia", 10)),
        threading.Thread(target=_tag_writer, args=("dev-b", "ib", 10)),
    ]
    updater = threading.Thread(target=_updater)

    for t in [*readers, *writers, updater]:
        t.start()
    for t in [*writers, updater]:
        t.join(timeout=30)
    stop.set()
    for t in readers:
        t.join(timeout=15)

    assert not errors, f"concurrent errors: {errors!r}"
    assert reads_done[0] > 0

    for suffix in ("-wal", "-shm", "-journal"):
        assert not Path(f"{idx}{suffix}").exists()
    assert not list(tmp_path.glob(f".{idx.name}.*.staging"))

    expected_tags = {f"ia-{k}" for k in range(10)} | {f"ib-{k}" for k in range(10)}
    assert expected_tags <= {ev.tag for ev in read_annotations(ann_dir) if ev.state == "present"}
    live_det = get_conversation_detail(idx, target_sid)
    assert live_det is not None and expected_tags <= set(live_det["conversation"]["tags"])
    assert len(list_conversations(idx, n=50)["conversations"]) == 10

    conn = open_index_ro(idx)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()
