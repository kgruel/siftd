"""Hypothesis property tests and stateful capture/erase/headless-decode oracle."""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import shutil
import tempfile
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast
from unittest.mock import patch
from urllib.parse import unquote

import pytest
import rawcask._zstd as rawcask_zstd
from harnesslog import Line, assemble, cache_key, open_file
from harnesslog.decoders import claude_code, vscode
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule
from rawcask import Address, Generation, Reader, Vault, VaultError

from siftd.annotations import AnnotationEvent, append_annotation, fold_annotations, read_annotations
from siftd.capture import (
    capture_source,
    encode_segment,
    erase_source,
    list_primary_sources,
    reconstruct_bundle,
    spread_erasures,
    sync_lock,
)
from siftd.capture.exchange import Store, pull, push
from siftd.paths import account_dirs
from siftd.surface.backup import MARKER, BackupResult, back_up

PEOPLE = ("ada", "Bob B")  # who have an account on a server

# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


@given(seg=st.text(min_size=1, max_size=60).filter(lambda s: s not in (".", "..")))
@settings(max_examples=120)
def test_encode_segment_roundtrip_and_rawcask_validity(seg: str) -> None:
    encoded = encode_segment(seg)
    assert "/" not in encoded
    assert Address("dev", encoded).source == encoded
    assert unquote(encoded) == seg


def _claude_line(idx: int, secret: str) -> bytes:
    role = "user" if idx % 2 == 0 else "assistant"
    if role == "user":
        obj = {
            "type": "user",
            "uuid": f"u-{idx}",
            "sessionId": "prop-sess",
            "agentId": "sub1",
            "timestamp": f"2026-12-09T10:00:{idx % 60:02d}Z",
            "message": {"role": "user", "content": f"turn {idx} {secret}"},
        }
    else:
        obj = {
            "type": "assistant",
            "uuid": f"a-{idx}",
            "sessionId": "prop-sess",
            "agentId": "sub1",
            "timestamp": f"2026-12-09T10:00:{idx % 60:02d}Z",
            "message": {
                "id": f"m-{idx}",
                "role": "assistant",
                "model": "claude-sonnet-4-5",
                "content": [{"type": "text", "text": f"reply {idx} {secret}"}],
            },
        }
    return json.dumps(obj, separators=(",", ":")).encode("utf-8") + b"\n"


@given(
    n_lines=st.integers(min_value=2, max_value=8),
    has_partial=st.booleans(),
    erase_mask=st.lists(st.booleans(), min_size=2, max_size=9),
    chunk_target=st.sampled_from([128, 256, 4096]),
)
@settings(max_examples=40, deadline=None)
def test_lines_erasure_subsets_preserve_offsets_purge_secrets_and_distinct_keys(
    n_lines: int,
    has_partial: bool,
    erase_mask: list[bool],
    chunk_target: int,
) -> None:
    total_sealed = n_lines + (1 if has_partial else 0)
    to_erase = sorted(i + 1 for i in range(total_sealed) if i < len(erase_mask) and erase_mask[i])
    assume(bool(to_erase))

    with tempfile.TemporaryDirectory(prefix="siftd_prop_") as tmp:
        root = Path(tmp)
        src_dir = root / "origins"
        sub_dir = src_dir / "projects" / "-repo" / "prop-sess" / "subagents"
        sub_dir.mkdir(parents=True)
        path = sub_dir / "agent-sub1.jsonl"

        secrets = {i + 1: f"TOK_PROP_{i + 1:03d}_XYZ" for i in range(total_sealed)}
        raw_lines = [_claude_line(i, secrets[i + 1]) for i in range(n_lines)]
        partial = f'{{"type":"user","partial":"{secrets[n_lines + 1]}"'.encode() if has_partial else b""
        path.write_bytes(b"".join(raw_lines) + partial)

        orig_bundle = open_file(claude_code.HARNESS, path)
        orig_key = cache_key(orig_bundle)

        vault_a = Vault(root / "vault_a", device="laptop")
        cap = capture_source(vault_a, claude_code.HARNESS, path, target=chunk_target, force=True)

        for line_no in to_erase:
            erase_source(vault_a, Address("laptop", cap.source, 1, line_no), reason=f"erase {line_no}")

        # Copy chunks-first under sync_lock, DELETE origins, decode headlessly
        dst_root = root / "vault_b"
        dst_root.mkdir()
        with sync_lock(root / "vault_a"):
            shutil.copy2(root / "vault_a" / "vault.json", dst_root / "vault.json")
            shutil.copytree(root / "vault_a" / "chunks", dst_root / "chunks")
            shutil.copytree(root / "vault_a" / "devices", dst_root / "devices")
        shutil.rmtree(src_dir)
        vault_b = Vault(dst_root, device="analyzer")

        # Every erased line's secret is physically purged from all chunks
        all_chunk_bytes = b"".join(
            rawcask_zstd.decompress(p.read_bytes()) for p in (dst_root / "chunks").glob("*/*.zst")
        )
        for line_no in to_erase:
            assert secrets[line_no].encode() not in all_chunk_bytes

        env = reconstruct_bundle(vault_b, claude_code.HARNESS, cap.address, erased_policy="tombstone")
        assert env.erased_lines == tuple(to_erase)
        assert env.peeled_held is has_partial
        partial_erased = has_partial and (n_lines + 1 in to_erase)
        assert env.bundle.held == (b"" if (not has_partial or partial_erased) else partial)

        # Verify exact line numbers, byte offsets, and tombstones for every complete line
        offset = 0
        assert len(env.bundle.lines) == n_lines
        for idx, raw in enumerate(raw_lines):
            line_no = idx + 1
            got = env.bundle.lines[idx]
            if line_no in to_erase:
                assert got == Line(line_no, None, None)
            else:
                assert got == Line(line_no, offset, raw)
            offset += len(raw)

        assembled = assemble(env.bundle)
        erased_complete = sum(1 for n in to_erase if n <= n_lines)
        assert assembled.ledger.lines["erased"] == erased_complete
        assert sum(assembled.ledger.lines.values()) == n_lines + (1 if env.bundle.held else 0)
        if erased_complete > 0:
            assert cache_key(env.bundle) != orig_key

        with pytest.raises(VaultError) as exc_info:
            reconstruct_bundle(vault_b, claude_code.HARNESS, cap.address, erased_policy="error")
        assert exc_info.value.code == "erased"


# ---------------------------------------------------------------------------
# Hypothesis stateful capture / erase / headless-decode oracle
# ---------------------------------------------------------------------------


@dataclass
class _GenModel:
    complete_lines: list[bytes] = field(default_factory=list)
    partial_tail: bytes = b""
    erased: set[int] = field(default_factory=set)
    line_secrets: dict[int, bytes] = field(default_factory=dict)

    @property
    def sealed_count(self) -> int:
        return len(self.complete_lines) + (1 if self.partial_tail else 0)

    @property
    def texts(self) -> list[bytes]:
        """Every sealed line as it was written, erased ones too."""
        return [*self.complete_lines, *([self.partial_tail] if self.partial_tail else [])]


def _said(vault: Reader) -> dict[Address, tuple[Generation, list[Line] | bytes | None]]:
    """Every generation of every source and all it says; what a log names and nothing explains the lack of raises."""
    said = {}
    for at in vault.sources():
        for number in range(1, (vault.generation(at).address.generation or 0) + 1):
            gen = vault.generation(Address(at.device, at.source, number))
            whole = None if gen.erased else vault.read(gen.address)
            said[gen.address] = gen, list(vault.lines(gen.address)) if gen.shape == "lines" else whole
    return said


def _read_all(backup: Path) -> None:
    for marker in backup.rglob("vault.json"):
        _said(Reader(marker.parent))


@contextlib.contextmanager
def _cut_off_after_one_file() -> Iterator[None]:
    """Stop whoever puts files in place at the second of them."""
    real, places = os.replace, itertools.count(1)

    def replace(*args: Any) -> None:
        if next(places) > 1:
            raise KeyboardInterrupt
        real(*args)

    with patch("os.replace", replace), patch("os.sync"):
        yield


@contextlib.contextmanager
def _pushed_meanwhile(ours: Store, theirs: Store, reads: int) -> Iterator[None]:
    """Have ``ours`` pushed to ``theirs`` right after the ``reads``-th of its logs is read. The push may have to wait
    for the reader to let go of the vault, but not before its logs are there."""
    real, counted, me = Path.read_bytes, itertools.count(1), threading.current_thread()
    pushing = threading.Thread(target=push, args=(ours, theirs))

    def read_bytes(path: Path) -> bytes:
        data = real(path)
        if threading.current_thread() is me and path.suffix == ".jsonl" and path.is_relative_to(theirs.vault):
            if next(counted) == reads:
                pushing.start()
                while pushing.is_alive() and theirs.held(ours.device) != ours.held(ours.device):
                    pushing.join(0.001)
        return data

    with patch.object(Path, "read_bytes", read_bytes):
        yield
    if pushing.ident is None:
        pushing.start()
    pushing.join(60)
    assert not pushing.is_alive()


class CaptureEraseHeadlessMachine(RuleBasedStateMachine):
    """Stateful model exercising live growth, partial tails, forks, sidecars, erasures, and headless decode."""

    def __init__(self) -> None:
        super().__init__()
        self._tmp = tempfile.TemporaryDirectory(prefix="siftd_stateful_")
        self.root = Path(self._tmp.name)
        self.origin = self.root / "origin"
        self.sub_dir = self.origin / "projects" / "-repo" / "sf-sess" / "subagents"
        self.sub_dir.mkdir(parents=True)
        self.cc_path = self.sub_dir / "agent-sf1.jsonl"
        self.meta_path = self.sub_dir / "agent-sf1.meta.json"

        self.vs_hash = self.origin / "workspaceStorage" / "h0"
        (self.vs_hash / "chatSessions").mkdir(parents=True)
        self.vs_path = self.vs_hash / "chatSessions" / "vs-sf.jsonl"
        self.vs_ws_path = self.vs_hash / "workspace.json"

        self.vault_root = self.root / "vault"
        self.vault = Vault(self.vault_root, device="laptop")
        self.analyzer = Vault(self.vault_root, device="analyzer")
        self.own = Store(self.vault_root, self.root / "annotations", "laptop")
        self.accounts = self.root / "accounts"
        self.erased_in: dict[str, set[bytes]] = {}  # what is erased in an account, by who has pushed

        # Live file model for claude_code
        self.seq = 0
        self.live_lines: list[bytes] = []
        self.live_secrets: list[bytes] = []
        self.live_tail: bytes = b""
        self.live_tail_secret: bytes | None = None
        self.live_meta: bytes | None = None

        # Vault model for claude_code
        self.cc_source: str | None = None
        self.cc_gens: dict[int, _GenModel] = {}
        self.cc_current_gen: int | None = None
        self.cc_meta_manifest_kind: str = "absent"  # "file" | "absent"
        self.cc_meta_bytes: bytes | None = None
        self.cc_meta_erased: bool = False
        self.cc_metas_erased: set[bytes] = set()

        # Vault model for vscode (lines=False)
        self.vs_source: str | None = None
        self.vs_expected_convs: list | None = None
        self.vs_ws_present: bool = False
        self.vs_ws_erased: bool = False
        self.vs_whole_erased: bool = False

    def teardown(self) -> None:
        self._tmp.cleanup()

    def _write_cc_file(self) -> None:
        self.cc_path.write_bytes(b"".join(self.live_lines) + self.live_tail)

    @rule()
    def append_complete_line(self) -> None:
        # If there was a partial tail, replace/complete it with a fresh complete line
        self.seq += 1
        secret = f"SECRET_SF_{self.seq:04d}".encode()
        line = _claude_line(self.seq, secret.decode())
        self.live_tail = b""
        self.live_tail_secret = None
        self.live_lines.append(line)
        self.live_secrets.append(secret)
        self._write_cc_file()

    @rule()
    def write_partial_tail(self) -> None:
        self.seq += 1
        secret = f"PARTIAL_SF_{self.seq:04d}".encode()
        self.live_tail = b'{"type":"user","partial":"' + secret
        self.live_tail_secret = secret
        self._write_cc_file()

    @rule()
    @precondition(lambda self: len(self.live_lines) >= 2)
    def truncate_cc_file(self) -> None:
        # Shrink file by 1 line (forces rawcask to fork a new generation on next capture)
        self.live_lines.pop()
        self.live_secrets.pop()
        self.live_tail = b""
        self.live_tail_secret = None
        self._write_cc_file()

    @rule(present=st.booleans(), label=st.sampled_from(["Explore", "Plan", "Review"]))
    def mutate_meta_sidecar(self, present: bool, label: str) -> None:
        if present:
            data = json.dumps({"agentType": label, "description": f"desc-{label}"}).encode("utf-8")
            self.meta_path.write_bytes(data)
            self.live_meta = data
        else:
            self.meta_path.unlink(missing_ok=True)
            self.live_meta = None

    @rule()
    @precondition(lambda self: self.cc_path.is_file() and (bool(self.live_lines) or bool(self.live_tail)))
    def capture_claude(self) -> None:
        res = capture_source(self.vault, claude_code.HARNESS, self.cc_path, target=256, force=True)
        self.cc_source = res.source
        gno = res.address.generation
        assert gno is not None
        self.cc_current_gen = gno

        gen_model = self.cc_gens.get(gno)
        if gen_model is None:
            gen_model = _GenModel()
            self.cc_gens[gno] = gen_model
        # With force=True, rawcask seals every complete line plus any partial tail
        gen_model.complete_lines = list(self.live_lines)
        gen_model.partial_tail = self.live_tail
        gen_model.line_secrets = {i + 1: sec for i, sec in enumerate(self.live_secrets)}
        if self.live_tail and self.live_tail_secret is not None:
            gen_model.line_secrets[len(self.live_lines) + 1] = self.live_tail_secret

        if self.live_meta is not None:
            self.cc_meta_manifest_kind = "file"
            # New bytes create a new un-erased generation; identical bytes keep prior erased state
            if self.cc_meta_bytes != self.live_meta:
                self.cc_meta_erased = False
            self.cc_meta_bytes = self.live_meta
        else:
            self.cc_meta_manifest_kind = "absent"

    @rule(data=st.data())
    @precondition(
        lambda self: self.cc_current_gen is not None
        and any(
            n not in self.cc_gens[self.cc_current_gen].erased
            for n in range(1, self.cc_gens[self.cc_current_gen].sealed_count + 1)
        )
    )
    def erase_claude_line(self, data: st.DataObject) -> None:
        assert self.cc_source is not None and self.cc_current_gen is not None
        gm = self.cc_gens[self.cc_current_gen]
        candidates = [n for n in range(1, gm.sealed_count + 1) if n not in gm.erased]
        self._erase_claude_line(data.draw(st.sampled_from(candidates)))

    def _erase_claude_line(self, line_no: int) -> None:
        assert self.cc_source is not None and self.cc_current_gen is not None
        gm = self.cc_gens[self.cc_current_gen]
        erase_source(self.vault, Address("laptop", self.cc_source, self.cc_current_gen, line_no), reason="redact")
        gm.erased.add(line_no)
        # The file's other generations lose the line too where they say the same there, and nothing else
        for other in self.cc_gens.values():
            if other.texts[line_no - 1 : line_no] == [gm.texts[line_no - 1]]:
                other.erased.add(line_no)

        # If no other un-erased generation still holds this secret, verify physical chunk removal!
        secret = gm.line_secrets.get(line_no)
        if secret is not None:
            still_live = any(
                (other_g != self.cc_current_gen or other_n != line_no)
                and other_n not in other_gm.erased
                and other_sec == secret
                for other_g, other_gm in self.cc_gens.items()
                for other_n, other_sec in other_gm.line_secrets.items()
            )
            if not still_live:
                for zst in (self.vault_root / "chunks").glob("*/*.zst"):
                    assert secret not in rawcask_zstd.decompress(zst.read_bytes())

    @rule()
    @precondition(lambda self: bool(self.cc_metas_erased) or any(gm.erased for gm in self.cc_gens.values()))
    def pass_erasures_on(self) -> None:
        """What a later capture brought back is erased again where it is the erased text, and never where it is not."""
        assert self.cc_source is not None
        unsure = {at.generation for at in spread_erasures(self.vault).held_by}
        before = {g: set(gm.erased) for g, gm in self.cc_gens.items()}
        for g, gm in self.cc_gens.items():
            at = Address("laptop", self.cc_source, g)
            gm.erased = {line.address.line or 0 for line in self.vault.lines(at) if line.data is None}
            said = {n for other, lost in before.items() for n in lost if self.cc_gens[other].texts[:n] == gm.texts[:n]}
            assert before[g] <= gm.erased
            assert all(
                any(n in lost and self.cc_gens[other].texts[n - 1] == gm.texts[n - 1] for other, lost in before.items())
                for n in gm.erased
            )
            assert said <= gm.erased or g in unsure
        self.cc_meta_erased = self.cc_meta_erased or self.cc_meta_bytes in self.cc_metas_erased

    @rule()
    @precondition(
        lambda self: self.cc_source is not None and self.cc_meta_bytes is not None and not self.cc_meta_erased
    )
    def erase_claude_meta(self) -> None:
        assert self.cc_source is not None
        assert self.cc_meta_bytes is not None
        gens = self.vault.generation(Address("laptop", f"{self.cc_source}/side/meta")).address.generation or 0
        for number in range(1, gens + 1):
            with contextlib.suppress(VaultError):  # erased before
                self.cc_metas_erased.add(self.vault.read(Address("laptop", f"{self.cc_source}/side/meta", number)))
        erase_source(self.vault, Address("laptop", f"{self.cc_source}/side/meta"), reason="redact meta")
        self.cc_meta_erased = True

    @rule(text=st.sampled_from(["alpha", "beta", "gamma"]), with_ws=st.booleans())
    @precondition(lambda self: not self.vs_whole_erased)
    def capture_vscode_snapshot(self, text: str, with_ws: bool) -> None:
        patch = {
            "kind": 0,
            "v": {
                "version": 3,
                "sessionId": "vs-sf",
                "creationDate": 1700000000000,
                "requests": [
                    {
                        "requestId": "r1",
                        "responseId": "rsp1",
                        "timestamp": 1700000000000,
                        "message": {"text": f"prompt {text}"},
                        "response": [{"value": f"answer {text}"}],
                    }
                ],
            },
        }
        self.vs_path.write_text(json.dumps(patch) + "\n", encoding="utf-8")
        if with_ws:
            ws_data = json.dumps({"folder": f"file:///ws/{text}"})
            old_ws = self.vs_ws_path.read_text(encoding="utf-8") if self.vs_ws_path.exists() else None
            self.vs_ws_path.write_text(ws_data, encoding="utf-8")
            if old_ws != ws_data:
                self.vs_ws_erased = False
            self.vs_ws_present = True
        else:
            self.vs_ws_path.unlink(missing_ok=True)
            self.vs_ws_present = False

        # Snapshot direct assemble BEFORE capture/any later mutation
        self.vs_expected_convs = assemble(open_file(vscode.HARNESS, self.vs_path)).conversations
        res = capture_source(self.vault, vscode.HARNESS, self.vs_path)
        self.vs_source = res.source

    @rule()
    @precondition(lambda self: self.vs_source is not None and not self.vs_whole_erased)
    def erase_vscode_whole(self) -> None:
        assert self.vs_source is not None
        erase_source(self.vault, Address("laptop", self.vs_source), reason="wipe vscode", gc=True)
        self.vs_whole_erased = True

    def _erased_texts(self) -> set[bytes]:
        """What was said in lines that are erased in every generation that has them."""
        lines = [(sec, n in gm.erased) for gm in self.cc_gens.values() for n, sec in gm.line_secrets.items()]
        return {sec for sec, _ in lines} - {sec for sec, erased in lines if not erased}

    @rule(name=st.sampled_from(PEOPLE))
    @precondition(lambda self: self.cc_source is not None or self.vs_source is not None)
    def push_to_an_account(self, name: str) -> None:
        """This machine is a server too, and somebody pushes what the vault holds by now to their account on it: two
        people come to hold one session, each as far as they pushed it, with the erasures that were made by then."""
        push(self.own, Store(*account_dirs(self.accounts, name), "hub"))
        self.erased_in[name] = self._erased_texts()

    @rule(
        taken_back=st.booleans(),
        cut_off=st.booleans(),
        pushing=st.none() | st.tuples(st.sampled_from(PEOPLE), st.integers(1, 6)),
    )
    @precondition(lambda self: self.cc_source is not None or self.vs_source is not None)
    def back_up_everything(self, taken_back: bool, cut_off: bool, pushing: tuple[str, int] | None) -> None:
        """A backup, the first or a later one into the same folder, holds every store as it reads, and nothing that was
        erased there. One that was cut off, at any point, or during which somebody pushed, holds no log that names what
        is neither there nor said to be erased: least of all for a line ``taken_back`` as soon as it was captured."""
        if taken_back:
            self.append_complete_line()
            self.capture_claude()
            self._erase_claude_line(len(self.live_lines))
        target = self.root / "backup"

        def run() -> BackupResult:
            done = back_up(
                target,
                vault_dir=self.own.vault,
                annotations_dir=self.own.annotations,
                legacy_db=None,
                accounts_dir=self.accounts,
            )
            assert not done.accounts_left_out and set(done.accounts) == self.erased_in.keys()
            return done

        stood = None
        while cut_off:  # each run puts one more file in place, until the last has nothing left to do
            with _cut_off_after_one_file(), contextlib.suppress(KeyboardInterrupt):
                run()
                cut_off = False
            _read_all(target)
            stands = {(path, path.stat().st_size) for path in target.rglob("*.*")}
            assert not cut_off or stands != stood, "a run that was cut off got no further than the one before it"
            stood = stands
        if pushing is not None and pushing[0] in self.erased_in:
            name, reads = pushing
            theirs = Store(*account_dirs(self.accounts, name), "hub")
            with _pushed_meanwhile(self.own, theirs, reads):
                run()
            self.erased_in[name] = self._erased_texts()
            _read_all(target)
        run()

        folders = {None: (self.vault_root, target / "vault")}
        for name in self.erased_in:
            folders[name] = account_dirs(self.accounts, name)[0], account_dirs(target / "accounts", name)[0]
        assert (target / "accounts").exists() is bool(self.erased_in)
        for name, (vault, kept) in folders.items():
            source, copy = Reader(vault), Reader(kept)
            assert list(copy.sources()) == list(source.sources())
            assert _said(copy) == _said(source)
            texts = [rawcask_zstd.decompress(zst.read_bytes()) for zst in kept.glob("chunks/*/*.zst")]
            for secret in self._erased_texts() if name is None else self.erased_in[name]:
                assert not any(secret in text for text in texts)

        held = {path: path.stat().st_ino for path in target.rglob("*.*") if path.name != MARKER}
        assert run().files_written == 1
        assert {path: path.stat().st_ino for path in target.rglob("*.*") if path.name != MARKER} == held

    @invariant()
    def primary_listing_excludes_envelope_children(self) -> None:
        cc_primaries = list_primary_sources(self.analyzer, claude_code.HARNESS)
        expected_cc = [Address("laptop", self.cc_source)] if self.cc_source is not None else []
        assert cc_primaries == expected_cc

        vs_primaries = list_primary_sources(self.analyzer, vscode.HARNESS)
        expected_vs = [Address("laptop", self.vs_source)] if self.vs_source is not None else []
        assert vs_primaries == expected_vs

    @invariant()
    def claude_headless_decode_matches_oracle(self) -> None:
        if self.cc_source is None or self.cc_current_gen is None:
            return
        gm = self.cc_gens[self.cc_current_gen]
        at = Address("laptop", self.cc_source, self.cc_current_gen)
        env = reconstruct_bundle(
            self.analyzer, claude_code.HARNESS, at, tail=False, peel_unterminated=True, erased_policy="tombstone"
        )

        assert env.generation.terminated is (not bool(gm.partial_tail))
        assert env.peeled_held is bool(gm.partial_tail)
        partial_erased = bool(gm.partial_tail) and (len(gm.complete_lines) + 1 in gm.erased)
        assert env.bundle.held == (b"" if (not gm.partial_tail or partial_erased) else gm.partial_tail)
        assert env.erased_lines == tuple(sorted(gm.erased))

        offset = 0
        assert len(env.bundle.lines) == len(gm.complete_lines)
        for idx, raw in enumerate(gm.complete_lines):
            n = idx + 1
            if n in gm.erased:
                assert env.bundle.lines[idx] == Line(n, None, None)
            else:
                assert env.bundle.lines[idx] == Line(n, offset, raw)
            offset += len(raw)

        expected_meta = (
            self.cc_meta_bytes if (self.cc_meta_manifest_kind == "file" and not self.cc_meta_erased) else None
        )
        assert env.bundle.side.get("meta") == expected_meta
        expected_erased_roles = ("meta",) if (self.cc_meta_manifest_kind == "file" and self.cc_meta_erased) else ()
        assert env.erased_side_roles == expected_erased_roles

        assembled = assemble(env.bundle)
        erased_complete = sum(1 for n in gm.erased if n <= len(gm.complete_lines))
        assert assembled.ledger.lines["erased"] == erased_complete
        assert sum(assembled.ledger.lines.values()) == len(gm.complete_lines) + (1 if env.bundle.held else 0)

        if gm.erased or expected_erased_roles:
            with pytest.raises(VaultError) as exc_info:
                reconstruct_bundle(self.analyzer, claude_code.HARNESS, at, erased_policy="error")
            assert exc_info.value.code == "erased"

    @invariant()
    def vscode_headless_decode_matches_oracle(self) -> None:
        if self.vs_source is None:
            return
        at = Address("laptop", self.vs_source)
        if self.vs_whole_erased:
            with pytest.raises(VaultError) as exc_info:
                reconstruct_bundle(self.analyzer, vscode.HARNESS, at)
            assert exc_info.value.code == "erased"
            return

        # Copy vault into an isolated headless dir to ensure zero dependency on origin
        with tempfile.TemporaryDirectory(prefix="siftd_vs_hl_") as hl_tmp:
            dst = Path(hl_tmp) / "vault_copy"
            dst.mkdir()
            with sync_lock(self.vault_root):
                shutil.copy2(self.vault_root / "vault.json", dst / "vault.json")
                if (self.vault_root / "chunks").exists():
                    shutil.copytree(self.vault_root / "chunks", dst / "chunks")
                if (self.vault_root / "devices").exists():
                    shutil.copytree(self.vault_root / "devices", dst / "devices")
            hl_vault = Vault(dst, device="headless")
            env = reconstruct_bundle(hl_vault, vscode.HARNESS, at)
            assert assemble(env.bundle).conversations == self.vs_expected_convs


TestCaptureEraseHeadlessOracle = CaptureEraseHeadlessMachine.TestCase
TestCaptureEraseHeadlessOracle.settings = settings(max_examples=60, stateful_step_count=30, deadline=None)


# ---------------------------------------------------------------------------
# Stateful exchange between two machines and the store they share
# ---------------------------------------------------------------------------

_SPOKES = ("laptop", "bench")


class _Unreliable:
    """A side that is cut off at the ``last`` call: before it does anything, or after, so that its answer is lost."""

    def __init__(self, side: Store, last: int, *, answered: bool) -> None:
        self._side, self._left, self._answered = side, last, answered

    def __getattr__(self, name: str) -> Any:
        call = getattr(self._side, name)

        def cut(*args: Any) -> Any:
            self._left -= 1
            if self._left == 0 and not self._answered:
                raise ConnectionError(name)
            answer = call(*args)
            if self._left == 0:
                raise ConnectionError(name)
            return answer

        return cut


class ExchangeMachine(RuleBasedStateMachine):
    """Two machines write, capture, erase, tag, push and pull, and are cut off at any point.

    Both have a session of their own and a copy of one session. Every line is written once, so its text names it.
    """

    def __init__(self) -> None:
        super().__init__()
        self._tmp = tempfile.TemporaryDirectory(prefix="siftd_exchange_")
        self.root = Path(self._tmp.name)
        self.stores = {name: Store(self.root / name / "vault", self.root / name / "tags", name) for name in self._names}
        for name, store in self.stores.items():
            (self.root / name / "logs").mkdir(parents=True)
            Vault(store.vault, name)
        self.count = 0
        self.written: dict[tuple[str, str], list[bytes]] = {}
        self.erased: set[bytes] = set()
        self.tagged: list[AnnotationEvent] = []

    _names = (*_SPOKES, "hub")

    def teardown(self) -> None:
        self._tmp.cleanup()

    @rule(device=st.sampled_from(_SPOKES), shared=st.booleans(), lines=st.integers(1, 3))
    def write_and_capture(self, device: str, shared: bool, lines: int) -> None:
        source = "claude_code/both" if shared else f"claude_code/{device}"
        said = self.written.setdefault((device, source), [])
        other = self.written.get(("bench" if device == "laptop" else "laptop", source), []) if shared else []
        for _ in range(lines):
            if len(said) < len(other):
                said.append(other[len(said)])  # the machines hold one log, one of them perhaps less of it
            else:
                self.count += 1
                said.append(f"text-{self.count:05d}\n".encode())
        path = self.root / device / "logs" / f"{source.rpartition('/')[2]}.jsonl"
        path.write_bytes(b"".join(said))
        Vault(self.stores[device].vault, device).capture(source, path, target=30, force=True)

    @rule(name=st.sampled_from(_names), pick=st.integers(0, 50))
    def erase_line(self, name: str, pick: int) -> None:
        vault = Vault(self.stores[name].vault, name)
        lines = [line for at in vault.sources() for line in vault.lines(at) if line.data is not None]
        if lines:
            line = lines[pick % len(lines)]
            assert line.data is not None
            erase_source(vault, line.address, reason="exchange")
            self.erased.add(line.data)

    @rule(name=st.sampled_from(_names), tag=st.sampled_from("ab"), state=st.sampled_from(["present", "absent"]))
    def tag_session(self, name: str, tag: str, state: Literal["present", "absent"]) -> None:
        at = f"2026-12-22T10:{len(self.tagged) // 60:02d}:{len(self.tagged) % 60:02d}Z"
        args = {"target": "session:claude_code/both", "tag": tag, "state": state, "by": name, "at": at}
        self.tagged.append(append_annotation(self.stores[name].annotations, name, **args))

    def _exchange(self, name: str, hub: Store | _Unreliable) -> None:
        assert not push(self.stores[name], cast(Store, hub)).left_out
        assert not pull(self.stores[name], cast(Store, hub)).left_out

    @rule(name=st.sampled_from(_SPOKES), last=st.integers(1, 12), answered=st.booleans())
    def exchange_until_cut_off(self, name: str, last: int, answered: bool) -> None:
        with contextlib.suppress(ConnectionError):
            self._exchange(name, _Unreliable(self.stores["hub"], last, answered=answered))

    @rule()
    def exchange_everything(self) -> None:
        """Whatever was cut off before, two rounds bring every store to the same state, with nothing erased in it."""
        unsure: set[Address] = set()
        for _ in range(2):
            for name in _SPOKES:
                self._exchange(name, self.stores["hub"])
                for store in (self.stores[name], self.stores["hub"]):
                    unsure.update(spread_erasures(Vault(store.vault, store.device)).held_by)
        for name in _SPOKES:
            self._exchange(name, self.stores["hub"])
        self._exchange("laptop", self.stores["hub"])

        held = [{device: store.held(device) for device in store.devices()} for store in self.stores.values()]
        assert held[0] == held[1] == held[2]
        reader = Reader(self.stores["hub"].vault)
        spared = {self.written[at.device, at.source][n] for at in unsure for n in range(len(list(reader.lines(at))))}
        for store in self.stores.values():
            assert fold_annotations(read_annotations(store.annotations)) == fold_annotations(self.tagged)
            Vault(store.vault, store.device).settle()
            for zst in store.vault.glob("chunks/*/*.zst"):
                kept = set(rawcask_zstd.decompress(zst.read_bytes()).splitlines(keepends=True))
                assert not kept & (self.erased - spared)

    @invariant()
    def every_store_reads_what_was_written(self) -> None:
        for name, store in self.stores.items():
            vault = Reader(store.vault)
            for at in vault.sources():
                said = self.written[at.device, at.source]
                for line in vault.lines(at):
                    text = said[(line.address.line or 0) - 1]
                    assert line.data == text or (line.data is None and text in self.erased)
                if at.device == name:
                    assert len(list(vault.lines(at))) == len(said)


TestExchange = ExchangeMachine.TestCase
TestExchange.settings = settings(max_examples=60, stateful_step_count=25, deadline=None)
