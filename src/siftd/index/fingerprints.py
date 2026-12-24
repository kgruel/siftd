"""Shell helpers for build stamps, vault fingerprints, lazy vault source decoding, and accounts that cannot be read."""

from __future__ import annotations

import contextlib
import errno
import os
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import harnesslog
from ftsvec import Embedder, VectorStore
from harnesslog import DecodeError, Harness, SessionKey
from harnesslog.decoders import HARNESSES
from rawcask import Address, Generation, Vault, VaultError

from siftd.annotations import AnnotationLogError
from siftd.capture import vault as cap_vault
from siftd.capture.vault import IMPORTS, Format
from siftd.config import device_name as default_device_name
from siftd.ids import imported_ref, parse_session_ref
from siftd.index import schema as idx_schema
from siftd.index.changes import (
    OldNames,
    beside_a_log,
    erased_refs_for,
    is_byte_whole_erased,
    is_whole_erased,
    join_old_names,
    source_key,
)
from siftd.index.folds import FoldedSession, fold_conversation
from siftd.index.ledger import ledger_entries
from siftd.index.stamp import (
    FOLD_VERSION,
    build_stamp,
    legacy_watermark_digest,
    pricing_digest,
    source_fingerprint,
)
from siftd.legacy.rows import RowsError, read_rows
from siftd.pricing import PriceEntry, PricingTable

if TYPE_CHECKING:
    from siftd.capture.vault import DecodedEnvelope
    from siftd.legacy.reader import LegacySession, LegacyWatermark

#: Every format a vault keeps sessions in: the harnesses' logs, then what ``siftd db import`` took from ``siftd.db``.
FORMATS: tuple[Format, ...] = (*HARNESSES, *IMPORTS)


#: What the readers of a store raise over a file that is not what was written there. JSON of another shape than its
#: reader takes for granted (a facts.json that is a list, a log whose ``cwd`` is a number) is an error of its type.
_DAMAGE = (
    VaultError,
    DecodeError,
    OSError,
    ValueError,
    TypeError,
    AttributeError,
    LookupError,
    RecursionError,
)
#: When this machine has run out of something, no account is at fault.
_RAN_OUT = frozenset({errno.EMFILE, errno.ENFILE, errno.ENOMEM, errno.ENOSPC, errno.EDQUOT})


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
        if account is None or (isinstance(exc, OSError) and exc.errno in _RAN_OUT):
            raise
        raise UnreadableAccount(account, _what_is_damaged(exc, where)) from exc


def _what_is_damaged(exc: BaseException, where: object) -> str:
    """One line for a person. The readers' own messages quote what they could not read, so they are not passed on."""
    if isinstance(exc, AnnotationLogError):
        return f"{exc.where} is no record of a tag"
    if isinstance(exc, RowsError):
        return str(exc)
    if isinstance(exc, OSError):
        return f"{exc.filename or where}: {exc.strerror or type(exc).__name__}"
    if not isinstance(exc, VaultError):
        return f"{where} is damaged ({type(exc).__name__})"
    # rawcask names the manifest or erasure log before it quotes it.
    named = re.search(rf"{re.escape(str(where))}/.*?\.jsonl", str(exc))
    return f"{named[0] if named else where} is damaged ({exc.code})"


VaultScan = tuple[Vault | None, dict[str, tuple[Format, Address, Generation]], dict[str, str]]


@dataclass(frozen=True, slots=True)
class DecodedVaultSource:
    """Result of reconstructing and checking one primary vault source."""

    status: Literal["live", "erased", "skip"]
    erased_refs: tuple[str, ...]
    generation: Generation | None
    sessions: Iterator[FoldedSession]
    ledger: tuple[Mapping[str, Any], ...] = ()  # its rows of source_ledger
    #: What ``siftd.db`` called the conversation whose rows it holds.
    old_names: tuple[OldNames, ...] = ()

    def refs_of(self, sessions: Iterable[FoldedSession]) -> tuple[str, ...]:
        """The conversations it says anything of: ``sessions``, which are its own, and those it only has names for."""
        return tuple(dict.fromkeys([*(f.canonical_ref for f in sessions), *(said.ref for said in self.old_names)]))


def vault_device_name() -> str:
    """Normalize the local device name for rawcask vault reads."""
    return re.sub(r"[^a-z0-9-]+", "-", default_device_name().lower()).strip("-") or "local"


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
    build_atlas: bool,
) -> str:
    """Gather global build inputs from the environment and compute the pure build stamp."""
    vectors_cfg: list[Any] | None = None
    if vectors_dir is not None and embedder is not None:
        store = VectorStore(vectors_dir, embedder)
        vectors_cfg = [store.identity, store.space, str(vectors_dir.resolve()), bool(build_atlas)]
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


def collect_side_sources(vault: Vault) -> dict[tuple[str, str], list[Address]]:
    """Group vault side-input sources by their ``(device, primary_source)`` parent."""
    by_parent: dict[tuple[str, str], list[Address]] = {}
    for at in vault.sources():
        cls = cap_vault.classify_vault_source(at.source)
        if cls is not None and cls.kind == "side":
            by_parent.setdefault((at.device, cls.parent_source), []).append(at)
    return by_parent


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


def compute_source_fingerprint(
    vault: Vault, addr: Address, primary_gen: Generation, side_addrs: Sequence[Address]
) -> str | None:
    """Read side/facts input keys from ``vault`` and compute the pure source fingerprint."""
    try:
        facts_gen: Generation | None = vault.generation(Address(addr.device, f"{addr.source}/facts.json"))
    except VaultError as exc:
        if exc.code == "source-unknown":
            facts_gen = None
        else:
            return None
    side_gens: list[Generation] = []
    for sat in side_addrs:
        try:
            side_gens.append(vault.generation(sat))
        except VaultError as exc:
            if exc.code != "source-unknown":
                return None
    return _fingerprint_from_generations(primary_gen, facts_gen, side_gens)


def _raise_unless_absent(exc: OSError) -> None:
    if not isinstance(exc, FileNotFoundError):
        raise exc


def scan_account(account: str, vault_dir: Path | None, annotations_dir: Path | None) -> VaultScan:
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
        return scan_vault_fingerprints(vault_dir)


def scan_vault_fingerprints(vault_dir: Path | None) -> VaultScan:
    """Scan every primary vault source once and return ``(vault, sources_by_key, fingerprints_by_key)``."""
    if vault_dir is None or not (vault_dir / "vault.json").is_file():
        return None, {}, {}
    vault = Vault(vault_dir, vault_device_name())
    scanned_sources = cap_vault.scan_vault_sources(vault, harnesses=FORMATS)
    current_sources: dict[str, tuple[Format, Address, Generation]] = {}
    current_fps: dict[str, str] = {}
    for item in scanned_sources:
        gen = item.generation
        fp = _fingerprint_from_generations(
            gen,
            item.facts_generation,
            [sgen for _, sgen in item.side_generations],
        )
        key = source_key(item.address.device, item.address.source)
        current_sources[key] = (item.harness, item.address, gen)
        current_fps[key] = fp
    return vault, current_sources, current_fps


def fold_conversations(
    env: DecodedEnvelope, harness: Harness, addr: Address, pricing: PricingTable, asm: Any, *, account: str | None
) -> Iterator[FoldedSession]:
    """Lazily fold assembled conversations from one decoded vault envelope."""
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
            cache_key=ckey,
            git_remote=env.host_facts.git_remote,
            fallback_branch=env.host_facts.branch,
            erased_lines=len(env.erased_lines),
            account=account,
        )
        yield _storable(folded)
        del folded  # before the next is folded, as the caller does


def _storable(folded: FoldedSession) -> FoldedSession:
    """``folded``, if a table can hold it. None can hold half a surrogate pair: for an account's that fails here, where
    it is known whose it is."""
    if folded.catalog["owner"] is not None:
        for text in (part.text for part in (*folded.search_units, *folded.search_chunks)):
            text.encode()
    return folded


def fold_old_conversation(
    old: LegacySession, pricing: PricingTable, *, ref: str, kind: str, at: tuple[str | None, str], account: str | None
) -> FoldedSession:
    """Fold a conversation of ``siftd.db``, whether it was read there or from its rows in a vault: the two come out
    alike but for where they are from, ``kind`` and ``at``."""
    harness, sid = parse_session_ref(ref)
    return _storable(
        fold_conversation(
            old.conversation,
            harness=harness,
            harness_source=old.harness_source,
            pricing=pricing,
            path_key=SessionKey(harness, sid),
            source_kind=kind,
            source_device=at[0],
            source_ref=at[1],
            git_remote=old.git_remote,
            event_legacy_ids=old.event_legacy_ids,
            account=account,
        )
    )


def _decode_imported(
    vault: Vault, addr: Address, pricing: PricingTable, *, generation: Generation, account: str | None
) -> DecodedVaultSource:
    """Read the rows of one conversation of ``siftd.db`` that ``siftd db import`` put in the vault. It is the one that
    the source is named after, as a log is the session its path names."""
    if is_byte_whole_erased(generation.through_byte, generation.erased):
        kind, _, _ = addr.source.partition("/")
        return DecodedVaultSource("erased", erased_refs_for(kind, addr.source), generation, iter(()))
    if (ref := imported_ref(addr.source)) is None:
        raise RowsError(f"{addr} is not named as what siftd db import keeps is")
    try:
        found = read_rows(vault.read(generation.address))
    except VaultError:
        return DecodedVaultSource("skip", (), None, iter(()))
    except RowsError as exc:
        raise RowsError(f"{addr}: {exc}") from exc
    said = [OldNames(ref, (old.legacy_id,), old.derived_tags) for old in found]
    sessions = (
        fold_old_conversation(old, pricing, ref=ref, kind="imported", at=(addr.device, addr.source), account=account)
        for old in found
    )
    return DecodedVaultSource(
        "live",
        (),
        generation,
        sessions if not beside_a_log(addr.source) else iter(()),
        old_names=tuple(join_old_names(said).values()),
    )


def _ledger_rows(
    env: DecodedEnvelope, harness: Harness, addr: Address, asm: harnesslog.Assembly, *, account: str | None
) -> tuple[Mapping[str, Any], ...]:
    entries = ledger_entries(asm.ledger, lambda: harnesslog.records(env.bundle), whole=not env.erased_lines)
    log = {
        "owner": account,
        "device": addr.device,
        "source": addr.source,
        "generation": env.generation.address.generation,
        "harness": harness.name,
    }
    return tuple({**log, **asdict(entry)} for entry in entries)


def decode_vault_source(
    vault: Vault,
    harness: Format,
    addr: Address,
    pricing: PricingTable,
    *,
    generation: Generation | None = None,
    account: str | None = None,
) -> DecodedVaultSource:
    """Reconstruct one primary source of ``account``'s vault, classify erasure, and return a lazy session iterator."""
    if not isinstance(harness, Harness):
        return _decode_imported(vault, addr, pricing, generation=generation or vault.generation(addr), account=account)
    try:
        env = (
            cap_vault.reconstruct_bundle(vault, harness, addr, tail=False, generation=generation)
            if generation is not None
            else cap_vault.reconstruct_bundle(vault, harness, addr, tail=False)
        )
    except VaultError as exc:
        if exc.code == "erased":
            return DecodedVaultSource("erased", erased_refs_for(harness.name, addr.source), None, iter(()))
        return DecodedVaultSource("skip", (), None, iter(()))
    if is_byte_whole_erased(env.generation.through_byte, env.generation.erased):
        path_key = harness.key(env.bundle.path)
        key_sid = path_key.sid if path_key is not None else None
        return DecodedVaultSource(
            "erased", erased_refs_for(harness.name, addr.source, key_sid), env.generation, iter(())
        )
    asm = harnesslog.assemble(env.bundle)
    if is_whole_erased(
        env.generation.through_byte,
        env.generation.erased,
        env.erased_lines,
        bool(asm.conversations),
    ):
        key_sid = asm.key.sid if asm.key is not None else None
        return DecodedVaultSource(
            "erased", erased_refs_for(harness.name, addr.source, key_sid), env.generation, iter(())
        )
    return DecodedVaultSource(
        "live",
        (),
        env.generation,
        fold_conversations(env, harness, addr, pricing, asm, account=account),
        _ledger_rows(env, harness, addr, asm, account=account),
    )
