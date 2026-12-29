"""Regression tests for cross-device erasure folding and legacy resurrection suppression.

Covers ``specs/multi_device_sync.spock`` (``erased_session_never_indexed``):
- Whole-source erasure on ANY device suppresses copies on every other device.
- Whole-source erasure in the vault blocks resurrection from ``legacy_db``.
- Partial-line erasure (and non-erased VaultErrors / un-erased empty sources)
  still index normally.
- A session with nothing left in it, or nothing yet, is counted and not indexed.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import io
import itertools
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from ftsvec import VectorStore
from harnesslog import Harness
from harnesslog.decoders import HARNESSES, aider, claude_code, opencode, pi_roam
from harnesslog.tree import ContentBlock, Conversation, Prompt, Response, Usage
from hypothesis import example, given, settings
from hypothesis import strategies as st
from rawcask import Address, Reader, Span, Vault, VaultError
from rawcask.address import disk_name
from test_capture_vault import log_of_each_harness
from test_index_oracle import OPENS, assert_indexes_equal
from test_legacy import write_old_vectors
from verify.helpers import ConceptStubEmbedder, EmbeddingServer, RoamSession, build_rich_v16_db, vault_clock

from siftd.annotations import AnnotationEvent, append_annotation, append_annotations
from siftd.capture import HostFacts, capture_source, erase_source, erase_sources, spread_erasures
from siftd.capture.exchange import Diverged, Store
from siftd.capture.vault import conversation_named, note_received, primary_of
from siftd.cli import main
from siftd.ids import (
    OLD_KINDS,
    OLD_MORE,
    OLD_NAMES,
    OLD_ROWS,
    canonical_sid,
    imported_source,
    parse_session_ref,
    session_id,
    session_ref,
)
from siftd.index import StoresGoneError, require_stores
from siftd.index.embedder import EmbedderSettings, Making, RemoteEmbedder
from siftd.index.query import (
    captured_logs,
    get_conversation_detail,
    get_index_state,
    list_conversations,
    list_workspaces,
)
from siftd.index.rebuild import HAD_LOGS, KEPT_OUT, RebuildResult, rebuild_index, told_to_erase
from siftd.index.schema import index_write_lock, open_index_ro
from siftd.index.tagmut import apply_tag_mutation
from siftd.index.update import update_index
from siftd.keys import EVERYTHING
from siftd.legacy.reader import LegacySession, LegacyTag
from siftd.legacy.rows import open_old_database
from siftd.paths import account_dirs, index_lock_path
from siftd.surface.backup import MARKER, back_up
from siftd.surface.erase import CannotErase, erase_conversation
from siftd.surface.importing import import_old_database
from siftd.surface.ops import CallContext
from siftd.surface.remote import Remote
from siftd.surface.sync import push_to

FIXTURES = Path(__file__).parent / "fixtures"


def _make_legacy_conv(
    ext_id: str, *, harness: str = "claude_code", started_at: str = "2026-03-01T10:00:00Z"
) -> Conversation:
    return Conversation(
        harness=harness,
        external_id=ext_id,
        started_at=started_at,
        ended_at="2026-03-01T10:05:00Z",
        workspace_path="/work/alpha",
        prompts=[
            Prompt(
                timestamp=started_at,
                content=[ContentBlock("text", {"text": f"prompt for {ext_id}"})],
                responses=[
                    Response(
                        timestamp="2026-03-01T10:01:00Z",
                        model="claude-sonnet-4-5-20250929",
                        usage=Usage(input_tokens=100, output_tokens=50),
                        content=[ContentBlock("text", {"text": f"answer for {ext_id}"})],
                    ),
                ],
            ),
        ],
    )


def _log_of(tmp_path: Path, stem: str, *, more: bytes = b"") -> Path:
    log = tmp_path / f"{stem}.jsonl"
    raw = (FIXTURES / "claude_code_minimal.jsonl").read_text(encoding="utf-8").replace("test-session-1", stem)
    log.write_bytes(raw.encode() + more)
    return log


CLAUDE = next(h for h in HARNESSES if h.name == "claude_code")


@pytest.mark.parametrize(("erased_dev", "live_dev"), [("laptop", "bench"), ("bench", "laptop")])
@pytest.mark.parametrize("what", ["whole", "each line", "chunk"])
def test_cross_device_erasure_in_both_orders(tmp_path: Path, what: str, erased_dev: str, live_dev: str) -> None:
    """A source erased on either device, at once or line by line, suppresses the other device's longer copy regardless
    of sort order. One whose text did not arrive yet suppresses nothing: it is said to be left out, and tried at the
    next ingest though its manifest is as it was."""
    paths = {"index_path": tmp_path / "index.db", "vault_dir": tmp_path / "vault"}
    gone = Vault(paths["vault_dir"], erased_dev)
    source = capture_source(gone, CLAUDE, _log_of(tmp_path, "sess-erased"), force=True).source
    chunks = [*(paths["vault_dir"] / "chunks").glob("*/*")]
    longer = _log_of(tmp_path, "sess-erased", more=json.dumps(_record("user", "one more")).encode() + b"\n")
    capture_source(Vault(paths["vault_dir"], live_dev), CLAUDE, longer, force=True)
    at = Address(erased_dev, source, 1)
    if what == "chunk":
        (chunk,) = [c for c in chunks if c.name.removesuffix(".zst") == gone.generation(at).chunks[0].sha256]
        chunk.rename(tmp_path / "aside")
    else:
        each = [Span(replace(at, line=n + 1)) for n in range(gone.generation(at).through_line)]
        gone.erase_many([Span(at)] if what == "whole" else each, reason="gone")

    res = rebuild_index(**paths)
    listed = list_conversations(paths["index_path"])["conversations"]
    if what != "chunk":
        assert (res.sessions_indexed, res.from_vault, listed, res.unread) == (0, 0, [], ())
        return
    assert (res.sessions_indexed, res.from_vault, len(listed)) == (1, 1, 1)
    assert [(log.at, log.kind) for log in res.unread] == [(at, "chunk-missing")]
    assert update_index(**paths).unread == res.unread
    (tmp_path / "aside").rename(chunk)
    done = update_index(**paths)
    assert (done.sessions_indexed, done.unread) == (1, ())


def test_vault_erasure_blocks_legacy_resurrection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whole-erased vault sources (lines, percent-encoded, Aider, collision-disambiguated) never resurrect, also where
    a folder of the vault cannot be looked at just then.

    The resurrection source is ``legacy_db``.
    """
    vault_dir = tmp_path / "vault"
    vault = Vault(vault_dir, "laptop")
    ann_dir = tmp_path / "annotations"
    legacy_db = tmp_path / "legacy.db"
    legacy_db.write_bytes(b"placeholder")
    index_path = tmp_path / "index.db"

    erased_lines_ref = session_ref("claude_code", canonical_sid("claude_code", "claude_code::sess-erased-lines"))
    erased_enc_ref = session_ref("claude_code", canonical_sid("claude_code", "claude_code::sess:encoded"))
    erased_aider_ref = session_ref("aider", canonical_sid("aider", "aider::f8e74e127577::2025-07-15 14:32:01"))
    erased_disambig_ref = session_ref("claude_code", canonical_sid("claude_code", "claude_code::sess-disambig"))
    live_legacy_ref = session_ref("claude_code", canonical_sid("claude_code", "claude_code::sess-live-legacy"))

    # Add durable user annotation on an erased session to confirm it is not applied.
    append_annotation(ann_dir, "laptop", target=erased_lines_ref, tag="should-not-appear", state="present", by="alice")

    for source, log in (
        ("claude_code/sess-erased-lines", "sess-erased-lines.jsonl"),
        ("claude_code/sess%3Aencoded", "sess:encoded.jsonl"),
        ("claude_code/sess-disambig-deadbeef1234", "sess-disambig.jsonl"),
        ("aider/f8e74e127577%3A%3A2025-07-15%2014%3A32%3A01", ".aider.chat.history.md"),
    ):
        (tmp_path / log).write_text(f"what {log} said\n")
        vault.capture(source, tmp_path / log, force=True)
        vault.erase(Address("laptop", source), reason="gone")

    legacy_rows = [
        LegacySession(
            legacy_id="01ERASEDLINES0000000000000",
            harness="claude_code",
            harness_source="anthropic",
            conversation=_make_legacy_conv("claude_code::sess-erased-lines"),
            owners=("alice",),
            user_tags=(LegacyTag(name="legacy-tag", applied_at="2026-03-01T10:00:00Z"),),
        ),
        LegacySession(
            legacy_id="01ERASEDENC000000000000000",
            harness="claude_code",
            harness_source="anthropic",
            conversation=_make_legacy_conv("claude_code::sess:encoded"),
            owners=("alice",),
        ),
        LegacySession(
            legacy_id="01ERASEDAIDER0000000000000",
            harness="aider",
            harness_source="multi",
            conversation=_make_legacy_conv("aider::f8e74e127577::2025-07-15 14:32:01", harness="aider"),
            owners=("alice",),
        ),
        LegacySession(
            legacy_id="01ERASEDDISAMB000000000000",
            harness="claude_code",
            harness_source="anthropic",
            conversation=_make_legacy_conv("claude_code::sess-disambig"),
            owners=("alice",),
        ),
        LegacySession(
            legacy_id="01LIVELEGACY00000000000000",
            harness="claude_code",
            harness_source="anthropic",
            conversation=_make_legacy_conv("claude_code::sess-live-legacy"),
            owners=("alice",),
            user_tags=(LegacyTag(name="kept-tag", applied_at="2026-03-01T10:00:00Z"),),
        ),
    ]

    monkeypatch.setattr("siftd.legacy.reader.read_legacy_db", lambda _p: list(legacy_rows))

    res = rebuild_index(index_path=index_path, vault_dir=vault_dir, annotations_dir=ann_dir, legacy_db=legacy_db)
    assert res.sessions_indexed == 1
    assert res.from_vault == 0
    assert res.from_legacy == 1
    assert res.annotations_applied == 1  # only kept-tag on live legacy session

    items = list_conversations(index_path)["conversations"]
    assert [it["id"] for it in items] == [session_id(live_legacy_ref)]
    for erased_ref, leg_alias in (
        (erased_lines_ref, "01ERASEDLINES0000000000000"),
        (erased_enc_ref, "01ERASEDENC000000000000000"),
        (erased_aider_ref, "01ERASEDAIDER0000000000000"),
        (erased_disambig_ref, "01ERASEDDISAMB000000000000"),
    ):
        assert get_conversation_detail(index_path, session_id(erased_ref)) is None
        assert get_conversation_detail(index_path, leg_alias) is None

    folders = [
        vault_dir,
        *(path for path in (vault_dir / "devices").rglob("*") if path.is_dir()),
        vault_dir / "devices",
    ]
    for call, folder in itertools.product((os.stat, os.scandir), map(str, folders)):

        def fails(path: Any = ".", *args: Any, _call: Any = call, _at: str = folder, **inputs: Any) -> Any:
            if str(path) == _at:
                raise OSError(errno.EIO, "Input/output error", _at)
            return _call(path, *args, **inputs)

        with patch.object(os, call.__name__, fails), contextlib.suppress(OSError):
            rebuild_index(index_path=index_path, vault_dir=vault_dir, annotations_dir=ann_dir, legacy_db=legacy_db)
        assert [it["id"] for it in list_conversations(index_path)["conversations"]] == [session_id(live_legacy_ref)]


def test_partial_line_erasure_and_unerased_empty_file_still_index(tmp_path: Path) -> None:
    """Partial-line erasure keeps the session indexed; un-erased empty files do not suppress peer copies."""
    vault_dir, index_path = tmp_path / "vault", tmp_path / "index.db"
    laptop, bench = Vault(vault_dir, "laptop"), Vault(vault_dir, "bench")
    partial = capture_source(laptop, CLAUDE, _log_of(tmp_path, "sess-partial"), force=True).source
    laptop.erase(Address("laptop", partial, 1, 2), reason="one line of it")
    capture_source(bench, CLAUDE, _log_of(tmp_path, "sess-empty-peer"), force=True)
    (tmp_path / "sess-empty-peer.jsonl").write_bytes(b"")
    empty = capture_source(laptop, CLAUDE, tmp_path / "sess-empty-peer.jsonl", force=True).source
    assert laptop.generation(Address("laptop", empty)).through_byte == 0

    res = rebuild_index(index_path=index_path, vault_dir=vault_dir)
    assert (res.sessions_indexed, res.from_vault, res.unread) == (2, 2, ())

    with contextlib.closing(open_index_ro(index_path)) as conn:
        rows = {str(r["sid"]): int(r["erased_lines"]) for r in conn.execute("SELECT sid, erased_lines FROM sessions")}
    assert rows == {"sess-partial": 1, "sess-empty-peer": 0}


def test_whole_erased_aider_source_without_facts_tz_succeeds(tmp_path: Path) -> None:
    """Whole-erased aider source (whose facts.json tz was also erased) does not crash rebuild or update."""
    vault_dir = tmp_path / "vault"
    index_path = tmp_path / "index.db"
    vault = Vault(vault_dir, "laptop")
    aider_src = tmp_path / ".aider.chat.history.md"
    aider_src.write_bytes((FIXTURES / ".aider.chat.history.md").read_bytes())

    cap = capture_source(vault, aider.HARNESS, aider_src, force=True)
    res0 = rebuild_index(index_path=index_path, vault_dir=vault_dir, build_atlas=False)
    assert res0.sessions_indexed > 0

    erase_source(vault, Address("laptop", cap.source), reason="test: erase aider", gc=True)
    with pytest.raises(VaultError):
        vault.read(Address("laptop", f"{cap.source}/facts.json"))

    res_inc = update_index(index_path=index_path, vault_dir=vault_dir, build_atlas=False)
    assert res_inc.sessions_indexed == 0
    assert res_inc.from_vault == 0
    assert list_conversations(index_path)["conversations"] == []

    res_full = rebuild_index(index_path=index_path, vault_dir=vault_dir, build_atlas=False)
    assert res_full.sessions_indexed == 0
    assert res_full.from_vault == 0
    assert list_conversations(index_path)["conversations"] == []


def _record(kind: str, said: str) -> dict[str, Any]:
    message = {"role": kind, "content": said, **({"id": said, "model": "claude-opus-4-5"} if kind != "user" else {})}
    return {"type": kind, "timestamp": "2026-04-02T10:00:00Z", "cwd": "/w/siftd", "uuid": said, "message": message}


@pytest.mark.parametrize("account", [None, "ada"])
@pytest.mark.parametrize("legacy", [False, True])
def test_an_empty_session_is_counted_and_comes_in_once_it_says_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy: bool, account: str | None
) -> None:
    """In by a person's tag, out with it; in with a reply, out when that is erased: each at the next ingest, in place,
    and never by a fuller copy siftd.db holds, whose aliases come back with the session. In an account of a server as
    on a machine of one's own."""
    accounts, own = tmp_path / "accounts", (tmp_path / "vault", tmp_path / "annotations")
    folder, said_in = account_dirs(accounts, account) if account else own
    index, vault = tmp_path / "index.db", Vault(folder, "laptop")
    log, legacy_db = tmp_path / "logs" / "q1.jsonl", tmp_path / "siftd.db"
    claude = next(h for h in HARNESSES if h.name == "claude_code")
    cref = session_ref("claude_code", "q1")
    where: dict[str, Any] = {
        "vault_dir": own[0],
        "annotations_dir": own[1],
        "accounts_dir": accounts,
        "device": "hub",
        "legacy_db": legacy_db if legacy else None,
        "build_atlas": False,
    }
    if legacy:
        legacy_db.touch()
        older = LegacySession(
            legacy_id="01OLDERCOPY000000000000000",
            harness="claude_code",
            harness_source="anthropic",
            conversation=_make_legacy_conv("claude_code::q1"),
            owners=(account,) if account else (),
        )
        monkeypatch.setattr("siftd.legacy.reader.read_legacy_db", lambda _p: iter([older]))
        monkeypatch.setattr("siftd.legacy.reader.read_legacy_accounts", lambda _p: frozenset({account}))

    def write(*records: dict[str, Any]) -> str:
        log.parent.mkdir(exist_ok=True)
        log.write_text("".join(json.dumps(r) + "\n" for r in records))
        return capture_source(vault, claude, log, force=True).source

    def ingest(*, in_place: bool = True) -> tuple[list[str], dict[str, int]]:
        with monkeypatch.context() as only:
            if in_place:
                only.setattr("siftd.index.rebuild.rebuild_index", lambda **_: pytest.fail("rebuilt in full"))
            made = update_index(index_path=index, **where)
        rebuild_index(index_path=tmp_path / "full.db", **where)
        assert_indexes_equal(index, tmp_path / "full.db")
        # Nothing changed: the same said again, and no log read for it
        assert update_index(index_path=index, **where) == replace(made, logs_read=0)
        rows = list_conversations(index, visible=frozenset({"opening"}))["conversations"]
        return [r["title"] for r in rows], dict(made.not_indexed)

    def tag(state: Any, at: str) -> None:
        append_annotation(said_in, "phone", target=cref, tag="look", state=state, by="ada", at=at)

    write(_record("user", OPENS[0]))
    capture_source(Vault(vault.root, "bench"), claude, log, force=True)  # Another device never hears the rest.
    assert ingest(in_place=False) == ([], {"commands": 1})
    tag("present", "2026-04-03T10:00:00Z")
    assert ingest(in_place=not legacy) == ([""], {})
    assert list_conversations(index)["conversations"][0]["tags"] == ["look"]
    write(_record("user", OPENS[0]), _record("user", OPENS[0]))
    assert ingest() == ([""], {})  # It says as little as before.
    apply_tag_mutation(
        index_path=index,
        annotations_dir=own[1],
        accounts_dir=accounts,
        device="hub",
        actor="ada",
        action="remove",
        entity_id=session_id(cref),
        tags=["look"],
    )
    assert ingest() == ([], {"commands": 1})

    said = (_record("user", OPENS[0]), _record("user", "Hold the lock"), _record("assistant", "Held"))
    source = write(*said)
    assert ingest(in_place=not legacy) == (["Hold the lock"], {})
    if legacy:
        assert get_conversation_detail(index, "01OLDERCOPY000000000000000") is not None
    for line in [ln.address for ln in vault.lines(Address("laptop", source))][1:]:
        erase_source(vault, line, reason="test: what was said")
    assert ingest() == ([], {"erased": 1})
    tag("present", "2099-01-01T00:00:00Z")
    assert ingest(in_place=not legacy) == ([""], {})


@pytest.mark.parametrize(
    ("opens", "tag"), [(OPENS[1], "siftd:warmup"), (OPENS[2], "siftd:unanswered"), (OPENS[3], "siftd:suggestion")]
)
def test_an_automatic_tag_taken_off_by_hand_stays_off(tmp_path: Path, opens: str, tag: str) -> None:
    """And the conversation stays in the index: it says something. An answer takes `siftd:unanswered` off by itself."""
    index, annotations, vault = tmp_path / "index.db", tmp_path / "annotations", Vault(tmp_path / "vault", "laptop")
    claude = next(h for h in HARNESSES if h.name == "claude_code")

    def ingest(name: str, *records: dict[str, Any], how: Callable[..., Any] = update_index) -> dict[str, list[str]]:
        log = tmp_path / f"{name}.jsonl"
        log.write_text("".join(json.dumps(r) + "\n" for r in records))
        capture_source(vault, claude, log, force=True)
        made = how(index_path=index, vault_dir=vault.root, annotations_dir=annotations, build_atlas=False)
        assert made.not_indexed == {}
        listed = list_conversations(index)["conversations"]
        return {name: row["tags"] for name in ("a", "b") for row in listed if row["id"] == ids[name]}

    ids = {name: session_id(session_ref("claude_code", name)) for name in ("a", "b")}
    asked, more = _record("user", opens), _record("system", "x")
    ingest("a", asked)
    assert ingest("b", asked) == {"a": [tag], "b": [tag]}
    apply_tag_mutation(
        index_path=index,
        annotations_dir=annotations,
        device="laptop",
        actor="ada",
        action="remove",
        entity_id=ids["a"],
        tags=[tag],
    )
    assert ingest("a", asked, more) == {"a": [], "b": [tag]}
    assert ingest("a", asked, more, how=rebuild_index) == {"a": [], "b": [tag]}
    answered = ingest("b", asked, _record("assistant", "Yes"))
    assert answered == {"a": [], "b": [] if tag == "siftd:unanswered" else [tag]}


def test_the_index_stays_when_a_folder_loses_the_conversation_that_named_its_remote(tmp_path: Path) -> None:
    """Whichever of them it was, another that is left names it, or nobody does."""
    vault = Vault(tmp_path / "vault", "laptop")
    where: dict[str, Any] = {"index_path": tmp_path / "index.db", "vault_dir": vault.root}
    of = {}
    for name in ("one", "two"):
        host = HostFacts(git_remote=f"git@host:org/{name}.git")
        at = capture_source(vault, CLAUDE, _log_of(tmp_path, name), force=True, host_facts=host).address
        of[f"git@host:org/{name}.git"] = Address(at.device, at.source)
    rebuild_index(**where, build_atlas=False)
    stood = where["index_path"].stat().st_ino

    def named() -> list[str | None]:
        return [row["git_remote"] for row in list_workspaces(where["index_path"])["workspaces"]]

    while of:
        (remote,) = named()
        erase_source(vault, of.pop(str(remote)), reason="gone")
        update_index(**where, build_atlas=False)
        assert named() == [*of]
    assert where["index_path"].stat().st_ino == stood


def test_what_was_left_out_of_a_log_goes_with_it(tmp_path: Path) -> None:
    """A record of an unknown kind is told until it is erased, and a result without its call until its log is not in
    the vault any more. That a result lost its call to an erasure is not told: whoever erased it knows."""
    claude = next(h for h in HARNESSES if h.name == "claude_code")
    vault = Vault(tmp_path / "vault", "laptop")
    index = tmp_path / "index.db"

    def told() -> dict[str, int]:
        update_index(index_path=index, vault_dir=vault.root, build_atlas=False)
        return {entry["reason"]: entry["records"] for entry in get_index_state(index).ledger}

    call = _record("assistant", "")
    call["message"]["content"] = [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]
    result = _record("user", "")
    result["message"]["content"] = [{"type": "tool_result", "tool_use_id": "t1", "content": "a file"}]
    log = tmp_path / "s-torn.jsonl"
    log.write_text("".join(json.dumps(r) + "\n" for r in (_record("user", "hello"), call, result, {"type": "odd"})))
    source = capture_source(vault, claude, log, force=True).source
    assert told() == {"type:odd": 1}
    erase_source(vault, Address("laptop", source, 1, 2), reason="the call")
    assert told() == {"type:odd": 1}

    lone = tmp_path / "s-lone.jsonl"
    lone.write_text("".join(json.dumps(r) + "\n" for r in (_record("user", "hello"), result)))
    there = capture_source(vault, claude, lone, force=True).source
    assert told() == {"type:odd": 1, "tool result with no call": 1}
    erase_source(vault, Address("laptop", source, 1, 4), reason="the odd one")
    assert told() == {"tool result with no call": 1}
    made = index.stat().st_ino
    (vault.root / "devices" / "laptop" / "sources" / f"{there}.jsonl").unlink()
    assert told() == {} and index.stat().st_ino == made


@pytest.mark.parametrize("beside", [False, True], ids=["siftd.db is gone", "siftd.db is there"])
def test_an_old_id_is_there_for_as_long_as_something_says_it(tmp_path: Path, beside: bool) -> None:
    """Two machines had 0.17, and each knew a conversation by an id of its own. What the other one imported comes with
    a pull, says another thing, and goes, and the log of the conversation never changes. Each time an update leaves
    what a rebuild would: in place, but where siftd.db may have said the id that went, for nobody noted whose it was."""
    legacy_db, index, cref = tmp_path / "siftd.db", tmp_path / "index.db", session_ref("claude_code", "bob-shared")
    build_rich_v16_db(legacy_db)

    def names(old_id: str, tag: str) -> bytes:
        """What another machine keeps of the same conversation, by ``old_id``."""
        shutil.copy(legacy_db, other := tmp_path / f"{old_id}.db")
        with contextlib.closing(sqlite3.connect(other)) as conn, conn:
            theirs = "id FROM conversations WHERE external_id = 'claude_code::bob-shared'"
            conn.execute(f"UPDATE tag_assignments SET tag_id = ? WHERE target_id = (SELECT {theirs})", (tag,))
            conn.execute(f"UPDATE tag_assignments SET target_id = ? WHERE target_id = (SELECT {theirs})", (old_id,))
            conn.execute("UPDATE conversations SET id = ? WHERE external_id = 'claude_code::bob-shared'", (old_id,))
        with open_old_database(other) as old:
            return old.rows_of([old_id], names_only=True)

    laptop, bench = Vault(tmp_path / "vault", "laptop"), Vault(tmp_path / "vault", "bench")
    capture_source(laptop, CLAUDE, _log_of(tmp_path, "bob-shared"), force=True)
    source = imported_source(cref, OLD_NAMES)
    where: dict[str, Any] = {"vault_dir": laptop.root, "legacy_db": legacy_db if beside else None, "build_atlas": False}
    rebuild_index(index_path=index, **where)

    def goes() -> None:
        (bench.root / "devices" / "bench" / "sources" / f"{disk_name(source)}.jsonl").unlink()

    ours = {"01BOB000000000000000000001"} if beside else set()
    for change, ids, derived, in_place in (
        (lambda: bench.put(source, names("01THEIRS", "tg_deriv")), {"01THEIRS"}, True, True),
        (lambda: bench.put(source, names("01OTHER", "tg_bob")), {"01OTHER"}, False, not beside),
        (goes, set(), False, not beside),
        (lambda: bench.put(source, names("01THEIRS", "tg_deriv")), {"01THEIRS"}, True, True),
        (lambda: erase_source(bench, Address("bench", source), reason="gone"), set(), False, not beside),
    ):
        stood = index.stat().st_ino
        change()
        update_index(index_path=index, **where)
        assert (index.stat().st_ino == stood) is in_place
        rebuild_index(index_path=tmp_path / "full.db", **where)
        assert_indexes_equal(index, tmp_path / "full.db")
        with contextlib.closing(open_index_ro(index)) as conn:
            told = {
                a
                for (a,) in conn.execute("SELECT alias FROM session_aliases WHERE session_id = ?", (session_id(cref),))
            }
            tags = {
                t for (t,) in conn.execute("SELECT tag FROM session_tags WHERE session_id = ?", (session_id(cref),))
            }
        assert told == ids | ours and ("siftd:derivative" in tags) is derived


def _old_rows(sid: str, old_id: str, remote: str | None, *, says: bool) -> bytes:
    """What ``siftd db import`` puts in a vault: what siftd 0.17 called a conversation, and with ``says`` all of it. It
    called no two the same."""
    called = f"{sid}/{old_id}"
    text = json.dumps({"text": "Said before"})
    none = dict.fromkeys(("id", "conversation_id", "kind", "timestamp", "external_id", "parent_id", "sequence"))
    said = {"id": "e", "conversation_id": called, "kind": "prompt", "timestamp": "2026-01-01T00:00:00Z"}
    ran = {"id": called, "external_id": f"claude_code::{sid}", "harness_id": "h", "started_at": "2026-01-01T00:00:00Z"}
    of = {"kind": "conversation", "target_kind": "conversation", "target_id": called, "tag_id": "t", "applied_at": None}
    tables = {
        "harnesses": {"id": "h", "name": "claude_code", "source": None, "log_format": None, "display_name": None},
        "workspaces": {"id": "w", "path": "/work/x", "git_remote": remote},
        "conversations": {
            **ran,
            "ended_at": None,
            "workspace_id": "w",
            "branch": {"b": "fix", "c": "main"}.get(old_id),
        },
        "events": none | said,
        "event_content": {"id": "c", "event_id": "e", "block_index": 0, "block_type": "text", "content": text},
    }
    if old_id == "b":  # which siftd 0.17 had tagged by itself
        tables |= {"tags": {"id": "t", "name": "siftd:derivative"}, "tag_assignments": {"id": "a", **of}}
    rows = {name: {"columns": [*row], "rows": [[*row.values()]]} for name, row in tables.items()}
    if not says:
        rows["events"]["rows"] = rows["event_content"]["rows"] = []
    return json.dumps({"v": 1, "user_version": 16, "tables": rows}).encode()


type _OfOld = tuple[str, str, str, str, str, str | None]


def _of_old(what: str, sid: str, device: str, kind: str = OLD_ROWS, old_id: str = "a") -> _OfOld:
    return what, sid, device, kind, old_id, "git.example/a/one"


_GAVE = "a server for some projects gave it"
_HIDDEN = (("put", OLD_NAMES), ("put", OLD_MORE), ("is erased", OLD_MORE))
_OF_OLD_ST = st.tuples(
    st.sampled_from(["put", "put", "put", "log", _GAVE, "is erased", "goes"]),
    st.sampled_from(["bob-shared", "quiet", "new"]),  # one that siftd.db has too, and one that says nothing
    st.sampled_from(["hub", "bench", "phone"]),
    st.sampled_from(OLD_KINDS),
    st.sampled_from("abc"),
    st.sampled_from([None, "git.example/a/one", "git.example/b/two"]),
)


@given(st.lists(st.lists(_OF_OLD_ST, min_size=1, max_size=4), min_size=2, max_size=5), st.booleans())
@example([[_of_old("put", "new", "bench", OLD_NAMES)], [_of_old("log", "new", "hub")]], True)
@example([[_of_old("log", "new", "hub")], [_of_old(what, "bob-shared", "hub") for what in ("put", _GAVE)]], True)
@example([[_of_old(what, "new", "hub") for what in ("put", _GAVE)], [_of_old("put", "new", "bench", old_id="b")]], True)
@example(  # what siftd.db has goes before the copy that came, and is called what the names beside that say
    [
        [_of_old("put", "quiet", "hub")],
        [_of_old("put", "bob-shared", "hub"), _of_old("put", "bob-shared", "hub", OLD_NAMES)]
        + [_of_old(_GAVE, "bob-shared", "hub")],
    ],
    True,
)
@example(  # it was hidden, and siftd.db knew where it ran
    [
        [(what, "bob-shared", "hub", kind, "a", None) for what, kind in _HIDDEN],
        [("put", "bob-shared", "hub", OLD_ROWS, "a", None)],
    ],
    True,
)
@example(  # the copy of such a server alone is left, and siftd.db's goes before that
    [
        [*(_of_old(what, "bob-shared", "hub") for what in ("log", _GAVE)), _of_old("log", "bob-shared", "bench")],
        [_of_old("goes", "bob-shared", "bench")],
    ],
    True,
)
@settings(max_examples=25, deadline=None)
def test_what_an_old_database_called_conversations_is_the_same_after_an_update_as_after_a_rebuild(
    turns: list[list[_OfOld]], beside: bool
) -> None:
    """Whichever machines imported it, of a conversation that has a log or none, before its log or after, and whether
    or not siftd.db is still there. What a server for some projects gave counts only where it gave the conversation."""
    with tempfile.TemporaryDirectory() as tmp:
        root, index, whole = Path(tmp), Path(tmp, "index.db"), Path(tmp, "whole.db")
        vaults = {device: Vault(root / "vault", device) for device in ("hub", "bench", "phone")}
        where: dict[str, Any] = {"vault_dir": root / "vault", "device": "hub", "build_atlas": False}
        if beside:
            build_rich_v16_db(root / "siftd.db")
            where["legacy_db"] = root / "siftd.db"
        for turn in turns:
            for what, sid, device, kind, old_id, remote in turn:
                source = imported_source(session_ref("claude_code", sid), kind)
                noted = root / "vault" / "devices" / device / "sources"
                there = [one for one in (source, f"claude_code/{sid}") if (noted / f"{disk_name(one)}.jsonl").is_file()]
                if what == "put":
                    vaults[device].put(source, _old_rows(sid, old_id, remote, says=kind != OLD_NAMES))
                elif what == "log":
                    text = "<command-name>/clear</command-name>" if sid == "quiet" else f"Said on {device}"
                    log = root / device / f"{sid}.jsonl"
                    log.parent.mkdir(exist_ok=True)
                    log.write_text(json.dumps({**_record("user", text), "sessionId": sid}) + "\n")
                    capture_source(vaults[device], CLAUDE, log, force=True)
                elif what == _GAVE:
                    note_received(root / "vault", "hub", {(device, one): "work" for one in there})
                elif there and what == "is erased":
                    erase_source(vaults["hub"], Address(device, there[0]), reason="gone")
                elif there:
                    (noted / f"{disk_name(there[0])}.jsonl").unlink()
            update_index(index_path=index, **where)
            rebuild_index(index_path=whole, **where)
            assert_indexes_equal(index, whole)


@pytest.mark.parametrize("whence", ["siftd.db", "what was imported of it", "another machine"])
@pytest.mark.parametrize(
    "steps",
    [
        ("a line is erased", "breaks"),
        ("breaks", "a line is erased"),
        ("all is erased", "goes on", "breaks"),
        ("is written anew", "a line of before is erased", "breaks"),
        ("is written anew", "breaks", "a line of before is erased"),
    ],
    ids=", ".join,
)
def test_what_was_erased_is_not_shown_from_elsewhere_while_its_log_cannot_be_read(
    tmp_path: Path, whence: str, steps: tuple[str, ...]
) -> None:
    """siftd.db, or another copy, stands in for a log that cannot be read; but where something was erased from that,
    it may still be said there, and nobody can tell."""
    legacy_db, index, cref = tmp_path / "siftd.db", tmp_path / "index.db", session_ref("claude_code", "bob-shared")
    build_rich_v16_db(legacy_db)
    laptop, bench = Vault(tmp_path / "vault", "laptop"), Vault(tmp_path / "vault", "bench")
    log = _log_of(tmp_path, "bob-shared")
    source = capture_source(laptop, CLAUDE, log, force=True).source
    if whence == "another machine":
        capture_source(bench, CLAUDE, log, force=True)
    elif whence == "what was imported of it":
        with contextlib.closing(sqlite3.connect(legacy_db)) as conn:
            ids = conn.execute("SELECT id FROM conversations WHERE external_id = 'claude_code::bob-shared'").fetchone()
        with open_old_database(legacy_db) as old:
            bench.put(imported_source(cref), old.rows_of(ids))
    where: dict[str, Any] = {
        "vault_dir": laptop.root,
        "legacy_db": legacy_db if whence == "siftd.db" else None,
        "build_atlas": False,
    }
    rebuild_index(index_path=index, **where)

    def says(*said: str) -> None:
        turns = [{**_record("user", text), "sessionId": "bob-shared", "uuid": text} for text in said]
        log.write_bytes(log.read_bytes() + b"".join(json.dumps(turn).encode() + b"\n" for turn in turns))
        capture_source(laptop, CLAUDE, log, force=True)

    def step(what: str) -> None:
        if what == "breaks":
            says("half \ud800")
        elif what == "goes on":
            says("one more")
        elif what == "is written anew":
            log.write_bytes(b"")
            says("another beginning")
        else:
            laptop.erase(Address("laptop", source, *(() if what == "all is erased" else (1, 2))), reason=what)

    def listed() -> bool:
        update_index(index_path=index, **where)
        rebuild_index(index_path=tmp_path / "full.db", **where)
        assert_indexes_equal(index, tmp_path / "full.db")
        with contextlib.closing(open_index_ro(index)) as conn:
            return conn.execute("SELECT 1 FROM sessions WHERE canonical_ref = ?", (cref,)).fetchone() is not None

    for what in steps:
        assert listed() is (what != "goes on")
        step(what)
    assert not listed()
    assert [log.kind for log in get_index_state(index).unread] == ["UnicodeEncodeError"]
    (kept,) = [
        log
        for log in captured_logs(index, laptop.root, laptop.root.parent / "tags", "laptop")[0]
        if log.source == source
    ]
    assert not kept.current  # so a push of some projects holds it back, and says so
    now = laptop.generation(Address("laptop", source))
    laptop.erase(replace(now.address, line=now.through_line), reason="the line that nobody can read")
    assert listed() and not get_index_state(index).unread


def test_what_was_erased_is_not_shown_from_elsewhere_where_the_vault_goes_away_on_the_way(tmp_path: Path) -> None:
    """A disk that is gone from any moment on is no vault without erasures: the index stays as it was, or follows."""
    legacy_db, index, cref = tmp_path / "siftd.db", tmp_path / "index.db", session_ref("claude_code", "bob-shared")
    build_rich_v16_db(legacy_db)
    vault = Vault(tmp_path / "vault", "laptop")
    for sid in ("bob-shared", "another"):
        capture_source(vault, CLAUDE, _log_of(tmp_path, sid), force=True)
    where: dict[str, Any] = {"index_path": index, "vault_dir": vault.root, "legacy_db": legacy_db, "build_atlas": False}
    update_index(**where)
    erase_source(vault, Address("laptop", "claude_code/bob-shared"), reason="for good")
    stood, looks, looked = index.read_bytes(), itertools.count(), 0

    def goes_away(call: Callable[..., Any]) -> Callable[..., Any]:
        def called(path: Any = ".", *args: Any, **inputs: Any) -> Any:
            if str(path).startswith(str(vault.root)) and next(looks) == looked:
                vault.root.rename(tmp_path / "away")
            return call(path, *args, **inputs)

        return called

    while True:
        index.write_bytes(stood)
        looks = itertools.count()
        with (
            patch.multiple(os, stat=goes_away(os.stat), scandir=goes_away(os.scandir)),
            contextlib.suppress(OSError, VaultError),
        ):
            update_index(**where)
            followed = get_conversation_detail(index, session_id(cref)) is None
            assert followed and get_conversation_detail(index, session_id(session_ref("claude_code", "another")))
        if vault.root.is_dir():
            break
        (tmp_path / "away").rename(vault.root)
        assert index.read_bytes() == stood or get_conversation_detail(index, session_id(cref)) is None
        looked += 3
    assert looked > 50


@pytest.mark.parametrize("moved", [False, True])
@pytest.mark.parametrize("steps", [("erased", "breaks"), ("breaks", "erased")], ids=", ".join)
@pytest.mark.parametrize("whose", ["the main agent's", "an agent's", "a line"])
def test_a_journal_that_cannot_be_read_keeps_its_whole_session_out(
    tmp_path: Path, whose: str, steps: tuple[str, ...], moved: bool
) -> None:
    """Something was erased from it, and nobody can tell of which conversation. So no other journal of the session
    stands in, whatever it is called, with any of them."""
    vault_dir, index = tmp_path / "vault", tmp_path / "index.db"
    laptop, bench = (Vault(vault_dir, device) for device in ("laptop", "bench"))
    roam = RoamSession(tmp_path / "pis" / "one" / "workers", "roam")
    agent = roam.send_agent(1)
    said = {1: "roam", agent: f"roam.{agent}"}
    other = agent if whose == "the main agent's" else 1
    for conversation, sid in said.items():
        roam.ask(conversation, f"words of {sid}")
    source_id = "roam-0123456789ab" if moved else None  # as a second file of the name is called
    capture_source(bench, pi_roam.HARNESS, roam.path, source_id=source_id, force=True)
    at = capture_source(laptop, pi_roam.HARNESS, roam.path, force=True).address

    def listed() -> set[str]:
        update_index(index_path=index, vault_dir=vault_dir, build_atlas=False)
        rebuild_index(index_path=tmp_path / "full.db", vault_dir=vault_dir, build_atlas=False)
        assert_indexes_equal(index, tmp_path / "full.db")
        with contextlib.closing(open_index_ro(index)) as conn:
            return {sid for (sid,) in conn.execute("SELECT sid FROM sessions")}

    rebuild_index(index_path=index, vault_dir=vault_dir, build_atlas=False)
    for step in steps:
        assert listed() == {*said.values()}
        if step == "breaks":
            broken = roam.ask(other, "half \ud800")
            capture_source(laptop, pi_roam.HARNESS, roam.path, force=True)
        else:
            says = f'"conversation":{agent if whose == "an agent's" else 1},'.encode()
            gone = [line.address for line in laptop.lines(at) if line.data and says in line.data[:60]]
            gone = gone[:1] if whose == "a line" else gone
            laptop.erase_many([Span(line) for line in gone], reason="here alone, as before bench's copy came in")
    assert listed() == set() and [log.kind for log in get_index_state(index).unread] == ["UnicodeEncodeError"]
    roam.ask(other, "whole again", int(broken.partition("/")[2]))
    capture_source(laptop, pi_roam.HARNESS, roam.path, force=True)
    assert listed() and not get_index_state(index).unread


@pytest.mark.parametrize("kind", [OLD_NAMES, OLD_MORE])
def test_what_was_erased_beside_a_log_stays_in_the_old_database_when_the_log_goes(tmp_path: Path, kind: str) -> None:
    """All it had of the conversation, if that was erased. If it was what the conversation was called there, by itself,
    then nothing that was said is erased: the conversation is taken from there, and has that id. An import changes
    nothing about it."""
    legacy_db, cref = tmp_path / "siftd.db", session_ref("claude_code", "bob-shared")
    build_rich_v16_db(legacy_db)
    vault, index = Vault(tmp_path / "vault", "hub"), tmp_path / "index.db"
    log = capture_source(vault, CLAUDE, _log_of(tmp_path, "bob-shared"), force=True).source
    with contextlib.closing(sqlite3.connect(legacy_db)) as conn:
        ids = conn.execute("SELECT id FROM conversations WHERE external_id = 'claude_code::bob-shared'").fetchone()

    def told() -> set[str]:
        for make, at in ((update_index, index), (rebuild_index, tmp_path / "full.db")):
            make(index_path=at, vault_dir=vault.root, legacy_db=legacy_db, device="hub", build_atlas=False)
        assert_indexes_equal(index, tmp_path / "full.db")
        with contextlib.closing(open_index_ro(index)) as conn:
            return {
                a
                for (a,) in conn.execute("SELECT alias FROM session_aliases WHERE session_id = ?", (session_id(cref),))
            }

    with open_old_database(legacy_db) as old:
        beside, rows = old.rows_of(ids, names_only=kind == OLD_NAMES), old.rows_of(ids)
    vault.put(imported_source(cref, kind), beside)
    assert told() == set(ids)
    vault.erase(Address("hub", imported_source(cref, kind)), reason="what siftd.db had")
    assert told() == set()
    (vault.root / "devices" / "hub" / "sources" / f"{disk_name(log)}.jsonl").unlink()
    if kind == OLD_MORE:
        assert told() == set() and get_conversation_detail(index, session_id(cref)) is None
        return
    assert told() == set(ids)
    vault.put(imported_source(cref), rows)
    assert told() == set(ids)


#: What a look at what was erased can fail at, just then, or as that is gone from then on.
_FAILS = [
    *((f"vault{at}", False) for at in ("", "/devices", "/devices/laptop", "/devices/laptop/erasures.jsonl")),
    *(
        (f"accounts{at}", False)
        for at in ("", "/ada", "/ada/vault/devices/laptop", "/ada/vault/devices/laptop/erasures.jsonl")
    ),
    *((at, True) for at in ("vault", "accounts", "accounts/ada")),
]


@settings(max_examples=60, deadline=None)
@given(
    exchanges=st.lists(st.integers(1, 3), min_size=2, max_size=5),
    how=st.sampled_from(["rebuild", "update", "update with what is new", "two passes"]),
    old_vectors=st.booleans(),
    batch=st.integers(1, 3),
    seconds=st.sampled_from([0.0, 1e9]),
    erases=st.lists(st.sampled_from(["nothing", "in hand", "not sent yet", "not sent yet, and slowly"]), max_size=9),
    replies=st.lists(st.sampled_from([None, None, 429, 413, 0]), max_size=9),
    fails=st.lists(st.none() | st.sampled_from(_FAILS), max_size=15),
)
@example([1] * 5, "update", False, 1, 1e9, ["not sent yet"], [], [])
@example([1] * 2, "update", False, 1, 1e9, ["in hand"], [], [])
@example([1] * 2, "update", False, 1, 1e9, ["in hand"], [429], [])
@example([1] * 2, "update", False, 2, 1e9, ["in hand"], [413], [])
@example([1] * 4, "rebuild", False, 1, 1e9, ["not sent yet, and slowly"] * 3, [], [])
@example([3] * 5, "update", True, 1, 1e9, ["nothing", "not sent yet"], [], [])
@example([1] * 4, "update", False, 1, 1e9, ["not sent yet"], [], [None] * 6 + [("vault", True)])
@example([1] * 4, "update", False, 1, 1e9, ["in hand"], [], [None] * 8 + [("accounts/ada", False)])
@example([1] * 4, "update", False, 1, 1e9, ["nothing"] * 8 + ["not sent yet"], [], [None] * 14 + [("vault", False)])
@example(
    [1] * 3, "rebuild", True, 1, 1e9, ["in hand"], [], [None] * 7 + [("vault/devices/laptop/erasures.jsonl", False)]
)
def test_what_somebody_was_told_is_erased_is_neither_sent_nor_made_a_vector_of(
    exchanges: list[int],
    how: str,
    old_vectors: bool,
    batch: int,
    seconds: float,
    erases: list[str],
    replies: list[Any],
    fails: list[tuple[str, bool] | None],
) -> None:
    """While vectors are made, somebody erases a conversation, as `siftd erase` does: one with a text in the request on
    its way, or in the answer to it, or one that comes later. Once they were told that it is done, no request begins
    that has a text of it, or a part of one, also where the server wants to be asked again or in halves; and no vector
    of it is in the store at any time, so that it does not matter where the run ends. What the index still has gets its
    own, from the old release's file where that has them.

    Every other conversation is of an account. A look at what was erased ``fails`` where a part of a vault cannot be
    looked at just then, or where a disk is gone from then on, until the run is over."""
    wrong, begun, gone, acting = list[str](), list[str](), set[str](), threading.local()
    turn, disk, happens, replied = threading.Lock(), threading.Lock(), iter(erases), iter(replies)
    with (
        tempfile.TemporaryDirectory(prefix="siftd_erases_") as tmp,
        EmbeddingServer() as server,
        patch.multiple(Making, LONG=seconds, PORTION=seconds),
        patch("siftd.index.embedder.WAITS", (0, 0)),
        patch("siftd.index.rebuild.TAKE_OVER_BATCH", 2),
    ):
        root, accounts, away, before = Path(tmp), Path(tmp) / "accounts", dict[Path, Path](), frozenset[str]()
        vaults = [Vault(at, "laptop") for at in (root / "vault", account_dirs(accounts, "ada")[0])]
        idx, stores = root / "index.db", {"vault_dir": vaults[0].root, "accounts_dir": accounts, "device": "laptop"}
        there: dict[str, tuple[Vault, str]] = {}

        def say(some: Iterable[int]) -> None:
            for nr in some:
                sid, log = f"c{nr}", root / f"c{nr}.jsonl"
                said = [f"{who} {nr} {nth} {'and more ' * 100}" for nth in range(exchanges[nr]) for who in "qa"]
                lines = [_record("user" if one[0] == "q" else "assistant", one) | {"sessionId": sid} for one in said]
                log.write_text("".join(json.dumps(line) + "\n" for line in lines))
                capture_source(vaults[nr % 2], claude_code.HARNESS, log, force=True)
                doc = session_id(session_ref("claude_code", sid), account="ada" if nr % 2 else None)
                there[doc] = vaults[nr % 2], f"claude_code/{sid}"

        def texts_in(index: Path) -> dict[str, set[str]]:
            texts: dict[str, set[str]] = {}
            with contextlib.closing(open_index_ro(index)) as conn:
                rows = "SELECT d.doc, c.text FROM searchidx_docs d JOIN searchidx_chunks c ON c.doc = d.ord"
                for doc, text in conn.execute(rows):
                    texts.setdefault(doc, set()).add(text)
            return texts

        def embedder() -> RemoteEmbedder:
            settings = EmbedderSettings(backend="custom", model="m", base_url=server.url, api_key="k")
            made = RemoteEmbedder.from_settings(settings)
            made.batch = batch
            return made

        def run(make: Callable[..., RebuildResult] = update_index, **inputs: Any) -> RebuildResult | None:
            try:
                return make(**where, embedder=embedder(), **inputs)
            except (VaultError, OSError):
                if not away:
                    raise
                return None

        store = VectorStore(root / "vectors", embedder())

        def look() -> None:
            erased = {*gone}  # by now
            if left := erased - {*store.missing(erased)}:
                wrong.append(f"the store has a vector of what was erased: {sorted(text[:5] for text in left)}")

        def meanwhile(sent: Sequence[str]) -> None:
            """What somebody does while these are in hand, one thing at a time. Nobody has to wait for them."""
            if not turn.acquire(blocking=False):
                return
            try:
                what = next(happens, "nothing")
                in_hand = {doc for doc in there if any(text.startswith(tuple(sent)) for text in texts[doc])}
                docs = {"nothing": set(), "in hand": in_hand}.get(what, there.keys() - in_hand)
                with disk:
                    if docs and len(there) > 1 and not away:
                        begun.append(min(docs))
                        vault, source = there.pop(begun[-1])
                        erase_source(vault, Address("laptop", source))
                if begun and not what.endswith("slowly") and not away:
                    if run(survey=False) is not None:
                        while begun:
                            gone.update(texts[begun.pop()])
                    look()
            finally:
                turn.release()

        def answers(_nr: int, asked: dict[str, Any]) -> tuple[int, dict[str, str], bytes] | None:
            if asked["input"] == ["word"]:
                return None
            nonlocal before
            sent[:] = asked["input"]
            # With two passes, something may have been erased since this request began; not so before the last answer.
            if any(text.startswith(tuple(sent)) for text in (before if how == "two passes" else {*gone})):
                wrong.append("what was erased is sent")
            look()
            try:
                meanwhile(sent)
            except BaseException as exc:  # which nobody hears of in the server's thread
                wrong.append(repr(exc))
            before = frozenset(gone)
            return None if (status := next(replied, None)) is None else (status, {}, b"")

        @contextlib.contextmanager
        def lock(path: Path) -> Iterator[None]:
            if path == idx:
                meanwhile(sent)
            with real_lock(path):
                yield

        def add(self: VectorStore, texts: Sequence[str], vectors: Any) -> int:
            with index_lock_path(idx).open("a") as held:
                with contextlib.suppress(BlockingIOError):
                    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(held, fcntl.LOCK_UN)
                    meanwhile(sent)  # nobody would be kept from it
            added = real_add(self, texts, vectors)
            look()
            return added

        def told(*where: Any) -> dict[str, int]:
            """A look at what was erased, as it goes now."""
            at, goes_away = next(failing, None) or (None, False)
            with disk:
                if goes_away and (root / at).exists():
                    away[root / at] = root / f"away {len(away)}"
                    (root / at).rename(away[root / at])
            acting.unreadable = root / at if at is not None and not goes_away else None
            try:
                return real_told(*where)
            finally:
                acting.unreadable = None

        def unless_it_fails(call: Callable[..., Any]) -> Callable[..., Any]:
            def called(path: Any = ".", *args: Any, **inputs: Any) -> Any:
                if (bad := getattr(acting, "unreadable", None)) and Path(path).is_relative_to(bad):
                    raise OSError(errno.EIO, "Input/output error", str(path))
                return call(path, *args, **inputs)

            return called

        first = 1 if how == "update with what is new" else len(exchanges)
        where = {**stores, "index_path": idx, "vectors_dir": root / "vectors"}
        rebuild_index(**where, embedder=embedder())  # which notes that no text was refused
        say(range(first))
        update_index(**where, embedder=embedder(), embed_new=False)
        say(range(first, len(exchanges)))
        rebuild_index(**stores, index_path=root / "all.db")
        texts, sent, real_lock, real_add = texts_in(root / "all.db"), list[str](), index_write_lock, VectorStore.add
        failing, real_told = iter(fails), told_to_erase
        if old_vectors:
            where["legacy_vectors"] = root / "embeddings.db"
            made = [(text, np.array(server.vector(text), "<f4").tobytes()) for of in texts.values() for text in of]
            meta = {"backend": "remote:custom", "model": "m", "dimension": "8"}
            write_old_vectors(
                root / "embeddings.db", [*made, *((f"another {nr}", bytes(32)) for nr in range(600))], meta
            )
        server.answers = answers

        with (
            patch("siftd.index.schema.index_write_lock", lock),
            patch("siftd.index.rebuild.told_to_erase", told),
            patch.object(VectorStore, "add", add),
            patch.multiple(
                os, **{name: unless_it_fails(getattr(os, name)) for name in ("stat", "lstat", "listdir", "scandir")}
            ),
        ):
            if how == "two passes":
                with ThreadPoolExecutor(2) as both:
                    for one in [both.submit(run) for _ in range(2)]:
                        one.result(timeout=60)
            else:
                run(rebuild_index if how == "rebuild" else update_index)
        assert wrong == []
        happens, replied = iter(()), iter(())
        for at, gone_to in reversed(away.items()):
            gone_to.rename(at)
        away.clear()
        assert (done := run()) is not None
        assert (done.vectors_stopped, done.without_vectors, done.sessions_indexed) == (None, 0, len(there))
        kept = {doc: texts[doc] for doc in there}
        assert texts_in(idx) == kept and wrong == []
        look()
        assert wrong == []
        if 413 not in replies:  # else a text may have been refused for good, until the index is made anew
            assert store.missing(set().union(*kept.values())) == []
            shutil.copyfile(idx, root / "rebuilt.db")
            rebuild_index(**{**where, "index_path": root / "rebuilt.db"}, embedder=embedder())
            assert_indexes_equal(idx, root / "rebuilt.db")
        paid = [server.paid[text] for of in kept.values() for text in of if server.paid[text]]
        times = 1 + len(exchanges) - len(there) + sum(map(bool, fails))  # once, and again where the answer was dropped
        if old_vectors:  # of which each pass checks a sample
            times *= 2 if how == "two passes" else 1
            anew = {*replies} - {None} or any(goes_away for _, goes_away in filter(None, fails))
            assert how == "update with what is new" or anew or len(paid) <= 4 * times
        assert max(paid, default=0) <= times + old_vectors


@pytest.mark.parametrize(
    "stands", ["as it was made", "of 0.18.0rc1", "of an earlier 0.18", "of another version", "cut off"]
)
def test_a_rebuild_without_the_vault_learns_from_any_index_what_was_erased(tmp_path: Path, stands: str) -> None:
    """Also from one that does not say so by itself yet, but only what the vault said, or that this siftd cannot read
    otherwise, or that somebody was killed over who wrote to it."""
    index, vault, old = tmp_path / "index.db", Vault(tmp_path / "vault", "laptop"), tmp_path / "siftd.db"
    build_rich_v16_db(old)
    capture_source(vault, CLAUDE, _log_of(tmp_path, "bob-shared"), force=True)
    where: dict[str, Any] = {"index_path": index, "vault_dir": vault.root, "legacy_db": old, "build_atlas": False}
    update_index(**where)
    erase_source(vault, Address("laptop", "claude_code/bob-shared"), reason="for good")
    update_index(**where)
    change = {
        "as it was made": "SELECT 1",
        "of 0.18.0rc1": f"UPDATE index_meta SET value = '[]' WHERE key = '{HAD_LOGS}'",
        "of an earlier 0.18": f"DELETE FROM index_meta WHERE key IN ('{KEPT_OUT}', '{HAD_LOGS}')",
        "of another version": "UPDATE index_meta SET value = '1' WHERE key = 'schema_version'",
        "cut off": "UPDATE searchidx_chunks SET text = text || hex(zeroblob(99999))",  # more than it holds unwritten
    }
    with contextlib.closing(sqlite3.connect(index)) as conn:
        conn.execute("PRAGMA cache_size = 1")
        conn.execute(change[stands])
        if stands == "cut off":
            half = {path: path.read_bytes() for path in (index, Path(f"{index}-journal"))}
            conn.rollback()
        else:
            conn.commit()
            half = {}
    for path, was in half.items():
        path.write_bytes(was)
    with pytest.raises(sqlite3.OperationalError) if half else contextlib.nullcontext():
        with contextlib.closing(open_index_ro(index)) as conn:
            conn.execute("SELECT * FROM index_meta").fetchall()
    vault.root.rename(tmp_path / "away")
    for _ in range(2):
        rebuild_index(**where)
        with contextlib.closing(open_index_ro(index)) as conn:
            refs = {ref for (ref,) in conn.execute("SELECT canonical_ref FROM sessions")}
        assert len(refs) > 1 and session_ref("claude_code", "bob-shared") not in refs


_AT = "2026-04-02T10:00:00Z"
#: A store that may not be there for a while, or a part of one.
_PLACES = [
    *("accounts", "accounts/ada", "siftd.db"),
    *(
        f"{vault}{part}"
        for vault in ("vault", "accounts/ada/vault")
        for part in (
            *("", "/vault.json", "/chunks", "/devices", "/devices/bench"),
            *("/devices/laptop", "/devices/laptop/sources", "/devices/laptop/erasures.jsonl"),
        )
    ),
]
_STEPS = [
    *("erase", "erase", "erase", "erase a line", "import", "all is back", "all is back"),
    *("update", "update", "update", "rebuild", "rebuild", "rebuild", "back up", "back up anew"),
    *("push all", "push all anew", "push all anew", "push some", "push some anew"),
    *("an older vault", "an older accounts/ada/vault"),
]


def _old_database_of(
    path: Path, said: Mapping[str, Sequence[str]], owners: Mapping[str, str], harness: str = "claude_code"
) -> None:
    """A siftd.db with these conversations, a question and an answer in turn."""
    at = _AT
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(f"PRAGMA synchronous = OFF; {(FIXTURES / 'schemas' / 'v16.sql').read_text()}")
        conn.execute("INSERT INTO harnesses (id, name, source) VALUES ('h', ?, 'x')", (harness,))
        for sid, texts in said.items():
            conv = (f"old-{sid}", f"{harness}::{sid}", "h", at)
            conn.execute(
                "INSERT INTO conversations (id, external_id, harness_id, started_at) VALUES (?, ?, ?, ?)", conv
            )
            if sid in owners:
                owned = "INSERT INTO conversation_owners (conversation_id, user_id, assigned_at) VALUES (?, ?, ?)"
                conn.execute(owned, (conv[0], owners[sid], at))
            for nth, text in enumerate(texts):
                is_answer, event = nth % 2, f"{sid}-{nth}"
                asked = f"{sid}-{nth - 1}" if is_answer else None
                conn.execute(
                    "INSERT INTO events (id, kind, conversation_id, parent_id, timestamp, sequence) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (event, "response" if is_answer else "prompt", conv[0], asked, at, nth),
                )
                conn.execute(
                    "INSERT INTO event_content (id, event_id, block_index, block_type, content) "
                    "VALUES (?, ?, 0, 'text', ?)",
                    (event, event, json.dumps({"text": text})),
                )


@settings(max_examples=40, deadline=None)
@given(steps=st.lists(st.sampled_from(_STEPS) | st.sampled_from(_PLACES), max_size=14))
@example(["erase", "vault", "rebuild", "rebuild", "update", "all is back"])
@example(["erase", "vault/devices/laptop", "rebuild", "rebuild", "update", "back up", "back up anew", "all is back"])
@example(["erase", "vault/devices/laptop", "back up anew", "update", "import", "all is back"])
@example(["erase", "erase", "accounts/ada/vault", "update", "back up anew", "rebuild", "all is back"])
@example(["back up", "erase", "erase", "erase a line", "accounts", "rebuild", "back up", "back up anew"])
@example(["back up", "erase a line", "vault/devices/laptop", "back up", "update", "rebuild", "back up"])
@example(["erase", "erase a line", "vault/devices/laptop", "update", "push all anew", "push some anew", "all is back"])
@example(["push all", "erase", "import", "an older vault", "push all", "push all anew", "rebuild", "push some anew"])
def test_what_was_erased_does_not_come_back_where_a_store_is_not_there(steps: list[str]) -> None:
    """siftd.db has all that the logs say, and more. A store, or a part of one, goes at any time and is back at another,
    as a disk that is not mounted; or it is put back as it was at first. What was erased is not shown meanwhile, nor in
    the store of vectors, nor sent to whoever makes these; nor is it in what an index shows that is made elsewhere of a
    backup that calls itself whole, or of what a server is sent, whichever it is to get. A push names what it holds back
    for that, and holds back nothing else. Once all is back, so is everything else."""
    with tempfile.TemporaryDirectory(prefix="siftd_gone_") as tmp:
        root, away, erased, sent = Path(tmp), list[tuple[Path, Path]](), set[str](), set[str]()
        accounts, index, old, tags = root / "accounts", root / "index.db", root / "siftd.db", root / "tags"
        said = {f"c{n}": [f"{who} {nth} of c{n}." for nth in (1, 2) for who in ("ask", "answer")] for n in range(8)}
        owners = dict.fromkeys(["c1", "c3", "c5", "c7"], "ada")
        _old_database_of(old, said, owners)
        logs: list[tuple[Vault, str, str]] = []
        for sid in ("c0", "c1", "c6", "c7", "c2", "c3", "c4", "c5"):  # siftd.db alone has the third and the fourth
            vault = Vault(
                account_dirs(accounts, "ada")[0] if sid in owners else root / "vault",
                "bench" if sid in ("c4", "c5") else "laptop",
            )
            source = imported_source(session_ref("claude_code", sid))
            if sid < "c6":
                log = root / f"{sid}.jsonl"
                lines = [_record("user" if text[:3] == "ask" else "assistant", text) for text in said[sid]]
                log.write_text("".join(json.dumps(line | {"sessionId": sid}) + "\n" for line in lines))
                source = capture_source(vault, CLAUDE, log, force=True).source
            logs.append((vault, source, sid))
        stores: dict[str, Any] = {"vault_dir": root / "vault", "accounts_dir": accounts, "annotations_dir": tags}
        stores |= {"legacy_db": old}
        where = {**stores, "index_path": index, "vectors_dir": root / "vectors", "device": "laptop"}
        ctx, on_servers = CallContext(**where, config_path=root / "none.toml"), dict[Path, set[str]]()
        in_p = (AnnotationEvent.placing(session_ref("claude_code", sid), "p", at=_AT, by="ada") for sid in said)
        append_annotations(tags, "laptop", in_p)

        class Listens(ConceptStubEmbedder):
            def embed(self, texts: Sequence[str], role: str = "document") -> np.ndarray:
                sent.update(texts)
                return super().embed(texts, role)

        def says(texts: Iterable[str]) -> set[str]:
            together = " ".join(texts)
            return {text for of in said.values() for text in of if text in together}

        def texts_in(index: Path) -> set[str]:
            with contextlib.closing(open_index_ro(index)) as conn:
                return {text for (text,) in conn.execute("SELECT text FROM searchidx_chunks")}

        def push(what: str) -> None:
            server = root / f"server {len(on_servers) if what.endswith('anew') else ''}"
            work, had = Store(server / "vault", server / "tags", "work"), on_servers.get(server, set())
            to_get = EVERYTHING if what.startswith("push all") else ("p",)
            done = push_to(ctx, Remote("work", "https://work.example", to_get, {}, "[auth]"), work)
            rebuild_index(index_path=(cold := root / "cold.db"), vault_dir=work.vault, build_atlas=False)
            on_servers[server] = has = says(texts_in(cold))
            cold.unlink()
            assert not (has - had) & erased
            here, held_back = Reader(root / "vault"), {one.log for one in done.erased_before}
            for at in (at for at in here.sources(device="laptop") if at.source == primary_of(at.source)):
                (sid,) = (sid for sid in said if conversation_named(at.source) == session_ref("claude_code", sid))
                is_said = not erased.isdisjoint(said[sid]) and bool(here.generation(at).erased)
                if at.source.startswith(OLD_NAMES):
                    assert str(at) not in held_back
                elif not erased.isdisjoint(said[sid]) and not is_said:
                    assert str(at) in held_back
                else:
                    not_read = done.left_out or (done.choice is not None and done.choice.unread)
                    assert str(at) not in held_back and (not_read or has >= {*said[sid]} - erased)

        def run(what: str) -> None:
            if what.startswith("push"):
                push(what)
            elif what == "import":
                if accounts.is_dir():  # or it would take in what is ada's as this machine's own
                    import_old_database(ctx)
            elif what.startswith("back up"):
                target = root / f"backup {len(list(root.glob('backup *'))) if what.endswith('anew') else ''}"
                was = _whole_at(target)
                back_up(target, **stores, index_path=index)
                if _whole_at(target) != was:
                    there = {"vault_dir": target / "vault", "accounts_dir": target / "accounts"}
                    elsewhere = root / "elsewhere.db"
                    rebuild_index(**there, legacy_db=target / "siftd.db", index_path=elsewhere, build_atlas=False)
                    assert not says(texts_in(elsewhere)) & erased
                    elsewhere.unlink()
            else:
                if what == "update":  # as `siftd ingest` does, which the harness's own logs are still there for
                    require_stores(index, vault_dir=root / "vault", accounts_dir=accounts, legacy_db=old)
                    for sid in ("c0", "c2"):
                        capture_source(Vault(root / "vault", "laptop"), CLAUDE, root / f"{sid}.jsonl", force=True)
                (rebuild_index if what == "rebuild" else update_index)(**where, embedder=Listens(), build_atlas=False)

        def come_back() -> None:
            while away:
                at, gone_to = away.pop()
                if at.is_dir():  # what was begun there meanwhile is under the disk
                    shutil.rmtree(at)
                gone_to.rename(at)

        run("update")
        every = texts_in(index)
        for vault in ("vault", "accounts/ada/vault"):
            shutil.copytree(root / vault, root / "older" / vault)
        for step in steps:
            if step in _PLACES:
                if (root / step).exists():
                    away.append((root / step, root / f"away {len(away)}"))
                    os.rename(*away[-1])
            elif step.startswith("an older"):
                if (vault := root / step.removeprefix("an older ")).exists():
                    away.append((vault, root / f"away {len(away)}"))
                    os.rename(*away[-1])
                    shutil.copytree(root / "older" / vault.relative_to(root), vault)
            elif step == "all is back":
                come_back()
            elif not step.startswith("erase"):
                try:
                    run(step)
                except (StoresGoneError, ValueError, VaultError, OSError) as exc:  # a server may have more by now
                    assert away or step == "import" or (step.startswith("push") and isinstance(exc, Diverged))
            elif logs and not away:
                vault, source, sid = logs.pop(0)
                at = Address(vault.device, source, *((1, 2) if step == "erase a line" else ()))
                with contextlib.suppress(VaultError):  # siftd.db alone has it, and it was not imported yet
                    vault.erase(at, reason="for good")
                    run("update")
                    erased.update(said[sid][1:2] if step == "erase a line" else said[sid])
                    sent.clear()
            assert not says(texts_in(index)) & erased and not says(sent) & erased, step
            assert not says(every - {*VectorStore(root / "vectors", Listens()).missing(every)}) & erased, step
        come_back()
        run("update")
        assert says(texts_in(index)) == says(every) - erased


@pytest.mark.parametrize("seen", [True, False], ids=["", "that no index has read"])
@pytest.mark.parametrize(
    ("harness", "what"),
    [pytest.param(harness, "all", id=harness.name) for harness in HARNESSES]
    + [pytest.param(pi_roam.HARNESS, "an agent's", id="an agent of pi_roam")]
    + [pytest.param(aider.HARNESS, "a line", id="a line of aider")],
)
def test_a_log_that_was_erased_and_is_taken_in_anew_goes_nowhere(
    tmp_path: Path, harness: Harness, what: str, seen: bool
) -> None:
    """Whichever harness wrote it, also one that keeps several conversations in a file, whether or not an index has
    ``seen`` it before; and also before the index has read it anew. Nor does what siftd.db has of them; but the others
    in the file are listed as before."""
    log, inputs = log_of_each_harness(tmp_path / "logs")[harness.name]
    vault, old = Vault(tmp_path / "vault", "laptop"), tmp_path / "siftd.db"
    ctx = CallContext(tmp_path / "index.db", vault.root, tmp_path / "tags", tmp_path / "vectors", old, device="laptop")
    capture_source(vault, CLAUDE, _log_of(tmp_path, "another"), force=True)

    def take_in(name: str | None = None) -> str:
        facts = HostFacts(None, None, inputs.get("tz", ZoneInfo("UTC")))
        return capture_source(vault, harness, log, source_id=name, host_facts=facts, force=True).source

    def listed(make: Callable[..., RebuildResult] = update_index, index: Path = ctx.index_path) -> set[str]:
        make(index_path=index, vault_dir=vault.root, legacy_db=old, device="laptop", build_atlas=False)
        with contextlib.closing(open_index_ro(index)) as conn:
            return {ref for (ref,) in conn.execute("SELECT canonical_ref FROM sessions")}

    def pushes_all_but(*held_back: str) -> bool:
        """To a new server, whether that is to get everything or by name the project that all is in."""
        for n, to_get in enumerate((EVERYTHING, ("p",))):
            work = Store(tmp_path / f"{len(list(tmp_path.iterdir()))}-{n}", tmp_path / f"tags-{n}", "work")
            done = push_to(ctx, Remote("work", "https://work.example", to_get, {}, "[auth]"), work)
            here, there = (
                {at.source for at in Reader(root).sources() if at.source == primary_of(at.source)}
                if (root / "vault.json").exists()
                else set[str]()
                for root in (vault.root, work.vault)
            )
            assert there.isdisjoint(held_back)
            if done.choice is None:
                assert there == here - {*held_back}
            else:
                assert "claude_code/another" in there or done.choice.unread
            assert [one.log for one in done.erased_before] == [str(Address("laptop", source)) for source in held_back]
        return True

    source, others = take_in(), {session_ref("claude_code", "another")}
    refs = listed(index=tmp_path / "elsewhere.db") - others
    in_p = [AnnotationEvent.placing(ref, "p", at=_AT, by="ada") for ref in sorted(refs | others)]
    append_annotations(ctx.annotations_dir, "laptop", in_p)
    _old_database_of(old, {parse_session_ref(ref)[1]: ["said before"] for ref in refs}, {}, harness.name)
    assert not seen or (listed() == refs | others and pushes_all_but())
    gone = refs if what == "all" else {min(refs, key=lambda ref: (-len(ref), ref))}
    if what == "all":
        erase_source(vault, Address("laptop", source), reason="for good")
    elif what == "a line":
        asked = next(n for n, line in enumerate(log.read_text().splitlines(), 1) if line.startswith("#### "))
        erase_source(vault, Address("laptop", source, 1, asked), reason="for good")
    else:
        erase_sources(vault, [Address("laptop", source)], refs=gone, reason="for good")
    left = refs - gone if what != "a line" else refs
    assert listed() == left | others and pushes_all_but()

    (device := vault.root / "devices" / "laptop").rename(tmp_path / "away")
    assert listed(rebuild_index) == refs - gone  # which siftd.db has
    take_in(), capture_source(vault, CLAUDE, tmp_path / "another.jsonl", force=True)
    assert pushes_all_but(source) and listed() == (refs | others) - gone and pushes_all_but(source)
    moved = take_in("moved")  # which nobody can tell by its name
    assert listed() == (refs | others) - gone and pushes_all_but(*sorted((source, moved)))
    shutil.rmtree(device)
    (tmp_path / "away").rename(device)
    assert listed() == left | others and pushes_all_but()


def test_where_nobody_knows_from_which_conversation_was_erased_a_person_can_say(tmp_path: Path) -> None:
    """siftd 0.18.0rc1 did not write it down. What only siftd.db has of Aider's is left out then, and the doctor says
    how many that is; an import leaves it there, and does not say that siftd.db is not needed, until it is told."""
    file, vault, old = (
        _FileOfSeveral(aider.HARNESS, tmp_path / "logs"),
        Vault(tmp_path / "vault", "laptop"),
        tmp_path / "siftd.db",
    )
    for name in ("A", "A", "B", "B"):
        file.goes_on(name)
    in_old = {parse_session_ref(file.ref(name))[1]: [*file.said[name], f"{name} said it to 0.17."] for name in "AB"}
    _old_database_of(old, {**in_old, "in-no-file": ["Z says 1."]}, {}, "aider")
    source = capture_source(
        vault, aider.HARNESS, file.path, host_facts=HostFacts(tz=ZoneInfo("UTC")), force=True
    ).source
    paths = {
        "index": "index.db",
        "vault": "vault",
        "annotations": "tags",
        "vectors": "vectors",
        "legacy-db": "siftd.db",
    }

    (tmp_path / "config.toml").touch()

    def siftd(*argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        named = [
            f"--{flag}={tmp_path / name}"
            for flag, name in {**paths, "accounts": "none", "config": "config.toml"}.items()
        ]
        return main([*named, *argv], stdout=out, stderr=err), out.getvalue(), err.getvalue()

    def told() -> list[str]:
        assert siftd("ingest", "--skip-capture", "--no-atlas", "--no-embed")[0] == 0
        return [one["note"] for one in json.loads(siftd("doctor", "--json")[1])["findings"] if one["kind"] == "unsure"]

    assert told() == []
    vault.erase(Address(vault.device, source, 1, 3), reason="as 0.18.0rc1 did")
    (note,) = told()
    assert note.startswith(f"1 conversation that only {old} has is left out of the index") and source in note
    assert "`siftd db import --unsure` takes it in" in note
    rc, out, err = siftd("db", "import")
    assert rc == 1 and "you can delete it" not in out and "3 conversations stay in siftd.db alone" in err
    assert "`siftd db import --unsure`" in err and siftd("db", "import")[0] == 1
    rc, out, err = siftd("db", "import", "--unsure")
    assert rc == 0 and "stay" not in err and "you can delete it" in out and told() == []
    with contextlib.closing(open_index_ro(tmp_path / "index.db")) as conn:
        listed = {ref for (ref,) in conn.execute("SELECT canonical_ref FROM sessions")}
    assert listed == {file.ref("A"), file.ref("B"), session_ref("aider", "in-no-file")}
    assert siftd("db", "import")[0] == 0


def _whole_at(backup: Path) -> str | None:
    """When a backup says that it was whole."""
    return json.loads((backup / MARKER).read_text()).get("at") if (backup / MARKER).is_file() else None


class _FileOfSeveral:
    """A log of a harness that keeps several conversations in one file. Each is called by a letter, and says a question
    and an answer of two lines in turn: ``said``, by now, line by line."""

    def __init__(self, harness: Harness, root: Path) -> None:
        self.harness, self.said, self._agents = harness, dict[str, list[str]](), dict[str, int]()
        root.mkdir()
        self.path = root / (".aider.chat.history.md" if harness is aider.HARNESS else "opencode.db")
        if harness is pi_roam.HARNESS:
            self._roam = RoamSession(root, "roam")
            self.path = self._roam.path
        elif harness is opencode.HARNESS:
            self._write("CREATE TABLE session (id, directory, parent_id, time_created, time_updated)")
            for table in ("message (id, session_id", "part (id, message_id, session_id"):
                self._write(f"CREATE TABLE {table}, data, time_created, time_updated)")

    def _write(self, statement: str, values: tuple[Any, ...] = ()) -> None:
        with contextlib.closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute(statement, values)

    def ref(self, name: str) -> str:
        nth = ord(name) - ord("A")
        if self.harness is pi_roam.HARNESS:
            sid = f"roam.{self._agents[name]}" if nth else "roam"
        elif self.harness is opencode.HARNESS:
            sid = f"oc-{name}"
        else:
            sid = f"{hashlib.sha256(str(self.path.resolve()).encode()).hexdigest()[:12]}::2025-07-15T{nth:02}:00:00"
        return session_ref(self.harness.name, sid)

    def goes_on(self, name: str) -> None:
        """Aider only writes on at the end of its file, where the last one is."""
        is_new, lines = name not in self.said, self.said.setdefault(name, [])
        is_answer, nth = len(lines) % 3 > 0, ord(name) - ord("A")
        said = [f"{name} says {len(lines) + n}." for n in ((1, 2) if is_answer else (1,))]
        lines += said
        text = "\n".join(said)
        if self.harness is pi_roam.HARNESS:
            if is_new:
                self._agents[name] = self._roam.send_agent(1) if nth else 1
            (self._roam.answer if is_answer else self._roam.ask)(self._agents[name], text)
        elif self.harness is opencode.HARNESS:
            at, who = 1752573600000 + 1000 * len(lines), {"role": "assistant" if is_answer else "user"}
            if is_new:
                self._write("INSERT INTO session VALUES (?, '/work', NULL, ?, ?)", (f"oc-{name}", at, at))
            row = (f"{name}{len(lines)}", f"oc-{name}")
            self._write("INSERT INTO message VALUES (?, ?, ?, ?, ?)", (*row, json.dumps(who), at, at))
            part = json.dumps({"type": "text", "text": text})
            self._write("INSERT INTO part VALUES (?, ?, ?, ?, ?, ?)", (f"part {text}", *row, part, at, at))
        else:
            header = f"# aider chat started at 2025-07-15 {nth:02}:00:00\n\n" if is_new else ""
            with self.path.open("a") as log:
                log.write(f"{header}{'' if is_answer else '#### '}{text}\n\n")


_OF_SEVERAL = st.one_of(
    st.sampled_from(
        [(step,) for step in ("index", "import", "index", "import", "rebuild", "spread", "goes on", "another")]
    ),
    st.tuples(st.just("erase"), st.integers(0, 20)),  # a line
    st.tuples(st.just("erase"), st.sampled_from(["the file", "what it was first", "the last one"])),
    st.tuples(st.just("erased by 0.18.0rc1"), st.just("the file") | st.integers(0, 20)),
)


@settings(max_examples=40, deadline=None)
@given(
    harness=st.sampled_from([aider.HARNESS, opencode.HARNESS, pi_roam.HARNESS]),
    several=st.integers(1, 3),
    steps=st.lists(_OF_SEVERAL, max_size=6),
    late=st.sampled_from([0, 0, 1, 2]),
    another=st.booleans(),
)
@example(aider.HARNESS, 2, [("index",), ("erase", 2), ("import",)], 0, True)
@example(aider.HARNESS, 2, [("erase", "the file"), ("index",), ("goes on",)], 0, True)
@example(aider.HARNESS, 2, [("index",), ("import",), ("erase", "the file")], 0, True)
@example(aider.HARNESS, 2, [("index",), ("erased by 0.18.0rc1", 2), ("import",)], 0, True)
@example(opencode.HARNESS, 1, [("index",), ("erase", "the last one"), ("another",), ("import",)], 0, True)
@example(opencode.HARNESS, 3, [("another",), ("erase", "what it was first"), ("import",)], 0, True)
@example(opencode.HARNESS, 2, [("index",), ("erased by 0.18.0rc1", "the file"), ("another",), ("import",)], 0, True)
@example(opencode.HARNESS, 1, [("import",), ("erase", "the file"), ("goes on",)], 1, False)
@example(opencode.HARNESS, 1, [("goes on",), ("erase", "what it was first"), ("goes on",)], 0, False)
@example(opencode.HARNESS, 2, [("erase", "the file"), ("another",), ("goes on",)], 0, False)
@example(opencode.HARNESS, 1, [("import",), ("erase", "the file"), ("spread",), ("goes on",)], 1, False)
@example(pi_roam.HARNESS, 2, [("import",), ("erase", "the file"), ("goes on",)], 1, False)
@example(pi_roam.HARNESS, 2, [("import",), ("erase", "the last one")], 1, False)
@example(pi_roam.HARNESS, 3, [("index",), ("erase", "the last one"), ("import",)], 0, True)
@example(aider.HARNESS, 2, [("index",), ("erase", 0), ("goes on",)], 1, False)
@example(aider.HARNESS, 2, [("index",), ("erased by 0.18.0rc1", 2)], 0, True)
@example(aider.HARNESS, 1, [("index",), ("import",), ("erase", "the file")], 2, False)
@example(aider.HARNESS, 2, [("index",), ("erased by 0.18.0rc1", 2), ("import",)], 0, False)
@example(aider.HARNESS, 2, [("index",), ("erase", 4), ("import",)], 0, False)
def test_an_erasure_from_a_file_of_several_conversations_is_of_those_alone(
    harness: Harness, several: int, steps: list[tuple[Any, ...]], late: int, another: bool
) -> None:
    """siftd.db says more of each than the file, and may have one that is in no file. The first ``late`` steps are gone
    before the file is captured. Whatever is erased, by its address or
    by the conversation, also before an index has read it, no index gives back: not one that is made from nothing, nor
    one of a backup that calls itself whole, or of what a server is sent; and none of it goes to whoever makes vectors.
    Nor does the next capture bring it in again, though OpenCode has it still, with whatever is said there since.
    All others are listed as before, and once an import says that siftd.db is not needed, the vault has all that they
    say. Where 0.18.0rc1 erased, nobody knows from which it was: then an import says so, and takes them in if told."""
    with tempfile.TemporaryDirectory(prefix="siftd_several_") as tmp, contextlib.ExitStack() as clock:
        root, sent, ticks = Path(tmp), set[str](), itertools.count(time.time() - 10**6)
        clock.enter_context(vault_clock(lambda: next(ticks)))  # each erasure at a time of its own
        file, vault, old = _FileOfSeveral(harness, root / "logs"), Vault(root / "vault", "laptop"), root / "siftd.db"
        stores: dict[str, Any] = {"vault_dir": vault.root, "accounts_dir": None, "legacy_db": old}
        ctx = CallContext(root / "index.db", annotations_dir=root / "tags", vectors_dir=None, device="laptop", **stores)
        for name in "ABC"[:several]:
            file.goes_on(name), file.goes_on(name)
        in_old = {name: {*texts, f"{name} said it to 0.17."} for name, texts in file.said.items()}
        refs = {name: file.ref(name) for name in file.said}
        if another:
            in_old["Z"], refs["Z"] = {"Z says 1."}, session_ref(harness.name, "in-no-file")
        _old_database_of(old, {parse_session_ref(refs[n])[1]: sorted(in_old[n]) for n in in_old}, {}, harness.name)
        kept: list[dict[str, set[str]]] = []  # what is left of each generation, by whose it is
        gone, touched, untold, source = set[str](), set[str](), False, Address("laptop", "none")
        named, left_out = set[str](), set[str]()  # of a database: by its erasures, and once all of it was erased

        class Listens(ConceptStubEmbedder):
            def embed(self, texts: Sequence[str], role: str = "document") -> np.ndarray:
                sent.update(texts)
                return super().embed(texts, role)

        def capture() -> Address:
            facts = HostFacts(tz=ZoneInfo("UTC"))
            done = capture_source(vault, harness, file.path, host_facts=facts, force=True)
            gone.update(*(file.said[name] for name in left_out))  # nor does anything more of these come in
            now = {name: {*texts} for name, texts in file.said.items() if name not in left_out}
            if done.address.generation == 1 and done.primary.reason != "unchanged":
                kept.clear()  # A database has another name after it was erased, and an ingest reads it at once.
                index_at(ctx.index_path, update_index) if ctx.index_path.exists() else None
            if harness is not opencode.HARNESS:
                kept[:] = [{name: texts - gone for name, texts in now.items()}]
            elif done.primary.reason != "unchanged":  # which has all of it again
                kept.append(now)
            return Address("laptop", done.source)

        def says(texts: Iterable[str]) -> set[str]:
            together = " ".join(texts)
            return {text for said in (*in_old.values(), *file.said.values()) for text in said if text in together}

        def index_at(path: Path, make: Callable[..., RebuildResult] = rebuild_index, **where: Any) -> tuple[set, set]:
            """The conversations that it lists, and what it says."""
            make(index_path=path, **{**stores, "device": "laptop", "build_atlas": False, **where})
            with contextlib.closing(open_index_ro(path)) as conn:
                listed = {ref for (ref,) in conn.execute("SELECT canonical_ref FROM sessions")}
                return listed, says(text for (text,) in conn.execute("SELECT text FROM searchidx_chunks"))

        def in_the_vault() -> set[str]:
            found = list[bytes]()
            for at in vault.sources():
                for n in range(vault.generation(at).address.generation or 0):
                    if (gen := vault.generation(replace(at, generation=n + 1))).shape == "lines":
                        found += (line.data or b"" for line in vault.lines(gen.address))
                    elif not gen.erased:
                        found.append(vault.read(gen.address))
            return says(text.decode(errors="replace") for text in found)

        def erase(what: str | int, by_rc1: bool) -> None:
            nonlocal untold
            at, whole = source, [n for n, left in enumerate(kept, 1) if any(left.values())]
            if what == "the last one":
                name = [*file.said][-1] if ctx.index_path.exists() else ""
                if not name:
                    return
                with contextlib.suppress(CannotErase, FileNotFoundError):  # as there are others, or no index knows it
                    erase_conversation(session_id(refs[name]), index_path=ctx.index_path, device="laptop", **stores)
                    texts = {text for left in kept for text in left.pop(name, ())}
                    gone.update(texts, in_old.get(name, ())), touched.add(name)
                    left_out.update({name} if harness is opencode.HARNESS else ())
                return
            if isinstance(what, int):
                rows = [row for row in vault.lines(source) if row.data] if harness.lines else []
                rows = rows if harness.journal is None else [row for row in rows if b" says " in (row.data or b"")]
                if not rows or (by_rc1 and harness.journal):
                    return
                row = rows[what % len(rows)]
                at, text = row.address, row.data or b""
                here = {name for name, texts in kept[0].items() for one in texts if one.encode() in text}
                if harness is aider.HARNESS:  # The one that it was in; and that it is read as, once a header is gone.
                    left = [line.data or b"" for line in itertools.islice(vault.lines(source), at.line)]
                    for lines in left, file.path.read_bytes().splitlines()[: at.line]:
                        here.add([*file.said][max(b"".join(lines).count(b"# aider chat") - 1, 0)])
                touched.update(here), gone.update(one for of in kept[0].values() for one in of if one.encode() in text)
            elif by_rc1 and harness.journal:
                return
            else:
                if what == "what it was first":
                    at, whole = replace(source, generation=1), [n for n in whole if n == 1]
                for n in whole:
                    touched.update(kept[n - 1])
                    gone.update(*kept[n - 1].values(), *(in_old.get(name, ()) for name in kept[n - 1]))
            facts = vault.generation(Address("laptop", f"{source.source}/facts.json"))
            is_unread = harness is aider.HARNESS and bool(facts.erased)  # as its time zone went with the file before
            untold |= by_rc1 or is_unread
            if by_rc1:
                vault.erase(at, reason="as 0.18.0rc1 did")
            else:
                erase_source(vault, at, reason="for good")
            named.update(*(kept[n - 1] for n in whole if not by_rc1))
            for left in kept if at.line else (kept[n - 1] for n in whole):
                for name in left:
                    left[name] = left[name] - gone if at.line else set()
            if harness is opencode.HARNESS and not any(any(left.values()) for left in kept):
                left_out.update(named)

        for nth, (how, *what) in enumerate([*steps, *[("index",)] * (late + 1 - len(steps))]):
            if nth == late:
                source = capture()
            if how in ("index", "rebuild"):
                index_at(ctx.index_path, update_index if how == "index" else rebuild_index)
            elif how == "spread":  # as each ingest does first
                spread_erasures(vault)
            elif how in ("goes on", "another"):
                name = [*file.said][-1] if how == "goes on" else chr(ord([*file.said][-1]) + 1)
                file.goes_on(name)
                source = capture() if nth >= late else source
                refs[name] = file.ref(name)
            elif how == "import":
                index_at(ctx.index_path, update_index)
                done = import_old_database(ctx)
                assert not done.left or untold
                assert done.left or in_the_vault() >= set().union(*(in_old[name] for name in in_old.keys() - touched))
            elif nth >= late:
                erase(*what, by_rc1=how != "erase")

        gone -= set().union(*kept[-1].values())  # it is said again by the file as it was captured last
        if untold:  # What the vault itself has is not hidden: a person may have imported it since.
            gone -= in_the_vault()
        listed, shown = index_at(ctx.index_path, update_index)
        anew = index_at(root / "anew.db", embedder=Listens(), vectors_dir=root / "vectors")
        assert not gone & (shown | anew[1] | says(sent)) and anew == (listed, shown)
        assert untold or listed >= {refs[name] for name in in_old.keys() - touched}
        if harness is not aider.HARNESS:  # where the line that begins it may be what was erased
            assert listed >= {refs[name] for name, left in kept[-1].items() if left}
        work = Store(root / "server" / "vault", root / "server" / "tags", "work")
        push_to(ctx, Remote("work", "https://work.example", EVERYTHING, {}, "[auth]"), work)
        assert not gone & index_at(root / "server.db", vault_dir=work.vault, legacy_db=None)[1]
        back_up(target := root / "backup", **stores, annotations_dir=ctx.annotations_dir, index_path=ctx.index_path)
        assert _whole_at(target)
        there = {"vault_dir": target / "vault", "legacy_db": target / "siftd.db"}
        assert not gone & index_at(root / "elsewhere.db", **there)[1]
        assert spread_erasures(vault).held_by or untold or not gone & in_the_vault()
        if untold:
            index_at(ctx.index_path, update_index)
            assert not import_old_database(ctx, unsure=True).left
            assert in_the_vault() >= set().union(*(in_old[name] for name in in_old.keys() - touched))


@pytest.mark.parametrize("anew", [False, True], ids=["updated in place", "made anew"])
def test_nothing_on_the_disk_says_what_was_erased(tmp_path: Path, anew: bool) -> None:
    """Neither a page of the index that is free again, nor its search tables, nor a vector, whoever made that."""
    vault = Vault(tmp_path / "vault", "laptop")
    logs = {name: tmp_path / f"{name}.jsonl" for name in ("gone", "kept", "agent")}

    def says(name: str, nth: int) -> None:
        said = " ".join(f"{name}{word}{nth}" for word in ("quokka", "xylophone", "zeppelin")) + " and more " * 300
        with logs[name].open("a") as log:
            log.write(json.dumps(_record("user", said) | {"sessionId": name, "uuid": f"{name}-{nth}"}) + "\n")
            log.write(json.dumps(_record("assistant", said) | {"sessionId": name, "uuid": f"{name}-r{nth}"}) + "\n")
        capture_source(vault, claude_code.HARNESS, logs[name], force=True)

    index, vectors, texts = tmp_path / "index.db", tmp_path / "vectors", set[str]()
    stores = {"index_path": index, "vault_dir": vault.root, "vectors_dir": vectors}
    before, now = ConceptStubEmbedder("before"), ConceptStubEmbedder("now")
    for nth in range(4):
        for name in logs:
            says(name, nth)
        update_index(**stores, embedder=before if nth < 2 else now)
        with contextlib.closing(open_index_ro(index)) as conn:
            texts |= {text for (text,) in conn.execute("SELECT text FROM searchidx_chunks")}

    def left_of(name: str) -> set[str]:
        words = [f"{name}{word}{nth}".encode() for word in ("quokka", "xylophone", "zeppelin") for nth in range(4)]
        read = {path.name for path in (index, *vectors.glob("*/*")) if any(w in path.read_bytes() for w in words)}
        about = [text for text in texts if words[0][:-1].decode() in text]
        made = {who.identity for who in (before, now) if len(VectorStore(vectors, who).missing(about)) < len(about)}
        return read | made

    assert left_of("gone") == left_of("kept") == {"index.db", "before", "now"}
    erase_source(vault, Address("laptop", "claude_code/gone"))
    (rebuild_index if anew else update_index)(**stores, embedder=now)
    assert left_of("gone") == set()
    assert left_of("kept") == {"index.db", "before", "now"}
