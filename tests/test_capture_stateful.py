"""Hypothesis property tests and stateful capture/erase/headless-decode oracle."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import itertools
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal, cast
from unittest.mock import patch
from urllib.parse import unquote

import pytest
import rawcask._zstd as rawcask_zstd
from harnesslog import Line, assemble, cache_key, open_file
from harnesslog.decoders import claude_code, pi_roam, vscode
from hypothesis import assume, event, example, given, settings, target
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, precondition, rule
from rawcask import Address, Generation, Reader, Span, Vault, VaultError, normalize_device
from verify.helpers import RoamSession, stopped_at, vault_clock

from siftd.annotations import (
    AnnotationEvent,
    append_annotation,
    append_annotations,
    fold_annotations,
    read_annotations,
)
from siftd.capture import (
    capture_source,
    classify_vault_source,
    encode_segment,
    erase_source,
    erase_sources,
    reconstruct_bundle,
    scan_vault_sources,
    spread_erasures,
    sync_lock,
)
from siftd.capture.exchange import (
    ANNOTATIONS,
    ERASURES,
    MAX_REFUSED,
    Chosen,
    Damaged,
    Diverged,
    ExchangeError,
    Held,
    Misplaced,
    Offer,
    Parcel,
    StandIn,
    Store,
    Tail,
    TooLarge,
    Unexplained,
    device_named,
    erasures_left_out,
    log_of,
    pull,
    push,
    source_of,
    words_of,
)
from siftd.capture.vault import LINE_COSTS, kept_of, names_and_reason, naming, note_received, received_logs
from siftd.capture.wire import (
    MAX_NAMED,
    MAX_WORDS,
    held_from_json,
    held_to_json,
    parcel_from_json,
    parcel_to_json,
    refusal_from_json,
    refusal_to_json,
)
from siftd.ids import OLD_KINDS, folder_ref, imported_source, project_ref, repository_ref, session_id
from siftd.index.fingerprints import scan_vault_fingerprints
from siftd.index.lineage import candidate_parent_refs
from siftd.index.projects import KNOWN, Facts, Placed, Said, place_all, places_over, where_it_ran
from siftd.index.query import CapturedLog, OwnConversation
from siftd.keys import as_device
from siftd.paths import account_dirs, list_accounts
from siftd.surface.backup import MARKER, BackupResult, back_up
from siftd.surface.ops import CallContext, update_index_of
from siftd.surface.sync import Going
from siftd.surface.sync_desk import SyncDesk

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


_HELD = st.builds(
    lambda data, whole: replace(Held.of(data), whole=None if whole is None else Held.of(whole)),
    st.binary(max_size=8),
    st.none() | st.binary(max_size=8),
)
_SHA = st.sampled_from(["0" * 64, "f" * 64, "0" * 63, "F" * 64, "../etc"])
_N = st.sampled_from([-1, 0, 3, "03", 10**30])
_JSON = st.recursive(
    st.none() | st.booleans() | st.integers(-1, 3) | st.text(max_size=3) | _SHA | st.builds("{} {}".format, _N, _SHA),
    lambda inner: st.lists(inner, max_size=3)
    | st.dictionaries(
        st.sampled_from(["tails", "log", "after", "data", "chunks", "stand_ins", "x"]), inner, max_size=5
    ),
    max_leaves=12,
)


@given(
    tails=st.lists(
        st.builds(
            Tail,
            log=st.text(max_size=8),
            after=_HELD,
            data=st.text(st.characters(codec="utf-8"), max_size=20).map(str.encode),
            chunks=st.lists(_SHA.filter(lambda sha: sha in ("0" * 64, "f" * 64)), max_size=3).map(tuple),
            stand_ins=st.lists(
                st.builds(StandIn, st.integers(1, 3), st.integers(1), st.just("0" * 64)), max_size=2
            ).map(tuple),
        ),
        max_size=3,
    ),
    held=st.dictionaries(st.text(max_size=8), _HELD, max_size=3),
)
@settings(deadline=None)
def test_an_exchange_crosses_the_wire_as_it_was(tails: list[Tail], held: dict[str, Held]) -> None:
    parcel = Parcel(tuple(tails))
    assert parcel_from_json(json.loads(json.dumps(parcel_to_json(parcel)))) == parcel
    back = held_from_json(json.loads(json.dumps(held_to_json(held))))
    assert back == held and [there.whole for there in back.values()] == [there.whole for there in held.values()]
    lines = ["0" * 64, "f" * 64]
    for refusal in (ExchangeError("a"), Diverged("b"), Unexplained("c"), Damaged("d"), Misplaced("e", lines)):
        back = refusal_from_json(json.loads(json.dumps(refusal_to_json(refusal))))
        assert (type(back), str(back)) == (type(refusal), str(refusal))
        assert not isinstance(back, Misplaced) or back.lines == {*lines}
    many = Misplaced("e" * 1000, (f"{n:064x}" for n in range(2 * MAX_NAMED)))
    assert len(said := json.dumps(refusal_to_json(many))) <= MAX_WORDS
    assert isinstance(back := refusal_from_json(json.loads(said)), Misplaced) and len(back.lines) == MAX_NAMED


@given(raw=_JSON | st.fixed_dictionaries({"tails": st.lists(_JSON, max_size=2)}))
def test_what_is_no_exchange_is_refused_as_one(raw: Any) -> None:
    """Whatever a stranger sends is read as an exchange or refused in its words, never anything else."""
    for read, write in ((parcel_from_json, parcel_to_json), (held_from_json, held_to_json)):
        try:
            taken = cast(Any, read)(raw)
        except ExchangeError:
            continue
        assert cast(Any, read)(cast(Any, write)(taken)) == taken
    assert refusal_from_json(raw) is None


_TOUCHED: list[str] | None = None  # every path that is opened or made, while somebody wants to know
_TOUCHES = frozenset({"open", "os.mkdir", "os.link", "os.rename", "os.remove", "os.symlink", "os.scandir"})


def _note_touched(event: str, args: tuple[Any, ...]) -> None:
    if _TOUCHED is not None and event in _TOUCHES:
        named = [os.fsdecode(arg) for arg in args[:2] if isinstance(arg, (str, bytes, os.PathLike))]
        _TOUCHED.extend(os.path.realpath(path) for path in named if os.path.isabs(path))  # others: a folder's clearing


sys.addaudithook(_note_touched)

_PIECES = st.sampled_from(
    ["..", ".", "", "~", "x", "X", "claude_code", "both", "%2e%2e", "%2E%2E", "%58", "a\0b", "\\"]
)


@given(
    pieces=st.lists(_PIECES, max_size=5),
    up=st.integers(0, 12),
    target=st.sampled_from(["", "canary", "theirs/tags/laptop", "theirs/vault/devices/laptop/erasures"]),
    ends=st.sampled_from([("sources/", ".jsonl"), ("sources/", ""), ("", ".jsonl"), ("", "")]),
    device=st.sampled_from(["laptop", "../laptop", "..", "Laptop", ""]),
    after=st.sampled_from([0, 4]),
)
@settings(max_examples=400, deadline=None)
def test_no_name_that_comes_in_leads_out_of_its_store(
    pieces: list[str], up: int, target: str, ends: tuple[str, str], device: str, after: int
) -> None:
    """A device and a log are named by whoever pushes or asks, and each name is part of a path. Whatever they say, no
    file outside their own store is read, made or changed, whether it is refused or not."""
    global _TOUCHED
    with tempfile.TemporaryDirectory(prefix="siftd_names_") as tmp:
        root = Path(os.path.realpath(tmp))
        theirs = root / "theirs"
        outside = [root / "canary.jsonl", theirs / "tags/laptop.jsonl", theirs / "vault/devices/laptop/erasures.jsonl"]
        for path in outside:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"own\nits\n")
        store = Store(root / "mine" / "vault", root / "mine" / "tags", "hub")
        (root / "mine" / "vault" / "devices" / "laptop" / "sources" / "x").mkdir(parents=True)  # as after a push
        absolute = [str(root / target)[1:]] if target else []
        log = "/".join([*pieces, *[".."] * (up + 12 * bool(target)), *absolute]).join(ends)
        said = Held(after, hashlib.sha256(b"own\n"[:after]).hexdigest())
        given_back: list[bytes] = []
        touched = _TOUCHED = []
        try:
            with contextlib.suppress(ExchangeError):
                store.receive(device, Parcel((Tail(log, said, b'{"generation": 1}\n'),)))
            with contextlib.suppress(ExchangeError):
                given_back += [t.data for parcel in store.parcels(device, {log: said}, [log]) for t in parcel.tails]
            with contextlib.suppress(ExchangeError):
                store.held(device)
        finally:
            _TOUCHED = None
        ours = (str(root / "mine"), os.path.realpath(tempfile.gettempdir()) + "/siftd-parcel-")
        logs = [path for path in touched if path.endswith(".jsonl") or path.startswith(str(root))]
        assert [path for path in logs if not path.startswith(ours)] == []
        assert not any(b"its" in data for data in given_back)
        assert all(path.read_bytes() == b"own\nits\n" for path in outside)


_SHAS = ["0" * 64, "f" * 64]
_VALUES = st.sampled_from(
    [0, 1, 2, 3, 10**30, -1, None, True, "", "lines", "blob", *_SHAS, [], {}, "cap:laptop/claude_code/s@1:1", "cap:x"]
    + ["../../../x", "cap:laptop/../../x@1:1", "cap:../laptop/s@1:1"]
)
_KEYS = ["v", "generation", "shape", "chunks", "through_line", "through_byte", "terminated", "path"]
_KEYS += ["target", "tag", "state", "at", "by", "edge"]
_KEYS += ["erase", "replace", "lines", "first_byte", "bytes", "original", "replacement", "reason", "when"]


@given(data=st.data())
@settings(max_examples=150, deadline=None)
def test_no_parcel_leaves_a_store_that_cannot_be_read(data: st.DataObject) -> None:
    """Records as siftd writes them, with a value changed, left out or put in anywhere: each is taken in and read, or
    refused with nothing changed. A log that a vault trips over would lock an account out for good."""
    with tempfile.TemporaryDirectory(prefix="siftd_fuzz_") as tmp:
        root = Path(tmp)
        hub, laptop = (Store(root / name / "vault", root / name / "tags", name) for name in ("hub", "laptop"))
        vault = Vault(laptop.vault, "laptop")
        for n in range(3):
            path = root / "s.jsonl"
            path.write_bytes(b"".join(b"line %d\n" % i for i in range(2 * n + 2)))
            vault.capture("claude_code/s", path, target=20, force=True)
        push(laptop, hub)
        erase_source(vault, Address("laptop", "claude_code/s", 1, data.draw(st.integers(1, 6))), reason="fuzz")
        append_annotation(
            laptop.annotations, "laptop", target="session:claude_code/s", tag="t", state="present", by="me"
        )
        tails = [t for p in laptop.parcels("laptop", {}) for t in p.tails]
        tail = data.draw(st.sampled_from(tails))
        records = [json.loads(line) for line in tail.data.splitlines()]
        for _ in range(data.draw(st.integers(1, 3))):
            record = data.draw(st.sampled_from(records))
            if (chunks := record.get("chunks")) and isinstance(chunks, list) and data.draw(st.booleans()):
                record = data.draw(st.sampled_from([c for c in chunks if isinstance(c, dict)] or [record]))
            if data.draw(st.booleans()):
                record[data.draw(st.sampled_from([*_KEYS, "sha256", "first_line"]))] = data.draw(_VALUES)
            elif chunks and isinstance(chunks, list) and data.draw(st.booleans()):
                chunks.append(data.draw(st.sampled_from(chunks)))
            elif record:
                record.pop(data.draw(st.sampled_from(sorted(record))))
        changed = b"".join(json.dumps(record).encode() + b"\n" for record in records)
        before = {p: p.read_bytes() for p in hub.vault.rglob("*.jsonl")}
        target = data.draw(st.sampled_from([hub, Store(root / "new" / "vault", root / "new" / "tags", "new")]))
        parcel = Parcel((Tail(tail.log, tail.after, changed, tail.chunks),))
        Vault(target.vault, target.device)
        try:
            while lacking := target.receive("laptop", parcel):
                target.stage(laptop.chunks(lacking))
        except ExchangeError:
            assert target is not hub or before == {p: p.read_bytes() for p in hub.vault.rglob("*.jsonl")}
        reader = Reader(target.vault)
        for at in reader.sources():
            for number in sorted({r["generation"] for r in _manifest(target, at)}):
                gen = reader.generation(Address(at.device, at.source, number))
                lines = list(reader.lines(gen.address))
                assert len(lines) == gen.through_line
                assert gen.erased or sum(len(line.data or b"") for line in lines) == gen.through_byte
        fold_annotations(read_annotations(target.annotations))
        push(laptop, hub)  # and it goes on as if nothing had been sent
        assert target is not hub or [*Reader(hub.vault).lines(Address("laptop", "claude_code/s", 1))]


_HOWS = ["honest", "as long", "uneven", "longer", "too few", "far longer", "blank", "the next chunk"]


def _forged(how: str, lines: list[bytes], left: list[int], following: list[bytes]) -> list[bytes]:
    """Something to stand in for ``lines``, of which only those at the places ``left`` are not erased."""
    text = [line if i in left else b"\n" for i, line in enumerate(lines)]
    first, last = left[0], left[-1]
    match how:
        case "as long":
            return [line.upper() for line in text]
        case "uneven":
            text[first], text[last] = b"X" + text[first], text[last][1:] or b"\n"
        case "longer":
            text[first] = b"X" + text[first]
        case "too few":
            text.pop(first)
        case "far longer":
            text[first] = b"X" * 99_999 + b"\n"
        case "blank":
            return [b"\n"] * len(text)
        case "the next chunk":
            return following
    return text


@given(
    lines=st.lists(st.sampled_from([b"a\n", b"bb\n", b"cc\n", b"dddd\n", b"\n"]), min_size=3, max_size=9),
    gone=st.sets(st.integers(0, 8), min_size=1, max_size=3),
    pick=st.integers(0, 2),
    how=st.sampled_from(_HOWS),
    here=st.sampled_from(["nothing", "nothing", "whole", "what is left"]),
    sender=st.sampled_from(["honest", "lying", "lying", "silent"]),
    apart=st.booleans(),
)
@example([b"a\n", b"bb\n", b"dddd\n", b"a\n", b"cc\n", b"dddd\n"], {0}, 0, "the next chunk", "nothing", "honest", True)
@example(
    [b"a\n", b"bb\n", b"dddd\n", b"a\n", b"cc\n", b"dddd\n"], {0, 3}, 0, "the next chunk", "nothing", "honest", False
)
@example([b"bb\n", b"dddd\n", b"bb\n", b"a\n"], {1}, 0, "the next chunk", "nothing", "lying", False)
@example([b"a\n", b"bb\n", b"cc\n", b"a\n", b"\n", b"cc\n"], {1, 3}, 1, "honest", "nothing", "silent", False)
@example([b"bb\n", b"dddd\n", b"bb\n", b"cccc\n"], {1}, 0, "the next chunk", "nothing", "lying", False)
@example([b"dddd\n", *[b"a\n"] * 3, b"dddd\n", b"a\n"], {0, 2, 5}, 0, "the next chunk", "nothing", "lying", False)
@example(  # what stood in for it, and it itself, are both the text of other places
    [b"bb\n", b"a\n", b"bb\n", b"bb\n", b"a\n", b"bb\n", b"a\n", b"a\n", b"cc\n"],
    {0, 3, 6},
    *(1, "the next chunk", "nothing", "lying", False),
)
@settings(max_examples=250, deadline=None)
def test_what_stands_in_for_text_is_believed_only_where_none_of_it_is_here(
    lines: list[bytes], gone: set[int], pick: int, how: str, here: str, sender: str, apart: bool
) -> None:
    """Any device's log may say that any text stands in for a chunk that something was erased from. A store that has the
    chunk, or what was left of it, goes by that. One with nothing of it takes what the sender itself reads there, if
    there may be so much of it. Nothing that is not read is kept, and what is read costs what is kept."""
    gone = {n for n in gone if n < len(lines)}
    with tempfile.TemporaryDirectory(prefix="siftd_stand_in_") as tmp:
        root, at = Path(tmp), Address("laptop", "claude_code/s", 1)
        hub, laptop = (Store(root / name / "vault", root / name / "tags", name) for name in ("hub", "laptop"))
        vault, taker = Vault(laptop.vault, "laptop"), Vault(hub.vault, "hub")
        (path := root / "s.jsonl").write_bytes(b"".join(lines))
        vault.capture(at.source, path, target=8, force=True)
        if here == "whole":
            push(laptop, hub)
        for n in sorted(gone):
            erase_source(vault, replace(at, line=n + 1), reason="stand-in")
        if here == "what is left":
            push(laptop, hub)
        chunks = vault.generation(at).chunks
        ranges = [range(c.first_line - 1, c.first_line - 1 + c.lines) for c in chunks]
        in_part = [i for i, which in enumerate(ranges) if 0 < len(gone.intersection(which)) < len(which)]
        assume(in_part)
        chunk, which = chunks[pick := in_part[pick % len(in_part)]], ranges[pick]
        following = [b"\n" if n in gone else lines[n] for n in ranges[(pick + 1) % len(ranges)]]
        was = lines[which.start : which.stop]
        text = _forged(how, was, [i for i, n in enumerate(which) if n not in gone], following)

        def between(texts: list[bytes]) -> list[int]:
            """The bytes that are not erased, from one erased line to the next."""
            sizes = [0]
            for n, line in zip(which, texts, strict=True):
                sizes = [*sizes, 0] if n in gone else [*sizes[:-1], sizes[-1] + len(line)]
            return sizes

        fits = len(text) == len(was) and between(text) == between(was) and len(b"".join(text)) <= chunk.bytes
        # Where a line is erased it is blank, or as long as that line was, which the record says.
        fits = fits and all(
            n not in gone or len(line) in (1, len(lines[n])) for n, line in zip(which, text, strict=True)
        )
        sha, place = hashlib.sha256(b"".join(text)).hexdigest(), replace(at, line=chunk.first_line)
        claim = {"v": 1, "when": "2026-12-22T10:00:00Z", "replace": str(place), "original": chunk.sha256}
        tails = {tail.log: tail for parcel in laptop.parcels("laptop", {}) for tail in parcel.tails}
        erasures, log = tails[ERASURES], tails[log_of(at.source)]
        stray = hashlib.sha256(b"stray").hexdigest()
        packed = {sha: rawcask_zstd.compress(b"".join(text)), stray: rawcask_zstd.compress(b"stray")}
        packed |= dict(laptop.chunks(Parcel((log,)).chunks))
        erasures = replace(erasures, data=json.dumps({**claim, "replacement": sha}).encode() + b"\n" + erasures.data)
        if sender != "honest":
            others = [one for one in log.stand_ins if one.first_line != chunk.first_line]
            lie = [StandIn(1, chunk.first_line, sha)] if sender == "lying" else []
            log = replace(log, chunks=(*log.chunks, sha, stray), stand_ins=(*others, *lie))
        parcels = [Parcel((erasures,)), Parcel((log,))] if apart else [Parcel((erasures, log))]
        if here == "whole" and apart:
            here = "what is left"
        if chunk.sha256 in Parcel((log,)).chunks:
            here = "whole"  # comes in with the log, as another part of it says the same, or is left with that
        refused = here != "whole" and not (sender == "honest" or sender == "lying" and fits)
        with pytest.raises(Unexplained) if refused else contextlib.nullcontext():
            for parcel in parcels:
                while lacking := hub.receive("laptop", parcel):
                    hub.stage((one, packed[one]) for one in lacking)

        now = [None if n in gone else line for n, line in enumerate(lines)]
        if here == "nothing" and sender == "lying" and fits:
            now[which.start : which.stop] = [None if n in gone else text[i] for i, n in enumerate(which)]
        reads = [[line.data for line in taker.lines(source)] for source in taker.sources()]
        assert reads == ([] if refused and here == "nothing" else [now])
        kept = {p.stem: rawcask_zstd.decompress(p.read_bytes()) for p in hub.vault.rglob("*.zst")}
        read = [part for source in taker.sources() for part in taker.read_from(source)]
        assert set(kept) == {part.sha256 for part in read}
        for found in scan_vault_sources(taker):
            costs = [(part.sha256, len(kept[part.sha256]) + LINE_COSTS * part.lines) for part in read]
            assert found.said == {one: sum(cost for other, cost in costs if other == one) for one in kept}

        if len(log.stand_ins) > 1 or how == "honest":
            back_up(root / "b", vault_dir=hub.vault, annotations_dir=root / "t", legacy_db=None, accounts_dir=None)
            copy = Reader(root / "b" / "vault")
            assert [[line.data for line in copy.lines(source)] for source in copy.sources()] == reads

        if reads == [now] and now[which.start : which.stop] != [None if n in gone else lines[n] for n in which]:
            before = scan_vault_fingerprints(hub.vault, device="hub").fingerprints
            (path := root / "copy.jsonl").write_bytes(b"".join(was))
            Vault(root / "bench" / "vault", "bench").capture("claude_code/copy", path, force=True)
            push(Store(root / "bench" / "vault", root / "bench" / "tags", "bench"), hub)
            assert [line.data for line in taker.lines(at)] == [
                None if n in gone else line for n, line in enumerate(lines)
            ]
            after = scan_vault_fingerprints(hub.vault, device="hub").fingerprints
            assert all(after[log] != seen for log, seen in before.items())  # the index has to read it again


_TEXTS = [b"\n" * 60, b"a\n", b"z" * 900 + b"\n"]
_TEXTS += [hashlib.sha512(b"%d" % n).hexdigest().encode() + b"\n" for n in range(3)]


@given(
    runs=st.lists(st.tuples(st.sampled_from(_TEXTS), st.integers(1, 25)), min_size=1, max_size=4),
    shape=st.sampled_from(["lines", "blob"]),
    lie=st.sampled_from([None, None, "bytes", "lines"]),
    about=st.integers(0, 59),
    by=st.sampled_from([1, 1, 1, -1, 10**9]),
    cut=st.integers(1, 60),
)
@example(runs=[(_TEXTS[0], 4)], shape="lines", lie=None, about=0, by=1, cut=2)  # too much with what was there
@example(runs=[*((t, 1) for t in _TEXTS[3:]), (_TEXTS[2], 3)], shape="blob", lie=None, about=0, by=1, cut=1)
@settings(max_examples=200, deadline=None)
def test_a_log_holds_what_it_says_and_not_the_same_over_and_over(
    runs: list[tuple[bytes, int]], shape: str, lie: str | None, about: int, by: int, cut: int
) -> None:
    """A log may name any chunks, in any order and any number of times, and come in two parts. It is taken in if and
    only if they hold what it says, and that is no more than a log may hold and than may come of what is kept."""
    names = [text for text, often in runs for _ in range(often)]
    most, most_lines, besides, times, line = 2_500, 250, 2_000, 5, 10
    said = [{"sha": hashlib.sha256(t).hexdigest(), "bytes": len(t), "lines": t.count(b"\n")} for t in names]
    said = [{**chunk, "lines": 0} for chunk in said] if shape == "blob" else said
    about %= len(said)
    if lie:
        said[about][lie] += by
    parts = [said[:cut], said[cut:]] if shape == "lines" else [said]  # a file is kept as it is with one record
    packed = {hashlib.sha256(t).hexdigest(): rawcask_zstd.compress(t) for t in _TEXTS}

    def is_right(part: list[dict[str, Any]], so_far: list[dict[str, Any]]) -> bool:
        def comes_to_too_much(chunks: list[dict[str, Any]]) -> bool:
            kept = sum(len(packed[sha]) for sha in {chunk["sha"] for chunk in chunks})
            return sum(chunk["bytes"] + line * chunk["lines"] for chunk in chunks) > besides + times * kept

        size, lines = (sum(chunk[what] for chunk in so_far) for what in ("bytes", "lines"))
        lies = lie is not None and about < len(so_far)
        return not (lies or size > most or lines > most_lines or comes_to_too_much(so_far) or comes_to_too_much(part))

    with (
        tempfile.TemporaryDirectory(prefix="siftd_says_") as tmp,
        patch("siftd.capture.vault.MAX_LOG", most),
        patch("siftd.capture.vault.MAX_LINES", most_lines),
        patch.multiple("siftd.capture.exchange", BESIDES=besides, UNPACKS_TO=times, LINE_COSTS=line),
    ):
        hub, log, at = Store(Path(tmp) / "vault", Path(tmp) / "tags", "hub"), log_of("codex_cli/s"), [1, 0]
        Vault(hub.vault, "hub")
        held, taken = b"", list[dict[str, Any]]()
        for part in filter(None, parts):
            chunks = []
            for chunk in part:
                first = {"first_line": at[0], "lines": chunk["lines"]} if shape == "lines" else {}
                first = {**first, "lines": chunk["lines"]} if chunk["lines"] else first
                chunks.append({"sha256": chunk["sha"], **first, "first_byte": at[1], "bytes": chunk["bytes"]})
                at = [at[0] + chunk["lines"], at[1] + chunk["bytes"]]
            record = {"v": 1, "generation": 1, "shape": shape, "chunks": chunks, "through_byte": at[1]}
            record |= {"through_line": at[0] - 1} if at[0] > 1 else {}
            data = json.dumps(record).encode() + b"\n"
            parcel = Parcel((Tail(log, Held.of(held), data, tuple(chunk["sha"] for chunk in part)),))
            before = {p: p.read_bytes() for p in Path(tmp).rglob("*") if p.is_file()}
            try:
                while lacking := hub.receive("laptop", parcel):
                    hub.stage((sha, packed[sha]) for sha in lacking)
            except ExchangeError:
                assert not is_right(part, taken + part)
                assert {p: p.read_bytes() for p in Path(tmp).rglob("*") if p.is_file()} == before
                break
            assert is_right(part, taken + part)
            held, taken = held + data, taken + part
        if taken:
            assert Reader(hub.vault).read(Address("laptop", "codex_cli/s", 1)) == b"".join(names[: len(taken)])


def _manifest(store: Store, at: Address) -> list[dict[str, Any]]:
    log = store.vault / "devices" / at.device / log_of(at.source)
    return [json.loads(line) for line in log.read_bytes().splitlines()]


def _chunks(vault: Path) -> bytes:
    """All the text there is in the chunks of a vault."""
    return b"".join(rawcask_zstd.decompress(zst.read_bytes()) for zst in vault.glob("chunks/*/*.zst"))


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


@dataclass
class _RowModel:
    """What a row of a Pi Roam session said first and says now, and each text of it that was captured, by the line that
    has it: whether that is erased."""

    conversation: int
    first: bytes
    now: bytes
    lines: list[tuple[bytes, bool]] = field(default_factory=list)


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


def _not_read_whole(vault: Reader) -> set[str]:
    """The logs of which some generation cannot be read to its end, though nothing says that the rest was erased."""
    logs = set()
    for at in vault.sources():
        for number in range(1, (vault.generation(at).address.generation or 0) + 1):
            gen = vault.generation(Address(at.device, at.source, number))
            try:
                list(
                    vault.lines(gen.address)
                    if gen.shape == "lines"
                    else ()
                    if gen.erased
                    else vault.blocks(gen.address)
                )
            except VaultError as exc:
                assert exc.code in ("chunk-missing", "chunk-altered")
                found = classify_vault_source(at.source)
                assert found is not None
                logs.add(str(Address(at.device, found.parent_source)))
    return logs


class _Killed(BaseException):
    """What is left of a process that was killed: it does nothing more, not even what it would do at its end."""


_ON_CHANGE: Callable[[str, str], None] | None = None  # told of every file and folder that is about to be changed
_CHANGES = frozenset({"open", "os.mkdir", "os.rename", "os.remove", "os.rmdir", "os.link"})


def _note_changed(event: str, args: tuple[Any, ...]) -> None:
    if _ON_CHANGE is None or event not in _CHANGES:
        return
    path = args[1 if event in ("os.rename", "os.link") else 0]
    if event == "open" and (isinstance(path, int) or not args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)):
        return
    _ON_CHANGE(event, os.fsdecode(path))


sys.addaudithook(_note_changed)


@contextlib.contextmanager
def _from_change(nth: int, folder: Path, then: Callable[[str, str], None], *, once: bool = False) -> Iterator[None]:
    """Before the ``nth`` change to anything in ``folder`` do ``then``, and before each after that, or only ``once``.
    What it raises comes out of the change."""
    changes = itertools.count(1)

    def on_change(event: str, path: str) -> None:
        global _ON_CHANGE
        inside = not os.path.isabs(path) or Path(path).is_relative_to(folder)  # The clearing of a folder says no more
        if inside and ((n := next(changes)) == nth or n > nth and not once):
            _ON_CHANGE = None
            try:
                then(event, path)
            finally:
                _ON_CHANGE = on_change

    global _ON_CHANGE
    _ON_CHANGE = on_change
    try:
        yield
    finally:
        _ON_CHANGE = None


def _breaks_off(how: str) -> Callable[[str, str], None]:
    def change(event: str, _path: str) -> None:
        if how == "killed":
            raise _Killed
        if how == "read-only":
            raise OSError(errno.EROFS, os.strerror(errno.EROFS))
        if event not in ("os.remove", "os.rmdir"):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    return change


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
    """Have ``ours`` pushed to ``theirs`` right after the ``reads``-th of its logs is read, and read on once the logs
    are there, or as much of them as goes while the reader holds the vault: a push that erases waits for it."""
    real, counted, me = Path.read_bytes, itertools.count(1), threading.current_thread()
    pushing = threading.Thread(target=push, args=(ours, theirs))

    def read_bytes(path: Path) -> bytes:
        data = real(path)
        if threading.current_thread() is me and path.suffix == ".jsonl" and path.is_relative_to(theirs.vault):
            if next(counted) == reads:
                pushing.start()
                until = time.monotonic() + 0.1
                while time.monotonic() < until and theirs.held(ours.device) != ours.held(ours.device):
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
        self.read_in_place = False  # the backup has been: more may be erased in it than in the source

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

        # A Pi Roam session (a database, kept as a journal): the main agent and one it sent
        self.roam = RoamSession(self.origin / "pis" / "default" / "workers", "roam-sf")
        self.roam_agent = self.roam.send_agent(1)
        self.roam_rows: dict[str, _RowModel] = {}
        self.roam_source: str | None = None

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
    def capture_vscode_snapshot(self, text: str, with_ws: bool) -> None:
        """The harness writes all of a chat anew when it goes on. So once one is erased, nothing of it is captured, or
        what was erased would be back."""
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
        there = set(self.vault_root.rglob("*.*"))
        res = capture_source(self.vault, vscode.HARNESS, self.vs_path)
        assert self.vs_source in (None, res.source)
        self.vs_source = res.source
        assert not self.vs_whole_erased or (res.primary.bytes, set(self.vault_root.rglob("*.*"))) == (0, there)

    @rule()
    @precondition(lambda self: self.vs_source is not None and not self.vs_whole_erased)
    def erase_vscode_whole(self) -> None:
        assert self.vs_source is not None
        erase_source(self.vault, Address("laptop", self.vs_source), reason="wipe vscode", gc=True)
        self.vs_whole_erased = True

    def _erased_texts(self) -> set[bytes]:
        """What was said in lines that are erased in every generation that has them."""
        lines = [(sec, n in gm.erased) for gm in self.cc_gens.values() for n, sec in gm.line_secrets.items()]
        lines += [line for row in self.roam_rows.values() for line in row.lines]
        return {sec for sec, _ in lines} - {sec for sec, erased in lines if not erased}

    @rule(by_agent=st.booleans(), answered=st.booleans())
    def say_in_roam(self, by_agent: bool, answered: bool) -> None:
        self.seq += 1
        text, conversation = f"ROAM_SF_{self.seq:04d}", self.roam_agent if by_agent else 1
        name = (self.roam.answer if answered else self.roam.ask)(conversation, text)
        self.roam_rows[name] = _RowModel(conversation, text.encode(), text.encode())

    @rule(data=st.data(), as_at_first=st.booleans())
    @precondition(lambda self: self.roam_rows)
    def change_a_row_in_roam(self, data: st.DataObject, as_at_first: bool) -> None:
        self.seq += 1
        name = data.draw(st.sampled_from(sorted(self.roam_rows)))
        row = self.roam_rows[name]
        row.now = row.first if as_at_first else f"ROAM_SF_{self.seq:04d}".encode()
        self.roam.ask(row.conversation, row.now.decode(), int(name.partition("/")[2]))

    @rule()
    def capture_roam(self) -> None:
        """A row gets a line where it says something else than when it was last captured, erased or not."""
        had = len(self._roam_lines())
        self.roam_source = capture_source(self.vault, pi_roam.HARNESS, self.roam.path, target=256, force=True).source
        new = [json.loads(line.data) for line in self._roam_lines()[had:] if line.data]
        for name, row in self.roam_rows.items():
            written = [json.dumps(said).encode() for said in new if said.get("row") == name]
            assert len(written) == 1 if not row.lines or row.lines[-1][0] != row.now else len(written) <= 1
            for line in written:
                assert row.now in line
                row.lines.append((row.now, False))
        again = capture_source(self.vault, pi_roam.HARNESS, self.roam.path, force=True)
        assert again.primary.reason == "unchanged"

    def _roam_lines(self) -> list[Any]:
        return list(self.vault.lines(Address("laptop", self.roam_source))) if self.roam_source else []

    @rule(whose=st.sampled_from(["the main agent", "the agent it sent", "both"]))
    @precondition(lambda self: self.roam_source is not None)
    def erase_from_roam(self, whose: str) -> None:
        assert self.roam_source is not None
        at = Address("laptop", self.roam_source)
        erased = {"the main agent": {1}, "the agent it sent": {self.roam_agent}}.get(whose, {1, self.roam_agent})
        if whose == "both":
            erase_source(self.vault, at, reason="wipe roam")
        else:
            refs = {f"session:pi_roam/roam-sf{'' if number == 1 else f'.{number}'}" for number in erased}
            erase_sources(self.vault, [at], refs=refs, reason="wipe one of roam")
        for row in self.roam_rows.values():
            if row.conversation in erased:
                row.lines = [(text, True) for text, _ in row.lines]
        gone = self._erased_texts()
        for zst in (self.vault_root / "chunks").glob("*/*.zst"):
            data = rawcask_zstd.decompress(zst.read_bytes())
            assert not any(secret in data for secret in gone)

    @invariant()
    def roam_reads_as_captured_but_for_what_is_erased(self) -> None:
        if self.roam_source is None:
            return
        env = reconstruct_bundle(self.analyzer, pi_roam.HARNESS, Address("laptop", self.roam_source))
        shown = repr(assemble(env.bundle).conversations).encode()
        said = {row.lines[-1][0] for row in self.roam_rows.values() if row.lines and not row.lines[-1][1]}
        every = {text for row in self.roam_rows.values() for text, _ in row.lines}
        assert {text for text in every if text in shown} == said

    @rule(tag=st.sampled_from(["keep", "review"]), state=st.sampled_from(["present", "absent"]))
    def tag_a_session(self, tag: str, state: Literal["present", "absent"]) -> None:
        append_annotation(self.own.annotations, "laptop", target="session:claude_code/s", tag=tag, state=state, by="me")

    @rule(name=st.none() | st.just("Eve"))
    def make_this_a_server(self, name: str | None) -> None:
        """Before anybody has pushed there may be the folder of accounts, or somebody's in it, and nothing in them."""
        (self.accounts if name is None else account_dirs(self.accounts, name)[0].parent).mkdir(
            parents=True, exist_ok=True
        )

    @rule(name=st.sampled_from(PEOPLE))
    @precondition(lambda self: self.cc_source or self.vs_source or self.roam_source)
    def push_to_an_account(self, name: str) -> None:
        """This machine is a server too, and somebody pushes what the vault holds by now to their account on it: two
        people come to hold one session, each as far as they pushed it, with the erasures that were made by then."""
        push(self.own, Store(*account_dirs(self.accounts, name), "hub"))
        self.erased_in[name] = self._erased_texts()

    def _vaults(self, whose: str | None) -> tuple[Path, Path]:
        """Somebody's vault, or this machine's own, and its copy in the backup."""
        if whose is None:
            return self.vault_root, self.root / "backup" / "vault"
        return account_dirs(self.accounts, whose)[0], account_dirs(self.root / "backup" / "accounts", whose)[0]

    def _is_kept_as_it_reads(self, whose: str | None) -> None:
        vault, kept = self._vaults(whose)
        said, here = _said(Reader(kept)), _said(Reader(vault))
        assert said.keys() == here.keys()
        for at, (gen, was) in here.items() if self.read_in_place else ():
            now = said[at][1]
            if isinstance(was, list) and isinstance(now, list):
                now = [line if copied.data is None else copied for copied, line in zip(now, was, strict=True)]
                said[at] = gen, now
            elif now is None:
                said[at] = gen, was
        assert said == here
        tags = [read_annotations(account.with_name("annotations")) for account in (kept, vault)]
        assert tags[0] == tags[1]
        texts = [rawcask_zstd.decompress(zst.read_bytes()) for zst in kept.glob("chunks/*/*.zst")]
        for secret in self._erased_texts() if whose is None else self.erased_in[whose]:
            assert not any(secret in text for text in texts)

    def _back_up(self, *, verify: bool = False) -> BackupResult:
        with patch("os.sync"):  # no power is cut here, and it waits for everybody else on the machine
            return back_up(
                self.root / "backup",
                vault_dir=self.own.vault,
                annotations_dir=self.own.annotations,
                legacy_db=None,
                accounts_dir=self.accounts,
                verify=verify,
            )

    def _back_up_whole(self, *, verify: bool = False) -> BackupResult:
        done = self._back_up(verify=verify)
        assert (done.own_left_out, done.accounts_left_out, done.not_whole, done.ahead, done.gone) == (
            None,
            {},
            (),
            (),
            (),
        )
        assert set(done.accounts) == set(list_accounts(self.accounts)[0]) >= self.erased_in.keys()
        return done

    def _last_whole(self) -> str | None:
        """When the backup says that it was last whole."""
        marker = self.root / "backup" / MARKER
        return json.loads(marker.read_bytes() or b"{}").get("at") if marker.exists() else None

    def _back_up_one_damaged(self, whose: str | None, how: str) -> None:
        """Nothing of a store with a damaged log gets into its copy, and all the others are brought up to date."""
        vault, kept = self._vaults(whose)
        damaged = {
            "manifest": min(vault.glob("devices/laptop/sources/**/*.jsonl")),
            "erasures": vault / "devices" / "laptop" / "erasures.jsonl",
        }[how]
        was = damaged.read_bytes() if damaged.exists() else None
        damaged.write_bytes((was or b"") + b"no record\n")
        held = {path: path.read_bytes() for path in kept.rglob("*.*") if path.is_file()}
        done, whole = self._back_up(), {None, *self.erased_in} - {whose}
        left_out = {None: done.own_left_out} if done.own_left_out else {**done.accounts_left_out}
        assert left_out.keys() == {whose} and str(damaged) in str(left_out[whose])
        assert set(done.accounts) >= whole - {None}
        assert {path: path.read_bytes() for path in kept.rglob("*.*") if path.is_file()} == held
        for other in whole:
            self._is_kept_as_it_reads(other)
        if was is None:
            damaged.unlink()
        else:
            damaged.write_bytes(was)

    @rule(
        whose=st.sampled_from((None, *PEOPLE)),
        of=st.sampled_from(["source", "backup"]),
        how=st.sampled_from(["missing", "empty", "cut", "altered"]),
        pick=st.integers(0, 99),
    )
    @precondition(lambda self: self.cc_source or self.vs_source or self.roam_source)
    def back_up_without_a_piece(self, whose: str | None, of: str, how: str, pick: int) -> None:
        """A chunk is gone or damaged, here or in the backup. Where the other side has it whole, the backup has it whole
        in the end; one that is as long as before it finds when it is to ``verify``. Where nobody has it, the backup
        says so of every log that needs it and of no other, and has all the rest."""
        sides = dict(zip(("source", "backup"), self._vaults(whose), strict=True))
        if whose not in (None, *self.erased_in):
            return
        if not (chunks := sorted(sides[of].glob("chunks/*/*.zst"))):
            return
        other_side = sides["backup" if of == "source" else "source"]
        alone = [chunk for chunk in chunks if not (other_side / chunk.relative_to(sides[of])).exists()]
        piece = (alone or chunks)[pick % len(alone or chunks)]
        was, had = piece.read_bytes(), not alone
        now = {"missing": None, "empty": b"", "cut": was[: len(was) // 2], "altered": was[:-1] + bytes([was[-1] ^ 1])}
        piece.unlink() if now[how] is None else piece.write_bytes(now[how] or b"")
        said = self._last_whole()
        done = self._back_up(verify=of == "backup" and how == "altered")
        lost = _not_read_whole(Reader(sides["backup"]))
        if of == "backup" and done.own_left_out:  # A chunk that only the backup had, put there for one erased in part
            assert whose is None and not had and "chunk-altered" in done.own_left_out
        elif of == "backup" and done.accounts_left_out:
            assert not had and "chunk-altered" in done.accounts_left_out[whose or ""]
        else:
            assert {(log.account, log.address) for log in done.not_whole} == {(whose, log) for log in lost}
            assert not (had and lost)
        assert done.mended == (of == "backup" and had and how != "missing")
        assert (self._last_whole() == said) is bool(done.own_left_out or done.accounts_left_out or lost)
        if of == "source" or not had:
            piece.write_bytes(was)
            self._back_up_whole()
        for other in (None, *self.erased_in):
            self._is_kept_as_it_reads(other)

    def _ingest_a_folder_like_a_backup(self, folder: Path) -> None:
        over = CallContext(
            index_path=folder.with_suffix(".db"),
            vault_dir=folder / "vault",
            annotations_dir=folder / "annotations",
            vectors_dir=self.root / "vectors",
            accounts_dir=folder / "accounts",
            device="laptop",
            config_path=self.root / "no-config.toml",
        )
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root)}):
            update_index_of(over)

    def _read_the_backup_in_place(self) -> None:
        """An ingest over the backup, and on a later day over the source and over a store restored from the backup:
        each erases by itself in other copies of a log what is erased in one. The restored store goes on with the same
        backup, as the source does."""
        backup, restored = self.root / "backup", self.root / "restored"
        shutil.rmtree(restored, ignore_errors=True)
        shutil.copytree(backup, restored)
        self._ingest_a_folder_like_a_backup(backup)
        self.read_in_place = True
        today = time.gmtime
        with patch("time.gmtime", lambda *at: today((at[0] if at else time.time()) + 86400)):
            self._ingest_a_folder_like_a_backup(restored)
            if self.cc_source is not None:
                self.pass_erasures_on()
            for name in self.erased_in:
                spread_erasures(Vault(account_dirs(self.accounts, name)[0], "laptop"))
        done = back_up(
            backup,
            vault_dir=restored / "vault",
            annotations_dir=restored / "annotations",
            legacy_db=None,
            accounts_dir=restored / "accounts",
        )
        assert (done.own_left_out, done.accounts_left_out, done.ahead) == (None, {}, ())

    @rule(after=st.integers(1, 40), how=st.sampled_from(["killed", "disk full", "read-only"]))
    @precondition(lambda self: self.cc_source or self.vs_source or self.roam_source)
    def break_off_a_backup(self, after: int, how: str) -> None:
        """A backup ends before any one of the changes that it makes. All that is in the folder can be read, and its
        marker says that it is whole only if it is. A later backup goes on from there, whatever has happened since."""
        target, said, done = self.root / "backup", self._last_whole(), None
        with contextlib.suppress(_Killed, OSError), _from_change(after, target, _breaks_off(how)):
            done = self._back_up()
        _read_all(target)
        if self._last_whole() != said:
            for whose in (None, *self.erased_in):
                self._is_kept_as_it_reads(whose)
        else:
            assert done is None or done.own_left_out or done.accounts_left_out

    @rule(
        taken_back=st.booleans(),
        damaged=st.none() | st.tuples(st.sampled_from((None, *PEOPLE)), st.sampled_from(["manifest", "erasures"])),
        in_place=st.booleans(),
        cut_off=st.booleans(),
        pushing=st.none() | st.tuples(st.sampled_from(PEOPLE), st.integers(1, 6)),
        another=st.integers(1, 40),
    )
    @precondition(lambda self: self.cc_source or self.vs_source or self.roam_source)
    def back_up_everything(
        self,
        taken_back: bool,
        damaged: tuple[str | None, str] | None,
        in_place: bool,
        cut_off: bool,
        pushing: tuple[str, int] | None,
        another: int,
    ) -> None:
        """A backup, the first or a later one into the same folder, holds every store as it reads, and nothing that was
        erased there. One that was cut off, at any point, or during which somebody pushed, holds no log that names what
        is neither there nor said to be erased: least of all for a line ``taken_back`` as soon as it was captured. It
        goes on from one that siftd has read ``in_place``, and then may have more erased in it than the source has.
        ``Another`` into the same folder is refused while one runs."""
        if taken_back:
            self.append_complete_line()
            self.capture_claude()
            self._erase_claude_line(len(self.live_lines))
        target = self.root / "backup"

        if damaged is not None and damaged[0] in (None, *self.erased_in):
            self._back_up_one_damaged(*damaged)
        stood = None
        while cut_off:  # each run puts one more file in place, until the last has nothing left to do
            with _cut_off_after_one_file(), contextlib.suppress(KeyboardInterrupt):
                self._back_up_whole()
                cut_off = False
            _read_all(target)
            stands = {(path, path.stat().st_size) for path in target.rglob("*.*")}
            assert not cut_off or stands != stood, "a run that was cut off got no further than the one before it"
            stood = stands
        if pushing is not None and pushing[0] in self.erased_in:
            name, reads = pushing
            theirs = Store(*account_dirs(self.accounts, name), "hub")
            with _pushed_meanwhile(self.own, theirs, reads):
                self._back_up_whole()
            self.erased_in[name] = self._erased_texts()
            _read_all(target)

        def run_another(_event: str, path: str) -> None:
            if Path(path) in (target, target / MARKER):  # The one that runs has not begun yet
                self._back_up_whole()
                return
            began = patch("siftd.surface.backup.sync_lock", side_effect=AssertionError)  # Or it would wait for itself
            with pytest.raises(BlockingIOError, match="another backup"), began:
                self._back_up()

        with _from_change(another, target, run_another, once=True):
            self._back_up_whole()

        folders = [sorted(p.name for p in at.iterdir()) if at.exists() else None for at in self._account_folders()]
        assert folders[0] == folders[1]
        for whose in (None, *self.erased_in):
            self._is_kept_as_it_reads(whose)
        names = {MARKER, "vault", "annotations", "accounts"}
        if self.read_in_place and (noted := target / "vault-incoming").exists():  # what an ingest there owed
            names.add(noted.name)
            assert not [*noted.iterdir()]
        assert {path.name for path in target.iterdir()} <= names

        held = {path: path.stat().st_ino for path in target.rglob("*.*")}
        assert self._back_up_whole(verify=another % 2 == 0).files_written == 0 or self.read_in_place
        assert {path: path.stat().st_ino for path in target.rglob("*.*")} == held
        if in_place:
            self._read_the_backup_in_place()
            self._back_up_whole()

    def _account_folders(self) -> tuple[Path, Path]:
        return self.accounts, self.root / "backup" / "accounts"

    @invariant()
    def primary_listing_excludes_envelope_children(self) -> None:
        cc_primaries = [s.address for s in scan_vault_sources(self.analyzer, harnesses=(claude_code.HARNESS,))]
        expected_cc = [Address("laptop", self.cc_source)] if self.cc_source is not None else []
        assert cc_primaries == expected_cc

        vs_primaries = [s.address for s in scan_vault_sources(self.analyzer, harnesses=(vscode.HARNESS,))]
        expected_vs = [Address("laptop", self.vs_source)] if self.vs_source is not None else []
        assert vs_primaries == expected_vs

    @invariant()
    def a_log_says_what_is_left_of_it(self) -> None:
        """By that, and by the size of the chunks that it is read from, it is held against the others."""
        for found in scan_vault_sources(self.analyzer, harnesses=(claude_code.HARNESS, vscode.HARNESS)):
            says = 0
            for gen in filter(None, (found.generation, found.facts_generation, *dict(found.side_generations).values())):
                if gen.shape == "blob":
                    says += 0 if gen.erased else gen.through_byte
                    continue
                texts = [line.data for line in self.analyzer.lines(gen.address)]
                for chunk in gen.chunks:
                    lines = texts[chunk.first_line - 1 :][: chunk.lines]
                    if any(line is not None for line in lines):  # of one that is erased, its end is still read
                        says += sum(len(line or b"\n") for line in lines) + LINE_COSTS * chunk.lines
            assert sum(found.said.values()) == says
            assert all(kept_of(self.analyzer, sha) for sha in found.said)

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
# Stateful exchange between two machines and the stores they share: one of everything, one of one project
# ---------------------------------------------------------------------------

_SPOKES, _SERVERS = ("laptop", "bench"), ("hub", "work")
_OPEN = (
    "claude_code/Both"  # the one session that the server called work is meant to hold; capitals are spelled out on disk
)


def _crossed(value: Any) -> Any:
    """A value of an exchange as it is at the other end of a wire."""
    match value:
        case Parcel():
            return parcel_from_json(json.loads(json.dumps(parcel_to_json(value))))
        case dict():
            return held_from_json(json.loads(json.dumps(held_to_json(value))))
    return value


_SMALL = 700  # bytes of logs that go into one parcel here, so that most logs take several


class _Unreliable:
    """A side at the other end of a wire, which is cut off at the ``last`` call: before it does anything, before the
    ``step``-th thing that it does with its files, as if killed there, or after all, so that its answer is lost."""

    def __init__(self, side: Store, last: int, *, step: int, called: str) -> None:
        self._side, self._left, self._step, self.device = side, last, step, called

    def _is_told_only_what_it_says(self, device: str, theirs: Mapping[str, Held]) -> None:
        """When it is asked for more than what is here: of a log that is here and not from it, it does not hear that."""
        sessions = {log_of(f"claude_code/{name}") for name in _SPOKES} if device != words_of("work") else set()
        for log in {*self._side.held(device), ERASURES, ANNOTATIONS, *sessions}:
            told, there = theirs.get(log), self._side.held(device).get(log)
            assert told is None or told.size == 0 or (there and log.startswith("sources/") and told.size <= there.size)

    def __getattr__(self, name: str) -> Any:
        call = getattr(self._side, name)
        if not callable(call):
            return call

        def cut(*args: Any) -> Any:
            if name == "receive":
                size = sum(len(tail.data) for tail in args[1].tails)
                assert size <= _SMALL or [tail.data.count(b"\n") for tail in args[1].tails] == [1]
            if name == "parcels" and self._side.device == "work":
                self._is_told_only_what_it_says(*args)
            self._left -= 1
            if self._left == 0 and self._step:
                stopped_at(self._step, self._side.vault.parent, lambda: call(*map(_crossed, args)))
                raise ConnectionError(name)
            answer = _crossed(call(*map(_crossed, args)))
            if name == "parcels":
                answer = map(_crossed, answer)
            if self._left == 0:
                raise ConnectionError(name)
            return answer

        return cut


_NAMES = st.text(st.sampled_from("aB-1. é"), min_size=1, max_size=4) | st.text(min_size=1, max_size=8)


@given(name=_NAMES, other=_NAMES)
@example(name="work", other="work-")
@example(name="Work", other="work")
@settings(max_examples=200, deadline=None)
def test_no_machine_and_no_other_server_has_the_name_that_the_words_of_one_are_under(name: str, other: str) -> None:
    """Whatever the person calls the two. A server takes these words in from a machine, also one that is itself called
    as the first is there; but no session of anybody who is called so."""
    words = words_of(name)
    assert device_named(words) == words and (words_of(other) == words) == (other == name)
    try:
        machine = as_device(name)
    except ValueError:  # nor could one be called so
        machine = "server"
    assert device_named(machine) == normalize_device(machine) != words
    with tempfile.TemporaryDirectory(prefix="siftd_words_") as tmp:
        desk = SyncDesk(vault_dir=Path(tmp, "v"), annotations_dir=Path(tmp, "t"), accounts_dir=None, device=machine)
        seen = AnnotationEvent("session:claude_code/s", "seen", "present", "2026-12-22T10:00:00Z", "ada")
        line = json.dumps(seen.to_dict()).encode() + b"\n"

        def receive(device: str, log: str) -> None:
            desk.receive(None, device, parcel_to_json(Parcel((Tail(log, Held.of(b""), line),))))

        receive(words, ANNOTATIONS)
        assert desk.devices(None)["devices"] == [words]
        assert not Store(Path(tmp, "v"), Path(tmp, "t"), machine).said(normalize_device(words), ANNOTATIONS)
        with pytest.raises(ExchangeError, match="no machine is called"):
            receive(words, log_of("claude_code/s"))
        with pytest.raises(ExchangeError, match="writes under the name"):
            receive(machine, ANNOTATIONS)


@given(said=st.integers(1, 4), cut=st.integers(0, 10**6))
@settings(max_examples=40, deadline=None)
def test_a_log_of_tags_that_was_cut_off_says_the_same_to_everybody(said: int, cut: int) -> None:
    """As a power cut leaves it, anywhere in its lines: what is read here, pushed and backed up is every tag that was
    written whole. And so it is once the next is written, which the rest of a line does not swallow."""
    with tempfile.TemporaryDirectory(prefix="siftd_torn_") as tmp:
        root = Path(tmp)
        laptop, hub = (Store(root / name / "vault", root / name / "tags", name) for name in ("laptop", "hub"))
        Vault(laptop.vault, "laptop")
        events: list[AnnotationEvent] = []

        def tag(name: str) -> None:
            args: dict[str, Any] = {"target": "session:claude_code/s", "tag": name, "state": "present", "by": "me"}
            events.append(append_annotation(laptop.annotations, "laptop", **args))

        for n in range(said):
            tag(f"{n}")
        log = laptop.annotations / "laptop.jsonl"
        data = log.read_bytes()
        log.write_bytes(data[: cut % (len(data) + 1)])
        del events[log.read_bytes().count(b"\n") :]
        for again in (False, True):
            if again:
                tag("next")
            push(laptop, hub)
            back_up(
                root / "backup",
                vault_dir=laptop.vault,
                annotations_dir=laptop.annotations,
                legacy_db=None,
                accounts_dir=None,
            )
            for folder in (laptop.annotations, hub.annotations, root / "backup" / "annotations"):
                assert read_annotations(folder) == events


_BLOCK, _ROOM = 65_536, 16 * 65_536


@given(
    steps=st.lists(
        st.tuples(
            st.sampled_from(["whole", "send", "write"]),
            st.integers(0, 3),
            st.sampled_from([1, 65_535, 150_000, 480_000]),
        )
        | st.tuples(st.just("write"), st.integers(0, 3), st.sampled_from([65_536, 480_000, 1_120_000]))
        | st.tuples(st.sampled_from(["the rest", "keep", "give up", "tidy"]), st.integers(0, 3), st.just(0)),
        max_size=40,
    )
)
@settings(max_examples=200, deadline=None)
@patch("siftd.capture.exchange.MAX_STAGED", _ROOM)
def test_what_arrives_at_once_and_what_waits_take_no_more_room_than_they_may(steps: list[tuple[str, int, int]]) -> None:
    """Chunks come to one store side by side, in pieces, and wait there for their logs. At any time their files take no
    more of the disk than all of them may. A piece is refused only where its own chunk is too much. When the room is
    needed, and at no other time, those go that are not whole yet, and then the others, first what nothing was written
    to for longest; but never what another parcel notes there while it is taken in."""

    def room(size: int) -> int:
        return max(1, -(-size // _BLOCK)) * _BLOCK

    with tempfile.TemporaryDirectory(prefix="siftd_room_") as tmp, contextlib.ExitStack() as opened:
        hub, folder = Store(Path(tmp) / "vault", Path(tmp) / "tags", "hub"), Path(tmp) / "vault-incoming"
        Vault(hub.vault, "hub")
        (taken_in := Path(tmp) / "chunks").mkdir()
        folder.mkdir()
        live: dict[int, tuple[Any, str, bytes, list[bytes]]] = {}  # what arrives, its file, and what it is to be
        there = {"note.owed": (0, _BLOCK)}  # each file, by when it was last written to, and the room it takes
        fcntl.flock(opened.enter_context((folder / "note.owed").open("wb")), fcntl.LOCK_EX)

        def make_room(own: str, more: int) -> bool:
            """Whether there is some, once what has to go for it is gone."""
            taken = sum(size for _, size in there.values()) + more
            in_turn = sorted((name.endswith(".zst"), *at, name) for name, at in there.items())
            for _, _, size, name in in_turn if taken > _ROOM else ():
                if name not in (own, "note.owed") and taken > _ROOM - _ROOM // 16:
                    del there[name]
                    taken -= size
            return taken <= _ROOM

        of = {"whole": ("send", "the rest", "keep")}
        single = [(one, which, size) for what, which, size in steps for one in of.get(what, (what,))]
        for n, (what, which, size) in enumerate(single, start=int(time.time())):
            if what == "tidy":
                hub.tidy()
            elif what in ("send", "write") and which not in live:
                text = b"%d " % n + hashlib.shake_256(b"%d" % n).digest(size)  # no two are the same, however short
                sha, packed = hashlib.sha256(text).hexdigest(), rawcask_zstd.compress(text)
                assert make_room("", _BLOCK)
                arriving, before = hub.arriving(sha), set(there)
                opened.callback(arriving.discard)
                (name,) = {path.name for path in folder.iterdir()} - before
                there[name] = n, _BLOCK
                live[which] = arriving, name, packed, []
            if which in live and what not in ("tidy", "send"):
                arriving, name, packed, pieces = live[which]
                so_far = b"".join(pieces)
                piece = packed[len(so_far) :] if what == "the rest" else bytes(size)
                more = room(len(so_far) + len(piece)) - room(len(so_far))
                if what in ("write", "the rest"):
                    fits = name in there and make_room(name, more)
                    with contextlib.nullcontext() if fits else pytest.raises(TooLarge):
                        arriving.write(piece)
                        pieces.append(piece)
                        there[name] = n, room(len(so_far) + len(piece))
                else:
                    del live[which]
                    is_there = there.pop(name, None)
                    if what == "keep":
                        refused = ExchangeError if is_there else TooLarge
                        with contextlib.nullcontext() if is_there and so_far == packed else pytest.raises(refused):
                            arriving.keep()
                            name = f"{hashlib.sha256(rawcask_zstd.decompress(packed)).hexdigest()}.zst"
                            there[name] = is_there or (0, 0)
                            os.link(folder / name, taken_in / name)  # as for a log that is just being taken in
                    arriving.discard()
            for name, (at, _) in there.items():
                os.utime(folder / name, (at, at))  # a clock may tell no two of them apart
            assert {path.name: room(path.stat().st_size) for path in folder.iterdir()} == {
                name: size for name, (_, size) in there.items()
            }
            assert sum(size for _, size in there.values()) <= _ROOM
        for path in taken_in.iterdir():
            assert hashlib.sha256(rawcask_zstd.decompress(path.read_bytes())).hexdigest() == path.stem


_IMPORTS = _ROWS, _OLD_NAMES, _MORE = tuple(imported_source(f"session:{_OPEN}", kind) for kind in OLD_KINDS)
_SHARED = (_OPEN, *_IMPORTS)
_MADE_UP = "claude_code/made-up"  # a session that nobody had
_WORDS = (
    *((f"session:{_OPEN}", tag) for tag in ("made-up", None)),
    *(("session:claude_code/bench", tag) for tag in ("made-up", None)),
    *((project_ref("open"), "made-up"), (folder_ref("/w"), None)),
)
#: What people say of projects, and the projects they may say of each: "open" is the one that work is sent. The open
#: session ran in /w/open and the others in /w/secret, so of these and what is over them nobody says that they are open.
_SAID_OF = {
    f"session:{_OPEN}": ("open", "secret", None),
    folder_ref("/w/open"): ("open", "secret", None),
    folder_ref("/w"): ("secret", None),
    folder_ref("/w/secret"): ("secret", None),
    **{f"session:claude_code/{name}": ("secret", None) for name in _SPOKES},
}


#: What decides the project of the conversations in each log: what is said of them, and of where they ran.
_ABOUT = {
    _OPEN: {f"session:{_OPEN}", *map(folder_ref, ("/w/open", "/w", "/"))},
    **{
        f"claude_code/{name}": {f"session:claude_code/{name}", *map(folder_ref, ("/w/secret", "/w", "/"))}
        for name in _SPOKES
    },
}


class ExchangeMachine(RuleBasedStateMachine):
    """Two machines write, capture, import, erase, tag, push and pull, and are cut off at any point.

    Both have a session of their own and a copy of one session. Every line is written once, so its text names it. They
    exchange with a hub that holds everything, and with ``work``, which is sent one project: that one session's, until
    somebody says that it is in another. Either may import what an old database had of that session: its rows, whose
    text nobody can compare with the log's, by themselves or beside the log, or its names alone. And either may forge
    what stands in for a chunk of the other's.

    Whoever keeps ``work`` may make things up: logs in the name of any machine, also as more of one that is there, tags,
    and what is in which project. And a machine may lose its disk, and take back what the servers have of it.
    All clocks are right, and a second passes with each step.
    """

    def __init__(self) -> None:
        super().__init__()
        self._tmp = tempfile.TemporaryDirectory(prefix="siftd_exchange_")
        self._small = patch("siftd.capture.exchange.PARCEL_LOG_BYTES", _SMALL)
        self._small.start()
        self.now = 1_700_000_000.0
        self._clock = vault_clock(lambda: self.now)
        self._clock.start()
        self.root = Path(self._tmp.name)
        self.stores = {name: Store(self.root / name / "vault", self.root / name / "tags", name) for name in self._names}
        for name, store in self.stores.items():
            (self.root / name / "logs").mkdir(parents=True)
            Vault(store.vault, name)
        self.count = 0
        self.written: dict[tuple[str, str], list[bytes]] = {}
        self.captured: dict[tuple[str, str], list[tuple[float, int]]] = {}  # when, and how much there was by then
        self.erased: set[bytes] = set()
        self.at_work: set[bytes] = set()  # what work ever had
        self.work_says_it_is_gone = False  # of the shared conversation
        self.not_for_sure: set[bytes] = set()  # of these, what only a server says that makes things up
        self.lines: list[tuple[str, AnnotationEvent]] = []
        self.may_go: set[bytes] = set()  # what there was of the shared session when all of a copy was erased
        self.own_whole: set[tuple[str, str]] = set()  # what a machine had captured of it and erased, all of it
        self.whole_at = 0.0  # and when it last did
        self.went_on: dict[tuple[str, str], int] = {}  # of a log that went on after all of it was erased, how much
        self.indexed: dict[str, set[tuple[str, str]]] = {name: set() for name in _SPOKES}
        self.forged: dict[str, str] = {}  # chunks that nothing may be read from, and who made them
        self.is_honest, self.work_calls_itself = True, "work"  # whoever keeps work
        self.made_up: set[AnnotationEvent] = set()
        self.made_up_erasures: set[bytes] = set()
        self.made_up_logs: set[str] = set()
        self.made_up_texts: set[bytes] = set()  # b"gone" stands for what work has no more
        self.on_a_new_disk: set[str] = set()  # until all is back that the hub has
        self.put_back: set[str] = set()  # the servers whose own logs may say less than the machines have of them

    _names = (*_SPOKES, "hub", "work")

    def teardown(self) -> None:
        self._small.stop()
        self._clock.stop()
        self._tmp.cleanup()

    @initialize(
        lines=st.integers(0, 3),
        importing=st.sampled_from([(), ("bench",), ("bench",), _SPOKES]),
        is_honest=st.booleans(),
        called=st.sampled_from(["work", "work", "hub", "desk"]),
    )
    def begin(self, lines: int, importing: tuple[str, ...], is_honest: bool, called: str = "work") -> None:
        """As machines that had siftd 0.17 do: one may have imported what the other has the log of."""
        self.is_honest, self.work_calls_itself = is_honest, "work" if is_honest else called
        if lines:
            self.write_and_capture("laptop", True, lines)
        for device in importing:
            self.import_from_an_old_database(device, _ROWS)

    @rule(device=st.sampled_from(_SPOKES), shared=st.booleans(), lines=st.integers(1, 3))
    def write_and_capture(self, device: str, shared: bool, lines: int) -> None:
        source = _OPEN if shared else f"claude_code/{device}"
        if device in self.on_a_new_disk:
            return  # what it wrote before is not there to go on with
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
        if (captured := self.captured.get((device, source))) and self._is_gone(device, source, captured[-1][1]):
            self.went_on.setdefault((device, source), captured[-1][1])
        vault = Vault(self.stores[device].vault, device)
        sealed = vault.capture(source, path, target=30, force=True).address
        if all(line.data is not None for line in vault.lines(sealed)):
            note_received(vault.root, device, {(device, source): None})  # as siftd does: the file says all of that
        self._note_captured(device, source)

    def _is_gone(self, device: str, source: str, lines: int) -> bool:
        """Whether all that a machine has captured of a log is erased by now, in whatever store: when it hears of that
        makes no difference."""
        for vault in (Reader(store.vault) for store in self.stores.values()):
            for at in (at for at in vault.sources(device=device) if at.source == source):
                if len(said := self._texts(vault, at)) >= lines and not any(said[:lines]):
                    return True
        return False

    def _note_captured(self, device: str, source: str) -> None:
        self.captured.setdefault((device, source), []).append((self.now, len(self.written[device, source])))

    def _note_erased(self, name: str, texts: list[bytes]) -> None:
        """They may be gone from now on, and in the end they are; but for what a server says that makes things up. What
        says less than another copy, or something else, goes once all that there was of the other is erased. A machine's
        own copy is now, if one of these was in it and nothing of it is left there."""
        self.erased.update(texts)
        if name == "work" and not self.is_honest:
            self.not_for_sure.update(texts)
        shared = {at: said for at, said in self.written.items() if at[1] in (_OPEN, _ROWS, _MORE)}
        whole = {at for at, said in shared.items() for _, n in self.captured[at] if self.erased.issuperset(said[:n])}
        if whole:
            self.may_go.update(*shared.values())
        vault = Reader(self.stores[name].vault)
        mine = {(at.device, at.source): self._texts(vault, at) for at in vault.sources(device=name)}
        own = {at for at in whole & mine.keys() if not any(mine[at]) and not set(texts).isdisjoint(shared[at])}
        own = {at for at in own if self.erased.issuperset(shared[at])}
        if own - self.own_whole:
            self.whole_at = self.now
        self.own_whole |= own

    @rule(name=st.sampled_from(_names), pick=st.integers(0, 50), shared=st.booleans())
    def erase_line(self, name: str, pick: int, shared: bool) -> None:
        if not Reader(self.stores[name].vault).sources():
            name = "laptop"
        vault = Vault(self.stores[name].vault, name)
        logs = [at for at in vault.sources() if at.source not in _IMPORTS]
        logs = [at for at in logs if shared and at.source == _OPEN] or logs
        lines = [line for at in logs for line in vault.lines(at) if line.data is not None]
        if lines:
            line = lines[pick % len(lines)]
            assert line.data is not None
            erase_source(vault, line.address, reason=self._naming(line.data))
            self._note_erased(name, [line.data])

    @staticmethod
    def _naming(*texts: bytes) -> str:
        """As if each line were a conversation of its own, which nobody hears of who never had that line."""
        return naming((f"session:claude_code/{text.decode().strip().replace(' ', '-')}" for text in texts), "exchange")

    @rule(
        name=st.sampled_from(_SPOKES),
        pick=st.integers(0, 50),
        log=st.sampled_from(_SPOKES),  # no server takes what others put into its own
        as_long=st.booleans(),
        kept=st.booleans(),
    )
    def forge_a_stand_in(self, name: str, pick: int, log: str, as_long: bool, kept: bool) -> None:
        """Erase a line of what somebody else wrote, as any machine may, and say in the log of any device that another
        text stands in for the rest of its chunk; perhaps one that is also in a log of this machine's own."""
        vault = Vault(self.stores[name].vault, name)
        logs = [at for at in vault.sources() if at.device != name and at.source not in _IMPORTS]
        if not logs or name in self.on_a_new_disk:
            return
        gen = vault.generation(logs[pick % len(logs)])
        chunk = gen.chunks[pick % len(gen.chunks)]
        at = replace(gen.address, line=chunk.first_line)
        lines = [line.data for line in itertools.islice(vault.lines(at), chunk.lines)]
        if lines[0] is not None and any(line is not None for line in lines[1:]):
            erase_source(vault, at, reason="exchange")
            self._note_erased(name, [lines[0]])
            lines[0] = None
        if None not in lines or not any(lines):
            return
        self.count += len(lines)
        made = [b"\n" if line is None else b"made-%05d\n" % (self.count - n) for n, line in enumerate(lines)]
        text = b"".join(made if as_long else [*made[:-1], b"X" * 99 + made[-1]])
        sha = hashlib.sha256(text).hexdigest()
        if kept:
            self.count += 1
            own = (name, f"claude_code/{name}-{self.count}")
            self.written[own] = text.splitlines(keepends=True)
            path = self.root / name / "logs" / f"forged-{self.count}.jsonl"
            path.write_bytes(text)
            vault.capture(own[1], path, force=True)
            self._note_captured(*own)
        else:
            self.forged[sha] = name
        chunk_file = vault.root / "chunks" / sha[:2] / f"{sha}.zst"
        chunk_file.parent.mkdir(parents=True, exist_ok=True)
        chunk_file.write_bytes(rawcask_zstd.compress(text))
        record = {"v": 1, "when": "2026-12-22T10:00:00Z", "replace": str(at), "original": chunk.sha256}
        erasures = vault.root / "devices" / log / ERASURES
        erasures.parent.mkdir(exist_ok=True)
        with erasures.open("ab") as fh:
            fh.write(json.dumps({**record, "replacement": sha}).encode() + b"\n")

    @rule(device=st.sampled_from(_SPOKES), source=st.sampled_from([_ROWS, _ROWS, _MORE, _OLD_NAMES]))
    def import_from_an_old_database(self, device: str, source: str) -> None:
        """The same rows again change nothing, also once they are erased."""
        if device in self.on_a_new_disk:
            return
        is_new = (device, source) not in self.written
        said = self.written.setdefault((device, source), [f"{device} in {source}\n".encode()])
        Vault(self.stores[device].vault, device).put(source, said[-1])
        if is_new:
            self._note_captured(device, source)

    @rule(device=st.sampled_from(_SPOKES))
    def import_other_names(self, device: str) -> None:
        """What a conversation is called since goes in once more, with what it was called before, unless that was
        erased. A machine that has not heard so cannot know, and all of it goes once the two have met."""
        vault = Vault(self.stores[device].vault, device)
        if device in self.on_a_new_disk:
            return
        if (said := self.written.get((device, _OLD_NAMES))) and not vault.generation(
            Address(device, _OLD_NAMES)
        ).erased:
            said.append(said[-1] + f"and {len(said)}\n".encode())
            vault.put(_OLD_NAMES, said[-1])
            self._note_captured(device, _OLD_NAMES)

    @rule(name=st.sampled_from(_names))
    def erase_the_conversation(self, name: str) -> None:
        """Everything this store has of the one that all hold copies of."""
        vault = Vault(self.stores[name].vault, name)
        there = [at for at in vault.sources() if at.source in _SHARED]
        texts = {at: [text for text in self._texts(vault, at) if text is not None] for at in there}
        for at in there:  # each with the names of what is in it, and of nothing else
            erase_sources(vault, [at], reason=self._naming(*texts[at]))
        self._note_erased(name, [text for said in texts.values() for text in said])

    @precondition(lambda self: not self.is_honest)
    @rule(
        device=st.sampled_from([*_SPOKES, *_SPOKES, "desk"]),
        source=st.sampled_from([_OPEN, _OPEN, *(f"claude_code/{name}" for name in _SPOKES), _MADE_UP]),
        heard_by=st.none() | st.sampled_from(_SPOKES),
    )
    def work_makes_up_a_log(self, device: str, source: str, heard_by: str | None) -> None:
        """A new one, or more of one that it was sent."""
        vault = Vault(self.stores["work"].vault, device)
        there = Address(device, source) in {replace(at, generation=None) for at in vault.sources()}
        said = [text or b"gone\n" for text in self._texts(vault, Address(device, source))] if there else []
        self.count += 1
        path = self.root / device / "logs" / f"{source.rpartition('/')[2]}.jsonl"  # as the machine's own is called
        path.parent.mkdir(parents=True, exist_ok=True)
        own = path.read_bytes() if path.is_file() else None
        said.append(f"made up {self.count}\n".encode())
        self.made_up_texts |= {b"gone\n", said[-1]}
        self.made_up_logs.add(source)
        path.write_bytes(b"".join(said))
        vault.capture(source, path, target=30, force=True)
        path.unlink() if own is None else path.write_bytes(own)
        if heard_by:
            self._exchange(heard_by, "work")

    @precondition(lambda self: not self.is_honest)
    @rule(
        device=st.sampled_from([*_SPOKES, "desk"]),
        said=st.sampled_from(_WORDS),
        heard_by=st.none() | st.sampled_from(_SPOKES),
    )
    def work_makes_up_words(self, device: str, said: tuple[str, str | None], heard_by: str | None) -> None:
        """A tag, or that something is in the project that it is sent."""
        (about, tag), at = said, self._now()
        line = AnnotationEvent(about, tag, "present", at, "work", None if tag else "open")
        append_annotations(self.stores["work"].annotations, device, [line])
        self.made_up.add(line)
        if heard_by:
            self._exchange(heard_by, "work")

    @precondition(lambda self: not self.is_honest)
    @rule(
        by=st.sampled_from(["work", *_SPOKES]),
        device=st.sampled_from(_SPOKES),
        source=st.sampled_from([_OPEN, *(f"claude_code/{name}" for name in _SPOKES), _ROWS]),
        generation=st.integers(1, 3),
        heard_by=st.none() | st.sampled_from(_SPOKES),
    )
    def work_erases_what_it_was_not_sent(
        self, by: str, device: str, source: str, generation: int, heard_by: str | None
    ) -> None:
        """In whose name it likes: of a log, more than there is of it, and of rows, what is yet to come. Of what this
        says that it is gone, nothing is; but work does away with what else it was sent of the same conversation, the
        other machine's copy and the rows, and that it may."""
        at = Address(device, source, generation + (source == _ROWS), None if source == _ROWS else 1)
        self._work_erases(by, at, **({} if source == _ROWS else {"lines": 10**6, "first_byte": 0, "bytes": 10**9}))
        self.work_says_it_is_gone |= source == _OPEN
        if heard_by:
            self._exchange(heard_by, "work")

    @precondition(lambda self: not self.is_honest)
    @rule(by=st.sampled_from(["work", *_SPOKES]), heard_by=st.none() | st.sampled_from(_SPOKES))
    def work_erases_what_it_was_sent(self, by: str, heard_by: str | None) -> None:
        """In whose name it likes. It may erase that, but only by its own word."""
        vault, texts = Reader(self.stores["work"].vault), []
        for at in [at for at in vault.sources() if at.source in _SHARED]:
            texts += [text for text in self._texts(vault, at) if text is not None]
            self._work_erases(by, vault.generation(at).address)
            self.work_says_it_is_gone = True
        self._note_erased("work", texts)
        if heard_by:
            self._exchange(heard_by, "work")

    def _work_erases(self, by: str, at: Address, **lines: int) -> None:
        record = {"v": 1, "when": self._now(), "erase": str(at), **lines, "reason": "made up"}
        said = json.dumps(record).encode() + b"\n"
        self.made_up_erasures.add(said)
        log = self.stores["work"].vault / "devices" / by / ERASURES
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("ab") as records:
            records.write(said)

    @rule(name=st.sampled_from(_SPOKES), work_first=st.booleans())
    def lose_a_disk(self, name: str, work_first: bool) -> None:
        """Of a machine that had sent the hub all it had. What was erased on it is erased there. It may turn to the
        server of a single project first."""
        if name not in self.on_a_new_disk:
            self._exchange(name, "hub")
            shutil.rmtree(self.root / name)
            (self.root / name / "logs").mkdir(parents=True)
            Vault(self.stores[name].vault, name)
            self.indexed[name] = set()
            self.on_a_new_disk.add(name)
            if work_first:
                self._exchange(name, "work")

    @rule(spoke=st.sampled_from(_SPOKES), of_hub=st.booleans(), pick=st.integers(0, 50))
    def lose_a_part(self, spoke: str, of_hub: bool, pick: int) -> None:
        """Of a log that the other side has whole: the next exchange brings it back, to the hub from the machine that
        the log is from. What was erased meanwhile stays erased."""
        name, other = ("hub", spoke) if of_hub else (spoke, "hub")
        here, chunks = Reader(self.stores[name].vault), [self.stores[one].vault / "chunks" for one in (name, other)]
        gens = [here.generation(at) for at in self._sources(name) if at.device == spoke or not of_hub]
        there = Reader(self.stores[other].vault)  # who was killed while taking a log in may have its chunks alone
        held = {(at.source, at.device, chunk) for at in there.sources() for chunk in there.generation(at).chunks}
        named = {
            f"{chunk.sha256[:2]}/{chunk.sha256}.zst"
            for gen in gens
            for chunk in gen.chunks
            if chunk.sha256 not in self.forged
            and (gen.address.source, gen.address.device, chunk) in held
            and not any(a < chunk.first_byte + chunk.bytes and chunk.first_byte < a + n for a, n in gen.erased)
        }
        both = [part for part in sorted(named) if all((folder / part).is_file() for folder in chunks)]
        if both and spoke not in self.on_a_new_disk:
            (chunks[0] / both[pick % len(both)]).unlink()
            self._exchange(spoke, "hub")

    def _received(self, name: str) -> set[tuple[str, str]]:
        """The logs that this store has noted: nobody goes by what they say."""
        return set(received_logs(self.stores[name].vault))

    @staticmethod
    def _texts(vault: Reader, at: Address) -> list[bytes | None]:
        """What a source says, one for each line or for each whole object it has been; None where it is erased."""
        generation = vault.generation(at)
        if generation.shape == "blob":
            last = generation.address.generation or 0
            objects = [vault.generation(replace(at, generation=n)) for n in range(1, last + 1)]
            return [None if one.erased else vault.read(one.address) for one in objects]
        return [line.data for line in vault.lines(at)]

    @rule(
        name=st.sampled_from(_names),
        sid=st.sampled_from(["Both", *_SPOKES]),
        tag=st.sampled_from("ab"),
        state=st.sampled_from(["present", "absent"]),
    )
    def tag_session(self, name: str, sid: str, tag: str, state: Literal["present", "absent"]) -> None:
        if name == "work" and sid != "Both":
            return  # nobody there sees another
        self._say(name, AnnotationEvent(f"session:claude_code/{sid}", tag, state, self._now(), name))

    @rule(name=st.sampled_from(_names), project=st.sampled_from(["open", "secret"]), tag=st.sampled_from("ab"))
    def tag_project(self, name: str, project: str, tag: str) -> None:
        if name != "work" or project == "open":
            self._say(name, AnnotationEvent(project_ref(project), tag, "present", self._now(), name))

    @rule(name=st.sampled_from(_names), said=st.sampled_from([(at, p) for at, all_ in _SAID_OF.items() for p in all_]))
    def say_project(self, name: str, said: tuple[str, str | None]) -> None:
        (target, project), at = said, self._now()
        if name == "work" and (project == "secret" or "secret" in target or target.endswith(_SPOKES)):
            return  # nobody there knows of it
        self._say(name, AnnotationEvent.placing(target, project, at=at, by=name))

    def _now(self) -> str:
        self.now += 1
        return datetime.fromtimestamp(self.now, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _say(self, name: str, line: AnnotationEvent) -> None:
        append_annotations(self.stores[name].annotations, name, [line])
        self.lines.append((name, line))

    def _is_open(self, name: str) -> bool:
        """Whether the shared session is in the project that work is sent, by what this machine has heard."""
        return self._takes_for_open(read_annotations(self.stores[name].annotations))

    @staticmethod
    def _takes_for_open(lines: Iterable[AnnotationEvent]) -> bool:
        said = Said.of(lines)
        by_folder = said.of_folder("/w/open")
        return said.sessions.get(f"session:{_OPEN}", by_folder.project if by_folder else "open") == "open"

    @rule(name=st.sampled_from(_SPOKES))
    def index(self, name: str) -> None:
        """From now on this machine can tell the project of each session it holds that is not erased altogether."""
        vault = Reader(self.stores[name].vault)
        told = {at for at in vault.sources() if any(text is not None for text in self._texts(vault, at))}
        self.indexed[name] = {(at.device, at.source) for at in told}

    @rule(server=st.sampled_from(_SERVERS))
    def back_up_a_server(self, server: str) -> None:
        shutil.rmtree(self.root / "backup" / server, ignore_errors=True)
        shutil.copytree(self.root / server, self.root / "backup" / server)

    @rule(server=st.sampled_from(_SERVERS))
    @precondition(lambda self: (self.root / "backup").exists() and not self.on_a_new_disk)
    def put_a_server_back(self, server: str) -> None:
        """From a backup, or with nothing. What was erased there since, the machines say again, if one had heard of it;
        of tags that were set there they do not, so there are none here. Nor is a machine's disk gone at the same time:
        what only these two had would be gone for good."""
        backup, there = self.root / "backup" / server, self.stores[server]
        was = Store(backup / "vault", backup / "tags", server)
        heard = {line for name in _SPOKES for line in self.stores[name].said(server, ERASURES)}
        if there.said(server, ANNOTATIONS) == was.said(server, ANNOTATIONS) and heard >= {
            *there.said(server, ERASURES)
        }:
            self.put_back.add(server)
            shutil.rmtree(self.root / server)
            if backup.exists():
                shutil.copytree(backup, self.root / server)
            Vault(there.vault, server)

    def _exchange(self, name: str, server: str, last: int = 0, *, step: int = 0) -> int:
        """How many bytes went one way or the other."""
        moved = 0
        self.stores[server].tidy()  # as a server does when it is asked for its devices
        called = self.work_calls_itself if server == "work" else server
        there = cast(Store, _Unreliable(self.stores[server], last, step=step, called=called))
        logs = {at for at in self.indexed[name] if at[1] in _SHARED and self._is_open(name)}
        refs, places = ({f"session:{_OPEN}"}, {*map(folder_ref, ("/w/open", "/w", "/"))}) if logs else ((), ())
        own = {at: _ABOUT.get(at[1], _ABOUT[_OPEN]) for at in self.indexed[name] if at[0] == name}
        chosen = Chosen(logs, refs, projects=("open",), places=places, about=own)
        some = "work" if server == "work" else None
        pushes_and_pulls = [partial(push, self.stores[name], there, chosen if some else None)]
        pushes_and_pulls.append(taking := partial(pull, self.stores[name], there, sent_some=some))
        if name in self.on_a_new_disk:  # it has less than the server has of it, and takes that back first
            pushes_and_pulls.insert(0, taking)
        for does in pushes_and_pulls:
            had = self._in_its_own_name(name)
            with contextlib.suppress(ExchangeError) if some and not self.is_honest else contextlib.nullcontext():
                done = does()
                all_came, moved = not done.left_out, moved + done.size
                assert (all_came and not done.not_erased) or not self.is_honest
                if does is taking and not some and all_came:  # what the hub is sure of, nobody doubts who heard it
                    there = {(at.device, at.source) for at in Reader(self.stores["hub"].vault).sources()}
                    assert self._received(name) & there <= self._received("hub")
            if some:  # it says nothing in this machine's name, but for logs that go back to where none are
                # The machine itself says for it what a person said of the project, on whichever machine.
                logs, words, of_work = self._in_its_own_name(name)
                has_its_own = {(log, noted) for log, noted in had[0] if not noted}
                more = {AnnotationEvent.from_dict(json.loads(line)) for line in words[len(had[1]) :]}
                said = {line for _, line in self.lines if line.tag is None} if does is not taking else set()
                assert words[: len(had[1])] == had[1] and more <= said | {line.without_the_name() for line in said}
                assert has_its_own <= logs <= had[0] or not has_its_own
                others = [d for d in self.stores["work"].devices() if d != name]
                theirs = {line for device in others for line in self.stores["work"].said(device, ANNOTATIONS)}
                assert not has_its_own or of_work - had[2] <= theirs
            self.on_a_new_disk -= {name} if does is taking and not some else set()
        return moved

    def _in_its_own_name(self, name: str) -> tuple[set[tuple[Any, bool]], list[bytes], set[bytes]]:
        """The logs of a machine's own, each with whether it is noted, what it says itself, and what it has as the
        words of the server of a single project."""
        store, noted = self.stores[name], self._received(name)
        logs = {log: there for log, there in store.held(name).items() if log.startswith("sources/")}
        own = {((log, there), (name, source_of(log)) in noted) for log, there in logs.items()}
        return own, store.said(name, ANNOTATIONS), {*store.said(words_of("work"), ANNOTATIONS)}

    @rule(
        name=st.sampled_from(_SPOKES),
        server=st.sampled_from(["hub", "work"]),
        last=st.integers(1, 12),
        step=st.just(0) | st.integers(1, 60),
    )
    def exchange_until_cut_off(self, name: str, server: str, last: int, step: int) -> None:
        with contextlib.suppress(ConnectionError):
            self._exchange(name, server, last, step=step)

    @rule()
    def exchange_everything(self) -> None:
        """Whatever was cut off before, a few rounds bring every store to the same state, with nothing erased in it;
        the one of a single project to the same state for that."""
        unsure: set[Address] = set()
        for _ in range(3):
            for name, server in itertools.product(_SPOKES, ("hub", "work")):
                self.index(name)
                self._exchange(name, server)
                for one in (name, server):
                    held_by = spread_erasures(Vault(self.stores[one].vault, one)).held_by
                    known = {(at.device, at.source) for at in self._sources(one) if one != "work" or self.is_honest}
                    unsure.update(at for at in held_by if (at.device, at.source) in known)
        for name, server in itertools.product((*_SPOKES, "laptop"), ("hub", "work")):
            self._exchange(name, server)
        for name, server in itertools.product(_SPOKES, ("hub", "work")):
            assert not self._exchange(name, server) or not self.is_honest

        work, hub = self.stores["work"], self.stores["hub"]
        copies = [self._held_by(name) for name in (*_SPOKES, "hub")]
        assert copies[0] == copies[1] == copies[2]
        reader = Reader(hub.vault)
        shared = [at for at in self._sources("hub") if at.source in _SHARED]
        there = [at for at in shared if any(text is not None for text in self._texts(reader, at))]
        there = there if self._is_open("laptop") else []
        for at in there if self.is_honest else ():
            assert self._texts(Reader(work.vault), at) == self._texts(reader, at)
        self._rows_go_with_the_conversation(reader, unsure)
        shown = {(at.device, at.source) for at in self._sources("hub")}
        for name in (*_SPOKES, "hub"):
            for at in spread_erasures(Vault(self.stores[name].vault, name)).held_by:
                if (at.device, at.source) in shown and at.source in (_OPEN, _ROWS, _MORE):  # it may have gone on since
                    assert self.captured[at.device, at.source][-1][0] > self.whole_at
        spared = {self.written[at.device, at.source][n] for at in unsure for n in range(len(self._texts(reader, at)))}
        # What a machine captures of a log after all of it was erased is taken for new, also if another had it before
        spared.update(*(self.written[at][before:] for at, before in self.went_on.items()))
        spared.add(b"\n")  # what is left of a line, which a forged log says too
        for name, store in self.stores.items():
            # A tag set on one server is told to the machines, and by them to no other server. What work says of
            # projects is told to nobody
            others = {"hub": {"work"}, "work": {"hub"}}.get(name, set())
            said = [line for by, line in self.lines if by not in others and (by != "work" or line.tag is not None)]
            if name != "work":
                heard = [line for line in read_annotations(store.annotations) if line not in self.made_up]
                assert fold_annotations(heard) == fold_annotations(said)
        if self.is_honest:
            self._work_heard_what_is_for_it(there != [])
        for name, store in ((n, one) for n, one in self.stores.items() if n != "work" or self.is_honest):
            for zst in store.vault.glob("chunks/*/*.zst"):
                assert self.forged.get(zst.stem, name) == name  # it put the file there by hand
                kept = set(rawcask_zstd.decompress(zst.read_bytes()).splitlines(keepends=True))
                assert not kept & (self.erased - spared - self.not_for_sure)

    def _work_heard_what_is_for_it(self, open_: bool) -> None:
        """All the tags of the open project, and of its session; and what it has of that one, if not all is erased, it
        has in that project if it is there, whoever said so, and else in none: but for what is said on its own page."""
        work = self.stores["work"]
        at_work = {line for line in read_annotations(work.annotations) if line.by != "work"}
        said = [line for by, line in self.lines if by in _SPOKES]
        for_it = {project_ref("open"), *([f"session:{_OPEN}"] if open_ else [])}
        assert {line for line in said if line.tag is not None and line.target in for_it} <= at_work
        vault = Reader(work.vault)
        if any(text is not None for at in vault.sources() for text in self._texts(vault, at)):
            assert self._takes_for_open(at_work) == self._is_open("laptop")

    def _erased_by_name(self) -> set[str]:
        """An erasure names a log, which work may make up under the name of one that a machine has: those that it did,
        where a text of them was erased."""
        return self.made_up_logs if self.erased.intersection(self.made_up_texts) else set()

    def _rows_go_with_the_conversation(self, hub: Reader, unsure: set[Address]) -> None:
        """Where all that a machine has of it is erased, no machine keeps any rows of it; where it is erased in part, or
        went on since, what is left of the rows is told of; and where nobody erased a thing, none is."""
        texts = {at: self._texts(hub, at) for at in self._sources("hub")}
        said = [now for at, now in texts.items() if at.source in (_OPEN, _ROWS, _MORE)]
        rows = [at for at, now in texts.items() if at.source in (_ROWS, _MORE) and now != [None]]
        if any(set(now) == {None} for now in said):
            assert not rows
        told = {(at.device, at.source) for at in unsure}
        if any(None in now for now in said):
            assert {(at.device, at.source) for at in rows} <= told
        elif self._erased_by_name().isdisjoint(_SHARED):
            assert not told

    @invariant()
    def every_store_reads_what_was_written(self) -> None:
        of_it = {
            source: {text for at, said in self.written.items() if at[1] == source for text in said}
            for source in _SHARED
        }
        gone, by_name = self.erased | self.may_go, self._erased_by_name()
        gone = gone.union(*(said for (_, source), said in self.written.items() if source in by_name))
        gone |= of_it[_OPEN] if self.work_says_it_is_gone else set()
        shared = of_it[_OPEN] | of_it[_ROWS] | of_it[_MORE]
        if self.work_says_it_is_gone or by_name & set(_SHARED) or gone & shared:
            gone = gone.union(*(of_it[source] for source in _IMPORTS))  # they may go with it
        for (_, source), said in self.written.items():
            if source == _OLD_NAMES and gone.intersection(said):
                gone.update(said)  # each time they say again what they said before
        for name, store in self.stores.items():
            vault = Reader(store.vault)
            for at in self._sources(name) if name != "work" or self.is_honest else ():
                said, now = self.written[at.device, at.source], self._texts(vault, at)
                for text, read in zip(said, now, strict=at.device == name and name not in self.on_a_new_disk):
                    assert read == text or (read is None and text in gone)

    @invariant()
    def a_second_passes(self) -> None:
        self.now += 1

    @invariant()
    def no_machine_takes_what_work_says_for_its_own_words(self) -> None:
        """Nor is it passed on to another server as such, nor taken for another machine's."""
        for device, name in itertools.product((*_SPOKES, "hub", "desk", "work"), (*_SPOKES, "hub")):
            lines = map(json.loads, self.stores[name].said(device, ANNOTATIONS))
            assert self.made_up.isdisjoint(map(AnnotationEvent.from_dict, lines))
            assert self.made_up_erasures.isdisjoint(self.stores[name].said(device, ERASURES))

    def _sources(self, name: str) -> list[Address]:
        """The logs of a store that are not noted."""
        noted = self._received(name)
        return [at for at in Reader(self.stores[name].vault).sources() if (at.device, at.source) not in noted]

    def _held_by(self, name: str) -> dict[tuple[str, str], object]:
        """What a store holds that work did not make up, of each device that the hub knows. That a log which work made
        up is erased, the machine that it is said to be from does not hear, for it could be one that is yet to come."""
        store, noted = self.stores[name], self._received(name)
        held: dict[tuple[str, str], object] = {}
        for device in self.stores["hub"].devices():
            for log, there in store.held(device).items():
                if log == ANNOTATIONS:
                    lines = {AnnotationEvent.from_dict(json.loads(line)) for line in store.said(device, log)}
                    held[device, log] = lines - self.made_up if device != words_of("work") else None
                elif log == ERASURES:
                    erased = [(line, json.loads(line)) for line in store.said(device, log)]
                    held[device, log] = {
                        line
                        for line, said in erased
                        if Address.parse(said.get("erase") or said["replace"]).source not in self.made_up_logs
                    }
                    if device == "hub" and "hub" in self.put_back:
                        del held[device, log]
                elif (device, source_of(log)) not in noted:
                    held[device, log] = there
        return {at: there for at, there in held.items() if there}

    @invariant()
    def work_hears_of_one_session_only(self) -> None:
        """At any time, cut off or not: not a line, a tag or an erasure of another, not even in a chunk kept aside. Nor
        the name of another project, or of a folder of one."""
        work = self.stores["work"]
        made_up = () if self.is_honest else (_MADE_UP, *(f"claude_code/{name}" for name in _SPOKES))
        assert {at.source for at in Reader(work.vault).sources()} <= {*_SHARED, *made_up}
        places = {folder_ref("/w/open"), folder_ref("/w"), project_ref("open")}
        heard = {event for event in read_annotations(work.annotations)} - self.made_up
        its_own = {f"session:{source}" for source in made_up}  # that these are in none of its projects, it may hear
        about = {event.target for event in heard if event.tag or event.project or event.target not in its_own}
        assert about <= {f"session:{_OPEN}", *places}
        assert not any(b"secret" in path.read_bytes() for path in work.annotations.glob("*"))
        logs = [path.read_text() for path in work.vault.glob(f"devices/*/{ERASURES}")]
        assert not self.is_honest or not any(f"/claude_code/{name}" in log for log in logs for name in _SPOKES)
        for at in Reader(work.vault).sources():
            held = len(self._texts(Reader(work.vault), at))
            self.at_work.update(self.written.get((at.device, at.source), ())[:held])
        erasures = [json.loads(line) for log in logs for line in log.splitlines()]
        names = {name for said in erasures for name in names_and_reason(said.get("reason"))[0] or ()}
        assert not self.is_honest or names <= set(names_and_reason(self._naming(*self.at_work))[0] or ())
        others = {text for (_, source), said in self.written.items() if source not in _SHARED for text in said} - {
            b"\n"
        }
        for zst in work.vault.parent.rglob("*.zst"):
            assert others.isdisjoint(rawcask_zstd.decompress(zst.read_bytes()).splitlines(keepends=True))


_FALSE = ("longer", "earlier", "past the end", "of the next generation", "all that comes", "of no line")


@settings(max_examples=60, deadline=None)
@given(
    journal=st.booleans(),
    named=st.integers(0, 7),
    erased=st.none() | st.integers(0, 7),
    false=st.sampled_from(_FALSE),
    by=st.sampled_from([1, 50, 10**12]),
    target=st.sampled_from([1, 200, 1 << 22]),
    place=st.none() | st.integers(0, 2),
    twin=st.booleans(),
    noted=st.booleans(),
)
def test_a_false_record_of_an_erasure_takes_the_lines_that_it_names_and_no_other(
    journal: bool,
    named: int,
    erased: int | None,
    false: str,
    by: int,
    target: int,
    place: int | None,
    twin: bool,
    noted: bool,
) -> None:
    """One that is on a server already, in the name of a machine that has erased something itself. Whatever it says of
    bytes and of lines to come, the log goes on whole on its machine, and a new machine can have all of it. One of other
    bytes than its lines have goes no further than to those that cannot tell. It keeps nothing else back, were it a
    record of the same lines with their bytes; and each exchange says so, and sends nothing else again if there is room
    to note it."""
    room = patch("siftd.capture.exchange.MAX_REFUSED", MAX_REFUSED if noted else 0)
    with tempfile.TemporaryDirectory(prefix="siftd_false_") as tmp, room:
        names = ("laptop", "hub", "new", "eve", "aaa", "clean")
        stores = {n: Store(Path(tmp, n, "vault"), Path(tmp, n, "tags"), n) for n in names}
        laptop, hub, new, eve, aaa, clean = stores.values()
        vault = Vault(laptop.vault, "laptop")
        Vault(hub.vault, "hub")
        roam = RoamSession(Path(tmp, "workers"), "roam")
        log = roam.path if journal else Path(tmp, "s.jsonl")
        said = 0

        def goes_on() -> Address:
            nonlocal said
            for _ in range(3):
                said += 1
                if journal:
                    roam.ask(1, f"words {said}")
                else:
                    log.write_bytes(b"".join(f"line {n + 1}\n".encode() for n in range(said)))
            harness = pi_roam.HARNESS if journal else claude_code.HARNESS
            return capture_source(vault, harness, log, target=target, force=True).address

        def reads(store: Store, at: Address) -> list[bytes | None]:
            return [line.data for line in Reader(store.vault).lines(replace(at, generation=None))]

        at = goes_on()
        was = list(vault.lines(at))
        says, last = was[1:-1] if journal else was[:-1], was[-1]  # a journal's first line names the conversation
        line, gone = (says[n % len(says)] for n in (named, erased or 0))
        if erased is not None:
            vault.erase(gone.address, reason="r")
        gone = set() if erased is None else {(gone.address.line or 0) - 1}
        assert not push(laptop, hub).left_out

        begin, size = line.offset or 0, len(line.data or b"")
        n, count = line.address.line or 0, 1
        if false == "longer":
            size += by
        elif false == "earlier":
            begin, size = max(0, begin - by), size + by
        elif false in ("past the end", "of the next generation"):
            n = (last.address.line or 0) + 1 if false == "past the end" else 1
            count, begin = 5, (last.offset or 0) + len(last.data or b"")
        else:
            assume(not journal)  # one without the lines that name things is begun anew, as the next test has it
            count = 1 << 40
        where = replace(at, line=n, generation=(at.generation or 0) + (false == "of the next generation"))
        record = {"v": 1, "when": "2026-12-22T10:00:00Z", "erase": str(where), "reason": "exchange"}
        record |= {"lines": count, "first_byte": begin, "bytes": size}
        if false == "of no line":
            record = {"v": 1, "when": "2026-12-22T10:00:00Z", "erase": str(at), "reason": "exchange"}
            n = 1
        taken = set(range(n - 1, min(n - 1 + count, len(was)))) if false != "of the next generation" else set()
        misplaced = false in ("longer", "earlier")
        # Of a line between two erased ones nobody can tell where it begins: what is said of that may be taken later.
        is_plain = not (twin and gone)
        (own := Path(tmp, "own.jsonl")).write_bytes(b"its first\nSECRET\nits last\n")
        own_at = Vault(aaa.vault, "aaa").capture("claude_code/own", own, target=target, force=True).address
        if place is not None:
            erase_source(Vault(aaa.vault, "aaa"), replace(own_at, line=2))
        assert not push(aaa, hub).left_out
        said_by_aaa = hub.said("aaa", ERASURES)
        # With bytes that JSON lets through and that are no text
        lie = json.dumps(record).encode().replace(b"exchange", b"\xed\xa0\x80") + b"\n"
        said_by_aaa.insert(place or 0, lie)
        if twin and misplaced:
            true = record | {"first_byte": line.offset, "bytes": len(line.data or b"")}
            said_by_aaa.append(json.dumps(true).encode() + b"\n")
        for store in (hub, eve):
            erasures = store.vault / "devices" / "aaa" / ERASURES
            erasures.parent.mkdir(parents=True, exist_ok=True)
            erasures.write_bytes(b"".join(said_by_aaa))

        assert not push(laptop, clean).left_out
        Vault(eve.vault, "eve")
        for again in (False, True):
            for exchange, ours, theirs in ((push, eve, clean), (pull, laptop, hub)):
                sent = list[Parcel]()
                parcels = Store.parcels

                def watched(store: Store, device: str, held: Any, *names: Any) -> Iterator[Parcel]:
                    for parcel in parcels(store, device, dict(held), *names):  # as it crosses the wire
                        sent.extend([parcel] if device == "aaa" else [])
                        yield parcel

                with patch.object(Store, "parcels", watched):
                    done = exchange(ours, theirs)
                if again and not is_plain:
                    continue
                assert [(one.device, one.log, type(one.why)) for one in done.left_out] == (
                    [("aaa", ERASURES, Misplaced)] if misplaced else []
                )
                assert not again or not noted or (sent == [] and done.size == 0)
                told = [str(one.why) for one in done.left_out if noted]
                assert not is_plain or [str(one.why) for one in erasures_left_out(ours.vault)] == told
        assert reads(laptop, own_at) == [b"its first\n", None if place is not None else b"SECRET\n", b"its last\n"]
        offers = [tail.data for one in Offer(eve, clean).parcels() if isinstance(one, tuple) for tail in one[1].tails]
        assert not is_plain or offers == ([lie] if misplaced else [])
        for store in (laptop, clean):
            taken_in = {*store.said("aaa", ERASURES)}
            assert taken_in == {*said_by_aaa} - ({lie} if misplaced and (is_plain or lie not in taken_in) else set())

        now = goes_on()
        texts = [one.data for one in was]
        texts += [one.data for one in list(vault.lines(now))[len(was) :]]
        assert len(texts) >= len(was) + 3 and None not in texts and not any(b"\0" in (text or b"") for text in texts)
        here = gone if misplaced and not twin else gone | taken
        assert reads(laptop, now) == [None if i in here else text for i, text in enumerate(texts)]
        assert not push(laptop, hub).left_out and not pull(new, hub).left_out
        for store in (hub, new):
            assert reads(store, now) == [None if i in gone | taken else text for i, text in enumerate(texts)]

        # What was held against another text than is there now is asked for, and offered, again.
        shutil.rmtree(Path(tmp, "clean"))
        laptop.forget("laptop", laptop.logs_of("laptop")[now.source])
        for exchange, ours, theirs in ((push, eve, clean), (pull, laptop, hub)):
            assert not exchange(ours, theirs).left_out and not [*erasures_left_out(ours.vault)]
        assert {*clean.said("aaa", ERASURES)} == {*laptop.said("aaa", ERASURES)} == {*said_by_aaa}


_FOREIGN_STEPS = st.one_of(
    st.tuples(st.just("say"), st.integers(0, 1)),
    st.tuples(st.just("change"), st.integers(0, 9)),
    st.tuples(st.just("capture"), st.booleans()),
    st.tuples(st.just("erase"), st.sets(st.integers(0, 30), max_size=4), st.booleans()),
    st.tuples(st.just("erase all from"), st.integers(0, 30)),
)


@settings(max_examples=100, deadline=None)
@given(steps=st.lists(_FOREIGN_STEPS, max_size=16), pace=st.sampled_from([0, 0.4, 1, 60]))
@example([("say", 0), ("capture", False), ("erase", set(), True), ("say", 0)], 1)
@example(
    steps=[("say", 0), ("capture", False), ("erase", {4}, True), ("say", 1), ("capture", True), ("say", 1)], pace=1
)
@example([("capture", False), ("say", 0), ("capture", False), ("erase all from", 2), ("capture", False)], 1)
@example(
    steps=[("say", 0), ("capture", False), ("say", 0), ("capture", False), ("erase", {4}, True), ("say", 0)], pace=1
)
@example([("say", 0), ("capture", False), ("say", 0), ("capture", False), ("erase", {4, 5}, False)], 1)
@example(
    steps=[("say", 0), ("capture", False), ("say", 0), ("capture", False), ("erase", {5}, False), ("say", 0)], pace=1
)
@example([("say", 0), ("say", 1), ("capture", False), ("erase", {0, 1, 4}, False)], 1)
@example(
    steps=[("say", 0), ("capture", False), ("say", 0), ("capture", False), ("erase", {5}, True), ("say", 0)], pace=1
)
def test_a_journal_goes_on_whatever_is_erased_of_it(steps: list[tuple[Any, ...]], pace: float) -> None:
    """Also the lines that name what was captured, or a conversation, which siftd itself leaves. What was erased comes
    back into no part of the vault, and nothing else that was captured is lost, nor what is said from the next capture
    on. What was said before that one is lost only where nobody can tell it from what was erased: not where its row is
    from a later second than the capture before. Where something was lost, it is said of the generations before that
    they may still have some."""
    with tempfile.TemporaryDirectory(prefix="siftd_anew_") as tmp:
        root = Path(tmp)
        clock = 1_796_637_600.0
        roam = RoamSession(root / "workers", "roam", now=lambda: clock)
        agents = [1, roam.send_agent(1)]
        store = Store(root / "vault", root / "tags", "laptop")
        vault, eve = Vault(store.vault, "laptop", now=lambda: clock), Vault(store.vault, "eve")
        at = Address("laptop", "pi_roam/roam")
        made: dict[str, float] = {}  # each row, and when
        kept_at = 0.0  # when the journal grew last
        says: dict[str, tuple[int, str]] = {}  # each row, whose it is, and what it says now
        lines: list[bytes] = []  # of the generation there is, with what is erased
        gone = set[str]()
        captured = set[str]()
        untold = set[str]()

        def erase(numbers: Collection[int]) -> None:
            text = b"".join(lines[n - 1] for n in numbers)
            gone.update(one for one in captured if one.encode() in text)

        def capture(stopped: bool) -> None:
            nonlocal lines, kept_at
            left = [line.data if line.data != b"\n" else None for line in vault.lines(at)] if lines else [b""]
            ends = [n for n, line in enumerate(lines) if line.startswith(b'{"captured"')]
            nameless, first = False, 0
            for end, following in itertools.zip_longest(ends, ends[1:]):
                if left[end] is None:  # and it is known to be such a line by the next one, or as the last of all
                    known = following is None or left[following] is not None
                    nameless |= None in left[first : end if known else end + 1]
                first = end + 1
            if nameless:
                old = {name for name in says if int(made[name]) <= int(kept_at)}
                untold.update(text for name, (_, text) in says.items() if text not in captured and name in old)
            erases = KeyboardInterrupt if stopped else Vault.erase_many
            with patch.object(Vault, "erase_many", autospec=True, side_effect=erases):
                with contextlib.suppress(KeyboardInterrupt):
                    capture_source(vault, pi_roam.HARNESS, roam.path, target=200, force=True)
            before, lines = lines, [line.data or b"" for line in vault.lines(at)]
            kept_at = clock if lines != before else kept_at
            if [line.strip() for line in lines[: len(before)]] == [(line or b"").strip() for line in left]:
                lines[: len(before)] = before
            captured.update(text for _, text in says.values() if text.encode() in b"".join(lines))

        for number, (step, *args) in enumerate([*steps, ("capture", False), ("say", 0), ("capture", False)]):
            text = f"ROAM_{number:03d}."
            clock += pace
            if step == "say":
                agent = agents[args[0]]
                says[name := roam.ask(agent, text)] = agent, text
                made[name] = clock
            elif step == "change" and says:
                name = [*says][args[0] % len(says)]
                agent = says[name][0]
                roam.ask(agent, text, int(name.partition("/")[2]))
                says[name] = agent, text
            elif step == "capture":
                capture(*args)
            elif step == "erase" and lines:
                numbers = {1 + n % len(lines) for n in args[0]} | ({len(lines)} if args[1] else set())
                erase(numbers)
                now = vault.generation(at).address
                eve.erase_many([Span(replace(now, line=n)) for n in numbers], reason="by whoever")
            elif step == "erase all from" and lines:
                first = 1 + args[0] % (len(lines) + 1)
                erase(range(first, len(lines) + 1))
                record = {"v": 1, "when": "2026-12-24T10:00:00Z", "reason": "by whoever", "lines": 1 << 40}
                record |= {"erase": str(replace(vault.generation(at).address, line=first)), "first_byte": 0, "bytes": 1}
                (eve.root / "devices" / "eve").mkdir(exist_ok=True)
                with (eve.root / "devices" / "eve" / ERASURES).open("ab") as log:
                    log.write(json.dumps(record).encode() + b"\n")
                eve.settle()
        unsure = spread_erasures(vault).held_by
        if all(args == [set(), True] for step, *args in steps if step.startswith("erase")):
            assert not unsure, "a line that names what was captured says nothing"
        assert not any(line.data == b"\n" for line in vault.lines(at)), "what is blank is erased, by the record too"

        begun = vault.generation(at).address
        for text in ("", "and the last."):
            if text:
                says[roam.ask(1, text)] = 1, text
            capture_source(vault, pi_roam.HARNESS, roam.path, target=200, force=True)
            unsure = spread_erasures(vault).held_by
            now = {text for _, text in says.values()}
            shown = repr(assemble(reconstruct_bundle(vault, pi_roam.HARNESS, at).bundle).conversations)
            assert now - gone - untold <= {text for text in now if text in shown} <= now - gone
        assert vault.generation(at).address == begun, "begun anew once and for all"
        assert unsure or not any(text.encode() in _chunks(vault.root) for text in gone)
        hub = Store(root / "hub", root / "hub-tags", "hub")
        assert not push(store, hub).left_out
        assert [line.data for line in Reader(hub.vault).lines(at)] == [line.data for line in vault.lines(at)]


TestExchange = ExchangeMachine.TestCase
TestExchange.settings = settings(max_examples=60, stateful_step_count=25, deadline=None)


#: Folders of which what a log says of one may place what ran in another; and the addresses of repositories.
_NEAR = (
    ("/w/open", "/w/open/lib"),
    ("/w/open", "/w/open/lib"),
    ("/w/open", "/x/gone"),
    ("/w/open", "/w/open/lib", "/w/.worktrees/open/fix"),
    ("/w", "/w/open", "/w/open/lib", "/w/secret"),
)
_REMOTES = ("git@host:org/open.git", "git@host:org/backend.git")
_PLACES = (
    *(folder_ref(at) for at in {"/x", *itertools.chain(*_NEAR)}),
    *map(repository_ref, ("host/org", "host/org/open")),
)


@dataclass(frozen=True)
class _Log:
    """A log and the conversations in it. It is ``read`` when the index has all of it, and ``given`` when it is here
    from a server for some projects, which has it."""

    device: str
    harness: str
    ran: tuple[tuple[dict[str, Any], int | None], ...]
    read: bool
    given: bool


def _often(**each: int) -> st.SearchStrategy[str]:
    """One of these, each as often as it stands."""
    return st.sampled_from([one for one, often in each.items() for _ in range(often)])


@st.composite
def _said_and_done(draw: st.DrawFn) -> list[tuple[Any, ...]]:
    """What two machines capture, what people say of a few things, and where it goes meanwhile."""
    near, remote = draw(st.sampled_from(_NEAR)), draw(st.sampled_from([None, None, *_REMOTES]))
    ran = st.tuples(
        st.builds(
            where_it_ran,
            st.sampled_from(near),
            remote=st.sampled_from([None, remote]),
            branch=st.sampled_from([None, None, "main", "main", "main", "HEAD"]),
            repository=st.sampled_from([None, None, None, near[0], "/w", ""]),
        ),
        st.sampled_from([None, None, None, None, 0, 1, 2]),  # which of the ones before sent it
    )
    log = st.builds(
        _Log,
        device=_often(laptop=5, bench=1),
        harness=_often(claude_code=3, opencode=1),
        ran=st.lists(ran, min_size=1, max_size=2).map(tuple),
        read=st.sampled_from([True, True, True, True, False]),
        given=st.sampled_from([False, False, False, False, False, False, True]),
    )
    who, which = st.sampled_from([*_SPOKES, "hub"]), st.integers(0, 3)  # of those that there are by then
    steps = {
        "log": st.tuples(log),
        "say": st.tuples(who, which, st.sampled_from(["secret", "secret", "open", None])),
        "say of a place": st.tuples(who, st.sampled_from(_PLACES), st.sampled_from(["secret", "open", "open", None])),
        "tag": st.tuples(who, which | st.sampled_from(["project:open", "project:secret"]), st.sampled_from("ab")),
        "push": st.tuples(_often(laptop=3, bench=1)),
        "exchange": st.tuples(st.sampled_from(_SPOKES)),
        "read": st.just(("",)),
    }
    kinds = _often(**{"log": 4, "say": 3, "say of a place": 1, "tag": 1, "push": 3, "exchange": 1, "read": 1})
    return [(kind, *draw(steps[kind])) for kind in draw(st.lists(kinds, min_size=4, max_size=16))]


def _ran(folder: str, parent: int | None = None, *, branch: str | None = "main", **git: str) -> Any:
    return where_it_ran(folder, **{"remote": None, "repository": None} | git, branch=branch), parent


def _log(*ran: Any, harness: str = "claude_code", given: bool = False, device: str = "laptop") -> tuple[Any, ...]:
    return "log", _Log(device, harness, ran, read=True, given=given)


_PUSH, _BELOW = ("push", "laptop"), _ran("/w/open/lib")


def _moved(target: int | str) -> list[tuple[Any, ...]]:
    return [_log(_ran("/w/open")), ("say", "laptop", target, "open"), _PUSH, ("say", "laptop", target, "secret"), _PUSH]


@given(steps=_said_and_done())
@example(steps=_moved(0))
@example(steps=_moved(folder_ref("/w/open")))
# That /w/open is a repository the log of another says, or where the one with this address is; and that log does not go
@example(steps=[_log(_ran("/w/open")), _log(_BELOW), ("tag", "laptop", 1, "a"), ("say", "laptop", 0, "secret"), _PUSH])
@example(
    steps=[
        _log(_ran("/w/open", remote=_REMOTES[1], repository="/w/open")),
        _log(_ran("/x/gone", remote=_REMOTES[1])),
        ("say", "laptop", 0, "secret"),
        ("say", "laptop", folder_ref("/w/open"), "open"),
    ]
)
# or went before, and still says so there; or goes with one that is held back; or comes when the other one is there
@example(steps=[_log(_ran("/w/open")), _log(_BELOW), _PUSH, ("say", "laptop", 0, "secret")])
@example(
    steps=[
        _log(_ran("/w/open"), harness="opencode"),
        _log(_BELOW, _ran("/x/open")),
        _log(_ran("/x/open/lib")),
    ]
)
@example(steps=[_log(_ran("/w/open")), _PUSH, _log(_ran("/w/open", repository="/w"), harness="opencode")])
# Nor is a log that the server gave a witness here, and there it is one
@example(steps=[_log(_ran("/w/open", repository="/w"), given=True), _log(_ran("/w/open"))])
# Two that say different things of a folder, of which one was there and was right: that one may go on
@example(
    steps=[
        _log(_ran("/w/open"), harness="opencode"),
        _log(_ran("/w/open", branch=None)),
        _PUSH,
        _log(_ran("/w/open", branch="HEAD")),
    ]
)
# An agent that was sent by an agent whose log does not go, and what is said of the one that sent that
@example(
    steps=[
        _log(_ran("/w/open")),
        _log(_ran("/w/open", 0), _ran("/w/secret")),
        _log(_ran("/w/open", 1)),
        _PUSH,
        ("say", "laptop", 0, "secret"),
    ]
)
# or whose log only the server has, from another machine, so that nobody here knows who sent that one
@example(
    steps=[
        _log(_ran("/w/open")),
        _log(_ran("/w/open", 0), device="bench"),
        _log(_ran("/w/open", 1)),
        ("push", "bench"),
        _PUSH,
        ("say", "laptop", 0, "secret"),
        _PUSH,
    ]
)
@settings(max_examples=200, deadline=None)
def test_a_server_for_one_project_has_each_conversation_where_it_is_and_hears_no_other_name(
    steps: list[tuple[Any, ...]],
) -> None:
    """Two machines capture conversations, some of which are placed by what the logs of others say of a folder or an
    address, and whose logs may go to no such server. People say of them, and of what they ran in, which project they
    are in; the machines exchange that with a hub, and push to a server that is sent the project called open.

    Every line there is about a conversation that was sent there or was known to be of that project, or about what that
    ran in, and names no other. And whenever a machine that knows all that is there has pushed, the server derives of
    each conversation that it has from it the project that it is in here, or that it is in none that it knows; but for
    those that the push names. What is not sent, and would be right there, is named as well."""
    with tempfile.TemporaryDirectory(prefix="siftd_words_") as tmp:
        stores = {
            name: Store(Path(tmp, name, "vault"), Path(tmp, name, "tags"), name) for name in (*_SPOKES, "hub", "work")
        }
        for name, store in stores.items():
            Vault(store.vault, name)
        logs: dict[tuple[str, str], _Log] = {}  # each by its device and its source
        ran: dict[tuple[str, str], tuple[Facts, ...]] = {}  # and the conversations in it
        refs: list[str] = []
        work, may_hear = stores["work"], {"project:open"}
        seen: Counter[str] = Counter()  # of what the property is about, that a run may never come to

        def capture(log: _Log) -> None:
            at, facts = (log.device, f"{log.harness}/c{len(refs)}"), list[Facts]()  # named after the first in it
            for n, (where, parent) in enumerate(log.ran, start=len(refs)):
                refs.append(f"session:{log.harness}/c{n}")
                sent_by = f"c{parent % n}" if parent is not None and n else None
                facts.append(Facts(refs[n], log.harness, f"c{n}", f"c{n}", log.device, **where, sent_by=sent_by))
            logs[at], ran[at] = log, tuple(facts)
            file = Path(tmp, "log.jsonl")
            file.write_text(f"Said in {at[1]}\n")
            for name in (log.device, "work") if log.given else (log.device,):
                Vault(stores[name].vault, log.device).capture(at[1], file, force=True)
            if log.given:
                note_received(stores[log.device].vault, log.device, {at: "work"})

        def logs_in(name: str) -> set[tuple[str, str]]:
            return {(at.device, at.source) for at in Reader(stores[name].vault).sources()}

        def index(name: str) -> tuple[dict[str, OwnConversation], dict[str, Facts]]:
            """What a store makes of the logs that it has and has read: its conversations, and the facts by their id."""
            noted, held = received_logs(stores[name].vault), logs_in(name)
            copy = {session_id(one.ref): (at, one) for at in held if logs[at].read or name != at[0] for one in ran[at]}
            facts = {sid: replace(one, elsewhere=at in noted) for sid, (at, one) in copy.items()}
            said = Said.of(read_annotations(stores[name].annotations))
            places = place_all(facts, said, lambda _ids: {})
            of = {}
            for sid, (at, one) in copy.items():
                over = () if at in noted else places_over(one.folder, one.repository, one.remote)
                sent_by = candidate_parent_refs(one.harness, one.sent_by) if one.sent_by and at not in noted else ()
                of[one.ref] = OwnConversation(
                    places[sid], facts[sid], logs=(at,), ran_in=frozenset(over), sent_by=frozenset(sent_by)
                )
            return of, facts

        def push_to_work(name: str) -> None:
            store, here = stores[name], logs_in(name)
            conversations, _ = index(name)

            def is_open(ref: str) -> bool:
                return conversations[ref].place.project == "open" and conversations[ref].place.by in KNOWN

            captured = [
                CapturedLog(at[1], tuple(conversations[ref].place for ref in held), held, logs[at].read)
                for at in sorted(at for at in here if at[0] == name)
                for held in (tuple(one.ref for one in ran[at]) if logs[at].read else (),)
            ]

            def places_by(
                has: Collection[tuple[str, str]], said: Said, *, without: Collection[str] = (), **_told: Any
            ) -> dict[str, Placed]:
                ones = (one for ref, one in conversations.items() if one.logs[0] in has and ref not in without)
                facts = {session_id(one.facts.ref): replace(one.facts, elsewhere=False) for one in ones}
                return {facts[sid].ref: place for sid, place in place_all(facts, said, lambda _ids: {}).items()}

            offer = Offer(store, work)
            choice = Going(offer, captured, conversations, ["open"], name, "work", places_by).choice()
            of_id = {session_id(ref): ref for ref in conversations}
            guessed, held_back, stray = (
                {of_id[one.id] for one in some} for some in (choice.guesses, choice.would_stray, choice.stray)
            )
            for ref, one in conversations.items():
                if is_open(ref) and ref not in held_back:
                    may_hear.update({ref}, one.ran_in, one.sent_by)
            before, already = store.said(name, ANNOTATIONS), logs_in("work")
            for _ in offer.parcels(choice.chosen):  # as a dry run goes over it
                assert store.said(name, ANNOTATIONS) == before
            offer.push(choice.chosen)
            heard, said = read_annotations(work.annotations), read_annotations(store.annotations)
            assert {line.project for line in heard} <= {"open", None}
            assert {line.target for line in heard} <= may_hear

            has, noted = logs_in("work"), received_logs(store.vault)
            own = {
                at: [one.ref for one in ran[at]] for at in here if at[0] == name and at not in noted and logs[at].read
            }
            for at, held in own.items():
                if at not in has and all(map(is_open, held)):
                    assert not held_back.isdisjoint(held) or logs[at].harness == "opencode"

            def is_right(ref: str, there: Placed) -> bool:
                here = conversations[ref].place
                is_there = there.project == here.project or (there.project is None and here.project != "open")
                return is_there and (there.by in KNOWN or here.by not in KNOWN)

            at_work, facts = index("work")
            sent = {ref for at in own.keys() & has for ref in own[at] if ref not in guessed}
            wrong, named = {ref for ref in sent if not is_right(ref, at_work[ref].place)}, sent & (stray | held_back)
            unknown = has - {at for at in here if at[0] != name or logs[at].read}
            if unknown or not {*heard} <= {*said, *map(AnnotationEvent.without_the_name, said)}:
                assert wrong <= named or any(len(ran[at]) > 1 for at in unknown)  # it knows of the first in each
                return
            assert wrong == named
            going_on = held_back & {ref for at in own.keys() & already for ref in own[at]}
            seen.update({"held back": len(held_back - going_on), "going on": len(going_on)})
            seen["stray"] += len(stray)
            # What it names, no word would put right that anybody said here: the log that does is not there. Of those
            # that are held back that is so of one at least, if all of them went.
            unnamed = Said.of(line if line.project in ("open", None) else line.without_the_name() for line in said)
            would = place_all(facts, unnamed, lambda _ids: {})
            assert not any(is_right(ref, would[session_id(ref)]) for ref in stray)
            if kept := [held for at, held in own.items() if at not in has and not held_back.isdisjoint(held)]:
                facts |= {session_id(ref): conversations[ref].facts for held in kept for ref in held}
                would = place_all(facts, unnamed, lambda _ids: {})
                assert not all(is_right(ref, would[session_id(ref)]) for held in kept for ref in held)

        everything = [("read", ""), *(("exchange", name) for name in (*_SPOKES, *_SPOKES))]
        for number, (step, name, *words) in enumerate([*steps, *everything, ("push", "bench"), ("push", "laptop")]):
            at = f"2026-12-22T10:00:{number:02d}Z"
            of = words[0] if words else None
            if isinstance(of, int):
                if not refs:
                    continue
                of = refs[of % len(refs)]
            if step == "log":
                capture(name)
            elif step == "read":
                logs.update({at: replace(log, read=True) for at, log in logs.items()})
            elif step == "tag":
                append_annotations(stores[name].annotations, name, [AnnotationEvent(of, words[1], "present", at, name)])
            elif step.startswith("say"):
                append_annotations(
                    stores[name].annotations, name, [AnnotationEvent.placing(of, words[1], at=at, by=name)]
                )
            elif step == "exchange":
                push(stores[name], stores["hub"])
                pull(stores[name], stores["hub"])
            else:
                push_to_work(name)

        pushed = [*map(read_annotations, (stores[name].annotations for name in _SPOKES))]
        for name in _SPOKES:
            push(stores[name], stores["hub"])
            pull(stores[name], stores["hub"])
        assert [*map(fold_annotations, pushed)] == [
            fold_annotations(read_annotations(stores[name].annotations)) for name in _SPOKES
        ], "what it said for a server is the last word nowhere that it was not before"
        event(", ".join(sorted(what for what, times in seen.items() if times)) or "names nothing")
        for what in ("held back", "going on", "stray"):
            target(float(min(seen[what], 3)), label=what)


@pytest.mark.parametrize("lines", [0, 2], ids=["names alone", "a log that goes on"])
def test_names_go_in_again_where_nobody_has_heard_that_they_were_erased(lines: int) -> None:
    """Steps that the machine above comes to once in many runs. A stateful test takes no ``@example``."""
    machine = ExchangeMachine()
    try:
        machine.begin(lines=lines, importing=(), is_honest=True)
        machine.import_from_an_old_database(device="laptop", source=_OLD_NAMES)
        machine.exchange_everything()
        machine.erase_the_conversation(name="bench")
        if lines:
            machine.write_and_capture(device="laptop", shared=True, lines=1)
        machine.import_other_names(device="laptop")
        machine.every_store_reads_what_was_written()
        machine.exchange_everything()
        machine.every_store_reads_what_was_written()
        names = Address("laptop", _OLD_NAMES)
        assert {name: machine._texts(Reader(one.vault), names) for name, one in machine.stores.items()} == {
            name: [None, None] for name in machine.stores
        }
    finally:
        machine.teardown()


def test_a_server_of_one_project_hears_no_name_of_a_conversation_that_it_never_had() -> None:
    """Steps that the machine above seldom comes to. The log is in the project of that server, goes on in another, and
    comes back: of what is erased, it hears the name of what it has, once, and no other."""
    machine = ExchangeMachine()
    try:
        machine.begin(lines=2, importing=(), is_honest=True)
        machine.exchange_everything()
        machine.erase_line("laptop", 0, shared=True)
        machine._exchange("laptop", "work")
        machine.say_project("laptop", (f"session:{_OPEN}", "secret"))
        machine.write_and_capture("laptop", shared=True, lines=1)
        machine.erase_line("laptop", 1, shared=True)
        machine.index("laptop")
        assert machine._exchange("laptop", "work") > 0 == machine._exchange("laptop", "work")
        machine.work_hears_of_one_session_only()
        machine.say_project("laptop", (f"session:{_OPEN}", "open"))
        machine.exchange_everything()
        machine.every_store_reads_what_was_written()
        told = map(json.loads, machine.stores["work"].said("laptop", ERASURES))
        assert [names_and_reason(one["reason"]) for one in told if "erase" in one] == [
            (["session:claude_code/text-00001"], "exchange"),
            (None, "exchange"),
        ]
    finally:
        machine.teardown()


@pytest.mark.parametrize("who", ["the hub", "a new disk", "a new disk once more", "somebody else"])
@pytest.mark.parametrize("all_of_it", [False, True])
def test_what_was_erased_of_a_log_that_a_server_made_up_does_not_keep_the_true_one_out(
    who: str, all_of_it: bool
) -> None:
    """Steps that the machine above comes to once in some thousand runs. An erasure names lines, and says how long they
    are; those of the true log by that name are longer. Where all of that log comes in, the record is put right by it;
    and so it is where another line of the log is erased, and only what is left of it comes; also where whoever erased
    the line had erased that one, of the true log, on the disk before."""
    machine, is_new = ExchangeMachine(), who.startswith("a new disk")
    try:
        machine.begin(lines=3, importing=(), is_honest=False)
        reader = "laptop" if is_new else "bench"
        machine.work_makes_up_a_log("laptop", _OPEN, None if is_new else reader)
        if who == "a new disk once more":
            machine.erase_line("laptop", 2, shared=True)
        if is_new:
            machine.lose_a_disk("laptop", work_first=True)
        elif who == "somebody else":
            machine._exchange("laptop", "hub")
        if who != "a new disk once more":
            machine.erase_line("laptop" if who == "the hub" else "hub", 2, shared=True)
        machine.a_second_passes()
        if all_of_it:
            machine.erase_the_conversation(reader)
        else:
            machine.erase_line(reader, 0, shared=True)
        if who == "the hub":
            machine._exchange(reader, "hub")
        machine.exchange_everything()
        machine.every_store_reads_what_was_written()
        texts = {
            name: machine._texts(Reader(machine.stores[name].vault), Address("laptop", _OPEN))
            for name in (*_SPOKES, "hub")
        }
        assert texts == dict.fromkeys(texts, [None, b"text-00002\n", None])
    finally:
        machine.teardown()


_ROAM_STEPS = st.one_of(
    st.tuples(st.just("say"), st.integers(0, 2)),
    st.tuples(st.just("change"), st.integers(0, 9)),
    st.tuples(st.just("capture"), st.sampled_from(_SPOKES)),
    st.tuples(st.just("erase"), st.sampled_from([*_SPOKES, "hub"]), st.integers(0, 2)),
    st.tuples(st.just("exchange"), st.sampled_from(_SPOKES)),
)


_BOTH_THERE = [step for device in _SPOKES for step in (("capture", device), ("exchange", device))]


@given(steps=st.lists(_ROAM_STEPS, min_size=4, max_size=20))
@example(steps=[("say", 0), *_BOTH_THERE, ("erase", "hub", 0)])
@settings(max_examples=40, deadline=None)
def test_what_is_erased_of_one_journal_goes_from_every_other_of_the_session(steps: list[tuple[Any, ...]]) -> None:
    """Two machines capture one session of Pi Roam at different times, so the same rows are other lines on each. What a
    conversation said on one, and nothing else, goes from both and from the server, also where it was captured later."""
    with tempfile.TemporaryDirectory(prefix="siftd_journals_") as tmp:
        root = Path(tmp)
        roam = RoamSession(root / "workers", "roam")
        agents = [1, roam.send_agent(1), roam.send_agent(1)]
        stores = {name: Store(root / name / "vault", root / name / "tags", name) for name in (*_SPOKES, "hub")}
        vaults = {name: Vault(store.vault, name) for name, store in stores.items()}
        rows: list[tuple[int, str, str]] = []  # the conversation, the row, and what it says now
        held: dict[str, dict[str, int]] = {name: {} for name in stores}  # each text a store has, and whose it is
        erased: set[str] = set()

        def capture(device: str) -> None:
            capture_source(vaults[device], pi_roam.HARNESS, roam.path, target=200, force=True)
            held[device] |= {text: agent for agent, _, text in rows}

        def exchange(device: str) -> None:
            push(stores[device], stores["hub"])
            pull(stores[device], stores["hub"])
            both = held[device] | held["hub"]
            held[device], held["hub"] = dict(both), dict(both)
            for name in (device, "hub"):
                spread_erasures(vaults[name])

        for number, (step, *args) in enumerate([*steps, *(("capture", device) for device in _SPOKES)]):
            text = f"ROAM_{number:03d}."
            if step == "say":
                rows.append((agents[args[0]], roam.ask(agents[args[0]], text), text))
            elif step == "change" and rows:
                agent, name, _ = rows.pop(args[0] % len(rows))
                rows.append((agent, roam.ask(agent, text, int(name.partition("/")[2])), text))
            elif step == "capture":
                capture(args[0])
            elif step == "exchange":
                exchange(args[0])
            elif step == "erase":
                agent, vault = agents[args[1]], vaults[args[0]]
                ref = f"session:pi_roam/roam{'' if agent == 1 else f'.{agent}'}"
                for at in [at for at in vault.sources() if at.source == "pi_roam/roam"][:1]:
                    erase_sources(vault, [at], refs={ref}, reason="journals")
                gone = {text for text, whose in held[args[0]].items() if whose == agent}
                assert not any(text.encode() in _chunks(stores[args[0]].vault) for text in gone)
                erased |= gone
        for device in _SPOKES * 3:
            exchange(device)

        for name, store in stores.items():
            chunks = _chunks(store.vault)
            assert {text for text in held["hub"] if text.encode() in chunks} == held["hub"].keys() - erased
            for device in _SPOKES:
                env = reconstruct_bundle(vaults[name], pi_roam.HARNESS, Address(device, "pi_roam/roam"))
                shown = repr(assemble(env.bundle).conversations)
                assert {text for _, _, text in rows if text in shown} == {text for _, _, text in rows} - erased
