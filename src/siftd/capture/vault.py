"""Collector envelope bridging ``capvault`` and ``harnesslog``.

Vault naming convention (locked in Stage 0):
  ``<harness>/<source_id>``                    lines (or blob for lines=False harnesses)
  ``<harness>/<source_id>/side/<role>``        blob  (single-file side input)
  ``<harness>/<source_id>/side/<role>/<name>`` blob  (directory side input entry)
  ``<harness>/<source_id>/facts.json``         blob  (JSON: harness_facts, host_facts,
                                                      identity_path, side_manifest,
                                                      source_path)

Sync discipline (proven in ``capvault/specs/replication.spock``):
- Incoming spoke -> homelab sync MUST hold a shared ``flock -s`` on ``vault.json``
  (:func:`sync_lock`) so destination ``erase()`` / ``settle()`` cannot sweep a
  shared chunk between the ``chunks/`` copy and the ``devices/<spoke>/`` copy.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import weakref
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path, PurePath
from typing import Any, Literal
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from capvault import TARGET, Address, Erased, Generation, Pass, Vault, VaultError
from harnesslog import Bundle, Harness, Line, SideCache, discover, parse_zone, read_facts, zone
from harnesslog.decoders import HARNESSES

ENVELOPE_VERSION = 1

ErasedPolicy = Literal["tombstone", "error"]


@dataclass(frozen=True)
class HostFacts:
    """Capture-time facts from the host environment (outside ``harnesslog.Bundle.facts``)."""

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


@dataclass(frozen=True)
class DecodedEnvelope:
    """A :class:`harnesslog.Bundle` reconstructed headlessly from a ``capvault.Vault``."""

    bundle: Bundle
    generation: Generation
    host_facts: HostFacts
    erased_lines: tuple[int, ...] = ()
    erased_side_roles: tuple[str, ...] = ()
    peeled_held: bool = False


@contextlib.contextmanager
def sync_lock(vault_root: Path) -> Iterator[None]:
    """Acquire shared ``flock -s`` on ``vault.json`` for safe chunks-first additive sync."""
    manifest = vault_root / "vault.json"
    fd = os.open(manifest, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def encode_segment(name: str) -> str:
    """Encode one path/role/filename segment as a canonical capvault source segment."""
    if name in ("", ".", ".."):
        raise ValueError(f"cannot encode reserved segment {name!r}")
    return quote(name, safe="")


def source_id_for(harness: Harness, path: PurePath | str) -> str:
    """Derive a single-segment capvault source_id for ``(harness, path)``."""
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


def _local_tz() -> tzinfo:
    """Best-effort host timezone accepted by :func:`harnesslog.zone` (IANA when known, else offset)."""
    if tz_env := os.environ.get("TZ", "").strip().lstrip(":"):
        with contextlib.suppress(ZoneInfoNotFoundError, ValueError, KeyError):
            return ZoneInfo(tz_env)
    with contextlib.suppress(OSError, ZoneInfoNotFoundError, ValueError, KeyError):
        resolved = str(Path("/etc/localtime").resolve())
        if "/zoneinfo/" in resolved:
            return ZoneInfo(resolved.split("/zoneinfo/", 1)[1])
    local = datetime.now().astimezone().tzinfo
    assert local is not None
    return local


def _git(workspace: Path, *args: str) -> str | None:
    try:
        res = subprocess.run(["git", "-C", str(workspace), *args], capture_output=True, text=True, timeout=2.0, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return (res.stdout.strip() or None) if res.returncode == 0 else None


def collect_host_facts(workspace: Path | None = None, *, tz: tzinfo | None = None) -> HostFacts:
    """Collect host facts (``git_remote``, ``branch``, ``tz``) at capture time."""
    if workspace is None or not workspace.is_dir():
        return HostFacts(tz=tz)
    return HostFacts(
        git_remote=_git(workspace, "remote", "get-url", "origin"),
        branch=_git(workspace, "symbolic-ref", "--short", "HEAD"),
        tz=tz,
    )


def _side_inputs_for(harness: Harness, path: Path) -> dict[str, Path]:
    out = {role: Path(side_path) for role, side_path in harness.side_inputs(PurePath(path)).items()}
    if not harness.lines:
        if harness.name == "opencode":
            out.setdefault("wal", path.with_name(path.name + "-wal"))
        elif harness.name == "vscode":
            out.setdefault("workspace", path.parent.parent / "workspace.json")
    return out


def _vscode_workspace_folder(ws_json: Path) -> Path | None:
    if not ws_json.is_file():
        return None
    with contextlib.suppress(OSError, ValueError, TypeError):
        raw = json.loads(ws_json.read_text(encoding="utf-8"))
        folder = raw.get("folder", "") if isinstance(raw, dict) else ""
        if isinstance(folder, str) and folder:
            candidate = Path(folder.removeprefix("file://"))
            if candidate.is_dir():
                return candidate
    return None


def _workspace_hint(harness: Harness, path: Path, cache: SideCache) -> Path | None:
    if harness.name == "aider":
        return path.parent if path.parent.is_dir() else None
    if harness.name == "antigravity_cli":
        ws = read_facts(harness, path, cache).get("workspace")
        return Path(ws) if isinstance(ws, str) and ws and Path(ws).is_dir() else None
    if harness.name == "vscode":
        return _vscode_workspace_folder(path.parent.parent / "workspace.json")
    return None


def _capture_side_inputs(
    vault: Vault, source: str, side_inputs: dict[str, Path], *, target: int
) -> tuple[dict[str, Pass | dict[str, Pass]], dict[str, dict[str, Any]]]:
    side_passes: dict[str, Pass | dict[str, Pass]] = {}
    side_manifest: dict[str, dict[str, Any]] = {}
    for role, side_path in sorted(side_inputs.items()):
        role_seg = encode_segment(role)
        if side_path.is_dir():
            dir_passes: dict[str, Pass] = {}
            file_names: list[str] = []
            try:
                entries = sorted(side_path.iterdir())
            except OSError:
                side_manifest[role] = {"kind": "absent"}
                continue
            for entry in entries:
                if not entry.is_file():
                    continue
                put_res = vault.put_file(f"{source}/side/{role_seg}/{encode_segment(entry.name)}", entry, target=target)
                if put_res.reason != "missing":
                    file_names.append(entry.name)
                    dir_passes[entry.name] = put_res
            side_passes[role] = dir_passes
            side_manifest[role] = {"kind": "dir", "files": file_names}
        elif side_path.is_file():
            put_res = vault.put_file(f"{source}/side/{role_seg}", side_path, target=target)
            if put_res.reason == "missing":
                side_manifest[role] = {"kind": "absent"}
            else:
                side_passes[role] = put_res
                side_manifest[role] = {"kind": "file"}
        else:
            side_manifest[role] = {"kind": "absent"}
    return side_passes, side_manifest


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
    path = Path(path)
    source = primary_source_name(harness, path, source_id=source_id)
    primary_pass = (
        vault.capture(source, path, target=target, idle_after=idle_after, force=force)
        if harness.lines
        else vault.put_file(source, path, target=target)
    )
    if primary_pass.reason == "missing":
        facts_pass = Pass(Address(vault.device, f"{source}/facts.json"), "missing", 0, 0, 0, ())
        return CaptureResult(source, primary_pass.address, primary_pass, {}, facts_pass)

    side_passes, side_manifest = _capture_side_inputs(vault, source, _side_inputs_for(harness, path), target=target)
    extracted = read_facts(harness, path, cache) if harness.lines else {}
    hf = host_facts if host_facts is not None else (HostFacts(tz=_local_tz()) if harness.local_time else HostFacts())
    resolved_identity = (identity_path or str(path.resolve())) if harness.local_time else identity_path

    facts_doc: dict[str, Any] = {
        "v": ENVELOPE_VERSION,
        "harness": harness.name,
        "source_path": os.path.abspath(path),
        "harness_facts": extracted,
        "host_facts": {"git_remote": hf.git_remote, "branch": hf.branch, "tz": zone(hf.tz)},
        "identity_path": resolved_identity,
        "side_manifest": side_manifest,
    }
    facts_pass = vault.put(f"{source}/facts.json", _canonical_json(facts_doc), target=target)
    return CaptureResult(source, primary_pass.address, primary_pass, side_passes, facts_pass)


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
    selected = tuple(HARNESSES if harnesses is None else harnesses)
    cache = SideCache()
    hf_cache: dict[tuple[Path | None, tzinfo | None], HostFacts] = {}
    results: list[CaptureResult] = []
    default_local_tz: tzinfo | None = None

    for harness in selected:
        harness_roots: list[Path] | None = None
        if roots is not None and harness.name in roots:
            harness_roots = list(roots[harness.name])
            if not harness_roots:
                continue
        effective_tz = tz
        if effective_tz is None and harness.local_time:
            default_local_tz = default_local_tz or _local_tz()
            effective_tz = default_local_tz
        for path in sorted(discover(harness, harness_roots)):
            ws = _workspace_hint(harness, path, cache)
            if (ws, effective_tz) not in hf_cache:
                hf_cache[(ws, effective_tz)] = collect_host_facts(ws, tz=effective_tz)
            results.append(
                capture_source(
                    vault, harness, path, host_facts=hf_cache[(ws, effective_tz)], cache=cache,
                    idle_after=idle_after, force=force,
                )
            )
    return results


def list_primary_sources(
    vault: Vault,
    harness: Harness,
    *,
    device: str | None = None,
) -> list[Address]:
    """List primary sources for ``harness`` in ``vault``, excluding ``/side/...`` and ``/facts.json``."""
    expected_shape = "lines" if harness.lines else "blob"
    prefix = f"{encode_segment(harness.name)}/"
    return [
        at
        for at in vault.sources(device=device, prefix=prefix)
        if "/" not in at.source[len(prefix) :] and vault.generation(at).shape == expected_shape
    ]


def _read_facts_envelope(
    vault: Vault, at: Address, *, erased_policy: ErasedPolicy
) -> tuple[dict[str, object], HostFacts, str | None, str | None, dict[str, dict[str, Any]] | None]:
    try:
        facts_bytes = vault.read(Address(at.device, f"{at.source}/facts.json"))
    except VaultError as exc:
        if exc.code == "erased" and erased_policy == "error":
            raise
        if exc.code not in ("source-unknown", "erased"):
            raise
        return {}, HostFacts(), None, None, None

    doc = json.loads(facts_bytes.decode("utf-8"))
    harness_facts = doc["harness_facts"] if isinstance(doc.get("harness_facts"), dict) else {}
    hf_raw = doc.get("host_facts")
    host_facts = (
        HostFacts(git_remote=hf_raw.get("git_remote"), branch=hf_raw.get("branch"), tz=parse_zone(hf_raw.get("tz")))
        if isinstance(hf_raw, dict)
        else HostFacts()
    )
    identity_path = doc["identity_path"] if isinstance(doc.get("identity_path"), str) else None
    source_path = doc["source_path"] if isinstance(doc.get("source_path"), str) else None
    side_manifest = doc["side_manifest"] if isinstance(doc.get("side_manifest"), dict) else None
    return harness_facts, host_facts, identity_path, source_path, side_manifest


def _read_optional_blob(
    vault: Vault, addr: Address, label: str, erased_roles: list[str], *, erased_policy: ErasedPolicy, allow_missing: bool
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


def _read_side_from_manifest(
    vault: Vault, at: Address, declared_roles: set[str], side_manifest: dict[str, dict[str, Any]], *, erased_policy: ErasedPolicy
) -> tuple[dict[str, bytes | dict[str, bytes] | None], tuple[str, ...]]:
    side: dict[str, bytes | dict[str, bytes] | None] = {}
    erased_roles: list[str] = []
    for role, spec in sorted(side_manifest.items()):
        kind, role_seg = spec.get("kind"), encode_segment(role)
        if kind == "absent":
            side[role] = None
        elif kind == "file":
            addr = Address(at.device, f"{at.source}/side/{role_seg}")
            side[role] = _read_optional_blob(vault, addr, role, erased_roles, erased_policy=erased_policy, allow_missing=True)
        elif kind == "dir":
            entries_map: dict[str, bytes] = {}
            for fname in spec.get("files", []):
                addr = Address(at.device, f"{at.source}/side/{role_seg}/{encode_segment(fname)}")
                data = _read_optional_blob(vault, addr, f"{role}/{fname}", erased_roles, erased_policy=erased_policy, allow_missing=True)
                if data is not None:
                    entries_map[fname] = data
            side[role] = entries_map
    for role in declared_roles:
        side.setdefault(role, None)
    return side, tuple(erased_roles)


def _scan_side_prefix(
    vault: Vault, at: Address, declared_roles: set[str], *, erased_policy: ErasedPolicy
) -> tuple[dict[str, bytes | dict[str, bytes] | None], tuple[str, ...]]:
    side: dict[str, bytes | dict[str, bytes] | None] = {role: None for role in declared_roles}
    erased_roles: list[str] = []
    side_prefix = f"{at.source}/side/"
    for side_at in vault.sources(device=at.device, prefix=side_prefix):
        parts = side_at.source[len(side_prefix) :].split("/")
        if len(parts) == 1:
            role = unquote(parts[0])
            side[role] = _read_optional_blob(vault, side_at, role, erased_roles, erased_policy=erased_policy, allow_missing=False)
        elif len(parts) == 2:
            role, fname = unquote(parts[0]), unquote(parts[1])
            bucket = side.get(role)
            if not isinstance(bucket, dict):
                bucket = {}
                side[role] = bucket
            data = _read_optional_blob(vault, side_at, f"{role}/{fname}", erased_roles, erased_policy=erased_policy, allow_missing=False)
            if data is not None:
                bucket[fname] = data
    return side, tuple(erased_roles)


def _safe_segment(name: str, fallback: str) -> str:
    return fallback if (not name or name in (".", "..") or "/" in name or "\\" in name) else name


def _reconstruct_blob_bundle(
    vault: Vault, harness: Harness, gen: Generation, at: Address, *,
    source_path_str: str | None, host_facts: HostFacts,
    side_manifest: dict[str, dict[str, Any]] | None, erased_policy: ErasedPolicy,
) -> DecodedEnvelope:
    """Materialize a ``lines=False`` blob snapshot + companion files into a self-cleaning temp dir."""
    if gen.shape != "blob":
        raise ValueError(f"{at} has shape {gen.shape!r}, expected 'blob'")
    blocks = vault.blocks(gen.address)
    side, erased_side_roles = (
        _read_side_from_manifest(vault, at, set(), side_manifest, erased_policy=erased_policy)
        if side_manifest is not None
        else _scan_side_prefix(vault, at, set(), erased_policy=erased_policy)
    )
    orig_path = PurePath(source_path_str) if source_path_str is not None else PurePath(unquote(at.source.split("/")[-1]))
    parent_name = _safe_segment(orig_path.parent.name, "chatSessions" if harness.name == "vscode" else "snapshot")
    file_name = _safe_segment(orig_path.name, "snapshot")

    stage_dir = Path(tempfile.mkdtemp(prefix="siftd-snap-"))
    try:
        root_dir = stage_dir / "root"
        staged_parent = root_dir / parent_name
        staged_parent.mkdir(parents=True, exist_ok=True)
        staged_path = staged_parent / file_name
        with open(staged_path, "wb") as out:
            for chunk in blocks:
                out.write(chunk)
        wal_bytes = side.get("wal")
        if harness.name == "opencode" and isinstance(wal_bytes, bytes):
            staged_path.with_name(staged_path.name + "-wal").write_bytes(wal_bytes)
        ws_bytes = side.get("workspace")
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
) -> DecodedEnvelope:
    """Reconstruct a :class:`harnesslog.Bundle` purely from ``vault`` (headless when ``tail=False``)."""
    if erased_policy not in ("tombstone", "error"):
        raise ValueError(f"unknown erased_policy: {erased_policy!r}")

    gen = vault.generation(at)
    harness_facts, host_facts, identity_path, source_path_str, side_manifest = _read_facts_envelope(
        vault, at, erased_policy=erased_policy
    )

    if not harness.lines:
        return _reconstruct_blob_bundle(
            vault, harness, gen, at, source_path_str=source_path_str, host_facts=host_facts,
            side_manifest=side_manifest, erased_policy=erased_policy,
        )
    if gen.shape != "lines":
        raise ValueError(f"{at} has shape {gen.shape!r}, expected 'lines'")
    raw_path = gen.path or source_path_str
    if raw_path is None:
        raise ValueError(f"{at} has no bound path in generation metadata")
    source_path = PurePath(raw_path)

    raw_lines = list(vault.lines(gen.address, tail=tail))
    held, peeled_held = b"", False
    erased_lines: list[int] = []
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
        line_no = cap_line.address.line
        if cap_line.data is None:
            if erased_policy == "error":
                raise VaultError("erased", str(cap_line.address))
            erased_lines.append(line_no)
            hl_lines.append(Line(n=line_no, offset=cap_line.offset, data=None))
        else:
            hl_lines.append(Line(n=line_no, offset=cap_line.offset, data=cap_line.data))
    erased_lines.sort()

    declared = set(harness.side_inputs(source_path))
    side, erased_side_roles = (
        _read_side_from_manifest(vault, at, declared, side_manifest, erased_policy=erased_policy)
        if side_manifest is not None
        else _scan_side_prefix(vault, at, declared, erased_policy=erased_policy)
    )
    bundle = Bundle(
        harness=harness, path=source_path, lines=tuple(hl_lines), held=held, side=side,
        facts=harness_facts, tz=host_facts.tz if harness.local_time else None, identity_path=identity_path,
    )
    return DecodedEnvelope(
        bundle=bundle, generation=gen, host_facts=host_facts,
        erased_lines=tuple(erased_lines), erased_side_roles=erased_side_roles, peeled_held=peeled_held,
    )


def erase_source(
    vault: Vault,
    address: Address,
    *,
    reason: str = "",
    settle: bool = True,
    gc: bool = False,
) -> Erased:
    """Erase a line, generation, or whole source in ``vault`` and optionally settle chunks."""
    res = vault.erase(address, reason=reason)
    removed: set[str] = set(res.removed)
    held_by: set[Address] = set(res.held_by)

    if address.generation is None and address.line is None:
        erased_sources = {(address.device, address.source)}
        for child in vault.sources(device=address.device, prefix=f"{address.source}/"):
            child_res = vault.erase(child, reason=reason)
            erased_sources.add((child.device, child.source))
            removed.update(child_res.removed)
            held_by.update(child_res.held_by)
        held_by = {holder for holder in held_by if (holder.device, holder.source) not in erased_sources}

    if settle:
        removed.update(vault.settle(gc=gc))

    return Erased(removed=tuple(sorted(removed)), held_by=tuple(sorted(held_by, key=lambda addr: str(addr))))
