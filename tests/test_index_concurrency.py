"""Concurrent read vs atomic swap vs in-place update/tag mutation and SIGKILL crash-safety tests."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import functools
import itertools
import json
import os
import re
import resource
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import threading
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any
from unittest.mock import patch

import platmap
import pytest
from faceplate import Unavailable
from ftsvec import EmbedderUnavailable, VectorStore
from harnesslog.decoders import claude_code
from harnesslog.tree import ContentBlock, Conversation, Prompt, Response, Usage
from hypothesis import example, given, settings
from hypothesis import strategies as st
from rawcask import Address, Vault, VaultError
from test_index_oracle import assert_indexes_equal
from verify.helpers import DeterministicHashEmbedder, HeldBuild, build_rich_v16_db, damage_account

from siftd.annotations import append_annotation, read_annotations
from siftd.capture import HostFacts, capture_source, erase_source
from siftd.ids import canonical_sid, session_id, session_ref
from siftd.index import FOLD_VERSION, NewerIndexError, reading
from siftd.index import schema as idx_schema
from siftd.index.embedder import Making
from siftd.index.query import (
    IndexBusyError,
    IndexUnavailableError,
    get_atlas,
    get_conversation_detail,
    get_health,
    get_index_state,
    get_related,
    get_stats,
    get_stats_economy,
    list_conversations,
    list_tags,
    list_workspaces,
    search_index,
)
from siftd.index.rebuild import rebuild_index
from siftd.index.schema import (
    INDEX_SCHEMA_VERSION,
    NotAnIndexError,
    finalize_and_swap_index,
    open_index_ro,
    open_index_rw,
    read_schema_version,
    refuse_early,
)
from siftd.index.tagmut import apply_tag_mutation, say_project
from siftd.index.tags import TagFilter
from siftd.index.update import make_due_survey, require_stores, update_index
from siftd.legacy.reader import (
    LegacySession,
    LegacyVectorsError,
    open_legacy_vectors,
    read_legacy_db,
    read_legacy_watermark,
)
from siftd.legacy.rows import RowsError, open_old_database, still_in_old_database
from siftd.paths import account_dirs, index_lock_path
from siftd.surface.ops import translate_error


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
        patch("siftd.index.schema.finalize_and_swap_index", side_effect=_injecting_swap),
    ):
        res = rebuild_index(index_path=idx, annotations_dir=ann_dir, legacy_db=legacy_db, build_atlas=False)

    assert res.annotations_applied == 1
    det = get_conversation_detail(idx, sid)
    assert det is not None and "mid-rebuild-tag" in det["conversation"]["tags"]


#: What makes an index, and what it calls once it has read everything and written nothing that stands.
_MAKERS = pytest.mark.parametrize(
    ("make", "seam"),
    [
        (rebuild_index, "siftd.index.schema.finalize_and_swap_index"),
        (update_index, "siftd.index.schema.index_write_lock"),
    ],
)


@_MAKERS
def test_a_tag_on_an_empty_conversation_that_changes_meanwhile_counts_at_the_next_ingest(
    tmp_path: Path, make: Callable[..., Any], seam: str
) -> None:
    """Only a tag lists a conversation with nothing in it. The next ingest does that in place."""
    idx, oracle, tags = tmp_path / "index.db", tmp_path / "oracle.db", tmp_path / "annotations"
    vault = Vault(tmp_path / "vault", "laptop")
    where: dict[str, Any] = {"vault_dir": vault.root, "annotations_dir": tags, "build_atlas": False}
    refs = {sid: session_ref("claude_code", sid) for sid in ("loses", "gains", "says")}

    def capture(sid: str, said: str) -> None:
        log = _write_cc_session(tmp_path / f"{sid}.jsonl", sid, said, "2026-04-02T10:00:00Z")
        if sid != "says":
            log.write_bytes(log.read_bytes().splitlines(keepends=True)[0])
        capture_source(vault, claude_code.HARNESS, log, force=True)

    for sid in ("loses", "gains"):
        capture(sid, "<command-name>/clear</command-name>")
    append_annotation(tags, "laptop", target=refs["loses"], tag="keep", state="present", by="ada")
    rebuild_index(index_path=idx, **where)

    def listed() -> set[str]:
        return {row["id"] for row in list_conversations(idx)["conversations"]}

    assert listed() == {session_id(refs["loses"])}
    capture("says", "Hold the lease")
    goes_on = getattr(idx_schema, seam.rpartition(".")[2])

    def meanwhile(*args: Any, **kwargs: Any) -> Any:
        append_annotation(tags, "laptop", target=refs["loses"], tag="keep", state="absent", by="ada")
        append_annotation(tags, "laptop", target=refs["gains"], tag="keep", state="present", by="ada")
        return goes_on(*args, **kwargs)

    with patch(seam, side_effect=meanwhile):
        make(index_path=idx, **where)
    assert listed() == {session_id(refs["loses"]), session_id(refs["says"])}
    stood = idx.stat().st_ino
    update_index(index_path=idx, **where)
    assert listed() == {session_id(refs["gains"]), session_id(refs["says"])}
    assert idx.stat().st_ino == stood
    rebuild_index(index_path=oracle, **where)
    assert_indexes_equal(idx, oracle)


@pytest.mark.parametrize("whole", [rebuild_index, update_index])
@pytest.mark.parametrize("what", ["erased", "captured and erased", "an account that went", "siftd.db was put away"])
def test_what_an_ingest_took_off_does_not_come_back_with_a_build_that_began_before_it(
    tmp_path: Path, whole: Callable[..., Any], what: str
) -> None:
    """Somebody was told that it is gone. The whole index is made in minutes, a rebuild's or an ingest's that finds an
    index of another version, and what it had read by then is older than what stands."""
    accounts, idx, oracle = tmp_path / "accounts", tmp_path / "index.db", tmp_path / "oracle.db"
    own, ada = Vault(tmp_path / "vault", "laptop"), Vault(account_dirs(accounts, "ada")[0], "laptop")
    old = tmp_path / "siftd.db"
    where: dict[str, Any] = {"vault_dir": own.root, "accounts_dir": accounts, "legacy_db": old, "build_atlas": False}
    if what == "siftd.db was put away":
        build_rich_v16_db(old)

    def capture(vault: Vault, sid: str) -> Address:
        log = _write_cc_session(tmp_path / f"{sid}.jsonl", sid, "Hold the lease", "2026-04-02T10:00:00Z")
        return Address("laptop", capture_source(vault, claude_code.HARNESS, log, force=True).source)

    said = [capture(own, sid) for sid in ("one", "two", "three")]
    account_dirs(accounts, "bob")[0].mkdir(parents=True)
    rebuild_index(index_path=idx, **where)
    if what == "an account that went":
        capture(ada, "hers")
    elif what == "captured and erased":
        said.append(capture(own, "late"))
        update_index(index_path=idx, **where)
    if whole is update_index:
        with contextlib.closing(open_index_rw(idx, ensure_schema=False)) as conn, conn:
            conn.execute("UPDATE index_meta SET value = '0' WHERE key = 'fold_version'")

    build = HeldBuild(lambda: whole(index_path=idx, **where))
    rebuild_index(index_path=idx, **where)
    if what == "an account that went":
        shutil.rmtree(ada.root.parent)
    elif what == "siftd.db was put away":
        old.unlink()
        rebuild_index(index_path=idx, **where)
    else:
        erase_source(own, said[-1], reason="made up")
    update_index(index_path=idx, **where)
    told = {row["id"] for row in list_conversations(idx)["conversations"]}
    made = build.go_on()
    assert {row["id"] for row in list_conversations(idx)["conversations"]} == told
    assert made.sessions_indexed == len(told) == (2 if what == "erased" else 3)
    rebuild_index(index_path=oracle, **where)
    assert_indexes_equal(idx, oracle)
    stood = idx.stat().st_ino
    update_index(index_path=idx, **where)
    assert idx.stat().st_ino == stood


def _is_held(idx: Path) -> bool:
    with index_lock_path(idx).open("r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def test_a_rebuild_ends_however_steadily_the_index_changes_and_an_erasure_waits_for_no_more_than_an_update(
    tmp_path: Path,
) -> None:
    """Each time it is told what has changed, something else is erased. The last time that waits, for this one update,
    which has no vectors made for what comes in just then: they follow. The logs that are as they were are read once."""
    idx, oracle, vault = tmp_path / "index.db", tmp_path / "oracle.db", Vault(tmp_path / "vault", "laptop")
    where: dict[str, Any] = {"vault_dir": vault.root, "annotations_dir": tmp_path / "tags", "build_atlas": False}

    def embeds() -> None:
        assert rounds[-1:] != ["held"], "somebody waits for this"

    def say(name: str, said: str) -> None:
        log = _write_cc_session(tmp_path / f"{name}.jsonl", name, said, "2026-04-02T10:00:00Z")
        capture_source(vault, claude_code.HARNESS, log, force=True)

    where |= {"vectors_dir": tmp_path / "vectors", "embedder": _WhileMade(embeds)}
    for i in range(8):
        say(f"s{i}", "Hold the lease")
    left = [Address("laptop", f"claude_code/s{i}") for i in range(4)]
    rounds: list[str] = []
    waiting: list[Any] = []

    def erase() -> None:
        erase_source(vault, left.pop(), reason="made up")
        update_index(index_path=idx, **where)

    def telling(**inputs: Any) -> Any:
        if "stands_at" not in inputs:  # it goes on with the vectors
            return update_index(**inputs)
        rounds.append("held" if _is_held(idx) else "beside")
        if rounds[-1] == "held":
            say("late", "Renew the lease")
        told = update_index(**inputs)
        if rounds[-1] == "beside":
            erase()
        else:
            waiting.append(others.submit(erase))
            rounds.append("let go")
        return told

    rebuild_index(index_path=idx, **where)
    build = HeldBuild(lambda: rebuild_index(index_path=idx, **where))
    erase()
    with ThreadPoolExecutor(1) as others, patch("siftd.index.update.update_index", side_effect=telling):
        made = build.go_on()
        waiting[0].result(timeout=30)
    assert (rounds, left) == (["beside", "beside", "held", "let go"], [])
    assert (made.vectors_stopped, made.without_vectors) == (None, 0) and made.sessions_indexed in (5, 6)
    assert update_index(index_path=idx, **where).sessions_indexed == 5
    rebuild_index(index_path=oracle, **where)
    assert_indexes_equal(idx, oracle)


def test_an_index_that_nobody_can_bring_up_to_date_is_made_anew_and_after_three_times_left_as_it_stands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """New prices are for a whole build alone, and here somebody sets them each time one was made with the old."""
    vault_dir, ann_dir, _logs, idx, _sources = _seed_kill_corpus(tmp_path, count=2)
    where: dict[str, Any] = {"vault_dir": vault_dir, "annotations_dir": ann_dir, "build_atlas": False}
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    prices = tmp_path / "config" / "siftd" / "pricing.toml"
    prices.parent.mkdir(parents=True)
    rises: list[int] = []

    def meanwhile(*args: Any, **kwargs: Any) -> None:
        if len(rises) < often:
            rises.append(len(rises) + 1)
            prices.write_text(
                f'[[price]]\nmodel = "claude-sonnet-4-5-20250929"\nprovider = "anthropic"\n'
                f"input_per_mtok = {rises[-1]}\noutput_per_mtok = 1\n"
            )
            with patch("siftd.index.schema.finalize_and_swap_index", finalize_and_swap_index):
                rebuild_index(index_path=idx, **where)
        finalize_and_swap_index(*args, **kwargs)

    for often in (2, 5):
        with patch("siftd.index.schema.finalize_and_swap_index", side_effect=meanwhile):
            if often == 2:
                assert rebuild_index(index_path=idx, **where).sessions_indexed == 2
            else:
                with pytest.raises(IndexBusyError, match="as it was left"):
                    rebuild_index(index_path=idx, **where)
        rebuild_index(index_path=tmp_path / "oracle.db", **where)
        assert_indexes_equal(idx, tmp_path / "oracle.db")
    assert rises == [1, 2, 3, 4, 5]


def test_the_counts_of_an_answer_are_all_of_one_moment(tmp_path: Path) -> None:
    """Another run takes in more, at each point in turn where this one opens the index. It has nothing to do itself, and
    counts what was there before, or what is there after, and never some of either."""
    idx, vault = tmp_path / "index.db", Vault(tmp_path / "vault", "laptop")
    where: dict[str, Any] = {"vault_dir": vault.root, "build_atlas": False}

    def capture(n: int) -> None:
        for sid, said in ((f"says-{n}", "Hold the lease"), (f"quiet-{n}", "<command-name>/clear</command-name>")):
            log = _write_cc_session(tmp_path / f"{sid}.jsonl", sid, said, "2026-04-02T10:00:00Z")
            if sid.startswith("quiet"):  # and nobody answers it, so nothing is in it
                log.write_bytes(log.read_bytes().splitlines(keepends=True)[0])
            capture_source(vault, claude_code.HARNESS, log, force=True)

    capture(0)
    rebuild_index(index_path=idx, **where)
    points, there = 0, 1
    while True:
        opened: list[Path] = []

        def meanwhile(path: Path, opened: list[Path] = opened, at: int = points) -> sqlite3.Connection:
            opened.append(path)
            if len(opened) == at + 1:
                capture(there)
                with patch("siftd.index.schema.open_index_ro", open_index_ro):
                    update_index(index_path=idx, **where)
            return open_index_ro(path)

        with patch("siftd.index.schema.open_index_ro", side_effect=meanwhile):
            told = update_index(index_path=idx, **where)
        if len(opened) <= points:
            break
        counts = {told.sessions_indexed, told.from_vault, sum(told.not_indexed.values())}
        assert counts in ({there}, {there + 1}), points
        points, there = points + 1, there + 1
    assert points >= 2


@pytest.mark.parametrize("others", [1, 3], ids=["one other run", "others each time"])
def test_an_update_that_another_run_was_faster_than_begins_anew(tmp_path: Path, others: int) -> None:
    """It changes what is left to change, and makes the whole index only where the others do not let it get that far."""
    idx, oracle, vault = tmp_path / "index.db", tmp_path / "oracle.db", Vault(tmp_path / "vault", "laptop")
    where: dict[str, Any] = {"vault_dir": vault.root, "build_atlas": False}
    to_come, goes_on = list(range(others)), idx_schema.index_write_lock

    def capture(sid: str) -> None:
        log = _write_cc_session(tmp_path / f"{sid}.jsonl", sid, f"Hold {sid}", "2026-04-02T10:00:00Z")
        capture_source(vault, claude_code.HARNESS, log, force=True)

    def meanwhile(path: Path) -> Any:
        if to_come:
            capture(f"theirs-{len(to_come)}")
            with patch("siftd.index.schema.index_write_lock", goes_on):
                update_index(index_path=idx, **where)
            capture(f"after-{to_come.pop()}")
        return goes_on(path)

    capture("first")
    rebuild_index(index_path=idx, **where)
    capture("mine")
    with idx.open("rb") as stood:  # held, so that no other file is given its number
        with patch("siftd.index.schema.index_write_lock", side_effect=meanwhile):
            assert update_index(index_path=idx, **where).sessions_indexed == 2 + 2 * others
        assert os.path.samestat(os.fstat(stood.fileno()), idx.stat()) is (others == 1)
    rebuild_index(index_path=oracle, **where)
    assert_indexes_equal(idx, oracle)


@pytest.mark.parametrize("newer", ["fold", "prices", "logs"])
@pytest.mark.parametrize("make", [update_index, rebuild_index])
def test_an_index_that_a_newer_siftd_puts_there_meanwhile_is_not_replaced(
    tmp_path: Path, make: Callable[..., Any], newer: str
) -> None:
    """Whether an update finds it when it is to write, or a rebuild after minutes. One with the same tables is read as
    before; only one that has other things in them is not tagged."""
    idx, vault, tags = tmp_path / "index.db", Vault(tmp_path / "vault", "laptop"), tmp_path / "tags"
    where: dict[str, Any] = {"index_path": idx, "vault_dir": vault.root, "annotations_dir": tags, "build_atlas": False}
    log = _write_cc_session(tmp_path / "one.jsonl", "one", "Hold the lease", "2026-04-02T10:00:00Z")
    capture_source(vault, claude_code.HARNESS, log, force=True)
    rebuild_index(**where)
    with contextlib.closing(open_index_ro(idx)) as conn:
        stamp = json.loads(conn.execute("SELECT value FROM index_meta WHERE key = 'build_stamp'").fetchone()[0])
    meta: dict[str, Any] = {"made_by": json.dumps({"siftd": "99.1", "harnesslog": "99.1"})}
    if newer == "fold":
        meta["fold_version"] = FOLD_VERSION + 1
    else:
        stamp |= {"pricing_digest": "others"} if newer == "prices" else {"harness_versions": {"ir": 99}}
        meta["build_stamp"] = json.dumps(stamp)
    log.write_bytes(log.read_bytes() + log.read_bytes().splitlines(keepends=True)[-1])
    capture_source(vault, claude_code.HARNESS, log, force=True)
    goes_on = idx_schema.index_write_lock

    def meanwhile(path: Path) -> Any:
        if path == idx:
            _made_by_another(idx, **meta)
        return goes_on(path)

    with patch("siftd.index.schema.index_write_lock", side_effect=meanwhile):
        with pytest.raises(NewerIndexError, match="newer harnesslog" if newer == "logs" else "newer siftd"):
            make(**where)
    for again in (update_index, rebuild_index):
        with pytest.raises(NewerIndexError, match=r"99\.1, and this is"):
            again(**where)
    (row,) = list_conversations(idx)["conversations"]
    tag: dict[str, Any] = {"index_path": idx, "annotations_dir": tags, "device": "d", "actor": "a", "tags": ["t"]}
    with pytest.raises(NewerIndexError) if newer == "fold" else contextlib.nullcontext():
        apply_tag_mutation(**tag, action="apply", entity_id=row["id"])
    rebuild_index(**where, over_newer=True)
    update_index(**where)


@_MAKERS
def test_an_account_that_breaks_once_it_was_read_is_left_out_whole(
    tmp_path: Path, make: Callable[..., Any], seam: str
) -> None:
    """The tag logs are read a last time under the lock, when everything else of the account is in place."""
    accounts, idx, oracle = tmp_path / "accounts", tmp_path / "index.db", tmp_path / "oracle.db"
    vaults = {name: Vault(account_dirs(accounts, name)[0], "laptop") for name in ("ada", "bob")}

    def capture(sid: str) -> None:
        log = _write_cc_session(tmp_path / f"{sid}.jsonl", sid, "Hold the lease", "2026-04-02T10:00:00Z")
        for vault in vaults.values():
            capture_source(vault, claude_code.HARNESS, log, force=True)

    capture("one")
    rebuild_index(index_path=idx, accounts_dir=accounts, build_atlas=False)
    capture("two")
    goes_on = getattr(idx_schema, seam.rpartition(".")[2])
    mends: list[Callable[[], None]] = []

    def breaking(*args: Any, **kwargs: Any) -> Any:
        if not mends:
            mends.append(damage_account(accounts, "bob", "tag log"))
        return goes_on(*args, **kwargs)

    with patch(seam, side_effect=breaking):
        made = make(index_path=idx, accounts_dir=accounts, build_atlas=False)
    assert made.accounts_left_out.keys() == {"bob"}
    assert {row["owner"] for row in list_conversations(idx)["conversations"]} == {"ada"}
    rebuild_index(index_path=oracle, accounts_dir=accounts, build_atlas=False)
    assert_indexes_equal(idx, oracle)
    mends[0]()
    for index, again in ((idx, update_index), (oracle, rebuild_index)):
        again(index_path=index, accounts_dir=accounts, build_atlas=False)
    assert_indexes_equal(idx, oracle)


def _stuck(vault: Vault, source: str) -> Path:
    """Make a captured log one whose reader never comes back: a pipe nobody writes to stands where its text was, which
    is put aside."""
    (chunk,) = vault.generation(Address(vault.device, source)).chunks
    packed = vault.root / "chunks" / chunk.sha256[:2] / f"{chunk.sha256}.zst"
    packed.rename(packed.with_suffix(".aside"))
    os.mkfifo(packed)
    return packed


def _kill_reader_at(pipe: Path) -> None:
    """Kill the process that reads logs for this one once it is at ``pipe``, as a machine short of memory does."""
    with pipe.open("wb"):
        listed = subprocess.run(["ps", "-axo", "pid=,ppid=,args="], capture_output=True, text=True, check=True).stdout
        (reader,) = re.findall(rf"^ *(\d+) +{os.getpid()} .*siftd\.index\.reading", listed, re.MULTILINE)
        os.kill(int(reader), signal.SIGKILL)


@pytest.mark.parametrize("make", [rebuild_index, update_index])
@pytest.mark.parametrize("fate", ["out-of-time", "died", *(["MemoryError"] if sys.platform == "linux" else [])])
def test_a_log_whose_reader_does_not_come_back_costs_only_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make: Callable[..., Any], fate: str
) -> None:
    """The run goes on with the logs after it, and with everybody else's. What only took too long may do better on
    another day, and is tried then; the same day nobody waits for it again but whoever asks for a rebuild."""
    accounts, idx = tmp_path / "accounts", tmp_path / "index.db"
    vaults = {name: Vault(account_dirs(accounts, name)[0], "laptop") for name in ("ada", "bob")}
    where: dict[str, Any] = {"index_path": idx, "accounts_dir": accounts, "build_atlas": False}
    more = {"ada": ("a", "z"), "bob": ("a", "k", "z")}

    def capture(name: str, sid: str, text: str = "Hold the lease") -> str:
        log = _write_cc_session(tmp_path / name / f"{sid}.jsonl", sid, text, "2026-04-02T10:00:00Z")
        return capture_source(vaults[name], claude_code.HARNESS, log, force=True).source

    capture("ada", "first")
    rebuild_index(**where)
    captured = {(name, sid): capture(name, sid) for name, sids in more.items() for sid in sids}
    source, pipe = captured["bob", "k"], None
    if fate == "MemoryError":
        source = capture("bob", "k", "word " * 1_000_000)
        monkeypatch.setattr("siftd.index.reading.MEMORY_SHARE", (130 << 20) / reading.machine_memory())
    else:
        pipe = _stuck(vaults["bob"], source)
        monkeypatch.setattr("siftd.index.reading.PATIENCE", 3.0 if fate == "out-of-time" else 600.0)
    if fate == "died":
        threading.Thread(target=_kill_reader_at, args=(pipe,), daemon=True).start()
    made = make(**where)

    def listed() -> set[tuple[str, str]]:
        return {(row["owner"], row["id"]) for row in list_conversations(idx)["conversations"]}

    held = {(name, sid) for name, sid in captured if (name, sid) != ("bob", "k")} | {("ada", "first")}
    expected = {(name, session_id(session_ref("claude_code", sid), account=name)) for name, sid in held}
    assert listed() == expected
    assert [(log.owner, log.at.source, log.kind) for log in made.unread] == [("bob", source, fate)]
    assert not list(tmp_path.glob(".index.db.*"))

    if pipe is not None:
        pipe.with_suffix(".aside").replace(pipe)
    with monkeypatch.context() as only:
        only.setattr("siftd.index.reading.LogReader.read", lambda *_, **__: pytest.fail("it was read again"))
        assert update_index(**where).unread == made.unread
    if fate != "MemoryError":
        with monkeypatch.context() as tomorrow:
            tomorrow.setattr("siftd.index.update.datetime", _Tomorrow)
            assert not update_index(**where).unread
        assert len(listed()) == len(expected) + 1
    monkeypatch.undo()
    assert not rebuild_index(**where).unread
    assert len(listed()) == len(expected) + 1


def test_a_large_run_does_not_start_a_reader_for_each_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On Linux a process is said to have needed as much memory as the one that started it, once: a reader that went by
    that gave way to a new one after every log, as soon as siftd itself had held more than a reader is to."""
    vault_dir, _ann, _logs, idx, seeded = _seed_kill_corpus(tmp_path, count=5)
    monkeypatch.setattr("siftd.index.reading.MEMORY_SHARE", (400 << 20) / reading.machine_memory())
    large = bytearray(b"x") * (250 << 20)
    assert resource.getrusage(resource.RUSAGE_SELF).ru_maxrss > len(large) >> (0 if sys.platform == "darwin" else 10)
    del large
    started: list[Any] = []
    popen = subprocess.Popen
    monkeypatch.setattr(reading.subprocess, "Popen", lambda *a, **k: started.append(a) or popen(*a, **k))
    made = rebuild_index(index_path=idx, vault_dir=vault_dir, build_atlas=False)
    assert made.logs_read >= len(seeded) and len(started) == 1


class _Tomorrow(datetime):
    @classmethod
    def now(cls, tz: tzinfo | None = None) -> datetime:
        return datetime.now(tz) + timedelta(days=1)


@pytest.mark.parametrize("how", ["never end", "end just in time"])
def test_no_number_of_logs_keeps_everybody_waiting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    """Whoever does not come back from one goes for half as long to the next, and an account has so many seconds in a
    run: the rest of its logs wait for another day. What stands in the way of one's own logs is one's own affair."""
    accounts, idx, own = tmp_path / "accounts", tmp_path / "index.db", tmp_path / "vault"
    ends = how != "never end"
    monkeypatch.setattr("siftd.index.reading.PATIENCE", 60.0 if ends else 2.0)
    monkeypatch.setattr("siftd.index.reading.ACCOUNT_SECONDS", 10.0 if ends else 4.5)
    vaults = {name: Vault(account_dirs(accounts, name)[0], "laptop") for name in ("bob", "cid")}
    for name, vault, sids in (
        *(("bob", at, "abcdefgh") for at in (vaults["bob"], Vault(own, "laptop"))),
        ("cid", vaults["cid"], "xyz"),
    ):
        for sid in sids if vault.root != own else sids[:2]:
            log = _write_cc_session(tmp_path / name / f"{sid}.jsonl", sid, f"{name} {sid}", "2026-04-02T10:00:00Z")
            source = capture_source(vault, claude_code.HARNESS, log, force=True).source
            if name == "bob" and not ends:
                _stuck(vault, source)
    if ends:  # They take what is said here, by the clock of the process that reads them: one's own, bob's and cid's
        (tmp_path / "sitecustomize.py").write_text(
            "import time\n"
            f"clock = (at for took in {[40.0] * 2 + [4.0] * 3 + [0.0] * 3} for at in (0.0, took))\n"
            "time.process_time = lambda: next(clock)\n"
        )
        monkeypatch.setenv("PYTHONPATH", str(tmp_path), prepend=os.pathsep)
        monkeypatch.setattr("siftd.index.reading.MEMORY_SHARE", 0.3)  # a new process, none that is there still
    made = rebuild_index(index_path=idx, vault_dir=own, accounts_dir=accounts, build_atlas=False)
    lost = [] if ends else ["out-of-time"]
    assert [log.kind for log in made.unread if log.owner is None] == lost * 2
    assert [log.kind for log in made.unread if log.owner] == lost * 3 + ["not-tried"] * 5
    assert made.sessions_indexed == 3 + (2 + 3 if ends else 0)


def test_what_is_of_the_machine_is_no_logs_fault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A vault that goes while it is read, and a reader that does not start, stop a run that leaves the index as it
    was. Neither says of any log that it cannot be read."""
    vault_dir, _ann, logs_dir, idx, seeded = _seed_kill_corpus(tmp_path, count=3)
    _mutate_kill_vault(vault_dir, logs_dir, seeded)
    stood = idx.read_bytes()
    began = reading.LogReader.read

    def unmounted(*args: Any, **kwargs: Any) -> Any:
        (vault_dir / "chunks").rename(tmp_path / "aside")
        return began(*args, **kwargs)

    for make in (rebuild_index, update_index):
        with monkeypatch.context() as gone:
            gone.setattr(reading.LogReader, "read", unmounted)
            with pytest.raises(VaultError, match="chunk-missing"):
                make(index_path=idx, vault_dir=vault_dir, build_atlas=False)
        (tmp_path / "aside").rename(vault_dir / "chunks")
        with monkeypatch.context() as broken:
            broken.setattr(reading, "MEMORY_SHARE", 0.25)  # so that none is at hand
            broken.setattr(sys, "executable", "/bin/false")
            with pytest.raises(RuntimeError, match="did not start"):
                make(index_path=idx, vault_dir=vault_dir, build_atlas=False)
        assert idx.read_bytes() == stood
    assert not list(tmp_path.glob(".index.db.*"))


def test_a_full_disk_is_no_logs_fault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """It fills up while a log is read, in the process that does."""
    vault_dir, _ann, logs_dir, idx, seeded = _seed_kill_corpus(tmp_path, count=3)
    _mutate_kill_vault(vault_dir, logs_dir, seeded)
    stood = idx.read_bytes()
    (tmp_path / "sitecustomize.py").write_text(
        "import errno, pathlib\n"
        "opened = pathlib.Path.open\n"
        "def full(path, *args, **kwargs):\n"
        "    if path.name == 'sessions':\n"
        "        raise OSError(errno.ENOSPC, 'the disk is full', str(path))\n"
        "    return opened(path, *args, **kwargs)\n"
        "pathlib.Path.open = full\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path), prepend=os.pathsep)
    monkeypatch.setattr("siftd.index.reading.MEMORY_SHARE", 0.4)  # a new process, none that is there still
    for make in (rebuild_index, update_index):
        with pytest.raises(OSError, match="the disk is full"):
            make(index_path=idx, vault_dir=vault_dir, build_atlas=False)
        assert idx.read_bytes() == stood


def test_what_a_killed_run_leaves_is_cleared_away_and_what_a_live_one_has_is_not(tmp_path: Path) -> None:
    idx = tmp_path / "index.db"
    with idx_schema.run_folder(idx) as alive:
        (alive / "index.db").write_bytes(b"half of it")
        left = alive.with_name(".index.db.left.run")
        shutil.copytree(alive, left)
        with idx_schema.run_folder(idx) as other:
            assert (left.exists(), alive.exists(), other.exists()) == (False, True, True)
        assert (alive / "index.db").read_bytes() == b"half of it"
    assert not list(tmp_path.iterdir())


def _made_by_another(idx: Path, **meta: Any) -> None:
    """Have the index say that another siftd made it."""
    with contextlib.closing(open_index_rw(idx, ensure_schema=False)) as conn, conn:
        conn.executemany("UPDATE index_meta SET value = ? WHERE key = ?", [(str(v), k) for k, v in meta.items()])


@pytest.mark.parametrize("remake", [update_index, rebuild_index])
@pytest.mark.parametrize("version", [1, INDEX_SCHEMA_VERSION + 1], ids=["older", "newer"])
def test_an_index_of_another_version_says_so_until_it_is_made_anew(
    tmp_path: Path, version: int, remake: Callable[..., Any]
) -> None:
    """Every reader and the tag writer refuse it with what to do; only the health check answers, and says which it is. A
    tag by reference needs no index: it is kept, and stands in the one made anew. An update makes an older one anew,
    and only a rebuild that is told to a newer one."""
    vault_dir, ann_dir, _logs, idx, _sources = _seed_kill_corpus(tmp_path, count=3)
    sid = session_id(session_ref("claude_code", "kill-seed-00"))
    conn = open_index_rw(idx, ensure_schema=False)
    try:
        conn.execute("ALTER TABLE sessions DROP COLUMN title")
        conn.commit()
    finally:
        conn.close()
    newer = version > INDEX_SCHEMA_VERSION
    _made_by_another(idx, schema_version=version, made_by='{"siftd": "99.1"}')

    def tag() -> dict[str, object]:
        return apply_tag_mutation(
            index_path=idx,
            annotations_dir=ann_dir,
            device="d",
            actor="a",
            action="apply",
            entity_id=sid,
            tags=["t"],
        )

    readers: list[Callable[[], Any]] = [
        lambda: list_conversations(idx, visible=frozenset({"opening"})),
        lambda: get_conversation_detail(idx, sid),
        lambda: search_index(idx, "seed"),
        lambda: get_stats(idx),
        lambda: get_stats_economy(idx),
        lambda: get_atlas(idx),
        lambda: get_related(idx, sid),
        lambda: list_tags(idx),
        lambda: list_workspaces(idx),
    ]
    for ask in (*readers, tag):
        with pytest.raises(NewerIndexError if newer else IndexUnavailableError) as refused:
            ask()
        assert ("newer siftd (99.1, and this is" in str(refused.value)) is newer
        assert ("run 'siftd ingest'" in str(refused.value)) is not newer
    assert not read_annotations(ann_dir)
    ref = session_ref("claude_code", "kill-seed-00")
    kept = apply_tag_mutation(
        index_path=idx,
        annotations_dir=ann_dir,
        device="d",
        actor="a",
        action="apply",
        own_ref=ref,
        tags=["kept"],
    )
    assert kept["indexed"] is False
    health = get_health(idx)
    assert (health["migration_pending"], "made_with" in health, health["conversations"]) == (not newer, newer, 3)

    where: dict[str, Any] = {"index_path": idx, "vault_dir": vault_dir, "annotations_dir": ann_dir}
    if newer:
        stood = idx.read_bytes()
        with pytest.raises(NewerIndexError):
            remake(**where, build_atlas=False)
        assert idx.read_bytes() == stood
        remake = functools.partial(rebuild_index, over_newer=True)
    remake(**where, build_atlas=False)
    for ask in (*readers, tag):
        ask()
    assert {"kept", "t"} <= {t["name"] for t in list_tags(idx)["tags"]}
    assert get_health(idx)["migration_pending"] is False
    oracle = tmp_path / "oracle.db"
    rebuild_index(index_path=oracle, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
    assert_indexes_equal(idx, oracle, check_read_api=False)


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


# --- Deterministic SIGKILL crash-safety tests (specs/index_inplace.spock) ----------------------------------


def _assert_ro_hits_hot_journal(idx: Path) -> None:
    journal = Path(f"{idx}-journal")
    assert journal.exists() and journal.stat().st_size > 0
    conn = open_index_ro(idx)
    try:
        with pytest.raises(sqlite3.OperationalError) as exc_info:
            conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        assert exc_info.value.sqlite_errorcode == getattr(sqlite3, "SQLITE_READONLY_ROLLBACK", 776)
    finally:
        conn.close()


def _run_until_ready_and_sigkill(script: str, args: list[str], *, timeout: float = 20.0) -> None:
    proc = subprocess.Popen(
        [sys.executable, "-c", script, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None and proc.stderr is not None
    try:
        ready = False
        while True:
            rlist, _, _ = select.select([proc.stdout], [], [], timeout)
            if not rlist:
                os.kill(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
                raise AssertionError(f"child timed out waiting for READY; stderr:\n{proc.stderr.read()}")
            line = proc.stdout.readline()
            if not line:
                break
            if line.strip() == "READY":
                ready = True
                break
        if not ready:
            rc = proc.wait(timeout=5)
            raise AssertionError(f"child exited ({rc}) without READY; stderr:\n{proc.stderr.read()}")
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)
        assert proc.returncode == -signal.SIGKILL
    finally:
        if proc.poll() is None:
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
        proc.stdout.close()
        proc.stderr.close()


def _seed_kill_corpus(tmp_path: Path, count: int = 30) -> tuple[Path, Path, Path, Path, list[str]]:
    vault_dir = tmp_path / "vault"
    ann_dir = tmp_path / "annotations"
    logs_dir = tmp_path / "logs"
    idx = tmp_path / "index.db"
    vault = Vault(vault_dir, "laptop")
    sources: list[str] = []
    pad = "detail " * 80
    for i in range(count):
        sid_raw = f"kill-seed-{i:02d}"
        log = _write_cc_session(
            logs_dir / f"{sid_raw}.jsonl",
            sid_raw,
            f"Seed session {i} {pad}",
            f"2026-06-{1 + (i % 28):02d}T10:{i % 60:02d}:00Z",
        )
        cap = capture_source(vault, claude_code.HARNESS, log, host_facts=HostFacts(), force=True)
        sources.append(cap.source)
    rebuild_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
    return vault_dir, ann_dir, logs_dir, idx, sources


def _mutate_kill_vault(vault_dir: Path, logs_dir: Path, seed_sources: list[str]) -> None:
    vault = Vault(vault_dir, "laptop")
    pad = "delta " * 80
    for i in range(15):
        sid_raw = f"kill-add-{i:02d}"
        log = _write_cc_session(
            logs_dir / f"{sid_raw}.jsonl",
            sid_raw,
            f"Added session {i} {pad}",
            f"2026-07-{1 + (i % 28):02d}T12:{i % 60:02d}:00Z",
        )
        capture_source(vault, claude_code.HARNESS, log, host_facts=HostFacts(), force=True)
    for src in seed_sources[5:8]:
        erase_source(vault, Address("laptop", src), reason="sigkill-matrix-erase")


_CHILD_INPLACE_KILL = textwrap.dedent(
    """
    import sys, time
    from pathlib import Path
    from siftd.index import schema
    from siftd.index.tagmut import apply_tag_mutation
    from siftd.index.update import update_index

    mode, idx_s, vault_s, ann_s, target_sid = sys.argv[1:6]
    idx, vault_dir, ann_dir = Path(idx_s), Path(vault_s), Path(ann_s)
    journal = Path(f"{idx}-journal")
    real_open_rw = schema.open_index_rw

    def wrapped_open_rw(path, *, ensure_schema=True):
        conn = real_open_rw(path, ensure_schema=ensure_schema)
        if Path(path) == idx:
            conn.execute("PRAGMA cache_spill = ON")
            conn.execute("PRAGMA cache_size = 2")
            writes = 0

            def trace(sql):
                nonlocal writes
                upper = sql.strip().upper()
                if upper.startswith(("INSERT", "UPDATE", "DELETE")):
                    writes += 1
                if mode == "mid_phase2":
                    if writes >= 25 and journal.is_file() and journal.stat().st_size > 4096:
                        print("READY", flush=True)
                        time.sleep(60)
                elif mode == "before_phase2_commit":
                    if upper == "COMMIT" and journal.is_file() and journal.stat().st_size > 4096:
                        print("READY", flush=True)
                        time.sleep(60)
                elif mode == "mid_tag_mutation":
                    if upper == "COMMIT" and journal.is_file() and journal.stat().st_size > 0:
                        print("READY", flush=True)
                        time.sleep(60)

            conn.set_trace_callback(trace)
        return conn

    schema.open_index_rw = wrapped_open_rw

    if mode in ("mid_phase2", "before_phase2_commit"):
        update_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
    elif mode == "mid_tag_mutation":
        tags = [f"sigkill-tag-{i:03d}-" + ("x" * 160) for i in range(200)]
        apply_tag_mutation(
            index_path=idx,
            annotations_dir=ann_dir,
            device="laptop",
            actor="alice",
            action="apply",
            entity_id=target_sid,
            tags=tags,
        )
    """
)

_CHILD_RECOVERY_SWAP_KILL = textwrap.dedent(
    """
    import os, sys, time
    from pathlib import Path
    from siftd.index.rebuild import rebuild_index

    idx_s, vault_s, ann_s = sys.argv[1:4]
    idx, vault_dir, ann_dir = Path(idx_s), Path(vault_s), Path(ann_s)
    journal = Path(f"{idx}-journal")
    real_replace = os.replace

    def wrapped_replace(src, dst):
        if Path(dst) == idx:
            assert not journal.exists(), "hot journal must be recovered before os.replace"
            print("READY", flush=True)
            time.sleep(60)
        return real_replace(src, dst)

    os.replace = wrapped_replace
    rebuild_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
    """
)


@pytest.mark.parametrize(
    "kill_point",
    ["mid_phase2", "before_phase2_commit", "mid_tag_mutation", "between_recovery_and_swap"],
)
@pytest.mark.parametrize("first_op", ["ingest", "rebuild", "tag_mutation", "read"])
def test_sigkill_hot_journal_crash_recovery_matrix(tmp_path: Path, kill_point: str, first_op: str) -> None:
    """SIGKILL at any write or swap boundary never leaves an index that opens and answers wrongly."""
    vault_dir, ann_dir, logs_dir, idx, seed_sources = _seed_kill_corpus(tmp_path, count=30)
    target_sid = session_id(session_ref("claude_code", "kill-seed-00"))
    journal = Path(f"{idx}-journal")

    if kill_point in ("mid_phase2", "before_phase2_commit", "between_recovery_and_swap"):
        _mutate_kill_vault(vault_dir, logs_dir, seed_sources)

    if kill_point == "between_recovery_and_swap":
        _run_until_ready_and_sigkill(
            _CHILD_INPLACE_KILL,
            ["mid_phase2", str(idx), str(vault_dir), str(ann_dir), target_sid],
        )
        _assert_ro_hits_hot_journal(idx)
        _run_until_ready_and_sigkill(
            _CHILD_RECOVERY_SWAP_KILL,
            [str(idx), str(vault_dir), str(ann_dir)],
        )
        assert not journal.exists()
    else:
        _run_until_ready_and_sigkill(
            _CHILD_INPLACE_KILL,
            [kill_point, str(idx), str(vault_dir), str(ann_dir), target_sid],
        )
        _assert_ro_hits_hot_journal(idx)

    ino_before = idx.stat().st_ino
    oracle = tmp_path / "oracle.db"

    if first_op == "ingest":
        update_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
        if kill_point in ("mid_phase2", "before_phase2_commit"):
            assert idx.stat().st_ino == ino_before
        rebuild_index(index_path=oracle, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
        assert_indexes_equal(idx, oracle, check_read_api=False)
    elif first_op == "rebuild":
        rebuild_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
        rebuild_index(index_path=oracle, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
        assert_indexes_equal(idx, oracle, check_read_api=False)
    elif first_op == "tag_mutation":
        res = apply_tag_mutation(
            index_path=idx,
            annotations_dir=ann_dir,
            device="laptop",
            actor="alice",
            action="apply",
            entity_id=target_sid,
            tags=["post-crash-tag"],
        )
        assert res["action"] == "apply"
        assert not journal.exists()
        conn = open_index_ro(idx)
        try:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
        finally:
            conn.close()
        det = get_conversation_detail(idx, target_sid)
        assert det is not None and "post-crash-tag" in det["conversation"]["tags"]
        assert get_stats(idx)["counts"]["conversations"] == 30
        assert len(list_conversations(idx, n=100)["conversations"]) == 30

        update_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
        rebuild_index(index_path=oracle, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
        assert_indexes_equal(idx, oracle, check_read_api=False)
    else:
        assert first_op == "read"
        if kill_point == "between_recovery_and_swap":
            assert len(list_conversations(idx, n=100)["conversations"]) == 30
            assert get_stats(idx)["counts"]["conversations"] == 30
            conn = open_index_ro(idx)
            try:
                assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            finally:
                conn.close()
        else:
            with pytest.raises(IndexUnavailableError):
                list_conversations(idx)
            with pytest.raises(IndexUnavailableError):
                get_stats(idx)

        update_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
        rebuild_index(index_path=oracle, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
        assert_indexes_equal(idx, oracle, check_read_api=False)


def test_whoever_reads_is_not_shut_out_while_much_is_written(tmp_path: Path) -> None:
    """Only for the commit, however much more it is than SQLite's cache holds."""
    _vault_dir, _ann_dir, _logs_dir, idx, _sources = _seed_kill_corpus(tmp_path, count=3)
    much = [(f"key-{n}", "x" * 100_000) for n in range(100)]
    with contextlib.closing(open_index_rw(idx, ensure_schema=False)) as writer:
        writer.executemany("INSERT INTO index_meta (key, value) VALUES (?, ?)", much)
        with contextlib.closing(open_index_ro(idx)) as reader:
            reader.execute("PRAGMA busy_timeout = 0")
            assert reader.execute("SELECT COUNT(*) FROM index_meta WHERE key LIKE 'key-%'").fetchone()[0] == 0
        writer.commit()
    with contextlib.closing(open_index_ro(idx)) as reader:
        assert reader.execute("SELECT COUNT(*) FROM index_meta WHERE key LIKE 'key-%'").fetchone()[0] == len(much)


def test_sigkill_hot_journal_on_stale_schema_version_falls_back_cleanly(tmp_path: Path) -> None:
    """Hot-journal recovery uses ``ensure_schema=False`` so stale ``schema_version`` still triggers full rebuild."""
    vault_dir, ann_dir, _logs_dir, idx, _sources = _seed_kill_corpus(tmp_path, count=12)
    target_sid = session_id(session_ref("claude_code", "kill-seed-00"))

    conn = open_index_rw(idx, ensure_schema=False)
    try:
        conn.execute("UPDATE index_meta SET value = '0' WHERE key = 'schema_version'")
        conn.commit()
    finally:
        conn.close()

    stale_write_child = textwrap.dedent(
        """
        import sys, time
        from pathlib import Path
        from siftd.index.schema import open_index_rw

        idx = Path(sys.argv[1])
        sid = sys.argv[2]
        journal = Path(f"{idx}-journal")
        conn = open_index_rw(idx, ensure_schema=False)
        conn.execute("PRAGMA cache_spill = ON")
        conn.execute("PRAGMA cache_size = 2")

        def trace(sql):
            if sql.strip().upper() == "COMMIT" and journal.is_file() and journal.stat().st_size > 4096:
                print("READY", flush=True)
                time.sleep(60)

        conn.set_trace_callback(trace)
        rows = [(sid, f"stale-{i:03d}-" + ("y" * 160), "user", "2026-06-01T00:00:00Z", "alice") for i in range(200)]
        conn.executemany(
            "INSERT INTO session_tags (session_id, tag, source, applied_at, applied_by) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
        """
    )
    _run_until_ready_and_sigkill(stale_write_child, [str(idx), target_sid])
    _assert_ro_hits_hot_journal(idx)

    ino_before = idx.stat().st_ino
    update_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
    assert idx.stat().st_ino != ino_before

    ro = open_index_ro(idx)
    try:
        assert read_schema_version(ro) == INDEX_SCHEMA_VERSION
    finally:
        ro.close()

    oracle = tmp_path / "oracle.db"
    rebuild_index(index_path=oracle, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
    assert_indexes_equal(idx, oracle, check_read_api=False)


@pytest.mark.parametrize("nth", [1, 2])
@pytest.mark.parametrize("full", [OSError(errno.ENOSPC, "no space left"), sqlite3.OperationalError("disk is full")])
def test_a_full_disk_does_not_have_the_index_made_anew(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, full: OSError | sqlite3.OperationalError, nth: int
) -> None:
    """That takes far more room. An update was killed, and the next one finds no room to put back what it had changed,
    or none by the time it has something to write: it says so, and the one after it goes on in place."""
    vault_dir, ann_dir, logs_dir, idx, seeded = _seed_kill_corpus(tmp_path, count=30)
    _mutate_kill_vault(vault_dir, logs_dir, seeded)
    _run_until_ready_and_sigkill(_CHILD_INPLACE_KILL, ["mid_phase2", str(idx), str(vault_dir), str(ann_dir), "any"])
    if isinstance(full, sqlite3.Error):
        full.sqlite_errorcode = sqlite3.SQLITE_FULL
    calls, recover = itertools.count(1), idx_schema.recover_hot_journal

    def recover_or_not(path: Path) -> bool:
        if next(calls) == nth:
            raise full
        return recover(path)

    where: dict[str, Any] = {"vault_dir": vault_dir, "annotations_dir": ann_dir, "build_atlas": False}
    stood = idx.stat().st_ino
    with monkeypatch.context() as no_room:
        no_room.setattr("siftd.index.schema.recover_hot_journal", recover_or_not)
        with pytest.raises(type(full)) as told:
            update_index(index_path=idx, **where)
    assert told.value is full and idx.stat().st_ino == stood
    update_index(index_path=idx, **where)
    assert idx.stat().st_ino == stood
    rebuild_index(index_path=tmp_path / "oracle.db", **where)
    assert_indexes_equal(idx, tmp_path / "oracle.db", check_read_api=False)


def test_corrupt_and_missing_index_with_leftover_journal(tmp_path: Path) -> None:
    """An ``index.db`` whose header is gone + leftover journal and missing ``index.db`` + orphan journal are safe."""
    vault_dir, ann_dir, _logs_dir, oracle, _sources = _seed_kill_corpus(tmp_path, count=6)
    target_sid = session_id(session_ref("claude_code", "kill-seed-00"))

    # Case 1: index.db that SQLite takes for no database + leftover index.db-journal
    corrupt_idx = tmp_path / "corrupt_index.db"
    corrupt_journal = Path(f"{corrupt_idx}-journal")
    corrupt_idx.write_bytes(b"not a sqlite database at all".ljust(100) + oracle.read_bytes()[100:])
    corrupt_journal.write_bytes(b"stale journal bytes" * 64)

    with pytest.raises(IndexUnavailableError):
        apply_tag_mutation(
            index_path=corrupt_idx,
            annotations_dir=ann_dir,
            device="laptop",
            actor="alice",
            action="apply",
            entity_id=target_sid,
            tags=["should-fail"],
        )

    rebuild_index(index_path=corrupt_idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
    assert_indexes_equal(corrupt_idx, oracle, check_read_api=False)

    corrupt_idx.write_bytes(b"corrupt again".ljust(100) + oracle.read_bytes()[100:])
    corrupt_journal.write_bytes(b"stale journal bytes" * 64)
    update_index(index_path=corrupt_idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
    assert_indexes_equal(corrupt_idx, oracle, check_read_api=False)

    # Case 2: missing index.db + orphan index.db-journal (apply_tag_mutation must never create a 0-byte index.db!)
    missing_idx = tmp_path / "missing_index.db"
    orphan_journal = Path(f"{missing_idx}-journal")
    orphan_journal.write_bytes(b"orphan journal bytes" * 64)

    with pytest.raises(IndexUnavailableError):
        apply_tag_mutation(
            index_path=missing_idx,
            annotations_dir=ann_dir,
            device="laptop",
            actor="alice",
            action="apply",
            entity_id=target_sid,
            tags=["should-not-create-db"],
        )
    assert not missing_idx.exists()

    rebuild_index(index_path=missing_idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
    assert_indexes_equal(missing_idx, oracle, check_read_api=False)

    missing_idx.unlink()
    orphan_journal.write_bytes(b"orphan journal bytes" * 64)
    update_index(index_path=missing_idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
    assert_indexes_equal(missing_idx, oracle, check_read_api=False)


@dataclass(frozen=True)
class _Whole:
    where: dict[str, Any]  # what the index is made from
    index: bytes
    others: dict[str, bytes]

    def __repr__(self) -> str:
        return "what is whole"


@pytest.fixture(scope="module")
def _whole(tmp_path_factory: pytest.TempPathFactory) -> _Whole:
    """An index, and two databases of 0.17: one whose conversations name an index's tables, and a small one."""
    at = tmp_path_factory.mktemp("damage")
    vault_dir, ann_dir, _logs, idx, _sources = _seed_kill_corpus(at, count=2)
    build_rich_v16_db(old := at / "siftd.db")
    with contextlib.closing(sqlite3.connect(old)) as conn, conn:
        said = json.dumps({"text": "CREATE TABLE index_meta, sessions and searchidx_meta (key TEXT PRIMARY KEY)"})
        conn.execute("UPDATE event_content SET content = ?", (said,))
    with contextlib.closing(sqlite3.connect(small := at / "embeddings.db")) as conn, conn:
        conn.execute("CREATE TABLE index_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.executemany("INSERT INTO index_meta VALUES (?, ?)", [("schema_version", "3"), ("model", "concept")])
    where = {"vault_dir": vault_dir, "annotations_dir": ann_dir, "build_atlas": False}
    return _Whole(where, idx.read_bytes(), {path.name: path.read_bytes() for path in (old, small)})


@given(
    at=st.integers(0, 200) | st.integers(0, 1 << 20),
    length=st.sampled_from([1, 2, 16, 100, 4096, 40960]),
    how=st.sampled_from(["zeroed", "garbled", "cut off there"]),
    of=st.sampled_from(["index", "index", "siftd.db", "embeddings.db"]),
)
@example(at=8191, length=1, how="zeroed", of="embeddings.db")  # what it says of its version is no number then
@settings(max_examples=100, deadline=None)
def test_a_damaged_file_is_made_anew_when_it_is_known_for_an_index_and_else_left_as_it_is(
    _whole: _Whole, at: int, length: int, how: str, of: str
) -> None:
    """Whatever is wrong with it. An index is known for one unless the damage is to the very pages that say which tables
    it has; another database never is, also when what it holds is about an index."""
    where, index = _whole.where, _whole.index
    whole = index if (ours := of == "index") else _whole.others[of]
    at %= len(whole)
    spoilt = {"zeroed": bytes(length), "garbled": b"\xa5" * length}.get(how)
    held = whole[:at] if spoilt is None else (whole[:at] + spoilt + whole[at + length :])[: len(whole)]
    says_so = {
        index.find(f"table{name}{name}".encode()) // 4096 for name in ("index_meta", "sessions", "searchidx_meta")
    }
    damaged = range(at // 4096, (at + length - 1 if spoilt is not None else len(whole)) // 4096 + 1)
    with tempfile.TemporaryDirectory() as folder:
        there = Path(folder) / "index.db"
        there.write_bytes(held)
        try:
            rebuild_index(index_path=there, **where)
        except NotAnIndexError as exc:
            assert there.read_bytes() == held and str(there) in str(exc)
            assert os.listdir(folder) == ["index.db"]
            assert not ours or not {0, *says_so}.isdisjoint(damaged)
        else:
            assert ours or len(held) < 2  # SQLite takes a file of one byte for an empty one
            assert_indexes_equal(there, Path(where["vault_dir"]).parent / "index.db", check_read_api=False)


def _with_a_damaged_name(database: bytes, name: str) -> bytes:
    """The database, with bytes that are no UTF-8 for the name of one of its indexes in the table that says what there
    is. SQLite quotes them where it says that the file is damaged."""
    assert (row := f"index{name}".encode()) in database
    return database.replace(row, b"index" + b"\xa5" * len(name))


@pytest.mark.parametrize("make", [rebuild_index, update_index])
def test_an_index_with_a_name_that_nobody_can_read_is_a_damaged_one(
    _whole: _Whole, tmp_path: Path, make: Callable[..., Any]
) -> None:
    (there := tmp_path / "index.db").write_bytes(held := _with_a_damaged_name(_whole.index, "idx_events_legacy"))
    assert get_index_state(there).standing == "unreadable"
    with pytest.raises(IndexUnavailableError, match="unreadable"):
        list_conversations(there)
    require_stores(there, vault_dir=tmp_path / "nowhere")
    refuse_early(there)
    assert there.read_bytes() == held
    make(index_path=there, **_whole.where)
    assert_indexes_equal(there, _whole.where["vault_dir"].parent / "index.db", check_read_api=False)


def test_an_old_database_with_a_name_that_nobody_can_read_is_a_damaged_one(_whole: _Whole, tmp_path: Path) -> None:
    held = _with_a_damaged_name(_whole.others["siftd.db"], "idx_events_parent")
    (old := tmp_path / "siftd.db").write_bytes(held)
    assert (said := read_legacy_watermark(old)) is not None and said.status == "unreadable"
    assert still_in_old_database(old, ["one"]) == {"one"}
    with pytest.raises(sqlite3.DatabaseError):
        list(read_legacy_db(old))
    with pytest.raises(RowsError), open_old_database(old):
        pass
    with pytest.raises(LegacyVectorsError), open_legacy_vectors(old):
        pass


def test_update_index_maps_busy_to_index_busy_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``update_index`` maps SQLite busy/locked under a held SHARED read lock to ``IndexBusyError`` (503 retry=1)."""
    vault_dir = tmp_path / "vault"
    ann_dir = tmp_path / "annotations"
    logs_dir = tmp_path / "logs"
    idx = tmp_path / "index.db"

    vault = Vault(vault_dir, "laptop")
    for i in range(4):
        sid_raw = f"busy-seed-{i}"
        log = _write_cc_session(logs_dir / f"{sid_raw}.jsonl", sid_raw, f"Busy seed {i}", f"2026-06-0{i + 1}T10:00:00Z")
        capture_source(vault, claude_code.HARNESS, log, host_facts=HostFacts(), force=True)
    rebuild_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)

    new_log = _write_cc_session(logs_dir / "busy-new.jsonl", "busy-new", "Busy new session", "2026-06-10T10:00:00Z")
    capture_source(vault, claude_code.HARNESS, new_log, host_facts=HostFacts(), force=True)

    real_open_rw = open_index_rw

    def _short_timeout_rw(path: Path, *, ensure_schema: bool = True) -> sqlite3.Connection:
        conn = real_open_rw(path, ensure_schema=ensure_schema)
        conn.execute("PRAGMA busy_timeout = 50")
        return conn

    monkeypatch.setattr("siftd.index.schema.open_index_rw", _short_timeout_rw)

    ro = open_index_ro(idx)
    try:
        ro.execute("BEGIN")
        ro.execute("SELECT 1 FROM sessions LIMIT 1").fetchall()
        with pytest.raises(IndexBusyError) as exc_info:
            update_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
        failure = translate_error(exc_info.value)
        assert isinstance(failure, Unavailable)
        assert failure.retry_after == 1
        assert not Path(f"{idx}-journal").exists()
    finally:
        if ro.in_transaction:
            ro.execute("ROLLBACK")
        ro.close()

    res = update_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
    assert res.sessions_indexed == 5
    oracle = tmp_path / "oracle.db"
    rebuild_index(index_path=oracle, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
    assert_indexes_equal(idx, oracle, check_read_api=False)


def test_ro_connection_snapshot_prevents_torn_reads_and_old_inode_776(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ro_connection`` holds one snapshot per call (no torn ``get_stats``) and survives old-inode 776 races."""
    vault_dir = tmp_path / "vault"
    ann_dir = tmp_path / "annotations"
    logs_dir = tmp_path / "logs"
    idx = tmp_path / "index.db"

    vault = Vault(vault_dir, "laptop")
    for i in range(6):
        sid_raw = f"snap-{i}"
        log = _write_cc_session(
            logs_dir / f"{sid_raw}.jsonl", sid_raw, f"Snapshot seed {i}", f"2026-06-0{i + 1}T10:00:00Z"
        )
        capture_source(vault, claude_code.HARNESS, log, host_facts=HostFacts(), force=True)
    rebuild_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
    target_sid = session_id(session_ref("claude_code", "snap-0"))

    # 1. Torn-read prevention: get_stats holds its SHARED snapshot while update_index waits to commit 3 new sessions.
    for i in range(3):
        sid_raw = f"snap-add-{i}"
        log = _write_cc_session(
            logs_dir / f"{sid_raw}.jsonl", sid_raw, f"Snapshot added {i}", f"2026-06-1{i + 1}T10:00:00Z"
        )
        capture_source(vault, claude_code.HARNESS, log, host_facts=HostFacts(), force=True)

    main_tid = threading.get_ident()
    real_connect = sqlite3.connect
    real_open_rw = open_index_rw
    phase2_entered = threading.Event()
    update_done = threading.Event()
    update_errors: list[BaseException] = []
    update_thread: list[threading.Thread] = []
    paused_once = False

    def _run_update() -> None:
        try:
            update_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
        except BaseException as exc:  # pragma: no cover - surfaced below
            update_errors.append(exc)
        finally:
            update_done.set()

    def _signaling_open_rw(path: Path, *, ensure_schema: bool = True) -> sqlite3.Connection:
        conn = real_open_rw(path, ensure_schema=ensure_schema)
        if Path(path) == idx:
            phase2_entered.set()
        return conn

    def _torn_probe_connect(target: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn = real_connect(target, *args, **kwargs)
        if threading.get_ident() == main_tid and kwargs.get("uri") and "mode=ro" in str(target):

            def _trace(sql: str) -> None:
                nonlocal paused_once
                if not paused_once and "FROM sessions" in sql:
                    paused_once = True
                    t = threading.Thread(target=_run_update)
                    update_thread.append(t)
                    t.start()
                    assert phase2_entered.wait(timeout=10), "update_index never reached Phase 2"
                    # Give Phase 2 time to hit the reader's SHARED lock; autocommit would commit here and tear stats.
                    assert not update_done.wait(timeout=0.15), "update_index committed mid-get_stats"

            conn.set_trace_callback(_trace)
        return conn

    with monkeypatch.context() as mp:
        mp.setattr(sqlite3, "connect", _torn_probe_connect)
        mp.setattr("siftd.index.schema.open_index_rw", _signaling_open_rw)
        st_before = get_stats(idx)

    assert paused_once and update_thread
    update_thread[0].join(timeout=15)
    assert update_done.is_set() and not update_errors, f"update errors: {update_errors!r}"
    assert st_before["counts"]["conversations"] == 6
    assert sum(h["conversation_count"] for h in st_before["harness_counts"]) == 6

    st_after = get_stats(idx)
    assert st_after["counts"]["conversations"] == 9
    assert sum(h["conversation_count"] for h in st_after["harness_counts"]) == 9

    # Helper that spills a live rollback journal on the current (post-swap) inode and holds it until released.
    def _spill_journal_worker(spilled: threading.Event, release: threading.Event, errs: list[BaseException]) -> None:
        conn: sqlite3.Connection | None = None
        try:
            conn = real_open_rw(idx, ensure_schema=False)
            conn.execute("PRAGMA cache_spill = ON")
            conn.execute("PRAGMA cache_size = 2")
            rows = [
                (target_sid, f"spill-tag-{i:03d}-" + ("z" * 160), "user", "2026-06-01T00:00:00Z", "alice")
                for i in range(200)
            ]
            conn.executemany(
                "INSERT INTO session_tags (session_id, tag, source, applied_at, applied_by) VALUES (?, ?, ?, ?, ?)",
                rows,
            )
            journal = Path(f"{idx}-journal")
            assert journal.is_file() and journal.stat().st_size > 0
            spilled.set()
            assert release.wait(timeout=10)
            conn.rollback()
        except BaseException as exc:  # pragma: no cover - surfaced below
            errs.append(exc)
            spilled.set()
        finally:
            if conn is not None:
                if conn.in_transaction:
                    conn.rollback()
                conn.close()

    # 2a. Pre-ready old-inode 776: reader opens old inode before swap + new-inode spill, hits 776 on first read,
    #     and retries cleanly onto the live inode.
    spilled_pre = threading.Event()
    release_pre = threading.Event()
    errs_pre: list[BaseException] = []
    spill_t_pre: list[threading.Thread] = []
    ro_opens = 0

    def _pre_ready_776_connect(target: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        nonlocal ro_opens
        conn = real_connect(target, *args, **kwargs)
        if threading.get_ident() == main_tid and kwargs.get("uri") and "mode=ro" in str(target):
            ro_opens += 1
            if ro_opens == 1:
                swapped = False

                def _trace_pre(sql: str) -> None:
                    nonlocal swapped
                    if not swapped and sql.strip().upper() == "BEGIN":
                        swapped = True
                        rebuild_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
                        t = threading.Thread(target=_spill_journal_worker, args=(spilled_pre, release_pre, errs_pre))
                        spill_t_pre.append(t)
                        t.start()
                        assert spilled_pre.wait(timeout=10)

                conn.set_trace_callback(_trace_pre)
            elif ro_opens == 2:
                release_pre.set()
        return conn

    # As after a commit: the answer kept for the file as it stood does not stand in for a read. The clock may not have
    # ticked since that answer.
    os.utime(idx, ns=(idx.stat().st_atime_ns, idx.stat().st_mtime_ns + 1))
    try:
        with monkeypatch.context() as mp:
            mp.setattr(sqlite3, "connect", _pre_ready_776_connect)
            st_retry = get_stats(idx)
    finally:
        release_pre.set()
        for t in spill_t_pre:
            t.join(timeout=10)

    assert not errs_pre, f"pre-ready spill errors: {errs_pre!r}"
    assert ro_opens >= 2
    assert st_retry["counts"]["conversations"] == 9
    assert sum(h["conversation_count"] for h in st_retry["harness_counts"]) == 9

    # 2b. Post-ready old-inode survival: swap + new-inode journal spill mid-get_stats never triggers 776 on the
    #     already-open snapshot reader.
    spilled_post = threading.Event()
    release_post = threading.Event()
    errs_post: list[BaseException] = []
    spill_t_post: list[threading.Thread] = []
    post_swapped = False

    def _post_ready_776_connect(target: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn = real_connect(target, *args, **kwargs)
        if threading.get_ident() == main_tid and kwargs.get("uri") and "mode=ro" in str(target):

            def _trace_post(sql: str) -> None:
                nonlocal post_swapped
                if not post_swapped and "FROM sessions" in sql:
                    post_swapped = True
                    rebuild_index(index_path=idx, vault_dir=vault_dir, annotations_dir=ann_dir, build_atlas=False)
                    t = threading.Thread(target=_spill_journal_worker, args=(spilled_post, release_post, errs_post))
                    spill_t_post.append(t)
                    t.start()
                    assert spilled_post.wait(timeout=10)

            conn.set_trace_callback(_trace_post)
        return conn

    try:
        with monkeypatch.context() as mp:
            mp.setattr(sqlite3, "connect", _post_ready_776_connect)
            st_post = get_stats(idx)
        assert post_swapped
        journal_during = Path(f"{idx}-journal")
        assert journal_during.is_file() and journal_during.stat().st_size > 0
    finally:
        release_post.set()
        for t in spill_t_post:
            t.join(timeout=10)

    assert not errs_post, f"post-ready spill errors: {errs_post!r}"
    assert st_post["counts"]["conversations"] == 9
    assert sum(h["conversation_count"] for h in st_post["harness_counts"]) == 9


class _Together:
    """Stands in for ``real`` and counts its calls. Each call waits a moment for ``n`` of them to be inside at once, so
    asks that do not share one making are all counted, whatever the scheduler does."""

    def __init__(self, real: Callable[..., Any], n: int) -> None:
        self.real, self.calls, self._door, self._met = real, 0, threading.Lock(), threading.Barrier(n)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        with self._door:
            self.calls += 1
        try:
            self._met.wait(timeout=0.4)
        except threading.BrokenBarrierError:
            pass  # the others wait for this one
        return self.real(*args, **kwargs)


def _ask_together(n: int, ask: Callable[[], dict[str, Any]]) -> list[dict[str, Any]]:
    start, answers = threading.Barrier(n), []

    def run() -> None:
        start.wait()
        answers.append(ask())

    threads = [threading.Thread(target=run) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert len(answers) == n
    return answers


def test_heavy_answers_are_made_once_and_stand_until_what_they_say_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Readers who ask for the same whole-archive answer at once share one reading of it, and later ones get it without
    a reading until a commit changes the index. The vectors behind ``related`` outlive a tag, which does not change
    them. No ask surveys the archive."""
    idx, ann_dir, legacy_db = tmp_path / "index.db", tmp_path / "annotations", tmp_path / "legacy.db"
    legacy_db.write_bytes(b"stub")
    sessions = _make_sessions(9)
    sid = session_id(session_ref("claude_code", canonical_sid("claude_code", sessions[0].conversation.external_id)))

    def rebuild(count: int) -> None:
        with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p: iter(sessions[:count])):
            rebuild_index(
                index_path=idx,
                annotations_dir=ann_dir,
                legacy_db=legacy_db,
                vectors_dir=tmp_path / "vectors",
                embedder=DeterministicHashEmbedder(),
            )

    rebuild(8)
    readers = 4
    whole: dict[str, Callable[[], dict[str, Any]]] = {
        "stats": lambda: get_stats(idx),
        "economy": lambda: get_stats_economy(idx),
        "tags": lambda: list_tags(idx, visible=frozenset({"activity"})),
        "workspaces": lambda: list_workspaces(idx),
    }

    def readings(ask: Callable[[], dict[str, Any]]) -> int:
        """How many connections ``readers`` asks at once open."""
        with monkeypatch.context() as m:
            m.setattr(sqlite3, "connect", opened := _Together(sqlite3.connect, readers))
            answers = _ask_together(readers, ask)
        assert all(a == answers[0] for a in answers)
        return opened.calls

    for name, ask in whole.items():
        assert readings(ask) == 1, name
        assert readings(ask) == 0, f"{name}: asked again of the same index"

    with monkeypatch.context() as m:
        m.setattr(platmap, "Vectors", decoded := _Together(platmap.Vectors, readers))
        m.setattr(platmap, "surveys", surveyed := _Together(platmap.surveys, readers))
        related = _ask_together(readers, lambda: get_related(idx, sid) or {})
        assert related[0]["status"] == "ready" and decoded.calls == 1

        for ask in whole.values():
            ask()
        apply_tag_mutation(
            index_path=idx, annotations_dir=ann_dir, device="laptop", actor="alice", action="apply", tags=["seen"],
            entity_id=sid,
        )  # fmt: skip
        assert "seen" in {t["name"] for t in whole["tags"]()["tags"]}
        assert get_related(idx, sid) == related[0] and decoded.calls == 1

        assert get_atlas(idx)["index"]["conversations_indexed"] == 8 and surveyed.calls == 0

    rebuild(9)
    assert get_stats(idx)["counts"]["conversations"] == 9
    assert get_atlas(idx)["index"]["conversations_indexed"] == 9


def _atlas_corpus(tmp_path: Path) -> tuple[Callable[[str], None], dict[str, Any]]:
    """What captures a conversation that says something, and what an index of them is made from."""
    vault = Vault(tmp_path / "vault", "laptop")

    def say(sid: str) -> None:
        log = _write_cc_session(tmp_path / "logs" / f"{sid}.jsonl", sid, f"words of {sid}", "2026-04-02T10:00:00Z")
        capture_source(vault, claude_code.HARNESS, log, force=True)

    where = {
        "vault_dir": vault.root,
        "annotations_dir": tmp_path / "annotations",
        "vectors_dir": tmp_path / "vectors",
        "embedder": DeterministicHashEmbedder(),
    }
    return say, where


def test_nobody_waits_for_a_survey(tmp_path: Path) -> None:
    """While an update surveys the atlas anew, a tag goes through and every conversation is there to read, the new ones
    set down on the survey that stood. What came in meanwhile is on the new one; a second update leaves the survey to
    the first, and an update that is killed at it leaves it to the next."""
    idx = tmp_path / "index.db"
    say, where = _atlas_corpus(tmp_path)
    for i in range(6):
        say(f"first-{i}")
    rebuild_index(index_path=idx, **where)
    before = get_atlas(idx)["layout"]["survey"]
    for i in range(4):
        say(f"then-{i}")

    surveys = platmap.surveys
    asked: list[int] = []

    def meanwhile() -> dict[str, Any]:
        apply_tag_mutation(
            index_path=idx, annotations_dir=where["annotations_dir"], device="laptop", actor="ada", action="apply",
            tags=["quick"], entity_id=session_id(session_ref("claude_code", "then-0")),
        )  # fmt: skip
        say("meanwhile")
        assert update_index(index_path=idx, **where).atlas_status == "ready"
        return get_atlas(idx)

    def slow(vecs: platmap.Vectors, *how: Any) -> tuple[platmap.Sheet, ...]:
        asked.append(len(vecs.ids))
        other = ThreadPoolExecutor(1)
        shown = other.submit(meanwhile).result(timeout=30)
        other.shutdown()
        assert (shown["layout"]["survey"], len(shown["points"]["ids"])) == (before, 11)
        return surveys(vecs, *how)

    with patch("platmap.surveys", side_effect=KeyboardInterrupt):
        assert update_index(index_path=idx, **where, survey=False).atlas_status == "ready"  # it is left to another
        with pytest.raises(KeyboardInterrupt):
            update_index(index_path=idx, **where)
    assert get_atlas(idx)["layout"]["survey"] == before
    with patch("platmap.surveys", side_effect=slow):
        assert update_index(index_path=idx, **where).atlas_status == "ready"
        assert asked == [10]
        after = get_atlas(idx)
        update_index(index_path=idx, **where)
    assert after["layout"]["survey"] != before and after["layout"]["placed_later"] == 1
    assert get_atlas(idx) == after and asked == [10]
    assert "quick" in {t["name"] for t in list_tags(idx)["tags"]}


def test_a_survey_ends_however_steadily_conversations_come_in(tmp_path: Path) -> None:
    """While it is drawn beside them, updates come in and it is drawn again; the last time they wait for it."""
    idx = tmp_path / "index.db"
    say, where = _atlas_corpus(tmp_path)
    for i in range(6):
        say(f"first-{i}")
    rebuild_index(index_path=idx, **where)
    before = get_atlas(idx)["layout"]["survey"]
    for i in range(4):
        say(f"then-{i}")

    nearest, surveys, here = platmap.nearest, platmap.surveys, threading.get_ident()
    surveyed, rounds = [], []

    def surveying(*of: Any) -> tuple[platmap.Sheet, ...]:
        surveyed.append(len(of[0].ids))
        return surveys(*of)

    def drawing(*of: Any, **how: Any) -> platmap.Neighbours:
        """What a survey and each drawing of it need: the new one in this thread, an update that comes in in another."""
        if surveyed and threading.get_ident() == here:
            with index_lock_path(idx).open("r+") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    rounds.append("beside")
                except BlockingIOError:
                    rounds.append("held")
            if rounds[-1] == "beside":
                say(f"meanwhile-{len(rounds)}")
                with ThreadPoolExecutor(1) as other:
                    other.submit(update_index, index_path=idx, **where).result(timeout=30)
        return nearest(*of, **how)

    with patch("platmap.surveys", side_effect=surveying), patch("platmap.nearest", side_effect=drawing):
        assert update_index(index_path=idx, **where).atlas_status == "ready"
    after = get_atlas(idx, dial=True)
    assert (surveyed, rounds) == ([10], ["beside", "beside", "beside", "held"])  # surveyed, drawn, drawn, and held
    assert after["layout"]["survey"] != before and len(after["points"]["ids"]) == 13
    assert {len(stop["x"]) for stop in after["dial"]["stops"]} == {13}


def test_a_project_said_beside_a_survey_is_what_its_places_are_called_by(tmp_path: Path) -> None:
    """Also when it comes in as the drawing is ready to be stored. It asks for no survey, and nobody waits for one: a
    name said when none is due is on the atlas with the next update, which makes none."""
    idx = tmp_path / "index.db"
    say, where = _atlas_corpus(tmp_path)
    for i in range(6):
        say(f"first-{i}")
    rebuild_index(index_path=idx, **where)
    for i in range(4):
        say(f"then-{i}")
    update_index(index_path=idx, **where, survey=False)
    ids = [row["id"] for row in list_conversations(idx, n=0)["conversations"]]

    def name(project: str | None) -> None:
        tags = where["annotations_dir"]
        say_project(
            index_path=idx, annotations_dir=tags, device="laptop", actor="me", project=project, conversations=ids
        )

    def places() -> set[str | None]:
        return {(place["workspace"] or {"name": None})["name"] for place in get_atlas(idx)["clusters"]}

    drawn, ready = [], platmap.dumps_neighbours

    def as_it_is_ready(of: platmap.Neighbours) -> bytes:
        drawn.append(len(drawn))
        if len(drawn) == 1:
            with ThreadPoolExecutor(1) as other:
                other.submit(name, "loose").result(timeout=30)
        return ready(of)

    was = get_atlas(idx)["layout"]["survey"]
    with patch("platmap.dumps_neighbours", side_effect=as_it_is_ready):
        assert make_due_survey(idx) == "ready"
    after = get_atlas(idx)["layout"]["survey"]
    assert after != was and places() == {"loose"} and len(drawn) == 2
    with patch("platmap.surveys", side_effect=AssertionError("a survey for a name")):
        for project in ("other", None):
            name(project)
            update_index(index_path=idx, **where)
            assert (places() == {project}) is (project is not None) and "loose" not in places()
    assert get_atlas(idx)["layout"]["survey"] == after


def test_an_updated_atlas_and_its_dial_are_what_a_rebuild_makes(tmp_path: Path) -> None:
    """Whether the survey stands or a new one is due, which is made apart from the update as on a server, and with a
    conversation gone, on every stop alike."""
    idx, rebuilt = tmp_path / "index.db", tmp_path / "rebuilt.db"
    say, where = _atlas_corpus(tmp_path)
    for i in range(9):
        say(f"first-{i}")
    rebuild_index(index_path=idx, **where)
    first = get_atlas(idx, dial=True)
    erase_source(Vault(where["vault_dir"], "laptop"), Address("laptop", "claude_code/first-0"))
    for more, stands in ((["then-0"], True), (["then-1", "then-2", "then-3"], False)):
        for sid in more:
            say(sid)
        shutil.copyfile(idx, rebuilt)
        update_index(index_path=idx, **where, survey=False)
        assert make_due_survey(idx) == (None if stands else "ready") and make_due_survey(idx) is None
        rebuild_index(index_path=rebuilt, **where)
        assert_indexes_equal(idx, rebuilt)
        now = get_atlas(idx, dial=True)
        assert (now["layout"]["survey"] == first["layout"]["survey"]) is stands
        assert session_id(session_ref("claude_code", "first-0")) not in now["points"]["ids"]
        assert {len(stop["x"]) for stop in now["dial"]["stops"]} == {len(now["points"]["ids"])}
    vault = Vault(where["vault_dir"], "laptop")
    for source in vault.sources(prefix="claude_code/"):
        erase_source(vault, source)
    for index, make in ((idx, update_index), (rebuilt, rebuild_index)):
        assert make(index_path=index, **where).atlas_status == "empty"
    assert_indexes_equal(idx, rebuilt)


def test_an_atlas_that_cannot_be_read_is_being_drawn_until_it_is(tmp_path: Path) -> None:
    """A sheet this platmap refuses is not shown again: what it holds may be gone from the archive since."""
    idx, oracle = tmp_path / "index.db", tmp_path / "oracle.db"
    say, where = _atlas_corpus(tmp_path)
    for i in range(6):
        say(f"first-{i}")
    rebuild_index(index_path=idx, **where)
    with contextlib.closing(sqlite3.connect(idx)) as conn, conn:
        conn.execute("UPDATE atlas_cache SET sheet_blob = 'of another method' WHERE sheet_blob != ''")
    say("then")
    surveys, seen = platmap.surveys, []

    def looked_at(*args: Any) -> tuple[platmap.Sheet, ...]:
        seen.append(get_atlas(idx, dial=True))
        return surveys(*args)

    with patch("platmap.surveys", side_effect=looked_at):
        assert update_index(index_path=idx, **where).atlas_status == "ready"
    (shown,) = seen
    assert (shown["status"], shown["hint"], shown["dial"]) == ("building", "", None)
    assert (shown["points"]["ids"], shown["unplaced"]) == ([], {"count": 0, "ids": []})
    rebuild_index(index_path=oracle, **where)
    assert_indexes_equal(idx, oracle)


class _WhileMade(DeterministicHashEmbedder):
    """Makes vectors for a ``batch`` of texts at a time, once ``meanwhile`` has seen what the world is like. When it is
    ``down``, it fails."""

    batch = 1

    def __init__(self, meanwhile: Callable[[], None]) -> None:
        self.meanwhile, self.down, self.failed, self.made = meanwhile, False, 0, Counter[str]()

    def embed(self, texts: Sequence[str], role: str = "document") -> Any:
        self.meanwhile()
        if self.down:
            self.failed += 1
            raise EmbedderUnavailable("nobody answers")
        self.made.update(texts)
        return super().embed(texts, role)


_MEANWHILE = (
    *("nothing", "said", "erased", "erased at once", "tagged", "another run", "a server's update"),
    *("a rebuild", "down", "cut"),
)


@settings(max_examples=30, deadline=None)
@given(
    first=st.lists(st.integers(1, 3), min_size=1, max_size=4),
    make=st.sampled_from(["rebuild", "update", "update of an index without"]),
    happens=st.lists(st.sampled_from(_MEANWHILE), max_size=9),
    batch=st.sampled_from([1, 2]),  # a conversation has two texts for each exchange
)
@example(first=[1, 1, 1, 1], make="rebuild", happens=[], batch=2)
@example(first=[1, 1, 1, 1], make="rebuild", happens=["nothing", "nothing", "down"], batch=1)
@example(first=[1, 3, 2, 1], make="rebuild", happens=["nothing", "erased at once", "erased", "said"], batch=1)
@example(
    first=[1, 1, 2, 1],
    make="update",
    happens=["erased at once", "another run", *4 * ["nothing"], "said", "cut"],
    batch=1,
)
@example(first=[1, 1], make="update", happens=["another run"] * 4, batch=1)
@example(
    first=[2],
    make="update of an index without",
    happens=["another run", "said", *3 * ["a server's update"], "said"],
    batch=1,
)
@example(
    first=[3, 3],
    make="update of an index without",
    happens=["nothing", "another run", *2 * ["tagged", "nothing"], "said", "nothing", "a server's update"],
    batch=1,
)
def test_what_was_read_is_there_before_its_vectors_and_the_end_is_the_same(
    first: list[int], make: str, happens: list[str], batch: int
) -> None:
    """Where one request is long already: at the second, the index lists all that there was and finds it by its words,
    and what comes in meanwhile two later, once it has got a vector itself. In the end each text has its vector, which
    was asked for once, but what was erased has none. What is cut off, or fails, the next run finishes, and nobody asks
    again before that. The atlas is surveyed once, of all of them."""
    with tempfile.TemporaryDirectory(prefix="siftd_while_") as tmp, patch.multiple(Making, LONG=0.0, PORTION=0.0):
        root = Path(tmp)
        idx, rebuilt, vault = root / "index.db", root / "rebuilt.db", Vault(root / "vault", "laptop")
        there, gone, tagged, before = dict[str, str](), dict[str, str](), set[str](), list[set[str]]()
        named, todo, texts, at_once = itertools.count(), iter(()), dict[str, set[str]](), set[str]()

        def say(exchanges: int) -> None:
            sid = f"c{next(named)}"
            said = f"{sid}zero {'and more ' * 100}"
            log = _write_cc_session(root / f"{sid}.jsonl", sid, said, "2026-04-02T10:00:00Z")
            lines = log.read_text()
            for nr in range(1, exchanges):
                lines += log.read_text().replace(f"{sid}zero", f"{sid}nr{nr}").replace("-u0", f"-u{nr}").replace(
                    "-a0", f"-a{nr}").replace("-m0", f"-m{nr}")  # fmt: skip
            log.write_text(lines)
            capture_source(vault, claude_code.HARNESS, log, force=True)
            there[sid] = session_id(session_ref("claude_code", sid))

        def shown() -> set[str]:
            with contextlib.closing(open_index_ro(idx)) as conn:
                for doc, text in conn.execute(
                    "SELECT d.doc, c.text FROM searchidx_docs d JOIN searchidx_chunks c ON c.doc = d.ord"
                ):
                    texts.setdefault(doc, set()).add(text)
            listed = {row["id"] for row in list_conversations(idx, n=0)["conversations"]}
            for sid, cid in there.items():
                found = {hit["conversation_id"] for hit in search_index(idx, f"{sid}zero", mode="fts")["results"]}
                assert found == ({cid} if cid in listed else set())
            return listed

        def look() -> None:
            before.append({*there.values()})
            if len(before) > 2:  # with what there was at first
                assert before[max(0, len(before) - 4)] - {*gone.values()} <= shown()

        def go_on(what: str, _done: int, _of: int) -> None:
            if what != "making vectors":
                return
            happened = "nothing" if embedder.down else next(todo, "nothing")
            sid = next(iter(there), None)
            if happened == "said":
                say(2)
            elif happened.startswith("erased") and sid:
                assert not idx.exists() or shown()  # and so it notes what the texts are
                erase_source(vault, Address("laptop", f"claude_code/{sid}"))
                gone[sid] = there.pop(sid)
                if happened == "erased at once":  # as a server does it, and says so to whoever erased it
                    update_index(index_path=idx, **where, survey=False)
                    assert gone[sid] not in shown()
                    at_once.add(gone[sid])
            elif happened == "tagged" and sid and idx.exists() and there[sid] in shown():
                apply_tag_mutation(
                    index_path=idx, annotations_dir=where["annotations_dir"], device="laptop", actor="ada",
                    action="apply", tags=["seen"], entity_id=there[sid],
                )  # fmt: skip
                tagged.add(there[sid])
            elif happened in ("another run", "a rebuild"):
                run = update_index if happened == "another run" else rebuild_index
                assert not run(index_path=idx, **where).without_vectors
                assert {*there.values()} == shown()
            elif happened == "a server's update":
                update_index(index_path=idx, **where, survey=False)
                assert {*there.values()} == shown()
            elif happened == "down":
                embedder.down = True
            elif happened == "cut":
                raise KeyboardInterrupt

        embedder = _WhileMade(look)
        embedder.batch = batch
        where = {
            "vault_dir": vault.root,
            "annotations_dir": root / "annotations",
            "vectors_dir": root / "vectors",
            "embedder": embedder,
        }
        for exchanges in first:
            say(exchanges)
        if make == "update of an index without":
            rebuild_index(index_path=idx, **where, embed_new=False)
        before.append({*there.values()})
        todo = iter(happens)
        try:
            with patch("platmap.surveys", side_effect=platmap.surveys) as surveys:
                done = (rebuild_index if make == "rebuild" else update_index)(index_path=idx, **where, step=go_on)
        except KeyboardInterrupt:
            pass
        else:
            assert (done.without_vectors > 0) <= (done.vectors_stopped is not None) == embedder.failed
            assert done.atlas_status == ("empty" if not done.chunks_with_vectors else "ready")
            assert happens or [len(asked.args[0].ids) for asked in surveys.call_args_list] == [len(first)]
        assert embedder.failed <= embedder.down  # once, and only the first time that it was asked
        store = VectorStore(where["vectors_dir"], embedder)
        for text in set[str]().union(*(texts.get(cid, set()) for cid in at_once)):
            assert store.missing([text]), "somebody was told that this is gone"
        embedder.down, before[:] = False, []
        done = update_index(index_path=idx, **where)
        assert (done.vectors_stopped, done.without_vectors) == (None, 0)
        assert shown() == {*there.values()}
        kept = set[str]().union(*(texts[cid] for cid in there.values()))
        erased = set[str]().union(*(texts.get(cid, set()) for cid in gone.values())) - kept
        assert {embedder.made[text] for text in kept} <= {1}
        assert (store.missing(kept), {*store.missing(erased)}) == ([], erased)
        assert {row["id"] for row in list_conversations(idx, n=0, tags=TagFilter(("seen",)))["conversations"]} == {
            cid for cid in tagged if cid in there.values()
        }
        shutil.copyfile(idx, rebuilt)
        rebuild_index(index_path=rebuilt, **where)
        assert_indexes_equal(idx, rebuilt)
        assert {*get_atlas(idx)["points"]["ids"]} == {*there.values()}


def test_a_few_new_texts_have_their_vectors_before_anybody_sees_them(tmp_path: Path) -> None:
    """What takes less than a minute goes into the index as one, as nearly every ingest does."""
    idx, seen = tmp_path / "index.db", list[int]()
    say, where = _atlas_corpus(tmp_path)
    listed = lambda: get_stats(idx)["counts"]["conversations"] if idx.exists() else 0  # noqa: E731
    where["embedder"] = _WhileMade(lambda: seen.append(listed()))
    for first, more in ((0, 3), (3, 2)):
        for i in range(more):
            say(f"at-{first}-{i}")
        done = update_index(index_path=idx, **where)
        assert (done.sessions_indexed, done.without_vectors, seen) == (first + more, 0, [first] * more)
        seen.clear()


def test_somebody_who_reads_for_long_does_not_end_the_making_of_vectors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The index gets a portion that it was too busy for with the next one; only after the last does the run fail."""
    monkeypatch.setattr(Making, "PORTION", 0.0)
    real_open_rw = open_index_rw

    def impatient(path: Path, *, ensure_schema: bool = True) -> sqlite3.Connection:
        conn = real_open_rw(path, ensure_schema=ensure_schema)
        conn.execute("PRAGMA busy_timeout = 20")
        return conn

    monkeypatch.setattr("siftd.index.schema.open_index_rw", impatient)
    idx = tmp_path / "index.db"
    say, where = _atlas_corpus(tmp_path)
    where["embedder"] = embedder = _WhileMade(lambda: None)
    for i in range(5):
        say(f"first-{i}")
    rebuild_index(index_path=idx, **where, embed_new=False)
    with contextlib.closing(open_index_ro(idx)) as reader:
        without = []

        def step(what: str, done: int, _of: int) -> None:
            if what == "making vectors":
                if reader.in_transaction:
                    reader.rollback()
                without.append(get_index_state(idx).without_vectors)
                if done in (1, 2, 4):
                    reader.execute("BEGIN")
                    reader.execute("SELECT 1 FROM sessions").fetchall()

        with pytest.raises(IndexBusyError):
            update_index(index_path=idx, **where, step=step)
        assert without == [5, 4, 4, 4, 1]
        reader.rollback()
    done = update_index(index_path=idx, **where)
    assert (done.without_vectors, done.vectors_embedded, done.atlas_status) == (0, 0, "ready")
    assert {*embedder.made.values()} == {1}


def test_kept_vectors_belong_to_the_conversations_that_have_them_now(tmp_path: Path) -> None:
    """Two archives whose conversations say the same words under other ids have the same vectors, and one's neighbours
    are never answered from the other's."""
    idx, legacy_db = tmp_path / "index.db", tmp_path / "legacy.db"
    legacy_db.write_bytes(b"stub")
    one = _make_sessions(1)[0]
    for archive in ("first", "second"):
        names = [f"claude_code::{archive}-{i}" for i in range(4)]
        sessions = [
            replace(one, legacy_id=f"01{name[-8:]}", conversation=replace(one.conversation, external_id=name))
            for name in names
        ]
        with patch("siftd.legacy.reader.read_legacy_db", side_effect=lambda _p, held=sessions: iter(held)):
            rebuild_index(
                index_path=idx,
                legacy_db=legacy_db,
                vectors_dir=tmp_path / "vectors",
                embedder=DeterministicHashEmbedder(),
            )
        sids = [session_id(session_ref("claude_code", canonical_sid("claude_code", name))) for name in names]
        related = get_related(idx, sids[0])
        assert related is not None and related["status"] == "ready", archive
        assert {r["id"] for r in related["related"]} == set(sids[1:]), archive
