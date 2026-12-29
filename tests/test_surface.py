"""Tests for ``siftd.surface`` (faceplate ops, painted/mistune renderers, MCP server) and ``siftd.cli``."""

from __future__ import annotations

import base64
import contextlib
import errno
import fcntl
import functools
import gzip
import hashlib
import importlib.util
import io
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import socket
import sqlite3
import string
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import tracemalloc
import types
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

import anyio
import httpx
import pytest
import rawcask._zstd as rawcask_zstd
import tomlkit
from faceplate import Answer, BadInput, Caller, NotFound, Remainder, Unavailable, input_schema, to_json
from faceplate import call as faceplate_call
from ftsvec import EmbedderUnavailable, VectorStore
from harnesslog import Harness, discover
from harnesslog.decoders import HARNESSES, claude_code
from hypothesis import assume, example, given, settings
from hypothesis import strategies as st
from rawcask import Address, Erased, Pass, Reader, Vault, VaultError
from test_capture_vault import LOG_FOLDERS, log_of_each_harness
from verify.helpers import (
    DAMAGES,
    LOG_DAMAGES,
    SAID,
    ConceptStubEmbedder,
    EmbeddingServer,
    RoamSession,
    build_rich_v16_db,
    damage_account,
    damage_store,
    own_home,
    seed_topic_vault,
)

from siftd.annotations import AnnotationEvent, append_annotation
from siftd.capture import scan_vault_sources
from siftd.capture import vault as capture_vault
from siftd.capture.exchange import ANNOTATIONS, ERASURES, ExchangeError, Held, Parcel, Store, Tail, TooLarge, pull
from siftd.capture.vault import in_bytes, note_received
from siftd.capture.wire import MAX_HELD, MAX_PACKED, MAX_PARCEL, MAX_WORDS, PROTOCOL, held_to_json, parcel_to_json
from siftd.cli import main as cli_main
from siftd.cli.progress import Line
from siftd.config import device_name
from siftd.ids import session_id, session_ref
from siftd.index import (
    EMBEDDER_BACKENDS,
    FOLD_VERSION,
    EmbedderConfigError,
    EmbedderExtraMissingError,
    IndexBusyError,
    IndexUnavailableError,
    RebuildResult,
)
from siftd.index import query as idx_query
from siftd.index import rebuild as idx_rebuild
from siftd.index import schema as idx_schema
from siftd.index import tagmut as idx_tagmut
from siftd.index import update as idx_update
from siftd.index.embedder import EmbedderSettings, FastEmbedder, Making
from siftd.index.ledger import UNNAMED
from siftd.index.lineage import SpawnCall, agents_named
from siftd.index.schema import survey_turn
from siftd.keys import KEYS, dotted, key_for, misread, parts_of, unknown_keys
from siftd.legacy.reader import read_legacy_db
from siftd.legacy.rows import read_rows
from siftd.paths import (
    account_dirs,
    config_file,
    credential_file,
    data_dir,
    list_accounts,
    log_file,
    pricing_override_file,
    vault_dir,
)
from siftd.peek import FollowTurn, LiveSession
from siftd.peek.board import LiveBoard
from siftd.pricing import load_pricing_reference
from siftd.progress import each
from siftd.surface import journal, mcp_server, render
from siftd.surface.backup import MARKER, back_up
from siftd.surface.credentials import Issuer, current
from siftd.surface.current import RUNNERS, current_session
from siftd.surface.erase import erased_logs
from siftd.surface.importing import CannotImport, import_old_database
from siftd.surface.install import this_install
from siftd.surface.live import Archive, LiveDesk
from siftd.surface.ops import CallContext, build_faces, changes_the_archive, default_call_context, translate_error
from siftd.surface.outline import LONG_TEXT, LONG_TURN, cut, outline, shortened
from siftd.surface.remote import HttpSide, Remote, RemoteError
from siftd.surface.room import outline_that_fits, size, turns_that_fit
from siftd.surface.skill import WRITTEN, skill_file, skill_text
from siftd.surface.sync_desk import SyncDesk
from siftd.surface.when import bound, told

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _nobody_s_archive(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """A command that a test gives no path falls back to an empty folder, never to the archive, or the skills, of
    whoever runs it."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    for kind in ("DATA", "CONFIG", "STATE", "CACHE"):
        monkeypatch.setenv(f"XDG_{kind}_HOME", str(tmp_path_factory.mktemp(kind.lower())))


SAMPLE_CONV_ROW = {
    "id": "s_abc123456789012345678901",
    "started_at": "2026-12-09T10:00:00Z",
    "workspace": "/home/me/proj",
    "model": "claude-sonnet-4-5",
    "harness": "claude_code",
    "prompts": 2,
    "tokens": 1250,
    "cost": 0.0125,
    "tags": ["work:review"],
}

SAMPLE_CONV_DETAIL = {
    "conversation": {
        "id": "s_abc123456789012345678901",
        "workspace": "/home/me/proj",
        "harness": "claude_code",
        "model": "claude-sonnet-4-5",
        "started_at": "2026-12-09T10:00:00Z",
        "branch": "main",
        "tags": ["work:review"],
        "turns": [
            {
                "prompt": "Check **README** please",
                "narrative": [
                    {"type": "thinking", "content": "Inspect the README first.", "event_id": "e_r1"},
                    {"type": "text", "content": "Here is the summary:\n\n- clean\n- concise", "event_id": "e_r1"},
                    {"type": "tool_call", "name": "Read", "count": 1, "status": "success"},
                ],
            }
        ],
    }
}


def _ctx(tmp_path: Path) -> CallContext:
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "config.toml").touch()  # what a command is told to go by has to be there
    return CallContext(
        index_path=tmp_path / "index.db",
        vault_dir=tmp_path / "vault",
        annotations_dir=tmp_path / "annotations",
        vectors_dir=tmp_path / "vectors",
        legacy_db=tmp_path / "siftd.db",
        actor="tester",
        device="MyHost.local",
        config_path=tmp_path / "config.toml",
    )


def _op(name: str, default_ctx: CallContext | None = None):
    catalog = build_faces(default_context=default_ctx)
    return catalog, next(op for op in catalog.ops if op.name == name)


# --- faceplate ops & error translation ---------------------------------------


def test_build_faces_catalog_and_schemas() -> None:
    catalog = build_faces()
    names = {op.name for op in catalog.ops}
    assert names == {
        "capture",
        "erase",
        "ingest",
        "rebuild",
        "doctor",
        "search",
        "project",
        "query",
        "show",
        "tag",
        "export",
        "stats",
    }
    for op in catalog.ops:
        schema = input_schema(op)
        assert schema["type"] == "object"
        assert "properties" in schema and "required" in schema


def test_translate_error_domain_mapping() -> None:
    busy = translate_error(IndexBusyError("locked"))
    assert isinstance(busy, Unavailable) and busy.retry_after == 1
    assert isinstance(translate_error(IndexUnavailableError("missing")), Unavailable)
    assert isinstance(translate_error(EmbedderUnavailable("offline")), Unavailable)
    assert isinstance(translate_error(EmbedderConfigError("bad embed config")), BadInput)
    assert isinstance(translate_error(EmbedderExtraMissingError("missing embed-local")), BadInput)
    assert isinstance(translate_error(VaultError("source-unknown", "x")), NotFound)
    assert isinstance(translate_error(VaultError("address-invalid", "x")), BadInput)
    assert isinstance(translate_error(VaultError("chunk-missing", "x")), Unavailable)
    assert str(translate_error(OSError(errno.ENOSPC, "no room", "/there"))) == "no room: /there"
    with contextlib.closing(sqlite3.connect(":memory:")) as conn, pytest.raises(sqlite3.OperationalError) as full:
        conn.execute("PRAGMA max_page_count = 1")
        conn.executescript("CREATE TABLE a (b); CREATE TABLE c (d);")
    assert str(translate_error(full.value)) == "database or disk is full"
    assert isinstance(translate_error(FileNotFoundError("no such session")), NotFound)
    assert isinstance(translate_error(ValueError("bad query")), BadInput)
    boxed = translate_error(OSError(errno.EROFS, "Read-only file system", "/data/index.db.lock"))
    assert isinstance(boxed, Unavailable) and "/data/index.db.lock (Read-only file system)" in boxed.message
    assert translate_error(RuntimeError("unexpected")) is None


def test_ops_query_show_search_stats_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(tmp_path)
    seen: dict[str, Any] = {}

    def fake_list(index_path, **kw):
        seen["list"] = (index_path, kw)
        return {"conversations": [SAMPLE_CONV_ROW]}

    def fake_detail(index_path, sid, **kw):
        seen["detail"] = (index_path, sid, kw)
        return None if sid == "missing" else SAMPLE_CONV_DETAIL

    def fake_search(index_path, q, **kw):
        seen["search"] = (index_path, q, kw)
        return {
            "q": q,
            "mode": "fts",
            "results": [{"conversation_id": SAMPLE_CONV_ROW["id"], "score": 0.9, "best_excerpt": ">>>sqlite<<< lock"}],
        }

    def fake_stats(index_path, **kw):
        seen["stats"] = kw
        return {"counts": {"conversations": 3}}

    def fake_econ(index_path, **kw):
        seen["economy"] = kw
        return {"conversations": 3, "cost": {"total": 1.25}}

    monkeypatch.setattr(idx_query, "list_conversations", fake_list)
    monkeypatch.setattr(idx_query, "get_conversation_detail", fake_detail)
    monkeypatch.setattr(idx_query, "turn_of_event", lambda _p, _id: None)
    monkeypatch.setattr(idx_query, "search_index", fake_search)
    monkeypatch.setattr(idx_query, "get_stats", fake_stats)
    monkeypatch.setattr(idx_query, "get_stats_economy", fake_econ)

    caller = Caller("python", ctx)

    cat, op_q = _op("query")
    ans_q = faceplate_call(
        cat, op_q, {"owner": "alice", "n": "10", "visible": "opening,harness"}, source="text", caller=caller
    )
    assert to_json(ans_q)["conversations"][0]["id"] == SAMPLE_CONV_ROW["id"]
    assert seen["list"][1]["owner"] == "alice"
    assert seen["list"][1]["visible"] >= {"opening", "harness"}

    _, op_show = _op("show")
    ans_show = faceplate_call(
        cat, op_show, {"session_id": SAMPLE_CONV_ROW["id"], "metrics": True}, source="json", caller=caller
    )
    assert to_json(ans_show)["conversation"]["id"] == SAMPLE_CONV_ROW["id"]
    assert seen["detail"][2]["visible"] == frozenset({"lineage", "metrics"})
    with pytest.raises(NotFound):
        faceplate_call(cat, op_show, {"session_id": "missing"}, source="json", caller=caller)

    _, op_search = _op("search")
    ans_s = faceplate_call(cat, op_search, {"q": "sqlite lock", "owner": "bob"}, source="text", caller=caller)
    assert to_json(ans_s)["mode"] == "fts" and seen["search"][2]["owner"] == "bob"
    with pytest.raises(BadInput):
        faceplate_call(cat, op_search, {"q": "   "}, source="text", caller=caller)

    _, op_stats = _op("stats")
    assert to_json(faceplate_call(cat, op_stats, {}, source="json", caller=caller))["counts"]["conversations"] == 3
    assert (
        to_json(faceplate_call(cat, op_stats, {"economy": True, "model": "sonnet"}, source="json", caller=caller))[
            "cost"
        ]["total"]
        == 1.25
    )
    assert seen["economy"]["model"] == "sonnet"

    _, op_export = _op("export")
    ans_exp = faceplate_call(cat, op_export, {"format": "md"}, source="json", caller=caller)
    exp_json = to_json(ans_exp)
    assert exp_json["count"] == 1 and "# /home/me/proj" in exp_json["content"]
    with pytest.raises(NotFound):
        faceplate_call(cat, op_export, {"ids": ["missing"]}, source="json", caller=caller)


def test_ops_capture_erase_rebuild_ingest_tag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(tmp_path)
    caller = Caller("python", ctx)
    cat = build_faces()
    ops = {op.name: op for op in cat.ops}

    sample_addr = Address("myhost-local", "claude_code/s1", 1)
    sample_pass = Pass(address=sample_addr, reason="new", lines=4, bytes=120, held=0, chunks=("abc",))
    sample_cap = capture_vault.CaptureResult(
        source="claude_code/s1",
        address=sample_addr,
        primary=sample_pass,
        side_passes={},
        facts_pass=sample_pass,
    )

    still = Pass(address=sample_addr, reason="unchanged", lines=0, bytes=0, held=0, chunks=())
    unchanged = replace(sample_cap, source="claude_code/s2", primary=still)
    monkeypatch.setattr(capture_vault, "capture_all", lambda vault, **kw: [sample_cap, unchanged])
    monkeypatch.setattr(capture_vault, "capture_source", lambda vault, h, p, **kw: sample_cap)
    monkeypatch.setattr(
        capture_vault, "erase_source", lambda vault, addr, **kw: Erased(removed=("chunk1",), held_by=())
    )
    fake_rebuild = lambda **kw: RebuildResult(  # noqa: E731
        index_path=ctx.index_path,
        sessions_indexed=5,
        from_vault=4,
        from_legacy=1,
        annotations_applied=2,
        chunks_with_vectors=10,
        atlas_status="ready",
        not_indexed={"commands": 2, "empty": 1},
        vectors_taken_over=7,
        vectors_embedded=2,
        old_vectors_note="only 7 vectors were taken from /old/embeddings.db: it could not be read (disk I/O error)",
        not_recognized=1204,
    )
    monkeypatch.setattr(idx_rebuild, "rebuild_index", fake_rebuild)
    monkeypatch.setattr(idx_update, "update_index", fake_rebuild)
    monkeypatch.setattr(
        idx_tagmut,
        "apply_tag_mutation",
        lambda **kw: {
            "action": kw["action"],
            "results": [{"tag": t, "status": "applied", "count": 1} for t in kw["tags"]],
        },
    )

    # capture (all + single path + bad harness)
    cap_out = to_json(faceplate_call(cat, ops["capture"], {"harness": "claude_code"}, source="json", caller=caller))
    assert cap_out["captured"] == 2 and cap_out["device"] == "myhost-local"
    assert [log["source"] for log in cap_out["results"]] == ["claude_code/s1"]  # with which something happened
    cap_single = to_json(
        faceplate_call(
            cat,
            ops["capture"],
            {"harness": "claude_code", "path": str(FIXTURES / "claude_code_minimal.jsonl")},
            source="json",
            caller=caller,
        )
    )
    assert cap_single["results"][0]["source"] == "claude_code/s1"
    with pytest.raises(BadInput):
        faceplate_call(cat, ops["capture"], {"harness": "nonexistent"}, source="json", caller=caller)

    # erase (valid + invalid cap address)
    er_out = to_json(
        faceplate_call(
            cat,
            ops["erase"],
            {"address": "cap:myhost-local/claude_code/s1@1:2", "reason": "pii"},
            source="json",
            caller=caller,
        )
    )
    assert er_out["removed_chunks"] == ["chunk1"]
    with pytest.raises(BadInput):
        faceplate_call(cat, ops["erase"], {"address": "cap:not-an-address"}, source="json", caller=caller)

    # rebuild & ingest
    reb_out = to_json(faceplate_call(cat, ops["rebuild"], {"atlas": False}, source="json", caller=caller))
    assert reb_out["sessions_indexed"] == 5 and isinstance(reb_out["index_path"], str)
    assert (reb_out["vectors_taken_over"], reb_out["vectors_embedded"]) == (7, 2)
    vectors, unknown = reb_out["remainder"]
    assert vectors["kind"] == "old-vectors" and "only 7 vectors" in vectors["note"]
    assert (unknown["kind"], unknown["count"], reb_out["not_recognized"]) == ("not-recognized", 1204, 1204)
    assert "1,204 records" in unknown["note"] and "`siftd doctor`" in unknown["note"]
    ing_out = to_json(faceplate_call(cat, ops["ingest"], {"skip_capture": True}, source="json", caller=caller))
    assert ing_out["remainder"] == reb_out["remainder"]
    assert ing_out["capture"] is None and ing_out["index"]["from_vault"] == 4
    left_out = {"not_indexed": 3, "not_indexed_commands": 2, "not_indexed_empty": 1}
    assert reb_out.items() >= left_out.items() and ing_out["index"].items() >= left_out.items()
    assert "3 conversations with nothing said in them are not listed." in render.render_markdown(
        reb_out, op_name="rebuild"
    )
    ing_full = to_json(faceplate_call(cat, ops["ingest"], {}, source="json", caller=caller))
    assert ing_full["capture"]["captured"] == 2

    # tag validation + apply
    tag_out = to_json(
        faceplate_call(
            cat, ops["tag"], {"action": "apply", "entity_id": "s_1", "tags": ["pin"]}, source="json", caller=caller
        )
    )
    assert tag_out["results"] == [{"tag": "pin", "status": "applied", "count": 1}]
    with pytest.raises(BadInput):
        faceplate_call(cat, ops["tag"], {"action": "apply", "tags": ["pin"]}, source="json", caller=caller)
    with pytest.raises(BadInput):
        faceplate_call(cat, ops["tag"], {"action": "rename", "old_name": "a"}, source="json", caller=caller)
    with pytest.raises(BadInput):
        faceplate_call(cat, ops["tag"], {"action": "delete"}, source="json", caller=caller)


# --- renderers & painted no_color discipline ---------------------------------


def test_ingest_erases_another_devices_copy_of_an_erased_line(tmp_path: Path) -> None:
    """An erasure that came in with another device's vault reaches this vault's other copies before they are indexed."""
    ctx = _ctx(tmp_path)
    log = tmp_path / "s-two-copies.jsonl"
    log.write_text(
        "".join(
            json.dumps(
                {
                    "type": "user",
                    "uuid": f"u-{n}",
                    "sessionId": "s-two-copies",
                    "timestamp": f"2026-12-08T13:00:0{n}Z",
                    "message": {"role": "user", "content": text},
                }
            )
            + "\n"
            for n, text in enumerate(("hello", "zanzibar", "goodbye"), 1)
        )
    )
    claude = next(h for h in HARNESSES if h.name == "claude_code")
    laptop, bench = (Vault(ctx.vault_dir, device) for device in ("laptop", "bench"))
    source = [capture_vault.capture_source(v, claude, log, force=True).source for v in (laptop, bench)][0]
    laptop.erase(Address("laptop", source, 1, 2), reason="only this copy, as a device that never saw the other")

    catalog, ingest = _op("ingest", ctx)
    caller = Caller("python", context=ctx)
    to_json(faceplate_call(catalog, ingest, {"skip_capture": True, "atlas": False}, source="json", caller=caller))
    assert idx_query.list_conversations(ctx.index_path, search="hello")["conversations"]
    assert not idx_query.list_conversations(ctx.index_path, search="zanzibar")["conversations"]


@pytest.mark.parametrize("how", ["erasures", "erasure of nothing", "tag log", "erased manifest", "chunks", "vault"])
def test_an_account_that_cannot_be_read_is_named_and_stops_nobody_else(tmp_path: Path, how: str) -> None:
    """Whichever step finds it: letting erasures reach every copy, or looking the accounts over. So too where its vault
    is not there, as one that a disk is to be mounted for."""
    ctx = replace(_ctx(tmp_path), accounts_dir=tmp_path / "accounts", device="hub")
    assert ctx.accounts_dir is not None
    for name in ("ada", "bob"):
        vault = seed_topic_vault(account_dirs(ctx.accounts_dir, name)[0], tmp_path / "logs", device="laptop")
        seed_topic_vault(vault.root, tmp_path / "logs", device="bench")
    vault.erase(Address("laptop", "claude_code/cc-db", 1, 2), reason="a copy of it is on the other device")
    caller = Caller("python", context=ctx)

    def run(name: str) -> tuple[set[str], list[dict[str, Any]]]:
        catalog, op = _op(name, ctx)
        asked = {"atlas": False, **({"skip_capture": True} if name == "ingest" else {})}
        said = to_json(faceplate_call(catalog, op, asked, source="json", caller=caller))
        rows = idx_query.list_conversations(ctx.index_path)["conversations"]
        return {row["owner"] for row in rows}, said["remainder"]

    if how == "vault":
        assert run("ingest") == ({"ada", "bob"}, [])  # which knows of it from then on
    mend = damage_account(ctx.accounts_dir, "bob", how)
    for op in ("ingest", "rebuild", "ingest"):
        owners, (told,) = run(op)
        assert (owners, told["kind"]) == ({"ada"}, "account-unreadable")
        assert "bob" in told["note"] and SAID not in told["note"] and "\n" not in told["note"]
        (found,) = _doctor(ctx)["findings"]
        assert found["kind"] == told["kind"]
        assert "nothing of bob is in the index" in found["note"] and SAID not in found["note"]
    if how == "vault":
        stores = {name: getattr(ctx, name) for name in ("vault_dir", "annotations_dir", "legacy_db", "accounts_dir")}
        done = back_up(tmp_path / "backup", **stores, index_path=ctx.index_path)
        assert (done.accounts, {*done.accounts_left_out}) == (("ada",), {"bob"})
        assert "at" not in json.loads((tmp_path / "backup" / MARKER).read_text())
    mend()
    assert run("ingest") == ({"ada", "bob"}, [])
    assert _doctor(ctx)["ok"]
    damage_account(ctx.accounts_dir, "ada", "vault.json")
    (found,) = _doctor(ctx)["findings"]
    assert "the next `siftd ingest` takes everything of ada out" in found["note"] and SAID not in found["note"]
    shutil.rmtree(account_dirs(ctx.accounts_dir, "ada")[0].parent)

    # This machine's own store has nobody beside it to spare.
    own = seed_topic_vault(ctx.vault_dir, tmp_path / "logs", device="hub")
    (own.root / "vault.json").write_text(SAID)
    with pytest.raises(Unavailable):
        run("ingest")
    (found,) = _doctor(ctx)["findings"]
    assert found["kind"] == "store-unreadable" and SAID not in found["note"]


@pytest.mark.parametrize("what", ["laptop's logs", "tags"])
def test_a_backup_names_the_store_that_nobody_can_look_into_and_takes_the_others(tmp_path: Path, what: str) -> None:
    """Also in a new folder, where it asks first what of all that the index was made from is gone."""
    ctx = replace(_ctx(tmp_path), accounts_dir=tmp_path / "accounts", device="hub")
    assert ctx.accounts_dir is not None
    for vault in (ctx.vault_dir, account_dirs(ctx.accounts_dir, "ada")[0]):
        seed_topic_vault(vault, tmp_path / "logs", device="laptop")
    said = {"target": session_ref("claude_code", "cc-db"), "tag": "mine", "state": "present", "by": "cli"}
    append_annotation(ctx.annotations_dir, "hub", **said)
    stores = {name: getattr(ctx, name) for name in ("vault_dir", "annotations_dir", "legacy_db", "accounts_dir")}
    idx_update.update_index(index_path=ctx.index_path, **stores, device="hub", build_atlas=False)
    folder = ctx.annotations_dir if what == "tags" else ctx.vault_dir / "devices" / "laptop"
    folder.rename(tmp_path / "aside")
    if what == "tags":
        folder.write_text("no folder")
    else:
        folder.symlink_to(folder)  # which leads nowhere, also for root
    done = back_up(tmp_path / "backup", **stores, index_path=ctx.index_path)
    assert done.own_left_out is not None and str(folder) in done.own_left_out and done.accounts == ("ada",)
    folder.unlink()
    (tmp_path / "aside").rename(folder)
    done = back_up(tmp_path / "backup", **stores, index_path=ctx.index_path)
    assert done.own_left_out is None and not done.gone


@pytest.mark.parametrize("what", ["all", "a line"])
def test_what_is_in_the_vault_again_since_it_was_erased_is_left_out_and_said(tmp_path: Path, what: str) -> None:
    """What this machine keeps there is gone, with the word of what was erased, and the next ingest takes the harness's
    own log in anew. The index still knows. An import leaves in siftd.db what that says more."""
    ctx, ref = replace(_ctx(tmp_path), device="laptop"), session_ref("claude_code", "bob-shared")
    assert ctx.legacy_db is not None
    build_rich_v16_db(ctx.legacy_db)
    log, vault = tmp_path / "bob-shared.jsonl", Vault(ctx.vault_dir, "laptop")
    log.write_text((FIXTURES / "claude_code_minimal.jsonl").read_text().replace("test-session-1", "bob-shared"))
    stores = {"vault_dir": ctx.vault_dir, "legacy_db": ctx.legacy_db, "annotations_dir": ctx.annotations_dir}

    def ingest() -> bool:
        capture_vault.capture_source(vault, claude_code.HARNESS, log, force=True)
        idx_update.update_index(index_path=ctx.index_path, **stores, device="laptop", build_atlas=False)
        return idx_query.get_conversation_detail(ctx.index_path, session_id(ref)) is not None

    assert ingest()
    vault.erase(Address("laptop", "claude_code/bob-shared", *((1, 2) if what == "a line" else ())), reason="for good")
    assert ingest() is (what == "a line") and "erased-before" not in {told["kind"] for told in _doctor(ctx)["findings"]}

    kept = vault.root / "devices" / "laptop"
    kept.rename(tmp_path / "kept")
    assert not ingest() and not ingest()
    (told,) = [told for told in _doctor(ctx)["findings"] if told["kind"] == "erased-before"]
    assert "`siftd erase cap:laptop/claude_code/bob-shared`" in told["note"] and str(ctx.index_path) in told["note"]
    done = import_old_database(ctx)
    assert (done.erased, done.fuller, *done.left.values()) == (0, 0, 1) and not ingest()  # only the index knows
    shutil.rmtree(kept)
    (tmp_path / "kept").rename(kept)
    assert ingest() is (what == "a line") and "erased-before" not in {told["kind"] for told in _doctor(ctx)["findings"]}


@pytest.mark.parametrize("whose", [None, "ada"])
@pytest.mark.parametrize("how", LOG_DAMAGES)
def test_a_log_that_cannot_be_read_is_left_out_and_said_each_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, whose: str | None, how: str
) -> None:
    """On a machine of one's own and in an account: every ingest names it, with its address and what became of the
    reading and nothing of what it says, and is no failure. So do the doctor, with the command that does away with it,
    and the health of a server. And a push of some projects holds it back, as nobody knows of which it is."""
    for home in ("CONFIG", "DATA"):
        monkeypatch.setenv(f"XDG_{home}_HOME", str(tmp_path / home))
    accounts, index = tmp_path / "accounts", tmp_path / "index.db"
    folder, said_in = account_dirs(accounts, whose) if whose else (tmp_path / "vault", tmp_path / "tags")
    named = {"index": "index.db", "vault": "vault", "annotations": "tags", "accounts": "accounts", "vectors": "v"}
    paths = [f"--{flag}={tmp_path / name}" for flag, name in {**named, "legacy-db": "siftd.db"}.items()]

    def siftd(*command: str) -> str:
        rc, out, err = _siftd(*paths, "--device=hub", *command)
        assert (rc, err) == (0, "") and SAID not in out
        return out

    def ingest(command: str = "ingest") -> tuple[int, list[dict[str, Any]]]:
        done = json.loads(siftd("--json", command, "--no-atlas", *(["--skip-capture"] if command == "ingest" else [])))
        return done.get("index", done)["sessions_indexed"], done["remainder"]

    seed_topic_vault(folder, tmp_path / "logs", device="hub")
    whole, said = ingest()
    assert said == [] and "logs_left_out" not in idx_query.get_health(index)
    damage_store(folder, said_in, how)
    if how in ("chunk", "altered chunk"):  # Whoever has something to erase meanwhile can.
        capture_vault.erase_source(Vault(folder, "hub"), next(Reader(folder).sources()), reason="something else")
        whole -= 1
    for command in ("ingest", "ingest", "rebuild"):
        sessions, (told,) = ingest(command)
        assert sessions == whole - (how in ("manifest", "facts"))
        assert (told["kind"], told["count"]) == ("log-unread", 1)
        assert f"({LOG_DAMAGES[how]})" in told["note"] and "cap:hub/" in told["note"]
        assert (f" of {whose}" in told["note"]) is (whose is not None)
    assert idx_query.get_health(index)["logs_left_out"] == 1

    answer = json.loads(siftd("--json", "doctor"))
    (entry,) = answer["logs_left_out"]
    assert (answer["ok"], entry["kind"], entry.get("owner")) == (False, LOG_DAMAGES[how], whose)
    assert entry["address"] in told["note"] and entry["address"] in siftd("doctor") and entry["why"] in siftd("doctor")
    if whose is None:
        (held,) = [
            log for log in idx_query.captured_logs(index, folder, tmp_path / "tags", "hub")[0] if not log.current
        ]
        assert held.source == Address.parse(entry["address"]).source

    if how == "chunk":  # Nothing but reading the log again shows that its text is back.
        (aside,) = folder.rglob("*.zst.aside")
        aside.rename(aside.with_suffix(""))
        assert ingest() == (whole, [])
        aside.with_suffix("").rename(aside)
    if how == "manifest":  # The vault cannot erase what it cannot tell; a person can take the file away.
        assert "erase" not in entry
        (named,) = [path for path in folder.rglob("*.jsonl") if str(path) in entry["why"]]
        named.unlink()
    else:
        done = siftd(*shlex.split(entry["erase"])[1:])
        assert ("may show the text until the next `siftd ingest`" in done) is (whose is not None)
    assert ingest() == (whole - (how in ("manifest", "facts")), [])
    assert json.loads(siftd("--json", "doctor"))["ok"]


@pytest.mark.parametrize("whose", [None, "ada"])
@pytest.mark.parametrize("ails", ["chunk-missing", "out-of-time"])
def test_a_copy_that_cannot_be_held_against_what_was_erased_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, whose: str | None, ails: str
) -> None:
    """One whose text is not there may still hold what was erased, and it is out of the index anyway. Where to look for
    copies does not end, a person's own store goes on and says so; of an account nothing is shown until it does."""
    ctx = replace(_ctx(tmp_path), accounts_dir=tmp_path / "accounts", device="hub")
    assert ctx.accounts_dir is not None
    folder = account_dirs(ctx.accounts_dir, whose)[0] if whose else ctx.vault_dir
    vault = seed_topic_vault(folder, tmp_path / "logs", device="laptop")
    log = next((tmp_path / "logs").rglob("cc-db.jsonl"))
    log.write_bytes(log.read_bytes() + log.read_bytes().splitlines(keepends=True)[-1])
    claude = next(h for h in HARNESSES if h.name == "claude_code")
    copy = capture_vault.capture_source(Vault(folder, "bench"), claude, log, force=True).address
    vault.erase(Address("laptop", copy.source, 1, 1), reason="only this copy")
    (chunk,) = vault.generation(copy).chunks
    packed = folder / "chunks" / chunk.sha256[:2] / f"{chunk.sha256}.zst"
    packed.unlink()
    if ails == "out-of-time":
        os.mkfifo(packed)
        monkeypatch.setattr("siftd.index.reading.PATIENCE", 2.0)

    catalog, op = _op("ingest", ctx)
    asked = {"skip_capture": True, "atlas": False}
    done = to_json(faceplate_call(catalog, op, asked, source="json", caller=Caller("python", context=ctx)))
    said = {told["kind"]: told["note"] for told in done["remainder"]}
    listed = idx_query.list_conversations(ctx.index_path)["conversations"]
    if whose and ails == "out-of-time":
        assert said.keys() == {"account-unreadable"} and "what was erased" in said["account-unreadable"]
        assert not listed
    else:
        assert said.keys() == {"erasure-unsure", "log-unread"} and f"{copy} " in said["log-unread"]
        command = f"`siftd erase cap:bench/{copy.source}{f' --vault {folder}' if whose else ''}`"
        assert (command if ails == "chunk-missing" else "what was erased") in said["erasure-unsure"]
        assert len(listed) == 4


def _doctor(ctx: CallContext) -> dict[str, Any]:
    catalog, op = _op("doctor", ctx)
    return to_json(faceplate_call(catalog, op, {}, source="json", caller=Caller("python", context=ctx)))


def _everything_under(*roots: Path) -> dict[Path, tuple[int, int, bytes]]:
    """Each file and folder with when it last changed: a file that came and went leaves its mark on the folder."""
    paths = [path for root in roots if root.exists() for path in (root, *root.rglob("*"))]
    return {p: (p.stat().st_mtime_ns, p.stat().st_mode, p.read_bytes() if p.is_file() else b"") for p in paths}


_ODD = "zanzibar quokka"  # a type that is no name, and might be something somebody said


def _odd_log(path: Path, sid: str, *kinds: str, cut: bool = False) -> Path:
    said = {"type": "user", "sessionId": sid, "cwd": "/w", "timestamp": "2026-05-03T10:00:00Z", "uuid": f"{sid}-u"}
    lines = [json.dumps(r) for r in ({**said, "message": {"role": "user", "content": f"hello from {sid}"}},)]
    lines += [json.dumps({"type": kind, "sessionId": sid, "text": "marzipan"}) for kind in kinds]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join([*lines, *(['{"type":"user","mess'] if cut else [])]) + "\n")
    return path


def _replies_log(path: Path, sid: str, *replies: tuple[str | None, int]) -> Path:
    """A conversation with one reply of each model, with that many tokens, or with no count of them where it is 0."""
    said = {"sessionId": sid, "cwd": "/w", "timestamp": "2026-05-03T10:00:00Z"}
    lines = [{**said, "type": "user", "uuid": f"{sid}-u", "message": {"role": "user", "content": f"hello from {sid}"}}]
    for i, (model, tokens) in enumerate(replies):
        usage = {"usage": {"input_tokens": tokens - 1, "output_tokens": 1}} if tokens else {}
        reply = {"id": f"{sid}-m{i}", "role": "assistant", "content": [{"type": "text", "text": "marzipan"}], **usage}
        reply |= {"model": model} if model else {}
        lines.append({**said, "type": "assistant", "uuid": f"{sid}-a{i}", "message": reply})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    return path


def test_doctor_says_what_an_ingest_said_and_touches_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On a server with an account: from before there is an index until an unknown record is erased, the doctor names
    each kind once with where to look, and what an ingest has to say besides. It writes no file anywhere, asks for no
    embedder and opens no connection, and nothing that a log says is in its answer or in the index's rows. It names
    the models that have tokens and no price, which is no fault."""
    ctx = replace(_ctx(tmp_path), accounts_dir=tmp_path / "accounts", device="hub")
    assert ctx.accounts_dir is not None and ctx.config_path is not None
    claude = next(h for h in HARNESSES if h.name == "claude_code")

    def ask(*flags: str) -> str:
        with monkeypatch.context() as cut_off:
            cut_off.setattr(socket.socket, "connect", lambda *_: pytest.fail("the doctor opened a connection"))
            cut_off.setitem(EMBEDDER_BACKENDS, "stub", lambda *_: pytest.fail("the doctor asked for an embedder"))
            before = _everything_under(tmp_path, Path.home())
            out, err = io.StringIO(), io.StringIO()
            paths = {"index": ctx.index_path, "vault": ctx.vault_dir, "annotations": ctx.annotations_dir}
            paths |= {"accounts": ctx.accounts_dir, "vectors": ctx.vectors_dir, "config": ctx.config_path}
            given = [f"--{name}={path}" for name, path in paths.items() if path]
            assert cli_main([*given, "--device=hub", *flags, "doctor"], stdout=out, stderr=err) == 0, err.getvalue()
            assert _everything_under(tmp_path, Path.home()) == before
        assert not any(word in out.getvalue() for word in (*_ODD.split(), "marzipan"))
        return out.getvalue()

    def ingest() -> list[dict[str, Any]]:
        catalog, op = _op("ingest", ctx)
        asked = {"skip_capture": True, "atlas": False}
        return to_json(faceplate_call(catalog, op, asked, source="json", caller=Caller("python", context=ctx)))[
            "remainder"
        ]

    assert "there is no index" in ask()
    assert not ctx.index_path.exists() and not ctx.vault_dir.exists()

    own, ada = Vault(ctx.vault_dir, "laptop"), Vault(account_dirs(ctx.accounts_dir, "ada")[0], "bench")
    capture_vault.capture_source(own, claude, _odd_log(tmp_path / "a/plain.jsonl", "plain", cut=True), force=True)
    local = [(f"local-{n}", 100 - n) for n in range(7)]
    no_price_needed = [("<synthetic>", 500), (None, 500), ("local-silent", 0), ("claude-sonnet-4-5", 500)]
    for log in (
        _replies_log(tmp_path / "a/local.jsonl", "local", *local, *no_price_needed),
        _replies_log(tmp_path / "a/again.jsonl", "again", local[-1]),
    ):
        capture_vault.capture_source(own, claude, log, force=True)
    assert ingest() == []
    calm = json.loads(ask("--json"))
    unpriced = calm["unpriced"]
    assert [(m["model"], m["conversations"], m["tokens"]) for m in unpriced["models"]] == [
        ("local-6", 2, 188),
        *((model, 1, tokens) for model, tokens in local[:-1]),
    ]
    assert unpriced["own_prices"] == str(pricing_override_file())
    assert unpriced["prices_as_of"] == max(e.as_of for e in load_pricing_reference() if e.as_of)
    for text in (ask(), ask("--md")):
        assert "- local-6, served by anthropic: 2 conversations, 188 tokens\n" in text
        assert "local-3," in text and "local-4" not in text and "- and 2 more: --json lists them all" in text
        assert unpriced["own_prices"] in text and unpriced["prices_as_of"] in text
    assert calm["ok"] and [(e["reason"], e["example"]) for e in calm["left_out"]] == [
        ("malformed", "cap:laptop/claude_code/plain@1:2")
    ]
    assert ask().startswith("Nothing to report: harnesslog ")

    monkeypatch.setitem(EMBEDDER_BACKENDS, "stub", lambda _s, _dl: ConceptStubEmbedder("stub:doctor"))
    ctx.config_path.write_text('[embed]\nbackend = "stub"\n')
    odd = capture_vault.capture_source(
        own, claude, _odd_log(tmp_path / "a/odd.jsonl", "odd", "flux", "flux", _ODD), force=True
    ).source
    capture_vault.capture_source(ada, claude, _odd_log(tmp_path / "b/hers.jsonl", "hers", "flux"), force=True)
    (ctx.accounts_dir / "Not An Account").mkdir()
    stranger, line = ingest()
    assert (stranger["kind"], line["kind"], line["count"]) == ("not-an-account", "not-recognized", 4)
    assert ingest() == [stranger, line]  # also when there was nothing to do

    told = json.loads(ask("--json"))
    since = {"harness": "claude_code", "since": "2026-05-03T10:00:00Z"}
    assert told["not_recognized"] == [
        {**since, "reason": "type:flux", "records": 3, "logs": 2, "example": f"cap:laptop/{odd}@1:2"},
        {**since, "reason": UNNAMED, "records": 1, "logs": 1, "example": f"cap:laptop/{odd}@1:4"},
    ]
    assert told["findings"] == [{"kind": stranger["kind"], "note": stranger["note"]}] and not told["ok"]
    for text in (ask(), ask("--md")):
        assert "`type:flux`: 3 records in 2 logs since 2026-05-03" in text and f"cap:laptop/{odd}@1:2" in text
        assert told["harnesslog"]["upgrade"] in text and told["harnesslog"]["version"] in text
        assert stranger["note"] in text and "malformed" in text

    # Another device's copy of the log keeps what is erased in this one, until an ingest finds it.
    capture_vault.capture_source(Vault(own.root, "bench"), claude, tmp_path / "a/odd.jsonl", force=True)
    own.erase(Address("laptop", odd, 1, 2), reason="only this copy")
    (stranger, *_) = found = json.loads(ask("--json"))["findings"]
    assert [(f["kind"], f"cap:bench/{odd}@1" in f["note"]) for f in found] == [
        ("erasure-waits", True),
        ("not-an-account", False),
        ("erased-in-index", False),
    ]
    ingest()
    told = json.loads(ask("--json"))
    assert [f["kind"] for f in told["findings"]] == ["not-an-account"]
    assert [(e["reason"], e["records"], e["logs"], e["example"]) for e in told["not_recognized"]] == [
        ("type:flux", 3, 3, f"cap:bench/{odd}@1:3"),
        (UNNAMED, 2, 2, f"cap:bench/{odd}@1:4"),
    ]
    peer = Store(tmp_path / "peer/vault", tmp_path / "peer/tags", "peer")
    (peer.vault / "devices/peer").mkdir(parents=True)
    false = {"v": 1, "when": "2026-05-03T10:00:00Z", "erase": f"cap:bench/{odd}@1:1", "reason": "", "lines": 1}
    (peer.vault / "devices/peer" / ERASURES).write_text(json.dumps(false | {"first_byte": 0, "bytes": 1}) + "\n")
    assert not pull(Store(ctx.vault_dir, ctx.annotations_dir, "laptop"), peer).erasures
    refused = f"- an erasure in the name of peer gives other bytes for cap:bench/{odd}@1:1 than are here: left out"
    assert [f["kind"] for f in json.loads(ask("--json"))["findings"]] == ["erasure-refused", "not-an-account"]
    assert refused in ask()

    ctx.annotations_dir.mkdir(exist_ok=True)
    newer = {"edge": "edge:pinned:x:y", "target": "x:y", "at": "2026-05-03T10:00:00Z", "by": "marzipan"}
    (ctx.annotations_dir / "phone.jsonl").write_text(f"{json.dumps(newer)}\n" * 2)
    assert [f["kind"] for f in json.loads(ask("--json"))["findings"]] == [
        "erasure-refused",
        "newer-siftd",
        "not-an-account",
    ]
    assert (
        "2 lines were written among the tags by a newer siftd, of a kind that this one does not know (pinned)" in ask()
    )
    for device in ("laptop", "bench"):
        capture_vault.erase_source(own, Address(device, odd), reason="all of it")
    shutil.rmtree(account_dirs(ctx.accounts_dir, "ada")[0].parent)
    assert [r["kind"] for r in ingest()] == ["not-an-account"]
    assert json.loads(ask("--json"))["not_recognized"] == []


def test_doctor_names_the_logs_that_the_vault_has_lost_a_part_of(tmp_path: Path) -> None:
    """Whichever file goes, those are the logs that the next index will be without; an ingest does not read them again,
    so it does not find out. What was erased is missing nowhere."""
    ctx = replace(_ctx(tmp_path), accounts_dir=tmp_path / "accounts", device="hub")
    assert ctx.accounts_dir is not None
    stores = {None: ctx.vault_dir, "ada": account_dirs(ctx.accounts_dir, "ada")[0]}
    for owner, folder in stores.items():
        vault = seed_topic_vault(folder, tmp_path / f"logs-{owner}", device="laptop")
        capture_vault.erase_source(vault, Address("laptop", "claude_code/cc-rs", 1, 1), reason="a line of it")
        capture_vault.erase_source(vault, Address("laptop", "claude_code/cc-ui"), reason="all of it")
    paths = [*_paths(ctx), f"--accounts={ctx.accounts_dir}"]
    assert _siftd(*paths, "rebuild", "--no-atlas", "--quiet") == (0, "", "")

    def told() -> dict[str, Any]:
        return json.loads(_siftd(*paths, "doctor", "--json")[1])

    assert told()["ok"]
    lost = 0
    for owner, folder in stores.items():
        for file in sorted(folder.glob("chunks/??/*.zst")):
            away = file.rename(tmp_path / "away")
            anew = idx_rebuild.rebuild_index(
                index_path=tmp_path / "anew.db", vault_dir=ctx.vault_dir, accounts_dir=ctx.accounts_dir, device="hub"
            )
            without = [str(log.at) for log in anew.unread if (log.owner, log.kind) == (owner, "chunk-missing")]
            assert len(without) == len(anew.unread)
            findings = [found["note"] for found in told()["findings"] if found["kind"] == "chunk-missing"]
            assert len(findings) == bool(without)
            for note in findings:
                assert note.startswith(f"{owner}: a part of 1 log " if owner else "a part of 1 log ")
                assert all(f"{at}" in note for at in without) and str(folder / "chunks") in note
            lost += len(without)
            away.rename(file)
    assert lost >= 6 and told()["ok"]
    file.rename(tmp_path / "away")
    assert _siftd(*paths, "rebuild", "--no-atlas", "--quiet")[0] == 0
    assert (told()["findings"], [log["kind"] for log in told()["logs_left_out"]]) == ([], ["chunk-missing"])


def _paths(ctx: CallContext) -> list[str]:
    """What ``ctx`` has, as a command line gives it."""
    given = {"index": ctx.index_path, "vault": ctx.vault_dir, "annotations": ctx.annotations_dir}
    given |= {"vectors": ctx.vectors_dir, "legacy-db": ctx.legacy_db, "config": ctx.config_path}
    return [*(f"--{name}={path}" for name, path in given.items()), f"--device={ctx.device}"]


_ANEW = (
    "The index was made by another version of siftd: making it anew. "
    "With thousands of conversations this takes many minutes.\n"
)


@pytest.mark.parametrize(
    ("change", "standing", "says", "before"),
    [
        (None, "unreadable", "cannot be read", ""),  # what will be done with it, nobody can tell
        (
            "UPDATE index_meta SET value = '1' WHERE key = 'schema_version'",
            "other-siftd",
            "another version of siftd",
            _ANEW,
        ),
        (
            "UPDATE index_meta SET value = '1' WHERE key = 'fold_version'",
            "other-siftd",
            "another version of siftd",
            _ANEW,
        ),
        (
            "UPDATE index_meta SET value = '99' WHERE key = 'fold_version'",
            "newer",
            "was made with a newer siftd, and this one leaves it as it is",
            "",
        ),
        (
            "UPDATE index_meta SET value = replace(value, '\"ir\":', '\"ir\":9') WHERE key = 'build_stamp'",
            "other-harnesslog",
            "another harnesslog than the one installed",
            "another harnesslog than the installed",
        ),
    ],
)
def test_doctor_says_when_the_index_is_not_this_siftd_s(
    tmp_path: Path, change: str | None, standing: str, says: str, before: str
) -> None:
    """And the next ingest settles it, as it says, after it has said so itself; the one after that says nothing. One
    that a newer siftd made only a rebuild touches: an ingest and an erasure fail before they do anything to it."""
    ctx = _ctx(tmp_path)
    claude = next(h for h in HARNESSES if h.name == "claude_code")
    capture_vault.capture_source(
        Vault(ctx.vault_dir, "laptop"), claude, _odd_log(tmp_path / "odd.jsonl", "odd", "flux"), force=True
    )
    asked = {"skip_capture": True, "atlas": False}
    catalog, ingest = _op("ingest", ctx)
    faceplate_call(catalog, ingest, asked, source="json", caller=Caller("python", context=ctx))
    if change is None:
        ctx.index_path.write_bytes(b"\0" * 100 + ctx.index_path.read_bytes()[100:])
    else:
        conn = sqlite3.connect(ctx.index_path)
        with conn:
            assert conn.execute(change).rowcount == 1
        conn.close()
    told = _doctor(ctx)
    assert told["index"]["standing"] == standing and not told["ok"]
    assert [f["kind"] for f in told["findings"]] == [f"index-{standing}"] and says in told["findings"][0]["note"]
    text = render.render_markdown(told)
    assert f"harnesslog {told['harnesslog']['version']} does not know" not in text and "Nothing to report" not in text
    assert ("The harnesslog that read the logs did not know" in text) is (standing == "other-harnesslog")
    again = (*_paths(ctx), "ingest", "--skip-capture", "--no-atlas")
    if standing == "newer":
        stood, kept = ctx.index_path.read_bytes(), _everything_under(ctx.vault_dir)
        refused = "error: the index was made with a newer siftd: upgrade this one"
        for command in (again, (*_paths(ctx), "erase", session_id(session_ref("claude_code", "odd")))):
            rc, out, err = _siftd(*command)
            assert (rc, out) == (3, "") and err.startswith(refused) and err.count("\n") == 1, err
            assert "make the index anew with this one (`siftd rebuild`), which takes many minutes" in err
        assert (ctx.index_path.read_bytes(), _everything_under(ctx.vault_dir)) == (stood, kept)
        rc, _out, err = _siftd(*_paths(ctx), "rebuild", "--no-atlas", "--quiet")
        assert (rc, err) == (0, "")
    rc, _out, err = _siftd(*again)
    assert rc == 0 and (before in err and err.count("\n") == 1 if before else err == ""), err
    assert _doctor(ctx)["index"]["standing"] == "current"
    assert _siftd(*again)[2] == ""


def test_an_ingest_says_why_it_makes_the_whole_index_after_all(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new price table, another way of searching by meaning, a siftd.db that changed, a vault that moved: said once,
    before the index is made, and not where nobody reads it."""
    ctx = _ctx(tmp_path)
    assert ctx.config_path is not None and ctx.legacy_db is not None
    monkeypatch.setitem(EMBEDDER_BACKENDS, "stub", lambda *_: ConceptStubEmbedder("stub:why"))
    argv = (*_paths(ctx), "ingest", "--skip-capture", "--no-atlas")
    prices = idx_update.load_pricing_reference

    def said(*flags: str) -> str:
        rc, _out, err = _siftd(*argv, *flags)
        assert rc == 0, err
        return err

    said()
    assert said() == ""
    many = "With thousands of conversations this takes many minutes."

    monkeypatch.setattr(idx_update, "load_pricing_reference", lambda: prices()[:-1])
    monkeypatch.setattr(idx_rebuild, "load_pricing_reference", lambda: prices()[:-1])
    assert said() == f"Prices have changed: working out the costs anew. {many}\n"
    assert said() == ""

    ctx.config_path.write_text('[embed]\nbackend = "stub"\n')
    assert said().startswith("Search by meaning is not set up as it was") and said() == ""

    build_rich_v16_db(ctx.legacy_db)
    read_only = f"{ctx.legacy_db}, the database of siftd 0.17, is only read and stays as it is.\n"
    err = said()
    assert err.startswith("siftd.db, the database of siftd 0.17, is not as it was") and err.endswith(read_only)
    assert said() == ""

    ctx.config_path.write_text("")
    assert said("--json") == ""  # made anew all the same
    assert said() == ""

    argv = (*_paths(replace(ctx, vault_dir=tmp_path / "elsewhere")), "ingest", "--skip-capture", "--no-atlas")
    assert said().startswith("The vault or the folder of accounts is another than") and said() == ""


@pytest.mark.parametrize("old_database", [True, False], ids=["after-0.17", "new-machine"])
@pytest.mark.parametrize("command", [("ingest",), ("ingest", "--skip-capture"), ("rebuild",)], ids=" ".join)
def test_the_first_index_is_announced_to_a_person(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...], old_database: bool
) -> None:
    """Before it is made: that it is, and that siftd.db is only read. At the end: what to do with siftd.db. Neither
    with --json or --quiet, and the next run says nothing of either."""
    monkeypatch.setenv("HOME", str(tmp_path))  # where an ingest looks for logs
    cleared = tmp_path / ".claude" / "projects" / "p" / "cleared.jsonl"  # in which nobody said anything
    cleared.parent.mkdir(parents=True)
    said = {"type": "user", "sessionId": "cleared", "uuid": "u", "timestamp": "2026-05-03T10:00:00Z"}
    cleared.write_text(json.dumps({**said, "message": {"content": "<command-name>/clear</command-name>"}}) + "\n")
    os.utime(cleared, (0, 0))
    for output in ((), ("--md",), ("--json",), ("--quiet",)):
        ctx = _ctx(tmp_path / f"run{''.join(output)}")
        assert ctx.legacy_db is not None
        if old_database:
            build_rich_v16_db(ctx.legacy_db)
        as_it_was = ctx.legacy_db.read_bytes() if old_database else b""
        argv = (*_paths(ctx), *command, "--no-atlas", *output)
        rc, out, err = _siftd(*argv)
        person = output in ((), ("--md",))
        assert rc == 0 and (person or err == ""), err
        assert ("No index yet" in err) is person
        assert ("capturing the logs" in err) is (person and command == ("ingest",))
        assert (f"{ctx.legacy_db}, the database of siftd 0.17, is only read" in err) is (person and old_database)
        assert ("siftd db import" in out) is (person and old_database)
        assert ("nothing said in it is not listed" in out) is (person and command == ("ingest",))
        if output == ("--json",):
            assert json.loads(out)["remainder"] == []
        rc, out, err = _siftd(*argv)
        assert (rc, err) == (0, "") and "siftd db import" not in out
        assert command == ("rebuild",) or "not listed" not in out  # an ingest says it the first time only
        assert not old_database or ctx.legacy_db.read_bytes() == as_it_was


def test_doctor_names_a_copy_that_may_hold_erased_text_as_an_ingest_does(tmp_path: Path) -> None:
    """Two lines are erased where another device's log says only one of them: which one, nothing can tell any more."""
    ctx = _ctx(tmp_path)
    claude = next(h for h in HARNESSES if h.name == "claude_code")
    log = tmp_path / "s-fork.jsonl"
    for device, last in (("laptop", "three"), ("bench", "another")):
        said = [{"type": "user", "uuid": t, "message": {"content": t}} for t in ("one", "two", last, "four")]
        log.write_text("".join(json.dumps({**r, "timestamp": "2026-05-03T10:00:00Z"}) + "\n" for r in said))
        vault = Vault(ctx.vault_dir, device)
        source = capture_vault.capture_source(vault, claude, log, force=True).source
        if device == "laptop":
            vault.erase(Address("laptop", source, 1, 2), 2, reason="before the copy came")
    catalog, ingest = _op("ingest", ctx)
    asked = {"skip_capture": True, "atlas": False}
    said = to_json(faceplate_call(catalog, ingest, asked, source="json", caller=Caller("python", context=ctx)))
    (unsure,) = said["remainder"]
    assert unsure["kind"] == "erasure-unsure" and "cap:bench/" in unsure["note"]
    assert _doctor(ctx)["findings"] == [{"kind": unsure["kind"], "note": unsure["note"]}]


def test_resolve_ansi_and_print_rendered_no_color_discipline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)

    buf = io.StringIO()
    assert render.resolve_ansi(stream=buf) is False
    assert render.resolve_ansi(stream=buf, force_color=True) is True
    assert render.resolve_ansi(stream=buf, force_color=False) is False

    monkeypatch.setenv("NO_COLOR", "1")
    assert render.resolve_ansi(stream=buf) is False
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert render.resolve_ansi(stream=buf) is True

    # Verify explicit ANSI emission vs zero ANSI escapes through print_rendered
    lines = render.markdown_lines("# Heading\n\nSome **bold** and `code` text.")
    plain_buf = io.StringIO()
    render.print_rendered(lines, stream=plain_buf, use_ansi=False)
    plain_out = plain_buf.getvalue()
    assert "\x1b[" not in plain_out
    assert "Heading" in plain_out and "bold" in plain_out and "code" in plain_out

    ansi_buf = io.StringIO()
    render.print_rendered(lines, stream=ansi_buf, use_ansi=True)
    ansi_out = ansi_buf.getvalue()
    assert "\x1b[" in ansi_out
    assert "Heading" in ansi_out

    # Verify painted.print_block receives explicit no_color=not use_ansi
    seen_calls: list[dict[str, Any]] = []

    def spy_print_block(blk, stream=None, *, use_ansi=None, no_color=None):
        seen_calls.append({"use_ansi": use_ansi, "no_color": no_color})

    monkeypatch.setattr(render, "print_block", spy_print_block)
    render.print_rendered(lines[:1], stream=plain_buf, use_ansi=False)
    render.print_rendered(lines[:1], stream=plain_buf, use_ansi=True)
    assert seen_calls == [
        {"use_ansi": False, "no_color": True},
        {"use_ansi": True, "no_color": False},
    ]


def test_one_long_line_does_not_make_the_others_long() -> None:
    """What is printed takes the memory of its text. As one block it took so many cells a line as the longest has, and
    a tool that gave back 100 kB in a line took all that the machine had."""
    said = f"```\n{'x' * 20_000}\n" + "short\n" * 2_000 + "```"
    out = io.StringIO()
    tracemalloc.start()
    try:
        render.print_rendered(render.markdown_lines(said), stream=out, use_ansi=False)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert out.getvalue().split() == ["x" * 20_000, *["short"] * 2_000]
    assert peak < 1 << 24


def _log_read(source: str = "claude_code/s1", *, lines: int = 0, held: int = 0) -> dict[str, Any]:
    """A log as ``capture.results`` names it."""
    return {"source": source, "reason": "appended", "lines": lines, "bytes": 100 * lines, "held": held}


def _index_made(conversations: int, **counts: int) -> dict[str, Any]:
    nothing = {"from_legacy": 0, "not_indexed": 0, "vectors_taken_over": 0, "vectors_embedded": 0}
    return {"sessions_indexed": conversations, **nothing, **counts}


def test_what_a_command_did_is_said_in_words() -> None:
    """In a terminal and as Markdown alike."""
    grown = [*(_log_read(lines=2) for _ in range(12)), _log_read(held=9), _log_read(held=9)]
    upgraded = _index_made(7, not_indexed=1, vectors_taken_over=3, vectors_embedded=4) | {"first_index": True}
    tagged = [{"tag": "review", "status": "applied", "count": 0}, {"tag": "keep", "status": "applied", "count": 1}]
    cases: list[tuple[str, dict[str, Any], list[str]]] = [
        (
            "ingest",
            {"capture": {"captured": 3583, "results": grown}, "index": _index_made(3560, not_indexed=41)},
            [
                "12 logs were new or had grown, of 3,583; 2 are still being written and come later.",
                "3,560 conversations in the index.",
            ],
        ),
        (
            "ingest",
            {"capture": {"captured": 8, "results": [_log_read(held=9)]}, "index": _index_made(1)},
            ["Nothing new: 1 conversation in the index; 1 log is still being written and comes later."],
        ),
        (
            "ingest",
            {"capture": {"captured": 0, "results": []}, "index": upgraded},
            [
                "No logs found.",
                "7 conversations in the index.",
                "1 conversation with nothing said in it is not listed.",
                "7 texts made ready for search by meaning, 3 of them taken over from siftd 0.17.",
            ],
        ),
        (
            "rebuild",
            _index_made(1, from_legacy=1, vectors_taken_over=1),
            [
                "Made the index: 1 conversation.",
                "1 of them is only in siftd.db.",
                "1 text made ready for search by meaning, taken over from siftd 0.17.",
            ],
        ),
        ("capture", {"captured": 8, "results": []}, ["Nothing new in 8 logs."]),
        ("capture", {"captured": 1, "results": [_log_read(lines=1)]}, ["Captured claude_code/s1: 1 line."]),
        (
            "capture",
            {"captured": 1, "results": [_log_read(held=9)]},
            ["claude_code/s1 is still being written: --force takes it now."],
        ),
        (
            "tag",
            {"named": "s_abc123456789012345678901", "results": tagged},
            ["s_abc1234567 had the tag review already.", "Tagged s_abc1234567 keep."],
        ),
        (
            "tag",
            {"conversation": "session:claude_code/s1", "results": [{"tag": "a", "status": "removed", "count": 1}]},
            ["Took the tag a off claude_code/s1."],
        ),
        ("tag", {"status": "renamed", "old_name": "a", "new_name": "b"}, ["Renamed the tag a to b."]),
        (
            "erase",
            {"erased": ["s_aaaaaaaaaaaa", "s_bbbbbbbbbbbb"]},
            [
                "Erased 2 conversations for good: s_aaaaaaaaaa and s_bbbbbbbbbb.",
            ],
        ),
        (
            "erase",
            {"address": "cap:a/x@1", "removed_chunks": [], "held_by": ["cap:a/y@1"]},
            ["Erased cap:a/x@1.", "Some of the same text is still in cap:a/y@1: erase that too to be rid of it."],
        ),
    ]
    for op_name, data, words in cases:
        assert render.render_markdown(data, op_name=op_name) == "\n".join(words), (op_name, data)
        shown = io.StringIO()
        render.emit(data, op_name=op_name, stream=shown, use_ansi=False)
        assert [line.rstrip() for line in shown.getvalue().splitlines()] == words


_HOW_MANY = st.sampled_from([0, 1, 2, 1000, 1234567])
_NOUNS = "conversation|log|text|line|reply|prompt|tool call|project|token"


@st.composite
def _answers(draw: st.DrawFn) -> tuple[str, dict[str, Any]]:
    """What a command that counts something answers, with any counts."""
    logs = st.lists(st.builds(_log_read, lines=_HOW_MANY, held=_HOW_MANY), max_size=2)
    capture = {"captured": draw(_HOW_MANY), "results": draw(logs)}
    fields = ("from_legacy", "not_indexed", "vectors_taken_over", "vectors_embedded")
    index = _index_made(draw(_HOW_MANY), **{name: draw(_HOW_MANY) for name in fields})
    index["first_index"] = draw(st.booleans())
    counts = {name: draw(_HOW_MANY) for name in ("conversations", "projects", "prompts", "responses", "tool_calls")}
    named = [{"name": "claude_code", "conversation_count": draw(_HOW_MANY)}]
    stats = {"counts": counts, "harness_counts": named, "top_projects": named, "models": ["m"]}
    stats |= {"activity_window": ["2026-11-01T00:00:00Z"] * 2, "db_size_bytes": draw(_HOW_MANY)}
    used = {"input": draw(_HOW_MANY), "output": draw(_HOW_MANY)}
    priced = {"total": draw(st.none() | st.floats(0, 1e6))}
    priced |= {"priced_input_tokens": draw(_HOW_MANY), "priced_output_tokens": 0}
    economy = {"scope": {"model": None, "workspace_id": None}, "conversations": draw(_HOW_MANY), "tokens": used}
    economy |= {"cache": {"hit_pct": 0.0}, "cost": priced, "by_model": []}
    ids = ["s_abc"] * draw(st.sampled_from([1, 2, 1000]))
    return draw(
        st.sampled_from(
            [
                ("ingest", {"capture": draw(st.sampled_from([None, capture])), "index": index}),
                ("rebuild", index),
                ("capture", capture),
                ("stats", stats),
                ("stats", economy),
                ("erase", {"erased": ids}),
            ]
        )
    )


@given(answer=_answers())
@settings(max_examples=300)
def test_the_words_of_a_command_count_one_and_many_and_separate_thousands(
    answer: tuple[str, dict[str, Any]],
) -> None:
    op_name, data = answer
    said = render.render_markdown(data, op_name=op_name)
    for count, noun in re.findall(rf"(?<![\d,.])(\d[\d,]*) ({_NOUNS})\b", said):
        assert count == "1", f"{count} {noun}: {said}"
    assert not re.search(
        r"(?<![\d,.])1 (conversations|logs|texts|lines|replies|prompts|tool calls|projects|tokens)\b", said
    )
    assert not re.search(r"(?<![\d,.])1 (of them |\w+ )?(are|were|come)\b", said), said
    assert not re.search(r"(?<![\d,.-])\d{4,}(?![\d-])", said), said
    assert "$0.00" not in said or data["cost"]["total"] == 0


def test_render_markdown_terminal_json_and_mistune_elements() -> None:
    md_text = (
        "# Title\n\n"
        "A **bold**, *italic*, `code`, ~~old~~, and [link](https://example.test).\n\n"
        "- bullet one\n"
        "- bullet two\n\n"
        "1. first\n"
        "2. second\n\n"
        "> quoted line\n\n"
        "```python\nx = 1\n```\n\n"
        "| A | B |\n|---|---|\n| 1 | 2 |\n\n"
        "---\n"
    )
    buf = io.StringIO()
    render.print_rendered(render.markdown_lines(md_text), stream=buf, use_ansi=False)
    out = buf.getvalue()
    for needle in (
        "# Title",
        "bold",
        "italic",
        "code",
        "https://example.test",
        "- bullet one",
        "1. first",
        "| quoted line",
        "[python]",
        "x = 1",
        "A | B",
    ):
        assert needle in out

    # Conversation detail & list & search & Answer with Remainder
    ans = Answer(
        data={"conversations": [SAMPLE_CONV_ROW]},
        remainder=(Remainder(kind="unpriced", note="1 session unpriced", count=1),),
    )
    md_out = render.render_markdown(ans)
    assert "| ID | Started |" in md_out and "unpriced" in md_out
    json_out = json.loads(render.render_json(ans))
    assert json_out["remainder"][0]["kind"] == "unpriced"

    term_buf = io.StringIO()
    render.emit(ans, fmt="terminal", stream=term_buf, use_ansi=False)
    assert SAMPLE_CONV_ROW["id"][:12] in term_buf.getvalue()
    assert "unpriced" in term_buf.getvalue()

    detail_md = render.render_markdown(SAMPLE_CONV_DETAIL)
    assert "### User" in detail_md and "Tool `Read`" in detail_md and "Thinking" in detail_md
    assert "Here is the summary:" in detail_md and "Inspect the README first." in detail_md


def test_render_show_and_export_preserve_content_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression for Defect #3 (#31): real _query_detail emits 'content' on text/thinking blocks."""
    real_wire_detail = {
        "conversation": {
            "id": "s_realwire12345678901234",
            "workspace": "/test/workspace",
            "harness": "claude_code",
            "model": "claude-3-opus-20240229",
            "started_at": "2024-01-15T10:00:00Z",
            "turns": [
                {
                    "prompt": "Hello, read the README",
                    "narrative": [
                        {"type": "thinking", "content": "Plan to read README.md first.", "event_id": "e_1"},
                        {"type": "text", "content": "I'll read the README for you.", "event_id": "e_1"},
                        {"type": "tool_call", "name": "file.read", "count": 2, "status": "success"},
                        {"type": "tool_calls", "tools": [{"name": "shell.execute", "count": 1, "status": "success"}]},
                        {
                            "type": "text",
                            "content": "The README contains a simple test project description.",
                            "event_id": "e_2",
                        },
                    ],
                }
            ],
        }
    }
    monkeypatch.setattr(idx_query, "get_conversation_detail", lambda _p, _sid, **kw: real_wire_detail)

    # CLI show (terminal)
    out, err = io.StringIO(), io.StringIO()
    assert cli_main(["show", "s_realwire", "--thinking", "--tools", "--color=never"], stdout=out, stderr=err) == 0
    term = out.getvalue()
    assert "Plan to read README.md first." in term
    assert "I'll read the README for you." in term
    assert "The README contains a simple test project description." in term
    assert "file.read" in term and "x2" in term and "shell.execute" in term

    # CLI show (--md)
    out, err = io.StringIO(), io.StringIO()
    assert cli_main(["show", "s_realwire", "--thinking", "--md"], stdout=out, stderr=err) == 0
    md = out.getvalue()
    assert "Plan to read README.md first." in md
    assert "I'll read the README for you." in md
    assert "The README contains a simple test project description." in md

    # CLI export (--format md --thinking)
    out, err = io.StringIO(), io.StringIO()
    assert cli_main(["export", "s_realwire", "--format", "md", "--thinking"], stdout=out, stderr=err) == 0
    exp_md = out.getvalue()
    assert "Plan to read README.md first." in exp_md
    assert "I'll read the README for you." in exp_md
    assert "The README contains a simple test project description." in exp_md

    # Legacy 'text' key fallback remains supported
    fallback = {
        "conversation": {
            "id": "s_fb",
            "turns": [{"prompt": "hi", "narrative": [{"type": "text", "text": "legacy reply"}]}],
        }
    }
    assert "legacy reply" in render.render_markdown(fallback)

    # LiveSession & FollowTurn renderers
    live = [
        LiveSession(
            "s_live123456",
            "session:claude_code/live1",
            "claude_code",
            Path("/tmp/a.jsonl"),
            1.0,
            "/p",
            "sonnet",
            "main",
            3,
        )
    ]
    turn = FollowTurn(
        "assistant", "2026-12-09T10:00:00Z", "Done.", tool_calls=(("Read", 2),), input_tokens=10, output_tokens=5
    )
    tbuf = io.StringIO()
    render.emit(live, fmt="terminal", stream=tbuf, use_ansi=False)
    render.emit(turn, fmt="terminal", stream=tbuf, use_ansi=False)
    assert "s_live123456" in tbuf.getvalue() and "Readx2" in tbuf.getvalue()


# --- MCP stdio server --------------------------------------------------------


def test_mcp_resolves_the_embedder_once_and_downloads_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(idx_query, "search_index", lambda _p, _q, **kw: {"mode": "hybrid", "results": []})
    builds: list[bool] = []
    monkeypatch.setitem(
        EMBEDDER_BACKENDS, "stub", lambda _s, dl: (builds.append(dl), ConceptStubEmbedder("stub:mcp"))[1]
    )
    config = tmp_path / "config.toml"
    config.write_text('[embed]\nbackend = "stub"\n', encoding="utf-8")
    server = mcp_server.build_mcp_server(
        index_path=tmp_path / "index.db", vectors_dir=tmp_path / "vectors", config_path=config
    )
    assert builds == []
    for _ in range(2):
        assert anyio.run(server.call_tool, "search", {"q": "words"}).structuredContent["hits"] == []
    assert builds == [False]

    ran: list[Any] = []
    fake = types.SimpleNamespace(run=lambda *, transport: ran.append(transport))
    monkeypatch.setattr(mcp_server, "build_mcp_server", lambda **kw: (ran.append(kw["config_path"]), fake)[1])
    mcp_server.run_mcp_stdio(index_path=tmp_path / "index.db", config_path=config)
    assert ran == [config, "stdio"]


# --- CLI dispatch ------------------------------------------------------------


def test_cli_faceplate_commands_aliases_and_exit_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(idx_query, "list_conversations", lambda *a, **kw: {"conversations": [SAMPLE_CONV_ROW]})
    monkeypatch.setattr(
        idx_query, "get_conversation_detail", lambda _p, sid, **kw: None if sid == "missing" else SAMPLE_CONV_DETAIL
    )
    monkeypatch.setattr(idx_query, "turn_of_event", lambda _p, _id: None)
    monkeypatch.setattr(idx_query, "search_index", lambda _p, q, **kw: {"q": q, "mode": "fts", "results": []})
    monkeypatch.setattr(idx_query, "get_stats", lambda *a, **kw: {"counts": {"conversations": 1}})
    monkeypatch.setattr(
        idx_tagmut,
        "apply_tag_mutation",
        lambda **kw: {"action": kw["action"], "results": [{"tag": "pin", "status": "applied", "count": 1}]},
    )

    # query --json (flag after subcommand)
    out, err = io.StringIO(), io.StringIO()
    rc = cli_main(["query", "--index", str(tmp_path / "index.db"), "--json"], stdout=out, stderr=err)
    assert rc == 0 and err.getvalue() == ""
    assert json.loads(out.getvalue())["conversations"][0]["id"] == SAMPLE_CONV_ROW["id"]

    # --md before subcommand
    out, err = io.StringIO(), io.StringIO()
    rc = cli_main(["--md", "show", SAMPLE_CONV_ROW["id"]], stdout=out, stderr=err)
    assert rc == 0 and "# /home/me/proj" in out.getvalue()

    # annotate alias for tag
    out, err = io.StringIO(), io.StringIO()
    rc = cli_main(["annotate", "s_1", "pin", "--json"], stdout=out, stderr=err)
    assert rc == 0 and json.loads(out.getvalue())["results"][0]["status"] == "applied"

    # what was tagged is named, also where the index cannot be asked for its ID
    assert _siftd("annotate", "s_1", "pin") == (0, "Tagged s_1 pin.\n", "")
    assert _siftd("config")[1].startswith("Nothing is set in ")

    # export outputs pure markdown by default
    out, err = io.StringIO(), io.StringIO()
    rc = cli_main(["export", SAMPLE_CONV_ROW["id"]], stdout=out, stderr=err)
    assert rc == 0 and "# /home/me/proj" in out.getvalue()

    # search joins multi-word positional query
    out, err = io.StringIO(), io.StringIO()
    rc = cli_main(["search", "sqlite", "wal", "lock", "--json"], stdout=out, stderr=err)
    assert rc == 0 and json.loads(out.getvalue())["q"] == "sqlite wal lock"

    # Exit codes: NotFound -> 1, BadInput -> 2, IndexBusyError -> 3
    out, err = io.StringIO(), io.StringIO()
    assert cli_main(["show", "missing"], stdout=out, stderr=err) == 1
    assert "conversation not found" in err.getvalue()

    out, err = io.StringIO(), io.StringIO()
    assert cli_main(["search", ""], stdout=out, stderr=err) == 2

    monkeypatch.setattr(idx_query, "get_stats", lambda *a, **kw: (_ for _ in ()).throw(IndexBusyError("busy")))
    out, err = io.StringIO(), io.StringIO()
    assert cli_main(["stats"], stdout=out, stderr=err) == 3

    with contextlib.redirect_stdout(io.StringIO()) as said:
        assert cli_main(["--version"]) == 0
    assert re.fullmatch(r"siftd \S+ \(harnesslog \S+\)\n", said.getvalue())

    # Empty argv prints help and returns 0
    out, err = io.StringIO(), io.StringIO()
    assert cli_main([], stdout=out, stderr=err) == 0 and "usage: siftd" in out.getvalue()


def test_cli_peek_and_mcp_subcommands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Peek list, detail, --last-response, --last-prompt, --follow
    live_log = tmp_path / "sess-cli.jsonl"
    shutil.copyfile(FIXTURES / "claude_code_minimal.jsonl", live_log)
    from harnesslog.decoders import HARNESSES

    claude = next(h for h in HARNESSES if h.name == "claude_code")
    fake_sess = LiveSession(
        "s_cli123456789",
        "session:claude_code/sess-cli",
        "claude_code",
        live_log,
        1.0,
        "/test/workspace",
        "claude-3-opus",
        None,
        1,
    )

    monkeypatch.setattr("siftd.cli.list_live_sessions", lambda there, **kw: [fake_sess])
    monkeypatch.setattr(
        "siftd.cli.find_live_session",
        lambda prefix, there, **kw: (claude, fake_sess) if prefix.startswith("s_cli") else None,
    )

    out, err = io.StringIO(), io.StringIO()
    assert cli_main(["peek", "--json"], stdout=out, stderr=err) == 0
    assert json.loads(out.getvalue())[0]["session_id"] == "s_cli123456789"

    out, err = io.StringIO(), io.StringIO()
    assert cli_main(["peek", "s_cli", "--last-prompt"], stdout=out, stderr=err) == 0
    assert "README" in out.getvalue()

    out, err = io.StringIO(), io.StringIO()
    assert cli_main(["peek", "s_cli", "--last-response"], stdout=out, stderr=err) == 0
    assert "simple test project" in out.getvalue()

    out, err = io.StringIO(), io.StringIO()
    assert cli_main(["peek", "s_cli", "--follow", "--timeout", "0", "--json"], stdout=out, stderr=err) == 0
    ndjson_lines = [json.loads(line) for line in out.getvalue().strip().splitlines()]
    assert [row["role"] for row in ndjson_lines] == ["user", "assistant", "assistant"]

    # Mutually exclusive peek flags -> exit 2
    out, err = io.StringIO(), io.StringIO()
    assert cli_main(["peek", "--last-prompt", "--last-response"], stdout=out, stderr=err) == 2

    # MCP subcommand dispatches to run_mcp_stdio and forwards --config
    serve_cfg = tmp_path / "empty.toml"
    serve_cfg.touch()
    mcp_calls: list[dict[str, Any]] = []
    out, err = io.StringIO(), io.StringIO()
    # The server closes its output when the client goes.
    monkeypatch.setattr("siftd.cli.run_mcp_stdio", lambda **kw: (mcp_calls.append(kw), out.close()))
    assert (
        cli_main(
            ["mcp", "--read-only", "--index", str(tmp_path / "index.db"), "--config", str(serve_cfg)],
            stdout=out,
            stderr=err,
        )
        == 0
    )
    assert mcp_calls[0]["read_only"] is True and mcp_calls[0]["config_path"] == serve_cfg


def _jwt(began: float, ends: float) -> str:
    claims = base64.urlsafe_b64encode(json.dumps({"iat": int(began), "exp": int(ends)}).encode()).decode().rstrip("=")
    return f"e30.{claims}.c2ln"


@dataclass
class _SignInServer:
    """An identity provider on this machine: ``answers`` are what its token endpoint says next, in order."""

    url: str
    answers: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    asked: list[dict[str, str]] = field(default_factory=list)


@pytest.fixture
def issuer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_SignInServer]:
    class Handler(BaseHTTPRequestHandler):
        def _answer(self, status: int, body: dict[str, Any]) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_GET(self) -> None:
            assert self.path == "/o/siftd/.well-known/openid-configuration"
            root = server.url.removesuffix("/o/siftd/")
            self._answer(200, {"device_authorization_endpoint": f"{root}/device", "token_endpoint": f"{root}/token"})

        def do_POST(self) -> None:
            form = dict(parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
            if self.path == "/device":
                assert form == {"client_id": "siftd", "scope": "openid offline_access"}
                code = {"device_code": "SECRET-device", "user_code": "ABCD-EFGH", "interval": 2, "expires_in": 600}
                return self._answer(200, {**code, "verification_uri": "https://idp.example/device"})
            server.asked.append(form)
            self._answer(*server.answers.pop(0))

        def log_message(self, *_args: Any) -> None: ...

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server = _SignInServer(f"http://127.0.0.1:{httpd.server_port}/o/siftd/")
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    (tmp_path / "config.toml").write_text(f'[auth]\nissuer = "{server.url}"\nclient_id = "siftd"\n')
    yield server
    httpd.shutdown()
    httpd.server_close()


def _siftd(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    return cli_main(list(argv), stdout=out, stderr=err), out.getvalue(), err.getvalue()


_FOLLOWS = "Putting what only siftd.db has in the vault, then bringing the index up to date with it."


class _Terminal(io.StringIO):
    """Where a person sits. ``shows`` is what stands there by now, line by line."""

    def isatty(self) -> bool:
        return True

    def shows(self) -> list[str]:
        lines = []
        for line in self.getvalue().split("\n"):
            cells: list[str] = []
            for written in line.split("\r"):  # each time from the start of the line, over what is there
                cells[: len(written)] = written
            lines.append("".join(cells).rstrip())
        return lines


@given(
    done=st.lists(
        st.tuples(st.sampled_from(["reading logs", "making vectors"]), st.integers(0, 10**6), st.integers(0, 10**6))
        | st.text(st.characters(codec="ascii", categories=["L", "N"]), min_size=1, max_size=70),
        max_size=12,
    ),
    waits=st.booleans(),
)
def test_the_line_that_says_how_far_it_is_stands_alone_and_is_gone_at_the_end(
    done: list[tuple[str, int, int] | str], waits: bool
) -> None:
    """Nothing of an earlier one is left beside it, nor beside a line that stays. One that comes too soon after another
    about the same is passed over, and a new one of something else never is."""
    seconds = itertools.count(step=1 if waits else 0)
    stay, now = list[str](), ("", "")
    with patch("siftd.cli.progress.time.monotonic", lambda: next(seconds)), Line(screen := _Terminal()) as line:
        for one in done:
            if isinstance(one, str):
                line.tell(one)
                stay, now = [*stay, one], (now[0], "")
            else:
                line.step(*one)
                what, count, of = one
                if waits or what != now[0]:
                    now = what, f"{what}: {count:,} of {of:,}" if of else f"{what}: {count:,}" if count else what
            assert screen.shows() == [*stay, now[1]]
    assert screen.shows() == [*stay, ""]


@given(these=st.lists(st.integers()), taken=st.integers(0, 8), known=st.booleans())
def test_no_more_is_said_to_be_done_than_is_done(these: list[int], taken: int, known: bool) -> None:
    """Whoever goes through a stream with the count beside it gets all of it, in order, and nothing of it is asked for
    before its turn. One counts as done when the next is asked for, so not the last of those that somebody stops at."""
    asked, said = list[int](), list[tuple[str, int, int]]()
    of = len(these) if known else 0
    noted = (asked.append(one) or one for one in these)
    stream = each(noted, lambda *step: said.append(step), "reading", of=of)
    for nth in range(taken + 1):
        assert next(stream, None) == (these[nth] if nth < len(these) else None)
        assert asked == these[: nth + 1] and said == [("reading", n, of) for n in range(min(nth, len(these)) + 1)]


def test_a_person_at_a_terminal_sees_how_far_an_import_is_and_nobody_else_is_told(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ingest too. What is in the way of a program, a pipe or a timer is not printed there."""
    monkeypatch.setattr("siftd.cli.progress.EVERY", 0.0)
    build_rich_v16_db(old := tmp_path / "siftd.db")
    log = Path("~/.claude/projects/w/bob-shared.jsonl").expanduser()
    log.parent.mkdir(parents=True)
    _worked(log, "bob-shared", datetime(2026, 1, 1, tzinfo=UTC), [("Look for a zebra.", [("There is none.", None)])])
    os.utime(log, (0, 0))

    def run(where: str, screen: io.StringIO, *argv: str) -> str:
        paths = [f"--{name}={tmp_path / where / name}" for name in ("index", "vault", "annotations", "vectors")]
        assert cli_main([*argv, *paths, f"--legacy-db={old}"], stdout=io.StringIO(), stderr=screen) == 0
        return screen.getvalue()

    compares, imports = "comparing siftd.db with the logs: 1 of 1", ("db", "import")
    steps = {
        ("ingest", "--no-atlas"): [
            "capturing logs of claude_code: 1 of 1",
            "reading logs: 1 of 1",
            "reading siftd.db: 7",
        ],
        (*imports, "--dry-run"): [compares],
        imports: [compares, "importing from siftd.db: 6 of 6", "reading logs: 7 of 7", "writing the index: 6 of 6"],
    }
    for command, says in steps.items():
        written = run("seen", screen := _Terminal(), *command)
        assert [step for step in says if f"\r{step}" not in written] == [], (command, written.split("\r"))
        assert screen.shows() == ([_FOLLOWS, ""] if command == imports else screen.shows()[:-1] + [""])
        piped = run("piped", io.StringIO(), *command)
        assert "\r" not in piped and piped.splitlines() == screen.shows()[:-1]
        for silent in ("--json", "--quiet"):
            assert run(f"no {silent}", _Terminal(), *command, silent) == ""


def test_auth_login_waits_for_the_person_and_logout_forgets(
    tmp_path: Path, issuer: _SignInServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []
    monkeypatch.setattr(time, "sleep", waits.append)
    config = ("--config", str(tmp_path / "config.toml"))
    rc, out, err = _siftd("auth", "status", *config)
    assert (rc, out) == (1, "") and "run `siftd auth login`" in err

    grant = {"access_token": "SECRET-access", "refresh_token": "SECRET-renewal", "expires_in": 3600}
    issuer.answers = [(400, {"error": "authorization_pending"}), (400, {"error": "slow_down"}), (200, grant)]
    rc, out, err = _siftd("auth", "login", *config)
    assert rc == 0 and out.startswith(f"Signed in to {issuer.url} until ")
    assert "https://idp.example/device" in err and "ABCD-EFGH" in err and "SECRET" not in out + err
    assert waits == [2, 2, 7]
    stored = credential_file(issuer.url)
    assert (stored.stat().st_mode & 0o777, stored.parent.stat().st_mode & 0o777) == (0o600, 0o700)

    rc, out, err = _siftd("auth", "status", "--json", *config)
    assert rc == 0 and json.loads(out)["renewable"] is True and "SECRET" not in out + err
    assert _siftd("auth", "logout", *config)[:2] == (0, f"Signed out of {issuer.url}\n")
    assert _siftd("auth", "status", *config)[0] == 1

    issuer.answers = [(400, {"error": "access_denied"})]
    rc, out, err = _siftd("auth", "login", *config)
    assert (rc, out) == (1, "") and "denied" in err and not stored.exists()

    (tmp_path / "config.toml").write_text("")
    rc, _out, err = _siftd("auth", "login", *config)
    assert rc == 1 and "issuer and client_id under [auth]" in err


def test_a_sign_in_is_renewed_from_the_middle_of_its_life(tmp_path: Path, issuer: _SignInServer) -> None:
    """A renewal token may end with the access token, so waiting for the end loses both. 0.17's file, which does not
    say when the sign-in began, is read too, and every way a renewal can fail says what is left."""
    day, now = 86400.0, time.time()
    stored, status = credential_file(issuer.url), ("auth", "status", "--config", str(tmp_path / "config.toml"))

    def store(age: float, left: float) -> None:
        """What 0.17 writes."""
        old = {"issuer": issuer.url, "access_token": _jwt(now - age * day, now + left * day), "token_type": "Bearer"}
        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_text(json.dumps({**old, "refresh_token": "old", "expires_at": now + left * day, "scope": "s"}))

    store(14, 16)
    assert _siftd(*status)[0] == 0 and not issuer.asked

    store(16, 14)
    issuer.answers = [(200, {"access_token": "new-access", "refresh_token": "new", "expires_in": 30 * day})]
    rc, out, err = _siftd(*status)
    assert (rc, err) == (0, "") and f"{datetime.fromtimestamp(now + 30 * day).astimezone():%Y-%m-%d}" in out
    assert issuer.asked == [{"grant_type": "refresh_token", "refresh_token": "old", "client_id": "siftd"}]
    kept = json.loads(stored.read_text())
    assert (kept["access_token"], kept["refresh_token"], kept["scope"]) == ("new-access", "new", "s")
    assert _siftd(*status)[0] == 0 and len(issuer.asked) == 1

    # Refused while the token still works: it is used, with a warning. Refused once it has ended: sign in again.
    refused = (400, {"error": "invalid_grant"})
    store(16, 14)
    issuer.answers = [refused]
    rc, out, err = _siftd(*status)
    assert rc == 0 and out.startswith("Signed in") and "could not renew" in err and "invalid_grant" in err
    store(31, -1)
    issuer.answers = [refused]
    rc, out, err = _siftd(*status)
    assert (rc, out) == (1, "") and "has ended" in err and "run `siftd auth login`" in err


def test_a_token_the_server_turned_down_is_renewed_once_by_whoever_comes_first(
    tmp_path: Path, issuer: _SignInServer
) -> None:
    """A renewal token works once. Everybody turned down with the same token shares the first one's new token."""
    settings = Issuer.configured(tmp_path / "config.toml")
    issuer.answers = [(200, {"access_token": "second", "refresh_token": "r2", "expires_in": 3600})]
    stored = credential_file(issuer.url)
    stored.parent.mkdir(parents=True)
    stored.write_text(json.dumps({"issuer": issuer.url, "access_token": "first", "refresh_token": "r1"}))
    assert current(settings)[0].access_token == "first"
    with ThreadPoolExecutor(4) as pool:
        got = list(pool.map(lambda _: current(settings, rejected="first")[0].access_token, range(4)))
    assert got == ["second"] * 4 and len(issuer.asked) == 1


def test_siftd_erase_takes_a_conversation_out_for_good(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    named = {"--index": "index.db", "--vault": "vault", "--annotations": "tags", "--accounts": "accounts"}
    paths = [f"{flag}={tmp_path / name}" for flag, name in {**named, "--vectors": "v", "--legacy-db": "old"}.items()]
    for sid, agent in (("s-one", None), ("s-one", "a1"), ("s-two", None)):
        log = tmp_path / "logs" / (f"{sid}/subagents/agent-{agent}.jsonl" if agent else f"{sid}.jsonl")
        log.parent.mkdir(parents=True, exist_ok=True)
        said = {"type": "user", "uuid": f"u{agent}", "sessionId": sid, "timestamp": "2026-12-08T13:00:00Z"}
        said |= {"agentId": agent, "isSidechain": True} if agent else {}
        log.write_text(json.dumps({**said, "message": {"role": "user", "content": f"words of {sid}"}}) + "\n")
        assert _siftd(*paths, "capture", "--path", str(log), "--force", "--quiet") == (0, "", "")
    assert _siftd(*paths, "ingest", "--skip-capture", "--no-atlas", "--quiet") == (0, "", "")

    def listed() -> set[str]:
        rows = json.loads(_siftd(*paths, "query", "--set-aside", "--json")[1])["conversations"]
        return {row["id"] for row in rows}

    one, agent, two = (session_id(session_ref("claude_code", sid)) for sid in ("s-one", "s-one.a1", "s-two"))
    assert listed() == {one, agent, two}
    rc, out, err = _siftd(*paths, "erase", one)
    assert (rc, out) == (2, "") and "it sent 1 agent" in err and "--agents or --no-agents" in err
    assert _siftd(*paths, "erase", "s_nosuch")[0] != 0 and listed() == {one, agent, two}
    rc, out, _err = _siftd(*paths, "erase", one, "--agents", "-r", "a key", "--json")
    assert rc == 0 and json.loads(out)["erased"] == [one, agent] and listed() == {two}
    (records,) = (tmp_path / "vault").glob("devices/*/erasures.jsonl")
    said = erased_logs(tmp_path / "vault", [(device_name(), line) for line in records.read_bytes().splitlines()])
    assert [(e.by, e.reason, e.part) for e in said] == [("cli", "a key", False)] * 2
    copies = ("laptop/claude_code/x", "desk/claude_code/x", "desk/siftd.db/claude_code%2Fx")  # of one conversation
    told = erased_logs(tmp_path / "vault", [("hub", json.dumps({"erase": f"cap:{at}@1"}).encode()) for at in copies])
    assert [(e.source, e.devices) for e in told] == [("claude_code/x", ("desk", "laptop"))]
    assert _siftd(*paths, "rebuild", "--no-atlas", "--quiet") == (0, "", "") and listed() == {two}

    # It goes on: what is new is kept, and what was erased stays so
    log = tmp_path / "logs" / "s-one.jsonl"
    later = {**json.loads(log.read_text()), "uuid": "later", "message": {"role": "user", "content": "a new day"}}
    log.write_text(log.read_text() + json.dumps(later) + "\n")
    assert _siftd(*paths, "capture", "--path", str(log), "--force", "--quiet") == (0, "", "")
    assert _siftd(*paths, "ingest", "--skip-capture", "--no-atlas", "--quiet") == (0, "", "")
    assert listed() == {one, two}
    shown = _siftd(*paths, "show", one, "--md")[1]
    assert "a new day" in shown and "words of s-one" not in shown

    # Named as it is in the vault it goes from the index as well, and there need be none for that
    assert _siftd(*paths, "erase", f"cap:{device_name()}/claude_code/s-two@1:1", "--quiet") == (0, "", "")
    assert listed() == {one}
    (tmp_path / "index.db").unlink()
    assert _siftd(*paths, "erase", f"cap:{device_name()}/claude_code/s-one", "--quiet") == (0, "", "")
    assert not (tmp_path / "index.db").exists()


class _ClaudeSession:
    """A session of Claude Code in a home, with a log for each of its agents, by the names of :class:`RoamSession`."""

    def __init__(self, home: Path, sid: str) -> None:
        self._log, self._sid, self._agents = home / ".claude/projects/p" / f"{sid}.jsonl", sid, 1

    def send_agent(self, _by: int) -> int:
        self._agents += 1
        return self._agents

    def ask(self, conversation: int, text: str) -> None:
        log, said = self._log, {"type": "user", "uuid": text, "sessionId": self._sid}
        if conversation != 1:
            log = log.with_suffix("") / "subagents" / f"agent-{conversation}.jsonl"
            said |= {"agentId": str(conversation), "isSidechain": True}
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as file:
            said |= {"timestamp": "2026-12-08T13:00:00Z", "message": {"role": "user", "content": text}}
            file.write(json.dumps(said) + "\n")


_SAID_SINCE = st.tuples(st.sampled_from(["ask", "send"]), st.integers(0, 9))


@settings(max_examples=25, deadline=None)
@given(
    in_one_file=st.booleans(),
    before=st.lists(st.integers(0, 9), max_size=2),
    since=st.lists(_SAID_SINCE, max_size=6),
    agents=st.sampled_from([None, "--agents", "--no-agents"]),
)
@example(in_one_file=False, before=[], since=[("ask", 0), ("send", 0), ("send", 1)], agents="--agents")
@example(in_one_file=True, before=[], since=[("ask", 0), ("send", 0), ("send", 1)], agents="--agents")
@example(in_one_file=False, before=[], since=[("send", 0)], agents=None)
@example(in_one_file=True, before=[0], since=[("ask", 0), ("ask", 1)], agents="--no-agents")
def test_an_erased_conversation_goes_with_what_was_said_in_it_just_now(
    in_one_file: bool, before: list[int], since: list[tuple[str, int]], agents: str | None
) -> None:
    """Also what no ingest would take in yet, and the agents that started since the last one. They are asked for as
    any others are, and then nothing changes. No other log is taken in for that, and what is said later is kept."""
    with tempfile.TemporaryDirectory(prefix="siftd_erase_") as tmp, pytest.MonkeyPatch.context() as env:
        for name, place in own_home(Path(tmp)).items():
            env.setenv(name, place)
        home, harness = Path(tmp, "home"), "pi_roam" if in_one_file else "claude_code"

        def session(sid: str) -> RoamSession | _ClaudeSession:
            return RoamSession(home / "DATA/pi/pis/default/workers", sid) if in_one_file else _ClaudeSession(home, sid)

        def id_of(conversation: int, sid: str = "s-one") -> str:
            return session_id(session_ref(harness, sid if conversation == 1 else f"{sid}.{conversation}"))

        def kept() -> bytes:
            return b"".join(rawcask_zstd.decompress(path.read_bytes()) for path in sorted(home.rglob("*.zst")))

        def listed() -> set[str]:
            assert _siftd("ingest", "--force", "--no-atlas", "--quiet") == (0, "", "")
            return {row["id"] for row in json.loads(_siftd("query", "--set-aside", "--json")[1])["conversations"]}

        one, other, there = session("s-one"), session("s-two"), [1]
        for by in before:
            there.append(one.send_agent(there[by % len(there)]))
        for conversation in there:
            one.ask(conversation, "SAID early.")
        other.ask(1, "OTHER early.")
        assert listed() == {*map(id_of, there), id_of(1, "s-two")}

        other.ask(1, "OTHER just now.")
        session("s-three").ask(1, "OTHER just now.")
        for n, (what, which) in enumerate(since):
            conversation = there[which % len(there)]
            if what == "send":
                there.append(conversation := one.send_agent(conversation))
            one.ask(conversation, f"SAID just now, {n}.")
        had, going = kept(), there[:1] if agents == "--no-agents" else there
        rc, out, err = _siftd("erase", id_of(1), *([agents] if agents else []), "--json")
        if agents is None and there[1:]:
            known = len(before) or len(there) - 1  # those since the last ingest are looked for where it knows of none
            assert rc == 2 and f"it sent {known} agent" in err and kept() == had
            return
        assert rc == 0 and json.loads(out)["erased"][0] == id_of(1)
        assert {*json.loads(out)["erased"]} == {*map(id_of, going)}
        assert b"OTHER early." in kept() and b"OTHER just now." not in kept()
        assert listed() & {*map(id_of, there)} == {id_of(one) for one in there if one not in going}
        assert there != going or b"SAID" not in kept()

        one.ask(1, "A new day.")
        assert id_of(1) in listed()
        shown = _siftd("show", id_of(1), "--md")[1]
        assert "A new day." in shown and "SAID" not in shown


def test_an_erasure_says_what_of_a_conversation_it_could_not_know() -> None:
    """Whatever keeps siftd from the log, what it has of the conversation goes; and what the log says besides comes in
    once it can be read."""
    home, main = Path(os.environ["HOME"]), session_id(session_ref("claude_code", "s-one"))
    session, log = _ClaudeSession(home, "s-one"), home / ".claude/projects/p/s-one.jsonl"
    not_erased = "what it says and siftd has not taken in yet is not erased, and comes in as new"

    def ingest() -> set[str]:
        assert _siftd("ingest", "--force", "--no-atlas", "--quiet")[0] == 0
        return {row["id"] for row in json.loads(_siftd("query", "--set-aside", "--json")[1])["conversations"]}

    def erase(conversation: str = main) -> str:
        rc, out, err = _siftd("erase", conversation)
        assert rc == 0 and out.startswith("Erased "), err
        return out

    def lock(yes: bool) -> None:
        log.chmod(0 if yes else 0o600)

    def misspell(yes: bool) -> None:
        config_file().write_text("[adapters.claude_code]\nenabled = 3\n" if yes else "")

    config_file().parent.mkdir(parents=True, exist_ok=True)
    for keep_away, why in ((lock, f"{log} could not be read (EACCES)"), (misspell, "adapters.claude_code.enabled")):
        session.ask(1, f"Early, {why}.")
        assert ingest() == {main}
        session.ask(1, f"Just now, {why}.")
        keep_away(True)
        said = erase()
        assert why in said and not_erased in said
        keep_away(False)
        assert ingest() == {main}
        shown = _siftd("show", main, "--md")[1]
        assert f"Just now, {why}." in shown and "Early" not in shown
    assert not_erased not in erase() and ingest() == set()

    # Of another machine's, siftd has what was captured there
    _ClaudeSession(home, "s-two").ask(1, "On the bench.")
    theirs = log.with_name("s-two.jsonl")
    capture_vault.capture_source(Vault(vault_dir(), "bench"), claude_code.HARNESS, theirs, force=True)
    assert _siftd("ingest", "--skip-capture", "--no-atlas", "--quiet")[0] == 0
    said = erase(session_id(session_ref("claude_code", "s-two")))
    assert f"a log of it is on bench: {not_erased}" in said


def test_nothing_more_is_taken_in_of_an_erased_chat_that_its_harness_writes_anew(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What was erased would be back with it. The command says so, and the log is none that waits to be taken in. So it
    stays where what was erased cannot be looked at just then."""
    for name, place in own_home(tmp_path).items():
        monkeypatch.setenv(name, place)
    chat = tmp_path / "home" / ".config/Code/User/workspaceStorage/w/chatSessions/a-chat.json"
    chat.parent.mkdir(parents=True)

    def goes_on(turns: int) -> None:
        turn = {"timestamp": 1, "message": {"text": "Descale it"}, "response": [{"value": "Done"}]}
        said = [{**turn, "requestId": f"r{n}"} for n in range(turns)]
        chat.write_text(json.dumps({"version": 3, "sessionId": "a-chat", "creationDate": 1, "requests": said}))
        os.utime(chat, (time.time() - 1000,) * 2)
        for noted in (tmp_path / "home").rglob("sources/**/*.jsonl"):
            os.utime(noted, (0, 0))

    goes_on(1)
    assert _siftd("ingest", "--no-atlas", "--quiet") == (0, "", "")
    (row,) = json.loads(_siftd("query", "--json")[1])["conversations"]
    rc, out, _err = _siftd("erase", row["id"])
    assert rc == 0 and "siftd takes in nothing more of this one" in out
    goes_on(2)
    (erasures,) = (tmp_path / "home").rglob("erasures.jsonl")
    for call, at in itertools.product((os.stat, os.scandir), (erasures, erasures.parent, erasures.parent.parent)):

        def fails(path: Any = ".", *args: Any, _call: Any = call, _at: str = str(at), **inputs: Any) -> Any:
            if str(path) == _at:
                raise OSError(errno.EIO, "Input/output error", _at)
            return _call(path, *args, **inputs)

        with patch.object(os, call.__name__, fails):
            assert _siftd("ingest", "--no-atlas", "--quiet")[0] in (0, 3)
        assert not list((tmp_path / "home").rglob("*.zst"))
    for command in ("query", "ingest", "query"):
        said = json.loads(_siftd(command, "--json")[1])
        if command == "query":
            assert (said["conversations"], said["not_taken_in"]["logs"]) == ([], 0)
    assert not list((tmp_path / "home").rglob("*.zst"))


def test_opencode_keeps_what_was_erased_and_siftd_takes_in_nothing_more_of_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``siftd erase`` says so. Where 0.18.0rc1 erased, nobody knows what to leave out: then all of it is listed again,
    and the doctor says what to do. Of a database that has more than siftd can put in a copy, it takes in nothing."""
    for name, place in own_home(tmp_path).items():
        monkeypatch.setenv(name, place)
    monkeypatch.delenv("OPENCODE_DB", raising=False)
    path = Path(os.environ["XDG_DATA_HOME"], "opencode", "opencode.db")

    def says(name: str) -> None:
        with contextlib.closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("INSERT INTO session VALUES (?, '/w', NULL, 1, 1)", (name,))
            conn.execute('INSERT INTO message VALUES (?, ?, \'{"role": "user"}\', 1, 1)', (f"m-{name}", name))
            part = json.dumps({"type": "text", "text": f"Said by {name}"})
            conn.execute("INSERT INTO part VALUES (?, ?, ?, ?, 1, 1)", (f"p-{name}", f"m-{name}", name, part))

    def listed(rc: int = 0) -> set[str]:
        assert _siftd("ingest", "--no-atlas", "--quiet")[0] == rc
        rows = json.loads(_siftd("query", "--set-aside", "--json")[1])["conversations"]
        return {ids[row["id"]] for row in rows}

    def told() -> list[str]:
        return [one["note"] for one in json.loads(_siftd("doctor", "--json")[1])["findings"]]

    ids = {session_id(session_ref("opencode", name)): name for name in ("one", "two", "three", "four", "five")}
    path.parent.mkdir(parents=True)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE session (id, directory, parent_id, time_created, time_updated)")
        conn.execute("CREATE TABLE message (id, session_id, data, time_created, time_updated)")
        conn.execute("CREATE TABLE part (id, message_id, session_id, data, time_created, time_updated)")
    says("one")
    assert listed() == {"one"}
    more = "but siftd takes in nothing more of"
    assert f"OpenCode itself still has it, {more} it" in _siftd("erase", next(iter(ids)))[1]
    says("two"), says("three")
    assert listed() == {"two", "three"} and told() == []
    vault = Vault(vault_dir(), device_name())
    (log,) = (found.address for found in scan_vault_sources(vault) if not vault.generation(found.address).erased)
    vault.erase(log, reason="as 0.18.0rc1 did")
    says("four")
    assert listed() == {"two", "three", "four"}
    (note,) = told()
    (command,) = re.findall(r"`siftd (erase cap:[^`]*)`", note)
    assert f"OpenCode itself still has the 3 conversations, {more} them" in _siftd(*command.split())[1]
    says("five")
    assert listed() == {"five"} and told() == []

    monkeypatch.setattr("siftd.capture.opencode.TABLES", {"session": "id"})
    says("six")
    newer = "OpenCode may be newer than this siftd knows it"
    assert newer in _siftd("ingest", "--no-atlas")[1] and listed() == {"five"}
    (note,) = told()
    assert newer in note and str(path) in note


def test_siftd_erase_takes_one_conversation_out_of_a_session_kept_in_one_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pi Roam's agents are in one database with their session. Erasing one leaves the others, and it stays erased."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    named = {"--index": "index.db", "--vault": "vault", "--annotations": "tags", "--accounts": "accounts"}
    paths = [f"{flag}={tmp_path / name}" for flag, name in {**named, "--vectors": "v", "--legacy-db": "old"}.items()]
    roam = RoamSession(tmp_path / "data" / "pi" / "pis" / "default" / "workers", "s-one")
    agents = {1: "s-one", **{(sent := roam.send_agent(1)): f"s-one.{sent}" for _ in range(2)}}
    for agent, sid in agents.items():
        roam.ask(agent, f"words of {sid}")
    ingest = ("ingest", "--harness", "pi_roam", "--no-atlas", "--force", "--quiet")
    ids = {session_id(session_ref("pi_roam", sid)): sid for sid in agents.values()}

    def listed() -> dict[str, bool]:
        """What is listed, and whether it still says what it did."""
        assert _siftd(*paths, *ingest) == (0, "", "")
        rows = json.loads(_siftd(*paths, "query", "--set-aside", "--json")[1])["conversations"]
        shown = {row["id"]: _siftd(*paths, "show", row["id"], "--md")[1] for row in rows}
        return {ids[at]: f"words of {ids[at]}\n" in text for at, text in shown.items()}

    main, one, two = agents.values()
    assert listed() == {main: True, one: True, two: True}
    by_sid = {sid: at for at, sid in ids.items()}
    rc, out, _err = _siftd(*paths, "erase", by_sid[one], "--json")
    assert rc == 0 and json.loads(out)["erased"] == [by_sid[one]] and listed() == {main: True, two: True}
    assert "--agents or --no-agents" in _siftd(*paths, "erase", by_sid[main])[2]
    assert _siftd(*paths, "erase", by_sid[main], "--no-agents", "--quiet")[0] == 0 and listed() == {two: True}

    # It goes on: what is new is kept, and what was erased stays so
    roam.ask(1, "a new day")
    assert listed() == {main: False, two: True}
    assert _siftd(*paths, "erase", by_sid[main], "--agents", "--quiet")[0] == 0 and listed() == {}
    roam.answer(1, "and another")
    assert listed() == {main: False}


def test_a_database_that_cannot_be_read_is_named_and_stops_no_other_capture(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    workers = tmp_path / "pi" / "pis" / "default" / "workers"
    sessions = {sid: RoamSession(workers, sid) for sid in ("later", "sound", "torn")}
    for roam in sessions.values():
        roam.ask(1, "hello")
    sessions["torn"].path.write_bytes(b"no database")
    with contextlib.closing(sqlite3.connect(sessions["later"].path)) as conn, conn:
        conn.execute("UPDATE chord_store_schema SET version = 99")
    catalog, ingest = _op("ingest", ctx)
    asked = {"harness": "pi_roam", "force": True, "atlas": False}
    with patch.dict(os.environ, {"XDG_DATA_HOME": str(tmp_path)}):
        out = to_json(faceplate_call(catalog, ingest, asked, source="json", caller=Caller("python", context=ctx)))
    listed = [row["id"] for row in idx_query.list_conversations(ctx.index_path)["conversations"]]
    assert listed == [session_id(session_ref("pi_roam", "sound"))]
    [told] = out["remainder"]
    assert (told["kind"], told["count"], out["capture"]["captured"]) == ("log-not-captured", 2, 1)
    catalog, capture = _op("capture", ctx)
    for sid, why in (("later", "version 99"), ("torn", "not a")):
        assert f"{sessions[sid].path} (AdapterParseError)" in told["note"]
        asked = {"harness": "pi_roam", "path": str(sessions[sid].path)}
        with pytest.raises(BadInput, match=why):
            faceplate_call(catalog, capture, asked, source="json", caller=Caller("python", context=ctx))


#: What siftd 0.17 may have noted of a conversation, besides its texts; the log says it otherwise, or not at all.
_ATTRIBUTE = "INSERT INTO attributes (id, target_kind, target_id, key, value, scope) VALUES"
_NOTED_IN_OLD = {
    "nothing": "SELECT 1",
    "less": "UPDATE event_response SET output_tokens = 44",
    "tokens read": "UPDATE event_response SET input_tokens = 121",
    "tokens written": "UPDATE event_response SET output_tokens = 46",
    "tokens cached": "UPDATE attributes SET value = '8' WHERE key = 'cache_read_input_tokens'",
    "tokens thought": f"{_ATTRIBUTE} ('a2', 'response', 'r', 'reasoning_output_tokens', '5', 'provider')",
    "a model": "UPDATE models SET raw_name = 'claude-opus-4-1'",
    "an account of the session": "INSERT INTO conversation_model_usage VALUES ('01OLD', 'm', 900, 90, NULL, NULL)",
    "who sent it": "INSERT INTO conversation_links VALUES ('01OLD', 'subagent', 'claude_code::boss', NULL)",
    "what it was sent for": f"{_ATTRIBUTE} ('a3', 'conversation', '01OLD', 'agent_description', 'Sound it', '')",
}


@pytest.mark.parametrize("noted", _NOTED_IN_OLD)
def test_nothing_that_0_17_had_of_a_conversation_goes_with_its_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, noted: str
) -> None:
    """Held against what siftd.db says by itself, and not against the index, which goes by the log: the import keeps all
    rows of a conversation that anything is noted of in there alone. Its id and its tags are there in any case, also one
    whose name no tag may have now."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    old, log = tmp_path / "siftd.db", tmp_path / "talk.jsonl"
    asked, answered = "2026-06-05T14:00:00Z", "2026-06-05T14:00:09Z"
    with contextlib.closing(sqlite3.connect(old)) as conn, conn:
        conn.executescript((Path(__file__).parent / "fixtures" / "schemas" / "v16.sql").read_text(encoding="utf-8"))
        conn.executescript(f"""
            INSERT INTO harnesses (id, name, source) VALUES ('h', 'claude_code', 'anthropic');
            INSERT INTO models (id, raw_name, name) VALUES ('m', 'claude-sonnet-4-5', 'claude-sonnet-4-5');
            INSERT INTO conversations (id, external_id, harness_id, started_at)
                VALUES ('01OLD', 'claude_code::talk', 'h', '{asked}');
            INSERT INTO events VALUES ('p', 'prompt', '01OLD', NULL, 'u1', '{asked}', 0);
            INSERT INTO events VALUES ('r', 'response', '01OLD', 'p', 'a1', '{answered}', 1);
            INSERT INTO event_content VALUES ('c1', 'p', 0, 'text', '{{"text": "How deep?"}}');
            INSERT INTO event_content VALUES ('c2', 'r', 0, 'text', '{{"text": "Four metres."}}');
            INSERT INTO event_response VALUES ('r', 'm', NULL, 120, 45);
            INSERT INTO attributes VALUES ('a1', 'response', 'r', 'cache_read_input_tokens', '7', 'provider');
            INSERT INTO tags VALUES ('t1', 'two words', NULL, '{asked}'), ('t2', 'one-word', NULL, '{asked}');
            INSERT INTO tag_assignments VALUES ('1', 'conversation', '01OLD', 't1', '{asked}');
            INSERT INTO tag_assignments VALUES ('2', 'conversation', '01OLD', 't2', '{asked}');
        """)
        conn.execute(_NOTED_IN_OLD[noted])
    usage = {"input_tokens": 120, "output_tokens": 45, "cache_read_input_tokens": 7}
    reply = {"id": "m1", "role": "assistant", "model": "claude-sonnet-4-5", "usage": usage}
    said = [
        {"type": "user", "uuid": "u1", "timestamp": asked, "message": {"role": "user", "content": "How deep?"}},
        {"type": "assistant", "uuid": "a1", "timestamp": answered, "message": reply},
    ]
    reply["content"] = [{"type": "text", "text": "Four metres."}]
    log.write_text("".join(json.dumps({"sessionId": "talk", **line}) + "\n" for line in said))
    named = {"--index": "index.db", "--vault": "vault", "--annotations": "tags", "--accounts": "accounts"}
    named |= {"--vectors": "v", "--legacy-db": "siftd.db"}
    paths = [f"{flag}={tmp_path / name}" for flag, name in named.items()]
    ingest = ("ingest", "--skip-capture", "--no-atlas", "--quiet")

    def by_its_old_id() -> tuple[str, list[str]]:
        shown = json.loads(_siftd(*paths, "show", "01OLD", "--json")[1])["conversation"]
        return shown["id"], shown["tags"]

    assert _siftd(*paths, *ingest) == (0, "", "")
    alone, was = by_its_old_id(), [*read_legacy_db(old)]
    assert alone[1] == ["one-word", "two-words"]
    assert _siftd(*paths, "capture", "--path", str(log), "--force", "--quiet") == (0, "", "")
    assert _siftd(*paths, *ingest) == (0, "", "")
    rc, out, _err = _siftd(*paths, "db", "import", "--json")
    done, all_rows = json.loads(out), noted not in ("nothing", "less")
    assert rc == 0 and (done["fuller"], done["names"], done["tags"]) == (all_rows, not all_rows, 2)
    old.unlink()
    (tmp_path / "index.db").unlink()
    assert _siftd(*paths, *ingest) == (0, "", "") and by_its_old_id() == alone
    vault = Reader(tmp_path / "vault")
    [kept] = [read_rows(vault.read(at)) for at in vault.sources() if at.source.startswith("siftd.db")]
    assert (kept == was) == all_rows


def test_siftd_db_import_takes_in_what_only_the_old_database_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From before there is an index to the day siftd.db is deleted: the command says what it did and what is left,
    and the doctor sends people there for as long as something is. siftd.db is as it was, to the byte."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    named = {"--index": "index.db", "--vault": "vault", "--annotations": "tags", "--accounts": "accounts"}
    named |= {"--vectors": "v", "--legacy-db": "siftd.db"}
    paths, old = [f"{flag}={tmp_path / name}" for flag, name in named.items()], tmp_path / "siftd.db"
    ingest = ("ingest", "--skip-capture", "--no-atlas", "--quiet")

    def run(*argv: str) -> tuple[int, str, str]:
        return _siftd(*paths, *argv)

    def rows() -> list[dict[str, Any]]:
        return json.loads(run("query", "-n", "0", "--set-aside", "--json")[1])["conversations"]

    def findings() -> list[tuple[str, str]]:
        return [(found["kind"], found["note"]) for found in json.loads(run("doctor", "--json")[1])["findings"]]

    def refused(said: str) -> None:
        rc, out, err = run("db", "import")
        assert (rc, out) == (1, "") and said in err and err.count("\n") == 1

    def add_to_old(sid: str, prompt: str | None) -> None:
        with contextlib.closing(sqlite3.connect(old)) as conn, conn:
            conn.execute(
                "INSERT INTO conversations (id, external_id, harness_id, started_at) VALUES (?, ?, 'h_cc', ?)",
                (sid, f"claude_code::{sid}", "2026-06-07T10:00:00Z"),
            )
            if prompt is not None:
                event = (f"e-{sid}", "prompt", sid, "2026-06-07T10:00:00Z")
                conn.execute("INSERT INTO events (id, kind, conversation_id, timestamp) VALUES (?, ?, ?, ?)", event)
                block = (f"b-{sid}", f"e-{sid}", 0, "text", json.dumps({"text": prompt}))
                conn.execute("INSERT INTO event_content VALUES (?, ?, ?, ?, ?)", block)

    refused(f"there is no database of siftd 0.17 at {old}")
    ids = build_rich_v16_db(old)
    add_to_old("cleared", clear := "<command-name>/clear</command-name>")
    as_it_was = old.read_bytes()
    refused("run `siftd ingest` first")
    assert run(*ingest) == (0, "", "")
    logs = {sid: tmp_path / "logs" / f"{sid}.jsonl" for sid in ("cleared", "bob-shared")}
    (tmp_path / "logs").mkdir()
    for (sid, log), prompt in zip(logs.items(), (clear, "Its log is still there"), strict=True):
        said = {"type": "user", "sessionId": sid, "uuid": "u1", "timestamp": "2026-06-05T14:00:00Z"}
        log.write_text(json.dumps({**said, "message": {"role": "user", "content": prompt}}) + "\n")
        assert run("capture", "--path", str(log), "--force", "--quiet") == (0, "", "")
    for version, why in (("99", "made with a newer siftd"), (str(FOLD_VERSION), "run `siftd ingest` first")):
        with contextlib.closing(sqlite3.connect(tmp_path / "index.db")) as conn, conn:
            conn.execute("UPDATE index_meta SET value = ? WHERE key = 'fold_version'", (version,))
        refused(why)
    assert run(*ingest) == (0, "", "")

    before, stores = rows(), _everything_under(tmp_path)
    [(kind, note)] = findings()
    assert kind == "old-database" and note.startswith("6 conversations are only in") and "`siftd db import`" in note
    assert run("db", "import", "--dry-run") == (
        0,
        "Would import 6 conversations that nothing but siftd.db had\n"
        "Would import 1 conversation that siftd.db says more of than the log\n"
        "Would import the old ids and project of 1 conversation that siftd has already\nWould import 4 tags\n",
        "",
    )
    assert _everything_under(tmp_path) == stores
    rc, out, err = run("db", "import")
    assert (rc, err) == (0, f"{_FOLLOWS}\n") and re.fullmatch(
        r"Imported 6 conversations that nothing but siftd.db had\n"
        r"Imported 1 conversation that siftd.db says more of than the log, [\d.]+ KiB\n"
        r"Imported the old ids and project of 1 conversation that siftd has already\nImported 4 tags\n"
        rf"siftd does not need {re.escape(str(old))} any more: you can delete it, or put it away\n",
        out,
    )
    assert rows() == before and findings() == [] and old.read_bytes() == as_it_was
    done, stores = (0, f"Nothing to import\n{out.splitlines()[-1]}\n", ""), _everything_under(tmp_path / "vault")
    assert run("db", "import", "--dry-run") == done and run("db", "import") == done
    assert _everything_under(tmp_path / "vault") == stores and run("db", "import", "--quiet") == (0, "", "")

    # Not even then may siftd.db go when a log is damaged that the index has read: nothing else might say what it said
    held = Reader(tmp_path / "vault")
    [its] = [at for at in held.sources() if at.source == "claude_code/bob-shared"]
    chunk = held.generation(its).chunks[0].sha256
    whole = (part := held.root / "chunks" / chunk[:2] / f"{chunk}.zst").read_bytes()
    for damage in (part.unlink, lambda: part.write_bytes(bytes(len(whole)))):
        damage()
        for again in (("--dry-run",), ()):
            rc, out, err = run("db", "import", *again)
            assert (rc, out) == (1, "Nothing to import\n") and "warning: 1 conversation stays in siftd.db" in err
        part.write_bytes(whole)
    assert run("db", "import") == done

    # A tag that is taken off stays off, and what is erased stays away, though siftd.db still says otherwise
    [one, *_] = ids["alice_legacy_ids"]
    tagged = {row["id"]: row["tags"] for row in before}
    parent = json.loads(run("show", one, "--json")[1])["conversation"]["id"]
    assert "alice-only" in tagged[parent] and run("tag", "remove", one, "alice-only")[0] == 0
    rc, out, _err = run("erase", ids["codex_legacy_id"], "--json")
    assert rc == 0 and [r["kind"] for r in json.loads(out)["remainder"]] == ["old-database"]
    [gone] = json.loads(out)["erased"]
    erased = "Left out what siftd.db still says of 1 conversation that something was erased from\n"
    done = (0, done[1].replace("\n", f"\n{erased}", 1), "")
    assert run("db", "import") == done
    left = [{**row, "tags": [t for t in row["tags"] if (row["id"], t) != (parent, "alice-only")]} for row in before]
    left = [row for row in left if row["id"] != gone]
    assert rows() == left

    # What cannot be put in a vault stays where it is, and what another siftd.db says of a conversation that was
    # imported before does; and the command says so for as long as they do
    add_to_old("quiet", None)
    add_to_old("x" * 300, "Too long a name")
    with contextlib.closing(sqlite3.connect(old)) as conn, conn:
        first = "SELECT id FROM events WHERE conversation_id = ? AND kind = 'prompt' ORDER BY sequence LIMIT 1"
        told = ('{"text": "Another thing"}', one)
        assert conn.execute(f"UPDATE event_content SET content = ? WHERE event_id = ({first})", told).rowcount == 1
    assert run(*ingest) == (0, "", "")
    for _ in range(2):
        rc, out, err = run("db", "import")
        assert rc == 1 and set(err.splitlines()[1:]) == {
            f"warning: 1 conversation stays in siftd.db alone: {why}"
            for why in (
                "an id that is too long for the name of a file",
                "it says more there than in what was imported before",
            )
        }
        assert out == (
            "Nothing to import\nLeft out 1 conversation in which nobody said anything, as siftd does everywhere\n"
            f"{erased}"
        )
    assert [kind for kind, _ in findings()] == ["old-database"]
    old.write_bytes(as_it_was)
    assert run(*ingest) == (0, "", "") and run("db", "import") == done

    # siftd 0.17 went on: a conversation with a log and one without get a tag of its own from it, then another id twice,
    # and last their folder is of another project, and is not after all. They keep all that, and what they were called
    its, at = "WHERE external_id LIKE 'claude_code::bob-%'", "2026-06-08T10:00:00Z"
    tag = f"SELECT 'late' || c.id, 'conversation', c.id, 'tg_deriv', '{at}' FROM conversations c"
    again = "Imported the old ids and projects of 2 conversations that siftd has already"
    for changes in (
        [f"INSERT INTO tag_assignments {tag} {its}"],
        [f"UPDATE conversations SET id = 'anew-' || id {its}"],
        [f"UPDATE conversations SET id = 'newer-' || id {its}"],
        [f"INSERT INTO workspaces VALUES ('moved', '/moved', 'git@example:moved/here.git', '{at}')"]
        + [f"UPDATE conversations SET workspace_id = 'moved' {its}"],
        [f"UPDATE conversations SET workspace_id = 'w_shared' {its}"],
    ):
        with contextlib.closing(sqlite3.connect(old)) as conn, conn:
            for change in changes:
                conn.execute(change)
        assert run(*ingest) == (0, "", "")
        assert run("db", "import") == (0, done[1].replace("Nothing to import", again), f"{_FOLLOWS}\n"), changes
        assert run("db", "import") == done
    late, _ = bobs = [session_id(session_ref("claude_code", sid)) for sid in ("bob-shared", "bob-private")]
    for row in (row for row in left if row["id"] in bobs):  # the last word on the folder's remote is siftd.db's
        row |= {"tags": sorted([*row["tags"], "siftd:derivative"]), "project": "shared"}

    old.unlink()
    assert run(*ingest) == (0, "", "") and rows() == left and findings() == []
    since = [f"{new}{was}" for new in ("anew-", "newer-anew-") for was in ids["bob_legacy_ids"]]
    for legacy_id in (*ids["alice_legacy_ids"], *ids["bob_legacy_ids"], *since):
        assert (run("show", legacy_id, "--json")[0] == 0) is (legacy_id != ids["codex_legacy_id"])

    # The log and what siftd.db had of the conversation are erased together. When it goes on, it is there again
    assert run("erase", late, "--quiet") == (0, "", "") and rows() == [row for row in left if row["id"] != late]
    more = {**said, "uuid": "u2", "message": {"role": "user", "content": "A new day"}}
    log.write_text(log.read_text() + json.dumps(more) + "\n")
    assert run("capture", "--path", str(log), "--force", "--quiet") == (0, "", "") and run(*ingest) == (0, "", "")
    assert {row["id"] for row in rows()} == {row["id"] for row in left}
    assert "A new day" in run("show", late, "--md")[1] and run("show", "01BOB000000000000000000001")[0] != 0

    old.write_bytes(as_it_was)
    assert run("db", "backup", str(tmp_path / "backup"), "--quiet")[0] == 0
    paths[:] = [
        f"{flag}={tmp_path / 'backup' / {'--annotations': 'annotations'}.get(flag, n)}" for flag, n in named.items()
    ]
    assert run(*ingest)[0] == 0
    refused("is in a backup")


@pytest.mark.parametrize("log", [None, "cut", "whole"])
def test_the_old_database_is_needed_for_words_that_were_said_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log: str | None
) -> None:
    """siftd 0.17 goes on after an import, and what is new in siftd.db is another prompt in the very words of one that
    was imported, or that the log has. The file can go only when each of the two is somewhere else, and not when the
    words are."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    named = {"--index": "index.db", "--vault": "vault", "--annotations": "tags", "--accounts": "accounts"}
    named |= {"--vectors": "v", "--legacy-db": "siftd.db"}
    paths, old = [f"{flag}={tmp_path / name}" for flag, name in named.items()], tmp_path / "siftd.db"

    def goes_on(minute: int) -> None:
        with contextlib.closing(sqlite3.connect(old)) as conn, conn:
            event = (
                f"e{minute}",
                "prompt",
                "its-id",
                f"claude_code::u{minute}",
                f"2026-06-07T10:0{minute}:00Z",
                minute,
            )
            conn.execute(
                "INSERT INTO events (id, kind, conversation_id, external_id, timestamp, sequence) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                event,
            )
            block = (f"b{minute}", f"e{minute}", 0, "text", json.dumps({"text": "Go on"}))
            conn.execute("INSERT INTO event_content VALUES (?, ?, ?, ?, ?)", block)

    def the_log_has(*minutes: int) -> None:
        said = {"type": "user", "sessionId": "twice", "message": {"role": "user", "content": "Go on"}}
        lines = ({**said, "uuid": f"u{at}", "timestamp": f"2026-06-07T10:0{at}:00Z"} for at in minutes)
        (tmp_path / "twice.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
        capture = ("capture", "--path", str(tmp_path / "twice.jsonl"), "--force", "--quiet")
        assert _siftd(*paths, *capture) == (0, "", "")

    def imports() -> tuple[int, int, int, dict[str, int]]:
        assert _siftd(*paths, "ingest", "--skip-capture", "--no-atlas", "--quiet") == (0, "", "")
        rc, out, _err = _siftd(*paths, "db", "import", "--json")
        done = json.loads(out)
        return rc, done["conversations"], done["fuller"], done["left"]

    with contextlib.closing(sqlite3.connect(old)) as conn, conn:
        conn.executescript((Path(__file__).parent / "fixtures" / "schemas" / "v16.sql").read_text())
        conn.execute("INSERT INTO harnesses (id, name, source) VALUES ('h', 'claude_code', 'anthropic')")
        conn.execute(
            "INSERT INTO conversations (id, external_id, harness_id, started_at) VALUES (?, ?, 'h', ?)",
            ("its-id", "claude_code::twice", "2026-06-07T10:01:00Z"),
        )
    goes_on(1)
    if log:
        the_log_has(1)
    assert imports() == (0, 0 if log else 1, 0, {})
    goes_on(2)
    if log:  # which went on too, and has the words as often as siftd.db
        the_log_has(*((2, 3) if log == "cut" else (1, 2)))
    if log == "whole":
        assert imports() == (0, 0, 0, {})
    elif log == "cut":
        assert imports() == (0, 0, 1, {}) and imports() == (0, 0, 0, {})
    else:
        assert imports() == (1, 0, 0, {"it says more there than in what was imported before": 1}) == imports()


def test_an_old_id_that_was_erased_does_not_come_out_of_the_old_database_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A conversation is erased, what was imported of it with it, and then it goes on. It is a new one from then on: the
    id it had in siftd.db is not found any more, whether that file is there or not, and the import has it right that
    nothing needs the file."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    named = {"--index": "index.db", "--vault": "vault", "--annotations": "tags", "--accounts": "accounts"}
    named |= {"--vectors": "v", "--legacy-db": "siftd.db"}
    paths, old, log = [f"{flag}={tmp_path / name}" for flag, name in named.items()], tmp_path / "siftd.db", "cleared"

    def says(line: str, prompt: str) -> None:
        said = {"type": "user", "sessionId": log, "uuid": line, "timestamp": "2026-06-05T14:00:00Z"}
        with (tmp_path / f"{log}.jsonl").open("a") as out:
            out.write(json.dumps({**said, "message": {"role": "user", "content": prompt}}) + "\n")
        capture = ("capture", "--path", str(tmp_path / f"{log}.jsonl"), "--force", "--quiet")
        for command in (capture, ("ingest", "--skip-capture", "--no-atlas", "--quiet")):
            assert _siftd(*paths, *command) == (0, "", "")

    def shown() -> bool:
        return _siftd(*paths, "show", "its-old-id")[0] == 0

    build_rich_v16_db(old)
    with contextlib.closing(sqlite3.connect(old)) as conn, conn:
        conn.execute(
            "INSERT INTO conversations (id, external_id, harness_id, started_at) VALUES (?, ?, 'h_cc', ?)",
            ("its-old-id", f"claude_code::{log}", "2026-06-05T14:00:00Z"),
        )
    says("u1", "Hello")
    assert shown() and json.loads(_siftd(*paths, "db", "import", "--json")[1])["names"] == 1 and shown()
    assert _siftd(*paths, "erase", "its-old-id", "--quiet") == (0, "", "") and not shown()
    says("u2", "It goes on")
    assert not shown() and json.loads(_siftd(*paths, "db", "import", "--json")[1])["left"] == {} and not shown()
    listed = json.loads(_siftd(*paths, "query", "-n", "0", "--set-aside", "--json")[1])["conversations"]
    assert session_id(session_ref("claude_code", log)) in {row["id"] for row in listed}
    old.unlink()
    says("u3", "And on")
    assert json.loads(_siftd(*paths, "query", "-n", "0", "--json")[1])["conversations"] and not shown()


def test_siftd_db_import_on_a_server_says_whose_it_could_not_take(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each conversation goes to whoever's it is. One of somebody no folder can be named after stays in siftd.db, and so
    does what is of an account that is damaged, until that is mended; each is counted once, by why."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    named = {"--index": "index.db", "--vault": "vault", "--annotations": "tags", "--accounts": "accounts"}
    named |= {"--vectors": "v", "--legacy-db": "siftd.db"}
    paths, accounts = [f"{flag}={tmp_path / name}" for flag, name in named.items()], tmp_path / "accounts"
    ids = build_rich_v16_db(tmp_path / "siftd.db")
    with contextlib.closing(sqlite3.connect(tmp_path / "siftd.db")) as conn, conn:
        nameless = ("x" * 300, ids["codex_legacy_id"])
        conn.execute("UPDATE conversation_owners SET user_id = ? WHERE conversation_id = ?", nameless)
    seed_topic_vault(account_dirs(accounts, "bob")[0], tmp_path / "logs")

    def imports(rc: int, conversations: int, left: dict[str, int]) -> None:
        for command in (("ingest", "--skip-capture", "--no-atlas"), ("db", "import")):
            code, out, _err = _siftd(*paths, "--json", *command)
        done = json.loads(out)
        assert (code, done["conversations"], done["left"]) == (rc, conversations, left)

    stays = {"no folder can have the name of their account": 1}
    mend = damage_account(accounts, "bob", "erasures")
    imports(1, 4, {**stays, "what is kept of bob cannot be read": 2})
    mend()
    imports(1, 2, stays)
    imports(1, 0, stays)
    assert {place.name for place in accounts.iterdir()} == {"alice", "bob"}
    sources = {name: Reader(account_dirs(accounts, name)[0]).sources(prefix="siftd.db/") for name in ("alice", "bob")}
    assert {name: len([*found]) for name, found in sources.items()} == {"alice": 4, "bob": 2}


def test_siftd_says_the_version_that_it_is_published_as(capsys: pytest.CaptureFixture[str]) -> None:
    """It stands in three files, and `siftd upgrade --check` holds what this one says against what PyPI has."""
    root = Path(__file__).parent.parent
    published = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    locked = {one["name"]: one.get("version") for one in tomllib.loads((root / "uv.lock").read_text())["package"]}
    assert cli_main(["--version"]) == 0
    assert capsys.readouterr().out.split()[1] == published == locked["siftd"]


@pytest.mark.parametrize("sign_in", [True, False])
def test_an_upgraded_server_knows_whose_its_conversations_are_before_it_ever_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sign_in: bool
) -> None:
    """Whoever upgrades it takes the old database in with the same two commands as on any machine, and `siftd serve`
    comes after that. Where nobody signs in, all is of one person, and there are no accounts."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("SIFTD_DEVICE", raising=False)
    named = {"--index": "index.db", "--vault": "vault", "--annotations": "tags", "--accounts": "accounts"}
    named |= {"--vectors": "v", "--legacy-db": "siftd.db"}
    paths, config = [f"{flag}={tmp_path / name}" for flag, name in named.items()], tmp_path / "config/siftd/config.toml"
    build_rich_v16_db(tmp_path / "siftd.db")
    config.parent.mkdir(parents=True)
    auth = '[serve.auth]\nstatic_token = "x"\nread_scopes = "everyone"\n' if sign_in else ""
    config.write_text(auth)
    assert _siftd(*paths, "ingest", "--skip-capture", "--no-atlas", "--quiet")[0] == 0
    if sign_in:
        code, _, err = _siftd(*paths, "db", "import")
        assert code != 0 and "needs a name that stays" in err and not (tmp_path / "vault").exists()
        config.write_text(f'{auth}[device]\nname = "hub"\n')
    assert _siftd(*paths, "db", "import", "--quiet")[0] == 0
    listed = json.loads(_siftd(*paths, "query", "-n", "0", "--json")[1])["conversations"]
    owners = {"alice", "bob"} if sign_in else {None}
    assert {row.get("owner") for row in listed} == owners
    accounts = tmp_path / "accounts"
    assert (set(list_accounts(accounts)[0]) or {None}) == owners and accounts.is_dir() is sign_in
    assert (tmp_path / "vault").exists() is not sign_in


_HOME = '[sync.remotes.home]\npath = "https://home.example"\n'
_WORK = '[sync.remotes.work]\npath = "https://work.example"\n'


@pytest.mark.parametrize(
    ("config", "said"),
    [
        ("", "no server is called 'home'"),
        (_WORK, "there is work"),
        ('[sync.remotes.home]\nhost = "box"\npath = "/data/siftd.db"\n', "no longer goes over SSH"),
        ('[sync.remotes.home]\npath = "/data/siftd.db"\n', "the address of a siftd server"),
        (_HOME + 'push = "everything"\n[sync.remotes.home.filters]\nworkspace = "x"\n', "has filters"),
        (_HOME + 'push = "siftd"\n', "nor a list, such as"),
        (_HOME + "push = []\n", "nor a list, such as"),
        (_HOME + 'push = "everything"\n' + _WORK + '[auth]\ntoken = "t"\n', "[sync.remotes.work.auth]"),
        ('[sync.remotes.home]\npath = "https://[::1"\n', "the address of a siftd server"),
    ],
)
@pytest.mark.parametrize("command", ["push", "pull"])
def test_a_server_that_is_not_set_up_whole_is_asked_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, config: str, said: str
) -> None:
    """Each says what to write, and no request goes out: least of all one server's token to another."""
    monkeypatch.setattr(httpx.Client, "send", lambda *_args, **_kwargs: pytest.fail("a request went out"))
    (tmp_path / "config.toml").write_text(config)
    rc, out, err = _siftd("db", command, "home", "--config", str(tmp_path / "config.toml"))
    assert (rc, out) == (1, "") and said in err


@pytest.mark.parametrize(
    "command",
    [("stats",), ("search", "x"), ("db", "push", "home"), ("serve",), ("auth", "status"), ("rebuild",), ("config",)],
)
@pytest.mark.parametrize(("named", "says"), [(True, b"[sync.remotes.home\n"), (False, b'name = "\xff"\n')])
def test_a_config_that_cannot_be_read_is_said_in_a_line(
    tmp_path: Path, command: tuple[str, ...], named: bool, says: bytes
) -> None:
    """And nothing is done with the default places instead, also where the command says all that is read first."""
    config = tmp_path / "config.toml" if named else config_file()
    config.parent.mkdir(exist_ok=True)
    config.write_bytes(says)
    rc, out, err = _siftd(*command, "--device=laptop", *([f"--config={config}"] if named else []))
    assert (rc, out) == (2, "") and err.startswith(f"error: {config} cannot be read: ") and err.count("\n") == 1
    assert not data_dir().exists()


def test_a_config_that_is_not_there_stops_every_command_but_the_one_that_makes_it(tmp_path: Path) -> None:
    """A name that is typed wrong sends nobody to the default places. Every command siftd has, by its own help, but
    for those that go by no config: they are about siftd's own installation."""
    config = tmp_path / "typo.toml"
    without = {"config", "install", "skill", "upgrade"}
    commands = [name for name in re.findall(r"^    (\w+)", _siftd()[1], flags=re.MULTILINE) if name not in without]
    assert {"peek", "serve", "mcp", "db", "auth", "rebuild", "tag"} <= {*commands}
    needs = {"auth": ["status"], "capture": ["--path", str(tmp_path)], "db": ["import"], "erase": ["one"]}
    needs |= {"export": ["one"], "search": ["x"], "show": ["one"], "tag": ["one", "keep"]}
    for command in [
        *([name, *needs.get(name, [])] for name in commands),
        ["config"],
        ["config", "get", "embed.backend"],
    ]:
        rc, out, err = _siftd(*command, f"--config={config}")
        assert (rc, out, err) == (2, "", f"error: there is no config at {config}, and --config says to go by it\n")
    assert not config.exists() and not data_dir().exists()
    assert _siftd("config", "set", "embed.backend", "off", f"--config={config}")[0] == 0
    assert _siftd("config", "get", "embed.backend", f"--config={config}")[1] == "off\n"


#: What of an archive has a place of its own: its flag, the table of the config with its ``path``, its default name.
_PLACES = {
    "index_path": ("--index", "index", "index.db"),
    "vault_dir": ("--vault", "vault", "vault"),
    "annotations_dir": ("--annotations", "annotations", "annotations"),
    "accounts_dir": ("--accounts", "accounts", "accounts"),
    "vectors_dir": ("--vectors", "vectors", "vectors"),
    "legacy_db": ("--legacy-db", "legacy", "siftd.db"),
}


@given(
    given_so=st.sets(st.sampled_from(sorted(_PLACES))),
    said_so=st.sets(st.sampled_from(sorted(_PLACES))),
    of_whoever=st.sets(st.sampled_from(sorted(_PLACES))),
    named=st.booleans(),
)
def test_a_place_is_the_given_one_or_the_one_config_s_or_the_default(
    given_so: set[str], said_so: set[str], of_whoever: set[str], named: bool
) -> None:
    """A config that is named is the only one: what it does not say, the config of whoever runs siftd does not say
    either."""
    with tempfile.TemporaryDirectory() as folder, pytest.MonkeyPatch.context() as env:
        root = Path(folder)
        for kind in ("DATA", "CONFIG"):
            env.setenv(f"XDG_{kind}_HOME", str(root / kind))
        configs = {root / "named.toml": said_so if named else set(), config_file(): of_whoever}
        for config, places in configs.items():
            config.parent.mkdir(parents=True, exist_ok=True)
            says = (f'[{_PLACES[place][1]}]\npath = "{root / config.stem / place}"\n' for place in sorted(places))
            config.write_text("".join(says))
        ctx = default_call_context(
            **{place: root / "given" / place for place in given_so}, config_path=root / "named.toml" if named else None
        )
        one = root / "named.toml" if named else config_file()
        assert {place: getattr(ctx, place) for place in _PLACES} == {
            place: root / "given" / place
            if place in given_so
            else (root / one.stem / place if place in configs[one] else data_dir() / _PLACES[place][2])
            for place in _PLACES
        }


@pytest.mark.serve
@pytest.mark.parametrize("says", ["all", "nothing"])
def test_a_named_config_is_the_only_one_that_any_command_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, says: str
) -> None:
    """Nobody can read the one of whoever runs siftd here, so whatever looks into it fails, or says so: a command, and
    the processes that `siftd serve` starts. What the named one does not say is in the default place."""
    launched: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda app, **_: None))
    monkeypatch.setattr("siftd.serve.app.create_app", lambda **how: launched.append(how))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    config_file().parent.mkdir(parents=True)
    config_file().write_text("nobody [can read this")
    there = tmp_path / "there" if says == "all" else data_dir()
    places = {place: there / name for place, (_flag, _table, name) in _PLACES.items()}
    tables = [f'[{table}]\npath = "{places[place]}"' for place, (_flag, table, _name) in _PLACES.items()]
    tables += ['[device]\nname = "from-the-named"', '[embed]\nbackend = "off"']
    tables += ['[sync.remotes.home]\npath = "https://siftd.invalid"\npush = "everything"']
    tables += ['[auth]\nissuer = "https://issuer.invalid"\nclient_id = "siftd"', "[serve]\nport = 9999"]
    named = tmp_path / "named.toml"
    named.write_text("\n".join(tables if says == "all" else ['[embed]\nbackend = "off"']))
    there.mkdir(parents=True)
    build_rich_v16_db(places["legacy_db"])
    log = tmp_path / "s-own.jsonl"
    said = {"type": "user", "sessionId": "s-own", "uuid": "u1", "timestamp": "2026-12-08T13:00:00Z"}
    log.write_text(json.dumps({**said, "message": {"role": "user", "content": "hello"}}) + "\n")
    own = session_id(session_ref("claude_code", "s-own"))

    def run(*command: str, rc: int = 0, but: str = "") -> str:
        done, out, err = _siftd(f"--config={named}", *command)
        assert done == rc and (but in err if but else err == ""), (command, err)
        other = (out + err).replace(str(named), "").replace(str(pricing_override_file()), "")  # is no config
        assert not re.search("toml|TOML|configuration", other), (command, out, err)
        return out

    run("capture", "--path", str(log), "--force", "--quiet")
    run("ingest", "--skip-capture", "--no-atlas", "--quiet")
    run("rebuild", "--no-atlas", "--quiet")
    run("tag", own, "keep", "--quiet")
    assert "keep" in run("show", own, "--json")
    for command in (("query",), ("search", "hello"), ("stats",), ("doctor",), ("export", own), ("config",)):
        run(*command, "--json")
    run("db", "import", "--quiet")
    run("db", "backup", str(tmp_path / "backup"), "--quiet")
    if says == "all":
        run("db", "push", "home", rc=1, but="cannot reach home")
        run("auth", "status", rc=1, but="issuer.invalid")
    run("serve", "--no-auth", but="listening on")
    (server,) = launched
    assert {place: server[place] for place in _PLACES} == places

    async def updates() -> bool:
        async with server["refresher"].running(None):
            return await server["refresher"].updated()

    assert anyio.run(updates)
    run("erase", own, "--quiet")
    assert not {row["id"] for row in json.loads(run("query", "--set-aside", "--json"))["conversations"]} & {own}
    assert all(path.exists() for place, path in places.items() if place not in ("vectors_dir", "accounts_dir"))
    if says == "all":
        assert not data_dir().exists()
        assert [log.stem for log in places["annotations_dir"].iterdir()] == ["from-the-named"]


_NEEDS = {  # the commands that a value stops
    "device.name": (("query",), ("doctor",), ("ingest",), ("db", "push", "x"), ("mcp",), ("serve",)),
    "serve.port": (("serve",),),
}


@pytest.mark.parametrize(
    ("key", "bad", "good"),
    [
        *(("device.name", bad, "homelab") for bad in ("---", "_._", "日本", ["a"])),
        *(("serve.port", bad, 8485) for bad in ("eighty", -1, 65536, 80.5, {"a": 1})),
    ],
)
def test_a_value_that_cannot_be_used_is_refused_where_it_is_set_and_said_where_it_stands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, bad: Any, good: Any
) -> None:
    """And `siftd config`, which mends it, works with it."""
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda *_, **__: pytest.fail("it started")))
    monkeypatch.setattr("siftd.cli.run_mcp_stdio", lambda **_: pytest.fail("it started"))
    where = [f"--{of}={tmp_path / of}" for of in ("config", "index", "vault", "annotations", "legacy-db")]
    file, typed = tmp_path / "config", bad if isinstance(bad, str) else tomlkit.item(bad).as_string()

    def refused(*command: str) -> None:
        rc, out, err = _siftd(*where, *command)
        assert (rc, out, err.count("\n")) == (2, "", 1) and re.match("error: .*is no (device name|port),", err)

    refused("config", "set", key, "--", typed)
    assert not file.exists()
    table, name = key.split(".")
    file.write_text(stood := tomlkit.dumps({table: {name: bad}}))
    for command in _NEEDS[key]:
        refused(*command)
    refused("config", "set", key, "--", typed)
    assert file.read_text() == stood
    for rest in ((), ("get", key), ("set", key, str(good))):
        assert _siftd(where[0], "config", *rest)[0] == 0
    assert tomlkit.parse(file.read_text()).unwrap() == {table: {name: good}}
    if key == "device.name" and isinstance(bad, str):
        assert _siftd(*where, "ingest", "--skip-capture", "--quiet")[0] == 0
        refused(f"--device={bad}", "query")
        monkeypatch.setenv("SIFTD_DEVICE", bad)
        refused("query")


_NAMED = st.text(string.ascii_letters + "日 .-_", min_size=1, max_size=8)
_LISTED = st.lists(_NAMED, min_size=1, max_size=3)
_WORDED = st.text(string.printable.replace("\r", "") + "日", max_size=12)
#: For each kind of value that a key takes, some that are one, and some that are none, as config.toml has them.
_OF_KIND: dict[str, tuple[st.SearchStrategy[Any], st.SearchStrategy[Any]]] = {
    "text": (_WORDED, st.just(5)),
    "a path": (_WORDED, st.just(["a"])),
    "an address, https://...": (
        st.sampled_from(["https://siftd.example.com", "http://box:8484/siftd"]),
        st.sampled_from(["box", "ssh://box", "/srv/siftd.db", "https://", ""]),
    ),
    "a name": (st.sampled_from(["homelab", "Ada's laptop", 7]), st.sampled_from(["---", "日本", ["a"], ""])),
    "a port": (st.integers(0, 65535), st.sampled_from([-1, 65536, "eighty", 80.5, True, [80]])),
    "a whole number": (st.integers(1, 9999), st.sampled_from([0, -1, "many", 1.5, True, [5]])),
    "true or false": (st.booleans() | st.sampled_from(["yes", "No", "0"]), st.sampled_from(["maybe", "", 5, [True]])),
    "minutes, or 0": (st.integers(0, 90) | st.just(0.5), st.sampled_from([-1, "5 minutes", True, [5]])),
    "a list of names": (_LISTED, st.sampled_from(["siftd.lan", 5, [5], [""], {"a": 1}])),
    "a list of folders": (_LISTED.map(lambda names: [f"/{name}" for name in names]), st.sampled_from(["~/logs", [5]])),
    'a list of names, or "everyone"': (_LISTED | st.just("everyone"), st.sampled_from(["everything", [], [5], True])),
    'a list of names, or "everything"': (_LISTED | st.just("everything"), st.sampled_from(["siftd", [], [""], True])),
}


@st.composite
def _a_setting(draw: st.DrawFn) -> tuple[str, Any, Any]:
    """A key of siftd's, with names of somebody's own in it, a value for it, and one that is none."""
    entry = draw(st.sampled_from(KEYS))
    own = st.sampled_from([harness.name for harness in HARNESSES]) if entry.name.startswith("adapters.") else _NAMED
    key = dotted([draw(own) if part == "NAME" else part for part in entry.name.split(".")])
    good, bad = _OF_KIND[entry.kind.says]
    return key, draw(good), draw(bad)


@settings(max_examples=150, deadline=None)
@given(setting=_a_setting(), slip=st.integers(0, 60))
def test_config_writes_what_siftd_reads_and_nothing_else(setting: tuple[str, Any, Any], slip: int) -> None:
    """Every key in the table takes what is said of it and gives it back. A value of another kind, and a key with a
    letter left out, change nothing, and are said by their names, in a file that somebody else wrote too."""
    key, good, bad = setting

    def typed(value: Any) -> str:
        return value if isinstance(value, str) else tomlkit.item(value).as_string()

    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "config.toml"

        def config(*argv: str) -> tuple[int, str, str]:
            return _siftd(f"--config={file}", "config", *argv)

        assert config("set", key, "--", typed(good))[0] == 0
        stood, said = file.read_text(), tomllib.loads(file.read_text())
        assert unknown_keys(said) == misread(said) == {}
        assert json.loads(config("get", key, "--json")[1]) == {"key": key, "found": True, "value": good}
        assert config("get", key)[1] == f"{good if isinstance(good, str) else json.dumps(good, ensure_ascii=False)}\n"

        text = isinstance(good, str) and not isinstance(bad, str)  # what is typed for a text is one, whatever it says
        if not text:
            rc, out, err = config("set", key, "--", typed(bad))
            assert (rc, out) == (2, "") and err.startswith(f"error: {key}: ")
        table = functools.reduce(lambda under, part: under[part], (parts := parts_of(key))[:-1], said)
        table[parts[-1]] = bad
        assert list(misread(said)) == ([] if parts[0] == "adapters" else [key])

        short = parts[-1][: (cut := slip % len(parts[-1]))] + parts[-1][cut + 1 :]
        if (wrong := dotted([*parts[:-1], short])) != key and short and key_for(wrong) is None:
            rc, out, err = config("set", wrong, "--", typed(good))
            assert (rc, out) == (2, "") and err.startswith(f"error: {wrong}: there is no such key")
            del table[parts[-1]]
            table[short] = good
            assert list(unknown_keys(said)) == ([] if parts[0] == "adapters" else [wrong])
        assert file.read_text() == stood


@pytest.mark.parametrize(
    ("typed", "named"),
    [("serve.prot", "serve.port"), ("sync.remotes.lab.psuh", "sync.remotes.lab.push"), ("auth.tokn", "auth.token")],
)
def test_a_key_that_is_none_is_told_the_nearest(typed: str, named: str) -> None:
    assert _siftd("config", "set", typed, "1")[2].startswith(
        f"error: {typed}: there is no such key, but there is `{named}`."
    )


@pytest.mark.parametrize("key", ["serve", "serve.port.x", "", "serve..port", "serve port", "a = 1\nb", "nobody.s"])
def test_what_is_no_key_is_refused_and_nothing_is_written(key: str) -> None:
    assert _siftd("config", "set", key, "1")[0] == 2 and not config_file().exists()


#: Every key that siftd 0.17.1 read.
_KEYS_0_17 = """
db.path query.limit query.chars query.tool_chars ui.theme ui.ascii embed.backend embed.model embed.auto_index
embed.api_key embed.model_path embed.dimensions embed.base_url embed.query_prefix embed.document_prefix
embed.db_path ingestion.filter_binary search.log serve.delegate serve.url serve.timeout serve.db serve.host serve.hosts
serve.port serve.ui_dir serve.request_max_body_size serve.rate_limit_per_minute serve.allow_live_endpoints
serve.trusted_proxies serve.auth.static_token serve.auth.identity serve.auth.issuer serve.auth.audience
serve.auth.identity_claim serve.auth.jwks_url serve.auth.introspection_url serve.auth.client_id
serve.auth.client_secret serve.auth.scope_claims serve.auth.required_scopes serve.auth.write_scopes
serve.auth.annotate_scopes serve.auth.read_all_scopes serve.auth.browser_client_id serve.auth.browser_scopes auth.token
auth.issuer auth.client_id auth.scope auth.device_authorization_endpoint auth.token_endpoint adapters.aider.locations
adapters.aider.enabled sync.connect_timeout_s sync.command_timeout_s sync.ssh.options sync.ssh.connect_timeout_s
sync.ssh.command_timeout_s sync.http.connect_timeout_s sync.http.command_timeout_s sync.remotes.lab.host
sync.remotes.lab.path sync.remotes.lab.last_push sync.remotes.lab.last_pull sync.remotes.lab.last_sent
sync.remotes.lab.last_push_filters sync.remotes.lab.last_pull_filters sync.remotes.lab.last_sent_filters
sync.remotes.lab.connect_timeout_s sync.remotes.lab.command_timeout_s sync.remotes.lab.ssh.options
sync.remotes.lab.ssh.connect_timeout_s sync.remotes.lab.ssh.command_timeout_s
sync.remotes.lab.http.connect_timeout_s sync.remotes.lab.http.command_timeout_s sync.strategy
sync.remotes.lab.strategy sync.remotes.lab.filters.workspace sync.remotes.lab.filters.tag
sync.remotes.lab.filters.no_tag sync.remotes.lab.filters.owner update.check tag_prefixes.research
""".split()


def test_a_key_of_the_old_release_is_read_or_said_what_took_its_place(tmp_path: Path) -> None:
    """And stops nothing: a timer that ran with it goes on."""
    said: dict[str, Any] = {}
    for key in _KEYS_0_17:
        table, last = said, key.split(".")
        for part in last[:-1]:
            table = table.setdefault(part, {})
        table[last[-1]] = "x"
    gone = unknown_keys(said)
    assert {*gone} == {key for key in _KEYS_0_17 if key_for(key) is None} and len(gone) > 40
    assert not any("no such key" in note for note in gone.values())
    for key in gone:
        assert "it was a key of siftd 0.17" in _siftd("config", "set", key, "1")[2]

    config_file().parent.mkdir(parents=True, exist_ok=True)
    config_file().write_text(
        '[query]\nlimit = 5\n[serve]\nprot = 1\nport = "eighty"\n[ui]\nascii = true\n'
        '[adapters.mine]\nlocations = ["~/mine"]\n[adapters.other]\nenabled = true\n'
    )
    rc, out, _ = _siftd("ingest", "--no-atlas", "--json")
    (line,) = json.loads(out)["remainder"]
    assert (rc, line["kind"], line["count"]) == (0, "config-keys", 5)
    unknown = ["query.limit", "serve.prot", "ui.ascii", "adapters.mine", "adapters.other"]
    assert f"{config_file()} sets 5 keys that siftd does not have: {', '.join(unknown)}. " in line["note"]
    assert _siftd("ingest", "--no-atlas", "-q") == (0, "", "")
    told = json.loads(_siftd("doctor", "--json")[1])
    assert [entry["key"] for entry in told["unknown_keys"]["keys"]] == unknown
    (wrong,) = told["findings"]  # and none of the keys: they are no fault
    assert wrong["kind"] == "config-value" and wrong["note"].startswith(
        f"serve.port in {config_file()}: 'eighty' is no"
    )
    assert "- `query.limit`: `siftd query -n N` says how many\n" in _siftd("doctor")[1]


def test_the_readme_sets_nothing_that_siftd_does_not_read() -> None:
    readme = (Path(__file__).parents[1] / "README.md").read_text()
    blocks = re.findall(r"^```toml\n(.*?)^```", readme, flags=re.MULTILINE | re.DOTALL)
    (prices,) = (block for block in blocks if tomllib.loads(block).keys() == {"price"})
    assert len(blocks) >= 5
    for block in blocks:
        assert block == prices or unknown_keys(said := tomllib.loads(block)) == misread(said) == {}, block
    (own := pricing_override_file()).parent.mkdir(parents=True, exist_ok=True)
    own.write_text(prices)
    (price,) = tomllib.loads(prices)["price"]
    assert any(entry._asdict().items() >= price.items() for entry in load_pricing_reference())


def test_a_secret_is_shown_only_to_whoever_asks_for_it_by_its_whole_key() -> None:
    assert _siftd("config", "set", "sync.remotes.lab.auth.token", "hush")[1] == (
        f"Set sync.remotes.lab.auth.token = (set) in {config_file()}.\n"
    )
    assert _siftd("config", "get", "sync.remotes.lab.auth.token")[1] == "hush\n"
    shown = "sync.remotes.lab.auth.token = (set)\n"
    assert _siftd("config", "get", "sync.remotes.lab.auth")[1] == _siftd("config")[1] == shown
    assert "hush" not in _siftd("config", "--json")[1] and _siftd("config", "path")[1] == f"{config_file()}\n"


@pytest.mark.parametrize(
    ("key", "answer"), [("serve.port", "8484\n"), ("serve.host", "127.0.0.1\n"), ("embed.model", ""), ("nobody.s", "")]
)
def test_a_key_that_is_not_set_answers_with_what_siftd_goes_by(key: str, answer: str) -> None:
    rc, out, err = _siftd("config", "get", key)
    assert (rc, out, bool(err)) == (0 if answer else 1, answer, not answer)
    assert _siftd("config", "get", "db.path")[1] == f"{data_dir() / 'siftd.db'}\n"


@pytest.mark.parametrize(
    ("config", "shown"),
    [
        (_HOME, "from-env"),
        (_HOME + '[auth]\ntoken = "shared"\n', "from-env"),
        (_HOME + '[sync.remotes.home.auth]\ntoken = "own"\n[auth]\ntoken = "shared"\n', "own"),
        (_HOME + '[sync.remotes.home.auth]\ntoken = "env:HOME_TOKEN"\n', "from-home-env"),
        (_HOME + '[sync.remotes.home.auth]\ntoken_command = "echo made"\n', "made"),
        (_HOME + '[sync.remotes.home.auth]\ntoken = "file:/nowhere"\n', None),
        (_HOME + '[sync.remotes.home.auth]\nissuer = "https://idp.example"\nclient_id = "siftd"\n', None),
        (_HOME + "[sync.remotes.home.auth]\ntoken_command = 'exit 3'\n", None),
    ],
)
def test_a_server_is_shown_its_own_token_and_no_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: str, shown: str | None
) -> None:
    monkeypatch.setenv("SIFTD_SERVE_TOKEN", "from-env")
    monkeypatch.setenv("HOME_TOKEN", "from-home-env")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    (tmp_path / "config.toml").write_text(config)
    seen: list[str | None] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization"))
        return httpx.Response(401, json={"detail": "who are you"})

    remote = Remote.configured("home", tmp_path / "config.toml")
    with HttpSide(remote, client=httpx.Client(transport=httpx.MockTransport(server))) as side:
        with pytest.raises(RemoteError, match="wants a sign-in") as refused:
            side.devices()
    assert seen == [f"Bearer {shown}" if shown else None]
    if "issuer" in config:
        assert "run `siftd auth login home`" in str(refused.value)
    assert not any(token in str(refused.value) for token in ("from-env", "own", "made"))


def _side(remote: Remote, server: Callable[[httpx.Request], httpx.Response]) -> HttpSide:
    return HttpSide(remote, client=httpx.Client(transport=httpx.MockTransport(server)))


def test_two_servers_of_one_issuer_are_shown_each_its_own_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A token is for one client. ``[auth]`` keeps the place where 0.17 stored its sign-in."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("SIFTD_SERVE_TOKEN", raising=False)
    issuer = 'issuer = "https://idp.example"\nclient_id = '
    config = tmp_path / "config.toml"
    config.write_text(f'{_HOME}{_WORK}[sync.remotes.work.auth]\n{issuer}"work"\n[auth]\n{issuer}"home"\n')
    home, work = (Remote.configured(name, config) for name in ("home", "work"))
    assert credential_file(home.issuer.key) == credential_file("https://idp.example")
    seen: dict[str, str | None] = {}
    for remote in (home, work):
        path = credential_file(remote.issuer.key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"issuer": "https://idp.example", "access_token": f"for-{remote.name}"}))
    for remote in (home, work):

        def server(request: httpx.Request) -> httpx.Response:
            seen[request.url.host] = request.headers.get("authorization")
            return httpx.Response(200, json={"device": "x", "devices": []})

        _side(remote, server).devices()
    assert seen == {"home.example": "Bearer for-home", "work.example": "Bearer for-work"}


@pytest.mark.parametrize("token", ["SECRET\nx", "SECRET x", "SE\u2028CRET", "S\u00c9CRET"])
def test_a_token_that_is_none_is_neither_sent_nor_shown(tmp_path: Path, token: str) -> None:
    remote = Remote("home", "https://home.example", "everything", {"token": token}, "[sync.remotes.home.auth]")
    seen: list[str | None] = []

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization"))
        return httpx.Response(401, json={"detail": "who are you"})

    with pytest.raises(RemoteError, match="the token has") as refused:
        _side(remote, server).devices()
    assert seen == [None] and "CRET" not in str(refused.value)


def test_a_server_that_is_starting_again_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr(time, "sleep", waits.append)
    remote = Remote("home", "https://home.example", "everything", {"token": "t"}, "[sync.remotes.home.auth]")
    answers: list[Any] = [httpx.ConnectError("refused"), 502, 200]

    def server(request: httpx.Request) -> httpx.Response:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, json={"device": "x", "devices": ["laptop"]} if answer == 200 else None)

    assert _side(remote, server).devices() == ["laptop"] and len(waits) == 2
    answers[:] = [httpx.ConnectError("Bearer t")] * 3
    with pytest.raises(RemoteError) as gone:
        _side(remote, server).devices()
    assert str(gone.value) == "cannot reach home: ConnectError"
    answers[:] = [503, 503, 503]
    with pytest.raises(RemoteError, match="HTTP 503"):
        _side(remote, server).devices()
    with pytest.raises(RemoteError, match="not a siftd server"):  # the page of a hotel's wifi
        _side(remote, lambda _request: httpx.Response(200, html="<html>")).devices()


_ONE = Tail("sources/claude_code/a.jsonl", Held.of(b""), b"{}\n", ("0" * 64,))


@pytest.mark.parametrize(
    ("ask", "at_most"),
    [
        (lambda side: side.check(), MAX_WORDS),
        (lambda side: side.devices(), MAX_WORDS),
        (lambda side: side.held("laptop"), MAX_HELD),
        (lambda side: list(side.parcels("laptop", {})), MAX_PARCEL),
        (lambda side: list(side.parcels("laptop", {_ONE.log: Held(1, "1" * 64)})), MAX_PARCEL),
        (lambda side: list(side.chunks(["0" * 64])), MAX_PACKED),
        (lambda side: side.stage([("0" * 64, b"")]), MAX_WORDS),
        (lambda side: side.receive("laptop", Parcel((_ONE,))), MAX_PARCEL),
    ],
    ids=["status", "devices", "held", "a parcel", "a log of tags", "a chunk", "staged", "received"],
)
@pytest.mark.parametrize("status", [200, 404])
def test_no_server_is_read_further_than_siftd_answers(
    monkeypatch: pytest.MonkeyPatch, ask: Callable[[HttpSide], object], at_most: int, status: int
) -> None:
    """Of an answer that goes on for ever, no more than an honest one may hold is read, and a refusal says so. Neither
    is one unpacked without an end."""
    held = held_to_json(dict.fromkeys((ANNOTATIONS, _ONE.log), Held(1, "1" * 64)))
    read, packing = [0], ""

    def on_and_on() -> Iterator[bytes]:
        for _ in range(2 * at_most >> 20 or 1):
            read[0] += 1 << 20
            yield bytes(1 << 20)

    def server(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/devices/laptop") and at_most != MAX_HELD:
            return httpx.Response(200, json=held)
        read[0] = 0
        if packing == "gzip":
            return httpx.Response(status, headers={"content-encoding": packing}, content=gzip.compress(bytes(1 << 26)))
        return httpx.Response(status, headers={"content-encoding": packing} if packing else {}, content=on_and_on())

    side = _side(Remote("home", "https://home.example", "everything", {}, "[auth]"), server)
    with pytest.raises((RemoteError, TooLarge), match=f"more than {in_bytes(at_most)}"):
        ask(side)
    assert at_most < read[0] <= at_most + (2 << 20)
    packing = "br"
    with pytest.raises(RemoteError, match="packed as 'br'"):
        ask(side)
    if at_most < 1 << 26:
        packing = "gzip"
        with pytest.raises(RemoteError, match="more than"):
            ask(side)


@settings(max_examples=60, deadline=None)
@given(
    there=st.permutations(range(12)),
    of_them=st.integers(0, 12),
    twice=st.integers(0, 12),
    here=st.integers(0, 12),
    others=st.integers(0, 3),
    fits=st.integers(1, 900),
    to_compare=st.booleans(),
)
def test_a_log_about_every_session_comes_in_pieces_whatever_is_here_of_it(
    there: list[int], of_them: int, twice: int, here: int, others: int, fits: int, to_compare: bool
) -> None:
    """All that this machine lacks, though it has other lines of it, or the first ones; also where it takes in none, to
    see what it has to push. No piece is larger than a parcel, or than one line, and none comes twice."""
    at = "2026-12-22T10:00:00Z"
    lines = [AnnotationEvent("session:x/a", f"t{n:02}", "present", at, "me").to_json_line() for n in range(20)]
    with tempfile.TemporaryDirectory(prefix="siftd_pieces_") as tmp:
        hub, ours = (Store(Path(tmp, name, "vault"), Path(tmp, name, "tags"), name) for name in ("hub", "laptop"))
        said = [lines[n] for n in (*there[:of_them], *there[: min(twice, of_them)])]
        mine = [*lines[12 : 12 + others], *said[:here]]
        for store, held in ((hub, said), (ours, mine)):
            store.annotations.mkdir(parents=True)
            (store.annotations / "hub.jsonl").write_bytes(b"".join(held))
        desk = SyncDesk(
            vault_dir=hub.vault, annotations_dir=hub.annotations, accounts_dir=Path(tmp, "none"), device="hub"
        )
        pieces: list[bytes] = []

        def server(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                told = desk.devices(None) if request.url.path.endswith("/devices") else desk.held(None, "hub")
                return httpx.Response(200, json=told)
            answer = desk.lacking(None, "hub", json.loads(request.content))
            pieces.append("".join(tail["data"] for tail in answer["tails"]).encode())
            return httpx.Response(200, json=answer)

        side = _side(Remote("home", "https://home.example", "everything", {}, "[auth]"), server)
        with patch("siftd.capture.exchange.PARCEL_LOG_BYTES", fits):
            if to_compare:
                tails = [tail for parcel in side.parcels("hub", {}) for tail in parcel.tails]
                assert {line for tail in tails for line in tail.data.splitlines(keepends=True)} == {*said}
            else:
                pull(ours, side)
                assert {*ours.said("hub", ANNOTATIONS)} == {*said, *mine}
            assert b"".join(pieces) in b"".join(said) and pieces.count(b"") <= 1
            assert all(len(piece) <= fits or piece.count(b"\n") == 1 for piece in pieces)
            asked = len(pieces)
            assert to_compare or pull(ours, side).logs == frozenset()
            assert others or to_compare or len(pieces) == asked


def test_what_is_held_of_a_hundred_thousand_conversations_is_read_and_brackets_are_not() -> None:
    """Each ``[],`` takes thirty times as much in memory as on its way. What siftd says is text, nearly all of it."""
    beside = ("", "/facts.json", "/side/meta")
    logs = [f"sources/claude_code/{n:036}{part}.jsonl" for n in range(100_000) for part in beside]
    said = held_to_json(dict.fromkeys(logs, Held(1_234_567, "0" * 64)))
    held = json.dumps(said, separators=(",", ":")).encode()
    remote = Remote("home", "https://home.example", "everything", {}, "[auth]")
    assert len(_side(remote, lambda _request: httpx.Response(200, content=held)).held("laptop")) == len(logs)
    dense = (b"[" + many * ((1 << 21) // len(many)) + b"0]" for many in (b"[],", b'"ab",', b'{"":0},', b'"', b"["))
    for body in (*dense, b"[" * 50_000):
        tracemalloc.start()
        try:
            with pytest.raises(ExchangeError, match="not in the form"):
                _side(remote, lambda _request, body=body: httpx.Response(200, content=body)).held("laptop")
            assert tracemalloc.get_traced_memory()[1] < 3 * len(body) + (1 << 22)
        finally:
            tracemalloc.stop()


def test_chunks_that_do_not_fit_in_memory_together_come_one_after_the_other(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("siftd.surface.remote.TARGET", 1 << 14)

    def server(request: httpx.Request) -> httpx.Response:
        size = 1 << (20 if request.url.path.endswith("0") else 10)
        return httpx.Response(200, content=(bytes(1 << 10) for _ in range(size >> 10)))

    side = _side(Remote("home", "https://home.example", "everything", {}, "[auth]"), server)
    names = [f"{n:064}" for n in range(300)]
    tracemalloc.start()
    try:
        sizes = [len(packed) for _, packed in side.chunks(names)]
        assert tracemalloc.get_traced_memory()[1] < 8 << 20
    finally:
        tracemalloc.stop()
    assert sizes == [1 << (20 if name.endswith("0") else 10) for name in names]


def test_a_server_neither_asks_for_nor_answers_what_it_was_not(tmp_path: Path) -> None:
    """It gets the text that it was offered, each piece once, whatever names it knows; and says of a log only what it
    was asked about it."""
    said: dict[str, Any] = {}
    there = held_to_json({_ONE.log: Held(1, "1" * 64)})
    side = _side(
        Remote("home", "https://home.example", "everything", {}, "[auth]"),
        lambda request: httpx.Response(200, json=said if request.method == "POST" else there),
    )
    for lacking in (["1" * 64], ["0" * 64] * 2, "0", 1, [{}]):
        said["lacking"] = lacking
        with pytest.raises(RemoteError, match="was not offered"):
            side.receive("laptop", Parcel((_ONE,)))
    said["lacking"] = ["0" * 64]
    assert side.receive("laptop", Parcel((_ONE,))) == ("0" * 64,)
    for log, asked in ((_ONE.log, True), (ANNOTATIONS, False)):
        said |= parcel_to_json(Parcel((replace(_ONE, log=log),)))
        with contextlib.nullcontext() if asked else pytest.raises(RemoteError, match="was not asked for"):
            assert [tail.log for parcel in side.parcels("laptop", {}) for tail in parcel.tails] == [_ONE.log]


def test_what_the_index_knows_of_a_log_goes_stale_and_never_speaks_for_a_copy(tmp_path: Path) -> None:
    """What decides whether a log is sent: only what the index read of this very copy, as it is now."""
    vault_dir, index = tmp_path / "vault", tmp_path / "index.db"

    def capture(device: str, sid: str, folder: str, *texts: str) -> None:
        log = tmp_path / device / f"{sid}.jsonl"
        log.parent.mkdir(exist_ok=True)
        said = {"type": "user", "sessionId": sid, "cwd": folder, "gitBranch": "main"}
        log.write_text(
            "".join(
                json.dumps({**said, "uuid": f"u{n}", "timestamp": f"2026-12-08T13:00:0{n}Z", "message": {"content": t}})
                + "\n"
                for n, t in enumerate(texts)
            )
        )
        capture_vault.capture_source(Vault(vault_dir, device), HARNESSES[0], log, force=True)

    def known() -> dict[str, tuple[tuple[str | None, ...], bool]]:
        logs, conversations, _ = idx_query.captured_logs(index, vault_dir, tmp_path / "tags", "laptop")
        assert {one.place.project for one in conversations.values()} >= {"api"}
        places = {log.source: [p.project if p.by != "elsewhere" else None for p in log.places] for log in logs}
        return {log.source: (tuple(places[log.source]), log.current) for log in logs}

    assert HARNESSES[0].name == "claude_code"
    capture("laptop", "Capital", "/code/api", "one")
    capture("laptop", "both", "/code/diary", "one")
    capture("bench", "both", "/code/api", "one", "two", "three")  # says more, so the index lists this one
    idx_rebuild.rebuild_index(index_path=index, vault_dir=vault_dir, build_atlas=False)
    assert known() == {"claude_code/Capital": (("api",), True), "claude_code/both": ((None,), True)}
    capture("laptop", "Capital", "/code/api", "one", "two")
    capture("laptop", "new", "/code/api", "one")
    assert known()["claude_code/Capital"] == (("api",), False) and known()["claude_code/new"] == ((), False)
    idx_update.update_index(index_path=index, vault_dir=vault_dir, build_atlas=False)
    assert known()["claude_code/Capital"] == known()["claude_code/new"] == (("api",), True)


@st.composite
def _started(draw: st.DrawFn) -> tuple[list[dict[str, str]], str | None]:
    """Harnesses started one from another's shell: the environments from a command of the last up to the first shell,
    and the conversation that command is in, None when the last harness names none.

    A harness gives its variables to what it starts, over what its own process was started with. One that says the
    same each time is not started inside itself, which its variables cannot show.
    """
    environ: dict[str, str] = {"PATH": "/bin"}
    chain, ref = [environ], None
    for n, runner in enumerate(draw(st.lists(st.sampled_from(RUNNERS), min_size=1, max_size=4))):
        again = any(name in environ for name in runner.variables)
        named = runner.names_it is not None and (again or draw(st.booleans()))
        assume(named or not again or runner.harness == "opencode")  # which says its process id
        sid = f"{n:08d}-0000-4000-8000-000000000000"
        said = {name: sid if "ID" in name else "1" for name in runner.marks}
        if named and runner.names_it:
            said[runner.names_it] = f"/logs/2026-12-23T00-00-00-000Z_{sid}.jsonl" if runner.by_log else sid
        environ, ref = environ | said, f"session:{runner.harness}/{sid}" if named else None
        chain += [environ] * draw(st.integers(1, 3))
    return chain[::-1], ref


@given(case=_started())
def test_the_current_conversation_is_the_inner_harness_s_or_nobody_s(
    case: tuple[list[dict[str, str]], str | None],
) -> None:
    """However few of the processes that started a command are seen, it is said to be in its own conversation or in
    none that can be told, never in another. Its own is told when all of them are seen, and from its environment alone
    when one harness is all there is in it."""
    chain, ref = case
    alone = sum(any(name in chain[0] for name in runner.variables) for runner in RUNNERS) == 1
    for seen in range(1, len(chain) + 1):
        try:
            assert current_session(chain[:seen]) == ref
        except ValueError:
            assert seen < len(chain) and not alone
        except LookupError:
            assert ref is None


def test_tag_current_from_a_shell_inside_a_harness(tmp_path: Path) -> None:
    """``siftd tag --current`` as a process of its own, which sees the processes that started it: the tag is there
    before siftd has seen anything of the conversation, on the conversation once it is indexed, and it says on which."""
    sid, outer = "s-current", {"CODEX_SESSION_ID": "c-outer", "CODEX_THREAD_ID": "c-outer"}
    paths = {"--index": "index.db", "--vault": "vault", "--annotations": "tags", "--accounts": "accounts"}
    data = [f"{flag}={tmp_path / name}" for flag, name in (paths | {"--legacy-db": "old.db"}).items()]
    clean = {name: value for name, value in os.environ.items() if not any(name in r.variables for r in RUNNERS)}
    inner = {"CLAUDE_CODE_SESSION_ID": sid, "CLAUDECODE": "1"}

    def tag(*argv: str, said: dict[str, str], inside: dict[str, str] | None = None) -> tuple[int, str, str]:
        """In a shell with ``said`` in its environment, started from one with ``inside``."""
        command = [
            sys.executable,
            "-c",
            "import sys; from siftd.cli import main; sys.exit(main())",
            "tag",
            *argv,
            *data,
        ]
        given = [f"{name}={value}" for name, value in said.items()]
        # The shell stays, as the harness's process does, for as long as its command runs.
        shell = ["/bin/sh", "-c", '"$@"; exit $?', "sh", "env", *given, *command]
        ran = subprocess.run(shell, env=clean | (inside or {}), capture_output=True, text=True, timeout=60)
        return ran.returncode, ran.stdout, ran.stderr

    code, out, _ = tag("--current", "review", "--json", said=inner)
    answer = json.loads(out)
    assert code == 0 and answer["conversation"] == f"session:claude_code/{sid}" and not answer["indexed"]
    assert [left["kind"] for left in answer["remainder"]] == ["not-indexed"]
    (off := tmp_path / "config.toml").write_text("[adapters.claude_code]\nenabled = false\n")
    code, out, _ = tag("--current", "review", "--json", f"--config={off}", said=inner)
    (left,) = json.loads(out)["remainder"]
    assert code == 0 and f"adapters.claude_code.enabled is false in {off}" in left["note"], "no ingest will find it"

    code, out, err = tag("--current", "nested", "--json", said=inner, inside=outer)
    if sys.platform == "linux":
        assert code == 0 and json.loads(out)["conversation"] == f"session:claude_code/{sid}"
    else:
        assert code == 2 and f"claude_code/{sid}" in err and "codex_cli/c-outer" in err

    log = tmp_path / f"{sid}.jsonl"
    asked = {"type": "user", "uuid": "u1", "sessionId": sid, "timestamp": "2026-12-08T13:00:01Z"}
    log.write_text(json.dumps(asked | {"message": {"role": "user", "content": "hello"}}) + "\n")
    assert _siftd("capture", "--path", str(log), "--force", "--quiet", *data) == (0, "", "")
    assert _siftd("ingest", "--skip-capture", "--no-atlas", "--quiet", *data) == (0, "", "")

    def tags() -> list[str]:
        return json.loads(_siftd("show", f"session:claude_code/{sid}", "--json", *data)[1])["conversation"]["tags"]

    assert "review" in tags()
    code, out, _ = tag("remove", "--current", "review", "--json", said=inner)
    assert code == 0 and json.loads(out)["indexed"] and "review" not in tags()

    logged = (tmp_path / "tags").glob("*.jsonl")
    before = {path: path.read_bytes() for path in logged}
    for argv, said, status, says in (
        (("--current", "x"), {}, 1, "CLAUDE_CODE_SESSION_ID (Claude Code), CODEX_SESSION_ID (Codex)"),
        (("--current", "x"), {"OPENCODE": "1"}, 1, "OpenCode"),
        (("--current", "x"), inner | outer, 2, "session:codex_cli/c-outer"),
        (("--current", "delete", "review"), inner, 2, "all of them"),
        (("--current",), inner, 2, "siftd tag --current review"),
    ):
        code, out, err = tag(*argv, said=said)
        assert (code, out) == (status, "") and says in err and err.count("\n") == 1, err
    assert {path: path.read_bytes() for path in before} == before


def test_siftd_project_lists_the_projects_and_says_what_is_in_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Said of conversations, of the one a command runs in, of a folder and of a repository's address, it holds at
    once; taken back, each is where it is without that. What a project is tagged, all in it is. A guess says that it is
    one, and that it goes to no server on that."""
    for name in {name for runner in RUNNERS for name in runner.variables}:
        monkeypatch.delenv(name, raising=False)
    paths = {"--index": "index.db", "--vault": "vault", "--annotations": "tags", "--accounts": "accounts"}
    data = [f"{flag}={tmp_path / name}" for flag, name in (paths | {"--legacy-db": "old.db"}).items()]

    def run(*argv: str) -> dict[str, Any]:
        code, out, err = _siftd(*argv, "--json", *data)
        assert code == 0, err
        return json.loads(out)

    def capture(sid: str, folder: str, branch: str | None = None, text: str = "Hold the lock") -> None:
        log = tmp_path / f"{sid}.jsonl"
        asked = {"type": "user", "uuid": "u1", "sessionId": sid, "timestamp": "2026-12-08T13:00:01Z", "cwd": folder}
        asked |= {"gitBranch": branch, "message": {"role": "user", "content": text}}
        log.write_text(json.dumps(asked) + "\n")
        run("capture", "--path", str(log), "--force")

    def there() -> dict[str, str | None]:
        rows = run("query", "-n", "0", "--set-aside")["conversations"]
        return {ids[row["id"]]: row["project"] for row in rows}

    folders = {"kit": "/w/kit", "docs": "/w/kit/docs", "api": "/w/api", "lone": "/notes/lone", "tmp": "/tmp/x"}
    for sid, folder in folders.items():
        capture(sid, folder, "main" if sid in ("kit", "api") else None)
    ids = {session_id(session_ref("claude_code", sid)): sid for sid in (*folders, "now")}
    named = {sid: one for one, sid in ids.items()}
    assert _siftd("ingest", "--skip-capture", "--no-atlas", "--quiet", *data) == (0, "", "")
    alone = {"kit": "kit", "docs": "kit", "api": "api", "lone": "lone", "tmp": None}
    assert there() == alone
    listed = run("project")
    assert {one["name"]: one["known"] for one in listed["projects"]} == {
        "kit": {"repository": 2},
        "api": {"repository": 1},
        "lone": {"folder": 1},
    }
    assert listed["without"] == 1 and run("project", "api")["projects"][0]["conversations"] == 1
    assert "2 by their repository" in _siftd("project", *data)[1]
    shown = _siftd("show", named["lone"], *data)[1]
    assert "Project: lone (a guess: its folder," in shown and "not sent to a server for this project)" in shown

    told = run("project", "home", named["lone"], named["tmp"][:12])
    assert (told["changed"], told["moved"], {one["project_by"] for one in told["conversations"]}) == (2, 2, {"said"})
    assert run("project", "home", named["lone"])["changed"] == 0
    assert there() == alone | {"lone": "home", "tmp": "home"}
    assert "Project: home (said of it)" in _siftd("show", named["lone"], *data)[1]

    # A folder, also by a path from where the command runs, with all below it; and an address, however it is written.
    monkeypatch.chdir("/")
    assert run("project", "work", "--folder", "w", "--repo", "https://ada:hunter2@Example.com/Me/")["moved"] == 3
    assert there() == {"kit": "work", "docs": "work", "api": "work", "lone": "home", "tmp": "home"}
    (work,) = run("project", "work")["projects"]
    assert work["rules"] == [{"folder": "/w"}, {"repository": "example.com/me"}] and work["known"] == {"place": 3}
    assert "Project: work (/w is in it)" in _siftd("show", named["docs"], *data)[1]

    run("tag", "--project", "work", "infra", "ours")
    run("tag", "remove", named["docs"], "ours")
    tags = {sid: set(run("show", named[sid])["conversation"]["tags"]) & {"infra", "ours"} for sid in folders}
    assert tags == {"kit": {"infra", "ours"}, "docs": {"infra"}, "api": {"infra", "ours"}, "lone": set(), "tmp": set()}
    assert "infra (its project's)" in _siftd("show", named["kit"], *data)[1]
    text = _siftd("project", *data)[1]
    assert "tag infra" in text and "folder /w" in text and "repository example.com/me" in text
    for words, said in (
        ((), "The project work has the tag infra now, which came on no conversation."),
        (("remove",), "Took the tag infra off the project work, and off 3 conversations."),
        (("remove",), "The project work did not have the tag infra."),
    ):
        assert _siftd("tag", *words, "--project", "work", "infra", *data)[1] == f"{said}\n"

    # The conversation that the command runs in, before the index has heard of it.
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "now")
    told = run("project", "home", "--current")
    assert (told["changed"], told["conversations"], told["indexed"]) == (1, [], False)
    assert [left["kind"] for left in told["remainder"]] == ["not-indexed"]
    capture("now", "/w/kit")
    run("ingest", "--skip-capture", "--no-atlas")
    assert there()["now"] == "home"

    assert run("project", "--forget", "--current", named["lone"], "--folder", "/w")["changed"] == 3
    assert there() == alone | {"tmp": "home", "now": "kit"}
    run("project", "--forget", named["tmp"])
    assert _siftd("project", "--forget", "--repo", "example.com/Me", *data)[1].startswith(
        "Taken back, for 1 repository"
    )
    assert there() == alone | {"now": "kit"}
    assert {one["name"]: (one["tags"], one["rules"]) for one in run("project")["projects"]} == {
        name: ([{"tag": "ours"}] if name == "work" else [], []) for name in ("kit", "api", "lone", "work")
    }

    logged = {path: path.read_bytes() for path in (tmp_path / "tags").glob("*.jsonl")}
    assert not any(b"hunter2" in said for said in logged.values())
    for argv, status, says in (
        (("project", "nobody"), 1, "no project is called 'nobody'"),
        (("project", "--folder", "/w"), 2, "say which project these are in"),
        (("project", "--forget"), 2, "name what this is about"),
        (("project", named["kit"], named["api"]), 2, "the name of the project comes first"),
        (("project", "home", named["kit"], "s_nobody"), 1, "so nothing was said of any"),
        (("project", "a\nb", named["kit"]), 2, "name"),
        (("project", "home", "--repo", "/srv/git/x"), 2, "not the address of a repository"),
        (("tag", "--project", "home", "--current", "x"), 2, "give one of them"),
        (("tag", "delete", "--project", "home", "x"), 2, "is about all of them"),
        (("tag", "list", "--project", "home"), 2, "is about all of them"),
        (("tag", "--project", "home"), 2, "say which tag"),
        (("tag", "remove", "--project", "home"), 2, "say which tag"),
    ):
        code, out, err = _siftd(*argv, *data)
        assert (code, out) == (status, "") and says in err and err.count("\n") == 1, (argv, err)
    assert {path: path.read_bytes() for path in logged} == logged


def test_what_a_server_gave_goes_out_of_the_backup_once_it_gives_way(tmp_path: Path) -> None:
    """A log only grows, but for one that a server for some projects gave: it goes when that server says that something
    of it is erased, and another's copy may take its place. So the backup lets go of it, too, and says nothing of it."""
    here, kept = tmp_path / "vault", tmp_path / "backup" / "vault"
    data = [f"--vault={here}", f"--annotations={tmp_path / 'tags'}", f"--legacy-db={tmp_path / 'none'}"]

    def capture(name: str, text: str) -> Path:
        log = tmp_path / f"{name}.jsonl"
        log.write_text(text)
        Vault(here, "bench").capture(f"claude_code/{name}", log, force=True)
        return here / "devices" / "bench" / "sources" / "claude_code" / f"{name}.jsonl"

    def texts() -> dict[str, bytes]:
        vault = Reader(kept)
        return {at.source: b"".join(line.data or b"" for line in vault.lines(at)) for at in vault.sources()}

    logs = {name: capture(name, f"{name} as it was given\n") for name in ("erased", "another", "same", "own")}
    given = {("bench", f"claude_code/{name}"): "work" for name in ("erased", "another", "same")}
    note_received(here, "laptop", given)
    assert _siftd("db", "backup", str(tmp_path / "backup"), *data)[0::2] == (0, "") and len(texts()) == 4

    for name in ("erased", "another", "own"):
        logs[name].unlink()
    capture("another", "another, as home has it\n")
    note_received(here, "laptop", dict.fromkeys(given))
    Vault(here, "laptop").settle(gc=True)
    code, _out, err = _siftd("db", "backup", str(tmp_path / "backup"), *data)
    assert code == 0 and err.count("warning") == 1 and "own.jsonl has lost records" in err
    said = {"another": "another, as home has it\n", "same": "same as it was given\n", "own": "own as it was given\n"}
    assert texts() == {f"claude_code/{name}": text.encode() for name, text in said.items()}
    assert not any(b"erased as" in rawcask_zstd.decompress(part.read_bytes()) for part in kept.rglob("*.zst"))
    assert _siftd("db", "backup", str(tmp_path / "backup"), *data)[0] == 0


def test_db_backup_is_read_in_place_and_refuses_folders_that_are_not_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The timer's and the homelab's commands: a quiet ingest, then a backup that siftd can rebuild from."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    log = tmp_path / "s-backup.jsonl"

    def said(*texts: str) -> None:
        turns = [
            {"type": "user", "uuid": f"u{n}", "sessionId": "s-backup", "timestamp": f"2026-12-08T13:00:0{n}Z"}
            | {"message": {"role": "user", "content": text}}
            for n, text in enumerate(texts, 1)
        ]
        log.write_text("".join(json.dumps(turn) + "\n" for turn in turns))

    def store(root: Path) -> list[str]:
        flags = {"--index": "index.db", "--vectors": "vectors"} if root == tmp_path / "data" else {}
        named = {
            "--vault": "vault",
            "--annotations": "annotations",
            "--legacy-db": "siftd.db",
            "--accounts": "accounts",
        }
        spare = {} if flags else {"--index": str(tmp_path / "again.db"), "--vectors": str(tmp_path / "again")}
        pairs = {k: str(root / v) for k, v in {**named, **flags}.items()} | spare
        return [part for pair in pairs.items() for part in pair]

    data, target = store(tmp_path / "data"), tmp_path / "backup"
    said("hello", "zanzibar")
    assert _siftd("capture", "--path", str(log), "--force", "--quiet", *data) == (0, "", "")
    assert _siftd("ingest", "--skip-capture", "--no-atlas", "--quiet", *data) == (0, "", "")
    listed = json.loads(_siftd("query", "--set-aside", "--json", *data)[1])["conversations"]
    assert _siftd("tag", listed[0]["id"], "keep", "--quiet", *data) == (0, "", "")

    # A session captured while the backup runs is whole in the next one, and does not spoil this one
    late = tmp_path / "s-late.jsonl"
    late.write_text(log.read_text().replace("s-backup", "s-late").replace("zanzibar", "late words"))
    flush, captured = os.sync, []

    def capture_meanwhile() -> None:
        if not captured and list((target / "vault" / "chunks").glob("*/*")):
            captured.append(_siftd("capture", "--path", str(late), "--force", "--quiet", *data))
        flush()

    monkeypatch.setattr(os, "sync", capture_meanwhile)
    rc, out, err = _siftd("db", "backup", str(target), *data)
    assert (rc, err) == (0, "") and out.startswith(f"Backed up to {target}") and captured == [(0, "", "")]
    copy = Reader(target / "vault")
    for at in copy.sources():  # reading what a log names without its chunk raises
        assert list(copy.lines(at)) if copy.generation(at).shape == "lines" else copy.read(at)

    def restored() -> list[tuple[str, list[str]]]:
        assert _siftd("rebuild", "--no-atlas", "--quiet", *store(target)) == (0, "", "")
        rows = json.loads(_siftd("query", "--set-aside", "--json", *store(target))[1])["conversations"]
        return sorted((row["id"], row["tags"]) for row in rows)

    assert [row_id for row_id, _ in restored()] == [listed[0]["id"]] and "keep" in str(restored())
    assert _siftd("db", "backup", str(target), "--quiet", *data) == (0, "", "") and len(restored()) == 2
    assert not (target / "accounts").exists()

    # Records the source has lost stay in the backup, and it says so
    manifest = next(p for p in (tmp_path / "data" / "vault" / "devices").rglob("*.jsonl") if "s-late" in p.name)
    manifest.write_bytes(b"")
    rc, _out, err = _siftd("db", "backup", str(target), "--quiet", *data)
    assert rc == 0 and str(manifest) in err and len(restored()) == 2
    manifest.unlink()
    assert str(manifest) in _siftd("db", "backup", str(target), "--quiet", *data)[2] and len(restored()) == 2

    # All of it gone, as when its disk is not there, fails: also where the folder it is mounted on is
    marked = (target / "siftd-backup.json").read_bytes()
    for place, empty in itertools.product((tmp_path / "data" / "vault", tmp_path / "data" / "annotations"), (0, 1)):
        away = place.rename(tmp_path / "not mounted")
        if empty:
            place.mkdir()
        rc, out, err = _siftd("db", "backup", str(target), "--quiet", *data)
        assert (rc, out) == (1, "") and err.splitlines()[-1].startswith(f"error: {place} is not there")
        assert (target / "siftd-backup.json").read_bytes() == marked
        assert len(restored()) == 2 and "keep" in str(restored())
        if empty:
            place.rmdir()
        away.rename(place)

    # What is damaged does not get in, also not where nobody else's could be backed up; and it is named, not quoted
    manifest = next(p for p in (tmp_path / "data" / "vault" / "devices").rglob("*.jsonl") if "s-backup" in p.name)
    was = manifest.read_bytes()
    manifest.write_bytes(was + b"secret words\n")
    rc, out, err = _siftd("db", "backup", str(target), *data)
    assert rc == 1 and "but not what this machine itself captured" in out
    assert err.startswith("error: what this machine itself") and str(manifest) in err and "secret" not in err
    assert len(restored()) == 2
    manifest.write_bytes(was)

    # Another store's backup is left alone, and a backup captures nothing by itself
    other = store(tmp_path / "other")
    log.write_text(log.read_text().replace("zanzibar", "elsewhere"))
    assert _siftd("capture", "--path", str(log), "--force", "--quiet", *other) == (0, "", "")
    for wrong in (("db", "backup", str(target), *other), ("capture", "--path", str(log), *store(target))):
        held = {p: p.read_bytes() for p in target.rglob("*.*") if p.is_file()}
        rc, out, err = _siftd(*wrong)
        assert (rc, out) == (2, "") and str(target) in err
        assert {p: p.read_bytes() for p in target.rglob("*.*") if p.is_file()} == held
    assert _siftd("ingest", "--no-atlas", *store(target))[0] == 2

    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "notes.txt").write_text("not a backup")
    for folder in (tmp_path / "mine", tmp_path / "data", tmp_path / "data" / "vault" / "chunks", log):
        rc, out, err = _siftd("db", "backup", str(folder), *data)
        assert (rc, out) == (2, "") and str(folder) in err
    assert [p.name for p in (tmp_path / "mine").iterdir()] == ["notes.txt"]
    assert _siftd("db", "backup", str(tmp_path / "new"), *store(tmp_path / "nowhere"))[0] == 1
    assert not (tmp_path / "new").exists()


def test_a_store_that_is_not_there_empties_no_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A disk that is not mounted yet, or a path that is wrong: every command that would take it for an empty store
    fails, names it, and leaves the index as it is and nothing in its place. A rebuild goes by what it finds."""
    for home in ("HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(home, str(tmp_path / "home"))
    launched: list[Any] = []
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda app, **_: launched.append(app)))
    stores = {name: tmp_path / name for name in ("vault", "annotations", "accounts", "legacy-db")}
    index, log = tmp_path / "index.db", tmp_path / "s-own.jsonl"
    said = {"type": "user", "sessionId": "s-own", "uuid": "u1", "timestamp": "2026-12-08T13:00:00Z"}
    log.write_text(json.dumps({**said, "message": {"role": "user", "content": "hello"}}) + "\n")

    def run(*argv: str, **elsewhere: Path) -> tuple[int, str, str]:
        places = [f"--{name}={path}" for name, path in {**stores, **elsewhere}.items()]
        return _siftd(*places, f"--index={index}", f"--vectors={tmp_path / 'v'}", *argv)

    def rows() -> list[tuple[Any, ...]]:
        listed = json.loads(run("query", "--set-aside", "--json")[1])["conversations"]
        return sorted((row["id"], row.get("owner") or "", tuple(row["tags"])) for row in listed)

    build_rich_v16_db(stores["legacy-db"])
    assert run("capture", "--path", str(log), "--force", "--quiet")[0] == 0
    hers = Vault(account_dirs(stores["accounts"], "ada")[0], "laptop")
    capture_vault.capture_source(hers, claude_code.HARNESS, log, force=True)
    ingest = ("ingest", "--skip-capture", "--no-atlas", "--quiet")
    assert run(*ingest) == (0, "", "")
    own = session_id(session_ref("claude_code", "s-own"))
    assert run("tag", own, "keep", "--quiet") == (0, "", "")
    before, mine = rows(), (own, "", ("keep", "siftd:unanswered"))
    assert {owner for _, owner, _ in before} >= {"", "ada"} and mine in before

    updates = [ingest, ("ingest", "--no-atlas"), ("serve", "--no-auth")]
    for name, place in stores.items():
        for how in ("away", "empty", "elsewhere"):
            place.rename(away := tmp_path / "away")
            there = {name: tmp_path / "wrong"} if how == "elsewhere" else {}
            if how == "empty" and name != "legacy-db":
                place.mkdir()
            captures = [("capture", "--path", str(log))] if name == "vault" else []
            backup = ("db", "backup", str(tmp_path / "new"))  # an earlier one has what is gone, and says so itself
            for command in (*updates, backup, *(captures if how != "elsewhere" else ())):
                rc, out, err = run(*command, **there)
                assert (rc, out) == (1, "") and str(there.get(name, place)) in err and "siftd rebuild" in err, command
                assert rows() == before and not launched
                assert not (tmp_path / "wrong").exists() and (not place.is_dir() or not any(place.iterdir()))
                assert not (tmp_path / "new").exists()
            told = json.loads(run("doctor", "--json", **there)[1])["findings"]
            assert "stores-gone" in {finding["kind"] for finding in told}
            if place.is_dir():
                place.rmdir()
            away.rename(place)
        assert run(*ingest) == (0, "", "") and rows() == before
    assert run("serve", "--no-auth")[0] == 0 and len(launched) == 1

    shutil.rmtree(stores["accounts"])
    stores["legacy-db"].unlink()
    assert run("rebuild", "--no-atlas", "--quiet") == (0, "", "") and rows() == [mine]
    assert run(*ingest) == (0, "", "")


@pytest.mark.parametrize("for_good", [False, True], ids=["for a while", "for good"])
def test_an_index_made_without_the_vault_says_that_it_is_not_there(tmp_path: Path, for_good: bool) -> None:
    """Each time that one is made, and the doctor says it too, until the vault is back or another is begun. Nothing is
    imported before that, for it would begin one where the disk is to be mounted."""
    ctx = replace(_ctx(tmp_path), device="laptop")
    assert ctx.legacy_db is not None
    build_rich_v16_db(ctx.legacy_db)

    def capture(sid: str) -> None:
        log = tmp_path / f"{sid}.jsonl"
        log.write_text((FIXTURES / "claude_code_minimal.jsonl").read_text().replace("test-session-1", sid))
        capture_vault.capture_source(Vault(ctx.vault_dir, "laptop"), claude_code.HARNESS, log, force=True)

    def about_stores(said: Sequence[dict[str, Any]]) -> list[str]:
        return [one["note"] for one in said if one["kind"] in ("stores-gone", "old-database")]

    def run(op: str, **args: Any) -> list[str]:
        catalog, what = _op(op, ctx)
        done = faceplate_call(catalog, what, args, source="json", caller=Caller("python", context=ctx))
        return about_stores(to_json(done).get("remainder", []))

    def told() -> list[str]:
        return about_stores(_doctor(ctx)["findings"])

    capture("s1"), capture("s2")
    run("ingest", skip_capture=True, atlas=False)
    assert "siftd db import" in told()[0]
    ctx.vault_dir.rename(tmp_path / "away")
    for op, args in (("rebuild", {}), ("rebuild", {}), ("ingest", {"skip_capture": True})):
        said = [*run(op, atlas=False, **args), *told()]
        assert len(said) == (2 if op == "rebuild" else 1)
        assert all(one.startswith(f"the index had 2 logs from {ctx.vault_dir}, and there is nothing") for one in said)
        for dry_run in (True, False):
            with pytest.raises(CannotImport, match="nothing was imported"):
                import_old_database(ctx, dry_run=dry_run)
        assert not ctx.vault_dir.exists()
    if for_good:
        capture("s3")
    else:
        (tmp_path / "away").rename(ctx.vault_dir)
    run("ingest", skip_capture=True, atlas=False)
    assert "siftd db import" in told()[0] and "nothing there" not in told()[0]
    assert import_old_database(ctx).conversations and told() == []


def _another_file(path: Path, what: str) -> None:
    """Something that is not siftd's index, and may be all that somebody has of it."""
    if what == "folder":
        path.mkdir()
    elif what == "notes":
        path.write_text("what I meant to do on Monday\n")
    elif what == "embeddings.db":  # it has an index_meta with a schema_version of its own
        with contextlib.closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("CREATE TABLE chunks (id TEXT PRIMARY KEY, text TEXT NOT NULL, embedding BLOB)")
            conn.execute("CREATE TABLE index_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute("INSERT INTO index_meta VALUES ('schema_version', '3')")
    else:
        build_rich_v16_db(path)
        with contextlib.closing(sqlite3.connect(path)) as conn:
            conn.execute(f"PRAGMA journal_mode = {'WAL' if what == 'siftd.db as 0.17 leaves it' else 'DELETE'}")
        if what == "a damaged siftd.db":
            path.write_bytes(b"\0" * 100 + path.read_bytes()[100:])


@pytest.mark.parametrize("named", ["by its name", "by a symlink", "by a hard link", "in the config"])
@pytest.mark.parametrize(
    "what",
    ["siftd.db", "siftd.db as 0.17 leaves it", "a damaged siftd.db", "embeddings.db", "notes", "folder"],
)
def test_a_file_that_is_not_siftd_s_index_is_never_written_to_nor_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str, named: str
) -> None:
    """Whatever would make or change the index there refuses, names it, and leaves everything beside it as it was."""
    for home in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        monkeypatch.setenv(home, str(tmp_path / "home"))
    launched: list[Any] = []
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda app, **_: launched.append(app)))
    there, archive, log = tmp_path / "there", tmp_path / "there" / "archive", tmp_path / "s-own.jsonl"
    there.mkdir()
    said = {"type": "user", "sessionId": "s-own", "uuid": "u1", "timestamp": "2026-12-08T13:00:00Z"}
    log.write_text(json.dumps({**said, "message": {"role": "user", "content": "hello"}}) + "\n")
    _another_file(archive, what)
    index = archive
    if named == "by a symlink":
        (index := there / "index.db").symlink_to(archive)
    elif named == "by a hard link":
        if archive.is_dir():
            return
        (index := there / "index.db").hardlink_to(archive)
    places = [f"--{name}={tmp_path / name}" for name in ("vault", "annotations", "accounts", "vectors")]
    if named == "in the config":
        (tmp_path / "home" / "siftd").mkdir(parents=True)
        (tmp_path / "home" / "siftd" / "config.toml").write_text(f'[index]\npath = "{index}"\n')
    else:
        places.append(f"--index={index}")
    assert _siftd(*places, "capture", "--path", str(log), "--force", "--quiet") == (0, "", "")

    def stands() -> dict[str, bytes | None]:
        """What is there, but for the notes SQLite makes to read a database that keeps a log of its writes."""
        found = {p.name: p.read_bytes() if p.is_file() else None for p in there.iterdir()}
        return {name: held for name, held in found.items() if not name.endswith(("-shm", "-wal"))}

    before = stands()
    ref = session_ref("claude_code", "s-own")
    for legacy in ([f"--legacy-db={archive}"], [f"--legacy-db={tmp_path / 'none.db'}"]):
        for command in (
            ("rebuild", "--no-atlas"),
            ("rebuild", "--no-atlas", "--no-include-legacy"),
            ("ingest", "--no-atlas"),
            ("ingest", "--no-atlas", "--skip-capture"),
            ("serve", "--no-auth"),
            ("tag", ref, "keep"),
        ):
            rc, out, err = _siftd(*places, *legacy, *command)
            assert rc != 0 and out == "" and not launched, command
            assert stands() == before, command
            if command[0] != "tag" or what != "folder":
                assert str(index) in err and "not siftd's index" in err, (command, err)
        told = json.loads(_siftd(*places, *legacy, "doctor", "--json")[1])["findings"]
        assert [finding["kind"] for finding in told][0] == "not-an-index" and str(index) in told[0]["note"]
    assert not (tmp_path / "annotations").exists()


def test_db_backup_of_a_server_says_whose_folder_it_could_not_read_and_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server with accounts and nothing of its own is backed up, and its backup read in place. A damaged account
    is named and fails the command, also a quiet one, and the others are backed up all the same. So does text that is
    missing, and only the log it is of is not whole."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    accounts, target, log = tmp_path / "accounts", tmp_path / "backup", tmp_path / "s-both.jsonl"

    def at(folder: Path) -> list[str]:
        places = {"--vault": "own", "--annotations": "tags", "--legacy-db": "old.db", "--index": "index.db"}
        named = {flag: str(tmp_path / name) for flag, name in places.items()} | {"--vectors": str(tmp_path / "vectors")}
        return [part for pair in {**named, "--accounts": str(folder)}.items() for part in pair]

    def said_by_all(*texts: str) -> None:
        turn = {"type": "user", "sessionId": "s-both", "timestamp": "2026-12-08T13:00:00Z"}
        lines = [{**turn, "uuid": t, "message": {"role": "user", "content": t}} for t in texts]
        log.write_text("".join(json.dumps(line) + "\n" for line in lines))
        for name in ("Ada", "bob"):
            vault = Vault(account_dirs(accounts, name)[0], "laptop")
            capture_vault.capture_source(vault, claude_code.HARNESS, log, force=True)

    def kept() -> dict[str, int]:
        assert _siftd("rebuild", "--no-atlas", "--quiet", *at(target / "accounts")) == (0, "", "")
        rows = json.loads(_siftd("query", "--set-aside", "--json", *at(target / "accounts"))[1])["conversations"]
        return {row["owner"]: row["prompts"] for row in rows}

    said_by_all("one")
    (accounts / "^ada" / "vault-incoming").mkdir()
    (accounts / "^ada" / "vault-incoming" / f"{'0' * 64}.zst").write_text("not accepted yet")
    (accounts / "Lost and found").mkdir()
    rc, out, err = _siftd("db", "backup", str(target), *at(accounts))
    assert (rc, out.partition(":")[0]) == (0, f"Backed up to {target}, with 2 of 2 accounts")
    assert err.startswith("warning: ") and str(accounts / "Lost and found") in err and err.count("\n") == 1
    assert sorted(p.name for p in target.iterdir()) == ["accounts", "siftd-backup.json"]
    assert sorted(p.name for p in (target / "accounts").iterdir()) == ["^ada", "bob"]
    assert [p.name for p in (target / "accounts" / "^ada").iterdir()] == ["vault"]
    assert kept() == {"Ada": 1, "bob": 1}

    said_by_all("one", "two")
    (accounts / "Lost and found").rmdir()
    ada, had = accounts / "^ada" / "vault", target / "accounts" / "^ada" / "vault"
    new_chunk = next(p for p in ada.glob("chunks/*/*") if not (had / p.relative_to(ada)).exists())
    marked = (target / "siftd-backup.json").read_bytes()
    erasures = ada / "devices" / "laptop" / "erasures.jsonl"
    erasures.write_bytes(b"secret words\n")
    rc, out, err = _siftd("db", "backup", str(target), "--quiet", *at(accounts))
    assert (rc, out) == (1, "") and err.startswith("error: Ada was not backed up") and err.count("\n") == 1
    assert str(erasures) in err and "secret" not in err
    assert kept() == {"Ada": 1, "bob": 2}
    done = json.loads(_siftd("db", "backup", str(target), "--json", *at(accounts))[1])
    assert done["accounts"] == ["bob"] and str(erasures) in done["accounts_left_out"]["Ada"]
    erasures.unlink()

    was, named = new_chunk.read_bytes(), "cap:laptop/claude_code/s-both"
    new_chunk.unlink()
    rc, out, err = _siftd("db", "backup", str(target), "--quiet", *at(accounts))
    assert (rc, out) == (1, "") and err.startswith("error: 1 log is not whole in the backup")
    assert err.splitlines()[1:] == [f"  {named} of Ada"]
    done = json.loads(_siftd("db", "backup", str(target), "--json", *at(accounts))[1])
    assert done["not_whole"] == [{"account": "Ada", "address": named}] and done["accounts"] == ["Ada", "bob"]
    assert (target / "siftd-backup.json").read_bytes() == marked
    new_chunk.write_bytes(was)
    assert _siftd("db", "backup", str(target), "--quiet", *at(accounts)) == (0, "", "")
    assert kept() == {"Ada": 2, "bob": 2} and (target / "siftd-backup.json").read_bytes() != marked

    # What is damaged in the backup itself: cut short, any backup finds it; as long as before, one that is to look
    copied = had / new_chunk.relative_to(ada)
    for damage, look in ((was[:5], ()), (b"secret".ljust(len(was)), ("--verify",))):
        copied.write_bytes(damage)
        rc, out, err = _siftd("db", "backup", str(target), *look, *at(accounts))
        assert (rc, err) == (0, "warning: 1 file in the backup had been damaged: copied again\n")
        assert ("read and found whole" in out) is bool(look) and copied.read_bytes() == was

    (tmp_path / "tags").mkdir()  # so that there is something to back up at all
    away = accounts.rename(tmp_path / "not mounted")
    for _ in ("not there", "empty"):
        rc, out, err = _siftd("db", "backup", str(target), "--quiet", *at(accounts))
        assert (rc, out) == (1, "") and err.startswith(f"error: {accounts} is not there") and err.count("\n") == 1
        assert kept() == {"Ada": 2, "bob": 2}
        accounts.mkdir(exist_ok=True)
    accounts.rmdir()
    away.rename(accounts)

    with (target / "siftd-backup.json").open("r+b") as held:  # as another backup into it does while it runs
        fcntl.flock(held, fcntl.LOCK_EX)
        rc, out, err = _siftd("db", "backup", str(target), *at(accounts))
    assert (rc, out) == (1, "") and err.startswith(f"error: another backup into {target} is running")

    for folder in (accounts, accounts / "bob", tmp_path):
        rc, out, err = _siftd("db", "backup", str(folder), *at(accounts))
        assert (rc, out) == (2, "") and "overlaps" in err


_FAKE_FASTEMBED = """
import zlib, numpy
class TextEmbedding:
    def __init__(self, **_): pass
    def passage_embed(self, texts):
        return [numpy.random.default_rng(zlib.crc32(text.encode())).normal(size=8) for text in texts]
"""


# The same, where one text is long already, and the second that a process asks for waits for the file `go`.
_SLOW_FASTEMBED = (
    _FAKE_FASTEMBED
    + """
import pathlib, time
from siftd.index.embedder import FastEmbedder, Making
FastEmbedder.batch, Making.LONG, Making.PORTION = 1, 0.0, 0.0
here = pathlib.Path(__file__).parent
class TextEmbedding(TextEmbedding):
    asked = 0
    def passage_embed(self, texts):
        self.asked += 1
        while self.asked > 1 and not (here / "go").exists():
            (here / "waits").touch()
            time.sleep(0.01)
        return super().passage_embed(texts)
"""
)


def _to_serve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fastembed: str) -> tuple[list[str], Callable[[], Any]]:
    """The flags that name an archive's places, and what starts `siftd serve` there, which answers with what keeps the
    index up to date. Its commands embed with ``fastembed``."""
    for home in ("CONFIG", "CACHE"):
        monkeypatch.setenv(f"XDG_{home}_HOME", str(tmp_path / home))
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib" / "fastembed.py").write_text(fastembed)
    monkeypatch.setenv("PYTHONPATH", str(tmp_path / "lib"))
    launched: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda app, **_: None))
    monkeypatch.setattr("siftd.serve.app.create_app", lambda **how: launched.append(how))
    (config := tmp_path / "config.toml").write_text('[embed]\nbackend = "fastembed"\n')
    stores = ("vault", "annotations", "accounts", "vectors", "legacy-db")
    paths = [f"--index={tmp_path / 'index.db'}", f"--config={config}", *(f"--{at}={tmp_path / at}" for at in stores)]

    def serve() -> Any:
        assert _siftd(*paths, "serve", "--no-auth")[0] == 0
        return launched.pop()["refresher"]

    return paths, serve


@pytest.mark.serve
def test_a_server_surveys_the_atlas_after_an_update_and_not_in_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commands that `siftd serve` keeps its index with, as they run: whoever waits for the update, to be told that
    something is erased, has the old map still, and the new one comes by itself."""
    exec(_FAKE_FASTEMBED, vars(fake := types.ModuleType("fastembed")))
    monkeypatch.setitem(sys.modules, "fastembed", fake)
    paths, serve = _to_serve(tmp_path, monkeypatch, _FAKE_FASTEMBED)
    index = tmp_path / "index.db"

    def survey() -> str:
        return idx_query.get_atlas(index)["layout"]["survey"]

    seed_topic_vault(tmp_path / "vault", tmp_path / "logs")
    assert _siftd(*paths, "rebuild", "--quiet") == (0, "", "")
    before = survey()
    seed_topic_vault(tmp_path / "vault", tmp_path / "logs", prefix="later")
    refresher = serve()

    async def scenario() -> None:
        async with refresher.running(None):
            with survey_turn(index) as mine:  # as if one were being made already
                assert mine and await refresher.updated()
                shown = idx_query.get_atlas(index)["layout"]
                assert (shown["survey"], shown["placed_later"]) == (before, 4)
            assert await refresher.updated()
            with anyio.fail_after(60):
                while survey() == before:
                    await anyio.sleep(0.05)

    anyio.run(scenario)
    shown = idx_query.get_atlas(index)
    assert shown["layout"]["placed_later"] == 0 and len(shown["points"]["ids"]) == 8


@pytest.mark.serve
def test_a_server_makes_the_vectors_of_an_archive_beside_its_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As its commands run, with the second stuck in the middle: the first index is listed, what is erased then is not
    found any more once somebody was told so, and what is pushed comes in, with vectors for all of it in the end but
    for what was erased."""
    _, serve = _to_serve(tmp_path, monkeypatch, _SLOW_FASTEMBED)
    index, lib = tmp_path / "index.db", tmp_path / "lib"
    vault = seed_topic_vault(tmp_path / "vault", tmp_path / "logs")
    refresher = serve()

    def listed() -> set[str]:
        return {row["id"] for row in idx_query.list_conversations(index, n=0)["conversations"]}

    def lacking() -> int:
        return idx_query.get_index_state(index).without_vectors

    async def scenario() -> None:
        async with refresher.running(None):
            assert await refresher.updated()
            assert len(first := listed()) == 4 and lacking() == 3
            with anyio.fail_after(60):
                while not (lib / "waits").exists():
                    await anyio.sleep(0.02)
            with contextlib.closing(idx_schema.open_index_ro(index)) as conn:
                rows = "SELECT d.doc, c.text FROM searchidx_chunks c JOIN searchidx_docs d ON d.ord = c.doc"
                (gone, text) = next(row for row in conn.execute(rows).fetchall() if "sqlite btree" in row[1])
            capture_vault.erase_source(vault, Address("dev-embed", "claude_code/cc-db"))
            assert await refresher.updated() and listed() == first - {gone}
            assert lacking() and not (lib / "go").exists()
            said = (tmp_path / "logs" / "cc-ui.jsonl").read_text()
            (log := tmp_path / "logs" / "new.jsonl").write_text(said.replace("cc-ui", "new").replace("css", "new"))
            capture_vault.capture_source(vault, claude_code.HARNESS, log, force=True)
            (lib / "go").touch()
            assert await refresher.updated() and len(listed()) == 4
            with anyio.fail_after(60):
                while lacking() or {*idx_query.get_atlas(index)["points"]["ids"]} != listed():
                    await anyio.sleep(0.05)
        assert VectorStore(tmp_path / "vectors", FastEmbedder()).missing([text])

    anyio.run(scenario)


@pytest.mark.serve
def test_cli_serve_subcommand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    (tmp_path / "empty.toml").touch()
    # Serve fail-closed on public host without auth
    out, err = io.StringIO(), io.StringIO()
    rc = cli_main(
        [
            "serve",
            "--host",
            "0.0.0.0",
            "--no-auth",
            "--config",
            str(tmp_path / "empty.toml"),
            "--index",
            str(tmp_path / "index.db"),
        ],
        stdout=out,
        stderr=err,
    )
    assert rc == 2 and "refusing to bind public address" in err.getvalue()

    # Serve loopback launches uvicorn with app and forwards --config to create_app
    launched: dict[str, Any] = {}
    serve_app_kwargs: list[dict[str, Any]] = []
    fake_uvicorn = types.SimpleNamespace(run=lambda app, **kw: launched.update({"app": app, **kw}))
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    from siftd.serve import app as serve_app_mod

    real_create_app = serve_app_mod.create_app

    def _spy_create_app(**kw: Any) -> Any:
        serve_app_kwargs.append(kw)
        return real_create_app(**kw)

    monkeypatch.setattr(serve_app_mod, "create_app", _spy_create_app)
    serve_cfg = tmp_path / "empty.toml"
    out, err = io.StringIO(), io.StringIO()
    rc = cli_main(
        [
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            "8799",
            "--no-auth",
            "--config",
            str(serve_cfg),
            "--index",
            str(tmp_path / "index.db"),
        ],
        stdout=out,
        stderr=err,
    )
    assert rc == 0 and launched["host"] == "127.0.0.1" and launched["port"] == 8799
    assert serve_app_kwargs and serve_app_kwargs[0]["config_path"] == serve_cfg

    # The page inside siftd, when it has one, and else a word that it has none; what somebody names goes before it
    from siftd.serve import ui_static

    pages = {name: tmp_path / name for name in ("packaged", "configured", "asked for")}
    monkeypatch.setattr(ui_static, "PACKAGED", pages["packaged"])
    plain = ["serve", "--no-auth", "--index", str(tmp_path / "index.db")]

    def serves(*argv: str) -> tuple[Path | None, bool]:
        assert cli_main([*plain, *argv], stdout=io.StringIO(), stderr=(said := io.StringIO())) == 0
        return serve_app_kwargs[-1]["ui_dir"], ui_static.NO_PAGE in said.getvalue()

    assert serves("--config", str(serve_cfg)) == (None, True)
    for page in pages.values():
        page.mkdir()
        (page / "shell.html").write_text("<!doctype html>")
    (configured := tmp_path / "configured.toml").write_text(f'[serve]\nui_dir = "{pages["configured"]}"\n')
    assert serves("--config", str(serve_cfg)) == (pages["packaged"], False)
    assert serves("--config", str(configured)) == (pages["configured"], False)
    assert serves("--config", str(configured), "--ui", str(pages["asked for"])) == (pages["asked for"], False)

    # Without sign-in it answers to its own names only: another may be a site's, made to lead here
    from litestar.testing import TestClient

    def answers(name: str) -> int:
        client = TestClient(app=launched["app"])
        return client.get("/api/v1/health", headers={"host": f"{name}:8799"}).status_code

    named = ("127.0.0.1", "localhost", socket.gethostname(), "siftd.lan", "evil.example")
    assert [answers(name) for name in named] == [200, 200, 200, 403, 403]
    plain = ["serve", "--no-auth", "--config", str(serve_cfg), "--index", str(tmp_path / "index.db")]
    serve_cfg.write_text('[serve]\nhosts = ["siftd.lan"]\n', encoding="utf-8")
    assert cli_main(plain, stdout=out, stderr=err) == 0
    assert [answers(name) for name in named] == [200, 200, 200, 200, 403]
    serve_cfg.write_text('[serve]\nhosts = "siftd.lan"\n', encoding="utf-8")
    assert cli_main(plain, stdout=out, stderr=err) == 2 and "hosts must be a list" in err.getvalue()

    # A 0.17 config with a sign-in does not start until it says who reads
    launched.clear()
    serve_cfg.write_text('[serve.auth]\nstatic_token = "x"\nread_all_scopes = ["siftd:all"]\n', encoding="utf-8")
    argv = ["serve", "--config", str(serve_cfg), "--index", str(tmp_path / "index.db")]
    assert cli_main(argv, stdout=io.StringIO(), stderr=err) == 2 and not launched
    assert 'read_scopes = ["siftd:all"]' in err.getvalue()
    # nor until it has a name that a new container keeps; both are said at once
    named = f'name = "{device_name()}" under [device]'
    assert named in err.getvalue()
    serve_cfg.write_text('[serve.auth]\nstatic_token = "x"\nread_scopes = "everyone"\n', encoding="utf-8")
    err = io.StringIO()
    assert cli_main(argv, stdout=io.StringIO(), stderr=err) == 2 and not launched and named in err.getvalue()
    assert cli_main([*argv, "--device", "homelab"], stdout=io.StringIO(), stderr=err) == 0 and launched


# How a server is told to stand.
STANDS = {
    "loopback": ("--host", "127.0.0.1"),
    "elsewhere": ("--host", "0.0.0.0", "--unsafe-public-no-auth"),
    "loopback, --no-auth": ("--host", "127.0.0.1", "--no-auth"),
    "elsewhere, --no-auth": ("--host", "0.0.0.0", "--no-auth", "--unsafe-public-no-auth"),
}
# The servers that read this machine's logs when serve.live says nothing: (a [serve.auth] in the config, how it stands).
READS_UNTOLD = {
    (False, "loopback"),
    (False, "loopback, --no-auth"),
    (False, "elsewhere, --no-auth"),
    (True, "loopback, --no-auth"),  # --no-auth turns the sign-in off
    (True, "elsewhere, --no-auth"),
}


@pytest.mark.serve
@pytest.mark.parametrize(
    ("live", "said"),
    [
        ("", None),
        ("live = true", True),
        ("live = 'no'", False),
        ("allow_live_endpoints = false", False),  # of siftd 0.17, whose no still holds, and no yes
        ("allow_live_endpoints = true", None),
    ],
)
@pytest.mark.parametrize("stands", STANDS)
@pytest.mark.parametrize("sign_in", [False, True])
def test_serve_reads_live_logs_only_without_sign_in_or_when_told_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sign_in: bool, stands: str, live: str, said: bool | None
) -> None:
    """``serve.live`` decides; unsaid, a server people sign in to reads nothing, on loopback (behind a proxy) too."""
    from siftd.serve import app as serve_app_mod

    given: list[Any] = []
    real = serve_app_mod.create_app
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda app, **kw: None))
    monkeypatch.setattr(serve_app_mod, "create_app", lambda **kw: given.append(kw["live"]) or real(**kw))
    config = tmp_path / "config.toml"
    auth = '[serve.auth]\nstatic_token = "not-a-real-token"\nread_scopes = "everyone"\n' if sign_in else ""
    config.write_text(f"[device]\nname = 'hub'\n[serve]\n{live}\n{auth}", encoding="utf-8")
    err = io.StringIO()
    argv = ["serve", *STANDS[stands], "--config", str(config), "--index", str(tmp_path / "index.db")]
    assert cli_main(argv, stdout=io.StringIO(), stderr=err) == 0, err.getvalue()
    reads = said if said is not None else (sign_in, stands) in READS_UNTOLD
    assert [desk is not None for desk in given] == [reads]
    assert ("serve.allow_live_endpoints" in err.getvalue()) is ("allow" in live), "a key that siftd has not is said"


@pytest.mark.serve
def test_serve_takes_in_this_machines_logs_only_into_its_own_archive_or_when_told_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every 5 minutes there. Into a server that people sign in to, a backup, or a store that the command line names, or
    a config named there may, no log of whoever starts it gets unless they say so."""
    started: list[dict[str, Any]] = []
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda app, **_: None))
    monkeypatch.setattr("siftd.serve.app.create_app", lambda **_: None)
    monkeypatch.setattr("siftd.serve.refresh.Refresher", lambda *_, **how: started.append(how))
    named, marker = tmp_path / "config.toml", vault_dir().with_name("siftd-backup.json")
    for folder in (marker.parent, config_file().parent):
        folder.mkdir()

    def serve(said: str, *argv: str) -> tuple[int, str]:
        (named if "--config" in argv else config_file()).write_text(f"[device]\nname = 'hub'\n{said}", encoding="utf-8")
        started.clear()
        rc, _, err = _siftd("serve", *argv)
        return rc, err

    auth = '[serve.auth]\nstatic_token = "not-a-real-token"\nread_scopes = "everyone"\n'
    stores = [(), ("--vault", str(tmp_path / "other")), ("--index", str(tmp_path / "other.db"))]
    stores.append(("--config", str(named)))
    for sign_in, backup, store in itertools.product((False, True), (False, True), stores):
        marker.touch() if backup else marker.unlink(missing_ok=True)
        for configured, asked in itertools.product((None, 0, 2), (None, 0, 0.5)):
            said = "" if configured is None else f"ingest_every = {configured}\n"
            flag = () if asked is None else ("--ingest-every", str(asked))
            rc, err = serve(f"[serve]\n{said}{auth if sign_in else ''}", *store, *flag)
            untold = 0 if sign_in or backup or store else 5
            every = next(minutes for minutes in (asked, configured, untold) if minutes is not None)
            assert rc == 0 and [how["every"] for how in started] == [60 * every], (sign_in, backup, store, said, flag)
            assert ("taking in this machine's logs every" in err) is (every > 0)
            assert every != 5 or "every 5 minutes; --ingest-every 0 turns that off\n" in err
    for wrong in ("-1", "nan", "inf", "true", '"often"'):
        rc, err = serve(f"[serve]\ningest_every = {wrong}\n")
        assert (rc, started) == (2, []) and "ingest_every: " in err and "is no number of minutes" in err


@pytest.mark.serve
@pytest.mark.parametrize("elsewhere", [False, True])
def test_a_server_fills_itself_with_the_logs_of_its_machine(
    elsewhere: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commands of a server on a machine that has no archive yet, as they run, in a home with one log in it, where
    its harness keeps it or where the config says; there its live page looks too."""
    for name, place in (home := own_home(tmp_path)).items():
        monkeypatch.setenv(name, place)
    for name in ("OPENCODE_DB", "COPILOT_HOME"):
        monkeypatch.delenv(name, raising=False)
    looked_at = [Path(root).expanduser() for harness in HARNESSES for root in harness.roots]
    assert looked_at and all(root.is_relative_to(home["HOME"]) for root in looked_at)
    launched: list[dict[str, Any]] = []
    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=lambda app, **_: None))
    monkeypatch.setattr("siftd.serve.app.create_app", lambda **how: launched.append(how))
    log = Path(home["HOME"], "disk" if elsewhere else ".claude/projects", "-w", "s-made-up.jsonl")
    log.parent.mkdir(parents=True)
    if elsewhere:
        config_file().parent.mkdir()
        config_file().write_text('[adapters.claude_code]\nlocations = ["~/disk"]\n[adapters.aider]\nenabled = false')
    lives: list[Iterable[Harness]] = []
    monkeypatch.setattr("siftd.peek.board.LiveBoard", lambda harnesses: lives.append(harnesses))
    turn = {"type": "user", "sessionId": "s-made-up", "uuid": "u1", "timestamp": "2026-12-08T13:00:00Z", "cwd": "/w"}
    log.write_text(json.dumps({**turn, "message": {"role": "user", "content": "Hold the lease"}}) + "\n")
    os.utime(log, (0, 0))  # nobody writes to it any more
    assert _siftd("serve")[0] == 0
    (server,), (live,) = launched, lives
    assert [path for harness in live for path in discover(harness)] == [log]
    assert elsewhere is ("aider" not in {harness.name for harness in live})

    async def scenario() -> None:
        async with server["refresher"].running(None):
            with anyio.fail_after(60):
                while not server["index_path"].is_file():
                    await anyio.sleep(0.05)

    anyio.run(scenario)
    rows = idx_query.list_conversations(server["index_path"])["conversations"]
    assert [row["id"] for row in rows] == [session_id(session_ref("claude_code", "s-made-up"))]


@pytest.mark.parametrize("command", ["ingest", "rebuild"])
def test_a_run_makes_vectors_as_it_is_told_or_else_as_the_config_says(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``embed.auto_index``, as in siftd 0.17: with false there, no text goes to whatever embeds. A value that is
    neither yes nor no sends nothing either, and is said."""
    sent: list[str] = []

    class Counting(ConceptStubEmbedder):
        def embed(self, texts: Sequence[str], role: str = "document") -> Any:
            sent.extend(texts)
            return super().embed(texts, role)

    monkeypatch.setitem(EMBEDDER_BACKENDS, "stub", lambda *_: Counting(identity="stub:concept"))
    cases = [
        (auto, flag, auto != "false" if not flag else flag == "--embed")
        for auto in ("", "true", "false")
        for flag in ("", "--embed", "--no-embed")
    ]
    for nr, (auto, flag, embeds) in enumerate([*cases, ('"sometimes"', "", False)]):
        home = tmp_path / str(nr)
        seed_topic_vault(home / "vault", home / "logs", device="laptop")
        config = home / "config.toml"
        config.write_text('[embed]\nbackend = "stub"\n' + (f"auto_index = {auto}\n" if auto else ""))
        places = [f"--{name}={home / name}" for name in ("vault", "annotations", "vectors", "index")]
        run = [f"--config={config}", *places, f"--legacy-db={home / 'none'}", "--device=laptop", "--json"]
        sent.clear()
        rc, out, err = _siftd(command, *([flag] if flag else []), *run)
        assert rc == 0, err
        done = json.loads(out)
        index = done["index"] if command == "ingest" else done
        assert (bool(sent), index["vectors_embedded"] > 0) == (embeds, embeds), (auto, flag)
        assert index["atlas_status"] == ("ready" if embeds else "empty")
        assert [note["kind"] for note in done["remainder"]] == (["embed-unavailable"] if "some" in auto else [])
        if not embeds:
            assert json.loads(_siftd("ingest", "--embed", *run)[1])["index"]["atlas_status"] == "ready"
            assert {*sent} and len(sent) == len({*sent})


def test_who_does_not_wait_for_the_vectors_is_told_that_some_lack_theirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whoever erases something has none made that were waiting, and a search by meaning says too what it could not go
    by. `siftd ingest` makes them all, and there is nothing more to say. Where it cannot be read what was erased, none
    is made, as what is erased may be among them, and nobody says that nothing is left of it."""
    monkeypatch.setattr(ConceptStubEmbedder, "batch", 1, raising=False)
    monkeypatch.setattr(Making, "LONG", 0.0)
    monkeypatch.setattr(Making, "PORTION", 0.0)
    monkeypatch.setitem(EMBEDDER_BACKENDS, "stub", lambda *_: ConceptStubEmbedder(identity="stub:concept"))
    seed_topic_vault(tmp_path / "vault", tmp_path / "logs", device="laptop")
    (config := tmp_path / "config.toml").write_text('[embed]\nbackend = "stub"\n')
    places = [f"--{name}={tmp_path / name}" for name in ("vault", "annotations", "vectors", "index", "legacy-db")]

    def says(*command: str) -> list[str]:
        rc, out, err = _siftd(*command, f"--config={config}", *places, "--device=laptop", "--json")
        assert rc == 0, err
        return [f"{note['kind']}: {note['note']}" for note in json.loads(out)["remainder"]]

    def later(waiting: str) -> list[str]:
        without = f"embed-later: {waiting} cannot be found by meaning yet, only by words"
        makes = "the next ingest makes the rest of the vectors, and `siftd ingest` makes them now"
        assert says("search", "kubernetes") == [f"{without}: `siftd ingest --embed` makes their vectors"]
        assert says("search", "kubernetes", "--mode", "fts") == []
        return [f"{without}: {makes}"]

    assert says("ingest", "--no-survey") == later("3 conversations")
    with contextlib.closing(idx_schema.open_index_ro(tmp_path / "index")) as conn:
        (waits,) = conn.execute(
            "SELECT doc FROM searchidx_docs WHERE ord NOT IN (SELECT doc FROM searchidx_vrows) LIMIT 1"
        ).fetchone()
    assert says("erase", waits) == later("2 conversations")

    def of_the_doctor() -> list[str]:
        found = json.loads(_siftd("doctor", f"--config={config}", *places, "--device=laptop", "--json")[1])["findings"]
        return [one["note"] for one in found if one["kind"] == "erased-in-index"]

    unread = OSError(errno.EIO, "Input/output error", "/vault/devices/laptop/erasures.jsonl")
    with (
        patch("siftd.index.rebuild.told_to_erase", side_effect=unread),
        patch("siftd.surface.doctor.told_to_erase", side_effect=unread),
    ):
        (without,) = says("ingest")
        (unknown,) = of_the_doctor()
    where = f"{unread.filename}: {unread.strerror}"
    assert without.startswith("embed-unavailable: 2 conversations cannot be found by meaning yet, only by words: what ")
    assert f"what was erased cannot be read ({where})" in without and "nobody can say, as what was erased" in unknown
    assert where in unknown and of_the_doctor() == []
    assert says("ingest") == says("search", "kubernetes") == []


def test_vectors_that_nothing_makes_are_refused_before_a_log_is_taken_in() -> None:
    rc, out, err = _siftd("ingest", "--embed", "--device=laptop")
    assert (rc, out) == (2, "") and "siftd config set embed.backend fastembed" in err and not data_dir().exists()


def test_a_person_sets_up_a_server_for_search_by_meaning_and_hears_what_goes_where(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From the settings to the first search: where the texts go is said before the first is sent and not again, and
    not at all of this machine; what is in the way is a line, and the rest goes on."""
    monkeypatch.setattr("siftd.index.embedder.WAITS", (0.0, 0.0))
    seed_topic_vault(tmp_path / "vault", tmp_path / "logs", device="laptop")
    config = tmp_path / "config.toml"
    places = [f"--{name}={tmp_path / name}" for name in ("vault", "annotations", "index")]
    where = [f"--config={config}", *places, f"--legacy-db={tmp_path / 'none'}", "--device=laptop"]

    def run(*argv: str, vectors: str = "vectors") -> tuple[int, str, str]:
        return _siftd(*argv, *where, f"--vectors={tmp_path / vectors}")

    with EmbeddingServer() as server:
        for key, value in (
            ("backend", "voyage"),
            ("api_key", "hush-hush"),
            ("model", "m"),
            ("dimensions", "8"),
            ("base_url", f"http://0.0.0.0:{server.port}/v1"),  # which is this machine, but not by its name
        ):
            assert _siftd("config", f"--config={config}", "set", f"embed.{key}", value)[0] == 0
        assert "hush" not in _siftd("config", f"--config={config}")[1]

        server.answers = lambda _nr, _asked: (401, {}, b"no such key: hush-hush")
        rc, out, err = run("ingest", "--skip-capture")
        assert rc == 0 and "4 conversations in the index" in out
        assert (
            "4 conversations cannot be found by meaning yet, only by words: m at 0.0.0.0 does not take the key" in out
        )
        sends = "Search by meaning sends the text of every conversation, now and as it comes in, and what is searched"
        assert (
            err.count(sends) == 1 and "for to 0.0.0.0, over http://, where everybody" in err and "hush" not in out + err
        )
        (finding,) = json.loads(run("doctor", "--json")[1])["findings"]
        assert finding["kind"] == "no-vectors" and finding["note"].startswith("4 conversations cannot be found by")

        server.answers = lambda _nr, _asked: None
        rc, out, err = run("ingest", "--skip-capture")
        assert (rc, "4 texts made ready for search by meaning." in out) == (0, True)
        assert len(server.asked) == 2 and {headers["Authorization"] for _, headers, _ in server.asked} == {
            "Bearer hush-hush"
        }
        assert sends not in run("ingest", "--skip-capture")[2] and len(server.asked) == 2
        assert json.loads(run("doctor", "--json")[1])["findings"] == []

        found = json.loads(run("search", "kubernetes", "--json")[1])
        assert (found["mode"], found["remainder"]) == ("hybrid", [])
        server.answers = lambda _nr, _asked: (503, {}, b"")
        found = json.loads(run("search", "kubernetes", "--json")[1])
        (note,) = found["remainder"]
        assert (found["mode"], found["result_count"], "by_words_as" in found) == ("fts", 1, False)
        assert note["note"] == "this went by words, not by meaning: m at 0.0.0.0 fails (HTTP 503)"
        assert run("search", "kubernetes", "--mode", "semantic")[::2] == (
            3,
            "error: search by meaning cannot be had now: m at 0.0.0.0 fails (HTTP 503)\n",
        )

        server.answers = lambda _nr, _asked: None
        config.write_text(f'[embed]\nbackend = "ollama"\nmodel = "m"\nbase_url = "{server.url}"\n')
        rc, _, err = run("ingest", "--skip-capture", vectors="others")
        assert rc == 0 and "sends" not in err


def test_cli_and_faceplate_embedder_wiring_e2e(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI & faceplate E2E: rebuild/ingest/search/atlas, per-Faces single-load lifetime, and config degradation."""
    idx_path = tmp_path / "index.db"
    seed_topic_vault(tmp_path / "vault", tmp_path / "logs", prefix="cc", device="dev-embed")
    base_flags = [
        f"--vault={tmp_path / 'vault'}",
        f"--annotations={tmp_path / 'annotations'}",
        f"--vectors={tmp_path / 'vectors'}",
        f"--index={idx_path}",
        f"--legacy-db={tmp_path / 'no-legacy.db'}",
        "--device=dev-embed",
    ]

    def _run(*args: str, cfg: Path) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        rc = cli_main([*args, *base_flags, f"--config={cfg}"], stdout=out, stderr=err)
        return rc, out.getvalue(), err.getvalue()

    # 1. Configured stub: rebuild, ingest remainder, atlas ready, zero-overlap semantic vs fts
    seen_dl: list[bool] = []
    build_delay = [0.0]

    def _stub_factory(settings: EmbedderSettings, allow_download: bool) -> ConceptStubEmbedder:
        if build_delay[0] > 0:
            time.sleep(build_delay[0])
        seen_dl.append(allow_download)
        return ConceptStubEmbedder(identity=f"stub:{settings.model or 'concept'}")

    monkeypatch.setitem(EMBEDDER_BACKENDS, "stub", _stub_factory)
    stub_cfg = tmp_path / "config.toml"
    stub_cfg.write_text('[embed]\nbackend = "stub"\n', encoding="utf-8")

    rc, out_s, err_s = _run("rebuild", "--no-include-legacy", "--json", cfg=stub_cfg)
    assert rc == 0, err_s
    reb_data = json.loads(out_s)
    assert reb_data["sessions_indexed"] == 4 and reb_data["chunks_with_vectors"] >= 4
    assert reb_data["atlas_status"] == "ready" and reb_data["remainder"] == []
    assert idx_query.get_atlas(idx_path)["status"] == "ready" and seen_dl == [True]

    rc, out_s, err_s = _run("ingest", "--skip-capture", "--no-include-legacy", "--json", cfg=stub_cfg)
    assert rc == 0 and json.loads(out_s)["remainder"] == [], err_s

    rc, out_fts, err_fts = _run("search", "containers orchestration", "--mode", "fts", "--json", cfg=stub_cfg)
    assert rc == 0 and json.loads(out_fts)["result_count"] == 0, err_fts

    rc, out_m, err_m = _run("search", "containers orchestration", "--mode", "semantic", "--json", cfg=stub_cfg)
    assert rc == 0, err_m
    payload = json.loads(out_m)
    assert payload["mode"] == "semantic" and payload["results"][0]["workspace"] == "/work/ops"
    assert payload["remainder"] == [] and seen_dl[-1] is False

    # 2. One build_faces resolves lazily once per config_path (even under concurrency); a second Faces is independent
    seen_dl.clear()
    faces_ctx = _ctx(tmp_path)
    caller = Caller("python", faces_ctx)
    cat, search_op = _op("search", default_ctx=faces_ctx)
    fts_out = to_json(
        faceplate_call(cat, search_op, {"q": "containers orchestration", "mode": "fts"}, source="json", caller=caller)
    )
    assert fts_out["result_count"] == 0 and seen_dl == []

    build_delay[0] = 0.02
    barrier = threading.Barrier(6)
    modes = ("auto", "semantic", "hybrid", "auto", "semantic", "hybrid")
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [
            pool.submit(
                lambda m=m: (
                    barrier.wait(timeout=5),
                    to_json(
                        faceplate_call(
                            cat, search_op, {"q": "containers orchestration", "mode": m}, source="json", caller=caller
                        )
                    ),
                )[1]
            )
            for m in modes
        ]
        conc_results = [f.result() for f in futs]
    build_delay[0] = 0.0
    assert [r["mode"] for r in conc_results] == ["semantic" if mode == "semantic" else "hybrid" for mode in modes]
    assert all(r["results"][0]["workspace"] == "/work/ops" for r in conc_results)
    assert seen_dl == [False]

    cat2, search_op2 = _op("search", default_ctx=faces_ctx)
    sem2 = to_json(
        faceplate_call(
            cat2, search_op2, {"q": "containers orchestration", "mode": "semantic"}, source="json", caller=caller
        )
    )
    assert sem2["mode"] == "semantic" and seen_dl == [False, False]

    # 3. Unconfigured and degraded config states (missing extra & legacy backend degrade rebuild/ingest/auto cleanly)
    monkeypatch.setitem(sys.modules, "fastembed", None)
    unconf = tmp_path / "unconfigured.toml"
    unconf.touch()
    rc_u, out_u, err_u = _run("rebuild", "--no-include-legacy", "--json", cfg=unconf)
    assert rc_u == 0 and json.loads(out_u)["remainder"] == [], err_u
    rc_ua, out_ua, _ = _run("search", "kubernetes", "--mode", "auto", "--json", cfg=unconf)
    assert rc_ua == 0 and json.loads(out_ua)["mode"] == "fts" and json.loads(out_ua)["remainder"] == []
    rc_us, _, err_us = _run("search", "kubernetes", "--mode", "semantic", cfg=unconf)
    assert rc_us == 2 and "siftd config set embed.backend fastembed" in err_us

    for name, raw_toml, snippet in (
        ("missing_extra", '[embed]\nbackend = "fastembed"\n', "embed-local"),
        ("legacy_voyage", '[embed]\nbackend = "voyage"\n', "voyage"),
    ):
        cfg = tmp_path / f"{name}.toml"
        cfg.write_text(raw_toml, encoding="utf-8")
        rc_rb, out_rb, err_rb = _run("rebuild", "--no-include-legacy", "--json", cfg=cfg)
        assert rc_rb == 0, err_rb
        rb_data = json.loads(out_rb)
        assert rb_data["chunks_with_vectors"] == 0 and rb_data["atlas_status"] == "no_index"
        assert rb_data["remainder"][0]["kind"] == "embed-unavailable" and snippet in rb_data["remainder"][0]["note"]
        rc_ing, out_ing, err_ing = _run("ingest", "--skip-capture", "--no-include-legacy", "--json", cfg=cfg)
        assert rc_ing == 0 and json.loads(out_ing)["remainder"][0]["kind"] == "embed-unavailable", err_ing
        rc_auto, out_auto, err_auto = _run("search", "kubernetes", "--mode", "auto", "--json", cfg=cfg)
        assert rc_auto == 0, err_auto
        auto_data = json.loads(out_auto)
        assert auto_data["mode"] == "fts" and auto_data["result_count"] >= 1
        assert auto_data["remainder"][0]["kind"] == "embed-unavailable" and snippet in auto_data["remainder"][0]["note"]
        for mode in ("semantic", "hybrid"):
            rc_m, _, err_m = _run("search", "kubernetes", "--mode", mode, cfg=cfg)
            assert rc_m == 2 and snippet in err_m


@pytest.mark.parametrize(
    ("in_embed", "tables", "old_at"),
    [
        ("", "", "data/siftd/embeddings.db"),
        ('db_path = "{root}/elsewhere/vectors.db"', "", "elsewhere/vectors.db"),
        ("", '[db]\npath = "{root}/moved/siftd.db"', "data/siftd/embeddings.db"),
        ("", '[db]\npath = "{root}/moved/siftd.db"', "moved/embeddings.db"),
    ],
    ids=["beside siftd.db", "embed.db_path", "siftd.db moved away", "both moved"],
)
def test_upgrading_takes_the_old_vectors_over_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, in_embed: str, tables: str, old_at: str
) -> None:
    """``siftd rebuild`` after an upgrade finds embeddings.db where the old release's settings put it, takes what it
    holds, embeds the rest, and prints both counts, or why it took none."""
    for var, name in (("DATA", "data"), ("CONFIG", "config"), ("STATE", "state"), ("CACHE", "cache")):
        monkeypatch.setenv(f"XDG_{var}_HOME", str(tmp_path / name))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setitem(EMBEDDER_BACKENDS, "stub", lambda settings, _dl: ConceptStubEmbedder("stub:concept"))
    config = tmp_path / "config" / "siftd" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text(f'[embed]\nbackend = "stub"\n{in_embed}\n{tables}\n'.replace("{root}", str(tmp_path)))
    seed_topic_vault(tmp_path / "data" / "siftd" / "vault", tmp_path / "logs", prefix="up", device="dev-embed")

    def _run(command: str, vectors: str, *args: str) -> str:
        out, err = io.StringIO(), io.StringIO()
        index = tmp_path / vectors / "index.db"
        index.parent.mkdir()
        flags = [f"--vectors={tmp_path / vectors / 'vectors'}", f"--index={index}", "--device=dev-embed"]
        assert cli_main([command, "--no-atlas", *args, *flags], stdout=out, stderr=err) == 0, err.getvalue()
        return out.getvalue()

    new = json.loads(_run("rebuild", "new", "--json"))
    assert (new["vectors_taken_over"], new["vectors_embedded"], new["remainder"]) == (0, 4, [])

    with idx_schema.open_index_ro(tmp_path / "new" / "index.db") as conn:
        texts = [str(r[0]) for r in conn.execute("SELECT text FROM searchidx_chunks ORDER BY text")]
    old = tmp_path / old_at
    old.parent.mkdir(exist_ok=True)
    with sqlite3.connect(old) as conn:
        conn.execute("CREATE TABLE index_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("CREATE TABLE chunks (id TEXT PRIMARY KEY, text TEXT NOT NULL, embedding BLOB)")
        conn.executemany(
            "INSERT INTO index_meta VALUES (?, ?)", [("backend", "stub"), ("model", "concept"), ("dimension", "8")]
        )
        made = ConceptStubEmbedder().embed(texts[:3])
        conn.executemany(
            "INSERT INTO chunks VALUES (?, ?, ?)", [(t, t, v.tobytes()) for t, v in zip(texts, made, strict=False)]
        )
    conn.close()

    for command, said in (("rebuild", ("--json",)), ("ingest", ("--skip-capture", "--json"))):
        answer = json.loads(_run(command, f"json-{command}", *said))
        counts = answer["index"] if command == "ingest" else answer
        assert (counts["vectors_taken_over"], counts["vectors_embedded"], answer["remainder"]) == (3, 1, [])
        assert counts["chunks_with_vectors"] == 4
    printed = _run("rebuild", "printed")
    said = "4 texts made ready for search by meaning, 3 of them taken over from siftd 0.17."
    assert said in printed and "old-vectors" not in printed
    declined = json.loads(_run("rebuild", "declined", "--no-include-legacy", "--json"))
    assert (declined["vectors_taken_over"], declined["vectors_embedded"], declined["remainder"]) == (0, 4, [])

    old.write_bytes(b"not a database" * 99)
    printed = _run("rebuild", "broken")
    assert "4 texts made ready for search by meaning." in printed
    assert f"! [old-vectors] no vectors were taken from {old}: it could not be read (file is not a database)" in printed


# --- running sessions -----------------------------------------------------------------------------------------

_RUNNING = {
    "claude_code": ("proj/test-session-1.jsonl", "claude_code_minimal.jsonl"),
    "codex_cli": (
        "sessions/rollout-2024-01-15-00000001-0000-0000-0000-000000000001.jsonl",
        "codex_cli_minimal.jsonl",
    ),
    "pi_agent": (
        ".pi/agent/sessions/p/2024-03-10_00000002-0000-0000-0000-000000000002.jsonl",
        "pi_agent_minimal.jsonl",
    ),
    "copilot_cli": ("cop-sess-1/events.jsonl", "copilot_cli_minimal.jsonl"),
    "aider": ("proj/.aider.chat.history.md", ".aider.chat.history.md"),
    "pi_roam": ("default/workers/roam/store.sqlite", ""),
}


def _running(tmp_path: Path, name: str) -> tuple[Path, LiveDesk]:
    """One harness's fixture as a log that is running now, and a desk that watches it."""
    where, fixture = _RUNNING[name]
    log = tmp_path / "session-state" / where
    if fixture:
        log.parent.mkdir(parents=True)
        shutil.copyfile(FIXTURES / fixture, log)
    else:
        roam = RoamSession(log.parents[1], log.parent.name)
        roam.ask(1, "How many trays are there?")
        roam.answer(1, "Twelve.")
    board = LiveBoard(HARNESSES, roots={name: [tmp_path / "session-state"]}, look_every=0.0, walk_every=0.0)
    return log, LiveDesk(board)


@pytest.mark.parametrize("name", sorted(_RUNNING))
def test_live_session_is_answered_exactly_as_the_index_answers_it(tmp_path: Path, name: str) -> None:
    """The page joins the two by id and reads both with one reader: same id, same payload, same tokens."""
    log, desk = _running(tmp_path, name)
    vault = Vault(tmp_path / "vault", "laptop")
    capture_vault.capture_source(vault, next(h for h in HARNESSES if h.name == name), log, force=True)
    index = tmp_path / "index.db"
    idx_rebuild.rebuild_index(index_path=index, vault_dir=tmp_path / "vault", build_atlas=False)

    asked: dict[str, Any] = {"include_thinking": True, "include_tool_content": True, "visible": frozenset({"metrics"})}
    held = {c["id"]: c for c in idx_query.list_conversations(index)["conversations"]}
    archive = Archive(index, tmp_path / "tags", "laptop")
    live = {s["id"]: s for s in desk.sessions(archive=archive)["sessions"]}
    for sid in held:  # Aider's file holds two sessions; only the later one can be running.
        told = desk.conversation(sid, **asked, archive=archive)
        assert told is not None and "git_remote" in told["conversation"]
        del told["conversation"]["git_remote"]
        assert told == idx_query.get_conversation_detail(index, sid, **asked)
    assert len(live) == 1 and live.keys() <= held.keys()
    for sid, row in live.items():
        assert (row["tokens"], row["turns"]) == (held[sid]["tokens"], held[sid]["prompts"])
        assert [row[k] for k in ("model", "workspace", "project")] == [
            held[sid][k] for k in ("model", "workspace", "project")
        ]


@pytest.mark.parametrize(
    ("named", "title"),
    [
        ([], "Survey the adapters, then report"),
        ([{"type": "ai-title", "aiTitle": "Adapter  survey"}], "Adapter survey"),
        (
            [{"type": "custom-title", "customTitle": "Mine " * 50}, {"type": "ai-title", "aiTitle": "Adapter survey"}],
            "Mine " * 31 + "Mine…",
        ),
    ],
)
def test_a_running_session_goes_by_the_title_the_listing_gives_it(
    tmp_path: Path, named: list[dict[str, str]], title: str
) -> None:
    """Both say what the person asked, whatever the harness wrote before it and however it splits a prompt."""
    log, desk = _running(tmp_path, "claude_code")
    first, *rest = log.read_text(encoding="utf-8").splitlines()

    def user(n: int, *texts: str) -> str:
        line = json.loads(first) | {"uuid": f"before-{n}"}
        line["message"] = {"role": "user", "content": [{"type": "text", "text": t} for t in texts]}
        return json.dumps(line)

    spoken = [
        user(1, "<command-name>/clear</command-name>"),
        user(2, "<local-command-stdout></local-command-stdout>"),
        user(3, "<system-reminder>Today is Tuesday</system-reminder>", "Survey the adapters, then report"),
    ]
    log.write_text("\n".join([*spoken, *map(json.dumps, named), first, *rest]) + "\n", encoding="utf-8")
    vault = Vault(tmp_path / "vault", "laptop")
    capture_vault.capture_source(vault, next(h for h in HARNESSES if h.name == "claude_code"), log, force=True)
    index = tmp_path / "index.db"
    idx_rebuild.rebuild_index(index_path=index, vault_dir=tmp_path / "vault", build_atlas=False)
    (held,) = idx_query.list_conversations(index, visible=frozenset({"opening"}))["conversations"]
    (row,) = desk.sessions()["sessions"]
    assert (row["title"], held["title"], held["opening"]) == (title, title, "Survey the adapters, then report")
    for opened in (desk.conversation(row["id"]), idx_query.get_conversation_detail(index, held["id"])):
        assert opened is not None and opened["conversation"]["title"] == row["title"]
        export = render.render_markdown(opened)
        assert export.startswith(f"# {row['title']}\n") and f"- **Workspace:** {held['workspace']}\n" in export


@pytest.mark.parametrize(
    ("name", "written", "said"),
    [
        (
            "claude_code",
            "<task-notification>\n<task-id>t</task-id>\n<summary>Background command\n'make' done</summary>",
            "Background command 'make' done",
        ),
        ("claude_code", "<system-reminder>\nBe brief.\n</system-reminder>", "system reminder"),
        ("claude_code", "Your last reply was cut off.\nGo on.", "Your last reply was cut off."),
        ("codex_cli", "# AGENTS.md instructions for /w\n\nRules.", "AGENTS.md"),
        ("codex_cli", "<environment_context>\n<cwd>/w</cwd>", "environment context"),
    ],
)
def test_a_turn_nobody_typed_is_counted_and_says_what_the_harness_wrote(
    tmp_path: Path, name: str, written: str, said: str
) -> None:
    """A harness prompts too (a background task's notice), often with no reply: no turn is missing, and it says why
    nothing was asked. The archive and the log say the same."""
    log, _desk = _running(tmp_path, name)
    at = "2024-01-15T10:02:00Z"
    typed = {"role": "user", "content": "And now?"}
    if name == "claude_code":
        lines = [
            {"type": "user", "timestamp": at, "message": {"role": "user", "content": written}, "isMeta": True},
            {"type": "user", "timestamp": at, "message": typed},
        ]
    else:
        lines = [
            {"type": "response_item", "timestamp": at, "payload": {"type": "message", **m}}
            for m in ({"role": "user", "content": [{"type": "input_text", "text": written}]}, typed)
        ]
    with log.open("a", encoding="utf-8") as f:
        f.writelines(json.dumps(line) + "\n" for line in lines)
    vault = Vault(tmp_path / "vault", "laptop")
    capture_vault.capture_source(vault, next(h for h in HARNESSES if h.name == name), log, force=True)
    index = tmp_path / "index.db"
    idx_rebuild.rebuild_index(index_path=index, vault_dir=tmp_path / "vault", build_atlas=False)
    desk = LiveDesk(LiveBoard(HARNESSES, roots={name: [tmp_path / "session-state"]}, look_every=0.0, walk_every=0.0))
    (row,) = desk.sessions()["sessions"]
    for detail in (desk.conversation(row["id"]), idx_query.get_conversation_detail(index, row["id"])):
        assert detail is not None
        turns = detail["conversation"]["turns"]
        assert len(turns) == row["turns"]
        assert [(t["prompt"], t.get("injected"), len(t["narrative"])) for t in turns[-2:]] == [
            (None, said, 0),
            ("And now?", None, 0),
        ]


def test_open_live_session_grows_with_its_log_and_answers_its_calls(tmp_path: Path) -> None:
    log, desk = _running(tmp_path, "claude_code")
    (row,) = desk.sessions()["sessions"]
    assert row["title"] == "Hello, read the README"
    before = desk.conversation(row["id"], include_tool_content=True)
    assert before is not None
    turns = before["conversation"]["turns"]

    more = {
        "type": "assistant",
        "sessionId": "test-session-1",
        "timestamp": "2024-01-15T10:01:00Z",
        "message": {
            "role": "assistant",
            "id": "m9",
            "model": "claude-3-opus-20240229",
            "stop_reason": "tool_use",
            "content": [{"type": "tool_use", "id": "tool-009", "name": "Bash", "input": {"command": "make test"}}],
        },
    }
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "custom-title", "customTitle": "Mine", "sessionId": "test-session-1"}) + "\n")
        f.write(json.dumps(more) + "\n")
    (grown,) = desk.sessions()["sessions"]
    assert grown["rev"] != row["rev"] and grown["title"] == "Mine"
    assert (grown["state"], grown["tool"]) == ("working", {"name": "Bash", "input": "make test"})
    after = desk.conversation(row["id"], include_tool_content=True)
    assert after is not None and len(after["conversation"]["turns"]) == len(turns)
    event = desk.event(after["conversation"]["turns"][-1]["narrative"][-1]["tool_call_id"])
    assert event is not None and event["external_id"] == "tool-009"

    by_program = {"type": "user", "timestamp": "2024-01-15T10:03:00Z", "entrypoint": "sdk-cli"}
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps({**by_program, "message": {"role": "user", "content": "And this."}}) + "\n")
    (asked,) = desk.sessions()["sessions"]
    assert "headless" not in grown and asked["headless"] is True

    log.unlink()
    assert desk.sessions()["sessions"] == [] and desk.conversation(row["id"]) is None


def test_a_script_s_run_is_titled_alike_live_and_archived_and_unanswered_only_once_it_is_over(tmp_path: Path) -> None:
    """Claude Code marks a prompt given by a program as one nobody typed. It names the run all the same; and while the
    run goes on, its answer may be on the way."""
    log = tmp_path / "logs" / "proj" / "run-1.jsonl"
    log.parent.mkdir(parents=True)
    prompt = {"type": "user", "sessionId": "run-1", "timestamp": "2024-01-15T10:00:00Z", "promptSource": "sdk"}
    log.write_text(json.dumps({**prompt, "message": {"role": "user", "content": "Review the diff"}}) + "\n")
    vault = Vault(tmp_path / "vault", "laptop")
    capture_vault.capture_source(vault, next(h for h in HARNESSES if h.name == "claude_code"), log, force=True)
    index = tmp_path / "index.db"
    idx_rebuild.rebuild_index(index_path=index, vault_dir=tmp_path / "vault", build_atlas=False)
    desk = LiveDesk(LiveBoard(HARNESSES, roots={"claude_code": [tmp_path / "logs"]}))
    (row,) = desk.sessions()["sessions"]
    running, archived = desk.conversation(row["id"]), idx_query.get_conversation_detail(index, row["id"])
    assert running is not None and archived is not None
    assert {row["title"], *(d["conversation"]["title"] for d in (running, archived))} == {"Review the diff"}
    assert (running["conversation"]["tags"], archived["conversation"]["tags"]) == ([], ["siftd:unanswered"])


def test_a_list_leaves_out_what_is_set_aside_and_says_how_many(tmp_path: Path) -> None:
    """Whatever is asked, those listed and those counted are together all that it matches, unless they are asked for."""
    store = ["--index", str(tmp_path / "index.db"), "--vectors", str(tmp_path / "vectors")]
    store += [part for name in ("vault", "annotations") for part in (f"--{name}", str(tmp_path / name))]
    opens = {"asked": "Fix the lock", "warm": "Warmup", "left": "Fix the lock, please"}
    for name, words in opens.items():
        log = tmp_path / f"{name}.jsonl"
        asked = {"type": "user", "uuid": "u", "sessionId": name, "timestamp": "2026-12-08T13:00:00Z", "cwd": "/w/p"}
        said = {"type": "assistant", "uuid": "a", "sessionId": name, "timestamp": "2026-12-08T13:00:01Z"}
        turns = [{**asked, "message": {"role": "user", "content": words}}] + [
            {**said, "message": {"role": "assistant", "content": [{"type": "text", "text": "Done"}]}}
        ] * (name != "left")
        log.write_text("".join(json.dumps(turn) + "\n" for turn in turns))
        assert _siftd("capture", "--path", str(log), "--force", "--quiet", *store)[0] == 0
    assert _siftd("ingest", "--skip-capture", "--no-atlas", "--quiet", *store) == (0, "", "")

    def listed(*asks: str) -> tuple[set[str], int]:
        answer = json.loads(_siftd("query", "--json", *asks, *store)[1])
        aside = sum(note["count"] for note in answer["remainder"] if note["kind"] == "set-aside")
        return {row["id"] for row in answer["conversations"]}, aside

    everything, none = listed("--set-aside")
    assert (len(everything), none) == (3, 0)
    for asks, kept, counted in (
        ((), 1, 2),
        (("-n", "1"), 1, 2),
        (("-w", "nowhere"), 0, 0),
        (("-s", "lock"), 1, 1),
        (("-t", "siftd:warmup"), 1, 0),
        (("-t", "siftd:"), 2, 0),
        (("-t", "shell:"), 0, 0),
    ):
        ids, aside = listed(*asks)
        assert (len(ids), aside) == (kept, counted), asks
        assert len(listed(*asks, "--set-aside")[0]) == (1 if "-n" in asks else kept + counted), asks
    assert "2 set aside" in _siftd("query", *store)[1] and "set aside" not in _siftd("query", "--set-aside", *store)[1]


def test_a_call_says_which_agent_it_sent_only_where_the_log_does(tmp_path: Path) -> None:
    """The page's key from a call to the agent opens what the log ties to it, and nothing guessed: the agent the call
    names in what it gave back, else the only one with the only such task. The archive and the log say the same."""
    logs = tmp_path / "session-state" / "proj"
    top = {"sessionId": "S", "timestamp": "2024-01-15T10:00:00Z", "cwd": "/w"}
    model = {"role": "assistant", "id": "m1", "model": "claude-3-opus-20240229"}

    def write(path: Path, *messages: dict[str, Any], **more: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps({**top, **more, "type": m["role"], "message": m}) for m in messages]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    mend = "Mend it, " + "whatever it takes, " * 12  # Longer than is kept of a task.
    tasks = {
        "named": "Read it",  # Its answer names a1, whose task is another's too.
        "told": mend,  # No id anywhere: a2 is the only one with this task.
        "twin": "Read it",  # No id; a1 is taken, so a3 is the only one left with it.
        "either": "Try it",  # Two agents have it, and nothing says which.
        "gone": "Drop it",  # Names an agent there is no log of.
        "mute": "Wait",  # Names one with nothing in its log, which the archive leaves out.
    }
    answers = {"named": "It is\nread.\nagentId: a1 (to go on)", "gone": "agentId: a9", "mute": "agentId: a6"}
    sent = [{"type": "tool_use", "id": c, "name": "Task", "input": {"description": t}} for c, t in tasks.items()]
    given = [{"type": "tool_result", "tool_use_id": c, "content": a} for c, a in answers.items()]
    write(
        logs / "S.jsonl",
        {"role": "user", "content": "Go."},
        {**model, "content": sent},
        {"role": "user", "content": given},
    )
    agents = {"a1": "Read it", "a2": mend, "a3": "Read it", "a4": "Try it", "a5": "Try it"}
    for agent, task in agents.items():
        log = logs / "S" / "subagents" / f"agent-{agent}.jsonl"
        write(log, {"role": "user", "content": "Go on."}, {**model, "content": "Done."}, agentId=agent)
        log.with_suffix(".meta.json").write_text(json.dumps({"agentType": "Explore", "description": task}))
    write(
        logs / "S" / "subagents" / "agent-a6.jsonl",
        {"role": "user", "content": "<command-name>/clear</command-name>"},
        agentId="a6",
    )

    vault = Vault(tmp_path / "vault", "laptop")
    claude = next(h for h in HARNESSES if h.name == "claude_code")
    for log in logs.rglob("*.jsonl"):
        capture_vault.capture_source(vault, claude, log, force=True)
    index = tmp_path / "index.db"
    built = idx_rebuild.rebuild_index(index_path=index, vault_dir=tmp_path / "vault", build_atlas=False)
    assert (built.sessions_indexed, built.not_indexed) == (1 + len(agents), {"commands": 1})
    ids = {a: session_id(session_ref("claude_code", f"S.{a}")) for a in (*agents, "a6", "a9")}
    parent = session_id(session_ref("claude_code", "S"))

    def told(detail: dict[str, Any] | None) -> dict[str, str | None]:
        assert detail is not None
        calls = [b for t in detail["conversation"]["turns"] for b in t["narrative"] if b["type"] == "tool_call"]
        return {c: b.get("agent_id") for c, b in zip(tasks, calls, strict=True)}

    known = {"named": ids["a1"], "told": ids["a2"], "twin": ids["a3"], "either": None, "gone": None, "mute": None}
    asked: dict[str, Any] = {"include_tool_content": True}
    assert told(idx_query.get_conversation_detail(index, parent, **asked)) == known
    server = mcp_server.build_mcp_server(index_path=index)
    sent_out = anyio.run(server.call_tool, "show", {"id": ids["a1"]}).structuredContent["conversation"]
    assert sent_out["sent_by"] == parent
    said = anyio.run(server.call_tool, "show", {"id": parent, "tools": "calls"}).structuredContent["turns"][0]["said"]
    assert [ids["a1"] in call for call in said] == [True, False, False, False, False, False]
    desk = LiveDesk(
        LiveBoard(HARNESSES, roots={"claude_code": [tmp_path / "session-state"]}, look_every=0.0, walk_every=0.0)
    )
    # A log says whom its call names, archived or not; the page looks for that one before it offers it.
    assert told(desk.conversation(parent, **asked)) == {**known, "gone": ids["a9"], "mute": ids["a6"]}
    # On a server ada's call sent ada's agent, though the server ran the same session.
    accounts = tmp_path / "accounts"
    shutil.copytree(tmp_path / "vault", account_dirs(accounts, "ada")[0])
    pool = tmp_path / "pool.db"
    idx_rebuild.rebuild_index(index_path=pool, vault_dir=tmp_path / "vault", accounts_dir=accounts, build_atlas=False)
    refs = {i: session_ref("claude_code", f"S.{a}") for a, i in ids.items()}
    hers = {c: i and session_id(refs[i], account="ada") for c, i in known.items()}
    assert told(idx_query.get_conversation_detail(pool, parent, **asked)) == known
    asked_for = session_id(session_ref("claude_code", "S"), account="ada")
    assert told(idx_query.get_conversation_detail(pool, asked_for, **asked)) == hers
    # Each agent goes by its task, running and archived, and not by the words it was sent out with.
    running = {row["id"]: row["title"] for row in desk.sessions()["sessions"] if row["id"] != ids["a6"]}
    listed = idx_query.list_conversations(index, visible=frozenset({"opening"}))["conversations"]
    assert running == {row["id"]: row["title"] for row in listed}
    assert running[ids["a1"]] == "Read it" and running[ids["a2"]].startswith("Mend it, whatever")


@pytest.mark.parametrize(
    ("harness", "stored", "named"),
    [
        ("claude_code", {"content": [{"type": "text", "text": "Sent.\nagentId: a88f3 (internal)"}]}, "top.a88f3"),
        ("codex_cli", {"output": json.dumps({"agent_id": "019e-26d9", "nickname": "Mencius"})}, "019e-26d9"),
        ("antigravity_cli", {"output": 'Created:\n{\n  "conversationId": "1d5d-0332"'}, "1d5d-0332"),
        ("codex_cli", {"output": json.dumps({"task_name": "/root/review"})}, None),
    ],
)
def test_an_agent_is_named_as_its_harness_writes_it(harness: str, stored: dict[str, Any], named: str | None) -> None:
    """An agent's own agents are logged with the session at the top, so that is where Claude Code's is looked for."""
    call = SpawnCall("e", None, "", json.dumps(stored))
    for account in (None, "ada"):
        ids = {session_id(session_ref(harness, named), account=account)} if named else set()
        sid = "top.a1" if harness == "claude_code" else "top"
        assert agents_named(call, harness=harness, sid=sid, account=account) == ids


# --- What an agent reads in a shell ------------------------------------------

_Did = tuple[str, str | None]  # what was replied, and the command that was run with it, or `Edit FILE`


def _worked(path: Path, sid: str, began: datetime, turns: list[tuple[str, list[_Did]]]) -> None:
    """Write the log of a session of Claude Code in /home/robin/code/tidepool, an hour a turn."""
    head = {"sessionId": sid, "cwd": "/home/robin/code/tidepool"}
    rows: list[dict[str, Any]] = []

    def row(kind: str, turn: int, content: list[dict[str, Any]]) -> None:
        at = (began + timedelta(hours=turn, seconds=len(rows))).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows.append({**head, "type": kind, "uuid": f"{len(rows)}", "timestamp": at})
        rows[-1]["message"] = {"role": kind, "content": content, "model": "claude-opus-5-5"}

    for turn, (asked, replies) in enumerate(turns):
        row("user", turn, [{"type": "text", "text": asked}])
        for said, command in replies:
            call: dict[str, Any] = {"type": "tool_use", "id": f"t{len(rows)}"}
            if command and command.startswith("Edit "):
                file = f"{head['cwd']}/{command.removeprefix('Edit ')}"
                call |= {"name": "Edit", "input": {"file_path": file, "old_string": "1", "new_string": "2"}}
            else:
                call |= {"name": "Bash", "input": {"command": command}}
            row("assistant", turn, [{"type": "text", "text": said}, *([call] if command else [])])
            if command:
                row("user", turn, [{"type": "tool_result", "tool_use_id": call["id"], "content": f"ran {command}"}])
    path.write_text("".join(json.dumps(line) + "\n" for line in rows))


_CHATTER = "All tests pass, and the one that I added fails without the change. "
_DECIDED = "Then SQLite it is: tidepool runs on one machine, and nobody should look after a database server."


@pytest.fixture
def tidepool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], dict[str, str]]:
    """The options that name an archive of four sessions, and the ID of each: one that decides something in its turn 7
    of 0 to 11, one that only looked that up in siftd, one that did so and then worked on, in 80 replies to one
    prompt, and a short one that began late in the evening of December 15 where this machine is, and ended after
    midnight."""
    monkeypatch.setenv("TZ", "America/Chicago")
    small: list[tuple[str, list[_Did]]] = [
        (f"Go on with part {n}.", [(_CHATTER * 12, "cargo test")]) for n in range(12)
    ]
    small[6] = ("Do we stand up Postgres for the queue, or stay on SQLite?", [("Is a second machine planned?", None)])
    small[7] = ("No, one box.", [(_DECIDED, "cat > docs/queue.md")])
    small[8] = ("Go on with part 8.", [(_CHATTER * 12, "Edit core/retry.py")])
    looked = "I searched siftd: the queue is in SQLite and not in Postgres, by a decision about one machine."
    found = "Found it: the server closes a silent upload after 90 seconds."
    steps: list[_Did] = [(f"Step {n}. {_CHATTER * 2}", "cargo test") for n in range(80)]
    steps[0], steps[40] = ("I look that up.", "siftd search queue sqlite postgres"), (found, None)
    sessions = {
        "decided": (datetime(2026, 12, 1, 15), small),
        "looked": (
            datetime(2026, 12, 9, 15),
            [("Is the queue in SQLite or Postgres?", [(looked, "siftd search queue")])],
        ),
        "long": (datetime(2026, 12, 10, 15), [("Resume uploads. Why did we choose SQLite for the queue?", steps)]),
        "late": (
            datetime(2026, 12, 16, 4, 30),
            [("The heartbeat is late.", [("It has its own thread now.", None)]), ("Go on.", []), ("And?", [])],
        ),
    }
    store = ["--index", str(tmp_path / "index.db"), "--vectors", str(tmp_path / "vectors")]
    store += [part for name in ("vault", "annotations") for part in (f"--{name}", str(tmp_path / name))]
    store += ["--legacy-db", str(tmp_path / "siftd.db")]
    for sid, (began, turns) in sessions.items():
        log = tmp_path / f"{sid}.jsonl"
        _worked(log, sid, began, turns)
        assert _siftd("capture", "--path", str(log), "--force", "--quiet", *store)[0] == 0
    assert _siftd("ingest", "--skip-capture", "--no-atlas", "--quiet", *store) == (0, "", "")
    return store, {sid: session_id(session_ref("claude_code", sid))[:12] for sid in sessions}


def test_a_hit_says_when_and_where_and_the_command_that_reads_on(tidepool: tuple[list[str], dict[str, str]]) -> None:
    """What `search` prints can be typed as it stands: the ID, and the turn by the number `show` heads it with."""
    store, ids = tidepool
    asked = ("queue", "postgres")
    code, out, _ = _siftd("search", *asked, *store)
    lines = out.splitlines()
    assert (code, lines[0]) == (0, f"{ids['decided']}  2026-12-01  tidepool  turn 6")
    assert "Do we stand up Postgres for the queue" in lines[1] and ">>>" not in out
    assert lines[2] == "  > Is a second machine planned?"
    read_on = next(line for line in lines if line.startswith("Read on: "))
    assert read_on == f"Read on: siftd show {ids['decided']} --at-turn 6"
    _, shown, _ = _siftd(*shlex.split(read_on.partition("siftd ")[2]), *store)
    assert [line for line in shown.splitlines() if line.startswith("## ")] == ["## Turn 5", "## Turn 6", "## Turn 7"]
    assert _DECIDED in shown and "Started: 2026-12-01 09:00" in shown and "Turns: 5 to 7, of 0 to 11" in shown
    marked = _siftd("search", "queue", "postgres", "--md", *store)[1]
    assert f"1. `{ids['decided']}` 2026-12-01  tidepool  turn 6" in marked and "**Postgres**" in marked
    heads = [line for line in lines if line.startswith("s_")]
    assert [head[:12] for head in heads] == [ids["decided"], ids["looked"]] and "-n 20 shows them too" in out
    heads = [line for line in _siftd("search", "-n", "20", *asked, *store)[1].splitlines() if line.startswith("s_")]
    assert ids["long"] in [head[:12] for head in heads if head.endswith("not all of the words")]
    alone = _siftd("search", "heartbeat", "postgres", *store)[1]
    assert ids["late"] in alone and ids["decided"] in alone, "where none has all of the words, some are something"


def test_nothing_found_says_first_what_is_not_taken_in(tidepool: tuple[list[str], dict[str, str]]) -> None:
    """ "Not here yet" is not "never": what may still be in a log on this machine is said before any other words are
    asked for, and a session that has just gone on is read by the ID that `peek` lists it with."""
    store, _ = tidepool
    assert "Every log on this machine is taken in. Only what was asked" in _siftd("search", "zebra", *store)[1]
    log = Path("~/.claude/projects/larder/live.jsonl").expanduser()
    log.parent.mkdir(parents=True)
    five_minutes_ago = datetime.now(UTC) - timedelta(minutes=5)
    _worked(log, "live", five_minutes_ago, [("Look for a zebra.", [("There is none.", None)])])
    assert "taken in but 1 still being written (`siftd peek`)." in _siftd("search", "zebra", *store)[1]
    listed = _siftd("peek")[1].splitlines()[1]
    assert re.search(r" [45] min ago ", listed), "by its last message, and not by its file, which is written to now"
    code, shown, _ = _siftd("show", listed[:12], *store)
    peeked = re.sub(r"\d+ min", "", _siftd("peek", listed[:12])[1])  # a minute may have gone by
    assert code == 0 and re.sub(r"\d+ min", "", shown).startswith(peeked) and "There is none." in shown
    assert "not in the index yet" in shown.splitlines()[-1]
    for command in ("peek", "show"):
        assert "There is none." in _siftd(command, listed[:12], "--md", *(store if command == "show" else []))[1]
    assert _siftd("show", "s_nobody", *store) == (1, "", "error: conversation not found: s_nobody\n")

    an_hour_ago = time.time() - 3600
    os.utime(log, (an_hour_ago, an_hour_ago))
    for asked in (("search", "zebra"), ("query", "-t", "review")):
        assert "Nothing found, but 1 log on this machine says more" in _siftd(*asked, *store)[1]
    assert _siftd("ingest", "--no-atlas", "--quiet", *store)[0] == 0
    assert listed[:12] in _siftd("search", "zebra", *store)[1]
    assert "Every log on this machine is taken in." in _siftd("query", "-t", "review", *store)[1]


def test_nothing_found_says_what_is_captured_and_not_in_the_index(
    tidepool: tuple[list[str], dict[str, str]], over_mcp: Callable[..., Any], tmp_path: Path
) -> None:
    """A capture alone, an ingest that fails after it, another vault, and a log that nobody can read: none of them is
    "every log is taken in", nor once something else was written into the index. Nor is an index that a newer siftd
    made, which stays as it is until somebody does something about it."""
    store, ids = tidepool
    folder, before = Path("~/.claude/projects/larder").expanduser(), datetime.now(UTC) - timedelta(hours=1)
    folder.mkdir(parents=True)

    def goes_on(sid: str, *said: str) -> None:
        _worked(folder / f"{sid}.jsonl", sid, before, [(words, [("I see.", None)]) for words in said])
        os.utime(folder / f"{sid}.jsonl", (before.timestamp(),) * 2)

    def told(*given: str) -> str:
        answer = _siftd("search", "zebra", *(given or store))[1]
        assert answer.startswith("Nothing found") and answer.count("\n") == 1
        return answer

    def told_over_mcp() -> dict[str, Any]:
        (note,) = over_mcp("search", q="zebra")["remainder"]
        return note

    goes_on("striped", "Look for one.")
    assert _siftd("capture", "--quiet", *store)[0] == 0
    behind = "Nothing found, but 1 log is captured and not in the index: `siftd ingest`, then ask again."
    assert told().startswith(behind)
    assert _siftd("tag", ids["late"], "review", *store)[0] == 0 and told().startswith(behind)
    assert (note := told_over_mcp())["kind"] == "not-taken-in" and "1 captured and not in the index." in note["note"]
    goes_on("spotted", "And for another.")
    assert "1 log on this machine says more than siftd has taken in and 1 log is captured and not in" in told()
    assert "machine: 1 new or grown, 1 captured and not in the index." in told_over_mcp()["note"]
    assert _siftd("ingest", "--no-atlas", "--quiet", *store)[0] == 0
    assert "Every log on this machine is taken in. Only" in told() and not over_mcp("search", q="zebra")["remainder"]

    goes_on("striped", "Look for one.", "Is that a zebra?")
    with patch("siftd.index.update.update_index", side_effect=IndexBusyError("index database is busy")):
        assert _siftd("ingest", "--no-atlas", "--quiet", *store)[0] != 0
    assert told().startswith(behind)
    others = [str(tmp_path / "elsewhere") if part == str(tmp_path / "vault") else part for part in store]
    assert _siftd("capture", "--quiet", *others)[0] == 0
    assert told(*others).startswith(behind), "that is another vault, with the one log as the index has it"
    assert _siftd("ingest", "--no-atlas", "--quiet", *store)[0] == 0
    assert "Is that a zebra?" in _siftd("search", "zebra", *store)[1]

    assert _siftd("erase", session_id(session_ref("claude_code", "striped")), *store)[0] == 0
    goes_on("torn", "half \ud800")
    assert _siftd("ingest", "--no-atlas", "--quiet", *store)[0] == 0
    assert "is taken in but 1 that cannot be read (`siftd doctor`)." in told()
    assert "machine: 1 that cannot be read." in told_over_mcp()["note"]

    with contextlib.closing(sqlite3.connect(tmp_path / "index.db")) as conn, conn:
        conn.execute("UPDATE index_meta SET value = '99' WHERE key = 'fold_version'")
    stands_still = "the index was made with a newer siftd, and nothing new comes into it"
    assert told().startswith(f"Nothing found, but {stands_still}: `siftd upgrade`, or `siftd rebuild`, which makes it")
    assert (note := told_over_mcp())["kind"] == "index-newer" and note["note"].startswith(stands_still)
    assert _siftd("rebuild", "--no-atlas", "--quiet", *store)[0] == 0
    assert "is taken in but 1 that cannot be read" in told()


def test_what_was_only_looked_up_in_siftd_stands_behind_what_was_said(
    tidepool: tuple[list[str], dict[str, str]],
) -> None:
    """A turn that did little but search siftd says again what it found. One that looked something up and then went to
    work is about the work, and stands where it would."""
    store, ids = tidepool
    _, out, _ = _siftd("search", "queue", "sqlite", *store)
    heads = [line for line in out.splitlines() if line.startswith("s_")]
    assert [head[:12] for head in heads][-1] == ids["looked"] and len(heads) == 3
    assert [head.endswith("searched siftd") for head in heads] == [False, False, True]
    assert ids["looked"] not in _siftd("search", "-n", "2", "queue", "sqlite", *store)[1]
    rows = json.loads(_siftd("search", "queue", "sqlite", "--json", *store)[1])["results"]
    assert [row.get("searched_siftd", False) for row in rows] == [False, False, True]


def test_show_prints_a_long_conversation_as_its_outline(tidepool: tuple[list[str], dict[str, str]]) -> None:
    store, ids = tidepool
    whole, brief = (_siftd("show", ids["decided"], *more, *store)[1] for more in (("--full",), ()))
    assert _CHATTER.strip() in whole and "## Turn 11" in whole and len(brief) * 3 < len(whole)
    assert " 7  No, one box." in brief and f"> {_DECIDED}" in brief and "--at-turn N" in brief
    assert "## Turn 0" in _siftd("show", ids["late"], *store)[1], "a short one is printed whole"

    # One prompt and 80 replies: around some words, the reply that says them and those beside it.
    _, part, _ = _siftd("show", ids["long"], "--around", "silent upload", *store)
    assert all(said in part for said in ("I look that up.", "Step 39.", "after 90 seconds", "Step 41.", "Step 79."))
    assert (
        "Step 38." not in part and "[…38 replies left out]" in part and "[79 tool calls]" in part and "--full" in part
    )
    assert "Turn 0" in _siftd("show", ids["long"], *store)[1], "one turn has no outline that says enough"
    _, part, _ = _siftd("show", ids["long"], "--around", "upload silent", "--tools", *store)
    assert "after 90 seconds" in part and "[…38 replies and 39 tool calls left out]" in part


@pytest.mark.parametrize(
    ("asked", "shown"),
    [
        (("--at-turn", "0"), [0, 1]),
        (("--at-turn", "7", "--turns", "-2:+1"), [5, 6, 7, 8]),
        (("--at-turn", "7", "--turns", "0:0"), [7]),
        (("--around", "one machine"), [6, 7, 8]),
        (("--from-end",), [9, 10, 11]),
        (("--from-end", "--turns", "-1:0"), [10, 11]),
        (("--turns", "3:4"), [3, 4]),
        (("--turns", "10:"), [10, 11]),
        (("--turns", "-2:"), [10, 11]),
        (("--at-turn", "12"), "turns 0 to 11"),
        (("--turns", "20:30"), "0 to 11"),
        (("--turns", "5"), "A:B"),
        (("--turns", "-3:-1"), "say which"),
        (("--at-turn", "3", "--from-end"), "give one of them"),
    ],
)
def test_show_takes_the_turns_it_is_asked_for(
    tidepool: tuple[list[str], dict[str, str]], asked: tuple[str, ...], shown: list[int] | str
) -> None:
    store, ids = tidepool
    code, out, err = _siftd("show", ids["decided"], *asked, *store)
    if isinstance(shown, str):
        assert (code, out) == (2, "") and shown in err
    else:
        assert [int(n) for n in re.findall(r"^## Turn (\d+)$", out, re.MULTILINE)] == shown
        turns = json.loads(_siftd("show", ids["decided"], *asked, "--json", *store)[1])["conversation"]["turns"]
        assert [turn["turn"] for turn in turns] == shown


def test_show_takes_the_id_of_an_event_for_the_turn_it_is_in(tidepool: tuple[list[str], dict[str, str]]) -> None:
    store, ids = tidepool
    with contextlib.closing(sqlite3.connect(store[1])) as conn:
        find = "SELECT id FROM events WHERE session_id LIKE ? || '%' AND turn = 7 AND kind = ?"
        for kind in ("prompt", "response", "tool_call"):
            ((event,),) = conn.execute(find, (ids["decided"], kind))
            for asked in (event, event[:14]):
                shown = _siftd("show", asked, *store)
                assert shown[0] == 0 and shown == _siftd("show", ids["decided"], "--at-turn", "7", *store)
            for turns in ((), ("--turns", "0:2")):
                by_turn = _siftd("show", ids["decided"], "--at-turn", "7", *turns, "--json", *store)
                assert _siftd("show", event, *turns, "--json", *store) == by_turn
        code, _, err = _siftd("show", event, "--from-end", *store)
    assert code == 2 and "in turn 7 of" in err


def test_a_list_says_what_each_was_about_by_the_clock_of_this_machine(
    tidepool: tuple[list[str], dict[str, str]],
) -> None:
    store, ids = tidepool
    _, out, _ = _siftd("query", "--since", "2026-12-15", "--before", "2026-12-16", *store)
    assert [line.split()[0] for line in out.splitlines()] == ["ID", ids["late"]]
    assert "2026-12-15 22:30 to 12-16" in out and out.rstrip().endswith("tidepool  The heartbeat is late.")
    for since, before, there in (
        ("2026-12-16", "2026-12-17", True),  # it went on after midnight
        ("2026-12-17", "2026-12-18", False),
        ("2026-12-15T22:45", "2026-12-15T23:15", False),  # between two turns
    ):
        listed = _siftd("query", "--since", since, "--before", before, *store)[1]
        found = _siftd("search", "heartbeat", "--since", since, "--before", before, *store)[1]
        assert (ids["late"] in listed, ids["late"] in found) == (there, there)
    _, out, _ = _siftd("query", "-n", "1", *store)
    assert ids["late"] in out and "there are more" in out
    assert "there are more" not in _siftd("query", "-n", "4", *store)[1]
    code, _, err = _siftd("query", "--since", "tuesday", *store)
    assert code == 2 and "'tuesday'" in err and "yesterday, 7d or 2w" in err


def test_tags_are_put_on_by_id_and_name_and_listed(tidepool: tuple[list[str], dict[str, str]]) -> None:
    store, ids = tidepool
    assert _siftd("tag", *store)[1] == "No conversation in the index has a tag.\n"
    assert _siftd("tag", ids["decided"], "decision:queue", "review", *store)[0] == 0
    assert _siftd("tag", ids["late"], "review", *store)[0] == 0
    assert _siftd("tag", *store)[1] == "decision:queue  1\nreview  2\n"
    assert _siftd("tag", "remove", ids["late"], "review", *store)[0] == 0
    assert ids["decided"] in _siftd("query", "-t", "decision:queue", *store)[1]
    code, _, err = _siftd("tag", ids["late"], *store)
    assert code == 2 and "siftd tag ID review" in err


def test_a_tag_is_renamed_and_deleted_by_words(tidepool: tuple[list[str], dict[str, str]], tmp_path: Path) -> None:
    """As with siftd 0.17, which kept a tag that conversations have until it was told twice."""
    store, ids = tidepool
    assert _siftd("tag", ids["decided"], "keep", *store)[0] == _siftd("tag", ids["late"], "keep", *store)[0] == 0
    assert _siftd("tag", "rename", "keep", "kept", *store)[1] == "Renamed the tag keep to kept.\n"
    assert _siftd("tag", "list", *store)[1] == _siftd("tag", *store)[1] == "kept  2\n"
    code, out, err = _siftd("tag", "delete", "kept", *store)
    assert (code, out) == (2, "") and "2 conversations have the tag kept: --force" in err
    assert _siftd("tag", "delete", "kept", "--force", *store)[1] == "Deleted the tag kept.\n"
    assert _siftd("tag", "list", *store)[1] == "No conversation in the index has a tag.\n"
    for wrong in (
        ("list", "kept"),
        ("rename", "a"),
        ("rename", "a", "b", "c"),
        ("delete",),
        ("remove", ids["late"]),
    ):
        assert _siftd("tag", *wrong, *store)[0] == 2
    for gone in (("rename", "kept", "b"), ("delete", "kept")):
        assert _siftd("tag", *gone, *store)[::2] == (1, "error: Tag not found: kept\n")

    line = {"target": "session:claude_code/late", "tag": "last", "state": "present", "by": "me"}
    append_annotation(tmp_path / "annotations", "other", **line, at="9999-12-31T23:59:59.999999Z")
    assert _siftd("tag", ids["decided"], "last", *store)[0] == _siftd("rebuild", *store)[0] == 0
    why = "1 kept the tag last: what is said there is dated 9999-12-31, and nothing can be said after that."
    assert _siftd("tag", "rename", "last", "first", *store)[1] == f"{why} The others have first now.\n"
    assert _siftd("tag", "delete", "last", "--force", *store)[1] == f"{why} The others lost it.\n"
    code, _, err = _siftd("tag", "remove", ids["late"], "last", *store)
    assert code == 2 and "nothing comes after that" in err


def test_a_tag_whose_conversation_is_not_indexed_yet_is_not_lost(
    tidepool: tuple[list[str], dict[str, str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent that has just tagged the conversation it is in looks whether that worked. A tag of long ago whose
    conversation is not there is of one that was erased."""
    store, _ = tidepool
    append_annotation(
        tmp_path / "annotations",
        "old",
        target="session:claude_code/gone",
        tag="barcode",
        state="present",
        by="me",
        at="2026-01-05T10:00:00Z",
    )
    assert "tagged" not in _siftd("tag", *store)[1]
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "this-one")
    assert _siftd("tag", "--current", "barcode", *store)[0] == 0
    for asked in (("tag",), ("query", "-t", "barcode"), ("query", "-t", "bar:"), ("query", "-t", "other")):
        waits = "1 more tagged conversation is not in the index yet" in _siftd(*asked, *store)[1]
        assert waits is ("bar:" not in asked and "other" not in asked), asked


def test_a_list_is_asked_for_by_several_tags(tidepool: tuple[list[str], dict[str, str]]) -> None:
    """Any of several, all of several, and none of these: what `-l` was called in 0.17 too."""
    store, ids = tidepool
    for sid, tags in (("decided", ["decision:queue", "review"]), ("late", ["review"]), ("long", ["secret"])):
        assert _siftd("tag", ids[sid], *tags, *store)[0] == 0
    for asked, there in (
        (("-t", "decision:", "-l", "secret"), {"decided", "long"}),
        (("--all-tags", "review", "--all-tags", "decision:queue"), {"decided"}),
        (("-t", "review", "--no-tag", "decision:queue"), {"late"}),
        (("--no-tag", "secret", "--no-tag", "review"), {"looked"}),
    ):
        for command in (("query",), ("search", "-n", "20", "the server closes sqlite heartbeat")):
            out = _siftd(*command, *asked, *store)[1]
            assert {sid for sid in ids if ids[sid] in out} == there, (command, asked)
        exported = json.loads(_siftd("export", "--json", *asked, *store)[1])["conversations"]
        assert {conversation["id"][:12] for conversation in exported} == {ids[sid] for sid in there}


# --- The log of what siftd did ------------------------------------------------


def _by_itself(*argv: str) -> tuple[int, str, str]:
    """:func:`_siftd` as a process of its own runs it, which keeps the log."""
    with journal.kept():
        return _siftd(*argv)


def _ran(*, on: str | None = "") -> list[journal.Ran]:
    lines = log_file().read_text().splitlines() if log_file().exists() else []
    runs = [run for line in lines if (run := journal.Ran.read(line))]
    return [run for run in runs if on is None or run.on == on]


def test_every_run_that_changes_something_is_a_line_and_one_that_reads_is_none(tmp_path: Path) -> None:
    """Every command there is, by its kind. Of one that fails, the line says so; and where the log cannot be written,
    everything else is as it was."""
    log = _odd_log(tmp_path / "s-one.jsonl", "s-one")
    own = session_id(session_ref("claude_code", "s-one"))
    no_server = "no server is called 'home': add [sync.remotes.home] to config.toml"
    changing: dict[str, tuple[tuple[str, ...], str | None]] = {
        "capture": (("capture", "--path", str(log), "--force"), "1 log captured"),
        "ingest": (("ingest", "--no-atlas"), "1 log read; 1 conversation in the index"),
        "rebuild": (("rebuild", "--no-atlas"), "1 log read; 1 conversation in the index"),
        "tag": (("tag", own, "keep", "later"), "2 tags changed"),
        "backup": (("db", "backup", str(tmp_path / "backup")), None),
        "push": (("db", "push", "home"), no_server),
        "pull": (("db", "pull", "home"), no_server),
        "import": (("db", "import"), None),
        "project": (("project", "home", own), "1 word on a project, 1 conversation in another project"),
        "erase": (("erase", own), "1 conversation erased"),
    }
    reading = [
        ("tag",),
        ("project",),
        ("search", "hello"),
        ("show", own),
        ("export", own),
        ("query",),
        ("doctor",),
        ("stats",),
    ]
    reading += [("config",), ("config", "set", "embed.backend", "off"), ("tag", "list"), ("db", "import", "--dry-run")]
    reading += [("db", "push", "home", "--dry-run"), ("query", "ingest", "--nonsense")]
    kinds = {op.name: changes_the_archive(op) for op in build_faces().ops}
    others = {"backup", "push", "pull", "import", "project"}  # commands that are no operation, or read as one
    assert {name for name, changes in kinds.items() if changes} == {*changing} - others
    assert {name for name, changes in kinds.items() if not changes} <= {command[0] for command in reading}

    said = {name: _by_itself(*command) for name, (command, _) in changing.items() if name != "erase"}
    stood = _everything_under(log_file().parent)
    for command in reading:
        _by_itself(*command)
        assert _everything_under(log_file().parent) == stood, command
    assert (log_file().stat().st_mode & 0o777, log_file().parent.stat().st_mode & 0o777) == (0o600, 0o700)
    said["erase"] = _by_itself(*changing["erase"][0])
    assert [run.what.split()[0] for run in _ran()] == list(changing)
    for run in _ran():
        name = run.what.split()[0]
        assert (run.ended == "ok") is (said[name][0] == 0), run
        assert changing[name][1] in (None, run.said), run
    assert _ran()[4].what == f"backup to {tmp_path / 'backup'}" and "written" in _ran()[4].said

    shutil.rmtree(log_file().parent)
    log_file().parent.write_text("no folder")
    assert _by_itself("ingest", "--no-atlas") == _siftd("ingest", "--no-atlas")
    assert _by_itself("erase", "nobody") == _siftd("erase", "nobody") and log_file().parent.read_text() == "no folder"


def test_a_command_that_never_began_is_told_of_if_it_would_have_changed_something(tmp_path: Path) -> None:
    """An upgrade may take away a flag that a timer's line still has. What is typed is not said: it may be a search."""
    broken = tmp_path / "broken.toml"
    broken.write_text("nobody [can read this")
    unknown = "the command line is not one that this siftd knows"
    whys = {
        ("ingest", f"--{SAID}"): unknown,
        ("--index", str(tmp_path / "i.db"), "db", "push", "home", SAID): unknown,
        ("ingest", f"--config={tmp_path / 'typo.toml'}"): f"there is no config at {tmp_path / 'typo.toml'}",
        ("rebuild", f"--config={broken}"): f"{broken} cannot be read",
        ("annotate", "--device=---", "x", SAID): "something in the config cannot be used",
    }
    for command in whys:
        assert _by_itself(*command)[0] == 2
    for command in (("search", "ingest", f"--{SAID}"), ("serve", f"--{SAID}"), (SAID,), ("ingest", "--help")):
        _by_itself(*command)
    assert [(run.ended, run.said) for run in _ran()] == [("failed", why) for why in whys.values()]
    assert [run.what for run in _ran()] == ["ingest", "push", "ingest", "rebuild", "annotate"]
    assert SAID not in log_file().read_text()


@pytest.mark.parametrize("damage", [None, *DAMAGES])
def test_the_log_says_nothing_that_anybody_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, damage: str | None
) -> None:
    """Not a prompt, a file that was touched, a tag, a search, a reason or a token, nor an account's mail address; not
    even where siftd stumbles over them, or a server says them again."""
    log = tmp_path / "one.jsonl"
    who = {"sessionId": "s-one", "cwd": "/w", "timestamp": "2026-05-03T10:00:00Z"}
    call = {"type": "tool_use", "id": "t", "name": "Edit", "input": {"file_path": f"/w/{SAID}.py", "new_string": SAID}}
    lines = [
        {**who, "type": "user", "uuid": "u", "message": {"role": "user", "content": SAID}},
        {**who, "type": "assistant", "uuid": "a", "message": {"role": "assistant", "id": "m", "content": [call]}},
        {**who, "type": f"{SAID} odd", "uuid": "o"},
    ]
    log.write_text("".join(json.dumps(line) + "\n" for line in lines))
    accounts, ctx = tmp_path / "accounts", _ctx(tmp_path)
    for vault in (ctx.vault_dir, account_dirs(accounts, "ada@example.org")[0]):
        capture_vault.capture_source(Vault(vault, "laptop"), claude_code.HARNESS, log, force=True)
    (tmp_path / "config.toml").write_text(
        f'[sync.remotes.home]\npath = "https://{SAID}:x@siftd.invalid"\npush = "everything"\n'
        f'[sync.remotes.home.auth]\ntoken = "{SAID}"\n'
    )

    @contextlib.contextmanager
    def answers(_client: httpx.Client, _method: str, url: str, **_how: Any) -> Iterator[httpx.Response]:
        known = {"protocol_version": PROTOCOL}
        yield httpx.Response(200, json=known) if url.endswith("/status") else httpx.Response(500, json={"error": SAID})

    monkeypatch.setattr(httpx.Client, "stream", answers)
    if damage is not None:
        request.addfinalizer(damage_store(*account_dirs(accounts, "ada@example.org"), damage))
    own = session_id(session_ref("claude_code", "one"))
    commands: list[tuple[str, ...]] = [
        ("ingest", "--no-atlas", "--skip-capture"),
        ("rebuild", "--no-atlas"),
        ("tag", own, SAID),
        ("tag", "rename", SAID, f"{SAID}-2"),
        ("tag", SAID, SAID),
        ("tag", "delete", f"{SAID}-2", "--force"),
        ("db", "push", "home"),
        ("db", "pull", "home"),
        ("db", "backup", str(tmp_path / "backup")),
        ("erase", own, "-r", SAID),
        ("erase", SAID),
        ("search", SAID),
    ]
    for command in commands:
        _by_itself(*_paths(ctx), f"--accounts={accounts}", *command)
    told = log_file().read_text()
    assert len(_ran(on=None)) == len(commands) - 1 and SAID not in told and "example" not in told
    assert "home answered with HTTP 500" in told
    if damage is None:
        assert [run.said.partition(";")[0] for run in _ran(on=None)][2:4] == ["1 tag changed", "done"]
    else:
        assert re.search(r"^    (account|log)-unread(able)?: .*\bada@", told, re.MULTILINE), told


def _thrown(exc: BaseException) -> Callable[[], None]:
    def throw() -> None:
        raise exc

    return throw


_QUOTING = st.sampled_from(
    [
        lambda: json.loads(f'{{"a": {SAID}'),
        lambda: sqlite3.connect(":memory:").execute(f"SELECT 1 FROM '{SAID}'"),
        lambda: {}[SAID],
        lambda: int(SAID),
        lambda: SAID.encode().decode("utf-32"),
        _thrown(VaultError("shape-mismatch", SAID)),
        _thrown(BadInput(SAID)),
        _thrown(RemoteError("home wants a sign-in", SAID)),
        _thrown(ExceptionGroup(SAID, [ValueError(SAID)])),
        _thrown(KeyboardInterrupt(SAID)),
    ]
)
_ANSWERS = st.recursive(
    st.integers(0, 9) | st.booleans() | st.none() | st.sampled_from([SAID, f"{SAID}  2", f"\n2026 {SAID}"]),
    lambda part: st.one_of(
        st.lists(part, max_size=3),
        st.dictionaries(st.sampled_from(["new", "logs_read", "erased", "count", "sessions_indexed", SAID]), part),
    ),
    max_leaves=12,
)


@given(runs=st.lists(st.tuples(st.sampled_from(["ingest", "tag"]), _ANSWERS | _QUOTING), min_size=1, max_size=8))
def test_of_an_answer_only_numbers_are_told_and_of_an_error_what_it_is(runs: list[tuple[str, Any]]) -> None:
    with tempfile.TemporaryDirectory() as folder, pytest.MonkeyPatch.context() as env:
        env.setenv("XDG_STATE_HOME", folder)
        with journal.kept():
            for what, answer in runs:
                with contextlib.suppress(Exception, KeyboardInterrupt), journal.run(what) as run:
                    run.did(answer() if callable(answer) else answer)
        assert SAID not in log_file().read_text()
        assert sum(run.times for run in _ran()) == len(runs)


@given(
    runs=st.lists(
        st.tuples(
            st.sampled_from(["capture", "ingest"]),
            st.sampled_from([0, 0, 0, 3, None]),
            st.frozensets(st.integers(1, 2)),
        ),
        max_size=25,
    )
)
def test_runs_that_find_nothing_new_are_counted_on_one_line(runs: list[tuple[str, int | None, frozenset[int]]]) -> None:
    """Every run is there, in its order, and what it warned of is there once. One that finds nothing new right after
    another of its kind that did not either has no line of its own, whatever other kinds find nothing between them."""
    lines: list[tuple[str, int | None, frozenset[int], int]] = []  # the last is how many runs a line stands for
    warned: set[int] = set()
    for what, new, notes in runs:
        idle = itertools.takewhile(lambda at: lines[at][1] == 0, reversed(range(len(lines))))
        before = next((at for at in idle if lines[at][0] == what), None)
        if new == 0 and notes <= warned and before is not None and len(lines[before][2]) == len(notes):
            lines[before] = (*lines[before][:3], lines[before][3] + 1)
        else:
            lines.append((what, new, notes, 1))
        warned |= notes if new is not None else set()

    with tempfile.TemporaryDirectory() as folder, pytest.MonkeyPatch.context() as env:
        env.setenv("XDG_STATE_HOME", folder)
        with journal.kept():
            for what, new, notes in runs:
                with contextlib.suppress(RuntimeError), journal.run(what) as run:
                    if new is None:
                        raise RuntimeError
                    about = [Remainder("log-unread", f"cap:laptop/claude_code/{n} (died)") for n in sorted(notes)]
                    run.did({"new": new, "sessions_indexed": 5}, about)
        told = log_file().read_text() if log_file().exists() else ""
        ran = _ran()
    ended = {0: "ok nothing new", 3: "ok 3 logs captured", None: "failed RuntimeError"}
    assert [(run.what, f"{run.ended} {run.said.partition(';')[0]}", run.times) for run in ran] == [
        (what, ended[new], times) for what, new, _, times in lines
    ]
    for run, (_, new, notes, _) in zip(ran, lines, strict=True):
        assert new is None or run.said.endswith(f"in the index; log-unread {len(notes)}" if notes else "in the index")
    assert sorted(re.findall(r"^    log-unread: cap:laptop/claude_code/(\d) \(died\)$", told, re.MULTILINE)) == [
        str(n) for n in sorted(warned)
    ]


def test_runs_with_a_gap_between_them_are_not_counted_on_one_line() -> None:
    """A night in which a machine slept, or a server was down, is one that a reader is to see."""
    with journal.kept():
        for _ in range(3):
            with journal.run("ingest") as run:
                run.did({"new": 0})
        (line,) = log_file().read_text().splitlines()
        (ran,) = _ran()
        assert ran.last is not None
        log_file().write_text(line.replace(ran.last.isoformat(), (ran.last - timedelta(hours=8)).isoformat()) + "\n")
        for _ in range(2):
            with journal.run("ingest") as run:
                run.did({"new": 0})
    assert [run.times for run in _ran()] == [3, 2]


def test_many_processes_write_one_log_and_none_loses_or_tears_a_line(tmp_path: Path) -> None:
    """Also where one of them begins a new file while the others write. All files together stay under 3 MiB."""
    write = """
import sys
from faceplate import Remainder
from siftd.surface import journal
with journal.kept():
    for n in range(100):
        with journal.run(f"push to {sys.argv[1]}-{n}") as run:
            run.did({"sessions": n + 1}, [Remainder("note", f"{i} {sys.argv[1]}-{n} " + "x" * 370) for i in range(15)])
"""
    env = {**os.environ, **own_home(tmp_path)}
    writers = [subprocess.Popen([sys.executable, "-c", write, str(name)], env=env) for name in range(4)]
    assert [writer.wait(timeout=120) for writer in writers] == [0] * 4
    files = sorted((Path(env["XDG_STATE_HOME"]) / "siftd").iterdir())
    lines = [line for file in files for line in file.read_text().splitlines()]
    runs = [run for line in lines if (run := journal.Ran.read(line))]
    assert sorted(run.what for run in runs) == sorted(f"push to {w}-{n}" for w in range(4) for n in range(100))
    assert len(lines) == 16 * len(runs) and all(
        re.match("    note: .*x{370}$", line) for line in lines if line[0] == " "
    )
    assert [file.name for file in files] == ["siftd.log", "siftd.log.1", "siftd.log.2"]
    assert all(file.stat().st_size <= 2**20 and file.stat().st_mode & 0o777 == 0o600 for file in files)


def test_doctor_says_from_the_log_alone_when_each_last_ran(tmp_path: Path) -> None:
    """What a person finds in the morning. Nothing where there is no log, and of another archive only where that one is
    asked about."""
    assert json.loads(_siftd("doctor", "--json")[1])["last_runs"] == [] and "did last" not in _siftd("doctor")[1]
    now, day, other = datetime.now().astimezone().replace(microsecond=0), timedelta(days=1), tmp_path / "other.db"

    def line(ago: timedelta, what: str, ended: str, said: str) -> str:
        return f"{(now - ago).isoformat()}  0.18.0  {what:<16}  {ended:<6}      4.2 s  {said}\n"

    last = (now - timedelta(minutes=3)).isoformat()
    log_file().parent.mkdir(parents=True)
    log_file().with_name("siftd.log.1").write_text(
        line(9 * day, "push to homelab", "ok", "3 conversations, 0.2 MiB")
        + line(8 * day, "push to work", "ok", "nothing new")
        + "    log-unread: cap:laptop/claude_code/x (died)\nno line of siftd's\n"
    )
    log_file().write_text(
        line(day, "push to homelab", "failed", "cannot reach homelab: ConnectError")
        + line(day, "erase", "failed", "FileNotFoundError at surface/erase.py:90")
        + line(timedelta(minutes=5), "ingest", "ok", f"nothing new  on {other}")
        + line(day, "ingest", "ok", f"nothing new; 5 conversations in the index  240 times, the last {last}")
        + "2026-12-24T22:1"  # torn
    )
    said = _siftd("doctor")[1].partition(f"What siftd did last, by {log_file()}:\n\n")[2]
    assert said.splitlines() == [
        "- ingest: 3 min ago, went well",
        f"- push to homelab: yesterday {now - day:%H:%M}, failed: cannot reach homelab: ConnectError. It last went "
        f"well {now - 9 * day:%Y-%m-%d %H:%M}",
        f"- push to work: {now - 8 * day:%Y-%m-%d %H:%M}, went well",
    ]
    (theirs,) = json.loads(_siftd("doctor", "--json", f"--index={other}")[1])["last_runs"]
    assert (theirs["what"], theirs["at"]) == ("ingest", (now - timedelta(minutes=5)).isoformat())
    assert _by_itself("ingest", "--no-atlas")[0] == 0 and _ran()[-1].what == "ingest"


# --- What an agent reads over MCP ---------------------------------------------


@pytest.fixture
def over_mcp(tidepool: tuple[list[str], dict[str, str]], tmp_path: Path) -> Callable[..., Any]:
    """Asks a tool of `siftd mcp` something of the archive of `tidepool`; a refusal is the text of it."""
    from mcp.server.fastmcp.exceptions import ToolError

    server = mcp_server.build_mcp_server(
        index_path=tmp_path / "index.db",
        annotations_dir=tmp_path / "annotations",
        vault_dir=tmp_path / "vault",
        vectors_dir=tmp_path / "vectors",
        config_path=tmp_path / "config.toml",
    )

    def ask(tool: str, **given: Any) -> Any:
        try:
            said = anyio.run(server.call_tool, tool, given)
        except ToolError as refused:
            return str(refused).partition(": ")[2]
        assert json.loads(said.content[0].text) == said.structuredContent, "a client reads the one or the other"
        return said.structuredContent

    return ask


def test_an_agent_reads_and_tags_over_mcp_and_does_nothing_else(tmp_path: Path) -> None:
    """What it reads was written by others, and may tell it to do things. So the tools are named here one by one, and
    what the shell gains is not one of them unasked."""
    tools = {tool.name: tool for tool in anyio.run(mcp_server.build_mcp_server(index_path=tmp_path / "i").list_tools)}
    reads = {name for name, tool in tools.items() if tool.annotations and tool.annotations.readOnlyHint}
    assert reads == {"search", "list_conversations", "show", "list_projects", "doctor"}
    assert tools.keys() - reads == {"tag", "say_project"}
    said = tools["tag"].annotations
    assert said and (said.destructiveHint, said.idempotentHint) == (False, True)
    only_read = mcp_server.build_mcp_server(index_path=tmp_path / "i", read_only=True)
    assert {tool.name for tool in anyio.run(only_read.list_tools)} == reads


def test_a_hit_over_mcp_leads_to_the_turn_that_says_it(
    tidepool: tuple[list[str], dict[str, str]], over_mcp: Callable[..., Any]
) -> None:
    _, ids = tidepool
    first = over_mcp("search", q="queue postgres")["hits"][0]
    assert (first["id"][:12], first["turn"], first["said_at"]) == (ids["decided"], 6, "2026-12-01 15:00")
    assert first["passage"].startswith("Do we stand up Postgres") and first["reply"] == "Is a second machine planned?"
    read = over_mcp("show", id=first["id"], at_turn=first["turn"])
    assert [turn["turn"] for turn in read["turns"]] == [5, 6, 7] and read["conversation"]["turns"] == 12
    assert read["turns"][2]["said"] == [_DECIDED] and read["turns"][2]["tool_calls"] == "1 tool call"
    assert over_mcp("show", id=ids["decided"], turns="7:7", tools="calls")["turns"][0]["said"] == [
        _DECIDED,
        "[shell.execute] cat > docs/queue.md",
    ]
    full = over_mcp("show", id=ids["decided"], turns="7:7", tools="full")["turns"][0]["said"][1]
    assert full == {"tool": "shell.execute", "given": "cat > docs/queue.md", "gave": "ran cat > docs/queue.md"}
    assert over_mcp("show", id=ids["decided"], from_end=True, turns="0:0")["turns"][0]["turn"] == 11
    around = over_mcp("show", id=ids["long"], around="silent upload")
    assert any("after 90 seconds" in said for said in around["turns"][0]["said"])
    assert [note["kind"] for note in around["remainder"]] == ["cut"]

    outlined = over_mcp("show", id=ids["decided"])
    assert "turns" not in outlined and f"> {_DECIDED}" in outlined["outline"]
    assert "at_turn=N" in outlined["remainder"][0]["note"]


def test_what_an_agent_asks_wrongly_over_mcp_it_is_told_how_to_ask(
    tidepool: tuple[list[str], dict[str, str]], over_mcp: Callable[..., Any]
) -> None:
    _, ids = tidepool
    for asked, told_so in (
        (("show", {"id": "s_nobody"}), "list_conversations name the IDs there are"),
        (("tag", {"id": "s_nobody", "add": ["a"]}), "list_conversations name the IDs there are"),
        (("show", {"id": ids["decided"], "at_turn": 12}), "turns 0 to 11"),
        (("search", {"q": "queue", "since": "last week"}), "7d or 2w"),
        (("search", {"q": "queue", "harness": "claude"}), "one of claude_code, codex_cli"),
        (("search", {"q": "queue", "n": 51}), "1 to 50"),
        (("list_conversations", {"n": 0}), "1 to 100"),
        (("tag", {"add": ["a"]}), "which conversation"),
        (("tag", {"id": ids["decided"]}), "add or remove"),
        (("say_project", {"id": "s_nobody", "project": "a"}), "list_conversations name the IDs there are"),
        (("say_project", {"id": ids["decided"]}), "project, or take_back"),
        (("say_project", {"id": ids["decided"], "project": "a", "take_back": True}), "project, or take_back"),
    ):
        assert told_so in over_mcp(asked[0], **asked[1]), asked
    assert "`tag` alone" in over_mcp("list_conversations", tag="nosuch")["remainder"][0]["note"]
    assert "`list_projects`" in over_mcp("search", q="queue", project="tide")["remainder"][0]["note"]


def test_an_agent_lists_and_tags_over_mcp(
    tidepool: tuple[list[str], dict[str, str]], over_mcp: Callable[..., Any], tmp_path: Path
) -> None:
    store, ids = tidepool
    listed = over_mcp("list_conversations", n=1)
    assert listed["conversations"][0] == {
        "id": listed["conversations"][0]["id"],
        "title": "The heartbeat is late.",
        "project": "tidepool",
        "harness": "claude_code",
        "model": "claude-opus-5-5",
        "started": "2026-12-15 22:30",
        "ended": "2026-12-16 00:30",
        "turns": 3,
    }
    assert "higher n" in listed["remainder"][0]["note"]
    changed = over_mcp("list_conversations", changed="core/retry.py")
    assert [found["id"][:12] for found in changed["conversations"]] == [ids["decided"]] and changed["remainder"] == []
    with journal.kept():
        assert over_mcp("tag", id=ids["late"], add=["keep", "review"])["added"][1]["status"] == "applied"
        assert over_mcp("tag", id=ids["late"], remove=["keep"])["remainder"] == []
    assert [(run.what, run.said) for run in _ran(on=None)] == [("tag", "2 tags changed"), ("tag", "1 tag changed")]
    assert over_mcp("tag")["tags"] == [{"tag": "review", "conversations": 1}]
    assert over_mcp("list_conversations", tag="review")["conversations"][0]["tags"] == ["review"]
    # The conversation it is in is not in the index before it has been quiet for a while.
    mine = "session:claude_code/this-one"
    assert over_mcp("tag", id=mine, add=["review"])["remainder"][0]["kind"] == "not-indexed"
    log = tmp_path / "this-one.jsonl"
    _worked(log, "this-one", datetime(2026, 12, 20, 9), [("Tag this one.", [("Done.", None)])])
    assert _siftd("capture", "--path", str(log), "--force", "--quiet", *store)[0] == 0
    assert _siftd("ingest", "--skip-capture", "--no-atlas", "--quiet", *store)[0] == 0
    assert over_mcp("tag")["tags"] == [{"tag": "review", "conversations": 2}]
    assert over_mcp("tag", id=mine, remove=["review"])["remainder"] == []


def test_an_agent_says_over_mcp_which_project_a_conversation_is_in(
    tidepool: tuple[list[str], dict[str, str]], over_mcp: Callable[..., Any], tmp_path: Path
) -> None:
    """What it says is what a person says: it is known, and the last word on the conversation counts, whoever said
    it. Where it is there already, by a guess, it changes no project."""
    store, ids = tidepool

    def there() -> dict[str, tuple[int, int]]:
        return {
            one["project"]: (one["conversations"], one.get("guessed", 0))
            for one in over_mcp("list_projects")["projects"]
        }

    assert there() == {"tidepool": (4, 4)}  # of a folder that no log calls a repository
    said = over_mcp("say_project", id=ids["late"], project="heartbeat")
    assert (said["now"][0]["project"], said["now"][0]["by"], said["moved"]) == ("heartbeat", "said of it", 1)
    assert [note["kind"] for note in said["remainder"]] == ["new-project"]
    assert there() == {"tidepool": (3, 3), "heartbeat": (1, 0)}
    assert [one["id"][:12] for one in over_mcp("list_conversations", project="heartbeat")["conversations"]] == [
        ids["late"]
    ]
    assert over_mcp("search", q="heartbeat", project="heartbeat")["hits"]
    assert over_mcp("search", q="heartbeat", project="tidepool")["hits"] == []

    assert _siftd("project", "tidepool", ids["late"], *store)[0] == 0
    assert there() == {"tidepool": (4, 3)}
    said = over_mcp("say_project", id=ids["late"], take_back=True)
    assert (said["now"][0]["project"], said["moved"], there()) == ("tidepool", 0, {"tidepool": (4, 4)})
    assert over_mcp("say_project", id=ids["late"], project="heartbeat")["moved"] == 1
    assert _siftd("project", "--forget", ids["late"], *store)[0] == 0 and there() == {"tidepool": (4, 4)}

    # The conversation it is in, before siftd has it.
    mine = "session:claude_code/this-one"
    said = over_mcp("say_project", id=mine, project="heartbeat")
    assert said["now"] == [] and "not-indexed" in [note["kind"] for note in said["remainder"]]
    log = tmp_path / "this-one.jsonl"
    _worked(log, "this-one", datetime(2026, 12, 20, 9), [("Put this one there.", [("Done.", None)])])
    assert _siftd("capture", "--path", str(log), "--force", "--quiet", *store)[0] == 0
    assert _siftd("ingest", "--skip-capture", "--no-atlas", "--quiet", *store)[0] == 0
    assert there()["heartbeat"] == (1, 0)
    assert over_mcp("say_project", id=mine, take_back=True)["now"][0]["project"] == "tidepool"


def test_a_running_conversation_is_read_over_mcp(over_mcp: Callable[..., Any]) -> None:
    log = Path("~/.claude/projects/larder/live.jsonl").expanduser()
    log.parent.mkdir(parents=True)
    _worked(log, "live", datetime.now(UTC) - timedelta(minutes=5), [("Look for a zebra.", [("There is none.", None)])])
    found = over_mcp("search", q="zebra")
    assert found["hits"] == [] and "1 still being written" in found["remainder"][0]["note"]
    read = over_mcp("show", id=session_id(session_ref("claude_code", "live")))
    assert [turn["said"] for turn in read["turns"]] == ["Look for a zebra.", "There is none."]


_SIZES = st.sampled_from([0, 1, 300, LONG_TURN - 1, 20_000])
_CHARS = st.sampled_from('ab \n"é')


@given(
    st.lists(
        st.tuples(_SIZES, _CHARS, st.lists(st.tuples(st.sampled_from(["text", "tool_call"]), _SIZES), max_size=40)),
        min_size=1,
    ),
    st.sampled_from(["count", "calls", "full"]),
    st.data(),
)
@settings(max_examples=60, deadline=None)
def test_no_answer_over_mcp_is_longer_than_a_client_takes(
    sizes: list[tuple[int, str, list[tuple[str, int]]]], tools: str, data: st.DataObject
) -> None:
    """Of whatever conversation: the turn that was asked for is there, those next to it are while there is room, and
    the others are named, as they are to be asked for."""

    def block(kind: str, text: str) -> dict[str, Any]:
        made = {"type": "text", "content": text} if kind == "text" else {"input": json.dumps(text), "name": "Bash"}
        return {"type": kind, "result": json.dumps(text), "status": "success"} | made

    turns = [
        {"turn": nth, "prompt": char * asked, "narrative": [block(kind, char * size) for kind, size in said]}
        for nth, (asked, char, said) in enumerate(sizes, start=7)
    ]
    at = data.draw(st.sampled_from([turn["turn"] for turn in turns]))
    kept, notes = turns_that_fit({"turns": turns}, tools=tools, at=at, around="")
    assert size(kept) < 38_000
    there = [turn["turn"] for turn in kept]
    assert at in there and there == list(range(there[0], there[-1] + 1))
    named = [part for note in notes if note.kind == "more" for part in re.findall(r"(\d+):(\d+)", note.note)]
    missing = [n for first, last in named for n in range(int(first), int(last) + 1)]
    assert sorted([*missing, *there]) == [turn["turn"] for turn in turns]
    assert size(outline_that_fits({"turns": turns * 40})[0]) < 38_000


@pytest.mark.parametrize(
    ("stored", "text"),
    [
        ({"command": "ls", "timeout": 5}, "ls"),
        ({"content": "one\ntwo"}, "one\ntwo"),
        (
            {"output": [{"type": "text", "text": "one"}, {"type": "input_image", "image_url": "data:…"}]},
            "one\n[picture]",
        ),
        (
            {"content": [{"type": "tool_reference", "tool_name": "Bash"}]},
            '[{"type": "tool_reference", "tool_name": "Bash"}]',
        ),
        ({"content": "x", "original_size": 9}, '{"content": "x", "original_size": 9}'),
        ({"output": []}, "[]"),
        ("as it is", "as it is"),
    ],
)
def test_what_a_tool_gave_back_is_read_as_text(stored: Any, text: str) -> None:
    assert render.tool_text(json.dumps(stored)) == text


@given(st.text("ab \n", max_size=300), st.sampled_from(["zebra crossing", "crossing the zebra"]), st.integers(20, 200))
def test_a_long_text_is_cut_to_the_part_that_says_the_words(around: str, words: str, most: int) -> None:
    text = f"{around}A Zebra Crossing.{around}"
    part = cut(text, most, around=words)
    assert "zebra" in part.casefold() or "crossing" in part.casefold()
    if len(text) <= most:
        assert part == text
    else:
        left = sum(int(n) for n in re.findall(r"\[…(\d+) ", part))
        assert left == len(text) - most and re.sub(r"\[…\d+ [a-z ]+\] ?", "", part).strip() in text


_ZONES = st.sampled_from(["UTC", "America/Chicago", "Asia/Kolkata", "Pacific/Apia", "America/Sao_Paulo", "Asia/Beirut"])


@given(st.dates(date(1990, 1, 1), date(2030, 1, 1)), _ZONES, st.timedeltas(timedelta(-2), timedelta(2)))
def test_a_day_is_that_day_where_this_machine_is(day: date, name: str, off: timedelta) -> None:
    """What `--since` a day and `--before` the next one let through is what is then printed with that day."""
    zone = ZoneInfo(name)
    at = datetime(day.year, day.month, day.day, 12, tzinfo=UTC) + off
    since, before = (bound(d.isoformat(), zone) for d in (day, day + timedelta(1)))
    assert since is not None and before is not None
    stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert (since <= stamp < before) == (told(stamp, zone)[:10] == day.isoformat())
    assert bound("yesterday", zone, today=day) == bound("1d", zone, today=day) == bound(str(day - timedelta(1)), zone)
    written = told(stamp, zone).replace(" ", "T")
    if at.astimezone(zone).fold == 0:  # of an hour that comes twice, the first is meant
        assert bound(written, zone) == bound(stamp[:16] + "Z", zone) == f"{stamp[:16]}:00Z"


_BLOCKS = st.lists(
    st.one_of(
        st.integers(1, LONG_TEXT + 400).map(
            lambda size: {"type": "text", "content": "x" * size, "event_id": f"e{size}"}
        ),
        st.integers(1, 9).map(lambda count: {"type": "tool_call", "name": "Bash", "count": count}),
    ),
    max_size=30,
)


@given(st.lists(st.tuples(st.none() | st.text(max_size=300), _BLOCKS), min_size=1, max_size=6), st.data())
def test_what_is_left_out_of_a_conversation_is_counted(
    turns: list[tuple[str | None, Any]], data: st.DataObject
) -> None:
    """Every reply and every tool call is printed or counted where it is missing; the last reply is always there, and
    so is the one that was asked for. Without a long turn nothing is touched."""
    blocks = [block for _, narrative in turns for block in narrative]
    asked = data.draw(st.sampled_from([b["event_id"] for b in blocks if "event_id" in b] or [None]))
    conversation = {
        "turns": [{"turn": n, "prompt": prompt, "narrative": said} for n, (prompt, said) in enumerate(turns)],
        "anchor_event_id": asked,
    }
    short, was_cut = shortened(conversation)
    assert was_cut == (short["turns"] != conversation["turns"])
    for before, after in zip(conversation["turns"], short["turns"], strict=True):
        said = [block for block in before["narrative"] if block["type"] == "text"]
        kept = [block for block in after["narrative"] if "event_id" in block]
        left = " ".join(block["content"] for block in after["narrative"] if block not in kept and "content" in block)

        def counts(noun: str, text: str = left) -> int:
            return sum(int(n) for n in re.findall(rf"(\d+) {noun}", text))

        calls = sum(block["count"] for block in after["narrative"] if block["type"] == "tool_call")
        assert len(kept) + counts("repl(?:y|ies)") == len(said)
        assert calls + counts("tool calls?") == sum(b["count"] for b in before["narrative"] if b["type"] == "tool_call")
        assert all(len(block["content"]) <= LONG_TEXT + 40 for block in kept)
        assert [b["event_id"] for b in kept[-1:]] == [b["event_id"] for b in said[-1:]]
        assert asked not in {b["event_id"] for b in said} or asked in {b["event_id"] for b in kept}
        if sum(len(block["content"]) for block in said) <= LONG_TURN:
            assert after == before
    assert len(outline(conversation)) == 2 * len(turns)


@pytest.mark.parametrize(
    ("command", "unread"),
    [
        (("query",), "stdout"),  # little, which is written out when all is said
        (("export", "--tools"), "stdout"),  # much, which is written as it is said
        (("query", "--help"), "stdout"),  # by argparse
        (("upgrade",), "stdout"),  # by a command that reports what goes wrong in its work
        (("show", "s_nobody"), "stderr"),
    ],
)
def test_output_that_nobody_reads_to_its_end_ends_quietly(
    tidepool: tuple[list[str], dict[str, str]], command: tuple[str, ...], unread: str
) -> None:
    """`siftd export | head -1`, where `head` has gone."""
    store = tidepool[0] if command[0] != "upgrade" else []
    read, write = os.pipe()
    os.close(read)
    ran = subprocess.run(
        [sys.executable, "-c", "import sys; from siftd.cli import main; sys.exit(main())", *command, *store],
        **{"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, unread: write},
    )
    os.close(write)
    assert (ran.returncode, ran.stdout or b"", ran.stderr or b"") == (128 + signal.SIGPIPE, b"", b"")


def test_ctrl_c_ends_a_command_without_a_word(monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupted(*_: Any, **__: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("siftd.surface.ops.examine", interrupted)
    monkeypatch.setattr("siftd.cli.run_mcp_stdio", interrupted)
    assert _siftd("doctor") == _siftd("mcp") == (128 + signal.SIGINT, "", "")


def test_colour_is_there_when_it_is_asked_for(
    tidepool: tuple[list[str], dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _ = tidepool
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    shown = {when: _siftd("--color", when, "query", *store)[1] for when in ("auto", "always", "never")}
    assert "\x1b[" in shown["always"] and shown["auto"] == shown["never"] and "\x1b" not in shown["never"]
    assert _siftd("query", "--color=always", *store)[1] == shown["always"]


def test_nothing_that_runs_is_said_in_words(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("siftd.cli.list_live_sessions", lambda there, **kw: [])
    assert "siftd peek --all" in _siftd("peek")[1]
    assert json.loads(_siftd("peek", "--json")[1]) == []


# --- The skill, and the way siftd was installed ------------------------------


def _commands(text: str) -> list[list[str]]:
    """The commands of siftd in the skill: a line of its own, or a few words in backticks."""
    named = re.findall(r"^    (siftd .+)$|`(siftd [^`]+)`", text, re.MULTILINE)
    return [shlex.split(line or words, comments=True)[1:] for line, words in named]


def test_every_command_of_the_skill_runs(
    tidepool: tuple[list[str], dict[str, str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In an archive like the ones it speaks of. What it says to leave to the user is there, and is not run."""
    store, ids = tidepool
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # `ingest` and `peek` look for logs there
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "decided")
    commands = _commands(skill_text())
    assert {command[0] for command in commands} == {"search", "query", "show", "peek", "tag", "erase", "db"}
    for command in commands:
        args = [ids["decided"] if word == "ID" else word for word in command]
        code, out, err = _siftd(*args, *(["--help"] if args[0] in ("erase", "db") else store))
        assert code == 0, (command, err)
        assert "Nothing found" not in out or "--since" in args, command
    assert _siftd("skill") == (0, skill_text(), "")


def test_the_name_that_0_17_had_for_local_embedding_still_installs_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("siftd.cli.install.extra_is_there", lambda: True)
    assert _siftd("install", "embed") == _siftd("install", "embed-local")
    assert _siftd("install", "embed")[0] == _siftd("install", "--help")[0] == 0
    listed = re.findall(r"^    (\S+)", capsys.readouterr().out, re.MULTILINE)
    assert "embed-local" in listed and "embed" not in listed, "it is not one to learn"


def test_the_skill_is_one_that_harnesses_take_and_siftd_knows_again() -> None:
    head = dict(line.split(": ", 1) for line in skill_text().split("---\n")[1].splitlines())
    assert head["name"] == skill_file(Path("skills")).parent.name and 0 < len(head["description"]) <= 1024
    digest = hashlib.sha256(skill_text().encode()).hexdigest()
    assert digest in WRITTEN, f"add {digest} to WRITTEN, or a later siftd takes this text for somebody's own"


def test_install_skill_replaces_its_own_text_and_nobody_else_s(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    shared, claude = (skill_file(tmp_path / folder / "skills") for folder in (".agents", ".claude"))
    assert _siftd("install", "skill") == (0, f"Wrote {shared}.\n", "") and not claude.exists()
    (tmp_path / ".claude").mkdir()
    assert _siftd("install", "skill")[1] == f"{shared} is up to date.\nWrote {claude}.\n"

    older = "what a siftd before this one wrote"
    monkeypatch.setattr("siftd.surface.skill.WRITTEN", {*WRITTEN, hashlib.sha256(older.encode()).hexdigest()})
    shared.write_text(older)
    claude.write_text(skill_text() + "and what somebody added")
    found = json.loads(_siftd("doctor", "--json")[1])["findings"]
    assert [str(shared) in note["note"] for note in found if note["kind"] == "skill-older"] == [True]
    code, out, _ = _siftd("install", "skill")
    assert code == 1 and f"Brought {shared} up to date" in out and f"Left {claude} as it is" in out
    assert shared.read_text() == skill_text() and claude.read_text().endswith("somebody added")
    assert _siftd("install", "skill", "--to", str(tmp_path / "mine"))[0] == 0
    assert skill_file(tmp_path / "mine").read_text() == skill_text()


_UV = '[tool]\nrequirements = [{{ name = "siftd"{} }}]\nentrypoints = [{{ name = "siftd" }}]\n'
_PIPX = '{{"main_package": {{"package_or_url": "{}", "pip_args": []}}, "injected_packages": {{{}}}}}'
_EDITABLE = {"url": "file:///src/my%20siftd", "dir_info": {"editable": True}}


@pytest.mark.parametrize(
    ("at", "left", "source", "how", "upgrade", "extra"),
    [
        (
            "tools/siftd",
            {"uv-receipt.toml": _UV.format("")},
            {},
            "with uv tool",
            "uv tool upgrade siftd",
            "uv tool install 'siftd[embed-local]'",
        ),
        (
            "tools/siftd",
            {"uv-receipt.toml": _UV.format(', specifier = "==0.18.0"')},
            {},
            "with uv tool",
            "? uv tool install siftd && uv tool upgrade siftd",
            "? uv tool install 'siftd[embed-local]'",
        ),
        (
            "tools/siftd",
            {"uv-receipt.toml": _UV.format(' }, { name = "cowsay"')},
            {},
            "with uv tool",
            "uv tool upgrade siftd",
            "? uv tool install 'siftd[embed-local]'",
        ),
        (
            "tools/siftd",
            {"uv-receipt.toml": _UV.format(', editable = "/src/my siftd"')},
            _EDITABLE,
            "from a checkout",
            "? git -C '/src/my siftd' pull && uv tool install --editable '/src/my siftd'",
            "? uv tool install --editable '/src/my siftd[embed-local]'",
        ),
        (
            "venvs/siftd",
            {"pipx_metadata.json": _PIPX.format("siftd[serve]", "")},
            {},
            "with pipx",
            "pipx upgrade siftd && pipx runpip siftd install --upgrade harnesslog",
            "pipx install --force 'siftd[embed-local]'",
        ),
        (
            "venvs/siftd",
            {"pipx_metadata.json": _PIPX.format("siftd", '"cowsay": {}')},
            {},
            "with pipx",
            "pipx upgrade siftd && pipx runpip siftd install --upgrade harnesslog",
            "? pipx install --force 'siftd[embed-local]'",
        ),
        (
            "venvs/siftd",
            {"pipx_metadata.json": _PIPX.format("siftd==0.18.0", "")},
            {},
            "with pipx",
            "? pipx install --force siftd",
            "? pipx install --force 'siftd[embed-local]'",
        ),
        (
            "Cellar/siftd/0.18.0/libexec",
            {},
            {},
            "with Homebrew",
            "brew update && brew upgrade siftd",
            "? uv tool install 'siftd[embed-local]'",
        ),
        ("env", {}, {}, "with pip", "PIP --upgrade siftd harnesslog", "PIP 'siftd[embed-local]'"),
        (
            ".venv",
            {"../pyproject.toml": "[project]"},
            {},
            "with pip",
            "? PIP --upgrade siftd harnesslog",
            "? PIP 'siftd[embed-local]'",
        ),
        (
            "env",
            {},
            {"url": "file:///siftd.whl", "archive_info": {}},
            "with pip",
            "? PIP --upgrade siftd harnesslog",
            "? PIP 'siftd[embed-local]'",
        ),
    ],
)
def test_siftd_knows_how_it_was_installed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    at: str,
    left: dict[str, str],
    source: dict[str, Any],
    how: str,
    upgrade: str,
    extra: str,
) -> None:
    """By what each installer leaves; `?` where siftd says the command and does not run it."""
    present = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name: None if name == "fastembed" else present(name or "sys")
    )
    (prefix := tmp_path / at).mkdir(parents=True)
    for name, text in left.items():
        (prefix / name).write_text(text)
    install = this_install(prefix, source)
    pip = re.compile(r"^(uv pip install --python \S+|\S+ -m pip install)")
    said = [f"{'? ' if c.unsure else ''}{pip.sub('PIP', str(c))}" for c in (install.upgrade, install.add_extra)]
    assert (install.how, *said) == (how, upgrade, extra)


def test_upgrade_runs_the_installer_and_then_the_new_siftd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The skill that siftd wrote is written anew by the siftd that is there then; one that somebody changed is not.
    Where a command fails, nothing comes after it."""
    prefix, ran = tmp_path / "tools" / "siftd", []
    prefix.mkdir(parents=True)
    (prefix / "uv-receipt.toml").write_text(_UV.format(""))
    fails: set[str] = set()

    def run(command: tuple[str, ...], *, check: bool) -> subprocess.CompletedProcess[str]:
        ran.append(shlex.join(command))
        if "absent" in fails:
            raise FileNotFoundError(command[0])
        return subprocess.CompletedProcess(command, 1 if fails else 0)

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr("siftd.cli.install.this_install", lambda: this_install(prefix, {}))
    (tmp_path / ".claude").mkdir()
    assert _siftd("install", "skill")[0] == 0
    skill_file(tmp_path / ".claude" / "skills").write_text("somebody's own")
    assert _siftd("upgrade") == (0, "Running uv tool upgrade siftd\n", "")
    assert ran == ["uv tool upgrade siftd", f"{sys.prefix}/bin/siftd install skill --to {tmp_path}/.agents/skills"]
    for how, says in (("fails", "That failed (1)"), ("absent", "uv is not on the PATH")):
        ran.clear()
        fails.add(how)
        code, out, _ = _siftd("upgrade")
        assert code == 1 and says in out and ran == ["uv tool upgrade siftd"]

    ran.clear()
    newest = httpx.Response(200, json={"info": {"version": "9.9.9"}}, request=httpx.Request("GET", "https://pypi.org"))
    monkeypatch.setattr(httpx, "get", lambda url, **kw: newest)
    code, out, _ = _siftd("upgrade", "--check")
    assert code == 0 and "PyPI has 9.9.9" in out and "uv tool upgrade siftd" in out and not ran
    (prefix / "uv-receipt.toml").write_text(_UV.format(', specifier = "==0.18.0"'))
    code, out, _ = _siftd("upgrade")
    assert code == 1 and "==0.18.0" in out and not ran


@pytest.fixture(scope="module")
def a_log_of_each(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, dict[str, Path]]]:
    """A home with a log of every harness in each of three places, by the place and the harness: where the harness
    keeps them by itself (""), and two folders of the person's own. Nobody has written to them for an hour."""
    home = Path(own_home(tmp_path_factory.mktemp("somebody"))["HOME"])
    logs = {place: {name: log for name, (log, _) in log_of_each_harness(home / place).items()} for place in _OWN}
    logs[""] = {}
    with patch.dict(os.environ, {"HOME": str(home)}):
        for harness in HARNESSES:
            folder, by_itself = home / "disk" / LOG_FOLDERS[harness.name], Path(harness.roots[0]).expanduser()
            shutil.copytree(folder, by_itself)
            logs[""][harness.name] = by_itself / logs["disk"][harness.name].relative_to(folder)
    _written(logs.values(), hours_ago=1)
    return home, logs


def _written(logs: Iterable[dict[str, Path]], *, hours_ago: float) -> None:
    at = time.time() - hours_ago * 3600
    for log in itertools.chain.from_iterable(of_one.values() for of_one in logs):
        os.utime(log, (at, at))


_OWN, _WORDS = ("disk", "work"), {"true": True, "1": True, "Yes": True, "false": False, "0": False, "no": False}
_SAID_OF_ONE = st.fixed_dictionaries(
    {},
    optional={
        "enabled": st.booleans() | st.sampled_from(sorted(_WORDS)),
        "locations": st.lists(st.sampled_from([*_OWN, "gone"]), unique=True),
    },
)
_SAID_OF_HARNESSES = st.fixed_dictionaries({}, optional={harness.name: _SAID_OF_ONE for harness in HARNESSES})


@settings(max_examples=15, deadline=None)
@given(said=st.lists(_SAID_OF_HARNESSES, min_size=2, max_size=2), short=st.booleans(), named=st.booleans())
def test_logs_are_those_of_the_harnesses_that_are_on_in_the_folders_they_are_told(
    a_log_of_each: tuple[Path, dict[str, dict[str, Path]]], said: list[dict[str, Any]], short: bool, named: bool
) -> None:
    """Whatever ``[adapters.NAME]`` says of each harness, in the config a command is told to go by or else in the one
    that is there, every command that looks for logs finds the same ones. Those taken in before stay."""
    home, logs = a_log_of_each
    taken: set[Path] = set()
    sessions: set[str] = set()
    with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, own_home(home.parent)):
        for name in ("OPENCODE_DB", "COPILOT_HOME"):
            os.environ.pop(name, None)
        config = Path(folder) / "config.toml" if named else config_file()
        config_file().parent.mkdir(exist_ok=True)
        config_file().write_text("".join(f"[adapters.{harness.name}]\nenabled = false\n" for harness in HARNESSES))
        by = ("--config", str(config)) if named else ()
        store = [*by, "--device", "laptop"]
        store += [part for name in ("vault", "annotations", "vectors") for part in (f"--{name}", f"{folder}/{name}")]
        store += ["--index", f"{folder}/index.db", "--legacy-db", f"{folder}/siftd.db"]

        def answer(*argv: str) -> Any:
            code, out, err = _siftd(*argv, "--json", *(by if argv[0] == "peek" else store))
            assert code == 0, err
            return json.loads(out)

        for tables in said:
            folders = {
                name: [f"{'~' if short else home}/{own}/{LOG_FOLDERS[name]}" for own in table.get("locations", ())]
                for name, table in tables.items()
            }
            adapters = {name: table | {"locations": folders[name]} for name, table in tables.items()}
            config.write_text(tomlkit.dumps({"adapters": adapters}))
            off = {name for name, table in tables.items() if not _WORDS.get(on := table.get("enabled", True), on)}
            places = {h.name: tables.get(h.name, {}).get("locations") or [""] for h in HARNESSES if h.name not in off}
            there = {logs[own][name] for name, owned in places.items() for own in owned if own != "gone"}

            seen = answer("peek", "--all", "--limit", "1000")
            assert {Path(row["path"]) for row in seen} == there
            sessions |= {row["session_id"] for row in seen}
            assert answer("ingest", "--no-atlas")["capture"]["captured"] == len(there)
            taken |= there
            vault = Reader(f"{folder}/vault")
            facts = [Address("laptop", f"{log.address.source}/facts.json") for log in scan_vault_sources(vault)]
            assert {Path(json.loads(vault.read(at))["source_path"]) for at in facts} == taken
            assert sessions <= {row["id"] for row in answer("query", "-n", "0")["conversations"]}

            _written(logs.values(), hours_ago=-1)
            waits = answer("query", "-t", "nobody-s")["not_taken_in"]
            assert waits["logs"] + waits["still_written"] == len(there)
            _written(logs.values(), hours_ago=1)

            doctor = answer("doctor")
            notes = [found["note"] for found in doctor["findings"] if found["kind"] == "harness-settings"]
            assert set(doctor["turned_off"]) == off and len(notes) == sum("gone" in owned for owned in places.values())
            for name in sorted(off)[:1]:
                by_name, log = ("--harness", name), logs["disk"][name]
                for command in (
                    ("peek", *by_name, *by),
                    ("ingest", *by_name, *store),
                    ("capture", *by_name, *store),
                    ("capture", "--path", str(log), *store),
                ):
                    code, _, err = _siftd(*command)
                    assert code == 2 and f"adapters.{name}.enabled is false in {config}" in err


_NO_SWITCH = (
    st.integers(min_value=2)  # typed at `config set`, 0 and 1 are words for it
    | st.floats(allow_nan=False)
    | st.lists(st.booleans())
    | st.sampled_from(["", "off", "flase", "2"])
)
_NO_FOLDERS = st.sampled_from(
    ["~/logs", "", True, 1, {"mine": "~/logs"}, [1], [""], [" "], [["~/logs"]], ["~/a", True]]
)
_WRONG_OF_HARNESSES = st.one_of(
    st.tuples(st.just("adapters"), st.sampled_from([5, True, "codex_cli", ["codex_cli"]])),
    st.tuples(
        st.sampled_from(["codex", "claude", "Codex_CLI", "nobody-s", "gemini_cli"]).map("adapters.{}".format),
        st.just({"enabled": False}),
    ),
    st.sampled_from(sorted(LOG_FOLDERS)).flatmap(
        lambda name: st.one_of(
            st.tuples(st.just(f"adapters.{name}"), st.sampled_from([False, "off", ["~/logs"]])),
            st.tuples(
                st.sampled_from([f"adapters.{name}.{key}" for key in ("enable", "location", "path")]), st.just(1)
            ),
            st.tuples(st.just(f"adapters.{name}.enabled"), _NO_SWITCH),
            st.tuples(st.just(f"adapters.{name}.locations"), _NO_FOLDERS),
        )
    ),
)


@settings(max_examples=30, deadline=None)
@given(wrong=_WRONG_OF_HARNESSES)
@example(wrong=("adapters.aider.enabled", float("-inf")))
def test_what_is_wrong_in_the_config_about_a_harness_is_said_by_its_key(wrong: tuple[str, Any]) -> None:
    """Nobody's logs are taken in, or left out, on a guess: a name that is no harness, and a value of another kind, is
    an error of every command that looks for logs. The others go on, and `siftd config` refuses to write it."""
    key, value = wrong
    said: dict[str, Any] = {}
    *tables, last = key.split(".")
    functools.reduce(lambda table, name: table.setdefault(name, {}), tables, said)[last] = value
    with tempfile.TemporaryDirectory() as folder:
        config = Path(folder) / "config.toml"
        by = ("--config", str(config))
        store = [part for name in ("vault", "annotations", "vectors") for part in (f"--{name}", f"{folder}/{name}")]
        store += ["--index", f"{folder}/index.db", "--legacy-db", f"{folder}/siftd.db", "--device", "laptop", *by]
        config.write_text("")
        assert _siftd("ingest", "--no-atlas", "--quiet", *store)[0] == 0
        refused = _siftd("config", "set", *by, "--", key, tomlkit.item(value).as_string())  # `-inf` is no option
        assert refused[0] == 2 and f"{key}: " in refused[2] and config.read_text() == ""

        config.write_text(tomlkit.dumps(said))
        if tables:  # one is mended after the other
            other = next(name for name in LOG_FOLDERS if name not in key)
            assert _siftd("config", "set", f"adapters.{other}.enabled", "false", *by)[0] == 0
        for command in (("peek", *by), ("capture", *store), ("ingest", *store), ("show", "s_nobody", *store)):
            code, _, err = _siftd(*command)
            assert code == 2 and err.startswith(f"error: {key} in {config}: "), (command, err)
        (found,) = json.loads(_siftd("doctor", "--json", *store)[1])["findings"]
        assert found["kind"] == "harness-settings" and f"{key} in {config}: " in found["note"]
        answer = json.loads(_siftd("query", "-t", "nobody-s", "--json", *store)[1])
        assert [note["kind"] for note in answer["remainder"]] == ["harness-settings"] and "not_taken_in" not in answer
        assert _siftd("config", *by)[0] == 0
