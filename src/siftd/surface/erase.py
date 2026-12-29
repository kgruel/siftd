"""Erasing whole conversations: from the store of whoever's they are, for good, with who did it and why.

A conversation is erased with every copy of its log that the store holds. Where a harness keeps several in one file, a
log is erased whole or not at all, but for a journal (:mod:`siftd.capture.journal`), which can lose one of them. The
record stays, in the erasure log of the machine or server it was erased on: that is how the other machines hear of it,
and how a copy that arrives later is erased as well. What is said in the conversation after that is new, and is kept as
anything else is. What was said before and is in no vault yet is taken in first, where its log is on this machine: the
next capture would bring it in as a conversation of its own.
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from harnesslog import Harness, assemble, open_file
from harnesslog.tree import CONTAINMENT_KINDS
from rawcask import Address, Reader, Vault, VaultError, normalize_device

from siftd.capture.vault import (
    NotCaptured,
    capture_these,
    captured_from,
    classify_vault_source,
    encode_segment,
    erase_sources,
    names_and_reason,
    never_captured,
)
from siftd.ids import canonical_sid, imported_ref, parse_session_ref, session_id, session_ref
from siftd.index.query import Logged, logs_of_conversation, require_none_newer
from siftd.legacy.rows import still_in_old_database
from siftd.paths import account_dirs, local_tz
from siftd.surface.backup import in_backup
from siftd.surface.render import counted, on_one_line

_BY = re.compile(r'by ("(?:[^"\\]|\\.)*")(?:: (.*))?\Z', re.DOTALL)
_MAX_REASON = 500


class CannotErase(ValueError):
    """Why a conversation was left as it is, whole: ``kind`` for a program, the message for a person."""

    def __init__(self, kind: str, message: str, *, total: int | None = None) -> None:
        super().__init__(message)
        self.kind, self.total = kind, total

    def to_dict(self) -> dict[str, object]:
        return {"error": str(self), "kind": self.kind, **({"total": self.total} if self.total is not None else {})}


@dataclass(frozen=True)
class Erasure:
    """What erasing a conversation meets."""

    erasing: tuple[Logged, ...]
    agents: int  # how many it sent, and they sent, whether or not they are to be erased
    refused: CannotErase | None
    in_old_database: tuple[str, ...] = ()  # those of them whose text siftd.db still holds, which nothing changes
    not_read: tuple[str, ...] = ()  # why what their logs on this machine say by now is not all erased, each a line
    elsewhere: tuple[str, ...] = ()  # the other machines that have a log of one, and know alone what it says by now

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(one.id for one in self.erasing)

    @property
    def also_kept_by(self) -> tuple[str | None, ...]:
        """Whoever else has one of them, and keeps it: what is in another's account is theirs. None is the server's
        own store."""
        return tuple(sorted({who for one in self.erasing for who in one.kept_by}, key=lambda who: who or ""))


@dataclass(frozen=True)
class ErasedLog:
    """What the records of an erased conversation say: which log, of which devices, where it was erased, by whom if one
    says so, and why. What was imported of it from ``siftd.db`` goes by the name that its log would have."""

    devices: tuple[str, ...]
    source: str
    on: str
    by: str | None
    reason: str
    part: bool  # some of it is left: it lost single lines, or is a journal, which may hold other conversations


def plan_erasure(
    ref_or_id: str,
    *,
    index_path: Path,
    legacy_db: Path | None = None,
    agents: bool | None = None,
    only_of: str | None = None,
) -> Erasure:
    """What :func:`erase_conversation` would do, and whether it would. Nothing is changed.

    ``only_of`` is the account of a caller who may erase nobody else's: another's raises PermissionError. ``agents``
    left open is refused where there are any, since their logs hold what the conversation told them; where neither
    answer would help, it is refused for that.
    """
    family = tuple(logs_of_conversation(index_path, ref_or_id) or ())
    if not family:
        raise FileNotFoundError("conversation not found")
    if only_of is not None and family[0].owner != only_of:
        raise PermissionError("only its owner or an admin may erase a conversation")
    return _planned(family, legacy_db=legacy_db, agents=agents)


def _planned(family: tuple[Logged, ...], *, legacy_db: Path | None, agents: bool | None) -> Erasure:
    erasing, count = family if agents else family[:1], len(family) - 1
    refused = _why_not(erasing)
    if count and agents is None and not (refused and _why_not(family)):
        refused = CannotErase(
            "has_agents",
            f"it sent {counted(count, 'agent')}, whose logs hold what it told them: say whether they "
            "are to be erased too",
            total=count,
        )
    held = still_in_old_database(legacy_db, [old_id for one in erasing for old_id in one.old_ids])
    in_old = tuple(one.id for one in erasing if not held.isdisjoint(one.old_ids))
    return Erasure(erasing, count, refused, in_old)


def erase_conversation(
    ref_or_id: str,
    *,
    index_path: Path,
    vault_dir: Path,
    accounts_dir: Path | None,
    device: str,
    legacy_db: Path | None = None,
    agents: bool | None = None,
    by: str | None = None,
    reason: str = "",
    only_of: str | None = None,
    own_harnesses: Callable[[], Iterable[Harness]] = tuple,
) -> Erasure:
    """Erase a conversation, and with ``agents`` those of the agents it sent, all of them or none; and all that their
    logs say by now, as far as ``own_harnesses`` keep them on this machine (:func:`siftd.config.harnesses`).

    Raises what :func:`plan_erasure` raises, and :class:`CannotErase` where that refuses. The index is not touched: it
    follows at its next update. Where a newer siftd made it, no update of this one's would, so that is raised first.
    """
    require_none_newer(index_path)
    plan = plan_erasure(ref_or_id, index_path=index_path, legacy_db=legacy_db, agents=agents, only_of=only_of)
    if plan.refused:
        raise plan.refused
    owner = plan.erasing[0].owner
    if owner is not None and accounts_dir is None:
        raise ValueError(f"the index is over accounts, and the folder that keeps {owner!r}'s was not named")
    vault = Vault(
        account_dirs(accounts_dir, owner)[0] if owner and accounts_dir else vault_dir, normalize_device(device)
    )
    logs, not_read, failed = {log for one in plan.erasing for log in one.logs}, list[str](), list[NotCaptured]()
    if owner is None and not in_backup(vault_dir):  # which nothing is captured into
        try:
            there = own_harnesses()
        except ValueError as exc:  # config.toml says of them what it cannot
            there, not_read = (), [str(exc)]
        by_now, paths = _by_now(vault, there, plan.erasing, agents=agents is not False)
        plan = replace(_planned(by_now, legacy_db=legacy_db, agents=agents), agents=max(plan.agents, len(by_now) - 1))
        if plan.refused:
            raise plan.refused
        for harness, of_it in paths:
            taken = capture_these(vault, harness, of_it, failed=failed)
            logs |= {(vault.device, one.source) for one in taken}
        not_read += [f"{log.path} could not be read ({log.kind})" for log in failed]
    refs = {one.ref for one in plan.erasing}
    erase_sources(vault, [Address(at, source) for at, source in sorted(logs)], refs=refs, reason=_said(by, reason))
    elsewhere = sorted({device for device, _ in logs} - {vault.device})
    return replace(plan, not_read=tuple(not_read), elsewhere=tuple(elsewhere))


def _by_now(
    vault: Vault, harnesses: Iterable[Harness], family: Sequence[Logged], *, agents: bool
) -> tuple[tuple[Logged, ...], list[tuple[Harness, set[Path]]]]:
    """``family`` as its logs on this machine have it by now, and those logs. With ``agents``, it has also those that
    the index does not know yet, by the logs that nothing was captured of. And where a file holds several conversations
    and is erased whole, what else is in it by now is said of the first."""
    known, paths = {one.ref: one for one in family}, list[tuple[Harness, set[Path]]]()
    for harness in harnesses:
        sources = {s for one in family for at, s in one.logs if at == vault.device and s.startswith(f"{harness.name}/")}
        here = {path for source in sources if (path := captured_from(vault, source)) is not None}
        if not here:
            continue
        several = {path for path in here if harness.journal or harness.key(path) is None}
        looked_in = several | (set(never_captured(vault, harness)) if agents else set())
        held = [(path, ref, by) for path in looked_in for ref, by in _conversations_in(harness, path)]
        while agents and (sent := [one for one in held if one[2] in known and one[1] not in known]):
            for path, ref, _ in sent:
                known[ref] = Logged(session_id(ref), ref, None, (), frozenset(), False, (), frozenset())
                here.add(path)
        if harness.journal is None and (others := {ref for path, ref, _ in held if path in several} - known.keys()):
            known[family[0].ref] = replace(family[0], shares=family[0].shares | others)
        paths.append((harness, here))
    return tuple(known.values()), paths


def _conversations_in(harness: Harness, path: Path) -> Iterator[tuple[str, str | None]]:
    """The conversations in a log, each with the one that sent it, if it is an agent's. None of one that cannot be
    read: whoever captures it says so."""
    with contextlib.suppress(Exception):
        bundle = open_file(harness, path, tz=local_tz() if harness.local_time else None)
        for one in assemble(bundle).conversations:
            sent_by = next((link.parent for link in one.lineage if link.kind in CONTAINMENT_KINDS), None)
            ref = session_ref(harness.name, canonical_sid(harness.name, one.external_id, bundle.key))
            yield ref, sent_by and session_ref(harness.name, canonical_sid(harness.name, sent_by))


def _why_not(erasing: Sequence[Logged]) -> CannotErase | None:
    """What keeps these from being erased, all of them and nothing else."""
    names = {one.id for one in erasing}
    if old := [one for one in erasing if one.only_in_old_database]:
        return CannotErase(
            "old_database",
            f"{old[0].id} is only in siftd.db, the database of siftd 0.17 and earlier, which siftd reads and never "
            "changes: `siftd db import` takes it into the vault, and then it can be erased",
        )
    if others := {other for one in erasing for other in one.shares} - names:
        return CannotErase(
            "shared_log",
            f"its harness keeps {len(others):,} other conversations in the same file, and siftd erases a log whole",
            total=len(others),
        )
    return None


def _said(by: str | None, reason: str) -> str:
    """The reason as it is recorded. ``rawcask`` has no field for who erased, so it stands at the reason's head."""
    reason = on_one_line(reason, _MAX_REASON)
    if by is None:
        return reason
    return f"by {json.dumps(by, ensure_ascii=False)}{f': {reason}' if reason else ''}"


def _who_and_why(reason: str) -> tuple[str | None, str]:
    """What :func:`_said` made one reason of. Another machine may have written anything there."""
    if said := _BY.match(reason):
        with contextlib.suppress(ValueError):
            return on_one_line(str(json.loads(said[1])), _MAX_REASON), on_one_line(said[2] or "", _MAX_REASON)
    return None, on_one_line(reason, _MAX_REASON)


def erased_logs(vault_dir: Path, records: Collection[tuple[str, bytes]]) -> list[ErasedLog]:
    """The conversations that these ``records`` of erasures did away with, each record with the device whose it is.
    Where several say it of one, as of each copy of its log, the one that says who it was."""

    if not records:
        return []
    vault = Reader(vault_dir)

    def is_left(at: Address) -> bool:
        try:
            gen = vault.generation(Address(at.device, at.source))
        except VaultError:
            return False
        return sum(size for _, size in gen.erased) < gen.through_byte

    found: dict[str, ErasedLog] = {}
    for on, raw in records:
        record = json.loads(raw)
        at, reason = Address.parse(record["erase"]), str(record.get("reason") or "")
        layout, source = classify_vault_source(at.source), at.source
        if layout is None or not layout.holds_conversation:
            continue
        if (ref := imported_ref(source)) is not None:
            harness, sid = parse_session_ref(ref)
            source = f"{harness}/{encode_segment(sid)}"
        by, why = _who_and_why(names_and_reason(reason)[1])
        on = on.rstrip("-")  # of the word of a server for some projects, what that is called in config.toml
        one = ErasedLog((at.device,), on_one_line(source, _MAX_REASON), on, by, why, part=is_left(at))
        known = found.get(source, one)
        said = one if known.by is None and by is not None else known
        devices = tuple(sorted({*known.devices, at.device}))
        found[source] = replace(said, devices=devices, part=known.part or one.part)
    return list(found.values())
