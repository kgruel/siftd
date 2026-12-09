"""Collector envelope contract bridging ``capvault`` and ``harnesslog``.

Vault naming convention (locked in Stage 0; implemented in Stage 1 ``capture``):
  ``<harness>/<source_id>``                    lines (or blob for lines=False harnesses)
  ``<harness>/<source_id>/side/<role>``        blob  (single-file side input)
  ``<harness>/<source_id>/side/<role>/<name>`` blob  (directory side input entry)
  ``<harness>/<source_id>/facts.json``         blob  (JSON: harness_facts, host_facts,
                                                      identity_path, side_manifest)

Sync discipline (proven in ``capvault/specs/replication.spock``):
- Incoming spoke -> homelab sync MUST hold a shared ``flock -s`` on ``vault.json``
  (:func:`sync_lock`) so destination ``erase()`` / ``settle()`` cannot sweep a
  shared chunk between the ``chunks/`` copy and the ``devices/<spoke>/`` copy.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import tzinfo
from pathlib import Path, PurePath
from typing import Literal

from capvault import TARGET, Address, Erased, Generation, Pass, Vault
from harnesslog import Bundle, Harness, SideCache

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
    raise NotImplementedError("Stage 1 capture worker")


def source_id_for(harness: Harness, path: PurePath | str) -> str:
    """Derive a single-segment capvault source_id for ``(harness, path)``."""
    raise NotImplementedError("Stage 1 capture worker")


def primary_source_name(harness: Harness, path: PurePath | str, source_id: str | None = None) -> str:
    """Canonical vault source name ``<harness>/<source_id>``."""
    raise NotImplementedError("Stage 1 capture worker")


def collect_host_facts(workspace: Path | None = None, *, tz: tzinfo | None = None) -> HostFacts:
    """Collect host facts (``git_remote``, ``branch``, ``tz``) at capture time."""
    raise NotImplementedError("Stage 1 capture worker")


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
    raise NotImplementedError("Stage 1 capture worker")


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
    raise NotImplementedError("Stage 1 capture worker")


def list_primary_sources(
    vault: Vault,
    harness: Harness,
    *,
    device: str | None = None,
) -> list[Address]:
    """List primary sources for ``harness`` in ``vault``, excluding ``/side/...`` and ``/facts.json``."""
    raise NotImplementedError("Stage 1 capture worker")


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
    raise NotImplementedError("Stage 1 capture worker")


def erase_source(
    vault: Vault,
    address: Address,
    *,
    reason: str = "",
    settle: bool = True,
    gc: bool = False,
) -> Erased:
    """Erase a line, generation, or whole source in ``vault`` and optionally settle chunks."""
    raise NotImplementedError("Stage 1 capture worker")
