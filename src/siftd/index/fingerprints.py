"""Shell helpers for build stamps, vault fingerprints, lazy vault source decoding, and what of a store cannot be read:
an account, whole, or one log of it."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from functools import partial
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any, Literal, NamedTuple
from urllib.parse import quote, unquote

import harnesslog
from ftsvec import Embedder, VectorStore
from harnesslog import Harness, SessionKey
from harnesslog.decoders import HARNESSES
from rawcask import Address, Generation, Reader, VaultError, normalize_device
from rawcask.address import disk_name

from siftd.annotations import AnnotationLogError
from siftd.capture import vault as cap_vault
from siftd.capture.exchange import BESIDES, UNPACKS_TO
from siftd.capture.journal import journaled
from siftd.capture.vault import (
    IMPORTS,
    RAN_OUT,
    Cut,
    Format,
    UnknownFormat,
    conversation_named,
    keeps_several,
    kept_of,
    name_of,
)
from siftd.ids import OLD_NAMES, imported_ref, parse_session_ref, session_with_agents
from siftd.index import schema as idx_schema
from siftd.index.changes import (
    ErasureExpansion,
    OldNames,
    SourceEntry,
    beside_a_log,
    encode_source_entry,
    encode_unread_entry,
    erased_refs_for,
    is_byte_whole_erased,
    is_whole_erased,
    join_old_names,
    say_too_much,
    source_key,
    split_source_key,
)
from siftd.index.folds import FoldedSession, fold_conversation
from siftd.index.ledger import UNREAD, ledger_entries
from siftd.index.stamp import (
    FOLD_VERSION,
    build_stamp,
    legacy_watermark_digest,
    pricing_digest,
    source_fingerprint,
)
from siftd.legacy.rows import RowsError, read_rows
from siftd.paths import is_there
from siftd.pricing import PriceEntry, PricingTable

if TYPE_CHECKING:
    from siftd.capture.vault import DecodedEnvelope
    from siftd.legacy.reader import LegacySession, LegacyWatermark

#: Every format a vault keeps sessions in: the harnesses' logs, then what ``siftd db import`` took from ``siftd.db``.
FORMATS: tuple[Format, ...] = (*HARNESSES, *IMPORTS)


#: What the readers of a store raise over a file that is not what was written there. JSON of another shape than its
#: reader takes for granted is an error of its type.
_DAMAGE = (
    VaultError,
    OSError,
    ValueError,
    TypeError,
    AttributeError,
    LookupError,
    RecursionError,
)


class UnreadableAccount(ValueError):
    """An account whose files cannot be read whole. ``why`` names what is damaged, and says nothing of what is in it."""

    def __init__(self, account: str, why: str) -> None:
        super().__init__(f"what is kept of {account!r} cannot be read: {why}")
        self.account, self.why = account, why


@contextlib.contextmanager
def reading(account: str | None, where: object) -> Iterator[None]:
    """What reading ``account``'s files at ``where`` raises is an :class:`UnreadableAccount`, so that it stops nobody
    else's. This machine's own store has nobody beside it: what its readers raise stays as it is."""
    try:
        yield
    except UnreadableAccount:
        raise
    except _DAMAGE as exc:
        if account is None or (isinstance(exc, OSError) and exc.errno in RAN_OUT):
            raise
        raise UnreadableAccount(account, _what_is_damaged(exc, where)) from exc


def _what_is_damaged(exc: BaseException, where: object) -> str:
    """One line for a person. The readers' own messages quote what they could not read, so they are not passed on."""
    if isinstance(exc, AnnotationLogError):
        return f"{exc.where} is no record of a tag"
    if isinstance(exc, OSError):
        return f"{exc.filename or where}: {exc.strerror or type(exc).__name__}"
    if not isinstance(exc, VaultError):
        return f"{where} is damaged ({type(exc).__name__})"
    # rawcask names the manifest or erasure log before it quotes it.
    named = re.search(rf"{re.escape(str(where))}/.*?\.jsonl", str(exc))
    return f"{named[0] if named else where} is damaged ({exc.code})"


Again = Literal["changed", "always", "daily"]


@dataclass(frozen=True, slots=True)
class Unread:
    """That a log is left out of the index, and only that log: ``kind`` is a name for what became of the reading, and
    tells nothing of what is in the log.

    ``again`` is when it is tried once more. What a log says does not change by itself, so mostly when the log or what
    reads it has ("changed"). When it is the files of the log that are at fault, at every run ("always"): nothing else
    shows that they were mended. A reader that was stopped may have been stopped for another's sake, on a machine that
    was short of memory or busy, but to try the log costs as much each time: once a day ("daily"). A rebuild tries all.
    """

    kind: str
    again: Again = "changed"


def unread_because(exc: BaseException) -> Unread:
    """What an exception met in a log's files, or in what they say, makes of the log."""
    return Unread(name_of(exc), "always" if isinstance(exc, (VaultError, OSError)) else "changed")


_CUT = ":cut:"  # in the fingerprint of a log that something was erased from
_OF = ":of:"  # and after it, for a log of several conversations, of which it was by its erasures
_RECEIVED = ":received:"  # and in that of one that is, before the name of the server


@dataclass(frozen=True, slots=True)
class Log:
    """A primary source as the scan of its vault found it, with why nothing can be read of it, if that shows already."""

    vault_dir: Path
    harness: Format | UnknownFormat
    address: Address
    generation: Generation | None
    unread: Unread | None = None
    beside: tuple[Address, ...] = ()  # the sources of what stood beside it
    cut: bool = False  # whether something was erased from it, or from any of these
    cut_of: frozenset[str] = frozenset()  # the conversations that its erasures name
    received: str | None = None  # the server it came from, if that is sent some projects only


class VaultScan(NamedTuple):
    """What a vault holds, by source key, in the order it is read in."""

    logs: dict[str, Log]
    fingerprints: dict[str, str]

    def untold(self) -> set[str]:
        """The sources whose own files do not say so much as whether they are erased."""
        return {key for key, log in self.logs.items() if log.generation is None}

    def went_on(self) -> set[str]:
        """The logs that were erased altogether, and went on."""
        return {key for key, log in self.logs.items() if log.generation and cap_vault.begins_erased(log.generation)}

    def cut_of(self) -> set[str]:
        """The conversations that something was erased from in a log of several."""
        return {ref for log in self.logs.values() for ref in log.cut_of}


@dataclass(frozen=True, slots=True)
class DecodedVaultSource:
    """What one primary source comes to. One that cannot be read is "unread"; or "erased", when something was erased
    from it: another copy of the conversation may still say that, and nobody can tell."""

    status: Literal["live", "erased", "unread"]
    erased_refs: tuple[str, ...]
    sessions: Iterable[FoldedSession]
    ledger: tuple[Mapping[str, Any], ...] = ()  # its rows of source_ledger
    #: What ``siftd.db`` called the conversation whose rows it holds.
    old_names: tuple[OldNames, ...] = ()
    unread: Unread | None = None

    def refs_of(self, sessions: Iterable[FoldedSession]) -> tuple[str, ...]:
        """The conversations it says anything of: ``sessions``, which are its own, and those it only has names for."""
        return tuple(dict.fromkeys([*(f.canonical_ref for f in sessions), *(said.ref for said in self.old_names)]))

    def entry(self, source: str, fingerprint: str, refs: Iterable[str], *, today: str) -> str | list[Any]:
        """What ``inc_state`` keeps of it: with ``refs``, the conversations it gave."""
        erased = self.status == "erased"
        if self.unread is not None:
            return encode_unread_entry(fingerprint, self.unread.again, today, self.erased_refs, erased=erased)
        return encode_source_entry(source, fingerprint, self.erased_refs if erased else [*refs], erased=erased)


def unread_source(log: Log, unread: Unread, *, account: str | None) -> DecodedVaultSource:
    """A source of which the index has nothing but that it was left out. If something was erased from it, nothing else
    stands in for it either, as if all of it were erased: not a copy, nor what ``siftd.db`` had of the conversation."""
    row = {
        **_ledger_columns(log, account),
        "disposition": UNREAD,
        "reason": unread.kind,
        "records": 0,
        "first_at": None,
        "line": None,
    }
    status, refs = ("erased", _refs_by_name(log)) if log.cut else ("unread", ())
    return DecodedVaultSource(status, refs, (), (row,), unread=unread)


def harness_versions() -> dict[str, Any]:
    """What decides how the installed harnesslog reads a log, as a build stamp has it: two releases that agree in it
    read every log alike, and leave the same out."""
    return {"ir": harnesslog.IR_VERSION, "harnesses": {h.name: h.version for h in HARNESSES}}


def legacy_digest(watermark: LegacyWatermark | None) -> str | None:
    """What a build stamp says of ``siftd.db``, None where there is none."""
    if watermark is None:
        return None
    return legacy_watermark_digest(
        status=watermark.status,
        schema_version=watermark.schema_version,
        user_version=watermark.user_version,
        has_sequence=watermark.has_sequence,
        tables=watermark.tables,
        table_hashes=watermark.table_hashes,
        table_spans=watermark.table_spans,
    )


def compute_build_stamp(
    *,
    pricing_entries: Sequence[PriceEntry],
    legacy_watermark: LegacyWatermark | None,
    vault_dir: Path | None,
    accounts_dir: Path | None,
    vectors_dir: Path | None,
    embedder: Embedder | None,
) -> str:
    """Gather global build inputs from the environment and compute the pure build stamp."""
    vectors_cfg: list[Any] | None = None
    if vectors_dir is not None and embedder is not None:
        store = VectorStore(vectors_dir, embedder)
        vectors_cfg = [store.identity, store.space, str(vectors_dir.resolve())]  # not the atlas: it is added in place
    return build_stamp(
        schema_version=idx_schema.INDEX_SCHEMA_VERSION,
        fold_version=FOLD_VERSION,
        pricing_sha=pricing_digest(pricing_entries),
        ir_version=harnesslog.IR_VERSION,
        harness_versions=harness_versions()["harnesses"],
        legacy_digest=legacy_digest(legacy_watermark),
        vault_key=str(vault_dir.resolve()) if vault_dir is not None else None,
        accounts_key=str(accounts_dir.resolve()) if accounts_dir is not None else None,
        vectors_cfg=vectors_cfg,
    )


def _fingerprint_from_generations(
    primary_gen: Generation,
    facts_gen: Generation | None,
    side_gens: Sequence[Generation],
) -> str:
    return source_fingerprint(
        primary_input_key=primary_gen.input_key,
        primary_path=primary_gen.path,
        primary_terminated=primary_gen.terminated,
        primary_generation=primary_gen.address.generation,
        facts_input_key=facts_gen.input_key if facts_gen is not None else None,
        side_input_keys=[(sgen.address.source, sgen.input_key) for sgen in side_gens],
    )


def _raise_unless_absent(exc: OSError) -> None:
    if not isinstance(exc, FileNotFoundError):
        raise exc


def scan_account(account: str, vault_dir: Path | None, annotations_dir: Path | None, *, device: str) -> VaultScan:
    """:func:`scan_vault_fingerprints` of an account's vault. A folder that may not be opened looks to the readers
    like one that is not there, so each is opened first."""
    for top in (vault_dir, annotations_dir):
        if top is None:
            continue
        with reading(account, top):
            for at, folders, _files in os.walk(top, onerror=_raise_unless_absent):
                if at == str(vault_dir) and "chunks" in folders:
                    folders.remove("chunks")  # Each is opened by its name, which fails where it may not be.
    with reading(account, vault_dir):
        return scan_vault_fingerprints(vault_dir, device=device)


def scan_vault_fingerprints(vault_dir: Path | None, *, device: str) -> VaultScan:
    """Look over every primary source of a vault once. One whose files are damaged is among them, and says so; and so
    are those that are too many (:func:`siftd.index.changes.say_too_much`). ``device`` is this machine's name."""
    if vault_dir is None or not is_there(vault_dir / "vault.json"):
        return VaultScan({}, {})
    vault, device = Reader(vault_dir), normalize_device(device)
    erased_from = cap_vault.cut_sources(vault)
    logs: dict[str, Log] = {}
    fingerprints: dict[str, str] = {}
    noted = {source_key(*at): server for at, server in cap_vault.received_logs(vault_dir).items()}
    said: dict[str, Mapping[str, int]] = {}
    for item in cap_vault.scan_vault_sources(vault, harnesses=FORMATS, also_unknown=True):
        key = source_key(item.address.device, item.address.source)
        if item.damage is not None or item.generation is None:
            # Every scan meets it again, so it is told from the log once mended, erased, or damaged in another way.
            damage = unread_because(item.damage or ValueError()).kind
            logs[key] = Log(vault_dir, item.harness, item.address, item.generation, Unread(damage), cut=item.cut)
            fingerprints[key] = f"!{damage}:{item.generation.input_key if item.generation is not None else ''}"
            continue
        unknown = Unread("unknown-harness") if isinstance(item.harness, UnknownFormat) else None
        beside = tuple(Address(at.device, at.source) for at in (side.address for _, side in item.side_generations))
        logs[key] = Log(
            vault_dir, item.harness, item.address, item.generation, unknown, beside, item.cut, received=noted.get(key)
        )
        fingerprints[key] = _fingerprint_from_generations(
            item.generation, item.facts_generation, [side for _, side in item.side_generations]
        )
        if unknown is None and erased_source(logs[key]) is None:
            said[key] = item.said
    for at in erased_from:
        # rawcask passes over a folder that it cannot list, and what was erased would be shown as another copy has it.
        manifest = vault_dir / "devices" / at[0] / "sources" / f"{disk_name(at[1])}.jsonl"
        if source_key(*at) not in logs and is_there(manifest):
            raise OSError(errno.EIO, "It was passed over, as its folder could not be listed", str(manifest))
    (vault_dir / "vault.json").stat()  # A vault that went away meanwhile is not one with fewer logs.
    for key, log in [(key, log) for key, log in logs.items() if log.cut]:
        # An older generation may be what was erased from, which the current one does not show. Nor does it show what
        # stands in for a chunk with something erased in it, which is another once the chunk itself comes in. Either may
        # be the text of another place too, so it counts how often each is read.
        read_from = hashlib.sha256(repr(sorted(said.get(key, {}).items())).encode()).hexdigest()
        fingerprints[key] = f"{fingerprints[key]}{_CUT}{read_from[:16]}"
        if keeps_several(log.address.source):
            refs, untold = erased_from[log.address.device, log.address.source]
            fingerprints[key] += f"{_OF}{quote(json.dumps([sorted(refs), untold]))}"
            logs[key] = replace(log, cut_of=refs)
    fingerprints |= {
        key: f"{fingerprints[key]}{_RECEIVED}{log.received}" for key, log in logs.items() if log.received is not None
    }
    for key in say_too_much(
        said,
        lambda key: (key in noted, _session_by_path(logs[key]) or key),  # no such server's copy counts with another one
        ours={key for key in said if split_source_key(key)[0] == device and key not in noted},
        kept=partial(kept_of, vault),
        times=UNPACKS_TO,
        besides=BESIDES,
    ):
        logs[key], fingerprints[key] = replace(logs[key], unread=Unread("repeats")), f"!repeats:{fingerprints[key]}"
    if any(log.generation and log.generation.chunks and erased_source(log) is None for log in logs.values()):
        require_vault(vault_dir)
    return VaultScan(logs, fingerprints)


def lacking_a_part(vault_dir: Path | None, has: Callable[[Reader, str], object] = kept_of) -> Iterator[Address]:
    """The logs that the next index will be without, as a part of them is not in the vault any more. An ingest does not
    meet that: what the vault has noted of the log is as it was, so it is not read again, and what the index has of it
    stays. A backup looks at every part of every generation (:func:`siftd.capture.vault.parts_read`).
    What the vault ``has`` of a chunk it goes by the size of its file, which says nothing of what is in it."""
    if vault_dir is None or not (vault_dir / "vault.json").is_file():
        return
    vault = Reader(vault_dir)
    for item in cap_vault.scan_vault_sources(vault, harnesses=FORMATS, also_unknown=True):
        gens = [item.generation, item.facts_generation, *(gen for _, gen in item.side_generations)]
        parts = (sha for gen in gens if gen is not None for sha in cap_vault.parts_of(vault, gen))
        with contextlib.suppress(VaultError, OSError):  # what is damaged is met again by who reads the log
            if item.generation is not None and any(sha is None or has(vault, sha) is None for sha in parts):
                yield item.generation.address


def was_received(fingerprint: str) -> bool:
    """Whether the log with this fingerprint was from a server that is sent some projects only."""
    return _RECEIVED in fingerprint


def cut_of(fingerprint: str) -> Cut:
    """What the erasures of a log that :func:`keeps_several` say, by its ``fingerprint``; 0.18.0rc1 left it out."""
    _, says, cut = fingerprint.partition(_OF)
    refs, untold = json.loads(unquote(cut.partition(":")[0])) if says else ((), _CUT in fingerprint)
    return Cut(frozenset(refs), untold)


@dataclass(frozen=True, slots=True)
class ErasedFrom:
    """The conversations that a vault says something was erased from. It has any that may be one: where something was
    erased from a file that keeps several, and nothing says from which, it may have been any that is, or was, in it."""

    sure: frozenset[str] = frozenset()
    files: frozenset[str] = frozenset()  # the sources of such files
    seen: frozenset[str] = frozenset()  # and the conversations that the index has seen in them

    def __contains__(self, ref: object) -> bool:
        return ref in self.sure or any(_may_be_in(str(ref), file) for file in self.files)


def _may_be_in(ref: str, file: str) -> bool:
    """Whether a file that keeps several conversations may have had this one: a journal of Pi Roam says of which session
    it is. Under what path siftd 0.17 knew a file of Aider's or OpenCode's nobody can tell, so any of theirs may."""
    of_harness = ref.startswith(f"session:{file.partition('/')[0]}/")
    return of_harness and session_with_agents(ref) in (None, conversation_named(file))


def cut_in(entries: Mapping[str, SourceEntry]) -> ErasedFrom:
    """The conversations of logs that something was erased from, by the erasures where a file keeps several. What any
    other is called is among them: it is known by that also before it is read."""
    sure, files, seen = set[str](), set[str](), set[str]()
    for source, entry in ((split_source_key(key)[1], entry) for key, entry in entries.items()):
        if _CUT not in entry.fingerprint and not entry.erased:
            continue
        if not keeps_several(source):
            sure.update(entry.refs, (conversation_named(source),))
            continue
        cut = cut_of(entry.fingerprint)
        sure.update(cut.refs, () if journaled(source) else (conversation_named(source),))
        if cut.untold or not entry.fingerprint:
            files.add(source)
            seen.update(entry.refs)
    return ErasedFrom(frozenset(sure), frozenset(files), frozenset(seen))


def something_erased(entries: ErasureExpansion) -> ErasedFrom:
    """The conversations that something was erased from: all of one, lines of a log of it, or what siftd.db had of it
    and was imported beside that."""
    cut = cut_in(with_text(entries.decoded))
    return replace(cut, sure=cut.sure | entries.erased_refs)


def with_text[Entry](by_source: Mapping[str, Entry]) -> dict[str, Entry]:
    """Of these sources, by key, all but those that only say what siftd.db called a conversation."""
    return {key: one for key, one in by_source.items() if not split_source_key(key)[1].startswith(f"{OLD_NAMES}/")}


def _session_by_path(log: Log) -> SessionKey | None:
    """The session that a log is by its path, whatever is in it. The path of a file with many of them says nothing."""
    path = log.generation.path if log.generation is not None else None
    if path is None or not isinstance(log.harness, Harness) or not log.harness.lines or log.harness.journal:
        return None
    return log.harness.key(PurePath(path))


def require_vault(vault_dir: Path) -> None:
    """Raise when a vault that has logs has nothing to read any of them from: then no single one is damaged."""
    for part, code in ((vault_dir / "vault.json", "vault-missing"), (vault_dir / "chunks", "chunk-missing")):
        if not part.exists():
            raise VaultError(code, str(part))


def fold_conversations(
    env: DecodedEnvelope, harness: Harness, log: Log, pricing: PricingTable, asm: Any, *, account: str | None
) -> Iterator[FoldedSession]:
    """Lazily fold assembled conversations from one decoded vault envelope."""
    addr = log.address
    ckey: str | None = None
    with contextlib.suppress(harnesslog.NotCacheable):
        ckey = harnesslog.cache_key(env.bundle)
    use_key = asm.key if len(asm.conversations) == 1 else None
    for conv in asm.conversations:
        folded = fold_conversation(
            conv,
            harness=harness.name,
            harness_source=harness.info.source,
            pricing=pricing,
            path_key=use_key,
            source_kind="vault",
            source_device=addr.device,
            source_ref=addr.source,
            received=log.received,
            cache_key=ckey,
            git_remote=env.host_facts.git_remote,
            fallback_branch=env.host_facts.branch,
            repository=env.host_facts.repository,
            erased_lines=len(env.erased_lines),
            account=account,
        )
        yield folded
        del folded  # before the next is folded, as the caller does


def fold_old_conversation(
    old: LegacySession,
    pricing: PricingTable,
    *,
    ref: str,
    kind: str,
    at: tuple[str | None, str],
    account: str | None,
    received: str | None = None,
) -> FoldedSession:
    """Fold a conversation of ``siftd.db``, whether it was read there or from its rows in a vault: the two come out
    alike but for where they are from, ``kind`` and ``at``."""
    harness, sid = parse_session_ref(ref)
    return fold_conversation(
        old.conversation,
        harness=harness,
        harness_source=old.harness_source,
        pricing=pricing,
        path_key=SessionKey(harness, sid),
        source_kind=kind,
        source_device=at[0],
        source_ref=at[1],
        received=received,
        git_remote=old.git_remote,
        event_legacy_ids=old.event_legacy_ids,
        account=account,
    )


def erased_source(log: Log) -> DecodedVaultSource | None:
    """A source that is erased altogether, which its files say without being read; None for any other."""
    gen = log.generation
    if gen is None or not is_byte_whole_erased(gen.through_byte, gen.erased):
        return None
    return DecodedVaultSource("erased", _refs_by_name(log), ())


def _refs_by_name(log: Log) -> tuple[str, ...]:
    """The conversations that a source is of by what it is called, for nothing in it is read, and by its erasures."""
    path = log.generation.path if log.generation is not None else None
    key = log.harness.key(PurePath(path)) if isinstance(log.harness, Harness) and path is not None else None
    called = erased_refs_for(log.harness.name, log.address.source, key.sid if key is not None else None)
    return tuple(sorted({*called, *log.cut_of}))


def _decode_imported(vault: Reader, log: Log, pricing: PricingTable, *, account: str | None) -> DecodedVaultSource:
    """Read the rows of one conversation of ``siftd.db`` that ``siftd db import`` put in the vault. It is the one that
    the source is named after, as a log is the session its path names."""
    addr = log.address
    if (ref := imported_ref(addr.source)) is None:
        raise RowsError(f"{addr} is not named as what siftd db import keeps is")
    found = read_rows(vault.read(log.generation.address if log.generation is not None else addr))
    of_what = 1 if addr.source.partition("/")[0] == OLD_NAMES else 2
    said = [
        OldNames(
            ref,
            (old.legacy_id,),
            old.derived_tags,
            ((of_what, addr.device, remote),) if (remote := old.git_remote) else (),
            ((of_what, addr.device, branch),) if (branch := old.conversation.branch) else (),
            log.received is not None,
        )
        for old in found
    ]
    sessions = (
        fold_old_conversation(
            old,
            pricing,
            ref=ref,
            kind="imported",
            at=(addr.device, addr.source),
            account=account,
            received=log.received,
        )
        for old in found
    )
    return DecodedVaultSource(
        "live",
        (),
        sessions if not beside_a_log(addr.source) else (),
        old_names=tuple(
            replace(names, received=log.received is not None) for names in join_old_names(said, {ref}).values()
        ),
    )


def _ledger_columns(log: Log, account: str | None) -> dict[str, Any]:
    return {
        "owner": account,
        "device": log.address.device,
        "source": log.address.source,
        "generation": log.generation.address.generation if log.generation is not None else None,
        "harness": log.harness.name,
    }


def decode_vault_source(
    vault: Reader, log: Log, pricing: PricingTable, *, account: str | None = None
) -> DecodedVaultSource:
    """Read one primary source of ``account``'s vault: whatever its reader raises is said of that one log. Its sessions
    are folded one at a time, as they are asked for, so half of them may be there before another cannot be.

    It is for :mod:`siftd.index.reading` to call: a log can hold what no reader comes back from.
    """
    harness, addr = log.harness, log.address
    if isinstance(harness, UnknownFormat):
        raise TypeError(f"no reader for {harness.name}")
    if not isinstance(harness, Harness):
        return _decode_imported(vault, log, pricing, account=account)
    try:
        env = cap_vault.reconstruct_bundle(vault, harness, addr, generation=log.generation, beside=log.beside)
    except VaultError as exc:
        if exc.code != "erased":
            raise
        return DecodedVaultSource("erased", _refs_by_name(log), ())
    asm = harnesslog.assemble(env.bundle)
    if is_whole_erased(env.generation.through_byte, env.generation.erased, env.erased_lines, bool(asm.conversations)):
        return DecodedVaultSource("erased", _refs_by_name(log), ())
    entries = ledger_entries(asm.ledger, lambda: harnesslog.records(env.bundle), whole=not env.erased_lines)
    return DecodedVaultSource(
        "live",
        (),
        fold_conversations(env, harness, log, pricing, asm, account=account),
        tuple({**_ledger_columns(log, account), **asdict(entry)} for entry in entries),
    )
