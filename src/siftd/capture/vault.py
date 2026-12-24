"""Collector envelope bridging ``rawcask`` and ``harnesslog``.

Layout: ``<harness>/<source_id>`` (lines, a :mod:`~siftd.capture.journal`, or a blob),
``.../side/<role>[/<name>]`` (blobs),
and ``.../facts.json`` (harness facts, host facts, identity_path, side_manifest, source_path).
What ``siftd db import`` took out of ``siftd.db`` lies beside them, a blob for each conversation
(:func:`siftd.ids.imported_source`).
Sync holds shared ``flock -s`` on ``vault.json`` (:func:`sync_lock`).
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import weakref
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import tzinfo
from itertools import islice
from pathlib import Path, PurePath
from typing import Any, Literal
from urllib.parse import quote, unquote

from harnesslog import (
    AdapterParseError,
    Bundle,
    Harness,
    Line,
    SideCache,
    discover,
    parse_zone,
    read_facts,
    said_again,
    zone,
)
from harnesslog.decoders import HARNESSES
from rawcask import TARGET, Address, Erased, Generation, Pass, Reader, Span, Vault, VaultError
from rawcask import Line as VaultLine

from siftd.capture.journal import capture_journal, journaled, read_lines, said_lines
from siftd.ids import (
    OLD_KINDS,
    OLD_MORE,
    OLD_NAMES,
    OLD_ROWS,
    canonical_sid,
    imported_ref,
    imported_source,
    parse_session_ref,
    session_ref,
)
from siftd.paths import local_tz

ENVELOPE_VERSION = 1
ErasedPolicy = Literal["tombstone", "error"]
_SPREAD_REASON = "erased in another copy"
# What _resolve_source_name gives a second file of one name. The last group of a UUID looks like it and is none: two
# sessions that differ only there are two logs.
_MOVED_SUFFIX = re.compile(r"(?<![0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4})-[0-9a-f]{12}\Z")


@dataclass(frozen=True)
class HostFacts:
    """Capture-time host environment facts (outside ``harnesslog.Bundle.facts``)."""

    git_remote: str | None = None
    branch: str | None = None
    tz: tzinfo | None = None


@dataclass(frozen=True)
class CaptureResult:
    """Summary of one :func:`capture_source` pass."""

    source: str
    address: Address
    primary: Pass
    side_passes: dict[str, Pass | dict[str, Pass]]
    facts_pass: Pass
    #: Why the source could not be read, and nothing of it was captured.
    unread: str | None = None


@dataclass(frozen=True)
class DecodedEnvelope:
    """A :class:`harnesslog.Bundle` reconstructed headlessly from a ``rawcask.Vault``."""

    bundle: Bundle
    generation: Generation
    host_facts: HostFacts
    erased_lines: tuple[int, ...] = ()
    erased_side_roles: tuple[str, ...] = ()
    peeled_held: bool = False


@dataclass(frozen=True)
class OldRows:
    """A format that no harness wrote and harnesslog does not read: rows of ``siftd.db`` (:mod:`siftd.legacy.rows`)."""

    name: str
    lines: bool = False


IMPORTS = tuple(OldRows(kind) for kind in OLD_KINDS)
Format = Harness | OldRows


@dataclass(frozen=True, slots=True)
class ClassifiedSource:
    """Parsed vault source layout classification: primary, ``facts.json``, or ``side/<rel>``."""

    kind: Literal["primary", "facts", "side"]
    harness_seg: str
    parent_source: str
    side_rel: str = ""

    @property
    def holds_conversation(self) -> bool:
        """Whether it is what a conversation is read from: no side file, nor rows of ``siftd.db`` beside a log."""
        return self.kind == "primary" and self.harness_seg not in (OLD_NAMES, OLD_MORE)


def classify_vault_source(source: str) -> ClassifiedSource | None:
    """Classify a vault source string into primary, ``facts.json``, or ``side/<rel>`` under its primary parent."""
    harness_seg, sep, rest = source.partition("/")
    if not sep or not harness_seg or not rest:
        return None
    if "/" not in rest:
        return ClassifiedSource("primary", harness_seg, source)
    source_id, _, sub = rest.partition("/")
    if not source_id:
        return None
    parent_source = f"{harness_seg}/{source_id}"
    if sub == "facts.json":
        return ClassifiedSource("facts", harness_seg, parent_source)
    if sub.startswith("side/"):
        side_rel = sub[len("side/") :]
        if side_rel:
            return ClassifiedSource("side", harness_seg, parent_source, side_rel)
    return None


@dataclass(frozen=True)
class ScannedSource:
    """One primary vault source with its pre-fetched primary, facts, and side generations."""

    harness: Format
    address: Address
    generation: Generation
    facts_generation: Generation | None
    side_generations: tuple[tuple[str, Generation], ...]


@contextlib.contextmanager
def sync_lock(vault_root: Path) -> Iterator[None]:
    """Acquire shared ``flock -s`` on ``vault.json`` for safe chunks-first additive sync."""
    fd = os.open(vault_root / "vault.json", os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def encode_segment(name: str) -> str:
    """Encode one path/role/filename segment as a canonical rawcask source segment."""
    if name in ("", ".", ".."):
        raise ValueError(f"cannot encode reserved segment {name!r}")
    return quote(name, safe="")


def source_id_for(harness: Harness, path: PurePath | str) -> str:
    """Derive a single-segment rawcask source_id for ``(harness, path)``."""
    p = PurePath(path)
    key = harness.key(p)
    if key is not None and key.sid not in ("", ".", ".."):
        return encode_segment(key.sid)
    return f"path-{hashlib.sha256(str(p).encode('utf-8')).hexdigest()[:24]}"


def primary_source_name(harness: Harness, path: PurePath | str, source_id: str | None = None) -> str:
    """Canonical vault source name ``<harness>/<source_id>``."""
    sid = encode_segment(source_id) if source_id is not None else source_id_for(harness, path)
    return f"{encode_segment(harness.name)}/{sid}"


def _canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _git(workspace: Path, *args: str) -> str | None:
    try:
        res = subprocess.run(
            ["git", "-C", str(workspace), *args], capture_output=True, text=True, timeout=2.0, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return (res.stdout.strip() or None) if res.returncode == 0 else None


def collect_host_facts(workspace: Path | None = None, *, tz: tzinfo | None = None) -> HostFacts:
    """Collect host facts (``git_remote``, ``branch``, ``tz``) at capture time."""
    if workspace is None or not workspace.is_dir():
        return HostFacts(tz=tz)
    return HostFacts(
        _git(workspace, "remote", "get-url", "origin"), _git(workspace, "symbolic-ref", "--short", "HEAD"), tz
    )


def _side_inputs_for(harness: Harness, path: Path) -> dict[str, Path]:
    out = {role: Path(side_path) for role, side_path in harness.side_inputs(PurePath(path)).items()}
    if not harness.lines and harness.name == "opencode":
        out.setdefault("wal", path.with_name(path.name + "-wal"))
    elif not harness.lines and harness.name == "vscode":
        out.setdefault("workspace", path.parent.parent / "workspace.json")
    return out


def _workspace_hint(harness: Harness, path: Path, cache: SideCache) -> Path | None:
    candidate: Path | None = None
    if harness.name == "aider":
        candidate = path.parent
    elif harness.name == "antigravity_cli":
        ws = read_facts(harness, path, cache).get("workspace")
        candidate = Path(ws) if isinstance(ws, str) and ws else None
    elif harness.name == "vscode" and (ws_json := path.parent.parent / "workspace.json").is_file():
        with contextlib.suppress(OSError, ValueError, TypeError):
            raw = json.loads(ws_json.read_text(encoding="utf-8"))
            folder = raw.get("folder", "") if isinstance(raw, dict) else ""
            candidate = Path(folder.removeprefix("file://")) if isinstance(folder, str) and folder else None
    return candidate if candidate is not None and candidate.is_dir() else None


def _capture_side_dir(
    vault: Vault, prefix: str, side_path: Path, target: int
) -> tuple[dict[str, Pass] | None, dict[str, Any]]:
    try:
        entries = sorted(side_path.iterdir())
    except OSError:
        return None, {"kind": "absent"}
    dir_passes: dict[str, Pass] = {}
    file_names: list[str] = []
    for entry in entries:
        if entry.is_file():
            put_res = vault.put_file(f"{prefix}/{encode_segment(entry.name)}", entry, target=target)
            if put_res.reason != "missing":
                file_names.append(entry.name)
                dir_passes[entry.name] = put_res
    return dir_passes, {"kind": "dir", "files": file_names}


def _capture_side_inputs(
    vault: Vault, source: str, side_inputs: dict[str, Path], *, target: int
) -> tuple[dict[str, Pass | dict[str, Pass]], dict[str, dict[str, Any]]]:
    side_passes: dict[str, Pass | dict[str, Pass]] = {}
    side_manifest: dict[str, dict[str, Any]] = {}
    for role, side_path in sorted(side_inputs.items()):
        prefix = f"{source}/side/{encode_segment(role)}"
        if side_path.is_dir():
            dir_passes, spec = _capture_side_dir(vault, prefix, side_path, target)
            if dir_passes is not None:
                side_passes[role] = dir_passes
            side_manifest[role] = spec
        elif side_path.is_file():
            put_res = vault.put_file(prefix, side_path, target=target)
            if put_res.reason != "missing":
                side_passes[role] = put_res
                side_manifest[role] = {"kind": "file"}
            else:
                side_manifest[role] = {"kind": "absent"}
        else:
            side_manifest[role] = {"kind": "absent"}
    return side_passes, side_manifest


def _bound_path(vault: Vault, source: str) -> str | None:
    try:
        gen = vault.generation(Address(vault.device, source))
    except VaultError as exc:
        if exc.code == "source-unknown":
            return None
        raise
    if gen.path is not None and not journaled(source):
        return gen.path
    try:
        doc = json.loads(vault.read(Address(vault.device, f"{source}/facts.json")).decode("utf-8"))
        sp = doc.get("source_path")
        return sp if isinstance(sp, str) else ""
    except (VaultError, ValueError):
        return ""


def _matches_path(bound: str, where: str, path: Path) -> bool:
    if not bound:
        return False
    if bound == where:
        return True
    with contextlib.suppress(OSError):
        return os.path.samefile(bound, path)
    return False


def _resolve_source_name(vault: Vault, harness: Harness, path: Path, *, force_suffix: bool = False) -> str:
    where = os.path.abspath(path)
    base = primary_source_name(harness, path)
    hashed = f"{base}-{hashlib.sha256(where.encode('utf-8')).hexdigest()[:12]}"
    base_bound = _bound_path(vault, base)
    if base_bound is not None:
        return base if _matches_path(base_bound, where, path) else hashed
    if force_suffix or _bound_path(vault, hashed) is not None:
        return hashed
    return base


def _capture_named(
    vault: Vault,
    harness: Harness,
    path: Path,
    source: str,
    *,
    host_facts: HostFacts | None,
    cache: SideCache | None,
    identity_path: str | None,
    target: int,
    idle_after: float,
    force: bool,
) -> CaptureResult:
    unread = None
    if harness.journal:
        try:
            primary_pass = capture_journal(
                vault, harness, source, path, target=target, idle_after=idle_after, force=force
            )
        except AdapterParseError as exc:
            primary_pass, unread = Pass(Address(vault.device, source), "missing", 0, 0, 0, ()), str(exc)
    elif harness.lines:
        primary_pass = vault.capture(source, path, target=target, idle_after=idle_after, force=force)
    else:
        primary_pass = vault.put_file(source, path, target=target)
    if primary_pass.reason == "missing" or primary_pass.address.generation is None:
        facts_pass = Pass(Address(vault.device, f"{source}/facts.json"), "missing", 0, 0, 0, ())
        return CaptureResult(source, primary_pass.address, primary_pass, {}, facts_pass, unread)

    side_passes, side_manifest = _capture_side_inputs(vault, source, _side_inputs_for(harness, path), target=target)
    hf = host_facts if host_facts is not None else (HostFacts(tz=local_tz()) if harness.local_time else HostFacts())
    facts_doc = {
        "v": ENVELOPE_VERSION,
        "harness": harness.name,
        "source_path": os.path.abspath(path),
        "harness_facts": read_facts(harness, path, cache) if harness.lines else {},
        "host_facts": {"git_remote": hf.git_remote, "branch": hf.branch, "tz": zone(hf.tz)},
        "identity_path": (identity_path or str(path.resolve())) if harness.local_time else identity_path,
        "side_manifest": side_manifest,
    }
    facts_pass = vault.put(f"{source}/facts.json", _canonical_json(facts_doc), target=target)
    return CaptureResult(source, primary_pass.address, primary_pass, side_passes, facts_pass)


def capture_source(
    vault: Vault,
    harness: Harness,
    path: Path | str,
    *,
    source_id: str | None = None,
    host_facts: HostFacts | None = None,
    cache: SideCache | None = None,
    identity_path: str | None = None,
    target: int = TARGET,
    idle_after: float = 900.0,
    force: bool = False,
) -> CaptureResult:
    """Capture a harnesslog source, its declared side inputs, and its facts envelope into ``vault``."""
    p = Path(path)
    source = (
        primary_source_name(harness, p, source_id=source_id)
        if source_id is not None
        else _resolve_source_name(vault, harness, p)
    )
    return _capture_named(
        vault,
        harness,
        p,
        source,
        host_facts=host_facts,
        cache=cache,
        identity_path=identity_path,
        target=target,
        idle_after=idle_after,
        force=force,
    )


def capture_all(
    vault: Vault,
    *,
    harnesses: Iterable[Harness] | None = None,
    roots: dict[str, Iterable[Path]] | None = None,
    tz: tzinfo | None = None,
    idle_after: float = 900.0,
    force: bool = False,
) -> list[CaptureResult]:
    """Discover and capture all sources across the selected harnesses."""
    cache = SideCache()
    hf_cache: dict[tuple[Path | None, tzinfo | None], HostFacts] = {}
    results: list[CaptureResult] = []
    default_local_tz: tzinfo | None = None

    for harness in HARNESSES if harnesses is None else harnesses:
        harness_roots: list[Path] | None = None
        if roots is not None and harness.name in roots:
            harness_roots = list(roots[harness.name])
            if not harness_roots:
                continue
        effective_tz = tz
        if effective_tz is None and harness.local_time:
            default_local_tz = default_local_tz or local_tz()
            effective_tz = default_local_tz
        discovered = sorted(discover(harness, harness_roots))
        base_counts = Counter(primary_source_name(harness, p) for p in discovered)
        for path in discovered:
            ws = _workspace_hint(harness, path, cache)
            if (ws, effective_tz) not in hf_cache:
                hf_cache[(ws, effective_tz)] = collect_host_facts(ws, tz=effective_tz)
            source = _resolve_source_name(
                vault, harness, path, force_suffix=base_counts[primary_source_name(harness, path)] > 1
            )
            results.append(
                _capture_named(
                    vault,
                    harness,
                    path,
                    source,
                    host_facts=hf_cache[(ws, effective_tz)],
                    cache=cache,
                    identity_path=None,
                    target=TARGET,
                    idle_after=idle_after,
                    force=force,
                )
            )
    return results


def list_primary_sources(vault: Vault, harness: Format, *, device: str | None = None) -> list[Address]:
    """List primary sources for ``harness`` in ``vault``, excluding ``/side/...`` and ``/facts.json``."""
    expected_shape = "lines" if harness.lines else "blob"
    harness_seg = encode_segment(harness.name)
    prefix = f"{harness_seg}/"
    return [
        at
        for at in vault.sources(device=device, prefix=prefix)
        if (cls := classify_vault_source(at.source)) is not None
        and cls.kind == "primary"
        and cls.harness_seg == harness_seg
        and vault.generation(at).shape == expected_shape
    ]


def scan_vault_sources(
    vault: Vault,
    *,
    harnesses: Iterable[Format] = HARNESSES,
    device: str | None = None,
) -> list[ScannedSource]:
    """Walk ``vault`` once and fetch ``generation()`` once per primary, facts, and side source."""
    harness_list = tuple(harnesses)
    by_harness_seg = {encode_segment(h.name): h for h in harness_list}
    primaries_by_harness: dict[str, list[Address]] = {h.name: [] for h in harness_list}
    facts_by_parent: dict[tuple[str, str], Address] = {}
    sides_by_parent: dict[tuple[str, str], list[tuple[str, Address]]] = {}

    for at in vault.sources(device=device):
        cls = classify_vault_source(at.source)
        if cls is None:
            continue
        harness = by_harness_seg.get(cls.harness_seg)
        if harness is None:
            continue
        if cls.kind == "primary":
            primaries_by_harness[harness.name].append(at)
        elif cls.kind == "facts":
            facts_by_parent[(at.device, cls.parent_source)] = at
        elif cls.kind == "side":
            sides_by_parent.setdefault((at.device, cls.parent_source), []).append((cls.side_rel, at))

    scanned: list[ScannedSource] = []
    for harness in harness_list:
        expected_shape = "lines" if harness.lines else "blob"
        addrs = sorted(
            primaries_by_harness[harness.name],
            key=lambda a: (a.device, a.source, a.generation or 0),
        )
        for at in addrs:
            gen = vault.generation(at)
            if gen.shape != expected_shape:
                continue
            parent_key = (at.device, at.source)
            facts_gen: Generation | None = None
            if (facts_at := facts_by_parent.get(parent_key)) is not None:
                try:
                    facts_gen = vault.generation(facts_at)
                except VaultError as exc:
                    if exc.code != "source-unknown":
                        raise
            side_gens: list[tuple[str, Generation]] = []
            for rel, sat in sorted(sides_by_parent.get(parent_key, ()), key=lambda item: (item[0], item[1].source)):
                try:
                    side_gens.append((rel, vault.generation(sat)))
                except VaultError as exc:
                    if exc.code != "source-unknown":
                        raise
            scanned.append(ScannedSource(harness, at, gen, facts_gen, tuple(side_gens)))
    return scanned


def _read_facts_envelope(
    vault: Vault, at: Address, *, erased_policy: ErasedPolicy
) -> tuple[dict[str, object], HostFacts, str | None, str | None, dict[str, dict[str, Any]] | None]:
    try:
        doc = json.loads(vault.read(Address(at.device, f"{at.source}/facts.json")).decode("utf-8"))
    except VaultError as exc:
        if (exc.code == "erased" and erased_policy == "error") or exc.code not in ("source-unknown", "erased"):
            raise
        return {}, HostFacts(), None, None, None

    hf_raw = doc.get("host_facts")
    host_facts = (
        HostFacts(hf_raw.get("git_remote"), hf_raw.get("branch"), parse_zone(hf_raw.get("tz")))
        if isinstance(hf_raw, dict)
        else HostFacts()
    )
    return (
        doc["harness_facts"] if isinstance(doc.get("harness_facts"), dict) else {},
        host_facts,
        doc["identity_path"] if isinstance(doc.get("identity_path"), str) else None,
        doc["source_path"] if isinstance(doc.get("source_path"), str) else None,
        doc["side_manifest"] if isinstance(doc.get("side_manifest"), dict) else None,
    )


def _read_optional_blob(
    vault: Vault,
    addr: Address,
    label: str,
    erased_roles: list[str],
    *,
    erased_policy: ErasedPolicy,
    allow_missing: bool,
) -> bytes | None:
    try:
        return vault.read(addr)
    except VaultError as exc:
        if exc.code == "erased":
            if erased_policy == "error":
                raise
            erased_roles.append(label)
            return None
        if allow_missing and exc.code == "source-unknown":
            return None
        raise


def _read_side(
    vault: Vault,
    at: Address,
    declared_roles: set[str],
    side_manifest: dict[str, dict[str, Any]] | None,
    *,
    erased_policy: ErasedPolicy,
) -> tuple[dict[str, bytes | dict[str, bytes] | None], tuple[str, ...]]:
    side: dict[str, bytes | dict[str, bytes] | None] = {role: None for role in declared_roles}
    erased_roles: list[str] = []
    if side_manifest is not None:
        for role, spec in sorted(side_manifest.items()):
            kind, role_seg = spec.get("kind"), encode_segment(role)
            if kind == "absent":
                side[role] = None
            elif kind == "file":
                side[role] = _read_optional_blob(
                    vault,
                    Address(at.device, f"{at.source}/side/{role_seg}"),
                    role,
                    erased_roles,
                    erased_policy=erased_policy,
                    allow_missing=True,
                )
            elif kind == "dir":
                entries: dict[str, bytes] = {}
                for fname in spec.get("files", []):
                    data = _read_optional_blob(
                        vault,
                        Address(at.device, f"{at.source}/side/{role_seg}/{encode_segment(fname)}"),
                        f"{role}/{fname}",
                        erased_roles,
                        erased_policy=erased_policy,
                        allow_missing=True,
                    )
                    if data is not None:
                        entries[fname] = data
                side[role] = entries
        return side, tuple(erased_roles)

    side_prefix = f"{at.source}/side/"
    for side_at in vault.sources(device=at.device, prefix=side_prefix):
        parts = side_at.source[len(side_prefix) :].split("/")
        if len(parts) == 1:
            role = unquote(parts[0])
            side[role] = _read_optional_blob(
                vault, side_at, role, erased_roles, erased_policy=erased_policy, allow_missing=False
            )
        elif len(parts) == 2:
            role, fname = unquote(parts[0]), unquote(parts[1])
            existing = side.get(role)
            bucket: dict[str, bytes] = existing if isinstance(existing, dict) else {}
            side[role] = bucket
            data = _read_optional_blob(
                vault, side_at, f"{role}/{fname}", erased_roles, erased_policy=erased_policy, allow_missing=False
            )
            if data is not None:
                bucket[fname] = data
    return side, tuple(erased_roles)


def _safe_segment(name: str, fallback: str) -> str:
    return fallback if (not name or name in (".", "..") or "/" in name or "\\" in name) else name


def _reconstruct_blob_bundle(
    vault: Vault,
    harness: Harness,
    gen: Generation,
    at: Address,
    *,
    source_path_str: str | None,
    host_facts: HostFacts,
    side_manifest: dict[str, dict[str, Any]] | None,
    erased_policy: ErasedPolicy,
) -> DecodedEnvelope:
    if gen.shape != "blob":
        raise ValueError(f"{at} has shape {gen.shape!r}, expected 'blob'")
    blocks = vault.blocks(gen.address)
    side, erased_side_roles = _read_side(vault, at, set(), side_manifest, erased_policy=erased_policy)
    orig_path = (
        PurePath(source_path_str) if source_path_str is not None else PurePath(unquote(at.source.split("/")[-1]))
    )
    parent_name = _safe_segment(orig_path.parent.name, "chatSessions" if harness.name == "vscode" else "snapshot")
    file_name = _safe_segment(orig_path.name, "snapshot")

    stage_dir = Path(tempfile.mkdtemp(prefix="siftd-snap-"))
    try:
        root_dir = stage_dir / "root"
        staged_path = root_dir / parent_name / file_name
        staged_path.parent.mkdir(parents=True, exist_ok=True)
        with open(staged_path, "wb") as out:
            for chunk in blocks:
                out.write(chunk)
        wal_bytes, ws_bytes = side.get("wal"), side.get("workspace")
        if harness.name == "opencode" and isinstance(wal_bytes, bytes):
            staged_path.with_name(staged_path.name + "-wal").write_bytes(wal_bytes)
        if harness.name == "vscode" and isinstance(ws_bytes, bytes):
            (root_dir / "workspace.json").write_bytes(ws_bytes)
        bundle = Bundle(harness=harness, path=staged_path)
    except BaseException:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise

    weakref.finalize(bundle, shutil.rmtree, stage_dir, True)
    return DecodedEnvelope(bundle=bundle, generation=gen, host_facts=host_facts, erased_side_roles=erased_side_roles)


def reconstruct_bundle(
    vault: Vault,
    harness: Harness,
    at: Address,
    *,
    tail: bool = False,
    peel_unterminated: bool = True,
    erased_policy: ErasedPolicy = "tombstone",
    generation: Generation | None = None,
) -> DecodedEnvelope:
    """Reconstruct a :class:`harnesslog.Bundle` purely from ``vault`` (headless when ``tail=False``)."""
    if erased_policy not in ("tombstone", "error"):
        raise ValueError(f"unknown erased_policy: {erased_policy!r}")
    if generation is not None and (generation.address.device != at.device or generation.address.source != at.source):
        raise ValueError(f"generation address {generation.address} does not match {at}")

    gen = generation if generation is not None else vault.generation(at)
    harness_facts, host_facts, identity_path, source_path_str, side_manifest = _read_facts_envelope(
        vault, at, erased_policy=erased_policy
    )
    if not harness.lines:
        return _reconstruct_blob_bundle(
            vault,
            harness,
            gen,
            at,
            source_path_str=source_path_str,
            host_facts=host_facts,
            side_manifest=side_manifest,
            erased_policy=erased_policy,
        )
    if gen.shape != "lines":
        raise ValueError(f"{at} has shape {gen.shape!r}, expected 'lines'")
    raw_path = (source_path_str or gen.path) if harness.journal else (gen.path or source_path_str)
    if raw_path is None:
        raise ValueError(f"{at} has no bound path in generation metadata")
    source_path = PurePath(raw_path)

    raw_lines = list(vault.lines(gen.address, tail=tail))
    held, peeled_held, erased_lines = b"", False, []
    if peel_unterminated and raw_lines and not gen.terminated and raw_lines[-1].sealed:
        last = raw_lines.pop()
        if last.data is not None:
            held = last.data
        else:
            assert last.address.line is not None
            if erased_policy == "error":
                raise VaultError("erased", str(last.address))
            erased_lines.append(last.address.line)
        peeled_held = True

    hl_lines: list[Line] = []
    for cap_line in raw_lines:
        assert cap_line.address.line is not None
        if cap_line.data is None:
            if erased_policy == "error":
                raise VaultError("erased", str(cap_line.address))
            erased_lines.append(cap_line.address.line)
            hl_lines.append(Line(cap_line.address.line, cap_line.offset, None))
        else:
            hl_lines.append(Line(cap_line.address.line, cap_line.offset, cap_line.data))
    erased_lines.sort()

    side, erased_side_roles = _read_side(
        vault, at, set(harness.side_inputs(source_path)), side_manifest, erased_policy=erased_policy
    )
    bundle = Bundle(
        harness,
        source_path,
        tuple(hl_lines),
        held,
        side=side,
        facts=harness_facts,
        tz=host_facts.tz if harness.local_time else None,
        identity_path=identity_path,
    )
    return DecodedEnvelope(bundle, gen, host_facts, tuple(erased_lines), erased_side_roles, peeled_held)


def _generation_of(at: Address) -> Address:
    return Address(at.device, at.source, at.generation)


def _copy_names(source: str) -> frozenset[str]:
    """The names under which captures of one file can meet: its own, and the one without a moved file's suffix."""
    harness, _, rest = source.partition("/")
    source_id, slash, tail = rest.partition("/")
    return frozenset(f"{harness}/{sid}{slash}{tail}" for sid in (source_id, _MOVED_SUFFIX.sub("", source_id)))


def _is_facts(at: Address) -> bool:
    """``facts.json`` is what one device noted of its own capture, not text the log holds: it has no copies."""
    cls = classify_vault_source(at.source)
    return cls is not None and cls.kind == "facts"


def _generations(vault: Reader, at: Address) -> list[Generation]:
    """The generation ``at`` names, or every generation of its source."""
    last = vault.generation(at)
    if at.generation is not None:
        return [last]
    numbers = range(1, (last.address.generation or 0) + 1)
    return [vault.generation(Address(at.device, at.source, number)) for number in numbers]


def _copies_of(vault: Reader, gens: Iterable[Generation]) -> Iterator[tuple[Generation, Generation]]:
    """Each of ``gens`` with every other generation that may hold the same log, whichever device captured it."""
    gens = list(gens)
    wanted = frozenset().union(*(_copy_names(gen.address.source) for gen in gens))
    named: dict[str, list[Address]] = {}
    if wanted:
        for at in vault.sources():
            for name in _copy_names(at.source) & wanted:
                named.setdefault(name, []).append(at)
    for gen in gens:
        for at in dict.fromkeys(at for name in sorted(_copy_names(gen.address.source)) for at in named.get(name, ())):
            for copy in _generations(vault, Address(at.device, at.source)):
                if copy.address != gen.address and copy.shape == gen.shape:
                    yield gen, copy


def _same_blob(gen: Generation, copy: Generation) -> list[Span]:
    same = [c.sha256 for c in gen.chunks] == [c.sha256 for c in copy.chunks]
    return [Span(copy.address)] if same and not copy.erased else []


def _spans(lines: Iterable[VaultLine]) -> list[Span]:
    """``lines`` of one generation as few spans, each a run of lines that follow one another."""
    runs: list[list[int]] = []
    at = None
    for line in lines:
        at, number = line.address, line.address.line or 0
        if runs and number == runs[-1][0] + runs[-1][1]:
            runs[-1][1] += 1
        else:
            runs.append([number, 1])
    return [Span(replace(at, line=first), count) for first, count in runs] if at is not None else []


def _same_lines(vault: Reader, gen: Generation, line: int | None, copy: Generation) -> list[Span]:
    """The lines of ``copy`` that say what ``gen`` says at the same line: at ``line``, or anywhere."""
    if gen.shape == "blob":
        return _same_blob(gen, copy)
    pairs = zip(vault.lines(gen.address), vault.lines(copy.address), strict=False)
    if line is not None:
        pairs = islice(pairs, line - 1, line)
    return _spans(held for mine, held in pairs if mine.data is not None and mine.data == held.data)


@dataclass(frozen=True)
class _Erasures:
    """What the erasure logs of every device in a vault say."""

    generations: list[Generation]  # those with something erased
    stand_ins: dict[Address, set[str]]  # chunks that stood in for the one starting at a line, by their sha256


def _read_erasures(vault: Reader) -> _Erasures:
    named: dict[Address, None] = {}
    stand_ins: dict[Address, set[str]] = {}
    for log in sorted(vault.root.glob("devices/*/erasures.jsonl")):
        for raw in log.read_bytes().split(b"\n")[:-1]:
            record = json.loads(raw)
            if text := record.get("erase"):
                named[_generation_of(Address.parse(text))] = None
            elif text := record.get("replace"):
                stand_ins.setdefault(Address.parse(text), set()).add(record["replacement"])
    found = []
    for at in named:
        if _is_facts(at):
            continue
        try:
            found.append(vault.generation(at))
        except VaultError as exc:
            if exc.code not in ("source-unknown", "generation-unknown"):  # not copied here yet
                raise
    return _Erasures([gen for gen in found if gen.erased], stand_ins)


def erased_from(vault: Reader) -> set[tuple[str, str]]:
    """The sources that something was erased from, were it a line of an older generation, by device and source."""
    return {(gen.address.device, gen.address.source) for gen in _read_erasures(vault).generations}


def _is_covered(erased: Generation, copy: Generation) -> bool:
    """Whether ``copy`` already has erased every byte range that ``erased`` has, as far as it reaches."""
    return all(
        first >= copy.through_byte
        or any(at <= first and min(first + n, copy.through_byte) <= at + size for at, size in copy.erased)
        for first, n in erased.erased
    )


def _erased_lines_in(
    vault: Reader, erased: Generation, copy: Generation, stand_ins: Mapping[Address, set[str]]
) -> tuple[list[Span], bool]:
    """The lines of ``copy`` proven to be lines erased in ``erased``, and whether it may hold others.

    The erased text is gone, but not the sha256 of the chunk it was in, nor of the chunks that stood in for that one
    after each erasure. So the chunk is put together again with ``copy``'s lines in the gaps: if the sum is one of
    those, they are the erased lines. If it is not, a lone gap is proof of the opposite. With several gaps some of
    the lines may still be the same, unless the logs had parted before them.
    """
    if erased.shape == "blob":
        return _same_blob(erased, copy), False
    if journaled(erased.address.source):
        # Its rows stand elsewhere in another journal, and it names those that are erased. One that says something else
        # there is another text.
        again = set(said_again(read_lines(vault, erased.address), read_lines(vault, copy.address)))
        return _spans(line for line in vault.lines(copy.address) if line.address.line in again), False
    spans: list[Span] = []
    unsure = False
    gone_lines, copy_lines = vault.lines(erased.address), vault.lines(copy.address)
    for chunk in erased.chunks:
        gaps: list[
            tuple[VaultLine, bool]
        ] = []  # the copy's lines in this chunk's gaps, and whether they could be the same
        lost, parted, whole = 0, False, hashlib.sha256()
        for gone in islice(gone_lines, chunk.lines):
            held = next(copy_lines, None)
            if gone.data is not None:
                whole.update(gone.data)
                parted = parted or (held is not None and held.data is not None and held.data != gone.data)
                continue
            lost += 1
            if held is None or held.data is None or held.offset is None:
                whole.update(b"\n")  # as in the chunk that stands in for one with this line erased
                continue
            whole.update(held.data)
            end = held.offset + len(held.data)
            fits = any(first <= held.offset and end <= first + n for first, n in erased.erased)
            gaps.append((held, fits and not parted))
        at = Address(erased.address.device, erased.address.source, erased.address.generation, chunk.first_line)
        if gaps and whole.hexdigest() in {chunk.sha256, *stand_ins.get(at, ())}:
            spans.extend(_spans(held for held, _ in gaps))
        elif lost > 1 and any(could_be for _, could_be in gaps):
            unsure = True
        if parted:
            break
    return spans, unsure


def _erased_beside_rows(vault: Reader, erased: Iterable[Generation]) -> tuple[list[Span], list[Address]]:
    """The rows of ``siftd.db`` that are still there of a conversation which is erased whole, as a log or as such rows:
    they are of that one conversation and older than its erasure, so they go. And the copies of which nobody can tell:
    rows of a conversation that is erased in part, or went on since, and a log of one whose rows are erased, unless it
    was erased with them and went on.
    """
    gone: set[str] = set()
    in_part: set[str] = set()
    logs: set[str] = set()
    for gen in erased:
        cls = classify_vault_source(gen.address.source)
        if cls is None or cls.kind != "primary" or cls.harness_seg == OLD_NAMES:
            continue  # nothing said is in it
        imported = imported_ref(gen.address.source)
        refs = {imported} if imported is not None else _named_by_log(gen.address.source)
        if not gen.current or sum(size for _, size in gen.erased) < gen.through_byte:
            in_part.update(imported_source(ref, kind) for ref in refs for kind in (OLD_ROWS, OLD_MORE))
            continue
        gone.update(imported_source(ref, kind) for ref in refs for kind in OLD_KINDS)
        if imported is not None:
            harness, sid = parse_session_ref(imported)
            logs.add(f"{harness}/{encode_segment(sid)}")
    if not gone and not in_part:
        return [], []
    spans: list[Span] = []
    unsure: list[Address] = []
    for at in vault.sources():
        if at.source in gone:
            spans += [Span(gen.address) for gen in _generations(vault, at) if not gen.erased]
        elif at.source in in_part:
            unsure += [gen.address for gen in _generations(vault, at) if not gen.erased]
        elif not logs.isdisjoint(_copy_names(at.source)):
            gens = _generations(vault, at)
            if not _begins_erased(gens[0]):
                unsure.append(gens[-1].address)
    return spans, unsure


def _begins_erased(gen: Generation) -> bool:
    """Whether what is erased of a log is its beginning, as when it was erased whole and went on."""
    end = 0
    for first, size in sorted(gen.erased):
        if first != end:
            return False
        end += size
    return end > 0


def _named_by_log(source: str) -> set[str]:
    """The conversations that a log's name may be of, by reference."""
    refs = set()
    for name in _copy_names(source):
        harness, _, sid = name.partition("/")
        with contextlib.suppress(ValueError):
            refs.add(session_ref(harness, canonical_sid(harness, unquote(sid))))
    return refs


def find_erased_copies(vault: Reader) -> tuple[list[Span], list[Address]]:
    """The lines that are proven to be a copy of what was erased elsewhere in ``vault``, which are still to be erased,
    and the copies that may hold more of it. It writes nothing."""
    erasures = _read_erasures(vault)
    spans: dict[Span, None] = {}
    unsure: set[Address] = set()
    for gen, copy in _copies_of(vault, erasures.generations):
        if journaled(gen.address.source) or not _is_covered(gen, copy):
            found, more = _erased_lines_in(vault, gen, copy, erasures.stand_ins)
            spans.update(dict.fromkeys(found))
            if more:
                unsure.add(copy.address)
    rows, untold = _erased_beside_rows(vault, erasures.generations)
    spans.update(dict.fromkeys(rows))
    unsure.update(untold)
    return list(spans), sorted(unsure, key=lambda at: str(at))


def spread_erasures(vault: Vault) -> Erased:
    """Erase in every copy of a log what is erased in one of them.

    A log has another copy when a second device captured it, or when its file was rewritten or moved and captured
    again. ``rawcask`` erases the lines it is told to and leaves finding the copies to its caller; until they are
    erased too, the text stays in the vault and in the index. The records go in this device's own erasure log.
    Run it after another device's captures or erasures arrive. It writes nothing when every copy agrees.

    Only text proven to be the erased text is erased, and what was imported from ``siftd.db`` of a conversation that is
    erased whole. ``held_by`` names the copies that may hold more of it.
    """
    spans, unsure = find_erased_copies(vault)
    done = vault.erase_many(spans, reason=_SPREAD_REASON) if spans else Erased((), ())
    return Erased(done.removed, tuple(sorted({*done.held_by, *unsure}, key=lambda at: str(at))))


def _folders(source: str) -> list[str]:
    """The sources that ``source`` lies below, if they are any."""
    parts = source.split("/")
    return ["/".join(parts[:n]) for n in range(1, len(parts))]


def erase_source(
    vault: Vault,
    address: Address,
    *,
    reason: str = "",
    settle: bool = True,
    gc: bool = False,
) -> Erased:
    """Erase a line, generation, or whole source in every copy ``vault`` holds, and optionally settle chunks.

    A copy is another capture of the same log. What it says at the same line, word for word, is erased with it.
    Of a journal, the lines stay that only name something: by them the next capture knows what was erased, and adds a
    row again only when it says something else.
    """
    return erase_sources(vault, [address], reason=reason, settle=settle, gc=gc)


def erase_sources(
    vault: Vault,
    addresses: Iterable[Address],
    *,
    refs: Collection[str] | None = None,
    reason: str = "",
    settle: bool = True,
    gc: bool = False,
) -> Erased:
    """:func:`erase_source` of several, all of them or none, going over the vault once for all.

    With ``refs``, a journal loses what those conversations say and keeps the others. No other log can.
    """
    addresses = list(dict.fromkeys(addresses))
    journals = [at for at in addresses if journaled(at.source) and _is_primary(at)]
    spans = [span for at in journals for span in _said_in_journal(vault, at, refs)]
    addresses = [at for at in addresses if at not in journals]
    whole = {(at.device, at.source) for at in addresses if at.generation is None and at.line is None}
    below = [at for at in vault.sources() if any((at.device, up) in whole for up in _folders(at.source))]
    erasing = [*addresses, *below]
    gens: dict[Address, Generation] = {}
    lines: dict[Address, list[int | None]] = {}
    for at in (at for at in erasing if not _is_facts(at)):
        for gen in _generations(vault, _generation_of(at)):
            gens[gen.address] = gen
            lines.setdefault(gen.address, []).append(at.line)
    own = whole | {(at.device, at.source) for at in below}
    copies = [
        span
        for gen, copy in _copies_of(vault, gens.values())
        if (copy.address.device, copy.address.source) not in own
        for line in lines[gen.address]
        for span in _same_lines(vault, gen, line, copy)
    ]
    spans += [*map(Span, erasing), *copies]
    res = vault.erase_many(spans, reason=reason) if spans else Erased((), ())
    swept = vault.settle(gc=gc) if settle else ()
    return Erased(tuple(sorted({*res.removed, *swept})), res.held_by)


def _is_primary(at: Address) -> bool:
    cls = classify_vault_source(at.source)
    return cls is not None and cls.kind == "primary"


def _said_in_journal(vault: Vault, at: Address, refs: Collection[str] | None) -> Iterator[Span]:
    """What there is to erase of a journal and of every copy of it, where the same rows are other lines: the line that
    ``at`` names, or what the conversations ``refs`` say, or with None any."""
    harness = journaled(at.source)
    assert harness is not None
    gens = _generations(vault, _generation_of(at))
    text = None
    if at.line is not None:
        [gen] = gens
        bundle = reconstruct_bundle(vault, harness, gen.address, generation=gen).bundle
        named = next((line for line in bundle.lines if line.n == at.line), None)
        text = named.data if named is not None else None
        if text is not None and at.line not in said_lines(bundle, None):
            raise ValueError(f"{at} only names what was captured, by which siftd knows what is erased")
        yield Span(at)
        if text is None:
            return
    for gen in {gen.address: gen for gen in (*gens, *(copy for _, copy in _copies_of(vault, gens)))}.values():
        if text is not None:
            yield from _spans(line for line in vault.lines(gen.address) if line.data == text)
            continue
        bundle = reconstruct_bundle(vault, harness, _generation_of(gen.address), generation=gen).bundle
        said = set(said_lines(bundle, refs))
        yield from _spans(line for line in vault.lines(gen.address) if line.address.line in said)
