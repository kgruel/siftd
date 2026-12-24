"""Capture domain contract: rawcask + harnesslog collector envelope."""

from __future__ import annotations

from siftd.capture.host import HostFacts, collect_host_facts
from siftd.capture.vault import (
    ENVELOPE_VERSION,
    IMPORTS,
    CaptureResult,
    ClassifiedSource,
    DecodedEnvelope,
    ErasedPolicy,
    Format,
    OldRows,
    ScannedSource,
    capture_all,
    capture_source,
    classify_vault_source,
    encode_segment,
    erase_source,
    erase_sources,
    primary_source_name,
    reconstruct_bundle,
    scan_vault_sources,
    source_id_for,
    spread_erasures,
    sync_lock,
)

__all__ = [
    "ENVELOPE_VERSION",
    "IMPORTS",
    "CaptureResult",
    "ClassifiedSource",
    "DecodedEnvelope",
    "ErasedPolicy",
    "Format",
    "HostFacts",
    "OldRows",
    "ScannedSource",
    "capture_all",
    "capture_source",
    "classify_vault_source",
    "collect_host_facts",
    "encode_segment",
    "erase_source",
    "erase_sources",
    "primary_source_name",
    "reconstruct_bundle",
    "scan_vault_sources",
    "source_id_for",
    "spread_erasures",
    "sync_lock",
]
